"""Log the dialect of every call, learn each person's dialect, and keep the
opt-in fine-tuning corpus.

Flow per call:
  dial      record_dial()     prior dialect, confidence and why
  outcome   record_outcome()  what the caller actually spoke, and the result
  next call learned_priors()  the detected dialect becomes the strongest prior
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.dialects.classifier import MIN_USEFUL_CONFIDENCE, classify_turns
from app.core.dialects.packs import load_catalog
from app.core.dialects.resolver import DialectChoice
from app.models.dialect import DialectCorpusSample, DialectObservation
from app.models.sangamitra_release import TenantWalletModel, utcnow_naive

logger = logging.getLogger("sangam.dialects")

# A detection at least this sure becomes the person's opening dialect next time.
LEARN_THRESHOLD = 0.6
# The agent heard the whole call; trust its own label this much.
AGENT_LABEL_CONFIDENCE = 0.9
# Only conversations at least this sure go into the training corpus.
CORPUS_THRESHOLD = 0.6
_EN_TEXT_KEYS = ("en_text",)
_ORIGINAL_KEYS = ("text", "original_text", "native_text", "transcript", "content")


def phone_key(tenant_id: str, phone: str) -> str:
    return hmac.new(settings.jwt_secret.encode(), f"{tenant_id}:{phone}".encode(), hashlib.sha256).hexdigest()


async def learned_priors(session: AsyncSession, tenant_id: str, phones: list[str]) -> dict[str, tuple[str, float]]:
    """{phone: (pack id, confidence)} from each person's latest confident call."""
    keys = {phone_key(tenant_id, p): p for p in phones}
    if not keys:
        return {}
    rows = await session.execute(
        select(DialectObservation.phone_key, DialectObservation.detected_dialect, DialectObservation.detected_confidence)
        .where(
            DialectObservation.tenant_id == tenant_id,
            DialectObservation.phone_key.in_(list(keys)),
            DialectObservation.detected_dialect.is_not(None),
            DialectObservation.detected_confidence >= LEARN_THRESHOLD,
            DialectObservation.simulated.is_(False),
        )
        .order_by(DialectObservation.created_at.desc())
    )
    out: dict[str, tuple[str, float]] = {}
    for key, dialect, conf in rows.all():
        phone = keys[key]
        if phone not in out and dialect in load_catalog().packs:
            out[phone] = (dialect, float(conf or 0))
    return out


def record_dial(
    session: AsyncSession,
    *,
    tenant_id: str,
    phone: str,
    choice: DialectChoice,
    opening_language: str | None,
    call_id: uuid.UUID | None = None,
    campaign_id: uuid.UUID | None = None,
    simulated: bool = False,
) -> DialectObservation:
    obs = DialectObservation(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        phone_key=phone_key(tenant_id, phone),
        call_id=call_id,
        campaign_id=campaign_id,
        simulated=simulated,
        prior_dialect=choice.dialect_id,
        prior_confidence=round(choice.confidence, 3),
        prior_sources=choice.sources or None,
        opening_language=opening_language,
    )
    session.add(obs)
    return obs


def original_turns(raw_turns: list[dict[str, Any]] | None, opening_language: str | None) -> list[dict[str, str]]:
    """Turns in the language actually spoken.

    Samvaad's webhook gives ``en_text`` (an English rendering) and may give
    the original under another key. An English rendering of Telugu carries no
    dialect, so it is used only when the call itself was in English.
    """
    out: list[dict[str, str]] = []
    for turn in raw_turns or []:
        role = "agent" if str(turn.get("role")) in ("agent", "assistant", "bot") else "user"
        text = next((str(turn[k]) for k in _ORIGINAL_KEYS if turn.get(k)), "")
        if not text and opening_language == "English":
            text = next((str(turn[k]) for k in _EN_TEXT_KEYS if turn.get(k)), "")
        if text:
            out.append({"role": role, "content": text})
    return out


def detect(
    final_vars: dict[str, Any] | None, turns: list[dict[str, Any]] | None, language_hint: str | None
) -> tuple[str | None, float | None, str | None]:
    """(pack id, confidence, "agent" | "classifier") for what the caller spoke."""
    label = str((final_vars or {}).get("caller_dialect") or "").strip().lower()
    if label in load_catalog().packs:
        return label, AGENT_LABEL_CONFIDENCE, "agent"
    found = classify_turns(turns, language_hint)
    if found.dialect and found.confidence >= MIN_USEFUL_CONFIDENCE:
        return found.dialect, round(found.confidence, 3), "classifier"
    return None, None, None


_DIGITS = re.compile(r"\d[\d\s-]{3,}\d")
_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]+\.[\w.]+")


def redact(turns: list[dict[str, Any]], names: list[str]) -> list[dict[str, str]]:
    """Strip what identifies a person: numbers, emails and their name."""
    name_parts = [n for full in names for n in (full or "").split() if len(n) >= 3]
    out = []
    for t in turns:
        text = _EMAIL.sub("<EMAIL>", str(t.get("content") or ""))
        text = _DIGITS.sub("<NUMBER>", text)
        for n in name_parts:
            text = re.sub(re.escape(n), "<NAME>", text, flags=re.IGNORECASE)
        out.append({"role": str(t.get("role")), "content": text})
    return out


async def record_outcome(
    session: AsyncSession,
    *,
    call_id: uuid.UUID | None = None,
    observation: DialectObservation | None = None,
    status: str,
    succeeded: bool | None,
    duration: float | None,
    final_vars: dict[str, Any] | None,
    turns: list[dict[str, Any]] | None,
    person_name: str | None = None,
) -> DialectObservation | None:
    """Fill in what the caller spoke and how the call went. Caller commits.

    ``turns`` may be the webhook's raw interaction_transcript or [{role, content}].
    """
    obs = observation
    if obs is None and call_id is not None:
        obs = (
            await session.execute(select(DialectObservation).where(DialectObservation.call_id == call_id))
        ).scalar_one_or_none()
    if obs is None:
        return None
    obs.status = status
    obs.succeeded = succeeded
    obs.duration_seconds = duration
    obs.completed_at = utcnow_naive()
    turns = original_turns(turns, obs.opening_language)
    dialect, confidence, by = detect(final_vars, turns, obs.opening_language)
    obs.detected_dialect, obs.detected_confidence, obs.detected_by = dialect, confidence, by

    if dialect and (confidence or 0) >= CORPUS_THRESHOLD and turns and not obs.simulated:
        opted_in = await session.scalar(
            select(TenantWalletModel.dialect_training_opt_in).where(TenantWalletModel.tenant_id == obs.tenant_id)
        )
        if opted_in:
            session.add(
                DialectCorpusSample(
                    tenant_id=obs.tenant_id,
                    phone_key=obs.phone_key,
                    observation_id=obs.id,
                    dialect=dialect,
                    language=load_catalog().packs[dialect].language,
                    confidence=float(confidence or 0),
                    turns=redact(turns, [person_name or ""]),
                )
            )
    return obs


async def erase_person(session: AsyncSession, tenant_id: str, phone: str) -> None:
    """DPDP erasure for one person: forget their dialect history and samples."""
    key = phone_key(tenant_id, phone)
    await session.execute(
        delete(DialectObservation).where(DialectObservation.tenant_id == tenant_id, DialectObservation.phone_key == key)
    )
    await session.execute(
        delete(DialectCorpusSample).where(DialectCorpusSample.tenant_id == tenant_id, DialectCorpusSample.phone_key == key)
    )
