"""Issue #26 on pods-form days: routers with no app label, two per scrape
job, in the pool census (`ascender rules pools`), the bootstrap's pools
step, the router check, and the cluster pick-up's `match:`.

Every name, day and number here is made up (pool-a, router-a, ip-a, ns1);
no test reads real data or a real workspace.

The #26 table: one pool declares four InferencePools, each with its own
router. No router carries an app label; two routers share each scrape job;
each is told apart by its gateway label (declared as `match:`) and by its
pods. epp_mode is active-active.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
import yaml

from ascender import cluster_pickup, routers
from ascender import windows as wr
from ascender.bootstrap import status
from ascender.rules import discover
from detectors.core import replies, scope, timing, traffic
from detectors.core.tests import helpers

DAY = "2026-11-16"
NS = "ns1"
RS = "6fd477d685"
SUFFIXES = ("4njlx", "x2k9q", "m7wpz", "t5vhr")

#: (router, InferencePool, scrape job, requests that day)
ISSUE_26 = (("router-a", "ip-a", "ns1/epp-prefill", 100.0),
            ("router-b", "ip-b", "ns1/epp-prefill", 200.0),
            ("router-a-decode", "ip-a-decode", "ns1/epp-decode", 300.0),
            ("router-b-decode", "ip-b-decode", "ns1/epp-decode", 400.0))
NAMES = sorted(r for r, _ip, _j, _n in ISSUE_26)

CLUSTER_26 = {
    "cluster_id": "c1",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [{"id": "pool-a", "namespace": NS, "model": "m-1", "expected_servers": 8,
               "inference_pool": [ip for _r, ip, _j, _n in ISSUE_26],
               "epp_mode": "active-active"}],
    "epps": [{"name": r, "pool": "pool-a", "role": "active",
              "match": {"label": traffic.GATEWAY_LABEL, "value": r}}
             for r, _ip, _j, _n in ISSUE_26],
}


def pods_of(name, n=1):
    return [f"{name}-{RS}-{s}" for s in SUFFIXES[:n]]


def _vector(rows, moment):
    epoch = timing.RunMoment.of(moment).epoch
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": dict(m), "value": [epoch, str(v)]} for m, v in rows]}}


def write_ws(ws: Path, doc=CLUSTER_26) -> scope.Cluster:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    helpers.write_test_facts(ws)
    return scope.load_cluster(ws / "cluster.yaml")


def bodies(table, moment):
    """The shared questions' replies, by key, for routers given as
    (name, InferencePool, job, requests[, pods]). No row has an app label."""
    per_pod, ready = [], []
    for name, ip, job, req, *rest in table:
        pods = pods_of(name, rest[0] if rest else 1)
        for p in pods:
            per_pod.append(({"namespace": NS, "pod": p, traffic.MODEL_LABEL: "m-1"},
                            req / len(pods)))
            ready.append(({"__name__": "llm_d_epp_ready_endpoints", "namespace": NS, "pod": p,
                           "name": ip, "job": job, traffic.GATEWAY_LABEL: name}, 2))
    total = sum(v for _lab, v in per_pod)
    return {"pods": _vector(per_pod, moment),
            "legacy": _vector([({"namespace": NS}, total)], moment),
            "epp_pools": _vector([], moment),
            "epp_pools_fallback": _vector(ready, moment),
            "servers_by_label": _vector([({"namespace": NS}, 8)], moment)}


def write_day(ws: Path, table, form: str, day: str = DAY) -> Path:
    """snapshots/<day>/ with the shared questions' replies in one form."""
    moment = timing.moment_for_day(day)
    b = bodies(table, moment)
    key = {**{label: k for k, label in traffic.QUESTION_LABELS.items()},
           traffic.POD_TRAFFIC_LABEL: "pods"}
    key[traffic.QUESTION_LABELS["traffic"]] = "legacy"
    snap = ws / "snapshots" / day
    (snap / "replies").mkdir(parents=True, exist_ok=True)
    lines = [replies.Reply(question=q, captured_at=moment, ok=True, http_status=200,
                           body=b[key[q.label]])
             for q in traffic.traffic_questions(moment, form)]
    replies.write_replies(snap / "replies" / "replies.jsonl", lines)
    for name in ("manifest.json", "snapshot.json"):
        (snap / name).write_text(json.dumps({"cluster_id": "c1", "moment": moment,
                                             "snap_id": day}), encoding="utf-8")
    return snap


