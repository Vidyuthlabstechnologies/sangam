import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Megaphone, Plus, Sparkles } from "lucide-react";
import { EmptyState, ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge, statusTone } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Dialog, DialogContent } from "../components/ui/dialog";
import { Field, Input, Select, Textarea } from "../components/ui/input";
import { Progress } from "../components/ui/progress";
import { agentKeys, agentsApi } from "../lib/agentsApi";
import { campaignKeys, campaignsApi, type CampaignCreate } from "../lib/campaignsApi";
import { formatDate, formatNumber, titleCase } from "../lib/format";

/** Campaign languages, as the backend names them. */
const CAMPAIGN_LANGUAGES = ["English", "Hindi", "Kannada", "Telugu", "Tamil", "Malayalam", "Marathi", "Bengali", "Gujarati", "Punjabi", "Odia"];

function CreateCampaignDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const agents = useQuery({ queryKey: agentKeys.bound, queryFn: agentsApi.listBound, enabled: open });
  const [form, setForm] = useState<CampaignCreate>({
    name: "",
    mode: "simulation",
    app_id: "",
    goal: "",
    target_count: 50,
    language: "English",
    pitch: "",
    consent_confirmed: false,
    purpose: "service",
  });
  const set = <K extends keyof CampaignCreate>(k: K, v: CampaignCreate[K]) => setForm((f) => ({ ...f, [k]: v }));
  const callable = agents.data?.filter((a) => a.can_call_out) ?? [];

  const create = useMutation({
    mutationFn: () =>
      campaignsApi.create({
        ...form,
        app_id: form.mode === "live" ? form.app_id || callable[0]?.app_id || null : form.app_id || null,
        pitch: form.pitch?.trim() || undefined,
        consent_confirmed: form.mode === "live" ? form.consent_confirmed : false,
      }),
    onSuccess: (c) => {
      void queryClient.invalidateQueries({ queryKey: campaignKeys.list });
      onOpenChange(false);
      navigate(`/campaigns/${c.id}`);
    },
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    create.mutate();
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="New campaign" description="Set the goal, then upload contacts on the next screen.">
        <form className="space-y-4" onSubmit={onSubmit}>
          <Field label="Campaign name" htmlFor="c-name">
            <Input id="c-name" required value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="December site visits" />
          </Field>
          <Field label="Mode" htmlFor="c-mode" hint={form.mode === "simulation" ? "A simulation dials nobody. Use it to see how a campaign runs." : "Live campaigns call real people."}>
            <Select id="c-mode" value={form.mode} onChange={(e) => set("mode", e.target.value as CampaignCreate["mode"])}>
              <option value="simulation">Simulation (no real calls)</option>
              <option value="live">Live</option>
            </Select>
          </Field>
          {form.mode === "live" && (
            <Field label="Agent" htmlFor="c-agent">
              {callable.length === 0 ? (
                <p className="text-sm text-amber-800">No agent on your account can call out yet. Use a simulation for now.</p>
              ) : (
                <Select id="c-agent" value={form.app_id || callable[0]?.app_id} onChange={(e) => set("app_id", e.target.value)}>
                  {callable.map((a) => (
                    <option key={a.id} value={a.app_id}>
                      {a.label || a.app_id}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Goal" htmlFor="c-goal">
              <Input id="c-goal" required value={form.goal} onChange={(e) => set("goal", e.target.value)} placeholder="Site visit booked" />
            </Field>
            <Field label="Stop after this many goals" htmlFor="c-target">
              <Input id="c-target" type="number" min={1} max={100000} required value={form.target_count} onChange={(e) => set("target_count", Number(e.target.value))} />
            </Field>
          </div>
          <Field label="Language" htmlFor="c-lang">
            <Select id="c-lang" value={form.language} onChange={(e) => set("language", e.target.value)}>
              {CAMPAIGN_LANGUAGES.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </Select>
          </Field>
          <Field label="Pitch" htmlFor="c-pitch" hint="What the agent offers, in one or two lines.">
            <Textarea id="c-pitch" className="min-h-[72px]" value={form.pitch} onChange={(e) => set("pitch", e.target.value)} placeholder="Villa plots on Outer Ring Road, free site visit this weekend" />
          </Field>
          {form.mode === "live" && (
            <div className="space-y-3 rounded-xl border bg-slate-50 p-4">
              <Field label="Call type" htmlFor="c-purpose" hint="Promotional calls need your DLT entity id and 140 or 1600 series caller id in Settings.">
                <Select id="c-purpose" value={form.purpose} onChange={(e) => set("purpose", e.target.value as CampaignCreate["purpose"])}>
                  <option value="service">Service or transactional</option>
                  <option value="promotional">Promotional</option>
                </Select>
              </Field>
              <label className="flex items-start gap-2 text-sm text-slate-700">
                <input type="checkbox" className="mt-1 h-4 w-4 accent-amber-600" checked={form.consent_confirmed} onChange={(e) => set("consent_confirmed", e.target.checked)} />
                I confirm this list is scrubbed against DND (NCPR) or every contact has opted in to calls.
              </label>
            </div>
          )}
          {create.isError && <Alert tone="error">{create.error.message}</Alert>}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={create.isPending || (form.mode === "live" && (!form.consent_confirmed || callable.length === 0))}>
              {create.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
              Create campaign
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function CampaignsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const campaigns = useQuery({ queryKey: campaignKeys.list, queryFn: campaignsApi.list, refetchInterval: 15_000 });
  const [creating, setCreating] = useState(false);
  const demo = useMutation({
    mutationFn: campaignsApi.demo,
    onSuccess: (c) => {
      void queryClient.invalidateQueries({ queryKey: campaignKeys.list });
      navigate(`/campaigns/${c.id}`);
    },
  });

  return (
    <div>
      <PageHeader
        title="Campaigns"
        description="Call a whole list of contacts. Calls run only between 9 am and 9 pm IST."
        actions={
          <>
            <Button variant="outline" onClick={() => demo.mutate()} disabled={demo.isPending}>
              {demo.isPending ? <Spinner className="mr-2 h-4 w-4" /> : <Sparkles className="mr-2 h-4 w-4" />}
              Try a demo
            </Button>
            <Button onClick={() => setCreating(true)}>
              <Plus className="mr-2 h-4 w-4" />
              New campaign
            </Button>
          </>
        }
      />
      {demo.isError && <Alert tone="error" className="mb-4">{demo.error.message}</Alert>}

      {campaigns.isLoading ? (
        <LoadingState label="Loading campaigns" />
      ) : campaigns.isError ? (
        <ErrorState error={campaigns.error} onRetry={() => campaigns.refetch()} />
      ) : !campaigns.data?.length ? (
        <EmptyState
          title="No campaigns yet"
          action={
            <Button onClick={() => demo.mutate()} disabled={demo.isPending}>
              <Sparkles className="mr-2 h-4 w-4" />
              Watch a demo campaign
            </Button>
          }
        >
          A demo calls 300 sample contacts in a simulation, so you can see how it works without dialing anyone.
        </EmptyState>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {campaigns.data.map((c) => {
            const pct = c.target_count ? (c.success_count / c.target_count) * 100 : 0;
            return (
              <Link key={c.id} to={`/campaigns/${c.id}`} className="rounded-2xl border bg-white p-5 shadow-sm transition hover:border-sangam-300">
                <div className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-sangam-50 text-sangam-700">
                      <Megaphone className="h-4 w-4" />
                    </div>
                    <div className="min-w-0">
                      <p className="truncate font-semibold text-slate-900">{c.name}</p>
                      <p className="text-xs text-muted-foreground">
                        {c.mode === "simulation" ? "Simulation" : "Live"} - {c.language} - created {formatDate(c.created_at)}
                      </p>
                    </div>
                  </div>
                  <Badge tone={statusTone(c.status)}>{titleCase(c.status)}</Badge>
                </div>
                <Progress className="mt-4" value={pct} />
                <div className="mt-2 flex justify-between text-xs text-muted-foreground">
                  <span>
                    {formatNumber(c.success_count)} of {formatNumber(c.target_count)} goals: {c.goal}
                  </span>
                  <span>{formatNumber(c.contacts_total)} contacts</span>
                </div>
                {c.hold_reason && <p className="mt-2 text-xs text-amber-800">{c.hold_reason}</p>}
              </Link>
            );
          })}
        </div>
      )}
      <CreateCampaignDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}
