"""Campaigns dialling through our own call engine instead of Samvaad.

What these pin: a business dials through Samvaad unless an admin sets its
call_provider to "own"; only admins change it; with "own" and the engine
configured, live calls go to POST /calls on the engine (never to Samvaad) with
to, tenant_id, campaign_contact_id and the agent; a 429 leaves the contact
queued for the next tick while 409/422 fail it; an unconfigured engine falls
back to Samvaad; the engine's end-of-call event settles the contact (success,
opt-out onto the do-not-call list, hand-off to staff) and refills the line;
the event route needs the engine secret; and simulations or closed calling
hours never reach either provider. No real network: the engine is an
httpx.MockTransport.
"""
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import settings
from app.core import campaign_engine as engine
from app.core.call_engine_client import CallEngineClient
from app.core.samvaad import SamvaadClient
from app.core.tenants import TenantService
from app.main import app as backend_app
from app.models.actor import Role
from app.models.campaign import CampaignContact, DoNotCallEntry
from app.models.samvaad import SamvaadAgentBinding
from app.models.voice_callback import VoiceCallback
from call_engine import campaign as call_campaign
from call_engine import plivo
from call_engine import server as engine_server
from call_engine.agent import AgentConfig
from call_engine.backend_client import BackendClient

pytestmark = pytest.mark.asyncio

APP_ID = "realty-caller"
ENGINE_SECRET = "engine-test-secret"


@pytest_asyncio.fixture
async def tenant(current_actor, db_session):
    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(
        tid, owner_actor_id=current_actor.id, business_name="Sri Sai Developers"
    )
    db_session.add(SamvaadAgentBinding(
        tenant_id=tid, app_id=APP_ID, app_version=3, label="Sales",
        connection_id="conn-exotel-001", agent_phone_number="+918047168000",
    ))
    await db_session.commit()
    return tid


@pytest_asyncio.fixture
async def own_tenant(tenant, db_session):
    row = await TenantService(db_session).get(tenant)
    row.call_provider = "own"
    await db_session.commit()
    return tenant


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = datetime(2026, 11, 16, 5, 30)  # 11:00 IST on a weekday

    c = Clock()
    monkeypatch.setattr(engine, "utcnow_naive", lambda: c.now)
    return c


class FakeEngine:
    """Answers POST /calls like the engine. ``replies`` queues status codes; 202 when empty."""

    def __init__(self):
        self.requests: list[dict] = []
        self.secrets: list[str | None] = []
        self.replies: list[int | Exception] = []
        self.n = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        import json

        assert request.method == "POST" and request.url.path == "/calls"
        self.secrets.append(request.headers.get("X-Call-Engine-Secret"))
        reply = self.replies.pop(0) if self.replies else 202
        if isinstance(reply, Exception):
            raise reply
        self.requests.append(json.loads(request.content))
        if reply == 202:
            self.n += 1
            # Like the engine: uuid4().hex.
            return httpx.Response(202, json={"call_id": uuid.uuid4().hex, "status": "dialling"})
        detail = {429: "all call slots are busy", 409: "calls are allowed only 09:00 to 21:00 IST",
                  422: "to must be an Indian mobile, +91XXXXXXXXXX"}.get(reply, "boom")
        return httpx.Response(reply, json={"detail": detail})


@pytest.fixture
def fake_engine(monkeypatch):
    fake = FakeEngine()
    monkeypatch.setattr(settings, "call_engine_url", "http://engine.test")
    monkeypatch.setattr(settings, "call_engine_secret", ENGINE_SECRET)
    monkeypatch.setattr(CallEngineClient, "transport", httpx.MockTransport(fake.handler))
    return fake


@pytest.fixture
def samvaad_placed(monkeypatch):
    calls: list[dict] = []
    real = SamvaadClient.create_outbound_call

    async def spy(self, **kwargs):
        attempt_id = await real(self, **kwargs)
        calls.append({**kwargs, "attempt_id": attempt_id})
        return attempt_id

    monkeypatch.setattr(SamvaadClient, "create_outbound_call", spy)
    return calls


def _csv(n: int) -> str:
    lines = ["name,phone,language,plot_size"]
    for i in range(n):
        lines.append(f"Customer {i},98765{i:05d},te,200 sq yd")
    return "\n".join(lines)


