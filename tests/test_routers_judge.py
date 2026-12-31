"""The router check's judging (ascender/routers.py, steps d-e): one test per
takeover check with a passing and a flagging case, the vLLM cross-check,
flapping, both-serving, the waiting routers, and missing inputs. Made-up
days in tmp_path only."""
from __future__ import annotations

from typing import Optional

import pytest
import yaml

import router_fakes as rf
from ascender import routers

A1, B1 = "epp-a/epp-a-1", "epp-b/epp-b-1"
T = rf.at("10:00")
EDGES = (0.5, 1.0, 2.0, 5.0)
FAST = {0.5: 20.0, 1.0: 20.0, 2.0: 20.0, 5.0: 20.0, rf.INF: 20.0}
SLOW = {0.5: 0.0, 1.0: 0.0, 2.0: 20.0, 5.0: 20.0, rf.INF: 20.0}
NOTHING = {0.5: 0.0, 1.0: 0.0, 2.0: 0.0, 5.0: 0.0, rf.INF: 0.0}


@pytest.fixture
def ws(tmp_path):
    rf.write_cluster(tmp_path, expected_servers=8)
    return tmp_path


def full_day(ws, *, gap: int = 0, err_after: float = 0.1, b_ready: float = 8,
             slow_after: bool = False, dip: Optional[tuple[float, int]] = None,
             vllm: Optional[str] = "fail-open", ready: bool = True, errors: bool = True,
             ttft: bool = True, day: str = rf.DAY) -> None:
    """A serves 20 a step until T; B from T + gap. `dip`: (B's rate, for
    how many steps) right after it starts."""
    start = T + gap

    def b_rate(i: int) -> float:
        if i < start:
            return 0.0
        if dip and i < start + dip[1]:
            return dip[0]
        return 20.0
    rules = {A1: lambda i: 20.0 if i < T else 0.0, B1: b_rate}
    rf.write_day(ws, day, rules)
    if errors:
        def b_err(i: int) -> float:
            if i < start:
                return 0.0
            return err_after if i < start + 20 else 0.1
        rf.write_series(ws, day, rf.ERR, [
            rf.counter(day, rf.labels("epp-a", "epp-a-1"), lambda i: 0.1 if i < T else 0.0),
            rf.counter(day, rf.labels("epp-b", "epp-b-1"), b_err)])
    if ready:
        rf.write_series(ws, day, rf.READY, [
            rf.gauge(day, rf.labels("epp-a", "epp-a-1"), lambda i: 8.0),
            rf.gauge(day, rf.labels("epp-b", "epp-b-1"), lambda i: b_ready)])
    if ttft:
        rows = rf.histogram(day, rf.labels("epp-a", "epp-a-1"), EDGES,
                            lambda i: FAST if i < T else NOTHING)

        def b_hist(i: int):
            if i < start:
                return NOTHING
            if dip and i < start + dip[1]:
                return {k: v * dip[0] / 20.0 for k, v in FAST.items()}
            return SLOW if slow_after and i < start + 40 else FAST
        rows += rf.histogram(day, rf.labels("epp-b", "epp-b-1"), EDGES, b_hist)
        rf.write_series(ws, day, rf.TTFT + "_bucket", rows)
    if vllm:
        def served(i: int) -> float:
            if vllm == "stopped" and T <= i < start:
                return 0.0
            return 20.0
        rf.write_series(ws, day, "vllm:request_success_total", [
            rf.counter(day, {"namespace": rf.NS, "pod": "srv-1"}, served)])


def _pool(ws, day=rf.DAY):
    doc, _ran = routers.run(ws, day, redo=True)
    return doc["pools"][rf.POOL]


def _one(ws):
    p = _pool(ws)
    assert len(p["takeovers"]) == 1, p["takeovers"]
    return p["takeovers"][0]


def test_a_clean_takeover_reads_clean_with_every_check_ok(ws):
    full_day(ws)
    tk = _one(ws)
    assert {k: c["result"] for k, c in tk["checks"].items()} == {
        "gap": "ok", "errors": "ok", "latency": "ok", "ready": "ok", "recovery": "ok"}
    assert tk["verdict"] == "clean"
    assert "no gap" in tk["text"] and "8 of 8 servers ready" in tk["text"]
    assert tk["text"].endswith(": clean")


# ---- gap, and the vLLM cross-check ----------------------------------------- #


def test_gap_flags_a_minute_or_more_with_no_router(ws):
    full_day(ws, gap=6)
    g = _one(ws)["checks"]["gap"]
    assert g["result"] == "flag" and g["none_steps"] == 6 and g["seconds"] == 180
    assert g["servers"]["result"] == "fail-open"


def test_gap_tells_stopped_traffic_from_fail_open(ws):
    full_day(ws, gap=6, vllm="stopped")
    g = _one(ws)["checks"]["gap"]
    assert g["result"] == "flag" and g["servers"]["result"] == "stopped"


