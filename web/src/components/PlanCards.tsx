import { Check } from "lucide-react";
import type { Plan } from "../lib/billingApi";
import { formatINR, formatNumber } from "../lib/format";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";

/** Plan tiles shared by the public pricing table and the billing page. */
export function PlanCards({
  plans,
  gstPercent,
  currentPlanId,
  scheduledPlanId,
  highlightId = "growth",
  selectedId,
  renderAction,
}: {
  plans: Plan[];
  gstPercent: number;
  currentPlanId?: string | null;
  scheduledPlanId?: string | null;
  /** Shown as "Most popular" when no plan is current. */
  highlightId?: string;
  /** The plan the visitor picked before signing up; highlighted over the default. */
  selectedId?: string | null;
  renderAction: (plan: Plan) => React.ReactNode;
}) {
  return (
    <div className={cn("grid gap-4", plans.length >= 3 ? "md:grid-cols-3" : "md:grid-cols-2")}>
      {plans.map((plan) => {
        const current = plan.id === currentPlanId;
        const picked = !current && plan.id === selectedId;
        const featured = current || picked || (!currentPlanId && !selectedId && plan.id === highlightId);
        return (
          <div
            key={plan.id}
            className={cn(
              "relative flex flex-col rounded-2xl border bg-white p-6 shadow-sm",
              featured && "border-sangam-400 ring-2 ring-sangam-200",
            )}
          >
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-lg font-semibold text-slate-900">{plan.name}</h3>
              {current ? (
                <Badge tone="brand">Current plan</Badge>
              ) : picked ? (
                <Badge tone="brand">Your choice</Badge>
              ) : plan.id === scheduledPlanId ? (
                <Badge tone="amber">Starts next period</Badge>
              ) : featured ? (
                <Badge tone="brand">Most popular</Badge>
              ) : null}
            </div>
            <div className="mt-4 flex items-baseline gap-1">
              <span className="text-3xl font-bold tracking-tight text-slate-900">{formatINR(plan.monthly_price_inr)}</span>
              <span className="text-sm text-muted-foreground">/ month</span>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              + {gstPercent}% GST. One-time setup fee {formatINR(plan.setup_fee_inr)} + GST.
            </p>
            <ul className="mt-5 space-y-2.5 text-sm text-slate-700">
              <li className="flex gap-2">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-sangam-600" />
                {formatNumber(plan.included_minutes)} call minutes a month
              </li>
              <li className="flex gap-2">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-sangam-600" />
                Extra minutes at {formatINR(plan.overage_inr_per_minute)} / min
              </li>
              <li className="flex gap-2">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-sangam-600" />
                {plan.max_agents === 1 ? "1 voice agent" : `Up to ${plan.max_agents} voice agents`}
              </li>
              <li className="flex gap-2">
                <Check className={cn("mt-0.5 h-4 w-4 shrink-0", plan.campaigns ? "text-sangam-600" : "text-slate-300")} />
                <span className={cn(!plan.campaigns && "text-slate-400 line-through")}>Bulk calling campaigns</span>
              </li>
              {plan.features
                .filter((f) => !/call minutes a month/i.test(f))
                .map((f) => (
                  <li key={f} className="flex gap-2">
                    <Check className="mt-0.5 h-4 w-4 shrink-0 text-sangam-600" />
                    {f}
                  </li>
                ))}
            </ul>
            <div className="mt-auto pt-6">{renderAction(plan)}</div>
          </div>
        );
      })}
    </div>
  );
}
