import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Regression coverage for the PRD v0.6 Web-UI fixes: bootstrap-token clearing,
// wave-2 API request/response shapes, effective-state helpers, cost ranges, inbox
// suppression, and the project-editor tighten-only payload builder.

function jsonResponse(payload: unknown) {
  return {
    ok: true,
    status: 200,
    text: async () => JSON.stringify(payload),
    json: async () => payload,
  } as unknown as Response;
}

describe("bootstrap token lifecycle (Finding 18)", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    window.location.hash = "";
    vi.resetModules();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    window.location.hash = "";
  });

  it("deletes the bootstrap token from sessionStorage after a successful exchange", async () => {
    // Simulate the legacy persisted token path plus a fresh fragment.
    window.sessionStorage.setItem("morphd.bootstrap", "STALE");
    window.location.hash = "#bootstrap=ONE-TIME";
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) => jsonResponse({ csrf_token: "csrf-1" }));
    vi.stubGlobal("fetch", fetchMock);

    const { exchange } = await import("./api");
    await expect(exchange()).resolves.toBe(true);

    // The one-time credential must not survive the exchange in page-readable storage.
    expect(window.sessionStorage.getItem("morphd.bootstrap")).toBeNull();
    // CSRF is still kept (needed for the write header).
    expect(window.sessionStorage.getItem("morphd.csrf")).toBe("csrf-1");
    const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(body.bootstrap_token).toBe("ONE-TIME");
  });

  it("never persists a fresh fragment token to sessionStorage", async () => {
    window.location.hash = "#bootstrap=FRAG";
    vi.stubGlobal("fetch", vi.fn(async (_path: string, _init?: RequestInit) => jsonResponse({ csrf_token: "c" })));
    const { exchange } = await import("./api");
    await exchange();
    expect(window.sessionStorage.getItem("morphd.bootstrap")).toBeNull();
  });
});

describe("wave-2 API shapes (interface contract)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("preview posts {session_id} and returns {payload, redactions}", async () => {
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) => jsonResponse({ payload: { files: {} }, redactions: ["key"] }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await import("./api");
    const result = await api.preview("s1");
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/privacy/preview");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ session_id: "s1" });
    expect(result.redactions).toEqual(["key"]);
  });

  it("delete returns {ok, removed}; import posts {bundle, confirm}", async () => {
    const fetchMock = vi
      .fn(async (_path: string, _init?: RequestInit) => jsonResponse({ ok: true }))
      .mockImplementationOnce(async (_path: string, _init?: RequestInit) =>
        jsonResponse({ ok: true, removed: { sessions: 2 } }),
      )
      .mockImplementationOnce(async (_path: string, _init?: RequestInit) =>
        jsonResponse({ ok: true, conflicts: [{ path: "a" }] }),
      );
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await import("./api");

    const del = await api.deleteData({ scope: "all" });
    expect(del.removed).toEqual({ sessions: 2 });

    await api.importBundle({ version: 1 }, true);
    const last = fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [string, RequestInit];
    expect(last[0]).toBe("/api/privacy/import");
    expect(JSON.parse(last[1].body as string)).toEqual({ bundle: { version: 1 }, confirm: true });
  });

  it("revokeProviderKey PUTs {clear_key:true}; pause-and-restore posts confirm", async () => {
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) => jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await import("./api");

    await api.revokeProviderKey("p 1");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/providers/p%201");
    expect(JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string)).toEqual({
      clear_key: true,
    });

    await api.pauseAndRestore({ host: "dsh" });
    const last = fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as [string, RequestInit];
    expect(last[0]).toBe("/api/learning/pause-and-restore");
    expect(JSON.parse(last[1].body as string)).toEqual({ confirm: true, host: "dsh" });
  });

  it("feedback forwards a kind for unmute and forwards temporary_key on test", async () => {
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) => jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    const { api } = await import("./api");

    await api.feedback("c1", "unmute_kind", "", { kind: "skill" });
    expect(JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string)).toEqual({
      reason: "unmute_kind",
      note: "",
      kind: "skill",
    });

    await api.testProvider("p1", { temporary_key: "sk-x" });
    expect(fetchMock.mock.calls[1][0]).toBe("/api/providers/p1/test");
    expect(JSON.parse((fetchMock.mock.calls[1][1] as RequestInit).body as string)).toEqual({
      temporary_key: "sk-x",
    });
  });

  it("vacationSkipped reads _runtime (wave 2) and legacy {state} blobs", async () => {
    const { api } = await import("./api");
    expect(api.vacationSkipped({ _runtime: { last_vacation_skipped: 3 } })).toBe(3);
    expect(api.vacationSkipped({ state: { last_vacation_skipped: 2 } })).toBe(2);
    expect(api.vacationSkipped(null)).toBe(0);
  });
});

