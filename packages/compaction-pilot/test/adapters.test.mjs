import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { observeDsh } from "../dsh.mjs";
import { createPilot } from "../index.mjs";
import morphd from "../pi.js";

test("Pi previews once at final idle, after successful compaction only", () => {
  const hooks = new Map();
  const commands = new Map();
  const notices = [];
  const pi = {
    registerCommand: (name, command) => commands.set(name, command),
    on: (name, callback) => hooks.set(name, callback),
  };
  morphd(pi);
  let idle = true;
  const ctx = {
    hasUI: true, isIdle: () => idle, cwd: "alpha", model: { provider: "demo", id: "test" },
    ui: { notify: text => notices.push(text) },
  };
  const command = action => commands.get("morphd").handler(action, ctx);
  const emit = (name, event) => hooks.get(name)?.(event, ctx);
  command("sqlite");
  command("observe");
  idle = false;
  const branchEntries = [{ type: "message", message: {
    role: "user", content: [{ type: "text", text: "Project database: SQLite" }],
  } }];
  emit("session_before_compact", { branchEntries });
  emit("session_compact_failed", {});
  assert.equal(emit("context_with_system", { messages: [] }), undefined);
  emit("session_before_compact", { branchEntries });
  emit("session_compact", { compactionEntry: { id: "saved" } });
  emit("session_compact", { compactionEntry: { id: "saved" } });
  assert.equal(emit("context_with_system", { messages: [] }), undefined);
  emit("agent_end", {});
  emit("agent_settled", {});
  assert.equal(notices.length, 2);
  idle = true;
  emit("agent_settled", {});
  emit("agent_settled", {});
  assert.equal(notices.length, 3);
  assert.match(notices.at(-1), /Preview only/);
  command("observe");
  emit("session_before_compact", { branchEntries });
  emit("session_compact", { compactionEntry: { id: "saved-again" } });
  emit("context_with_system", { messages: [{ content: "Project database: SQLite" }] });
  emit("agent_settled", {});
  assert.match(notices.at(-1), /native context/);
  command("observe");
  command("postgresql");
  emit("agent_settled", {});
  assert.match(notices.at(-1), /PostgreSQL/);
  command("observe");
  ctx.cwd = "beta";
  emit("agent_settled", {});
  assert.equal(notices.at(-1), "Observing the next relevant task.");
  command("observe");
  command("status");
  assert.equal(notices.at(-1), "No observation yet.");
});

const repo = fileURLToPath(new URL("../../../", import.meta.url));
const python = process.env.MORPHD_TEST_PYTHON ?? join(repo, ".venv-win", "Scripts", "python.exe");

test("dsh v3 fake proves task collection without inferring a compaction", {
  skip: !existsSync(python) && "Set MORPHD_TEST_PYTHON to the absolute test interpreter path",
}, () => {
  const tmp = mkdtempSync(join(tmpdir(), "morphd-compaction-"));
  try {
    const env = { PYTHONUTF8: "1", SystemRoot: process.env.SystemRoot };
    for (const key of ["PATH", "DSH_HOME", "MORPHD_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"]) {
      env[key] = join(tmp, key);
      mkdirSync(env[key]);
    }
    const project = join(tmp, "project");
    mkdirSync(project);
    execFileSync(python, ["-X", "utf8", join(repo, "tests", "fakes", "dsh"),
      "--profile", "test", "--session-id", "synthetic-dsh", "Produce hello.txt"],
    { cwd: project, env, windowsHide: true });
    const [session] = readdirSync(env.DSH_HOME + "/sessions", { recursive: true })
      .filter(name => name.endsWith("session.v3.jsonl"));
    const [header, ...events] = readFileSync(join(env.DSH_HOME, "sessions", session), "utf8")
      .trim().split("\n").map(line => JSON.parse(line));
    const scope = {
      host: "dsh", project, build: "fake", environment: "fake", decisionRevision: "none",
      fixRevision: "reminder-1",
    };
    const pilot = createPilot({ scope, decision: { revision: "none", database: null } });
    const [receipt] = observeDsh(pilot, scope, header, events);
    assert.equal(receipt.completed, true);
    assert.equal(receipt.compacted, false);
    assert.equal(receipt.corrected, null);
    assert.deepEqual(observeDsh(pilot, scope, header, events), []);
    const [unknown] = observeDsh(pilot, scope, header, [
      { type: "turn/start", data: { turn: 2 } },
      { type: "turn/end", data: { turn: 2, reason: { kind: "future-kind" } } },
    ]);
    assert.equal(unknown.completed, null);
  } finally {
    rmSync(tmp, { recursive: true });
  }
});

test("Pi binds explicit corrections to one settled task and never infers them from silence", () => {
  const hooks = new Map();
  const notices = [];
  let command;
  const ctx = { cwd: "alpha", model: { id: "1" }, isIdle: () => true, hasUI: true,
    ui: { notify: text => notices.push(text) } };
  morphd({ on: (name, fn) => hooks.set(name, fn), registerCommand: (_, c) => { command = c; } });
  const run = action => command.handler(action, ctx);
  run("sqlite");
  run("observe");
  hooks.get("session_before_compact")({ branchEntries: [
    { type: "message", message: { role: "user", content: "Project database: SQLite" } },
  ] }, ctx);
  hooks.get("session_compact")({ compactionEntry: { id: "a" } }, ctx);
  hooks.get("context_with_system")({ messages: [] }, ctx);
  hooks.get("agent_settled")({ retrying: true }, ctx);
  assert.equal(notices.length, 2);
  hooks.get("agent_settled")({}, ctx);
  run("corrected");
  run("corrected");
  run("status");
  assert.match(notices.at(-1), /1\/1/);
  run("postgresql");
  run("corrected");
  run("status");
  assert.doesNotMatch(notices.at(-1), /1\/1/);
});

test("a newer database marker suppresses the old Pi preview", () => {
  const hooks = new Map();
  const notices = [];
  let command;
  const ctx = { cwd: "alpha", model: { id: "1" }, isIdle: () => true, hasUI: true,
    ui: { notify: text => notices.push(text) } };
  morphd({ on: (name, fn) => hooks.set(name, fn), registerCommand: (_, c) => { command = c; } });
  command.handler("sqlite", ctx);
  command.handler("observe", ctx);
  hooks.get("session_before_compact")({ branchEntries: [
    { type: "message", message: { role: "user", content: "Project database: SQLite" } },
  ] }, ctx);
  hooks.get("session_compact")({ compactionEntry: { id: "a" } }, ctx);
  hooks.get("context_with_system")({ messages: [
    { role: "user", content: "Project database: PostgreSQL" },
  ] }, ctx);
  hooks.get("agent_settled")({}, ctx);
  command.handler("status", ctx);
  assert.match(notices.at(-1), /decision changed/i);
  assert.equal(notices.some(text => text.includes("Preview only")), false);
});
