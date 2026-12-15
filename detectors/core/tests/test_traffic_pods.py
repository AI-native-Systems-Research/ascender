"""The pods form of the traffic check (router facts, Step 0).

Routers are told apart by their pods, InferencePools are placed by rules
the data can show, and a pool's EPP rules stop only when there is no router
data. Every name, day and number here is made up (pool-a, router-v1, ip-a,
ns1); no test reads real data.

Test names follow the Step 0 design: I1-I3 (identity), P1-P9 (placement;
P2 and P3 give rule d in Step 0), G8 (pairing guard), G9 (stop matrix) and
G10 (the first-day bridge).
"""
from __future__ import annotations

import json

import pytest

from detectors.core import scope, traffic
from detectors.core.replies import Question, Reply, ReplyNotRecorded
from detectors.core.tests.helpers import vector

NS = "ns1"
APP = traffic.EPP_LABEL
#: Pod suffixes and ReplicaSet hashes in Kubernetes' own letters.
SUFFIXES = ("4njlx", "x2k9q", "m7wpz", "t5vhr")
RS_OLD, RS_NEW = "6fd477d685", "7c9d5b8f4c"
DAYS = ("2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17")


def pool(pid="pool-a", ns=NS, **kw):
    out = {"id": pid, "namespace": ns, "model": "m-1", "expected_servers": 4}
    out.update(kw)
    return out


def cluster(*pools, epps=()):
    return scope.cluster_from_dict({"cluster_id": "c1", "pools": list(pools or [pool()]),
                                    "epps": list(epps)})


def pod_of(name, i=0, rs=RS_OLD):
    return f"{name}-{rs}-{SUFFIXES[i]}"


def router(name, ip, requests, *, model="m-1", app=None, ready=4, pods=1, ns=NS, rs=RS_OLD,
           job=None, gateway=None, pod_names=None):
    """(traffic rows, ready rows) for one router: its pods share the
    requests evenly. `requests` None is a value that is not a number."""
    names = list(pod_names) if pod_names else [pod_of(name, i, rs) for i in range(pods)]
    tr, rd = [], []
    for p in names:
        lab = {"namespace": ns, "pod": p}
        if app:
            lab[APP] = app
        if model:
            lab[traffic.MODEL_LABEL] = model
        tr.append((lab, "NaN" if requests is None else requests / len(names)))
        if ip:
            rl = {"__name__": "llm_d_epp_ready_endpoints", "namespace": ns, "pod": p, "name": ip}
            if app:
                rl[APP] = app
            if job:
                rl["job"] = job
            if gateway:
                rl[traffic.GATEWAY_LABEL] = gateway
            rd.append((rl, ready))
    return tr, rd


def check(c, *routers, carry=None, std_dev=(), **kw):
    tr = [row for r in routers for row in r[0]]
    rd = [row for r in routers for row in r[1]]
    return traffic.check_traffic(c, vector(tr), [vector(list(std_dev)), vector(rd)],
                                 form="pods", carry=carry, **kw)


def run_days(c, *days, carry=None):
    """Run several days in a row, each with the carry built from the one
    before. Returns [(result, carry used)]."""
    out = []
    for i, routers in enumerate(days):
        if isinstance(c, (list, tuple)):
            ci = c[i]
        else:
            ci = c
        r = check(ci, *routers, carry=carry)
        out.append((r, carry))
        carry = traffic.carry_of(r, carry, DAYS[i + 1] if i + 1 < len(DAYS) else None,
                                 from_day=DAYS[i])
    return out


def ip_row(result, ip, ns=NS):
    return next(r for r in result["cluster"]["inference_pools"]
                if r["name"] == ip and r["namespace"] == ns)


def findings(result, kind="possible_new_pool"):
    return [f for f in result["cluster"]["findings"] if f["kind"] == kind]


# --- identity -------------------------------------------------------------------------

@pytest.mark.parametrize("pod,want", [
    ("router-v2-6fd477d685-4njlx", ("router-v2", "deployment", "pod_name")),
    ("router-v2-7c9d5b8f4c-x2k9q", ("router-v2", "deployment", "pod_name")),
    ("epp-a-1", ("epp-a", "statefulset", "ordinal")),
    ("zz-epp-v1-0", ("zz-epp-v1", "statefulset", "ordinal")),
    ("lws-0-1", ("lws-0", "statefulset", "ordinal")),
    ("router-v2-4njlx", ("router-v2-4njlx", "pod", "pod_alone")),
    ("my-router-abcd-efghi", ("my-router-abcd-efghi", "pod", "pod_alone")),
    ("router-01", ("router-01", "pod", "pod_alone")),
])
def test_router_identity_uses_the_strict_patterns_in_order(pod, want):
    assert traffic.router_identity(pod) == want


def test_pod_traffic_is_per_pod_and_missing_is_never_zero():
    rows = [({"namespace": NS, "pod": "r-6fd477d685-4njlx", "target_model_name": "m-1"}, 5.0),
            ({"namespace": NS, "pod": "r-6fd477d685-4njlx", "target_model_name": "m-2"}, 3.0),
            ({"namespace": NS, "pod": "r-6fd477d685-x2k9q", "target_model_name": "m-1"}, None),
            ({"namespace": NS, APP: "old-epp"}, 7.0),
            ({"namespace": NS}, 2.0)]
    got = traffic.parse_pod_traffic(rows)
    a = got["pods"][(NS, "r-6fd477d685-4njlx")]
    assert a["traffic"] == 8.0 and a["models"] == {"m-1": 5.0, "m-2": 3.0}
    assert got["pods"][(NS, "r-6fd477d685-x2k9q")]["traffic"] is None
    assert got["apps"][(NS, "old-epp")]["traffic"] == 7.0
    assert got["apps"][(NS, "")]["traffic"] == 2.0


