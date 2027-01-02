"""Call engine wired to the backend's agent API (docs/contracts/AGENT_API.md).

The backend is an httpx.MockTransport and Plivo is replaced by monkeypatching,
so nothing here reaches the network or Sarvam. The pipeline tests need
Pipecat and are skipped without it; the live call loop itself (run_call /
run_app_test) is replaced by fakes in the route tests.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from call_engine import backend_client, plivo, server
from call_engine.agent import TRANSFER_TOOL, AgentConfig
from call_engine.backend_client import BackendClient, BackendError, EventQueue
from call_engine.runtime import TOOL_FALLBACK_LINES, Runtime

SECRET = "test-call-engine-secret"
ADMIN = {"X-Call-Engine-Secret": SECRET}
BACKEND = "https://backend.example.in"
LINE = "918012345678"

RUNTIME: dict[str, Any] = {
    "agent_id": "agent-1", "tenant_id": "my-clinic", "version": 3,
    "direction": "outbound", "language": "hi", "locale": "hi-IN", "extra_languages": ["en"],
    "system_prompt": "You are the front desk of My Clinic.",
    "opening_line": "नमस्ते, मैं My Clinic की AI सहायक हूँ।",
    "voice": {"voice_id": "kavya_hi_conversational", "tts_model": "bulbul:v4-flash", "pace": 1.1},
    "llm": {"model": "sarvam-105b-conversations", "temperature": 0.3, "max_tokens": 300},
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "transfer_to_human", "description": "Connect a person.",
                "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": []},
            },
            "x_sangam": {"filler": "एक पल, मैं आपको जोड़ रही हूँ।", "timeout_s": 3, "kind": "builtin"},
        },
        {
            "type": "function",
            "function": {
                "name": "book_slot", "description": "Book a visit.",
                "parameters": {"type": "object", "properties": {"day": {"type": "string"}}, "required": ["day"]},
            },
            "x_sangam": {"filler": "एक पल, देखती हूँ।", "timeout_s": 4, "kind": "connector"},
        },
    ],
    "facts": [{"label": "Consultation fee", "value": "Rs 500"}],
    "handover_number": "+919812345678",
    "record_calls": True,
    "recording_notice": "यह कॉल रिकॉर्ड हो रही है।",
    "max_call_seconds": 300,
    "turn": {"max_words": 35, "max_sentences": 2},
}


def _agent(**kw) -> dict:
    base = {"business": "ML Dynamic Solutions", "language": "hi", "instructions": "Book a site visit."}
    base.update(kw)
    return base


class FakeBackend:
    """The backend's internal routes, recorded."""

    def __init__(self, *, register_status: int = 200, runtime: dict | None = None, line: dict | None = None):
        self.register_status = register_status
        self.runtime = runtime or dict(RUNTIME)
        self.line = line
        self.registered: list[dict] = []
        self.headers: list[httpx.Headers] = []
        self.events: list[dict] = []
        self.tools: list[tuple[str, dict]] = []
        self.lookups: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers)
        path = request.url.path
        if request.headers.get("x-call-engine-secret") != SECRET:
            return httpx.Response(401, json={"detail": "bad secret"})
        if path == "/internal/calls" and request.method == "POST":
            body = json.loads(request.content)
            self.registered.append(body)
            if self.register_status >= 400:
                return httpx.Response(self.register_status, json={"detail": "not allowed"})
            runtime = {**self.runtime, "direction": body.get("direction") or self.runtime["direction"]}
            return httpx.Response(200, json={"call_id": f"bc-{len(self.registered)}", "runtime": runtime})
        if path.startswith("/internal/lines/by-number/"):
            self.lookups.append(path.rsplit("/", 1)[1])
            if self.line is None:
                return httpx.Response(404, json={"detail": "unknown line"})
            return httpx.Response(200, json=self.line)
        if path.endswith("/events"):
            body = json.loads(request.content)
            self.events.extend(body["events"])
            return httpx.Response(200, json={"ok": True, "status": "saved"})
        if "/tools/" in path:
            name = path.rsplit("/", 1)[1]
            self.tools.append((name, json.loads(request.content)))
            return httpx.Response(200, json={"status": "done", "say": "Booked.", "data": {"slot": "4 pm"}, "action": None})
        return httpx.Response(404)

    def client(self) -> BackendClient:
        return BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(self.handler))

    def types(self) -> list[str]:
        return [e["type"] for e in self.events]


def _configured(**kw) -> server.Settings:
    return server.Settings(
        plivo_auth_id="MA123",
        plivo_auth_token="tok",
        plivo_from_number="918000000000",
        sarvam_api_key="sk",
        public_url="https://engine.example.in",
        secret=SECRET,
        backend_url=BACKEND,
        **kw,
    )


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _signed(path: str, form: dict[str, str]) -> dict[str, str]:
    url = "https://engine.example.in" + path
    return {
        "X-Plivo-Signature-V3-Nonce": "nonce-1",
        "X-Plivo-Signature-V3": plivo.signature_v3("tok", "POST", url, "nonce-1", form),
    }


@pytest.fixture
def dialled(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)
    seen: dict = {"calls": []}

    async def fake_start_call(**kw):
        seen["calls"].append(kw)
        return "req-77"

    monkeypatch.setattr(plivo, "start_call", fake_start_call)
    return seen


# ---- runtime model -----------------------------------------------------------------


def test_runtime_reads_the_contract_shape_and_strips_x_sangam():
    rt = Runtime.model_validate(RUNTIME)
    assert (rt.tts_model, rt.tts_voice, rt.voice.pace) == ("bulbul:v4-flash", "kavya_hi_conversational", 1.1)
    assert rt.bcp47 == "hi-IN" and rt.turn and rt.turn.max_sentences == 2
    tools = rt.llm_tools()
    assert [t["name"] for t in tools] == ["transfer_to_human", "book_slot"]
    assert all("x_sangam" not in json.dumps(t) for t in tools)
    assert tools[1]["required"] == ["day"]
    assert rt.tool_meta("book_slot")["timeout_s"] == 4
    assert rt.tool_meta("missing") == {}
    assert rt.inline is False


def test_runtime_ignores_unknown_fields_and_bad_handover_numbers():
    rt = Runtime.model_validate({**RUNTIME, "handover_number": "+14155550100", "future_field": 1, "max_call_seconds": 99999})
    assert rt.handover_number is None
    assert rt.max_call_seconds == 1800


