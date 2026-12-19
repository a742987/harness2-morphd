import { resolve } from "node:path";
import { createPilot } from "./index.mjs";

const values = { sqlite: "SQLite", postgresql: "PostgreSQL" };
const marker = database => `Project database: ${database}`;
const markerIn = (content, text) => content.split(/\r?\n/).some(line => line.trim() === text);

function mentions(message, text) {
  const content = message?.content;
  if (typeof content === "string") return markerIn(content, text);
  return Array.isArray(content) && content.some(part =>
    part?.type === "text" && typeof part.text === "string" && markerIn(part.text, text));
}

/** Native Pi observer. No model calls, history import, context changes or settings writes. */
export default function morphd(pi) {
  let decision;
  let active;
  let revision = 0;
  let taskSequence = 0;
  let last = "No observation yet.";
  let lastProject;
  let pending;
  let judged = 0;
  let repeated = 0;
  function forgetResults() {
    pending = undefined;
    judged = repeated = 0;
  }
  const project = ctx => resolve(ctx.cwd);
  const environment = ctx => JSON.stringify([ctx.model?.provider, ctx.model?.id]);

  function reset() {
    active?.pilot.invalidate();
    active = undefined;
  }

  function current(ctx) {
    if (pending && (pending.project !== project(ctx) || pending.environment !== environment(ctx))) {
      forgetResults();
      last = "Observation scope changed.";
    }
    if (active && (active.event.scope.project !== project(ctx)
        || active.event.scope.environment !== environment(ctx))) {
      reset();
      last = "Observation scope changed.";
    }
    return active;
  }

  pi.registerCommand("morphd", {
    description: "Observe one database decision across Pi compaction",
    handler(args, ctx) {
      if (!ctx.hasUI || !ctx.isIdle()) return;
      const action = args.trim().toLowerCase();
      const notify = message => ctx.ui.notify(message, "info");
      current(ctx);
      const cwd = project(ctx);
      if (action === "status") return notify(lastProject === cwd ? last : "No observation yet.");
      if (action === "corrected" || action === "verified") {
        if (!pending || active || pending.revision !== decision?.revision) return;
        judged++;
        if (action === "corrected") repeated++;
        const cause = pending.present && action === "corrected"
          ? " Marker was present. Cause unresolved." : "";
        last = "Repeated corrections: " + repeated + "/" + judged + "." + cause;
        pending = undefined;
        return notify(last);
      }
      if (action === "off") {
        pending = undefined;
        reset();
        lastProject = cwd;
        last = "Observation stopped.";
        return notify(last);
      }
      if (action === "clear") {
        forgetResults();
        reset();
        decision = undefined;
        lastProject = cwd;
        last = "Decision cleared.";
        return notify(last);
      }
      const value = Object.hasOwn(values, action) ? values[action] : null;
      if (value) {
        forgetResults();
        reset();
        decision = { database: value, revision: String(++revision), project: cwd };
        lastProject = cwd;
        last = `Decision recorded for this session. For the marker check, use “${marker(value)}” in a user message.`;
        return notify(last);
      }
      if (action === "observe" && decision?.project === cwd) {
        if (current(ctx)) return notify("An observation is already armed.");
        pending = undefined;
        const scope = {
          host: "pi", project: decision.project, build: "unverified",
          environment: environment(ctx), decisionRevision: decision.revision,
          fixRevision: "reminder-1",
        };
        const event = { id: String(++taskSequence), scope, relevant: true };
        const pilot = createPilot({ scope, decision });
        pilot.start(event);
        active = { event, pilot, before: false, committed: false };
        lastProject = cwd;
        last = "Observing the next relevant task.";
        return notify(last);
      }
      notify("Use /morphd sqlite, postgresql, observe, corrected, verified, status, off or clear.");
    },
  });

  function changed(messages) {
    const found = messages.some(message => message?.role === "user"
      && Object.values(values).some(value => value !== decision.database
        && mentions(message, marker(value))));
    if (found) {
      reset();
      forgetResults();
      decision = undefined;
      last = "Project decision changed or conflicting markers found. Confirm the current database.";
    }
    return found;
  }

  pi.on("session_before_compact", (event, ctx) => {
    const task = current(ctx);
    if (!task || !decision) return;
    const entries = event.branchEntries ?? [];
    if (changed(entries.filter(e => e?.type === "message").map(e => e.message))) return;
    task.before = entries.some(entry =>
      entry?.type === "message" && entry.message?.role === "user"
        && mentions(entry.message, marker(decision.database))) === true;
  });
  pi.on("session_compact_failed", (_event, ctx) => {
    const task = current(ctx);
    if (task) task.before = false;
  });
  pi.on("session_compact", (event, ctx) => {
    const task = current(ctx);
    if (!task) return;
    if (task.pilot.compact(task.event.id, event.compactionEntry?.id, true)) {
      task.committed = true;
      task.checked = task.before;
      task.before = false;
    }
  });
  pi.on("context_with_system", (event, ctx) => {
    const task = current(ctx);
    if (!task?.checked || !Array.isArray(event.messages) || !decision) return;
    if (changed(event.messages)) return;
    const present = event.messages.some(message => mentions(message, marker(decision.database)));
    const result = task.pilot.context(task.event, present ? "present" : "missing");
    if (result?.status === "preview") task.preview = result.text;
    if (present) task.present = true;
  });
  pi.on("agent_settled", (event, ctx) => {
    const task = current(ctx);
    if (!task || !ctx.isIdle() || event.retrying || event.final === false) return;
    if (task.committed && !event.aborted && !event.error && (task.present || task.preview)) {
      pending = { project: project(ctx), environment: environment(ctx),
        revision: decision.revision, present: task.present };
    }
    task.pilot.settle(task.event.id);
    last = event.aborted ? "Task cancelled. Outcome unknown."
      : !task.committed ? "No successful compaction. Outcome unknown."
      : task.present ? "Decision marker found in native context. Task outcome unknown."
      : task.preview ? `Preview only. ${task.preview} Task outcome unknown.`
      : "Successful compaction. Decision retention and task outcome unknown.";
    reset();
    if (ctx.hasUI) ctx.ui.notify(last, "info");
  });
  pi.on("model_select", () => {
    reset();
    forgetResults();
    last = "Observation scope changed.";
  });
  function clearSession() {
    forgetResults();
    reset();
    decision = undefined;
    lastProject = undefined;
    last = "No observation yet.";
  }
  pi.on("session_start", clearSession);
  pi.on("session_tree", clearSession);
  pi.on("session_shutdown", clearSession);
}
