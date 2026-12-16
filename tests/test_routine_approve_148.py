"""Approve routine items together (issue #148, part 4).

On To do's "Routine approvals" list every routine item is ticked by
default, with what Ascender suggests. One button, "Approve all" (untick
some first), then a Confirm page as everywhere. Each tick sends the item
ID, the digest of its file and the suggested choice the owner saw.

Before anything is written, on the check step and again at Confirm, every
item must be open, unchanged, with the same suggestion, and still routine
(worked out fresh). If one is not, the whole request is refused, saying
which and why. Then apply.answer runs once per item, `source: ui`, under
the owner's name; a plan's go uses that item's own short code. With the
standing rule off nothing is approved by itself, and nothing here is
approved under the standing rule.

This changes on purpose the owner's "A finding's buttons are only on its
own page" (2026-12-02): routine approvals join hand-offs as an exception.

Made-up workspaces only. Each test starts its own server, in a thread, and
stops only that server, through the handle it kept, never anything by name.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading

import pytest

import guide_fakes as gf
from ascender import guide, inbox, knowledge, ledger, unattended
from ascender.cases import apply as apply_mod, store
from ascender.ui import actions, data, lists, pages, server
from test_case_ui import Running

WHO = "Avery"
TITLE = "<script>alert(\"t\")</script> & 'odd' finding"


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _refs(doc):
    for f in list(doc["findings"]) + list(doc["done"]):
        for s in f["steps"]:
            yield from s["waits"]
    yield from doc["other"]


def routine_ids(root) -> list[str]:
    """The routine list's items, in its order, as the page shows them."""
    return [r["id"] for r in lists.todo_lists(guide.build_map(root))["routine"]]


def tick(root, iid, choice=None) -> str:
    """A tick as the page draws it: the item, its digest, the suggestion."""
    if choice is None:
        [ref] = [r for r in _refs(guide.build_map(root)) if r["item_id"] == iid]
        choice = ref["routine"]["suggests"]
    return pages.routine_value(iid, data.item_digest(root, iid), choice)


def form(root, *iids, who=WHO):
    out = {"item": [tick(root, i) for i in iids]}
    if who is not None:
        out["who"] = who
    return out


def post(ui, body, step="preview"):
    return ui.post(pages.ROUTINE_ACTION, dict(body, token=ui.srv.token, step=step))


def confirm_fields(page) -> dict[str, list[str]]:
    """The fields the Confirm page sends."""
    body = page.split('class="confirm-btn"', 1)[0].rsplit("<form", 1)[1]
    sent: dict[str, list[str]] = {}
    for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', body):
        sent.setdefault(k, []).append(html.unescape(v))
    return sent


def events(root) -> list[dict]:
    p = ledger.workspace_events(root)
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] \
        if p.is_file() else []


def no_rule_approvals(root) -> None:
    """Nothing anywhere is recorded as approved under the standing rule."""
    every = list(events(root))
    q = store.LocalWorkQueue(root)
    for c in q.all():
        every += q.events(c["case_id"])
    assert not [e for e in every if e.get("source") == "standing-rule"], every


class Served(Running):
    """A server with the given study tools (a go reaches the runtime's test
    engine, so it costs nothing), stopped only through its own handle."""

    def __init__(self, root, *, tools=None, environ=None) -> None:
        self.srv = server.UIServer(root, environ=environ if environ is not None else {},
                                   tools=tools)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()


# --------------------------------------------------------------------------- #
# Plans (made-up workspace): cheap, for the page and the refusals
# --------------------------------------------------------------------------- #


def planned(ws, cid, *, code="MADE7", title=None):
    """A plan Ascender drafted and saved for this very question: routine."""
    ws.case(cid, stage="plan-review", title=title)
    p = store.case_dir(ws.root, cid) / "study" / "plan.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"# A made-up plan for {cid}\n", encoding="utf-8")
    iid = ws.go_item("plan-approval", case_id=cid, code=code)
    ws.update(cid, plan={"file": str(p.relative_to(ws.root)),
                         "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                         "item_id": iid, "fields": {"methods": ["code-reading"]},
                         "approved": None})
    return iid