def test_inline_agent_becomes_the_same_runtime():
    agent = AgentConfig(**_agent(handover_number="+918012345678", record_calls=True, max_call_seconds=180))
    rt = Runtime.from_agent(agent)
    assert rt.inline and rt.tools == []
    assert rt.system_prompt == agent.system_prompt()
    assert rt.opening_line == agent.opening_line()
    assert (rt.tts_model, rt.tts_voice) == (agent.tts_model, agent.tts_voice)
    assert rt.handover_line() == agent.handover_line()
    assert server.call_time_limit(rt) == server.call_time_limit(agent)


# ---- backend client ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_sends_the_secret_and_contract_body():
    fake = FakeBackend()
    out = await fake.client().register_call(
        agent_id="agent-1", tenant_id="my-clinic", direction="outbound",
        from_number="+918000000000", to_number="+919000000000", engine_call_id="e-1",
    )
    assert out["call_id"] == "bc-1" and out["runtime"]["agent_id"] == "agent-1"
    (body,) = fake.registered
    assert body["engine"] == "own" and body["channel"] == "phone" and body["engine_call_id"] == "e-1"
    assert fake.headers[0]["x-call-engine-secret"] == SECRET
    assert "authorization" not in fake.headers[0]


@pytest.mark.asyncio
async def test_register_passes_a_users_token_and_raises_on_refusal():
    fake = FakeBackend(register_status=403)
    with pytest.raises(BackendError) as err:
        await fake.client().register_call(agent_id="a", direction=None, channel="app_test", auth_token="fb-token")
    assert err.value.status == 403
    assert fake.headers[0]["authorization"] == "Bearer fb-token"
    with pytest.raises(BackendError) as err:
        await BackendClient("", SECRET).register_call(agent_id="a", direction="outbound")
    assert err.value.status == 503


@pytest.mark.asyncio
async def test_unreachable_backend_is_a_502():
    def down(request):
        raise httpx.ConnectError("down")

    client = BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(down))
    with pytest.raises(BackendError) as err:
        await client.register_call(agent_id="a", direction="outbound")
    assert err.value.status == 502


@pytest.mark.asyncio
async def test_events_are_retried_and_never_raise(monkeypatch):
    monkeypatch.setattr(backend_client, "EVENT_RETRY_DELAYS", (0, 0))
    attempts: list[int] = []

    def flaky(request):
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    client = BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(flaky))
    assert await client.post_events("c1", [{"type": "answered"}]) is True
    assert len(attempts) == 3

    def down(request):
        raise httpx.ConnectError("down")

    client = BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(down))
    assert await client.post_events("c1", [{"type": "answered"}]) is False


@pytest.mark.asyncio
async def test_event_queue_batches_in_order():
    fake = FakeBackend()
    q = EventQueue(fake.client(), "bc-1")
    for i in range(5):
        q.add({"type": "turn", "role": "caller", "text": str(i)})
    await q.drain()
    assert [e["text"] for e in fake.events] == ["0", "1", "2", "3", "4"]


@pytest.mark.asyncio
async def test_tool_runs_on_the_backend_with_a_timeout_and_falls_back():
    seen = {}

    def ok(request):
        seen["body"] = json.loads(request.content)
        seen["timeout"] = request.extensions["timeout"]
        return httpx.Response(200, json={"status": "done", "say": "Booked.", "data": {"slot": "4"}, "action": None})

    client = BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(ok))
    out = await client.run_tool("bc-1", "book_slot", {"day": "Mon"}, "tc-1", timeout_s=3)
    assert out == {"status": "done", "say": "Booked.", "data": {"slot": "4"}, "action": None}
    assert seen["body"] == {"arguments": {"day": "Mon"}, "tool_call_id": "tc-1"}
    assert seen["timeout"]["read"] == 4  # timeout_s + 1

    def slow(request):
        raise httpx.ReadTimeout("slow")

    client = BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(slow))
    hi = await client.run_tool("bc-1", "book_slot", {}, "tc-2", timeout_s=3, language="hi")
    assert hi == {"status": "failed", "say": TOOL_FALLBACK_LINES["hi"], "data": {}, "action": None}
    en = await client.run_tool("bc-1", "book_slot", {}, "tc-3", timeout_s=3, language="te")
    assert en["say"] == TOOL_FALLBACK_LINES["en"]


@pytest.mark.asyncio
async def test_line_lookup():
    fake = FakeBackend(line={"line_id": "l1", "tenant_id": "my-clinic", "agent_id": "agent-1", "enabled": True})
    assert (await fake.client().lookup_line(LINE))["agent_id"] == "agent-1"
    assert fake.lookups == [LINE]
    assert await FakeBackend().client().lookup_line(LINE) is None


# ---- outbound calls from an agent_id -----------------------------------------------------


@pytest.mark.asyncio
async def test_outbound_call_by_agent_id_registers_then_dials_and_reports(dialled):
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    async with _client(app) as c:
        r = await c.post(
            "/calls", json={"to": "+919000000000", "agent_id": "agent-1", "campaign_contact_id": "cc-9"},
            headers=ADMIN,
        )
        assert r.status_code == 202, r.text
        call_id = r.json()["call_id"]
        assert call_id == "bc-1"
        (reg,) = fake.registered
        assert reg["direction"] == "outbound" and reg["engine"] == "own" and reg["channel"] == "phone"
        assert reg["to_number"] == "+919000000000" and reg["from_number"] == "+918000000000"
        assert reg["campaign_contact_id"] == "cc-9" and reg["engine_call_id"]
        (placed,) = dialled["calls"]
        # The runtime's limit and handover number set Plivo's time limit.
        assert placed["time_limit"] == 300 + 30 + server.HANDOVER_CALL_SECONDS
        assert f"call={call_id}" in placed["answer_url"]

        token = plivo.call_token(SECRET, call_id)
        r = await c.post(f"/plivo/answer?call={call_id}&t={token}", data={"CallUUID": "cu-1"})
        assert "<Record" in r.text  # the runtime records calls

        await c.post(
            f"/plivo/recording?call={call_id}&t={token}",
            data={"RecordUrl": "https://media.plivo.com/r.mp3", "RecordingDuration": "40"},
        )
        r = await c.post(
            f"/plivo/hangup?call={call_id}&t={token}",
            data={"BillDuration": "0", "HangupCauseName": "No Answer"},
        )
        await app.state.drain_events()
        view = (await c.get(f"/calls/{call_id}", headers=ADMIN)).json()
    assert view["agent_id"] == "agent-1"
    assert fake.types() == ["answered", "recording", "ended"]
    answered, recording, ended = fake.events
    assert answered["plivo_call_uuid"] == "cu-1" and answered["plivo_request_uuid"] == "req-77"
    assert recording["url"] == "https://media.plivo.com/r.mp3" and recording["seconds"] == 40
    # Not answered, so no media stream: ended goes straight away.
    assert ended["hangup_cause"] == "No Answer" and ended["billed_phone_seconds"] == 0
    assert set(ended["usage"]) == {"stt_seconds", "tts_chars", "llm_in", "llm_out", "llm_cached"}
    assert set(ended["cost_inr"]) == {"phone", "stt", "tts", "llm", "total"}
    assert all(h["x-call-engine-secret"] == SECRET for h in fake.headers)


