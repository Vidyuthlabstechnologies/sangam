from datetime import datetime, timezone
from contextlib import asynccontextmanager

import hmac

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.config import settings, validate_production_settings
from app.api.workflows import router as workflows_router
from app.api.actors import router as actors_router
from app.api.approvals import router as approvals_router
from app.api.coordination import router as coordination_router
from app.api.sarvam_ai import router as sarvam_router
from app.api.capabilities import router as capabilities_router
from app.api.templates import router as templates_router
from app.api.mcp import router as mcp_router
from app.api.auth import router as auth_router
from app.api.ws import router as ws_router
from app.api.analytics import router as analytics_router
from app.api.notifications import router as notifications_router
from app.api.autonomous import router as autonomous_router
from app.api.govstack import router as govstack_router
from app.api.vendors import router as vendors_router
from app.api.voice import router as voice_router
from app.api.agent_callbacks import router as agent_callbacks_router
from app.api.agent_callbacks import webhook_router as agent_webhook_router
from app.api.onboarding import router as onboarding_router
from app.api.phone import internal_router as phone_internal_router
from app.api.phone import router as phone_router
from app.api.business_setup import router as business_setup_router
from app.api.legal import router as legal_router
from app.api.voice_agents import router as voice_agents_router
from app.api.voice_agents import webhook_router as voice_agents_webhook_router
from app.api.campaigns import router as campaigns_router
from app.api.billing import router as billing_router
from app.api.agents import router as agents_router, internal_router as agents_internal_router
from app.api.agent_setup import router as agent_setup_router
from app.api.lines import router as lines_router
from app.api.lines import admin_router as plivo_numbers_router
from app.api.lines import internal_router as internal_lines_router
from app.api.calls import router as calls_router
from app.api.voices import router as voices_router
from app.api.dialects import router as dialects_router
from app.api.connectors import router as connectors_router
from app.core.health import collect_readiness
from app.core.middleware import (
    RequestIDMiddleware,
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
    RateLimitMiddleware,
    MetricsMiddleware,
    GlobalExceptionHandler,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_production_settings(settings)
    await _ensure_tables_and_seed()
    yield


async def _ensure_added_columns() -> None:
    """Add columns introduced after the first create_all on an existing database.

    create_all does not ALTER existing tables. SQLite (tests, local) and Postgres
    (the shared deployment) both accept ADD COLUMN for these nullable fields.
    """
    import logging

    from sqlalchemy import inspect, text

    from app.db.session import engine

    statements = (
        ("actors", "created_by_id", "VARCHAR(36)"),
        ("actors", "zitadel_sub", "VARCHAR(256)"),
        ("actors", "zitadel_org_id", "VARCHAR(128)"),
        ("vendors", "owner_actor_id", "VARCHAR(36)"),
        ("vendors", "organization_id", "VARCHAR(128)"),
        ("workflows", "organization_id", "VARCHAR(128)"),
        ("tenant_wallets", "metering_key", "VARCHAR(128)"),
        ("extracted_documents", "storage_key", "VARCHAR(512)"),
        ("tenant_wallets", "dlt_entity_id", "VARCHAR(64)"),
        ("tenant_wallets", "caller_id", "VARCHAR(20)"),
        ("tenant_wallets", "retention_days", "INTEGER"),
        ("call_campaigns", "purpose", "VARCHAR(16) NOT NULL DEFAULT 'service'"),
        ("samvaad_call_attempts", "user_phone", "VARCHAR(20)"),
        ("tenant_wallets", "call_provider", "VARCHAR(16) NOT NULL DEFAULT 'samvaad'"),
        ("agents", "business_name", "VARCHAR(120)"),
        ("agents", "business_description", "TEXT"),
        ("agents", "dialect_mode", "VARCHAR(40)"),
        ("agents", "dialect_voice", "VARCHAR(8)"),
        ("agents", "handover_mode", "VARCHAR(16)"),
        ("agent_calls", "dialect", "JSON"),
        ("samvaad_call_attempts", "dialect", "VARCHAR(40)"),
        ("samvaad_agent_bindings", "dialect_variants", "JSON"),
        ("campaign_contacts", "dialect", "VARCHAR(40)"),
        ("call_campaigns", "dialect_mode", "VARCHAR(40) NOT NULL DEFAULT 'auto'"),
        ("tenant_wallets", "dialect_training_opt_in", "BOOLEAN"),
        ("store_purchases", "token_encrypted", "TEXT"),
        ("store_purchases", "checked_at", "TIMESTAMP"),
        ("vobiz_accounts", "unpaid_since", "TIMESTAMP"),
    )
    try:
        async with engine.begin() as conn:
            def _sync(sync_conn):
                insp = inspect(sync_conn)
                tables = set(insp.get_table_names())
                for table, column, coltype in statements:
                    if table not in tables:
                        continue
                    present = {col["name"] for col in insp.get_columns(table)}
                    if column in present:
                        continue
                    sync_conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}"))

            await conn.run_sync(_sync)
    except Exception:
        logging.getLogger("sangam.startup").exception("Column backfill skipped")


