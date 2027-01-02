"""Speed and cost knobs of the call engine (call_engine/fast). No network.

The word rules and knob parsing run everywhere; the Pipecat pieces are
skipped where Pipecat isn't installed (the backend image doesn't have it).
"""

from __future__ import annotations

import array
import math

import pytest

from call_engine.fast.tuning import Tuning
from call_engine.fast.words import clear_ending

# ---- when the caller has finished ------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "हाँ। बोलिए।",
        "कितने का है प्लॉट?",
        "5 बजे ठीक रहेगा।",
        "मेरा नाम रमेश है।",
        "हाँ। ठीक है। धन्यवाद।",
        "और लोन मिलेगा क्या?",
        "साइट विज़िट कब हो सकती है।",
        "ठीक है",
    ],
)
def test_clear_hindi_endings(text):
    assert clear_ending(text, "hi-IN")


@pytest.mark.parametrize(
    "text",
    ["हाँ।", "अच्छा।", "जी", "कल शाम को।", "अच्छा। और।", "मैं सोच रहा था कि", ""],
)
def test_not_clear_endings_wait(text):
    assert not clear_ending(text, "hi-IN")


def test_other_languages_end_only_on_a_question():
    assert clear_ending("ఎంత ఖర్చు అవుతుంది?", "te-IN")
    assert not clear_ending("సరే అండి", "te-IN")


# ---- knobs -----------------------------------------------------------------------


def test_defaults_are_the_fast_settings(monkeypatch):
    for k in [
        "CALL_FAST_VAD_STOP_SECS", "CALL_FAST_STT", "CALL_FAST_STT_GATE", "CALL_FAST_TRIM_LEAD",
        "CALL_FAST_WORD_END", "CALL_FAST_MAX_WAIT_SECS", "CALL_FAST_WARM_LLM", "CALL_FAST_CACHE_LINES",
    ]:
        monkeypatch.delenv(k, raising=False)
    t = Tuning.from_env()
    assert (t.vad_stop_secs, t.stt, t.stt_gate, t.word_end, t.max_wait_secs) == (0.2, "realtime", True, True, 1.2)
    assert t.trim_lead and t.warm_llm and t.cache_lines


def test_each_knob_can_be_switched_back(monkeypatch):
    monkeypatch.setenv("CALL_FAST_VAD_STOP_SECS", "0.5")
    monkeypatch.setenv("CALL_FAST_STT", "streaming")
    monkeypatch.setenv("CALL_FAST_STT_GATE", "0")
    monkeypatch.setenv("CALL_FAST_WORD_END", "off")
    monkeypatch.setenv("CALL_FAST_CACHE_LINES", "false")
    t = Tuning.from_env()
    assert (t.vad_stop_secs, t.stt, t.stt_gate, t.word_end, t.cache_lines) == (0.5, "streaming", False, False, False)


def test_unknown_stt_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("CALL_FAST_STT", "whisper")
    assert Tuning.from_env().stt == "realtime"


def test_baseline_is_the_old_engine():
    b = Tuning.baseline()
    assert (b.vad_stop_secs, b.stt, b.stt_gate, b.word_end, b.cache_lines) == (0.5, "streaming", False, False, False)


# ---- Pipecat pieces --------------------------------------------------------------


def _tone(seconds: float, rate: int = 8000, amp: int = 4000) -> bytes:
    n = int(seconds * rate)
    return array.array("h", (int(amp * math.sin(i / 3)) for i in range(n))).tobytes()


def _silence(seconds: float, rate: int = 8000) -> bytes:
    return bytes(2 * int(seconds * rate))


def test_fixed_line_trim_and_key():
    pytest.importorskip("pipecat")
    from call_engine.fast import fixed_lines

    pcm = _silence(0.3) + _tone(1.0) + _silence(0.5)
    out = fixed_lines.trim(pcm, 8000)
    assert 1.0 <= len(out) / 16000 <= 1.1
    v = fixed_lines.Voice("bulbul:v4-flash", "kavya_hi_conversational", "hi-IN", None, 8000)
    assert v.key("नमस्ते ") == v.key("नमस्ते")
    assert v.key("नमस्ते") != fixed_lines.Voice("bulbul:v4-flash", "other", "hi-IN", None, 8000).key("नमस्ते")


def test_fixed_line_lookup_from_disk(tmp_path, monkeypatch):
    pytest.importorskip("pipecat")
    from call_engine.fast import fixed_lines

    monkeypatch.setenv("CALL_FAST_LINE_CACHE_DIR", str(tmp_path))
    v = fixed_lines.Voice("bulbul:v4-flash", "kavya_hi_conversational", "hi-IN", 1.0, 8000)
    assert fixed_lines.lookup(v, "line on disk") is None
    (tmp_path / f"{v.key('line on disk')}.pcm").write_bytes(b"\x01\x02" * 10)
    assert fixed_lines.lookup(v, "line on disk") == b"\x01\x02" * 10