async def _started(client, headers, n=4, **overrides):
    body = {
        "name": "Villa plots", "mode": "live", "app_id": APP_ID, "goal": "Site visit booked",
        "target_count": 2, "language": "Telugu", "concurrency": 2, "consent_confirmed": True,
        "success_variable": "visit_booked", "success_values": ["yes"],
        "opening_line": "Hello {name}, calling about villa plots.", **overrides,
    }
    r = await client.post("/campaigns", json=body, headers=headers)
    assert r.status_code == 201, r.text
    c = r.json()
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(n)}, headers=headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _event(client, contact_id, *, secret=ENGINE_SECRET, **body):
    return await client.post(
        "/campaigns/engine-events",
        json={"campaign_contact_id": str(contact_id), "status": "completed", **body},
        headers={"X-Call-Engine-Secret": secret} if secret else {},
    )


async def _contact(db_session, campaign, phone):
    return (await db_session.execute(select(CampaignContact).where(
        CampaignContact.campaign_id == uuid.UUID(campaign["id"]), CampaignContact.phone == phone,
    ))).scalar_one()


# ------------------------------------------------------------------ the switch


async def test_provider_defaults_to_samvaad_and_only_admins_change_it(
    client, auth_headers, tenant, current_actor, db_session
):
    r = await client.get("/voice-agents/call-provider", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["call_provider"] == "samvaad"

    r = await client.put("/voice-agents/call-provider", json={"tenant_id": tenant, "call_provider": "own"},
                         headers=auth_headers)
    assert r.status_code == 403

    current_actor.roles = [Role.ADMIN]
    await db_session.commit()
    r = await client.put("/voice-agents/call-provider", json={"tenant_id": tenant, "call_provider": "own"},
                         headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"tenant_id": tenant, "call_provider": "own", "own_engine_available": False}
    r = await client.put("/voice-agents/call-provider", json={"tenant_id": tenant, "call_provider": "twilio"},
                         headers=auth_headers)
    assert r.status_code == 422
    assert (await TenantService(db_session).get(tenant)).call_provider == "own"


async def test_unconfigured_engine_falls_back_to_samvaad(
    client, auth_headers, own_tenant, clock, samvaad_placed, monkeypatch
):
    monkeypatch.setattr(settings, "call_engine_url", None)
    monkeypatch.setattr(settings, "call_engine_secret", None)
    c = await _started(client, auth_headers)
    assert c["counts"] == {"dialing": 2, "pending": 2}
    assert len(samvaad_placed) == 2


# ------------------------------------------------------------------ dialling


async def test_own_provider_dials_through_engine_not_samvaad(
    client, auth_headers, own_tenant, clock, fake_engine, samvaad_placed, db_session
):
    c = await _started(client, auth_headers)
    assert c["counts"] == {"dialing": 2, "pending": 2}
    assert samvaad_placed == []
    assert len(fake_engine.requests) == 2
    assert fake_engine.secrets == [ENGINE_SECRET, ENGINE_SECRET]

    first = fake_engine.requests[0]
    contact = await _contact(db_session, c, "+919876500000")
    assert first["to"] == "+919876500000"
    assert first["tenant_id"] == own_tenant
    assert first["campaign_contact_id"] == str(contact.id)
    assert "agent_id" not in first
    agent = first["agent"]
    assert agent["business"] == "Sri Sai Developers"
    assert agent["language"] == "te"
    assert "Site visit booked" in agent["instructions"] and "200 sq yd" in agent["instructions"]
    assert "AI assistant" in agent["instructions"]
    # The opener carries the AI disclosure and the contact's name.
    assert agent["first_line"].startswith("AI assistant from Sri Sai Developers.")
    assert "Customer 0" in agent["first_line"]
    await db_session.refresh(contact)
    assert contact.status == "dialing" and contact.attempts == 1 and contact.call_id is not None


def test_payload_sends_agent_id_when_the_campaign_has_one():
    campaign = SimpleNamespace(
        tenant_id="t-1", agent_id="agent-42", business_name="B", language="Hindi",
        goal="g", pitch=None, opening_line=None,
    )
    contact = SimpleNamespace(id="c-1", phone="+919876500000", name="A", language=None, variables=None)
    assert engine.engine_call_payload(campaign, contact) == {
        "to": "+919876500000", "tenant_id": "t-1", "campaign_contact_id": "c-1", "agent_id": "agent-42",
    }
    campaign.agent_id = None
    payload = engine.engine_call_payload(campaign, contact)
    assert payload["agent"]["language"] == "hi" and "first_line" not in payload["agent"]


async def test_busy_engine_keeps_contacts_queued_and_refusals_fail_them(
    client, auth_headers, own_tenant, clock, fake_engine, db_session
):
    fake_engine.replies = [429, 422]
    c = await _started(client, auth_headers)
    # Contacts are dialled in order but answered concurrently; check by outcome.
    assert c["counts"] == {"pending": 3, "failed": 1}
    assert "busy" in c["hold_reason"]
    rows = (await db_session.execute(
        select(CampaignContact).where(CampaignContact.campaign_id == uuid.UUID(c["id"]))
    )).scalars().all()
    failed = [r for r in rows if r.status == "failed"]
    assert len(failed) == 1 and "Indian mobile" in failed[0].summary
    queued = [r for r in rows if r.status == "pending"]
    assert all(r.attempts == 0 and r.call_id is None for r in queued)

    # The next poll retries the queue: one 409 (outside hours at the engine) fails, one is placed.
    fake_engine.replies = [409]
    r = await client.get(f"/campaigns/{c['id']}", headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["counts"] == {"dialing": 1, "pending": 1, "failed": 2}


async def test_unreachable_engine_keeps_contacts_queued(
    client, auth_headers, own_tenant, clock, fake_engine
):
    fake_engine.replies = [httpx.ConnectError("refused"), httpx.ConnectError("refused")]
    c = await _started(client, auth_headers)
    assert c["counts"] == {"pending": 4}
    assert "unreachable" in c["hold_reason"]


async def test_simulation_and_closed_hours_never_reach_a_provider(
    client, auth_headers, own_tenant, clock, fake_engine, samvaad_placed
):
    r = await client.post("/campaigns", json={
        "name": "Demo", "mode": "simulation", "goal": "g", "target_count": 1, "concurrency": 3,
    }, headers=auth_headers)
    assert r.status_code == 201, r.text
    sim = r.json()
    await client.post(f"/campaigns/{sim['id']}/contacts", json={"csv": _csv(3)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{sim['id']}/start", json={}, headers=auth_headers)
    assert r.json()["counts"] == {"dialing": 3}

    clock.now = datetime(2026, 11, 16, 16, 0)  # 21:30 IST
    c = await _started(client, auth_headers)
    assert "calling hours" in c["hold_reason"]
    assert fake_engine.requests == [] and samvaad_placed == []


async def test_live_start_still_needs_consent_with_own_engine(
    client, auth_headers, own_tenant, clock, fake_engine
):
    r = await client.post("/campaigns", json={
        "name": "x", "mode": "live", "app_id": APP_ID, "goal": "g", "target_count": 1,
    }, headers=auth_headers)
    c = r.json()
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(2)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert r.status_code == 409 and "DND" in r.json()["detail"]
    assert fake_engine.requests == []


async def test_do_not_call_list_is_checked_before_the_engine(
    client, auth_headers, own_tenant, clock, fake_engine, db_session
):
    r = await client.post("/campaigns", json={
        "name": "x", "mode": "live", "app_id": APP_ID, "goal": "g", "target_count": 1,
        "concurrency": 2, "consent_confirmed": True,
    }, headers=auth_headers)
    c = r.json()
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(2)}, headers=auth_headers)
    # Added after upload (asked to stop on another campaign): the dial step must still catch it.
    db_session.add(DoNotCallEntry(tenant_id=own_tenant, phone="+919876500000", reason="opted_out"))
    await db_session.commit()
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert r.json()["counts"] == {"dialing": 1, "suppressed": 1}
    assert [p["to"] for p in fake_engine.requests] == ["+919876500001"]


# ------------------------------------------------------------------ events


async def test_engine_event_settles_contact_and_refills(
    client, auth_headers, own_tenant, clock, fake_engine, db_session
):
    c = await _started(client, auth_headers)
    first = await _contact(db_session, c, "+919876500000")
    r = await _event(
        client, first.id, final_vars={"visit_booked": "Yes", "summary": "Booked Sat 11am"}, billed_seconds=74,
        transcript=[{"role": "agent", "text": "Shall I book?"}, {"role": "user", "text": "Yes, Saturday."}],
    )
    assert r.status_code == 200, r.text
    assert len(fake_engine.requests) == 3  # the freed line was refilled
    await db_session.refresh(first)
    assert first.status == "connected" and first.succeeded
    assert first.summary == "Booked Sat 11am" and first.duration_seconds == 74
    assert first.transcript[1] == {"role": "user", "content": "Yes, Saturday."}
    tenant = await TenantService(db_session).get(own_tenant)
    await db_session.refresh(tenant)
    assert tenant.total_seconds_consumed == 74

    # A repeat of the same event changes nothing and dials nobody.
    r = await _event(client, first.id, final_vars={"visit_booked": "Yes"})
    assert r.status_code == 200
    assert len(fake_engine.requests) == 3
    detail = (await client.get(f"/campaigns/{c['id']}", headers=auth_headers)).json()
    assert detail["success_count"] == 1


async def test_engine_event_opt_out_and_handoff(client, auth_headers, own_tenant, clock, fake_engine, db_session):
    c = await _started(client, auth_headers)
    a = await _contact(db_session, c, "+919876500000")
    b = await _contact(db_session, c, "+919876500001")
    assert (await _event(client, a.id, final_vars={"opt_out": "true"})).status_code == 200
    assert (await _event(client, b.id, final_vars={"callback_requested": "yes"})).status_code == 200
    dnc = (await db_session.execute(select(DoNotCallEntry.phone).where(DoNotCallEntry.tenant_id == own_tenant)))
    assert dnc.scalars().all() == ["+919876500000"]
    callbacks = (await db_session.execute(select(VoiceCallback).where(VoiceCallback.tenant_id == own_tenant)))
    assert [cb.caller_phone for cb in callbacks.scalars().all()] == ["+919876500001"]


async def test_engine_event_no_answer_is_retried_when_attempts_remain(
    client, auth_headers, own_tenant, clock, fake_engine, db_session
):
    c = await _started(client, auth_headers, n=2, max_attempts=2)
    a = await _contact(db_session, c, "+919876500000")
    assert (await _event(client, a.id, status="not_answered")).status_code == 200
    await db_session.refresh(a)
    # Back in the queue, and the refill dialled it again straight away.
    assert a.attempts == 2 and a.status == "dialing"


async def test_engine_event_route_needs_the_secret(client, auth_headers, own_tenant, clock, fake_engine, db_session, monkeypatch):
    c = await _started(client, auth_headers)
    a = await _contact(db_session, c, "+919876500000")
    assert (await _event(client, a.id, secret="wrong")).status_code == 401
    assert (await _event(client, a.id, secret=None)).status_code == 401
    assert (await _event(client, uuid.uuid4())).status_code == 404
    await db_session.refresh(a)
    assert a.status == "dialing"
    monkeypatch.setattr(settings, "call_engine_secret", None)
    assert (await _event(client, a.id)).status_code == 404


async def test_engine_event_never_settles_a_samvaad_call(
    client, auth_headers, tenant, clock, fake_engine, samvaad_placed, db_session
):
    c = await _started(client, auth_headers)  # tenant stays on samvaad
    assert len(samvaad_placed) == 2 and fake_engine.requests == []
    a = await _contact(db_session, c, "+919876500000")
    assert (await _event(client, a.id, final_vars={"visit_booked": "yes"})).status_code == 200
    await db_session.refresh(a)
    assert a.status == "dialing"


async def test_stale_engine_calls_are_written_off(client, auth_headers, own_tenant, clock, fake_engine, db_session):
    c = await _started(client, auth_headers, n=2)
    clock.now += timedelta(minutes=21)
    counts = (await client.get(f"/campaigns/{c['id']}/live", headers=auth_headers))
    assert counts.status_code == 200
    a = await _contact(db_session, c, "+919876500000")
    await db_session.refresh(a)
    assert a.status == "failed" and "No outcome" in a.summary


# ------------------------------------------------------- engine and backend together


def test_campaign_runtime_records_the_outcome_and_an_opt_out_sticks():
    agent = AgentConfig(business="Sri Sai", language="en", instructions="Book a site visit.")
    runtime = call_campaign.runtime_for_campaign(agent)
    assert not runtime.inline
    assert [t["name"] for t in runtime.llm_tools()] == ["record_outcome"]
    assert "record_outcome" in runtime.system_prompt

    outcome: dict = {}
    call_campaign.run_tool(outcome, "record_outcome", {"summary": "Stop calling", "opt_out": True})
    call_campaign.run_tool(outcome, "record_outcome", {"summary": "Bye", "opt_out": False, "goal_achieved": "no"})
    assert outcome["opt_out"] is True and outcome["goal_achieved"] is False
    body = call_campaign.report(
        campaign_contact_id="c", status="not_answered", hangup_cause="Busy Line", stream_started=False,
        transcript=[], outcome=outcome, billed_seconds=0,
    )
    assert body["status"] == "busy" and "_opted_out" not in body["final_vars"]


async def test_own_engine_campaign_call_reports_back_to_the_backend(
    client, auth_headers, own_tenant, clock, db_session, monkeypatch
):
    """Backend dials the real engine app, Plivo hangs up, and the result lands on the contact."""
    placed: list[dict] = []

    async def fake_start_call(**kw):
        placed.append(kw)
        return f"req-{len(placed)}"

    monkeypatch.setattr(plivo, "start_call", fake_start_call)
    monkeypatch.setattr(engine_server, "within_call_window", lambda now=None: True)
    monkeypatch.setattr(settings, "call_engine_url", "http://engine.test")
    monkeypatch.setattr(settings, "call_engine_secret", ENGINE_SECRET)
    backend = BackendClient("http://test", ENGINE_SECRET, transport=httpx.ASGITransport(app=backend_app))
    engine_app = engine_server.create_app(
        engine_server.Settings(
            plivo_auth_id="MA1", plivo_auth_token="tok", plivo_from_number="918000000000",
            sarvam_api_key="sk", public_url="https://engine.example.in", secret=ENGINE_SECRET,
        ),
        backend=backend,
    )
    monkeypatch.setattr(CallEngineClient, "transport", httpx.ASGITransport(app=engine_app))

    c = await _started(client, auth_headers, n=2)
    assert c["counts"] == {"dialing": 2}

    rec = next(r for r in engine_app.state.calls.values() if r.to == "+919876500000")
    # What the media stream and the model would have left behind.
    rec.stream_started = rec.stream_done = True
    rec.transcript.extend([{"role": "agent", "text": "Shall I book?"}, {"role": "caller", "text": "Yes. Then stop calling."}])
    call_campaign.run_tool(rec.outcome, "record_outcome", {"summary": "Booked", "goal_achieved": True, "opt_out": True})

    token = plivo.call_token(ENGINE_SECRET, rec.call_id)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=engine_app), base_url="http://engine.test") as eng:
        r = await eng.post(f"/plivo/hangup?call={rec.call_id}&t={token}", data={"BillDuration": "60"})
        assert r.status_code == 200, r.text
    await engine_app.state.drain_events()

    contact = await _contact(db_session, c, "+919876500000")
    await db_session.refresh(contact)
    assert contact.status == "connected" and contact.succeeded and contact.opted_out
    assert contact.summary == "Booked" and contact.duration_seconds == 60
    assert contact.transcript[1] == {"role": "user", "content": "Yes. Then stop calling."}
    dnc = await db_session.scalar(select(DoNotCallEntry.phone).where(DoNotCallEntry.tenant_id == own_tenant))
    assert dnc == "+919876500000"


