"""Bulk calling campaigns: who to dial next, how many at once, and when to stop.

There is no in-process worker (Cloud Run may freeze an idle instance), so the
campaign moves forward whenever something touches it:

  * starting or resuming it,
  * a call outcome arriving on the Samvaad webhook (a line just came free),
  * anyone viewing its progress (the app polls the live view every few seconds),
  * Cloud Scheduler calling POST /campaigns/tick once a minute, so a campaign
    keeps going with the app closed and resumes when calling hours open.

Each of those runs ``advance()``, which settles finished calls, then tops the
campaign back up to ``concurrency`` live calls until the goal is met or the
list runs out. ``advance()`` locks the campaign row, so two of them never dial
the same contact.

Indian calling rules this enforces (TRAI TCCCPR 2018):
  * Calls go out only inside the campaign's window, which must sit within
    09:00-21:00 IST.
  * A live campaign starts only after the owner confirms the list is scrubbed
    against the NCPR (DND) registry or has opted in.
  * Anyone who asks not to be called again goes on the business's do-not-call
    list, which every later upload and dial checks.

Simulation mode never dials: each call plays out on the server clock with a
scripted conversation in the contact's language.

Live calls go out through the business's ``call_provider`` (set by an admin on
its tenant row): "samvaad" (Sarvam Voice Agents, the default) or "own" (our
call engine, ``app/core/call_engine_client.py``). "own" falls back to Samvaad
when the engine is not configured. Samvaad outcomes arrive on its webhook
(``on_call_finished``); engine outcomes arrive through ``on_engine_call_ended``.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import bisect
import csv
import hashlib
import io
import logging
import math
import random
import re
import secrets
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.call_engine_client import CallEngineClient, CallEngineError, engine_configured
from app.core.samvaad import SamvaadClient
from app.core.tenants import TenantService
from app.models.campaign import (
    CallCampaign,
    CampaignContact,
    CampaignStatus,
    ContactStatus,
    DoNotCallEntry,
)
from app.models.samvaad import (
    SamvaadAgentBinding,
    SamvaadCallAttempt,
    SamvaadCallStatus,
)
from app.core import dialects
from app.core.compliance import ai_identity_variables, disclosed_opener
from app.core.dialects import tracking as dialect_tracking
from app.core.plan_access import tenant_has_plan
from app.models.voice_callback import VoiceCallback
from app.models.sangamitra_release import TenantWalletModel, utcnow_naive

logger = logging.getLogger("sangam.campaigns")

IST = timedelta(hours=5, minutes=30)
# TRAI: commercial calls only between 09:00 and 21:00.
LEGAL_START_HOUR = 9
LEGAL_END_HOUR = 21
MAX_CONTACTS = 5000
# New calls placed per advance(); keeps one request short. The next tick places more.
LIVE_DIALS_PER_TICK = 25
SIM_DIALS_PER_TICK = 500
# A live call with no outcome after this long is written off.
LIVE_CALL_TIMEOUT = timedelta(minutes=20)
# For the "versus a telecaller" comparison: what a person spends per dial
# beyond talk time (dialling, ringing out, writing notes).
HUMAN_OVERHEAD_SECONDS = 60
HUMAN_RING_SECONDS = 30

WebhookUrlFor = Callable[[str], str]


# ---------------------------------------------------------------------------
# Phone numbers and CSV
# ---------------------------------------------------------------------------

_E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def normalize_phone(raw: str) -> str | None:
    """Indian numbers in any common shape to E.164; other countries need a +."""
    s = re.sub(r"[\s\-().]", "", raw or "")
    if not s:
        return None
    if s.startswith("00"):
        s = "+" + s[2:]
    if s.startswith("+"):
        return s if _E164.match(s) else None
    if s.startswith("0") and len(s) == 11:
        s = s[1:]
    if len(s) == 12 and s.startswith("91"):
        s = s[2:]
    if len(s) == 10 and s[0] in "6789" and s.isdigit():
        return "+91" + s
    return None


def mask_phone(number: str) -> str:
    return number[:3] + "*" * max(len(number) - 7, 0) + number[-4:]


_LANG_ALIASES = {
    "en": "English", "eng": "English", "english": "English",
    "hi": "Hindi", "hin": "Hindi", "hindi": "Hindi",
    "te": "Telugu", "tel": "Telugu", "telugu": "Telugu",
    "ta": "Tamil", "tamil": "Tamil",
    "kn": "Kannada", "kannada": "Kannada",
    "ml": "Malayalam", "malayalam": "Malayalam",
    "mr": "Marathi", "marathi": "Marathi",
    "bn": "Bengali", "bengali": "Bengali",
    "gu": "Gujarati", "gujarati": "Gujarati",
    "pa": "Punjabi", "punjabi": "Punjabi",
    "or": "Odia", "od": "Odia", "odia": "Odia",
}


def normalize_language(raw: str | None) -> str | None:
    if not raw:
        return None
    return _LANG_ALIASES.get(raw.strip().lower())


_PHONE_COLS = ("phone", "mobile", "number", "phone_number", "mobile_number", "contact", "msisdn")
_NAME_COLS = ("name", "full_name", "customer", "customer_name", "first_name")
_LANG_COLS = ("language", "lang", "preferred_language")
_DND_COLS = ("dnd", "ncpr", "do_not_call")
_TRUTHY = {"1", "true", "yes", "y"}


def parse_contacts_csv(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rows -> ([{name, phone, language, variables, dnd}], [{line, reason}]).

    Needs a header row with a phone column (phone, mobile or number). A name and
    a language column are used when present; every other column is passed to
    the agent as a variable, so a script can mention "{plot_size}" and the like.
    A truthy "dnd" column marks the number as registered on the NCPR.
    """
    text = (text or "").lstrip("﻿")
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = list(reader)
    if not rows:
        raise HTTPException(status_code=422, detail="The file is empty")
    header = [h.strip().lower().replace(" ", "_") for h in rows[0]]

    def col(options: tuple[str, ...]) -> int | None:
        for opt in options:
            if opt in header:
                return header.index(opt)
        return None

    phone_i = col(_PHONE_COLS)
    if phone_i is None:
        raise HTTPException(status_code=422, detail="Add a header row with a 'phone' column")
    name_i, lang_i, dnd_i = col(_NAME_COLS), col(_LANG_COLS), col(_DND_COLS)
    known = {i for i in (phone_i, name_i, lang_i, dnd_i) if i is not None}

    good: list[dict[str, Any]] = []
    bad: list[dict[str, Any]] = []
    for line_no, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        def cell(i: int | None, row: list[str] = row) -> str:
            return row[i].strip() if i is not None and i < len(row) else ""

        phone = normalize_phone(cell(phone_i))
        if phone is None:
            bad.append({"line": line_no, "reason": "phone number not recognised"})
            continue
        variables = {
            header[i]: row[i].strip()[:200]
            for i in range(min(len(header), len(row)))
            if i not in known and header[i] and row[i].strip()
        }
        good.append({
            "name": cell(name_i)[:120],
            "phone": phone,
            "language": normalize_language(cell(lang_i)),
            "variables": dict(list(variables.items())[:20]) or None,
            "dnd": cell(dnd_i).lower() in _TRUTHY,
        })
    return good, bad


# ---------------------------------------------------------------------------
# Calling hours
# ---------------------------------------------------------------------------

