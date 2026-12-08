"""The inbox page as a short list with the picked item beside it (owner,
2026-12-02, option C): each row says what is needed, what it is for, when
it was opened and when it last changed; a click shows that item and its
answer form on the right."""
from __future__ import annotations

import re

from ascender import guide, inbox, plain
from ascender.cases import store
from ascender.ui import data, pages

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


def _rows(page):
    return re.findall(r'<a class="ibx-row ([a-z]+)( sel)?"[^>]*href="([^"]+)"', page)


def test_the_list_shows_every_open_item_newest_first_and_the_newest_beside_it(ui, ws):
    old, new = _two_items(ws)
    st, _, page = ui.get("/inbox")
    assert st == 200
    rows = _rows(page)
    hrefs = [h for _, _, h in rows]
    assert hrefs.index(pages.e(pages.inbox_link(new))) < hrefs.index(pages.e(pages.inbox_link(old)))
    assert rows[0][1] == " sel"
    # Its tag and few words, from the kind when the notes say nothing.
    assert '<span class="need need-approve">Approve</span>' in page
    assert "Approve a fact" in page and "Give a fact Ascender can&#x27;t find" in page
    # What it is for: the finding's title, or the cluster for an item with none.
    assert pages.e(store.LocalWorkQueue(ws).get(OAK)["title"]) in page
    assert "The whole cluster" in page
    # The picked item is on the right, with its answer form.
    pane = page.split('<section class="ibx-pane">')[1]
    assert f'action="/inbox/{new}/answer"' in pane and f'/inbox/{old}/answer' not in pane


def test_a_click_picks_an_item_and_an_unknown_one_says_so(ui, ws):
    old, new = _two_items(ws)
    _, _, page = ui.get(pages.inbox_link(old))
    pane = page.split('<section class="ibx-pane">')[1]
    assert f'action="/inbox/{old}/answer"' in pane
    assert [h for _, s, h in _rows(page) if s] == [pages.e(pages.inbox_link(old))]
    _, _, page = ui.get("/inbox?item=no-such-item")
    assert "not in the inbox any more" in page
    _, _, page = ui.get("/inbox?show=handled")
    assert "Nothing handled yet." in page or all(s == "handled" for s, _, _ in _rows(page))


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


def test_an_item_waiting_two_days_shows_its_age(ws):
    old, new = _two_items(ws)
    ctx = pages.Ctx(workspace=str(ws), cluster_id="c", token="t", fingerprint="f",
                    loaded_at="10:00:00")
    page = pages.inbox_page(ctx, data.inbox_view(ws), today="2026-12-02")
    assert "Nov 28 · 4 days" in page and "Dec 1 · 1 day" in page
    row = {iid: re.search(r'href="[^"]*item=' + iid + r'".*?</a>', page, re.S).group(0)
           for iid in (old, new)}
    assert 'class="ibx-old"' in row[old] and 'class="ibx-old"' not in row[new]
    assert "oldest waiting" in page


def test_what_it_affects_links_to_the_finding(ui, ws):
    old, new = _two_items(ws)
    _, _, page = ui.get(pages.inbox_link(old))
    pane = page.split('<section class="ibx-pane">')[1]
    affects = re.search(r"<b>What it affects:</b> (.*?)</p>", pane).group(1)
    assert affects.startswith(f'<a href="{pages.case_link(OAK)}">')
    # An item on no finding has nothing to link to.
    _, _, page = ui.get(pages.inbox_link(new))
    pane = page.split('<section class="ibx-pane">')[1]
    m = re.search(r"<b>What it affects:</b> (.*?)</p>", pane)
    assert m is None or "<a " not in m.group(1)


def test_the_full_text_is_laid_out_from_its_markdown(ui, ws):
    old, _ = _two_items(ws)
    _, _, page = ui.get(pages.inbox_link(old))
    pane = page.split('<section class="ibx-pane">')[1]
    full = pane.split("<summary>The full text</summary>")[1]
    assert full.startswith('<div class="md"><h3>') and "<h4>Choices</h4>" in full
    assert "<ul><li><code>supply</code>: here is the value</li>" in full
    assert '<pre class="md-code">item: ' in full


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

