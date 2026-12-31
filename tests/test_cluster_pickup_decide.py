"""What `ascender cluster pick-up` decides for each detected change, and
what it does when it cannot (ascender.cluster_pickup).

tests/test_cluster_pickup.py drives the edits pick-up makes. This file
covers the rest of `decide`: the "nothing to do" and "ask the owner"
answers for each kind of change, the edit that fails part-way, and the
`ascender cluster pick-up` command itself. A wrong answer here is an
unattended edit of cluster.yaml the owner never saw, so each refusal is
pinned. Every workspace is a scratch folder."""
from __future__ import annotations

import argparse
import json

import pytest

from ascender import cluster_change as cc, cluster_pickup as cp, inbox, standing_rule
from ascender import unattended
from ascender.changes import rollout
from detectors.core import scope

WHO = "Avery"
DAY = "2026-11-28"

CLUSTER = """\
cluster_id: c1
prometheus:
  url: https://prom.example
pools:
  - id: main
    namespace: main-serving
    server_label: {name: llm_d_ai_guide, value: main-prod}
    inference_pool: main-prod
    expected_servers: 4

  - id: side
    namespace: main-serving
    inference_pool: side-ip

  - id: other
    namespace: other-serving
    inference_pool: other-ip

epps:
  - {name: main-epp-v1, pool: main, role: spare, since: null}
  - {name: main-epp-v2, pool: main, role: active, since: '2026-11-20'}
  - {name: other-epp, pool: other, role: active, since: null}
"""

AA_CLUSTER = CLUSTER.replace("    expected_servers: 4\n",
                             "    expected_servers: 4\n    epp_mode: active-active\n")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _cluster(ws):
    return scope.load_cluster(ws / "cluster.yaml")


def _decide(ws, thing, *, kind="pool-change"):
    item = {"day": DAY, "item_id": "i1", "kind": kind}
    return cp.decide(ws, item, thing, _cluster(ws))


def _epps(ws, rows, *, pools=None):
    p = ws / "snapshots" / DAY / "verdict" / "summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cluster_checks": {"traffic": {
        "cluster": {"epps": list(rows)}, "pools": pools or {}}}}))


def _item(ws, thing, *, kind="pool-change"):
    key = [thing["kind"], *thing["key"]] if kind == "pool-change" else list(thing["key"])
    path, _ = inbox.write_item(
        ws, day=DAY, kind=kind, key=key, title=f"{thing['kind']} ({DAY})", body="(test)",
        choices=[{"choice": c, "means": c} for c in ("declare", "wait", "say")],
        cluster_id="c1", pool_id=thing.get("pool_id", "_cluster"),
        refs=[f"changes/{DAY}.json"], created_by="ascender changes")
    ch = ws / "changes" / f"{DAY}.json"
    ch.parent.mkdir(exist_ok=True)
    doc = json.loads(ch.read_text()) if ch.is_file() else {"inbox": [], "pools": {"new": []}}
    doc["inbox"].append({"item_id": path.stem, "key": key})
    doc["pools"]["new"].append(dict(thing))
    ch.write_text(json.dumps(doc))
    return path.stem


def _new_ns(ns="fresh-serving"):
    return {"kind": "servers-undeclared-ns", "key": [ns], "namespace": ns, "servers": 2}


def _new_router(ip="main-prod-decode"):
    """A second router of pool main: an edit pick-up makes by itself."""
    return {"kind": "possible-new-pool", "key": ["main-serving", ip], "pool_id": "_cluster",
            "namespace": "main-serving", "inference_pool": ip, "epps": ["main-epp-decode"]}


# --------------------------------------------------------------------------- #
# Which change an item is about
# --------------------------------------------------------------------------- #


def test_an_item_with_no_changes_file_has_no_change(ws):
    assert cp.thing_of(ws, {"day": DAY, "item_id": "nope", "kind": "pool-change"}) is None


