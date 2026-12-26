"""App connectors through Composio: per-business connections, per-agent action
choices, and a log of every action run.

Every row carries ``tenant_id`` and every query filters on it. A business's
Composio identity (``ConnectorTenant.composio_user_id``) is a random id, never
the tenant id, so nothing about a business leaks to Composio and two
environments that share a Composio project cannot collide.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ConnectorTenant(Base):
    __tablename__ = "connector_tenants"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    composio_user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, nullable=False)


class ConnectorAccount(Base):
    """One connected app (toolkit) for one business."""

    __tablename__ = "connector_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "slug", name="uq_connector_account_tenant_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(40), nullable=False)
    # not_connected | pending | active | expired | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    composio_account_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    auth_config_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    account_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # sha256 of the one-time browser return token, and when it stops working.
    attempt_hash: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    attempt_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Where the browser goes after the hosted page: "app" (deep link) or "web".
    return_to: Mapped[str] = mapped_column(String(8), default="app", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now, nullable=False)


class ConnectorAgentAction(Base):
    """Whether one agent may use one action, and that action's settings.

    ``agent_id`` "*" is the business default, used for agents with no row.
    """

    __tablename__ = "connector_agent_actions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "agent_id", "action_key", name="uq_connector_agent_action"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    action_key: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    settings_json: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now, nullable=False)


class ConnectorExecution(Base):
    """One run of one action. ``idem_key`` makes a repeated tool call a no-op."""

    __tablename__ = "connector_executions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    call_id: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    action_key: Mapped[str] = mapped_column(String(64), nullable=False)
    phase: Mapped[str] = mapped_column(String(16), nullable=False)
    idem_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # running | done | failed | not_allowed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    say: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    composio_log_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True, nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
