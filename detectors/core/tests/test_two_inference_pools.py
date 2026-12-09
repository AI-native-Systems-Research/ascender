"""A pool that declares more than one InferencePool (owner, 2026-12-02: a pool
that runs prefill and decode behind two routers, each with its own
InferencePool, and both are the one pool's).

`inference_pool` takes one name, as before, or a list. Each EPP is declared
for the pool; the traffic check counts each InferencePool's router as the
pool's own (no `other_inference_pools`, no `setup_error`) and judges each
InferencePool's share on its own; pool_scope then fills $VLLM_SELECTOR and
$DCGM_SELECTOR from the namespace again. One-InferencePool configs are
unchanged (the rest of the suite holds that)."""
from __future__ import annotations

import pytest

from detectors.core import scope, traffic
from detectors.core.tests.helpers import pools_body, traffic_body

NS = "pd-serving"
PREFILL, DECODE, SPARE = "pd-epp-prefill", "pd-epp-decode", "pd-epp-old"


def _cluster(ips, *, decode_declared=True, extra_pools=()):
    epps = [{"name": PREFILL, "pool": "pd", "role": "active"},
            {"name": SPARE, "pool": "pd", "role": "spare"}]
    if decode_declared:
        epps.append({"name": DECODE, "pool": "pd", "role": "active", "since": "2026-11-28"})
    return scope.cluster_from_dict({
        "cluster_id": "c",
        "pools": [{"id": "pd", "namespace": NS, "inference_pool": ips,
                   "server_label": {"name": "llm_d_ai_guide", "value": "pd-prod"}},
                  *extra_pools],
        "epps": epps})


# Both routers see every request (Nov 28 on: about 1.5 million a day each).
TRAFFIC = {(NS, PREFILL): 1_498_999.6, (NS, DECODE): 1_499_000.8, (NS, SPARE): 0.0}
POOLS = {(NS, PREFILL): "pd-prod", (NS, DECODE): "pd-prod-decode", (NS, SPARE): "pd-prod"}


def _check(c, t=TRAFFIC, p=POOLS, **kw):
    return traffic.check_traffic(c, traffic_body(t), pools_body(p), **kw)


def test_inference_pool_takes_a_list_and_one_name_still_works():
    one = scope.cluster_from_dict({"cluster_id": "c", "pools": [
        {"id": "a", "namespace": "n", "inference_pool": "a-ip"}]})
    assert one.pool("a").inference_pool == "a-ip"
    assert one.pool("a").inference_pools == ("a-ip",)
    two = _cluster(["pd-prod", "pd-prod-decode"])
    assert two.pool("pd").inference_pool == "pd-prod"
    assert two.pool("pd").inference_pools == ("pd-prod", "pd-prod-decode")
    none = scope.cluster_from_dict({"cluster_id": "c", "pools": [{"id": "a", "namespace": "n"}]})
    assert none.pool("a").inference_pool is None and none.pool("a").inference_pools == ()
    # A Pool built by hand with one name has it in the list too.
    assert scope.Pool(id="x", namespace="n", inference_pool="x-ip").inference_pools == ("x-ip",)


@pytest.mark.parametrize("bad, words", [([], "empty list"), (["a", "a"], "twice"),
                                        ([{"x": 1}], "must be text")])
def test_a_wrong_inference_pool_list_is_refused(bad, words):
    with pytest.raises(scope.ClusterConfigError, match=words):
        scope.cluster_from_dict({"cluster_id": "c", "pools": [
            {"id": "a", "namespace": "n", "inference_pool": bad}]})


def test_two_pools_may_not_claim_the_same_inference_pool_through_a_list():
    with pytest.raises(scope.ClusterConfigError, match="both declare"):
        scope.cluster_from_dict({"cluster_id": "c", "pools": [
            {"id": "a", "namespace": "n", "inference_pool": ["a-ip", "shared-ip"]},
            {"id": "b", "namespace": "n", "inference_pool": "shared-ip",
             "server_label": {"name": "l", "value": "b"}}]})


def test_today_the_decode_router_is_another_pool_and_gpu_questions_stop():
    """As before the change: one InferencePool declared, the decode router not."""
    c = _cluster("pd-prod", decode_declared=False)
    b = _check(c)["pools"]["pd"]
    assert b["other_inference_pools"] == ["pd-prod-decode"]
    ps = scope.pool_scope(c, "pd", traffic=b)
    assert ps.shared_namespace and "DCGM_SELECTOR" in ps.unavailable


