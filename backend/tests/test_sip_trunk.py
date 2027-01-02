"""Direct operator SIP trunk: SIP parsing and routing, G.711, the gateway, the engine's /sip routes.

No test opens a network socket. The SIP gateway is driven with a fake UDP
transport; the gateway's control API, the backend and the engine are reached
through httpx.MockTransport / ASGITransport. The full path over real UDP
against an operator simulator is `python -m call_engine.sip.e2e` (see
deploy/sip-trunk/README.md), which needs ffmpeg and is not run in CI.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from call_engine import server
from call_engine.backend_client import BackendClient
from call_engine.costs import CallUsage, Rates, price
from call_engine.sip import digest, rtp, sdp, signing
from call_engine.sip.gateway import Call, Config, Gateway, RtpSession
from call_engine.sip.message import (
    called_numbers,
    caller_number,
    format_number,
    normalise_indian,
    parse,
    parse_name_addr,
    response,
    split_header,
    uri_user,
)

SECRET = "test-call-engine-secret"
GW_SECRET = "test-gateway-secret"
ADMIN = {"X-Call-Engine-Secret": SECRET}
BACKEND = "https://backend.example.in"
SBC = ("10.10.0.5", 5060)
DID = "918040000001"
OTHER_DID = "918040000002"

INVITE = (
    "INVITE sip:+918040000000@203.0.113.10:5060;user=phone SIP/2.0\r\n"
    "v: SIP/2.0/UDP 10.10.0.5:5060;branch=z9hG4bKabc123;rport\r\n"
    "Via: SIP/2.0/UDP 10.10.0.9:5060;branch=z9hG4bKedge, SIP/2.0/UDP 10.10.0.8;branch=z9hG4bKcore\r\n"
    "Max-Forwards: 69\r\n"
    'f: "Caller" <sip:09000000001@10.10.0.5;user=phone>;tag=from1\r\n'
    "t: <sip:918040000002@203.0.113.10>\r\n"
    "i: callid-1@10.10.0.5\r\n"
    "CSeq: 1 INVITE\r\n"
    "m: <sip:09000000001@10.10.0.5:5060>\r\n"
    "Record-Route: <sip:10.10.0.5;lr>\r\n"
    "P-Asserted-Identity: <tel:+919000000001>\r\n"
    "Diversion: <sip:+919000000050@10.10.0.5>;reason=unconditional;counter=1\r\n"
    "Subject: folded\r\n"
    " header\r\n"
    "c: application/sdp\r\n"
    "Content-Length: {length}\r\n"
    "\r\n"
)
OFFER = (
    "v=0\r\no=op 1 1 IN IP4 10.10.0.5\r\ns=-\r\nc=IN IP4 10.10.0.6\r\nt=0 0\r\n"
    "m=audio 40000 RTP/AVP 18 8 0 101\r\na=rtpmap:18 G729/8000\r\na=rtpmap:8 PCMA/8000\r\n"
    "a=rtpmap:0 PCMU/8000\r\na=rtpmap:101 telephone-event/8000\r\na=fmtp:101 0-16\r\na=ptime:20\r\na=sendrecv\r\n"
)


def _invite(body: str = OFFER, extra: str = "") -> bytes:
    head = INVITE.format(length=len(body.encode()))
    if extra:
        head = head.replace("Max-Forwards: 69\r\n", f"Max-Forwards: 69\r\n{extra}")
    return (head + body).encode()


# ---- SIP messages ---------------------------------------------------------------------


def test_parse_reads_compact_folded_and_comma_joined_headers():
    msg = parse(_invite())
    assert msg.is_request and msg.method == "INVITE"
    assert msg.call_id == "callid-1@10.10.0.5" and msg.cseq == (1, "INVITE")
    assert msg.from_tag == "from1" and msg.to_tag is None
    assert msg.branch == "z9hG4bKabc123"
    assert len(msg.get_all("Via")) == 3
    assert msg.get("Subject") == "folded header"
    assert msg.body.decode().startswith("v=0")


def test_name_addr_and_uri_users():
    na = parse_name_addr('"Front Desk" <sip:+918040000001@sbc.example;user=phone>;tag=xyz')
    assert (na.display, na.uri, na.params["tag"]) == ("Front Desk", "sip:+918040000001@sbc.example;user=phone", "xyz")
    assert uri_user(na.uri) == "+918040000001"
    assert uri_user("tel:+919000000001;phone-context=+91") == "+919000000001"
    assert uri_user("sip:sbc.example") == ""
    assert split_header('<sip:a@b>;x=1, "c, d" <sip:e@f>') == ["<sip:a@b>;x=1", '"c, d" <sip:e@f>']


@pytest.mark.parametrize("raw", ["+918040000001", "918040000001", "08040000001", "8040000001", "00918040000001",
                                 "tel:+91-80-4000-0001"])
def test_indian_numbers_normalise_to_91_digits(raw):
    assert normalise_indian(raw) == "918040000001"


def test_numbers_are_written_the_way_the_trunk_wants():
    assert format_number("+919000000001", "e164") == "+919000000001"
    assert format_number("+919000000001", "91") == "919000000001"
    assert format_number("+919000000001", "national") == "09000000001"
    assert format_number("+919000000001", "10") == "9000000001"


def test_called_numbers_most_specific_first_with_diversion_last():
    msg = parse(_invite(extra="P-Called-Party-ID: <sip:+918040000002@op>\r\nHistory-Info: <sip:+919000000051@op>;index=1\r\n"))
    got = called_numbers(msg)
    assert [(c["source"], c["number"]) for c in got] == [
        ("request_uri", "918040000000"),  # the pilot number
        ("to", "918040000002"),  # the DID; P-Called-Party-ID repeats it and is dropped
        ("diversion", "919000000050"),
        ("history_info", "919000000051"),
    ]
    # The caller: P-Asserted-Identity wins over From.
    assert caller_number(msg) == "919000000001"


def test_response_copies_the_dialog_headers_and_fills_received():
    req = parse(_invite())
    resp = parse(response(req, 180, to_tag="ourtag", received=("10.10.0.5", 5062)).to_bytes())
    assert resp.status == 180 and resp.call_id == req.call_id and resp.cseq == (1, "INVITE")
    assert resp.to_tag == "ourtag" and resp.from_tag == "from1"
    vias = resp.get_all("Via")
    assert len(vias) == 3 and "rport=5062" in vias[0] and "received=10.10.0.5" in vias[0]
    assert resp.get_all("Record-Route") == ["<sip:10.10.0.5;lr>"]


# ---- SDP, RTP, digest, signing -----------------------------------------------------------


def test_sdp_offer_answer_picks_g711_in_our_order():
    offer = sdp.parse(OFFER)
    assert offer is not None and (offer.address, offer.port) == ("10.10.0.6", 40000)
    assert offer.telephone_event == 101
    assert sdp.choose(offer, ["PCMA", "PCMU"]) == ("PCMA", 8)
    assert sdp.choose(offer, ["PCMU", "PCMA"]) == ("PCMU", 0)
    assert sdp.choose(sdp.parse(OFFER.replace(" 8 0 101", " 101")), ["PCMA", "PCMU"]) is None
    answer = sdp.parse(sdp.build("203.0.113.10", 10002, [("PCMA", 8)]))
    assert answer is not None and answer.payloads == [8, 101] and answer.port == 10002
    assert answer.codec_name(8) == "PCMA" and answer.address == "203.0.113.10"


def test_rtp_round_trip_and_header_extensions():
    pkt = rtp.parse(rtp.build(8, 65535, 2**32 - 1, 1234, b"\xd5" * 160, marker=True))
    assert pkt is not None and (pkt.payload_type, pkt.sequence, pkt.ssrc, pkt.marker) == (8, 65535, 1234, True)
    assert pkt.payload == b"\xd5" * 160
    # One CSRC, a one-word extension, 3 bytes of padding.
    raw = bytes([0x80 | 0x20 | 0x10 | 0x01, 0]) + b"\x00\x01" + b"\x00" * 8 + b"\x00\x00\x00\x09"
    raw += b"\xbe\xde\x00\x01" + b"\x01\x02\x03\x04" + b"abcd" + b"\x00\x00\x03"
    pkt = rtp.parse(raw)
    assert pkt is not None and pkt.payload == b"abcd"
    assert rtp.parse(b"\x80\xc8" + b"\x00" * 10) is None  # RTCP sender report
    assert rtp.parse(b"junk") is None
    assert rtp.parse_dtmf(bytes([11, 0x80, 0x03, 0x20])) == ("#", True, 800)


def test_digest_matches_rfc2617_vector_and_round_trips():
    challenge = 'Digest realm="testrealm@host.com", qop="auth", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="5ccc069c403ebaf9f0171e9517f40e41"'
    value = digest.answer(challenge, method="GET", uri="/dir/index.html", username="Mufasa",
                          password="Circle Of Life", cnonce="0a4f113b")
    assert 'response="6629fae49393a05397450978507c4ef1"' in value
    assert digest.check(value, method="GET", password="Circle Of Life", realm="testrealm@host.com",
                        nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093")
    assert not digest.check(value, method="GET", password="wrong", realm="testrealm@host.com",
                            nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093")
    plain = digest.answer('Digest realm="op", nonce="n1"', method="INVITE", uri="sip:x@op", username="u", password="p")
    assert "qop" not in plain and digest.check(plain, method="INVITE", password="p", realm="op", nonce="n1")


def test_signature_binds_body_and_time():
    body = b'{"call_id": "c1"}'
    header = signing.sign(GW_SECRET, body, now=1_000_000)
    assert signing.verify(GW_SECRET, header, body, now=1_000_100)
    assert not signing.verify(GW_SECRET, header, body + b" ", now=1_000_100)
    assert not signing.verify("other", header, body, now=1_000_100)
    assert not signing.verify(GW_SECRET, header, body, now=1_000_000 + 301)
    assert not signing.verify(GW_SECRET, None, body) and not signing.verify("", header, body)


def test_sip_calls_are_priced_in_operator_pulses():
    usage = CallUsage(call_seconds=70, billed_phone_seconds=70, carrier="sip")
    rates = Rates(sip_per_minute=0.5, sip_pulse_seconds=60)
    assert price(usage, rates).phone == pytest.approx(1.0)  # 70 s -> 2 pulses of 60 s
    plivo = CallUsage(call_seconds=70, billed_phone_seconds=90)
    assert price(plivo, rates).phone == pytest.approx(0.57)


# ---- G.711 on the engine's media socket -------------------------------------------------------


def _pcm_tone(rate: int, seconds: float, freq: float = 440.0) -> bytes:
    np = pytest.importorskip("numpy")
    t = np.arange(int(rate * seconds)) / rate
    return (np.sin(2 * np.pi * freq * t) * 8000).astype(np.int16).tobytes()


@pytest.mark.parametrize("fmt", ["alaw", "ulaw"])
def test_g711_round_trip_keeps_the_signal(fmt):
    pytest.importorskip("pipecat")
    np = pytest.importorskip("numpy")
    from call_engine.media_ws import decode, encode

    pcm = _pcm_tone(8000, 0.1)
    wire = encode(fmt, pcm)
    assert len(wire) == len(pcm) // 2  # one byte a sample
    back = np.frombuffer(decode(fmt, wire), dtype=np.int16).astype(float)
    orig = np.frombuffer(pcm, dtype=np.int16).astype(float)
    snr = 10 * np.log10((orig**2).sum() / ((orig - back) ** 2).sum())
    assert snr > 30  # G.711 is about 38 dB on a clean tone


@pytest.mark.asyncio
async def test_media_serializer_frames_both_ways():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import (
        EndFrame,
        InputAudioRawFrame,
        InputDTMFFrame,
        InterruptionFrame,
        OutputAudioRawFrame,
    )

    from call_engine.media_ws import MediaSocketSerializer

    seen: list[dict] = []
    ser = MediaSocketSerializer("alaw", on_control=seen.append)
    # The pipeline runs at the wire's 8 kHz; the transport passes that in at setup.
    await ser.setup(SimpleNamespace(audio_in_sample_rate=8000))  # type: ignore[arg-type]
    out = await ser.serialize(OutputAudioRawFrame(audio=_pcm_tone(8000, 0.02), sample_rate=8000, num_channels=1))
    assert len(out) == 1 and isinstance(out[0], bytes) and len(out[0]) == 160
    frames = await ser.deserialize(b"\xd5" * 160)
    assert len(frames) == 1 and isinstance(frames[0], InputAudioRawFrame) and len(frames[0].audio) == 320
    assert await ser.serialize(InterruptionFrame()) == [json.dumps({"command": "FLUSH_MEDIA"})]
    dtmf = await ser.deserialize(json.dumps({"event": "DTMF_END", "digit": "5"}))
    assert isinstance(dtmf[0], InputDTMFFrame)
    await ser.deserialize(json.dumps({"event": "TRANSFER_RESULT", "status": "busy"}))
    assert seen == [{"event": "TRANSFER_RESULT", "status": "busy"}]
    assert await ser.serialize(EndFrame()) == [json.dumps({"command": "HANGUP"})]
    assert await ser.serialize(EndFrame()) == []  # once
    quiet = MediaSocketSerializer("ulaw")
    quiet._params.auto_hang_up = False  # a handover is moving the call
    assert await quiet.serialize(EndFrame()) == []
    with pytest.raises(ValueError):
        MediaSocketSerializer("g729")


# ---- the gateway (no sockets) -------------------------------------------------------------------


class FakeUDP:
    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []

    def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
        self.sent.append((data, addr))

    def close(self) -> None:
        pass

    def messages(self):
        return [parse(d) for d, _ in self.sent]


def _gateway(**kw) -> tuple[Gateway, FakeUDP]:
    cfg = Config(public_ip="203.0.113.10", trunk_host=SBC[0], allow_ips={SBC[0]}, engine_url="", secret=GW_SECRET, **kw)
    gw = Gateway(cfg, http=object())  # type: ignore[arg-type] - never used: no engine URL
    udp = FakeUDP()
    gw.connection_made(udp)  # type: ignore[arg-type]
    return gw, udp


def test_gateway_config_from_env(monkeypatch):
    monkeypatch.setenv("SIPGW_TRUNK_HOST", "10.10.0.5")
    monkeypatch.setenv("SIPGW_TRUNK_ALLOW_IPS", "10.10.0.5, 10.10.0.6")
    monkeypatch.setenv("SIPGW_RTP_PORTS", "12000-12100")
    monkeypatch.setenv("SIPGW_CODECS", "pcmu,pcma")
    monkeypatch.setenv("SIPGW_NUMBER_STYLE", "national")
    cfg = Config.from_env()
    assert cfg.allow_ips == {"10.10.0.5", "10.10.0.6"} and cfg.rtp_ports == (12000, 12100)
    assert cfg.codecs == ["PCMU", "PCMA"] and cfg.number_style == "national" == cfg.caller_id_style
    assert cfg.trunk_domain == "10.10.0.5" and cfg.auth_mode == "ip"


@pytest.mark.asyncio
async def test_gateway_ignores_sip_from_anyone_but_the_operator():
    gw, udp = _gateway()
    gw.datagram_received(_invite(), ("198.51.100.7", 5060))
    assert udp.sent == [] and gw.calls == {}


@pytest.mark.asyncio
async def test_gateway_answers_options_and_refuses_calls_without_g711():
    gw, udp = _gateway()
    options = (
        b"OPTIONS sip:203.0.113.10 SIP/2.0\r\nVia: SIP/2.0/UDP 10.10.0.5;branch=z9hG4bKo1\r\n"
        b"From: <sip:op@10.10.0.5>;tag=o\r\nTo: <sip:203.0.113.10>\r\nCall-ID: opt-1\r\nCSeq: 7 OPTIONS\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    gw.datagram_received(options, SBC)
    gw.datagram_received(_invite(OFFER.replace(" 8 0 101", " 101")), SBC)
    statuses = [m.status for m in udp.messages()]
    assert statuses == [200, 488]  # never 100/180/200 for a call we cannot carry
    for t in list(gw._tasks):
        t.cancel()


@pytest.mark.asyncio
async def test_gateway_refuses_unanswered_when_the_engine_has_no_line(monkeypatch):
    gw, udp = _gateway()
    asked: list[dict] = []

    async def engine_post(path: str, payload: dict, **_kw: Any) -> dict | None:
        asked.append({"path": path, **payload})
        return {"accept": False, "reason": "unknown_number", "sip_status": 404}

    monkeypatch.setattr(gw, "_engine_post", engine_post)
    gw.datagram_received(_invite(), SBC)
    await asyncio.sleep(0.05)
    assert [m.status for m in udp.messages()] == [100, 180, 404]
    assert asked[0]["path"] == "/sip/inbound"
    assert [c["number"] for c in asked[0]["called"]] == ["918040000000", "918040000002"]
    assert [c["number"] for c in asked[0]["forwarded_from"]] == ["919000000050"]
    assert asked[0]["from"] == "919000000001" and asked[0]["codec"] == "PCMA"
    call = next(iter(gw.calls.values()))
    assert call.state == "ended" and call.answered_at is None
    for c in gw.calls.values():
        for t in list(c.tasks):
            t.cancel()
    for t in list(gw._tasks):
        t.cancel()


@pytest.mark.asyncio
async def test_rtp_session_latches_and_keeps_a_steady_stream():
    session = RtpSession(10000, "PCMA", 8, 101, ("10.10.0.6", 40000), {SBC[0]})
    udp = FakeUDP()
    session.connection_made(udp)  # type: ignore[arg-type]
    got: list[bytes] = []
    digits: list[str] = []
    session.on_audio, session.on_dtmf = got.append, digits.append
    session.datagram_received(rtp.build(8, 1, 160, 9, b"\x01" * 160), ("198.51.100.7", 40000))  # not the operator
    session.datagram_received(rtp.build(8, 2, 320, 9, b"\x02" * 160), ("10.10.0.6", 40002))  # media from the SDP address
    session.datagram_received(rtp.build(101, 3, 480, 9, bytes([5, 0x80, 0, 160])), ("10.10.0.6", 40002))
    session.datagram_received(rtp.build(101, 4, 480, 9, bytes([5, 0x80, 0, 160])), ("10.10.0.6", 40002))  # end repeated
    assert got == [b"\x02" * 160] and digits == ["5"] and session.rx_dropped == 1
    assert session.remote == ("10.10.0.6", 40002)  # symmetric RTP: answer where it came from
    session.write(b"\x55" * 200)
    session.start()
    await asyncio.sleep(0.13)
    session.close()
    sent = [p for p in (rtp.parse(d) for d, _ in udp.sent) if p is not None]
    assert len(sent) >= 4 and all(len(p.payload) == 160 for p in sent)
    assert sent[0].payload == b"\x55" * 160 and sent[0].marker
    # The last 40 bytes wait one tick for more audio, then go out padded with A-law silence.
    assert sent[1].payload == b"\xd5" * 160
    assert sent[2].payload == b"\x55" * 40 + b"\xd5" * 120
    assert sent[3].payload == b"\xd5" * 160
    assert all(b.sequence == (a.sequence + 1) & 0xFFFF and b.timestamp - a.timestamp == 160 for a, b in itertools.pairwise(sent))


@pytest.mark.asyncio
async def test_gateway_dial_offers_our_did_and_answers_a_digest_challenge():
    gw, udp = _gateway(username="trunkuser", password="trunkpass", caller_id_style="91", number_style="national")
    call = gw.dial("+919000000002", "+918040000001", engine_call_id="c1", ws_url="ws://e/sip/ws", ring_timeout=2)
    await asyncio.sleep(0.01)
    invite = udp.messages()[0]
    assert invite.uri == f"sip:09000000002@{SBC[0]}"
    assert uri_user(parse_name_addr(invite.get("From") or "").uri) == "918040000001"
    assert "918040000001" in (invite.get("P-Asserted-Identity") or "")
    offer = sdp.parse(invite.body)
    assert offer is not None and offer.payloads == [8, 0, 101] and offer.address == "203.0.113.10"
    challenge = response(invite, 407, to_tag="x", headers=[("Proxy-Authenticate", 'Digest realm="op", nonce="n9"')])
    gw.datagram_received(challenge.to_bytes(), SBC)
    await asyncio.sleep(0.02)
    msgs = udp.messages()
    assert [m.method for m in msgs[:3]] == ["INVITE", "ACK", "INVITE"]
    retry = msgs[2]
    assert retry.cseq == (2, "INVITE") and retry.branch != invite.branch
    assert digest.check(retry.get("Proxy-Authorization") or "", method="INVITE", password="trunkpass", realm="op", nonce="n9")
    busy = response(retry, 486, to_tag="y")
    gw.datagram_received(busy.to_bytes(), SBC)
    assert call.final is not None and await asyncio.wait_for(call.final, 1) == 486
    await asyncio.sleep(0.01)
    assert udp.messages()[-1].method == "ACK" and call.state == "ended" and call.cause == "busy"
    for t in list(call.tasks) + list(gw._tasks):
        t.cancel()


def test_call_answered_seconds():
    c = Call(gw_id="g", direction="in", sip_call_id="x", local_tag="t")
    assert c.answered_seconds == 0.0
    c.answered_at, c.ended_at = 100.0, 107.5
    assert c.answered_seconds == 7.5


# ---- the engine's /sip routes --------------------------------------------------------------------


class FakeBackend:
    def __init__(self, lines: dict[str, dict] | None = None, reply: dict | None = None):
        self.lines = lines or {}
        self.reply = reply or {}
        self.lookups: list[str] = []
        self.registered: list[dict] = []
        self.events: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/internal/lines/by-number/"):
            n = path.rsplit("/", 1)[1]
            self.lookups.append(n)
            return httpx.Response(200, json=self.lines[n]) if n in self.lines else httpx.Response(404, json={"detail": "x"})
        if path == "/internal/calls":
            body = json.loads(request.content)
            self.registered.append(body)
            runtime = {"agent_id": body["agent_id"], "system_prompt": "p", "opening_line": "Hello, an AI assistant.",
                       "direction": body["direction"], "language": "en", "max_call_seconds": 120}
            return httpx.Response(200, json={"call_id": f"bc-{len(self.registered)}", "runtime": runtime, **self.reply})
        if path.endswith("/events"):
            self.events.extend(json.loads(request.content)["events"])
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    def client(self) -> BackendClient:
        return BackendClient(BACKEND, SECRET, transport=httpx.MockTransport(self.handler))


LINES = {
    DID: {"line_id": "l1", "tenant_id": "clinic", "agent_id": "agent-clinic", "enabled": True},
    OTHER_DID: {"line_id": "l2", "tenant_id": "realty", "agent_id": "agent-realty", "enabled": True},
}


def _settings(**kw) -> server.Settings:
    base: dict[str, Any] = {
        "sarvam_api_key": "sk", "public_url": "https://engine.example.in", "secret": SECRET, "backend_url": BACKEND,
        "sip_gateway_url": "http://10.160.0.2:8088", "sip_gateway_secret": GW_SECRET,
        "sip_caller_ids": ["+" + DID, "+" + OTHER_DID],
    }
    base.update(kw)
    return server.Settings(**base)


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _gw_headers(body: dict) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(body).encode()
    return raw, {"Content-Type": "application/json", signing.HEADER: signing.sign(GW_SECRET, raw)}


def _inbound_body(called: list[str], forwarded: list[str] | None = None) -> dict:
    return {
        "gateway_call_id": "gw-1", "from": "919000000001", "codec": "PCMA",
        "called": [{"source": "request_uri", "number": n} for n in called],
        "forwarded_from": [{"source": "diversion", "number": n} for n in forwarded or []],
    }


@pytest.fixture
def daytime(monkeypatch):
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)


@pytest.mark.asyncio
async def test_sip_inbound_needs_the_gateway_signature():
    app = server.create_app(_settings(), backend=FakeBackend(LINES).client())
    async with _client(app) as c:
        raw, headers = _gw_headers(_inbound_body([DID]))
        r = await c.post("/sip/inbound", content=raw, headers={**headers, signing.HEADER: signing.sign("wrong", raw)})
        assert r.status_code == 401
        r = await c.post("/sip/inbound", content=raw, headers={"Content-Type": "application/json"})
        assert r.status_code == 401


@pytest.mark.asyncio
async def test_sip_inbound_picks_the_line_by_did_skipping_the_pilot():
    fake = FakeBackend(LINES)
    app = server.create_app(_settings(), backend=fake.client())
    async with _client(app) as c:
        raw, headers = _gw_headers(_inbound_body(["918040000000", OTHER_DID], forwarded=["919000000050"]))
        r = await c.post("/sip/inbound", content=raw, headers=headers)
    data = r.json()
    assert r.status_code == 200 and data["accept"] is True and data["agent_id"] == "agent-realty" and data["line"] == OTHER_DID
    assert fake.lookups == ["918040000000", OTHER_DID]
    reg = fake.registered[0]
    assert (reg["direction"], reg["to_number"], reg["from_number"]) == ("inbound", "+" + OTHER_DID, "+919000000001")
    assert reg["carrier"] == "sip" and reg["line_id"] == "l2" and reg["forwarded_from"] == "+919000000050"
    call_id = data["call_id"]
    assert data["ws_url"].startswith("wss://engine.example.in/sip/ws?call=" + call_id)
    rec = app.state.calls[call_id]
    assert rec.carrier == "sip" and rec.caller_id == "+" + OTHER_DID and rec.usage.carrier == "sip"


@pytest.mark.asyncio
async def test_sip_inbound_falls_back_to_the_diversion_number():
    fake = FakeBackend(LINES)
    app = server.create_app(_settings(), backend=fake.client())
    async with _client(app) as c:
        raw, headers = _gw_headers(_inbound_body(["918040000000"], forwarded=[DID]))
        r = await c.post("/sip/inbound", content=raw, headers=headers)
    assert r.json()["agent_id"] == "agent-clinic" and fake.lookups == ["918040000000", DID]


@pytest.mark.asyncio
async def test_sip_inbound_inline_line_needs_no_backend():
    lines = server.parse_lines(json.dumps({DID: {"business": "ML", "language": "hi", "instructions": "x"}}))
    app = server.create_app(_settings(lines=lines, backend_url=""), backend=BackendClient("", ""))
    async with _client(app) as c:
        raw, headers = _gw_headers(_inbound_body([DID]))
        r = await c.post("/sip/inbound", content=raw, headers=headers)
    assert r.json()["accept"] is True
    rec = app.state.calls[r.json()["call_id"]]
    assert rec.agent is not None and rec.runtime.inline and rec.direction == "inbound"


@pytest.mark.asyncio
async def test_sip_inbound_refuses_unknown_disabled_or_full():
    lines = {**LINES, OTHER_DID: {**LINES[OTHER_DID], "enabled": False}}
    app = server.create_app(_settings(max_active_calls=1), backend=FakeBackend(lines).client())
    async with _client(app) as c:
        for called, expect in (([UNKNOWN := "918040009999"], 404), ([OTHER_DID], 404)):
            raw, headers = _gw_headers(_inbound_body(called))
            data = (await c.post("/sip/inbound", content=raw, headers=headers)).json()
            assert data == {"accept": False, "reason": "unknown_number", "sip_status": expect}, UNKNOWN
        raw, headers = _gw_headers(_inbound_body([DID]))
        assert (await c.post("/sip/inbound", content=raw, headers=headers)).json()["accept"] is True
        data = (await c.post("/sip/inbound", content=raw, headers=headers)).json()
    assert data["accept"] is False and data["sip_status"] == 486


class FakeGateway:
    def __init__(self, status_code: int = 202):
        self.status_code = status_code
        self.dialled: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/dial"
        assert signing.verify(GW_SECRET, request.headers.get(signing.HEADER), request.content)
        self.dialled.append(json.loads(request.content))
        return httpx.Response(self.status_code, json={"gateway_call_id": "gw-9"})


@pytest.mark.asyncio
async def test_outbound_on_the_trunk_keeps_the_checks_and_dials_the_gateway(daytime, monkeypatch):
    fake, gw = FakeBackend(), FakeGateway()
    app = server.create_app(_settings(), backend=fake.client())
    app.state.sip_transport = httpx.MockTransport(gw.handler)
    body = {"to": "+919000000002", "agent_id": "agent-realty", "carrier": "sip"}
    async with _client(app) as c:
        assert (await c.post("/calls", json=body)).status_code == 401
        assert (await c.post("/calls", json={**body, "to": "+14155550100"}, headers=ADMIN)).status_code == 422
        assert (await c.post("/calls", json={**body, "carrier": "fax"}, headers=ADMIN)).status_code == 422
        assert (await c.post("/calls", json={**body, "from_number": "+918099999999"}, headers=ADMIN)).status_code == 422
        monkeypatch.setattr(server, "within_call_window", lambda now=None: False)
        assert (await c.post("/calls", json=body, headers=ADMIN)).status_code == 409
        monkeypatch.setattr(server, "within_call_window", lambda now=None: True)
        assert gw.dialled == [] and fake.registered == []
        r = await c.post("/calls", json={**body, "from_number": "+91 80400 00002"}, headers=ADMIN)
    assert r.status_code == 202 and r.json()["carrier"] == "sip"
    call_id = r.json()["call_id"]
    sent = gw.dialled[0]
    assert (sent["call_id"], sent["to"], sent["caller_id"]) == (call_id, "+919000000002", "+" + OTHER_DID)
    assert sent["ws_url"].startswith(f"wss://engine.example.in/sip/ws?call={call_id}&t=")
    assert fake.registered[0]["from_number"] == "+" + OTHER_DID and fake.registered[0]["carrier"] == "sip"
    rec = app.state.calls[call_id]
    assert rec.carrier == "sip" and rec.call_uuid == "gw-9" and rec.status == "dialling"


@pytest.mark.asyncio
async def test_outbound_follows_the_backends_carrier_and_caller_id(daytime):
    fake, gw = FakeBackend(reply={"carrier": "sip", "caller_id": "+" + DID}), FakeGateway()
    app = server.create_app(_settings(plivo_auth_id="MA", plivo_auth_token="t", plivo_from_number="918000000000"),
                            backend=fake.client())
    app.state.sip_transport = httpx.MockTransport(gw.handler)
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000002", "agent_id": "agent-clinic"}, headers=ADMIN)
    assert r.status_code == 202 and r.json()["carrier"] == "sip" and gw.dialled[0]["caller_id"] == "+" + DID


@pytest.mark.asyncio
async def test_outbound_sip_needs_the_gateway_and_slots(daytime):
    app = server.create_app(_settings(sip_gateway_url=""), backend=FakeBackend().client())
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000002", "agent_id": "a", "carrier": "sip"}, headers=ADMIN)
        assert r.status_code == 503 and "SIP_GATEWAY_URL" in r.text
        health = (await c.get("/health")).json()
        assert health["sip"]["ready"] is False
    gw = FakeGateway()
    app = server.create_app(_settings(max_active_calls=1), backend=FakeBackend().client())
    app.state.sip_transport = httpx.MockTransport(gw.handler)
    async with _client(app) as c:
        body = {"to": "+919000000002", "agent_id": "a", "carrier": "sip"}
        assert (await c.post("/calls", json=body, headers=ADMIN)).status_code == 202
        assert (await c.post("/calls", json=body, headers=ADMIN)).status_code == 429


@pytest.mark.asyncio
async def test_gateway_refusal_fails_the_call_and_reports_it(daytime):
    fake, gw = FakeBackend(), FakeGateway(status_code=503)
    app = server.create_app(_settings(), backend=fake.client())
    app.state.sip_transport = httpx.MockTransport(gw.handler)
    async with _client(app) as c:
        r = await c.post("/calls", json={"to": "+919000000002", "agent_id": "a", "carrier": "sip"}, headers=ADMIN)
    await app.state.drain_events()
    assert r.status_code == 502
    assert [e["type"] for e in fake.events] == ["ended"] and fake.events[0]["hangup_cause"] == "dial_failed"


@pytest.mark.asyncio
async def test_sip_events_report_answer_and_billed_pulses(daytime):
    fake, gw = FakeBackend(), FakeGateway()
    app = server.create_app(_settings(), backend=fake.client())
    app.state.sip_transport = httpx.MockTransport(gw.handler)
    async with _client(app) as c:
        call_id = (await c.post("/calls", json={"to": "+919000000002", "agent_id": "a", "carrier": "sip"},
                                headers=ADMIN)).json()["call_id"]
        for ev in ({"type": "ringing"}, {"type": "answered", "codec": "PCMA"}):
            raw, headers = _gw_headers({"call_id": call_id, "gateway_call_id": "gw-9", **ev})
            assert (await c.post("/sip/events", content=raw, headers=headers)).status_code == 200
        raw, headers = _gw_headers({"call_id": "nope", "type": "ended"})
        assert (await c.post("/sip/events", content=raw, headers=headers)).status_code == 404
        # The media socket opened and closed (as the WS route does), then the gateway says it ended.
        rec = app.state.calls[call_id]
        rec.stream_started = rec.stream_done = True
        raw, headers = _gw_headers({"call_id": call_id, "type": "ended", "answered": True, "duration_seconds": 61.2,
                                    "transfer_seconds": 20.0, "cause": "remote_hangup", "sip_status": 200})
        assert (await c.post("/sip/events", content=raw, headers=headers)).status_code == 200
    await app.state.drain_events()
    types = [e["type"] for e in fake.events]
    assert types == ["answered", "ended"]
    ended = fake.events[-1]
    # 61.2 s -> two 60 s pulses, plus the person leg's 20 s -> one pulse.
    assert ended["billed_phone_seconds"] == 180 and ended["carrier"] == "sip" and ended["hangup_cause"] == "remote_hangup"
    assert ended["cost_inr"]["phone"] == pytest.approx(1.2)
    assert app.state.calls[call_id].status == "completed"


@pytest.mark.asyncio
async def test_unanswered_sip_call_bills_nothing(daytime):
    fake, gw = FakeBackend(), FakeGateway()
    app = server.create_app(_settings(), backend=fake.client())
    app.state.sip_transport = httpx.MockTransport(gw.handler)
    async with _client(app) as c:
        call_id = (await c.post("/calls", json={"to": "+919000000002", "agent_id": "a", "carrier": "sip"},
                                headers=ADMIN)).json()["call_id"]
        raw, headers = _gw_headers({"call_id": call_id, "type": "ended", "answered": False, "duration_seconds": 0,
                                    "cause": "busy", "sip_status": 486})
        await c.post("/sip/events", content=raw, headers=headers)
    await app.state.drain_events()
    ended = fake.events[-1]
    assert ended["type"] == "ended" and ended["billed_phone_seconds"] == 0 and ended["hangup_cause"] == "busy"
    assert app.state.calls[call_id].status == "not_answered"


def test_sip_media_socket_checks_the_token_and_runs_the_pipeline(monkeypatch):
    pytest.importorskip("pipecat")
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from call_engine import bot, plivo

    seen: dict[str, Any] = {}

    async def fake_run(websocket, **kw):
        seen.update(kw)
        kw["on_control"]({"event": "TRANSFER_RESULT", "status": "connected"})
        await websocket.send_bytes(b"\xd5" * 160)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(bot, "run_media_call", fake_run)
    fake = FakeBackend(LINES)
    app = server.create_app(_settings(), backend=fake.client())
    with TestClient(app) as tc:
        raw, headers = _gw_headers(_inbound_body([DID]))
        call_id = tc.post("/sip/inbound", content=raw, headers=headers).json()["call_id"]
        with pytest.raises(WebSocketDisconnect), tc.websocket_connect(f"/sip/ws?call={call_id}&t=bad") as ws:
            ws.receive_bytes()
        token = plivo.call_token(SECRET, call_id)
        with tc.websocket_connect(f"/sip/ws?call={call_id}&t={token}", subprotocols=["media"]) as ws:
            assert ws.accepted_subprotocol == "media"
            ws.send_text(json.dumps({"event": "MEDIA_START", "format": "alaw", "channel_id": "gw-1"}))
            assert ws.receive_bytes() == b"\xd5" * 160
        deadline = time.monotonic() + 2
        while not app.state.calls[call_id].stream_done and time.monotonic() < deadline:
            time.sleep(0.02)
    assert seen["media_format"] == "alaw" and seen["call_id"] == call_id
    assert seen["agent"].agent_id == "agent-clinic" and seen["run_tool"] is not None
    rec = app.state.calls[call_id]
    assert rec.stream_done and rec.status == "completed" and rec.call_uuid == "gw-1"


def test_sip_media_socket_needs_media_start(monkeypatch):
    pytest.importorskip("pipecat")
    from starlette.testclient import TestClient

    from call_engine import plivo

    app = server.create_app(_settings(), backend=FakeBackend(LINES).client())
    with TestClient(app) as tc:
        raw, headers = _gw_headers(_inbound_body([DID]))
        call_id = tc.post("/sip/inbound", content=raw, headers=headers).json()["call_id"]
        token = plivo.call_token(SECRET, call_id)
        with tc.websocket_connect(f"/sip/ws?call={call_id}&t={token}") as ws:
            ws.send_text(json.dumps({"event": "MEDIA_START", "format": "g729"}))
            msg = ws.receive()
        assert msg["type"] == "websocket.close" and msg["code"] == 1003
