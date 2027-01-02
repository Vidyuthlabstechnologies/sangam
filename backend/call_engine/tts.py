"""The agent's speaking service: Bulbul for a stock voice, Sarvam IVC for a cloned one."""

from __future__ import annotations

from typing import Any

import httpx
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.services.tts_service import TTSService
from pipecat.transcriptions.language import Language

from call_engine.clone_tts import SarvamCloneTTSService
from call_engine.runtime import DEFAULT_VOICE, Runtime, VoiceSpec


def make_tts(
    runtime_or_voice: Runtime | VoiceSpec,
    sample_rate: int | None,
    api_key: str,
    *,
    language: Language | None = None,
    client: httpx.AsyncClient | None = None,
) -> TTSService:
    """The TTS service for an agent's voice.

    sample_rate None leaves it to the pipeline (audio_out_sample_rate), which is
    what build_worker relies on. language defaults to the runtime's locale, or
    hi-IN for a bare VoiceSpec.
    """
    if isinstance(runtime_or_voice, Runtime):
        voice = runtime_or_voice.voice
        model, speaker = runtime_or_voice.tts_model, runtime_or_voice.tts_voice
        locale = runtime_or_voice.bcp47
    else:
        voice = runtime_or_voice
        model = voice.tts_model or ("bulbul:v4-flash" if voice.voice_id else "bulbul:v3")
        speaker = voice.voice_id or DEFAULT_VOICE
        locale = "hi-IN"
    if language is None:
        language = _language(locale)

    if voice.is_clone:
        return SarvamCloneTTSService(
            api_key=api_key,
            voice_id=str(voice.provider_voice_id),
            language=language,
            pace=voice.pace,
            client=client,
            sample_rate=sample_rate,
        )

    # Bulbul, exactly as bot.py built it before cloned voices.
    tts_kw: dict[str, Any] = {"model": model, "voice": speaker, "language": language}
    if voice.pace is not None:
        tts_kw["pace"] = voice.pace
    extra: dict[str, Any] = {"sample_rate": sample_rate} if sample_rate else {}
    return SarvamTTSService(api_key=api_key, settings=SarvamTTSService.Settings(**tts_kw), **extra)


def _language(locale: str) -> Language:
    # Same mapping as bot.pipecat_language (Sarvam's od-IN is Pipecat's or-IN).
    if locale == "od-IN":
        return Language.OR_IN
    try:
        return Language(locale)
    except ValueError:
        return Language.HI_IN
