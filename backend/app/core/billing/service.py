"""Subscription lifecycle: choose, upgrade, downgrade, cancel, renew, pay.

Rules (owner can change the unconfirmed ones in app/core/plans.py / settings):
  * A new subscription starts in ``pending_payment`` with an invoice for the
    setup fee plus the first month. Paying it activates the plan and starts the
    period on the payment date.
  * Upgrade switches now; the invoice is the price difference for the days left
    plus the setup fee difference.
  * Downgrade waits for the period end (``scheduled_plan_id``).
  * Cancel stops renewal at the period end; minutes stay usable until then.
  * Renewal (``renew_due``) bills the closed period's extra minutes plus the next
    month. Until paid the subscription is ``past_due``; calls keep working for
    ``BILLING_GRACE_DAYS``.
  * Minutes are counted per call, rounded up to the full minute.
"""
from __future__ import annotations

import calendar
import logging
import math
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.billing.providers import CheckoutRequest, PaymentProvider, get_provider
from app.core.plans import GST_PERCENT, Plan, get_plan
from app.models.billing import (
    Checkout,
    Invoice,
    InvoiceStatus,
    Subscription,
)
from app.models.billing import SubscriptionStatus as S
from app.models.sangamitra_release import TenantWalletModel, utcnow_naive

logger = logging.getLogger("sangam.billing")


class BillingError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# ------------------------------------------------------------------ helpers
def add_month(dt: datetime) -> datetime:
    year, month = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def billable_minutes(seconds: int) -> int:
    return int(math.ceil(max(0, seconds) / 60))


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def _line(description: str, quantity: int, unit_paise: int) -> dict[str, Any]:
    return {
        "description": description,
        "quantity": quantity,
        "unit_paise": unit_paise,
        "amount_paise": quantity * unit_paise,
    }


def included_for(sub: Subscription, plan: Plan) -> int:
    return plan.included_minutes + (sub.carried_minutes or 0)


def usage_summary(sub: Subscription, plan: Plan) -> dict[str, Any]:
    included = included_for(sub, plan)
    used = sub.period_minutes_used or 0
    overage = max(0, used - included)
    return {
        "minutes_used": used,
        "included_minutes": included,
        "carried_minutes": sub.carried_minutes or 0,
        "minutes_remaining": max(0, included - used),
        "overage_minutes": overage,
        "overage_paise": overage * plan.overage_paise_per_minute,
        "percent_used": round(100 * used / included, 1) if included else 0.0,
        "period_start": _iso(sub.current_period_start),
        "period_end": _iso(sub.current_period_end),
    }


def serialize_subscription(sub: Subscription) -> dict[str, Any]:
    return {
        "id": str(sub.id),
        "plan_id": sub.plan_id,
        "status": sub.status,
        "current_period_start": _iso(sub.current_period_start),
        "current_period_end": _iso(sub.current_period_end),
        "cancel_at_period_end": sub.cancel_at_period_end,
        "scheduled_plan_id": sub.scheduled_plan_id,
        "provider": sub.provider,
    }


def serialize_invoice(inv: Invoice) -> dict[str, Any]:
    return {
        "id": str(inv.id),
        "number": inv.number,
        "kind": inv.kind,
        "status": inv.status,
        "issued_at": _iso(inv.issued_at),
        "paid_at": _iso(inv.paid_at),
        "period_start": _iso(inv.period_start),
        "period_end": _iso(inv.period_end),
        "lines": inv.lines or [],
        "subtotal_paise": inv.subtotal_paise,
        "gst_paise": inv.gst_paise,
        "total_paise": inv.total_paise,
        "total_inr": round(inv.total_paise / 100, 2),
        # Android contract fields.
        "date": _iso(inv.issued_at),
        "amount_paise": inv.total_paise,
        "url": f"/billing/invoices/{inv.id}/html",
    }


def serialize_checkout(c: Checkout) -> dict[str, Any]:
    return {"id": str(c.id), "url": c.url, "status": c.status, "amount_paise": c.amount_paise,
            "checkout_url": c.url}


