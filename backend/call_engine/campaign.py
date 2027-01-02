"""A campaign call that runs on an inline agent.

The backend sends a campaign's calls with an inline `agent`, so no call record
exists there and nothing would come back. Such a call gets one local tool,
`record_outcome`, and when it ends the engine reports it to
`POST /campaigns/engine-events`: status, transcript, what the model recorded
(goal reached, do not call again, call me back) and the billed seconds.
"""

from __future__ import annotations

from typing import Any

from call_engine.agent import TRANSFER_TOOL, AgentConfig
from call_engine.runtime import Runtime

RECORD_OUTCOME = "record_outcome"
# The backend takes at most this many transcript turns.
MAX_TURNS = 500

OUTCOME_RULES = (
    "When you know how the call went, call record_outcome, and call it again if that changes. "
    "Set goal_achieved true only if the person clearly agreed to the goal of this call. "
    "Set opt_out true if they ask not to be called again. "
    "Set callback_requested true if they want a person to call them back."
)

_RECORD_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": RECORD_OUTCOME,
        "description": "Save how this call went.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "One sentence in English."},
                "goal_achieved": {"type": "boolean"},
                "opt_out": {"type": "boolean"},
                "callback_requested": {"type": "boolean"},
                "callback_time": {"type": "string", "description": "As the person said it."},
            },
            "required": ["summary"],
        },
    },
}

_TRANSFER: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": TRANSFER_TOOL,
        "description": "Connect the person to a colleague when they ask for one.",
        "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": []},
    },
}

_FLAGS = ("goal_achieved", "opt_out", "callback_requested")
_TEXTS = ("summary", "callback_time")


def runtime_for_campaign(agent: AgentConfig) -> Runtime:
    """The inline agent's runtime, with the tools this engine runs itself."""
    runtime = Runtime.from_agent(agent)
    runtime.tools = [_RECORD_TOOL, *([_TRANSFER] if runtime.handover_number else [])]
    runtime.system_prompt = f"{runtime.system_prompt}\n\n{OUTCOME_RULES}"
    # Tools are offered the same way as a backend runtime's.
    runtime.inline = False
    return runtime


def _true(value: Any) -> bool:
    return value is True or str(value).strip().lower() in ("true", "yes", "1")


def run_tool(outcome: dict[str, Any], name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a local tool, writing what the model recorded into `outcome`."""
    if name == TRANSFER_TOOL:
        return {"status": "done", "say": "", "data": {}, "action": "transfer"}
    if name != RECORD_OUTCOME:
        return {"status": "not_allowed", "say": "", "data": {}, "action": None}
    for key in _TEXTS:
        if arguments.get(key):
            outcome[key] = str(arguments[key])[:500]
    for key in _FLAGS:
        if arguments.get(key) is not None:
            outcome[key] = _true(arguments[key])
    # Once someone has asked not to be called, a later record cannot undo it.
    if _true(arguments.get("opt_out")):
        outcome["_opted_out"] = True
    if outcome.get("_opted_out"):
        outcome["opt_out"] = True
    return {"status": "done", "say": "", "data": {"saved": True}, "action": None}


def report(
    *,
    campaign_contact_id: str,
    status: str,
    hangup_cause: str | None,
    stream_started: bool,
    transcript: list[dict[str, str]],
    outcome: dict[str, Any],
    billed_seconds: float | None,
) -> dict[str, Any]:
    """The body of POST /campaigns/engine-events for one finished call."""
    if not stream_started and "busy" in (hangup_cause or "").lower():
        status = "busy"
    final_vars = {k: v for k, v in outcome.items() if not k.startswith("_")}
    return {
        "campaign_contact_id": campaign_contact_id,
        "status": status,
        "transcript": transcript[-MAX_TURNS:] or None,
        "final_vars": final_vars or None,
        "billed_seconds": billed_seconds,
    }
