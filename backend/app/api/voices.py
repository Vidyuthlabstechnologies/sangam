"""Voices for agents: list, preview, clone with recorded consent, revoke.

Flow for a cloned voice (app or web):

1. ``POST /voices/consent-script`` with the speaker's name and language. The
   reply holds the consent text with two one-time code words, and a longer
   passage to keep talking.
2. The app records ONE take: the speaker reads the consent text, then keeps
   talking (the passage, or anything natural) for at least 20 seconds.
3. ``POST /voices/clone`` uploads that take with the ``challenge_id``. The
   server transcribes the first seconds, checks the consent, and only then
   creates the voice at Sarvam. The reply is a Voice with ``status: ready``.
4. ``DELETE /voices/{id}`` revokes it: deleted at Sarvam and in storage; the
   consent record stays.

Agents store the voice ``id``: ``bulbul:<speaker>`` for stock voices,
``clone:<uuid>`` for cloned ones. ``resolve_voice`` tells the call engine how
to speak either.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.core.plan_access import require_tenant_plan
from app.config import settings
from app.core import object_store as store
from app.core.rate_limit import request_limiter
from app.core.tenants import TenantService
from app.core.voices import consent, provider
from app.core.voices.audio import MAX_SAMPLE_SECONDS, MIN_SAMPLE_SECONDS, AudioError, head_wav, to_wav
from app.core.voices.catalog import (
    CLONE_PREFIX,
    LANGUAGES,
    TTS_MODEL,
    normalise_language,
    stock_voice,
    stock_voices,
)
from app.db.session import get_session
from app.models.actor import Actor
from app.models.sangamitra_release import utcnow_naive
from app.models.voice import CloneStatus, VoiceClone, VoiceConsentChallenge

logger = logging.getLogger("sangam.voices")

router = APIRouter(prefix="/voices", tags=["voices"])

PREVIEW_MAX_CHARS = 300
CONSENT_HEAD_SECONDS = 25.0


# ------------------------------------------------------------------ shapes
class VoiceOut(BaseModel):
    id: str
    name: str
    language: str
    gender: Optional[str] = None
    description: str
    kind: str  # "stock" | "cloned"
    status: str  # "ready" | "processing" | "failed"
    preview_url: Optional[str] = None
    speaker_name: Optional[str] = None
    created_at: Optional[datetime] = None


class ConsentScriptIn(BaseModel):
    language: str = Field(..., max_length=8)
    speaker_name: str = Field(..., min_length=2, max_length=80)
    tenant_id: Optional[str] = Field(None, max_length=100)


class ConsentScriptOut(BaseModel):
    challenge_id: uuid.UUID
    language: str
    text: str
    continue_text: str
    expires_at: datetime
    min_seconds: float = MIN_SAMPLE_SECONDS
    max_seconds: float = MAX_SAMPLE_SECONDS
    instructions: str


class PreviewIn(BaseModel):
    voice_id: str = Field(..., max_length=120)
    text: str = Field(..., min_length=1, max_length=PREVIEW_MAX_CHARS)
    language: str = Field(..., max_length=8)
    tenant_id: Optional[str] = Field(None, max_length=100)


def _clone_out(c: VoiceClone) -> VoiceOut:
    return VoiceOut(
        id=CLONE_PREFIX + str(c.id),
        name=c.name,
        language=c.language,
        gender=c.gender,
        description=f"Cloned voice of {c.speaker_name}",
        kind="cloned",
        status=c.status,
        speaker_name=c.speaker_name,
        created_at=c.created_at,
    )


def _language_or_422(value: str) -> str:
    lang = normalise_language(value)
    if not lang:
        raise HTTPException(422, f"language must be one of {sorted(LANGUAGES)}")
    return lang


def _clone_uuid(voice_id: str) -> Optional[uuid.UUID]:
    raw = voice_id[len(CLONE_PREFIX):] if voice_id.startswith(CLONE_PREFIX) else voice_id
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


async def _own_clone(session: AsyncSession, tid: str, voice_id: str) -> VoiceClone:
    cid = _clone_uuid(voice_id)
    clone = None
    if cid is not None:
        clone = await session.get(VoiceClone, cid)
    if clone is None or clone.tenant_id != tid or clone.status == CloneStatus.REVOKED:
        raise HTTPException(404, "Voice not found")
    return clone


async def _limit(key: str, limit: int, window: int) -> None:
    limiter = await request_limiter()
    if not await limiter.allow(key, limit, window):
        raise HTTPException(429, "Too many requests. Wait a minute and try again.")


# ------------------------------------------------------------------ routes
@router.get("", response_model=list[VoiceOut])
async def list_voices(
    language: Optional[str] = Query(None, max_length=8),
    tenant_id: Optional[str] = Query(None, max_length=100),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    """Stock voices for the language, then this business's cloned voices."""
    tid = await resolve_tenant(session, actor, tenant_id)
    lang = _language_or_422(language) if language else None
    out = [VoiceOut(**v.as_api()) for v in stock_voices(lang)]
    stmt = select(VoiceClone).where(
        VoiceClone.tenant_id == tid, VoiceClone.status != CloneStatus.REVOKED
    ).order_by(VoiceClone.created_at.desc())
    clones = (await session.execute(stmt)).scalars().all()
    # A cloned voice speaks every supported language, so it is listed for all.
    out.extend(_clone_out(c) for c in clones if c.status != CloneStatus.FAILED)
    return out


