"""Which receptionist answers a business's own number (app/core/phone_number.py)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import phone_number
from app.core.tenants import TenantService
from app.models.agent import Agent, AgentStatus
from app.models.receptionist import Receptionist


async def own_number(session: AsyncSession, tenant_id: str) -> str | None:
    """The business's number, once it is rented and ready for calls."""
    row = await phone_number.get(session, tenant_id)
    if row is None:
        return None
    tenant = await TenantService(session).get(tenant_id)
    return row.number if phone_number.state(row, tenant) == "ready" else None


async def answering_desk(session: AsyncSession, number: str | None) -> Receptionist | None:
    """The activated receptionist on `number`, if it may take a call now."""
    if not number:
        return None
    desk = await session.scalar(select(Receptionist).where(Receptionist.number == number))
    if desk is None or desk.activated_at is None or desk.state not in {"test_call", "live"}:
        return None
    if await own_number(session, desk.tenant_id) != number:
        return None
    agent = await session.get(Agent, desk.agent_id)
    if (
        agent is None
        or agent.tenant_id != desk.tenant_id
        or agent.status != AgentStatus.LIVE
        or agent.direction != "inbound"
        or (agent.voice_settings or {}).get("approved_answers_only") is not True
    ):
        return None
    return desk
