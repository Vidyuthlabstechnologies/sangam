"""India calling compliance that is not about dialling order.

* AI disclosure: every AI call opens by saying it is an AI assistant and for
  which business. Under TRAI's 2026 rules an undeclared automated call counts
  as spam, and people hang up on bots that pretend to be human.
* DPDP retention: transcripts and call variables of the people a business
  called are kept for that business's retention period (default 90 days),
  then wiped. Outcome, duration and the masked number stay for the stats.
* Erasure: a person can ask a business to forget them. Their transcripts and
  variables go, and the number goes on the do-not-call list so no campaign
  rings it again.
"""
from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.campaign import CallCampaign, CampaignContact, DoNotCallEntry
from app.models.samvaad import SamvaadCallAttempt
from app.models.sangamitra_release import TenantWalletModel, utcnow_naive

DEFAULT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 730
# Rows wiped per tick; the next tick continues.
PURGE_BATCH = 500

# "AI" in Latin letters is how the term is written in every Indian language
# Samvaad speaks, so one check covers openers written in any of them.
_DISCLOSES = re.compile(r"(?<![A-Za-z])AI(?![A-Za-z])|artificial intelligence|virtual assistant", re.IGNORECASE)


def disclosed_opener(opening_line: str | None, business_name: str | None) -> str | None:
    """The opener with an AI disclosure in front when it has none. None keeps the agent's own."""
    line = (opening_line or "").strip()
    if not line:
        return None
    if _DISCLOSES.search(line):
        return line[:500]
    who = (business_name or "").strip()
    prefix = f"AI assistant from {who}. " if who else "This is an AI assistant. "
    return (prefix + line)[:500]


def ai_identity_variables(business_name: str | None) -> dict[str, str]:
    """Variables every agent receives so its prompt can introduce itself honestly."""
    who = (business_name or "").strip()
    return {
        "caller_is_ai": "true",
        "ai_disclosure": f"This is an AI assistant calling for {who}." if who else "This is an AI assistant.",
    }


async def purge_expired(session: AsyncSession, now=None) -> int:
    """Wipe transcripts older than each business's retention. Returns rows wiped."""
    now = now or utcnow_naive()
    tenants = (
        await session.execute(select(TenantWalletModel.tenant_id, TenantWalletModel.retention_days))
    ).all()
    custom = {t: d for t, d in tenants if d}
    wiped = 0

    # Campaign contacts: grouped by the campaign's tenant.
    rows = (
        await session.execute(
            select(CampaignContact.id, CampaignContact.completed_at, CallCampaign.tenant_id)
            .join(CallCampaign, CallCampaign.id == CampaignContact.campaign_id)
            .where(CampaignContact.completed_at.is_not(None), CampaignContact.transcript.is_not(None))
            .where(CampaignContact.completed_at < now - timedelta(days=MIN_RETENTION_DAYS))
            .limit(PURGE_BATCH * 4)
        )
    ).all()
    expired = [
        cid for cid, done, tid in rows
        if done < now - timedelta(days=custom.get(tid, DEFAULT_RETENTION_DAYS))
    ][:PURGE_BATCH]
    if expired:
        await session.execute(
            update(CampaignContact).where(CampaignContact.id.in_(expired)).values(transcript=None, variables=None)
        )
        wiped += len(expired)

    rows = (
        await session.execute(
            select(SamvaadCallAttempt.id, SamvaadCallAttempt.created_at, SamvaadCallAttempt.tenant_id)
            .where(or_(SamvaadCallAttempt.transcript.is_not(None), SamvaadCallAttempt.user_phone.is_not(None)))
            .where(SamvaadCallAttempt.created_at < now - timedelta(days=MIN_RETENTION_DAYS))
            .limit(PURGE_BATCH * 4)
        )
    ).all()
    expired = [
        aid for aid, created, tid in rows
        if created < now - timedelta(days=custom.get(tid, DEFAULT_RETENTION_DAYS))
    ][:PURGE_BATCH]
    if expired:
        await session.execute(
            update(SamvaadCallAttempt)
            .where(SamvaadCallAttempt.id.in_(expired))
            .values(transcript=None, final_agent_variables=None, user_phone=None)
        )
        wiped += len(expired)
    from app.models.agent import AgentCall

    own_rows = (
        await session.execute(
            select(AgentCall.id, AgentCall.created_at, AgentCall.tenant_id)
            .where(or_(AgentCall.from_number.is_not(None), AgentCall.to_number.is_not(None),
                       AgentCall.recording_url.is_not(None)))
            .where(AgentCall.created_at < now - timedelta(days=MIN_RETENTION_DAYS))
            .limit(PURGE_BATCH * 4)
        )
    ).all()
    own_expired = [
        cid for cid, created, tid in own_rows
        if created < now - timedelta(days=custom.get(tid, DEFAULT_RETENTION_DAYS))
    ][:PURGE_BATCH]
    if own_expired:
        await session.execute(
            update(AgentCall)
            .where(AgentCall.id.in_(own_expired))
            .values(transcript=[], outcome={}, from_number=None, to_number=None, recording_url=None)
        )
        wiped += len(own_expired)
    if wiped:
        await session.commit()
    return wiped


async def erase_number(session: AsyncSession, tenant_id: str, phone: str) -> int:
    """Forget one person for one business and never call them again. Returns calls wiped."""
    contacts = (
        await session.execute(
            select(CampaignContact)
            .join(CallCampaign, CallCampaign.id == CampaignContact.campaign_id)
            .where(CallCampaign.tenant_id == tenant_id, CampaignContact.phone == phone)
        )
    ).scalars().all()
    call_ids = [c.call_id for c in contacts if c.call_id]
    for c in contacts:
        c.transcript = None
        c.variables = None
        c.summary = "Erased at the person's request."
        c.name = ""
        c.opted_out = True
    if call_ids:
        await session.execute(
            update(SamvaadCallAttempt)
            .where(SamvaadCallAttempt.tenant_id == tenant_id, SamvaadCallAttempt.id.in_(call_ids))
            .values(transcript=None, final_agent_variables=None, user_phone=None)
        )
    # One-off calls to this person from Voice Agents.
    single = await session.execute(
        update(SamvaadCallAttempt)
        .where(SamvaadCallAttempt.tenant_id == tenant_id, SamvaadCallAttempt.user_phone == phone)
        .values(transcript=None, final_agent_variables=None, user_phone=None)
    )
    erased_single = getattr(single, "rowcount", 0) or 0
    # Calls on our own engine, either way round.
    from app.models.agent import AgentCall

    own = await session.execute(
        update(AgentCall)
        .where(AgentCall.tenant_id == tenant_id, or_(AgentCall.from_number == phone, AgentCall.to_number == phone))
        .values(transcript=[], outcome={}, from_number=None, to_number=None, recording_url=None)
    )
    erased_single += getattr(own, "rowcount", 0) or 0
    from app.core.dialects.tracking import erase_person

    await erase_person(session, tenant_id, phone)
    existing = await session.scalar(
        select(DoNotCallEntry.id).where(DoNotCallEntry.tenant_id == tenant_id, DoNotCallEntry.phone == phone)
    )
    if existing is None:
        session.add(DoNotCallEntry(tenant_id=tenant_id, phone=phone, reason="erased"))
    await session.commit()
    return len(contacts) + erased_single