def pods_check(cluster, table, day: str = DAY) -> dict:
    """The day's traffic check in the pods form, from the same replies."""
    moment = timing.moment_for_day(day)
    b = bodies(table, moment)

    def reply(body):
        return replies.Reply(question=replies.Question(tool="extra", label="", query=""),
                             captured_at=moment, ok=True, http_status=200, body=body)
    return traffic.check_traffic(cluster, reply(b["pods"]),
                                 [reply(b["epp_pools"]), reply(b["epp_pools_fallback"])],
                                 form="pods")


def write_summary(ws: Path, result: dict, day: str = DAY) -> None:
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cluster_checks": {"traffic": result}}), encoding="utf-8")


# --------------------------------------------------------------------------- #
# The pool census and the bootstrap's pools step
# --------------------------------------------------------------------------- #

def test_the_census_lists_each_inference_pool_with_its_own_router(tmp_path):
    ws = tmp_path / "ws"
    cluster = write_ws(ws)
    write_day(ws, ISSUE_26, "pods")
    doc = discover.pool_census(ws, cluster, DAY)
    assert doc["problems"] == [] and doc["epps_with_no_pool"] == []
    got = {p["inference_pool"]: p for p in doc["pools"]}
    assert set(got) == {ip for _r, ip, _j, _n in ISSUE_26}
    for name, ip, _job, req in ISSUE_26:
        p = got[ip]
        assert p["declared_as"] == "pool-a" and p["active_epp"] == name
        assert p["epps"] == [{"name": name, "requests": req, "share_of_pool": 1.0,
                              "role": "active"}]
    assert sum(p["share_of_all_traffic"] for p in doc["pools"]) == pytest.approx(1.0)


def test_the_census_names_routers_as_the_traffic_check_does(tmp_path):
    ws = tmp_path / "ws"
    cluster = write_ws(ws)
    write_day(ws, ISSUE_26, "pods")
    doc = discover.pool_census(ws, cluster, DAY)
    census = {e["name"] for p in doc["pools"] for e in p["epps"]}
    check = {e["name"] for e in pods_check(cluster, ISSUE_26)["cluster"]["epps"]}
    assert census == check == set(NAMES)


def test_the_bootstrap_pools_step_passes_on_a_pods_day(tmp_path):
    ws = tmp_path / "ws"
    cluster = write_ws(ws)
    write_day(ws, ISSUE_26, "pods")
    got = status.check_pools(status.Context(workspace=ws, environ={}, cluster=cluster,
                                            complete_day=DAY))
    assert got.done, got.why


def test_a_legacy_day_reads_as_it_always_did(tmp_path):
    """The same routers on a legacy day: one namespace row with every
    InferencePool, so no pool is placed and the bootstrap step says so."""
    ws = tmp_path / "ws"
    cluster = write_ws(ws)
    write_day(ws, ISSUE_26, "legacy")
    doc = discover.pool_census(ws, cluster, DAY)
    assert doc["pools"] == []
    assert doc["epps_with_no_pool"] == [{
        "namespace": NS, "epp": None, "requests": 1000.0,
        "reports_pools": sorted(ip for _r, ip, _j, _n in ISSUE_26),
        "why": "the EPP reports several pools"}]
    got = status.check_pools(status.Context(workspace=ws, environ={}, cluster=cluster,
                                            complete_day=DAY))
    assert not got.done and "the EPPs report no such pool" in got.why


def _rows(body):
    return traffic.read_rows(replies.Reply(
        question=replies.Question(tool="extra", label="", query=""),
        captured_at=timing.moment_for_day(DAY), ok=True, http_status=200, body=body))


def test_a_pods_traffic_reply_that_cannot_be_read_gives_no_request_counts():
    b = bodies(ISSUE_26, timing.moment_for_day(DAY))
    rows = {"traffic": (None, "reply failed"), "epp_pools": _rows(b["epp_pools"]),
            "epp_pools_fallback": _rows(b["epp_pools_fallback"])}
    traffic_by, pools_by = discover._pods_census_rows(rows)
    # Missing, never 0: no router gets a count, and each still reports its pool.
    assert traffic_by == {}
    assert pools_by == {(NS, name): {ip} for name, ip, _j, _n in ISSUE_26}


