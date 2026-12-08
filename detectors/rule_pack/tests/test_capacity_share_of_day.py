"""Phase 1 step 12 (c), tool problem #3: a whole-day capacity rule.

capacity-vs-deferred-waiting reads one moment (plain gauges, no range), so
a day with real capacity waiting could read 0.0% "ok". The new rule reads
the share of the day's 1-minute steps with any request waiting for
capacity, warns above 0.01 (hand-picked), and asks the same text as the
imbalance rules' capacity_waiting value, so no new question is recorded.
"""

from __future__ import annotations

import pytest
from .conftest import EMPTY, FakeProm, cache_for, rule_by_id, run_rules, vec

RULE = "capacity-waiting-share-of-day"


def test_the_rule_asks_the_recorded_whole_day_question():
    rule = rule_by_id(RULE)
    text = run_rules._normalize_query(rule.query)
    # Word for word the imbalance rules' capacity_waiting context value.
    assert text == run_rules._normalize_query(
        rule_by_id("kv-utilization-cv").corroborate["capacity_waiting"])
    assert text == run_rules._normalize_query(
        rule_by_id("queue-size-cv").corroborate["capacity_waiting"])
    flat = "".join(text.split())
    assert flat.startswith("avg_over_time((sum(vllm:num_requests_waiting_by_reason{")
    assert 'reason="capacity"' in flat and "deferred" not in flat
    assert flat.endswith(")>bool0)[$LOOKBACK:1m])")


def test_its_level_is_the_sustained_line_and_hand_picked():
    rule = rule_by_id(RULE)
    assert rule.warn_above == 0.01 and rule.crit_above is None
    assert rule.threshold_source == "hand_picked" and rule.threshold_note
    assert rule.unit == "ratio" and rule.lookback == "1d"


def test_the_one_moment_rule_says_it_reads_one_moment():
    rule = rule_by_id("capacity-vs-deferred-waiting")
    assert "at one moment" in rule.title
    assert "one moment, not the day" in rule.explain and RULE in rule.explain


def _evaluate(value_body):
    prom = FakeProm({
        "absent_over_time(vllm:num_requests_waiting_by_reason": EMPTY,
        "avg_over_time((sum(vllm:num_requests_waiting_by_reason": value_body,
    })
    return run_rules.evaluate_rule(rule_by_id(RULE), cache_for(prom), {})


@pytest.mark.parametrize("value, verdict", [(0.0, "ok"), (0.0063, "ok"), (0.0632, "warn")])
def test_it_warns_on_a_sustained_share(value, verdict):
    v = _evaluate(vec(value))
    assert v.verdict == verdict and v.value == pytest.approx(value)


def test_an_empty_reply_after_a_passing_guard_is_an_error_not_zero():
    v = _evaluate(EMPTY)
    assert v.verdict == "error" and v.value is None


def test_an_absent_metric_is_absent_not_zero():
    prom = FakeProm({"absent_over_time(vllm:num_requests_waiting_by_reason": vec(1)})
    v = run_rules.evaluate_rule(rule_by_id(RULE), cache_for(prom), {})
    assert v.verdict == "absent" and v.value is None and v.value_fmt == "not collected"
