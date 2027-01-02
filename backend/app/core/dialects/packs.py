"""Dialect packs and region maps, loaded from JSON under ``data/``.

A *pack* describes one way of speaking a language (Hyderabadi Dakhni, Telangana
Telugu, ...): the words, courtesy, grammar habits, things to avoid, a few
example exchanges, cue words that give it away when a caller uses them, and the
Bulbul voice that suits it. A *region* maps places (pincodes, locality names,
landline STD codes, telecom circle) to how likely each pack is there.

Adding a city is a data change: drop a pack file in ``data/packs`` and a region
file in ``data/regions``. ``load_catalog`` validates the whole set at import
time in tests, so a typo in a pack id fails CI rather than a live call.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.samvaad import LANGUAGE_NAMES

DATA_DIR = Path(__file__).parent / "data"
_PACK_ID = re.compile(r"^[a-z0-9-]{2,40}$")


class VocabEntry(BaseModel):
    standard: str
    local: str
    note: str = ""


class Example(BaseModel):
    user: str
    agent: str


class Cues(BaseModel):
    # A strong cue is close to a giveaway for this pack; a weak one only leans.
    strong: list[str] = Field(default_factory=list)
    weak: list[str] = Field(default_factory=list)


class VoicePick(BaseModel):
    speaker: str
    pace: float = Field(1.0, ge=0.5, le=2.0)


class VoiceHint(BaseModel):
    """Bulbul voices for this variant, from scripts/dialect_voice_lab.py (see data/voices.json).

    Samvaad sets voices per language in its dashboard, so for live agents this
    is the voice to choose there (or for a voice-variant agent); our own TTS
    uses it directly. ``pace`` brings the voice's natural rate to the
    variant's rhythm.
    """

    speaker: str
    pace: float = Field(1.0, ge=0.5, le=2.0)
    model: str = "bulbul:v3"
    language_code: str
    female: VoicePick | None = None
    male: VoicePick | None = None
    # Other v3 voices worth auditioning, closest first.
    alt_speakers: list[str] = Field(default_factory=list)
    # Bulbul v4 Flash personas for the same variant, closest first.
    v4_flash: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _known_speakers(self) -> VoiceHint:
        from app.core.sarvam import TTS_LANGUAGES, TTS_SPEAKERS

        names = {self.speaker, *self.alt_speakers}
        names |= {p.speaker for p in (self.female, self.male) if p is not None}
        unknown = names - set(TTS_SPEAKERS)
        if unknown:
            raise ValueError(f"unknown Bulbul v3 speakers {sorted(unknown)}")
        if self.language_code not in TTS_LANGUAGES:
            raise ValueError(f"unsupported TTS language {self.language_code}")
        return self


class DialectPack(BaseModel):
    id: str
    name: str
    language: str  # Samvaad language name the agent speaks
    region: str
    description: str
    tone: str
    # Accent and rhythm: how it sounds, for the agent and for choosing a voice.
    prosody: str = ""
    code_mixing: str = ""
    greetings: list[str] = Field(default_factory=list)
    opener: str
    opener_no_name: str
    vocabulary: list[VocabEntry] = Field(default_factory=list)
    phrases: list[str] = Field(default_factory=list)
    grammar_notes: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)
    examples: list[Example] = Field(default_factory=list)
    cues: Cues = Field(default_factory=Cues)
    tts: VoiceHint

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _PACK_ID.match(v):
            raise ValueError("pack id must be lowercase letters, digits and dashes")
        return v

    @field_validator("language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if v not in LANGUAGE_NAMES:
            raise ValueError(f"language must be a Samvaad language name, not {v!r}")
        return v

    @model_validator(mode="after")
    def _openers(self) -> DialectPack:
        # The opener is spoken first on a live call: it must disclose the AI
        # (TRAI) and name the business, in every pack.
        for text in (self.opener, self.opener_no_name):
            if "{business}" not in text or not re.search(r"(?<![A-Za-z])AI(?![A-Za-z])", text):
                raise ValueError(f"{self.id}: openers must name {{business}} and say 'AI' in Latin letters")
        if "{name}" not in self.opener:
            raise ValueError(f"{self.id}: opener must use {{name}}")
        return self

    def summary(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "language": self.language,
            "region": self.region,
            "description": self.description,
            "voice": self.tts.model_dump(),
            "prosody": self.prosody,
        }


class AreaWeights(BaseModel):
    area: str = ""
    weights: dict[str, float]


class Locality(AreaWeights):
    names: list[str] = Field(default_factory=list)
    pincodes: list[str] = Field(default_factory=list)


class PincodePrefix(AreaWeights):
    prefix: str


class StdCode(AreaWeights):
    code: str


class TelecomCircle(AreaWeights):
    circle: str


class Region(BaseModel):
    id: str
    description: str = ""
    localities: list[Locality] = Field(default_factory=list)
    pincode_prefixes: list[PincodePrefix] = Field(default_factory=list)
    std_codes: list[StdCode] = Field(default_factory=list)
    telecom_circles: list[TelecomCircle] = Field(default_factory=list)


class Catalog(BaseModel):
    packs: dict[str, DialectPack]
    regions: list[Region]

    @model_validator(mode="after")
    def _consistent(self) -> Catalog:
        seen_pins: dict[str, str] = {}
        for region in self.regions:
            groups: list[AreaWeights] = [
                *region.localities, *region.pincode_prefixes, *region.std_codes, *region.telecom_circles
            ]
            for g in groups:
                unknown = set(g.weights) - set(self.packs)
                if unknown:
                    raise ValueError(f"{region.id}/{g.area}: unknown packs {sorted(unknown)}")
                if any(w < 0 for w in g.weights.values()) or not g.weights:
                    raise ValueError(f"{region.id}/{g.area}: weights must be positive")
            for loc in region.localities:
                for pin in loc.pincodes:
                    if not re.fullmatch(r"\d{6}", pin):
                        raise ValueError(f"{region.id}/{loc.area}: bad pincode {pin}")
                    if pin in seen_pins:
                        raise ValueError(f"pincode {pin} is in both {seen_pins[pin]} and {loc.area}")
                    seen_pins[pin] = loc.area
        return self

    def packs_for_language(self, language: str | None) -> list[DialectPack]:
        return [p for p in self.packs.values() if language is None or p.language == language]


def _read_dir(sub: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((DATA_DIR / sub).glob("*.json"))]


@lru_cache(maxsize=1)
def load_catalog() -> Catalog:
    packs = [DialectPack(**raw) for raw in _read_dir("packs")]
    by_id: dict[str, DialectPack] = {}
    for p in packs:
        if p.id in by_id:
            raise ValueError(f"duplicate pack id {p.id}")
        by_id[p.id] = p
    return Catalog(packs=by_id, regions=[Region(**raw) for raw in _read_dir("regions")])


def get_pack(pack_id: str | None) -> DialectPack | None:
    if not pack_id:
        return None
    return load_catalog().packs.get(pack_id)


@lru_cache(maxsize=1)
def load_voice_map() -> dict:
    """data/voices.json: the voice catalogue and per-variant rankings (scripts/dialect_voice_lab.py)."""
    path = DATA_DIR / "voices.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
