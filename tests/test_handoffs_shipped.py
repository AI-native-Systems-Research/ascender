"""Marking several hand-offs as shipped from the page's Hand-offs (issue #110):
tick them, give one day and one name, check, then one Confirm. Each is the
same answer as one at a time (apply.answer, choice "shipped", source ui).
Everything is checked before anything is written; a failure part way says
which were recorded and which were not. Made-up workspaces only.

Each test starts its own server, in a thread, and stops only that server,
through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

import guide_fakes as gf
from ascender import inbox, ledger, unattended
from ascender.cases import action as action_mod, store
from ascender.seams import actions as seams_actions
from ascender.ui import actions, api, data, links
from ui_fakes import Running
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
    return [links.ship_value(ids[c], data.item_digest(ws.root, ids[c])) for c in cids]


def form(ws, *cids, day=DAY, who="Avery"):
    out = {"item": tick(ws, *cids)}
    if day is not None:
        out["day"] = day
    if who is not None:
        out["who"] = who
    return out


SHIP = Running.action_path(actions.HANDOFFS_SHIPPED)


def post(ui, body, step="preview"):
    """(status, JSON) of one step, as the window sends it."""
    return ui.post(SHIP, dict(body, step=step))


def error(res) -> str:
    return res["error"]


# --------------------------------------------------------------------------- #
# The page
# --------------------------------------------------------------------------- #


def test_the_page_and_the_server_name_the_same_action():
    assert links.SHIP_ACTION == actions.HANDOFFS_PATH == "/handoffs/shipped"
    assert api.route(links.SHIP_ACTION) == (actions.HANDOFFS_SHIPPED, None)


def test_each_hand_off_card_has_its_item_and_digest_for_a_tick(ui, ws):
    cards = ui.cards("handoffs")
    got = [links.ship_value(c["item_id"], c["digest"]) for c in cards]
    assert sorted(got) == sorted(tick(ws, *handoff_ids(ws))) and len(got) == 6


def test_a_get_is_refused_and_a_post_needs_the_token(ui, ws):
    st, _ = ui.get(SHIP)
    assert st == 405
    before = gf.tree(ws.root)
    st, _ = ui.post(SHIP, dict(form(ws, "oak-err"), step="do"), token=False)
    assert st == 403
    assert gf.tree(ws.root) == before


# --------------------------------------------------------------------------- #
# The check step
# --------------------------------------------------------------------------- #


def test_the_check_step_lists_each_finding_and_its_command_and_writes_nothing(ui, ws):
    before = gf.tree(ws.root)
    st, res = post(ui, form(ws, "oak-err", "oak-tpot"))
    assert st == 200, res
    c = res["confirm"]
    assert c["title"] == "Mark 2 hand-offs as shipped?"
    text = "\n".join(c["details"])
    ids = handoff_ids(ws)
    for cid in ("oak-err", "oak-tpot"):
        assert ids[cid] in text
        assert (f"ascender inbox answer {ids[cid]} --choice shipped --value {DAY} "
                "--who Avery") in text
    assert "Made-up finding oak-err" in text and TITLE in text      # data, as it is
    # Confirm sends every tick again, with the day and the name.
    assert sorted(c["fields"]["item"]) == sorted(tick(ws, "oak-err", "oak-tpot"))
    assert (c["fields"]["day"], c["fields"]["who"], c["fields"]["step"]) == (DAY, "Avery", "do")
    assert c["action"] == {"name": actions.HANDOFFS_SHIPPED, "id": None}
    assert gf.tree(ws.root) == before


def test_one_tick_says_this_hand_off(ui, ws):
    st, res = post(ui, form(ws, "elm-slow"))
    assert st == 200 and res["confirm"]["title"] == "Mark 1 hand-off as shipped?"
    assert "This hand-off shipped on 2026-11-28, by Avery." in res["confirm"]["summary"]


# --------------------------------------------------------------------------- #
# Confirm
# --------------------------------------------------------------------------- #


def test_confirm_records_each_as_one_answer_would(ui, ws):
    ids = handoff_ids(ws)
    st, res = ui.act(links.SHIP_ACTION, form(ws, "oak-err", "oak-router", "elm-slow"))
    assert st == 200, res
    assert res["done"]["key"] == "shipped" and res["done"]["msg"] == actions.DONE["shipped"]
    assert res["done"]["open"] == {"type": "list", "list": "handoffs"}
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
    assert len(ui.cards("handoffs")) == 3          # 6 less the 3 shipped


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
        st, res = post(ui, body, step)
        assert st == 400 and words in error(res), res
    assert gf.tree(ws.root) == before


def test_a_changed_item_refuses_the_whole_request(ui, ws):
    body = form(ws, "oak-err", "oak-ttft")
    p = inbox.inbox_dir(ws.root) / f"{handoff_ids(ws)['oak-ttft']}.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, res = post(ui, body, step)
        assert st == 409 and res["kind"] == "stale" and "nothing was recorded" in error(res)
    assert gf.tree(ws.root) == before


def test_an_item_changed_between_check_and_confirm_is_refused(ui, ws):
    c = ui.confirm(links.SHIP_ACTION, form(ws, "oak-err", "oak-ttft"))
    p = inbox.inbox_dir(ws.root) / f"{handoff_ids(ws)['oak-err']}.md"
    p.write_text(p.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    before = gf.tree(ws.root)
    st, res = ui.do(c)
    assert st == 409 and res["kind"] == "stale"
    assert gf.tree(ws.root) == before


def test_an_item_that_is_not_an_open_hand_off_is_refused(ui, ws):
    stale = next(it for it in inbox.items(ws.root) if it["kind"] == "staleness")
    sid = str(stale["item_id"])
    before = gf.tree(ws.root)
    body = form(ws, "oak-err")
    body["item"] = body["item"] + [links.ship_value(sid, data.item_digest(ws.root, sid))]
    st, res = post(ui, body)
    assert st == 400 and f"{sid}: not a hand-off" in error(res)
    assert "Nothing was recorded." in error(res)
    assert gf.tree(ws.root) == before


def test_an_answered_item_or_a_shipped_finding_is_refused(ui, ws):
    ids = handoff_ids(ws)
    body = form(ws, "oak-err", "oak-ttft", "oak-tpot")
    ws.answer(ids["oak-err"], choice="shipped")          # an answer file waits
    case = ws.q.get("oak-ttft")
    case["action"]["shipped"] = {"day": "2026-11-26", "who": "Avery"}
    ws.save(case)
    before = gf.tree(ws.root)
    st, res = post(ui, body)
    assert st == 400
    assert f"{ids['oak-err']}: already answered" in error(res)
    assert f"{ids['oak-ttft']}: its finding oak-ttft is done" in error(res)
    assert gf.tree(ws.root) == before


def test_a_tick_sent_twice_is_refused(ui, ws):
    body = form(ws, "oak-err")
    body["item"] = body["item"] * 2
    st, res = post(ui, body)
    assert st == 400 and "ticked twice" in error(res)


def test_the_unattended_flag_refuses_it_and_writes_nothing(ws):
    before = gf.tree(ws.root)
    r = Running(ws.root, environ={unattended.ENV: "1"})
    try:
        for step in ("preview", "do"):
            st, res = post(r, form(ws, "oak-err"), step)
            assert st == 403 and res["kind"] == "unattended" and "unattended" in error(res)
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
    c = ui.confirm(links.SHIP_ACTION, form(ws, "oak-err", "oak-tpot", "elm-slow"))
    st, res = ui.do(c)
    assert st == 400, res
    text = error(res)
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
    c = ui.confirm(links.SHIP_ACTION, form(ws, "oak-err", "elm-slow"))
    st, res = ui.do(c)
    assert st == 400 and "made-up failure" in error(res) and "Stopped part way" not in error(res)
    assert gf.tree(ws.root) == before


def test_a_hand_off_not_passed_on_can_be_marked_shipped_too(tmp_path):
    ws = gf.Workspace(tmp_path / "ws")
    handoff_case(ws, "oak-new")
    r = Running(ws.root)
    try:
        st, res = r.act(links.SHIP_ACTION, form(ws, "oak-new"))
    finally:
        r.stop()
    assert st == 200 and res["done"]["key"] == "shipped"
    assert store.LocalWorkQueue(ws.root).get("oak-new")["stage"] == "follow-up"


@pytest.mark.parametrize("change", [
    {"status": "closed"}, {"stage": "follow-up"}, {"stage": "verdict"},
])
def test_a_finding_that_is_done_or_moved_on_is_refused(ui, ws, change):
    body = form(ws, "oak-tpot", "oak-err")
    ws.update("oak-err", **change)
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, res = post(ui, body, step)
        assert st == 400 and "its finding oak-err is done" in error(res), res
    assert gf.tree(ws.root) == before


def test_a_finding_whose_work_item_is_not_a_hand_off_is_refused(ui, ws):
    body = form(ws, "oak-tpot", "oak-err")
    ws.update("oak-err", action=gf.action("issue"))
    before = gf.tree(ws.root)
    st, res = post(ui, body, "do")
    assert st == 400 and "its finding oak-err is done" in error(res)
    assert gf.tree(ws.root) == before


@pytest.mark.parametrize("waiting", [store.PAUSED_STALE, store.WAITING[0]])
def test_a_paused_finding_is_refused_before_anything_is_written(ui, ws, waiting):
    """A finding paused by a change, or waiting on rung 3, is refused at the
    check, not half way through Confirm."""
    body = form(ws, "oak-err", "elm-slow")
    ws.update("elm-slow", waiting=waiting)
    before = gf.tree(ws.root)
    for step in ("preview", "do"):
        st, res = post(ui, body, step)
        assert st == 400 and "Nothing was recorded." in error(res), res
    assert gf.tree(ws.root) == before


def test_two_items_of_one_finding_are_refused(ui, ws):
    second, _ = inbox.write_item(
        ws.root, day=gf.DAY, kind="handoff", key=["oak-err", "shipped?"],
        title="Has the change shipped?", body="Made up for a test.",
        choices=seams_actions.SHIPPED_CHOICES, cluster_id=gf.CLUSTER_ID, pool_id="oak",
        case_id="oak-err", at=f"{gf.DAY}T07:00:00Z")
    sid = second.stem
    body = {"item": [links.ship_value(i, data.item_digest(ws.root, i))
                     for i in (handoff_ids_all(ws)["oak-err"])], "day": DAY, "who": "Avery"}
    assert sid in " ".join(body["item"]) and len(body["item"]) == 2
    before = gf.tree(ws.root)
    st, res = post(ui, body, "do")
    assert st == 400 and "its finding oak-err is ticked twice" in error(res)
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
    body = {"item": [links.ship_value(i, data.item_digest(ws.root, i))
                     for i in (odd, lost.stem)] + ["2026-11-25-handoff-nothere:ab"],
            "day": DAY, "who": "Avery"}
    before = gf.tree(ws.root)
    st, res = post(ui, body)
    assert st == 400
    assert f"{odd}: it can't take \"shipped\"" in error(res)
    assert f"{lost.stem}: it belongs to no finding" in error(res)
    assert "2026-11-25-handoff-nothere: no such inbox item" in error(res)
    assert gf.tree(ws.root) == before


def test_too_many_ticks_are_refused(ui, ws):
    """The server refuses more values than MAX_TICKS before the action
    reads them (api.to_form); the action's own limit holds too."""
    body = {"item": [f"made-up-{i}:ab" for i in range(actions.MAX_TICKS + 1)], "day": DAY,
            "who": "Avery"}
    before = gf.tree(ws.root)
    st, res = post(ui, body)
    assert st == 400 and "too many values for item" in error(res)
    assert gf.tree(ws.root) == before
    with pytest.raises(actions.ActionError, match=f"at most {actions.MAX_TICKS} hand-offs"):
        actions._ticks({"item": body["item"]})


@pytest.mark.parametrize("who", ["<your name>", "Avery\nLee"])
def test_a_name_apply_would_refuse_is_refused_first(ui, ws, who):
    before = gf.tree(ws.root)
    st, res = post(ui, form(ws, "oak-err", who=who), "do")
    assert st == 400 and "the person" in error(res)
    assert gf.tree(ws.root) == before


def test_a_two_word_name_is_quoted_in_the_commands(ui, ws):
    st, res = post(ui, form(ws, "oak-err", who="Avery <Lee>"))
    assert st == 200
    c = res["confirm"]
    assert "--who 'Avery <Lee>'" in "\n".join(c["details"]) and "'Avery <Lee>'" in c["command"]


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
    c = ui.confirm(links.SHIP_ACTION, form(ws, "oak-tpot", "elm-slow"))
    st, res = ui.do(c)
    text = error(res)
    assert st == 400, res
    assert f"Recorded as shipped on {DAY}: none." in text
    assert (f"{TITLE} ({ids['oak-tpot']}): its finding is marked shipped, but its inbox "
            "item was not closed, because the disk is full (made up)") in text
    assert f"Not tried: Made-up finding elm-slow ({ids['elm-slow']})" in text
