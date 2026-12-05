import json
import logging
import time
from collections import deque
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import async_session_factory, get_session
from app.core.oidc import InvalidAccessToken, link_actor, verify_access_token_async, websocket_token
from app.core.streaming import stream_manager
from app.core.access import actor_can_access_workflow_id

logger = logging.getLogger("sangam.ws")

# About 1 MB of audio per chunk, and as many paid transcriptions a minute as
# the HTTP /ai/ routes allow.
_MAX_VOICE_CHUNK_B64 = 1_400_000
_MAX_STT_PER_MINUTE = 30
router = APIRouter()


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

    await stream_manager.connect(ws, actor_id)
    try:
        while True:
            raw = await ws.receive_text()
            await stream_manager.handle_message(ws, raw, can_subscribe=can_subscribe)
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
    actor_id = str(actor.id)
    await session.close()
    await stream_manager.connect(ws, actor_id)
    stt_calls: deque[float] = deque()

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
                # Each chunk is a paid speech-to-text call, and a socket skips
                # the HTTP rate limiter: cap the size and the pace here.
                if not isinstance(data, str) or len(data) > _MAX_VOICE_CHUNK_B64:
                    await ws.send_text(json.dumps({"event": "error", "detail": "Audio chunk too large"}))
                    continue
                now = time.monotonic()
                while stt_calls and now - stt_calls[0] > 60:
                    stt_calls.popleft()
                if len(stt_calls) >= _MAX_STT_PER_MINUTE:
                    await ws.send_text(json.dumps({"event": "error", "detail": "Too many requests. Please slow down."}))
                    continue
                try:
                    chunk = base64.b64decode(data, validate=True)
                except ValueError:
                    continue
                if chunk:
                    stt_calls.append(now)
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
