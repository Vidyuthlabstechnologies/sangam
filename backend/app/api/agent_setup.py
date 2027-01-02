"""Set up and change an agent by speaking, with versions.

  POST   /agents/setup                          say what you need -> an agent, checked and live
  POST   /agents/{id}/changes                   say what to change -> a draft version
  GET    /agents/{id}/versions                  every version, newest first
  GET    /agents/{id}/versions/{n}              one version and how it differs from what is live
  POST   /agents/{id}/versions/{n}/test/chat    try a version by text
  POST   /agents/{id}/versions/{n}/publish      make it live; an old live version = go back
  DELETE /agents/{id}/versions/{n}              throw away a draft

Audio and text are both accepted, as form fields `audio` and `text`.
Contract: docs/contracts/AGENT_API.md.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agent_brain import languages as L
from agent_brain import templates
from app.api.agents import TestChatRequest, _check_agent_limit, _own_agent, agent_out, require_standard_agent
from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.core import agent_service as svc
from app.core import agent_versions as versions
from app.core import business_setup
from app.core import spoken_input
from app.core.plan_access import require_tenant_plan
from app.db.session import get_session
from app.models.actor import Actor
from app.models.agent import Agent, AgentCall, AgentStatus
from app.models.agent_version import AgentVersion
from app.models.sangamitra_release import utcnow_naive

router = APIRouter(prefix="/agents", tags=["agent-setup"])
logger = logging.getLogger("sangam.agents")

_DIRECTIONS = ("inbound", "outbound", "both")
_MIN_WORDS_CHARS = 10


def _ms(since: float) -> int:
    return int((time.monotonic() - since) * 1000)


async def _words(
    audio: UploadFile | None, text: str | None, language: str
) -> tuple[str, str | None]:
    """What the owner said and, for a recording, the language heard."""
    if audio is not None:
        data = await audio.read(spoken_input.MAX_BYTES + 1)
        hint = "unknown"
        if language != "unknown":
            hint = L.LOCALES[_language(language)]
        try:
            said, heard = await spoken_input.transcribe(data, audio.filename or "", hint)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Transcription failed")
            raise HTTPException(status_code=502, detail="We could not process the recording. Try again.") from exc
        return said[:8000], heard
    said = (text or "").strip()
    if not said:
        raise HTTPException(status_code=422, detail="Record what you need, or type it")
    return said[:8000], None


def _language(value: str) -> str:
    try:
        return L.normalize(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _agent_language(chosen: str, heard: str | None) -> str:
    """The owner's choice, else the language they spoke if calls support it, else Hindi."""
    if chosen != "unknown":
        return _language(chosen)
    try:
        return L.normalize(heard or "hi")
    except ValueError:
        return "hi"


def _version_out(row: AgentVersion, agent: Agent, *, with_config: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "number": row.number,
        "source": row.source,
        "note": row.note,
        "said": row.said,
        "live": row.number == agent.version and agent.status == AgentStatus.LIVE,
        "current": row.number == agent.version,
        "draft": row.applied_at is None,
        "outdated": row.applied_at is None and row.base_number != agent.version,
        "created_at": row.created_at,
        "applied_at": row.applied_at,
    }
    if with_config:
        out["config"] = row.config
        out["changes"] = versions.diff(versions.snapshot(agent), row.config)
    return out


async def _version(session: AsyncSession, agent: Agent, number: int) -> AgentVersion:
    await versions.ensure_baseline(session, agent)
    row = await versions.get(session, agent.id, number)
    if row is None:
        raise HTTPException(status_code=404, detail="Version not found")
    return row


