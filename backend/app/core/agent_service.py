"""The backend half of the agent brain: runtime, tools, call events, text test, drafts.

The call engine runs the live conversation (agent_brain in its pipeline) and
asks this module for the agent's runtime, for each tool the model calls, and
records the call through events. The text test runs the same brain here, with
the same prompt, tools and reply checks, so what a business tests is what its
callers get. Contract: docs/contracts/AGENT_API.md.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import logging
import re
import time
import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_brain import (
    AgentSpec,
    KnowledgeIndex,
    build_runtime,
    guard_reply,
    safety_net,
    templates,
)
from agent_brain import languages as L
from agent_brain.dialect import LiveDialect
from agent_brain.tools import (
    END_CALL,
    RECORD_OUTCOME,
    SEARCH_KNOWLEDGE,
    TRANSFER,
    for_llm,
)
from app.config import settings
from app.core.campaign_engine import _add_dnc, mask_phone, normalize_phone
from app.core.dialects import live as dialect_live
from app.core.dialects import tracking as dialect_tracking
from app.core.sarvam import SARVAM_BASE
from app.core.tenants import TenantService
from app.models.agent import Agent, AgentCall, AgentCallStatus, AgentToolCall
from app.models.sangamitra_release import utcnow_naive

logger = logging.getLogger("sangam.agents")

# The connectors module is built in a parallel PR. Until it lands, agents
# have only the built-in tools.
try:  # pragma: no cover - depends on which PR merged first
    from app.core import connectors as _connectors  # type: ignore[attr-defined]
except Exception:  # noqa: BLE001
    _connectors = None  # type: ignore[assignment]

MAX_TOOL_ROUNDS = 4


# --------------------------------------------------------------------- runtime
async def business_name(session: AsyncSession, tenant_id: str, fallback: str) -> str:
    tenant = await TenantService(session).get(tenant_id)
    name = getattr(tenant, "business_name", None) if tenant else None
    return (name or fallback or "our business").strip()


async def spec_for(session: AsyncSession, agent: Agent) -> AgentSpec:
    return AgentSpec(
        id=agent.id,
        tenant_id=agent.tenant_id,
        business_name=agent.business_name or await business_name(session, agent.tenant_id, agent.name),
        name=agent.name,
        template=agent.template,
        direction=agent.direction,
        language=agent.language,
        extra_languages=list(agent.extra_languages or []),
        instructions=agent.instructions or "",
        first_line=agent.first_line,
        greeting=agent.greeting,
        voice_id=agent.voice_id,
        voice_settings=dict(agent.voice_settings or {}),
        facts=list(agent.facts or []),
        knowledge=agent.knowledge or "",
        connectors=list(agent.connectors or []),
        transfer_number=agent.transfer_number,
        handover_rules=agent.handover_rules or "",
        handover_mode=agent.handover_mode or "any",
        record_calls=bool(agent.record_calls),
        max_call_seconds=agent.max_call_seconds,
        version=agent.version,
    )


async def _connector_tools(session: AsyncSession, agent: Agent) -> list[dict[str, Any]]:
    # Agent.connectors is the list of apps this agent may use; the connectors
    # module also requires each action switched on and the app connected.
    # No apps listed means no app tools at all.
    if _connectors is None or not agent.connectors:
        return []
    try:
        return list(
            await _connectors.connector_tool_schemas(
                session, agent.tenant_id, agent.id, agent.language, enabled_slugs=list(agent.connectors)
            )
        )
    except Exception:
        logger.exception("Connector tools unavailable for agent %s", agent.id)
        return []


def default_direction(agent: Agent) -> str:
    return "outbound" if agent.direction == "outbound" else "inbound"


async def runtime_for(
    session: AsyncSession, agent: Agent, direction: str | None = None, caller: Any = None
) -> dict[str, Any]:
    """What the engine runs one call with.

    `caller` (app.core.dialects.live.Caller) says where the call goes: the
    call then opens in that area's dialect, and may open in another of the
    agent's languages when the area is clear (live.plan_live_call).
    """
    direction = direction or default_direction(agent)
    spec = await spec_for(session, agent)
    voice = await resolved_voice(session, agent)
    plan = await dialect_plan(session, agent, spec, direction, voice, caller)
    dialect = None
    if plan is not None:
        if plan.language != spec.language:
            others = [x for x in [spec.language, *spec.extra_languages] if x != plan.language]
            spec = spec.model_copy(update={"language": plan.language, "extra_languages": others})
        dialect = {"section": dialect_live.prompt_section(plan), "opener": plan.opener}
    runtime = build_runtime(
        spec,
        direction,
        connector_tools=await _connector_tools(session, agent),
        model=settings.agent_llm_model,
        dialect=dialect,
    )
    runtime["voice"] = (plan.voice if plan is not None else None) or voice
    runtime["approved_answers_only"] = (agent.voice_settings or {}).get("approved_answers_only") is True
    if runtime["approved_answers_only"]:
        runtime["tools"] = []
        runtime["facts"] = list(agent.facts or [])
    runtime["dialect"] = plan.block if plan is not None else None
    return runtime


async def note_dialect_start(
    session: AsyncSession, call: AgentCall, runtime: dict[str, Any], caller: Any, contact: Any = None
) -> None:
    """Record what the call opens with, and start this person's dialect log."""
    block = runtime.get("dialect")
    call.language = runtime.get("language") or call.language
    if block:
        call.dialect = {"start": _dialect_start(block), "switches": [],
                        "final": {"language": block.get("language"), "dialect": block.get("id")}}
        if contact is not None:
            contact.dialect = block.get("id")
        phone = getattr(caller, "phone", None)
        if phone and call.channel == "phone":
            plan_choice = dialect_live.choice_of(block)
            dialect_tracking.record_dial(
                session, tenant_id=call.tenant_id, phone=phone, choice=plan_choice,
                opening_language=L.NAMES.get(block.get("language") or "", None),
                call_id=uuid.UUID(call.id),
                campaign_id=getattr(contact, "campaign_id", None),
            )
    await session.commit()


