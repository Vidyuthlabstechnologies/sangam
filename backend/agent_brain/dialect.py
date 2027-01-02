"""Speaking the caller's dialect on our own call engine: the mid-call half.

The backend picks the opening dialect from where the call goes (pincode,
address, landline code, an earlier call) and puts a `dialect` block in the
call's runtime (docs/contracts/AGENT_API.md, "Dialect"). This module reads
that block inside the call and decides, turn by turn, whether to change
course. Pure Python with no app imports, so the call engine can use it.

Two kinds of change, with different bars:

- Language. The caller answered in another language the agent may speak
  (Telugu letters on a Hindi call, or full English sentences). Script is a
  reliable signal, so a turn of three words or more, or two short turns in a
  row, is enough. The agent then speaks that language in the area's variant
  of it (a Hindi speaker in Hyderabad gets Dakhni, not textbook Hindi), and
  the voice follows when the business let the voice match the dialect.
- Dialect within the same language (Telangana to Rayalaseema Telugu, say).
  Speech-to-text smooths regional words into the standard forms, so a word
  list catches few of them and a wrong switch is worse than none. The switch
  needs at least two caller turns, two strong giveaway words for the new
  variant, twice the evidence of the current one and four fifths of all the
  evidence. Most calls never meet that, by design: location already chose.

A cloned voice is never changed. Only the wording and the language move.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agent_brain import languages as L

STRONG = 2.0
WEAK = 0.5
# Within one language: what a switch needs (see the module docstring).
MIN_TURNS = 2
MIN_EVIDENCE = 2 * STRONG
MIN_RATIO = 2.0
MIN_SHARE = 0.8
# Across languages: words in one turn that settle it, else turns in a row.
LANGUAGE_WORDS = 3
LANGUAGE_TURNS = 2
_HINGLISH: frozenset[str] = getattr(L, "_HINGLISH", frozenset())

_TOKEN = re.compile(
    r"[A-Za-z0-9']+|[\u0C00-\u0C7F]+|[\u0C80-\u0CFF]+|[\u0B80-\u0BFF]+|[\u0900-\u097F]+|"
    r"[\u0600-\u06FF]+|[\u0D00-\u0D7F]+|[\u0980-\u09FF]+|[\u0A00-\u0A7F]+|[\u0A80-\u0AFF]+|[\u0B00-\u0B7F]+"
)


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text or "")]


def cue_score(text: str, cues: dict[str, Any] | None) -> float:
    """Strong cues count 2, weak ones 0.5; a cue of several words matches as a phrase."""
    if not cues:
        return 0.0
    toks = tokens(text)
    if not toks:
        return 0.0
    counts: dict[str, int] = {}
    for t in toks:
        counts[t] = counts.get(t, 0) + 1
    joined = " " + " ".join(toks) + " "
    score = 0.0
    for weight, key in ((STRONG, "strong"), (WEAK, "weak")):
        for cue in cues.get(key) or []:
            c = " ".join(tokens(str(cue)))
            if not c:
                continue
            score += weight * (joined.count(f" {c} ") if " " in c else counts.get(c, 0))
    return score


@dataclass
class Candidate:
    """A dialect the call may speak: from the runtime's dialect block."""

    id: str
    name: str
    language: str
    style: str = ""
    cues: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> Candidate | None:
        try:
            language = L.normalize(str(raw.get("language") or ""))
        except ValueError:
            return None
        pid = str(raw.get("id") or "").strip()
        if not pid:
            return None
        return cls(
            id=pid, name=str(raw.get("name") or pid), language=language,
            style=str(raw.get("style") or ""), cues=dict(raw.get("cues") or {}),
        )


@dataclass
class Switch:
    """What changed on this turn. `voice` is a runtime voice block, or None to keep the voice."""

    kind: str  # "language" | "dialect"
    language: str
    dialect: str | None
    previous_language: str
    previous_dialect: str | None
    confidence: float
    reason: str
    voice: dict[str, Any] | None = None

    def event(self) -> dict[str, Any]:
        """The `dialect` event the engine posts to the backend."""
        return {
            "type": "dialect",
            "kind": self.kind,
            "from": self.previous_dialect,
            "to": self.dialect,
            "from_language": self.previous_language,
            "language": self.language,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
        }


