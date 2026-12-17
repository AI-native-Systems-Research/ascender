"""The daily blindness number (issue 177 step 1, watch only).

Pure checks on hand-built inputs, plus the daily view's section. Every
name and number here is made up; nothing reads a real workspace.
"""
from __future__ import annotations

import json

import pytest

from ascender import blindness, detect, view
from detectors.core import scope

GOOD = {t: {"outcome": detect.OUTCOME_OUTPUT} for t in detect.TOOLS}


def cluster(extra_pools=()):
    return scope.cluster_from_dict({
        "cluster_id": "madeup",
        "pools": [{"id": "oak", "namespace": "oak-serving"},
                  {"id": "elm", "namespace": "shared-serving",
                   "server_label": {"name": "llm_d_ai_guide", "value": "elm-prod"}},
                  {"id": "ash", "namespace": "shared-serving"}, *extra_pools],
        "epps": [{"name": "oak-epp", "pool": "oak", "role": "active"},
                 {"name": "elm-epp", "pool": "elm", "role": "active"},
                 {"name": "ash-epp", "pool": "ash", "role": "active"}]})


def row(ns, name, traffic, pool=None, ips=(), **kw):
    return {"namespace": ns, "name": name, "display": name or f"{ns}/(no app name)",
            "traffic": traffic, "inference_pools": list(ips), "pool": pool, **kw}


def checks(rows, *, form=None, inputs=None, inference_pools=()):
    cl = {"inputs": inputs or {"traffic": "ok", "epp_pools": "ok"}, "epps": rows,
          "inference_pools": list(inference_pools)}
    if form:
        cl["form"] = form
    return {"traffic": {"pools": {}, "cluster": cl}}


def pools_out(c, **over):
    out = {pid: {"detectors": dict(GOOD)} for pid in c.pool_ids()}
    out.update(over)
    return out


def compute(c, ch, po=None, *, full_run=True, left_out=None):
    return blindness.compute(c, ch, pools_out(c) if po is None else po, full_run=full_run,
                             left_out={} if left_out is None else left_out)


def text(b):
    return "\n".join(blindness.blindness_lines(b))


def test_every_pool_judged_is_a_real_zero():
    c = scope.cluster_from_dict({"cluster_id": "madeup",
                                 "pools": [{"id": "oak", "namespace": "oak-serving"}],
                                 "epps": [{"name": "oak-epp", "pool": "oak", "role": "active"}]})
    b = compute(c, checks([row("oak-serving", "oak-epp", 1200.0, "oak"),
                           row("oak-serving", "oak-spare", 0.0, "oak")]))
    assert b["status"] == "ok" and b["requests"] == 1200.0 and b["not_judged"] == 0.0
    assert b["by_reason"] == [] and b["schema"] == "blindness/1"
    assert text(b) == ("- Requests not fully judged: 0.0% of 1200 requests the EPPs counted.")


def test_each_reason_has_its_own_line():
    b = compute(cluster(), checks([
        row("oak-serving", "oak-epp", 1000.0, "oak"),
        row("shared-serving", "elm-epp", 600.0, "elm"),
        row("shared-serving", "ash-epp", 300.0, "ash"),
        row("pine-serving", "", 100.0, None, ["pine-pool"]),
        row("fir-serving", "fir-epp", 50.0, None, [])]))
    assert b["status"] == "ok" and b["requests"] == 2050.0 and b["not_judged"] == 1050.0
    kinds = [(g["kind"], g["pool"], g["requests"]) for g in b["by_reason"]]
    assert kinds == [("gpu_selector", "elm", 600.0), ("vllm_selector", "ash", 300.0),
                     ("in_no_pool", None, 100.0), ("in_no_pool", None, 50.0)]
    t = text(b)
    assert t.startswith("- Requests not fully judged: 51.2% of 2050 requests the EPPs counted.")
    assert "  - 600 (29.3%): pool elm: GPU selector unavailable (namespace shared-serving" in t
    assert "  - 300 (14.6%): pool ash: vLLM selector unavailable (namespace shared-serving" in t
    assert ("  - 100 (4.9%): router pine-serving/(no app name) in namespace pine-serving: "
            "InferencePool pine-pool is in no pool.") in t
    assert ("  - 50 (2.4%): router fir-epp in namespace fir-serving: it reports no "
            "InferencePool, so it is in no pool.") in t



def test_a_pool_whose_router_cannot_be_told_apart_is_not_judged():
    # Review of PR 182: the traffic check stops a pool's EPP rules when it
    # cannot tell its router apart. The rule pack then judges none of the
    # pool's EPP questions, so its requests are not judged either.
    ch = checks([row("oak-serving", "oak-epp", 800.0, "oak"),
                 row("shared-serving", "elm-epp", 200.0, "elm")])
    ch["traffic"]["pools"]["oak"] = {
        "status": "epp_rules_stopped", "epps": ["oak-epp"], "epp_rules_stopped": True,
        "reasons": ["two routers carry no app label and cannot be told apart"]}
    b = compute(cluster(), ch)
    assert b["status"] == "ok" and b["not_judged"] == 1000.0
    kinds = [(g["kind"], g["pool"], g["requests"]) for g in b["by_reason"]]
    assert kinds == [("epp_selector", "oak", 800.0), ("gpu_selector", "elm", 200.0)]
    assert ("  - 800 (80.0%): pool oak: router (EPP) selector unavailable (EPP rules are "
            "stopped for pool oak") in text(b)

