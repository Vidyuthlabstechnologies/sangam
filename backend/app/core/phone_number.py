"""A business's own phone number, with nobody at our end stepping in.

1. The business gets a Vobiz sub-account and verifies itself on Vobiz's page.
2. Once that has passed and its plan is paid, we rent a number, give it to the
   sub-account and point it at the call engine.
3. The call engine asks for the number and the sub-account keys per call.

Vobiz's webhook is only a nudge: the status is always read back from Vobiz,
and the scheduler reads it again while a check is still open.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.billing import plan_is_active
from app.core.tenants import TenantService
from app.core.vobiz import VobizClient
from app.models.phone_line import PhoneLine
from app.models.sangamitra_release import (
    TenantAgentProfile,
    TenantWalletModel,
    utcnow_naive,
)
from app.models.vobiz_account import KycStatus, VobizAccount

logger = logging.getLogger("sangam.phone_number")

# The kinds of business Vobiz verifies, and what our signup form calls them.
BUSINESS_TYPES = (
    "individual", "proprietorship", "private_limited", "llp", "partnership",
    "public_limited", "trust", "society", "huf", "government",
)
FROM_SETUP = {"individual": "individual", "proprietor": "proprietorship", "company": "private_limited"}

# A newly rented number cannot place calls for about two minutes.
NUMBER_SETTLE = timedelta(minutes=2)
POLL_EVERY = timedelta(minutes=2)
CLAIM_FOR = timedelta(minutes=3)
# Vobiz charges a fee for giving up an 080 number in its first six months.
MINIMUM_RENTAL = timedelta(days=185)


def now():
    return utcnow_naive()


# ---- the sub-account token at rest ------------------------------------------


def _key() -> str:
    key = (settings.vobiz_token_key or "").strip()
    if not key and settings.use_fixtures:
        key = "fixture-only-key"
    if not key:
        raise HTTPException(status_code=503, detail="Phone numbers are not set up yet")
    return key


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(_key().encode()).digest()))


def _token(row: VobizAccount) -> str:
    try:
        return _fernet().decrypt((row.token_encrypted or "").encode()).decode()
    except InvalidToken as exc:
        logger.error("The stored Vobiz token for account %s cannot be read with VOBIZ_TOKEN_KEY", row.id)
        raise HTTPException(status_code=503, detail="Phone numbers are not set up correctly") from exc


def webhook_token(tenant_id: str) -> str:
    return hmac.new(_key().encode(), f"vobiz-kyc:{tenant_id}".encode(), hashlib.sha256).hexdigest()


# ---- reading --------------------------------------------------------------


async def get(session: AsyncSession, tenant_id: str) -> VobizAccount | None:
    return await session.scalar(select(VobizAccount).where(VobizAccount.tenant_id == tenant_id))


def _paid(tenant: TenantWalletModel | None) -> bool:
    return not settings.billing_enforce or plan_is_active(tenant)


def state(row: VobizAccount | None, tenant: TenantWalletModel | None) -> str:
    if row is None:
        return "not_started"
    if row.number_ready_at is not None:
        return "ready" if row.number_bought_at and now() - row.number_bought_at >= NUMBER_SETTLE else "setting_up"
    if row.kyc_status == KycStatus.FAILED:
        return "identity_check_failed"
    if row.kyc_status != KycStatus.VERIFIED or not row.calls_allowed:
        return "identity_check_pending"
    return "setting_up" if _paid(tenant) else "payment_needed"


_MESSAGES = {
    "not_started": "Verify your business to get your own number.",
    "identity_check_pending": "Vobiz is checking your documents.",
    "identity_check_failed": "The check did not pass. Open it again and upload the documents once more.",
    "payment_needed": "Your business is verified. Choose a plan to get your number.",
    "setting_up": "Your number is being set up. This takes a few minutes.",
    "ready": "Your number is ready.",
}
_DOCUMENT_NAMES = {"pan": "PAN", "gst": "GST", "cin": "CIN", "aadhaar": "Aadhaar"}


def view(row: VobizAccount | None, tenant: TenantWalletModel | None) -> dict[str, Any]:
    status = state(row, tenant)
    failed = [_DOCUMENT_NAMES.get(d, d) for d in (row.failed_documents if row else [])]
    message = _MESSAGES[status]
    if status == "identity_check_failed" and failed:
        message = f"The check did not pass for your {' and '.join(failed)}. Open it again and try once more."
    return {
        "status": status,
        "message": message,
        "number": row.number if row and row.number_ready_at else None,
        "business_type": row.business_type if row else None,
        "failed_documents": failed,
        # The app warns the owner with this date (UTC) until they have a plan again.
        "release_on": release_on(row, tenant),
    }


async def for_engine(session: AsyncSession, tenant_id: str) -> dict[str, Any]:
    """What the call engine needs to place this business's calls."""
    row = await get(session, tenant_id)
    if row is None:
        return {"status": "none"}
    tenant = await TenantService(session).get(tenant_id)
    status = state(row, tenant)
    if status != "ready":
        return {"status": "blocked", "reason": _MESSAGES[status]}
    return {"status": "ready", "caller_id": row.number, "auth_id": row.sub_auth_id, "auth_token": _token(row)}


