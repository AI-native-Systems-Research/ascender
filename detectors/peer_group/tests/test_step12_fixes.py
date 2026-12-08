"""Phase 1 step 12: the peer group's recorded tool problems, each with a test.

Each test follows one recorded problem (`phase1/tool-problems.md` in the
workspace); the data is made up. No network.
"""
from __future__ import annotations

from .conftest import (BASE_TS, DECODE_PODS, PREFILL_PODS, WINDOW_SECONDS, base_responses,
                      metric_query, run_window, vec)
from detectors.peer_group import peer_group as pg

GPU = "DCGM_FI_DEV_GPU_UTIL"


def _windows(metrics_doc, config, state, responses, n=3):
    doc = None
    for i in range(n):
        doc, code, a = run_window(metrics_doc, config, state, responses,
                                  BASE_TS + i * WINDOW_SECONDS)
    return doc, code, a


def _all(doc):
    return doc["findings"] + doc["watch_candidates"] + doc["coverage_blocked_candidates"]


# --------------------------------------------------------------------------- #
# 1. A pod BELOW its peers was INCIDENT when the group had zero spread
# --------------------------------------------------------------------------- #

def test_a_pod_below_a_zero_spread_group_is_never_an_incident(config, metrics_doc, state):
    """Nov 16: decode GPU use, median 100.0, MAD 0. Six pods below it were
    INCIDENT under HIGH saturation, because the low-side guard needed a z,
    and a zero-spread group has none."""
    low = {DECODE_PODS[0]: 88.625, DECODE_PODS[1]: 96.125}
    responses = base_responses(metrics_doc, saturation=0.658)
    gpu = {p: 100.0 for p in DECODE_PODS}
    gpu.update(low)
    gpu.update({p: 40.0 + i for i, p in enumerate(PREFILL_PODS)})
    responses[metric_query(metrics_doc, GPU)] = vec([({"pod": p}, v) for p, v in gpu.items()])
    doc, _code, _a = _windows(metrics_doc, config, state, responses)
    assert doc["saturation"]["band"] == "HIGH"
    hits = [f for f in _all(doc) if f["metric"] == GPU and f.get("pod") in low
            and f["group_key"] == "role=decode"]
    assert {f["pod"] for f in hits} == set(low)
    for f in hits:
        assert f["group_mad"] == 0.0 and f["z_robust"] is None
        assert f["finding_type"] == "mad_zero_divergence"
        assert f["verdict"] != "INCIDENT"
        assert f["verdict"] == "WATCH"          # HIGH blocks headroom too
        overrides = f["classifier"]["overrides_applied"]
        assert "low_side_cannot_be_incident" in overrides
        assert "headroom_blocked_band_high" in overrides


def test_a_pod_above_a_zero_spread_group_can_still_be_an_incident(config, metrics_doc, state):
    """The fix is about the side, not about zero spread: a pod ABOVE a
    unanimous group on a work metric under HIGH load is still an incident."""
    responses = base_responses(metrics_doc, saturation=0.9)
    gpu = {p: 50.0 for p in DECODE_PODS}
    gpu[DECODE_PODS[3]] = 99.0
    gpu.update({p: 40.0 + i for i, p in enumerate(PREFILL_PODS)})
    responses[metric_query(metrics_doc, GPU)] = vec([({"pod": p}, v) for p, v in gpu.items()])
    doc, _code, _a = _windows(metrics_doc, config, state, responses)
    hit = [f for f in _all(doc) if f["metric"] == GPU and f.get("pod") == DECODE_PODS[3]]
    assert hit and hit[0]["verdict"] == "INCIDENT"
    assert "low_side_cannot_be_incident" not in hit[0]["classifier"]["overrides_applied"]


# --------------------------------------------------------------------------- #
# 2. NIXL expiry counters were labelled "feature gate off"
# --------------------------------------------------------------------------- #

NIXL = ("vllm:nixl_num_kv_expired_reqs_total", "vllm:nixl_num_notifications_after_expiry_total")


