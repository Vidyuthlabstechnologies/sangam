"""Thin async client for the Composio REST API (v3.1), with a fixture mode.

Only the calls Sangam needs:

  GET    /auth_configs?toolkit_slug=..      find a usable auth config
  POST   /auth_configs                      create a Composio-managed one
  POST   /connected_accounts/link           start a hosted Connect Link
  GET    /connected_accounts/{id}           verify a connection on the server
  DELETE /connected_accounts/{id}           disconnect
  POST   /tools/execute/{TOOL_SLUG}         run an action for one user

Fixture mode (no ``COMPOSIO_API_KEY`` or ``USE_FIXTURES=true``) goes through the
same methods and returns canned responses, so tests and demos never reach a
real app. Enabling live connectors is a config change, never a code change.

Docs checked 26 Dec 2026: https://docs.composio.dev/reference/v3 (x-api-key
header, v3.1 base), Connect Link via POST /connected_accounts/link (the older
POST /connected_accounts returns 400 for managed OAuth since mid-2026).
"""
from __future__ import annotations

import json
import logging
import secrets
from typing import Any, Dict, Optional

import httpx

from app.config import settings

logger = logging.getLogger("sangam.connectors.composio")

ACTIVE = "ACTIVE"
# Statuses Composio reports that mean the business must connect again.
ENDED = {"FAILED", "EXPIRED", "INACTIVE", "REVOKED"}


class ComposioError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def is_live() -> bool:
    return bool(settings.composio_api_key) and not settings.use_fixtures


def _json_setting(raw: Optional[str], name: str) -> Dict[str, str]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        logger.error("%s is not valid JSON; ignoring it", name)
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(k).lower(): str(v) for k, v in value.items() if v}


def configured_auth_configs() -> Dict[str, str]:
    return _json_setting(settings.composio_auth_configs, "COMPOSIO_AUTH_CONFIGS")


def toolkit_version(toolkit: str) -> Optional[str]:
    return _json_setting(settings.composio_toolkit_versions, "COMPOSIO_TOOLKIT_VERSIONS").get(toolkit)


class ComposioClient:
    def __init__(self, timeout: float = 10.0):
        self.timeout = timeout
        self._auth_config_cache: Dict[str, str] = {}

    @property
    def live(self) -> bool:
        return is_live()

    async def _request(
        self, method: str, path: str, *, json_body: Any = None, params: Any = None, timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        url = settings.composio_base_url.rstrip("/") + path
        headers = {"x-api-key": settings.composio_api_key or "", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=timeout or self.timeout) as http:
                resp = await http.request(method, url, headers=headers, json=json_body, params=params)
        except httpx.TimeoutException as exc:
            raise ComposioError("Composio timed out", 504) from exc
        except httpx.HTTPError as exc:
            raise ComposioError("Composio unreachable", 502) from exc
        if resp.status_code == 204 or not resp.content:
            if resp.is_success:
                return {}
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if not resp.is_success:
            err = body.get("error") if isinstance(body, dict) else None
            msg = err.get("message") if isinstance(err, dict) else (err or resp.reason_phrase)
            # Never log request bodies: they hold callers' names and numbers.
            logger.warning("Composio %s %s -> %s %s", method, path.split("?")[0], resp.status_code, str(msg)[:200])
            raise ComposioError(str(msg)[:200] or "Composio error", resp.status_code)
        return body if isinstance(body, dict) else {"items": body}

    # ------------------------------------------------------------ auth configs
    async def auth_config_for(self, toolkit: str, *, managed_available: bool) -> str:
        """The auth config id to connect ``toolkit`` with, creating a managed one if allowed."""
        configured = configured_auth_configs().get(toolkit)
        if configured:
            return configured
        if toolkit in self._auth_config_cache:
            return self._auth_config_cache[toolkit]
        if not self.live:
            return f"ac_fixture_{toolkit}"
        body = await self._request("GET", "/auth_configs", params={"toolkit_slug": toolkit, "limit": 20})
        for item in body.get("items") or []:
            status = str(item.get("status") or "ENABLED").upper()
            if status in ("ENABLED", "ACTIVE") and item.get("id"):
                self._auth_config_cache[toolkit] = item["id"]
                return item["id"]
        if not managed_available:
            raise ComposioError(f"{toolkit} needs its own app credentials in Composio first", 409)
        created = await self._request(
            "POST",
            "/auth_configs",
            json_body={"toolkit": {"slug": toolkit}, "auth_config": {"type": "use_composio_managed_auth", "name": toolkit}},
        )
        ac_id = (created.get("auth_config") or {}).get("id") or created.get("id")
        if not ac_id:
            raise ComposioError("Composio did not return an auth config id", 502)
        self._auth_config_cache[toolkit] = ac_id
        return ac_id

    # ------------------------------------------------------ connected accounts
    async def create_link(self, *, auth_config_id: str, user_id: str, callback_url: str) -> Dict[str, str]:
        if not self.live:
            # The fixture "hosted page" is our own callback, so the whole
            # browser round trip still runs in demos and tests.
            return {"connected_account_id": f"ca_fixture_{secrets.token_hex(6)}", "redirect_url": callback_url}
        body = await self._request(
            "POST",
            "/connected_accounts/link",
            json_body={"auth_config_id": auth_config_id, "user_id": user_id, "callback_url": callback_url},
        )
        account_id = body.get("connected_account_id") or body.get("id")
        redirect = body.get("redirect_url") or body.get("redirectUrl")
        if not account_id or not redirect:
            raise ComposioError("Composio did not return a connect link", 502)
        return {"connected_account_id": account_id, "redirect_url": redirect}

    async def get_account(self, account_id: str) -> Dict[str, Any]:
        if not self.live:
            return {"id": account_id, "status": ACTIVE, "fixture": True}
        return await self._request("GET", f"/connected_accounts/{account_id}")

    async def delete_account(self, account_id: str) -> None:
        if not self.live or account_id.startswith("ca_fixture_"):
            return
        try:
            await self._request("DELETE", f"/connected_accounts/{account_id}")
        except ComposioError as exc:
            if exc.status != 404:
                raise

    # ---------------------------------------------------------------- execute
    async def execute(
        self,
        tool_slug: str,
        *,
        user_id: str,
        connected_account_id: str,
        arguments: Dict[str, Any],
        toolkit: str,
        timeout: float,
    ) -> Dict[str, Any]:
        """Run one tool. Returns {"successful", "data", "error", "log_id"}."""
        if not self.live:
            from app.core.connectors.fixtures import fixture_result

            return fixture_result(tool_slug, arguments)
        body: Dict[str, Any] = {
            "user_id": user_id,
            "connected_account_id": connected_account_id,
            "arguments": arguments,
        }
        version = toolkit_version(toolkit)
        if version:
            body["version"] = version
        result = await self._request("POST", f"/tools/execute/{tool_slug}", json_body=body, timeout=timeout)
        return {
            "successful": bool(result.get("successful")),
            "data": result.get("data"),
            "error": result.get("error"),
            "log_id": result.get("log_id") or result.get("logId"),
        }


client = ComposioClient()