def test_gap_without_vllm_counters_is_not_known_which(ws):
    full_day(ws, gap=6, vllm=None)
    g = _one(ws)["checks"]["gap"]
    assert g["result"] == "flag" and g["servers"]["result"] == routers.NOT_KNOWN


def test_the_vllm_cross_check_reads_only_the_server_label_s_servers(ws):
    """A pool alone in cluster.yaml whose namespace also holds another
    InferencePool's servers (issue #351): their requests are not its own."""
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    doc["pools"][0]["server_label"] = {"name": "app", "value": "alpha"}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc))
    full_day(ws, gap=6, vllm=None)
    rf.write_series(ws, rf.DAY, "vllm:request_success_total", [
        rf.counter(rf.DAY, {"namespace": rf.NS, "pod": "srv-1", "app": "alpha"},
                   lambda i: 0.0 if T <= i < T + 6 else 20.0),
        rf.counter(rf.DAY, {"namespace": rf.NS, "pod": "other-1", "app": "beta"},
                   lambda i: 20.0)])
    g = _one(ws)["checks"]["gap"]
    assert g["result"] == "flag" and g["servers"]["result"] == "stopped"


def test_a_short_gap_does_not_flag(ws):
    full_day(ws, gap=1)
    g = _one(ws)["checks"]["gap"]
    assert g["result"] == "ok" and g["seconds"] == 30


# ---- errors ------------------------------------------------------------------ #


def test_errors_flag_when_the_share_doubles_with_enough_errors(ws):
    full_day(ws, err_after=3.0)
    e = _one(ws)["checks"]["errors"]
    assert e["result"] == "flag" and e["errors"] >= 20
    assert e["share"] >= 2 * e["rest_of_day_share"]


def test_errors_like_the_rest_of_the_day_are_ok(ws):
    full_day(ws)
    e = _one(ws)["checks"]["errors"]
    assert e["result"] == "ok" and e["rest_of_day_share"] == pytest.approx(0.005)


def test_errors_use_the_owners_goal_first(ws):
    (ws / "objective.yaml").write_text(yaml.safe_dump({"pools": {rf.POOL: {"goals": [
        {"id": "errors", "what": "few errors", "priority": 1,
         "metric": "llm_d_epp_request_error_total / llm_d_epp_request_total",
         "target": "< 50%"}]}}}), encoding="utf-8")
    full_day(ws, err_after=3.0)
    e = _one(ws)["checks"]["errors"]
    assert e["goal"] == "errors" and e["allowed"] == 0.5 and e["result"] == "ok"


# ---- latency ----------------------------------------------------------------- #


def test_latency_flags_when_ttft_p95_rises_by_half(ws):
    full_day(ws, slow_after=True)
    la = _one(ws)["checks"]["latency"]
    assert la["result"] == "flag" and la["ratio"] >= 1.5
    assert la["requests_before"] >= 100 and la["requests_after"] >= 100


def test_latency_the_same_is_ok(ws):
    full_day(ws)
    la = _one(ws)["checks"]["latency"]
    assert la["result"] == "ok" and la["ratio"] == pytest.approx(1.0)


# ---- ready ------------------------------------------------------------------- #


def test_ready_flags_when_the_new_router_sees_fewer_servers(ws):
    full_day(ws, b_ready=6)
    r = _one(ws)["checks"]["ready"]
    assert r["result"] == "flag" and (r["to_ready"], r["from_ready"]) == (6, 8)


def test_ready_the_same_is_ok(ws):
    full_day(ws)
    assert _one(ws)["checks"]["ready"]["result"] == "ok"


# ---- recovery ---------------------------------------------------------------- #


def test_recovery_flags_when_traffic_is_slow_to_come_back(ws):
    full_day(ws, dip=(10.0, 30))      # half the rate for 15 minutes
    r = _one(ws)["checks"]["recovery"]
    assert r["result"] == "flag" and r["seconds"] >= 15 * 60


def test_recovery_back_within_minutes_is_ok(ws):
    full_day(ws, dip=(10.0, 6))       # 3 minutes
    r = _one(ws)["checks"]["recovery"]
    assert r["result"] == "ok" and 0 < r["seconds"] <= 10 * 60


def test_traffic_that_stays_low_is_not_known_never_a_flag(ws):
    full_day(ws, dip=(5.0, rf.STEPS))
    r = _one(ws)["checks"]["recovery"]
    assert r["result"] == routers.NOT_KNOWN and "stayed low" in r["why"]


# ---- missing inputs ------------------------------------------------------------ #


def test_missing_inputs_give_not_known_not_clean(ws):
    full_day(ws, errors=False, ready=False, ttft=False)
    tk = _one(ws)
    for k in ("errors", "latency", "ready"):
        assert tk["checks"][k]["result"] == routers.NOT_KNOWN, k
    assert "recording group" in tk["checks"]["ready"]["why"]
    assert tk["verdict"] == routers.NOT_KNOWN
    assert set(tk["not_known"]) == {"errors", "latency", "ready"}


def test_a_flag_wins_over_missing_inputs(ws):
    full_day(ws, gap=6, errors=False, ready=False, ttft=False)
    tk = _one(ws)
    assert tk["verdict"] == "rough" and tk["flags"] == ["gap"]


# ---- the day: flapping, both-serving, standby -------------------------------- #


def test_flapping_gives_one_flag_for_many_takeovers(ws):
    s = [rf.at(x) for x in ("09:00", "09:10", "09:20", "09:30")]
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, s[0]), (B1, s[0], s[1]), (A1, s[1], s[2]),
                                         (B1, s[2], s[3]), (A1, s[3], rf.STEPS)]))
    p = _pool(ws)
    assert len(p["takeovers"]) == 4
    assert p["checks"]["flapping"]["result"] == "flag"
    rows = [f for f in routers.fires({"pools": {rf.POOL: p}}) if f["kind"] == "flapping"]
    assert len(rows) == 1


def test_two_takeovers_in_an_hour_do_not_flap(ws):
    s = [rf.at(x) for x in ("09:00", "09:30")]
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, s[0]), (B1, s[0], s[1]), (A1, s[1], rf.STEPS)]))
    assert _pool(ws)["checks"]["flapping"]["result"] == "ok"


def test_both_serving_beyond_a_handoff_flags(ws):
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, T + 10), (B1, T, rf.STEPS)]))
    p = _pool(ws)
    bs = p["checks"]["both_serving"]
    assert bs["result"] == "flag" and bs["longest_steps"] == 10
    assert "suggest" not in bs
    # the takeover's time is still B's first serving step
    tk = p["takeovers"][0]
    assert tk["at"] == "10:00:00" and tk["overlap_steps"] == 10


def test_a_two_step_overlap_is_a_normal_handoff(ws):
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, T + 2), (B1, T, rf.STEPS)]))
    p = _pool(ws)
    assert p["checks"]["both_serving"]["result"] == "ok"
    tk = p["takeovers"][0]
    assert tk["at"] == "10:00:00" and tk["overlap_steps"] == 2
    assert tk["checks"]["gap"]["result"] == "ok"


def test_both_serving_all_day_suggests_active_active(ws):
    rf.write_day(ws, rf.DAY, {A1: lambda i: 10.0, B1: lambda i: 10.0})
    p = _pool(ws)
    bs = p["checks"]["both_serving"]
    assert bs["result"] == "flag" and "active-active" in bs["suggest"]
    assert p["mode"]["inferred"] == "active-active" and p["mode"]["used"] == "failover"


def test_routers_serving_together_three_days_are_judged_as_active_active(ws):
    for day in ("2026-11-12", "2026-11-13", "2026-11-14"):
        rf.write_day(ws, day, {A1: lambda i: 10.0, B1: lambda i: 10.0})
        routers.run(ws, day)
    p = _pool(ws)
    assert p["mode"]["used"] == "active-active" and "both_serving" not in p["checks"]
    assert "active-active" in p["mode"]["note"]


def test_a_day_not_read_does_not_break_the_days_in_a_row(ws):
    # Together on the 11th, 12th and 14th; on the 13th no step of the
    # routers' traffic was read. That day is no evidence either way, so the
    # count goes on over it (issue #192).
    for day in ("2026-11-11", "2026-11-12", "2026-11-13", rf.DAY):
        if day == "2026-11-13":
            rf.write_day(ws, day, {A1: lambda i: None, B1: lambda i: None})
        else:
            rf.write_day(ws, day, {A1: lambda i: 10.0, B1: lambda i: 10.0})
        routers.run(ws, day)
    p = _pool(ws)
    assert routers.read(ws, "2026-11-13")["pools"][rf.POOL]["seen"]["both_share"] is None
    assert p["mode"]["together_days_in_a_row"] == 3
    assert p["mode"]["used"] == "active-active" and "both_serving" not in p["checks"]


def test_a_day_with_one_router_serving_breaks_the_days_in_a_row(ws):
    for day in ("2026-11-11", "2026-11-12", "2026-11-13", rf.DAY):
        rule = (rf.serving([(A1, 0, rf.STEPS)]) if day == "2026-11-13" else
                {A1: lambda i: 10.0, B1: lambda i: 10.0})
        rf.write_day(ws, day, rule)
        routers.run(ws, day)
    p = _pool(ws)
    assert p["mode"]["together_days_in_a_row"] == 1 and p["mode"]["used"] == "failover"


