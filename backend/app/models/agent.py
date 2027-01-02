"""Agents a business builds in the app, and the calls they handle.

The contract for these tables and their routes is docs/contracts/AGENT_API.md.
Before this, an agent lived in Sarvam's dashboard (see samvaad.py). These rows
are the agent record for our own call engine, whatever engine places the call.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


def new_id() -> str:
    return str(uuid.uuid4())


class AgentStatus:
    DRAFT = "draft"
    LIVE = "live"
    ARCHIVED = "archived"
    ALL = frozenset({DRAFT, LIVE, ARCHIVED})


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # What the owner told the builder about the business, kept so the builder
    # can write the agent again later from the same words.
    business_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    business_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    template: Mapped[str] = mapped_column(String(40), nullable=False, default="custom")
    direction: Mapped[str] = mapped_column(String(10), nullable=False, default="both")
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="hi")
    extra_languages: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    first_line: Mapped[str | None] = mapped_column(String(400), nullable=True)
    greeting: Mapped[str | None] = mapped_column(String(400), nullable=True)
    voice_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    voice_settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # Speak the caller's local dialect (app/core/dialects/live.py): "auto"
    # (from where the call goes), "off", or a dialect pack id. Null = auto.
    dialect_mode: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Whether the voice follows the dialect: "auto" (only when no voice was
    # chosen), "match" or "keep". A cloned voice is always kept. Null = auto.
    dialect_voice: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # [{label, value}]: said word for word, and the only prices or numbers the
    # agent may state.
    facts: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    knowledge: Mapped[str] = mapped_column(Text, nullable=False, default="")
    connectors: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    transfer_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    handover_rules: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # "emergency_only": a caller is put through only in an emergency, anything
    # else is taken as a message. Null or "any": whenever they ask for a person.
    handover_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    record_calls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_call_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default=AgentStatus.DRAFT)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )


class AgentCallStatus:
    QUEUED = "queued"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    TRANSFERRED = "transferred"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED = "failed"
    TERMINAL = frozenset({COMPLETED, TRANSFERRED, NO_ANSWER, BUSY, FAILED})


class AgentCall(Base):
    """One phone call, browser test or text test handled by an agent."""

    __tablename__ = "agent_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    agent_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    direction: Mapped[str] = mapped_column(String(10), nullable=False)  # inbound | outbound | test
    channel: Mapped[str] = mapped_column(String(16), nullable=False, default="phone")  # phone | web_test | text_test
    engine: Mapped[str] = mapped_column(String(16), nullable=False, default="own")  # own | samvaad | text
    # The engine's own id (Plivo call uuid). Unique, so a retried start is one call.
    engine_call_id: Mapped[str | None] = mapped_column(String(100), unique=True, index=True, nullable=True)
    campaign_contact_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    from_number_masked: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    to_number_masked: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    # Full numbers: needed for a do-not-call entry or a callback. Never returned
    # in lists; wiped with the transcript after the retention period.
    from_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="hi")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=AgentCallStatus.QUEUED)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    billed_phone_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hangup_cause: Mapped[str | None] = mapped_column(String(80), nullable=True)
    transcript: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    outcome: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    handover: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    recording_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    recording_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    usage: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    cost_paise: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # {"start": {id, language, confidence, sources}, "switches": [...], "final": {...}}
    dialect: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, index=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )


class AgentToolCall(Base):
    """A tool the model asked for during a call, and what it returned."""

    __tablename__ = "agent_tool_calls"
    __table_args__ = (UniqueConstraint("call_id", "name", "args_hash", name="uq_agent_tool_call_once"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    call_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
