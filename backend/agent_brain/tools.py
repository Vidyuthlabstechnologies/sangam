"""Tools every agent has, as OpenAI-style function schemas.

Connector tools (calendar, sheets, CRM, WhatsApp) come from the connectors
module and are added next to these in the runtime. Every tool runs on the
backend through POST /internal/calls/{id}/tools/{name}; the engine only does
the phone part of a transfer or a hang-up.

`x_sangam` is our own key: strip it (see `for_llm`) before sending tools to a
model.
"""
from __future__ import annotations

import copy
from typing import Any

from agent_brain.languages import TRANSFER_LINES, line

TRANSFER = "transfer_to_human"
END_CALL = "end_call"
RECORD_OUTCOME = "record_outcome"
SEARCH_KNOWLEDGE = "search_knowledge"

BUILTIN_NAMES = frozenset({TRANSFER, END_CALL, RECORD_OUTCOME, SEARCH_KNOWLEDGE})


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def builtin_tools(
    language: str, *, outcomes: list[str], has_knowledge: bool, emergency_only: bool = False
) -> list[dict[str, Any]]:
    tools = [
        _fn(
            TRANSFER,
            "Connect the caller to a person at the business. Use it when the caller asks for a "
            "person, is upset, or needs something you cannot do or answer. Say nothing else first.",
            {"reason": {"type": "string", "description": "Why, in a few words."}},
            ["reason"],
        ),
        _fn(
            END_CALL,
            "Hang up, after you have said goodbye. Use it when the conversation is finished, the "
            "caller asks to stop, or it is the wrong number.",
            {"reason": {"type": "string"}},
            ["reason"],
        ),
        _fn(
            RECORD_OUTCOME,
            "Save what happened on this call. Call it once you know the result, and again if it "
            "changes. Always call it before end_call.",
            {
                "summary": {"type": "string", "description": "One sentence in English."},
                "outcome": {"type": "string", "enum": outcomes},
                "opt_out": {
                    "type": "boolean",
                    "description": "True if the person asked not to be called again.",
                },
                "callback_requested": {"type": "boolean"},
                "callback_time": {
                    "type": "string",
                    "description": "When they want the callback, as they said it.",
                },
                "fields": {
                    "type": "object",
                    "description": "Details collected, such as name, requirement, date.",
                },
            },
            ["summary", "outcome"],
        ),
    ]
    if emergency_only:
        tools[0] = _fn(
            TRANSFER,
            "Connect the caller to a person ONLY for an emergency, as the handover rules describe, or "
            "when you cannot tell whether it is one. For anything else do not call this: take their "
            "message and say the team will call back. Say nothing else first.",
            {"reason": {"type": "string", "description": "Why, in a few words."},
             "emergency": {"type": "boolean", "description": "True only for an emergency."}},
            ["reason", "emergency"],
        )
    # No "connecting you" filler when the call may turn out to be a message.
    filler = "" if emergency_only else line(TRANSFER_LINES, language)
    tools[0]["x_sangam"] = {"kind": "builtin", "filler": filler, "timeout_s": 3}
    tools[1]["x_sangam"] = {"kind": "builtin", "filler": "", "timeout_s": 2}
    tools[2]["x_sangam"] = {"kind": "builtin", "filler": "", "timeout_s": 2}
    if has_knowledge:
        search = _fn(
            SEARCH_KNOWLEDGE,
            "Look up the business's information (services, policies, timings, prices). Use it "
            "before answering any question the instructions and facts do not already answer.",
            {"query": {"type": "string", "description": "What to look up, in the caller's words."}},
            ["query"],
        )
        search["x_sangam"] = {"kind": "builtin", "filler": "", "timeout_s": 2}
        tools.append(search)
    return tools


def for_llm(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tools as an OpenAI-compatible API accepts them."""
    out = []
    for tool in tools:
        clean = copy.deepcopy(tool)
        clean.pop("x_sangam", None)
        out.append(clean)
    return out


def tool_names(tools: list[dict[str, Any]]) -> set[str]:
    return {t["function"]["name"] for t in tools}
