"""Saved versions of an agent, so a change can be tried first and undone later.

The ``agents`` row is always what callers get; the call engine reads only that.
A version is a full copy of the agent's behaviour. One that has never been
applied (``applied_at`` empty) is a draft: it can be tested and published, and
publishing copies it onto the agent row. One that has been applied can be
published again, which is how a business goes back. ``live_at`` says callers
have had it, so going back to it needs no new checks.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


class AgentVersion(Base):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "number", name="uq_agent_version_number"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    # The agent's version when this draft was written. Publishing a draft made
    # from an older agent would silently undo newer edits, so it is refused.
    base_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # created | edit | voice | rollback | baseline
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="edit")
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    # The owner's own words behind this version (typed, or transcribed).
    said: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    live_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
