"""Self-service inbound desk. Drafting, owner review and telephone activation are separate.

The desk answers the business's own number, which it gets through the signup at
/onboarding/phone (app/core/phone_number.py).
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agent_brain import languages
from agent_brain.frontdesk import answer, intent
from app.api.agents import _check_agent_limit
from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.core import agent_versions as versions
from app.core import business_setup, onboarding_engine, phone_number
from app.core.owner_questions import ask
from app.core.plan_access import require_tenant_plan
from app.core.receptionist_line import own_number
from app.core.tenants import TenantService
from app.db.session import get_session
from app.models.actor import Actor
from app.models.agent import Agent, AgentStatus
from app.models.phone_line import PhoneLine
from app.models.receptionist import OwnerQuestion, Receptionist
from app.models.sangamitra_release import utcnow_naive

router = APIRouter(prefix="/receptionist", tags=["receptionist"])


class Source(BaseModel):
    website: str = Field("", max_length=2048)
    description: str = Field("", max_length=4000)
    business_name: str = Field("", max_length=120)
    language: str = "hi"

    @field_validator("language")
    @classmethod
    def language_code(cls, code: str) -> str:
        return languages.normalize(code)


class Fact(BaseModel):
    label: str = Field(min_length=1, max_length=220)
    value: str = Field(min_length=1, max_length=600)

    @field_validator("label", "value")
    @classmethod
    def public(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or unsafe(value):
            raise ValueError("Only public business answers can be read to callers.")
        return value


def unsafe(value: str) -> bool:
    if value.startswith("+91") and re.fullmatch(
        r"\+91[1-9]\d{9}", re.sub(r"[\s().-]", "", value)
    ):
        return False
    return business_setup.hide_aadhaar(value) != value or bool(
        re.search(r"(?i)\b(?:[a-z]{5}\d{4}[a-z]|\d{2}[a-z]{5}\d{4}[a-z]\w{3})\b", value)
    )


_HOSPITAL = re.compile(
    r"(?i)(?<!\w)(?:hospital|अस्पताल|ಆಸ್ಪತ್ರೆ|ఆసుపత్రి|மருத்துவமனை)(?!\w)"
)
_CLINICAL = re.compile(
    r"(?i)(?<!\w)(?:emergency|icu|surgery|surgical|treatment|diagnose|diagnosis|"
    r"casualty|trauma|ventilator|available doctors?|doctors? available)(?!\w)"
)
_HOSPITAL_WARNING = (
    "Hospital reception keeps administrative answers. "
    "Treatment, emergency capability and doctor availability stay off this desk."
)


def hospital_desk(name: str, *parts: str) -> bool:
    return bool(_HOSPITAL.search(" ".join((name, *parts))))


def clinical_claim(label: str, value: str) -> bool:
    return bool(_CLINICAL.search(f"{label} {value}"))


class Review(BaseModel):
    business_name: str = Field(min_length=1, max_length=120)
    language: str = Field(max_length=12)
    facts: list[Fact] = Field(min_length=1, max_length=80)
    version: int = Field(default=0, ge=0)
    confirmed: Literal[True]


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=220)


class Resolution(BaseModel):
    answer: str = Field(min_length=1, max_length=600)
    version: int = Field(ge=1)


async def current(
    session: AsyncSession, tid: str, *, lock: bool = False
) -> tuple[Receptionist, Agent]:
    desk = await session.get(Receptionist, tid, with_for_update=lock)
    if not desk:
        raise HTTPException(404, "Review and approve your receptionist first.")
    agent = await session.get(Agent, desk.agent_id, with_for_update=lock)
    if not agent or agent.tenant_id != tid or agent.status == AgentStatus.ARCHIVED:
        raise HTTPException(
            409, "This receptionist is archived. Restore it before continuing."
        )
    return desk, agent


async def view(
    session: AsyncSession, desk: Receptionist, agent: Agent
) -> dict[str, Any]:
    rows = await session.scalars(
        select(OwnerQuestion)
        .where(
            OwnerQuestion.tenant_id == desk.tenant_id,
            OwnerQuestion.agent_id == agent.id,
        )
        .order_by(OwnerQuestion.created_at)
    )
    return {
        "agent_id": agent.id,
        "business_name": agent.business_name,
        "language": agent.language,
        "facts": agent.facts,
        "version": agent.version,
        "state": desk.state,
        "greeting": languages.line(
            languages.INBOUND_GREETINGS,
            agent.language,
            business=agent.business_name or agent.name,
        ),
        "number": desk.number if desk.state in {"test_call", "live"} else None,
        "questions": [{"id": q.id, "question": q.question} for q in rows],
    }


@router.get("")
async def read(
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
):
    tid = await resolve_tenant(session, actor, None)
    if not await session.get(Receptionist, tid):
        return {"state": "new", "version": 0}
    return await view(session, *await current(session, tid))


@router.post("/preview")
async def preview(
    body: Source,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
):
    """No model, billable voice service, or write. Every suggestion can be removed."""
    start = time.monotonic()
    tid = await resolve_tenant(session, actor, None)
    signup = await business_setup.get(session, tid)
    details = signup.details if signup and signup.details else {}
    name = body.business_name.strip() or details.get("business_name", "")
    words = body.description.strip()
    url = body.website.strip()
    if not words and not url and not details.get("what_you_sell"):
        raise HTTPException(422, "Enter a website or describe your services.")
    hints: list[dict[str, str]] = []
    warnings: list[str] = []

    def suggest(label: str, value: str | None, source: str) -> None:
        if not isinstance(value, str) or not value.strip() or len(hints) >= 50:
            return
        value = " ".join(value.split())
        if (
            unsafe(value)
            or unsafe(label)
            or not label.strip()
            or len(value) > 600
            or len(label) > 220
        ):
            warnings.append(
                "An entry needs a shorter, public answer. Please add it manually."
            )
            return
        for h in hints:
            if intent(h["label"]) == intent(label):
                if h["value"].casefold() == value.casefold():
                    return
                warnings.append(f"Different answers for {label}. Keep the correct one.")
        hints.append({"label": label.strip(), "value": value, "source": source})

    for label, field in (
        ("Services", "what_you_sell"),
        ("Opening hours", "opening_hours"),
        ("Location", "cities"),
    ):
        suggest(label, details.get(field), "Business profile")
    if words:
        services = []
        for part in re.split(r"[\n;]+|(?<=[.?!।])\s+", words):
            label, sep, value = part.partition(":")
            if sep and not label[-1:].isdigit() and len(label) <= 100:
                if label.strip().casefold() in {
                    "business name",
                    "name",
                    "company name",
                }:
                    name = name or value.strip()
                else:
                    suggest(label, value, "Your description")
            elif re.search(r"(?i)\b(open|closed|hours|timings)\b", part):
                suggest("Opening hours", part, "Your description")
            elif re.search(
                r"(?i)\b(?:consultation fee|fees?|price|charges?)\b|₹", part
            ):
                fee = re.match(
                    r"(?i)^\s*(.{0,50}?\b(?:fees?|price|charges?))\s+(?:is\s+)?(.+)",
                    part,
                )
                suggest(
                    fee[1] if fee else "Pricing",
                    fee[2] if fee else part,
                    "Your description",
                )
            elif re.match(
                r"(?i)^\s*(?:located at|our address is|we are located|find us at)\b",
                part,
            ):
                suggest("Address", part, "Your description")
            elif re.match(
                r"(?i)^\s*(?:please |i want |i need |take appointments|book appointments|collect leads|answer calls)",
                part,
            ):
                warnings.append(
                    "This receptionist answers questions. Booking and other actions need a connected service."
                )
            elif part.strip():
                services.append(part.strip())
        if services:
            suggest("Services", " ".join(services), "Your description")
        if not name:
            match = re.search(
                r"(?i)(?:we are(?! located)|called|name is|welcome to)\s+([^.,;\n]{2,100})",
                words,
            )
            name = match.group(1) if match else ""
    if url:
        if "://" not in url:
            url = "https://" + url
        try:
            async with asyncio.timeout(6):
                profile = (
                    await onboarding_engine.ingest_website_and_compile_agent(url)
                ).business_profile
        except (ValueError, httpx.HTTPError, TimeoutError):
            if not hints:
                raise HTTPException(
                    422,
                    "We couldn’t read this public page. Check the URL or type your services.",
                )
            warnings.append("Website unavailable. Only the supplied details are shown.")
        else:
            if name and name.casefold() != profile.business_name.casefold():
                warnings.append(
                    "The website uses another business name. Check it before approval."
                )
            name = name or profile.business_name
            suggest(
                "Services",
                profile.description
                or ", ".join(
                    row.get("name", "") for row in profile.products_or_services[:12]
                ),
                "Website",
            )
            suggest("Opening hours", profile.opening_hours, "Website")
            suggest("Address", profile.address, "Website")
            suggest("Contact", profile.primary_phone, "Website")
            for faq in profile.faqs:
                suggest(faq["question"], faq["answer"], "Website FAQ")
    if hospital_desk(name, words, url, *(h["label"] + " " + h["value"] for h in hints)):
        kept = [h for h in hints if not clinical_claim(h["label"], h["value"])]
        if len(kept) != len(hints):
            warnings.append(_HOSPITAL_WARNING)
        hints = kept
    missing = []
    if not name or unsafe(name):
        name = ""
        missing.append("What business name should callers hear?")
    if not hints:
        missing.append("What do you offer?")
    if not any(intent(h["label"]) == "hours" for h in hints):
        missing.append("What are your opening hours? You can leave this unanswered.")
    return {
        "business_name": name[:120],
        "language": body.language,
        "facts": hints,
        "questions": missing,
        "warnings": list(dict.fromkeys(warnings)),
        "elapsed_ms": round((time.monotonic() - start) * 1000),
    }


async def save(session: AsyncSession, agent: Agent, by: str, note: str) -> None:
    # Every input used by this desk has been explicitly reviewed. No generated or
    # unreviewed website prose is copied to the live knowledge base.
    number = await versions.next_number(session, agent)
    checks = await versions.check(
        session, agent, versions.snapshot(agent), try_call=False
    )
    if not versions.passed(checks):
        raise HTTPException(422, {"message": "Review the answers", "checks": checks})
    versions.add(
        session,
        agent,
        number=number,
        config=versions.snapshot(agent),
        source="edit",
        note=note,
        by=by,
        applied=True,
    )
    agent.version = number
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "Another change was saved. Refresh and try again.")


@router.post("/approve")
async def approve(
    body: Review,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
):
    tid = await resolve_tenant(session, actor, None)
    name = " ".join(body.business_name.split())
    try:
        language = languages.normalize(body.language)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    labels = {intent(f.label) for f in body.facts}
    if not name or unsafe(name) or "" in labels or len(labels) != len(body.facts):
        raise HTTPException(
            422, "Check the name and keep just one answer per question."
        )
    if hospital_desk(name, *(f"{f.label} {f.value}" for f in body.facts)) and any(
        clinical_claim(f.label, f.value) for f in body.facts
    ):
        raise HTTPException(422, _HOSPITAL_WARNING)
    if body.version:
        desk, agent = await current(session, tid, lock=True)
        if agent.version != body.version:
            raise HTTPException(
                409, "Answers changed. Refresh and review the new version."
            )
        await versions.ensure_baseline(session, agent)
    else:
        if await session.get(Receptionist, tid):
            raise HTTPException(
                409, "A receptionist already exists. Refresh to edit it."
            )
        await _check_agent_limit(session, tid)
        agent = Agent(
            tenant_id=tid,
            version=0,
            direction="inbound",
            created_by=str(actor.id),
            name="Receptionist",
            status=AgentStatus.DRAFT,
            template="receptionist",
            instructions="Read only owner-approved answers. Refer all other questions to the owner.",
            voice_settings={"approved_answers_only": True},
            dialect_mode="off",
        )
        session.add(agent)
        await session.flush()
        desk = Receptionist(tenant_id=tid, agent_id=agent.id)
        session.add(desk)
    pending = await session.scalars(
        select(OwnerQuestion).where(
            OwnerQuestion.tenant_id == tid,
            OwnerQuestion.agent_id == agent.id,
            OwnerQuestion.normalized.in_(labels),
        )
    )
    for resolved in pending:
        await session.delete(resolved)
    agent.business_name = name
    agent.language = language
    agent.facts = [f.model_dump() for f in body.facts]
    await save(session, agent, str(actor.id), "Owner approved public answers")
    return await view(session, desk, agent)


@router.post("/try")
async def try_desk(
    body: Question,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
):
    tid = await resolve_tenant(session, actor, None)
    desk, agent = await current(session, tid)
    reply, unknown = answer(body.text, agent.facts, agent.language)
    if unknown:
        await ask(session, agent, body.text)
        await session.commit()
    return {
        "reply": reply,
        "needs_answer": unknown,
        "desk": await view(session, desk, agent),
    }


@router.post("/questions/{question_id}")
async def resolve(
    question_id: str,
    body: Resolution,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
):
    tid = await resolve_tenant(session, actor, None)
    desk, agent = await current(session, tid, lock=True)
    q = await session.get(OwnerQuestion, question_id)
    if not q or q.agent_id != agent.id or q.tenant_id != tid:
        raise HTTPException(404, "Question not found.")
    if agent.version != body.version:
        raise HTTPException(409, "Refresh to see the latest answers.")
    try:
        fact = Fact(label=q.question, value=body.answer)
    except ValueError:
        raise HTTPException(422, "Enter a public answer without personal identifiers.")
    if len(agent.facts) >= 80 and q.normalized not in {
        intent(f["label"]) for f in agent.facts
    }:
        raise HTTPException(409, "Edit your existing answers before adding more.")
    agent.facts = [f for f in agent.facts if intent(f["label"]) != q.normalized] + [
        fact.model_dump()
    ]
    await session.delete(q)
    await save(session, agent, str(actor.id), "Answered an owner question")
    return await view(session, desk, agent)


@router.post("/activate")
async def activate(
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
):
    """Put the approved desk on the business's own number, once that is ready."""
    tid = await resolve_tenant(session, actor, None)
    desk, agent = await current(session, tid, lock=True)
    await require_tenant_plan(session, tid)
    if not (agent.voice_settings or {}).get("approved_answers_only") or agent.direction != "inbound":
        raise HTTPException(409, "Review this inbound receptionist before activation.")
    checks = await versions.check(session, agent, versions.snapshot(agent), try_call=False)
    if not versions.passed(checks):
        raise HTTPException(422, "Review the answers before activation.")
    number = await own_number(session, tid)
    if number is None:
        row = await phone_number.get(session, tid)
        tenant = await TenantService(session).get(tid)
        raise HTTPException(409, phone_number.view(row, tenant)["message"])
    if await session.scalar(
        select(PhoneLine.id).where(PhoneLine.forward_to_number == number, PhoneLine.deleted_at.is_(None))
    ):
        raise HTTPException(409, "Your number already answers a line with another agent. Delete that line first.")
    agent.status = AgentStatus.LIVE
    agent.published_at = agent.published_at or utcnow_naive()
    await versions.mark_live(session, agent)
    desk.number = number
    desk.activated_at = desk.activated_at or utcnow_naive()
    desk.state = "live" if desk.answered_at else "test_call"
    await session.commit()
    return await view(session, desk, agent)