def now() -> datetime:
    """The engine's clock (naive UTC). One function, so tests can move time."""
    return utcnow_naive()


def ist_now(now_utc: datetime | None = None) -> datetime:
    return (now_utc or utcnow_naive()) + IST


def in_calling_window(campaign: CallCampaign, now_utc: datetime | None = None) -> bool:
    hour = ist_now(now_utc).hour
    start = max(campaign.window_start_hour, LEGAL_START_HOUR)
    end = min(campaign.window_end_hour, LEGAL_END_HOUR)
    return start <= hour < end


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------

def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in _TRUTHY | {"opted_out", "opt_out", "stop"}


def is_success(campaign: CallCampaign, final_vars: dict[str, Any] | None) -> bool:
    if not final_vars:
        return False
    value = final_vars.get(campaign.success_variable)
    if value is None:
        return False
    accepted = {v.strip().lower() for v in (campaign.success_values or [])} or _TRUTHY
    return str(value).strip().lower() in accepted


def summarize(status: str, final_vars: dict[str, Any] | None, transcript: list[dict[str, Any]] | None) -> str:
    final_vars = final_vars or {}
    for key in ("summary", "call_summary", "outcome_summary"):
        if final_vars.get(key):
            return str(final_vars[key])[:500]
    if status == ContactStatus.NO_ANSWER:
        return "Did not pick up."
    if status == ContactStatus.BUSY:
        return "Line was busy."
    if status == ContactStatus.FAILED:
        return "Call could not be completed."
    last_user = next((t.get("content") for t in reversed(transcript or []) if t.get("role") == "user"), None)
    return f"Spoke with the agent. Last said: \"{last_user}\""[:500] if last_user else "Spoke with the agent."


async def _add_dnc(session: AsyncSession, tenant_id: str, phone: str, reason: str) -> None:
    exists = await session.scalar(
        select(DoNotCallEntry.id).where(DoNotCallEntry.tenant_id == tenant_id, DoNotCallEntry.phone == phone)
    )
    if exists is None:
        session.add(DoNotCallEntry(tenant_id=tenant_id, phone=phone, reason=reason))


# Variables an agent sets when the person wants a human or a call back later.
_HANDOFF_VARIABLES = ("callback_requested", "wants_callback", "human_handoff", "transfer_to_human", "needs_human")


def _wants_a_person(final_vars: dict[str, Any] | None) -> bool:
    if not final_vars:
        return False
    return any(str(final_vars.get(k, "")).strip().lower() in _TRUTHY for k in _HANDOFF_VARIABLES)


def _hand_off_to_staff(
    session: AsyncSession, campaign: CallCampaign, contact: CampaignContact, final_vars: dict[str, Any]
) -> None:
    """Put the person in the business's call inbox so a human calls them back.

    The agent tells people "our team will call you back"; before this nothing
    reached the team, so those promises were silently broken.
    """
    preferred = next(
        (str(final_vars[k]) for k in ("callback_time", "preferred_time", "call_back_at") if final_vars.get(k)), None
    )
    session.add(
        VoiceCallback(
            call_id=f"campaign-{contact.id}-{contact.attempts}"[:64],
            tenant_id=campaign.tenant_id,
            caller_name=(contact.name or None) and contact.name[:100],
            caller_phone=contact.phone[:16],
            service=(campaign.goal or "campaign")[:64],
            preferred_time=preferred[:100] if preferred else None,
            language=(contact.language or campaign.language or "")[:16] or None,
            urgency="high" if str(final_vars.get("urgency", "")).lower() == "high" else "normal",
            notes=f"From campaign \"{campaign.name}\". {contact.summary or ''}".strip()[:1000],
            duration_seconds=int(contact.duration_seconds or 0),
        )
    )


async def apply_outcome(
    session: AsyncSession,
    campaign: CallCampaign,
    contact: CampaignContact,
    *,
    status: str,
    duration: float | None,
    final_vars: dict[str, Any] | None,
    transcript: list[dict[str, Any]] | None,
    summary: str | None = None,
) -> None:
    """Record how one call went. Safe to call twice: a settled contact is left alone."""
    if contact.status != ContactStatus.DIALING:
        return
    status = status if status in ContactStatus.FINAL else ContactStatus.FAILED
    contact.duration_seconds = duration
    contact.transcript = transcript or None
    contact.completed_at = utcnow_naive()
    contact.summary = summary or summarize(status, final_vars, transcript)
    if status == ContactStatus.CONNECTED:
        contact.succeeded = is_success(campaign, final_vars)
        if final_vars and _truthy(final_vars.get("opt_out", "")):
            contact.opted_out = True
            await _add_dnc(session, campaign.tenant_id, contact.phone, "opted_out")
        if not contact.opted_out and campaign.mode == "live" and _wants_a_person(final_vars):
            _hand_off_to_staff(session, campaign, contact, final_vars or {})
    if contact.succeeded:
        campaign.success_count += 1
    if (
        status in ContactStatus.RETRYABLE
        and contact.attempts < campaign.max_attempts
        and campaign.status not in CampaignStatus.FINISHED
    ):
        contact.status = ContactStatus.PENDING  # back in the queue, after fresh numbers
    else:
        contact.status = status


async def _single_call_finished(session: AsyncSession, call: SamvaadCallAttempt) -> None:
    """A one-off call from Voice Agents: honour "stop calling" and "call me back" like campaigns do."""
    final_vars = call.final_agent_variables or {}
    if call.status != ContactStatus.CONNECTED or not call.user_phone or not final_vars:
        return
    if _truthy(final_vars.get("opt_out", "")):
        await _add_dnc(session, call.tenant_id, call.user_phone, "opted_out")
    elif _wants_a_person(final_vars):
        exists = await session.scalar(
            select(VoiceCallback.id).where(VoiceCallback.call_id == f"call-{call.id}")
        )
        if exists is None:
            preferred = next(
                (str(final_vars[k]) for k in ("callback_time", "preferred_time", "call_back_at") if final_vars.get(k)),
                None,
            )
            session.add(
                VoiceCallback(
                    call_id=f"call-{call.id}",
                    tenant_id=call.tenant_id,
                    caller_phone=call.user_phone[:16],
                    service="callback",
                    preferred_time=preferred[:100] if preferred else None,
                    notes=summarize(call.status, final_vars, call.transcript)[:1000],
                    duration_seconds=int(call.duration_seconds or 0),
                )
            )
    await session.commit()


async def on_call_finished(
    session: AsyncSession,
    call: SamvaadCallAttempt,
    webhook_url_for: WebhookUrlFor,
    original_turns: list[dict[str, Any]] | None = None,
) -> None:
    """The Samvaad webhook settled a call; if it belonged to a campaign, record it and refill.

    ``original_turns`` is the transcript in the language actually spoken, when
    the webhook carried it; it is what the dialect log classifies.
    """
    contact = (
        await session.execute(select(CampaignContact).where(CampaignContact.call_id == call.id))
    ).scalar_one_or_none()
    if contact is None:
        await dialect_tracking.record_outcome(
            session, call_id=call.id, status=call.status, succeeded=None, duration=call.duration_seconds,
            final_vars=call.final_agent_variables, turns=original_turns,
        )
        await _single_call_finished(session, call)
        return
    campaign = await _lock_campaign(session, contact.campaign_id)
    if campaign is None:
        return
    await session.refresh(contact)
    await apply_outcome(
        session,
        campaign,
        contact,
        status=call.status,
        duration=call.duration_seconds,
        final_vars=call.final_agent_variables,
        transcript=call.transcript,
    )
    await dialect_tracking.record_outcome(
        session, call_id=call.id, status=call.status, succeeded=contact.succeeded,
        duration=call.duration_seconds, final_vars=call.final_agent_variables, turns=original_turns,
        person_name=contact.name,
    )
    await session.commit()
    await advance(session, campaign.id, webhook_url_for)


