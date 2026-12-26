"""What an agent is on our own call engine: its script, language and voice.

Week 1 keeps the agent in the start-call request. Week 3 moves it into the
database so businesses build it in the app instead of Sarvam's dashboard.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

# Languages our Sarvam speech parts cover on calls (BCP-47, Indian region).
SUPPORTED_LANGUAGES = {
    "hi": "hi-IN",
    "en": "en-IN",
    "kn": "kn-IN",
    "te": "te-IN",
    "ta": "ta-IN",
    "ml": "ml-IN",
    "mr": "mr-IN",
    "gu": "gu-IN",
    "bn": "bn-IN",
    "pa": "pa-IN",
    "od": "od-IN",
}

# Opening line when the agent has none. Saying it is an AI assistant up front
# is required on every call, so a custom first line must say it too.
DEFAULT_FIRST_LINES = {
    "hi": "नमस्ते, मैं {business} की ओर से AI सहायक हूँ। क्या अभी दो मिनट बात हो सकती है?",
    "en": "Hello, this is an AI assistant calling from {business}. Is this a good time for two minutes?",
}

# Opening line when the agent answers a call instead of placing one.
DEFAULT_GREETINGS = {
    "hi": "नमस्ते, {business} में आपका स्वागत है। मैं AI सहायक हूँ, बताइए मैं आपकी क्या मदद कर सकती हूँ?",
    "en": "Hello, thank you for calling {business}. I am an AI assistant, how can I help you?",
}

# Keep turns short: in our December test calls, answers over 35 words were the
# main reason a call failed, and every letter spoken is paid for.
STYLE_RULES = (
    "You are speaking on a phone call. Reply in at most two short sentences. "
    "Never use lists, markdown, emojis or symbols. "
    "State prices, numbers, dates and facts exactly as your instructions give them, never "
    "rounded or converted; if you do not know something, say a person will call back to confirm. "
    "You are an AI assistant: never claim to be human. If the person asks not to be "
    "called again, apologise, confirm they will not be called, and end the call politely."
)


class AgentConfig(BaseModel):
    business: str = Field(..., min_length=1, max_length=120)
    language: str = Field("hi", description="One of SUPPORTED_LANGUAGES")
    instructions: str = Field(..., min_length=1, max_length=8000)
    first_line: str | None = Field(None, max_length=400)
    # A Bulbul v4 Flash voice (e.g. kavitha_te_conversation). Without one the
    # engine uses Bulbul v3's multilingual "shubh" voice, which costs more.
    voice: str | None = Field(None, max_length=80)
    max_call_seconds: int = Field(240, ge=30, le=1800)
    # True when this agent answers calls to a business's line rather than
    # placing them; the server sets it for agents configured on a line.
    inbound: bool = False

    @field_validator("language")
    @classmethod
    def _known_language(cls, v: str) -> str:
        v = v.lower()
        if v not in SUPPORTED_LANGUAGES:
            raise ValueError(f"language must be one of {sorted(SUPPORTED_LANGUAGES)}")
        return v

    @property
    def locale(self) -> str:
        return SUPPORTED_LANGUAGES[self.language]

    @property
    def tts_model(self) -> str:
        return "bulbul:v4-flash" if self.voice else "bulbul:v3"

    @property
    def tts_voice(self) -> str:
        return self.voice or "shubh"

    def opening_line(self) -> str:
        if self.first_line:
            return self.first_line
        lines = DEFAULT_GREETINGS if self.inbound else DEFAULT_FIRST_LINES
        template = lines.get(self.language, lines["en"])
        return template.format(business=self.business)

    def system_prompt(self) -> str:
        role = "answering phone calls for" if self.inbound else "calling on behalf of"
        return (
            f"{STYLE_RULES}\n\nYou are {role} {self.business}. "
            f"Speak in the caller's language ({self.locale}); switch if they switch.\n\n"
            f"{self.instructions}"
        )