def test_nixl_counters_at_zero_are_not_a_feature_gate(config, metrics_doc, state):
    """Nov 16-17: no NIXL expiries, so both counters read 0 on every pod. They
    were labelled "feature gate off (--enable-mfu-metrics)"."""
    zeros = {p: 0.0 for p in PREFILL_PODS + DECODE_PODS}
    responses = base_responses(metrics_doc, nixl_expired=zeros, nixl_notifs=zeros)
    doc, _code, _a = run_window(metrics_doc, config, state, responses, BASE_TS)
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    for name in NIXL:
        assert gaps[name]["status"] == "zero_locked"
        cause = gaps[name]["likely_cause"]
        assert "feature gate" not in cause and "mfu" not in cause.lower()
        assert "did not move" in cause
    rows = [line for line in pg.render_report(doc).splitlines()
            if any(f"`{name}`" in line for name in NIXL)]
    assert len(rows) == 2
    assert all("feature gate" not in r and "did not move" in r for r in rows)


def test_only_a_metric_that_names_its_gate_is_blamed_on_one():
    assert pg.zero_locked_cause({"feature_gate": "mfu"}) == \
        "feature gate off (--enable-mfu-metrics)"
    assert "Not a feature gate" in pg.zero_locked_cause({"name": "x"})
    assert pg.zero_locked_cause({"retain_when_zero_locked": True}) == "may be genuinely zero"
    for m in pg.load_metrics()["metrics"]:
        assert not m.get("feature_gate"), m["name"]     # none of the 12 is gated today


# --------------------------------------------------------------------------- #
# #2. "No capacity pressure anywhere" on a day the pool waited 6% of the time
# --------------------------------------------------------------------------- #

def _share_query(metrics_doc):
    from .conftest import SCOPE
    entry = metrics_doc["evidence_queries"]["waiting_capacity_share"]
    return pg.render_promql(entry["template"], scope=SCOPE, window_seconds=86400,
                            short_window="30m", lookback=pg.lookback_in_days(86400))


def test_the_share_question_reuses_the_recorded_text(metrics_doc):
    """A new question must be one the stored snapshots already answer: the
    rule pack's whole-day capacity-waiting share, spelled with [1d:1m]."""
    from .conftest import SCOPE
    vllm = SCOPE.values["VLLM_SELECTOR"]
    assert _share_query(metrics_doc) == (
        "avg_over_time((sum(vllm:num_requests_waiting_by_reason{" + vllm
        + ', reason="capacity"}) > bool 0)[1d:1m])')


def test_capacity_evidence_says_what_was_measured(config, metrics_doc, state):
    """Nov 17: the busiest pod's busiest-1% capacity wait was 0, but the pool
    had a request waiting for capacity in 6.3% of the day's minutes. The old
    evidence title was "no capacity pressure anywhere" on every finding."""
    responses = base_responses(metrics_doc, waiting_capacity=0.0)
    responses[_share_query(metrics_doc)] = vec([({}, 0.06319444444444444)])
    doc, _code, _a = _windows(metrics_doc, config, state, responses)
    sat = doc["saturation"]
    assert sat["waiting_capacity_share"] == 0.063194
    assert sat["waiting_capacity_max"] == 0.0
    assert sat["band_inputs"]["W"] == "LOW"          # the band logic did not change
    found = _all(doc)
    assert found
    for f in found:
        titles = [e["description"] for e in f["evidence"]]
        assert "no capacity pressure anywhere" not in titles
        share = [e for e in f["evidence"] if e["description"].startswith(
            "capacity waiting, whole pool")]
        assert share and share[0]["observed"].startswith("6.32% of minutes")
        assert share[0]["promql"] == _share_query(metrics_doc)
        assert any(t.startswith("capacity waiting, busiest single pod") for t in titles)
    report = pg.render_report(doc)
    assert "(whole pool): 6.32%" in report
    # The capacity metric read 0 at one moment: said as such, not "zero_locked".
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    cap = gaps["vllm:num_requests_waiting_by_reason_capacity"]
    assert cap["status"] == "zero_at_moment"
    assert "one moment" in cap["likely_cause"]


