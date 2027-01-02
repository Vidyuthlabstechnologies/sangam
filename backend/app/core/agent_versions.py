"""Draft, check, publish and roll back an agent.

Rules this module keeps:
  * the agent row is what callers get, so a draft never touches it;
  * nothing is published that states a number the owner never gave;
  * every applied version is kept, and publishing an old one goes back to it.
"""
from __future__ import annotations

import copy
import json
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_brain import opening_line
from agent_brain.guard import unverified_numbers
from app.config import settings
from app.core import agent_service as svc
from app.models.agent import Agent, AgentStatus
from app.models.agent_version import AgentVersion
from app.models.sangamitra_release import utcnow_naive

logger = logging.getLogger("sangam.agents")

# Everything that changes how an agent behaves on a call.
FIELDS: tuple[str, ...] = (
    "name", "business_name", "business_description", "template", "direction", "language",
    "extra_languages", "instructions", "first_line", "greeting", "voice_id", "voice_settings",
    "facts", "knowledge", "connectors", "transfer_number", "handover_rules", "handover_mode", "record_calls",
    "max_call_seconds", "dialect_mode", "dialect_voice",
)


class StaleDraft(Exception):
    """The agent changed after this draft was written."""


class ChecksFailed(Exception):
    def __init__(self, checks: list[dict[str, Any]]):
        super().__init__("checks failed")
        self.checks = checks


def snapshot(agent: Agent) -> dict[str, Any]:
    return {field: copy.deepcopy(getattr(agent, field)) for field in FIELDS}


def as_agent(agent: Agent, config: dict[str, Any], number: int) -> Agent:
    """`agent` with `config` on top, never added to the database session."""
    values = {**snapshot(agent), **{k: v for k, v in config.items() if k in FIELDS}}
    return Agent(id=agent.id, tenant_id=agent.tenant_id, status=agent.status, version=number,
                 **copy.deepcopy(values))


async def next_number(session: AsyncSession, agent: Agent) -> int:
    highest = await session.scalar(
        select(func.max(AgentVersion.number)).where(AgentVersion.agent_id == agent.id)
    )
    return max(int(agent.version or 0), int(highest or 0)) + 1


async def get(session: AsyncSession, agent_id: str, number: int) -> AgentVersion | None:
    return await session.scalar(
        select(AgentVersion).where(AgentVersion.agent_id == agent_id, AgentVersion.number == number, AgentVersion.source != "discarded")
    )


async def history(session: AsyncSession, agent_id: str) -> list[AgentVersion]:
    rows = await session.scalars(
        select(AgentVersion).where(AgentVersion.agent_id == agent_id, AgentVersion.source != "discarded").order_by(AgentVersion.number.desc())
    )
    return list(rows)


def add(
    session: AsyncSession,
    agent: Agent,
    *,
    number: int,
    config: dict[str, Any],
    source: str,
    note: str = "",
    said: str = "",
    by: str | None = None,
    applied: bool,
) -> AgentVersion:
    row = AgentVersion(
        agent_id=agent.id,
        tenant_id=agent.tenant_id,
        number=number,
        base_number=agent.version,
        config=config,
        source=source,
        note=note[:300],
        said=said[:8000],
        created_by=by,
        applied_at=utcnow_naive() if applied else None,
        # An applied version of a live agent is what callers get from now on.
        live_at=utcnow_naive() if applied and agent.status == AgentStatus.LIVE else None,
    )
    session.add(row)
    return row


async def mark_live(session: AsyncSession, agent: Agent) -> None:
    """Note that callers now get the agent's current version. Does not commit."""
    await ensure_baseline(session, agent)
    row = await get(session, agent.id, agent.version)
    if row is not None and row.live_at is None:
        row.live_at = utcnow_naive()


async def ensure_baseline(session: AsyncSession, agent: Agent) -> None:
    """Keep what the agent is now, for agents made before versions were kept."""
    if await get(session, agent.id, agent.version) is None:
        add(session, agent, number=agent.version, config=snapshot(agent), source="baseline",
            note="As it was", applied=True)
        await session.flush()


