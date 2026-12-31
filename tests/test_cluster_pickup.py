"""Detected cluster changes picked up by Ascender itself (ascender.cluster_pickup;
owner, 2026-12-03: "I want all detected cluster changes picked up
automatically -- i don't want to be prompted for it").

Under the standing rule's `cluster-change` step, `ascender cluster pick-up`
makes each edit it can tell (with a dated copy of the old file), marks the
item handled and logs it under the rule, also unattended. What it can't
tell stays open for the owner. A pool with no servers is retired only on
the third stored day in a row. With the rule off, nothing changes. Every
workspace here is a scratch folder: nothing under the owner's workspaces is
read or written."""
from __future__ import annotations

import json

import pytest

from ascender import cluster_change as cc, cluster_pickup as cp, inbox, ledger, standing_rule
from ascender import unattended
from ascender.changes import rollout
from detectors.core import scope

WHO = "Avery"
DAY = "2026-11-28"
UNATTENDED = {unattended.NAMES[0]: "1"}

CLUSTER = """\
# Cluster facts. Private. The owner's comments stay.
cluster_id: c1
prometheus:
  url: https://prom.example
pools:
  - id: main
    namespace: main-serving
    server_label: {name: llm_d_ai_guide, value: main-prod}
    inference_pool: main-prod      # confirmed by the owner
    expected_servers: 4

  - id: other
    namespace: other-serving
    inference_pool: other-ip

epps:
  - {name: main-epp-v1, pool: main, role: spare, since: null}
  - {name: main-epp-v2, pool: main, role: active, since: '2026-11-20'}
  - {name: other-epp, pool: other, role: active, since: null}
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _rule_on(ws, **kw):
    standing_rule.turn_on(ws, who=WHO, environ={}, **kw)


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _summary(ws, day, *, epps=(), pools=None, servers=None):
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    checks = {"traffic": {"cluster": {"epps": list(epps)}, "pools": pools or {}}}
    if servers is not None:
        checks["servers"] = servers
    p.write_text(json.dumps({"cluster_checks": checks}))


def _item(ws, thing, *, day=DAY, kind="pool-change", choices=("declare", "not-watched", "say")):
    key = ([thing["kind"], *thing["key"]] if kind == "pool-change" else list(thing["key"]))
    path, _ = inbox.write_item(
        ws, day=day, kind=kind, key=key, title=f"{thing['kind']} ({day})", body="(test)",
        choices=[{"choice": c, "means": c} for c in choices], cluster_id="c1",
        pool_id=thing.get("pool_id", "_cluster"), refs=[f"changes/{day}.json"],
        created_by="ascender changes")
    iid = path.stem
    ch = ws / "changes" / f"{day}.json"
    ch.parent.mkdir(exist_ok=True)
    doc = json.loads(ch.read_text()) if ch.is_file() else {"inbox": [], "pools": {"new": []}}
    doc["inbox"].append({"item_id": iid, "key": key})
    doc["pools"]["new"].append(dict(thing))
    ch.write_text(json.dumps(doc))
    return iid


def _pick(ws, environ=None, **kw):
    import os
    old = dict(os.environ)
    try:
        os.environ.update(environ or {})
        return cp.pick_up(ws, out=lambda s: None, **kw)
    finally:
        os.environ.clear()
        os.environ.update(old)


def _state(ws, iid):
    return inbox.status(ws, inbox.find_item(ws, iid))


def _cluster(ws):
    return scope.load_cluster(ws / "cluster.yaml")


def _new_router(ip="main-prod-decode", ns="main-serving", epps=("main-epp-decode",)):
    return {"kind": "possible-new-pool", "key": [ns, ip], "pool_id": "_cluster",
            "namespace": ns, "inference_pool": ip, "epps": list(epps)}


# --------------------------------------------------------------------------- #
# The rule
# --------------------------------------------------------------------------- #


def test_with_the_rule_off_nothing_changes_and_the_items_wait(ws):
    iid = _item(ws, _new_router())
    doc = _pick(ws)
    (asked,) = doc["asked"]
    assert not doc["covered"] and set(asked) == {"item", "why", "why_asks"}
    assert asked["item"] == iid and asked["why_asks"]["gate"] == standing_rule.OFF_GATE
    assert (ws / "cluster.yaml").read_text() == CLUSTER and _state(ws, iid) == "open"


def test_a_rule_turned_on_without_the_step_changes_nothing(ws):
    _rule_on(ws, only=[standing_rule.PLAN])
    iid = _item(ws, _new_router())
    assert not _pick(ws)["covered"]
    assert (ws / "cluster.yaml").read_text() == CLUSTER and _state(ws, iid) == "open"


# --------------------------------------------------------------------------- #
# What it picks up
# --------------------------------------------------------------------------- #


def test_a_second_router_of_a_pool_is_added_to_it_unattended(ws):
    """maple's case (2026-11-28): InferencePool <ip>-decode beside <ip>."""
    _rule_on(ws)
    iid = _item(ws, _new_router())
    doc = _pick(ws, environ=UNATTENDED)
    assert [d["item"] for d in doc["done"]] == [iid] and not doc["asked"]
    c = _cluster(ws)
    assert c.pool("main").inference_pools == ("main-prod", "main-prod-decode")
    assert c.epp("main-epp-decode", "main-serving").role == "active"
    assert "# Cluster facts. Private. The owner's comments stay." in \
        (ws / "cluster.yaml").read_text()
    [ev] = _events(ws, cc.CHANGED)
    assert ev["source"] == standing_rule.SOURCE and ev["who"] == standing_rule.WHO
    assert ev["detail"]["standing_rule"]["rule_by"] == WHO
    assert (ws / ev["detail"]["backup"]).read_text() == CLUSTER
    [pick] = _events(ws, cp.PICKED)
    assert pick["detail"]["item"] == iid and pick["detail"]["do"] == cp.EDIT
    assert _state(ws, iid) == "handled"
    assert not [i for i in inbox.items(ws) if i["kind"] == cc.ITEM_KIND]   # no go card


