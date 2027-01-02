"""Charge-first store billing.

The customer pays Google Play or Apple first. Only after the store confirms
the purchase do we mark the business paid, rent a Vobiz number, or spend
Sarvam minutes. Compiling an agent from a website or description stays free.

Fixture mode accepts tokens of the form ``fixture:<product_id>:<nonce>``.
Live verification talks to the store. Missing store credentials fail closed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import httpx
import jwt
from cryptography import x509
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from cryptography.hazmat.primitives.hashes import SHA256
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
_PLAY_API = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _token_cipher() -> Fernet:
    key = hashlib.sha256(f"store-purchase:{settings.jwt_secret}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_token(token: str) -> str:
    return _token_cipher().encrypt(token.encode()).decode()


def decrypt_token(stored: str) -> Optional[str]:
    """None when the key has changed since the token was stored."""
    try:
        return _token_cipher().decrypt(stored.encode()).decode()
    except InvalidToken:
        return None


def _renewal_token(receipt: dict[str, Any], token: str) -> Optional[str]:
    """Only a Play subscription needs its token again later."""
    if receipt["store"] == "play" and PLANS[receipt["product_id"]]["kind"] == "subscription":
        return encrypt_token(token)
    return None


def plan_is_active(tenant: Optional[TenantWalletModel], now: Optional[datetime] = None) -> bool:
    """A store purchase always carries an end date. A plan an admin approved by
    hand may not, and it counts too, so both gates agree on who has a plan.
    """
    if tenant is None or not tenant.plan_id:
        return False
    stamp = now or utcnow_naive()
    return tenant.plan_valid_until is None or tenant.plan_valid_until > stamp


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
    resp = await _play_purchase(access, product_id, token)
    if resp.status_code != 200:
        logger.warning("Play verify failed status=%s", resp.status_code)
        raise HTTPException(status_code=402, detail="Google Play did not confirm this purchase")
    body = resp.json()
    _assert_play_purchase(body, product_id)
    expires = _play_expiry(body, product_id)
    if expires <= utcnow_naive():
        raise HTTPException(status_code=402, detail="This Google Play purchase has expired")
    return {"store": "play", "product_id": product_id, "expires_at": expires, "raw_state": body.get("subscriptionState") or body.get("purchaseState")}


async def _play_purchase(access: str, product_id: str, token: str) -> httpx.Response:
    """What Play currently says about one purchase token."""
    base = f"{_PLAY_API}/{settings.play_package_name}/purchases"
    encoded = quote(token, safe="")
    headers = {"Authorization": f"Bearer {access}"}
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        resp = await client.get(f"{base}/subscriptionsv2/tokens/{encoded}", headers=headers)
        if resp.status_code == 404:
            # One-time products (pilot) use a different Play resource.
            resp = await client.get(f"{base}/products/{product_id}/tokens/{encoded}", headers=headers)
    return resp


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
    encoded = quote(tx, safe="")
    headers = {"Authorization": f"Bearer {bearer}"}
    hosts = (
        "https://api.storekit.itunes.apple.com",
        "https://api.storekit-sandbox.itunes.apple.com",
    )
    resp = None
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        for host in hosts:
            resp = await client.get(f"{host}/inApps/v1/transactions/{encoded}", headers=headers)
            if resp.status_code == 200 or resp.status_code != 404:
                break
    if resp is None or resp.status_code != 200:
        logger.warning("Apple verify failed status=%s", getattr(resp, "status_code", None))
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    body = resp.json()
    signed = body.get("signedTransactionInfo") or ""
    if not signed:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    payload = _decode_apple_jws(signed)
    _assert_apple_purchase(payload, product_id, tx)
    expires = _apple_expiry(payload, product_id)
    if expires <= utcnow_naive():
        raise HTTPException(status_code=402, detail="This Apple purchase has expired")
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
    return _one_time_expiry(product_id, body.get("purchaseTimeMillis"), "Google Play")


def _one_time_expiry(product_id: str, purchased_ms: Any, store: str) -> datetime:
    """When a purchase that does not renew runs out, counted from when it was paid.

    Counting from the time of this check would give a fresh period every time
    the same purchase is sent again. Without a purchase time, fail closed.
    """
    refused = HTTPException(status_code=402, detail=f"{store} did not confirm this purchase")
    plan = PLANS[product_id]
    if plan["kind"] != "one_time":
        raise refused
    try:
        paid_at = datetime.fromtimestamp(int(purchased_ms) / 1000, tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise refused from exc
    if paid_at.year < 2000:
        raise refused
    return paid_at + timedelta(days=int(plan["days"]))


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


_APPLE_ROOT_CA = Path(__file__).with_name("apple_root_ca_g3.pem")


def _apple_trusted_roots() -> list[x509.Certificate]:
    return [x509.load_pem_x509_certificate(_APPLE_ROOT_CA.read_bytes())]


def _apple_cert_window(cert: x509.Certificate) -> tuple[datetime, datetime]:
    start = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before.replace(tzinfo=timezone.utc)
    end = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
    return start, end


def _apple_chain_trusted(certs: list[x509.Certificate], roots: list[x509.Certificate]) -> bool:
    trusted = {root.fingerprint(SHA256()) for root in roots}
    if certs[-1].fingerprint(SHA256()) in trusted:
        return True
    for root in roots:
        try:
            certs[-1].verify_directly_issued_by(root)
            return True
        except Exception:
            continue
    return False


def _decode_apple_jws(
    signed: str, *, trusted_roots: Optional[list[x509.Certificate]] = None
) -> dict[str, Any]:
    """Verify an App Store signed transaction against Apple Root CA G3."""
    try:
        header = jwt.get_unverified_header(signed)
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase") from exc
    if header.get("alg") != "ES256":
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    x5c = header.get("x5c")
    if not isinstance(x5c, list) or len(x5c) < 2:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    try:
        certs = [x509.load_der_x509_certificate(base64.b64decode(item)) for item in x5c]
        now = datetime.now(timezone.utc)
        for cert in certs:
            start, end = _apple_cert_window(cert)
            if start > now or end < now:
                raise ValueError("certificate outside validity window")
        for child, issuer in zip(certs, certs[1:]):
            child.verify_directly_issued_by(issuer)
        roots = trusted_roots if trusted_roots is not None else _apple_trusted_roots()
        if not _apple_chain_trusted(certs, roots):
            raise ValueError("certificate chain is not rooted at Apple")
        leaf_key = certs[0].public_key()
        if not isinstance(leaf_key, EllipticCurvePublicKey):
            raise ValueError("leaf certificate is not ES256")
        return jwt.decode(signed, leaf_key, algorithms=["ES256"])
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase") from exc


def _assert_apple_purchase(payload: dict[str, Any], product_id: str, transaction_id: str) -> None:
    if payload.get("bundleId") != settings.apple_bundle_id:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    if payload.get("productId") != product_id:
        raise HTTPException(status_code=402, detail="Apple product does not match")
    ids = {
        str(payload.get("transactionId") or ""),
        str(payload.get("originalTransactionId") or ""),
    }
    ids.discard("")
    if transaction_id not in ids:
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    if payload.get("revocationDate"):
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")
    ownership = payload.get("inAppOwnershipType")
    if ownership and ownership != "PURCHASED":
        raise HTTPException(status_code=402, detail="Apple did not confirm this purchase")


def _apple_expiry(payload: dict[str, Any], product_id: str) -> datetime:
    ms = payload.get("expiresDate")
    if isinstance(ms, (int, float)) and ms > 0:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)
    # purchaseDate moves when a purchase is restored; the original date does not.
    return _one_time_expiry(product_id, payload.get("originalPurchaseDate") or payload.get("purchaseDate"), "Apple")


def _resend_one_time(
    tenant: TenantWalletModel, purchase: StorePurchaseModel, receipt: dict[str, Any]
) -> TenantWalletModel:
    """The same one-time purchase sent again: its end date never moves later."""
    ends = min(purchase.expires_at or receipt["expires_at"], receipt["expires_at"])
    if purchase.status != "ACTIVE" or ends <= utcnow_naive() or receipt["product_id"] != purchase.product_id:
        raise HTTPException(status_code=402, detail="This purchase has already been used")
    if tenant.plan_id == purchase.product_id and tenant.plan_valid_until == purchase.expires_at:
        tenant.plan_valid_until = ends
    elif not plan_is_active(tenant):
        tenant.plan_id, tenant.plan_valid_until = purchase.product_id, ends
    # Otherwise another plan is running; an old pilot must not replace it.
    purchase.expires_at = ends
    return tenant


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
        if PLANS[existing.product_id]["kind"] == "one_time":
            return _resend_one_time(tenant, existing, receipt)
        # Play keeps the same token across renewals. Refresh the paid window
        # from the store receipt so a still-active subscription stays live.
        existing.product_id = receipt["product_id"]
        existing.status = "ACTIVE"
        existing.expires_at = receipt["expires_at"]
        existing.token_encrypted = _renewal_token(receipt, purchase_token)
        tenant.plan_id = receipt["product_id"]
        tenant.plan_valid_until = receipt["expires_at"]
        await session.flush()
        return tenant

    session.add(
        StorePurchaseModel(
            tenant_id=tenant_id,
            store=receipt["store"],
            product_id=receipt["product_id"],
            purchase_token_hash=digest,
            status="ACTIVE",
            expires_at=receipt["expires_at"],
            token_encrypted=_renewal_token(receipt, purchase_token),
        )
    )
    if (
        PLANS[receipt["product_id"]]["kind"] == "one_time"
        and plan_is_active(tenant)
        and (tenant.plan_valid_until is None or tenant.plan_valid_until > receipt["expires_at"])
    ):
        # A short pilot must not cut a longer plan that is already running.
        await session.flush()
        return tenant
    tenant.plan_id = receipt["product_id"]
    tenant.plan_valid_until = receipt["expires_at"]
    await session.flush()
    return tenant
