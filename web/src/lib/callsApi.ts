import { http } from "./api";

/** A call as the UI uses it, normalised from GET /voice-agents/calls. */
export interface Call {
  id: string;
  phone: string;
  status: string;
  durationSeconds: number | null;
  createdAt: string | null;
  completedAt: string | null;
  appId: string | null;
  failureReason: string | null;
}

export interface TranscriptLine {
  role: "agent" | "caller" | "other";
  text: string;
}

type Raw = Record<string, unknown>;

const s = (v: unknown) => (typeof v === "string" ? v : typeof v === "number" ? String(v) : null);
const n = (v: unknown) => (typeof v === "number" && !Number.isNaN(v) ? v : typeof v === "string" && v.trim() !== "" && !Number.isNaN(Number(v)) ? Number(v) : null);

export function normalizeCall(raw: Raw): Call {
  return {
    id: s(raw.id) ?? s(raw.attempt_id) ?? s(raw.call_id) ?? "",
    phone: s(raw.to_number) ?? s(raw.user_phone) ?? s(raw.phone) ?? s(raw.phone_number) ?? s(raw.user_phone_number) ?? "-",
    status: s(raw.status) ?? "unknown",
    durationSeconds: n(raw.duration_seconds) ?? n(raw.duration) ?? n(raw.duration_sec),
    createdAt: s(raw.created_at) ?? s(raw.started_at),
    completedAt: s(raw.completed_at) ?? s(raw.ended_at),
    appId: s(raw.app_id),
    failureReason: s(raw.failure_reason),
  };
}

function normalizeRole(v: unknown): TranscriptLine["role"] {
  const r = String(v ?? "").toLowerCase();
  if (["agent", "assistant", "bot", "ai"].includes(r)) return "agent";
  if (["user", "caller", "customer", "human"].includes(r)) return "caller";
  return "other";
}

export const callKeys = {
  list: ["calls"] as const,
  transcript: (id: string) => ["calls", id, "transcript"] as const,
};

export const callsApi = {
  async list(): Promise<Call[]> {
    const out = await http.get<Raw[] | { calls?: Raw[]; items?: Raw[] }>("/voice-agents/calls");
    const rows = Array.isArray(out) ? out : out?.calls ?? out?.items ?? [];
    return rows.map(normalizeCall);
  },

  async transcript(id: string): Promise<TranscriptLine[]> {
    const out = await http.get<{ messages?: Raw[]; transcript?: Raw[] } | Raw[]>(
      `/voice-agents/calls/${encodeURIComponent(id)}/transcript`,
    );
    const rows = Array.isArray(out) ? out : out?.messages ?? out?.transcript ?? [];
    return rows
      .map((m) => ({
        role: normalizeRole(m.role ?? m.speaker ?? m.from),
        text: s(m.content) ?? s(m.text) ?? s(m.message) ?? "",
      }))
      .filter((m) => m.text);
  },

  /** Places an outbound test call through an agent bound to this business. */
  async place(appId: string, phoneNumber: string): Promise<Call> {
    const raw = await http.post<Raw>("/voice-agents/calls", {
      app_id: appId,
      // The backend field is user_phone_number; phone_number is kept for the newer contract.
      user_phone_number: phoneNumber,
      phone_number: phoneNumber,
    });
    return normalizeCall(raw ?? {});
  },
};
