"""Our own call engine: cost meter, Plivo glue and the service's HTTP routes.

No test here reaches Plivo or Sarvam. The live pipeline needs Pipecat, which
the backend image does not install, so its one test is skipped without it.
"""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from call_engine import plivo, server
from call_engine.agent import AgentConfig
from call_engine.costs import CallUsage, Rates, phone_billed_seconds, price

SECRET = "test-call-engine-secret"


def _agent(**kw) -> dict:
    base = {"business": "ML Dynamic Solutions", "language": "hi", "instructions": "Book a site visit."}
    base.update(kw)
    return base


# ---- cost meter -------------------------------------------------------------


def test_phone_rounds_up_to_30_second_pulses():
    assert phone_billed_seconds(0, 30) == 0
    assert phone_billed_seconds(1, 30) == 30
    assert phone_billed_seconds(30, 30) == 30
    assert phone_billed_seconds(61, 30) == 90


def test_two_minute_call_costs_about_what_the_plan_says():
    # Agent speaks about half the time: ~400 letters a minute.
    usage = CallUsage(
        call_seconds=120,
        stt_seconds=120,
        tts_chars=800,
        tts_model="bulbul:v4-flash",
        llm_prompt_tokens=24_000,
        llm_cached_tokens=16_800,
        llm_completion_tokens=480,
    )
    cost = price(usage, Rates())
    assert cost.phone == pytest.approx(0.76)
    assert cost.stt == pytest.approx(0.98)
    assert cost.tts == pytest.approx(1.60)
    assert 1.5 <= cost.per_minute <= 2.0  # plan: Rs 1.60 to 2.00 a minute


def test_plivo_billed_seconds_override_the_measured_length():
    usage = CallUsage(call_seconds=40, billed_phone_seconds=60)
    assert price(usage).phone == pytest.approx(0.38)


def test_cached_tokens_never_exceed_prompt_tokens():
    usage = CallUsage(call_seconds=60, llm_prompt_tokens=100, llm_cached_tokens=500)
    assert price(usage).llm == pytest.approx(100 * 0.25 / 1_000_000, abs=1e-4)


def test_rates_follow_the_environment(monkeypatch):
    monkeypatch.setenv("CALL_RATE_LLM_OUTPUT_PER_M", "100")
    monkeypatch.setenv("CALL_RATE_PHONE_PER_MIN", "0.30")
    rates = Rates.from_env()
    assert rates.llm_output_per_m == 100
    assert rates.phone_per_minute == 0.30


def test_no_talk_time_has_no_per_minute_price():
    assert price(CallUsage()).per_minute is None


# ---- agent ------------------------------------------------------------------


def test_agent_rejects_unknown_language():
    with pytest.raises(ValueError):
        AgentConfig(**_agent(language="xx"))


def test_default_opening_line_discloses_ai():
    for lang in ("hi", "en", "te"):
        line = AgentConfig(**_agent(language=lang)).opening_line()
        assert "AI" in line and "ML Dynamic Solutions" in line


def test_voice_picks_the_cheaper_model():
    assert AgentConfig(**_agent()).tts_model == "bulbul:v3"
    agent = AgentConfig(**_agent(language="te", voice="kavitha_te_conversation"))
    assert agent.tts_model == "bulbul:v4-flash"
    assert agent.tts_voice == "kavitha_te_conversation"


def test_system_prompt_keeps_turns_short_and_honest():
    prompt = AgentConfig(**_agent()).system_prompt()
    assert "two short sentences" in prompt
    assert "never claim to be human" in prompt
    assert "Book a site visit." in prompt


# ---- plivo ------------------------------------------------------------------


def test_call_token_is_bound_to_the_call():
    t = plivo.call_token(SECRET, "abc")
    assert plivo.token_ok(SECRET, "abc", t)
    assert not plivo.token_ok(SECRET, "other", t)
    assert not plivo.token_ok("", "abc", t)
    assert not plivo.token_ok(SECRET, "abc", None)


def test_answer_xml_escapes_the_stream_url():
    url = plivo.ws_url("https://engine.example.in", "abc", SECRET)
    assert url.startswith("wss://engine.example.in/plivo/ws?call=abc&t=")
    xml = plivo.answer_xml(url)
    assert "&amp;t=" in xml and "&t=" not in xml
    assert 'bidirectional="true"' in xml
    assert "audio/x-mulaw;rate=8000" in xml


