"""Plivo phone line: start a call, answer it with a media stream, read the bill.

Plivo's callbacks are reached through per-call URLs carrying an HMAC token, so
a stranger who finds the service cannot attach a stream to someone else's call
or start the bot without a call we placed.
"""

from __future__ import annotations

import hashlib
import hmac
from html import escape
from urllib.parse import urlencode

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