# ---- one worker at a time ------------------------------------------------------


async def _claim(session: AsyncSession, row: VobizAccount) -> bool:
    """Take the row before a step that must not run twice (it costs money)."""
    result = await session.execute(
        update(VobizAccount)
        .where(
            VobizAccount.id == row.id,
            or_(VobizAccount.claimed_until.is_(None), VobizAccount.claimed_until < now()),
        )
        .values(claimed_until=now() + CLAIM_FOR)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if getattr(result, "rowcount", 0) != 1:
        return False
    await session.refresh(row)
    return True


async def _release(session: AsyncSession, row: VobizAccount) -> None:
    row.claimed_until = None
    await session.commit()


# ---- signup and the identity check ------------------------------------------


def _tagged(email: str, tenant_id: str) -> str:
    """Vobiz wants an address per sub-account: a plus tag keeps it the owner's."""
    local, _, domain = email.strip().partition("@")
    tag = hashlib.sha256(tenant_id.encode()).hexdigest()[:8]
    return f"{local.split('+')[0]}+sangam{tag}@{domain}"


async def start(
    session: AsyncSession,
    tenant_id: str,
    *,
    business_type: str,
    business_name: str,
    email: str,
    base_url: str,
) -> tuple[VobizAccount, str | None]:
    """Open (or reopen) the identity check. Returns the row and the Vobiz page.

    The page is None once the business is verified.
    """
    _key()  # Fail before creating anything we could not store.
    row = await get(session, tenant_id)
    if row is None:
        if business_type not in BUSINESS_TYPES:
            raise HTTPException(status_code=422, detail="Choose what kind of business this is")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or ""):
            raise HTTPException(status_code=422, detail="Add an email address for the identity check")
        row = VobizAccount(
            tenant_id=tenant_id,
            business_type=business_type,
            business_name=(business_name or "Business")[:120],
            email=_tagged(email, tenant_id),
        )
        session.add(row)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            row = await get(session, tenant_id)
            if row is None:
                raise

    if not row.sub_auth_id:
        if not await _claim(session, row):
            raise HTTPException(status_code=409, detail="Your phone account is being set up. Try again shortly.")
        try:
            if not row.sub_auth_id:
                # Nothing exists at Vobiz yet, so a corrected form is taken.
                if business_type in BUSINESS_TYPES:
                    row.business_type = business_type
                auth_id, token = await VobizClient().create_sub_account(
                    name=row.business_name, email=row.email, business_type=row.business_type
                )
                row.sub_auth_id = auth_id
                row.token_encrypted = _fernet().encrypt(token.encode()).decode()
        finally:
            await _release(session, row)

    if row.kyc_status == KycStatus.VERIFIED:
        return row, None
    query = f"tenant={tenant_id}&t={webhook_token(tenant_id)}"
    page = await VobizClient().start_kyc(
        row.sub_auth_id,
        redirect_url=f"{base_url}/onboarding/phone/done",
        webhook_url=f"{base_url}/onboarding/phone/webhook?{query}",
    )
    row.kyc_status = KycStatus.PENDING
    row.failed_documents = []
    row.checked_at = now()
    await session.commit()
    return row, page