def test_adding_the_decode_epp_alone_is_a_setup_error():
    """The edit that does not work today: the decode EPP declared for the pool,
    its InferencePool not."""
    c = _cluster("pd-prod")
    b = _check(c)["pools"]["pd"]
    assert b["status"] == "setup_error" and b["epp_rules_stopped"]


def test_a_pool_with_two_inference_pools_gets_both_routers_and_no_setup_error():
    c = _cluster(["pd-prod", "pd-prod-decode"])
    r = _check(c, previous={"active_epps": {"pd": [PREFILL]}})
    b = r["pools"]["pd"]
    assert b["status"] != "setup_error" and not b["epp_rules_stopped"]
    assert b["other_inference_pools"] == []
    assert b["epps"] == sorted([PREFILL, DECODE])
    assert {ip["name"] for ip in b["inference_pools"]} == {"pd-prod", "pd-prod-decode"}
    assert all(ip["confirmed"] for ip in b["inference_pools"])
    # Judged per InferencePool: each router carries all of its own
    # InferencePool's traffic, so the day is not "mixed".
    assert b["status"] == "adapted"            # the decode router is new against the last run
    assert b["inference_pool_shares"]["pd-prod-decode"]["top_share"] == 1.0
    assert b["inference_pool_shares"]["pd-prod"]["top_epp"] == PREFILL
    assert not [f for f in r["cluster"]["findings"] if f["kind"] == "possible_new_pool"]
    # The next day it is the expected pair: ok.
    b2 = _check(c, previous=r)["pools"]["pd"]
    assert b2["status"] == "ok" and b2["changes"] == [] and b2["to_confirm"] == []


def test_a_pool_with_two_inference_pools_has_no_shared_namespace_and_dcgm_is_filled():
    c = _cluster(["pd-prod", "pd-prod-decode"])
    b = _check(c, previous={"active_epps": {"pd": [PREFILL, DECODE]}})["pools"]["pd"]
    ps = scope.pool_scope(c, "pd", traffic=b)
    assert not ps.shared_namespace
    assert ps.values["DCGM_SELECTOR"] == 'exported_namespace="pd-serving"'
    assert ps.values["VLLM_SELECTOR"] == 'namespace="pd-serving"'
    assert "DCGM_SELECTOR" not in ps.unavailable and "VLLM_SELECTOR" not in ps.unavailable
    assert ps.epps == tuple(sorted([PREFILL, DECODE]))
    # The server check no longer needs the label either.
    sv = traffic.infer_servers(c, traffic_result=_check(c))
    assert sv["pools"]["pd"]["shared_namespace"] is False


def test_a_split_within_one_inference_pool_is_still_mixed():
    c = _cluster(["pd-prod", "pd-prod-decode"])
    t = {**TRAFFIC, (NS, SPARE): 700_000.0}
    b = _check(c, t=t)["pools"]["pd"]
    assert b["status"] == "mixed" and not b["epp_rules_stopped"]
    assert b["epps"] == sorted([PREFILL, DECODE, SPARE])
    assert any("pd-prod" in x and "split" in x for x in b["to_confirm"])


def test_missing_traffic_on_one_router_is_cannot_tell():
    c = _cluster(["pd-prod", "pd-prod-decode"])
    t = {**TRAFFIC, (NS, DECODE): float("nan")}
    b = _check(c, t=t, previous={"active_epps": {"pd": [PREFILL]}})["pools"]["pd"]
    assert b["epp_rules_stopped"] and b["status"] == "unknown"
    assert any("missing" in x for x in b["reasons"])


def test_an_inference_pool_with_no_traffic_leaves_the_other_router_in_use():
    c = _cluster(["pd-prod", "pd-prod-decode"])
    t = {**TRAFFIC, (NS, DECODE): 0.0}
    b = _check(c, t=t, previous={"active_epps": {"pd": [PREFILL]}})["pools"]["pd"]
    assert b["epps"] == [PREFILL] and b["status"] == "ok"
    assert any("no EPP of InferencePool pd-prod-decode carried traffic" in x
               for x in b["reasons"])


