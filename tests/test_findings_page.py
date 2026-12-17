"""The page's two lists pages, "To do" and "Findings" (issue #148, which
changes on purpose the owner's "Your findings and All findings are one
page", 2026-12-02), and the finding page's map (findings guide design,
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
from ascender.ui import data, lists, pages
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


def pane(page: str) -> str:
    """The chosen list, on the right."""
    return main(page).split('<section class="list-pane"', 1)[1]


def row_links(part: str) -> list[str]:
    """Each row's link in a list, in order."""
    return [html.unescape(h) for h in re.findall(r'<li class="row[^"]*"><a href="([^"]+)"', part)]


def todo_rows(ui, key: str) -> list[str]:
    _, _, page = ui.get(lists.list_link(key))
    return row_links(pane(page)) if f'{pages.e(lists.NAMES[key])} <span class="count">' in pane(page) \
        else []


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


def test_the_first_page_is_to_do_with_no_grand_total(ui, made):
    st, _, page = ui.get("/")
    assert st == 200 and "<h1>To do</h1>" in page
    assert '<a class="active" href="/">To do</a>' in page
    assert '<a href="/findings">Findings</a>' in page
    doc = guide.build_map(made.root)
    assert f"Latest data: {doc['latest_data']}" in page
    assert '<p class="summary">' not in page and "decisions wait" not in page


def test_every_open_item_is_once_on_to_do_under_its_list(ui, made):
    doc = guide.build_map(made.root)
    every = list(doc["findings"]) + list(doc["done"])
    want = {w["item_id"]: w["list"] for f in every for s in f["steps"] for w in s["waits"]}
    want.update({w["item_id"]: w["list"] for w in doc["other"]})
    seen: dict[str, str] = {}
    for key in lists.TODO_KEYS:
        for link in todo_rows(ui, key):
            if link.startswith("/item/"):
                iid = link.split("?")[0][len("/item/"):]
                assert iid not in seen
                seen[iid] = key
                assert link == lists.item_page(iid, key)
    assert seen == want
    # Gos first, in the map's order: oak-plan's and oak-run's gos are costly
    # or routine, never under a question about the data.
    assert "oak-move" not in str(seen) and "oak-shut" not in str(seen)


def test_an_item_with_no_finding_is_a_row_too(ui, made):
    doc = guide.build_map(made.root)
    assert doc["other"]
    for w in doc["other"]:
        _, _, page = ui.get(lists.list_link(w["list"]))
        part = pane(page)
        assert pages.e(lists.item_page(w["item_id"], w["list"])) in part
        assert "Not tied to a finding" in part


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


def _finding_rows(ui, key: str) -> dict[str, str]:
    """A Findings list's rows, by case ID."""
    _, _, page = ui.get(lists.list_link(key))
    part = pane(page)
    if f'{pages.e(lists.NAMES[key])} <span class="count">' not in part:
        return {}
    out = {}
    for chunk in part.split('<li class="row')[1:]:
        cid = html.unescape(re.search(r'href="/case/([^"?]+)', chunk).group(1))
        out[cid] = chunk
    return out


def test_where_it_is_shows_each_step_and_says_it_in_words(ui, made):
    doc = guide.build_map(made.root)
    for f in doc["findings"]:
        key, _ = lists.finding_place(f)
        row = _finding_rows(ui, key)[f["case_id"]]
        boxes = re.findall(r'<i class="([a-z]+)" title="([^"]+)"></i>', row)
        assert [b[0] for b in boxes] == [s["state"] for s in f["steps"]]
        assert [html.unescape(b[1]).split(":")[0] for b in boxes] == [s["label"] for s in f["steps"]]
        now = [i for i, s in enumerate(f["steps"]) if s["state"] == "now"]
        if now:
            i = now[0]
            assert pages.e(f'{f["steps"][i]["label"]}, step {i + 1} of {len(f["steps"])}') in row
        assert pages.e(pages.STATE_TAG[f["state"]]) in row
    issue = next(f for f in doc["done"] if f["case_id"] == "oak-issue")
    key, _ = lists.finding_place(issue)
    assert pages.e("Ended: " + issue["ended"]["text"]) in _finding_rows(ui, key)["oak-issue"]


