"""The engine's side of a raw media websocket: the SIP gateway's, or Asterisk's chan_websocket.

Both speak the same framing (docs.asterisk.org, Channel Drivers > WebSocket):

- the first TEXT frame is {"event": "MEDIA_START", "format": ...}; the format
  is "alaw" or "ulaw" (8 kHz G.711, what the trunk carries, 160 bytes per
  20 ms), "slin" (8 kHz PCM16) or "slin16" (16 kHz PCM16);
- BINARY frames are raw media in that format, no headers, both ways;
- TEXT frames from us are commands: {"command": "HANGUP"} at the end,
  {"command": "FLUSH_MEDIA"} when the caller talks over the agent, and
  (gateway only) {"command": "TRANSFER", "number", "caller_id"};
- TEXT frames to us: DTMF_END, MEDIA_XOFF / MEDIA_XON (Asterisk's queue is
  full / has room), and (gateway only) TRANSFER_RESULT.

Pipecat 1.19 has serializers for Plivo, Twilio, Telnyx and others but none for
this; this one replaces the untested draft that sat in
deploy/sip-bridge/engine_side/.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from loguru import logger
from pipecat.audio import g711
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

FORMATS = {"alaw": 8000, "ulaw": 8000, "slin": 8000, "slin16": 16000}


def decode(fmt: str, data: bytes) -> bytes:
    """Wire media to PCM16 at the format's rate."""
    if fmt == "alaw":
        return g711.alaw_to_pcm(data)
    if fmt == "ulaw":
        return g711.ulaw_to_pcm(data)
    return data[: len(data) - len(data) % 2]


def encode(fmt: str, pcm: bytes) -> bytes:
    """PCM16 at the format's rate to wire media."""
    if fmt == "alaw":
        return g711.pcm_to_alaw(pcm)
    if fmt == "ulaw":
        return g711.pcm_to_ulaw(pcm)
    return pcm


class MediaSocketSerializer(FrameSerializer):
    """Raw G.711 / PCM media and JSON control messages (see module docstring)."""

    class InputParams(FrameSerializer.InputParams):
        # As PlivoFrameSerializer: Handover switches it off while the call
        # moves to a person, so our EndFrame does not hang that call up.
        auto_hang_up: bool = True

    def __init__(self, fmt: str = "alaw", *, on_control: Callable[[dict[str, Any]], None] | None = None,
                 params: InputParams | None = None, **kwargs: Any):
        if fmt not in FORMATS:
            raise ValueError(f"unknown media format {fmt!r}")
        rate = FORMATS[fmt]
        params = params or MediaSocketSerializer.InputParams(audio_in_sample_rate=rate, audio_out_sample_rate=rate)
        super().__init__(params, **kwargs)
        self._params: MediaSocketSerializer.InputParams = params
        self.format = fmt
        self.on_control = on_control
        self._paused = False
        self._hung_up = False

    async def serialize(self, frame: Frame) -> list[str | bytes]:
        if isinstance(frame, (EndFrame, CancelFrame)):
            if self._hung_up or not self._params.auto_hang_up:
                return []
            self._hung_up = True
            return [json.dumps({"command": "HANGUP"})]
        if isinstance(frame, InterruptionFrame):
            await self._reset_audio_out()
            return [json.dumps({"command": "FLUSH_MEDIA"})]
        if isinstance(frame, OutputAudioRawFrame):
            if self._paused:
                return []  # Asterisk said its queue is full; it would drop this anyway
            data = await self._resample_audio_out(frame)
            return [encode(self.format, data)] if data else []
        return []

    async def deserialize(self, data: str | bytes) -> list[Frame]:
        if isinstance(data, (bytes, bytearray)):
            audio = await self._resample_audio_in(decode(self.format, bytes(data)))
            if not audio:
                return []
            return [InputAudioRawFrame(audio=audio, num_channels=1, sample_rate=self._sample_rate)]
        try:
            msg = json.loads(data)
        except ValueError:
            logger.debug(f"media socket: ignoring non-JSON text {data[:80]!r}")
            return []
        if not isinstance(msg, dict):
            return []
        event = msg.get("event")
        if event == "DTMF_END":
            try:
                return [InputDTMFFrame(KeypadEntry(str(msg.get("digit"))))]
            except ValueError:
                return []
        if event == "MEDIA_XOFF":
            self._paused = True
        elif event == "MEDIA_XON":
            self._paused = False
        elif event == "MEDIA_START" and msg.get("format") not in (None, self.format):
            logger.warning(f"media socket: MEDIA_START says {msg.get('format')!r}, expected {self.format!r}")
        elif self.on_control is not None:
            self.on_control(msg)
        return []