@pytest.mark.asyncio
async def test_refused_agent_is_not_dialled(dialled):
    fake = FakeBackend(register_status=404)
    app = server.create_app(_configured(), backend=fake.client())
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000000", "agent_id": "nope"}, headers=ADMIN)
        assert r.status_code == 404
        assert dialled["calls"] == []
        # The slot is free again.
        assert all(rec.status == "failed" for rec in app.state.calls.values())
        # Neither or both of agent / agent_id is a bad request.
        r = await c.post("/calls", json={"to": "+919000000000"}, headers=ADMIN)
        assert r.status_code == 422
        r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent(), "agent_id": "a"}, headers=ADMIN)
        assert r.status_code == 422


@pytest.mark.asyncio
async def test_failed_dial_reports_ended(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)

    async def broken(**kw):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(plivo, "start_call", broken)
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000000", "agent_id": "agent-1"}, headers=ADMIN)
        assert r.status_code == 502
        await app.state.drain_events()
    assert fake.types() == ["ended"] and fake.events[0]["hangup_cause"] == "dial_failed"


@pytest.mark.asyncio
async def test_inline_calls_send_no_events(dialled):
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent()}, headers=ADMIN)
        call_id = r.json()["call_id"]
        token = plivo.call_token(SECRET, call_id)
        await c.post(f"/plivo/answer?call={call_id}&t={token}")
        await c.post(f"/plivo/hangup?call={call_id}&t={token}", data={"BillDuration": "30"})
        await app.state.drain_events()
    assert fake.registered == [] and fake.events == []


# ---- incoming calls ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_incoming_call_to_a_backend_line_is_registered_and_streamed():
    fake = FakeBackend(line={"line_id": "l1", "tenant_id": "my-clinic", "agent_id": "agent-1", "enabled": True})
    app = server.create_app(_configured(), backend=fake.client())
    form = {"From": "919876543210", "To": LINE, "CallUUID": "in-1"}
    async with _client(app) as c:
        r = await c.post("/plivo/inbound", data=form, headers=_signed("/plivo/inbound", form))
        assert "<Stream" in r.text and "call=bc-1" in r.text
        await app.state.drain_events()
    (reg,) = fake.registered
    assert reg["agent_id"] == "agent-1" and reg["tenant_id"] == "my-clinic" and reg["direction"] == "inbound"
    assert reg["engine_call_id"] == "in-1" and reg["from_number"] == "+919876543210" and reg["to_number"] == f"+{LINE}"
    rec = app.state.calls["bc-1"]
    assert rec.runtime.inbound and rec.registered and rec.status == "answered"
    assert fake.types() == ["answered"]


@pytest.mark.asyncio
@pytest.mark.parametrize("line", [None, {"line_id": "l1", "tenant_id": "t", "agent_id": "a", "enabled": False}])
async def test_unknown_or_disabled_backend_line_is_not_answered(line):
    fake = FakeBackend(line=line)
    app = server.create_app(_configured(), backend=fake.client())
    form = {"From": "919876543210", "To": LINE, "CallUUID": "in-1"}
    async with _client(app) as c:
        r = await c.post("/plivo/inbound", data=form, headers=_signed("/plivo/inbound", form))
    assert '<Hangup reason="rejected"/>' in r.text
    assert fake.registered == [] and len(app.state.calls) == 0


@pytest.mark.asyncio
async def test_backend_refusing_an_incoming_call_hangs_up_unanswered():
    fake = FakeBackend(register_status=403, line={"line_id": "l1", "tenant_id": "t", "agent_id": "a", "enabled": True})
    app = server.create_app(_configured(), backend=fake.client())
    form = {"From": "919876543210", "To": LINE, "CallUUID": "in-1"}
    async with _client(app) as c:
        r = await c.post("/plivo/inbound", data=form, headers=_signed("/plivo/inbound", form))
    assert '<Hangup reason="rejected"/>' in r.text


@pytest.mark.asyncio
async def test_env_lines_win_over_the_backend():
    fake = FakeBackend(line={"line_id": "l1", "tenant_id": "t", "agent_id": "a", "enabled": True})
    app = server.create_app(_configured(lines=server.parse_lines(json.dumps({LINE: _agent()}))), backend=fake.client())
    form = {"From": "919876543210", "To": LINE, "CallUUID": "in-1"}
    async with _client(app) as c:
        r = await c.post("/plivo/inbound", data=form, headers=_signed("/plivo/inbound", form))
    assert "<Stream" in r.text
    assert fake.lookups == [] and fake.registered == []


@pytest.mark.asyncio
async def test_full_engine_does_not_answer_backend_lines():
    fake = FakeBackend(line={"line_id": "l1", "tenant_id": "t", "agent_id": "a", "enabled": True})
    app = server.create_app(_configured(max_active_calls=1), backend=fake.client())
    async with _client(app) as c:
        first = {"From": "919876543210", "To": LINE, "CallUUID": "in-1"}
        await c.post("/plivo/inbound", data=first, headers=_signed("/plivo/inbound", first))
        second = {"From": "919811111111", "To": LINE, "CallUUID": "in-2"}
        r = await c.post("/plivo/inbound", data=second, headers=_signed("/plivo/inbound", second))
    assert '<Hangup reason="busy"/>' in r.text
    assert len(fake.registered) == 1


# ---- the media stream and the `ended` event ------------------------------------------------


def _fake_stream(monkeypatch, said: list[tuple[str, str]] | None = None) -> dict:
    """Replace Pipecat's stream parsing and the live call with fakes."""
    import pipecat.runner.utils as runner_utils

    from call_engine import bot

    seen: dict = {}

    async def parse(ws):
        await ws.receive_text()
        return "plivo", {"stream_id": "s1", "call_id": "cu-1"}

    async def fake_run_call(websocket, **kw):
        seen.update(kw)
        kw["usage"].call_seconds = 42
        kw["usage"].tts_chars = 120
        for role, text in said or []:
            await kw["on_turn"](role, text)

    monkeypatch.setattr(runner_utils, "parse_telephony_websocket", parse)
    monkeypatch.setattr(bot, "run_call", fake_run_call)
    return seen


def _wait_for(pred, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


def _answered(tc: TestClient) -> tuple[str, str]:
    r = tc.post("/calls", json={"to": "+919000000000", "agent_id": "agent-1"}, headers=ADMIN)
    assert r.status_code == 202, r.text
    call_id = r.json()["call_id"]
    token = plivo.call_token(SECRET, call_id)
    tc.post(f"/plivo/answer?call={call_id}&t={token}", data={"CallUUID": "cu-1"})
    return call_id, token


@pytest.mark.parametrize("hangup_first", [False, True])
def test_ended_waits_for_both_the_stream_and_plivos_hangup(dialled, monkeypatch, hangup_first):
    pytest.importorskip("pipecat")
    seen = _fake_stream(monkeypatch, said=[("caller", "Kal aa sakta hoon?"), ("agent", "Ji, kal 4 baje.")])
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    with TestClient(app) as tc:
        call_id, token = _answered(tc)
        rec = app.state.calls[call_id]
        if hangup_first:
            rec.stream_started = True  # the stream opened before Plivo's hangup arrived
            tc.post(f"/plivo/hangup?call={call_id}&t={token}", data={"BillDuration": "60", "HangupCause": "NORMAL_CLEARING"})
            time.sleep(0.1)
            assert "ended" not in fake.types()
        with tc.websocket_connect(f"/plivo/ws?call={call_id}&t={token}") as ws:
            ws.send_text(json.dumps({"event": "start"}))
        _wait_for(lambda: rec.stream_done)
        if not hangup_first:
            time.sleep(0.1)
            assert "ended" not in fake.types()  # waits for Plivo's bill
            tc.post(f"/plivo/hangup?call={call_id}&t={token}", data={"BillDuration": "60", "HangupCause": "NORMAL_CLEARING"})
        _wait_for(lambda: "ended" in fake.types())
        time.sleep(0.05)
    assert fake.types() == ["answered", "turn", "turn", "ended"]
    caller, agent = fake.events[1], fake.events[2]
    assert (caller["role"], caller["text"]) == ("caller", "Kal aa sakta hoon?")
    assert (agent["role"], agent["text"]) == ("agent", "Ji, kal 4 baje.")
    ended = fake.events[-1]
    assert ended["billed_phone_seconds"] == 60 and ended["hangup_cause"] == "NORMAL_CLEARING"
    assert ended["usage"]["tts_chars"] == 120 and ended["cost_inr"]["phone"] == pytest.approx(0.38)
    # The pipeline ran from the backend's runtime, with backend tools.
    assert isinstance(seen["agent"], Runtime) and seen["agent"].agent_id == "agent-1"
    assert seen["run_tool"] is not None


def test_ended_goes_anyway_when_plivos_hangup_never_comes(dialled, monkeypatch):
    pytest.importorskip("pipecat")
    _fake_stream(monkeypatch)
    monkeypatch.setattr(server, "ENDED_WAIT_SECONDS", 0.05)
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    with TestClient(app) as tc:
        call_id, token = _answered(tc)
        with tc.websocket_connect(f"/plivo/ws?call={call_id}&t={token}") as ws:
            ws.send_text(json.dumps({"event": "start"}))
        _wait_for(lambda: "ended" in fake.types())
        # A late hangup does not send it twice.
        tc.post(f"/plivo/hangup?call={call_id}&t={token}", data={"BillDuration": "30"})
        time.sleep(0.1)
    assert fake.types().count("ended") == 1


@pytest.mark.asyncio
async def test_transfer_outcome_is_reported(dialled, monkeypatch):
    async def fake_transfer(**kw):
        return None

    monkeypatch.setattr(plivo, "transfer_call", fake_transfer)
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000000", "agent_id": "agent-1"}, headers=ADMIN)
        call_id = r.json()["call_id"]
        token = plivo.call_token(SECRET, call_id)
        await c.post(f"/plivo/answer?call={call_id}&t={token}", data={"CallUUID": "cu-1"})
        # The runtime's handover number is used when the app names none.
        assert (await c.post(f"/calls/{call_id}/transfer", headers=ADMIN)).status_code == 202
        await c.post(f"/plivo/transfer?call={call_id}&t={token}")
        await c.post(f"/plivo/transfer/done?call={call_id}&t={token}", data={"DialStatus": "no-answer"})
        await app.state.drain_events()
    transfer = [e for e in fake.events if e["type"] == "transfer"]
    assert transfer == [{**transfer[0], "to": "+919812345678", "result": "no_answer"}]


# ---- the app's voice test ------------------------------------------------------------


def _fake_app_test(monkeypatch) -> dict:
    from call_engine import bot

    seen: dict = {}

    async def fake_run_app_test(websocket, **kw):
        seen.update(kw)
        kw["usage"].call_seconds = 20
        await kw["on_turn"]("agent", "नमस्ते, मैं AI सहायक हूँ।")
        await kw["on_turn"]("caller", "Fees kitni hai?")

    monkeypatch.setattr(bot, "run_app_test", fake_run_app_test)
    return seen


def test_app_test_registers_with_the_users_token_and_streams_the_transcript(monkeypatch):
    pytest.importorskip("pipecat")
    seen = _fake_app_test(monkeypatch)
    fake = FakeBackend()
    app = server.create_app(_configured(), backend=fake.client())
    with TestClient(app) as tc:
        with tc.websocket_connect("/agents/agent-1/test?token=fb-id-token") as ws:
            first = json.loads(ws.receive_text())
            second = json.loads(ws.receive_text())
            last = json.loads(ws.receive_text())
        _wait_for(lambda: "ended" in fake.types())
    assert first == {"type": "transcript", "role": "agent", "text": "नमस्ते, मैं AI सहायक हूँ।"}
    assert second == {"type": "transcript", "role": "user", "text": "Fees kitni hai?"}
    assert last == {"type": "end"}
    (reg,) = fake.registered
    assert reg["channel"] == "app_test" and reg["agent_id"] == "agent-1" and reg["engine"] == "own"
    assert fake.headers[0]["authorization"] == "Bearer fb-id-token"
    assert fake.headers[0]["x-call-engine-secret"] == SECRET
    assert fake.types() == ["answered", "turn", "turn", "ended"]
    ended = fake.events[-1]
    assert ended["billed_phone_seconds"] == 0 and ended["cost_inr"]["phone"] == 0
    assert isinstance(seen["runtime"], Runtime) and seen["run_tool"] is not None


def test_app_test_refusals(monkeypatch):
    pytest.importorskip("pipecat")
    _fake_app_test(monkeypatch)
    refusing = FakeBackend(register_status=403)
    app = server.create_app(_configured(), backend=refusing.client())
    with TestClient(app) as tc:
        with pytest.raises(WebSocketDisconnect) as err, tc.websocket_connect("/agents/agent-1/test?token=bad") as ws:
            ws.receive_text()
        assert err.value.code == 1008
        # No token: refused before the backend is asked.
        with pytest.raises(WebSocketDisconnect), tc.websocket_connect("/agents/agent-1/test") as ws:
            ws.receive_text()
    assert len(refusing.registered) == 1

    # The test takes a call slot like a phone call.
    full = server.create_app(_configured(max_active_calls=0), backend=FakeBackend().client())
    with TestClient(full) as tc:
        with pytest.raises(WebSocketDisconnect) as err, tc.websocket_connect("/agents/agent-1/test?token=t") as ws:
            ws.receive_text()
        assert err.value.code == 1013


# ---- pipeline pieces (need Pipecat) ------------------------------------------------------


def _transport():
    from unittest.mock import MagicMock

    from pipecat.serializers.plivo import PlivoFrameSerializer
    from pipecat.transports.websocket.fastapi import (
        FastAPIWebsocketParams,
        FastAPIWebsocketTransport,
    )

    return FastAPIWebsocketTransport(
        websocket=MagicMock(),
        params=FastAPIWebsocketParams(
            audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False,
            serializer=PlivoFrameSerializer(stream_id="s", call_id="c", auth_id="a", auth_token="t"),
        ),
    )


def _processors(node):
    for p in getattr(node, "processors", []):
        yield p
        yield from _processors(p)


def test_runtime_pipeline_registers_backend_tools_not_the_local_one():
    pytest.importorskip("pipecat")
    from pipecat.services.sarvam.llm import SarvamLLMService

    from call_engine.bot import (
        CallState,
        Handover,
        ReplyGuard,
        SpeechWatch,
        ToolBridge,
        build_worker,
    )
    from call_engine.costs import CallUsage

    rt = Runtime.model_validate({**RUNTIME, "tools": [RUNTIME["tools"][1]]})  # no transfer tool defined
    speech = SpeechWatch()

    async def noop(*_a, **_k):
        return True

    h = Handover(agent=rt, speak=noop, speech=speech, transfer=noop)
    bridge = ToolBridge(
        runtime=rt, run_tool=noop, speech=speech, state=CallState(), speak=noop, end_call=noop, handover=h,
    )
    worker = build_worker(_transport(), agent=rt, usage=CallUsage(), sarvam_api_key="sk", speech=speech,
                          handover=h, tools=bridge)
    procs = list(_processors(worker.pipeline))
    (llm,) = [p for p in procs if isinstance(p, SarvamLLMService)]
    assert llm.has_function("book_slot")
    assert not llm.has_function(TRANSFER_TOOL)
    assert any(isinstance(p, ReplyGuard) for p in procs)
    assert llm._settings.temperature == 0.3 and llm._settings.max_tokens == 300


def _params(name: str, arguments: dict, pushed: list, results: list):
    async def push_frame(frame, *a, **k):
        pushed.append(("pushed", frame))

    async def result_callback(result, *, properties=None):
        results.append((result, properties))

    return SimpleNamespace(
        function_name=name, arguments=arguments, tool_call_id="tc-1",
        llm=SimpleNamespace(push_frame=push_frame), result_callback=result_callback,
    )


@pytest.mark.asyncio
async def test_tool_filler_is_spoken_before_the_backend_answers():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import TTSSpeakFrame

    from call_engine.bot import CallState, SpeechWatch, ToolBridge

    rt = Runtime.model_validate(RUNTIME)
    order: list = []
    results: list = []

    async def run_tool(name, arguments, tool_call_id, timeout_s):
        order.append(("backend", name, arguments, tool_call_id, timeout_s))
        return {"status": "done", "say": "Booked for 4 pm.", "data": {"slot": "4 pm"}, "action": None}

    async def nothing(*_a):
        return None

    state = CallState()
    bridge = ToolBridge(runtime=rt, run_tool=run_tool, speech=SpeechWatch(), state=state, speak=nothing, end_call=nothing)
    await bridge.handle(_params("book_slot", {"day": "Mon"}, order, results))
    assert order[0][0] == "pushed" and isinstance(order[0][1], TTSSpeakFrame)
    assert order[0][1].text == "एक पल, देखती हूँ।"
    assert order[1] == ("backend", "book_slot", {"day": "Mon"}, "tc-1", 4.0)
    ((result, props),) = results
    assert result == {"status": "done", "say": "Booked for 4 pm.", "data": {"slot": "4 pm"}}
    assert props is None  # the LLM answers with the result
    assert state.tool_results[-1]["say"] == "Booked for 4 pm."


@pytest.mark.asyncio
async def test_transfer_action_uses_the_handover_without_a_second_line():
    pytest.importorskip("pipecat")
    from call_engine.bot import CallState, SpeechWatch, ToolBridge

    rt = Runtime.model_validate(RUNTIME)
    started: list = []
    results: list = []
    handover = SimpleNamespace(started=False, start=lambda by, reason, **kw: started.append((by, reason, kw)))

    async def run_tool(*_a):
        return {"status": "done", "say": "", "data": {"number": "+918012345678"}, "action": "transfer"}

    async def nothing(*_a):
        return None

    bridge = ToolBridge(runtime=rt, run_tool=run_tool, speech=SpeechWatch(), state=CallState(),
                        speak=nothing, end_call=nothing, handover=handover)  # type: ignore[arg-type]
    await bridge.handle(_params("transfer_to_human", {"reason": "wants a person"}, [], results))
    ((by, reason, kw),) = started
    assert (by, reason) == ("agent", "wants a person")
    assert kw["number"] == "+918012345678" and kw["announce"] is False  # the filler said it
    assert results[0][1].run_llm is False


@pytest.mark.asyncio
async def test_end_action_lets_the_words_finish_then_ends():
    pytest.importorskip("pipecat")
    from call_engine.bot import CallState, SpeechWatch, ToolBridge

    rt = Runtime.model_validate({**RUNTIME, "tools": [{"type": "function", "function": {"name": "end_call"}}]})
    ended: list = []
    results: list = []

    async def run_tool(*_a):
        return {"status": "done", "say": "", "data": {}, "action": "end"}

    async def end_call(after):
        ended.append(after)

    async def nothing(*_a):
        return None

    bridge = ToolBridge(runtime=rt, run_tool=run_tool, speech=SpeechWatch(), state=CallState(),
                        speak=nothing, end_call=end_call)
    await bridge.handle(_params("end_call", {"reason": "done"}, [], results))
    await asyncio.gather(*bridge._tasks)
    assert ended == [None] and results[0][1].run_llm is False


@pytest.mark.asyncio
async def test_handover_from_a_tool_dials_the_backends_number(monkeypatch):
    pytest.importorskip("pipecat")
    from call_engine import bot
    from call_engine.bot import Handover, SpeechWatch

    monkeypatch.setattr(bot, "HANDOVER_GRACE", 0)
    rt = Runtime.model_validate(RUNTIME)
    spoken: list = []
    asked: list = []
    speech = SpeechWatch()

    async def speak(text):
        spoken.append(text)

    async def transfer(by, reason, number=None):
        asked.append((by, reason, number))
        return True

    h = Handover(agent=rt, speak=speak, speech=speech, transfer=transfer)
    speech.started()
    asyncio.get_running_loop().call_later(0.01, speech.stopped)  # the filler finishes
    assert await h.run("agent", "upset", number="+918012345678", announce=False, after=speech.stops) is True
    assert spoken == [] and asked == [("agent", "upset", "+918012345678")]


def _chunks(text: str, size: int = 7) -> list[str]:
    """An LLM reply as it streams: a few characters at a time."""
    return [text[i: i + size] for i in range(0, len(text), size)]


async def _guarded(proc, text: str, *extra) -> str:
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.tests.utils import run_test

    frames = [LLMFullResponseStartFrame(), *extra, *[LLMTextFrame(c) for c in _chunks(text)], LLMFullResponseEndFrame()]
    down, _ = await run_test(proc, frames_to_send=frames)
    return "".join(f.text for f in down if isinstance(f, LLMTextFrame))


@pytest.mark.asyncio
async def test_reply_guard_checks_each_sentence_and_keeps_turns_short():
    pytest.importorskip("pipecat")
    from agent_brain import languages as L
    from agent_brain.guard import guard_reply
    from call_engine.bot import CallState, ReplyGuard, load_guard
    from call_engine.runtime import TurnLimits

    state = CallState(facts=[{"label": "Fee", "value": "Rs 500"}], caller_lines=["fees?"])
    proc = ReplyGuard(state, load_guard(), TurnLimits(max_sentences=2))
    reply = "Fee is Rs 500. Parking costs Rs 999. A third sentence is dropped."
    out = await _guarded(proc, reply)
    # 999 is in no fact or caller turn: that sentence goes, the confirm line
    # comes last and keeps a slot, so the third sentence is dropped too.
    assert out == f"Fee is Rs 500. {L.line(L.CONFIRM_LATER, 'hi')} "
    assert out.strip() == guard_reply(reply, state.facts, state.guard_context(), "hi", 2, 10_000).text
    assert state.spoke_this_turn is True


@pytest.mark.asyncio
async def test_reply_guard_without_agent_brain_passes_text_through():
    pytest.importorskip("pipecat")
    from call_engine.bot import CallState, ReplyGuard

    proc = ReplyGuard(CallState(), None, None)
    assert (await _guarded(proc, "Rs 2.5 lakh. Haan")).strip() == "Rs 2.5 lakh. Haan"


def test_guard_is_loaded_from_agent_brain_when_installed(monkeypatch):
    pytest.importorskip("pipecat")
    import agent_brain.guard
    from call_engine import bot

    assert bot.load_guard() is agent_brain.guard.guard_reply
    monkeypatch.setattr(bot, "brain_guard", None)  # agent_brain not importable
    assert bot.load_guard() is None


# A sentence-by-sentence guard must say what guard_reply says of the whole reply.
EQUIVALENT_REPLIES = [
    # A tiny "Sure!" joins the next sentence; the closing question is kept past the limit.
    ("Sure! The fee is Rs 500. We open at 9 am. Anything else?", 2, 35),
    # Past the word budget: whole sentences only, the first one always.
    (("The consultation fee is Rs 500 and it covers one visit with the doctor and a follow up "
      "within seven days. Parking is free for patients. You can also pay online."), 2, 35),
    # An invented price is dropped and the confirm line said instead.
    ("Cleaning costs Rs 1,500. We are open on Sunday.", 2, 35),
    # Markdown and emojis are not spoken.
    ("**Fee** is ₹500 😊. Want me to book?", 2, 35),
    # Hindi with the danda; a price the caller said is fine.
    ("जी हाँ। आपने ₹700 कहा, वह सही है। क्या मैं बुक कर दूँ?", 2, 35),
    ("Yes. It is Rs 500. Thank you.", 3, 35),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "max_sentences", "max_words"), EQUIVALENT_REPLIES)
