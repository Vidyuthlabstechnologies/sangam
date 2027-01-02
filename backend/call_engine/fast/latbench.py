"""Latency benchmark: what a caller hears, measured the way public benchmarks do.

The public phone benchmark (openbenchmarks.com voice-agent-latency) times each
turn from the moment the caller's speech ends to the first audible sound of the
reply, on one clock, from the call recording. This does the same against our
engine, through the same Plivo media-stream socket a real call uses, with real
Sarvam hearing, thinking and speaking. Only the phone network is missing; its
share is reported separately (it is not ours to tune).

It also counts the caller being cut off: some caller lines have a pause in the
middle ("haan... kal aa sakta hoon"), and the agent starting to talk inside
that pause is a cut-off, which is what a faster endpointer risks.

    cd backend
    SARVAM_API_KEY=... python -m call_engine.fast.latbench --calls 3 --out /tmp/lat

Each call spends roughly Rs 1.5 of Sarvam usage. Caller audio is made once
with Bulbul and cached under --cache.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import statistics
import time
from pathlib import Path

import uvicorn
import websockets

from call_engine import plivo, server
from call_engine.agent import AgentConfig
from call_engine.costs import Rates, price
from call_engine.fast import latency
from call_engine.simulate_call import DEFAULT_AGENT, FRAME, SILENCE, SR, tts_mulaw

# One caller line, or several pieces said with a pause between them.
SCRIPT: list[list[str] | str] = [
    "Haan, boliye.",
    ["Haan", "main plot ke baare mein soch raha tha."],
    "Kitne ka hai plot?",
    ["Achha", "aur loan milega kya?"],
    "Site visit kab ho sakti hai?",
    ["Kal shaam ko", "paanch baje theek rahega."],
    "Mera naam Ramesh hai.",
    "Haan, theek hai. Dhanyavaad.",
]
MID_PAUSE_S = 0.7  # pause inside a line; the agent must not start talking here
VOICED = 400  # mean |pcm| of a 20 ms frame above which it counts as speech


def _pcm(ulaw: bytes) -> bytes:
    from pipecat.audio import g711

    return g711.ulaw_to_pcm(ulaw)


def voiced_frames(ulaw: bytes) -> list[bool]:
    import array

    pcm = array.array("h", _pcm(ulaw))
    out = []
    for i in range(0, len(pcm), FRAME):
        f = pcm[i : i + FRAME]
        out.append(bool(f) and sum(abs(x) for x in f) / len(f) > VOICED)
    return out


async def caller_clip(api_key: str, line: list[str] | str, lang: str, cache: Path) -> bytes:
    pieces = [line] if isinstance(line, str) else line
    out = b""
    for i, text in enumerate(pieces):
        key = hashlib.sha1(f"{lang}|{text}".encode()).hexdigest()[:16]
        f = cache / f"{key}.ulaw"
        if not f.exists():
            f.write_bytes(await tts_mulaw(api_key, text, lang))
        audio = _trim(f.read_bytes())
        if i:
            out += SILENCE * int(MID_PAUSE_S * SR / FRAME)
        out += audio
    return out + SILENCE * 2


def _trim(ulaw: bytes) -> bytes:
    """Cut the TTS clip's leading and trailing silence, so speech end is the clip end."""
    v = voiced_frames(ulaw)
    if not any(v):
        return ulaw
    first = v.index(True)
    last = len(v) - 1 - v[::-1].index(True)
    return ulaw[max(0, first - 2) * FRAME : (last + 1) * FRAME]


class Line:
    """The phone network's side: sends caller audio in real time, plays agent audio."""

    def __init__(self, ws):
        self.ws = ws
        self.play_until = 0.0
        # (time it starts playing to the caller, voiced?) per 20 ms of agent audio
        self.played: list[tuple[float, bool]] = []

    async def receive(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if msg.get("event") == "playAudio":
                payload = base64.b64decode(msg["media"]["payload"])
                now = time.monotonic()
                start = max(now, self.play_until)
                for j, v in enumerate(voiced_frames(payload)):
                    self.played.append((start + j * FRAME / SR, v))
                self.play_until = start + len(payload) / SR
            elif msg.get("event") == "clearAudio":
                now = time.monotonic()
                self.played = [p for p in self.played if p[0] <= now]
                self.play_until = now

    async def send(self, ulaw: bytes) -> float:
        """Send in real time; returns when the last voiced frame went out."""
        v = voiced_frames(ulaw)
        last_voiced_at = time.monotonic()
        t0 = time.monotonic()
        for k, i in enumerate(range(0, len(ulaw), FRAME)):
            chunk = ulaw[i : i + FRAME].ljust(FRAME, b"\xff")
            await self.ws.send(json.dumps({"event": "media", "media": {"payload": base64.b64encode(chunk).decode()}}))
            if k < len(v) and v[k]:
                last_voiced_at = time.monotonic()
            # pace on the clock, not on sleeps, so the line doesn't drift
            await asyncio.sleep(max(0.0, t0 + (k + 1) * FRAME / SR - time.monotonic()))
        return last_voiced_at

    async def silence(self, seconds: float) -> None:
        await self.send(SILENCE * max(1, int(seconds * SR / FRAME)))

    def first_voiced_after(self, t: float) -> float | None:
        for at, v in self.played:
            if v and at >= t:
                return at
        return None

    async def wait_reply(self, after: float, timeout: float = 12.0) -> float | None:
        """Keep the line open until the agent has spoken and gone quiet."""
        end = time.monotonic() + timeout
        while time.monotonic() < end and self.first_voiced_after(after) is None:
            await self.silence(0.06)
        first = self.first_voiced_after(after)
        if first is None:
            return None
        while time.monotonic() < max(self.play_until, first) + 0.8:
            await self.silence(0.1)
        return first


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 3)


