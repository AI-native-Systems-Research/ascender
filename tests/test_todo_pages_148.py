"""The lists and moving between findings (issue #148, part 3), in the
window's folders (ascender.ui.api.inbox_view).

"Needs you" holds only what needs you, in To do's lists (lists.todo_lists),
and "Hand-offs" the hand-offs; "All" holds every finding by its state, and
"Done" the findings that ended and the handled items. After Confirm on an
item opened from a list, the next open item in that list opens (the
action's Done names it).

One made-up workspace, with the standing rule off, holds a finding in each
of the 11 states (guide.STATES), one for each of the 10 ways a finding ends
(store.CLOSED_AS), and an item of each of the 32 kinds (inbox.KINDS). Each
test starts its own server on a free port, in a thread, and stops only that
server, through the handle it kept (Running.stop), never anything by name.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import pytest

import guide_fakes as gf
from ascender import guide, inbox, standing_rule, unattended
from ascender.cases import holds, stages, store
from ascender.ui import actions, api, data, lists
from test_case_ui import OAK, _make_ws
from ui_fakes import Running
from test_findings_handoffs import handoff_case

TITLE = "<script>alert(\"t\")</script> & 'odd' finding"
ITEM_TITLE = "<img src=x onerror=alert(1)> & 'odd' question"
WHO = "Avery"
#: Free text a session gives a hold (a refusal, a wait's why): kept as text.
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


def groups(ui, folder: str) -> dict[str, list[dict]]:
    """One folder's cards, by group key."""
    return {g["key"]: g["cards"] for g in ui.inbox(folder)["groups"]}


def card_of(ui, folder: str, key: str, cid: str) -> dict:
    return next(c for c in groups(ui, folder)[key] if c.get("case_id") == cid)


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
# Each finding, each item: in the right folder, once
# --------------------------------------------------------------------------- #


def test_every_finding_is_in_all_once_under_its_state(ui, made):
    doc = guide.build_map(made[0].root)
    seen: dict[str, str] = {}
    by = groups(ui, "all")
    for key in lists.STATE_KEYS:
        for c in by[key]:
            assert c["type"] == "finding" and c["list"] == key
            assert c["case_id"] not in seen, c["case_id"]
            seen[c["case_id"]] = key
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
    # In progress and Done hold the same findings, under the same lists.
    for c in [c for k in api.PROGRESS_KEYS for c in groups(ui, "progress")[k]]:
        assert seen[c["case_id"]] == c["list"]
    done = groups(ui, "done")["done"]
    assert sorted(c["case_id"] for c in done) == sorted(
        k for k, v in seen.items() if v == "done")


def test_notes_say_hand_off_ready_answer_in_and_how_it_ended(ui, made):
    assert card_of(ui, "all", "waits-input", "oak-hand")["note"] == lists.HANDOFF_READY
    for cid in ("oak-paused-in", "oak-test-in"):
        assert card_of(ui, "all", "moving-on", cid)["note"] == lists.ANSWER_IN
    doc = guide.build_map(made[0].root)
    for f in doc["done"]:
        if f["case_id"].startswith("elm-end-"):
            assert card_of(ui, "done", "done", f["case_id"])["note"] == api._cap(
                f["ended"]["text"])
    assert card_of(ui, "all", "running", "oak-run")["note"] == "Since 10:02 UTC"
    assert card_of(ui, "all", "waits-go", "oak-run-go")["note"] == lists.RUNNING_WAITS
    assert card_of(ui, "all", "waiting-data", "oak-wait")["note"] == "Until Dec 4 is saved"


def test_every_open_item_is_in_needs_you_or_hand_offs_once_under_its_list(ui, made):
    ws, kinds = made
    doc = guide.build_map(ws.root)
    want = {w["item_id"]: w["list"] for f in every_finding(doc) for s in f["steps"]
            for w in s["waits"]}
    want.update({w["item_id"]: w["list"] for w in doc["other"]})
    seen: dict[str, str] = {}
    chats = []
    by = dict(groups(ui, "needs"), **groups(ui, "handoffs"))
    assert set(by) == set(lists.TODO_KEYS)
    for key in lists.TODO_KEYS:
        for c in by[key]:
            if c["type"] == "finding":
                chats.append((key, c["case_id"]))
                continue
            assert c["item_id"] not in seen, c["item_id"]
            seen[c["item_id"]] = key
    assert seen == want
    for k, iid in kinds.items():
        assert seen[iid] in (guide.KIND_LIST[k], "routine"), k
    # "Steps that need a chat": the findings in state needs-session, and a
    # paused one that waits on you while no item asks it.
    assert chats == [("needs-chat", c) for c in ("oak-chat", "oak-paused-chat")]
    assert {c["kind"] for c in by["needs-chat"]} == {"chat"}
    # Nothing that waits on Ascender is in Needs you.
    assert not any(seen.get(w["item_id"]) for f in every_finding(doc)
                   for w in f.get("answered") or [])