def test_an_item_the_changes_file_does_not_list_has_no_change(ws):
    _item(ws, _new_ns())
    assert cp.thing_of(ws, {"day": DAY, "item_id": "nope", "kind": "pool-change"}) is None


def test_an_item_whose_key_matches_no_change_has_no_change(ws):
    iid = _item(ws, _new_ns())
    ch = ws / "changes" / f"{DAY}.json"
    doc = json.loads(ch.read_text())
    doc["pools"]["new"][0]["key"] = ["elsewhere"]
    ch.write_text(json.dumps(doc))
    assert cp.thing_of(ws, {"day": DAY, "item_id": iid, "kind": "pool-change"}) is None


def test_a_rollout_item_only_matches_a_rollout_change(ws):
    """An epp-rollout item never picks up a pool-change record with the
    same key, and the other way round."""
    thing = {"kind": "active-epp-changed", "key": ["main", "main-epp-v3"], "pool_id": "main",
             "epp": "main-epp-v3"}
    iid = _item(ws, thing, kind="epp-rollout")
    assert cp.thing_of(ws, {"day": DAY, "item_id": iid, "kind": "epp-rollout"}) == thing
    assert cp.thing_of(ws, {"day": DAY, "item_id": iid, "kind": "pool-change"}) is None


def test_an_item_with_no_change_asks(ws):
    d = _decide(ws, None)
    assert d["do"] == cp.ASK and f"changes/{DAY}.json does not say" in d["why"]


# --------------------------------------------------------------------------- #
# Kinds pick-up never edits
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind, words", [
    ("server-in-no-pool", "which pool these servers belong to"),
    ("server-in-two-pools", "which of the two pools"),
    ("something-new", "does not pick up a something-new change by itself"),
])
def test_kinds_it_cannot_tell_ask(ws, kind, words):
    d = _decide(ws, {"kind": kind, "key": ["main-serving", "x"]})
    assert d == {"do": cp.ASK, "why": d["why"]} and words in d["why"]


# --------------------------------------------------------------------------- #
# Servers in a namespace no pool is in
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("ns", ["fresh-serving", "other", "!!!"])
def test_servers_in_a_new_namespace_always_ask(ws, ns):
    """Issue #423: a pool in a namespace no pool is in widens the daily
    reads, so pick-up never adds it, whatever ID it would get."""
    d = _decide(ws, _new_ns(ns))
    assert d["do"] == cp.ASK and "ops" not in d
    assert f"namespace {ns}, which no pool is in" in d["why"]
    assert "widens the daily reads" in d["why"] and "asks you first" in d["why"]


def test_servers_in_a_namespace_declared_since_change_nothing(ws):
    d = _decide(ws, _new_ns("main-serving"))
    assert d["do"] == cp.NONE and "holds a declared pool now" in d["why"]


def test_an_inference_pool_in_a_new_namespace_asks(ws):
    d = _decide(ws, {"kind": "possible-new-pool", "key": ["fresh-serving", "fresh-ip"],
                     "namespace": "fresh-serving", "inference_pool": "fresh-ip",
                     "epps": ["fresh-epp"]})
    assert d["do"] == cp.ASK and "ops" not in d
    assert "namespace fresh-serving, which no pool is in" in d["why"]


def test_a_new_router_in_a_namespace_already_watched_is_still_an_edit(ws):
    iid = _item(ws, _new_router())
    d = cp.decide(ws, inbox.find_item(ws, iid), _new_router(), _cluster(ws))
    assert d["do"] == cp.EDIT
    assert {"op": "add_inference_pool", "pool": "main",
            "inference_pool": "main-prod-decode"} in d["ops"]


def test_a_pool_with_no_servers_that_is_gone_changes_nothing(ws):
    d = _decide(ws, {"kind": "pool-no-servers", "key": ["gone"], "pool_id": "gone"})
    assert d["do"] == cp.NONE and "pool gone is not declared any more" in d["why"]


# --------------------------------------------------------------------------- #
# New InferencePools and EPPs
# --------------------------------------------------------------------------- #


