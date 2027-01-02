"""End a plan when the store refunds the purchase that paid for it.

Apple posts a signed notification (POST /billing/apple/notifications). Google
Play is asked for its voided purchases once an hour from the campaign tick, so
no extra scheduler job or Pub/Sub topic is needed.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core import billing
from app.core.rate_limit import shared_allow
from app.core.renewals import extend_purchase
from app.core.tenants import TenantService
from app.models.sangamitra_release import StorePurchaseModel, utcnow_naive

logger = logging.getLogger("sangam.refunds")

REFUNDED = "REFUNDED"
# Play lists at most the last 30 days; stay just inside that.
_LOOKBACK_SECONDS = 29 * 24 * 3600
_MAX_PAGES = 20


async def revoke_purchase(session: AsyncSession, purchase: StorePurchaseModel) -> None:
    """Mark a purchase refunded and end the plan it was paying for. No commit.

    A plan an admin set, or one paid for by another purchase, is left alone.
    """
    if purchase.status == REFUNDED:
        return
    purchase.status = REFUNDED
    purchase.token_encrypted = None
    tenant = await TenantService(session).get(purchase.tenant_id)
    if (
        tenant is None
        or tenant.plan_id != purchase.product_id
        or tenant.plan_valid_until is None
        or tenant.plan_valid_until != purchase.expires_at
    ):
        return
    now = utcnow_naive()
    other = await session.scalar(
        select(StorePurchaseModel)
        .where(
            StorePurchaseModel.tenant_id == purchase.tenant_id,
            StorePurchaseModel.id != purchase.id,
            StorePurchaseModel.status == "ACTIVE",
            StorePurchaseModel.expires_at > now,
        )
        .order_by(StorePurchaseModel.expires_at.desc())
        .limit(1)
    )
    if other is not None:
        tenant.plan_id, tenant.plan_valid_until = other.product_id, other.expires_at
    else:
        tenant.plan_valid_until = min(tenant.plan_valid_until, now)
    logger.info("Plan ended after a %s refund", purchase.store)


async def apply_apple_notification(session: AsyncSession, signed_payload: str) -> bool:
    """Handle one App Store Server Notification (V2): a refund or a renewal.
    True if it changed a purchase.

    Anyone can reach the route, so nothing is read before Apple's signature
    checks out. The caller commits.
    """
    note = billing._decode_apple_jws(signed_payload)
    kind = note.get("notificationType")
    if kind not in ("REFUND", "REVOKE", "DID_RENEW"):
        return False
    data = note.get("data")
    signed = data.get("signedTransactionInfo") if isinstance(data, dict) else None
    if not signed:
        return False
    tx = billing._decode_apple_jws(signed)
    if not settings.apple_bundle_id or tx.get("bundleId") != settings.apple_bundle_id:
        return False
    expires = tx.get("expiresDate")
    if isinstance(expires, (int, float)) and expires / 1000 <= time.time():
        return False  # about a past period; the current one is unaffected
    ids = [str(tx[k]) for k in ("transactionId", "originalTransactionId") if tx.get(k)]
    rows = await session.scalars(
        select(StorePurchaseModel).where(
            StorePurchaseModel.store == "apple",
            StorePurchaseModel.status == "ACTIVE",
            StorePurchaseModel.purchase_token_hash.in_([billing.token_hash(i) for i in ids]),
        )
    )
    changed = False
    for purchase in rows.all():
        if kind != "DID_RENEW":
            await revoke_purchase(session, purchase)
            changed = True
        elif isinstance(expires, (int, float)) and tx.get("productId") == purchase.product_id:
            until = datetime.fromtimestamp(expires / 1000, tz=timezone.utc).replace(tzinfo=None)
            changed = await extend_purchase(session, purchase, until) or changed
    return changed


async def _play_voided(access: str) -> list[str]:
    """Purchase tokens Play has refunded, charged back or cancelled lately."""
    url = f"{billing._PLAY_API}/{settings.play_package_name}/purchases/voidedpurchases"
    params: dict[str, Any] = {
        "type": 1,  # subscriptions as well as one-time products
        "maxResults": 1000,
        "startTime": int((time.time() - _LOOKBACK_SECONDS) * 1000),
    }
    tokens: list[str] = []
    async with httpx.AsyncClient(timeout=billing._TIMEOUT) as client:
        for _ in range(_MAX_PAGES):
            resp = await client.get(url, params=params, headers={"Authorization": f"Bearer {access}"})
            resp.raise_for_status()
            body = resp.json()
            tokens += [str(v["purchaseToken"]) for v in body.get("voidedPurchases") or [] if v.get("purchaseToken")]
            page = (body.get("tokenPagination") or {}).get("nextPageToken")
            if not page:
                break
            params["token"] = page
    return tokens


async def _play_still_active(access: str, product_id: str, token: str) -> bool:
    """A subscription keeps one token for every renewal, so a voided token may
    mean an old period. Only a clear answer from Play ends the plan."""
    resp = await billing._play_purchase(access, product_id, token)
    if resp.status_code in (404, 410):
        return False
    resp.raise_for_status()
    body = resp.json()
    try:
        billing._assert_play_purchase(body, product_id)
        return billing._play_expiry(body, product_id) > utcnow_naive()
    except HTTPException:
        return False


async def sync_play_refunds(session: AsyncSession) -> int:
    """Revoke every purchase Play has voided. Commits. Returns how many."""
    raw = (settings.play_service_account_json or "").strip()
    if settings.use_fixtures or not raw:
        return 0
    access = await billing._google_access_token(json.loads(raw))
    by_hash = {billing.token_hash(t): t for t in await _play_voided(access)}
    hashes = list(by_hash)
    revoked = 0
    for start in range(0, len(hashes), 500):
        rows = await session.scalars(
            select(StorePurchaseModel).where(
                StorePurchaseModel.store == "play",
                StorePurchaseModel.status == "ACTIVE",
                StorePurchaseModel.purchase_token_hash.in_(hashes[start:start + 500]),
            )
        )
        for purchase in rows.all():
            token = by_hash[purchase.purchase_token_hash]
            if billing.PLANS[purchase.product_id]["kind"] == "subscription":
                try:
                    if await _play_still_active(access, purchase.product_id, token):
                        continue
                except httpx.HTTPError:
                    logger.warning("Play could not confirm a voided subscription; trying again next hour")
                    continue
            await revoke_purchase(session, purchase)
            revoked += 1
    await session.commit()
    return revoked


async def sync_play_refunds_if_due(session: AsyncSession) -> int:
    """At most once an hour across all instances."""
    if settings.use_fixtures or not (settings.play_service_account_json or "").strip():
        return 0
    if not await shared_allow(session, "play-refund-sync", 1, 3600):
        return 0
    return await sync_play_refunds(session)
