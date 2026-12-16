"""The page's buttons (findings guide design, owner 2026-11-25; build step 4):
a one-click go, "Not worth it", "Change the plan" and "Do this now".

Each test starts its own server on a free port, in a thread, and stops only
that server, through the handle it kept (shutdown, server_close, join);
never anything by name. A real go uses the `world` fixture: the server gets
the world's environment and its study tools, bound to the runtime's test
engine, so a launch never starts a real simulator run; world.cleanup stops
only what it launched.
"""
from __future__ import annotations

import html
import http.client
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

import pytest

import guide_fakes as gf
from ascender import cli, guide, guide_requests, inbox, ledger, unattended
from ascender.cases import apply as apply_mod, edit, stages, store
from ascender.seams import approvals as approvals_mod
from ascender.ui import actions, data, pages, server

from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase4_cases import _case, planned

WHO = "Robin"
DAY = gf.DAY


# --------------------------------------------------------------------------- #
# A page server of this test's own
# --------------------------------------------------------------------------- #


class Page:
    """One server, in a thread, stopped by its own handle."""

    def __init__(self, ws: Path, *, environ=None, tools=None) -> None:
        self.srv = server.UIServer(ws, environ=environ if environ is not None else {},
                                   tools=tools)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)

    def req(self, method, path, *, body=None, cookie=True, origin=True, host=None,
            origin_value=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        h = {"Host": host or f"127.0.0.1:{self.srv.port}"}
        if cookie:
            h["Cookie"] = f"{self.srv.cookie}={self.srv.token}"
        if body is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
            if origin:
                h["Origin"] = origin_value or self.srv.origin
        data_ = urlencode(body, doseq=True).encode() if body is not None else None
        c.request(method, path, body=data_, headers=h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read().decode("utf-8")
        c.close()
        return out

    def post(self, path, body, **kw):
        return self.req("POST", path, body=body, **kw)

    def preview(self, path, fields):
        return self.post(path, dict(fields, token=self.srv.token, step="preview"))

    def confirm(self, page):
        """The Confirm form's action and the fields it sends again."""
        form = re.search(r'<form method="post" action="([^"]+)">(.*?)</form>', page, re.S)
        assert form, page
        sent: dict[str, list[str]] = {}
        for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">',
                               form.group(2)):
            sent.setdefault(k, []).append(html.unescape(v))
        assert sent["step"] == ["do"]
        return html.unescape(form.group(1)), sent


def _no_answer_files(ws) -> bool:
    d = inbox.answers_dir(ws)
    return not d.exists() or not any(d.iterdir())


def _case_events(ws, cid, kind):
    return [e for e in store.LocalWorkQueue(ws).events(cid) if e["kind"] == kind]


def _ws_events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _find(doc, cid):
    return next(f for f in list(doc["findings"]) + list(doc["done"]) if f["case_id"] == cid)


def _button(ws, cid, do):
    return next((b for b in _find(guide.build_map(ws), cid)["buttons"] if b["do"] == do), None)


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def gws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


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


# --------------------------------------------------------------------------- #
# One-click go
# --------------------------------------------------------------------------- #


def test_a_one_click_plan_go_is_recorded_as_ui_and_used_once(world, page_of):
    w = world
    iid = planned(w)["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    code = w.item(iid)["short_code"]
    form = {"digest": data.item_digest(w.ws, iid), "choice": "go", "who": "Avery",
            "back": "finding"}
    # The preview needs no code, and carries the go's card from the map.
    conf = actions.run(w.ws, "answer", iid, dict((k, [v]) for k, v in form.items()),
                       w.env, tools=w.tools())
    assert isinstance(conf, actions.Confirm) and conf.card is not None
    assert conf.card["item_id"] == iid and conf.card["finding"]["case_id"] == w.case_id
    assert conf.argv[:4] == ["ascender", "inbox", "answer", iid]
    assert conf.argv[conf.argv.index("--quote") + 1] == f"go {code}"   # the chat command
    st, _, page = pg.preview(f"/inbox/{iid}/answer", form)
    assert st == 200, page
    assert html.escape(conf.card["recommendation"]["said"], quote=True) in page
    assert pages.SAME_FROM_A_TERMINAL in page      # its command is the same go, from chat
    action, sent = pg.confirm(page)
    assert "code" not in sent and sent["back"] == ["finding"]
    st, h, page = pg.post(action, sent)
    assert st == 303, page
    assert h["Location"] == pages.case_link(w.case_id) + "?msg=gone"
    c = _case(w)
    assert c["plan"]["approved"]["source"] == "ui"
    assert c["plan"]["approved"]["who"] == "Avery"
    used = _case_events(w.ws, w.case_id, "go-used")
    assert len(used) == 1 and used[0]["source"] == "ui"
    ans = _ws_events(w.ws, "inbox-answered")
    assert [(e["source"], e["detail"]["choice"]) for e in ans] == [("ui", "go")]
    # The same Confirm again is refused: the go was used once.
    st, _, page = pg.post(action, sent)
    assert st == 400 and "already handled" in page
    assert len(_case_events(w.ws, w.case_id, "go-used")) == 1
    assert _no_answer_files(w.ws)


def test_a_one_click_launch_go_is_recorded_as_ui_and_used_once(world, page_of):
    w = world
    res = planned(w)
    apply_mod.answer(w.ws, res["item_id"], choice="go", who="Avery", source="chat",
                     quote="go " + w.item(res["item_id"])["short_code"], tools=w.tools(),
                     environ=w.env)
    prep = w.prepared()
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                             appr=approvals_mod.local(w.ws, w.tools()))
    iid = item["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    st, _, page = pg.preview(f"/inbox/{iid}/answer", {
        "digest": data.item_digest(w.ws, iid), "choice": "go", "who": "Avery",
        "back": "home"})
    assert st == 200, page
    assert prep["prep_id"] in page          # the chat command names the prep ID
    action, sent = pg.confirm(page)
    st, h, page = pg.post(action, sent)
    assert st == 303 and h["Location"] == "/?msg=gone", page
    rows = approvals_mod.local(w.ws, w.tools()).launch_approvals(w.study())
    assert [r.get("source") for r in rows] == ["ui"]
    st, _, page = pg.post(action, sent)
    assert st == 400 and "already handled" in page
    assert len(approvals_mod.local(w.ws, w.tools()).launch_approvals(w.study())) == 1
    assert _no_answer_files(w.ws)