def test_an_inference_pool_declared_since_changes_nothing(ws):
    d = _decide(ws, {"kind": "possible-new-pool", "key": ["main-serving", "side-ip"],
                     "namespace": "main-serving", "inference_pool": "side-ip"})
    assert d["do"] == cp.NONE and "(pool side)" in d["why"]


def _unmapped(epp="e1", ns="main-serving"):
    return {"kind": "unmapped-epp", "key": [ns, epp], "namespace": ns, "epp": epp}


def test_an_unmapped_epp_missing_from_the_traffic_check_asks(ws):
    _epps(ws, [])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.ASK and "not in that day's traffic check" in d["why"]


def test_an_unmapped_epp_with_no_inference_pool_asks(ws):
    _epps(ws, [{"namespace": "main-serving", "name": "e1", "inference_pools": []}])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.ASK and "reports no InferencePool" in d["why"]


def test_an_unmapped_epp_of_one_declared_pool_changes_nothing(ws):
    _epps(ws, [{"namespace": "main-serving", "display": "e1",
                "inference_pools": ["main-prod"]}])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.NONE and "all pool main's" in d["why"]


def test_an_unmapped_epp_of_two_declared_pools_asks(ws):
    _epps(ws, [{"namespace": "main-serving", "name": "e1",
                "inference_pools": ["main-prod", "side-ip"]}])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.ASK and "pools main, side" in d["why"]


def test_an_unmapped_epp_of_two_pools_and_a_new_ip_asks(ws):
    """Two owners and a loose InferencePool: which pool gets it can't be told."""
    _epps(ws, [{"namespace": "main-serving", "name": "e1",
                "inference_pools": ["main-prod", "side-ip", "new-ip"]}])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.ASK and "none of them is a declared pool's" in d["why"]


def test_an_unmapped_epp_of_only_new_inference_pools_asks(ws):
    _epps(ws, [{"namespace": "main-serving", "name": "e1", "inference_pools": ["new-ip"]}])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.ASK and "none of them is a declared pool's" in d["why"]


def test_an_unmapped_epp_in_another_namespace_is_not_matched(ws):
    _epps(ws, [{"namespace": "other-serving", "name": "e1", "inference_pools": ["main-prod"]}])
    d = _decide(ws, _unmapped())
    assert d["do"] == cp.ASK and "not in that day's traffic check" in d["why"]


# --------------------------------------------------------------------------- #
# A declared EPP that reports another pool
# --------------------------------------------------------------------------- #


def _other(epp="other-epp", ns="other-serving", **kw):
    return dict({"kind": "epp-reports-other", "key": [ns, epp], "namespace": ns, "epp": epp},
                **kw)


def test_an_epp_no_longer_declared_changes_nothing(ws):
    d = _decide(ws, _other(epp="gone-epp"))
    assert d["do"] == cp.NONE and "gone-epp is not in cluster.yaml any more" in d["why"]


def test_an_epp_reporting_an_undeclared_pool_asks(ws):
    d = _decide(ws, _other(reported_pool="ghost"))
    assert d["do"] == cp.ASK and "reports pool ghost, which is not declared" in d["why"]


def test_an_epp_already_moved_changes_nothing(ws):
    d = _decide(ws, _other(reported_pool="other"))
    assert d["do"] == cp.NONE and "is pool other's in cluster.yaml now" in d["why"]


def test_an_epp_reporting_another_declared_pool_moves_keeping_role_and_since(ws):
    d = _decide(ws, _other(epp="main-epp-v2", ns="main-serving", reported_pool="side"))
    assert d["do"] == cp.EDIT
    assert d["ops"] == [{"op": "set_epp", "name": "main-epp-v2", "pool": "side",
                         "role": "active", "since": "2026-11-20"}]
    assert "listed under pool main but reports pool side" in d["why"]


def test_an_epp_whose_inference_pools_cannot_be_read_asks(ws):
    d = _decide(ws, _other())
    assert d["do"] == cp.ASK and "can't be read from" in d["why"]


