"""Plivo phone line: start a call, answer it with a media stream, read the bill.

Plivo's callbacks are reached through per-call URLs carrying an HMAC token, so
a stranger who finds the service cannot attach a stream to someone else's call
or start the bot without a call we placed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from html import escape
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit

import httpx

PLIVO_API = "https://api.plivo.com/v1/Account"


def call_token(secret: str, call_id: str) -> str:
    return hmac.new(secret.encode(), f"call:{call_id}".encode(), hashlib.sha256).hexdigest()


def token_ok(secret: str, call_id: str, token: str | None) -> bool:
    if not secret or not token:
        return False
    return hmac.compare_digest(call_token(secret, call_id), token)


def callback_url(public_url: str, path: str, call_id: str, secret: str) -> str:
    query = urlencode({"call": call_id, "t": call_token(secret, call_id)})
    return f"{public_url.rstrip('/')}{path}?{query}"


def ws_url(public_url: str, call_id: str, secret: str) -> str:
    base = public_url.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    query = urlencode({"call": call_id, "t": call_token(secret, call_id)})
    return f"{base}/plivo/ws?{query}"


def answer_xml(stream_url: str) -> str:
    """Plivo XML that streams both directions of the call to our engine.

    8 kHz mu-law is what the phone network carries; keepCallAlive holds the call
    open for the life of the stream.
    """
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        '  <Stream bidirectional="true" keepCallAlive="true" '
        'contentType="audio/x-mulaw;rate=8000">'
        f"{escape(stream_url)}</Stream>\n"
        "</Response>"
    )


def hangup_xml(reason: str = "busy") -> str:
    """Refuse a call without answering it, so the caller is not billed."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Response>\n  <Hangup reason="{escape(reason)}"/>\n</Response>'
    )


def _signed_base(method: str, uri: str, params: dict[str, str]) -> str:
    """The string Plivo signs, as its SDKs build it (Signature V3).

    URL-decoded path, query keys sorted as k=v joined by &, then for POST the
    form fields sorted and joined as keyvalue with no separator.
    """
    parts = urlsplit(uri)
    base = urlunsplit((parts.scheme, parts.netloc, unquote(parts.path), "", ""))
    query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    if method.upper() == "GET":
        query.update(params)
        params = {}
    qs = "&".join(f"{k}={query[k]}" for k in sorted(query))
    if qs or params:
        base += "?" + qs
    if qs and params:
        base += "."
    return base + "".join(f"{k}{params[k]}" for k in sorted(params))


def signature_v3(auth_token: str, method: str, uri: str, nonce: str, params: dict[str, str]) -> str:
    message = f"{_signed_base(method, uri, params)}.{nonce}".encode()
    digest = hmac.new(auth_token.encode(), message, hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def signature_ok(
    auth_token: str,
    method: str,
    uri: str,
    nonce: str | None,
    header: str | None,
    params: dict[str, str],
) -> bool:
    """Whether a webhook really came from Plivo (X-Plivo-Signature-V3).

    Plivo may send several comma-separated signatures; one match is enough.
    """
    if not auth_token or not nonce or not header:
        return False
    expected = signature_v3(auth_token, method, uri, nonce, params)
    return any(hmac.compare_digest(expected, sig.strip()) for sig in header.split(","))


async def start_call(
    *,
    auth_id: str,
    auth_token: str,
    from_number: str,
    to_number: str,
    answer_url: str,
    hangup_url: str,
    time_limit: int,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Place an outbound call. Returns Plivo's request_uuid.

    machine_detection=hangup ends the call on voicemail, which would otherwise
    be billed second by second.
    """
    payload = {
        "from": from_number,
        "to": to_number,
        "answer_url": answer_url,
        "answer_method": "POST",
        "hangup_url": hangup_url,
        "hangup_method": "POST",
        "time_limit": time_limit,
        "ring_timeout": 30,
        "machine_detection": "hangup",
    }
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        resp = await client.post(
            f"{PLIVO_API}/{auth_id}/Call/", json=payload, auth=(auth_id, auth_token)
        )
        resp.raise_for_status()
        data = resp.json()
    finally:
        if own:
            await client.aclose()
    uuid = data.get("request_uuid")
    if isinstance(uuid, list):
        uuid = uuid[0] if uuid else None
    if not uuid:
        raise RuntimeError("Plivo did not return a request_uuid")
    return str(uuid)


def billed_seconds(form: dict[str, str]) -> float | None:
    """Seconds Plivo billed, from its hangup callback (BillDuration)."""
    raw = form.get("BillDuration") or form.get("Duration")
    try:
        return float(raw) if raw not in (None, "") else None
    except ValueError:
        return None
