"""The plan gate for paid AI routes that name no business."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import owned_tenant_ids
from app.config import settings
from app.core.access import is_admin
from app.core.plan_access import PLAN_NEEDED, tenant_has_plan
from app.db.session import get_session
from app.models.actor import Actor


async def actor_has_plan(session: AsyncSession, actor: Actor) -> bool:
    """Whether any business this person owns has an approved plan. Admins always pass."""
    if not settings.require_approved_plan or is_admin(actor):
        return True
    for tenant_id in await owned_tenant_ids(session, actor):
        if await tenant_has_plan(session, tenant_id):
            return True
    return False


async def require_actor_plan(
    request: Request,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Reading stays open; anything that spends needs a plan."""
    if request.method != "GET" and not await actor_has_plan(session, actor):
        raise HTTPException(status_code=403, detail=PLAN_NEEDED)
