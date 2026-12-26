import { http } from "./api";

/** GET /onboarding/business/me (the tenant record). */
export interface Business {
  tenant_id: string;
  business_name: string;
  gstin: string | null;
  assigned_did: string | null;
  primary_language: string | null;
  status: string;
  total_minutes_consumed: number;
  referral_code?: string | null;
  dlt_entity_id: string | null;
  caller_id: string | null;
  retention_days: number;
}

export interface BusinessUpdate {
  business_name?: string;
  gstin?: string | null;
  primary_language?: string | null;
  dlt_entity_id?: string | null;
  caller_id?: string | null;
}

export const businessKeys = { me: ["business", "me"] as const };

export const businessApi = {
  me: () => http.get<Business>("/onboarding/business/me"),
  update: (body: BusinessUpdate) => http.patch<Business>("/onboarding/business/me", body),
};
