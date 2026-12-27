"""Phase 3: the goal check, on made-up snapshots with raw data."""
from __future__ import annotations

import json

import pytest
import yaml

import phase3_fakes as fk
import tier_fakes as tf
from ascender import busy, goals
from ascender.snapshot import manifest
from detectors.core import scope


@pytest.fixture
def ws(tmp_path):
    return fk.write_workspace(tmp_path / "ws")


def _goal(doc, pool, gid):
    return {g["id"]: g for g in doc["pools"][pool]["goals"]}[gid]


def test_errors_at_half_a_percent_is_missed_and_low_errors_are_met(ws):
    fk.write_day(ws, "2026-11-14", errors={"oak": (10000.0, 50.0), "elm": (10000.0, 5.0),
                                           "pine": (10000.0, 5.0)})
    doc = goals.check_day(ws, "2026-11-14")
    oak = _goal(doc, "oak", "errors")
    assert oak["result"] == "missed" and oak["value_text"] == "0.500%"
    # The spare EPP (900 errors in 1000) is not the pool's traffic that day.
    assert oak["facts"]["epps"] == ["oak-epp-v2"] and oak["facts"]["denominator"] == 10000
    assert _goal(doc, "elm", "errors")["result"] == "met"


def test_missing_error_counts_are_not_known_never_met(ws):
    fk.write_day(ws, "2026-11-14", drop=["llm_d_epp_request_error_total"])
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "errors")
    assert g["result"] == "not known"
    assert "llm_d_epp_request_error_total" in g["why"]


def test_a_stopped_pool_cannot_say_which_epp_so_its_errors_are_not_known(ws):
    fk.write_day(ws, "2026-11-14", stopped=["pine"])
    doc = goals.check_day(ws, "2026-11-14")
    assert _goal(doc, "pine", "errors")["result"] == "not known"
    assert "stopped" in _goal(doc, "pine", "errors")["why"]
    assert _goal(doc, "oak", "errors")["result"] == "met"


def test_a_histogram_quantile_is_read_from_the_buckets(ws):
    # 100 requests: 50 under 0.5 s, 90 under 1 s, 100 under 2 s. p95 is halfway
    # through the 1-2 s bucket: 1.5 s.
    fk.write_day(ws, "2026-11-14")
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "ttft-p95")
    assert g["result"] == "met" and g["value"] == pytest.approx(1.5)
    assert g["facts"]["observations"] == 100


def test_pools_that_share_a_namespace_are_kept_apart_by_their_server_label(ws):
    fk.write_day(ws, "2026-11-14", ttft={
        "oak": {1.0: 100.0, 10.0: 100.0, float("inf"): 100.0},
        "elm": {1.0: 0.0, 10.0: 100.0, float("inf"): 100.0},
        "pine": {1.0: 100.0, float("inf"): 100.0}})
    doc = goals.check_day(ws, "2026-11-14")
    assert _goal(doc, "oak", "ttft-p95")["result"] == "met"
    assert _goal(doc, "elm", "ttft-p95")["result"] == "missed"


def test_milliseconds_and_percent_targets_convert_the_value(ws):
    fk.write_day(ws, "2026-11-14", tpot={p: {0.02: 60.0, 0.04: 100.0, float("inf"): 100.0}
                                         for p in fk.POOLS})
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    # p50: 50 of 60 in the first bucket (0 to 20 ms): 16.7 ms.
    assert g["unit"] == "ms" and g["value"] == pytest.approx(1000 * 0.02 * 50 / 60)
    assert g["result"] == "met"


def test_a_role_with_no_raw_data_is_not_known(ws):
    fk.write_day(ws, "2026-11-14")      # no TPOT series at all
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    assert g["result"] == "not known" and "no raw data" in g["why"]


_TPOT = {p: {0.02: 60.0, 0.04: 100.0, float("inf"): 100.0} for p in fk.POOLS}


def test_with_no_role_label_the_role_is_read_from_the_pod_name(ws):
    # This cluster's Prometheus does not copy the pod's role label; the pod is
    # oak-decode-0.
    fk.write_day(ws, "2026-11-14", tpot=_TPOT, role_label=False)
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    assert g["result"] == "met" and g["value"] == pytest.approx(1000 * 0.02 * 50 / 60)
    assert g["facts"]["role_from"] == "pod name"


