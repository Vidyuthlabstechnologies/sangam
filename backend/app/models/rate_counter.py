from __future__ import annotations

from sqlalchemy import BigInteger, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RateCounter(Base):
    """One limit's current window. Keys can name a phone, so only a keyed hash is kept,
    and rows are deleted once their window has passed."""

    __tablename__ = "rate_counters"

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)  # unix seconds
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
