import copy
import json

import pytest

from detectors.core import scope, traffic
from detectors.core.replies import Question, Reply, ReplyNotRecorded
from detectors.core.tests import helpers
from detectors.core.tests.helpers import multi_pools, multi_traffic, pools_body, traffic_body

SHARED, GAMMA, DELTA = "shared-serving", "gamma-serving", "delta-serving"


def run(cluster=None, t=None, p=None, **kw):
    return traffic.check_traffic(cluster or helpers.multi(),
                                 multi_traffic() if t is None else t,
                                 multi_pools() if p is None else p, **kw)


# --- today's case: one pool -----------------------------------------------------------

# One invented day: the active EPP takes all the pool's traffic; two other
# namespaces have some, one has none. The pool's share of the cluster is
# 1,000,000 / 1,060,000 = 0.943.
ONE_DAY = {("main-serving", "main-epp-v1"): 0.0, ("main-serving", "main-epp-v2"): 0.0,
           ("main-serving", "main-epp-v3"): 0.0,
           ("main-serving", "main-epp-v4"): 1000000.0,
           ("other-a-serving", None): 0.0, ("other-b-serving", None): 20000.0,
           ("other-c-serving", None): 40000.0}
ONE_DAY_POOLS = {**{(ns, app): "main-prod" for (ns, app) in ONE_DAY if ns == "main-serving"},
               ("other-a-serving", None): "other-a-router", ("other-b-serving", None): "other-b-router",
               ("other-c-serving", None): "other-c-agg"}


def test_one_pool_today_is_ok_and_uses_todays_sum():
    r = traffic.check_traffic(helpers.single(), traffic_body(ONE_DAY), pools_body(ONE_DAY_POOLS))
    b = r["pools"]["main"]
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["epps"] == ["main-epp-v4"] and b["top_epp"] == "main-epp-v4"
    pool_sum = sum(v for (ns, _), v in ONE_DAY.items() if ns == "main-serving")
    assert b["top_share"] == ONE_DAY[("main-serving", "main-epp-v4")] / pool_sum == 1.0
    assert b["pool_traffic"] == pool_sum
    # Within the pool, not cluster-wide: the cluster-wide share is near the line.
    assert 0.9 < b["pool_share_of_cluster"] < 0.97
    assert b["changes"] == [] and b["to_confirm"] == []
    assert b["inference_pools"] == [{"name": "main-prod", "source": "inferred", "confirmed": False}]
    assert set(b["shares"]) == {f"main-epp-v{n}" for n in (1, 2, 3, 4)}
    assert b["roles"]["main-epp-v3"] == "spare"


def test_one_pool_today_reports_other_namespaces_as_possible_new_pools():
    r = traffic.check_traffic(helpers.single(), traffic_body(ONE_DAY), pools_body(ONE_DAY_POOLS))
    found = [(f["kind"], f["namespace"], f["inference_pool"]) for f in r["cluster"]["findings"]]
    assert found == [("possible_new_pool", "other-b-serving", "other-b-router"),
                     ("possible_new_pool", "other-c-serving", "other-c-agg")]
    assert "other-a-serving" not in json.dumps(r["cluster"]["findings"])   # no traffic, not reported
    assert r["cluster"]["findings"][0]["epps"] == ["other-b-serving/other-b-router"]


def test_the_shared_test_cluster_today():
    c = helpers.shared()
    pool = c.pools[0]
    names = [e.name for e in c.epps]
    active = c.active_epps(pool.id)[0].name
    t = {(pool.namespace, n): (1000000.0 if n == active else 0.0) for n in names}
    t[("made-up-serving", None)] = 40000.0
    p = {(pool.namespace, n): pool.server_label.value for n in names}
    p[("made-up-serving", None)] = "made-up-agg"
    r = traffic.check_traffic(c, traffic_body(t), pools_body(p))
    b = r["pools"][pool.id]
    assert (b["status"], b["epps"], b["top_share"]) == ("ok", [active], 1.0)
    assert [f["kind"] for f in r["cluster"]["findings"]] == ["possible_new_pool"]


def test_older_per_namespace_query_with_default_namespace():
    rows = helpers.vector([({"app_kubernetes_io_name": "main-epp-v4"}, 95.0),
                           ({"app_kubernetes_io_name": "main-epp-v3"}, 5.0)])
    p = pools_body({("main-serving", "main-epp-v4"): "main-prod", ("main-serving", "main-epp-v3"): "main-prod"})
    b = traffic.check_traffic(helpers.single(), rows, p, default_namespace="main-serving")["pools"]["main"]
    assert b["status"] == "ok" and b["top_share"] == 0.95


def test_the_90_percent_line():
    p = pools_body({("main-serving", "main-epp-v4"): "main-prod", ("main-serving", "main-epp-v3"): "main-prod"})
    at = traffic.check_traffic(helpers.single(), traffic_body({("main-serving", "main-epp-v4"): 90.0,
                                                              ("main-serving", "main-epp-v3"): 10.0}), p)
    assert at["pools"]["main"]["status"] == "ok"
    below = traffic.check_traffic(helpers.single(), traffic_body({("main-serving", "main-epp-v4"): 89.0,
                                                                 ("main-serving", "main-epp-v3"): 11.0}), p)
    assert below["pools"]["main"]["status"] == "mixed"
    strict = traffic.check_traffic(helpers.single(), traffic_body({("main-serving", "main-epp-v4"): 93.0,
                                                                  ("main-serving", "main-epp-v3"): 7.0}),
                                   p, min_share=0.95)
    assert strict["pools"]["main"]["status"] == "mixed" and strict["pools"]["main"]["min_share"] == 0.95


# --- three pools ----------------------------------------------------------------------

def test_three_pools_baseline():
    r = run()
    for pid, epp in (("alpha", "alpha-epp-v2"), ("beta", "beta-epp-v7"), ("gamma", "gamma-epp-v1")):
        b = r["pools"][pid]
        assert (b["status"], b["epps"], b["epp_rules_stopped"]) == ("ok", [epp], False), pid
        assert b["top_share"] == 1.0
    assert r["pools"]["alpha"]["namespace"] == SHARED
    # beta's EPP traffic never counts for alpha, though they share a namespace
    assert r["pools"]["alpha"]["pool_traffic"] == 9000.0 and r["pools"]["beta"]["pool_traffic"] == 3000.0
    assert set(r["pools"]["alpha"]["shares"]) == {"alpha-epp-v1", "alpha-epp-v2"}
    assert r["cluster"]["total_traffic"] == 9000 + 3000 + 500 + 700
    kinds = [(f["kind"], f.get("inference_pool")) for f in r["cluster"]["findings"]]
    assert kinds == [("possible_new_pool", "delta-pool")]
    assert "not watched" in r["cluster"]["findings"][0]["message"]
    assert "delta" not in json.dumps(r["pools"])