class LiveDialect:
    """Follows the caller through one call. Build it from the runtime; feed it each caller turn."""

    def __init__(self, block: dict[str, Any] | None, language: str, extra_languages: list[str] | None = None):
        block = block or {}
        self.enabled = bool(block) and block.get("mode", "auto") != "off"
        try:
            self.language = L.normalize(language)
        except ValueError:
            self.language = "hi"
        langs = [self.language]
        for x in extra_languages or []:
            try:
                code = L.normalize(x)
            except ValueError:
                continue
            if code not in langs:
                langs.append(code)
        self.languages = langs
        self.candidates: dict[str, Candidate] = {}
        for raw in block.get("candidates") or []:
            cand = Candidate.parse(raw) if isinstance(raw, dict) else None
            if cand is not None and cand.language in langs:
                self.candidates.setdefault(cand.id, cand)
        # The area's pick in each language the agent speaks.
        self.area_pick: dict[str, str] = {
            str(k): str(v) for k, v in (block.get("area_pick") or {}).items() if str(v) in self.candidates
        }
        self.voices: dict[str, dict[str, Any]] = {
            str(k): dict(v) for k, v in (block.get("voices") or {}).items() if isinstance(v, dict)
        }
        self.can_switch_dialect = bool(block.get("switch_dialect", True))
        start = block.get("id")
        self.dialect: str | None = str(start) if start and str(start) in self.candidates else None
        self.turns = 0
        self._scores: dict[str, float] = {}
        self._other_language: str | None = None
        self._other_turns = 0
        self.switches: list[Switch] = []

    # ---- reading the caller --------------------------------------------------

    def on_caller_turn(self, text: str) -> Switch | None:
        """Take one caller turn. Returns the change to make before replying, if any."""
        if not self.enabled or not (text or "").strip():
            return None
        self.turns += 1
        switch = self._language_turn(text)
        if switch is None and self.can_switch_dialect:
            switch = self._dialect_turn(text)
        if switch is not None:
            self.switches.append(switch)
        return switch

    def _language_turn(self, text: str) -> Switch | None:
        if len(self.languages) < 2:
            return None
        said = L.caller_language(text, self.languages)
        if said is not None and said != self.language and self._romanised_own(text):
            said = None  # Latin letters, but this call's language written in them
        if said is None or said == self.language:
            self._other_language, self._other_turns = None, 0
            return None
        if said == self._other_language:
            self._other_turns += 1
        else:
            self._other_language, self._other_turns = said, 1
        words = len(tokens(text))
        if words < LANGUAGE_WORDS and self._other_turns < LANGUAGE_TURNS:
            return None
        previous_language, previous_dialect = self.language, self.dialect
        self.language = said
        self.dialect = self.area_pick.get(said)
        self._scores = {}
        self._other_language, self._other_turns = None, 0
        reason = f"caller spoke {L.NAMES[said]}" + ("" if words >= LANGUAGE_WORDS else " twice")
        return Switch(
            kind="language", language=said, dialect=self.dialect,
            previous_language=previous_language, previous_dialect=previous_dialect,
            confidence=0.9 if words >= LANGUAGE_WORDS else 0.8, reason=reason,
            voice=self.voices.get(said),
        )

    def _romanised_own(self, text: str) -> bool:
        """Latin-letter text that reads as this call's language, not another one.

        Speech-to-text can write Telugu or Tamil in Latin letters, and short
        words like "ki" or "ko" then look like Hindi. Such a turn moves the
        call to Hindi only with two or more Hindi words and none of this
        language's dialect words.
        """
        if self.language in ("en", "hi") or any(ord(c) > 127 and c.isalpha() for c in text):
            return False
        if any(cue_score(text, c.cues) > 0 for c in self.candidates.values() if c.language == self.language):
            return True
        hindi_words = set(tokens(text)) & _HINGLISH
        return len(hindi_words) < 2

    def _dialect_turn(self, text: str) -> Switch | None:
        same = [c for c in self.candidates.values() if c.language == self.language]
        if len(same) < 2:
            return None
        for cand in same:
            s = cue_score(text, cand.cues)
            if s:
                self._scores[cand.id] = self._scores.get(cand.id, 0.0) + s
        if self.turns < MIN_TURNS or not self._scores:
            return None
        best = max(self._scores, key=lambda k: self._scores[k])
        if best == self.dialect:
            return None
        top = self._scores[best]
        here = self._scores.get(self.dialect or "", 0.0)
        total = sum(self._scores.values())
        if top < MIN_EVIDENCE or top < MIN_RATIO * here or top / total < MIN_SHARE:
            return None
        previous = self.dialect
        self.dialect = best
        self._scores = {}
        return Switch(
            kind="dialect", language=self.language, dialect=best,
            previous_language=self.language, previous_dialect=previous,
            confidence=round(min(top / total, 1.0), 3),
            reason=f"caller used {self.candidates[best].name} words",
            # Same language: the voice stays, so the person never hears a new speaker.
            voice=None,
        )

    # ---- what to tell the model ------------------------------------------------

    def system_note(self) -> str | None:
        """A system message for the turn after a change: how to speak from now on.

        The opening dialect is already in the system prompt, so nothing is
        added until the call has moved away from it.
        """
        if not self.switches:
            return None
        lang = L.NAMES.get(self.language, self.language)
        cand = self.candidates.get(self.dialect or "")
        if cand is None:
            return (
                f"From now on reply in plain, polite {lang}, the language the caller is using. "
                "Ignore the earlier dialect notes. Mirror how the caller talks."
            )
        return (
            f"From now on speak {cand.name}, the way the caller talks. This replaces the earlier "
            f"dialect notes. Keep it natural and respectful, never a caricature.\n{cand.style}"
        )

    def reply_hint(self, text: str) -> str | None:
        """The per-turn reply-language note, steadied by this call's language.

        A short turn in another language ("ok", "haan") does not move the
        reply: until the switch rules above agree, the agent keeps replying in
        the call's language, so it never flips back and forth.
        """
        said = L.caller_language(text, self.languages) if self.languages else None
        if said is not None and said == self.language:
            return L.reply_language_hint(text, self.languages)
        if len(self.languages) < 2 and said is None:
            return None
        return f"Keep replying in {L.NAMES.get(self.language, self.language)}, the language of this call."

    def summary(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "dialect": self.dialect,
            "turns": self.turns,
            "switches": [s.event() for s in self.switches],
        }
