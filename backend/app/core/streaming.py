from __future__ import annotations
import asyncio
import json
import time
import logging
from collections import deque
from typing import Any, Callable, Deque, Dict, Optional, Set
from uuid import UUID

from fastapi import Response, WebSocket

from app.core.plan_access import PLAN_NEEDED

logger = logging.getLogger("sangam.streaming")

# Each voice chunk is a paid speech-to-text call, and sockets skip the HTTP
# rate limiter. Cap the size (about 1 MB of audio) and the pace per person.
MAX_VOICE_CHUNK_B64 = 1_400_000
MAX_STT_PER_MINUTE = 30
# A phone, a few browser tabs and a voice session. Stops one account opening
# sockets without end.
MAX_SOCKETS_PER_ACTOR = 10


class StreamManager:
    def __init__(self):
        self._connections: Dict[str, Set[WebSocket]] = {}
        self._actor_map: Dict[str, str] = {}
        self._ws_actor: Dict[int, str] = {}
        self._tasks: Dict[int, asyncio.Task] = {}
        # Keyed by actor, not socket, so a second or reopened socket shares the pace.
        self._stt_calls: Dict[str, Deque[float]] = {}

    def allow_transcription(self, ws: WebSocket, encoded: Any) -> Optional[str]:
        """None if this chunk may be transcribed, else the reason it may not."""
        if not isinstance(encoded, str) or len(encoded) > MAX_VOICE_CHUNK_B64:
            return "Audio chunk too large"
        now = time.monotonic()
        for idle in [k for k, c in self._stt_calls.items() if not c or now - c[-1] > 60]:
            del self._stt_calls[idle]
        calls = self._stt_calls.setdefault(self._ws_actor.get(id(ws), str(id(ws))), deque())
        while calls and now - calls[0] > 60:
            calls.popleft()
        if len(calls) >= MAX_STT_PER_MINUTE:
            return "Too many requests. Please slow down."
        calls.append(now)
        return None

    async def connect(self, ws: WebSocket, actor_id: str) -> bool:
        """Accept the socket, or refuse it (False) when this actor has too many open."""
        if len(self._connections.get(actor_id, ())) >= MAX_SOCKETS_PER_ACTOR:
            # Closing before accepting reads as 403, which the Android app takes for a
            # bad sign-in and stops retrying. 503 makes it try again later.
            try:
                await ws.send_denial_response(Response(status_code=503))
            except RuntimeError:  # this server cannot send a status
                await ws.close(code=1013)
            return False
        ws_key = id(ws)
        self._ws_actor[ws_key] = actor_id
        if actor_id not in self._connections:
            self._connections[actor_id] = set()
        self._connections[actor_id].add(ws)
        try:
            await ws.accept()
        except BaseException:
            await self.disconnect(ws)
            raise
        self._tasks[ws_key] = asyncio.create_task(self._keepalive(ws, actor_id))
        await self._send(ws, "connected", {"actor_id": actor_id})
        logger.info("WS connected: actor=%s", actor_id[:8])
        return True

    async def disconnect(self, ws: WebSocket) -> None:
        ws_key = id(ws)
        actor_id = self._ws_actor.pop(ws_key, "")
        if actor_id and actor_id in self._connections:
            self._connections[actor_id].discard(ws)
            if not self._connections[actor_id]:
                del self._connections[actor_id]
        # Drop workflow subscriptions too, or closed sockets pile up in them.
        for key in [k for k, conns in self._connections.items() if k.startswith("wf:") and ws in conns]:
            self._connections[key].discard(ws)
            if not self._connections[key]:
                del self._connections[key]
        task = self._tasks.pop(ws_key, None)
        if task:
            task.cancel()
        logger.info("WS disconnected: actor=%s", actor_id[:8] if actor_id else "unknown")

    async def send_to_actor(self, actor_id: str, event: str, data: dict) -> int:
        sent = 0
        for ws in self._connections.get(actor_id, set()).copy():
            try:
                await self._send(ws, event, data)
                sent += 1
            except Exception:
                await self.disconnect(ws)
        return sent

    async def send_to_workflow_participants(
        self, actor_ids: list[str], event: str, data: dict
    ) -> int:
        total = 0
        for aid in actor_ids:
            total += await self.send_to_actor(aid, event, data)
        return total

    async def broadcast(self, event: str, data: dict, actor_ids: list[str]) -> int:
        """Deliver only to the named actors. Connected sockets for other tenants are not written."""
        if not actor_ids:
            return 0
        return await self.send_to_workflow_participants(actor_ids, event, data)

    async def _send(self, ws: WebSocket, event: str, data: dict) -> None:
        payload = json.dumps({"event": event, "data": data, "ts": time.time()})
        await ws.send_text(payload)

    async def _keepalive(self, ws: WebSocket, actor_id: str) -> None:
        try:
            while True:
                await asyncio.sleep(25)
                try:
                    await self._send(ws, "ping", {})
                except Exception:
                    await self.disconnect(ws)
                    break
        except asyncio.CancelledError:
            pass

    async def handle_message(
        self,
        ws: WebSocket,
        raw: str,
        can_subscribe: Optional[Callable] = None,
        refuse_transcription: Optional[Callable] = None,
    ) -> None:
        actor_id = ""
        try:
            msg = json.loads(raw)
            event = msg.get("event", "")
            if not isinstance(msg, dict):
                return
            data = msg.get("data", {})
            if not isinstance(data, dict):
                data = {}
            actor_id = self._ws_actor.get(id(ws), "")

            if event == "pong":
                pass
            elif event == "subscribe_workflow":
                wf_id = data.get("workflow_id")
                allowed = False
                if wf_id and actor_id and can_subscribe is not None:
                    allowed = await can_subscribe(actor_id, wf_id)
                if allowed:
                    key = f"wf:{wf_id}"
                    if key not in self._connections:
                        self._connections[key] = set()
                    self._connections[key].add(ws)
                    await self._send(ws, "subscribed", {"workflow_id": wf_id})
                else:
                    await self._send(ws, "error", {"message": "Not allowed to subscribe to this workflow"})
            elif event == "voice_chunk":
                # Transcription is paid. Without a plan check from the route, refuse.
                refused = PLAN_NEEDED if refuse_transcription is None else await refuse_transcription(actor_id)
                if refused:
                    await self._send(ws, "error", {"message": refused})
                else:
                    await self._handle_voice_chunk(ws, actor_id, data)
            else:
                await self._send(ws, "error", {"message": f"Unknown event: {event}"})
        except json.JSONDecodeError:
            if actor_id:
                await self._send(ws, "error", {"message": "Invalid JSON"})

    async def _handle_voice_chunk(self, ws: WebSocket, actor_id: str, data: dict) -> None:
        chunk = data.get("audio", "") if isinstance(data, dict) else ""
        refused = self.allow_transcription(ws, chunk)
        if refused:
            await self._send(ws, "error", {"message": refused})
            return
        lang = data.get("language", "unknown")
        final = data.get("final", False)
        try:
            from app.core.sarvam import SarvamAI
            sarvam = SarvamAI()
            import base64
            audio_bytes = base64.b64decode(chunk) if isinstance(chunk, str) else b""
            if audio_bytes:
                result = await sarvam.speech_to_text(
                    audio_data=audio_bytes,
                    filename="stream.wav",
                    language_code=lang,
                )
                await self._send(ws, "voice_transcript", {
                    "text": result.transcript,
                    "language": result.language_code,
                    "final": final,
                })
        except Exception as e:
            logger.error("Voice chunk error: %s", e)


stream_manager = StreamManager()


async def notify_workflow_event(
    workflow_id: str,
    actor_ids: list[str],
    event: str,
    data: dict,
) -> int:
    return await stream_manager.send_to_workflow_participants(
        actor_ids, event, {"workflow_id": workflow_id, **data}
    )


async def notify_approval_event(
    approval_id: str,
    workflow_id: str,
    status: str,
    actor_ids: list[str],
) -> int:
    return await stream_manager.send_to_workflow_participants(
        actor_ids,
        "approval_update",
        {"approval_id": approval_id, "status": status, "workflow_id": workflow_id},
    )