# ---------------------------------------------------------------------- checks
async def _owner_said(session: AsyncSession, agent: Agent, config: dict[str, Any], said: str) -> list[str]:
    """Every text the owner gave: numbers in these may be repeated to callers."""
    # Only versions that were applied: an abandoned draft was never approved.
    rows = await session.scalars(
        select(AgentVersion.said).where(AgentVersion.agent_id == agent.id, AgentVersion.applied_at.is_not(None))
    )
    facts = [f"{f.get('label', '')} {f.get('value', '')}" for f in config.get("facts") or []]
    return [
        said,
        *[r for r in rows if r],
        *facts,
        str(config.get("knowledge") or ""),
        str(config.get("business_description") or ""),
        str(config.get("business_name") or ""),
        str(config.get("transfer_number") or ""),
    ]


async def check(
    session: AsyncSession, agent: Agent, config: dict[str, Any], *, said: str = "", try_call: bool = True
) -> list[dict[str, Any]]:
    """What has to be true before callers get `config`. Each is {id, ok, detail}."""
    candidate = as_agent(agent, config, agent.version)
    results: list[dict[str, Any]] = []

    has_instructions = bool((candidate.instructions or "").strip())
    results.append({"id": "instructions", "ok": has_instructions,
                    "detail": "" if has_instructions else "Say what the agent should do on a call."})

    spec = await svc.spec_for(session, candidate)
    direction = svc.default_direction(candidate)
    results.append({"id": "says_it_is_ai", "ok": True,
                    "detail": opening_line(spec, direction)})

    spoken = " ".join(
        str(getattr(candidate, field) or "")
        for field in ("instructions", "greeting", "first_line", "handover_rules")
    )
    unknown = unverified_numbers(spoken, await _owner_said(session, agent, snapshot(candidate), said))
    results.append({
        "id": "only_your_numbers",
        "ok": not unknown,
        "detail": "" if not unknown else
        f"These numbers are not in anything you told us: {', '.join(unknown)}. Add them as facts or remove them.",
    })

    if try_call and has_instructions:
        results.append(await _try_call(session, candidate))
    return results


async def _try_call(session: AsyncSession, candidate: Agent) -> dict[str, Any]:
    """One text turn through the same brain a phone call uses. No app actions run."""
    quiet = as_agent(candidate, {"connectors": []}, candidate.version)
    try:
        call = await svc.start_call(
            session, quiet, {"direction": "test", "channel": "text_test", "engine": "text"}
        )
        out = await svc.test_turn(session, quiet, call, [], "Hello, what do you offer?")
        reply = (out.get("reply") or "").strip()
    except Exception:
        logger.exception("Trial conversation failed for agent %s", candidate.id)
        return {"id": "test_conversation", "ok": False, "detail": "The trial conversation did not run. Try again."}
    return {"id": "test_conversation", "ok": bool(reply), "detail": reply[:300]}


def passed(checks: list[dict[str, Any]]) -> bool:
    return all(c["ok"] for c in checks)


# --------------------------------------------------------------------- publish
async def publish(
    session: AsyncSession, agent: Agent, row: AgentVersion, *, by: str | None, checks: list[dict[str, Any]] | None = None
) -> AgentVersion:
    """Make `row` what callers get. Commits. Returns the version now live.

    A draft goes live as itself. An earlier version is copied to a new number
    first, so history only ever moves forward.
    """
    # Checked before the row is locked: the trial conversation commits.
    previous_version = agent.version
    checked_config = copy.deepcopy(row.config)
    if row.live_at is None:
        checks = checks if checks is not None else await check(session, agent, checked_config, said=row.said)
        if not passed(checks):
            raise ChecksFailed(checks)
    await session.refresh(agent, with_for_update=True)
    await session.refresh(row, with_for_update=True)
    if (row.source == "discarded" or row.config != checked_config
            or agent.status == AgentStatus.ARCHIVED or agent.version != previous_version):
        raise StaleDraft()
    if row.applied_at is None and row.base_number != agent.version:
        raise StaleDraft()
    if row.applied_at is not None and row.number != agent.version:
        number = await next_number(session, agent)
        agent.status = AgentStatus.LIVE
        row = add(session, agent, number=number, config=copy.deepcopy(row.config),
                  source="rollback", note=f"Back to version {row.number}", by=by, applied=True)
    for field in FIELDS:
        if field in row.config:
            setattr(agent, field, copy.deepcopy(row.config[field]))
    now = utcnow_naive()
    agent.version = row.number
    agent.status = AgentStatus.LIVE
    agent.published_at = now
    row.applied_at = row.applied_at or now
    row.live_at = row.live_at or now
    await session.commit()
    await session.refresh(agent)
    await session.refresh(row)
    return row


