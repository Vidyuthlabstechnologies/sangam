"""One pending question per business agent and topic, with no caller identifiers."""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agent_brain.frontdesk import intent
from app.core.business_setup import hide_aadhaar
from app.models.agent import Agent
from app.models.receptionist import OwnerQuestion


async def ask(session: AsyncSession, agent: Agent, question: str) -> None:
    # Do not surface long monologues, contact details or credential-like strings.
    prompt = " ".join(question.split())
    if not 2 <= len(prompt) <= 220:
        return
    prompt = hide_aadhaar(prompt)
    prompt = re.sub(
        r"(?i)\S+@\S+|[a-z]{5}\d{4}[a-z]|(?:\d[\s().+-]*){7,}", "[private]", prompt
    )
    normalized = intent(prompt)
    if (
        not normalized
        or len(normalized) > 240
        or normalized in {intent(f["label"]) for f in agent.facts or []}
    ):
        return
    pending = select(OwnerQuestion).where(OwnerQuestion.agent_id == agent.id)
    if await session.scalar(pending.where(OwnerQuestion.normalized == normalized)):
        return
    if (
        await session.scalar(select(func.count()).select_from(pending.subquery())) or 0
    ) >= 75:
        return
    try:
        async with session.begin_nested():
            session.add(
                OwnerQuestion(
                    agent_id=agent.id,
                    tenant_id=agent.tenant_id,
                    question=prompt,
                    normalized=normalized,
                )
            )
            await session.flush()
    except IntegrityError:
        pass  # another concurrent call queued this question first
