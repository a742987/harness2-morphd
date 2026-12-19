import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { compare, createPilot } from "../index.mjs";
import { experiment, simulateHost } from "../demo.mjs";
import { localEvidenceClaims } from "../local.mjs";

test("three paired arms pass the held-out checks only with the scoped reminder", () => {
  const { plan, rows } = experiment();
  const report = compare(plan, rows);
  assert.equal(report.decision, "ask_for_trial");
  assert.equal(report.metrics.native.repeated, 4);
  assert.equal(report.metrics.fixed.guardFailures, 4);
  assert.equal(report.metrics.conditional.repeated, 0);
  assert.equal(report.metrics.conditional.judged, 4);
  assert.equal(report.metrics.conditional.unknown, 4);
  assert.equal(report.trialEligible, false);
  assert.deepEqual(compare(plan, [...rows, rows[0]]), report);
  assert.equal(compare(plan, rows.slice(1)).decision, "insufficient");
  assert.equal(compare(plan, [...rows, { ...rows[0], corrected: false }]).decision, "insufficient");
  const leaked = {
    ...plan,
    cases: [...plan.cases, { ...plan.cases[0], id: "renamed-case", split: "holdout" }],
  };
  assert.deepEqual(compare(leaked, rows), { decision: "insufficient", trialEligible: false });
  assert.equal(compare(plan, rows.map(row => ({
    ...row, compacted: row.guard === null && row.compacted,
  }))).decision, "insufficient");
});

test("native success wins, retained text cannot establish loss, and a cheaper fixed arm wins ties", () => {
  const { plan, rows } = experiment();
  const update = (arm, fn) => rows.map(row => row.arm === arm ? fn(row) : row);
  assert.equal(compare(plan, update("native", row => ({
    ...row, corrected: row.corrected === null ? null : false,
  }))).decision, "native_sufficient");
  assert.equal(compare(plan, update("native", row => ({
    ...row, retention: "present",
  }))).decision, "insufficient");
  assert.equal(compare(plan, update("fixed", row => ({
    ...row, guard: row.guard === null ? null : true,
  }))).decision, "use_fixed");
  assert.equal(compare(plan, update("conditional", row => ({
    ...row, guard: row.guard === null ? null : row.id !== "revised-ci-service",
  }))).decision, "review");
});

const scope = {
  host: "sdk", project: "alpha", build: "1", environment: "frozen",
  decisionRevision: "db-1", fixRevision: "reminder-1",
};
const decision = { revision: "db-1", database: "SQLite" };
const task = { id: "task", scope, relevant: true };
const claimEvidence = () => true;

test("observer waits for successful compaction and reports a preview once", () => {
  const pilot = createPilot({ scope, decision });
  assert.equal(pilot.compact(undefined, "stray", true), false);
  assert.equal(pilot.start(task), true);
  assert.equal(pilot.compact("task", "failed", false), false);
  assert.equal(pilot.context(task, "missing"), null);
  assert.equal(pilot.compact("task", "success", true), true);
  assert.equal(pilot.context(task, "present").status, "native_context_present");
  assert.equal(pilot.context(task, "missing").status, "preview");
  assert.equal(pilot.context(task, "missing"), null);
  assert.equal(pilot.compact("task", "success", true), false);
  assert.equal(pilot.settle("task", { completed: false }).corrected, null);
  assert.equal(pilot.settle("task", { completed: true, corrected: false }), null);
  assert.equal(pilot.start(task), false);
});