# How our call engine names the end of a call, mapped to contact outcomes.
_ENGINE_STATUS = {
    "completed": ContactStatus.CONNECTED,
    "connected": ContactStatus.CONNECTED,
    "answered": ContactStatus.CONNECTED,
    "not_answered": ContactStatus.NO_ANSWER,
    "no_answer": ContactStatus.NO_ANSWER,
    "no-answer": ContactStatus.NO_ANSWER,
    "unanswered": ContactStatus.NO_ANSWER,
    "busy": ContactStatus.BUSY,
    "transferred": ContactStatus.CONNECTED,
}


def _engine_transcript(raw: Any) -> list[dict[str, Any]] | None:
    """Turns as [{role, content}], whatever text key the engine used."""
    if not isinstance(raw, list):
        return None
    turns = []
    for t in raw[:500]:
        if not isinstance(t, dict):
            continue
        text = t.get("content") or t.get("text") or t.get("en_text") or ""
        role = str(t.get("role") or "")[:16]
        turns.append({"role": "user" if role in ("user", "caller", "callee") else role or "agent", "content": str(text)[:4000]})
    return turns or None


async def on_engine_call_ended(
    session: AsyncSession,
    campaign_contact_id: Any,
    outcome: Mapping[str, Any],
    webhook_url_for: WebhookUrlFor | None = None,
) -> bool:
    """Our call engine finished a campaign call: settle the contact and refill the campaign.

    ``outcome`` has ``status`` (engine status: completed, not_answered, busy,
    failed...), and optionally ``transcript`` (list of {role, content|text}),
    ``final_vars`` (dict the agent set) and ``billed_seconds``. Settling reuses
    apply_outcome, so success counting, opt-outs onto the do-not-call list and
    hand-offs to staff work exactly as on the Samvaad webhook.

    Returns False when the contact does not exist. Safe to call twice: an
    already settled contact is left alone. ``webhook_url_for`` is only needed if
    the refill falls back to Samvaad; without it the next tick dials.
    """
    try:
        contact_id = campaign_contact_id if isinstance(campaign_contact_id, uuid.UUID) else uuid.UUID(str(campaign_contact_id))
    except ValueError:
        return False
    contact = await session.get(CampaignContact, contact_id)
    if contact is None:
        return False
    if contact.call_id is not None:
        # A Samvaad call settles on the Samvaad webhook, never here.
        samvaad = await session.scalar(select(SamvaadCallAttempt.id).where(SamvaadCallAttempt.id == contact.call_id))
        if samvaad is not None:
            logger.warning("Engine event for contact %s dialled through Samvaad; ignored", contact.id)
            return True
    campaign = await _lock_campaign(session, contact.campaign_id)
    if campaign is None:
        return False
    await session.refresh(contact)
    final_vars = outcome.get("final_vars")
    final_vars = dict(final_vars) if isinstance(final_vars, Mapping) else None
    opted_out = final_vars is not None and _truthy(final_vars.get("opt_out", ""))
    # The caller allocates a new UUID *before* each dial. A late webhook
    # may honour an opt-out, but it must never settle a later attempt.
    attempt = outcome.get("attempt_id")
    current = str(attempt) == str(contact.call_id) if attempt else contact.attempts == 1
    if not current or campaign.mode != "live" or contact.status != ContactStatus.DIALING:
        # The media stream can finish before the carrier supplies its bill.
        # The campaign lock and null -> duration transition make this idempotent.
        if (current and campaign.mode == "live" and contact.status == ContactStatus.CONNECTED
                and contact.duration_seconds is None and outcome.get("billed_seconds") is not None):
            seconds = float(outcome["billed_seconds"])
            contact.duration_seconds = seconds
            if seconds > 0:
                await TenantService(session).record_usage(campaign.tenant_id, math.ceil(seconds))
        # A late report (the call was already written off) must not lose "stop calling".
        if opted_out and campaign.mode == "live":
            contact.opted_out = True
            await _add_dnc(session, campaign.tenant_id, contact.phone, "opted_out")
        await session.commit()
        return True
    raw_status = str(outcome.get("status") or "").strip().lower()
    status = _ENGINE_STATUS.get(raw_status, ContactStatus.FAILED)
    billed = outcome.get("billed_seconds")
    try:
        duration = float(billed) if billed is not None else None
    except (TypeError, ValueError):
        duration = None
    if opted_out:
        # Nobody can ask not to be called without having picked up.
        status = ContactStatus.CONNECTED
    # Our engine's campaign agent reports the goal as goal_achieved, whatever the campaign calls it.
    if (final_vars and campaign.success_variable not in {"opt_out", "callback_requested", "summary", "urgent"}
            and str(final_vars.get("goal_achieved", "")).strip().lower() in _TRUTHY):
        final_vars[campaign.success_variable] = (campaign.success_values or ["true"])[0]
    await apply_outcome(
        session,
        campaign,
        contact,
        status=status,
        duration=duration,
        final_vars=final_vars,
        transcript=_engine_transcript(outcome.get("transcript")),
    )
    if duration:
        await TenantService(session).record_usage(campaign.tenant_id, int(math.ceil(duration)))
    await session.commit()
    await advance(session, campaign.id, webhook_url_for)
    return True


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

