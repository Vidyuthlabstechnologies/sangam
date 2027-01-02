"""Onboarding, business profile, tool connections and account-deletion endpoints.

Security model (multitenant):
  * Every tenant-scoped route needs a logged-in actor AND ownership of the tenant
    (tenant_id == own actor id, or a business whose owner_actor_id is the caller).
    Unknown or foreign tenants answer 404 so ids cannot be probed.
  * There is no billing. Call usage is counted from webhooks only (see
    api/agent_callbacks.py and api/voice_agents.py), never from a public route.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.core import composio_router
from app.core.account_deletion import purge_actor_personal_data, purge_tenant_records
from app.core import legal_content
from app.core.plan_access import PLAN_NEEDED, plan_is_approved
from app.core.tenants import TenantService
from app.core.onboarding_engine import (
    BUSINESS_TAXONOMY,
    SUPPORTED_INDIAN_LANGUAGES,
    SUPPORTED_MASCOTS,
    VERTICAL_PACKS,
    generate_sim_forwarding_codes,
    generate_viral_marketing_kit,
    ingest_image_or_document_ocr,
    ingest_voice_or_text_narration,
    ingest_website_and_compile_agent,
)
from app.core.sarvam import SarvamAI
from app.db.session import get_session
from app.models.actor import Actor
from app.models.sangamitra_release import (
    AccountDeletionAuditModel,
    AiSafetyReportModel,
    TenantAgentProfile,
)

router = APIRouter(prefix="/onboarding", tags=["onboarding"])

_TENANT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,62}$")


# --------------------------------------------------------------------- helpers
def _is_admin(actor: Actor) -> bool:
    return any(getattr(r, "value", r) == "admin" for r in (actor.roles or []))


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


async def resolve_tenant(
    session: AsyncSession, actor: Actor, tenant_id: Optional[str], *, create: bool = False
) -> str:
    """Return the tenant id the caller may act on, or raise. Foreign tenants look like missing ones."""
    own = str(actor.id)
    tid = (tenant_id or own).strip().lower()
    if tid == own:
        return tid
    if _looks_like_uuid(tid) or not _TENANT_RE.match(tid):
        raise HTTPException(status_code=404, detail="Business not found")
    tenant = await TenantService(session).get(tid)
    if tenant is None:
        # Only an admin may name a business that does not exist yet. Anyone
        # else could otherwise squat a future business's id and pre-attach
        # tool connections that would then act on that business's callers.
        if create and _is_admin(actor):
            return tid
        raise HTTPException(status_code=404, detail="Business not found")
    if tenant.owner_actor_id == actor.id or _is_admin(actor):
        return tid
    raise HTTPException(status_code=404, detail="Business not found")


async def owned_tenant_ids(session: AsyncSession, actor: Actor) -> set[str]:
    """Tenant ids this actor may read. Admins are handled by the caller."""
    from app.models.sangamitra_release import TenantWalletModel

    ids = {str(actor.id)}
    rows = await session.execute(
        select(TenantWalletModel.tenant_id).where(TenantWalletModel.owner_actor_id == actor.id)
    )
    ids.update(rows.scalars().all())
    return ids


# -------------------------------------------------------------------- requests
class IngestUrlRequest(BaseModel):
    url: str = Field(..., max_length=500, description="Business website, Google Maps, or catalog link to ingest")
    languages: List[str] = Field(default=["kn-IN", "ml-IN", "te-IN"], max_length=22)
    mascot_id: Optional[str] = "v1"
    category_id: Optional[str] = None


class IngestVoiceNarrationRequest(BaseModel):
    narration: Optional[str] = Field(default=None, max_length=5000)
    transcript: Optional[str] = Field(default=None, max_length=5000)
    business_name_hint: Optional[str] = Field(default=None, max_length=200)
    primary_phone: Optional[str] = Field(default=None, max_length=20)
    language_code: Optional[str] = Field(default=None, max_length=16)
    languages: List[str] = Field(default=["kn-IN", "te-IN", "ml-IN", "hi-IN"], max_length=22)
    mascot_id: Optional[str] = "v1"
    category_id: Optional[str] = None


class IngestImageOcrRequest(BaseModel):
    extracted_text: str = Field(..., max_length=20000, description="OCR text from shop board, menu, brochure or card")
    filename: str = Field(default="shop_board.jpg", max_length=200)
    languages: List[str] = Field(default=["kn-IN", "hi-IN", "en-IN"], max_length=22)
    mascot_id: Optional[str] = "v1"
    category_id: Optional[str] = None


class PreviewTurnRequest(BaseModel):
    caller_utterance: str = Field(..., max_length=1000)
    caller_language: str = "kn-IN"
    synthesize_audio: bool = False


class ComposioConnectRequest(BaseModel):
    tenant_id: Optional[str] = None
    app_name: Optional[str] = None
    toolkit: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    target_config: Optional[Dict[str, Any]] = None


class ComposioExecuteRequest(BaseModel):
    tenant_id: Optional[str] = None
    caller_name: str = Field(..., max_length=200)
    caller_phone: str = Field(..., max_length=20)
    requirement_summary: str = Field(..., max_length=1000)
    language: str = "kn-IN"
    preferred_time: Optional[str] = Field(default=None, max_length=200)


class ReportAiOutputRequest(BaseModel):
    tenant_id: Optional[str] = None
    call_id: str = Field(..., max_length=64)
    utterance_flagged: Optional[str] = Field(default=None, max_length=2000)
    transcript_snippet: Optional[str] = Field(default=None, max_length=2000)
    reason: str = Field(default="inaccurate_or_inappropriate", max_length=120)


class SimForwardingBodyRequest(BaseModel):
    virtual_did: str = Field(default="+918064270314", max_length=20)
    carrier: str = "jio"


class SimulateTurnRequest(BaseModel):
    url: str = Field(default="https://abhishek-industries.pages.dev/", max_length=500)
    languages: List[str] = ["kn-IN", "ml-IN", "te-IN"]
    caller_language: str = "kn-IN"
    caller_utterance: str = Field(..., max_length=1000)
    synthesize_audio: bool = False


# ---------------------------------------------------------------- public routes
@router.get("/categories", response_model=Dict[str, Any])
async def list_onboarding_categories() -> Dict[str, Any]:
    """Pre-wired business categories, vertical packs, mascots, languages and plans. Public."""
    return {
        "supported_languages": SUPPORTED_INDIAN_LANGUAGES,
        "mascots": SUPPORTED_MASCOTS,
        "categories": BUSINESS_TAXONOMY,
        "vertical_packs": VERTICAL_PACKS,
    }


@router.get("/vertical-packs", response_model=Dict[str, Any])
async def list_vertical_packs() -> Dict[str, Any]:
    return {"count": len(VERTICAL_PACKS), "vertical_packs": VERTICAL_PACKS}


@router.get("/sim-forwarding-codes", response_model=Dict[str, Any])
async def get_sim_forwarding_codes(
    virtual_number: str = Query(default="+918064270314", max_length=20),
) -> Dict[str, Any]:
    """Carrier-ready USSD call-forwarding codes for Jio, Airtel, Vi and BSNL."""
    return generate_sim_forwarding_codes(virtual_number=virtual_number)


@router.post("/sim-forwarding-codes", response_model=Dict[str, Any])
async def post_sim_forwarding_codes(req: SimForwardingBodyRequest) -> Dict[str, Any]:
    return generate_sim_forwarding_codes(virtual_number=req.virtual_did)


@router.get("/privacy-policy", response_class=HTMLResponse)
async def privacy_policy_page() -> str:
    """Old URL kept for builds that still link to it; same page as /legal/privacy."""
    return legal_content.privacy_policy_html()


def _serialize_agent_profile(row: TenantAgentProfile) -> Dict[str, Any]:
    return {
        "tenant_id": row.tenant_id,
        "business_name": row.business_name,
        "source_url": row.source_url,
        "category_id": row.category_id,
        "subcategory": row.subcategory,
        "vertical_pack_id": row.vertical_pack_id,
        "mascot_id": row.mascot_id,
        "assigned_did": row.assigned_did,
        "primary_language": row.primary_language,
        "supported_languages": row.supported_languages or [],
        "system_prompt": row.system_prompt,
        "knowledge_base_markdown": row.knowledge_base_markdown,
        "status": row.status,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def persist_compiled_agent(
    session: AsyncSession,
    actor: Actor,
    spec: Any,
    *,
    mascot_id: Optional[str] = None,
    vertical_pack_id: Optional[str] = None,
) -> TenantAgentProfile:
    """Save the compiled agent on the caller's business so a later visit can reload it."""
    from app.core.tenants import MASCOTS

    tid = str(actor.id)
    profile = spec.business_profile
    tenant = await TenantService(session).get_or_create(
        tid,
        owner_actor_id=actor.id,
        business_name=profile.business_name,
        mascot_id=mascot_id,
        primary_language=(spec.languages[0] if spec.languages else None),
    )
    tenant.business_name = (profile.business_name or tenant.business_name)[:200]
    if mascot_id in MASCOTS:
        tenant.mascot_id = mascot_id
    if spec.languages:
        tenant.primary_language = spec.languages[0]

    row = (
        await session.execute(select(TenantAgentProfile).where(TenantAgentProfile.tenant_id == tid))
    ).scalar_one_or_none()
    if row is None:
        row = TenantAgentProfile(tenant_id=tid, business_name=tenant.business_name, system_prompt="")
        session.add(row)

    row.business_name = tenant.business_name
    row.source_url = profile.source_url
    row.category_id = profile.category_id or row.category_id
    row.subcategory = profile.subcategory or row.subcategory
    row.vertical_pack_id = vertical_pack_id
    row.mascot_id = tenant.mascot_id
    row.assigned_did = tenant.assigned_did
    row.primary_language = tenant.primary_language
    row.supported_languages = list(spec.languages or [])
    row.system_prompt = spec.system_prompt
    row.knowledge_base_markdown = spec.knowledge_base_markdown
    row.custom_code_mixed_words = list(profile.custom_code_mixed_words or [])
    row.status = "READY"
    await session.commit()
    await session.refresh(row)
    return row