def _dialect_start(block: dict[str, Any] | None) -> dict[str, Any] | None:
    if not block:
        return None
    return {k: block.get(k) for k in ("id", "name", "language", "confidence", "sources", "voice_policy", "mode")}


async def dialect_plan(
    session: AsyncSession, agent: Agent, spec: AgentSpec, direction: str, voice: dict[str, Any], caller: Any
) -> Any:
    """The dialect plan for one call, or None when matching is off or nothing is known."""
    caller = caller or dialect_live.Caller()
    if caller.phone and caller.learned is None:
        try:
            learned = await dialect_tracking.learned_priors(session, agent.tenant_id, [caller.phone])
            caller.learned = learned.get(caller.phone)
        except Exception:  # never let learning block a call
            logger.exception("Dialect priors failed for agent %s", agent.id)
    custom = (spec.greeting if direction == "inbound" else spec.first_line) or ""
    try:
        return dialect_live.plan_live_call(
            mode=agent.dialect_mode,
            voice_setting=agent.dialect_voice,
            agent_language=spec.language,
            extra_languages=list(spec.extra_languages),
            agent_voice_id=agent.voice_id,
            voice=voice,
            has_custom_opening=bool(custom.strip()),
            direction=direction,
            caller=caller,
            business=spec.business_name,
        )
    except Exception:  # a broken pack must not stop the call: speak plainly
        logger.exception("Dialect plan failed for agent %s", agent.id)
        return None


def _stock_block(speaker: str, model: str, language: str | None, pace: float) -> dict[str, Any]:
    return {"engine": "bulbul", "voice_id": speaker, "provider_voice_id": None,
            "tts_model": model, "pace": pace, "language": language}


async def resolved_voice(session: AsyncSession, agent: Agent) -> dict[str, Any]:
    """The voice the engine speaks, so it never needs the voices module.

    {engine: bulbul|sarvam_ivc, voice_id, provider_voice_id, tts_model, pace,
    language}. A voice revoked after the agent was saved falls back to the
    language's first stock voice, never to another business's clone.
    """
    pace = float((agent.voice_settings or {}).get("pace", 1.0))
    language = agent.language
    voice_id = agent.voice_id
    try:
        from app.api.voices import resolve_voice  # type: ignore[import-not-found]
        from app.core.voices.catalog import TTS_MODEL, stock_voices  # type: ignore[import-not-found]
    except ImportError:  # voices module not merged yet: pass the id through
        if voice_id and voice_id.startswith("bulbul:"):
            voice_id = voice_id.split(":", 1)[1]
        model = "bulbul:v4-flash" if voice_id else "bulbul:v3"
        return _stock_block(voice_id or "", model, language, pace) | {"voice_id": voice_id}
    if voice_id and ":" not in voice_id:
        voice_id = f"bulbul:{voice_id}"  # bare speaker names from before
    try:
        got = await resolve_voice(session, agent.tenant_id, voice_id)
    except LookupError:
        if voice_id:
            logger.warning("Voice %s for agent %s is not available; using the default", voice_id, agent.id)
        # No v4 voice for this language: the engine's v3 default speaks it.
        defaults = stock_voices(language)
        if not defaults:
            return _stock_block("", "bulbul:v3", language, pace) | {"voice_id": None}
        return _stock_block(defaults[0].speaker, TTS_MODEL, defaults[0].language, pace)
    if got.get("engine") == "sarvam_ivc":
        return {"engine": "sarvam_ivc", "voice_id": voice_id, "provider_voice_id": got.get("provider_voice_id"),
                "tts_model": "sarvam-ivc", "pace": pace, "language": got.get("language") or language}
    return _stock_block(str(got.get("speaker")), str(got.get("model") or TTS_MODEL),
                        got.get("language") or language, pace)


