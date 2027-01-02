"""Getting a business its own phone number (app/core/phone_number.py).

  GET  /onboarding/phone          where the signup has got to
  POST /onboarding/phone          start: returns the Vobiz identity check page
  POST /onboarding/phone/retry    open a new identity check page
  POST /onboarding/phone/webhook  Vobiz says a check finished (signed address)
  GET  /onboarding/phone/done     where Vobiz sends the business afterwards
  GET  /internal/phone-number     call engine only: the number and keys to use
"""
from __future__ import annotations

import hmac
import logging
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.internal_auth import require_call_engine_secret
from app.api.onboarding import resolve_tenant
from app.config import settings
from app.core import business_setup, phone_number
from app.core.rate_limit import _memory as _rate_window
from app.core.tenants import TenantService
from app.db.session import get_session
from app.models.actor import Actor

logger = logging.getLogger("sangam.phone_number")

router = APIRouter(prefix="/onboarding/phone", tags=["onboarding"])
internal_router = APIRouter(
    prefix="/internal",
    tags=["internal"],
    dependencies=[Depends(require_call_engine_secret)],
    include_in_schema=False,
)

PAGES_PER_HOUR = 10
# The app polls while the check is open; Vobiz is asked at most this often.
APP_REFRESH_EVERY = timedelta(seconds=20)
WEBHOOK_REFRESH_EVERY = timedelta(seconds=5)


class PhoneIn(BaseModel):
    business_type: str | None = Field(None, max_length=24)
    email: str | None = Field(None, max_length=256)
    tenant_id: str | None = Field(None, max_length=100)


def _base_url(request: Request) -> str:
    return (settings.public_base_url or "").strip().rstrip("/") or str(request.base_url).rstrip("/")


async def _details(session: AsyncSession, tenant_id: str) -> tuple[str | None, str | None]:
    """(business type as Vobiz names it, business name) from the signup form."""
    row = await business_setup.get(session, tenant_id)
    legal = (row.legal or {}) if row else {}
    details = (row.details or {}) if row else {}
    return (
        phone_number.FROM_SETUP.get(str(legal.get("business_type") or "")),
        legal.get("legal_name") or details.get("business_name"),
    )


async def _out(session: AsyncSession, tenant_id: str, page: str | None = None) -> dict[str, Any]:
    row = await phone_number.get(session, tenant_id)
    tenant = await TenantService(session).get(tenant_id)
    suggested, _ = await _details(session, tenant_id)
    return {
        "tenant_id": tenant_id,
        **phone_number.view(row, tenant),
        "suggested_business_type": suggested,
        "business_types": list(phone_number.BUSINESS_TYPES),
        "verification_url": page,
    }


@router.get("")
async def status(
    tenant_id: str | None = None,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    row = await phone_number.get(session, tid)
    if row is not None and (row.checked_at is None or row.checked_at <= phone_number.now() - APP_REFRESH_EVERY):
        await phone_number.refresh(session, row)
    return await _out(session, tid)


async def _open_check(
    body: PhoneIn, request: Request, actor: Actor, session: AsyncSession, *, retry: bool
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, body.tenant_id)
    if retry and await phone_number.get(session, tid) is None:
        raise HTTPException(status_code=404, detail="Start the identity check first")
    if not _rate_window.allow(f"phone:check:{tid}", PAGES_PER_HOUR, 3600):
        raise HTTPException(status_code=429, detail="Too many tries, try again in an hour")
    suggested, name = await _details(session, tid)
    tenant = await TenantService(session).get_or_create(tid, owner_actor_id=actor.id)
    await session.commit()
    _, page = await phone_number.start(
        session,
        tid,
        business_type=(body.business_type or suggested or "").strip(),
        business_name=name or tenant.business_name or actor.name,
        email=(body.email or actor.email or "").strip(),
        base_url=_base_url(request),
    )
    return await _out(session, tid, page)


@router.post("")
async def start(
    body: PhoneIn,
    request: Request,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _open_check(body, request, actor, session, retry=False)


@router.post("/retry")
async def retry(
    body: PhoneIn,
    request: Request,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _open_check(body, request, actor, session, retry=True)


@router.post("/webhook", include_in_schema=False)
async def webhook(
    tenant: str = Query(..., max_length=100),
    t: str = Query(..., max_length=128),
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    """Only a nudge: nothing in the body is read, the status comes from Vobiz."""
    if not hmac.compare_digest(phone_number.webhook_token(tenant).encode(), t.encode()):
        raise HTTPException(status_code=403, detail="Bad token")
    row = await phone_number.get(session, tenant)
    if row is not None and (row.checked_at is None or row.checked_at <= phone_number.now() - WEBHOOK_REFRESH_EVERY):
        await phone_number.refresh(session, row)
    return {"ok": True}


_DONE_PAGE = (
    "<!doctype html><html lang='en'><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<title>Sangam</title><body style='font-family:sans-serif;text-align:center;padding:48px 24px'>"
    "<h2>Thank you</h2><p>Go back to Sangam. It shows your number once the check has passed.</p>"
    "</body></html>"
)


@router.get("/done", include_in_schema=False, response_class=HTMLResponse)
async def done() -> str:
    return _DONE_PAGE


@internal_router.get("/phone-number")
async def engine_phone_number(
    tenant_id: str = Query(..., max_length=100), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    return await phone_number.for_engine(session, tenant_id)