def test_an_epp_whose_inference_pools_are_all_declared_asks(ws):
    _epps(ws, [{"namespace": "other-serving", "name": "other-epp",
                "inference_pools": ["other-ip"]}])
    d = _decide(ws, _other())
    assert d == {"do": cp.ASK, "why": d["why"]} and "can't be read from" in d["why"]


def test_an_epp_reporting_a_new_inference_pool_adds_it_to_its_own_pool(ws):
    _epps(ws, [{"namespace": "other-serving", "name": "other-epp",
                "inference_pools": ["other-ip", "other-ip-2"]}])
    d = _decide(ws, _other())
    assert d["do"] == cp.EDIT
    assert d["ops"] == [{"op": "add_inference_pool", "pool": "other",
                         "inference_pool": "other-ip-2"}]


# --------------------------------------------------------------------------- #
# Active EPP changes
# --------------------------------------------------------------------------- #


def _moved(pid="main", epp="main-epp-v3"):
    return {"kind": "active-epp-changed", "key": [pid, epp], "pool_id": pid, "epp": epp}


def test_a_move_in_a_pool_no_longer_declared_changes_nothing(ws):
    d = _decide(ws, _moved(pid="gone"), kind="epp-rollout")
    assert d["do"] == cp.NONE and "pool gone is not declared any more" in d["why"]


def test_a_move_to_an_epp_with_no_name_asks(ws):
    d = _decide(ws, _moved(epp="main-serving/main-prod"), kind="epp-rollout")
    assert d["do"] == cp.ASK and "has no name" in d["why"]


def test_an_epp_active_only_from_a_later_day_is_confirmed(ws):
    """`since` after the day of the move: the EPP was not active yet then."""
    (ws / "cluster.yaml").write_text(CLUSTER.replace("since: '2026-11-20'",
                                                     "since: '2026-11-30'"))
    d = _decide(ws, _moved(epp="main-epp-v2"), kind="epp-rollout")
    assert d["do"] == "confirm" and d["epp"] == "main-epp-v2"


def test_a_move_carries_the_unconfirmed_match_the_traffic_check_used(ws):
    _epps(ws, [], pools={"main": {"top_epp": "main-epp-v3", "epp_match": {
        "label": "app", "values": ["v3", "v3b"], "confirmed": False}}})
    d = _decide(ws, _moved(), kind="epp-rollout")
    assert d["do"] == "confirm" and d["day"] == DAY
    assert d["match"] == {"label": "app", "value": "v3"}


@pytest.mark.parametrize("block", [
    {"top_epp": "main-epp-v3", "epp_match": {"label": "app", "values": ["v3"],
                                             "confirmed": True}},
    {"top_epp": "main-epp-v2", "epp_match": {"label": "app", "values": ["v3"]}},
    {"top_epp": "main-epp-v3", "epp_match": {"label": "app", "values": []}},
    {"top_epp": "main-epp-v3"},
])
def test_a_move_carries_no_match_that_is_confirmed_or_someone_elses(ws, block):
    _epps(ws, [], pools={"main": block})
    assert _decide(ws, _moved(), kind="epp-rollout")["match"] is None


def test_a_split_with_no_epps_named_is_still_only_watched(ws):
    d = _decide(ws, {"kind": "epps-split", "key": ["main", "?"], "pool_id": "main"},
                kind="epp-rollout")
    assert d["do"] == cp.WAIT and "several EPPs" in d["why"]


# --------------------------------------------------------------------------- #
# Active-active routers
# --------------------------------------------------------------------------- #


def test_routers_together_in_a_pool_no_longer_declared_change_nothing(ws):
    d = _decide(ws, {"kind": "epps-together", "key": ["gone", "a+b"], "pool_id": "gone",
                     "epps": ["a", "b"]})
    assert d["do"] == cp.NONE and "pool gone is not declared any more" in d["why"]


