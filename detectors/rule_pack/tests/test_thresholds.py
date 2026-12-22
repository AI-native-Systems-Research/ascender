"""Thresholds, reducers, severity downgrade, drift, and lint.

The theme: a number this package reports must be a number it can defend.
Division by zero, a blended shadow-EPP average, and an unverifiable headroom
claim are all refused rather than rounded off.
"""

from __future__ import annotations

import math

import pytest
from .conftest import (
    EMPTY,
    FakeProm,
    cache_for,
    make_rule,
    rule_by_id,
    run_rules,
    vec,
    vecs,
)

# --------------------------------------------------------------------------- #
# Reducers
# --------------------------------------------------------------------------- #


def test_spread_with_zero_min_is_error_not_inf():
    """A truly idle pod must produce an error a human reads, not `inf`.

    `inf` would serialize as `Infinity`, which is not valid JSON, and would
    compare as "above every threshold" — a crit for a condition that is
    actually "we cannot express this as a ratio".
    """
    outcome = run_rules.reduce_spread({"max": 0.3125, "min": 0.0})
    assert not outcome.ok
    assert outcome.error == "zero_denominator"
    assert outcome.value is None
    # Both raw values must survive into the message, so the reader can see the
    # shape of the problem without re-querying.
    assert "0.3125" in outcome.detail
    assert "0" in outcome.detail
    assert "inf" not in outcome.detail.lower()


def test_spread_error_points_at_the_ratio_free_twin():
    outcome = run_rules.reduce_spread({"max": 0.3125, "min": 0.0})
    assert "delta_spread" in outcome.detail or "ratio-free" in outcome.detail


def test_delta_spread_survives_a_true_zero():
    """The ratio-free twin is why a zero pod does not blind the pack."""
    outcome = run_rules.reduce_delta_spread({"max": 0.3125, "min": 0.0})
    assert outcome.ok
    assert outcome.value == pytest.approx(0.3125)


def test_the_pack_actually_ships_the_ratio_free_twin(rules):
    by_id = {r.id: r for r in rules}
    assert by_id["prefill-kv-imbalance"].compute == "spread"
    assert by_id["prefill-kv-imbalance-absolute"].compute == "delta_spread"
    # Same metric, same role, so the twin is a genuine fallback rather than a
    # different measurement that happens to be nearby.
    assert 'role="prefill"' in by_id["prefill-kv-imbalance-absolute"].queries["max"]


@pytest.mark.parametrize(
    "reducer,values",
    [
        ("ratio", {"numerator": 1.0, "denominator": 0.0}),
        ("cv", {"std_dev": 1.0, "mean": 0.0}),
        ("share", {"part": 1.0, "whole": 0.0}),
        ("bucket_fraction", {"le_bucket": 1.0, "total_count": 0.0}),
        ("spread", {"max": 1.0, "min": 0.0}),
    ],
)
def test_every_dividing_reducer_errors_on_a_zero_denominator(reducer, values):
    outcome = run_rules.REDUCERS[reducer](values)
    assert not outcome.ok
    assert outcome.error == "zero_denominator"
    assert outcome.value is None


def test_zero_denominator_is_not_rescued_by_a_tiny_epsilon():
    """A denominator at 1e-12 is numerically zero for our purposes; dividing by
    it yields a huge number that looks like a real finding."""
    outcome = run_rules.reduce_ratio({"numerator": 1.0, "denominator": 1e-12})
    assert not outcome.ok


def test_ratio_and_share_agree_up_to_the_percent_scaling():
    ratio = run_rules.reduce_ratio({"numerator": 2.0, "denominator": 8.0})
    share = run_rules.reduce_share({"part": 2.0, "whole": 8.0})
    assert share.value == pytest.approx(ratio.value * 100.0)


def test_cv_formats_to_three_decimals():
    outcome = run_rules.reduce_cv({"std_dev": 0.11, "mean": 0.20})     # 0.55
    assert run_rules.format_value(outcome.value, "ratio") == "0.550"


