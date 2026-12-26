"""Cloned-voice speech (Sarvam IVC) in the call engine.

Every Sarvam request goes to an httpx.MockTransport, so nothing here reaches
the network or bills anything.
"""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import (
    ErrorFrame,
    MetricsFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
)
from pipecat.metrics.metrics import TTSUsageMetricsData
from pipecat.pipeline.worker import PipelineParams
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.tests.utils import run_test
from pipecat.transcriptions.language import Language

from call_engine import bot
from call_engine.clone_tts import (
    IVC_MODEL,
    PcmStream,
    SarvamCloneTTSService,
    split_text,
)
from call_engine.costs import CallUsage, price
from call_engine.runtime import Runtime, VoiceSpec
from call_engine.tts import make_tts

KEY = "test-sarvam-key"
SVC = "svc-123e4567-e89b-12d3-a456-426614174000"
BASE: dict[str, Any] = {"system_prompt": "You are the front desk.", "opening_line": "नमस्ते", "language": "hi"}
CLONE_VOICE = {
    "engine": "sarvam_ivc", "voice_id": "vc_owner_1", "provider_voice_id": SVC,
    "tts_model": "sarvam-ivc", "pace": 1.1,
}


def wav_header(rate: int, extra_chunk: bool = False) -> bytes:
    """A streamed RIFF header: unknown sizes, optionally a LIST chunk before data."""
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    out = b"RIFF" + b"\xff\xff\xff\xff" + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
    if extra_chunk:
        out += b"LIST" + struct.pack("<I", 4) + b"INFO"
    return out + b"data" + b"\xff\xff\xff\xff"


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for c in self._chunks:
            yield c


def service(handler: Callable[[httpx.Request], httpx.Response], rate: int = 8000, **kw: Any) -> SarvamCloneTTSService:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    svc = SarvamCloneTTSService(api_key=KEY, voice_id=SVC, language=Language.HI_IN, client=client, **kw)
    svc._sample_rate = rate  # set by the pipeline's StartFrame in a real call
    return svc


async def collect(svc: SarvamCloneTTSService, text: str) -> list[Any]:
    return [f async for f in svc.run_tts(text, "ctx-1") if f is not None]


def form_fields(request: httpx.Request) -> dict[str, str]:
    body = request.read().decode()
    out: dict[str, str] = {}
    for part in body.split("--")[1:]:
        if 'name="' not in part:
            continue
        name = part.split('name="', 1)[1].split('"', 1)[0]
        out[name] = part.split("\r\n\r\n", 1)[1].rsplit("\r\n", 1)[0]
    return out


# ---- streaming ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streamed_pcm_chunks_become_audio_frames() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        # chunk boundaries fall mid-sample on purpose
        return httpx.Response(200, stream=Stream([b"\x01\x02\x03", b"\x04\x05", b"\x06\x07\x08"]))

    svc = service(handler)
    frames = await collect(svc, "नमस्ते, कैसे हैं आप?")
    audio = [f for f in frames if isinstance(f, TTSAudioRawFrame)]
    assert b"".join(f.audio for f in audio) == bytes(range(1, 9))
    assert all(len(f.audio) % 2 == 0 and f.sample_rate == 8000 and f.context_id == "ctx-1" for f in audio)

    (req,) = seen
    assert str(req.url) == "https://api.sarvam.ai/voices/clone/stream"
    assert req.headers["api-subscription-key"] == KEY
    assert req.headers["content-type"].startswith("multipart/form-data")
    fields = form_fields(req)
    assert fields == {
        "voice_id": SVC, "text": "नमस्ते, कैसे हैं आप?", "speech_sample_rate": "8000",
        "output_audio_codec": "linear16", "language_code": "hi-IN",
    }


@pytest.mark.asyncio
async def test_app_test_asks_for_16k_and_pace() -> None:
    fields: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        fields.update(form_fields(request))
        return httpx.Response(200, stream=Stream([b"\x00\x00"]))

    await collect(service(handler, rate=16000, pace=1.25), "hello")
    assert fields["speech_sample_rate"] == "16000"
    assert fields["pace"] == "1.25"


@pytest.mark.asyncio
async def test_wav_header_is_stripped_and_its_rate_used() -> None:
    pcm = bytes(range(10))
    header = wav_header(16000, extra_chunk=True)

    def handler(request: httpx.Request) -> httpx.Response:
        # the header itself is split across chunks
        return httpx.Response(200, stream=Stream([header[:7], header[7:30], header[30:] + pcm[:3], pcm[3:]]))

    frames = await collect(service(handler), "hi")
    audio = [f for f in frames if isinstance(f, TTSAudioRawFrame)]
    assert b"".join(f.audio for f in audio) == pcm
    assert {f.sample_rate for f in audio} == {16000}