# Scripted calls, one set per language. {name}, {business} and {pitch} are filled in.
_SCRIPTS: dict[str, dict[str, Any]] = {
    "English": {
        "open": [
            ("agent", "Hello {name}, this is Priya calling from {business}. Do you have a minute?"),
            ("user", "Yes, go ahead."),
            ("agent", "Thank you! I'm calling about {pitch}. Would that interest you?"),
        ],
        "success": [
            ("user", "Actually yes. How much does it cost?"),
            ("agent", "It depends on what you choose. Our team will walk you through every option, with no obligation. Would Saturday at 11 AM suit you?"),
            ("user", "Saturday works. Book it."),
            ("agent", "Done! You're booked for Saturday at 11 AM. You'll get an SMS confirmation shortly. Thank you, {name}!"),
        ],
        "not_interested": [
            ("user", "Not right now, thanks."),
            ("agent", "No problem at all. If anything changes, just call us back. Have a good day!"),
        ],
        "callback": [
            ("user", "I'm a bit busy now. Can you call me in the evening?"),
            ("agent", "Of course. We'll call you back after 6 PM today. Thank you!"),
        ],
        "opt_out": [
            ("user", "Please don't call me again."),
            ("agent", "I'm sorry for the trouble. I've removed your number from our list. Have a good day."),
        ],
    },
    "Hindi": {
        "open": [
            ("agent", "नमस्ते {name} जी, मैं {business} से प्रिया बोल रही हूँ। क्या आपके पास एक मिनट है?"),
            ("user", "हाँ, बताइए।"),
            ("agent", "धन्यवाद! मैं {pitch} के बारे में बात करना चाहती थी। क्या आपको इसमें रुचि होगी?"),
        ],
        "success": [
            ("user", "हाँ, बिल्कुल। इसका खर्च कितना होगा?"),
            ("agent", "वो आपकी पसंद पर निर्भर करता है। हमारी टीम आपको सारे ऑप्शन समझा देगी, कोई बाध्यता नहीं। क्या शनिवार सुबह 11 बजे ठीक रहेगा?"),
            ("user", "शनिवार ठीक है, बुक कर दीजिए।"),
            ("agent", "हो गया! शनिवार सुबह 11 बजे के लिए आपकी बुकिंग पक्की है। आपको SMS पर कन्फ़र्मेशन मिल जाएगा। धन्यवाद {name} जी!"),
        ],
        "not_interested": [
            ("user", "अभी नहीं, अभी ज़रूरत नहीं है।"),
            ("agent", "कोई बात नहीं। आगे कभी ज़रूरत हो तो हमें ज़रूर बताइए। धन्यवाद!"),
        ],
        "callback": [
            ("user", "अभी मैं थोड़ा बिज़ी हूँ, शाम को कॉल कर सकते हैं?"),
            ("agent", "ज़रूर, हम आज शाम 6 बजे के बाद आपको दोबारा कॉल करेंगे। धन्यवाद!"),
        ],
        "opt_out": [
            ("user", "मुझे ऐसे कॉल मत कीजिए।"),
            ("agent", "माफ़ कीजिए। मैंने आपका नंबर हमारी लिस्ट से हटा दिया है। आपका दिन शुभ हो।"),
        ],
    },
    "Telugu": {
        "open": [
            ("agent", "నమస్కారం {name} గారు, నేను {business} నుండి ప్రియ మాట్లాడుతున్నాను. ఒక్క నిమిషం మాట్లాడవచ్చా?"),
            ("user", "అవును, చెప్పండి."),
            ("agent", "ధన్యవాదాలు! {pitch} గురించి మాట్లాడాలనుకుంటున్నాను. మీకు ఆసక్తి ఉందా?"),
        ],
        "success": [
            ("user", "అవును, ఉంది. దీనికి ఖర్చు ఎంత అవుతుంది?"),
            ("agent", "అది మీరు ఎంచుకునే దాన్ని బట్టి ఉంటుంది. మా టీమ్ అన్ని ఆప్షన్లు వివరంగా చెబుతుంది, ఎలాంటి ఒత్తిడి లేదు. శనివారం ఉదయం 11 గంటలకు కుదురుతుందా?"),
            ("user", "శనివారం సరే, బుక్ చేయండి."),
            ("agent", "అయిపోయింది! శనివారం ఉదయం 11 గంటలకు మీ బుకింగ్ ఖాయం. మీకు SMS లో కన్ఫర్మేషన్ వస్తుంది. ధన్యవాదాలు {name} గారు!"),
        ],
        "not_interested": [
            ("user", "ఇప్పుడు వద్దండి, అవసరం లేదు."),
            ("agent", "పర్వాలేదు. తర్వాత అవసరమైతే మాకు తప్పకుండా చెప్పండి. ధన్యవాదాలు!"),
        ],
        "callback": [
            ("user", "ఇప్పుడు కొంచెం బిజీగా ఉన్నాను, సాయంత్రం కాల్ చేయగలరా?"),
            ("agent", "తప్పకుండా, ఈ రోజు సాయంత్రం 6 తర్వాత మళ్ళీ కాల్ చేస్తాం. ధన్యవాదాలు!"),
        ],
        "opt_out": [
            ("user", "దయచేసి ఇలాంటి కాల్స్ చేయకండి."),
            ("agent", "క్షమించండి. మీ నంబర్‌ను మా లిస్ట్ నుండి తీసేశాను. మంచి రోజు!"),
        ],
    },
}

_SIM_SUMMARIES = {
    "success": "Interested. Asked about cost; booked for Saturday 11 AM. SMS confirmation sent.",
    "not_interested": "Not interested right now. Invited to call back if needs change.",
    "callback": "Busy; asked for a call back after 6 PM today.",
    "opt_out": "Asked not to be called again. Added to the do-not-call list.",
}


def _sim_rng(contact: CampaignContact) -> random.Random:
    seed = int(hashlib.sha256(f"{contact.id}:{contact.attempts}".encode()).hexdigest()[:12], 16)
    return random.Random(seed)


def plan_simulated_call(campaign: CallCampaign, contact: CampaignContact, now: datetime) -> dict[str, Any]:
    """Decide, deterministically per contact, how its simulated call goes and how long it takes."""
    rng = _sim_rng(contact)
    roll = rng.random()
    speed = max(campaign.sim_speed or 1.0, 0.1)
    if roll < 0.20:
        status, ring, talk = ContactStatus.NO_ANSWER, rng.uniform(25, 35), 0.0
    elif roll < 0.26:
        status, ring, talk = ContactStatus.BUSY, rng.uniform(3, 8), 0.0
    elif roll < 0.28:
        status, ring, talk = ContactStatus.FAILED, rng.uniform(2, 5), 0.0
    else:
        status, ring = ContactStatus.CONNECTED, rng.uniform(4, 12)
        talk = 0.0
    branch = None
    if status == ContactStatus.CONNECTED:
        r = rng.random()
        branch = "success" if r < 0.42 else "not_interested" if r < 0.74 else "callback" if r < 0.94 else "opt_out"
        talk = {"success": rng.uniform(70, 140), "not_interested": rng.uniform(25, 50),
                "callback": rng.uniform(20, 40), "opt_out": rng.uniform(15, 30)}[branch]
    dialect_plan = dialects.plan_call(
        mode=campaign.dialect_mode or "auto", variables=contact.variables, phone=contact.phone,
        contact_language=contact.language, default_language=campaign.language, learned=None,
        owner_opener=campaign.opening_line, name=contact.name, business=campaign.business_name,
    )
    language = dialect_plan.language if dialect_plan else (contact.language or campaign.language)
    if language not in _SCRIPTS:
        language = "English"
    total = (ring + talk) / speed
    return {
        "status": status,
        "branch": branch,
        "language": language,
        "dialect": dialect_plan.choice.dialect_id if dialect_plan else None,
        # The pack's first line, when the script language matches the pack's.
        "opener": dialect_plan.opener if dialect_plan and dialect_plan.language == language else None,
        "ring_s": round(ring / speed, 2),
        "talk_s": round(talk, 1),
        "ends_at": (now + timedelta(seconds=total)).isoformat(),
        "started_at": now.isoformat(),
    }


def simulated_transcript(campaign: CallCampaign, contact: CampaignContact, plan: dict[str, Any]) -> list[dict[str, str]]:
    if plan.get("status") != ContactStatus.CONNECTED or not plan.get("branch"):
        return []
    script = _SCRIPTS[plan["language"]]
    fill = {
        "name": (contact.name or "").split(" ")[0] or ("Sir" if plan["language"] == "English" else ""),
        "business": campaign.business_name or "our team",
        "pitch": campaign.pitch or campaign.goal,
    }
    turns = script["open"] + script[plan["branch"]]
    if plan.get("opener"):
        turns = [("agent", plan["opener"].replace("{", "{{").replace("}", "}}"))] + turns[1:]
    return [
        {"role": role, "content": text.format(**fill).replace("  ", " "), "language": plan["language"]}
        for role, text in turns
    ]