def test_reducer_with_a_missing_key_is_an_error_not_a_default():
    with pytest.raises(run_rules.RuleError) as info:
        run_rules.reduce_ratio({"numerator": 1.0})
    assert info.value.reason == "missing_query_key"


def test_all_nine_reducers_exist():
    expected = {
        "ratio",
        "spread",
        "delta_spread",
        "cv",
        "share",
        "share_by_label",
        "sum_increase",
        "passthrough",
        "bucket_fraction",
    }
    assert expected <= set(run_rules.REDUCER_REQUIRED_KEYS)


# --------------------------------------------------------------------------- #
# Formatting
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "value,unit,expected",
    [
        (0.987, "ratio", "0.987"),
        (62.5, "percent", "62.5%"),
        (120.5, "factor", "120.5x"),
        (1200, "count", "1,200"),
        (20.125, "rate_per_s", "20.125/s"),
        (4_000_500, "tokens_per_s", "4,000,500 tok/s"),
        (0.92, "seconds", "0.920s"),
        (3 * 2**30, "bytes", "3.0 GiB"),
        (0, "count", "0"),
        (0.0, "ratio", "0.000"),
    ],
)
def test_formatting_by_unit(value, unit, expected):
    assert run_rules.format_value(value, unit) == expected


def test_none_formats_as_not_collected_in_every_unit():
    for unit in sorted(run_rules.VALID_UNITS):
        assert run_rules.format_value(None, unit) == "not collected"


def test_non_finite_never_formats_as_a_number():
    for unit in ("ratio", "factor", "percent"):
        assert run_rules.format_value(math.inf, unit) == "could not compute"
        assert run_rules.format_value(math.nan, unit) == "could not compute"


# --------------------------------------------------------------------------- #
# Thresholds
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "value,expected",
    [(5.0, "ok"), (21.0, "warn"), (101.0, "crit"), (20.0, "ok"), (100.0, "warn")],
)
def test_above_thresholds_are_strict_inequalities(value, expected):
    rule = make_rule(warn_above=20, crit_above=100)
    assert run_rules.apply_thresholds(rule, value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [(0.99, "ok"), (0.90, "warn"), (0.80, "crit"), (0.95, "ok"), (0.85, "warn")],
)
def test_below_thresholds_are_strict_inequalities(value, expected):
    rule = make_rule(warn_below=0.95, crit_below=0.85)
    assert run_rules.apply_thresholds(rule, value) == expected


def test_expect_zero_warns_on_any_nonzero():
    rule = make_rule(expect_zero=True)
    assert run_rules.apply_thresholds(rule, 0.0) == "ok"
    assert run_rules.apply_thresholds(rule, 1.0) == "warn"


def test_expect_nonzero_warns_on_zero():
    rule = make_rule(expect_nonzero=True)
    assert run_rules.apply_thresholds(rule, 1.0) == "ok"
    assert run_rules.apply_thresholds(rule, 0.0) == "warn"


def test_a_rule_with_no_thresholds_is_info_not_ok():
    """`info` means the rule publishes a number and makes no claim. Calling it
    `ok` would assert something the rule never checked."""
    rule = make_rule()
    assert rule.has_thresholds() is False
    assert run_rules.apply_thresholds(rule, 12345.0) == "info"


def test_drift_does_not_count_as_a_threshold():
    """3.1: baseline_drift_warn_pct "does not change severity; it sets
    drift_exceeded: true". Drift is a parallel signal, with its own tier in
    the prioritization order."""
    rule = make_rule(baseline=10, baseline_drift_warn_pct=5)
    assert rule.has_thresholds() is False
    assert run_rules.apply_thresholds(rule, 100.0) == "info"


