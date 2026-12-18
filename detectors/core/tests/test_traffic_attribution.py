"""Pool members from the EPPs' endpoint lists (issue 177 step 2).

A pods-form day whose carry says `scope_by_endpoints` takes each pool's
servers from the endpoint lists, scopes its vLLM and GPU questions by them,
and watches an unplaced InferencePool with traffic as a provisional pool.
A day without the switch is checked exactly as before. Every name, day and
number here is made up.
"""
from __future__ import annotations

import json

from detectors.core import scope, traffic
from detectors.core.replies import ReplyNotRecorded, Question
from detectors.core.tests.helpers import vector
from detectors.core.tests.test_traffic_pods import DAYS, NS, cluster, pool, router

EPP_POD = "router-a-6fd477d685-4njlx"


def ep(ip, names, ns=NS, epp_pod=EPP_POD):
    """Endpoint-list rows: one per endpoint name the EPP pod lists."""
    return [({"namespace": ns, "name": ip, "pod": epp_pod, traffic.ENDPOINT_LABEL: n}, 1.0)
            for n in names]


def gate(day=DAYS[1], carry=None):
    c = dict(carry or traffic.empty_carry(day))
    c[traffic.SCOPE_BY_ENDPOINTS] = True
    return c


def run(c, routers, endpoints, carry):
    tr = [row for r in routers for row in r[0]]
    rd = [row for r in routers for row in r[1]]
    return traffic.check_traffic(c, vector(tr), [vector([]), vector(rd)], form="pods",
                                 carry=carry, endpoints=endpoints)


def two_pools():
    return cluster(pool("pool-a", inference_pool="ip-a"), pool("pool-b", inference_pool="ip-b"))


ROUTERS = (router("router-a", "ip-a", 100), router("router-b", "ip-b", 50))


# --- endpoint_servers_by_ip ------------------------------------------------------------

def test_pod_names_are_used_and_a_rank_suffix_is_dropped():
    rows = ep("ip-a", ["srv-a-0", "srv-a-1-rank-0", "srv-a-1-rank-1"])
    got = traffic.endpoint_servers_by_ip(rows)
    assert got[(NS, "ip-a")]["state"] == "usable"
    assert got[(NS, "ip-a")]["servers"] == ["srv-a-0", "srv-a-1"]


def test_ip_addresses_or_a_mixed_list_make_the_list_unusable():
    got = traffic.endpoint_servers_by_ip(ep("ip-a", ["192.0.2.10:8000"])
                                         + ep("ip-b", ["srv-b-0", "Not A Pod"]))
    assert got[(NS, "ip-a")]["state"] == "unusable"
    assert "IP addresses" in got[(NS, "ip-a")]["why"]
    assert got[(NS, "ip-b")]["state"] == "unusable"
    assert "other names" in got[(NS, "ip-b")]["why"]
    assert got[(NS, "ip-b")]["servers"] == []


def test_the_list_is_the_union_over_epp_pods_and_needs_an_inference_pool_name():
    rows = ep("ip-a", ["srv-a-0"]) + ep("ip-a", ["srv-a-1"], epp_pod="router-a-6fd477d685-x2k9q")
    rows += [({"namespace": NS, "pod": EPP_POD, traffic.ENDPOINT_LABEL: "srv-z-0"}, 1.0)]
    got = traffic.endpoint_servers_by_ip(rows)
    assert got == {(NS, "ip-a"): {"state": "usable", "servers": ["srv-a-0", "srv-a-1"],
                                  "shapes": {"pod": 2}, "why": None}}


# --- the gate --------------------------------------------------------------------------

def test_without_the_carry_switch_the_result_is_exactly_as_before():
    c = two_pools()
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"]))
    before = run(c, ROUTERS, None, traffic.empty_carry(DAYS[1]))
    after = run(c, ROUTERS, lists, traffic.empty_carry(DAYS[1]))
    assert json.dumps(after, sort_keys=True) == json.dumps(before, sort_keys=True)
    assert "servers_from" not in after["pools"]["pool-a"]
    assert "endpoint_lists" not in after["cluster"]


def test_with_the_switch_but_no_reply_no_block_key_is_added():
    c = two_pools()
    miss = ReplyNotRecorded(Question(tool="extra", label="x", query=traffic.ENDPOINTS_QUERY),
                            "no saved reply")
    got = run(c, ROUTERS, miss, gate())
    plain = run(c, ROUTERS, None, traffic.empty_carry(DAYS[1]))
    assert got["pools"] == plain["pools"]
    assert got["cluster"]["endpoint_lists"] == {"status": "reply not recorded"}