@pytest.mark.asyncio
async def test_start_call_sends_voicemail_hangup_and_time_limit():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"message": "call fired", "request_uuid": "req-1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        uuid = await plivo.start_call(
            auth_id="MA123",
            auth_token="tok",
            from_number="918000000000",
            to_number="+919000000000",
            answer_url="https://e/plivo/answer",
            hangup_url="https://e/plivo/hangup",
            time_limit=270,
            client=client,
        )
    assert uuid == "req-1"
    assert seen["url"] == "https://api.plivo.com/v1/Account/MA123/Call/"
    assert seen["auth"].startswith("Basic ")
    assert seen["body"]["machine_detection"] == "hangup"
    assert seen["body"]["time_limit"] == 270


def test_billed_seconds_from_hangup_form():
    assert plivo.billed_seconds({"BillDuration": "60", "Duration": "41"}) == 60
    assert plivo.billed_seconds({"Duration": "41"}) == 41
    assert plivo.billed_seconds({"BillDuration": "x"}) is None
    assert plivo.billed_seconds({}) is None


# ---- service routes -----------------------------------------------------------


def _configured() -> server.Settings:
    return server.Settings(
        plivo_auth_id="MA123",
        plivo_auth_token="tok",
        plivo_from_number="918000000000",
        sarvam_api_key="sk",
        public_url="https://engine.example.in",
        secret=SECRET,
    )


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_health_lists_missing_keys():
    async with _client(server.create_app(server.Settings())) as c:
        body = (await c.get("/health")).json()
    assert body["ready"] is False
    assert "PLIVO_AUTH_ID" in body["missing"]


@pytest.mark.asyncio
async def test_start_call_needs_the_admin_secret():
    async with _client(server.create_app(_configured())) as c:
        r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent()})
        assert r.status_code == 401
        r = await c.post(
            "/calls", json={"to": "+919000000000", "agent": _agent()},
            headers={"X-Call-Engine-Secret": "wrong"},
        )
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_start_call_refuses_when_not_configured():
    settings = server.Settings(secret=SECRET)
    async with _client(server.create_app(settings)) as c:
        r = await c.post(
            "/calls", json={"to": "+919000000000", "agent": _agent()},
            headers={"X-Call-Engine-Secret": SECRET},
        )
    assert r.status_code == 503


@pytest.mark.asyncio
async def test_start_call_refuses_non_indian_mobile_and_night(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)
    headers = {"X-Call-Engine-Secret": SECRET}
    async with _client(server.create_app(_configured())) as c:
        r = await c.post("/calls", json={"to": "+14155550100", "agent": _agent()}, headers=headers)
        assert r.status_code == 422
        monkeypatch.setattr(server, "within_call_window", lambda now=None: False)
        r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent()}, headers=headers)
        assert r.status_code == 409


def test_call_window_is_9am_to_9pm_ist():
    ist = server.IST
    assert server.within_call_window(datetime(2026, 12, 28, 9, 0, tzinfo=ist))
    assert server.within_call_window(datetime(2026, 12, 28, 20, 59, tzinfo=ist))
    assert not server.within_call_window(datetime(2026, 12, 28, 21, 0, tzinfo=ist))
    assert not server.within_call_window(datetime(2026, 12, 28, 8, 59, tzinfo=ist))


@pytest.mark.asyncio
async def test_full_call_lifecycle_without_audio(monkeypatch):
    """Start -> Plivo answers -> Plivo hangs up -> cost is reported."""
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)
    placed = {}

    async def fake_start_call(**kw):
        placed.update(kw)
        return "req-42"

    monkeypatch.setattr(plivo, "start_call", fake_start_call)
    app = server.create_app(_configured())
    headers = {"X-Call-Engine-Secret": SECRET}
    async with _client(app) as c:
        r = await c.post(
            "/calls", json={"to": "+919000000000", "agent": _agent(max_call_seconds=180)}, headers=headers
        )
        assert r.status_code == 202
        call_id = r.json()["call_id"]
        assert placed["time_limit"] == 210
        assert placed["answer_url"].startswith("https://engine.example.in/plivo/answer?call=")

        # A forged token is refused.
        r = await c.post(f"/plivo/answer?call={call_id}&t=forged")
        assert r.status_code == 403

        token = plivo.call_token(SECRET, call_id)
        r = await c.post(f"/plivo/answer?call={call_id}&t={token}")
        assert r.status_code == 200
        assert "<Stream" in r.text and "wss://engine.example.in/plivo/ws" in r.text

        # The bot would fill this in during the call.
        app.state.calls[call_id].usage.call_seconds = 95
        r = await c.post(f"/plivo/hangup?call={call_id}&t={token}", data={"BillDuration": "120"})
        assert r.status_code == 200

        view = (await c.get(f"/calls/{call_id}", headers=headers)).json()
    assert view["status"] == "completed"
    assert view["to"].endswith("XXXX")
    assert view["plivo_uuid"] == "req-42"
    assert view["cost_inr"]["phone"] == pytest.approx(0.76)


