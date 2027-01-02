"""The live call: phone audio in, Sarvam hearing, thinking and speaking, audio out.

Pipeline: Plivo media stream (or the app's 16 kHz PCM test socket) -> Sarvam
Saaras v4 (speech to text) -> the agent's LLM (sarvam-105b-conversations) ->
reply guard -> Sarvam Bulbul (text to speech) -> back out. Silero VAD decides
when the caller has finished.

Everything runs from a `Runtime` (call_engine/runtime.py): the backend's agent
runtime, or an inline AgentConfig turned into one. Tools the backend defines
are run through `POST /internal/calls/{id}/tools/{name}`; the engine speaks the
tool's filler line first and does the phone part of `transfer` and `end`.

agent_brain (backend/agent_brain) does the checks of the contract's "Before a
reply goes to TTS": a reply-language hint before each caller turn reaches the
LLM (TurnStart), guard_reply on every sentence (ReplyGuard), and safety_net
after the first response to each caller turn (SafetyNet).

Pipecat is imported here only, so the rest of the service (and the backend's
test suite) does not need it installed.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    FunctionCallResultProperties,
    FunctionCallsStartedFrame,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    MetricsFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    TTSSettings,
    TTSSpeakFrame,
    TTSTextFrame,
    TTSUpdateSettingsFrame,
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
from pipecat.transcriptions.language import Language
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

from call_engine import vobiz
from call_engine.agent import TRANSFER_TOOL, AgentConfig
from call_engine.costs import CallUsage
from call_engine.fast import fixed_lines, latency
from call_engine.fast import wiring as fast_wiring
from call_engine.fast.processors import LeadTrim, Warmup
from call_engine.fast.tuning import Tuning
from call_engine.runtime import LLM_MODEL, Runtime, TurnLimits, as_runtime
from call_engine.runtime import SUPPORTED_LANGUAGES as _LOCALES
from call_engine.tts import make_tts
from call_engine.vobiz_serializer import VobizFrameSerializer

# The agent's brain (backend/agent_brain): reply guard, safety net, language
# hints. A sibling package on sys.path (backend/ locally, /srv in the image).
# If it is missing the call still runs, unguarded, and says so in the log.
try:
    from agent_brain import guard as brain_guard
    from agent_brain import languages as brain_languages
    from agent_brain.dialect import LiveDialect
except ImportError as _exc:  # pragma: no cover - the image always ships it
    logger.warning(f"agent_brain not importable ({_exc}); replies go unguarded")
    brain_guard = None  # type: ignore[assignment]
    brain_languages = None  # type: ignore[assignment]
    LiveDialect = None  # type: ignore[assignment,misc]

if TYPE_CHECKING:
    from agent_brain.guard import GuardResult

__all__ = ["LLM_MODEL", "STT_MODEL", "build_worker", "run_app_test", "run_call", "run_media_call"]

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
# CallRecord.event(type, **fields): queues one event for the backend.
EventFn = Callable[..., Any]
# agent_brain.guard.guard_reply(text, facts, context, language=, max_sentences=,
# max_words=) -> GuardResult.
GuardFn = Callable[..., "GuardResult"]
# Run after each LLM response ends (the safety net); no arguments.
ResponseEndFn = Callable[[], Awaitable[None]]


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


def load_guard() -> GuardFn | None:
    """agent_brain.guard.guard_reply, or None when agent_brain is not importable."""
    return brain_guard.guard_reply if brain_guard is not None else None


def _message_text(message: Any) -> str:
    """The text of a context message whose content is a string or a list of parts."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
    return ""


@dataclass
class CallState:
    """What one call has said and done so far, for the guard and the safety net.

    The guard may let a number through only if it is in the facts or in
    `guard_context()`: the opening line, every tool result and the knowledge
    passages search_knowledge returned. Numbers the caller said (`heard()`)
    may be read back, but not as a price.
    The `turn_*` fields cover one caller turn, from the moment it goes to
    the LLM until the next one does (tool follow-ups belong to the same turn).
    """

    facts: list[dict[str, Any]] = field(default_factory=list)
    approved_answers_only: bool = False
    language: str = "hi"
    extra_languages: list[str] = field(default_factory=list)
    opening_line: str = ""
    caller_lines: list[str] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    turn_caller_text: str = ""
    tools_this_turn: list[str] = field(default_factory=list)
    spoke_this_turn: bool = False
    # True from a new caller turn until the safety net has looked at it.
    net_pending: bool = False
    # Follows the caller between dialects and languages (agent_brain/dialect.py).
    live: Any = None

    @classmethod
    def for_runtime(cls, runtime: Runtime) -> CallState:
        live = None
        if LiveDialect is not None and runtime.dialect:
            live = LiveDialect(runtime.dialect, runtime.language, list(runtime.extra_languages))
            live = live if live.enabled else None
        return cls(
            facts=list(runtime.facts), language=runtime.language, approved_answers_only=runtime.approved_answers_only,
            extra_languages=list(runtime.extra_languages), opening_line=runtime.opening_line,
            live=live,
        )

    @property
    def languages(self) -> list[str]:
        return [self.language, *[x for x in self.extra_languages if x != self.language]]

    def start_turn(self, caller_text: str) -> None:
        self.turn_caller_text = caller_text
        self.tools_this_turn = []
        self.spoke_this_turn = False
        self.net_pending = True

    def heard(self) -> list[str]:
        return [*self.caller_lines, self.turn_caller_text]

    def guard_context(self) -> list[str]:
        pieces = [self.opening_line]
        for result in self.tool_results:
            say = str(result.get("say") or "")
            if say:
                pieces.append(say)
            data = result.get("data")
            if isinstance(data, dict):
                passages = data.get("passages")
                if isinstance(passages, list):
                    pieces.extend(str(p.get("text", p) if isinstance(p, dict) else p) for p in passages)
                pieces.append(json.dumps(data, ensure_ascii=False, default=str))
        return [p for p in pieces if p]


class TurnStart(FrameProcessor):
    """Between the user aggregator and the LLM: a caller turn is about to be answered.

    Puts agent_brain's reply-language hint as a system message just before the
    caller's message (the model otherwise keeps answering in the opening
    line's language), dropping the hint of the turn before, and opens the
    turn in CallState for the guard and the safety net.
    """

    def __init__(
        self, state: CallState, *, tts: Any = None, on_event: EventFn | None = None, **kwargs: Any
    ):
        super().__init__(**kwargs)
        self.state = state
        self.tts = tts
        self.on_event = on_event
        self._hints: list[dict[str, Any]] = []
        self._last_user: Any = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        switch = None
        if direction == FrameDirection.DOWNSTREAM and isinstance(frame, LLMContextFrame):
            try:
                switch = self._prepare(frame.context)
            except Exception as exc:  # noqa: BLE001 - a hint is never worth a dead turn
                logger.warning(f"turn start failed ({exc.__class__.__name__}); turn goes on unhinted")
        if switch is not None:
            await self._switch(switch)
        if (self.state.approved_answers_only and direction == FrameDirection.DOWNSTREAM
                and isinstance(frame, LLMContextFrame)):
            # Consume the context here. A free-form model never gets the turn.
            from agent_brain.frontdesk import answer
            question = self.state.turn_caller_text
            if question:
                reply, unknown = answer(question, self.state.facts, self.state.language)
                self.state.turn_caller_text = ""
                if unknown and self.on_event:
                    self.on_event("needs_answer", question=question)
                await self.push_frame(TTSSpeakFrame(reply))
            return
        await self.push_frame(frame, direction)

    async def _switch(self, switch: Any) -> None:
        """The caller moved to another language or dialect: speak it from this reply on.

        Only the words change for a dialect. For a language, the TTS language
        changes too, and the voice only when the business let it match (a
        cloned voice is never swapped: the block carries no voice for it).
        """
        logger.info(f"dialect switch: {switch.reason} -> {switch.language}/{switch.dialect}")
        self.state.language = switch.language
        if switch.kind == "language" and self.tts is not None:
            try:
                delta = TTSSettings(language=pipecat_language(_LOCALES.get(switch.language, "hi-IN")))
                voice = switch.voice or {}
                model = getattr(getattr(self.tts, "settings", None), "model", None)
                # A persona belongs to one Bulbul model; on another model keep the voice.
                if voice.get("engine") == "bulbul" and voice.get("voice_id") and voice.get("tts_model") == model:
                    delta.voice = str(voice["voice_id"])
                await self.push_frame(TTSUpdateSettingsFrame(delta=delta, service=self.tts))
            except Exception as exc:  # noqa: BLE001 - the words still switch
                logger.warning(f"tts switch failed ({exc.__class__.__name__}); voice language unchanged")
        if self.on_event is not None:
            try:
                event = switch.event()
                self.on_event(event.pop("type"), **event)
            except Exception as exc:  # noqa: BLE001 - reporting is never worth a dead turn
                logger.warning(f"dialect event failed ({exc.__class__.__name__})")

    def _prepare(self, context: LLMContext) -> Any:
        # Plain dicts at run time; typed as OpenAI params by Pipecat.
        messages: list[Any] = [m for m in context.get_messages() if not any(m is h for h in self._hints)]
        self._hints = []
        index = next(
            (i for i in range(len(messages) - 1, -1, -1)
             if isinstance(messages[i], dict) and messages[i].get("role") == "user"),
            None,
        )
        if index is None:
            context.set_messages(messages)
            return
        user = messages[index]
        caller_text = _message_text(user)
        live = self.state.live
        switch = None
        if user is not self._last_user:
            # A context pushed again for the same message is not a new turn.
            self._last_user = user
            self.state.start_turn(caller_text)
            if live is not None and caller_text:
                switch = live.on_caller_turn(caller_text)
        notes: list[str] = []
        if live is not None:
            note = live.system_note()  # how to speak since the last switch
            if note:
                notes.append(note)
            hint = live.reply_hint(caller_text) if caller_text else None
        else:
            hint = (
                brain_languages.reply_language_hint(caller_text, self.state.languages)
                if brain_languages is not None and caller_text else None
            )
        if hint:
            notes.append(hint)
        for text in reversed(notes):
            message: dict[str, Any] = {"role": "system", "content": text}
            self._hints.append(message)
            messages.insert(index, message)
        context.set_messages(messages)
        return switch


# A sentence ends at . ! ? or the danda, then a space. "2.5" and "Rs.500" do not split.
_SENTENCE_END = re.compile(r"[.!?।॥]+[\"')\]]*\s+")
# agent_brain joins a sentence this short onto the next ("Sure!", "जी।").
TINY_WORDS = 2
# agent_brain keeps a closing question up to this many words past the budget.
QUESTION_SLACK = 10


class ReplyGuard(FrameProcessor):
    """Between the LLM and TTS: one assistant response, a sentence at a time.

    Each complete sentence goes through agent_brain's guard_reply straight
    away, so the first words reach TTS without waiting for the whole reply.
    guard_reply checks numbers sentence by sentence, so checking one sentence
    gives the same verdict as checking the whole reply. Its shortening works on
    the whole reply; that part is done here the same way, as the words stream:

    - a sentence of 2 words or fewer waits and is joined to the next one;
    - a sentence is dropped once max_sentences are spoken or if it would take
      the turn past max_words (the first one always goes);
    - a dropped question is still said when the last spoken sentence was not
      one and it fits within max_words + 10;
    - a sentence with a number no fact, caller turn, tool result or knowledge
      passage gave is dropped, and the "I will confirm that" line is said once,
      at the end of the response; it keeps a sentence slot for itself.

    Not matched: agent_brain may swap the last kept sentence for a later
    question, or for the confirm line; a sentence already spoken cannot be
    taken back, so here the question or confirm line goes after it.
    """

    def __init__(
        self,
        state: CallState,
        guard: GuardFn | None = None,
        limits: TurnLimits | None = None,
        on_response_end: ResponseEndFn | None = None,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.state = state
        self.guard = guard
        self.limits = limits or TurnLimits()
        self.on_response_end = on_response_end
        self._tasks: set[asyncio.Task] = set()
        self._reset()

    def _reset(self) -> None:
        self._buf = ""
        self._carry = ""
        self._sentences = 0
        self._words = 0
        self._spoken: list[str] = []
        self._confirm = False
        self._closed = False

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
                await self._take(sentence)
        elif isinstance(frame, LLMFullResponseEndFrame):
            if self._buf.strip():
                await self._take(self._buf, last=True)
            self._buf = ""
            await self._finish()
            await self.push_frame(frame, direction)
            self._after_response()
        elif isinstance(frame, FunctionCallsStartedFrame):
            self.state.tools_this_turn.extend(fc.function_name for fc in frame.function_calls)
            await self.push_frame(frame, direction)
        elif isinstance(frame, InterruptionFrame):
            self._reset()
            await self.push_frame(frame, direction)
        else:
            await self.push_frame(frame, direction)

    # ---- limits ------------------------------------------------------------------

    def _max_sentences(self) -> int | None:
        lim = self.limits.max_sentences
        if lim and self._confirm:
            return max(1, lim - 1)  # the confirm line takes the last slot
        return lim

    def _fits(self, words: int) -> bool:
        if not self._sentences:
            return True
        max_s = self._max_sentences()
        if max_s and self._sentences >= max_s:
            return False
        max_w = self.limits.max_words
        return not (max_w and self._words + words > max_w)

    def _rescues(self, text: str, words: int) -> bool:
        """A dropped question that keeps the call moving (agent_brain's shorten)."""
        if not text.endswith("?") or not self._spoken or self._spoken[-1].endswith("?"):
            return False
        max_w = self.limits.max_words
        return not max_w or self._words + words <= max_w + QUESTION_SLACK

    # ---- one sentence --------------------------------------------------------------

    def _check(self, sentence: str) -> str | None:
        """The sentence as it may be spoken, or None when it states an unverified number."""
        if self.guard is None:
            return sentence.strip()
        try:
            result = self.guard(
                sentence.strip(),
                self.state.facts,
                self.state.guard_context(),
                heard=self.state.heard(),
                language=self.state.language,
                max_sentences=self.limits.max_sentences or 1000,
                max_words=self.limits.max_words or 10000,
            )
        except Exception as exc:  # noqa: BLE001 - a broken guard must not silence the call
            # A broken guard must not silence the call, but no unchecked number is spoken.
            logger.warning(f"reply guard failed ({exc.__class__.__name__})")
            return None if any(ch.isdigit() for ch in sentence) else sentence.strip()
        if result.unverified:
            logger.info(f"reply guard dropped a sentence with unverified numbers {result.unverified}")
            return None
        return result.text.strip()

    async def _take(self, sentence: str, last: bool = False) -> None:
        if self._closed or not sentence.strip():
            return
        text = self._check(sentence)
        if text is None:
            if self._fits(1):
                self._confirm = True
            return
        if not text:
            return
        if self.guard is not None and not last and len(text.split()) <= TINY_WORDS:
            self._carry = f"{self._carry} {text}".strip()
            return
        await self._emit_unit(text)

    async def _emit_unit(self, text: str) -> None:
        if self._carry:
            text = f"{self._carry} {text}"
            self._carry = ""
        words = len(text.split())
        if self._fits(words):
            await self._say(text)
        elif self._rescues(text, words):
            await self._say(text)
            self._closed = True

    async def _finish(self) -> None:
        if self._carry and not self._closed:
            carry, self._carry = self._carry, ""
            await self._emit_unit(carry)
        self._carry = ""
        if self._confirm and brain_languages is not None:
            await self._say(brain_languages.line(brain_languages.CONFIRM_LATER, self.state.language))
        self._confirm = False

    async def _say(self, text: str) -> None:
        self._sentences += 1
        self._words += len(text.split())
        self._spoken.append(text)
        self.state.spoke_this_turn = True
        # Keep the space before the next sentence.
        await self.push_frame(LLMTextFrame(text + " "))

    # ---- after the response ------------------------------------------------------------

    def _after_response(self) -> None:
        """The first response to a caller turn is done: let the safety net look at it."""
        if not self.state.net_pending:
            return
        self.state.net_pending = False
        if self.on_response_end is None:
            return
        task = asyncio.ensure_future(self.on_response_end())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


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

    def offers(self, name: str) -> bool:
        """Whether the runtime defines this tool (only those run on the backend)."""
        return any(t["name"] == name for t in self.runtime.llm_tools())

    async def handle(self, params: Any) -> None:
        """A tool the LLM called: the result goes back to it unless the call moves or ends."""
        name = params.function_name

        async def filler(text: str) -> None:
            await params.llm.push_frame(TTSSpeakFrame(text))

        payload, action = await self._run(name, dict(params.arguments or {}), str(params.tool_call_id), filler)
        if action in ("transfer", "end"):
            await params.result_callback(payload, properties=FunctionCallResultProperties(run_llm=False))
        else:
            await params.result_callback(payload)

    async def run_direct(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """A tool the safety net calls on the model's behalf: same backend route and
        phone actions, but nothing goes back to the LLM. None if the runtime lacks it."""
        if not self.offers(name):
            logger.info(f"safety net wanted {name}, which this agent does not have; skipped")
            return None
        payload, action = await self._run(name, arguments, f"net-{uuid.uuid4().hex[:12]}", self.speak)
        return {**payload, "action": action}

    async def _run(
        self,
        name: str,
        arguments: dict[str, Any],
        tool_call_id: str,
        say_filler: Callable[[str], Awaitable[None]],
    ) -> tuple[dict[str, Any], str | None]:
        if name not in self.state.tools_this_turn:
            self.state.tools_this_turn.append(name)
        meta = self.runtime.tool_meta(name)
        filler = str(meta.get("filler") or "").strip()
        before = self.speech.stops
        if filler:
            # Said straight away, before the backend is asked, so there is no dead air.
            await say_filler(filler)
        result = await self.run_tool(name, arguments, tool_call_id, self.timeout_for(name))
        raw = result.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        payload = {"status": result.get("status", "failed"), "say": result.get("say", ""), "data": data}
        self.state.tool_results.append({"name": name, **payload})
        action = result.get("action")
        after = before if filler else None
        # The model said nothing this turn: the result's own line (a goodbye,
        # the do-not-call confirmation) is what the caller hears before we act.
        say = str(result.get("say") or "").strip() if not self.state.spoke_this_turn else ""
        if action == "transfer":
            number = str(data.get("number") or "") or self.runtime.handover_number
            reason = str(arguments.get("reason") or "")[:200]
            if self.handover is not None and number:
                if not self.handover.started:
                    if not filler and say:
                        before_say = self.speech.stops
                        await self.speak(say)
                        self.handover.start("agent", reason, number=number, announce=False, after=before_say)
                    else:
                        self.handover.start("agent", reason, number=number, announce=not filler, after=after)
            else:
                # No phone line to move (the app test): say it, then end.
                before_say = self.speech.stops
                if not filler:
                    await self.speak(say or self.runtime.handover_line())
                self._end(after if filler else before_say)
        elif action == "end":
            if say:
                before_say = self.speech.stops
                await self.speak(say)
                self._end(after if filler else before_say)
            else:
                self._end(after)
        return payload, action if action in ("transfer", "end") else None

    def _end(self, after: int | None) -> None:
        if self.ending:
            return
        self.ending = True
        self._background(self.end_call(after))


class SafetyNet:
    """After the first response to a caller turn: agent_brain's safety_net.

    When the caller plainly asked for a person, or not to be called again, and
    the model did not call the tool for it, the tool is made here. A backend
    runtime runs it through the ToolBridge (the backend's tools route, with
    the filler and the phone action); an inline agent can only hand over
    locally, so every other tool is skipped for it.
    """

    def __init__(
        self,
        *,
        runtime: Runtime,
        state: CallState,
        tools: ToolBridge | None = None,
        handover: Handover | None = None,
    ):
        self.runtime = runtime
        self.state = state
        self.tools = tools
        self.handover = handover

    def calls(self) -> list[tuple[str, dict[str, Any]]]:
        if brain_guard is None or not self.state.turn_caller_text:
            return []
        try:
            return list(brain_guard.safety_net(self.state.turn_caller_text, self.state.tools_this_turn))
        except Exception as exc:  # noqa: BLE001 - the net must not break the call
            logger.warning(f"safety net failed ({exc.__class__.__name__})")
            return []

    async def after_response(self) -> None:
        for name, arguments in self.calls():
            logger.info(f"safety net: the caller asked for {name} and the model did not call it")
            self.state.tools_this_turn.append(name)
            try:
                await self._make(name, dict(arguments))
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"safety net call {name} failed ({exc.__class__.__name__})")

    async def _make(self, name: str, arguments: dict[str, Any]) -> None:
        if self.runtime.inline:
            handover = self.handover
            if name == TRANSFER_TOOL and handover is not None and self.runtime.handover_number and not handover.started:
                handover.start("agent", str(arguments.get("reason") or "")[:200])
            return
        if self.tools is None:
            return
        result = await self.tools.run_direct(name, arguments)
        if (
            result is not None and not result.get("action") and arguments.get("opt_out")
            and brain_languages is not None
        ):
            # As in the backend's text test: a do-not-call request the model did
            # not record is confirmed in the engine's own words (TRAI).
            await self.tools.speak(brain_languages.line(brain_languages.OPT_OUT_LINES, self.state.language))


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


def sarvam_services(runtime: Runtime, sarvam_api_key: str) -> tuple[Any, Any, Any]:
    """Hearing, thinking and speaking for one call: Saaras, the agent's LLM, Bulbul."""
    language = pipecat_language(runtime.bcp47)
    # The fast path's realtime, VAD-gated recogniser unless CALL_FAST_STT=streaming.
    # A call that may move between languages hears in auto-detect, or the
    # caller's other language would come back written in the first one's script.
    stt_language = None if stt_auto_language(runtime) else language
    stt = fast_wiring.make_stt(Tuning.from_env(), api_key=sarvam_api_key, model=STT_MODEL, language=stt_language)
    llm_kw: dict[str, Any] = {"model": runtime.llm.model or LLM_MODEL}
    if runtime.llm.temperature is not None:
        llm_kw["temperature"] = runtime.llm.temperature
    if runtime.llm.max_tokens is not None:
        llm_kw["max_tokens"] = runtime.llm.max_tokens
    llm = SarvamLLMService(api_key=sarvam_api_key, settings=SarvamLLMService.Settings(**llm_kw))
    tts = make_tts(runtime, None, sarvam_api_key, language=language)
    return stt, llm, tts


def stt_auto_language(runtime: Runtime) -> bool:
    """Auto-detect the caller's language: only for a call that can switch language.

    CALL_STT_AUTO_LANGUAGE=0 keeps every call on the agent's language."""
    if os.environ.get("CALL_STT_AUTO_LANGUAGE", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    block = runtime.dialect or {}
    return bool(block) and block.get("mode") != "off" and bool(
        [x for x in runtime.extra_languages if x and x != runtime.language]
    )


# What build_worker gets its services from. Only the local SIP end-to-end run
# (call_engine/sip/e2e.py) swaps it, for fakes that bill nothing.
make_services: Callable[[Runtime, str], tuple[Any, Any, Any]] = sarvam_services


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
    label: str = "call",
) -> PipelineWorker:
    """Wire hearing, thinking and speaking between the line's input and output.

    An inline agent with a handover number gets the local transfer_to_human
    tool; a backend runtime gets its own tools through `tools`.
    """
    runtime = as_runtime(agent)
    state = state or CallState.for_runtime(runtime)
    tuning = Tuning.from_env()
    stt, llm, tts = make_services(runtime, sarvam_api_key)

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
            vad_analyzer=SileroVADAnalyzer(params=fast_wiring.vad_params(tuning)),
            **fast_wiring.turn_params(tuning, runtime.bcp47),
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
    net = SafetyNet(
        runtime=runtime, state=state, tools=None if runtime.inline else tools, handover=handover,
    )
    guard = ReplyGuard(state, load_guard(), runtime.turn, on_response_end=net.after_response)
    # turn_reporter gives on_turn the call record's event sink (server.py).
    turn_start = TurnStart(state, tts=tts, on_event=getattr(on_turn, "event", None))

    pipeline = Pipeline(
        [
            transport.input(),
            *([Warmup(llm, runtime.system_prompt)] if tuning.warm_llm and not runtime.approved_answers_only else []),
            stt,
            tap,
            user_agg,
            turn_start,
            *([] if runtime.approved_answers_only else [llm, guard]),
            tts,
            fixed_lines.CachedLinePlayer(),
            *([LeadTrim()] if tuning.trim_lead else []),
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
        observers=[latency.observer(label)],
    )


def opening_frames(runtime: Runtime, api_key: str, sample_rate: int) -> list[Frame]:
    """The opening line: from cached audio when this agent's line was heard before.

    Cached audio skips TTS, so the line is put in the context directly, as
    the assistant aggregator would have done for a spoken one.
    """
    tuning = Tuning.from_env()
    voice = fixed_lines.Voice(
        model=runtime.tts_model, speaker=runtime.tts_voice or "", language=runtime.bcp47,
        pace=runtime.voice.pace, sample_rate=sample_rate,
        clone_id=runtime.voice.provider_voice_id if runtime.voice.is_clone else None,
    )
    text = runtime.opening_line
    if tuning.cache_lines and (voice.speaker or voice.clone_id) and text.strip():
        audio = fixed_lines.lookup(voice, text)
        if audio:
            return [
                LLMMessagesAppendFrame(messages=[{"role": "assistant", "content": text}], run_llm=False),
                fixed_lines.CachedSpeechFrame(text=text, audio=audio, sample_rate=sample_rate),
            ]
        fixed_lines.prefetch(api_key, voice, text)
    return [TTSSpeakFrame(text)]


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
    state = CallState.for_runtime(runtime)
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
        state=state, on_turn=on_turn, sample_rate=sample_rate, taps=taps, label=label,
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
        await worker.queue_frames(opening_frames(runtime, sarvam_api_key, sample_rate))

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
    vobiz_account: Any = None,
    vobiz_api_base: str = "",
) -> None:
    """Hold one phone conversation on an accepted Plivo or Vobiz media-stream websocket.

    With `vobiz_account` (a vobiz.Account) the call is a Vobiz call and is ended
    through Vobiz's API with those keys.

    With `transfer`, the call can be handed to a person: by a tool (the inline
    transfer_to_human, or a backend tool's action "transfer"), or by the admin
    route through the Handover given to `on_handover_ready`.
    """
    if vobiz_account is not None:
        serializer: PlivoFrameSerializer = VobizFrameSerializer(
            stream_id, call_uuid, vobiz_account, vobiz_api_base or vobiz.DEFAULT_API_BASE
        )
    else:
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


async def run_media_call(
    websocket: Any,
    *,
    media_format: str,
    call_id: str,
    agent: AgentConfig | Runtime,
    usage: CallUsage,
    sarvam_api_key: str,
    transcript: list[dict[str, str]] | None = None,
    transfer: TransferFn | None = None,
    on_handover_ready: Callable[[Handover], None] | None = None,
    on_control: Callable[[dict[str, Any]], None] | None = None,
    run_tool: ToolRunner | None = None,
    on_turn: TurnFn | None = None,
) -> None:
    """Hold one phone conversation on an accepted raw media websocket (SIP gateway / Asterisk).

    The same pipeline as `run_call`; only the wire differs: raw G.711 (or
    PCM) binary frames and JSON commands (call_engine/media_ws.py). The
    pipeline runs at the wire's own rate, 8 kHz for G.711.
    """
    from call_engine.media_ws import FORMATS, MediaSocketSerializer

    serializer = MediaSocketSerializer(media_format, on_control=on_control)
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
        label=f"sip call {call_id}", sample_rate=FORMATS[media_format], transcript=transcript,
        serializer=serializer, transfer=transfer, on_handover_ready=on_handover_ready,
        run_tool=run_tool, on_turn=on_turn,
    )
