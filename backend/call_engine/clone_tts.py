"""Speech in a cloned voice: Sarvam Instant Voice Cloning (IVC) as a Pipecat TTS service.

API, checked against docs.sarvam.ai on 2026-12-26 (IVC is in beta there):

    POST https://api.sarvam.ai/voices/clone/stream
    header  api-subscription-key: <SARVAM_API_KEY>   (the same key as Bulbul)
    body    multipart/form-data, not JSON:
            voice_id=svc-...           a saved clone (exactly one of voice_id / ref_audio)
            text=...                   at most 1,000 characters, else 400
            language_code=hi-IN        optional; one of the 12 codes below, else auto-detect
            speech_sample_rate=8000    8000, 16000, 22050, 24000, 32000, 44100, 48000
            output_audio_codec=linear16  wav (default), mp3, linear16, mulaw, alaw
            pace=1.0                   optional, 0.5 to 2.0
    200     a binary audio stream, starting once the first sentence is ready.
            `wav` is one RIFF header of unknown length then PCM; `linear16` is raw
            PCM16 with no header. We ask for linear16 and still detect and strip a
            RIFF header, so either works.
    errors  before the first byte: a normal JSON error (400/402/403/422/429/5xx).
            After it, a failure just ends the stream; there is no in-band error.

Billed per character of `text` (Rs 2 per 1,000, as Bulbul v4 Flash), so usage
metrics report characters and costs.py prices them under "sarvam-ivc".

If a clone utterance fails before any of its audio arrives, the same text is
spoken once in Bulbul's stock voice instead, so the caller never hears silence.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from pipecat.frames.frames import ErrorFrame, Frame, TTSAudioRawFrame
from pipecat.services.sarvam.tts import language_to_sarvam_language
from pipecat.services.settings import NOT_GIVEN, NotGiven, TTSSettings
from pipecat.services.tts_service import TTSService
from pipecat.transcriptions.language import Language

from call_engine.runtime import DEFAULT_VOICE

log = logging.getLogger("call_engine")

SARVAM_BASE_URL = "https://api.sarvam.ai"
IVC_STREAM_PATH = "/voices/clone/stream"
BULBUL_PATH = "/text-to-speech"
IVC_MODEL = "sarvam-ivc"

IVC_SAMPLE_RATES = (8000, 16000, 22050, 24000, 32000, 44100, 48000)
IVC_LANGUAGES = frozenset(
    {"as-IN", "bn-IN", "en-IN", "gu-IN", "hi-IN", "kn-IN", "ml-IN", "mr-IN", "od-IN", "pa-IN", "ta-IN", "te-IN"}
)
IVC_MAX_CHARS = 1000

# Said instead when a clone utterance fails: Bulbul v3's multilingual stock voice,
# the one the engine already uses when an agent names no voice.
FALLBACK_MODEL = "bulbul:v3"
FALLBACK_VOICE = DEFAULT_VOICE
FALLBACK_SAMPLE_RATES = (8000, 16000, 22050, 24000)

DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)


class CloneTTSError(Exception):
    """The clone request failed before any of its audio arrived."""


class PcmStream:
    """Turns streamed audio bytes into PCM16 chunks, stripping a WAV header if one leads.

    A streamed WAV header has an unknown length field and may carry chunks other
    than fmt/data, so it is parsed chunk by chunk rather than cut at 44 bytes.
    Odd trailing bytes are held until the next chunk, so frames stay sample-aligned.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._mode = "sniff"  # sniff -> (wav ->) pcm
        self.sample_rate: int | None = None  # from the WAV header, when there is one

    def feed(self, chunk: bytes) -> bytes:
        self._buf.extend(chunk)
        if self._mode == "sniff":
            if len(self._buf) < 4:
                return b""
            self._mode = "wav" if self._buf[:4] == b"RIFF" else "pcm"
        if self._mode == "wav" and not self._parse_header():
            return b""
        n = len(self._buf) & ~1
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def flush(self) -> bytes:
        """What is left at the end of the stream (an odd byte is dropped)."""
        if self._mode == "wav":
            self._buf.clear()  # a header that never finished holds no audio
        n = len(self._buf) & ~1
        out = bytes(self._buf[:n])
        self._buf.clear()
        return out

    def _parse_header(self) -> bool:
        """Consume the RIFF header up to the data chunk; False while more bytes are needed."""
        buf = self._buf
        if len(buf) < 12:
            return False
        pos = 12  # "RIFF" <size> "WAVE"
        while True:
            if len(buf) < pos + 8:
                return False
            cid = bytes(buf[pos:pos + 4])
            size = int.from_bytes(buf[pos + 4:pos + 8], "little")
            if cid == b"data":
                del buf[:pos + 8]
                self._mode = "pcm"
                return True
            if len(buf) < pos + 8 + size:
                return False
            if cid == b"fmt " and size >= 16:
                body = buf[pos + 8:pos + 8 + size]
                channels = int.from_bytes(body[2:4], "little")
                self.sample_rate = int.from_bytes(body[4:8], "little") or None
                bits = int.from_bytes(body[14:16], "little")
                if channels != 1 or bits != 16:
                    log.warning("clone audio is %s channel(s), %s-bit; expected mono PCM16", channels, bits)
            pos += 8 + size + (size & 1)  # chunks are word-aligned


