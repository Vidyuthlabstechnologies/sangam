"""Builds the hearing side of a call from the speed knobs (fast/tuning.py)."""

from __future__ import annotations

from typing import Any

from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService, SarvamSTTService
from pipecat.transcriptions.language import Language

from call_engine.fast import endpoint
from call_engine.fast.processors import GatedRealtimeSTT
from call_engine.fast.tuning import Tuning


def make_stt(tuning: Tuning, *, api_key: str, model: str, language: Language) -> Any:
    if tuning.stt == "realtime":
        return GatedRealtimeSTT(
            api_key=api_key,
            gate=tuning.stt_gate,
            settings=SarvamRealtimeSTTService.Settings(
                model=model, language=language, stream_type=tuning.stt_stream,
            ),
        )
    return SarvamSTTService(
        api_key=api_key,
        settings=SarvamSTTService.Settings(model=model, language=language),
    )


def vad_params(tuning: Tuning) -> VADParams:
    return VADParams(stop_secs=tuning.vad_stop_secs)


def turn_params(tuning: Tuning, bcp47: str) -> dict[str, Any]:
    """Extra LLMUserAggregatorParams: how the end of a caller's turn is decided."""
    if not tuning.word_end:
        return {}
    strategies, params = endpoint.strategies(bcp47, tuning.max_wait_secs)
    return {"user_turn_strategies": strategies, "user_turn_strategies_params": params}
