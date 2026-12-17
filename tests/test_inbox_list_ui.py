"""Inbox items in the page (issue #148, which changes on purpose the owner's
"The inbox has its own page", 2026-12-02): each open item is a card in
Needs you, under its list, saying what is asked and what it is for; a click
opens it in the pane, with the question first and its answer."""
from __future__ import annotations

from ascender import guide, inbox, plain
from ascender.cases import store
from ascender.ui import data

from test_case_ui import OAK, Running, ui, ws  # noqa: F401  (pytest fixtures)

CHOICES = [{"choice": "supply", "means": "here is the value"},
           {"choice": "unknown", "means": "nobody knows"}]


def _two_items(ws):
    old = inbox.write_item(ws, day="2026-11-28", kind="blind-spot", key=["old"], title="A value",
                           body="Say the value.", choices=CHOICES, cluster_id="c",
                           pool_id="oak", case_id=OAK, at="2026-11-28T09:00:00Z")[0]
    new = inbox.write_item(ws, day="2026-12-01", kind="fact-approval", key=["new"],
                           title="Keep the fact?", body="A fact.",
                           choices=[{"choice": "approve", "means": "keep"},
                                    {"choice": "reject", "means": "drop"}],
                           cluster_id="c", pool_id="_cluster", case_id=None,
                           at="2026-12-01T09:00:00Z")[0]
    return old.stem, new.stem


def _card(ui, iid):
    """(the list it is under, the card) in Needs you."""
    for g in ui.inbox("needs")["groups"]:
        for c in g["cards"]:
            if c.get("item_id") == iid:
                return g["key"], c
    raise AssertionError(f"{iid} is not in Needs you")


def test_each_open_item_is_a_card_under_its_list_saying_what_and_for_what(ui, ws):
    old, new = _two_items(ws)
    key, c = _card(ui, old)
    assert key == "only-you" and c["list"] == "only-you"
    assert c["ask"] == "Give a fact Ascender can't find"
    assert c["case_id"] == OAK and c["title"].startswith(
        store.LocalWorkQueue(ws).get(OAK)["title"])
    key, c = _card(ui, new)
    assert key == "daily-checks" and c["title"] == "Approve a fact"
    # Not tied to a finding: the whole cluster.
    assert c["case_id"] is None and c["pool"] == "_cluster"


def test_a_click_opens_the_item_and_an_unknown_one_says_so(ui, ws):
    old, new = _two_items(ws)
    v = ui.item(old)
    assert v["item"]["item_id"] == old and v["item"]["digest"] == data.item_digest(ws, old)
    assert v["digest"] == data.case_digest(ws, OAK)       # its finding's
    st, res = ui.get("/api/item/2026-11-25-no-such-item-00000000")
    assert st == 404 and res["kind"] == "not-found"


def test_the_notes_few_words_name_the_row_and_stay_out_of_the_details(ws):
    old, _ = _two_items(ws)
    notes = (f"In short: x.\nIn a few words ({old}): Which version ran on Nov 28?\n"
             "The details.\n")
    assert plain.item_few({"text": notes}, old) == "Which version ran on Nov 28?"
    assert plain.item_few({"text": notes}, "other") is None
    assert "In a few words" not in plain.notes_details(notes)
    (store.case_dir(ws, OAK) / guide.NOTES_FILE).write_text(notes, encoding="utf-8")
    it = inbox.find_item(ws, old)
    got = guide.item_plain_for(ws, it)
    assert (got["few"], got["tag"]) == ("Which version ran on Nov 28?", "Tell")


def test_last_changed_is_the_latest_of_the_item_and_its_finding(ws):
    old, new = _two_items(ws)
    by = {i["item_id"]: i for i in data.inbox_view(ws)}
    assert by[old]["opened_at"] == "2026-11-28T09:00:00Z"
    last = max(str(ev.get("at")) for ev in store.LocalWorkQueue(ws).events(OAK))
    assert by[old]["changed_at"] == max("2026-11-28T09:00:00Z", last)
    # An item with no finding changes only when it is made, answered or handled.
    assert by[new]["changed_at"] == by[new]["opened_at"] == "2026-12-01T09:00:00Z"


def test_an_item_says_when_it_was_opened(ui, ws):
    old, new = _two_items(ws)
    assert ui.item(old)["item"]["opened_at"] == "2026-11-28T09:00:00Z"
    assert ui.item(new)["item"]["opened_at"] == "2026-12-01T09:00:00Z"


def test_an_item_names_its_finding_and_one_on_no_finding_has_none(ui, ws):
    old, new = _two_items(ws)
    v = ui.item(old)
    assert v["finding"]["case_id"] == OAK and v["finding_title"]
    assert v["ref"]["plain"]["affects"]
    v = ui.item(new)
    assert v["finding"] is None and v["finding_title"] is None


def test_the_full_text_is_laid_out_from_its_markdown(ui, ws):
    old, _ = _two_items(ws)
    it = ui.item(old)["item"]
    full = it["words_html"]
    assert full.startswith("<h3>") and "<h4>Choices</h4>" in full
    assert "<ul><li><code>supply</code>: here is the value</li>" in full
    assert '<pre class="md-code">item: ' in full
    assert it["words"].startswith("# ")              # the raw text is there too


def test_the_markdown_escapes_everything_and_links_only_web_addresses():
    from ascender.ui import md
    got = md.to_html("# T <b>\n\nA **bold** `<i>x</i>` *it* and [w](https://x.org/a?b=1&c=2) "
                     "[bad](javascript:alert(1)) <script>alert(1)</script>\n\n"
                     "1. one\n2. two\n- a\n  more\n\n```\n<b>raw</b> **no**\n```\n")
    assert got.startswith("<h3>T &lt;b&gt;</h3>")
    assert "<b>bold</b>" in got and "<code>&lt;i&gt;x&lt;/i&gt;</code>" in got
    assert "<i>it</i>" in got
    assert '<a href="https://x.org/a?b=1&amp;c=2" rel="noreferrer">w</a>' in got
    assert "javascript:" in got and 'href="javascript' not in got
    assert "<script>" not in got and "&lt;script&gt;" in got
    assert "<ol><li>one</li><li>two</li></ol><ul><li>a more</li></ul>" in got
    assert '<pre class="md-code">&lt;b&gt;raw&lt;/b&gt; **no**</pre>' in got


def test_the_markdown_lays_out_tables_and_quotes():
    from ascender.ui import md
    got = md.to_html("| Item | Score |\n|---|:-:|\n| **a** <b> | 1 | extra |\n| b |\n\n"
                     "> A *said* line\n> goes on\n\nAfter.\n")
    assert ('<div class="md-table"><table><thead><tr><th>Item</th><th>Score</th></tr></thead>'
            '<tbody><tr><td><b>a</b> &lt;b&gt;</td><td>1</td></tr>'
            '<tr><td>b</td><td></td></tr></tbody></table></div>') in got
    assert "<blockquote><p>A <i>said</i> line goes on</p></blockquote><p>After.</p>" in got
    # Rows with no "|---|" line are all body rows.
    assert md.to_html("| x | y |").startswith(
        '<div class="md-table"><table><tbody><tr><td>x</td><td>y</td></tr>')