def test_a_router_is_the_sum_of_its_pods_and_nan_makes_it_missing():
    c = cluster(pool(inference_pool="ip-a"))
    tr, rd = router("router-v1", "ip-a", 900.0, pods=3)
    ok = check(c, (tr, rd))
    assert ok["pools"]["pool-a"]["traffic"] == {"router-v1": 900.0}
    tr[1] = (tr[1][0], "NaN")
    bad = check(c, (tr, rd))
    b = bad["pools"]["pool-a"]
    assert b["traffic"] == {"router-v1": None}
    assert b["traffic_complete"] is False and b["status"] == "unknown"
    assert b["epp_rules_stopped"] is False and b["epps"] == ["router-v1"]


def test_ips_come_from_ready_rows_first_then_std_dev_rows_by_app_label():
    c = cluster(pool(inference_pool=["ip-a", "ip-b"]))
    labelled = router("router-l", None, 600.0, app="epp-l")       # no ready rows
    unlabelled = router("router-u", "ip-b", 400.0)
    std_dev = [({"namespace": NS, APP: "epp-l", "name": "ip-a"}, 1),
               ({"namespace": NS, APP: "epp-x", "name": "ip-b"}, 1)]
    r = check(c, labelled, unlabelled, std_dev=std_dev)
    routers = {x["name"]: x for x in r["cluster"]["routers"]}
    assert routers["epp-l"]["inference_pools"] == ["ip-a"]
    assert routers["epp-l"]["ip_source"] == "std_dev_by_app_label"
    assert routers["router-u"]["inference_pools"] == ["ip-b"]
    assert routers["router-u"]["ip_source"] == "ready_endpoints"
    pods = traffic.parse_pod_ips(rows=[(lab, v) for lab, v in unlabelled[1]] + std_dev)
    assert pods["pods"][(NS, pod_of("router-u"))]["ips"] == {"ip-b": 4}
    assert pods["apps"][(NS, "epp-l")] == {"ip-a"}


def test_i1_two_unlabelled_routers_for_prefill_and_decode_are_both_measured():
    c = cluster(pool(inference_pool=["ip-a", "ip-a-decode"]))
    r = check(c, router("epp-prefill", "ip-a", 1000.0, pods=2),
              router("epp-decode", "ip-a-decode", 1000.0, pods=2, rs=RS_NEW))
    b = r["pools"]["pool-a"]
    assert b["epp_rules_stopped"] is False
    assert b["epps"] == ["epp-decode", "epp-prefill"]
    assert b["primary_epps"] == ["epp-decode", "epp-prefill"]
    assert set(b["inference_pool_shares"]) == {"ip-a", "ip-a-decode"}
    assert b["routers"]["epp-prefill"]["name_basis"] == "deployment"
    assert b["epp_match"]["label"] == "pod" and len(b["epp_match"]["values"]) == 4
    assert b["epp_selector"]["form"] == "pods"
    assert b["to_confirm"] == []


def test_i2_one_job_shared_in_turn_by_several_deployments_never_merges_them():
    c = cluster(pool(inference_pool="ip-a"))
    job = "ns1/epp-metrics"
    r = check(c, router("router-v1", "ip-a", 100.0, job=job, gateway="gw-a"),
              router("router-v2", "ip-a", 900.0, job=job, gateway="gw-a", rs=RS_NEW),
              router("router-v3", "ip-a", 0.0, job=job, gateway="gw-a"))
    routers = {x["name"]: x for x in r["cluster"]["routers"]}
    assert set(routers) == {"router-v1", "router-v2", "router-v3"}
    assert all(x["jobs"] == [job] and x["gateways"] == ["gw-a"] for x in routers.values())
    b = r["pools"]["pool-a"]
    assert b["epps"] == ["router-v1", "router-v2"]      # every router with traffic is measured
    assert b["primary_epp"] == "router-v2"


def test_i3_two_replicas_are_one_router_in_mode_one():
    c = cluster(pool(inference_pool="ip-a"), epps=[{"name": "router-v1", "pool": "pool-a",
                                                    "role": "active"}])
    r = check(c, router("router-v1", "ip-a", 1000.0, pods=2))
    b = r["pools"]["pool-a"]
    assert b["mode"] == "one" and b["status"] == "ok"
    assert b["epps"] == ["router-v1"] and b["primary_epp"] == "router-v1"
    assert b["routers"]["router-v1"]["pods"] == [pod_of("router-v1", 0), pod_of("router-v1", 1)]
    assert len(r["cluster"]["routers"]) == 1


# --- display names (C5) ---------------------------------------------------------------

def test_a_labelled_router_keeps_its_app_label_name_and_no_pod_match():
    c = cluster(pool(inference_pool="ip-a"))
    r = check(c, router("router-v1", "ip-a", 1000.0, app="epp-a", pods=2))
    b = r["pools"]["pool-a"]
    assert b["epps"] == ["epp-a"] and b["routers"]["epp-a"]["deployment"] == "router-v1"
    assert b["routers"]["epp-a"]["name_basis"] == "app_label"
    assert b["epp_selector"]["form"] == "app" and "epp_match" not in b