def test_pcm_stream_raw_and_wav() -> None:
    raw = PcmStream()
    assert raw.feed(b"\x01") == b""  # not enough to sniff yet
    assert raw.feed(b"\x02\x03\x04\x05") == b"\x01\x02\x03\x04"
    assert raw.flush() == b""  # the odd byte is dropped
    assert raw.sample_rate is None

    wav = PcmStream()
    assert wav.feed(wav_header(8000) + b"\x09\x0a") == b"\x09\x0a"
    assert wav.sample_rate == 8000


def test_long_text_is_split_under_the_limit() -> None:
    text = " ".join(["शब्द"] * 400)  # 1,999 characters
    parts = split_text(text)
    assert len(parts) == 2 and all(len(p) <= 1000 for p in parts)
    assert " ".join(parts) == text


# ---- fallback -----------------------------------------------------------------------


def bulbul_response(rate: int, pcm: bytes) -> httpx.Response:
    return httpx.Response(200, json={"audios": [base64.b64encode(wav_header(rate) + pcm).decode()]})


@pytest.mark.parametrize("status", [400, 403, 429, 503])
@pytest.mark.asyncio
async def test_http_error_falls_back_to_the_stock_voice(status: int) -> None:
    calls: list[tuple[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/voices/clone/stream":
            calls.append(("clone", None))
            return httpx.Response(status, json={"error": {"message": "nope", "code": "x", "request_id": None}})
        calls.append(("bulbul", request.read()))
        return bulbul_response(8000, b"\x11\x22\x33\x44")

    frames = await collect(service(handler), "आपका स्वागत है")
    audio = [f for f in frames if isinstance(f, TTSAudioRawFrame)]
    assert b"".join(f.audio for f in audio) == b"\x11\x22\x33\x44"
    assert not [f for f in frames if isinstance(f, ErrorFrame)]
    assert [c[0] for c in calls] == ["clone", "bulbul"]
    sent = json.loads(calls[1][1])
    assert sent["model"] == "bulbul:v3" and sent["speaker"] == "shubh"
    assert sent["target_language_code"] == "hi-IN" and sent["speech_sample_rate"] == 8000
    assert sent["text"] == "आपका स्वागत है"


@pytest.mark.asyncio
async def test_connection_error_falls_back() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/voices/clone/stream":
            raise httpx.ConnectError("down", request=request)
        return bulbul_response(8000, b"\x01\x02")

    frames = await collect(service(handler), "hi")
    assert [f.audio for f in frames if isinstance(f, TTSAudioRawFrame)] == [b"\x01\x02"]


@pytest.mark.asyncio
async def test_mid_stream_break_does_not_repeat_in_another_voice() -> None:
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"\x01\x02\x03\x04"
            raise httpx.ReadError("reset")

    paths: list[str] = []

    class Live(httpx.AsyncBaseTransport):
        # MockTransport reads the whole body up front; a break must happen while streaming.
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(200, stream=Broken())

    svc = SarvamCloneTTSService(api_key=KEY, voice_id=SVC, client=httpx.AsyncClient(transport=Live()))
    svc._sample_rate = 8000
    frames = await collect(svc, "hi")
    assert [f.audio for f in frames if isinstance(f, TTSAudioRawFrame)] == [b"\x01\x02\x03\x04"]
    assert paths == ["/voices/clone/stream"]


@pytest.mark.asyncio
async def test_both_failing_reports_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "down"}})

    frames = await collect(service(handler), "hi")
    assert not [f for f in frames if isinstance(f, TTSAudioRawFrame)]
    assert len([f for f in frames if isinstance(f, ErrorFrame)]) == 1


# ---- in a pipeline: started/stopped frames and the character meter -------------------


@pytest.mark.asyncio
async def test_pipeline_frames_and_usage_metrics_reach_the_meter() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Stream([b"\x00\x01" * 400]))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    svc = SarvamCloneTTSService(api_key=KEY, voice_id=SVC, language=Language.HI_IN, client=client)
    text = "आपकी अपॉइंटमेंट कल है।"
    down, _ = await run_test(
        svc,
        frames_to_send=[TTSSpeakFrame(text)],
        pipeline_params=PipelineParams(audio_out_sample_rate=8000, enable_metrics=False, enable_usage_metrics=True),
    )
    kinds = [type(f) for f in down]
    assert TTSStartedFrame in kinds and TTSStoppedFrame in kinds
    assert kinds.index(TTSStartedFrame) < kinds.index(TTSAudioRawFrame) < kinds.index(TTSStoppedFrame)
    assert all(f.sample_rate == 8000 for f in down if isinstance(f, TTSAudioRawFrame))

    usage = CallUsage(tts_model=IVC_MODEL)
    for f in down:
        if isinstance(f, MetricsFrame):
            bot.record_metrics(usage, f.data)
    assert usage.tts_chars == len(text)
    assert any(isinstance(d, TTSUsageMetricsData) for f in down if isinstance(f, MetricsFrame) for d in f.data)


