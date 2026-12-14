"""Routers with no app_kubernetes_io_name that share a scrape job (issue #26). Made-up names.

Several EPPs in one namespace carry no app label, and two of them share each
scrape `job`, so neither label tells them apart. Another label does (here
the router's gateway label), and cluster.yaml declares it as each EPP's
`match:`. The shared traffic question gives the namespace one number; the
per-router traffic question (per job and pod) splits it, and each EPP is
then checked by its declared name. A day saved before that question existed
says it cannot tell, and why, instead of calling cluster.yaml wrong.
"""
from __future__ import annotations

import copy
import json

import pytest

from detectors.core import scope, traffic
from detectors.core.tests.helpers import MOMENT, traffic_body, vector

NS = "elm-serving"
GW = "llm_d_router_gateway"
#: EPP -> (its InferencePool, its stage); two EPPs share each stage's job.
ROUTERS = {"elm-a-epp": ("elm-a", "prefill"), "elm-b-epp": ("elm-b", "prefill"),
           "elm-a-decode-epp": ("elm-a-decode", "decode"),
           "elm-b-decode-epp": ("elm-b-decode", "decode")}
REQUESTS = {"elm-a-epp": 600.0, "elm-b-epp": 400.0,
            "elm-a-decode-epp": 600.0, "elm-b-decode-epp": 400.0}


def doc(mode="active-active", label=GW, routers=ROUTERS):
    return {"cluster_id": "madeup",
            "pools": [{"id": "elm", "namespace": NS, "epp_mode": mode,
                       "inference_pool": [ip for ip, _ in routers.values()]}],
            "epps": [{"name": n, "pool": "elm", "role": "active",
                      "match": {"label": label, "value": n}} for n in routers]}


def pod(n, i=1):
    return f"{n}-5d9c7b6f4-x{i}"


def job(n):
    return f"{NS}/coord-epp-{ROUTERS[n][1]}"


def replies(requests=REQUESTS, extra_router_rows=()):
    """(traffic, [which-pool, ready-servers], per-router traffic)."""
    t = traffic_body({(NS, None): sum(v for v in requests.values() if v is not None)})
    p = vector([({"namespace": NS, "name": ip}, 1) for ip, _ in ROUTERS.values()])
    fb = vector([({"__name__": "llm_d_epp_ready_endpoints", "namespace": NS,
                   "name": ROUTERS[n][0], GW: n, "job": job(n), "pod": pod(n)}, 2)
                 for n in ROUTERS])
    rows = [({"namespace": NS, "job": job(n), "pod": pod(n)},
             "NaN" if v is None else v) for n, v in requests.items()]
    return t, [p, fb], vector(rows + list(extra_router_rows))


def check(d=None, **kw):
    c = scope.cluster_from_dict(copy.deepcopy(d or doc()))
    t, pools, rt = replies(**kw)
    return c, traffic.check_traffic(c, t, pools, router_traffic=rt)["pools"]["elm"]


def test_each_router_is_told_apart_by_its_declared_label_and_asked_together():
    c, b = check()
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["epps"] == sorted(ROUTERS)
    assert b["epp_match"] == {"label": GW, "values": sorted(ROUTERS),
                              "source": "cluster.yaml", "confirmed": True}
    assert b["traffic"] == REQUESTS
    sc = scope.pool_scope(c, "elm", traffic=b)
    assert sc.values["EPP_SELECTOR"] == f'{GW}=~"' + "|".join(sorted(ROUTERS)) + '"'
    assert any("told apart by llm_d_router_gateway=elm-a-epp" in r for r in b["reasons"])


def test_a_day_with_no_per_router_reply_cannot_tell_and_says_why():
    c = scope.cluster_from_dict(doc())
    t, pools, _rt = replies()
    b = traffic.check_traffic(c, t, pools)["pools"]["elm"]
    assert b["status"] == "unknown" and b["epp_rules_stopped"]
    why = " ".join(b["reasons"])
    assert "traffic is one number for all of them" in why
    assert "no per-router traffic reply" in why


def test_the_question_is_asked_only_when_it_can_help():
    c = scope.cluster_from_dict(doc())
    t, _pools, _rt = replies()
    assert traffic.wants_router_traffic(c, t)
    # one declared match: nothing to split
    one = doc(routers={"elm-a-epp": ROUTERS["elm-a-epp"]})
    assert not traffic.wants_router_traffic(scope.cluster_from_dict(one), t)
    # every EPP has its app label: nothing to split
    labelled = traffic_body({(NS, n): v for n, v in REQUESTS.items()})
    assert not traffic.wants_router_traffic(c, labelled)
    # no traffic reply at all
    assert not traffic.wants_router_traffic(c, traffic.Unavailable("not asked"))