# --------------------------------------------------------------------------- #
# The router check
# --------------------------------------------------------------------------- #

def _points(per_hour, hours=range(24), day=DAY):
    """A counter with a point every 30 s in `hours`; per_hour is its
    increase per hour."""
    t0, v, pts = wr.day_start(day), 0.0, []
    for h in hours:
        for k in range(120):
            pts.append((t0 + h * 3600 + k * 30, v))
            v += per_hour / 120
    return pts


def write_series(snap: Path, rows) -> None:
    """series/llm_d_epp_request_total with one series per (pod, points); no
    series has an app label."""
    path = snap / "series" / "llm_d_epp_request_total" / f"0000.{NS}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"namespace": NS, "pod": pod, "job": "ns1/epp-metrics"},
         "values": [[t, str(v)] for t, v in pts]} for pod, pts in rows]}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def test_the_router_check_reads_the_issue_26_pool(tmp_path):
    ws = tmp_path / "ws"
    cluster = write_ws(ws)
    result = pods_check(cluster, ISSUE_26)
    assert result["pools"]["pool-a"]["epp_match"]["label"] == "pod"
    write_summary(ws, result)
    r = routers.pool_day(ws, DAY, "pool-a", NS)
    assert r["class"] == routers.ONE, r["why"]
    assert set(r["groups"]) == {ip for _r, ip, _j, _n in ISSUE_26}
    assert r["epps"] == NAMES


ONE_IP = {"cluster_id": "c1",
          "pools": [{"id": "pool-a", "namespace": NS, "model": "m-1", "expected_servers": 4,
                     "inference_pool": "ip-a"}]}
#: Two routers on one InferencePool; router-v1 has two pods.
TWO_ROUTERS = (("router-v1", "ip-a", "ns1/epp-metrics", 1000.0, 2),
               ("router-v2", "ip-a", "ns1/epp-metrics", 1000.0, 1))


def _two_router_day(tmp_path, series_rows):
    ws = tmp_path / "ws"
    cluster = write_ws(ws, ONE_IP)
    result = pods_check(cluster, TWO_ROUTERS)
    block = result["pools"]["pool-a"]
    assert block["epp_selector"]["form"] == "pods" and block["epps"] == ["router-v1",
                                                                         "router-v2"]
    write_summary(ws, result)
    write_series(ws / "snapshots" / DAY, series_rows)
    return routers.pool_day(ws, DAY, "pool-a", NS, with_timeline=True)


def test_a_takeover_between_unlabelled_routers_is_a_handover(tmp_path):
    v1a, v1b = pods_of("router-v1", 2)
    (v2,) = pods_of("router-v2")
    r = _two_router_day(tmp_path, [(v1a, _points(500.0, range(0, 14))),
                                   (v1b, _points(500.0, range(0, 14))),
                                   (v2, _points(1000.0, range(14, 24)))])
    assert r["class"] == routers.HANDOVER, r["why"]
    assert r["from"] == "router-v1" and r["to"] == "router-v2"
    g = r["groups"]["ip-a"]
    # router-v1's two pods are added together: 500 + 500 in an early hour.
    assert g["requests"][f"{DAY}T00:00:00Z"]["router-v1"] == pytest.approx(1000.0, rel=0.01)


def test_unlabelled_routers_serving_together_all_day_are_together(tmp_path):
    v1a, v1b = pods_of("router-v1", 2)
    (v2,) = pods_of("router-v2")
    r = _two_router_day(tmp_path, [(v1a, _points(300.0)), (v1b, _points(300.0)),
                                   (v2, _points(400.0))])
    assert r["class"] == routers.TOGETHER, r["why"]
    assert r["epps"] == ["router-v1", "router-v2"]
    shares = r["groups"]["ip-a"]["timeline"][f"{DAY}T05:00:00Z"]
    assert shares["router-v1"] == pytest.approx(0.6, rel=0.01)