async def test_reply_guard_streaming_matches_guard_reply_on_the_whole_turn(reply, max_sentences, max_words):
    pytest.importorskip("pipecat")
    from agent_brain.guard import guard_reply
    from call_engine.bot import CallState, ReplyGuard, load_guard
    from call_engine.runtime import TurnLimits

    state = CallState(facts=[{"label": "Consultation fee", "value": "Rs 500"}], language="en",
                      opening_line="Hello, I am the AI assistant.", caller_lines=["is ₹700 right?"])
    limits = TurnLimits(max_sentences=max_sentences, max_words=max_words)
    out = await _guarded(ReplyGuard(state, load_guard(), limits), reply)
    whole = guard_reply(reply, state.facts, state.guard_context(), language="en",
                        max_sentences=max_sentences, max_words=max_words)
    assert out.strip() == whole.text


@pytest.mark.asyncio
async def test_reply_guard_allows_numbers_from_tool_results_and_knowledge():
    pytest.importorskip("pipecat")
    from agent_brain import languages as L
    from call_engine.bot import CallState, ReplyGuard, load_guard
    from call_engine.runtime import TurnLimits

    state = CallState(language="en", opening_line="Hello from My Clinic.")
    state.tool_results.append({"name": "search_knowledge", "status": "done", "say": "",
                               "data": {"passages": ["Teeth cleaning: Rs 1200, takes 40 minutes."]}})
    state.tool_results.append({"name": "book_slot", "status": "done", "say": "Booked at 16:30.", "data": {}})
    limits = TurnLimits(max_sentences=3, max_words=60)
    out = await _guarded(ReplyGuard(state, load_guard(), limits), "Cleaning is Rs 1200. You are booked at 16:30.")
    assert out == "Cleaning is Rs 1200. You are booked at 16:30. "
    out = await _guarded(ReplyGuard(state, load_guard(), limits), "Whitening is Rs 4500.")
    assert out == L.line(L.CONFIRM_LATER, "en") + " "


