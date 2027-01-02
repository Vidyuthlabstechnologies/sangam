"""Business-scoped activation and outstanding questions. No identity scans or tokens."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.agent import new_id
from app.models.sangamitra_release import utcnow_naive


class Receptionist(Base):
    __tablename__ = "receptionists"
    tenant_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), unique=True)
    state: Mapped[str] = mapped_column(String(32), default="approved")
    subaccount: Mapped[str | None] = mapped_column(String(80), unique=True)
    number: Mapped[str | None] = mapped_column(String(20), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime)


class OwnerQuestion(Base):
    __tablename__ = "owner_questions"
    __table_args__ = (UniqueConstraint("agent_id", "normalized"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    agent_id: Mapped[str] = mapped_column(String(36), index=True)
    question: Mapped[str] = mapped_column(String(220))
    normalized: Mapped[str] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)


class ReservedNumber(Base):
    """A permanent inventory hold, independent of the customer's personal record."""

    __tablename__ = "receptionist_number_holds"
    number: Mapped[str] = mapped_column(String(20), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive)
