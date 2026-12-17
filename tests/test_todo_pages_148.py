"""The two pages and moving between findings (issue #148, part 3).

"To do" (`/`) holds only what needs you, one list at a time; "Findings"
(`/findings`) holds every finding by its state, and the handled items. A
finding's page and an item's page keep the list you came from on the left,
with Previous, Next and "3 of 8" above; after Confirm the next open item in
that list opens. This changes on purpose two owner rules: "Your findings
and All findings are one page" and "The inbox has its own page" (both
2026-12-02).

One made-up workspace, with the standing rule off, holds a finding in each
of the 11 states (guide.STATES), one for each of the 10 ways a finding ends
(store.CLOSED_AS), and an item of each of the 32 kinds (inbox.KINDS). Each
test starts its own server on a free port, in a thread, and stops only that
server, through the handle it kept (Running.stop), never anything by name.
"""
from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import quote

import pytest

import guide_fakes as gf
from ascender import guide, inbox, standing_rule, unattended
from ascender.cases import holds, stages, store
from ascender.ui import actions, data, lists, pages
from test_case_ui import OAK, Running, _make_ws
from test_findings_handoffs import handoff_case

TITLE = "<script>alert(\"t\")</script> & 'odd' finding"
ITEM_TITLE = "<img src=x onerror=alert(1)> & 'odd' question"
WHO = "Avery"
#: Free text a session gives a hold (a refusal, a wait's why): drawn escaped.
MARKUP = '<b>x</b> & "y"'
COST = "about 3 h, ~$9"


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