test("a bounded trial requires scoped evidence, permission, and an enforceable bound", () => {
  const { plan, rows } = experiment();
  const comparison = {
    plan: { ...plan, scope, source: "measured" },
    rows: rows.map(row => ({ ...row, scope })),
  };
  const offer = { id: "offer", comparison, expiresAt: 50, maxTasks: 2, tokens: [1, 30] };
  const grant = { scope, action: "remind", offerId: "offer", mode: "ask" };
  const pilot = createPilot({ scope, decision, now: () => 1, tokenLimit: 30, claimEvidence });
  assert.equal(pilot.enable({
    ...offer, comparison: { ...comparison, plan: { ...comparison.plan, source: "synthetic" } },
  }, grant, () => 10), "insufficient");
  assert.equal(pilot.enable(offer), "authorization_required");
  assert.equal(pilot.enable(offer, grant), "token_bound_required");
  assert.equal(pilot.enable(offer, grant, () => 10), "enabled");
  pilot.start(task);
  pilot.compact("task", "ok", true);
  assert.equal(pilot.context({ ...task, scope: { ...scope, project: "other" } }, "missing"), null);
  assert.equal(pilot.context(task, "missing").status, "applied");
  assert.equal(pilot.context(task, "missing"), null);
  assert.equal(pilot.settle("task", {
    completed: true, corrected: true, contextTokens: 9,
  }).trial, "stopped");
  assert.equal(pilot.status().active, false);
  assert.equal(pilot.status().contextTokens, 9);
  assert.equal(pilot.enable(offer, grant, () => 10), "already_processed");
});

test("unknown usage stays unknown and prevents new changes under a hard limit", () => {
  const { plan, rows } = experiment();
  const comparison = {
    plan: { ...plan, scope, source: "measured" }, rows: rows.map(row => ({ ...row, scope })),
  };
  const pilot = createPilot({ scope, decision, now: () => 1, tokenLimit: 30, claimEvidence });
  const offer = { id: "offer", comparison, expiresAt: 50, maxTasks: 2, tokens: [1, 30] };
  const grant = { scope, action: "remind", mode: "always" };
  assert.equal(pilot.enable(offer, grant, () => 10), "enabled");
  pilot.start(task);
  pilot.compact(task.id, "committed", true);
  pilot.context(task, "missing");
  assert.equal(pilot.settle(task.id, { completed: false }).contextTokens, null);
  assert.deepEqual(pilot.status(), { active: false, reason: "usage_unverified", contextTokens: null });
  assert.equal(pilot.enable({
    ...offer, id: "new",
    comparison: {
      plan: { ...comparison.plan, revision: "later" },
      rows: comparison.rows.map(row => ({ ...row, revision: "later" })),
    },
  }, grant, () => 10), "token_bound_required");
  assert.equal(pilot.invalidate().restored, true);
  assert.equal(pilot.start({ ...task, id: "next" }), false);
});

test("scope changes, expiry, and revocation cannot carry an enabled trial into a new task", () => {
  const { plan, rows } = experiment();
  const comparison = {
    plan: { ...plan, scope, source: "measured" }, rows: rows.map(row => ({ ...row, scope })),
  };
  let time = 1;
  const offer = { id: "offer", comparison, expiresAt: 2, maxTasks: 2, tokens: [1, 30] };
  const grant = { scope, action: "remind", mode: "always" };
  const first = createPilot({ scope, decision, now: () => time, claimEvidence });
  const restarted = createPilot({ scope, decision, now: () => time, claimEvidence });
  assert.equal(first.enable(offer, grant, () => 10), "enabled");
  assert.equal(restarted.status().active, false);
  assert.equal(first.start({ ...task, scope: { ...scope, environment: "changed" } }), false);
  assert.equal(first.start({ ...task, scope: { ...scope, decisionRevision: "new" } }), false);
  assert.equal(first.stop("revoked").restored, true);
  first.start(task);
  first.compact(task.id, "success", true);
  assert.equal(first.context(task, "missing").status, "preview");

  assert.equal(restarted.enable(offer, grant, () => 10), "enabled");
  restarted.start(task);
  restarted.compact(task.id, "success", true);
  time = 2;
  assert.equal(restarted.context(task, "missing").status, "preview");
  assert.equal(restarted.status().reason, "expired");
});

