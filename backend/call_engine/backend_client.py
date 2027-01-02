"""The engine's side of the backend's internal routes (docs/contracts/AGENT_API.md).

Every request carries `X-Call-Engine-Secret` (the same CALL_ENGINE_SECRET the
backend checks). Starting a call needs the backend; everything during and
after the call is best effort and never raises into the call:

- `register_call`: POST /internal/calls -> {call_id, runtime}. Raises BackendError.
- `post_events`:   POST /internal/calls/{id}/events, retried a couple of times.
- `report_campaign_call`: POST /campaigns/engine-events, for a campaign call on
                   an inline agent (no call record to post events to).
- `run_tool`:      POST /internal/calls/{id}/tools/{name}; on any failure a short
                   fallback line with status "failed".
- `lookup_line`:   GET /internal/lines/by-number/{digits} -> line or None.
- `phone_number`:  GET /internal/phone-number?tenant_id= -> the business's own
                   Vobiz number and sub-account keys. Raises BackendError.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from call_engine import vobiz
from call_engine.runtime import tool_fallback_line

log = logging.getLogger("call_engine")

# Pauses between attempts at posting events.
EVENT_RETRY_DELAYS = (0.25, 1.0)
REGISTER_TIMEOUT = 8.0
DEFAULT_TOOL_TIMEOUT = 5.0


class BackendError(Exception):
    """The backend refused or could not be reached. `status` is its HTTP status, or 503/502."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


