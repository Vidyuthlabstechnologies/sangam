"""Business (tenant) records.

Each business is one row in ``tenant_wallets``. The table name is historical:
Sangamitra used to sell prepaid call credit, and the row held the balance.
Billing is gone (the app is distributed directly, not through Google Play), so
the row is now only the business profile and its tenant boundary:

  * ``tenant_id`` names the business; every campaign, agent binding and call
    attempt carries it, and every API checks the caller owns it.
  * ``owner_actor_id`` is the signed-in user who owns it.
  * ``metering_key`` authenticates voice-call webhooks for this tenant only
    (``X-Tenant-Key``), so the shared webhook secret cannot act on another
    business. The name stays because the column does.

The balance, plan and autopay columns are left in place, unused, so existing
databases need no migration. Calls never check or debit them.
"""
from __future__ import annotations

import logging
import secrets
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.sangamitra_release import ComposioConnectionModel, TenantWalletModel

MASCOTS = ("v1", "v2", "v3")
STATUS_ACTIVE = "ACTIVE"
STATUS_DELETED = "DELETED"
DELETED_NAME = "Deleted account"

logger = logging.getLogger("sangam.tenants")


class TenantService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, tenant_id: str, *, lock: bool = False) -> Optional[TenantWalletModel]:
        stmt = select(TenantWalletModel).where(TenantWalletModel.tenant_id == tenant_id)
        if lock:
            stmt = stmt.with_for_update()
        tenant = (await self.session.execute(stmt)).scalar_one_or_none()
        if tenant is not None and not tenant.metering_key and tenant.business_name != DELETED_NAME:
            tenant.metering_key = secrets.token_urlsafe(32)
        return tenant

    async def get_or_create(
        self,
        tenant_id: str,
        *,
        owner_actor_id: Optional[uuid.UUID] = None,
        business_name: Optional[str] = None,
        mascot_id: Optional[str] = None,
        primary_language: Optional[str] = None,
        lock: bool = False,
    ) -> TenantWalletModel:
        tenant = await self.get(tenant_id, lock=lock)
        if tenant is None:
            slug = "".join(ch for ch in tenant_id.upper() if ch.isalnum())[:10] or "NEW"
            tenant = TenantWalletModel(
                tenant_id=tenant_id,
                owner_actor_id=owner_actor_id,
                business_name=business_name or "New Sangamitra Business",
                mascot_id=mascot_id if mascot_id in MASCOTS else "v1",
                primary_language=primary_language or "kn-IN",
                deployment_status=STATUS_ACTIVE,
                referral_code=f"SANGAM-{slug}-{uuid.uuid4().hex[:4].upper()}",
                metering_key=secrets.token_urlsafe(32),
            )
            self.session.add(tenant)
            try:
                await self.session.flush()
            except IntegrityError:
                # Two first requests raced; the other one won. Use its row.
                await self.session.rollback()
                tenant = await self.get(tenant_id, lock=lock)
                if tenant is None:
                    raise
        return tenant

    async def delete(self, tenant_id: str) -> List[str]:
        """Remove the business's personal data and its tool connections."""
        deleted: List[str] = []
        tenant = await self.get(tenant_id, lock=True)
        if tenant is not None:
            tenant.business_name = DELETED_NAME
            tenant.gstin = None
            tenant.assigned_did = None
            tenant.owner_actor_id = None
            tenant.dlt_entity_id = None
            tenant.caller_id = None
            tenant.metering_key = None
            tenant.deployment_status = STATUS_DELETED
            deleted += ["business_profile", "assigned_did_binding"]
        # Imported here: phone_number builds on this module.
        from app.core import phone_number

        if await phone_number.forget(self.session, tenant_id):
            deleted.append("phone_account")
        conns = (
            await self.session.execute(
                select(ComposioConnectionModel).where(ComposioConnectionModel.tenant_id == tenant_id)
            )
        ).scalars().all()
        for c in conns:
            await self.session.delete(c)
        if conns:
            deleted.append("tool_connections")
        return deleted

    @staticmethod
    def serialize(tenant: TenantWalletModel) -> Dict[str, Any]:
        return {
            "tenant_id": tenant.tenant_id,
            "business_name": tenant.business_name,
            "gstin": tenant.gstin,
            "assigned_did": tenant.assigned_did,
            "mascot_id": tenant.mascot_id,
            "primary_language": tenant.primary_language,
            "status": STATUS_DELETED if tenant.business_name == DELETED_NAME else STATUS_ACTIVE,
            "total_minutes_consumed": round((tenant.total_seconds_consumed or 0) / 60, 2),
            "referral_code": tenant.referral_code,
            "metering_key": tenant.metering_key,
            "dlt_entity_id": tenant.dlt_entity_id,
            "caller_id": tenant.caller_id,
            "retention_days": tenant.retention_days or 90,
            "plan_id": tenant.plan_id,
            "plan_valid_until": tenant.plan_valid_until.isoformat() if tenant.plan_valid_until else None,
            "call_provider": tenant.call_provider or "samvaad",
            "dialect_training_opt_in": bool(tenant.dialect_training_opt_in),
        }

    async def record_usage(self, tenant_id: str, duration_seconds: int) -> None:
        """Count call minutes for the business's own stats. Never blocks or charges."""
        if duration_seconds <= 0:
            return
        await self.session.execute(
            update(TenantWalletModel)
            .where(TenantWalletModel.tenant_id == tenant_id)
            .values(total_seconds_consumed=TenantWalletModel.total_seconds_consumed + int(duration_seconds))
        )


async def seed_demo_tenants(session: AsyncSession) -> None:
    """Create the two pilot demo businesses if missing. Never in production."""
    from app.config import settings

    if settings.environment.strip().lower() == "production":
        raise RuntimeError("Refusing to seed pilot tenants in production")
    svc = TenantService(session)
    seeds = (
        ("abhishek-industries", "Abhishek Industries (Tumakuru)", "+918064270314", "v3", "kn-IN"),
        ("surya-enterprises", "Surya Enterprises (Hyderabad)", "+918064270306", "v1", "te-IN"),
    )
    for tenant_id, name, did, mascot, lang in seeds:
        if await svc.get(tenant_id) is not None:
            continue
        tenant = await svc.get_or_create(
            tenant_id, business_name=name, mascot_id=mascot, primary_language=lang, lock=True
        )
        tenant.assigned_did = did
    await session.commit()
