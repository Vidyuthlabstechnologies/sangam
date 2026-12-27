"""Pick the dialect an agent opens a call in, before anyone has spoken.

Signals, strongest first. Each adds weight to the packs it points at, and the
best-scoring pack wins if it is clearly ahead:

  explicit   a ``dialect`` column, or the business forcing one     always wins
  learned    what this person actually spoke on an earlier call   weight 3.0
  pincode    an exact Hyderabad pincode from the CRM/upload        weight 2.0
  address    a locality or city name in the address text           weight 2.0
  prefix     only the first digits of a pincode match (state)      weight 0.8
  std        a landline's STD code (0.3 when it may be a mobile)   weight 1.0
  circle     the telecom circle, if the upload has one             weight 0.3

A mobile number alone says almost nothing: Indian mobile series map only to a
telecom circle (and the AP circle covers both Telangana and Andhra), and
number portability breaks even that. So mobiles add no weight unless the
business supplies a circle column.

The caller's language always wins: if a contact's language is set, only packs
in that language are considered. And whatever the agent opens with, it is told
to mirror the caller after their first reply (see prompt.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.dialects.packs import DialectPack, Region, load_catalog

SOURCE_WEIGHTS = {
    "learned": 3.0,
    "pincode": 2.0,
    "address": 2.0,
    "std": 1.0,
    "prefix": 0.8,
    "circle": 0.3,
}
# The winner must hold at least this share of the total score; otherwise the
# agent opens neutral and lets the caller's speech decide.
MIN_CONFIDENCE = 0.4

_PIN_COLS = ("pincode", "pin_code", "pin", "postal_code", "zip", "zipcode")
_ADDR_COLS = ("address", "area", "locality", "city", "location", "neighbourhood", "neighborhood", "district")
_DIALECT_COLS = ("dialect", "dialect_id")
_CIRCLE_COLS = ("circle", "telecom_circle")


@dataclass
class DialectChoice:
    pack: DialectPack | None
    confidence: float
    # [{"source": "pincode", "value": "500002", "area": "Old City"}]
    sources: list[dict[str, Any]] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    # Packs the agent may switch to after listening: same language, or the
    # packs the area signals pointed at.
    candidates: list[DialectPack] = field(default_factory=list)

    @property
    def dialect_id(self) -> str | None:
        return self.pack.id if self.pack else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dialect": self.dialect_id,
            "name": self.pack.name if self.pack else None,
            "language": self.pack.language if self.pack else None,
            "confidence": round(self.confidence, 3),
            "sources": self.sources,
            "scores": {k: round(v, 3) for k, v in sorted(self.scores.items(), key=lambda kv: -kv[1])},
            "candidates": [p.id for p in self.candidates],
        }


def _first(variables: dict[str, Any], cols: tuple[str, ...]) -> str:
    for c in cols:
        v = variables.get(c)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _norm_text(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "


def _national(phone: str | None) -> str | None:
    """The 10 national digits of an Indian number in E.164, else None."""
    if not phone or not phone.startswith("+91") or len(phone) != 13:
        return None
    return phone[3:]


def _landline_weight(national: str, code: str) -> float:
    """How sure we are that ``national`` is a landline under STD ``code``.

    Landline subscriber numbers start with 2-5. A national number starting 1-5
    can only be a landline. One starting 8 could also be a mobile (08xx STD
    codes overlap the 8 mobile series), so it counts for little; 6, 7 and 9 are
    always mobiles.
    """
    if not national.startswith(code) or len(national) <= len(code) or national[len(code)] not in "2345":
        return 0.0
    if national[0] in "12345":
        return 1.0
    if national[0] == "8":
        return 0.3
    return 0.0


def _add(scores: dict[str, float], weights: dict[str, float], factor: float) -> None:
    total = sum(weights.values()) or 1.0
    for pid, w in weights.items():
        scores[pid] = scores.get(pid, 0.0) + factor * w / total


def area_signals(
    regions: list[Region], *, pincode: str = "", address: str = "", phone: str | None = None, circle: str = ""
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    scores: dict[str, float] = {}
    sources: list[dict[str, Any]] = []
    pin = re.sub(r"\D", "", pincode)[:6]
    text = _norm_text(address) if address else ""
    national = _national(phone)
    circle_key = circle.strip().lower()

    for region in regions:
        exact = False
        if len(pin) == 6:
            for loc in region.localities:
                if pin in loc.pincodes:
                    _add(scores, loc.weights, SOURCE_WEIGHTS["pincode"])
                    sources.append({"source": "pincode", "value": pin, "area": loc.area})
                    exact = True
                    break
            if not exact:
                best = max(
                    (p for p in region.pincode_prefixes if pin.startswith(p.prefix)),
                    key=lambda p: len(p.prefix),
                    default=None,
                )
                if best is not None:
                    _add(scores, best.weights, SOURCE_WEIGHTS["prefix"])
                    sources.append({"source": "prefix", "value": pin, "area": best.area})
        if text:
            # The longest locality name that appears wins, so "kphb colony"
            # beats a shorter name it contains.
            hits = [
                (len(name), loc, name)
                for loc in region.localities
                for name in loc.names
                if f" {_norm_text(name).strip()} " in text
            ]
            if hits:
                _, loc, name = max(hits, key=lambda h: h[0])
                _add(scores, loc.weights, SOURCE_WEIGHTS["address"])
                sources.append({"source": "address", "value": name, "area": loc.area})
        if national:
            matches = [(_landline_weight(national, c.code), c) for c in region.std_codes]
            matches = [(w, c) for w, c in matches if w > 0]
            if matches:
                w, best_std = max(matches, key=lambda m: len(m[1].code))
                _add(scores, best_std.weights, SOURCE_WEIGHTS["std"] * w)
                sources.append({"source": "std", "value": "0" + best_std.code, "area": best_std.area})
        if circle_key:
            for c in region.telecom_circles:
                if c.circle == circle_key:
                    _add(scores, c.weights, SOURCE_WEIGHTS["circle"])
                    sources.append({"source": "circle", "value": circle_key, "area": c.area})
    return scores, sources


def resolve(
    *,
    variables: dict[str, Any] | None = None,
    phone: str | None = None,
    language: str | None = None,
    learned: tuple[str, float] | None = None,
    forced: str | None = None,
) -> DialectChoice:
    """Choose the opening dialect for one person.

    ``variables`` is the contact's CRM/CSV row (pincode, address, dialect,
    circle columns are read if present). ``language`` is the person's own
    language when known; it restricts the choice. ``learned`` is (pack id,
    confidence) from an earlier call. ``forced`` is a pack id the business
    chose for the whole campaign.
    """
    catalog = load_catalog()
    variables = {str(k).strip().lower(): v for k, v in (variables or {}).items()}
    allowed = {p.id for p in catalog.packs_for_language(language)}

    explicit = _first(variables, _DIALECT_COLS).lower() or (forced or "")
    if explicit and explicit in catalog.packs and explicit in allowed:
        pack = catalog.packs[explicit]
        source = "column" if _first(variables, _DIALECT_COLS) else "campaign"
        return DialectChoice(
            pack=pack, confidence=1.0, sources=[{"source": source, "value": explicit}],
            scores={explicit: 1.0}, candidates=_candidates(catalog, pack.language, {explicit: 1.0}),
        )

    scores, sources = area_signals(
        catalog.regions,
        pincode=_first(variables, _PIN_COLS),
        address=" ".join(str(variables[c]) for c in _ADDR_COLS if variables.get(c)),
        phone=phone,
        circle=_first(variables, _CIRCLE_COLS),
    )
    if learned and learned[0] in catalog.packs:
        scores[learned[0]] = scores.get(learned[0], 0.0) + SOURCE_WEIGHTS["learned"] * max(min(learned[1], 1.0), 0.0)
        sources.insert(0, {"source": "learned", "value": learned[0]})

    scores = {k: v for k, v in scores.items() if k in allowed and v > 0}
    total = sum(scores.values())
    if not scores or total <= 0:
        return DialectChoice(
            pack=None, confidence=0.0, sources=sources, scores={},
            candidates=_candidates(catalog, language, {}) if language else [],
        )
    best_id = max(scores, key=lambda k: scores[k])
    confidence = scores[best_id] / total
    chosen: DialectPack | None = catalog.packs[best_id] if confidence >= MIN_CONFIDENCE else None
    return DialectChoice(
        pack=chosen, confidence=confidence, sources=sources, scores=scores,
        candidates=_candidates(catalog, chosen.language if chosen else language, scores),
    )


def _candidates(catalog: Any, language: str | None, scores: dict[str, float], limit: int = 6) -> list[DialectPack]:
    """Packs the agent may switch to: everything the area pointed at, then the
    rest of the opening language. Ordered by score so the prompt stays short."""
    ids = sorted(scores, key=lambda k: -scores[k])
    if language:
        ids += [p.id for p in catalog.packs_for_language(language) if p.id not in ids]
    return [catalog.packs[i] for i in ids[:limit]]
