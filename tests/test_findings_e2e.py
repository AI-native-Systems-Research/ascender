"""From the page's HTML to the record (findings guide design, owner
2026-11-25; build step 4, the lead's joining test).

Each test reads a page the server drew, takes the form a person would
press (the fields exactly as the page wrote them), posts it, reads the
Confirm page the same way, posts that, and checks what was recorded. So
the page's forms (ascender.ui.pages) and what the actions read
(ascender.ui.actions, its FORM CONTRACT) are held together.

The server runs in a thread and is stopped by the handle the test kept
(test_findings_actions.Page). Gos use the `world` fixture: the runtime's
test engine, never a real simulator run; world.cleanup stops only what it
launched.
"""
from __future__ import annotations

import html
import re

import pytest

from ascender import cli, guide, guide_requests, inbox, moving_on as M, unattended
from ascender.cases import action as action_mod, stages, store
from ascender.investigation.runtime import goes
from ascender.seams import approvals as approvals_mod
from ascender.ui import actions, data, lists, pages

from phase4_fakes import world  # noqa: F401  (fixture)
from test_findings_actions import Page, _case_events
from test_phase4_cases import _case, approved_plan, planned
import test_phase6_actions as P6
import test_phase7_rung3 as R3
from test_phase6_actions import gh  # noqa: F401  (fixture: a stand-in GitHub CLI)

WHO = "Avery"
NOTE = "test both pools, and keep the run under 30 min"
_FORM = re.compile(r'<form method="post" action="([^"]+)"([^>]*)>(.*?)</form>', re.S)
_HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)">')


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


def _forms(page: str, cls: str | None = None) -> list[tuple[str, str, dict[str, list[str]]]]:
    """(action, inner HTML, hidden fields) of each POST form on the page
    (with `cls`, only forms of that class)."""
    out = []
    for action, attrs, inner in _FORM.findall(page):
        if cls is not None and f'class="{cls}"' not in attrs:
            continue
        sent: dict[str, list[str]] = {}
        for k, v in _HIDDEN.findall(inner):
            sent.setdefault(k, []).append(html.unescape(v))
        out.append((html.unescape(action), inner, sent))
    return out


def _form(page: str, action: str, cls: str | None = None
          ) -> tuple[str, dict[str, list[str]]]:
    """The one form posting to `action` (of class `cls`), with its hidden
    fields."""
    found = [(i, s) for a, i, s in _forms(page, cls) if a == action]
    assert len(found) == 1, (action, [a for a, _, _ in _forms(page, cls)])
    return found[0]


def _get(pg: Page, path: str) -> str:
    st, _, page = pg.req("GET", path)
    assert st == 200, page
    return page


def _answers(ws) -> list[str]:
    d = inbox.answers_dir(ws)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def _press(pg: Page, page: str, action: str, typed: dict[str, str],
           cls: str | None = None) -> tuple[str, str]:
    """Press the form posting to `action` (of class `cls`): its hidden
    fields as drawn, plus what a person types. Returns the Confirm page and
    its form's action."""
    inner, sent = _form(page, action, cls)
    assert sent["step"] == ["preview"] and sent["token"] == [pg.srv.token]
    for name in typed:          # only fields the page really asks for
        assert f'name="{name}"' in inner, (name, inner)
    st, _, conf = pg.post(action, {**sent, **{k: [v] for k, v in typed.items()}})
    assert st == 200, conf
    return conf, action


def _confirm(pg: Page, conf: str) -> tuple[int, dict, str, tuple[str, dict]]:
    """Post the Confirm page's own form, as drawn."""
    (action, _inner, sent), = [f for f in _forms(conf) if f[2].get("step") == ["do"]]
    st, h, page = pg.post(action, sent)
    return st, h, page, (action, sent)


def test_a_launch_go_from_the_finding_page_to_the_record(world, page_of):
    """A go: the finding page's one-click form (no code), its Confirm with
    the go card, then the record: source ui, used once, nothing in
    inbox/answers/ from the page."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    iid = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)["item_id"]
    answers = _answers(w.ws)
    pg = page_of(w.ws, environ=w.env, tools=w.tools())

    page = _get(pg, pages.case_link(w.case_id))
    # The map comes first on the finding page, above today's sections.
    assert page.index('class="card finding-map"') < page.index('class="card head"')
    action = pages.item_link(iid) + "/answer"
    inner, sent = _form(page, action, "go-form")
    assert 'name="code"' not in inner                         # one click: no code
    assert sent["choice"] == ["go"] and sent["back"] == ["finding"]
    conf, _ = _press(pg, page, action, {"who": WHO}, "go-form")
    assert 'class="go-card"' in conf                          # the card above Confirm
    assert html.escape(prep["prep_id"]) in conf               # the chat command
    st, h, _page, again = _confirm(pg, conf)
    assert st == 303 and h["Location"] == pages.case_link(w.case_id) + "?msg=gone"

    rows = appr.launch_approvals(w.study())
    assert [(r.get("source"), r.get("who")) for r in rows] == [("ui", WHO)]
    st, _, page = pg.post(*again)                             # the same Confirm again
    assert st == 400
    assert len(appr.launch_approvals(w.study())) == 1
    assert _answers(w.ws) == answers                          # the page wrote none


def test_a_plan_go_from_the_first_page_to_the_record(world, page_of):
    """The same from the first page, "To do" (issue #148): its row opens
    the go's own page, with the list on the left; the go given there is
    recorded once, and the next open item in that list opens (or the list,
    when none is left)."""
    w = world
    iid = planned(w)["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    key = next(r["list"] for f in guide.build_map(w.ws)["findings"] for s in f["steps"]
               for r in s["waits"] if r["item_id"] == iid)
    first = _get(pg, lists.list_link(key))
    link = lists.item_page(iid, key)
    assert f'href="{html.escape(link)}"' in first and 'class="go-form"' not in first
    page = _get(pg, link)
    action = pages.item_link(iid) + "/answer"
    inner, sent = _form(page, action, "go-form")
    assert 'name="code"' not in inner and sent["back"] == [key]
    conf, _ = _press(pg, page, action, {"who": WHO}, "go-form")
    assert 'class="go-card"' in conf
    st, h, _page, again = _confirm(pg, conf)
    left = [r["id"] for r in lists.todo_lists(guide.build_map(w.ws))[key]]
    assert st == 303 and h["Location"] == (
        lists.item_page(left[0], key, done=iid) if left
        else lists.list_link(key) + "&done=" + iid) + "&msg=gone"
    assert _case(w)["plan"]["approved"]["source"] == "ui"
    used = _case_events(w.ws, w.case_id, "go-used")
    assert [e["source"] for e in used] == ["ui"]
    assert pg.post(*again)[0] == 400
    assert len(_case_events(w.ws, w.case_id, "go-used")) == 1
    assert _answers(w.ws) == []


def test_change_the_plan_at_the_run_go_then_do_this_now(world, page_of, capsys):
    """Change the plan at the run's go, from the finding page: the launch
    card is superseded, the finding is back at its plan, and `ascender
    move-on` names the owner's note. Then the finding moves on by itself,
    so the page offers "Do this now": pressing it queues the step, the map
    shows it asked and offers it no more."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    iid = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)["item_id"]
    answers = _answers(w.ws)
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    cid = w.case_id

    page = _get(pg, pages.case_link(cid))
    action = pages.finding_link(cid) + "/change-plan"
    conf, _ = _press(pg, page, action, {"note": NOTE, "who": WHO})
    assert "case review" in html.unescape(conf)                # the chat command
    st, h, _page, _again = _confirm(pg, conf)
    assert st == 303, _page
    assert h["Location"] == pages.case_link(cid) + "?msg=plan-back"

    c = _case(w)
    assert c["stage"] == "plan" and c["plan"]["approved"] is None
    assert inbox.handled(w.ws)[iid]["result"] == f"superseded: {WHO} sent the plan back"
    (ev,) = [e for e in store.LocalWorkQueue(w.ws).events(cid) if e["kind"] == "plan-reworked"]
    assert ev["source"] == "ui" and ev["detail"]["note"] == NOTE
    entry = next(e for e in M.next_steps(w.ws)["findings"] if e["case_id"] == cid)
    assert entry["owner_note"] == NOTE
    capsys.readouterr()
    assert cli.main(["move-on", "--workspace", str(w.ws)]) == 0
    assert NOTE in capsys.readouterr().out

    # Back at its plan, the finding moves on by itself: "Do this now".
    page = _get(pg, pages.case_link(cid))
    action = pages.finding_link(cid) + "/do-now"
    inner, sent = _form(page, action)
    assert 'name="who"' not in inner                          # a request names no one
    conf, _ = _press(pg, page, action, {})
    st, h, _page, _again = _confirm(pg, conf)
    assert st == 303 and h["Location"] == pages.case_link(cid) + "?msg=queued"
    f = guide.build_map(w.ws, case_id=cid)["findings"][0]
    assert [r["step"] for r in f["requested"]] == sent["what"]
    assert not [b for b in f["buttons"] if b["do"] == "do-now"]
    page = _get(pg, pages.case_link(cid))
    assert pages.finding_link(cid) + "/do-now" not in [a for a, _, _ in _forms(page)]
    assert "Asked for the next run" in page
    assert _answers(w.ws) == answers                          # the page wrote none


def test_every_form_on_the_pages_sends_what_the_actions_read(world, page_of):
    """The FORM CONTRACT (ascender/ui/actions.py): a go or answer form sends
    the item digest and back (one of actions.BACK); a finding's form
    sends the case digest; "Do this now" sends `what`; no form has a code
    field."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                      appr=approvals_mod.local(w.ws, w.tools()))
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    seen = set()
    items = [lists.item_page(i["item_id"]) for i in data.inbox_view(w.ws)
             if i["state"] == "open"]
    assert items
    for path in ("/", "/findings", pages.case_link(w.case_id), *items):
        for action, inner, sent in _forms(_get(pg, path)):
            assert 'name="code"' not in inner, (path, action)
            if action.endswith("/answer"):
                iid = action.split("/")[2]
                assert sent["digest"] == [data.item_digest(w.ws, iid)]
                assert sent.get("back", ["inbox"])[0] in actions.BACK
                seen.add("answer")
            elif action.startswith("/finding/"):
                name = action.rsplit("/", 1)[1]
                assert name in actions.FINDING_ACTIONS
                assert sent["digest"] == [data.case_digest(w.ws, w.case_id)]
                if name == "do-now":
                    assert sent["what"][0] in guide_requests.REQUEST_STEPS
                seen.add(name)
    assert {"answer", "change-plan", "not-worth-it"} <= seen


@pytest.mark.parametrize("back, where", [
    ("finding", "case"), ("finding:waits-go", "case:waits-go"), ("either-way", "item"),
    ("home", "/"), ("inbox", "/"), ("elsewhere", "/")])
def test_a_refused_answer_goes_back_to_the_page_it_came_from(world, page_of, back, where):
    """A go posted from the finding page, an item's page or To do that is
    refused (here: no name) links Back to that page. "home" and "inbox"
    stay in BACK for a form drawn before issue #148; both are To do now. A
    `back` that is not one of BACK goes to To do."""
    w = world
    iid = planned(w)["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    st, _, page = pg.preview(pages.item_link(iid) + "/answer", {
        "digest": data.item_digest(w.ws, iid), "choice": "go", "back": back})
    assert st == 400, page
    link = {"case": pages.case_link(w.case_id),
            "case:waits-go": lists.finding_page(w.case_id, "waits-go"),
            "item": lists.item_page(iid, "either-way")}.get(where, where)
    assert f'<a href="{html.escape(link)}">Back</a>' in page
    assert _answers(w.ws) == []


# --------------------------------------------------------------------------- #
# Rung 3 and filing through the page (step 4 review): one click, then
# Confirm with the go card, and still what they need today. Rung 3 needs
# someone present (owner decision 2026-11-24); filing is refused unattended
# and is filed once. Both are apply.answer's and groundwork's own checks.
# --------------------------------------------------------------------------- #


def _go_from_the_finding_page(pg: Page, cid: str, iid: str) -> tuple[str, str]:
    """The finding page's one-click go form for `iid` pressed with a name:
    the Confirm page (with the go card) and the finding page it came from."""
    page = _get(pg, pages.case_link(cid))
    action = pages.item_link(iid) + "/answer"
    inner, sent = _form(page, action, "go-form")
    assert 'name="code"' not in inner and sent["choice"] == ["go"]
    conf, _ = _press(pg, page, action, {"who": WHO}, "go-form")
    assert 'class="go-card"' in conf                          # the card above Confirm
    return conf, page


def test_a_rung3_go_from_the_finding_page_is_recorded_as_ui_and_used_once(world, page_of):
    w = world
    _plan, res = R3.handed_off(w)
    iid = res["item_id"]
    assert w.item(iid)["kind"] == "rung3-approval"
    answers = _answers(w.ws)              # the setup's own inbox answers
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    conf, _ = _go_from_the_finding_page(pg, w.case_id, iid)
    st, h, _page, again = _confirm(pg, conf)
    assert st == 303 and h["Location"] == pages.case_link(w.case_id) + "?msg=gone", _page
    a = _case(w)["rung3"]["approved"]
    assert (a["who"], a["source"]) == (WHO, "ui")
    (row,) = [g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]
    # A live go (chat or page) names what the owner gave, not an answer file.
    assert (row["who"], row["source"], row["item_id"]) == (WHO, "ui", None)
    assert iid in inbox.handled(w.ws)                         # the go item is spent
    assert pg.post(*again)[0] == 400                          # the same Confirm again
    assert len([g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]) == 1
    assert _answers(w.ws) == answers                          # the page wrote none


def test_a_rung3_go_from_the_page_is_refused_unattended_and_stays_unused(world, page_of):
    """Rung 3 needs someone present: a page in an unattended session gives
    no rung 3 go, writes nothing, and the go is still good attended."""
    w = world
    _plan, res = R3.handed_off(w)
    iid = res["item_id"]
    attended = page_of(w.ws, environ=w.env, tools=w.tools())
    conf, _ = _go_from_the_finding_page(attended, w.case_id, iid)
    (action, _inner, sent), = [f for f in _forms(conf) if f[2].get("step") == ["do"]]
    away = page_of(w.ws, environ=w.environ(True), tools=w.tools(True))
    before = R3._files(w.ws)
    st, _, page = away.post(action, sent)
    assert st in (400, 403), page
    assert R3._files(w.ws) == before
    assert _case(w)["rung3"]["approved"] is None
    assert not [g for g in goes.list_used(w.study()) if g["kind"] == "rung3"]
    st, h, page = attended.post(action, sent)
    assert st == 303, page
    assert _case(w)["rung3"]["approved"]["source"] == "ui"


def test_file_it_from_the_finding_page_files_once_with_source_ui(world, gh, page_of):
    w = world
    env = gh.env(w)
    P6.to_verdict(w, "project-bug")
    iid = action_mod.draft(w.ws, w.case_id, by="test agent", tools=w.tools())["item_id"]
    assert w.item(iid)["kind"] == "issue-approval"
    answers = _answers(w.ws)              # the setup's own inbox answers
    pg = page_of(w.ws, environ=env, tools=w.tools())
    conf, _ = _go_from_the_finding_page(pg, w.case_id, iid)
    assert gh.calls() == []                                   # the preview files nothing
    st, h, _page, again = _confirm(pg, conf)
    assert st == 303 and h["Location"] == pages.case_link(w.case_id) + "?msg=gone", _page
    assert len(gh.issues()) == 1
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "filed"
    assert c["action"]["filed"]["who"] == WHO
    (ev,) = _case_events(w.ws, w.case_id, "filed")
    assert (ev["who"], ev["source"]) == (WHO, "ui")
    issue_gos = [e for e in _case_events(w.ws, w.case_id, "go-used")
                 if e["detail"]["kind"] == "issue"]
    assert [e["source"] for e in issue_gos] == ["ui"]
    n = len(gh.calls())
    assert pg.post(*again)[0] == 400                          # the same Confirm again
    assert len(gh.calls()) == n and len(gh.issues()) == 1
    assert _answers(w.ws) == answers                          # the page wrote none


def test_file_it_from_the_page_is_refused_unattended(world, gh, page_of):
    """Filing is never unattended: no program starts, nothing is written,
    and the go is still good attended."""
    w = world
    P6.to_verdict(w, "project-bug")
    iid = action_mod.draft(w.ws, w.case_id, by="test agent", tools=w.tools())["item_id"]
    attended = page_of(w.ws, environ=gh.env(w), tools=w.tools())
    conf, _ = _go_from_the_finding_page(attended, w.case_id, iid)
    (action, _inner, sent), = [f for f in _forms(conf) if f[2].get("step") == ["do"]]
    away = page_of(w.ws, environ=gh.env(w, unattended_=True), tools=w.tools(True))
    before = R3._files(w.ws)
    st, _, page = away.post(action, sent)
    assert st in (400, 403), page
    assert gh.calls() == [] and R3._files(w.ws) == before
    assert _case(w)["action"]["filed"] is None
    st, h, page = attended.post(action, sent)
    assert st == 303, page
    assert len(gh.issues()) == 1
