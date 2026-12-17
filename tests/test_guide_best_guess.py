"""Ascender's best guess on a question (findings guide design, owner
2026-11-25, "Your input": "Each one asks one plain question, gives
Ascender's best guess when it has one"). Final check of the build.

The guess comes only from Ascender's notes (cases/<id>/guide-notes.md), as
the go card's recommendation does; the code never makes one up.
"""
from __future__ import annotations

import pytest

import guide_fakes as gf
from ascender import guide


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


def waits(ws, cid="oak-1"):
    doc = guide.build_map(ws.root)
    f = next(x for x in doc["findings"] if x["case_id"] == cid)
    return {w["item_id"]: w for s in f["steps"] for w in s["waits"]}


def test_with_no_notes_the_question_says_there_is_no_guess(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    iid = ws.item("blind-spot", case_id="oak-1", key=["value"])
    g = waits(ws)[iid]["best_guess"]
    assert g["text"] is None and g["said"] == guide.NO_GUESS


def test_the_notes_line_is_the_guess_and_one_naming_the_item_wins(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    a = ws.item("blind-spot", case_id="oak-1", key=["a"])
    b = ws.item("blind-spot", case_id="oak-1", key=["b"])
    ws.notes("oak-1", "It costs about 3 s a reply.\n"
                      "Ascender's best guess: commit abc123, because the image tag says so.\n"
                      f"- **Ascender's best guess ({b}):** 4 replicas\n")
    w = waits(ws)
    assert w[a]["best_guess"]["text"] == "commit abc123"
    assert w[a]["best_guess"]["why"] == "the image tag says so"
    assert w[b]["best_guess"]["text"] == "4 replicas"
    assert w[b]["best_guess"]["said"].startswith("Ascender's best guess: 4 replicas (from its "
                                                 "notes, ")


def test_the_one_finding_view_and_the_page_show_it(ws):
    from ui_fakes import Running
    ws.case("oak-1", stage="open", waiting="blind-spot")
    ws.item("blind-spot", case_id="oak-1", key=["value"])
    ws.notes("oak-1", "Ascender's best guess: commit abc123\n")
    text = "\n".join(guide.render(guide.build_map(ws.root, case_id="oak-1")))
    assert "Ascender's best guess: commit abc123 (from its notes," in text
    r = Running(ws.root)
    try:
        cards = r.cards("needs")
        page = r.finding("oak-1")
        iid = next(w["item_id"] for f in guide.build_map(ws.root)["findings"]
                   for s in f["steps"] for w in s["waits"])
        item = r.item(iid)
    finally:
        r.stop()
    # Needs you has the ask as its own card; it and the finding's pane show
    # the guess (issue #148).
    assert any(c.get("item_id") == iid and c["list"] == "only-you" for c in cards)
    said = "Ascender's best guess: commit abc123"
    assert item["ref"]["best_guess"]["said"].startswith(said)
    waits = [w for s in page["finding"]["steps"] for w in s["waits"]]
    assert any(w["item_id"] == iid and w["best_guess"]["said"].startswith(said) for w in waits)
