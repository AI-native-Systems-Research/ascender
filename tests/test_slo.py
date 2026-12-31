"""The SLO check (ascender/slo.py), on made-up days with a point every 30 s.

Pool pine (its own namespace, EPP pine-epp-v1) carries two tiers: priority
40, 3000 requests an hour, and priority 0, the same.
"""
from __future__ import annotations

import gzip
import json
import math

import pytest
import yaml

import phase3_fakes as fk
from ascender import goals, signals, slo, windows as wr

DAY = "2026-11-14"
INF = math.inf
NS = "pine-serving"
EPP = {"app_kubernetes_io_name": "pine-epp-v1", "namespace": NS}
SERVER = {"namespace": NS, "llm_d_ai_role": "prefill", "pod": "pine-prefill-0"}
DROP = ["llm_d_epp_request_total", "llm_d_epp_request_error_total",
        "vllm_time_to_first_token_seconds_bucket"]

GOALS = [
    {"id": "errors", "what": "Under 0.2% of requests fail.",
     "metric": "llm_d_epp_request_error_total / llm_d_epp_request_total",
     "target": "< 0.2 %", "priority": 1},
    {"id": "ttft-p95", "what": "Server TTFT p95 under 5 s.",
     "metric": "vllm_time_to_first_token_seconds (role prefill)", "target": "< 5 s",
     "priority": 2},
    {"id": "user-ttft-p95", "what": "Users' streaming TTFT p95 under 5 s.",
     "metric": 'llm_d_epp_request_ttft_seconds{streaming="true"} p95', "target": "< 5 s",
     "tiers": {"0": "< 8 s"}, "priority": 3},
    {"id": "prefill-waste", "what": "Idle prefill capacity under 3 pods.",
     "metric": "headroom HL-002-prefill-kv-imbalance effective_pods", "target": "< 3",
     "priority": 4},
]


def _objective(ws, goals_=GOALS, pool_slo=None):
    doc = {"status": "draft", "source": "interview", "pools": {
        "pine": {"priorities": ["reliability", "latency", "cost", "throughput"],
                 "goals": goals_, "constraints": [], "changes_allowed": ["config"],
                 **({"slo": pool_slo} if pool_slo else {})}}}
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


@pytest.fixture
def ws(tmp_path):
    w = fk.write_workspace(tmp_path / "ws", objective=False)
    _objective(w)
    return w


def _dense(day, per_hour, base=0.0):
    """A counter with a point every 30 s; per_hour[h] is its increase in hour h."""
    t0, v, pts = wr.day_start(day), base, []
    for h in range(24):
        inc = per_hour(h) if callable(per_hour) else per_hour
        for k in range(120):
            pts.append((t0 + h * 3600 + k * 30, v))
            v += inc / 120
    return pts


def _write(snap, metric, rows):
    path = snap / "series" / metric / f"0000.{NS}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": lab, "values": [[t, str(v)] for t, v in pts]} for lab, pts in rows]}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def _hist(day, lab, per_hour):
    """per_hour(h) -> {le: cumulative count in hour h}."""
    edges = sorted(per_hour(0))
    return [(dict(lab, le="+Inf" if math.isinf(le) else f"{le:g}"),
             _dense(day, lambda h, le=le: per_hour(h)[le])) for le in edges]