def test_an_inference_pool_in_a_new_namespace_waits_on_the_owner(ws):
    """Issue #423: a new namespace widens the daily reads, so the standing
    rule never adds it; cluster.yaml stays the same, byte for byte."""
    _rule_on(ws)
    iid = _item(ws, _new_router(ip="batch-ip", ns="batch-serving", epps=("batch-epp",)))
    doc = _pick(ws, environ=UNATTENDED)
    assert [a["item"] for a in doc["asked"]] == [iid] and not doc["done"]
    assert "batch-serving, which no pool is in" in doc["asked"][0]["why"]
    assert (ws / "cluster.yaml").read_bytes() == CLUSTER.encode()
    assert _state(ws, iid) == "open" and not _events(ws, cc.CHANGED)
    assert not (ws / "cluster-changes").exists()


def test_servers_in_a_new_namespace_wait_on_the_owner(ws):
    _rule_on(ws)
    iid = _item(ws, {"kind": "servers-undeclared-ns", "key": ["ns-two"],
                     "pool_id": "_cluster", "namespace": "ns-two", "servers": 2})
    doc = _pick(ws, environ=UNATTENDED)
    assert [a["item"] for a in doc["asked"]] == [iid] and not doc["done"]
    assert (ws / "cluster.yaml").read_bytes() == CLUSTER.encode()
    assert _state(ws, iid) == "open" and not _events(ws, cc.CHANGED)