def test_the_legacy_form_ignores_the_endpoint_lists():
    c = two_pools()
    tr = vector([({"namespace": NS, traffic.EPP_LABEL: "router-a"}, 10.0)])
    pools = vector([({"namespace": NS, traffic.EPP_LABEL: "router-a", "name": "ip-a"}, 1.0)])
    a = traffic.check_traffic(c, tr, [pools], endpoints=vector(ep("ip-a", ["srv-a-0"])))
    b = traffic.check_traffic(c, tr, [pools])
    assert a == b


# --- attribution -----------------------------------------------------------------------

def test_a_pool_takes_its_servers_from_the_lists_all_or_nothing():
    c = two_pools()
    lists = vector(ep("ip-a", ["srv-a-0", "srv-a-1-rank-1"]) + ep("ip-b", ["192.0.2.1:8000"]))
    got = run(c, ROUTERS, lists, gate())
    a, b = got["pools"]["pool-a"], got["pools"]["pool-b"]
    assert a["servers_from"] == "endpoint_lists"
    assert a["endpoint_servers"] == ["srv-a-0", "srv-a-1"]
    assert b["servers_from"] == "label"
    assert "IP addresses" in b["servers_why"] and "endpoint_servers" not in b
    assert got["cluster"]["endpoint_lists"]["status"] == "ok"


def test_an_inference_pool_with_no_list_makes_its_pool_label_based():
    c = two_pools()
    got = run(c, ROUTERS, vector(ep("ip-a", ["srv-a-0"])), gate())
    assert got["pools"]["pool-b"]["servers_from"] == "label"
    assert got["pools"]["pool-b"]["servers_why"] == \
        "no EPP gave an endpoint list for InferencePool ip-b"


def test_a_stopped_pool_is_scoped_by_label_so_the_list_agrees():
    c = two_pools()
    quiet = (router("router-a", "ip-a", 0), router("router-b", "ip-b", 50))
    got = run(c, quiet, vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"])), gate())
    a = got["pools"]["pool-a"]
    assert a["epp_rules_stopped"] and a["servers_from"] == "label"
    assert "EPP rules stopped" in a["servers_why"]


# --- scope -----------------------------------------------------------------------------

def test_scope_uses_the_listed_pods_in_any_namespace_and_escapes_them():
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    block = {"servers_from": "endpoint_lists", "endpoint_servers": ["srv.a-0", "srv-a-1"]}
    ps = scope.pool_scope(c, "pool-a", traffic=block)
    assert ps.values["VLLM_SELECTOR"] == 'namespace="ns1", pod=~"srv-a-1|srv\\\\.a-0"'
    assert ps.values["DCGM_SELECTOR"] == \
        'exported_namespace="ns1", exported_pod=~"srv-a-1|srv\\\\.a-0"'
    assert ps.server_label_source == "not_needed"
    assert ps.as_dict()["servers_from"] == "endpoint_lists"


def test_scope_with_one_pod_and_several_pools_in_the_namespace():
    c = two_pools()
    block = {"servers_from": "endpoint_lists", "endpoint_servers": ["srv-a-0"]}
    ps = scope.pool_scope(c, "pool-a", traffic=block)
    assert ps.values["VLLM_SELECTOR"] == 'namespace="ns1", pod="srv-a-0"'
    assert ps.values["DCGM_SELECTOR"] == 'exported_namespace="ns1", exported_pod="srv-a-0"'
    assert ps.shared_namespace


def test_scope_falls_back_to_the_label_and_old_manifests_stay_the_same():
    c = two_pools()
    ps = scope.pool_scope(c, "pool-a", traffic={"servers_from": "label", "servers_why": "w"})
    assert "VLLM_SELECTOR" in ps.unavailable
    assert ps.as_dict()["servers_why"] == "w"
    plain = scope.pool_scope(c, "pool-a").as_dict()
    assert "servers_from" not in plain and "servers_why" not in plain
    assert "provisional_pool" not in plain


def test_cluster_from_dict_reads_provisional_pools_and_refuses_a_clash():
    doc = {"cluster_id": "c1", "pools": [pool("pool-a")],
           "provisional_pools": [{"id": "ip-new", "namespace": NS, "inference_pool": "ip-new"}]}
    c = scope.cluster_from_dict(doc)
    assert c.pool_ids() == ["pool-a"]
    assert c.watched_pool_ids() == ["pool-a", "ip-new"]
    assert c.is_provisional("ip-new") and c.pool("ip-new").inference_pools == ("ip-new",)
    assert c.pools_in_namespace(NS) == [c.pool("pool-a")]
    doc["provisional_pools"].append({"id": "pool-a", "namespace": NS, "inference_pool": "x"})
    try:
        scope.cluster_from_dict(doc)
    except scope.ClusterConfigError as exc:
        assert "already a pool's id" in str(exc)
    else:
        raise AssertionError("a clash must be refused")


def test_a_provisional_pool_without_a_list_has_no_selector():
    c = scope.cluster_from_dict({"cluster_id": "c1", "pools": [pool("pool-a")],
                                 "provisional_pools": [{"id": "ip-new", "namespace": NS,
                                                        "inference_pool": "ip-new"}]})
    ps = scope.pool_scope(c, "ip-new", traffic={})
    assert "VLLM_SELECTOR" in ps.unavailable and "DCGM_SELECTOR" in ps.unavailable
    assert ps.shared_namespace and ps.as_dict()["provisional_pool"] is True


# --- infer_servers ---------------------------------------------------------------------

def counts(*pairs):
    return vector([({"namespace": NS, traffic.DEFAULT_SERVER_LABEL: v}, n) for v, n in pairs])


def test_infer_servers_takes_members_from_the_lists_with_no_label_note():
    c = two_pools()
    result = run(c, ROUTERS, vector(ep("ip-a", ["srv-a-0", "srv-a-1"])), gate())
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 3), ("other", 1)),
                               traffic_result=result)
    a = sv["pools"]["pool-a"]
    assert a["servers"] == ["srv-a-0", "srv-a-1"]
    assert a["servers_counted"] == 2 and a["servers_counted_by_label"] == 3
    assert a["servers_from"] == "endpoint_lists"
    assert not any("inferred, not confirmed" in n or "cannot be inferred" in n
                   for n in a["notes"])
    # Pool b keeps today's label rules and says why.
    assert sv["pools"]["pool-b"]["servers_from"] == "label"
    assert any("inferred, not confirmed" in n for n in sv["pools"]["pool-b"]["notes"])
    # Router b gave no endpoint list for ip-b, so the server no pool claims
    # by label is not placed (issue 177 Rule 2): not a stray, and no card.
    plain = traffic.infer_servers(c, by_label=counts(("ip-a", 3), ("other", 1)),
                                  traffic_result=run(c, ROUTERS, None, traffic.empty_carry(None)))
    assert [u["label_value"] for u in plain["unassigned"]] == ["other"]
    assert "unrouted" not in plain
    assert sv["unassigned"] == []
    np = sv["unrouted"]["namespaces"][NS]
    assert np["state"] == "not_placed" and np["servers"] == 1 and np["label_values"] == ["other"]
    assert np["epps"] == [{"epp": "router-b", "why": "gave no endpoint list for InferencePool ip-b"}]
    assert sv["inputs"]["endpoint_lists"] == "ok"