describe("cost range + test cap (Findings 3)", () => {
  it("renders a low/high band from the 2k-60k input window", async () => {
    const { estimateCostRange } = await import("./pricing");
    const price = {
      input_per_million: 2,
      cached_input_per_million: 0,
      cache_write_per_million: 0,
      output_per_million: 8,
      reasoning_per_million: 0,
      per_call_usd: 0,
      confirmed: true,
    };
    const range = estimateCostRange(price);
    expect(range).not.toBeNull();
    const [low, high] = range as [number, number];
    expect(low).toBeLessThan(high);
    // low = (2000*2 + 4000*8)/1e6 ; high = (60000*2 + 4000*8)/1e6
    expect(low).toBeCloseTo((2000 * 2 + 4000 * 8) / 1e6, 8);
    expect(high).toBeCloseTo((60000 * 2 + 4000 * 8) / 1e6, 8);
  });

  it("returns null for unknown prices so the card never shows $0", async () => {
    const { estimateCostRange } = await import("./pricing");
    expect(estimateCostRange(undefined)).toBeNull();
    expect(
      estimateCostRange({
        input_per_million: 0,
        cached_input_per_million: 0,
        cache_write_per_million: 0,
        output_per_million: 0,
        reasoning_per_million: 0,
        per_call_usd: 0,
        confirmed: false,
      }),
    ).toBeNull();
  });

  it("caps the test at min(per_job, $0.05)", async () => {
    const { providerTestCapUsd } = await import("./pricing");
    expect(providerTestCapUsd(1)).toBe(0.05);
    expect(providerTestCapUsd(0.02)).toBe(0.02);
    expect(providerTestCapUsd(0)).toBe(0.05);
    expect(providerTestCapUsd(undefined)).toBe(0.05);
  });
});

describe("inbox suppression filter (Finding 4)", () => {
  const base = {
    state: "needs_apply",
    feedback: [],
    present_after: undefined,
    presentation_reason: "immediate",
  } as const;

  it("hides needs_apply candidates whose kind is muted or project is muted", async () => {
    const { inboxCandidates } = await import("./inbox");
    const candidates = [
      { id: "a", project_id: "p1", kind: "skill", ...base },
      { id: "b", project_id: "p1", kind: "instruction", ...base },
      { id: "c", project_id: "p2", kind: "skill", ...base },
    ];
    const feedback = {
      prompts: [{ project_id: "p1", suppressed_kinds: ["skill"], counts: {} , downranked: false }],
    };
    const kept = inboxCandidates(candidates as never, feedback as never).map((c) => c.id);
    expect(kept).toEqual(["b", "c"]);
  });

  it("hides server-suppressed presentation reasons", async () => {
    const { inboxCandidates } = await import("./inbox");
    const candidates = [
      { id: "x", project_id: "p1", kind: "skill", ...base, presentation_reason: "kind_suppressed" },
    ];
    expect(inboxCandidates(candidates as never, null)).toHaveLength(0);
  });

  it("hides all needs_apply for a fully muted project", async () => {
    const { inboxCandidates } = await import("./inbox");
    const candidates = [{ id: "y", project_id: "p9", kind: "instruction", ...base }];
    const feedback = {
      prompts: [{ project_id: "p9", project_muted: true, counts: {}, downranked: false }],
    };
    expect(inboxCandidates(candidates as never, feedback as never)).toHaveLength(0);
  });
});

