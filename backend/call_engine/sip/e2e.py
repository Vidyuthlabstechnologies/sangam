"""End to end on one machine: operator simulator <-> SIP gateway <-> call engine <-> fake AI.

    cd backend
    python -m call_engine.sip.e2e --out /tmp/sip-e2e

Runs, all on 127.0.0.1, nothing billable:

- the call engine (call_engine.server, the real Pipecat pipeline with Silero
  VAD and smart-turn) with fake hearing / thinking / speaking: the "STT"
  turns each stretch of caller speech it hears into a scripted line, the
  "LLM" answers with a fixed sentence, the "TTS" speaks a pure tone whose
  pitch tells the agents apart (440 Hz clinic, 660 Hz realty);
- a fake backend (httpx MockTransport): two businesses, each with a line on
  its own trunk DID, and the call records and events it receives;
- the SIP gateway as its own process (python -m call_engine.sip.gateway);
- an operator SBC simulator (call_engine.sip.simulator) sending speech made
  with ffmpeg's flite voice.

Scenarios: an incoming call to a DID; an incoming call with the pilot
number in the Request-URI and the DID in To (plus a Diversion from the
business's mobile); an unknown DID; an outgoing call (TRAI window and
number checks first, then a 407 digest challenge, then mu-law); and a
handover to a person bridged through the trunk. Writes the WAVs each side
heard, gateway.log and report.json to --out, and prints a summary.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import uvicorn

from call_engine import bot, server
from call_engine.backend_client import BackendClient
from call_engine.sip import simulator
from call_engine.sip.simulator import OperatorSBC, analyse

HOST = "127.0.0.1"
ENGINE_PORT, GW_SIP, GW_CONTROL, SBC_PORT = 18080, 15060, 18088, 15070
SECRET, GW_SECRET = "e2e-engine-secret", "e2e-gateway-secret"
TRUNK_USER, TRUNK_PASS = "sangam-trunk", "e2e-only-password"
# Made-up numbers; nothing here leaves loopback.
PILOT, CLINIC_DID, REALTY_DID, UNKNOWN_DID = "918040000000", "918040000001", "918040000002", "918040009999"
CALLER, CALLEE, PERSON, BUSINESS_MOBILE = "+919000000001", "+919000000002", "+919000000099", "+919000000050"
TONES = {"agent-clinic": 440.0, "agent-realty": 660.0}
PERSON_TONE = 1000.0
CALLER_LINE = "I would like to book a site visit for tomorrow evening."

log = logging.getLogger("e2e")


# ---- fake hearing, thinking, speaking ------------------------------------------------------


def fake_services(runtime: Any, _key: str) -> tuple[Any, Any, Any]:
    from pipecat.frames.frames import (
        Frame,
        InputAudioRawFrame,
        InterruptionFrame,
        LLMContextFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
        MetricsFrame,
        TranscriptionFrame,
        TTSAudioRawFrame,
        TTSSpeakFrame,
        TTSStartedFrame,
        TTSStoppedFrame,
        TTSTextFrame,
    )
    from pipecat.metrics.metrics import TTSUsageMetricsData
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
    from pipecat.utils.time import time_now_iso8601

    class FakeSTT(FrameProcessor):
        """Energy-based: each stretch of speech followed by 0.7 s quiet becomes one scripted line."""

        def __init__(self) -> None:
            super().__init__(name="fake-stt")
            self.heard_seconds = self.voiced = self.quiet = 0.0
            self.in_speech = False
            self.segments: list[float] = []

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, InputAudioRawFrame):
                x = np.frombuffer(frame.audio, dtype=np.int16).astype(np.float64)
                dur = x.size / frame.sample_rate
                self.heard_seconds += dur
                if x.size and np.sqrt((x**2).mean()) > 400:
                    self.voiced += dur
                    self.quiet = 0.0
                    if self.voiced > 0.25 and not self.in_speech:
                        self.in_speech = True
                        log.info("fake STT (%s): caller speech started (%.1fs of audio heard so far, %d Hz)",
                                 runtime.agent_id, self.heard_seconds, frame.sample_rate)
                else:
                    self.quiet += dur
                    if self.in_speech and self.quiet > 0.7:
                        self.in_speech = False
                        self.segments.append(self.voiced)
                        log.info("fake STT (%s): heard %.1fs of caller speech -> transcript", runtime.agent_id, self.voiced)
                        self.voiced = 0.0
                        await self.push_frame(TranscriptionFrame(CALLER_LINE, "", time_now_iso8601()))
                    elif not self.in_speech:
                        self.voiced = 0.0
            await self.push_frame(frame, direction)

    class FakeLLM(FrameProcessor):
        def __init__(self) -> None:
            super().__init__(name="fake-llm")
            self.functions: dict[str, Any] = {}

        def register_function(self, name: str, handler: Any, **_kw: Any) -> None:
            self.functions[name] = handler

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                reply = "Thank you, I have noted that you want a site visit. Our team will confirm it today."
                log.info("fake LLM (%s): replying", runtime.agent_id)
                await self.push_frame(LLMFullResponseStartFrame())
                await self.push_frame(LLMTextFrame(reply))
                await self.push_frame(LLMFullResponseEndFrame())
                return
            await self.push_frame(frame, direction)

    class FakeTTS(FrameProcessor):
        """Speaks every sentence as a tone at the agent's own pitch, 50 ms a letter (max 3 s)."""

        def __init__(self) -> None:
            super().__init__(name="fake-tts")
            self.buffer = ""
            self.freq = TONES.get(runtime.agent_id or "", 550.0)

        async def speak(self, text: str) -> None:
            text = text.strip()
            if not text:
                return
            seconds = min(3.0, 0.05 * len(text))
            pcm = simulator.tone(self.freq, seconds, amp=0.4)
            await self.push_frame(TTSStartedFrame())
            chunk = 8000 * 2 // 25  # 40 ms
            for i in range(0, len(pcm), chunk):
                await self.push_frame(TTSAudioRawFrame(pcm[i : i + chunk], 8000, 1))
            await self.push_frame(TTSTextFrame(text, text_type="sentence"))
            await self.push_frame(TTSStoppedFrame())
            await self.push_frame(MetricsFrame(data=[TTSUsageMetricsData(processor=self.name, value=len(text))]))
            log.info("fake TTS (%s): %.1fs at %.0f Hz for %r", runtime.agent_id, seconds, self.freq, text[:60])

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if direction != FrameDirection.DOWNSTREAM:
                await self.push_frame(frame, direction)
                return
            if isinstance(frame, TTSSpeakFrame):
                await self.speak(frame.text)
                return
            if isinstance(frame, LLMFullResponseStartFrame):
                self.buffer = ""
            elif isinstance(frame, LLMTextFrame):
                self.buffer += frame.text
                return
            elif isinstance(frame, LLMFullResponseEndFrame):
                text, self.buffer = self.buffer, ""
                await self.push_frame(frame, direction)
                await self.speak(text)
                return
            elif isinstance(frame, InterruptionFrame):
                self.buffer = ""
            await self.push_frame(frame, direction)

    return FakeSTT(), FakeLLM(), FakeTTS()