@pytest.mark.parametrize("over,left_out,word", [
    ({"oak": {"onboarding": {"why": "no fit yet"}, "detectors": {}}}, {}, "still onboarding"),
    ({"oak": {"detectors": {**GOOD, "headroom": {"outcome": detect.OUTCOME_TIMED_OUT}}}}, {},
     "headroom gave no output (timed_out)"),
    ({}, {"oak": "a broken facts file"}, "left out of the day's list: a broken facts file"),
])
def test_a_pool_whose_checks_did_not_run_is_not_judged(over, left_out, word):
    c = cluster()
    b = compute(c, checks([row("oak-serving", "oak-epp", 400.0, "oak")]),
                pools_out(c, **over), left_out=left_out)
    assert b["share"] == 1.0
    assert [g["kind"] for g in b["by_reason"]] == ["checks_did_not_run"]
    assert word in b["by_reason"][0]["why"]


def test_a_router_in_two_pools_is_blind_when_either_is():
    c = cluster()
    b = compute(c, checks([row("shared-serving", "both-epp", 800.0, None, ["oak-x"],
                               pools=["oak", "elm"])], form="pods"))
    assert b["share"] == 1.0 and b["by_reason"][0]["pool"] == "elm"


def test_a_provisional_pool_has_its_own_line():
    c = cluster()
    b = compute(c, checks(
        [row("oak-serving", "oak-epp", 900.0, "oak", ["oak-ip"], pools=["oak"]),
         row("oak-serving", "new-router", 100.0, None, ["new-ip"], pools=[])],
        form="pods",
        inference_pools=[{"namespace": "oak-serving", "name": "new-ip", "pool": None,
                          "rule": "d", "candidates": ["oak"]}]))
    assert b["provisional"] == [{"pools": ["oak"], "requests": 100.0, "share": 0.1}]
    assert "  - Of these, 100 (10.0%) ran provisionally on pool oak (watch only)." in text(b)


def test_a_router_with_a_placed_and_an_unplaced_inference_pool_is_not_judged():
    c = scope.cluster_from_dict({"cluster_id": "madeup",
                                 "pools": [{"id": "oak", "namespace": "oak-serving"}],
                                 "epps": [{"name": "oak-epp", "pool": "oak", "role": "active"}]})
    b = compute(c, checks(
        [row("oak-serving", "oak-epp", 100.0, "oak", ["oak-old", "oak-new"], pools=["oak"])],
        form="pods",
        inference_pools=[{"namespace": "oak-serving", "name": "oak-old", "pool": "oak",
                          "rule": "a"},
                         {"namespace": "oak-serving", "name": "oak-new", "pool": None,
                          "rule": "d", "candidates": ["oak"]}]))
    assert b["status"] == "ok" and b["share"] == 1.0
    assert [(g["kind"], g["pool"]) for g in b["by_reason"]] == [("in_no_pool", None)]
    assert ("router oak-epp in namespace oak-serving: InferencePool oak-new is in no pool "
            "(it also routes for pool oak") in b["by_reason"][0]["why"]
    assert b["provisional"] == [{"pools": ["oak"], "requests": 100.0, "share": 1.0}]


def test_no_provisional_line_when_the_pool_s_checks_did_not_run():
    c = cluster()
    ch = checks(
        [row("oak-serving", "new-router", 50.0, None, ["new-ip"], pools=[])],
        form="pods",
        inference_pools=[{"namespace": "oak-serving", "name": "new-ip", "pool": None,
                          "rule": "d", "candidates": ["oak"]}])
    b = compute(c, ch, pools_out(c, oak={"onboarding": {"why": "no fit yet"}, "detectors": {}}))
    assert b["share"] == 1.0 and b["provisional"] == []
    assert "provisionally" not in text(b)


def test_no_traffic_at_all_is_no_requests():
    b = compute(cluster(), checks([row("oak-serving", "oak-epp", 0.0, "oak")]))
    assert b["status"] == "no_requests"
    assert text(b) == "- Requests not fully judged: no requests that day."


@pytest.mark.parametrize("ch,word", [
    (checks([row("oak-serving", "oak-epp", 10.0, "oak"),
             row("pear-serving", "pear-epp", None, None)]),
     "cannot be worked out: router pear-epp in namespace pear-serving has no request count"),
    (checks([], inputs={"traffic": "reply not recorded", "epp_pools": "ok"}),
     "cannot be worked out: request counts not read: reply not recorded"),
    (checks([], inputs={"traffic": "ok", "epp_pools": "reply failed: x"}),
     "cannot be worked out: which InferencePool each EPP reports was not read"),
])
def test_missing_data_is_never_zero(ch, word):
    b = compute(cluster(), ch)
    assert b["status"] == "cannot_tell" and "share" not in b
    t = text(b)
    assert word in t and "0.0%" not in t


