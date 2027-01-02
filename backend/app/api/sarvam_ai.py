from typing import Any, Optional, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, status
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, Field, field_validator

from app.db.session import get_session
from app.models.actor import Actor
from app.core.sarvam import SarvamAI, TTS_LANGUAGES, STT_LANGUAGES
from app.core.semantic_boundary import SemanticBoundaryDetector
from app.core.retry import retry_async

import logging

logger = logging.getLogger("sangam.sarvam_api")

# Uploads are read into memory before they go to Sarvam; Cloud Run allows a
# 32 MB request, Sarvam's own limits are far lower.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _upstream_error(exc: Exception) -> HTTPException:
    """Log the provider error; tell the client only that it failed.

    Provider messages can carry request URLs, account ids or key fragments.
    """
    if isinstance(exc, HTTPException):
        return exc
    logger.warning("Sarvam call failed: %s", type(exc).__name__, exc_info=True)
    return HTTPException(status_code=502, detail="The AI service could not complete this request. Try again.")


async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds the 25 MB limit")
    return data
from app.api.dependencies import get_current_actor
from app.api.plan_access import require_actor_plan

router = APIRouter(prefix="/ai", tags=["sarvam-ai"], dependencies=[Depends(require_actor_plan)])


async def require_paid_ai(
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
) -> Actor:
    """Paid Sarvam work waits until Play or Apple confirms the plan."""
    from app.api.onboarding import resolve_tenant
    from app.core.billing import require_paid_plan

    tid = await resolve_tenant(session, actor, None)
    await require_paid_plan(session, tid)
    return actor


class TTSRequest(BaseModel):
    text: str = Field(..., max_length=2500)
    target_language_code: str = "hi-IN"
    speaker: str = "priya"
    pace: float = 1.0
    pitch: float = 0.0
    loudness: float = 1.0


class TranslateRequest(BaseModel):
    text: str = Field(..., max_length=5000)
    source_language_code: str = "auto"
    target_language_code: str = "en-IN"
    model: str = "mayura:v1"
    mode: str = "formal"


# Any app user can reach /ai/llm, so it must not be a free general-purpose
# proxy to the platform's Sarvam account: bounded input, bounded output,
# known models only.
_LLM_MODELS = {"sarvam-30b", "sarvam-m", "sarvam-105b", "sarvam-105b-conversations"}
_LLM_MAX_MESSAGES = 40
_LLM_MAX_CHARS = 20000


class LLMRequest(BaseModel):
    messages: List[dict] = Field(..., min_length=1, max_length=500)
    model: str = "sarvam-30b"
    temperature: float = Field(0.7, ge=0.0, le=2.0)
    # sarvam-30b reasons before answering; 4096 is the starter-tier ceiling.
    max_tokens: Optional[int] = Field(None, ge=1, le=4096)

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if v not in _LLM_MODELS:
            raise ValueError(f"model must be one of {sorted(_LLM_MODELS)}")
        return v

    @field_validator("messages")
    @classmethod
    def _messages(cls, v: List[dict]) -> List[dict]:
        """Keep the conversation the app sends, but only its recent part.

        The assistant screen posts the whole chat each turn. Rather than fail a
        long chat, keep a leading system message and the newest turns that fit.
        """
        for m in v:
            if not isinstance(m, dict) or not isinstance(m.get("content"), str):
                raise ValueError("each message needs a text content")
            if len(m["content"]) > _LLM_MAX_CHARS:
                raise ValueError(f"a message is too long ({_LLM_MAX_CHARS} characters at most)")
        head = [v[0]] if v[0].get("role") == "system" else []
        budget = _LLM_MAX_CHARS - sum(len(m["content"]) for m in head)
        tail: List[dict] = []
        for m in reversed(v[len(head):]):
            if len(tail) >= _LLM_MAX_MESSAGES or len(m["content"]) > budget:
                break
            tail.append(m)
            budget -= len(m["content"])
        if not tail:
            raise ValueError("messages are too long")
        return head + list(reversed(tail))


class TextAnalyticsRequest(BaseModel):
    text: str = Field(..., max_length=10000)
    questions: Optional[List[dict]] = None
    task: Optional[str] = None  # Support "sentiment", "entities", "summary", etc.


class BoundaryDetectionRequest(BaseModel):
    text: str = Field(..., max_length=10000)
    language_code: str = "en-IN"
    workflow_name: Optional[str] = None
    workflow_description: Optional[str] = None
    actor_types: List[str] = ["human"]
    phases: List[str] = ["initiation", "approval", "execution"]
    metadata: Optional[dict] = None


class TransliterateRequest(BaseModel):
    text: str = Field(..., max_length=5000)
    source_language_code: str = "auto"
    target_language_code: str = "en-IN"


