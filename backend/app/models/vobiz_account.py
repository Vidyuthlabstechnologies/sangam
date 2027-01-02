"""A business's own Vobiz sub-account and number (self-serve signup).

The sub-account's auth token is stored encrypted (app/core/phone_number.py).
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


class KycStatus:
    PENDING = "pending"
    PARTIAL = "partial"
    VERIFIED = "verified"
    FAILED = "failed"


class VobizAccount(Base):
    __tablename__ = "vobiz_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    business_type: Mapped[str] = mapped_column(String(24), nullable=False)
    business_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(256), nullable=False)

    # The sub-account (SA_...). Empty until Vobiz has created it.
    sub_auth_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    kyc_status: Mapped[str] = mapped_column(String(16), nullable=False, default=KycStatus.PENDING)
    failed_documents: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    calls_allowed: Mapped[bool] = mapped_column(default=False, nullable=False)

    # The number, and how far giving it to the business has got.
    number: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)  # E.164
    number_bought_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    number_assigned: Mapped[bool] = mapped_column(default=False, nullable=False)
    application_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    number_ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # When we first saw that nobody pays for the number (phone_number.release_unused).
    unpaid_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # One worker at a time buys and assigns: whoever sets this holds the claim.
    claimed_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )
