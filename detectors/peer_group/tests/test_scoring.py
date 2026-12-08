"""Spec 12.1 / 12.2 — the estimator, degenerate groups, and serialization."""

from __future__ import annotations

import json
import math
import statistics

import pytest

from .conftest import (REPLAY_A_DECODE, REPLAY_A_EXPECTED, REPLAY_A_PREFILL,
                      IDLE_PREFILL_POD)
from detectors.peer_group import peer_group as pg


# ---------------------------------------------------------------------------
# The estimator
# ---------------------------------------------------------------------------
def test_constant_is_one_over_normal_quartile():
    """1.4826 is 1/Phi^-1(0.75), not a fudge factor."""
    # Phi^-1(0.75) = 0.674489...
    assert pg.MAD_TO_SIGMA == pytest.approx(1 / 0.6744897501960817, rel=1e-4)


def test_known_distribution_median_and_mad():
    med, mad = pg.mad_of([1, 2, 3, 4, 5])
    assert med == 3
    assert mad == 1   # deviations 2,1,0,1,2 -> median 1


def test_replay_a_arithmetic_is_exact():
    """All four published numbers, recomputed."""
    xs = list(REPLAY_A_PREFILL.values())
    med, mad = pg.mad_of(xs)
    sigma = pg.MAD_TO_SIGMA * mad
    assert round(med, 4) == REPLAY_A_EXPECTED["median"]
    assert round(mad, 4) == REPLAY_A_EXPECTED["mad"]
    assert round(sigma, 4) == REPLAY_A_EXPECTED["sigma_hat"]
    assert round(max(xs) / min(xs), 1) == REPLAY_A_EXPECTED["spread_ratio"]
    z = (REPLAY_A_PREFILL[IDLE_PREFILL_POD] - med) / sigma
    assert round(z, 2) == REPLAY_A_EXPECTED["idle_z"]


def test_idle_pod_z_is_below_threshold_and_that_is_correct():
    """The honest case. z = -2.43, threshold 3.5, so z does NOT fire.

    This test exists to pin the inconvenient number in place. If someone
    "fixes" the estimator to make the headline finding fire on z, this fails.
    """
    scored = pg.robust_z(REPLAY_A_PREFILL, 0.005)
    z = scored["scores"][IDLE_PREFILL_POD]["z_robust"]
    assert round(z, 2) == -2.43
    assert abs(z) < 3.5, "z must NOT reach the threshold; the span carries this"


def test_span_fires_where_z_does_not():
    """The span detector is what catches the idle pod."""
    cfg = {"enabled": True, "min_spread_ratio": 20.0, "edge_percentile": 0.05,
           "min_group_n": 10, "direction": "lower_is_idle",
           "score_mode": "absolute_span"}
    out = pg.span_detector(REPLAY_A_PREFILL, cfg)
    assert out["fired"] is True
    assert IDLE_PREFILL_POD in out["pods"]
    assert round(out["spread_ratio"], 1) == 155.0          # 0.31 / 0.002
    assert out["pods"][IDLE_PREFILL_POD]["score_mode"] == "absolute_span"


def test_span_does_not_fire_on_decode():
    """Decode spans ~5.5x, well under the 20x floor. No false positive."""
    cfg = {"enabled": True, "min_spread_ratio": 20.0, "edge_percentile": 0.05,
           "min_group_n": 10, "direction": "lower_is_idle",
           "score_mode": "absolute_span"}
    out = pg.span_detector(REPLAY_A_DECODE, cfg)
    assert out["fired"] is False
    assert out["spread_ratio"] < 20.0


def test_span_requires_min_group_n():
    cfg = {"enabled": True, "min_spread_ratio": 20.0, "edge_percentile": 0.05,
           "min_group_n": 10, "direction": "lower_is_idle",
           "score_mode": "absolute_span"}
    small = {"a": 0.001, "b": 0.5, "c": 0.6, "d": 0.7, "e": 0.8}
    out = pg.span_detector(small, cfg)
    assert out["fired"] is False
    assert out["skip_reason"] == "group_too_small_for_span"