def test_a_pod_in_two_pools_lists_is_in_two_pools():
    c = two_pools()
    lists = vector(ep("ip-a", ["srv-x-0", "srv-a-0"]) + ep("ip-b", ["srv-x-0"]))
    sv = traffic.infer_servers(c, by_label=counts(), traffic_result=run(c, ROUTERS, lists, gate()))
    assert [(t["pod"], t["pools"]) for t in sv["in_two_pools"]] == \
        [("srv-x-0", ["pool-a", "pool-b"])]


def test_servers_an_endpoint_list_places_are_not_reported_by_label():
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-new", ["srv-n-0", "srv-n-1"]))
    result = run(c, (router("router-a", "ip-a", 100), NEW), lists, gate())
    assert result["pools"]["pool-a"]["other_inference_pools"] == ["ip-new"]
    pods = vector([({"namespace": NS, "pod": p, traffic.DEFAULT_SERVER_LABEL: v}, 1)
                   for p, v in (("srv-n-0", "ip-new"), ("srv-n-1", "ip-new"),
                                ("srv-q-0", "ip-q"))])
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 1), ("ip-new", 2)),
                               server_pods=pods, traffic_result=result)
    # Every pool and InferencePool with traffic in ns1 is scoped by a list:
    # no count row is reported; the pod no list names is unrouted (issue 177
    # Rule 2): a footnote, not a card.
    assert sv["unassigned"] == []
    assert sv["unrouted"]["namespaces"][NS] == {"state": "unrouted", "pods": ["srv-q-0"]}
    assert sv["provisional_pools"]["ip-new"]["servers"] == ["srv-n-0", "srv-n-1"]
    assert sv["pools"]["pool-a"]["servers_counted_by_label"] == 1
    # Without the lists the same day reports the label rows as before.
    plain = traffic.infer_servers(
        c, by_label=counts(("ip-a", 1), ("ip-new", 2)), server_pods=pods,
        traffic_result=run(c, (router("router-a", "ip-a", 100), NEW), None,
                           traffic.empty_carry(DAYS[1])))
    assert any(u["label_value"] == "ip-new" and u["pod"] is None for u in plain["unassigned"])


