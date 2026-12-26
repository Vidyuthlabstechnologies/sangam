import { useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  Brain,
  Check,
  ChevronDown,
  ChevronUp,
  MessageSquare,
  Phone,
  PhoneForwarded,
  PhoneOff,
  Plus,
  Rocket,
  RotateCcw,
  Save,
  Send,
  Sparkles,
  Trash2,
  Wrench,
} from "lucide-react";
import { Mascot } from "../components/Brand";
import { ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Field, Input, Label, Select, Textarea } from "../components/ui/input";
import { PreviewButton, useVoicePreview } from "../components/VoicePreview";
import { isApiError } from "../lib/api";
import {
  AGENT_LANGUAGES,
  DIRECTIONS,
  agentDrafts,
  agentKeys,
  agentsApi,
  isAgentApiMissing,
  toAgentInput,
  toAgentLanguage,
  type Agent,
  type AgentDirection,
  type AgentFact,
  type AgentInput,
  type AgentTemplate,
  type ChatReply,
  type ChatRole,
  type LocalDraft,
} from "../lib/agentsApi";
import { businessApi, businessKeys } from "../lib/businessApi";
import { connectorKeys, connectorsApi } from "../lib/connectorsApi";
import { titleCase } from "../lib/format";
import { toVoiceLanguage, voiceKeys, voiceLanguageLabel, voicesApi, type Voice } from "../lib/voicesApi";
import { cn } from "../lib/utils";

const STEPS = ["Describe your business", "Job, language and voice", "Test and publish"] as const;
const E164 = /^\+[1-9]\d{7,14}$/;

type Notice = { tone: "info" | "error" | "success" | "warning"; text: string } | null;

/** Loads what the builder needs, then mounts it with its starting values. */
export function AgentBuilderPage() {
  const { id: routeId } = useParams();
  const [params] = useSearchParams();
  const draftId = params.get("draft") ?? undefined;
  const initialStep = params.get("step") === "test" ? 2 : routeId ? 1 : 0;
  const business = useQuery({ queryKey: businessKeys.me, queryFn: businessApi.me, retry: false });
  const agent = useQuery({
    queryKey: agentKeys.one(routeId ?? ""),
    queryFn: () => agentsApi.get(routeId!),
    enabled: Boolean(routeId),
  });

  if (routeId && agent.isLoading) return <LoadingState label="Loading agent" />;
  if (routeId && agent.isError) return <ErrorState error={agent.error} onRetry={() => agent.refetch()} />;
  if (!routeId && business.isLoading) return <LoadingState label="Loading" />;

  return (
    <Builder
      key={routeId ?? draftId ?? "new"}
      agent={routeId ? agent.data ?? null : null}
      draft={draftId ? agentDrafts.get(draftId) ?? null : null}
      draftId={draftId}
      businessName={business.data?.business_name ?? ""}
      businessLanguage={toAgentLanguage(business.data?.primary_language) ?? "hi"}
      initialStep={initialStep}
    />
  );
}

