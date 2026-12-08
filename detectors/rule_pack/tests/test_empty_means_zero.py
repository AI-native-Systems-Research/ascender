"""Tool problem #10: the NIXL rule said "Affected prefill pods not collected"
on days with no expiry. Its count of affected pods, count(increase(x) > 0),
has no series when no pod passes the filter. The metric is there (the
presence guard says so), so that empty reply is 0 pods.

Only a corroborate value the rule names in `corroborate_empty_means_zero`
reads an empty reply as 0, and only after the rule's own value had a
sample. Every other empty reply stays "not collected": missing is never zero.
"""

from __future__ import annotations

from .conftest import EMPTY, FakeProm, cache_for, make_rule, rule_by_id, run_rules, vec

PRESENT = "absent_over_time(vllm:nixl_num_kv_expired_reqs_total"
AFFECTED = "count( increase(vllm:nixl_num_kv_expired_reqs_total"


def _nixl(prom: FakeProm):
    return run_rules.evaluate_rule(rule_by_id("nixl-kv-expired-reqs"), cache_for(prom), {})


def test_no_affected_pod_is_zero_pods_not_not_collected():
    prom = FakeProm({PRESENT: EMPTY, AFFECTED: EMPTY}, default=vec(0))
    v = _nixl(prom)
    c = v.corroborate["affected_prefill_pods"]
    assert (c["value"], c["value_fmt"], c["empty_means_zero"]) == (0.0, "0", True)
    assert "Affected prefill pods 0." in v.explain
    assert "not collected" not in v.explain


def test_a_real_count_is_kept():
    prom = FakeProm({PRESENT: EMPTY, AFFECTED: vec(12)}, default=vec(3))
    c = _nixl(prom).corroborate["affected_prefill_pods"]
    assert (c["value"], c["value_fmt"]) == (12.0, "12") and "empty_means_zero" not in c


def test_any_other_empty_corroborate_is_still_not_collected():
    prom = FakeProm({PRESENT: EMPTY, AFFECTED: EMPTY,
                     "vllm:nixl_num_failed_transfers_total": EMPTY}, default=vec(0))
    c = _nixl(prom).corroborate["failed_transfers"]
    assert (c["value"], c["value_fmt"]) == (None, "not collected")


def test_a_missing_metric_is_absent_and_asks_no_count():
    prom = FakeProm({PRESENT: vec(1)}, default=EMPTY)
    v = _nixl(prom)
    assert v.verdict == "absent" and v.value is None
    assert not [q for q in prom.queries if "count(" in " ".join(q.split())]


def test_the_pack_marks_only_the_nixl_count(rules):
    marked = {r.id: r.corroborate_empty_means_zero for r in rules
              if r.corroborate_empty_means_zero}
    assert marked == {"nixl-kv-expired-reqs": ("affected_prefill_pods",)}


def test_lint_refuses_a_name_that_is_not_a_corroborate_value():
    rule = make_rule(guards=[{"kind": "presence", "query": "absent(vector(1))",
                              "message": "m"}],
                     corroborate={"pods": "count(vector(1))"},
                     corroborate_empty_means_zero=["nope"])
    errors, _ = run_rules.lint_rules([rule])
    assert any("corroborate_empty_means_zero names 'nope'" in e for e in errors), errors


def test_lint_refuses_it_without_a_presence_guard():
    rule = make_rule(corroborate={"pods": "count(vector(1))"},
                     corroborate_empty_means_zero=["pods"])
    errors, _ = run_rules.lint_rules([rule])
    assert any("needs a presence guard" in e for e in errors), errors
