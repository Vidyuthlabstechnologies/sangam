"""A one-time purchase buys one period, and a refund ends the plan it paid for."""
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import settings
from app.core import billing, refunds
from app.core.tenants import TenantService
from app.models.sangamitra_release import StorePurchaseModel, utcnow_naive

pytestmark = pytest.mark.asyncio

DAY_MS = 86_400_000


def _ms_ago(days: float) -> int:
    return int(time.time() * 1000 - days * DAY_MS)


def _days_left(until: datetime) -> float:
    return (until - utcnow_naive()).total_seconds() / 86_400


async def _paid(db, product="pilot", store="play", token=None, days=7.0):
    """A business whose current plan came from one recorded purchase."""
    tid, token = f"t-{uuid.uuid4()}", token or f"tok-{uuid.uuid4()}"
    receipt = {"store": store, "product_id": product, "expires_at": utcnow_naive() + timedelta(days=days)}
    await billing.record_verified_purchase(db, tid, receipt, token)
    await db.commit()
    return tid, token


async def _purchase(db, token):
    return await db.scalar(
        select(StorePurchaseModel).where(StorePurchaseModel.purchase_token_hash == billing.token_hash(token))
    )


# ------------------------------------------------------------ one-time expiry
async def test_one_time_period_counts_from_the_purchase_not_the_check():
    play = billing._play_expiry({"purchaseState": 0, "purchaseTimeMillis": str(_ms_ago(3))}, "pilot")
    assert _days_left(play) == pytest.approx(4, abs=0.01)
    # A restored Apple purchase gets a new purchaseDate; the original one counts.
    apple = billing._apple_expiry({"purchaseDate": _ms_ago(0), "originalPurchaseDate": _ms_ago(5)}, "pilot")
    assert _days_left(apple) == pytest.approx(2, abs=0.01)
    assert billing._play_expiry({"purchaseTimeMillis": str(_ms_ago(8))}, "pilot") < utcnow_naive()


@pytest.mark.parametrize("when", [None, "", "soon", 0, 10**30])
async def test_a_purchase_without_a_usable_date_is_refused(when):
    with pytest.raises(HTTPException) as err:
        billing._play_expiry({"purchaseState": 0, "purchaseTimeMillis": when}, "pilot")
    assert err.value.status_code == 402


async def test_a_subscription_without_an_end_date_is_refused():
    with pytest.raises(HTTPException):
        billing._play_expiry({"purchaseTimeMillis": str(_ms_ago(0))}, "vyapar")
    with pytest.raises(HTTPException):
        billing._apple_expiry({"purchaseDate": _ms_ago(0)}, "vyapar")


async def test_sending_the_same_pilot_again_adds_no_time(client, auth_headers, db_session):
    body = {"product_id": "pilot", "purchase_token": f"fixture:pilot:{uuid.uuid4()}"}
    first = await client.post("/billing/play/verify", json=body, headers=auth_headers)
    again = await client.post("/billing/play/verify", json=body, headers=auth_headers)
    assert first.status_code == again.status_code == 200
    assert again.json()["plan_valid_until"] == first.json()["plan_valid_until"]

    purchase = await _purchase(db_session, body["purchase_token"])
    tenant = await TenantService(db_session).get(purchase.tenant_id)
    purchase.expires_at = tenant.plan_valid_until = utcnow_naive() - timedelta(minutes=1)
    await db_session.commit()
    used = await client.post("/billing/play/verify", json=body, headers=auth_headers)
    assert used.status_code == 402


async def test_an_old_pilot_does_not_replace_a_running_subscription(db_session):
    tid, pilot = await _paid(db_session)
    later = utcnow_naive() + timedelta(days=30)
    await billing.record_verified_purchase(
        db_session, tid, {"store": "play", "product_id": "vyapar", "expires_at": later}, f"sub-{uuid.uuid4()}"
    )
    receipt = {"store": "play", "product_id": "pilot", "expires_at": utcnow_naive() + timedelta(days=7)}
    tenant = await billing.record_verified_purchase(db_session, tid, receipt, pilot)
    assert (tenant.plan_id, tenant.plan_valid_until) == ("vyapar", later)


# ------------------------------------------------------------ refunds
async def test_a_refund_ends_the_plan_and_the_purchase_cannot_be_used_again(db_session):
    tid, token = await _paid(db_session)
    await refunds.revoke_purchase(db_session, await _purchase(db_session, token))
    await db_session.commit()
    assert not billing.plan_is_active(await TenantService(db_session).get(tid))
    receipt = {"store": "play", "product_id": "pilot", "expires_at": utcnow_naive() + timedelta(days=7)}
    with pytest.raises(HTTPException) as err:
        await billing.record_verified_purchase(db_session, tid, receipt, token)
    assert err.value.status_code == 402


async def test_a_refund_leaves_a_plan_it_did_not_pay_for(db_session):
    tid, token = await _paid(db_session)
    tenant = await TenantService(db_session).get(tid)
    tenant.plan_id, tenant.plan_valid_until = "growth", None  # set by an admin
    await refunds.revoke_purchase(db_session, await _purchase(db_session, token))
    assert billing.plan_is_active(tenant) and tenant.plan_id == "growth"