def test_rollout_to_a_new_epp_version_adapts_and_reports():
    t = multi_traffic({(SHARED, "alpha-epp-v2"): 100.0, (SHARED, "alpha-epp-v3"): 9900.0})
    p = multi_pools({(SHARED, "alpha-epp-v3"): "alpha-prod"})
    r = run(t=t, p=p)
    a = r["pools"]["alpha"]
    assert a["status"] == "adapted" and not a["epp_rules_stopped"]
    # Every EPP with traffic is measured; the 90% rule names the main one.
    assert a["epps"] == ["alpha-epp-v2", "alpha-epp-v3"] and a["top_share"] == 0.99
    assert a["primary_epp"] == "alpha-epp-v3" and a["primary_epps"] == ["alpha-epp-v3"]
    assert "also measured: alpha-epp-v2 (1.0%)" in a["reasons"]
    assert a["changes"] == ["active EPP changed from alpha-epp-v2 to alpha-epp-v3"]
    assert any("Confirm it in cluster.yaml" in x for x in a["to_confirm"])
    assert any("alpha-epp-v3 is not in cluster.yaml" in x for x in a["to_confirm"])
    assert a["roles"]["alpha-epp-v3"] == "undeclared"
    s = scope.pool_scope(helpers.multi(), "alpha", traffic=a)
    assert s.values["EPP_SELECTOR"] == 'app_kubernetes_io_name=~"alpha-epp-v2|alpha-epp-v3"'
    assert s.primary_epp == "alpha-epp-v3"
    # The next run expects the main router, not the 1% one.
    assert r["discovery"]["active_epps"]["alpha"] == ["alpha-epp-v3"]
    base = run()
    for pid in ("beta", "gamma"):                         # other pools untouched, apart from
        got = {k: v for k, v in r["pools"][pid].items()    # their share of ALL traffic (context)
               if k != "pool_share_of_cluster"}
        want = {k: v for k, v in base["pools"][pid].items() if k != "pool_share_of_cluster"}
        assert got == want


def test_spare_epp_taking_the_traffic_adapts():
    r = run(t=multi_traffic({(SHARED, "alpha-epp-v1"): 9500.0, (SHARED, "alpha-epp-v2"): 500.0}))
    a = r["pools"]["alpha"]
    assert (a["status"], a["epps"]) == ("adapted", ["alpha-epp-v1", "alpha-epp-v2"])
    assert a["primary_epp"] == "alpha-epp-v1"
    assert a["roles"]["alpha-epp-v1"] == "spare"


def test_mixed_uses_every_epp_with_traffic():
    t = multi_traffic({(SHARED, "alpha-epp-v2"): 5000.0, (SHARED, "alpha-epp-v3"): 4000.0,
                       (SHARED, "alpha-epp-v1"): 0.0})
    r = run(t=t, p=multi_pools({(SHARED, "alpha-epp-v3"): "alpha-prod"}))
    a = r["pools"]["alpha"]
    assert a["status"] == "mixed" and not a["epp_rules_stopped"]
    assert a["epps"] == ["alpha-epp-v2", "alpha-epp-v3"]
    assert a["changes"] == ["EPPs in use changed from alpha-epp-v2 to alpha-epp-v2 + alpha-epp-v3"]
    assert "split across" in a["reasons"][0]
    s = scope.pool_scope(helpers.multi(), "alpha", traffic=a)
    assert s.values["EPP_SELECTOR"] == 'app_kubernetes_io_name=~"alpha-epp-v2|alpha-epp-v3"'


def test_no_traffic_for_a_pool_stops_only_that_pool():
    r = run(t=multi_traffic({(SHARED, "alpha-epp-v2"): 0.0}))
    a = r["pools"]["alpha"]
    assert a["status"] == "unknown" and a["epp_rules_stopped"] and a["epps"] == []
    assert "no EPP of pool alpha carried traffic" in a["reasons"][0]
    assert traffic.stopped_pools(r) == ["alpha"]
    assert r["pools"]["beta"]["status"] == "ok" and r["pools"]["gamma"]["status"] == "ok"
    with pytest.raises(scope.VariableUnavailable, match="stopped"):
        scope.substitute("x{$EPP_SELECTOR}", scope.pool_scope(helpers.multi(), "alpha", traffic=a))


def test_pool_with_no_epp_seen_at_all():
    r = run(t=multi_traffic(drop=[(GAMMA, "gamma-epp-v1"), (GAMMA, "gamma-epp-v0")]),
            p=pools_body({(SHARED, "alpha-epp-v2"): "alpha-prod", (SHARED, "beta-epp-v7"): "beta-prod"}))
    g = r["pools"]["gamma"]
    assert g["status"] == "unknown" and g["pool_traffic"] is None and g["shares"] == {}
    assert "EPPs: none seen" in g["reasons"][0]


@pytest.mark.parametrize("missing,why", [
    (None, "not asked"),
    (traffic.Unavailable("token expired"), "token expired"),
    (ReplyNotRecorded(Question(tool="extra", label="t", query="q")), "reply not recorded"),
    (Reply(question=Question(tool="extra", label="t", query="q"), captured_at="t", ok=False,
           error="HTTP 503: busy"), "HTTP 503"),
    ({"status": "success", "data": {"resultType": "matrix", "result": []}}, "not an instant-vector"),
])
def test_traffic_unavailable_means_unknown_for_every_pool(missing, why):
    r = traffic.check_traffic(helpers.multi(), missing, multi_pools())
    for b in r["pools"].values():
        assert b["status"] == "unknown" and b["epp_rules_stopped"]
        assert why in b["reasons"][0]
    assert why in r["cluster"]["inputs"]["traffic"]
    assert r["cluster"]["total_traffic"] is None


def test_pool_mapping_unavailable_means_unknown_for_every_pool():
    r = traffic.check_traffic(helpers.multi(), multi_traffic(), traffic.Unavailable("forbidden"))
    assert {b["status"] for b in r["pools"].values()} == {"unknown"}
    assert "which pool each EPP reports is not available (forbidden)" in r["pools"]["gamma"]["reasons"][0]


def test_a_fallback_mapping_reply_is_enough():
    failed = Reply(question=Question(tool="extra", label="x", query="q"), captured_at="t", ok=False,
                   error="HTTP 500")
    r = traffic.check_traffic(helpers.multi(), multi_traffic(), [failed, multi_pools()])
    assert r["pools"]["alpha"]["status"] == "ok" and r["cluster"]["inputs"]["epp_pools"] == "ok"


def test_empty_traffic_reply_is_unknown_not_zero():
    r = traffic.check_traffic(helpers.multi(), helpers.vector([]), multi_pools())
    assert {b["status"] for b in r["pools"].values()} == {"unknown"}
    assert r["cluster"]["total_traffic"] == 0.0


def test_unmapped_epp_with_traffic_in_a_shared_namespace():
    t = multi_traffic({(SHARED, "mystery-epp"): 800.0})
    p = multi_pools({(SHARED, "mystery-epp"): None})
    r = run(t=t, p=p)
    for pid in ("alpha", "beta"):
        b = r["pools"][pid]
        assert b["status"] == "unknown" and "mystery-epp" in b["reasons"][0]
    assert r["pools"]["gamma"]["status"] == "ok"
    assert [f["kind"] for f in r["cluster"]["findings"]][:1] == ["unmapped_epp_with_traffic"]


def test_unmapped_epp_without_traffic_is_harmless():
    r = run(t=multi_traffic({(SHARED, "mystery-epp"): 0.0}), p=multi_pools({(SHARED, "mystery-epp"): None}))
    assert r["pools"]["alpha"]["status"] == "ok"


def test_declared_epp_that_reports_no_pool_falls_back_to_cluster_yaml():
    p = multi_pools({(GAMMA, "gamma-epp-v1"): None, (GAMMA, "gamma-epp-v0"): None})
    r = run(p=p)
    g = r["pools"]["gamma"]
    assert g["status"] == "ok" and g["epps"] == ["gamma-epp-v1"]
    row = [e for e in r["cluster"]["epps"] if e["name"] == "gamma-epp-v1"][0]
    assert row["pool_source"] == "cluster.yaml" and row["inference_pools"] == []


def test_setup_error_active_epp_reports_another_declared_pool():
    c = scope.cluster_from_dict({**copy.deepcopy(helpers.MULTI), "pools": [
        {**helpers.MULTI["pools"][0]}, {**helpers.MULTI["pools"][1], "inference_pool": "beta-prod"},
        {**helpers.MULTI["pools"][2]}]})
    p = multi_pools({(SHARED, "alpha-epp-v2"): "beta-prod", (SHARED, "alpha-epp-v1"): "beta-prod"})
    r = run(cluster=c, p=p)
    a = r["pools"]["alpha"]
    assert a["status"] == "setup_error" and a["epp_rules_stopped"]
    assert "reports InferencePool beta-prod, which belongs to pool beta" in a["reasons"][0]
    # The replies say alpha-epp-v2 routes for beta, so beta counts it: beta's
    # traffic is split between it (75%) and beta-epp-v7 (25%).
    b = r["pools"]["beta"]
    assert b["status"] == "mixed" and b["epps"] == ["alpha-epp-v2", "beta-epp-v7"]
    assert r["pools"]["gamma"]["status"] == "ok"
    assert b["inference_pools"] == [{"name": "beta-prod", "source": "cluster.yaml", "confirmed": True}]


def test_setup_error_when_two_pools_claim_one_inferencepool():
    p = multi_pools({(SHARED, "alpha-epp-v2"): "beta-prod"})
    r = run(p=p)
    for pid in ("alpha", "beta"):
        assert r["pools"][pid]["status"] == "setup_error"
    assert any("cannot tell which pool it is" in x for x in r["pools"]["beta"]["reasons"])
    assert r["pools"]["gamma"]["status"] == "ok"
    ip = [x for x in r["cluster"]["inference_pools"] if x["name"] == "beta-prod"][0]
    assert ip["source"] == "conflict" and ip["claimed_by"] == ["alpha", "beta"]


def test_setup_error_active_epp_reports_an_undeclared_pool():
    doc = copy.deepcopy(helpers.MULTI)
    doc["pools"][2]["inference_pool"] = "gamma-pool"
    r = run(cluster=scope.cluster_from_dict(doc), p=multi_pools({(GAMMA, "gamma-epp-v1"): "gamma-new"}))
    g = r["pools"]["gamma"]
    assert g["status"] == "setup_error" and "no declared pool" in g["reasons"][0]


def test_spare_reporting_another_pool_is_a_finding_not_a_stop():
    doc = copy.deepcopy(helpers.MULTI)
    doc["pools"][1]["inference_pool"] = "beta-prod"
    r = run(cluster=scope.cluster_from_dict(doc), p=multi_pools({(SHARED, "alpha-epp-v1"): "beta-prod"}))
    assert r["pools"]["alpha"]["status"] == "ok"
    kinds = [f["kind"] for f in r["cluster"]["findings"]]
    assert "declared_epp_reports_other_pool" in kinds


def test_explicit_inference_pool_is_confirmed():
    doc = copy.deepcopy(helpers.MULTI)
    doc["pools"][0]["inference_pool"] = "alpha-prod"
    a = run(cluster=scope.cluster_from_dict(doc))["pools"]["alpha"]
    assert a["inference_pools"] == [{"name": "alpha-prod", "source": "cluster.yaml", "confirmed": True}]


def test_epp_without_app_name_carrying_a_pools_traffic_stops_it():
    t = traffic_body({(GAMMA, None): 900.0, (GAMMA, "gamma-epp-v1"): 10.0})
    p = pools_body({(GAMMA, None): "gamma-pool", (GAMMA, "gamma-epp-v1"): "gamma-pool"})
    g = traffic.check_traffic(helpers.multi(), t, p)["pools"]["gamma"]
    assert g["status"] == "unknown" and "no app_kubernetes_io_name label" in g["reasons"][0]
    assert "gamma-serving/gamma-pool" in g["shares"]


def test_nan_traffic_is_missing_not_zero():
    t = multi_traffic({(SHARED, "alpha-epp-v1"): float("nan")})
    a = run(t=t)["pools"]["alpha"]
    assert a["traffic"]["alpha-epp-v1"] is None and a["shares"]["alpha-epp-v1"] is None
    assert a["status"] == "ok"


# --- the previous run --------------------------------------------------------------

def test_previous_run_carries_an_adaptation_forward():
    t = multi_traffic({(SHARED, "alpha-epp-v2"): 0.0, (SHARED, "alpha-epp-v3"): 9000.0})
    p = multi_pools({(SHARED, "alpha-epp-v3"): "alpha-prod"})
    day1 = run(t=t, p=p)
    assert day1["pools"]["alpha"]["status"] == "adapted"
    day2 = run(t=t, p=p, previous=day1)
    a = day2["pools"]["alpha"]
    assert a["status"] == "ok" and a["expected_from"] == "previous_run" and a["changes"] == []
    assert any("Confirm it in cluster.yaml" in x for x in a["to_confirm"])      # until confirmed
    assert day2["pools"]["alpha"]["previous_pool_share_of_cluster"] == \
        day1["pools"]["alpha"]["pool_share_of_cluster"]
    # also accepts the discovery part alone
    assert run(t=t, p=p, previous=day1["discovery"])["pools"]["alpha"]["status"] == "ok"


