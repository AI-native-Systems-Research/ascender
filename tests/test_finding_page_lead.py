"""A finding's view (issue #110): four short lines at the top (what
happened, why, what to do, how sure), the next step, and everything else in
folds, with nothing removed. Older findings, with none of the new lines,
still read well and never get a guess. Made-up workspaces only.

The window draws these from the finding's JSON (ascender/ui/api.py); the
tests hold that JSON. Each test starts its own server, in a thread, and
stops only that server, through the handle it kept (Running.stop), never
anything by name."""
from __future__ import annotations

import pytest

import guide_fakes as gf
from ascender import guide, plain, unattended
from ascender.ui import data
from test_findings_handoffs import goal_row, handoff_case, write_goals
from ui_fakes import Running

LEAD = ("In short: Requests fail <b>five</b> times more than the goal allows.\n"
        "What it affects: about 1 in 100 requests on oak.\n"
        "Short title: Requests <i>fail</i> too often\n"
        "Why it happened: One router sends work to a pod that is down.\n"
        "What to do: Take the pod out of the router's list. Not tested yet.\n"
        "How sure: The cause is certain; the size of the gain is not.\n"
        "Ruled out: The network.\n"
        "- **Ruled out:** A bad <script>alert(1)</script> release.\n"
        "Not known: Why the pod went down.\n"
        "\nMore detail here, for the curious.\n")
OLD = ("In short: One pod is slow.\nWhat it affects: time per output token.\n\n"
       "The details, as older notes had them.\n")


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


def get(ws, cid, folder="handoffs"):
    """(the finding's view, the folder's cards)."""
    r = Running(ws.root)
    try:
        return r.finding(cid), r.cards(folder)
    finally:
        r.stop()


def card_of(cards, cid):
    return next(c for c in cards if c.get("case_id") == cid)


