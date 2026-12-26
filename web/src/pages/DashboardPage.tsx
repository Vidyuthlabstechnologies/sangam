import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ArrowRight, Bot, Clock, CreditCard, Megaphone, PhoneCall, PhoneOutgoing } from "lucide-react";
import { Mascot } from "../components/Brand";
import { ErrorState, PageHeader, Stat } from "../components/States";
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card";
import { Alert } from "../components/ui/alert";
import { Badge, statusTone } from "../components/ui/badge";
import { LinkButton } from "../components/ui/button";
import { Progress } from "../components/ui/progress";
import { billingApi, billingKeys } from "../lib/billingApi";
import { callKeys, callsApi } from "../lib/callsApi";
import { campaignKeys, campaignsApi } from "../lib/campaignsApi";
import { formatDate, formatDateTime, formatDuration, formatNumber, formatPaise, titleCase } from "../lib/format";
import { useAuth } from "../lib/auth";

const QUICK_ACTIONS = [
  { to: "/agents/new", label: "Build a voice agent", body: "Four steps, about two minutes.", icon: Bot },
  { to: "/calls", label: "Place a test call", body: "Hear your agent on your own phone.", icon: PhoneOutgoing },
  { to: "/campaigns", label: "Start a campaign", body: "Upload contacts or try a demo.", icon: Megaphone },
  { to: "/billing", label: "Manage your plan", body: "Usage, invoices and upgrades.", icon: CreditCard },
];