def test_a_router_that_could_be_two_pools_asks(ws):
    two = CLUSTER.replace("""  - id: other
    namespace: other-serving
    inference_pool: other-ip""", """  - id: other
    namespace: main-serving
    server_label: {name: llm_d_ai_guide, value: other}
    inference_pool: main-prod-p""")
    (ws / "cluster.yaml").write_text(two)
    _rule_on(ws)
    iid = _item(ws, _new_router(ip="main-prod-d"))
    doc = _pick(ws)
    assert [a["item"] for a in doc["asked"]] == [iid] and "main, other" in doc["asked"][0]["why"]
    assert (ws / "cluster.yaml").read_text() == two and _state(ws, iid) == "open"


def test_an_epp_reporting_a_pools_ip_and_a_new_one_adds_the_new_one(ws):
    """oakwood's case (2026-12-02): an EPP reports g1 (declared) and g2."""
    _rule_on(ws)
    display = "other-serving/other-ip|other-ip-g2"
    _summary(ws, DAY, epps=[{"namespace": "other-serving", "name": "", "display": display,
                             "inference_pools": ["other-ip", "other-ip-g2"], "pool": None}])
    iid = _item(ws, {"kind": "unmapped-epp", "key": ["other-serving", display],
                     "pool_id": "_cluster", "namespace": "other-serving", "epp": display},
                choices=("fix", "not-watched", "say"))
    _pick(ws)
    assert _cluster(ws).pool("other").inference_pools == ("other-ip", "other-ip-g2")
    assert _state(ws, iid) == "handled"


def test_a_new_active_epp_is_confirmed_and_the_day_marked_mixed(ws):
    _rule_on(ws)
    iid = _item(ws, {"kind": "active-epp-changed", "key": ["main", "main-epp-v3"],
                     "pool_id": "main", "epp": "main-epp-v3"},
                kind="epp-rollout", choices=("confirm-epp", "wait", "say"))
    _pick(ws, environ=UNATTENDED)
    c = _cluster(ws)
    assert [e.name for e in c.active_epps("main")] == ["main-epp-v3"]
    assert c.epp("main-epp-v2", "main-serving").role == "spare"
    assert DAY in rollout.marked_mixed(ws)["main"]
    [ev] = _events(ws, "epp-confirmed")
    assert ev["source"] == standing_rule.SOURCE and ev["detail"]["standing_rule"]
    assert _state(ws, iid) == "handled"


def test_an_epp_already_active_changes_nothing_and_asks_nothing(ws):
    """maple's prefill and decode routers, both active in cluster.yaml."""
    _rule_on(ws)
    iid = _item(ws, {"kind": "active-epp-changed", "key": ["main", "main-epp-v2"],
                     "pool_id": "main", "epp": "main-epp-v2"},
                kind="epp-rollout", choices=("confirm-epp", "wait", "say"))
    doc = _pick(ws)
    assert doc["done"][0]["do"] == cp.NONE
    assert (ws / "cluster.yaml").read_text() == CLUSTER and _state(ws, iid) == "handled"


def test_a_split_is_watched_and_never_demotes(ws):
    """Backlog item 3: a split with one new EPP used to demote the old active
    one; now pick-up never edits on a split, two new EPPs or one."""
    _rule_on(ws)
    a = _item(ws, {"kind": "epps-split", "key": ["main", "a+b"], "pool_id": "main",
                   "epps": ["a", "b"]},
              kind="epp-rollout", choices=("confirm-epp", "wait", "say"))
    b = _item(ws, {"kind": "epps-split", "key": ["main", "main-epp-v2+main-epp-v3"],
                   "pool_id": "main", "epps": ["main-epp-v2", "main-epp-v3"]},
              kind="epp-rollout", choices=("confirm-epp", "wait", "say"))
    doc = _pick(ws)
    assert not doc["asked"] and {d["do"] for d in doc["done"]} == {cp.WAIT}
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert _state(ws, a) == _state(ws, b) == "handled"
    assert not _events(ws, "epp-confirmed")