def test_a_go_form_needs_who_and_a_known_back_and_ignores_a_typed_code(world, page_of):
    w = world
    iid = planned(w)["item_id"]
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    base = {"digest": data.item_digest(w.ws, iid), "choice": "go", "who": "Avery"}
    for bad, words in (({"who": ""}, "who made the choice is needed"),
                       ({"who": "agent"}, "name the person"),
                       ({"back": "https://elsewhere.example/"}, "back must be one of"),
                       ({"back": "/inbox"}, "back must be one of")):
        for step in ("preview", "do"):
            st, _, page = pg.post(f"/inbox/{iid}/answer",
                                  dict(base, token=pg.srv.token, step=step, **bad))
            assert st == 400 and words in page, (bad, step, page)
    assert inbox.status(w.ws, w.item(iid)) == "open"
    # A wrong code typed in the form is never read: the go is still good.
    st, _, page = pg.preview(f"/inbox/{iid}/answer", dict(base, code="000000000000"))
    assert st == 200, page
    action, sent = pg.confirm(page)
    assert "code" not in sent
    sent["code"] = ["000000000000"]
    st, h, page = pg.post(action, sent)
    assert st == 303 and h["Location"] == "/?msg=gone", page    # "inbox" is To do now
    assert _case(w)["plan"]["approved"]["source"] == "ui"
    assert _no_answer_files(w.ws)


# --------------------------------------------------------------------------- #
# Not worth it
# --------------------------------------------------------------------------- #


def _finding_with_items(gws):
    gws.tick(DAY)
    gws.case("oak-1")
    gws.case("oak-2")
    blind = gws.item("blind-spot", case_id="oak-1")
    go = gws.go_item("launch-approval", case_id="oak-1")
    answered = gws.item("hand-score", case_id="oak-1")
    gws.answer(answered)
    other = gws.item("blind-spot", case_id="oak-2")
    return blind, go, answered, other