@pytest.mark.asyncio
async def test_supplier_failure_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)

    async def broken(**kw):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(plivo, "start_call", broken)
    async with _client(server.create_app(_configured())) as c:
        r = await c.post(
            "/calls", json={"to": "+919000000000", "agent": _agent()},
            headers={"X-Call-Engine-Secret": SECRET},
        )
    assert r.status_code == 502


@pytest.mark.asyncio
async def test_busy_engine_refuses_new_calls_until_one_ends(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)

    async def fake_start_call(**kw):
        return "req"

    monkeypatch.setattr(plivo, "start_call", fake_start_call)
    settings = _configured()
    settings.max_active_calls = 2
    app = server.create_app(settings)
    headers = {"X-Call-Engine-Secret": SECRET}
    body = {"to": "+919000000000", "agent": _agent()}
    async with _client(app) as c:
        first = (await c.post("/calls", json=body, headers=headers)).json()["call_id"]
        assert (await c.post("/calls", json=body, headers=headers)).status_code == 202
        assert (await c.post("/calls", json=body, headers=headers)).status_code == 429
        app.state.calls[first].status = "completed"
        assert (await c.post("/calls", json=body, headers=headers)).status_code == 202


# ---- incoming calls (business forwards its existing number) -----------------

LINE = "918012345678"


def test_signature_matches_plivo_sdk_vector():
    # Produced by plivo-python 4.64 validate_v3_signature's own signer.
    form = {
        "From": "919876543210", "To": "918012345678", "CallUUID": "4vbc-x1",
        "Direction": "inbound", "CallStatus": "ringing",
    }
    sig = plivo.signature_v3(
        "MAxxTestAuthToken1234567890", "POST",
        "https://sangam-call-engine-abc.a.run.app/plivo/inbound", "kjsdhfsd87sd7yisud2", form,
    )
    assert sig == "P0u+BWKB08RHjbLOB3F5YDsJGcbjJlQLtG+jaO6wh1o="


def test_signature_check_accepts_any_listed_signature_and_rejects_tampering():
    url, form = "https://engine.example.in/plivo/inbound", {"From": "91987", "To": LINE}
    good = plivo.signature_v3("tok", "POST", url, "n1", form)
    assert plivo.signature_ok("tok", "POST", url, "n1", f"old,{good}", form)
    assert not plivo.signature_ok("tok", "POST", url, "n1", good, {**form, "To": "91999"})
    assert not plivo.signature_ok("tok", "POST", url, "n2", good, form)
    assert not plivo.signature_ok("", "POST", url, "n1", good, form)


def test_lines_parse_from_env_json_as_answering_agents():
    lines = server.parse_lines(json.dumps({"+91 80123 45678": _agent()}))
    agent = lines[LINE]
    assert agent.inbound is True
    assert "answering phone calls for ML Dynamic Solutions" in agent.system_prompt()
    assert "AI" in agent.opening_line() and "स्वागत" in agent.opening_line()
    assert server.parse_lines("") == {}


def _with_line() -> server.Settings:
    settings = _configured()
    settings.lines = server.parse_lines(json.dumps({LINE: _agent()}))
    return settings


def _signed(path: str, form: dict[str, str]) -> dict[str, str]:
    url = "https://engine.example.in" + path
    return {
        "X-Plivo-Signature-V3-Nonce": "nonce-1",
        "X-Plivo-Signature-V3": plivo.signature_v3("tok", "POST", url, "nonce-1", form),
    }