def test_both_sided_thresholds_on_one_rule_are_allowed():
    """kv-block-histograms-prefill-only legitimately wants exactly the pool's
    prefill pods (24 in the test pool): fewer means the flag was dropped
    from prefill, more means it was added to decode."""
    rule = rule_by_id("kv-block-histograms-prefill-only")
    assert rule.warn_below == 24
    assert rule.warn_above == 24
    assert run_rules.apply_thresholds(rule, 24.0) == "ok"
    assert run_rules.apply_thresholds(rule, 23.0) == "warn"
    assert run_rules.apply_thresholds(rule, 25.0) == "warn"


# --------------------------------------------------------------------------- #
# Drift
# --------------------------------------------------------------------------- #


def test_drift_is_signed():
    rule = make_rule(baseline=0.190, baseline_drift_warn_pct=50)
    drift, exceeded = run_rules.compute_drift(rule, 0.147, 0.190)
    assert drift == pytest.approx(-22.6, abs=0.05)
    assert exceeded is False


def test_drift_exceeded_fires_on_the_absolute_move():
    rule = make_rule(baseline=1.4, baseline_drift_warn_pct=50)
    drift, exceeded = run_rules.compute_drift(rule, 2.3, 1.4)
    assert drift == pytest.approx(64.3, abs=0.05)
    assert exceeded is True


def test_missing_baseline_gives_null_drift_not_zero():
    """running-requests-cv has a drift band but no baseline. Reporting 0.0%
    drift would claim the number has not moved, which we cannot know."""
    rule = rule_by_id("running-requests-cv")
    assert rule.baseline is None
    assert rule.baseline_drift_warn_pct == 40
    drift, exceeded = run_rules.compute_drift(rule, 1.21, rule.baseline)
    assert drift is None
    assert exceeded is False


def test_zero_baseline_gives_null_drift_not_a_division_by_zero():
    rule = make_rule(baseline=0, baseline_drift_warn_pct=50)
    drift, exceeded = run_rules.compute_drift(rule, 5.0, 0.0)
    assert drift is None
    assert exceeded is False


# --------------------------------------------------------------------------- #
# Severity downgrade
# --------------------------------------------------------------------------- #

SATURATION_FRAGMENT = "max( llm_d_epp_flow_control_pool_saturation"


def _downgrade_rule(**overrides):
    raw = {
        "id": "dg",
        "title": "Downgrade subject",
        "family": "imbalance",
        "unit": "factor",
        "confidence": "high",
        "explain": "v {value} cls {classification}",
        "query": 'max(some_metric{namespace="maple-serving"})',
        "crit_above": 100,
        "warn_above": 20,
        "severity_if_saturated_below": "downgrade",
    }
    raw.update(overrides)
    return run_rules.build_rule(raw, "t.yaml")


def test_crit_downgrades_to_warn_when_unsaturated():
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": vec(0.147)})
    rule = _downgrade_rule()
    verdict, classification, applied, reason, blocked = run_rules.apply_downgrade(
        rule, "crit", cache_for(prom)
    )
    assert verdict == "warn"
    assert classification == "headroom"
    assert applied is True
    assert blocked is None
    assert "0.147" in reason


def test_no_downgrade_when_saturated():
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": vec(0.75)})
    rule = _downgrade_rule()
    verdict, classification, applied, reason, blocked = run_rules.apply_downgrade(
        rule, "crit", cache_for(prom)
    )
    assert verdict == "crit"
    assert classification == "incident_candidate"
    assert applied is False
    assert blocked is None


def test_absent_saturation_blocks_downgrade():
    """The core asymmetry: failing to confirm low load is not evidence of low
    load, so the raw severity stands."""
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": EMPTY})
    rule = _downgrade_rule()
    verdict, classification, applied, reason, blocked = run_rules.apply_downgrade(
        rule, "crit", cache_for(prom)
    )
    assert verdict == "crit", "an unverifiable headroom claim must not soften the verdict"
    assert applied is False
    assert blocked is not None
    assert "saturation metric absent" in blocked


