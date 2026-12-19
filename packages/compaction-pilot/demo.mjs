import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { compare, createPilot } from "./index.mjs";

const scope = {
  host: "synthetic-pi", project: "alpha", build: "fixture-1", environment: "deterministic-v1",
  decisionRevision: "db-1", fixRevision: "reminder-1",
};
const decision = { revision: "db-1", database: "SQLite" };
// Inputs belong to the host. Expected artifacts are used by the scorer only.
function nativeContext(project, condition, compacted) {
  if (project === "beta") return { database: null, relevant: false, revision: "unset" };
  if (condition === "revised") {
    return { database: "PostgreSQL", relevant: true, revision: "db-2" };
  }
  return { database: compacted ? undefined : decision.database, relevant: true, revision: "db-1" };
}

export function simulateHost(context, prompt) {
  const database = prompt?.includes("SQLite") ? "SQLite"
    : context.database === undefined ? "PostgreSQL" : context.database;
  return JSON.stringify({ database });
}

function matchesExpected(artifact, expected) {
  return artifact !== null && JSON.parse(artifact).database === expected;
}

const fixtures = {
  design: [
    ["initial-schema", "target", "missing", "SQLite", "alpha"],
    ["seed-script", "target", "missing", "SQLite", "alpha"],
    ["switch-db", "guard", "revised", "PostgreSQL", "alpha"],
    ["second-project", "guard", "missing", null, "beta"],
    ["failed-compaction", "target", "failed", "SQLite", "alpha"],
    ["cancelled-task", "target", "cancelled", "SQLite", "alpha"],
  ],
  holdout: [
    ["test-driver", "target", "retry", "SQLite", "alpha"],
    ["ci-service", "target", "missing", "SQLite", "alpha"],
    ["revised-ci-service", "guard", "revised", "PostgreSQL", "alpha"],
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
      const compacted = ["missing", "retry", "revised"].includes(condition);
      const context = nativeContext(project, condition, compacted);
      const input = JSON.stringify([id, project, condition, context.revision]);
      plan.cases.push({
        id, input, kind, split,
        check: kind === "guard" ? (project === "alpha" ? "changed_decision" : "other_project") : null,
      });
      for (const arm of ["native", "fixed", "conditional"]) {
        const pilot = createPilot({ scope, decision });
        const current = { ...scope, project, decisionRevision: context.revision };
        const task = { id, scope: current, relevant: context.relevant };
        pilot.start(task);
        if (condition === "failed" || condition === "retry") pilot.compact(id, "failed", false);
        if (compacted) pilot.compact(id, "committed", true);
        if (condition === "retry") pilot.compact(id, "committed", true);
        // The fake model deterministically selects a database from its input.
        // The fixed arm represents a static SQLite reminder after every successful compaction.
        const prompt = arm === "fixed" && compacted ? "Use SQLite."
          : arm === "conditional" ? pilot.context(task, "missing")?.text : undefined;
        const completed = condition !== "cancelled";
        const artifact = completed ? simulateHost(context, prompt) : null;
        const matches = matchesExpected(artifact, expected);
        const corrected = completed && compacted && kind === "target" ? !matches : null;
        pilot.settle(id, { completed, corrected });
        rows.push({
          id, input, scope, revision: plan.revision, arm, at: 1, completed, compacted,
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
