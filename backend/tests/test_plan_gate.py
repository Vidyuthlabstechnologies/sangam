"""Calls, numbers and paid AI need an approved plan; a test phone needs its code.

What these pin: with no approved plan a business cannot draft an agent, use
/ai/, claim a phone line, start a live campaign or register a call; only an
admin can approve a plan, and an expired one counts as none; and the agent
rings a phone only after that phone was read a code that came back.
"""
import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.api import agents as agents_api
from app.config import settings
from app.core import campaign_engine as engine
from app.core.plan_access import PLAN_NEEDED
from app.core.tenants import TenantService
from app.models.actor import Role
from app.models.rate_counter import RateCounter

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


async def test_trying_a_saved_agent_needs_a_plan(client, auth_headers, tenant, db_session):
    made = await client.post("/onboarding/ingest-voice", headers=auth_headers, json={
        "transcript": "Sri Lakshmi Dental Clinic in Mysuru, root canal Rs 3000", "language_code": "en-IN"})
    assert made.status_code == 200, made.text  # setting up the agent stays free

    async def preview():
        r = await client.post("/onboarding/preview-turn", headers=auth_headers,
                              json={"caller_utterance": "Any slots tomorrow?", "caller_language": "en-IN"})
        return r.status_code

    assert await preview() == 403
    await _approve(db_session, tenant)
    assert await preview() == 200


async def test_document_reading_and_agent_steps_need_a_plan(
    client, auth_headers, tenant, db_session, owned_workflow
):
    vendor = (await client.post("/vendors", json={"name": "Meridian"}, headers=auth_headers)).json()

    async def both():
        upload = await client.post(f"/vendors/{vendor['id']}/documents", headers=auth_headers,
                                   files={"file": ("licence.pdf", b"%PDF-1.4 x", "application/pdf")})
        step = await client.post(f"/autonomous/execute/{owned_workflow.id}", headers=auth_headers)
        return [upload.status_code, step.status_code]

    assert await both() == [403, 403]
    await _approve(db_session, tenant)
    assert await both() == [201, 200]


class _Socket:
    def __init__(self):
        self.sent, self.accepted, self.closed = [], False, None

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000):
        self.closed = code

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def send_denial_response(self, response):
        self.refused = response.status_code


async def test_socket_transcription_needs_a_plan(monkeypatch):
    from app.core import sarvam
    from app.core.streaming import StreamManager

    calls = []

    async def transcribe(self, **kw):
        calls.append(kw)
        return SimpleNamespace(transcript="hello", language_code="en-IN")

    monkeypatch.setattr(sarvam.SarvamAI, "speech_to_text", transcribe)
    manager, ws = StreamManager(), _Socket()
    assert await manager.connect(ws, "actor-1")
    chunk = json.dumps({"event": "voice_chunk", "data": {"audio": "UklGRg=="}})

    async def answer(value):
        return value

    await manager.handle_message(ws, chunk)  # no check supplied: refuse
    await manager.handle_message(ws, chunk, refuse_transcription=lambda _a: answer("No plan"))
    assert calls == [] and [m["event"] for m in ws.sent[1:]] == ["error", "error"]
    await manager.handle_message(ws, chunk, refuse_transcription=lambda _a: answer(None))
    assert len(calls) == 1 and ws.sent[-1]["event"] == "voice_transcript"
    await manager.disconnect(ws)


