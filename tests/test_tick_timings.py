"""How long the tick took: one line per day and one for the whole tick in
its output, and each day's `timings` in signals/ticks.jsonl (the snapshot
step and each part of the day). Made-up temp workspaces and a made-up
clock only: no cluster, no network, no program started."""
from __future__ import annotations

import pytest

import guide_fakes as gf
import phase3_fakes as fk
from ascender import tick, unattended

AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
CALM = {"oak": (1e4, 5.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)}
PARTS = ["busy periods", "goal check", "shape check", "tier check", "router check",
         "stall check", "flags and triage", "change check", "follow-ups and inbox items",
         "daily view"]


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return gf.Workspace(tmp_path / "ws")


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves 2 s on each read, so each part takes 2 s."""
    now = [100.0]

    def read() -> float:
        now[0] += 2.0
        return now[0]
    monkeypatch.setattr(tick, "_clock", read)
    return now


@pytest.mark.parametrize("seconds, text", [
    (0.0, "under 1 s"), (0.4, "under 1 s"), (1.0, "1 s"), (41.2, "41 s"), (59.4, "59 s"),
    (60.0, "1 min"), (185.0, "3 min"), (3540.0, "59 min"), (3600.0, "1 h 00 min"),
    (7359.0, "2 h 03 min"),
])
def test_times_are_plain_words(seconds, text):
    assert tick.took_text(seconds) == text


def test_each_day_keeps_how_long_each_part_took(w, clock):
    fk.write_day(w.root, DAY, errors=CALM)
    out: list[str] = []
    tick.run(w.root, snapshots=[DAY], at=AT, out=out.append)
    t = tick.ticked(w.root)[DAY]["timings"]
    assert sorted(t["parts"]) == sorted(PARTS)      # the file keeps keys sorted
    assert all(v == 2.0 for v in t["parts"].values())
    assert t["total"] == 2.0 * len(PARTS)
    # Gone through an existing snapshot: there was no snapshot step.
    assert t["run"] == {"days_in_run": 1}
    assert f"  This day took 20 s: busy periods 2 s, goal check 2 s, shape check 2 s, " \
           "tier check 2 s, router check 2 s, stall check 2 s, flags and triage 2 s, " \
           "change check 2 s, follow-ups and inbox items 2 s, daily view 2 s." in out
    assert any(line.startswith("Tick took ") and line.endswith(" s.") for line in out)
    assert not any(line.startswith("Snapshot step took") for line in out)


def test_the_slowest_part_comes_first():
    line = tick.timing_line({"total": 130.0, "parts": {"goal check": 5.0,
                                                       "change check": 120.0,
                                                       "daily view": 5.0}})
    assert line == "took 2 min: change check 2 min, goal check 5 s, daily view 5 s"


def test_a_day_with_no_part_timed_has_no_list():
    assert tick.timing_line({"total": 0.2, "parts": {}}) == "took under 1 s"


def test_the_snapshot_step_is_timed_and_kept_on_each_day_it_led_to(w, clock, monkeypatch):
    fk.write_day(w.root, DAY, errors=CALM)
    monkeypatch.setattr(tick, "days_to_tick", lambda ws: [DAY])

    def snap(ws, *, confirm, no_kube, out):
        clock[0] += 600.0          # ten minutes of reads
        return 0

    out: list[str] = []
    tick.run(w.root, confirm=True, snapshot_run=snap, at=AT, out=out.append)
    assert "Snapshot step took 10 min." in out
    run = tick.ticked(w.root)[DAY]["timings"]["run"]
    assert run == {"snapshot_step": 602.0, "days_in_run": 1}
    tick_line = next(line for line in out if line.startswith("Tick took "))
    # The rest: the 2 s before the days (the one-off fixes to old files).
    assert tick_line == ("Tick took 10 min: snapshot step 10 min, 1 day through the loop 24 s, "
                         "the rest 2 s.")


def test_with_no_day_to_go_through_the_tick_still_says_how_long_it_took(w, clock):
    def snap(ws, *, confirm, no_kube, out):
        return 0

    out: list[str] = []
    tick.run(w.root, confirm=True, snapshot_run=snap, at=AT, out=out.append)
    assert "Tick: no new day to go through." in out
    assert "Snapshot step took 2 s." in out
    assert any(line.startswith("Tick took ") and "0 days through the loop" in line
               for line in out)