def test_not_worth_it_ends_the_finding_and_its_open_items(gws, page_of):
    blind, go, answered, other = _finding_with_items(gws)
    ws = gws.root
    answers_before = gf.tree(inbox.answers_dir(ws))
    pg = page_of(ws)
    st, _, page = pg.preview("/finding/oak-1/not-worth-it", {
        "digest": data.case_digest(ws, "oak-1"), "reason": "the pool is retired soon",
        "who": WHO})
    assert st == 200, page
    assert "--end-items" in page and "nothing-to-do" in page
    assert store.LocalWorkQueue(ws).get("oak-1")["status"] == "open"     # only checked
    action, sent = pg.confirm(page)
    st, h, page = pg.post(action, sent)
    assert st == 303 and h["Location"] == pages.case_link("oak-1") + "?msg=not-worth-it"
    c = store.LocalWorkQueue(ws).get("oak-1")
    assert c["status"] == "closed"
    assert (c["closed"]["as"], c["closed"]["source"], c["closed"]["who"],
            c["closed"]["reason"]) == ("nothing-to-do", "ui", WHO, "the pool is retired soon")
    (ev,) = _case_events(ws, "oak-1", "closed")
    assert ev["source"] == "ui" and sorted(ev["detail"]["ended_items"]) == sorted([blind, go])
    handled = inbox.handled(ws)
    for iid in (blind, go):
        assert handled[iid]["by"] == "ascender case close (ui)"
        assert handled[iid]["result"] == f"not needed: {WHO} ended the finding as nothing to do"
    assert inbox.status(ws, inbox.find_item(ws, answered)) == "answered"   # left as it is
    assert inbox.status(ws, inbox.find_item(ws, other)) == "open"          # another finding's
    doc = guide.build_map(ws)
    assert not [d for d in doc["top"]["decisions"] + doc["top"]["questions"]
                if d["case_id"] == "oak-1"]
    assert blind not in guide.placed_items(doc) and go not in guide.placed_items(doc)
    assert gf.tree(inbox.answers_dir(ws)) == answers_before    # the page wrote nothing there


def test_not_worth_it_is_refused_while_a_test_runs(gws, page_of):
    gws.tick(DAY)
    gws.case("oak-1", stage="run", checkouts=[gf.checkout()],
             plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
             approvals=[gf.approval("plan"), gf.approval("launch", source="inbox")],
             launches=[gf.launch("running")])
    assert _find(guide.build_map(gws.root), "oak-1")["state"] == "running"
    before = gf.tree(gws.root)
    pg = page_of(gws.root)
    for step in ("preview", "do"):
        st, _, page = pg.post("/finding/oak-1/not-worth-it", {
            "token": pg.srv.token, "step": step, "digest": data.case_digest(gws.root, "oak-1"),
            "reason": "r", "who": WHO})
        assert st == 400 and "a test runs for this finding" in page, page
        assert "stop it, or wait" in page
    assert gf.tree(gws.root) == before


