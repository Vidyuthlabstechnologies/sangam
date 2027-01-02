"""Incoming-call lines (mobile contract "Incoming calls / lines").

A business keeps its own number and forwards it (GSM call forwarding) to a
Plivo number we own. Each line gets its own Plivo number from the admin-stocked
pool, because the number a forwarded call arrives on is the only thing that
tells us which business and agent answer it.

Three routers:
- ``router``: /lines for the web and Android apps, tenant-scoped through
  resolve_tenant.
- ``admin_router``: /admin/plivo-numbers, the pool, admins only (the same check
  as PUT /voice-agents/bindings).
- ``internal_router``: /internal/lines/by-number/{digits} for the call engine,
  authenticated by X-Call-Engine-Secret.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.internal_auth import require_call_engine_secret
from app.api.onboarding import _is_admin, resolve_tenant
from app.core import phone_number
from app.core.campaign_engine import normalize_phone
from app.core.plan_access import require_tenant_plan, tenant_has_plan
from app.core.receptionist_line import answering_desk
from app.db.session import get_session
from app.models.actor import Actor
from app.models.agent import Agent, AgentStatus
from app.models.phone_line import LineStatus, PhoneLine, PlivoNumber
from app.models.receptionist import Receptionist
from app.models.sangamitra_release import utcnow_naive

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/lines", tags=["lines"])
admin_router = APIRouter(prefix="/admin/plivo-numbers", tags=["lines"])
internal_router = APIRouter(
    prefix="/internal/lines",
    tags=["internal"],
    dependencies=[Depends(require_call_engine_secret)],
    include_in_schema=False,
)

NO_FREE_NUMBER = "No phone line is free. Ask the admin to add a Plivo number."


# ----------------------------------------------------------------- helpers
def forwarding_codes(forward_to: str) -> dict[str, str]:
    """GSM call-forwarding (MMI) codes the business dials on its own phone.

    The number is in international form (+91XXXXXXXXXX), which every GSM network
    accepts in these codes and which keeps the call from being treated as a
    local or STD number on the forwarding side.
    """
    return {
        "all": f"**21*{forward_to}#",
        "busy": f"**67*{forward_to}#",
        "no_answer": f"**61*{forward_to}#",
        "unreachable": f"**62*{forward_to}#",
        "cancel": "##002#",
    }


def _indian_number(raw: str) -> str | None:
    number = normalize_phone(raw)
    return number if number and number.startswith("+91") else None


def _pool_number(raw: str) -> str | None:
    """A Plivo number as an admin types it: E.164, or an Indian number without +."""
    s = re.sub(r"[\s\-().]", "", raw or "")
    if s.isdigit() and len(s) == 12 and s.startswith("91"):
        s = "+" + s  # 91 + 10 digits, also landline-style Plivo numbers like 9180...
    return normalize_phone(s)


def number_from_digits(digits: str) -> str | None:
    """The E.164 number for the digits Plivo reports (e.g. To=918012345678)."""
    s = re.sub(r"\D", "", digits or "")
    if not s:
        return None
    if re.fullmatch(r"0?[1-9][0-9]{9}", s):
        return "+91" + s[-10:]
    if len(s) >= 11 and not s.startswith("0"):
        return normalize_phone("+" + s)
    return normalize_phone(s)


class LineOut(BaseModel):
    id: str
    tenant_id: str
    business_number: str
    forward_to_number: str
    label: str
    agent_id: str
    enabled: bool
    status: str
    last_call_at: datetime | None
    forwarding_codes: dict[str, str]
    created_at: datetime


def _line_out(line: PhoneLine) -> LineOut:
    return LineOut(
        id=line.id,
        tenant_id=line.tenant_id,
        business_number=line.business_number,
        forward_to_number=line.forward_to_number,
        label=line.label,
        agent_id=line.agent_id,
        enabled=line.enabled,
        status=line.status,
        last_call_at=line.last_call_at,
        forwarding_codes=forwarding_codes(line.forward_to_number),
        created_at=line.created_at,
    )


async def _answering_agent(session: AsyncSession, tenant_id: str, agent_id: str) -> Agent:
    agent = await session.get(Agent, agent_id)
    if agent is None or agent.tenant_id != tenant_id or agent.status != AgentStatus.LIVE:
        raise HTTPException(status_code=422, detail="Pick a published agent for this business")
    if (agent.voice_settings or {}).get("approved_answers_only"):
        raise HTTPException(422, "Use the verified number in Receptionist setup.")
    if agent.direction == "outbound":
        raise HTTPException(
            status_code=422, detail="This agent only makes calls. Pick an agent that answers calls."
        )
    return agent


async def _own_line(session: AsyncSession, actor: Actor, line_id: str) -> PhoneLine:
    line = await session.get(PhoneLine, line_id)
    if line is None or line.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Line not found")
    await resolve_tenant(session, actor, line.tenant_id)  # 404 for someone else's
    return line


# ------------------------------------------------------------- app routes
class LineIn(BaseModel):
    business_number: str = Field(..., min_length=8, max_length=20)
    agent_id: str = Field(..., min_length=1, max_length=36)
    label: str = Field("", max_length=80)
    tenant_id: str | None = Field(None, max_length=100)


class LinePatch(BaseModel):
    agent_id: str | None = Field(None, min_length=1, max_length=36)
    label: str | None = Field(None, max_length=80)
    enabled: bool | None = None


@router.get("", response_model=list[LineOut])
async def list_lines(
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    rows = await session.execute(
        select(PhoneLine)
        .where(PhoneLine.tenant_id == tid, PhoneLine.deleted_at.is_(None))
        .order_by(PhoneLine.created_at)
    )
    return [_line_out(line) for line in rows.scalars().all()]


@router.post("", response_model=LineOut, status_code=201)
async def create_line(
    body: LineIn,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, body.tenant_id)
    await require_tenant_plan(session, tid)
    business_number = _indian_number(body.business_number)
    if not business_number:
        raise HTTPException(status_code=422, detail="Enter the business's Indian number, such as 9876543210")
    await _answering_agent(session, tid, body.agent_id)
    # A business that got its own number forwards to it; others use the pool.
    own = await phone_number.get(session, tid)
    if own is not None and own.number_ready_at is None:
        raise HTTPException(status_code=409, detail="Your number is not ready yet. Finish the identity check first.")
    if own is not None and own.number == business_number:
        raise HTTPException(status_code=422, detail="That is one of our numbers, not the business's")
    if await session.get(PlivoNumber, business_number) is not None:
        raise HTTPException(status_code=422, detail="That is one of our numbers, not the business's")
    taken = await session.scalar(
        select(PhoneLine.id).where(
            PhoneLine.tenant_id == tid,
            PhoneLine.business_number == business_number,
            PhoneLine.deleted_at.is_(None),
        )
    )
    if taken is not None:
        raise HTTPException(status_code=409, detail="This number already has a line")

    free: PlivoNumber | None = None
    if own is not None and await session.scalar(
        select(Receptionist.tenant_id).where(Receptionist.number == own.number)
    ):
        raise HTTPException(status_code=409, detail="Your receptionist already answers your number.")
    if own is not None:
        used = await session.scalar(
            select(PhoneLine.id).where(PhoneLine.forward_to_number == own.number, PhoneLine.deleted_at.is_(None))
        )
        if used is not None:
            raise HTTPException(status_code=409, detail="Your number already answers a line. Delete that line first.")
        forward_to = str(own.number)
    else:
        # Oldest free number first. SKIP LOCKED (Postgres) lets two businesses
        # adding lines at once take different numbers instead of waiting.
        free = await session.scalar(
            select(PlivoNumber)
            .where(PlivoNumber.assigned_line_id.is_(None))
            .order_by(PlivoNumber.created_at, PlivoNumber.number)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if free is None:
            raise HTTPException(status_code=409, detail=NO_FREE_NUMBER)
        forward_to = free.number

    line = PhoneLine(
        tenant_id=tid,
        business_number=business_number,
        forward_to_number=forward_to,
        label=body.label.strip(),
        agent_id=body.agent_id,
    )
    session.add(line)
    try:
        await session.flush()
        if free is not None:
            free.assigned_line_id = line.id
            free.assigned_at = utcnow_naive()
        await session.commit()
    except IntegrityError:
        # Another request took the same number (SQLite has no row locks).
        await session.rollback()
        raise HTTPException(status_code=409, detail="That line was just taken. Please try again.")
    await session.refresh(line)
    return _line_out(line)


@router.patch("/{line_id}", response_model=LineOut)
async def update_line(
    line_id: str,
    body: LinePatch,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    line = await _own_line(session, current_actor, line_id)
    if body.agent_id is not None and body.agent_id != line.agent_id:
        await _answering_agent(session, line.tenant_id, body.agent_id)
        line.agent_id = body.agent_id
        if line.status == LineStatus.ERROR:
            line.status = LineStatus.ACTIVE if line.last_call_at else LineStatus.WAITING
    if body.label is not None:
        line.label = body.label.strip()
    if body.enabled is not None:
        line.enabled = body.enabled
    await session.commit()
    await session.refresh(line)
    return _line_out(line)


@router.delete("/{line_id}", status_code=204)
async def delete_line(
    line_id: str,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    """Stop routing. Retire the number until it is cleared by the operator."""
    line = await _own_line(session, current_actor, line_id)
    line.deleted_at = utcnow_naive()
    line.enabled = False
    # Keep the allocation as a tombstone. Old forwarding can outlast app deletion.
    # Never automatically recycle a Plivo India number across customers.
    await session.commit()
    return Response(status_code=204)


# ------------------------------------------------------------ admin pool
def _require_admin(actor: Actor) -> None:
    if not _is_admin(actor):
        raise HTTPException(status_code=403, detail="Admins only")


class PoolIn(BaseModel):
    numbers: list[str] = Field(..., min_length=1, max_length=200)


class PoolNumberOut(BaseModel):
    number: str
    assigned_line_id: str | None
    assigned_at: datetime | None
    created_at: datetime


@admin_router.get("", response_model=list[PoolNumberOut])
async def list_pool(
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    _require_admin(current_actor)
    rows = await session.execute(select(PlivoNumber).order_by(PlivoNumber.created_at, PlivoNumber.number))
    return [
        PoolNumberOut(
            number=n.number, assigned_line_id=n.assigned_line_id, assigned_at=n.assigned_at, created_at=n.created_at
        )
        for n in rows.scalars().all()
    ]


@admin_router.post("", status_code=201)
async def add_pool_numbers(
    body: PoolIn,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    """Add Plivo numbers we own to the pool. Numbers already there are left as they are."""
    _require_admin(current_actor)
    parsed: list[str] = []
    invalid: list[str] = []
    for raw in body.numbers:
        number = _pool_number(raw)
        if number is None:
            invalid.append(raw)
        elif number not in parsed:
            parsed.append(number)
    if invalid:
        raise HTTPException(
            status_code=422, detail={"message": "Use E.164 numbers, such as +918012345678", "invalid": invalid}
        )
    existing = set(
        (await session.execute(select(PlivoNumber.number).where(PlivoNumber.number.in_(parsed)))).scalars().all()
    )
    added = [n for n in parsed if n not in existing]
    session.add_all(PlivoNumber(number=n) for n in added)
    await session.commit()
    return {"added": added, "already_present": [n for n in parsed if n in existing]}


@admin_router.delete("/{number}", status_code=204)
async def remove_pool_number(
    number: str,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    """Take a free number out of the pool (for a mistyped or released number)."""
    _require_admin(current_actor)
    normalized = _pool_number(number)
    row = await session.get(PlivoNumber, normalized) if normalized else None
    if row is None:
        raise HTTPException(status_code=404, detail="Not in the pool")
    if row.assigned_line_id is not None:
        raise HTTPException(status_code=409, detail="A line uses this number; delete the line first")
    await session.delete(row)
    await session.commit()
    return Response(status_code=204)


# --------------------------------------------------------------- internal
class LineLookupOut(BaseModel):
    line_id: str
    tenant_id: str
    agent_id: str
    enabled: bool


@internal_router.get("/by-number/{digits}", response_model=LineLookupOut)
async def line_by_number(digits: str, session: AsyncSession = Depends(get_session)):
    """Which business and agent answer a call that arrived on this Plivo number.

    Called when a forwarded call arrives, so it also marks the line active and
    stamps last_call_at: that is the proof the business set forwarding up.
    ``enabled`` is false when the business switched the line off or its agent
    is gone (the line then shows status "error" in the app).
    """
    number = number_from_digits(digits)
    line = None
    if number:
        line = await session.scalar(
            select(PhoneLine).where(PhoneLine.forward_to_number == number, PhoneLine.deleted_at.is_(None))
        )
    if line is None and number:
        # A receptionist answers its business's own number with no forwarding line.
        desk = await session.scalar(select(Receptionist).where(Receptionist.number == number))
        if desk is not None:
            enabled = (await answering_desk(session, number) is not None
                       and await tenant_has_plan(session, desk.tenant_id))
            return LineLookupOut(line_id=desk.agent_id, tenant_id=desk.tenant_id,
                                 agent_id=desk.agent_id, enabled=enabled)
    if line is None:
        raise HTTPException(status_code=404, detail="No line on this number")

    agent = await session.get(Agent, line.agent_id)
    agent_ok = agent is not None and agent.tenant_id == line.tenant_id and agent.status == AgentStatus.LIVE and agent.direction != "outbound"
    line.last_call_at = utcnow_naive()
    line.status = LineStatus.ACTIVE if agent_ok else LineStatus.ERROR
    await session.commit()
    if not agent_ok:
        logger.warning("Line %s got a call but its agent %s is unavailable", line.id, line.agent_id)
    return LineLookupOut(
        line_id=line.id, tenant_id=line.tenant_id, agent_id=line.agent_id, enabled=bool(line.enabled and agent_ok)
    )