# ----------------------------------------------------------------------- tools
def _args_hash(arguments: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(arguments, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def caller_number(call: AgentCall) -> str | None:
    """The other party: who rang in, or who the agent rang."""
    return call.from_number if call.direction == "inbound" else call.to_number


async def run_tool(
    session: AsyncSession, call: AgentCall, agent: Agent, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Run one tool the model asked for. Runs once per (call, name, arguments)."""
    arguments = arguments if isinstance(arguments, dict) else {}
    digest = _args_hash(arguments)
    previous = await session.scalar(
        select(AgentToolCall).where(
            AgentToolCall.call_id == call.id, AgentToolCall.name == name, AgentToolCall.args_hash == digest
        )
    )
    if previous is not None:
        return dict(previous.result)

    started = time.monotonic()
    try:
        result = await _dispatch(session, call, agent, name, arguments)
    except Exception:
        logger.exception("Tool %s failed on call %s", name, call.id)
        result = {"status": "failed", "say": L.line(L.CONFIRM_LATER, call.language or agent.language),
                  "data": {}, "action": None}
    result.setdefault("data", {})
    result.setdefault("action", None)
    result.setdefault("say", "")
    session.add(
        AgentToolCall(
            call_id=call.id,
            tenant_id=call.tenant_id,
            agent_id=agent.id,
            name=name[:80],
            arguments=arguments,
            args_hash=digest,
            status=str(result.get("status", "done"))[:16],
            result=result,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    )
    await session.commit()
    return result


async def _dispatch(
    session: AsyncSession, call: AgentCall, agent: Agent, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    lang = call.language or agent.language  # the call may have moved to the caller's language
    if name == TRANSFER:
        reason = str(args.get("reason", ""))[:200]
        urgent = str(args.get("emergency", "")).lower() == "true"
        if agent.transfer_number and (agent.handover_mode != "emergency_only" or urgent):
            call.handover = {"requested": True, "to": agent.transfer_number, "reason": reason}
            return {
                "status": "done",
                "say": L.line(L.TRANSFER_LINES, lang),
                "action": "transfer",
                "data": {"number": agent.transfer_number},
            }
        call.handover = {"requested": True, "to": None, "reason": reason}
        call.outcome = {**(call.outcome or {}), "callback_requested": True}
        return {"status": "done", "say": L.line(L.CALLBACK_LINES, lang), "action": None,
                "data": {"callback_requested": True}}
    if name == END_CALL:
        # Spoken only if the model said nothing in the turn that ended the call.
        goodbye = L.line(L.OPT_OUT_LINES if (call.outcome or {}).get("opt_out") else L.GOODBYE_LINES, lang)
        return {"status": "done", "say": goodbye, "action": "end",
                "data": {"reason": str(args.get("reason", ""))[:200]}}
    if name == RECORD_OUTCOME:
        await record_outcome(session, call, args)
        return {"status": "done", "say": "", "data": {"saved": True}}
    if name == SEARCH_KNOWLEDGE:
        index = KnowledgeIndex.build(agent.knowledge or "", list(agent.facts or []))
        found = index.search(str(args.get("query", "")), k=3)
        return {"status": "done", "say": "" if found else "No matching information.",
                "data": {"passages": found}}
    if _connectors is not None and _connectors.is_connector_tool(name):
        # Run only a tool this agent was offered: its app must be in
        # Agent.connectors and the action enabled right now.
        offered = {str((t.get("function") or {}).get("name") or t.get("name") or "")
                   for t in await _connector_tools(session, agent)}
        if name not in offered:
            return {"status": "not_allowed", "say": "", "data": {"error": f"{name} is not enabled for this agent"}}
        # The caller's number comes from the call record, never from the model,
        # so a tool can only message or look up the person on the line.
        run = _connectors.run_connector_tool
        extra: dict[str, Any] = {}
        if "enabled_slugs" in inspect.signature(run).parameters:
            extra["enabled_slugs"] = list(agent.connectors or [])
        out = await run(
            session, agent.tenant_id, agent.id, call.id, name, args, lang,
            call_context={"caller_number": caller_number(call), "direction": call.direction},
            **extra,
        )
        return dict(out)
    return {"status": "not_allowed", "say": "", "data": {"error": f"unknown tool {name}"}}


_OUTCOME_KEYS = ("summary", "outcome", "opt_out", "callback_requested", "callback_time", "fields")


async def record_outcome(session: AsyncSession, call: AgentCall, args: dict[str, Any]) -> None:
    merged = dict(call.outcome or {})
    for key in _OUTCOME_KEYS:
        if key in args and args[key] is not None:
            value = args[key]
            if key == "fields" and isinstance(value, dict):
                value = {**(merged.get("fields") or {}), **value}
            merged[key] = value
    call.outcome = merged
    if merged.get("opt_out"):
        number = caller_number(call)
        if number:
            await _add_dnc(session, call.tenant_id, number, "opted_out")


# ---------------------------------------------------------------------- calls
async def start_call(session: AsyncSession, agent: Agent, body: dict[str, Any]) -> AgentCall:
    engine_call_id = (body.get("engine_call_id") or None) and str(body["engine_call_id"])[:100]
    if engine_call_id:
        existing = await session.scalar(select(AgentCall).where(AgentCall.engine_call_id == engine_call_id))
        if existing is not None:
            return existing
    from_n = normalize_phone(str(body.get("from_number") or "")) or (body.get("from_number") or None)
    to_n = normalize_phone(str(body.get("to_number") or "")) or (body.get("to_number") or None)
    call = AgentCall(
        tenant_id=agent.tenant_id,
        agent_id=agent.id,
        agent_version=agent.version,
        direction=body.get("direction") or default_direction(agent),
        channel=body.get("channel") or "phone",
        engine=body.get("engine") or "own",
        engine_call_id=engine_call_id,
        campaign_contact_id=body.get("campaign_contact_id"),
        from_number=from_n,
        to_number=to_n,
        from_number_masked=mask_phone(from_n) if from_n else "",
        to_number_masked=mask_phone(to_n) if to_n else "",
        language=agent.language,
        status=AgentCallStatus.QUEUED,
        transcript=[],
        outcome={},
        usage={},
    )
    session.add(call)
    await session.commit()
    await session.refresh(call)
    return call


def _at(event: dict[str, Any]) -> float | None:
    try:
        return round(float(event["at"]), 2) if event.get("at") is not None else None
    except (TypeError, ValueError):
        return None


def _ended_status(call: AgentCall, cause: str) -> str:
    cause = (cause or "").lower()
    if (call.handover or {}).get("connected"):
        return AgentCallStatus.TRANSFERRED
    if call.answered_at is None:
        if "busy" in cause:
            return AgentCallStatus.BUSY
        if "no answer" in cause or "no_answer" in cause or "timeout" in cause or "cancel" in cause:
            return AgentCallStatus.NO_ANSWER
        return AgentCallStatus.FAILED if cause and "normal" not in cause else AgentCallStatus.NO_ANSWER
    return AgentCallStatus.COMPLETED


async def apply_events(session: AsyncSession, call: AgentCall, agent: Agent, events: list[dict[str, Any]]) -> None:
    ended = False
    transcript = list(call.transcript or [])
    for event in events:
        kind = event.get("type")
        if kind == "answered":
            call.answered_at = call.answered_at or utcnow_naive()
            if call.status == AgentCallStatus.QUEUED:
                call.status = AgentCallStatus.IN_PROGRESS
        elif kind == "turn":
            role = "caller" if event.get("role") in ("caller", "user") else "agent"
            text = str(event.get("text") or "").strip()[:2000]
            if text:
                transcript.append({"role": role, "text": text, "at_seconds": _at(event)})
        elif kind == "needs_answer" and call.channel == "phone":
            from app.core.owner_questions import ask
            await ask(session, agent, str(event.get("question") or ""))
        elif kind == "transfer":
            handover = dict(call.handover or {})
            handover.update({"to": event.get("to"), "result": event.get("result")})
            handover["connected"] = event.get("result") == "connected"
            call.handover = handover
        elif kind == "dialect":
            _apply_dialect_switch(call, event)
        elif kind == "recording":
            call.recording_url = (str(event.get("url") or "")[:500]) or None
            try:
                call.recording_seconds = float(event.get("seconds") or 0) or None
            except (TypeError, ValueError):
                pass
        elif kind == "ended" and call.status not in AgentCallStatus.TERMINAL:
            ended = True
            now = utcnow_naive()
            call.ended_at = now
            call.hangup_cause = (str(event.get("hangup_cause") or "")[:80]) or None
            try:
                call.billed_phone_seconds = int(event.get("billed_phone_seconds") or 0)
            except (TypeError, ValueError):
                call.billed_phone_seconds = None
            if call.answered_at:
                call.duration_seconds = round((now - call.answered_at).total_seconds(), 1)
            usage = event.get("usage")
            if isinstance(usage, dict):
                call.usage = usage
            cost = event.get("cost_inr")
            if isinstance(cost, dict):
                call.cost_breakdown = cost
                try:
                    call.cost_paise = round(float(cost.get("total", 0)) * 100)
                except (TypeError, ValueError):
                    call.cost_paise = None
            call.status = _ended_status(call, call.hangup_cause or "")
    call.transcript = transcript
    if (call.channel == "phone" and call.direction == "inbound" and call.answered_at
            and {"caller", "agent"} <= {turn.get("role") for turn in transcript}):
        from app.models.receptionist import Receptionist
        desk = await session.get(Receptionist, agent.tenant_id)
        if (desk and desk.agent_id == agent.id and desk.number and desk.number == call.to_number
                and desk.state == "test_call" and desk.verified_at):
            desk.answered_at = utcnow_naive()
            desk.state = "live"
    if ended:
        outcome = dict(call.outcome or {})
        outcome["transferred"] = call.status == AgentCallStatus.TRANSFERRED
        if not outcome.get("summary"):
            outcome["summary"] = _fallback_summary(call)
        call.outcome = outcome
    if ended:
        await _record_dialect_outcome(session, call)
    await session.commit()
    if ended:
        await _after_call(session, call, agent)


MAX_DIALECT_SWITCHES = 20


def _apply_dialect_switch(call: AgentCall, event: dict[str, Any]) -> None:
    """The engine moved to the caller's language or dialect mid-call."""
    language = str(event.get("language") or "")[:8]
    if language not in L.LOCALES:
        return
    # Engine event: {kind, from, to, from_language, language, confidence, reason}.
    dialect = event.get("to")
    dialect = str(dialect)[:40] if dialect else None
    record = dict(call.dialect or {})
    switches = list(record.get("switches") or [])
    if len(switches) >= MAX_DIALECT_SWITCHES:
        return
    switches.append({
        "kind": "language" if event.get("kind") == "language" else "dialect",
        "language": language,
        "dialect": dialect,
        "from_language": str(event.get("from_language") or "")[:8] or None,
        "from_dialect": (str(event.get("from"))[:40] if event.get("from") else None),
        "confidence": _number(event.get("confidence")),
        "reason": str(event.get("reason") or "")[:120],
        "at_seconds": _at(event),
    })
    record["switches"] = switches
    record["final"] = {"language": language, "dialect": dialect}
    call.dialect = record
    call.language = language


def _number(value: Any) -> float | None:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


async def _record_dialect_outcome(session: AsyncSession, call: AgentCall) -> None:
    """Teach the next call to this person: what they spoke on this one.

    Only an in-call dialect switch counts as a label (the engine made it on
    strong evidence); otherwise the classifier reads the transcript, which
    still needs its own confidence bar (tracking.detect)."""
    if call.channel != "phone":
        return
    try:
        switches = (call.dialect or {}).get("switches") or []
        label = next((s.get("dialect") for s in reversed(switches) if s.get("kind") == "dialect" and s.get("dialect")),
                     None)
        turns = [{"role": "agent" if t.get("role") == "agent" else "user", "content": t.get("text") or ""}
                 for t in call.transcript or []]
        await dialect_tracking.record_outcome(
            session,
            call_id=uuid.UUID(call.id),
            status=str(call.status),
            succeeded=call.status == AgentCallStatus.COMPLETED,
            duration=call.duration_seconds,
            final_vars={"caller_dialect": label} if label else None,
            turns=turns,
        )
    except Exception:  # learning must never break the call record
        logger.exception("Dialect outcome failed for call %s", call.id)


def _fallback_summary(call: AgentCall) -> str:
    if call.status == AgentCallStatus.NO_ANSWER:
        return "Did not pick up."
    if call.status == AgentCallStatus.BUSY:
        return "Line was busy."
    if call.status == AgentCallStatus.FAILED:
        return "Call could not be completed."
    last = next((t["text"] for t in reversed(call.transcript or []) if t.get("role") == "caller"), None)
    return f'Spoke with the agent. Last said: "{last}"'[:300] if last else "Spoke with the agent."


async def _after_call(session: AsyncSession, call: AgentCall, agent: Agent) -> None:
    if call.campaign_contact_id:
        await _settle_campaign_contact(session, call)
    if _connectors is None or not agent.connectors:
        return
    outcome = {
        **(call.outcome or {}),
        "caller_number": caller_number(call),
        "language": call.language,
        "direction": call.direction,
        "duration_seconds": call.duration_seconds,
    }
    try:
        run_after = _connectors.run_after_call_actions
        if "enabled_slugs" in inspect.signature(run_after).parameters:
            await run_after(session, call.tenant_id, agent.id, call.id, outcome,
                            enabled_slugs=list(agent.connectors))
        else:
            await run_after(session, call.tenant_id, agent.id, call.id, outcome)
    except Exception:
        logger.exception("After-call actions failed for call %s", call.id)


async def _settle_campaign_contact(session: AsyncSession, call: AgentCall) -> None:
    """Hand a campaign call's result to the campaign engine (its hook is in the
    telephone engine's PR; until that merges there is nothing to settle)."""
    from app.core import campaign_engine

    hook = getattr(campaign_engine, "on_engine_call_ended", None)
    if hook is None:
        return
    outcome = dict(call.outcome or {})
    final_vars = {
        **(outcome.get("fields") or {}),
        **{k: v for k, v in outcome.items() if k != "fields"},
        "wants_person": bool((call.handover or {}).get("requested")),
    }
    try:
        await hook(session, call.campaign_contact_id, {
            "status": call.status,
            "transcript": call.transcript,
            "final_vars": final_vars,
            "billed_seconds": call.billed_phone_seconds,
        })
    except Exception:
        logger.exception("Campaign settle failed for call %s", call.id)


# ------------------------------------------------------------------- the model
async def chat(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    model: str,
    temperature: float = 0.3,
    max_tokens: int = 300,
) -> dict[str, Any]:
    """One chat completion with tools. Returns the assistant message
    {content, tool_calls}. Fixture mode answers from rules, never the network."""
    if settings.use_fixtures or not (settings.sarvam_api_key or "").strip():
        return _fixture_reply(messages, tools)
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = for_llm(tools)
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{SARVAM_BASE}/v1/chat/completions",
            headers={"api-subscription-key": settings.sarvam_api_key or "", "Content-Type": "application/json"},
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
    message = (data.get("choices") or [{}])[0].get("message") or {}
    return {"content": message.get("content") or "", "tool_calls": message.get("tool_calls") or []}


def _fixture_reply(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic stand-in for the model: enough to exercise tools and checks."""
    last = messages[-1] if messages else {}
    if last.get("role") == "tool":
        try:
            data = json.loads(last.get("content") or "{}")
        except ValueError:
            data = {}
        passages = (data.get("data") or {}).get("passages") or []
        if passages:
            return {"content": passages[0].split("\n")[0][:200], "tool_calls": []}
        return {"content": data.get("say") or "Okay.", "tool_calls": []}
    text = str(last.get("content") or "")
    low = text.lower()
    system = str(messages[0].get("content") or "") if messages else ""
    names = {t["function"]["name"] for t in tools}

    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"content": "", "tool_calls": [
            {"id": f"fx-{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        ]}

    if any(w in low for w in ("person", "human", "manager", "insaan")) and TRANSFER in names:
        return call(TRANSFER, {"reason": "Caller asked for a person."})
    if any(w in low for w in ("bye", "thank you, that's all", "that is all")) and END_CALL in names:
        return call(END_CALL, {"reason": "Caller finished."})
    # Answer from a fact whose label shares a word with the question.
    block = system.split("BUSINESS FACTS (say these word for word):", 1)[-1].split("\n\n", 1)[0]
    words = {w for w in re.findall(r"\w+", low) if len(w) > 2}
    for row in block.splitlines():
        if row.startswith("- ") and ":" in row:
            label, value = row[2:].split(":", 1)
            if words & {w.lower() for w in re.findall(r"\w+", label)}:
                return {"content": f"{label.strip()} is {value.strip()}. Anything else I can help with?",
                        "tool_calls": []}
    if SEARCH_KNOWLEDGE in names and words:
        return call(SEARCH_KNOWLEDGE, {"query": text})
    return {"content": "Thank you. Could you tell me a little more about what you need?", "tool_calls": []}


# ------------------------------------------------------------------ text test
async def test_turn(
    session: AsyncSession, agent: Agent, call: AgentCall, history: list[dict[str, str]], text: str,
    caller: Any = None,
) -> dict[str, Any]:
    """One caller turn of a text test: the same prompt, tools and checks as a call.

    With `caller` (where the test caller is), the test speaks that area's
    dialect and follows the caller between dialects and languages the way a
    phone call does (agent_brain/dialect.py)."""
    runtime = await runtime_for(session, agent, caller=caller)
    live = LiveDialect(runtime.get("dialect"), runtime["language"], runtime.get("extra_languages"))
    for item in history[-20:]:
        if item.get("role") in ("caller", "user"):
            live.on_caller_turn(str(item.get("text") or "")[:1000])
    switch = live.on_caller_turn(text)
    reply_language = live.language if live.enabled else agent.language
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": runtime["system_prompt"]},
        {"role": "assistant", "content": runtime["opening_line"]},
    ]
    context = [runtime["opening_line"]]
    for item in history[-20:]:
        role = "user" if item.get("role") in ("caller", "user") else "assistant"
        content = str(item.get("text") or "")[:1000]
        messages.append({"role": role, "content": content})
    note = live.system_note()
    if note:
        messages.append({"role": "system", "content": note})
    if live.enabled:
        hint = live.reply_hint(text)
    else:
        hint = L.reply_language_hint(text, [agent.language, *(agent.extra_languages or [])])
    if hint:
        messages.append({"role": "system", "content": hint})
    messages.append({"role": "user", "content": text})

    transcript = list(call.transcript or [])
    transcript.append({"role": "caller", "text": text, "at_seconds": None})
    tool_log: list[dict[str, Any]] = []
    action: str | None = None
    reply = ""
    if runtime["approved_answers_only"]:
        from agent_brain.frontdesk import answer
        reply, missing = answer(text, runtime["facts"], reply_language)
        call.transcript = [*transcript, {"role": "agent", "text": reply, "at_seconds": None}]
        await session.commit()
        return {"reply": reply, "call_id": call.id, "action": None, "tool_calls": [], "needs_answer": missing,
                "checks": {"changed": False, "unverified_numbers": [], "shortened": False}, "dialect": None}
    for _ in range(MAX_TOOL_ROUNDS):
        message = await chat(messages, runtime["tools"], runtime["llm"]["model"])
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            reply = message.get("content") or ""
            break
        if message.get("content"):
            reply = message["content"]  # said alongside the tool call, e.g. a goodbye
        messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": tool_calls})
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            result = await run_tool(session, call, agent, name, args)
            tool_log.append({"name": name, "arguments": args, "result": result})
            context.append(json.dumps(result, ensure_ascii=False))
            messages.append({"role": "tool", "tool_call_id": tc.get("id") or name,
                             "content": json.dumps(result, ensure_ascii=False)})
            if result.get("action"):
                action = result["action"]
                reply = reply or result.get("say") or ""
        if action:
            break

    for name, args in safety_net(text, [t["name"] for t in tool_log]):
        result = await run_tool(session, call, agent, name, args)
        tool_log.append({"name": name, "arguments": args, "result": result, "safety_net": True})
        if result.get("action"):
            action = result["action"]
            reply = result.get("say") or reply
        elif name == RECORD_OUTCOME:
            reply = L.line(L.OPT_OUT_LINES, reply_language)

    checked = guard_reply(
        reply or L.line(L.CONFIRM_LATER, reply_language),
        runtime["facts"],
        context,
        language=reply_language,
        max_sentences=runtime["turn"]["max_sentences"],
        max_words=runtime["turn"]["max_words"],
    )
    transcript.append({"role": "agent", "text": checked.text, "at_seconds": None})
    call.transcript = transcript
    call.language = reply_language
    if live.enabled:
        call.dialect = {**(call.dialect or {}), "start": _dialect_start(runtime.get("dialect")),
                        "final": live.summary()}
    if action == "end":
        call.status = AgentCallStatus.COMPLETED
        call.ended_at = utcnow_naive()
    elif action == "transfer":
        call.status = AgentCallStatus.TRANSFERRED
        call.ended_at = utcnow_naive()
    await session.commit()
    return {
        "reply": checked.text,
        "tool_calls": tool_log,
        "action": action,
        "call_id": call.id,
        "checks": {"changed": checked.changed, "unverified_numbers": checked.unverified,
                   "shortened": checked.shortened},
        "dialect": {"language": live.language, "id": live.dialect,
                    "switched": switch.event() if switch else None} if live.enabled else None,
    }


# ---------------------------------------------------------------- the builder
_FACT_LINE = re.compile(r"^\s*[-•*]?\s*([^:\n]{2,60}?)\s*[:=\-–]\s*(.*\d.*)$")

DRAFT_PROMPT = """You write phone-call agents for Indian small businesses.
From the business owner's description, return ONLY a JSON object with keys:
"name" (a short friendly name for the agent, like "Front desk" or "Bookings"), "instructions" (what the agent does on calls, 4-8 plain sentences, second person, no lists unless questions),
"facts" (list of {{"label","value"}} copied word for word from the description: every price, fee, timing, address, phone number, offer),
"handover_rules" (one sentence: when to pass the call to a person),
"opening" (first line in {language}, at most 25 words, must say it is an AI assistant of {business}).
Direction: {direction}. Job: {job}. Do not invent any price, number or policy that is not in the description."""


def extract_facts(description: str) -> list[dict[str, str]]:
    """'Consultation fee: Rs 500' lines, word for word. The AI draft may add more."""
    facts = []
    for row in (description or "").splitlines():
        m = _FACT_LINE.match(row)
        if m:
            facts.append({"label": m.group(1).strip()[:80], "value": m.group(2).strip()[:200]})
    return facts[:60]


async def draft_agent(
    session: AsyncSession,
    tenant_id: str,
    description: str,
    language: str,
    direction: str,
    template_id: str | None,
    business: str | None,
) -> dict[str, Any]:
    """Step 1 of the builder: from a description to an unsaved agent."""
    lang = L.normalize(language)
    business = (business or await business_name(session, tenant_id, "")).strip() or "our business"
    template = templates.get(template_id)
    if template is None:
        template_id = "receptionist" if direction == "inbound" else "lead_qualifier"
        template = templates.get(template_id)
    assert template is not None
    facts = extract_facts(description)
    draft: dict[str, Any] = {
        "name": f"{template['title']}",
        "instructions": template["instructions"].replace("{business}", business),
        "facts": facts,
        "handover_rules": "Hand over to a person for complaints, refunds, and anything you cannot answer.",
        "opening": None,
    }
    if not settings.use_fixtures and (settings.sarvam_api_key or "").strip():
        prompt = DRAFT_PROMPT.format(language=L.NAMES[lang], business=business, direction=direction,
                                     job=template["title"])
        try:
            message = await chat(
                [{"role": "system", "content": prompt}, {"role": "user", "content": description[:6000]}],
                [], settings.agent_llm_model, temperature=0.2, max_tokens=2000,
            )
            parsed = parse_json(message.get("content") or "")
            if parsed:
                draft.update({k: parsed[k] for k in ("name", "instructions", "handover_rules", "opening")
                              if isinstance(parsed.get(k), str) and parsed[k].strip()})
                ai_facts = [
                    {"label": str(f.get("label", ""))[:80], "value": str(f.get("value", ""))[:200]}
                    for f in parsed.get("facts") or [] if isinstance(f, dict) and f.get("value")
                ]
                # Keep the original label and value together, including words such as 'not'.
                draft["facts"] = merge_facts(facts, [f for f in ai_facts if _grounded(f, description)])
        except Exception:
            logger.exception("AI draft failed; returning the template draft")
    opening = draft.pop("opening")
    now = utcnow_naive().replace(microsecond=0)
    return {
        "id": None,
        "tenant_id": tenant_id,
        "name": str(draft["name"])[:120],
        "business_name": business[:120],
        "business_description": description.strip()[:8000],
        "template": template_id,
        "direction": direction,
        "language": lang,
        "extra_languages": [] if lang == "en" else ["en"],
        "instructions": str(draft["instructions"])[:8000],
        "first_line": opening if direction != "inbound" else None,
        "greeting": opening if direction == "inbound" else None,
        "voice_id": None,
        "voice_settings": {},
        "facts": draft["facts"],
        # The owner's own words stay as the agent's knowledge, so nothing they
        # wrote is lost if the AI-written instructions leave it out.
        "knowledge": description.strip()[:8000],
        "connectors": [],
        "transfer_number": None,
        "handover_rules": str(draft["handover_rules"])[:1000],
        "record_calls": False,
        "max_call_seconds": 300,
        "status": "draft",
        "version": 0,
        "created_at": now,
        "updated_at": now,
    }


def parse_json(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group())
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _grounded(fact: dict[str, str], description: str) -> bool:
    """Accept an extracted pair only if it matches an entire owner statement."""
    label = " ".join(fact["label"].casefold().split())
    value = " ".join(fact["value"].casefold().split()).rstrip(".।")
    if not label or not value:
        return False
    pairs = {label + sep + value for sep in (" ", " is ", " are ", ": ", ":", " - ", " = ")}
    return any(" ".join(row.casefold().split()).rstrip(".।") in pairs
               for row in re.split(r"[\n;]+|(?<=[.।])\s+", description))


def merge_facts(first: list[dict[str, str]], more: list[dict[str, str]]) -> list[dict[str, str]]:
    seen = {f["value"] for f in first}
    out = list(first)
    for f in more:
        if f["value"] not in seen:
            out.append(f)
            seen.add(f["value"])
    return out[:60]
