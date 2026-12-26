"""Client for our own call engine (``backend/call_engine``), the alternative to Samvaad.

The engine is a separate service. ``POST /calls`` with ``X-Call-Engine-Secret``
places one Plivo call and answers 202 ``{call_id, status}``. Its refusals mean
different things to a campaign, so they come back as ``CallEngineError`` with
``retry`` set:

  * 429: every call slot is busy. Not the contact's fault: it stays queued and
    the next tick tries again (``retry=True``).
  * 409 (outside 09:00-21:00 IST) and 422 (not an Indian mobile, bad agent):
    this call will not happen; the contact is settled as failed (``retry=False``).
  * 503 (engine not configured), other 5xx except 502, and network errors:
    the engine is down or unreachable, so the contact stays queued (``retry=True``).
  * 502 (the phone line refused the call) and any other 4xx: failed.

``CALL_ENGINE_URL`` and ``CALL_ENGINE_SECRET`` both set make the engine
available; either missing means it is not, and callers fall back to Samvaad.
In fixture mode no request leaves the process: ``start_call`` returns a
deterministic fake call id, like the Samvaad client does.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger("sangam.call_engine")

_RETRYABLE_STATUSES = frozenset({429, 503, 504})


class CallEngineError(Exception):
    def __init__(self, status_code: int, detail: str, *, retry: bool):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.retry = retry


def engine_configured() -> bool:
    return bool((settings.call_engine_url or "").strip() and (settings.call_engine_secret or "").strip())


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return (response.text or response.reason_phrase or "")[:300]
    if isinstance(body, dict) and body.get("detail") is not None:
        return str(body["detail"])[:300]
    return str(body)[:300]


class CallEngineClient:
    """Small async client. One instance per batch of calls; it holds no connection."""

    # Tests set this to an httpx.MockTransport. It also takes requests in
    # fixture mode, so the mapping of engine answers can be exercised offline.
    transport: httpx.AsyncBaseTransport | None = None

    def __init__(self, base_url: str | None = None, secret: str | None = None):
        self.base_url = (base_url or settings.call_engine_url or "").strip().rstrip("/")
        self.secret = (secret or settings.call_engine_secret or "").strip()
        self.timeout = settings.call_engine_timeout_seconds

    @property
    def _fake(self) -> bool:
        return bool(settings.use_fixtures) and self.transport is None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            headers={"X-Call-Engine-Secret": self.secret},
            transport=self.transport,
        )

    async def start_call(self, payload: dict[str, Any]) -> str:
        """Place one call. Returns the engine's call id, or raises CallEngineError."""
        if not (self.base_url and self.secret):
            raise CallEngineError(503, "call engine is not configured", retry=True)
        if self._fake:
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
            return digest[:32]
        try:
            async with self._client() as client:
                response = await client.post("/calls", json=payload)
        except httpx.HTTPError as exc:
            logger.warning("call engine unreachable: %s", type(exc).__name__)
            raise CallEngineError(503, "call engine unreachable", retry=True) from exc
        if response.status_code in (200, 201, 202):
            call_id = (response.json() or {}).get("call_id")
            if not call_id:
                raise CallEngineError(502, "call engine answered without a call id", retry=False)
            return str(call_id)
        status = response.status_code
        retry = status in _RETRYABLE_STATUSES or (status >= 500 and status != 502)
        if status == 401:
            logger.error("call engine rejected CALL_ENGINE_SECRET")
        raise CallEngineError(status, _detail(response), retry=retry)

    async def get_call(self, call_id: str) -> dict[str, Any]:
        """Status, usage, transcript and cost of one call."""
        if not (self.base_url and self.secret):
            raise CallEngineError(503, "call engine is not configured", retry=True)
        if self._fake:
            return {"call_id": call_id, "status": "completed", "usage": {}, "transcript": [], "cost_inr": {}}
        try:
            async with self._client() as client:
                response = await client.get(f"/calls/{call_id}")
        except httpx.HTTPError as exc:
            raise CallEngineError(503, "call engine unreachable", retry=True) from exc
        if response.status_code != 200:
            raise CallEngineError(response.status_code, _detail(response), retry=response.status_code >= 500)
        return response.json()