def test_previous_run_maps_an_epp_that_stops_reporting_its_pool():
    t = multi_traffic({(SHARED, "alpha-epp-v2"): 0.0, (SHARED, "alpha-epp-v3"): 9000.0})
    day1 = run(t=t, p=multi_pools({(SHARED, "alpha-epp-v3"): "alpha-prod"}))
    no_name = multi_pools({(SHARED, "alpha-epp-v3"): None})
    without = run(t=t, p=no_name)
    assert without["pools"]["alpha"]["status"] == "unknown"
    with_prev = run(t=t, p=no_name, previous=day1)
    assert with_prev["pools"]["alpha"]["status"] == "ok"
    row = [e for e in with_prev["cluster"]["epps"] if e["name"] == "alpha-epp-v3"][0]
    assert row["pool_source"] == "previous_run"


def test_previous_run_maps_an_inferencepool_no_declared_epp_reports_any_more():
    t = multi_traffic({(SHARED, "alpha-epp-v2"): 0.0, (SHARED, "alpha-epp-v1"): 0.0,
                       (SHARED, "alpha-epp-v3"): 9000.0})
    p1 = multi_pools({(SHARED, "alpha-epp-v3"): "alpha-prod"})
    day1 = run(t=t, p=p1)
    p2 = pools_body({(SHARED, "alpha-epp-v3"): "alpha-prod", (SHARED, "beta-epp-v7"): "beta-prod",
                     (GAMMA, "gamma-epp-v1"): "gamma-pool"})
    assert run(t=t, p=p2)["pools"]["alpha"]["status"] == "unknown"         # alpha-prod now undeclared
    r = run(t=t, p=p2, previous=day1)
    assert r["pools"]["alpha"]["status"] == "ok"
    assert r["pools"]["alpha"]["expected_from"] == "previous_run"
    assert r["pools"]["alpha"]["inference_pools"][0]["source"] == "previous_run"


def test_discovery_shape():
    d = run()["discovery"]
    assert d["schema"] == "traffic-discovery/1"
    assert d["active_epps"] == {"alpha": ["alpha-epp-v2"], "beta": ["beta-epp-v7"], "gamma": ["gamma-epp-v1"]}
    assert d["inference_pools"] == {"gamma-serving/gamma-pool": "gamma",
                                    "shared-serving/alpha-prod": "alpha", "shared-serving/beta-prod": "beta"}
    assert d["epp_pools"]["shared-serving/alpha-epp-v1"] == "alpha"
    assert set(d["pool_share"]) == {"alpha", "beta", "gamma"}


def test_block_is_json_and_has_every_documented_key():
    r = run()
    json.dumps(r, allow_nan=False)
    assert list(r["pools"]["alpha"]) == [
        "schema", "pool_id", "namespace", "status", "epp_rules_stopped", "epps", "expected_epps",
        "expected_from", "declared_active", "min_share", "pool_traffic", "pool_share_of_cluster",
        "previous_pool_share_of_cluster", "top_epp", "top_share", "mode", "primary_epp",
        "primary_epps", "router_changes", "shares", "traffic", "roles",
        "inference_pools", "other_inference_pools", "changes", "to_confirm", "reasons"]
    assert list(r) == ["schema", "pools", "cluster", "discovery"]


def test_traffic_questions_match_the_recorder():
    record = pytest.importorskip("ascender.recorder.record")
    extras = dict(record.EXTRA_QUERIES)
    for q in traffic.traffic_questions(helpers.MOMENT):
        assert extras[q.label] == q.query
        assert (q.tool, q.pool, q.time) == ("extra", "_cluster", helpers.MOMENT)


# --- servers -> pools (C2) ------------------------------------------------------------

def counts(rows):
    return helpers.vector([({"namespace": ns, **({"llm_d_ai_guide": v} if v else {})}, n)
                           for ns, v, n in rows])


def test_servers_by_label_in_a_shared_namespace():
    r = run()
    s = traffic.infer_servers(helpers.multi(), traffic_result=r, by_label=counts([
        (SHARED, "alpha-prod", 4), (SHARED, "beta-prod", 2), (SHARED, None, 1), (SHARED, "zzz", 1),
        (GAMMA, None, 3), ("elsewhere", "x", 5)]))
    a, b, g = (s["pools"][p] for p in ("alpha", "beta", "gamma"))
    assert a["server_label"] == {"name": "llm_d_ai_guide", "value": "alpha-prod",
                                 "source": "cluster.yaml", "confirmed": True}
    assert b["server_label"] == {"name": "llm_d_ai_guide", "value": "beta-prod",
                                 "source": "inferred", "confirmed": False}
    assert any("inferred, not confirmed" in n for n in b["notes"])
    assert g["server_label"] is None and g["server_label_source"] == "not_needed"
    assert (a["servers_counted"], b["servers_counted"], g["servers_counted"]) == (4, 2, 3)
    assert a["notes"] == [] and g["notes"] == []
    assert sorted((u["label_value"], u["servers"]) for u in s["unassigned"]) == [("", 1), ("zzz", 1)]
    assert s["in_two_pools"] == [] and len(s["findings"]) == 2
    # the inferred label feeds the scope
    lab = traffic.server_label_for(s, "beta")
    assert scope.pool_scope(helpers.multi(), "beta", server_label=lab).values["VLLM_SELECTOR"] == \
        'namespace="shared-serving", llm_d_ai_guide="beta-prod"'


def test_servers_expected_count_mismatch_is_a_note():
    s = traffic.infer_servers(helpers.multi(), traffic_result=run(),
                              by_label=counts([(SHARED, "alpha-prod", 3), (GAMMA, None, 3)]))
    assert "3 servers counted; cluster.yaml expects 4" in s["pools"]["alpha"]["notes"]


def test_servers_label_cannot_be_inferred_without_traffic_result():
    s = traffic.infer_servers(helpers.multi(), by_label=counts([(SHARED, "beta-prod", 2)]))
    assert s["pools"]["beta"]["server_label_source"] == "unknown"
    assert s["unassigned"][0]["label_value"] == "beta-prod"


