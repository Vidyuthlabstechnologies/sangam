"""India customer-use accounts. No purchases or credential collection from owners.

Operate only on dedicated parent inventory approved for assignment and already
routed to this deployment's SIP ingress. A timeout after a write is ambiguous.
Keep the hold until the operator reconciles it rather than trying another DID.
"""

from __future__ import annotations

import re
import secrets
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core import agent_versions
from app.core.plan_access import require_tenant_plan
from app.models.agent import Agent, AgentStatus
from app.models.phone_line import PhoneLine, PlivoNumber
from app.models.receptionist import Receptionist, ReservedNumber
from app.models.sangamitra_release import utcnow_naive


def enabled() -> bool:
    return bool(
        settings.vobiz_enabled
        and settings.vobiz_auth_id
        and settings.vobiz_auth_token
        and settings.vobiz_return_url.startswith("https://")
    )


async def _request(
    method: str, path: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    headers = {
        "X-Auth-ID": settings.vobiz_auth_id,
        "X-Auth-Token": settings.vobiz_auth_token,
    }
    async with httpx.AsyncClient(
        base_url="https://api.vobiz.ai/api/v1/",
        headers=headers,
        timeout=8,
        follow_redirects=False,
    ) as client:
        try:
            response = await client.request(method, path, json=data)
            response.raise_for_status()
            if not response.content:
                return {}
            obj = response.json()
            if isinstance(obj, dict):
                return obj
        except (httpx.HTTPError, ValueError):
            pass  # Never expose response bodies or the signed verification URL in a traceback.
    raise HTTPException(
        502, "Carrier unavailable. Check the verification or assignment status."
    )


def parent() -> str:
    if not enabled():
        raise HTTPException(
            503,
            "Number verification is not available yet. You can still try your receptionist.",
        )
    return quote(settings.vobiz_auth_id, safe="")


async def transition(session: AsyncSession, desk: Receptionist, state: str) -> None:
    """Persist a single writer's claim before calling a non-idempotent API."""
    result = await session.execute(
        update(Receptionist)
        .where(
            Receptionist.tenant_id == desk.tenant_id, Receptionist.state == desk.state
        )
        .values(state=state)
        .returning(Receptionist.tenant_id)
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(409, "A different request is already in progress.")
    await session.commit()
    await session.refresh(desk)


async def verification_url(
    session: AsyncSession, desk: Receptionist, agent: Agent, email: str, kind: str
) -> str:
    account = parent()
    if desk.state not in {"approved", "verifying", "correction"}:
        raise HTTPException(409, "Check your current activation status first.")
    if not desk.subaccount:
        await transition(session, desk, "creating")
        data = await _request(
            "POST",
            f"accounts/{account}/sub-accounts/",
            {
                "email": email,
                "name": agent.business_name,
                "password": "Aa7!" + secrets.token_urlsafe(24),
                "kyc_mode": "customer_use",
                "business_type": kind,
            },
        )
        sub = data.get("sub_account") or {}
        auth = (
            (data.get("auth_credentials") or {}).get("auth_id")
            or sub.get("auth_id")
            or sub.get("id")
        )
        if sub.get("kyc_mode") != "customer_use" or not re.fullmatch(
            r"SA_[A-Za-z0-9_-]{1,76}", str(auth)
        ):
            raise HTTPException(
                502, "The carrier must confirm the new customer account."
            )
        desk.subaccount = auth
        desk.state = "verifying"
        await session.commit()
    result = await _request(
        "POST",
        f"sub-accounts/{desk.subaccount}/kyc-sessions",
        {"flow_type": "redirect", "redirect_url": settings.vobiz_return_url},
    )
    url = str(result.get("widget_url") or "")
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc != "kyc.vobiz.ai"
        or result.get("account_auth_id") != desk.subaccount
    ):
        raise HTTPException(
            502, "The carrier did not return a valid customer verification link."
        )
    return url


async def reserve(session: AsyncSession, desk: Receptionist) -> str:
    for raw in settings.vobiz_routed_numbers.split(","):
        number = raw.strip()
        if not re.fullmatch(r"\+91[1-9][0-9]{9}", number):
            continue
        if await session.get(PlivoNumber, number) or await session.scalar(
            select(PhoneLine.id).where(PhoneLine.forward_to_number == number)
        ):
            continue
        if await session.get(ReservedNumber, number):
            continue
        try:
            async with session.begin_nested():
                session.add(ReservedNumber(number=number))
                await session.flush()
        except IntegrityError:
            continue
        desk.number = number
        return number
    raise HTTPException(
        409, "No dedicated number is available. Your verified account is saved."
    )


async def activate(session: AsyncSession, desk: Receptionist, agent: Agent) -> None:
    account = parent()
    if desk.state in {"assigning", "creating"}:
        raise HTTPException(
            409, "Carrier request in progress. Reconcile its result before retrying."
        )
    if not desk.subaccount:
        raise HTTPException(409, "Verify this business before assigning a number.")
    sub = desk.subaccount
    status = await _request("GET", f"sub-accounts/{sub}/kyc/status")
    if status.get("auth_id") != sub:
        raise HTTPException(502, "The carrier returned a different account.")
    details = await _request("GET", f"accounts/{account}/sub-accounts/{sub}")
    record = details.get("sub_account", details)
    verified = (
        status.get("kyc_status") == "verified"
        and record.get("auth_id") == sub
        and record.get("kyc_mode") == "customer_use"
        and record.get("kyc_calls_blocked") is False
        and record.get("enabled") is not False
        and record.get("is_active") is not False
    )
    if not verified:
        desk.state = (
            "correction" if status.get("kyc_status") == "failed" else "verifying"
        )
        desk.verified_at = None
        await session.commit()
        return
    desk.verified_at = desk.verified_at or utcnow_naive()
    await require_tenant_plan(session, desk.tenant_id)
    if (
        not (agent.voice_settings or {}).get("approved_answers_only")
        or agent.direction != "inbound"
    ):
        raise HTTPException(409, "Review this inbound receptionist before activation.")
    checks = await agent_versions.check(
        session, agent, agent_versions.snapshot(agent), try_call=False
    )
    if not agent_versions.passed(checks):
        raise HTTPException(422, "Review the answers before activation.")
    if not desk.number:
        version = agent.version
        number = await reserve(session, desk)
        await transition(session, desk, "assigning")
        await _request(
            "POST",
            f"account/{account}/numbers/{quote(number, safe='')}/assign-subaccount",
            {"sub_account_id": sub},
        )
        await session.refresh(desk, with_for_update=True)
        await session.refresh(agent, with_for_update=True)
        if (
            desk.number != number
            or desk.subaccount != sub
            or desk.state != "assigning"
            or agent.version != version
            or agent.status == AgentStatus.ARCHIVED
        ):
            raise HTTPException(
                409,
                "The receptionist changed. Check the carrier assignment before activating.",
            )
        await require_tenant_plan(session, desk.tenant_id)
    agent.status = AgentStatus.LIVE
    agent.published_at = agent.published_at or utcnow_naive()
    await agent_versions.mark_live(session, agent)
    desk.state = "live" if desk.answered_at else "test_call"
    await session.commit()
