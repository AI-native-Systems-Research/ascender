"""One card per namespace and exact set of pools whose endpoint lists share
servers, not one per pod (issue #420).

Every name and day here is made up (the oak, elm and pine pools of the
phase 3 fakes, and pod names like pine-a-0); no test reads real data or a
real workspace.
"""
from __future__ import annotations

import json

import pytest

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import detect, inbox, ledger, unattended
from ascender.cases import change_answers
from ascender.changes import expiry, pools as poolmod, run
from detectors.core import scope

AT = "2026-11-24T10:00:00Z"
D1, D2, D3, D4, D5 = "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25"
NS = fk.NS["pine"]
KIND = "server-in-two-pools"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _pods(n, stem="pine-a"):
    return [f"{stem}-{i:02d}" for i in range(n)]


def _day(shared=(), *, usable=("oak", "elm", "pine"), lists=True):
    """A day's cluster checks. `shared`: (pools, pods) pairs, each pod in
    the endpoint lists of those pools. `usable`: the pools whose lists were
    usable that day."""
    c = f5.cluster_checks()
    tr = c["traffic"]
    if lists:
        ips = {}
        for p in fk.POOLS:
            tr["pools"][p]["inference_pools"] = [{"name": f"{p}-pool"}]
            ips[f"{fk.NS[p]}/{p}-pool"] = (
                {"state": "usable", "servers": [f"{p}-0"], "why": None} if p in usable else
                {"state": "unusable", "servers": [], "why": "its endpoint names are IP "
                                                           "addresses"})
        tr["cluster"]["endpoint_lists"] = {"status": "ok", "inference_pools": ips}
        c["servers"]["inputs"]["endpoint_lists"] = "ok"
        c["servers"]["unrouted"] = {"namespaces": {}}
    rows = []
    for pools, pods in shared:
        for pod in pods:
            rows.append({"namespace": NS, "label_value": None, "servers": 1, "pod": pod,
                         "pools": sorted(pools), "from": "endpoint_lists",
                         "message": f"server {pod} in {NS} is in the endpoint lists of pools "
                                    f"{' and '.join(sorted(pools))}"})
    c["servers"]["in_two_pools"] = rows
    return c


def _write(ws, plan):
    for day, checks in plan.items():
        f5.write_snapshot(ws, day, checks=checks)


def _tick(ws, *days):
    """The change check, then card expiry, for each day in turn (as the tick
    runs them)."""
    cluster = scope.load_cluster(ws / "cluster.yaml")
    all_days = run.snapshot_days(ws)
    out = {}
    for d in days:
        doc = run.process_day(ws, d, cluster=cluster, days=all_days, at=AT)
        ended = expiry.end_cleared(ws, d, cluster, AT)
        out[d] = (doc, ended)
    return out


def _cards(ws):
    """{item ID: item} for every pool-change card about servers in two pools."""
    out = {}
    for it in inbox.walk(ws):
        if it.get("kind") != "pool-change":
            continue
        doc = json.loads(run.path_for(ws, it["day"]).read_text())
        rec = next(r for r in doc["inbox"] if r["item_id"] == it["item_id"])
        if rec["key"][0] == KIND:
            out[it["item_id"]] = dict(it, key=rec["key"])
    return out


def _text(ws, iid):
    return (inbox.inbox_dir(ws) / f"{iid}.md").read_text()


AB = ("oak", "pine")


def test_forty_shared_pods_give_one_card_naming_both_pools(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))])})
    _tick(ws, D1, D2)
    cards = _cards(ws)
    assert len(cards) == 1
    [card] = cards.values()
    assert card["key"] == [KIND, NS, "oak+pine"]
    text = _text(ws, card["item_id"])
    assert "40 servers in pine-serving are in the endpoint lists of pools oak and pine" in text
    assert "pine-a-00, pine-a-01, pine-a-02, pine-a-03, pine-a-04 and 35 more" in text
    assert "pine-a-05" not in text.split("\n---\n", 1)[1]
    assert card["choices"] == ["wait", "say"]
    # merging is explained, and the card edits nothing
    assert "Merging helps only when pools oak and pine are really one pool" in text
    assert "--add-inference-pool oak=pine-pool --retire-pool pine" in text
    assert "Ascender never edits cluster.yaml for this card" in text
    assert "Ascender stops asking about these pools while the overlap lasts, and the daily " \
           "view still shows it" in text
    assert "the same servers are checked for each of these pools, and one problem may show " \
           "up as a finding of each" in text