def test_a_pool_whose_label_matches_no_count_has_no_count():
    # beta's label cannot be inferred: its 2 servers are unassigned, so its
    # count is not known, not 0 (0 reads as "Declared pool empty").
    s = traffic.infer_servers(helpers.multi(), by_label=counts([(SHARED, "alpha-prod", 4),
                                                                (SHARED, "beta-prod", 2)]))
    beta = s["pools"]["beta"]
    assert beta["server_label_source"] == "unknown" and beta["servers_counted"] is None
    assert not any("servers counted" in n or "not available" in n for n in beta["notes"])
    assert s["pools"]["alpha"]["servers_counted"] == 4
    # a cluster.yaml label other than the counted one cannot be matched either
    raw = copy.deepcopy(helpers.MULTI)
    for p in raw["pools"]:
        if p["id"] == "alpha":
            p["server_label"] = {"name": "app", "value": "alpha-prod"}
    s = traffic.infer_servers(scope.cluster_from_dict(raw),
                              by_label=counts([(SHARED, "alpha-prod", 4)]))
    alpha = s["pools"]["alpha"]
    assert alpha["servers_counted"] is None
    assert any("counts cannot be matched" in n for n in alpha["notes"])
    assert not any("servers counted" in n for n in alpha["notes"])


def test_servers_counts_unavailable_is_said():
    s = traffic.infer_servers(helpers.multi(), by_label=traffic.Unavailable("forbidden"))
    assert s["pools"]["alpha"]["servers_counted"] is None
    assert any("not available (forbidden)" in n for n in s["pools"]["alpha"]["notes"])


def test_servers_in_two_pools_and_in_none_by_pod():
    pods = helpers.vector([
        ({"namespace": SHARED, "pod": "a-0", "llm_d_ai_guide": "alpha-prod"}, 1),
        ({"namespace": SHARED, "pod": "a-1", "llm_d_ai_guide": "alpha-prod"}, 1),
        ({"namespace": SHARED, "pod": "b-0", "llm_d_ai_guide": "beta-prod"}, 1),
        ({"namespace": SHARED, "pod": "x-0"}, 1),
        ({"namespace": GAMMA, "pod": "g-0"}, 1),
    ])
    s = traffic.infer_servers(helpers.multi(), traffic_result=run(), server_pods=pods,
                              epp_servers={"beta-epp-v7": ["b-0", "a-1"]})
    assert s["pools"]["alpha"]["servers"] == ["a-0"]
    assert s["pools"]["beta"]["servers"] == ["b-0"]
    assert s["pools"]["gamma"]["servers"] == ["g-0"]
    assert [(x["pod"], x["pools"]) for x in s["in_two_pools"]] == [("a-1", ["alpha", "beta"])]
    assert [u["pod"] for u in s["unassigned"]] == ["x-0"]
    sc = scope.pool_scope(helpers.multi(), "alpha", servers=traffic.servers_for(s, "alpha"))
    assert sc.values["DCGM_SELECTOR"] == 'exported_namespace="shared-serving", exported_pod="a-0"'


def test_two_pools_inferring_the_same_label_value_is_flagged():
    fake = {"pools": {"beta": {"inference_pools": [{"name": "alpha-prod"}]}}, "cluster": {"epps": []}}
    s = traffic.infer_servers(helpers.multi(), traffic_result=fake,
                              by_label=counts([(SHARED, "alpha-prod", 4)]))
    assert s["in_two_pools"][0]["pools"] == ["alpha", "beta"]
    assert s["pools"]["alpha"]["servers_counted"] == 0


def test_one_pool_namespace_needs_no_label():
    s = traffic.infer_servers(helpers.single(), by_label=counts([("main-serving", "main-prod", 10),
                                                                 ("main-serving", None, 2)]))
    m = s["pools"]["main"]
    assert m["servers_counted"] == 12 and m["notes"] == [] and s["unassigned"] == []
    assert m["server_label"] is None


def test_the_tools_questions_are_the_shared_texts():
    """The three questions every detector asks for its traffic check are
    the recorder's texts, so one recorded reply answers all three tools."""
    by_label = {q.label: q.query for q in traffic.traffic_questions("2026-11-17T23:59:59Z")}
    assert [k for k, _ in traffic.TOOL_QUESTIONS] == ["traffic", "epp_pools", "epp_pools_fallback"]
    for key, text in traffic.TOOL_QUESTIONS:
        assert by_label[traffic.QUESTION_LABELS[key]] == text


# --- review fixes: a missing value is never part of a sum or a share ----------------

def test_repeated_key_with_a_missing_part_is_missing_not_a_partial_sum():
    k = {"namespace": "n", "app_kubernetes_io_name": "e"}
    assert traffic.parse_epp_traffic([(k, None), (k, 5.0)]) == {("n", "e"): None}
    assert traffic.parse_epp_traffic([(k, 5.0), (k, None)]) == {("n", "e"): None}
    assert traffic.parse_epp_traffic([(k, 2.0), (k, 5.0)]) == {("n", "e"): 7.0}


def _active_spare():
    return scope.cluster_from_dict({
        "cluster_id": "c", "pools": [{"id": "oak", "namespace": "ns"}],
        "epps": [{"name": "v4", "pool": "oak", "role": "active"},
                 {"name": "v3", "pool": "oak", "role": "spare"}]})


@pytest.mark.parametrize("t", [{("ns", "v4"): float("nan"), ("ns", "v3"): 3.0},
                               {("ns", "v3"): 3.0}], ids=["nan", "absent"])
def test_active_epp_traffic_missing_is_unknown_not_a_move_to_the_spare(t):
    p = pools_body({("ns", "v4"): "oak-prod", ("ns", "v3"): "oak-prod"})
    b = traffic.check_traffic(_active_spare(), traffic_body(t), p)["pools"]["oak"]
    assert b["status"] == "unknown" and b["epp_rules_stopped"] and b["epps"] == []
    assert b["changes"] == [] and b["to_confirm"] == []
    assert "v4" in b["reasons"][-1] and "missing" in b["reasons"][-1]
    assert b["traffic"]["v4"] is None


def test_missing_spare_split_cannot_be_called_mixed():
    t = {("ns", "v4"): 50.0, ("ns", "v3"): 50.0}
    c = scope.cluster_from_dict({
        "cluster_id": "c", "pools": [{"id": "oak", "namespace": "ns"}],
        "epps": [{"name": "v4", "pool": "oak", "role": "active"},
                 {"name": "v3", "pool": "oak", "role": "spare"},
                 {"name": "v2", "pool": "oak", "role": "spare"}]})
    t[("ns", "v2")] = float("nan")
    p = pools_body({("ns", n): "oak-prod" for n in ("v4", "v3", "v2")})
    b = traffic.check_traffic(c, traffic_body(t), p)["pools"]["oak"]
    assert b["status"] == "unknown" and b["epp_rules_stopped"]


