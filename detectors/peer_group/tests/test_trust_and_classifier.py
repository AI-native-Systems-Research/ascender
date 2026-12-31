"""Spec 12.3 / 12.5 / 12.6 — absent-vs-zero, scrape gaps, grouping, classifier."""

from __future__ import annotations

import pytest

from .conftest import (ALL_PODS, BASE_TS, CLUSTER, DECODE_PODS, SCOPE, FakeProm, IDLE_PREFILL_POD,
                      PREFILL_PODS, REPLAY_A_PREFILL, WINDOW_SECONDS,
                      base_responses, empty, metric_query, render, run_window,
                      scalar, scrape_full, vec)
from detectors.peer_group import peer_group as pg


# ---------------------------------------------------------------------------
# Absent vs zero — the two-check design
# ---------------------------------------------------------------------------
def test_absent_metric_is_absent_not_zero():
    status = pg.classify_data_status(scalar(1.0), None)
    assert status == "absent"


def test_scraped_but_frozen_is_zero_locked():
    """The MFU case: series present, zero increase over 7 days.

    absent_over_time() returns nothing, so a presence check calls this healthy.
    Only the second liveness probe catches it. This is the single most important
    distinction in the package.
    """
    assert pg.classify_data_status(empty(), 0.0) == "zero_locked"


def test_live_metric_is_live():
    assert pg.classify_data_status(empty(), 42.0) == "live"


def test_no_liveness_answer_is_unknown_not_zero():
    assert pg.classify_data_status(empty(), None) == "unknown"


def test_absent_check_alone_cannot_distinguish_frozen_from_live():
    """Both frozen and live metrics pass the presence check identically."""
    frozen = pg.classify_data_status(empty(), 0.0)
    live = pg.classify_data_status(empty(), 100.0)
    assert frozen != live, "the liveness probe is what separates these"
    assert frozen == "zero_locked"


def test_every_liveness_probe_has_both_checks(metrics_doc):
    for probe in metrics_doc["liveness_probes"]:
        assert probe["absent_template"]
        assert probe["liveness_template"], (
            f"{probe['metric']}: a presence check alone is not sufficient")


def test_mfu_zero_locked_surfaces_in_data_gaps(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    mfu = gaps["vllm:estimated_flops_per_gpu_total"]
    assert mfu["status"] == "zero_locked"
    assert "enable-mfu-metrics" in mfu["likely_cause"]
    assert mfu["confidence"] == "high"


def test_absent_metric_never_yields_a_confident_zero_finding(config, metrics_doc,
                                                             state):
    """A metric that returns nothing must produce no findings for it."""
    responses = base_responses(metrics_doc)
    responses[metric_query(metrics_doc, "vllm:kv_cache_usage_perc")] = empty()
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    for f in doc["findings"] + doc["coverage_blocked_candidates"]:
        assert f["metric"] != "vllm:kv_cache_usage_perc"
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    assert gaps["vllm:kv_cache_usage_perc"]["status"] == "absent"


def test_missing_pod_series_is_not_imputed_as_zero(config, metrics_doc, state):
    """A pod with no series must NOT be scored as 0.

    An imputed 0 would be scored as the group's idlest pod and stretch the
    span: a completely fabricated finding.
    """
    kv = dict(REPLAY_A_PREFILL)
    dropped = PREFILL_PODS[5]
    kv.pop(dropped)
    from .conftest import REPLAY_A_DECODE
    kv.update(REPLAY_A_DECODE)
    responses = base_responses(metrics_doc)
    responses[metric_query(metrics_doc, "vllm:kv_cache_usage_perc")] = vec(
        [({"pod": p}, v) for p, v in kv.items()])
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    missing = {m["pod"] for m in doc["trust"]["missing_series"]
               if m["metric"] == "vllm:kv_cache_usage_perc"}
    assert dropped in missing
    for f in doc["findings"] + doc["coverage_blocked_candidates"]:
        assert f.get("pod") != dropped, "a missing pod must not be scored"


def test_nan_sample_is_treated_as_missing():
    resp = {"status": "success", "data": {"result": [
        {"metric": {"pod": "a"}, "value": [1, "NaN"]},
        {"metric": {"pod": "b"}, "value": [1, "0.5"]}]}}
    out = pg.parse_vector(resp)
    assert out == {"b": 0.5}, "NaN means missing, never 0"


def test_inf_sample_is_treated_as_missing():
    resp = {"status": "success", "data": {"result": [
        {"metric": {"pod": "a"}, "value": [1, "+Inf"]}]}}
    assert pg.parse_vector(resp) == {}


# ---------------------------------------------------------------------------
# Scrape-gap gates
# ---------------------------------------------------------------------------
def test_stale_endpoints_makes_everything_data_suspect(config, metrics_doc,
                                                       state):
    responses = base_responses(metrics_doc, stale=3.0)
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    assert doc["trust"]["telemetry_suspect"] is True
    for f in (doc["findings"] + doc["watch_candidates"]
              + doc["coverage_blocked_candidates"]):
        assert f["verdict"] == "DATA_SUSPECT"
    report = pg.render_report(doc)
    assert "TELEMETRY SUSPECT" in report


def test_low_scrape_coverage_excludes_the_pod(config, metrics_doc, state):
    cov = {p: 1.0 for p in ALL_PODS}
    cov[IDLE_PREFILL_POD] = 0.80
    responses = base_responses(
        metrics_doc, scrape=vec([({"pod": p}, v) for p, v in cov.items()]))
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    excluded = {e["pod"] for e in doc["trust"]["pods_excluded_scrape"]}
    assert IDLE_PREFILL_POD in excluded
    for f in doc["findings"] + doc["coverage_blocked_candidates"]:
        assert f.get("pod") != IDLE_PREFILL_POD


def test_scrape_coverage_fallback_when_up_is_absent(config, metrics_doc, state):
    responses = base_responses(metrics_doc, scrape=empty())
    fallback = render(metrics_doc,
                      metrics_doc["discovery_queries"]["scrape_coverage_fallback"])
    responses[fallback] = vec([({"pod": p}, 100.0) for p in ALL_PODS])
    doc, code, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    assert code == 0
    assert doc["trust"]["pods_excluded_scrape"] == []


def test_gauge_outlier_is_never_a_suspected_scrape_gap(config, metrics_doc,
                                                       state):
    """KV usage is a GAUGE. A gap cannot fake a low gauge reading.

    A gauge recovers to its true value the instant scraping resumes, so a
    missing-samples window shows as missing, not as a low value.
    """
    responses = base_responses(metrics_doc)
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    f = next(f for f in doc["findings"]
             if f.get("pod") == IDLE_PREFILL_POD
             and f["metric"] == "vllm:kv_cache_usage_perc")
    assert f["flags"]["scrape_gap_suspected"] is False
    assert f["verdict"] != "DATA_SUSPECT"


def test_counter_outlier_without_gauge_outlier_is_suspected(config, metrics_doc,
                                                            state):
    """Gate 3 — direction sanity.

    A counter-derived outlier with no matching gauge-derived outlier on the
    same pod looks like a scrape gap, so it is routed to Data trust rather than
    reported as waste.
    """
    # Flat KV so no gauge outlier exists anywhere, plus one NIXL-affected pod.
    flat = {p: 0.14 for p in PREFILL_PODS}
    from .conftest import REPLAY_A_DECODE
    expired = {p: 0.0 for p in ALL_PODS}
    expired[PREFILL_PODS[7]] = 50.0
    responses = base_responses(metrics_doc, prefill_kv=flat,
                               decode_kv=REPLAY_A_DECODE, nixl_expired=expired)
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    nixl = [f for f in doc["findings"] + doc["watch_candidates"]
            if f["metric"] == "vllm:nixl_num_kv_expired_reqs_total"]
    assert nixl
    assert any(f["flags"]["scrape_gap_suspected"] for f in nixl)
    assert all(f["verdict"] == "DATA_SUSPECT" for f in nixl
               if f["flags"]["scrape_gap_suspected"])


# ---------------------------------------------------------------------------
# Grouping and the shadow EPPs
# ---------------------------------------------------------------------------
def test_roles_are_never_mixed(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    for g in doc["groups"]:
        assert not ("prefill" in g["group_key"] and "decode" in g["group_key"])


def test_group_sizes_match_the_cluster(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    kv = {g["group_key"]: g for g in doc["groups"]
          if g["metric"] == "vllm:kv_cache_usage_perc"}
    assert kv["role=prefill"]["group_n"] == 24
    assert kv["role=decode"]["group_n"] == 16


@pytest.mark.parametrize("n,expect_scored", [
    (2, False), (3, False), (4, False), (5, True), (10, True)])
def test_group_size_bands(n, expect_scored):
    """n<=2 drop, 3-4 record but don't score, 5-9 raised threshold, 10+ full."""
    values = {f"p{i}": 0.1 for i in range(n - 1)}
    values[f"p{n - 1}"] = 9.9
    out = pg.robust_z(values, 0.005)
    assert out["mode"] in ("mad_zero", "normal")
    # the band logic itself lives in _score_group; this pins the boundary values
    cfg = pg.load_config()
    assert cfg["thresholds"]["min_score_n"] == 5
    assert cfg["thresholds"]["min_full_n"] == 10
    assert (n >= cfg["thresholds"]["min_score_n"]) == expect_scored


def test_small_group_gets_raised_threshold(config, metrics_doc, state):
    """5-9 peers means z_small (4.5), not z_full (3.5)."""
    kv = {p: 0.14 for p in PREFILL_PODS[:6]}
    from .conftest import REPLAY_A_DECODE
    kv[PREFILL_PODS[0]] = 0.002
    census = vec([({"pod": p, "node": "n1", "instance": f"{p}:8000"}, 4)
                  for p in PREFILL_PODS[:6]])
    responses = base_responses(metrics_doc)
    responses[render(metrics_doc, metrics_doc["discovery_queries"]["pods"])] = census
    responses[metric_query(metrics_doc, "vllm:kv_cache_usage_perc")] = vec(
        [({"pod": p}, v) for p, v in kv.items()])
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    g = next(g for g in doc["groups"]
             if g["metric"] == "vllm:kv_cache_usage_perc")
    assert g["group_n"] == 6
    # 4.5 for the small group, plus the 1.0 census-drift bump, because a
    # 6-pod prefill census is 18 short of the expected 24.
    assert g["threshold_used"] == 5.5


def test_three_or_four_peers_recorded_but_not_scored(config, metrics_doc, state):
    pods = PREFILL_PODS[:4]
    census = vec([({"pod": p, "node": "n1", "instance": f"{p}:8000"}, 4)
                  for p in pods])
    responses = base_responses(metrics_doc)
    responses[render(metrics_doc, metrics_doc["discovery_queries"]["pods"])] = census
    responses[metric_query(metrics_doc, "vllm:kv_cache_usage_perc")] = vec(
        [({"pod": p}, 0.002 if i == 0 else 0.14) for i, p in enumerate(pods)])
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    reasons = {s["reason"] for s in doc["skipped_groups"]
               if s["metric"] == "vllm:kv_cache_usage_perc"}
    assert "group_too_small" in reasons
    assert doc["findings"] == []


def test_two_peers_dropped_entirely(config, metrics_doc, state):
    pods = PREFILL_PODS[:2]
    census = vec([({"pod": p, "node": "n1", "instance": f"{p}:8000"}, 4)
                  for p in pods])
    responses = base_responses(metrics_doc)
    responses[render(metrics_doc, metrics_doc["discovery_queries"]["pods"])] = census
    responses[metric_query(metrics_doc, "vllm:kv_cache_usage_perc")] = vec(
        [({"pod": p}, 0.002 if i == 0 else 0.14) for i, p in enumerate(pods)])
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    reasons = {s["reason"] for s in doc["skipped_groups"]
               if s["metric"] == "vllm:kv_cache_usage_perc"}
    assert "group_degenerate" in reasons


def test_unknown_role_pod_never_joins_a_group():
    census = {"weird-pod": {"pod": "weird-pod", "role": "unknown", "node": "n"},
              "maple-prefill-0-0": {"pod": "maple-prefill-0-0",
                                    "role": "prefill", "node": "n"}}
    groups = pg.build_groups("role", census,
                             {"weird-pod": 1.0, "maple-prefill-0-0": 2.0},
                             ["prefill", "decode"])
    assert "role=unknown" not in groups
    assert groups == {"role=prefill": {"maple-prefill-0-0": 2.0}}


def test_role_restricted_metric_raises_on_wrong_role():
    census = {"d": {"pod": "d", "role": "decode", "node": "n"}}
    with pytest.raises(pg.ConfigError):
        pg.build_groups("role", census, {"d": 1.0}, ["prefill"])


def test_derive_role_from_name_and_label():
    assert pg.derive_role("maple-prefill-0-0") == "prefill"
    assert pg.derive_role("maple-decode-1-2") == "decode"
    assert pg.derive_role("mystery-pod") == "unknown"
    # llm_d_ai_role is the real label; role / llm_d_role do not exist.
    assert pg.derive_role("mystery-pod", {"llm_d_ai_role": "prefill"}) == "prefill"
    assert pg.derive_role("maple-prefill-0-0", {"llm_d_ai_role": "decode"}) == "decode"
    assert pg.derive_role("mystery-pod", {"role": "prefill"}) == "unknown"
    assert pg.derive_role("mystery-pod", {"llm_d_role": "prefill"}) == "unknown"


def test_role_comes_from_llm_d_ai_role_join(config, metrics_doc, state):
    """DCGM discovery has no role label; the vLLM join supplies llm_d_ai_role,
    and it wins over the pod name."""
    responses = base_responses(metrics_doc)
    dq = metrics_doc["discovery_queries"]
    odd = "maple-worker-7"
    responses[render(metrics_doc, dq["pods"])] = vec(
        [({"pod": p, "node": "n1"}, 8) for p in ALL_PODS + [odd]])
    responses[render(metrics_doc, dq["roles"])] = vec(
        [({"pod": odd, "llm_d_ai_role": "decode"}, 1)])
    prom = FakeProm(responses)
    a = pg.Analyzer(prom=prom, config=config, metrics_doc=metrics_doc,
                    state_path=state, scope=SCOPE, at=BASE_TS)
    census, unclassified = a.discover_census()
    assert census[odd]["role"] == "decode"
    assert census[PREFILL_PODS[0]]["role"] == "prefill"   # name fallback
    assert not unclassified


def test_shadow_epps_are_recorded_and_scoped_out(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    shadows = doc["trust"]["shadow_epps_seen"]
    spares = {e.name for e in CLUSTER.epps_for(SCOPE.pool_id, roles=("spare",))}
    active = CLUSTER.active_epps(SCOPE.pool_id)[0].name
    assert set(shadows) == spares and len(spares) == 2
    assert active in doc["trust"]["epp_scope_applied"]
    assert doc["header"]["traffic"]["status"] == "ok"
    assert doc["header"]["traffic"]["top_share"] == 1.0
    assert doc["header"]["traffic"]["shares"][active] == 1.0


def test_epp_traffic_split_is_followed_and_reported(config, metrics_doc, state):
    """Live EPP detection is by request share within the pool, not series
    existence. A split with no EPP at 90% uses every EPP with traffic."""
    from .conftest import traffic_responses
    active = CLUSTER.active_epps(SCOPE.pool_id)[0].name
    spare = sorted(e.name for e in CLUSTER.epps_for(SCOPE.pool_id, roles=("spare",)))[0]
    responses = base_responses(metrics_doc)
    responses.update(traffic_responses({active: 2000.0, spare: 11400.0}))
    doc, _, a = run_window(metrics_doc, config, state, responses, BASE_TS)
    tr = doc["header"]["traffic"]
    assert tr["status"] == "mixed" and tr["epp_rules_stopped"] is False
    assert tr["epps"] == sorted([active, spare])
    # The pods form (a live run) leaves nothing to confirm in the block.
    assert tr["changes"] and tr["to_confirm"] == []
    # Both EPPs scope every EPP question of this run.
    epp_calls = [c for c in a.prom.calls if "llm_d_epp_flow_control" in c]
    assert epp_calls and all(active in c and spare in c for c in epp_calls)
    report = pg.render_report(doc)
    assert "EPP CHANGE" in report


def test_unscoped_epp_query_is_refused(metrics_doc):
    metric = {"name": "test", "requires_epp_scope": True}
    with pytest.raises(pg.ConfigError):
        pg.validate_query(metric, 'some_metric{$NAMESPACE_SELECTOR}')
    pg.validate_query(metric, 'some_metric{$NAMESPACE_SELECTOR, $EPP_SELECTOR}')


def test_epp_traffic_without_an_app_name_stops_the_epp_rules(config, metrics_doc, state):
    """An EPP with traffic in the pool's namespace whose name label is gone:
    the check cannot tell which EPP serves the pool. It never guesses: the
    EPP rules stop (missing, not zero) and the run still scores the rest."""
    from detectors.core import traffic as core_traffic
    responses = base_responses(metrics_doc)
    responses[core_traffic.TRAFFIC_QUERY] = vec([({"namespace": SCOPE.namespace}, 1000.0)])
    # The pods form (a live run) gets the same row: no pod, no app name.
    responses[core_traffic.POD_TRAFFIC_QUERY] = responses[core_traffic.TRAFFIC_QUERY]
    responses[core_traffic.EPP_POOL_QUERY] = vec([({"namespace": SCOPE.namespace}, 1)])
    responses[core_traffic.EPP_POOL_FALLBACK_QUERY] = vec([])
    doc, code, a = run_window(metrics_doc, config, state, responses, BASE_TS)
    assert code == pg.EXIT_OK
    assert doc["header"]["traffic"]["status"] == "unknown"
    assert doc["header"]["traffic"]["epp_rules_stopped"] is True
    # The pods form's stop: no router of the pool carried traffic (the one
    # with traffic reports no InferencePool, so it is in no pool).
    assert doc["header"]["traffic"]["stop_kind"] == "no_router_traffic"
    assert "no router of pool" in " ".join(doc["header"]["traffic"]["reasons"])
    assert doc["trust"]["epp_scope_applied"] is None
    assert not [c for c in a.prom.calls if "llm_d_epp_flow_control" in c]


def test_role_gpu_model_collapses_when_one_gpu_type(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    reasons = [s["reason"] for s in doc["skipped_groups"]]
    assert "duplicate_of_role_group_single_gpu_model" in reasons
    keys = {g["group_key"] for g in doc["groups"]}
    assert not any("gpu_model=" in k for k in keys)


def test_actual_gpu_count_is_recorded_never_assumed(config, metrics_doc, state):
    """Record the ACTUAL per-pod GPU count (160 = 40 x 4 in the test cluster);
    never assume 4."""
    responses = base_responses(metrics_doc)
    gpu_q = render(metrics_doc, metrics_doc["discovery_queries"]["gpu_model"])
    counts = {p: 4 for p in ALL_PODS}
    counts[PREFILL_PODS[3]] = 3
    responses[gpu_q] = vec([({"pod": p, "modelName": "Madeup GPU M70 48GB"}, c)
                            for p, c in counts.items()])
    _, _, analyzer = run_window(metrics_doc, config, state, responses, BASE_TS)
    census, _ = analyzer.discover_census()
    assert census[PREFILL_PODS[3]]["gpu_count"] == 3
    assert census[PREFILL_PODS[0]]["gpu_count"] == 4


def test_census_drift_raises_thresholds(config, metrics_doc, state):
    few = PREFILL_PODS[:10] + DECODE_PODS
    responses = base_responses(metrics_doc)
    responses[render(metrics_doc, metrics_doc["discovery_queries"]["pods"])] = vec(
        [({"pod": p, "node": "n1", "instance": f"{p}:8000"}, 4) for p in few])
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    assert doc["cluster"]["census_drift"] is True
    g = next(g for g in doc["groups"]
             if g["metric"] == "vllm:kv_cache_usage_perc"
             and g["group_key"] == "role=prefill")
    assert g["threshold_used"] == 4.5   # 3.5 + 1.0 bump


def test_group_coverage_below_90pct_is_not_scored(config, metrics_doc, state):
    kv = {p: REPLAY_A_PREFILL[p] for p in PREFILL_PODS[:15]}
    from .conftest import REPLAY_A_DECODE
    kv.update(REPLAY_A_DECODE)
    responses = base_responses(metrics_doc)
    responses[metric_query(metrics_doc, "vllm:kv_cache_usage_perc")] = vec(
        [({"pod": p}, v) for p, v in kv.items()])
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    reasons = {s["reason"] for s in doc["skipped_groups"]
               if s["metric"] == "vllm:kv_cache_usage_perc"}
    assert "coverage_below_90pct" in reasons


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value,band", [
    (0.0, "LOW"), (0.39, "LOW"), (0.40, "MEDIUM"), (0.59, "MEDIUM"),
    (0.60, "HIGH"), (0.84, "HIGH"), (0.85, "CRITICAL"), (0.99, "CRITICAL"),
    (None, "UNKNOWN")])
def test_saturation_bands(value, band):
    assert pg.band_saturation(value) == band


@pytest.mark.parametrize("value,band", [
    (0, "LOW"), (1, "MEDIUM"), (5, "MEDIUM"), (6, "HIGH"), (None, "UNKNOWN")])
def test_waiting_bands(value, band):
    assert pg.band_waiting(value) == band


@pytest.mark.parametrize("value,band", [
    (0, "LOW"), (1, "MEDIUM"), (100, "MEDIUM"), (101, "CRITICAL"),
    (None, "UNKNOWN")])
def test_preemption_bands(value, band):
    assert pg.band_preemptions(value) == band


def test_severity_is_the_max_of_the_three():
    assert pg.combine_bands("LOW", "LOW", "HIGH") == "HIGH"
    assert pg.combine_bands("LOW", "MEDIUM", "LOW") == "MEDIUM"
    assert pg.combine_bands("LOW", "LOW", "LOW") == "LOW"
    assert pg.combine_bands("LOW", "UNKNOWN", "MEDIUM") == "UNKNOWN"
    assert pg.combine_bands("UNKNOWN", "HIGH", "LOW") == "HIGH"
    assert pg.combine_bands("UNKNOWN", "CRITICAL", "LOW") == "CRITICAL"


def _classify(**kw):
    base = dict(stale_endpoints=0, is_outlier=True, persistence="PERSISTENT",
                band="LOW", scrape_gap_suspected=False, pod_preemptions=0,
                pod_waiting_capacity=0, low_side=False,
                finding_type="peer_outlier")
    base.update(kw)
    return pg.classify(**base)


def test_decision_table_routes_each_verdict_to_its_own_section():
    assert _classify(band="LOW")[0] == "HEADROOM"
    assert _classify(band="MEDIUM")[0] == "WATCH"
    assert _classify(band="HIGH")[0] == "INCIDENT"
    assert _classify(band="CRITICAL")[0] == "INCIDENT"
    assert _classify(persistence="NOT_PERSISTENT")[0] == "WATCH"
    assert _classify(persistence="INSUFFICIENT_COVERAGE")[0] == "WATCH"
    assert _classify(stale_endpoints=2)[0] == "DATA_SUSPECT"
    assert _classify(scrape_gap_suspected=True)[0] == "DATA_SUSPECT"
    assert _classify(is_outlier=False)[0] == "NO_FINDING"


def test_per_pod_preemption_over_100_forces_incident():
    verdict, overrides = _classify(band="LOW", pod_preemptions=101)
    assert verdict == "INCIDENT"
    assert "pod_preemption_override" in overrides


def test_per_pod_preemption_above_zero_only_warns():
    """CONVENTIONS.md section 6: > 0 warn, > 100 incident."""
    verdict, overrides = _classify(band="LOW", pod_preemptions=4)
    assert verdict == "WATCH"
    assert "pod_preemption_warn" in overrides


def test_unknown_band_blocks_headroom_and_is_not_an_incident():
    for ft in ("peer_outlier", "absolute_floor_breach"):
        verdict, overrides = _classify(band="UNKNOWN", finding_type=ft)
        assert verdict == "WATCH"
    assert _classify(band="UNKNOWN", low_side=True)[0] == "WATCH"
    verdict, overrides = _classify(band="UNKNOWN",
                                   finding_type="absolute_floor_breach",
                                   low_side=True, pod_waiting_capacity=9)
    assert verdict == "WATCH"
    assert "headroom_blocked_band_unknown" in overrides


def test_missing_pod_input_blocks_headroom():
    for kw in ({"pod_preemptions": None}, {"pod_waiting_capacity": None}):
        verdict, overrides = _classify(band="LOW", **kw)
        assert verdict == "WATCH"
        assert "headroom_blocked_pod_input_missing" in overrides


def test_missing_classifier_inputs_never_yield_headroom(config, metrics_doc,
                                                       state):
    """Missing saturation/waiting/preemptions is UNKNOWN, never LOW or 0."""
    responses = base_responses(metrics_doc)
    cq = metrics_doc["classifier_queries"]
    for key in ("saturation_effective", "waiting_capacity", "preemptions"):
        responses.pop(render(metrics_doc, cq[key]))
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    sat = doc["saturation"]
    assert sat["band"] == "UNKNOWN"
    assert sat["band_inputs"] == {"S": "UNKNOWN", "W": "UNKNOWN", "P": "UNKNOWN"}
    assert sat["waiting_capacity_max"] is None
    assert sat["preemptions_window_max"] is None
    everything = (doc["findings"] + doc["watch_candidates"]
                  + doc["coverage_blocked_candidates"])
    assert everything
    assert all(f["verdict"] != "HEADROOM" for f in everything)
    assert "CLASSIFIER INPUT MISSING" in pg.render_report(doc)


def test_per_pod_waiting_over_five_forces_incident():
    verdict, overrides = _classify(band="LOW", pod_waiting_capacity=9)
    assert verdict == "INCIDENT"
    assert "pod_capacity_waiting_override" in overrides


def test_low_side_outlier_is_never_an_incident():
    """A pod doing LESS work than its peers cannot be overloaded. But HIGH
    saturation blocks headroom (CONVENTIONS.md section 6), so it is WATCH."""
    verdict, overrides = _classify(band="HIGH", low_side=True)
    assert verdict == "WATCH"
    assert "low_side_cannot_be_incident" in overrides
    assert "headroom_blocked_band_high" in overrides
    assert _classify(band="LOW", low_side=True)[0] == "HEADROOM"


def test_low_side_cap_beats_the_preemption_override():
    """The cap keeps a low-side pod out of INCIDENT, but a pod that preempts
    has no room to spare: WATCH, as with 1 to 100 preemptions, never HEADROOM."""
    for preemptions in (4, 100, 101, 300):
        verdict, overrides = _classify(band="LOW", low_side=True,
                                       pod_preemptions=preemptions)
        assert verdict == "WATCH", preemptions
        assert "low_side_cannot_be_incident" in overrides


def test_low_side_pod_under_its_own_pressure_is_never_headroom():
    verdict, overrides = _classify(band="LOW", low_side=True,
                                   pod_waiting_capacity=9)
    assert verdict == "WATCH"
    assert "pod_capacity_waiting_override" in overrides
    assert "headroom_blocked_pod_pressure" in overrides
    # MEDIUM is WATCH on its own; 300 preemptions must not lift it to HEADROOM.
    verdict, _ = _classify(band="MEDIUM", low_side=True, pod_preemptions=300)
    assert verdict == "WATCH"
    verdict, _ = _classify(band="LOW", low_side=True,
                           finding_type="absolute_floor_breach",
                           pod_preemptions=300)
    assert verdict == "WATCH"
    # A quiet low-side pod is still headroom.
    assert _classify(band="LOW", low_side=True)[0] == "HEADROOM"


def test_deferred_never_pushes_toward_incident(config, metrics_doc, state):
    """17 deferred requests is flow-control policy, not capacity pressure."""
    responses = base_responses(metrics_doc, waiting_deferred=17.0,
                               waiting_capacity=0.0)
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    assert doc["saturation"]["waiting_deferred_max"] == 17.0
    assert doc["saturation"]["waiting_capacity_max"] == 0.0
    assert doc["saturation"]["band"] == "LOW"
    assert all(f["verdict"] != "INCIDENT" for f in doc["findings"])
    assert "policy" in doc["saturation"]["deferred_note"].lower()


def test_zero_preemptions_stay_in_the_classifier(config, metrics_doc, state):
    """Zero IS the signal. It must never be dropped for being zero."""
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    assert doc["saturation"]["preemptions_window_max"] == 0.0
    assert doc["saturation"]["band_inputs"]["P"] == "LOW"


def test_capacity_zero_makes_kv_imbalance_headroom(config, metrics_doc, state):
    responses = base_responses(metrics_doc, waiting_capacity=0.0)
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    f = next(f for f in doc["findings"]
             if f.get("pod") == IDLE_PREFILL_POD)
    assert f["verdict"] == "HEADROOM"
    assert f["report_section"] == "headroom"


def test_high_saturation_does_not_make_an_idle_pod_an_incident(config,
                                                               metrics_doc,
                                                               state):
    """Even at CRITICAL saturation, the IDLE pod is not an INCIDENT.

    The low-side cap is what prevents the nonsense verdict "this pod using 1%
    of its KV cache is overloaded". The cluster being busy does not make the
    quietest pod the problem. But HIGH or above blocks headroom, so it is
    WATCH, not HEADROOM.
    """
    responses = base_responses(metrics_doc, saturation=0.95,
                               waiting_capacity=12.0)
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    assert doc["saturation"]["band"] == "CRITICAL"
    f = next(f for f in doc["watch_candidates"] if f.get("pod") == IDLE_PREFILL_POD)
    assert f["verdict"] == "WATCH"
    assert "low_side_cannot_be_incident" in f["classifier"]["overrides_applied"]
    assert "headroom_blocked_band_critical" in f["classifier"]["overrides_applied"]
    assert not any(f.get("pod") == IDLE_PREFILL_POD for f in doc["findings"])


def test_high_side_outlier_under_high_saturation_is_an_incident(config,
                                                                metrics_doc,
                                                                state):
    """The mirror case: a pod doing MORE work, while the pool is saturated."""
    kv = {p: 0.14 for p in PREFILL_PODS}
    kv[PREFILL_PODS[9]] = 0.98          # hot pod, high side
    from .conftest import REPLAY_A_DECODE
    responses = base_responses(metrics_doc, prefill_kv=kv,
                               decode_kv=REPLAY_A_DECODE, saturation=0.95,
                               waiting_capacity=12.0)
    doc = None
    for i in range(3):
        doc, _, _ = run_window(metrics_doc, config, state, responses,
                               BASE_TS + i * WINDOW_SECONDS)
    hot = [f for f in doc["findings"] if f.get("pod") == PREFILL_PODS[9]]
    assert hot, "a hot pod must be found"
    assert hot[0]["verdict"] == "INCIDENT"
    assert hot[0]["report_section"] == "incidents"


def test_epp_cross_check_uses_a_tolerance_band(config, metrics_doc, state):
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    cc = doc["cross_checks"]["computed_mad_vs_epp_std_dev"]
    assert cc is not None
    assert "tolerance" in cc["note"]
    assert isinstance(cc["agrees"], bool)


# ---------------------------------------------------------------------------
# Suppressions
# ---------------------------------------------------------------------------
def test_the_leader_election_suppression_is_preseeded(state):
    conn = pg.connect_rw(state)
    sup = pg.load_suppressions(conn)
    conn.close()
    assert "*|replica_count|*" in {s["pattern"] for s in sup}


def test_leader_election_case_is_suppressed(state):
    conn = pg.connect_rw(state)
    sup = pg.load_suppressions(conn)
    conn.close()
    reason = pg.is_suppressed(sup, "any-pod", "replica_count", "role=epp")
    assert reason and "leader election" in reason


def test_no_seeded_suppression_names_an_epp(state):
    """Spare EPPs are left out by the traffic check and the EPP scope, from
    cluster.yaml's roles. A seeded row naming EPP versions would fit one
    cluster only."""
    import re
    conn = pg.connect_rw(state)
    sup = pg.load_suppressions(conn)
    conn.close()
    assert [s["pattern"] for s in sup] == ["*|replica_count|*"]
    assert not any(re.search(r"v[0-9]", s["pattern"] + s["reason"]) for s in sup)
    assert not pg.is_suppressed(sup, "maple-production-epp-v5-abc", "anything",
                                "role=epp")


# ---------------------------------------------------------------------------
# CONVENTIONS.md alignment
# ---------------------------------------------------------------------------
def _kv_reuse_entry(doc):
    return next(g for g in doc["trust"]["data_gaps"]
                if g["metric"] == "vllm:kv_block_reuse_gap_seconds")


def test_kv_block_reuse_gap_is_probed_not_hardcoded(config, metrics_doc, state):
    ctx = metrics_doc["context_metrics"][0]
    live_q = render(metrics_doc, ctx["liveness_template"])
    assert "vllm:kv_block_reuse_gap_seconds_count" in live_q
    responses = base_responses(metrics_doc)
    # Nothing recorded for it: must NOT claim live / 24 series.
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS)
    entry = _kv_reuse_entry(doc)
    assert entry["status"] != "live" and entry["series_count"] == 0
    responses[live_q] = vec([({"pod": p}, 25000.0) for p in PREFILL_PODS])
    responses[render(metrics_doc, ctx["absent_template"])] = empty()
    doc, _, _ = run_window(metrics_doc, config, state, responses,
                           BASE_TS + WINDOW_SECONDS)
    entry = _kv_reuse_entry(doc)
    assert entry["status"] == "live" and entry["series_count"] == 24


def test_forbidden_metric_names_are_refused(metrics_doc):
    import copy
    import json
    import re
    blob = json.dumps(metrics_doc)
    for name in pg.FORBIDDEN_METRIC_NAMES:
        assert not re.search(re.escape(name) + r"(?![A-Za-z0-9_:])", blob), name
    for bad in ("vllm:request_success_total",
                "vllm:nixl_num_kv_notifications_after_expiry_total",
                "vllm:nixl_num_failed_transfers"):
        doc = copy.deepcopy(metrics_doc)
        doc["metrics"][1]["promql_template"] = f"increase({bad}{{$VLLM_SELECTOR}}[$LOOKBACK])"
        with pytest.raises(pg.ConfigError):
            pg.validate_metrics_doc(doc, scope=SCOPE)
    doc = copy.deepcopy(metrics_doc)
    doc["metrics"][1]["promql_template"] = (
        "increase(vllm:nixl_num_failed_transfers_total{$VLLM_SELECTOR}[$LOOKBACK])")
    pg.validate_metrics_doc(doc, scope=SCOPE)   # the correct spelling is fine


def test_throughput_and_kv_use_the_full_window(metrics_doc):
    for name in ("vllm:generation_tokens_rate", "vllm:prompt_tokens_rate"):
        q = metric_query(metrics_doc, name)
        assert "[24h]" in q and "[30m]" not in q, q
    kv = metric_query(metrics_doc, "vllm:kv_cache_usage_perc")
    assert "avg_over_time(vllm:kv_cache_usage_perc" in kv and "[24h]" in kv


def test_absent_checks_use_24h(metrics_doc):
    for probe in metrics_doc["liveness_probes"]:
        assert "[24h]" in render(metrics_doc, probe["absent_template"])


def test_gpu_model_string_has_spaces(config):
    """The GPU model is the pool's (cluster.yaml gpu_type, DCGM's modelName
    with spaces), never the tool config's (Phase 1 step 8)."""
    from .conftest import CLUSTER
    assert "cluster" not in config
    assert CLUSTER.pools[0].gpu_type == "Madeup GPU M70 48GB"


@pytest.mark.parametrize("key", ["saturation_effective", "saturation_by_role",
                                 "waiting_capacity"])
def test_band_inputs_are_sustained_not_instant(metrics_doc, key):
    """CONVENTIONS.md section 6, sustained vs spike. The inputs that set the
    band (and so can allow or block HEADROOM) are read over the whole window
    in 1m steps, as the busiest-1% level. An instant read at the pinned
    timestamp would judge a whole day by its last second."""
    flat = "".join(render(metrics_doc, metrics_doc["classifier_queries"][key]).split())
    assert flat.startswith("quantile_over_time(0.99,"), flat
    assert flat.endswith(f"[{pg.render_lookback(WINDOW_SECONDS)}:1m])"), flat
    if key == "waiting_capacity":
        assert 'reason="capacity"' in flat and "deferred" not in flat