def test_needs_you_has_each_question_list_and_its_counts(ui, made):
    doc = guide.build_map(made[0].root)
    every_list = lists.todo_lists(doc)
    v = ui.inbox("needs")
    keys = [g["key"] for g in v["groups"]]
    assert keys == [k for k in lists.TODO_KEYS if k != "handoffs"]   # empty ones too
    for g in v["groups"]:
        assert len(g["cards"]) == len(every_list[g["key"]]), g["key"]
        assert g["name"] == lists.NAMES[g["key"]]
    assert not every_list["routine"]
    counts = {f["key"]: f["count"] for f in v["folders"]}
    assert counts["needs"] == sum(len(every_list[k]) for k in keys)
    assert counts["handoffs"] == len(every_list["handoffs"])


def test_a_card_says_the_question_and_the_finding_and_a_cost_or_held_up_only(ui, made):
    doc = guide.build_map(made[0].root)
    part = groups(ui, "needs")["either-way"]
    go = next(c for c in part if c.get("short_id") == "F-1")
    assert go["title"].startswith(TITLE) and go["case_id"] == "oak-go"
    # A paused finding's own question says nothing more; a question on a
    # stuck finding says it is held up.
    paused = next(c for c in part if c.get("case_id") == "oak-paused")
    assert paused["note"] is None
    doc_rows = {r["finding"]["case_id"]: r for k, rows in lists.todo_lists(doc).items()
                for r in rows if r["finding"]}
    assert "oak-paused" in doc_rows and doc_rows["oak-paused"]["note"] is None
    stuck = next(f for f in doc["findings"] if f["state"] == "stuck")
    ref = {"item_id": "x", "kind": "blind-spot"}
    assert lists._item_note(ref, stuck).startswith("Held up: ")
    notes = [c["note"] for c in part if c["note"]]
    assert all("$" in n or " h" in n for n in notes), notes      # only costs here
    assert any(c["case_id"] is None for c in part)               # not tied to a finding
    # On the costly list, a go shows its cost.
    run_go = next(c for c in groups(ui, "needs")["costly"] if c.get("case_id") == "oak-run-go")
    assert run_go["note"] == COST


def test_notes_and_held_up_lines_are_kept_as_text(ui):
    """A hold's reason is free text a session gives: the card carries it as
    it is, and the window sets it as text (tests/test_ui_web_files.py)."""
    assert MARKUP in card_of(ui, "all", "stuck", "oak-stuck")["note"]
    v = ui.finding("oak-wait")
    assert MARKUP in v["finding"]["state_text"]


