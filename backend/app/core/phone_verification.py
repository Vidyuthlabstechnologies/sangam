"""Prove a test number is the owner's: call it, read a code, have it typed back."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.phone_verification import PhoneVerification
from app.models.sangamitra_release import utcnow_naive

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5


def _hash(tenant_id: str, phone: str, code: str) -> str:
    return hashlib.sha256(f"{tenant_id}|{phone}|{code}".encode()).hexdigest()


async def _row(session: AsyncSession, tenant_id: str, phone: str) -> PhoneVerification | None:
    return await session.scalar(
        select(PhoneVerification).where(
            PhoneVerification.tenant_id == tenant_id, PhoneVerification.phone == phone
        )
    )


async def is_verified(session: AsyncSession, tenant_id: str, phone: str) -> bool:
    row = await _row(session, tenant_id, phone)
    return row is not None and row.verified_at is not None


async def new_code(session: AsyncSession, tenant_id: str, phone: str) -> str:
    """Store a fresh 6-digit code for this number and return it. Commits."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    row = await _row(session, tenant_id, phone)
    if row is None:
        row = PhoneVerification(tenant_id=tenant_id, phone=phone)
        session.add(row)
    row.code_hash = _hash(tenant_id, phone, code)
    row.expires_at = utcnow_naive() + CODE_TTL
    row.attempts = 0
    await session.commit()
    return code


async def check_code(session: AsyncSession, tenant_id: str, phone: str, code: str) -> bool:
    """True once the right code comes back in time. Five wrong tries spend the code. Commits."""
    row = await _row(session, tenant_id, phone)
    if row is None or not row.code_hash or not row.expires_at or row.expires_at <= utcnow_naive():
        return False
    if row.attempts >= MAX_ATTEMPTS:
        return False
    row.attempts += 1
    ok = hmac.compare_digest(row.code_hash, _hash(tenant_id, phone, code))
    if ok:
        row.verified_at = utcnow_naive()
        row.code_hash = None
    await session.commit()
    return ok


def code_call(phone: str, code: str) -> dict[str, Any]:
    """The engine's POST /calls body: a fixed script, nothing the business wrote."""
    spoken = ", ".join(code)
    return {
        "to": phone,
        "agent": {
            "business": "Sangamitra",
            "language": "en",
            "first_line": (
                f"This is an automated AI call from Sangamitra. Your code is {spoken}. "
                f"Again, {spoken}."
            ),
            "instructions": (
                f"You rang only to read out the verification code {spoken}. "
                "If asked, say it again, digit by digit. Discuss nothing else, then say goodbye."
            ),
            "max_call_seconds": 60,
        },
    }
