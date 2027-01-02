"""Agents a business builds and tests in the app, and the call engine's routes.

Public (Firebase user, tenant through resolve_tenant):
  GET    /agents/templates            job templates for step 2 of the builder
  GET    /agents                      the business's agents
  POST   /agents                      create
  POST   /agents/draft                step 1: description -> unsaved agent
  GET    /agents/{id}                 one agent
  PATCH  /agents/{id}                 edit (version + 1)
  DELETE /agents/{id}                 archive
  POST   /agents/{id}/publish         draft -> live
  GET    /agents/{id}/prompt          what the AI is told
  POST   /agents/{id}/test/chat       step 3: a text test turn
  POST   /agents/{id}/call-me/code    call a phone and read it a code
  POST   /agents/{id}/call-me/verify  type the code back to prove the phone
  POST   /agents/{id}/call-me         the agent rings a verified phone (call engine)

Internal (call engine, X-Call-Engine-Secret):
  GET    /internal/agents/{id}/runtime
  POST   /internal/calls
  POST   /internal/calls/{id}/events
  POST   /internal/calls/{id}/tools/{name}

Contract: docs/contracts/AGENT_API.md.
"""
from __future__ import annotations

import hmac
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_brain import languages as L
from agent_brain import templates
from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.config import settings
from app.core import agent_service as svc
from app.core import agent_versions as versions
from app.core import campaign_engine, phone_verification
from app.core.dialects import live as dialect_live
from app.core.plan_access import require_tenant_plan
from app.core.rate_limit import _memory as _rate_window
from app.db.session import get_session
from app.models.actor import Actor
from app.models.agent import Agent, AgentCall, AgentStatus
from app.models.campaign import CallCampaign, CampaignContact, DoNotCallEntry
from app.models.sangamitra_release import utcnow_naive

router = APIRouter(prefix="/agents", tags=["agents"])
internal_router = APIRouter(prefix="/internal", tags=["call-engine"], include_in_schema=False)
logger = logging.getLogger("sangam.agents")

Direction = Literal["inbound", "outbound", "both"]
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
_ID = re.compile(r"^[0-9a-f-]{36}$")
CALL_ME_PER_HOUR = 5
# Code calls to one phone, across every business, so nobody can be pestered.
CODE_CALLS_PER_PHONE_HOUR = 3


# ------------------------------------------------------------------- schemas
class Fact(BaseModel):
    label: str = Field(..., min_length=1, max_length=80)
    value: str = Field(..., min_length=1, max_length=200)


def _lang(v: str | None) -> str | None:
    if v is None:
        return None
    try:
        return L.normalize(v)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


def _number(v: str | None) -> str | None:
    if v is None or not str(v).strip():
        return None
    n = campaign_engine.normalize_phone(str(v))
    if not n or not _E164.match(n):
        raise ValueError("transfer_number must be a phone number like +919812345678")
    return n