def test_a_routine_item_is_under_routine_approvals_and_opens(tmp_path, monkeypatch):
    """With the rule off, a paused finding whose keep-going passes every
    check is routine: it still waits for you, under "Routine approvals",
    and opens in the pane; it is also ticked for "Approve all"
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
        [card] = groups(r, "needs")["routine"]
        assert (card["kind"], card["case_id"], card["item_id"]) == ("routine", CID, rows[0]["id"])
        assert card["digest"]
        v = r.item(rows[0]["id"])
        assert v["item"]["item_id"] == rows[0]["id"] and v["ref"]["list"] == "routine"
        assert gf.tree(ws) == before
    finally:
        r.stop()


def test_handled_has_the_answered_and_handled_items(ui, made):
    ws, kinds = made
    ws.handle(kinds["due"])
    ids = [c["item_id"] for c in groups(ui, "done")[lists.HANDLED]]
    assert kinds["due"] in ids
    answered = [i["item_id"] for i in data.inbox_view(ws.root) if i["state"] == "answered"]
    assert answered and set(answered) <= set(ids)
    v = ui.item(kinds["due"])
    assert v["item"]["state"] == "handled" and v["item"]["handled"]


def test_every_view_opens_and_writes_nothing(ui, made):
    ws, kinds = made
    before = gf.tree(ws.root)
    doc = guide.build_map(ws.root)
    for folder in api.FOLDERS:
        ui.inbox(folder)
    for q in ("oak", "F-1", "", "elm end"):
        st, _ = ui.get("/api/find?q=" + quote(q))
        assert st == 200, q
    for f in every_finding(doc):
        ui.finding(f["case_id"])
    for iid in kinds.values():
        ui.item(iid)
    assert gf.tree(ws.root) == before


# --------------------------------------------------------------------------- #
# The item pane
# --------------------------------------------------------------------------- #


def test_an_item_on_a_finding_names_its_finding_and_its_list(ui, made):
    doc = guide.build_map(made[0].root)
    f = next(x for x in doc["findings"] if x["case_id"] == "oak-input")
    [w] = [w for s in f["steps"] for w in s["waits"]]
    v = ui.item(w["item_id"])
    assert v["finding"]["case_id"] == "oak-input" and v["digest"]
    assert v["ref"]["list"] == w["list"] == "only-you"


def test_an_item_with_no_finding_gets_no_finding(ui, made):
    _, kinds = made
    v = ui.item(kinds["blind-spot"])
    assert v["finding"] is None and v["finding_title"] is None
    assert v["item"]["title"] == ITEM_TITLE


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
        got = r.item(iid)
    finally:
        r.stop()
    assert got["finding"] is None and got["finding_title"] is None
    assert "oak-a" not in str(got)


def test_an_unknown_item_or_folder_is_refused(ui):
    assert ui.get("/api/item/2026-11-25-nope-00000000")[0] == 404
    assert ui.get("/api/item/..%2Fcluster.yaml")[0] == 404
    st, res = ui.get("/api/inbox?folder=" + quote("<script>"))
    assert st == 400 and res["kind"] == "bad-request"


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


def _answer(r: Running, ws: Path, iid: str, back: str = "only-you"):
    """An answer from the item's pane: its `back` is the list it is on."""
    assert r.item(iid)["ref"]["list"] == "only-you"
    return r.act(f"/inbox/{quote(iid, safe='')}/answer",
                 {"digest": data.item_digest(ws, iid), "choice": "unknown", "who": WHO,
                  "back": back})


def test_after_confirm_the_next_item_opens_and_the_answer_is_recorded(answering):
    ws, r = answering
    order = _order(ws)
    assert len(order) >= 3
    st, res = _answer(r, ws, order[0])
    assert st == 200
    assert res["done"]["key"] == "answered" and res["done"]["msg"] == actions.DONE["answered"]
    assert res["done"]["open"] == {"type": "item", "id": order[1], "list": "only-you"}
    v = r.item(order[0])
    assert v["item"]["state"] == "handled"
    assert v["item"]["handled"]["result"].endswith(": unknown")      # what was recorded
    assert order[0] not in _order(ws) and _order(ws)[0] == order[1]   # it left the list


def test_after_the_last_item_it_wraps_and_after_the_only_one_it_goes_to_the_list(answering):
    ws, r = answering
    order = _order(ws)
    _, res = _answer(r, ws, order[-1])
    assert res["done"]["open"] == {"type": "item", "id": order[0], "list": "only-you"}
    for iid in _order(ws)[:-1]:
        _answer(r, ws, iid)
    [last] = _order(ws)
    _, res = _answer(r, ws, last)
    assert res["done"]["open"] == {"type": "list", "list": "only-you"}
    assert not _order(ws)


def test_an_item_answered_meanwhile_is_skipped(answering):
    ws, r = answering
    a, b, c = _order(ws)[:3]
    r.item(a)                                               # the pane open on A
    from ascender.cases import apply as apply_mod
    apply_mod.answer(ws, b, choice="unknown", who=WHO, source="chat", environ={})
    _, res = _answer(r, ws, a)
    assert res["done"]["open"] == {"type": "item", "id": c, "list": "only-you"}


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
    st, res = r.preview(f"/inbox/{quote(iid, safe='')}/answer", {
        "digest": data.item_digest(ws, iid), "choice": "unknown", "who": WHO,
        "back": "https://evil.example/"})
    assert st == 400 and res["kind"] == "not-done"
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


# --------------------------------------------------------------------------- #
# The search box
# --------------------------------------------------------------------------- #


def test_search_finds_by_short_id_full_id_or_words(ui, made):
    assert ui.get("/api/find?q=F-1") == (200, {"case_id": "oak-go"})
    assert ui.get("/api/find?q=f-2") == (200, {"case_id": "oak-input"})
    assert ui.get("/api/find?q=oak-stuck") == (200, {"case_id": "oak-stuck"})
    st, res = ui.get("/api/find?q=elm+end")
    assert st == 200 and len(res["rows"]) == len(store.CLOSED_AS)
    st, res = ui.get("/api/find?q=F-999")
    assert st == 200 and "F-999" in res["none"] and "rows" not in res
    st, res = ui.get("/api/find?q=" + quote('<script>alert("q")</script>'))
    assert st == 200 and res == {"rows": [], "more": 0}


