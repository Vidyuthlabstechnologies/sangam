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
    POST /calls/{call_id}/transfer  hand a live call to a person (same header)
    POST /plivo/transfer         Plivo fetches the Dial-a-person XML here on transfer
    POST /plivo/transfer/done    Plivo reports how the Dial to the person ended
    POST /plivo/recording        Plivo reports the finished recording
    ...  /vobiz/*                the same routes for Vobiz (answer, ws, hangup, inbound,
                                 inbound/hangup, transfer, transfer/done, recording)
    WS   /agents/{agent_id}/test the app's voice test (16 kHz PCM16 + JSON transcript)
    POST /sip/inbound            the SIP gateway asks who answers a call on a trunk DID (signed)
    POST /sip/events             the SIP gateway reports ringing / answered / ended (signed)
    WS   /sip/ws                 the SIP gateway streams one call's G.711 here (per-call token)

Three carriers: Plivo, Vobiz (a business that finished its identity check calls
from its own number with its own sub-account keys, which the backend hands over
per call), and our own operator SIP trunk (Jio / Airtel / BSNL /
Tata enterprise SIP) ended on the SIP gateway VM (call_engine/sip/,
deploy/sip-trunk/). `POST /calls` takes `carrier: "plivo" | "vobiz" | "sip"`
(default CALL_ENGINE_CARRIER, or the backend's choice for the agent); the
same TRAI window, Indian-number check, slot cap, AI disclosure, recording
notice and handover apply to both.

Agents live in the main backend (BACKEND_URL): a call started with `agent_id`,
an incoming call to a line the backend knows, and the app's voice test are
registered there (`POST /internal/calls`) and run from the returned runtime;
their turns, transfer, recording and end are posted back as events. An inline
`agent` (POST /calls body, CALL_ENGINE_LINES) still runs without the backend.
Live call state is in memory, so run a single instance.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request, WebSocket, status
from fastapi.responses import Response
from pydantic import BaseModel, Field, model_validator

from call_engine import campaign, plivo, vobiz
from call_engine.agent import INDIAN_E164, AgentConfig
from call_engine.backend_client import BackendClient, BackendError, EventQueue
from call_engine.costs import CallUsage, Rates, phone_billed_seconds, price
from call_engine.runtime import Runtime
from call_engine.sip import signing as sip_signing
from call_engine.sip.message import normalise_indian

log = logging.getLogger("call_engine")

IST = ZoneInfo("Asia/Kolkata")
# TRAI: commercial calls only between 09:00 and 21:00 IST.
CALL_WINDOW = (dtime(9, 0), dtime(21, 0))
INDIAN_MOBILE = re.compile(r"^\+91[6-9]\d{9}$")
MAX_RECORDS = 1000
# A call holds a slot from dialling until it hangs up.
ACTIVE_STATUSES = {"dialling", "answered", "in_progress"}
# A call the agent can hand to a person: answered and not yet handed over.
LIVE_STATUSES = {"answered", "in_progress"}
# Plivo's time_limit covers the whole call, including the part with the person
# after a handover; the agent's own limit still ends the AI part politely.
HANDOVER_CALL_SECONDS = 1800
# The `ended` event waits for both the end of the media stream and Plivo's
# hangup callback (which carries the bill); if one never comes, it goes anyway.
ENDED_WAIT_SECONDS = 20.0
CARRIERS = ("plivo", "vobiz", "sip")
# How long a SIP handover may take: the person's phone rings for 30 s.
SIP_TRANSFER_WAIT_SECONDS = 45.0
# Called-number candidates tried per incoming SIP call (Request-URI, To, ...).
MAX_DID_CANDIDATES = 5


@dataclass
class Settings:
    plivo_auth_id: str = ""
    plivo_auth_token: str = ""
    plivo_from_number: str = ""
    sarvam_api_key: str = ""
    public_url: str = ""
    # Admin secret for POST /calls; also signs per-call callback URLs.
    secret: str = ""
    # The main backend (agents, call records). Without it only inline agents run.
    backend_url: str = ""
    # Calls one instance carries at once. A call used about 0.2 vCPU and
    # 220 MB in the simulation, so 4 leaves headroom on 1 vCPU / 1 GiB.
    max_active_calls: int = 4
    # Agents that answer our Plivo lines, keyed by the line's number in digits
    # (918012345678). A business forwards its existing number to its line.
    lines: dict[str, AgentConfig] = field(default_factory=dict)
    # "plivo" or "sip": which line POST /calls dials on when neither the request
    # nor the backend names one.
    default_carrier: str = "plivo"
    # The SIP gateway VM's control API (POST /dial) and the secret both sides sign with.
    sip_gateway_url: str = ""
    sip_gateway_secret: str = ""
    # The trunk numbers (DIDs, E.164) the operator lets us present as caller ID.
    # Empty: any caller ID the backend names is used (the operator still checks).
    sip_caller_ids: list[str] = field(default_factory=list)
    sip_default_caller_id: str = ""
    # Vobiz main account: signs webhooks, and places calls for a business that
    # has no number of its own (from vobiz_from_number).
    vobiz_auth_id: str = ""
    vobiz_auth_token: str = ""
    vobiz_from_number: str = ""
    vobiz_api_base: str = vobiz.DEFAULT_API_BASE

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            plivo_auth_id=os.getenv("PLIVO_AUTH_ID", ""),
            plivo_auth_token=os.getenv("PLIVO_AUTH_TOKEN", ""),
            plivo_from_number=os.getenv("PLIVO_FROM_NUMBER", ""),
            sarvam_api_key=os.getenv("SARVAM_API_KEY", ""),
            public_url=os.getenv("CALL_ENGINE_PUBLIC_URL", ""),
            secret=os.getenv("CALL_ENGINE_SECRET", ""),
            backend_url=os.getenv("BACKEND_URL", ""),
            max_active_calls=int(os.getenv("CALL_ENGINE_MAX_ACTIVE_CALLS", "4")),
            lines=parse_lines(os.getenv("CALL_ENGINE_LINES", "")),
            default_carrier=(os.getenv("CALL_ENGINE_CARRIER", "plivo") or "plivo").lower(),
            sip_gateway_url=os.getenv("SIP_GATEWAY_URL", "").rstrip("/"),
            sip_gateway_secret=os.getenv("SIP_GATEWAY_SECRET", ""),
            sip_caller_ids=[_e164(x) for x in os.getenv("SIP_CALLER_IDS", "").split(",") if x.strip()],
            sip_default_caller_id=_e164(os.getenv("SIP_DEFAULT_CALLER_ID", "")),
            vobiz_auth_id=os.getenv("VOBIZ_AUTH_ID", ""),
            vobiz_auth_token=os.getenv("VOBIZ_AUTH_TOKEN", ""),
            vobiz_from_number=os.getenv("VOBIZ_FROM_NUMBER", ""),
            vobiz_api_base=os.getenv("VOBIZ_API_BASE", "") or vobiz.DEFAULT_API_BASE,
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

    def missing_for(self, carrier: str) -> list[str]:
        """What a call on this carrier still needs."""
        if carrier == "vobiz":
            names = {
                "VOBIZ_AUTH_ID": self.vobiz_auth_id,
                "VOBIZ_AUTH_TOKEN": self.vobiz_auth_token,
                "SARVAM_API_KEY": self.sarvam_api_key,
                "CALL_ENGINE_PUBLIC_URL": self.public_url,
                "CALL_ENGINE_SECRET": self.secret,
            }
            return [k for k, v in names.items() if not v]
        if carrier != "sip":
            return self.missing()
        names = {
            "SARVAM_API_KEY": self.sarvam_api_key,
            "CALL_ENGINE_PUBLIC_URL": self.public_url,
            "CALL_ENGINE_SECRET": self.secret,
            "SIP_GATEWAY_URL": self.sip_gateway_url,
            "SIP_GATEWAY_SECRET": self.sip_gateway_secret,
        }
        return [k for k, v in names.items() if not v]

    def sip_caller_id(self, wanted: str | None) -> str | None:
        """The caller ID to present on the trunk, or None when `wanted` is not one of ours."""
        if wanted:
            number = _e164(wanted)
            if self.sip_caller_ids and number not in self.sip_caller_ids:
                return None
            return number
        return self.sip_default_caller_id or (self.sip_caller_ids[0] if self.sip_caller_ids else None)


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
    # The inline agent, when the call was not registered with the backend.
    agent: AgentConfig | None = None
    # What the call runs from (the backend's runtime, or the inline agent's).
    runtime: Runtime = None  # type: ignore[assignment]
    status: str = "dialling"
    direction: str = "outbound"
    plivo_uuid: str | None = None
    usage: CallUsage = field(default_factory=CallUsage)
    transcript: list[dict[str, str]] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(IST))
    # Plivo's CallUUID (outbound calls only learn it on answer); transfers need it.
    call_uuid: str | None = None
    # Handover to a person: number, who asked, status, Plivo's DialStatus.
    transfer: dict[str, Any] | None = None
    recording_url: str | None = None
    recording_seconds: float | None = None
    # The live bot's Handover while the media stream runs (not shown).
    handover: Any = None
    # "phone" or "app_test".
    channel: str = "phone"
    # Set when the call is registered with the backend: call_id is then the backend's id.
    registered: bool = False
    # A campaign call on an inline agent: reported to the backend when it ends,
    # with what the model recorded.
    campaign_contact_id: str | None = None
    outcome: dict[str, Any] = field(default_factory=dict)
    events: EventQueue | None = None
    started_at: float = field(default_factory=time.monotonic)
    stream_done: bool = False
    hangup_done: bool = False
    stream_started: bool = False
    hangup_cause: str | None = None
    ended_sent: bool = False
    bill_sent: bool = False
    # "plivo" or "sip". On SIP, call_uuid is the gateway's call id.
    carrier: str = "plivo"
    caller_id: str | None = None
    # Vobiz: the business's sub-account keys for this call (never shown or stored).
    account: vobiz.Account | None = None
    # SIP: the gateway's media websocket while the call runs, and the handover waiting on it.
    media_socket: Any = None
    sip_transfer: asyncio.Future | None = None

    def __post_init__(self) -> None:
        if self.runtime is None:
            if self.agent is None:
                raise ValueError("a call needs an agent or a runtime")
            self.runtime = Runtime.from_agent(self.agent)

    def event(self, type_: str, **fields: Any) -> None:
        """Queue an event for the backend (registered calls only)."""
        if self.events is None:
            return
        at = round(time.monotonic() - self.started_at, 2)
        self.events.add({"type": type_, "at": at, **fields})

    def view(self, rates: Rates) -> dict:
        transfer = dict(self.transfer) if self.transfer else None
        if transfer and transfer.get("number"):
            transfer["number"] = transfer["number"][:-4] + "XXXX"
        return {
            "call_id": self.call_id,
            "to": self.to[:-4] + "XXXX",
            "direction": self.direction,
            "channel": self.channel,
            "carrier": self.carrier,
            "agent_id": self.runtime.agent_id,
            "status": self.status,
            "plivo_uuid": self.plivo_uuid,
            "created_at": self.created_at.isoformat(),
            "usage": self.usage.__dict__,
            "transcript": self.transcript,
            "cost_inr": price(self.usage, rates).as_dict(),
            "transfer": transfer,
            "recording": (
                {"url": self.recording_url, "seconds": self.recording_seconds}
                if self.runtime.record_calls or self.recording_url
                else None
            ),
        }


class TransferRequest(BaseModel):
    # Who takes the call; the agent's handover number when left out.
    number: str | None = Field(default=None, description="Indian number, +91XXXXXXXXXX")
    reason: str = Field(default="", max_length=200)


class StartCall(BaseModel):
    """Either an inline `agent`, or `agent_id` for an agent kept in the backend."""

    to: str = Field(..., description="Indian mobile number, +91XXXXXXXXXX")
    agent: AgentConfig | None = None
    agent_id: str | None = Field(default=None, max_length=64)
    tenant_id: str | None = Field(default=None, max_length=120)
    campaign_contact_id: str | None = Field(default=None, max_length=64)
    attempt_id: uuid.UUID | None = None
    # Which line dials: Plivo, Vobiz, or our own operator SIP trunk. Left out:
    # the business's own Vobiz number if it has one, else the backend's choice
    # for the agent, else CALL_ENGINE_CARRIER.
    carrier: str | None = Field(default=None, description='"plivo", "vobiz" or "sip"')
    # SIP only: which of our trunk numbers to show (must be one the operator allotted).
    from_number: str | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def _one_agent(self) -> StartCall:
        if (self.agent is None) == (not self.agent_id):
            raise ValueError("give either agent or agent_id")
        if self.carrier is not None:
            self.carrier = self.carrier.lower()
            if self.carrier not in CARRIERS:
                raise ValueError('carrier must be "plivo", "vobiz" or "sip"')
        return self


def within_call_window(now: datetime | None = None) -> bool:
    now = (now or datetime.now(IST)).astimezone(IST)
    return CALL_WINDOW[0] <= now.time() < CALL_WINDOW[1]


def create_app(
    settings: Settings | None = None,
    rates: Rates | None = None,
    backend: BackendClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    rates = rates or Rates.from_env()
    backend = backend or BackendClient(settings.backend_url, settings.secret)
    calls: OrderedDict[str, CallRecord] = OrderedDict()
    app = FastAPI(title="Sangam call engine", version="0.2.0")
    app.state.settings = settings
    app.state.calls = calls
    app.state.backend = backend
    # Tests point the gateway calls at an httpx.MockTransport; None is the real network.
    app.state.sip_transport = None
    timers: set[asyncio.Task] = set()

    def remember(rec: CallRecord) -> None:
        calls[rec.call_id] = rec
        while len(calls) > MAX_RECORDS:
            calls.popitem(last=False)

    def adopt(rec: CallRecord, registered: dict[str, Any]) -> None:
        """The backend registered the call: key it by the backend's id, run from its runtime."""
        new_id = str(registered["call_id"])
        rec.runtime = Runtime.model_validate(registered["runtime"])
        rec.registered = True
        rec.events = EventQueue(backend, new_id)
        if new_id != rec.call_id:
            calls.pop(rec.call_id, None)
            rec.call_id = new_id
        remember(rec)

    async def drain_events() -> None:
        """Tests and shutdown: wait for pending timers and event posts."""
        for _ in range(3):
            for t in list(timers):
                if not t.done():
                    await t
            for rec in list(calls.values()):
                if rec.events is not None:
                    await rec.events.drain()

    app.state.drain_events = drain_events

    # ---- the end of a call ---------------------------------------------------

    def report_campaign(rec: CallRecord) -> None:
        rec.ended_sent = True
        if not backend.configured:
            log.warning("campaign call %s not reported: BACKEND_URL is not set", rec.call_id)
            return
        body = campaign.report(
            campaign_contact_id=str(rec.campaign_contact_id),
            status=rec.status,
            hangup_cause=rec.hangup_cause,
            stream_started=rec.stream_started,
            transcript=list(rec.transcript),
            outcome=rec.outcome,
            billed_seconds=rec.usage.billed_phone_seconds,
        )
        body["attempt_id"] = str(uuid.UUID(rec.call_id))
        rec.bill_sent = rec.usage.billed_phone_seconds is not None
        task = asyncio.create_task(backend.report_campaign_call(body))
        timers.add(task)
        task.add_done_callback(timers.discard)

    def send_ended(rec: CallRecord) -> None:
        if rec.ended_sent:
            return
        if not rec.registered:
            if rec.campaign_contact_id:
                report_campaign(rec)
            return
        rec.ended_sent = True
        cost = price(rec.usage, rates)
        u = rec.usage
        billed = u.billed_phone_seconds if u.billed_phone_seconds is not None else 0
        rec.event(
            "ended",
            billed_phone_seconds=billed,
            hangup_cause=rec.hangup_cause,
            usage={
                "stt_seconds": round(u.stt_seconds, 2),
                "tts_chars": u.tts_chars,
                "llm_in": u.llm_prompt_tokens,
                "llm_out": u.llm_completion_tokens,
                "llm_cached": u.llm_cached_tokens,
            },
            cost_inr={
                "phone": cost.phone, "stt": cost.stt, "tts": cost.tts,
                "llm": cost.llm, "total": cost.total,
            },
            carrier=rec.carrier,
        )

    def end_later(rec: CallRecord) -> None:
        async def _wait() -> None:
            await asyncio.sleep(ENDED_WAIT_SECONDS)
            send_ended(rec)

        task = asyncio.create_task(_wait())
        timers.add(task)
        task.add_done_callback(timers.discard)

    def stream_ended(rec: CallRecord) -> None:
        rec.stream_done = True
        if rec.hangup_done or rec.channel == "app_test":
            send_ended(rec)
        else:
            end_later(rec)

    def hung_up(rec: CallRecord) -> None:
        rec.hangup_done = True
        if (rec.ended_sent and rec.campaign_contact_id and not rec.registered
                and not rec.bill_sent and rec.usage.billed_phone_seconds is not None):
            report_campaign(rec)
            return
        if rec.stream_done or not rec.stream_started:
            # No stream (never answered) or it has already closed.
            send_ended(rec)
        else:
            end_later(rec)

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
        missing = settings.missing_for(settings.default_carrier)
        sip_missing = settings.missing_for("sip")
        vobiz_missing = settings.missing_for("vobiz")
        return {
            "ok": True, "ready": not missing, "missing": missing, "backend": backend.configured,
            "sip": {"ready": not sip_missing, "missing": sip_missing},
            "vobiz": {"ready": not vobiz_missing, "missing": vobiz_missing},
            "default_carrier": settings.default_carrier,
        }

    def backend_refused(exc: BackendError) -> HTTPException:
        # The backend's own refusal (unknown agent, not allowed) passes through.
        code = exc.status if 400 <= exc.status < 500 else status.HTTP_502_BAD_GATEWAY
        if exc.status == 503:
            code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HTTPException(code, f"backend: {exc.detail}")

    @app.post("/calls", status_code=status.HTTP_202_ACCEPTED)
    async def start(body: StartCall, x_call_engine_secret: str | None = Header(None)) -> dict:
        require_admin(x_call_engine_secret)
        carrier = body.carrier or settings.default_carrier
        number: dict[str, Any] = {"status": "none"}
        if body.carrier in (None, "vobiz") and body.tenant_id:
            try:
                number = await tenant_number(body.tenant_id)
            except BackendError as exc:
                raise backend_refused(exc) from exc
            if number["status"] == "ready":
                carrier = "vobiz"
        missing = settings.missing_for(carrier)
        if missing:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"not configured: {', '.join(missing)}")
        if not INDIAN_MOBILE.match(body.to):
            raise HTTPException(422, "to must be an Indian mobile, +91XXXXXXXXXX")
        if not within_call_window():
            raise HTTPException(status.HTTP_409_CONFLICT, "calls are allowed only 09:00 to 21:00 IST")
        caller_id: str | None = None
        if carrier == "sip":
            caller_id = settings.sip_caller_id(body.from_number)
            if caller_id is None:
                raise HTTPException(422, "from_number is not one of our trunk numbers (SIP_CALLER_IDS)")
        account: vobiz.Account | None = None
        if carrier == "vobiz":
            if number["status"] == "blocked":
                # No calls for a business before its identity check has passed.
                raise HTTPException(status.HTTP_409_CONFLICT, number["reason"])
            if number["status"] == "ready":
                account, caller_id = number["account"], number["caller_id"]
            elif settings.vobiz_from_number:
                caller_id = _e164(settings.vobiz_from_number)
                account = main_account()
            else:
                raise HTTPException(status.HTTP_409_CONFLICT, "this business has no phone number to call from yet")

        if active_calls() >= settings.max_active_calls:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "all call slots are busy, try again shortly")

        if body.campaign_contact_id and not backend.configured:
            raise HTTPException(503, "Campaign result delivery is not configured")
        if body.agent is not None:
            attempt = body.attempt_id if body.campaign_contact_id else None
            if attempt and attempt.hex in calls:
                raise HTTPException(409, "Campaign attempt already exists")
            rec = CallRecord(
                call_id=(attempt or uuid.uuid4()).hex,
                to=body.to,
                agent=body.agent,
                runtime=campaign.runtime_for_campaign(body.agent) if body.campaign_contact_id else None,
                campaign_contact_id=body.campaign_contact_id,
            )
            remember(rec)
        else:
            # The slot is held while the backend registers the call. The
            # runtime is needed before dialling (time limit, recording), so the
            # engine's own id is the engine_call_id; Plivo's uuid follows in
            # the `answered` event.
            engine_id = uuid.uuid4().hex
            rec = CallRecord(call_id=engine_id, to=body.to, runtime=_placeholder_runtime())
            remember(rec)
            from_number = caller_id if carrier != "plivo" else _e164(settings.plivo_from_number)
            try:
                registered = await backend.register_call(
                    agent_id=str(body.agent_id),
                    tenant_id=body.tenant_id,
                    direction="outbound",
                    from_number=from_number,
                    to_number=body.to,
                    engine_call_id=engine_id,
                    campaign_contact_id=body.campaign_contact_id,
                    channel="phone",
                    extra={"carrier": carrier} if carrier != "plivo" else None,
                )
                adopt(rec, registered)
            except BackendError as exc:
                rec.status = "failed"
                log.warning("backend refused call %s: %s", engine_id, exc)
                raise backend_refused(exc) from exc
            except ValueError as exc:
                rec.status = "failed"
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "backend runtime is not valid") from exc
            # The backend may name the line for this agent: its carrier and,
            # on the trunk, the business's own DID as caller ID.
            backend_carrier = str(registered.get("carrier") or "").lower()
            if (
                body.carrier is None
                and backend_carrier in ("plivo", "sip")
                and backend_carrier != carrier
                and number["status"] != "ready"
            ):
                carrier = backend_carrier
                missing = settings.missing_for(carrier)
                if missing:
                    rec.status, rec.hangup_cause = "failed", "carrier_not_configured"
                    send_ended(rec)
                    raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"not configured: {', '.join(missing)}")
            if carrier == "sip":
                caller_id = settings.sip_caller_id(registered.get("caller_id") or body.from_number)
                if caller_id is None:
                    rec.status, rec.hangup_cause = "failed", "caller_id_not_allowed"
                    send_ended(rec)
                    raise HTTPException(422, "the line's caller ID is not one of our trunk numbers")
        rec.carrier = carrier
        rec.usage.carrier = carrier
        rec.caller_id = caller_id
        rec.account = account if carrier == "vobiz" else None
        if carrier == "vobiz":
            assert rec.account is not None and caller_id is not None
            try:
                rec.plivo_uuid = await vobiz.start_call(
                    account=rec.account,
                    from_number=caller_id,
                    to_number=body.to,
                    answer_url=call_url(rec, "/answer"),
                    hangup_url=call_url(rec, "/hangup"),
                    time_limit=call_time_limit(rec.runtime),
                    api_base=settings.vobiz_api_base,
                )
            except Exception as exc:
                rec.status = "failed"
                log.warning("vobiz call failed for %s: %s", rec.call_id, exc.__class__.__name__)
                rec.hangup_cause = "dial_failed"
                rec.campaign_contact_id = None
                send_ended(rec)
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the phone line refused the call") from exc
            return {"call_id": rec.call_id, "status": rec.status, "carrier": carrier}
        if carrier == "sip":
            assert caller_id is not None
            try:
                rec.call_uuid = await sip_dial(rec, body.to, caller_id)
            except Exception as exc:
                rec.status = "failed"
                log.warning("SIP gateway refused call %s: %s", rec.call_id, exc)
                rec.hangup_cause = "dial_failed"
                rec.campaign_contact_id = None
                send_ended(rec)
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the SIP trunk refused the call") from exc
            return {"call_id": rec.call_id, "status": rec.status, "carrier": carrier}
        try:
            rec.plivo_uuid = await plivo.start_call(
                auth_id=settings.plivo_auth_id,
                auth_token=settings.plivo_auth_token,
                from_number=settings.plivo_from_number,
                to_number=body.to,
                answer_url=plivo.callback_url(settings.public_url, "/plivo/answer", rec.call_id, settings.secret),
                hangup_url=plivo.callback_url(settings.public_url, "/plivo/hangup", rec.call_id, settings.secret),
                time_limit=call_time_limit(rec.runtime),
            )
        except Exception as exc:
            rec.status = "failed"
            log.warning("plivo call failed for %s: %s", rec.call_id, exc)
            rec.hangup_cause = "dial_failed"
            rec.campaign_contact_id = None
            send_ended(rec)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the phone line refused the call") from exc
        return {"call_id": rec.call_id, "status": rec.status, "carrier": carrier}

    @app.get("/calls/{call_id}")
    async def get_call(call_id: str, x_call_engine_secret: str | None = Header(None)) -> dict:
        require_admin(x_call_engine_secret)
        rec = calls.get(call_id)
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown call")
        return rec.view(rates)

    def main_account() -> vobiz.Account:
        return vobiz.Account(settings.vobiz_auth_id, settings.vobiz_auth_token)

    def call_url(rec: CallRecord, path: str) -> str:
        """A per-call callback URL on this call's carrier routes."""
        prefix = "/vobiz" if rec.carrier == "vobiz" else "/plivo"
        return plivo.callback_url(settings.public_url, prefix + path, rec.call_id, settings.secret)

    async def tenant_number(tenant_id: str) -> dict[str, Any]:
        """The business's own Vobiz number: {"status": "ready" | "blocked" | "none", ...}.

        Raises BackendError when it cannot be told, so a call is never placed
        from the wrong number.
        """
        if settings.missing_for("vobiz") or not backend.configured:
            return {"status": "none"}
        return await backend.phone_number(tenant_id)

    def stream_xml(rec: CallRecord) -> str:
        """Answer XML for a call: the media stream, and the recording if the agent records."""
        recording = None
        if rec.runtime.record_calls:
            recording = call_url(rec, "/recording")
        path = "/vobiz/ws" if rec.carrier == "vobiz" else "/plivo/ws"
        return plivo.answer_xml(
            plivo.ws_url(settings.public_url, rec.call_id, settings.secret, path=path),
            recording_callback=recording,
            max_record_seconds=call_time_limit(rec.runtime),
        )

    @app.api_route("/vobiz/answer", methods=["GET", "POST"])
    @app.api_route("/plivo/answer", methods=["GET", "POST"])
    async def answer(request: Request, call: str, t: str | None = None) -> Response:
        rec = record_for(call, t)
        rec.status = "answered"
        if request.method == "POST":
            form = await request.form()
            rec.call_uuid = str(form.get("CallUUID") or "") or rec.call_uuid
        rec.event("answered", plivo_call_uuid=rec.call_uuid, plivo_request_uuid=rec.plivo_uuid)
        return Response(content=stream_xml(rec), media_type="application/xml")

    def active_calls() -> int:
        return sum(1 for r in calls.values() if r.status in ACTIVE_STATUSES)

    def finish(rec: CallRecord, form: dict[str, str]) -> None:
        billed = plivo.billed_seconds(form)
        if billed is not None:
            rec.usage.billed_phone_seconds = billed
        rec.hangup_cause = form.get("HangupCauseName") or form.get("HangupCause") or rec.hangup_cause
        if rec.status not in ("transferred",):
            rec.status = "completed" if billed else "not_answered"
        cost = price(rec.usage, rates)
        log.info(
            "call_cost call_id=%s seconds=%.0f total_inr=%.2f per_min=%s",
            rec.call_id, rec.usage.call_seconds, cost.total, cost.per_minute,
        )
        hung_up(rec)

    @app.post("/vobiz/hangup")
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

    async def vobiz_form(request: Request, path: str) -> dict[str, str]:
        """The webhook's form fields, or 403 unless Vobiz signed it."""
        url = settings.public_url.rstrip("/") + path
        if not vobiz.signature_ok(settings.vobiz_auth_token, url, request.headers):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "bad Vobiz signature")
        return {k: str(v) for k, v in (await request.form()).items()}

    @app.post("/vobiz/inbound")
    async def vobiz_inbound(request: Request) -> Response:
        return await incoming(await vobiz_form(request, "/vobiz/inbound"), "vobiz")

    @app.post("/plivo/inbound")
    async def inbound(request: Request) -> Response:
        return await incoming(await signed_form(request, "/plivo/inbound"), "plivo")

    async def incoming(form: dict[str, str], carrier: str) -> Response:
        """A call to one of our lines: answer with its agent, or refuse it unanswered."""
        line_digits = digits(form.get("To", ""))
        # CALL_ENGINE_LINES first (inline agents, no backend needed), then the backend's lines.
        agent = settings.lines.get(line_digits)
        line: dict[str, Any] | None = None
        if agent is None and backend.configured:
            line = await backend.lookup_line(line_digits)
            if line is not None and not line.get("enabled", True):
                line = None
        if agent is None and line is None:
            log.warning("incoming call to a line with no agent: %s", form.get("To"))
            return Response(content=plivo.hangup_xml("rejected"), media_type="application/xml")
        if active_calls() >= settings.max_active_calls:
            # Not answering keeps the caller from paying for a dead line.
            return Response(content=plivo.hangup_xml("busy"), media_type="application/xml")
        call_uuid = form.get("CallUUID")
        if agent is not None:
            rec = CallRecord(
                call_id=uuid.uuid4().hex,
                to=form.get("From", ""),
                agent=agent,
                status="answered",
                direction="inbound",
                plivo_uuid=call_uuid,
                call_uuid=call_uuid,
            )
            on_carrier(rec, carrier, form)
            remember(rec)
            return Response(content=stream_xml(rec), media_type="application/xml")
        assert line is not None
        # Hold the slot while the backend registers the call.
        rec = CallRecord(
            call_id=uuid.uuid4().hex,
            to=form.get("From", ""),
            runtime=_placeholder_runtime("inbound"),
            status="answered",
            direction="inbound",
            plivo_uuid=call_uuid,
            call_uuid=call_uuid,
        )
        on_carrier(rec, carrier, form)
        remember(rec)
        if carrier == "vobiz" and line.get("tenant_id"):
            # The call is on the business's sub-account, so its keys end or
            # transfer it. Without them the call still goes ahead.
            try:
                number = await tenant_number(str(line["tenant_id"]))
            except BackendError as exc:
                log.warning("no keys for incoming call %s: %s", rec.call_id, exc)
                number = {"status": "none"}
            if number["status"] == "ready" and digits(number["caller_id"]) == line_digits:
                rec.account = number["account"]
        try:
            registered = await backend.register_call(
                agent_id=str(line["agent_id"]),
                tenant_id=line.get("tenant_id"),
                direction="inbound",
                from_number=_e164(form.get("From", "")),
                to_number=_e164(form.get("To", "")),
                engine_call_id=call_uuid or rec.call_id,
                channel="phone",
                extra={"line_id": line.get("line_id")},
            )
            adopt(rec, registered)
        except (BackendError, ValueError) as exc:
            log.warning("backend refused incoming call on %s: %s", form.get("To"), exc)
            rec.status = "failed"
            return Response(content=plivo.hangup_xml("rejected"), media_type="application/xml")
        rec.event("answered", plivo_call_uuid=call_uuid)
        return Response(content=stream_xml(rec), media_type="application/xml")

    def on_carrier(rec: CallRecord, carrier: str, form: dict[str, str]) -> None:
        rec.carrier = carrier
        rec.usage.carrier = carrier
        if carrier == "vobiz":
            rec.caller_id = _e164(form.get("To", ""))

    @app.post("/vobiz/inbound/hangup")
    async def vobiz_inbound_hangup(request: Request) -> dict:
        return inbound_ended(await vobiz_form(request, "/vobiz/inbound/hangup"))

    @app.post("/plivo/inbound/hangup")
    async def inbound_hangup(request: Request) -> dict:
        return inbound_ended(await signed_form(request, "/plivo/inbound/hangup"))

    def inbound_ended(form: dict[str, str]) -> dict:
        uuid_ = form.get("CallUUID")
        rec = next((r for r in calls.values() if uuid_ and r.plivo_uuid == uuid_), None)
        if rec is not None:
            finish(rec, form)
        return {"ok": True}

    @app.websocket("/vobiz/ws")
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
        rec.stream_started = True
        rec.call_uuid = data.get("call_id") or rec.call_uuid or rec.plivo_uuid

        async def transfer(by: str, reason: str, number: str | None = None) -> bool:
            # The admin route names its number on the record; a backend tool
            # names one in its result; otherwise the agent's own.
            if by == "admin":
                number = (rec.transfer or {}).get("number") or number
            return await move_to_person(rec, number or rec.runtime.handover_number, by, reason)

        def ready(handover: Any) -> None:
            rec.handover = handover

        try:
            await run_call(
                websocket,
                stream_id=data["stream_id"],
                call_uuid=rec.call_uuid,
                agent=rec.runtime,
                usage=rec.usage,
                sarvam_api_key=settings.sarvam_api_key,
                plivo_auth_id=settings.plivo_auth_id,
                plivo_auth_token=settings.plivo_auth_token,
                transcript=rec.transcript,
                transfer=transfer,
                on_handover_ready=ready,
                run_tool=tool_runner(rec),
                on_turn=turn_reporter(rec),
                **({"vobiz_account": rec.account or main_account(), "vobiz_api_base": settings.vobiz_api_base}
                   if rec.carrier == "vobiz" else {}),
            )
        finally:
            rec.handover = None
            if rec.status == "in_progress":
                moved = rec.transfer and rec.transfer.get("status") in TRANSFER_UNDER_WAY
                rec.status = "transferred" if moved else "completed"
            stream_ended(rec)

    def tool_runner(rec: CallRecord) -> Any:
        """Backend tools for a registered call, local ones for a campaign call, else None."""
        if rec.campaign_contact_id and not rec.registered:

            async def local(name: str, arguments: dict, tool_call_id: str, timeout_s: float) -> dict:
                return campaign.run_tool(rec.outcome, name, arguments)

            return local
        if not rec.registered:
            return None

        async def run(name: str, arguments: dict, tool_call_id: str, timeout_s: float) -> dict:
            return await backend.run_tool(
                rec.call_id, name, arguments, tool_call_id, timeout_s, language=rec.runtime.language
            )

        return run

    def turn_reporter(rec: CallRecord, also: Any = None) -> Any:
        async def report(role: str, text: str) -> None:
            rec.event("turn", role=role, text=text)
            if also is not None:
                await also(role, text)

        # Other events of the conversation (a dialect switch) go the same way.
        report.event = rec.event  # type: ignore[attr-defined]
        return report

    # ---- the app's voice test ------------------------------------------------

    @app.websocket("/agents/{agent_id}/test")
    async def app_test(
        websocket: WebSocket,
        agent_id: str,
        token: str | None = Query(None),
        direction: str | None = Query(None),
        pincode: str | None = Query(None, max_length=12),
        dialect: str | None = Query(None, max_length=40),
    ) -> None:
        """In-app voice test: the real pipeline over 16 kHz PCM16, no phone line.

        `pincode` or `dialect` play the call as if the caller were there, so the
        owner hears the local dialect their agent would speak.

        The token is the app user's Firebase ID token. The engine does not
        check it: it registers the test with the backend (channel app_test)
        and passes the token as `Authorization: Bearer`, and the backend
        decides whether this user may use this agent.
        """
        if not token or len(agent_id) > 64:
            await websocket.close(code=1008)
            return
        if not settings.sarvam_api_key or not backend.configured:
            await websocket.close(code=1011)
            return
        if active_calls() >= settings.max_active_calls:
            await websocket.close(code=1013)  # try again later
            return
        if direction not in (None, "inbound", "outbound"):
            direction = None
        rec = CallRecord(
            call_id=uuid.uuid4().hex, to="app-test", runtime=_placeholder_runtime(direction or "inbound"),
            status="in_progress", direction=direction or "inbound", channel="app_test",
        )
        rec.usage.billed_phone_seconds = 0
        remember(rec)
        try:
            registered = await backend.register_call(
                agent_id=agent_id,
                direction=direction,
                engine_call_id=rec.call_id,
                channel="app_test",
                auth_token=token,
                extra=_test_location(pincode, dialect),
            )
            adopt(rec, registered)
        except (BackendError, ValueError) as exc:
            rec.status = "failed"
            log.info("app test for agent %s refused: %s", agent_id, exc)
            refused = isinstance(exc, BackendError) and exc.status in (401, 403, 404)
            await websocket.close(code=1008 if refused else 1011)
            return
        rec.direction = rec.runtime.direction
        await websocket.accept()
        rec.stream_started = True
        rec.event("answered")

        async def to_app(role: str, text: str) -> None:
            msg = {"type": "transcript", "role": "user" if role == "caller" else "agent", "text": text}
            await websocket.send_text(json.dumps(msg, ensure_ascii=False))

        from call_engine.bot import run_app_test

        try:
            await run_app_test(
                websocket,
                runtime=rec.runtime,
                usage=rec.usage,
                sarvam_api_key=settings.sarvam_api_key,
                transcript=rec.transcript,
                run_tool=tool_runner(rec),
                on_turn=turn_reporter(rec, also=to_app),
            )
        finally:
            rec.status = "completed"
            rec.hangup_cause = rec.hangup_cause or "app_test_ended"
            rec.usage.billed_phone_seconds = 0
            try:
                await websocket.send_text(json.dumps({"type": "end"}))
                await websocket.close()
            except Exception as exc:  # noqa: BLE001 - the app may already be gone
                log.debug("app test socket already closed: %s", exc.__class__.__name__)
            stream_ended(rec)

    # ---- handover to a person ----------------------------------------------

    async def move_to_person(rec: CallRecord, number: str | None, by: str, reason: str) -> bool:
        """Ask the carrier to move the call to our Dial XML. Records the outcome on the call."""
        if not number or not rec.call_uuid:
            rec.transfer = {**(rec.transfer or {}), "status": "failed", "error": "no number or call id"}
            rec.event("transfer", to=number, result="failed")
            return False
        rec.transfer = {
            "number": number,
            "requested_by": by,
            "reason": reason,
            "status": "requested",
            "requested_at": datetime.now(IST).isoformat(),
        }
        try:
            if rec.carrier == "vobiz":
                await vobiz.transfer_call(
                    account=rec.account or main_account(),
                    call_uuid=rec.call_uuid,
                    aleg_url=call_url(rec, "/transfer"),
                    api_base=settings.vobiz_api_base,
                )
            else:
                await plivo.transfer_call(
                    auth_id=settings.plivo_auth_id,
                    auth_token=settings.plivo_auth_token,
                    call_uuid=rec.call_uuid,
                    aleg_url=call_url(rec, "/transfer"),
                )
        except httpx.HTTPError as exc:
            log.warning("%s transfer failed for %s: %s", rec.carrier, rec.call_id, exc.__class__.__name__)
            rec.transfer["status"] = "failed"
            rec.transfer["error"] = "the phone line refused the transfer"
            rec.event("transfer", to=number, result="failed")
            return False
        rec.transfer["status"] = "transferring"
        return True

    @app.post("/calls/{call_id}/transfer", status_code=status.HTTP_202_ACCEPTED)
    async def transfer_call(
        call_id: str, body: TransferRequest | None = None, x_call_engine_secret: str | None = Header(None)
    ) -> dict:
        """Hand a live call to a person. The agent says it is connecting them first."""
        require_admin(x_call_engine_secret)
        rec = calls.get(call_id)
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown call")
        body = body or TransferRequest()
        number = body.number.replace(" ", "") if body.number else rec.runtime.handover_number
        if not number:
            raise HTTPException(status.HTTP_409_CONFLICT, "this agent has no handover number; give one")
        if not INDIAN_E164.match(number):
            raise HTTPException(422, "number must be an Indian number, +91XXXXXXXXXX")
        if rec.status not in LIVE_STATUSES or not rec.call_uuid:
            raise HTTPException(status.HTTP_409_CONFLICT, "the call is not live")
        if rec.transfer and rec.transfer.get("status") in TRANSFER_UNDER_WAY | {"requested"}:
            raise HTTPException(status.HTTP_409_CONFLICT, "the call is already being handed over")
        if rec.carrier == "sip" and rec.handover is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "the agent is not on the line yet")
        if rec.handover is not None:
            # The bot says its line, then moves the call (see bot.Handover).
            rec.transfer = {"number": number, "requested_by": "admin", "reason": body.reason, "status": "requested"}
            rec.handover.start("admin", body.reason)
            return {"call_id": call_id, "transfer": "requested"}
        # No bot on the line (stream not started yet): move the call straight away.
        if not await move_to_person(rec, number, "admin", body.reason):
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the phone line refused the transfer")
        return {"call_id": call_id, "transfer": rec.transfer["status"] if rec.transfer else None}

    @app.post("/vobiz/transfer")
    @app.post("/plivo/transfer")
    async def transfer_xml(call: str, t: str | None = None) -> Response:
        rec = record_for(call, t)
        number = (rec.transfer or {}).get("number") or rec.runtime.handover_number
        if not number:
            return Response(content=plivo.hangup_xml("rejected"), media_type="application/xml")
        rec.transfer = {**(rec.transfer or {}), "number": number, "status": "dialling"}
        dial_xml, caller_id = plivo.dial_xml, settings.plivo_from_number
        if rec.carrier == "vobiz":
            dial_xml, caller_id = vobiz.dial_xml, rec.caller_id or settings.vobiz_from_number
        xml = dial_xml(number, caller_id=caller_id, action_url=call_url(rec, "/transfer/done"))
        return Response(content=xml, media_type="application/xml")

    @app.post("/vobiz/transfer/done")
    @app.post("/plivo/transfer/done")
    async def transfer_done(request: Request, call: str, t: str | None = None) -> Response:
        rec = record_for(call, t)
        form = {k: str(v) for k, v in (await request.form()).items()}
        dial_status = form.get("DialStatus", "")
        rec.transfer = {
            **(rec.transfer or {}),
            "dial_status": dial_status,
            "status": "connected" if dial_status == "completed" else "not_connected",
        }
        result = {"completed": "connected", "failed": "failed"}.get(dial_status, "no_answer")
        rec.event("transfer", to=rec.transfer.get("number"), result=result, dial_status=dial_status)
        if dial_status == "completed":
            xml = plivo.hangup_xml("completed")
        else:
            # Nobody picked up: tell the caller before the line closes.
            xml = plivo.apology_xml(rec.runtime.handover_failed_line(), speak_locale(rec.runtime))
        return Response(content=xml, media_type="application/xml")

    @app.post("/vobiz/recording")
    @app.post("/plivo/recording")
    async def recording(request: Request, call: str, t: str | None = None) -> dict:
        rec = record_for(call, t)
        url, seconds = plivo.recording_result({k: str(v) for k, v in (await request.form()).items()})
        if url:
            rec.recording_url = url
        if seconds is not None:
            rec.recording_seconds = seconds
        if url:
            rec.event("recording", url=url, seconds=seconds)
        return {"ok": True}

    # ---- our own operator SIP trunk (the SIP gateway VM) --------------------------------

    async def gateway_body(request: Request) -> dict[str, Any]:
        """The gateway's JSON, or 401 unless it carries our HMAC."""
        raw = await request.body()
        if not sip_signing.verify(settings.sip_gateway_secret, request.headers.get(sip_signing.HEADER), raw):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad gateway signature")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise HTTPException(400, "not JSON") from exc
        if not isinstance(data, dict):
            raise HTTPException(400, "not an object")
        return data

    async def sip_dial(rec: CallRecord, to: str, caller_id: str) -> str:
        """Ask the gateway to INVITE the trunk. Returns the gateway's call id."""
        payload = {
            "call_id": rec.call_id,
            "to": to,
            "caller_id": caller_id,
            "ws_url": plivo.ws_url(settings.public_url, rec.call_id, settings.secret, path="/sip/ws"),
            "ring_timeout": 30,
            "max_seconds": call_time_limit(rec.runtime),
        }
        raw = json.dumps(payload).encode()
        async with httpx.AsyncClient(timeout=10, transport=app.state.sip_transport) as client:
            resp = await client.post(
                settings.sip_gateway_url + "/dial", content=raw,
                headers={"Content-Type": "application/json",
                         sip_signing.HEADER: sip_signing.sign(settings.sip_gateway_secret, raw)},
            )
        resp.raise_for_status()
        return str(resp.json().get("gateway_call_id") or "")

    async def resolve_trunk_line(numbers: list[str]) -> tuple[str, AgentConfig | None, dict[str, Any] | None]:
        """The first called number that is one of our lines: (number, inline agent, backend line)."""
        for number in numbers:
            agent = settings.lines.get(number)
            if agent is not None:
                return number, agent, None
        if backend.configured:
            for number in numbers:
                line = await backend.lookup_line(number)
                if line is not None:
                    return number, None, line
        return "", None, None

    @app.post("/sip/inbound")
    async def sip_inbound(request: Request) -> dict:
        """A call arrived on the trunk: which line and agent answer it, if any.

        The gateway sends every number the call may have been dialled to,
        most specific first (Request-URI, To, P-Called-Party-ID), then the
        business's own number from Diversion / History-Info. The first one
        that is a line wins. A refusal leaves the call unanswered (no charge).
        """
        data = await gateway_body(request)
        called = [str(c.get("number") or "") for c in data.get("called") or [] if isinstance(c, dict)]
        forwarded = [str(c.get("number") or "") for c in data.get("forwarded_from") or [] if isinstance(c, dict)]
        numbers = [n for n in dict.fromkeys(normalise_indian(x) for x in called + forwarded) if n][:MAX_DID_CANDIDATES]
        did, agent, line = await resolve_trunk_line(numbers)
        caller = _e164(str(data.get("from") or ""))
        if line is not None and not line.get("enabled", True):
            line = None
        if agent is None and line is None:
            log.warning("SIP call to %s: no line answers it", numbers)
            return {"accept": False, "reason": "unknown_number", "sip_status": 404}
        if active_calls() >= settings.max_active_calls:
            return {"accept": False, "reason": "busy", "sip_status": 486}
        gw_id = str(data.get("gateway_call_id") or "")
        common: dict[str, Any] = {
            "to": caller, "status": "answered", "direction": "inbound",
            "call_uuid": gw_id or None, "carrier": "sip", "caller_id": _e164(did),
        }
        if agent is not None:
            rec = CallRecord(call_id=uuid.uuid4().hex, agent=agent, **common)
            rec.usage.carrier = "sip"
            remember(rec)
        else:
            assert line is not None
            rec = CallRecord(call_id=uuid.uuid4().hex, runtime=_placeholder_runtime("inbound"), **common)
            rec.usage.carrier = "sip"
            remember(rec)
            try:
                registered = await backend.register_call(
                    agent_id=str(line["agent_id"]),
                    tenant_id=line.get("tenant_id"),
                    direction="inbound",
                    from_number=caller,
                    to_number=_e164(did),
                    engine_call_id=gw_id or rec.call_id,
                    channel="phone",
                    extra={
                        "line_id": line.get("line_id"), "carrier": "sip",
                        "forwarded_from": _e164(forwarded[0]) if forwarded else None,
                    },
                )
                adopt(rec, registered)
            except (BackendError, ValueError) as exc:
                log.warning("backend refused SIP call on %s: %s", did, exc)
                rec.status = "failed"
                return {"accept": False, "reason": "backend_refused", "sip_status": 480}
        log.info("SIP call %s on %s -> agent %s (call %s)", gw_id, did, rec.runtime.agent_id, rec.call_id)
        return {
            "accept": True,
            "call_id": rec.call_id,
            "ws_url": plivo.ws_url(settings.public_url, rec.call_id, settings.secret, path="/sip/ws"),
            "agent_id": rec.runtime.agent_id,
            "line": did,
        }

    @app.post("/sip/events")
    async def sip_events(request: Request) -> dict:
        """The gateway's word on a call: ringing, answered, ended (with the answered seconds)."""
        data = await gateway_body(request)
        rec = calls.get(str(data.get("call_id") or ""))
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown call")
        kind = data.get("type")
        if kind == "ringing":
            log.info("SIP call %s ringing", rec.call_id)
        elif kind == "answered":
            rec.call_uuid = str(data.get("gateway_call_id") or "") or rec.call_uuid
            if rec.status == "dialling":
                rec.status = "answered"
            if rec.direction == "outbound":
                rec.event("answered", gateway_call_id=rec.call_uuid, carrier="sip", codec=data.get("codec"))
            else:
                rec.event("answered", gateway_call_id=rec.call_uuid, carrier="sip", codec=data.get("codec"))
        elif kind == "ended":
            seconds = float(data.get("duration_seconds") or 0)
            transfer_seconds = float(data.get("transfer_seconds") or 0)
            pulse = rates.sip_pulse_seconds
            # Operators bill whole pulses on each leg; the person leg of a handover is its own call.
            billed = phone_billed_seconds(seconds, pulse) + phone_billed_seconds(transfer_seconds, pulse)
            rec.usage.billed_phone_seconds = billed if data.get("answered") else 0
            rec.hangup_cause = str(data.get("cause") or "") or rec.hangup_cause
            if rec.status not in ("transferred",):
                rec.status = "completed" if data.get("answered") else "not_answered"
            if not rec.stream_started and data.get("answered"):
                # Answered but the media socket never opened: nothing else will end it.
                rec.stream_done = True
            log.info(
                "SIP call %s ended: %s, answered %.1fs, billed %ss",
                rec.call_id, rec.hangup_cause, seconds, rec.usage.billed_phone_seconds,
            )
            hung_up(rec)
        return {"ok": True}

    @app.websocket("/sip/ws")
    async def sip_media(websocket: WebSocket, call: str, t: str | None = None) -> None:
        """One call's media from the SIP gateway (or an Asterisk chan_websocket)."""
        if not plivo.token_ok(settings.secret, call, t) or call not in calls:
            await websocket.close(code=1008)
            return
        rec = calls[call]
        await websocket.accept(subprotocol="media" if "media" in websocket.scope.get("subprotocols", []) else None)
        try:
            first = json.loads(await asyncio.wait_for(websocket.receive_text(), 10))
        except Exception:  # noqa: BLE001 - no MEDIA_START, no call
            await websocket.close(code=1002)
            return
        fmt = str(first.get("format") or "") if isinstance(first, dict) else ""
        from call_engine.media_ws import FORMATS

        if first.get("event") != "MEDIA_START" or fmt not in FORMATS:
            await websocket.close(code=1003)
            return
        rec.status = "in_progress"
        rec.stream_started = True
        rec.media_socket = websocket
        rec.call_uuid = str(first.get("channel_id") or "") or rec.call_uuid

        from call_engine.bot import run_media_call

        def control(msg: dict[str, Any]) -> None:
            if msg.get("event") == "TRANSFER_RESULT" and rec.sip_transfer is not None and not rec.sip_transfer.done():
                rec.sip_transfer.set_result(msg)

        async def transfer(by: str, reason: str, number: str | None = None) -> bool:
            if by == "admin":
                number = (rec.transfer or {}).get("number") or number
            return await sip_transfer(rec, number or rec.runtime.handover_number, by, reason)

        def ready(handover: Any) -> None:
            rec.handover = handover

        try:
            await run_media_call(
                websocket,
                media_format=fmt,
                call_id=rec.call_id,
                agent=rec.runtime,
                usage=rec.usage,
                sarvam_api_key=settings.sarvam_api_key,
                transcript=rec.transcript,
                transfer=transfer,
                on_handover_ready=ready,
                on_control=control,
                run_tool=tool_runner(rec),
                on_turn=turn_reporter(rec),
            )
        finally:
            rec.handover = None
            rec.media_socket = None
            if rec.status == "in_progress":
                moved = rec.transfer and rec.transfer.get("status") in TRANSFER_UNDER_WAY
                rec.status = "transferred" if moved else "completed"
            stream_ended(rec)

    async def sip_transfer(rec: CallRecord, number: str | None, by: str, reason: str) -> bool:
        """Ask the gateway to ring the person and bridge them in; wait for how it went.

        True once the person answered (the gateway then closes our socket);
        False otherwise, and the agent stays on the line and says so.
        """
        if not number or rec.media_socket is None:
            rec.transfer = {**(rec.transfer or {}), "status": "failed", "error": "no number or no live call"}
            rec.event("transfer", to=number, result="failed")
            return False
        rec.transfer = {
            "number": number, "requested_by": by, "reason": reason,
            "status": "dialling", "requested_at": datetime.now(IST).isoformat(),
        }
        rec.sip_transfer = asyncio.get_running_loop().create_future()
        try:
            await rec.media_socket.send_text(json.dumps({
                "command": "TRANSFER", "number": number, "caller_id": rec.caller_id or "",
            }))
            result = await asyncio.wait_for(rec.sip_transfer, SIP_TRANSFER_WAIT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - socket gone or no answer in time
            log.warning("SIP transfer for %s failed: %s", rec.call_id, exc.__class__.__name__)
            result = {"status": "failed"}
        finally:
            rec.sip_transfer = None
        outcome = str(result.get("status") or "failed")
        rec.transfer = {
            **rec.transfer, "status": "connected" if outcome == "connected" else "not_connected",
            "dial_status": outcome, "sip_status": result.get("sip_status"),
        }
        rec.event("transfer", to=number, result=outcome, dial_status=outcome)
        return outcome == "connected"

    return app


# Handover states in which the call has left (or is leaving) the bot.
TRANSFER_UNDER_WAY = {"transferring", "dialling", "connected"}


def call_time_limit(agent: AgentConfig | Runtime) -> int:
    """Plivo's limit on the whole call: the agent's own plus headroom (and the person's time)."""
    extra = HANDOVER_CALL_SECONDS if agent.handover_number else 0
    return agent.max_call_seconds + 30 + extra


def speak_locale(agent: AgentConfig | Runtime) -> str:
    """Plivo's own <Speak> voice for the apology: Hindi or Indian English."""
    return "hi-IN" if agent.language == "hi" else "en-IN"


def _test_location(pincode: str | None, dialect: str | None) -> dict[str, Any] | None:
    """The app test's chosen place, for the backend's dialect plan."""
    where: dict[str, str] = {}
    if pincode and pincode.strip().isdigit() and len(pincode.strip()) == 6:
        where["pincode"] = pincode.strip()
    if dialect and all(c.isalnum() or c in "_-" for c in dialect.strip()):
        where["dialect"] = dialect.strip().lower()
    return {"location": where} if where else None


def _placeholder_runtime(direction: str = "outbound") -> Runtime:
    """Holds a call slot while the backend registers the call; replaced by its runtime."""
    return Runtime(system_prompt="", opening_line="", direction=direction)


def _e164(number: str) -> str:
    """+ and digits: Plivo sends numbers as digits with the country code."""
    d = digits(number)
    return f"+{d}" if d else ""


app = create_app()
