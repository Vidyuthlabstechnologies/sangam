"""Subscriptions, invoices and checkouts.

One subscription row per business (tenant). Minutes are counted on the row for
the current period and reset when the period rolls over; the closed period's
count is kept on the invoice that bills it.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


class SubscriptionStatus:
    PENDING_PAYMENT = "pending_payment"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    CANCELED = "canceled"


class InvoiceStatus:
    OPEN = "open"
    PAID = "paid"
    VOID = "void"


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    plan_id: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=SubscriptionStatus.PENDING_PAYMENT)
    current_period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    current_period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    scheduled_plan_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    period_minutes_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    carried_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    setup_fee_paid_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="test")
    provider_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False)


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    subscription_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False, default="renewal")  # signup|upgrade|renewal|final
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=InvoiceStatus.OPEN)
    period_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lines: Mapped[list] = mapped_column(JSON, default=list)
    subtotal_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gst_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Applied when paid: plan to activate (signup) so payment, not the click, activates it.
    activates_plan_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    buyer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    buyer_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    provider_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Checkout(Base):
    """One attempt to pay one invoice through the payment provider."""

    __tablename__ = "billing_checkouts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_ref: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")  # open|paid|failed
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
