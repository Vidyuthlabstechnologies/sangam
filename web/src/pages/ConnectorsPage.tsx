import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, CheckCircle2, ExternalLink, Plug, RefreshCw, Save, Unplug } from "lucide-react";
import { EmptyState, ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge, type BadgeTone } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Field, Input, Select } from "../components/ui/input";
import { agentKeys, agentsApi } from "../lib/agentsApi";
import {
  BUSINESS_DEFAULT_AGENT,
  connectorKeys,
  connectorsApi,
  reserveTab,
  type AgentAction,
  type AgentActionChoice,
  type Connector,
  type ConnectorStatus,
} from "../lib/connectorsApi";
import { formatDateTime, titleCase } from "../lib/format";

type Notice = { tone: "success" | "error" | "info" | "warning"; text: string } | null;

const STATUS: Record<ConnectorStatus, { label: string; tone: BadgeTone }> = {
  active: { label: "Connected", tone: "green" },
  pending: { label: "Finishing sign-in", tone: "amber" },
  expired: { label: "Reconnect", tone: "amber" },
  failed: { label: "Failed", tone: "red" },
  not_connected: { label: "Not connected", tone: "neutral" },
};

const PHASE_LABEL: Record<string, string> = { live: "During the call", after_call: "After the call" };

function ConnectorCard({
  c,
  waiting,
  busy,
  onConnect,
  onCheck,
  onDisconnect,
}: {
  c: Connector;
  waiting: boolean;
  busy: boolean;
  onConnect: () => void;
  onCheck: () => void;
  onDisconnect: () => void;
}) {
  const st = STATUS[c.status] ?? STATUS.not_connected;
  const showCheck = waiting || c.status === "pending";
  return (
    <Card>
      <CardContent className="flex h-full flex-col pt-5 sm:pt-6">
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center overflow-hidden rounded-xl bg-slate-100 text-slate-700">
              {c.logo_url ? <img src={c.logo_url} alt="" className="h-7 w-7 object-contain" /> : <Plug className="h-5 w-5" />}
            </div>
            <div className="min-w-0">
              <p className="truncate font-semibold text-slate-900">{c.name}</p>
              {c.category && <p className="text-xs text-muted-foreground">{titleCase(c.category)}</p>}
            </div>
          </div>
          <div className="flex flex-col items-end gap-1">
            <Badge tone={st.tone}>
              {c.status === "active" && <CheckCircle2 className="h-3 w-3" />}
              {st.label}
            </Badge>
            {!c.live && <Badge tone="blue">Demo mode</Badge>}
          </div>
        </div>
        {c.description && <p className="mt-3 text-sm text-slate-600">{c.description}</p>}
        {c.connected_account && c.status === "active" && (
          <p className="mt-2 text-xs text-slate-700">
            Signed in as <span className="font-medium">{c.connected_account}</span>
          </p>
        )}
        {c.setup_note && (
          <Alert tone="info" className="mt-3 p-3">
            {c.setup_note}
          </Alert>
        )}
        {c.actions.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-1.5">
            {c.actions.map((a) => (
              <span key={a.key} className="rounded-md bg-slate-50 px-2 py-0.5 text-xs text-slate-600" title={PHASE_LABEL[a.phase] ?? a.phase}>
                {a.title}
              </span>
            ))}
          </div>
        )}
        <div className="mt-auto flex flex-wrap items-center justify-end gap-2 pt-5">
          {showCheck && (
            <Button variant="outline" size="sm" disabled={busy} onClick={onCheck}>
              {busy ? <Spinner className="mr-2 h-4 w-4" /> : <RefreshCw className="mr-2 h-4 w-4" />}
              I have finished connecting
            </Button>
          )}
          {c.status === "active" ? (
            <Button variant="outline" size="sm" disabled={busy} onClick={onDisconnect}>
              <Unplug className="mr-2 h-4 w-4" />
              Disconnect
            </Button>
          ) : (
            <Button size="sm" disabled={busy} onClick={onConnect}>
              {busy && !showCheck ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <ExternalLink className="mr-2 h-4 w-4" />}
              {c.status === "expired" ? "Reconnect" : c.status === "failed" ? "Try again" : showCheck ? "Open sign-in again" : "Connect"}
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

/** Editable copy of one agent's action choices. Remounted (by key) when the server data changes. */
function ActionsEditor({ agentId, actions }: { agentId: string; actions: AgentAction[] }) {
  const queryClient = useQueryClient();
  const [choices, setChoices] = useState<Record<string, AgentActionChoice>>(() =>
    Object.fromEntries(
      actions.map((a) => [
        a.key,
        {
          key: a.key,
          enabled: a.enabled,
          settings: Object.fromEntries(a.setting_fields.map((f) => [f.key, a.settings?.[f.key] ?? f.default ?? ""])),
        },
      ]),
    ),
  );
  const [notice, setNotice] = useState<Notice>(null);

  const save = useMutation({
    mutationFn: () =>
      connectorsApi.saveAgentActions(
        agentId,
        Object.values(choices).map((c) => ({
          ...c,
          settings: Object.fromEntries(Object.entries(c.settings).filter(([, v]) => v !== "" && v !== null && v !== undefined)),
        })),
      ),
    onMutate: () => setNotice(null),
    onSuccess: (out) => {
      queryClient.setQueryData(connectorKeys.actions(agentId), out);
      setNotice({ tone: "success", text: "Actions saved." });
    },
    onError: (err) => setNotice({ tone: "error", text: err instanceof Error ? err.message : "Saving failed." }),
  });

  if (actions.length === 0) {
    return <p className="text-sm text-muted-foreground">Connect an app above to choose what the agent can do with it.</p>;
  }

  const bySlug = actions.reduce<Record<string, AgentAction[]>>((acc, a) => {
    (acc[a.slug] ??= []).push(a);
    return acc;
  }, {});

  const set = (key: string, patch: Partial<AgentActionChoice>) =>
    setChoices((c) => ({ ...c, [key]: { ...c[key], ...patch } }));

  return (
    <div className="space-y-5">
      {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}
      {Object.entries(bySlug).map(([slug, list]) => (
        <div key={slug}>
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{titleCase(slug)}</p>
          <div className="divide-y rounded-xl border">
            {list.map((a) => {
              const choice = choices[a.key];
              const blocked = !a.available || !a.connected;
              return (
                <div key={a.key} className="p-4">
                  <label className="flex items-start gap-3">
                    <input
                      type="checkbox"
                      className="mt-1 h-4 w-4 accent-sangam-600"
                      checked={choice?.enabled ?? false}
                      disabled={blocked && !choice?.enabled}
                      onChange={(e) => set(a.key, { enabled: e.target.checked })}
                    />
                    <span className="flex-1">
                      <span className="flex flex-wrap items-center gap-2">
                        <span className="font-medium text-slate-900">{a.title}</span>
                        <Badge tone={a.phase === "live" ? "blue" : "neutral"}>{PHASE_LABEL[a.phase] ?? a.phase}</Badge>
                      </span>
                      {!a.connected && <span className="mt-0.5 block text-xs text-amber-700">Connect {titleCase(slug)} first.</span>}
                      {a.connected && !a.available && <span className="mt-0.5 block text-xs text-muted-foreground">Not available yet.</span>}
                      {a.missing_settings.length > 0 && choice?.enabled && (
                        <span className="mt-0.5 block text-xs text-amber-700">Needs: {a.missing_settings.join(", ")}</span>
                      )}
                    </span>
                  </label>
                  {choice?.enabled && a.setting_fields.length > 0 && (
                    <div className="mt-3 grid gap-3 pl-7 sm:grid-cols-2">
                      {a.setting_fields.map((f) => (
                        <Field key={f.key} label={f.required ? `${f.label} (required)` : f.label} htmlFor={`${a.key}-${f.key}`}>
                          <Input
                            id={`${a.key}-${f.key}`}
                            value={String(choice.settings[f.key] ?? "")}
                            placeholder={f.default !== null && f.default !== undefined ? String(f.default) : undefined}
                            onChange={(e) => set(a.key, { settings: { ...choice.settings, [f.key]: e.target.value } })}
                          />
                        </Field>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ))}
      <div className="flex justify-end">
        <Button onClick={() => save.mutate()} disabled={save.isPending}>
          {save.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <Save className="mr-2 h-4 w-4" />}
          Save actions
        </Button>
      </div>
    </div>
  );
}

function AgentActionsCard() {
  const agents = useQuery({ queryKey: agentKeys.list, queryFn: agentsApi.list, retry: false });
  const [agentId, setAgentId] = useState<string>(BUSINESS_DEFAULT_AGENT);
  const actions = useQuery({ queryKey: connectorKeys.actions(agentId), queryFn: () => connectorsApi.agentActions(agentId) });

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle>Agent actions</CardTitle>
        <CardDescription>
          Choose what each agent may do with your connected apps. Agents without their own choice use the business default.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <Field label="Agent" htmlFor="actions-agent" className="max-w-sm">
          <Select id="actions-agent" value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            <option value={BUSINESS_DEFAULT_AGENT}>Business default (all agents)</option>
            {(agents.data ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name || "Untitled agent"}
              </option>
            ))}
          </Select>
        </Field>
        {actions.isLoading ? (
          <LoadingState className="py-6" label="Loading actions" />
        ) : actions.isError ? (
          <ErrorState error={actions.error} onRetry={() => actions.refetch()} className="py-6" />
        ) : (
          <ActionsEditor key={`${agentId}:${actions.dataUpdatedAt}`} agentId={agentId} actions={actions.data ?? []} />
        )}
      </CardContent>
    </Card>
  );
}

function ActivityCard() {
  const activity = useQuery({ queryKey: connectorKeys.activity, queryFn: () => connectorsApi.activity(20), refetchInterval: 30_000 });
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-slate-500" />
          Recent activity
        </CardTitle>
        <CardDescription>The last 20 things your agents did in connected apps.</CardDescription>
      </CardHeader>
      <CardContent>
        {activity.isLoading ? (
          <LoadingState className="py-6" />
        ) : activity.isError ? (
          <ErrorState error={activity.error} onRetry={() => activity.refetch()} className="py-6" />
        ) : !activity.data?.length ? (
          <p className="text-sm text-muted-foreground">Nothing yet. Actions show here after your agents use them on calls.</p>
        ) : (
          <ul className="divide-y">
            {activity.data.map((a) => (
              <li key={a.id} className="flex flex-col gap-1 py-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
                <div className="min-w-0">
                  <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-900">
                    {titleCase(a.action)}
                    {a.simulated && <Badge tone="blue">Demo</Badge>}
                    <span className="text-xs font-normal text-muted-foreground">{PHASE_LABEL[a.phase] ?? a.phase}</span>
                  </p>
                  {a.summary && <p className="mt-0.5 text-sm text-slate-600">{a.summary}</p>}
                  {a.error && <p className="mt-0.5 text-sm text-red-700">{a.error}</p>}
                </div>
                <div className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                  <Badge tone={a.status === "done" ? "green" : a.status === "failed" || a.status === "not_allowed" ? "red" : "amber"}>
                    {titleCase(a.status)}
                  </Badge>
                  <span>{formatDateTime(a.at)}</span>
                  {typeof a.seconds === "number" && <span>{a.seconds.toFixed(1)} s</span>}
                </div>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

export function ConnectorsPage() {
  const queryClient = useQueryClient();
  const connectors = useQuery({ queryKey: connectorKeys.list, queryFn: connectorsApi.list });
  const [notice, setNotice] = useState<Notice>(null);
  const [busy, setBusy] = useState<string | null>(null);
  /** Slugs whose sign-in tab we opened and have not seen finish. */
  const [waiting, setWaiting] = useState<string[]>([]);

  function putConnector(updated: Connector) {
    queryClient.setQueryData<Connector[]>(connectorKeys.list, (old) => old?.map((c) => (c.slug === updated.slug ? updated : c)));
  }

  async function check(slugs: string[], manual: boolean) {
    for (const slug of slugs) {
      if (manual) setBusy(slug);
      try {
        const c = await connectorsApi.refresh(slug);
        putConnector(c);
        if (c.status === "active") {
          setWaiting((w) => w.filter((x) => x !== slug));
          setNotice({ tone: "success", text: `${c.name} is connected.` });
          void queryClient.invalidateQueries({ queryKey: ["connectors", "actions"] });
        } else if (c.status === "failed") {
          setWaiting((w) => w.filter((x) => x !== slug));
          setNotice({ tone: "error", text: `${c.name} did not connect. Try again.` });
        } else if (manual) {
          setNotice({ tone: "info", text: `${c.name} is not connected yet. Finish signing in on the other tab, then try again.` });
        }
      } catch (err) {
        if (manual) setNotice({ tone: "error", text: err instanceof Error ? err.message : "Checking failed." });
      } finally {
        if (manual) setBusy(null);
      }
    }
  }

  // When the user comes back from the sign-in tab, ask the server to re-check.
  const checkRef = useRef(check);
  const pendingRef = useRef<string[]>([]);
  useEffect(() => {
    checkRef.current = check;
    const serverPending = (connectors.data ?? []).filter((c) => c.status === "pending").map((c) => c.slug);
    pendingRef.current = Array.from(new Set([...waiting, ...serverPending]));
  });
  useEffect(() => {
    const onFocus = () => {
      if (document.visibilityState === "hidden") return;
      if (pendingRef.current.length) void checkRef.current(pendingRef.current, false);
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onFocus);
    };
  }, []);

  // The sign-in tab lands back here with ?slug=&status= (a hint only): re-check that app.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const slug = params.get("slug");
    if (!slug) return;
    window.history.replaceState(null, "", window.location.pathname);
    void checkRef.current([slug], false);
  }, []);

  async function connect(c: Connector) {
    const tab = reserveTab();
    setBusy(c.slug);
    setNotice(null);
    try {
      const out = await connectorsApi.connect(c.slug);
      if (out.redirect_url) {
        const opened = tab.go(out.redirect_url);
        setWaiting((w) => (w.includes(c.slug) ? w : [...w, c.slug]));
        setNotice(
          opened
            ? { tone: "info", text: `Finish signing in to ${c.name} on the new tab. Come back here when you are done.` }
            : { tone: "warning", text: `Your browser blocked the sign-in tab. Allow pop-ups for this site and press Connect again.` },
        );
      } else {
        tab.close();
        await check([c.slug], false);
        void queryClient.invalidateQueries({ queryKey: connectorKeys.list });
      }
    } catch (err) {
      tab.close();
      setNotice({ tone: "error", text: `Could not connect ${c.name}: ${err instanceof Error ? err.message : "unknown error"}` });
    } finally {
      setBusy(null);
    }
  }

  const disconnect = useMutation({
    mutationFn: (c: Connector) => connectorsApi.disconnect(c.slug),
    onMutate: (c) => setBusy(c.slug),
    onSuccess: (_r, c) => {
      setNotice({ tone: "success", text: `${c.name} is disconnected.` });
      void queryClient.invalidateQueries({ queryKey: connectorKeys.all });
    },
    onError: (err, c) => setNotice({ tone: "error", text: `Could not disconnect ${c.name}: ${err.message}` }),
    onSettled: () => setBusy(null),
  });

  const anyDemo = connectors.data?.some((c) => !c.live);

  return (
    <div>
      <PageHeader
        title="Connectors"
        description="Let your agents book, look up and record things in the apps you already use, during and after each call."
      />
      <div className="space-y-3">
        {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}
        {anyDemo && (
          <Alert tone="info">
            Apps marked Demo mode are simulated: actions are shown in activity but nothing real is touched.
          </Alert>
        )}
      </div>

      <div className="mt-4 space-y-6">
        {connectors.isLoading ? (
          <LoadingState label="Loading connectors" />
        ) : connectors.isError ? (
          <ErrorState error={connectors.error} onRetry={() => connectors.refetch()} />
        ) : !connectors.data?.length ? (
          <EmptyState title="No connectors available yet">New apps are added regularly.</EmptyState>
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            {connectors.data.map((c) => (
              <ConnectorCard
                key={c.slug}
                c={c}
                waiting={waiting.includes(c.slug)}
                busy={busy === c.slug}
                onConnect={() => void connect(c)}
                onCheck={() => void check([c.slug], true)}
                onDisconnect={() => disconnect.mutate(c)}
              />
            ))}
          </div>
        )}

        <AgentActionsCard />
        <ActivityCard />
      </div>
    </div>
  );
}