test("the approved Token maximum bounds the whole trial", () => {
  const { plan, rows } = experiment();
  const comparison = {
    plan: { ...plan, scope, source: "measured" }, rows: rows.map(row => ({ ...row, scope })),
  };
  const offer = { id: "offer", comparison, expiresAt: 50, maxTasks: 5, tokens: [1, 22] };
  const grant = { scope, action: "remind", mode: "always" };
  const pilot = createPilot({ scope, decision, now: () => 1, claimEvidence });
  assert.equal(pilot.enable(offer, grant, () => 10), "enabled");
  for (const [id, actual] of [["first", 4], ["second", 9]]) {
    const next = { ...task, id };
    pilot.start(next);
    pilot.compact(id, id, true);
    assert.equal(pilot.context(next, "missing").status, "applied");
    pilot.settle(id, { completed: true, contextTokens: actual });
  }
  const next = { ...task, id: "third" };
  pilot.start(next);
  pilot.compact(next.id, next.id, true);
  assert.equal(pilot.context(next, "missing").status, "preview");
  assert.equal(pilot.status().reason, "budget");
  assert.equal(pilot.status().contextTokens, 13);
});

test("separate local evidence claimers cannot consume the same evidence twice", () => {
  const directory = mkdtempSync(join(tmpdir(), "morphd-claims-"));
  try {
    assert.equal(localEvidenceClaims(directory)(scope, "evidence"), true);
    assert.equal(localEvidenceClaims(directory)(scope, "evidence"), false);
    assert.equal(localEvidenceClaims(directory)({ ...scope, project: "beta" }, "evidence"), true);
  } finally {
    rmSync(directory, { recursive: true });
  }
});

test("paired inputs cannot be recycled, rates use judged tasks only", () => {
  const { plan, rows } = experiment();
  const report = compare(plan, rows);
  assert.equal(report.metrics.native.recurrenceRate, 1);
  assert.equal(report.metrics.conditional.completionRate, 10 / 12);
  assert.equal(report.splits.holdout.native.judged, 2);
  const cases = plan.cases.map((c, i) => i === 1 ? { ...c, input: plan.cases[0].input } : c);
  const reused = rows.map(r => r.id === cases[1].id ? { ...r, input: cases[1].input } : r);
  assert.equal(compare({ ...plan, cases }, reused).decision, "insufficient");
});

function controlled() {
  const { plan, rows } = experiment();
  const comparison = {
    plan: { ...plan, scope, source: "measured" }, rows: rows.map(r => ({ ...r, scope })),
  };
  const offer = { id: "offer", tokens: [1, 30], maxTasks: 2, expiresAt: 30, comparison };
  const grant = { scope, action: "remind", mode: "ask", offerId: "offer" };
  let state = null;
  const control = {
    read: () => state,
    replace(expected, next) {
      if (state !== expected) return false;
      state = next;
      return true;
    },
  };
  const pilot = createPilot({ scope, decision, claimEvidence, control, now: () => 1 });
  return { pilot, control, offer, grant };
}

test("preview is inert, authorization is exact and external switch is verified", () => {
  const { pilot, offer, grant, control } = controlled();
  const preview = pilot.preview(offer);
  assert.deepEqual(preview.tokens, [1, 30]);
  assert.equal(preview.action, "remind");
  assert.equal(preview.mode, "ask");
  assert.equal(control.read(), null);
  assert.equal(pilot.enable(offer, grant, () => 10), "enabled");
  assert.equal(control.read(), scope.fixRevision);
  assert.equal(pilot.audit().effective, scope.fixRevision);
  assert.equal(pilot.stop("revoked").restored, true);
  assert.equal(control.read(), null);
  assert.equal(pilot.audit().reason, "revoked");
});

test("manual switch edits and missing readback stop without overwriting", () => {
  const { pilot, offer, grant, control } = controlled();
  assert.equal(pilot.enable(offer, grant, () => 10), "enabled");
  pilot.start(task);
  pilot.compact(task.id, "done", true);
  control.replace(scope.fixRevision, "manual");
  assert.equal(pilot.context(task, "missing").status, "preview");
  assert.equal(pilot.audit().restored, false);
  assert.equal(control.read(), "manual");
  const bad = controlled();
  bad.control.replace = () => true;
  assert.equal(bad.pilot.enable(bad.offer, bad.grant, () => 10), "control_conflict");
  assert.equal(bad.pilot.status().active, false);
});

