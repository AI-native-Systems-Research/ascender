"""The router check's timeline and takeovers (ascender/routers.py, steps a-c),
and the shared per-EPP timeline and its class. Made-up days in tmp_path only."""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import routers, windows as wr
import router_fakes as rf

A1, A2, B1 = "epp-a/epp-a-1", "epp-a/epp-a-2", "epp-b/epp-b-1"


@pytest.fixture
def ws(tmp_path):
    rf.write_cluster(tmp_path)
    return tmp_path


def _pool(ws, day=rf.DAY):
    doc, _ran = routers.run(ws, day, redo=True)
    return doc["pools"][rf.POOL]


def test_one_router_all_day_has_no_takeover(ws):
    rf.write_day(ws, rf.DAY, {A1: lambda i: 20.0})
    p = _pool(ws)
    assert p["takeovers"] == []
    g = p["groups"]["all"]
    assert g["routers"] == [A1]
    serving = [r for r in g["timeline"] if r["state"] == routers.SERVING]
    assert len(serving) == 1 and serving[0]["routers"] == [A1]
    assert serving[0]["from"] == "00:00:00" and serving[0]["to"] == "23:59:30"
    assert p["mode"]["inferred"] == "one"
    assert g["end"]["router"] == A1


def test_a_takeover_to_another_epp(ws):
    t = rf.at("09:17")
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, t), (B1, t, rf.STEPS)]))
    p = _pool(ws)
    assert len(p["takeovers"]) == 1
    tk = p["takeovers"][0]
    assert (tk["from"], tk["to"], tk["kind"], tk["at"]) == (A1, B1, "other-epp", "09:17:00")
    assert tk["checks"]["gap"]["result"] == "ok" and tk["checks"]["gap"]["seconds"] == 0
    assert p["mode"]["inferred"] == "failover"
    assert p["groups"]["all"]["end"]["router"] == B1
    # A still reports (its counter stays flat): it waits to take over
    assert [w["router"] for w in p["groups"]["all"]["standby"]["waiting"]] == [A1]


def test_a_takeover_between_pods_of_one_epp(ws):
    t = rf.at("08:00")
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, t), (A2, t, rf.STEPS)]))
    tk = _pool(ws)["takeovers"]
    assert [(x["from"], x["to"], x["kind"]) for x in tk] == [(A1, A2, "other-pod")]


def test_a_takeover_after_a_third_router_served_for_a_moment_is_at_its_first_step(ws):
    # A1 serves, A2 takes over, B1 serves one step alone, then A1 serves
    # again. The second takeover is at A1's first serving step after A2,
    # never at its morning run, before the last takeover.
    t1, t2 = rf.at("00:05"), rf.at("00:50")
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, t1), (A2, t1, t2), (B1, t2, t2 + 1),
                                         (A1, t2 + 1, rf.STEPS)]))
    tk = _pool(ws)["takeovers"]
    assert [(x["from"], x["to"], x["at_step"]) for x in tk] == [(A1, A2, t1),
                                                               (A2, A1, t2 + 1)]
    assert tk[1]["at"] == "00:50:30" and tk[1]["from_last_step"] == t2 - 1


def test_a_new_pod_takeover_after_a_restart(ws):
    t = rf.at("08:00")
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, t), (A2, t, rf.STEPS)]),
                 present={A1: (0, t), A2: (t - 1, rf.STEPS)})
    p = _pool(ws)
    assert [(x["from"], x["to"], x["kind"]) for x in p["takeovers"]] == [(A1, A2, "new-pod")]
    # the old pod is gone: no router waits
    assert p["groups"]["all"]["standby"]["waiting"] == []


def test_a_switch_across_idle_time_has_a_gap_not_known(ws):
    a, b = rf.at("03:00"), rf.at("03:20")
    # night traffic: 0.2 requests a step, so 20 quiet minutes expect 8 (< 10)
    rules = {A1: lambda i: 0.2 if i < a else 0.0,
             B1: lambda i: 0.2 if i >= b else 0.0}
    rf.write_day(ws, rf.DAY, rules)
    p = _pool(ws)
    tk = p["takeovers"][0]
    assert tk["checks"]["gap"]["result"] == routers.NOT_KNOWN
    assert "too little traffic" in tk["checks"]["gap"]["why"]
    states = {r["state"] for r in p["groups"]["all"]["timeline"]}
    assert routers.IDLE in states and routers.NONE not in states
    idle = next(r for r in p["groups"]["all"]["timeline"] if r["state"] == routers.IDLE)
    assert idle["routers"] == [A1]      # the last serving router is carried on
    assert tk["verdict"] != "clean"


