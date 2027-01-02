"""Call engine telephony: handing a call to a person, and call recordings.

No test reaches Plivo or Sarvam: Plivo's API is mocked with httpx.MockTransport
or by replacing plivo.transfer_call, as in test_call_engine.py.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from call_engine import plivo, server
from call_engine.agent import RECORDING_NOTICES, TRANSFER_TOOL, AgentConfig

SECRET = "test-call-engine-secret"
HANDOVER = "+918012345678"
ADMIN = {"X-Call-Engine-Secret": SECRET}


def _agent(**kw) -> dict:
    base = {"business": "ML Dynamic Solutions", "language": "hi", "instructions": "Book a site visit."}
    base.update(kw)
    return base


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


# ---- agent: handover number and recording notice -----------------------------


def test_handover_number_must_be_indian_e164():
    assert AgentConfig(**_agent(handover_number="+91 80123-45678")).handover_number == HANDOVER
    assert AgentConfig(**_agent(handover_number="+919876543210")).handover_number == "+919876543210"
    assert AgentConfig(**_agent(handover_number="")).handover_number is None
    assert AgentConfig(**_agent()).handover_number is None
    for bad in ("+14155550100", "9876543210", "+9108012345678", "+91801234567"):
        with pytest.raises(ValueError):
            AgentConfig(**_agent(handover_number=bad))


def test_prompt_offers_a_person_only_when_handover_is_configured():
    assert TRANSFER_TOOL not in AgentConfig(**_agent()).system_prompt()
    prompt = AgentConfig(**_agent(handover_number=HANDOVER)).system_prompt()
    assert TRANSFER_TOOL in prompt and "upset" in prompt
    assert "never claim to be human" in prompt


@pytest.mark.parametrize("inbound", [False, True])
@pytest.mark.parametrize("lang", ["hi", "en"])
def test_recorded_calls_say_so_in_the_opening_line(lang, inbound):
    line = AgentConfig(**_agent(language=lang, inbound=inbound, record_calls=True)).opening_line()
    assert RECORDING_NOTICES[lang] in line
    assert "AI" in line and "ML Dynamic Solutions" in line
    plain = AgentConfig(**_agent(language=lang, inbound=inbound)).opening_line()
    assert RECORDING_NOTICES[lang] not in plain


def test_outbound_notice_comes_before_the_question():
    line = AgentConfig(**_agent(language="en", record_calls=True)).opening_line()
    assert line.index("recorded") < line.index("Is this a good time")
    assert line.endswith("?")


def test_custom_first_line_gets_the_notice_unless_it_has_one():
    agent = AgentConfig(**_agent(language="en", record_calls=True, first_line="Hi, an AI assistant from ML"))
    assert agent.opening_line() == "Hi, an AI assistant from ML. This call is being recorded."
    own = "Hi, an AI assistant here; this call is recorded for quality."
    assert AgentConfig(**_agent(language="en", record_calls=True, first_line=own)).opening_line() == own
    hindi = AgentConfig(**_agent(record_calls=True, first_line="नमस्ते, AI सहायक बोल रही हूँ।"))
    assert hindi.opening_line().endswith(RECORDING_NOTICES["hi"])


# ---- plivo XML and API ----------------------------------------------------------


def test_answer_xml_records_the_session_before_the_stream():
    cb = plivo.callback_url("https://engine.example.in", "/plivo/recording", "abc", SECRET)
    xml = plivo.answer_xml("wss://engine.example.in/plivo/ws?call=abc&t=x", recording_callback=cb, max_record_seconds=270)
    assert xml.index("<Record") < xml.index("<Stream")
    assert 'recordSession="true"' in xml and 'redirect="false"' in xml
    assert 'maxLength="270"' in xml and 'fileFormat="mp3"' in xml
    assert 'callbackUrl="https://engine.example.in/plivo/recording?call=abc&amp;t=' in xml
    assert "<Record" not in plivo.answer_xml("wss://e/plivo/ws")


def test_dial_xml_rings_the_person_from_our_line():
    xml = plivo.dial_xml(HANDOVER, caller_id="+91 80000 00000", action_url="https://e/plivo/transfer/done?call=a&t=b")
    assert "<Number>918012345678</Number>" in xml
    assert 'callerId="918000000000"' in xml
    assert 'action="https://e/plivo/transfer/done?call=a&amp;t=b"' in xml


@pytest.mark.asyncio
async def test_transfer_call_moves_the_a_leg_to_our_url():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(202, json={"message": "call transferred", "api_id": "x"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await plivo.transfer_call(
            auth_id="MA123", auth_token="tok", call_uuid="cu-1",
            aleg_url="https://e/plivo/transfer?call=a&t=b", client=client,
        )
    assert seen["method"] == "POST"
    assert seen["url"] == "https://api.plivo.com/v1/Account/MA123/Call/cu-1/"
    assert seen["body"] == {"legs": "aleg", "aleg_url": "https://e/plivo/transfer?call=a&t=b", "aleg_method": "POST"}


@pytest.mark.asyncio
async def test_transfer_call_raises_when_plivo_refuses():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "call not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await plivo.transfer_call(auth_id="MA", auth_token="t", call_uuid="c", aleg_url="https://e", client=client)


def test_recording_result_reads_xml_and_api_callbacks():
    assert plivo.recording_result({"RecordUrl": "https://r/1.mp3", "RecordingDuration": "95"}) == ("https://r/1.mp3", 95)
    assert plivo.recording_result({"record_url": "https://r/2.mp3", "recording_duration": "12"}) == ("https://r/2.mp3", 12)
    assert plivo.recording_result({"RecordUrl": "https://r/3.mp3", "RecordingDuration": "-1"}) == ("https://r/3.mp3", None)
    assert plivo.recording_result({}) == (None, None)


# ---- service: outbound call with handover and recording -------------------------


@pytest.fixture
def placed(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)
    seen: dict = {"transfers": []}

    async def fake_start_call(**kw):
        seen.update(kw)
        return "req-1"

    async def fake_transfer(**kw):
        seen["transfers"].append(kw)

    monkeypatch.setattr(plivo, "start_call", fake_start_call)
    monkeypatch.setattr(plivo, "transfer_call", fake_transfer)
    return seen


async def _answered_call(c, app, **agent_kw) -> tuple[str, str]:
    r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent(**agent_kw)}, headers=ADMIN)
    assert r.status_code == 202
    call_id = r.json()["call_id"]
    token = plivo.call_token(SECRET, call_id)
    r = await c.post(f"/plivo/answer?call={call_id}&t={token}", data={"CallUUID": "cu-1"})
    assert r.status_code == 200
    return call_id, token


@pytest.mark.asyncio
async def test_recorded_call_starts_recording_on_answer_and_reports_it(placed):
    app = server.create_app(_configured())
    async with _client(app) as c:
        r = await c.post(
            "/calls", json={"to": "+919000000000", "agent": _agent(record_calls=True)}, headers=ADMIN
        )
        call_id = r.json()["call_id"]
        token = plivo.call_token(SECRET, call_id)
        r = await c.post(f"/plivo/answer?call={call_id}&t={token}", data={"CallUUID": "cu-1"})
        assert "<Record" in r.text and "/plivo/recording?call=" in r.text
        assert r.text.index("<Record") < r.text.index("<Stream")

        assert (await c.post(f"/plivo/recording?call={call_id}&t=forged", data={})).status_code == 403
        r = await c.post(
            f"/plivo/recording?call={call_id}&t={token}",
            data={"RecordUrl": "https://media.plivo.com/rec/1.mp3", "RecordingDuration": "88", "RecordingID": "r1"},
        )
        assert r.status_code == 200
        view = (await c.get(f"/calls/{call_id}", headers=ADMIN)).json()
    assert view["recording"] == {"url": "https://media.plivo.com/rec/1.mp3", "seconds": 88}
    assert app.state.calls[call_id].call_uuid == "cu-1"


@pytest.mark.asyncio
async def test_unrecorded_call_has_no_record_element(placed):
    app = server.create_app(_configured())
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent()}, headers=ADMIN)
        call_id = r.json()["call_id"]
        token = plivo.call_token(SECRET, call_id)
        r = await c.post(f"/plivo/answer?call={call_id}&t={token}")
        assert "<Record" not in r.text
        view = (await c.get(f"/calls/{call_id}", headers=ADMIN)).json()
    assert view["recording"] is None and view["transfer"] is None


@pytest.mark.asyncio
async def test_handover_gives_plivo_room_for_the_persons_part(placed):
    app = server.create_app(_configured())
    async with _client(app) as c:
        await c.post(
            "/calls", json={"to": "+919000000000", "agent": _agent(handover_number=HANDOVER, max_call_seconds=180)},
            headers=ADMIN,
        )
    assert placed["time_limit"] == 180 + 30 + server.HANDOVER_CALL_SECONDS


@pytest.mark.asyncio
async def test_admin_hands_a_live_call_to_the_person_end_to_end(placed):
    app = server.create_app(_configured())
    async with _client(app) as c:
        call_id, token = await _answered_call(c, app, handover_number=HANDOVER)

        r = await c.post(f"/calls/{call_id}/transfer", json={"reason": "wants a person"}, headers=ADMIN)
        assert r.status_code == 202
        (sent,) = placed["transfers"]
        assert sent["call_uuid"] == "cu-1"
        assert sent["aleg_url"].startswith("https://engine.example.in/plivo/transfer?call=")

        # Plivo fetches the Dial XML from the signed URL only.
        assert (await c.post(f"/plivo/transfer?call={call_id}&t=forged")).status_code == 403
        r = await c.post(f"/plivo/transfer?call={call_id}&t={token}")
        assert r.status_code == 200
        assert "<Number>918012345678</Number>" in r.text and 'callerId="918000000000"' in r.text
        assert "/plivo/transfer/done?call=" in r.text

        r = await c.post(f"/plivo/transfer/done?call={call_id}&t={token}", data={"DialStatus": "completed"})
        assert "<Hangup" in r.text
        view = (await c.get(f"/calls/{call_id}", headers=ADMIN)).json()
    t = view["transfer"]
    assert t["status"] == "connected" and t["dial_status"] == "completed"
    assert t["requested_by"] == "admin" and t["reason"] == "wants a person"
    assert t["number"] == "+91801234XXXX"


@pytest.mark.asyncio
async def test_unanswered_handover_apologises_and_is_recorded(placed):
    app = server.create_app(_configured())
    async with _client(app) as c:
        call_id, token = await _answered_call(c, app, handover_number=HANDOVER, language="en")
        await c.post(f"/calls/{call_id}/transfer", headers=ADMIN)
        await c.post(f"/plivo/transfer?call={call_id}&t={token}")
        r = await c.post(f"/plivo/transfer/done?call={call_id}&t={token}", data={"DialStatus": "no-answer"})
        assert '<Speak voice="WOMAN" language="en-IN">' in r.text and "call you back" in r.text
        assert "<Hangup/>" in r.text
        view = (await c.get(f"/calls/{call_id}", headers=ADMIN)).json()
    assert view["transfer"]["status"] == "not_connected"
    assert view["transfer"]["dial_status"] == "no-answer"


@pytest.mark.asyncio
async def test_admin_transfer_refusals(placed, monkeypatch):
    app = server.create_app(_configured())
    async with _client(app) as c:
        call_id, _ = await _answered_call(c, app)  # no handover number
        assert (await c.post(f"/calls/{call_id}/transfer")).status_code == 401
        assert (await c.post("/calls/nope/transfer", headers=ADMIN)).status_code == 404
        assert (await c.post(f"/calls/{call_id}/transfer", headers=ADMIN)).status_code == 409
        r = await c.post(f"/calls/{call_id}/transfer", json={"number": "+14155550100"}, headers=ADMIN)
        assert r.status_code == 422

        # A number given by the app works even when the agent has none.
        r = await c.post(f"/calls/{call_id}/transfer", json={"number": "+91 98765 43210"}, headers=ADMIN)
        assert r.status_code == 202
        assert app.state.calls[call_id].transfer["number"] == "+919876543210"
        # Not twice.
        assert (await c.post(f"/calls/{call_id}/transfer", json={"number": HANDOVER}, headers=ADMIN)).status_code == 409

        # A call that has not been answered cannot be handed over.
        r = await c.post("/calls", json={"to": "+919000000000", "agent": _agent(handover_number=HANDOVER)}, headers=ADMIN)
        ringing = r.json()["call_id"]
        assert (await c.post(f"/calls/{ringing}/transfer", headers=ADMIN)).status_code == 409


@pytest.mark.asyncio
async def test_refused_transfer_is_reported_and_recorded(placed, monkeypatch):
    async def refuse(**kw):
        raise httpx.HTTPStatusError("nope", request=httpx.Request("POST", "https://x"), response=httpx.Response(404))

    monkeypatch.setattr(plivo, "transfer_call", refuse)
    app = server.create_app(_configured())
    async with _client(app) as c:
        call_id, _ = await _answered_call(c, app, handover_number=HANDOVER)
        assert (await c.post(f"/calls/{call_id}/transfer", headers=ADMIN)).status_code == 502
        view = (await c.get(f"/calls/{call_id}", headers=ADMIN)).json()
    assert view["transfer"]["status"] == "failed"


@pytest.mark.asyncio
async def test_admin_transfer_goes_through_the_live_bot(placed):
    app = server.create_app(_configured())
    started = []
    async with _client(app) as c:
        call_id, _ = await _answered_call(c, app, handover_number=HANDOVER)
        rec = app.state.calls[call_id]
        rec.status = "in_progress"
        rec.handover = SimpleNamespace(start=lambda by, reason: started.append((by, reason)))
        r = await c.post(f"/calls/{call_id}/transfer", json={"reason": "angry"}, headers=ADMIN)
    assert r.status_code == 202 and r.json()["transfer"] == "requested"
    assert started == [("admin", "angry")]
    assert placed["transfers"] == []  # the bot moves the call after its line


@pytest.mark.asyncio
async def test_incoming_recorded_line_records_too():
    settings = _configured()
    settings.lines = server.parse_lines(json.dumps({"918012345678": _agent(record_calls=True)}))
    app = server.create_app(settings)
    form = {"From": "919876543210", "To": "918012345678", "CallUUID": "in-1"}
    url = "https://engine.example.in/plivo/inbound"
    headers = {
        "X-Plivo-Signature-V3-Nonce": "n1",
        "X-Plivo-Signature-V3": plivo.signature_v3("tok", "POST", url, "n1", form),
    }
    async with _client(app) as c:
        r = await c.post("/plivo/inbound", data=form, headers=headers)
    assert "<Record" in r.text and "/plivo/recording?call=" in r.text
    (rec,) = app.state.calls.values()
    assert rec.call_uuid == "in-1"
    assert RECORDING_NOTICES["hi"] in rec.agent.opening_line()


# ---- bot: the handover itself (needs Pipecat) -----------------------------------


def _handover(agent: AgentConfig, *, ok: bool = True):
    pytest.importorskip("pipecat")
    from call_engine.bot import Handover, SpeechWatch

    spoken: list[str] = []
    asked: list[tuple[str, str]] = []
    speech = SpeechWatch()
    serializer = SimpleNamespace(_params=SimpleNamespace(auto_hang_up=True))
    moved: list[bool] = []

    async def speak(text: str) -> None:
        spoken.append(text)
        # As if the line played out.
        asyncio.get_running_loop().call_later(0.01, speech.stopped)

    async def transfer(by: str, reason: str) -> bool:
        # The serializer must not hang the call up while Plivo moves it.
        asked.append((by, reason, serializer._params.auto_hang_up))
        return ok

    h = Handover(
        agent=agent, speak=speak, speech=speech, transfer=transfer,
        serializer=serializer, on_moved=lambda: moved.append(True),
    )
    return h, spoken, asked, serializer, moved


@pytest.mark.asyncio
async def test_handover_speaks_then_moves_the_call(monkeypatch):
    from call_engine import bot

    monkeypatch.setattr(bot, "HANDOVER_GRACE", 0)
    agent = AgentConfig(**_agent(handover_number=HANDOVER))
    h, spoken, asked, serializer, moved = _handover(agent)
    assert await h.run("agent", "asked for a person") is True
    assert spoken == [agent.handover_line()]
    assert asked == [("agent", "asked for a person", False)]
    assert serializer._params.auto_hang_up is False and moved == [True]
    assert await h.run("admin") is False  # only once


@pytest.mark.asyncio
async def test_failed_handover_apologises_and_keeps_the_bot(monkeypatch):
    from call_engine import bot

    monkeypatch.setattr(bot, "HANDOVER_GRACE", 0)
    agent = AgentConfig(**_agent(language="en", handover_number=HANDOVER))
    h, spoken, _asked, serializer, moved = _handover(agent, ok=False)
    assert await h.run("agent") is False
    assert spoken == [agent.handover_line(), agent.handover_failed_line()]
    assert serializer._params.auto_hang_up is True and moved == []
    assert h.started is False


@pytest.mark.asyncio
async def test_transfer_tool_hands_over_without_another_llm_turn(monkeypatch):
    from call_engine import bot

    monkeypatch.setattr(bot, "HANDOVER_GRACE", 0)
    agent = AgentConfig(**_agent(handover_number=HANDOVER))
    h, _spoken, asked, _serializer, _moved = _handover(agent)
    results = []

    async def result_callback(result, *, properties=None):
        results.append((result, properties))

    params = SimpleNamespace(arguments={"reason": "upset"}, result_callback=result_callback)
    await h.tool(params)
    await asyncio.gather(*h._tasks)
    (result, props), = results
    assert result == {"status": "connecting"} and props.run_llm is False
    assert asked == [("agent", "upset", False)]


def _processors(node):
    for p in getattr(node, "processors", []):
        yield p
        yield from _processors(p)


@pytest.mark.parametrize("handover_number", [HANDOVER, None])
def test_pipeline_offers_the_tool_only_with_a_handover_number(handover_number):
    pytest.importorskip("pipecat")
    from unittest.mock import MagicMock

    from pipecat.serializers.plivo import PlivoFrameSerializer
    from pipecat.services.sarvam.llm import SarvamLLMService
    from pipecat.transports.websocket.fastapi import (
        FastAPIWebsocketParams,
        FastAPIWebsocketTransport,
    )

    from call_engine.bot import Handover, SpeechWatch, build_worker
    from call_engine.costs import CallUsage

    transport = FastAPIWebsocketTransport(
        websocket=MagicMock(),
        params=FastAPIWebsocketParams(
            audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False,
            serializer=PlivoFrameSerializer(stream_id="s", call_id="c", auth_id="a", auth_token="t"),
        ),
    )
    agent = AgentConfig(**_agent(handover_number=handover_number))

    async def noop(*_a):
        return True

    speech = SpeechWatch()
    h = Handover(agent=agent, speak=noop, speech=speech, transfer=noop)
    worker = build_worker(transport, agent=agent, usage=CallUsage(), sarvam_api_key="sk", speech=speech, handover=h)
    procs = list(_processors(worker.pipeline))
    (llm,) = [p for p in procs if isinstance(p, SarvamLLMService)]
    assert bool(llm.has_function(TRANSFER_TOOL)) is bool(handover_number)
    assert speech in procs