def test_recorded_sources_adds_the_endpoint_list_only_when_recorded():
    class Saved:
        def __init__(self, texts):
            self.texts = texts

        def find_text(self, text, moment):
            return {} if text in self.texts else None

    def ask(key, label, text):
        return {"key": key}

    _f, got = traffic.recorded_sources(Saved({traffic.POD_TRAFFIC_QUERY}), "m", ask=ask)
    assert "endpoints" not in got
    _f, got = traffic.recorded_sources(
        Saved({traffic.POD_TRAFFIC_QUERY, traffic.ENDPOINTS_QUERY}), "m", ask=ask)
    assert got["endpoints"] == {"key": "endpoints"}
    _f, got = traffic.recorded_sources(object(), "m", ask=ask)   # a live client
    assert "endpoints" not in got
    assert traffic.ENDPOINTS_QUERY in traffic.all_traffic_texts()


# --- provisional pools -----------------------------------------------------------------

NEW = router("router-n", "ip-new", 30)


def test_an_unplaced_inference_pool_with_traffic_is_a_provisional_pool():
    c = two_pools()
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"]) + ep("ip-new", ["srv-n-0"]))
    got = run(c, (*ROUTERS, NEW), lists, gate())
    assert set(got["pools"]) == {"pool-a", "pool-b"}
    blk = got["provisional_pools"]["ip-new"]
    assert blk["provisional_pool"] is True and blk["inference_pool"] == "ip-new"
    assert blk["since"] == DAYS[1] and blk["status"] == "ok"
    assert blk["endpoint_servers"] == ["srv-n-0"] and blk["epps"] == ["router-n"]
    assert blk["provisional"] is False     # rule d's other meaning stays apart
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "ip-new")
    assert row["pool"] is None and row["provisional_pool"] == "ip-new"
    assert "ip-new" not in got["discovery"]["active_epps"]
    assert "ip-new" not in got["discovery"]["pool_share"]
    msg = next(f for f in got["cluster"]["findings"] if f["kind"] == "possible_new_pool")
    assert "Watched from today as provisional pool ip-new" in msg["message"]
    # The declared pools still see it as an InferencePool no pool claims.
    assert got["pools"]["pool-a"]["other_inference_pools"] == ["ip-new"]
    assert "endpoint lists" in " ".join(got["pools"]["pool-a"]["reasons"])


def test_a_name_clash_gets_the_namespace_in_front():
    c = cluster(pool("ip-new", inference_pool="ip-a"), pool("pool-b", inference_pool="ip-b"))
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"]) + ep("ip-new", ["srv-n-0"]))
    got = run(c, (*ROUTERS, NEW), lists, gate())
    assert list(got["provisional_pools"]) == ["ns1-ip-new"]


def test_no_provisional_pool_in_a_namespace_with_no_declared_pool():
    c = two_pools()
    far = router("router-n", "ip-far", 30, ns="ns9")
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-far", ["srv-n-0"], ns="ns9"))
    got = run(c, (*ROUTERS, far), lists, gate())
    assert "provisional_pools" not in got
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "ip-far")
    assert "no declared pool is in namespace ns9" in row["unwatched_why"]
    assert "A6, A7" in row["unwatched_why"]


def test_no_provisional_pool_for_a_stem_match_or_an_unusable_list():
    c = two_pools()
    stem = router("router-n", "ip-a-decode", 30)
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-a-decode", ["srv-n-0"]))
    got = run(c, (*ROUTERS, stem), lists, gate())
    assert "provisional_pools" not in got
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "ip-a-decode")
    assert "pool-a" in row["unwatched_why"]
    lists = vector(ep("ip-new", ["192.0.2.3:8000"]))
    got = run(c, (*ROUTERS, NEW), lists, gate())
    assert "provisional_pools" not in got
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "ip-new")
    assert "not usable" in row["unwatched_why"]


def test_a_waiting_inference_pool_is_watched_from_its_first_day():
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    carry = traffic.empty_carry(DAYS[1])
    carry["serving_ips"] = {f"{NS}/ip-a": {"pool": "pool-a", "traffic": 10.0}}
    carry["served_models"] = {"pool-a": {"models": ["m-1"], "day": DAYS[0]}}
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-new", ["srv-n-0"]))
    # pool-a still serves: the new one waits a day for it, but it carries
    # traffic, so it is watched as a provisional pool from today.
    got = run(c, (router("router-a", "ip-a", 10), NEW), lists, gate(carry=carry))
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "ip-new")
    assert row["rule"] == "waiting" and row["provisional_pool"] == "ip-new"
    assert "unwatched_why" not in row
    assert got["provisional_pools"]["ip-new"]["endpoint_servers"] == ["srv-n-0"]
    # The next day pool-a takes it over (rule b): the entry goes.
    c2 = traffic.carry_of(got, gate(carry=carry), DAYS[2], from_day=DAYS[1])
    assert c2["provisional_pools"][f"{NS}/ip-new"]["pool"] == "ip-new"
    d2 = run(c, (router("router-a", "ip-a", 0), NEW), lists, gate(DAYS[2], c2))
    assert next(r for r in d2["cluster"]["inference_pools"]
                if r["name"] == "ip-new")["rule"] == "b"
    assert "provisional_pools" not in d2
    assert traffic.carry_of(d2, c2, DAYS[3], from_day=DAYS[2])["provisional_pools"] == {}


def lost_routers(*ips):
    """A carry where each pool's InferencePool carried traffic yesterday."""
    carry = traffic.empty_carry(DAYS[1])
    carry["serving_ips"] = {f"{NS}/{ip}": {"pool": pid, "traffic": 10.0} for pid, ip in ips}
    carry["served_models"] = {pid: {"models": ["m-1"], "day": DAYS[0]} for pid, _ip in ips}
    return gate(carry=carry)


def test_two_unplaced_inference_pools_give_no_pool_their_servers():
    c = two_pools()
    today = (router("router-a", "ip-a", 0), router("router-b", "ip-b", 0),
             router("router-x", "ip-x", 40), router("router-y", "ip-y", 20))
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"])
                   + ep("ip-x", ["srv-x-0", "srv-x-1"]) + ep("ip-y", ["srv-y-0"]))
    got = run(c, today, lists, lost_routers(("pool-a", "ip-a"), ("pool-b", "ip-b")))
    for pid in ("pool-a", "pool-b"):
        blk = got["pools"][pid]
        assert blk["servers_from"] == "label" and "endpoint_servers" not in blk
        assert "cannot tell which unplaced InferencePool" in blk["servers_why"]
        ps = scope.pool_scope(c, pid, traffic=blk)
        assert "srv-x-0" not in json.dumps(ps.as_dict())


def test_a_renamed_router_and_a_new_model_on_one_day_stay_by_label():
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    today = (router("router-a", "ip-a", 0), router("router-a2", "ip-a2", 40),
             router("router-z", "ip-z", 20))
    lists = vector(ep("ip-a2", ["srv-a-0"]) + ep("ip-z", ["srv-z-0"]))
    got = run(c, today, lists, lost_routers(("pool-a", "ip-a")))
    blk = got["pools"]["pool-a"]
    assert blk["servers_from"] == "label"
    assert "ip-a2 + ip-z" in blk["servers_why"]


def test_one_unplaced_inference_pool_with_one_candidate_gives_its_servers():
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    today = (router("router-a", "ip-a", 0), router("router-a2", "ip-a2", 40, model="m-9"))
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-a2", ["srv-a2-0"]))
    got = run(c, today, lists, lost_routers(("pool-a", "ip-a")))
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "ip-a2")
    assert row["rule"] == "d" and row["candidates"] == ["pool-a"]
    assert got["pools"]["pool-a"]["endpoint_servers"] == ["srv-a-0", "srv-a2-0"]


def test_without_the_gate_there_is_no_provisional_pool():
    c = two_pools()
    lists = vector(ep("ip-new", ["srv-n-0"]))
    got = run(c, (*ROUTERS, NEW), lists, traffic.empty_carry(DAYS[1]))
    assert "provisional_pools" not in got
    assert "Possible new pool; not watched" in next(
        f for f in got["cluster"]["findings"] if f["kind"] == "possible_new_pool")["message"]


def test_pool_block_and_result_block_find_a_provisional_pool():
    c = two_pools()
    got = run(c, (*ROUTERS, NEW), vector(ep("ip-new", ["srv-n-0"])), gate())
    assert traffic.pool_block(got, "ip-new")["provisional_pool"] is True
    assert traffic.result_block(got, "ip-new")["inference_pool"] == "ip-new"
    gone = traffic.pool_block(got, "ip-gone")
    assert gone["epp_rules_stopped"] and "not in this check" in gone["reasons"][0]