def test_a_declared_pool_beside_a_two_router_pool_still_shares_the_namespace():
    other = {"id": "other", "namespace": NS, "inference_pool": "other-ip",
             "server_label": {"name": "llm_d_ai_guide", "value": "other"}}
    c = _cluster(["pd-prod", "pd-prod-decode"], extra_pools=[other])
    b = _check(c)["pools"]["pd"]
    ps = scope.pool_scope(c, "pd", traffic=b)
    assert ps.shared_namespace and "DCGM_SELECTOR" in ps.unavailable


def test_cluster_values_name_every_inference_pool():
    c = _cluster(["pd-prod", "pd-prod-decode"])
    from detectors.rule_pack import run_rules
    assert {"pd-prod", "pd-prod-decode"} <= set(run_rules.cluster_values(c))


# --- two routers per InferencePool, active-active (backlog item 3) ----------------------

DEC1, DEC2 = "pd-epp-decode-1", "pd-epp-decode-2"


def _aa_cluster(mode="active-active"):
    pool = {"id": "pd", "namespace": NS, "inference_pool": ["pd-prod", "pd-prod-decode"],
            "server_label": {"name": "llm_d_ai_guide", "value": "pd-prod"}}
    if mode:
        pool["epp_mode"] = mode
    return scope.cluster_from_dict({"cluster_id": "c", "pools": [pool], "epps": [
        {"name": PREFILL, "pool": "pd", "role": "active"},
        {"name": DEC1, "pool": "pd", "role": "active"},
        {"name": DEC2, "pool": "pd", "role": "active"}]})


AA_TRAFFIC = {(NS, PREFILL): 1_500_000.0, (NS, DEC1): 760_000.0, (NS, DEC2): 740_000.0}
AA_POOLS = {(NS, PREFILL): "pd-prod", (NS, DEC1): "pd-prod-decode",
            (NS, DEC2): "pd-prod-decode"}


def test_two_decode_routers_active_active_are_both_measured_and_ok():
    b = _check(_aa_cluster(), t=AA_TRAFFIC, p=AA_POOLS)["pools"]["pd"]
    assert (b["mode"], b["status"], b["epp_rules_stopped"]) == ("active-active", "ok", False)
    assert b["epps"] == sorted([PREFILL, DEC1, DEC2])
    assert b["router_changes"] == {"joined": [], "left": []}
    assert b["to_confirm"] == []
    # Judged inside each InferencePool: the prefill router is that one's main router.
    assert b["primary_epps"] == [PREFILL] and b["primary_epp"] == PREFILL
    shares = b["inference_pool_shares"]["pd-prod-decode"]["shares"]
    assert shares[DEC1] == pytest.approx(760 / 1500)


def test_two_decode_routers_in_one_mode_are_a_split_of_that_inference_pool():
    b = _check(_aa_cluster(mode=None), t=AA_TRAFFIC, p=AA_POOLS)["pools"]["pd"]
    assert b["mode"] == "one" and b["status"] == "mixed"
    assert b["epps"] == sorted([PREFILL, DEC1, DEC2])


def test_one_decode_router_silent_in_active_active_has_left():
    t = {**AA_TRAFFIC, (NS, DEC2): 0.0}
    b = _check(_aa_cluster(), t=t, p=AA_POOLS)["pools"]["pd"]
    assert b["status"] == "ok" and b["router_changes"]["left"] == [DEC2]
    assert b["epps"] == sorted([PREFILL, DEC1])


def test_one_mode_widens_inside_each_inference_pool():
    t = {(NS, PREFILL): 1_500_000.0, (NS, DECODE): 1_470_000.0, (NS, SPARE): 30_000.0}
    p = {(NS, PREFILL): "pd-prod", (NS, DECODE): "pd-prod-decode", (NS, SPARE): "pd-prod-decode"}
    c = _cluster(["pd-prod", "pd-prod-decode"])
    b = _check(c, t=t, p=p, previous={"active_epps": {"pd": [PREFILL, DECODE]}})["pools"]["pd"]
    assert b["status"] == "ok" and b["epps"] == sorted([PREFILL, DECODE, SPARE])
    assert b["primary_epps"] == sorted([PREFILL, DECODE]) and b["primary_epp"] is None
    assert any(f"also measured: {SPARE}" in r for r in b["reasons"])