# ------------------------------------------------------------- changes by words
CHANGE_PROMPT = """You edit a phone-call agent for an Indian business. The owner said what they want changed, possibly in an Indian language or mixed with English.
Return ONLY a JSON object. Include only the keys that must change:
"name", "instructions" (the full new text, second person), "greeting" (said when answering), "first_line" (said when calling out), "handover_rules" (one sentence), "facts" (the full new list of {"label","value"}), "new_information" (anything new about the business worth keeping), "summary" (always: one short English sentence saying what you changed).
Keep everything the owner did not ask to change. Never invent a price, number, offer, timing or policy.
Current agent:
"""


async def apply_words(agent: Agent, said: str) -> tuple[dict[str, Any], str, bool]:
    """The agent's config with the owner's spoken or typed change applied.

    Returns (config, summary, used_ai). Saves nothing.
    """
    config = snapshot(agent)
    said = said.strip()
    parsed: dict[str, Any] | None = None
    if not settings.use_fixtures and (settings.sarvam_api_key or "").strip():
        current = {k: config[k] for k in ("name", "instructions", "greeting", "first_line", "handover_rules", "facts")}
        try:
            message = await svc.chat(
                [{"role": "system", "content": CHANGE_PROMPT + json.dumps(current, ensure_ascii=False)},
                 {"role": "user", "content": said[:6000]}],
                [], settings.agent_llm_model, temperature=0.2, max_tokens=3000,
            )
            parsed = svc.parse_json(message.get("content") or "")
        except Exception:
            logger.exception("AI change failed for agent %s", agent.id)

    if parsed:
        limits = {"name": 120, "instructions": 8000, "greeting": 400, "first_line": 400, "handover_rules": 1000}
        for key, limit in limits.items():
            if isinstance(parsed.get(key), str) and parsed[key].strip():
                config[key] = parsed[key].strip()[:limit]
        if isinstance(parsed.get("facts"), list):
            facts = [
                {"label": str(f.get("label", "")).strip()[:80], "value": str(f.get("value", "")).strip()[:200]}
                for f in parsed["facts"] if isinstance(f, dict) and f.get("label") and f.get("value")
            ]
            given = " ".join([said, *(f"{f['label']} {f['value']}" for f in config["facts"] or []),
                              str(config.get("knowledge") or "")])
            config["facts"] = [f for f in facts if not unverified_numbers(f["value"], [given], free_up_to=0)][:200]
        info = parsed.get("new_information")
        if isinstance(info, str) and info.strip() and not unverified_numbers(info, [said]):
            config["knowledge"] = f"{config.get('knowledge') or ''}\n{info.strip()}".strip()[:60000]
        summary = str(parsed.get("summary") or "Updated from what you said.")[:300]
        return config, summary, True

    # No model: keep the owner's words verbatim so nothing they asked is lost.
    config["instructions"] = f"{config['instructions']}\nThe owner also asked: {said}".strip()[:8000]
    config["facts"] = svc.merge_facts(list(config["facts"] or []), svc.extract_facts(said))
    return config, "Added your words to the instructions.", False


def diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"field": f, "before": before.get(f), "after": after.get(f)}
        for f in FIELDS if f in after and before.get(f) != after.get(f)
    ]
