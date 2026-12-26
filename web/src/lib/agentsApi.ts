/**
 * Voice agent API client. Contract: docs/contracts/AGENT_API.md (AI brain thread).
 *
 * - GET  /voice-agents/agents : agents an admin bound to this business (older Samvaad path).
 * - /agents...                : agents the business builds itself (3-step builder).
 *
 * The /agents routes may not be deployed everywhere yet. Calls that hit
 * 404/405/501 resolve to null (or throw an error `isAgentApiMissing` spots) so
 * the builder can fall back to drafts kept in localStorage.
 */
import { http, isApiError } from "./api";

/** An agent an admin bound to this business (`BindingOut` on the backend). */
export interface BoundAgent {
  id: string;
  tenant_id: string;
  app_id: string;
  app_version: number | null;
  label: string;
  agent_phone_number: string | null;
  can_call_out: boolean;
}

export type AgentTemplateId =
  | "receptionist"
  | "lead_qualifier"
  | "appointment"
  | "collections"
  | "survey"
  | "order_status"
  | "custom";

export type AgentDirection = "inbound" | "outbound" | "both";
export type AgentStatus = "draft" | "live" | "archived";

export interface AgentFact {
  label: string;
  value: string;
}

/** An agent as the backend stores it. */
export interface Agent {
  id: string;
  tenant_id: string;
  name: string;
  business_name?: string | null;
  /** What the owner wrote in step 1; lets the builder redraft later. */
  business_description?: string | null;
  template: AgentTemplateId | string;
  direction: AgentDirection;
  /** Short code: hi en te ta kn ml mr gu bn pa od. */
  language: string;
  extra_languages: string[];
  instructions: string;
  /** Outbound opening. null = default in the language. */
  first_line: string | null;
  /** Inbound opening. null = default in the language. */
  greeting: string | null;
  /** From GET /voices. null = engine default. */
  voice_id: string | null;
  voice_settings: Record<string, unknown>;
  facts: AgentFact[];
  knowledge: string;
  /** Connector slugs from GET /connectors. */
  connectors: string[];
  /** E.164. null = offer a callback instead. */
  transfer_number: string | null;
  handover_rules: string;
  record_calls: boolean;
  max_call_seconds: number;
  status: AgentStatus;
  version: number;
  created_at: string;
  updated_at: string;
}

/** Fields the business edits. Sent as the POST /agents and PATCH /agents/{id} body. */
export type AgentInput = Pick<
  Agent,
  | "name"
  | "template"
  | "direction"
  | "language"
  | "extra_languages"
  | "instructions"
  | "first_line"
  | "greeting"
  | "voice_id"
  | "voice_settings"
  | "facts"
  | "knowledge"
  | "connectors"
  | "transfer_number"
  | "handover_rules"
  | "record_calls"
  | "max_call_seconds"
> &
  Partial<Pick<Agent, "business_name" | "business_description">>;

/** POST /agents/draft returns an unsaved Agent (no id). */
export type DraftAgent = Partial<Omit<Agent, "id">> & { id?: undefined };

export interface DraftRequest {
  description: string;
  language: string;
  direction: AgentDirection;
  template?: string;
  business_name?: string;
}

export interface AgentTemplate {
  id: AgentTemplateId | string;
  title: string;
  description: string;
  direction: AgentDirection;
  instructions: string;
  outcome_fields: unknown[];
  suggested_connectors: string[];
}

export interface PromptView {
  system_prompt: string;
  opening_line: string;
  /** OpenAI-style tool definitions; shape kept loose for display only. */
  tools: unknown[];
}

export type ChatRole = "caller" | "agent";

export interface ChatMessage {
  role: ChatRole;
  text: string;
}

export interface ChatToolCall {
  name: string;
  arguments: unknown;
  result: unknown;
}

export interface ChatReply {
  reply: string;
  tool_calls: ChatToolCall[];
  action: null | "transfer" | "end";
  call_id: string;
}

/** A voice from GET /voices (voices thread). Fields beyond `id` are optional. */
export interface Voice {
  id: string;
  name: string | null;
  language: string | null;
  description: string | null;
}

export const agentKeys = {
  bound: ["agents", "bound"] as const,
  list: ["agents", "list"] as const,
  one: (id: string) => ["agents", "one", id] as const,
  prompt: (id: string) => ["agents", "prompt", id] as const,
  templates: ["agents", "templates"] as const,
  voices: ["voices"] as const,
};

/** True when the backend does not have the agent API yet. */
export function isAgentApiMissing(err: unknown): boolean {
  return isApiError(err, 404, 405, 501);
}

async function orNull<T>(p: Promise<T>): Promise<T | null> {
  try {
    return await p;
  } catch (err) {
    if (isAgentApiMissing(err)) return null;
    throw err;
  }
}

