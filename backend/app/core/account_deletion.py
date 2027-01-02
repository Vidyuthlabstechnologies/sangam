"""Delete or anonymise personal data the authenticated actor owns.

Workflows that still have another participant are left intact: this deployment
has no organization table, so a shared workflow is not one person's private
record. The actor row itself is anonymised and deactivated rather than deleted,
because payments and workflows reference it.
"""
from __future__ import annotations

from typing import List

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import other_participants
from app.models.actor import Actor
from app.models.capability import RegisteredCapability
from app.models.document import ExtractedDocument
from app.models.vendor import Vendor
from app.models.voice_callback import VoiceCallback
from app.models.workflow import Workflow


async def purge_tenant_records(session: AsyncSession, tenant_id: str) -> List[str]:
    """Erase what a business collected about the people it called (DPDP Act 2023, s.8(7)).

    Campaign contact lists hold callers' names and numbers; call attempts,
    campaign contacts and safety reports hold transcripts. Once the business
    is deleted there is no purpose left for any of it, so it goes, along with
    the agent bindings that would let the tenant id place calls again.
    """
    from app.models.agent_version import AgentVersion
    from app.models.receptionist import OwnerQuestion, Receptionist
    from app.models.phone_line import PhoneLine
    from app.models.business_setup import BusinessSetup
    from app.models.campaign import CallCampaign, CampaignContact, DoNotCallEntry
    from app.models.phone_verification import PhoneVerification
    from app.models.dialect import DialectCorpusSample, DialectObservation
    from app.models.samvaad import SamvaadAgentBinding, SamvaadCallAttempt
    from app.models.sangamitra_release import AiSafetyReportModel, ComposioExecutionLogModel, StorePurchaseModel

    deleted: List[str] = []
    campaign_ids = select(CallCampaign.id).where(CallCampaign.tenant_id == tenant_id)
    steps = (
        ("owner_questions", delete(OwnerQuestion).where(OwnerQuestion.tenant_id == tenant_id)),
        ("receptionists", delete(Receptionist).where(Receptionist.tenant_id == tenant_id)),
        ("phone_lines", delete(PhoneLine).where(PhoneLine.tenant_id == tenant_id)),
        ("agent_versions", delete(AgentVersion).where(AgentVersion.tenant_id == tenant_id)),
        ("business_setup", delete(BusinessSetup).where(BusinessSetup.tenant_id == tenant_id)),
        ("campaign_contacts", delete(CampaignContact).where(CampaignContact.campaign_id.in_(campaign_ids))),
        ("campaigns", delete(CallCampaign).where(CallCampaign.tenant_id == tenant_id)),
        ("call_records", delete(SamvaadCallAttempt).where(SamvaadCallAttempt.tenant_id == tenant_id)),
        ("agent_bindings", delete(SamvaadAgentBinding).where(SamvaadAgentBinding.tenant_id == tenant_id)),
        ("do_not_call_list", delete(DoNotCallEntry).where(DoNotCallEntry.tenant_id == tenant_id)),
        ("tool_execution_logs", delete(ComposioExecutionLogModel).where(ComposioExecutionLogModel.tenant_id == tenant_id)),
        ("ai_safety_reports", delete(AiSafetyReportModel).where(AiSafetyReportModel.tenant_id == tenant_id)),
        ("voice_callbacks", delete(VoiceCallback).where(VoiceCallback.tenant_id == tenant_id)),
        ("store_purchases", delete(StorePurchaseModel).where(StorePurchaseModel.tenant_id == tenant_id)),
        ("verified_phones", delete(PhoneVerification).where(PhoneVerification.tenant_id == tenant_id)),
        ("dialect_observations", delete(DialectObservation).where(DialectObservation.tenant_id == tenant_id)),
        ("dialect_corpus", delete(DialectCorpusSample).where(DialectCorpusSample.tenant_id == tenant_id)),
    )
    for label, stmt in steps:
        result = await session.execute(stmt)
        if (getattr(result, "rowcount", 0) or 0) > 0:
            deleted.append(label)
    # App connections: removed at Composio too, so no token outlives the business.
    from app.core.connectors.service import purge_tenant as purge_connectors

    deleted.extend(await purge_connectors(session, tenant_id))
    return deleted


async def purge_actor_personal_data(session: AsyncSession, actor: Actor, tenant_id: str) -> List[str]:
    deleted: List[str] = []

    attrs = actor.extra_attributes or {}
    if attrs.get("fcm_tokens"):
        deleted.append("fcm_tokens")
    actor.extra_attributes = {}
    actor.password_hash = None
    actor.email = None
    actor.name = "Deleted user"
    actor.is_active = False
    actor.roles = []
    actor.permissions = []
    deleted.append("actor_credentials")

    vendors = (
        await session.execute(select(Vendor).where(Vendor.owner_actor_id == actor.id))
    ).scalars().all()
    if vendors:
        vendor_ids = [vendor.id for vendor in vendors]
        await session.execute(delete(ExtractedDocument).where(ExtractedDocument.vendor_id.in_(vendor_ids)))
        for vendor in vendors:
            await session.delete(vendor)
        deleted.append("vendors")
        deleted.append("documents")

    tenant_ids = {tenant_id, str(actor.id)}
    callbacks = (
        await session.execute(select(VoiceCallback).where(VoiceCallback.tenant_id.in_(tenant_ids)))
    ).scalars().all()
    if callbacks:
        for row in callbacks:
            await session.delete(row)
        deleted.append("voice_callbacks")

    caps = (
        await session.execute(
            select(RegisteredCapability).where(RegisteredCapability.owner_actor_id == actor.id)
        )
    ).scalars().all()
    if caps:
        for cap in caps:
            await session.delete(cap)
        deleted.append("capabilities")

    workflows = (
        await session.execute(select(Workflow).where(Workflow.initiator_id == actor.id))
    ).scalars().all()
    anonymised = False
    for workflow in workflows:
        if await other_participants(session, workflow, actor.id):
            continue
        workflow.name = "Deleted workflow"
        workflow.description = None
        workflow.extra_attributes = None
        anonymised = True
    if anonymised:
        deleted.append("owned_workflows")
    return deleted