def test_failed_saturation_query_also_blocks_downgrade():
    prom = FakeProm(
        {
            "llm_d_epp_flow_control_pool_saturation": run_rules.QueryError(
                "HTTP 503", retryable=True
            )
        }
    )
    verdict, _, applied, _, blocked = run_rules.apply_downgrade(
        _downgrade_rule(), "crit", cache_for(prom)
    )
    assert verdict == "crit"
    assert applied is False
    assert "saturation metric absent" in blocked


def test_warn_is_the_downgrade_floor():
    """7.2 shows prefill-kv-imbalance, its absolute twin and kv-utilization-cv
    as final `warn` at saturation 0.147, and 8 lists "warn with
    classification: headroom" as its own priority tier. Both require `warn` to
    survive the downgrade."""
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": vec(0.147)})
    verdict, classification, applied, _, _ = run_rules.apply_downgrade(
        _downgrade_rule(), "warn", cache_for(prom)
    )
    assert verdict == "warn"
    assert classification == "headroom"
    assert applied is False


def test_downgrade_never_touches_ok_or_absent():
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": vec(0.147)})
    for start in ("ok", "info", "absent", "error", "skipped"):
        verdict, classification, applied, _, _ = run_rules.apply_downgrade(
            _downgrade_rule(), start, cache_for(prom)
        )
        assert verdict == start
        assert applied is False
        assert classification == "n/a"


def test_rules_without_the_flag_are_never_downgraded():
    prom = FakeProm({}, raise_on_unknown=AssertionError)
    verdict, _, applied, _, _ = run_rules.apply_downgrade(
        _downgrade_rule(severity_if_saturated_below="none"), "crit", cache_for(prom)
    )
    assert verdict == "crit"
    assert applied is False
    assert prom.request_count == 0, "no saturation query for a rule that opted out"


def test_every_downgrade_rule_declares_corroborate(rules):
    """3.5: a rule that downgrades must be able to say WHY it is headroom."""
    for rule in rules:
        if rule.severity_if_saturated_below == "downgrade":
            assert rule.corroborate, f"{rule.id} downgrades but explains nothing"


# --------------------------------------------------------------------------- #
# The shadow-EPP blending hazard
# --------------------------------------------------------------------------- #


def test_unscoped_epp_average_understates_by_three_times():
    """The test pool's two shadow EPP deployments (v5, v6) emit full metric
    sets at exactly 0. An unscoped avg() blends one live reading with two
    zeros: 0.18 / 3 = 0.06."""
    live = 0.18
    blended = sum([live, 0.0, 0.0]) / 3
    assert blended == pytest.approx(0.06)
    assert blended == pytest.approx(live / 3)


def test_scoped_rule_returns_the_live_value_not_the_blend():
    prom = FakeProm(
        {
            "absent_over_time(llm_d_epp_std_dev_kv_cache_utilization": EMPTY,
            "absent_over_time(llm_d_epp_average_kv_cache_utilization": EMPTY,
            # Scoped queries see ONE series, the live one.
            "llm_d_epp_std_dev_kv_cache_utilization{": vec(0.10),
            "llm_d_epp_average_kv_cache_utilization{": vec(0.18),
            "llm_d_epp_flow_control_pool_saturation": vec(0.147),
            'reason="capacity"': vec(0),
        }
    )
    rule = rule_by_id("kv-utilization-cv")
    v = run_rules.evaluate_rule(rule, cache_for(prom), {})
    assert v.queries["mean"]["value"] == pytest.approx(0.18), (
        "the scoped mean must be the live 0.18, not the 0.036 blend"
    )
    assert v.value == pytest.approx(0.5556, abs=1e-3)


def test_unscoped_blend_would_have_tripped_the_crit_line():
    """Concretely: the blended mean inflates the CV past crit_above 0.90, so
    the scoping is not cosmetic — it changes the verdict."""
    rule = rule_by_id("kv-utilization-cv")
    scoped_cv = 0.10 / 0.18
    blended_cv = 0.10 / 0.036
    assert run_rules.apply_thresholds(rule, scoped_cv) == "warn"
    assert run_rules.apply_thresholds(rule, blended_cv) == "crit"


