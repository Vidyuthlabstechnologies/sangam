"""The agent's brain: prompt, opening line, tools and reply checks.

No `app.*` imports, so both the backend and the call engine
(backend/call_engine) can use it. Contract: docs/contracts/AGENT_API.md.
"""
from agent_brain.guard import (
    guard_reply,
    safety_net,
    wants_a_person,
    wants_no_more_calls,
)
from agent_brain.knowledge import KnowledgeIndex
from agent_brain.runtime import AgentSpec, build_runtime, opening_line

__all__ = [
    "AgentSpec",
    "KnowledgeIndex",
    "build_runtime",
    "guard_reply",
    "opening_line",
    "safety_net",
    "wants_a_person",
    "wants_no_more_calls",
]