async def one_call(app, settings, agent: AgentConfig, n: int, clips: list[bytes]) -> dict:
    rec = server.CallRecord(call_id=f"bench{n}", to="+910000000000", agent=agent)
    app.state.calls[rec.call_id] = rec
    url = plivo.ws_url(settings.public_url, rec.call_id, settings.secret)
    turns = []
    async with websockets.connect(url) as ws:
        line = Line(ws)
        rx = asyncio.create_task(line.receive())
        connected = time.monotonic()
        await ws.send(json.dumps({"event": "start", "start": {"streamId": f"s{n}", "callId": f"c{n}", "accountId": "b"}}))
        first = await line.wait_reply(connected, timeout=20)
        turns.append({"turn": 0, "kind": "greeting", "first_sound_s": round(first - connected, 3) if first else None})
        for i, (text, clip) in enumerate(zip(SCRIPT, clips), start=1):
            began = time.monotonic()
            spoke_until = await line.send(clip)
            over = line.first_voiced_after(began)
            cut = over is not None and over < spoke_until
            first = await line.wait_reply(spoke_until)
            turns.append({
                "turn": i,
                "caller_quiet_unix": round(time.time() - (time.monotonic() - spoke_until), 3),
                "first_sound_unix": round(time.time() - (time.monotonic() - first), 3) if first else None,
                "kind": "reply",
                "paused_line": not isinstance(text, str),
                "cut_off_caller": cut,
                "ttfab_s": round(first - spoke_until, 3) if first and not cut else None,
            })
        await line.silence(0.5)
        rx.cancel()
    for _ in range(100):
        if rec.status == "completed":
            break
        await asyncio.sleep(0.1)
    return {
        "turns": turns,
        "engine": latency.for_label(f"call {rec.call_id}") or latency.for_label(f"call c{n}"),
        "usage": rec.usage.__dict__,
        "cost_inr": price(rec.usage, Rates.from_env()).as_dict(),
        "transcript": rec.transcript,
    }


def report(calls: list[dict]) -> dict:
    replies = [t for c in calls for t in c["turns"] if t["kind"] == "reply"]
    ttfab = [t["ttfab_s"] for t in replies if t["ttfab_s"] is not None]
    greet = [t["first_sound_s"] for c in calls for t in c["turns"] if t["kind"] == "greeting" and t["first_sound_s"]]
    paused = [t for t in replies if t["paused_line"]]
    eng = [e for c in calls for e in c["engine"] if e["kind"] == "reply"]
    parts: dict[str, list[float]] = {}
    for e in eng:
        for k, v in e["parts"].items():
            parts.setdefault(k, []).append(v)
    costs = [c["cost_inr"] for c in calls]
    return {
        "reply_turns": len(replies),
        "ttfab_median_s": pct(ttfab, 0.5),
        "ttfab_p95_s": pct(ttfab, 0.95),
        "ttfab_mean_s": round(statistics.mean(ttfab), 3) if ttfab else None,
        "no_reply": sum(1 for t in replies if t["ttfab_s"] is None and not t["cut_off_caller"]),
        "cut_off_on_paused_lines": f"{sum(t['cut_off_caller'] for t in paused)}/{len(paused)}",
        "cut_off_all": f"{sum(t['cut_off_caller'] for t in replies)}/{len(replies)}",
        "greeting_first_sound_median_s": pct(greet, 0.5),
        "engine_parts_median_s": {k: pct(v, 0.5) for k, v in sorted(parts.items())},
        "cost_per_call_inr": costs,
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", type=int, default=3)
    ap.add_argument("--out", default="/tmp/latbench")
    ap.add_argument("--cache", default="/tmp/latbench_cache")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--voice", default="kavya_hi_conversational")
    args = ap.parse_args()
    out, cache = Path(args.out), Path(args.cache)
    out.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)

    settings = server.Settings.from_env()
    if not settings.sarvam_api_key:
        raise SystemExit("set SARVAM_API_KEY")
    settings.secret = settings.secret or "local-bench"
    settings.plivo_auth_id = settings.plivo_auth_id or "BENCH"
    settings.plivo_auth_token = settings.plivo_auth_token or "BENCH"
    settings.public_url = f"http://127.0.0.1:{args.port}"
    app = server.create_app(settings)
    agent = DEFAULT_AGENT.model_copy(update={"voice": args.voice})
    clips = [await caller_clip(settings.sarvam_api_key, s, agent.locale, cache) for s in SCRIPT]

    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning"))
    srv_task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.05)
    calls = []
    for n in range(args.calls):
        calls.append(await one_call(app, settings, agent, n, clips))
    summary = report(calls)
    (out / "calls.json").write_text(json.dumps(calls, indent=2, ensure_ascii=False))
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    # One line, so a Cloud Run job's log holds the whole result (deploy/cloudrun/run-latbench.ps1).
    print("LATBENCH_SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
    srv.should_exit = True
    await srv_task


if __name__ == "__main__":
    asyncio.run(main())
