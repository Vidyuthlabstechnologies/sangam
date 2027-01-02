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
    assert body["assigned_did"]
    assert body["provision"]["status"] == "assigned"

    again = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": "fixture:vyapar:owner-1"},
        headers=auth_headers,
    )
    assert again.status_code == 200
    assert again.json()["assigned_did"] == body["assigned_did"]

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
    assert resp.json()["assigned_did"]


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


@pytest.mark.asyncio
async def test_vobiz_without_credentials_fails_closed(monkeypatch):
    from fastapi import HTTPException

    from app.core.vobiz import VobizClient

    monkeypatch.setattr(settings, "use_fixtures", False)
    monkeypatch.setattr(settings, "vobiz_auth_id", "")
    monkeypatch.setattr(settings, "vobiz_auth_token", "")
    with pytest.raises(HTTPException) as err:
        await VobizClient().rent_india_number("tenant-1")
    assert err.value.status_code == 503