def test_span_only_names_the_edge():
    """A mid-group pod never becomes a span outlier, however wide the group."""
    cfg = {"enabled": True, "min_spread_ratio": 20.0, "edge_percentile": 0.05,
           "min_group_n": 10, "direction": "lower_is_idle",
           "score_mode": "absolute_span"}
    out = pg.span_detector(REPLAY_A_PREFILL, cfg)
    assert set(out["pods"]) == {IDLE_PREFILL_POD}


# ---------------------------------------------------------------------------
# Masking — the test that must fail if someone uses standard deviation
# ---------------------------------------------------------------------------
def test_mad_beats_stddev_under_masking():
    """20 pods, 2 outliers. MAD sees them; sigma hides them.

    This is the whole argument for MAD in one assertion. If someone replaces
    1.4826*MAD with statistics.stdev (or numpy.std), the classical z of the
    outliers drops under 3 and this test fails. That failure is the point.
    """
    values = {f"pod-{i}": 0.50 for i in range(18)}
    values["pod-18"] = 2.00
    values["pod-19"] = 2.10

    xs = list(values.values())
    med, mad = pg.mad_of(xs)
    sigma_robust = pg.MAD_TO_SIGMA * mad
    # MAD is 0 here (18 identical), so the robust path uses absolute deviation
    # and still flags both. Use a slightly jittered set for the z comparison.
    jittered = {f"pod-{i}": 0.50 + 0.01 * (i % 5) for i in range(18)}
    jittered["pod-18"] = 2.00
    jittered["pod-19"] = 2.10
    jxs = list(jittered.values())
    jmed, jmad = pg.mad_of(jxs)
    robust_sigma = pg.MAD_TO_SIGMA * jmad
    robust_z_out = [(jittered[p] - jmed) / robust_sigma for p in ("pod-18", "pod-19")]

    classical_sigma = statistics.stdev(jxs)
    classical_z_out = [(jittered[p] - statistics.mean(jxs)) / classical_sigma
                       for p in ("pod-18", "pod-19")]

    assert all(z > 3.5 for z in robust_z_out), (
        "robust z must flag both outliers")
    # Both classical z values land around 2.8-3.0: under the 3.5 reporting
    # threshold, so a sigma-based detector reports an all-clear. That is
    # masking, and it is why this package uses MAD.
    assert all(z < 3.5 for z in classical_z_out), (
        "classical z must MISS them at the 3.5 threshold — this is masking. If "
        "this fails because the z values got bigger, check whether MAD was "
        "replaced by a standard deviation somewhere.")
    assert classical_sigma > robust_sigma * 3, (
        "the two outliers inflated sigma; MAD ignored them")


def test_masking_guard_rejects_stdev_substitution():
    """Directly prove the substitution breaks detection."""
    values = {f"pod-{i}": 0.50 + 0.01 * (i % 5) for i in range(18)}
    values["pod-18"] = 2.00
    values["pod-19"] = 2.10
    xs = list(values.values())

    def z_with(scale_fn):
        center = statistics.mean(xs) if scale_fn is statistics.stdev \
            else statistics.median(xs)
        scale = scale_fn(xs)
        return max(abs((v - center) / scale) for v in xs)

    robust = z_with(lambda s: pg.MAD_TO_SIGMA * pg.mad_of(s)[1])
    naive = z_with(statistics.stdev)
    assert robust > 3.5 > naive, (
        f"robust={robust:.2f} must clear 3.5 and naive={naive:.2f} must not")


# ---------------------------------------------------------------------------
# Degenerate groups
# ---------------------------------------------------------------------------
def test_mad_zero_emits_null_z_not_infinity():
    """19 identical pods plus 1 different. MAD = 0. No division happens."""
    values = {f"pod-{i}": 0.42 for i in range(19)}
    values["pod-19"] = 0.99
    out = pg.robust_z(values, 0.005)
    assert out["mode"] == "mad_zero"
    entry = out["scores"]["pod-19"]
    assert entry["z_robust"] is None
    assert entry["score_mode"] == "mad_zero_absolute"
    assert entry["abs_deviation"] == pytest.approx(0.57)


