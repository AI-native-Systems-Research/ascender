"""The hand-offs (issue #110), the page's Hand-offs folder, on a made-up
workspace: the hand-offs are one list, by pool and worst first, counted
apart from what waits on the owner, and each other question is in its own
list under Needs you, once.

Each test starts its own server, in a thread, and stops only that server,
through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import guide, inbox, unattended
from ascender.seams import actions as seams_actions
from ascender.ui import lists
from ui_fakes import Running

DAY = gf.DAY
DAYS4 = ("2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25")
TITLE = "<script>alert(\"x\")</script> & 'quoted' hand-off"


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


def goal_row(gid, target, value, *, result="missed", priority=1):
    return {"id": gid, "what": f"made-up goal {gid}", "target": target, "priority": priority,
            "result": result, "value": value, "value_text": f"{value}"}


def write_goals(ws: gf.Workspace, day: str, pools: dict) -> None:
    """One day's goals.json with rows for several pools (gf.Workspace.goals
    writes one pool a file)."""
    p = ws.root / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": "goals/1", "snapshot_id": day,
                             "cluster_id": gf.CLUSTER_ID,
                             "pools": {k: {"goals": v} for k, v in pools.items()}}),
                 encoding="utf-8")


def handoff_case(ws, cid, *, pool="oak", goal=None, days=(DAY,), title=None, **action):
    """A finding at its hand-off, and the hand-off's item with the choices
    the real one offers (fewer once it was passed on)."""
    ws.case(cid, pool=pool, goal=goal, days=days, title=title, stage="action",
            plan=gf.plan(1, approved=gf.approval("plan")), rung=1, answer=gf.answer(),
            verdict=gf.verdict("operator-config"), action=gf.action("handoff", **action))
    passed = bool(action.get("approved"))
    path, _ = inbox.write_item(
        ws.root, day=DAY, kind="handoff", key=[cid, "shipped?" if passed else "handoff"],
        title="Has the change shipped?" if passed else "A change for the operators",
        body="Made up for a test.",
        choices=seams_actions.SHIPPED_CHOICES if passed else seams_actions.HANDOFF_CHOICES,
        cluster_id=gf.CLUSTER_ID, pool_id=pool, case_id=cid, at=f"{DAY}T06:00:00Z")
    return path.stem


def made(root: Path, *, decisions: bool = True) -> gf.Workspace:
    """Six hand-offs (five on oak, one on elm), one of them passed on; and,
    with `decisions`, a question on one of those findings and a go at a
    plan."""
    ws = gf.Workspace(root)
    ws.tick(DAY)
    write_goals(ws, DAY, {"oak": [goal_row("errors", "< 0.2 %", 1.0, priority=1),
                                  goal_row("ttft-p95", "< 5 s", 10.0, priority=2),
                                  goal_row("tpot-p50", "< 30 ms", 45.0, priority=3),
                                  goal_row("prefill-waste", "< 3", 2.0, result="met",
                                           priority=4)]})
    handoff_case(ws, "oak-err", goal="errors", days=DAYS4)
    handoff_case(ws, "oak-ttft", goal="ttft-p95")
    if decisions:
        ws.item("staleness", case_id="oak-ttft", key=["staleness", "oak-ttft"])
    handoff_case(ws, "oak-tpot", goal="tpot-p50", title=TITLE)
    handoff_case(ws, "oak-waste", goal="prefill-waste")
    handoff_case(ws, "oak-router", approved={"who": "Avery", "source": "ui",
                                             "at": "2026-11-24T10:00:00Z", "item_id": None})
    handoff_case(ws, "elm-slow", pool="elm", days=("2026-11-24",))
    if decisions:
        ws.case("oak-plan", stage="plan-review", plan=gf.plan(2), rung=2,
                checkouts=[gf.checkout()])
        ws.go_item("plan-approval", case_id="oak-plan", code="P1")
    return ws


@pytest.fixture
def ws(tmp_path):
    return made(tmp_path / "ws")


def view(ws, folder="needs"):
    """One folder of the page, through its own server."""
    r = Running(ws.root)
    try:
        return r.inbox(folder)
    finally:
        r.stop()


def count(v, folder: str) -> int:
    return next(f["count"] for f in v["folders"] if f["key"] == folder)


def cards(v, group=None) -> list[dict]:
    return [c for g in v["groups"] if group is None or g["key"] == group for c in g["cards"]]


def card_of(v, cid: str) -> dict:
    return next(c for c in cards(v) if c["case_id"] == cid)


# --------------------------------------------------------------------------- #


def test_the_map_keeps_the_goal_value_and_passed_on(ws):
    doc = guide.build_map(ws.root)
    by = {f["case_id"]: f for f in list(doc["findings"]) + list(doc["done"])}
    assert by["oak-err"]["goal"]["value"] == 1.0
    assert by["oak-ttft"]["goal"]["value"] == 10.0
    assert by["oak-router"]["goal"] is None
    assert by["oak-router"]["passed_on"] is True
    assert not any(f["passed_on"] for c, f in by.items() if c != "oak-router")


def test_a_value_that_is_not_a_number_is_kept_as_none(tmp_path):
    ws = gf.Workspace(tmp_path / "ws")
    write_goals(ws, DAY, {"oak": [dict(goal_row("errors", "< 0.2 %", 1.0), value="lots")]})
    handoff_case(ws, "oak-err", goal="errors")
    f = guide.build_map(ws.root)["done"][0]
    assert f["goal"]["value"] is None and f["goal"]["result"] == "missed"


def test_the_folders_count_the_hand_offs_apart_from_the_questions(ws):
    v = view(ws)
    assert count(v, "handoffs") == 6
    assert count(v, "needs") == 2            # the plan's go and the staleness
    assert len(cards(v, "either-way")) == 2
    assert not cards(v, "handoffs")          # not in Needs you
    assert len(cards(view(ws, "handoffs"))) == 6


def test_with_only_hand_offs_needs_you_is_empty(tmp_path):
    ws = made(tmp_path / "ws", decisions=False)
    v = view(ws)
    assert count(v, "needs") == 0 and cards(v) == []
    assert count(v, "handoffs") == 6


@pytest.mark.parametrize("n", [0, 1])
def test_the_hand_offs_folder_counts_one_or_none(tmp_path, n):
    ws = gf.Workspace(tmp_path / "ws")
    for i in range(n):
        handoff_case(ws, f"oak-h{i}")
    v = view(ws, "handoffs")
    assert count(v, "handoffs") == n and len(cards(v)) == n


def test_hand_offs_are_by_pool_worst_pool_first_and_worst_first_inside(ws):
    got = [(c["pool"], c["case_id"]) for c in cards(view(ws, "handoffs"))]
    # 5x, then 2x, then 1.5x, then a met goal (priority 4), then no goal.
    assert got == [("oak", "oak-err"), ("oak", "oak-ttft"), ("oak", "oak-tpot"),
                   ("oak", "oak-waste"), ("oak", "oak-router"), ("elm", "elm-slow")]
    assert all(c["kind"] == "handoff" and c["kind_words"] == "Hand-off"
               for c in cards(view(ws, "handoffs")))


def test_each_card_says_how_far_over_and_only_a_big_miss_is_red(ws):
    v = view(ws, "handoffs")
    want = {"oak-err": ("5× over goal", True), "oak-ttft": ("2× over goal", False),
            "oak-tpot": ("1.5× over goal", False), "oak-waste": ("Goal met", False),
            "oak-router": ("No goal", False), "elm-slow": ("No goal", False)}
    for cid, (words, red) in want.items():
        sev = card_of(v, cid)["severity"]
        assert (sev["words"], sev["red"]) == (words, red), cid
    assert sum(c["severity"]["red"] for c in cards(v)) == 1


def test_each_card_says_the_days_it_was_seen(ws):
    v = view(ws, "handoffs")
    assert card_of(v, "oak-err")["seen"] == {"days": 4, "last": "2026-11-25"}
    assert card_of(v, "elm-slow")["seen"] == {"days": 1, "last": "2026-11-24"}


def test_a_hand_off_passed_on_says_so(ws):
    v = view(ws, "handoffs")
    assert card_of(v, "oak-router")["passed_on"] is True
    assert [c["case_id"] for c in cards(v) if c.get("passed_on")] == ["oak-router"]


def test_a_finding_with_a_hand_off_and_another_ask_shows_each_ask_once(ws):
    doc = guide.build_map(ws.root)
    f = next(x for x in doc["done"] if x["case_id"] == "oak-ttft")
    waits = {w["kind"]: w for s in f["steps"] for w in s["waits"]}
    assert set(waits) == {"handoff", "staleness"}
    needs, handoffs = view(ws), view(ws, "handoffs")
    ids_needs = [c["id"] for c in cards(needs)]
    ids_handoffs = [c["id"] for c in cards(handoffs)]
    assert ids_needs.count(waits["staleness"]["item_id"]) == 1
    assert waits["staleness"]["item_id"] in [c["id"] for c in cards(needs, "either-way")]
    assert ids_handoffs.count(waits["handoff"]["item_id"]) == 1
    assert waits["handoff"]["item_id"] not in ids_needs
    assert waits["staleness"]["item_id"] not in ids_handoffs
    where = [k for k, rows in lists.todo_lists(doc).items() for r in rows
             if r["id"] in (waits["staleness"]["item_id"], waits["handoff"]["item_id"])]
    assert sorted(where) == ["either-way", "handoffs"]


def test_every_waiting_item_is_in_its_list(ws):
    doc = guide.build_map(ws.root)
    every = [w for f in list(doc["findings"]) + list(doc["done"])
             for s in f["steps"] for w in s["waits"]] + list(doc["other"])
    assert len(every) == 8
    needs, handoffs = view(ws), view(ws, "handoffs")
    for w in every:
        if w["list"] == "handoffs":
            assert w["item_id"] in [c["id"] for c in cards(handoffs)]
        else:
            assert w["item_id"] in [c["id"] for c in cards(needs, w["list"])], w


def test_titles_arrive_as_data_in_the_hand_offs(ws):
    """The page sets a title as text, never as HTML: the server sends it
    as it is, in JSON."""
    r = Running(ws.root)
    try:
        st, h, raw = r.req("GET", "/api/inbox?folder=handoffs")
    finally:
        r.stop()
    assert st == 200 and h["Content-Type"].startswith("application/json")
    v = json.loads(raw)
    assert card_of(v, "oak-tpot")["title"].startswith(TITLE)


def test_several_gos_and_questions_are_each_in_their_list(tmp_path):
    ws = made(tmp_path / "ws")
    ws.case("oak-run", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            checkouts=[gf.checkout()])
    ws.go_item("launch-approval", case_id="oak-run", code="RUN7")
    ws.case("oak-open", stage="open", waiting="blind-spot")
    ws.item("blind-spot", case_id="oak-open", key=["blind", "oak-open"])
    v = view(ws)
    assert (len(cards(v, "costly")), len(cards(v, "only-you")), len(cards(v, "either-way"))) \
        == (1, 1, 2)


def test_a_hand_off_with_no_finding_is_counted_once_and_has_no_tick(tmp_path):
    """Its finding can't be placed, so it can't be marked shipped with the
    others: it is a plain card in Hand-offs, counted once, with no digest
    for a tick."""
    ws = gf.Workspace(tmp_path / "ws")
    ws.tick(DAY)
    iid = ws.item("handoff", case_id="oak-gone", key=["handoff", "oak-gone"])
    v = view(ws, "handoffs")
    assert count(v, "handoffs") == 1
    got = [c for c in cards(v) if c["id"] == iid]
    assert len(got) == 1 and "digest" not in got[0]
