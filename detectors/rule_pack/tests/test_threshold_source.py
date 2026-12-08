"""Every alert level must say where it came from.

Most of the pack's warn/crit levels were picked by hand when the specs were
written, with no data behind them. `threshold_source` makes that visible in
the rule file and in verdicts.json, so a reader can tell a measured limit from
a judgment call. These tests stop the label from quietly going missing.
"""

from __future__ import annotations

import pytest
from .conftest import make_rule, run_rules


def lint_one(**overrides) -> list[str]:
    errors, _ = run_rules.lint_rules([make_rule(**overrides)])
    return errors


def test_a_rule_with_levels_but_no_source_fails_lint():
    errors = lint_one(warn_above=5)
    assert any("threshold_source" in e for e in errors), errors


def test_expect_zero_counts_as_an_alert_level():
    errors = lint_one(expect_zero=True)
    assert any("threshold_source" in e for e in errors), errors


def test_an_unknown_source_fails_lint():
    errors = lint_one(warn_above=5, threshold_source="vibes", threshold_note="x")
    assert any("not one of" in e for e in errors), errors


@pytest.mark.parametrize("source", ["hand_picked", "measured", "published"])
def test_sources_that_need_a_reason_require_a_note(source):
    errors = lint_one(warn_above=5, threshold_source=source)
    assert any("threshold_note" in e for e in errors), errors
    assert lint_one(warn_above=5, threshold_source=source, threshold_note="why") == []


@pytest.mark.parametrize("source", ["structural", "any_occurrence"])
def test_self_explaining_sources_need_no_note(source):
    assert lint_one(warn_above=0, threshold_source=source) == []


def test_a_source_on_a_rule_without_levels_fails_lint():
    errors = lint_one(threshold_source="hand_picked", threshold_note="x")
    assert any("no alert levels" in e for e in errors), errors


def test_every_shipped_rule_with_levels_has_a_valid_source(rules):
    for rule in rules:
        if rule.has_thresholds():
            assert rule.threshold_source in run_rules.THRESHOLD_SOURCES, rule.id
            if rule.threshold_source in run_rules.THRESHOLD_SOURCES_NEEDING_NOTE:
                assert rule.threshold_note, rule.id
        else:
            assert rule.threshold_source is None, rule.id


def test_the_kv_spread_levels_are_labelled_hand_picked(rules):
    """The 20x/100x levels came from an illustrative example and were sized
    for an instant reading the rule no longer uses. Relabelling them as
    measured would hide that."""
    by_id = {r.id: r for r in rules}
    assert by_id["prefill-kv-imbalance"].threshold_source == "hand_picked"


def test_verdict_json_carries_the_source():
    rule = make_rule(warn_above=5, threshold_source="hand_picked", threshold_note="a  b\n c")
    verdict = run_rules.Verdict(
        id=rule.id, title=rule.title, family=rule.family, verdict="ok",
        raw_verdict="ok", unit=rule.unit, confidence=rule.confidence,
        threshold_source=rule.threshold_source, threshold_note=rule.threshold_note,
    )
    out = verdict.to_json()
    assert out["threshold_source"] == "hand_picked"
    assert out["threshold_note"] == "a b c"
