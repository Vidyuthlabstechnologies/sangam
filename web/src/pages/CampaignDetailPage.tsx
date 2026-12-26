import { useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Pause, Play, Square, Upload } from "lucide-react";
import { ErrorState, LoadingState, Spinner, Stat } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge, statusTone } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Dialog, DialogContent } from "../components/ui/dialog";
import { Progress } from "../components/ui/progress";
import { FINISHED_STATUSES, campaignKeys, campaignsApi, type Campaign, type UploadResult } from "../lib/campaignsApi";
import { formatDuration, formatNumber, titleCase } from "../lib/format";

function Controls({ campaign }: { campaign: Campaign }) {
  const queryClient = useQueryClient();
  const [confirmCancel, setConfirmCancel] = useState(false);
  const act = useMutation({
    mutationFn: (action: "start" | "pause" | "resume" | "cancel") => campaignsApi[action](campaign.id),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: campaignKeys.live(campaign.id) });
      void queryClient.invalidateQueries({ queryKey: campaignKeys.list });
    },
  });
  const finished = FINISHED_STATUSES.includes(campaign.status);
  const busy = act.isPending;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        {campaign.status === "draft" && (
          <Button onClick={() => act.mutate("start")} disabled={busy}>
            {busy ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <Play className="mr-2 h-4 w-4" />}
            Start
          </Button>
        )}
        {campaign.status === "running" && (
          <Button variant="outline" onClick={() => act.mutate("pause")} disabled={busy}>
            <Pause className="mr-2 h-4 w-4" />
            Pause
          </Button>
        )}
        {campaign.status === "paused" && (
          <Button onClick={() => act.mutate("resume")} disabled={busy}>
            <Play className="mr-2 h-4 w-4" />
            Resume
          </Button>
        )}
        {!finished && (
          <Button variant="ghost" className="text-red-700 hover:bg-red-50" onClick={() => setConfirmCancel(true)} disabled={busy}>
            <Square className="mr-2 h-4 w-4" />
            Cancel campaign
          </Button>
        )}
      </div>
      {act.isError && <Alert tone="error">{act.error.message}</Alert>}
      <Dialog open={confirmCancel} onOpenChange={setConfirmCancel}>
        <DialogContent title="Cancel this campaign?" description="No new calls are placed. Calls already in progress finish. This cannot be undone.">
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirmCancel(false)}>
              Keep running
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                setConfirmCancel(false);
                act.mutate("cancel");
              }}
            >
              Cancel campaign
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function UploadCard({ campaign }: { campaign: Campaign }) {
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [result, setResult] = useState<UploadResult | null>(null);
  const upload = useMutation({
    mutationFn: (file: File) => campaignsApi.uploadContacts(campaign.id, file),
    onSuccess: (r) => {
      setResult(r);
      void queryClient.invalidateQueries({ queryKey: campaignKeys.live(campaign.id) });
    },
  });
  if (FINISHED_STATUSES.includes(campaign.status)) return null;

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle>Contacts</CardTitle>
        <CardDescription>
          Upload a CSV with columns <code className="rounded bg-slate-100 px-1">name</code>, <code className="rounded bg-slate-100 px-1">phone</code> and optionally{" "}
          <code className="rounded bg-slate-100 px-1">language</code>. Duplicates and numbers on your do-not-call list are skipped.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <input
          ref={input}
          type="file"
          accept=".csv,text/csv"
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) upload.mutate(file);
            e.target.value = "";
          }}
        />
        <Button variant="outline" onClick={() => input.current?.click()} disabled={upload.isPending}>
          {upload.isPending ? <Spinner className="mr-2 h-4 w-4" /> : <Upload className="mr-2 h-4 w-4" />}
          Upload CSV
        </Button>
        {upload.isError && <Alert tone="error">{upload.error.message}</Alert>}
        {result && (
          <Alert tone="success">
            {typeof result.added === "number" ? `${formatNumber(result.added)} contacts added.` : "Contacts uploaded."}
            {typeof result.invalid_count === "number" && result.invalid_count > 0 && ` ${formatNumber(result.invalid_count)} rows had an invalid number.`}
          </Alert>
        )}
      </CardContent>
    </Card>
  );
}

