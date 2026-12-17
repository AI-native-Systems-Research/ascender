"""The drafted facts wait as one card (findings guide design, owner
2026-11-25, "Facts and rules": a sweep fact stays with the owner, and "The
weekly batch comes as one card"). Final check of the build.

Each fact keeps its own fact-approval item, approved or rejected on its own
(nothing about the approval changes); the map, the page and the notices
show the facts that belong to no finding together, as one question.

Made-up workspaces in temp folders only.
"""
from __future__ import annotations

import pytest

import guide_fakes as gf
from ascender import guide, knowledge, notices, unattended


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return gf.Workspace(tmp_path / "ws")


def draft(ws, slug, case_id=None):
    return knowledge.draft(ws.root, folder="cluster", slug=slug, title=f"Fact {slug}",
                           type_="gotcha", body=f"Pods restart when {slug} is full.\n",
                           source="the weekly sweep", author="sweep agent", by="sweep agent",
                           case_id=case_id)


def test_the_batch_kind_is_the_same_in_the_map_and_the_notices():
    assert guide.FACT_BATCH_KIND == notices.FACT_BATCH_KIND == knowledge.ITEM_KIND


def test_the_sweeps_facts_are_one_card_and_each_item_is_named_once(ws):
    items = [draft(ws, s)["item"] for s in ("cache-a", "cache-b", "cache-c")]
    ws.item("traffic-stop", key=["stop"])
    doc = guide.build_map(ws.root)
    batch = [w for w in doc["other"] if w.get("batch") == guide.FACT_BATCH]
    assert sorted(w["item_id"] for w in batch) == sorted(items)
    assert {w["fact"] for w in batch} == {f"knowledge/cluster/{s}.md"
                                          for s in ("cache-a", "cache-b", "cache-c")}
    qs = doc["top"]["questions"]
    rows = [r for r in qs if r.get("batch") == guide.FACT_BATCH]
    assert len(rows) == 1 and sorted(rows[0]["item_ids"]) == sorted(items)
    assert rows[0]["what"] == guide.batch_what(3)
    assert len(qs) == 2                        # the batch, and the traffic stop
    text = "\n".join(guide.render(doc))
    assert text.count(guide.batch_what(3)) == 2       # the top part, and the card
    for iid in items:
        assert text.count(iid) == 1, iid
    assert sorted(guide.placed_items(doc)) == sorted(items + [w["item_id"] for w in doc["other"]
                                                             if w["kind"] == "traffic-stop"])


def test_a_decision_fact_of_a_finding_stays_at_its_finding(ws):
    ws.case("oak-1", stage="verdict")
    mine = draft(ws, "decision-like", case_id="oak-1")["item"]
    loose = draft(ws, "cache-a")["item"]
    doc = guide.build_map(ws.root)
    assert [w["item_id"] for w in doc["other"]] == [loose]
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-1")
    assert mine in [w["item_id"] for s in f["steps"] for w in s["waits"]]
    assert not any(w.get("batch") for s in f["steps"] for w in s["waits"])


def test_the_notices_count_the_batch_as_one_question(ws):
    items = [draft(ws, s)["item"] for s in ("cache-a", "cache-b")]
    w = notices.waiting(ws.root)
    assert len(w["questions"]) == 1
    assert sorted(w["questions"][0]["item_ids"]) == sorted(items)
    assert notices.lines(w)[1].startswith("1 question waits on you")


def test_the_page_shows_the_batch_as_one_card(ws):
    from ui_fakes import Running
    from ascender.ui import api
    items = [draft(ws, s)["item"] for s in ("cache-a", "cache-b")]
    key = guide.KIND_LIST["fact-approval"]
    r = Running(ws.root)
    try:
        cards = r.cards("needs")
        views = [r.item(iid) for iid in items]
        previews = [r.preview(f"/inbox/{v['item']['item_id']}/answer",
                              {"choice": "approve", "who": "Avery",
                               "digest": v["item"]["digest"]}) for v in views]
    finally:
        r.stop()
    # One card in Needs you, which opens the first; each fact still
    # answered on its own.
    mine = [c for c in cards if c["list"] == key]
    assert len(mine) == 1
    c = mine[0]
    assert c["title"] == api._cap(guide.batch_what(2))
    assert c["item_id"] == items[0] and sorted(c["batch"]) == sorted(items)
    for iid, v in zip(items, views):
        assert v["item"]["item_id"] == iid
        assert v["ref"]["fact"] in ("knowledge/cluster/cache-a.md", "knowledge/cluster/cache-b.md")
    for st, res in previews:
        assert st == 200 and "confirm" in res, res


def test_each_fact_of_the_batch_names_the_others(ws):
    from ui_fakes import Running
    items = [draft(ws, s)["item"] for s in ("cache-a", "cache-b")]
    r = Running(ws.root)
    try:
        views = [r.item(iid) for iid in items]
    finally:
        r.stop()
    for iid, v in zip(items, views):
        other = next(x for x in items if x != iid)
        assert other in v["batch"]
