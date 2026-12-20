"""§13.3. `prune`, the one headroom command that deletes history.

Retention is counted in windows, not days. A dry run is the default and
must change nothing. With --apply, every table drops the same old windows,
the newest windows and other window lengths stay, and the counts it reports
are the rows it removed.
"""

from __future__ import annotations

import json

from detectors.headroom import headroom
from detectors.headroom.opportunities.base import DarkEntry

from .conftest import _rec, apply_run, widx_of

ENTRY = "HL-001-prefix-placement"
DARK = "HL-005-mfu-dark"
DAYS = [f"W24-202611{d:02d}" for d in range(1, 11)]   # ten 24-hour windows

TABLES = ("measurement", "dark_observation", "entry_event", "run",
          "window_coverage", "measurement_superseded")


def _fill(db) -> None:
    """Ten windows of data, one superseded measurement, a dark row and a
    pinned constant in the first and the last window."""
    for day in DAYS:
        apply_run(db, day, 1000.0, entry_id=ENTRY)
    # A rerun of the first window with new constants supersedes its row.
    apply_run(db, DAYS[0], 900.0, entry_id=ENTRY, cost_model_hash="h1")
    for day in (DAYS[0], DAYS[-1]):
        rec = _rec(day)
        run_id = db.start_run(rec)
        db.record_coverage(run_id, rec, "ok")
        db.record_dark(run_id, rec, DarkEntry(DARK, "MFU counters",
                                              detection="never increments"))
        db.record_pinned_constants(run_id, [{
            "key": "gpu_cost", "value": 1, "verified_on": "2026-11-01",
            "age_days": 1, "is_stale": False}])
        db.finish_run(run_id, "ok")


def _rows(db, table: str, window_hours: int = 24) -> list[int]:
    return sorted(int(r["window_index"]) for r in db.conn.execute(
        f"SELECT window_index FROM {table} WHERE window_hours = ?",
        (window_hours,)))


def _pinned(db) -> int:
    return int(db.conn.execute(
        "SELECT COUNT(*) AS n FROM pinned_constant_check").fetchone()["n"])


def test_an_empty_ledger_prunes_nothing(db):
    assert db.prune(3, dry_run=False) == {
        "cutoff_window": 0, "measurements": 0, "dark": 0, "events": 0,
        "runs": 0, "coverage": 0, "superseded": 0}


def test_a_dry_run_counts_and_deletes_nothing(db):
    _fill(db)
    before = {t: _rows(db, t) for t in TABLES}
    pinned = _pinned(db)

    counts = db.prune(3)

    cutoff = widx_of(DAYS[-1]) - 3
    assert counts["cutoff_window"] == cutoff
    assert counts["coverage"] == sum(1 for i in before["window_coverage"]
                                     if i < cutoff) == 6
    assert counts["superseded"] == 1
    assert counts["dark"] == 1
    assert counts["runs"] == sum(1 for i in before["run"] if i < cutoff)
    assert {t: _rows(db, t) for t in TABLES} == before
    assert _pinned(db) == pinned


def test_apply_drops_every_table_below_the_cutoff_and_keeps_the_rest(db):
    _fill(db)
    before = {t: _rows(db, t) for t in TABLES}
    cutoff = widx_of(DAYS[-1]) - 3

    counts = db.prune(3, dry_run=False)

    names = {"measurement": "measurements", "dark_observation": "dark",
             "entry_event": "events", "run": "runs",
             "window_coverage": "coverage",
             "measurement_superseded": "superseded"}
    for table, key in names.items():
        after = _rows(db, table)
        assert all(i >= cutoff for i in after), table
        # Everything at or after the cutoff stays, the cutoff window included.
        assert after == [i for i in before[table] if i >= cutoff], table
        assert counts[key] == len(before[table]) - len(after), table
    assert _rows(db, "window_coverage") == [widx_of(d) for d in DAYS[6:]]
    # The first window's pinned constants went with its runs; the last stay.
    assert _pinned(db) == 1


def test_apply_leaves_other_window_lengths_alone(db):
    _fill(db)
    apply_run(db, "W1-20261101T05", 10.0, entry_id=ENTRY, window_hours=1)
    hourly = {t: _rows(db, t, 1) for t in TABLES}

    db.prune(0, dry_run=False)

    assert {t: _rows(db, t, 1) for t in TABLES} == hourly
    assert _rows(db, "window_coverage") == [widx_of(DAYS[-1])]


def test_prune_cli_is_a_dry_run_unless_told_to_apply(db, capsys):
    _fill(db)
    state = str(db.state_dir)
    db.close()
    argv = ["--state", state, "--window-hours", "24", "prune",
            "--keep-windows", "3"]

    from detectors.headroom.state import Ledger

    assert headroom.main(argv) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True and dry["coverage"] == 6
    with Ledger(db.state_dir / "headroom_state.db") as ledger:
        assert len(_rows(ledger, "window_coverage")) == 10

    assert headroom.main(argv + ["--apply"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert done["dry_run"] is False and done["coverage"] == 6
    assert "WINDOWS, not days" in done["note"]
    with Ledger(db.state_dir / "headroom_state.db") as ledger:
        assert _rows(ledger, "window_coverage") == [widx_of(d) for d in DAYS[6:]]


def test_pruning_hourly_windows_keeps_every_daily_row(db):
    # Hourly window numbers are 24 times the daily ones, so an hourly cutoff
    # sits far above every daily window. A delete that forgot its
    # `window_hours = ?` would take all the daily history with it.
    _fill(db)
    apply_run(db, "W1-20261101T05", 10.0, entry_id=ENTRY, window_hours=1)
    apply_run(db, "W1-20261120T05", 10.0, entry_id=ENTRY, window_hours=1)
    daily = {t: _rows(db, t) for t in TABLES}
    pinned = _pinned(db)

    counts = db.prune(0, window_hours=1, dry_run=False)

    assert counts["cutoff_window"] == widx_of("W1-20261120T05", 1)
    assert counts["measurements"] == 1
    assert _rows(db, "window_coverage", 1) == [counts["cutoff_window"]]
    assert {t: _rows(db, t) for t in TABLES} == daily
    assert _pinned(db) == pinned