def test_servers_two_pools_claim_ask(ws):
    _rule_on(ws)
    iid = _item(ws, {"kind": "server-in-two-pools", "key": ["main-serving", "x"],
                     "pool_id": "_cluster", "namespace": "main-serving"},
                choices=("fix", "wait", "say"))
    assert [a["item"] for a in _pick(ws)["asked"]] == [iid]


# --------------------------------------------------------------------------- #
# A pool with no servers: 3 days in a row
# --------------------------------------------------------------------------- #


def _quiet_day(ws, day, *, loose=False, unrouted=None):
    servers = {"inputs": {"by_label": "ok"},
               "pools": {"other": {"servers_counted": 0, "namespace": "other-serving"},
                         "main": {"servers_counted": 4, "namespace": "main-serving"}},
               "unassigned": ([{"namespace": "other-serving", "pod": "p1",
                                "message": "m", "servers": 1}] if loose else [])}
    if unrouted is not None:
        servers["unrouted"] = {"namespaces": {"other-serving": unrouted}}
    _summary(ws, day, servers=servers)


def test_a_pool_with_no_servers_is_retired_on_the_third_day(ws):
    _rule_on(ws)
    _quiet_day(ws, "2026-11-26")
    iid = _item(ws, {"kind": "pool-no-servers", "key": ["other"], "pool_id": "other",
                     "namespace": "other-serving"}, day="2026-11-26",
                choices=("retire", "fix", "wait", "say"))
    doc = _pick(ws)
    assert doc["done"][0]["do"] == cp.WAIT and _state(ws, iid) == "handled"
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    _quiet_day(ws, "2026-11-27")
    _pick(ws)
    assert "other" in _cluster(ws).pool_ids()
    _quiet_day(ws, "2026-11-28")
    doc = _pick(ws, environ=UNATTENDED)
    assert doc["done"][0]["ref"] == "quiet-other-2026-11-28"
    assert "other" not in _cluster(ws).pool_ids()
    assert "# - id: other" in (ws / "cluster.yaml").read_text().replace("#   ", "# ")
    assert not _pick(ws)["done"]                                    # safe twice


def test_a_quiet_pool_whose_namespace_has_loose_servers_is_not_retired(ws):
    _rule_on(ws)
    for d in ("2026-11-26", "2026-11-27", "2026-11-28"):
        _quiet_day(ws, d, loose=True)
    iid = _item(ws, {"kind": "pool-no-servers", "key": ["other"], "pool_id": "other",
                     "namespace": "other-serving"}, choices=("retire", "fix", "wait", "say"))
    doc = _pick(ws)
    assert [a["item"] for a in doc["asked"]] == [iid] and "label" in doc["asked"][0]["why"]
    assert "other" in _cluster(ws).pool_ids()


@pytest.mark.parametrize("unrouted", [
    {"state": "unrouted", "pods": ["p1"]},
    {"state": "not_placed", "servers": 1, "epps": [{"epp": "e", "why": "gave no endpoint list"}]},
], ids=["in-no-list", "not-placed"])
def test_a_quiet_pool_whose_namespace_has_servers_in_no_endpoint_list_is_not_retired(
        ws, unrouted):
    """Issue 177 step 3: servers in no endpoint list are a footnote, not a
    card, but they still keep pick-up from taking the pool as gone."""
    _rule_on(ws)
    for d in ("2026-11-26", "2026-11-27", "2026-11-28"):
        _quiet_day(ws, d, unrouted=unrouted)
    _item(ws, {"kind": "pool-no-servers", "key": ["other"], "pool_id": "other",
               "namespace": "other-serving"}, choices=("retire", "fix", "wait", "say"))
    doc = _pick(ws)
    assert len(doc["asked"]) == 1 and "label" in doc["asked"][0]["why"]
    assert "other" in _cluster(ws).pool_ids()


# --------------------------------------------------------------------------- #
# Safe twice, dry run, the page
# --------------------------------------------------------------------------- #