# ------------------------------------------------------------------ service
class BillingService:
    def __init__(self, session: AsyncSession, provider: PaymentProvider | None = None):
        self.session = session
        self.provider = provider if provider is not None else get_provider()

    # -- reads
    async def subscription(self, tenant_id: str, *, lock: bool = False) -> Subscription | None:
        stmt = select(Subscription).where(Subscription.tenant_id == tenant_id)
        if lock:
            stmt = stmt.with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def invoices(self, tenant_id: str) -> list[Invoice]:
        rows = await self.session.execute(
            select(Invoice).where(Invoice.tenant_id == tenant_id).order_by(Invoice.issued_at.desc())
        )
        return list(rows.scalars().all())

    async def invoice(self, tenant_id: str, invoice_id: uuid.UUID) -> Invoice | None:
        inv = await self.session.get(Invoice, invoice_id)
        return inv if inv is not None and inv.tenant_id == tenant_id else None

    async def agents_used(self, tenant_id: str) -> int:
        from app.models.samvaad import SamvaadAgentBinding

        n = await self.session.scalar(
            select(func.count()).select_from(SamvaadAgentBinding).where(SamvaadAgentBinding.tenant_id == tenant_id)
        )
        return int(n or 0)

    async def entitlements(self, tenant_id: str) -> dict[str, Any]:
        sub = await self.subscription(tenant_id)
        plan = get_plan(sub.plan_id) if sub else None
        can_call = False
        reason: str | None = "No plan chosen yet"
        if sub and plan:
            if sub.status == S.ACTIVE:
                can_call, reason = True, None
            elif sub.status == S.PAST_DUE:
                since = sub.past_due_since or sub.current_period_start
                if utcnow_naive() < since + timedelta(days=settings.billing_grace_days):
                    can_call, reason = True, None
                else:
                    reason = "Payment overdue"
            elif sub.status == S.PENDING_PAYMENT:
                reason = "Waiting for the first payment"
            else:
                reason = "Subscription canceled"
        return {
            "can_call": can_call,
            "reason": reason,
            "max_agents": plan.max_agents if plan else 0,
            "agents_used": await self.agents_used(tenant_id),
            "campaigns": bool(plan and plan.campaigns),
            "enforced": settings.billing_enforce,
        }

    # -- invoices and checkout
    async def _next_number(self) -> str:
        year = utcnow_naive().year
        prefix = f"SGM-{year}-"
        count = await self.session.scalar(
            select(func.count()).select_from(Invoice).where(Invoice.number.like(f"{prefix}%"))
        )
        return f"{prefix}{int(count or 0) + 1:06d}"

    async def _issue_invoice(
        self,
        sub: Subscription,
        kind: str,
        lines: list[dict[str, Any]],
        *,
        period: tuple[datetime | None, datetime | None] = (None, None),
        activates_plan_id: str | None = None,
    ) -> Invoice | None:
        lines = [ln for ln in lines if ln["amount_paise"] > 0]
        if not lines:
            return None
        subtotal = sum(ln["amount_paise"] for ln in lines)
        gst = int(round(subtotal * GST_PERCENT / 100))
        tenant = (
            await self.session.execute(select(TenantWalletModel).where(TenantWalletModel.tenant_id == sub.tenant_id))
        ).scalar_one_or_none()
        for attempt in range(5):
            inv = Invoice(
                number=await self._next_number(),
                tenant_id=sub.tenant_id,
                subscription_id=sub.id,
                kind=kind,
                status=InvoiceStatus.OPEN,
                period_start=period[0],
                period_end=period[1],
                lines=lines,
                subtotal_paise=subtotal,
                gst_paise=gst,
                total_paise=subtotal + gst,
                activates_plan_id=activates_plan_id,
                buyer_name=tenant.business_name if tenant else None,
                buyer_gstin=tenant.gstin if tenant else None,
            )
            try:
                async with self.session.begin_nested():
                    self.session.add(inv)
                return inv
            except IntegrityError:
                continue  # Another invoice took the number; take the next one.
        raise BillingError(503, "Could not number the invoice, try again")

    async def oldest_open_invoice(self, tenant_id: str) -> Invoice | None:
        return (
            await self.session.execute(
                select(Invoice)
                .where(Invoice.tenant_id == tenant_id, Invoice.status == InvoiceStatus.OPEN)
                .order_by(Invoice.issued_at)
                .limit(1)
            )
        ).scalar_one_or_none()

    async def checkout_for(self, inv: Invoice, *, api_base: str) -> Checkout:
        if self.provider is None:
            raise BillingError(503, "Online payments are not set up yet")
        plan_note = f"Sangam invoice {inv.number}"
        c = Checkout(
            id=uuid.uuid4(),
            invoice_id=inv.id,
            tenant_id=inv.tenant_id,
            provider=self.provider.name,
            amount_paise=inv.total_paise,
        )
        sess = self.provider.create_checkout(
            CheckoutRequest(
                checkout_id=str(c.id),
                invoice_number=inv.number,
                amount_paise=inv.total_paise,
                description=plan_note,
                tenant_id=inv.tenant_id,
                return_url=f"{settings.web_app_url.rstrip('/')}/billing?checkout={c.id}",
            ),
            api_base=api_base,
        )
        c.provider_ref, c.url = sess.provider_ref, sess.url
        self.session.add(c)
        await self.session.flush()
        return c

    async def mark_paid(self, inv: Invoice, *, provider_ref: str | None = None) -> None:
        """Record payment of one invoice and apply what it pays for. Idempotent."""
        if inv.status == InvoiceStatus.PAID:
            return
        now = utcnow_naive()
        inv.status, inv.paid_at = InvoiceStatus.PAID, now
        inv.provider_ref = provider_ref or inv.provider_ref
        sub = await self.session.get(Subscription, inv.subscription_id, with_for_update=True)
        if sub is None:
            return
        for ln in inv.lines or []:
            if ln.get("kind") == "setup":
                sub.setup_fee_paid_paise = (sub.setup_fee_paid_paise or 0) + ln["amount_paise"]
        if sub.status == S.PENDING_PAYMENT and inv.activates_plan_id:
            sub.plan_id = inv.activates_plan_id
            sub.status = S.ACTIVE
            sub.current_period_start = now
            sub.current_period_end = add_month(now)
            sub.period_minutes_used = 0
        elif sub.status == S.PAST_DUE:
            still_open = await self.session.scalar(
                select(func.count()).select_from(Invoice).where(
                    Invoice.subscription_id == sub.id,
                    Invoice.status == InvoiceStatus.OPEN,
                    Invoice.id != inv.id,
                )
            )
            if not still_open:
                sub.status, sub.past_due_since = S.ACTIVE, None

    async def complete_checkout(self, checkout_id: uuid.UUID, *, paid: bool, provider_ref: str | None = None) -> Checkout:
        c = await self.session.get(Checkout, checkout_id, with_for_update=True)
        if c is None:
            raise BillingError(404, "Checkout not found")
        if c.status == "paid":
            return c
        if not paid:
            c.status = "failed"
            return c
        inv = await self.session.get(Invoice, c.invoice_id, with_for_update=True)
        if inv is None:
            raise BillingError(404, "Invoice not found")
        c.status = "paid"
        await self.mark_paid(inv, provider_ref=provider_ref or c.provider_ref)
        return c

    # -- plan changes
    async def choose_plan(self, tenant_id: str, plan_id: str) -> tuple[Subscription, Invoice | None]:
        plan = get_plan(plan_id)
        if plan is None:
            raise BillingError(404, "Unknown plan")
        sub = await self.subscription(tenant_id, lock=True)
        now = utcnow_naive()

        if sub is None or sub.status == S.CANCELED:
            if sub is None:
                sub = Subscription(id=uuid.uuid4(), tenant_id=tenant_id, plan_id=plan.id)
                self.session.add(sub)
            await self._void_open(sub)
            sub.plan_id, sub.status = plan.id, S.PENDING_PAYMENT
            sub.current_period_start, sub.current_period_end = now, add_month(now)
            sub.cancel_at_period_end, sub.scheduled_plan_id = False, None
            sub.period_minutes_used, sub.carried_minutes, sub.canceled_at = 0, 0, None
            sub.provider = self.provider.name if self.provider else "manual"
            await self.session.flush()
            setup_due = max(0, plan.setup_fee_paise - (sub.setup_fee_paid_paise or 0))
            lines = [
                {**_line(f"{plan.name} one-time setup", 1, setup_due), "kind": "setup"},
                {**_line(f"{plan.name} plan, first month ({plan.included_minutes:,} minutes)", 1,
                         plan.monthly_price_paise), "kind": "plan"},
            ]
            inv = await self._issue_invoice(sub, "signup", lines, period=(now, add_month(now)),
                                            activates_plan_id=plan.id)
            return sub, inv

        if sub.status == S.PENDING_PAYMENT:
            # Not paid yet: replace the unpaid signup invoice with one for the new plan.
            if sub.plan_id == plan.id:
                raise BillingError(409, "This plan is already waiting for payment")
            await self._void_open(sub)
            sub.status = S.CANCELED
            return await self.choose_plan(tenant_id, plan_id)

        current = get_plan(sub.plan_id)
        if current is None:
            raise BillingError(409, "Current plan is no longer offered; contact support")
        if current.id == plan.id:
            if sub.scheduled_plan_id:
                sub.scheduled_plan_id = None  # Undo a pending downgrade.
                return sub, None
            raise BillingError(409, "You are already on this plan")

        if plan.monthly_price_paise < current.monthly_price_paise:
            sub.scheduled_plan_id = plan.id
            return sub, None

        # Upgrade now, pro rata for the rest of the period.
        total = (sub.current_period_end - sub.current_period_start).total_seconds()
        left = max(0.0, (sub.current_period_end - now).total_seconds())
        fraction = left / total if total > 0 else 0.0
        diff = int(round((plan.monthly_price_paise - current.monthly_price_paise) * fraction))
        setup_diff = max(0, plan.setup_fee_paise - (sub.setup_fee_paid_paise or 0))
        lines = [
            {**_line(f"Upgrade {current.name} to {plan.name}, {round(fraction * 100)}% of the period left", 1, diff),
             "kind": "plan"},
            {**_line(f"{plan.name} setup, balance over setup already paid", 1, setup_diff), "kind": "setup"},
        ]
        sub.plan_id, sub.scheduled_plan_id = plan.id, None
        inv = await self._issue_invoice(sub, "upgrade", lines, period=(now, sub.current_period_end))
        return sub, inv

    async def _void_open(self, sub: Subscription) -> None:
        rows = await self.session.execute(
            select(Invoice).where(Invoice.subscription_id == sub.id, Invoice.status == InvoiceStatus.OPEN)
        )
        for inv in rows.scalars().all():
            inv.status = InvoiceStatus.VOID

    async def cancel(self, tenant_id: str) -> Subscription:
        sub = await self.subscription(tenant_id, lock=True)
        if sub is None or sub.status == S.CANCELED:
            raise BillingError(404, "No active subscription")
        if sub.status == S.PENDING_PAYMENT:
            # Nothing was paid: cancel at once and void the bill.
            await self._void_open(sub)
            sub.status, sub.canceled_at = S.CANCELED, utcnow_naive()
            return sub
        sub.cancel_at_period_end = True
        sub.scheduled_plan_id = None
        return sub

    async def resume(self, tenant_id: str) -> Subscription:
        sub = await self.subscription(tenant_id, lock=True)
        if sub is None or sub.status == S.CANCELED or not sub.cancel_at_period_end:
            raise BillingError(409, "Nothing to resume")
        sub.cancel_at_period_end = False
        return sub

    async def admin_activate(self, tenant_id: str, plan_id: str, *, mark_paid: bool, waive_setup_fee: bool) -> tuple[Subscription, Invoice | None]:
        """Sales sold a plan offline (bank transfer, cheque): set it up directly."""
        plan = get_plan(plan_id)
        if plan is None:
            raise BillingError(404, "Unknown plan")
        sub = await self.subscription(tenant_id, lock=True)
        if sub is not None and sub.status not in (S.CANCELED, S.PENDING_PAYMENT):
            sub, inv = await self.choose_plan(tenant_id, plan_id)
        else:
            if sub is not None:
                sub.status = S.CANCELED
            if waive_setup_fee and sub is not None:
                sub.setup_fee_paid_paise = max(sub.setup_fee_paid_paise or 0, plan.setup_fee_paise)
            sub, inv = await self.choose_plan(tenant_id, plan_id)
            if waive_setup_fee and inv is not None:
                inv.lines = [ln for ln in inv.lines if ln.get("kind") != "setup"]
                inv.subtotal_paise = sum(ln["amount_paise"] for ln in inv.lines)
                inv.gst_paise = int(round(inv.subtotal_paise * GST_PERCENT / 100))
                inv.total_paise = inv.subtotal_paise + inv.gst_paise
                sub.setup_fee_paid_paise = max(sub.setup_fee_paid_paise or 0, plan.setup_fee_paise)
        sub.provider = "manual"
        if mark_paid and inv is not None:
            await self.mark_paid(inv, provider_ref="manual")
        return sub, inv

    # -- usage
    async def record_minutes(self, tenant_id: str, duration_seconds: int) -> None:
        minutes = billable_minutes(duration_seconds)
        if minutes <= 0:
            return
        sub = await self.subscription(tenant_id, lock=True)
        if sub is None or sub.status == S.CANCELED:
            return
        sub.period_minutes_used = (sub.period_minutes_used or 0) + minutes

    # -- renewal
    async def renew_due(self, *, limit: int = 200) -> dict[str, int]:
        now = utcnow_naive()
        rows = await self.session.execute(
            select(Subscription.id)
            .where(Subscription.status.in_([S.ACTIVE, S.PAST_DUE]), Subscription.current_period_end <= now)
            .limit(limit)
        )
        renewed = canceled = 0
        for sid in rows.scalars().all():
            sub = await self.session.get(Subscription, sid, with_for_update=True)
            if sub is None or sub.current_period_end > now:
                continue
            plan = get_plan(sub.plan_id)
            if plan is None:
                continue
            start, end = sub.current_period_start, sub.current_period_end
            usage = usage_summary(sub, plan)
            overage_line = {
                **_line(f"Extra minutes beyond {usage['included_minutes']:,} "
                        f"({start:%d %b} to {end:%d %b %Y})", usage["overage_minutes"],
                        plan.overage_paise_per_minute),
                "kind": "overage",
            }
            if sub.cancel_at_period_end:
                await self._issue_invoice(sub, "final", [overage_line], period=(start, end))
                sub.status, sub.canceled_at = S.CANCELED, now
                canceled += 1
                continue
            unused = max(0, usage["included_minutes"] - usage["minutes_used"])
            if sub.scheduled_plan_id and get_plan(sub.scheduled_plan_id):
                sub.plan_id, sub.scheduled_plan_id = sub.scheduled_plan_id, None
                plan = get_plan(sub.plan_id)
                assert plan is not None
            new_end = add_month(end)
            sub.carried_minutes = min(unused, plan.included_minutes) if settings.billing_rollover_minutes else 0
            sub.current_period_start, sub.current_period_end = end, new_end
            sub.period_minutes_used = 0
            inv = await self._issue_invoice(
                sub, "renewal",
                [overage_line, {**_line(f"{plan.name} plan ({plan.included_minutes:,} minutes), "
                                        f"{end:%d %b} to {new_end:%d %b %Y}", 1, plan.monthly_price_paise),
                                "kind": "plan"}],
                period=(end, new_end),
            )
            if inv is not None and sub.status != S.PAST_DUE:
                sub.status, sub.past_due_since = S.PAST_DUE, now
            renewed += 1
        return {"renewed": renewed, "canceled": canceled}
