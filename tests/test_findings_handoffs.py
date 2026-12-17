"""The hand-offs list (issue #110), To do's "Hand-offs" list since issue
#148, on a made-up workspace: the hand-offs are one list grouped by pool
and worst first, rows past three a pool are folded but always counted and
in the page, and each other question is in its own list on To do, once.

Each test starts its own server, in a thread, and stops only that server,
through the handle it kept (Running.stop), never anything by name."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import guide, inbox, unattended
from ascender.seams import actions as seams_actions
from ascender.ui import lists, pages
from test_case_ui import Running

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


def get(ws, path="/"):
    r = Running(ws.root)
    try:
        st, _, page = r.get(path)
    finally:
        r.stop()
    assert st == 200
    return page.split("</header>", 1)[1]


def handoffs(page: str) -> str:
    """The Hand-offs list on To do (open it with get(ws, HANDOFFS))."""
    return page.split('<section class="list-pane"', 1)[1]


HANDOFFS = lists.list_link("handoffs")


def side(page: str) -> str:
    """The list names and counts on the left of To do."""
    return page.split('<nav class="side"', 1)[1].split("</nav>", 1)[0]


def count(page: str, key: str) -> int:
    m = re.search(re.escape(f'href="{pages.e(lists.list_link(key))}"') +
                  r'[^>]*>[^<]*<span class="sr">, </span><span class="count">(\d+)</span>',
                  side(page))
    return int(m.group(1)) if m else 0


def pools_in(part: str) -> list[tuple[str, str]]:
    """(pool, its chunk) in page order."""
    chunks = part.split('<div class="pool-group">')[1:]
    return [(re.search(r'<div class="pool-head"><b>([^<]+)</b>', c).group(1), c) for c in chunks]


def cids(chunk: str) -> list[str]:
    return [html.unescape(x) for x in re.findall(r'<span class="cid">([^<]+)</span>', chunk)]


def row(part: str, cid: str) -> str:
    for chunk in part.split('<li class="ho">')[1:]:
        if f'<span class="cid">{cid}</span>' in chunk:
            return chunk.split("</li>", 1)[0]
    raise AssertionError(f"no row for {cid}")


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


def test_the_side_list_counts_the_hand_offs_apart_from_the_questions(ws):
    page = get(ws)
    assert count(page, "handoffs") == 6
    assert count(page, "either-way") == 2          # the plan's go and the staleness
    line = re.search(r'<p class="handoff-line">(.*?)</p>', get(ws, HANDOFFS)).group(1)
    assert line == ("6 hand-offs are ready for the operators (1 passed on). "
                    f"{pages.HANDOFF_ASK}")


def test_with_only_hand_offs_the_hand_offs_list_shows_first(tmp_path):
    page = get(made(tmp_path / "ws", decisions=False))
    assert [k for k in lists.TODO_KEYS if count(page, k)] == ["handoffs"]
    assert "6 hand-offs are ready" in page and 'id="handoffs"' in page


@pytest.mark.parametrize("n,words", [(0, None), (1, "1 hand-off is ready")])
def test_the_hand_off_line_counts_one_or_none(tmp_path, n, words):
    ws = gf.Workspace(tmp_path / "ws")
    for i in range(n):
        handoff_case(ws, f"oak-h{i}")
    page = get(ws)
    if words:
        assert words in page and 'id="handoffs"' in page
    else:
        assert pages.NOTHING_TO_DO in page
        assert "handoff-line" not in page and 'id="handoffs"' not in page


def test_hand_offs_are_grouped_by_pool_worst_pool_first_and_worst_first_inside(ws):
    part = handoffs(get(ws, HANDOFFS))
    got = pools_in(part)
    assert [p for p, _ in got] == ["oak", "elm"]
    oak = dict(got)["oak"]
    assert '<span class="muted">5 findings</span>' in oak
    assert '<span class="muted">1 finding</span>' in dict(got)["elm"]
    # 5x, then 2x, then 1.5x, then a met goal (priority 4), then no goal.
    assert cids(oak) == ["oak-err", "oak-ttft", "oak-tpot", "oak-waste", "oak-router"]


def test_three_rows_a_pool_and_the_rest_in_a_fold_that_says_how_many(ws):
    oak = dict(pools_in(handoffs(get(ws, HANDOFFS))))["oak"]
    shown, fold = oak.split('<details class="more">', 1)
    assert cids(shown) == ["oak-err", "oak-ttft", "oak-tpot"]
    assert "<summary>Show 2 more</summary>" in fold
    assert cids(fold) == ["oak-waste", "oak-router"]


def test_each_row_says_how_far_over_and_only_a_big_miss_is_red(ws):
    part = handoffs(get(ws, HANDOFFS))
    assert '<span class="miss red">5× over goal</span>' in row(part, "oak-err")
    assert '<span class="miss">2× over goal</span>' in row(part, "oak-ttft")
    assert '<span class="miss">1.5× over goal</span>' in row(part, "oak-tpot")
    assert '<span class="miss">Goal met</span>' in row(part, "oak-waste")
    assert '<span class="miss">No goal</span>' in row(part, "oak-router")
    assert part.count('class="miss red"') == 1
    assert "Seen 4 days, last on 2026-11-25" in row(part, "oak-err")
    assert "Seen 1 day, on 2026-11-24" in row(part, "elm-slow")


def test_a_hand_off_passed_on_says_so(ws):
    part = handoffs(get(ws, HANDOFFS))
    assert ">Passed on</span>" in row(part, "oak-router")
    assert part.count(">Passed on</span>") == 1


def test_a_finding_with_a_hand_off_and_another_ask_shows_each_ask_once(ws):
    doc = guide.build_map(ws.root)
    f = next(x for x in doc["done"] if x["case_id"] == "oak-ttft")
    waits = {w["kind"]: w for s in f["steps"] for w in s["waits"]}
    assert set(waits) == {"handoff", "staleness"}
    for kind, key in (("staleness", "either-way"), ("handoff", "handoffs")):
        href = f'href="{pages.e(lists.item_page(waits[kind]["item_id"], key))}"'
        page = get(ws, lists.list_link(key))
        assert page.count(href) == 1
    where = [k for k, rows in lists.todo_lists(doc).items() for r in rows
             if r["id"] in (waits["staleness"]["item_id"], waits["handoff"]["item_id"])]
    assert sorted(where) == ["either-way", "handoffs"]


def test_every_waiting_item_is_in_its_list_folded_or_not(ws):
    doc = guide.build_map(ws.root)
    every = [w for f in list(doc["findings"]) + list(doc["done"])
             for s in f["steps"] for w in s["waits"]] + list(doc["other"])
    assert len(every) == 8
    for w in every:
        href = f'href="{pages.e(lists.item_page(w["item_id"], w["list"]))}"'
        assert href in get(ws, lists.list_link(w["list"]))


def test_titles_are_escaped_in_the_hand_offs_list(ws):
    part = handoffs(get(ws, HANDOFFS))
    assert "<script>" not in part
    assert pages.e(TITLE) in row(part, "oak-tpot")


def test_several_gos_and_questions_are_each_in_their_list(tmp_path):
    ws = made(tmp_path / "ws")
    ws.case("oak-run", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            checkouts=[gf.checkout()])
    ws.go_item("launch-approval", case_id="oak-run", code="RUN7")
    ws.case("oak-open", stage="open", waiting="blind-spot")
    ws.item("blind-spot", case_id="oak-open", key=["blind", "oak-open"])
    page = get(ws)
    assert (count(page, "costly"), count(page, "only-you"), count(page, "either-way")) == \
        (1, 1, 2)


def test_a_hand_off_with_no_finding_stays_a_question_counted_once(tmp_path):
    """Its finding can't be placed, so it can't be in a pool's checklist:
    it is a plain row of the Hand-offs list, counted once."""
    ws = gf.Workspace(tmp_path / "ws")
    ws.tick(DAY)
    iid = ws.item("handoff", case_id="oak-gone", key=["handoff", "oak-gone"])
    page = get(ws)
    assert count(page, "handoffs") == 1
    part = handoffs(get(ws, HANDOFFS))
    assert 'class="ship-form"' not in part and "handoff-line" not in part
    href = f'href="{pages.e(lists.item_page(iid, "handoffs"))}"'
    assert part.count(href) == 1
