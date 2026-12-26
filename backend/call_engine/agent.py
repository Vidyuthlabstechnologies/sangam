"""What an agent is on our own call engine: its script, language and voice.

Week 1 keeps the agent in the start-call request. Week 3 moves it into the
database so businesses build it in the app instead of Sarvam's dashboard.
"""

from __future__ import annotations

import re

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

# Said in the opening line when the call is recorded. A custom first line
# that does not already mention recording gets this added.
RECORDING_NOTICES = {
    "hi": "यह कॉल रिकॉर्ड की जा रही है।",
    "en": "This call is being recorded.",
}
_MENTIONS_RECORDING = re.compile(r"record|रिकॉर्ड", re.IGNORECASE)

# Said by the engine itself, word for word, just before handing the call to a person.
HANDOVER_LINES = {
    "hi": "ठीक है, मैं आपको अपने एक साथी से जोड़ रही हूँ, कृपया लाइन पर बने रहें।",
    "en": "Sure, I am connecting you to a colleague now, please stay on the line.",
}
# Said when the handover could not be started.
HANDOVER_FAILED_LINES = {
    "hi": "माफ़ कीजिए, अभी किसी साथी से जोड़ नहीं पाई। हमारी टीम से कोई आपको जल्द वापस कॉल करेगा।",
    "en": "Sorry, I could not connect you to a colleague right now. Someone from our team will call you back soon.",
}

# Indian number in E.164: +91 then ten digits, mobile or landline (no leading 0).
INDIAN_E164 = re.compile(r"^\+91[1-9]\d{9}$")

TRANSFER_TOOL = "transfer_to_human"

# Only added to the prompt when the agent has a handover number.
HANDOVER_RULES = (
    "A colleague can take over this call. If the caller asks to speak to a person, "
    "or is upset or angry, offer to connect them to a colleague; if they agree, call the "
    f"{TRANSFER_TOOL} tool. Do not say a goodbye or connecting line yourself, the system says it."
)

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
    # A person who takes over the call when the caller asks for one (E.164, Indian).
    handover_number: str | None = Field(default=None, max_length=20)
    # Record the call on Plivo; the opening line then says so.
    record_calls: bool = False

    @field_validator("handover_number")
    @classmethod
    def _indian_number(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = re.sub(r"[\s\-()]", "", v)
        if not INDIAN_E164.match(v):
            raise ValueError("handover_number must be an Indian number in E.164, +91XXXXXXXXXX")
        return v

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

    def _line(self, lines: dict[str, str]) -> str:
        return lines.get(self.language, lines["en"])

    def opening_line(self) -> str:
        if self.first_line:
            line = self.first_line
        else:
            lines = DEFAULT_GREETINGS if self.inbound else DEFAULT_FIRST_LINES
            line = self._line(lines).format(business=self.business)
        if self.record_calls and not _MENTIONS_RECORDING.search(line):
            line = _with_notice(line, self._line(RECORDING_NOTICES))
        return line

    def handover_line(self) -> str:
        return self._line(HANDOVER_LINES)

    def handover_failed_line(self) -> str:
        return self._line(HANDOVER_FAILED_LINES)

    def system_prompt(self) -> str:
        role = "answering phone calls for" if self.inbound else "calling on behalf of"
        rules = f"{STYLE_RULES} {HANDOVER_RULES}" if self.handover_number else STYLE_RULES
        return (
            f"{rules}\n\nYou are {role} {self.business}. "
            f"Speak in the caller's language ({self.locale}); switch if they switch.\n\n"
            f"{self.instructions}"
        )


def _with_notice(line: str, notice: str) -> str:
    """Put the recording notice before the line's closing question, else at the end."""
    line = line.strip()
    if line.endswith("?"):
        cut = max(line.rfind(mark, 0, len(line) - 1) for mark in (". ", "। ", "! "))
        if cut > 0:
            head, tail = line[: cut + 1], line[cut + 2 :]
            return f"{head} {notice} {tail}"
    if line and line[-1] not in ".।!?":
        line += "."
    return f"{line} {notice}"
