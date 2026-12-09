import type {
  ApiErrorBody,
  BudgetNumbers,
  Candidate,
  Diagnostics,
  HostCandidate,
  IncognitoResponse,
  InstallRecord,
  JobRecord,
  ManualProject,
  PrivacyDeleteResponse,
  PrivacyImportResponse,
  PrivacyPreviewResponse,
  ProjectSettings,
  Provider,
  ProviderTestResult,
  ProvidersPayload,
  SessionRecord,
  Settings,
  SettingsResponse,
  Status,
} from "./types";

export class ApiError extends Error {
  code: string;
  action: string;
  details: Record<string, unknown>;
  status: number;

  constructor(status: number, body: Partial<ApiErrorBody> | null) {
    const error = body?.error;
    super(error?.message || `HTTP ${status}`);
    this.code = error?.code || "INTERNAL";
    this.action = error?.action || "";
    this.details = error?.details || {};
    this.status = status;
  }
}

let csrfToken = "";
let connected = false;

declare global {
  interface Window {
    morphd?: {
      pickFolder?: (kind: string) => Promise<string | null>;
    };
  }
}

const TOKEN_KEY = "morphd.bootstrap";
const CSRF_KEY = "morphd.csrf";

function readStoredToken(): string {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

function clearStoredToken(): void {
  try {
    window.sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage can be unavailable in hardened browsers */
  }
}

function bootstrapToken(): string {
  const hash = window.location.hash.replace(/^#/, "");
  const fromHash = new URLSearchParams(hash).get("bootstrap") || "";
  if (fromHash) {
    // The bootstrap token is one-time: it is exchanged for the HttpOnly cookie and
    // never persisted for the tab's lifetime (PRD §8.6 / contract C.4.3). Drop any
    // legacy copy left behind by older builds.
    clearStoredToken();
    // Remove the token from the visible address while preserving the page route.
    const rest = hash
      .split("&")
      .filter((part) => !part.startsWith("bootstrap="))
      .join("&");
    const page = window.location.hash.startsWith("#/")
      ? window.location.hash
      : rest
        ? `#${rest}`
        : "#/home";
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${page}`);
    return fromHash;
  }
  // Legacy fallback only: a token saved by an older build before a crash/reload.
  return readStoredToken();
}

export async function exchange(): Promise<boolean> {
  const token = bootstrapToken();
  if (!token) return false;
  try {
    const response = await fetch("/api/auth/exchange", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bootstrap_token: token }),
      credentials: "same-origin",
      signal: AbortSignal.timeout(15000),
    });
    if (!response.ok) return false;
    const payload = (await response.json()) as { csrf_token?: string };
    csrfToken = payload.csrf_token || "";
    // Once the session cookie is minted, the one-time credential must not stay in
    // page-readable storage for the rest of the tab's lifetime.
    clearStoredToken();
    try {
      window.sessionStorage.setItem(CSRF_KEY, csrfToken);
    } catch {
      /* storage can be unavailable */
    }
    connected = Boolean(csrfToken);
    return connected;
  } catch {
    return false;
  }
}

export function isConnected(): boolean {
  return connected;
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  timeoutMs = 30000,
): Promise<T> {
  if (!csrfToken) {
    try {
      csrfToken = window.sessionStorage.getItem(CSRF_KEY) || "";
    } catch {
      csrfToken = "";
    }
  }
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrfToken) headers["X-Morphd-CSRF"] = csrfToken;
  // Without an AbortSignal a hung local endpoint stalls Promise.allSettled forever and
  // every 8s poll piles another unreachable request on top. AbortSignal.timeout also
  // covers a response that sends headers and then stalls the body.
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    connected = false;
    throw new ApiError(0, {
      error: {
        code: "DISCONNECTED",
        message: "本地服务已断开或响应超时。",
        action: "重新打开 harness2-morphd 或重启宿主。",
        details: {},
      },
    });
  }
  const text = await response.text();
  let payload: unknown = {};
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    payload = {};
  }
  if (!response.ok) {
    if (response.status === 401) {
      connected = false;
      csrfToken = "";
    }
    throw new ApiError(response.status, payload as Partial<ApiErrorBody>);
  }
  return payload as T;
}

export const api = {
  status: () => request<Status>("GET", "/api/status"),
  settings: () => request<Settings>("GET", "/api/settings"),
  saveSettings: (settings: Partial<Settings>) => request<Settings>("PUT", "/api/settings", settings),
  resetSettings: () => request<Settings>("POST", "/api/settings/reset", { confirm: true }),
  // Contract (wave 2): PUT /api/providers/{id} with clear_key revokes the key but
  // keeps the provider record.
  revokeProviderKey: (id: string) =>
    request<Provider>("PUT", `/api/providers/${encodeURIComponent(id)}`, { clear_key: true }),
  providers: async (): Promise<ProvidersPayload> => {
    const [providers, catalog] = await Promise.all([
      request<Provider[]>("GET", "/api/providers"),
      request<Omit<ProvidersPayload, "providers">>("GET", "/api/providers/catalog"),
    ]);
    return { ...catalog, providers };
  },
  addProvider: (payload: Record<string, unknown>) =>
    request<Provider>("POST", "/api/providers", payload),
  updateProvider: (id: string, payload: Record<string, unknown>) =>
    request<Provider>("PUT", `/api/providers/${encodeURIComponent(id)}`, payload),
  deleteProvider: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/api/providers/${encodeURIComponent(id)}`),
  deleteAllProviders: () =>
    request<{ ok: boolean; deleted: number; ids: string[] }>("DELETE", "/api/providers", {
      confirm: true,
    }),
  testProvider: (id: string | null, payload: Record<string, unknown>) =>
    id
      ? request<ProviderTestResult>(
          "POST",
          `/api/providers/${encodeURIComponent(id)}/test`,
          payload,
          180000,
        )
      : request<ProviderTestResult>("POST", "/api/providers/test", payload, 180000),
  vaultUnlock: (passphrase: string) =>
    request<{ vault_unlocked: boolean }>("POST", "/api/vault/unlock", { passphrase }),
  vaultLock: () => request<{ vault_unlocked: boolean }>("POST", "/api/vault/lock", {}),
  hosts: () => request<HostCandidate[]>("GET", "/api/hosts"),
  discoverHosts: () => request<HostCandidate[]>("POST", "/api/hosts/discover", {}, 120000),
  adaptHost: (payload: Record<string, unknown>) =>
    request<InstallRecord>("POST", "/api/hosts/adapt", { ...payload, confirm: true }, 120000),
  uninstallHost: (host: string) =>
    request<{ ok: boolean }>("POST", "/api/hosts/uninstall", { host, confirm: true }),
  pickFolder: async (kind: string) => {
    const bridge = typeof window !== "undefined" ? window.morphd?.pickFolder : undefined;
    if (bridge) {
      const picked = await bridge(kind);
      return { path: typeof picked === "string" ? picked : "" };
    }
    return request<{ path: string }>("POST", "/api/hosts/pick-folder", { kind }, 120000);
  },
  manualProjects: () =>
    request<{ projects: ManualProject[] }>("GET", "/api/manual-projects"),
  addManualProject: (payload: Record<string, unknown>) =>
    request<ManualProject>("POST", "/api/manual-projects", payload),
  deleteManualProject: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/api/manual-projects/${encodeURIComponent(id)}`),
  importManualProject: (id: string) =>
    request<{ session: SessionRecord; source: string }>(
      "POST",
      `/api/manual-projects/${encodeURIComponent(id)}/import`,
      {},
    ),
  restoreOriginal: (host: string, projectRoot?: string) =>
    request<{ ok: boolean; snapshot_id: string }>("POST", "/api/hosts/restore-original", {
      host,
      project_root: projectRoot,
      confirm: true,
    }),
  sessions: (limit = 100, project?: string) =>
    request<SessionRecord[]>(
      "GET",
      `/api/sessions?limit=${limit}${project ? `&project=${encodeURIComponent(project)}` : ""}`,
    ),
  analyzeSession: (id: string, confirm: boolean) =>
    request<{
      requires_confirmation?: boolean;
      preview?: Record<string, unknown>;
      job_id?: string;
      ok?: boolean;
    }>("POST", `/api/sessions/${encodeURIComponent(id)}/analyze`, { confirm }),
  // Contract (wave 2): returns {"active": bool, "state": {...}}.
  incognito: (active: boolean, sessionId?: string) =>
    request<IncognitoResponse>("POST", "/api/sessions/incognito", {
      active,
      session_id: sessionId,
    }),
  jobs: (state?: string) =>
    request<JobRecord[]>(
      "GET",
      `/api/jobs${state ? `?state=${encodeURIComponent(state)}` : ""}`,
    ),
  cancelJob: (id: string) =>
    request<JobRecord>("POST", `/api/jobs/${encodeURIComponent(id)}/cancel`, {}),
  candidates: (state?: string, project?: string) =>
    request<Candidate[]>(
      "GET",
      `/api/candidates${state ? `?state=${encodeURIComponent(state)}` : ""}${
        project ? `${state ? "&" : "?"}project=${encodeURIComponent(project)}` : ""
      }`,
    ),
  candidate: (id: string) =>
    request<Candidate>("GET", `/api/candidates/${encodeURIComponent(id)}`),
  applyCandidate: (id: string) =>
    request<Candidate>("POST", `/api/candidates/${encodeURIComponent(id)}/apply`, { confirm: true }),
  revertCandidate: (id: string) =>
    request<Candidate>("POST", `/api/candidates/${encodeURIComponent(id)}/revert`, { confirm: true }),
  feedback: (id: string, reason: string, note = "", extra: Record<string, unknown> = {}) =>
    request<{ ok: boolean }>("POST", `/api/candidates/${encodeURIComponent(id)}/feedback`, {
      reason,
      note,
      ...extra,
    }),
  respondFeedback: (projectId: string, reason: string) =>
    request<{ ok: boolean }>("POST", "/api/feedback/respond", {
      project_id: projectId,
      reason,
    }),
  budget: (project?: string) =>
    request<BudgetNumbers>(
      "GET",
      `/api/budget${project ? `?project=${encodeURIComponent(project)}` : ""}`,
    ),
  // Contract (wave 2): pause/resume/vacation return the Settings object (with a
  // `_runtime` sidecar) instead of the old flat `{state}` payload.
  pause: (until: string | null) => request<SettingsResponse>("POST", "/api/learning/pause", { until }),
  resume: () => request<SettingsResponse>("POST", "/api/learning/resume", {}),
  // Wave-2 learning endpoints return Settings + `_runtime`; older builds returned
  // a flat `{state}` blob. Both spellings are accepted so the UI never blanks out.
  vacationSkipped: (result: unknown) => {
    const record = (result || {}) as {
      _runtime?: { last_vacation_skipped?: number };
      state?: { last_vacation_skipped?: number };
    };
    return Number(record._runtime?.last_vacation_skipped ?? record.state?.last_vacation_skipped ?? 0);
  },
  vacation: (active: boolean) => request<SettingsResponse>("POST", "/api/learning/vacation", { active }),
  // Contract (wave 2): FR-C9 one-click pause + restore-original.
  pauseAndRestore: (payload: Record<string, unknown> = {}) =>
    request<SettingsResponse>("POST", "/api/learning/pause-and-restore", { confirm: true, ...payload }),
  // Contract (wave 2): POST /api/privacy/preview -> {payload, redactions}.
  preview: (sessionId: string) =>
    request<PrivacyPreviewResponse>("POST", "/api/privacy/preview", { session_id: sessionId }),
  // Contract (wave 2): POST /api/privacy/delete -> {ok, removed}.
  deleteData: (payload: Record<string, unknown>) =>
    request<PrivacyDeleteResponse>("POST", "/api/privacy/delete", { ...payload, confirm: true }),
  // Contract (wave 2): POST /api/privacy/import -> validate/migrate/conflict summary.
  importBundle: (bundle: Record<string, unknown>, confirm = false) =>
    request<PrivacyImportResponse>("POST", "/api/privacy/import", { bundle, confirm }),
  exportData: () =>
    request<{ path: string; bundle: Record<string, unknown> }>(
      "GET",
      "/api/privacy/export",
      undefined,
      120000,
    ),
  retention: () => request<Record<string, number>>("POST", "/api/privacy/retention", {}, 60000),
  diagnostics: () => request<Diagnostics>("GET", "/api/diagnostics", undefined, 60000),
  projects: () => request<ProjectSettings[]>("GET", "/api/projects"),
  project: (id: string) => request<ProjectSettings>("GET", `/api/projects/${encodeURIComponent(id)}`),
  saveProject: (id: string, payload: Partial<ProjectSettings>) =>
    request<ProjectSettings>("PUT", `/api/projects/${encodeURIComponent(id)}`, payload),
  resetLearning: () =>
    request<Record<string, unknown>>("POST", "/api/diagnostics/reset-learning", { confirm: true }),
  completeOnboarding: () =>
    request<{ ok: boolean }>("POST", "/api/onboarding/complete", {}),
};