def test_an_app_value_two_routers_carry_gives_deployment_names():
    c = cluster(pool(inference_pool="ip-a"))
    r = check(c, router("router-v1", "ip-a", 100.0, app="epp-a"),
              router("router-v2", "ip-a", 900.0, app="epp-a", rs=RS_NEW))
    b = r["pools"]["pool-a"]
    assert b["epps"] == ["router-v1", "router-v2"]
    assert b["epp_selector"]["form"] == "pods"


def test_an_app_value_that_is_another_routers_deployment_name_is_not_used():
    c = cluster(pool(inference_pool="ip-a"))
    r = check(c, router("router-v1", "ip-a", 100.0, app="router-v2"),
              router("router-v2", "ip-a", 900.0, rs=RS_NEW))
    assert r["pools"]["pool-a"]["epps"] == ["router-v1", "router-v2"]


# --- placement (P1, P4-P9, G8) ----------------------------------------------------------

def test_p1_a_redeploy_with_the_same_served_name_waits_one_day_then_rule_b_then_carried():
    c = cluster(pool())
    d0 = [router("router-v1", "ip-a", 1000.0)]
    seed = traffic.carry_of(
        {"discovery": {"inference_pools": {"ns1/ip-a": "pool-a"},
                       "active_epps": {"pool-a": ["router-v1"]}},
         "cluster": {"epps": [{"namespace": NS, "traffic": 1000.0,
                               "inference_pools": ["ip-a"]}]}},
        None, DAYS[0], from_day="2026-11-13")
    days = run_days(c, d0,
                    [router("router-v1", "ip-a", 400.0),
                     router("router-v2", "ip-a2", 600.0, rs=RS_NEW)],
                    [router("router-v1", "ip-a", 0.0),
                     router("router-v2", "ip-a2", 1000.0, rs=RS_NEW)],
                    [router("router-v2", "ip-a2", 1000.0, rs=RS_NEW)],
                    carry=seed)
    (r0, _), (r1, _), (r2, _), (r3, c3) = days
    assert ip_row(r0, "ip-a")["rule"] == "carried"
    # D: waiting, no item, the pool keeps its router
    assert ip_row(r1, "ip-a2")["rule"] == "waiting"
    b1 = r1["pools"]["pool-a"]
    assert b1["status"] == "ok" and b1["epps"] == ["router-v1"]
    assert b1["waiting_inference_pools"] == ["ip-a2"]
    assert b1["other_inference_pools"] == ["ip-a2"]
    assert findings(r1) == [] and b1["to_confirm"] == []
    # D+1: rule b, adapted, no item
    assert ip_row(r2, "ip-a2")["rule"] == "b"
    b2 = r2["pools"]["pool-a"]
    assert b2["status"] == "adapted" and b2["epps"] == ["router-v2"]
    assert b2["expected_epps"] == ["router-v1"] and b2["expected_from"] == "last_stored_day"
    assert any("by rule b" in line for line in b2["report"])
    assert findings(r2) == [] and b2["provisional"] is False
    # D+2: carried, ok
    assert ip_row(r3, "ip-a2")["rule"] == "carried"
    assert c3["inference_pools"]["ns1/ip-a2"]["rule"] == "b"
    assert r3["pools"]["pool-a"]["status"] == "ok"


def _history(c, *, ready=4):
    """A carry for the day after router-v1 served m-1 on ip-a alone."""
    carry0 = {"day": DAYS[0], "inference_pools": {
        "ns1/ip-a": {"pool": "pool-a", "rule": "b", "placed_on": DAYS[0]}},
        "serving_ips": {"ns1/ip-a": {"pool": "pool-a", "traffic": 1000.0}}}
    r0 = check(c, router("router-v1", "ip-a", 1000.0, ready=ready), carry=carry0)
    assert ip_row(r0, "ip-a")["rule"] == "carried"
    return traffic.carry_of(r0, carry0, DAYS[1])


def test_p4_a_different_served_name_while_the_old_one_serves_is_measured_alone():
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 500.0),
              router("router-v2", "ip-a2", 500.0, model="m-2", rs=RS_NEW), carry=carry)
    row = ip_row(r, "ip-a2")
    assert row["rule"] == "d" and row["candidates"] == []
    b = r["pools"]["pool-a"]
    assert b["provisional"] is False and b["epps"] == ["router-v1"]
    assert [f["inference_pool"] for f in findings(r)] == ["ip-a2"]
    assert any(x["name"] == "router-v2" for x in r["cluster"]["routers"])