def test_spare_on_a_new_inferencepool_does_not_pull_an_undeclared_epp_into_the_pool():
    t = traffic_body({("ns", "v4"): 700.0, ("ns", "v3"): 0.0, ("ns", "canary-epp"): 300.0})
    p = pools_body({("ns", "v4"): "oak-prod", ("ns", "v3"): "canary", ("ns", "canary-epp"): "canary"})
    r = traffic.check_traffic(_active_spare(), t, p)
    b = r["pools"]["oak"]
    assert (b["status"], b["epps"]) == ("ok", ["v4"])
    assert [ip["name"] for ip in b["inference_pools"]] == ["oak-prod"]
    assert "canary-epp" not in b["traffic"]
    kinds = {(f["kind"], f.get("inference_pool") or f.get("epp")) for f in r["cluster"]["findings"]}
    assert ("possible_new_pool", "canary") in kinds
    assert ("declared_epp_reports_other_pool", "v3") in kinds
    assert "ns/canary" not in r["discovery"]["inference_pools"]
    assert "ns/canary-epp" not in r["discovery"]["epp_pools"]


def test_a_spare_still_names_the_pools_inferencepool_when_the_active_reports_none():
    t = traffic_body({("ns", "v4"): 0.0, ("ns", "v3"): 900.0})
    p = pools_body({("ns", "v4"): None, ("ns", "v3"): "oak-prod"})
    b = traffic.check_traffic(_active_spare(), t, p)["pools"]["oak"]
    assert (b["status"], b["epps"]) == ("adapted", ["v3"])
    assert [ip["name"] for ip in b["inference_pools"]] == ["oak-prod"]


def test_an_undeclared_pool_beside_a_lone_declared_pool_makes_the_namespace_shared():
    c = scope.cluster_from_dict({
        "cluster_id": "c",
        "pools": [{"id": "p", "namespace": "ns", "expected_servers": 4}],
        "epps": [{"name": "p-epp", "pool": "p", "role": "active"}]})
    t = traffic_body({("ns", "p-epp"): 1000.0, ("ns", "q-epp"): 800.0})
    pm = pools_body({("ns", "p-epp"): "p-ip", ("ns", "q-epp"): "q-ip"})
    r = traffic.check_traffic(c, t, pm)
    b = r["pools"]["p"]
    assert (b["status"], b["epps"]) == ("ok", ["p-epp"])
    assert b["other_inference_pools"] == ["q-ip"]
    assert any("q-ip" in x for x in b["to_confirm"])
    assert [f["kind"] for f in r["cluster"]["findings"]] == ["possible_new_pool"]
    # The namespace alone would count q's servers and GPUs as p's.
    s = scope.pool_scope(c, "p", traffic=b)
    assert s.shared_namespace
    assert "VLLM_SELECTOR" in s.unavailable and "DCGM_SELECTOR" in s.unavailable
    assert any("q-ip" in n for n in s.notes)
    # With p's label inferred from its InferencePool, its servers are told apart.
    by_label = helpers.vector([({"namespace": "ns", "llm_d_ai_guide": "p-ip"}, 4),
                               ({"namespace": "ns", "llm_d_ai_guide": "q-ip"}, 3)])
    sv = traffic.infer_servers(c, by_label=by_label, traffic_result=r)
    ps = sv["pools"]["p"]
    assert ps["shared_namespace"] and ps["servers_counted"] == 4
    assert ps["server_label"]["value"] == "p-ip" and not ps["server_label"]["confirmed"]
    assert [u["label_value"] for u in sv["unassigned"]] == ["q-ip"]
    lab = traffic.server_label_for(sv, "p")
    s2 = scope.pool_scope(c, "p", traffic=b, server_label=lab, servers=["a", "b"])
    assert s2.values["VLLM_SELECTOR"] == 'namespace="ns", llm_d_ai_guide="p-ip"'
    assert s2.values["DCGM_SELECTOR"] == 'exported_namespace="ns", exported_pod=~"a|b"'
    # Without traffic (or without another pool) nothing changes.
    assert scope.pool_scope(c, "p").values["VLLM_SELECTOR"] == 'namespace="ns"'


def test_an_inferencepool_only_the_pools_own_epps_report_is_not_another_pool():
    c = scope.cluster_from_dict({
        "cluster_id": "c", "pools": [{"id": "p", "namespace": "ns", "inference_pool": "p-ip"}],
        "epps": [{"name": "p-epp", "pool": "p", "role": "active"}]})
    r = traffic.check_traffic(c, traffic_body({("ns", "p-epp"): 10.0}),
                              pools_body({("ns", "p-epp"): "other-ip"}))
    b = r["pools"]["p"]
    assert b["status"] == "setup_error" and b["other_inference_pools"] == []
    assert not scope.pool_scope(c, "p", traffic=b).shared_namespace


# --- the router mode and the measured set (backlog item 3) ------------------------------

AA_NS = "ns-a"
E1, E2, E3 = "pool-a-epp-1", "pool-a-epp-2", "pool-a-epp-3"


def _pool_a(mode=None, *, roles=None):
    pool = {"id": "pool-a", "namespace": AA_NS, "inference_pool": "pool-a-ip"}
    if mode:
        pool["epp_mode"] = mode
    roles = roles or {E1: "active", E2: "active"}
    return scope.cluster_from_dict({"cluster_id": "c", "pools": [pool], "epps": [
        {"name": n, "pool": "pool-a", "role": r} for n, r in roles.items()]})


def _a(cluster, per_epp, **kw):
    t = traffic_body({(AA_NS, n): v for n, v in per_epp.items()})
    p = pools_body({(AA_NS, n): "pool-a-ip" for n in per_epp})
    return traffic.check_traffic(cluster, t, p, **kw)["pools"]["pool-a"]


def test_one_mode_95_5_measures_both_and_names_the_primary():
    c = _pool_a(roles={E1: "active", E2: "spare"})
    b = _a(c, {E1: 95.0, E2: 5.0})
    assert b["mode"] == "one" and b["status"] == "ok"
    assert b["epps"] == [E1, E2] and b["primary_epp"] == E1
    assert b["router_changes"] is None
    assert f"also measured: {E2} (5.0%)" in b["reasons"]
    s = scope.pool_scope(c, "pool-a", traffic=b)
    assert s.values["EPP_SELECTOR"] == f'app_kubernetes_io_name=~"{E1}|{E2}"'
    assert s.primary_epp == E1 and s.as_dict()["primary_epp"] == E1


def test_one_mode_55_45_is_still_mixed():
    b = _a(_pool_a(roles={E1: "active", E2: "spare"}), {E1: 55.0, E2: 45.0})
    assert b["status"] == "mixed" and b["epps"] == [E1, E2] and b["primary_epp"] is None
    assert b["primary_epps"] == []


