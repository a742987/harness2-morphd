from dataclasses import replace

import pytest

from experiments.upgrade_review import Decision, Replay, Scope, assess

SCOPE = Scope("agent", "project", "reminder@1", "case@1", "model-a")
REPEATS = ("a", "b")


def evidence(*, needs_fix=False):
    return [
        Replay(
            SCOPE,
            build,
            enabled,
            repeat,
            target=enabled or (build == "new" and not needs_fix),
            respects_change=True,
            isolated=True,
        )
        for build in ("old", "new")
        for enabled in (False, True)
        for repeat in REPEATS
    ]


def decide(rows):
    return assess(SCOPE, "old", "new", REPEATS, rows)


def test_reversible_trial_only_when_new_build_works_unaided():
    rows = evidence()
    assert decide(reversed(rows)) == Decision.TRIAL_WITHOUT
    assert decide(rows + rows) == Decision.TRIAL_WITHOUT
    assert decide(evidence(needs_fix=True)) == Decision.KEEP


@pytest.mark.parametrize(
    "field", ["agent", "project", "case_revision", "fix_revision", "environment"]
)
def test_never_mix_evidence(field):
    rows = evidence()
    rows[0] = replace(rows[0], scope=replace(SCOPE, **{field: "other"}))
    assert decide(rows) == Decision.INSUFFICIENT


@pytest.mark.parametrize("field", ["target", "isolated", "respects_change"])
def test_unknown_is_not_success(field):
    rows = evidence()
    rows[0] = replace(rows[0], **{field: None})
    assert decide(rows) == Decision.INSUFFICIENT


def test_duplicate_cannot_fill_gap_or_overwrite_conflict():
    rows = evidence()
    assert decide(rows[1:] + [rows[1]]) == Decision.INSUFFICIENT
    assert decide(rows + [replace(rows[0], target=True)]) == Decision.INSUFFICIENT


def test_invalid_or_unplanned_data_cannot_authorize_trial():
    rows = evidence()
    for extra in (
        replace(rows[-1], target=1),
        replace(rows[-1], enabled=1),
        replace(rows[-1], repeat="unplanned"),
        replace(rows[-1], build="wrong-build"),
    ):
        assert decide(rows + [extra]) == Decision.INSUFFICIENT
        assert decide([extra] + rows) == Decision.INSUFFICIENT


@pytest.mark.parametrize("index", [0, 2, 4])
def test_no_baseline_effect_or_inconsistent_new_results(index):
    rows = evidence()
    rows[index] = replace(rows[index], target=not rows[index].target)
    assert decide(rows) == Decision.INSUFFICIENT


@pytest.mark.parametrize("field", ["target", "isolated", "respects_change"])
def test_regression_requires_review(field):
    rows = evidence()
    rows[-1] = replace(rows[-1], **{field: False})
    assert decide(rows) == Decision.REVIEW


def test_reject_ambiguous_plan():
    with pytest.raises(ValueError):
        assess(SCOPE, "old", "old", REPEATS, [])
    with pytest.raises(ValueError):
        assess(SCOPE, "old", "new", ("a", "a"), [])