def test_p5_a_different_served_name_after_the_old_one_stops_runs_provisionally():
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, model="m-1-from-secret", rs=RS_NEW),
              carry=carry)
    row = ip_row(r, "ip-a2")
    assert row["rule"] == "d" and row["candidates"] == ["pool-a"]
    b = r["pools"]["pool-a"]
    assert b["provisional"] is True and b["provisional_why"]
    assert b["epp_rules_stopped"] is False and b["epps"] == ["router-v2"]
    assert b["routers"]["router-v2"]["provisional"] is True
    (f,) = findings(r)
    assert f["provisional_for"] == ["pool-a"] and f["rule"] == "d"
    # One item only: the routers are not the pool's own, so no change of
    # its routers is judged, and the discovery does not name them.
    assert b["status"] == "ok" and b["changes"] == [] and b["router_changes"] is None
    assert b["expected_epps"] == ["router-v1"]
    assert any("not compared" in line for line in b["report"])
    assert "pool-a" not in r["discovery"]["active_epps"]
    # The next day it stays provisional (never carried) until it is placed.
    nxt = traffic.carry_of(r, carry, DAYS[2])
    assert "ns1/ip-a2" not in nxt["inference_pools"]
    assert nxt["served_models"]["pool-a"]["models"] == ["m-1"]
    assert nxt["main_routers"]["pool-a"] == ["router-v1"]
    assert nxt["serving_routers"].get("pool-a") == carry["serving_routers"].get("pool-a")
    assert nxt["pool_share"].get("pool-a") == carry["pool_share"].get("pool-a")
    r2 = check(c, router("router-v2", "ip-a2", 1000.0, model="m-1-from-secret", rs=RS_NEW),
               carry=nxt)
    assert ip_row(r2, "ip-a2")["rule"] == "d"
    assert r2["pools"]["pool-a"]["provisional"] is True


def test_p5_the_pools_own_router_back_after_a_provisional_day_is_no_change():
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, model="m-9", rs=RS_NEW), carry=carry)
    assert r["pools"]["pool-a"]["provisional"] is True
    back = check(c, router("router-v1", "ip-a", 1000.0),
                 carry=traffic.carry_of(r, carry, DAYS[2]))
    b = back["pools"]["pool-a"]
    assert (b["status"], b["changes"], b["epps"]) == ("ok", [], ["router-v1"])


def test_p6_names_that_differ_by_a_version_suffix_are_not_merged():
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, model="m-1-v2", rs=RS_NEW), carry=carry)
    row = ip_row(r, "ip-a2")
    assert row["rule"] == "d" and row["pool"] is None
    assert "m-1-v2" in row["why"] and "m-1" in row["why"]


@pytest.mark.parametrize("new_name", ["m-1-renamed", "m-2"])
def test_p2_p3_a_served_name_change_or_a_model_swap_is_rule_d_in_step_0(new_name):
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, model=new_name, rs=RS_NEW), carry=carry)
    assert ip_row(r, "ip-a2")["rule"] == "d"
    assert r["pools"]["pool-a"]["provisional"] is True


def test_p7_a_second_deployment_with_no_server_label_waits_then_is_rule_d():
    c = cluster(pool())
    both = [router("router-v1", "ip-a", 800.0),
            router("bench", "ip-bench", 200.0, ready=2, rs=RS_NEW)]
    carry = _history(c)
    results = []
    for i in range(5):
        r = check(c, *both, carry=carry)
        results.append(r)
        carry = traffic.carry_of(r, carry, f"2026-11-{16 + i}", from_day=f"2026-11-{15 + i}")
    r1, *later = results
    assert ip_row(r1, "ip-bench")["rule"] == "waiting" and findings(r1) == []
    # From the next day on it stays rule d: it never waits again, so its
    # one item does not go away and come back.
    for r in later:
        row = ip_row(r, "ip-bench")
        assert row["rule"] == "d" and row["candidates"] == []
        assert [f["inference_pool"] for f in findings(r)] == ["ip-bench"]
        assert r["pools"]["pool-a"]["provisional"] is False
    # Once it carries no traffic it is forgotten; a new start waits again.
    quiet = check(c, router("router-v1", "ip-a", 1000.0), carry=carry)
    carry = traffic.carry_of(quiet, carry, "2026-11-21", from_day="2026-11-20")
    assert "ns1/ip-bench" not in carry["waiting"]
    assert ip_row(check(c, *both, carry=carry), "ip-bench")["rule"] == "waiting"


def test_p8_the_same_with_a_server_label_is_rule_b_on_the_day():
    c = cluster(pool(server_label={"name": "llm_d_ai_guide", "value": "guide-a"}))
    r = check(c, router("router-v1", "ip-a", 800.0),
              router("bench", "ip-bench", 200.0, ready=2, rs=RS_NEW), carry=_history(c))
    row = ip_row(r, "ip-bench")
    assert row["rule"] == "b" and row["pool"] == "pool-a" and row["source"] == "inferred"
    assert findings(r) == []


def _two_pools(extra_a=()):
    return cluster(pool("pool-a", inference_pool=["ip-a", *extra_a]),
                   pool("pool-b", inference_pool="ip-b"))


def _both_served():
    c = _two_pools()
    r0 = check(c, router("router-a", "ip-a", 1000.0), router("router-b", "ip-b", 1000.0))
    return traffic.carry_of(r0, None, DAYS[1], from_day=DAYS[0])


