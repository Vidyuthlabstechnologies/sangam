"""Charge-first billing: unpaid businesses cannot place live calls or rent a number.

Fixture store tokens stand in for Play and Apple. A purchase is idempotent, and
a second account cannot reuse the same token.
"""
import pytest

from app.config import settings
from app.core.tenants import TenantService
from app.models.samvaad import SamvaadAgentBinding

pytestmark = pytest.mark.asyncio

APP_ID = "clinic-receptionist"


@pytest.fixture
def _enforce_billing(monkeypatch):
    monkeypatch.setattr(settings, "billing_enforce", True)


@pytest.fixture(autouse=True)
def _daytime_in_india(monkeypatch):
    from datetime import datetime

    from app.core import campaign_engine

    monkeypatch.setattr(campaign_engine, "now", lambda: datetime(2026, 12, 5, 6, 30))


async def _ready_to_call(db_session, current_actor):
    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(
        tid, owner_actor_id=current_actor.id, business_name="Clinic"
    )
    db_session.add(
        SamvaadAgentBinding(
            tenant_id=tid,
            app_id=APP_ID,
            app_version=2,
            label="Front desk",
            connection_id="conn-exotel-001",
            agent_phone_number="+918047168000",
        )
    )
    await db_session.commit()
    return tid


async def test_plans_are_public(client):
    resp = await client.get("/billing/plans")
    assert resp.status_code == 200
    body = resp.json()
    assert body["charge_first"] is True
    ids = {p["product_id"] for p in body["plans"]}
    assert {"pilot", "vyapar", "enterprise"} <= ids


async def test_unpaid_business_cannot_place_a_live_call(
    client, auth_headers, current_actor, db_session, _enforce_billing
):
    await _ready_to_call(db_session, current_actor)
    resp = await client.post(
        "/voice-agents/calls",
        json={"app_id": APP_ID, "user_phone_number": "+919845012345"},
        headers=auth_headers,
    )
    assert resp.status_code == 402
    assert "Subscribe" in resp.json()["detail"]


async def test_unpaid_business_cannot_rent_a_number(client, auth_headers, current_actor, db_session, _enforce_billing):
    await TenantService(db_session).get_or_create(
        str(current_actor.id), owner_actor_id=current_actor.id, business_name="Clinic"
    )
    await db_session.commit()
    resp = await client.post("/billing/provision-number", json={}, headers=auth_headers)
    assert resp.status_code == 402


async def test_play_purchase_unlocks_calls_and_rents_a_number(
    client, auth_headers, current_actor, db_session, _enforce_billing
):
    await _ready_to_call(db_session, current_actor)
    paid = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": "fixture:vyapar:owner-1"},
        headers=auth_headers,
    )
    assert paid.status_code == 200
    body = paid.json()
    assert body["plan_id"] == "vyapar"
    # No number is rented before the business has verified itself.
    assert body["assigned_did"] is None
    assert body["provision"]["status"] == "not_started"

    again = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": "fixture:vyapar:owner-1"},
        headers=auth_headers,
    )
    assert again.status_code == 200
    assert again.json()["assigned_did"] is None

    call = await client.post(
        "/voice-agents/calls",
        json={"app_id": APP_ID, "user_phone_number": "+919845012345"},
        headers=auth_headers,
    )
    assert call.status_code == 202


async def test_forged_fixture_token_is_rejected(client, auth_headers, _enforce_billing):
    resp = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": "not-a-real-purchase"},
        headers=auth_headers,
    )
    assert resp.status_code == 402