def test_a_declared_active_active_pool_is_not_judged_for_takeovers(ws):
    rf.write_cluster(ws, mode="active-active",
                     epps=[{"name": "epp-a", "pool": rf.POOL, "role": "active"},
                           {"name": "epp-b", "pool": rf.POOL, "role": "active"}])
    rf.write_day(ws, rf.DAY, {A1: lambda i: 10.0, B1: lambda i: 10.0})
    p = _pool(ws)
    assert p["takeovers"] == [] and p["mode"]["used"] == "active-active"
    assert "flapping" not in p["checks"] and p["result"] == "clear"


def test_no_standby_flags_only_when_there_was_one_the_day_before(ws):
    rf.write_day(ws, rf.DAY_BEFORE, {A1: lambda i: 20.0, B1: lambda i: 0.0})
    before = _pool(ws, rf.DAY_BEFORE)
    assert before["standby_count"] == 1
    assert before["checks"]["no_standby"]["result"] == routers.NOT_KNOWN or \
        before["checks"]["no_standby"]["result"] == "ok"
    rf.write_day(ws, rf.DAY, {A1: lambda i: 20.0})
    p = _pool(ws)
    assert p["checks"]["no_standby"]["result"] == "flag"
    assert [f["kind"] for f in routers.fires({"pools": {rf.POOL: p}})] == ["no-standby"]


def test_a_pool_that_never_had_a_standby_does_not_flag(ws):
    rf.write_day(ws, rf.DAY_BEFORE, {A1: lambda i: 20.0})
    _pool(ws, rf.DAY_BEFORE)
    rf.write_day(ws, rf.DAY, {A1: lambda i: 20.0})
    assert _pool(ws)["checks"]["no_standby"]["result"] == "ok"


def test_a_waiting_pod_only_in_the_pod_list_is_reported_not_flagged(ws):
    import json
    rf.write_day(ws, rf.DAY, {A1: lambda i: 20.0})
    folder = ws / "snapshots" / rf.DAY / "cluster-config" / rf.NS
    folder.mkdir(parents=True)
    pods = [{"metadata": {"name": "epp-a-1",
                          "labels": {"app.kubernetes.io/name": "epp-a"}}},
            {"metadata": {"name": "epp-a-2",
                          "labels": {"app.kubernetes.io/name": "epp-a"}}}]
    (folder / "pods.json").write_text(json.dumps({"items": pods}), encoding="utf-8")
    p = _pool(ws)
    sb = p["groups"]["all"]["standby"]
    assert sb["pods_only"] == ["epp-a/epp-a-2"] and "not flagged" in sb["pods_only_note"]
    assert p["standby_count"] == 1
    assert routers.fires({"pools": {rf.POOL: p}}) == []


def test_standby_build_is_compared_with_the_serving_router(ws):
    import json
    t = rf.at("10:42")
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, t), (B1, t, rf.STEPS)]))
    (ws / "snapshots" / rf.DAY / "versions.json").write_text(json.dumps({"epp_info": [
        {"namespace": rf.NS, "pod": "epp-a-1", "commit": "c1", "build_ref": "r1"},
        {"namespace": rf.NS, "pod": "epp-b-1", "commit": "c2", "build_ref": "r1"}]}),
        encoding="utf-8")
    p = _pool(ws)
    w = p["groups"]["all"]["standby"]["waiting"]
    assert w == [{"router": A1, "in_metrics": True, "in_pods": None, "same_build": False}]
    # another build on the new router: a rollout is the likely cause (a hint only)
    assert p["takeovers"][0]["cause"]["result"] == "rollout"


def test_a_day_with_no_build_info_says_cause_not_collected(ws):
    full_day(ws)
    assert _one(ws)["cause"]["result"] == "not collected"


# ---- settings ----------------------------------------------------------------- #


def test_routers_yaml_is_checked(ws):
    (ws / "routers.yaml").write_text("defaults: {handoff_stepz: 2}\n", encoding="utf-8")
    with pytest.raises(routers.RouterError):
        routers.load_config(ws)
    (ws / "routers.yaml").write_text("defaults: {gap: 45s}\n", encoding="utf-8")
    with pytest.raises(routers.RouterError):
        routers.load_config(ws)
    (ws / "routers.yaml").write_text(
        f"defaults: {{gap: 2m}}\npools: {{{rf.POOL}: {{errors_min: 5}}}}\n", encoding="utf-8")
    cfg, digest = routers.load_config(ws)
    s = routers.pool_settings(cfg, rf.POOL)
    assert s["gap"] == "2m" and s["errors_min"] == 5 and digest


def test_a_longer_gap_setting_lets_a_three_minute_gap_pass(ws):
    (ws / "routers.yaml").write_text("defaults: {gap: 5m}\n", encoding="utf-8")
    full_day(ws, gap=6)
    assert _one(ws)["checks"]["gap"]["result"] == "ok"