def test_active_active_55_45_is_ok_with_nothing_to_confirm():
    b = _a(_pool_a("active-active"), {E1: 55.0, E2: 45.0})
    assert (b["mode"], b["status"], b["epp_rules_stopped"]) == ("active-active", "ok", False)
    assert b["epps"] == [E1, E2] and b["to_confirm"] == [] and b["changes"] == []
    assert b["router_changes"] == {"joined": [], "left": []}
    assert b["expected_epps"] == [E1, E2] and b["expected_from"] == "cluster.yaml"
    assert b["primary_epp"] is None
    assert any("routers serving together" in r for r in b["reasons"])


def test_active_active_ignores_the_previous_run():
    prev = {"discovery": {"active_epps": {"pool-a": [E1]}}}
    b = _a(_pool_a("active-active"), {E1: 55.0, E2: 45.0}, previous=prev)
    assert b["status"] == "ok" and b["expected_from"] == "cluster.yaml"


def test_active_active_lopsided_is_ok_and_the_primary_is_named():
    b = _a(_pool_a("active-active"), {E1: 95.0, E2: 5.0})
    assert b["status"] == "ok" and b["epps"] == [E1, E2] and b["primary_epp"] == E1


def test_active_active_one_router_silent_is_ok_with_left():
    b = _a(_pool_a("active-active"), {E1: 100.0, E2: 0.0})
    assert b["status"] == "ok" and b["epps"] == [E1]
    assert b["router_changes"] == {"joined": [], "left": [E2]}
    assert b["to_confirm"] == []
    assert any(f"router {E2} carried no traffic" in c for c in b["changes"])


def test_active_active_a_declared_router_not_seen_at_all_has_left():
    b = _a(_pool_a("active-active"), {E1: 100.0})
    assert b["status"] == "ok" and b["router_changes"]["left"] == [E2]


def test_active_active_undeclared_epp_with_traffic_is_adapted_and_joined():
    b = _a(_pool_a("active-active"), {E1: 50.0, E2: 40.0, E3: 10.0})
    assert b["status"] == "adapted" and b["epps"] == [E1, E2, E3]
    assert b["router_changes"] == {"joined": [E3], "left": []}
    assert any(f"EPP {E3} is not in cluster.yaml" in t for t in b["to_confirm"])


def test_active_active_a_spare_with_traffic_has_joined():
    c = _pool_a("active-active", roles={E1: "active", E2: "active", E3: "spare"})
    b = _a(c, {E1: 50.0, E2: 40.0, E3: 10.0})
    assert b["status"] == "adapted" and b["router_changes"]["joined"] == [E3]
    assert any("make it active" in t for t in b["to_confirm"])


def test_active_active_missing_traffic_cannot_tell():
    t = traffic_body({(AA_NS, E1): 50.0})
    p = pools_body({(AA_NS, E1): "pool-a-ip", (AA_NS, E2): "pool-a-ip"})
    b = traffic.check_traffic(_pool_a("active-active"), t, p)["pools"]["pool-a"]
    assert b["status"] == "unknown" and b["epp_rules_stopped"]
    assert any("is missing" in r for r in b["reasons"])


def test_one_mode_missing_traffic_on_a_split_cannot_tell():
    t = traffic_body({(AA_NS, E1): 50.0, (AA_NS, E2): 45.0})
    p = pools_body({(AA_NS, n): "pool-a-ip" for n in (E1, E2, E3)})
    b = traffic.check_traffic(_pool_a(roles={E1: "active", E2: "spare", E3: "spare"}),
                              t, p)["pools"]["pool-a"]
    assert b["status"] == "unknown" and any("is missing" in r for r in b["reasons"])


def test_active_active_routers_with_no_app_label_cannot_tell():
    # A router with no app label shares the traffic with another: its
    # number cannot be split off.
    t = traffic_body({(AA_NS, None): 100.0, (AA_NS, E1): 50.0})
    p = pools_body({(AA_NS, None): "pool-a-ip", (AA_NS, E1): "pool-a-ip"})
    b = traffic.check_traffic(_pool_a("active-active"), t, p)["pools"]["pool-a"]
    assert b["status"] == "unknown" and b["epp_rules_stopped"]
    assert any("cannot be told apart" in r for r in b["reasons"])


def test_one_mode_a_stray_epp_with_no_app_label_is_named_not_measured():
    t = traffic_body({(AA_NS, E1): 97.0, (AA_NS, None): 3.0})
    p = pools_body({(AA_NS, E1): "pool-a-ip", (AA_NS, None): "pool-a-ip"})
    b = traffic.check_traffic(_pool_a(roles={E1: "active"}), t, p)["pools"]["pool-a"]
    assert b["status"] == "ok" and b["epps"] == [E1]
    assert any("not measured" in r for r in b["reasons"])


def test_epp_mode_failover_reads_like_one_for_now():
    b = _a(_pool_a("failover", roles={E1: "active", E2: "spare"}), {E1: 100.0, E2: 0.0})
    assert (b["mode"], b["status"], b["epps"]) == ("failover", "ok", [E1])


# --- each EPP's endpoint list (issue 177 step 1, watch only) ---------------------------

def endpoint_rows(rows):
    """A reply to ENDPOINTS_QUERY: (namespace, InferencePool, EPP pod, EPP app,
    endpoint); None leaves a label out."""
    out = []
    for ns, ip, pod, app, ep in rows:
        m = {k: v for k, v in (("namespace", ns), ("name", ip), ("pod", pod),
                               (traffic.EPP_LABEL, app), (traffic.ENDPOINT_LABEL, ep)) if v}
        out.append((m, 1))
    return helpers.vector(out)


@pytest.mark.parametrize("name,shape", [
    ("alpha-decode-6fd477d685-4njlx", "pod"),        # a Deployment's pod
    ("epp-a-0", "pod"),                              # a StatefulSet's pod stays a pod name
    ("x-rank-2", "pod_rank"),
    ("decode-0-rank-1", "pod_rank"),
    ("192.0.2.10:8000", "ip_port"),
    ("192.0.2.10", "ip_port"),
    ("[2001:db8::5]:8000", "ip_port"),
    ("2001:db8::5", "ip_port"),
    ("Not A Name!", "other"),
    ("decode-0:8000", "other"),
])
def test_endpoint_shape(name, shape):
    assert traffic.endpoint_shape(name) == shape


def test_parse_endpoint_lists_groups_rows_and_skips_a_row_with_no_endpoint():
    rows = traffic.read_rows(endpoint_rows([
        (SHARED, "alpha-prod", None, "alpha-epp-v2", "pod-b"),
        (SHARED, "alpha-prod", None, "alpha-epp-v2", "pod-a"),
        (SHARED, "alpha-prod", None, "alpha-epp-v2", "pod-a"),
        (SHARED, "beta-prod", "beta-epp-v7-0", None, "pod-c"),
        (SHARED, "beta-prod", None, "beta-epp-v7", None)]))[0]
    assert traffic.parse_endpoint_lists(rows) == [
        {"namespace": SHARED, "inference_pool": "alpha-prod", "epp_pod": "",
         "epp_app": "alpha-epp-v2", "endpoints": ["pod-a", "pod-b"]},
        {"namespace": SHARED, "inference_pool": "beta-prod", "epp_pod": "beta-epp-v7-0",
         "epp_app": "", "endpoints": ["pod-c"]}]


