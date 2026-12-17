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
