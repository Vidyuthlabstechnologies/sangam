"""Turn a dialect choice into what the Samvaad agent receives.

Samvaad agents are built in its dashboard, so the prompt lives there. Per call
we can send only ``agent_variables``, the opening language and the first line.
The agent prompt must therefore reference these variables; ``AGENT_PROMPT_BLOCK``
is the text to paste into it once (also served at GET /dialects/agent-prompt).

Variables sent on every call that has a dialect choice:

  dialect_id         pack id the call opens in, or "neutral"
  dialect_name       human name of that pack
  dialect_style      compact style guide for the opening pack
  dialect_options    the other packs the agent may switch to, with cue words
  dialect_rules      how to listen and adapt, and how to stay respectful

At the end of a call the agent should set ``caller_dialect`` to the id that
best matches how the caller spoke (or "unknown"). We log it and use it as the
opening dialect next time.
"""
from __future__ import annotations

from typing import Any

from app.core.dialects.packs import DialectPack
from app.core.dialects.resolver import DialectChoice

# Hard cap so variables stay well inside the single-call 8,000 character limit.
MAX_STYLE_CHARS = 2400
MAX_OPTIONS_CHARS = 1200

RULES = (
    "Open in the style in dialect_style. After the caller's first reply, match how they actually speak: "
    "if their words fit one of dialect_options better, switch to that style; if they speak another language "
    "or ask for one, switch to it at once and stay there. Use local words lightly and naturally, the way a "
    "polite person from that area would on a business call. Never exaggerate, never mock, never put on a comic "
    "accent, and never comment on how the caller speaks. Keep the AI disclosure and every compliance rule "
    "unchanged. If unsure, speak neutral, polite {language}. At the end of the call set caller_dialect to the "
    "option id that best matches how the caller spoke, or unknown."
)

AGENT_PROMPT_BLOCK = """## How to speak (dialect matching)
You are calling as {{dialect_name}} style.
{{dialect_style}}

Other ways the caller may speak, with their giveaway words:
{{dialect_options}}

{{dialect_rules}}

When the call ends, set the variable caller_dialect to one option id (or "unknown")."""


def style_guide(pack: DialectPack) -> str:
    lines = [f"{pack.name} ({pack.language}). {pack.tone}"]
    if pack.prosody:
        lines.append(f"Rhythm: {pack.prosody}")
    if pack.code_mixing:
        lines.append(f"Code-mixing: {pack.code_mixing}")
    if pack.greetings:
        lines.append("Greetings: " + "; ".join(pack.greetings))
    if pack.vocabulary:
        lines.append(
            "Words: " + "; ".join(
                f"{v.local} for {v.standard}" + (f" ({v.note})" if v.note else "") for v in pack.vocabulary
            )
        )
    if pack.phrases:
        lines.append("Natural phrases: " + "; ".join(pack.phrases))
    if pack.grammar_notes:
        lines.append("Grammar: " + " ".join(pack.grammar_notes))
    if pack.avoid:
        lines.append("Avoid: " + "; ".join(pack.avoid))
    for ex in pack.examples[:2]:
        lines.append(f"Example. Caller: {ex.user} You: {ex.agent}")
    text = "\n".join(lines)
    return text[:MAX_STYLE_CHARS]


def options_text(packs: list[DialectPack]) -> str:
    parts = []
    for p in packs:
        cues = ", ".join(p.cues.strong[:8])
        parts.append(f"{p.id}: {p.name} ({p.language}); cues: {cues}")
    return "\n".join(parts)[:MAX_OPTIONS_CHARS]


def agent_variables(choice: DialectChoice, language: str | None) -> dict[str, Any]:
    """Variables for one call. Empty when nothing is known about the caller's area or language.

    ``language`` is the language the call opens in when known; None means the
    agent's own default.
    """
    if choice.pack is None and not choice.candidates:
        return {}
    pack = choice.pack
    language = (pack.language if pack else language) or "your default language"
    options = [p for p in choice.candidates if not pack or p.id != pack.id]
    return {
        "dialect_id": pack.id if pack else "neutral",
        "dialect_name": pack.name if pack else f"neutral {language}",
        "dialect_style": style_guide(pack) if pack else f"Neutral, polite {language}. Mirror the caller.",
        "dialect_options": options_text(options),
        "dialect_rules": RULES.format(language=language),
    }


def opener(pack: DialectPack, name: str | None, business: str | None) -> str:
    """The pack's first line for this person. Always carries the AI disclosure."""
    first = (name or "").strip().split(" ")[0] if name else ""
    template = pack.opener if first else pack.opener_no_name
    return template.replace("{name}", first).replace("{business}", (business or "").strip() or "our team")
