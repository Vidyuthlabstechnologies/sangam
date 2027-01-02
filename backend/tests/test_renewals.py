"""A renewed subscription keeps its plan with the app closed; an ended one does not."""
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import update

from app.config import settings
from app.core import billing, refunds, renewals
from app.core.tenants import TenantService
from app.models.sangamitra_release import StorePurchaseModel, utcnow_naive
from tests.test_purchase_lifecycle import _apple_signed, _days_left, _paid, _purchase

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def play(monkeypatch, db_session):
    """Play's answer to every question, and the tokens it was asked about."""
    # Subscriptions left by other tests would be due too.
    await db_session.execute(update(StorePurchaseModel).values(token_encrypted=None))
    await db_session.commit()
    state = {"status": 200, "body": {}, "asked": [], "down": False}

    async def access(_account):
        return "access"

    async def purchase(_access, _product, token):
        state["asked"].append(token)
        if state["down"]:
            raise httpx.ConnectError("down")
        return httpx.Response(state["status"], json=state["body"], request=httpx.Request("GET", "https://play.test"))

    monkeypatch.setattr(settings, "use_fixtures", False)
    monkeypatch.setattr(settings, "play_service_account_json", "{}")
    monkeypatch.setattr(billing, "_google_access_token", access)
    monkeypatch.setattr(billing, "_play_purchase", purchase)
    return state


def _says(state, days, product="vyapar"):
    end = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    return {"subscriptionState": f"SUBSCRIPTION_STATE_{state}",
            "lineItems": [{"productId": product, "expiryTime": end}]}


async def _tenant(db, tid):
    return await TenantService(db).get(tid)


async def test_a_renewal_extends_the_plan(db_session, play):
    tid, token = await _paid(db_session, product="vyapar", days=-0.01)
    assert not billing.plan_is_active(await _tenant(db_session, tid))
    play["body"] = _says("ACTIVE", 30)
    assert await renewals.refresh_play_subscriptions(db_session) == 1
    assert play["asked"] == [token]
    tenant = await _tenant(db_session, tid)
    assert tenant.plan_id == "vyapar" and _days_left(tenant.plan_valid_until) > 29
    assert await renewals.refresh_play_subscriptions(db_session) == 0  # not due again
    assert play["asked"] == [token]


async def test_the_token_is_stored_encrypted_and_only_for_play_subscriptions(db_session):
    _, token = await _paid(db_session, product="vyapar")
    row = await _purchase(db_session, token)
    assert token not in row.token_encrypted and billing.decrypt_token(row.token_encrypted) == token
    for kw in ({"product": "pilot"}, {"product": "vyapar", "store": "apple"}):
        _, other = await _paid(db_session, **kw)
        assert (await _purchase(db_session, other)).token_encrypted is None


@pytest.mark.parametrize("status,body", [(200, _says("EXPIRED", -1)), (404, {}), (410, {})])
async def test_an_ended_subscription_stays_ended(db_session, play, status, body):
    tid, token = await _paid(db_session, product="vyapar", days=-0.01)
    play["status"], play["body"] = status, body
    assert await renewals.refresh_play_subscriptions(db_session) == 0
    row = await _purchase(db_session, token)
    assert (row.status, row.token_encrypted) == ("EXPIRED", None)
    assert not billing.plan_is_active(await _tenant(db_session, tid))


async def test_a_cancelled_subscription_runs_to_its_end_and_no_further(db_session, play):
    tid, token = await _paid(db_session, product="vyapar", days=0.01)
    ends = (await _tenant(db_session, tid)).plan_valid_until
    play["body"] = _says("CANCELED", 0.01)
    play["body"]["lineItems"][0]["expiryTime"] = ends.replace(tzinfo=timezone.utc).isoformat()
    assert await renewals.refresh_play_subscriptions(db_session) == 0
    assert (await _tenant(db_session, tid)).plan_valid_until == ends


