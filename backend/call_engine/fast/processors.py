"""Pipeline pieces that make a call answer sooner and cost less.

- GatedRealtimeSTT: Saaras v4 on Sarvam's realtime socket, where our own VAD
  marks each utterance (speech_start / speech_end) so the transcript is final
  as soon as the caller stops, and audio is only sent while the caller is
  talking (plus a short lead-in). Sarvam bills speech recognition per second
  of audio sent, and on a call the line is silent, or the agent is talking,
  most of the time.
- LeadTrim: Bulbul starts each reply with about 0.15 s of silence; the caller
  hears it as extra wait, so it is cut (never more than MAX_TRIM_S).
"""

from __future__ import annotations

import array
from collections import deque
from typing import Any

from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    StartFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService

LEAD_IN_S = 0.6  # audio kept from before our VAD noticed speech (start_secs + margin)


class GatedRealtimeSTT(SarvamRealtimeSTTService):
    """Realtime Saaras that only hears the caller while they talk.

    Audio before speech starts is held in a short ring and sent, oldest first,
    right after `speech_start`, so the first syllable is not lost. With
    `gate=False` every frame is sent, as the plain service does.
    """

    def __init__(self, *, gate: bool = True, **kwargs: Any):
        super().__init__(endpointing="manual", **kwargs)
        self._gate = gate
        self._open = not gate
        self._ring: deque[tuple[InputAudioRawFrame, FrameDirection]] = deque()
        self._ring_bytes = 0
        self.sent_seconds = 0.0
        self.held_seconds = 0.0

    def _ring_limit(self, frame: InputAudioRawFrame) -> int:
        return int(LEAD_IN_S * frame.sample_rate * 2 * frame.num_channels)

    async def process_audio_frame(self, frame: InputAudioRawFrame, direction: FrameDirection):
        seconds = len(frame.audio) / (2 * frame.num_channels * frame.sample_rate) if frame.sample_rate else 0.0
        if self._open:
            self.sent_seconds += seconds
            await super().process_audio_frame(frame, direction)
            return
        self.held_seconds += seconds
        self._ring.append((frame, direction))
        self._ring_bytes += len(frame.audio)
        while self._ring and self._ring_bytes > self._ring_limit(frame):
            old, _ = self._ring.popleft()
            self._ring_bytes -= len(old.audio)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if not self._gate:
            return
        if isinstance(frame, VADUserStartedSpeakingFrame) and not self._open:
            # super() has sent speech_start; now the lead-in, then live audio.
            self._open = True
            ring, self._ring, self._ring_bytes = list(self._ring), deque(), 0
            for f, d in ring:
                self.held_seconds -= len(f.audio) / (2 * f.num_channels * f.sample_rate)
                await self.process_audio_frame(f, d)
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            # super() has sent the tail and speech_end.
            self._open = False


MAX_TRIM_S = 0.3
QUIET = 200  # |sample| below this counts as silence (16-bit PCM)


def _first_loud_sample(audio: bytes) -> int | None:
    pcm = array.array("h", audio[: len(audio) - len(audio) % 2])
    for i, x in enumerate(pcm):
        if abs(x) > QUIET:
            return i
    return None


class LeadTrim(FrameProcessor):
    """Cuts the silence at the start of each spoken reply."""

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self._trimming = False
        self._trimmed_s = 0.0
        self.total_trimmed_s = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSStartedFrame):
            self._trimming, self._trimmed_s = True, 0.0
        elif isinstance(frame, (TTSStoppedFrame, InterruptionFrame)):
            self._trimming = False
        elif isinstance(frame, TTSAudioRawFrame) and self._trimming and direction == FrameDirection.DOWNSTREAM:
            rate = frame.sample_rate * frame.num_channels
            budget = int((MAX_TRIM_S - self._trimmed_s) * rate)
            first = _first_loud_sample(frame.audio)
            if first is None and budget >= frame.num_frames * frame.num_channels:
                self._trimmed_s += len(frame.audio) / (2 * rate)
                self.total_trimmed_s += len(frame.audio) / (2 * rate)
                return  # all silence, within budget: drop it
            cut = min(first if first is not None else budget, budget)
            cut -= cut % frame.num_channels
            self._trimming = False
            if cut > 0:
                self._trimmed_s += cut / rate
                self.total_trimmed_s += cut / rate
                frame.audio = frame.audio[cut * 2 :]
                frame.num_frames = len(frame.audio) // (2 * frame.num_channels)
        await self.push_frame(frame, direction)


class Warmup(FrameProcessor):
    """Opens the AI model's connection, and fills its prompt cache, as the call starts.

    The first request of a call otherwise pays the TLS handshake and an
    uncached system prompt (measured: 1.1 s instead of 0.35 s). One request
    of a single output token, sent while the opening line plays, costs about
    Rs 0.003.
    """

    def __init__(self, llm: Any, system_prompt: str, **kwargs: Any):
        super().__init__(**kwargs)
        self._llm = llm
        self._system = system_prompt
        self._task: Any = None

    async def _warm(self) -> None:
        try:
            await self._llm._client.chat.completions.create(
                model=self._llm._settings.model,
                messages=[{"role": "system", "content": self._system}, {"role": "user", "content": "."}],
                max_tokens=1,
                stream=False,
            )
        except Exception as exc:  # noqa: BLE001 - a failed warm-up only costs the first turn its speed
            from loguru import logger

            logger.debug(f"LLM warm-up failed: {exc.__class__.__name__}")

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame) and self._task is None:
            self._task = self.create_task(self._warm(), "llm-warmup")
        await self.push_frame(frame, direction)
