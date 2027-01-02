"""Vobiz phone line: start, move and end a call, and check who sent a webhook.

The media stream and the answer XML have the same shape as Plivo's, so those
come from call_engine/plivo.py. What differs is here: the API host and auth
headers, E.164 numbers in <Dial>, and the webhook signature.

A business that finished its identity check has its own Vobiz sub-account.
Calls for it are placed, moved and ended with that sub-account's keys.
Vobiz signs its webhooks with our main account's token as well, so one token
checks every business's callbacks.

https://www.vobiz.ai/docs
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from urllib.parse import urlsplit, urlunsplit

import httpx

DEFAULT_API_BASE = "https://api.vobiz.ai/api"


@dataclass(frozen=True)
class Account:
    """The keys one call is placed with."""

    auth_id: str
    auth_token: str

    def headers(self) -> dict[str, str]:
        return {"X-Auth-ID": self.auth_id, "X-Auth-Token": self.auth_token}

    def __repr__(self) -> str:  # never print the token
        return f"Account(auth_id={self.auth_id!r})"


def _digits(number: str) -> str:
    return "".join(ch for ch in number if ch.isdigit())


def _e164(number: str) -> str:
    return "+" + _digits(number)


def _call_url(api_base: str, account: Account, call_uuid: str = "") -> str:
    url = f"{api_base.rstrip('/')}/v1/Account/{account.auth_id}/Call/"
    return f"{url}{call_uuid}/" if call_uuid else url


async def _send(
    method: str,
    url: str,
    account: Account,
    payload: dict | None,
    client: httpx.AsyncClient | None,
) -> httpx.Response:
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        return await client.request(method, url, json=payload, headers=account.headers())
    finally:
        if own:
            await client.aclose()


async def start_call(
    *,
    account: Account,
    from_number: str,
    to_number: str,
    answer_url: str,
    hangup_url: str,
    time_limit: int,
    api_base: str = DEFAULT_API_BASE,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Place an outbound call. Returns Vobiz's request_uuid.

    machine_detection=hangup ends the call on voicemail, which would otherwise
    be billed by the minute.
    """
    payload = {
        "from": _digits(from_number),
        "to": _e164(to_number),
        "answer_url": answer_url,
        "answer_method": "POST",
        "hangup_url": hangup_url,
        "hangup_method": "POST",
        "time_limit": time_limit,
        "ring_timeout": 30,
        "machine_detection": "hangup",
    }
    resp = await _send("POST", _call_url(api_base, account), account, payload, client)
    resp.raise_for_status()
    uuid = resp.json().get("request_uuid")
    if isinstance(uuid, list):
        uuid = uuid[0] if uuid else None
    if not uuid:
        raise RuntimeError("Vobiz did not return a request_uuid")
    return str(uuid)


async def transfer_call(
    *,
    account: Account,
    call_uuid: str,
    aleg_url: str,
    api_base: str = DEFAULT_API_BASE,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Move a live call to new XML, here a <Dial> to a person."""
    payload = {"legs": "aleg", "aleg_url": aleg_url, "aleg_method": "POST"}
    resp = await _send("POST", _call_url(api_base, account, call_uuid), account, payload, client)
    resp.raise_for_status()


async def hangup_call(
    *,
    account: Account,
    call_uuid: str,
    api_base: str = DEFAULT_API_BASE,
    client: httpx.AsyncClient | None = None,
) -> None:
    """End a live call. A call that already ended (404) is not an error."""
    resp = await _send("DELETE", _call_url(api_base, account, call_uuid), account, None, client)
    if resp.status_code != 404:
        resp.raise_for_status()


def dial_xml(number: str, caller_id: str, action_url: str, ring_seconds: int = 30) -> str:
    """Connect the caller to a person, showing the business's Vobiz number."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Dial callerId="{escape(_e164(caller_id))}" timeout="{int(ring_seconds)}" '
        f'action="{escape(action_url)}" method="POST">\n'
        f"    <Number>{escape(_e164(number))}</Number>\n"
        "  </Dial>\n"
        "</Response>"
    )


def signature(auth_token: str, url: str, nonce: str, version: int = 3) -> str:
    """base64 HMAC-SHA256 of the URL without its query, then the nonce.

    V3 puts a "." between the two; V2 does not. The form body is not signed.
    """
    parts = urlsplit(url)
    base = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    message = f"{base}{'.' if version == 3 else ''}{nonce}".encode()
    return base64.b64encode(hmac.new(auth_token.encode(), message, hashlib.sha256).digest()).decode()


# (signature header, nonce header, version). The MA pair is signed with the main
# account's token on a sub-account's callbacks; the plain pair is the same token
# on our own account's calls.
_SIGNED_HEADERS = (
    ("X-Vobiz-Signature-MA-V3", "X-Vobiz-Signature-V3-Nonce", 3),
    ("X-Vobiz-Signature-V3", "X-Vobiz-Signature-V3-Nonce", 3),
    ("X-Vobiz-Signature-MA-V2", "X-Vobiz-Signature-V2-Nonce", 2),
    ("X-Vobiz-Signature-V2", "X-Vobiz-Signature-V2-Nonce", 2),
)


def signature_ok(auth_token: str, url: str, headers: Mapping[str, str]) -> bool:
    """Whether a webhook really came from Vobiz. Fails closed without a token."""
    if not auth_token:
        return False
    for sig_header, nonce_header, version in _SIGNED_HEADERS:
        given, nonce = headers.get(sig_header), headers.get(nonce_header)
        if not given or not nonce:
            continue
        expected = signature(auth_token, url, nonce, version).encode()
        if any(hmac.compare_digest(expected, s.strip().encode()) for s in given.split(",")):
            return True
    return False
