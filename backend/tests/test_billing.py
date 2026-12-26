"""Subscriptions with the test payment provider.

Pins: the confirmed prices; signup bills setup + first month and activates only
when paid; minutes are counted per call rounded up; upgrade is pro rata and
immediate; downgrade and cancel wait for the period end; renewal bills extra
minutes; the test provider is refused in production; another business cannot
read your invoices; enforcement is off unless switched on.
"""
from datetime import timedelta

import pytest
from sqlalchemy import update

from app.config import settings
from app.core.billing import service as billing_service
from app.core.billing.service import BillingService, add_month
from app.core.tenants import TenantService
from app.models.billing import Subscription
from app.models.sangamitra_release import utcnow_naive

pytestmark = pytest.mark.asyncio


async def _pay_latest(client, headers):
    r = await client.post("/billing/subscription/pay", headers=headers)
    assert r.status_code == 200, r.text
    url = r.json()["checkout_url"]
    checkout_id = url.rsplit("/", 1)[-1]
    page = await client.get(f"/billing/test-checkout/{checkout_id}")
    assert page.status_code == 200 and "Pay (test)" in page.text
    done = await client.post(f"/billing/test-checkout/{checkout_id}/complete", content=b"result=paid")
    assert done.status_code == 303
    return checkout_id


async def test_plans_are_the_confirmed_prices(client):
    r = await client.get("/billing/plans")
    assert r.status_code == 200
    plans = {p["id"]: p for p in r.json()["plans"]}
    assert [plans[k]["monthly_price_inr"] for k in ("starter", "growth", "business")] == [7999, 19999, 49999]
    assert [plans[k]["included_minutes"] for k in ("starter", "growth", "business")] == [600, 1700, 4500]
    assert [plans[k]["overage_inr_per_minute"] for k in ("starter", "growth", "business")] == [15, 13, 12]
    assert [plans[k]["setup_fee_inr"] for k in ("starter", "growth", "business")] == [9999, 19999, 39999]
    assert r.json()["prices_exclude_gst"] is True


async def test_plan_overrides_change_unconfirmed_fields(client, monkeypatch):
    monkeypatch.setattr(settings, "plan_overrides_json", '{"starter": {"max_agents": 2, "monthly_price_paise": 1}}')
    plans = {p["id"]: p for p in (await client.get("/billing/plans")).json()["plans"]}
    assert plans["starter"]["max_agents"] == 2
    assert plans["starter"]["monthly_price_paise"] == 1


async def test_signup_pay_usage_upgrade_cancel(client, auth_headers, current_actor, db_session):
    tid = str(current_actor.id)
    r = await client.get("/billing/subscription", headers=auth_headers)
    assert r.status_code == 200 and r.json()["subscription"] is None and r.json()["status"] == "none"

    r = await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["subscription"]["status"] == "pending_payment"
    inv = body["invoice"]
    assert inv["subtotal_paise"] == 9_999_00 + 7_999_00
    assert inv["gst_paise"] == round(inv["subtotal_paise"] * 0.18)
    assert body["checkout"]["url"].startswith("http")

    await _pay_latest(client, auth_headers)
    state = (await client.get("/billing/subscription", headers=auth_headers)).json()
    assert state["subscription"]["status"] == "active"
    assert state["entitlements"]["can_call"] is True and state["entitlements"]["campaigns"] is False

    # Calls of 61 s and 30 s count as 2 + 1 minutes.
    svc = TenantService(db_session)
    await svc.get_or_create(tid, owner_actor_id=current_actor.id)
    await svc.record_usage(tid, 61)
    await svc.record_usage(tid, 30)
    await db_session.commit()
    state = (await client.get("/billing/subscription", headers=auth_headers)).json()
    assert state["usage"]["minutes_used"] == 3 and state["minutes_included"] == 600

    # Upgrade: immediate, pro rata price difference plus the setup difference.
    r = await client.post("/billing/subscription", json={"plan_id": "growth"}, headers=auth_headers)
    assert r.status_code == 200, r.text
    up = r.json()
    assert up["subscription"]["plan_id"] == "growth"
    lines = {ln["kind"]: ln["amount_paise"] for ln in up["invoice"]["lines"]}
    assert lines["setup"] == 19_999_00 - 9_999_00
    assert 0 < lines["plan"] <= 19_999_00 - 7_999_00

    # Downgrade waits for the period end.
    r = await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)
    assert r.json()["subscription"]["plan_id"] == "growth"
    assert r.json()["subscription"]["scheduled_plan_id"] == "starter"
    assert r.json()["invoice"] is None

    r = await client.post("/billing/subscription/cancel", headers=auth_headers)
    assert r.json()["subscription"]["cancel_at_period_end"] is True
    r = await client.post("/billing/subscription/resume", headers=auth_headers)
    assert r.json()["subscription"]["cancel_at_period_end"] is False

    invoices = (await client.get("/billing/invoices", headers=auth_headers)).json()
    assert [i["kind"] for i in invoices][-1] == "signup"
    html = await client.get(invoices[-1]["url"])
    assert html.status_code == 200 and "Tax invoice" in html.text and "PAID" in html.text
    bad = await client.get(f"/billing/invoices/{invoices[-1]['id']}/html?key=wrongwrongwrong")
    assert bad.status_code == 404