def live_progress(campaign: CallCampaign, contact: CampaignContact, now: datetime) -> dict[str, Any]:
    """What an in-flight call is doing right now, for the live board."""
    plan = contact.sim_plan
    started = contact.dialed_at or now
    elapsed = max((now - started).total_seconds(), 0.0)
    if not plan:
        # Live calls report nothing until they end; Samvaad has no mid-call feed.
        return {"phase": "in_call" if elapsed > 20 else "ringing", "elapsed_seconds": int(elapsed), "line": None}
    ring = float(plan.get("ring_s") or 0)
    if elapsed < ring or plan.get("status") != ContactStatus.CONNECTED:
        return {"phase": "ringing", "elapsed_seconds": int(elapsed), "line": None}
    ends = datetime.fromisoformat(plan["ends_at"])
    talk_real = max((ends - started).total_seconds() - ring, 0.1)
    frac = min((elapsed - ring) / talk_real, 1.0)
    turns = simulated_transcript(campaign, contact, plan)
    shown = turns[: max(1, math.ceil(frac * len(turns)))]
    return {"phase": "in_call", "elapsed_seconds": int(elapsed), "line": shown[-1] if shown else None}


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------

async def _lock_campaign(session: AsyncSession, campaign_id: Any) -> CallCampaign | None:
    row = await session.execute(
        select(CallCampaign).where(CallCampaign.id == campaign_id).with_for_update().execution_options(populate_existing=True)
    )
    return row.scalar_one_or_none()


async def _settle_simulated(session: AsyncSession, campaign: CallCampaign, now: datetime) -> None:
    rows = await session.execute(
        select(CampaignContact).where(
            CampaignContact.campaign_id == campaign.id, CampaignContact.status == ContactStatus.DIALING
        )
    )
    for contact in rows.scalars().all():
        plan = contact.sim_plan or {}
        if not plan or datetime.fromisoformat(plan["ends_at"]) > now:
            continue
        transcript = simulated_transcript(campaign, contact, plan)
        branch = plan.get("branch")
        final_vars: dict[str, Any] = {}
        if branch == "success":
            final_vars[campaign.success_variable] = (campaign.success_values or ["true"])[0]
        if branch == "opt_out":
            final_vars["opt_out"] = "true"
        await apply_outcome(
            session,
            campaign,
            contact,
            status=plan["status"],
            duration=plan.get("talk_s") or None,
            final_vars=final_vars,
            transcript=transcript,
            summary=_SIM_SUMMARIES.get(branch or "") or summarize(plan["status"], None, None),
        )


async def _expire_stale_live(session: AsyncSession, campaign: CallCampaign, now: datetime) -> None:
    rows = await session.execute(
        select(CampaignContact).where(
            CampaignContact.campaign_id == campaign.id,
            CampaignContact.status == ContactStatus.DIALING,
            CampaignContact.dialed_at < now - LIVE_CALL_TIMEOUT,
        )
    )
    for contact in rows.scalars().all():
        await apply_outcome(
            session, campaign, contact, status=ContactStatus.FAILED, duration=None, final_vars=None,
            transcript=None, summary="No outcome reported by the calling platform.",
        )


async def counts(session: AsyncSession, campaign_id: Any) -> dict[str, int]:
    rows = await session.execute(
        select(CampaignContact.status, func.count())
        .where(CampaignContact.campaign_id == campaign_id)
        .group_by(CampaignContact.status)
    )
    return {status: n for status, n in rows.all()}


def _max_concurrency(campaign: CallCampaign) -> int:
    cap = settings.campaign_max_concurrency_sim if campaign.mode == "simulation" else settings.campaign_max_concurrency
    return max(1, min(campaign.concurrency, cap))


async def _finish_if_done(session: AsyncSession, campaign: CallCampaign, by_status: dict[str, int], now: datetime) -> None:
    if campaign.status != CampaignStatus.RUNNING:
        return
    if campaign.success_count >= campaign.target_count:
        campaign.status = CampaignStatus.TARGET_REACHED
    elif by_status.get(ContactStatus.PENDING, 0) == 0 and by_status.get(ContactStatus.DIALING, 0) == 0:
        campaign.status = CampaignStatus.COMPLETED
    else:
        return
    campaign.finished_at = now
    campaign.hold_reason = None
    # Nobody left in the queue gets a call once the goal is met.
    await session.execute(
        update(CampaignContact)
        .where(CampaignContact.campaign_id == campaign.id, CampaignContact.status == ContactStatus.PENDING)
        .values(status=ContactStatus.SKIPPED, summary="Not called: the campaign reached its goal.")
    )
    logger.info("Campaign %s finished: %s (%d successes)", campaign.id, campaign.status, campaign.success_count)


_FINISHED = (ContactStatus.CONNECTED, ContactStatus.NO_ANSWER, ContactStatus.BUSY, ContactStatus.FAILED)
_MIN_PEERS = 10


def expected_yeses_from_live(finished: list[tuple[float, bool]], live_elapsed: list[float]) -> float:
    """Expected yeses from the calls still live, judged by how long each has run.

    A flat hit rate from finished calls guesses low: no-answers and busies end
    in seconds while yeses take minutes, so early on the finished pile is mostly
    failures, and a live call that has run for three minutes is very likely a
    yes. Each live call is scored by the yes rate of finished calls that lasted
    at least as long (or of the longest finished calls, if few did).
    """
    if not finished or not live_elapsed:
        return 0.0
    ordered = sorted(finished, key=lambda f: f[0])
    lengths = [f[0] for f in ordered]
    yes_from = [0] * (len(ordered) + 1)  # yes_from[i]: yeses among ordered[i:]
    for i in range(len(ordered) - 1, -1, -1):
        yes_from[i] = yes_from[i + 1] + (1 if ordered[i][1] else 0)
    total = 0.0
    for elapsed in live_elapsed:
        i = bisect.bisect_left(lengths, elapsed)
        i = min(i, max(0, len(ordered) - _MIN_PEERS))
        total += yes_from[i] / (len(ordered) - i)
    return total


async def _live_projection(session: AsyncSession, campaign: CallCampaign, by_status: dict[str, int], now: datetime) -> float | None:
    """expected_yeses_from_live for this campaign, or None while the hit rate is unknown."""
    finished_n = sum(by_status.get(s, 0) for s in _FINISHED)
    if finished_n < 20 or by_status.get(ContactStatus.DIALING, 0) == 0:
        return None
    rows = await session.execute(
        select(CampaignContact.status, CampaignContact.dialed_at, CampaignContact.completed_at, CampaignContact.succeeded)
        .where(
            CampaignContact.campaign_id == campaign.id,
            CampaignContact.status.in_((*_FINISHED, ContactStatus.DIALING)),
            CampaignContact.dialed_at.is_not(None),
        )
    )
    finished: list[tuple[float, bool]] = []
    live: list[float] = []
    for status, dialed_at, completed_at, succeeded in rows.all():
        if dialed_at is None:
            continue
        if status == ContactStatus.DIALING:
            live.append((now - dialed_at).total_seconds())
        elif completed_at is not None:
            finished.append(((completed_at - dialed_at).total_seconds(), bool(succeeded)))
    if len(finished) < 20:
        return None
    return expected_yeses_from_live(finished, live)


