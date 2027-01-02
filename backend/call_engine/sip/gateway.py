"""Sangam SIP gateway: the operator trunk's peer, on a small always-on VM.

    python -m call_engine.sip.gateway          (config from SIPGW_* env, see deploy/sip-trunk/)

Cloud Run takes no UDP, so this daemon ends SIP and RTP and carries each
call to the call engine over one websocket, the way Plivo's <Stream> does:

    operator SBC --SIP/UDP 5060, RTP G.711--> gateway --wss /sip/ws--> engine (Cloud Run)

Incoming: INVITE from the SBC -> 100, 180 -> POST {engine}/sip/inbound with
every number the call may have been dialled to (Request-URI, To,
P-Called-Party-ID, Diversion, History-Info). The engine picks the line and
agent and answers {accept, call_id, ws_url}; refused calls get a final
4xx/6xx and are never answered, so the caller pays nothing. Accepted calls
get 200 OK with our SDP, then media flows.

Outgoing: the engine POSTs /dial (signed); we INVITE the SBC with the
business's DID as caller ID (operators drop any other), answer a 401/407
challenge for registering trunks, CANCEL after the ring timeout, and on 200
open the engine's websocket.

The media websocket (also what Asterisk chan_websocket speaks, so an
Asterisk box can use the same engine route):
- first a TEXT frame {"event": "MEDIA_START", "format": "alaw"|"ulaw", ...};
- BINARY frames: raw G.711 both ways, no headers; ours are 20 ms each;
- TEXT from the engine: {"command": "HANGUP" | "FLUSH_MEDIA" | "TRANSFER", ...};
- TEXT to the engine: {"event": "DTMF_END", "digit"}, {"event": "TRANSFER_RESULT", ...}.

Every lifecycle change goes to POST {engine}/sip/events (ringing, answered,
ended with the answered seconds and SIP cause, transfer). Both directions
carry an HMAC signature (signing.py).

A handover to a person is done here as a B2BUA: a second INVITE through the
same trunk (caller ID still our DID), then RTP is bridged between the legs
and the engine's websocket closes. Operators rarely accept REFER.

The only third-party import is aiohttp.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from aiohttp import web

from call_engine.sip import digest, rtp, sdp, signing
from call_engine.sip.message import (
    ALLOW,
    SipMessage,
    SipParseError,
    called_numbers,
    caller_number,
    format_number,
    new_branch,
    new_call_id,
    new_tag,
    normalise_indian,
    parse,
    parse_name_addr,
    response,
    uri_user,
)

log = logging.getLogger("sipgw")

T1, T2, TIMER_B = 0.5, 4.0, 32.0
# How long an outgoing person leg (handover) may ring.
TRANSFER_RING_SECONDS = 30
ENGINE_TIMEOUT = 12.0  # a cold Cloud Run start can take a few seconds
# Keep at most this much of the engine's audio queued for the line (2 s).
MAX_OUT_BUFFER = rtp.FRAME_BYTES * 100


def _env_list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass
class Config:
    public_ip: str = "127.0.0.1"
    bind_ip: str = "0.0.0.0"
    sip_port: int = 5060
    rtp_ports: tuple[int, int] = (10000, 10200)
    trunk_host: str = ""
    trunk_port: int = 5060
    trunk_domain: str = ""
    # SIP and RTP are taken only from these addresses (the operator's SBCs).
    allow_ips: set[str] = field(default_factory=set)
    auth_mode: str = "ip"  # "ip" or "register"
    username: str = ""
    password: str = ""
    register_expires: int = 600
    codecs: list[str] = field(default_factory=lambda: ["PCMA", "PCMU"])
    # How numbers go in the Request-URI / To and in From (see message.format_number).
    number_style: str = "e164"
    caller_id_style: str = "e164"
    send_pai: bool = True
    engine_url: str = ""
    secret: str = ""
    control_host: str = "0.0.0.0"
    control_port: int = 8088
    max_calls: int = 20
    ring_timeout: int = 30
    options_interval: int = 30

    @classmethod
    def from_env(cls) -> Config:
        lo, _, hi = os.getenv("SIPGW_RTP_PORTS", "10000-10200").partition("-")
        host = os.getenv("SIPGW_TRUNK_HOST", "")
        return cls(
            public_ip=os.getenv("SIPGW_PUBLIC_IP", "127.0.0.1"),
            bind_ip=os.getenv("SIPGW_BIND_IP", "0.0.0.0"),
            sip_port=int(os.getenv("SIPGW_SIP_PORT", "5060")),
            rtp_ports=(int(lo), int(hi or lo)),
            trunk_host=host,
            trunk_port=int(os.getenv("SIPGW_TRUNK_PORT", "5060")),
            trunk_domain=os.getenv("SIPGW_TRUNK_DOMAIN", "") or host,
            allow_ips=set(_env_list("SIPGW_TRUNK_ALLOW_IPS")) or ({host} if host else set()),
            auth_mode=os.getenv("SIPGW_AUTH_MODE", "ip"),
            username=os.getenv("SIPGW_USERNAME", ""),
            password=os.getenv("SIPGW_PASSWORD", ""),
            register_expires=int(os.getenv("SIPGW_REGISTER_EXPIRES", "600")),
            codecs=[c.upper() for c in _env_list("SIPGW_CODECS", "PCMA,PCMU")],
            number_style=os.getenv("SIPGW_NUMBER_STYLE", "e164"),
            caller_id_style=os.getenv("SIPGW_CALLER_ID_STYLE", "") or os.getenv("SIPGW_NUMBER_STYLE", "e164"),
            send_pai=os.getenv("SIPGW_SEND_PAI", "true").lower() in ("1", "true", "yes"),
            engine_url=os.getenv("SIPGW_ENGINE_URL", "").rstrip("/"),
            secret=os.getenv("SIP_GATEWAY_SECRET", ""),
            control_host=os.getenv("SIPGW_CONTROL_HOST", "0.0.0.0"),
            control_port=int(os.getenv("SIPGW_CONTROL_PORT", "8088")),
            max_calls=int(os.getenv("SIPGW_MAX_CALLS", "20")),
            ring_timeout=int(os.getenv("SIPGW_RING_TIMEOUT", "30")),
            options_interval=int(os.getenv("SIPGW_OPTIONS_INTERVAL", "30")),
        )

    @property
    def trunk_addr(self) -> tuple[str, int]:
        return self.trunk_host, self.trunk_port


# ---- RTP -------------------------------------------------------------------------------


class RtpSession(asyncio.DatagramProtocol):
    """One call's RTP: G.711 in from the line, a 20 ms clock out to it.

    Audio for the line is queued by `write` and sent 160 bytes at a time on
    our own clock, with G.711 silence when nothing is queued, so the operator
    always sees a steady stream (many drop a call after a few seconds of no RTP).
    """

    def __init__(self, port: int, codec: str, pt: int, te_pt: int | None,
                 remote: tuple[str, int] | None, allow_ips: set[str]):
        self.port = port
        self.codec = codec
        self.pt = pt
        self.te_pt = te_pt
        self.remote = remote
        self.allow_ips = set(allow_ips) | ({remote[0]} if remote else set())
        self.on_audio: Callable[[bytes], None] | None = None
        self.on_dtmf: Callable[[str], None] | None = None
        self.transport: asyncio.DatagramTransport | None = None
        self._out = bytearray()
        self._silence = bytes([rtp.SILENCE.get(codec, 0xFF)]) * rtp.FRAME_BYTES
        self._seq = int.from_bytes(os.urandom(2), "big")
        self._ts = int.from_bytes(os.urandom(4), "big")
        self._ssrc = int.from_bytes(os.urandom(4), "big")
        self._sender: asyncio.Task | None = None
        self._last_dtmf_ts: int | None = None
        self.latched = False
        self.rx_packets = self.tx_packets = self.tx_audio_packets = self.rx_dropped = 0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if addr[0] not in self.allow_ips:
            self.rx_dropped += 1
            return
        pkt = rtp.parse(data)
        if pkt is None:
            return
        if not self.latched or self.remote != addr:
            # Symmetric RTP: answer where the media really comes from (NAT).
            self.remote = addr
            self.latched = True
        self.rx_packets += 1
        if pkt.payload_type == self.pt:
            if self.on_audio is not None:
                self.on_audio(pkt.payload)
        elif self.te_pt is not None and pkt.payload_type == self.te_pt:
            event = rtp.parse_dtmf(pkt.payload)
            if event and event[1] and pkt.timestamp != self._last_dtmf_ts:
                self._last_dtmf_ts = pkt.timestamp
                if self.on_dtmf is not None:
                    self.on_dtmf(event[0])

    def write(self, payload: bytes) -> None:
        self._out.extend(payload)
        if len(self._out) > MAX_OUT_BUFFER:
            del self._out[: len(self._out) - MAX_OUT_BUFFER]

    def flush(self) -> None:
        self._out.clear()

    def start(self) -> None:
        if self._sender is None:
            self._sender = asyncio.create_task(self._send_loop())

    async def _send_loop(self) -> None:
        loop = asyncio.get_running_loop()
        start, n, first, held = loop.time(), 0, True, False
        while True:
            n += 1
            await asyncio.sleep(max(0.0, start + n * rtp.FRAME_SECONDS - loop.time()))
            if len(self._out) >= rtp.FRAME_BYTES or (self._out and held):
                # A short tail waits one tick for the rest, then goes out padded with silence.
                frame = bytes(self._out[: rtp.FRAME_BYTES]).ljust(rtp.FRAME_BYTES, self._silence[:1])
                del self._out[: rtp.FRAME_BYTES]
                self.tx_audio_packets += 1
                held = False
            else:
                held = bool(self._out)
                frame = self._silence
            if self.remote is not None and self.transport is not None:
                self.transport.sendto(rtp.build(self.pt, self._seq, self._ts, self._ssrc, frame, marker=first), self.remote)
                self.tx_packets += 1
                first = False
            self._seq += 1
            self._ts += rtp.FRAME_BYTES

    def close(self) -> None:
        if self._sender is not None:
            self._sender.cancel()
        if self.transport is not None:
            self.transport.close()


# ---- calls -----------------------------------------------------------------------------


@dataclass
class Call:
    gw_id: str
    direction: str  # "in", "out", or "transfer" (the person leg of a handover)
    sip_call_id: str
    local_tag: str
    local_party: str = ""  # our From (outgoing) or To (incoming), with our tag
    remote_party: str = ""
    remote_target: str = ""
    route_set: list[str] = field(default_factory=list)
    local_cseq: int = 1
    invite: SipMessage | None = None
    sip_addr: tuple[str, int] = ("", 0)
    state: str = "trying"
    codec: str = ""
    pt: int = 0
    te_pt: int | None = None
    rtp: RtpSession | None = None
    local_sdp: bytes = b""
    engine_call_id: str | None = None
    ws_url: str | None = None
    caller: str = ""
    called: str = ""
    created_at: float = field(default_factory=time.monotonic)
    answered_at: float | None = None
    ended_at: float | None = None
    final_status: int | None = None
    cause: str | None = None
    last_response: bytes | None = None
    ack: asyncio.Event = field(default_factory=asyncio.Event)
    responses: asyncio.Queue = field(default_factory=asyncio.Queue)
    final: asyncio.Future | None = None
    ack_bytes: bytes | None = None
    ws: Any = None
    peer: Call | None = None
    bridged: bool = False
    transfer_seconds: float = 0.0
    tasks: set[asyncio.Task] = field(default_factory=set)

    @property
    def answered_seconds(self) -> float:
        if self.answered_at is None:
            return 0.0
        return round((self.ended_at or time.monotonic()) - self.answered_at, 2)


class Gateway(asyncio.DatagramProtocol):
    def __init__(self, cfg: Config, http: aiohttp.ClientSession | None = None):
        self.cfg = cfg
        self.calls: dict[str, Call] = {}  # by SIP Call-ID
        self.pending: dict[str, asyncio.Queue] = {}  # REGISTER / OPTIONS transactions
        self.transport: asyncio.DatagramTransport | None = None
        self._http = http
        self._own_http = http is None
        self._free_ports = list(range(cfg.rtp_ports[0] + cfg.rtp_ports[0] % 2, cfg.rtp_ports[1], 2))
        self._tasks: set[asyncio.Task] = set()
        self._runner: web.AppRunner | None = None
        self.trunk_ok: bool | None = None
        self.registered = cfg.auth_mode != "register"

    # ---- life ----------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        if self._http is None:
            self._http = aiohttp.ClientSession()
        await loop.create_datagram_endpoint(lambda: self, local_addr=(self.cfg.bind_ip, self.cfg.sip_port))
        app = web.Application()
        app.router.add_post("/dial", self._http_dial)
        app.router.add_post("/hangup", self._http_hangup)
        app.router.add_get("/health", self._http_health)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.cfg.control_host, self.cfg.control_port).start()
        if self.cfg.auth_mode == "register":
            self._spawn(self._register_loop())
        if self.cfg.options_interval > 0 and self.cfg.trunk_host:
            self._spawn(self._options_loop())
        log.info("SIP gateway on %s:%d (public %s), RTP %d-%d, trunk %s:%d (%s auth), control :%d",
                 self.cfg.bind_ip, self.cfg.sip_port, self.cfg.public_ip, *self.cfg.rtp_ports,
                 self.cfg.trunk_host, self.cfg.trunk_port, self.cfg.auth_mode, self.cfg.control_port)

    async def stop(self) -> None:
        for call in list(self.calls.values()):
            if call.state == "answered":
                await self.hangup(call, "gateway_shutdown")
        for t in list(self._tasks):
            t.cancel()
        if self._runner is not None:
            await self._runner.cleanup()
        if self.transport is not None:
            self.transport.close()
        if self._own_http and self._http is not None:
            await self._http.close()

    def _spawn(self, coro: Any, call: Call | None = None) -> asyncio.Task:
        task = asyncio.create_task(coro)
        bag = call.tasks if call is not None else self._tasks
        bag.add(task)
        task.add_done_callback(bag.discard)
        return task

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    # ---- SIP I/O --------------------------------------------------------------------

    def send(self, msg: SipMessage | bytes, addr: tuple[str, int]) -> bytes:
        data = msg if isinstance(msg, bytes) else msg.to_bytes()
        if self.transport is not None:
            self.transport.sendto(data, addr)
        if not isinstance(msg, bytes):
            log.info("SIP > %s -> %s:%d", msg.summary(), addr[0], addr[1])
        return data

    async def _retransmit(self, data: bytes, addr: tuple[str, int], done: asyncio.Event,
                          cap: float | None = None, limit: float = TIMER_B) -> bool:
        """Resend over UDP (T1 doubling, capped at T2 for non-INVITE/2xx) until done."""
        wait, spent = T1, 0.0
        while spent < limit:
            try:
                await asyncio.wait_for(done.wait(), wait)
                return True
            except TimeoutError:
                spent += wait
                if self.transport is not None and spent < limit:
                    self.transport.sendto(data, addr)
                wait = min(wait * 2, cap) if cap else wait * 2
        return done.is_set()

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not data.strip():
            return  # CRLF keepalive
        if addr[0] not in self.cfg.allow_ips:
            log.warning("SIP from %s dropped: not an allowed trunk address", addr[0])
            return
        try:
            msg = parse(data)
        except SipParseError as exc:
            log.warning("bad SIP from %s: %s", addr[0], exc)
            return
        log.info("SIP < %s from %s:%d", msg.summary(), addr[0], addr[1])
        try:
            if msg.is_request:
                self._on_request(msg, addr)
            else:
                self._on_response(msg)
        except Exception:
            log.exception("handling %s failed", msg.summary())

    def _on_response(self, msg: SipMessage) -> None:
        queue = self.pending.get(msg.call_id)
        if queue is not None:
            queue.put_nowait(msg)
            return
        call = self.calls.get(msg.call_id)
        if call is None:
            return
        if msg.method == "INVITE" and 200 <= msg.status < 300 and call.ack_bytes and call.state == "answered":
            # Our ACK was lost: the 200 came again, ACK it again.
            self.send(call.ack_bytes, self.cfg.trunk_addr)
            return
        call.responses.put_nowait(msg)

    def _on_request(self, msg: SipMessage, addr: tuple[str, int]) -> None:
        method = msg.method
        call = self.calls.get(msg.call_id)
        if method == "INVITE" and call is None:
            self._new_inbound(msg, addr)
        elif method == "INVITE" and call is not None:
            if call.invite is not None and msg.branch == call.invite.branch:
                if call.last_response:
                    self.send(call.last_response, addr)  # a retransmission of the first INVITE
            else:
                self._reinvite(call, msg, addr)
        elif method == "ACK":
            if call is not None:
                call.ack.set()
        elif method == "BYE":
            self.send(response(msg, 200 if call else 481, received=addr), addr)
            if call is not None and call.state != "ended":
                self._spawn(self._ended(call, "remote_hangup"))
        elif method == "CANCEL":
            self._cancel(call, msg, addr)
        elif method == "OPTIONS":
            self.send(response(msg, 200, received=addr, headers=[("Allow", ALLOW), ("Accept", "application/sdp")]), addr)
        elif method in ("UPDATE", "INFO", "NOTIFY", "PRACK"):
            body = call.local_sdp if (call is not None and method == "UPDATE" and msg.body) else b""
            self.send(response(msg, 200 if call or method == "NOTIFY" else 481, received=addr, body=body), addr)
        else:
            self.send(response(msg, 501, received=addr, headers=[("Allow", ALLOW)]), addr)

    # ---- incoming calls ------------------------------------------------------------

    def active(self) -> int:
        return sum(1 for c in self.calls.values() if c.state != "ended" and c.direction != "transfer")

    def _new_inbound(self, msg: SipMessage, addr: tuple[str, int]) -> None:
        call = Call(gw_id=uuid.uuid4().hex[:16], direction="in", sip_call_id=msg.call_id,
                    local_tag=new_tag(), invite=msg, sip_addr=addr)
        call.remote_party = msg.get("From") or ""
        call.local_party = f"{msg.get('To') or ''};tag={call.local_tag}"
        call.remote_target = parse_name_addr(msg.get("Contact") or msg.get("From") or "").uri
        call.route_set = msg.get_all("Record-Route")
        call.caller = caller_number(msg)
        numbers = called_numbers(msg)
        call.called = numbers[0]["number"] if numbers else ""
        self.calls[msg.call_id] = call

        def final(status: int, cause: str) -> None:
            resp = response(msg, status, to_tag=call.local_tag, received=addr)
            call.last_response = self.send(resp, addr)
            call.state, call.final_status, call.cause = "ended", status, cause
            call.ended_at = time.monotonic()
            self._spawn(self._forget_later(call))

        offer = sdp.parse(msg.body) if msg.body else None
        choice = sdp.choose(offer, self.cfg.codecs) if offer else None
        if offer is None or choice is None:
            log.warning("incoming call %s: no G.711 in the offer", call.gw_id)
            final(488, "no_common_codec")
            return
        if self.active() > self.cfg.max_calls:
            final(486, "gateway_full")
            return
        call.codec, call.pt = choice
        call.te_pt = offer.telephone_event
        call.last_response = self.send(response(msg, 100, received=addr), addr)
        self._spawn(self._route_inbound(call, msg, addr, offer, numbers), call)

    async def _route_inbound(self, call: Call, msg: SipMessage, addr: tuple[str, int],
                             offer: sdp.Media, numbers: list[dict[str, str]]) -> None:
        ringing = response(msg, 180, to_tag=call.local_tag, received=addr)
        call.last_response = self.send(ringing, addr)
        call.state = "ringing"
        diversion = [n for n in numbers if n["source"] in ("diversion", "history_info")]
        reply = await self._engine_post("/sip/inbound", {
            "gateway_call_id": call.gw_id,
            "sip_call_id": call.sip_call_id,
            "called": [n for n in numbers if n not in diversion],
            "forwarded_from": diversion,
            "from": call.caller,
            "codec": call.codec,
        }, attempts=1, timeout=ENGINE_TIMEOUT)
        if call.state == "ended":
            return  # CANCEL arrived while the engine was deciding
        if not reply or not reply.get("accept"):
            status = int((reply or {}).get("sip_status") or (480 if reply is None else 404))
            log.info("incoming call %s to %s refused by the engine (%s): %d", call.gw_id, call.called,
                     (reply or {}).get("reason", "engine unreachable"), status)
            resp = response(msg, status, to_tag=call.local_tag, received=addr)
            call.last_response = self.send(resp, addr)
            call.state, call.final_status = "ended", status
            call.cause = str((reply or {}).get("reason") or "engine_unreachable")
            call.ended_at = time.monotonic()
            await self._forget_later(call)
            return
        call.engine_call_id = str(reply["call_id"])
        call.ws_url = str(reply["ws_url"])
        port = self._alloc_port()
        if port is None:
            call.last_response = self.send(response(msg, 503, to_tag=call.local_tag, received=addr), addr)
            await self._ended(call, "no_rtp_port", answered=False)
            return
        call.rtp = await self._open_rtp(port, call.codec, call.pt, call.te_pt, (offer.address, offer.port))
        call.local_sdp = sdp.build(self.cfg.public_ip, port, [(call.codec, call.pt)], call.te_pt)
        extra = [("Contact", f"<sip:sangam@{self.cfg.public_ip}:{self.cfg.sip_port}>"), ("Allow", ALLOW)]
        if "timer" in (msg.get("Supported") or "") + (msg.get("Require") or ""):
            se = (msg.get("Session-Expires") or "1800").split(";")[0].strip()
            extra += [("Session-Expires", f"{se};refresher=uac"), ("Require", "timer")]
        ok = response(msg, 200, to_tag=call.local_tag, received=addr, headers=extra, body=call.local_sdp)
        call.last_response = self.send(ok, addr)
        call.state, call.answered_at = "answered", time.monotonic()
        call.rtp.start()
        self._spawn(self._engine_leg(call), call)
        await self._post_event(call, "answered", codec=call.codec)
        if not await self._retransmit(call.last_response, addr, call.ack, cap=T2):
            log.warning("call %s: no ACK for our 200 OK; hanging up", call.gw_id)
            await self.hangup(call, "no_ack")

    def _cancel(self, call: Call | None, msg: SipMessage, addr: tuple[str, int]) -> None:
        if call is None:
            self.send(response(msg, 481, received=addr), addr)
            return
        self.send(response(msg, 200, received=addr), addr)
        if call.state in ("trying", "ringing") and call.invite is not None:
            call.last_response = self.send(response(call.invite, 487, to_tag=call.local_tag, received=addr), addr)
            self._spawn(self._ended(call, "caller_cancelled", answered=False))

    def _reinvite(self, call: Call, msg: SipMessage, addr: tuple[str, int]) -> None:
        """A session refresh or media change: keep our SDP, follow theirs."""
        if msg.body:
            offer = sdp.parse(msg.body)
            if offer and call.rtp is not None and offer.address and offer.port:
                call.rtp.allow_ips.add(offer.address)
                if not call.rtp.latched:
                    call.rtp.remote = (offer.address, offer.port)
        headers = [("Contact", f"<sip:sangam@{self.cfg.public_ip}:{self.cfg.sip_port}>")]
        expires = msg.get("Session-Expires")
        if expires:
            headers.append(("Session-Expires", f"{expires.split(';')[0]};refresher=uac"))
        self.send(response(msg, 200, received=addr, headers=headers, body=call.local_sdp), addr)

    # ---- outgoing calls ------------------------------------------------------------

    def dial(self, to: str, caller_id: str, *, engine_call_id: str | None, ws_url: str | None,
             direction: str = "out", codecs: list[tuple[str, int]] | None = None,
             ring_timeout: int | None = None) -> Call:
        """Start an INVITE to the trunk. Returns at once; `call.final` resolves with the final status."""
        host = self.cfg.trunk_domain or self.cfg.trunk_host
        call = Call(gw_id=uuid.uuid4().hex[:16], direction=direction, sip_call_id=new_call_id(self.cfg.public_ip),
                    local_tag=new_tag(), sip_addr=self.cfg.trunk_addr, engine_call_id=engine_call_id, ws_url=ws_url)
        call.caller, call.called = normalise_indian(caller_id), normalise_indian(to)
        from_user = format_number(caller_id, self.cfg.caller_id_style)
        to_uri = f"sip:{format_number(to, self.cfg.number_style)}@{host}"
        call.local_party = f"<sip:{from_user}@{host}>;tag={call.local_tag}"
        call.remote_party = f"<{to_uri}>"
        call.remote_target = to_uri
        call.final = asyncio.get_running_loop().create_future()
        self.calls[call.sip_call_id] = call
        self._spawn(self._outbound(call, to_uri, from_user, codecs, ring_timeout or self.cfg.ring_timeout), call)
        return call

    def _request(self, call: Call, method: str, uri: str, cseq: int, branch: str,
                 headers: list[tuple[str, str]] | None = None, body: bytes = b"") -> SipMessage:
        msg = SipMessage(f"{method} {uri} SIP/2.0")
        msg.add("Via", f"SIP/2.0/UDP {self.cfg.public_ip}:{self.cfg.sip_port};branch={branch};rport")
        msg.add("Max-Forwards", "70")
        for r in call.route_set:
            msg.add("Route", r)
        msg.add("From", call.local_party)
        msg.add("To", call.remote_party)
        msg.add("Call-ID", call.sip_call_id)
        msg.add("CSeq", f"{cseq} {method}")
        for k, v in headers or []:
            msg.add(k, v)
        msg.add("User-Agent", "sangam-sipgw")
        if body:
            msg.add("Content-Type", "application/sdp")
        msg.body = body
        return msg

    async def _outbound(self, call: Call, to_uri: str, from_user: str,
                        codecs: list[tuple[str, int]] | None, ring_timeout: int) -> None:
        assert call.final is not None
        port = self._alloc_port()
        if port is None:
            call.final.set_result(503)
            await self._ended(call, "no_rtp_port", answered=False)
            return
        offer_codecs = codecs or [(c, sdp.STATIC[c]) for c in self.cfg.codecs if c in sdp.STATIC]
        call.local_sdp = sdp.build(self.cfg.public_ip, port, offer_codecs, sdp.DEFAULT_TE_PT)
        headers = [("Contact", f"<sip:{from_user}@{self.cfg.public_ip}:{self.cfg.sip_port}>"), ("Allow", ALLOW)]
        if self.cfg.send_pai:
            headers.append(("P-Asserted-Identity", f"<sip:{from_user}@{self.cfg.trunk_domain or self.cfg.trunk_host}>"))
        auth: tuple[str, str] | None = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ring_timeout
        ringing_sent = False
        for attempt in range(2):
            branch = new_branch()
            extra = list(headers) + ([auth] if auth else [])
            invite = self._request(call, "INVITE", to_uri, call.local_cseq, branch, extra, call.local_sdp)
            call.invite = invite
            data = self.send(invite, self.cfg.trunk_addr)
            provisional = asyncio.Event()
            retx = self._spawn(self._retransmit(data, self.cfg.trunk_addr, provisional), call)
            challenged = False
            while True:
                left = deadline - loop.time()
                if left <= 0:
                    retx.cancel()
                    await self._cancel_outbound(call, invite)
                    return
                try:
                    resp: SipMessage = await asyncio.wait_for(call.responses.get(), left)
                except TimeoutError:
                    continue
                if resp.branch != branch or resp.method != "INVITE":
                    continue
                provisional.set()
                code = resp.status
                if code < 200:
                    if code in (180, 183) and not ringing_sent:
                        ringing_sent = True
                        call.state = "ringing"
                        await self._post_event(call, "ringing")
                    continue
                if code >= 300:
                    self._ack_non2xx(call, invite, resp)
                if code in (401, 407) and attempt == 0 and self.cfg.username:
                    hdr = "WWW-Authenticate" if code == 401 else "Proxy-Authenticate"
                    challenge = resp.get(hdr) or ""
                    value = digest.answer(challenge, method="INVITE", uri=to_uri,
                                          username=self.cfg.username, password=self.cfg.password)
                    auth = ("Authorization" if code == 401 else "Proxy-Authorization", value)
                    call.local_cseq += 1
                    challenged = True
                    log.info("call %s: trunk asked for digest auth (%d), sending INVITE again", call.gw_id, code)
                    break
                if 200 <= code < 300:
                    await self._outbound_answered(call, resp, port)
                    return
                call.final.set_result(code)
                cause = {486: "busy", 600: "busy", 603: "declined", 480: "no_answer", 408: "no_answer",
                         404: "invalid_number", 484: "invalid_number"}.get(code, "failed")
                await self._ended(call, cause, answered=False, status=code)
                return
            if not challenged:
                break

    def _ack_non2xx(self, call: Call, invite: SipMessage, resp: SipMessage) -> None:
        """ACK for a failure response: same branch, To with their tag (RFC 3261 17.1.1.3)."""
        ack = SipMessage(f"ACK {invite.uri} SIP/2.0")
        ack.add("Via", invite.get_all("Via")[0])
        ack.add("Max-Forwards", "70")
        ack.add("From", invite.get("From") or "")
        ack.add("To", resp.get("To") or "")
        ack.add("Call-ID", call.sip_call_id)
        ack.add("CSeq", f"{invite.cseq[0]} ACK")
        self.send(ack, self.cfg.trunk_addr)

    async def _outbound_answered(self, call: Call, resp: SipMessage, port: int) -> None:
        assert call.final is not None
        to = resp.get("To") or call.remote_party
        call.remote_party = to
        contact = resp.get("Contact")
        if contact:
            call.remote_target = parse_name_addr(contact).uri
        call.route_set = list(reversed(resp.get_all("Record-Route")))
        branch = new_branch()
        ack = self._request(call, "ACK", call.remote_target, call.local_cseq, branch)
        call.ack_bytes = self.send(ack, self.cfg.trunk_addr)
        answer = sdp.parse(resp.body) if resp.body else None
        chosen = None
        if answer is not None:
            for pt in answer.payloads:
                if answer.codec_name(pt) in sdp.STATIC:
                    chosen = (answer.codec_name(pt), pt)
                    break
        if answer is None or chosen is None:
            log.warning("call %s: answered without usable G.711 SDP; hanging up", call.gw_id)
            call.final.set_result(488)
            call.state = "answered"
            await self.hangup(call, "no_common_codec")
            return
        call.codec, call.pt = chosen
        call.te_pt = answer.telephone_event
        call.rtp = await self._open_rtp(port, call.codec, call.pt, call.te_pt, (answer.address, answer.port))
        call.state, call.answered_at = "answered", time.monotonic()
        call.rtp.start()
        call.final.set_result(resp.status)
        if call.direction == "out":
            self._spawn(self._engine_leg(call), call)
            await self._post_event(call, "answered", codec=call.codec)

    async def _cancel_outbound(self, call: Call, invite: SipMessage) -> None:
        """Nobody answered in time: CANCEL, take the 487, ACK it."""
        assert call.final is not None
        cancel = SipMessage(f"CANCEL {invite.uri} SIP/2.0")
        cancel.add("Via", invite.get_all("Via")[0])
        cancel.add("Max-Forwards", "70")
        cancel.add("From", invite.get("From") or "")
        cancel.add("To", invite.get("To") or "")
        cancel.add("Call-ID", call.sip_call_id)
        cancel.add("CSeq", f"{invite.cseq[0]} CANCEL")
        self.send(cancel, self.cfg.trunk_addr)
        loop = asyncio.get_running_loop()
        end = loop.time() + 4.0
        while loop.time() < end:
            try:
                resp = await asyncio.wait_for(call.responses.get(), end - loop.time())
            except TimeoutError:
                break
            if resp.method == "INVITE" and resp.status >= 300:
                self._ack_non2xx(call, invite, resp)
                break
            if resp.method == "INVITE" and 200 <= resp.status < 300:
                # Answered as we gave up: take it, then hang up at once.
                await self._outbound_answered(call, resp, call.rtp.port if call.rtp else self._alloc_port() or 0)
                await self.hangup(call, "ring_timeout")
                return
        if not call.final.done():
            call.final.set_result(487)
        await self._ended(call, "no_answer", answered=False, status=487)

    # ---- the end of a call ----------------------------------------------------------

    async def hangup(self, call: Call, cause: str) -> None:
        """We end an answered call: BYE (retransmitted until 200), then report."""
        if call.state == "ended":
            return
        if call.state != "answered":
            if call.invite is not None and call.direction == "in":
                call.last_response = self.send(response(call.invite, 480, to_tag=call.local_tag), call.sip_addr)
            await self._ended(call, cause, answered=False)
            return
        call.local_cseq += 1
        bye = self._request(call, "BYE", call.remote_target or call.remote_party, call.local_cseq, new_branch())
        done = asyncio.Event()
        queue: asyncio.Queue = asyncio.Queue()
        call.responses = queue
        data = self.send(bye, call.sip_addr if call.direction == "in" else self.cfg.trunk_addr)
        await self._ended(call, cause)

        async def wait_ok() -> None:
            while True:
                r = await queue.get()
                if r.method == "BYE" and r.status >= 200:
                    done.set()
                    return

        waiter = asyncio.create_task(wait_ok())
        await self._retransmit(data, call.sip_addr if call.direction == "in" else self.cfg.trunk_addr, done,
                               cap=T2, limit=8.0)
        waiter.cancel()

    async def _ended(self, call: Call, cause: str, answered: bool | None = None, status: int | None = None) -> None:
        if call.state == "ended" and call.ended_at is not None:
            return
        was_answered = call.answered_at is not None if answered is None else answered
        call.state = "ended"
        call.ended_at = time.monotonic()
        call.cause = cause
        if status is not None:
            call.final_status = status
        if call.final is not None and not call.final.done():
            call.final.set_result(status or 487)
        if call.rtp is not None:
            call.rtp.close()
            self._free_port(call.rtp.port)
        if call.ws is not None and not call.ws.closed:
            with contextlib.suppress(Exception):
                await call.ws.close()
        peer = call.peer
        if peer is not None and peer.state != "ended":
            # One side of a handover hung up: so does the other.
            await self.hangup(peer, "peer_hangup")
        if call.direction == "transfer":
            if call.peer is not None:
                call.peer.transfer_seconds = call.answered_seconds
        else:
            seconds = call.answered_seconds if was_answered else 0.0
            if peer is not None and peer.direction == "transfer":
                call.transfer_seconds = peer.answered_seconds
            rx = call.rtp.rx_packets if call.rtp else 0
            tx = call.rtp.tx_audio_packets if call.rtp else 0
            log.info("call %s ended: %s, answered %.2fs, RTP in %d pkts, agent audio out %d pkts",
                     call.gw_id, cause, seconds, rx, tx)
            await self._post_event(call, "ended", answered=was_answered, duration_seconds=seconds,
                                   cause=cause, sip_status=call.final_status, transfer_seconds=call.transfer_seconds,
                                   rtp_in_packets=rx, rtp_out_audio_packets=tx)
        self._spawn(self._forget_later(call))

    async def _forget_later(self, call: Call, after: float = TIMER_B) -> None:
        """Keep a finished call around long enough to answer retransmissions."""
        await asyncio.sleep(after)
        if self.calls.get(call.sip_call_id) is call:
            del self.calls[call.sip_call_id]

    # ---- RTP ports --------------------------------------------------------------------

    def _alloc_port(self) -> int | None:
        return self._free_ports.pop(0) if self._free_ports else None

    def _free_port(self, port: int) -> None:
        if port not in self._free_ports:
            self._free_ports.append(port)

    async def _open_rtp(self, port: int, codec: str, pt: int, te_pt: int | None,
                        remote: tuple[str, int]) -> RtpSession:
        loop = asyncio.get_running_loop()
        session = RtpSession(port, codec, pt, te_pt, remote if remote[0] and remote[1] else None, self.cfg.allow_ips)
        await loop.create_datagram_endpoint(lambda: session, local_addr=(self.cfg.bind_ip, port))
        return session

    # ---- the engine's media websocket ---------------------------------------------------

    async def _engine_leg(self, call: Call) -> None:
        """Carry one call's audio to the engine and back, and obey its commands."""
        assert call.rtp is not None and call.ws_url and self._http is not None
        session = call.rtp
        up: asyncio.Queue = asyncio.Queue(maxsize=250)

        def audio_in(payload: bytes) -> None:
            with contextlib.suppress(asyncio.QueueFull):
                up.put_nowait(payload)

        def dtmf(digit: str) -> None:
            with contextlib.suppress(asyncio.QueueFull):
                up.put_nowait(json.dumps({"event": "DTMF_END", "digit": digit}))

        try:
            ws = await self._http.ws_connect(call.ws_url, protocols=("media",), heartbeat=20.0,
                                             timeout=aiohttp.ClientWSTimeout(ws_close=5.0), max_msg_size=65500)
        except Exception as exc:  # noqa: BLE001
            log.warning("call %s: engine websocket failed (%s); hanging up", call.gw_id, exc.__class__.__name__)
            await self.hangup(call, "engine_unreachable")
            return
        call.ws = ws
        await ws.send_str(json.dumps({
            "event": "MEDIA_START", "format": sdp.WIRE_FORMAT[call.codec], "rate": 8000,
            "optimal_frame_size": rtp.FRAME_BYTES, "ptime": 20, "channel_id": call.gw_id,
            "call_id": call.engine_call_id, "direction": call.direction,
        }))
        session.on_audio, session.on_dtmf = audio_in, dtmf
        log.info("call %s: media websocket open, %s both ways", call.gw_id, call.codec)

        async def pump_up() -> None:
            while not ws.closed:
                item = await up.get()
                if isinstance(item, str):
                    await ws.send_str(item)
                else:
                    await ws.send_bytes(item)

        pump = asyncio.create_task(pump_up())
        try:
            async for m in ws:
                if m.type == aiohttp.WSMsgType.BINARY:
                    session.write(m.data)
                elif m.type == aiohttp.WSMsgType.TEXT:
                    await self._command(call, ws, m.data)
                elif m.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE):
                    break
        except Exception as exc:  # noqa: BLE001
            log.warning("call %s: media websocket error %s", call.gw_id, exc.__class__.__name__)
        finally:
            pump.cancel()
            if session.on_audio is audio_in:
                session.on_audio = None
        if not call.bridged and call.state == "answered":
            await self.hangup(call, "agent_hangup")

    async def _command(self, call: Call, ws: Any, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        command = str(msg.get("command") or "").upper()
        if command == "HANGUP":
            log.info("call %s: engine asked to hang up", call.gw_id)
            await self.hangup(call, "agent_hangup")
        elif command == "FLUSH_MEDIA" and call.rtp is not None:
            call.rtp.flush()
        elif command == "TRANSFER":
            self._spawn(self._transfer(call, ws, str(msg.get("number") or ""), str(msg.get("caller_id") or "")), call)

    async def _transfer(self, call: Call, ws: Any, number: str, caller_id: str) -> None:
        """Hand the caller to a person: a second call through the trunk, then bridge the audio."""
        assert call.rtp is not None
        if not number:
            await ws.send_str(json.dumps({"event": "TRANSFER_RESULT", "status": "failed", "error": "no number"}))
            return
        caller_id = caller_id or (call.called if call.direction == "in" else call.caller)
        log.info("call %s: handing over to %s (caller ID %s)", call.gw_id, number[:-4] + "XXXX", caller_id)
        person = self.dial(number, caller_id, engine_call_id=None, ws_url=None, direction="transfer",
                           codecs=[(call.codec, call.pt)], ring_timeout=TRANSFER_RING_SECONDS)
        assert person.final is not None
        status = await person.final
        if call.state != "answered":
            await self.hangup(person, "caller_gone")
            return
        if 200 <= status < 300 and person.rtp is not None:
            call.rtp.flush()
            call.rtp.on_audio = person.rtp.write
            person.rtp.on_audio = call.rtp.write
            call.peer, person.peer, call.bridged = person, call, True
            log.info("call %s: bridged to the person leg %s", call.gw_id, person.gw_id)
            with contextlib.suppress(Exception):
                await ws.send_str(json.dumps({"event": "TRANSFER_RESULT", "status": "connected", "sip_status": status}))
                await ws.close()
            return
        result = {486: "busy", 600: "busy", 603: "busy"}.get(status, "no_answer" if status in (408, 480, 487) else "failed")
        with contextlib.suppress(Exception):
            await ws.send_str(json.dumps({"event": "TRANSFER_RESULT", "status": result, "sip_status": status}))

    # ---- talking to the engine ------------------------------------------------------

    async def _engine_post(self, path: str, payload: dict[str, Any], attempts: int = 3,
                           timeout: float = 8.0) -> dict[str, Any] | None:
        if not self.cfg.engine_url or self._http is None:
            return None
        body = json.dumps(payload).encode()
        for attempt in range(attempts):
            try:
                async with self._http.post(
                    self.cfg.engine_url + path, data=body,
                    headers={"Content-Type": "application/json", signing.HEADER: signing.sign(self.cfg.secret, body)},
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    if resp.status < 300:
                        return await resp.json()
                    log.warning("engine %s answered %d", path, resp.status)
                    if resp.status < 500:
                        return None
            except Exception as exc:  # noqa: BLE001
                log.warning("engine %s failed (%s)", path, exc.__class__.__name__)
            if attempt + 1 < attempts:
                await asyncio.sleep(0.5 * (attempt + 1))
        return None

    async def _post_event(self, call: Call, type_: str, **fields: Any) -> None:
        if not call.engine_call_id:
            return
        await self._engine_post("/sip/events", {
            "call_id": call.engine_call_id, "gateway_call_id": call.gw_id, "type": type_, **fields,
        })

    # ---- control API (the engine calls these) -----------------------------------------

    async def _signed_json(self, request: web.Request) -> dict[str, Any]:
        body = await request.read()
        if not signing.verify(self.cfg.secret, request.headers.get(signing.HEADER), body):
            raise web.HTTPUnauthorized(text="bad signature")
        try:
            data = json.loads(body)
        except ValueError as exc:
            raise web.HTTPBadRequest(text="not JSON") from exc
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="not an object")
        return data

    async def _http_dial(self, request: web.Request) -> web.Response:
        data = await self._signed_json(request)
        to, caller_id = str(data.get("to") or ""), str(data.get("caller_id") or "")
        if not (normalise_indian(to).startswith("91") and len(normalise_indian(to)) == 12) or not caller_id:
            raise web.HTTPUnprocessableEntity(text="to must be an Indian number and caller_id is required")
        if self.active() >= self.cfg.max_calls:
            raise web.HTTPServiceUnavailable(text="gateway full")
        if self.cfg.auth_mode == "register" and not self.registered:
            raise web.HTTPServiceUnavailable(text="trunk not registered")
        call = self.dial(to, caller_id, engine_call_id=str(data.get("call_id") or ""), ws_url=str(data.get("ws_url") or ""),
                         ring_timeout=int(data.get("ring_timeout") or self.cfg.ring_timeout))
        return web.json_response({"gateway_call_id": call.gw_id, "sip_call_id": call.sip_call_id}, status=202)

    async def _http_hangup(self, request: web.Request) -> web.Response:
        data = await self._signed_json(request)
        target = str(data.get("call_id") or "")
        for call in list(self.calls.values()):
            if call.engine_call_id == target and call.state != "ended":
                if call.state == "answered":
                    await self.hangup(call, "admin_hangup")
                elif call.invite is not None and call.direction == "out":
                    await self._cancel_outbound(call, call.invite)
                return web.json_response({"ok": True})
        raise web.HTTPNotFound(text="no such live call")

    async def _http_health(self, _request: web.Request) -> web.Response:
        return web.json_response({
            "ok": True, "trunk_reachable": self.trunk_ok, "registered": self.registered,
            "active_calls": self.active(), "max_calls": self.cfg.max_calls, "free_rtp_ports": len(self._free_ports),
        })

    # ---- trunk keepalive and registration --------------------------------------------------

    async def _transaction(self, msg: SipMessage, timeout: float = TIMER_B) -> SipMessage | None:
        """Send a non-INVITE request outside a dialog and wait for its final response."""
        queue: asyncio.Queue = asyncio.Queue()
        self.pending[msg.call_id] = queue
        done = asyncio.Event()
        data = self.send(msg, self.cfg.trunk_addr)
        retx = asyncio.create_task(self._retransmit(data, self.cfg.trunk_addr, done, cap=T2, limit=timeout))
        try:
            loop = asyncio.get_running_loop()
            end = loop.time() + timeout
            while loop.time() < end:
                try:
                    resp = await asyncio.wait_for(queue.get(), end - loop.time())
                except TimeoutError:
                    return None
                done.set()
                if resp.status >= 200:
                    return resp
            return None
        finally:
            retx.cancel()
            self.pending.pop(msg.call_id, None)

    def _oneoff(self, method: str, uri: str, user: str, extra: list[tuple[str, str]] | None = None,
                call_id: str | None = None, cseq: int = 1) -> SipMessage:
        host = self.cfg.trunk_domain or self.cfg.trunk_host
        msg = SipMessage(f"{method} {uri} SIP/2.0")
        msg.add("Via", f"SIP/2.0/UDP {self.cfg.public_ip}:{self.cfg.sip_port};branch={new_branch()};rport")
        msg.add("Max-Forwards", "70")
        msg.add("From", f"<sip:{user}@{host}>;tag={new_tag()}")
        msg.add("To", f"<sip:{user}@{host}>")
        msg.add("Call-ID", call_id or new_call_id(self.cfg.public_ip))
        msg.add("CSeq", f"{cseq} {method}")
        for k, v in extra or []:
            msg.add(k, v)
        msg.add("User-Agent", "sangam-sipgw")
        return msg

    async def _options_loop(self) -> None:
        """Ping the SBC (what Asterisk calls qualify), for /health and the logs."""
        while True:
            uri = f"sip:{self.cfg.trunk_domain or self.cfg.trunk_host}:{self.cfg.trunk_port}"
            resp = await self._transaction(self._oneoff("OPTIONS", uri, "sangam"), timeout=5.0)
            ok = resp is not None
            if ok != self.trunk_ok:
                log.info("trunk %s", "reachable" if ok else "NOT reachable")
            self.trunk_ok = ok
            await asyncio.sleep(self.cfg.options_interval)

    async def _register_loop(self) -> None:
        host = self.cfg.trunk_domain or self.cfg.trunk_host
        call_id, cseq = new_call_id(self.cfg.public_ip), 1
        while True:
            uri = f"sip:{host}"
            contact = [("Contact", f"<sip:{self.cfg.username}@{self.cfg.public_ip}:{self.cfg.sip_port}>"),
                       ("Expires", str(self.cfg.register_expires))]
            resp = await self._transaction(self._oneoff("REGISTER", uri, self.cfg.username, contact, call_id, cseq))
            cseq += 1
            if resp is not None and resp.status in (401, 407):
                hdr = "WWW-Authenticate" if resp.status == 401 else "Proxy-Authenticate"
                value = digest.answer(resp.get(hdr) or "", method="REGISTER", uri=uri,
                                      username=self.cfg.username, password=self.cfg.password)
                auth = ("Authorization" if resp.status == 401 else "Proxy-Authorization", value)
                resp = await self._transaction(self._oneoff("REGISTER", uri, self.cfg.username, [*contact, auth], call_id, cseq))
                cseq += 1
            self.registered = resp is not None and 200 <= resp.status < 300
            log.info("REGISTER %s", "ok" if self.registered else f"failed ({resp.status if resp else 'timeout'})")
            await asyncio.sleep(self.cfg.register_expires * 0.8 if self.registered else 30)


async def run(cfg: Config) -> None:
    gw = Gateway(cfg)
    await gw.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    log.info("stopping: hanging up live calls")
    await gw.stop()


def main() -> None:
    logging.basicConfig(level=os.getenv("SIPGW_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = Config.from_env()
    missing = [n for n, v in {"SIPGW_TRUNK_HOST": cfg.trunk_host, "SIPGW_ENGINE_URL": cfg.engine_url,
                              "SIP_GATEWAY_SECRET": cfg.secret, "SIPGW_PUBLIC_IP": cfg.public_ip}.items() if not v]
    if missing:
        raise SystemExit(f"missing: {', '.join(missing)}")
    asyncio.run(run(cfg))


if __name__ == "__main__":
    main()

__all__ = ["Call", "Config", "Gateway", "RtpSession", "main", "uri_user"]
