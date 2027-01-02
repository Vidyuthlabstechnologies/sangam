"""Hold a real conversation with the call engine, without a phone line.

Starts the engine locally, connects to its Plivo media-stream socket the way
Plivo does, and plays a caller whose lines are spoken by Sarvam TTS. Hearing,
thinking and speaking are the real Sarvam services, so this spends a few
rupees of Sarvam credit and measures what a real call would: latency per
turn, transcript and cost.

    cd backend
    SARVAM_API_KEY=... python -m call_engine.simulate_call --out /tmp/sim

Writes agent.wav (what the agent said) and report.json to --out.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
import wave
from pathlib import Path

import httpx
import uvicorn
import websockets

from call_engine import plivo, server
from call_engine.agent import AgentConfig
from call_engine.costs import Rates, price

SR = 8000  # phone audio: 8 kHz mu-law, 1 byte per sample
FRAME = 160  # 20 ms
SILENCE = b"\xff" * FRAME  # mu-law silence

DEFAULT_AGENT = AgentConfig(
    business="Green Acres Plots",
    language="hi",
    instructions=(
        "You are calling people who asked about residential plots near Hyderabad. "
        "Find out if they want a free site visit, and if yes, agree a day and time. "
        "Plots start at 25 lakh rupees. Site visits run every day from 10 am to 6 pm."
    ),
    first_line=None,
    voice=None,
    max_call_seconds=150,
)
DEFAULT_CALLER = [
    "Haan, boliye. Main plot ke baare mein soch raha tha.",
    "Theek hai, kal shaam ko paanch baje aa sakta hoon kya?",
    "Haan, theek hai. Dhanyavaad.",
]


async def tts_mulaw(api_key: str, text: str, lang: str) -> bytes:
    from pipecat.audio import g711

    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            "https://api.sarvam.ai/text-to-speech",
            headers={"api-subscription-key": api_key},
            json={
                "text": text,
                "target_language_code": lang,
                "model": "bulbul:v3",
                "speaker": "rahul",
                "speech_sample_rate": SR,
            },
        )
        r.raise_for_status()
    wav_bytes = base64.b64decode(r.json()["audios"][0])
    tmp = Path("/tmp/_sim_caller.wav")
    tmp.write_bytes(wav_bytes)
    with wave.open(str(tmp)) as w:
        assert w.getframerate() == SR and w.getsampwidth() == 2, "expected 8 kHz 16-bit"
        pcm = w.readframes(w.getnframes())
    return g711.pcm_to_ulaw(pcm)


class FakePlivo:
    """Plays the phone network's side of a media stream."""

    def __init__(self, ws):
        self.ws = ws
        self.agent_audio = bytearray()
        self.chunks: list[tuple[float, int]] = []  # (arrival time, bytes)
        self.agent_busy_until = 0.0

    async def receive(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if msg.get("event") == "playAudio":
                payload = base64.b64decode(msg["media"]["payload"])
                now = time.monotonic()
                self.chunks.append((now, len(payload)))
                self.agent_audio += payload
                start = max(now, self.agent_busy_until)
                self.agent_busy_until = start + len(payload) / SR
            elif msg.get("event") == "clearAudio":
                self.agent_busy_until = time.monotonic()

    async def send(self, ulaw: bytes) -> None:
        for i in range(0, len(ulaw), FRAME):
            chunk = ulaw[i : i + FRAME].ljust(FRAME, b"\xff")
            await self.ws.send(
                json.dumps({"event": "media", "media": {"payload": base64.b64encode(chunk).decode()}})
            )
            await asyncio.sleep(FRAME / SR)

    async def silence(self, seconds: float) -> None:
        await self.send(SILENCE * int(seconds * SR / FRAME))

    async def wait_for_agent(self, timeout: float = 15.0) -> float | None:
        """Send silence until the agent starts and finishes a turn. Returns when it started."""
        sent_at = time.monotonic()
        seen = len(self.chunks)
        while time.monotonic() - sent_at < timeout and len(self.chunks) == seen:
            await self.silence(0.1)
        if len(self.chunks) == seen:
            return None
        first = self.chunks[seen][0]
        while time.monotonic() < self.agent_busy_until + 0.6:
            await self.silence(0.1)
        return first


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/sim_call")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--voice", default=None, help="Bulbul v4 Flash voice, e.g. kavya_hi_conversational")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    settings = server.Settings.from_env()
    if not settings.sarvam_api_key:
        raise SystemExit("set SARVAM_API_KEY")
    settings.secret = settings.secret or "local-simulation"
    # No phone line is used; the serializer only needs these to be non-empty.
    settings.plivo_auth_id = settings.plivo_auth_id or "SIMULATION"
    settings.plivo_auth_token = settings.plivo_auth_token or "SIMULATION"
    settings.public_url = f"http://127.0.0.1:{args.port}"
    app = server.create_app(settings)
    agent = DEFAULT_AGENT.model_copy(update={"voice": args.voice})
    rec = server.CallRecord(call_id="sim", to="+910000000000", agent=agent)
    app.state.calls[rec.call_id] = rec

    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning"))
    srv_task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.05)

    caller_audio = [await tts_mulaw(settings.sarvam_api_key, t, DEFAULT_AGENT.locale) for t in DEFAULT_CALLER]
    url = plivo.ws_url(settings.public_url, rec.call_id, settings.secret)
    turns = []
    async with websockets.connect(url) as ws:
        fake = FakePlivo(ws)
        rx = asyncio.create_task(fake.receive())
        await ws.send(json.dumps({
            "event": "start",
            "start": {"streamId": "sim-stream", "callId": "sim-call", "accountId": "sim"},
        }))
        connected = time.monotonic()
        first = await fake.wait_for_agent(timeout=20)
        turns.append({"turn": "opening", "first_audio_after_s": round(first - connected, 2) if first else None})
        for text, audio in zip(DEFAULT_CALLER, caller_audio):
            await fake.send(audio)
            done_speaking = time.monotonic()
            first = await fake.wait_for_agent()
            turns.append({
                "caller": text,
                "agent_first_audio_after_caller_stopped_s": round(first - done_speaking, 2) if first else None,
            })
        await fake.silence(1.0)
        rx.cancel()
    for _ in range(100):  # let the pipeline finish and record usage
        if rec.status == "completed":
            break
        await asyncio.sleep(0.1)

    from pipecat.audio import g711

    with wave.open(str(out / "agent.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(g711.ulaw_to_pcm(bytes(fake.agent_audio)))

    cost = price(rec.usage, Rates.from_env())
    report = {
        "voice": f"{agent.tts_model} / {agent.tts_voice}",
        "turns": turns,
        "transcript": rec.transcript,
        "usage": rec.usage.__dict__,
        "cost_inr": cost.as_dict(),
        "note": "Phone cost is what Plivo would bill for this length; no phone line was used.",
    }
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    srv.should_exit = True
    await srv_task


if __name__ == "__main__":
    asyncio.run(main())