def _enough_in_flight(campaign: CallCampaign, by_status: dict[str, int], expected_live: float | None = None) -> str | None:
    """Stop adding calls when the ones already live will likely meet the goal.

    Every extra call past the goal costs money and disturbs someone for nothing,
    so once the hit rate is known (20+ finished calls), dialling pauses while
    the expected yeses from live calls cover what is left. If they fall short,
    the next tick dials again. expected_live, when given, is the
    duration-aware estimate from expected_yeses_from_live.
    """
    finished = sum(by_status.get(s, 0) for s in _FINISHED)
    live = by_status.get(ContactStatus.DIALING, 0)
    if finished < 20 or live == 0:
        return None
    expected = expected_live if expected_live is not None else live * campaign.success_count / finished
    if campaign.success_count + expected >= campaign.target_count:
        return "Enough calls are live to reach the goal; waiting for them before dialling more."
    return None


def _dials_needed(campaign: CallCampaign, by_status: dict[str, int], expected_live: float | None = None) -> int | None:
    """How many more calls are likely needed to reach the goal, once the hit rate is known.

    _enough_in_flight only stops dialling when live calls already cover the
    goal; without this cap each tick still filled every free line, so a demo
    with a goal of 50 ended near 90 yeses (and live campaigns would ring
    dozens of people after the goal was certain). A 20% margin covers bad luck;
    a shortfall is dialled on the next tick. The hit rate for new calls counts
    the expected yeses of live calls, so short failures finishing first do not
    make it look lower than it is.
    """
    finished = sum(by_status.get(s, 0) for s in _FINISHED)
    if finished < 20 or campaign.success_count == 0:
        return None
    live = by_status.get(ContactStatus.DIALING, 0)
    if expected_live is None:
        expected_live = live * campaign.success_count / finished
    rate = (campaign.success_count + expected_live) / (finished + live)
    remaining = campaign.target_count - campaign.success_count - expected_live
    if remaining <= 0:
        return 0
    return max(1, math.ceil(remaining / rate * 1.2))


async def _hold(campaign: CallCampaign, session: AsyncSession, now: datetime) -> str | None:
    """Why this campaign may not dial right now, or None."""
    if campaign.mode == "simulation":
        return None
    if not await tenant_has_plan(session, campaign.tenant_id):
        return "Waiting for an approved plan"
    if not in_calling_window(campaign, now):
        start = max(campaign.window_start_hour, LEGAL_START_HOUR)
        end = min(campaign.window_end_hour, LEGAL_END_HOUR)
        return f"Waiting for calling hours ({start}:00 to {end}:00 IST)"
    return None


async def advance(session: AsyncSession, campaign_id: Any, webhook_url_for: WebhookUrlFor | None) -> CallCampaign | None:
    """Settle finished calls and dial more, up to the concurrency limit. Commits."""
    campaign = await _lock_campaign(session, campaign_id)
    if campaign is None:
        return None
    tick = now()
    if campaign.mode == "simulation":
        await _settle_simulated(session, campaign, tick)
    else:
        await _expire_stale_live(session, campaign, tick)
    await session.flush()

    by_status = await counts(session, campaign.id)
    await _finish_if_done(session, campaign, by_status, tick)
    if campaign.status != CampaignStatus.RUNNING:
        await session.commit()
        return campaign

    expected_live = await _live_projection(session, campaign, by_status, tick)
    hold = await _hold(campaign, session, tick) or _enough_in_flight(campaign, by_status, expected_live)
    if campaign.mode == "live":
        from app.config import settings
        from app.core.billing import plan_is_active
        from app.core.tenants import TenantService

        if settings.billing_enforce:
            tenant = await TenantService(session).get(campaign.tenant_id)
            if not plan_is_active(tenant):
                hold = hold or "Subscribe in the app first. Live campaigns wait until the store confirms payment."
    campaign.hold_reason = hold
    free = _max_concurrency(campaign) - by_status.get(ContactStatus.DIALING, 0)
    if hold or free <= 0:
        await session.commit()
        return campaign

    batch = min(free, SIM_DIALS_PER_TICK if campaign.mode == "simulation" else LIVE_DIALS_PER_TICK)
    needed = _dials_needed(campaign, by_status, expected_live)
    if needed is not None:
        batch = min(batch, needed)
    rows = await session.execute(
        select(CampaignContact)
        .where(CampaignContact.campaign_id == campaign.id, CampaignContact.status == ContactStatus.PENDING)
        .order_by(CampaignContact.attempts, CampaignContact.position)
        .limit(batch)
    )
    contacts = list(rows.scalars().all())
    blocked = await _blocked_numbers(session, campaign.tenant_id, [c.phone for c in contacts])
    to_dial = []
    for contact in contacts:
        if contact.phone in blocked:
            contact.status = ContactStatus.SUPPRESSED
            contact.summary = "Not called: on the do-not-call list."
            continue
        to_dial.append(contact)

    if campaign.mode == "simulation":
        for contact in to_dial:
            contact.status = ContactStatus.DIALING
            contact.attempts += 1
            contact.dialed_at = tick
            contact.sim_plan = plan_simulated_call(campaign, contact, tick)
            contact.dialect = contact.sim_plan.get("dialect")
        await session.commit()
        return campaign

    await _dial_live(session, campaign, to_dial, tick, webhook_url_for)
    return campaign


async def _blocked_numbers(session: AsyncSession, tenant_id: str, phones: list[str]) -> set[str]:
    if not phones:
        return set()
    rows = await session.execute(
        select(DoNotCallEntry.phone).where(DoNotCallEntry.tenant_id == tenant_id, DoNotCallEntry.phone.in_(phones))
    )
    return set(rows.scalars().all())


@dataclass(frozen=True)
class OutboundLine:
    """One agent that can place outbound calls: who speaks, and from which number."""

    app_id: str
    app_version: int
    connection_id: str
    agent_phone_number: str


def outbound_line(binding: SamvaadAgentBinding | None) -> OutboundLine | None:
    if binding is None or not (binding.connection_id and binding.agent_phone_number and binding.app_version):
        return None
    return OutboundLine(binding.app_id, binding.app_version, binding.connection_id, binding.agent_phone_number)


async def voice_variants(session: AsyncSession, binding: SamvaadAgentBinding) -> dict[str, OutboundLine]:
    """{dialect pack id: binding} for the agent's voice variants that can call out.

    Samvaad sets voices per language, not per call, so a different accent
    within one language needs its own agent (same prompt, different Bulbul
    voice). An admin lists those siblings on the main binding; each must be
    bound to the same business with its own outbound line, or it is ignored.
    """
    wanted = {k: v for k, v in (binding.dialect_variants or {}).items() if isinstance(v, str)}
    if not wanted:
        return {}
    rows = await session.execute(
        select(SamvaadAgentBinding).where(
            SamvaadAgentBinding.tenant_id == binding.tenant_id,
            SamvaadAgentBinding.app_id.in_(set(wanted.values())),
        )
    )
    by_app = {line.app_id: line for line in map(outbound_line, rows.scalars().all()) if line is not None}
    return {pack: by_app[app] for pack, app in wanted.items() if app in by_app}


