import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Bot, FileText, Pencil, Phone, Plus, Trash2 } from "lucide-react";
import { EmptyState, ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge, type BadgeTone } from "../components/ui/badge";
import { Button, LinkButton } from "../components/ui/button";
import { Card, CardContent } from "../components/ui/card";
import { Dialog, DialogContent } from "../components/ui/dialog";
import {
  agentDrafts,
  agentKeys,
  agentsApi,
  languageLabel,
  templateTitle,
  type Agent,
  type LocalDraft,
} from "../lib/agentsApi";
import { formatDateTime } from "../lib/format";

const STATUS: Record<string, { label: string; tone: BadgeTone }> = {
  live: { label: "Live", tone: "green" },
  draft: { label: "Draft", tone: "neutral" },
  archived: { label: "Archived", tone: "neutral" },
};

const DIRECTION_LABEL: Record<string, string> = { inbound: "Answers calls", outbound: "Makes calls", both: "Answers and makes calls" };

export function AgentsPage() {
  const queryClient = useQueryClient();
  const bound = useQuery({ queryKey: agentKeys.bound, queryFn: agentsApi.listBound, retry: false });
  const agents = useQuery({ queryKey: agentKeys.list, queryFn: agentsApi.list });
  const [drafts, setDrafts] = useState<LocalDraft[]>(() => agentDrafts.list());
  const [toArchive, setToArchive] = useState<Agent | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const archive = useMutation({
    mutationFn: (a: Agent) => agentsApi.archive(a.id),
    onSuccess: (_r, a) => {
      setToArchive(null);
      setNotice({ tone: "success", text: `${a.name} is archived. Its call history stays.` });
      void queryClient.invalidateQueries({ queryKey: agentKeys.list });
    },
    onError: (err) => {
      setToArchive(null);
      setNotice({ tone: "error", text: err instanceof Error ? err.message : "Archiving failed." });
    },
  });

  const archivedList = useQuery({ queryKey: [...agentKeys.list, "archived"], queryFn: agentsApi.archived, retry: false });
  const restore = useMutation({
    mutationFn: (a: Agent) => agentsApi.restore(a.id),
    onSuccess: (a) => {
      setNotice({ tone: "success", text: `${a.name} is back as a draft. Publish it again when it is ready.` });
      void queryClient.invalidateQueries({ queryKey: agentKeys.list });
    },
    onError: (err) => setNotice({ tone: "error", text: err instanceof Error ? err.message : "Restoring failed." }),
  });

  const built = agents.data ?? [];
  const nothing = !agents.isLoading && built.length === 0 && (bound.data?.length ?? 0) === 0 && drafts.length === 0;

  return (
    <div>
      <PageHeader
        title="Voice agents"
        description="Agents speak for your business on calls. Describe your business, test the agent, then publish it."
        actions={
          <LinkButton to="/agents/new">
            <Plus className="mr-2 h-4 w-4" />
            New agent
          </LinkButton>
        }
      />
      {notice && <Alert tone={notice.tone} className="mb-4">{notice.text}</Alert>}

      {agents.isLoading ? (
        <LoadingState label="Loading agents" />
      ) : agents.isError ? (
        <ErrorState error={agents.error} onRetry={() => agents.refetch()} />
      ) : nothing ? (
        <EmptyState
          title="Build your first agent"
          action={
            <LinkButton to="/agents/new">
              <Bot className="mr-2 h-4 w-4" />
              Start the builder
            </LinkButton>
          }
        >
          Describe your business in a few lines. We write the agent, you test it by chat, then publish.
        </EmptyState>
      ) : (
        <div className="space-y-8">
          {built.length > 0 && (
            <section>
              <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-500">Your agents</h2>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {built.map((a) => {
                  const st = STATUS[a.status] ?? STATUS.draft;
                  return (
                    <Card key={a.id}>
                      <CardContent className="flex h-full flex-col pt-5 sm:pt-6">
                        <div className="flex items-start justify-between gap-2">
                          <p className="font-semibold text-slate-900">{a.name || "Untitled agent"}</p>
                          <Badge tone={st.tone}>{st.label}</Badge>
                        </div>
                        <p className="mt-1 text-sm text-muted-foreground">
                          {templateTitle(a.template)} - {languageLabel(a.language)}
                          {a.extra_languages?.length ? ` + ${a.extra_languages.length}` : ""}
                        </p>
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          {DIRECTION_LABEL[a.direction] ?? a.direction} - version {a.version}
                        </p>
                        {(a.greeting || a.first_line) && (
                          <p className="mt-3 line-clamp-2 text-sm text-slate-700">&ldquo;{a.greeting || a.first_line}&rdquo;</p>
                        )}
                        <div className="mt-auto flex gap-2 pt-4">
                          <LinkButton to={`/agents/${encodeURIComponent(a.id)}/edit`} size="sm" variant="outline">
                            <Pencil className="mr-2 h-4 w-4" />
                            Edit and test
                          </LinkButton>
                          <Button size="sm" variant="ghost" aria-label={`Archive ${a.name}`} onClick={() => setToArchive(a)}>
                            <Archive className="h-4 w-4" />
                          </Button>
                        </div>
                      </CardContent>
                    </Card>
                  );
                })}
              </div>
            </section>
          )}

          {drafts.length > 0 && (
            <section>
              <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-500">Drafts on this device</h2>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {drafts.map((d) => (
                  <Card key={d.draft_id}>
                    <CardContent className="pt-5 sm:pt-6">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <FileText className="h-4 w-4 text-slate-400" />
                          <p className="font-semibold text-slate-900">{d.name || "Untitled agent"}</p>
                        </div>
                        <Badge>Not saved</Badge>
                      </div>
                      <p className="mt-1 text-sm text-muted-foreground">
                        {templateTitle(d.template)} - {languageLabel(d.language)}
                      </p>
                      <p className="mt-1 text-xs text-muted-foreground">Saved {formatDateTime(d.saved_at)}</p>
                      <div className="mt-4 flex gap-2">
                        <LinkButton to={`/agents/new?draft=${d.draft_id}`} size="sm" variant="outline">
                          Continue
                        </LinkButton>
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label="Delete draft"
                          onClick={() => {
                            agentDrafts.remove(d.draft_id);
                            setDrafts(agentDrafts.list());
                          }}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                    </CardContent>
                  </Card>
                ))}
              </div>
            </section>
          )}

          {agents.data === null && (
            <p className="text-sm text-muted-foreground">
              Agent saving is coming online soon. Agents you build are kept as drafts on this device until then.
            </p>
          )}

          {bound.data && bound.data.length > 0 && (
            <section>
              <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-slate-500">Set up by Sangam</h2>
              <p className="mb-3 text-xs text-muted-foreground">Agents our team connected to your phone line.</p>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {bound.data.map((a) => (
                  <Card key={a.id}>
                    <CardContent className="pt-5 sm:pt-6">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sangam-50 text-sangam-700">
                          <Bot className="h-5 w-5" />
                        </div>
                        <Badge tone={a.can_call_out ? "green" : "amber"}>{a.can_call_out ? "Ready to call" : "Inbound only"}</Badge>
                      </div>
                      <p className="mt-3 font-semibold text-slate-900">{a.label || "Voice agent"}</p>
                      <p className="mt-1 truncate font-mono text-xs text-muted-foreground" title={a.app_id}>
                        {a.app_id}
                        {a.app_version ? ` v${a.app_version}` : ""}
                      </p>
                      {a.agent_phone_number && (
                        <p className="mt-3 flex items-center gap-1.5 text-sm text-slate-700">
                          <Phone className="h-4 w-4 text-slate-400" />
                          {a.agent_phone_number}
                        </p>
                      )}
                      <div className="mt-4">
                        <LinkButton to={`/calls?agent=${encodeURIComponent(a.app_id)}`} variant="outline" size="sm">
                          See calls
                        </LinkButton>
                      </div>
                    </CardContent>
                  </Card>
                ))}
              </div>
            </section>
          )}
        </div>
      )}

      {(archivedList.data?.length ?? 0) > 0 && (
        <section className="mt-8">
          <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-slate-500">Archived</h2>
          <div className="space-y-2">
            {archivedList.data!.map((a) => (
              <Card key={a.id}>
                <CardContent className="flex items-center justify-between gap-3 py-3">
                  <div className="min-w-0">
                    <p className="truncate font-medium text-slate-800">{a.name}</p>
                    <p className="text-xs text-slate-500">Archived {formatDateTime(a.updated_at)}</p>
                  </div>
                  <Button variant="outline" size="sm" onClick={() => restore.mutate(a)} disabled={restore.isPending}>
                    <ArchiveRestore className="mr-2 h-4 w-4" />
                    Restore
                  </Button>
                </CardContent>
              </Card>
            ))}
          </div>
        </section>
      )}

      <Dialog open={Boolean(toArchive)} onOpenChange={(o) => !o && setToArchive(null)}>
        {toArchive && (
          <DialogContent
            title={`Archive ${toArchive.name}?`}
            description="The agent stops taking and making calls. Its call history stays."
          >
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" onClick={() => setToArchive(null)}>
                Keep it
              </Button>
              <Button variant="destructive" onClick={() => archive.mutate(toArchive)} disabled={archive.isPending}>
                {archive.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
                Archive
              </Button>
            </div>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}
