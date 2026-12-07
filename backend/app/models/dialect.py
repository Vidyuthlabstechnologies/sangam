"""Which dialect each call opened in, what the caller actually spoke, and the
opt-in corpus for later fine-tuning.

People are referred to by ``phone_key``: an HMAC of tenant and number under the
server secret, so this table holds no phone numbers and one business's key is
useless to another. DPDP erasure and tenant deletion remove both tables' rows.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


class DialectObservation(Base):
    __tablename__ = "dialect_observations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    phone_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    # SamvaadCallAttempt.id for live calls; null for simulations.
    call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True, nullable=True)
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True, nullable=True)
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # What we opened with, and why.
    prior_dialect: Mapped[str | None] = mapped_column(String(40), nullable=True)
    prior_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    prior_sources: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    opening_language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # What the caller spoke: from the agent's caller_dialect, else our classifier.
    detected_dialect: Mapped[str | None] = mapped_column(String(40), nullable=True)
    detected_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    detected_by: Mapped[str | None] = mapped_column(String(16), nullable=True)  # agent | classifier
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="dialing")
    succeeded: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, index=True, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DialectCorpusSample(Base):
    """A redacted conversation kept for fine-tuning, only for businesses that opted in."""

    __tablename__ = "dialect_corpus_samples"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    phone_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    observation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True, nullable=False)
    dialect: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    turns: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, index=True, nullable=False)