async def refresh(session: AsyncSession, row: VobizAccount) -> None:
    """Read the identity check from Vobiz, then take the number as far as it can go."""
    if row.number_ready_at is not None or not row.sub_auth_id:
        return
    row.checked_at = now()
    try:
        if row.kyc_status != KycStatus.VERIFIED or not row.calls_allowed:
            client = VobizClient()
            row.kyc_status, row.failed_documents = await client.kyc_status(row.sub_auth_id)
            if row.kyc_status == KycStatus.VERIFIED:
                row.calls_allowed = await client.calls_allowed(row.sub_auth_id)
        row.last_error = ""
    except HTTPException as exc:
        row.last_error = str(exc.detail)[:200]
    await session.commit()
    await provision(session, row)


# ---- the number ----------------------------------------------------------------


async def provision(session: AsyncSession, row: VobizAccount) -> None:
    """Rent and hand over the number, once verified and paid. Safe to call again.

    Each step is saved as it is done, so a failure picks up where it stopped.
    A failure is recorded on the row and not raised: payment stays recorded.
    """
    tenant = await TenantService(session).get_or_create(row.tenant_id)
    verified = row.kyc_status == KycStatus.VERIFIED and row.calls_allowed
    if row.number_ready_at is not None or not verified or not _paid(tenant):
        return
    if not await _claim(session, row):
        return
    try:
        if row.number_ready_at is None:
            await _hand_over(session, row, tenant)
            row.last_error = ""
    except HTTPException as exc:
        logger.warning("Number for account %s is not ready: %s", row.id, exc.detail)
        row.last_error = str(exc.detail)[:200]
    finally:
        await _release(session, row)


async def _hand_over(session: AsyncSession, row: VobizAccount, tenant: TenantWalletModel) -> None:
    client = VobizClient()
    engine = (settings.call_engine_url or "").strip().rstrip("/")
    if not engine and not settings.use_fixtures:
        raise HTTPException(status_code=503, detail="Calls are not set up yet")

    if not row.number:
        # Saved before it is rented, so a lost reply is not paid for twice.
        row.number = await client.find_number(row.tenant_id)
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            # The caller goes on using both after this.
            await session.refresh(row)
            await session.refresh(tenant)
            raise HTTPException(status_code=409, detail="That number was just taken") from exc

    if row.number_bought_at is None:
        if await client.owner_of(row.number) is None:
            try:
                await client.buy_number(row.number)
            except HTTPException:
                if await client.owner_of(row.number) is None:
                    row.number = None  # not ours: pick another next time
                    await session.commit()
                raise
        row.number_bought_at = now()
        await session.commit()

    sub = str(row.sub_auth_id)
    if not row.number_assigned:
        if await client.owner_of(row.number) != sub:
            await client.assign_number(row.number, sub)
        row.number_assigned = True
        await session.commit()

    keys = (sub, _token(row))
    if not row.application_id:
        row.application_id = await client.create_application(
            keys,
            name=f"sangam-{row.id}",
            answer_url=f"{engine}/vobiz/inbound",
            hangup_url=f"{engine}/vobiz/inbound/hangup",
        )
        await session.commit()
    await client.attach_number(keys, row.number, row.application_id)

    row.number_ready_at = now()
    tenant.assigned_did = row.number
    tenant.caller_id = row.number
    profile = await session.scalar(
        select(TenantAgentProfile).where(TenantAgentProfile.tenant_id == row.tenant_id)
    )
    if profile is not None:
        profile.assigned_did = row.number
    await session.commit()


async def refresh_due(session: AsyncSession, limit: int = 20) -> int:
    """Scheduler: look again at every signup that is not finished."""
    rows = (
        await session.scalars(
            select(VobizAccount)
            .where(
                VobizAccount.number_ready_at.is_(None),
                VobizAccount.sub_auth_id.is_not(None),
                or_(VobizAccount.checked_at.is_(None), VobizAccount.checked_at <= now() - POLL_EVERY),
            )
            .order_by(VobizAccount.checked_at)
            .limit(limit)
        )
    ).all()
    for row in rows:
        await refresh(session, row)
    return len(rows)