def test_the_recorder_asks_it_with_the_shared_traffic_questions():
    asked = {q.query: q.label for q in traffic.traffic_questions(MOMENT)}
    assert asked[traffic.ROUTER_TRAFFIC_QUERY] == "traffic_check.request_total_by_pod"
    # the three every detector asks are unchanged
    assert [k for k, _q in traffic.TOOL_QUESTIONS] == ["traffic", "epp_pools",
                                                       "epp_pools_fallback"]


def test_one_mode_with_one_router_per_inference_pool():
    c, b = check(doc(mode="one"))
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["epps"] == sorted(ROUTERS)
    assert b["epp_match"]["values"] == sorted(ROUTERS)


def test_a_missing_router_number_is_never_zero():
    _c, b = check(requests={**REQUESTS, "elm-b-epp": None})
    assert b["epp_rules_stopped"]
    assert any("missing" in r for r in b["reasons"])


def test_a_pod_no_declared_router_claims_stops_its_inference_pool():
    stray = ({"namespace": NS, "job": job("elm-a-epp"), "pod": "elm-stray-1"}, 50.0)
    c = scope.cluster_from_dict(doc())
    t, (p, fb), rt = replies(extra_router_rows=[stray])
    fb["data"]["result"].append({"metric": {"namespace": NS, "name": "elm-a",
                                            "job": job("elm-a-epp"), "pod": "elm-stray-1"},
                                 "value": [0, "1"]})
    t = traffic_body({(NS, None): sum(REQUESTS.values()) + 50.0})
    b = traffic.check_traffic(c, t, [p, fb], router_traffic=rt)["pools"]["elm"]
    assert b["epp_rules_stopped"]
    assert any("cannot be told apart" in r for r in b["reasons"])


def test_routers_told_apart_by_different_labels_cannot_be_asked_together():
    d = doc()
    d["epps"][1]["match"] = {"label": "pod", "value": pod("elm-b-epp")}
    _c, b = check(d)
    assert b["status"] == "unknown" and b["epp_rules_stopped"] and b["epps"] == []
    assert any("told apart by different labels" in r for r in b["reasons"])
    assert any("same match: label" in x for x in b["to_confirm"])


# One EPP with no app label, declared by a label other than its job: no
# per-router reply is needed, and it is no longer a setup error.
SOLO = {"cluster_id": "madeup",
        "pools": [{"id": "elm", "namespace": NS, "inference_pool": "elm-a"}],
        "epps": [{"name": "elm-a-epp", "pool": "elm", "role": "active",
                  "match": {"label": GW, "value": "elm-a-epp"}}]}


def solo(value="elm-a-epp"):
    c = scope.cluster_from_dict(copy.deepcopy(SOLO))
    t = traffic_body({(NS, None): 1000.0})
    p = vector([({"namespace": NS, "name": "elm-a"}, 1)])
    fb = vector([({"namespace": NS, "name": "elm-a", GW: value, "job": job("elm-a-epp"),
                   "pod": pod("elm-a-epp")}, 2)])
    return c, traffic.check_traffic(c, t, [p, fb])["pools"]["elm"]


def test_one_router_declared_by_another_label_is_accepted():
    c, b = solo()
    assert b["status"] == "ok" and b["epps"] == ["elm-a-epp"]
    assert b["epp_match"]["label"] == GW and b["epp_match"]["confirmed"]
    assert scope.pool_scope(c, "elm", traffic=b).values["EPP_SELECTOR"] == f'{GW}="elm-a-epp"'


def test_a_declared_label_the_replies_contradict_is_still_a_setup_error():
    _c, b = solo(value="elm-z-epp")
    assert b["status"] == "setup_error"
    assert any("the replies show llm_d_router_gateway elm-z-epp" in r for r in b["reasons"])


# The pools census (`ascender rules pools`, the bootstrap's pools step).