@pytest.fixture
def ws(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    planned(w, "oak-1", code="CODE1", title=TITLE)
    planned(w, "oak-2", code="CODE2")
    planned(w, "oak-3", code="CODE3")
    return w


@pytest.fixture
def ui(ws):
    r = Running(ws.root)
    yield r
    r.stop()


def plan_item(ws, cid) -> str:
    return str(store.LocalWorkQueue(ws.root).get(cid)["plan"]["item_id"])


# -- the page ---------------------------------------------------------------- #


def test_the_page_and_the_server_name_the_same_path():
    assert pages.ROUTINE_ACTION == actions.ROUTINE_PATH == "/routine/approve"


def test_every_routine_item_is_ticked_with_its_digest_and_suggestion(ui, ws):
    before = gf.tree(ws.root)
    st, _, page = ui.get(lists.list_link("routine"))
    assert st == 200
    body = page.split("</header>", 1)[1]
    assert re.findall(r'<form method="post" action="([^"]+)"', body) == [pages.ROUTINE_ACTION]
    f = body.split(f'<form method="post" action="{pages.ROUTINE_ACTION}"', 1)[1]
    f = f.split("</form>", 1)[0]
    boxes = re.findall(r'<input type="checkbox" class="routine-tick" name="item" '
                       r'value="([^"]+)" checked', f)
    want = [tick(ws.root, plan_item(ws, c)) for c in ("oak-1", "oak-2", "oak-3")]
    assert sorted(html.unescape(v) for v in boxes) == sorted(want)
    assert all(v.endswith(":go") for v in want)
    assert f'<button type="submit">{pages.APPROVE_ALL}</button>' in f
    assert 'name="who" class="who" required' in f
    assert '<input type="hidden" name="step" value="preview">' in f
    assert pages.e(pages.ROUTINE_ASK) in f
    assert "Ascender suggests: Yes, the plan is fine" in f
    # Each row still opens the item's own page, in this list.
    for c in ("oak-1", "oak-2", "oak-3"):
        assert pages.e(lists.item_page(plan_item(ws, c), "routine")) in f
    # Titles are escaped; the page wrote nothing.
    assert TITLE not in page and "<script>alert" not in page
    assert gf.tree(ws.root) == before


def test_other_lists_have_no_routine_form(ui, ws):
    ws.item("blind-spot", case_id="oak-2")
    _, _, page = ui.get(lists.list_link("only-you"))
    assert pages.ROUTINE_ACTION not in page.split("</header>", 1)[1]


def test_an_item_that_cant_be_read_gets_no_tick(ws):
    iid = plan_item(ws, "oak-2")
    rows = lists.todo_lists(guide.build_map(ws.root))["routine"]
    ctx = pages.Ctx(workspace=str(ws.root), cluster_id="c", token="t", fingerprint="f",
                    loaded_at="now")
    drawn = pages._routine_form(ctx, rows, {r["id"]: "d" for r in rows if r["id"] != iid})
    assert drawn.count('class="routine-tick"') == 2 and 'class="tick-off' in drawn


def test_a_get_is_refused_and_a_post_needs_the_token(ui, ws):
    st, _, _ = ui.get(pages.ROUTINE_ACTION)
    assert st == 405
    before = gf.tree(ws.root)
    st, _, _ = ui.post(pages.ROUTINE_ACTION, dict(form(ws.root, plan_item(ws, "oak-1")),
                                                  step="do"))
    assert st == 403
    assert gf.tree(ws.root) == before


# -- the check step ------------------------------------------------------------ #


def test_the_check_step_lists_each_item_and_its_command_and_writes_nothing(ui, ws):
    ids = [plan_item(ws, c) for c in ("oak-1", "oak-3")]
    before = gf.tree(ws.root)
    st, _, page = post(ui, form(ws.root, *ids))
    assert st == 200, page
    assert "Approve 2 routine items?" in page
    assert "Each of these 2 items gets the answer Ascender suggests, by Avery." in page
    assert "None is approved under the standing rule." in page
    for iid, code in zip(ids, ("CODE1", "CODE3")):
        assert pages.e(iid) in page
        assert pages.e(f"ascender inbox answer {iid} --choice go --who Avery --quote "
                       f"'go {code}'") in page
    assert pages.e(TITLE) in page and TITLE not in page
    sent = confirm_fields(page)
    assert sorted(sent["item"]) == sorted(form(ws.root, *ids)["item"])
    assert sent["who"] == [WHO] and sent["step"] == ["do"]
    assert gf.tree(ws.root) == before
    # Nothing was approved by itself: each plan still waits for you.
    for iid in ids:
        assert inbox.status(ws.root, inbox.find_item(ws.root, iid)) == "open"


def test_one_tick_says_this_item(ui, ws):
    st, _, page = post(ui, form(ws.root, plan_item(ws, "oak-2")))
    assert st == 200 and "Approve 1 routine item?" in page
    assert "This item gets the answer Ascender suggests, by Avery." in page


@pytest.mark.parametrize("bad,words", [
    ({"item": []}, "tick at least one routine item"),
    ({"who": None}, "who made the choice is needed"),
    ({"who": "agent"}, "name the person"),
    ({"who": "<your name>"}, "say who chose: the person"),
    ({"item": ["not-a-tick"]}, "is not a routine item from the page"),
    ({"item": ["an-item:abc"]}, "is not a routine item from the page"),
])
def test_a_bad_form_is_refused_and_writes_nothing(ui, ws, bad, words):
    before = gf.tree(ws.root)
    body = dict(form(ws.root, plan_item(ws, "oak-1")), **bad)
    body = {k: v for k, v in body.items() if v is not None}
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and pages.e(words) in page, page
    assert gf.tree(ws.root) == before


def test_too_many_ticks_are_refused(ui):
    body = {"item": [f"made-up-{i}:ab:go" for i in range(actions.MAX_TICKS + 1)],
            "who": WHO}
    st, _, page = post(ui, body)
    assert st == 400 and f"at most {actions.MAX_TICKS} routine items at once" in page


def test_a_tick_sent_twice_is_refused(ui, ws):
    body = form(ws.root, plan_item(ws, "oak-1"))
    body["item"] = body["item"] * 2
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "ticked twice" in page
    assert gf.tree(ws.root) == before


def test_the_same_item_ticked_twice_in_other_letter_case_is_refused(ui, ws, monkeypatch):
    """On a file system that ignores letter case (a Mac's usual one), an
    item ID in capitals opens the same file. Both ticks then pass every
    other check, so the twice check is by the item's own ID: the whole
    request is refused before anything is written, at both steps."""
    iid = plan_item(ws, "oak-1")
    assert iid.upper() != iid
    one = tick(ws.root, iid)
    body = {"item": [one, iid.upper() + one[len(iid):]], "who": WHO}
    before = gf.tree(ws.root)
    # Whatever this file system does with letter case, nothing is written.
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "Nothing was recorded." in page, page
    assert gf.tree(ws.root) == before
    # Now as on a file system that ignores letter case, on every system.
    real_check = data.check_item
    monkeypatch.setattr(data, "check_item", lambda w, i: real_check(w, i.lower()))
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "Nothing was recorded." in page, page
        assert pages.e(f"{iid.upper()}: ticked twice (it is {iid})") in page
    assert gf.tree(ws.root) == before
    assert inbox.status(ws.root, inbox.find_item(ws.root, iid)) == "open"


# -- refusals: changed, not routine, not suggested -------------------------------- #


def _sent_at_confirm(ui, ws, *cids):
    st, _, page = post(ui, form(ws.root, *[plan_item(ws, c) for c in cids]))
    assert st == 200, page
    return confirm_fields(page)


def test_an_item_that_changed_refuses_the_whole_request(ui, ws):
    body = form(ws.root, plan_item(ws, "oak-1"), plan_item(ws, "oak-2"))
    p = inbox.inbox_dir(ws.root) / f"{plan_item(ws, 'oak-2')}.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 409 and "This changed" in page and "nothing was recorded" in page
        assert "1 routine item changed since you opened the page" in page
    assert gf.tree(ws.root) == before


def test_an_item_that_changed_between_check_and_confirm_is_refused(ui, ws):
    sent = _sent_at_confirm(ui, ws, "oak-1", "oak-2")
    p = inbox.inbox_dir(ws.root) / f"{plan_item(ws, 'oak-1')}.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    before = gf.tree(ws.root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, sent)
    assert st == 409 and "nothing was recorded" in page
    assert gf.tree(ws.root) == before


def test_confirm_sends_back_the_digest_the_page_was_drawn_with(ui, ws, monkeypatch):
    """An item that changes after the check step compared its digest, but
    before the Confirm form is built, is still refused at Confirm: the
    form carries the digest the owner's page was drawn with, not one read
    again."""
    iid = plan_item(ws, "oak-1")
    body = form(ws.root, iid)
    p = inbox.inbox_dir(ws.root) / f"{iid}.md"
    real_routine = guide.routine
    changed = []

    def routine_then_change(*a, **kw):
        out = real_routine(*a, **kw)
        if not changed:                          # once: just after the digest check
            p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
            changed.append(True)
        return out
    monkeypatch.setattr(guide, "routine", routine_then_change)
    st, _, page = post(ui, body)
    assert st == 200 and changed, page
    sent = confirm_fields(page)
    assert sent["item"] == body["item"]
    before = gf.tree(ws.root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, sent)
    assert st == 409 and "nothing was recorded" in page, page
    assert gf.tree(ws.root) == before
    assert inbox.status(ws.root, inbox.find_item(ws.root, iid)) == "open"


def _edit_plan(ws, cid):
    p = store.case_dir(ws.root, cid) / "study" / "plan.md"
    p.write_text("# A made-up plan, edited by hand\n", encoding="utf-8")


def test_an_item_that_stopped_being_routine_is_refused_before_the_check(ui, ws):
    body = form(ws.root, plan_item(ws, "oak-1"), plan_item(ws, "oak-2"))
    _edit_plan(ws, "oak-2")
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "Nothing was recorded." in page, page
        assert pages.e(f"{plan_item(ws, 'oak-2')}: not routine: ") in page
        assert "the plan changed since Ascender saved it" in page
        assert plan_item(ws, "oak-1") not in page.split("Nothing was recorded.", 1)[1]
    assert gf.tree(ws.root) == before


def test_an_item_that_stopped_being_routine_between_check_and_confirm_is_refused(ui, ws):
    sent = _sent_at_confirm(ui, ws, "oak-1", "oak-2")
    ws.update("oak-2", stage="run")              # moved on: a plan go is refused now
    before = gf.tree(ws.root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, sent)
    assert st == 400 and "Nothing was recorded." in page
    assert "is at run, not plan-review" in page
    assert gf.tree(ws.root) == before
    for c in ("oak-1", "oak-2"):
        assert inbox.status(ws.root, inbox.find_item(ws.root, plan_item(ws, c))) == "open"


def test_an_item_that_lost_its_suggestion_before_the_check_is_refused(ui, ws):
    body = form(ws.root, plan_item(ws, "oak-1"), plan_item(ws, "oak-3"))
    ws.update("oak-3", plan={})                  # no plan of Ascender's saved now
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "no plan of Ascender" in page, page
        assert "Nothing was recorded." in page
    assert gf.tree(ws.root) == before


def test_an_item_that_lost_its_suggestion_is_refused(ui, ws):
    sent = _sent_at_confirm(ui, ws, "oak-1", "oak-3")
    ws.update("oak-3", plan={})                  # no plan of Ascender's saved now
    before = gf.tree(ws.root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, sent)
    assert st == 400 and "no plan of Ascender" in page and "Nothing was recorded." in page
    assert gf.tree(ws.root) == before


def test_a_choice_that_is_not_the_suggestion_is_refused(ui, ws):
    """The form names "rework", not the "go" Ascender suggests: as if the
    suggestion had changed since the page was drawn."""
    iid = plan_item(ws, "oak-1")
    body = {"item": [tick(ws.root, iid, "rework")], "who": WHO}
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400
        assert pages.e(f"{iid}: Ascender's suggestion changed: it suggests go, not rework") \
            in page
    assert gf.tree(ws.root) == before


def test_an_answered_item_is_refused(ui, ws):
    iid = plan_item(ws, "oak-2")
    body = form(ws.root, plan_item(ws, "oak-1"), iid)
    ws.answer(iid, "go")                         # an answer file waits for it
    before = gf.tree(ws.root)
    st, _, page = post(ui, body)
    assert st == 400 and pages.e(f"{iid}: already answered") in page
    assert gf.tree(ws.root) == before


def test_an_unknown_item_is_refused(ui, ws):
    body = form(ws.root, plan_item(ws, "oak-1"))
    body["item"].append("2026-11-25-plan-approval-nothere:ab:go")
    st, _, page = post(ui, body)
    assert st == 400 and "2026-11-25-plan-approval-nothere: no such inbox item" in page


def test_a_plan_with_no_short_code_is_refused(ui, ws):
    iid = planned(ws, "oak-4", code="")
    st, _, page = post(ui, form(ws.root, iid))
    assert st == 400 and "no short code" in page


@pytest.mark.parametrize("kind,go", [
    ("draft-approval", True), ("launch-approval", True), ("rule-approval", False),
    ("baselines-update", False),
])
def test_a_kind_that_is_never_routine_is_refused(ui, ws, kind, go):
    """Smuggled into the form by hand: refused whatever its checks say."""
    iid = (ws.go_item(kind, case_id="oak-2", key=[kind]) if go
           else ws.item(kind, case_id="oak-2"))
    body = form(ws.root, plan_item(ws, "oak-1"))
    body["item"].append(tick(ws.root, iid, "go" if go else "yes"))
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "Nothing was recorded." in page, page
        assert pages.e(f"{iid}: not routine: {guide.NEVER_ROUTINE[kind]}") in page
    assert gf.tree(ws.root) == before


def test_the_unattended_flag_refuses_it_and_writes_nothing(ws):
    before = gf.tree(ws.root)
    r = Running(ws.root, environ={unattended.ENV: "1"})
    try:
        for step in ("preview", "do"):
            st, _, page = r.post(pages.ROUTINE_ACTION,
                                 dict(form(ws.root, plan_item(ws, "oak-1")),
                                      token=r.srv.token, step=step))
            assert st == 403 and "unattended" in page
    finally:
        r.stop()
    assert gf.tree(ws.root) == before


# -- Confirm, with apply.answer watched ------------------------------------------- #


def test_each_go_uses_its_own_short_code_and_is_its_own_answer(ui, ws, monkeypatch):
    """apply.answer runs once per item, in the list's order, source ui,
    under the owner's name; a plan's go quotes that plan's own code."""
    calls = []
    monkeypatch.setattr(apply_mod, "answer", lambda w, iid, **kw: calls.append((iid, kw)))
    ids = {c: plan_item(ws, c) for c in ("oak-1", "oak-2", "oak-3")}
    st, head, page = ui.act(pages.ROUTINE_ACTION, form(ws.root, *ids.values()))
    assert st == 303, page
    assert head["Location"] == lists.list_link("routine") + "&msg=routine-approved"
    assert [i for i, _ in calls] == list(ids.values())
    for (iid, kw), code in zip(calls, ("CODE1", "CODE2", "CODE3")):
        assert (kw["choice"], kw["who"], kw["source"]) == ("go", WHO, "ui")
        assert kw["quote"] == actions.PAGE_GO_QUOTE.format(code=code)
        assert kw.get("value") is None and kw.get("note") is None


def test_a_failure_part_way_says_what_was_recorded_and_what_was_not(ui, ws, monkeypatch):
    ids = [plan_item(ws, c) for c in ("oak-1", "oak-2", "oak-3")]
    calls = []

    def flaky(w, iid, **kw):
        calls.append(iid)
        if iid == ids[1]:
            raise store.CaseError("the disk is full (made up)")
    monkeypatch.setattr(apply_mod, "answer", flaky)
    st, _, page = ui.act(pages.ROUTINE_ACTION, form(ws.root, *ids))
    assert st == 400, page
    text = html.unescape(page)
    assert "Stopped part way. Recorded as your answer, by Avery: " in text
    assert f"F-1 {TITLE} ({ids[0]})" in text
    assert (f"Not recorded: F-2 Made-up finding oak-2 ({ids[1]}), because the disk is full "
            "(made up)") in text
    assert f"Not tried: F-3 Made-up finding oak-3 ({ids[2]})" in text
    assert calls == ids[:2]


def test_a_half_done_answer_says_so(ui, ws, monkeypatch):
    ids = [plan_item(ws, c) for c in ("oak-1", "oak-2")]

    def half(w, iid, **kw):
        if iid == ids[1]:
            ws.handle(iid)                      # acted on, then it failed
            raise store.CaseError("made-up failure")
    monkeypatch.setattr(apply_mod, "answer", half)
    st, _, page = ui.act(pages.ROUTINE_ACTION, form(ws.root, *ids))
    assert st == 400
    assert ("Ascender acted on it, but its answer was not fully recorded, because made-up "
            "failure") in html.unescape(page)


def test_a_failure_on_the_first_one_is_the_error_as_it_is(ui, ws, monkeypatch):
    def fails(w, iid, **kw):
        raise store.CaseError("made-up failure")
    monkeypatch.setattr(apply_mod, "answer", fails)
    before = gf.tree(ws.root)
    st, _, page = ui.act(pages.ROUTINE_ACTION, form(ws.root, plan_item(ws, "oak-1"),
                                                    plan_item(ws, "oak-2")))
    assert st == 400 and "made-up failure" in page and "Stopped part way" not in page
    assert gf.tree(ws.root) == before


def test_after_confirm_the_list_says_what_was_done(ui, ws):
    st, _, page = ui.get(lists.list_link("routine") + "&msg=routine-approved")
    assert st == 200 and pages.e(actions.DONE["routine-approved"]) in page


# --------------------------------------------------------------------------- #
# End to end: two real plans and a finding's own decision fact, with the
# investigation runtime's test engine (no cost). The standing rule is off.
# --------------------------------------------------------------------------- #

from phase4_fakes import world  # noqa: E402,F401  (fixture)
from test_phase4_cases import planned as real_plan  # noqa: E402
from test_routine_148 import FCID, _decision  # noqa: E402


@pytest.fixture
def real(world):
    w = world
    w.add_case("p1-20261121-y", title="Made-up second finding")
    plans = [real_plan(w)["item_id"], real_plan(w, "p1-20261121-y")["item_id"]]
    fact = _decision(w.ws)
    srv = Served(w.ws, tools=w.tools(), environ=w.env)
    yield w, srv, plans, fact
    srv.stop()


def test_with_the_rule_off_routine_items_take_one_button_and_one_confirm(real, monkeypatch):
    w, ui, plans, fact = real
    ids = routine_ids(w.ws)
    assert sorted(ids) == sorted(plans + [fact["item"]])
    # Opening the list and the check step approve nothing by themselves.
    ui.get(lists.list_link("routine"))
    st, _, page = post(ui, form(w.ws, *ids))
    assert st == 200, page
    assert all(inbox.status(w.ws, inbox.find_item(w.ws, i)) == "open" for i in ids)
    assert not [e for e in events(w.ws) if e["kind"] == "inbox-answered"]
    seen = []
    real_answer = apply_mod.answer

    def spy(ws_, iid, **kw):
        seen.append((iid, kw.get("quote")))
        return real_answer(ws_, iid, **kw)
    monkeypatch.setattr(apply_mod, "answer", spy)
    st, head, page = ui.post(pages.ROUTINE_ACTION, confirm_fields(page))
    assert st == 303, page
    assert head["Location"] == lists.list_link("routine") + "&msg=routine-approved"
    # Each is recorded on its own, under the owner's name, from the page.
    answered = [e for e in events(w.ws) if e["kind"] == "inbox-answered"]
    assert sorted(e["detail"]["item_id"] for e in answered) == sorted(ids)
    assert all((e["who"], e["source"]) == (WHO, "ui") for e in answered)
    assert len({e["detail"]["answer_digest"] for e in answered}) == 3
    assert all(inbox.status(w.ws, inbox.find_item(w.ws, i)) == "handled" for i in ids)
    # Each plan's go used that plan's own short code, once.
    codes = {i: inbox.find_item(w.ws, i)["short_code"] for i in plans}
    assert len(set(codes.values())) == 2
    for iid, quote in seen:
        if iid in plans:
            assert quote == actions.PAGE_GO_QUOTE.format(code=codes[iid])
        else:
            assert quote is None
    q = store.LocalWorkQueue(w.ws)
    for cid in (w.case_id, "p1-20261121-y"):
        ap = q.get(cid)["plan"]["approved"]
        assert ap["source"] == "ui" and ap["who"] == WHO
        used = [e for e in q.events(cid) if e["kind"] == "go-used"]
        assert len(used) == 1 and used[0]["source"] == "ui"
    # The fact is approved as the owner's own, not under the standing rule.
    text = (w.ws / fact["path"]).read_text(encoding="utf-8")
    assert "state: draft" not in text
    [ok] = [e for e in events(w.ws) if e["kind"] == "fact-approved"]
    assert (ok["who"], ok["source"]) == (WHO, "ui")
    no_rule_approvals(w.ws)
    assert routine_ids(w.ws) == []
    _, _, page = ui.get(lists.list_link("routine") + "&msg=routine-approved")
    assert pages.e(actions.DONE["routine-approved"]) in page


def test_unticked_items_are_left_waiting(real):
    w, ui, plans, fact = real
    st, _, page = ui.act(pages.ROUTINE_ACTION, form(w.ws, plans[1]))
    assert st == 303, page
    assert inbox.status(w.ws, inbox.find_item(w.ws, plans[1])) == "handled"
    for iid in (plans[0], fact["item"]):
        assert inbox.status(w.ws, inbox.find_item(w.ws, iid)) == "open"
    assert sorted(routine_ids(w.ws)) == sorted([plans[0], fact["item"]])


def test_a_fact_whose_verdict_changed_meanwhile_is_refused(real):
    from test_routine_148 import _verdict
    w, ui, plans, fact = real
    st, _, page = post(ui, form(w.ws, plans[0], fact["item"]))
    assert st == 200, page
    sent = confirm_fields(page)
    _verdict(w.ws, reason="a made-up other reason")
    before = gf.tree(w.ws)
    st, _, page = ui.post(pages.ROUTINE_ACTION, sent)
    assert st == 400 and pages.e(f"{fact['item']}: not routine: ") in page
    assert "Nothing was recorded." in page
    assert gf.tree(w.ws) == before


# --------------------------------------------------------------------------- #
# A paused finding: Ascender suggests going on, and every check passes
# --------------------------------------------------------------------------- #

from test_phase5_stale import D2, ws as stale_ws  # noqa: E402,F401  (fixture)
from test_stale_recommend import CID, FP, _paused, _recommend  # noqa: E402


@pytest.fixture
def paused(stale_ws):
    _paused(stale_ws)
    assert _recommend(stale_ws)["state"] == "recommended"
    iid = store.LocalWorkQueue(stale_ws).get(CID)["stale"]["item_id"]
    r = Running(stale_ws)
    yield stale_ws, r, iid
    r.stop()


def test_a_paused_finding_goes_on_as_your_own_answer(paused):
    root, ui, iid = paused
    assert routine_ids(root) == [iid]
    assert tick(root, iid).endswith(":keep-going")
    st, _, page = post(ui, form(root, iid))
    assert st == 200 and "Approve 1 routine item?" in page
    assert pages.e(f"ascender inbox answer {iid} --choice keep-going --who Avery") in page
    st, _, page = ui.post(pages.ROUTINE_ACTION, confirm_fields(page))
    assert st == 303, page
    c = store.LocalWorkQueue(root).get(CID)
    assert c["waiting"] is None and c["stale"] is None
    h = c["stale_history"][-1]["choice"]
    assert (h["choice"], h["who"], h["source"]) == ("keep-going", WHO, "ui")
    [ev] = [e for e in events(root) if e["kind"] == "inbox-answered"]
    assert (ev["who"], ev["source"], ev["detail"]["choice"]) == (WHO, "ui", "keep-going")
    no_rule_approvals(root)


def _recommend_again(root, iid, choice, *, keep_item):
    """Ascender looks again and suggests another choice. That rewrites the
    item too (its "Why this asks you"); with `keep_item`, the item's old
    bytes are put back, so only the saved suggestion differs."""
    p = inbox.inbox_dir(root) / f"{iid}.md"
    old = p.read_bytes()
    _recommend(root, choice=choice, because="looked again")
    if keep_item:
        p.write_bytes(old)


def test_a_suggestion_changed_after_the_page_was_drawn_is_refused_as_a_change(paused):
    root, ui, iid = paused
    body = form(root, iid)
    _recommend_again(root, iid, "re-baseline", keep_item=False)
    before = gf.tree(root)
    st, _, page = post(ui, body)
    assert st == 409 and "1 routine item changed since you opened the page" in page
    assert gf.tree(root) == before


def test_a_suggestion_changed_after_the_page_was_drawn_is_refused(paused):
    root, ui, iid = paused
    body = form(root, iid)
    _recommend_again(root, iid, "re-baseline", keep_item=True)
    before = gf.tree(root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400, page
        assert pages.e(f"{iid}: Ascender's suggestion changed: it suggests re-baseline, "
                       "not keep-going") in page
    assert gf.tree(root) == before


def test_a_suggestion_changed_between_check_and_confirm_is_refused(paused):
    root, ui, iid = paused
    st, _, page = post(ui, form(root, iid))
    assert st == 200
    _recommend_again(root, iid, "close-resolved", keep_item=True)
    before = gf.tree(root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, confirm_fields(page))
    assert st == 400 and "it suggests close-resolved, not keep-going" in page
    assert gf.tree(root) == before


def test_a_lost_suggestion_is_refused(paused):
    root, ui, iid = paused
    st, _, page = post(ui, form(root, iid))
    assert st == 200
    q = store.LocalWorkQueue(root)
    c = q.get(CID)
    c["stale"]["recommendation"] = None
    q.save(c)
    before = gf.tree(root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, confirm_fields(page))
    assert st == 400 and "has not suggested a choice yet" in page
    assert gf.tree(root) == before


def test_a_flag_gone_meanwhile_is_no_longer_routine(paused):
    root, ui, iid = paused
    st, _, page = post(ui, form(root, iid))
    assert st == 200
    sig = root / "signals" / f"{D2}.json"
    doc = json.loads(sig.read_text())
    doc["signals"] = [s for s in doc["signals"] if s["fingerprint"] != FP]
    sig.write_text(json.dumps(doc))
    before = gf.tree(root)
    st, _, page = ui.post(pages.ROUTINE_ACTION, confirm_fields(page))
    assert st == 400 and pages.e(f"{iid}: not routine: ") in page and "check 3" in page
    assert gf.tree(root) == before
    assert store.LocalWorkQueue(root).get(CID)["waiting"] == store.PAUSED_STALE


# --------------------------------------------------------------------------- #
# The card of facts with no finding is never routine
# --------------------------------------------------------------------------- #

from test_routine_148 import fws, _fact_case  # noqa: E402,F401  (fixture)


def test_a_fact_with_no_finding_smuggled_in_is_refused(fws):
    _fact_case(fws)
    res = knowledge.draft(fws, slug="made-up-fact", folder="cluster",
                          title="A made-up fact", type_="observation", body="It holds.",
                          source="the weekly sweep", author="sweep-agent", by="sweep-agent",
                          tags=["epp"])
    mine = _decision(fws)
    iid = res["item"]
    r = Running(fws)
    try:
        body = {"item": [tick(fws, mine["item"]), tick(fws, iid, "approve")], "who": WHO}
        before = gf.tree(fws)
        for step in ("preview", "do"):
            st, _, page = post(r, body, step)
            assert st == 400 and "Nothing was recorded." in page, page
            assert pages.e(f"{iid}: not routine: a fact with no finding") in page
        assert gf.tree(fws) == before
    finally:
        r.stop()
    assert "state: draft" in (fws / res["path"]).read_text(encoding="utf-8")