def test_clone_characters_priced_like_bulbul_v4_flash() -> None:
    clone = price(CallUsage(tts_chars=1000, tts_model=IVC_MODEL))
    flash = price(CallUsage(tts_chars=1000, tts_model="bulbul:v4-flash"))
    assert clone.tts == flash.tts == 2.0


# ---- make_tts and the runtime's voice block -----------------------------------------


def test_make_tts_bulbul_matches_the_old_construction() -> None:
    rt = Runtime(**BASE, voice={"voice_id": "kavya_hi_conversational", "tts_model": "bulbul:v4-flash", "pace": 1.1})
    tts = make_tts(rt, None, KEY, language=Language.HI_IN)
    assert type(tts) is SarvamTTSService
    old = SarvamTTSService(
        api_key=KEY,
        settings=SarvamTTSService.Settings(
            model="bulbul:v4-flash", voice="kavya_hi_conversational", language=Language.HI_IN, pace=1.1
        ),
    )
    for attr in ("model", "voice", "language", "pace"):
        assert getattr(tts._settings, attr) == getattr(old._settings, attr)


def test_make_tts_default_voice_when_none_named() -> None:
    tts = make_tts(Runtime(**BASE), None, KEY)
    assert type(tts) is SarvamTTSService
    assert tts._settings.model == "bulbul:v3" and tts._settings.voice == "shubh"


def test_make_tts_clone_and_bare_voice_spec() -> None:
    rt = Runtime(**BASE, voice=CLONE_VOICE)
    tts = make_tts(rt, 8000, KEY)
    assert isinstance(tts, SarvamCloneTTSService)
    assert tts._settings.voice == SVC and tts._settings.model == IVC_MODEL
    assert tts._settings.language == "hi-IN" and tts._settings.pace == 1.1

    bare = make_tts(VoiceSpec(**CLONE_VOICE), None, KEY, language=Language.TA_IN)
    assert isinstance(bare, SarvamCloneTTSService) and bare._settings.language == "ta-IN"
    assert type(make_tts(VoiceSpec(voice_id="shubh"), None, KEY)) is SarvamTTSService


def test_bot_services_use_make_tts() -> None:
    _, _, tts = bot.sarvam_services(Runtime(**BASE, voice=CLONE_VOICE), KEY)
    assert isinstance(tts, SarvamCloneTTSService)
    _, _, tts = bot.sarvam_services(Runtime(**BASE), KEY)
    assert type(tts) is SarvamTTSService


def test_runtime_parses_old_voice_block() -> None:
    rt = Runtime(**BASE, voice={"voice_id": "kavya_hi_conversational", "tts_model": "bulbul:v4-flash", "pace": 1.0})
    assert rt.voice.engine == "bulbul" and not rt.voice.is_clone
    assert rt.voice.provider_voice_id is None
    assert rt.tts_model == "bulbul:v4-flash" and rt.tts_voice == "kavya_hi_conversational"
    assert Runtime(**BASE).voice.engine == "bulbul"


def test_runtime_parses_clone_voice_block() -> None:
    rt = Runtime(**BASE, voice=CLONE_VOICE)
    assert rt.voice.is_clone and rt.voice.provider_voice_id == SVC
    assert rt.tts_model == IVC_MODEL  # what costs.py prices the call's characters under


def test_clone_without_provider_id_degrades_to_default_bulbul() -> None:
    rt = Runtime(**BASE, voice={"engine": "sarvam_ivc", "voice_id": "vc_owner_1", "tts_model": "sarvam-ivc"})
    assert not rt.voice.is_clone
    assert rt.tts_model == "bulbul:v3" and rt.tts_voice == "shubh"  # never our own id as a speaker


def test_unknown_engine_and_inferred_clone() -> None:
    assert Runtime(**BASE, voice={"engine": "elevenlabs", "voice_id": "shubh"}).voice.engine == "bulbul"
    inferred = VoiceSpec(tts_model="sarvam-ivc", provider_voice_id=SVC)
    assert inferred.is_clone
