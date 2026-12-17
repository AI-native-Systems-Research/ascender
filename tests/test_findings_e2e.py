"""From the window's JSON to the record (findings guide design, owner
2026-11-25; build step 4, the lead's joining test).

Each test reads the view the window reads (/api/finding, /api/item,
/api/inbox), builds the body the window's button sends from it, the way
ascender/ui/web/pane.js does (the item's digest from the finding's items,
the case digest, `back`, `what`), posts it, posts the Confirm's own fields,
and checks what was recorded. So what the window sends and what the
actions read (ascender.ui.actions, its FORM CONTRACT) are held together.

The server runs in a thread and is stopped by the handle the test kept
(test_findings_actions.Page). Gos use the `world` fixture: the runtime's
test engine, never a real simulator run; world.cleanup stops only what it
launched.
"""
from __future__ import annotations

import pytest

from ascender import cli, guide, guide_requests, inbox, moving_on as M, unattended
from ascender.cases import action as action_mod, stages, store
from ascender.investigation.runtime import goes
from ascender.seams import approvals as approvals_mod
from ascender.ui import actions, data, lists

from phase4_fakes import world  # noqa: F401  (fixture)
from test_findings_actions import Page, _case_events
from test_phase4_cases import _case, approved_plan, planned
import test_phase6_actions as P6
import test_phase7_rung3 as R3
from test_phase6_actions import gh  # noqa: F401  (fixture: a stand-in GitHub CLI)

WHO = "Avery"
NOTE = "test both pools, and keep the run under 30 min"


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def page_of():
    started: list[Page] = []

    def start(ws, **kw):
        p = Page(ws, **kw)
        started.append(p)
        return p
    yield start
    for p in started:
        p.stop()


def _answers(ws) -> list[str]:
    d = inbox.answers_dir(ws)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def _button(view: dict, do: str, item_id: str | None = None) -> dict | None:
    return next((b for b in view["finding"]["buttons"] if b["do"] == do
                 and (item_id is None or b.get("item_id") == item_id)), None)


def _go_body(view: dict, iid: str, back: str = "finding") -> dict:
    """What the pane's go button sends (answerGo): the item from the
    finding's own items, its digest, choice go, the name, back. No code."""
    item = view["items"][iid]
    assert item["state"] == "open" and item["is_go"], item
    return {"digest": item["digest"], "choice": "go", "who": WHO, "back": back}


def _finding_body(view: dict, do: str, **typed) -> dict:
    """What the pane's finding button sends (findingButton): the case
    digest, plus `what` for "Do this now", or what the person types."""
    b = _button(view, do)
    assert b is not None, [x["do"] for x in view["finding"]["buttons"]]
    if do == "do-now":
        return {"digest": view["digest"], "what": b.get("step") or ""}
    return dict({"digest": view["digest"]}, **typed)