@pytest.mark.asyncio
async def test_reply_guard_records_the_tools_called_and_runs_the_net_once_per_turn():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import FunctionCallFromLLM, FunctionCallsStartedFrame

    from call_engine.bot import CallState, ReplyGuard, SafetyNet, load_guard

    state = CallState(language="en")
    state.start_turn("Can I talk to a person please")
    ran: list = []

    async def after():
        ran.append(list(state.tools_this_turn))

    proc = ReplyGuard(state, load_guard(), None, on_response_end=after)
    started = FunctionCallsStartedFrame(function_calls=[FunctionCallFromLLM(
        function_name="transfer_to_human", tool_call_id="t1", arguments={}, context=None)])
    await _guarded(proc, "", started)
    await asyncio.gather(*proc._tasks)
    assert ran == [["transfer_to_human"]]
    # The model called it, so the net has nothing to add.
    assert SafetyNet(runtime=Runtime.model_validate(RUNTIME), state=state).calls() == []
    # The tool's follow-up response is the same turn: the net does not run again.
    await _guarded(proc, "Connecting you.")
    assert len(ran) == 1


def test_call_state_carries_the_runtimes_languages_and_opening_line():
    from call_engine.bot import CallState

    state = CallState.for_runtime(Runtime.model_validate(RUNTIME))
    assert state.languages == ["hi", "en"]
    assert state.opening_line == RUNTIME["opening_line"] and state.facts == RUNTIME["facts"]
    assert state.opening_line in state.guard_context()