def _compiled_payload(spec: Any, saved: Optional[TenantAgentProfile] = None) -> Dict[str, Any]:
    data = asdict(spec)
    data["business_name"] = spec.business_profile.business_name
    data["saved"] = True
    data["agent_status"] = saved.status if saved is not None else "READY"
    data["greeting"] = spec.first_message_multilingual
    return data


# ----------------------------------------------------- authenticated ingestion
@router.post("/ingest-url", response_model=Dict[str, Any])
async def ingest_business_url(
    req: IngestUrlRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> Dict[str, Any]:
    """Scrape a business URL (SSRF and brand-impersonation guarded) and compile a voice-agent spec."""
    try:
        spec = await ingest_website_and_compile_agent(
            url=req.url,
            languages=req.languages,
            category_id=req.category_id,
            vertical_pack_id=req.category_id,
        )
        saved = await persist_compiled_agent(
            session, actor, spec, mascot_id=req.mascot_id, vertical_pack_id=req.category_id
        )
        return _compiled_payload(spec, saved)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Could not read that URL. Check the link and try again.")


@router.post("/ingest-voice", response_model=Dict[str, Any])
async def ingest_spoken_narration(
    req: IngestVoiceNarrationRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> Dict[str, Any]:
    text = (req.narration or req.transcript or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Either narration or transcript is required")
    langs = [req.language_code] + req.languages if req.language_code else req.languages
    spec = ingest_voice_or_text_narration(
        narration=text,
        business_name_hint=req.business_name_hint,
        primary_phone=req.primary_phone,
        languages=langs,
        category_id=req.category_id,
        vertical_pack_id=req.category_id,
    )
    saved = await persist_compiled_agent(
        session, actor, spec, mascot_id=req.mascot_id, vertical_pack_id=req.category_id
    )
    return _compiled_payload(spec, saved)


@router.post("/ingest-image", response_model=Dict[str, Any])
async def ingest_shop_board_or_brochure_ocr(
    req: IngestImageOcrRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> Dict[str, Any]:
    spec = ingest_image_or_document_ocr(
        extracted_text=req.extracted_text,
        filename=req.filename,
        languages=req.languages,
        category_id=req.category_id,
        vertical_pack_id=req.category_id,
    )
    saved = await persist_compiled_agent(
        session, actor, spec, mascot_id=req.mascot_id, vertical_pack_id=req.category_id
    )
    data = _compiled_payload(spec, saved)
    data["business_name"] = spec.business_profile.business_name
    return data


@router.get("/agent/me", response_model=Dict[str, Any])
async def get_my_compiled_agent(
    session: AsyncSession = Depends(get_session), actor: Actor = Depends(get_current_actor)
) -> Dict[str, Any]:
    """The agent compiled from the owner's last website, description, or shop-board text."""
    tid = str(actor.id)
    row = (
        await session.execute(select(TenantAgentProfile).where(TenantAgentProfile.tenant_id == tid))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="No agent compiled yet")
    return _serialize_agent_profile(row)


@router.post("/preview-turn", response_model=Dict[str, Any])
async def preview_saved_agent_turn(
    req: PreviewTurnRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Try one caller line against the saved agent. Does not re-scrape the website."""
    tid = str(actor.id)
    row = (
        await session.execute(select(TenantAgentProfile).where(TenantAgentProfile.tenant_id == tid))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="No agent compiled yet")
    sarvam = SarvamAI()
    messages = [
        {"role": "system", "content": (row.system_prompt or "") + "\n\n" + (row.knowledge_base_markdown or "")},
        {"role": "user", "content": req.caller_utterance},
    ]
    llm_resp = await sarvam.llm_complete(
        messages=messages, model="sarvam-105b-conversations", temperature=0.35, max_tokens=320
    )
    reply_text = (llm_resp.content or "").strip()
    audio_b64: Optional[str] = None
    if req.synthesize_audio:
        tts_resp = await sarvam.text_to_speech(
            text=reply_text[:450], target_language_code=req.caller_language, speaker="priya"
        )
        audio_b64 = tts_resp.audio_base64
    return {
        "agent_name": f"{row.business_name} Multilingual Desk",
        "caller_language": req.caller_language,
        "caller_utterance": req.caller_utterance,
        "agent_reply": reply_text,
        "llm_model": llm_resp.model,
        "audio_synthesized": bool(audio_b64),
        "audio_base64_preview": (audio_b64[:80] + "...") if audio_b64 else None,
    }


@router.post("/simulate-turn", response_model=Dict[str, Any])
async def simulate_multilingual_agent_turn(
    req: SimulateTurnRequest,
    actor: Actor = Depends(get_current_actor),
    session: AsyncSession = Depends(get_session),
) -> Dict[str, Any]:
    """Test a compiled agent on one caller line. Calls paid Sarvam APIs: a login and an approved plan."""
    from app.api.plan_access import actor_has_plan  # it imports this module

    if not await actor_has_plan(session, actor):
        raise HTTPException(status_code=403, detail=PLAN_NEEDED)
    try:
        spec = await ingest_website_and_compile_agent(url=req.url, languages=req.languages)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    sarvam = SarvamAI()
    messages = [
        {"role": "system", "content": spec.system_prompt + "\n\n" + spec.knowledge_base_markdown},
        {"role": "user", "content": req.caller_utterance},
    ]
    llm_resp = await sarvam.llm_complete(
        messages=messages, model="sarvam-105b-conversations", temperature=0.35, max_tokens=320
    )
    reply_text = llm_resp.content.strip()
    audio_b64: Optional[str] = None
    if req.synthesize_audio:
        tts_resp = await sarvam.text_to_speech(
            text=reply_text[:450], target_language_code=req.caller_language, speaker="priya"
        )
        audio_b64 = tts_resp.audio_base64
    return {
        "agent_name": spec.agent_name,
        "caller_language": req.caller_language,
        "caller_utterance": req.caller_utterance,
        "agent_reply": reply_text,
        "llm_model": llm_resp.model,
        "audio_synthesized": bool(audio_b64),
        "audio_base64_preview": (audio_b64[:80] + "...") if audio_b64 else None,
    }


# ------------------------------------------------------------ business profile
# /wallet/* are the old paths; installed app builds still call /wallet/me.
@router.get("/business/me", response_model=Dict[str, Any])
@router.get("/wallet/me", response_model=Dict[str, Any], include_in_schema=False)
async def get_my_business(
    session: AsyncSession = Depends(get_session), actor: Actor = Depends(get_current_actor)
) -> Dict[str, Any]:
    tenant = await TenantService(session).get_or_create(str(actor.id), owner_actor_id=actor.id, business_name=actor.name)
    out = TenantService.serialize(tenant)
    # Report the recorded plan independently of development bypasses and provider KYC.
    out["plan_id"] = tenant.plan_id
    out["plan_status"] = "active" if plan_is_approved(tenant) else ("expired" if tenant.plan_id else "none")
    await session.commit()
    return out


class BusinessProfileIn(BaseModel):
    business_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    gstin: Optional[str] = Field(default=None, max_length=15)
    primary_language: Optional[str] = Field(default=None, max_length=16)
    dlt_entity_id: Optional[str] = Field(default=None, max_length=64)
    caller_id: Optional[str] = Field(default=None, max_length=20)
    retention_days: Optional[int] = Field(default=None, ge=7, le=730)
    # Keep redacted transcripts of dialect-matched calls for training regional models.
    dialect_training_opt_in: Optional[bool] = None

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        v = v.strip().upper()
        if not _GSTIN.match(v):
            raise ValueError("GSTIN must be 15 characters, such as 29ABCDE1234F1Z5")
        return v

    @field_validator("dlt_entity_id")
    @classmethod
    def _dlt(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        v = v.strip()
        if not re.fullmatch(r"\d{12,19}", v):
            raise ValueError("DLT principal entity id is the 12 to 19 digit number from your DLT portal")
        return v

    @field_validator("caller_id")
    @classmethod
    def _caller(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        digits = re.sub(r"[\s\-+]", "", v)
        if digits.startswith("91") and len(digits) > 10:
            digits = digits[2:]
        if not re.fullmatch(r"(140|1600|1601)\d{4,7}", digits):
            raise ValueError("Caller id must be a TRAI-assigned 140, 1600 or 1601 series number")
        return digits

    @field_validator("primary_language")
    @classmethod
    def _lang(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not re.fullmatch(r"[a-z]{2}-IN", v):
            raise ValueError("primary_language looks like kn-IN or hi-IN")
        return v


_GSTIN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


@router.patch("/business/me", response_model=Dict[str, Any])
async def update_my_business(
    body: BusinessProfileIn,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Edit the business profile: name, GSTIN, language, TRAI calling ids, retention."""
    tenant = await TenantService(session).get_or_create(
        str(actor.id), owner_actor_id=actor.id, business_name=actor.name, lock=True
    )
    for field in body.model_fields_set:
        value = getattr(body, field)
        if field == "business_name":
            value = (value or "").strip() or tenant.business_name
        if field == "dialect_training_opt_in":
            value = bool(value)
        setattr(tenant, field, value)
    out = TenantService.serialize(tenant)
    await session.commit()
    return out


@router.get("/business/{tenant_id}", response_model=Dict[str, Any])
@router.get("/wallet/{tenant_id}", response_model=Dict[str, Any], include_in_schema=False)
async def get_business(
    tenant_id: str, session: AsyncSession = Depends(get_session), actor: Actor = Depends(get_current_actor)
) -> Dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    tenant = await TenantService(session).get_or_create(tid, owner_actor_id=actor.id if tid == str(actor.id) else None)
    out = TenantService.serialize(tenant)
    await session.commit()
    return out


# --------------------------------------------------------------- tool connections
@router.get("/composio/tools", response_model=Dict[str, Any])
async def get_composio_tools_query(
    user_id: Optional[str] = Query(default=None, max_length=64),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    tid = await resolve_tenant(session, actor, user_id)
    return await composio_router.list_catalog_and_connections(session, tid)


@router.get("/composio/{tenant_id}", response_model=Dict[str, Any])
async def get_composio_tools(
    tenant_id: str, session: AsyncSession = Depends(get_session), actor: Actor = Depends(get_current_actor)
) -> Dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    return await composio_router.list_catalog_and_connections(session, tid)


@router.post("/composio/connect", response_model=Dict[str, Any])
async def connect_composio_tool(
    req: ComposioConnectRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Records a tool connection. SIMULATED until a real Composio account is configured."""
    tid = await resolve_tenant(session, actor, req.tenant_id, create=True)
    app_key = req.app_name or req.toolkit or "WHATSAPP"
    try:
        out = await composio_router.connect_tool(session, tid, app_key, req.metadata or req.target_config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await session.commit()
    return out


@router.delete("/composio/connect/{tenant_id}/{app_name}", response_model=Dict[str, Any])
async def disconnect_composio_tool(
    tenant_id: str,
    app_name: str,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    out = await composio_router.disconnect_tool(session, tid, app_name)
    await session.commit()
    return out


@router.post("/composio/execute", response_model=Dict[str, Any])
async def execute_composio_post_call(
    req: ComposioExecuteRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    tid = await resolve_tenant(session, actor, req.tenant_id)
    runs = await composio_router.execute_post_call_chain(
        session,
        tenant_id=tid,
        caller_name=req.caller_name,
        caller_phone=req.caller_phone,
        requirement_summary=req.requirement_summary,
        language=req.language,
        preferred_time=req.preferred_time,
    )
    await session.commit()
    return {"tenant_id": tid, "live": composio_router.LIVE, "executed_count": len(runs), "executions": runs}


@router.get("/viral-kit/{tenant_id}", response_model=Dict[str, Any])
async def get_tenant_viral_marketing_kit(
    tenant_id: str, session: AsyncSession = Depends(get_session), actor: Actor = Depends(get_current_actor)
) -> Dict[str, Any]:
    tid = await resolve_tenant(session, actor, tenant_id)
    tenant = await TenantService(session).get_or_create(tid, owner_actor_id=actor.id if tid == str(actor.id) else None)
    await session.commit()
    return generate_viral_marketing_kit(
        tenant_id=tid,
        business_name=tenant.business_name,
        assigned_did=tenant.assigned_did or "your Sangamitra number",
        mascot_id=tenant.mascot_id,
        referral_code=tenant.referral_code,
    )


# -------------------------------------------------------------------- compliance
@router.post("/report-ai-output", status_code=201, response_model=Dict[str, Any])
@router.post("/compliance/report-ai-output", status_code=201, response_model=Dict[str, Any])
async def report_ai_output(
    req: ReportAiOutputRequest,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Dict[str, Any]:
    """Google Play Generative AI policy: let users flag an inaccurate or offensive AI response."""
    tid = await resolve_tenant(session, actor, req.tenant_id)
    row = AiSafetyReportModel(
        report_id=f"rep_{uuid.uuid4().hex[:12]}",
        tenant_id=tid,
        call_id=req.call_id,
        utterance_flagged=req.utterance_flagged or req.transcript_snippet or "Flagged via Android app",
        reason=req.reason,
    )
    session.add(row)
    await session.commit()
    return {
        "report_id": row.report_id,
        "tenant_id": tid,
        "call_id": row.call_id,
        "reason": row.reason,
        "status": row.status,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


@router.delete("/delete-account/{tenant_id}", response_model=Dict[str, Any])
@router.delete("/compliance/account/{tenant_id}", response_model=Dict[str, Any])
async def delete_tenant_account_and_data(
    tenant_id: str, session: AsyncSession = Depends(get_session), actor: Actor = Depends(get_current_actor)
) -> Dict[str, Any]:
    """Account and data deletion (DPDP Act 2023). Old GST ledger rows from paid plans stay, anonymised."""
    tid = await resolve_tenant(session, actor, tenant_id)
    tenant = await TenantService(session).get(tid)
    # An admin removing someone else's business must not delete the admin's
    # own login. The caller's account goes only when it is their own business.
    owns = tid == str(actor.id) or (tenant is not None and tenant.owner_actor_id == actor.id)
    deleted = await TenantService(session).delete(tid)
    deleted.extend(await purge_tenant_records(session, tid))
    if tid == str(actor.id):
        # Deleting the account deletes every business it owns, not just the personal one.
        for other in sorted(await owned_tenant_ids(session, actor) - {tid}):
            for item in await TenantService(session).delete(other) + await purge_tenant_records(session, other):
                if item not in deleted:
                    deleted.append(item)
    if owns:
        for item in await purge_actor_personal_data(session, actor, tid):
            if item not in deleted:
                deleted.append(item)
    profile = (
        await session.execute(select(TenantAgentProfile).where(TenantAgentProfile.tenant_id == tid))
    ).scalar_one_or_none()
    if profile is not None:
        await session.delete(profile)
        deleted.append("agent_profile")
    session.add(AccountDeletionAuditModel(tenant_id=tid, status="DELETED", deleted_items_json=deleted))
    await session.commit()
    return {
        "tenant_id": tid,
        "status": "DELETED",
        "deleted_items": deleted,
        "retained": ["gst_ledger_entries_anonymised"],
        "deleted_at": datetime.now(timezone.utc).isoformat(),
    }