def every(root: Path) -> tuple[gf.Workspace, dict[str, str]]:
    """A finding in each state and each ending, a hand-off, and an item of
    every kind on no finding (their IDs by kind)."""
    ws = gf.Workspace(root)
    ws.tick(gf.DAY, signals=3)
    ws.case("oak-go", stage="plan-review", plan=gf.plan(2), rung=2, checkouts=[gf.checkout()],
            number=1, title=TITLE)
    ws.go_item("plan-approval", case_id="oak-go", code="P1")
    ws.case("oak-input", stage="open", waiting="blind-spot", number=2)
    ws.item("blind-spot", case_id="oak-input", key=["input"])
    ws.case("oak-run", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            approvals=[gf.approval("plan"), gf.approval("launch", source="inbox")],
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    # A test runs while a second go waits on you (its cost on the row).
    ws.case("oak-run-go", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan"), estimate=COST), rung=2,
            approvals=[gf.approval("plan"), gf.approval("launch", source="inbox")],
            launches=[gf.launch("running", started_at="2026-11-25T11:05:00Z")])
    ws.go_item("launch-approval", case_id="oak-run-go", code="L2")
    for cid in ("oak-test", "oak-test-in"):
        ws.case(cid, stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
                waiting="waiting-rung3",
                approvals=[gf.approval("plan"), gf.approval("rung3", source="chat")],
                rung3={"item_id": "x", "approved": gf.approval("rung3"), "results_item": None,
                       "imported": None, "ended": None})
        iid = ws.item("rung3-results", case_id=cid, key=["r3", cid])
        if cid.endswith("-in"):
            ws.answer(iid, "ready")
    for cid in ("oak-paused", "oak-paused-in"):
        ws.case(cid, stage="plan", checkouts=[gf.checkout()], waiting="paused-stale",
                stale={"days": ["2026-11-24"], "item_id": None, "stage": "plan"})
        iid = ws.item("staleness", case_id=cid, key=["st", cid])
        if cid.endswith("-in"):
            ws.answer(iid, "keep-going")
    # Paused, and no item asks it: it needs a chat with you.
    ws.case("oak-paused-chat", stage="plan", checkouts=[gf.checkout()], waiting="paused-stale",
            stale={"days": ["2026-11-24"], "item_id": None, "stage": "plan"})
    ws.case("oak-parked", stage="plan", waiting=store.PARKED)
    ws.case("oak-move", stage="checkout")
    ws.case("oak-chat", stage="draft-answer", rung=1,
            plan=gf.plan(1, approved=gf.approval("plan")))
    ws.case("oak-stuck", stage="open")
    assert holds.record_refusal(ws.root, "oak-stuck", "open", MARKUP + " no code repo",
                                by="agent session", environ={})
    ws.case("oak-wait", stage="plan", checkouts=[gf.checkout()])
    holds.wait_for(ws.root, "oak-wait", days=["2026-12-04"], why=MARKUP + " the plan needs it",
                   by="agent session")
    handoff_case(ws, "oak-hand")
    for i, how in enumerate(store.CLOSED_AS):
        ws.case(f"elm-end-{how}", pool="elm", stage="closed", status="closed",
                closed=gf.closed(how, f"2026-11-{10 + i:02d}T08:00:00Z"))
    kinds = {k: ws.item(k, key=["kind", k], pool="elm",
                        title=ITEM_TITLE if k == "blind-spot" else f"A made-up {k} question")
             for k in inbox.KINDS}
    return ws, kinds


@pytest.fixture
def made(tmp_path):
    return every(tmp_path / "ws")


@pytest.fixture
def ui(made):
    r = Running(made[0].root)
    yield r
    r.stop()


def main(page: str) -> str:
    return page.split("</header>", 1)[1]


def pane(page: str) -> str:
    return main(page).split('<section class="list-pane"', 1)[1]


def row_links(part: str) -> list[str]:
    """The rows' links (a routine row has its tick before the link)."""
    return [html.unescape(h) for h in
            re.findall(r'<li class="row[^"]*">(?:<input [^>]*>|<span class="tick-off[^>]*>'
                       r'-</span>)?<a href="([^"]+)"', part)]


def shown_rows(ui, key: str) -> list[str]:
    """The row links of one list, as its page shows it ([] when the page
    shows another list: an empty list is not shown)."""
    _, _, page = ui.get(lists.list_link(key))
    part = pane(page) if '<section class="list-pane"' in page else ""
    if f'id="list-head">{pages.e(lists.NAMES[key])} <span class="count">' not in part:
        return []
    part = part.split("</h2>", 1)[1]
    if key == "handoffs":       # the checklist (issue #110), then the rows on no finding
        return list(dict.fromkeys(html.unescape(h) for h in re.findall(
            r'href="(/item/[^"]+\?list=handoffs)"', part)))
    return row_links(part)


def every_finding(doc):
    return list(doc["findings"]) + list(doc["done"])


# --------------------------------------------------------------------------- #
# The made-up workspace has it all, with the rule off
# --------------------------------------------------------------------------- #


def test_the_workspace_has_every_state_ending_and_kind_with_the_rule_off(made):
    ws, kinds = made
    assert not standing_rule.covers(ws.root, standing_rule.STALE_KEEP_GOING).ok
    doc = guide.build_map(ws.root)
    assert {f["state"] for f in every_finding(doc)} == set(guide.STATES)
    assert {f["ended"]["as"] for f in doc["done"] if f.get("ended")} >= set(store.CLOSED_AS)
    assert set(kinds) == set(inbox.KINDS) and len(kinds) == 32


def test_the_lists_are_the_maps_lists_and_states():
    assert set(lists.TODO_KEYS) == set(guide.LISTS)
    assert set(lists.STATE_KEYS) == set(guide.STATES)
    assert [g for g, _ in lists.TODO_GROUPS] == ["Questions", "Quick ones"]
    assert [g for g, _ in lists.FINDING_GROUPS][:2] == ["Needs you", "Nothing for you to do"]
    assert len(set(lists.KEYS)) == len(lists.KEYS)
    assert lists.known("handled") == "handled" and lists.known("/evil") is None
    assert lists.known(None) is None and lists.list_link("costly") == "/?list=costly"
    assert lists.list_link("stuck") == "/findings?list=stuck"


# --------------------------------------------------------------------------- #
# Each finding, each item: on the right page, once
# --------------------------------------------------------------------------- #


def test_every_finding_is_on_findings_once_under_its_state(ui, made):
    doc = guide.build_map(made[0].root)
    seen: dict[str, str] = {}
    for key in lists.STATE_KEYS:
        for link in shown_rows(ui, key):
            assert link.startswith("/case/")
            cid = link.split("?")[0][len("/case/"):]
            assert cid not in seen, cid
            seen[cid] = key
            assert link == lists.finding_page(cid, key)
    assert sorted(seen) == sorted(f["case_id"] for f in every_finding(doc))
    for f in every_finding(doc):
        want = f["state"]
        if f["case_id"] in ("oak-paused-in", "oak-test-in"):
            want = "moving-on"              # your answer is in: Ascender acts on it
        if f["case_id"] == "oak-hand":
            want = "waits-input"            # the hand-off waits for your input
        if f["case_id"] == "oak-run-go":
            want = "waits-go"               # running, and a second go waits on you
        assert seen[f["case_id"]] == want, f["case_id"]


def _row_of(ui, key: str, cid: str) -> str:
    _, _, page = ui.get(lists.list_link(key))
    return next(c for c in pane(page).split('<li class="row')[1:]
                if f'href="{pages.e(lists.finding_page(cid, key))}"' in c)


def test_notes_say_hand_off_ready_answer_in_and_how_it_ended(ui, made):
    assert lists.HANDOFF_READY in _row_of(ui, "waits-input", "oak-hand")
    for cid in ("oak-paused-in", "oak-test-in"):
        assert pages.e(lists.ANSWER_IN) in _row_of(ui, "moving-on", cid)
    doc = guide.build_map(made[0].root)
    for f in doc["done"]:
        if f["case_id"].startswith("elm-end-"):
            assert pages.e(pages._cap(f["ended"]["text"])) in _row_of(ui, "done", f["case_id"])
    assert "Since 10:02 UTC" in _row_of(ui, "running", "oak-run")
    assert pages.e(lists.RUNNING_WAITS) in _row_of(ui, "waits-go", "oak-run-go")
    assert "Until Dec 4 is saved" in _row_of(ui, "waiting-data", "oak-wait")


def test_every_open_item_is_on_to_do_once_under_its_list(ui, made):
    ws, kinds = made
    doc = guide.build_map(ws.root)
    want = {w["item_id"]: w["list"] for f in every_finding(doc) for s in f["steps"]
            for w in s["waits"]}
    want.update({w["item_id"]: w["list"] for w in doc["other"]})
    seen: dict[str, str] = {}
    chats = []
    for key in lists.TODO_KEYS:
        for link in shown_rows(ui, key):
            if link.startswith("/case/"):
                chats.append((key, link))
                continue
            iid = link.split("?")[0][len("/item/"):]
            assert iid not in seen, iid
            seen[iid] = key
    assert seen == want
    for k, iid in kinds.items():
        assert seen[iid] in (guide.KIND_LIST[k], "routine"), k
    # "Steps that need a chat": the findings in state needs-session, and a
    # paused one that waits on you while no item asks it.
    assert chats == [("needs-chat", lists.finding_page(c, "needs-chat"))
                     for c in ("oak-chat", "oak-paused-chat")]
    # Nothing that waits on Ascender is on To do.
    assert not any(seen.get(w["item_id"]) for f in every_finding(doc)
                   for w in f.get("answered") or [])


def test_to_do_shows_each_question_group_and_no_empty_list(ui, made):
    doc = guide.build_map(made[0].root)
    every_list = lists.todo_lists(doc)
    _, _, page = ui.get("/")
    side = main(page).split('<nav class="side"', 1)[1].split("</nav>", 1)[0]
    assert '<h2 class="side-head">Questions</h2>' in side
    assert '<h2 class="side-head">Quick ones</h2>' in side
    for key in lists.TODO_KEYS:
        link = f'href="{pages.e(lists.list_link(key))}"'
        if every_list[key]:
            assert link in side and f'<span class="count">{len(every_list[key])}</span>' in side
        else:
            assert link not in side, key          # an empty list is not shown
    assert not every_list["routine"] and "Routine approvals" not in side
    # No grand total anywhere.
    assert "decisions wait" not in page and '<p class="summary">' not in page


def test_a_row_says_the_question_and_the_finding_and_a_cost_or_held_up_only(ui, made):
    doc = guide.build_map(made[0].root)
    _, _, page = ui.get(lists.list_link("either-way"))
    part = pane(page)
    go = next(c for c in part.split('<li class="row')[1:] if '<span class="sid">F-1</span>' in c)
    assert '<span class="sid">F-1</span>' in go and pages.e(TITLE) in go
    # A paused finding's own question says nothing more; a question on a
    # stuck finding says it is held up.
    paused = next(c for c in part.split('<li class="row')[1:] if "oak-paused" in c)
    assert "Held up:" not in paused
    doc_rows = {r["finding"]["case_id"]: r for k, rows in lists.todo_lists(doc).items()
                for r in rows if r["finding"]}
    assert "oak-paused" in doc_rows and doc_rows["oak-paused"]["note"] is None
    stuck = next(f for f in doc["findings"] if f["state"] == "stuck")
    ref = {"item_id": "x", "kind": "blind-spot"}
    assert lists._item_note(ref, stuck).startswith("Held up: ")
    notes = re.findall(r'<span class="r-note small">([^<]*)</span>', part)
    assert all("$" in n or " h" in n for n in notes), notes      # only costs here
    assert "Not tied to a finding" in part
    # On the costly list, a go shows its cost.
    _, _, page = ui.get(lists.list_link("costly"))
    run_go = next(c for c in pane(page).split('<li class="row')[1:] if "oak-run-go" in c)
    assert f'<span class="r-note small">{pages.e(COST)}</span>' in run_go


def test_notes_and_held_up_lines_are_escaped(ui):
    """A hold's reason is free text a session gives: drawn escaped."""
    _, _, page = ui.get(lists.list_link("stuck"))
    assert pages.e(MARKUP) in _row_of(ui, "stuck", "oak-stuck")
    for path in (lists.list_link("stuck"), lists.list_link("waiting-data"),
                 lists.finding_page("oak-stuck", "stuck"),
                 lists.finding_page("oak-wait", "waiting-data")):
        _, _, page = ui.get(path)
        assert MARKUP not in page and "<b>x</b>" not in page, path
    # A To do row's "Held up:" note, drawn the same way.
    row = {"type": "item", "id": "x", "ref": {"item_id": "x", "kind": "due", "what": "q"},
           "item": None, "finding": None, "note": "Held up: " + MARKUP}
    drawn = pages._row(row, "either-way")
    assert pages.e("Held up: " + MARKUP) in drawn and "<b>" not in drawn


def test_a_routine_item_is_under_routine_approvals_with_its_own_page(tmp_path, monkeypatch):
    """With the rule off, a paused finding whose keep-going passes every
    check is routine: it still waits for you, under "Routine approvals",
    and opens on its own page; it is also ticked for "Approve all"
    (tests/test_routine_approve_148.py)."""
    from test_stale_recommend import CID, _paused, _recommend
    import phase3_fakes as fk
    ws = fk.write_workspace(tmp_path / "ws")
    _paused(ws)
    assert _recommend(ws)["state"] == "recommended"
    rows = lists.todo_lists(guide.build_map(ws))["routine"]
    assert [r["finding"]["case_id"] for r in rows] == [CID]
    r = Running(ws)
    try:
        before = gf.tree(ws)
        _, _, page = r.get("/")
        assert f'href="{pages.e(lists.list_link("routine"))}"' in page
        assert shown_rows(r, "routine") == [lists.row_link(rows[0], "routine")]
        st, _, page = r.get(lists.row_link(rows[0], "routine"))
        assert st == 200 and '<span class="pos">1 of 1</span>' in _move(page)
        assert 'name="back" value="routine"' in page
        assert gf.tree(ws) == before
    finally:
        r.stop()


def test_handled_has_the_answered_and_handled_items(ui, made):
    ws, kinds = made
    ws.handle(kinds["due"])
    rows = shown_rows(ui, lists.HANDLED)
    ids = [r.split("?")[0][len("/item/"):] for r in rows]
    assert kinds["due"] in ids
    answered = [i["item_id"] for i in data.inbox_view(ws.root) if i["state"] == "answered"]
    assert answered and set(answered) <= set(ids)
    st, _, page = ui.get(lists.item_page(kinds["due"], lists.HANDLED))
    assert st == 200 and "Handled" in page and "acted on" in page


def test_each_item_and_finding_page_opens_and_writes_nothing(ui, made):
    ws, kinds = made
    before = gf.tree(ws.root)
    doc = guide.build_map(ws.root)
    paths = ["/", "/findings", "/find?q=oak", "/find?q=F-1", "/find?q=", "/inbox",
             "/?list=nope", "/findings?list=../x"] + [lists.list_link(k) for k in lists.KEYS]
    for key in lists.KEYS:
        paths += [lists.row_link(r, key)
                  for r in lists.rows_for(key, doc, data.inbox_view(ws.root))]
    paths += [lists.item_page(iid) for iid in kinds.values()]
    for path in paths:
        st, _, page = ui.get(path)
        assert st in (200, 303), path
        if st == 200:
            assert "<script>" not in main(page), path
    assert gf.tree(ws.root) == before


# --------------------------------------------------------------------------- #
# The item page and the finding page: the list on the left, Previous, Next
# --------------------------------------------------------------------------- #


def _move(page: str) -> str:
    return main(page).split('<nav class="move"', 1)[1].split("</nav>", 1)[0]


def test_prev_next_at_the_first_the_last_and_an_only_item(ui, made):
    doc = guide.build_map(made[0].root)
    rows = lists.todo_lists(doc)["only-you"]
    assert len(rows) >= 3
    n = len(rows)
    _, _, first = ui.get(lists.row_link(rows[0], "only-you"))
    m = _move(first)
    assert f'<span class="pos">1 of {n}</span>' in m
    assert '<span class="pg off">‹ Previous</span>' in m
    assert f'rel="next" href="{pages.e(lists.row_link(rows[1], "only-you"))}"' in m
    _, _, last = ui.get(lists.row_link(rows[-1], "only-you"))
    m = _move(last)
    assert f'<span class="pos">{n} of {n}</span>' in m and '<span class="pg off">Next ›</span>' in m
    assert f'rel="prev" href="{pages.e(lists.row_link(rows[-2], "only-you"))}"' in m
    # Your place is marked in the list on the left.
    side = main(last).split('<nav class="side side-rows"', 1)[1].split("</nav>", 1)[0]
    assert side.count('aria-current="true"') == 1
    assert f'<li class="row here"><a href="{pages.e(lists.row_link(rows[-1], "only-you"))}"' \
        in side
    [only] = lists.todo_lists(doc)["fix-here"]
    _, _, page = ui.get(lists.row_link(only, "fix-here"))
    m = _move(page)
    assert '<span class="pos">1 of 1</span>' in m
    assert '<span class="pg off">‹ Previous</span>' in m and '<span class="pg off">Next ›</span>' in m
    assert f'href="{pages.e(lists.list_link("fix-here"))}"' in m


def test_a_finding_page_from_a_list_keeps_it(ui, made):
    st, _, page = ui.get(lists.finding_page("oak-stuck", "stuck"))
    assert st == 200 and '<span class="pos">1 of 1</span>' in _move(page)
    # Its answers come back to it, in that list.
    _, _, page = ui.get(lists.finding_page("oak-input", "waits-input"))
    backs = re.findall(r'name="back" value="([^"]+)"', page)
    assert backs and set(backs) == {"finding:waits-input"}
    assert all(b in actions.BACK for b in backs)
    # Opened from no list, the page is as before.
    _, _, page = ui.get(pages.case_link("oak-input"))
    assert '<nav class="move"' not in page
    assert set(re.findall(r'name="back" value="([^"]+)"', page)) == {"finding"}


def test_an_item_page_puts_the_question_first_then_the_finding(ui, made):
    doc = guide.build_map(made[0].root)
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-input")
    [w] = [w for s in f["steps"] for w in s["waits"]]
    _, _, page = ui.get(lists.item_page(w["item_id"], w["list"]))
    body = main(page)
    at = [body.index("<h1>"), body.index('class="action answer-form"'),
          body.index('class="card finding-parts"'), body.index('class="full-id small"')]
    assert at == sorted(at)
    assert '<button type="button" class="copy">Copy</button>' in body
    assert f'<pre class="text cid">{pages.e(f["case_id"])}</pre>' in body
    assert re.search(r'name="back" value="only-you"', body)


def test_an_item_with_no_finding_gets_the_page_without_the_finding_parts(ui, made):
    _, kinds = made
    st, _, page = ui.get(lists.item_page(kinds["blind-spot"], "only-you"))
    body = main(page)
    assert st == 200 and "Not tied to a finding" in body
    assert 'class="card finding-parts"' not in body and 'class="full-id' not in body
    assert pages.e(ITEM_TITLE) in body and "<img" not in body


def test_an_item_whose_header_names_a_bad_case_id_shows_no_other_finding(tmp_path):
    ws = gf.Workspace(tmp_path / "ws")
    ws.tick(gf.DAY, signals=3)
    ws.case("oak-a", stage="open")
    ws.case("oak-z", stage="open")
    iid = ws.item("blind-spot", case_id="oak z!", key=["bad", "oak-z"])
    v = data.item_view(ws.root, iid)
    assert v["finding"] is None and v["digest"] is None
    r = Running(ws.root)
    try:
        st, _, page = r.get(lists.item_page(iid, "only-you"))
    finally:
        r.stop()
    assert st == 200 and 'class="card finding-parts"' not in main(page)
    assert "oak-a" not in main(page)


def test_an_unknown_item_or_list_is_refused_or_ignored(ui):
    assert ui.get("/item/2026-11-25-nope-00000000")[0] == 404
    assert ui.get("/item/..%2Fcluster.yaml")[0] == 404
    st, _, page = ui.get("/?list=<script>")
    assert st == 200 and "<script>" not in main(page)


# --------------------------------------------------------------------------- #
# After Confirm: the next open item in the list
# --------------------------------------------------------------------------- #


def _blind_spots(ws: Path, n: int) -> list[str]:
    q = store.LocalWorkQueue(ws)
    out = []
    for i in range(n):
        case = q.get(OAK)
        path, evs = stages.ask_value(ws, case, key=f"made-up-{i}", question=f"Which {i}?",
                                     why="made up", by="test", day="2026-11-15")
        q.save(case)
        q.add_events(OAK, evs)
        out.append(path.stem)
    return out


@pytest.fixture
def answering(tmp_path):
    ws = _make_ws(tmp_path / "ws")
    _blind_spots(ws, 3)
    r = Running(ws)
    yield ws, r
    r.stop()


def _order(ws: Path) -> list[str]:
    return [r["id"] for r in lists.todo_lists(guide.build_map(ws))["only-you"]]


def _answer(r: Running, ws: Path, iid: str):
    _, _, page = r.get(lists.item_page(iid, "only-you"))
    back = re.search(r'name="back" value="([^"]+)"', page).group(1)
    assert back == "only-you"
    return r.act(f"/inbox/{quote(iid, safe='')}/answer",
                 {"digest": data.item_digest(ws, iid), "choice": "unknown", "who": WHO,
                  "back": back})


def test_after_confirm_the_next_item_opens_with_what_was_recorded(answering):
    ws, r = answering
    order = _order(ws)
    assert len(order) >= 3
    st, h, _ = _answer(r, ws, order[0])
    assert st == 303
    assert h["Location"] == lists.item_page(order[1], "only-you", done=order[0]) + "&msg=answered"
    st, _, page = r.get(h["Location"])
    assert st == 200 and 'class="note safe recorded"' in page
    assert "Recorded: your answer on" in page and ": unknown." in page
    assert '<span class="pos">1 of' in _move(page)        # the answered one is gone


def test_after_the_last_item_it_wraps_and_after_the_only_one_it_goes_to_the_list(answering):
    ws, r = answering
    order = _order(ws)
    _, h, _ = _answer(r, ws, order[-1])
    assert h["Location"].startswith(lists.item_page(order[0], "only-you"))
    for iid in _order(ws)[:-1]:
        _answer(r, ws, iid)
    [last] = _order(ws)
    _, h, _ = _answer(r, ws, last)
    assert h["Location"] == lists.list_link("only-you") + "&done=" + quote(last, safe="") \
        + "&msg=answered"
    st, _, page = r.get(h["Location"])
    assert st == 200 and "Recorded: your answer on" in page
    assert not _order(ws)


def test_an_item_answered_meanwhile_is_skipped(answering):
    ws, r = answering
    a, b, c = _order(ws)[:3]
    _, _, page = r.get(lists.item_page(a, "only-you"))      # page open on A
    from ascender.cases import apply as apply_mod
    apply_mod.answer(ws, b, choice="unknown", who=WHO, source="chat", environ={})
    _, h, _ = _answer(r, ws, a)
    assert h["Location"].startswith(lists.item_page(c, "only-you"))
    # And a page opened on an item answered meanwhile says it left the list.
    _, _, page = r.get(lists.item_page(b, "only-you"))
    assert "Not in this list any more" in _move(page)


def test_next_after_in_order():
    assert lists.next_after(["a", "b", "c"], ["b", "c"], "a") == "b"
    assert lists.next_after(["a", "b", "c"], ["a", "b"], "c") == "a"
    assert lists.next_after(["a", "b", "c"], ["a", "c"], "b") == "c"
    assert lists.next_after(["a"], [], "a") is None
    assert lists.next_after(["a", "b", "c"], ["a"], "b") == "a"
    assert lists.next_after([], ["x"], "a") == "x"
    rows = [{"id": x} for x in "abc"]
    assert lists.place(rows, "b") == (1, rows[0], rows[2])
    assert lists.place(rows, "z") == (None, None, None)


def test_a_back_outside_the_fixed_set_is_refused(answering):
    ws, r = answering
    iid = _order(ws)[0]
    st, _, page = r.post(f"/inbox/{quote(iid, safe='')}/answer", {
        "token": r.srv.token, "step": "preview", "digest": data.item_digest(ws, iid),
        "choice": "unknown", "who": WHO, "back": "https://evil.example/"})
    assert st == 400 and inbox.status(ws, inbox.find_item(ws, iid)) == "open"


# --------------------------------------------------------------------------- #
# The search box
# --------------------------------------------------------------------------- #


def test_search_finds_by_short_id_full_id_or_words(ui, made):
    st, h, _ = ui.get("/find?q=F-1")
    assert st == 303 and h["Location"] == pages.case_link("oak-go")
    st, h, _ = ui.get("/find?q=f-2")
    assert st == 303 and h["Location"] == pages.case_link("oak-input")
    st, h, _ = ui.get("/find?q=oak-stuck")
    assert st == 303 and h["Location"] == pages.case_link("oak-stuck")
    st, _, page = ui.get("/find?q=elm+end")
    links = row_links(main(page))
    assert st == 200 and len(links) == len(store.CLOSED_AS)
    st, _, page = ui.get("/find?q=F-999")
    assert st == 200 and "F-999" in page and 'class="rows"' not in page


def test_search_text_is_escaped_and_the_box_is_on_every_page(ui):
    st, _, page = ui.get("/find?q=" + quote('<script>alert("q")</script>'))
    assert st == 200 and "<script>alert" not in page
    assert "&lt;script&gt;alert(&quot;q&quot;)&lt;/script&gt;" in page
    for path in ("/", "/findings", "/rules", "/config", "/standing-rule", "/case/oak-go"):
        _, _, page = ui.get(path)
        assert '<form class="find" method="get" action="/find" role="search">' in page, path


def test_titles_are_escaped_on_both_pages(ui):
    for path in (lists.list_link("either-way"), lists.list_link("waits-go"),
                 lists.list_link("only-you"), "/find?q=oak-go"):
        _, _, page = ui.get(path)
        assert "<script>alert" not in page and "<img src" not in page, path


# --------------------------------------------------------------------------- #
# Old links keep working
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("old, new", [
    ("/inbox", "/"),
    ("/inbox?msg=answered", "/?msg=answered"),
    ("/inbox?item=2026-11-25-due-0000aaaa", "/item/2026-11-25-due-0000aaaa"),
    ("/inbox?show=handled", "/findings?list=handled"),
    ("/inbox?show=all&item=", "/findings?list=handled"),
    ("/inbox?show=open", "/"),
    ("/cases", "/findings"),
    ("/cases?show=closed&pool=oak", "/findings?list=done"),
    ("/cases?pool=oak", "/findings"),
    ("/?show=closed", "/findings?list=done"),
    ("/?pool=oak&stage=plan&open_page=2", "/findings"),
    ("/?pool=oak&stage=plan&q=x&open_page=2", "/find?q=x"),
    ("/?q=slow+start", "/find?q=slow+start"),
    ("/?mine=1", "/findings"),
])
def test_old_links_go_to_the_new_pages(ui, old, new):
    st, h, _ = ui.get(old)
    assert st == 303 and h["Location"] == new


def test_the_unattended_flag_still_refuses_an_answer(tmp_path):
    ws = _make_ws(tmp_path / "ws")
    [iid] = _blind_spots(ws, 1)
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        st, _, page = r.post(f"/inbox/{quote(iid, safe='')}/answer", {
            "token": r.srv.token, "step": "do", "digest": data.item_digest(ws, iid),
            "choice": "unknown", "who": WHO, "back": "only-you"})
    finally:
        r.stop()
    assert st == 403 and inbox.status(ws, inbox.find_item(ws, iid)) == "open"


# --------------------------------------------------------------------------- #
# After Confirm on a finding's page: the next finding in that list
# --------------------------------------------------------------------------- #


def _inputs(root: Path, names: list[str]) -> tuple[gf.Workspace, dict[str, str]]:
    """Findings that each wait on one question (their item IDs by finding)."""
    ws = gf.Workspace(root)
    ws.tick(gf.DAY, signals=3)
    ids = {}
    for cid in names:
        ws.case(cid, stage="open")
        q = store.LocalWorkQueue(ws.root)
        case = q.get(cid)
        path, evs = stages.ask_value(ws.root, case, key=f"k-{cid}", question=f"Which {cid}?",
                                     why="made up", by="test", day="2026-11-15")
        q.save(case)
        q.add_events(cid, evs)
        ids[cid] = path.stem
    return ws, ids


def _waiting(ws: gf.Workspace) -> list[str]:
    return [r["id"] for r in lists.finding_lists(guide.build_map(ws.root))["waits-input"]]


def _answer_on_finding(r: Running, ws: gf.Workspace, cid: str, iid: str):
    _, _, page = r.get(lists.finding_page(cid, "waits-input"))
    assert 'name="back" value="finding:waits-input"' in page
    return r.act(f"/inbox/{quote(iid, safe='')}/answer",
                 {"digest": data.item_digest(ws.root, iid), "choice": "unknown", "who": WHO,
                  "back": "finding:waits-input"})


@pytest.fixture
def on_findings(tmp_path):
    ws, ids = _inputs(tmp_path / "ws", ["oak-a", "oak-b", "oak-c"])
    r = Running(ws.root)
    yield ws, ids, r
    r.stop()


def test_confirm_on_a_finding_page_opens_the_next_finding(on_findings):
    ws, ids, r = on_findings
    a, b, c = _waiting(ws)
    st, h, _ = _answer_on_finding(r, ws, a, ids[a])
    assert st == 303
    assert h["Location"] == (lists.finding_page(b, "waits-input") + "&done="
                             + quote(ids[a], safe="") + "&msg=answered")
    st, _, page = r.get(h["Location"])
    assert st == 200 and "Recorded: your answer on" in page
    assert '<span class="pos">1 of 2</span>' in _move(page)
    # At the last finding it wraps to the first left.
    _, h, _ = _answer_on_finding(r, ws, c, ids[c])
    assert h["Location"].startswith(lists.finding_page(b, "waits-input") + "&done=")
    # After the only one, back to the list, with what was recorded.
    _, h, _ = _answer_on_finding(r, ws, b, ids[b])
    assert h["Location"] == ("/findings?list=waits-input&done=" + quote(ids[b], safe="")
                             + "&msg=answered")
    st, _, page = r.get(h["Location"])
    assert st == 200 and "Recorded: your answer on" in page and not _waiting(ws)


def test_a_finding_answered_meanwhile_is_skipped(on_findings):
    ws, ids, r = on_findings
    a, b, c = _waiting(ws)
    from ascender.cases import apply as apply_mod
    apply_mod.answer(ws.root, ids[b], choice="unknown", who=WHO, source="chat", environ={})
    _, h, _ = _answer_on_finding(r, ws, a, ids[a])
    assert h["Location"].startswith(lists.finding_page(c, "waits-input") + "&done=")


def test_a_finding_that_still_waits_in_the_list_stays_open(tmp_path):
    ws, ids = _inputs(tmp_path / "ws", ["oak-a", "oak-b"])
    q = store.LocalWorkQueue(ws.root)
    case = q.get("oak-a")
    path, evs = stages.ask_value(ws.root, case, key="k-more", question="Which more?",
                                 why="made up", by="test", day="2026-11-15")
    q.save(case)
    q.add_events("oak-a", evs)
    r = Running(ws.root)
    try:
        _, h, _ = _answer_on_finding(r, ws, "oak-a", ids["oak-a"])
    finally:
        r.stop()
    assert h["Location"].startswith(lists.finding_page("oak-a", "waits-input") + "&done=")


# --------------------------------------------------------------------------- #
# Smaller rules
# --------------------------------------------------------------------------- #


def test_after_a_fact_of_the_batch_the_next_fact_opens(tmp_path):
    from ascender import knowledge
    ws = gf.Workspace(tmp_path / "ws")
    for s in ("cache-a", "cache-b", "cache-c"):
        knowledge.draft(ws.root, folder="cluster", slug=s, title=f"Fact {s}", type_="gotcha",
                        body="Made up.\n", source="the weekly sweep", author="sweep agent",
                        by="sweep agent")
    ws.item("metric-change", key=["m"])
    rows = lists.todo_lists(guide.build_map(ws.root))["daily-checks"]
    [batch] = [r["batch"] for r in rows if r.get("batch")]
    f1, f2, f3 = [w["item_id"] for w in batch]
    r = Running(ws.root)
    try:
        st, _, page = r.get(lists.item_page(f2, "daily-checks"))
        assert st == 200 and 'name="back" value="daily-checks"' in page
        _, h, _ = r.act(f"/inbox/{quote(f2, safe='')}/answer",
                        {"digest": data.item_digest(ws.root, f2), "choice": "reject",
                         "who": WHO, "back": "daily-checks", "note": "made up"})
    finally:
        r.stop()
    assert h["Location"].startswith(lists.item_page(f3, "daily-checks", done=f2))
    assert lists.order(rows).index(f2) == lists.order(rows).index(f1) + 1


def test_an_item_page_with_no_list_shows_its_own_list(ui, made):
    _, kinds = made
    doc = guide.build_map(made[0].root)
    rows = lists.todo_lists(doc)["only-you"]
    st, _, page = ui.get(lists.item_page(kinds["traffic-stop"]))
    assert st == 200 and '<nav class="side side-rows" aria-label="Only you know this">' in page
    n = [r["id"] for r in rows].index(kinds["traffic-stop"])
    assert f'<span class="pos">{n + 1} of {len(rows)}</span>' in _move(page)
    # The old link lands there too; a handled item shows no list.
    _, h, _ = ui.get("/inbox?item=" + kinds["traffic-stop"])
    assert h["Location"] == lists.item_page(kinds["traffic-stop"])
    made[0].handle(kinds["due"])
    _, _, page = ui.get(lists.item_page(kinds["due"]))
    assert '<nav class="move"' not in page


def test_recorded_shows_only_for_an_answered_item(ui, made):
    _, kinds = made
    _, _, page = ui.get("/?list=either-way&done=" + quote(kinds["due"], safe=""))
    assert "Recorded:" not in page                       # still open: nothing recorded
    made[0].handle(kinds["due"])
    _, _, page = ui.get("/?list=either-way&done=" + quote(kinds["due"], safe=""))
    assert "Recorded: your answer on" in page


def test_the_page_comes_before_the_side_list_and_counts_are_spoken_apart(ui, made):
    doc = guide.build_map(made[0].root)
    [w] = [w for f in doc["findings"] if f["case_id"] == "oak-input" for s in f["steps"]
           for w in s["waits"]]
    _, _, page = ui.get(lists.item_page(w["item_id"], "only-you"))
    body = main(page)
    assert body.index('class="action answer-form"') < body.index('<nav class="side side-rows"')
    _, _, page = ui.get(lists.finding_page("oak-stuck", "stuck"))
    assert main(page).index('<section class="list-pane">') < \
        main(page).index('<nav class="side side-rows"')
    _, _, page = ui.get("/")
    side = main(page).split('<nav class="side"', 1)[1].split("</nav>", 1)[0]
    assert re.search(r'</a></li>', side) and not re.search(r'[A-Za-z]<span class="count">', side)
    assert '<span class="sr">, </span><span class="count">' in side
    # The "something changed" line is in the top bar, so it shows below it.
    assert page.index('id="changed-bar"') < page.index("</header>")


def test_a_routine_plan_shows_no_cost_note(tmp_path, monkeypatch):
    """A routine plan costs nothing to say yes to (its runs each ask on
    their own), so its row on "Routine approvals" shows no cost, even when
    the plan has an estimate. The same plan, not routine, shows it."""
    import hashlib
    monkeypatch.delenv(unattended.ENV, raising=False)
    ws = gf.Workspace(tmp_path / "ws")
    ws.case("oak-1", stage="plan-review")
    p = store.case_dir(ws.root, "oak-1") / "study" / "plan.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# A made-up plan\n", encoding="utf-8")
    iid = ws.go_item("plan-approval", case_id="oak-1")
    ws.update("oak-1", plan={"file": str(p.relative_to(ws.root)),
                             "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                             "item_id": iid, "approved": None,
                             "fields": {"methods": ["code-reading"], "cost_estimate": COST}})
    [row] = lists.todo_lists(guide.build_map(ws.root))["routine"]
    assert row["id"] == iid and row["note"] is None
    assert COST not in pages._row(row, "routine")
    ref = dict(row["ref"], routine=dict(row["ref"]["routine"], routine=False))
    assert lists._item_note(ref, row["finding"]) == COST


def test_a_finding_page_has_the_id_line_under_its_title(ui, made):
    """Under the title: short ID, pool, the day first seen and the state,
    all escaped."""
    _, _, page = ui.get(lists.finding_page("oak-go", "waits-go"))
    [line] = re.findall(r'<p class="muted id-line">(.*?)</p>', page)
    assert line.startswith('<span class="sid">F-1</span> · oak · first seen ')
    assert line.endswith(" · " + lists.NAMES["waits-go"])
    head = page.split('<p class="muted id-line">', 1)[0]
    assert "<h1>" in head and pages.e(TITLE) in page and TITLE not in page
    f = {"case_id": "x", "short_id": MARKUP, "pool_id": MARKUP, "state": MARKUP,
         "found": {"days": [MARKUP]}}
    drawn = pages._id_line(f)
    assert "<b>" not in drawn and pages.e(MARKUP) in drawn
