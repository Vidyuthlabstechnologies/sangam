const API_BASE = import.meta.env.VITE_API_URL || "/api/v1";

let accessTokenGetter: () => string | null = () => null;

/** Called by the OIDC client after it has validated the session. */
export function setAccessTokenGetter(getter: () => string | null) {
  accessTokenGetter = getter;
}

async function request<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const token = accessTokenGetter();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string>),
  };

  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  const response = await fetch(`${API_BASE}${endpoint}`, {
    ...options,
    headers,
  });

  if (!response.ok) {
    if (response.status === 401) {
      localStorage.removeItem("sangam_actor_id");
      window.location.href = "/login";
      throw new Error("Unauthorized");
    }
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || `HTTP ${response.status}`);
  }

  return response.json();
}

export interface PhoneSignup {
  status:
    | "not_started"
    | "identity_check_pending"
    | "identity_check_failed"
    | "payment_needed"
    | "setting_up"
    | "ready";
  message: string;
  number: string | null;
  business_type: string | null;
  suggested_business_type: string | null;
  verification_url: string | null;
}

export const api = {
  workflows: {
    list: (params?: Record<string, string>) =>
      request<any>(`/workflows?${new URLSearchParams(params)}`),
    get: (id: string) => request<any>(`/workflows/${id}`),
    create: (data: any) =>
      request<any>("/workflows", { method: "POST", body: JSON.stringify(data) }),
    update: (id: string, data: any) =>
      request<any>(`/workflows/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
    pause: (id: string) =>
      request<any>(`/workflows/${id}/pause`, { method: "POST" }),
    resume: (id: string) =>
      request<any>(`/workflows/${id}/resume`, { method: "POST" }),
    cancel: (id: string) =>
      request<any>(`/workflows/${id}/cancel`, { method: "POST" }),
    delete: (id: string) =>
      request<void>(`/workflows/${id}`, { method: "DELETE" }),
  },
  actors: {
    list: () => request<any[]>("/actors"),
    get: (id: string) => request<any>(`/actors/${id}`),
    create: (data: any) =>
      request<any>("/actors", { method: "POST", body: JSON.stringify(data) }),
  },
  onboarding: {
    categories: () => request<any>("/onboarding/categories"),
    ingestUrl: (data: { url: string; languages: string[]; mascot_id?: string; category_id?: string | null }) =>
      request<any>("/onboarding/ingest-url", { method: "POST", body: JSON.stringify(data) }),
    ingestVoice: (data: {
      transcript: string;
      language_code?: string;
      languages?: string[];
      mascot_id?: string;
      category_id?: string | null;
    }) => request<any>("/onboarding/ingest-voice", { method: "POST", body: JSON.stringify(data) }),
    ingestImage: (data: {
      extracted_text: string;
      filename?: string;
      languages?: string[];
      mascot_id?: string;
      category_id?: string | null;
    }) => request<any>("/onboarding/ingest-image", { method: "POST", body: JSON.stringify(data) }),
    myAgent: () => request<any>("/onboarding/agent/me"),
    previewTurn: (data: { caller_utterance: string; caller_language?: string }) =>
      request<any>("/onboarding/preview-turn", { method: "POST", body: JSON.stringify(data) }),
    myBusiness: () => request<any>("/onboarding/business/me"),
  },
  phone: {
    status: () => request<PhoneSignup>("/onboarding/phone"),
    start: (data: { business_type: string; email?: string }) =>
      request<PhoneSignup>("/onboarding/phone", { method: "POST", body: JSON.stringify(data) }),
    retry: () => request<PhoneSignup>("/onboarding/phone/retry", { method: "POST", body: JSON.stringify({}) }),
  },
  billing: {
    plans: () => request<any>("/billing/plans"),
    me: () => request<any>("/billing/me"),
    provisionNumber: () => request<any>("/billing/provision-number", { method: "POST", body: JSON.stringify({}) }),
  },
  templates: {
    list: (category?: string | null) =>
      request<any[]>(category ? `/templates?category=${encodeURIComponent(category)}` : "/templates"),
  },
  capabilities: {
    search: (query: string, limit = 20) =>
      request<any[]>(`/capabilities/search?q=${encodeURIComponent(query)}&limit=${limit}`),
  },
  approvals: {
    get: (id: string) => request<any>(`/approvals/${id}`),
    approve: (id: string) =>
      request<any>(`/approvals/${id}/approve`, { method: "POST" }),
    reject: (id: string, reason?: string) =>
      request<any>(`/approvals/${id}/reject`, {
        method: "POST",
        body: JSON.stringify({ reason }),
      }),
  },
};