class BackendClient:
    def __init__(
        self,
        base_url: str,
        secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.secret = secret or ""
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @classmethod
    def from_env(cls) -> BackendClient:
        return cls(os.getenv("BACKEND_URL", ""), os.getenv("CALL_ENGINE_SECRET", ""))

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.secret)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                transport=self._transport,
                timeout=REGISTER_TIMEOUT,
                headers={"X-Call-Engine-Secret": self.secret},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ---- start of a call ---------------------------------------------------------

    async def register_call(
        self,
        *,
        agent_id: str,
        direction: str | None,
        tenant_id: str | None = None,
        from_number: str | None = None,
        to_number: str | None = None,
        engine_call_id: str | None = None,
        campaign_contact_id: str | None = None,
        channel: str = "phone",
        auth_token: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Register the call and get its runtime. Returns {"call_id", "runtime"}.

        `auth_token` (the app user's Firebase ID token, for the in-app test) is
        passed as `Authorization: Bearer` so the backend checks the user may
        use this agent; the engine never trusts it itself.
        """
        if not self.configured:
            raise BackendError(503, "BACKEND_URL or CALL_ENGINE_SECRET is not set")
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "tenant_id": tenant_id,
            "direction": direction,
            "from_number": from_number,
            "to_number": to_number,
            "engine": "own",
            "engine_call_id": engine_call_id,
            "campaign_contact_id": campaign_contact_id,
            "channel": channel,
            **(extra or {}),
        }
        headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else None
        try:
            resp = await self._http().post("/internal/calls", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise BackendError(502, f"backend unreachable: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise BackendError(resp.status_code, _detail(resp))
        try:
            data = resp.json()
        except ValueError as exc:
            raise BackendError(502, "backend sent no JSON") from exc
        if not isinstance(data, dict) or not data.get("call_id") or not isinstance(data.get("runtime"), dict):
            raise BackendError(502, "backend reply has no call_id or runtime")
        return data

    async def lookup_line(self, number_digits: str) -> dict[str, Any] | None:
        """The line answering this number: {line_id, tenant_id, agent_id, enabled}, or None."""
        if not self.configured or not number_digits:
            return None
        try:
            resp = await self._http().get(f"/internal/lines/by-number/{number_digits}")
        except httpx.HTTPError as exc:
            log.warning("line lookup failed: %s", exc.__class__.__name__)
            return None
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            log.warning("line lookup refused: %s %s", resp.status_code, _detail(resp))
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        if not isinstance(data, dict) or not data.get("agent_id"):
            return None
        return data

    async def phone_number(self, tenant_id: str) -> dict[str, Any]:
        """The business's own number.

        {"status": "ready", "caller_id": "+91...", "account": vobiz.Account},
        {"status": "blocked", "reason": "..."} before its identity check has
        passed, or {"status": "none"} when it never asked for one.
        """
        try:
            resp = await self._http().get("/internal/phone-number", params={"tenant_id": tenant_id})
        except httpx.HTTPError as exc:
            raise BackendError(502, f"backend unreachable: {exc.__class__.__name__}") from exc
        if resp.status_code == 404:  # a backend from before self-serve numbers
            return {"status": "none"}
        if resp.status_code >= 400:
            raise BackendError(502, f"phone number lookup refused: {resp.status_code}")
        try:
            data = resp.json()
            state = data.get("status")
            if state == "ready":
                account = vobiz.Account(str(data["auth_id"]), str(data["auth_token"]))
                return {"status": "ready", "caller_id": str(data["caller_id"]), "account": account}
        except (ValueError, KeyError, AttributeError) as exc:
            raise BackendError(502, "backend sent a phone number it cannot use") from exc
        if state == "blocked":
            return {"status": "blocked", "reason": str(data.get("reason") or "the phone number is not ready")}
        return {"status": "none"}

    # ---- during and after the call -------------------------------------------------

    async def post_events(self, call_id: str, events: list[dict[str, Any]]) -> bool:
        """Send events in one batch. Best effort: never raises, retries a couple of times."""
        if not self.configured or not events:
            return False
        for attempt in range(len(EVENT_RETRY_DELAYS) + 1):
            try:
                resp = await self._http().post(
                    f"/internal/calls/{call_id}/events", json={"events": events}, timeout=5.0
                )
                if resp.status_code < 400:
                    return True
                if resp.status_code < 500:
                    log.warning("backend refused events for %s: %s", call_id, resp.status_code)
                    return False
            except Exception as exc:  # noqa: BLE001 - best effort, the call goes on
                log.info("posting events for %s failed (%s)", call_id, exc.__class__.__name__)
            if attempt < len(EVENT_RETRY_DELAYS):
                await asyncio.sleep(EVENT_RETRY_DELAYS[attempt])
        log.warning("gave up posting %d events for %s", len(events), call_id)
        return False

    async def report_campaign_call(self, body: dict[str, Any]) -> bool:
        """Tell the backend how a campaign call ended. Best effort, like post_events."""
        if not self.configured:
            return False
        contact = body.get("campaign_contact_id")
        for attempt in range(len(EVENT_RETRY_DELAYS) + 1):
            try:
                resp = await self._http().post("/campaigns/engine-events", json=body, timeout=10.0)
                if resp.status_code < 400:
                    return True
                if resp.status_code < 500:
                    log.warning("backend refused the result for contact %s: %s", contact, resp.status_code)
                    return False
            except Exception as exc:  # noqa: BLE001 - best effort
                log.info("reporting contact %s failed (%s)", contact, exc.__class__.__name__)
            if attempt < len(EVENT_RETRY_DELAYS):
                await asyncio.sleep(EVENT_RETRY_DELAYS[attempt])
        log.warning("gave up reporting the result for contact %s", contact)
        return False

    async def run_tool(
        self,
        call_id: str,
        name: str,
        arguments: dict[str, Any],
        tool_call_id: str,
        timeout_s: float | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Run a tool on the backend. Always returns {status, say, data, action}."""
        timeout = float(timeout_s or DEFAULT_TOOL_TIMEOUT)
        if self.configured:
            try:
                resp = await self._http().post(
                    f"/internal/calls/{call_id}/tools/{name}",
                    json={"arguments": dict(arguments or {}), "tool_call_id": tool_call_id},
                    timeout=timeout + 1,
                )
                if resp.status_code < 400:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("status"):
                        return {
                            "status": str(data.get("status")),
                            "say": str(data.get("say") or ""),
                            "data": data.get("data") if isinstance(data.get("data"), dict) else {},
                            "action": data.get("action"),
                        }
                log.warning("tool %s for %s: backend answered %s", name, call_id, resp.status_code)
            except Exception as exc:  # noqa: BLE001 - the caller hears a fallback instead
                log.warning("tool %s for %s failed (%s)", name, call_id, exc.__class__.__name__)
        return {"status": "failed", "say": tool_fallback_line(language), "data": {}, "action": None}


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("detail"):
            return str(body["detail"])[:200]
    except ValueError:
        pass
    return resp.text[:200]


class EventQueue:
    """Events for one registered call, sent in order, batched while one post is in flight."""

    def __init__(self, client: BackendClient, call_id: str):
        self.client = client
        self.call_id = call_id
        self._pending: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None

    def add(self, event: dict[str, Any]) -> None:
        self._pending.append(event)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._flush())

    async def _flush(self) -> None:
        while self._pending:
            batch, self._pending = self._pending, []
            await self.client.post_events(self.call_id, batch)

    async def drain(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.shield(self._task)