function str(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? v : null;
}

function normalizeVoices(raw: unknown): Voice[] {
  const list = Array.isArray(raw)
    ? raw
    : ((raw as { voices?: unknown[]; items?: unknown[] } | null)?.voices ??
      (raw as { items?: unknown[] } | null)?.items ??
      []);
  return (list as Record<string, unknown>[])
    .map((v) => ({
      id: str(v.voice_id) ?? str(v.id) ?? str(v.speaker) ?? "",
      name: str(v.name) ?? str(v.display_name),
      language: str(v.language) ?? str(v.language_code),
      description: str(v.description) ?? str(v.tone),
    }))
    .filter((v) => v.id);
}

const id = (agentId: string) => encodeURIComponent(agentId);

export const agentsApi = {
  listBound: () => http.get<BoundAgent[]>("/voice-agents/agents"),

  /** The business's agents (archived left out). null when the API is not live yet. */
  list: () => orNull(http.get<Agent[]>("/agents")),
  get: (agentId: string) => http.get<Agent>(`/agents/${id(agentId)}`),
  create: (input: AgentInput) => http.post<Agent>("/agents", input),
  update: (agentId: string, input: Partial<AgentInput>) => http.patch<Agent>(`/agents/${id(agentId)}`, input),
  /** Archives; call history stays. */
  archive: (agentId: string) => http.delete<void>(`/agents/${id(agentId)}`),
  archived: () => orNull(http.get<Agent[]>("/agents?archived=true")),
  /** Brings an archived agent back as a draft; it must be published again. */
  restore: (agentId: string) => http.post<Agent>(`/agents/${id(agentId)}/restore`),
  publish: (agentId: string) => http.post<Agent>(`/agents/${id(agentId)}/publish`),

  /** AI-written instructions, openings and facts from a plain description. */
  draft: (body: DraftRequest) => http.post<DraftAgent>("/agents/draft", body),

  /** Job templates. Falls back to the contract's ids when the route fails. */
  templates: async (): Promise<{ templates: AgentTemplate[]; fallback: boolean }> => {
    try {
      const out = await http.get<AgentTemplate[]>("/agents/templates");
      if (Array.isArray(out) && out.length > 0) return { templates: out, fallback: false };
    } catch {
      // fall through to the built-in list
    }
    return { templates: FALLBACK_TEMPLATES, fallback: true };
  },

  prompt: (agentId: string) => http.get<PromptView>(`/agents/${id(agentId)}/prompt`),
  testChat: (agentId: string, body: { messages: ChatMessage[]; text: string }) =>
    http.post<ChatReply>(`/agents/${id(agentId)}/test/chat`, body),
  /** 503 until the call engine is configured. */
  callMe: (agentId: string, phone: string) => http.post<{ call_id: string }>(`/agents/${id(agentId)}/call-me`, { phone }),

  /** Voices from the voices service. null when the route is missing or fails. */
  voices: async (): Promise<Voice[] | null> => {
    try {
      const raw = await http.get<unknown>("/voices");
      const list = normalizeVoices(raw);
      return list.length ? list : null;
    } catch {
      return null;
    }
  },
};

// --------------------------------------------------------------------------- local drafts

export interface LocalDraft extends AgentInput {
  draft_id: string;
  saved_at: string;
  description: string;
}

const DRAFTS_KEY = "sangam.agentDrafts.v2";