export function CampaignDetailPage() {
  const { id = "" } = useParams();
  const live = useQuery({
    queryKey: campaignKeys.live(id),
    queryFn: () => campaignsApi.live(id),
    refetchInterval: (q) => (q.state.data && FINISHED_STATUSES.includes(q.state.data.campaign.status) ? false : 5000),
  });

  if (live.isLoading) return <LoadingState label="Loading campaign" />;
  if (live.isError || !live.data)
    return (
      <div>
        <BackLink />
        <ErrorState error={live.error} onRetry={() => live.refetch()} />
      </div>
    );

  const { campaign, active, recent, progress, simulated } = live.data;
  const counts = campaign.counts ?? {};
  const pct = progress <= 1 ? progress * 100 : progress;

  return (
    <div>
      <BackLink />
      <div className="mb-6 flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">{campaign.name}</h1>
            <Badge tone={statusTone(campaign.status)}>{titleCase(campaign.status)}</Badge>
            {simulated && <Badge tone="blue">Simulation</Badge>}
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            Goal: {campaign.goal} - {campaign.language}
            {campaign.status === "running" && " - updates every 5 seconds"}
          </p>
        </div>
        <Controls campaign={campaign} />
      </div>
      {campaign.hold_reason && <Alert tone="warning" className="mb-4">{campaign.hold_reason}</Alert>}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Goals reached" value={`${formatNumber(campaign.success_count)} / ${formatNumber(campaign.target_count)}`} />
        <Stat label="Contacts" value={formatNumber(campaign.contacts_total)} hint={`${formatNumber(counts.pending ?? 0)} waiting`} />
        <Stat label="On a call now" value={formatNumber(active.length)} />
        <Stat label="Connected" value={formatNumber(counts.connected ?? 0)} hint={`${formatNumber((counts.no_answer ?? 0) + (counts.busy ?? 0))} no answer or busy`} />
      </div>
      <div className="mt-4 rounded-2xl border bg-white p-5 shadow-sm">
        <div className="flex justify-between text-sm">
          <span className="font-medium text-slate-900">Progress</span>
          <span className="text-muted-foreground">{Math.round(pct)}%</span>
        </div>
        <Progress className="mt-3" value={pct} />
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-[1fr_340px]">
        <div className="min-w-0 space-y-6">
          <Card>
            <CardHeader className="pb-3">
              <CardTitle>Live calls</CardTitle>
            </CardHeader>
            <CardContent>
              {active.length === 0 ? (
                <p className="text-sm text-muted-foreground">No calls in progress right now.</p>
              ) : (
                <ul className="divide-y">
                  {active.slice(0, 12).map((a) => (
                    <li key={a.id} className="py-2.5 text-sm">
                      <div className="flex items-center justify-between gap-3">
                        <span className="font-medium text-slate-900">{a.name || a.phone}</span>
                        <span className="text-xs text-muted-foreground">
                          {titleCase(a.phase)} - {formatDuration(a.elapsed_seconds)}
                        </span>
                      </div>
                      {a.line?.text && <p className="mt-1 line-clamp-2 text-xs text-slate-600">{a.line.text}</p>}
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-3">
              <CardTitle>Recent results</CardTitle>
            </CardHeader>
            <CardContent>
              {recent.length === 0 ? (
                <p className="text-sm text-muted-foreground">Results show here as calls finish.</p>
              ) : (
                <ul className="divide-y">
                  {recent.slice(0, 20).map((r) => (
                    <li key={r.id} className="flex items-start justify-between gap-3 py-2.5 text-sm">
                      <div className="min-w-0">
                        <p className="font-medium text-slate-900">
                          {r.name || "Contact"} <span className="font-normal text-muted-foreground">{r.phone}</span>
                        </p>
                        {r.summary && <p className="mt-0.5 line-clamp-2 text-xs text-slate-600">{r.summary}</p>}
                      </div>
                      <Badge tone={r.succeeded ? "green" : statusTone(r.status)}>{r.succeeded ? "Goal met" : titleCase(r.status)}</Badge>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
        <div>
          <UploadCard campaign={campaign} />
        </div>
      </div>
    </div>
  );
}

function BackLink() {
  return (
    <Link to="/campaigns" className="mb-4 inline-flex items-center gap-1 text-sm font-medium text-slate-600 hover:text-slate-900">
      <ArrowLeft className="h-4 w-4" />
      All campaigns
    </Link>
  );
}