def test_the_daily_view_has_one_to_confirm_line_for_the_set(ws):
    cluster = scope.load_cluster(ws / "cluster.yaml")
    c = _day([(AB, _pods(40))])
    for p in fk.POOLS:
        c["traffic"]["pools"][p].update({"report": [], "epp_rules_stopped": False})
    c["servers"]["pools"] = {p: dict(v, notes=[]) for p, v in c["servers"]["pools"].items()}
    lines = [r for r in detect.changes_from_checks(cluster, c)
             if r["kind"] == "server_in_two_pools"]
    assert len(lines) == 1
    assert lines[0]["message"].startswith("40 servers in pine-serving are in the endpoint "
                                          "lists of pools oak and pine")


def test_a_pod_also_in_a_third_pools_list_gives_a_second_card(ws):
    abc = ("elm", "oak", "pine")
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(39)), (abc, ["pine-c-00"])])})
    _tick(ws, D1, D2)
    keys = sorted(c["key"][2] for c in _cards(ws).values())
    assert keys == ["elm+oak+pine", "oak+pine"]
    first = next(c for c in _cards(ws).values() if c["key"][2] == "oak+pine")
    assert "39 servers" in _text(ws, first["item_id"])
    assert "pine-c-00" not in _text(ws, first["item_id"])


def test_new_pod_names_the_next_day_make_no_new_card(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))]),
                D3: _day([(AB, _pods(40, stem="pine-b"))])})
    res = _tick(ws, D1, D2, D3)
    assert len(_cards(ws)) == 1
    [card] = _cards(ws).values()
    assert card["state"] == "open"
    assert not [r for r in res[D3][0]["inbox"] if r["kind"] == "pool-change"]


def test_the_open_card_says_the_count_now_and_when_first_seen(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))]), D3: _day([(AB, _pods(20))])})
    _tick(ws, D1, D2, D3)
    [card] = _cards(ws).values()
    assert card["state"] == "open"
    text = _text(ws, card["item_id"])
    assert "20 servers in pine-serving are in the endpoint lists of pools oak and pine" in text
    assert "(on 2026-11-23)" in text
    assert "When first seen, on 2026-11-22: 40 servers." in text
    assert card["overlap"]["servers"] == 20 and card["overlap"]["first_servers"] == 40


@pytest.mark.parametrize("answered", [False, True], ids=["open", "wait"])
def test_a_day_whose_lists_could_not_be_read_changes_nothing(ws, answered):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))]),
                D3: _day(usable=("oak", "elm")), D4: _day([(AB, _pods(40))])})
    _tick(ws, D1, D2)
    [iid] = _cards(ws)
    if answered:
        item = inbox.find_item(ws, iid)
        change_answers.act(ws, item, {"choice": "wait", "who": "Avery", "note": None,
                                      "answer_digest": "sha256:x", "source": "chat"})
        inbox.mark_handled(ws, iid, by="test", result="recorded (wait)",
                           answer_digest="sha256:x")
    before = _text(ws, iid)
    res = _tick(ws, D3, D4)
    assert list(_cards(ws)) == [iid]
    assert _cards(ws)[iid]["state"] == ("handled" if answered else "open")
    assert iid not in res[D3][1]["cleared"]
    doc3 = res[D3][0]
    assert not doc3["pools"]["gone"]
    assert [u["what"] for u in doc3["pools"]["not_known"]] == [f"{KIND}:{NS}/oak+pine"]
    assert "endpoint lists were not usable for pools oak and pine" in \
        doc3["pools"]["not_known"][0]["why"]
    assert not res[D4][0]["pools"]["new"]
    if answered:
        assert _text(ws, iid) == before


