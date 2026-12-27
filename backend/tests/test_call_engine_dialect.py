"""The call engine follows the caller's dialect: TurnStart switches TTS language and voice, and reports it."""
from __future__ import annotations

import pytest

from app.core.dialects.live import Caller, plan_live_call
from call_engine.runtime import Runtime

pytest.importorskip("pipecat")

KAVYA = {"engine": "bulbul", "voice_id": "kavya_hi_conversational", "provider_voice_id": None,
         "tts_model": "bulbul:v4-flash", "pace": 1.0, "language": "hi"}
CLONE = {"engine": "sarvam_ivc", "voice_id": "clone:abc", "provider_voice_id": "svc-1",
         "tts_model": None, "pace": 1.0, "language": "hi"}


def runtime(voice=KAVYA, voice_id=None) -> Runtime:
    plan = plan_live_call(
        mode="auto", voice_setting=None, agent_language="hi", extra_languages=["te"], agent_voice_id=voice_id,
        voice=voice, has_custom_opening=False, direction="outbound",
        caller=Caller(phone="+919912345678", variables={"pincode": "520001"}), business="Sri Clinic",
    )
    return Runtime.model_validate({
        "language": plan.language, "extra_languages": ["hi"], "system_prompt": "prompt",
        "opening_line": plan.opener, "voice": plan.voice, "dialect": plan.block,
    })


class FakeTTS:
    def __init__(self, model="bulbul:v4-flash"):
        self.settings = type("S", (), {"model": model})()


async def one_turn(rt: Runtime, text: str, tts=None):
    from pipecat.frames.frames import LLMContextFrame, TTSUpdateSettingsFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    from call_engine.bot import CallState, TurnStart

    state = CallState.for_runtime(rt)
    events: list = []
    proc = TurnStart(state, tts=tts, on_event=lambda type_, **f: events.append((type_, f)))
    ctx = LLMContext([{"role": "system", "content": "prompt"}, {"role": "assistant", "content": rt.opening_line}])
    ctx.add_message({"role": "user", "content": text})
    down, _ = await run_test(proc, frames_to_send=[LLMContextFrame(context=ctx)])
    updates = [f for f in down if isinstance(f, TTSUpdateSettingsFrame)]
    return state, events, updates, ctx


@pytest.mark.asyncio
async def test_caller_answering_in_hindi_moves_voice_and_language():
    tts = FakeTTS()
    state, events, updates, ctx = await one_turn(runtime(), "मुझे तेलुगु नहीं आती, हिंदी में बात कीजिए", tts)
    assert state.language == "hi" and state.live.language == "hi"
    assert len(updates) == 1 and updates[0].service is tts
    assert str(updates[0].delta.language).endswith("hi-IN") or "HI" in str(updates[0].delta.language)
    assert updates[0].delta.voice and "_hi_" in updates[0].delta.voice
    assert events and events[0][0] == "dialect" and events[0][1]["language"] == "hi"
    notes = [m["content"] for m in ctx.get_messages() if m["role"] == "system"][1:]
    assert any("Hindi" in n for n in notes)


@pytest.mark.asyncio
async def test_a_cloned_voice_keeps_its_voice_and_changes_only_language():
    state, events, updates, _ = await one_turn(runtime(CLONE, "clone:abc"), "मुझे तेलुगु नहीं आती, हिंदी में बात कीजिए",
                                               FakeTTS("sarvam-ivc"))
    assert len(updates) == 1
    from pipecat.services.settings import NOT_GIVEN  # type: ignore[attr-defined]

    assert updates[0].delta.voice is NOT_GIVEN or updates[0].delta.voice is None


@pytest.mark.asyncio
async def test_a_short_reply_changes_nothing():
    state, events, updates, ctx = await one_turn(runtime(), "ok", FakeTTS())
    assert state.language == "te" and not updates and not events
    notes = [m["content"] for m in ctx.get_messages() if m["role"] == "system"][1:]
    assert notes == ["Keep replying in Telugu, the language of this call."]


def test_stt_hears_in_auto_detect_only_for_a_multilingual_dialect_call(monkeypatch):
    from call_engine.bot import stt_auto_language

    rt = runtime()
    assert stt_auto_language(rt)
    assert not stt_auto_language(rt.model_copy(update={"extra_languages": []}))
    assert not stt_auto_language(rt.model_copy(update={"dialect": None}))
    monkeypatch.setenv("CALL_STT_AUTO_LANGUAGE", "0")
    assert not stt_auto_language(rt)