# --- the carry -------------------------------------------------------------------------

def test_the_carry_keeps_the_name_while_quiet_and_drops_it_once_placed():
    c = two_pools()
    lists = vector(ep("ip-new", ["srv-n-0"]))
    d1 = run(c, (*ROUTERS, NEW), lists, gate(DAYS[1]))
    c2 = traffic.carry_of(d1, gate(DAYS[1]), DAYS[2], from_day=DAYS[1])
    assert traffic.SCOPE_BY_ENDPOINTS not in c2
    assert c2["provisional_pools"] == {f"{NS}/ip-new": {"pool": "ip-new", "since": DAYS[1],
                                                         "last_seen": DAYS[1]}}
    # Quiet day: it carries nothing; the name stays.
    d2 = run(c, ROUTERS, lists, gate(DAYS[2], c2))
    c3 = traffic.carry_of(d2, c2, DAYS[3], from_day=DAYS[2])
    assert c3["provisional_pools"] == c2["provisional_pools"]
    # Back with traffic: the same name, the first day kept.
    d3 = run(c, (*ROUTERS, NEW), lists, gate(DAYS[3], c3))
    assert d3["provisional_pools"]["ip-new"]["since"] == DAYS[1]
    # cluster.yaml declares it (rule a): the entry goes.
    named = cluster(pool("pool-a", inference_pool="ip-a"), pool("pool-b", inference_pool="ip-b"),
                    pool("pool-n", inference_pool="ip-new"))
    d4 = run(named, (*ROUTERS, NEW), lists, gate(DAYS[3], c3))
    assert "provisional_pools" not in d4
    assert traffic.carry_of(d4, c3, None, from_day=DAYS[3])["provisional_pools"] == {}


def test_a_carry_without_provisional_pools_has_no_key_and_old_carries_load():
    c = two_pools()
    d1 = run(c, ROUTERS, None, traffic.empty_carry(DAYS[1]))
    assert "provisional_pools" not in traffic.carry_of(d1, None, DAYS[2], from_day=DAYS[1])
    old = traffic.empty_carry(DAYS[1])
    assert "provisional_pools" not in old
    got = run(c, (*ROUTERS, NEW), vector(ep("ip-new", ["srv-n-0"])), gate(carry=old))
    assert list(got["provisional_pools"]) == ["ip-new"]


# --- issue 177 step 3: servers in no endpoint list (Rule 2) -------------------------------

ONE_POOL = (router("router-a", "ip-a", 100),)


def one_pool_day(lists_rows):
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    return c, run(c, ONE_POOL, vector(lists_rows), gate())


def test_pods_in_no_list_are_unrouted_when_every_epp_gave_a_usable_list():
    c, result = one_pool_day(ep("ip-a", ["srv-a-0", "srv-a-1"]))
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 3)), traffic_result=result,
                               seen_pods={NS: ["srv-a-0", "srv-a-1", "srv-old-0"]})
    assert sv["unassigned"] == [] and sv["in_two_pools"] == []
    assert sv["unrouted"]["namespaces"] == {NS: {"state": "unrouted", "pods": ["srv-old-0"]}}
    # Nothing in no list: nothing to say.
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result,
                               seen_pods={NS: ["srv-a-0", "srv-a-1"]})
    assert sv["unrouted"] == {"namespaces": {}}


def test_no_pod_names_for_the_day_says_names_not_known():
    c, result = one_pool_day(ep("ip-a", ["srv-a-0"]))
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result)
    assert sv["unrouted"]["namespaces"][NS]["state"] == "names_not_known"
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result,
                               seen_pods={"ns-other": ["x"]})
    assert sv["unrouted"]["namespaces"][NS]["state"] == "names_not_known"


def test_an_epp_with_no_list_makes_its_namespace_not_placed():
    """A second router in the namespace carried nothing and gave no list
    (the endpoint report says so): the pod in no list is not placed."""
    c = cluster(pool("pool-a", inference_pool="ip-a"))
    result = run(c, (*ONE_POOL, router("router-z", "ip-a", 0)), vector(ep("ip-a", ["srv-a-0"])),
                 gate())
    report = {"status": "ok", "epps": [
        {"namespace": NS, "epp": "router-a", "state": "listed"},
        {"namespace": NS, "epp": "router-z", "state": "no_list"}]}
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result,
                               endpoints=report, seen_pods={NS: ["srv-a-0", "srv-q-0"]})
    entry = sv["unrouted"]["namespaces"][NS]
    assert entry["state"] == "not_placed" and entry["pods"] == ["srv-q-0"]
    assert entry["epps"] == [{"epp": "router-z", "why": "gave no endpoint list"}]
    assert sv["unassigned"] == []
    # Without the report, every EPP's InferencePool has a usable list.
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result,
                               seen_pods={NS: ["srv-a-0", "srv-q-0"]})
    assert sv["unrouted"]["namespaces"][NS] == {"state": "unrouted", "pods": ["srv-q-0"]}