# ---- fake backend --------------------------------------------------------------------------


def runtime_for(agent_id: str, direction: str) -> dict[str, Any]:
    business = "City Clinic" if agent_id == "agent-clinic" else "Green Acres Realty"
    return {
        "agent_id": agent_id, "tenant_id": agent_id.replace("agent-", ""), "direction": direction,
        "language": "en", "system_prompt": f"You answer calls for {business}.",
        "opening_line": f"Hello, this is the AI assistant of {business}. This call is recorded. How can I help?",
        "handover_number": PERSON if agent_id == "agent-clinic" else None,
        "record_calls": True, "max_call_seconds": 120, "turn": {"max_words": 40, "max_sentences": 3},
    }


class FakeBackend:
    def __init__(self) -> None:
        self.lines = {
            CLINIC_DID: {"line_id": "line-clinic", "tenant_id": "clinic", "agent_id": "agent-clinic", "enabled": True},
            REALTY_DID: {"line_id": "line-realty", "tenant_id": "realty", "agent_id": "agent-realty", "enabled": True},
        }
        self.lookups: list[str] = []
        self.registered: list[dict[str, Any]] = []
        self.events: dict[str, list[dict[str, Any]]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/internal/lines/by-number/"):
            number = path.rsplit("/", 1)[1]
            self.lookups.append(number)
            line = self.lines.get(number)
            return httpx.Response(200, json=line) if line else httpx.Response(404, json={"detail": "No line"})
        if path == "/internal/calls":
            body = json.loads(request.content)
            self.registered.append(body)
            call_id = f"be-call-{len(self.registered)}"
            reply: dict[str, Any] = {"call_id": call_id, "runtime": runtime_for(body["agent_id"], body["direction"])}
            if body["direction"] == "outbound" and body["agent_id"] == "agent-realty":
                reply["carrier"], reply["caller_id"] = "sip", "+" + REALTY_DID
            return httpx.Response(200, json=reply)
        if path.endswith("/events"):
            call_id = path.split("/")[3]
            self.events.setdefault(call_id, []).extend(json.loads(request.content)["events"])
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"detail": "not faked"})