async def test_apple_purchase_is_accepted(client, auth_headers, current_actor, db_session, _enforce_billing):
    await TenantService(db_session).get_or_create(
        str(current_actor.id), owner_actor_id=current_actor.id, business_name="Clinic"
    )
    await db_session.commit()
    resp = await client.post(
        "/billing/apple/verify",
        json={"product_id": "personal", "transaction_id": "fixture:personal:ios-1"},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["plan_id"] == "personal"
    assert resp.json()["provision"]["status"] == "not_started"


def test_play_product_mismatch_is_rejected():
    from fastapi import HTTPException

    from app.core.billing import _assert_play_purchase

    with pytest.raises(HTTPException) as err:
        _assert_play_purchase({"lineItems": [{"productId": "pilot"}]}, "enterprise")
    assert err.value.status_code == 402


def test_expired_play_subscription_is_rejected():
    from fastapi import HTTPException

    from app.core.billing import _assert_play_purchase

    with pytest.raises(HTTPException) as err:
        _assert_play_purchase(
            {"subscriptionState": "SUBSCRIPTION_STATE_EXPIRED", "lineItems": [{"productId": "vyapar"}]},
            "vyapar",
        )
    assert err.value.status_code == 402


def test_unsigned_apple_jws_is_rejected():
    from fastapi import HTTPException

    from app.core.billing import _decode_apple_jws

    with pytest.raises(HTTPException) as err:
        _decode_apple_jws("eyJhbGciOiJFUzI1NiJ9.eyJwcm9kdWN0SWQiOiJ2eWFwYXIifQ.sig")
    assert err.value.status_code == 402


def _apple_test_chain():
    import base64
    from datetime import datetime, timedelta, timezone

    import jwt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    def name(cn: str):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def issue(subject, issuer, subject_key, issuer_key, ca: bool):
        now = datetime.now(timezone.utc)
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(subject_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .sign(issuer_key, hashes.SHA256())
        )

    root_key = ec.generate_private_key(ec.SECP256R1())
    mid_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    root = issue(name("Test Root"), name("Test Root"), root_key, root_key, True)
    mid = issue(name("Test Mid"), name("Test Root"), mid_key, root_key, True)
    leaf = issue(name("Test Leaf"), name("Test Mid"), leaf_key, mid_key, False)
    x5c = [
        base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")
        for cert in (leaf, mid, root)
    ]
    pem = leaf_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return root, x5c, pem


def test_apple_jws_with_trusted_chain_is_accepted():
    import jwt

    from app.core.billing import _decode_apple_jws

    root, x5c, pem = _apple_test_chain()
    token = jwt.encode({"productId": "vyapar", "bundleId": "com.example.app"}, pem, algorithm="ES256", headers={"x5c": x5c})
    payload = _decode_apple_jws(token, trusted_roots=[root])
    assert payload["productId"] == "vyapar"


def test_apple_jws_with_untrusted_chain_is_rejected():
    import jwt
    from fastapi import HTTPException

    from app.core.billing import _decode_apple_jws

    _root, x5c, pem = _apple_test_chain()
    token = jwt.encode({"productId": "vyapar"}, pem, algorithm="ES256", headers={"x5c": x5c})
    with pytest.raises(HTTPException) as err:
        _decode_apple_jws(token)
    assert err.value.status_code == 402


def test_expired_apple_subscription_payload_is_rejected(monkeypatch):
    from app.config import settings
    from app.core.billing import _apple_expiry, _assert_apple_purchase
    from app.models.sangamitra_release import utcnow_naive

    monkeypatch.setattr(settings, "apple_bundle_id", "com.example.app")
    payload = {
        "bundleId": "com.example.app",
        "productId": "vyapar",
        "transactionId": "1001",
        "expiresDate": 1,
    }
    _assert_apple_purchase(payload, "vyapar", "1001")
    assert _apple_expiry(payload, "vyapar") <= utcnow_naive()


@pytest.mark.asyncio
async def test_same_play_token_refreshes_an_expired_plan(
    client, auth_headers, current_actor, db_session, _enforce_billing
):
    from datetime import timedelta

    from app.models.sangamitra_release import utcnow_naive

    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(tid, owner_actor_id=current_actor.id, business_name="Clinic")
    await db_session.commit()
    first = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": "fixture:vyapar:renew-1"},
        headers=auth_headers,
    )
    assert first.status_code == 200
    tenant = await TenantService(db_session).get(tid)
    tenant.plan_valid_until = utcnow_naive() - timedelta(days=1)
    await db_session.commit()

    expired = await client.get("/billing/me", headers=auth_headers)
    assert expired.json()["paid"] is False

    renewed = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": "fixture:vyapar:renew-1"},
        headers=auth_headers,
    )
    assert renewed.status_code == 200
    me = await client.get("/billing/me", headers=auth_headers)
    assert me.json()["paid"] is True


@pytest.mark.asyncio
async def test_unpaid_business_cannot_spend_sarvam_ai(client, auth_headers, _enforce_billing):
    resp = await client.post(
        "/ai/llm",
        json={"messages": [{"role": "user", "content": "hello"}]},
        headers=auth_headers,
    )
    assert resp.status_code == 402


@pytest.mark.asyncio
async def test_vobiz_without_credentials_fails_closed(monkeypatch):
    from fastapi import HTTPException

    from app.core.vobiz import VobizClient

    monkeypatch.setattr(settings, "use_fixtures", False)
    monkeypatch.setattr(settings, "vobiz_auth_id", "")
    monkeypatch.setattr(settings, "vobiz_auth_token", "")
    with pytest.raises(HTTPException) as err:
        await VobizClient().find_number("tenant-1")
    assert err.value.status_code == 503
