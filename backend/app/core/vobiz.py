"""Vobiz: a sub-account, identity check and number for each business.

Main account keys create the sub-account, start its identity check (KYC) on a
Vobiz-hosted page, and buy and assign the number. The sub-account's own keys
set up its application. Fixture mode never calls the network.

Docs: https://www.vobiz.ai/docs/sub-accounts/onboarding-flow
Auth: X-Auth-ID and X-Auth-Token. Paths are case sensitive.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException

from app.config import settings

logger = logging.getLogger("sangam.vobiz")
_TIMEOUT = httpx.Timeout(15.0, connect=8.0)
KYC_HOST = "kyc.vobiz.ai"
KYC_STATUSES = ("pending", "partial", "verified", "failed")
DOCUMENTS = ("pan", "gst", "cin", "aadhaar")


def fixture_number_for(tenant_id: str) -> str:
    digest = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
    tail = str(int(digest[:8], 16) % 10_000_000).zfill(7)
    return f"+91806{tail}"


class VobizClient:
    def __init__(self) -> None:
        self.auth_id = (settings.vobiz_auth_id or "").strip()
        self.auth_token = (settings.vobiz_auth_token or "").strip()
        self.base = settings.vobiz_api_base.rstrip("/")

    @property
    def live(self) -> bool:
        return bool(self.auth_id and self.auth_token) and not settings.use_fixtures

    async def _call(
        self,
        method: str,
        path: str,
        *,
        what: str,
        keys: tuple[str, str] | None = None,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One request; any failure is a 502 that says what could not be done.

        Only the status is logged: replies can carry tokens and documents.
        """
        if not self.live:
            raise HTTPException(status_code=503, detail="Vobiz is not configured")
        auth_id, token = keys or (self.auth_id, self.auth_token)
        headers = {"X-Auth-ID": auth_id, "X-Auth-Token": token}
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.request(
                    method, f"{self.base}/v1{path}", headers=headers, json=json, params=params
                )
            if resp.status_code >= 300:
                logger.warning("Vobiz could not %s status=%s", what, resp.status_code)
                raise HTTPException(status_code=502, detail=f"Vobiz could not {what}")
            data = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Vobiz could not %s: %s", what, exc.__class__.__name__)
            raise HTTPException(status_code=502, detail=f"Vobiz could not {what}") from exc
        return data if isinstance(data, dict) else {}

    # ---- the business's sub-account -------------------------------------------

    async def create_sub_account(self, *, name: str, email: str, business_type: str) -> tuple[str, str]:
        """(auth_id, auth_token). Vobiz shows the token only once."""
        if settings.use_fixtures:
            digest = hashlib.sha256(email.encode()).hexdigest()[:12]
            return f"SA_fixture_{digest}", f"fixture-token-{digest}"
        data = await self._call(
            "POST",
            f"/accounts/{self.auth_id}/sub-accounts/",
            what="set up the business's phone account",
            json={
                "name": name,
                "email": email,
                # Nobody signs in to it: the business uses Sangam.
                "password": secrets.token_urlsafe(24),
                "kyc_mode": "customer_use",
                "business_type": business_type,
            },
        )
        creds = data.get("auth_credentials") or data.get("sub_account") or {}
        auth_id, token = str(creds.get("auth_id") or ""), str(creds.get("auth_token") or "")
        if not auth_id or not token:
            raise HTTPException(status_code=502, detail="Vobiz sent no keys for the phone account")
        return auth_id, token

    async def start_kyc(self, sub_auth_id: str, *, redirect_url: str, webhook_url: str) -> str:
        """The address of the Vobiz page where the business verifies itself."""
        if settings.use_fixtures:
            return f"https://{KYC_HOST}/session/fixture-{sub_auth_id}"
        data = await self._call(
            "POST",
            f"/sub-accounts/{sub_auth_id}/kyc-sessions",
            what="open the identity check",
            json={
                "account_auth_id": sub_auth_id,
                "flow_type": "redirect",
                "redirect_url": redirect_url,
                "webhook_url": webhook_url,
            },
        )
        url = str(data.get("widget_url") or "")
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != KYC_HOST:
            # The app opens this page; never send someone to another site.
            raise HTTPException(status_code=502, detail="Vobiz sent no identity check page")
        return url

    async def kyc_status(self, sub_auth_id: str) -> tuple[str, list[str]]:
        """(pending | partial | verified | failed, the documents that failed)."""
        if settings.use_fixtures:
            return "verified", []
        data = await self._call("GET", f"/sub-accounts/{sub_auth_id}/kyc/status", what="check the identity check")
        state = str(data.get("kyc_status") or "").lower()
        failed = [d for d in DOCUMENTS if str(data.get(f"{d}_status") or "").lower() == "failed"]
        return (state if state in KYC_STATUSES else "pending"), failed

    async def calls_allowed(self, sub_auth_id: str) -> bool:
        if settings.use_fixtures:
            return True
        data = await self._call(
            "GET", f"/accounts/{self.auth_id}/sub-accounts/{sub_auth_id}", what="read the phone account"
        )
        nested = data.get("sub_account")
        account: dict[str, Any] = nested if isinstance(nested, dict) else data
        return (
            account.get("kyc_calls_blocked") is False
            and account.get("enabled") is not False
            and account.get("is_active") is not False
        )

    # ---- its number ------------------------------------------------------------

    async def find_number(self, tenant_id: str) -> str:
        """A free 080 number from the inventory (nothing is bought yet).

        140-series numbers are for promotional calling, with their own rules and
        a longer lock-in, so they are never picked.
        """
        if settings.use_fixtures:
            return fixture_number_for(tenant_id)
        data = await self._call(
            "GET",
            f"/Account/{self.auth_id}/inventory/numbers",
            what="list phone numbers",
            params={"country": "IN", "page": 1, "per_page": 100},
        )
        e164 = _pick_number(data.get("items") or [])
        if not e164:
            raise HTTPException(status_code=503, detail="No Vobiz India numbers are available right now")
        return e164

    async def owner_of(self, e164: str) -> str | None:
        """The account that holds a number we bought: ours, a sub-account's, or None."""
        held = await self.holding(e164)
        return held[0] if held else None

    async def holding(self, e164: str) -> tuple[str, str] | None:
        """(the account that holds a number we bought, its status), or None."""
        if settings.use_fixtures:
            return None
        data = await self._call(
            "GET", f"/Account/{self.auth_id}/numbers", what="list our numbers", params={"search": e164}
        )
        for item in data.get("items") or []:
            if isinstance(item, dict) and item.get("e164") == e164:
                return str(item.get("account_id") or self.auth_id), str(item.get("status") or "")
        return None

    async def buy_number(self, e164: str) -> None:
        """Rent it from the main account. Charges the setup fee and monthly rent."""
        if settings.use_fixtures:
            return
        await self._call(
            "POST",
            f"/Account/{self.auth_id}/numbers/purchase-from-inventory",
            what="rent a phone number",
            json={"e164": e164},
        )

    async def assign_number(self, e164: str, sub_auth_id: str) -> None:
        if settings.use_fixtures:
            return
        await self._call(
            "POST",
            f"/account/{self.auth_id}/numbers/{quote(e164, safe='')}/assign-subaccount",
            what="give the number to the business",
            json={"sub_account_id": sub_auth_id},
        )

    async def unassign_number(self, e164: str) -> None:
        """Back to the main account. Vobiz refuses for 15 days after the number's last call."""
        if settings.use_fixtures:
            return
        await self._call(
            "DELETE",
            f"/account/{self.auth_id}/numbers/{quote(e164, safe='')}/assign-subaccount",
            what="take the number back from the business",
        )

    async def release_number(self, e164: str) -> None:
        """Stop renting it. Vobiz lets us cancel this for 24 hours."""
        if settings.use_fixtures:
            return
        await self._call(
            "DELETE", f"/Account/{self.auth_id}/numbers/{quote(e164, safe='')}", what="release the number"
        )

    async def create_application(
        self, keys: tuple[str, str], *, name: str, answer_url: str, hangup_url: str
    ) -> str:
        """Where the sub-account's incoming calls go: our call engine."""
        if settings.use_fixtures:
            return f"app-fixture-{keys[0]}"
        data = await self._call(
            "POST",
            f"/Account/{keys[0]}/Application/",
            what="set up incoming calls",
            keys=keys,
            json={
                "app_name": name,
                "answer_url": answer_url,
                "answer_method": "POST",
                "hangup_url": hangup_url,
                "hangup_method": "POST",
            },
        )
        app_id = str(data.get("app_id") or "")
        if not app_id:
            raise HTTPException(status_code=502, detail="Vobiz could not set up incoming calls")
        return app_id

    async def attach_number(self, keys: tuple[str, str], e164: str, application_id: str) -> None:
        if settings.use_fixtures:
            return
        await self._call(
            "POST",
            f"/Account/{keys[0]}/numbers/{quote(e164, safe='')}/application",
            what="point the number at Sangam",
            keys=keys,
            json={"application_id": application_id},
        )


def _pick_number(items: list[Any]) -> str | None:
    """An 080 number if there is one, else another ordinary number."""
    numbers = [str(i["e164"]) for i in items if isinstance(i, dict) and i.get("e164")]
    ordinary = [n for n in numbers if not n.startswith("+91140")]
    return next((n for n in ordinary if n.startswith("+9180")), ordinary[0] if ordinary else None)
