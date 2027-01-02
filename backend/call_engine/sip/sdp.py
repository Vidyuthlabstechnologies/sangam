"""SDP offer/answer (RFC 3264) for G.711 audio, the codec Indian trunks carry.

The gateway forwards G.711 as it comes; the engine decodes it. Static payload
types only: 0 PCMU (mu-law), 8 PCMA (A-law), plus RFC 4733 telephone-event
for keypad digits. Most Indian trunks want A-law; ask the operator.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

STATIC = {"PCMU": 0, "PCMA": 8}
NAMES = {0: "PCMU", 8: "PCMA"}
# What the engine's media websocket calls each codec (chan_websocket names).
WIRE_FORMAT = {"PCMU": "ulaw", "PCMA": "alaw"}
DEFAULT_TE_PT = 101


@dataclass
class Media:
    address: str
    port: int
    payloads: list[int] = field(default_factory=list)
    rtpmap: dict[int, str] = field(default_factory=dict)
    direction: str = "sendrecv"
    ptime: int = 20

    def codec_name(self, pt: int) -> str:
        return (self.rtpmap.get(pt, "").split("/")[0] or NAMES.get(pt, "")).upper()

    @property
    def telephone_event(self) -> int | None:
        for pt, name in self.rtpmap.items():
            if name.lower().startswith("telephone-event/8000"):
                return pt
        return None


def parse(body: bytes | str) -> Media | None:
    """The first audio m= line of an SDP body, or None."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    session_addr = ""
    media: Media | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if len(line) < 2 or line[1] != "=":
            continue
        kind, value = line[0], line[2:]
        if kind == "c":
            addr = value.split()[-1].split("/")[0]
            if media is None:
                session_addr = addr
            else:
                media.address = addr
        elif kind == "m":
            if media is not None:
                break  # only the first audio stream
            parts = value.split()
            if parts[0] != "audio" or len(parts) < 4:
                continue
            media = Media(address=session_addr, port=int(parts[1]),
                          payloads=[int(p) for p in parts[3:] if p.isdigit()])
        elif kind == "a" and media is not None:
            if value.startswith("rtpmap:"):
                pt, _, name = value[7:].partition(" ")
                if pt.isdigit():
                    media.rtpmap[int(pt)] = name.strip()
            elif value.startswith("ptime:"):
                try:
                    media.ptime = int(value[6:])
                except ValueError:
                    pass
            elif value in ("sendrecv", "sendonly", "recvonly", "inactive"):
                media.direction = value
        elif kind == "a" and value in ("sendrecv", "sendonly", "recvonly", "inactive"):
            pass
    return media


def choose(offer: Media, prefs: list[str]) -> tuple[str, int] | None:
    """The first codec in our preference the offer carries: (name, payload type)."""
    for name in prefs:
        for pt in offer.payloads:
            if offer.codec_name(pt) == name.upper():
                return name.upper(), pt
    return None


def build(ip: str, port: int, codecs: list[tuple[str, int]], te_pt: int | None = DEFAULT_TE_PT,
          session_id: int | None = None, version: int = 1, direction: str = "sendrecv") -> bytes:
    """An SDP offer (several codecs) or answer (one)."""
    sid = session_id or int(time.time())
    pts = [str(pt) for _, pt in codecs] + ([str(te_pt)] if te_pt is not None else [])
    lines = [
        "v=0",
        f"o=sangam {sid} {version} IN IP4 {ip}",
        "s=sangam",
        f"c=IN IP4 {ip}",
        "t=0 0",
        f"m=audio {port} RTP/AVP {' '.join(pts)}",
    ]
    for name, pt in codecs:
        lines.append(f"a=rtpmap:{pt} {name}/8000")
    if te_pt is not None:
        lines.append(f"a=rtpmap:{te_pt} telephone-event/8000")
        lines.append(f"a=fmtp:{te_pt} 0-16")
    lines += ["a=ptime:20", f"a={direction}"]
    return ("\r\n".join(lines) + "\r\n").encode()