def test_the_census_lists_a_shared_row_under_every_pool_it_reports(tmp_path):
    from ascender.rules import discover
    import phase8_fakes as f8

    day = f8.days(1)[0]
    snap = tmp_path / "snapshots" / day
    snap.mkdir(parents=True)
    (snap / "snapshot.json").write_text(json.dumps({"moment": f8._moment(day)}))
    f8.write_cluster_replies(snap, day, {
        "traffic": [({"namespace": NS}, 2000.0)],
        "epp_pools": [({"namespace": NS, "name": ip}, 1) for ip, _ in ROUTERS.values()],
        "epp_pools_fallback": [],
        "servers": [({"namespace": NS, "llm_d_ai_guide": "elm"}, 4)]})
    c = scope.cluster_from_dict(doc())
    census = discover.pool_census(tmp_path, c, day)
    by = {p["inference_pool"]: p for p in census["pools"]}
    assert sorted(by) == sorted(ip for ip, _ in ROUTERS.values())
    assert all(p["declared_as"] == "elm" for p in by.values())
    assert by["elm-a"]["epps"][0]["requests"] is None
    assert census["epps_with_no_pool"] == []


@pytest.mark.parametrize("tool", ["rule_pack", "headroom"])
def test_each_detector_passes_the_router_reply_on(tool):
    """The detectors' traffic step hands the per-router reply to the check."""
    c = scope.cluster_from_dict(doc())
    t, (p, fb), rt = replies()
    sources = {"traffic": t, "epp_pools": p, "epp_pools_fallback": fb, "router_traffic": rt}
    if tool == "rule_pack":
        from detectors.rule_pack import run_rules
        _r, b = run_rules.check_pool_traffic(c, "elm", sources)
    else:
        from detectors.headroom import traffic_check
        b = traffic_check.check(c, "elm", sources)["pools"]["elm"]
    assert b["status"] == "ok" and b["epp_match"]["label"] == GW


# Each detector asks the per-router question itself (its own query path),
# and a failed or unsaved reply stops the pool with the reason, never 0.

def _answers(router):
    """Each question's text -> its reply body (or an error to raise)."""
    t, (p, fb), rt = replies()
    out = dict(zip((q for _k, q in traffic.TOOL_QUESTIONS), (t, p, fb)))
    out[traffic.ROUTER_TRAFFIC_QUERY] = rt if router is None else router
    return out


def _failure(tool, kind):
    """The error each detector's query path raises for this question."""
    q = traffic.ROUTER_TRAFFIC_QUERY
    if tool == "rule_pack":
        from detectors.rule_pack import run_rules
        return (run_rules.ReplyNotRecordedError(q, "2026-01-02T00:00:00Z")
                if kind == "not_recorded" else run_rules.QueryError("boom"))
    from detectors.headroom import errors, promql
    return (promql.ReplyNotRecordedError("router", q, "2026-01-02T00:00:00Z")
            if kind == "not_recorded" else errors.QueryError("boom"))


def run_detector(tool, d=None, router=None):
    """(every question text the detector asked, the pool's traffic block)."""
    c = scope.cluster_from_dict(copy.deepcopy(d or doc()))
    answers, asked = _answers(router), []

    def answer(q):
        asked.append(q)
        a = answers[q]
        if isinstance(a, BaseException):
            raise a
        return a

    if tool == "rule_pack":
        from detectors.rule_pack import run_rules

        class Prom:
            def query(self, q, timeout=None):
                return run_rules.parse_prom_response(q, answer(q))

        cache = run_rules.QueryCache(Prom(), 1.0)
        sources = run_rules.ask_router_traffic(cache, c, run_rules.ask_traffic_questions(cache))
        _r, b = run_rules.check_pool_traffic(c, "elm", sources)
    else:
        from types import SimpleNamespace
        from detectors.headroom import traffic_check

        def query_fn(_name, q, _window):
            rows = answer(q)["data"]["result"]
            return SimpleNamespace(samples=[{"labels": r["metric"], "value": float(r["value"][1])}
                                            for r in rows])

        sources = traffic_check.ask_router(query_fn, c, traffic_check.ask(query_fn))
        b = traffic_check.check(c, "elm", sources)["pools"]["elm"]
    return asked, b


@pytest.mark.parametrize("tool", ["rule_pack", "headroom"])
def test_each_detector_asks_the_router_question_once_when_it_can_help(tool):
    asked, b = run_detector(tool)
    assert asked.count(traffic.ROUTER_TRAFFIC_QUERY) == 1
    assert b["status"] == "ok" and not b["epp_rules_stopped"]
    assert b["traffic"] == REQUESTS


@pytest.mark.parametrize("tool", ["rule_pack", "headroom"])
def test_each_detector_does_not_ask_it_when_it_cannot_help(tool):
    one = doc(routers={"elm-a-epp": ROUTERS["elm-a-epp"]})
    asked, _b = run_detector(tool, one)
    assert traffic.ROUTER_TRAFFIC_QUERY not in asked
    assert len(asked) == len(traffic.TOOL_QUESTIONS)