async def test_the_main_socket_checks_the_plan(monkeypatch, test_engine, db_session, tenant, current_actor):
    """The route itself supplies the check, against the database."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.api import ws as ws_api

    checks = []

    async def handle(_ws, _raw, can_subscribe=None, refuse_transcription=None):
        checks.append(await refuse_transcription(str(current_actor.id)))

    class Socket(_Socket):
        headers: dict = {}

        def __init__(self):
            super().__init__()
            self.left = 1

        async def receive_text(self):
            if not self.left:
                raise ws_api.WebSocketDisconnect()
            self.left -= 1
            return "{}"

    async def verified(_token):
        return {}

    async def linked(_session, _claims):
        return current_actor

    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(ws_api, "async_session_factory", sessions)
    monkeypatch.setattr(ws_api, "verify_access_token_async", verified)
    monkeypatch.setattr(ws_api, "link_actor", linked)
    monkeypatch.setattr(ws_api.stream_manager, "handle_message", handle)
    async with sessions() as s:
        await ws_api.websocket_endpoint(Socket(), token="t", session=s)
    await _approve(db_session, tenant)
    async with sessions() as s:
        await ws_api.websocket_endpoint(Socket(), token="t", session=s)
    assert checks == [PLAN_NEEDED, None]

    # The pace is counted in the database, so another instance sees it too.
    monkeypatch.setattr(ws_api, "MAX_STT_PER_MINUTE", 0)
    assert "slow down" in await ws_api._refuse_transcription(str(current_actor.id))


async def test_sockets_and_transcription_pace_are_capped_per_person():
    from app.core.streaming import MAX_SOCKETS_PER_ACTOR, MAX_STT_PER_MINUTE, StreamManager

    manager = StreamManager()
    sockets = [_Socket() for _ in range(MAX_SOCKETS_PER_ACTOR)]
    assert all([await manager.connect(s, "a") for s in sockets])
    extra = _Socket()
    assert not await manager.connect(extra, "a") and not extra.accepted and extra.refused == 503
    assert await manager.connect(_Socket(), "b")

    for i in range(MAX_STT_PER_MINUTE):
        assert manager.allow_transcription(sockets[i % 2], "AAAA") is None
    assert manager.allow_transcription(sockets[2], "AAAA") is not None
    await manager.disconnect(sockets[0])  # reconnecting does not reset the pace
    assert await manager.connect(extra, "a")
    assert manager.allow_transcription(extra, "AAAA") is not None
    for s in [*sockets, extra]:
        await manager.disconnect(s)


async def test_hourly_limits_are_counted_in_the_database(test_engine, monkeypatch):
    """Two sessions stand in for two instances."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.core import rate_limit

    clock = [7_200_000.0]
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    sessions = async_sessionmaker(test_engine)
    key = f"k-{uuid.uuid4()}"

    async def hit():
        async with sessions() as s:
            return await rate_limit.shared_allow(s, key, 2, 3600)

    assert [await hit() for _ in range(3)] == [True, True, False]
    clock[0] += 3600
    assert await hit() is True

    async with sessions() as s:
        digest = hashlib.sha256(key.encode()).hexdigest()
        assert await s.get(RateCounter, digest) is None  # never a plain hash
        before = len((await s.scalars(select(RateCounter))).all())
        clock[0] += 3600
        await rate_limit.purge_expired_counters(s)
        assert len((await s.scalars(select(RateCounter))).all()) < before


async def test_responses_carry_browser_protections(client):
    for path in ("/health", "/vendors", "/no-such-page"):
        headers = (await client.get(path)).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "max-age" in headers["strict-transport-security"]


async def test_paid_ai_pace_holds_across_instances(client, monkeypatch):
    """Clearing the in-process counters stands in for reaching another instance."""
    from app.core import rate_limit, sarvam
    from tests.test_security_hardening import _user

    async def translate(self, **_kw):  # translate has no fixture; never call Sarvam from a test
        return SimpleNamespace(translated_text="hi", source_language_code="en-IN")

    monkeypatch.setattr(sarvam.SarvamAI, "translate", translate)
    monkeypatch.setattr(settings, "require_approved_plan", False)
    monkeypatch.setattr(settings, "rate_limit_per_minute_ai", 2)
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: 7_200_000.0, monotonic=time.monotonic))
    headers, _ = await _user(client, f"pace-{uuid.uuid4().hex[:8]}")
    other, _ = await _user(client, f"pace-{uuid.uuid4().hex[:8]}")

    async def call(who):
        rate_limit._memory._buckets.clear()
        r = await client.post("/ai/translate", json={"text": "hi", "target_language_code": "kn-IN"}, headers=who)
        return r.status_code

    assert [await call(headers) for _ in range(3)] == [200, 200, 429]
    assert await call(other) == 200
    rate_limit._memory._buckets.clear()
    assert (await client.get("/auth/me", headers=headers)).status_code == 200