def test_a_missing_share_is_missing_not_zero(config, metrics_doc, state):
    doc, _code, _a = _windows(metrics_doc, config, state, base_responses(metrics_doc))
    assert doc["saturation"]["waiting_capacity_share"] is None
    for f in _all(doc):
        share = [e for e in f["evidence"] if e["description"].startswith(
            "capacity waiting, whole pool")]
        assert share[0]["observed"].startswith("MISSING")
    assert "(whole pool): MISSING" in pg.render_report(doc)


# --------------------------------------------------------------------------- #
# #4. The NIXL finding was counted twice
# --------------------------------------------------------------------------- #

def test_a_nixl_group_breach_is_one_finding_not_two(config, metrics_doc, state):
    """14 of 24 prefill pods above the floor of 0 is a floor breach AND a
    majority. It was two findings with two fingerprints for the same pods."""
    from .conftest import NIXL_AFFECTED, NIXL_CLEAN, REPLAY_B_EXPIRED, REPLAY_B_NOTIFS
    decode0 = {p: 0.0 for p in DECODE_PODS}
    responses = base_responses(metrics_doc, nixl_expired={**REPLAY_B_EXPIRED, **decode0},
                               nixl_notifs={**REPLAY_B_NOTIFS, **decode0})
    doc, _code, _a = _windows(metrics_doc, config, state, responses, n=4)
    for name in NIXL:
        group = [f for f in _all(doc) if f["metric"] == name and f["group_key"] == "role=prefill"]
        assert len(group) == 1, [(f["finding_type"], f["fingerprint"]) for f in group]
        f = group[0]
        assert f["finding_type"] == "absolute_floor_breach"
        # The fingerprint is the floor finding's, so history still lines up.
        assert f["fingerprint"] == pg.fingerprint_of(None, name, "role=prefill",
                                                     "absolute_floor_breach")
        assert f["score_modes"] == ["absolute_floor", "majority_affected"]
        assert f["flags"]["majority_affected"] is True
        assert sorted(f["pods"]) == sorted(NIXL_AFFECTED)
        assert sorted(f["unaffected_pods"]) == sorted(NIXL_CLEAN)
        assert f["modes"]["low_mode_median"] == 0.0
    assert not [f for f in _all(doc) if f["finding_type"] == "majority_affected"
                and f["metric"] in NIXL]



# --------------------------------------------------------------------------- #
# #8. KV-spread evidence was attached to NIXL findings
# --------------------------------------------------------------------------- #

def test_kv_spread_evidence_only_on_kv_cache_findings(config, metrics_doc, state):
    from .conftest import REPLAY_B_EXPIRED, REPLAY_B_NOTIFS
    decode0 = {p: 0.0 for p in DECODE_PODS}
    responses = base_responses(metrics_doc, nixl_expired={**REPLAY_B_EXPIRED, **decode0},
                               nixl_notifs={**REPLAY_B_NOTIFS, **decode0})
    doc, _code, _a = _windows(metrics_doc, config, state, responses, n=4)
    found = _all(doc)
    kv = [f for f in found if f["metric"] == "vllm:kv_cache_usage_perc"]
    nixl = [f for f in found if f["metric"] in NIXL]
    assert kv and nixl
    spread = "EPP agrees the fleet is uneven"
    assert all(spread in [e["description"] for e in f["evidence"]] for f in kv)
    assert all(spread not in [e["description"] for e in f["evidence"]] for f in nixl)
    other = [f for f in found if f["metric"] != "vllm:kv_cache_usage_perc"]
    assert all(spread not in [e["description"] for e in f["evidence"]] for f in other)


# --------------------------------------------------------------------------- #
# #6b. first_seen_window disagreed with window_ids
# --------------------------------------------------------------------------- #

