export const API_BASE = import.meta.env.VITE_API_URL || "/api/v1";

type TokenGetter = () => Promise<string | null> | string | null;

let accessTokenGetter: TokenGetter = () => null;

/** Called by the auth provider. The getter may be async (Firebase `getIdToken()`). */
export function setAccessTokenGetter(getter: TokenGetter) {
  accessTokenGetter = getter;
}

export async function getAccessToken(): Promise<string | null> {
  try {
    return (await accessTokenGetter()) ?? null;
  } catch {
    return null;
  }
}

/** An HTTP error from the backend, with the status and FastAPI `detail` message. */
export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function isApiError(err: unknown, ...statuses: number[]): err is ApiError {
  return err instanceof ApiError && (statuses.length === 0 || statuses.includes(err.status));
}

function detailMessage(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  // Structured errors such as {code: "agent_limit", message}: show the message.
  if (detail && typeof detail === "object" && typeof (detail as { message?: unknown }).message === "string") {
    return (detail as { message: string }).message;
  }
  // FastAPI validation errors: [{loc, msg, type}]
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: string; loc?: unknown[] };
    const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : undefined;
    if (first.msg) return field ? `${String(field)}: ${first.msg}` : first.msg;
  }
  if (status === 401) return "Your session has expired. Please sign in again.";
  if (status === 403) return "You do not have access to this.";
  if (status === 404) return "Not found.";
  if (status >= 500) return "The server had a problem. Please try again in a minute.";
  return `Request failed (HTTP ${status})`;
}

/** Fetch with the bearer token. Returns the raw Response; throws ApiError when not ok. */
export async function apiFetch(endpoint: string, options: RequestInit = {}): Promise<Response> {
  const token = await getAccessToken();
  const headers = new Headers(options.headers);
  const isForm = typeof FormData !== "undefined" && options.body instanceof FormData;
  if (options.body !== undefined && !isForm && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${endpoint}`, { ...options, headers });
  } catch {
    throw new ApiError(0, "Cannot reach the Sangam server. Check your connection and try again.");
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, detailMessage(response.status, body), body);
  }
  return response;
}

/** JSON request helper. */
export async function request<T>(endpoint: string, options: RequestInit = {}): Promise<T> {
  const response = await apiFetch(endpoint, options);
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** Binary response helper (audio and the like). Errors still come back as ApiError with the JSON detail. */
export async function requestBlob(endpoint: string, options: RequestInit = {}): Promise<Blob> {
  const response = await apiFetch(endpoint, options);
  return response.blob();
}

export const http = {
  get: <T>(endpoint: string) => request<T>(endpoint),
  /** POST a JSON body, read the response as a Blob. */
  postBlob: (endpoint: string, body: unknown) => requestBlob(endpoint, { method: "POST", body: JSON.stringify(body) }),
  /** Multipart POST. The browser sets the boundary; apiFetch leaves Content-Type alone for FormData. */
  postForm: <T>(endpoint: string, form: FormData) => request<T>(endpoint, { method: "POST", body: form }),
  post: <T>(endpoint: string, body?: unknown) =>
    request<T>(endpoint, {
      method: "POST",
      body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
    }),
  patch: <T>(endpoint: string, body: unknown) =>
    request<T>(endpoint, { method: "PATCH", body: JSON.stringify(body) }),
  put: <T>(endpoint: string, body: unknown) =>
    request<T>(endpoint, { method: "PUT", body: JSON.stringify(body) }),
  delete: <T>(endpoint: string) => request<T>(endpoint, { method: "DELETE" }),
};

/* eslint-disable @typescript-eslint/no-explicit-any */
/** Old workflow dashboard client, used only by the pages under /legacy. */
export const api = {
  workflows: {
    list: (params?: Record<string, string>) => request<any>(`/workflows?${new URLSearchParams(params)}`),
    get: (id: string) => request<any>(`/workflows/${id}`),
    create: (data: any) => http.post<any>("/workflows", data),
    update: (id: string, data: any) => http.patch<any>(`/workflows/${id}`, data),
    pause: (id: string) => http.post<any>(`/workflows/${id}/pause`),
    resume: (id: string) => http.post<any>(`/workflows/${id}/resume`),
    cancel: (id: string) => http.post<any>(`/workflows/${id}/cancel`),
    delete: (id: string) => http.delete<void>(`/workflows/${id}`),
  },
  actors: {
    list: () => request<any[]>("/actors"),
    get: (id: string) => request<any>(`/actors/${id}`),
    create: (data: any) => http.post<any>("/actors", data),
  },
  approvals: {
    get: (id: string) => request<any>(`/approvals/${id}`),
    approve: (id: string) => http.post<any>(`/approvals/${id}/approve`),
    reject: (id: string, reason?: string) => http.post<any>(`/approvals/${id}/reject`, { reason }),
  },
};
/* eslint-enable @typescript-eslint/no-explicit-any */
