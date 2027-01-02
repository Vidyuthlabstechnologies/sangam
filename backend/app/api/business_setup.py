"""Signup: type the business's details, or upload or scan a document that fills them.

  GET  /onboarding/setup       what we have, what is missing, and warnings
  PUT  /onboarding/setup       save details, registration and handover choices
  POST /onboarding/documents   read a PDF or photo into the blanks; the file is not kept

Who gets a call in an emergency is chosen here. The agent forwards emergencies
and takes a message for everything else (app/core/business_setup.py).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.core import business_setup as setup
from app.core.campaign_engine import normalize_phone
from app.core.tenants import TenantService
from app.db.session import get_session
from app.models.actor import Actor
from app.models.sangamitra_release import utcnow_naive

router = APIRouter(prefix="/onboarding", tags=["onboarding"])
logger = logging.getLogger("sangam.onboarding")


class Details(BaseModel):
    business_name: str | None = Field(None, max_length=120)
    what_you_sell: str | None = Field(None, max_length=1000)
    who_buys: str | None = Field(None, max_length=500)
    cities: str | None = Field(None, max_length=300)
    goal: Literal["visit", "order", "callback", "details"] | None = None
    price_policy: str | None = Field(None, max_length=500)
    opening_hours: str | None = Field(None, max_length=200)
    website: str | None = Field(None, max_length=300)
    languages: list[str] | None = Field(None, max_length=11)


class Legal(BaseModel):
    business_type: Literal["individual", "proprietor", "company"] | None = None
    legal_name: str | None = Field(None, max_length=200)
    gstin: str | None = Field(None, max_length=15)
    udyam: str | None = Field(None, max_length=24)
    cin: str | None = Field(None, max_length=21)
    address: str | None = Field(None, max_length=300)

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        v = (v or "").strip().upper()
        if v and not setup.gstin_is_valid(v):
            raise ValueError("Check the GSTIN against your certificate")
        return v or None


class Person(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    phone: str = Field(..., max_length=20)
    handles: str = Field("", max_length=200)
    hours: str = Field("", max_length=100)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        number = normalize_phone(v)
        if not number or not re.fullmatch(r"\+91\d{10}", number):
            raise ValueError("Enter an Indian phone number, such as 9876543210")
        return number


class Handoff(BaseModel):
    forward_emergencies: bool = True
    # The first person gets emergency calls.
    people: list[Person] = Field(default_factory=list, max_length=10)
    emergency_examples: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("emergency_examples")
    @classmethod
    def _examples(cls, v: list[str]) -> list[str]:
        return [e.strip()[:200] for e in v if e.strip()]


class SetupIn(BaseModel):
    tenant_id: str | None = Field(None, max_length=100)
    details: Details | None = None
    legal: Legal | None = None
    handoff: Handoff | None = None


async def _sync_business(session: AsyncSession, actor: Actor, tenant_id: str, row: Any) -> None:
    """The business record carries the name and GSTIN the rest of the app reads."""
    tenant = await TenantService(session).get_or_create(
        tenant_id, owner_actor_id=actor.id if tenant_id == str(actor.id) else None, business_name=actor.name
    )
    if row.details.get("business_name"):
        tenant.business_name = row.details["business_name"]
    if row.legal.get("gstin"):
        tenant.gstin = row.legal["gstin"]


@router.get("/setup")
async def get_setup(
    tenant_id: str | None = None,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    return setup.out(await setup.get(session, tid))


@router.put("/setup")
async def save_setup(
    body: SetupIn,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Fields left out stay as they are; a field sent as null or empty is cleared."""
    tid = await resolve_tenant(session, actor, body.tenant_id)
    row = await setup.get_or_new(session, tid)
    for part, model in (("details", body.details), ("legal", body.legal)):
        if model is None:
            continue
        values = dict(getattr(row, part) or {})
        for key, value in model.model_dump(exclude_unset=True).items():
            if isinstance(value, str):
                value = value.strip()
            if value in (None, "", []):
                values.pop(key, None)
            else:
                values[key] = value
        setattr(row, part, values)
    if body.handoff is not None:
        if body.handoff.forward_emergencies and not body.handoff.people:
            raise HTTPException(status_code=422, detail="Add the person who should get emergency calls")
        row.handoff = body.handoff.model_dump()
    await _sync_business(session, actor, tid, row)
    if body.legal and "gstin" in body.legal.model_fields_set and not row.legal.get("gstin"):
        tenant = await TenantService(session).get(tid)
        if tenant is not None:
            tenant.gstin = None
    await session.commit()
    await session.refresh(row)
    return setup.out(row)


@router.post("/documents")
async def add_document(
    file: UploadFile = File(...),
    tenant_id: str | None = Form(None, max_length=100),
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read one document and fill what is still blank. No plan needed: this is signup."""
    tid = await resolve_tenant(session, actor, tenant_id)
    data = await file.read(setup.MAX_DOCUMENT_BYTES + 1)
    try:
        read = await setup.read_document(session, data, file.filename or "")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Document reading failed")
        raise HTTPException(
            status_code=502, detail="We could not read that document. Type the details instead."
        ) from exc
    row = await setup.get_or_new(session, tid)
    filled = setup.fill_empty(row, read["fields"])
    row.documents = [
        *(row.documents or []),
        {"kind": read["kind"], "read_at": utcnow_naive().isoformat(timespec="seconds"), "filled": filled},
    ][-setup.MAX_DOCUMENTS_KEPT:]
    await _sync_business(session, actor, tid, row)
    await session.commit()
    await session.refresh(row)
    return {"kind": read["kind"], "read": read["fields"], "filled": filled, "setup": setup.out(row)}
