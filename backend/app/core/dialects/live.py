"""Dialect matching on our own call engine: the opening choice, made by the backend.

The Samvaad path (``plan_call``) could only send agent variables, so the voice
and prompt lived in Sarvam's dashboard. Our engine takes everything per call,
so here one call gets, from where it goes:

- the language it opens in, among the languages the agent speaks;
- the dialect of that language (wording in the system prompt, the pack's
  opening line when the business wrote none);
- a voice for that language and dialect, when the business let the voice
  match (never for a cloned voice: that voice stays and only the words and
  language change);
- a ``dialect`` block for the runtime with what the engine may switch to
  mid-call (agent_brain/dialect.py makes that call, on strong evidence only).

Rules kept from the Samvaad path: the person's own language (a campaign
contact's language column) always wins over the area; the business's own
opening line always wins over the pack's opener, so a line written in the
agent's language also keeps the call in that language; every opener says
"AI" and names the business.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from agent_brain import languages as L
from app.core.dialects import prompt
from app.core.dialects.packs import DialectPack, load_catalog, load_voice_map
from app.core.dialects.resolver import DialectChoice, resolve

logger = logging.getLogger("sangam.dialects")

MODES = ("auto", "off")
VOICE_POLICIES = ("auto", "match", "keep")
# Signals good enough to start a call in another of the agent's languages.
# A telecom circle alone is not: mobile numbers move between states.
STRONG_SOURCES = {"column", "campaign", "learned", "pincode", "address", "std", "prefix"}
START_LANGUAGE_CONFIDENCE = 0.6
MAX_CANDIDATES = 8

CODE_OF = {name: code for code, name in L.NAMES.items()}
_STYLE_RANK = {"conversation": 0, "conversational": 0, "customer": 1, "sales": 2, "ecomm": 2, "narration": 3}


def pack_code(pack: DialectPack | None) -> str | None:
    return CODE_OF.get(pack.language) if pack else None


def valid_mode(mode: str | None) -> bool:
    return mode in MODES or (mode is not None and mode in load_catalog().packs)


@dataclass
class Caller:
    """What is known about the person on the line before anyone speaks."""

    phone: str | None = None
    # A campaign contact's CSV row, or {"pincode": ..., "address": ...} from a test.
    variables: dict[str, Any] = field(default_factory=dict)
    # The person's own language, two-letter (a campaign contact's column).
    language: str | None = None
    name: str | None = None
    learned: tuple[str, float] | None = None
    # A campaign's own dialect_mode, when it is not "auto": it beats the agent's.
    mode: str | None = None


@dataclass
class LivePlan:
    language: str
    choice: DialectChoice
    block: dict[str, Any]
    # The pack's opener, when the business wrote no opening line of its own.
    opener: str | None
    # How to speak, for the system prompt (empty when neutral).
    style: str
    # A replacement voice block, or None to keep the agent's voice.
    voice: dict[str, Any] | None

    @property
    def pack(self) -> DialectPack | None:
        return self.choice.pack


# ------------------------------------------------------------------ voices
def _personas() -> dict[str, dict[str, Any]]:
    return dict((load_voice_map().get("catalogue") or {}).get("v4_flash") or {})


def _persona_language(name: str) -> str | None:
    parts = name.split("_")
    return parts[1] if len(parts) >= 3 and parts[1] in L.LOCALES else None


def _style_rank(name: str) -> int:
    return min((_STYLE_RANK.get(p, 4) for p in name.split("_")[2:]), default=4)


def voice_gender(voice: dict[str, Any] | None) -> str | None:
    """female / male for a stock voice block, None for a clone or an unknown voice."""
    if not voice or voice.get("engine") == "sarvam_ivc":
        return None
    speaker = str(voice.get("voice_id") or "").removeprefix("bulbul:")
    if not speaker:
        return None
    persona = _personas().get(speaker)
    if persona and persona.get("gender"):
        return str(persona["gender"])
    try:
        from app.core.voices.catalog import stock_voice  # type: ignore[import-not-found]

        stock = stock_voice(f"bulbul:{speaker}")
        if stock is not None:
            return stock.gender
    except ImportError:
        pass
    v3 = ((load_voice_map().get("catalogue") or {}).get("v3") or {}).get(speaker) or {}
    return str(v3["gender"]) if v3.get("gender") else None


def pick_voice(pack: DialectPack | None, language: str, gender: str, pace: float = 1.0) -> dict[str, Any] | None:
    """A Bulbul v4 Flash voice for this language and dialect, of the given gender.

    The pack's measured picks come first (scripts/dialect_voice_lab.py), then
    any checked persona of the language, conversational styles before
    narration. None when the language has no checked persona.
    """
    personas = _personas()
    names: list[str] = []
    if pack is not None and pack_code(pack) == language:
        names += [n for n in pack.tts.v4_flash if n in personas]
    names += sorted(
        (n for n in personas if _persona_language(n) == language and n not in names), key=_style_rank
    )
    try:
        from app.core.voices.catalog import stock_voices  # type: ignore[import-not-found]

        stock = {v.speaker: v.gender for v in stock_voices(language)}
    except ImportError:
        stock = {}
    names += [n for n in stock if n not in names]
    genders = {n: str((personas.get(n) or {}).get("gender") or stock.get(n) or "") for n in names}
    chosen = next((n for n in names if genders[n] == gender), None) or (names[0] if names else None)
    if chosen is None:
        return None
    return {
        "engine": "bulbul", "voice_id": chosen, "provider_voice_id": None,
        "tts_model": "bulbul:v4-flash", "pace": pace, "language": language,
    }


def voice_policy(policy: str | None, agent_voice_id: str | None, voice: dict[str, Any] | None) -> str:
    """"match" or "keep". A cloned voice always stays; "auto" matches only when no voice was chosen."""
    if voice and voice.get("engine") == "sarvam_ivc":
        return "keep"
    if policy == "match":
        return "match"
    if policy == "keep":
        return "keep"
    return "keep" if agent_voice_id else "match"


# ------------------------------------------------------------------- the plan
def _resolve(caller: Caller, language: str | None, forced: str | None) -> DialectChoice:
    return resolve(
        variables=caller.variables, phone=caller.phone,
        language=L.NAMES.get(language) if language else None,
        learned=caller.learned, forced=forced,
    )


def _candidate(pack: DialectPack) -> dict[str, Any]:
    return {
        "id": pack.id, "name": pack.name, "language": pack_code(pack),
        "style": prompt.style_guide(pack), "cues": pack.cues.model_dump(),
    }


def plan_live_call(
    *,
    mode: str | None,
    voice_setting: str | None,
    agent_language: str,
    extra_languages: list[str],
    agent_voice_id: str | None,
    voice: dict[str, Any] | None,
    has_custom_opening: bool,
    direction: str,
    caller: Caller,
    business: str | None,
) -> LivePlan | None:
    """The dialect, language and voice one call opens with. None when matching is off."""
    mode = caller.mode if caller.mode and caller.mode != "auto" else (mode or "auto")
    if mode == "off":
        return None
    catalog = load_catalog()
    allowed = [agent_language, *[x for x in extra_languages if x != agent_language]]
    forced = mode if mode in catalog.packs else None
    forced_lang = pack_code(catalog.packs[forced]) if forced else None
    if forced and forced_lang not in allowed:
        logger.info("dialect %s is not in the agent's languages %s; ignoring it", forced, allowed)
        forced, forced_lang = None, None

    # 1. The language the call opens in.
    own = caller.language if caller.language in allowed else None
    start = own or forced_lang or agent_language
    area = _resolve(caller, None, None)
    area_lang = pack_code(area.pack)
    strong = any(s.get("source") in STRONG_SOURCES for s in area.sources)
    if (
        not own and not forced_lang and not has_custom_opening and area_lang in allowed
        and area_lang != agent_language and strong and area.confidence >= START_LANGUAGE_CONFIDENCE
    ):
        start = area_lang  # e.g. a Hindi-and-Telugu agent calling a Hyderabad pincode opens in Telugu

    # 2. The dialect of that language, and the area's pick in each other language.
    choice = _resolve(caller, start, forced if forced_lang == start else None)
    area_pick: dict[str, str] = {}
    for lang in allowed:
        got = choice if lang == start else _resolve(caller, lang, None)
        if got.pack is not None:
            area_pick[lang] = got.pack.id

    # 3. What the engine may move to mid-call: every variant of the opening
    # language (within-language switches), and the area's pick in each other one.
    cands: list[DialectPack] = []
    for pid in [area_pick.get(start), *area_pick.values()]:
        if pid and catalog.packs[pid] not in cands:
            cands.append(catalog.packs[pid])
    for p in catalog.packs_for_language(L.NAMES.get(start)):
        if p not in cands:
            cands.append(p)
    cands = cands[:MAX_CANDIDATES]

    # 4. The voice.
    policy = voice_policy(voice_setting, agent_voice_id, voice)
    pace = float((voice or {}).get("pace") or 1.0)
    gender = voice_gender(voice) or "female"
    voices: dict[str, dict[str, Any]] = {}
    if policy == "match":
        for lang in allowed:
            picked = pick_voice(catalog.packs.get(area_pick.get(lang, "")), lang, gender, pace)
            if picked:
                voices[lang] = picked
    new_voice = voices.get(start) if policy == "match" else None
    if new_voice is None and voice is not None and voice.get("language") != start:
        new_voice = {**voice, "language": start}  # same voice, new language (a clone included)

    opener = None
    if not has_custom_opening and choice.pack is not None and direction == "outbound":
        opener = prompt.opener(choice.pack, caller.name, business)
    block = {
        "mode": mode,
        "id": choice.dialect_id,
        "name": choice.pack.name if choice.pack else None,
        "language": start,
        "confidence": round(choice.confidence, 3),
        "sources": choice.sources,
        "voice_policy": policy,
        "area_pick": area_pick,
        "candidates": [_candidate(p) for p in cands],
        "voices": voices,
        "switch_dialect": forced is None,
    }
    return LivePlan(
        language=start, choice=choice, block=block, opener=opener,
        style=prompt.style_guide(choice.pack) if choice.pack else "", voice=new_voice,
    )


def prompt_section(plan: LivePlan) -> str:
    """The system prompt's dialect part."""
    lang = L.NAMES.get(plan.language, plan.language)
    if plan.pack is None:
        return (
            f"\nHOW TO SPEAK: plain, polite {lang}. You do not know where the caller is from yet: "
            "mirror the words and the level of formality they use."
        )
    where = ", ".join(str(s.get("area") or s.get("value")) for s in plan.choice.sources if s.get("area") or s.get("value"))
    head = f"\nHOW TO SPEAK: the caller is most likely from {plan.pack.region}" + (f" ({where})" if where else "")
    return (
        f"{head}, so speak {plan.pack.name}. Sound like a local, natural and respectful, never a caricature; "
        "if the caller talks differently, follow how they talk.\n" + plan.style
    )


def choice_of(block: dict[str, Any]) -> DialectChoice:
    """The opening choice again, from a runtime's dialect block (for the dialect log)."""
    pack = load_catalog().packs.get(str(block.get("id") or ""))
    return DialectChoice(pack=pack, confidence=float(block.get("confidence") or 0.0),
                         sources=list(block.get("sources") or []))
