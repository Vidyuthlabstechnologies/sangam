"""Incoming-call lines: a business's own number forwarded to a Plivo number we own.

Each line needs its own Plivo number. A forwarded call arrives on that number,
and the number alone tells the call engine which business and agent answer it
(GET /internal/lines/by-number/{digits}). Admins stock the pool of Plivo numbers
(plivo_numbers); POST /lines takes a free one and DELETE /lines/{id} frees it.
Routes are in app/api/lines.py.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


def _new_id() -> str:
    return str(uuid.uuid4())


class LineStatus:
    # Created; no forwarded call has arrived yet, so forwarding is not proven.
    WAITING = "waiting_for_forwarding"
    # A forwarded call reached our number.
    ACTIVE = "active"
    # A call arrived but the line's agent is missing or archived.
    ERROR = "error"


class PhoneLine(Base):
    __tablename__ = "phone_lines"
    # One live line per Plivo number. Deleted lines keep their row (and number)
    # for history, so the uniqueness covers only lines that are not deleted.
    __table_args__ = (
        Index(
            "uq_phone_lines_forward_to_live",
            "forward_to_number",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    # The business's own number (E.164, +91...), the one its customers dial.
    business_number: Mapped[str] = mapped_column(String(20), nullable=False)
    # Our Plivo number the business forwards to (E.164).
    forward_to_number: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    agent_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=LineStatus.WAITING)
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PlivoNumber(Base):
    """A Plivo number we own. Free while assigned_line_id is null."""

    __tablename__ = "plivo_numbers"

    number: Mapped[str] = mapped_column(String(20), primary_key=True)  # E.164
    assigned_line_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