def write_day(ws, day=DAY, *, errors40=lambda h: 3.0, server=None, user40=None,
              user0=None, quiet0=False):
    snap = fk.write_day(ws, day, drop=DROP)
    req0 = (lambda h: 50.0) if quiet0 else (lambda h: 3000.0)
    _write(snap, "llm_d_epp_request_total", [
        (dict(EPP, priority="40", fairness_id="a"), _dense(day, 3000.0)),
        (dict(EPP, priority="0", fairness_id="b"), _dense(day, req0)),
        # another pool's EPP in the same file never counts
        ({"app_kubernetes_io_name": "elm-epp-v1", "namespace": NS, "priority": "40"},
         _dense(day, 9e6))])
    _write(snap, "llm_d_epp_request_error_total", [
        (dict(EPP, priority="40", error_code="X"), _dense(day, errors40))])
    _write(snap, "vllm_time_to_first_token_seconds_bucket", _hist(
        day, SERVER, server or (lambda h: {1.0: 500.0, 5.0: 970.0, INF: 1000.0})))
    rows = _hist(day, dict(EPP, priority="40", streaming="true"),
                 user40 or (lambda h: {4.0: 900.0, 5.0: 960.0, 8.0: 1000.0, INF: 1000.0}))
    rows += _hist(day, dict(EPP, priority="0", streaming="true"),
                  user0 or (lambda h: {4.0: 50.0, 5.0: 100.0, 8.0: 195.0, INF: 200.0}))
    # non-streaming: TTFT is the whole request; the goal's labels leave it out
    rows += _hist(day, dict(EPP, priority="40", streaming="false"),
                  lambda h: {4.0: 0.0, 5.0: 0.0, 8.0: 0.0, INF: 1000.0})
    _write(snap, "llm_d_epp_request_ttft_seconds_bucket", rows)
    for fam, per in (("llm_d_epp_request_input_tokens", 2000.0),
                     ("llm_d_epp_request_output_tokens", 300.0)):
        _write(snap, fam + "_sum", [(dict(EPP, priority="40"), _dense(day, 3000.0 * per))])
        _write(snap, fam + "_count", [(dict(EPP, priority="40"), _dense(day, 3000.0))])
    _write(snap, "vllm_request_queue_time_seconds_bucket", _hist(
        day, SERVER, lambda h: {0.5: 900.0, 2.0: 1000.0, INF: 1000.0}))
    return snap


def _slo(doc, gid):
    return {g["id"]: g for g in doc["pools"]["pine"]["goals"]}[gid]["slo"]


def _check(ws, day=DAY):
    return goals.check_day(ws, day)


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #


def test_a_bad_hour_misses_though_the_day_meets_the_goal(ws):
    # 3% of requests over 5 s every hour (burn 0.6), 15% at 14:00 (burn 3)
    write_day(ws, server=lambda h: {1.0: 500.0, 5.0: 850.0 if h == 14 else 970.0,
                                    INF: 1000.0})
    doc = _check(ws)
    row = {g["id"]: g for g in doc["pools"]["pine"]["goals"]}["ttft-p95"]
    assert row["result"] == "met"                           # the daily p95 is under 5 s
    s = row["slo"]
    assert s["result"] == "missed" and s["per"] == "pool" and list(s["tiers"]) == ["all"]
    t = s["tiers"]["all"]
    assert t["windows_missed"] == 1 and t["worst"]["start"] == "14:00"
    assert t["worst"]["burn"] == pytest.approx(3.0) and t["worst"]["share"] == pytest.approx(0.15)
    assert t["windows"][13]["result"] == "met" and t["windows"][13]["burn"] == pytest.approx(0.6)
    assert t["threshold_exact"] and t["allowed_share"] == 0.05 and t["min_requests"] == 100