def test_safe_twice_and_a_dry_run_writes_nothing(ws):
    _rule_on(ws)
    iid = _item(ws, _new_router())
    before = sorted(p.name for p in ws.rglob("*"))
    doc = _pick(ws, dry_run=True)
    assert doc["done"] and sorted(p.name for p in ws.rglob("*")) == before
    assert _state(ws, iid) == "open"
    _pick(ws)
    text = (ws / "cluster.yaml").read_text()
    assert not _pick(ws)["done"] and (ws / "cluster.yaml").read_text() == text
    assert len(_events(ws, cc.CHANGED)) == 1


def test_an_undone_change_is_not_made_again(ws):
    """The owner puts the old file back by hand: the item is handled, so
    the same change is not picked up again."""
    _rule_on(ws)
    _item(ws, _new_router())
    _pick(ws)
    (ws / "cluster.yaml").write_text(CLUSTER)
    _pick(ws)
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_the_session_names_the_command():
    from ascender import moving_on
    assert moving_on.COMMANDS["pickup"] == "ascender cluster pick-up"
    assert standing_rule.SESSION_STEPS["pickup"] == standing_rule.CLUSTER_CHANGE


def test_done_shows_the_change_ascender_handled_by_itself(ws):
    """The handled item is on Done's Handled list, and its card says who
    handled it: the pick-up command (cp.BY)."""
    from ascender.ui import api, lists
    _rule_on(ws)
    iid = _item(ws, _new_router())
    _pick(ws)
    v = api.inbox_view(ws, "done")
    [handled] = [g for g in v["groups"] if g["key"] == lists.HANDLED]
    [c] = [c for c in handled["cards"] if c.get("item_id") == iid]
    assert c["kind"] == "handled" and f"by {cp.BY}" in c["note"]


def test_needs_you_says_what_ascender_handled_by_itself_this_week(ws):
    from ascender.ui import api
    _rule_on(ws)
    _item(ws, _new_router())
    _pick(ws)
    for folder in ("needs", "done"):
        v = api.inbox_view(ws, folder)
        assert v["pickup"] == {"count": 1, "words": "Ascender handled 1 cluster change by "
                                                    "itself this week, without asking you"}


# --------------------------------------------------------------------------- #
# Routers that serve together (backlog item 3)
# --------------------------------------------------------------------------- #


AA_CLUSTER = CLUSTER.replace("    expected_servers: 4\n",
                             "    expected_servers: 4\n    epp_mode: active-active\n")
AA_THREE = AA_CLUSTER.replace("  - {name: other-epp",
                              "  - {name: main-epp-v3, pool: main, role: active, since: null}\n"
                              "  - {name: other-epp")


def test_routers_together_make_the_pool_active_active_under_the_rule(ws):
    _rule_on(ws)
    iid = _item(ws, {"kind": "epps-together", "key": ["main", "main-epp-v2+main-epp-v3"],
                     "pool_id": "main", "epps": ["main-epp-v2", "main-epp-v3"], "days": 3},
                choices=("active-active", "wait", "say"))
    _pick(ws, environ=UNATTENDED)
    c = _cluster(ws)
    assert c.epp_mode("main") == "active-active"
    assert sorted(e.name for e in c.active_epps("main")) == ["main-epp-v2", "main-epp-v3"]
    assert c.epp("main-epp-v3", "main-serving").since == DAY
    assert "# confirmed by the owner" in (ws / "cluster.yaml").read_text()
    assert _state(ws, iid) == "handled"


def test_routers_together_wait_on_the_owner_with_the_rule_off(ws):
    iid = _item(ws, {"kind": "epps-together", "key": ["main", "main-epp-v2+main-epp-v3"],
                     "pool_id": "main", "epps": ["main-epp-v2", "main-epp-v3"]},
                choices=("active-active", "wait", "say"))
    doc = _pick(ws)
    assert [a["item"] for a in doc["asked"]] == [iid]
    assert (ws / "cluster.yaml").read_text() == CLUSTER and _state(ws, iid) == "open"


