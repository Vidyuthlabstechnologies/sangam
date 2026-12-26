"""RTP packets (RFC 3550) and RFC 4733 keypad events. 20 ms of G.711 = 160 bytes."""

from __future__ import annotations

import struct
from dataclasses import dataclass

FRAME_BYTES = 160  # 20 ms at 8 kHz, one byte a sample
FRAME_SECONDS = 0.02
# The G.711 byte for silence.
SILENCE = {"PCMU": 0xFF, "PCMA": 0xD5}
DTMF_EVENTS = "0123456789*#ABCD"


@dataclass
class RtpPacket:
    payload_type: int
    sequence: int
    timestamp: int
    ssrc: int
    payload: bytes
    marker: bool = False


def parse(data: bytes) -> RtpPacket | None:
    """An RTP packet, or None for anything that is not one (RTCP, STUN, junk)."""
    if len(data) < 12 or data[0] >> 6 != 2:
        return None
    b0, b1, seq, ts, ssrc = struct.unpack("!BBHII", data[:12])
    pt = b1 & 0x7F
    if 72 <= pt <= 76:  # RTCP sent to the RTP port
        return None
    offset = 12 + 4 * (b0 & 0x0F)
    if b0 & 0x10:  # header extension
        if len(data) < offset + 4:
            return None
        (length,) = struct.unpack("!H", data[offset + 2 : offset + 4])
        offset += 4 + 4 * length
    end = len(data)
    if b0 & 0x20:  # padding
        end -= data[-1]
    if offset > end:
        return None
    return RtpPacket(pt, seq, ts, ssrc, data[offset:end], bool(b1 & 0x80))


def build(pt: int, seq: int, ts: int, ssrc: int, payload: bytes, marker: bool = False) -> bytes:
    return struct.pack("!BBHII", 0x80, (0x80 if marker else 0) | (pt & 0x7F), seq & 0xFFFF,
                       ts & 0xFFFFFFFF, ssrc & 0xFFFFFFFF) + payload


def parse_dtmf(payload: bytes) -> tuple[str, bool, int] | None:
    """RFC 4733 telephone-event: (digit, end of event, duration in samples)."""
    if len(payload) < 4:
        return None
    event, flags, duration = struct.unpack("!BBH", payload[:4])
    if event >= len(DTMF_EVENTS):
        return None
    return DTMF_EVENTS[event], bool(flags & 0x80), duration