def test_a_router_whose_pods_have_no_series_is_absent(tmp_path):
    v1a, v1b = pods_of("router-v1", 2)
    r = _two_router_day(tmp_path, [(v1a, _points(500.0)), (v1b, _points(500.0))])
    assert r["groups"]["ip-a"]["absent"] == ["router-v2"]


def test_a_legacy_job_match_is_still_not_known(tmp_path):
    ws = tmp_path / "ws"
    write_ws(ws, ONE_IP)
    write_summary(ws, {"pools": {"pool-a": {
        "status": "ok", "epps": ["epp-metrics"], "mode": "one",
        "epp_match": {"label": "job", "values": ["ns1/epp-metrics"]}}},
        "cluster": {"epps": []}})
    r = routers.pool_day(ws, DAY, "pool-a", NS)
    assert r["class"] == routers.NOT_KNOWN and "told apart by its job" in r["why"]


def test_router_pods_is_only_for_a_pods_selector():
    assert routers.router_pods({"form": "pods", "epp_selector": {"form": "app"},
                                "routers": {"epp-a": {"pods": ["p1"]}}}) is None
    assert routers.router_pods({"epp_match": {"label": "job"}}) is None
    assert routers.router_pods({"form": "pods", "epp_selector": {"form": "pods"},
                                "routers": {"router-v1": {"pods": ["p1", "p2"]}}}) == {
        "router-v1": ["p1", "p2"]}


# --------------------------------------------------------------------------- #
# The cluster pick-up never writes a pod match into cluster.yaml
# --------------------------------------------------------------------------- #

def test_the_pickup_never_writes_a_pod_match(tmp_path):
    cluster = write_ws(tmp_path / "ws", ONE_IP)
    block = pods_check(cluster, TWO_ROUTERS[:1])["pools"]["pool-a"]
    assert block["epp_match"]["label"] == "pod"
    epp = block["epps"][0]
    assert cluster_pickup._match_of(dict(block, top_epp=epp), epp) is None
    # Even one not marked confirmed.
    loose = dict(block, top_epp=epp, epp_match=dict(block["epp_match"], confirmed=False))
    assert cluster_pickup._match_of(loose, epp) is None


def test_the_pickup_still_writes_a_legacy_job_match():
    block = {"top_epp": "epp-metrics",
             "epp_match": {"label": "job", "values": ["ns1/epp-metrics"]}}
    assert cluster_pickup._match_of(block, "epp-metrics") == {"label": "job",
                                                              "value": "ns1/epp-metrics"}


def test_a_labelled_router_seen_only_in_the_std_dev_rows_stays_in_the_census():
    """A spare with no request series and no ready-servers rows shows only in
    the std-dev rows, which never carry a pod: it is kept by its app label,
    with no request count, so its pool does not drop out."""
    moment = timing.moment_for_day(DAY)
    b = bodies(ISSUE_26, moment)
    b["epp_pools"] = _vector([({"namespace": NS, traffic.EPP_LABEL: "epp-spare",
                                "name": "ip-spare"}, 1)], moment)
    rows = {k: _rows(b[src]) for k, src in (("traffic", "pods"), ("epp_pools", "epp_pools"),
                                             ("epp_pools_fallback", "epp_pools_fallback"))}
    traffic_by, pools_by = discover._pods_census_rows(rows)
    assert pools_by[(NS, "epp-spare")] == {"ip-spare"}
    assert (NS, "epp-spare") not in traffic_by
    assert traffic_by[(NS, "router-a")] == 100.0


def test_a_std_dev_row_of_a_router_found_by_its_pods_adds_no_second_row():
    moment = timing.moment_for_day(DAY)
    rows = [({"namespace": NS, "pod": p, traffic.EPP_LABEL: "epp-a",
              traffic.MODEL_LABEL: "m-1"}, 50.0) for p in pods_of("router-v1", 2)]
    std = [({"namespace": NS, traffic.EPP_LABEL: "epp-a", "name": "ip-a"}, 1)]
    got = discover._pods_census_rows({"traffic": _rows(_vector(rows, moment)),
                                      "epp_pools": _rows(_vector(std, moment)),
                                      "epp_pools_fallback": _rows(_vector([], moment))})
    assert got == ({(NS, "epp-a"): 100.0}, {(NS, "epp-a"): {"ip-a"}})
