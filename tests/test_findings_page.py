"""The page's "Findings" (owner 2026-12-02: "Your findings" and "All
findings" made one page) and the finding page's map (findings guide design,
owner 2026-11-25, "In the browser: the page"; build step 4), on made-up
workspaces.

Everything the page shows comes from the map (`ascender map --json`,
ascender.guide.build_map): these tests hold the page to it. Each test starts
its own server on a free port, in a thread, and stops only that server,
through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import guide, guide_requests, inbox, unattended
from ascender.ui import data, pages
from test_case_ui import ELM, OAK, Running, _make_ws

TITLE = "<script>alert(\"x\")</script> & 'quoted' finding"
NOTES = ("It looks real. <script>alert(1)</script> \"quoted\"\n"
         "Ascender recommends: run it, because the gain is large\n")


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


def rich(root: Path) -> gf.Workspace:
    """A go at the plan, a go at the run (with Ascender's recommendation), a
    question, one moving on by itself, a done one with a "File it" go, a
    closed one, and an item that belongs to no finding."""
    ws = gf.Workspace(root)
    ws.tick("2026-11-25", signals=3, attached=1)
    ws.case("oak-plan", stage="plan-review", plan=gf.plan(2), rung=2,
            checkouts=[gf.checkout()])
    ws.go_item("plan-approval", case_id="oak-plan", code="P1")
    ws.case("oak-run", title=TITLE, stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan"), gain="up to 14 GPU-hours a day"),
            rung=2)
    ws.go_item("launch-approval", case_id="oak-run", code="RUN77")
    ws.notes("oak-run", NOTES)
    ws.case("oak-open", stage="open", waiting="blind-spot")
    ws.item("blind-spot", case_id="oak-open", key=["other"])
    ws.case("oak-move", stage="checkout")
    ws.case("oak-issue", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"), action=gf.action("issue"))
    ws.go_item("issue-approval", case_id="oak-issue")
    ws.case("oak-shut", stage="closed", status="closed",
            closed=gf.closed("nothing-to-do", "2026-11-22T00:00:00Z"))
    ws.item("traffic-stop", key=["traffic-stop", "nobody"])
    return ws


@pytest.fixture
def made(tmp_path):
    return rich(tmp_path / "ws")


@pytest.fixture
def ui(made):
    r = Running(made.root)
    yield r
    r.stop()


def main(page: str) -> str:
    """The page without its frame (the top bar holds the nav and a script tag)."""
    return page.split("</header>", 1)[1]


def waiting(page: str) -> str:
    """The "Waiting on you" table on "/"."""
    body = main(page)
    return body.split('<h2 id="waiting">', 1)[1].split('<h2 id="all"', 1)[0]


def listing(page: str) -> str:
    """"All findings" on "/": the counts, the filters and the two tables."""
    return main(page).split('<h2 id="all"', 1)[1]


def rows_by_case(part: str) -> dict[str, str]:
    """Each table row that names a finding, by case ID, in page order."""
    out = {}
    for chunk in part.split("<tr")[1:]:
        m = re.search(r'<span class="cid">([^<]+)</span>', chunk)
        if m:
            out[html.unescape(m.group(1))] = chunk
    return out


def finding_map(page: str) -> str:
    """The finding page's map, above the case's sections."""
    return main(page).split('<div class="card head">', 1)[0]


def form_actions(chunk: str) -> list[str]:
    return [html.unescape(a) for a in re.findall(r'<form method="post" action="([^"]+)"', chunk)]


def hidden(form_html: str) -> dict[str, str]:
    return {k: html.unescape(v) for k, v in
            re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form_html)}


def forms(chunk: str) -> list[str]:
    return re.findall(r'<form method="post".*?</form>', chunk, re.S)


def expected_actions(f) -> list[str]:
    """The form actions a finding's buttons make, in the map's order (gos,
    then answers, then the finding's own buttons)."""
    goes = [pages.item_link(b["item_id"]) + "/answer" for b in f["buttons"] if b["do"] == "go"]
    answers = [pages.item_link(b["item_id"]) + "/answer" for b in f["buttons"]
               if b["do"] == "answer"]
    rest = [pages.finding_link(f["case_id"]) + "/" + b["do"] for b in f["buttons"]
            if b["do"] not in ("go", "answer")]
    return goes + answers + rest


# --------------------------------------------------------------------------- #
# "Findings"
# --------------------------------------------------------------------------- #


def test_the_first_page_is_findings_with_one_line_on_what_waits(ui, made):
    st, _, page = ui.get("/")
    assert st == 200 and "<h1>Findings</h1>" in page
    # One tab: "Your findings" and "All findings" are one page.
    assert '<a class="active" href="/">Findings</a>' in page
    assert 'href="/cases"' not in page and "Your findings" not in page
    doc = guide.build_map(made.root)
    d, q = len(doc["top"]["decisions"]), len(doc["top"]["questions"])
    assert d and q
    line = re.search(r'<p class="summary">(.*?)</p>', page).group(1)
    assert f"<b>{d}</b> go" in line and f"<b>{q}</b> question" in line
    assert f"Latest data: {doc['latest_data']}" in line


def test_waiting_on_you_has_a_row_per_finding_that_waits_gos_first(ui, made):
    _, _, page = ui.get("/")
    doc = guide.build_map(made.root)
    got = rows_by_case(waiting(page))
    every = list(doc["findings"]) + list(doc["done"])
    waits = {f["case_id"]: [w for s in f["steps"] for w in s["waits"]] for f in every}
    want = [f["case_id"] for f in every if waits[f["case_id"]]]
    want.sort(key=lambda cid: not any(w["need"] == "go" for w in waits[cid]))
    assert list(got) == want
    assert "oak-move" not in got and "oak-shut" not in got     # nothing waits on you
    for cid, row in got.items():
        links = [html.unescape(h) for h in re.findall(r'<li>(?:<span class="go-tag">GO</span> )?'
                                                       r'<a href="([^"]+)"', row)]
        assert sorted(links) == sorted(f"{pages.case_link(cid)}#w-{w['item_id']}"
                                       for w in waits[cid])
        assert row.count('class="go-tag"') == sum(w["need"] == "go" for w in waits[cid])
        for w in waits[cid]:
            assert pages.e(w["what"][1:]) in row


def test_an_item_with_no_finding_is_a_row_too(ui, made):
    _, _, page = ui.get("/")
    doc = guide.build_map(made.root)
    part = waiting(page)
    assert doc["other"]
    for w in doc["other"]:
        assert pages.e("/inbox?item=" + w["item_id"]) in part
        assert pages.e(w["title"]) in part
    assert "not tied to a finding" in part


def test_each_ask_lands_on_its_place_on_the_finding_page(ui, made):
    doc = guide.build_map(made.root)
    for f in list(doc["findings"]) + list(doc["done"]):
        for s in f["steps"]:
            for w in s["waits"]:
                _, _, page = ui.get(pages.case_link(f["case_id"]))
                m = finding_map(page)
                # Under "Your next step", above every fold (issue #110), so
                # a link to #w-<item> lands on the ask, never in a closed fold.
                at = m.index(f'<div class="waits" id="w-{w["item_id"]}">')
                assert m.index('<div class="next-step" id="next">') < at
                assert at < m.index('<div class="folds">')


def test_where_it_is_shows_each_step_and_says_it_in_words(ui, made):
    _, _, page = ui.get("/")
    doc = guide.build_map(made.root)
    got = rows_by_case(listing(page))
    for f in doc["findings"]:
        row = got[f["case_id"]]
        boxes = re.findall(r'<i class="([a-z]+)" title="([^"]+)"></i>', row)
        assert [b[0] for b in boxes] == [s["state"] for s in f["steps"]]
        assert [html.unescape(b[1]).split(":")[0] for b in boxes] == [s["label"] for s in f["steps"]]
        now = [i for i, s in enumerate(f["steps"]) if s["state"] == "now"]
        if now:
            i = now[0]
            assert pages.e(f'{f["steps"][i]["label"]}, step {i + 1} of {len(f["steps"])}') in row
        assert pages.e(pages.STATE_TAG[f["state"]]) in row
    issue = next(f for f in doc["done"] if f["case_id"] == "oak-issue")
    assert pages.e("Ended: " + issue["ended"]["text"]) in waiting(page)


def test_all_findings_lists_every_finding_in_order(ui, made):
    _, _, page = ui.get("/")
    rows = data.case_rows(made.root)
    part = listing(page)
    ip = part.split('<h3 id="in-progress">', 1)[1].split('<h3 id="done">', 1)[0]
    done = part.split('<h3 id="done">', 1)[1]
    assert list(rows_by_case(ip)) == [r["case_id"] for r in rows["open"]]
    assert list(rows_by_case(done)) == [r["case_id"] for r in rows["closed"]]
    # Both tables show by default; the filters live in the link.
    assert 'value="all" class="autosubmit" checked' in part
    assert '<form class="filters" method="get" action="/">' in part


def test_the_first_page_has_no_buttons_only_the_filters_and_the_ask(ui):
    """A finding's buttons are on its own page (owner 2026-12-02). Issue
    #110 puts one form back, for hand-offs only (tests/
    test_handoffs_shipped.py); this workspace has none, so it has no such
    form."""
    _, _, page = ui.get("/")
    assert re.findall(r'<form method="post" action="([^"]+)"', main(page)) == ["/ask"]
    assert 'class="go-form"' not in page and "/finding/" not in page


def test_an_empty_workspace_says_so(tmp_path):
    ws = gf.Workspace(tmp_path / "empty")
    r = Running(ws.root)
    try:
        st, _, page = r.get("/")
    finally:
        r.stop()
    assert st == 200 and "No findings yet." in page
    assert "No decisions waiting on you." in page
    assert '<h2 id="waiting">' not in page


def test_the_ticks_own_workspace_shows_its_findings(tmp_path):
    ws = _make_ws(tmp_path / "ws")
    r = Running(ws)
    try:
        _, _, page = r.get("/")
    finally:
        r.stop()
    assert {OAK, ELM} <= set(rows_by_case(listing(page)))


def test_a_queued_request_is_shown_and_not_offered_again(made):
    doc = guide.build_map(made.root)
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-move")
    b = next(x for x in f["buttons"] if x["do"] == "do-now")
    guide_requests.write_request(made.root, [{"case_id": "oak-move", "step": b["step"]}])
    r = Running(made.root)
    try:
        _, _, page = r.get("/case/oak-move")
    finally:
        r.stop()
    m = finding_map(page)
    assert "Asked for the next run" in m and pages.e(guide.STEP_LABELS[b["step"]]) in m
    assert pages.finding_link("oak-move") + "/do-now" not in m


def test_old_cases_links_go_to_the_first_page_with_their_filters(ui):
    st, h, _ = ui.get("/cases?show=closed&pool=oak")
    assert st == 303 and h["Location"] == "/?show=closed&pool=oak"
    st, h, _ = ui.get("/cases")
    assert st == 303 and h["Location"] == "/"


# --------------------------------------------------------------------------- #
# A page at a time
# --------------------------------------------------------------------------- #


@pytest.fixture
def many(tmp_path):
    """30 done findings and 3 in progress: Done needs two pages."""
    ws = gf.Workspace(tmp_path / "many")
    ws.tick("2026-11-25", signals=1)
    for i in range(30):
        ws.case(f"oak-done-{i:02d}", stage="closed", status="closed",
                closed=gf.closed("nothing-to-do", f"2026-11-{i % 28 + 1:02d}T{i % 24:02d}:00:00Z"))
    for i in range(3):
        ws.case(f"oak-open-{i}", stage="checkout")
    r = Running(ws.root)
    yield ws, r
    r.stop()


def _done_part(page: str) -> str:
    return listing(page).split('<h3 id="done">', 1)[1]


def test_done_shows_25_a_page_with_links_that_keep_the_filters(many):
    ws, r = many
    rows = data.case_rows(ws.root)["closed"]
    _, _, page = r.get("/?show=all&q=oak")
    done = _done_part(page)
    assert list(rows_by_case(done)) == [x["case_id"] for x in rows[:pages.PAGE_ROWS]]
    assert "Showing 1–25 of 30" in done
    assert pages.e("/?show=all&q=oak&done_page=2#done") in done
    assert "open_page=" not in page                  # 3 in progress: one page, no links
    _, _, page = r.get("/?show=all&q=oak&done_page=2")
    done = _done_part(page)
    assert list(rows_by_case(done)) == [x["case_id"] for x in rows[pages.PAGE_ROWS:]]
    assert "Showing 26–30 of 30" in done and pages.e("done_page=1#done") in done
    # Done (30) still counts them all.
    assert '<h3 id="done">Done <span class="muted">(30)</span>' in page


@pytest.mark.parametrize("asked, shown", [("99", 2), ("0", 1), ("-3", 1), ("abc", 1)])
def test_a_page_past_the_end_or_not_a_number_shows_the_nearest(many, asked, shown):
    _, r = many
    st, _, page = r.get(f"/?done_page={asked}")
    assert st == 200
    assert f'<span class="pg cur" aria-current="page">{shown}</span>' in _done_part(page)


def test_many_pages_show_the_ends_and_the_pages_near_this_one():
    f = {"done_page": "6"}
    nav = pages._pager(f, "closed", 20 * pages.PAGE_ROWS, 6)
    nums = re.findall(r'class="pg(?: cur)?"[^>]*>(\d+)<', nav)
    assert nums == ["1", "4", "5", "6", "7", "8", "20"]
    assert nav.count('class="pg gap"') == 2
    assert pages._pager({}, "closed", pages.PAGE_ROWS, 1) == ""


# --------------------------------------------------------------------------- #
# The forms (actions.py's FORM CONTRACT)
# --------------------------------------------------------------------------- #


def test_no_page_has_a_code_input_and_a_go_form_is_one_click(ui, made):
    """A go on the page is one click, then Confirm: no code to type
    (findings guide design, owner 2026-11-25)."""
    paths = ["/", "/inbox"] + [f"/case/{c['case_id']}" for c in made.q.all()]
    n_go = 0
    for path in paths:
        st, _, page = ui.get(path)
        assert st == 200, path
        assert 'name="code"' not in main(page), path
        for fm in re.findall(r'<form method="post" action="[^"]+" class="go-form">.*?</form>',
                             main(page), re.S):
            n_go += 1
            iid = html.unescape(re.search(r'action="/inbox/([^"/]+)/answer"', fm).group(1))
            h = hidden(fm)
            assert h["choice"] == "go" and h["step"] == "preview"
            assert h["token"] == ui.srv.token
            assert h["digest"] == data.item_digest(made.root, iid)
            assert h["back"] == "finding", path
            assert 'name="who"' in fm and 'class="who" required' in fm
            assert "code" not in h
    assert n_go >= 3          # three gos, each on its finding's page


def test_each_finding_page_shows_exactly_the_buttons_the_map_gives(ui, made):
    doc = guide.build_map(made.root)
    seen = set()
    for f in list(doc["findings"]) + list(doc["done"]):
        _, _, page = ui.get(pages.case_link(f["case_id"]))
        m = finding_map(page)
        assert sorted(form_actions(m)) == sorted(expected_actions(f)), f["case_id"]
        for b in f["buttons"]:
            assert pages.e(b["label"]) in m and pages.e(b["why"]) in m
            seen.add(b["do"])
    # The made-up workspace has every kind of button, and some undo ones (on
    # done findings; the undo of a fact needs one the rule approved:
    # tests/test_guide_undo.py).
    assert set(guide.BUTTONS) - set(guide.UNDO) <= seen


def test_a_go_card_shows_its_fields(ui, made):
    doc = guide.build_map(made.root)
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-run")
    card = next(w["card"] for s in f["steps"] for w in s["waits"] if w["need"] == "go")
    _, _, page = ui.get("/case/oak-run")
    c = finding_map(page)
    want = [card["ask"], card["found"], card["worth"], card["cost"]["text"], card["needs_you"],
            card["recommendation"]["said"]] + list(card["plan"])
    want += [x for x in (card["limit"], card["cost_history"], card["plan_file"]) if x]
    for text in want:
        assert pages.e(text) in c, text
    assert card["plan"] and card["worth"] == "up to 14 GPU-hours a day"


def test_ascenders_recommendation_from_its_notes_is_shown(ui):
    _, _, page = ui.get("/case/oak-run")
    assert "Ascender recommends: run it, because the gain is large" in finding_map(page)
    # With no such line, the card says none is written; nothing is made up.
    _, _, page = ui.get("/case/oak-plan")
    assert pages.e(guide.NO_RECOMMENDATION) in finding_map(page)


def test_the_finding_forms_carry_the_case_digest_and_their_fields(ui, made):
    _, _, page = ui.get("/case/oak-run")
    digest = data.case_digest(made.root, "oak-run")
    by = {re.search(r'action="([^"]+)"', fm).group(1): fm for fm in forms(finding_map(page))}
    nwi = by[pages.finding_link("oak-run") + "/not-worth-it"]
    assert hidden(nwi)["digest"] == digest
    assert '<textarea name="reason" required' in nwi and 'name="who"' in nwi
    cp = by[pages.finding_link("oak-run") + "/change-plan"]
    assert hidden(cp)["digest"] == digest
    assert '<textarea name="note" required' in cp and 'name="who"' in cp
    _, _, page = ui.get("/case/oak-move")
    move = next(fm for fm in forms(finding_map(page)) if "/do-now" in fm)
    h = hidden(move)
    doc = guide.build_map(made.root)
    step = next(b["step"] for f in doc["findings"] if f["case_id"] == "oak-move"
                for b in f["buttons"] if b["do"] == "do-now")
    assert h == {"token": ui.srv.token, "step": "preview",
                 "digest": data.case_digest(made.root, "oak-move"), "what": step}
    assert 'name="who"' not in move     # a request names no person
    _, _, page = ui.get("/case/oak-open")
    ans = next(fm for fm in forms(finding_map(page)) if "/answer" in fm)
    assert hidden(ans)["back"] == "finding" and 'name="choice"' in ans and 'name="note"' in ans


def test_every_form_is_a_post_with_the_token(ui, made):
    for path in ("/", "/case/oak-run"):
        _, _, page = ui.get(path)
        for fm in re.findall(r"<form\b[^>]*>", main(page)):
            if 'class="filters"' in fm:
                continue
            assert 'method="post"' in fm, fm
        for fm in forms(main(page)):
            assert hidden(fm)["token"] == ui.srv.token


# --------------------------------------------------------------------------- #
# The finding page
# --------------------------------------------------------------------------- #


def test_the_finding_page_shows_its_map_first(ui, made):
    st, _, page = ui.get("/case/oak-run")
    assert st == 200
    body = main(page)
    at = [body.index('class="card finding-map"'), body.index('<div class="card head">'),
          body.index("Flags ("), body.index("Timeline ("), body.index("Study files")]
    assert at == sorted(at)
    doc = guide.build_map(made.root, case_id="oak-run")
    f = doc["findings"][0]
    m = body[:at[1]]
    for s in f["steps"]:
        assert pages.e(s["label"]) in m and pages.e(s["text"]) in m
    assert pages.e(f["found"]["text"]) in m and pages.e(f["worth"]) in m
    assert f"notes by Ascender, {f['notes']['date']}" in m
    card = next(w["card"] for s in f["steps"] for w in s["waits"] if w["need"] == "go")
    assert pages.e(card["recommendation"]["said"]) in m and ">Run it</button>" in m
    assert pages.finding_link("oak-run") + "/change-plan" in m


def test_a_finding_with_no_notes_says_so(ui):
    _, _, page = ui.get("/case/oak-plan")
    assert pages.e(guide.NO_NOTES) in main(page)


def test_a_done_finding_page_says_how_it_ended(ui, made):
    _, _, page = ui.get("/case/oak-issue")
    f = guide.build_map(made.root, case_id="oak-issue")["done"][0]
    m = main(page).split('<div class="card head">', 1)[0]
    assert "Ended:" in m and pages.e(f["ended"]["text"]) in m and ">File it</button>" in m
    assert "/not-worth-it" not in m


# --------------------------------------------------------------------------- #
# Escaping, safety, and no writes
# --------------------------------------------------------------------------- #


def test_titles_and_notes_are_escaped(ui, made):
    for path in ("/", "/case/oak-run"):
        _, _, page = ui.get(path)
        body = main(page)
        assert "<script>" not in body, path
        assert pages.e(TITLE) in body, path
    _, _, page = ui.get("/case/oak-run")
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &quot;quoted&quot;" in page


@pytest.mark.parametrize("path, ok", [("/", 200), ("/cases", 303)])
def test_token_and_localhost_checks_still_hold(ui, path, ok):
    assert ui.get(path)[0] == ok
    assert ui.get(path, cookie=False)[0] == 403
    assert ui.get(path, cookie=False, headers={"Cookie": f"{ui.srv.cookie}=wrong"})[0] == 403
    assert ui.get(path + "?t=wrong", cookie=False)[0] == 403
    assert ui.get(path, host="evil.example:80")[0] == 403
    assert ui.get(path, host=f"127.0.0.1:{ui.srv.port + 1}")[0] == 403


def test_the_finding_buttons_are_post_only(ui):
    for name in ("not-worth-it", "change-plan", "do-now"):
        assert ui.get(f"/finding/oak-run/{name}")[0] == 405


def test_the_pages_write_nothing(ui, made):
    before = gf.tree(made.root)
    for path in ["/", "/?done_page=2", "/inbox", "/_changed"] + [
            f"/case/{c['case_id']}" for c in made.q.all()]:
        assert ui.get(path)[0] == 200, path
    assert gf.tree(made.root) == before
    assert not (inbox.inbox_dir(made.root) / "answers").exists() or not any(
        (inbox.inbox_dir(made.root) / "answers").iterdir())