def test_routers_together_already_active_active_change_nothing(ws):
    (ws / "cluster.yaml").write_text(AA_CLUSTER.replace(
        "{name: main-epp-v1, pool: main, role: spare",
        "{name: main-epp-v1, pool: main, role: active"))
    d = _decide(ws, {"kind": "epps-together", "key": ["main", "main-epp-v1+main-epp-v2"],
                     "pool_id": "main", "epps": ["main-epp-v1", "main-epp-v2"]})
    assert d["do"] == cp.NONE
    assert "active-active with main-epp-v1 + main-epp-v2" in d["why"]


def test_routers_together_naming_one_router_ask(ws):
    d = _decide(ws, {"kind": "epps-together", "key": ["main", "main-epp-v2"],
                     "pool_id": "main", "epps": ["main-epp-v2"]})
    assert d["do"] == cp.ASK and "needs two or more routers" in d["why"]


def test_a_router_joining_a_pool_no_longer_declared_changes_nothing(ws):
    d = _decide(ws, {"kind": "router-joined", "key": ["gone", "e"], "pool_id": "gone",
                     "epp": "e"})
    assert d["do"] == cp.NONE and "pool gone is not declared any more" in d["why"]


def test_a_router_already_active_that_joins_changes_nothing(ws):
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    d = _decide(ws, {"kind": "router-joined", "key": ["main", "main-epp-v2"],
                     "pool_id": "main", "epp": "main-epp-v2"})
    assert d["do"] == cp.NONE and "already one of pool main's active routers" in d["why"]


def test_a_router_with_no_name_that_joins_asks(ws):
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    d = _decide(ws, {"kind": "router-joined", "key": ["main", "ns/x"], "pool_id": "main",
                     "epp": "ns/x"})
    assert d["do"] == cp.ASK and "no name cluster.yaml can hold" in d["why"]


@pytest.mark.parametrize("pid, epp, words", [
    ("gone", "main-epp-v2", "pool gone is not declared any more"),
    ("main", "main-epp-v1", "not an active router of pool main"),
    ("main", "never-declared", "not an active router of pool main"),
])
def test_a_router_that_left_but_is_not_an_active_one_changes_nothing(ws, pid, epp, words):
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    d = _decide(ws, {"kind": "router-left", "key": [pid, epp], "pool_id": pid, "epp": epp})
    assert d["do"] == cp.NONE and words in d["why"]


def test_router_quiet_skips_unread_days_and_stops_at_a_stopped_rule(ws):
    def day(d, *, inputs="ok", **block):
        p = ws / "snapshots" / d / "verdict" / "summary.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        b = dict({"mode": "active-active", "router_changes": {"left": ["r"]}}, **block)
        p.write_text(json.dumps({"cluster_checks": {"traffic": {
            "cluster": {"inputs": {"traffic": inputs, "epp_pools": "ok"}},
            "pools": {"main": b}}}}))
    day("2026-11-25")
    day("2026-11-26", epp_rules_stopped=True)
    day("2026-11-27")
    day("2026-11-28", inputs="failed")
    assert cp.router_quiet(ws, "main", "r") == (1, "2026-11-27", "2026-11-27")


# --------------------------------------------------------------------------- #
# Pick-up when the edit itself fails
# --------------------------------------------------------------------------- #


def _rule_on(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})


def _pick(ws, **kw):
    return cp.pick_up(ws, out=lambda s: None, **kw)


def test_an_edit_that_fails_leaves_the_item_open_for_the_owner(ws, monkeypatch):
    _rule_on(ws)
    iid = _item(ws, _new_router())

    def refuse(*a, **kw):
        raise cc.ClusterChangeError("the file changed under us")
    monkeypatch.setattr(cc, "draft", refuse)
    doc = _pick(ws)
    assert doc["asked"] == [{"item": iid, "why": "the edit could not be made: the file "
                                                 "changed under us"}]
    assert not doc["done"] and (ws / "cluster.yaml").read_text() == CLUSTER
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert cp.picked_up(ws) == []


