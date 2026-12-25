"""An EPP whose series carry no app_kubernetes_io_name (decision C4, step 4). Made-up names.

The shape is the one the stored cluster-wide replies show for pools outside
the first one: the traffic reply has only `namespace`; the which-pool reply
has `namespace` and `name` (the InferencePool); the ready-servers gauge keeps
every label, including the scrape `job` and the `pod`. The check infers the
EPP from its job, reports it, and asks the owner to confirm. It stops only
when it truly cannot tell. A pool whose EPPs carry the app label is checked
exactly as before.
"""
from __future__ import annotations

import copy

from detectors.core import scope, traffic
from detectors.core.tests import helpers
from detectors.core.tests.helpers import pools_body, traffic_body, vector

NS, IP, DEP = "birch-serving", "birch-router", "birch-epp"

CLUSTER = {
    "cluster_id": "madeup",
    "pools": [
        {"id": "main", "namespace": "main-serving", "inference_pool": "main-prod"},
        {"id": "birch", "namespace": NS, "inference_pool": IP},
    ],
    "epps": [
        {"name": "main-epp-v2", "pool": "main", "role": "active"},
        {"name": "main-epp-v1", "pool": "main", "role": "spare"},
        {"name": DEP, "pool": "birch", "role": "active"},
    ],
}
MAIN = {("main-serving", "main-epp-v2"): 900000.0, ("main-serving", "main-epp-v1"): 0.0}


def ready(rows):
    """The ready-servers gauge, every label kept: [(labels, value)]."""
    return vector([({"__name__": "llm_d_epp_ready_endpoints", **lab}, v) for lab, v in rows])


def birch_ready(job=f"{NS}/{DEP}", pods=(f"{DEP}-6fd477d685-4njlx", f"{DEP}-6fd477d685-gbn9c")):
    rows = [({"namespace": "main-serving", "app_kubernetes_io_name": "main-epp-v2",
              "name": "main-prod", "job": "main-serving/main-epp-v2", "pod": "main-epp-v2-a-b"}, 4)]
    rows += [({"namespace": NS, "name": IP, "job": job, "pod": p, "container": "epp"}, 2)
             for p in pods]
    return ready(rows)


def check(doc=CLUSTER, fallback=None, birch_traffic=18000.0):
    c = scope.cluster_from_dict(copy.deepcopy(doc))
    t = traffic_body({**MAIN, (NS, None): birch_traffic})
    p = pools_body({("main-serving", "main-epp-v2"): "main-prod",
                    ("main-serving", "main-epp-v1"): "main-prod", (NS, None): IP})
    return c, traffic.check_traffic(c, t, [p, birch_ready() if fallback is None else fallback])


def test_the_epp_is_told_apart_by_its_job_and_scoped_by_it():
    c, r = check()
    b = r["pools"]["birch"]
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["epps"] == [DEP] and b["top_epp"] == DEP and b["shares"] == {DEP: 1.0}
    assert b["roles"] == {DEP: "active"}
    assert b["epp_match"] == {"label": "job", "values": [f"{NS}/{DEP}"], "source": "inferred",
                              "confirmed": False,
                              "how": f"its job {NS}/{DEP} names the declared EPP {DEP}"}
    assert any("inferred, not confirmed" in x for x in b["reasons"])
    assert any("match: {label: job" in x for x in b["to_confirm"])
    sc = scope.pool_scope(c, "birch", traffic=b)
    assert sc.values["EPP_SELECTOR"] == f'job="{NS}/{DEP}"'
    assert sc.as_dict()["epp_match"]["label"] == "job"
    assert any("inferred, not confirmed" in n for n in sc.notes)


def test_the_first_pool_is_checked_exactly_as_before():
    c, r = check()
    alone = traffic.check_traffic(
        scope.cluster_from_dict({"cluster_id": "madeup", "pools": CLUSTER["pools"][:1],
                                 "epps": CLUSTER["epps"][:2]}),
        traffic_body({**MAIN, (NS, None): 18000.0}),
        [pools_body({("main-serving", "main-epp-v2"): "main-prod",
                     ("main-serving", "main-epp-v1"): "main-prod", (NS, None): IP}),
         birch_ready()])
    assert r["pools"]["main"] == alone["pools"]["main"]
    assert "epp_match" not in r["pools"]["main"]
    sc = scope.pool_scope(c, "main", traffic=r["pools"]["main"])
    assert sc.values["EPP_SELECTOR"] == 'app_kubernetes_io_name="main-epp-v2"'
    assert "epp_match" not in sc.as_dict()


def test_a_job_without_the_namespace_and_a_name_from_the_pods():
    doc = copy.deepcopy(CLUSTER)
    _c, r = check(doc, fallback=birch_ready(job="some-scrape-job"))
    b = r["pools"]["birch"]
    assert b["status"] == "ok" and b["epps"] == [DEP]
    assert b["epp_match"]["values"] == ["some-scrape-job"]
    assert b["epp_match"]["how"] == f"its pods are the declared EPP {DEP}'s"


def test_a_name_from_statefulset_pods():
    doc = copy.deepcopy(CLUSTER)
    _c, r = check(doc, fallback=birch_ready(job="some-scrape-job",
                                            pods=(f"{DEP}-0", f"{DEP}-1")))
    b = r["pools"]["birch"]
    assert b["status"] == "ok" and b["epps"] == [DEP]
    assert b["roles"] == {DEP: "active"}
    assert b["epp_match"]["how"] == f"its pods are the declared EPP {DEP}'s"


