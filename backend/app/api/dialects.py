"""Dialect matching: speak the way the person being called speaks.

  GET  /dialects                     packs and regions available
  GET  /dialects/agent-prompt        the block to paste into a Samvaad agent's prompt
  GET  /dialects/{id}                one pack in full
  POST /dialects/resolve             which dialect a call to this person would open in, and why
  POST /dialects/classify            which dialect some speech sounds like
  GET  /dialects/voices              every Bulbul voice mapped to the variants, with measurements
  POST /dialects/{id}/preview        hear the pack's opener in its mapped Bulbul voice
  GET  /dialects/stats               per dialect: calls, pickups, goals met, how often the prior was right
  GET  /dialects/corpus/stats        admin: opt-in training samples per dialect
  GET  /dialects/corpus/export.jsonl admin: those samples as chat-format JSONL for fine-tuning
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import _is_admin, resolve_tenant
from app.api.plan_access import require_actor_plan
from app.core.campaign_engine import normalize_language, normalize_phone
from app.core.dialects import get_pack, load_catalog, plan_call, prompt
from app.core.dialects.classifier import classify_text
from app.core.dialects.packs import load_voice_map
from app.core.dialects.tracking import learned_priors
from app.core.sarvam import TTS_SPEAKERS, SarvamAI
from app.core.tenants import TenantService
from app.db.session import get_session
from app.models.actor import Actor
from app.models.dialect import DialectCorpusSample, DialectObservation
from app.models.sangamitra_release import utcnow_naive

router = APIRouter(prefix="/dialects", tags=["dialects"])


def _pack_or_404(pack_id: str):
    pack = get_pack(pack_id)
    if pack is None:
        raise HTTPException(status_code=404, detail="Dialect not found")
    return pack


@router.get("")
async def list_dialects(current_actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
    catalog = load_catalog()
    return {
        "packs": [p.summary() for p in catalog.packs.values()],
        "regions": [
            {"id": r.id, "description": r.description, "areas": [loc.area for loc in r.localities]}
            for r in catalog.regions
        ],
    }


@router.get("/agent-prompt")
async def agent_prompt(current_actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
    """Paste ``block`` into the agent's prompt in the Samvaad dashboard, once per agent."""
    return {
        "block": prompt.AGENT_PROMPT_BLOCK,
        "variables": ["dialect_id", "dialect_name", "dialect_style", "dialect_options", "dialect_rules"],
        "agent_sets": {"caller_dialect": "the option id that best matches how the caller spoke, or unknown"},
    }


class ResolveIn(BaseModel):
    phone: str | None = Field(None, max_length=20)
    pincode: str | None = Field(None, max_length=10)
    address: str | None = Field(None, max_length=300)
    circle: str | None = Field(None, max_length=20)
    language: str | None = Field(None, max_length=20)
    name: str | None = Field(None, max_length=120)
    dialect: str = Field("auto", max_length=40)
    tenant_id: str | None = None


@router.post("/resolve")
async def resolve_dialect(
    body: ResolveIn,
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    """Dry run: what a call to this person would open with. Places no call."""
    tid = await resolve_tenant(session, current_actor, body.tenant_id)
    phone = normalize_phone(body.phone) if body.phone else None
    if body.phone and not phone:
        raise HTTPException(status_code=422, detail="phone not recognised")
    language = normalize_language(body.language) if body.language else None
    if body.language and not language:
        raise HTTPException(status_code=422, detail="language not recognised")
    learned = (await learned_priors(session, tid, [phone])).get(phone) if phone else None
    tenant = await TenantService(session).get(tid)
    plan = plan_call(
        mode=(body.dialect or "auto").strip().lower(),
        variables={k: v for k, v in {"pincode": body.pincode, "address": body.address, "circle": body.circle}.items() if v},
        phone=phone,
        contact_language=language,
        default_language="English",
        learned=learned,
        owner_opener=None,
        name=body.name,
        business=tenant.business_name if tenant else None,
    )
    if plan is None:
        return {"dialect": None, "reason": "No area, language or history to go on; the agent opens in its default."}
    return {
        **plan.choice.to_dict(),
        "opening_language": plan.language,
        "opener": plan.opener,
        "agent_variables": plan.agent_variables,
    }


class ClassifyIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=20_000)
    language: str | None = Field(None, max_length=20)