def test_p9_two_pools_that_cannot_be_told_apart_run_provisionally_on_each():
    carry = _both_served()
    today = [router("router-a", "ip-a", 0.0), router("router-b", "ip-b", 0.0),
             router("router-x", "ip-x", 1000.0, rs=RS_NEW)]
    r = check(_two_pools(), *today, carry=carry)
    row = ip_row(r, "ip-x")
    assert row["rule"] == "d" and row["candidates"] == ["pool-a", "pool-b"]
    assert r["pools"]["pool-a"]["provisional"] and r["pools"]["pool-b"]["provisional"]
    assert len(findings(r)) == 1
    for pid in ("pool-a", "pool-b"):
        b = r["pools"][pid]
        assert (b["status"], b["changes"], b["router_changes"]) == ("ok", [], None), pid
    assert r["discovery"]["active_epps"] == {}
    # The next day pool-b's own router is back: no change for pool-b.
    nxt = traffic.carry_of(r, carry, DAYS[2], from_day=DAYS[1])
    assert nxt["main_routers"] == carry["main_routers"]
    back = check(_two_pools(extra_a=("ip-x",)), router("router-x", "ip-x", 1000.0, rs=RS_NEW),
                 router("router-b", "ip-b", 1000.0), carry=nxt)
    assert (back["pools"]["pool-b"]["status"], back["pools"]["pool-b"]["changes"]) == ("ok", [])
    # The owner answers: cluster.yaml names ip-x for pool-a. Rule a.
    again = check(_two_pools(extra_a=("ip-x",)), *today, carry=carry)
    assert ip_row(again, "ip-x")["rule"] == "a"
    assert again["pools"]["pool-a"]["provisional"] is False
    assert again["pools"]["pool-a"]["epps"] == ["router-x"]
    assert again["pools"]["pool-b"]["stop_kind"] == "no_router_traffic"
    assert findings(again) == []


def test_rule_c_takes_over_from_the_one_pool_that_lost_its_inference_pool():
    carry = _both_served()
    r = check(_two_pools(), router("router-a", "ip-a", 0.0), router("router-b", "ip-b", 500.0),
              router("router-x", "ip-x", 1000.0, rs=RS_NEW), carry=carry)
    row = ip_row(r, "ip-x")
    assert (row["rule"], row["pool"]) == ("c", "pool-a")
    assert r["pools"]["pool-a"]["epps"] == ["router-x"]


def test_g8_the_pairing_guard_places_none_when_more_new_than_stopped():
    c = cluster(pool())
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 500.0, ready=2, rs=RS_NEW),
              router("router-v3", "ip-a3", 500.0, ready=2, rs=RS_NEW), carry=_history(c))
    for ip in ("ip-a2", "ip-a3"):
        row = ip_row(r, ip)
        assert row["rule"] == "d" and "cannot tell which replaces which" in row["why"]
    # Two stopped, two new (prefill and decode redeployed): both placed.
    c2 = cluster(pool(expected_servers=8))
    carry0 = {"day": DAYS[0], "inference_pools": {
        "ns1/ip-p": {"pool": "pool-a", "rule": "b"}, "ns1/ip-d": {"pool": "pool-a", "rule": "b"}},
        "serving_ips": {"ns1/ip-p": {"pool": "pool-a", "traffic": 1.0},
                        "ns1/ip-d": {"pool": "pool-a", "traffic": 1.0}}}
    r0 = check(c2, router("p-v1", "ip-p", 1000.0), router("d-v1", "ip-d", 1000.0), carry=carry0)
    carry = traffic.carry_of(r0, carry0, DAYS[1])
    r1 = check(c2, router("p-v1", "ip-p", 0.0), router("d-v1", "ip-d", 0.0),
               router("p-v2", "ip-p2", 1000.0, rs=RS_NEW),
               router("d-v2", "ip-d2", 1000.0, rs=RS_NEW), carry=carry)
    assert {ip_row(r1, ip)["rule"] for ip in ("ip-p2", "ip-d2")} == {"b"}


def test_check_3_refuses_more_ready_servers_than_the_pool_has():
    c = cluster(pool())
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, ready=9, rs=RS_NEW), carry=_history(c))
    row = ip_row(r, "ip-a2")
    assert row["rule"] == "d" and "9 ready > 4" in row["why"]


def test_check_2_falls_back_to_cluster_yamls_model_with_no_measured_name():
    c = cluster(pool(model="m-1"))
    carry = {"day": DAYS[1], "serving_ips": {"ns1/ip-a": {"pool": "pool-a", "traffic": 5.0}},
             "inference_pools": {"ns1/ip-a": {"pool": "pool-a", "rule": "seed"}}}
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, rs=RS_NEW), carry=carry)
    row = ip_row(r, "ip-a2")
    assert row["rule"] == "b" and "as cluster.yaml's model says" in row["why"]


def test_place_inference_pools_is_a_pure_unit():
    c = cluster(pool(inference_pool="ip-a"), pool("pool-z", ns="ns9"))
    facts = {(NS, "ip-a"): {"traffic": 1.0, "ready": 1, "served_models": ["m-1"],
                            "models_complete": True},
             ("ns-other", "ip-q"): {"traffic": 5.0, "ready": 1, "served_models": ["m-1"],
                                    "models_complete": True}}
    got = traffic.place_inference_pools(c, facts, None, day="D")
    assert got[(NS, "ip-a")]["rule"] == "a" and got[(NS, "ip-a")]["confirmed"] is True
    q = got[("ns-other", "ip-q")]
    assert q["rule"] == "d" and q["pool"] is None and q["source"] == "undeclared"
    assert "no declared pool" in q["why"]


# --- stops (G9) -----------------------------------------------------------------------

Q = Question(tool="extra", label=traffic.POD_TRAFFIC_LABEL, query=traffic.POD_TRAFFIC_QUERY)


@pytest.mark.parametrize("bad", [None, traffic.Unavailable("not asked: test"),
                                 ReplyNotRecorded(Q),
                                 Reply(question=Q, captured_at="t", ok=False, error="boom")])