async def forget(session: AsyncSession, tenant_id: str) -> bool:
    """Account deletion: drop personal details and keys.

    A rented number keeps its row, so we still know what we are paying for.
    """
    row = await get(session, tenant_id)
    if row is None:
        return False
    if row.number is None:
        await session.delete(row)
    else:
        row.business_name = ""
        row.email = ""
        row.token_encrypted = None
        row.sub_auth_id = None
        # A new signup gets a new sub-account, which needs its own hand-over.
        row.application_id = None
        row.number_assigned = False
        row.number_ready_at = None
    return True


# ---- giving a number back ------------------------------------------------------


async def _in_use(session: AsyncSession, row: VobizAccount) -> bool:
    """Forgotten rows have no sub-account: their business deleted its account."""
    return bool(row.sub_auth_id) and _paid(await TenantService(session).get(row.tenant_id))


def _release_due(row: VobizAccount) -> datetime | None:
    """When an unpaid number may be given back. None while nothing is counting down."""
    days = settings.number_release_after_days
    if days <= 0 or row.unpaid_since is None or row.number_bought_at is None:
        return None
    return max(row.unpaid_since + timedelta(days=days), row.number_bought_at + MINIMUM_RENTAL)


def release_on(row: VobizAccount | None, tenant: TenantWalletModel | None) -> str | None:
    due = _release_due(row) if row is not None and row.sub_auth_id and not _paid(tenant) else None
    return max(due, now()).date().isoformat() if due else None


async def release_unused(session: AsyncSession, limit: int = 20) -> int:
    """Scheduler: stop renting numbers nobody has paid for in a while. Returns how many."""
    if settings.number_release_after_days <= 0:
        return 0
    rented = (
        await session.scalars(select(VobizAccount).where(VobizAccount.number_bought_at.is_not(None)))
    ).all()
    for row in rented:
        if await _in_use(session, row):
            row.unpaid_since = None
        elif row.unpaid_since is None:
            row.unpaid_since = now()
    await session.commit()

    due = [row for row in rented if (when := _release_due(row)) and when <= now()]
    released = 0
    # Longest untouched first, so numbers Vobiz keeps refusing do not hold up the rest.
    for row in sorted(due, key=lambda r: r.updated_at)[:limit]:
        if not await _claim(session, row):
            continue
        try:
            if not await _in_use(session, row):  # paid since we looked?
                await _give_back(session, row)
                released += 1
        except HTTPException as exc:
            logger.warning("Number for account %s is not released yet: %s", row.id, exc.detail)
            row.last_error = str(exc.detail)[:200]
        finally:
            await _release(session, row)
    return released


async def _give_back(session: AsyncSession, row: VobizAccount) -> None:
    client, number = VobizClient(), str(row.number)
    held = await client.holding(number)
    if held is None and not settings.use_fixtures:
        # Keep the row: it is our only record of what we may be paying for.
        raise HTTPException(status_code=502, detail="Vobiz does not list this number")
    if held is not None and held[1] not in ("pending_release", "released"):
        if held[0] != client.auth_id:
            # Saved first: if they pay again before this is done, the number is handed over anew.
            row.number_assigned = False
            row.number_ready_at = None
            await session.commit()
            await client.unassign_number(number)
        try:
            await client.release_number(number)
        except HTTPException:
            # The reply may have been lost after Vobiz did it.
            again = await client.holding(number)
            if again is None or again[1] not in ("pending_release", "released"):
                raise

    tenant = await TenantService(session).get(row.tenant_id)
    if tenant is not None:
        tenant.assigned_did = None if tenant.assigned_did == number else tenant.assigned_did
        tenant.caller_id = None if tenant.caller_id == number else tenant.caller_id
    profile = await session.scalar(
        select(TenantAgentProfile).where(TenantAgentProfile.tenant_id == row.tenant_id)
    )
    if profile is not None and profile.assigned_did == number:
        profile.assigned_did = None
    # Someone else may rent this number next; their callers must not reach this business.
    await session.execute(
        update(PhoneLine)
        .where(PhoneLine.forward_to_number == number, PhoneLine.deleted_at.is_(None))
        .values(deleted_at=now(), enabled=False)
    )
    row.number = row.number_bought_at = row.number_ready_at = row.unpaid_since = None
    row.number_assigned = False
    row.last_error = ""
    logger.info("Released the number of account %s", row.id)