def test_a_partial_run_is_not_worked_out():
    b = compute(cluster(), checks([row("oak-serving", "oak-epp", 10.0, "oak")]), full_run=False)
    assert b["status"] == "not_worked_out"
    assert text(b) == ("- Requests not fully judged: not worked out: only some pools or "
                       "detectors ran.")
    b = compute(cluster(), checks([row("oak-serving", "oak-epp", 10.0, "oak")]),
                left_out="the day's list of left-out pools could not be read: bad")
    assert b["status"] == "cannot_tell" and "0.0%" not in text(b)


def test_lines_hold_the_endpoint_lists_too_and_nothing_for_an_older_summary():
    assert blindness.lines({"pools": {}}) == []
    ep = {"status": "ok", "epps": [{"words": "oak-epp (oak-serving; InferencePool oak-ip): "
                                             "gave no endpoint list."}], "unmatched": []}
    assert blindness.lines({"cluster_checks": {"endpoints": ep}}) == [
        "- Endpoint lists (do the names map to pods?):",
        "  - oak-epp (oak-serving; InferencePool oak-ip): gave no endpoint list."]
    ep = {"status": "reply not recorded", "why": "not recorded this day", "epps": []}
    assert blindness.lines({"cluster_checks": {"endpoints": ep}}) == [
        "- Endpoint lists: not recorded this day."]


# --------------------------------------------------------------------------- #
# The daily view
# --------------------------------------------------------------------------- #

CLUSTER_YAML = ("cluster_id: madeup\npools:\n  - {id: oak, namespace: oak-serving}\n"
                "epps:\n  - {name: oak-epp, pool: oak, role: active}\n")


def _view(tmp_path, summary):
    ws = tmp_path / "ws"
    (ws / "snapshots" / "2026-11-17" / "verdict").mkdir(parents=True)
    (ws / "cluster.yaml").write_text(CLUSTER_YAML)
    (ws / "snapshots" / "2026-11-17" / "verdict" / "summary.json").write_text(json.dumps(summary))
    return view.build(ws, "2026-11-17")


def test_the_view_shows_the_watch_only_section(tmp_path):
    summary = {"pools": {}, "cluster_checks": {"endpoints": {
        "status": "ok", "unmatched": [],
        "epps": [{"words": "oak-epp (oak-serving; InferencePool oak-ip): 2 endpoints, all pod "
                           "names (for example oak-decode-0)."}]}},
        "blindness": {"status": "no_requests", "why": "no requests that day"}}
    out = _view(tmp_path, summary)
    assert "## Watch only: traffic judged and endpoint lists" in out
    assert "- Requests not fully judged: no requests that day." in out
    assert "  - oak-epp (oak-serving; InferencePool oak-ip): 2 endpoints, all pod names" in out


def test_an_older_days_view_has_no_watch_only_section(tmp_path):
    out = _view(tmp_path, {"pools": {}, "cluster_checks": {}})
    assert "Watch only" not in out


# --------------------------------------------------------------------------- #
# Issue 177 step 3: servers in no endpoint list are a footnote, not a card
# --------------------------------------------------------------------------- #


def _unrouted(**namespaces):
    return {"unrouted": {"namespaces": namespaces, "gpu_hours": 48.0}}


def test_servers_in_no_endpoint_list_are_named_with_their_waste():
    got = blindness.unrouted_lines(_unrouted(
        **{"ns1": {"state": "unrouted", "pods": ["srv-old-0"], "gpus": 2, "gpu_hours": 48.0}}))
    assert got == [
        "- 1 pod in no endpoint list we saw (namespace ns1): srv-old-0. No router Ascender "
        "sees sends it requests, so it is in no pool. It held 2 GPUs for 48.0 GPU-hours, "
        "counted as unrouted waste, not as any pool's.",
        "- Unrouted waste, whole cluster: 48.0 GPU-hours (ns1). Not part of any pool's numbers."]


def test_servers_not_placed_name_the_epp_and_are_not_waste():
    got = blindness.unrouted_lines({"unrouted": {"namespaces": {"ns2": {
        "state": "not_placed", "servers": 3, "label_name": "app", "label_values": ["web"],
        "epps": [{"epp": "router-z", "why": "gave no endpoint list"}]}}, "gpu_hours": 0}})
    assert got == ["- 3 servers not placed (namespace ns2, label app=web). EPP router-z gave "
                   "no endpoint list. They are not counted as strays or as waste."]


def test_pods_not_known_make_the_cluster_waste_not_known():
    got = blindness.unrouted_lines({"unrouted": {"namespaces": {"ns3": {
        "state": "names_not_known", "why": "no stored vLLM series for this day"}},
        "gpu_hours": None, "gpu_why": "pods in ns3 not known"}})
    assert got == ["- Pods in no endpoint list (namespace ns3): not known; no stored vLLM "
                   "series for this day.",
                   "- Unrouted waste, whole cluster: not known (pods in ns3 not known)."]


def test_a_day_without_the_endpoint_lists_prints_no_footnote():
    assert blindness.unrouted_lines({"pools": {}, "unassigned": []}) == []