def split_text(text: str, limit: int = IVC_MAX_CHARS) -> list[str]:
    """Text in pieces the API accepts, cut at a space where one is near."""
    parts: list[str] = []
    rest = text.strip()
    while len(rest) > limit:
        cut = rest.rfind(" ", limit // 2, limit)
        cut = cut if cut > 0 else limit
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return parts


def _clamp_pace(pace: float | None) -> float | None:
    return None if pace is None else max(0.5, min(float(pace), 2.0))


def _pick_rate(rate: int, allowed: tuple[int, ...]) -> int:
    """The pipeline's rate if the API serves it, else 16 kHz (the pipeline resamples)."""
    return rate if rate in allowed else 16000


@dataclass
class SarvamCloneTTSSettings(TTSSettings):
    """voice is the saved clone's provider id (svc-...); pace 0.5 to 2.0."""

    pace: float | None | NotGiven = field(default_factory=lambda: NOT_GIVEN)


class SarvamCloneTTSService(TTSService):
    """Streams a cloned voice from Sarvam IVC, one sentence (utterance) per request.

    Audio is requested at the pipeline's output rate (8 kHz on the phone, 16 kHz
    in the app test). The base class opens each utterance with TTSStartedFrame and
    closes it with TTSStoppedFrame. Pass `client` to share one httpx.AsyncClient;
    otherwise the service makes its own and closes it at cleanup.
    """

    Settings = SarvamCloneTTSSettings
    _settings: SarvamCloneTTSSettings

    def __init__(
        self,
        *,
        api_key: str,
        voice_id: str,
        language: Language | str | None = None,
        pace: float | None = None,
        client: httpx.AsyncClient | None = None,
        base_url: str = SARVAM_BASE_URL,
        fallback_voice: str = FALLBACK_VOICE,
        fallback_model: str = FALLBACK_MODEL,
        sample_rate: int | None = None,
        **kwargs: Any,
    ):
        settings = SarvamCloneTTSSettings(
            model=IVC_MODEL, voice=voice_id, language=language, pace=_clamp_pace(pace)
        )
        super().__init__(
            sample_rate=sample_rate,
            push_start_frame=True,
            push_stop_frames=True,
            settings=settings,
            **kwargs,
        )
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._owns_client = client is None
        self._fallback_voice = fallback_voice
        self._fallback_model = fallback_model

    # ---- pipecat hooks -------------------------------------------------------------

    def can_generate_metrics(self) -> bool:
        return True

    def language_to_service_language(self, language: Language) -> str | None:
        return language_to_sarvam_language(language)

    async def cleanup(self) -> None:
        await super().cleanup()
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        try:
            for part in split_text(text):
                got_audio = False
                try:
                    async for frame in self._stream_clone(part, context_id):
                        got_audio = True
                        yield frame
                except (CloneTTSError, httpx.HTTPError) as e:
                    if got_audio:
                        # Words already played; repeating them in another voice is worse.
                        log.warning("clone voice stream broke mid-utterance: %s", e)
                        continue
                    log.warning("clone voice failed, speaking in the stock voice instead: %s", e)
                    async for frame in self._fallback(part, context_id):
                        yield frame
        finally:
            await self.stop_ttfb_metrics()

    # ---- requests ------------------------------------------------------------------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
            self._owns_client = True
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"api-subscription-key": self._api_key}

    def _language_code(self) -> str | None:
        lang = self._settings.language
        return lang if isinstance(lang, str) and lang else None

    def _pace(self) -> float | None:
        pace = self._settings.pace
        return pace if isinstance(pace, (int, float)) else None

    async def _stream_clone(self, text: str, context_id: str) -> AsyncIterator[Frame]:
        rate = _pick_rate(self.sample_rate, IVC_SAMPLE_RATES)
        fields: dict[str, str] = {
            "voice_id": str(self._settings.voice),
            "text": text,
            "speech_sample_rate": str(rate),
            "output_audio_codec": "linear16",
        }
        language = self._language_code()
        if language in IVC_LANGUAGES:
            fields["language_code"] = language
        pace = self._pace()
        if pace is not None:
            fields["pace"] = str(pace)
        # (None, value) parts force multipart/form-data, which the endpoint requires.
        form = {k: (None, v) for k, v in fields.items()}
        url = f"{self._base_url}{IVC_STREAM_PATH}"
        async with self._http().stream("POST", url, headers=self._headers(), files=form) as resp:
            if resp.status_code != 200:
                body = (await resp.aread())[:300].decode("utf-8", "replace")
                raise CloneTTSError(f"HTTP {resp.status_code}: {body}")
            # Sarvam bills the text once the request is accepted.
            await self.start_tts_usage_metrics(text)
            pcm = PcmStream()
            async for chunk in resp.aiter_bytes():
                audio = pcm.feed(chunk)
                if audio:
                    await self.stop_ttfb_metrics()
                    yield TTSAudioRawFrame(audio, pcm.sample_rate or rate, 1, context_id=context_id)
            tail = pcm.flush()
            if tail:
                yield TTSAudioRawFrame(tail, pcm.sample_rate or rate, 1, context_id=context_id)

    async def _fallback(self, text: str, context_id: str) -> AsyncIterator[Frame]:
        """The utterance once in Bulbul's stock voice (REST, one WAV)."""
        rate = _pick_rate(self.sample_rate, FALLBACK_SAMPLE_RATES)
        payload: dict[str, Any] = {
            "text": text,
            "target_language_code": self._language_code() or "hi-IN",
            "speaker": self._fallback_voice,
            "model": self._fallback_model,
            "speech_sample_rate": rate,
        }
        pace = self._pace()
        if pace is not None:
            payload["pace"] = pace
        url = f"{self._base_url}{BULBUL_PATH}"
        try:
            resp = await self._http().post(url, headers=self._headers(), json=payload)
            if resp.status_code != 200:
                raise CloneTTSError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            audios = resp.json().get("audios") or []
            if not audios:
                raise CloneTTSError("no audio in the response")
            await self.start_tts_usage_metrics(text)
            pcm = PcmStream()
            audio = pcm.feed(base64.b64decode(audios[0])) + pcm.flush()
        except (CloneTTSError, httpx.HTTPError, ValueError) as e:
            log.error("stock voice fallback failed too: %s", e)
            yield ErrorFrame(error=f"clone voice and stock voice both failed: {e}")
            return
        if audio:
            await self.stop_ttfb_metrics()
            yield TTSAudioRawFrame(audio, pcm.sample_rate or rate, 1, context_id=context_id)