def test_the_unattended_flag_still_refuses_an_answer(tmp_path):
    ws = _make_ws(tmp_path / "ws")
    [iid] = _blind_spots(ws, 1)
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        st, res = r.post(r.action_path("answer", iid), {
            "step": "do", "digest": data.item_digest(ws, iid),
            "choice": "unknown", "who": WHO, "back": "only-you"})
    finally:
        r.stop()
    assert st == 403 and res["kind"] == "unattended"
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "open"


# --------------------------------------------------------------------------- #
# After Confirm on a finding opened from a list: the next finding in it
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
    assert iid in r.finding(cid)["items"]
    return r.act(f"/inbox/{quote(iid, safe='')}/answer",
                 {"digest": data.item_digest(ws.root, iid), "choice": "unknown", "who": WHO,
                  "back": "finding:waits-input"})


@pytest.fixture
def on_findings(tmp_path):
    ws, ids = _inputs(tmp_path / "ws", ["oak-a", "oak-b", "oak-c"])
    r = Running(ws.root)
    yield ws, ids, r
    r.stop()


def test_confirm_on_a_finding_opens_the_next_finding(on_findings):
    ws, ids, r = on_findings
    a, b, c = _waiting(ws)
    st, res = _answer_on_finding(r, ws, a, ids[a])
    assert st == 200 and res["done"]["key"] == "answered"
    assert res["done"]["open"] == {"type": "finding", "id": b}
    assert _waiting(ws) == [b, c]
    # At the last finding it wraps to the first left.
    _, res = _answer_on_finding(r, ws, c, ids[c])
    assert res["done"]["open"] == {"type": "finding", "id": b}
    # After the only one, back to the list.
    _, res = _answer_on_finding(r, ws, b, ids[b])
    assert res["done"]["open"] == {"type": "list", "list": "waits-input"}
    assert not _waiting(ws)


def test_a_finding_answered_meanwhile_is_skipped(on_findings):
    ws, ids, r = on_findings
    a, b, c = _waiting(ws)
    from ascender.cases import apply as apply_mod
    apply_mod.answer(ws.root, ids[b], choice="unknown", who=WHO, source="chat", environ={})
    _, res = _answer_on_finding(r, ws, a, ids[a])
    assert res["done"]["open"] == {"type": "finding", "id": c}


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
        _, res = _answer_on_finding(r, ws, "oak-a", ids["oak-a"])
    finally:
        r.stop()
    assert res["done"]["open"] == {"type": "finding", "id": "oak-a"}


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
        [card] = [c for c in groups(r, "needs")["daily-checks"] if c.get("batch")]
        assert card["batch"] == [f1, f2, f3]
        assert r.item(f2)["ref"]["list"] == "daily-checks"
        _, res = r.act(f"/inbox/{quote(f2, safe='')}/answer",
                       {"digest": data.item_digest(ws.root, f2), "choice": "reject",
                        "who": WHO, "back": "daily-checks", "note": "made up"})
    finally:
        r.stop()
    assert res["done"]["open"] == {"type": "item", "id": f3, "list": "daily-checks"}
    assert lists.order(rows).index(f2) == lists.order(rows).index(f1) + 1


def test_a_routine_plan_shows_no_cost_note(tmp_path, monkeypatch):
    """A routine plan costs nothing to say yes to (its runs each ask on
    their own), so its card under "Routine approvals" shows no cost, even
    when the plan has an estimate. The same plan, not routine, shows it."""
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
    [card] = [c for g in api.inbox_view(ws.root, "needs")["groups"] if g["key"] == "routine"
              for c in g["cards"]]
    assert card["item_id"] == iid and card["note"] is None and COST not in str(card)
    ref = dict(row["ref"], routine=dict(row["ref"]["routine"], routine=False))
    assert lists._item_note(ref, row["finding"]) == COST


def test_a_finding_names_its_short_id_pool_first_day_and_state(ui, made):
    v = ui.finding("oak-go")
    f = v["finding"]
    assert (f["short_id"], f["pool_id"], f["state"]) == ("F-1", "oak", "waits-go")
    assert f["found"]["days"] and v["title"].startswith(TITLE)
    assert lists.NAMES["waits-go"] == "Waiting for your go"
