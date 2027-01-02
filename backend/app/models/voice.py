"""Cloned voices and the recorded consent behind each one.

A business may give its agent a cloned voice only of a person who said, on the
recording itself, that they allow it. The consent is a one-time challenge: the
app asks for a short script with two random code words, the speaker reads it
aloud at the start of the voice sample, and the server checks the transcript
before the voice is created at the provider. An old clip of someone (a film,
a speech, a WhatsApp note) cannot carry this business's name and today's code
words, so it cannot pass.

The audio is kept only while the voice exists; revoking the voice deletes it at
the provider and in storage. The consent record (script, transcript, audio hash,
who uploaded it and when) stays as evidence that consent was given.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


class CloneStatus:
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    REVOKED = "revoked"


class VoiceConsentChallenge(Base):
    """A consent script issued to one business for one speaker, usable once."""

    __tablename__ = "voice_consent_challenges"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False)
    speaker_name: Mapped[str] = mapped_column(String(80), nullable=False)
    business_name: Mapped[str] = mapped_column(String(200), nullable=False)
    code_words: Mapped[str] = mapped_column(String(120), nullable=False)
    script: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class VoiceClone(Base):
    __tablename__ = "voice_clones"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False)
    gender: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    speaker_name: Mapped[str] = mapped_column(String(80), nullable=False)
    # True when the signed-in owner is the speaker; false when they recorded
    # someone else who read the consent script themselves.
    speaker_is_owner: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=CloneStatus.PROCESSING, nullable=False)
    failure_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    provider: Mapped[str] = mapped_column(String(32), default="sarvam_ivc", nullable=False)
    provider_voice_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Consent evidence.
    challenge_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    consent_script: Mapped[str] = mapped_column(Text, nullable=False)
    consent_transcript: Mapped[str] = mapped_column(Text, nullable=False, default="")
    consent_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    sample_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    sample_seconds: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    sample_object_key: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
