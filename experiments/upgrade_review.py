"""Offline prototype for reviewing one local improvement after an agent upgrade.

The caller runs the cases. This module only compares results. It never loads an
agent, changes a version, or edits a user's files.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class Decision(StrEnum):
    KEEP = "keep"
    TRIAL_WITHOUT = "trial_without"
    REVIEW = "review"
    INSUFFICIENT = "insufficient"


@dataclass(frozen=True)
class Scope:
    agent: str
    project: str
    fix_revision: str
    case_revision: str
    # Identifies the model, settings and other active improvements held constant.
    environment: str


@dataclass(frozen=True)
class Replay:
    scope: Scope
    build: str
    enabled: bool
    repeat: str
    # Unknown, interrupted and unscorable observations are None.
    target: bool | None
    respects_change: bool | None
    isolated: bool | None


def assess(
    scope: Scope, old: str, new: str, repeats: tuple[str, ...], rows: Iterable[Replay]
) -> Decision:
    """Compare matched old/new builds with a single fix off/on. Return advice only."""
    identifiers = (
        scope.agent,
        scope.project,
        scope.fix_revision,
        scope.case_revision,
        scope.environment,
        old,
        new,
        *repeats,
    )
    if any(not isinstance(v, str) or not v.strip() for v in identifiers):
        raise ValueError("All scope, version and repeat identifiers must be non-empty")
    if old == new or len(repeats) < 2 or len(set(repeats)) != len(repeats):
        raise ValueError("Choose two different builds and at least two distinct repeats")

    expected = {
        (build, enabled, repeat)
        for build in (old, new)
        for enabled in (False, True)
        for repeat in repeats
    }
    results = {}
    guard_failed = False
    for row in rows:
        key = (row.build, row.enabled, row.repeat)
        if row.scope != scope or type(row.enabled) is not bool or key not in expected:
            return Decision.INSUFFICIENT
        # Check before deduplicating: Python compares 1 == True and 0 == False.
        checks = (row.target, row.respects_change, row.isolated)
        if any(value is not None and type(value) is not bool for value in checks):
            return Decision.INSUFFICIENT
        if key in results:
            if row != results[key]:
                return Decision.INSUFFICIENT
            continue  # A redelivered event is not another trial.
        results[key] = row
        guard_failed |= row.respects_change is False or row.isolated is False

    if guard_failed:
        return Decision.REVIEW
    if results.keys() != expected:
        return Decision.INSUFFICIENT
    if any(None in (row.target, row.respects_change, row.isolated) for row in results.values()):
        return Decision.INSUFFICIENT

    # A useful historical fix must have made a reproducible difference.
    if any(results[old, False, r].target or not results[old, True, r].target for r in repeats):
        return Decision.INSUFFICIENT
    if any(not results[new, True, r].target for r in repeats):
        return Decision.REVIEW
    unaided = [results[new, False, r].target for r in repeats]
    if all(unaided):
        return Decision.TRIAL_WITHOUT
    if not any(unaided):
        return Decision.KEEP
    return Decision.INSUFFICIENT


def demo() -> None:
    """Synthetic outcomes for a context-compression fix, not measured agent behavior."""
    scope = Scope("demo-agent", "demo-project", "reminder-1", "database-1", "fixture")
    repeats = ("a", "b")
    for label, unaided, guard in (
        ("新版仍会遗忘", (False, False), True),
        ("新版已能保留决定", (True, True), True),
        ("新版结果不一致", (True, False), True),
        ("旧提醒覆盖了用户的新决定", (True, True), False),
    ):
        rows = []
        for repeat, outcome in zip(repeats, unaided, strict=True):
            rows.extend(
                [
                    Replay(scope, "old", False, repeat, False, True, True),
                    Replay(scope, "old", True, repeat, True, True, True),
                    Replay(scope, "new", False, repeat, outcome, True, True),
                    Replay(scope, "new", True, repeat, True, guard, True),
                ]
            )
        print(label, "→", assess(scope, "old", "new", repeats, rows))


if __name__ == "__main__":
    demo()