def test_findings_lists_every_finding_once_in_the_maps_order(ui, made):
    doc = guide.build_map(made.root)
    every = [f["case_id"] for f in list(doc["findings"]) + list(doc["done"])]
    got: list[str] = []
    for key in lists.STATE_KEYS:
        rows = list(_finding_rows(ui, key))
        assert rows == [c for c in every if c in rows]
        got += rows
    assert sorted(got) == sorted(every)


def test_to_do_has_no_forms_and_findings_has_only_the_ask(ui):
    """A finding's buttons are on its own page, an item's on its own
    (owner 2026-12-02, issue #148). Issue #110 puts one form on To do, for
    hand-offs (tests/test_handoffs_shipped.py), and issue #148 one for the
    routine approvals (tests/test_routine_approve_148.py); this workspace
    has neither."""
    for key in lists.TODO_KEYS:
        _, _, page = ui.get(lists.list_link(key))
        assert re.findall(r'<form method="post" action="([^"]+)"', main(page)) == []
    _, _, page = ui.get("/findings")
    assert re.findall(r'<form method="post" action="([^"]+)"', main(page)) == ["/ask"]
    assert 'class="go-form"' not in page and "/finding/" not in page


def test_an_empty_workspace_says_so(tmp_path):
    ws = gf.Workspace(tmp_path / "empty")
    r = Running(ws.root)
    try:
        _, _, todo = r.get("/")
        st, _, found = r.get("/findings")
    finally:
        r.stop()
    assert pages.NOTHING_TO_DO in todo and 'class="lists"' not in todo
    assert st == 200 and "No findings yet." in found


def test_the_ticks_own_workspace_shows_its_findings(tmp_path):
    ws = _make_ws(tmp_path / "ws")
    r = Running(ws)
    try:
        shown = set()
        for key in lists.STATE_KEYS:
            shown |= set(_finding_rows(r, key))
    finally:
        r.stop()
    assert {OAK, ELM} <= shown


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


def test_old_links_go_to_findings(ui):
    st, h, _ = ui.get("/cases?show=closed&pool=oak")
    assert st == 303 and h["Location"] == "/findings?list=done"
    st, h, _ = ui.get("/?show=closed&pool=oak")
    assert st == 303 and h["Location"] == "/findings?list=done"
    st, h, _ = ui.get("/?pool=oak&done_page=2")
    assert st == 303 and h["Location"] == "/findings"


def test_a_long_list_shows_every_row(tmp_path):
    """No pages of 25 any more: a list shows all its rows (issue #148)."""
    ws = gf.Workspace(tmp_path / "many")
    ws.tick("2026-11-25", signals=1)
    for i in range(30):
        ws.case(f"oak-done-{i:02d}", stage="closed", status="closed",
                closed=gf.closed("nothing-to-do", f"2026-11-{i % 28 + 1:02d}T{i % 24:02d}:00:00Z"))
    r = Running(ws.root)
    try:
        assert len(_finding_rows(r, "done")) == 30
    finally:
        r.stop()


# --------------------------------------------------------------------------- #
# The forms (actions.py's FORM CONTRACT)
# --------------------------------------------------------------------------- #


def test_no_page_has_a_code_input_and_a_go_form_is_one_click(ui, made):
    """A go on the page is one click, then Confirm: no code to type
    (findings guide design, owner 2026-11-25)."""
    doc = guide.build_map(made.root)
    items = [w for f in list(doc["findings"]) + list(doc["done"]) for s in f["steps"]
             for w in s["waits"]] + list(doc["other"])
    paths = ["/", "/findings"] + [f"/case/{c['case_id']}" for c in made.q.all()] + [
        lists.item_page(w["item_id"], w["list"]) for w in items]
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
            assert h["back"] == ("finding" if path.startswith("/case/")
                                 else path.split("list=")[1]), path
            assert 'name="who"' in fm and 'class="who" required' in fm
            assert "code" not in h
    assert n_go >= 6          # three gos, each on its finding's page and its own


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
            if 'class="find' in fm:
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
    for path in (lists.list_link("costly"), lists.list_link("waits-go"), "/case/oak-run"):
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
    for path in ["/", "/findings", "/find?q=oak", "/_changed"] + [
            lists.list_link(k) for k in lists.KEYS] + [
            f"/case/{c['case_id']}" for c in made.q.all()]:
        assert ui.get(path)[0] == 200, path
    assert gf.tree(made.root) == before
    assert not (inbox.inbox_dir(made.root) / "answers").exists() or not any(
        (inbox.inbox_dir(made.root) / "answers").iterdir())