async def test_previous_attempt_cannot_settle_retry(client, auth_headers, own_tenant, clock, fake_engine, db_session):
    c = await _started(client, auth_headers, n=2, max_attempts=2)
    a = await _contact(db_session, c, "+919876500000")
    old = str(a.call_id)
    assert (await _event(client, a.id, attempt_id=old, status="busy")).status_code == 200
    await db_session.refresh(a)
    new = str(a.call_id)
    assert old != new
    await _event(client, a.id, attempt_id=old, status="busy")
    await db_session.refresh(a)
    assert a.status == "dialing"
    await _event(client, a.id, attempt_id=new, final_vars={"visit_booked": "Yes"})
    for _ in range(2):
        await _event(client, a.id, attempt_id=new, billed_seconds=60)
    await db_session.refresh(a)
    assert a.succeeded and a.duration_seconds == 60
    tenant = await TenantService(db_session).get(own_tenant)
    await db_session.refresh(tenant)
    assert tenant.total_seconds_consumed == 60


async def test_success_field_never_overrides_opt_out(client, auth_headers, own_tenant, clock, fake_engine, db_session):
    c = await _started(client, auth_headers, n=2, success_variable="opt_out", success_values=["booked"])
    a = await _contact(db_session, c, "+919876500000")
    await _event(client, a.id, final_vars={"goal_achieved": True, "opt_out": True})
    await db_session.refresh(a)
    assert a.opted_out
    assert await db_session.scalar(select(DoNotCallEntry.phone).where(DoNotCallEntry.tenant_id == own_tenant)) == a.phone