@pytest.mark.asyncio
async def test_lead_trim_cuts_only_the_leading_silence():
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import TTSAudioRawFrame, TTSStartedFrame

    from call_engine.fast.processors import LeadTrim

    p = LeadTrim()
    frames = [
        TTSStartedFrame(),
        TTSAudioRawFrame(_silence(0.1), 8000, 1),
        TTSAudioRawFrame(_silence(0.05) + _tone(0.2), 8000, 1),
        TTSAudioRawFrame(_silence(0.1), 8000, 1),
    ]
    from pipecat.tests.utils import run_test

    down, _ = await run_test(p, frames_to_send=frames, expected_down_frames=[TTSStartedFrame, TTSAudioRawFrame, TTSAudioRawFrame])
    first, second = down[1], down[2]
    assert abs(len(first.audio) / 16000 - 0.2) < 0.01  # the pause before speech is gone
    assert len(second.audio) == len(_silence(0.1))  # silence inside the reply stays
    assert abs(p.total_trimmed_s - 0.15) < 0.01


@pytest.mark.asyncio
async def test_gated_stt_sends_only_speech_plus_lead_in(monkeypatch):
    pytest.importorskip("pipecat")
    from pipecat.frames.frames import (
        InputAudioRawFrame,
        VADUserStartedSpeakingFrame,
        VADUserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection
    from pipecat.services.sarvam.stt import SarvamRealtimeSTTService

    from call_engine.fast import processors

    sent: list[bytes] = []

    async def fake_send(self, frame, direction):
        sent.append(frame.audio)

    async def fake_process_frame(self, frame, direction):
        return None

    monkeypatch.setattr(SarvamRealtimeSTTService, "process_audio_frame", fake_send)
    monkeypatch.setattr(SarvamRealtimeSTTService, "process_frame", fake_process_frame)
    stt = processors.GatedRealtimeSTT(api_key="test")
    down = FrameDirection.DOWNSTREAM
    chunk = lambda: InputAudioRawFrame(audio=_silence(0.02), sample_rate=8000, num_channels=1)
    for _ in range(100):  # 2 s of the line before the caller talks
        await stt.process_audio_frame(chunk(), down)
    assert sent == []
    await stt.process_frame(VADUserStartedSpeakingFrame(), down)
    lead_in = sum(len(a) for a in sent) / 16000
    assert abs(lead_in - processors.LEAD_IN_S) <= 0.02
    for _ in range(50):  # 1 s of speech
        await stt.process_audio_frame(chunk(), down)
    await stt.process_frame(VADUserStoppedSpeakingFrame(), down)
    for _ in range(100):  # 2 s of the agent talking
        await stt.process_audio_frame(chunk(), down)
    assert abs(stt.sent_seconds - (lead_in + 1.0)) < 0.03


def test_fixed_line_key_names_the_clone():
    fl = pytest.importorskip("call_engine.fast.fixed_lines")
    stock = fl.Voice("bulbul:v3", "kavya", "hi-IN", None, 8000)
    clone_a = fl.Voice("bulbul:v3", "kavya", "hi-IN", None, 8000, clone_id="svc-a")
    clone_b = fl.Voice("bulbul:v3", "kavya", "hi-IN", None, 8000, clone_id="svc-b")
    keys = {v.key("Namaste") for v in (stock, clone_a, clone_b)}
    assert len(keys) == 3


def test_fixed_line_from_clone_endpoint(monkeypatch):
    import asyncio

    import httpx

    fl = pytest.importorskip("call_engine.fast.fixed_lines")
    seen: dict = {}
    pcm = (b"\x00\x00" * 400) + (b"\x10\x27" * 800)  # silence then voice

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content
        seen["ctype"] = request.headers["content-type"]
        return httpx.Response(200, content=pcm)

    real = httpx.AsyncClient
    monkeypatch.setattr(fl.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    voice = fl.Voice("bulbul:v3", "", "hi-IN", 1.1, 8000, clone_id="svc-xyz")
    audio = asyncio.run(fl.fetch("k", voice, "Namaste ji"))
    assert seen["url"] == fl.CLONE_URL
    assert seen["ctype"].startswith("multipart/form-data")
    for part in (b"svc-xyz", b"Namaste ji", b"linear16", b"hi-IN", b"1.1"):
        assert part in seen["body"]
    assert audio and audio[:2] != b"\x00\x00"  # leading silence trimmed
    assert fl.lookup(voice, "Namaste ji") == audio