def test_a_router_that_joins_an_active_active_pool_is_added(ws):
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    _rule_on(ws)
    iid = _item(ws, {"kind": "router-joined", "key": ["main", "main-epp-v3"],
                     "pool_id": "main", "epp": "main-epp-v3"},
                choices=("add", "wait", "say"))
    _pick(ws)
    c = _cluster(ws)
    assert sorted(e.name for e in c.active_epps("main")) == ["main-epp-v2", "main-epp-v3"]
    assert c.epp("main-epp-v1", "main-serving").role == "spare"
    assert _state(ws, iid) == "handled"


def test_a_router_that_joins_a_one_mode_pool_asks(ws):
    _rule_on(ws)
    iid = _item(ws, {"kind": "router-joined", "key": ["main", "main-epp-v3"],
                     "pool_id": "main", "epp": "main-epp-v3"},
                choices=("add", "wait", "say"))
    assert [a["item"] for a in _pick(ws)["asked"]] == [iid]


def _router_day(ws, day, left):
    _summary(ws, day, pools={"main": {"mode": "active-active", "status": "ok",
                                      "router_changes": {"joined": [], "left": list(left)}}})
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    doc = json.loads(p.read_text())
    doc["cluster_checks"]["traffic"]["cluster"]["inputs"] = {"traffic": "ok", "epp_pools": "ok"}
    p.write_text(json.dumps(doc))


def test_a_router_that_left_is_retired_after_three_quiet_days(ws):
    (ws / "cluster.yaml").write_text(AA_THREE)
    _rule_on(ws)
    _router_day(ws, "2026-11-26", ["main-epp-v3"])
    iid = _item(ws, {"kind": "router-left", "key": ["main", "main-epp-v3"],
                     "pool_id": "main", "epp": "main-epp-v3"}, day="2026-11-26",
                choices=("retire", "wait", "say"))
    doc = _pick(ws)
    assert doc["done"][0]["do"] == cp.WAIT and _state(ws, iid) == "handled"
    assert _cluster(ws).epp("main-epp-v3", "main-serving").role == "active"
    _router_day(ws, "2026-11-27", ["main-epp-v3"])
    _pick(ws)
    assert _cluster(ws).epp("main-epp-v3", "main-serving").role == "active"
    _router_day(ws, "2026-11-28", ["main-epp-v3"])
    doc = _pick(ws)
    e = _cluster(ws).epp("main-epp-v3", "main-serving")
    assert (e.role, e.since) == ("retired", "2026-11-26")
    assert doc["done"][-1]["ref"] == "quiet-router-main-main-epp-v3-2026-11-28"
    assert _cluster(ws).epp("main-epp-v2", "main-serving").role == "active"


def test_a_router_back_with_traffic_is_not_retired(ws):
    (ws / "cluster.yaml").write_text(AA_THREE)
    _rule_on(ws)
    _router_day(ws, "2026-11-26", ["main-epp-v3"])
    _router_day(ws, "2026-11-27", [])
    _router_day(ws, "2026-11-28", ["main-epp-v3"])
    _pick(ws)
    assert _cluster(ws).epp("main-epp-v3", "main-serving").role == "active"


# --------------------------------------------------------------------------- #
# A new namespace with servers and traffic: one card, and the owner's yes
# adds one pool, in either order (#419, #423)
# --------------------------------------------------------------------------- #


def _two_cards(ws):
    servers = _item(ws, {"kind": "servers-undeclared-ns", "key": ["ns-two"],
                         "pool_id": "_cluster", "namespace": "ns-two", "servers": 2})
    traffic = _item(ws, _new_router(ip="pool-b", ns="ns-two", epps=("pool-b-epp",)))
    return servers, traffic


