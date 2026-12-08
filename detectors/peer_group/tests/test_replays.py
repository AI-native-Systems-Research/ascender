"""Spec 12.8 — validation replays against invented cluster shapes.

Replay A: the prefill KV imbalance must be rediscovered.
Replay B: the NIXL majority-affected pattern must be rediscovered, and the
          10 CLEAN pods must never be named (inverted detection).
Negative control: 100% affected still produces a finding via the absolute floor.
"""

from __future__ import annotations

import pytest

from .conftest import (ALL_PODS, BASE_TS, DECODE_PODS, IDLE_PREFILL_POD,
                      NIXL_AFFECTED, NIXL_CLEAN, PREFILL_PODS,
                      REPLAY_A_DECODE, REPLAY_A_PREFILL, REPLAY_B_DECODE_EXPIRED,
                      REPLAY_B_EXPIRED, REPLAY_B_NOTIFS, WINDOW_SECONDS,
                      base_responses, run_window)
from detectors.peer_group import peer_group as pg


def _seven_windows(metrics_doc, config, state, responses):
    doc = None
    for i in range(7):
        doc, code, _ = run_window(metrics_doc, config, state, responses,
                                  BASE_TS + i * WINDOW_SECONDS)
        assert code == 0
    return doc


# ---------------------------------------------------------------------------
# Replay A — prefill KV imbalance
# ---------------------------------------------------------------------------
@pytest.fixture()
def replay_a(config, metrics_doc, state):
    responses = base_responses(metrics_doc)
    return _seven_windows(metrics_doc, config, state, responses)


def test_replay_a_rediscovers_the_idle_prefill_pod(replay_a):
    hits = [f for f in replay_a["findings"]
            if f.get("pod") == IDLE_PREFILL_POD
            and f["metric"] == "vllm:kv_cache_usage_perc"]
    assert hits, "Replay A must rediscover the idle prefill pod"
    f = hits[0]
    assert f["persistence"]["verdict"] == "PERSISTENT"
    assert f["persistence"]["windows_with_data"] == 7
    assert f["persistence"]["windows_outlying"] == 7


def test_replay_a_reports_the_honest_numbers(replay_a):
    """median 0.20, MAD 0.055, sigma 0.0815, z -2.43, span 155x (worked
    out by hand in conftest.py)."""
    f = next(f for f in replay_a["findings"]
             if f.get("pod") == IDLE_PREFILL_POD
             and f["metric"] == "vllm:kv_cache_usage_perc")
    assert f["value"] == 0.002
    assert f["group_median"] == pytest.approx(0.20)
    assert f["group_mad"] == pytest.approx(0.055)
    assert round(f["sigma_hat"], 4) == 0.0815
    assert f["z_robust"] == -2.43
    assert f["spread_ratio"] == 155.0


def test_replay_a_finding_is_carried_by_span_not_z(replay_a):
    f = next(f for f in replay_a["findings"]
             if f.get("pod") == IDLE_PREFILL_POD
             and f["metric"] == "vllm:kv_cache_usage_perc")
    assert f["score_mode"] == "absolute_span"
    assert "absolute_span" in f["score_modes"]
    assert f["z_threshold_fired"] is False, (
        "the z did not fire; the span and persistence carry this finding")
    assert abs(f["z_robust"]) < f["threshold_used"]


def test_replay_a_states_the_z_disagreement_openly(replay_a):
    """The report must explain WHY z did not fire, not hide the number."""
    report = pg.render_report(replay_a)
    assert "-2.43" in report
    assert "155" in report
    low = report.lower()
    assert "below the" in low
    assert "correct arithmetic" in low


def test_replay_a_verdict_is_headroom_not_incident(replay_a):
    f = next(f for f in replay_a["findings"]
             if f.get("pod") == IDLE_PREFILL_POD
             and f["metric"] == "vllm:kv_cache_usage_perc")
    assert f["verdict"] == "HEADROOM"
    assert f["report_section"] == "headroom"
    assert "low_side_cannot_be_incident" in f["classifier"]["overrides_applied"]


def test_replay_a_does_not_flag_decode(replay_a):
    """Decode spans 5.5x. Nothing in decode may be reported on KV usage."""
    for f in replay_a["findings"]:
        if f["metric"] != "vllm:kv_cache_usage_perc":
            continue
        assert f.get("pod") not in DECODE_PODS
        assert "role=decode" not in f["group_key"]


def test_replay_a_never_mixes_roles_on_kv(replay_a):
    keys = {g["group_key"] for g in replay_a["groups"]
            if g["metric"] == "vllm:kv_cache_usage_perc"}
    for key in keys:
        assert not ("prefill" in key and "decode" in key)


