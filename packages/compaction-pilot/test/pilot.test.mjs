import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { compare, createPilot } from "../index.mjs";
import { experiment } from "../demo.mjs";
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