def test_with_no_role_label_and_no_role_in_the_pod_name_it_stays_not_known(ws):
    fk.write_day(ws, "2026-11-14", tpot=_TPOT, role_label=False, pod="{pool}-server-0")
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    assert g["result"] == "not known"
    assert g["why"] == ("no vllm_request_time_per_output_token_seconds_bucket series for "
                        "role decode on this pool's servers")


def test_a_labelled_series_says_nothing_about_where_its_role_came_from(ws):
    fk.write_day(ws, "2026-11-14", tpot=_TPOT)
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    assert g["result"] == "met" and "role_from" not in g["facts"]


def test_headroom_figure_held_back_is_not_known_with_the_tool_reason(ws):
    fk.write_day(ws, "2026-11-14", headroom={"oak": fk.headroom_doc(hl002=5.75),
                                             "elm": fk.headroom_doc(suppressed="saturated")})
    doc = goals.check_day(ws, "2026-11-14")
    assert _goal(doc, "oak", "prefill-waste")["result"] == "missed"
    assert _goal(doc, "oak", "prefill-waste")["value"] == 5.75
    elm = _goal(doc, "elm", "prefill-waste")
    assert elm["result"] == "not known" and "saturated" in elm["why"]
    assert _goal(doc, "pine", "prefill-waste")["result"] == "not known"


def test_a_goal_the_check_cannot_compute_is_not_known_and_says_why(ws):
    import yaml
    obj = yaml.safe_load((ws / "objective.yaml").read_text())
    obj["pools"]["oak"]["goals"].append({"id": "gpu-busy", "what": "GPU use above 60%.",
                                         "metric": "DCGM_FI_DEV_GPU_UTIL busy hours",
                                         "target": "> 60 %", "priority": 9})
    obj["pools"]["oak"]["goals"].append({"id": "e2e", "what": "End to end is quick.",
                                         "metric": "vllm_e2e_request_latency_seconds (role decode)",
                                         "target": "< 5 s", "priority": 10})
    (ws / "objective.yaml").write_text(yaml.safe_dump(obj))
    fk.write_day(ws, "2026-11-14")
    doc = goals.check_day(ws, "2026-11-14")
    ids = [g["id"] for g in doc["pools"]["oak"]["goals"]]
    assert "gpu-busy" in ids and "e2e" in ids          # never skipped quietly
    assert "not a form this check can compute" in _goal(doc, "oak", "gpu-busy")["why"]
    assert "no quantile" in _goal(doc, "oak", "e2e")["why"]


def test_the_same_day_gives_the_same_result_and_the_snapshot_list_follows(ws):
    snap = fk.write_day(ws, "2026-11-14")
    doc, ran = goals.run(ws, "2026-11-14")
    assert ran
    text = goals.path_for(ws, "2026-11-14").read_text()
    again, ran2 = goals.run(ws, "2026-11-14")
    assert not ran2 and again == doc
    assert goals.check_day(ws, "2026-11-14") == json.loads(text)
    assert "checked_at" not in text
    assert manifest.verify(snap) == []          # verdict/goals.json is fingerprinted


def test_no_objective_means_no_goal_is_counted_as_met(tmp_path):
    ws = fk.write_workspace(tmp_path / "ws", objective=False)
    fk.write_day(ws, "2026-11-14")
    doc = goals.check_day(ws, "2026-11-14")
    assert all(p["goals"] == [] and p["why"] == "no objective.yaml" for p in doc["pools"].values())


@pytest.mark.parametrize("text,want", [("< 0.2 %", ("<", 0.2, "%")), (">= 0.95", (">=", 0.95, None)),
                                       ("< 30 ms", ("<", 30.0, "ms"))])
def test_targets_parse(text, want):
    assert goals.parse_target(text) == want


# --------------------------------------------------------------------------- #
# Goals on busy periods (ascender/busy.py): made-up pool oak of tier_fakes
# --------------------------------------------------------------------------- #