function Builder({
  agent,
  draft,
  draftId,
  businessName,
  businessLanguage,
  initialStep,
}: {
  agent: Agent | null;
  draft: LocalDraft | null;
  draftId?: string;
  businessName: string;
  businessLanguage: string;
  initialStep: number;
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const [agentId, setAgentId] = useState<string | null>(agent?.id ?? null);
  const [saved, setSaved] = useState<Agent | null>(agent);
  const [form, setForm] = useState<AgentInput>(() =>
    agent ? toAgentInput(agent) : draft ? toAgentInput(draft) : { ...toAgentInput(null), language: businessLanguage },
  );
  const [description, setDescription] = useState(draft?.description ?? agent?.business_description ?? "");
  const [bizName, setBizName] = useState(agent?.business_name || businessName);
  const [written, setWritten] = useState(Boolean(agent || draft?.instructions));
  const [step, setStep] = useState(agent ? initialStep : Math.min(initialStep, 1));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<Notice>(() => (location.state as { notice?: Notice } | null)?.notice ?? null);

  const templates = useQuery({ queryKey: agentKeys.templates, queryFn: agentsApi.templates, staleTime: 10 * 60_000 });
  const connectors = useQuery({ queryKey: connectorKeys.list, queryFn: connectorsApi.list, retry: false });

  const set = <K extends keyof AgentInput>(key: K, value: AgentInput[K]) => setForm((f) => ({ ...f, [key]: value }));

  // ------------------------------------------------------------------ step 1: AI draft
  const writeDraft = useMutation({
    mutationFn: () =>
      agentsApi.draft({
        description: description.trim(),
        language: form.language,
        direction: form.direction,
        template: form.template && form.template !== "custom" ? form.template : undefined,
        business_name: bizName.trim() || undefined,
      }),
    onMutate: () => setNotice(null),
    onSuccess: (d) => {
      setForm((f) => {
        const merged = toAgentInput({ ...f, ...d, language: f.language, direction: f.direction });
        return { ...merged, name: f.name || merged.name || (bizName ? `${bizName} assistant` : "") };
      });
      setWritten(true);
      setNotice({ tone: "success", text: "We wrote your agent. Read it as if you were the caller and change anything that does not sound right." });
    },
    onError: (err) => {
      setWritten(true);
      setNotice(
        isAgentApiMissing(err)
          ? { tone: "info", text: "Automatic writing is coming online soon. Fill in the instructions below in your own words for now." }
          : { tone: "error", text: `${err instanceof Error ? err.message : "Writing failed"}. You can fill in the fields yourself.` },
      );
    },
  });

  function validate(s: number): boolean {
    const e: Record<string, string> = {};
    if (s >= 0) {
      if (!form.name.trim()) e.name = "Give the agent a name.";
      if (!form.instructions.trim()) e.instructions = "The agent needs instructions.";
      form.facts.forEach((f, i) => {
        if (f.label.trim() && !f.value.trim()) e[`fact${i}`] = "Add the value.";
      });
    }
    if (s >= 1) {
      if (form.transfer_number && !E164.test(form.transfer_number.trim())) {
        e.transfer_number = "Use the full number with country code, such as +919812345678.";
      }
      if (!Number.isFinite(form.max_call_seconds) || form.max_call_seconds < 30) e.max_call_seconds = "At least 30 seconds.";
    }
    setErrors(e);
    return Object.keys(e).length === 0;
  }

  function payload(): AgentInput {
    return {
      ...form,
      name: form.name.trim(),
      instructions: form.instructions.trim(),
      first_line: form.direction === "inbound" ? form.first_line : form.first_line?.trim() || null,
      greeting: form.direction === "outbound" ? form.greeting : form.greeting?.trim() || null,
      voice_id: form.voice_id?.trim() || null,
      transfer_number: form.transfer_number?.trim() || null,
      facts: form.facts.filter((f) => f.label.trim() && f.value.trim()).map((f) => ({ label: f.label.trim(), value: f.value.trim() })),
      extra_languages: form.extra_languages.filter((l) => l !== form.language),
      business_name: bizName.trim() || null,
      business_description: description.trim() || null,
    };
  }

  // ------------------------------------------------------------------ step 2: save
  const save = useMutation({
    mutationFn: (input: AgentInput) => (agentId ? agentsApi.update(agentId, input) : agentsApi.create(input)),
    onMutate: () => setNotice(null),
    onSuccess: (a) => {
      if (draftId) agentDrafts.remove(draftId);
      queryClient.setQueryData(agentKeys.one(a.id), a);
      void queryClient.invalidateQueries({ queryKey: agentKeys.list });
      void queryClient.invalidateQueries({ queryKey: agentKeys.prompt(a.id) });
      setSaved(a);
      setForm(toAgentInput(a));
      setStep(2);
      const done: Notice = { tone: "success", text: `Saved (version ${a.version}). Now try it out below.` };
      setNotice(done);
      if (!agentId) {
        setAgentId(a.id);
        navigate(`/agents/${encodeURIComponent(a.id)}/edit?step=test`, { replace: true, state: { notice: done } });
      }
    },
    onError: (err, input) => {
      const d = agentDrafts.save({ ...input, description }, draftId);
      setNotice(
        isAgentApiMissing(err)
          ? { tone: "info", text: "Agent saving is coming online soon. We kept this agent as a draft on this device so nothing is lost." }
          : { tone: "error", text: `${err instanceof Error ? err.message : "Saving failed"}. A copy is kept on this device.` },
      );
      if (!draftId && !agentId) navigate(`/agents/new?draft=${d.draft_id}`, { replace: true });
    },
  });

  function goNext() {
    if (step === 0) {
      if (!validate(0)) return;
      setStep(1);
    } else if (step === 1) {
      if (!validate(1)) return;
      save.mutate(payload());
    }
  }

  const maxStep = agentId ? 2 : 1;

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title={agentId ? form.name || "Edit agent" : "Build a voice agent"}
        description={agentId ? "Change anything, save, and test again before you publish." : "Three short steps. You can change everything later."}
        actions={
          saved ? (
            <div className="flex items-center gap-2">
              <Badge tone={saved.status === "live" ? "green" : "neutral"}>{saved.status === "live" ? "Live" : titleCase(saved.status)}</Badge>
              <span className="text-xs text-muted-foreground">Version {saved.version}</span>
            </div>
          ) : undefined
        }
      />

      <ol className="mb-6 grid grid-cols-3 gap-2">
        {STEPS.map((label, i) => (
          <li key={label}>
            <button
              type="button"
              disabled={i > maxStep || i === step}
              onClick={() => {
                if (i < step || i === 2 || validate(0)) setStep(i);
              }}
              className="flex w-full flex-col items-start gap-1.5 text-left disabled:cursor-default"
            >
              <span className={cn("h-1.5 w-full rounded-full", i <= step ? "bg-sangam-500" : "bg-slate-200")} />
              <span className={cn("hidden text-xs font-medium sm:block", i === step ? "text-slate-900" : "text-muted-foreground")}>
                {i + 1}. {label}
              </span>
            </button>
          </li>
        ))}
      </ol>
      <p className="mb-4 text-sm font-medium text-slate-900 sm:hidden">
        Step {step + 1} of 3: {STEPS[step]}
      </p>

      {notice && <Alert tone={notice.tone} className="mb-4">{notice.text}</Alert>}

      {step === 0 && (
        <DescribeStep
          form={form}
          set={set}
          setForm={setForm}
          description={description}
          setDescription={setDescription}
          bizName={bizName}
          setBizName={setBizName}
          written={written}
          onWrite={() => {
            if (description.trim().length < 15) {
              setErrors({ description: "Write a few lines about your business and what the calls are for." });
              return;
            }
            setErrors({});
            writeDraft.mutate();
          }}
          writing={writeDraft.isPending}
          onSkip={() => setWritten(true)}
          errors={errors}
          templates={templates.data?.templates ?? []}
        />
      )}

      {step === 1 && (
        <SetupStep
          form={form}
          set={set}
          setForm={setForm}
          errors={errors}
          templates={templates.data?.templates ?? []}
          templatesLoading={templates.isLoading}
          connectors={connectors.data ?? null}
          connectorsError={connectors.isError}
        />
      )}

      {step === 2 && agentId && saved && (
        <TestStep
          agent={saved}
          onPublished={(a) => {
            setSaved(a);
            queryClient.setQueryData(agentKeys.one(a.id), a);
            void queryClient.invalidateQueries({ queryKey: agentKeys.list });
            setNotice({ tone: "success", text: `${a.name} is live. It answers and makes calls on the lines bound to it.` });
          }}
        />
      )}

      <div className="mt-5 flex items-center justify-between gap-2">
        <Button variant="outline" onClick={() => (step === 0 ? navigate("/agents") : setStep(step - 1))}>
          <ArrowLeft className="mr-2 h-4 w-4" />
          {step === 0 ? "Cancel" : "Back"}
        </Button>
        <div className="flex gap-2">
          {!agentId && step > 0 && (
            <Button
              variant="ghost"
              className="hidden sm:inline-flex"
              onClick={() => {
                const d = agentDrafts.save({ ...payload(), description }, draftId);
                setNotice({ tone: "success", text: "Draft saved on this device." });
                if (!draftId) navigate(`/agents/new?draft=${d.draft_id}`, { replace: true });
              }}
            >
              Keep as draft
            </Button>
          )}
          {step === 0 && (
            <Button onClick={goNext} disabled={!written}>
              Next
              <ArrowRight className="ml-2 h-4 w-4" />
            </Button>
          )}
          {step === 1 && (
            <Button onClick={goNext} disabled={save.isPending}>
              {save.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <Save className="mr-2 h-4 w-4" />}
              Save and test
            </Button>
          )}
          {step === 2 && (
            <Button variant="outline" onClick={() => setStep(1)}>
              Change settings
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

// ==================================================================== step 1

function DescribeStep({
  form,
  set,
  setForm,
  description,
  setDescription,
  bizName,
  setBizName,
  written,
  onWrite,
  writing,
  onSkip,
  errors,
  templates,
}: {
  form: AgentInput;
  set: <K extends keyof AgentInput>(key: K, value: AgentInput[K]) => void;
  setForm: React.Dispatch<React.SetStateAction<AgentInput>>;
  description: string;
  setDescription: (v: string) => void;
  bizName: string;
  setBizName: (v: string) => void;
  written: boolean;
  onWrite: () => void;
  writing: boolean;
  onSkip: () => void;
  errors: Record<string, string>;
  templates: AgentTemplate[];
}) {
  const setFact = (i: number, patch: Partial<AgentFact>) =>
    setForm((f) => ({ ...f, facts: f.facts.map((x, j) => (j === i ? { ...x, ...patch } : x)) }));

  return (
    <div className="space-y-5">
      <Card>
        <CardContent className="space-y-5 pt-5 sm:pt-6">
          <Field label="Business name" htmlFor="biz">
            <Input id="biz" value={bizName} onChange={(e) => setBizName(e.target.value)} placeholder="Sri Sai Dental Clinic" />
          </Field>
          <Field
            label="Tell us about your business and the calls"
            htmlFor="description"
            error={errors.description}
            hint="In plain words: what you sell, your timings and prices, and what the agent should get done on a call."
          >
            <Textarea
              id="description"
              className="min-h-[140px]"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={
                "We are a dental clinic in Jayanagar, Bengaluru. Open 10 am to 8 pm, closed Sunday. Consultation Rs 500, cleaning Rs 1,200.\nThe agent should answer calls, book appointments and tell people how to reach us."
              }
            />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Main language" htmlFor="lang">
              <Select id="lang" value={form.language} onChange={(e) => set("language", e.target.value)}>
                {AGENT_LANGUAGES.map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.label} ({l.native})
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Job (optional)" htmlFor="tpl" hint="Leave it to us, or pick one now.">
              <Select id="tpl" value={form.template === "custom" ? "" : form.template} onChange={(e) => set("template", e.target.value || "custom")}>
                <option value="">Let Sangam choose</option>
                {templates
                  .filter((t) => t.id !== "custom")
                  .map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.title}
                    </option>
                  ))}
              </Select>
            </Field>
          </div>
          <div>
            <p className="text-sm font-medium text-slate-700">The agent</p>
            <div className="mt-2 grid gap-2 sm:grid-cols-3">
              {DIRECTIONS.map((d) => (
                <button
                  key={d.id}
                  type="button"
                  onClick={() => set("direction", d.id as AgentDirection)}
                  className={cn(
                    "rounded-lg border px-3 py-2.5 text-left text-sm transition",
                    form.direction === d.id ? "border-sangam-500 bg-sangam-50/60" : "hover:border-slate-300",
                  )}
                >
                  <span className="block font-semibold text-slate-900">{d.title}</span>
                  <span className="block text-xs text-muted-foreground">{d.summary}</span>
                </button>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={onWrite} disabled={writing}>
              {writing ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <Sparkles className="mr-2 h-4 w-4" />}
              {written ? "Write it again" : "Write my agent"}
            </Button>
            {!written && (
              <button type="button" className="text-sm font-medium text-sangam-700 hover:underline" onClick={onSkip}>
                I will write it myself
              </button>
            )}
          </div>
        </CardContent>
      </Card>

      {written && (
        <Card>
          <CardContent className="space-y-5 pt-5 sm:pt-6">
            <div className="flex items-start gap-3 rounded-xl bg-sangam-50/70 p-4">
              <Mascot pose="victory" className="h-14 w-14 shrink-0" alt="" />
              <p className="text-sm text-slate-700">
                This is what your agent is told. Prices and numbers the agent may say must be in the facts below; it will not make
                up others.
              </p>
            </div>
            <Field label="Agent name" htmlFor="name" error={errors.name}>
              <Input id="name" value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="Front desk" />
            </Field>
            {form.direction !== "outbound" && (
              <Field
                label="Greeting when it answers"
                htmlFor="greeting"
                hint="Leave empty for the standard greeting. It must say it is an AI, or Sangam adds that in front."
              >
                <Textarea id="greeting" className="min-h-[64px]" value={form.greeting ?? ""} onChange={(e) => set("greeting", e.target.value)} />
              </Field>
            )}
            {form.direction !== "inbound" && (
              <Field
                label="First line when it calls"
                htmlFor="first_line"
                hint="Leave empty for the standard opening. It must say it is an AI, or Sangam adds that in front."
              >
                <Textarea id="first_line" className="min-h-[64px]" value={form.first_line ?? ""} onChange={(e) => set("first_line", e.target.value)} />
              </Field>
            )}
            <Field label="Instructions" htmlFor="instructions" error={errors.instructions} hint="What the agent does, in plain words.">
              <Textarea id="instructions" className="min-h-[180px]" value={form.instructions} onChange={(e) => set("instructions", e.target.value)} />
            </Field>

            <div>
              <p className="text-sm font-medium text-slate-700">Facts</p>
              <p className="text-xs text-muted-foreground">Quoted word for word. The only prices and numbers the agent may say.</p>
              <div className="mt-2 space-y-2">
                {form.facts.map((f, i) => (
                  <div key={i} className="flex flex-col gap-2 sm:flex-row sm:items-start">
                    <Input
                      aria-label="Fact label"
                      className="sm:w-56"
                      value={f.label}
                      placeholder="Consultation fee"
                      onChange={(e) => setFact(i, { label: e.target.value })}
                    />
                    <div className="flex-1">
                      <Input aria-label="Fact value" value={f.value} placeholder="Rs 500" onChange={(e) => setFact(i, { value: e.target.value })} />
                      {errors[`fact${i}`] && <p className="mt-1 text-xs text-destructive">{errors[`fact${i}`]}</p>}
                    </div>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label="Remove fact"
                      onClick={() => setForm((x) => ({ ...x, facts: x.facts.filter((_, j) => j !== i) }))}
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                ))}
              </div>
              <Button
                variant="outline"
                size="sm"
                className="mt-2"
                onClick={() => setForm((x) => ({ ...x, facts: [...x.facts, { label: "", value: "" }] }))}
              >
                <Plus className="mr-2 h-4 w-4" />
                Add a fact
              </Button>
            </div>

            <Field label="Knowledge (optional)" htmlFor="knowledge" hint="Longer text: FAQs, policies, menu. The agent searches it during calls.">
              <Textarea id="knowledge" className="min-h-[120px]" value={form.knowledge} onChange={(e) => set("knowledge", e.target.value)} />
            </Field>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

// ==================================================================== step 2

/** Voice picker for the agent's main language: stock voices and this business's cloned voices, with a preview. */
function VoiceField({ language, value, onChange }: { language: string; value: string | null; onChange: (v: string | null) => void }) {
  const lang = toVoiceLanguage(language);
  const voices = useQuery({ queryKey: voiceKeys.list(lang), queryFn: () => voicesApi.list(lang), staleTime: 5 * 60_000, retry: 1 });
  const preview = useVoicePreview();
  const list = voices.data ?? [];
  const stock = list.filter((v) => v.kind !== "cloned");
  const cloned = list.filter((v) => v.kind === "cloned" && v.status === "ready");
  const listed = list.some((v) => v.id === value);
  const label = (v: Voice) => [v.name || v.id, v.gender ? titleCase(v.gender) : null, v.description].filter(Boolean).join(" - ");

  if (voices.isError) {
    return (
      <Field label="Voice" htmlFor="voice" hint="The voice list did not load. Enter a voice id from Sangam, or leave empty for the default voice.">
        <Input id="voice" value={value ?? ""} onChange={(e) => onChange(e.target.value.trim() || null)} placeholder="Default voice" />
      </Field>
    );
  }

  return (
    <div className="space-y-1.5">
      <Label htmlFor="voice">Voice</Label>
      <div className="flex gap-2">
        {voices.isLoading ? (
          <Input id="voice" disabled placeholder="Loading voices" />
        ) : (
          <Select
            id="voice"
            value={value ?? ""}
            onChange={(e) => {
              preview.stop();
              onChange(e.target.value || null);
            }}
          >
            <option value="">Default voice for the language</option>
            {value && !listed && <option value={value}>{value}</option>}
            {stock.length > 0 && (
              <optgroup label="Stock voices">
                {stock.map((v) => (
                  <option key={v.id} value={v.id}>
                    {label(v)}
                  </option>
                ))}
              </optgroup>
            )}
            {cloned.length > 0 && (
              <optgroup label="Your cloned voices">
                {cloned.map((v) => (
                  <option key={v.id} value={v.id}>
                    {label(v)}
                  </option>
                ))}
              </optgroup>
            )}
          </Select>
        )}
        <PreviewButton preview={preview} voiceId={value} language={lang} disabled={voices.isLoading} />
      </div>
      {preview.error ? (
        <p className="text-xs text-destructive">{preview.error}</p>
      ) : (
        <p className="text-xs text-muted-foreground">
          Pick a voice and press Play to hear a short line in {voiceLanguageLabel(lang)}.{" "}
          <Link to="/voices" className="font-medium text-sangam-700 hover:underline">
            Clone your own voice
          </Link>
        </p>
      )}
    </div>
  );
}

function SetupStep({
  form,
  set,
  setForm,
  errors,
  templates,
  templatesLoading,
  connectors,
  connectorsError,
}: {
  form: AgentInput;
  set: <K extends keyof AgentInput>(key: K, value: AgentInput[K]) => void;
  setForm: React.Dispatch<React.SetStateAction<AgentInput>>;
  errors: Record<string, string>;
  templates: AgentTemplate[];
  templatesLoading: boolean;
  connectors: { slug: string; name: string; status: string; live: boolean }[] | null;
  connectorsError: boolean;
}) {
  function chooseTemplate(t: AgentTemplate) {
    setForm((f) => ({
      ...f,
      template: t.id,
      instructions: f.instructions.trim() ? f.instructions : t.instructions || f.instructions,
      connectors: f.connectors.length ? f.connectors : t.suggested_connectors ?? [],
    }));
  }
  const toggle = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

  return (
    <Card>
      <CardContent className="space-y-6 pt-5 sm:pt-6">
        <div>
          <p className="text-sm font-medium text-slate-700">Job</p>
          {templatesLoading ? (
            <LoadingState className="py-4" />
          ) : (
            <div className="mt-2 grid gap-3 sm:grid-cols-2">
              {templates.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => chooseTemplate(t)}
                  className={cn(
                    "rounded-xl border p-4 text-left transition",
                    form.template === t.id ? "border-sangam-500 bg-sangam-50/60 ring-1 ring-sangam-300" : "hover:border-slate-300",
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className="font-semibold text-slate-900">{t.title}</p>
                    {form.template === t.id && <Check className="h-4 w-4 text-sangam-700" />}
                  </div>
                  <p className="mt-1 text-sm text-muted-foreground">{t.description}</p>
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Main language" htmlFor="s-lang">
            <Select id="s-lang" value={form.language} onChange={(e) => set("language", e.target.value)}>
              {AGENT_LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label} ({l.native})
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Direction" htmlFor="s-dir">
            <Select id="s-dir" value={form.direction} onChange={(e) => set("direction", e.target.value as AgentDirection)}>
              {DIRECTIONS.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.title}
                </option>
              ))}
            </Select>
          </Field>
        </div>

        <div>
          <p className="text-sm font-medium text-slate-700">Other languages</p>
          <p className="text-xs text-muted-foreground">The agent switches to these if the caller does.</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {AGENT_LANGUAGES.filter((l) => l.code !== form.language).map((l) => {
              const on = form.extra_languages.includes(l.code);
              return (
                <button
                  key={l.code}
                  type="button"
                  aria-pressed={on}
                  onClick={() => set("extra_languages", toggle(form.extra_languages, l.code))}
                  className={cn(
                    "rounded-full border px-3 py-1 text-sm transition",
                    on ? "border-sangam-500 bg-sangam-50 font-medium text-slate-900" : "text-slate-600 hover:border-slate-300",
                  )}
                >
                  {l.label}
                </button>
              );
            })}
          </div>
        </div>

        <VoiceField language={form.language} value={form.voice_id} onChange={(v) => set("voice_id", v)} />

        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Transfer to a person"
            htmlFor="transfer"
            error={errors.transfer_number}
            hint="When a caller asks for a person. Empty: the agent offers a call back."
          >
            <Input
              id="transfer"
              type="tel"
              inputMode="tel"
              value={form.transfer_number ?? ""}
              onChange={(e) => set("transfer_number", e.target.value || null)}
              placeholder="+919812345678"
            />
          </Field>
          <Field label="Longest call (seconds)" htmlFor="maxsec" error={errors.max_call_seconds}>
            <Input
              id="maxsec"
              type="number"
              min={30}
              step={30}
              value={Number.isFinite(form.max_call_seconds) ? form.max_call_seconds : ""}
              onChange={(e) => set("max_call_seconds", e.target.value === "" ? NaN : Number(e.target.value))}
            />
          </Field>
        </div>

        <Field label="When to hand over (optional)" htmlFor="handover" hint="Such as: complaints and anything about refunds.">
          <Textarea id="handover" className="min-h-[64px]" value={form.handover_rules} onChange={(e) => set("handover_rules", e.target.value)} />
        </Field>

        <label className="flex items-start gap-3 rounded-xl border p-4">
          <input
            type="checkbox"
            className="mt-1 h-4 w-4 accent-sangam-600"
            checked={form.record_calls}
            onChange={(e) => set("record_calls", e.target.checked)}
          />
          <span>
            <span className="block text-sm font-medium text-slate-900">Record calls</span>
            <span className="block text-xs text-muted-foreground">The agent tells the caller the call is recorded.</span>
          </span>
        </label>

        <div>
          <p className="text-sm font-medium text-slate-700">Apps this agent may use</p>
          {connectorsError ? (
            <p className="mt-1 text-xs text-muted-foreground">Connectors did not load. You can add them later.</p>
          ) : !connectors ? (
            <LoadingState className="py-4" />
          ) : connectors.length === 0 ? (
            <p className="mt-1 text-xs text-muted-foreground">No connectors available yet.</p>
          ) : (
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
              {connectors.map((c) => {
                const on = form.connectors.includes(c.slug);
                return (
                  <label key={c.slug} className={cn("flex items-center gap-3 rounded-lg border px-3 py-2.5 text-sm", on && "border-sangam-500 bg-sangam-50/60")}>
                    <input
                      type="checkbox"
                      className="h-4 w-4 accent-sangam-600"
                      checked={on}
                      onChange={() => set("connectors", toggle(form.connectors, c.slug))}
                    />
                    <span className="flex-1 font-medium text-slate-900">{c.name}</span>
                    {c.status === "active" ? (
                      <Badge tone="green">Connected</Badge>
                    ) : c.status === "expired" ? (
                      <Badge tone="amber">Reconnect</Badge>
                    ) : (
                      <Badge>Not connected</Badge>
                    )}
                  </label>
                );
              })}
            </div>
          )}
          <p className="mt-2 text-xs text-muted-foreground">An app works on calls only once it is connected on the Connectors page.</p>
        </div>
      </CardContent>
    </Card>
  );
}

// ==================================================================== step 3

interface Turn {
  role: ChatRole;
  text: string;
  tool_calls?: ChatReply["tool_calls"];
  action?: ChatReply["action"];
}

function short(v: unknown): string {
  if (v === null || v === undefined) return "";
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > 240 ? `${s.slice(0, 240)}...` : s;
}

function TestStep({ agent, onPublished }: { agent: Agent; onPublished: (a: Agent) => void }) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const [chatError, setChatError] = useState<string | null>(null);
  const [phone, setPhone] = useState("+91");
  const [callMsg, setCallMsg] = useState<Notice>(null);
  const [showPrompt, setShowPrompt] = useState(false);
  const ended = turns.some((t) => t.action === "end" || t.action === "transfer");

  const chat = useMutation({
    mutationFn: (msg: string) =>
      agentsApi.testChat(agent.id, { messages: turns.map(({ role, text }) => ({ role, text })), text: msg }),
    onMutate: () => setChatError(null),
    onSuccess: (r, msg) => {
      setTurns((t) => [...t, { role: "caller", text: msg }, { role: "agent", text: r.reply, tool_calls: r.tool_calls, action: r.action }]);
      setText("");
    },
    onError: (err) =>
      setChatError(isAgentApiMissing(err) ? "The chat test is coming online soon." : err instanceof Error ? err.message : "The agent did not answer."),
  });

  const callMe = useMutation({
    mutationFn: () => agentsApi.callMe(agent.id, phone.trim()),
    onMutate: () => setCallMsg(null),
    onSuccess: () => setCallMsg({ tone: "success", text: `Calling ${phone.trim()} now. Pick up to talk to your agent.` }),
    onError: (err) =>
      setCallMsg(
        isApiError(err, 503) || isAgentApiMissing(err)
          ? { tone: "info", text: "Phone test is coming online. Use the chat test for now." }
          : { tone: "error", text: err instanceof Error ? err.message : "The call did not start." },
      ),
  });

  const prompt = useQuery({
    queryKey: agentKeys.prompt(agent.id),
    queryFn: () => agentsApi.prompt(agent.id),
    enabled: showPrompt,
  });

  const publish = useMutation({
    mutationFn: () => agentsApi.publish(agent.id),
    onSuccess: onPublished,
  });

  function send() {
    const msg = text.trim();
    if (!msg || chat.isPending || ended) return;
    chat.mutate(msg);
  }

  const opening = agent.direction === "outbound" ? agent.first_line : agent.greeting ?? agent.first_line;

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2">
            <MessageSquare className="h-4 w-4 text-slate-500" />
            Chat with your agent
          </CardTitle>
          <CardDescription>Type as if you were the caller. The agent answers as it would on the phone, with the same tools.</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="max-h-[420px] min-h-[160px] space-y-3 overflow-y-auto rounded-xl border bg-slate-50/60 p-3">
            {opening && (
              <div className="max-w-[85%] rounded-xl bg-white px-3 py-2 text-sm text-slate-800 shadow-sm">
                <p className="text-[11px] font-medium text-muted-foreground">Agent opens with</p>
                {opening}
              </div>
            )}
            {turns.length === 0 && !opening && <p className="p-2 text-sm text-muted-foreground">Say hello to start.</p>}
            {turns.map((t, i) => (
              <div key={i} className={cn("flex", t.role === "caller" ? "justify-end" : "justify-start")}>
                <div
                  className={cn(
                    "max-w-[85%] rounded-xl px-3 py-2 text-sm shadow-sm",
                    t.role === "caller" ? "bg-sangam-600 text-white" : "bg-white text-slate-800",
                  )}
                >
                  <p className="whitespace-pre-wrap">{t.text}</p>
                  {t.tool_calls && t.tool_calls.length > 0 && (
                    <div className="mt-2 space-y-1 border-t pt-2">
                      {t.tool_calls.map((tc, j) => (
                        <div key={j} className="text-xs text-slate-600">
                          <span className="inline-flex items-center gap-1 font-medium text-slate-800">
                            <Wrench className="h-3 w-3" />
                            {titleCase(tc.name)}
                          </span>
                          {short(tc.arguments) && <span className="block font-mono text-[11px] text-slate-500">{short(tc.arguments)}</span>}
                          {short(tc.result) && <span className="block font-mono text-[11px] text-slate-500">{short(tc.result)}</span>}
                        </div>
                      ))}
                    </div>
                  )}
                  {t.action === "transfer" && (
                    <p className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-sky-700">
                      <PhoneForwarded className="h-3 w-3" />
                      Transfers the caller to a person
                    </p>
                  )}
                  {t.action === "end" && (
                    <p className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-slate-500">
                      <PhoneOff className="h-3 w-3" />
                      Ends the call
                    </p>
                  )}
                </div>
              </div>
            ))}
            {chat.isPending && (
              <div className="flex justify-start">
                <div className="flex items-center gap-2 rounded-xl bg-white px-3 py-2 text-sm text-muted-foreground shadow-sm">
                  <Spinner className="h-4 w-4" />
                  Thinking
                </div>
              </div>
            )}
          </div>
          {chatError && <Alert tone="error" className="mt-3">{chatError}</Alert>}
          <form
            className="mt-3 flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              send();
            }}
          >
            <Input
              aria-label="Your message"
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={ended ? "The call has ended. Start again to test more." : "Type what a caller would say"}
              disabled={ended}
            />
            <Button type="submit" disabled={!text.trim() || chat.isPending || ended} aria-label="Send">
              <Send className="h-4 w-4" />
            </Button>
            <Button
              type="button"
              variant="outline"
              aria-label="Start again"
              onClick={() => {
                setTurns([]);
                setChatError(null);
              }}
            >
              <RotateCcw className="h-4 w-4" />
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2">
            <Phone className="h-4 w-4 text-slate-500" />
            Call me
          </CardTitle>
          <CardDescription>The agent calls your phone so you can hear it.</CardDescription>
        </CardHeader>
        <CardContent>
          {callMsg && <Alert tone={callMsg.tone} className="mb-3">{callMsg.text}</Alert>}
          <form
            className="flex flex-col gap-2 sm:flex-row"
            onSubmit={(e) => {
              e.preventDefault();
              if (!E164.test(phone.trim())) {
                setCallMsg({ tone: "error", text: "Use the full number with country code, such as +919812345678." });
                return;
              }
              callMe.mutate();
            }}
          >
            <Input type="tel" inputMode="tel" aria-label="Your phone number" value={phone} onChange={(e) => setPhone(e.target.value)} className="sm:max-w-xs" />
            <Button type="submit" variant="outline" disabled={callMe.isPending}>
              {callMe.isPending ? <Spinner className="mr-2 h-4 w-4" /> : <Phone className="mr-2 h-4 w-4" />}
              Call me
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <button
            type="button"
            aria-expanded={showPrompt}
            className="flex w-full items-center justify-between text-left"
            onClick={() => setShowPrompt((s) => !s)}
          >
            <span>
              <span className="flex items-center gap-2 text-base font-semibold leading-tight text-slate-900">
                <Brain className="h-4 w-4 text-slate-500" />
                See how it thinks
              </span>
              <span className="mt-1 block text-sm text-muted-foreground">Exactly what the AI is told before each call.</span>
            </span>
            {showPrompt ? <ChevronUp className="h-5 w-5 text-slate-400" /> : <ChevronDown className="h-5 w-5 text-slate-400" />}
          </button>
        </CardHeader>
        {showPrompt && (
          <CardContent className="space-y-4">
            {prompt.isLoading ? (
              <LoadingState className="py-6" />
            ) : prompt.isError ? (
              <ErrorState error={prompt.error} onRetry={() => prompt.refetch()} className="py-6" />
            ) : prompt.data ? (
              <>
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Opening line</p>
                  <p className="mt-1 text-sm text-slate-800">{prompt.data.opening_line || "-"}</p>
                </div>
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Instructions to the AI</p>
                  <pre className="mt-1 max-h-[360px] overflow-auto whitespace-pre-wrap rounded-xl border bg-slate-50 p-3 font-mono text-xs leading-relaxed text-slate-800">
                    {prompt.data.system_prompt}
                  </pre>
                </div>
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Tools it can use</p>
                  <ul className="mt-1 space-y-1.5">
                    {(prompt.data.tools ?? []).map((t, i) => {
                      const tool = t as { name?: string; description?: string; function?: { name?: string; description?: string } };
                      const name = tool.function?.name ?? tool.name ?? `tool ${i + 1}`;
                      const desc = tool.function?.description ?? tool.description;
                      return (
                        <li key={`${name}-${i}`} className="text-sm">
                          <span className="font-medium text-slate-900">{titleCase(name)}</span>
                          {desc && <span className="text-muted-foreground"> - {desc}</span>}
                        </li>
                      );
                    })}
                    {!prompt.data.tools?.length && <li className="text-sm text-muted-foreground">None</li>}
                  </ul>
                </div>
              </>
            ) : null}
          </CardContent>
        )}
      </Card>

      <Card>
        <CardContent className="flex flex-col gap-3 pt-5 sm:flex-row sm:items-center sm:justify-between sm:pt-6">
          <div>
            <p className="font-semibold text-slate-900">{agent.status === "live" ? "This agent is live" : "Ready to go live?"}</p>
            <p className="text-sm text-muted-foreground">
              {agent.status === "live"
                ? "Saved changes apply to the next call."
                : "Publishing lets the agent take and make real calls on the lines bound to it."}
            </p>
            {publish.isError && (
              <p className="mt-1 text-sm text-red-700">{publish.error instanceof Error ? publish.error.message : "Publishing failed."}</p>
            )}
          </div>
          {agent.status !== "live" && (
            <Button onClick={() => publish.mutate()} disabled={publish.isPending}>
              {publish.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <Rocket className="mr-2 h-4 w-4" />}
              Publish
            </Button>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
