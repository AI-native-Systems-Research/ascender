"""A finding's page (issue #110): four short lines at the top (what
happened, why, what to do, how sure), the next step right under them, and
everything else in folds, with nothing removed. Older findings, with none
of the new lines, still read well and never get a guess. Made-up
workspaces only.

Each test starts its own server, in a thread, and stops only that server,
through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

import re

import pytest

import guide_fakes as gf
from ascender import guide, plain, unattended
from ascender.ui import pages
from test_case_ui import Running
from test_findings_handoffs import goal_row, handoff_case, write_goals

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


def get(ws, cid):
    r = Running(ws.root)
    try:
        st, _, page = r.get(pages.case_link(cid))
        _, _, first = r.get("/")
    finally:
        r.stop()
    assert st == 200
    return (page.split("</header>", 1)[1].split('<div class="card head">', 1)[0],
            first.split("</header>", 1)[1])


def lead_rows(m: str) -> list[tuple[str, str]]:
    table = m.split('<table class="ledger facts lead">', 1)[1].split("</table>", 1)[0]
    return re.findall(r"<tr><th>([^<]+)</th><td>(.*?)</td></tr>", table)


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


def test_four_short_lines_lead_the_page_then_what_it_affects(ws):
    m, _ = get(ws, "oak-new")
    rows = lead_rows(m)
    assert [k for k, _ in rows] == ["What happened", "Why", "What to do", "How sure",
                                    "What it affects"]
    assert pages.e("Requests fail <b>five</b> times") in rows[0][1]
    assert "<b>five</b>" not in m and "<script>" not in m and "<i>fail</i>" not in m


def test_a_missing_line_says_it_is_not_written(ws):
    ws.notes("oak-new", "In short: made up.\nWhy it happened: made up too.\n")
    rows = dict(lead_rows(get(ws, "oak-new")[0]))
    assert plain.NOT_WRITTEN in rows["What to do"] and plain.NOT_WRITTEN in rows["How sure"]


def test_the_short_title_is_on_both_pages_and_the_full_title_stays(ws):
    m, first = get(ws, "oak-new")
    short = pages.e("Requests <i>fail</i> too often")
    full = "A long made-up finding title that says a lot"
    # The title ends with what was first measured (issue #148): this made-up
    # finding has no goal and no flag number, so the pool and the day.
    assert f"<h1>{short}: pool oak, first seen " in m
    assert f'<p class="muted full-title">{full}</p>' in m
    row = first.split('<span class="cid">oak-new</span>', 1)[0].rsplit('<li class="ho">', 1)[1]
    assert f">{short}: pool oak, first seen " in row and f'title="{full} (' in row
    iid = guide.build_map(ws.root, case_id="oak-new")["done"][0]["steps"][-1]["waits"][0]["item_id"]
    assert f'title="{full} ({iid})"' in row      # the hover still gives the item ID


def test_the_to_do_row_shows_the_short_title_and_escapes_both(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(gf.DAY)
    handoff_case(w, "oak-q", title="A <b>long</b> made-up title")
    w.notes("oak-q", "In short: x.\nShort title: Short <i>one</i>\n")
    w.item("staleness", case_id="oak-q", key=["staleness", "oak-q"])
    m, first = get(w, "oak-q")       # To do opens on the staleness's list
    table = first.split('<section class="list-pane"', 1)[1]
    assert ">Short &lt;i&gt;one&lt;/i&gt;: pool oak, first seen " in table
    assert 'title="A &lt;b&gt;long&lt;/b&gt; made-up title"' in table
    assert '<p class="muted full-title">A &lt;b&gt;long&lt;/b&gt; made-up title</p>' in m
    assert "<b>long</b>" not in m + first and "<i>one</i>" not in m + first


def test_with_no_short_title_the_full_title_shows_on_both_pages(ws):
    m, first = get(ws, "oak-old")
    assert "<h1>Made-up finding oak-old: pool oak, first seen " in m and "full-title" not in m
    assert ">Made-up finding oak-old: pool oak, first seen " in first


def test_the_next_step_of_a_hand_off_comes_first_then_the_lines(ws):
    m, _ = get(ws, "oak-new")
    f = guide.build_map(ws.root, case_id="oak-new")["done"][0]
    w = next(x for s in f["steps"] for x in s["waits"])
    # The question first (issue #148), then the four short lines, then the
    # folds.
    at = [m.index('<div class="next-step" id="next">'),
          m.index(f'<div class="waits" id="{pages.wait_anchor(w["item_id"])}">'),
          m.index('<table class="ledger facts lead">'), m.index('<div class="folds">')]
    assert at == sorted(at)
    nxt = m[at[0]:at[2]]
    assert ">Open the write-up</a>" in nxt
    assert 'href="/case/oak-new/file?p=action%2Fhandoff.md"' in nxt
    assert f'action="{pages.item_link(w["item_id"])}/answer"' in nxt
    assert "Left for you:" in nxt


def test_everything_else_is_in_folds_and_nothing_is_removed(ws):
    m, _ = get(ws, "oak-new")
    f = guide.build_map(ws.root, case_id="oak-new")["done"][0]
    folds = m.split('<div class="folds">', 1)[1]
    names = re.findall(r'<details class="fold" id="([^"]+)">', folds)
    assert names == ["ruled-out", "not-known", "answer", "found", "notes", "worth", "path"]
    assert "<details class=\"fold\" id=\"ruled-out\"><summary>What was ruled out " \
           '<span class="muted">(2)</span>' in folds
    assert pages.e("A bad <script>alert(1)</script> release.") in folds
    assert pages.e(f["found"]["text"]) in folds and "More detail here" in folds
    for s in f["steps"]:
        assert pages.e(s["label"]) in folds and pages.e(s["text"]) in folds
    assert '<span class="cid">oak-new</span>' in folds
    # No fold opens by itself: nothing in one waits on you.
    assert "<details class=\"fold\" id" in folds and " open>" not in folds


def test_an_older_finding_reads_as_before_and_says_the_rest_is_not_written(ws):
    m, _ = get(ws, "oak-old")
    rows = lead_rows(m)
    assert [k for k, _ in rows] == ["In short", "What it affects", "Why, what to do"]
    assert rows[0][1] == "One pod is slow." and pages.e(plain.NO_LEAD_LINES) in rows[2][1]
    assert "The details, as older notes had them." in m
    assert 'id="ruled-out"' not in m and 'id="not-known"' not in m


def test_a_finding_with_no_notes_guesses_nothing(ws):
    m, _ = get(ws, "oak-none")
    rows = dict(lead_rows(m))
    assert pages.e(plain.NO_SHORT) in rows["In short"]
    assert pages.e(guide.NO_NOTES) in m


def test_a_write_up_outside_the_findings_folder_gets_no_link(ws):
    m, _ = get(ws, "oak-old")      # its write-up is at cases/x/..., not its own folder
    assert "Open the write-up" not in m
    assert guide.build_map(ws.root, case_id="oak-old")["done"][0]["write_up"] is None


def test_not_known_lines_are_escaped_and_each_is_listed(ws):
    ws.notes("oak-new", "In short: x.\nNot known: why <b>it</b> broke.\n"
                        "Not known: when it started.\n")
    folds = get(ws, "oak-new")[0].split('<div class="folds">', 1)[1]
    part = folds.split('id="not-known">', 1)[1].split("</details>", 1)[0]
    assert '<span class="muted">(2)</span>' in part
    assert "why &lt;b&gt;it&lt;/b&gt; broke." in part and "when it started." in part
    assert "<b>it</b>" not in folds


def test_the_goal_fold_holds_the_goal(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(gf.DAY)
    write_goals(w, gf.DAY, {"oak": [goal_row("error-rate", "<0.01", 0.05, priority=2)]})
    handoff_case(w, "oak-g", goal="error-rate")
    folds = get(w, "oak-g")[0].split('<div class="folds">', 1)[1]
    part = folds.split('<details class="fold" id="goal"><summary>Goal', 1)[1]
    assert "<b>error-rate</b> (priority 2), target &lt;0.01" in part.split("</details>", 1)[0]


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
