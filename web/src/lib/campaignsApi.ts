import { http, isApiError } from "./api";

export type CampaignStatus = "draft" | "running" | "paused" | "target_reached" | "completed" | "cancelled" | string;

export interface Campaign {
  id: string;
  tenant_id: string;
  name: string;
  mode: "live" | "simulation" | string;
  app_id: string | null;
  goal: string;
  target_count: number;
  language: string;
  pitch: string | null;
  business_name: string;
  status: CampaignStatus;
  hold_reason: string | null;
  success_count: number;
  contacts_total: number;
  counts: Record<string, number>;
  consent_confirmed: boolean;
  purpose?: string;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface CampaignContact {
  id: string;
  name: string;
  phone: string;
  language: string | null;
  status: string;
  attempts: number;
  succeeded: boolean;
  summary: string | null;
  duration_seconds: number | null;
}

export interface ActiveCall {
  id: string;
  name: string;
  phone: string;
  language: string | null;
  phase: string;
  elapsed_seconds: number;
  line: { speaker?: string; role?: string; text?: string } | null;
}

export interface CampaignLive {
  campaign: Campaign;
  progress: number;
  active: ActiveCall[];
  recent: CampaignContact[];
  versus_telecaller: Record<string, unknown>;
  simulated: boolean;
}

export interface CampaignCreate {
  name: string;
  mode: "live" | "simulation";
  app_id?: string | null;
  goal: string;
  target_count: number;
  language: string;
  pitch?: string;
  consent_confirmed?: boolean;
  purpose?: "service" | "promotional";
}

export interface UploadResult {
  added?: number;
  duplicates?: number;
  suppressed?: number;
  invalid_count?: number;
  [key: string]: unknown;
}

export const ACTIVE_STATUSES = ["running", "paused", "draft"];
export const FINISHED_STATUSES = ["target_reached", "completed", "cancelled"];

export const campaignKeys = {
  list: ["campaigns"] as const,
  live: (id: string) => ["campaigns", id, "live"] as const,
};

export const campaignsApi = {
  list: () => http.get<Campaign[]>("/campaigns"),
  get: (id: string) => http.get<Campaign>(`/campaigns/${id}`),
  create: (body: CampaignCreate) => http.post<Campaign>("/campaigns", body),
  demo: () => http.post<Campaign>("/campaigns/demo", {}),
  live: (id: string) => http.get<CampaignLive>(`/campaigns/${id}/live`),
  start: (id: string) => http.post<Campaign>(`/campaigns/${id}/start`),
  pause: (id: string) => http.post<Campaign>(`/campaigns/${id}/pause`),
  resume: (id: string) => http.post<Campaign>(`/campaigns/${id}/resume`),
  cancel: (id: string) => http.post<Campaign>(`/campaigns/${id}/cancel`),

  /**
   * Uploads a contacts CSV. The current backend takes the CSV text as JSON
   * `{csv}`; a multipart `file` upload is tried if that shape is refused.
   */
  async uploadContacts(id: string, file: File): Promise<UploadResult> {
    const text = await file.text();
    try {
      return await http.post<UploadResult>(`/campaigns/${id}/contacts`, { csv: text });
    } catch (err) {
      if (!isApiError(err, 415, 422)) throw err;
      const form = new FormData();
      form.append("file", file);
      return http.post<UploadResult>(`/campaigns/${id}/contacts`, form);
    }
  },
};
