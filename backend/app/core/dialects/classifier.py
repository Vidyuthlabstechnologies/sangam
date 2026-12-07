"""Listen and adapt: which pack does the caller's own speech match?

Deterministic and free: script detection plus each pack's cue words. Used

  * during app voice sessions, on every user transcript, to show the detected
    dialect live;
  * after every call, on the caller's turns, to log what was actually spoken
    and to set the "learned" prior for the next call to that person.

Inside a phone call the agent itself does the listening: its prompt carries the
cue words of every candidate pack and the rule to mirror the caller, and it
reports what it heard in the ``caller_dialect`` variable. That report is
preferred over this classifier when it names a known pack.

The webhook transcript is often the English translation; translated text
carries no dialect, so only original-language turns are useful here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.dialects.packs import DialectPack, load_catalog

_TELUGU = re.compile(r"[ఀ-౿]")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_ARABIC = re.compile(r"[؀-ۿ]")
_KANNADA = re.compile(r"[ಀ-೿]")
_TAMIL = re.compile(r"[஀-௿]")
_LATIN = re.compile(r"[A-Za-z]")
_TOKEN = re.compile(
    r"[A-Za-z0-9']+|[ఀ-౿]+|[ಀ-೿]+|[஀-௿]+|[ऀ-ॿ]+|[؀-ۿ]+"
)

STRONG = 2.0
WEAK = 0.5
# Evidence (summed cue weight) at which a reading counts as fully confident.
SATURATION = 4.0
# Below this, don't let a detection override anything.
MIN_USEFUL_CONFIDENCE = 0.35


@dataclass
class Detection:
    dialect: str | None
    confidence: float
    language: str | None
    scores: dict[str, float] = field(default_factory=dict)
    evidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "dialect": self.dialect,
            "confidence": round(self.confidence, 3),
            "language": self.language,
            "scores": {k: round(v, 3) for k, v in sorted(self.scores.items(), key=lambda kv: -kv[1])},
            "evidence": round(self.evidence, 2),
        }


def _script_language(text: str) -> str | None:
    counts = {
        "Telugu": len(_TELUGU.findall(text)),
        "Hindi": len(_DEVANAGARI.findall(text)) + len(_ARABIC.findall(text)),
        "Kannada": len(_KANNADA.findall(text)),
        "Tamil": len(_TAMIL.findall(text)),
        "latin": len(_LATIN.findall(text)),
    }
    best = max(counts, key=lambda k: counts[k])
    if counts[best] == 0:
        return None
    return None if best == "latin" else best


def _score_pack(pack: DialectPack, tokens: list[str], joined: str) -> float:
    score = 0.0
    token_set_counts: dict[str, int] = {}
    for t in tokens:
        token_set_counts[t] = token_set_counts.get(t, 0) + 1
    for weight, cues in ((STRONG, pack.cues.strong), (WEAK, pack.cues.weak)):
        for cue in cues:
            c = cue.lower()
            if " " in c:
                score += weight * joined.count(f" {c} ")
            else:
                score += weight * token_set_counts.get(c, 0)
    return score


def classify_text(text: str, language_hint: str | None = None) -> Detection:
    """Classify what one person said (one or many turns joined)."""
    text = (text or "").strip()
    if not text:
        return Detection(None, 0.0, language_hint)
    tokens = [t.lower() for t in _TOKEN.findall(text)]
    joined = " " + " ".join(tokens) + " "
    script_lang = _script_language(text)
    language = script_lang or language_hint

    catalog = load_catalog()
    scores: dict[str, float] = {}
    for pack in catalog.packs.values():
        # Native script settles the language: Telugu letters rule out Hindi packs.
        if script_lang and pack.language != script_lang:
            continue
        s = _score_pack(pack, tokens, joined)
        if s > 0:
            scores[pack.id] = s
    evidence = sum(scores.values())
    if not scores:
        return Detection(None, 0.0, language)
    best = max(scores, key=lambda k: scores[k])
    share = scores[best] / evidence
    confidence = share * min(scores[best] / SATURATION, 1.0)
    return Detection(best, confidence, catalog.packs[best].language, scores, evidence)


def user_text(turns: list[dict[str, Any]] | None) -> str:
    """The caller's side of a transcript, original language only where known."""
    parts = []
    for t in turns or []:
        if str(t.get("role")) != "user":
            continue
        content = str(t.get("content") or "").strip()
        if content:
            parts.append(content)
    return "\n".join(parts)


def classify_turns(turns: list[dict[str, Any]] | None, language_hint: str | None = None) -> Detection:
    return classify_text(user_text(turns), language_hint)
