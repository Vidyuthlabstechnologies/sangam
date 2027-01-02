"""The call engine's speed knobs, in one place, read from the environment.

Every knob has a default measured with fast/latbench.py (see fast/README.md
for the numbers), and an env var to switch it off again without a deploy of
new code, so a setting that misbehaves on live calls can be rolled back with
`gcloud run services update --update-env-vars`.

    CALL_FAST_VAD_STOP_SECS   silence before the turn detector looks (0.2; was 0.5)
    CALL_FAST_STT             "realtime" (Saaras v4 realtime socket, our VAD marks
                              the turn) or "streaming" (the older socket, flushed
                              on our VAD)
    CALL_FAST_STT_STREAM      realtime cadence: fast | balanced (fast)
    CALL_FAST_TRIM_LEAD       drop the silence Bulbul puts before each reply (1)
    CALL_FAST_STT_GATE        send audio to speech recognition only around speech (1)
    CALL_FAST_WARM_LLM        open the AI model's connection as the call starts (1)
    CALL_FAST_CACHE_LINES     replay the opening line from cached audio (1)
    CALL_FAST_WORD_END        end the turn on a clearly finished last word (1)
    CALL_FAST_MAX_WAIT_SECS   longest silence before the turn ends anyway (1.2; was 3)
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Tuning:
    vad_stop_secs: float = 0.2
    stt: str = "realtime"
    stt_stream: str = "fast"
    trim_lead: bool = True
    stt_gate: bool = True
    word_end: bool = True
    warm_llm: bool = True
    cache_lines: bool = True
    max_wait_secs: float = 1.2

    @classmethod
    def from_env(cls) -> Tuning:
        d = cls()
        stt = os.environ.get("CALL_FAST_STT", d.stt).strip().lower()
        stream = os.environ.get("CALL_FAST_STT_STREAM", d.stt_stream).strip().lower()
        return cls(
            vad_stop_secs=float(os.environ.get("CALL_FAST_VAD_STOP_SECS", d.vad_stop_secs)),
            stt=stt if stt in {"realtime", "streaming"} else d.stt,
            stt_stream=stream if stream in {"fast", "balanced"} else d.stt_stream,
            trim_lead=_flag("CALL_FAST_TRIM_LEAD", d.trim_lead),
            stt_gate=_flag("CALL_FAST_STT_GATE", d.stt_gate),
            word_end=_flag("CALL_FAST_WORD_END", d.word_end),
            warm_llm=_flag("CALL_FAST_WARM_LLM", d.warm_llm),
            cache_lines=_flag("CALL_FAST_CACHE_LINES", d.cache_lines),
            max_wait_secs=float(os.environ.get("CALL_FAST_MAX_WAIT_SECS", d.max_wait_secs)),
        )

    @classmethod
    def baseline(cls) -> Tuning:
        """The engine as it was before this tuning (for A/B runs)."""
        return cls(vad_stop_secs=0.5, stt="streaming", trim_lead=False, stt_gate=False, word_end=False, warm_llm=False,
            cache_lines=False,
        )
