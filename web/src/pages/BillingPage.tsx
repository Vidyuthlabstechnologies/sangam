import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CreditCard, FileText, RotateCcw } from "lucide-react";
import { PlanCards } from "../components/PlanCards";
import { ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge, statusTone } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Dialog, DialogContent } from "../components/ui/dialog";
import { Progress } from "../components/ui/progress";
import { isApiError } from "../lib/api";
import {
  billingApi,
  billingKeys,
  cleanPlanId,
  goToCheckout,
  invoiceHref,
  pendingPlan,
  type Plan,
  type SubscriptionResponse,
} from "../lib/billingApi";
import { formatDate, formatINR, formatNumber, formatPaise, titleCase } from "../lib/format";

const STATUS_LABEL: Record<string, string> = {
  pending_payment: "Awaiting payment",
  active: "Active",
  past_due: "Payment overdue",
  canceled: "Canceled",
};

function planChangeError(err: unknown): string {
  if (isApiError(err, 409)) return "That is already your current plan.";
  if (isApiError(err, 404)) return "That plan is no longer available. Refresh the page to see current plans.";
  if (isApiError(err, 503)) return "Online payments are not set up yet. Contact Sangam and we will activate your plan.";
  return err instanceof Error ? err.message : "Something went wrong.";
}

