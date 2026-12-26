import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Bot, Mail, Phone, ShieldCheck } from "lucide-react";
import { ErrorState, LoadingState, PageHeader } from "../components/States";
import { Badge } from "../components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { LinkButton } from "../components/ui/button";
import { agentKeys, agentsApi } from "../lib/agentsApi";
import { businessApi, businessKeys } from "../lib/businessApi";

const SUPPORT_EMAIL = import.meta.env.VITE_SUPPORT_EMAIL;

function Row({ label, value, hint }: { label: string; value: string | null | undefined; hint?: string }) {
  return (
    <div className="flex flex-col gap-1 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <p className="text-sm font-medium text-slate-900">{label}</p>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
      {value ? <p className="font-mono text-sm text-slate-900">{value}</p> : <Badge>Not set</Badge>}
    </div>
  );
}

export function NumbersPage() {
  const business = useQuery({ queryKey: businessKeys.me, queryFn: businessApi.me });
  const agents = useQuery({ queryKey: agentKeys.bound, queryFn: agentsApi.listBound });

  const mailto = SUPPORT_EMAIL
    ? `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent("Phone number request")}&body=${encodeURIComponent(
        `Business: ${business.data?.business_name ?? ""}\nAccount id: ${business.data?.tenant_id ?? ""}\n\nWe would like a number for: (inbound calls / outbound campaigns)\nCity or state:\n`,
      )}`
    : null;

  return (
    <div>
      <PageHeader title="Phone numbers" description="The numbers your agents answer on and call from." />
      {business.isLoading ? (
        <LoadingState />
      ) : business.isError ? (
        <ErrorState error={business.error} onRetry={() => business.refetch()} />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[1fr_340px]">
          <div className="min-w-0 space-y-6">
            <Card>
              <CardHeader className="pb-2">
                <CardTitle>Your business number</CardTitle>
                <CardDescription>Assigned by Sangam. Customers who call it reach your agent.</CardDescription>
              </CardHeader>
              <CardContent>
                <div className="divide-y">
                  <Row label="Assigned number" value={business.data?.assigned_did} hint="Inbound number (DID) for your agent." />
                  <Row label="Caller ID" value={business.data?.caller_id} hint="TRAI 140 or 1600 series number shown on outbound calls." />
                  <Row label="DLT entity id" value={business.data?.dlt_entity_id} hint="Needed for promotional campaigns." />
                </div>
                <p className="mt-3 text-xs text-muted-foreground">
                  You can add your caller ID and DLT entity id in{" "}
                  <Link to="/settings" className="font-medium text-sangam-700 hover:underline">
                    Settings
                  </Link>
                  .
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle>Agents on your lines</CardTitle>
              </CardHeader>
              <CardContent>
                {agents.isLoading ? (
                  <LoadingState className="py-6" />
                ) : agents.isError ? (
                  <ErrorState error={agents.error} onRetry={() => agents.refetch()} className="py-6" />
                ) : !agents.data?.length ? (
                  <p className="text-sm text-muted-foreground">No agent is connected to a line yet. Sangam does this after your agent is built.</p>
                ) : (
                  <ul className="divide-y">
                    {agents.data.map((a) => (
                      <li key={a.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
                        <div className="flex items-center gap-3">
                          <Bot className="h-4 w-4 text-sangam-700" />
                          <div>
                            <p className="text-sm font-medium text-slate-900">{a.label || "Voice agent"}</p>
                            <p className="font-mono text-xs text-muted-foreground">{a.app_id}</p>
                          </div>
                        </div>
                        <div className="flex items-center gap-2">
                          {a.agent_phone_number && (
                            <span className="flex items-center gap-1 text-sm text-slate-700">
                              <Phone className="h-3.5 w-3.5" />
                              {a.agent_phone_number}
                            </span>
                          )}
                          <Badge tone={a.can_call_out ? "green" : "amber"}>{a.can_call_out ? "Inbound and outbound" : "Inbound only"}</Badge>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </CardContent>
            </Card>
          </div>

          <Card className="h-fit">
            <CardHeader className="pb-2">
              <CardTitle>Need a number?</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4 text-sm text-slate-600">
              <p>
                Sangam assigns numbers to each business, so they are registered correctly with the telecom operator and TRAI. You do not
                need to buy one yourself.
              </p>
              <ul className="space-y-2">
                <li className="flex gap-2">
                  <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-sangam-700" />
                  Inbound numbers are ready in one to two working days.
                </li>
                <li className="flex gap-2">
                  <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-sangam-700" />
                  Outbound campaigns need a 140 or 1600 series caller ID and DLT registration.
                </li>
              </ul>
              {mailto ? (
                <a href={mailto} className="inline-flex h-10 w-full items-center justify-center rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground hover:bg-primary/90">
                  <Mail className="mr-2 h-4 w-4" />
                  Request a number
                </a>
              ) : (
                <p className="rounded-lg bg-slate-50 p-3 text-xs">Your Sangam onboarding contact sets up your number. Mention your account id: <span className="font-mono">{business.data?.tenant_id}</span></p>
              )}
              <LinkButton to="/agents/new" variant="outline" className="w-full">
                Build the agent first
              </LinkButton>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