def test_an_unusable_list_makes_its_namespace_not_placed():
    c = two_pools()
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["192.0.2.7:8000"]))
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 1), ("old-chat", 2)),
                               traffic_result=run(c, ROUTERS, lists, gate()))
    entry = sv["unrouted"]["namespaces"][NS]
    assert entry["state"] == "not_placed" and entry["servers"] == 2
    assert entry["label_values"] == ["old-chat"]
    assert entry["epps"][0]["epp"] == "router-b"
    assert "IP addresses" in entry["epps"][0]["why"]
    assert sv["unassigned"] == []


def test_a_pool_counted_by_label_for_another_reason_keeps_todays_rows_without_pod_names():
    """Every EPP gave a usable list, but two unplaced InferencePools (several
    candidates, Rule 3) leave the pools by label: the namespace is not
    scoped by the lists. With the day's pod names, a pod in some list is
    routed (no card) and a pod in no list is a footnote; without them the
    count rows are today's."""
    c = two_pools()
    today = (router("router-a", "ip-a", 0), router("router-b", "ip-b", 0),
             router("router-x", "ip-x", 40), router("router-y", "ip-y", 20))
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"])
                   + ep("ip-x", ["srv-x-0"]) + ep("ip-y", ["srv-y-0"]))
    result = run(c, today, lists, lost_routers(("pool-a", "ip-a"), ("pool-b", "ip-b")))
    sv = traffic.infer_servers(c, by_label=counts(("old-chat", 2)), traffic_result=result,
                               seen_pods={NS: ["srv-x-0", "srv-q-0"]})
    assert sv["unassigned"] == []
    assert sv["unrouted"] == {"namespaces": {NS: {"state": "unrouted", "pods": ["srv-q-0"]}}}
    sv = traffic.infer_servers(c, by_label=counts(("old-chat", 2)), traffic_result=result)
    assert [u["label_value"] for u in sv["unassigned"]] == ["old-chat"]
    assert sv["unrouted"] == {"namespaces": {}}

def test_a_routed_pod_of_a_stem_matched_inference_pool_gets_no_card():
    """A new InferencePool whose name stem matches pool a's is not placed
    yet (pick-up adds it), so the namespace is not scoped by the lists. Its
    pod is in its usable list: routed, so no server-in-no-pool row."""
    c = cluster(pool("pool-a", inference_pool="chat"))
    routers = (router("router-a", "chat", 100), router("router-n", "chat-decode", 30))
    lists = vector(ep("chat", ["srv-a-0"]) + ep("chat-decode", ["srv-n-0"]))
    result = run(c, routers, lists, gate())
    row = next(r for r in result["cluster"]["inference_pools"] if r["name"] == "chat-decode")
    assert not row.get("pool") and not row.get("provisional_pool")
    sv = traffic.infer_servers(c, by_label=counts(("chat", 1), ("chat-decode", 1)),
                               traffic_result=result, seen_pods={NS: ["srv-a-0", "srv-n-0"]})
    assert sv["unassigned"] == [] and sv["unrouted"] == {"namespaces": {}}
    # A pod in no list there is a footnote.
    sv = traffic.infer_servers(c, by_label=counts(("chat", 1), ("chat-decode", 1)),
                               traffic_result=result,
                               seen_pods={NS: ["srv-a-0", "srv-n-0", "srv-q-0"]})
    assert sv["unassigned"] == []
    assert sv["unrouted"]["namespaces"][NS] == {"state": "unrouted", "pods": ["srv-q-0"]}