def test_the_card_closes_on_a_usable_day_with_no_shared_server(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(3))]), D3: _day()})
    res = _tick(ws, D1, D2, D3)
    [iid] = _cards(ws)
    assert res[D3][1]["cleared"] == [iid]
    why = inbox.handled(ws)[iid]["result"]
    assert "no server in pine-serving is in the endpoint lists of pools oak and pine " \
           "together any more" in why


def test_pods_shared_by_another_set_name_the_new_card_and_not_one_pool(ws):
    abc = ("elm", "oak", "pine")
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(3))]), D3: _day([(abc, _pods(3))])})
    _tick(ws, D1, D2, D3)
    cards = {c["key"][2]: c for c in _cards(ws).values()}
    old, new = cards["oak+pine"], cards["elm+oak+pine"]
    assert old["state"] == "handled" and new["state"] == "open"
    why = inbox.handled(ws)[old["item_id"]]["result"]
    assert f"card {new['item_id']}" in why
    assert "another set of pools: pools elm, oak and pine" in why
    assert "one pool" not in why


def test_an_overlap_that_ended_and_came_back_gives_a_new_card(ws):
    # days come one at a time, as in the tick
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(3))]), D3: _day()})
    _tick(ws, D1, D2, D3)
    _write(ws, {D4: _day([(AB, _pods(3))])})
    _tick(ws, D4)
    cards = _cards(ws)
    assert sorted(c["day"] for c in cards.values()) == [D2, D4]
    assert sorted(c["state"] for c in cards.values()) == ["handled", "open"]


def test_a_provisional_pool_points_to_its_card_and_the_text_changes_once_declared(ws):
    def prov_day():
        c = _day([(("canary", "pine"), _pods(2))])
        c["servers"]["provisional_pools"] = {"canary": {"namespace": NS,
                                                        "inference_pool": "canary-ip",
                                                        "servers": []}}
        return c

    def declared_day():
        c = _day([(("canary", "pine"), _pods(2))])
        c["traffic"]["pools"]["canary"] = {"inference_pools": [{"name": "canary-ip"}]}
        c["servers"]["pools"]["canary"] = {"namespace": NS, "servers_from": "endpoint_lists",
                                           "servers_counted": 2}
        return c
    _write(ws, {D1: _day(), D2: prov_day(), D3: declared_day()})
    _tick(ws, D1, D2)
    [iid] = _cards(ws)
    assert "InferencePool canary-ip is watched as provisional pool canary" in _text(ws, iid)
    assert "possible-new-pool card" in _text(ws, iid)
    _tick(ws, D3)
    assert _cards(ws)[iid]["state"] == "open"
    assert "watched as provisional pool" not in _text(ws, iid)


def test_running_a_day_twice_or_an_old_day_again_changes_nothing(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))]), D3: _day([(AB, _pods(20))])})
    _tick(ws, D1, D2, D3)
    [iid] = _cards(ws)
    before = (_text(ws, iid), run.path_for(ws, D3).read_text(),
              run.path_for(ws, D2).read_text())
    _tick(ws, D3, D2)
    assert (_text(ws, iid), run.path_for(ws, D3).read_text(),
            run.path_for(ws, D2).read_text()) == before
    assert _cards(ws)[iid]["state"] == "open"
    assert "20 servers" in _text(ws, iid)


def test_an_answered_card_is_never_written_again_and_its_event_keeps_what_it_showed(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))]), D3: _day([(AB, _pods(20))])})
    _tick(ws, D1, D2)
    [iid] = _cards(ws)
    before = _text(ws, iid)
    item = inbox.find_item(ws, iid)
    change_answers.act(ws, item, {"choice": "say", "who": "Avery", "note": "known, leave it",
                                  "answer_digest": "sha256:y", "source": "chat"})
    inbox.mark_handled(ws, iid, by="test", result="recorded", answer_digest="sha256:y")
    _tick(ws, D3)
    assert _text(ws, iid) == before
    ev = [e for e in ledger.read(ledger.workspace_events(ws))
          if e["kind"] == "change-answered" and e["detail"]["item_id"] == iid]
    shown = ev[0]["detail"]["shown"]
    assert shown["pools"] == ["oak", "pine"] and shown["servers"] == 40
    assert shown["shown"] == _pods(5) and shown["more"] == 35


