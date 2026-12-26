"""What the AI brain and call engine use during and after a call.

No dead air. A live action has a hard deadline (CONNECTORS_LIVE_TIMEOUT_SECONDS,
4 s by default). The engine speaks the action's filler line the moment the LLM
asks for it, and run_connector_tool always answers inside the deadline:

  done        the app answered; "say" holds the result for the LLM to voice
  pending     the app is slow; the work carries on in the background and
              "say" tells the LLM what to tell the caller (a write: "it's being
              done, you'll get a confirmation"; a read: "one more moment",
              and asking again returns the result once it lands)
  failed      the app refused or the arguments were wrong; "say" explains
  not_allowed the business has not enabled this action for this agent

Every run is stored in connector_executions with an idempotency key built from
(tenant, call, action, arguments), so an LLM that repeats a tool call books one
appointment, not two. Writes go through a session of their own on the same
engine, so this module never commits the caller's session.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings as app_settings
from app.core.connectors import catalog, service
from app.core.connectors.composio_client import ComposioError, client
from app.models.connector import ConnectorExecution

logger = logging.getLogger("sangam.connectors.runtime")

MAX_TOOL_RUNS_PER_CALL = 12
READ_ACTIONS = {"calendar_find_free_slots", "sheet_lookup", "order_status"}
_background: Set["asyncio.Task[Any]"] = set()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def is_connector_tool(name: str) -> bool:
    action = catalog.ACTIONS.get(name or "")
    return action is not None and action.phase == "live"


def _sessions(session: AsyncSession) -> async_sessionmaker:
    return async_sessionmaker(session.bind, class_=AsyncSession, expire_on_commit=False)


def _idem_key(tenant_id: str, call_id: Optional[str], key: str, args: Dict[str, Any]) -> str:
    raw = json.dumps([tenant_id, call_id or "", key, args], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


async def _available(session: AsyncSession, tenant_id: str, agent_id: str) -> Dict[str, Dict[str, Any]]:
    items = await service.effective_actions(session, tenant_id, agent_id or service.BUSINESS_DEFAULT)
    return {i["key"]: i for i in items if i["available"]}


async def connector_tool_schemas(
    session: AsyncSession,
    tenant_id: str,
    agent_id: str,
    language: Optional[str] = None,
    enabled_slugs: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """OpenAI function schemas for the live actions this agent may use now.

    Each carries "x_sangam" (filler line, timeout) for the engine; strip it
    before the LLM sees the tools.
    """
    allowed = await _available(session, tenant_id, agent_id)
    slugs = {s.lower() for s in enabled_slugs} if enabled_slugs is not None else None
    out = []
    for key, item in allowed.items():
        action = catalog.ACTIONS[key]
        if action.phase != "live" or (slugs is not None and action.slug not in slugs):
            continue
        schema = catalog.openai_schema(action)
        schema["x_sangam"] = {
            "filler": catalog.filler_for(language),
            "timeout_s": app_settings.connectors_live_timeout_seconds,
            "phase": "live",
            "app": action.slug,
        }
        out.append(schema)
    return out


def _result(status: str, say: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"status": status, "say": say, "data": data or {}}


def _speak(action: catalog.Action, data: Any, args: Dict[str, Any], settings: Dict[str, Any], ctx: Dict[str, Any]) -> str:
    if action.key == "order_status":
        return catalog.order_status_text(data, args, settings, ctx.get("caller_number"))
    return action.speak(data, args, settings)


async def _execute(
    factory: async_sessionmaker,
    *,
    execution_id: Any,
    tenant_id: str,
    action: catalog.Action,
    composio_user: str,
    account_id: str,
    arguments: Dict[str, Any],
    args: Dict[str, Any],
    settings: Dict[str, Any],
    ctx: Dict[str, Any],
    timeout: float,
) -> Dict[str, Any]:
    started = time.monotonic()
    status, say, error, log_id, payload = "done", "", None, None, {}
    try:
        res = await client.execute(
            action.tool,
            user_id=composio_user,
            connected_account_id=account_id,
            arguments=arguments,
            toolkit=action.slug,
            timeout=timeout,
        )
        log_id = res.get("log_id")
        if res.get("successful"):
            say = _speak(action, res.get("data"), args, settings, ctx)
            payload = {"say": say}
        else:
            status, error = "failed", str(res.get("error") or "the app refused")[:300]
    except ComposioError as exc:
        status, error = "failed", str(exc)[:300]
        if exc.status in (401, 403):
            async with factory() as s:
                await service.mark_expired(s, tenant_id, action.slug)
                await s.commit()
    except Exception:  # never let a tool crash the call
        logger.exception("Connector action %s crashed", action.key)
        status, error = "failed", "internal error"
    if status == "failed":
        say = (
            f"{action.title} did not work this time. Don't try again; tell the caller the team will "
            "follow up, and carry on."
        )
    async with factory() as s:
        row = await s.get(ConnectorExecution, execution_id)
        if row is not None:
            row.status = status
            row.say = say
            row.error = error
            row.composio_log_id = log_id
            row.result_json = payload
            row.seconds = round(time.monotonic() - started, 2)
            row.finished_at = _now()
            await s.commit()
    return _result(status, say)


def _pending_say(action: catalog.Action) -> str:
    if action.key in READ_ACTIONS:
        return (
            f"{action.title} is slow to answer. Tell the caller you're still checking, then ask for it "
            "again once; if it is still not ready, offer a callback with the answer."
        )
    return (
        f"{action.title} is being done. Tell the caller it's in progress and they'll get a confirmation; "
        "don't wait for it."
    )


async def _start_run(
    session: AsyncSession,
    *,
    tenant_id: str,
    agent_id: str,
    call_id: Optional[str],
    action: catalog.Action,
    args: Dict[str, Any],
    item: Dict[str, Any],
    ctx: Dict[str, Any],
    timeout: float,
) -> Dict[str, Any]:
    """Record the run, start it, and wait at most ``timeout`` for it."""
    factory = _sessions(session)
    settings = catalog.with_defaults(action, item["settings"])
    idem = _idem_key(tenant_id, call_id, action.key, args)
    async with factory() as s:
        prior = (await s.execute(select(ConnectorExecution).where(ConnectorExecution.idem_key == idem))).scalar_one_or_none()
        if prior is not None:
            if prior.status == "done":
                return _result("done", prior.say or "Already done.", {"repeat": True})
            if prior.status == "running":
                return _result("pending", _pending_say(action))
            return _result("failed", prior.say or f"{action.title} did not work.")
        try:
            arguments = action.build(args, settings, ctx)
        except catalog.ActionInputError as exc:
            return _result("failed", f"Can't do that: {exc}. Ask the caller and try again with the right details.")
        row = ConnectorExecution(
            tenant_id=tenant_id,
            agent_id=agent_id,
            call_id=call_id,
            action_key=action.key,
            phase=action.phase,
            idem_key=idem,
            status="running",
            simulated=not client.live,
            summary=catalog._clip(action.summarize(args, ctx), 300),
        )
        s.add(row)
        try:
            await s.commit()
        except IntegrityError:
            return _result("pending", _pending_say(action))
        execution_id = row.id
    composio_user = await service.composio_user_id(session, tenant_id)
    task = asyncio.create_task(
        _execute(
            factory,
            execution_id=execution_id,
            tenant_id=tenant_id,
            action=action,
            composio_user=composio_user,
            account_id=item["_account"].composio_account_id,
            arguments=arguments,
            args=args,
            settings=settings,
            ctx=ctx,
            # The app call itself may run on in the background well past the
            # live deadline; it just stops holding the call.
            timeout=max(timeout, app_settings.connectors_after_call_timeout_seconds),
        )
    )
    _background.add(task)
    task.add_done_callback(_background.discard)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    except asyncio.TimeoutError:
        return _result("pending", _pending_say(action))


async def run_connector_tool(
    session: AsyncSession,
    tenant_id: str,
    agent_id: str,
    call_id: Optional[str],
    name: str,
    arguments: Any,
    language: Optional[str] = None,
    call_context: Optional[Dict[str, Any]] = None,
    enabled_slugs: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Run one live action the LLM asked for. Always returns within the live timeout.

    enabled_slugs is the agent's own app list (Agent.connectors); an app not in
    it is refused even if its actions are switched on here.
    """
    action = catalog.ACTIONS.get(name or "")
    if action is None or action.phase != "live":
        return _result("not_allowed", "That tool is not available. Carry on without it.")
    if enabled_slugs is not None and action.slug not in {x.lower() for x in enabled_slugs}:
        return _result("not_allowed", f"{action.title} is not set up for this agent. Carry on without it.")
    allowed = await _available(session, tenant_id, agent_id)
    item = allowed.get(action.key)
    if item is None:
        return _result("not_allowed", f"{action.title} is not set up for this business. Carry on without it.")
    try:
        args = catalog.validate_args(action, arguments if arguments is not None else {})
    except catalog.ActionInputError as exc:
        return _result("failed", f"Can't do that: {exc}. Ask the caller and try again with the right details.")
    if call_id:
        runs = (
            await session.execute(
                select(func.count()).select_from(ConnectorExecution).where(
                    ConnectorExecution.tenant_id == tenant_id, ConnectorExecution.call_id == call_id
                )
            )
        ).scalar_one()
        if runs >= MAX_TOOL_RUNS_PER_CALL:
            return _result("not_allowed", "Too many app actions on this call. Carry on without them.")
    ctx = {**(call_context or {}), "language": language}
    return await _start_run(
        session,
        tenant_id=tenant_id,
        agent_id=agent_id,
        call_id=call_id,
        action=action,
        args=args,
        item=item,
        ctx=ctx,
        timeout=app_settings.connectors_live_timeout_seconds,
    )


