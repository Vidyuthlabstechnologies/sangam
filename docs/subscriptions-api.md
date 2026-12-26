# Subscriptions API (shared by web and Android)

All routes are under the API base (`https://<backend>/api/v1`) and need a
Firebase ID token in `Authorization: Bearer <token>`, except `GET /billing/plans`.
Money is always integer paise, excluding GST, plus a rupee display field.
A business is a tenant. Every route takes an optional `tenant_id` query
parameter; without it the caller's own business is used (same rule as the rest
of the API, `resolve_tenant`).

## Plans

`GET /billing/plans` (public)

```json
{
  "currency": "INR",
  "gst_percent": 18,
  "prices_exclude_gst": true,
  "rollover_unused_minutes": false,
  "plans": [
    {
      "id": "starter", "name": "Starter",
      "monthly_price_paise": 799900, "monthly_price_inr": 7999,
      "setup_fee_paise": 999900, "setup_fee_inr": 9999,
      "included_minutes": 600,
      "overage_paise_per_minute": 1500, "overage_inr_per_minute": 15,
      "max_agents": 1, "campaigns": false,
      "features": ["600 call minutes a month", "..."]
    }
  ]
}
```

Plans today: `starter` (Rs 7,999, 600 min, Rs 15 extra, setup Rs 9,999),
`growth` (Rs 19,999, 1,700 min, Rs 13, setup Rs 19,999), `business`
(Rs 49,999, 4,500 min, Rs 12, setup Rs 39,999). Agent counts, campaign access
and rollover are settings (`app/core/plans.py`, env overrides) and may change.

## Current subscription and usage

`GET /billing/subscription`

```json
{
  "tenant_id": "…",
  "subscription": null | {
    "id": "uuid", "plan_id": "growth",
    "status": "pending_payment | active | past_due | canceled",
    "current_period_start": "2026-12-26T00:00:00Z",
    "current_period_end": "2027-01-26T00:00:00Z",
    "cancel_at_period_end": false,
    "scheduled_plan_id": null,
    "provider": "test"
  },
  "plan": { …same shape as a plan above… } | null,
  "usage": {
    "minutes_used": 312, "included_minutes": 1700,
    "minutes_remaining": 1388, "overage_minutes": 0,
    "overage_paise": 0, "percent_used": 18.4,
    "period_start": "…", "period_end": "…"
  },
  "entitlements": {
    "can_call": true, "max_agents": 3, "agents_used": 1,
    "campaigns": true, "enforced": false
  },
  "payments_enabled": true
}
```

Minutes are counted per call, rounded up to the full minute.
`entitlements.enforced` is false until the owner turns enforcement on; until
then limits are shown but not applied.

## Choose, upgrade or downgrade a plan

`POST /billing/subscription` body `{"plan_id": "growth"}`

- No subscription yet: creates one in `pending_payment` with an invoice for the
  setup fee plus the first month, and returns a checkout.
- Upgrade: switches now. Invoice = price difference for the days left in the
  period plus the setup fee difference.
- Downgrade: takes effect at the end of the period (`scheduled_plan_id`), no
  invoice.

Response:

```json
{
  "subscription": { … },
  "invoice": { … } | null,
  "checkout": null | {"id": "…", "url": "https://…", "status": "open | paid"}
}
```

Open `checkout.url` in a browser (web: same tab; Android: Custom Tab). The
provider brings the user back to `/billing?checkout=<id>`. Then reload
`GET /billing/subscription`. When the provider is the test provider the URL is
a Sangam page with a "Pay (test)" button; it is refused in production.

`409` when the plan is already the current one, `404` for an unknown plan,
`503 {"detail": "Online payments are not set up yet"}` when no provider is set
in production (sales can still activate a plan from the admin route).

## Cancel and resume

- `POST /billing/subscription/cancel` stops renewal at the period end
  (`cancel_at_period_end: true`). Minutes stay usable until then.
- `POST /billing/subscription/resume` undoes that before the period ends.
- `POST /billing/subscription/pay` returns a fresh checkout for the oldest open
  invoice (used for `pending_payment` and `past_due`).

## Invoices

- `GET /billing/invoices` newest first:
  `[{"id","number":"SGM-2026-000012","status":"open|paid|void","issued_at","paid_at","period_start","period_end","lines":[{"description","quantity","unit_paise","amount_paise"}],"subtotal_paise","gst_paise","total_paise","total_inr"}]`
- `GET /billing/invoices/{id}` one invoice.
- `GET /billing/invoices/{id}/html` printable invoice (save as PDF from the browser).

## Admin and system

- `POST /billing/admin/subscriptions` (admin) `{"tenant_id","plan_id","mark_paid":true,"waive_setup_fee":false}`
  activates a plan sold offline.
- `POST /billing/renew` (Cloud Scheduler, `X-Scheduler-Secret`) closes ended
  periods: invoices last period's extra minutes plus the next month, applies
  scheduled downgrades and cancellations.
- `POST /billing/webhook/{provider}` payment provider callback (signature checked
  by the provider adapter).

## Payment provider

`app/core/billing/providers.py` defines `PaymentProvider` (`create_checkout`,
`parse_webhook`, `name`). `BILLING_PROVIDER=test` (default outside production)
uses `TestProvider`. A real provider (Razorpay, Cashfree, Stripe, ...) is one new
class and one env var; nothing else changes.
