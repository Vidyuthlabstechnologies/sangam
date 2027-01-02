"""Calls, numbers and paid AI need an approved plan; a test phone needs its code.

What these pin: with no approved plan a business cannot draft an agent, use
/ai/, claim a phone line, start a live campaign or register a call; only an
admin can approve a plan, and an expired one counts as none; and the agent
rings a phone only after that phone was read a code that came back.
"""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from app.api import agents as agents_api
from app.config import settings
from app.core import campaign_engine as engine
from app.core.tenants import TenantService
from app.models.actor import Role

pytestmark = pytest.mark.asyncio

SECRET = "engine-test-secret"


@pytest.fixture(autouse=True)
def _gate_on(monkeypatch, _force_fixture_mode):
    monkeypatch.setattr(settings, "require_approved_plan", True)
    monkeypatch.setattr(settings, "call_engine_url", "http://engine.test")
    monkeypatch.setattr(settings, "call_engine_secret", SECRET)
    monkeypatch.setattr(engine, "utcnow_naive", lambda: datetime(2026, 11, 16, 5, 30))  # 11:00 IST


@pytest.fixture
def placed(monkeypatch):
    calls: list[dict] = []

    async def fake(payload):
        calls.append(payload)
        return "call-1"

    monkeypatch.setattr(agents_api, "_place_engine_call", fake)
    return calls


@pytest_asyncio.fixture
async def tenant(current_actor, db_session):
    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(tid, owner_actor_id=current_actor.id, business_name="Sri Clinic")
    await db_session.commit()
    return tid


async def _approve(db_session, tenant, *, until=None):
    row = await TenantService(db_session).get(tenant)
    row.plan_id, row.plan_valid_until = "starter", until
    await db_session.commit()


async def _agent(client, headers):
    r = await client.post("/agents", json={"name": "Front desk", "instructions": "Book visits."}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def test_nothing_that_spends_works_without_a_plan(client, auth_headers, tenant, db_session):
    agent = await _agent(client, auth_headers)
    refused = [
        await client.post("/agents/draft", json={"description": "A dental clinic in Mysuru"}, headers=auth_headers),
        await client.post("/ai/translate", json={"text": "hi", "target_language_code": "kn-IN"}, headers=auth_headers),
        await client.post("/lines", json={"business_number": "9812345678", "agent_id": agent["id"]},
                          headers=auth_headers),
        await client.post(f"/agents/{agent['id']}/call-me/code", json={"phone": "9812345678"}, headers=auth_headers),
        await client.post("/internal/calls", json={"agent_id": agent["id"]},
                          headers={"X-Call-Engine-Secret": SECRET}),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused), [r.text for r in refused]

    await _approve(db_session, tenant, until=datetime(2020, 1, 1))  # ran out
    r = await client.post("/agents/draft", json={"description": "A dental clinic in Mysuru"}, headers=auth_headers)
    assert r.status_code == 403

    await _approve(db_session, tenant, until=datetime.now() + timedelta(days=30))
    r = await client.post("/agents/draft", json={"description": "A dental clinic in Mysuru"}, headers=auth_headers)
    assert r.status_code == 200, r.text


async def test_only_an_admin_approves_a_plan(client, auth_headers, tenant, current_actor, db_session):
    body = {"tenant_id": tenant, "plan_id": "growth"}
    r = await client.put("/voice-agents/plan", json=body, headers=auth_headers)
    assert r.status_code == 403
    current_actor.roles = [Role.ADMIN]
    await db_session.commit()
    r = await client.put("/voice-agents/plan", json=body, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["approved"] is True


async def test_agent_rings_a_phone_only_after_its_code_came_back(
    client, auth_headers, tenant, db_session, placed
):
    await _approve(db_session, tenant)
    agent = await _agent(client, auth_headers)
    base = f"/agents/{agent['id']}/call-me"
    phone = {"phone": "9812345678"}

    r = await client.post(base, json=phone, headers=auth_headers)
    assert r.status_code == 403 and "Verify" in r.json()["detail"]
    assert placed == []

    r = await client.post(f"{base}/code", json=phone, headers=auth_headers)
    assert r.status_code == 202, r.text
    script = placed[0]["agent"]["first_line"]
    assert "agent_id" not in placed[0] and "AI" in script
    code = "".join(ch for ch in script.split("Again")[0] if ch.isdigit())

    wrong = "000000" if code != "000000" else "111111"
    r = await client.post(f"{base}/verify", json={**phone, "code": wrong}, headers=auth_headers)
    assert r.status_code == 422
    r = await client.post(f"{base}/verify", json={**phone, "code": code}, headers=auth_headers)
    assert r.status_code == 200, r.text

    r = await client.post(base, json=phone, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert placed[-1]["agent_id"] == agent["id"] and placed[-1]["to"] == "+919812345678"


async def test_owner_plan_summary_tracks_approval(client, auth_headers, tenant, db_session):
    async def summary():
        response = await client.get("/onboarding/business/me", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        return data["plan_id"], data["plan_status"], data["total_minutes_consumed"]

    assert await summary() == (None, "none", 0)
    await _approve(db_session, tenant, until=datetime(2020, 1, 1))
    assert await summary() == ("starter", "expired", 0)
    await _approve(db_session, tenant)
    await TenantService(db_session).record_usage(tenant, 90)
    await db_session.commit()
    assert await summary() == ("starter", "active", 1.5)