async def run_after_call_actions(
    session: AsyncSession,
    tenant_id: str,
    agent_id: str,
    call_id: Optional[str],
    outcome: Dict[str, Any],
    enabled_slugs: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Run every after-call action this agent has enabled, once per call.

    ``outcome`` is the brain's record_outcome payload (summary, outcome,
    opt_out, callback_requested, callback_time, fields, transferred) plus
    caller_number, language, direction and duration_seconds.
    """
    allowed = await _available(session, tenant_id, agent_id)
    ctx = dict(outcome or {})
    jobs = []
    results: List[Dict[str, Any]] = []
    for key, item in allowed.items():
        action = catalog.ACTIONS[key]
        if action.phase != "after_call":
            continue
        if enabled_slugs is not None and action.slug not in {x.lower() for x in enabled_slugs}:
            continue
        settings = catalog.with_defaults(action, item["settings"])
        reason = action.skip_if(settings, ctx)
        if reason:
            results.append({"action": key, "status": "skipped", "reason": reason})
            continue
        jobs.append(
            (
                key,
                _start_run(
                    session,
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    call_id=call_id,
                    action=action,
                    args={},
                    item=item,
                    ctx=ctx,
                    timeout=app_settings.connectors_after_call_timeout_seconds,
                ),
            )
        )
    done = await asyncio.gather(*(j for _, j in jobs), return_exceptions=True)
    for (key, _), res in zip(jobs, done, strict=True):
        if isinstance(res, BaseException):
            logger.exception("After-call action %s failed", key, exc_info=res)
            results.append({"action": key, "status": "failed"})
        else:
            results.append({"action": key, "status": res["status"]})
    return results


async def has_active_connections(session: AsyncSession, tenant_id: str) -> bool:
    accounts = await service.accounts_by_slug(session, tenant_id)
    return any(a.status == "active" for a in accounts.values())


async def run_after_call_in_background(bind: Any, tenant_id: str, agent_id: str, call_id: Optional[str], outcome: Dict[str, Any]) -> None:
    """For webhook routes: run after-call actions once the response has gone."""
    factory = async_sessionmaker(bind, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as s:
            await run_after_call_actions(s, tenant_id, agent_id, call_id, outcome)
    except Exception:
        logger.exception("After-call connector actions failed")


async def drain_background() -> None:
    """Tests and shutdown: wait for in-flight app calls."""
    while _background:
        await asyncio.gather(*list(_background), return_exceptions=True)