@pytest.fixture
def ws(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(gf.DAY)
    handoff_case(w, "oak-new", title="A long made-up finding title that says a lot",
                 file="cases/oak-new/action/handoff.md")
    w.notes("oak-new", LEAD)
    handoff_case(w, "oak-old")
    w.notes("oak-old", OLD)
    handoff_case(w, "oak-none")
    return w


def test_the_new_note_lines_are_read_and_kept_out_of_the_notes_text():
    p = plain.notes_plain({"text": LEAD})
    assert p["title"] == "Requests <i>fail</i> too often"
    assert p["why"].startswith("One router") and p["todo"].endswith("Not tested yet.")
    assert p["sure"].startswith("The cause is certain")
    assert p["ruled_out"] == ["The network.", "A bad <script>alert(1)</script> release."]
    assert p["not_known"] == ["Why the pod went down."]
    assert plain.notes_details(LEAD) == "More detail here, for the curious."


def test_four_short_lines_lead_then_what_it_affects(ws):
    v, _ = get(ws, "oak-new")
    p = v["finding"]["plain"]
    assert p["short"] == "Requests fail <b>five</b> times more than the goal allows."
    assert p["why"] == "One router sends work to a pod that is down."
    assert p["todo"] == "Take the pod out of the router's list. Not tested yet."
    assert p["sure"] == "The cause is certain; the size of the gain is not."
    assert p["affects"] == "about 1 in 100 requests on oak."
    # Text, as written: the window sets it as text, never as HTML.
    assert "<b>five</b>" in p["short"]


def test_a_missing_line_is_none_never_a_guess(ws):
    ws.notes("oak-new", "In short: made up.\nWhy it happened: made up too.\n")
    p = get(ws, "oak-new")[0]["finding"]["plain"]
    assert p["short"] == "made up." and p["why"] == "made up too."
    assert p["todo"] is None and p["sure"] is None


def test_the_short_title_is_on_the_card_and_the_view_and_the_full_title_stays(ws):
    v, cards = get(ws, "oak-new")
    short = "Requests <i>fail</i> too often"
    full = "A long made-up finding title that says a lot"
    # The title ends with what was first measured (issue #148): this made-up
    # finding has no goal and no flag number, so the pool and the day.
    assert v["title"].startswith(f"{short}: pool oak, first seen ")
    assert v["finding"]["title"] == full
    c = card_of(cards, "oak-new")
    assert c["title"] == v["title"]
    iid = guide.build_map(ws.root, case_id="oak-new")["done"][0]["steps"][-1]["waits"][0]["item_id"]
    assert c["item_id"] == iid


def test_a_needs_you_card_shows_the_short_title_as_text(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(gf.DAY)
    handoff_case(w, "oak-q", title="A <b>long</b> made-up title")
    w.notes("oak-q", "In short: x.\nShort title: Short <i>one</i>\n")
    w.item("staleness", case_id="oak-q", key=["staleness", "oak-q"])
    v, cards = get(w, "oak-q", "needs")
    c = card_of(cards, "oak-q")
    assert c["kind"] == "question"
    assert c["title"].startswith("Short <i>one</i>: pool oak, first seen ")
    assert v["finding"]["title"] == "A <b>long</b> made-up title"


def test_with_no_short_title_the_full_title_shows(ws):
    v, cards = get(ws, "oak-old")
    assert v["title"].startswith("Made-up finding oak-old: pool oak, first seen ")
    assert v["finding"]["plain"]["title"] is None
    assert card_of(cards, "oak-old")["title"] == v["title"]


def test_the_next_step_of_a_hand_off_has_its_write_up_and_answer(ws):
    v, _ = get(ws, "oak-new")
    f = v["finding"]
    w = next(x for s in f["steps"] for x in s["waits"])
    assert f["write_up"] == "cases/oak-new/action/handoff.md"
    assert {"label": "Write-up", "path": "action/handoff.md", "kind": "write-up"} \
        in v["receipts"]
    assert v["items"][w["item_id"]]["digest"] == data.item_digest(ws.root, w["item_id"])
    assert [b["item_id"] for b in f["buttons"] if b["do"] == "answer"] == [w["item_id"]]
    assert f["ended"]["left_for_you"]


def test_everything_else_is_kept_and_nothing_is_removed(ws):
    v, _ = get(ws, "oak-new")
    f = v["finding"]
    want = guide.build_map(ws.root, case_id="oak-new")["done"][0]
    assert f["plain"]["ruled_out"] == ["The network.",
                                       "A bad <script>alert(1)</script> release."]
    assert f["plain"]["not_known"] == ["Why the pod went down."]
    assert f["found"] == want["found"] and f["steps"] == want["steps"]
    assert v["notes"]["details"] == "More detail here, for the curious."
    assert f["case_id"] == "oak-new"


def test_an_older_finding_reads_as_before(ws):
    v, _ = get(ws, "oak-old")
    p = v["finding"]["plain"]
    assert p["short"] == "One pod is slow." and p["affects"] == "time per output token."
    assert (p["why"], p["todo"], p["sure"]) == (None, None, None)
    assert p["ruled_out"] == [] and p["not_known"] == []
    assert "The details, as older notes had them." in v["notes"]["details"]


def test_a_finding_with_no_notes_guesses_nothing(ws):
    v, _ = get(ws, "oak-none")
    p = v["finding"]["plain"]
    assert p["short"] is None and p["why"] is None
    assert v["finding"]["notes"] is None and v["notes"] is None


def test_a_write_up_outside_the_findings_folder_gets_no_link(ws):
    v, _ = get(ws, "oak-old")      # its write-up is at cases/x/..., not its own folder
    assert v["finding"]["write_up"] is None
    assert not any(r["kind"] == "write-up" for r in v["receipts"])
    assert guide.build_map(ws.root, case_id="oak-old")["done"][0]["write_up"] is None


def test_not_known_lines_are_each_listed_as_text(ws):
    ws.notes("oak-new", "In short: x.\nNot known: why <b>it</b> broke.\n"
                        "Not known: when it started.\n")
    p = get(ws, "oak-new")[0]["finding"]["plain"]
    assert p["not_known"] == ["why <b>it</b> broke.", "when it started."]


def test_the_finding_has_its_goal(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(gf.DAY)
    write_goals(w, gf.DAY, {"oak": [goal_row("error-rate", "<0.01", 0.05, priority=2)]})
    handoff_case(w, "oak-g", goal="error-rate")
    v, _ = get(w, "oak-g")
    g = v["finding"]["goal"]
    assert (g["goal_id"], g["priority"], g["target"]) == ("error-rate", 2, "<0.01")
    assert v["goal_id"] == "error-rate"


def test_heading_lines_with_nothing_after_them_stay_in_the_notes():
    text = ("**What to do:**\n- restart pod a\n- check b\n"
            "Why it happened: first.\nWhy it happened: a second one.\n")
    p = plain.notes_plain({"text": text})
    assert p["todo"] is None and p["why"] == "first."
    assert plain.notes_details(text) == ("**What to do:**\n- restart pod a\n- check b\n"
                                         "Why it happened: a second one.")


def test_the_text_map_keeps_the_new_lines(ws):
    f = guide.build_map(ws.root, case_id="oak-new")["done"][0]
    text = "\n".join(guide._finding_lines(f))
    for line in ("Short title: Requests <i>fail</i> too often",
                 "Why it happened: One router sends work to a pod that is down.",
                 "What to do: Take the pod out", "How sure: The cause is certain",
                 "Ruled out: The network.", "Not known: Why the pod went down.",
                 "More detail here"):
        assert line in text