SURGE = (10 * 3600, 10 * 3600 + 1800)        # 10:00 to 10:30, saturation 0.9
EDGES = (1.0, 4.0, 8.0)


def _busy_day(ws, *, per_step=20.0, errors_in_surge=0.5):
    """Calm all day (every TTFT under 1 s, saturation 0.2) but a slow
    surge at 10:00-10:30."""
    tf.write_cluster(ws)
    tf.write_verdict(ws, tf.DAY, [tf.EPP])
    tf.write_config(ws, tf.DAY, {tf.EPP: tf.epp_config(on=False)})

    def surge(t):
        return SURGE[0] <= t < SURGE[1]
    tf.write_series(ws, tf.DAY, "llm_d_epp_flow_control_pool_saturation", [
        tf.gauge(tf.DAY, tf.epp_labels(stage="effective", inference_pool="oak-pool"),
                 lambda t: 0.9 if surge(t) else 0.2)])

    def ttft(t):
        if surge(t):
            return {1.0: 0.0, 4.0: 0.0, 8.0: per_step, tf.INF: per_step}
        return {1.0: per_step, 4.0: per_step, 8.0: per_step, tf.INF: per_step}
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_ttft_seconds_bucket",
                    tf.histogram(tf.DAY, tf.epp_labels(priority="40", streaming="true"),
                                 EDGES, ttft))
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_total", [
        tf.counter(tf.DAY, tf.epp_labels(priority="40"), lambda t: per_step)])
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_error_total", [
        tf.counter(tf.DAY, tf.epp_labels(priority="40"),
                   lambda t: per_step * errors_in_surge if surge(t) else 0.0)])
    role = {"namespace": tf.NS, "pod": "oak-decode-0", "llm_d_ai_role": "decode"}
    tf.write_series(ws, tf.DAY, "vllm_e2e_request_latency_seconds_bucket",
                    tf.histogram(tf.DAY, role, EDGES, ttft))
    (ws / "objective.yaml").write_text(yaml.safe_dump({"status": "draft", "pools": {tf.POOL: {
        "goals": [
            {"id": "ttft-p95", "metric": 'llm_d_epp_request_ttft_seconds{streaming="true"} p95',
             "target": "< 4 s", "priority": 1},
            {"id": "errors", "metric": "llm_d_epp_request_error_total / llm_d_epp_request_total",
             "target": "< 2 %", "priority": 2},
            {"id": "e2e-p95", "metric": "vllm_e2e_request_latency_seconds (role decode)",
             "target": "< 4 s", "priority": 3},
            {"id": "waste", "metric": "headroom HL-002 effective_pods", "target": "< 3",
             "priority": 4}]}}}))
    busy.run(ws, tf.DAY)


def test_met_over_the_day_but_missed_in_a_slow_surge(tmp_path):
    ws = tmp_path / "ws"
    _busy_day(ws)
    doc = goals.check_day(ws, tf.DAY)
    assert doc["busy"]["file"] == f"snapshots/{tf.DAY}/verdict/busy.json"
    g = _goal(doc, tf.POOL, "ttft-p95")
    assert g["result"] == "met"
    p = g["sets"]["pressure"]
    assert p["result"] == "missed" and p["windows"] == 1 and p["minutes"] == 31.0
    assert p["requests"] == 62 * 20 and p["value"] > 4.0
    assert p["share_over_target"] == pytest.approx(60 / 62, abs=1e-6)
    assert p["allowed_share"] == 0.05 and p["min_requests"] == 100
    assert p["worst"]["id"] == "pressure-1000"
    assert p["per_window"][0]["result"] == "missed"
    assert "requests_per_s" in p["context"]
    # the same measure and method for the ratio and the vLLM histogram
    e = _goal(doc, tf.POOL, "errors")
    assert e["result"] == "met" and e["sets"]["pressure"]["result"] == "missed"
    assert e["sets"]["pressure"]["share_over_target"] == pytest.approx(60 * 10 / (62 * 20))
    assert _goal(doc, tf.POOL, "e2e-p95")["sets"]["pressure"]["result"] == "missed"
    words = goals.day_and_busy_words(g)
    assert words.startswith("met over the day (")
    assert "missed during busy periods (" in words and "over 31 min in 1 window" in words
    assert "worst 10:00-10:31 UTC" in words
    assert any("busy: met over the day" in line for line in goals.lines(doc))
    # the whole-day result is the same as with no busy windows at all
    busy.path_for(ws, tf.DAY).unlink()
    plain = _goal(goals.check_day(ws, tf.DAY), tf.POOL, "ttft-p95")
    assert "sets" not in plain
    assert {k: v for k, v in g.items() if k != "sets"} == plain