@router.post("/consent-script", response_model=ConsentScriptOut, status_code=201)
async def consent_script(
    body: ConsentScriptIn,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, body.tenant_id)
    lang = _language_or_422(body.language)
    await _limit(f"voice-consent:{actor.id}", 10, 600)
    tenant = await TenantService(session).get(tid)
    business = (tenant.business_name if tenant else None) or actor.name or "this business"
    script = consent.make_script(lang, body.speaker_name, business)
    now = utcnow_naive()
    challenge = VoiceConsentChallenge(
        tenant_id=tid,
        actor_id=actor.id,
        language=lang,
        speaker_name=body.speaker_name.strip(),
        business_name=business,
        code_words=",".join(script.code_words),
        script=script.text,
        created_at=now,
        expires_at=now + timedelta(minutes=settings.voice_consent_ttl_minutes),
    )
    session.add(challenge)
    await session.commit()
    return ConsentScriptOut(
        challenge_id=challenge.id,
        language=script.language,
        text=script.text,
        continue_text=script.continue_text,
        expires_at=challenge.expires_at,
        instructions=(
            "Record one take in a quiet room with only the speaker talking. The speaker reads the "
            "consent text first, then keeps talking naturally (the passage below is fine) for at "
            f"least {MIN_SAMPLE_SECONDS:.0f} seconds. The voice that gives consent is the voice that is cloned."
        ),
    )