test("silent tasks and nonfinal events never count as successful trials", () => {
  const { pilot, offer, grant, control } = controlled();
  pilot.enable(offer, grant, () => 10);
  pilot.start(task);
  pilot.compact(task.id, "done", true);
  pilot.context(task, "missing");
  assert.equal(pilot.settle(task.id, { retrying: true }), null);
  assert.equal(pilot.settle(task.id, { completed: true, contextTokens: 8 }).corrected, null);
  assert.equal(pilot.audit().metrics.recurrenceRate, null);
  assert.equal(pilot.audit().metrics.unknown, 1);
  assert.equal(pilot.audit().usage.context, 8);
  pilot.invalidate();
  assert.equal(control.read(), null);
});

test("the adapter must verify recovery even if the control refuses a write", () => {
  const { pilot, offer, grant, control } = controlled();
  pilot.enable(offer, grant, () => 10);
  control.replace = () => false;
  assert.equal(pilot.stop().restored, false);
  assert.equal(pilot.audit().reason, "control_conflict");
  assert.equal(pilot.status().active, false);
});

test("the simulated agent consumes context only, independent of outcome labels", () => {
  assert.equal(JSON.parse(simulateHost({ database: null })).database, null);
  assert.equal(JSON.parse(simulateHost({})).database, "PostgreSQL");
  assert.equal(JSON.parse(simulateHost({}, "Use SQLite.")).database, "SQLite");
  assert.equal(JSON.parse(simulateHost({ database: "SQLite" })).database, "SQLite");
});

test("usage plans include replay, retries and verification, unknown costs cannot pass a cap", () => {
  const { pilot, offer, grant } = controlled();
  const work = {
    candidate: { input: [2, 4], output: [1, 3], retry: [0, 7] },
    replay: { input: [5, 6], output: [2, 4], retry: [0, 0] },
    verification: { input: [1, 2], output: [1, 2], retry: [0, 0] },
  };
  const planned = pilot.preview({ ...offer, work });
  assert.deepEqual(planned.tokens, [13, 58]);
  assert.equal(pilot.preview({ ...offer, work: { ...work, replay: null } }).eligible, false);
  assert.equal(pilot.preview({ ...offer, work, hardLimit: 57 }).eligible, false);
  assert.equal(pilot.preview({ ...offer, work, hardLimit: 58 }).eligible, true);
  assert.equal(pilot.preview({ ...offer, hardLimit: 0 }).eligible, false);
  const capped = { ...offer, work, hardLimit: 58 };
  assert.equal(pilot.enable(capped, grant, () => 10), "token_bound_required");
  const actualUsage = {
    candidate: { input: 3, output: 1, retry: 2 },
    replay: { input: 6, output: 2, retry: 0 },
    verification: { input: 2, output: 1, retry: 0 },
  };
  assert.equal(pilot.enable({ ...capped, actualUsage }, grant, () => 10), "enabled");
  assert.deepEqual(pilot.audit().usage, { input: 11, output: 4, retry: 2, context: 0 });
});

test("a trial reports counterexamples, interruptions and unscored tasks separately", () => {
  const { pilot, offer, grant, control } = controlled();
  pilot.enable(offer, grant, () => 10);
  pilot.start(task);
  pilot.settle(task.id, { completed: true });
  pilot.start({ ...task, id: "guard", relevant: false });
  pilot.settle("guard", { completed: true, guardFailed: true, interruptions: 1 });
  const { metrics, reason } = pilot.audit();
  assert.equal(metrics.unknown, 1);
  assert.equal(metrics.judged, 0);
  assert.equal(metrics.guardFailures, 1);
  assert.equal(metrics.interruptions, 1);
  assert.equal(reason, "regression");
  assert.equal(control.read(), null);
});
