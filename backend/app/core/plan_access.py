"""Calls, numbers and paid AI are only for a business whose plan is approved.

A plan is approved when the business row carries a ``plan_id`` that has not run
out. Today an admin sets it (PUT /voice-agents/plan); a billing integration
should write the same two columns when a payment is confirmed.
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.tenants import TenantService
from app.models.sangamitra_release import TenantWalletModel, utcnow_naive

PLAN_IDS = ("starter", "growth", "business")
PLAN_NEEDED = "Your plan is not approved yet. Calls, numbers and AI features start once it is."


def plan_is_approved(tenant: TenantWalletModel | None) -> bool:
    if tenant is None or not tenant.plan_id:
        return False
    return tenant.plan_valid_until is None or tenant.plan_valid_until > utcnow_naive()


async def tenant_has_plan(session: AsyncSession, tenant_id: str) -> bool:
    if not settings.require_approved_plan:
        return True
    return plan_is_approved(await TenantService(session).get(tenant_id))


async def require_tenant_plan(session: AsyncSession, tenant_id: str) -> None:
    if not await tenant_has_plan(session, tenant_id):
        raise HTTPException(status_code=403, detail=PLAN_NEEDED)