def _old_pod_card(ws, day, pod, pools=AB):
    """A card one per pod, as the change check wrote them before issue #420."""
    t = {"kind": KIND, "key": [NS, pod], "pool_id": "_cluster", "namespace": NS,
         "pools": list(pools), "servers": 1, "pod": pod, "from": "endpoint_lists",
         "message": f"server {pod} in {NS} is in the endpoint lists of pools oak and pine"}
    item = run._pool_item(t, day, "madeup")
    rec = run._raise(ws, day, item, AT)
    p = run.path_for(ws, day)
    doc = json.loads(p.read_text())
    doc["inbox"].append(rec)
    doc["pools"]["new"].append(t)
    p.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return rec["item_id"]


def test_old_per_pod_cards_are_replaced_by_the_card_for_the_set(ws):
    pods = _pods(3)
    _write(ws, {D1: _day(), D2: _day([(AB, pods)]), D3: _day([(AB, pods)])})
    _tick(ws, D1, D2)
    # what an older Ascender wrote on D2: one card per pod, and no set card
    for iid in list(_cards(ws)):
        (inbox.inbox_dir(ws) / f"{iid}.md").unlink()
    p = run.path_for(ws, D2)
    doc = json.loads(p.read_text())
    doc["inbox"], doc["pools"]["new"] = [], []
    p.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    olds = [_old_pod_card(ws, D2, pod) for pod in pods]
    answered = olds[2]
    inbox.answers_dir(ws).mkdir(parents=True, exist_ok=True)
    inbox.answer_path(ws, answered).write_text(f"item: {answered}\nchoice: wait\nwho: Avery\n")
    res = _tick(ws, D3)
    new = [c for c in _cards(ws).values() if c["key"][2] == "oak+pine"]
    assert len(new) == 1 and new[0]["day"] == D3
    for iid in olds[:2]:
        why = inbox.handled(ws)[iid]["result"]
        assert why.startswith(f"replaced by card {new[0]['item_id']}")
        assert "endpoint list only" not in why
    assert _cards(ws)[answered]["state"] == "answered"
    assert set(res[D3][1]["cleared"]) == set(olds[:2])
    # and the day again writes no second card
    _tick(ws, D3)
    assert len([c for c in _cards(ws).values() if c["key"][2] == "oak+pine"]) == 1


def test_two_pools_that_share_no_server_get_no_card(ws):
    _write(ws, {D1: _day(), D2: _day()})
    _tick(ws, D1, D2)
    assert _cards(ws) == {}


def test_the_map_and_tick_count_the_set_as_one_question(ws):
    _write(ws, {D1: _day(), D2: _day([(AB, _pods(40))])})
    _tick(ws, D1, D2)
    open_pool = [it for it in inbox.walk(ws)
                 if it["kind"] == "pool-change" and it["state"] == "open"]
    assert len(open_pool) == 1


def test_overlap_groups_keep_label_rows_out():
    rows = [{"namespace": "n", "pod": "p1", "pools": ["b", "a"], "from": "endpoint_lists"},
            {"namespace": "n", "pod": "p2", "pools": ["a", "b"], "from": "endpoint_lists"},
            {"namespace": "n", "pod": None, "label_value": "v", "pools": ["a", "b"]},
            {"namespace": "n", "pod": "p3", "pools": ["a", "b"]}]
    assert poolmod.overlap_groups(rows) == [
        {"namespace": "n", "pools": ["a", "b"], "pods": ["p1", "p2"], "servers": 2}]
    assert poolmod.pods_text(["x"]) == "x"
    assert poolmod.pods_text([str(i) for i in range(7)]) == "0, 1, 2, 3, 4 and 2 more"
