"""Stock voices an agent can use without cloning anyone.

Voice ids are what an agent stores in ``voice_id`` and what the call engine
reads:

* ``bulbul:<speaker>``: a Sarvam Bulbul v4 Flash persona, spoken through the
  ordinary text-to-speech API.
* ``clone:<uuid>``: a business's cloned voice (``voice_clones`` row); the
  engine speaks it through Sarvam Instant Voice Cloning with the row's
  ``provider_voice_id``.

The list is curated, not the whole Bulbul catalogue: these personas were
checked on 26 Dec 2026 (each returned 200 from bulbul:v4-flash) and are the
conversational ones that suit phone calls. Telugu and Hindi come first because
those are the current customers' languages.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

STOCK_PREFIX = "bulbul:"
CLONE_PREFIX = "clone:"
TTS_MODEL = "bulbul:v4-flash"

# Languages the voice API accepts (two-letter, as agents store them) and the
# BCP-47 code Sarvam wants. Instant Voice Cloning covers the same twelve.
LANGUAGES = {
    "te": "te-IN",
    "hi": "hi-IN",
    "en": "en-IN",
    "kn": "kn-IN",
    "ta": "ta-IN",
    "ml": "ml-IN",
    "mr": "mr-IN",
    "gu": "gu-IN",
    "bn": "bn-IN",
    "pa": "pa-IN",
    "od": "od-IN",
    "as": "as-IN",
}


@dataclass(frozen=True)
class StockVoice:
    speaker: str
    name: str
    language: str
    gender: str
    description: str

    @property
    def id(self) -> str:
        return STOCK_PREFIX + self.speaker

    def as_api(self) -> dict:
        d = asdict(self)
        d.pop("speaker")
        return {
            "id": self.id,
            **d,
            "kind": "stock",
            "status": "ready",
            "preview_url": None,
        }


STOCK_VOICES: tuple[StockVoice, ...] = (
    StockVoice("kavitha_te_conversation", "Kavitha", "te", "female", "Warm, conversational Telugu"),
    StockVoice("pooja_te_conversation", "Pooja", "te", "female", "Bright, friendly Telugu"),
    StockVoice("tarun_te_narration", "Tarun", "te", "male", "Steady, clear Telugu"),
    StockVoice("kavya_hi_conversational", "Kavya", "hi", "female", "Warm, conversational Hindi"),
    StockVoice("shreya_hi_conversational", "Shreya", "hi", "female", "Friendly Hindi"),
    StockVoice("ritu_hi_customer", "Ritu", "hi", "female", "Polite customer-care Hindi"),
    StockVoice("aditya_hi_conversational", "Aditya", "hi", "male", "Relaxed, conversational Hindi"),
    StockVoice("tarun_hi_conversational", "Tarun", "hi", "male", "Clear, conversational Hindi"),
    StockVoice("shubh_hi_customer", "Shubh", "hi", "male", "Polite customer-care Hindi"),
    StockVoice("dev_en_conversational", "Dev", "en", "male", "Conversational Indian English"),
    StockVoice("zarina_en_conversation", "Zarina", "en", "female", "Conversational Indian English"),
    StockVoice("neha_en_customer", "Neha", "en", "female", "Customer-care Indian English"),
    StockVoice("gokul_ta_narration", "Gokul", "ta", "male", "Clear Tamil"),
    StockVoice("vijay_ta_narration", "Vijay", "ta", "male", "Steady Tamil"),
    StockVoice("sreejith_ml_customer", "Sreejith", "ml", "male", "Customer-care Malayalam"),
    StockVoice("neha_mr_narration", "Neha", "mr", "female", "Clear Marathi"),
    StockVoice("soham_mr_narration", "Soham", "mr", "male", "Clear Marathi"),
    StockVoice("pooja_gu_conversational", "Pooja", "gu", "female", "Conversational Gujarati"),
    StockVoice("anand_pa_customer", "Anand", "pa", "male", "Customer-care Punjabi"),
)

_BY_SPEAKER = {v.speaker: v for v in STOCK_VOICES}


def stock_voices(language: Optional[str] = None) -> list[StockVoice]:
    if not language:
        return list(STOCK_VOICES)
    return [v for v in STOCK_VOICES if v.language == language]


def stock_voice(voice_id: str) -> Optional[StockVoice]:
    if not voice_id.startswith(STOCK_PREFIX):
        return None
    return _BY_SPEAKER.get(voice_id[len(STOCK_PREFIX):])


def normalise_language(value: Optional[str]) -> Optional[str]:
    """Accept 'te', 'te-IN' or 'TE'; return the two-letter code or None if unknown."""
    if not value:
        return None
    code = value.strip().lower().split("-")[0]
    if code == "or":  # ISO code; Sarvam spells Odia "od"
        code = "od"
    return code if code in LANGUAGES else None