async def _dial_live(
    session: AsyncSession,
    campaign: CallCampaign,
    contacts: list[CampaignContact],
    now: datetime,
    webhook_url_for: WebhookUrlFor | None,
) -> None:
    if not contacts or campaign.mode != "live":
        # Simulations never reach a calling platform.
        await session.commit()
        return
    binding = (
        await session.execute(
            select(SamvaadAgentBinding).where(
                SamvaadAgentBinding.tenant_id == campaign.tenant_id, SamvaadAgentBinding.app_id == campaign.app_id
            )
        )
    ).scalar_one_or_none()
    if binding is None:
        # The admin's binding is what lets a business call at all, on either provider.
        campaign.status = CampaignStatus.PAUSED
        campaign.hold_reason = "The agent for this campaign is no longer assigned to this business."
        await session.commit()
        return
    if await call_provider_for(session, campaign.tenant_id) == PROVIDER_OWN:
        await _dial_own(session, campaign, contacts, now)
        return
    if webhook_url_for is None:
        await session.commit()
        return
    main_line = outbound_line(binding)
    if main_line is None:
        campaign.status = CampaignStatus.PAUSED
        campaign.hold_reason = "The agent for this campaign has no outbound number any more."
        await session.commit()
        return
    variants = await voice_variants(session, binding)

    mode = campaign.dialect_mode or "auto"
    learned = (
        await dialect_tracking.learned_priors(session, campaign.tenant_id, [c.phone for c in contacts])
        if mode == "auto" else {}
    )
    jobs = []
    for contact in contacts:
        plan = dialects.plan_call(
            mode=mode,
            variables=contact.variables,
            phone=contact.phone,
            contact_language=contact.language,
            default_language=campaign.language,
            learned=learned.get(contact.phone),
            owner_opener=campaign.opening_line,
            name=contact.name,
            business=campaign.business_name,
        )
        # The accent lives in the agent's voice: if this agent has a sibling
        # tuned for the contact's dialect, that sibling makes the call.
        line = variants.get(plan.choice.dialect_id or "", main_line) if plan else main_line
        token = secrets.token_urlsafe(32)
        attempt = SamvaadCallAttempt(
            tenant_id=campaign.tenant_id,
            actor_id=campaign.created_by,
            app_id=line.app_id,
            app_version=line.app_version,
            user_phone_masked=mask_phone(contact.phone),
            webhook_token_hash=hashlib.sha256(token.encode()).hexdigest(),
        )
        attempt.dialect = plan.choice.dialect_id if plan else None
        session.add(attempt)
        await session.flush()
        contact.status = ContactStatus.DIALING
        contact.attempts += 1
        contact.dialed_at = now
        contact.call_id = attempt.id
        contact.dialect = attempt.dialect
        if plan is not None:
            dialect_tracking.record_dial(
                session, tenant_id=campaign.tenant_id, phone=contact.phone, choice=plan.choice,
                opening_language=plan.language, call_id=attempt.id, campaign_id=campaign.id,
            )
        jobs.append((contact, attempt, token, plan, line))
    # Committed before dialling, so a webhook that beats our response finds its row.
    await session.commit()

    client = SamvaadClient()
    gate = asyncio.Semaphore(10)

    async def place(
        contact: CampaignContact,
        attempt: SamvaadCallAttempt,
        token: str,
        plan: dialects.CallPlan | None,
        line: OutboundLine,
    ) -> str | HTTPException:
        variables = {
            "name": contact.name,
            "business_name": campaign.business_name,
            "goal": campaign.goal,
            "pitch": campaign.pitch or "",
            **(contact.variables or {}),
            **(plan.agent_variables if plan else {}),
            # Last, so a CSV column cannot switch the disclosure off.
            **ai_identity_variables(campaign.business_name),
        }
        language = plan.language if plan else (contact.language or campaign.language)
        overrides: dict[str, Any] = {"initial_language_name": language}
        opener = disclosed_opener(
            (campaign.opening_line or "").replace("{name}", contact.name or "") or (plan.opener if plan else ""),
            campaign.business_name,
        )
        if opener:
            overrides["initial_bot_message"] = opener
        async with gate:
            try:
                return await client.create_outbound_call(
                    app_id=line.app_id,
                    app_version=line.app_version,
                    connection_id=line.connection_id,
                    agent_phone_number=line.agent_phone_number,
                    user_phone_number=contact.phone,
                    webhook_url=webhook_url_for(token),
                    webhook_metadata={"call_id": str(attempt.id), "campaign_id": str(campaign.id)},
                    agent_variables=variables,
                    overrides=overrides,
                )
            except HTTPException as exc:
                return exc

    results = await asyncio.gather(*(place(*job) for job in jobs))
    for (contact, attempt, _, _, _), result in zip(jobs, results):
        if isinstance(result, str):
            attempt.attempt_id = result
            continue
        attempt.status = SamvaadCallStatus.FAILED
        attempt.failure_reason = f"not placed: {result.detail}"[:500]
        attempt.completed_at = utcnow_naive()
        if result.status_code == 429:
            # The platform is full; put the contact back and try on a later tick.
            contact.status = ContactStatus.PENDING
            contact.attempts = max(contact.attempts - 1, 0)
            contact.call_id = None
            campaign.hold_reason = "Calling platform is busy; retrying shortly."
            await dialect_tracking.record_outcome(
                session, call_id=attempt.id, status="not_placed", succeeded=None, duration=None,
                final_vars=None, turns=None,
            )
        else:
            await dialect_tracking.record_outcome(
                session, call_id=attempt.id, status=ContactStatus.FAILED, succeeded=False, duration=None,
                final_vars=None, turns=None,
            )
            await apply_outcome(
                session, campaign, contact, status=ContactStatus.FAILED, duration=None, final_vars=None,
                transcript=None, summary=f"Could not place the call: {result.detail}"[:500],
            )
    await session.commit()
    placed = sum(isinstance(r, str) for r in results)
    logger.info("Campaign %s placed %d/%d calls", campaign.id, placed, len(jobs))


# ---------------------------------------------------------------------------
# Our own call engine
# ---------------------------------------------------------------------------

PROVIDER_SAMVAAD = "samvaad"
PROVIDER_OWN = "own"
CALL_PROVIDERS = (PROVIDER_SAMVAAD, PROVIDER_OWN)
# Parallel POST /calls to the engine per batch. The engine itself caps live
# calls (CALL_ENGINE_MAX_ACTIVE_CALLS) and answers 429 past that.
ENGINE_PARALLEL_STARTS = 4

# Campaign language names to the engine's language codes.
_ENGINE_LANGUAGES = {
    "English": "en", "Hindi": "hi", "Telugu": "te", "Tamil": "ta", "Kannada": "kn",
    "Malayalam": "ml", "Marathi": "mr", "Bengali": "bn", "Gujarati": "gu",
    "Punjabi": "pa", "Odia": "od",
}