def test_a_takeover_at_midnight_is_read_against_the_day_before(ws):
    rf.write_day(ws, rf.DAY_BEFORE, {A1: lambda i: 20.0})
    routers.run(ws, rf.DAY_BEFORE)
    rf.write_day(ws, rf.DAY, {B1: lambda i: 20.0})
    p = _pool(ws)
    assert len(p["takeovers"]) == 1
    tk = p["takeovers"][0]
    assert (tk["from"], tk["to"], tk["at"], tk["midnight"]) == (A1, B1, "00:00:00", True)
    gap = tk["checks"]["gap"]
    assert gap["result"] == "ok" and gap["steps"] == 1     # only the uncounted 23:59:30 step


def test_no_day_before_means_no_midnight_takeover_and_says_so(ws):
    rf.write_day(ws, rf.DAY, {B1: lambda i: 20.0})
    p = _pool(ws)
    assert p["takeovers"] == []
    assert "day before" in p["groups"]["all"]["first_note"]


def test_gaps_in_a_series_are_not_known_never_zero(ws):
    t = rf.at("12:00")
    hole = range(t - 6, t - 2)
    rules = {A1: lambda i: None if i in hole else (20.0 if i < t else 0.0),
             B1: lambda i: 20.0 if i >= t else 0.0}
    rf.write_day(ws, rf.DAY, rules)
    p = _pool(ws)
    tl = p["groups"]["all"]["timeline"]
    nk = [r for r in tl if r["state"] == routers.NOT_KNOWN and r["from"] != "23:59:30"]
    assert nk, tl
    assert not any(r["state"] in (routers.NONE, routers.IDLE) for r in tl)
    # a step in the gap is not known for serving_at, not "nobody served"
    assert routers.serving_at(json.loads(routers.path_for(ws, rf.DAY).read_text()), rf.POOL,
                              nk[0]["from_step"]) is None
    assert routers.serving_at(json.loads(routers.path_for(ws, rf.DAY).read_text()), rf.POOL,
                              10) == [A1]


def test_a_scrape_gap_on_every_router_is_reported(ws):
    hole = range(rf.at("05:00"), rf.at("05:05"))
    rules = {A1: lambda i: None if i in hole else 20.0,
             B1: lambda i: None if i in hole else 0.0}
    rf.write_day(ws, rf.DAY, rules)
    g = _pool(ws)["groups"]["all"]
    assert g["scrape_gaps"] and "not judged" in g["scrape_gaps_note"]


def test_series_with_no_pod_label_are_judged_per_epp(ws):
    t = rf.at("10:00")
    rf.write_day(ws, rf.DAY, rf.serving([("epp-a", 0, t), ("epp-b", t, rf.STEPS)]))
    p = _pool(ws)
    g = p["groups"]["all"]
    assert g["routers"] == ["epp-a", "epp-b"] and "EPP level" in g["note"]
    assert [(x["from"], x["to"], x["kind"]) for x in p["takeovers"]] == [
        ("epp-a", "epp-b", "other-epp")]


def test_retired_epps_are_not_watched(ws):
    rf.write_cluster(ws, epps=[{"name": "epp-a", "pool": rf.POOL, "role": "active"},
                               {"name": "epp-b", "pool": rf.POOL, "role": "retired"}])
    rf.write_verdict(ws, rf.DAY, ["epp-a"], roles={"epp-a": "active", "epp-b": "retired"})
    rf.write_requests(ws, rf.DAY, {A1: lambda i: 20.0, B1: lambda i: 0.0})
    g = _pool(ws)["groups"]["all"]
    assert g["epps"] == ["epp-a"] and g["routers"] == [A1]


def test_no_request_counter_is_not_known(ws):
    rf.write_verdict(ws, rf.DAY, ["epp-a"])
    p = _pool(ws)
    assert p["result"] == routers.NOT_KNOWN
    assert "llm_d_epp_request_total" in p["why"]


