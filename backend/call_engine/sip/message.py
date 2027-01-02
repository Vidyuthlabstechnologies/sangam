"""SIP messages (RFC 3261): parse, build, and read the numbers a trunk sends.

Only what a trunk peer needs: requests and responses over UDP, compact header
names, name-addr values (`"Name" <sip:user@host;params>;tag=x`), and the
Indian number forms operators use in a URI user part (+91XXXXXXXXXX,
91XXXXXXXXXX, 0XXXXXXXXXX, XXXXXXXXXX).

Which number was called: operators differ. Most put the DID in the
Request-URI and To; some put a pilot number in the Request-URI and the DID in
To or P-Called-Party-ID. A call the business forwarded from its own number
arrives with the trunk DID in the Request-URI and the business's number in
Diversion (RFC 5806) or History-Info (RFC 7044). `called_numbers` returns all
of them in that order, so the engine can try each against its lines.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

COMPACT = {
    "i": "Call-ID", "f": "From", "t": "To", "v": "Via", "m": "Contact", "l": "Content-Length",
    "c": "Content-Type", "k": "Supported", "s": "Subject", "e": "Content-Encoding", "o": "Event",
    "r": "Refer-To", "b": "Referred-By", "x": "Session-Expires", "u": "Allow-Events",
}
# Headers that may be sent comma-joined and are read as several values.
MULTI = {"via", "route", "record-route", "contact", "diversion", "history-info"}
REASONS = {
    100: "Trying", 180: "Ringing", 183: "Session Progress", 200: "OK", 202: "Accepted",
    401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 407: "Proxy Authentication Required",
    408: "Request Timeout", 480: "Temporarily Unavailable", 481: "Call/Transaction Does Not Exist",
    486: "Busy Here", 487: "Request Terminated", 488: "Not Acceptable Here",
    500: "Server Internal Error", 503: "Service Unavailable", 603: "Decline",
}
ALLOW = "INVITE, ACK, BYE, CANCEL, OPTIONS, UPDATE, INFO"


class SipParseError(ValueError):
    pass


def canonical(name: str) -> str:
    name = name.strip()
    if len(name) == 1:
        return COMPACT.get(name.lower(), name)
    return name


@dataclass
class SipMessage:
    start: str
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""

    # ---- start line ----------------------------------------------------------------

    @property
    def is_request(self) -> bool:
        return not self.start.startswith("SIP/2.0")

    @property
    def method(self) -> str:
        if self.is_request:
            return self.start.split(" ", 1)[0].upper()
        return self.cseq[1]

    @property
    def uri(self) -> str:
        return self.start.split(" ")[1] if self.is_request else ""

    @property
    def status(self) -> int:
        if self.is_request:
            return 0
        try:
            return int(self.start.split(" ")[1])
        except (IndexError, ValueError) as exc:
            raise SipParseError(f"bad status line {self.start!r}") from exc

    @property
    def reason(self) -> str:
        parts = self.start.split(" ", 2)
        return parts[2] if not self.is_request and len(parts) > 2 else ""

    # ---- headers ---------------------------------------------------------------------

    def get(self, name: str, default: str | None = None) -> str | None:
        key = canonical(name).lower()
        for k, v in self.headers:
            if k.lower() == key:
                return v
        return default

    def get_all(self, name: str) -> list[str]:
        key = canonical(name).lower()
        values: list[str] = []
        for k, v in self.headers:
            if k.lower() == key:
                values.extend(split_header(v) if key in MULTI else [v])
        return values

    def set(self, name: str, value: str) -> None:
        self.remove(name)
        self.headers.append((canonical(name), value))

    def add(self, name: str, value: str) -> None:
        self.headers.append((canonical(name), value))

    def remove(self, name: str) -> None:
        key = canonical(name).lower()
        self.headers = [(k, v) for k, v in self.headers if k.lower() != key]

    @property
    def call_id(self) -> str:
        return self.get("Call-ID") or ""

    @property
    def cseq(self) -> tuple[int, str]:
        raw = (self.get("CSeq") or "").split()
        if len(raw) != 2:
            raise SipParseError("bad CSeq")
        return int(raw[0]), raw[1].upper()

    @property
    def from_tag(self) -> str | None:
        return header_param(self.get("From") or "", "tag")

    @property
    def to_tag(self) -> str | None:
        return header_param(self.get("To") or "", "tag")

    @property
    def branch(self) -> str | None:
        vias = self.get_all("Via")
        return header_param(vias[0], "branch") if vias else None

    def to_bytes(self) -> bytes:
        self.set("Content-Length", str(len(self.body)))
        lines = [self.start, *(f"{k}: {v}" for k, v in self.headers)]
        return ("\r\n".join(lines) + "\r\n\r\n").encode() + self.body

    def summary(self) -> str:
        """One log line: method or status, Call-ID tail, CSeq."""
        what = self.start.split(" ", 1)[0] if self.is_request else f"{self.status} {self.reason}"
        try:
            n, m = self.cseq
            cseq = f"{n} {m}"
        except SipParseError:
            cseq = "?"
        return f"{what} (call {self.call_id.split('@')[0][:8]}, CSeq {cseq})"


def parse(data: bytes) -> SipMessage:
    """One SIP message from a UDP datagram."""
    head, sep, body = data.partition(b"\r\n\r\n")
    if not sep:
        head, sep, body = data.partition(b"\n\n")
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SipParseError("header is not UTF-8") from exc
    raw_lines = re.split(r"\r?\n", text)
    while raw_lines and not raw_lines[0].strip():
        raw_lines.pop(0)  # keepalive CRLFs before a message
    if not raw_lines:
        raise SipParseError("empty message")
    start = raw_lines[0].strip()
    if not (start.startswith("SIP/2.0 ") or re.match(r"^[A-Za-z]+ \S+ SIP/2\.0$", start)):
        raise SipParseError(f"bad start line {start!r}")
    headers: list[tuple[str, str]] = []
    for line in raw_lines[1:]:
        if not line:
            continue
        if line[0] in " \t" and headers:
            # Folded continuation line.
            k, v = headers[-1]
            headers[-1] = (k, f"{v} {line.strip()}")
            continue
        name, colon, value = line.partition(":")
        if not colon:
            raise SipParseError(f"bad header line {line!r}")
        headers.append((canonical(name), value.strip()))
    msg = SipMessage(start=start, headers=headers, body=body)
    length = msg.get("Content-Length")
    if length is not None:
        try:
            msg.body = body[: int(length)]
        except ValueError as exc:
            raise SipParseError("bad Content-Length") from exc
    return msg


def split_header(value: str) -> list[str]:
    """Split a comma-joined header outside <...> and quotes."""
    parts: list[str] = []
    buf: list[str] = []
    depth, quoted = 0, False
    for ch in value:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch == "<":
            depth += 1
        elif not quoted and ch == ">":
            depth -= 1
        if ch == "," and depth == 0 and not quoted:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


@dataclass
class NameAddr:
    display: str
    uri: str
    params: dict[str, str]

    def __str__(self) -> str:
        disp = f'"{self.display}" ' if self.display else ""
        params = "".join(f";{k}={v}" if v else f";{k}" for k, v in self.params.items())
        return f"{disp}<{self.uri}>{params}"


def parse_name_addr(value: str) -> NameAddr:
    value = value.strip()
    m = re.match(r'^\s*(?:"([^"]*)"|([^<"]*?))\s*<([^>]*)>(.*)$', value)
    if m:
        display = (m.group(1) if m.group(1) is not None else m.group(2) or "").strip()
        uri, rest = m.group(3).strip(), m.group(4)
    else:
        # addr-spec without <>: the parameters belong to the header.
        uri, _, rest = value.partition(";")
        rest = ";" + rest if rest else ""
        display = ""
    params: dict[str, str] = {}
    for p in rest.split(";"):
        p = p.strip()
        if not p:
            continue
        k, _, v = p.partition("=")
        params[k.strip().lower()] = v.strip()
    return NameAddr(display, uri, params)


def header_param(value: str, name: str) -> str | None:
    return parse_name_addr(value).params.get(name.lower()) if "<" in value else _plain_param(value, name)


def _plain_param(value: str, name: str) -> str | None:
    for p in value.split(";")[1:]:
        k, _, v = p.strip().partition("=")
        if k.strip().lower() == name.lower():
            return v.strip()
    return None


def uri_user(uri: str) -> str:
    """The user part of sip:/sips:/tel: URI, without parameters."""
    uri = uri.strip().strip("<>")
    if uri.lower().startswith("tel:"):
        return uri[4:].split(";", 1)[0]
    m = re.match(r"^sips?:([^@;]+)@", uri, re.IGNORECASE)
    return m.group(1) if m else ""


def uri_host_port(uri: str) -> tuple[str, int]:
    m = re.match(r"^sips?:(?:[^@]+@)?([^:;>]+)(?::(\d+))?", uri.strip().strip("<>"), re.IGNORECASE)
    if not m:
        return "", 5060
    return m.group(1), int(m.group(2) or 5060)


# ---- Indian numbers ------------------------------------------------------------------


def normalise_indian(number: str) -> str:
    """Digits as 91XXXXXXXXXX when the number is Indian, else its plain digits.

    Accepts +91 / 0091 / 91 prefixes, a national trunk 0 (0XXXXXXXXXX), or ten
    bare digits. Landline numbers keep their STD code (080 -> 9180...).
    """
    d = re.sub(r"\D", "", number or "")
    if d.startswith("0091"):
        d = d[2:]
    if len(d) == 12 and d.startswith("91"):
        return d
    if len(d) == 11 and d.startswith("0"):
        return "91" + d[1:]
    if len(d) == 10 and d[0] != "0":
        return "91" + d
    return d


def format_number(e164: str, style: str) -> str:
    """An Indian number in the form a trunk wants in a URI user part.

    style: e164 (+91XXXXXXXXXX), 91 (91XXXXXXXXXX), national (0XXXXXXXXXX), 10 (XXXXXXXXXX).
    """
    d = normalise_indian(e164)
    if not (len(d) == 12 and d.startswith("91")):
        return d
    rest = d[2:]
    return {"e164": "+" + d, "91": d, "national": "0" + rest, "10": rest}.get(style, "+" + d)


def called_numbers(msg: SipMessage) -> list[dict[str, str]]:
    """Every number this INVITE may have been dialled to, most specific first.

    [{"source": "request_uri" | "to" | "p_called_party_id" | "diversion" |
    "history_info", "number": "91XXXXXXXXXX"}], without duplicates.
    """
    found: list[tuple[str, str]] = [("request_uri", uri_user(msg.uri)), ("to", uri_user(parse_name_addr(msg.get("To") or "").uri))]
    pcpi = msg.get("P-Called-Party-ID")
    if pcpi:
        found.append(("p_called_party_id", uri_user(parse_name_addr(pcpi).uri)))
    for value in msg.get_all("Diversion"):
        found.append(("diversion", uri_user(parse_name_addr(value).uri)))
    for value in msg.get_all("History-Info"):
        found.append(("history_info", uri_user(parse_name_addr(value).uri)))
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for source, raw in found:
        number = normalise_indian(raw)
        if len(number) < 6 or number in seen:
            continue
        seen.add(number)
        out.append({"source": source, "number": number})
    return out


def caller_number(msg: SipMessage) -> str:
    """Who is calling: P-Asserted-Identity if the trunk sent one, else From."""
    pai = msg.get("P-Asserted-Identity")
    raw = uri_user(parse_name_addr(pai).uri) if pai else ""
    if not raw:
        raw = uri_user(parse_name_addr(msg.get("From") or "").uri)
    return normalise_indian(raw)


# ---- building ------------------------------------------------------------------------


def new_tag() -> str:
    return secrets.token_hex(6)


def new_branch() -> str:
    return "z9hG4bK" + secrets.token_hex(8)


def new_call_id(host: str) -> str:
    return f"{secrets.token_hex(12)}@{host}"


def response(req: SipMessage, status: int, *, to_tag: str | None = None, reason: str | None = None,
             headers: list[tuple[str, str]] | None = None, body: bytes = b"",
             content_type: str | None = None, received: tuple[str, int] | None = None) -> SipMessage:
    """A response to `req`: Via, From, To, Call-ID and CSeq copied (RFC 3261 8.2.6)."""
    msg = SipMessage(f"SIP/2.0 {status} {reason or REASONS.get(status, 'Unknown')}")
    for i, via in enumerate(req.get_all("Via")):
        if i == 0 and received is not None:
            via = _via_with_received(via, received)
        msg.add("Via", via)
    msg.add("From", req.get("From") or "")
    to = req.get("To") or ""
    if to_tag and "tag=" not in to:
        to = f"{to};tag={to_tag}"
    msg.add("To", to)
    msg.add("Call-ID", req.call_id)
    msg.add("CSeq", req.get("CSeq") or "")
    if status >= 200 or status == 180 or status == 183:
        for rr in req.get_all("Record-Route"):
            msg.add("Record-Route", rr)
    for k, v in headers or []:
        msg.add(k, v)
    if body:
        msg.add("Content-Type", content_type or "application/sdp")
    msg.body = body
    return msg


def _via_with_received(via: str, addr: tuple[str, int]) -> str:
    """Fill rport (RFC 3581) and received with where the request really came from."""
    parts = via.split(";")
    out = [parts[0]]
    has_rport = False
    for p in parts[1:]:
        k = p.split("=", 1)[0].strip().lower()
        if k == "rport":
            out.append(f"rport={addr[1]}")
            has_rport = True
        elif k != "received":
            out.append(p)
    host = parts[0].split()[-1].split(":")[0] if parts[0].split() else ""
    if has_rport or host != addr[0]:
        out.append(f"received={addr[0]}")
    return ";".join(out)
