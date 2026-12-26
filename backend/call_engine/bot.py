"""The live call: phone audio in, Sarvam hearing, thinking and speaking, audio out.

Pipeline: Plivo media stream (or the app's 16 kHz PCM test socket) -> Sarvam
Saaras v4 (speech to text) -> the agent's LLM (sarvam-105b-conversations) ->
reply guard -> Sarvam Bulbul (text to speech) -> back out. Silero VAD decides
when the caller has finished.

Everything runs from a `Runtime` (call_engine/runtime.py): the backend's agent
runtime, or an inline AgentConfig turned into one. Tools the backend defines
are run through `POST /internal/calls/{id}/tools/{name}`; the engine speaks the
tool's filler line first and does the phone part of `transfer` and `end`.

Pipecat is imported here only, so the rest of the service (and the backend's
test suite) does not need it installed.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    FunctionCallResultProperties,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    MetricsFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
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
from pipecat.serializers.base_serializer import FrameSerializer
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
from call_engine.runtime import LLM_MODEL, Runtime, TurnLimits, as_runtime

__all__ = ["LLM_MODEL", "STT_MODEL", "build_worker", "run_app_test", "run_call"]

STT_MODEL = "saaras:v4"
PHONE_SAMPLE_RATE = 8000
APP_TEST_SAMPLE_RATE = 16000

# How long the handover line may take to play before the call moves anyway.
HANDOVER_SPEAK_TIMEOUT = 15.0
# Let the last of the audio leave Plivo's buffer before the stream is cut.
HANDOVER_GRACE = 0.6
# The same two for a tool's "end": the last words play out, then the line closes.
END_SPEAK_TIMEOUT = 15.0
END_GRACE = 0.6
# Pipecat's own deadline on a tool handler sits past the HTTP timeout, so the
# fallback line from run_tool is what the caller hears, not a cancellation.
TOOL_DEADLINE_HEADROOM = 2.0
DEFAULT_TOOL_TIMEOUT = 5.0

# Asks the engine to put a person on the line. Takes a reason only for the log.
# Offered only for an inline agent; backend runtimes define their own tools.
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
# ("agent" or "admin"), a reason and optionally the number the backend named,
# and says whether Plivo accepted.
TransferFn = Callable[..., Awaitable[bool]]
# Runs a backend tool: (name, arguments, tool_call_id, timeout_s) -> {status, say, data, action}.
ToolRunner = Callable[[str, dict[str, Any], str, float], Awaitable[dict[str, Any]]]
# Told about each finished turn: (role "caller"|"agent", text).
TurnFn = Callable[[str, str], Awaitable[None]]
# agent_brain.guard.guard_reply(text, facts, context) -> text.
GuardFn = Callable[[str, list[dict[str, Any]], dict[str, Any]], str]


def pipecat_language(locale: str) -> Language:
    # Sarvam writes Odia as od-IN; Pipecat's enum uses the ISO code or-IN.
    if locale == "od-IN":
        return Language.OR_IN
    try:
        return Language(locale)
    except ValueError:
        logger.warning(f"unknown locale {locale!r}; using hi-IN")
        return Language.HI_IN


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


# ---- reply guard ---------------------------------------------------------------

_guard_checked = False
_guard_fn: GuardFn | None = None


def load_guard() -> GuardFn | None:
    """agent_brain.guard.guard_reply when the package is installed; checked once."""
    global _guard_checked, _guard_fn
    if not _guard_checked:
        _guard_checked = True
        try:
            from agent_brain.guard import guard_reply  # type: ignore[import-not-found]

            _guard_fn = guard_reply
        except Exception as exc:  # noqa: BLE001 - optional package
            logger.info(f"agent_brain reply guard not available ({exc.__class__.__name__}); replies go unguarded")
            _guard_fn = None
    return _guard_fn


@dataclass
class CallState:
    """What the guard checks a reply against: the facts, the caller's words, tool results."""

    facts: list[dict[str, Any]] = field(default_factory=list)
    language: str = "hi"
    caller_lines: list[str] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)

    def context(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "caller_text": " ".join(self.caller_lines[-6:]),
            "caller_lines": list(self.caller_lines[-6:]),
            "tool_results": list(self.tool_results[-6:]),
        }