def test_g9_no_traffic_reply_stops_every_pool(bad):
    c = cluster(pool(inference_pool="ip-a"), pool("pool-b", ns="ns2"))
    _tr, rd = router("router-v1", "ip-a", 1.0)
    r = traffic.check_traffic(c, bad, [vector([]), vector(rd)], form="pods")
    for b in r["pools"].values():
        assert b["epp_rules_stopped"] and b["stop_kind"] == "traffic_reply"
        assert b["status"] == "unknown" and b["traffic_complete"] is False


def test_g9_no_which_pool_reply_stops_but_one_of_two_is_enough():
    c = cluster(pool(inference_pool="ip-a"))
    tr, rd = router("router-v1", "ip-a", 1.0)
    none = traffic.check_traffic(c, vector(tr), [None, ReplyNotRecorded(Q)], form="pods")
    assert none["pools"]["pool-a"]["stop_kind"] == "which_pool_reply"
    one = traffic.check_traffic(c, vector(tr), [None, vector(rd)], form="pods")
    assert one["pools"]["pool-a"]["epp_rules_stopped"] is False


def test_g9_no_router_traffic_is_the_third_and_last_stop():
    c = cluster(pool(inference_pool="ip-a"), pool("pool-b", ns="ns2"))
    r = check(c, router("router-v1", "ip-a", 0.0))
    a, b = r["pools"]["pool-a"], r["pools"]["pool-b"]
    assert a["stop_kind"] == b["stop_kind"] == "no_router_traffic"
    assert "router-v1" in a["reasons"][-1]


def test_g9_names_labels_and_roles_never_stop_a_pool():
    """An unlabelled router, a declared active router that reports another
    pool's InferencePool, and a declared router not seen: no setup_error,
    no stop, nothing to confirm."""
    c = cluster(pool("pool-a", inference_pool="ip-a"), pool("pool-b", inference_pool="ip-b"),
                epps=[{"name": "router-b", "pool": "pool-a", "role": "active"},
                      {"name": "gone", "pool": "pool-b", "role": "active"}])
    r = check(c, router("router-a", "ip-a", 700.0),
              router("router-b", "ip-b", 300.0, rs=RS_NEW))
    for b in r["pools"].values():
        assert b["status"] in ("ok", "adapted") and not b["epp_rules_stopped"]
        assert b["to_confirm"] == [] and b["stop_kind"] is None
    assert r["pools"]["pool-b"]["epps"] == ["router-b"]
    assert not findings(r, "declared_epp_reports_other_pool")
    assert {b["stop_kind"] for b in r["pools"].values()} <= set(traffic.STOP_KINDS) | {None}


def test_a_router_with_no_inference_pool_is_measured_alone_with_one_finding():
    c = cluster(pool(inference_pool="ip-a"))
    r = check(c, router("router-v1", "ip-a", 900.0), router("lost", None, 100.0, rs=RS_NEW))
    (f,) = findings(r, "unmapped_epp_with_traffic")
    assert f["epp"] == "lost"
    b = r["pools"]["pool-a"]
    assert b["epps"] == ["router-v1"] and not b["epp_rules_stopped"]


# --- the block shape -------------------------------------------------------------------

LEGACY_KEYS = [
    "schema", "pool_id", "namespace", "status", "epp_rules_stopped", "epps", "expected_epps",
    "expected_from", "declared_active", "min_share", "pool_traffic", "pool_share_of_cluster",
    "previous_pool_share_of_cluster", "top_epp", "top_share", "mode", "primary_epp",
    "primary_epps", "router_changes", "shares", "traffic", "roles",
    "inference_pools", "other_inference_pools", "changes", "to_confirm", "reasons"]
NEW_KEYS = ["form", "stop_kind", "provisional", "provisional_why", "traffic_complete", "routers",
            "epp_pods", "epp_selector", "waiting_inference_pools", "report"]


def test_a_pods_block_keeps_todays_keys_first_in_todays_order():
    c = cluster(pool(inference_pool="ip-a"))
    r = check(c, router("router-v1", "ip-a", 1000.0, app="epp-a"))
    json.dumps(r, allow_nan=False)
    assert list(r["pools"]["pool-a"])[:len(LEGACY_KEYS) + len(NEW_KEYS)] == LEGACY_KEYS + NEW_KEYS
    assert r["form"] == "pods" and r["check"] == traffic.PODS_CHECK
    stopped = traffic.check_traffic(c, None, [None], form="pods")
    assert list(stopped["pools"]["pool-a"]) == LEGACY_KEYS + NEW_KEYS


def test_the_legacy_form_is_the_default_and_an_unknown_form_is_refused():
    c = cluster(pool(inference_pool="ip-a"))
    tr, rd = router("router-v1", "ip-a", 1.0, app="epp-a")
    legacy = traffic.check_traffic(c, vector(tr), [vector(rd)])
    assert "form" not in legacy["pools"]["pool-a"] and "form" not in legacy
    with pytest.raises(ValueError):
        traffic.check_traffic(c, vector(tr), [vector(rd)], form="by-pod")
    assert not hasattr(traffic, "STOP_STATUSES")


# --- the first-day bridge (G10) and the seed ---------------------------------------------

def _legacy_day():
    """The last legacy day: one unlabelled router told apart by its job
    (today's code names it after the job: "epp-metrics")."""
    c = cluster(pool(inference_pool="ip-a"))
    t = vector([({"namespace": NS}, 1000.0)])
    ready = vector([({"namespace": NS, "name": "ip-a", "job": "ns1/epp-metrics",
                      "pod": pod_of("router-v1")}, 4)])
    legacy = traffic.check_traffic(c, t, [ready])
    assert legacy["pools"]["pool-a"]["epps"] == ["epp-metrics"]
    return c, legacy


