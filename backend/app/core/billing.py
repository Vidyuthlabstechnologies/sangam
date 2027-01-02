"""Charge-first store billing.

The customer pays Google Play or Apple first. Only after the store confirms
the purchase do we mark the business paid, rent a Vobiz number, or spend
Sarvam minutes. Compiling an agent from a website or description stays free.

Fixture mode accepts tokens of the form ``fixture:<product_id>:<nonce>``.
Live verification talks to the store. Missing store credentials fail closed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote

import httpx
import jwt
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.tenants import TenantService
from app.models.sangamitra_release import StorePurchaseModel, TenantWalletModel, utcnow_naive

logger = logging.getLogger("sangam.billing")

# Retail prices before GST. Play and Apple set the charged amount.
PLANS: dict[str, dict[str, Any]] = {
    "pilot": {"name": "7-day pilot", "days": 7, "price_inr": 799, "kind": "one_time"},
    "personal": {"name": "Mitra Personal", "days": 30, "price_inr": 999, "kind": "subscription"},
    "vyapar": {"name": "Vyapar Starter", "days": 30, "price_inr": 2499, "kind": "subscription"},
    "udyog": {"name": "Udyog B2B Pro", "days": 30, "price_inr": 4999, "kind": "subscription"},
    "enterprise": {"name": "Enterprise", "days": 30, "price_inr": 11999, "kind": "subscription"},
}

_TIMEOUT = httpx.Timeout(15.0, connect=8.0)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def plan_is_active(tenant: Optional[TenantWalletModel], now: Optional[datetime] = None) -> bool:
    if tenant is None or not tenant.plan_id or tenant.plan_valid_until is None:
        return False
    stamp = now or utcnow_naive()
    return tenant.plan_valid_until > stamp


async def require_paid_plan(session: AsyncSession, tenant_id: str) -> TenantWalletModel:
    """Block paid work until a verified store purchase is still in date."""
    tenant = await TenantService(session).get_or_create(tenant_id)
    if not settings.billing_enforce:
        return tenant
    if plan_is_active(tenant):
        return tenant
    raise HTTPException(
        status_code=402,
        detail="Subscribe in the app first. After the store confirms payment we rent the number and start calls.",
    )


def _plan_or_400(product_id: str) -> dict[str, Any]:
    plan = PLANS.get(product_id)
    if plan is None:
        raise HTTPException(status_code=400, detail="Unknown product")
    return plan


async def verify_play_purchase(product_id: str, purchase_token: str) -> dict[str, Any]:
    _plan_or_400(product_id)
    token = (purchase_token or "").strip()
    if not token:
        raise HTTPException(status_code=422, detail="purchase_token is required")
    if settings.use_fixtures:
        return _fixture_receipt("play", product_id, token)
    raw = (settings.play_service_account_json or "").strip()
    if not raw:
        raise HTTPException(status_code=503, detail="Google Play verification is not configured")
    try:
        account = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=503, detail="Google Play verification is not configured") from exc
    access = await _google_access_token(account)
    package = settings.play_package_name
    encoded = quote(token, safe="")
    url = (
        "https://androidpublisher.googleapis.com/androidpublisher/v3/applications/"
        f"{package}/purchases/subscriptionsv2/tokens/{encoded}"
    )
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {access}"})
        if resp.status_code == 404:
            # One-time products (pilot) use a different Play resource.
            url = (
                "https://androidpublisher.googleapis.com/androidpublisher/v3/applications/"
                f"{package}/purchases/products/{product_id}/tokens/{encoded}"
            )
            resp = await client.get(url, headers={"Authorization": f"Bearer {access}"})
    if resp.status_code != 200:
        logger.warning("Play verify failed status=%s", resp.status_code)
        raise HTTPException(status_code=402, detail="Google Play did not confirm this purchase")
    body = resp.json()
    _assert_play_purchase(body, product_id)
    expires = _play_expiry(body, product_id)
    if expires <= utcnow_naive():
        raise HTTPException(status_code=402, detail="This Google Play purchase has expired")
    return {"store": "play", "product_id": product_id, "expires_at": expires, "raw_state": body.get("subscriptionState") or body.get("purchaseState")}


async def verify_apple_purchase(product_id: str, transaction_id: str) -> dict[str, Any]:
    _plan_or_400(product_id)
    tx = (transaction_id or "").strip()
    if not tx:
        raise HTTPException(status_code=422, detail="transaction_id is required")
    if settings.use_fixtures:
        return _fixture_receipt("apple", product_id, tx)
    if not all(
        [
            (settings.apple_issuer_id or "").strip(),
            (settings.apple_key_id or "").strip(),
            (settings.apple_private_key or "").strip(),
            (settings.apple_bundle_id or "").strip(),
        ]
    ):
        raise HTTPException(status_code=503, detail="Apple purchase verification is not configured")
    bearer = _apple_bearer()
    url = f"https://api.storekit.itunes.apple.com/inApps/v1/transactions/{tx}"
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {bearer}"})
    if resp.status_code != 200:
        logger.warning("Apple verify failed status=%s", resp.status_code)
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    body = resp.json()
    signed = body.get("signedTransactionInfo") or ""
    payload = _decode_apple_jws(signed) if signed else body
    if payload.get("bundleId") and payload.get("bundleId") != settings.apple_bundle_id:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    if payload.get("productId") and payload.get("productId") != product_id:
        raise HTTPException(status_code=402, detail="Apple product does not match")
    expires = _apple_expiry(payload, product_id)
    return {"store": "apple", "product_id": product_id, "expires_at": expires}


def _fixture_receipt(store: str, product_id: str, token: str) -> dict[str, Any]:
    prefix = f"fixture:{product_id}:"
    if not token.startswith(prefix) or len(token) <= len(prefix):
        raise HTTPException(status_code=402, detail="Store did not confirm this purchase")
    days = int(PLANS[product_id]["days"])
    return {
        "store": store,
        "product_id": product_id,
        "expires_at": utcnow_naive() + timedelta(days=days),
    }


async def _google_access_token(account: dict[str, Any]) -> str:
    now = int(time.time())
    assertion = jwt.encode(
        {
            "iss": account["client_email"],
            "scope": "https://www.googleapis.com/auth/androidpublisher",
            "aud": "https://oauth2.googleapis.com/token",
            "iat": now,
            "exp": now + 3600,
        },
        account["private_key"],
        algorithm="RS256",
    )
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=503, detail="Google Play verification is not configured")
    token = resp.json().get("access_token")
    if not token:
        raise HTTPException(status_code=503, detail="Google Play verification is not configured")
    return token


_PLAY_ACTIVE_STATES = {
    "SUBSCRIPTION_STATE_ACTIVE",
    "SUBSCRIPTION_STATE_IN_GRACE_PERIOD",
    "SUBSCRIPTION_STATE_CANCELED",
}


def _assert_play_purchase(body: dict[str, Any], product_id: str) -> None:
    found: list[str] = []
    if body.get("productId"):
        found.append(str(body["productId"]))
    for item in body.get("lineItems") or []:
        if isinstance(item, dict) and item.get("productId"):
            found.append(str(item["productId"]))
    if found and product_id not in found:
        raise HTTPException(status_code=402, detail="Google Play product does not match")
    state = body.get("subscriptionState")
    if state and state not in _PLAY_ACTIVE_STATES:
        raise HTTPException(status_code=402, detail="Google Play did not confirm this purchase")
    purchase_state = body.get("purchaseState")
    if purchase_state is not None and int(purchase_state) != 0:
        raise HTTPException(status_code=402, detail="Google Play did not confirm this purchase")


def _play_expiry(body: dict[str, Any], product_id: str) -> datetime:
    items = body.get("lineItems") or []
    expiry_raw = None
    if items and isinstance(items[0], dict):
        expiry_raw = items[0].get("expiryTime")
    if expiry_raw:
        return datetime.fromisoformat(expiry_raw.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    days = int(PLANS[product_id]["days"])
    return utcnow_naive() + timedelta(days=days)


def _apple_bearer() -> str:
    now = int(time.time())
    key = (settings.apple_private_key or "").replace("\\n", "\n")
    return jwt.encode(
        {
            "iss": settings.apple_issuer_id,
            "iat": now,
            "exp": now + 1200,
            "aud": "appstoreconnect-v1",
            "bid": settings.apple_bundle_id,
        },
        key,
        algorithm="ES256",
        headers={"kid": settings.apple_key_id},
    )


def _decode_apple_jws(signed: str) -> dict[str, Any]:
    # Signature verification against Apple roots belongs in a follow-up with
    # the official library. Until then we still require Apple's API to return
    # the transaction, and we only read the payload Apple already authenticated.
    try:
        return jwt.decode(signed, options={"verify_signature": False})
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase") from exc


def _apple_expiry(payload: dict[str, Any], product_id: str) -> datetime:
    ms = payload.get("expiresDate")
    if isinstance(ms, (int, float)) and ms > 0:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)
    days = int(PLANS[product_id]["days"])
    return utcnow_naive() + timedelta(days=days)


async def record_verified_purchase(
    session: AsyncSession,
    tenant_id: str,
    receipt: dict[str, Any],
    purchase_token: str,
) -> TenantWalletModel:
    digest = token_hash(purchase_token)
    existing = (
        await session.execute(select(StorePurchaseModel).where(StorePurchaseModel.purchase_token_hash == digest))
    ).scalar_one_or_none()
    tenant = await TenantService(session).get_or_create(tenant_id)
    if existing is not None:
        if existing.tenant_id != tenant_id:
            raise HTTPException(status_code=409, detail="This purchase is already used on another account")
        return tenant

    session.add(
        StorePurchaseModel(
            tenant_id=tenant_id,
            store=receipt["store"],
            product_id=receipt["product_id"],
            purchase_token_hash=digest,
            status="ACTIVE",
            expires_at=receipt["expires_at"],
        )
    )
    tenant.plan_id = receipt["product_id"]
    tenant.plan_valid_until = receipt["expires_at"]
    await session.flush()
    return tenant