@pytest.mark.asyncio
async def test_unsigned_incoming_call_is_refused():
    form = {"From": "919876543210", "To": LINE, "CallUUID": "u1"}
    async with _client(server.create_app(_with_line())) as c:
        r = await c.post("/plivo/inbound", data=form)
        assert r.status_code == 403
        bad = {"X-Plivo-Signature-V3-Nonce": "n", "X-Plivo-Signature-V3": "forged"}
        r = await c.post("/plivo/inbound", data=form, headers=bad)
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_incoming_call_is_answered_by_the_lines_agent_and_billed():
    app = server.create_app(_with_line())
    form = {"From": "919876543210", "To": LINE, "CallUUID": "u1", "Direction": "inbound"}
    async with _client(app) as c:
        r = await c.post("/plivo/inbound", data=form, headers=_signed("/plivo/inbound", form))
        assert r.status_code == 200
        assert "<Stream" in r.text and "wss://engine.example.in/plivo/ws?call=" in r.text
        (rec,) = app.state.calls.values()
        assert rec.direction == "inbound" and rec.agent.inbound and rec.status == "answered"

        end = {"CallUUID": "u1", "BillDuration": "60"}
        r = await c.post("/plivo/inbound/hangup", data=end, headers=_signed("/plivo/inbound/hangup", end))
        assert r.status_code == 200
        view = (await c.get(f"/calls/{rec.call_id}", headers={"X-Call-Engine-Secret": SECRET})).json()
    assert view["status"] == "completed"
    assert view["direction"] == "inbound"
    assert view["to"] == "91987654XXXX"
    assert view["cost_inr"]["phone"] == pytest.approx(0.38)


@pytest.mark.asyncio
async def test_incoming_call_to_unknown_line_or_full_engine_is_not_answered():
    settings = _with_line()
    settings.max_active_calls = 1
    app = server.create_app(settings)
    async with _client(app) as c:
        other = {"From": "919876543210", "To": "918099999999", "CallUUID": "u0"}
        r = await c.post("/plivo/inbound", data=other, headers=_signed("/plivo/inbound", other))
        assert '<Hangup reason="rejected"/>' in r.text

        first = {"From": "919876543210", "To": LINE, "CallUUID": "u1"}
        await c.post("/plivo/inbound", data=first, headers=_signed("/plivo/inbound", first))
        second = {"From": "919811111111", "To": LINE, "CallUUID": "u2"}
        r = await c.post("/plivo/inbound", data=second, headers=_signed("/plivo/inbound", second))
        assert '<Hangup reason="busy"/>' in r.text
    assert len(app.state.calls) == 1


def test_cost_meter_reads_pipecat_usage_metrics():
    pytest.importorskip("pipecat")
    from pipecat.metrics.metrics import (
        LLMTokenUsage,
        LLMUsageMetricsData,
        STTUsage,
        STTUsageMetricsData,
        TTSUsageMetricsData,
    )

    from call_engine.bot import record_metrics

    usage = CallUsage()
    record_metrics(
        usage,
        [
            TTSUsageMetricsData(processor="tts", value=120),
            LLMUsageMetricsData(
                processor="llm",
                value=LLMTokenUsage(
                    prompt_tokens=900, completion_tokens=40, total_tokens=940, cache_read_input_tokens=700
                ),
            ),
            STTUsageMetricsData(processor="stt", value=STTUsage(audio_seconds=4.5)),
        ],
    )
    assert usage.tts_chars == 120
    assert (usage.llm_prompt_tokens, usage.llm_cached_tokens, usage.llm_completion_tokens) == (900, 700, 40)
    assert usage.stt_seconds == pytest.approx(4.5)


@pytest.mark.parametrize(
    "agent_kw",
    [{}, {"language": "te", "voice": "kavitha_te_conversation"}, {"language": "od"}],
)
def test_pipeline_builds_for_each_language(agent_kw):
    pytest.importorskip("pipecat")
    from unittest.mock import MagicMock

    from pipecat.pipeline.worker import PipelineWorker
    from pipecat.serializers.plivo import PlivoFrameSerializer
    from pipecat.transports.websocket.fastapi import (
        FastAPIWebsocketParams,
        FastAPIWebsocketTransport,
    )

    from call_engine.bot import build_worker

    transport = FastAPIWebsocketTransport(
        websocket=MagicMock(),
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=PlivoFrameSerializer(stream_id="s", call_id="c", auth_id="a", auth_token="t"),
        ),
    )
    usage = CallUsage()
    worker = build_worker(transport, agent=AgentConfig(**_agent(**agent_kw)), usage=usage, sarvam_api_key="sk")
    assert isinstance(worker, PipelineWorker)