def test_g10_the_first_pods_day_does_not_report_a_rename_from_the_new_naming():
    c, legacy = _legacy_day()
    seed = traffic.carry_of(legacy, None, DAYS[1], from_day=DAYS[0])
    assert seed["from_form"] == "legacy" and seed["seed"]
    assert seed["inference_pools"]["ns1/ip-a"]["rule"] == "seed"
    assert seed["serving_ips"]["ns1/ip-a"]["traffic"] == 1000.0
    r = check(c, router("router-v1", "ip-a", 1000.0), carry=seed)
    b = r["pools"]["pool-a"]
    assert b["status"] == "ok" and b["changes"] == []
    assert any("not a router name under the new naming" in line for line in b["report"])
    # Not the first day: the same expected name is a real change.
    later = dict(seed, seed=None, from_form="pods")
    b2 = check(c, router("router-v1", "ip-a", 1000.0), carry=later)["pools"]["pool-a"]
    assert b2["status"] == "adapted" and b2["changes"]


def test_the_seed_carries_todays_inferred_placements_over():
    c = cluster(pool())
    legacy = {"discovery": {"schema": traffic.DISCOVERY_SCHEMA,
                            "active_epps": {"pool-a": ["epp-a"]},
                            "inference_pools": {"ns1/ip-a2": "pool-a"}, "pool_share": {}}}
    seed = traffic.carry_of(legacy, None, DAYS[1], from_day=DAYS[0])
    r = check(c, router("router-v2", "ip-a2", 1000.0, app="epp-a"), carry=seed)
    assert ip_row(r, "ip-a2")["rule"] == "carried"
    b = r["pools"]["pool-a"]
    assert b["status"] == "ok" and b["epps"] == ["epp-a"]
    assert any("carried over from the last legacy day" in line for line in b["report"])


# --- the carry ------------------------------------------------------------------------

def test_carry_of_never_carries_a_provisional_placement_and_keeps_older_facts():
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 0.0),
              router("router-v2", "ip-a2", 1000.0, model="m-9", rs=RS_NEW), carry=carry)
    nxt = traffic.carry_of(r, carry, DAYS[2])
    assert nxt["schema"] == traffic.CARRY_SCHEMA and nxt["check"] == traffic.PODS_CHECK
    assert (nxt["day"], nxt["from_day"], nxt["from_form"]) == (DAYS[2], DAYS[1], "pods")
    assert "ns1/ip-a2" not in nxt["inference_pools"]
    assert nxt["serving_ips"]["ns1/ip-a2"]["provisional_for"] == ["pool-a"]
    assert nxt["served_models"]["pool-a"] == carry["served_models"]["pool-a"]
    assert nxt["ready_servers"]["pool-a"] == carry["ready_servers"]["pool-a"]
    json.dumps(nxt, allow_nan=False)


def test_carry_of_is_the_same_whenever_it_is_built():
    c = cluster(pool())
    carry = _history(c)
    r = check(c, router("router-v1", "ip-a", 1000.0), carry=carry)
    assert traffic.carry_of(r, carry, DAYS[2]) == traffic.carry_of(
        json.loads(json.dumps(r)), json.loads(json.dumps(carry)), DAYS[2])


def test_live_runs_chained_by_their_saved_discovery_keep_the_history():
    """A detector run alone saves saved_discovery(); fed back as the next
    run's previous, the history goes on: the seed line once, then waiting,
    then rule d."""
    c = cluster(pool())
    both = (router("router-v1", "ip-a", 800.0),
            router("bench", "ip-bench", 200.0, ready=2, rs=RS_NEW))
    prev = {"discovery": {"inference_pools": {"ns1/ip-a": "pool-a"},
                          "active_epps": {"pool-a": ["router-v1"]}}}       # a legacy day's
    rules, seeds = [], []
    for i in range(4):
        r = check(c, router("router-v1", "ip-a", 1000.0) if i == 0 else both[0],
                  *(() if i == 0 else both[1:]), previous=prev)
        rules.append(ip_row(r, "ip-bench")["rule"] if i else None)
        seeds.append(any("first pods day" in line for line in r["pools"]["pool-a"]["report"]))
        saved = traffic.saved_discovery(r, None, prev, day=DAYS[i])
        assert saved["schema"] == traffic.CARRY_SCHEMA
        prev = {"discovery": saved}
    assert seeds == [True, False, False, False]
    assert rules == [None, "waiting", "d", "d"]
    # A legacy result saves its discovery as before.
    legacy = traffic.check_traffic(c, vector([]), [vector([]), vector([])])
    assert traffic.saved_discovery(legacy) == legacy["discovery"]


def test_day_carry_reads_the_frozen_file(tmp_path):
    assert traffic.day_carry(tmp_path) is None
    doc = {"schema": traffic.CARRY_SCHEMA, "day": DAYS[1]}
    (tmp_path / traffic.CARRY_FILE).write_text(json.dumps(doc), encoding="utf-8")
    assert traffic.day_carry(tmp_path) == doc
    (tmp_path / traffic.CARRY_FILE).write_text('{"schema": "other/1"}', encoding="utf-8")
    with pytest.raises(ValueError):
        traffic.day_carry(tmp_path)