def test_mad_zero_serializes_as_valid_json():
    """json.dumps(float('inf')) emits bare Infinity, which is invalid JSON.

    Asserting on the serialized BYTES is the only way to catch it: the dict
    looks fine in memory.
    """
    values = {f"pod-{i}": 0.42 for i in range(19)}
    values["pod-19"] = 0.99
    out = pg.robust_z(values, 0.005)
    blob = pg.dumps(out)
    assert "Infinity" not in blob
    assert "NaN" not in blob
    assert '"z_robust": null' in blob
    json.loads(blob)   # round-trips through a strict parser


def test_dumps_refuses_infinity():
    with pytest.raises(ValueError):
        pg.dumps({"z": float("inf")})
    with pytest.raises(ValueError):
        pg.dumps({"z": float("nan")})


def test_plain_json_dumps_would_have_emitted_infinity():
    """Proof the guard is load-bearing, not decorative."""
    assert json.dumps({"z": float("inf")}) == '{"z": Infinity}'
    with pytest.raises(json.JSONDecodeError):
        json.loads(json.dumps({"z": float("inf")}), parse_constant=_reject)


def _reject(_value):
    raise json.JSONDecodeError("non-standard constant", "", 0)


def test_all_zeros_is_no_data_not_no_outliers():
    values = {f"pod-{i}": 0.0 for i in range(20)}
    out = pg.robust_z(values, 1.0)
    assert out["mode"] == "all_zeros"
    assert out["scores"] == {}


def test_single_pod_group_is_not_scored():
    out = pg.robust_z({"only": 5.0}, 0.005)
    assert out["mode"] == "mad_zero"
    assert out["scores"] == {}   # nothing deviates from itself


def test_empty_group_returns_no_data():
    assert pg.robust_z({}, 0.005) == {"mode": "no_data", "scores": {}}


def test_two_identical_values_mad_zero():
    out = pg.robust_z({"a": 1.0, "b": 1.0}, 0.005)
    assert out["mode"] == "mad_zero"
    assert out["scores"] == {}


def test_eps_floor_suppresses_trivial_mad_zero_difference():
    """A 0.0001 difference in a MAD=0 group is noise, not a finding."""
    values = {f"pod-{i}": 0.42 for i in range(19)}
    values["pod-19"] = 0.4201
    out = pg.robust_z(values, 0.005)
    assert out["scores"] == {}


# ---------------------------------------------------------------------------
# Division and spread
# ---------------------------------------------------------------------------
def test_safe_div_raises_on_zero():
    with pytest.raises(pg.DivisionByZeroError):
        pg.safe_div(1.0, 0.0)


def test_safe_div_never_returns_inf_or_zero_silently():
    with pytest.raises(pg.DivisionByZeroError):
        pg.safe_div(0.0, 0.0)
    assert pg.safe_div(1.0, 4.0) == 0.25


def test_spread_ratio_is_none_when_min_is_zero():
    """None, not inf. An inf here would poison the JSON."""
    assert pg.spread_ratio([0.0, 1.0, 2.0]) is None
    assert pg.dumps({"spread_ratio": pg.spread_ratio([0.0, 1.0])}) \
        == '{\n  "spread_ratio": null\n}'


def test_spread_ratio_normal():
    assert pg.spread_ratio([2.0, 4.0]) == 2.0


def test_rnd_refuses_non_finite():
    with pytest.raises(pg.DivisionByZeroError):
        pg.rnd(float("inf"))


# ---------------------------------------------------------------------------
# Bimodality
# ---------------------------------------------------------------------------
def test_bimodal_split_reports_both_modes():
    values = {f"a{i}": 0.0 for i in range(8)}
    values.update({f"b{i}": 20.0 + i for i in range(12)})
    out = pg.bimodal_split(values)
    assert out["low_mode_n"] == 8
    assert out["high_mode_n"] == 12
    assert out["low_mode_median"] == 0.0
    assert out["high_mode_median"] and out["high_mode_median"] > 20