async def call_provider_for(session: AsyncSession, tenant_id: str) -> str:
    """The provider that places this business's live calls right now.

    "own" only when an admin chose it and the engine is configured; otherwise
    "samvaad", logging the fallback so a missing CALL_ENGINE_URL is visible.
    """
    chosen = await session.scalar(
        select(TenantWalletModel.call_provider).where(TenantWalletModel.tenant_id == tenant_id)
    )
    if chosen != PROVIDER_OWN:
        return PROVIDER_SAMVAAD
    if not engine_configured():
        logger.warning(
            "Tenant %s is set to the own call engine but CALL_ENGINE_URL/CALL_ENGINE_SECRET are unset; "
            "dialling through Samvaad",
            tenant_id,
        )
        return PROVIDER_SAMVAAD
    return PROVIDER_OWN


def _engine_instructions(campaign: CallCampaign, contact: CampaignContact) -> str:
    lines = [f"The goal of this call: {campaign.goal}."]
    if campaign.pitch:
        lines.append(f"What you are offering: {campaign.pitch}")
    if contact.name:
        lines.append(f"You are speaking with {contact.name}.")
    details = {k: v for k, v in (contact.variables or {}).items() if v not in (None, "")}
    if details:
        lines.append("What we know about this person: " + "; ".join(f"{k}: {v}" for k, v in details.items()) + ".")
    lines.append(ai_identity_variables(campaign.business_name)["ai_disclosure"])
    return "\n".join(lines)[:8000]


def engine_call_payload(campaign: CallCampaign, contact: CampaignContact) -> dict[str, Any]:
    """The body of POST /calls on our engine for one campaign contact.

    The one place that decides what the engine is told. When the campaign names
    a stored agent (``agent_id``, once agents live in the main database) only
    its id goes; until then the agent is described inline from the campaign.
    """
    payload: dict[str, Any] = {
        "to": contact.phone,
        "tenant_id": campaign.tenant_id,
        "campaign_contact_id": str(contact.id),
    }
    agent_id = getattr(campaign, "agent_id", None)
    if agent_id:
        payload["agent_id"] = str(agent_id)
        return payload
    # The contact's dialect, from their area (the inline agent has no stored
    # dialect settings, so the campaign's dialect_mode decides).
    plan = dialects.plan_call(
        mode=getattr(campaign, "dialect_mode", None) or "auto", variables=contact.variables,
        phone=contact.phone, contact_language=contact.language, default_language=campaign.language,
        learned=None, owner_opener=campaign.opening_line, name=contact.name, business=campaign.business_name,
    )
    language = plan.language if plan else (contact.language or campaign.language or "")
    instructions = _engine_instructions(campaign, contact)
    if plan is not None and plan.choice.pack is not None and plan.choice.pack.language == language:
        pack = plan.choice.pack
        instructions = (
            f"{instructions}\nHOW TO SPEAK: the person is most likely from {pack.region}, so speak "
            f"{pack.name}. Sound like a local, natural and respectful, never a caricature; if they talk "
            f"differently, follow how they talk.\n{dialects.prompt.style_guide(pack)}"
        )[:8000]
    agent: dict[str, Any] = {
        "business": (campaign.business_name or "").strip()[:120] or "our business",
        "language": _ENGINE_LANGUAGES.get(language, "en"),
        "instructions": instructions,
    }
    opener = disclosed_opener(
        (campaign.opening_line or "").replace("{name}", contact.name or ""), campaign.business_name
    )
    if not opener and plan is not None and plan.opener and plan.language == language:
        opener = disclosed_opener(plan.opener, campaign.business_name)
    if opener:
        agent["first_line"] = opener[:400]
    if plan is not None and plan.choice.dialect_id:
        contact.dialect = plan.choice.dialect_id
    payload["agent"] = agent
    return payload


def _engine_call_uuid(call_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(call_id)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_URL, f"call-engine:{call_id}")


async def _dial_own(
    session: AsyncSession, campaign: CallCampaign, contacts: list[CampaignContact], now: datetime
) -> None:
    """Place this batch through our call engine. The engine reports each end on on_engine_call_ended."""
    for contact in contacts:
        contact.status = ContactStatus.DIALING
        contact.attempts += 1
        contact.dialed_at = now
        contact.call_id = uuid.uuid4()
        contact.duration_seconds = None
    payloads = [(contact, {**engine_call_payload(campaign, contact), "attempt_id": str(contact.call_id)})
                for contact in contacts]
    # Committed before dialling, so an end event that beats our response finds the contact live.
    await session.commit()

    client = CallEngineClient()
    gate = asyncio.Semaphore(ENGINE_PARALLEL_STARTS)

    async def place(payload: dict[str, Any]) -> str | CallEngineError:
        async with gate:
            try:
                return await client.start_call(payload)
            except CallEngineError as exc:
                return exc

    results = await asyncio.gather(*(place(p) for _, p in payloads))
    placed = 0
    for (contact, payload), result in zip(payloads, results):
        await session.refresh(contact, with_for_update=True)
        if str(contact.call_id) != payload["attempt_id"] or contact.status != ContactStatus.DIALING:
            continue  # The final event beat the start response.
        if isinstance(result, str):
            if "agent_id" in payload:
                contact.call_id = _engine_call_uuid(result)
            placed += 1
        elif result.retry:
            # No free line (or the engine is unreachable): back in the queue for a later tick.
            contact.status = ContactStatus.PENDING
            contact.attempts = max(contact.attempts - 1, 0)
            contact.call_id = None
            contact.dialed_at = None
            campaign.hold_reason = (
                "Call engine is busy; retrying shortly."
                if result.status_code == 429
                else "Call engine is unreachable; retrying shortly."
            )
        else:
            await apply_outcome(
                session, campaign, contact, status=ContactStatus.FAILED, duration=None, final_vars=None,
                transcript=None, summary=f"Could not place the call: {result.detail}"[:500],
            )
    await session.commit()
    logger.info("Campaign %s placed %d/%d calls through the call engine", campaign.id, placed, len(payloads))


# ---------------------------------------------------------------------------
# Comparison with a human telecaller
# ---------------------------------------------------------------------------

def versus_telecaller(
    contacts_done: list[tuple[str, float | None]],
    started_at: datetime | None,
    finished_at: datetime | None,
    now: datetime,
    speed: float = 1.0,
) -> dict[str, Any]:
    """How long one person would need for the calls finished so far.

    A telecaller dials one number at a time: every call costs its talk time (or
    ~30 s of ringing) plus about a minute to dial and write notes.
    """
    human = 0.0
    for status, duration in contacts_done:
        if status == ContactStatus.CONNECTED:
            human += (duration or 0) + HUMAN_OVERHEAD_SECONDS
        elif status in (ContactStatus.NO_ANSWER, ContactStatus.BUSY, ContactStatus.FAILED):
            human += HUMAN_RING_SECONDS + HUMAN_OVERHEAD_SECONDS
    elapsed = ((finished_at or now) - started_at).total_seconds() if started_at else 0.0
    # A sped-up simulation is compared at real-world pace, never flattered by the speed-up.
    elapsed *= max(speed, 1.0)
    return {
        "calls_finished": len(contacts_done),
        "ai_elapsed_seconds": int(max(elapsed, 0)),
        "one_telecaller_seconds": int(human),
        # How many people dialling at once it would take to keep this pace.
        "telecallers_to_match": math.ceil(human / elapsed) if elapsed > 0 and human > 0 else 0,
        "assumptions": "One telecaller dials one number at a time: talk time (or 30 s ringing) plus 60 s to dial and take notes per call.",
    }
