"""The tick's snapshot step, split into its parts (issue #424): recording,
export, cluster config, verdict runs and the record. Made-up workspaces,
fakes and a made-up clock only: no cluster, no network, no program started."""
from __future__ import annotations

import json
from datetime import date

import pytest

import guide_fakes as gf
import phase3_fakes as fk
from ascender import tick, unattended
from ascender.collect import collect as coll
from ascender.recorder import daily as rdaily, lists, rawdata, record
from ascender.snapshot import daily, verdict as vd

from test_collect import FakeKubectl, answers
from test_snapshot_daily import (DAYS, NOW, _add_kube_block, fake_run_detect,  # noqa: F401
                                 run_env, ws)

AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
CALM = {"oak": (1e4, 5.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)}


@pytest.fixture
def clock(monkeypatch):
    """One made-up clock for the tick, the snapshot run and the recorder.
    It moves only when a fake step moves it."""
    now = [1000.0]

    def read() -> float:
        return now[0]
    for mod in (tick, daily, rdaily):
        monkeypatch.setattr(mod, "_clock", read)
    return now


def _slow(monkeypatch, obj, name, clock, seconds):
    real = getattr(obj, name)

    def call(*a, **kw):
        clock[0] += seconds
        return real(*a, **kw)
    monkeypatch.setattr(obj, name, call)


def test_a_confirmed_snapshot_run_says_how_long_each_part_took(ws, run_env, clock,
                                                               monkeypatch):
    _add_kube_block(ws)

    def run_daily(w, *, pause_s, out, timings):
        clock[0] += 200.0                        # the questions
        clock[0] += 100.0                        # the export, which the recorder times
        timings["export"] = timings.get("export", 0.0) + 100.0
        return run_env["record_fn"](w)
    monkeypatch.setattr(rdaily, "run_daily", run_daily)
    _slow(monkeypatch, coll, "collect", clock, 30.0)
    _slow(monkeypatch, vd, "run_verdict", clock, 5.0)
    _slow(monkeypatch, daily, "build_record", clock, 1.0)
    parts: dict[str, float] = {}
    lines: list[str] = []
    daily.run(ws, confirm=True, now=NOW, kube_runner=FakeKubectl(answers()),
              environ=run_env["env"], run_detect=fake_run_detect(), timings=parts,
              out=lines.append)
    assert parts == {"recording": 200.0, "export": 100.0, "cluster config": 30.0,
                     "verdict runs": 5.0 * len(DAYS), "the record": 1.0 * len(DAYS)}


def test_a_part_with_nothing_to_do_is_left_out(ws, run_env, clock):
    run_env["complete"].update(DAYS)
    for d in DAYS:                               # every day already has its verdict
        vd.run_verdict(ws, d, run_detect=fake_run_detect())
    parts: dict[str, float] = {}
    daily.run(ws, confirm=True, no_kube=True, now=NOW, record_fn=run_env["record_fn"],
              environ=run_env["env"], run_detect=fake_run_detect(), timings=parts,
              out=lambda line: None)
    assert parts == {"the record": 0.0}


def test_a_recording_handed_in_is_timed_as_recording(ws, run_env, clock):
    def record_fn(w):
        clock[0] += 50.0
        return run_env["record_fn"](w)
    parts: dict[str, float] = {}
    daily.run(ws, confirm=True, no_kube=True, now=NOW, record_fn=record_fn,
              environ=run_env["env"], run_detect=fake_run_detect(), timings=parts,
              out=lambda line: None)
    assert parts["recording"] == 50.0 and "export" not in parts


def test_without_timings_the_snapshot_run_is_as_before(ws, run_env, clock):
    rc = daily.run(ws, confirm=True, no_kube=True, now=NOW, record_fn=run_env["record_fn"],
                   environ=run_env["env"], run_detect=fake_run_detect(),
                   out=lambda line: None)
    assert rc == 0


def test_the_recorder_adds_its_export_time(tmp_path, clock, monkeypatch):
    w = tmp_path / "ws"
    (w / "snapshots").mkdir(parents=True)
    day = date(2026, 11, 17)
    done: set[date] = set()

    class Manifest:
        not_collected: list = []

    def export_days(ws, days, *, pause_s, out):
        clock[0] += 42.0
        done.update(days)
        return 0
    monkeypatch.setattr(rdaily, "days_due", lambda ws: [day])
    monkeypatch.setattr(rdaily, "day_complete", lambda ws, d: d in done)
    monkeypatch.setattr(rdaily, "_write_carry", lambda ws, d, out: None)
    monkeypatch.setattr(record, "ask_traffic_first", lambda d, ws, *, pause_s, out: None)
    monkeypatch.setattr(record, "record_day",
                        lambda d, ws, *, pause_s, out: (clock.__setitem__(0, clock[0] + 7.0),
                                                        Manifest())[1])
    monkeypatch.setattr(record, "probe_retention", lambda ws, *, pause_s, server_labels: None)
    monkeypatch.setattr(lists, "write_snapshot", lambda d, ws, det: None)
    monkeypatch.setattr(lists, "pools_left_out", lambda folder: {})
    monkeypatch.setattr(rawdata, "export_days", export_days)
    timings: dict[str, float] = {}
    assert rdaily.run_daily(w, out=lambda line: None, timings=timings) == 0
    assert timings == {"export": 42.0}
    # Without timings it runs as before.
    done.clear()
    assert rdaily.run_daily(w, out=lambda line: None) == 0


@pytest.fixture
def w(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return gf.Workspace(tmp_path / "ws")


def test_the_tick_keeps_and_prints_the_snapshot_steps_parts(w, clock, monkeypatch):
    fk.write_day(w.root, DAY, errors=CALM)
    monkeypatch.setattr(tick, "days_to_tick", lambda ws: [DAY])

    def snap(ws, *, confirm, no_kube, out, timings):
        clock[0] += 600.0
        timings.update({"recording": 360.0, "export": 180.0, "verdict runs": 45.0,
                        "the record": 15.0})
        return 0
    monkeypatch.setattr(daily, "run", snap)         # the real snapshot run's place
    out: list[str] = []
    tick.run(w.root, confirm=True, at=AT, out=out.append)
    assert ("Snapshot step took 10 min: recording 6 min, export 3 min, verdict runs 45 s, "
            "the record 15 s.") in out
    run = tick.ticked(w.root)[DAY]["timings"]["run"]
    assert run == {"snapshot_step": 600.0, "days_in_run": 1,
                   "snapshot_parts": {"recording": 360.0, "export": 180.0,
                                      "verdict runs": 45.0, "the record": 15.0}}


def test_a_tick_line_written_before_the_split_still_reads(w, clock, monkeypatch):
    fk.write_day(w.root, DAY, errors=CALM)
    old = {"snapshot_id": "2026-11-13", "problems": [],
           "timings": {"total": 20.0, "parts": {"busy periods": 2.0},
                       "run": {"snapshot_step": 602.0, "days_in_run": 1}}}
    p = tick.ticks_path(w.root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(old) + "\n")
    tick.run(w.root, snapshots=[DAY], at=AT, out=lambda line: None)
    rows = tick.ticked(w.root)
    assert rows["2026-11-13"] == old and DAY in rows
