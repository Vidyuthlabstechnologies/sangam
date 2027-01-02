"""A business getting its own number: identity check, payment, rental, calls.

Vobiz is in fixture mode or replaced here; no test reaches it.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException

from app.api import phone as phone_api
from app.config import settings
from app.core import phone_number, vobiz
from app.core.tenants import TenantService
from app.core.vobiz import VobizClient
from app.models.agent import Agent, AgentStatus
from app.models.vobiz_account import VobizAccount

pytestmark = pytest.mark.asyncio

ENGINE = {"X-Call-Engine-Secret": "engine-secret"}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.setattr(settings, "billing_enforce", True)
    monkeypatch.setattr(settings, "call_engine_secret", "engine-secret")
    monkeypatch.setattr(settings, "campaign_tick_secret", "tick-secret")
    # Ask Vobiz again at once, not after the app's usual pause.
    monkeypatch.setattr(phone_api, "APP_REFRESH_EVERY", timedelta(0))
    monkeypatch.setattr(phone_api, "WEBHOOK_REFRESH_EVERY", timedelta(0))


class Fake:
    """Vobiz as the tests drive it: what it says, and what it was asked to do."""

    def __init__(self, monkeypatch):
        self.kyc = ("pending", [])
        self.calls: list[str] = []
        self.fail: set[str] = set()
        fake = self

        def step(name, result=None):
            async def run(self, *args, **kwargs):
                fake.calls.append(name)
                if name in fake.fail:
                    raise HTTPException(status_code=502, detail=f"Vobiz could not {name}")
                return result(self, *args, **kwargs) if callable(result) else result

            return run

        async def kyc_status(self, sub_auth_id):
            return fake.kyc

        monkeypatch.setattr(VobizClient, "kyc_status", kyc_status)
        real_find = VobizClient.find_number

        async def find_number(self, tenant_id):
            fake.calls.append("find")
            return await real_find(self, tenant_id)

        monkeypatch.setattr(VobizClient, "find_number", find_number)
        for name in ("buy_number", "assign_number", "attach_number"):
            monkeypatch.setattr(VobizClient, name, step(name))


@pytest.fixture
def fake(monkeypatch) -> Fake:
    return Fake(monkeypatch)


@pytest.fixture
def settled(monkeypatch):
    monkeypatch.setattr(phone_number, "NUMBER_SETTLE", timedelta(0))


async def _start(client, headers, **body):
    body = {"business_type": "individual", "email": "owner@example.com", **body}
    return await client.post("/onboarding/phone", json=body, headers=headers)


async def _status(client, headers):
    return (await client.get("/onboarding/phone", headers=headers)).json()


async def _pay(client, headers):
    resp = await client.post(
        "/billing/play/verify",
        json={"product_id": "vyapar", "purchase_token": f"fixture:vyapar:{uuid.uuid4()}"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _for_engine(client, tenant_id):
    resp = await client.get("/internal/phone-number", params={"tenant_id": tenant_id}, headers=ENGINE)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_verify_pay_and_get_a_number(client, auth_headers, current_actor, db_session, fake):
    tid = str(current_actor.id)
    assert (await _status(client, auth_headers))["status"] == "not_started"
    assert (await _for_engine(client, tid)) == {"status": "none"}

    started = (await _start(client, auth_headers)).json()
    assert started["status"] == "identity_check_pending"
    assert started["verification_url"].startswith("https://kyc.vobiz.ai/")
    assert (await _for_engine(client, tid))["status"] == "blocked"

    fake.kyc = ("verified", [])
    assert (await _status(client, auth_headers))["status"] == "payment_needed"
    assert "buy_number" not in fake.calls  # nothing is rented before payment

    paid = await _pay(client, auth_headers)
    # Rented just now: it cannot place calls for about two minutes.
    assert paid["assigned_did"] and paid["provision"]["status"] == "assigned"
    assert (await _status(client, auth_headers))["status"] == "setting_up"
    assert (await _for_engine(client, tid))["status"] == "blocked"

    row = await phone_number.get(db_session, tid)
    row.number_bought_at -= phone_number.NUMBER_SETTLE
    await db_session.commit()
    ready = await _status(client, auth_headers)
    assert ready["status"] == "ready" and ready["number"] == paid["assigned_did"]

    keys = await _for_engine(client, tid)
    assert keys["status"] == "ready" and keys["caller_id"] == ready["number"]
    assert keys["auth_id"].startswith("SA_") and keys["auth_token"]
    assert keys["auth_token"] not in row.token_encrypted  # encrypted at rest
    assert row.email.startswith("owner+sangam") and row.email.endswith("@example.com")
    assert fake.calls.count("buy_number") == 1


async def test_internal_keys_need_the_engine_secret(client, current_actor):
    resp = await client.get("/internal/phone-number", params={"tenant_id": str(current_actor.id)})
    assert resp.status_code == 401


async def test_a_failed_check_says_which_document_and_opens_again(client, auth_headers, fake):
    await _start(client, auth_headers, business_type="private_limited")
    fake.kyc = ("failed", ["gst"])
    failed = await _status(client, auth_headers)
    assert failed["status"] == "identity_check_failed"
    assert failed["failed_documents"] == ["GST"] and "GST" in failed["message"]

    again = (await client.post("/onboarding/phone/retry", json={}, headers=auth_headers)).json()
    assert again["status"] == "identity_check_pending" and again["verification_url"]
    fake.kyc = ("verified", [])
    assert (await _status(client, auth_headers))["status"] == "payment_needed"


async def test_retry_needs_a_started_check(client, auth_headers):
    resp = await client.post("/onboarding/phone/retry", json={}, headers=auth_headers)
    assert resp.status_code == 404


async def test_start_needs_a_business_type_and_uses_the_signup_form(client, auth_headers):
    resp = await client.post("/onboarding/phone", json={}, headers=auth_headers)
    assert resp.status_code == 422
    await client.put("/onboarding/setup", json={"legal": {"business_type": "proprietor"}}, headers=auth_headers)
    assert (await _status(client, auth_headers))["suggested_business_type"] == "proprietorship"
    started = await client.post("/onboarding/phone", json={}, headers=auth_headers)
    assert started.status_code == 200, started.text
    assert started.json()["business_type"] == "proprietorship"


async def test_the_scheduler_covers_a_missed_webhook(
    client, auth_headers, current_actor, db_session, fake, settled
):
    await _start(client, auth_headers)
    await _pay(client, auth_headers)
    fake.kyc = ("verified", [])
    row = await phone_number.get(db_session, str(current_actor.id))
    row.checked_at -= phone_number.POLL_EVERY
    await db_session.commit()

    tick = await client.post("/campaigns/tick", headers={"X-Scheduler-Secret": "tick-secret"})
    assert tick.status_code == 200
    await db_session.refresh(row)
    assert row.number_ready_at is not None


async def test_the_webhook_is_only_a_nudge(client, auth_headers, current_actor, db_session, fake, settled):
    tid = str(current_actor.id)
    await _start(client, auth_headers)
    await _pay(client, auth_headers)
    bad = await client.post("/onboarding/phone/webhook", params={"tenant": tid, "t": "0" * 64})
    assert bad.status_code == 403

    good = {"tenant": tid, "t": phone_number.webhook_token(tid)}
    # The body claims success; only what Vobiz itself says counts.
    await client.post("/onboarding/phone/webhook", params=good, json={"kyc_status": "verified"})
    assert (await _status(client, auth_headers))["status"] == "identity_check_pending"
    fake.kyc = ("verified", [])
    assert (await client.post("/onboarding/phone/webhook", params=good, json={})).status_code == 200
    row = await phone_number.get(db_session, tid)
    assert row.number_ready_at is not None


async def test_a_failed_step_resumes_without_renting_twice(
    client, auth_headers, current_actor, db_session, fake, settled, monkeypatch
):
    await _start(client, auth_headers)
    fake.kyc = ("verified", [])
    fake.fail = {"assign_number"}
    paid = await _pay(client, auth_headers)
    assert paid["assigned_did"] is None and paid["provision"]["status"] == "setting_up"
    row = await phone_number.get(db_session, str(current_actor.id))
    assert row.number_bought_at is not None and row.claimed_until is None and row.last_error

    fake.fail = set()
    assert (await _status(client, auth_headers))["status"] == "ready"
    assert fake.calls.count("buy_number") == 1 and fake.calls.count("assign_number") == 2


async def test_only_one_worker_rents_the_number(client, auth_headers, current_actor, db_session, fake):
    await _start(client, auth_headers)
    row = await phone_number.get(db_session, str(current_actor.id))
    row.claimed_until = phone_number.now() + timedelta(minutes=1)
    await db_session.commit()
    fake.kyc = ("verified", [])
    await _pay(client, auth_headers)
    assert "buy_number" not in fake.calls


async def test_a_number_taken_by_another_business_is_not_rented_twice(
    client, auth_headers, current_actor, db_session, fake, monkeypatch
):
    taken = "+918064099999"
    db_session.add(VobizAccount(tenant_id=f"other-{uuid.uuid4()}", business_type="individual",
                                business_name="Other", email="o@example.com", number=taken))
    await db_session.commit()

    async def find_number(self, tenant_id):
        return taken

    monkeypatch.setattr(VobizClient, "find_number", find_number)
    await _start(client, auth_headers)
    fake.kyc = ("verified", [])
    paid = await _pay(client, auth_headers)  # the payment still goes through
    assert paid["assigned_did"] is None and paid["provision"]["status"] == "setting_up"
    assert "buy_number" not in fake.calls


def test_only_ordinary_numbers_are_picked():
    items = [{"e164": n} for n in ("+911409000001", "+912248000001", "+918064000001")]
    assert vobiz._pick_number(items) == "+918064000001"
    assert vobiz._pick_number(items[:2]) == "+912248000001"
    assert vobiz._pick_number(items[:1]) is None


async def test_the_line_uses_the_business_number(client, auth_headers, current_actor, db_session, fake, settled):
    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(tid, owner_actor_id=current_actor.id, business_name="Clinic")
    agent = Agent(id=str(uuid.uuid4()), tenant_id=tid, name="Front desk", direction="inbound",
                  status=AgentStatus.LIVE)
    db_session.add(agent)
    await db_session.commit()
    body = {"business_number": "9845012345", "agent_id": agent.id}

    await _start(client, auth_headers)
    await _pay(client, auth_headers)
    waiting = await client.post("/lines", json=body, headers=auth_headers)
    assert waiting.status_code == 409 and "identity check" in waiting.json()["detail"]

    fake.kyc = ("verified", [])
    number = (await _status(client, auth_headers))["number"]
    line = await client.post("/lines", json=body, headers=auth_headers)
    assert line.status_code == 201, line.text
    assert line.json()["forward_to_number"] == number
    second = await client.post("/lines", json={**body, "business_number": "9845099999"}, headers=auth_headers)
    assert second.status_code == 409


async def test_deleting_the_account_drops_personal_details(client, auth_headers, current_actor, db_session):
    tid = str(current_actor.id)
    await _start(client, auth_headers)
    assert "phone_account" in await TenantService(db_session).delete(tid)
    await db_session.commit()
    assert await phone_number.get(db_session, tid) is None


# ---- the Vobiz calls themselves -------------------------------------------


def _live(monkeypatch, handler):
    monkeypatch.setattr(settings, "use_fixtures", False)
    monkeypatch.setattr(settings, "vobiz_auth_id", "MA_MAIN")
    monkeypatch.setattr(settings, "vobiz_auth_token", "main-token")
    real = httpx.AsyncClient
    monkeypatch.setattr(
        vobiz.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )


async def test_vobiz_requests(monkeypatch):
    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        seen.append((request.method, path, request.headers["X-Auth-ID"]))
        if path.endswith("/sub-accounts/"):
            return httpx.Response(201, json={"auth_credentials": {"auth_id": "SA_1", "auth_token": "t1"}})
        if path.endswith("/kyc-sessions"):
            return httpx.Response(200, json={"widget_url": "https://kyc.vobiz.ai/s/1"})
        if path.endswith("/kyc/status"):
            return httpx.Response(200, json={"kyc_status": "failed", "pan_status": "failed"})
        if path.endswith("/sub-accounts/SA_1"):
            return httpx.Response(200, json={"kyc_calls_blocked": False})
        if path.endswith("/Application/"):
            return httpx.Response(201, json={"app_id": "app-1"})
        return httpx.Response(200, json={})

    _live(monkeypatch, handler)
    client = VobizClient()
    keys = await client.create_sub_account(name="Clinic", email="a+b@example.com", business_type="individual")
    assert keys == ("SA_1", "t1")
    assert await client.start_kyc("SA_1", redirect_url="https://a/done", webhook_url="https://a/hook")
    assert await client.kyc_status("SA_1") == ("failed", ["pan"])
    assert await client.calls_allowed("SA_1")
    await client.buy_number("+918064000001")
    await client.assign_number("+918064000001", "SA_1")
    assert await client.create_application(keys, name="n", answer_url="https://e/a", hangup_url="https://e/h") == "app-1"
    await client.attach_number(keys, "+918064000001", "app-1")
    assert seen == [
        ("POST", "/api/v1/accounts/MA_MAIN/sub-accounts/", "MA_MAIN"),
        ("POST", "/api/v1/sub-accounts/SA_1/kyc-sessions", "MA_MAIN"),
        ("GET", "/api/v1/sub-accounts/SA_1/kyc/status", "MA_MAIN"),
        ("GET", "/api/v1/accounts/MA_MAIN/sub-accounts/SA_1", "MA_MAIN"),
        ("POST", "/api/v1/Account/MA_MAIN/numbers/purchase-from-inventory", "MA_MAIN"),
        ("POST", "/api/v1/account/MA_MAIN/numbers/%2B918064000001/assign-subaccount", "MA_MAIN"),
        ("POST", "/api/v1/Account/SA_1/Application/", "SA_1"),
        ("POST", "/api/v1/Account/SA_1/numbers/%2B918064000001/application", "SA_1"),
    ]


async def test_the_identity_page_must_be_vobiz(monkeypatch):
    _live(monkeypatch, lambda request: httpx.Response(200, json={"widget_url": "https://kyc.example.com/s"}))
    with pytest.raises(HTTPException) as err:
        await VobizClient().start_kyc("SA_1", redirect_url="https://a", webhook_url="https://a")
    assert err.value.status_code == 502


async def test_a_refusal_from_vobiz_is_an_error(monkeypatch):
    _live(monkeypatch, lambda request: httpx.Response(401, json={"error": "secret detail"}))
    with pytest.raises(HTTPException) as err:
        await VobizClient().buy_number("+918064000001")
    assert err.value.status_code == 502 and "secret detail" not in err.value.detail
