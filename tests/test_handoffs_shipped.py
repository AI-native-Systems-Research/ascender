"""Marking several hand-offs as shipped from the Findings page (issue #110):
tick them, give one day and one name, check, then one Confirm. Each is the
same answer as one at a time (apply.answer, choice "shipped", source ui).
Everything is checked before anything is written; a failure part way says
which were recorded and which were not. Made-up workspaces only.

Each test starts its own server, in a thread, and stops only that server,
through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

import html
import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import inbox, ledger, unattended
from ascender.cases import action as action_mod, store
from ascender.seams import actions as seams_actions
from ascender.ui import actions, data, pages
from test_case_ui import Running
from test_findings_handoffs import TITLE, handoff_case, made

DAY = "2026-11-28"


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def ws(tmp_path):
    return made(tmp_path / "ws")


@pytest.fixture
def ui(ws):
    r = Running(ws.root)
    yield r
    r.stop()


def handoff_ids(ws) -> dict[str, str]:
    """case ID -> its open hand-off item ID."""
    return {str(it["case_id"]): str(it["item_id"]) for it in inbox.items(ws.root)
            if it.get("kind") == "handoff" and inbox.status(ws.root, it) == "open"}


def tick(ws, *cids) -> list[str]:
    ids = handoff_ids(ws)
    return [pages.ship_value(ids[c], data.item_digest(ws.root, ids[c])) for c in cids]


def form(ws, *cids, day=DAY, who="Avery"):
    out = {"item": tick(ws, *cids)}
    if day is not None:
        out["day"] = day
    if who is not None:
        out["who"] = who
    return out


def post(ui, body, step="preview"):
    return ui.post(pages.SHIP_ACTION, dict(body, token=ui.srv.token, step=step))


# --------------------------------------------------------------------------- #
# The page
# --------------------------------------------------------------------------- #


def test_the_page_and_the_server_name_the_same_path():
    assert pages.SHIP_ACTION == actions.HANDOFFS_PATH == "/handoffs/shipped"


def test_each_hand_off_has_a_tick_with_its_item_and_digest(ui, ws):
    _, _, page = ui.get("/?list=handoffs")
    form_html = page.split(f'<form method="post" action="{pages.SHIP_ACTION}"', 1)[1]
    form_html = form_html.split("</form>", 1)[0]
    values = [html.unescape(v) for v in
              re.findall(r'<input type="checkbox" class="ship-tick" name="item" value="([^"]+)"',
                         form_html)]
    want = tick(ws, *handoff_ids(ws))
    assert sorted(values) == sorted(want) and len(values) == 6
    assert '<input type="date" name="day" required>' in form_html
    assert 'name="who" class="who" required' in form_html
    assert '<input type="hidden" name="step" value="preview">' in form_html
    assert "Tick any that have shipped." in page


def test_the_hand_offs_list_has_the_ship_form_only(ui):
    _, _, page = ui.get("/?list=handoffs")
    body = page.split("</header>", 1)[1]
    assert re.findall(r'<form method="post" action="([^"]+)"', body) == [pages.SHIP_ACTION]


def test_a_get_is_refused_and_a_post_needs_the_token(ui, ws):
    st, _, _ = ui.get(pages.SHIP_ACTION)
    assert st == 405
    before = gf.tree(ws.root)
    st, _, _ = ui.post(pages.SHIP_ACTION, dict(form(ws, "oak-err"), step="do"))
    assert st == 403
    assert gf.tree(ws.root) == before


# --------------------------------------------------------------------------- #
# The check step
# --------------------------------------------------------------------------- #


def test_the_check_step_lists_each_finding_and_its_command_and_writes_nothing(ui, ws):
    before = gf.tree(ws.root)
    st, _, page = post(ui, form(ws, "oak-err", "oak-tpot"))
    assert st == 200, page
    assert "Mark 2 hand-offs as shipped?" in page
    ids = handoff_ids(ws)
    for cid in ("oak-err", "oak-tpot"):
        assert pages.e(ids[cid]) in page
        assert pages.e(f"ascender inbox answer {ids[cid]} --choice shipped --value {DAY} "
                       "--who Avery") in page
    assert "Made-up finding oak-err" in page and pages.e(TITLE) in page
    assert "<script>" not in page.split("</header>", 1)[1]
    # Confirm sends every tick again, with the day and the name.
    hidden = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page)
    assert sorted(html.unescape(v) for k, v in hidden if k == "item") == \
        sorted(tick(ws, "oak-err", "oak-tpot"))
    assert ("day", DAY) in hidden and ("who", "Avery") in hidden and ("step", "do") in hidden
    assert gf.tree(ws.root) == before


def test_one_tick_says_this_hand_off(ui, ws):
    st, _, page = post(ui, form(ws, "elm-slow"))
    assert st == 200 and "Mark 1 hand-off as shipped?" in page
    assert "This hand-off shipped on 2026-11-28, by Avery." in page


# --------------------------------------------------------------------------- #
# Confirm
# --------------------------------------------------------------------------- #


def test_confirm_records_each_as_one_answer_would(ui, ws):
    ids = handoff_ids(ws)
    st, head, _ = ui.act(pages.SHIP_ACTION, form(ws, "oak-err", "oak-router", "elm-slow"))
    assert st == 303 and head["Location"] == "/?list=handoffs&msg=shipped"
    q = store.LocalWorkQueue(ws.root)
    due = (date.fromisoformat(DAY) + timedelta(days=action_mod.FOLLOW_UP_DAYS)).isoformat()
    handled = inbox.handled(ws.root)
    for cid in ("oak-err", "oak-router", "elm-slow"):
        case = q.get(cid)
        assert case["stage"] == "follow-up"
        assert case["action"]["shipped"]["day"] == DAY
        assert case["action"]["shipped"]["who"] == "Avery"
        assert case["action"]["shipped"]["source"] == "ui"
        assert any(d.get("kind") == "follow-up" and d.get("on") == due for d in case["due"])
        assert ids[cid] in handled
    evs = [json.loads(x) for x in
           ledger.workspace_events(ws.root).read_text(encoding="utf-8").splitlines()]
    answered = [e for e in evs if e["kind"] == "inbox-answered"]
    assert sorted(e["detail"]["item_id"] for e in answered) == \
        sorted(ids[c] for c in ("oak-err", "oak-router", "elm-slow"))
    assert all(e["source"] == "ui" and e["who"] == "Avery" and e["detail"]["value"] == DAY
               and e["detail"]["choice"] == "shipped" for e in answered)
    # The others are untouched.
    assert q.get("oak-ttft")["stage"] == "action"
    _, _, page = ui.get("/?list=handoffs&msg=shipped")
    assert pages.e(actions.DONE["shipped"]) in page
    assert "3 hand-offs are ready for the operators" in page      # 6 less the 3 shipped


@pytest.mark.parametrize("bad,words", [
    ({"item": []}, "tick at least one hand-off"),
    ({"day": "2026-02-30"}, "not a day"),
    ({"day": "28/11/2026"}, "YYYY-MM-DD"),
    ({"day": None}, "the day it shipped is needed"),
    ({"who": None}, "who made the choice is needed"),
    ({"who": "agent"}, "name the person"),
    ({"item": ["not-a-tick"]}, "is not a hand-off from the page"),
])
def test_a_bad_form_is_refused_and_writes_nothing(ui, ws, bad, words):
    before = gf.tree(ws.root)
    body = dict(form(ws, "oak-err", "oak-ttft"), **bad)
    body = {k: v for k, v in body.items() if v is not None}
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and pages.e(words) in page, page
    assert gf.tree(ws.root) == before


def test_a_changed_item_refuses_the_whole_request(ui, ws):
    body = form(ws, "oak-err", "oak-ttft")
    p = inbox.inbox_dir(ws.root) / f"{handoff_ids(ws)['oak-ttft']}.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 409 and "nothing was recorded" in page and "This changed" in page
    assert gf.tree(ws.root) == before


def test_an_item_changed_between_check_and_confirm_is_refused(ui, ws):
    st, _, page = post(ui, form(ws, "oak-err", "oak-ttft"))
    assert st == 200
    sent: dict[str, list[str]] = {}
    for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">',
                           page.split('class="confirm-btn"', 1)[0].rsplit("<form", 1)[1]):
        sent.setdefault(k, []).append(html.unescape(v))
    p = inbox.inbox_dir(ws.root) / f"{handoff_ids(ws)['oak-err']}.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    before = gf.tree(ws.root)
    st, _, page = ui.post(pages.SHIP_ACTION, sent)
    assert st == 409
    assert gf.tree(ws.root) == before


def test_an_item_that_is_not_an_open_hand_off_is_refused(ui, ws):
    stale = next(it for it in inbox.items(ws.root) if it["kind"] == "staleness")
    sid = str(stale["item_id"])
    before = gf.tree(ws.root)
    body = form(ws, "oak-err")
    body["item"] = body["item"] + [pages.ship_value(sid, data.item_digest(ws.root, sid))]
    st, _, page = post(ui, body)
    assert st == 400 and pages.e(f"{sid}: not a hand-off") in page
    assert "Nothing was recorded." in page
    assert gf.tree(ws.root) == before


def test_an_answered_item_or_a_shipped_finding_is_refused(ui, ws):
    ids = handoff_ids(ws)
    body = form(ws, "oak-err", "oak-ttft", "oak-tpot")
    ws.answer(ids["oak-err"], choice="shipped")          # an answer file waits
    case = ws.q.get("oak-ttft")
    case["action"]["shipped"] = {"day": "2026-11-26", "who": "Avery"}
    ws.save(case)
    before = gf.tree(ws.root)
    st, _, page = post(ui, body)
    assert st == 400
    assert pages.e(f"{ids['oak-err']}: already answered") in page
    assert pages.e(f"{ids['oak-ttft']}: its finding oak-ttft is done") in page
    assert gf.tree(ws.root) == before


def test_a_tick_sent_twice_is_refused(ui, ws):
    body = form(ws, "oak-err")
    body["item"] = body["item"] * 2
    st, _, page = post(ui, body)
    assert st == 400 and "ticked twice" in page


def test_the_unattended_flag_refuses_it_and_writes_nothing(ws):
    before = gf.tree(ws.root)
    r = Running(ws.root, environ={unattended.ENV: "1"})
    try:
        for step in ("preview", "do"):
            st, _, page = r.post(pages.SHIP_ACTION,
                                 dict(form(ws, "oak-err"), token=r.srv.token, step=step))
            assert st == 403 and "unattended" in page
    finally:
        r.stop()
    assert gf.tree(ws.root) == before


def test_a_failure_part_way_says_what_was_recorded_and_what_was_not(ui, ws, monkeypatch):
    from ascender.cases import apply as apply_mod
    real = apply_mod.answer
    ids = handoff_ids(ws)
    calls = []

    def flaky(w, iid, **kw):
        calls.append(iid)
        if iid == ids["oak-tpot"]:
            raise store.CaseError("the disk is full (made up)")
        return real(w, iid, **kw)
    monkeypatch.setattr(apply_mod, "answer", flaky)
    st, _, page = ui.act(pages.SHIP_ACTION, form(ws, "oak-err", "oak-tpot", "elm-slow"))
    assert st == 400, page
    text = html.unescape(page)
    assert "Stopped part way." in text
    assert f"Recorded as shipped on {DAY}: Made-up finding oak-err ({ids['oak-err']})" in text
    assert f"Not recorded: {TITLE} ({ids['oak-tpot']}), because the disk is full (made up)" \
        in text
    assert f"Not tried: Made-up finding elm-slow ({ids['elm-slow']})" in text
    assert calls == [ids["oak-err"], ids["oak-tpot"]]
    q = store.LocalWorkQueue(ws.root)
    assert q.get("oak-err")["stage"] == "follow-up"
    assert q.get("oak-tpot")["stage"] == "action" and q.get("elm-slow")["stage"] == "action"


def test_a_failure_on_the_first_one_is_the_error_as_it_is(ui, ws, monkeypatch):
    from ascender.cases import apply as apply_mod

    def fails(w, iid, **kw):
        raise store.CaseError("made-up failure")
    monkeypatch.setattr(apply_mod, "answer", fails)
    before = gf.tree(ws.root)
    st, _, page = ui.act(pages.SHIP_ACTION, form(ws, "oak-err", "elm-slow"))
    assert st == 400 and "made-up failure" in page and "Stopped part way" not in page
    assert gf.tree(ws.root) == before


def test_a_hand_off_not_passed_on_can_be_marked_shipped_too(tmp_path):
    ws = gf.Workspace(tmp_path / "ws")
    handoff_case(ws, "oak-new")
    r = Running(ws.root)
    try:
        st, _, _ = r.act(pages.SHIP_ACTION, form(ws, "oak-new"))
    finally:
        r.stop()
    assert st == 303
    assert store.LocalWorkQueue(ws.root).get("oak-new")["stage"] == "follow-up"


@pytest.mark.parametrize("change", [
    {"status": "closed"}, {"stage": "follow-up"}, {"stage": "verdict"},
])
def test_a_finding_that_is_done_or_moved_on_is_refused(ui, ws, change):
    body = form(ws, "oak-tpot", "oak-err")
    ws.update("oak-err", **change)
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "its finding oak-err is done" in page, page
    assert gf.tree(ws.root) == before


def test_a_finding_whose_work_item_is_not_a_hand_off_is_refused(ui, ws):
    body = form(ws, "oak-tpot", "oak-err")
    ws.update("oak-err", action=gf.action("issue"))
    before = gf.tree(ws.root)
    st, _, page = post(ui, body, "do")
    assert st == 400 and "its finding oak-err is done" in page
    assert gf.tree(ws.root) == before


@pytest.mark.parametrize("waiting", [store.PAUSED_STALE, store.WAITING[0]])
def test_a_paused_finding_is_refused_before_anything_is_written(ui, ws, waiting):
    """A finding paused by a change, or waiting on rung 3, is refused at the
    check, not half way through Confirm."""
    body = form(ws, "oak-err", "elm-slow")
    ws.update("elm-slow", waiting=waiting)
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, _, page = post(ui, body, step)
        assert st == 400 and "Nothing was recorded." in page, page
    assert gf.tree(ws.root) == before


def test_two_items_of_one_finding_are_refused(ui, ws):
    second, _ = inbox.write_item(
        ws.root, day=gf.DAY, kind="handoff", key=["oak-err", "shipped?"],
        title="Has the change shipped?", body="Made up for a test.",
        choices=seams_actions.SHIPPED_CHOICES, cluster_id=gf.CLUSTER_ID, pool_id="oak",
        case_id="oak-err", at=f"{gf.DAY}T07:00:00Z")
    sid = second.stem
    body = {"item": [pages.ship_value(i, data.item_digest(ws.root, i))
                     for i in (handoff_ids_all(ws)["oak-err"])], "day": DAY, "who": "Avery"}
    assert sid in " ".join(body["item"]) and len(body["item"]) == 2
    before = gf.tree(ws.root)
    st, _, page = post(ui, body, "do")
    assert st == 400 and "its finding oak-err is ticked twice" in page
    assert gf.tree(ws.root) == before


def handoff_ids_all(ws) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for it in inbox.items(ws.root):
        if it.get("kind") == "handoff" and inbox.status(ws.root, it) == "open":
            out.setdefault(str(it["case_id"]), []).append(str(it["item_id"]))
    return out


def test_an_item_that_cant_take_shipped_or_has_no_finding_is_refused(ui, ws):
    odd = ws.item("handoff", case_id="oak-ttft", key=["odd", "oak-ttft"])   # yes/no only
    lost, _ = inbox.write_item(
        ws.root, day=gf.DAY, kind="handoff", key=["lost"], title="Lost", body="Made up.",
        choices=seams_actions.HANDOFF_CHOICES, cluster_id=gf.CLUSTER_ID, pool_id="oak",
        case_id="oak-gone", at=f"{gf.DAY}T06:00:00Z")
    body = {"item": [pages.ship_value(i, data.item_digest(ws.root, i))
                     for i in (odd, lost.stem)] + ["2026-11-25-handoff-nothere:ab"],
            "day": DAY, "who": "Avery"}
    before = gf.tree(ws.root)
    st, _, page = post(ui, body)
    assert st == 400
    assert pages.e(f"{odd}: it can't take \"shipped\"") in page
    assert pages.e(f"{lost.stem}: it belongs to no finding") in page
    assert "2026-11-25-handoff-nothere: no such inbox item" in page
    assert gf.tree(ws.root) == before


def test_too_many_ticks_are_refused(ui, ws):
    body = {"item": [f"made-up-{i}:ab" for i in range(actions.MAX_TICKS + 1)], "day": DAY,
            "who": "Avery"}
    st, _, page = post(ui, body)
    assert st == 400 and f"at most {actions.MAX_TICKS} hand-offs at once" in page


@pytest.mark.parametrize("who", ["<your name>", "Avery\nLee"])
def test_a_name_apply_would_refuse_is_refused_first(ui, ws, who):
    before = gf.tree(ws.root)
    st, _, page = post(ui, form(ws, "oak-err", who=who), "do")
    assert st == 400 and "the person" in page
    assert gf.tree(ws.root) == before


def test_a_two_word_name_is_quoted_in_the_commands_and_escaped(ui, ws):
    st, _, page = post(ui, form(ws, "oak-err", who="Avery <Lee>"))
    assert st == 200
    assert pages.e("--who 'Avery <Lee>'") in page and "Avery <Lee>" not in page


def test_a_half_written_answer_is_reported_as_it_is(ui, ws, monkeypatch):
    """apply.answer records the finding first, then its event: a failure in
    between is said, never reported as "not recorded"."""
    from ascender import ledger as ledger_mod
    ids = handoff_ids(ws)
    real = ledger_mod.append

    def fails_on_tpot(path, evs, *a, **kw):
        evs = list(evs)
        if any(e.get("kind") == "inbox-answered" and e["detail"].get("item_id")
               == ids["oak-tpot"] for e in evs):
            raise OSError("the disk is full (made up)")
        return real(path, evs, *a, **kw)
    monkeypatch.setattr(ledger_mod, "append", fails_on_tpot)
    st, _, page = ui.act(pages.SHIP_ACTION, form(ws, "oak-tpot", "elm-slow"))
    text = html.unescape(page)
    assert st == 400, page
    assert f"Recorded as shipped on {DAY}: none." in text
    assert (f"{TITLE} ({ids['oak-tpot']}): its finding is marked shipped, but its inbox "
            "item was not closed, because the disk is full (made up)") in text
    assert f"Not tried: Made-up finding elm-slow ({ids['elm-slow']})" in text


def test_the_page_script_keeps_ticks_and_counts_them():
    """No JS tests here: hold the two lines that keep ticks from a reload."""
    text = (Path(pages.__file__).parent / "static" / "ui.js").read_text(encoding="utf-8")
    assert 'document.querySelector("input.ship-tick:checked")' in text
    assert 'n + " ticked"' in text
