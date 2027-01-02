"""Vobiz DID rental. A number is bought only after the business has paid.

Docs: https://www.vobiz.ai/docs/buy-a-phone-number
Auth: X-Auth-ID and X-Auth-Token. Fixture mode never calls the network.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Optional

import httpx
from fastapi import HTTPException

from app.config import settings

logger = logging.getLogger("sangam.vobiz")
_TIMEOUT = httpx.Timeout(15.0, connect=8.0)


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

    def _headers(self) -> dict[str, str]:
        return {
            "X-Auth-ID": self.auth_id,
            "X-Auth-Token": self.auth_token,
            "Content-Type": "application/json",
        }

    async def rent_india_number(self, tenant_id: str) -> dict[str, Any]:
        if not self.live:
            if settings.use_fixtures or not (self.auth_id and self.auth_token):
                return {"e164": fixture_number_for(tenant_id), "provider": "fixture"}
            raise HTTPException(status_code=503, detail="Vobiz is not configured")

        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            inventory = await client.get(
                f"{self.base}/v1/Account/{self.auth_id}/inventory/numbers",
                params={"country": "IN", "page": 1, "per_page": 5},
                headers=self._headers(),
            )
            if inventory.status_code != 200:
                logger.warning("Vobiz inventory failed status=%s", inventory.status_code)
                raise HTTPException(status_code=502, detail="Could not list Vobiz numbers")
            items = inventory.json().get("items") or []
            e164 = _first_e164(items)
            if not e164:
                raise HTTPException(status_code=503, detail="No Vobiz India numbers are available right now")
            bought = await client.post(
                f"{self.base}/v1/Account/{self.auth_id}/numbers/purchase-from-inventory",
                headers=self._headers(),
                json={"e164": e164},
            )
        if bought.status_code != 200:
            logger.warning("Vobiz purchase failed status=%s", bought.status_code)
            raise HTTPException(status_code=502, detail="Could not rent a Vobiz number")
        number = (bought.json().get("number") or {}).get("e164") or e164
        return {"e164": number, "provider": "vobiz"}


def _first_e164(items: list[Any]) -> Optional[str]:
    for item in items:
        if isinstance(item, dict) and item.get("e164"):
            return str(item["e164"])
    return None
