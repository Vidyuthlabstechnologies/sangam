/**
 * Subscriptions API client. Contract: docs/subscriptions-api.md.
 * Money is integer paise excluding GST, with a rupee display field.
 */
import { API_BASE, http } from "./api";

export interface Plan {
  id: string;
  name: string;
  monthly_price_paise: number;
  monthly_price_inr: number;
  setup_fee_paise: number;
  setup_fee_inr: number;
  included_minutes: number;
  overage_paise_per_minute: number;
  overage_inr_per_minute: number;
  max_agents: number;
  campaigns: boolean;
  features: string[];
}

export interface PlansResponse {
  currency: "INR" | string;
  gst_percent: number;
  prices_exclude_gst: boolean;
  rollover_unused_minutes: boolean;
  plans: Plan[];
}

export type SubscriptionStatus = "pending_payment" | "active" | "past_due" | "canceled";

export interface Subscription {
  id: string;
  plan_id: string;
  status: SubscriptionStatus;
  current_period_start: string;
  current_period_end: string;
  cancel_at_period_end: boolean;
  scheduled_plan_id: string | null;
  provider: string;
}

export interface Usage {
  minutes_used: number;
  included_minutes: number;
  minutes_remaining: number;
  overage_minutes: number;
  overage_paise: number;
  percent_used: number;
  period_start: string;
  period_end: string;
}

export interface Entitlements {
  can_call: boolean;
  max_agents: number;
  agents_used: number;
  campaigns: boolean;
  enforced: boolean;
}

export interface SubscriptionResponse {
  tenant_id: string;
  subscription: Subscription | null;
  plan: Plan | null;
  usage: Usage;
  entitlements: Entitlements;
  payments_enabled: boolean;
}

export interface InvoiceLine {
  description: string;
  quantity: number;
  unit_paise: number;
  amount_paise: number;
}

export interface Invoice {
  id: string;
  number: string;
  status: "open" | "paid" | "void";
  issued_at: string;
  paid_at: string | null;
  period_start: string | null;
  period_end: string | null;
  lines: InvoiceLine[];
  subtotal_paise: number;
  gst_paise: number;
  total_paise: number;
  total_inr: number;
  /** Printable invoice, `/billing/invoices/{id}/html?key=...`. Opens without a bearer token. */
  url?: string | null;
}

export interface Checkout {
  id: string;
  url: string;
  status: "open" | "paid";
}

export interface ChangePlanResponse {
  subscription: Subscription;
  invoice: Invoice | null;
  checkout: Checkout | null;
  /** Same as checkout.url, at top level. */
  checkout_url?: string | null;
}

export const billingKeys = {
  plans: ["billing", "plans"] as const,
  subscription: ["billing", "subscription"] as const,
  invoices: ["billing", "invoices"] as const,
};

export const billingApi = {
  plans: () => http.get<PlansResponse>("/billing/plans"),
  subscription: () => http.get<SubscriptionResponse>("/billing/subscription"),
  /** Choose (first time), upgrade (now) or downgrade (at period end). */
  choosePlan: (planId: string) => http.post<ChangePlanResponse>("/billing/subscription", { plan_id: planId }),
  cancel: () => http.post<ChangePlanResponse | SubscriptionResponse>("/billing/subscription/cancel"),
  resume: () => http.post<ChangePlanResponse | SubscriptionResponse>("/billing/subscription/resume"),
  /** A fresh checkout for the oldest open invoice. */
  pay: () => http.post<ChangePlanResponse>("/billing/subscription/pay"),
  invoices: () => http.get<Invoice[]>("/billing/invoices"),
  invoice: (id: string) => http.get<Invoice>(`/billing/invoices/${encodeURIComponent(id)}`),
};

/** Full address of an invoice's printable page (keyed link, no bearer token needed). */
export function invoiceHref(invoice: Invoice): string | null {
  if (!invoice.url) return null;
  return /^https?:\/\//.test(invoice.url) ? invoice.url : `${API_BASE}${invoice.url}`;
}

/** Sends the browser to the payment provider (same tab, per the contract). */
export function goToCheckout(res: Pick<ChangePlanResponse, "checkout" | "checkout_url"> | null | undefined): boolean {
  const checkout = res?.checkout;
  if (checkout?.status === "paid") return false;
  const url = checkout?.url || res?.checkout_url;
  if (url) {
    window.location.assign(url);
    return true;
  }
  return false;
}

// --------------------------------------------------------------------------- plan picked on the landing page

const PENDING_PLAN_KEY = "sangam.pendingPlan";
const PLAN_ID = /^[a-z0-9_-]{1,40}$/i;

/** Valid plan id from a query string value, or null. */
export function cleanPlanId(value: string | null | undefined): string | null {
  return value && PLAN_ID.test(value) ? value : null;
}

export const pendingPlan = {
  remember(planId: string | null | undefined) {
    const id = cleanPlanId(planId);
    if (id) localStorage.setItem(PENDING_PLAN_KEY, id);
  },
  get(): string | null {
    try {
      return cleanPlanId(localStorage.getItem(PENDING_PLAN_KEY));
    } catch {
      return null;
    }
  },
  clear() {
    localStorage.removeItem(PENDING_PLAN_KEY);
  },
};

/** Where to go after sign-in: the billing page with the chosen plan, if one was picked. */
export function afterSignInPath(fallback: string): string {
  const id = pendingPlan.get();
  return id ? `/billing?plan=${encodeURIComponent(id)}` : fallback;
}