def test_an_edit_cluster_yaml_already_holds_is_handled_as_nothing_to_change(ws, monkeypatch):
    _rule_on(ws)
    iid = _item(ws, _new_router())

    def no_change(*a, **kw):
        raise cc.ClusterChangeError("no change: cluster.yaml already says so")
    monkeypatch.setattr(cc, "draft", no_change)
    doc = _pick(ws)
    assert doc["done"][0]["result"] == "nothing to change: cluster.yaml already says so"
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
    assert [e["detail"]["item"] for e in cp.picked_up(ws)] == [iid]


def test_a_confirm_that_fails_leaves_the_item_open(ws, monkeypatch):
    _rule_on(ws)
    iid = _item(ws, _moved(), kind="epp-rollout")

    def refuse(*a, **kw):
        raise rollout.RolloutError("the traffic check did not tell it apart")
    monkeypatch.setattr(rollout, "confirm_epp", refuse)
    doc = _pick(ws)
    assert [a["item"] for a in doc["asked"]] == [iid]
    assert "did not tell it apart" in doc["asked"][0]["why"]
    assert not doc["done"] and (ws / "cluster.yaml").read_text() == CLUSTER
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert cp.picked_up(ws) == []


def _quiet_days(ws):
    for d in ("2026-11-26", "2026-11-27", "2026-11-28"):
        p = ws / "snapshots" / d / "verdict" / "summary.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"cluster_checks": {"servers": {
            "inputs": {"by_label": "ok"},
            "pools": {"other": {"servers_counted": 0, "namespace": "other-serving"},
                      "side": {"servers_counted": 1, "namespace": "main-serving"},
                      "main": {"servers_counted": 4, "namespace": "main-serving"}},
            "unassigned": []}}}))


def test_a_quiet_pool_that_cannot_be_retired_is_a_problem_not_a_crash(ws, monkeypatch):
    _rule_on(ws)
    _quiet_days(ws)

    def refuse(*a, **kw):
        raise cc.ClusterChangeError("cluster.yaml is not readable")
    monkeypatch.setattr(cc, "draft", refuse)
    doc = _pick(ws)
    assert doc["problems"] == ["pool other: cluster.yaml is not readable"]
    assert not doc["done"] and (ws / "cluster.yaml").read_text() == CLUSTER
    assert cp.picked_up(ws) == []


def test_a_dry_run_names_the_quiet_pool_it_would_retire(ws):
    _rule_on(ws)
    _quiet_days(ws)
    lines = []
    doc = cp.pick_up(ws, dry_run=True, out=lines.append)
    assert doc["done"] == [{"ref": "quiet-other-2026-11-28", "do": cp.EDIT,
                            "why": doc["done"][0]["why"]}]
    assert any(s.startswith("would retire pool other:") for s in lines)
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def _router_days(ws):
    for d in ("2026-11-26", "2026-11-27", "2026-11-28"):
        p = ws / "snapshots" / d / "verdict" / "summary.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"cluster_checks": {"traffic": {
            "cluster": {"inputs": {"traffic": "ok", "epp_pools": "ok"}},
            "pools": {"main": {"mode": "active-active",
                               "router_changes": {"left": ["main-epp-v2"]}}}}}}))


def test_a_quiet_router_that_cannot_be_retired_is_a_problem_not_a_crash(ws, monkeypatch):
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    _rule_on(ws)
    _router_days(ws)

    def refuse(*a, **kw):
        raise cc.ClusterChangeError("cluster.yaml is not readable")
    monkeypatch.setattr(cc, "draft", refuse)
    doc = _pick(ws)
    assert doc["problems"] == ["pool main router main-epp-v2: cluster.yaml is not readable"]
    assert not doc["done"] and (ws / "cluster.yaml").read_text() == AA_CLUSTER
    assert cp.picked_up(ws) == []