@pytest.mark.asyncio
async def test_turn_start_puts_the_language_hint_before_the_callers_turn():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    from call_engine.bot import CallState, TurnStart

    state = CallState(language="hi", extra_languages=["en", "te"])
    proc = TurnStart(state)
    ctx = LLMContext([{"role": "system", "content": "prompt"}, {"role": "assistant", "content": "नमस्ते"}])
    ctx.add_message({"role": "user", "content": "నాకు అపాయింట్‌మెంట్ కావాలి"})
    await run_test(proc, frames_to_send=[LLMContextFrame(context=ctx)])
    roles = [(m["role"], m["content"]) for m in ctx.get_messages()]  # type: ignore[index]
    assert roles[-2] == ("system", "The caller spoke Telugu. Reply in Telugu.")
    assert roles[-1][0] == "user"
    assert state.turn_caller_text == "నాకు అపాయింట్‌మెంట్ కావాలి" and state.net_pending

    ctx.add_message({"role": "assistant", "content": "సరే"})
    ctx.add_message({"role": "user", "content": "fees kitni hai"})
    await run_test(proc, frames_to_send=[LLMContextFrame(context=ctx)])
    hints = [m["content"] for m in ctx.get_messages() if m["role"] == "system"][1:]  # type: ignore[index]
    # Only this turn's hint stays in the context, right before the caller's words.
    assert hints == ["The caller spoke Hindi mixed with English. Reply the same way."]
    assert ctx.get_messages()[-2]["role"] == "system"  # type: ignore[index]
    assert state.turn_caller_text == "fees kitni hai"


def _bridge(rt: Runtime, *, results: dict[str, dict], spoke: bool = False, handover=None):
    from call_engine.bot import CallState, SpeechWatch, ToolBridge

    calls: list = []
    spoken: list = []
    ended: list = []

    async def run_tool(name, arguments, tool_call_id, timeout_s):
        calls.append((name, arguments))
        return results[name]

    async def speak(text):
        spoken.append(text)

    async def end_call(after):
        ended.append(after)

    state = CallState.for_runtime(rt)
    state.spoke_this_turn = spoke
    bridge = ToolBridge(runtime=rt, run_tool=run_tool, speech=SpeechWatch(), state=state,
                        speak=speak, end_call=end_call, handover=handover)
    return bridge, state, calls, spoken, ended


WITH_BUILTINS = {**RUNTIME, "tools": [
    *RUNTIME["tools"],
    {"type": "function", "function": {"name": "end_call", "parameters": {"type": "object", "properties": {}}},
     "x_sangam": {"filler": "", "timeout_s": 2}},
    {"type": "function", "function": {"name": "record_outcome", "parameters": {"type": "object", "properties": {}}},
     "x_sangam": {"filler": "", "timeout_s": 2}},
]}


@pytest.mark.asyncio
async def test_safety_net_hands_over_through_the_backend_when_the_model_did_not():
    pytest.importorskip("pipecat")
    from call_engine.bot import SafetyNet

    rt = Runtime.model_validate(WITH_BUILTINS)
    started: list = []
    handover = SimpleNamespace(started=False, start=lambda by, reason, **kw: started.append((by, reason, kw)))
    bridge, state, calls, spoken, _ = _bridge(rt, spoke=True, handover=handover, results={
        "transfer_to_human": {"status": "done", "say": "x", "data": {"number": "+918012345678"}, "action": "transfer"},
    })
    state.start_turn("mujhe manager se baat karni hai")
    state.spoke_this_turn = True  # the model answered instead
    await SafetyNet(runtime=rt, state=state, tools=bridge, handover=handover).after_response()  # type: ignore[arg-type]
    assert calls == [("transfer_to_human", {"reason": "Caller asked for a person."})]
    assert spoken == ["एक पल, मैं आपको जोड़ रही हूँ।"]  # the tool's filler, then the handover
    ((by, _reason, kw),) = started
    assert by == "agent" and kw["number"] == "+918012345678" and kw["announce"] is False
    assert "transfer_to_human" in state.tools_this_turn