def test_replay_a_gauge_means_not_a_scrape_gap(replay_a):
    f = next(f for f in replay_a["findings"]
             if f.get("pod") == IDLE_PREFILL_POD
             and f["metric"] == "vllm:kv_cache_usage_perc")
    assert f["flags"]["scrape_gap_suspected"] is False
    joined = " ".join(e["observed"] for e in f["evidence"])
    assert "gauge" in joined.lower()


# ---------------------------------------------------------------------------
# Replay B — the NIXL majority-affected pattern
# ---------------------------------------------------------------------------
@pytest.fixture()
def replay_b(config, metrics_doc, state):
    expired = dict(REPLAY_B_EXPIRED)
    expired.update(REPLAY_B_DECODE_EXPIRED)
    notifs = dict(REPLAY_B_NOTIFS)
    notifs.update({p: 0.0 for p in DECODE_PODS})
    responses = base_responses(metrics_doc, nixl_expired=expired,
                               nixl_notifs=notifs)
    return _seven_windows(metrics_doc, config, state, responses)


def test_replay_b_rediscovers_the_nixl_pattern(replay_b):
    hits = [f for f in replay_b["findings"]
            if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total"]
    assert hits, "Replay B must rediscover the NIXL expiry pattern"
    f = hits[0]
    assert f["finding_type"] == "absolute_floor_breach"
    assert f["score_mode"] == "absolute_floor"


def test_replay_b_reports_fourteen_of_twenty_four(replay_b):
    f = next(f for f in replay_b["findings"]
             if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total")
    assert f["group_n"] == 24
    assert len(f["pods"]) == 14
    assert f["affected_fraction"] == 0.58                # 14 / 24, to two places
    assert f["value"] == 150.0, "the 14 affected pods sum to 150"


def test_replay_b_inverted_detection_check(replay_b):
    """THE check. No finding may name any of the 8 clean pods.

    A naive z-scorer gets this exactly backwards: with 60% of the group
    affected the median is non-zero, so the 8 pods sitting at 0 become the
    maximum deviation and get reported as the broken ones.
    """
    for f in replay_b["findings"] + replay_b["watch_candidates"] \
            + replay_b["coverage_blocked_candidates"]:
        if not f["metric"].startswith("vllm:nixl"):
            continue
        named = set(f.get("pods", []))
        if f.get("pod"):
            named.add(f["pod"])
        overlap = named & set(NIXL_CLEAN)
        assert not overlap, (
            f"inverted detection: finding named clean pods {sorted(overlap)}")


def test_replay_b_names_only_affected_pods(replay_b):
    f = next(f for f in replay_b["findings"]
             if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total")
    assert set(f["pods"]) == set(NIXL_AFFECTED)


def test_replay_b_flags_majority_affected_and_distrusts_peer_median(replay_b):
    f = next(f for f in replay_b["findings"]
             if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total")
    assert f["flags"]["majority_affected"] is True
    assert f["peer_comparison_valid"] is False
    assert f["baseline"].startswith("absolute_floor")
    assert f["group_median"] not in (None, 0.0), (
        "the median really is non-zero; that is why it cannot be the baseline")


def test_replay_b_emits_a_bimodality_finding(replay_b):
    """Since Phase 1 step 12 (#4) the majority mode and the two modes are
    part of the one floor-breach finding, not a second finding."""
    group_level = [f for f in replay_b["findings"]
                   + replay_b["watch_candidates"]
                   + replay_b["coverage_blocked_candidates"]
                   if "majority_affected" in f["score_modes"]
                   and f["metric"].startswith("vllm:nixl")]
    assert group_level, "a majority-affected group must get a bimodality finding"
    f = group_level[0]
    assert f["finding_type"] == "absolute_floor_breach"
    assert f["modes"]["low_mode_n"] and f["modes"]["high_mode_n"]
    assert f["modes"]["low_mode_median"] == 0.0


def test_replay_b_suppresses_z_findings_for_that_group(replay_b):
    """Majority-affected means no per-pod z finding on that group+metric."""
    for f in replay_b["findings"]:
        if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total":
            assert f["finding_type"] != "peer_outlier"


def test_replay_b_uses_decode_as_cross_role_control(replay_b):
    f = next(f for f in replay_b["findings"]
             if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total")
    joined = " ".join(str(e.get("observed")) for e in f["evidence"])
    assert "decode" in joined.lower()


def test_replay_b_notes_the_infinite_ttl_contradiction(replay_b):
    f = next(f for f in replay_b["findings"]
             if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total")
    joined = " ".join(str(e.get("observed")) for e in f["evidence"])
    assert "engine_ttl" in joined
    assert "-1" in joined


def test_replay_b_both_nixl_counters_fire(replay_b):
    metrics = {f["metric"] for f in replay_b["findings"]}
    assert "vllm:nixl_num_kv_expired_reqs_total" in metrics
    assert "vllm:nixl_num_notifications_after_expiry_total" in metrics


# ---------------------------------------------------------------------------
# Negative control — 100% affected
# ---------------------------------------------------------------------------
def test_hundred_percent_affected_still_produces_a_finding(config, metrics_doc,
                                                           state):
    """The hardest case for peer grouping, and the floor rule still catches it.

    Every pod affected means the peer median is affected too, so there is no
    clean peer anywhere and z is ~0 for everyone. Only the absolute floor of 0
    still works.
    """
    expired = {p: 16.0 for p in PREFILL_PODS}
    expired.update({p: 0.0 for p in DECODE_PODS})
    responses = base_responses(metrics_doc, nixl_expired=expired)
    doc = _seven_windows(metrics_doc, config, state, responses)

    hits = [f for f in doc["findings"]
            if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total"
            and f["finding_type"] == "absolute_floor_breach"]
    assert hits, "100% affected must STILL be caught by the absolute floor"
    f = hits[0]
    assert f["affected_fraction"] == 1.0
    assert len(f["pods"]) == 24
    assert f["peer_comparison_valid"] is False
    assert f["flags"]["majority_affected"] is True
    # z is useless here and must not be presented as the reason.
    assert f["z_robust"] is None


def test_hundred_percent_affected_names_nobody_as_clean(config, metrics_doc,
                                                        state):
    expired = {p: 16.0 for p in PREFILL_PODS}
    expired.update({p: 0.0 for p in DECODE_PODS})
    responses = base_responses(metrics_doc, nixl_expired=expired)
    doc = _seven_windows(metrics_doc, config, state, responses)
    for f in doc["findings"]:
        if f["metric"] != "vllm:nixl_num_kv_expired_reqs_total":
            continue
        # Decode is all-zero and must never be reported as the outlier.
        assert not (set(f.get("pods", [])) & set(DECODE_PODS))


def test_all_zero_group_reports_no_data_not_no_outliers(config, metrics_doc,
                                                        state):
    """Zero everywhere on a waste counter is a data question, not an all-clear."""
    expired = {p: 0.0 for p in ALL_PODS}
    responses = base_responses(metrics_doc, nixl_expired=expired)
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    entry = gaps.get("vllm:nixl_num_kv_expired_reqs_total")
    assert entry is not None
    assert entry["status"] == "zero_locked"
    assert "not 'no outliers'" in entry["impact"].lower()


# ---------------------------------------------------------------------------
# Both replays together
# ---------------------------------------------------------------------------
def test_both_patterns_found_in_one_window(config, metrics_doc, state):
    expired = dict(REPLAY_B_EXPIRED)
    expired.update(REPLAY_B_DECODE_EXPIRED)
    notifs = dict(REPLAY_B_NOTIFS)
    notifs.update({p: 0.0 for p in DECODE_PODS})
    responses = base_responses(metrics_doc, nixl_expired=expired,
                               nixl_notifs=notifs)
    doc = _seven_windows(metrics_doc, config, state, responses)
    metrics = {f["metric"] for f in doc["findings"]}
    assert "vllm:kv_cache_usage_perc" in metrics, "Replay A pattern"
    assert "vllm:nixl_num_kv_expired_reqs_total" in metrics, "Replay B pattern"
    assert pg.dumps(doc), "the combined output must serialize"


def test_findings_are_ranked_by_persistence_weighted_score(replay_a):
    scores = [f["rank_score"] for f in replay_a["findings"]]
    assert scores == sorted(scores, reverse=True)


def test_replay_b_report_never_blames_a_clean_pod(replay_b):
    """The rendered report, not just the JSON, must not accuse the 8 clean pods.

    A clean pod name may appear in a group finding, but only under the
    "Not affected" label that says it is fine. It must never appear in a
    heading or under "Affected".
    """
    report = pg.render_report(replay_b)
    for line in report.splitlines():
        if not any(p in line for p in NIXL_CLEAN):
            continue
        assert not line.startswith("###"), (
            f"a clean pod is named in a finding heading: {line}")
        assert "**Affected" not in line, (
            f"a clean pod is listed as affected: {line}")
        if "Not affected" in line:
            assert "these pods are fine" in line


def test_replay_b_report_names_the_affected_pods_explicitly(replay_b):
    """A count alone is not enough; an operator needs the names."""
    report = pg.render_report(replay_b)
    assert "**Affected (14):**" in report
    for pod in NIXL_AFFECTED:
        assert pod in report
