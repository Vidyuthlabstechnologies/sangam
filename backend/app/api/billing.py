"""Subscription routes shared by the web app and the Android app.

Contract: docs/subscriptions-api.md. Rules: app/core/billing/service.py.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_actor
from app.api.onboarding import resolve_tenant
from app.config import settings
from app.core.access import is_admin
from app.core.billing.providers import WebhookRejected, get_provider, provider_name
from app.core.billing.service import (
    BillingError,
    BillingService,
    serialize_checkout,
    serialize_invoice,
    serialize_subscription,
    usage_summary,
)
from app.core.plans import catalog, get_plan
from app.db.session import get_session
from app.models.actor import Actor
from app.models.billing import Checkout, Invoice

router = APIRouter(prefix="/billing", tags=["billing"])
logger = logging.getLogger("sangam.billing")


class PlanIn(BaseModel):
    plan_id: str = Field(..., min_length=1, max_length=32)
    tenant_id: str | None = None


class AdminActivateIn(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=100)
    plan_id: str = Field(..., min_length=1, max_length=32)
    mark_paid: bool = True
    waive_setup_fee: bool = False


def _api_base(request: Request) -> str:
    base = (settings.public_base_url or "").strip().rstrip("/")
    return base or str(request.base_url).rstrip("/")


def _invoice_key(invoice_id: uuid.UUID) -> str:
    return hmac.new(settings.jwt_secret.encode(), f"invoice:{invoice_id}".encode(), hashlib.sha256).hexdigest()[:32]


def _invoice_out(inv: Invoice) -> dict[str, Any]:
    out = serialize_invoice(inv)
    out["url"] = f"{out['url']}?key={_invoice_key(inv.id)}"
    return out


def _raise(e: BillingError):
    raise HTTPException(status_code=e.status, detail=e.detail)


async def _state(svc: BillingService, tid: str) -> dict[str, Any]:
    sub = await svc.subscription(tid)
    plan = get_plan(sub.plan_id) if sub else None
    usage = usage_summary(sub, plan) if sub and plan else None
    body: dict[str, Any] = {
        "tenant_id": tid,
        "subscription": serialize_subscription(sub) if sub else None,
        "plan": plan.to_public() if plan else None,
        "usage": usage,
        "entitlements": await svc.entitlements(tid),
        "payments_enabled": svc.provider is not None,
        # Flat fields the Android contract reads.
        "plan_id": sub.plan_id if sub else None,
        "plan_name": plan.name if plan else None,
        "status": (sub.status if sub else "none"),
        "renews_at": (serialize_subscription(sub)["current_period_end"]
                      if sub and not sub.cancel_at_period_end else None),
        "trial_ends_at": None,
        "minutes_used": usage["minutes_used"] if usage else 0,
        "minutes_included": usage["included_minutes"] if usage else 0,
        "manage_url": f"{settings.web_app_url.rstrip('/')}/billing",
    }
    return body


async def _change_response(svc: BillingService, request: Request, sub, inv) -> dict[str, Any]:
    checkout = None
    if inv is not None and svc.provider is not None:
        checkout = serialize_checkout(await svc.checkout_for(inv, api_base=_api_base(request)))
    return {
        "subscription": serialize_subscription(sub),
        "invoice": _invoice_out(inv) if inv else None,
        "checkout": checkout,
        "checkout_url": checkout["url"] if checkout else None,
    }


# ------------------------------------------------------------------ public
@router.get("/plans")
async def list_plans():
    return catalog()


# ------------------------------------------------------------------ signed in
@router.get("/subscription")
async def get_subscription(
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, tenant_id)
    return await _state(BillingService(session), tid)


@router.post("/subscription")
async def choose_plan(
    body: PlanIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, body.tenant_id)
    svc = BillingService(session)
    if svc.provider is None:
        # Only a downgrade (no bill) can go ahead without a payment provider.
        current = await svc.subscription(tid)
        cur_plan = get_plan(current.plan_id) if current and current.status in ("active", "past_due") else None
        new_plan = get_plan(body.plan_id)
        if not (cur_plan and new_plan and new_plan.monthly_price_paise < cur_plan.monthly_price_paise):
            raise HTTPException(status_code=503, detail="Online payments are not set up yet")
    try:
        sub, inv = await svc.choose_plan(tid, body.plan_id)
        out = await _change_response(svc, request, sub, inv)
    except BillingError as e:
        # No rollback: nothing is committed, and a rollback would expire the
        # signed-in actor loaded in this session.
        _raise(e)
    await session.commit()
    return out


@router.post("/checkout")
async def checkout_alias(
    body: PlanIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    """Android name for choosing a plan: returns ``checkout_url`` to open in the browser."""
    return await choose_plan(body, request, session, actor)


@router.post("/subscription/pay")
async def pay_open_invoice(
    request: Request,
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, tenant_id)
    svc = BillingService(session)
    inv = await svc.oldest_open_invoice(tid)
    if inv is None:
        raise HTTPException(status_code=404, detail="Nothing to pay")
    try:
        c = await svc.checkout_for(inv, api_base=_api_base(request))
    except BillingError as e:
        _raise(e)
    await session.commit()
    out = serialize_checkout(c)
    return {"invoice": _invoice_out(inv), "checkout": out, "checkout_url": out["url"]}


@router.post("/subscription/cancel")
@router.post("/cancel", include_in_schema=False)
async def cancel_subscription(
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, tenant_id)
    svc = BillingService(session)
    try:
        await svc.cancel(tid)
    except BillingError as e:
        _raise(e)
    await session.commit()
    return await _state(svc, tid)


@router.post("/subscription/resume")
async def resume_subscription(
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, tenant_id)
    svc = BillingService(session)
    try:
        await svc.resume(tid)
    except BillingError as e:
        _raise(e)
    await session.commit()
    return await _state(svc, tid)


@router.get("/invoices")
async def list_invoices(
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, tenant_id)
    return [_invoice_out(i) for i in await BillingService(session).invoices(tid)]


@router.get("/invoices/{invoice_id}")
async def get_invoice(
    invoice_id: uuid.UUID,
    tenant_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    tid = await resolve_tenant(session, actor, tenant_id)
    inv = await BillingService(session).invoice(tid, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return _invoice_out(inv)


def _rs(paise: int) -> str:
    """Rupees with Indian digit grouping: Rs 1,23,456.00."""
    digits, frac = str(paise // 100), paise % 100
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return f"Rs {','.join([*groups, tail])}.{frac:02d}"


@router.get("/invoices/{invoice_id}/html", response_class=HTMLResponse)
async def invoice_html(
    invoice_id: uuid.UUID,
    key: str = Query(..., min_length=8, max_length=64),
    session: AsyncSession = Depends(get_session),
):
    """Printable invoice. The link carries its own key so a browser tab opened from the app can show it."""
    if not hmac.compare_digest(key, _invoice_key(invoice_id)):
        raise HTTPException(status_code=404, detail="Invoice not found")
    inv = await session.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    e = html.escape
    rows = "".join(
        f"<tr><td>{e(str(ln['description']))}</td><td class=r>{ln['quantity']}</td>"
        f"<td class=r>{_rs(ln['unit_paise'])}</td><td class=r>{_rs(ln['amount_paise'])}</td></tr>"
        for ln in inv.lines or []
    )
    seller = e(settings.billing_seller_name)
    seller_gstin = e(settings.billing_seller_gstin or "")
    seller_addr = e(settings.billing_seller_address or "")
    status = "PAID" if inv.status == "paid" else ("VOID" if inv.status == "void" else "DUE")
    page = f"""<!doctype html><html><head><meta charset=utf-8><title>Invoice {e(inv.number)}</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>body{{font-family:system-ui,sans-serif;color:#1f2937;max-width:780px;margin:32px auto;padding:0 16px}}
h1{{font-size:22px;margin:0}}table{{width:100%;border-collapse:collapse;margin-top:24px}}
td,th{{padding:8px;border-bottom:1px solid #e5e7eb;text-align:left;font-size:14px}}.r{{text-align:right}}
.muted{{color:#6b7280;font-size:13px}}.tag{{display:inline-block;padding:2px 8px;border-radius:6px;background:#fef3c7;font-weight:600;font-size:12px}}
@media print{{button{{display:none}}}}</style></head><body>
<div style="display:flex;justify-content:space-between;align-items:flex-start">
<div><h1>Tax invoice</h1><div class=muted>{e(inv.number)} &middot; issued {inv.issued_at:%d %b %Y}</div></div>
<span class=tag>{status}</span></div>
<p><b>{seller}</b><br><span class=muted>{seller_addr}{'<br>GSTIN ' + seller_gstin if seller_gstin else ''}</span></p>
<p>Billed to: <b>{e(inv.buyer_name or inv.tenant_id)}</b>{'<br><span class=muted>GSTIN ' + e(inv.buyer_gstin) + '</span>' if inv.buyer_gstin else ''}</p>
<table><tr><th>Item</th><th class=r>Qty</th><th class=r>Rate</th><th class=r>Amount</th></tr>{rows}
<tr><td colspan=3 class=r>Subtotal</td><td class=r>{_rs(inv.subtotal_paise)}</td></tr>
<tr><td colspan=3 class=r>GST 18%</td><td class=r>{_rs(inv.gst_paise)}</td></tr>
<tr><td colspan=3 class=r><b>Total</b></td><td class=r><b>{_rs(inv.total_paise)}</b></td></tr></table>
<p class=muted>Sangam: Deploy Autonomous Voice Agents in Seconds</p>
<button onclick="window.print()">Print or save as PDF</button></body></html>"""
    return HTMLResponse(page)


# ------------------------------------------------------------------ test provider pages
def _test_checkout_allowed() -> None:
    if provider_name() != "test":
        raise HTTPException(status_code=404, detail="Not Found")


@router.get("/test-checkout/{checkout_id}", response_class=HTMLResponse, include_in_schema=False)
async def test_checkout_page(checkout_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    _test_checkout_allowed()
    c = await session.get(Checkout, checkout_id)
    if c is None:
        raise HTTPException(status_code=404, detail="Checkout not found")
    amount = _rs(c.amount_paise)
    return HTMLResponse(f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Test payment</title>
<style>body{{font-family:system-ui,sans-serif;max-width:420px;margin:60px auto;padding:0 16px;color:#1f2937}}
button{{width:100%;padding:12px;border:0;border-radius:8px;font-size:16px;margin-top:10px;cursor:pointer}}
.pay{{background:#d97706;color:#fff}}.fail{{background:#f3f4f6}}</style></head><body>
<h2>Test payment</h2><p>This is the Sangam test provider. No money moves.</p>
<p style="font-size:28px;font-weight:700">{amount}</p><p>Status: {html.escape(c.status)}</p>
<form method=post action="{checkout_id}/complete"><input type=hidden name=result value=paid>
<button class=pay>Pay (test)</button></form>
<form method=post action="{checkout_id}/complete"><input type=hidden name=result value=failed>
<button class=fail>Simulate a failed payment</button></form></body></html>""")


@router.post("/test-checkout/{checkout_id}/complete", include_in_schema=False)
async def test_checkout_complete(checkout_id: uuid.UUID, request: Request, session: AsyncSession = Depends(get_session)):
    _test_checkout_allowed()
    form = await request.body()
    paid = b"result=failed" not in form
    try:
        await BillingService(session).complete_checkout(checkout_id, paid=paid)
    except BillingError as e:
        _raise(e)
    await session.commit()
    target = f"{settings.web_app_url.rstrip('/')}/billing?checkout={checkout_id}"
    if not paid:
        target += "&failed=1"
    return RedirectResponse(target, status_code=303)


# ------------------------------------------------------------------ provider + system
@router.post("/webhook/{provider}", include_in_schema=False)
async def provider_webhook(provider: str, request: Request, session: AsyncSession = Depends(get_session)):
    prov = get_provider()
    if prov is None or prov.name != provider:
        raise HTTPException(status_code=404, detail="Not Found")
    body = await request.body()
    try:
        event = prov.parse_webhook({k.lower(): v for k, v in request.headers.items()}, body)
    except WebhookRejected:
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        await BillingService(session, prov).complete_checkout(
            uuid.UUID(event.checkout_id), paid=event.paid, provider_ref=event.provider_ref
        )
    except (BillingError, ValueError):
        logger.warning("Webhook for unknown checkout %s", event.checkout_id)
        return {"ok": True}
    await session.commit()
    return {"ok": True}


def _check_scheduler_secret(given: str | None) -> None:
    expected = (settings.billing_renew_secret or settings.campaign_tick_secret or "").strip()
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid scheduler secret")


@router.post("/renew", include_in_schema=False)
async def renew(x_scheduler_secret: str | None = Header(default=None), session: AsyncSession = Depends(get_session)):
    _check_scheduler_secret(x_scheduler_secret)
    result = await BillingService(session).renew_due()
    await session.commit()
    return result


@router.post("/admin/subscriptions")
async def admin_activate(
    body: AdminActivateIn,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(get_current_actor),
):
    if not is_admin(actor):
        raise HTTPException(status_code=403, detail="Admins only")
    svc = BillingService(session)
    try:
        sub, inv = await svc.admin_activate(
            body.tenant_id.strip().lower(), body.plan_id,
            mark_paid=body.mark_paid, waive_setup_fee=body.waive_setup_fee,
        )
    except BillingError as e:
        # No rollback: nothing is committed, and a rollback would expire the
        # signed-in actor loaded in this session.
        _raise(e)
    await session.commit()
    return {"subscription": serialize_subscription(sub), "invoice": _invoice_out(inv) if inv else None}


# ------------------------------------------------------------------ enforcement helper
async def require_can_call(session: AsyncSession, tenant_id: str, *, campaign: bool = False) -> None:
    """Block a call or campaign only when BILLING_ENFORCE is on. Off by default."""
    if not settings.billing_enforce:
        return
    ent = await BillingService(session, provider=None).entitlements(tenant_id)
    if not ent["can_call"]:
        raise HTTPException(status_code=402, detail=ent["reason"] or "No active plan")
    if campaign and not ent["campaigns"]:
        raise HTTPException(status_code=402, detail="Campaigns need the Growth plan or higher")