def test_an_undeclared_epp_is_named_after_its_job_and_asked_about():
    doc = copy.deepcopy(CLUSTER)
    doc["epps"] = doc["epps"][:2]
    _c, r = check(doc)
    b = r["pools"]["birch"]
    assert b["epps"] == [DEP] and b["status"] == "adapted"
    assert b["epp_match"]["how"].startswith("named after its job")
    assert any(f"EPP {DEP} is not in cluster.yaml" in x for x in b["to_confirm"])


def test_the_owner_confirms_it_in_cluster_yaml():
    doc = copy.deepcopy(CLUSTER)
    doc["epps"][2]["match"] = {"label": "job", "value": f"{NS}/{DEP}"}
    c, r = check(doc)
    b = r["pools"]["birch"]
    assert b["epp_match"] == {"label": "job", "values": [f"{NS}/{DEP}"],
                              "source": "cluster.yaml", "confirmed": True}
    assert not any("match: {label: job" in x for x in b["to_confirm"])
    # confirmed, it scopes the dry runs too (no traffic block)
    assert scope.pool_scope(c, "birch").values["EPP_SELECTOR"] == f'job="{NS}/{DEP}"'
    # confirmed but contradicted by the replies: a setup error, never a guess
    doc["epps"][2]["match"]["value"] = "another/job"
    _c, r = check(doc)
    assert r["pools"]["birch"]["status"] == "setup_error"


def test_it_stops_only_when_it_cannot_tell():
    # no job seen at all (the gauge's reply is missing): cannot tell
    _c, r = check(fallback=vector([]))
    b = r["pools"]["birch"]
    assert b["epp_rules_stopped"] and "nothing tells it apart" in b["reasons"][-1]
    # two jobs report the pool, and the traffic is one number for both
    two = ready([({"namespace": NS, "name": IP, "job": "j1", "pod": "a-1-2"}, 1),
                 ({"namespace": NS, "name": IP, "job": "j2", "pod": "b-1-2"}, 1)])
    _c, r = check(fallback=two)
    b = r["pools"]["birch"]
    assert b["epp_rules_stopped"] and "one number for all of them" in b["reasons"][-1]
    # the other pool goes on
    assert not r["pools"]["main"]["epp_rules_stopped"]


def test_onboarding_discovery_reads_the_epp_by_its_job(tmp_path):
    from ascender.rules import discover, library
    lab = {"namespace": NS, "job": f"{NS}/{DEP}", "pod": "x"}
    other = {"namespace": NS, "job": "other", "pod": "y"}
    pool = scope.cluster_from_dict(copy.deepcopy(CLUSTER)).pool("birch")
    m = {"label": "job", "values": [f"{NS}/{DEP}"]}
    assert discover._in_pool(lab, component="epp", pool=pool, shared=False, epps=[DEP],
                             epp_match=m)
    assert not discover._in_pool(other, component="epp", pool=pool, shared=False, epps=[DEP],
                                 epp_match=m)
    # without a match, the app label as before (which this series lacks)
    assert not discover._in_pool(lab, component="epp", pool=pool, shared=False, epps=[DEP])


# One router in front of two InferencePools (oakwood, 2026-12-02: one EPP with
# no app label reports g1 and g2, and the pool declares both).
IP2 = "birch-router-g2"


def two_ip_check(doc, jobs=(f"{NS}/{DEP}",)):
    doc = copy.deepcopy(doc)
    doc["pools"][1]["inference_pool"] = [IP, IP2]
    c = scope.cluster_from_dict(doc)
    t = traffic_body({**MAIN, (NS, None): 18000.0})
    p = vector([({"namespace": "main-serving", "app_kubernetes_io_name": a, "name": "main-prod"}, 1)
                for a in ("main-epp-v2", "main-epp-v1")]
               + [({"namespace": NS, "name": ip}, 1) for ip in (IP, IP2)])
    rows = [({"namespace": "main-serving", "app_kubernetes_io_name": "main-epp-v2",
              "name": "main-prod", "job": "main-serving/main-epp-v2", "pod": "main-epp-v2-a-b"}, 4)]
    rows += [({"namespace": NS, "name": ip, "job": j, "pod": f"{DEP}-6fd477d685-{i}"}, 2)
             for ip in (IP, IP2) for i, j in enumerate(jobs)]
    return traffic.check_traffic(c, t, [p, ready(rows)])["pools"]["birch"]


def test_one_router_of_two_inference_pools_is_told_apart_by_its_job():
    doc = copy.deepcopy(CLUSTER)
    doc["epps"][2]["match"] = {"label": "job", "value": f"{NS}/{DEP}"}
    b = two_ip_check(doc)
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["epps"] == [DEP] and b["top_epp"] == DEP and b["roles"] == {DEP: "active"}
    assert b["epp_match"] == {"label": "job", "values": [f"{NS}/{DEP}"],
                              "source": "cluster.yaml", "confirmed": True}
    assert b["inference_pool_shares"][f"{IP} + {IP2}"]["top_epp"] == DEP
    assert any(f"{DEP} carries 100.0%" in x for x in b["reasons"])
    assert b["to_confirm"] == []


def test_one_router_of_two_inference_pools_inferred_is_asked_about():
    b = two_ip_check(CLUSTER)
    assert b["status"] == "ok" and b["epps"] == [DEP]
    assert b["epp_match"]["source"] == "inferred" and not b["epp_match"]["confirmed"]
    assert any("match: {label: job" in x for x in b["to_confirm"])


def test_one_router_of_two_inference_pools_still_stops_when_it_cannot_tell():
    b = two_ip_check(CLUSTER, jobs=("j1", "j2"))
    assert b["epp_rules_stopped"] and "one number for all of them" in b["reasons"][-1]