def test_a_dry_run_names_the_quiet_router_it_would_retire(ws):
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    _rule_on(ws)
    _router_days(ws)
    lines = []
    doc = cp.pick_up(ws, dry_run=True, out=lines.append)
    assert [d["ref"] for d in doc["done"]] == ["quiet-router-main-main-epp-v2-2026-11-28"]
    assert any(s.startswith("would retire router main-epp-v2 of pool main:") for s in lines)
    assert (ws / "cluster.yaml").read_text() == AA_CLUSTER


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _cmd(ws, **kw):
    lines = []
    args = argparse.Namespace(workspace=str(ws), **kw)
    return cp.run_cmd(args, out=lines.append), lines


def test_the_command_counts_what_it_did_and_what_waits(ws):
    """Standing rule off: nothing is edited, the item waits on the owner."""
    iid = _item(ws, _new_ns())
    code, lines = _cmd(ws, dry_run=False, json=False)
    assert code == 0
    assert lines[-1] == "cluster pick-up: 0 picked up, 1 wait on you"
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_the_command_says_a_dry_run_wrote_nothing(ws):
    _rule_on(ws)
    iid = _item(ws, _new_router())
    code, lines = _cmd(ws, dry_run=True, json=False)
    assert code == 0
    assert lines[-1] == "cluster pick-up: 1 picked up, 0 wait on you (dry run: nothing written)"
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"
    assert cp.picked_up(ws) == [] and not (ws / "cluster-changes").exists()


def test_the_command_prints_only_json_with_json(ws):
    _rule_on(ws)
    iid = _item(ws, _new_router())
    code, lines = _cmd(ws, dry_run=True, json=True)
    assert code == 0 and len(lines) == 1
    doc = json.loads(lines[0])
    assert doc["dry_run"] is True and doc["covered"] is True
    assert [d["item"] for d in doc["done"]] == [iid]


def test_the_command_stops_on_a_broken_cluster_yaml(ws):
    _rule_on(ws)
    iid = _item(ws, _new_ns())
    (ws / "cluster.yaml").write_text("pools: [\n")
    code, lines = _cmd(ws, dry_run=False, json=False)
    assert code == 1 and lines[-1].startswith("STOPPED: ")
    assert (ws / "cluster.yaml").read_text() == "pools: [\n"
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


def test_the_command_with_no_workspace_it_can_find_exits_2(monkeypatch, capsys):
    from detectors.core import facts

    def nowhere():
        raise facts.FactsError("no workspace here")
    monkeypatch.setattr(facts, "find_workspace", nowhere)
    lines = []
    assert cp.run_cmd(argparse.Namespace(workspace=None), out=lines.append) == 2
    assert not lines and "no workspace here" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Issue 177 step 3: a new InferencePool with several candidates asks, and a
# provisional one needs nothing
# --------------------------------------------------------------------------- #


def _ip_new(**kw):
    return dict({"kind": "possible-new-pool", "key": ["main-serving", "chat-new"],
                 "pool_id": "_cluster", "namespace": "main-serving",
                 "inference_pool": "chat-new", "epps": ["chat-new-epp"]}, **kw)


def test_a_new_inference_pool_with_several_candidates_asks(ws):
    d = _decide(ws, _ip_new(provisional_for=["main", "side"]))
    assert d["do"] == cp.ASK
    assert d["why"] == ("rules b and c found several pools InferencePool chat-new could "
                        "replace: main, side")


def test_a_new_inference_pool_watched_as_a_provisional_pool_needs_nothing(ws):
    p = ws / "snapshots" / DAY / "verdict" / "summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cluster_checks": {"traffic": {"cluster": {"inference_pools": [
        {"namespace": "main-serving", "name": "chat-new", "pool": None, "rule": "d",
         "provisional_pool": "chat-new"}]}}}}))
    d = _decide(ws, _ip_new())
    assert d == {"do": cp.NONE, "why": "watched as provisional pool chat-new; naming it is "
                                       "your cluster.yaml change"}

