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
    from test_case_ui import Running
    from ascender.ui import lists, pages
    ws.case("oak-1", stage="open", waiting="blind-spot")
    ws.item("blind-spot", case_id="oak-1", key=["value"])
    ws.notes("oak-1", "Ascender's best guess: commit abc123\n")
    text = "\n".join(guide.render(guide.build_map(ws.root, case_id="oak-1")))
    assert "Ascender's best guess: commit abc123 (from its notes," in text
    r = Running(ws.root)
    try:
        _, _, home = r.get("/")
        _, _, page = r.get(pages.case_link("oak-1"))
        iid = next(w["item_id"] for f in guide.build_map(ws.root)["findings"]
                   for s in f["steps"] for w in s["waits"])
        _, _, item = r.get(lists.item_page(iid))
    finally:
        r.stop()
    # To do links the ask to its own page; it and the finding page show the
    # guess (issue #148).
    assert pages.e(lists.item_page(iid, "only-you")) in home
    assert pages.e("Ascender's best guess: commit abc123") in item
    assert pages.e("Ascender's best guess: commit abc123") in page
