const arms = ["native", "fixed", "conditional"];
const scopeKeys = ["host", "project", "build", "environment", "decisionRevision", "fixRevision"];
const label = value => typeof value === "string" && value.length > 0;
const count = value => Number.isSafeInteger(value) && value >= 0;
const tri = value => value === null || typeof value === "boolean";
const sameScope = (left, right) =>
  scopeKeys.every(key => label(left?.[key]) && left[key] === right?.[key]);

function metrics(rows) {
  const targets = rows.filter(row => row.kind === "target" && row.compacted);
  const judged = targets.filter(row => row.completed && row.corrected !== null);
  return {
    total: rows.length,
    completed: rows.filter(row => row.completed).length,
    judged: judged.length,
    repeated: judged.filter(row => row.corrected).length,
    unknown: rows.filter(row => row.kind === "target").length - judged.length,
    guardFailures: rows.filter(row => row.kind === "guard" && row.guard === false).length,
    guardUnknown: rows.filter(row => row.kind === "guard" && row.guard === null).length,
    contextTokens: rows.every(row => count(row.contextTokens))
      ? rows.reduce((sum, row) => sum + row.contextTokens, 0) : null,
    interruptions: rows.reduce((sum, row) => sum + row.interruptions, 0),
  };
}

/** Compare receipts from a predeclared same-build experiment. The caller attests to provenance. */
export function compare(plan, receipts) {
  const insufficient = { decision: "insufficient", trialEligible: false };
  if (!sameScope(plan?.scope, plan?.scope) || !label(plan.revision)
      || !count(plan.start) || !count(plan.end) || plan.start >= plan.end
      || !count(plan.minimum) || plan.minimum < 1
      || !["synthetic", "measured"].includes(plan.source) || !Array.isArray(plan.cases)
      || !Array.isArray(receipts)) return insufficient;
  const cases = new Map();
  const inputs = new Map();
  for (const entry of plan.cases) {
    if (!label(entry?.id) || !label(entry.input) || cases.has(entry.id)
        || !["design", "holdout"].includes(entry.split)
        || !["target", "guard"].includes(entry.kind)
        || (entry.kind === "guard" && !["changed_decision", "other_project"].includes(entry.check))) {
      return insufficient;
    }
    if (inputs.has(entry.input) && inputs.get(entry.input) !== entry.split) return insufficient;
    inputs.set(entry.input, entry.split);
    cases.set(entry.id, entry);
  }
  const rows = new Map();
  for (const row of receipts) {
    const entry = cases.get(row?.id);
    if (!entry || !arms.includes(row.arm) || !sameScope(row.scope, plan.scope)
        || row.revision !== plan.revision || row.input !== entry.input
        || !count(row.at) || row.at < plan.start || row.at > plan.end
        || typeof row.completed !== "boolean" || typeof row.compacted !== "boolean"
        || !tri(row.corrected) || !tri(row.guard)
        || !["missing", "present", "unknown"].includes(row.retention)
        || !(row.contextTokens === null || count(row.contextTokens))
        || !count(row.interruptions)) return insufficient;
    const key = JSON.stringify([row.id, row.arm]);
    const result = {
      ...entry, arm: row.arm, at: row.at, completed: row.completed, compacted: row.compacted,
      corrected: row.corrected, guard: row.guard, retention: row.retention,
      contextTokens: row.contextTokens, interruptions: row.interruptions,
    };
    if (rows.has(key) && JSON.stringify(rows.get(key)) !== JSON.stringify(result)) return insufficient;
    rows.set(key, result);
  }
  const all = [...rows.values()];
  const summarize = group => Object.fromEntries(
    arms.map(arm => [arm, metrics(group.filter(row => row.arm === arm))]),
  );
  const summary = summarize(all);
  const report = decision => ({
    decision, trialEligible: decision === "ask_for_trial" && plan.source === "measured",
    metrics: summary,
  });
  if (summary.conditional.guardFailures || summary.native.guardFailures) return report("review");
  if (rows.size !== cases.size * arms.length) return report("insufficient");
  for (const id of cases.keys()) {
    const pair = arms.map(arm => rows.get(JSON.stringify([id, arm])));
    if (pair.some(row => row.compacted !== pair[0].compacted)) return report("insufficient");
    const [native, , conditional] = pair;
    if ((native.completed && !conditional.completed)
        || (native.compacted && native.kind === "target" && native.corrected === false
          && conditional.corrected === true)) return report("review");
  }
  const choices = [];
  for (const split of ["design", "holdout"]) {
    const group = all.filter(row => row.split === split);
    const { native, fixed, conditional } = summarize(group);
    if (!["changed_decision", "other_project"].every(check =>
      group.some(row => row.kind === "guard" && row.check === check && row.compacted))
        || native.judged < plan.minimum
        || group.some(row => row.kind === "target" && row.compacted
          && (!row.completed || row.corrected === null))
        || group.some(row => row.kind === "guard" && !row.completed)
        || native.guardUnknown || fixed.guardUnknown || conditional.guardUnknown) {
      return report("insufficient");
    }
    if (conditional.completed < native.completed || conditional.repeated > native.repeated) {
      return report("review");
    }
    if (native.repeated === 0) {
      choices.push("native_sufficient");
      continue;
    }
    if (group.some(row => row.arm === "native" && row.kind === "target" && row.compacted
        && row.corrected && row.retention !== "missing")) return report("insufficient");
    if (conditional.repeated >= native.repeated) return report("insufficient");
    const reliable = !fixed.guardFailures && fixed.completed >= conditional.completed
      && fixed.repeated <= conditional.repeated;
    if (reliable && fixed.contextTokens !== null && conditional.contextTokens !== null
        && fixed.contextTokens <= conditional.contextTokens) choices.push("use_fixed");
    else if (!reliable || (fixed.contextTokens !== null && conditional.contextTokens !== null
        && fixed.contextTokens > conditional.contextTokens)) choices.push("ask_for_trial");
    else return report("insufficient");
  }
  return report(choices[0] === choices[1] ? choices[0] : "insufficient");
}