@router.post("/setup", status_code=201)
async def set_up(
    audio: UploadFile | None = File(None),
    text: str | None = Form(None, max_length=8000),
    language: str = Form("unknown"),
    direction: str = Form("inbound"),
    business_name: str | None = Form(None, max_length=120),
    template: str | None = Form(None, max_length=40),
    tenant_id: str | None = Form(None, max_length=100),
    publish: bool = Form(True),
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """One step from words to a checked agent. It goes live when every check passes."""
    started = time.monotonic()
    tid = await resolve_tenant(session, actor, tenant_id)
    await require_tenant_plan(session, tid)
    await _check_agent_limit(session, tid)
    if direction not in _DIRECTIONS:
        raise HTTPException(status_code=422, detail="direction must be inbound, outbound or both")
    if template and template != "custom" and templates.get(template) is None:
        raise HTTPException(status_code=422, detail="Unknown template")
    said, heard = await _words(audio, text, language)
    if len(said) < _MIN_WORDS_CHARS:
        raise HTTPException(status_code=422, detail="Say a little more about your business")
    transcribed = _ms(started)

    # What was typed or scanned at signup is part of what the owner has told us.
    signup = await business_setup.get(session, tid)
    known = business_setup.context(signup)
    described = f"{said}\n\n{known}".strip()[:8000]
    business_name = business_name or ((signup.details or {}).get("business_name") if signup else None)

    draft = await svc.draft_agent(
        session, tid, described, _agent_language(language, heard), direction, template, business_name
    )
    written = _ms(started)
    values = {k: draft[k] for k in versions.FIELDS if k in draft}
    if signup and signup.handoff:
        values.update(business_setup.handover_for(signup.handoff))
    agent = Agent(tenant_id=tid, created_by=str(actor.id), status=AgentStatus.DRAFT, version=1, **values)
    session.add(agent)
    await session.flush()
    await session.refresh(agent)
    versions.add(session, agent, number=1, config=versions.snapshot(agent),
                 source="voice" if audio is not None else "created", note="Created",
                 said=described, by=str(actor.id), applied=True)
    await session.commit()

    checks = await versions.check(session, agent, versions.snapshot(agent))
    live = publish and versions.passed(checks)
    if live:
        agent.status = AgentStatus.LIVE
        agent.published_at = utcnow_naive()
        await versions.mark_live(session, agent)
        await session.commit()
    await session.refresh(agent)
    total = _ms(started)
    return {
        "agent": agent_out(agent),
        "published": live,
        "checks": checks,
        "transcript": said,
        "timings_ms": {"transcribe": transcribed, "write": written - transcribed,
                       "check": total - written, "total": total},
    }


async def _pending_draft(session: AsyncSession, agent: Agent) -> AgentVersion | None:
    """The newest unpublished draft that still builds on the current agent."""
    for row in await versions.history(session, agent.id):
        if row.applied_at is None and row.base_number == agent.version:
            return row
    return None


@router.post("/{agent_id}/changes", status_code=201)
async def change(
    agent_id: str,
    audio: UploadFile | None = File(None),
    text: str | None = Form(None, max_length=8000),
    language: str = Form("unknown"),
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Say what should be different. Saves a draft; callers notice nothing until it is published."""
    started = time.monotonic()
    agent = await _own_agent(session, actor, agent_id)
    require_standard_agent(agent)
    await require_tenant_plan(session, agent.tenant_id)
    said, _ = await _words(audio, text, language)
    transcribed = _ms(started)

    await versions.ensure_baseline(session, agent)
    pending = await _pending_draft(session, agent)
    start_from = versions.as_agent(agent, pending.config, agent.version) if pending else agent
    config, summary, used_ai = await versions.apply_words(start_from, said)
    written = _ms(started)
    row = versions.add(session, agent, number=await versions.next_number(session, agent), config=config,
                       source="voice" if audio is not None else "edit", note=summary, said=said,
                       by=str(actor.id), applied=False)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Another change was being saved. Try again.")
    checks = await versions.check(session, agent, config, said=said)
    await session.refresh(agent)
    await session.refresh(row)
    total = _ms(started)
    return {
        "version": _version_out(row, agent, with_config=True),
        "summary": summary,
        "used_ai": used_ai,
        "checks": checks,
        "ready": versions.passed(checks),
        "transcript": said,
        "timings_ms": {"transcribe": transcribed, "write": written - transcribed,
                       "check": total - written, "total": total},
    }


@router.get("/{agent_id}/versions")
async def list_versions(
    agent_id: str, actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session)
) -> list[dict[str, Any]]:
    agent = await _own_agent(session, actor, agent_id)
    await versions.ensure_baseline(session, agent)
    await session.commit()
    return [_version_out(row, agent) for row in await versions.history(session, agent.id)]


@router.get("/{agent_id}/versions/{number}")
async def get_version(
    agent_id: str, number: int,
    actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    row = await _version(session, agent, number)
    await session.commit()
    return _version_out(row, agent, with_config=True)


@router.post("/{agent_id}/versions/{number}/test/chat")
async def test_version(
    agent_id: str, number: int, body: TestChatRequest,
    actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    await require_tenant_plan(session, agent.tenant_id)
    row = await _version(session, agent, number)
    candidate = versions.as_agent(agent, row.config, row.number)
    call = None
    if body.call_id:
        call = await session.get(AgentCall, body.call_id)
        if call is None or call.agent_id != agent.id or call.channel != "text_test":
            raise HTTPException(status_code=404, detail="Test conversation not found")
    if call is None:
        call = await svc.start_call(
            session, candidate, {"direction": "test", "channel": "text_test", "engine": "text"}
        )
    history = [line.model_dump() for line in body.messages]
    caller = body.location.as_caller() if body.location else None
    return await svc.test_turn(session, candidate, call, history, body.text, caller=caller)


@router.post("/{agent_id}/versions/{number}/publish")
async def publish_version(
    agent_id: str, number: int,
    actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    require_standard_agent(agent)
    await require_tenant_plan(session, agent.tenant_id)
    row = await _version(session, agent, number)
    try:
        live = await versions.publish(session, agent, row, by=str(actor.id))
    except versions.StaleDraft:
        raise HTTPException(
            status_code=409, detail="The agent changed after this draft was written. Make the change again."
        )
    except versions.ChecksFailed as exc:
        raise HTTPException(status_code=422, detail={"message": "Not published", "checks": exc.checks})
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Another change was being saved. Try again.")
    return {"agent": agent_out(agent), "version": _version_out(live, agent)}


@router.delete("/{agent_id}/versions/{number}", status_code=204)
async def discard_version(
    agent_id: str, number: int,
    actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session),
) -> Response:
    agent = await _own_agent(session, actor, agent_id)
    row = await _version(session, agent, number)
    await session.refresh(row, with_for_update=True)
    if row.source == "discarded":
        raise HTTPException(404, "Version not found")
    if row.applied_at is not None:
        raise HTTPException(status_code=409, detail="That version has been live, so it is kept")
    # Reserve the sequence position so an old link cannot publish a different draft.
    row.source = "discarded"
    row.config = {}
    row.said = row.note = ""
    await session.commit()
    return Response(status_code=204)
