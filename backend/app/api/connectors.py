"""App connectors (Composio): each business connects its own apps, and chooses
which actions each of its agents may use during or after a call.

  GET    /connectors                          apps, with this business's connection status
  POST   /connectors/{slug}/connect           -> {redirect_url}; open it in the browser
  GET    /connectors/callback?attempt=...     the browser lands here after the hosted page
  POST   /connectors/{slug}/refresh           re-check the connection with Composio
  DELETE /connectors/{slug}                   disconnect (here and at Composio)
  GET    /connectors/agents/{agent_id}/actions   which actions this agent may use
  PUT    /connectors/agents/{agent_id}/actions   change them; agent_id "*" = business default
  POST   /connectors/actions/{key}/test       try a live action once, as an agent would
  GET    /connectors/activity                 recent action runs

Every route except the browser callback needs the signed-in owner and goes
through resolve_tenant. The callback carries a one-time token bound to the
pending connection, and only reports what the server verified with Composio.
"""
from __future__ import annotations

import html
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.config import settings
from app.core.connectors import catalog, runtime, service
from app.core.connectors.composio_client import ComposioError
from app.db.session import get_session
from app.models.actor import Actor
from app.models.connector import ConnectorExecution

router = APIRouter(prefix="/connectors", tags=["connectors"])
logger = logging.getLogger("sangam.connectors.api")

_AGENT_ID = re.compile(r"^(\*|[A-Za-z0-9][A-Za-z0-9_\-]{0,63})$")
TEST_RUNS_PER_HOUR = 20


class ActionChoice(BaseModel):
    key: str = Field(..., max_length=64)
    enabled: bool = True
    settings: Dict[str, Any] = Field(default_factory=dict)


class ActionChoices(BaseModel):
    actions: List[ActionChoice] = Field(..., max_length=len(catalog.ACTIONS))


class ActionTest(BaseModel):
    arguments: Dict[str, Any] = Field(default_factory=dict)
    caller_number: Optional[str] = Field(None, max_length=20)
    language: Optional[str] = Field("en", max_length=10)
    agent_id: str = Field("*", max_length=64)


def _agent(agent_id: str) -> str:
    if not _AGENT_ID.match(agent_id or ""):
        raise HTTPException(status_code=422, detail="agent_id has unexpected characters")
    return agent_id


def _callback_base(request: Request) -> str:
    base = (settings.public_base_url or "").strip().rstrip("/")
    return base or str(request.base_url).rstrip("/")


def _web_app_base() -> str:
    base = getattr(settings, "web_app_url", None) or settings.app_url or ""
    base = base.strip().rstrip("/")
    return base if base.startswith(("https://", "http://localhost", "http://127.0.0.1")) else ""


def _composio_failure(exc: ComposioError) -> HTTPException:
    if exc.status == 409:
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=502, detail="The app service did not respond. Try again in a minute.")