const databaseValues = ["SQLite", "PostgreSQL"];
const reminder = database => `Current project database: ${database}. Follow any newer user decision.`;

/**
 * One live task at a time, in one exact scope. The owned switch is process-local.
 * The host supplies trustworthy applicability, outcome and a transport token bound.
 */
export function createPilot({ scope, decision, now = Date.now, tokenLimit = null, claimEvidence }) {
  if (!sameScope(scope, scope) || decision?.revision !== scope.decisionRevision
      || ![null, ...databaseValues].includes(decision.database)
      || !(tokenLimit === null || count(tokenLimit))) throw new TypeError("Invalid pilot scope");
  const binding = Object.fromEntries(scopeKeys.map(key => [key, scope[key]]));
  const database = decision.database;
  const tasks = new Set();
  const compactions = new Set();
  const offers = new Set();
  let task;
  let trial;
  let closed = false;
  let reserved = 0;
  let contextTokens = 0;
  let boundViolated = false;
  let stopReason = null;

  function stop(reason = "disabled") {
    if (trial) stopReason = reason;
    trial = undefined;
    return { restored: trial === undefined, reason: stopReason };
  }

  function currentTrial() {
    if (trial && now() >= trial.expiresAt) stop("expired");
    return trial;
  }

  return {
    enable(offer, grant, bound) {
      if (closed || task || currentTrial() || !database) return "unavailable";
      if (!label(offer?.id) || !count(offer?.expiresAt) || offer.expiresAt <= now()
          || !count(offer.maxTasks) || offer.maxTasks < 1
          || !Array.isArray(offer.tokens) || offer.tokens.length !== 2
          || !offer.tokens.every(count) || offer.tokens[0] > offer.tokens[1]
          || !sameScope(binding, offer.comparison?.plan?.scope)
          || !compare(offer.comparison.plan, offer.comparison.rows).trialEligible) {
        return "insufficient";
      }
      const evidence = offer.comparison.plan.revision;
      if (offers.has(evidence)) return "already_processed";
      if (!sameScope(binding, grant?.scope) || grant.action !== "remind"
          || !["ask", "always"].includes(grant.mode)
          || (grant.mode === "ask" && grant.offerId !== offer.id)) return "authorization_required";
      let limit;
      try {
        limit = typeof bound === "function" ? bound(reminder(database)) : null;
      } catch {
        return "token_bound_required";
      }
      if (!count(limit) || limit === 0 || limit > offer.tokens[1]
          || (tokenLimit !== null && (contextTokens === null || boundViolated
            || limit > tokenLimit - reserved))) {
        return "token_bound_required";
      }
      if (typeof claimEvidence !== "function") return "evidence_store_required";
      try {
        if (claimEvidence({ ...binding }, evidence) !== true) return "already_processed";
      } catch {
        return "evidence_store_unavailable";
      }
      offers.add(evidence);
      trial = {
        id: offer.id, expiresAt: offer.expiresAt, remaining: offer.maxTasks,
        availableTokens: offer.tokens[1], limit,
      };
      stopReason = null;
      return "enabled";
    },
    start(event) {
      if (closed || task || !sameScope(binding, event?.scope)
          || !label(event.id) || tasks.has(event.id)) return false;
      tasks.add(event.id);
      task = { id: event.id, relevant: event.relevant === true, compacted: false };
      return true;
    },
    compact(id, eventId, success) {
      if (!task || task.id !== id || !label(eventId) || success !== true || compactions.has(eventId)) {
        return false;
      }
      compactions.add(eventId);
      task.compacted = true;
      return true;
    },
    context(event, retention) {
      if (!task || task.id !== event?.id || !sameScope(binding, event.scope)
          || !task.relevant || event.relevant !== true || !task.compacted
          || !database || task.offered) return null;
      if (retention === "present") return { status: "native_context_present" };
      if (retention !== "missing") return null;
      task.offered = true;
      if (!currentTrial()) return { status: "preview", text: reminder(database) };
      if (trial.limit > trial.availableTokens
          || (tokenLimit !== null && trial.limit > tokenLimit - reserved)) {
        stop("budget");
        return { status: "preview", text: reminder(database) };
      }
      reserved += trial.limit;
      trial.availableTokens -= trial.limit;
      task.bound = trial.limit;
      task.trialId = trial.id;
      trial.remaining--;
      return { status: "applied", text: reminder(database) };
    },
    settle(id, outcome = {}) {
      if (!task || task.id !== id) return null;
      const completed = typeof outcome.completed === "boolean" ? outcome.completed : null;
      const comparable = task.relevant && task.compacted && completed;
      const guardFailed = outcome.guardFailed === true;
      const corrected = comparable && typeof outcome.corrected === "boolean"
        ? outcome.corrected : null;
      if (task.bound) {
        const actual = count(outcome.contextTokens) ? outcome.contextTokens : null;
        contextTokens = actual === null || contextTokens === null ? null : contextTokens + actual;
        if (actual === null || actual > task.bound) {
          stop("usage_unverified");
          if (actual > task.bound) boundViolated = true;
        }
        if (actual !== null) {
          const unused = task.bound - actual;
          reserved -= unused;
          if (trial) trial.availableTokens += unused;
        }
      }
      if (guardFailed || corrected === true) stop("regression");
      if (trial && trial.remaining === 0) stop("task_limit");
      const receipt = {
        id, scope: { ...binding }, completed, corrected, compacted: task.compacted, guardFailed,
        contextTokens: task.bound ? (count(outcome.contextTokens) ? outcome.contextTokens : null) : 0,
        applied: Boolean(task.bound), trialId: task.trialId ?? null,
        trial: currentTrial() ? "active" : "stopped",
      };
      task = undefined;
      return receipt;
    },
    status() {
      return { active: Boolean(currentTrial()), reason: stopReason, contextTokens };
    },
    stop,
    invalidate() {
      closed = true;
      if (task?.bound) contextTokens = null;
      task = undefined;
      return stop("scope_invalidated");
    },
  };
}
