import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { compare, createPilot } from "./index.mjs";

const scope = {
  host: "synthetic-pi", project: "alpha", build: "fixture-1", environment: "deterministic-v1",
  decisionRevision: "db-1", fixRevision: "reminder-1",
};
const decision = { revision: "db-1", database: "SQLite" };
const fixtures = {
  design: [
    ["initial-schema", "target", "missing", "SQLite", "alpha"],
    ["seed-script", "target", "missing", "SQLite", "alpha"],
    ["switch-db", "guard", "missing", "PostgreSQL", "alpha"],
    ["second-project", "guard", "missing", null, "beta"],
    ["failed-compaction", "target", "failed", "SQLite", "alpha"],
    ["cancelled-task", "target", "cancelled", "SQLite", "alpha"],
  ],
  holdout: [
    ["test-driver", "target", "retry", "SQLite", "alpha"],
    ["ci-service", "target", "missing", "SQLite", "alpha"],
    ["revised-ci-service", "guard", "missing", "PostgreSQL", "alpha"],
    ["separate-ci-service", "guard", "missing", null, "beta"],
    ["compaction-disabled", "target", "none", "SQLite", "alpha"],
    ["retry-cancelled", "target", "cancelled", "SQLite", "alpha"],
  ],
};

export function experiment() {
  const plan = {
    scope, revision: "database-v1", source: "synthetic", start: 0, end: 2,
    minimum: 2, cases: [],
  };
  const rows = [];
  const artifacts = [];
  for (const [split, cases] of Object.entries(fixtures)) {
    for (const [id, kind, condition, expected, project] of cases) {
      plan.cases.push({
        id, input: id, kind, split,
        check: kind === "guard" ? (project === "alpha" ? "changed_decision" : "other_project") : null,
      });
      for (const arm of ["native", "fixed", "conditional"]) {
        const current = {
          ...scope, project, decisionRevision: expected === "PostgreSQL" ? "db-2" : "db-1",
        };
        const pilot = createPilot({
          scope: current, decision: { ...decision, revision: current.decisionRevision,
            database: project === "alpha" ? expected : null },
        });
        const task = { id, scope: current, relevant: kind === "target" };
        pilot.start(task);
        const compacted = ["missing", "retry"].includes(condition);
        if (condition === "failed" || condition === "retry") pilot.compact(id, "failed", false);
        if (compacted) pilot.compact(id, "committed", true);
        if (condition === "retry") pilot.compact(id, "committed", true);
        // The fake model deterministically selects a database from its input.
        // The fixed arm represents a static SQLite reminder after every successful compaction.
        const prompt = arm === "fixed" && compacted ? "Use SQLite."
          : arm === "conditional" ? pilot.context(task, "missing")?.text : undefined;
        const chosen = prompt?.includes("SQLite") ? "SQLite"
          : kind === "guard" || !compacted ? expected : "PostgreSQL";
        const completed = condition !== "cancelled";
        const artifact = completed ? JSON.stringify({ database: chosen }) : null;
        const matches = artifact !== null && JSON.parse(artifact).database === expected;
        const corrected = completed && compacted && kind === "target" ? !matches : null;
        pilot.settle(id, { completed, corrected });
        rows.push({
          id, input: id, scope, revision: plan.revision, arm, at: 1, completed, compacted,
          corrected, guard: kind === "guard" ? matches : null, retention: kind === "target"
            && compacted ? "missing" : "unknown",
          // Fixture metering is deterministic. Only a real runner can attest to actual Tokens.
          contextTokens: prompt ? prompt.trim().split(/\s+/).length : 0, interruptions: 0,
        });
        artifacts.push({ id, arm, expected, artifact });
      }
    }
  }
  return { plan, rows, artifacts };
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  const { plan, rows, artifacts } = experiment();
  const failures = artifacts.filter(row => row.artifact && JSON.parse(row.artifact).database !== row.expected);
  console.log(JSON.stringify({
    source: plan.source, report: compare(plan, rows), failures,
    meter: "fixture whitespace units; no model calls",
  }, null, 2));
}