def test_first_seen_is_the_oldest_window_whatever_its_id_format(config, metrics_doc, state):
    """The stored Nov 13 row has the older id 'w86400-20770' (lower-case w).
    MIN() over the id text picked 'W24-20261114' instead, because upper case
    sorts first. The oldest window is the one with the lowest index."""
    import sqlite3
    responses = base_responses(metrics_doc)
    for i in range(3):
        run_window(metrics_doc, config, state, responses, BASE_TS + i * WINDOW_SECONDS)
    first_idx = BASE_TS // WINDOW_SECONDS
    new_id = pg.window_id_for_index(first_idx, WINDOW_SECONDS)
    old_id = f"w{WINDOW_SECONDS}-{first_idx}"
    conn = sqlite3.connect(str(state))       # foreign keys off: rename by hand
    try:
        for table in ("window_coverage", "scores", "group_stats", "findings"):
            conn.execute(f"UPDATE {table} SET window_id = ? WHERE window_id = ?",
                         (old_id, new_id))
        conn.commit()
    finally:
        conn.close()
    assert old_id > new_id                    # the text order that caused the bug
    doc, _code, _a = run_window(metrics_doc, config, state, responses,
                                BASE_TS + 3 * WINDOW_SECONDS)
    persistent = [f for f in doc["findings"] if f["persistence"]["windows_outlying"] == 4]
    assert persistent
    for f in persistent:
        assert f["persistence"]["window_ids"][0] == old_id
        assert f["persistence"]["first_seen_window"] == old_id
    conn = sqlite3.connect(str(state))
    try:
        stored = {r[0] for r in conn.execute(
            "SELECT first_seen_window FROM findings WHERE window_id = ?",
            (pg.window_id(BASE_TS + 3 * WINDOW_SECONDS, WINDOW_SECONDS),))}
    finally:
        conn.close()
    assert old_id in stored


# --------------------------------------------------------------------------- #
# C7. A pool too small to peer-score says so
# --------------------------------------------------------------------------- #

def _small_pool_run(config, metrics_doc, state, prefill: int, decode: int):
    from detectors.core import scope as core_scope
    from .test_traffic_check import PoolsFake
    cluster = core_scope.cluster_from_dict({
        "cluster_id": "acme", "pools": [{"id": "tiny", "namespace": "tiny-serving"}],
        "epps": [{"name": "tiny-epp-v1", "pool": "tiny", "role": "active"}]})
    pods = ([f"tiny-prefill-{i}" for i in range(prefill)]
            + [f"tiny-decode-{i}" for i in range(decode)])
    fake = PoolsFake(cluster, {"tiny": {"pods": pods}},
                     traffic={("tiny-serving", "tiny-epp-v1"): 100.0},
                     epp_pools={("tiny-serving", "tiny-epp-v1"): "tiny-pool"})
    a = pg.Analyzer(prom=fake, config=config, metrics_doc=metrics_doc, state_path=state,
                    scope=core_scope.pool_scope(cluster, "tiny"), at=BASE_TS, cluster=cluster)
    return a.run()


def test_a_pool_too_small_to_peer_score_says_so(config, metrics_doc, state):
    doc, code = _small_pool_run(config, metrics_doc, state, prefill=3, decode=2)
    assert code == pg.EXIT_OK
    ps = doc["peer_scoring"]
    assert ps["possible"] is False and ps["min_group_n"] == 5
    assert ps["too_small"] == [{"role": "prefill", "servers": 3},
                               {"role": "decode", "servers": 2}]
    assert len(ps["reasons"]) == 2 and all("not 'no outliers'" in r for r in ps["reasons"])
    assert doc["findings"] == [] and doc["groups"] == []
    report = pg.render_report(doc)
    assert "POOL TOO SMALL TO PEER-SCORE" in report
    assert "role prefill has 3 server(s)" in report


def test_one_small_role_is_named_and_the_other_is_scored(config, metrics_doc, state):
    doc, _code = _small_pool_run(config, metrics_doc, state, prefill=2, decode=8)
    ps = doc["peer_scoring"]
    assert ps["possible"] is True
    assert ps["too_small"] == [{"role": "prefill", "servers": 2}]
    assert any(g["group_key"] == "role=decode" for g in doc["groups"])
    assert not any(g["group_key"] == "role=prefill" for g in doc["groups"])


def test_a_big_enough_pool_has_no_reason(config, metrics_doc, state):
    doc, _code, _a = run_window(metrics_doc, config, state, base_responses(metrics_doc),
                                BASE_TS)
    assert doc["peer_scoring"] == {"min_group_n": 5, "possible": True, "too_small": [],
                                   "servers_without_role": 0, "reasons": []}
    assert "POOL TOO SMALL" not in pg.render_report(doc)