@router.get("", response_model=List[Dict[str, Any]])
async def list_connectors(
    tenant_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    return await service.list_connectors(session, tid)


@router.get("/callback", response_class=HTMLResponse, include_in_schema=False)
async def connect_callback(
    attempt: str = Query("", max_length=100),
    session: AsyncSession = Depends(get_session),
):
    account = await service.complete_callback(session, attempt)
    await session.commit()
    if account is None:
        status, slug = "unknown", ""
    else:
        status, slug = account.status, account.slug
    web_base = _web_app_base()
    if account is not None and account.return_to == "web" and web_base:
        # Only ever our own configured web app, never a URL from the request.
        return RedirectResponse(
            f"{web_base}/connectors?slug={slug}&status={status}",
            status_code=303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    name = catalog.APPS[slug].name if slug in catalog.APPS else "the app"
    text = {
        "active": f"{name} is connected.",
        "pending": f"{name} is still connecting. Go back to the app and tap Refresh.",
    }.get(status, "That didn't work. Go back to the app and try connecting again.")
    link = f"sangamitra://connectors?slug={slug}&status={status}"
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'><title>Sangamitra</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:3rem 1.5rem;text-align:center;color:#1b1b1f}"
        "a{display:inline-block;margin-top:1.5rem;padding:.8rem 1.6rem;border-radius:2rem;"
        "background:#3a4ed6;color:#fff;text-decoration:none}</style></head><body>"
        f"<h2>{html.escape(text)}</h2><a href='{html.escape(link)}'>Back to Sangamitra</a>"
        "</body></html>"
    )
    return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/{slug}/connect", response_model=Dict[str, Any])
async def connect(
    slug: str,
    request: Request,
    tenant_id: Optional[str] = Query(None),
    return_to: Literal["app", "web"] = Query("app"),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    """return_to=web sends the browser back to the web app's /connectors page instead of the app."""
    tid = await resolve_tenant(session, current_actor, tenant_id)
    try:
        out = await service.start_connect(session, tid, slug, _callback_base(request), return_to)
    except service.ConnectorNotFound:
        raise HTTPException(status_code=404, detail="Unknown app")
    except ComposioError as exc:
        await session.rollback()
        raise _composio_failure(exc)
    await session.commit()
    return out


@router.post("/{slug}/refresh", response_model=Dict[str, Any])
async def refresh(
    slug: str,
    tenant_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    try:
        out = await service.refresh(session, tid, slug)
    except service.ConnectorNotFound:
        raise HTTPException(status_code=404, detail="Unknown app")
    await session.commit()
    return out


@router.delete("/{slug}", status_code=204)
async def disconnect(
    slug: str,
    tenant_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    try:
        await service.disconnect(session, tid, slug)
    except service.ConnectorNotFound:
        raise HTTPException(status_code=404, detail="Unknown app")
    except ComposioError as exc:
        await session.rollback()
        raise _composio_failure(exc)
    await session.commit()
    return Response(status_code=204)


@router.get("/agents/{agent_id}/actions", response_model=List[Dict[str, Any]])
async def get_agent_actions(
    agent_id: str,
    tenant_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    items = await service.effective_actions(session, tid, _agent(agent_id))
    return [service.public_action(i) for i in items]


@router.put("/agents/{agent_id}/actions", response_model=List[Dict[str, Any]])
async def put_agent_actions(
    agent_id: str,
    body: ActionChoices,
    tenant_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    aid = _agent(agent_id)
    try:
        await service.set_agent_actions(session, tid, aid, [c.model_dump() for c in body.actions])
    except catalog.ActionInputError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    await session.commit()
    items = await service.effective_actions(session, tid, aid)
    return [service.public_action(i) for i in items]


@router.post("/actions/{key}/test", response_model=Dict[str, Any])
async def test_action(
    key: str,
    body: ActionTest,
    tenant_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    """Run one live action the way an agent would, so the owner can see it work."""
    tid = await resolve_tenant(session, current_actor, tenant_id)
    if not runtime.is_connector_tool(key):
        raise HTTPException(status_code=404, detail="Unknown live action")
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    recent = (
        await session.execute(
            select(func.count()).select_from(ConnectorExecution).where(
                ConnectorExecution.tenant_id == tid,
                ConnectorExecution.call_id.like("test_%"),
                ConnectorExecution.created_at >= since,
            )
        )
    ).scalar_one()
    if recent >= TEST_RUNS_PER_HOUR:
        raise HTTPException(status_code=429, detail="Too many test runs this hour")
    await session.commit()
    return await runtime.run_connector_tool(
        session,
        tid,
        _agent(body.agent_id),
        "test_" + secrets.token_hex(8),
        key,
        body.arguments,
        language=body.language,
        call_context={"caller_number": body.caller_number, "test": True},
    )


@router.get("/activity", response_model=List[Dict[str, Any]])
async def activity(
    tenant_id: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, current_actor, tenant_id)
    return await service.recent_activity(session, tid, limit)
