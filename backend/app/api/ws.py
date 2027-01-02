import json
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.plan_access import actor_has_plan
from app.db.session import async_session_factory, get_session
from app.core.oidc import InvalidAccessToken, link_actor, verify_access_token_async, websocket_token
from app.core.plan_access import PLAN_NEEDED
from app.core.rate_limit import shared_allow
from app.core.streaming import MAX_STT_PER_MINUTE, stream_manager
from app.core.access import actor_can_access_workflow_id
from app.models.actor import Actor

logger = logging.getLogger("sangam.ws")
router = APIRouter()


async def _refuse_transcription(actor_id: str) -> Optional[str]:
    """Why this person may not transcribe right now, or None. Counted across instances."""
    try:
        async with async_session_factory() as session:
            actor = await session.get(Actor, UUID(actor_id))
            if actor is None or not await actor_has_plan(session, actor):
                return PLAN_NEEDED
            if not await shared_allow(session, f"stt:{actor_id}", MAX_STT_PER_MINUTE, 60):
                return "Too many requests. Please slow down."
            return None
    except Exception:
        logger.exception("Transcription check failed")
        return "Transcription is not available right now"


@router.websocket("/ws")
async def websocket_endpoint(
    ws: WebSocket,
    token: str = Query(""),
    session: AsyncSession = Depends(get_session),
):
    try:
        actor = await link_actor(session, await verify_access_token_async(websocket_token(ws.headers, token)))
    except InvalidAccessToken:
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    actor_id = str(actor.id)
    # Every open app holds this socket. Return the pooled DB connection now and
    # open a short session per subscription check, or a few dozen connected
    # phones would exhaust the pool for the whole instance.
    await session.close()

    async def can_subscribe(connected_actor_id: str, workflow_id: str) -> bool:
        try:
            async with async_session_factory() as check:
                return await actor_can_access_workflow_id(check, UUID(connected_actor_id), UUID(str(workflow_id)))
        except Exception:
            return False

    if not await stream_manager.connect(ws, actor_id):
        return
    try:
        while True:
            raw = await ws.receive_text()
            await stream_manager.handle_message(
                ws, raw, can_subscribe=can_subscribe, refuse_transcription=_refuse_transcription
            )
    except WebSocketDisconnect:
        await stream_manager.disconnect(ws)
    except Exception as e:
        logger.error("WS error: %s", e)
        await stream_manager.disconnect(ws)


@router.websocket("/ws/voice")
async def voice_stream_endpoint(
    ws: WebSocket,
    token: str = Query(""),
    language: str = Query("unknown"),
    session: AsyncSession = Depends(get_session),
):
    try:
        actor = await link_actor(session, await verify_access_token_async(websocket_token(ws.headers, token)))
    except InvalidAccessToken:
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if not await actor_has_plan(session, actor):
        await session.close()
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    actor_id = str(actor.id)
    await session.close()
    if not await stream_manager.connect(ws, actor_id):
        return

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("event") in ("voice_chunk", "audio_chunk"):
                import base64
                data = msg.get("data", "")
                refused = stream_manager.allow_transcription(ws, data) or await _refuse_transcription(actor_id)
                if refused:
                    await ws.send_text(json.dumps({"event": "error", "detail": refused}))
                    continue
                try:
                    chunk = base64.b64decode(data, validate=True)
                except ValueError:
                    continue
                lang = msg.get("language", language)
                final = msg.get("final", False)
                if chunk:
                    from app.core.sarvam import SarvamAI
                    sarvam = SarvamAI()
                    result = await sarvam.speech_to_text(
                        audio_data=chunk,
                        filename="stream.wav",
                        language_code=lang,
                    )
                    await ws.send_text(json.dumps({
                        "event": "transcript",
                        "data": {"text": result.transcript, "final": final},
                    }))
            elif msg.get("event") == "ping":
                await ws.send_text(json.dumps({"event": "pong"}))
    except WebSocketDisconnect:
        await stream_manager.disconnect(ws)
    except Exception as e:
        logger.error("Voice WS error: %s", e)
        await stream_manager.disconnect(ws)