async def _ensure_tables_and_seed() -> None:
    """Create missing tables and, outside production, seed the two pilot businesses. Never blocks startup."""
    import logging

    from app.core.tenants import seed_demo_tenants
    from app.db.base import Base
    from app.db.session import async_session_factory, engine
    from app.models import sangamitra_release  # noqa: F401  (registers the tables)
    from app.models import vobiz_account  # noqa: F401

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        # Before anything reads a table: the seed below selects every mapped
        # column, so on a database from an older release it failed on the new
        # ones, and the backfill after it never ran.
        await _ensure_added_columns()
        async with async_session_factory() as session:
            if settings.environment.strip().lower() == "production":
                logging.getLogger("sangam.startup").info(
                    "Skipping pilot tenant seed in production"
                )
            else:
                await seed_demo_tenants(session)
    except Exception:
        logging.getLogger("sangam.startup").exception("Table setup/seed skipped")


_PRODUCTION = settings.environment.strip().lower() == "production"

# The interactive docs and schema map every route for a stranger. Keep them
# for local work; production serves none of them.
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    docs_url=None if _PRODUCTION else "/docs",
    redoc_url=None if _PRODUCTION else "/redoc",
    openapi_url=None if _PRODUCTION else "/openapi.json",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allow_origins.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class ApiV1AliasMiddleware:
    """Web calls `/api/v1/...`. Routers are mounted at the root, and `/api/v1` itself is the index."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if not path.startswith("/api/v1/"):
            await self.app(scope, receive, send)
            return

        scope = dict(scope)
        rewritten = path[len("/api/v1"):] or "/"
        scope["path"] = rewritten
        if scope.get("raw_path") is not None:
            scope["raw_path"] = rewritten.encode("ascii")

        async def send_aliased(message):
            if message["type"] == "http.response.start":
                headers = []
                for key, value in message.get("headers", []):
                    if key.lower() == b"location":
                        location = value.decode("latin1")
                        if location.startswith("/") and not location.startswith("/api/v1"):
                            value = f"/api/v1{location}".encode("latin1")
                    headers.append((key, value))
                message = dict(message)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_aliased)


app.add_middleware(RequestIDMiddleware)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(MetricsMiddleware)
app.add_middleware(ApiV1AliasMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

GlobalExceptionHandler.register(app)

app.include_router(workflows_router)
app.include_router(actors_router)
app.include_router(approvals_router)
app.include_router(coordination_router)
app.include_router(sarvam_router)
app.include_router(capabilities_router)
app.include_router(templates_router)
app.include_router(mcp_router)
app.include_router(auth_router)
app.include_router(ws_router)
app.include_router(analytics_router)
app.include_router(notifications_router)
app.include_router(autonomous_router)
app.include_router(govstack_router)
app.include_router(vendors_router)
app.include_router(voice_router)
app.include_router(agent_callbacks_router)
app.include_router(agent_webhook_router)
app.include_router(onboarding_router)
app.include_router(business_setup_router)
app.include_router(phone_router)
app.include_router(phone_internal_router)
app.include_router(legal_router)
app.include_router(voice_agents_router)
app.include_router(voice_agents_webhook_router)
app.include_router(campaigns_router)
app.include_router(billing_router)
app.include_router(agents_router)
app.include_router(agent_setup_router)
app.include_router(agents_internal_router)
app.include_router(lines_router)
app.include_router(plivo_numbers_router)
app.include_router(internal_lines_router)
app.include_router(calls_router)
app.include_router(voices_router)
app.include_router(dialects_router)
app.include_router(connectors_router)


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/ready")
async def ready():
    code, body = await collect_readiness()
    return JSONResponse(status_code=code, content=body)


@app.get("/metrics", include_in_schema=False)
async def metrics(request: Request):
    """Prometheus metrics. In production only with METRICS_TOKEN as a bearer token.

    Traffic and error counts per route tell an attacker what is in use and
    when a probe starts failing, so the public internet does not get them.
    """
    if settings.environment.strip().lower() == "production":
        expected = (settings.metrics_token or "").strip()
        sent = request.headers.get("authorization", "")
        sent = sent[7:].strip() if sent[:7].lower() == "bearer " else ""
        if not expected or not sent or not hmac.compare_digest(sent.encode(), expected.encode()):
            raise HTTPException(status_code=404, detail="Not Found")
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/v1")
async def root():
    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "endpoints": {
            "workflows": "/workflows",
            "actors": "/actors",
            "approvals": "/approvals",
            "docs": "/docs",
            "health": "/health",
        },
    }