@pytest.mark.parametrize("kind,why", [("not_recorded", "not recorded"), ("failed", "boom")])
@pytest.mark.parametrize("tool", ["rule_pack", "headroom"])
def test_a_router_reply_that_is_missing_or_failed_stops_the_pool_with_why(tool, kind, why):
    asked, b = run_detector(tool, router=_failure(tool, kind))
    assert asked.count(traffic.ROUTER_TRAFFIC_QUERY) == 1
    assert b["status"] == "unknown" and b["epp_rules_stopped"] and b["epps"] == []
    assert 0.0 not in b["traffic"].values()
    said = [r for r in b["reasons"] if "per-router traffic question has no usable reply" in r]
    assert len(said) == 1 and why in said[0]


# Smaller paths of the split.

def test_routers_declared_by_their_own_job_are_told_apart():
    jobs = {"elm-a-epp": f"{NS}/elm-a-epp", "elm-b-epp": f"{NS}/elm-b-epp"}
    c = scope.cluster_from_dict({
        "cluster_id": "madeup",
        "pools": [{"id": "elm", "namespace": NS, "epp_mode": "active-active",
                   "inference_pool": ["elm-a", "elm-b"]}],
        "epps": [{"name": n, "pool": "elm", "role": "active",
                  "match": {"label": "job", "value": j}} for n, j in jobs.items()]})
    t = traffic_body({(NS, None): 1000.0})
    p = vector([({"namespace": NS, "name": ip}, 1) for ip in ("elm-a", "elm-b")])
    fb = vector([({"namespace": NS, "name": n.removesuffix("-epp"), "job": j, "pod": pod(n)}, 2)
                 for n, j in jobs.items()])
    rt = vector([({"namespace": NS, "job": jobs["elm-a-epp"], "pod": pod("elm-a-epp")}, 600.0),
                 ({"namespace": NS, "job": jobs["elm-b-epp"], "pod": pod("elm-b-epp")}, 400.0)])
    assert traffic.wants_router_traffic(c, t)
    b = traffic.check_traffic(c, t, [p, fb], router_traffic=rt)["pools"]["elm"]
    assert b["status"] == "ok" and b["traffic"] == {"elm-a-epp": 600.0, "elm-b-epp": 400.0}
    assert b["epp_match"] == {"label": "job", "values": sorted(jobs.values()),
                              "source": "cluster.yaml", "confirmed": True}


def test_a_reply_that_claims_only_one_router_does_not_split():
    c = scope.cluster_from_dict(doc())
    t, pools, _rt = replies()
    only_a = vector([({"namespace": NS, "job": job("elm-a-epp"), "pod": pod("elm-a-epp")},
                      600.0)])
    b = traffic.check_traffic(c, t, pools, router_traffic=only_a)["pools"]["elm"]
    assert b["status"] == "unknown" and b["epp_rules_stopped"]
    why = " ".join(b["reasons"])
    assert "no per-router traffic reply splits it" in why
    assert "no usable reply" not in why  # the reply came; it just could not split


def test_an_inference_pool_only_an_unclaimed_router_reports_carried_none():
    c = scope.cluster_from_dict(doc())
    t, (p, fb), rt = replies()
    p = copy.deepcopy(p)
    p["data"]["result"].append({"metric": {"namespace": NS, "name": "elm-c"}, "value": [0, "1"]})
    r = traffic.check_traffic(c, t, [p, fb], router_traffic=rt)
    assert r["pools"]["elm"]["status"] == "ok"
    left = [e for e in r["cluster"]["epps"] if e["name"] == ""]
    assert [(e["inference_pools"], e["traffic"]) for e in left] == [(["elm-c"], 0.0)]


def test_a_spare_router_with_its_app_label_is_named_but_not_measured():
    d = doc()
    d["epps"].append({"name": "elm-old-epp", "pool": "elm", "role": "spare"})
    c = scope.cluster_from_dict(d)
    _t, (p, fb), rt = replies()
    t = traffic_body({(NS, None): sum(REQUESTS.values()), (NS, "elm-old-epp"): 5.0})
    p = copy.deepcopy(p)
    p["data"]["result"].append({"metric": {"namespace": NS, "name": "elm-a",
                                           "app_kubernetes_io_name": "elm-old-epp"},
                                "value": [0, "1"]})
    b = traffic.check_traffic(c, t, [p, fb], router_traffic=rt)["pools"]["elm"]
    assert not b["epp_rules_stopped"] and b["epps"] == sorted(ROUTERS)
    assert b["epp_match"]["label"] == GW
    assert any("also carried traffic but is not measured: elm-old-epp" in r
               for r in b["reasons"])