def test_an_unusable_list_from_an_epp_with_no_traffic_row_makes_its_namespace_not_placed():
    """A second router's list (for an InferencePool no traffic row names)
    gives IP addresses: its pods are not strays and not waste."""
    c, result = one_pool_day(ep("ip-a", ["srv-a-0"]) + ep("ip-q", ["192.0.2.7:8000"],
                                                             epp_pod="router-q-0"))
    assert not any("ip-q" in (r.get("inference_pools") or [])
                   for r in result["cluster"]["epps"])
    report = {"status": "ok", "epps": [
        {"namespace": NS, "epp": "router-a", "state": "listed", "inference_pools": ["ip-a"]}],
        "unmatched": [{"namespace": NS, "inference_pool": "ip-q", "epp_pod": "router-q-0",
                       "epp_app": None}]}
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result,
                               endpoints=report, seen_pods={NS: ["srv-a-0", "srv-q-0"]})
    entry = sv["unrouted"]["namespaces"][NS]
    assert entry["state"] == "not_placed"
    assert entry["epps"][0]["epp"] == "router-q-0"
    assert "InferencePool ip-q that is not usable" in entry["epps"][0]["why"]
    # With no report, the InferencePool is named instead of its EPP.
    sv = traffic.infer_servers(c, by_label=counts(("ip-a", 2)), traffic_result=result,
                               seen_pods={NS: ["srv-a-0", "srv-q-0"]})
    assert sv["unrouted"]["namespaces"][NS]["state"] == "not_placed"
    assert sv["unrouted"]["namespaces"][NS]["epps"][0]["epp"] == "(of InferencePool ip-q)"


def test_a_label_day_has_no_unrouted_key_and_the_same_rows():
    c = two_pools()
    result = run(c, ROUTERS, None, traffic.empty_carry(DAYS[1]))
    sv = traffic.infer_servers(c, by_label=counts(("old-chat", 2)), traffic_result=result,
                               seen_pods={NS: ["srv-q-0"]})
    assert "unrouted" not in sv
    assert [u["label_value"] for u in sv["unassigned"]] == ["old-chat"]


def test_rows_from_the_lists_say_so():
    c = two_pools()
    lists = vector(ep("ip-a", ["srv-x-0"]) + ep("ip-b", ["srv-x-0"]))
    sv = traffic.infer_servers(c, by_label=counts(), traffic_result=run(c, ROUTERS, lists, gate()))
    assert [t.get("from") for t in sv["in_two_pools"]] == ["endpoint_lists"]


def test_a_pod_in_two_inference_pools_of_pools_counted_by_label_is_in_two_pools():
    """Pool a has a second InferencePool whose list is unusable, so pool a is
    counted by label; its usable list still names a pod pool b lists."""
    c = cluster(pool("pool-a", inference_pool=["ip-a", "ip-a2"]),
                pool("pool-b", inference_pool="ip-b"))
    routers = (router("router-a", "ip-a", 100), router("router-a2", "ip-a2", 10),
               router("router-b", "ip-b", 50))
    lists = vector(ep("ip-a", ["srv-x-0"]) + ep("ip-a2", ["192.0.2.9:8000"])
                   + ep("ip-b", ["srv-x-0", "srv-b-0"]))
    result = run(c, routers, lists, gate())
    assert result["pools"]["pool-a"]["servers_from"] == "label"
    sv = traffic.infer_servers(c, by_label=counts(), traffic_result=result)
    assert [(t["pod"], t["pools"], t["from"]) for t in sv["in_two_pools"]] == \
        [("srv-x-0", ["pool-a", "pool-b"], "endpoint_lists")]


def test_several_stem_matches_give_no_provisional_pool():
    c = cluster(pool("pool-a", inference_pool="chat"), pool("pool-b", inference_pool="chat-decode"))
    routers = (router("router-a", "chat", 100), router("router-b", "chat-decode", 50),
               router("router-n", "chat-prefill", 30))
    lists = vector(ep("chat", ["srv-a-0"]) + ep("chat-decode", ["srv-b-0"])
                   + ep("chat-prefill", ["srv-n-0"]))
    got = run(c, routers, lists, gate())
    assert "provisional_pools" not in got
    row = next(r for r in got["cluster"]["inference_pools"] if r["name"] == "chat-prefill")
    assert row["unwatched_why"] == ("its name stem matches several pools' InferencePools "
                                    "(pool-a, pool-b): which one is your call")
    msg = next(f for f in got["cluster"]["findings"] if f["kind"] == "possible_new_pool")
    assert "provisional_pool" not in msg


def test_a_finding_with_several_candidates_has_no_provisional_pool():
    c = two_pools()
    today = (router("router-a", "ip-a", 0), router("router-b", "ip-b", 0),
             router("router-x", "ip-x", 40))
    lists = vector(ep("ip-a", ["srv-a-0"]) + ep("ip-b", ["srv-b-0"]) + ep("ip-x", ["srv-x-0"]))
    got = run(c, today, lists, lost_routers(("pool-a", "ip-a"), ("pool-b", "ip-b")))
    f = next(f for f in got["cluster"]["findings"] if f["kind"] == "possible_new_pool")
    assert f["provisional_for"] == ["pool-a", "pool-b"] and "provisional_pool" not in f
