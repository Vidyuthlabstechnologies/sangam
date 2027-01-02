"""Per-call cost meter for Sangam's own call engine.

Every call records what it used (phone seconds, listening seconds, letters
spoken, AI tokens) and prices it here, so the per-minute cost we quote is
measured rather than estimated.

Rates are list prices in rupees, before GST, checked on 2026-12-26:
- Plivo India: Rs 0.38 a minute, billed in 30-second pulses.
- A direct operator SIP trunk (carrier "sip"): no tariff yet. Rs 0.40 a minute
  in 60-second pulses is a placeholder until the operator's rate card is in;
  set CALL_RATE_SIP_PER_MIN / CALL_RATE_SIP_PULSE_SECONDS from it.
- Vobiz India: Rs 0.42 a minute, billed in 60-second pulses (checked 2027-01-02).
- Sarvam speech to text (Saaras): Rs 0.49 a minute, billed per second.
- Sarvam Bulbul v4 Flash: Rs 2.00 per 1,000 characters (v3: Rs 3.00).
- Sarvam Instant Voice Cloning ("sarvam-ivc"): Rs 2.00 per 1,000 characters.
- sarvam-105b-conversations: Rs 10 / 0.25 / 25 per million input / cached / output
  tokens (introductory price "through the end of 2026").

Each rate can be overridden by an environment variable (see ``Rates.from_env``)
so a price change is a config change, not a code change.
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class Rates:
    """Supplier list prices in rupees, before GST."""

    phone_per_minute: float = 0.38
    phone_pulse_seconds: int = 30
    sip_per_minute: float = 0.40
    sip_pulse_seconds: int = 60
    vobiz_per_minute: float = 0.42
    vobiz_pulse_seconds: int = 60
    stt_per_minute: float = 0.49
    tts_per_1k_chars: dict[str, float] = field(
        default_factory=lambda: {"bulbul:v4-flash": 2.00, "bulbul:v3": 3.00, "sarvam-ivc": 2.00}
    )
    llm_input_per_m: float = 10.0
    llm_cached_input_per_m: float = 0.25
    llm_output_per_m: float = 25.0

    @classmethod
    def from_env(cls) -> Rates:
        def num(name: str, default: float) -> float:
            raw = os.getenv(name)
            return float(raw) if raw not in (None, "") else default

        base = cls()
        return cls(
            phone_per_minute=num("CALL_RATE_PHONE_PER_MIN", base.phone_per_minute),
            phone_pulse_seconds=int(num("CALL_RATE_PHONE_PULSE_SECONDS", base.phone_pulse_seconds)),
            sip_per_minute=num("CALL_RATE_SIP_PER_MIN", base.sip_per_minute),
            sip_pulse_seconds=int(num("CALL_RATE_SIP_PULSE_SECONDS", base.sip_pulse_seconds)),
            vobiz_per_minute=num("CALL_RATE_VOBIZ_PER_MIN", base.vobiz_per_minute),
            vobiz_pulse_seconds=int(num("CALL_RATE_VOBIZ_PULSE_SECONDS", base.vobiz_pulse_seconds)),
            stt_per_minute=num("CALL_RATE_STT_PER_MIN", base.stt_per_minute),
            tts_per_1k_chars={
                "bulbul:v4-flash": num("CALL_RATE_TTS_V4_FLASH_PER_1K", 2.00),
                "bulbul:v3": num("CALL_RATE_TTS_V3_PER_1K", 3.00),
                "sarvam-ivc": num("CALL_RATE_TTS_IVC_PER_1K", 2.00),
            },
            llm_input_per_m=num("CALL_RATE_LLM_INPUT_PER_M", base.llm_input_per_m),
            llm_cached_input_per_m=num("CALL_RATE_LLM_CACHED_PER_M", base.llm_cached_input_per_m),
            llm_output_per_m=num("CALL_RATE_LLM_OUTPUT_PER_M", base.llm_output_per_m),
        )


@dataclass
class CallUsage:
    """What one call used. Filled in by the meter while the call runs."""

    call_seconds: float = 0.0
    stt_seconds: float = 0.0
    tts_chars: int = 0
    tts_model: str = "bulbul:v4-flash"
    llm_prompt_tokens: int = 0
    llm_cached_tokens: int = 0
    llm_completion_tokens: int = 0
    # Seconds Plivo billed, from the hangup callback. Overrides call_seconds
    # for the phone line when known.
    billed_phone_seconds: float | None = None
    # Which line carried the call: "plivo", "vobiz" or "sip" (our own operator trunk).
    carrier: str = "plivo"

    def add_llm(self, prompt: int, completion: int, cached: int | None) -> None:
        self.llm_prompt_tokens += max(prompt, 0)
        self.llm_completion_tokens += max(completion, 0)
        self.llm_cached_tokens += max(cached or 0, 0)


@dataclass(frozen=True)
class CallCost:
    phone: float
    stt: float
    tts: float
    llm: float
    total: float
    talk_minutes: float
    per_minute: float | None

    def as_dict(self) -> dict[str, float | None]:
        return asdict(self)


def phone_billed_seconds(seconds: float, pulse: int) -> int:
    """Seconds the carrier bills: rounded up to whole pulses. 0 stays 0."""
    if seconds <= 0:
        return 0
    return math.ceil(seconds / pulse) * pulse


def price(usage: CallUsage, rates: Rates | None = None) -> CallCost:
    """Price one call. Amounts are rupees, rounded to the paisa."""
    rates = rates or Rates()
    sip = usage.carrier == "sip"
    per_minute_rate, pulse = {
        "sip": (rates.sip_per_minute, rates.sip_pulse_seconds),
        "vobiz": (rates.vobiz_per_minute, rates.vobiz_pulse_seconds),
    }.get(usage.carrier, (rates.phone_per_minute, rates.phone_pulse_seconds))
    phone_secs = usage.billed_phone_seconds
    if phone_secs is None:
        phone_secs = phone_billed_seconds(usage.call_seconds, pulse)
    elif sip or usage.carrier == "vobiz":
        # The operator bills whole pulses. Rounding a rounded bill changes nothing.
        phone_secs = phone_billed_seconds(phone_secs, pulse)
    phone = phone_secs / 60 * per_minute_rate
    stt = usage.stt_seconds / 60 * rates.stt_per_minute
    tts_rate = rates.tts_per_1k_chars.get(usage.tts_model, max(rates.tts_per_1k_chars.values()))
    tts = usage.tts_chars / 1000 * tts_rate
    # Cached tokens are part of the prompt count; bill them at the cached rate.
    cached = min(usage.llm_cached_tokens, usage.llm_prompt_tokens)
    uncached = usage.llm_prompt_tokens - cached
    llm = (
        uncached * rates.llm_input_per_m
        + cached * rates.llm_cached_input_per_m
        + usage.llm_completion_tokens * rates.llm_output_per_m
    ) / 1_000_000
    total = phone + stt + tts + llm
    talk_minutes = usage.call_seconds / 60
    per_minute = total / talk_minutes if talk_minutes > 0 else None
    return CallCost(
        phone=round(phone, 2),
        stt=round(stt, 2),
        tts=round(tts, 2),
        llm=round(llm, 4),
        total=round(total, 2),
        talk_minutes=round(talk_minutes, 2),
        per_minute=round(per_minute, 2) if per_minute is not None else None,
    )
