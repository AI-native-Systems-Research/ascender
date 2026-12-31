"""Card expiry (issue 177 step 3): an earlier day's pool card whose question
is gone closes itself, and says why (ascender/changes/expiry.py).

Every name and day here is made up (the oak, elm and pine pools of the
phase 3 fakes); no test reads real data or a real workspace.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import inbox, ledger, standing_rule, unattended
from ascender.changes import expiry, run
from detectors.core import scope

AT = "2026-11-24T10:00:00Z"
D1, D2, D3, D4 = "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"
NS = fk.NS["pine"]
STRAY = "pine-stray-0"
BOTH = "pine-both-0"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _checks(*, stray=False, both=False, empty=(), servers_ok=True, new_pools=(),
            provisional=None):
    c = f5.cluster_checks(no_servers=empty, servers_ok=servers_ok, new_pools=new_pools)
    sv = c["servers"]
    if stray:
        sv["unassigned"] = [{"namespace": NS, "pod": STRAY, "servers": 1,
                             "message": f"server {STRAY} in {NS} is in no pool"}]
    if both:
        sv["in_two_pools"] = [{"namespace": NS, "pod": BOTH, "servers": 1,
                               "pools": ["pine", "oak"],
                               "message": f"server {BOTH} in {NS} is in two pools"}]
    if provisional:
        ns, ip, pp = provisional
        c["traffic"]["cluster"]["inference_pools"] = [
            {"namespace": ns, "name": ip, "provisional_pool": pp}]
    return c


def _days(ws, plan):
    for day, checks in plan.items():
        f5.write_snapshot(ws, day, checks=checks)
    assert run.run(ws, at=AT, out=lambda _l: None) == 0


def _cards(ws, day):
    """{thing kind: item ID} for the pool cards raised on `day`."""
    doc = json.loads(run.path_for(ws, day).read_text())
    return {r["key"][0]: r["item_id"] for r in doc.get("inbox") or []
            if r.get("kind") == "pool-change"}


def _states(ws):
    return {it["item_id"]: it["state"] for it in inbox.walk(ws)}


def _end(ws, day):
    return expiry.end_cleared(ws, day, scope.load_cluster(ws / "cluster.yaml"), AT)


def _three_then_clear(ws, d3=None):
    _days(ws, {D1: _checks(), D2: _checks(stray=True, both=True, empty=["elm"]),
               D3: d3 if d3 is not None else _checks()})
    cards = _cards(ws, D2)
    assert set(cards) >= {"server-in-no-pool", "server-in-two-pools", "pool-no-servers"}
    return cards


@pytest.mark.parametrize("rule_on", [False, True], ids=["rule-off", "rule-on"])
def test_each_server_kind_closes_once_a_later_day_shows_it_gone(ws, rule_on):
    if rule_on:
        standing_rule.turn_on(ws, who="Avery", environ={})
    cards = _three_then_clear(ws)
    yaml_before = (ws / "cluster.yaml").read_bytes()
    events = ledger.workspace_events(ws)
    events_before = events.read_bytes() if events.is_file() else None
    res = _end(ws, D3)
    want = {cards[k] for k in ("server-in-no-pool", "server-in-two-pools", "pool-no-servers")}
    assert set(res["cleared"]) == want
    states = _states(ws)
    assert all(states[i] == "handled" for i in want)
    rows = inbox.handled(ws)
    assert all(rows[i]["by"] == expiry.BY and rows[i]["answer_digest"] is None
               and rows[i]["result"].startswith(f"not needed: on {D3}") for i in want)
    assert STRAY in rows[cards["server-in-no-pool"]]["result"]
    assert "counted again" in rows[cards["pool-no-servers"]]["result"]
    # Nothing is changed or answered for the owner.
    assert (ws / "cluster.yaml").read_bytes() == yaml_before
    assert (events.read_bytes() if events.is_file() else None) == events_before
    assert not any(inbox.answer_path(ws, i).exists() for i in want)
    # Safe to run twice.
    assert _end(ws, D3) == {k: [] for k in expiry.PARTS}


def test_a_day_whose_servers_were_not_read_closes_nothing(ws):
    cards = _three_then_clear(ws, _checks(servers_ok=False))
    assert _end(ws, D3)["cleared"] == []
    assert all(_states(ws)[i] == "open" for i in cards.values())


def test_a_card_a_later_stored_day_still_shows_stays_open(ws):
    cards = _three_then_clear(ws)
    f5.write_snapshot(ws, D4, checks=_checks(stray=True))
    res = _end(ws, D3)
    assert cards["server-in-no-pool"] not in res["cleared"]
    assert cards["server-in-two-pools"] in res["cleared"]
    assert _states(ws)[cards["server-in-no-pool"]] == "open"


def test_same_day_and_newer_cards_are_left_alone(ws):
    _days(ws, {D1: _checks(), D2: _checks(), D3: _checks(stray=True)})
    card = _cards(ws, D3)["server-in-no-pool"]
    # The card's own day, and an older day ticked again out of order.
    assert _end(ws, D3)["cleared"] == []
    assert _end(ws, D2)["cleared"] == []
    assert _states(ws)[card] == "open"


def test_a_card_the_owner_answered_is_left_to_that_answer(ws):
    cards = _three_then_clear(ws)
    iid = cards["server-in-no-pool"]
    p = inbox.answer_path(ws, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("choice: wait\n")
    assert iid not in _end(ws, D3)["cleared"]
    assert _states(ws)[iid] == "answered"


def test_a_possible_new_pool_card_closes_once_its_row_is_provisional(ws):
    new = [("far-serving", "far-pool")]
    _days(ws, {D1: _checks(), D2: _checks(new_pools=new),
               D3: _checks(provisional=("far-serving", "far-pool", "far-provisional"))})
    card = _cards(ws, D2)["possible-new-pool"]
    res = _end(ws, D3)
    assert res["cleared"] == [card]
    assert "provisional pool far-provisional" in inbox.handled(ws)[card]["result"]


def test_a_possible_new_pool_that_is_merely_gone_stays_open(ws):
    _days(ws, {D1: _checks(), D2: _checks(new_pools=[("far-serving", "far-pool")]),
               D3: _checks()})
    card = _cards(ws, D2)["possible-new-pool"]
    assert card not in _end(ws, D3)["cleared"]
    assert _states(ws)[card] == "open"


def test_the_tick_line_for_closed_pool_cards():
    def n(k, one):
        return f"{k} {one}" + ("" if k == 1 else "s")
    assert expiry.lines({"cleared": ["a", "b"]}, n) == [
        "  change check: 2 pool questions of an earlier day closed, not needed: what they "
        "asked about is gone (each card says why)"]
    assert expiry.lines({k: [] for k in expiry.PARTS}, n) == []
    src = (Path(__file__).resolve().parents[1] / "ascender" / "tick.py").read_text()
    assert "expiry.end_cleared(ws, snap_id, cluster, at)" in src
    assert "expiry.lines(ended, _n)" in src


# --- days scoped by the endpoint lists (issue 177 step 3 review) -----------------------

def _lists_day(c, *, usable=("oak", "elm", "pine"), by_lists=(), unrouted=None,
               provisional=()):
    """Mark checks `c` as a day whose endpoint lists were read: each pool's
    InferencePool `<pool>-pool` has a list (usable or not); `by_lists`
    pools are placed by the lists; `unrouted` is the servers check's
    footnote; `provisional` adds provisional pools (id, InferencePool)."""
    tr = c["traffic"]
    ips = {}
    for p in fk.POOLS:
        tr["pools"][p]["inference_pools"] = [{"name": f"{p}-pool"}]
        ips[f"{fk.NS[p]}/{p}-pool"] = (
            {"state": "usable", "servers": [f"{p}-0"], "why": None} if p in usable else
            {"state": "unusable", "servers": [], "why": "its endpoint names are IP addresses"})
    tr["cluster"]["endpoint_lists"] = {"status": "ok", "inference_pools": ips}
    sv = c["servers"]
    sv["inputs"]["endpoint_lists"] = "ok"
    for p in by_lists:
        sv["pools"][p]["servers_from"] = "endpoint_lists"
    sv["unrouted"] = {"namespaces": dict(unrouted or {})}
    if provisional:
        sv["provisional_pools"] = {pid: {"namespace": NS, "inference_pool": ip,
                                         "servers": []} for pid, ip in provisional}
    return c


def _lists_both(c, pools=("pine", "oak")):
    c["servers"]["in_two_pools"] = [{"namespace": NS, "pod": BOTH, "servers": 1,
                                     "pools": list(pools), "from": "endpoint_lists",
                                     "message": f"server {BOTH} in {NS} is in the endpoint "
                                                "lists of two pools"}]
    return c


@pytest.mark.parametrize("d3,closes", [
    ("label", False), ("lists-unusable", False), ("lists", True)])
def test_a_card_from_the_endpoint_lists_needs_a_lists_day_to_close(ws, d3, closes):
    day3 = {"label": _checks(),
            "lists-unusable": _lists_day(_checks(), usable=("oak", "elm")),
            "lists": _lists_day(_checks())}[d3]
    _days(ws, {D1: _lists_day(_checks()), D2: _lists_both(_lists_day(_checks())), D3: day3})
    card = _cards(ws, D2)["server-in-two-pools"]
    res = _end(ws, D3)
    assert (card in res["cleared"]) is closes
    if closes:
        assert "in the endpoint lists of pools oak and pine together any more" in \
            inbox.handled(ws)[card]["result"]
    else:
        assert _states(ws)[card] == "open"


@pytest.mark.parametrize("state", ["not_placed", "names_not_known"])
def test_a_day_that_cannot_place_the_servers_closes_no_stray_card(ws, state):
    entry = ({"state": "not_placed", "servers": 1, "pods": [STRAY],
              "epps": [{"epp": "pine-epp-v1", "why": "gave no endpoint list"}]}
             if state == "not_placed" else {"state": state, "why": "no stored vLLM series"})
    cards = _three_then_clear(ws, _lists_day(_checks(), unrouted={NS: entry}))
    card = cards["server-in-no-pool"]
    assert card not in _end(ws, D3)["cleared"]
    assert _states(ws)[card] == "open"


def test_a_stray_in_no_endpoint_list_closes_saying_the_view_notes_it(ws):
    cards = _three_then_clear(ws, _lists_day(_checks(), unrouted={
        NS: {"state": "unrouted", "pods": [STRAY]}}))
    card = cards["server-in-no-pool"]
    assert card in _end(ws, D3)["cleared"]
    why = inbox.handled(ws)[card]["result"]
    assert f"server {STRAY} in {NS} is in no endpoint list we saw" in why
    assert "not asked about" in why


def test_a_stray_card_closes_on_the_first_day_scoped_by_the_lists(ws):
    cards = _three_then_clear(ws, _lists_day(_checks(), by_lists=("pine",)))
    card = cards["server-in-no-pool"]
    assert card in _end(ws, D3)["cleared"]
    assert "placed servers by the EPPs' endpoint lists" in inbox.handled(ws)[card]["result"]


def test_a_possible_new_pool_closes_once_the_one_pool_that_lost_its_router_runs_on_it(ws):
    new = [(NS, "pine-new")]
    d3 = _lists_day(_checks(new_pools=new))
    d3["traffic"]["cluster"]["findings"][0]["provisional_for"] = ["pine"]
    _days(ws, {D1: _checks(), D2: _checks(new_pools=new), D3: d3})
    card = _cards(ws, D2)["possible-new-pool"]
    assert "possible-new-pool" not in _cards(ws, D3)     # quiet: no card on D3
    res = _end(ws, D3)
    assert res["cleared"] == [card]
    assert "the only pool there that lost its router" in inbox.handled(ws)[card]["result"]


def test_a_provisional_pool_overlapping_a_pool_asks_and_says_how_to_merge(ws):
    """A new InferencePool watched as provisional pool `canary` lists a
    server pine's list names too: its possible-new-pool asks (the owner can
    add it to pine), and the in-two-pools card says so."""
    def day():
        c = _lists_day(_checks(new_pools=[(NS, "canary")]), provisional=[("canary", "canary")])
        c["traffic"]["cluster"]["findings"][0]["provisional_pool"] = "canary"
        return _lists_both(c, pools=("canary", "pine"))
    _days(ws, {D1: _lists_day(_checks()), D2: day()})
    doc = json.loads(run.path_for(ws, D2).read_text())
    new = {t["kind"]: t for t in doc["pools"]["new"]}
    assert not new["possible-new-pool"].get("quiet")
    assert new["server-in-two-pools"]["provisional"] == [
        {"pool": "canary", "inference_pool": "canary"}]
    cards = _cards(ws, D2)
    assert {"possible-new-pool", "server-in-two-pools"} <= set(cards)
    rec = next(r for r in doc["inbox"] if r["item_id"] == cards["server-in-two-pools"])
    text = (ws / rec["path"]).read_text()
    assert "Nothing in cluster.yaml can settle this" not in text
    assert "--add-inference-pool POOL=canary" in text


def test_the_empty_pool_headline_names_the_card_only_while_it_is_open(ws):
    from ascender import view
    _three_then_clear(ws)
    assert view.open_empty_pool_cards(ws) == {"elm"}
    _end(ws, D3)
    assert view.open_empty_pool_cards(ws) == set()


def test_the_tick_closes_cleared_cards(ws):
    from ascender import tick
    cards = _three_then_clear(ws)
    lines: list[str] = []
    res = tick.process_day(ws, D3, cluster=scope.load_cluster(ws / "cluster.yaml"), at=AT,
                           out=lines.append)
    want = {cards[k] for k in ("server-in-no-pool", "server-in-two-pools", "pool-no-servers")}
    assert set(res["cleared_items_ended"]) == want
    assert any("pool questions of an earlier day closed" in ln for ln in lines)