async def test_a_refund_falls_back_to_another_paid_purchase(db_session):
    tid, _pilot = await _paid(db_session, days=5)
    sub = f"sub-{uuid.uuid4()}"
    await billing.record_verified_purchase(
        db_session, tid,
        {"store": "play", "product_id": "vyapar", "expires_at": utcnow_naive() + timedelta(days=30)}, sub,
    )
    await refunds.revoke_purchase(db_session, await _purchase(db_session, sub))
    tenant = await TenantService(db_session).get(tid)
    assert tenant.plan_id == "pilot" and billing.plan_is_active(tenant)


@pytest.fixture
def play(monkeypatch):
    """Play's answers: a list of voided tokens, and a status per subscription."""
    state = {"voided": [], "status": 200, "body": {}}

    async def access(_account):
        return "access"

    async def voided(_access):
        return state["voided"]

    async def purchase(_access, _product, _token):
        return httpx.Response(state["status"], json=state["body"], request=httpx.Request("GET", "https://play.test"))

    monkeypatch.setattr(settings, "use_fixtures", False)
    monkeypatch.setattr(settings, "play_service_account_json", "{}")
    monkeypatch.setattr(billing, "_google_access_token", access)
    monkeypatch.setattr(billing, "_play_purchase", purchase)
    monkeypatch.setattr(refunds, "_play_voided", voided)
    return state


async def test_play_voided_purchases_end_their_plans(db_session, play):
    pilot_tid, pilot = await _paid(db_session)
    kept_tid, _ = await _paid(db_session)
    play["voided"] = [pilot, "a-token-we-never-saw"]
    assert await refunds.sync_play_refunds(db_session) == 1
    svc = TenantService(db_session)
    assert not billing.plan_is_active(await svc.get(pilot_tid))
    assert billing.plan_is_active(await svc.get(kept_tid))
    assert await refunds.sync_play_refunds(db_session) == 0


async def test_a_voided_subscription_is_checked_with_play_first(db_session, play):
    tid, token = await _paid(db_session, product="vyapar", days=20)
    play["voided"] = [token]
    svc = TenantService(db_session)

    play["status"] = 503  # Play is down: change nothing
    assert await refunds.sync_play_refunds(db_session) == 0
    play["status"] = 200  # an older period was refunded, this one is paid
    end = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
    play["body"] = {"subscriptionState": "SUBSCRIPTION_STATE_ACTIVE",
                    "lineItems": [{"productId": "vyapar", "expiryTime": end}]}
    assert await refunds.sync_play_refunds(db_session) == 0
    assert billing.plan_is_active(await svc.get(tid))

    play["body"] = {"subscriptionState": "SUBSCRIPTION_STATE_EXPIRED", "lineItems": [{"productId": "vyapar"}]}
    assert await refunds.sync_play_refunds(db_session) == 1
    assert not billing.plan_is_active(await svc.get(tid))


async def test_voided_list_follows_every_page(monkeypatch):
    seen = []

    def answer(request):
        seen.append(dict(request.url.params))
        if "token" in request.url.params:
            return httpx.Response(200, json={"voidedPurchases": [{"purchaseToken": "b"}]})
        return httpx.Response(200, json={"voidedPurchases": [{"purchaseToken": "a"}],
                                         "tokenPagination": {"nextPageToken": "p2"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(refunds.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    assert await refunds._play_voided("access") == ["a", "b"]
    assert seen[0]["type"] == "1" and seen[1]["token"] == "p2"


def _apple_signed(monkeypatch, kind, tx):
    """A notification signed by a test chain that stands in for Apple's."""
    import jwt

    from tests.test_billing import _apple_test_chain

    root, x5c, pem = _apple_test_chain()
    monkeypatch.setattr(billing, "_apple_trusted_roots", lambda: [root])
    monkeypatch.setattr(settings, "apple_bundle_id", "com.example.app")

    def sign(claims):
        return jwt.encode(claims, pem, algorithm="ES256", headers={"x5c": x5c})

    inner = sign({"bundleId": "com.example.app", **tx})
    return sign({"notificationType": kind, "data": {"signedTransactionInfo": inner}})


@pytest.mark.parametrize(
    "kind,tx,active",
    [
        ("REFUND", {}, False),
        ("DID_RENEW", {}, True),
        ("REFUND", {"bundleId": "com.someone.else"}, True),
        ("REFUND", {"expiresDate": 1_000}, True),  # an old period
    ],
)
async def test_apple_refund_notification(client, db_session, monkeypatch, kind, tx, active):
    tid, token = await _paid(db_session, store="apple")
    signed = _apple_signed(monkeypatch, kind, {"transactionId": token, **tx})
    r = await client.post("/billing/apple/notifications", json={"signedPayload": signed})
    assert r.status_code == 200, r.text
    assert billing.plan_is_active(await TenantService(db_session).get(tid)) is active


async def test_an_unsigned_apple_notification_is_refused(client):
    r = await client.post("/billing/apple/notifications", json={"signedPayload": "not.a.token"})
    assert r.status_code == 401


async def test_buying_a_pilot_does_not_shorten_a_longer_plan(db_session):
    tid, sub = await _paid(db_session, product="vyapar", days=20)
    receipt = {"store": "play", "product_id": "pilot", "expires_at": utcnow_naive() + timedelta(days=7)}
    tenant = await billing.record_verified_purchase(db_session, tid, receipt, f"tok-{uuid.uuid4()}")
    assert tenant.plan_id == "vyapar" and _days_left(tenant.plan_valid_until) > 19
    # The pilot was still recorded, so it takes over if the subscription is refunded.
    await refunds.revoke_purchase(db_session, await _purchase(db_session, sub))
    assert tenant.plan_id == "pilot" and billing.plan_is_active(tenant)
