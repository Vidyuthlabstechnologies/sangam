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
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    FunctionCallResultProperties,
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
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.sarvam.llm import SarvamLLMService
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

from call_engine.agent import TRANSFER_TOOL, AgentConfig
from call_engine.costs import CallUsage

LLM_MODEL = "sarvam-105b-conversations"
STT_MODEL = "saaras:v4"

# How long the handover line may take to play before the call moves anyway.
HANDOVER_SPEAK_TIMEOUT = 15.0
# Let the last of the audio leave Plivo's buffer before the stream is cut.
HANDOVER_GRACE = 0.6

# Asks the engine to put a person on the line. Takes a reason only for the log.
TRANSFER_SCHEMA = FunctionSchema(
    name=TRANSFER_TOOL,
    description=(
        "Connect the caller to a human colleague. Use only when the caller has agreed "
        "to be connected, after asking for a person or being upset."
    ),
    properties={
        "reason": {"type": "string", "description": "A few words on why the caller wants a person."}
    },
    required=[],
)

# The server's part of a handover: ask Plivo to move the call. Takes who asked
# ("agent" or "admin") and a reason, and says whether Plivo accepted.
TransferFn = Callable[[str, str], Awaitable[bool]]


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


class SpeechWatch(FrameProcessor):
    """Counts the times the agent finishes speaking, so a handover waits for its line."""

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self.stops = 0
        self._changed = asyncio.Event()

    def stopped(self) -> None:
        self.stops += 1
        self._changed.set()

    async def wait_for_stop(self, after: int, timeout: float) -> bool:
        """Wait until the agent has stopped speaking more than `after` times."""

        async def _wait() -> None:
            while self.stops <= after:
                self._changed.clear()
                await self._changed.wait()

        try:
            await asyncio.wait_for(_wait(), timeout)
            return True
        except TimeoutError:
            return False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStoppedSpeakingFrame) and direction == FrameDirection.DOWNSTREAM:
            self.stopped()
        await self.push_frame(frame, direction)


class Handover:
    """Hands a live call to a person: say so, let it play, then move the call.

    The same path serves the model's transfer_to_human tool and the admin route.
    Once Plivo takes the call to the person, our media stream closes; the
    serializer must not hang the call up then, so auto hang-up is switched off
    for the transfer and back on if it fails.
    """

    def __init__(
        self,
        *,
        agent: AgentConfig,
        speak: Callable[[str], Awaitable[None]],
        speech: SpeechWatch,
        transfer: TransferFn,
        serializer: Any = None,
        on_moved: Callable[[], None] | None = None,
    ):
        self.agent = agent
        self.speak = speak
        self.speech = speech
        self.transfer = transfer
        self.serializer = serializer
        self.on_moved = on_moved
        self.started = False
        self._tasks: set[asyncio.Task] = set()

    def _auto_hang_up(self, on: bool) -> None:
        params = getattr(self.serializer, "_params", None)
        if params is not None and hasattr(params, "auto_hang_up"):
            params.auto_hang_up = on

    async def run(self, by: str, reason: str = "") -> bool:
        if self.started:
            return False
        self.started = True
        before = self.speech.stops
        await self.speak(self.agent.handover_line())
        if not await self.speech.wait_for_stop(before, HANDOVER_SPEAK_TIMEOUT):
            logger.warning("handover line did not finish playing in time; transferring anyway")
        await asyncio.sleep(HANDOVER_GRACE)
        self._auto_hang_up(False)
        ok = await self.transfer(by, reason)
        if ok:
            if self.on_moved:
                self.on_moved()
            return True
        self._auto_hang_up(True)
        self.started = False
        await self.speak(self.agent.handover_failed_line())
        return False

    def start(self, by: str, reason: str = "") -> asyncio.Task:
        """Run the handover in the background, out of reach of interruptions."""
        task = asyncio.create_task(self.run(by, reason))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def tool(self, params: FunctionCallParams) -> None:
        """The model's transfer_to_human tool. The engine speaks from here on."""
        reason = str(params.arguments.get("reason") or "")[:200]
        if self.started:
            result = {"status": "already connecting"}
        else:
            self.start("agent", reason)
            result = {"status": "connecting"}
        await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=False))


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
    speech: SpeechWatch | None = None,
    handover: Handover | None = None,
) -> PipelineWorker:
    """Wire hearing, thinking and speaking between the phone line's input and output.

    With a handover (the agent has a handover number), the model gets the
    transfer_to_human tool.
    """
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
    messages: list[Any] = [{"role": "system", "content": agent.system_prompt()}]
    if handover is not None and agent.handover_number:
        context = LLMContext(messages, tools=ToolsSchema(standard_tools=[TRANSFER_SCHEMA]))
        llm.register_function(TRANSFER_TOOL, handover.tool)
    else:
        context = LLMContext(messages)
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
            speech or SpeechWatch(),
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
    transfer: TransferFn | None = None,
    on_handover_ready: Callable[[Handover], None] | None = None,
) -> None:
    """Hold one conversation on an accepted Plivo media-stream websocket.

    With `transfer`, the call can be handed to a person: by the model's tool
    when the agent has a handover number, or by the admin route through the
    Handover given to `on_handover_ready`.
    """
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

    speech = SpeechWatch()
    limit_task: asyncio.Task | None = None
    handover: Handover | None = None
    # The worker, once built; the handover speaks through it.
    built: list[PipelineWorker] = []

    async def speak(text: str) -> None:
        frame = TTSSpeakFrame(text)
        frame.interruptible = False
        await built[0].queue_frames([frame])

    def moved() -> None:
        # The person now has the call; our time limit no longer applies.
        if limit_task:
            limit_task.cancel()

    if transfer is not None:
        handover = Handover(
            agent=agent, speak=speak, speech=speech, transfer=transfer,
            serializer=serializer, on_moved=moved,
        )

    worker = build_worker(
        transport, agent=agent, usage=usage, sarvam_api_key=sarvam_api_key,
        transcript=transcript, speech=speech, handover=handover,
    )
    built.append(worker)
    if handover is not None and on_handover_ready is not None:
        on_handover_ready(handover)
    runner = WorkerRunner(handle_sigint=False)
    started = time.monotonic()

    async def hang_up_at_limit() -> None:
        await asyncio.sleep(agent.max_call_seconds)
        logger.info(f"call {call_uuid}: reached {agent.max_call_seconds}s limit, ending")
        await worker.queue_frames([EndFrame()])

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
