"""Dialect matching: speak the way the person being called speaks.

  packs.py       dialect packs and region maps (JSON in data/)
  resolver.py    the opening dialect, from pincode, address, landline, history
  classifier.py  what the caller actually spoke, from their words
  prompt.py      agent variables, opener and the agent-prompt block
  tracking.py    per-call log, learned priors, opt-in training corpus

``plan_call`` is the one entry point the dialling code uses.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.dialects import prompt
from app.core.dialects.packs import get_pack, load_catalog
from app.core.dialects.resolver import DialectChoice, resolve

MODES_BUILTIN = ("auto", "off")


@dataclass
class CallPlan:
    choice: DialectChoice
    agent_variables: dict[str, Any]
    language: str
    opener: str | None


def valid_mode(mode: str) -> bool:
    return mode in MODES_BUILTIN or get_pack(mode) is not None


def plan_call(
    *,
    mode: str,
    variables: dict[str, Any] | None,
    phone: str | None,
    contact_language: str | None,
    default_language: str,
    learned: tuple[str, float] | None,
    owner_opener: str | None,
    name: str | None,
    business: str | None,
) -> CallPlan | None:
    """What a call should open with. None when dialect matching is off.

    The person's own language (contact_language) always wins; a confident
    dialect may change only the campaign's default language. The business's
    own opening line wins over the pack's opener.
    """
    if mode == "off":
        return None
    forced = mode if mode != "auto" else None
    choice = resolve(variables=variables, phone=phone, language=contact_language, learned=learned, forced=forced)
    spoken = contact_language or (choice.pack.language if choice.pack else None)
    language = spoken or default_language
    variables_out = prompt.agent_variables(choice, spoken)
    if not variables_out:
        return None
    opener = None
    if not (owner_opener or "").strip() and choice.pack is not None:
        opener = prompt.opener(choice.pack, name, business)
    return CallPlan(choice=choice, agent_variables=variables_out, language=language, opener=opener)


__all__ = ["CallPlan", "DialectChoice", "get_pack", "load_catalog", "plan_call", "resolve", "valid_mode"]
