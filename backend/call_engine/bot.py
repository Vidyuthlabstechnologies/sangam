"""The live call: phone audio in, Sarvam hearing, thinking and speaking, audio out.

Pipeline: Plivo media stream -> Sarvam Saaras v4 (speech to text) ->
sarvam-105b-conversations (reply) -> Sarvam Bulbul (text to speech) -> Plivo.
Silero VAD decides when the caller has finished; the turn-taking work from the
December research replaces it in week 2.

Pipecat is imported here only, so the rest of the service (and the backend's
test suite) does not need it installed.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    EndFrame,
    Frame,
    MetricsFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSTextFrame,
)
from pipecat.metrics.metrics import (
    LLMUsageMetricsData,
    STTUsageMetricsData,
    TTSUsageMetricsData,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.services.sarvam.llm import SarvamLLMService
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

from call_engine.agent import AgentConfig
from call_engine.costs import CallUsage

LLM_MODEL = "sarvam-105b-conversations"
STT_MODEL = "saaras:v4"


def pipecat_language(locale: str) -> Language:
    # Sarvam writes Odia as od-IN; Pipecat's enum uses the ISO code or-IN.
    if locale == "od-IN":
        return Language.OR_IN
    return Language(locale)


def record_metrics(usage: CallUsage, data: list[Any]) -> None:
    """Add one MetricsFrame's usage entries to the call's totals."""
    for item in data:
        if isinstance(item, TTSUsageMetricsData):
            usage.tts_chars += int(item.value)
        elif isinstance(item, LLMUsageMetricsData):
            v = item.value
            usage.add_llm(v.prompt_tokens, v.completion_tokens, v.cache_read_input_tokens)
        elif isinstance(item, STTUsageMetricsData):
            usage.stt_seconds += float(item.value.audio_seconds)


def add_line(transcript: list[dict[str, str]], role: str, text: str) -> None:
    """Append text to the transcript, joining pieces of the same turn."""
    text = text.strip()
    if not text:
        return
    if transcript and transcript[-1]["role"] == role:
        transcript[-1]["text"] = f"{transcript[-1]['text']} {text}"
    else:
        transcript.append({"role": role, "text": text})


class TranscriptTap(FrameProcessor):
    """Records what the caller said (after STT) or what the agent said (after TTS)."""

    def __init__(self, transcript: list[dict[str, str]], **kwargs: Any):
        super().__init__(**kwargs)
        self.transcript = transcript

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            add_line(self.transcript, "caller", frame.text)
        elif isinstance(frame, TTSTextFrame):
            add_line(self.transcript, "agent", frame.text)
        await self.push_frame(frame, direction)


class CostMeter(FrameProcessor):
    """Adds up what the call used from the services' usage metrics."""

    def __init__(self, usage: CallUsage, **kwargs: Any):
        super().__init__(**kwargs)
        self.usage = usage

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, MetricsFrame):
            record_metrics(self.usage, frame.data)
        await self.push_frame(frame, direction)


def build_worker(
    transport: FastAPIWebsocketTransport,
    *,
    agent: AgentConfig,
    usage: CallUsage,
    sarvam_api_key: str,
    transcript: list[dict[str, str]] | None = None,
) -> PipelineWorker:
    """Wire hearing, thinking and speaking between the phone line's input and output."""
    language = pipecat_language(agent.locale)
    stt = SarvamSTTService(
        api_key=sarvam_api_key,
        settings=SarvamSTTService.Settings(model=STT_MODEL, language=language),
    )
    llm = SarvamLLMService(
        api_key=sarvam_api_key,
        settings=SarvamLLMService.Settings(model=LLM_MODEL),
    )
    tts = SarvamTTSService(
        api_key=sarvam_api_key,
        settings=SarvamTTSService.Settings(
            model=agent.tts_model, voice=agent.tts_voice, language=language
        ),
    )

    # The opening line is spoken straight away (see run_call) and lands in the
    # context as the agent's first turn, so the AI disclosure is said word for
    # word and the caller answers it before the model speaks again.
    context = LLMContext([{"role": "system", "content": agent.system_prompt()}])
    user_agg, assistant_agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.5)),
        ),
    )
    meter = CostMeter(usage)
    tap = TranscriptTap(transcript if transcript is not None else [])

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            tap,
            user_agg,
            llm,
            tts,
            TranscriptTap(tap.transcript),
            meter,
            transport.output(),
            assistant_agg,
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=8000,
            audio_out_sample_rate=8000,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )
    return worker


async def run_call(
    websocket: Any,
    *,
    stream_id: str,
    call_uuid: str | None,
    agent: AgentConfig,
    usage: CallUsage,
    sarvam_api_key: str,
    plivo_auth_id: str,
    plivo_auth_token: str,
    transcript: list[dict[str, str]] | None = None,
) -> None:
    """Hold one conversation on an accepted Plivo media-stream websocket."""
    usage.tts_model = agent.tts_model

    serializer = PlivoFrameSerializer(
        stream_id=stream_id,
        call_id=call_uuid,
        auth_id=plivo_auth_id,
        auth_token=plivo_auth_token,
    )
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=serializer,
        ),
    )

    worker = build_worker(
        transport, agent=agent, usage=usage, sarvam_api_key=sarvam_api_key, transcript=transcript
    )
    runner = WorkerRunner(handle_sigint=False)
    started = time.monotonic()

    async def hang_up_at_limit() -> None:
        await asyncio.sleep(agent.max_call_seconds)
        logger.info(f"call {call_uuid}: reached {agent.max_call_seconds}s limit, ending")
        await worker.queue_frames([EndFrame()])

    limit_task: asyncio.Task | None = None

    @transport.event_handler("on_client_connected")
    async def _connected(_transport, _client):
        nonlocal limit_task
        limit_task = asyncio.create_task(hang_up_at_limit())
        await worker.queue_frames([TTSSpeakFrame(agent.opening_line())])

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(_transport, _client):
        await worker.cancel()

    try:
        await runner.add_workers(worker)
        await runner.run()
    finally:
        if limit_task:
            limit_task.cancel()
        usage.call_seconds = time.monotonic() - started
        # Sarvam's streaming STT bills every second it is fed; if the service
        # reported nothing, assume it heard the whole call.
        if usage.stt_seconds <= 0:
            usage.stt_seconds = usage.call_seconds