def test_same_input_same_output(ws):
    t = rf.at("10:42")
    rf.write_day(ws, rf.DAY, rf.serving([(A1, 0, t), (B1, t, rf.STEPS)]))
    routers.run(ws, rf.DAY, redo=True)
    first = routers.path_for(ws, rf.DAY).read_bytes()
    routers.run(ws, rf.DAY, redo=True)
    assert routers.path_for(ws, rf.DAY).read_bytes() == first
    # kept unless redo or routers.yaml changes
    _doc, ran = routers.run(ws, rf.DAY)
    assert ran is False
    (ws / "routers.yaml").write_text("defaults: {handoff_steps: 2}\n", encoding="utf-8")
    _doc, ran = routers.run(ws, rf.DAY)
    assert ran is True


def test_a_day_with_no_verdict_is_refused(ws):
    with pytest.raises(routers.RouterError):
        routers.run(ws, rf.DAY)


# ---- the shared timeline (item 3 uses it too) ----------------------------- #


def _tl(ws, rules, window="1h"):
    rf.write_day(ws, rf.DAY, rules)
    s = wr.Series(ws / "snapshots" / rf.DAY)
    return routers.timeline(s, rf.DAY, rf.NS, "app_kubernetes_io_name", ["epp-a", "epp-b"],
                            window)


def test_classify_together(ws):
    # timeline and classify are item 3's (tests/test_routers.py covers one,
    # handover and not known); this checks they read item 2's made-up days.
    tl = _tl(ws, {A1: lambda i: 10.0, B1: lambda i: 6.0})
    c = routers.classify(tl)
    assert c["class"] == "together"


# ---- prefill and decode routers; EPPs with no app label --------------------- #


def test_each_inference_pool_is_judged_on_its_own(tmp_path):
    ws = tmp_path
    doc = rf.cluster_doc(epps=[{"name": n, "pool": rf.POOL, "role": "active"}
                               for n in ("epp-p1", "epp-p2", "epp-d")])
    doc["pools"][0]["inference_pool"] = ["ip-p", "ip-d"]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    rf.write_verdict(ws, rf.DAY, ["epp-d", "epp-p1", "epp-p2"],
                     roles={"epp-p1": "active", "epp-p2": "active", "epp-d": "active"})
    path = ws / "snapshots" / rf.DAY / "verdict" / "summary.json"
    s = json.loads(path.read_text())
    s["cluster_checks"]["traffic"]["pools"][rf.POOL]["inference_pool_shares"] = {
        "ip-p": {"shares": {"epp-p1": 0.5, "epp-p2": 0.5}}, "ip-d": {"shares": {"epp-d": 1.0}}}
    path.write_text(json.dumps(s))
    t = rf.at("09:00")
    rf.write_requests(ws, rf.DAY, rf.serving([("epp-p1/p1", 0, t), ("epp-p2/p2", t, rf.STEPS),
                                              ("epp-d/d1", 0, rf.STEPS)]))
    p = _pool(ws)
    assert sorted(p["groups"]) == ["ip-d", "ip-p"]
    assert [(x["group"], x["from"], x["to"]) for x in p["takeovers"]] == [
        ("ip-p", "epp-p1/p1", "epp-p2/p2")]
    # the decode router serving all the while is not "both" with the prefill one
    assert p["checks"]["both_serving"]["result"] == "ok"


def test_an_epp_with_no_app_label_goes_by_its_job(ws):
    rf.write_verdict(ws, rf.DAY, ["job-a"],
                     extra={"epp_match": {"label": "job", "values": ["job-a", "job-b"]}})
    t = rf.at("11:00")
    rows = [rf.counter(rf.DAY, {"namespace": rf.NS, "job": "job-a", "pod": "x1"},
                       lambda i: 20.0 if i < t else 0.0),
            rf.counter(rf.DAY, {"namespace": rf.NS, "job": "job-b", "pod": "y1"},
                       lambda i: 20.0 if i >= t else 0.0)]
    rf.write_series(ws, rf.DAY, rf.REQ, rows)
    p = _pool(ws)
    assert p["label"] == "job"
    assert [(x["from"], x["to"], x["kind"]) for x in p["takeovers"]] == [
        ("job-a/x1", "job-b/y1", "other-epp")]
