"""Extend a plan when its subscription renews, without the app being opened.

Apple posts a signed notification (app/core/refunds.py receives it). Google Play
is asked about each subscription around its end date, from the campaign tick.
Play keeps one purchase token across renewals; it is stored encrypted and erased
once the subscription has ended.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

import httpx
from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core import billing
from app.core.tenants import TenantService
from app.models.sangamitra_release import StorePurchaseModel, utcnow_naive

logger = logging.getLogger("sangam.renewals")

EXPIRED = "EXPIRED"
CHECKS_PER_TICK = 10
# A failed payment can be fixed weeks later and the same token comes back to
# life, so keep asking for a while, less and less often.
_GIVE_UP_AFTER = timedelta(days=90)


async def extend_purchase(session: AsyncSession, purchase: StorePurchaseModel, until: datetime) -> bool:
    """Move a subscription's end date later, and its plan's with it. No commit."""
    before = purchase.expires_at
    if before is not None and until <= before:
        return False
    purchase.expires_at = until
    tenant = await TenantService(session).get(purchase.tenant_id)
    if tenant is None or not tenant.plan_id:
        return True  # an admin took the plan away; a renewal does not give it back
    paid_by_this = tenant.plan_id == purchase.product_id and tenant.plan_valid_until == before
    if paid_by_this or not billing.plan_is_active(tenant):
        tenant.plan_id, tenant.plan_valid_until = purchase.product_id, until
    return True


def _due(now: datetime):
    ends, checked = StorePurchaseModel.expires_at, StorePurchaseModel.checked_at
    return and_(
        StorePurchaseModel.store == "play",
        StorePurchaseModel.status == "ACTIVE",
        StorePurchaseModel.token_encrypted.is_not(None),
        ends <= now + timedelta(hours=1),
        ends > now - _GIVE_UP_AFTER,
        or_(
            checked.is_(None),
            and_(ends > now - timedelta(hours=1), checked <= now - timedelta(minutes=2)),
            and_(ends > now - timedelta(days=1), checked <= now - timedelta(hours=1)),
            checked <= now - timedelta(hours=6),
        ),
    )


async def refresh_play_subscriptions(session: AsyncSession) -> int:
    """Ask Play about subscriptions near or past their end. Commits. Returns how many renewed."""
    raw = (settings.play_service_account_json or "").strip()
    if settings.use_fixtures or not raw:
        return 0
    now = utcnow_naive()
    rows = list(
        (
            await session.scalars(
                select(StorePurchaseModel)
                .where(_due(now))
                .order_by(StorePurchaseModel.expires_at.desc())
                .limit(CHECKS_PER_TICK)
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    if not rows:
        return 0
    for purchase in rows:
        purchase.checked_at = now
    await session.commit()  # claimed: another instance's tick skips these, and no lock is held while asking

    access = await billing._google_access_token(json.loads(raw))
    renewed = 0
    for purchase in rows:
        token = billing.decrypt_token(purchase.token_encrypted or "")
        if token is None:
            purchase.token_encrypted = None  # the key changed; the app sends the token again when opened
            await session.commit()
            continue
        try:
            resp = await billing._play_purchase(access, purchase.product_id, token)
        except httpx.TransportError:
            logger.warning("Play is unreachable; renewals are checked again shortly")
            break
        if resp.status_code not in (200, 404, 410):
            logger.warning("Play renewal check failed status=%s", resp.status_code)
            continue
        body = resp.json() if resp.status_code == 200 else {}
        # Asking took a moment; a refund may have landed meanwhile.
        await session.refresh(purchase, with_for_update=True)
        if purchase.status == "ACTIVE":
            if resp.status_code != 200 or body.get("subscriptionState") == "SUBSCRIPTION_STATE_EXPIRED":
                purchase.status, purchase.token_encrypted = EXPIRED, None
            else:
                try:
                    billing._assert_play_purchase(body, purchase.product_id)
                    until = billing._play_expiry(body, purchase.product_id)
                except HTTPException:
                    until = None  # on hold or paused: no service, but it may come back
                if until is not None and await extend_purchase(session, purchase, until):
                    renewed += 1
        await session.commit()
    return renewed
