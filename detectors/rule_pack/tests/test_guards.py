"""Guard behaviour: the absent-vs-zero machinery.

These are the tests that matter most. A missing metric that reports `0` is
worse than no monitoring at all, because `0` reads as "we checked and it's
fine". Every case below exists to stop that specific failure.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from .conftest import (EMPTY, PREFILL_PODS, PROM_ERROR, FakeProm, cache_for, make_rule,
                       matrix, rule_by_id, run_rules, vec)


def run_one(rule_id: str, prom: FakeProm, **kwargs):
    rule = rule_by_id(rule_id)
    prior = kwargs.pop("prior", {})
    return run_rules.evaluate_rule(rule, cache_for(prom), prior, **kwargs)


def passing_sanity(*ids: str) -> dict:
    """Satisfy `requires` so the rule under test actually runs."""
    return {
        rule_id: run_rules.Verdict(
            id=rule_id,
            title=rule_id,
            family="sanity",
            verdict="ok",
            raw_verdict="ok",
            unit="count",
            confidence="high",
        )
        for rule_id in ids
    }


# --------------------------------------------------------------------------- #
# Case 1 — a tripped presence guard reports absent and runs NO value query
# --------------------------------------------------------------------------- #


def test_presence_guard_trip_yields_absent_not_zero():
    prom = FakeProm(
        {
            # absent_over_time returns a sample => the series is missing.
            "absent_over_time(llm_d_epp_request_outcome_total": vec(1),
        }
    )
    v = run_one("request-outcome-waste", prom, prior={})

    assert v.verdict == "absent"
    assert v.value is None, "an absent metric must never produce a number"
    assert v.value_fmt == "not collected"
    assert len(v.tripped_guards) == 1

    # The load-bearing assertion: the value query was never issued. Guards run
    # BEFORE the value query, so a tripped guard means we never even asked.
    assert not prom.was_queried_containing("rate(llm_d_epp_request_outcome_total")


def test_absent_verdict_carries_no_baseline_or_drift():
    """An absent rule must not ship a baseline, because drift from a value we
    do not have is not a number."""
    prom = FakeProm({"absent_over_time(llm_d_epp_request_outcome_total": vec(1)})
    v = run_one("request-outcome-waste", prom, prior={})
    assert v.baseline is None
    assert v.drift_pct is None
    assert v.drift_exceeded is False


def test_absent_explain_says_we_do_not_know():
    prom = FakeProm({"absent_over_time(llm_d_epp_request_outcome_total": vec(1)})
    v = run_one("request-outcome-waste", prom, prior={})
    lowered = v.explain.lower()
    assert "cannot be measured" in lowered or "not collected" in lowered
    assert "0%" in v.explain, "the explain must name the wrong answer it is refusing to give"


# --------------------------------------------------------------------------- #
# Case 2 — a genuine zero is still a zero
# --------------------------------------------------------------------------- #


def test_genuine_zero_is_ok_not_absent():
    """Present-and-zero must survive. Over-reporting absence is its own bug:
    it would hide that 64 series really are scraped and really read 0."""
    prom = FakeProm(
        {
            "absent_over_time(vllm:num_preemptions_total": EMPTY,  # series exists
            "sum(increase(vllm:num_preemptions_total": vec(0),
        }
    )
    v = run_one("preemptions", prom)
    assert v.verdict == "ok"
    assert v.value == 0.0
    assert v.tripped_guards == []
    assert v.value_fmt == "0"


# --------------------------------------------------------------------------- #
# Case 3 — the frozen counter
# --------------------------------------------------------------------------- #


def test_frozen_counter_is_reported_not_silently_passed():
    """The scraped-but-frozen case.

    vllm:estimated_flops_per_gpu_total has 64 live series and an increase of
    exactly 0 over 7 days, because --enable-mfu-metrics is unset. A presence
    guard passes it. `expect_nonzero` is what catches it.
    """
    prom = FakeProm(
        {
            "absent_over_time(vllm:estimated_flops_per_gpu_total": EMPTY,  # IS scraped
            "max(increase(vllm:estimated_flops_per_gpu_total": vec(0),  # never moves
        }
    )
    v = run_one("mfu-metrics-structurally-dead", prom)
    assert v.verdict == "warn"
    assert v.value == 0.0
    assert v.tripped_guards == [], "the series is scraped, so no presence guard should trip"


def test_liveness_guard_catches_a_frozen_denominator():
    """A liveness guard, unlike a presence guard, sees a frozen counter.

    This is the pair that must not be collapsed. Here the presence guard
    passes (series exist) but the counter has not incremented, so the share
    built on it would be a confident, meaningless number.
    """
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_by_source_total": EMPTY,  # present
            "max(increase(vllm:prompt_tokens_by_source_total": vec(0),  # frozen
        }
    )
    v = run_one("local-compute-share", prom)

    assert v.verdict == "absent"
    assert v.value is None
    assert v.value_fmt == "not collected"
    kinds = [g["kind"] for g in v.tripped_guards]
    assert kinds == ["liveness"], f"expected the liveness guard to trip, got {kinds}"
    # Again: the value query must never have run.
    assert not prom.was_queried_containing('source="local_compute"')


def test_liveness_guard_passes_on_a_live_counter():
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_by_source_total": EMPTY,
            "max(increase(vllm:prompt_tokens_by_source_total": vec(4.1e11),
            'vllm:prompt_tokens_by_source_total{ namespace="maple-serving", '
            'source="local_compute" }': vec(111_420.0),
            "sum(rate(vllm:prompt_tokens_by_source_total": vec(4_844_500.0),
        }
    )
    v = run_one("local-compute-share", prom)
    assert v.verdict == "ok"
    assert v.tripped_guards == []
    assert v.value_fmt == "2.3%"


def test_both_guard_kinds_are_present_in_the_shipped_pack(rules):
    """Structural: the pack must actually use both kinds.

    A pack with only presence guards would pass every other test here and
    still be blind to the frozen-counter class.
    """
    kinds = {g.kind for rule in rules for g in rule.guards}
    assert "presence" in kinds
    assert "liveness" in kinds, "the frozen-counter detector is not in use anywhere"


def test_presence_and_liveness_use_different_promql_shapes(rules):
    """The two kinds must not be the same check under two names."""
    for rule in rules:
        for guard in rule.guards:
            if guard.kind == "presence":
                assert "absent_over_time" in guard.query
                assert guard.trips_when == "nonempty"
            if guard.kind == "liveness":
                assert "increase(" in guard.query
                assert "absent_over_time" not in guard.query
                assert guard.trips_when == "zero"


# --------------------------------------------------------------------------- #
# Case 4 — absent denominator
# --------------------------------------------------------------------------- #


def test_absent_denominator_reports_absent_and_names_the_denominator():
    prom = FakeProm(
        {
            "absent_over_time(llm_d_epp_prefix_predicted_cached_tokens_sum": EMPTY,
            "absent_over_time(llm_d_epp_prefix_best_predicted_cached_tokens_sum": vec(1),
        }
    )
    v = run_one(
        "prefix-gap-a-picking-loss",
        prom,
        prior=passing_sanity("precise-prefix-producer-confirmed"),
    )
    assert v.verdict == "absent"
    assert v.value is None
    message = " ".join(g["message"] for g in v.tripped_guards)
    assert "DENOMINATOR" in message


# --------------------------------------------------------------------------- #
# Case 5 — empty value query after a PASSING guard
# --------------------------------------------------------------------------- #


def test_empty_value_query_after_passing_guard_is_error_not_ok():
    """A guard that says "present" plus a value query that returns nothing is
    a contradiction, so it is an error. It is emphatically not `ok`, and it is
    not `absent` either: `absent` is the guard's verdict to give, and the
    guard did not give it."""
    prom = FakeProm(
        {
            "absent_over_time(vllm:kv_cache_usage_perc": EMPTY,  # guard says present
            'count(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"})': vec(PREFILL_PODS),
            'max(avg_over_time(vllm:kv_cache_usage_perc{ namespace="maple-serving", llm_d_ai_role="prefill" }': EMPTY,
            'min(avg_over_time(vllm:kv_cache_usage_perc{ namespace="maple-serving", llm_d_ai_role="prefill" }': EMPTY,
        }
    )
    v = run_one("prefill-kv-imbalance", prom, prior=passing_sanity("prefill-pod-scrape-coverage"))
    assert v.verdict == "error"
    assert v.error is not None
    assert v.error["reason"] == "empty_result"
    assert v.value is None
    assert v.value_fmt == "could not compute"


# --------------------------------------------------------------------------- #
# Case 6 — the guard query itself fails
# --------------------------------------------------------------------------- #


def test_guard_query_failure_is_guard_unavailable_not_a_pass():
    """"We could not check" must never collapse into "we checked, it's fine"."""
    prom = FakeProm(
        {
            "absent_over_time(vllm:num_preemptions_total": run_rules.QueryError(
                "HTTP 503 from Prometheus", retryable=True
            ),
        }
    )
    v = run_one("preemptions", prom)
    assert v.verdict == "error"
    assert v.error is not None
    assert v.error["reason"] == "guard_unavailable"
    assert v.value is None
    # And the value query must not have been attempted on an unverified metric.
    assert not prom.was_queried_containing("sum(increase(vllm:num_preemptions_total")


def test_guard_returning_a_prometheus_error_body_is_also_guard_unavailable():
    prom = FakeProm({"absent_over_time(vllm:num_preemptions_total": PROM_ERROR})
    v = run_one("preemptions", prom)
    assert v.verdict == "error"
    assert v.error["reason"] == "guard_unavailable"


# --------------------------------------------------------------------------- #
# guard_trips vocabulary
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "trips_when,samples,threshold,expected",
    [
        ("nonempty", [1.0], None, True),
        ("nonempty", [], None, False),
        ("empty", [], None, True),
        ("empty", [1.0], None, False),
        ("zero", [0.0], None, True),
        ("zero", [1.0], None, False),
        # A zero guard on an EMPTY result must not trip: an empty result is the
        # presence guard's business, and a liveness guard firing on it would
        # mask which of the two problems you actually have.
        ("zero", [], None, False),
        ("below", [19.0], 20.0, True),
        ("below", [20.0], 20.0, False),
        ("below", [21.0], 20.0, False),
        # A missing count is not a passing count.
        ("below", [], 20.0, True),
    ],
)
def test_guard_trips_vocabulary(trips_when, samples, threshold, expected):
    guard = run_rules.Guard(
        kind="presence" if trips_when in {"nonempty", "empty"} else "liveness",
        query="q",
        trips_when=trips_when,
        message="m",
        threshold=threshold,
    )
    result = run_rules.QueryResult(
        promql="q",
        result_type="vector",
        samples=tuple(run_rules.Sample({}, value) for value in samples),
    )
    assert guard.trips(result) is expected


def test_below_guard_trips_on_partial_scrape():
    """One pod short of the pool's expected count: the spread could be hiding or faking
    the extreme, so the rule must not report a number."""
    prom = FakeProm(
        {
            "absent_over_time(vllm:kv_cache_usage_perc": EMPTY,
            'count(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"})': vec(PREFILL_PODS - 1),
        }
    )
    v = run_one("prefill-kv-imbalance", prom, prior=passing_sanity("prefill-pod-scrape-coverage"))
    assert v.verdict == "absent"
    assert [g["kind"] for g in v.tripped_guards] == ["below"]
    assert not prom.was_queried_containing("max(avg_over_time(vllm:kv_cache_usage_perc")


# --------------------------------------------------------------------------- #
# A count the pool declares, never a number in the rule file
# --------------------------------------------------------------------------- #


def test_the_below_guard_reads_the_pools_own_prefill_count():
    """The threshold is `$PREFILL_PODS`, so the guard wants every pod the
    pool expects. A fixed number would be one cluster's shape, and wrong on
    every other pool."""
    guard = next(g for g in rule_by_id("prefill-kv-imbalance").guards if g.kind == "below")
    assert guard.threshold_template == "$PREFILL_PODS"
    assert guard.threshold == float(PREFILL_PODS)
    assert f"{PREFILL_PODS} prefill pods" in guard.message


def test_a_pool_that_declares_no_prefill_count_is_not_asked_this_guard(tmp_path):
    """Better no number than a number from another pool's shape: the rule
    asks nothing and its verdict says which variable is missing."""
    path = tmp_path / "cluster-no-counts.yaml"
    path.write_text(
        "cluster_id: zcluster\n"
        "prometheus: {url: 'https://prom.invalid:9090', token_file: ~/t}\n"
        "kubernetes: {context: zctx, server: 'https://api.invalid:6443'}\n"
        "pools:\n"
        "- {id: zpool, namespace: zns, inference_pool: zip}\n"      # no expected_pods
        "epps:\n"
        "- {name: zepp, pool: zpool, role: active}\n")
    scope = run_rules.core_scope.pool_scope(
        run_rules.core_scope.load_cluster(path), "zpool")
    rule = rule_by_id("prefill-kv-imbalance", scope)
    assert rule.unbound_variables == ("PREFILL_PODS",)
    assert "does not say how many prefill pods" in rule.unbound_reason
    guard = next(g for g in rule.guards if g.kind == "below")
    assert guard.threshold is None


# --------------------------------------------------------------------------- #
# Guard ordering, stated as a property rather than per-rule
# --------------------------------------------------------------------------- #


def test_all_guards_run_before_any_value_query():
    """Every guard is evaluated before the value query, and a trip anywhere in
    the list stops the value query — even if an earlier guard passed."""
    rule = make_rule(
        id="ordered",
        queries={
            "numerator": 'sum(the_numerator{namespace="maple-serving"})',
            "denominator": 'sum(the_denominator{namespace="maple-serving"})',
        },
        compute="ratio",
        explain="v {value}",
        guards=[
            {
                "kind": "presence",
                "query": 'absent_over_time(first{namespace="maple-serving"}[1d])',
                "trips_when": "nonempty",
                "message": "first",
            },
            {
                "kind": "presence",
                "query": 'absent_over_time(second{namespace="maple-serving"}[1d])',
                "trips_when": "nonempty",
                "message": "second",
            },
        ],
    )
    prom = FakeProm(
        {
            "absent_over_time(first": EMPTY,  # passes
            "absent_over_time(second": vec(1),  # trips
        }
    )
    v = run_rules.evaluate_rule(rule, cache_for(prom), {})
    assert v.verdict == "absent"
    assert [g["message"] for g in v.tripped_guards] == ["second"]
    assert not prom.was_queried_containing("the_numerator")
    assert not prom.was_queried_containing("the_denominator")
    # Both guards were evaluated, not just up to the first trip.
    assert len(v.guards) == 2


def test_every_metric_touching_rule_has_at_least_one_guard(rules):
    """A rule with no guard cannot distinguish absent from zero at all."""
    ungarded = [r.id for r in rules if not r.guards and r.id != "prom-reachable"]
    assert ungarded == [], f"rules with no guard: {ungarded}"


# --------------------------------------------------------------------------- #
# Result-shape handling
# --------------------------------------------------------------------------- #


def test_matrix_result_is_an_error_not_a_first_sample():
    prom = FakeProm(
        {
            "absent_over_time(vllm:num_preemptions_total": EMPTY,
            "sum(increase(vllm:num_preemptions_total": matrix(5.0),
        }
    )
    v = run_one("preemptions", prom)
    assert v.verdict == "error"
    assert v.error["reason"] == "unexpected_matrix"


def test_multiple_samples_without_by_label_is_ambiguous_not_arbitrary():
    from .conftest import vecs

    prom = FakeProm(
        {
            "absent_over_time(vllm:num_preemptions_total": EMPTY,
            "sum(increase(vllm:num_preemptions_total": vecs([("a", 1.0), ("b", 2.0)], "pod"),
        }
    )
    v = run_one("preemptions", prom)
    assert v.verdict == "error"
    assert v.error["reason"] == "ambiguous_result"
    # The label sets must be in the detail so a human can see what collided.
    assert "pod" in v.error["detail"]


def test_nan_is_an_error_not_a_number():
    prom = FakeProm(
        {
            "absent_over_time(vllm:num_preemptions_total": EMPTY,
            "sum(increase(vllm:num_preemptions_total": vec("NaN"),
        }
    )
    v = run_one("preemptions", prom)
    assert v.verdict == "error"
    assert v.error["reason"] == "non_finite"


# --------------------------------------------------------------------------- #
# Preconditions
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dep_verdict", ["crit", "absent", "error"])
def test_failed_precondition_skips_the_rule(dep_verdict):
    prior = passing_sanity("prefill-pod-scrape-coverage")
    prior["prefill-pod-scrape-coverage"].verdict = dep_verdict
    prom = FakeProm({}, raise_on_unknown=AssertionError)
    v = run_one("prefill-kv-imbalance", prom, prior=prior)
    assert v.verdict == "skipped"
    assert v.skipped_reason == "precondition_failed:prefill-pod-scrape-coverage"
    assert prom.request_count == 0, "a skipped rule must send no queries at all"


@pytest.mark.parametrize("fit_state", ["fitted_off", "fitted_blind"])
def test_a_precondition_fitted_off_skips_the_rule(fit_state):
    """Issue #237: onboarding turned the precondition off for this pool, so
    the rule that needs it is not run either, and sends nothing."""
    dep_rule = replace(rule_by_id("prefill-pod-scrape-coverage"), fit_code=fit_state,
                       fit_reason="pool alpha's fitting says off: no prefill servers")
    dep = run_rules.evaluate_rule(dep_rule, cache_for(FakeProm({})), {})
    assert dep.verdict == "skipped"
    prom = FakeProm({}, raise_on_unknown=AssertionError)
    v = run_one("prefill-kv-imbalance", prom, prior={dep.id: dep})
    assert v.verdict == "skipped"
    assert v.skipped_reason == "precondition_skipped:prefill-pod-scrape-coverage"
    assert fit_state in v.explain
    assert prom.request_count == 0, "a skipped rule must send no queries at all"


def test_a_skipped_precondition_with_no_reason_still_skips_the_rule():
    prior = passing_sanity("prefill-pod-scrape-coverage")
    prior["prefill-pod-scrape-coverage"].verdict = "skipped"
    prom = FakeProm({}, raise_on_unknown=AssertionError)
    v = run_one("prefill-kv-imbalance", prom, prior=prior)
    assert v.verdict == "skipped"
    assert v.skipped_reason == "precondition_skipped:prefill-pod-scrape-coverage"
    assert prom.request_count == 0


@pytest.mark.parametrize("dep_verdict", ["ok", "warn", "info"])
def test_passing_precondition_lets_the_rule_run(dep_verdict):
    prior = passing_sanity("prefill-pod-scrape-coverage")
    prior["prefill-pod-scrape-coverage"].verdict = dep_verdict
    prom = FakeProm(
        {
            "absent_over_time(vllm:kv_cache_usage_perc": vec(1),  # trips
            'count(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"})': vec(PREFILL_PODS),
        }
    )
    v = run_one("prefill-kv-imbalance", prom, prior=prior)
    assert v.verdict == "absent"  # ran, and the presence guard tripped


def test_requires_keys_on_verdict_not_value():
    """A dependency's top-level value may be null (a by_label rule's always
    is). Rules that require it must key on the verdict string."""
    dep = run_rules.Verdict(
        id="precise-prefix-producer-confirmed",
        title="t",
        family="sanity",
        verdict="ok",
        raw_verdict="ok",
        unit="count",
        confidence="high",
        value=None,
        value_fmt="see sub_verdicts",
    )
    prom = FakeProm({"absent_over_time(llm_d_epp_prefix_gpu_miss_tokens_total": vec(1)})
    v = run_one("gpu-miss-reason-shares", prom,
                prior={"precise-prefix-producer-confirmed": dep})
    assert v.verdict == "absent", "a null value on the dependency must not block the rule"
