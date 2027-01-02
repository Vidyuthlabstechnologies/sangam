"""Vobiz media stream: Plivo's messages, Vobiz's hang-up.

Kept apart from call_engine/vobiz.py so the HTTP routes run without Pipecat.
"""

from __future__ import annotations

import logging

import httpx
from pipecat.serializers.plivo import PlivoFrameSerializer

from call_engine import vobiz

log = logging.getLogger("call_engine")


class VobizFrameSerializer(PlivoFrameSerializer):
    def __init__(
        self,
        stream_id: str,
        call_id: str | None,
        account: vobiz.Account,
        api_base: str = vobiz.DEFAULT_API_BASE,
    ):
        super().__init__(
            stream_id=stream_id, call_id=call_id, auth_id=account.auth_id, auth_token=account.auth_token
        )
        self._account = account
        self._api_base = api_base

    async def _hang_up_call(self):
        """The parent would call Plivo's API; end the call on Vobiz instead."""
        try:
            await vobiz.hangup_call(account=self._account, call_uuid=str(self._call_id), api_base=self._api_base)
        except httpx.HTTPError as exc:
            log.warning("could not hang up Vobiz call %s: %s", self._call_id, exc.__class__.__name__)
