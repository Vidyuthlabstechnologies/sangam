"""What a business told us when it signed up.

Only what the app needs is kept. Uploaded documents are read and thrown away:
no file, no scanned text, and never an Aadhaar number. A PAN is kept masked.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.sangamitra_release import utcnow_naive


class BusinessSetup(Base):
    __tablename__ = "business_setups"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    legal: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    handoff: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    documents: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )
