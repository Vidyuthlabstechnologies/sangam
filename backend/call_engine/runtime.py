"""What one call runs from: the backend's agent runtime (docs/contracts/AGENT_API.md).

The backend returns this from `POST /internal/calls` (and
`GET /internal/agents/{id}/runtime`). An inline `AgentConfig` (the simulator,
`CALL_ENGINE_LINES`, `POST /calls` with an `agent` body) is turned into the
same shape locally, so the pipeline has one code path.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from call_engine.agent import (
    HANDOVER_FAILED_LINES,
    HANDOVER_LINES,
    INDIAN_E164,
    SUPPORTED_LANGUAGES,
    AgentConfig,
)

log = logging.getLogger("call_engine")

LLM_MODEL = "sarvam-105b-conversations"
# Bulbul v3's multilingual voice, used when the agent names none.
DEFAULT_VOICE = "shubh"

# Said for a tool that failed or timed out, so the caller is never left in silence.
TOOL_FALLBACK_LINES = {
    "hi": "माफ़ कीजिए, अभी यह जानकारी नहीं मिल पाई। हमारी टीम आपको जल्द बताएगी।",
    "en": "Sorry, I could not get that just now. Our team will get back to you soon.",
}


def tool_fallback_line(language: str | None) -> str:
    return TOOL_FALLBACK_LINES.get((language or "").lower(), TOOL_FALLBACK_LINES["en"])


ENGINE_BULBUL = "bulbul"
ENGINE_CLONE = "sarvam_ivc"
CLONE_TTS_MODEL = "sarvam-ivc"


class VoiceSpec(BaseModel):
    """The agent's voice: a Bulbul stock voice, or a cloned voice (Sarvam IVC).

    Older runtimes send only voice_id / tts_model / pace; they mean Bulbul. A
    clone also names `provider_voice_id`, Sarvam's saved-voice id (svc-...);
    `voice_id` is then Sangam's own id for the voice and is not sent to Sarvam.
    """

    model_config = ConfigDict(extra="ignore")

    engine: str = ENGINE_BULBUL
    voice_id: str | None = None
    provider_voice_id: str | None = None
    tts_model: str | None = None
    pace: float | None = Field(default=None, ge=0.3, le=3.0)

    @model_validator(mode="after")
    def _check_engine(self) -> VoiceSpec:
        engine = (self.engine or ENGINE_BULBUL).strip().lower()
        if engine == ENGINE_BULBUL and self.tts_model == CLONE_TTS_MODEL:
            engine = ENGINE_CLONE
        if engine not in (ENGINE_BULBUL, ENGINE_CLONE):
            log.warning("unknown voice engine %r; using Bulbul", self.engine)
            engine = ENGINE_BULBUL
        if engine == ENGINE_CLONE and not (self.provider_voice_id or "").strip():
            # A clone with no Sarvam id cannot be spoken. Its voice_id is ours,
            # not a Bulbul speaker, so the call falls back to the default voice.
            log.warning("cloned voice has no provider_voice_id; using the default Bulbul voice")
            engine, self.voice_id, self.tts_model = ENGINE_BULBUL, None, None
        if engine == ENGINE_BULBUL and self.tts_model == CLONE_TTS_MODEL:
            self.tts_model = None
        self.engine = engine
        return self

    @property
    def is_clone(self) -> bool:
        return self.engine == ENGINE_CLONE


class LLMSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str = LLM_MODEL
    temperature: float | None = None
    max_tokens: int | None = None


class TurnLimits(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_words: int | None = Field(default=None, ge=1)
    max_sentences: int | None = Field(default=None, ge=1)


class Runtime(BaseModel):
    """Everything the engine needs to run one call."""

    model_config = ConfigDict(extra="ignore")

    agent_id: str | None = None
    tenant_id: str | None = None
    version: int | None = None
    direction: str = "outbound"
    language: str = "hi"
    locale: str | None = None
    extra_languages: list[str] = Field(default_factory=list)
    system_prompt: str
    opening_line: str
    voice: VoiceSpec = Field(default_factory=VoiceSpec)
    llm: LLMSpec = Field(default_factory=LLMSpec)
    # OpenAI-style tools, each with our own `x_sangam` (filler, timeout_s, kind).
    tools: list[dict[str, Any]] = Field(default_factory=list)
    facts: list[dict[str, Any]] = Field(default_factory=list)
    approved_answers_only: bool = False
    handover_number: str | None = None
    record_calls: bool = False
    recording_notice: str | None = None
    max_call_seconds: int = 300
    turn: TurnLimits | None = None
    # True when built from an inline AgentConfig: the engine then offers its own
    # transfer_to_human tool, since no backend defines tools for the call.
    inline: bool = False
    # The caller's dialect for this call, from where it goes (backend
    # app/core/dialects/live.py): the opening dialect, what the call may move
    # to, and the voice for each language. agent_brain.dialect.LiveDialect
    # reads it; None means plain speech with no switching.
    dialect: dict[str, Any] | None = None

    @field_validator("language")
    @classmethod
    def _lower(cls, v: str) -> str:
        return (v or "hi").lower()

    @field_validator("max_call_seconds")
    @classmethod
    def _clamp_seconds(cls, v: int) -> int:
        return max(30, min(int(v), 1800))

    @field_validator("handover_number")
    @classmethod
    def _indian_number(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = re.sub(r"[\s\-()]", "", v)
        if not INDIAN_E164.match(v):
            # Plivo would refuse it anyway; a bad number means no handover, not a dead call.
            log.warning("runtime handover_number is not an Indian E.164 number; ignoring it")
            return None
        return v

    # ---- derived ---------------------------------------------------------------

    @property
    def inbound(self) -> bool:
        return self.direction == "inbound"

    @property
    def bcp47(self) -> str:
        return self.locale or SUPPORTED_LANGUAGES.get(self.language, "hi-IN")

    @property
    def tts_model(self) -> str:
        if self.voice.is_clone:
            return CLONE_TTS_MODEL
        if self.voice.tts_model:
            return self.voice.tts_model
        return "bulbul:v4-flash" if self.voice.voice_id else "bulbul:v3"

    @property
    def tts_voice(self) -> str:
        return self.voice.voice_id or DEFAULT_VOICE

    def _line(self, lines: dict[str, str]) -> str:
        return lines.get(self.language, lines["en"])

    def handover_line(self) -> str:
        return self._line(HANDOVER_LINES)

    def handover_failed_line(self) -> str:
        return self._line(HANDOVER_FAILED_LINES)

    def tool_fallback_line(self) -> str:
        return tool_fallback_line(self.language)

    def llm_tools(self) -> list[dict[str, Any]]:
        """The tools as the LLM sees them: name, description, parameters; no x_sangam."""
        out = []
        for tool in self.tools:
            fn = _function(tool)
            name = fn.get("name")
            if not name:
                continue
            params = fn.get("parameters") or {}
            out.append(
                {
                    "name": str(name),
                    "description": str(fn.get("description") or ""),
                    "properties": dict(params.get("properties") or {}),
                    "required": list(params.get("required") or []),
                }
            )
        return out

    def tool_meta(self, name: str) -> dict[str, Any]:
        """A tool's x_sangam block (filler, timeout_s, kind), {} when it has none."""
        for tool in self.tools:
            fn = _function(tool)
            if fn.get("name") == name:
                meta = tool.get("x_sangam") or fn.get("x_sangam") or {}
                return dict(meta) if isinstance(meta, dict) else {}
        return {}

    # ---- from an inline agent ----------------------------------------------------

    @classmethod
    def from_agent(cls, agent: AgentConfig) -> Runtime:
        return cls(
            direction="inbound" if agent.inbound else "outbound",
            language=agent.language,
            locale=agent.locale,
            system_prompt=agent.system_prompt(),
            opening_line=agent.opening_line(),
            voice=VoiceSpec(voice_id=agent.voice, tts_model=agent.tts_model),
            handover_number=agent.handover_number,
            record_calls=agent.record_calls,
            max_call_seconds=agent.max_call_seconds,
            inline=True,
        )


def _function(tool: dict[str, Any]) -> dict[str, Any]:
    """The OpenAI `function` block of a tool, or the tool itself when it is flat."""
    fn = tool.get("function")
    return fn if isinstance(fn, dict) else tool


def as_runtime(agent: AgentConfig | Runtime) -> Runtime:
    return agent if isinstance(agent, Runtime) else Runtime.from_agent(agent)
