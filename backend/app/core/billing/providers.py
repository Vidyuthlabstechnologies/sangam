"""Payment providers behind one small interface.

No payment company is chosen yet. Everything outside this file talks to
``PaymentProvider`` only, so adding Razorpay, Cashfree or Stripe later is one
new class here plus ``BILLING_PROVIDER=<name>`` and its keys; nothing else
changes.

A provider does three things:
  * ``create_checkout``: make a hosted payment page for one invoice amount and
    return its URL. The apps open that URL; no payment SDK runs in the APK.
  * ``parse_webhook``: verify the provider's signature on a callback and say
    which checkout was paid (or failed). Unverified callbacks raise.
  * ``name``: stored on rows so a later provider switch keeps old rows readable.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional, Protocol

from app.config import settings


class WebhookRejected(Exception):
    pass


@dataclass
class CheckoutRequest:
    checkout_id: str
    invoice_number: str
    amount_paise: int
    description: str
    tenant_id: str
    return_url: str


@dataclass
class CheckoutSession:
    provider_ref: str
    url: str


@dataclass
class PaymentEvent:
    checkout_id: str
    paid: bool
    provider_ref: str | None = None


class PaymentProvider(Protocol):
    name: str

    def create_checkout(self, req: CheckoutRequest, *, api_base: str) -> CheckoutSession: ...

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> PaymentEvent: ...


class TestProvider:
    """Pretend payments for development and staging. Never moves money.

    Checkout is a Sangam page with a "Pay (test)" button. It is refused in
    production (see ``get_provider``), so a stray config cannot make real
    customers "pay" for nothing.
    """

    name = "test"

    def create_checkout(self, req: CheckoutRequest, *, api_base: str) -> CheckoutSession:
        return CheckoutSession(
            provider_ref=f"test_{req.checkout_id}",
            url=f"{api_base.rstrip('/')}/billing/test-checkout/{req.checkout_id}",
        )

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> PaymentEvent:
        # The test provider confirms through its own page, not a webhook.
        raise WebhookRejected("The test provider has no webhook")


def _is_production() -> bool:
    return settings.environment.strip().lower() == "production"


def provider_name() -> str | None:
    name = (settings.billing_provider or "").strip().lower()
    if not name:
        return None if _is_production() else "test"
    if name == "test" and _is_production():
        return None
    return name


def get_provider() -> PaymentProvider | None:
    """The configured provider, or None when online payment is not set up."""
    name = provider_name()
    if name == "test":
        return TestProvider()
    # Real providers are added here, e.g. ``if name == "razorpay": return RazorpayProvider()``.
    return None
