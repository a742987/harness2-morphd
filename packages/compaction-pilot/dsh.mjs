/** Consume only explicitly supplied v3 rows from the dsh adapter. */
export function observeDsh(pilot, scope, header, events) {
  if (scope.host !== "dsh" || header?.version !== 3 || header.type !== "session"
      || header.cwd !== scope.project
      || typeof header.id !== "string" || !header.id) return [];
  const receipts = [];
  for (const event of events) {
    const turn = event?.data?.turn;
    if (!Number.isSafeInteger(turn) || turn < 1) continue;
    const id = JSON.stringify([header.id, turn]);
    if (event.type === "turn/start") pilot.start({ id, scope, relevant: false });
    if (event.type === "turn/end") {
      const kind = event.data.reason?.kind;
      const completed = kind === "completed" ? true : kind === "error" ? false : null;
      const receipt = pilot.settle(id, { completed });
      if (receipt) receipts.push(receipt);
    }
  }
  return receipts;
}