describe("bilingual label parity (Finding 17)", () => {
  it("every job-state and end-reason label carries both languages", async () => {
    const { END_REASON_LABELS, JOB_STATE_LABELS, labelFor } = await import("./labels");
    for (const [map, name] of [
      [JOB_STATE_LABELS, "job state"],
      [END_REASON_LABELS, "end reason"],
    ] as const) {
      for (const [key, entry] of Object.entries(map)) {
        expect(entry.zh, `${name} ${key} missing zh`).toBeTruthy();
        expect(entry.en, `${name} ${key} missing en`).toBeTruthy();
      }
    }
    expect(labelFor(JOB_STATE_LABELS, "triaging", "zh")).toBe("判断中");
    expect(labelFor(JOB_STATE_LABELS, "triaging", "en")).toBe("Triaging");
    // Unknown identifiers fall through unchanged (never blank), never shown as primary
    // copy because the engine only emits mapped states.
    expect(labelFor(JOB_STATE_LABELS, "mystery", "en")).toBe("mystery");
  });

  it("the jobs tab error cell renders 4-part human copy, not raw code:message", async () => {
    const { humanError } = await import("./i18n");
    const parts = humanError("BUDGET_EXCEEDED", "预算", "", "en");
    expect([parts.what, parts.why, parts.action, parts.money].every((p) => p.length > 0)).toBe(true);
  });
});

describe("project editor tighten-only payload (Finding 8 / K1)", () => {
  const project = {
    id: "p1",
    budget: { monthly_usd: 3 },
    cadence: { weekly_cap: 1 },
    trust_level: null,
    change_appetite: null,
  };
  const globals = { monthly_usd: 5, per_session_usd: 0.5, per_job_usd: 1 };

  it("clamps project budget and weekly cap to at most the global values", async () => {
    const { buildProjectPayload } = await import("./project-editor");
    const payload = buildProjectPayload(
      {
        enabled: true,
        never_learn: false,
        sensitive: false,
        local_only: false,
        domain: "web",
        retention_days: 30,
        excluded: "",
        monthly: "99",
        perSession: "0.9",
        perJob: "2",
        weeklyCap: "8",
        quietMode: "on",
        quietStart: "23:00",
        quietEnd: "07:00",
        trust: "advisor",
        appetite: "balanced",
      },
      globals,
      2,
      project as never,
    );
    expect(payload.budget?.monthly_usd).toBe(5);
    expect(payload.budget?.per_session_usd).toBe(0.5);
    expect(payload.budget?.per_job_usd).toBe(1);
    expect(payload.cadence?.weekly_cap).toBe(2);
    expect(payload.cadence?.quiet_hours).toEqual(["23:00", "07:00"]);
    expect(payload.trust_level).toBe("advisor");
    expect(payload.change_appetite).toBe("balanced");
  });

  it("never_learn forces enabled off and keeps existing project budget keys", async () => {
    const { buildProjectPayload } = await import("./project-editor");
    const payload = buildProjectPayload(
      {
        enabled: true,
        never_learn: true,
        sensitive: false,
        local_only: false,
        domain: "",
        retention_days: 30,
        excluded: "secrets/**",
        monthly: "",
        perSession: "",
        perJob: "",
        weeklyCap: "",
        quietMode: "inherit",
        quietStart: "",
        quietEnd: "",
        trust: "inherit",
        appetite: "inherit",
      },
      globals,
      2,
      project as never,
    );
    expect(payload.enabled).toBe(false);
    expect(payload.never_learn).toBe(true);
    expect(payload.domain).toBe("general");
    expect(payload.excluded_globs).toEqual(["secrets/**"]);
    // Untouched budget/cadence are omitted so the engine keeps current values.
    expect(payload.budget).toBeUndefined();
    expect(payload.cadence).toBeUndefined();
    expect(payload.trust_level).toBeNull();
  });
});
