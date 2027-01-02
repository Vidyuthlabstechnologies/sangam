"""Per-turn latency of a call: how long the caller waits, and where the time goes.

Pipecat's UserBotLatencyObserver splits each wait (caller stops speaking ->
agent's first audio) into named parts that add up to the whole: endpointing
wait, transcription, turn detection, LLM inference, sentence aggregation,
speech synthesis, output. TurnLatency keeps one compact record per turn, logs
it, and keeps the last few hundred in RECENT so a benchmark (fast/latbench.py)
or an admin route can read them without a database.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from loguru import logger
from pipecat.observers.user_bot_latency_observer import (
    LatencyBreakdown,
    UserBotLatencyObserver,
)

RECENT: deque[dict[str, Any]] = deque(maxlen=500)


@dataclass
class TurnTiming:
    label: str
    turn: int
    kind: str  # "reply" (after the caller spoke) or "greeting"
    total_s: float
    parts: dict[str, float] = field(default_factory=dict)
    ttfb: dict[str, float] = field(default_factory=dict)
    # Unix time the caller went quiet (None for a greeting); bot start = this + total_s.
    caller_quiet_at: float | None = None


def summarize(label: str, turn: int, b: LatencyBreakdown) -> TurnTiming:
    parts: dict[str, float] = {}
    for c in b.contributions:
        parts[c.key] = round(parts.get(c.key, 0.0) + c.duration_secs, 3)
    ttfb: dict[str, float] = {}
    for t in b.ttfb:
        name = t.processor.split("#")[0]
        ttfb.setdefault(name, round(t.duration_secs, 3))
    kind = "reply" if b.user_turn_start_time is not None else "greeting"
    return TurnTiming(label=label, turn=turn, kind=kind, total_s=round(b.total_secs, 3), parts=parts, ttfb=ttfb,
        caller_quiet_at=b.user_turn_start_time,
    )


def observer(label: str) -> UserBotLatencyObserver:
    """An observer that records every turn of one call under `label`."""
    obs = UserBotLatencyObserver()
    count = {"n": 0}

    @obs.event_handler("on_latency_breakdown")
    async def _on_breakdown(_obs: Any, breakdown: LatencyBreakdown) -> None:
        count["n"] += 1
        t = summarize(label, count["n"], breakdown)
        RECENT.append(asdict(t))
        logger.info(f"{label}: turn {t.turn} {t.kind} wait {t.total_s:.2f}s parts={t.parts}")

    return obs


def for_label(label: str) -> list[dict[str, Any]]:
    return [t for t in RECENT if t["label"] == label]
