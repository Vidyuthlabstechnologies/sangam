"""HMAC on every request between the call engine and the SIP gateway, both ways.

Header `X-Sangam-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "t.body">`
with the shared SIP_GATEWAY_SECRET. A request older than five minutes, or
from the future by as much, is refused, so a captured request cannot be
replayed later.
"""

from __future__ import annotations

import hashlib
import hmac
import time

HEADER = "X-Sangam-Signature"
WINDOW_SECONDS = 300


def sign(secret: str, body: bytes, now: float | None = None) -> str:
    t = int(now if now is not None else time.time())
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify(secret: str, header: str | None, body: bytes, now: float | None = None,
           window: int = WINDOW_SECONDS) -> bool:
    if not secret or not header:
        return False
    fields = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        t = int(fields.get("t", ""))
    except ValueError:
        return False
    now = now if now is not None else time.time()
    if abs(now - t) > window:
        return False
    expect = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expect, fields.get("v1", ""))
