"""SUPERSEDED SKETCH. Use backend/call_engine/media_ws.py (MediaSocketSerializer).

The engine now speaks chan_websocket framing on /sip/ws (see
deploy/sip-trunk/README.md); media_ws.py is the tested version of this file
and handles alaw/ulaw/slin/slin16. This copy is kept only for reference.

Original note: Pipecat serializer for Asterisk's chan_websocket.

Pipecat 1.19 ships serializers for Plivo, Twilio, Telnyx, Exotel, Vonage,
Genesys, Jambonz and Amazon Connect, and a native SIP transport
(pipecat.transports.sip, baresip), but nothing for Asterisk. chan_websocket's
wire format (docs.asterisk.org/Configuration/Channel-Drivers/WebSocket/):

- BINARY frames are raw media in the codec named in the dial string, no
  headers. The dialplan asks for c(slin16): 16 kHz signed 16-bit mono PCM,
  320 samples / 640 bytes per 20 ms.
- TEXT frames are control messages; f(json) makes them JSON. Asterisk sends
  MEDIA_START (first), DTMF_END, MEDIA_XOFF / MEDIA_XON (queue above ~900 /
  below ~800 frames), STATUS, QUEUE_DRAINED. We send FLUSH_MEDIA on barge-in
  and HANGUP at the end.
- Media we send must be a multiple of optimal_frame_size (640 here) or the
  odd remainder is dropped: set FastAPIWebsocketParams(fixed_audio_packet_size=640).
- Messages over 65,500 bytes close the socket and hang the call up.

Engine route sketch (server.py), for when this is wired in:

    @app.websocket("/asterisk/ws")
    async def asterisk_media(ws: WebSocket, dir: str, box: str,
                             line: str | None = None, call: str | None = None):
        # 1. Check the box id + secret from the Authorization header against
        #    the tenant the admin bound to this box; close 1008 otherwise.
        # 2. Accept with the subprotocol Asterisk offers:
        await ws.accept(subprotocol="media")
        transport = FastAPIWebsocketTransport(ws, FastAPIWebsocketParams(
            audio_in_enabled=True, audio_out_enabled=True,
            serializer=AsteriskWebSocketSerializer(),
            fixed_audio_packet_size=640))
        # 3. Pick the agent from `line` (incoming) or the queued call (outgoing)
        #    and run the same pipeline the Plivo path runs.
"""

import json
from typing import Any

from loguru import logger

from pipecat.audio.dtmf.types import KeypadEntry
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InputDTMFFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer

WIRE_RATE = 16000  # c(slin16) in extensions.conf


class AsteriskWebSocketSerializer(FrameSerializer):
    """chan_websocket media (slin16) and JSON control messages."""

    def __init__(self, params: FrameSerializer.InputParams | None = None, **kwargs):
        params = params or FrameSerializer.InputParams(
            audio_in_sample_rate=WIRE_RATE, audio_out_sample_rate=WIRE_RATE
        )
        super().__init__(params, **kwargs)
        self.media_start: dict[str, Any] = {}
        self._paused_by_asterisk = False
        self._hung_up = False

    async def serialize(self, frame: Frame) -> list[str | bytes]:
        if isinstance(frame, (EndFrame, CancelFrame)):
            if self._hung_up:
                return []
            self._hung_up = True
            return [json.dumps({"command": "HANGUP"})]

        if isinstance(frame, InterruptionFrame):
            # The caller spoke over the agent: drop what Asterisk still queues.
            await self._reset_audio_out()
            return [json.dumps({"command": "FLUSH_MEDIA"})]

        if isinstance(frame, OutputAudioRawFrame):
            if self._paused_by_asterisk:
                # Queue is past XOFF; anything sent now would be dropped anyway.
                return []
            data = await self._resample_audio_out(frame)
            return [data] if data else []

        return []

    async def deserialize(self, data: str | bytes) -> list[Frame]:
        if isinstance(data, bytes):
            audio = await self._resample_audio_in(data)
            if not audio:
                return []
            return [InputAudioRawFrame(audio=audio, num_channels=1, sample_rate=self._sample_rate)]

        try:
            msg = json.loads(data)
        except ValueError:
            # Plain-text control format (no f(json) in the dial string).
            logger.debug(f"Ignoring non-JSON chan_websocket message: {data[:80]!r}")
            return []
        if not isinstance(msg, dict):
            return []

        event = msg.get("event")
        if event == "MEDIA_START":
            self.media_start = msg
            if msg.get("format") not in (None, "slin16"):
                logger.warning(f"Asterisk sent format {msg.get('format')!r}, expected slin16")
        elif event == "DTMF_END":
            try:
                return [InputDTMFFrame(KeypadEntry(msg.get("digit")))]
            except ValueError:
                return []
        elif event == "MEDIA_XOFF":
            self._paused_by_asterisk = True
        elif event == "MEDIA_XON":
            self._paused_by_asterisk = False
        return []