export const agentDrafts = {
  list(): LocalDraft[] {
    try {
      const raw = localStorage.getItem(DRAFTS_KEY);
      const parsed = raw ? (JSON.parse(raw) as LocalDraft[]) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  },
  save(input: AgentInput & { description?: string }, draftId?: string): LocalDraft {
    const draft: LocalDraft = {
      ...input,
      description: input.description ?? "",
      draft_id: draftId ?? `draft-${Date.now().toString(36)}`,
      saved_at: new Date().toISOString(),
    };
    const rest = agentDrafts.list().filter((d) => d.draft_id !== draft.draft_id);
    localStorage.setItem(DRAFTS_KEY, JSON.stringify([draft, ...rest].slice(0, 20)));
    return draft;
  },
  remove(draftId: string) {
    const rest = agentDrafts.list().filter((d) => d.draft_id !== draftId);
    localStorage.setItem(DRAFTS_KEY, JSON.stringify(rest));
  },
  get(draftId: string): LocalDraft | undefined {
    return agentDrafts.list().find((d) => d.draft_id === draftId);
  },
};

// --------------------------------------------------------------------------- builder data

/** Agent languages, using the agent API's short codes. */
export const AGENT_LANGUAGES: { code: string; label: string; native: string }[] = [
  { code: "hi", label: "Hindi", native: "हिन्दी" },
  { code: "en", label: "English", native: "English" },
  { code: "te", label: "Telugu", native: "తెలుగు" },
  { code: "ta", label: "Tamil", native: "தமிழ்" },
  { code: "kn", label: "Kannada", native: "ಕನ್ನಡ" },
  { code: "ml", label: "Malayalam", native: "മലയാളം" },
  { code: "mr", label: "Marathi", native: "मराठी" },
  { code: "gu", label: "Gujarati", native: "ગુજરાતી" },
  { code: "bn", label: "Bengali", native: "বাংলা" },
  { code: "pa", label: "Punjabi", native: "ਪੰਜਾਬੀ" },
  { code: "od", label: "Odia", native: "ଓଡ଼ିଆ" },
];

/** Business profile languages (locale codes such as "hi-IN"), used by Settings and the landing page. */
export const LANGUAGES: { code: string; label: string; native: string }[] = AGENT_LANGUAGES.map((l) => ({
  ...l,
  code: `${l.code}-IN`,
}));

/** "hi-IN" or "hi" to the agent API's "hi". */
export function toAgentLanguage(code: string | null | undefined): string | null {
  if (!code) return null;
  const short = code.split("-")[0].toLowerCase();
  return AGENT_LANGUAGES.some((l) => l.code === short) ? short : null;
}

export function languageLabel(code: string | null | undefined): string {
  const short = toAgentLanguage(code);
  return AGENT_LANGUAGES.find((l) => l.code === short)?.label ?? code ?? "-";
}

export const DIRECTIONS: { id: AgentDirection; title: string; summary: string }[] = [
  { id: "inbound", title: "Answers calls", summary: "People call your number and the agent picks up." },
  { id: "outbound", title: "Makes calls", summary: "The agent calls your customers or leads." },
  { id: "both", title: "Both", summary: "Answers your line and makes calls." },
];

/** The contract's template ids, used when GET /agents/templates is unavailable. */
export const FALLBACK_TEMPLATES: AgentTemplate[] = [
  { id: "receptionist", title: "Receptionist", description: "Answers calls, shares timings, prices and directions, and takes messages.", direction: "inbound", instructions: "", outcome_fields: [], suggested_connectors: [] },
  { id: "lead_qualifier", title: "Lead qualifier", description: "Calls new enquiries, finds out what they need and flags hot leads.", direction: "outbound", instructions: "", outcome_fields: [], suggested_connectors: [] },
  { id: "appointment", title: "Appointments", description: "Books, confirms and reschedules visits and consultations.", direction: "both", instructions: "", outcome_fields: [], suggested_connectors: [] },
  { id: "collections", title: "Payment reminders", description: "Politely reminds customers about dues and records when they will pay.", direction: "outbound", instructions: "", outcome_fields: [], suggested_connectors: [] },
  { id: "survey", title: "Survey", description: "Asks a few short questions and records the answers.", direction: "outbound", instructions: "", outcome_fields: [], suggested_connectors: [] },
  { id: "order_status", title: "Order status", description: "Tells callers where their order is and what happens next.", direction: "inbound", instructions: "", outcome_fields: [], suggested_connectors: [] },
  { id: "custom", title: "Custom", description: "Describe the job yourself.", direction: "both", instructions: "", outcome_fields: [], suggested_connectors: [] },
];

export function templateTitle(id: string | null | undefined, templates: AgentTemplate[] = FALLBACK_TEMPLATES): string {
  return templates.find((t) => t.id === id)?.title ?? FALLBACK_TEMPLATES.find((t) => t.id === id)?.title ?? "Custom";
}

export const EMPTY_AGENT: AgentInput = {
  name: "",
  template: "custom",
  direction: "inbound",
  language: "hi",
  extra_languages: [],
  instructions: "",
  first_line: null,
  greeting: null,
  voice_id: null,
  voice_settings: {},
  facts: [],
  knowledge: "",
  connectors: [],
  transfer_number: null,
  handover_rules: "",
  record_calls: false,
  max_call_seconds: 300,
};

/** Only the editable fields of an Agent (or draft), with defaults for anything missing. */
export function toAgentInput(a: Partial<AgentInput> | null | undefined): AgentInput {
  const src = a ?? {};
  const out = { ...EMPTY_AGENT } as Record<string, unknown>;
  for (const key of Object.keys(EMPTY_AGENT) as (keyof AgentInput)[]) {
    const v = src[key];
    if (v !== undefined && v !== null) out[key] = v;
    else if (v === null) out[key] = EMPTY_AGENT[key];
  }
  const input = out as unknown as AgentInput;
  return {
    ...input,
    extra_languages: Array.isArray(input.extra_languages) ? input.extra_languages : [],
    facts: Array.isArray(input.facts) ? input.facts : [],
    connectors: Array.isArray(input.connectors) ? input.connectors : [],
  };
}