async def test_renewal_bills_extra_minutes_and_applies_downgrade(client, auth_headers, current_actor, db_session):
    tid = str(current_actor.id)
    await client.post("/billing/subscription", json={"plan_id": "growth"}, headers=auth_headers)
    await _pay_latest(client, auth_headers)
    await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)

    past = utcnow_naive() - timedelta(days=1)
    await db_session.execute(
        update(Subscription).where(Subscription.tenant_id == tid).values(
            period_minutes_used=1_710, current_period_end=past, current_period_start=past - timedelta(days=30)
        )
    )
    await db_session.commit()
    result = await BillingService(db_session).renew_due()
    await db_session.commit()
    assert result["renewed"] >= 1

    state = (await client.get("/billing/subscription", headers=auth_headers)).json()
    assert state["subscription"]["plan_id"] == "starter"
    assert state["subscription"]["status"] == "past_due"
    assert state["usage"]["minutes_used"] == 0
    assert state["entitlements"]["can_call"] is True  # inside the grace days
    renewal = (await client.get("/billing/invoices", headers=auth_headers)).json()[0]
    lines = {ln["kind"]: ln for ln in renewal["lines"]}
    assert lines["overage"]["quantity"] == 10 and lines["overage"]["unit_paise"] == 13_00
    assert lines["plan"]["amount_paise"] == 7_999_00

    await _pay_latest(client, auth_headers)
    state = (await client.get("/billing/subscription", headers=auth_headers)).json()
    assert state["subscription"]["status"] == "active"


async def test_cancel_ends_at_period_end(client, auth_headers, current_actor, db_session):
    tid = str(current_actor.id)
    await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)
    await _pay_latest(client, auth_headers)
    await client.post("/billing/subscription/cancel", headers=auth_headers)
    await db_session.execute(
        update(Subscription).where(Subscription.tenant_id == tid).values(
            current_period_end=utcnow_naive() - timedelta(minutes=1)
        )
    )
    await db_session.commit()
    await BillingService(db_session).renew_due()
    await db_session.commit()
    state = (await client.get("/billing/subscription", headers=auth_headers)).json()
    assert state["subscription"]["status"] == "canceled"
    assert state["entitlements"]["can_call"] is False


async def test_unpaid_signup_cancel_voids(client, auth_headers):
    await client.post("/billing/subscription", json={"plan_id": "business"}, headers=auth_headers)
    r = await client.post("/billing/subscription/cancel", headers=auth_headers)
    assert r.json()["subscription"]["status"] == "canceled"
    invoices = (await client.get("/billing/invoices", headers=auth_headers)).json()
    assert invoices[0]["status"] == "void"


async def test_unknown_plan_and_same_plan(client, auth_headers):
    assert (await client.post("/billing/subscription", json={"plan_id": "gold"}, headers=auth_headers)).status_code == 404
    await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)
    await _pay_latest(client, auth_headers)
    r = await client.post("/billing/checkout", json={"plan_id": "starter"}, headers=auth_headers)
    assert r.status_code == 409


async def test_test_provider_refused_in_production(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "billing_provider", "test")
    r = await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)
    assert r.status_code == 503
    assert (await client.get("/billing/test-checkout/00000000-0000-0000-0000-000000000000")).status_code == 404
    state = (await client.get("/billing/subscription", headers=auth_headers)).json()
    assert state["payments_enabled"] is False and state["subscription"] is None


async def test_enforcement_only_when_switched_on(db_session, monkeypatch):
    from fastapi import HTTPException

    from app.api.billing import require_can_call

    await require_can_call(db_session, "no-such-business")  # off: never blocks
    monkeypatch.setattr(settings, "billing_enforce", True)
    with pytest.raises(HTTPException) as exc:
        await require_can_call(db_session, "no-such-business")
    assert exc.value.status_code == 402


async def test_admin_activates_offline_sale(client, auth_headers, current_actor, db_session):
    from app.models.actor import Role

    current_actor.roles = [Role.ADMIN]
    await db_session.commit()
    await TenantService(db_session).get_or_create("offline-client", business_name="Offline Client")
    await db_session.commit()
    r = await client.post(
        "/billing/admin/subscriptions",
        json={"tenant_id": "offline-client", "plan_id": "business", "mark_paid": True, "waive_setup_fee": True},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["subscription"]["status"] == "active"
    assert r.json()["invoice"]["subtotal_paise"] == 49_999_00


async def test_admin_route_needs_admin(client, auth_headers):
    r = await client.post("/billing/admin/subscriptions", json={"tenant_id": "x-co", "plan_id": "starter"},
                          headers=auth_headers)
    assert r.status_code == 403


async def test_other_business_cannot_read_invoice(client, auth_headers, db_session):
    await client.post("/billing/subscription", json={"plan_id": "starter"}, headers=auth_headers)
    inv = (await client.get("/billing/invoices", headers=auth_headers)).json()[0]
    r = await client.get(f"/billing/invoices/{inv['id']}?tenant_id=surya-enterprises", headers=auth_headers)
    assert r.status_code == 404


def test_add_month_clamps_day():
    from datetime import datetime

    assert add_month(datetime(2027, 1, 31)) == datetime(2027, 2, 28)
    assert add_month(datetime(2026, 12, 15)) == datetime(2027, 1, 15)
    assert billing_service.billable_minutes(60) == 1 and billing_service.billable_minutes(61) == 2
