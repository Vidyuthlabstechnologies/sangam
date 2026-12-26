/**
 * Tool connectors (Composio). Contract: "Connectors (Composio)" in
 * mobile-app/api-contract.md, built in backend/app/api/connectors.py.
 */
import { http } from "./api";

export type ConnectorStatus = "not_connected" | "pending" | "active" | "expired" | "failed";
export type ActionPhase = "live" | "after_call";

export interface Connector {
  slug: string;
  name: string;
  category: string;
  description: string;
  setup_note: string | null;
  logo_url: string | null;
  connected: boolean;
  status: ConnectorStatus;
  /** Display label of the connected account. */
  connected_account: string | null;
  /** false = demo mode, nothing real is touched. */
  live: boolean;
  actions: { key: string; title: string; phase: ActionPhase }[];
}

export interface ConnectStart {
  redirect_url: string | null;
  status: "pending" | string;
  slug: string;
}

export interface SettingField {
  key: string;
  label: string;
  required: boolean;
  default: unknown;
}

export interface AgentAction {
  key: string;
  title: string;
  slug: string;
  phase: ActionPhase;
  enabled: boolean;
  connected: boolean;
  available: boolean;
  missing_settings: string[];
  settings: Record<string, unknown>;
  setting_fields: SettingField[];
}

export interface AgentActionChoice {
  key: string;
  enabled: boolean;
  settings: Record<string, unknown>;
}

export interface ConnectorActivity {
  id: string;
  action: string;
  agent_id: string | null;
  phase: ActionPhase | string;
  status: string;
  simulated: boolean;
  call_id: string | null;
  summary: string | null;
  error: string | null;
  at: string;
  seconds: number | null;
}

/** agent_id for the business default, inherited by agents without their own choice. */
export const BUSINESS_DEFAULT_AGENT = "*";

export const connectorKeys = {
  all: ["connectors"] as const,
  list: ["connectors", "list"] as const,
  actions: (agentId: string) => ["connectors", "actions", agentId] as const,
  activity: ["connectors", "activity"] as const,
};

const s = (slug: string) => encodeURIComponent(slug);

export const connectorsApi = {
  list: () => http.get<Connector[]>("/connectors"),
  /** Starts OAuth; open redirect_url in a new tab, then call refresh. */
  connect: (slug: string) => http.post<ConnectStart>(`/connectors/${s(slug)}/connect?return_to=web`),
  /** Server re-checks the connection with Composio. */
  refresh: (slug: string) => http.post<Connector>(`/connectors/${s(slug)}/refresh`),
  disconnect: (slug: string) => http.delete<void>(`/connectors/${s(slug)}`),
  agentActions: (agentId: string) => http.get<AgentAction[]>(`/connectors/agents/${s(agentId)}/actions`),
  /** 422 with detail "<key> needs <setting>" when a required setting is missing. */
  saveAgentActions: (agentId: string, actions: AgentActionChoice[]) =>
    http.put<AgentAction[]>(`/connectors/agents/${s(agentId)}/actions`, { actions }),
  activity: (limit = 20) => http.get<ConnectorActivity[]>(`/connectors/activity?limit=${limit}`),
};

/**
 * Opens an empty tab during the click (so pop-up blockers allow it) and
 * returns a function that sends it to the URL once the API answers.
 * The sender returns false when no tab could be opened.
 */
export function reserveTab(): { go: (url: string) => boolean; close: () => void } {
  const tab = window.open("about:blank", "_blank");
  if (tab) tab.opener = null;
  return {
    go(url: string) {
      if (tab && !tab.closed) {
        tab.location.href = url;
        return true;
      }
      return window.open(url, "_blank", "noopener,noreferrer") !== null;
    },
    close() {
      if (tab && !tab.closed) tab.close();
    },
  };
}
