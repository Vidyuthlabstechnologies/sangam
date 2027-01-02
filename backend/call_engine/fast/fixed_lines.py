"""Lines an agent says word for word, synthesised once and replayed from memory.

The opening line (with its AI disclosure) is the same on every call of an
agent, and Bulbul bills it again each time: about 100 to 150 characters, Rs
0.20 to 0.30 a call, which on a one-minute call is a tenth of the bill. It is
also the first thing the caller hears, so waiting on a speech request there
is waiting at pickup.

The first call of an agent on an instance speaks the line live, as before,
and fetches its audio in the background through Bulbul's REST endpoint with
the same voice settings. Later calls play that audio at once. Audio is kept
in memory and, when CALL_FAST_LINE_CACHE_DIR is set, on disk.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

import httpx
from loguru import logger
from pipecat.frames.frames import (
    DataFrame,
    Frame,
    TTSAudioRawFrame,
    TTSTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

TTS_URL = "https://api.sarvam.ai/text-to-speech"
CLONE_URL = "https://api.sarvam.ai/voices/clone/stream"
_MEMORY: dict[str, bytes] = {}
_PENDING: set[str] = set()
MAX_LINES = 256
QUIET = 200


@dataclass(frozen=True)
class Voice:
    model: str
    speaker: str
    language: str  # Sarvam code, e.g. "hi-IN"
    pace: float | None
    sample_rate: int
    # A saved Sarvam clone (svc-...). When set, lines come from the clone
    # endpoint and the clone id, not `speaker`, names the voice in the key.
    clone_id: str | None = None

    def key(self, text: str) -> str:
        who = f"clone:{self.clone_id}" if self.clone_id else self.speaker
        raw = f"{self.model}|{who}|{self.language}|{self.pace}|{self.sample_rate}|{text.strip()}"
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _dir() -> Path | None:
    d = os.environ.get("CALL_FAST_LINE_CACHE_DIR")
    return Path(d) if d else None


def lookup(voice: Voice, text: str) -> bytes | None:
    k = voice.key(text)
    if k in _MEMORY:
        return _MEMORY[k]
    d = _dir()
    if d and (d / f"{k}.pcm").exists():
        audio = (d / f"{k}.pcm").read_bytes()
        _remember(k, audio)
        return audio
    return None


def _remember(k: str, audio: bytes) -> None:
    if len(_MEMORY) >= MAX_LINES:
        _MEMORY.pop(next(iter(_MEMORY)))
    _MEMORY[k] = audio


def trim(pcm: bytes, sample_rate: int, keep_tail_s: float = 0.08) -> bytes:
    """Cut leading silence and all but a short tail of trailing silence."""
    import array

    a = array.array("h", pcm[: len(pcm) - len(pcm) % 2])
    first = next((i for i, x in enumerate(a) if abs(x) > QUIET), None)
    if first is None:
        return pcm
    last = next(i for i in range(len(a) - 1, -1, -1) if abs(a[i]) > QUIET)
    end = min(len(a), last + int(keep_tail_s * sample_rate))
    return a[first:end].tobytes()


async def fetch(api_key: str, voice: Voice, text: str) -> bytes | None:
    """Synthesise `text` once (Bulbul REST, or the clone endpoint) and keep it. None on any failure."""
    k = voice.key(text)
    if k in _PENDING:
        return None
    _PENDING.add(k)
    try:
        if voice.clone_id:
            audio = await _fetch_clone(api_key, voice, text)
        else:
            audio = await _fetch_bulbul(api_key, voice, text)
        audio = trim(audio, voice.sample_rate)
        _remember(k, audio)
        d = _dir()
        if d:
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{k}.pcm").write_bytes(audio)
        logger.info(f"cached fixed line ({len(text)} chars, {len(audio) / (2 * voice.sample_rate):.1f}s)")
        return audio
    except Exception as exc:  # noqa: BLE001 - a missing cache entry only means a live line
        logger.warning(f"fixed line not cached: {exc.__class__.__name__}")
        return None
    finally:
        _PENDING.discard(k)


async def _fetch_bulbul(api_key: str, voice: Voice, text: str) -> bytes:
    payload = {
        "text": text,
        "target_language_code": voice.language,
        "speaker": voice.speaker,
        "speech_sample_rate": voice.sample_rate,
        "model": voice.model,
        "pace": voice.pace if voice.pace is not None else 1.0,
    }
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(TTS_URL, headers={"api-subscription-key": api_key}, json=payload)
        r.raise_for_status()
    audio = base64.b64decode(r.json()["audios"][0])
    return audio[44:] if audio[:4] == b"RIFF" else audio


async def _fetch_clone(api_key: str, voice: Voice, text: str) -> bytes:
    """Same form fields as clone_tts.SarvamCloneTTSService; raw PCM16 back."""
    from call_engine.clone_tts import IVC_LANGUAGES, IVC_MAX_CHARS, PcmStream

    if len(text) > IVC_MAX_CHARS:
        raise ValueError("fixed line longer than the clone endpoint allows")
    fields = {
        "voice_id": str(voice.clone_id),
        "text": text,
        "speech_sample_rate": str(voice.sample_rate),
        "output_audio_codec": "linear16",
    }
    if voice.language in IVC_LANGUAGES:
        fields["language_code"] = voice.language
    if voice.pace is not None:
        fields["pace"] = str(voice.pace)
    form = {k: (None, v) for k, v in fields.items()}  # forces multipart/form-data
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(CLONE_URL, headers={"api-subscription-key": api_key}, files=form)
        r.raise_for_status()
    pcm = PcmStream()
    return pcm.feed(r.content) + pcm.flush()


def prefetch(api_key: str, voice: Voice, text: str) -> None:
    if text.strip() and lookup(voice, text) is None:
        asyncio.get_running_loop().create_task(fetch(api_key, voice, text))


@dataclass
class CachedSpeechFrame(DataFrame):
    """Speak this text from its cached audio (queued like a TTSSpeakFrame)."""

    text: str = ""
    audio: bytes = b""
    sample_rate: int = 8000


class CachedLinePlayer(FrameProcessor):
    """Sits right after TTS: turns a CachedSpeechFrame into the frames TTS would make.

    The agent's transcript tap and the context aggregator see the line's
    TTSTextFrame as they would a spoken one; the audio goes out in 100 ms
    pieces so an interruption cuts it like live speech.
    """

    CHUNK_S = 0.1

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if not isinstance(frame, CachedSpeechFrame):
            await self.push_frame(frame, direction)
            return
        step = int(self.CHUNK_S * frame.sample_rate) * 2
        for i in range(0, len(frame.audio), step):
            await self.push_frame(TTSAudioRawFrame(frame.audio[i : i + step], frame.sample_rate, 1))
        text = TTSTextFrame(frame.text, aggregated_by="sentence")
        await self.push_frame(text)