# ---- helpers -------------------------------------------------------------------------------


def speech(out: Path) -> bytes:
    """The caller's words as 8 kHz PCM16: ffmpeg's flite voice, or a buzzy vowel without it."""
    raw = out / "caller_speech.raw"
    if shutil.which("ffmpeg"):
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"flite=text='{CALLER_LINE}':voice=slt",
             "-ar", "8000", "-ac", "1", "-f", "s16le", str(raw)],
            check=True,
        )
        return raw.read_bytes()
    t = np.arange(int(8000 * 2.5)) / 8000
    x = sum(np.sin(2 * np.pi * 130 * k * t) / k for k in range(1, 12)) * (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t))
    return (x / np.abs(x).max() * 12000).astype(np.int16).tobytes()


def write_wav(path: Path, pcm: bytes | bytearray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(pcm))


def seconds_between(pcm: bytes | bytearray, start: float, end: float) -> bytes:
    a, b = int(start * 8000) * 2, int(end * 8000) * 2
    return bytes(pcm[a:b])


async def wait_for(pred: Any, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.1)
    return False


# ---- the run -------------------------------------------------------------------------------


async def main(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    bot.make_services = fake_services  # nothing reaches Sarvam
    fake = FakeBackend()
    settings = server.Settings(
        sarvam_api_key="fake-not-used", public_url=f"http://{HOST}:{ENGINE_PORT}", secret=SECRET,
        backend_url="http://backend.fake", max_active_calls=4, default_carrier="sip",
        sip_gateway_url=f"http://{HOST}:{GW_CONTROL}", sip_gateway_secret=GW_SECRET,
        sip_caller_ids=["+" + CLINIC_DID, "+" + REALTY_DID],
    )
    app = server.create_app(settings, backend=BackendClient("http://backend.fake", SECRET,
                                                            transport=httpx.MockTransport(fake.handler)))
    engine = uvicorn.Server(uvicorn.Config(app, host=HOST, port=ENGINE_PORT, log_level="warning", ws="websockets"))
    engine_task = asyncio.create_task(engine.serve())

    gw_log = (out / "gateway.log").open("w")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
           "SIPGW_PUBLIC_IP": HOST, "SIPGW_BIND_IP": HOST, "SIPGW_SIP_PORT": str(GW_SIP),
           "SIPGW_RTP_PORTS": "20000-20100", "SIPGW_TRUNK_HOST": HOST, "SIPGW_TRUNK_PORT": str(SBC_PORT),
           "SIPGW_TRUNK_DOMAIN": "sbc.sim", "SIPGW_TRUNK_ALLOW_IPS": HOST, "SIPGW_USERNAME": TRUNK_USER,
           "SIPGW_PASSWORD": TRUNK_PASS, "SIPGW_ENGINE_URL": f"http://{HOST}:{ENGINE_PORT}",
           "SIP_GATEWAY_SECRET": GW_SECRET, "SIPGW_CONTROL_HOST": HOST, "SIPGW_CONTROL_PORT": str(GW_CONTROL),
           "SIPGW_OPTIONS_INTERVAL": "5", "SIPGW_CODECS": "PCMA,PCMU", "SIPGW_NUMBER_STYLE": "e164"}
    # The gateway runs as its own process, as on the VM.
    gateway = subprocess.Popen(  # noqa: ASYNC220 - started once, before any call
        [sys.executable, "-m", "call_engine.sip.gateway"], env=env, stdout=gw_log, stderr=subprocess.STDOUT
    )

    sbc = OperatorSBC(HOST, SBC_PORT, (HOST, GW_SIP), username=TRUNK_USER, password=TRUNK_PASS)
    await sbc.start()
    pcm = speech(out)
    report: dict[str, Any] = {"caller_speech_seconds": round(len(pcm) / 16000, 2), "scenarios": {}}
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}{(': ' + detail) if detail else ''}", flush=True)

    try:
        async with httpx.AsyncClient(timeout=5) as http:
            for _ in range(50):
                try:
                    if (await http.get(f"http://{HOST}:{GW_CONTROL}/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.2)
            await asyncio.sleep(1.0)
            check("gateway pinged the SBC (OPTIONS keepalive)", sbc.options_seen > 0, f"{sbc.options_seen} OPTIONS")

            # 1. incoming call to a DID
            print("\n== 1. incoming call: Request-URI = To = clinic DID (A-law) ==", flush=True)
            c1 = await sbc.call_in(request_uri="+" + CLINIC_DID, to="+" + CLINIC_DID, caller=CALLER[1:],
                                   pcm=pcm, speak_after=3.5, hold=11.0, diversion=BUSINESS_MOBILE[1:])
            await app.state.drain_events()
            await asyncio.sleep(0.5)
            await app.state.drain_events()
            a1 = analyse(c1.rx_pcm)
            write_wav(out / "1_caller_heard.wav", c1.rx_pcm)
            ev1 = fake.events.get("be-call-1", [])
            ended1 = next((e for e in ev1 if e["type"] == "ended"), {})
            reg1 = fake.registered[0] if fake.registered else {}
            report["scenarios"]["inbound_did"] = {"ladder": c1.ladder, "audio_back": a1, "codec": c1.codec,
                                                 "rtp_sent": c1.tx_packets, "rtp_received": c1.rx_packets,
                                                 "registered": reg1, "events": ev1}
            check("SIP ladder INVITE/100/180/200/ACK/BYE/200", _ladder_ok(c1.ladder, caller=True), " | ".join(_short(c1.ladder)))
            check("chosen line = clinic (by DID)", reg1.get("agent_id") == "agent-clinic" and reg1.get("to_number") == "+" + CLINIC_DID,
                  f"registered {reg1.get('agent_id')} to {reg1.get('to_number')}, forwarded_from {reg1.get('forwarded_from')}")
            check("agent audio reached the caller in G.711 (clinic tone 440 Hz)",
                  abs(a1["peak_hz"] - 440) < 15 and a1["voiced_seconds"] > 2, f"{a1} codec {c1.codec}")
            turns1 = [e for e in ev1 if e["type"] == "turn"]
            check("caller audio reached the pipeline (STT turn, then agent reply)",
                  any(t["role"] == "caller" for t in turns1) and sum(t["role"] == "agent" for t in turns1) >= 2,
                  f"{len(turns1)} turns: " + " / ".join(f"{t['role']}: {t['text'][:40]}" for t in turns1))
            check("ended reported with duration for billing",
                  ended1.get("billed_phone_seconds") == 60 and ended1.get("carrier") == "sip",
                  f"billed_phone_seconds={ended1.get('billed_phone_seconds')} cause={ended1.get('hangup_cause')} cost={ended1.get('cost_inr')}")

            # 2. pilot number in the Request-URI, DID in To, forwarded from the business's mobile
            print("\n== 2. incoming call: pilot in Request-URI, realty DID in To, Diversion from the business mobile ==", flush=True)
            c2 = await sbc.call_in(request_uri=PILOT, to=REALTY_DID, caller=CALLER[1:], pcm=pcm,
                                   speak_after=3.5, hold=9.0, diversion=BUSINESS_MOBILE[1:], offer=["PCMU", "PCMA"])
            await asyncio.sleep(0.5)
            await app.state.drain_events()
            a2 = analyse(c2.rx_pcm)
            write_wav(out / "2_caller_heard.wav", c2.rx_pcm)
            reg2 = fake.registered[1] if len(fake.registered) > 1 else {}
            report["scenarios"]["inbound_pilot"] = {"ladder": c2.ladder, "audio_back": a2, "codec": c2.codec,
                                                   "registered": reg2, "lookups": list(fake.lookups)}
            check("chosen line = realty (DID in To, pilot skipped)", reg2.get("agent_id") == "agent-realty",
                  f"lookups {fake.lookups[-3:]}, registered {reg2.get('agent_id')} to {reg2.get('to_number')}")
            check("agent audio = realty tone 660 Hz, gateway kept our codec preference (PCMA)",
                  abs(a2["peak_hz"] - 660) < 15 and c2.codec == "PCMA", f"{a2} codec {c2.codec}")

            # 3. unknown DID
            print("\n== 3. incoming call to a DID no line owns ==", flush=True)
            n_reg = len(fake.registered)
            c3 = await sbc.call_in(request_uri=UNKNOWN_DID, to=UNKNOWN_DID, caller=CALLER[1:], pcm=pcm,
                                   speak_after=1, hold=2)
            report["scenarios"]["unknown_did"] = {"ladder": c3.ladder, "final": c3.final_status}
            check("unknown DID refused unanswered (404, no 200, nothing registered)",
                  c3.final_status == 404 and c3.answered_at is None and len(fake.registered) == n_reg,
                  " | ".join(_short(c3.ladder)))

            # 4. outgoing call
            print("\n== 4. outgoing call through the trunk (407 digest, mu-law) ==", flush=True)
            admin = {"X-Call-Engine-Secret": SECRET}
            body = {"to": CALLEE, "agent_id": "agent-realty", "carrier": "sip"}
            real_window = server.within_call_window
            server.within_call_window = lambda now=None: False  # type: ignore[assignment]
            r_night = await http.post(f"http://{HOST}:{ENGINE_PORT}/calls", json=body, headers=admin)
            server.within_call_window = lambda now=None: True  # type: ignore[assignment]
            r_bad = await http.post(f"http://{HOST}:{ENGINE_PORT}/calls", json={**body, "to": "+14155550100"}, headers=admin)
            r_cid = await http.post(f"http://{HOST}:{ENGINE_PORT}/calls",
                                    json={"to": CALLEE, "agent": {"business": "X", "language": "en", "instructions": "x"},
                                          "carrier": "sip", "from_number": "+918099999999"}, headers=admin)
            check("TRAI window, Indian-number and caller-ID checks refuse before dialling",
                  r_night.status_code == 409 and r_bad.status_code == 422 and r_cid.status_code == 422
                  and not any(c.role == "callee" for c in sbc.calls.values()),
                  f"night {r_night.status_code}, +1 number {r_bad.status_code}, foreign caller ID {r_cid.status_code}")
            sbc.answer_with = lambda call: ("PCMU", pcm, 10.0) if call.request_uri_user != PERSON else ("PCMU", simulator.tone(PERSON_TONE, 6), 15.0)
            r = await http.post(f"http://{HOST}:{ENGINE_PORT}/calls", json=body, headers=admin)
            server.within_call_window = real_window  # type: ignore[assignment]
            out_id = r.json().get("call_id") if r.status_code == 202 else None
            check("POST /calls carrier=sip accepted", r.status_code == 202, f"{r.status_code} {r.text[:120]}")
            c4 = await asyncio.wait_for(sbc.incoming.get(), 40)
            await asyncio.sleep(0.5)
            await app.state.drain_events()
            a4 = analyse(c4.rx_pcm)
            write_wav(out / "4_callee_heard.wav", c4.rx_pcm)
            ev4 = fake.events.get(str(out_id), [])
            ended4 = next((e for e in ev4 if e["type"] == "ended"), {})
            report["scenarios"]["outbound"] = {"ladder": c4.ladder, "audio_back": a4, "codec": c4.codec,
                                              "request_uri_user": c4.request_uri_user, "from_user": c4.from_user,
                                              "events": ev4}
            check("outgoing ladder INVITE/407/ACK/INVITE(auth)/100/180/200/ACK/BYE/200",
                  c4.auth_checked and _ladder_ok(c4.ladder, caller=False), " | ".join(_short(c4.ladder)))
            check("caller ID = the realty DID the backend named, callee in E.164",
                  c4.from_user == "+" + REALTY_DID and c4.request_uri_user == CALLEE, f"From {c4.from_user}, R-URI {c4.request_uri_user}")
            turns4 = [e for e in ev4 if e["type"] == "turn"]
            check("audio both ways in mu-law (realty tone back, caller speech heard)",
                  abs(a4["peak_hz"] - 660) < 15 and c4.codec == "PCMU" and any(t["role"] == "caller" for t in turns4),
                  f"{a4}, {len(turns4)} turns")
            check("ended reported with duration", (ended4.get("billed_phone_seconds") or 0) >= 60,
                  f"billed {ended4.get('billed_phone_seconds')} cause {ended4.get('hangup_cause')}")

            # 5. handover to a person: first the person is busy, then they answer
            print("\n== 5. handover: busy person first (agent stays on), then bridged through the trunk ==", flush=True)
            busy = {"on": True}
            sbc.answer_with = lambda call: (
                ("BUSY", b"", 0.0) if busy["on"] else ("PCMU", simulator.tone(PERSON_TONE, 6), 15.0)
            ) if call.request_uri_user == PERSON else ("PCMU", pcm, 10.0)
            task = asyncio.create_task(sbc.call_in(request_uri="+" + CLINIC_DID, to="+" + CLINIC_DID, caller=CALLER[1:],
                                                   pcm=pcm, speak_after=20.0, hold=28.0))
            live = await wait_for(lambda: any(r.status == "in_progress" and r.carrier == "sip" and r.direction == "inbound"
                                              for r in app.state.calls.values()), 10)
            rec5 = next(r for r in app.state.calls.values()
                        if r.status == "in_progress" and r.carrier == "sip" and r.direction == "inbound") if live else None
            assert rec5 is not None
            transfer_url = f"http://{HOST}:{ENGINE_PORT}/calls/{rec5.call_id}/transfer"
            await asyncio.sleep(4.0)
            r5a = await http.post(transfer_url, json={"reason": "asked for a person"}, headers=admin)
            busy_leg = await asyncio.wait_for(sbc.incoming.get(), 15)
            await wait_for(lambda: (rec5.transfer or {}).get("status") == "not_connected", 10)
            first = dict(rec5.transfer or {})
            await asyncio.sleep(4.0)
            check("person busy (486): agent stays on the line and says so",
                  r5a.status_code == 202 and busy_leg.final_status == 486 and first.get("dial_status") == "busy"
                  and rec5.status == "in_progress"
                  and any("could not connect" in t["text"] for t in rec5.transcript if t["role"] == "agent"),
                  f"transfer {first.get('status')}/{first.get('dial_status')}, call {rec5.status}")
            busy["on"] = False
            t_req = time.monotonic()
            r5 = await http.post(transfer_url, json={"reason": "asked again"}, headers=admin)
            c5 = await task
            person = await asyncio.wait_for(sbc.incoming.get(), 15)
            await asyncio.sleep(0.5)
            await app.state.drain_events()
            bridge_at = (person.answered_at or t_req) - (c5.answered_at or 0)
            after = analyse(seconds_between(c5.rx_pcm, bridge_at + 0.5, bridge_at + 5.0))
            write_wav(out / "5_caller_heard.wav", c5.rx_pcm)
            write_wav(out / "5_person_heard.wav", person.rx_pcm)
            pa = analyse(person.rx_pcm)
            ev5 = fake.events.get(rec5.call_id, [])
            trs = [e for e in ev5 if e["type"] == "transfer"]
            ended5 = next((e for e in ev5 if e["type"] == "ended"), {})
            report["scenarios"]["handover"] = {"caller_ladder": c5.ladder, "busy_ladder": busy_leg.ladder,
                                              "person_ladder": person.ladder, "caller_heard_after_bridge": after,
                                              "person_heard": pa, "events": ev5, "status": rec5.status}
            check("second handover: person leg dialled from the clinic DID, person codec follows the caller leg",
                  r5.status_code == 202 and person.from_user == "+" + CLINIC_DID and person.request_uri_user == PERSON
                  and person.codec == c5.codec,
                  f"{r5.status_code}, person From {person.from_user} R-URI {person.request_uri_user} codec {person.codec}")
            check("bridged: caller hears the person (1 kHz), person hears the caller's speech",
                  abs(after["peak_hz"] - PERSON_TONE) < 20 and pa["voiced_seconds"] > 1, f"caller after bridge {after}; person {pa}")
            check("transfer events busy then connected; caller BYE ends the person leg; both legs billed",
                  [e.get("result") for e in trs] == ["busy", "connected"] and person.bye_from == "gateway"
                  and rec5.status == "transferred" and (ended5.get("billed_phone_seconds") or 0) >= 120,
                  f"transfers {[e.get('result') for e in trs]}, status {rec5.status}, person BYE from {person.bye_from}, "
                  f"billed {ended5.get('billed_phone_seconds')}")
    finally:
        gateway.send_signal(2)
        try:
            gateway.wait(5)
        except subprocess.TimeoutExpired:
            gateway.kill()
        gw_log.close()
        engine.should_exit = True
        await asyncio.wait_for(engine_task, 10)
    report["results"] = [{"check": n, "ok": ok, "detail": d} for n, ok, d in results]
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} checks passed. Report, WAVs and gateway.log in {out}", flush=True)
    return 0 if passed == len(results) else 1


def _short(ladder: list[str]) -> list[str]:
    out = []
    for line in ladder:
        who, _, what = line.partition("  ")
        word = what.split(" (call")[0]
        if word.split(" ")[0] in ("INVITE", "ACK", "BYE", "CANCEL"):
            word = word.split(" ")[0]
        out.append(f"{'>' if who.startswith('SBC') else '<'}{word}")
    return out


def _ladder_ok(ladder: list[str], caller: bool) -> bool:
    words = " ".join(_short(ladder))
    if caller:
        need = [">INVITE", "<100 Trying", "<180 Ringing", "<200 OK", ">ACK", "BYE", "200 OK"]
    else:
        need = ["<INVITE", ">407", "<ACK", "<INVITE", ">100 Trying", ">180 Ringing", ">200 OK", "<ACK", "BYE", "200 OK"]
    pos = 0
    for n in need:
        i = words.find(n, pos)
        if i < 0:
            return False
        pos = i + len(n)
    return True


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", default="/tmp/sip-e2e")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    for noisy in ("httpx", "uvicorn", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    raise SystemExit(asyncio.run(main(Path(args.out))))


if __name__ == "__main__":
    cli()