@router.post("/clone", response_model=VoiceOut, status_code=201)
async def clone_voice(
    name: str = Form(..., min_length=1, max_length=80),
    language: str = Form(..., max_length=8),
    challenge_id: uuid.UUID = Form(...),
    consent_given: str = Form(..., alias="consent"),
    speaker_is_owner: bool = Form(True),
    gender: Optional[str] = Form(None, max_length=10),
    tenant_id: Optional[str] = Form(None, max_length=100),
    audio: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    """Check the spoken consent at the start of `audio`, then create the voice."""
    tid = await resolve_tenant(session, actor, tenant_id)
    await require_tenant_plan(session, tid)
    lang = _language_or_422(language)
    if consent_given.strip().lower() not in ("true", "1", "yes"):
        raise HTTPException(422, "Confirm that the speaker agreed to have their voice cloned.")
    await _limit(f"voice-clone:{actor.id}", 6, 600)

    challenge = await session.get(VoiceConsentChallenge, challenge_id)
    if challenge is None or challenge.tenant_id != tid:
        raise HTTPException(404, "Consent script not found. Ask for a new one.")
    if challenge.used_at is not None:
        raise HTTPException(409, "This consent script was already used. Ask for a new one.")
    if challenge.expires_at < utcnow_naive():
        raise HTTPException(410, "This consent script has expired. Ask for a new one.")

    active = await session.scalar(
        select(func.count()).select_from(VoiceClone).where(
            VoiceClone.tenant_id == tid, VoiceClone.status == CloneStatus.READY
        )
    )
    if (active or 0) >= settings.voice_clone_limit_per_tenant:
        raise HTTPException(
            409, f"This business already has {active} cloned voices. Delete one before adding another."
        )

    raw = await audio.read()
    try:
        wav_bytes, seconds = await to_wav(raw)
    except AudioError as e:
        raise HTTPException(422, str(e)) from e

    try:
        transcript = await provider.transcribe(head_wav(wav_bytes, CONSENT_HEAD_SECONDS), challenge.language)
    except provider.ProviderError as e:
        logger.warning("consent transcription failed: %s", e)
        raise HTTPException(e.status if e.status != 422 else 502, e.user_message) from e

    check = consent.check_transcript(transcript, challenge.script, tuple(challenge.code_words.split(",")))
    if not check.passed:
        # The script stays usable until it expires so the speaker can try again.
        raise HTTPException(422, check.reason)

    challenge.used_at = utcnow_naive()
    clone = VoiceClone(
        tenant_id=tid,
        created_by=actor.id,
        name=name.strip(),
        language=lang,
        gender=(gender or "").strip().lower() or None,
        speaker_name=challenge.speaker_name,
        speaker_is_owner=speaker_is_owner,
        status=CloneStatus.PROCESSING,
        challenge_id=challenge.id,
        consent_script=challenge.script,
        consent_transcript=transcript[:4000],
        consent_score=check.score,
        sample_sha256=hashlib.sha256(raw).hexdigest(),
        sample_seconds=round(seconds, 2),
    )
    session.add(clone)
    await session.flush()

    try:
        clone.provider_voice_id = await provider.create_voice(
            wav_bytes, name=f"sangam-{tid[:20]}-{clone.id.hex[:8]}", language=lang
        )
        clone.status = CloneStatus.READY
    except provider.ProviderError as e:
        logger.warning("voice create failed for clone %s: %s", clone.id, e)
        clone.status = CloneStatus.FAILED
        clone.failure_reason = e.user_message[:300]
        await session.commit()
        raise HTTPException(e.status if e.status in (422, 503) else 502, e.user_message) from e

    if store.object_store.enabled:
        try:
            clone.sample_object_key = await store.object_store.put_bytes(
                owner=tid, filename=f"{clone.id}.wav", data=wav_bytes,
                content_type="audio/wav", document_id="voice-samples",
            )
        except Exception:
            # The voice works without the stored copy; only the evidence copy is missing.
            logger.exception("could not store the consented sample for clone %s", clone.id)
    await session.commit()
    return _clone_out(clone)


@router.post("/preview")
async def preview_voice(
    body: PreviewIn,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    """Speak a short line in a voice. Returns audio/wav."""
    tid = await resolve_tenant(session, actor, body.tenant_id)
    await require_tenant_plan(session, tid)
    lang = _language_or_422(body.language)
    await _limit(f"voice-preview:{actor.id}", 20, 60)
    try:
        stock = stock_voice(body.voice_id)
        if stock is not None:
            audio = await provider.speak_stock(stock.speaker, body.text, lang)
        else:
            clone = await _own_clone(session, tid, body.voice_id)
            if clone.status != CloneStatus.READY or not clone.provider_voice_id:
                raise HTTPException(409, "This voice is not ready.")
            audio = await provider.speak_clone(clone.provider_voice_id, body.text, lang)
    except provider.ProviderError as e:
        logger.warning("voice preview failed: %s", e)
        raise HTTPException(502, e.user_message) from e
    return Response(content=audio, media_type="audio/wav")


@router.delete("/{voice_id}", status_code=204)
async def delete_voice(
    voice_id: str,
    tenant_id: Optional[str] = Query(None, max_length=100),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    """Revoke a cloned voice. Stock voices cannot be deleted."""
    tid = await resolve_tenant(session, actor, tenant_id)
    if stock_voice(voice_id) is not None:
        raise HTTPException(403, "Stock voices cannot be deleted.")
    clone = await _own_clone(session, tid, voice_id)
    try:
        await provider.delete_voice(clone.provider_voice_id or "")
    except provider.ProviderError as e:
        logger.warning("voice delete failed for clone %s: %s", clone.id, e)
        raise HTTPException(502, e.user_message) from e
    try:
        await store.delete_object(clone.sample_object_key)
    except Exception:
        logger.exception("could not delete the stored sample for clone %s", clone.id)
        raise HTTPException(502, "Could not delete the stored recording. Try again.")
    clone.status = CloneStatus.REVOKED
    clone.revoked_at = utcnow_naive()
    clone.sample_object_key = None
    clone.provider_voice_id = None
    await session.commit()
    return Response(status_code=204)


# ------------------------------------------------------------- call engine
async def resolve_voice(session: AsyncSession, tenant_id: str, voice_id: Optional[str]) -> dict[str, Any]:
    """How the call engine should speak an agent's voice_id.

    Returns ``{"engine": "bulbul", "model": "bulbul:v4-flash", "speaker": ...}``
    or ``{"engine": "sarvam_ivc", "provider_voice_id": "svc-..."}``. An unknown,
    foreign or revoked voice raises LookupError so the caller can fall back to
    the language's default voice instead of speaking in someone else's.
    """
    if not voice_id:
        raise LookupError("no voice")
    stock = stock_voice(voice_id)
    if stock is not None:
        return {"engine": "bulbul", "model": TTS_MODEL, "speaker": stock.speaker, "language": stock.language}
    cid = _clone_uuid(voice_id)
    clone = await session.get(VoiceClone, cid) if cid else None
    if clone is None or clone.tenant_id != tenant_id or clone.status != CloneStatus.READY:
        raise LookupError("voice not available")
    return {"engine": "sarvam_ivc", "provider_voice_id": clone.provider_voice_id, "language": clone.language}