@router.post("/classify")
async def classify(body: ClassifyIn, current_actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
    """What the caller's words sound like. Free and deterministic: cue words and script."""
    return classify_text(body.text, normalize_language(body.language) if body.language else None).to_dict()


@router.get("/stats")
async def dialect_stats(
    tenant_id: str | None = Query(None),
    days: int = Query(30, ge=1, le=365),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    """Does matching the dialect help? Per opening dialect: calls, pickups, goals met, and accuracy."""
    tid = await resolve_tenant(session, current_actor, tenant_id)
    since = utcnow_naive() - timedelta(days=days)
    rows = (
        await session.execute(
            select(
                DialectObservation.prior_dialect,
                DialectObservation.detected_dialect,
                DialectObservation.status,
                DialectObservation.succeeded,
                DialectObservation.duration_seconds,
            ).where(
                DialectObservation.tenant_id == tid,
                DialectObservation.simulated.is_(False),
                DialectObservation.created_at >= since,
            )
        )
    ).all()
    by: dict[str, dict[str, Any]] = {}
    for prior, detected, status, succeeded, duration in rows:
        key = prior or "none"
        s = by.setdefault(key, {"calls": 0, "connected": 0, "goals_met": 0, "talk_seconds": 0.0,
                                "detected": 0, "prior_matched": 0})
        if status == "not_placed":
            continue
        s["calls"] += 1
        if status == "connected":
            s["connected"] += 1
            s["talk_seconds"] += float(duration or 0)
        if succeeded:
            s["goals_met"] += 1
        if detected:
            s["detected"] += 1
            if detected == prior:
                s["prior_matched"] += 1
    out = []
    for dialect_id, s in sorted(by.items(), key=lambda kv: -kv[1]["calls"]):
        calls, connected = s["calls"], s["connected"]
        out.append({
            "dialect": None if dialect_id == "none" else dialect_id,
            "calls": calls,
            "connected": connected,
            "pickup_rate": round(connected / calls, 3) if calls else None,
            "goals_met": s["goals_met"],
            "goal_rate": round(s["goals_met"] / connected, 3) if connected else None,
            "avg_talk_seconds": round(s["talk_seconds"] / connected, 1) if connected else None,
            # Of calls where we learned what the caller spoke, how often our opening guess was right.
            "prior_accuracy": round(s["prior_matched"] / s["detected"], 3) if s["detected"] else None,
        })
    return {"tenant_id": tid, "days": days, "by_dialect": out}


def _require_admin(actor: Actor) -> None:
    if not _is_admin(actor):
        raise HTTPException(status_code=403, detail="Admins only")


@router.get("/corpus/stats")
async def corpus_stats(
    session: AsyncSession = Depends(get_session), current_actor: Actor = Depends(get_current_actor)
) -> dict[str, Any]:
    _require_admin(current_actor)
    rows = (
        await session.execute(
            select(DialectCorpusSample.dialect, func.count(), func.count(func.distinct(DialectCorpusSample.tenant_id)))
            .group_by(DialectCorpusSample.dialect)
        )
    ).all()
    return {"by_dialect": [{"dialect": d, "samples": n, "businesses": b} for d, n, b in rows]}


@router.get("/corpus/export.jsonl")
async def corpus_export(
    dialect: str | None = Query(None, max_length=40),
    limit: int = Query(5000, ge=1, le=50_000),
    session: AsyncSession = Depends(get_session),
    current_actor: Actor = Depends(get_current_actor),
) -> StreamingResponse:
    """Redacted opt-in conversations as chat-format JSONL, one per line.

    Each line: {"dialect", "language", "confidence", "messages": [system, user, assistant, ...]}.
    The system message is the pack's style guide, so the same file trains a
    model to speak the dialect when given that guide.
    """
    _require_admin(current_actor)
    stmt = select(DialectCorpusSample).order_by(DialectCorpusSample.created_at).limit(limit)
    if dialect:
        _pack_or_404(dialect)
        stmt = stmt.where(DialectCorpusSample.dialect == dialect)
    samples = (await session.execute(stmt)).scalars().all()

    async def lines() -> AsyncIterator[str]:
        for s in samples:
            pack = get_pack(s.dialect)
            messages = [{"role": "system", "content": prompt.style_guide(pack) if pack else s.dialect}]
            messages += [
                {"role": "assistant" if t.get("role") == "agent" else "user", "content": t.get("content", "")}
                for t in s.turns
            ]
            yield json.dumps(
                {"dialect": s.dialect, "language": s.language, "confidence": s.confidence, "messages": messages},
                ensure_ascii=False,
            ) + "\n"

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="dialect-corpus.jsonl"'},
    )


@router.get("/voices")
async def voice_map(current_actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
    """Every Bulbul voice with Sarvam's documented attributes and our measurements,
    and the ranked voices for each dialect variant with the reasons."""
    return load_voice_map()


@router.get("/{pack_id}")
async def get_dialect(pack_id: str, current_actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
    pack = _pack_or_404(pack_id)
    return {**pack.model_dump(), "style_guide": prompt.style_guide(pack)}


@router.post("/{pack_id}/preview", dependencies=[Depends(require_actor_plan)])
async def preview_voice(
    pack_id: str,
    gender: str | None = Query(None, pattern="^(female|male)$"),
    speaker: str | None = Query(None, max_length=20),
    pace: float | None = Query(None, ge=0.5, le=2.0),
    current_actor: Actor = Depends(get_current_actor),
) -> dict[str, Any]:
    """The pack's opener in its mapped Bulbul voice, to audition before choosing it in Samvaad.

    ``gender`` picks the pack's best female or male voice; ``speaker`` and
    ``pace`` override them to compare alternates.
    """
    pack = _pack_or_404(pack_id)
    pick = getattr(pack.tts, gender) if gender else None
    voice = speaker or (pick.speaker if pick else pack.tts.speaker)
    if voice not in TTS_SPEAKERS:
        raise HTTPException(status_code=422, detail="Unknown speaker; see GET /dialects/voices")
    rate = pace or (pick.pace if pick and not speaker else pack.tts.pace if not speaker else 1.0)
    text = prompt.opener(pack, "", "Sangamitra")
    result = await SarvamAI().text_to_speech(
        text, target_language_code=pack.tts.language_code, speaker=voice, pace=rate
    )
    return {
        "dialect": pack.id,
        "text": text,
        "speaker": voice,
        "pace": rate,
        "alternates": pack.tts.alt_speakers,
        "v4_flash": pack.tts.v4_flash,
        "audio_base64": result.audio_base64,
        "encoding": "wav",
    }