def test_a_carry_given_as_previous_is_used():
    c = cluster(pool())
    carry = _history(c)
    a = check(c, router("router-v2", "ip-a2", 1000.0, rs=RS_NEW), carry=carry)
    b = traffic.check_traffic(c, *_replies(router("router-v2", "ip-a2", 1000.0, rs=RS_NEW)),
                              form="pods", previous=carry)
    assert a == b


def _replies(*routers):
    tr = [row for r in routers for row in r[0]]
    rd = [row for r in routers for row in r[1]]
    return vector(tr), [vector([]), vector(rd)]


def test_a_day_with_no_router_data_keeps_the_older_facts_in_the_carry():
    c = cluster(pool())
    carry = _history(c)
    stopped = traffic.check_traffic(c, None, [None], form="pods", carry=carry)
    nxt = traffic.carry_of(stopped, carry, DAYS[2])
    for key in ("inference_pools", "serving_ips", "waiting", "main_routers", "served_models",
                "ready_servers"):
        assert nxt[key] == carry[key], key


def test_a_role_edit_changes_no_names_pods_status_or_findings():
    """With the last stored day's carry, cluster.yaml's roles are shown
    only: editing one changes nothing the checks use."""
    def run(role):
        c = cluster(pool(), epps=[{"name": "router-v1", "pool": "pool-a", "role": role}])
        return check(c, router("router-v1", "ip-a", 0.0),
                     router("router-v2", "ip-a2", 1000.0, rs=RS_NEW), carry=_history(c))
    a, b = run("active"), run("spare")
    for key in ("epps", "epp_pods", "status", "changes", "epp_selector", "inference_pools"):
        assert a["pools"]["pool-a"][key] == b["pools"]["pool-a"][key], key
    assert a["cluster"]["findings"] == b["cluster"]["findings"]


# --- issue #26: four routers, no app label, two per scrape job --------------------------

#: (router, InferencePool, scrape job): each router is also its gateway's name.
ISSUE_26 = (("router-a", "ip-a", "ns1/epp-prefill"),
            ("router-b", "ip-b", "ns1/epp-prefill"),
            ("router-a-decode", "ip-a-decode", "ns1/epp-decode"),
            ("router-b-decode", "ip-b-decode", "ns1/epp-decode"))


def issue_26_cluster(*, with_match=True):
    """One pool declaring the four InferencePools, active-active, each router
    declared active (told apart by its gateway label when `with_match`)."""
    return cluster(pool(inference_pool=[ip for _r, ip, _j in ISSUE_26], epp_mode="active-active"),
                   epps=[{"name": r, "pool": "pool-a", "role": "active",
                          **({"match": {"label": traffic.GATEWAY_LABEL, "value": r}}
                             if with_match else {})} for r, _ip, _j in ISSUE_26])


def issue_26_routers():
    return [router(r, ip, 100.0 * (i + 1), job=job, gateway=r)
            for i, (r, ip, job) in enumerate(ISSUE_26)]


def test_issue_26_the_pods_form_tells_the_four_routers_apart():
    r = check(issue_26_cluster(), *issue_26_routers())
    b = r["pools"]["pool-a"]
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["epps"] == sorted(name for name, _ip, _j in ISSUE_26)
    for i, (name, ip, job) in enumerate(ISSUE_26):
        assert b["routers"][name]["inference_pools"] == [ip]
        assert b["routers"][name]["traffic"] == 100.0 * (i + 1)
        assert b["routers"][name]["jobs"] == [job]
    rows = {e["name"]: e for e in r["cluster"]["epps"]}
    assert {n: (e["inference_pools"], e["pool"]) for n, e in rows.items()} == {
        name: ([ip], "pool-a") for name, ip, _j in ISSUE_26}


@pytest.mark.parametrize("with_match, status", [(True, "setup_error"), (False, "unknown")])
def test_issue_26_the_legacy_form_stays_as_it_was(with_match, status):
    routers = issue_26_routers()
    total = sum(v for tr, _rd in routers for _lab, v in tr)
    ready = vector([row for _tr, rd in routers for row in rd])
    legacy = traffic.check_traffic(issue_26_cluster(with_match=with_match),
                                   vector([({"namespace": NS}, total)]), [vector([]), ready])
    b = legacy["pools"]["pool-a"]
    assert b["status"] == status and b["epp_rules_stopped"]


def test_day_routers_names_each_router_as_the_check_does():
    routers = issue_26_routers() + [router("router-v1", "ip-z", 5.0, app="epp-z", ns="ns2")]
    tr = [row for t, _rd in routers for row in t]
    rd = [row for _t, r in routers for row in r]
    got = traffic.day_routers(tr, rd)
    assert [(r["namespace"], r["name"]) for r in got] == (
        [(NS, n) for n in sorted(name for name, _ip, _j in ISSUE_26)] + [("ns2", "epp-z")])
    by = {r["name"]: r for r in got}
    assert by["router-a"]["inference_pools"] == ["ip-a"] and by["router-a"]["traffic"] == 100.0
    assert by["router-a"]["name_basis"] == "deployment"
    assert by["router-a"]["pods"] == [pod_of("router-a")]
    assert by["epp-z"]["name_basis"] == "app_label" and by["epp-z"]["deployment"] == "router-v1"
    check_names = {e["name"] for e in check(issue_26_cluster(), *routers)["cluster"]["epps"]}
    assert check_names == set(by)