function UsageCard({ data, plans }: { data: SubscriptionResponse; plans: Plan[] }) {
  const { usage, plan, entitlements } = data;
  const overageRate = plan?.overage_paise_per_minute ?? 0;
  const overagePaise = usage.overage_paise || usage.overage_minutes * overageRate;
  const scheduled = data.subscription?.scheduled_plan_id ? plans.find((p) => p.id === data.subscription?.scheduled_plan_id) : null;

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Usage this period</CardTitle>
          {data.subscription && <Badge tone={statusTone(data.subscription.status)}>{STATUS_LABEL[data.subscription.status] ?? titleCase(data.subscription.status)}</Badge>}
        </div>
        <CardDescription>
          {formatDate(usage.period_start)} to {formatDate(usage.period_end)}. Minutes are counted per call, rounded up to the full minute.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-3xl font-bold tracking-tight text-slate-900">{formatNumber(usage.minutes_used)}</span>
          <span className="text-sm text-muted-foreground">of {formatNumber(usage.included_minutes)} minutes</span>
        </div>
        <Progress className="mt-4" value={usage.percent_used} tone={usage.overage_minutes > 0 ? "red" : "brand"} />
        <div className="mt-4 grid gap-3 text-sm sm:grid-cols-3">
          <div className="rounded-xl bg-slate-50 p-3">
            <p className="text-muted-foreground">Remaining</p>
            <p className="font-semibold text-slate-900">{formatNumber(usage.minutes_remaining)} min</p>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <p className="text-muted-foreground">Extra minutes</p>
            <p className="font-semibold text-slate-900">{formatNumber(usage.overage_minutes)} min</p>
          </div>
          <div className="rounded-xl bg-slate-50 p-3">
            <p className="text-muted-foreground">Estimated extra charge</p>
            <p className="font-semibold text-slate-900">{formatPaise(overagePaise)} + GST</p>
          </div>
        </div>
        {plan && (
          <p className="mt-3 text-xs text-muted-foreground">
            Extra minutes on {plan.name} cost {formatINR(plan.overage_inr_per_minute)} a minute and are billed on your next invoice.
            {entitlements && ` Agents: ${entitlements.agents_used} of ${entitlements.max_agents} used.`}
          </p>
        )}
        {scheduled && (
          <p className="mt-2 text-sm text-slate-700">
            You move to the <span className="font-semibold">{scheduled.name}</span> plan on {formatDate(data.subscription?.current_period_end)}.
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function InvoicesCard() {
  const invoices = useQuery({ queryKey: billingKeys.invoices, queryFn: billingApi.invoices });

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle>Invoices</CardTitle>
        <CardDescription>GST invoices for your plan. Open one to print or save it as PDF.</CardDescription>
      </CardHeader>
      <CardContent>
        {invoices.isLoading ? (
          <LoadingState className="py-6" />
        ) : invoices.isError ? (
          <ErrorState error={invoices.error} onRetry={() => invoices.refetch()} className="py-6" />
        ) : !invoices.data?.length ? (
          <p className="text-sm text-muted-foreground">No invoices yet.</p>
        ) : (
          <div className="-mx-5 overflow-x-auto sm:mx-0">
            <table className="w-full min-w-[520px] text-sm">
              <thead className="border-b text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-5 py-2 font-medium sm:px-2">Invoice</th>
                  <th className="px-2 py-2 font-medium">Date</th>
                  <th className="px-2 py-2 font-medium">Status</th>
                  <th className="px-2 py-2 text-right font-medium">Total (incl. GST)</th>
                  <th className="px-5 py-2 sm:px-2" />
                </tr>
              </thead>
              <tbody className="divide-y">
                {invoices.data.map((inv) => (
                  <tr key={inv.id}>
                    <td className="px-5 py-3 font-medium text-slate-900 sm:px-2">{inv.number}</td>
                    <td className="px-2 py-3 text-slate-700">{formatDate(inv.issued_at)}</td>
                    <td className="px-2 py-3">
                      <Badge tone={statusTone(inv.status)}>{titleCase(inv.status)}</Badge>
                    </td>
                    <td className="px-2 py-3 text-right text-slate-900">{formatPaise(inv.total_paise)}</td>
                    <td className="px-5 py-3 text-right sm:px-2">
                      {invoiceHref(inv) ? (
                        <a
                          href={invoiceHref(inv)!}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex h-9 items-center rounded-md px-3 text-sm font-semibold text-slate-700 hover:bg-slate-100"
                        >
                          <FileText className="mr-2 h-4 w-4" />
                          View
                        </a>
                      ) : (
                        <Button variant="ghost" size="sm" disabled>
                          <FileText className="mr-2 h-4 w-4" />
                          View
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

export function BillingPage() {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const checkoutId = params.get("checkout");
  const paymentFailed = params.get("failed") === "1";
  /** Plan picked on the landing page, carried through sign-up as ?plan=<id>. */
  const wantedPlan = cleanPlanId(params.get("plan"));
  const plans = useQuery({ queryKey: billingKeys.plans, queryFn: billingApi.plans, staleTime: 5 * 60_000 });
  const sub = useQuery({ queryKey: billingKeys.subscription, queryFn: billingApi.subscription });
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmPlan, setConfirmPlan] = useState<Plan | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error" | "info"; text: string } | null>(() =>
    paymentFailed ? { tone: "error", text: "Payment did not go through. You can try again whenever you are ready." } : null,
  );
  const [returning, setReturning] = useState(Boolean(checkoutId) && !paymentFailed);

  useEffect(() => {
    if (wantedPlan) pendingPlan.clear();
  }, [wantedPlan]);
  const polls = useRef(0);

  const refreshAll = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: billingKeys.subscription }),
      queryClient.invalidateQueries({ queryKey: billingKeys.invoices }),
    ]);

  // Back from the payment provider: refetch until the webhook has activated the plan.
  useEffect(() => {
    if (!checkoutId) return;
    if (params.get("failed") === "1") {
      void refreshAll();
      setParams((p) => {
        p.delete("checkout");
        p.delete("failed");
        return p;
      }, { replace: true });
      return;
    }
    setReturning(true);
    polls.current = 0;
    const timer = window.setInterval(async () => {
      polls.current += 1;
      await refreshAll();
      const status = queryClient.getQueryData<SubscriptionResponse>(billingKeys.subscription)?.subscription?.status;
      if (status === "active" || polls.current >= 6) {
        window.clearInterval(timer);
        setReturning(false);
        setParams((p) => {
          p.delete("checkout");
          return p;
        }, { replace: true });
      }
    }, 2500);
    void refreshAll();
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [checkoutId]);

  const choose = useMutation({
    mutationFn: (planId: string) => billingApi.choosePlan(planId),
    onSuccess: (res, planId) => {
      setConfirmPlan(null);
      if (goToCheckout(res)) return;
      const name = plans.data?.plans.find((p) => p.id === planId)?.name ?? planId;
      setNotice({
        tone: "success",
        text: res.subscription?.scheduled_plan_id === planId ? `Your plan changes to ${name} at the end of this period.` : `You are now on the ${name} plan.`,
      });
      void refreshAll();
    },
    onError: (err) => {
      setConfirmPlan(null);
      setNotice({ tone: "error", text: planChangeError(err) });
    },
  });

  const pay = useMutation({
    mutationFn: billingApi.pay,
    onSuccess: (res) => {
      if (!goToCheckout(res)) {
        setNotice({ tone: "success", text: "Nothing to pay right now." });
        void refreshAll();
      }
    },
    onError: (err) => setNotice({ tone: "error", text: planChangeError(err) }),
  });

  const cancel = useMutation({
    mutationFn: billingApi.cancel,
    onSuccess: () => {
      setConfirmCancel(false);
      setNotice({ tone: "info", text: "Your plan will not renew. Your minutes stay usable until the end of this period." });
      void refreshAll();
    },
    onError: (err) => {
      setConfirmCancel(false);
      setNotice({ tone: "error", text: planChangeError(err) });
    },
  });

  const resume = useMutation({
    mutationFn: billingApi.resume,
    onSuccess: () => {
      setNotice({ tone: "success", text: "Your plan will renew as usual." });
      void refreshAll();
    },
    onError: (err) => setNotice({ tone: "error", text: planChangeError(err) }),
  });

  if (plans.isLoading || sub.isLoading) return <LoadingState label="Loading billing" />;
  if (sub.isError) return <ErrorState error={sub.error} onRetry={() => sub.refetch()} />;
  if (plans.isError) return <ErrorState error={plans.error} onRetry={() => plans.refetch()} />;

  const data = sub.data!;
  const catalog = plans.data!;
  const subscription = data.subscription;
  const hasLiveSub = Boolean(subscription && subscription.status !== "canceled");
  const currentPlan = hasLiveSub ? catalog.plans.find((p) => p.id === subscription!.plan_id) ?? data.plan : null;
  const busy = choose.isPending || pay.isPending || cancel.isPending || resume.isPending;

  function actionFor(plan: Plan) {
    if (hasLiveSub && plan.id === subscription!.plan_id) {
      return (
        <Button className="w-full" variant="secondary" disabled>
          Current plan
        </Button>
      );
    }
    if (subscription?.scheduled_plan_id === plan.id) {
      return (
        <Button className="w-full" variant="outline" disabled>
          Starts {formatDate(subscription.current_period_end)}
        </Button>
      );
    }
    const label = !currentPlan
      ? "Choose"
      : plan.monthly_price_paise > currentPlan.monthly_price_paise
        ? "Upgrade"
        : "Downgrade";
    return (
      <Button
        className="w-full"
        variant={label === "Downgrade" ? "outline" : "default"}
        disabled={busy}
        autoFocus={plan.id === wantedPlan}
        onClick={() => setConfirmPlan(plan)}
      >
        {choose.isPending && choose.variables === plan.id && <Spinner className="mr-2 h-4 w-4 text-white" />}
        {label} {label === "Choose" ? plan.name : ""}
      </Button>
    );
  }

  const confirmLabel = confirmPlan
    ? !currentPlan
      ? "choose"
      : confirmPlan.monthly_price_paise > currentPlan.monthly_price_paise
        ? "upgrade"
        : "downgrade"
    : "choose";

  return (
    <div>
      <PageHeader title="Billing" description="Your plan, minutes and invoices. Prices exclude 18% GST." />

      <div className="space-y-3">
        {returning && (
          <Alert tone="success" title="Payment received, updating">
            <span className="inline-flex items-center gap-2">
              <Spinner className="h-4 w-4 text-emerald-600" />
              Confirming with the payment provider. This takes a few seconds.
            </span>
          </Alert>
        )}
        {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}
        {subscription?.status === "pending_payment" && (
          <Alert
            tone="warning"
            title="Finish your payment to start your plan"
            action={
              <Button size="sm" onClick={() => pay.mutate()} disabled={busy || !data.payments_enabled}>
                {pay.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <CreditCard className="mr-2 h-4 w-4" />}
                Pay now
              </Button>
            }
          >
            The first invoice covers the one-time setup fee and your first month.
          </Alert>
        )}
        {subscription?.status === "past_due" && (
          <Alert
            tone="error"
            title="Your payment is overdue"
            action={
              <Button size="sm" onClick={() => pay.mutate()} disabled={busy || !data.payments_enabled}>
                {pay.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <CreditCard className="mr-2 h-4 w-4" />}
                Pay now
              </Button>
            }
          >
            Pay the open invoice to keep your agents calling.
          </Alert>
        )}
        {subscription?.cancel_at_period_end && subscription.status !== "canceled" && (
          <Alert
            tone="info"
            title={`Your plan ends on ${formatDate(subscription.current_period_end)}`}
            action={
              <Button size="sm" variant="outline" onClick={() => resume.mutate()} disabled={busy}>
                {resume.isPending ? <Spinner className="mr-2 h-4 w-4" /> : <RotateCcw className="mr-2 h-4 w-4" />}
                Resume
              </Button>
            }
          >
            It will not renew. Minutes stay usable until then.
          </Alert>
        )}
        {!data.payments_enabled && (
          <Alert tone="info">Online payments are being set up. Contact Sangam and we will activate your plan for you.</Alert>
        )}
        {data.entitlements && !data.entitlements.enforced && hasLiveSub && data.usage.overage_minutes > 0 && (
          <Alert tone="info">You have used more than your included minutes. Calls keep working; extra minutes are billed next period.</Alert>
        )}
      </div>

      <div className="mt-6 grid gap-6">
        {hasLiveSub && <UsageCard data={data} plans={catalog.plans} />}

        <section>
          <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
            <h2 className="text-lg font-semibold text-slate-900">{hasLiveSub ? "Change plan" : "Choose a plan"}</h2>
            <p className="text-xs text-muted-foreground">
              All prices + {catalog.gst_percent}% GST.{!catalog.rollover_unused_minutes && " Unused minutes do not roll over."}
            </p>
          </div>
          <PlanCards
            plans={catalog.plans}
            gstPercent={catalog.gst_percent}
            currentPlanId={hasLiveSub ? subscription!.plan_id : null}
            scheduledPlanId={subscription?.scheduled_plan_id}
            selectedId={wantedPlan}
            renderAction={actionFor}
          />
        </section>

        <InvoicesCard />

        {hasLiveSub && !subscription!.cancel_at_period_end && (
          <Card>
            <CardHeader className="pb-3">
              <CardTitle>Cancel subscription</CardTitle>
              <CardDescription>Your plan stops renewing at the end of this period. You can resume any time before then.</CardDescription>
            </CardHeader>
            <CardContent>
              <Button variant="outline" className="text-red-700 hover:bg-red-50" onClick={() => setConfirmCancel(true)} disabled={busy}>
                Cancel subscription
              </Button>
            </CardContent>
          </Card>
        )}
      </div>

      <Dialog open={confirmCancel} onOpenChange={setConfirmCancel}>
        <DialogContent
          title="Cancel your subscription?"
          description={`Your plan stays active until ${formatDate(subscription?.current_period_end)} and then stops. Your agents stop calling after that date.`}
        >
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button variant="outline" onClick={() => setConfirmCancel(false)}>
              Keep my plan
            </Button>
            <Button variant="destructive" onClick={() => cancel.mutate()} disabled={cancel.isPending}>
              {cancel.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
              Cancel subscription
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(confirmPlan)} onOpenChange={(o) => !o && setConfirmPlan(null)}>
        {confirmPlan && (
          <DialogContent title={`${titleCase(confirmLabel)} to ${confirmPlan.name}?`}>
            <div className="space-y-3 text-sm text-slate-700">
              {confirmLabel === "choose" && (
                <p>
                  You pay the one-time setup fee of {formatINR(confirmPlan.setup_fee_inr)} plus the first month of{" "}
                  {formatINR(confirmPlan.monthly_price_inr)}, both + {catalog.gst_percent}% GST. You go to the payment page next.
                </p>
              )}
              {confirmLabel === "upgrade" && (
                <p>
                  The upgrade starts now. You pay the price difference for the days left in this period plus the difference in setup fee,
                  + GST. You get {formatNumber(confirmPlan.included_minutes)} minutes a month.
                </p>
              )}
              {confirmLabel === "downgrade" && (
                <p>
                  Your plan changes at the end of this period, on {formatDate(subscription?.current_period_end)}. Nothing to pay now. You
                  will have {formatNumber(confirmPlan.included_minutes)} minutes a month.
                </p>
              )}
            </div>
            <div className="mt-6 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" onClick={() => setConfirmPlan(null)}>
                Not now
              </Button>
              <Button onClick={() => choose.mutate(confirmPlan.id)} disabled={choose.isPending}>
                {choose.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
                {confirmLabel === "downgrade" ? "Schedule downgrade" : "Continue"}
              </Button>
            </div>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}
