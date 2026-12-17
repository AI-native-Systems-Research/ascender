"""The page's card for a finding a change paused says what changed (issue
#184): each change that touched it and why, the same list as its inbox
item, and the standing rule's check that said no. Made-up workspace in a
scratch folder only.
"""
from __future__ import annotations

from pathlib import Path

from ascender import guide, inbox, standing_rule
from ascender.cases import store
from ascender.changes import recheck, stale
from ascender.ui import api
from test_phase5_stale import D2, D3, _case, ws  # noqa: F401  (fixture)
from test_stale_recommend import CID, _paused, _recommend, _rule_on

CUT = {"fingerprint": "sig-cut-1", "title": "configmap pine-epp-config changed",
       "pools": ["pine"], "component": "decode",
       "key": {"change": "config", "component": "decode"}, "level": "changed",
       "fields": ["data.config.yaml"], "changed": ["(diff cut short)"], "lines_left_out": 7}


def _cut_hit(case):
    [hit] = recheck.hits_for(case, [CUT])
    return hit


def _two_changes(ws):
    """The finding paused on D2 by its own change, plus a second change on
    D2 whose diff was cut short; the inbox item lists both."""
    c = _paused(ws, seen=False)
    c["conditions"] = {"flag:--block-size": "64"}
    c["stale"]["checks"][0]["changes"].append(_cut_hit(c))
    store.LocalWorkQueue(ws).save(c)
    return c


def _item(ws):
    [it] = [i for i in inbox.items(ws) if i["kind"] == stale.KIND and i["case_id"] == CID]
    return it


def test_the_change_lines_are_the_inbox_items_own():
    case = {"pool_id": "pine", "conditions": {"flag:--block-size": "64"},
            "signals": [{"key": {"source": "rule_pack", "rule": "r", "component": "decode"}}]}
    named = dict(CUT, fingerprint="sig-named-1", title="decode args changed",
                 changed=["  --block-size 16", "  --block-size 32"], lines_left_out=0,
                 fields=["spec.containers[vllm].args"])
    check = {"case_id": "pine-x", "pool_id": "pine", "stage": "open",
             "changes": recheck.hits_for(case, [named, CUT]), "symptoms": {}}
    body = stale.item(check, D2)["body"]
    card = stale.change_lines(check, markdown=False)
    assert card == [
        "decode args changed: it changes flag:--block-size, which the finding's conditions "
        "name",
        "configmap pine-epp-config changed: it can't be told which settings changed (its "
        "diff was cut short); by component, a change in decode touches the finding's "
        "decode flags"]
    # the same facts as the inbox item: its lines add only the fingerprint
    for line, md in zip(card, stale.change_lines(check)):
        title, why = line.split(": ", 1)
        assert md.startswith(f"{title} (`") and md.endswith(f"): {why}")
        assert f"- {md}" in body


def test_card_facts_are_for_this_item_only_and_count_later_days():
    first = {"day": D2, "changes": [{"fingerprint": "a", "title": "A", "why": "w"}]}
    later = {"day": D3, "changes": [{"fingerprint": "a", "title": "A", "why": "w"},
                                    {"fingerprint": "b", "title": "B", "why": "w"},
                                    {"fingerprint": "c", "why": "w"}]}
    case = {"stale": {"item_id": "it-1", "days": [D2, D3], "checks": [first, later]}}
    got = stale.card_facts(case, "it-1")
    assert got == {"day": D2, "changes": ["A: w"], "more": {"count": 2, "days": [D3]}}
    case["stale"]["checks"] = [first]
    assert stale.card_facts(case, "it-1")["more"] is None
    assert stale.card_facts(case, "it-2") is None          # an older item
    assert stale.card_facts({}, "it-1") is None             # never paused


def test_the_card_shows_each_change_and_the_check_that_said_no(ws):
    _two_changes(ws)
    it = _item(ws)
    before = guide.item_plain_for(ws, it)
    assert len(before["changes"]) == 2 and before["changes_day"] == D2
    assert before["why_asks"] is None                      # Ascender has not looked yet
    _rule_on(ws)
    res = _recommend(ws)
    assert res["state"] == "recommended" and res["why_asks"]
    # a later day's change, while it stays paused
    q = store.LocalWorkQueue(ws)
    c = q.get(CID)
    c["stale"]["days"].append(D3)
    c["stale"]["checks"].append({"day": D3, "changes": [
        {"fingerprint": "sig-later", "title": "decode image changed", "why": "w"}]})
    q.save(c)

    it = _item(ws)
    body = Path(it["path"]).read_text()
    p = guide.item_plain_for(ws, it)
    # every change, in plain words, with the same reason as the inbox item
    assert len(p["changes"]) == 2
    for line, hit in zip(p["changes"], _case(ws, CID)["stale"]["checks"][0]["changes"]):
        assert line == f"{hit['title'] or hit['fingerprint']}: {hit['why']}"
        assert f"(`{hit['fingerprint']}`): {hit['why']}" in body
    assert any("its diff was cut short" in x for x in p["changes"])
    assert p["changes_more"] == {"count": 1, "days": [D3]}
    # the standing rule's check that said no: the inbox item's "Why this asks you"
    parts = standing_rule.why_parts(p["why_asks"])
    assert parts and parts["tail"].startswith("Check ")
    for line in standing_rule.why_lines(p["why_asks"]):
        assert line in body

    # the page: the inbox card draws the check; the finding page has it beside
    # the recommendation already, so its card carries only the changes
    iv = api.item_view(ws, it["item_id"])
    assert iv["item"]["plain"]["why_parts"] == parts
    assert iv["item"]["plain"]["changes"] == p["changes"]
    fv = api.finding_view(ws, CID)
    [w] = [w for s in fv["finding"]["steps"] for w in s["waits"]
           if w["item_id"] == it["item_id"]]
    assert w["plain"]["changes"] == p["changes"]
    assert w["plain"]["changes_more"] == {"count": 1, "days": [D3]}
    assert "why_asks" not in w["plain"] and w["best_guess"]["why_parts"] == parts


def test_an_item_from_another_pause_shows_no_changes(ws):
    _two_changes(ws)
    it = _item(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get(CID)
    c["stale"]["item_id"] = "some-later-pause"
    q.save(c)
    p = guide.item_plain_for(ws, it)
    assert "changes" not in p and "why_asks" not in p
    assert p["ask"].startswith("Something changed in the cluster on")