export function DashboardPage() {
  const { user } = useAuth();
  const sub = useQuery({ queryKey: billingKeys.subscription, queryFn: billingApi.subscription });
  const calls = useQuery({ queryKey: callKeys.list, queryFn: callsApi.list });
  const campaigns = useQuery({ queryKey: campaignKeys.list, queryFn: campaignsApi.list });

  const usage = sub.data?.usage;
  const plan = sub.data?.plan;
  const periodStart = usage?.period_start ? new Date(usage.period_start).getTime() : null;
  const callsThisPeriod = calls.data
    ? calls.data.filter((c) => (periodStart && c.createdAt ? new Date(c.createdAt).getTime() >= periodStart : true)).length
    : null;
  const activeCampaigns = campaigns.data?.filter((c) => c.status === "running" || c.status === "paused") ?? [];
  const firstName = user?.displayName?.split(" ")[0];

  return (
    <div>
      <PageHeader
        title={firstName ? `Namaste, ${firstName}` : "Namaste"}
        description="Here is how your voice agents are doing this billing period."
        actions={
          <LinkButton to="/agents/new">
            <Bot className="mr-2 h-4 w-4" />
            New agent
          </LinkButton>
        }
      />

      {sub.data && !sub.data.subscription && (
        <Alert
          tone="info"
          className="mb-6"
          title="Choose a plan to start calling"
          action={<LinkButton to="/billing" size="sm">See plans</LinkButton>}
        >
          Plans include a monthly bundle of call minutes. You can build agents and try a demo campaign before you pay.
        </Alert>
      )}
      {sub.data?.subscription?.status === "past_due" && (
        <Alert tone="error" className="mb-6" title="Your last payment did not go through" action={<LinkButton to="/billing" size="sm">Pay now</LinkButton>}>
          Pay the open invoice to keep your agents calling.
        </Alert>
      )}
      {sub.data?.subscription?.status === "pending_payment" && (
        <Alert tone="warning" className="mb-6" title="Finish your payment" action={<LinkButton to="/billing" size="sm">Pay now</LinkButton>}>
          Your plan starts as soon as the first invoice is paid.
        </Alert>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between gap-2">
              <CardTitle>Minutes this period</CardTitle>
              {plan && <Badge tone="brand">{plan.name} plan</Badge>}
            </div>
          </CardHeader>
          <CardContent>
            {sub.isError ? (
              <ErrorState error={sub.error} onRetry={() => sub.refetch()} className="py-6" />
            ) : !usage ? (
              <div className="h-20 animate-pulse rounded-xl bg-slate-100" />
            ) : (
              <>
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-3xl font-bold tracking-tight text-slate-900">{formatNumber(usage.minutes_used)}</span>
                  <span className="text-sm text-muted-foreground">of {formatNumber(usage.included_minutes)} included minutes used</span>
                </div>
                <Progress className="mt-4" value={usage.percent_used} tone={usage.overage_minutes > 0 ? "red" : "brand"} />
                <div className="mt-3 flex flex-wrap justify-between gap-2 text-xs text-muted-foreground">
                  <span>{formatNumber(usage.minutes_remaining)} minutes left</span>
                  <span>
                    {formatDate(usage.period_start)} to {formatDate(usage.period_end)}
                  </span>
                </div>
                {usage.overage_minutes > 0 && (
                  <p className="mt-3 text-sm text-red-700">
                    {formatNumber(usage.overage_minutes)} extra minutes so far, about {formatPaise(usage.overage_paise)} + GST on your next invoice.
                  </p>
                )}
              </>
            )}
          </CardContent>
        </Card>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-1">
          <Stat
            label="Calls this period"
            icon={<PhoneCall className="h-4 w-4 text-sangam-600" />}
            value={calls.isError ? "-" : callsThisPeriod === null ? "..." : formatNumber(callsThisPeriod)}
            hint={calls.isError ? "Calls did not load" : undefined}
          />
          <Stat
            label="Active campaigns"
            icon={<Megaphone className="h-4 w-4 text-sangam-600" />}
            value={campaigns.isError ? "-" : campaigns.data ? formatNumber(activeCampaigns.length) : "..."}
            hint={campaigns.isError ? "Campaigns did not load" : undefined}
          />
        </div>
      </div>

      <h2 className="mb-3 mt-8 text-sm font-semibold uppercase tracking-wide text-slate-500">Quick actions</h2>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {QUICK_ACTIONS.map(({ to, label, body, icon: Icon }) => (
          <Link key={to} to={to} className="group rounded-2xl border bg-white p-5 shadow-sm transition hover:border-sangam-300 hover:shadow">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sangam-50 text-sangam-700">
              <Icon className="h-5 w-5" />
            </div>
            <p className="mt-3 flex items-center gap-1 font-semibold text-slate-900">
              {label}
              <ArrowRight className="h-4 w-4 opacity-0 transition group-hover:opacity-100" />
            </p>
            <p className="mt-1 text-sm text-muted-foreground">{body}</p>
          </Link>
        ))}
      </div>

      <div className="mt-8 grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex-row items-center justify-between space-y-0 pb-3">
            <CardTitle>Recent calls</CardTitle>
            <Link to="/calls" className="text-sm font-medium text-sangam-700 hover:underline">
              View all
            </Link>
          </CardHeader>
          <CardContent>
            {calls.isError ? (
              <ErrorState error={calls.error} onRetry={() => calls.refetch()} className="py-6" />
            ) : !calls.data ? (
              <div className="h-24 animate-pulse rounded-xl bg-slate-100" />
            ) : calls.data.length === 0 ? (
              <div className="flex items-center gap-4 py-2">
                <Mascot className="h-14 w-14" alt="" />
                <p className="text-sm text-muted-foreground">No calls yet. Place a test call to hear your agent.</p>
              </div>
            ) : (
              <ul className="divide-y">
                {calls.data.slice(0, 5).map((c) => (
                  <li key={c.id} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                    <div className="min-w-0">
                      <p className="truncate font-medium text-slate-900">{c.phone}</p>
                      <p className="text-xs text-muted-foreground">{formatDateTime(c.createdAt)}</p>
                    </div>
                    <div className="flex items-center gap-3">
                      <span className="hidden text-xs text-muted-foreground sm:inline">
                        <Clock className="mr-1 inline h-3 w-3" />
                        {formatDuration(c.durationSeconds)}
                      </span>
                      <Badge tone={statusTone(c.status)}>{titleCase(c.status)}</Badge>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="flex-row items-center justify-between space-y-0 pb-3">
            <CardTitle>Campaigns</CardTitle>
            <Link to="/campaigns" className="text-sm font-medium text-sangam-700 hover:underline">
              View all
            </Link>
          </CardHeader>
          <CardContent>
            {campaigns.isError ? (
              <ErrorState error={campaigns.error} onRetry={() => campaigns.refetch()} className="py-6" />
            ) : !campaigns.data ? (
              <div className="h-24 animate-pulse rounded-xl bg-slate-100" />
            ) : campaigns.data.length === 0 ? (
              <div className="flex items-center gap-4 py-2">
                <Mascot pose="thinking" className="h-14 w-14" alt="" />
                <p className="text-sm text-muted-foreground">No campaigns yet. Try a demo to see bulk calling live.</p>
              </div>
            ) : (
              <ul className="divide-y">
                {campaigns.data.slice(0, 5).map((c) => (
                  <li key={c.id}>
                    <Link to={`/campaigns/${c.id}`} className="flex items-center justify-between gap-3 py-2.5 text-sm hover:text-sangam-800">
                      <div className="min-w-0">
                        <p className="truncate font-medium text-slate-900">{c.name}</p>
                        <p className="text-xs text-muted-foreground">
                          {formatNumber(c.success_count)} of {formatNumber(c.target_count)} goals reached
                        </p>
                      </div>
                      <Badge tone={statusTone(c.status)}>{titleCase(c.status)}</Badge>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
