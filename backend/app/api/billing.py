"""Store billing and post-payment number rental.

The app completes Play or Apple checkout, then sends the purchase token here.
We verify with the store, mark the business paid, and only then rent a Vobiz DID.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.core import phone_number, refunds
from app.core.billing import (
    PLANS,
    plan_is_active,
    record_verified_purchase,
    require_paid_plan,
    verify_apple_purchase,
    verify_play_purchase,
)
from app.core.tenants import TenantService
from app.db.session import get_session
from app.models.actor import Actor

router = APIRouter(prefix="/billing", tags=["billing"])


class PlayVerifyRequest(BaseModel):
    product_id: str = Field(..., max_length=64)
    purchase_token: str = Field(..., max_length=4096)
    tenant_id: Optional[str] = None


class AppleVerifyRequest(BaseModel):
    product_id: str = Field(..., max_length=64)
    transaction_id: str = Field(..., max_length=128)
    tenant_id: Optional[str] = None


class AppleNotification(BaseModel):
    signedPayload: str = Field(..., max_length=100_000)


class ProvisionRequest(BaseModel):
    tenant_id: Optional[str] = None


@router.get("/plans")
async def list_plans() -> dict[str, Any]:
    return {
        "charge_first": True,
        "stores": ["play", "apple"],
        "plans": [{"product_id": pid, **meta} for pid, meta in PLANS.items()],
    }


@router.get("/me")
async def billing_status(
    tenant_id: Optional[str] = None,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    tenant = await TenantService(session).get_or_create(tid, owner_actor_id=actor.id)
    await session.commit()
    return {
        "tenant_id": tid,
        "plan_id": tenant.plan_id,
        "plan_valid_until": tenant.plan_valid_until.isoformat() if tenant.plan_valid_until else None,
        "assigned_did": tenant.assigned_did,
        "paid": plan_is_active(tenant),
    }


async def _activate(
    session: AsyncSession,
    actor: Actor,
    tenant_id: Optional[str],
    store: Literal["play", "apple"],
    product_id: str,
    token: str,
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    if store == "play":
        receipt = await verify_play_purchase(product_id, token)
    else:
        receipt = await verify_apple_purchase(product_id, token)
    tenant = await record_verified_purchase(session, tid, receipt, token)
    provision = await _provision_if_needed(session, tenant)
    await session.commit()
    return {
        "tenant_id": tid,
        "plan_id": tenant.plan_id,
        "plan_valid_until": tenant.plan_valid_until.isoformat() if tenant.plan_valid_until else None,
        "assigned_did": tenant.assigned_did,
        "provision": provision,
    }


async def _provision_if_needed(session: AsyncSession, tenant) -> dict[str, Any]:
    """Give a paid business its number, if its identity check has passed.

    Payment stays recorded whatever happens here. The number follows once the
    check passes (app/core/phone_number.py), without paying again.
    """
    if tenant.assigned_did:
        return {"status": "already_assigned", "assigned_did": tenant.assigned_did}
    row = await phone_number.get(session, tenant.tenant_id)
    if row is not None:
        await phone_number.refresh(session, row)
    view = phone_number.view(row, tenant)
    if tenant.assigned_did:
        return {"status": "assigned", "assigned_did": tenant.assigned_did}
    return {"status": view["status"], "detail": view["message"]}


@router.post("/play/verify")
async def verify_play(
    body: PlayVerifyRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    return await _activate(session, actor, body.tenant_id, "play", body.product_id, body.purchase_token)


@router.post("/apple/verify")
async def verify_apple(
    body: AppleVerifyRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    return await _activate(session, actor, body.tenant_id, "apple", body.product_id, body.transaction_id)


@router.post("/apple/notifications", include_in_schema=False)
async def apple_notifications(
    body: AppleNotification,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """App Store Server Notifications (V2). Apple's signature is the authentication."""
    try:
        await refunds.apply_apple_notification(session, body.signedPayload)
    except HTTPException as exc:
        raise HTTPException(status_code=401, detail="Invalid signature") from exc
    await session.commit()
    return {"ok": True}


@router.post("/provision-number")
async def provision_number(
    body: ProvisionRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, body.tenant_id)
    tenant = await require_paid_plan(session, tid)
    provision = await _provision_if_needed(session, tenant)
    await session.commit()
    return {"tenant_id": tid, **provision}
