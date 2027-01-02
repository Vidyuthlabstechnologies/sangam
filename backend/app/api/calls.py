"""Call history and recordings (mobile contract "Call history and recordings").

Reads agent_calls (app/models/agent.py, owned by the AI brain thread). Tenant
scoped through resolve_tenant; someone else's call is a 404.

Numbers: lists show the masked numbers stored on the row (+91******3210), as
every other list in the codebase does (campaign_engine.mask_phone); the detail
view shows the full numbers to the business, since they are its own customers
and it may need to call back. Test conversations (direction "test") are left
out of the list unless asked for with direction=test.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.db.session import get_session
from app.models.actor import Actor
from app.models.agent import Agent, AgentCall, AgentCallStatus, AgentToolCall

router = APIRouter(prefix="/calls", tags=["calls"])

PAGE_SIZE = 30

# Tool calls that are bookkeeping, not something done for the caller.
_SILENT_TOOLS = frozenset({"record_outcome", "search_knowledge", "end_call"})


class Call(BaseModel):
    id: str
    direction: str
    from_number: str
    to_number: str
    agent_id: str
    agent_name: str | None
    started_at: datetime
    duration_seconds: int | None
    # completed | no_answer | busy | failed | transferred | voicemail, or
    # in_progress while the call is still going.
    outcome: str
    # The business result the agent recorded (booked, interested, ...), if any.
    result: str | None
    summary: str | None
    has_recording: bool
    language: str


class TranscriptLine(BaseModel):
    role: str
    text: str
    at_seconds: float | None


class CallDetail(Call):
    transcript: list[TranscriptLine]
    extracted: dict[str, Any]
    actions: list[str]


class CallPage(BaseModel):
    items: list[Call]
    next_cursor: str | None


# ----------------------------------------------------------------- mapping
def call_outcome(call: AgentCall) -> str:
    outcome = call.outcome or {}
    if call.status not in AgentCallStatus.TERMINAL:
        return "in_progress"
    cause = (call.hangup_cause or "").lower()
    if outcome.get("outcome") == "voicemail" or "voicemail" in cause or "machine" in cause:
        return "voicemail"
    if call.status == AgentCallStatus.TRANSFERRED or outcome.get("transferred"):
        return "transferred"
    return call.status


def _call_fields(call: AgentCall, agent_name: str | None, *, full_numbers: bool) -> dict[str, Any]:
    outcome = call.outcome or {}
    if full_numbers:
        from_number = call.from_number or call.from_number_masked
        to_number = call.to_number or call.to_number_masked
    else:
        from_number, to_number = call.from_number_masked, call.to_number_masked
    result = outcome.get("outcome")
    summary = outcome.get("summary")
    return {
        "id": call.id,
        "direction": call.direction,
        "from_number": from_number or "",
        "to_number": to_number or "",
        "agent_id": call.agent_id,
        "agent_name": agent_name,
        "started_at": call.created_at,
        "duration_seconds": round(call.duration_seconds) if call.duration_seconds is not None else None,
        "outcome": call_outcome(call),
        "result": result if isinstance(result, str) and result else None,
        "summary": summary if isinstance(summary, str) and summary else None,
        "has_recording": bool(call.recording_url),
        "language": call.language,
    }


def _transcript(call: AgentCall) -> list[TranscriptLine]:
    lines = []
    for turn in call.transcript or []:
        if not isinstance(turn, dict):
            continue
        text = turn.get("text")
        if not isinstance(text, str) or not text:
            continue
        at = turn.get("at_seconds", turn.get("at"))
        lines.append(TranscriptLine(
            role=str(turn.get("role") or "agent"),
            text=text,
            at_seconds=float(at) if isinstance(at, (int, float)) else None,
        ))
    return lines


def _actions(call: AgentCall, tool_calls: list[AgentToolCall]) -> list[str]:
    outcome = call.outcome or {}
    actions: list[str] = []
    for tc in tool_calls:
        if tc.name in _SILENT_TOOLS:
            continue
        if tc.name == "transfer_to_human":
            if outcome.get("transferred") or (call.handover or {}).get("connected"):
                actions.append("Transferred to a person")
            elif ((tc.result or {}).get("action") == "transfer" or (call.handover or {}).get("to")
                  or not outcome.get("callback_requested")):
                actions.append("Tried to transfer to a person")
            continue
        status = "" if tc.status == "done" else f" ({tc.status})"
        actions.append(f"{tc.name.replace('_', ' ')}{status}")
    if outcome.get("callback_requested"):
        when = outcome.get("callback_time")
        actions.append(f"Callback requested{f' for {when}' if when else ''}")
    if outcome.get("opt_out"):
        actions.append("Added to the do-not-call list")
    return actions


# ------------------------------------------------------------------ cursor
def _encode_cursor(call: AgentCall) -> str:
    raw = f"{call.created_at.isoformat()}|{call.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        created, call_id = base64.urlsafe_b64decode(padded.encode()).decode().split("|", 1)
        return datetime.fromisoformat(created), call_id
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail="Invalid cursor")


async def _agent_names(session: AsyncSession, agent_ids: set[str]) -> dict[str, str]:
    if not agent_ids:
        return {}
    rows = await session.execute(select(Agent.id, Agent.name).where(Agent.id.in_(agent_ids)))
    return {agent_id: name for agent_id, name in rows.all()}


async def _own_call(session: AsyncSession, actor: Actor, call_id: str) -> AgentCall:
    call = await session.get(AgentCall, call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    await resolve_tenant(session, actor, call.tenant_id)  # 404 for someone else's
    return call


# ------------------------------------------------------------------ routes
@router.get("", response_model=CallPage)
async def list_calls(
    direction: Literal["inbound", "outbound", "test"] | None = Query(None),
    agent_id: str | None = Query(None, max_length=36),
    cursor: str | None = Query(None, max_length=200),
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    """Newest first, 30 a page. Pass next_cursor back as cursor for the next page."""
    tid = await resolve_tenant(session, current_actor, tenant_id)
    query = select(AgentCall).where(AgentCall.tenant_id == tid)
    if direction:
        query = query.where(AgentCall.direction == direction)
    else:
        query = query.where(AgentCall.direction != "test")
    if agent_id:
        query = query.where(AgentCall.agent_id == agent_id)
    if cursor:
        created, last_id = _decode_cursor(cursor)
        query = query.where(
            or_(AgentCall.created_at < created, and_(AgentCall.created_at == created, AgentCall.id < last_id))
        )
    query = query.order_by(AgentCall.created_at.desc(), AgentCall.id.desc()).limit(PAGE_SIZE + 1)
    calls = list((await session.execute(query)).scalars().all())
    page, more = calls[:PAGE_SIZE], len(calls) > PAGE_SIZE
    names = await _agent_names(session, {c.agent_id for c in page})
    return CallPage(
        items=[Call(**_call_fields(c, names.get(c.agent_id), full_numbers=False)) for c in page],
        next_cursor=_encode_cursor(page[-1]) if more else None,
    )


@router.get("/{call_id}", response_model=CallDetail)
async def get_call(
    call_id: str,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    call = await _own_call(session, current_actor, call_id)
    names = await _agent_names(session, {call.agent_id})
    tool_calls = (
        await session.execute(
            select(AgentToolCall).where(AgentToolCall.call_id == call.id).order_by(AgentToolCall.created_at)
        )
    ).scalars().all()
    fields = (call.outcome or {}).get("fields")
    return CallDetail(
        **_call_fields(call, names.get(call.agent_id), full_numbers=True),
        transcript=_transcript(call),
        extracted=fields if isinstance(fields, dict) else {},
        actions=_actions(call, list(tool_calls)),
    )


@router.get("/{call_id}/recording")
async def get_recording(
    call_id: str,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    """302 to the stored recording (a Plivo recording URL), or 404 when there is none."""
    call = await _own_call(session, current_actor, call_id)
    url = (call.recording_url or "").strip()
    if not url.startswith("https://"):
        raise HTTPException(status_code=404, detail="No recording for this call")
    return RedirectResponse(url, status_code=302)
