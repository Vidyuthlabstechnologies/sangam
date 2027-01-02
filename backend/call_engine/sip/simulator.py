"""A local stand-in for an operator's SBC, to prove the SIP path without a trunk.

It plays both of an operator's roles toward the gateway:

- an incoming call: INVITE to a DID (optionally with the pilot number in the
  Request-URI, the DID in To, a Diversion header for a forwarded call), ACK
  the 200, send G.711 RTP from a speech recording, record what comes back,
  then BYE;
- the far end of an outgoing call: challenge the INVITE with 407 (a
  registering trunk), check the digest, 100 / 180 / 200 with SDP, ACK, media
  both ways, then BYE (or answer the gateway's BYE).

Everything stays on loopback. Numbers used here are made up and never leave
this machine. The ladder of every message sent and received is kept per call
(`SimCall.ladder`) for the end-to-end report.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from call_engine.sip import digest, rtp, sdp
from call_engine.sip.message import (
    SipMessage,
    new_branch,
    new_call_id,
    new_tag,
    parse,
    parse_name_addr,
    response,
    uri_user,
)

log = logging.getLogger("sbc-sim")
SR = 8000


def _alaw(pcm: bytes) -> bytes:
    from pipecat.audio import g711

    return g711.pcm_to_alaw(pcm)


def _ulaw(pcm: bytes) -> bytes:
    from pipecat.audio import g711

    return g711.pcm_to_ulaw(pcm)


def _decode(codec: str, data: bytes) -> bytes:
    from pipecat.audio import g711

    return g711.alaw_to_pcm(data) if codec == "PCMA" else g711.ulaw_to_pcm(data)


def tone(freq: float, seconds: float, amp: float = 0.3) -> bytes:
    t = np.arange(int(SR * seconds)) / SR
    return (np.sin(2 * np.pi * freq * t) * amp * 32767).astype(np.int16).tobytes()


@dataclass
class SimCall:
    role: str  # "caller" (we call in) or "callee" (the gateway called us)
    call_id: str
    codec: str = ""
    pt: int = 8
    ladder: list[str] = field(default_factory=list)
    responses: asyncio.Queue = field(default_factory=asyncio.Queue)
    requests: asyncio.Queue = field(default_factory=asyncio.Queue)
    rx_pcm: bytearray = field(default_factory=bytearray)
    rx_times: list[float] = field(default_factory=list)
    rx_packets: int = 0
    tx_packets: int = 0
    final_status: int | None = None
    answered_at: float | None = None
    ended_at: float | None = None
    bye_from: str | None = None
    invite: SipMessage | None = None
    from_user: str = ""
    to_user: str = ""
    request_uri_user: str = ""
    auth_checked: bool = False
    bye_received: asyncio.Event = field(default_factory=asyncio.Event)


class _Rtp(asyncio.DatagramProtocol):
    def __init__(self, call: SimCall):
        self.call = call
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        pkt = rtp.parse(data)
        if pkt is None or pkt.payload_type != self.call.pt:
            return
        self.call.rx_packets += 1
        self.call.rx_pcm.extend(_decode(self.call.codec, pkt.payload))
        self.call.rx_times.append(time.monotonic())


class OperatorSBC(asyncio.DatagramProtocol):
    """The SBC: listens on `port`, talks to the gateway at `gateway`."""

    def __init__(self, host: str, port: int, gateway: tuple[str, int], *, realm: str = "sbc.sim",
                 username: str = "", password: str = "", rtp_base: int = 31000):
        self.host, self.port, self.gateway = host, port, gateway
        self.realm, self.username, self.password = realm, username, password
        self.transport: asyncio.DatagramTransport | None = None
        self.calls: dict[str, SimCall] = {}
        self._rtp_port = rtp_base
        self._nonce = secrets.token_hex(8)
        # How we answer the gateway's INVITEs: request-URI user -> (codec, audio to send).
        self.answer_with: Callable[[SimCall], tuple[str, bytes, float]] | None = None
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.options_seen = 0
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: self, local_addr=(self.host, self.port))

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def send(self, call: SimCall | None, msg: SipMessage) -> None:
        assert self.transport is not None
        self.transport.sendto(msg.to_bytes(), self.gateway)
        if call is not None:
            call.ladder.append(f"SBC -> GW  {msg.start if msg.is_request else msg.summary()}")

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not data.strip():
            return
        msg = parse(data)
        call = self.calls.get(msg.call_id)
        if msg.is_request and msg.method == "OPTIONS":
            self.options_seen += 1
            self.send(None, response(msg, 200))
            return
        if call is not None:
            call.ladder.append(f"GW -> SBC  {msg.start if msg.is_request else msg.summary()}")
        if not msg.is_request:
            if call is not None:
                call.responses.put_nowait(msg)
            return
        if msg.method == "INVITE" and call is None:
            call = SimCall(role="callee", call_id=msg.call_id)
            call.ladder.append(f"GW -> SBC  {msg.start}")
            self.calls[msg.call_id] = call
            self._spawn(self._answer(call, msg))
        elif msg.method in ("INVITE", "ACK") and call is not None:
            call.requests.put_nowait(msg)
        elif msg.method == "BYE" and call is not None:
            self.send(call, response(msg, 200))
            call.bye_from = call.bye_from or "gateway"
            call.ended_at = call.ended_at or time.monotonic()
            call.bye_received.set()
        elif msg.method == "CANCEL" and call is not None:
            self.send(call, response(msg, 200))
            if call.invite is not None:
                self.send(call, response(call.invite, 487, to_tag="sim"))
            call.bye_received.set()

    async def _open_rtp(self, call: SimCall) -> tuple[_Rtp, int]:
        port = self._rtp_port
        self._rtp_port += 2
        loop = asyncio.get_running_loop()
        proto = _Rtp(call)
        await loop.create_datagram_endpoint(lambda: proto, local_addr=(self.host, port))
        return proto, port

    async def _stream(self, call: SimCall, proto: _Rtp, remote: tuple[str, int], pcm: bytes,
                      start_after: float, stop: asyncio.Event) -> None:
        """Send `pcm` as 20 ms G.711 packets after `start_after` s, silence before and after."""
        enc = _alaw if call.codec == "PCMA" else _ulaw
        payload = enc(pcm)
        silence = bytes([rtp.SILENCE[call.codec]]) * rtp.FRAME_BYTES
        seq, ts, ssrc = 1, 0, secrets.randbits(32)
        loop = asyncio.get_running_loop()
        t0, n = loop.time(), 0
        offset = 0
        lead = int(start_after / rtp.FRAME_SECONDS)
        while not stop.is_set():
            n += 1
            await asyncio.sleep(max(0.0, t0 + n * rtp.FRAME_SECONDS - loop.time()))
            if n > lead and offset < len(payload):
                frame = payload[offset : offset + rtp.FRAME_BYTES].ljust(rtp.FRAME_BYTES, silence[:1])
                offset += rtp.FRAME_BYTES
            else:
                frame = silence
            assert proto.transport is not None
            proto.transport.sendto(rtp.build(call.pt, seq, ts, ssrc, frame), remote)
            call.tx_packets += 1
            seq += 1
            ts += rtp.FRAME_BYTES

    # ---- we call in --------------------------------------------------------------------

    async def call_in(self, *, request_uri: str, to: str, caller: str, pcm: bytes,
                      speak_after: float, hold: float, diversion: str | None = None,
                      offer: list[str] | None = None) -> SimCall:
        """An incoming call to the gateway; hangs up after `hold` s of answered time."""
        call = SimCall(role="caller", call_id=new_call_id(self.host))
        self.calls[call.call_id] = call
        proto, port = await self._open_rtp(call)
        codecs = [(c, sdp.STATIC[c]) for c in (offer or ["PCMA", "PCMU"])]
        tag = new_tag()
        gw = f"{self.gateway[0]}:{self.gateway[1]}"
        invite = SipMessage(f"INVITE sip:{request_uri}@{gw} SIP/2.0")
        branch = new_branch()
        invite.add("Via", f"SIP/2.0/UDP {self.host}:{self.port};branch={branch};rport")
        invite.add("Max-Forwards", "70")
        invite.add("From", f"<sip:{caller}@{self.host}>;tag={tag}")
        invite.add("To", f"<sip:{to}@{gw}>")
        invite.add("Call-ID", call.call_id)
        invite.add("CSeq", "1 INVITE")
        invite.add("Contact", f"<sip:{caller}@{self.host}:{self.port}>")
        invite.add("Record-Route", f"<sip:{self.host}:{self.port};lr>")
        invite.add("Supported", "timer")
        invite.add("Session-Expires", "1800")
        if diversion:
            invite.add("Diversion", f"<sip:{diversion}@{self.host}>;reason=unconditional;counter=1")
        invite.add("Content-Type", "application/sdp")
        invite.body = sdp.build(self.host, port, codecs)
        call.invite = invite
        self.send(call, invite)
        stop = asyncio.Event()
        streamer: asyncio.Task | None = None
        to_hdr = ""
        while True:
            try:
                resp: SipMessage = await asyncio.wait_for(call.responses.get(), 20)
            except TimeoutError:
                call.final_status = 408
                return call
            if resp.status < 200:
                continue
            call.final_status = resp.status
            to_hdr = resp.get("To") or ""
            if resp.status >= 300:
                ack = self._ack(invite, to_hdr, branch=branch)
                self.send(call, ack)
                return call
            break
        answer = sdp.parse(resp.body)
        assert answer is not None
        call.pt = answer.payloads[0]
        call.codec = answer.codec_name(call.pt)
        contact = parse_name_addr(resp.get("Contact") or "").uri
        self.send(call, self._ack(invite, to_hdr, uri=contact))
        call.answered_at = time.monotonic()
        streamer = asyncio.create_task(self._stream(call, proto, (answer.address, answer.port), pcm, speak_after, stop))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(call.bye_received.wait(), hold)
        if not call.bye_received.is_set():
            bye = SipMessage(f"BYE {contact} SIP/2.0")
            bye.add("Via", f"SIP/2.0/UDP {self.host}:{self.port};branch={new_branch()};rport")
            bye.add("Max-Forwards", "70")
            bye.add("From", invite.get("From") or "")
            bye.add("To", to_hdr)
            bye.add("Call-ID", call.call_id)
            bye.add("CSeq", "2 BYE")
            call.bye_from = "caller"
            call.ended_at = time.monotonic()
            self.send(call, bye)
            with contextlib.suppress(TimeoutError):
                while True:
                    r = await asyncio.wait_for(call.responses.get(), 4)
                    if r.method == "BYE":
                        break
        stop.set()
        await asyncio.sleep(0.1)
        if streamer:
            streamer.cancel()
        assert proto.transport is not None
        proto.transport.close()
        return call

    def _ack(self, invite: SipMessage, to_hdr: str, branch: str | None = None, uri: str | None = None) -> SipMessage:
        ack = SipMessage(f"ACK {uri or invite.uri} SIP/2.0")
        ack.add("Via", f"SIP/2.0/UDP {self.host}:{self.port};branch={branch or new_branch()};rport")
        ack.add("Max-Forwards", "70")
        ack.add("From", invite.get("From") or "")
        ack.add("To", to_hdr)
        ack.add("Call-ID", invite.call_id)
        ack.add("CSeq", f"{invite.cseq[0]} ACK")
        return ack

    # ---- the gateway calls out ---------------------------------------------------------

    async def _answer(self, call: SimCall, invite: SipMessage) -> None:
        call.request_uri_user = uri_user(invite.uri)
        call.from_user = uri_user(parse_name_addr(invite.get("From") or "").uri)
        call.to_user = uri_user(parse_name_addr(invite.get("To") or "").uri)
        if self.password:
            # A registering trunk: the first INVITE gets a challenge.
            challenge = f'Digest realm="{self.realm}", nonce="{self._nonce}", algorithm=MD5, qop="auth"'
            self.send(call, response(invite, 407, to_tag="sim-auth", headers=[("Proxy-Authenticate", challenge)]))
            while True:
                req: SipMessage = await call.requests.get()
                if req.method == "INVITE":
                    break
            ok = digest.check(req.get("Proxy-Authorization") or "", method="INVITE", password=self.password,
                              realm=self.realm, nonce=self._nonce)
            call.auth_checked = ok
            if not ok:
                self.send(call, response(req, 403, to_tag="sim"))
                return
            invite = req
        call.invite = invite
        offer = sdp.parse(invite.body)
        assert offer is not None and self.answer_with is not None
        codec, pcm, hold = self.answer_with(call)
        if codec == "BUSY":
            self.send(call, response(invite, 100))
            self.send(call, response(invite, 486, to_tag="sim-busy"))
            with contextlib.suppress(TimeoutError):
                while (await asyncio.wait_for(call.requests.get(), 4)).method != "ACK":
                    pass
            call.final_status = 486
            self.incoming.put_nowait(call)
            return
        # The codec we prefer if offered, else the first G.711 the gateway offered.
        pts = [pt for pt in offer.payloads if offer.codec_name(pt) == codec]
        if not pts:
            pts = [pt for pt in offer.payloads if offer.codec_name(pt) in sdp.STATIC]
            codec = offer.codec_name(pts[0]) if pts else codec
        if not pts:
            self.send(call, response(invite, 488, to_tag="sim"))
            return
        call.codec, call.pt = codec, pts[0]
        self.send(call, response(invite, 100))
        to_tag = new_tag()
        self.send(call, response(invite, 180, to_tag=to_tag))
        await asyncio.sleep(1.0)
        proto, port = await self._open_rtp(call)
        body = sdp.build(self.host, port, [(codec, call.pt)])
        headers = [("Contact", f"<sip:{call.request_uri_user}@{self.host}:{self.port}>")]
        self.send(call, response(invite, 200, to_tag=to_tag, headers=headers, body=body))
        while True:
            req = await asyncio.wait_for(call.requests.get(), 10)
            if req.method == "ACK":
                break
        call.final_status = 200
        call.answered_at = time.monotonic()
        stop = asyncio.Event()
        streamer = asyncio.create_task(self._stream(call, proto, (offer.address, offer.port), pcm, 2.5, stop))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(call.bye_received.wait(), hold)
        if not call.bye_received.is_set():
            bye = SipMessage(f"BYE {parse_name_addr(invite.get('Contact') or '').uri} SIP/2.0")
            bye.add("Via", f"SIP/2.0/UDP {self.host}:{self.port};branch={new_branch()};rport")
            bye.add("Max-Forwards", "70")
            bye.add("From", f"{invite.get('To')};tag={to_tag}")
            bye.add("To", invite.get("From") or "")
            bye.add("Call-ID", call.call_id)
            bye.add("CSeq", "1 BYE")
            call.bye_from = "callee"
            call.ended_at = time.monotonic()
            self.send(call, bye)
            with contextlib.suppress(TimeoutError):
                while True:
                    r = await asyncio.wait_for(call.responses.get(), 4)
                    if r.method == "BYE":
                        break
        stop.set()
        streamer.cancel()
        assert proto.transport is not None
        proto.transport.close()
        self.incoming.put_nowait(call)


# ---- what came back --------------------------------------------------------------------


def analyse(pcm: bytes | bytearray, frame_seconds: float = 0.02, threshold: float = 500.0) -> dict[str, float]:
    """Seconds received, seconds with sound, and the strongest frequency where there was sound."""
    x = np.frombuffer(bytes(pcm[: len(pcm) - len(pcm) % 2]), dtype=np.int16).astype(np.float64)
    if x.size == 0:
        return {"seconds": 0.0, "voiced_seconds": 0.0, "peak_hz": 0.0}
    n = int(SR * frame_seconds)
    frames = x[: x.size - x.size % n].reshape(-1, n)
    rms = np.sqrt((frames**2).mean(axis=1))
    voiced = frames[rms > threshold]
    peak = 0.0
    if voiced.size:
        sig = voiced.reshape(-1)
        spec = np.abs(np.fft.rfft(sig * np.hanning(sig.size)))
        freqs = np.fft.rfftfreq(sig.size, 1 / SR)
        peak = float(freqs[int(np.argmax(spec[1:]) + 1)])
    return {"seconds": round(x.size / SR, 2), "voiced_seconds": round(float((rms > threshold).sum()) * frame_seconds, 2),
            "peak_hz": round(peak, 1)}