@pytest.mark.parametrize("servers_first", [True, False])
def test_a_new_namespace_with_both_cards_asks_once_and_a_yes_adds_one_pool(
        ws, monkeypatch, servers_first):
    _rule_on(ws)
    servers, traffic = _two_cards(ws)
    walk = inbox.walk
    first = servers if servers_first else traffic

    def ordered(w):
        return sorted(walk(w), key=lambda it: it["item_id"] != first)
    monkeypatch.setattr(cp.inbox, "walk", ordered)
    doc = _pick(ws)
    assert (ws / "cluster.yaml").read_bytes() == CLUSTER.encode()
    assert [a["item"] for a in doc["asked"]] == [traffic]
    assert _state(ws, traffic) == "open" and _state(ws, servers) == "handled"
    open_cards = [it for it in inbox.walk(ws) if it["state"] == "open"]
    assert [it["item_id"] for it in open_cards] == [traffic]
    # The owner's yes on the one open card adds one pool.
    cc.apply_pool_change(ws, inbox.find_item(ws, traffic),
                         {"choice": "declare", "who": WHO, "value": None},
                         source="chat", environ={})
    c = _cluster(ws)
    assert [p.id for p in c.pools_in_namespace("ns-two")] == ["pool-b"]
    assert c.pool("pool-b").inference_pools == ("pool-b",)
    [ev] = _events(ws, cc.CHANGED)
    assert ev["who"] == WHO and ev["source"] == "chat"
    after = (ws / "cluster.yaml").read_bytes()
    _pick(ws)
    assert (ws / "cluster.yaml").read_bytes() == after and len(_events(ws, cc.CHANGED)) == 1


def test_a_dry_run_says_the_servers_card_needs_no_answer_of_its_own(ws):
    _rule_on(ws)
    servers, traffic = _two_cards(ws)
    doc = _pick(ws, dry_run=True)
    done = {d["item"]: d for d in doc["done"]}
    assert [a["item"] for a in doc["asked"]] == [traffic]
    assert done[servers]["do"] == cp.NONE and traffic in done[servers]["why"]
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert _state(ws, servers) == _state(ws, traffic) == "open"


def test_the_servers_card_names_the_router_card_that_asks(ws):
    """The traffic card asks: the servers card does not add a bare pool
    beside it, and its handled result says which card to answer."""
    _rule_on(ws)
    servers = _item(ws, {"kind": "servers-undeclared-ns", "key": ["ns-two"],
                         "pool_id": "_cluster", "namespace": "ns-two", "servers": 2})
    traffic = _item(ws, dict(_new_router(ip="pool-b", ns="ns-two"),
                             provisional_for=["main", "other"]))
    doc = _pick(ws)
    assert [a["item"] for a in doc["asked"]] == [traffic]
    (done,) = doc["done"]
    assert done["item"] == servers and traffic in done["result"]
    assert (ws / "cluster.yaml").read_text() == CLUSTER


# --------------------------------------------------------------------------- #
# The owner's declare on a servers-undeclared-ns card (#419)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value, pid", [(None, "ns-two"), ("pool-b", "pool-b")])
def test_the_owners_declare_on_a_new_namespace_adds_its_pool(ws, value, pid):
    iid = _item(ws, {"kind": "servers-undeclared-ns", "key": ["ns-two"],
                     "pool_id": "_cluster", "namespace": "ns-two", "servers": 2})
    item = inbox.find_item(ws, iid)
    res = cc.apply_pool_change(ws, item, {"choice": "declare", "who": WHO, "value": value},
                               source="chat", environ={})
    assert [p.id for p in _cluster(ws).pools_in_namespace("ns-two")] == [pid]
    [ev] = _events(ws, cc.CHANGED)
    assert ev["who"] == WHO and ev["detail"]["item"] == iid
    assert (ws / res["backup"]).read_text() == CLUSTER