def test_the_endpoint_question_is_the_recorders():
    record = pytest.importorskip("ascender.recorder.record")
    assert record.EXTRA_QUERIES_ENDPOINTS == (traffic.ENDPOINTS_LABEL, traffic.ENDPOINTS_QUERY)
    q = traffic.endpoints_question(helpers.MOMENT)
    assert (q.tool, q.pool, q.kind, q.time) == ("extra", "_cluster", "instant", helpers.MOMENT)
    assert "namespace=" not in q.query


def test_endpoint_report_on_a_legacy_day_matches_by_app():
    cl = run()["cluster"]
    rep = traffic.endpoint_report(endpoint_rows(
        [(SHARED, "alpha-prod", None, "alpha-epp-v2", f"alpha-decode-6fd477d685-{x}")
         for x in ("4njlx", "5mkzq")]
        + [(SHARED, "beta-prod", None, "beta-epp-v7", f"beta-decode-0-rank-{r}") for r in (0, 1)]
        + [(GAMMA, "gamma-pool", None, "gamma-epp-v1", "192.0.2.10:8000")]), cl)
    assert rep["status"] == "ok" and rep["schema"] == "epp-endpoints/1"
    by = {e["epp"]: e for e in rep["epps"]}
    assert by["alpha-epp-v2"]["state"] == "listed" and by["alpha-epp-v2"]["shapes"] == {"pod": 2}
    assert by["alpha-epp-v2"]["words"] == (
        "alpha-epp-v2 (shared-serving; InferencePool alpha-prod): 2 endpoints, all pod names "
        "(for example alpha-decode-6fd477d685-4njlx).")
    assert by["beta-epp-v7"]["shapes"] == {"pod_rank": 2}
    assert "all pod names with a rank suffix" in by["beta-epp-v7"]["words"]
    assert by["gamma-epp-v1"]["words"].endswith("1 endpoint, an IP address (192.0.2.10:8000).")
    # an EPP the check saw that gave no rows: "no endpoint list", by name
    assert by["alpha-epp-v1"]["state"] == "no_list"
    assert by["alpha-epp-v1"]["words"] == (
        "alpha-epp-v1 (shared-serving; InferencePool alpha-prod): gave no endpoint list.")
    assert rep["unmatched"] == [] and len(rep["lists"]) == 3


def test_endpoint_report_on_a_pods_day_matches_by_router_pod():
    cl = {"form": "pods",
          "epps": [{"namespace": "ns1", "name": "router-v2", "display": "router-v2",
                    "inference_pools": ["ip-a"], "traffic": 10.0}],
          "routers": [{"namespace": "ns1", "name": "router-v2",
                       "pods": ["router-v2-6fd477d685-4njlx"]}]}
    rep = traffic.endpoint_report(endpoint_rows([
        ("ns1", "ip-a", "router-v2-6fd477d685-4njlx", "some-app", "srv-a"),
        ("ns1", "ip-a", "router-v1-6fd477d685-x2k9q", None, "srv-b")]), cl)
    assert rep["epps"][0]["endpoints"] == 1 and rep["epps"][0]["state"] == "listed"
    # a pod no router of the day has: its list stands on its own line
    assert [u["words"] for u in rep["unmatched"]] == [
        "Endpoint list from no EPP the traffic check saw: InferencePool ip-a in namespace ns1 "
        "(1 endpoint, EPP pod router-v1-6fd477d685-x2k9q)."]


def test_endpoint_report_rows_with_no_identity_match_by_inference_pool():
    cl = run()["cluster"]
    rep = traffic.endpoint_report(endpoint_rows(
        [(DELTA, "delta-pool", None, None, "delta-decode-0"),
         (SHARED, "beta-prod", None, None, "beta-decode-0")]), cl)
    by = {e["epp"]: e for e in rep["epps"]}
    assert by["delta-serving/delta-pool"]["state"] == "listed"
    assert by["beta-epp-v7"]["state"] == "listed"
    assert by["alpha-epp-v2"]["state"] == "no_list"


def test_endpoint_report_an_ok_empty_reply_is_no_list_for_every_epp():
    rep = traffic.endpoint_report(helpers.vector([]), run()["cluster"])
    assert rep["status"] == "ok" and rep["epps"]
    assert all(e["state"] == "no_list" for e in rep["epps"])


def test_endpoint_report_a_missing_reply_names_no_epp():
    q = traffic.endpoints_question(helpers.MOMENT)
    rep = traffic.endpoint_report(ReplyNotRecorded(q), run()["cluster"])
    assert rep["status"] == "reply not recorded" and rep["epps"] == []
    assert rep["why"] == traffic.ENDPOINTS_NOT_RECORDED
    assert "no endpoint list" not in json.dumps(rep)
    failed = Reply(question=q, captured_at=helpers.MOMENT, ok=False, http_status=503,
                   error="made-up failure")
    rep = traffic.endpoint_report(failed, run()["cluster"])
    assert rep["why"] == "the question failed: made-up failure" and rep["epps"] == []
    rep = traffic.endpoint_report(traffic.Unavailable(traffic.ENDPOINTS_LIVE), run()["cluster"])
    assert rep["why"] == traffic.ENDPOINTS_LIVE and rep["epps"] == []


def test_endpoint_report_unmatched_lists_and_mixed_shapes():
    cl = run()["cluster"]
    rep = traffic.endpoint_report(endpoint_rows(
        [(SHARED, "alpha-prod", None, "alpha-epp-v2", n)
         for n in ("pod-a", "pod-b", "pod-c", "pod-d", "192.0.2.10:8000", "192.0.2.11:8000")]
        + [("far-serving", "far-pool", None, "far-epp", "far-0")]), cl)
    by = {e["epp"]: e for e in rep["epps"]}
    assert by["alpha-epp-v2"]["shapes"] == {"pod": 4, "ip_port": 2}
    assert by["alpha-epp-v2"]["words"].endswith(
        "6 endpoints: 4 pod names, 2 IP addresses (for example pod-a, 192.0.2.10:8000).")
    assert [u["words"] for u in rep["unmatched"]] == [
        "Endpoint list from no EPP the traffic check saw: InferencePool far-pool in namespace "
        "far-serving (1 endpoint, app far-epp)."]
