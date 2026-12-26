import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PhoneOutgoing, RefreshCw } from "lucide-react";
import { EmptyState, ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge, statusTone } from "../components/ui/badge";
import { Button, LinkButton } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Dialog, SheetContent } from "../components/ui/dialog";
import { Field, Input, Select } from "../components/ui/input";
import { agentKeys, agentsApi } from "../lib/agentsApi";
import { callKeys, callsApi, type Call } from "../lib/callsApi";
import { formatDateTime, formatDuration, titleCase } from "../lib/format";
import { cn } from "../lib/utils";

function TestCallCard() {
  const [params] = useSearchParams();
  const queryClient = useQueryClient();
  const agents = useQuery({ queryKey: agentKeys.bound, queryFn: agentsApi.listBound });
  const callable = agents.data?.filter((a) => a.can_call_out) ?? [];
  const [appId, setAppId] = useState(params.get("agent") ?? "");
  const [phone, setPhone] = useState("");
  const selected = appId || callable[0]?.app_id || "";

  const place = useMutation({
    mutationFn: () => callsApi.place(selected, phone.trim()),
    onSuccess: () => {
      setPhone("");
      void queryClient.invalidateQueries({ queryKey: callKeys.list });
    },
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (selected && phone.trim()) place.mutate();
  }

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle>Test call</CardTitle>
        <CardDescription>Your agent calls this number now. Use your own phone.</CardDescription>
      </CardHeader>
      <CardContent>
        {agents.isLoading ? (
          <LoadingState className="py-4" />
        ) : agents.isError ? (
          <Alert tone="error">{agents.error.message}</Alert>
        ) : callable.length === 0 ? (
          <div className="space-y-3 text-sm text-muted-foreground">
            <p>No agent on your account can call out yet. Sangam connects your agent to a phone line after you build it.</p>
            <LinkButton to="/agents/new" variant="outline" size="sm">
              Build an agent
            </LinkButton>
          </div>
        ) : (
          <form className="space-y-4" onSubmit={onSubmit}>
            <Field label="Agent" htmlFor="agent">
              <Select id="agent" value={selected} onChange={(e) => setAppId(e.target.value)}>
                {callable.map((a) => (
                  <option key={a.id} value={a.app_id}>
                    {a.label || a.app_id}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Phone number" htmlFor="phone" hint="10-digit mobile, such as 98765 43210.">
              <Input id="phone" type="tel" inputMode="tel" autoComplete="tel" required value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="98765 43210" />
            </Field>
            {place.isError && <Alert tone="error">{place.error.message}</Alert>}
            {place.isSuccess && <Alert tone="success">Calling now. The call shows below in a few seconds.</Alert>}
            <Button type="submit" className="w-full" disabled={place.isPending || !phone.trim()}>
              {place.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <PhoneOutgoing className="mr-2 h-4 w-4" />}
              Call me
            </Button>
            <p className="text-xs text-muted-foreground">Calls are placed only between 9 am and 9 pm IST.</p>
          </form>
        )}
      </CardContent>
    </Card>
  );
}

function TranscriptSheet({ call, onClose }: { call: Call | null; onClose: () => void }) {
  const transcript = useQuery({
    queryKey: callKeys.transcript(call?.id ?? ""),
    queryFn: () => callsApi.transcript(call!.id),
    enabled: Boolean(call?.id),
  });
  return (
    <Dialog open={Boolean(call)} onOpenChange={(open) => !open && onClose()}>
      {call && (
        <SheetContent title={`Call to ${call.phone}`} description={`${formatDateTime(call.createdAt)} - ${formatDuration(call.durationSeconds)}`}>
          <div className="mb-4 flex flex-wrap items-center gap-2">
            <Badge tone={statusTone(call.status)}>{titleCase(call.status)}</Badge>
            {call.failureReason && <span className="text-sm text-red-700">{call.failureReason}</span>}
          </div>
          {transcript.isLoading ? (
            <LoadingState label="Loading transcript" />
          ) : transcript.isError ? (
            <ErrorState error={transcript.error} onRetry={() => transcript.refetch()} />
          ) : !transcript.data?.length ? (
            <p className="text-sm text-muted-foreground">No transcript for this call yet. It appears a minute after the call ends.</p>
          ) : (
            <ol className="space-y-3">
              {transcript.data.map((m, i) => (
                <li key={i} className={cn("flex", m.role === "caller" ? "justify-end" : "justify-start")}>
                  <div
                    className={cn(
                      "max-w-[85%] rounded-2xl px-3.5 py-2 text-sm",
                      m.role === "caller" ? "bg-slate-900 text-white" : "bg-sangam-50 text-slate-900",
                    )}
                  >
                    <p className="mb-0.5 text-[11px] font-semibold uppercase tracking-wide opacity-60">{m.role === "caller" ? "Caller" : m.role === "agent" ? "Agent" : "Note"}</p>
                    {m.text}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </SheetContent>
      )}
    </Dialog>
  );
}

export function CallsPage() {
  const calls = useQuery({ queryKey: callKeys.list, queryFn: callsApi.list, refetchInterval: 15_000 });
  const [open, setOpen] = useState<Call | null>(null);

  return (
    <div>
      <PageHeader
        title="Calls"
        description="Every call your agents made or answered, with transcripts."
        actions={
          <Button variant="outline" onClick={() => calls.refetch()} disabled={calls.isFetching}>
            <RefreshCw className={cn("mr-2 h-4 w-4", calls.isFetching && "animate-spin")} />
            Refresh
          </Button>
        }
      />
      <div className="grid gap-6 lg:grid-cols-[1fr_320px]">
        <div className="min-w-0">
          {calls.isLoading ? (
            <LoadingState label="Loading calls" />
          ) : calls.isError ? (
            <ErrorState error={calls.error} onRetry={() => calls.refetch()} />
          ) : !calls.data?.length ? (
            <EmptyState title="No calls yet">Place a test call to hear your agent, or start a campaign.</EmptyState>
          ) : (
            <div className="overflow-hidden rounded-2xl border bg-white shadow-sm">
              <table className="w-full text-sm">
                <thead className="border-b bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                  <tr>
                    <th className="px-4 py-3 font-medium">Number</th>
                    <th className="px-4 py-3 font-medium">Status</th>
                    <th className="hidden px-4 py-3 font-medium sm:table-cell">Duration</th>
                    <th className="hidden px-4 py-3 font-medium md:table-cell">When</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {calls.data.map((c) => (
                    <tr key={c.id} className="cursor-pointer hover:bg-slate-50" onClick={() => setOpen(c)}>
                      <td className="px-4 py-3">
                        <button type="button" className="font-medium text-slate-900 hover:text-sangam-800" onClick={() => setOpen(c)}>
                          {c.phone}
                        </button>
                        <p className="text-xs text-muted-foreground md:hidden">
                          {formatDateTime(c.createdAt)} - {formatDuration(c.durationSeconds)}
                        </p>
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={statusTone(c.status)}>{titleCase(c.status)}</Badge>
                      </td>
                      <td className="hidden px-4 py-3 text-slate-700 sm:table-cell">{formatDuration(c.durationSeconds)}</td>
                      <td className="hidden px-4 py-3 text-slate-700 md:table-cell">{formatDateTime(c.createdAt)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
        <div>
          <TestCallCard />
        </div>
      </div>
      <TranscriptSheet call={open} onClose={() => setOpen(null)} />
    </div>
  );
}