def test_a_headroom_goal_and_too_few_requests_are_not_known(tmp_path):
    ws = tmp_path / "ws"
    _busy_day(ws, per_step=1.0)
    doc = goals.check_day(ws, tf.DAY)
    assert _goal(doc, tf.POOL, "waste")["sets"]["pressure"] == {
        "result": "not known", "why": "a whole-day figure from the headroom tool",
        "windows": 1, "minutes": 31.0}
    p = _goal(doc, tf.POOL, "ttft-p95")["sets"]["pressure"]
    assert p["result"] == "not known" and "62 requests" in p["why"]
    assert "fewer than min_requests (100)" in p["why"]


def test_compute_takes_spans_and_none_is_the_whole_day(tmp_path):
    ws = tmp_path / "ws"
    _busy_day(ws)
    views = goals.pool_views(ws, tf.DAY, scope.load_cluster(ws / "cluster.yaml"))
    series = goals.Series(ws / "snapshots" / tf.DAY)
    m, _ = goals.parse_measure({"metric": "llm_d_epp_request_error_total / "
                                          "llm_d_epp_request_total"})
    t0 = tf.wr.day_start(tf.DAY)
    v, facts = goals._compute(m, views[tf.POOL], series, tf.DAY,
                              spans=[(t0 + SURGE[0], t0 + SURGE[1])])
    assert v == pytest.approx(0.5) and facts["requests"] == 60 * 20
    day, _ = goals._compute(m, views[tf.POOL], series, tf.DAY)
    assert day == pytest.approx(60 * 10 / (2880 * 20), rel=1e-3)


def _alone(tmp_path, *, label: bool):
    """cluster.yaml with one pool, `alpha`, alone in its namespace (made up)."""
    pool = {"id": "alpha", "namespace": "alpha-ns", "inference_pool": "alpha-pool"}
    if label:
        pool["server_label"] = {"name": "app", "value": "alpha"}
    doc = {"cluster_id": "madeup",
           "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
           "pools": [pool], "epps": [{"name": "alpha-epp", "pool": "alpha", "role": "active"}]}
    p = tmp_path / "cluster.yaml"
    p.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return scope.load_cluster(p)


def _views(tmp_path, cluster):
    """The daily check's view and the fast path's so-far view of `alpha`."""
    from ascender.bootstrap import fast
    (tmp_path / "snapshots" / tf.DAY).mkdir(parents=True)
    pool = cluster.pool("alpha")
    return [goals.pool_views(tmp_path, tf.DAY, cluster)["alpha"],
            fast._capture_view(pool, cluster, {})]


ALPHA = {"namespace": "alpha-ns", "pod": "alpha-0", "app": "alpha"}
BETA = {"namespace": "alpha-ns", "pod": "beta-0", "app": "beta"}


def test_a_labelled_pool_alone_in_cluster_yaml_leaves_out_another_pools_servers(tmp_path):
    """The namespace may hold an InferencePool the owner did not pick: its
    servers are not the pool's, even with no other pool declared (#400)."""
    for view in _views(tmp_path, _alone(tmp_path, label=True)):
        assert view.server_label == {"name": "app", "value": "alpha"}
        assert goals._in_pool(ALPHA, view) and not goals._in_pool(BETA, view)


def test_a_pool_with_no_label_alone_in_its_namespace_counts_every_server(tmp_path):
    for view in _views(tmp_path, _alone(tmp_path, label=False)):
        assert view.server_label is None
        assert goals._in_pool(ALPHA, view) and goals._in_pool(BETA, view)