def test_no_rule_may_query_epp_unscoped(rules):
    """The old router rule was the one rule allowed to compare across EPP
    deployments. It was deleted in Phase 1 step 9: the shared traffic check
    does that job, per pool."""
    allowed = [r.id for r in rules if r.allow_unscoped_epp]
    assert allowed == []


def test_by_label_top_level_value_is_null_not_a_sum():
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_cached_by_source_total": EMPTY,
            "sum by(source)": vecs([("device", 100.0), ("host", 20.0)], "source"),
            "sum(rate(vllm:prompt_tokens_cached_by_source_total": vec(120.0),
        }
    )
    v = run_rules.evaluate_rule(rule_by_id("cached-by-source-tier-mix"), cache_for(prom), {})
    assert v.value is None
    assert v.value_fmt == "see sub_verdicts"


def test_disappeared_label_is_reported_as_missing_not_as_zero():
    """A label value that had a baseline and has no series today is a finding.
    Filling it in as 0% would be inventing data."""
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_cached_by_source_total": EMPTY,
            "sum by(source)": vecs([("device", 100.0), ("host", 20.0)], "source"),
            "sum(rate(vllm:prompt_tokens_cached_by_source_total": vec(120.0),
        }
    )
    v = run_rules.evaluate_rule(rule_by_id("cached-by-source-tier-mix"), cache_for(prom), {})
    assert set(v.missing_labels) == {"p2p", "disk", "external_unspecified"}
    labels_reported = {s["label"] for s in v.sub_verdicts}
    assert "p2p" not in labels_reported, "a missing label must not be fabricated as 0%"
    assert "MISSING LABELS" in v.explain


def test_new_label_is_reported_as_unexpected():
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_cached_by_source_total": EMPTY,
            "sum by(source)": vecs(
                [
                    ("device", 80.7),
                    ("host", 15.0),
                    ("p2p", 4.3),
                    ("disk", 0.0),
                    ("external_unspecified", 0.0),
                    ("brand_new_tier", 0.0),
                ],
                "source",
            ),
            "sum(rate(vllm:prompt_tokens_cached_by_source_total": vec(100.0),
        }
    )
    v = run_rules.evaluate_rule(rule_by_id("cached-by-source-tier-mix"), cache_for(prom), {})
    assert v.unexpected_labels == ["brand_new_tier"]


def test_share_by_label_with_zero_whole_is_an_error():
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_cached_by_source_total": EMPTY,
            "sum by(source)": vecs([("device", 0.0)], "source"),
            "sum(rate(vllm:prompt_tokens_cached_by_source_total": vec(0.0),
        }
    )
    v = run_rules.evaluate_rule(rule_by_id("cached-by-source-tier-mix"), cache_for(prom), {})
    assert v.verdict == "error"
    assert v.error["reason"] == "zero_denominator"


@pytest.mark.parametrize("bad", ["NaN", "+Inf"])
def test_share_by_label_with_a_part_that_is_not_finite_is_an_error(bad):
    """A part that is NaN compares as under every level, so it would read
    `ok`. It is refused, as a one-number rule refuses it."""
    prom = FakeProm(
        {
            "absent_over_time(vllm:prompt_tokens_cached_by_source_total": EMPTY,
            "sum by(source)": vecs([("device", 100.0), ("host", bad)], "source"),
            "sum(rate(vllm:prompt_tokens_cached_by_source_total": vec(120.0),
        }
    )
    v = run_rules.evaluate_rule(rule_by_id("cached-by-source-tier-mix"), cache_for(prom), {})
    assert v.verdict == "error"
    assert v.error["reason"] == "non_finite"
    assert "host" in v.error["detail"]