def test_a_launch_go_from_the_finding_page_to_the_record(world, page_of):
    """A go: the finding pane's one-click button (no code), its Confirm with
    the go card, then the record: source ui, used once, nothing in
    inbox/answers/ from the page."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    iid = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)["item_id"]
    answers = _answers(w.ws)
    pg = page_of(w.ws, environ=w.env, tools=w.tools())

    view = pg.finding(w.case_id)
    assert iid in [x["item_id"] for s in view["finding"]["steps"] for x in s["waits"]]
    c = pg.confirm(f"/inbox/{iid}/answer", _go_body(view, iid))
    assert c["card"] is not None and c["card"]["item_id"] == iid    # the go card
    assert prep["prep_id"] in c["command"]                           # the chat command
    assert "code" not in c["fields"]
    st, res = pg.do(c)
    assert st == 200 and res["done"]["key"] == "gone", res
    assert res["done"]["open"] == {"type": "finding", "id": w.case_id}

    rows = appr.launch_approvals(w.study())
    assert [(r.get("source"), r.get("who")) for r in rows] == [("ui", WHO)]
    assert pg.do(c)[0] == 400                                         # the same Confirm again
    assert len(appr.launch_approvals(w.study())) == 1
    assert _answers(w.ws) == answers                                  # the page wrote none


def test_a_plan_go_from_the_first_page_to_the_record(world, page_of):
    """The same from Needs you (issue #148): its card opens the go's
    finding; the go given there is recorded once, and the Done opens the
    next open item in that list (or the list, when none is left)."""
    w = world
    iid = planned(w)["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    key = next(r["list"] for f in guide.build_map(w.ws)["findings"] for s in f["steps"]
               for r in s["waits"] if r["item_id"] == iid)
    card = next(c for c in pg.cards("needs") if c.get("item_id") == iid)
    assert card["list"] == key and card["case_id"] == w.case_id
    view = pg.finding(card["case_id"])
    c = pg.confirm(f"/inbox/{iid}/answer", _go_body(view, iid, back=key))
    assert c["card"] is not None
    st, res = pg.do(c)
    assert st == 200 and res["done"]["key"] == "gone", res
    left = [r["id"] for r in lists.todo_lists(guide.build_map(w.ws))[key]]
    want = {"type": "item", "id": left[0], "list": key} if left else \
        {"type": "list", "list": key}
    assert res["done"]["open"] == want
    assert _case(w)["plan"]["approved"]["source"] == "ui"
    used = _case_events(w.ws, w.case_id, "go-used")
    assert [e["source"] for e in used] == ["ui"]
    assert pg.do(c)[0] == 400
    assert len(_case_events(w.ws, w.case_id, "go-used")) == 1
    assert _answers(w.ws) == []


def test_change_the_plan_at_the_run_go_then_do_this_now(world, page_of, capsys):
    """Change the plan at the run's go, from the finding pane: the launch
    card is superseded, the finding is back at its plan, and `ascender
    move-on` names the owner's note. Then the finding moves on by itself,
    so the pane offers "Do this now": pressing it queues the step, the map
    shows it asked and offers it no more."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    iid = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)["item_id"]
    answers = _answers(w.ws)
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    cid = w.case_id

    view = pg.finding(cid)
    c = pg.confirm(f"/finding/{cid}/change-plan",
                   _finding_body(view, "change-plan", note=NOTE, who=WHO))
    assert "case review" in c["command"]                              # the chat command
    st, res = pg.do(c)
    assert st == 200 and res["done"]["key"] == "plan-back", res
    assert res["done"]["open"] == {"type": "finding", "id": cid}

    case = _case(w)
    assert case["stage"] == "plan" and case["plan"]["approved"] is None
    assert inbox.handled(w.ws)[iid]["result"] == f"superseded: {WHO} sent the plan back"
    (ev,) = [e for e in store.LocalWorkQueue(w.ws).events(cid) if e["kind"] == "plan-reworked"]
    assert ev["source"] == "ui" and ev["detail"]["note"] == NOTE
    entry = next(e for e in M.next_steps(w.ws)["findings"] if e["case_id"] == cid)
    assert entry["owner_note"] == NOTE
    capsys.readouterr()
    assert cli.main(["move-on", "--workspace", str(w.ws)]) == 0
    assert NOTE in capsys.readouterr().out

    # Back at its plan, the finding moves on by itself: "Do this now".
    view = pg.finding(cid)
    body = _finding_body(view, "do-now")
    assert "who" not in body                                          # a request names no one
    c = pg.confirm(f"/finding/{cid}/do-now", body)
    st, res = pg.do(c)
    assert st == 200 and res["done"]["key"] == "queued", res
    f = guide.build_map(w.ws, case_id=cid)["findings"][0]
    assert [r["step"] for r in f["requested"]] == [body["what"]]
    assert not [b for b in f["buttons"] if b["do"] == "do-now"]
    view = pg.finding(cid)
    assert _button(view, "do-now") is None
    assert [r["step"] for r in view["finding"]["requested"]] == [body["what"]]
    assert _answers(w.ws) == answers                                  # the page wrote none


def test_every_button_in_the_views_sends_what_the_actions_read(world, page_of):
    """The FORM CONTRACT (ascender/ui/actions.py): the views give each go
    or answer its item digest (the one actions read) and each finding
    button the case digest; "Do this now" names a step the actions take;
    every button names an action the server takes; no view asks for a
    code."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                      appr=approvals_mod.local(w.ws, w.tools()))
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    seen = set()
    view = pg.finding(w.case_id)
    assert view["digest"] == data.case_digest(w.ws, w.case_id)
    for iid, item in view["items"].items():
        if item["state"] == "open":
            assert item["digest"] == data.item_digest(w.ws, iid)
            seen.add("answer")
    for b in view["finding"]["buttons"]:
        if b.get("item_id"):
            assert b["item_id"] in view["items"]
            continue
        assert b["do"] in actions.FINDING_ACTIONS, b
        if b["do"] == "do-now":
            assert b["step"] in guide_requests.REQUEST_STEPS
        seen.add(b["do"])
    opened = [i for i in data.inbox_view(w.ws) if i["state"] == "open"]
    assert opened
    for i in opened:
        v = pg.item(i["item_id"])
        assert v["item"]["digest"] == data.item_digest(w.ws, i["item_id"])
        back = (v["ref"] or {}).get("list") or "inbox"
        assert back in actions.BACK
    for c in pg.cards("needs"):
        assert "code" not in c and "short_code" not in c
    assert {"answer", "change-plan", "not-worth-it"} <= seen


@pytest.mark.parametrize("back", ["finding", "finding:waits-go", "either-way", "home",
                                  "inbox", "elsewhere"])
def test_a_refused_answer_writes_nothing_from_any_page(world, page_of, back):
    """A go posted from the finding pane, an item's pane or Needs you that
    is refused (here: no name) does nothing; the window stays where it was.
    "home" and "inbox" stay in BACK for a client from before issue #148;
    a `back` that is not one of BACK is refused too."""
    w = world
    iid = planned(w)["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    st, res = pg.preview(f"/inbox/{iid}/answer", {
        "digest": data.item_digest(w.ws, iid), "choice": "go", "back": back})
    assert st == 400 and res["kind"] == "not-done", res
    assert inbox.status(w.ws, w.item(iid)) == "open"
    assert _answers(w.ws) == []


# --------------------------------------------------------------------------- #
# Rung 3 and filing through the window (step 4 review): one click, then
# Confirm with the go card, and still what they need today. Rung 3 needs
# someone present (owner decision 2026-11-24); filing is refused unattended
# and is filed once. Both are apply.answer's and groundwork's own checks.
# --------------------------------------------------------------------------- #


def _go_from_the_finding_page(pg: Page, cid: str, iid: str) -> dict:
    """The finding pane's one-click go for `iid`, with a name: its Confirm
    (with the go card)."""
    view = pg.finding(cid)
    c = pg.confirm(f"/inbox/{iid}/answer", _go_body(view, iid))
    assert c["card"] is not None and "code" not in c["fields"]     # the card above Confirm
    return c


def test_a_rung3_go_from_the_finding_page_is_recorded_as_ui_and_used_once(world, page_of):
    w = world
    _plan, res = R3.handed_off(w)
    iid = res["item_id"]
    assert w.item(iid)["kind"] == "rung3-approval"
    answers = _answers(w.ws)              # the setup's own inbox answers
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    c = _go_from_the_finding_page(pg, w.case_id, iid)
    st, res = pg.do(c)
    assert st == 200 and res["done"]["key"] == "gone", res
    assert res["done"]["open"] == {"type": "finding", "id": w.case_id}
    a = _case(w)["rung3"]["approved"]
    assert (a["who"], a["source"]) == (WHO, "ui")
    (row,) = [g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]
    # A live go (chat or page) names what the owner gave, not an answer file.
    assert (row["who"], row["source"], row["item_id"]) == (WHO, "ui", None)
    assert iid in inbox.handled(w.ws)                         # the go item is spent
    assert pg.do(c)[0] == 400                                 # the same Confirm again
    assert len([g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]) == 1
    assert _answers(w.ws) == answers                          # the page wrote none


def test_a_rung3_go_from_the_page_is_refused_unattended_and_stays_unused(world, page_of):
    """Rung 3 needs someone present: a page in an unattended session gives
    no rung 3 go, writes nothing, and the go is still good attended."""
    w = world
    _plan, res = R3.handed_off(w)
    iid = res["item_id"]
    attended = page_of(w.ws, environ=w.env, tools=w.tools())
    c = _go_from_the_finding_page(attended, w.case_id, iid)
    away = page_of(w.ws, environ=w.environ(True), tools=w.tools(True))
    before = R3._files(w.ws)
    st, res = away.do(c)
    assert st in (400, 403), res
    assert R3._files(w.ws) == before
    assert _case(w)["rung3"]["approved"] is None
    assert not [g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]
    st, res = attended.do(c)
    assert st == 200 and "done" in res, res
    assert _case(w)["rung3"]["approved"]["source"] == "ui"


def test_file_it_from_the_finding_page_files_once_with_source_ui(world, gh, page_of):
    w = world
    env = gh.env(w)
    P6.to_verdict(w, "project-bug")
    iid = action_mod.draft(w.ws, w.case_id, by="test agent", tools=w.tools())["item_id"]
    assert w.item(iid)["kind"] == "issue-approval"
    answers = _answers(w.ws)              # the setup's own inbox answers
    pg = page_of(w.ws, environ=env, tools=w.tools())
    c = _go_from_the_finding_page(pg, w.case_id, iid)
    assert gh.calls() == []                                   # the preview files nothing
    st, res = pg.do(c)
    assert st == 200 and res["done"]["key"] == "gone", res
    assert len(gh.issues()) == 1
    case = _case(w)
    assert case["status"] == "closed" and case["closed"]["as"] == "filed"
    assert case["action"]["filed"]["who"] == WHO
    (ev,) = _case_events(w.ws, w.case_id, "filed")
    assert (ev["who"], ev["source"]) == (WHO, "ui")
    issue_gos = [e for e in _case_events(w.ws, w.case_id, "go-used")
                 if e["detail"]["kind"] == "issue"]
    assert [e["source"] for e in issue_gos] == ["ui"]
    n = len(gh.calls())
    assert pg.do(c)[0] == 400                                 # the same Confirm again
    assert len(gh.calls()) == n and len(gh.issues()) == 1
    assert _answers(w.ws) == answers                          # the page wrote none


def test_file_it_from_the_page_is_refused_unattended(world, gh, page_of):
    """Filing is never unattended: no program starts, nothing is written,
    and the go is still good attended."""
    w = world
    P6.to_verdict(w, "project-bug")
    iid = action_mod.draft(w.ws, w.case_id, by="test agent", tools=w.tools())["item_id"]
    attended = page_of(w.ws, environ=gh.env(w), tools=w.tools())
    c = _go_from_the_finding_page(attended, w.case_id, iid)
    away = page_of(w.ws, environ=gh.env(w, unattended_=True), tools=w.tools(True))
    before = R3._files(w.ws)
    st, res = away.do(c)
    assert st in (400, 403), res
    assert gh.calls() == [] and R3._files(w.ws) == before
    assert _case(w)["action"]["filed"] is None
    st, res = attended.do(c)
    assert st == 200 and "done" in res, res
    assert len(gh.issues()) == 1