def test_the_owners_declare_on_a_new_namespace_never_reuses_a_pool_id(ws):
    iid = _item(ws, {"kind": "servers-undeclared-ns", "key": ["ns-two"],
                     "pool_id": "_cluster", "namespace": "ns-two", "servers": 2})
    with pytest.raises(cc.ClusterChangeError, match="pool other is already declared"):
        cc.ops_for_pool_change(ws, inbox.find_item(ws, iid), "declare", "other")
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_the_owners_declare_on_a_namespace_declared_since_changes_nothing(ws):
    iid = _item(ws, {"kind": "servers-undeclared-ns", "key": ["main-serving"],
                     "pool_id": "_cluster", "namespace": "main-serving", "servers": 2})
    ops, why = cc.ops_for_pool_change(ws, inbox.find_item(ws, iid), "declare", None)
    assert ops == [] and "holds pool main now" in why


def test_every_edit_a_pool_card_offers_can_be_made(ws):
    """Each choice a pool-change card offers that edits cluster.yaml drafts its
    edit, so the owner's answer never fails for the card's own kind."""
    from ascender.changes import run as changes_run
    (ws / "cluster.yaml").write_text(AA_CLUSTER)
    things = {
        "possible-new-pool": _new_router(ip="pool-b", ns="ns-two"),
        "unmapped-epp": {"kind": "unmapped-epp", "key": ["main-serving", "x-epp"]},
        "epp-reports-other": {"kind": "epp-reports-other", "key": ["main-epp-v2"]},
        "server-in-no-pool": {"kind": "server-in-no-pool", "key": ["main-serving", "pod-1"]},
        "server-in-two-pools": {"kind": "server-in-two-pools", "key": ["main-serving", "p"]},
        "servers-undeclared-ns": {"kind": "servers-undeclared-ns", "key": ["ns-two"],
                                  "namespace": "ns-two", "servers": 2},
        "pool-no-servers": {"kind": "pool-no-servers", "key": ["other"], "pool_id": "other"},
        "epps-together": {"kind": "epps-together", "key": ["main", "main-epp-v2+main-epp-v3"],
                          "pool_id": "main", "epps": ["main-epp-v2", "main-epp-v3"]},
        "router-joined": {"kind": "router-joined", "key": ["main", "main-epp-v3"],
                          "pool_id": "main", "epp": "main-epp-v3"},
        "router-left": {"kind": "router-left", "key": ["main", "main-epp-v2"],
                        "pool_id": "main", "epp": "main-epp-v2"},
    }
    fix = "server_label main=llm_d_ai_guide=main-prod-2"
    seen = set()
    for table, choices in changes_run._POOL_CHOICES.items():
        kind = table.split("/")[0]
        for choice, _means in choices:
            if choice not in changes_run.EDIT_CHOICES:
                continue
            iid = _item(ws, things[kind])
            ops, _why = cc.ops_for_pool_change(ws, inbox.find_item(ws, iid), choice,
                                               fix if choice == "fix" else None)
            assert ops, (table, choice)
            seen.add(kind)
    assert "servers-undeclared-ns" in seen and set(things) <= seen


@pytest.mark.parametrize("rule_on", [False, True], ids=["rule-off", "rule-on"])
def test_servers_a_set_of_pools_lists_share_ask_as_one_card(ws, rule_on):
    """The one card per set of pools (issue #420) still asks, with the
    standing rule on or off, and cluster.yaml is not changed."""
    if rule_on:
        _rule_on(ws)
    iid = _item(ws, {"kind": "server-in-two-pools", "key": ["main-serving", "main+other"],
                     "pool_id": "_cluster", "namespace": "main-serving",
                     "pools": ["main", "other"], "pods": ["p-0", "p-1"], "servers": 2,
                     "from": "endpoint_lists"},
                choices=("wait", "say"))
    doc = _pick(ws)
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    if rule_on:
        assert [a["item"] for a in doc["asked"]] == [iid]
    assert _state(ws, iid) == "open"