async def test_a_held_payment_is_asked_about_again_and_can_recover(db_session, play):
    tid, token = await _paid(db_session, product="vyapar", days=-3)
    play["body"] = _says("ON_HOLD", -3)
    assert await renewals.refresh_play_subscriptions(db_session) == 0
    row = await _purchase(db_session, token)
    assert row.status == "ACTIVE" and row.token_encrypted
    assert await renewals.refresh_play_subscriptions(db_session) == 0 and len(play["asked"]) == 1
    row.checked_at = utcnow_naive() - timedelta(hours=7)
    await db_session.commit()
    play["body"] = _says("ACTIVE", 30)
    assert await renewals.refresh_play_subscriptions(db_session) == 1
    assert billing.plan_is_active(await _tenant(db_session, tid))


@pytest.mark.parametrize("trouble", [{"down": True}, {"status": 503}])
async def test_trouble_at_play_changes_nothing(db_session, play, trouble):
    _, token = await _paid(db_session, product="vyapar", days=-0.01)
    play.update(trouble)
    assert await renewals.refresh_play_subscriptions(db_session) == 0
    row = await _purchase(db_session, token)
    assert row.status == "ACTIVE" and row.token_encrypted


async def test_only_subscriptions_near_their_end_are_asked_about(db_session, play):
    await _paid(db_session, product="vyapar", days=20)
    await _paid(db_session, product="vyapar", days=-120)
    _, refunded = await _paid(db_session, product="vyapar", days=-0.01)
    await refunds.revoke_purchase(db_session, await _purchase(db_session, refunded))
    await db_session.commit()
    assert await renewals.refresh_play_subscriptions(db_session) == 0
    assert play["asked"] == []


async def test_a_changed_key_drops_the_unreadable_token(db_session, play, monkeypatch):
    _, token = await _paid(db_session, product="vyapar", days=-0.01)
    monkeypatch.setattr(settings, "jwt_secret", "another-secret-of-a-sensible-length")
    assert await renewals.refresh_play_subscriptions(db_session) == 0
    assert play["asked"] == [] and (await _purchase(db_session, token)).token_encrypted is None


@pytest.mark.parametrize("plan,until_days,kept", [(None, None, True), ("growth", None, True), ("pilot", -1, False)])
async def test_a_renewal_respects_the_plan_in_force(db_session, play, plan, until_days, kept):
    """None: an admin removed the plan. growth: an admin set one. pilot: another purchase that ran out."""
    tid, _ = await _paid(db_session, product="vyapar", days=-0.01)
    tenant = await _tenant(db_session, tid)
    tenant.plan_id = plan
    tenant.plan_valid_until = None if until_days is None else utcnow_naive() + timedelta(days=until_days)
    await db_session.commit()
    play["body"] = _says("ACTIVE", 30)
    assert await renewals.refresh_play_subscriptions(db_session) == 1
    assert ((await _tenant(db_session, tid)).plan_id == plan) is kept


async def test_an_apple_renewal_notification_extends_the_plan(client, db_session, monkeypatch):
    original = f"tx-{uuid.uuid4()}"
    tid, _ = await _paid(db_session, product="vyapar", store="apple", token=original, days=-0.01)
    expires = int((time.time() + 30 * 86_400) * 1000)
    signed = _apple_signed(monkeypatch, "DID_RENEW", {
        "transactionId": "a-new-one", "originalTransactionId": original, "productId": "vyapar", "expiresDate": expires})
    r = await client.post("/billing/apple/notifications", json={"signedPayload": signed})
    assert r.status_code == 200, r.text
    assert _days_left((await _tenant(db_session, tid)).plan_valid_until) > 29


async def test_the_scheduler_tick_checks_renewals(client, db_session, play, monkeypatch):
    tid, _ = await _paid(db_session, product="vyapar", days=-0.01)
    play["body"] = _says("ACTIVE", 30)

    async def no_refunds(_session):
        return 0

    monkeypatch.setattr(refunds, "sync_play_refunds_if_due", no_refunds)
    monkeypatch.setattr(settings, "campaign_tick_secret", "tick")
    r = await client.post("/campaigns/tick", headers={"X-Scheduler-Secret": "tick"})
    assert r.status_code == 200, r.text
    assert billing.plan_is_active(await _tenant(db_session, tid))
