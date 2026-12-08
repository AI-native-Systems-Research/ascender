"""The go card as text, in the one-finding map (`ascender map --case ID`),
for the chat guide (findings guide design, owner 2026-11-25, build step 5:
"In chat: the ascender-guide skill"; "A go (costly)": one card per go, with
the finding, what it's worth, the plan in a few lines, the cost, and
Ascender's recommendation).

The skill shows this card before it asks for a go, so chat shows the same
card the page does. Small made-up workspaces (tests/guide_fakes.py); no
real names, network, cluster or runtime.
"""
from __future__ import annotations

import re

import pytest

import guide_fakes as gf
from ascender import cli, guide


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


def launch_go(ws, cid="oak-1", code="MADE7"):
    ws.case(cid, stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan"), gain="10% less wait"), rung=2)
    return ws.go_item("launch-approval", case_id=cid, key=["launch", cid], code=code)


def card_of(doc, cid):
    for f in list(doc["findings"]) + list(doc["done"]):
        if f["case_id"] == cid:
            got = [w["card"] for s in f["steps"] for w in s["waits"] if w.get("card")]
            assert len(got) == 1
            return got[0]
    raise AssertionError(cid)


def run_cli(argv, capsys):
    rc = cli.main(argv)
    return rc, capsys.readouterr().out


def test_the_card_has_the_rows_the_page_shows(ws):
    launch_go(ws)
    ws.notes("oak-1", "Ascender recommends: run it, because the gain is large\n")
    card = card_of(guide.build_map(ws.root), "oak-1")
    lines = guide.card_lines(card)
    assert lines[0] == "Your go: run it?"
    heads = [line.split(":")[0] for line in lines if not line.startswith(" ")]
    for head in ("Your go", "Finding", "What was found", "Worth", "The plan", "Cost",
                 "Cost limit", "Past runs", "Why it needs you", "Ascender recommends"):
        assert head in heads, head
    text = "\n".join(lines)
    assert "Cost: the plan's estimate: about 2 h, ~$6 (read as 2 h, $6)" in text
    assert "Ascender recommends: run it, because the gain is large" in text
    assert "10% less wait" in text


def test_no_recommendation_is_made_up(ws):
    launch_go(ws)
    lines = guide.card_lines(card_of(guide.build_map(ws.root), "oak-1"))
    assert lines[-1] == guide.NO_RECOMMENDATION


def test_the_card_names_neither_the_item_nor_its_code(ws):
    """The wait line above it names the item and its code once; the card
    adds neither, so each ID is still named exactly once."""
    iid = launch_go(ws, code="ZQX9K")
    card = card_of(guide.build_map(ws.root), "oak-1")
    text = "\n".join(guide.card_lines(card))
    assert iid not in text and "ZQX9K" not in text


def test_the_one_finding_view_shows_the_card_and_the_full_map_does_not(ws, capsys):
    iid = launch_go(ws, code="ZQX9K")
    rc, one = run_cli(["map", "--workspace", str(ws.root), "--case", "oak-1"], capsys)
    assert rc == 0
    assert "        Your go: run it?" in one
    assert "        Why it needs you: A simulator run costs compute time and money." in one
    assert one.count(iid) == 1 and one.count("ZQX9K") == 1
    rc, full = run_cli(["map", "--workspace", str(ws.root)], capsys)
    assert rc == 0 and "Your go: run it?" not in full
    assert full.count(iid) == 1


def test_a_done_findings_file_it_card_shows_in_its_view(ws, capsys):
    ws.case("oak-1", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"), action=gf.action("issue"))
    iid = ws.go_item("issue-approval", case_id="oak-1")
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--case", "oak-1"], capsys)
    assert rc == 0 and out.count(iid) == 1
    assert "Why it needs you:" in out


def test_an_input_item_has_no_card(ws, capsys):
    ws.case("oak-1", stage="open")
    ws.item("blind-spot", case_id="oak-1", key=["commit:x"])
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--case", "oak-1"], capsys)
    assert rc == 0 and "Your go:" not in out and "YOUR INPUT:" in out


def test_the_card_says_finding_not_case(ws, capsys):
    launch_go(ws)
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--case", "oak-1"], capsys)
    words = re.sub(r"\S*cases/\S*", "", out.lower())
    assert "case" not in words