def test_case_close_end_items_is_refused_while_a_test_runs(gws, capsys):
    """The chat guide's "Not worth it" (`ascender case close ... --end-items`)
    is refused while a launch is in flight, as the page's is (step 5
    review). A plain close is as before."""
    assert edit.IN_FLIGHT == stages.IN_FLIGHT
    gws.tick(DAY)
    gws.case("oak-1", stage="run", checkouts=[gf.checkout()],
             plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
             approvals=[gf.approval("plan"), gf.approval("launch", source="inbox")],
             launches=[gf.launch("running")])
    before = gf.tree(gws.root)
    assert cli.main(["case", "close", "oak-1", "--as", "nothing-to-do", "--who", WHO,
                     "--reason", "r", "--end-items", "--workspace", str(gws.root)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("STOPPED: a test runs for this finding now") and "stop it, or wait" \
        in out, out
    assert gf.tree(gws.root) == before
    assert store.LocalWorkQueue(gws.root).get("oak-1")["status"] == "open"
    edit.close(gws.root, "oak-1", as_="nothing-to-do", reason="r", who=WHO, source="chat",
               environ={})
    assert store.LocalWorkQueue(gws.root).get("oak-1")["status"] == "closed"


def test_not_worth_it_is_refused_for_a_done_finding(gws):
    gws.case("oak-1", stage="action", action=gf.action("handoff"),
             verdict=gf.verdict("deployment-config"))
    assert _find(guide.build_map(gws.root), "oak-1")["group"] == "done"
    with pytest.raises(actions.ActionError, match="path already ended"):
        actions.run(gws.root, "not-worth-it", "oak-1", {
            "step": ["do"], "digest": [data.case_digest(gws.root, "oak-1")],
            "reason": ["r"], "who": [WHO]}, {})
    assert store.LocalWorkQueue(gws.root).get("oak-1")["status"] == "open"


def test_a_plain_close_ends_only_the_cards_that_can_never_work_now(gws):
    """Issue #37: a go or a question about the done finding's steps can
    never work, so even a plain close ends it. An answered card and
    another finding's card are left as they are."""
    blind, go, answered, other = _finding_with_items(gws)
    ws = gws.root
    edit.close(ws, "oak-1", as_="nothing-to-do", reason="r", who=WHO, source="chat",
               environ={})
    h = inbox.handled(ws)
    for iid in (blind, go):
        assert h[iid]["result"] == "not needed: finding oak-1 is done (nothing to do)"
    assert inbox.status(ws, inbox.find_item(ws, answered)) == "answered"
    assert inbox.status(ws, inbox.find_item(ws, other)) == "open"
    (ev,) = _case_events(ws, "oak-1", "closed")
    ended = ev["detail"].pop("ended_items")
    assert ev["detail"] == {"as": "nothing-to-do", "reason": "r"}
    assert sorted(ended) == sorted([blind, go])


def test_case_close_end_items_from_the_cli_does_what_the_page_does(gws, capsys):
    blind, go, answered, other = _finding_with_items(gws)
    ws = gws.root
    assert cli.main(["case", "close", "oak-1", "--as", "nothing-to-do", "--who", WHO,
                     "--reason", "r", "--end-items", "--workspace", str(ws)]) == 0
    assert "marked not needed" in capsys.readouterr().out
    c = store.LocalWorkQueue(ws).get("oak-1")
    assert (c["closed"]["as"], c["closed"]["source"]) == ("nothing-to-do", "chat")
    h = inbox.handled(ws)
    for iid in (blind, go):
        assert h[iid]["by"] == "ascender case close (chat)"
        assert h[iid]["result"] == f"not needed: {WHO} ended the finding as nothing to do"
    assert inbox.status(ws, inbox.find_item(ws, answered)) == "answered"
    assert inbox.status(ws, inbox.find_item(ws, other)) == "open"


# --------------------------------------------------------------------------- #
# Change the plan
# --------------------------------------------------------------------------- #


def test_change_the_plan_at_its_go_sends_it_back_with_the_note(world, page_of):
    w = world
    iid = planned(w)["item_id"]
    b = _button(w.ws, w.case_id, "change-plan")
    assert b is not None and b["item_id"] == iid
    pg = page_of(w.ws, environ=w.env, tools=w.tools())
    st, _, page = pg.preview(f"/finding/{w.case_id}/change-plan", {
        "digest": data.case_digest(w.ws, w.case_id), "note": "add a baseline arm",
        "who": "Avery"})
    assert st == 200, page
    assert "inbox answer" in page and "rework" in page
    action, sent = pg.confirm(page)
    st, h, page = pg.post(action, sent)
    assert st == 303 and h["Location"] == pages.case_link(w.case_id) + "?msg=plan-back", page
    assert inbox.status(w.ws, w.item(iid)) == "handled"
    (ans,) = _ws_events(w.ws, "inbox-answered")
    assert (ans["source"], ans["detail"]["choice"], ans["detail"]["note"]) == (
        "ui", "rework", "add a baseline arm")
    assert _case(w)["stage"] == "plan"
    (ev,) = _case_events(w.ws, w.case_id, "plan-reworked")
    assert (ev["source"], ev["who"], ev["detail"]["note"]) == ("ui", "Avery",
                                                               "add a baseline arm")
    assert not _case_events(w.ws, w.case_id, "go-used")
    assert _no_answer_files(w.ws)


def test_change_the_plan_at_the_run_go_is_the_plan_review(gws):
    gws.tick(DAY)
    gws.case("oak-1", stage="run", checkouts=[gf.checkout()],
             plan=gf.plan(2, approved=gf.approval("plan")), rung=2)
    conf = actions.run(gws.root, "change-plan", "oak-1", {
        "step": ["preview"], "digest": [data.case_digest(gws.root, "oak-1")],
        "note": ["fewer arms"], "who": [WHO]}, {})
    assert conf.argv[:6] == ["ascender", "case", "review", "oak-1", "--decision", "rework"]
    assert "--note" in conf.argv and "fewer arms" in conf.argv


def test_change_the_plan_is_refused_where_the_map_offers_it_not(gws):
    gws.tick(DAY)
    gws.case("oak-1", stage="run", checkouts=[gf.checkout()],
             plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
             approvals=[gf.approval("plan"), gf.approval("launch")])
    assert _button(gws.root, "oak-1", "change-plan") is None
    before = gf.tree(gws.root)
    for step in ("preview", "do"):
        with pytest.raises(actions.ActionError, match="is not offered"):
            actions.run(gws.root, "change-plan", "oak-1", {
                "step": [step], "digest": [data.case_digest(gws.root, "oak-1")],
                "note": ["n"], "who": [WHO]}, {})
    with pytest.raises(actions.ActionError, match="a note"):
        actions.run(gws.root, "change-plan", "oak-1", {
            "step": ["preview"], "digest": [data.case_digest(gws.root, "oak-1")],
            "who": [WHO]}, {})
    assert gf.tree(gws.root) == before


# --------------------------------------------------------------------------- #
# Do this now
# --------------------------------------------------------------------------- #


def _moving_on(gws):
    gws.tick(DAY)
    gws.case("oak-1", stage="run", checkouts=[gf.checkout()],
             plan=gf.plan(1, estimate="none", approved=gf.approval("plan")), rung=1)
    gws.rule_on()     # a rung 1 study moves on by itself only under the rule
    b = _button(gws.root, "oak-1", "do-now")
    assert b is not None and b["step"] in guide_requests.REQUEST_STEPS
    return b["step"]


def test_do_now_queues_exactly_one_step_and_writes_nothing_else(gws, page_of):
    what = _moving_on(gws)
    ws = gws.root
    before = gf.tree(ws)
    pg = page_of(ws)
    st, _, page = pg.preview("/finding/oak-1/do-now", {
        "digest": data.case_digest(ws, "oak-1"), "what": what})
    assert st == 200, page
    assert "grants" in page and "move-on requests" in page
    # Its command only lists the queue, so the page never calls it the same
    # thing from a terminal (step 4 review).
    assert "The same thing from a terminal" not in page
    assert html.escape(actions.LIST_THE_QUEUE, quote=True) in page
    assert gf.tree(ws) == before                         # the preview wrote nothing
    action, sent = pg.confirm(page)
    assert set(sent) == {"token", "step", "digest", "what"}
    st, h, page = pg.post(action, sent)
    assert st == 303 and h["Location"] == pages.case_link("oak-1") + "?msg=queued", page
    after = gf.tree(ws)
    assert {k: after[k] for k in before} == before        # nothing changed
    new = sorted(set(after) - set(before))
    files_ = [k for k in new if not k.endswith("/")]
    assert len(files_) == 1 and files_[0].startswith("guide/requests/")
    assert set(new) - set(files_) <= {"guide/", "guide/requests/"}
    raw = (ws / files_[0]).read_bytes()
    doc = json.loads(raw)
    assert sorted(doc) == ["asked_at", "schema", "steps"]
    assert doc["steps"] == [{"case_id": "oak-1", "step": what}]
    assert all(sorted(s) == ["case_id", "step"] for s in doc["steps"])
    assert guide_requests.parse_request(raw)["steps"] == [{"case_id": "oak-1", "step": what}]
    # The map shows it asked, and offers it no more.
    f = _find(guide.build_map(ws), "oak-1")
    assert [r["step"] for r in f["requested"]] == [what]
    assert not [b for b in f["buttons"] if b["do"] == "do-now"]
    assert _no_answer_files(ws)


@pytest.mark.parametrize("what", ["plan", "verdict", "seen", "anything", ""])
def test_do_now_takes_only_the_maps_step(gws, what):
    right = _moving_on(gws)
    assert what != right
    before = gf.tree(gws.root)
    for step in ("preview", "do"):
        with pytest.raises(actions.ActionError):
            actions.run(gws.root, "do-now", "oak-1", {
                "step": [step], "digest": [data.case_digest(gws.root, "oak-1")],
                "what": [what]}, {})
    assert gf.tree(gws.root) == before


def test_do_now_is_refused_where_the_map_offers_none(gws):
    gws.tick(DAY)
    gws.case("oak-1")
    gws.go_item("launch-approval", case_id="oak-1")     # it waits on you, not moving on
    assert _button(gws.root, "oak-1", "do-now") is None
    with pytest.raises(actions.ActionError, match="not a step this finding can be asked"):
        actions.run(gws.root, "do-now", "oak-1", {
            "step": ["do"], "digest": [data.case_digest(gws.root, "oak-1")],
            "what": ["run"]}, {})
    assert not guide_requests.requests_dir(gws.root).exists()


# --------------------------------------------------------------------------- #
# The same safety as today, for each /finding/ action
# --------------------------------------------------------------------------- #


def _forms(ws, what):
    d = data.case_digest(ws, "oak-1")
    return {"not-worth-it": {"digest": d, "reason": "r", "who": WHO},
            "change-plan": {"digest": d, "note": "n", "who": WHO},
            "do-now": {"digest": d, "what": what},
            "reject-fact": {"digest": d, "note": "n", "who": WHO},
            "reject-work-item": {"digest": d, "note": "n", "who": WHO},
            "reopen-finding": {"digest": d, "reason": "r", "who": WHO}}


@pytest.mark.parametrize("name", actions.FINDING_ACTIONS)
def test_each_finding_action_keeps_the_token_origin_and_host_checks(gws, page_of, name):
    what = _moving_on(gws)
    ws = gws.root
    before = gf.tree(ws)
    pg = page_of(ws)
    path = f"/finding/oak-1/{name}"
    body = dict(_forms(ws, what)[name], token=pg.srv.token, step="do")
    assert pg.post(path, body, cookie=False)[0] == 403
    assert pg.post(path, {k: v for k, v in body.items() if k != "token"})[0] == 403
    assert pg.post(path, dict(body, token="wrong"))[0] == 403
    assert pg.post(path, body, origin=False)[0] == 403
    assert pg.post(path, body, origin_value="http://elsewhere.example")[0] == 403
    assert pg.post(path, body, host="elsewhere.example")[0] == 403
    assert pg.req("GET", path)[0] == 405
    assert gf.tree(ws) == before


@pytest.mark.parametrize("name", actions.FINDING_ACTIONS)
def test_unattended_refuses_each_finding_action_and_writes_nothing(gws, page_of, name):
    what = _moving_on(gws)
    ws = gws.root
    before = gf.tree(ws)
    pg = page_of(ws, environ={unattended.ENV: "1"})
    for step in ("preview", "do"):
        st, _, page = pg.post(f"/finding/oak-1/{name}",
                              dict(_forms(ws, what)[name], token=pg.srv.token, step=step))
        assert st == 403 and "unattended" in page, page
    assert gf.tree(ws) == before


@pytest.mark.parametrize("name", actions.FINDING_ACTIONS)
def test_each_finding_action_refuses_a_changed_finding(gws, name):
    what = _moving_on(gws)
    before = gf.tree(gws.root)
    form = dict(_forms(gws.root, what)[name], digest="0" * 64, step="do")
    with pytest.raises(actions.Stale):
        actions.run(gws.root, name, "oak-1", {k: [v] for k, v in form.items()}, {})
    assert gf.tree(gws.root) == before