@pytest.mark.asyncio
async def test_safety_net_records_an_opt_out_and_confirms_it():
    pytest.importorskip("pipecat")
    from agent_brain import languages as L
    from call_engine.bot import SafetyNet

    rt = Runtime.model_validate(WITH_BUILTINS)
    bridge, state, calls, spoken, ended = _bridge(rt, results={
        "record_outcome": {"status": "done", "say": "", "data": {"saved": True}},
    })
    state.start_turn("please don't call me again")
    state.spoke_this_turn = True
    await SafetyNet(runtime=rt, state=state, tools=bridge).after_response()
    assert calls[0][0] == "record_outcome" and calls[0][1]["opt_out"] is True
    assert spoken == [L.line(L.OPT_OUT_LINES, "hi")] and ended == []


@pytest.mark.asyncio
async def test_safety_net_skips_tools_the_agent_does_not_have_and_does_nothing_when_the_model_acted():
    pytest.importorskip("pipecat")
    from call_engine.bot import SafetyNet

    rt = Runtime.model_validate(RUNTIME)  # no record_outcome tool
    bridge, state, calls, spoken, _ = _bridge(rt, results={})
    state.start_turn("stop calling me")
    await SafetyNet(runtime=rt, state=state, tools=bridge).after_response()
    assert calls == [] and spoken == []

    state.start_turn("talk to a person")
    state.tools_this_turn.append("transfer_to_human")
    assert SafetyNet(runtime=rt, state=state, tools=bridge).calls() == []


@pytest.mark.asyncio
async def test_safety_net_on_an_inline_agent_only_hands_over_locally():
    pytest.importorskip("pipecat")
    from call_engine.bot import CallState, SafetyNet

    rt = Runtime.from_agent(AgentConfig(**_agent(handover_number="+918012345678")))
    started: list = []
    handover = SimpleNamespace(started=False, start=lambda by, reason, **kw: started.append((by, reason)))
    state = CallState.for_runtime(rt)
    net = SafetyNet(runtime=rt, state=state, handover=handover)  # type: ignore[arg-type]
    state.start_turn("I want to speak to someone")
    await net.after_response()
    assert started == [("agent", "Caller asked for a person.")]
    state.start_turn("don't call me again")
    await net.after_response()  # record_outcome has no local path: skipped, nothing raised
    assert len(started) == 1


@pytest.mark.asyncio
async def test_end_action_speaks_the_goodbye_when_the_model_said_nothing():
    pytest.importorskip("pipecat")
    rt = Runtime.model_validate(WITH_BUILTINS)
    goodbye = {"end_call": {"status": "done", "say": "Thank you, goodbye.", "data": {}, "action": "end"}}
    bridge, _state, _calls, spoken, ended = _bridge(rt, results=goodbye)
    results: list = []
    await bridge.handle(_params("end_call", {"reason": "done"}, [], results))
    await asyncio.gather(*bridge._tasks)
    assert spoken == ["Thank you, goodbye."] and ended == [0]  # waits for the goodbye to play
    assert results[0][1].run_llm is False

    bridge, _state, _calls, spoken, ended = _bridge(rt, results=goodbye, spoke=True)
    await bridge.handle(_params("end_call", {"reason": "done"}, [], []))
    await asyncio.gather(*bridge._tasks)
    assert spoken == [] and ended == [None]  # the model already said goodbye


@pytest.mark.asyncio
async def test_transfer_without_a_filler_speaks_the_results_line_when_the_model_was_silent():
    pytest.importorskip("pipecat")
    tools = [{**RUNTIME["tools"][0], "x_sangam": {"filler": "", "timeout_s": 3}}]
    rt = Runtime.model_validate({**RUNTIME, "tools": tools})
    started: list = []
    handover = SimpleNamespace(started=False, start=lambda by, reason, **kw: started.append(kw))
    bridge, *_rest = _bridge(rt, handover=handover, results={"transfer_to_human": {
        "status": "done", "say": "Connecting you now.", "data": {"number": "+918012345678"}, "action": "transfer"}})
    spoken = _rest[2]
    await bridge.handle(_params("transfer_to_human", {"reason": "asked"}, [], []))
    assert spoken == ["Connecting you now."]
    assert started[0]["announce"] is False and started[0]["after"] == 0


@pytest.mark.asyncio
async def test_app_test_serializer_is_raw_pcm16_and_json():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import (
        InputAudioRawFrame,
        OutputAudioRawFrame,
        OutputTransportMessageUrgentFrame,
    )

    from call_engine.bot import RawPCMSerializer

    ser = RawPCMSerializer()
    await ser.setup(SimpleNamespace(audio_in_sample_rate=16000))
    pcm = b"\x01\x00" * 320
    (frame,) = await ser.deserialize(pcm)
    assert isinstance(frame, InputAudioRawFrame) and frame.sample_rate == 16000 and frame.audio == pcm
    assert await ser.deserialize('{"type": "end"}') == []
    (out,) = await ser.serialize(OutputAudioRawFrame(audio=pcm, sample_rate=16000, num_channels=1))
    assert out == pcm
    (msg,) = await ser.serialize(OutputTransportMessageUrgentFrame(message={"type": "end"}))
    assert json.loads(msg) == {"type": "end"}


@pytest.mark.asyncio
async def test_phone_turn_reads_reviewed_answer_without_sending_context_to_llm():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    from call_engine.bot import CallState, TurnStart

    events = []
    state = CallState(language="en", approved_answers_only=True,
                      facts=[{"label": "Consultation fee", "value": "₹500"}])
    for question, expected in (
        ("What is your consultation fee?", "₹500"),
        ("Is a home visit free?", "I don’t have a confirmed answer to that yet."),
    ):
        proc = TurnStart(state, on_event=lambda kind, **data: events.append((kind, data)))
        ctx = LLMContext([{"role": "user", "content": question}])
        frames, _ = await run_test(proc, frames_to_send=[LLMContextFrame(context=ctx)])
        assert not any(isinstance(f, LLMContextFrame) for f in frames)
        assert [f.text for f in frames if isinstance(f, TTSSpeakFrame)] == [expected]
    assert events == [("needs_answer", {"question": "Is a home visit free?"})]