def test_errors_are_judged_per_tier(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    s = _slo(_check(ws), "errors")
    assert s["per"] == "tier" and sorted(s["tiers"]) == ["0", "40"]
    t40 = s["tiers"]["40"]
    # 60 of 3000 is 2%: burn 10. 3 of 3000 is 0.1%: burn 0.5
    assert t40["windows_missed"] == 1 and t40["worst"]["start"] == "03:00"
    assert t40["worst"]["burn"] == pytest.approx(10.0)
    assert t40["windows"][4]["burn"] == pytest.approx(0.5)
    # tier 0 has no error series at all: no errors, met
    assert s["tiers"]["0"]["result"] == "met" and s["tiers"]["0"]["day"]["bad"] == 0.0
    assert t40["min_requests"] == 2500          # 5 bad requests at 0.2%


def test_epp_ttft_reads_only_streaming_requests_and_each_tier_its_own_target(ws):
    write_day(ws, user40=lambda h: {4.0: 900.0, 5.0: 800.0 if h == 10 else 960.0,
                                    8.0: 1000.0, INF: 1000.0})
    row = {g["id"]: g for g in _check(ws)["pools"]["pine"]["goals"]}["user-ttft-p95"]
    # every tier together, streaming only: the non-streaming 1000/h are left out
    assert row["result"] in ("met", "missed") and row["facts"]["match"] == {"streaming": "true"}
    assert row["facts"]["observations"] == pytest.approx(24 * 1200 - 1200 / 120, abs=1)
    t40, t0 = row["slo"]["tiers"]["40"], row["slo"]["tiers"]["0"]
    assert t40["windows_missed"] == 1 and t40["worst"]["start"] == "10:00"
    # tier 0: half its requests are over 5 s, but its own target is 8 s (2.5% over)
    assert t0["target"] == "< 8 s" and t0["result"] == "met"
    assert t0["windows"][0]["share"] == pytest.approx(0.025)


def test_a_quiet_window_is_not_known_never_met_or_missed(ws):
    write_day(ws, quiet0=True, errors40=lambda h: 3.0)
    t0 = _slo(_check(ws), "errors")["tiers"]["0"]
    assert t0["result"] == "not known" and t0["windows_too_few"] == 24
    assert "fewer than min_requests (2500)" in t0["windows"][0]["why"]
    # the requests still count toward the budget
    assert t0["day"]["requests"] == pytest.approx(24 * 50 - 50 / 120)


def test_min_requests_set_by_the_owner(ws):
    goals_ = [dict(GOALS[0], min_requests=10)]
    _objective(ws, goals_)
    write_day(ws, quiet0=True)
    assert _slo(_check(ws), "errors")["tiers"]["0"]["result"] == "met"


def test_a_target_between_bucket_edges_is_marked_interpolated(ws):
    _objective(ws, [dict(GOALS[1], target="< 3 s")])
    write_day(ws)
    t = _slo(_check(ws), "ttft-p95")["tiers"]["all"]
    assert t["threshold_exact"] is False and "not a bucket edge" in t["note"]
    # between 1 s (500) and 5 s (970): 3 s is half way, 735 under, 26.5% over
    assert t["windows"][0]["share"] == pytest.approx(0.265)


def test_a_gap_is_not_known_with_why(ws):
    snap = write_day(ws)
    # the server stops reporting from 06:10 to 07:20
    rows = []
    for lab, pts in _hist(DAY, SERVER, lambda h: {1.0: 500.0, 5.0: 970.0, INF: 1000.0}):
        t0 = wr.day_start(DAY)
        rows.append((lab, [p for p in pts if not t0 + 6 * 3600 + 600 < p[0] < t0 + 7 * 3600 + 1200]))
    _write(snap, "vllm_time_to_first_token_seconds_bucket", rows)
    t = _slo(_check(ws), "ttft-p95")["tiers"]["all"]
    assert [t["windows"][i]["result"] for i in (5, 6, 7, 8)] == ["met", "not known",
                                                                 "not known", "met"]
    assert "no point from 06:10 to 07:20" in t["windows"][6]["why"]
    assert t["windows_not_read"] == 2 and t["day"]["windows_not_read"] == 2


def test_goals_the_slo_check_cannot_read_say_why(ws):
    _objective(ws, GOALS + [
        {"id": "big-p95", "what": "x", "metric": "vllm_time_to_first_token_seconds (role prefill)",
         "target": "> 5 s", "priority": 5},
        {"id": "tiered-server-p95", "what": "x",
         "metric": "vllm_time_to_first_token_seconds (role prefill)", "target": "< 5 s",
         "tiers": {"40": "< 4 s"}, "priority": 6},
        {"id": "bad-window-p95", "what": "x",
         "metric": "vllm_time_to_first_token_seconds (role prefill)", "target": "< 5 s",
         "window": "7m", "priority": 7}])
    write_day(ws)
    doc = _check(ws)
    assert "once a day" in _slo(doc, "prefill-waste")["why"]
    assert "upper limits only" in _slo(doc, "big-p95")["tiers"]["all"]["why"]
    assert "only a goal on EPP metrics" in _slo(doc, "tiered-server-p95")["why"]
    assert "must divide the day" in _slo(doc, "bad-window-p95")["why"]


def test_a_stopped_pool_cannot_say_which_epp_so_epp_goals_are_not_known(ws):
    fk.write_day(ws, DAY, drop=DROP, stopped=["pine"])
    s = _slo(_check(ws), "errors")
    assert s["result"] == "not known" and "stopped" in s["why"]


def test_the_pools_slo_settings_are_defaults_for_its_goals(ws):
    _objective(ws, [GOALS[1], dict(GOALS[1], id="half-hours", window="30m")],
               pool_slo={"window": "2h", "budget_days": 3})
    write_day(ws)
    doc = _check(ws)
    a, b = _slo(doc, "ttft-p95"), _slo(doc, "half-hours")
    assert (a["window"], len(a["tiers"]["all"]["windows"]), a["budget_days"]) == ("2h", 12, 3)
    assert (b["window"], len(b["tiers"]["all"]["windows"])) == ("30m", 48)


def test_objective_check_reports_bad_slo_settings(ws):
    from detectors.core import scope
    from ascender import objective
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    g = doc["pools"]["pine"]["goals"]
    g[0]["window"] = "7m"
    g[1]["tiers"] = {"40": "< 4 s"}
    g[2]["budget_days"] = 0
    g[3]["min_requests"] = -1
    errs = objective.validate(doc, scope.load_cluster(ws / "cluster.yaml"))
    text = "\n".join(errs)
    assert "goals[0]: window" in text and "goals[1]: tiers: only a goal on EPP" in text
    assert "goals[2]: budget_days" in text and "goals[3]: min_requests" in text


# --------------------------------------------------------------------------- #
# The error budget
# --------------------------------------------------------------------------- #


def test_the_days_budget_counts_every_window_read(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    t = _slo(_check(ws), "errors")["tiers"]["40"]
    req = 24 * 3000 - 3000 / 120
    bad = 23 * 3 + 60 - 3 / 120
    assert t["day"]["requests"] == pytest.approx(req)
    assert t["day"]["budget_used"] == pytest.approx(bad / (0.002 * req))


def test_a_period_with_a_missing_day_is_not_known(ws):
    write_day(ws)
    p = _slo(_check(ws), "errors")["tiers"]["40"]["period"]
    assert p["result"] == "not known" and len(p["missing"]) == 6
    assert p["from"] == "2026-11-08" and p["to"] == DAY
    assert "6 of 7 days missing" in p["why"]


def test_the_period_reads_earlier_days_from_goals_json_or_their_snapshot(ws):
    _objective(ws, [dict(GOALS[0], budget_days=3), dict(GOALS[1], budget_days=3)])
    for d in ("2026-11-12", "2026-11-13", DAY):
        write_day(ws, d, errors40=lambda h: 10.0)        # 0.33%: over budget each day
    goals.run(ws, "2026-11-12")                          # a goals.json for the 12th only
    p = _slo(_check(ws), "errors")["tiers"]["40"]["period"]
    assert p["result"] == "over" and p["missing"] == []
    assert [x["from"] for x in p["days"]] == ["goals.json", "snapshot", "this day"]
    assert p["budget_used"] == pytest.approx(10 / 3000 / 0.002, rel=1e-3)
    # a new target changes what the server goal counts: the stored day is read again
    _objective(ws, [dict(GOALS[0], budget_days=3), dict(GOALS[1], budget_days=3,
                                                         target="< 1 s")])
    p = _slo(_check(ws), "ttft-p95")["tiers"]["all"]["period"]
    assert [x["from"] for x in p["days"]] == ["snapshot", "snapshot", "this day"]
    assert p["budget_used"] == pytest.approx(0.5 / 0.05, rel=1e-3)


def _dark(ws, d):
    """The request and error counters of day d hold only a point at 00:00
    and one at 23:59:30 (about 7% errors): no window can be read."""
    snap, t0 = ws / "snapshots" / d, wr.day_start(d)
    _write(snap, "llm_d_epp_request_total", [
        (dict(EPP, priority="40", fairness_id="a"), [(t0, 0.0), (t0 + 86370, 72000.0)]),
        (dict(EPP, priority="0", fairness_id="b"), [(t0, 0.0), (t0 + 86370, 72000.0)])])
    _write(snap, "llm_d_epp_request_error_total", [
        (dict(EPP, priority="40", error_code="X"), [(t0, 0.0), (t0 + 86370, 5000.0)])])


@pytest.mark.parametrize("stored", [True, False])
def test_a_day_with_no_window_read_is_missing_from_the_period_not_zero(ws, stored):
    _objective(ws, [dict(GOALS[0], budget_days=3)])
    for d in ("2026-11-12", "2026-11-13", DAY):
        write_day(ws, d)
    _dark(ws, "2026-11-13")
    t13 = _slo(_check(ws, "2026-11-13"), "errors")["tiers"]["40"]
    assert t13["day"]["requests"] is None and t13["day"]["bad"] is None
    assert t13["day"]["windows_not_read"] == 24
    if stored:
        goals.run(ws, "2026-11-13")
    p = _slo(_check(ws), "errors")["tiers"]["40"]["period"]
    assert p["result"] == "not known"
    assert [x["day"] for x in p["missing"]] == ["2026-11-13"]
    assert "no window of that day could be read" in p["missing"][0]["why"]


def test_a_period_with_windows_not_read_says_so(ws):
    _objective(ws, [dict(GOALS[0], budget_days=3)])
    for d in ("2026-11-12", "2026-11-13", DAY):
        write_day(ws, d)
    snap, t0 = ws / "snapshots" / "2026-11-13", wr.day_start("2026-11-13")
    pts = [x for x in _dense("2026-11-13", 3000.0) if not t0 + 3600 <= x[0] < t0 + 3 * 3600]
    err = [x for x in _dense("2026-11-13", 3.0) if not t0 + 3600 <= x[0] < t0 + 3 * 3600]
    _write(snap, "llm_d_epp_request_total", [
        (dict(EPP, priority="40", fairness_id="a"), pts),
        (dict(EPP, priority="0", fairness_id="b"), _dense("2026-11-13", 3000.0))])
    _write(snap, "llm_d_epp_request_error_total", [(dict(EPP, priority="40", error_code="X"),
                                                    err)])
    p = _slo(_check(ws), "errors")["tiers"]["40"]["period"]
    assert p["result"] == "within" and p["windows_not_read"] >= 2
    assert "could not be read" in p["note"]


# --------------------------------------------------------------------------- #
# Context
# --------------------------------------------------------------------------- #


def test_a_missed_window_carries_what_else_that_window_shows(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    t = _slo(_check(ws), "errors")["tiers"]["40"]
    assert list(t["context"]) == ["03:00"]
    c = t["context"]["03:00"]
    assert c["requests_per_s"] == pytest.approx(6000 / 3600, rel=1e-6)
    assert c["tier_mix"] == {"0": 0.5, "40": 0.5}
    assert c["prompt_tokens_mean"] == pytest.approx(2000.0)
    assert c["answer_tokens_mean"] == pytest.approx(300.0)
    # 90% of queue waits under 0.5 s, all under 2 s: p95 half way through 0.5-2 s
    assert c["queue_time_p95_s"] == {"prefill": pytest.approx(1.25)}


def test_queue_time_without_the_role_label_reads_each_role_from_the_pod_name(ws):
    # the cluster's Prometheus does not copy the role label onto the series:
    # the goal check then reads the role from the pod name, and so does this
    snap = write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    for f in (snap / "series" / "vllm_request_queue_time_seconds_bucket").glob("*"):
        f.unlink()
    pod = {"namespace": NS}
    _write(snap, "vllm_request_queue_time_seconds_bucket",
           _hist(DAY, dict(pod, pod="pine-prefill-0"),
                 lambda h: {0.5: 900.0, 2.0: 1000.0, INF: 1000.0})
           + _hist(DAY, dict(pod, pod="pine-decode-0"),
                   lambda h: {0.5: 0.0, 2.0: 0.0, 8.0: 1000.0, INF: 1000.0}))
    c = _slo(_check(ws), "errors")["tiers"]["40"]["context"]["03:00"]
    assert c["queue_time_p95_s"] == {"decode": pytest.approx(7.7),
                                     "prefill": pytest.approx(1.25)}


def test_context_that_cannot_be_read_says_why_and_changes_nothing(ws):
    snap = write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    for d in ("llm_d_epp_request_input_tokens_sum", "vllm_request_queue_time_seconds_bucket"):
        for f in (snap / "series" / d).glob("*"):
            f.unlink()
    t = _slo(_check(ws), "errors")["tiers"]["40"]
    c = t["context"]["03:00"]
    assert "not known" in c["prompt_tokens_mean"] and "not known" in c["queue_time_p95_s"]
    assert t["result"] == "missed"


def _two_windows(ws, first):
    # one pool, the errors goal twice: once with the pool's 1h windows, once
    # with its own 30m windows; `first` is judged first
    hour = dict(GOALS[0])
    half = dict(hour, id="errors-30m", window="30m", min_requests=100)
    _objective(ws, [hour, half] if first == "1h" else [half, hour])


def test_a_30m_goal_after_a_1h_goal_reads_its_own_windows_for_context(ws):
    # The 30m goal misses 20:00 and 20:30, windows 40 and 41 of its day. The
    # 1h goal's context tables have 24 windows; reading them crashed.
    _two_windows(ws, "1h")
    write_day(ws, errors40=lambda h: 60.0 if h == 20 else 3.0)
    doc = _check(ws)
    assert list(_slo(doc, "errors")["tiers"]["40"]["context"]) == ["20:00"]
    c = _slo(doc, "errors-30m")["tiers"]["40"]["context"]
    assert list(c) == ["20:00", "20:30"]
    assert c["20:30"]["requests_per_s"] == pytest.approx(3000 / 1800, rel=1e-6)


def test_a_1h_goal_after_a_30m_goal_reads_its_own_windows_for_context(ws):
    # The 1h goal's 05:00 window is not the 30m goal's window 5 (02:30)
    _two_windows(ws, "30m")
    write_day(ws, errors40=lambda h: 60.0 if h == 5 else 3.0)
    doc = _check(ws)
    assert list(_slo(doc, "errors-30m")["tiers"]["40"]["context"]) == ["05:00", "05:30"]
    c = _slo(doc, "errors")["tiers"]["40"]["context"]["05:00"]
    assert c["requests_per_s"] == pytest.approx(6000 / 3600, rel=1e-6)


@pytest.mark.parametrize("first", ["1h", "30m"])
def test_each_goal_counts_an_earlier_day_in_its_own_windows(ws, first):
    # The 13th has no point from 01:00 to 03:00, read again from its snapshot.
    # The step from 00:59:30 is a gap: 1h windows lose 00:00-03:00 (3
    # windows), 30m windows 00:30-03:00 (5). The goal judged second got the
    # first goal's counts.
    hour = dict(GOALS[0], budget_days=3)
    half = dict(hour, id="errors-30m", window="30m", min_requests=100)
    _objective(ws, [hour, half] if first == "1h" else [half, hour])
    for d in ("2026-11-12", "2026-11-13", DAY):
        write_day(ws, d)
    d = "2026-11-13"
    snap, t0 = ws / "snapshots" / d, wr.day_start(d)

    def hole(pts):
        return [x for x in pts if not t0 + 3600 <= x[0] < t0 + 3 * 3600]
    _write(snap, "llm_d_epp_request_total", [
        (dict(EPP, priority="40", fairness_id="a"), hole(_dense(d, 3000.0))),
        (dict(EPP, priority="0", fairness_id="b"), _dense(d, 3000.0))])
    _write(snap, "llm_d_epp_request_error_total", [
        (dict(EPP, priority="40", error_code="X"), hole(_dense(d, 3.0)))])
    doc = _check(ws)
    full = 24 * 3000 - 3000 / 120          # the day's last step is in no file
    for gid, lost_h, not_read in (("errors", 3.0, 3), ("errors-30m", 2.5, 5)):
        p = _slo(doc, gid)["tiers"]["40"]["period"]
        day13 = next(x for x in p["days"] if x["day"] == d)
        assert day13["from"] == "snapshot"
        assert day13["windows_not_read"] == not_read
        assert day13["requests"] == pytest.approx(full - lost_h * 3000)


# --------------------------------------------------------------------------- #
# Flags
# --------------------------------------------------------------------------- #


def _slo_flags(ws, day=DAY):
    goals.run(ws, day, redo=True)
    return [s for s in signals.build(ws, day)["signals"] if s["source"] == "slo"]


def test_slo_flags_start_watch_only(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    (flag,) = _slo_flags(ws)
    assert flag["key"] == {"source": "slo", "goal": "errors", "tier": "40", "kind": "window",
                           "pool": "pine", "cluster": "madeup"}
    assert flag["watch_only"] and "turned_on: [slo]" in flag["watch_why"]
    assert "1 of 24 1h windows missed for tier 40" in flag["summary"]
    assert not signals.opens_case(flag)


def test_the_owner_turns_slo_flags_on(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text("turned_on: [slo]\n")
    (flag,) = _slo_flags(ws)
    assert not flag["watch_only"] and signals.opens_case(flag)
    # one goal can still be held back by name
    (ws / "rules" / "watch-only.yaml").write_text(
        "turned_on: [slo]\npools:\n  pine:\n  - {source: slo, id: errors, why: noisy}\n")
    (flag,) = _slo_flags(ws)
    assert flag["watch_only"] and flag["watch_why"] == "noisy"


def test_a_small_miss_stays_missed_but_opens_no_window_flag(ws):
    # Hour 3: 9 failed of 3000, over 0.2% (6 allowed), so missed. Together the
    # missed windows went over their limits by 3 requests: 2% of the day's
    # budget (0.2% of about 72000 requests), under the 10% default (#192).
    write_day(ws, errors40=lambda h: 9.0 if h == 3 else 3.0)
    flags = _slo_flags(ws)
    t = _slo(_check(ws), "errors")["tiers"]["40"]
    assert t["result"] == "missed" and t["windows_missed"] == 1
    ol = t["over_limits"]
    assert ol["bad_over"] == pytest.approx(3.0, abs=0.01)
    assert ol["share"] == pytest.approx(3.0 / ol["day_budget"], abs=1e-5)
    assert ol["share"] < 0.1 and ol["needs"] == 0.1 and ol["opens_finding"] is False
    assert flags == []


@pytest.mark.parametrize("where", ["goal", "pool"])
def test_window_overage_is_set_per_goal_or_per_pool(ws, where):
    if where == "goal":
        _objective(ws, [dict(GOALS[0], window_overage=0.01)])
    else:
        _objective(ws, [GOALS[0]], pool_slo={"window_overage": 0.01})
    write_day(ws, errors40=lambda h: 9.0 if h == 3 else 3.0)
    (flag,) = _slo_flags(ws)
    assert flag["key"]["kind"] == "window"
    assert "together 2% of the day's error budget over the limits" in flag["summary"]


def test_a_big_miss_opens_a_window_flag(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    t = _slo(_check(ws), "errors")["tiers"]["40"]
    assert t["over_limits"]["opens_finding"] is True
    assert t["over_limits"]["bad_over"] == pytest.approx(54.0, abs=0.01)


@pytest.mark.parametrize("value", [-0.1, "10%", True, float("nan")])
def test_window_overage_must_be_a_number_0_or_more(value):
    with pytest.raises(slo.SloError, match="window_overage"):
        slo.settings(dict(GOALS[0], window_overage=value), {})


def test_a_goals_file_from_before_over_limits_still_signals():
    doc = {"pools": {"pine": {"goals": [{"id": "errors", "what": "w", "slo": {
        "window": "1h", "tiers": {"40": {"result": "missed", "windows_missed": 1,
                                         "windows": [{}] * 24, "target": "< 0.2 %",
                                         "worst": {"start": "03:00", "share": 0.003,
                                                   "requests": 3000, "burn": 1.5}}}}}]}}}
    from pathlib import Path
    out = signals.slo_signals(doc, ws=Path("/w"), path=Path("/w/g.json"), snap_id=DAY,
                              cluster_id="madeup", pool_id="pine", watch={})
    assert [s["key"]["kind"] for s in out] == ["window"]


def test_an_unknown_source_cannot_be_turned_on(ws):
    write_day(ws)
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text("turned_on: [goal]\n")
    goals.run(ws, DAY)
    with pytest.raises(signals.SignalError, match="turned_on"):
        signals.build(ws, DAY)


def test_over_budget_is_its_own_flag_with_no_hour_in_its_fingerprint(ws):
    _objective(ws, [dict(GOALS[0], budget_days=1)])
    write_day(ws, errors40=lambda h: 10.0)                 # 0.33% all day
    write_day(ws, "2026-11-15", errors40=lambda h: 60.0 if h == 9 else 10.0)
    a = {s["key"]["kind"]: s for s in _slo_flags(ws)}
    b = {s["key"]["kind"]: s for s in _slo_flags(ws, "2026-11-15")}
    assert sorted(a) == sorted(b) == ["budget", "window"]
    assert a["budget"]["fingerprint"] == b["budget"]["fingerprint"]
    assert a["window"]["fingerprint"] == b["window"]["fingerprint"]
    assert "used 167% of its 1-day error budget" in a["budget"]["summary"]


def test_the_grouping_draft_links_an_slo_flag_to_its_goal(ws):
    from ascender.cases import group
    sig = {"source": "slo", "key": {"source": "slo", "goal": "errors", "tier": "40",
                                    "kind": "window"}, "what": "errors 40 window"}
    assert group._auto_label(sig) == "slo-errors-40-window"


# --------------------------------------------------------------------------- #
# Same input, same output
# --------------------------------------------------------------------------- #


def test_the_same_day_gives_the_same_file(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    one = json.dumps(_check(ws), sort_keys=True, allow_nan=False)
    two = json.dumps(_check(ws), sort_keys=True, allow_nan=False)
    assert one == two


def test_the_lines_say_the_windows_and_the_budget(ws):
    write_day(ws, errors40=lambda h: 60.0 if h == 3 else 3.0)
    text = "\n".join(goals.lines(_check(ws)))
    assert "pine errors   slo tier 40: 1 of 24 1h windows missed (worst 03:00 UTC, burn 10.00)" \
        in text
    assert "7-day budget not known" in text
