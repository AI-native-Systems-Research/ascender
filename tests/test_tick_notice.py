"""The notice in the tick's output and at the top of the daily view, and
the words a person reads in the tick, the view, the report, the moving-on
list and the page (findings guide design, owner 2026-11-25, "Telling you"
and "Words"). Made-up temp workspaces only: no cluster, no network, no
program started."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import guide_fakes as gf
import phase3_fakes as fk
from ascender import inbox, moving_on, notices, notify, report, tick, unattended, view
from ascender.cases import edit, store
from ascender.ui import api
from words_check import old_words

AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
NEXT = "2026-11-15"
TITLE = "Too many errors on oak"
CALM = {"oak": (1e4, 5.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)}


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return gf.Workspace(tmp_path / "ws")


def _tick(ws: Path, *days: str, mode: str = "agent") -> tuple[int, list[str]]:
    out: list[str] = []
    rc = tick.run(ws, snapshots=list(days), group_mode=mode, at=AT, out=out.append)
    return rc, out


def _notice(ws: Path) -> list[str]:
    return notices.lines(notices.waiting(ws))


# --------------------------------------------------------------------------- #
# The tick's first lines
# --------------------------------------------------------------------------- #


def test_the_ticks_first_lines_are_the_notice_with_a_go_waiting(w):
    fk.write_day(w.root, DAY, errors=CALM)
    w.case("oak-plan", title=TITLE, stage="plan-review")
    w.go_item("plan-approval", case_id="oak-plan")
    want = _notice(w.root)
    assert want[0] == f'1 decision waits on you: "{TITLE}".'
    _rc, out = _tick(w.root, DAY)
    assert out[:len(want)] == want
    assert out[len(want)] == f"{DAY}:"
    # Nothing the tick did changed what waits: no second notice.
    assert "After this tick:" not in out


def test_the_ticks_first_lines_are_the_notice_with_a_question_waiting(w):
    fk.write_day(w.root, DAY, errors=CALM)
    w.case("oak-open", title=TITLE, stage="open", waiting="blind-spot")
    w.item("blind-spot", case_id="oak-open")
    _rc, out = _tick(w.root, DAY)
    assert out[:3] == ["No decision waits on you.",
                       f'1 question waits on you: "{TITLE}".',
                       "See them with `ascender map`, or on the page (`ascender ui`)."]


def test_the_ticks_first_line_says_nothing_waits(w):
    fk.write_day(w.root, DAY, errors=CALM)
    _rc, out = _tick(w.root, DAY)
    assert out[0] == "No decision waits on you."
    assert out[1] == f"{DAY}:"
    assert "After this tick:" not in out


def test_the_notice_comes_before_the_unattended_line(w, monkeypatch):
    fk.write_day(w.root, DAY, errors=CALM)
    monkeypatch.setenv(unattended.ENV, "1")
    _rc, out = _tick(w.root, DAY)
    assert out[0] == "No decision waits on you."
    assert out[1].startswith("Unattended (")


def test_the_notice_shows_with_no_new_day_and_on_the_plan_path(w):
    fk.write_day(w.root, DAY, errors=CALM)
    w.case("oak-plan", title=TITLE, stage="plan-review")
    w.go_item("plan-approval", case_id="oak-plan")
    want = _notice(w.root)
    seen: list[str] = []

    def snap(ws, *, confirm, no_kube, out):
        seen.append(f"snapshot confirm={confirm}")
        return 0
    out: list[str] = []
    rc = tick.run(w.root, snapshot_run=snap, out=out.append)
    assert rc == 2 and seen == ["snapshot confirm=False"]
    assert out[:len(want)] == want
    # --confirm, with no day left to tick (the fake snapshot step records none).
    out = []
    tick.run(w.root, confirm=True, snapshot_run=snap, out=out.append)
    assert out[:len(want)] == want
    assert "Tick: no new day to go through." in out
    assert "After this tick:" not in out


def test_after_this_tick_shows_only_when_the_tick_changed_what_waits(w):
    fk.write_day(w.root, DAY, errors=CALM, stopped=["oak"])
    _rc, out = _tick(w.root, DAY)
    # The traffic stop wrote an item: what waits changed during the tick.
    assert out[0] == "No decision waits on you."
    at = out.index("After this tick:")
    assert out[at + 1:at + 4] == [
        "No decision waits on you.", "1 question waits on you: 1 item not about one finding.",
        "See them with `ascender map`, or on the page (`ascender ui`)."]
    assert at > out.index(f"{DAY}:")
    # The same day again changes nothing: the notice shows once, at the top.
    _rc, out = _tick(w.root, DAY)
    assert out[:2] == ["No decision waits on you.",
                       "1 question waits on you: 1 item not about one finding."]
    assert "After this tick:" not in out


def test_the_old_inbox_line_is_gone(w):
    fk.write_day(w.root, DAY, errors=CALM, stopped=["oak"])
    _rc, out = _tick(w.root, DAY)
    assert not any(line.startswith("Inbox: ") for line in out)
    at = out.index("After this tick:")
    assert out[at - 1] == f"The items waiting on you are in {inbox.inbox_dir(w.root)}."


def test_handled_items_are_not_called_waiting(w):
    """An item answered and acted on stays in inbox/ as a record. The tick
    must not then say items wait on you, under "No decision waits on you"."""
    fk.write_day(w.root, DAY, errors=CALM, stopped=["oak"])
    _tick(w.root, DAY)
    its = inbox.items(w.root)
    assert its
    for it in its:
        inbox.mark_handled(w.root, str(it["item_id"]), by="test", result="done",
                           answer_digest="d", at=AT)
    _rc, out = _tick(w.root, DAY)
    assert out[0] == "No decision waits on you."
    assert not any("waiting on you are in" in line for line in out)
    # The day's summary counts the items the day touched; it does not call
    # them new.
    assert not any("new inbox item" in line for line in out)
    assert any(line.endswith("1 inbox item for this day.") for line in out)


def test_a_problem_reading_what_waits_is_shown_and_never_stops_the_tick(w, monkeypatch):
    fk.write_day(w.root, DAY, errors=CALM)
    real = notices.waiting

    def waiting(ws):
        # The order could not be read: notices says so as a problem.
        return dict(real(ws), problems=["the findings' order could not be read (made up)"])
    monkeypatch.setattr(notices, "waiting", waiting)
    rc, out = _tick(w.root, DAY)
    assert out[:2] == ["No decision waits on you.",
                       "  problem: the findings' order could not be read (made up)"]
    # Shown once, not again at the end; the tick goes on and does not fail.
    assert sum(1 for line in out if line.startswith("  problem: ")) == 1
    assert f"{DAY}:" in out and rc == 0


# --------------------------------------------------------------------------- #
# The daily view's top
# --------------------------------------------------------------------------- #


def _view(ws: Path, day: str) -> str:
    return (ws / view.VIEWS / f"{day}.md").read_text(encoding="utf-8")


def test_the_view_starts_with_waiting_on_you_and_the_notice(w):
    fk.write_day(w.root, DAY, errors=CALM)
    w.case("oak-plan", title=TITLE, stage="plan-review")
    w.go_item("plan-approval", case_id="oak-plan")
    _tick(w.root, DAY)
    text = _view(w.root, DAY)
    lines = text.splitlines()
    assert lines[0] == f"# Ascender: {DAY}, cluster {gf.CLUSTER_ID}"
    assert lines[1:4] == ["", "## Waiting on you", ""]
    want = _notice(w.root)
    assert lines[4:4 + len(want)] == want
    assert lines[4 + len(want)] == ""
    # Built twice, the same text: no clock time, so view.write leaves it.
    # Times of day inside the data ("no point from 00:00 to 01:00 UTC") are
    # fine; the time the view was built is not.
    assert view.build(w.root, DAY) == view.build(w.root, DAY) == text
    assert not re.search(r"\b\d\d:\d\d:\d\d\b", text)


def test_the_view_with_nothing_waiting_says_so(w):
    fk.write_day(w.root, DAY, errors=CALM)
    _tick(w.root, DAY)
    lines = _view(w.root, DAY).splitlines()
    assert lines[2:6] == ["## Waiting on you", "", "No decision waits on you.", ""]


def test_after_a_go_is_added_move_on_notify_puts_it_at_the_views_top(w):
    fk.write_day(w.root, DAY, errors=CALM)
    _tick(w.root, DAY)
    assert "No decision waits on you." in _view(w.root, DAY).splitlines()[:6]
    # The moving-on step put a go after the tick.
    w.case("oak-plan", title=TITLE, stage="plan-review")
    w.go_item("plan-approval", case_id="oak-plan")
    res = notify.tell(w.root)
    assert res["view"] == f"views/{DAY}.md"
    top = _view(w.root, DAY).split("Each pool on its own.", 1)[0]
    assert f'1 decision waits on you: "{TITLE}".' in top


# --------------------------------------------------------------------------- #
# Words (case -> finding, signal -> flag, ...)
# --------------------------------------------------------------------------- #


def _busy(w: gf.Workspace) -> list[str]:
    """Two days with errors on oak and elm: findings start, flags join them,
    one is ended and comes back as a repeat, the change check runs."""
    ws = w.root
    hot = {"oak": (1e4, 50.0), "elm": (1e4, 50.0), "pine": (1e4, 5.0)}
    fk.write_day(ws, DAY, errors=hot)
    fk.write_day(ws, NEXT, errors=hot, stopped=["pine"])
    _rc, out = _tick(ws, DAY, mode="auto")
    [elm] = [c for c in store.LocalWorkQueue(ws).all() if c["pool_id"] == "elm"]
    edit.close(ws, elm["case_id"], as_="nothing-to-do", reason="fine as is",
               who="the owner", source="chat", at=AT)
    _rc, out2 = _tick(ws, NEXT, mode="auto")
    return out + out2


def test_no_old_words_in_the_ticks_output_or_the_daily_view(w):
    out = _busy(w)
    text = "\n".join(out)
    assert "flags; " in text and "joined findings in progress" in text
    assert "repeated findings already done" in text
    assert old_words(text) == []
    for day in (DAY, NEXT):
        v = _view(w.root, day)
        assert "- Flags: " in v and "Findings in progress, most important goal first:" in v
        assert old_words(v) == []


def test_no_old_words_in_the_report_or_the_moving_on_list(w):
    _busy(w)
    assert old_words("\n".join(report.lines(report.build(w.root)))) == []
    # With nothing logged yet, the "not recorded yet" reasons too.
    empty = gf.Workspace(w.root.parent / "empty")
    assert old_words("\n".join(report.lines(report.build(empty.root)))) == []
    for _mid, question, _kinds, writer in report.METRICS:
        assert old_words(question) == [] and old_words(writer) == []
    for _kind, what, who in report.OTHER_EVENTS:
        assert old_words(what) == [], what
        assert old_words(who) == [], who
    assert old_words("\n".join(moving_on.lines(moving_on.next_steps(w.root)))) == []


#: Keys whose values are names a program reads, not words a person reads
#: (IDs, paths, kinds, the timeline's raw detail, drawn charts).
_NAMES = {"id", "case_id", "item_id", "short_id", "kind", "list", "key", "type", "do", "path",
          "file", "rel", "detail", "svg", "strip_svg", "digest", "command", "argv", "state",
          "source", "check", "group", "need", "batch", "fact", "pool", "pool_id", "goal_id",
          "choice", "slug", "repo", "event", "at", "day", "name"}


def _words(v, key=None):
    """Every text value a person reads in the window's JSON."""
    if isinstance(v, dict):
        for k, x in v.items():
            if k not in _NAMES:
                yield from _words(x, k)
    elif isinstance(v, list):
        for x in v:
            yield from _words(x, key)
    elif isinstance(v, str) and key not in _NAMES:
        yield v


def test_no_old_words_on_the_page(w):
    _busy(w)
    ws = w.root
    w.case("oak-plan", title=TITLE, stage="plan-review")
    w.go_item("plan-approval", case_id="oak-plan")
    folders = {f: api.inbox_view(ws, f) for f in api.FOLDERS}
    found = [api.finding_view(ws, c["case_id"]) for c in store.LocalWorkQueue(ws).all()]
    assert found and any(g["cards"] for g in folders["all"]["groups"])
    assert [f["name"] for f in folders["needs"]["folders"]][0] == "Needs you"
    for view_ in [*folders.values(), *found]:
        text = "\n".join(_words(view_))
        assert old_words(text) == [], old_words(text)
