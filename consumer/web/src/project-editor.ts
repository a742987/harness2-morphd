import type { ProjectSettings } from "./types";

// Pure payload builder for the ProjectEditor (PRD §5.8 项目级预算与频率, contract
// C.4.2 ProjectSettings). The engine re-validates everything (PUT /api/projects/{id}
// enforces the tighten-only rule); this module keeps the UI from ever proposing a
// project value above the global ceiling.
export interface GlobalBudgetLike {
  monthly_usd: number;
  per_session_usd: number;
  per_job_usd: number;
}

export interface ProjectFormValues {
  enabled: boolean;
  never_learn: boolean;
  sensitive: boolean;
  local_only: boolean;
  domain: string;
  retention_days: number;
  excluded: string;
  monthly: string;
  perSession: string;
  perJob: string;
  weeklyCap: string;
  quietMode: "inherit" | "on" | "off";
  quietStart: string;
  quietEnd: string;
  trust: string;
  appetite: string;
}

export function clampTighten(value: number, ceiling: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(value, Math.max(0, ceiling)));
}

function parseAmount(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const value = Number(trimmed);
  return Number.isFinite(value) && value >= 0 ? value : null;
}

export function buildProjectPayload(
  values: ProjectFormValues,
  globalBudget: GlobalBudgetLike,
  globalWeeklyCap: number,
  project: ProjectSettings,
): Partial<ProjectSettings> {
  const payload: Partial<ProjectSettings> & { never_learn?: boolean } = {
    enabled: values.enabled && !values.never_learn,
    never_learn: values.never_learn,
    sensitive: values.sensitive,
    local_only: values.local_only,
    domain: values.domain || "general",
    retention_days: values.retention_days,
    excluded_globs: values.excluded
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean),
  };

  const monthly = parseAmount(values.monthly);
  const perSession = parseAmount(values.perSession);
  const perJob = parseAmount(values.perJob);
  if (monthly !== null || perSession !== null || perJob !== null) {
    const budget: Record<string, number> = {};
    for (const [key, value] of Object.entries(project.budget || {})) {
      if (typeof value === "number") budget[key] = value;
    }
    if (monthly !== null) budget.monthly_usd = clampTighten(monthly, globalBudget.monthly_usd);
    if (perSession !== null)
      budget.per_session_usd = clampTighten(perSession, globalBudget.per_session_usd);
    if (perJob !== null) budget.per_job_usd = clampTighten(perJob, globalBudget.per_job_usd);
    payload.budget = budget as ProjectSettings["budget"];
  }

  const weeklyCap = values.weeklyCap === "" ? null : Number(values.weeklyCap);
  const cadence: Record<string, unknown> = { ...(project.cadence || {}) };
  let cadenceChanged = false;
  if (weeklyCap !== null && Number.isFinite(weeklyCap)) {
    // A project may only cap its own proactive frequency at or below the global cap.
    cadence.weekly_cap = clampTighten(weeklyCap, globalWeeklyCap);
    cadenceChanged = true;
  }
  if (values.quietMode === "on") {
    cadence.quiet_hours = [values.quietStart || "22:00", values.quietEnd || "08:00"];
    cadenceChanged = true;
  } else if (values.quietMode === "off") {
    cadence.quiet_hours = null;
    cadenceChanged = true;
  }
  if (cadenceChanged) payload.cadence = cadence as ProjectSettings["cadence"];

  payload.trust_level = values.trust === "inherit" ? null : values.trust;
  payload.change_appetite = values.appetite === "inherit" ? null : values.appetite;

  return payload;
}