# A sentence ends at . ! ? or the danda, then a space. "2.5" and "Rs.500" do not split.
_SENTENCE_END = re.compile(r"[.!?।]+[\"')\]]*\s+")


class ReplyGuard(FrameProcessor):
    """Between the LLM and TTS: one assistant turn, a sentence at a time.

    Each sentence goes through agent_brain's guard (when installed) as soon as
    it is complete, so the first words still reach TTS without waiting for the
    whole reply. The turn limits drop whole sentences past max_sentences or
    once max_words are spoken; a sentence is never cut in the middle.
    """

    def __init__(
        self,
        state: CallState,
        guard: GuardFn | None = None,
        limits: TurnLimits | None = None,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.state = state
        self.guard = guard
        self.limits = limits or TurnLimits()
        self._reset()

    def _reset(self) -> None:
        self._buf = ""
        self._sentences = 0
        self._words = 0
        self._spoken: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, LLMFullResponseStartFrame):
            self._reset()
            await self.push_frame(frame, direction)
        elif isinstance(frame, LLMTextFrame) and not frame.skip_tts:
            self._buf += frame.text
            while m := _SENTENCE_END.search(self._buf):
                sentence, self._buf = self._buf[: m.end()], self._buf[m.end() :]
                await self._emit(sentence)
        elif isinstance(frame, LLMFullResponseEndFrame):
            if self._buf.strip():
                await self._emit(self._buf)
            self._buf = ""
            await self.push_frame(frame, direction)
        elif isinstance(frame, InterruptionFrame):
            self._reset()
            await self.push_frame(frame, direction)
        else:
            await self.push_frame(frame, direction)

    def _over_limit(self) -> bool:
        lim = self.limits
        if lim.max_sentences and self._sentences >= lim.max_sentences:
            return True
        return bool(lim.max_words and self._words >= lim.max_words)

    async def _emit(self, sentence: str) -> None:
        if not sentence.strip() or self._over_limit():
            return
        text = sentence
        if self.guard is not None:
            context = {
                **self.state.context(),
                "turn": self.limits.model_dump(),
                "spoken_this_turn": " ".join(self._spoken),
                "sentence_index": self._sentences,
            }
            try:
                guarded = self.guard(sentence.strip(), self.state.facts, context)
            except Exception as exc:  # noqa: BLE001 - a broken guard must not silence the call
                logger.warning(f"reply guard failed ({exc.__class__.__name__}); sentence sent as is")
                guarded = sentence
            if guarded is None or not str(guarded).strip():
                return
            if str(guarded).strip() != sentence.strip():
                # Keep the space before the next sentence.
                text = str(guarded).strip() + " "
        self._sentences += 1
        self._words += len(text.split())
        self._spoken.append(text.strip())
        await self.push_frame(LLMTextFrame(text))


# ---- transcript, speech, cost -----------------------------------------------------


class TranscriptTap(FrameProcessor):
    """Records what the caller said (after STT) or what the agent said (after TTS).

    With `on_turn`, a caller turn is reported as STT finalises it and an agent
    turn when the agent stops speaking.
    """

    def __init__(
        self,
        transcript: list[dict[str, str]],
        on_turn: TurnFn | None = None,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.transcript = transcript
        self.on_turn = on_turn
        self._agent_pending: list[str] = []

    async def _report(self, role: str, text: str) -> None:
        if self.on_turn is None or not text.strip():
            return
        try:
            await self.on_turn(role, text.strip())
        except Exception as exc:  # noqa: BLE001 - reporting never breaks the call
            logger.warning(f"turn report failed: {exc.__class__.__name__}")

    async def flush(self) -> None:
        """Report the agent's words not yet reported (end of call)."""
        if self._agent_pending:
            text = " ".join(self._agent_pending)
            self._agent_pending = []
            await self._report("agent", text)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            add_line(self.transcript, "caller", frame.text)
            await self._report("caller", frame.text)
        elif isinstance(frame, TTSTextFrame):
            add_line(self.transcript, "agent", frame.text)
            if frame.text.strip():
                self._agent_pending.append(frame.text.strip())
        elif isinstance(frame, BotStoppedSpeakingFrame):
            await self.flush()
        await self.push_frame(frame, direction)


class SpeechWatch(FrameProcessor):
    """Tracks when the agent speaks, so a handover or hang-up waits for its words."""

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self.stops = 0
        self.speaking = False
        self._changed = asyncio.Event()

    def started(self) -> None:
        self.speaking = True
        self._changed.set()

    def stopped(self) -> None:
        self.speaking = False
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

    async def settle(self, after: int | None, timeout: float) -> bool:
        """Wait for the words already on their way: past stop `after`, then quiet."""
        ok = True
        if after is not None:
            ok = await self.wait_for_stop(after, timeout)
        if self.speaking:
            ok = await self.wait_for_stop(self.stops, timeout) and ok
        return ok

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, BotStartedSpeakingFrame):
                self.started()
            elif isinstance(frame, BotStoppedSpeakingFrame):
                self.stopped()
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


# ---- handover and tools ------------------------------------------------------------


class Handover:
    """Hands a live call to a person: say so, let it play, then move the call.

    The same path serves the inline transfer_to_human tool, a backend tool's
    `action: "transfer"` and the admin route. Once Plivo takes the call to the
    person, our media stream closes; the serializer must not hang the call up
    then, so auto hang-up is switched off for the transfer and back on if it
    fails. `agent` is a Runtime or an AgentConfig (both give the lines).
    """

    def __init__(
        self,
        *,
        agent: AgentConfig | Runtime,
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

    async def run(
        self,
        by: str,
        reason: str = "",
        number: str | None = None,
        announce: bool = True,
        after: int | None = None,
    ) -> bool:
        """`announce=False` when a tool's filler already said it is connecting;
        `after` is the speech count before that filler, so its end is awaited."""
        if self.started:
            return False
        self.started = True
        if announce:
            before = self.speech.stops
            await self.speak(self.agent.handover_line())
            if not await self.speech.wait_for_stop(before, HANDOVER_SPEAK_TIMEOUT):
                logger.warning("handover line did not finish playing in time; transferring anyway")
        else:
            await self.speech.settle(after, HANDOVER_SPEAK_TIMEOUT)
        await asyncio.sleep(HANDOVER_GRACE)
        self._auto_hang_up(False)
        ok = await (self.transfer(by, reason, number) if number else self.transfer(by, reason))
        if ok:
            if self.on_moved:
                self.on_moved()
            return True
        self._auto_hang_up(True)
        self.started = False
        await self.speak(self.agent.handover_failed_line())
        return False

    def start(self, by: str, reason: str = "", **kw: Any) -> asyncio.Task:
        """Run the handover in the background, out of reach of interruptions."""
        task = asyncio.create_task(self.run(by, reason, **kw))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def tool(self, params: FunctionCallParams) -> None:
        """The inline transfer_to_human tool. The engine speaks from here on."""
        reason = str(params.arguments.get("reason") or "")[:200]
        if self.started:
            result = {"status": "already connecting"}
        else:
            self.start("agent", reason)
            result = {"status": "connecting"}
        await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=False))


class ToolBridge:
    """Runs the runtime's tools on the backend, with the filler line spoken first.

    The tool's result (`status`, `say`, `data`) goes back to the LLM. The
    phone part of `action` is ours: "transfer" hands the call over through
    the Handover (no handover in the app test: the engine says the handover
    line and ends the session); "end" lets the current words finish and hangs up.
    """

    def __init__(
        self,
        *,
        runtime: Runtime,
        run_tool: ToolRunner,
        speech: SpeechWatch,
        state: CallState,
        speak: Callable[[str], Awaitable[None]],
        end_call: Callable[[int | None], Awaitable[None]],
        handover: Handover | None = None,
    ):
        self.runtime = runtime
        self.run_tool = run_tool
        self.speech = speech
        self.state = state
        self.speak = speak
        self.end_call = end_call
        self.handover = handover
        self.ending = False
        self._tasks: set[asyncio.Task] = set()

    def _background(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def schemas(self) -> list[FunctionSchema]:
        return [
            FunctionSchema(
                name=t["name"], description=t["description"],
                properties=t["properties"], required=t["required"],
            )
            for t in self.runtime.llm_tools()
        ]

    def timeout_for(self, name: str) -> float:
        raw = self.runtime.tool_meta(name).get("timeout_s")
        try:
            return float(raw) if raw else DEFAULT_TOOL_TIMEOUT
        except (TypeError, ValueError):
            return DEFAULT_TOOL_TIMEOUT

    def register(self, llm: Any) -> list[FunctionSchema]:
        schemas = self.schemas()
        for schema in schemas:
            llm.register_function(
                schema.name, self.handle,
                timeout_secs=self.timeout_for(schema.name) + TOOL_DEADLINE_HEADROOM,
            )
        return schemas

    async def handle(self, params: Any) -> None:
        name = params.function_name
        meta = self.runtime.tool_meta(name)
        filler = str(meta.get("filler") or "").strip()
        before = self.speech.stops
        if filler:
            # Said straight away, before the backend is asked, so there is no dead air.
            await params.llm.push_frame(TTSSpeakFrame(filler))
        arguments = dict(params.arguments or {})
        result = await self.run_tool(name, arguments, str(params.tool_call_id), self.timeout_for(name))
        raw = result.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        payload = {"status": result.get("status", "failed"), "say": result.get("say", ""), "data": data}
        self.state.tool_results.append({"name": name, **payload})
        action = result.get("action")
        after = before if filler else None
        if action == "transfer":
            number = str(data.get("number") or "") or self.runtime.handover_number
            reason = str(arguments.get("reason") or "")[:200]
            if self.handover is not None and number:
                if not self.handover.started:
                    self.handover.start("agent", reason, number=number, announce=not filler, after=after)
            else:
                # No phone line to move (the app test): say it, then end.
                if not filler:
                    await self.speak(self.runtime.handover_line())
                self._end(after if filler else self.speech.stops)
            await params.result_callback(payload, properties=FunctionCallResultProperties(run_llm=False))
        elif action == "end":
            self._end(after)
            await params.result_callback(payload, properties=FunctionCallResultProperties(run_llm=False))
        else:
            await params.result_callback(payload)

    def _end(self, after: int | None) -> None:
        if self.ending:
            return
        self.ending = True
        self._background(self.end_call(after))


# ---- the app's test socket -----------------------------------------------------------


class RawPCMSerializer(FrameSerializer):
    """The in-app voice test: 16 kHz mono PCM16 binary both ways, JSON text frames.

    Audio in is binary PCM16; audio out is binary PCM16 at 16 kHz. Transport
    messages (the transcript, the end) go out as JSON text. Text the app sends
    is ignored; it ends the test by closing the socket.
    """

    def __init__(self, sample_rate: int = APP_TEST_SAMPLE_RATE, **kwargs: Any):
        super().__init__(
            FrameSerializer.InputParams(audio_in_sample_rate=sample_rate, audio_out_sample_rate=sample_rate),
            **kwargs,
        )

    async def serialize(self, frame: Frame) -> list[str | bytes]:
        if isinstance(frame, OutputAudioRawFrame):
            return [await self._resample_audio_out(frame)]
        if isinstance(frame, (OutputTransportMessageFrame, OutputTransportMessageUrgentFrame)):
            if self.should_ignore_frame(frame):
                return []
            return [json.dumps(frame.message, ensure_ascii=False)]
        if isinstance(frame, InterruptionFrame):
            await self._reset_audio_out()
        return []

    async def deserialize(self, data: str | bytes) -> list[Frame]:
        if isinstance(data, (bytes, bytearray)) and data:
            audio = bytes(data)
            if len(audio) % 2:
                audio = audio[:-1]
            audio = await self._resample_audio_in(audio)
            return [InputAudioRawFrame(audio=audio, num_channels=1, sample_rate=self._sample_rate)]
        return []


# ---- the pipeline --------------------------------------------------------------------


def build_worker(
    transport: FastAPIWebsocketTransport,
    *,
    agent: AgentConfig | Runtime,
    usage: CallUsage,
    sarvam_api_key: str,
    transcript: list[dict[str, str]] | None = None,
    speech: SpeechWatch | None = None,
    handover: Handover | None = None,
    tools: ToolBridge | None = None,
    state: CallState | None = None,
    on_turn: TurnFn | None = None,
    sample_rate: int = PHONE_SAMPLE_RATE,
    taps: list[TranscriptTap] | None = None,
) -> PipelineWorker:
    """Wire hearing, thinking and speaking between the line's input and output.

    An inline agent with a handover number gets the local transfer_to_human
    tool; a backend runtime gets its own tools through `tools`.
    """
    runtime = as_runtime(agent)
    state = state or CallState(facts=list(runtime.facts), language=runtime.language)
    language = pipecat_language(runtime.bcp47)
    stt = SarvamSTTService(
        api_key=sarvam_api_key,
        settings=SarvamSTTService.Settings(model=STT_MODEL, language=language),
    )
    llm_kw: dict[str, Any] = {"model": runtime.llm.model or LLM_MODEL}
    if runtime.llm.temperature is not None:
        llm_kw["temperature"] = runtime.llm.temperature
    if runtime.llm.max_tokens is not None:
        llm_kw["max_tokens"] = runtime.llm.max_tokens
    llm = SarvamLLMService(api_key=sarvam_api_key, settings=SarvamLLMService.Settings(**llm_kw))
    tts_kw: dict[str, Any] = {"model": runtime.tts_model, "voice": runtime.tts_voice, "language": language}
    if runtime.voice.pace is not None:
        tts_kw["pace"] = runtime.voice.pace
    tts = SarvamTTSService(api_key=sarvam_api_key, settings=SarvamTTSService.Settings(**tts_kw))

    # The opening line is spoken straight away (see _converse) and lands in the
    # context as the agent's first turn, so the AI disclosure is said word for
    # word and the caller answers it before the model speaks again.
    messages: list[Any] = [{"role": "system", "content": runtime.system_prompt}]
    schemas: list[FunctionSchema] = []
    if runtime.inline:
        if handover is not None and runtime.handover_number:
            schemas = [TRANSFER_SCHEMA]
            llm.register_function(TRANSFER_TOOL, handover.tool)
    elif tools is not None:
        schemas = tools.register(llm)
    context = LLMContext(messages, tools=ToolsSchema(standard_tools=schemas)) if schemas else LLMContext(messages)
    user_agg, assistant_agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.5)),
        ),
    )

    async def caller_turn(role: str, text: str) -> None:
        state.caller_lines.append(text)
        if on_turn is not None:
            await on_turn(role, text)

    meter = CostMeter(usage)
    tap = TranscriptTap(transcript if transcript is not None else [], on_turn=caller_turn)
    agent_tap = TranscriptTap(tap.transcript, on_turn=on_turn)
    if taps is not None:
        taps.extend([tap, agent_tap])
    guard = ReplyGuard(state, load_guard(), runtime.turn)

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            tap,
            user_agg,
            llm,
            guard,
            tts,
            agent_tap,
            meter,
            transport.output(),
            speech or SpeechWatch(),
            assistant_agg,
        ]
    )
    return PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=sample_rate,
            audio_out_sample_rate=sample_rate,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )


async def _converse(
    transport: FastAPIWebsocketTransport,
    *,
    runtime: Runtime,
    usage: CallUsage,
    sarvam_api_key: str,
    label: str,
    sample_rate: int,
    transcript: list[dict[str, str]] | None = None,
    serializer: Any = None,
    transfer: TransferFn | None = None,
    on_handover_ready: Callable[[Handover], None] | None = None,
    run_tool: ToolRunner | None = None,
    on_turn: TurnFn | None = None,
) -> None:
    """Hold one conversation on an accepted websocket, from the runtime."""
    usage.tts_model = runtime.tts_model
    speech = SpeechWatch()
    state = CallState(facts=list(runtime.facts), language=runtime.language)
    limit_task: asyncio.Task | None = None
    handover: Handover | None = None
    # The worker, once built; the handover and tools speak through it.
    built: list[PipelineWorker] = []
    taps: list[TranscriptTap] = []

    async def speak(text: str) -> None:
        frame = TTSSpeakFrame(text)
        frame.interruptible = False
        await built[0].queue_frames([frame])

    async def end_call(after: int | None) -> None:
        # Say nothing more: let the words on their way play out, then close the
        # line (Plivo's serializer hangs the call up on EndFrame).
        await asyncio.sleep(0.05)
        await speech.settle(after, END_SPEAK_TIMEOUT)
        await asyncio.sleep(END_GRACE)
        logger.info(f"{label}: ended by the agent")
        await built[0].queue_frames([EndFrame()])

    def moved() -> None:
        # The person now has the call; our time limit no longer applies.
        if limit_task:
            limit_task.cancel()

    if transfer is not None:
        handover = Handover(
            agent=runtime, speak=speak, speech=speech, transfer=transfer,
            serializer=serializer, on_moved=moved,
        )
    tools = None
    if run_tool is not None and not runtime.inline:
        tools = ToolBridge(
            runtime=runtime, run_tool=run_tool, speech=speech, state=state,
            speak=speak, end_call=end_call, handover=handover,
        )

    worker = build_worker(
        transport, agent=runtime, usage=usage, sarvam_api_key=sarvam_api_key,
        transcript=transcript, speech=speech, handover=handover, tools=tools,
        state=state, on_turn=on_turn, sample_rate=sample_rate, taps=taps,
    )
    built.append(worker)
    if handover is not None and on_handover_ready is not None:
        on_handover_ready(handover)
    runner = WorkerRunner(handle_sigint=False)
    started = time.monotonic()

    async def hang_up_at_limit() -> None:
        await asyncio.sleep(runtime.max_call_seconds)
        logger.info(f"{label}: reached {runtime.max_call_seconds}s limit, ending")
        await worker.queue_frames([EndFrame()])

    @transport.event_handler("on_client_connected")
    async def _connected(_transport, _client):
        nonlocal limit_task
        limit_task = asyncio.create_task(hang_up_at_limit())
        await worker.queue_frames([TTSSpeakFrame(runtime.opening_line)])

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(_transport, _client):
        await worker.cancel()

    try:
        await runner.add_workers(worker)
        await runner.run()
    finally:
        if limit_task:
            limit_task.cancel()
        for t in taps:
            await t.flush()
        usage.call_seconds = time.monotonic() - started
        # Sarvam's streaming STT bills every second it is fed; if the service
        # reported nothing, assume it heard the whole call.
        if usage.stt_seconds <= 0:
            usage.stt_seconds = usage.call_seconds


async def run_call(
    websocket: Any,
    *,
    stream_id: str,
    call_uuid: str | None,
    agent: AgentConfig | Runtime,
    usage: CallUsage,
    sarvam_api_key: str,
    plivo_auth_id: str,
    plivo_auth_token: str,
    transcript: list[dict[str, str]] | None = None,
    transfer: TransferFn | None = None,
    on_handover_ready: Callable[[Handover], None] | None = None,
    run_tool: ToolRunner | None = None,
    on_turn: TurnFn | None = None,
) -> None:
    """Hold one phone conversation on an accepted Plivo media-stream websocket.

    With `transfer`, the call can be handed to a person: by a tool (the inline
    transfer_to_human, or a backend tool's action "transfer"), or by the admin
    route through the Handover given to `on_handover_ready`.
    """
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
    await _converse(
        transport, runtime=as_runtime(agent), usage=usage, sarvam_api_key=sarvam_api_key,
        label=f"call {call_uuid}", sample_rate=PHONE_SAMPLE_RATE, transcript=transcript,
        serializer=serializer, transfer=transfer, on_handover_ready=on_handover_ready,
        run_tool=run_tool, on_turn=on_turn,
    )


async def run_app_test(
    websocket: Any,
    *,
    runtime: Runtime,
    usage: CallUsage,
    sarvam_api_key: str,
    transcript: list[dict[str, str]] | None = None,
    run_tool: ToolRunner | None = None,
    on_turn: TurnFn | None = None,
) -> None:
    """The in-app voice test on an accepted websocket: 16 kHz PCM16, no phone line."""
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=RawPCMSerializer(),
        ),
    )
    await _converse(
        transport, runtime=runtime, usage=usage, sarvam_api_key=sarvam_api_key,
        label="app test", sample_rate=APP_TEST_SAMPLE_RATE, transcript=transcript,
        run_tool=run_tool, on_turn=on_turn,
    )
