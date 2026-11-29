import type { Candidate, FeedbackPrompt, Status } from "./types";

// Defensive client-side mirror of the server's presentation suppression (contract
// wave 2, reasons "kind_suppressed" / project mute). The engine remains the source
// of truth; the UI only hides what the server already suppressed so a muted kind
// never flashes into the primary inbox between refreshes (FR-C13 / §5.9).
export function suppressedKindMap(
  feedback?: { prompts: FeedbackPrompt[] } | null,
): Map<string, Set<string>> {
  const map = new Map<string, Set<string>>();
  for (const prompt of feedback?.prompts || []) {
    const kinds = prompt.suppressed_kinds || [];
    if (!kinds.length) continue;
    const set = map.get(prompt.project_id) || new Set<string>();
    for (const kind of kinds) set.add(String(kind));
    map.set(prompt.project_id, set);
  }
  return map;
}

export function mutedProjectIds(feedback?: { prompts: FeedbackPrompt[] } | null): Set<string> {
  const ids = new Set<string>();
  for (const prompt of feedback?.prompts || []) {
    if (prompt.project_muted) ids.add(prompt.project_id);
  }
  return ids;
}

export function isSuppressedFromInbox(
  candidate: Candidate,
  feedback?: { prompts: FeedbackPrompt[] } | null,
): boolean {
  if (candidate.presentation_reason === "kind_suppressed") return true;
  if (candidate.presentation_reason === "project_muted") return true;
  if (mutedProjectIds(feedback).has(candidate.project_id)) return true;
  return Boolean(suppressedKindMap(feedback).get(candidate.project_id)?.has(candidate.kind));
}

export function isReadyToShow(candidate: Candidate, now = Date.now()): boolean {
  return !candidate.present_after || new Date(candidate.present_after).getTime() <= now;
}

// The primary inbox exactly as Home/History should present it: needs_apply, not
// ignored, presentation-ready, and not muted by kind or project.
export function inboxCandidates(
  candidates: Candidate[],
  feedback?: Status["feedback"] | null,
): Candidate[] {
  return candidates.filter(
    (candidate) =>
      candidate.state === "needs_apply" &&
      !candidate.feedback?.some((item) => item.reason === "ignore") &&
      isReadyToShow(candidate) &&
      !isSuppressedFromInbox(candidate, feedback),
  );
}