class AgentFields(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    business_name: str | None = Field(None, max_length=120)
    business_description: str | None = Field(None, max_length=8000)
    template: str | None = Field(None, max_length=40)
    direction: Direction | None = None
    language: str | None = None
    extra_languages: list[str] | None = Field(None, max_length=4)
    instructions: str | None = Field(None, max_length=8000)
    first_line: str | None = Field(None, max_length=400)
    greeting: str | None = Field(None, max_length=400)
    voice_id: str | None = Field(None, max_length=80)
    voice_settings: dict[str, Any] | None = None
    facts: list[Fact] | None = Field(None, max_length=200)
    knowledge: str | None = Field(None, max_length=60000)
    connectors: list[str] | None = Field(None, max_length=30)
    transfer_number: str | None = None
    handover_rules: str | None = Field(None, max_length=1000)
    handover_mode: Literal["any", "emergency_only"] | None = None
    record_calls: bool | None = None
    max_call_seconds: int | None = Field(None, ge=30, le=1800)
    # Local dialect: "auto" (from where the call goes), "off", or a pack id
    # from GET /dialects. dialect_voice: "auto" | "match" | "keep".
    dialect_mode: str | None = Field(None, max_length=40)
    dialect_voice: Literal["auto", "match", "keep"] | None = None

    @field_validator("dialect_mode")
    @classmethod
    def _v_dialect(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().lower()
        if not dialect_live.valid_mode(v):
            raise ValueError("dialect_mode must be auto, off or a dialect id from GET /dialects")
        return v

    @field_validator("language")
    @classmethod
    def _v_lang(cls, v: str | None) -> str | None:
        return _lang(v)

    @field_validator("voice_id")
    @classmethod
    def _v_voice(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        return v if ":" in v else f"bulbul:{v}"  # bare speaker names from before

    @field_validator("transfer_number")
    @classmethod
    def _v_num(cls, v: str | None) -> str | None:
        return _number(v)

    @field_validator("extra_languages")
    @classmethod
    def _extra(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else list(dict.fromkeys(L.normalize(x) for x in v))

    @field_validator("template")
    @classmethod
    def _template(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().lower()
        if v != "custom" and templates.get(v) is None:
            raise ValueError(f"template must be custom or one of {sorted(templates.TEMPLATES)}")
        return v

    @field_validator("voice_settings")
    @classmethod
    def _voice_settings(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is None:
            return None
        pace = v.get("pace", 1.0)
        if not isinstance(pace, (int, float)) or not 0.5 <= float(pace) <= 2.0:
            raise ValueError("voice_settings.pace must be between 0.5 and 2.0")
        return {k: v[k] for k in ("pace", "model") if k in v}

    @field_validator("connectors")
    @classmethod
    def _connectors(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        out = [s.strip().lower() for s in v if s and s.strip()]
        if any(not re.fullmatch(r"[a-z0-9_.-]{1,64}", s) for s in out):
            raise ValueError("connector slugs are letters, digits, _ . -")
        return list(dict.fromkeys(out))


class AgentCreate(AgentFields):
    name: str = Field(..., min_length=1, max_length=120)
    instructions: str = Field(..., min_length=1, max_length=8000)
    tenant_id: str | None = Field(None, max_length=100)


class DraftRequest(BaseModel):
    description: str = Field(..., min_length=10, max_length=8000)
    language: str = "hi"
    direction: Direction = "inbound"
    template: str | None = None
    business_name: str | None = Field(None, max_length=200)
    tenant_id: str | None = Field(None, max_length=100)

    @field_validator("language")
    @classmethod
    def _v_lang(cls, v: str) -> str:
        return _lang(v) or "hi"


class ChatLine(BaseModel):
    role: Literal["caller", "agent", "user", "assistant"]
    text: str = Field(..., max_length=2000)


class CallerLocation(BaseModel):
    """Where a test caller is, to try the dialect an agent would speak there."""

    phone: str | None = Field(None, max_length=20)
    pincode: str | None = Field(None, max_length=12)
    address: str | None = Field(None, max_length=200)
    dialect: str | None = Field(None, max_length=40)

    def as_caller(self) -> dialect_live.Caller:
        variables = {k: v for k, v in (("pincode", self.pincode), ("address", self.address),
                                       ("dialect", self.dialect)) if v}
        return dialect_live.Caller(phone=campaign_engine.normalize_phone(self.phone or "") or None,
                                   variables=variables)


class TestChatRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)
    messages: list[ChatLine] = Field(default_factory=list, max_length=40)
    call_id: str | None = None
    location: CallerLocation | None = None


class RedraftRequest(BaseModel):
    description: str | None = Field(None, min_length=10, max_length=8000)
    template: str | None = None


class CallMeRequest(BaseModel):
    phone: str = Field(..., max_length=20)


def agent_out(agent: Agent) -> dict[str, Any]:
    return {
        "id": agent.id,
        "tenant_id": agent.tenant_id,
        "name": agent.name,
        "business_name": agent.business_name,
        "business_description": agent.business_description,
        "template": agent.template,
        "direction": agent.direction,
        "language": agent.language,
        "extra_languages": list(agent.extra_languages or []),
        "instructions": agent.instructions,
        "first_line": agent.first_line,
        "greeting": agent.greeting,
        "voice_id": agent.voice_id,
        "voice_settings": dict(agent.voice_settings or {}),
        "facts": list(agent.facts or []),
        "knowledge": agent.knowledge or "",
        "connectors": list(agent.connectors or []),
        "transfer_number": agent.transfer_number,
        "handover_rules": agent.handover_rules or "",
        "handover_mode": agent.handover_mode or "any",
        "record_calls": bool(agent.record_calls),
        "max_call_seconds": agent.max_call_seconds,
        "dialect_mode": agent.dialect_mode or "auto",
        "dialect_voice": agent.dialect_voice or "auto",
        "status": agent.status,
        "version": agent.version,
        "created_at": agent.created_at,
        "updated_at": agent.updated_at,
    }


async def _own_agent(
    session: AsyncSession, actor: Actor, agent_id: str, *, archived_ok: bool = False
) -> Agent:
    agent = await session.get(Agent, agent_id) if _ID.match(agent_id or "") else None
    if agent is None or (agent.status == AgentStatus.ARCHIVED and not archived_ok):
        raise HTTPException(status_code=404, detail="Agent not found")
    await resolve_tenant(session, actor, agent.tenant_id)  # 404 for someone else's
    return agent


def require_standard_agent(agent: Agent) -> None:
    if (agent.voice_settings or {}).get("approved_answers_only") is True:
        raise HTTPException(409, "Edit or activate this agent from Receptionist setup.")


async def _check_agent_limit(session: AsyncSession, tenant_id: str) -> None:
    """Refuse one agent more than the plan allows, only while billing is enforced."""
    try:
        from app.core.billing.service import (
            BillingService,  # type: ignore[import-not-found]
        )
    except ImportError:  # the billing module lands in a parallel PR
        return
    try:
        ent = await BillingService(session).entitlements(tenant_id)
    except Exception:
        logger.exception("Plan check failed for tenant %s; allowing", tenant_id)
        return
    if not ent.get("enforced"):
        return
    limit = int(ent.get("max_agents") or 0)
    count = await session.scalar(
        select(func.count()).select_from(Agent).where(
            Agent.tenant_id == tenant_id, Agent.status != AgentStatus.ARCHIVED
        )
    ) or 0
    if count >= limit:
        raise HTTPException(
            status_code=402,
            detail={"code": "agent_limit", "max_agents": limit,
                    "message": f"Your plan allows {limit} agent(s). Archive one or change plan."},
        )


async def _check_voice(session: AsyncSession, tenant_id: str, voice_id: str | None) -> None:
    """voice_id is "bulbul:<speaker>" or "clone:<uuid>" (voices thread).

    Refuses an unknown or revoked voice, or a clone owned by another business.
    """
    if not voice_id:
        return
    try:
        from app.api.voices import resolve_voice  # type: ignore[import-not-found]
    except ImportError:  # the voices module lands in a parallel PR
        return
    try:
        await resolve_voice(session, tenant_id, voice_id)
    except LookupError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown voice: {voice_id}") from exc


# -------------------------------------------------------------- public routes
@router.get("/templates")
async def list_templates(_: Actor = Depends(get_current_actor)) -> list[dict[str, Any]]:
    return templates.public_list()


@router.get("")
async def list_agents(
    tenant_id: str | None = Query(None, max_length=100),
    archived: bool = Query(False, description="true lists only archived agents"),
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    tid = await resolve_tenant(session, actor, tenant_id)
    status_filter = (
        Agent.status == AgentStatus.ARCHIVED if archived else Agent.status != AgentStatus.ARCHIVED
    )
    rows = await session.scalars(
        select(Agent).where(Agent.tenant_id == tid, status_filter).order_by(Agent.created_at.desc())
    )
    return [agent_out(a) for a in rows]


@router.post("", status_code=201)
async def create_agent(
    body: AgentCreate,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, body.tenant_id)
    await _check_agent_limit(session, tid)
    await _check_voice(session, tid, body.voice_id)
    values = body.model_dump(exclude_none=True, exclude={"tenant_id"})
    if "facts" in values:
        values["facts"] = [f.model_dump() if isinstance(f, Fact) else f for f in body.facts or []]
    defaults: dict[str, Any] = {"extra_languages": [], "voice_settings": {}, "facts": [], "connectors": []}
    agent = Agent(
        tenant_id=tid,
        created_by=str(actor.id),
        status=AgentStatus.DRAFT,
        version=1,
        **{**defaults, **values},
    )
    session.add(agent)
    await session.flush()
    await session.refresh(agent)  # column defaults, so the saved version is complete
    versions.add(session, agent, number=1, config=versions.snapshot(agent), source="created",
                 note="Created", by=str(actor.id), applied=True)
    await session.commit()
    await session.refresh(agent)
    return agent_out(agent)


@router.post("/draft")
async def draft(
    body: DraftRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, body.tenant_id)
    await require_tenant_plan(session, tid)
    if body.template and body.template != "custom" and templates.get(body.template) is None:
        raise HTTPException(status_code=422, detail="Unknown template")
    return await svc.draft_agent(
        session, tid, body.description, body.language, body.direction, body.template, body.business_name
    )


@router.post("/{agent_id}/redraft")
async def redraft(
    agent_id: str,
    body: RedraftRequest | None = None,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Write the agent again from the business description. Saves nothing.

    Uses the description in the body, else the stored business_description,
    else the agent's knowledge. The app shows the result and PATCHes the
    fields the owner keeps.
    """
    agent = await _own_agent(session, actor, agent_id)
    require_standard_agent(agent)
    await require_tenant_plan(session, agent.tenant_id)
    body = body or RedraftRequest(description=None, template=None)
    description = (body.description or agent.business_description or agent.knowledge or "").strip()
    if len(description) < 10:
        raise HTTPException(status_code=422, detail="Describe the business first (business_description)")
    template = body.template or (agent.template if agent.template != "custom" else None)
    if template and template != "custom" and templates.get(template) is None:
        raise HTTPException(status_code=422, detail="Unknown template")
    direction = "outbound" if agent.direction == "outbound" else "inbound"
    out = await svc.draft_agent(
        session, agent.tenant_id, description, agent.language, direction, template, agent.business_name
    )
    out["id"] = agent.id
    out["version"] = agent.version
    return out


@router.post("/{agent_id}/restore")
async def restore_agent(
    agent_id: str, actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Bring an archived agent back as a draft. Publish it again to take calls."""
    agent = await _own_agent(session, actor, agent_id, archived_ok=True)
    if agent.status == AgentStatus.ARCHIVED:
        await _check_agent_limit(session, agent.tenant_id)
        agent.status = AgentStatus.DRAFT
        await versions.ensure_baseline(session, agent)
        number = await versions.next_number(session, agent)
        versions.add(session, agent, number=number, config=versions.snapshot(agent), source="edit",
                     note="Restored", by=str(actor.id), applied=True)
        agent.version = number
        await session.commit()
        await session.refresh(agent)
    return agent_out(agent)


@router.get("/{agent_id}")
async def get_agent(
    agent_id: str, actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    return agent_out(await _own_agent(session, actor, agent_id))


@router.patch("/{agent_id}")
async def update_agent(
    agent_id: str,
    body: AgentFields,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    require_standard_agent(agent)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("voice_id"):
        await _check_voice(session, agent.tenant_id, changes["voice_id"])
    if "facts" in changes:
        changes["facts"] = [f.model_dump() for f in body.facts or []]
    for required in ("name", "instructions"):
        if required in changes and not changes[required]:
            raise HTTPException(status_code=422, detail=f"{required} cannot be empty")
    if changes:
        await versions.ensure_baseline(session, agent)
        number = await versions.next_number(session, agent)
    for key, value in changes.items():
        if key in ("extra_languages", "facts", "connectors") and value is None:
            value = []
        if key == "voice_settings" and value is None:
            value = {}
        if key == "handover_rules" and value is None:
            value = ""
        setattr(agent, key, value)
    if changes:
        if agent.status == AgentStatus.LIVE:
            await require_tenant_plan(session, agent.tenant_id)
            checks = await versions.check(session, agent, versions.snapshot(agent), try_call=False)
            if not versions.passed(checks):
                await session.rollback()
                raise HTTPException(status_code=422, detail={"message": "Not saved", "checks": checks})
        versions.add(session, agent, number=number, config=versions.snapshot(agent), source="edit",
                     note="Edited " + ", ".join(sorted(changes)), by=str(actor.id), applied=True)
        agent.version = number
    await session.commit()
    await session.refresh(agent)
    return agent_out(agent)


@router.delete("/{agent_id}", status_code=204)
async def archive_agent(
    agent_id: str, actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session)
) -> Response:
    agent = await _own_agent(session, actor, agent_id)
    agent.status = AgentStatus.ARCHIVED
    await session.commit()
    return Response(status_code=204)


@router.post("/{agent_id}/publish")
async def publish_agent(
    agent_id: str, actor: Actor = Depends(get_current_actor), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    require_standard_agent(agent)
    await require_tenant_plan(session, agent.tenant_id)
    await versions.ensure_baseline(session, agent)
    row = await versions.get(session, agent.id, agent.version)
    if row is None:
        raise HTTPException(status_code=409, detail="Refresh the agent and try again.")
    try:
        await versions.publish(session, agent, row, by=str(actor.id))
    except versions.ChecksFailed as exc:
        raise HTTPException(status_code=422, detail={"message": "Not published", "checks": exc.checks})
    except versions.StaleDraft:
        raise HTTPException(status_code=409, detail="The draft changed. Review the latest version.")
    return agent_out(agent)


@router.get("/{agent_id}/prompt")
async def agent_prompt(
    agent_id: str,
    direction: Literal["inbound", "outbound"] | None = None,
    phone: str | None = Query(None, max_length=20),
    pincode: str | None = Query(None, max_length=12),
    address: str | None = Query(None, max_length=200),
    dialect: str | None = Query(None, max_length=40),
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """What the AI is told. With phone, pincode, address or dialect: for a caller from there."""
    agent = await _own_agent(session, actor, agent_id)
    where = CallerLocation(phone=phone, pincode=pincode, address=address, dialect=dialect)
    runtime = await svc.runtime_for(session, agent, direction, caller=where.as_caller())
    block = runtime.get("dialect") or {}
    return {
        "system_prompt": runtime["system_prompt"],
        "opening_line": runtime["opening_line"],
        "tools": [t["function"]["name"] for t in runtime["tools"]],
        "language": runtime["language"],
        "voice": runtime["voice"],
        "dialect": {k: block.get(k) for k in ("id", "name", "language", "confidence", "sources", "voice_policy")}
        if block else None,
    }


@router.post("/{agent_id}/test/chat")
async def test_chat(
    agent_id: str,
    body: TestChatRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    await require_tenant_plan(session, agent.tenant_id)
    call = None
    if body.call_id:
        call = await session.get(AgentCall, body.call_id)
        if call is None or call.agent_id != agent.id or call.channel != "text_test":
            raise HTTPException(status_code=404, detail="Test conversation not found")
    if call is None:
        call = await svc.start_call(
            session, agent, {"direction": "test", "channel": "text_test", "engine": "text"}
        )
    history = [line.model_dump() for line in body.messages]
    caller = body.location.as_caller() if body.location else None
    return await svc.test_turn(session, agent, call, history, body.text, caller=caller)


async def _test_phone(
    session: AsyncSession, actor: Actor, agent_id: str, raw: str
) -> tuple[Agent, str]:
    """The checks every call to the owner's phone must pass: plan, setup, hours, do-not-call."""
    agent = await _own_agent(session, actor, agent_id)
    require_standard_agent(agent)
    await require_tenant_plan(session, agent.tenant_id)
    phone = campaign_engine.normalize_phone(raw)
    if not phone:
        raise HTTPException(status_code=422, detail="Enter a phone number like 9812345678")
    if not (settings.call_engine_url or "").strip() or not (settings.call_engine_secret or "").strip():
        raise HTTPException(status_code=503, detail="Test calls are not set up yet")
    hour = campaign_engine.ist_now(campaign_engine.now()).hour
    if not campaign_engine.LEGAL_START_HOUR <= hour < campaign_engine.LEGAL_END_HOUR:
        raise HTTPException(status_code=409, detail="Calls can be placed between 9 am and 9 pm IST")
    blocked = await session.scalar(
        select(DoNotCallEntry.id).where(DoNotCallEntry.tenant_id == agent.tenant_id, DoNotCallEntry.phone == phone)
    )
    if blocked is not None:
        raise HTTPException(status_code=409, detail="This number is on your do-not-call list")
    return agent, phone


async def _place_engine_call(payload: dict[str, Any]) -> str | None:
    base = (settings.call_engine_url or "").rstrip("/")
    secret = (settings.call_engine_secret or "").strip()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(f"{base}/calls", headers={"X-Call-Engine-Secret": secret}, json=payload)
    except httpx.HTTPError:
        logger.exception("Call engine unreachable")
        raise HTTPException(status_code=502, detail="Could not reach the call engine")
    if r.status_code >= 400:
        detail = (r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json")
                  else None) or "The call engine refused the call"
        raise HTTPException(status_code=502 if r.status_code >= 500 else r.status_code, detail=str(detail)[:200])
    data = r.json()
    return data.get("call_id") or data.get("id")


class VerifyPhoneRequest(BaseModel):
    phone: str = Field(..., max_length=20)
    code: str = Field(..., pattern=r"^\d{6}$")


@router.post("/{agent_id}/call-me/code", status_code=202)
async def call_me_code(
    agent_id: str,
    body: CallMeRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Ring the phone and read it a code, before any agent script may ring it."""
    agent, phone = await _test_phone(session, actor, agent_id, body.phone)
    if not (
        _rate_window.allow(f"agents:call-me-code:{agent.tenant_id}", CALL_ME_PER_HOUR, 3600)
        and _rate_window.allow(f"agents:call-me-code-phone:{phone}", CODE_CALLS_PER_PHONE_HOUR, 3600)
    ):
        raise HTTPException(status_code=429, detail="Too many code calls, try again in an hour")
    code = await phone_verification.new_code(session, agent.tenant_id, phone)
    await _place_engine_call(phone_verification.code_call(phone, code))
    return {"sent": True}


@router.post("/{agent_id}/call-me/verify")
async def call_me_verify(
    agent_id: str,
    body: VerifyPhoneRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _own_agent(session, actor, agent_id)
    phone = campaign_engine.normalize_phone(body.phone)
    if not phone or not await phone_verification.check_code(session, agent.tenant_id, phone, body.code):
        raise HTTPException(status_code=422, detail="Wrong or expired code. Ask for a new one.")
    return {"verified": True}


@router.post("/{agent_id}/call-me")
async def call_me(
    agent_id: str,
    body: CallMeRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent, phone = await _test_phone(session, actor, agent_id, body.phone)
    if not await phone_verification.is_verified(session, agent.tenant_id, phone):
        raise HTTPException(status_code=403, detail="Verify this number first: ask for a code call.")
    # The cap keeps a verified phone from being rung over and over.
    if not _rate_window.allow(f"agents:call-me:{agent.tenant_id}", CALL_ME_PER_HOUR, 3600):
        raise HTTPException(status_code=429, detail="Too many test calls, try again in an hour")
    call_id = await _place_engine_call(
        {"agent_id": agent.id, "tenant_id": agent.tenant_id, "to": phone,
         "direction": "outbound", "purpose": "test"}
    )
    return {"call_id": call_id}


# ------------------------------------------------------------ internal routes
async def require_engine(x_call_engine_secret: str | None = Header(None)) -> None:
    secret = (settings.call_engine_secret or "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Call engine not configured")
    if not x_call_engine_secret or not hmac.compare_digest(x_call_engine_secret, secret):
        raise HTTPException(status_code=401, detail="Bad call engine secret")


async def _agent_for_engine(session: AsyncSession, agent_id: str) -> Agent:
    agent = await session.get(Agent, agent_id) if _ID.match(agent_id or "") else None
    if agent is None or agent.status == AgentStatus.ARCHIVED:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


class StartCallRequest(BaseModel):
    agent_id: str = Field(..., max_length=36)
    tenant_id: str | None = Field(None, max_length=100)
    direction: Literal["inbound", "outbound", "test"] | None = None
    from_number: str | None = Field(None, max_length=24)
    to_number: str | None = Field(None, max_length=24)
    engine: str = Field("own", max_length=16)
    engine_call_id: str | None = Field(None, max_length=100)
    campaign_contact_id: str | None = Field(None, max_length=36)
    # app_test is the in-app voice test; it must carry the user's Firebase
    # token as Authorization: Bearer, and that user must own the agent.
    channel: Literal["phone", "web_test", "app_test"] = "phone"
    # A voice test's chosen place, so the owner hears that area's dialect.
    location: CallerLocation | None = None


class ToolRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str | None = Field(None, max_length=100)


@internal_router.get("/agents/{agent_id}/runtime", dependencies=[Depends(require_engine)])
async def engine_runtime(
    agent_id: str,
    direction: Literal["inbound", "outbound"] | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _agent_for_engine(session, agent_id)
    return await svc.runtime_for(session, agent, direction)


@internal_router.post("/calls", dependencies=[Depends(require_engine)])
async def engine_start_call(
    body: StartCallRequest,
    authorization: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    agent = await _agent_for_engine(session, body.agent_id)
    # No new call, in or out, and no voice test without an approved plan.
    await require_tenant_plan(session, agent.tenant_id)
    if body.tenant_id and body.tenant_id != agent.tenant_id:
        raise HTTPException(status_code=404, detail="Agent not found")
    if body.channel == "phone" and agent.status != AgentStatus.LIVE:
        raise HTTPException(status_code=409, detail="Publish a checked agent before taking phone calls.")
    if body.channel == "phone" and (agent.voice_settings or {}).get("approved_answers_only"):
        from app.api.lines import number_from_digits
        from app.core import vobiz
        from app.models.receptionist import Receptionist

        desk = await session.get(Receptionist, agent.tenant_id)
        number = number_from_digits(body.to_number or "")
        if (not vobiz.enabled() or body.direction != "inbound" or agent.direction != "inbound"
                or not desk or not desk.verified_at or desk.agent_id != agent.id or not number
                or desk.number != number or desk.state not in {"test_call", "live"}):
            raise HTTPException(409, "Use the verified incoming line for this receptionist.")
        body.to_number = number
    if body.channel == "app_test":
        await _check_app_user(session, authorization, agent)
    call = await svc.start_call(session, agent, body.model_dump(exclude={"location"}))
    direction = "outbound" if call.direction == "outbound" else "inbound"
    caller, contact = await _caller_for(session, agent, call, body)
    runtime = await svc.runtime_for(session, agent, direction, caller=caller)
    await svc.note_dialect_start(session, call, runtime, caller, contact)
    return {"call_id": call.id, "runtime": runtime}


async def _caller_for(
    session: AsyncSession, agent: Agent, call: AgentCall, body: StartCallRequest
) -> tuple[dialect_live.Caller, CampaignContact | None]:
    """What is known about the other person before the call: their number, and
    for a campaign their row (pincode, address, own language, dialect)."""
    phone = call.from_number if call.direction == "inbound" else call.to_number
    caller = body.location.as_caller() if body.location else dialect_live.Caller()
    caller.phone = caller.phone or phone
    contact = None
    if body.campaign_contact_id:
        try:
            contact = await session.get(CampaignContact, uuid.UUID(body.campaign_contact_id))
        except ValueError:
            contact = None
        if contact is not None:
            campaign = await session.get(CallCampaign, contact.campaign_id)
            if campaign is None or campaign.tenant_id != agent.tenant_id:
                contact = None
            else:
                caller.variables = {**dict(contact.variables or {}), **caller.variables}
                caller.name = contact.name or None
                caller.mode = campaign.dialect_mode or None
                code = campaign_engine._ENGINE_LANGUAGES.get(contact.language or "")
                caller.language = code or _code(contact.language)
                caller.phone = caller.phone or contact.phone
    return caller, contact


def _code(language: str | None) -> str | None:
    try:
        return L.normalize(language) if language else None
    except ValueError:
        return None


async def _check_app_user(session: AsyncSession, authorization: str | None, agent: Agent) -> None:
    """The engine never trusts the app's token itself; the backend checks it here."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="Sign in to test this agent")
    actor = await get_current_actor(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=token.strip()), session
    )
    await resolve_tenant(session, actor, agent.tenant_id)  # 404 for another business's agent


async def _engine_call(session: AsyncSession, call_id: str) -> tuple[AgentCall, Agent]:
    call = await session.get(AgentCall, call_id) if _ID.match(call_id or "") else None
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    agent = await session.get(Agent, call.agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return call, agent


@internal_router.post("/calls/{call_id}/events", dependencies=[Depends(require_engine)])
async def engine_events(
    call_id: str, body: dict[str, Any], session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    call, agent = await _engine_call(session, call_id)
    raw = body.get("events")
    candidates: list[Any] = raw if isinstance(raw, list) else [body]
    events = [e for e in candidates if isinstance(e, dict) and e.get("type")][:200]
    if not events:
        raise HTTPException(status_code=422, detail="No events")
    await svc.apply_events(session, call, agent, events)
    return {"ok": True, "status": call.status}


@internal_router.post("/calls/{call_id}/tools/{name}", dependencies=[Depends(require_engine)])
async def engine_tool(
    call_id: str, name: str, body: ToolRequest, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name):
        raise HTTPException(status_code=404, detail="Unknown tool")
    call, agent = await _engine_call(session, call_id)
    started: datetime = utcnow_naive()
    result = await svc.run_tool(session, call, agent, name, body.arguments)
    logger.info("tool %s on call %s took %.0f ms", name, call.id,
                (utcnow_naive() - started).total_seconds() * 1000)
    return result
