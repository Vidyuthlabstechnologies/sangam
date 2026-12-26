"""Connecting and disconnecting apps, and which actions each agent may use.

Separation between businesses rests on three things, all server-side:
  * every row and query is keyed on the tenant id that resolve_tenant proved;
  * each business has its own random Composio user id, and every Composio call
    passes it together with the connected account id stored for that tenant,
    so Composio itself refuses an account that belongs to another user;
  * a connection only counts once the server has asked Composio about the
    exact account id it started, and checked its user and app. The browser's
    word ("status=success") is never trusted.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.connectors import catalog
from app.core.connectors.composio_client import ACTIVE, ENDED, ComposioError, client
from app.models.connector import ConnectorAccount, ConnectorAgentAction, ConnectorExecution, ConnectorTenant

logger = logging.getLogger("sangam.connectors")

ATTEMPT_TTL = timedelta(minutes=30)
BUSINESS_DEFAULT = "*"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ConnectorNotFound(Exception):
    pass


async def composio_user_id(session: AsyncSession, tenant_id: str) -> str:
    row = (
        await session.execute(select(ConnectorTenant).where(ConnectorTenant.tenant_id == tenant_id))
    ).scalar_one_or_none()
    if row is not None:
        return row.composio_user_id
    row = ConnectorTenant(tenant_id=tenant_id, composio_user_id="sg_" + secrets.token_hex(12))
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        row = (
            await session.execute(select(ConnectorTenant).where(ConnectorTenant.tenant_id == tenant_id))
        ).scalar_one()
    return row.composio_user_id


async def accounts_by_slug(session: AsyncSession, tenant_id: str) -> Dict[str, ConnectorAccount]:
    rows = (
        await session.execute(select(ConnectorAccount).where(ConnectorAccount.tenant_id == tenant_id))
    ).scalars().all()
    return {r.slug: r for r in rows}


def _actions_for_slug(slug: str) -> List[catalog.Action]:
    return [a for a in catalog.ACTIONS.values() if a.slug == slug]


def connector_view(app: catalog.App, account: Optional[ConnectorAccount]) -> Dict[str, Any]:
    status = account.status if account else "not_connected"
    return {
        "slug": app.slug,
        "name": app.name,
        "category": app.category,
        "description": app.description,
        "setup_note": app.setup_note or None,
        "logo_url": f"https://logos.composio.dev/api/{app.slug}",
        "connected": status == "active",
        "status": status,
        "connected_account": account.account_label if account and status == "active" else None,
        "live": client.live and not (account.simulated if account else False),
        "actions": [{"key": a.key, "title": a.title, "phase": a.phase} for a in _actions_for_slug(app.slug)],
    }


async def list_connectors(session: AsyncSession, tenant_id: str) -> List[Dict[str, Any]]:
    accounts = await accounts_by_slug(session, tenant_id)
    return [connector_view(app, accounts.get(slug)) for slug, app in catalog.APPS.items()]


def _app(slug: str) -> catalog.App:
    app = catalog.APPS.get((slug or "").lower())
    if app is None:
        raise ConnectorNotFound(slug)
    return app


async def start_connect(
    session: AsyncSession, tenant_id: str, slug: str, callback_base: str, return_to: str = "app"
) -> Dict[str, Any]:
    """Begin connecting an app. Returns the hosted page the browser should open."""
    app = _app(slug)
    user_id = await composio_user_id(session, tenant_id)
    auth_config_id = await client.auth_config_for(app.slug, managed_available=app.managed_auth)
    token = secrets.token_urlsafe(32)
    callback_url = f"{callback_base.rstrip('/')}/connectors/callback?attempt={token}"
    link = await client.create_link(auth_config_id=auth_config_id, user_id=user_id, callback_url=callback_url)

    account = (await accounts_by_slug(session, tenant_id)).get(app.slug)
    if account is None:
        account = ConnectorAccount(tenant_id=tenant_id, slug=app.slug)
        session.add(account)
    previous = account.composio_account_id if account.status != "active" else None
    account.status = "pending"
    account.composio_account_id = link["connected_account_id"]
    account.auth_config_id = auth_config_id
    account.account_label = None
    account.attempt_hash = _hash(token)
    account.attempt_expires_at = _now() + ATTEMPT_TTL
    account.simulated = not client.live
    account.return_to = "web" if return_to == "web" else "app"
    await session.flush()
    # An earlier attempt that never finished is dead weight in Composio.
    if previous and previous != account.composio_account_id:
        try:
            await client.delete_account(previous)
        except ComposioError:
            logger.info("Could not clean up an abandoned %s connection", app.slug)
    return {"redirect_url": link["redirect_url"], "status": "pending", "slug": app.slug}


def _label_from(body: Dict[str, Any]) -> Optional[str]:
    for key in ("alias", "account_label", "email", "user_email", "display_name", "name"):
        v = body.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()[:120]
    for nested in ("data", "params", "meta"):
        sub = body.get(nested)
        if isinstance(sub, dict):
            for key in ("email", "user_email", "account_email", "display_name", "shop", "store_name"):
                v = sub.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()[:120]
    return None


async def verify(session: AsyncSession, account: ConnectorAccount) -> ConnectorAccount:
    """Ask Composio about the exact account we started, and believe only that."""
    if not account.composio_account_id:
        account.status = "not_connected"
        return account
    expected_user = await composio_user_id(session, account.tenant_id)
    try:
        body = await client.get_account(account.composio_account_id)
    except ComposioError as exc:
        if exc.status == 404:
            account.status = "failed"
        return account
    owner = body.get("user_id") or body.get("userId")
    toolkit = (body.get("toolkit") or {}).get("slug") if isinstance(body.get("toolkit"), dict) else None
    auth_cfg = (body.get("auth_config") or {}).get("id") if isinstance(body.get("auth_config"), dict) else None
    if (owner and owner != expected_user) or (toolkit and toolkit.lower() != account.slug) or (
        auth_cfg and account.auth_config_id and auth_cfg != account.auth_config_id
    ):
        logger.warning("Composio account for %s did not match its tenant/app; refusing it", account.slug)
        account.status = "failed"
        return account
    status = str(body.get("status") or "").upper()
    if status == ACTIVE:
        account.status = "active"
        account.account_label = _label_from(body) or account.account_label
        account.attempt_hash = None
        account.attempt_expires_at = None
    elif status == "EXPIRED":
        account.status = "expired"
    elif status in ENDED:
        account.status = "failed"
    else:
        account.status = "pending"
    return account


async def complete_callback(session: AsyncSession, token: str) -> Optional[ConnectorAccount]:
    """The browser came back from the hosted page. Single use, short-lived."""
    if not token or len(token) > 100:
        return None
    account = (
        await session.execute(select(ConnectorAccount).where(ConnectorAccount.attempt_hash == _hash(token)))
    ).scalar_one_or_none()
    if account is None:
        return None
    if account.attempt_expires_at and account.attempt_expires_at < _now():
        account.attempt_hash = None
        if account.status == "pending":
            account.status = "failed"
        return account
    await verify(session, account)
    account.attempt_hash = None
    return account


async def refresh(session: AsyncSession, tenant_id: str, slug: str) -> Dict[str, Any]:
    app = _app(slug)
    account = (await accounts_by_slug(session, tenant_id)).get(app.slug)
    if account is not None and account.status in ("pending", "active", "expired"):
        await verify(session, account)
    return connector_view(app, account)


async def disconnect(session: AsyncSession, tenant_id: str, slug: str) -> None:
    app = _app(slug)
    account = (await accounts_by_slug(session, tenant_id)).get(app.slug)
    if account is None:
        return
    if account.composio_account_id:
        await client.delete_account(account.composio_account_id)
    await session.delete(account)


async def mark_expired(session: AsyncSession, tenant_id: str, slug: str) -> None:
    account = (await accounts_by_slug(session, tenant_id)).get(slug)
    if account is not None and account.status == "active":
        account.status = "expired"


async def purge_tenant(session: AsyncSession, tenant_id: str) -> List[str]:
    """Business deleted: drop its app connections here and at Composio."""
    deleted: List[str] = []
    for account in (await accounts_by_slug(session, tenant_id)).values():
        if account.composio_account_id:
            try:
                await client.delete_account(account.composio_account_id)
            except ComposioError:
                logger.warning("Composio connection for a deleted business could not be removed remotely")
    for label, model in (
        ("connector_accounts", ConnectorAccount),
        ("connector_agent_actions", ConnectorAgentAction),
        ("connector_executions", ConnectorExecution),
        ("connector_identity", ConnectorTenant),
    ):
        result = await session.execute(delete(model).where(model.tenant_id == tenant_id))
        if (getattr(result, "rowcount", 0) or 0) > 0:
            deleted.append(label)
    return deleted


# ---------------------------------------------------------------- agent actions
async def _action_rows(session: AsyncSession, tenant_id: str, agent_id: str) -> Dict[str, Dict[str, ConnectorAgentAction]]:
    ids = {agent_id, BUSINESS_DEFAULT}
    rows = (
        await session.execute(
            select(ConnectorAgentAction).where(
                ConnectorAgentAction.tenant_id == tenant_id, ConnectorAgentAction.agent_id.in_(ids)
            )
        )
    ).scalars().all()
    out: Dict[str, Dict[str, ConnectorAgentAction]] = {}
    for r in rows:
        out.setdefault(r.action_key, {})[r.agent_id] = r
    return out


async def effective_actions(
    session: AsyncSession, tenant_id: str, agent_id: str
) -> List[Dict[str, Any]]:
    """Every action with whether this agent may use it right now, and its settings."""
    accounts = await accounts_by_slug(session, tenant_id)
    rows = await _action_rows(session, tenant_id, agent_id)
    out = []
    for key, action in catalog.ACTIONS.items():
        per = rows.get(key, {})
        row = per.get(agent_id) or per.get(BUSINESS_DEFAULT)
        settings = dict(row.settings_json or {}) if row else {}
        if agent_id != BUSINESS_DEFAULT and per.get(agent_id) and per.get(BUSINESS_DEFAULT):
            # Agent settings override the business defaults key by key.
            settings = {**(per[BUSINESS_DEFAULT].settings_json or {}), **settings}
        account = accounts.get(action.slug)
        connected = account is not None and account.status == "active"
        missing = catalog.missing_settings(action, settings)
        out.append(
            {
                "key": key,
                "title": action.title,
                "slug": action.slug,
                "phase": action.phase,
                "enabled": bool(row.enabled) if row else False,
                "connected": connected,
                "missing_settings": missing,
                "available": bool(row and row.enabled and connected and not missing),
                "settings": settings,
                "setting_fields": [
                    {"key": s.key, "label": s.label, "required": s.required, "default": s.default}
                    for s in action.settings
                ],
                "_account": account,
            }
        )
    return out


def public_action(item: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


async def set_agent_actions(
    session: AsyncSession, tenant_id: str, agent_id: str, items: List[Dict[str, Any]]
) -> None:
    existing = (await _action_rows(session, tenant_id, agent_id))
    for item in items:
        key = str(item.get("key") or "")
        action = catalog.ACTIONS.get(key)
        if action is None:
            raise catalog.ActionInputError(f"unknown action {key}")
        settings = catalog.validate_settings(action, item.get("settings"))
        enabled = bool(item.get("enabled", True))
        if enabled:
            inherited = {}
            if agent_id != BUSINESS_DEFAULT and existing.get(key, {}).get(BUSINESS_DEFAULT):
                inherited = existing[key][BUSINESS_DEFAULT].settings_json or {}
            missing = catalog.missing_settings(action, {**inherited, **settings})
            if missing:
                raise catalog.ActionInputError(f"{key} needs {', '.join(missing)}")
        row = existing.get(key, {}).get(agent_id)
        if row is None:
            row = ConnectorAgentAction(tenant_id=tenant_id, agent_id=agent_id, action_key=key)
            session.add(row)
        row.enabled = enabled
        row.settings_json = settings
    await session.flush()


async def recent_activity(session: AsyncSession, tenant_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    rows = (
        await session.execute(
            select(ConnectorExecution)
            .where(ConnectorExecution.tenant_id == tenant_id)
            .order_by(ConnectorExecution.created_at.desc())
            .limit(max(1, min(limit, 100)))
        )
    ).scalars().all()
    return [
        {
            "id": str(r.id),
            "action": r.action_key,
            "agent_id": r.agent_id,
            "phase": r.phase,
            "status": r.status,
            "simulated": r.simulated,
            "call_id": r.call_id,
            "summary": r.summary,
            "error": r.error,
            "at": r.created_at.isoformat(),
            "seconds": r.seconds,
        }
        for r in rows
    ]