@router.post("/speech-to-text", response_model=dict)
async def speech_to_text(
    file: UploadFile = File(...),
    language_code: str = Form("unknown"),
    mode: str = Form("transcribe"),
    with_timestamps: bool = Form(False),
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        audio_data = await _read_upload(file)
        result = await sarvam.speech_to_text(
            audio_data=audio_data,
            filename=file.filename or "audio.wav",
            language_code=language_code,
            mode=mode,
            with_timestamps=with_timestamps,
        )
        return {
            "transcript": result.transcript,
            "language_code": result.language_code,
            "language_probability": result.language_probability,
            "timestamps": result.timestamps,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise _upstream_error(e)


@router.post("/text-to-speech", response_model=dict)
async def text_to_speech(
    req: TTSRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        result = await sarvam.text_to_speech(
            text=req.text,
            target_language_code=req.target_language_code,
            speaker=req.speaker,
            pace=req.pace,
            pitch=req.pitch,
            loudness=req.loudness,
        )
        return {
            "audio_base64": result.audio_base64,
            "request_id": result.request_id,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise _upstream_error(e)


@router.post("/translate", response_model=dict)
async def translate(
    req: TranslateRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        result = await sarvam.translate(
            text=req.text,
            source_language_code=req.source_language_code,
            target_language_code=req.target_language_code,
            model=req.model,
            mode=req.mode,
        )
        return {
            "translated_text": result.translated_text,
            "source_language_code": result.source_language_code,
        }
    except Exception as e:
        raise _upstream_error(e)


async def _call_sarvam_llm(req: LLMRequest):
    sarvam = SarvamAI()
    return await sarvam.llm_complete(
        messages=req.messages,
        model=req.model,
        temperature=req.temperature,
        max_tokens=req.max_tokens,
    )


@router.post("/llm", response_model=dict)
async def llm_complete(
    req: LLMRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        result = await retry_async(
            _call_sarvam_llm, req,
            max_retries=2,
            base_delay=0.5,
            max_delay=5,
        )
        return {
            "content": result.content,
            "model": result.model,
        }
    except Exception as e:
        raise _upstream_error(e)


@router.post("/text-analytics", response_model=dict)
async def text_analytics(
    req: TextAnalyticsRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        if req.task:
            # For simple tasks like sentiment, use the task directly
            answers = await sarvam.text_analytics(
                text=req.text,
                questions=[{"question": f"Analyze {req.task} of the text", "type": req.task}],
            )
        else:
            answers = await sarvam.text_analytics(
                text=req.text,
                questions=req.questions or [],
            )
        return {"answers": answers}
    except Exception as e:
        raise _upstream_error(e)


@router.post("/vision/extract", response_model=dict)
async def vision_extract(
    file: UploadFile = File(...),
    language_code: str = Form("hi-IN"),
    output_format: str = Form("md"),
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        doc_data = await _read_upload(file)
        result = await sarvam.vision_extract(
            document_data=doc_data,
            filename=file.filename or "document.pdf",
            language_code=language_code,
            output_format=output_format,
        )
        return {
            "job_id": result.job_id,
            "status": "processing",
        }
    except Exception as e:
        raise _upstream_error(e)


@router.post("/speech-to-text-translate", response_model=dict)
async def speech_to_text_translate(
    file: UploadFile = File(...),
    source_language_code: str = Form("unknown"),
    with_diarization: bool = Form(False),
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        audio_data = await _read_upload(file)
        result = await sarvam.stt_translate(
            audio_data=audio_data,
            filename=file.filename or "audio.wav",
            source_language_code=source_language_code,
            with_diarization=with_diarization,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise _upstream_error(e)


@router.get("/vision/status/{job_id}", response_model=dict)
async def vision_status(
    job_id: str,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        result = await sarvam.vision_job_status(job_id)
        return result
    except Exception as e:
        raise _upstream_error(e)


@router.get("/languages", response_model=dict)
async def list_languages(
    current_actor: Actor = Depends(get_current_actor),
):
    return {
        "stt": STT_LANGUAGES,
        "tts": TTS_LANGUAGES,
        "translate": list(set(STT_LANGUAGES) | {"en-IN"}),
    }


@router.get("/voices", response_model=dict)
async def list_voices(
    current_actor: Actor = Depends(get_current_actor),
):
    from app.core.sarvam import TTS_SPEAKERS
    voices: dict[str, dict[str, Any]] = {s: {} for s in TTS_SPEAKERS}
    return {"voices": voices}


class IdentifyLanguageRequest(BaseModel):
    text: str = Field(..., max_length=2000)


@router.post("/identify-language", response_model=dict)
async def identify_language(
    req: IdentifyLanguageRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        result = await sarvam.identify_language(req.text)
        return result
    except Exception as e:
        raise _upstream_error(e)


@router.post("/transliterate", response_model=dict)
async def transliterate(
    req: TransliterateRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        sarvam = SarvamAI()
        result = await sarvam.transliterate(
            text=req.text,
            source_language_code=req.source_language_code,
            target_language_code=req.target_language_code,
        )
        return {"transliterated_text": result}
    except Exception as e:
        raise _upstream_error(e)


@router.post("/detect-boundaries", response_model=dict)
async def detect_semantic_boundaries(
    req: BoundaryDetectionRequest,
    current_actor: Actor = Depends(require_paid_ai),
):
    try:
        detector = SemanticBoundaryDetector()
        # Use text as workflow_description if not provided
        workflow_name = req.workflow_name or "Text Analysis"
        workflow_description = req.workflow_description or req.text
        result = await detector.detect(
            workflow_name=workflow_name,
            workflow_description=workflow_description,
            actor_types=req.actor_types,
            phases=req.phases,
            metadata=req.metadata,
        )
        return {
            "boundaries": result.boundaries,
            "risk_score": result.risk_score,
            "summary": result.summary,
        }
    except Exception as e:
        raise _upstream_error(e)
