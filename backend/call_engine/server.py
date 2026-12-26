"""Sangam call engine: our own call loop, run as its own service.

    uvicorn call_engine.server:app --port 8080      (from backend/)

Routes:
    GET  /health                 whether the keys are set
    POST /calls                  place a call (X-Call-Engine-Secret header)
    GET  /calls/{call_id}        status, usage and measured cost (same header)
    POST /plivo/answer           Plivo fetches the stream XML here on answer
    WS   /plivo/ws               Plivo streams the call's audio here
    POST /plivo/hangup           Plivo reports the end of the call and its bill
    POST /plivo/inbound          a call to one of our lines (Plivo-signed); the
                                 business forwards its existing number here
    POST /plivo/inbound/hangup   end of an incoming call and its bill (Plivo-signed)

Week 1 keeps calls in memory, so run a single instance. Week 3 moves calls and
agents into the backend database.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as dtime
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from call_engine import plivo
from call_engine.agent import AgentConfig
from call_engine.costs import CallUsage, Rates, price

log = logging.getLogger("call_engine")

IST = ZoneInfo("Asia/Kolkata")
# TRAI: commercial calls only between 09:00 and 21:00 IST.
CALL_WINDOW = (dtime(9, 0), dtime(21, 0))
INDIAN_MOBILE = re.compile(r"^\+91[6-9]\d{9}$")
MAX_RECORDS = 1000
# A call holds a slot from dialling until it hangs up.
ACTIVE_STATUSES = {"dialling", "answered", "in_progress"}


@dataclass
class Settings:
    plivo_auth_id: str = ""
    plivo_auth_token: str = ""
    plivo_from_number: str = ""
    sarvam_api_key: str = ""
    public_url: str = ""
    # Admin secret for POST /calls; also signs per-call callback URLs.
    secret: str = ""
    # Calls one instance carries at once. A call used about 0.2 vCPU and
    # 220 MB in the simulation, so 4 leaves headroom on 1 vCPU / 1 GiB.
    max_active_calls: int = 4
    # Agents that answer our Plivo lines, keyed by the line's number in digits
    # (918012345678). A business forwards its existing number to its line.
    lines: dict[str, AgentConfig] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            plivo_auth_id=os.getenv("PLIVO_AUTH_ID", ""),
            plivo_auth_token=os.getenv("PLIVO_AUTH_TOKEN", ""),
            plivo_from_number=os.getenv("PLIVO_FROM_NUMBER", ""),
            sarvam_api_key=os.getenv("SARVAM_API_KEY", ""),
            public_url=os.getenv("CALL_ENGINE_PUBLIC_URL", ""),
            secret=os.getenv("CALL_ENGINE_SECRET", ""),
            max_active_calls=int(os.getenv("CALL_ENGINE_MAX_ACTIVE_CALLS", "4")),
            lines=parse_lines(os.getenv("CALL_ENGINE_LINES", "")),
        )

    def missing(self) -> list[str]:
        names = {
            "PLIVO_AUTH_ID": self.plivo_auth_id,
            "PLIVO_AUTH_TOKEN": self.plivo_auth_token,
            "PLIVO_FROM_NUMBER": self.plivo_from_number,
            "SARVAM_API_KEY": self.sarvam_api_key,
            "CALL_ENGINE_PUBLIC_URL": self.public_url,
            "CALL_ENGINE_SECRET": self.secret,
        }
        return [k for k, v in names.items() if not v]


def digits(number: str) -> str:
    return re.sub(r"\D", "", number or "")


def parse_lines(raw: str) -> dict[str, AgentConfig]:
    """CALL_ENGINE_LINES: JSON object, line number -> agent config."""
    if not raw.strip():
        return {}
    data = json.loads(raw)
    return {
        digits(number): AgentConfig.model_validate({**cfg, "inbound": True})
        for number, cfg in data.items()
    }


@dataclass
class CallRecord:
    call_id: str
    # The other party: who we called, or who called us.
    to: str
    agent: AgentConfig
    status: str = "dialling"
    direction: str = "outbound"
    plivo_uuid: str | None = None
    usage: CallUsage = field(default_factory=CallUsage)
    transcript: list[dict[str, str]] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(IST))

    def view(self, rates: Rates) -> dict:
        return {
            "call_id": self.call_id,
            "to": self.to[:-4] + "XXXX",
            "direction": self.direction,
            "status": self.status,
            "plivo_uuid": self.plivo_uuid,
            "created_at": self.created_at.isoformat(),
            "usage": self.usage.__dict__,
            "transcript": self.transcript,
            "cost_inr": price(self.usage, rates).as_dict(),
        }


class StartCall(BaseModel):
    to: str = Field(..., description="Indian mobile number, +91XXXXXXXXXX")
    agent: AgentConfig


def within_call_window(now: datetime | None = None) -> bool:
    now = (now or datetime.now(IST)).astimezone(IST)
    return CALL_WINDOW[0] <= now.time() < CALL_WINDOW[1]


def create_app(settings: Settings | None = None, rates: Rates | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    rates = rates or Rates.from_env()
    calls: OrderedDict[str, CallRecord] = OrderedDict()
    app = FastAPI(title="Sangam call engine", version="0.1.0")
    app.state.settings = settings
    app.state.calls = calls

    def remember(rec: CallRecord) -> None:
        calls[rec.call_id] = rec
        while len(calls) > MAX_RECORDS:
            calls.popitem(last=False)

    def require_admin(secret: str | None) -> None:
        if not settings.secret or not secret or not hmac.compare_digest(secret, settings.secret):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad or missing X-Call-Engine-Secret")

    def record_for(call_id: str, token: str | None) -> CallRecord:
        if not plivo.token_ok(settings.secret, call_id, token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "bad call token")
        rec = calls.get(call_id)
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown call")
        return rec

    @app.get("/health")
    async def health() -> dict:
        missing = settings.missing()
        return {"ok": True, "ready": not missing, "missing": missing}

    @app.post("/calls", status_code=status.HTTP_202_ACCEPTED)
    async def start(body: StartCall, x_call_engine_secret: str | None = Header(None)) -> dict:
        require_admin(x_call_engine_secret)
        missing = settings.missing()
        if missing:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"not configured: {', '.join(missing)}")
        if not INDIAN_MOBILE.match(body.to):
            raise HTTPException(422, "to must be an Indian mobile, +91XXXXXXXXXX")
        if not within_call_window():
            raise HTTPException(status.HTTP_409_CONFLICT, "calls are allowed only 09:00 to 21:00 IST")

        if active_calls() >= settings.max_active_calls:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "all call slots are busy, try again shortly")

        rec = CallRecord(call_id=uuid.uuid4().hex, to=body.to, agent=body.agent)
        remember(rec)
        try:
            rec.plivo_uuid = await plivo.start_call(
                auth_id=settings.plivo_auth_id,
                auth_token=settings.plivo_auth_token,
                from_number=settings.plivo_from_number,
                to_number=body.to,
                answer_url=plivo.callback_url(settings.public_url, "/plivo/answer", rec.call_id, settings.secret),
                hangup_url=plivo.callback_url(settings.public_url, "/plivo/hangup", rec.call_id, settings.secret),
                # A little headroom over the agent's own limit, which ends the call politely.
                time_limit=body.agent.max_call_seconds + 30,
            )
        except Exception as exc:
            rec.status = "failed"
            log.warning("plivo call failed for %s: %s", rec.call_id, exc)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the phone line refused the call") from exc
        return {"call_id": rec.call_id, "status": rec.status}

    @app.get("/calls/{call_id}")
    async def get_call(call_id: str, x_call_engine_secret: str | None = Header(None)) -> dict:
        require_admin(x_call_engine_secret)
        rec = calls.get(call_id)
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown call")
        return rec.view(rates)

    @app.api_route("/plivo/answer", methods=["GET", "POST"])
    async def answer(call: str, t: str | None = None) -> Response:
        rec = record_for(call, t)
        rec.status = "answered"
        xml = plivo.answer_xml(plivo.ws_url(settings.public_url, rec.call_id, settings.secret))
        return Response(content=xml, media_type="application/xml")

    def active_calls() -> int:
        return sum(1 for r in calls.values() if r.status in ACTIVE_STATUSES)

    def finish(rec: CallRecord, form: dict[str, str]) -> None:
        billed = plivo.billed_seconds(form)
        if billed is not None:
            rec.usage.billed_phone_seconds = billed
        rec.status = "completed" if billed else "not_answered"
        cost = price(rec.usage, rates)
        log.info(
            "call_cost call_id=%s seconds=%.0f total_inr=%.2f per_min=%s",
            rec.call_id, rec.usage.call_seconds, cost.total, cost.per_minute,
        )

    @app.post("/plivo/hangup")
    async def hangup(request: Request, call: str, t: str | None = None) -> dict:
        rec = record_for(call, t)
        finish(rec, {k: str(v) for k, v in (await request.form()).items()})
        return {"ok": True}

    async def signed_form(request: Request, path: str) -> dict[str, str]:
        """The webhook's form fields, or 403 unless Plivo signed it.

        Plivo signs the URL configured on the line, so the check uses our
        public URL rather than the one the proxy passed us.
        """
        form = {k: str(v) for k, v in (await request.form()).items()}
        url = settings.public_url.rstrip("/") + path
        if not plivo.signature_ok(
            settings.plivo_auth_token,
            "POST",
            url,
            request.headers.get("X-Plivo-Signature-V3-Nonce"),
            request.headers.get("X-Plivo-Signature-V3"),
            form,
        ):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "bad Plivo signature")
        return form

    @app.post("/plivo/inbound")
    async def inbound(request: Request) -> Response:
        form = await signed_form(request, "/plivo/inbound")
        agent = settings.lines.get(digits(form.get("To", "")))
        if agent is None:
            log.warning("incoming call to a line with no agent: %s", form.get("To"))
            xml = plivo.hangup_xml("rejected")
        elif active_calls() >= settings.max_active_calls:
            # Not answering keeps the caller from paying for a dead line.
            xml = plivo.hangup_xml("busy")
        else:
            rec = CallRecord(
                call_id=uuid.uuid4().hex,
                to=form.get("From", ""),
                agent=agent,
                status="answered",
                direction="inbound",
                plivo_uuid=form.get("CallUUID"),
            )
            remember(rec)
            xml = plivo.answer_xml(plivo.ws_url(settings.public_url, rec.call_id, settings.secret))
        return Response(content=xml, media_type="application/xml")

    @app.post("/plivo/inbound/hangup")
    async def inbound_hangup(request: Request) -> dict:
        form = await signed_form(request, "/plivo/inbound/hangup")
        uuid_ = form.get("CallUUID")
        rec = next((r for r in calls.values() if uuid_ and r.plivo_uuid == uuid_), None)
        if rec is not None:
            finish(rec, form)
        return {"ok": True}

    @app.websocket("/plivo/ws")
    async def media(websocket: WebSocket, call: str, t: str | None = None) -> None:
        if not plivo.token_ok(settings.secret, call, t) or call not in calls:
            await websocket.close(code=1008)
            return
        rec = calls[call]
        await websocket.accept()
        # Imported here so the HTTP routes run without Pipecat installed.
        from pipecat.runner.utils import parse_telephony_websocket

        from call_engine.bot import run_call

        _kind, data = await parse_telephony_websocket(websocket)
        rec.status = "in_progress"
        try:
            await run_call(
                websocket,
                stream_id=data["stream_id"],
                call_uuid=data.get("call_id") or rec.plivo_uuid,
                agent=rec.agent,
                usage=rec.usage,
                sarvam_api_key=settings.sarvam_api_key,
                plivo_auth_id=settings.plivo_auth_id,
                plivo_auth_token=settings.plivo_auth_token,
                transcript=rec.transcript,
            )
        finally:
            rec.status = "completed"

    return app


app = create_app()
