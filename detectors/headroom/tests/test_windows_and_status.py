"""§14.6. Observation windows, and the advisory-only `status` command.

Two subjects, one theme: the ledger must be safe to invoke on an irregular,
caller-chosen schedule. Everything here protects that property.

The window design is what makes it true. The ledger is keyed on DATA TIME —
the instant the queries evaluated at — not on run time and not on calendar
days. Five runs in one afternoon are ONE observation, so an eager caller
cannot age an entry into "90 windows and nobody acted". A week with no runs
is a week of GAPS, so a lazy caller does not accumulate a week of zeros that
would close every entry as solved.

And `status` is the other half. It exists so a caller can ask "would a run
tell me anything new?" without paying for a run. That only works if it is
genuinely cheap and genuinely inert: no model executes, no row is written,
and its `recommend` field is a hint that nothing in this package reads.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys

import pytest

from .conftest import (
    CLUSTER_FILE, PKG, apply_run, coverage_state_of, current_value, fetch, open_entry,
    package_py_files, row_count, skip_window, state_of, widx_of, write_cluster,
)


# ─────────────────────────────────────────────────────────────────────────────
# A burst of runs is one observation.
# ─────────────────────────────────────────────────────────────────────────────

def test_two_runs_in_one_window_count_once(db):
    """The property the whole design exists for.

    A caller that invokes the tool twice in an afternoon has not observed
    the cluster twice. If it counted twice, an agent with a tight loop could
    manufacture the three consecutive data windows needed to close an entry
    out of a single afternoon's data, and the ledger would report a problem
    solved on the strength of one observation.
    """
    apply_run(db, "W24-20261110", 7.89, at="2026-11-10T06:00:00Z")
    apply_run(db, "W24-20261110", 8.10, at="2026-11-10T18:00:00Z")

    row = db.window_row(24, widx_of("W24-20261110"))
    cov = (row["state"], int(row["run_count"]), int(row["superseded_count"]))
    assert cov == ("data", 2, 1), (
        f"got {cov}; two runs in one window must be one window with "
        f"run_count 2 and one superseded measurement"
    )

    # One measurement survives, and it is the later one. Last write wins.
    assert row_count(db, "window_coverage") == 1
    live = db.conn.execute(
        "SELECT COUNT(*) FROM measurement WHERE window_index = ?",
        (widx_of("W24-20261110"),)).fetchone()[0]
    assert live == 1
    assert current_value(db, "HL-001-prefix-placement") == pytest.approx(8.10)

    # The replaced row is preserved, with its old value and a reason code.
    sup = db.conn.execute(
        "SELECT * FROM measurement_superseded").fetchall()
    assert len(sup) == 1
    assert sup[0]["old_value"] == pytest.approx(7.89), (
        "the displaced measurement must be kept verbatim. Overwriting is a "
        "decision a reader may want to audit."
    )
    # A reason CODE, not free text: a reader needs to tell "someone corrected
    # a constant" from "someone re-ran the same thing" without parsing prose.
    assert sup[0]["superseded_reason"] == "rerun_same_inputs", (
        f"got {sup[0]['superseded_reason']!r}; nothing changed between these "
        f"two runs, so the honest code is rerun_same_inputs"
    )


def test_same_window_double_insert_is_rejected_by_sqlite(db):
    """The guarantee is in the schema, not in the upsert code path.

    `upsert_measurement` is careful. But a second code path, a migration, or a
    hand-written INSERT during an incident would not be. UNIQUE makes two
    measurements in one window unrepresentable regardless of who is asking.
    """
    apply_run(db, "W24-20261110", 7.89)
    row = db.conn.execute(
        "SELECT * FROM measurement WHERE window_index = ?",
        (widx_of("W24-20261110"),)).fetchone()

    cols = [k for k in row.keys() if k != "measurement_id"]
    sql = (f"INSERT INTO measurement ({', '.join(cols)}) "
           f"VALUES ({', '.join('?' * len(cols))})")
    with pytest.raises(sqlite3.IntegrityError) as exc:
        db.conn.execute(sql, [row[c] for c in cols])
    assert "unique" in str(exc.value).lower()


def test_a_burst_of_five_runs_cannot_age_or_close_an_entry(db):
    """Aging counts windows with data. Not runs. Not days. Not invocations.

    This is the adversarial version: a caller that wants the entry closed and
    runs the tool as fast as it can. Five runs in one window leaves the entry
    exactly as un-aged as one run would, and close-out needs three separate
    DATA windows that one afternoon cannot supply.
    """
    for hour in (2, 6, 10, 14, 18):
        apply_run(db, "W24-20261110", 1.0,
                  at=f"2026-11-10T{hour:02d}:00:00Z")

    row = fetch(db, "HL-001-prefix-placement")
    assert int(row["observed_windows"]) == 1, (
        f"five runs produced {row['observed_windows']} observations"
    )
    assert int(row["age_windows"]) == 0
    assert int(row["consecutive_data_windows_below"]) <= 1
    assert row["status"] == "open", (
        "an entry must not close on the strength of one window's data, no "
        "matter how many times that window was measured"
    )
    assert row_count(db, "window_coverage") == 1


def test_window_id_comes_from_query_end_not_from_process_start(db):
    """A run started at 23:58 whose queries evaluate at 00:30 is NEXT window.

    Its data is next window's data, so that is where it belongs. Keying on
    process start would file a reading under a window whose data it does not
    describe, and a long-running process would file it under a window that
    ended before the queries even ran.
    """
    from detectors.headroom.windows import window_id, window_index
    from datetime import datetime, timezone

    start_of_process = datetime(2026, 11, 12, 23, 58, tzinfo=timezone.utc)
    query_end = datetime(2026, 11, 13, 0, 30, tzinfo=timezone.utc)

    assert window_id(window_index(start_of_process, 24), 24) == "W24-20261112"
    assert window_id(window_index(query_end, 24), 24) == "W24-20261113"

    # And the run lands where query_end says, via the real path.
    apply_run(db, "W24-20261113", 5.0, at="2026-11-13T00:30:00Z")
    assert coverage_state_of(db, "W24-20261113") == "data"
    assert coverage_state_of(db, "W24-20261112") in (None, "gap")

    row = db.conn.execute(
        "SELECT query_end, window_id FROM measurement").fetchone()
    assert row["window_id"] == "W24-20261113"
    assert "2026-11-13" in str(row["query_end"])


def test_window_id_encodes_its_own_length(db):
    """A 6-hour window id can never be mistaken for a 24-hour one.

    Window indices are relative to window_hours, so index 20769 means two
    different instants at 24h and at 6h. If the id did not carry the length,
    a config change from 24 to 6 would silently merge two incompatible
    histories into one series.
    """
    from detectors.headroom.windows import window_id, window_index
    from datetime import datetime, timezone

    noon = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    assert window_id(window_index(noon, 24), 24) == "W24-20261112"
    assert window_id(window_index(noon, 6), 6) == "W6-20261112T12"

    # Ids are also sortable within a length, which is what every ORDER BY in
    # the schema relies on for "most recent window".
    ids = [window_id(window_index(noon, 24) + n, 24) for n in range(3)]
    assert ids == sorted(ids)

    # The two histories do not collide in the state table: window_hours is
    # part of the key everywhere.
    apply_run(db, "W24-20261112", 1.0, window_hours=24)
    apply_run(db, "W6-20261112T12", 2.0, window_hours=6)
    assert row_count(db, "window_coverage") == 2
    assert row_count(db, "measurement") == 2


# ─────────────────────────────────────────────────────────────────────────────
# A gap is not a zero. The single most dangerous confusion in the design.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_gap_does_not_trigger_close_out(db):
    """Three windows of silence must not look like three windows of success.

    Close-out needs three consecutive DATA windows below the threshold. If
    gaps counted, a tool nobody invoked for three days would report every
    entry as resolved — the exact opposite of what happened.
    """
    open_entry(db, "HL-001-prefix-placement", baseline=16_302_000.0,
               first_seen_window="W24-20261105")
    for window in ("W24-20261106", "W24-20261107", "W24-20261108"):
        skip_window(db, window)

    assert state_of(db, "HL-001-prefix-placement") == "open"
    row = fetch(db, "HL-001-prefix-placement")
    assert int(row["consecutive_data_windows_below"]) == 0, (
        "a gap must neither extend nor seed the below-threshold streak"
    )
    assert row["close_reason"] in (None, ""), "nothing may have closed"


def test_a_gap_is_materialized_not_inferred(db):
    """The gap is a ROW saying "no run landed here", not an absent row.

    Inferred absence is indistinguishable from a window that has not happened
    yet, from a pruned window, and from a bug that dropped the insert. A
    stored row with a state and a reason can be read, counted, and explained.
    """
    apply_run(db, "W24-20261108", 7.0)
    apply_run(db, "W24-20261112", 7.0)      # four days later

    rows = {r["window_id"]: r for r in db.conn.execute(
        "SELECT * FROM window_coverage WHERE window_hours = 24 "
        "ORDER BY window_index").fetchall()}
    assert set(rows) == {
        "W24-20261108", "W24-20261109", "W24-20261110", "W24-20261111",
        "W24-20261112"}, f"gaps were not backfilled: {sorted(rows)}"

    for wid in ("W24-20261109", "W24-20261110", "W24-20261111"):
        assert rows[wid]["state"] == "gap"
        assert rows[wid]["run_id"] is None
        assert int(rows[wid]["run_count"]) == 0
        assert rows[wid]["state_reason"], (
            f"{wid} is a gap with no stated reason; a reader cannot tell a "
            f"gap from a bug without one"
        )


def test_a_gap_is_never_rendered_as_a_zero_in_the_trend(db):
    """The view a consumer plots must make the hole visible.

    A LEFT JOIN from coverage gives a gap window a row with a NULL value. A
    chart library draws NULL as a break in the line and 0 as a cliff. Those
    are opposite claims about the cluster, and only one of them is true.
    """
    apply_run(db, "W24-20261108", 7.89)
    skip_window(db, "W24-20261109")
    apply_run(db, "W24-20261110", 7.50)

    rows = [dict(r) for r in db.conn.execute(
        "SELECT * FROM v_entry_trend_with_gaps WHERE window_hours = 24 "
        "ORDER BY window_index").fetchall()]
    by_window = {r["window_id"]: r for r in rows}

    assert by_window["W24-20261109"]["state"] == "gap"
    assert by_window["W24-20261109"]["value"] is None, (
        f"the gap window carries value "
        f"{by_window['W24-20261109']['value']!r}. It must be NULL."
    )
    assert by_window["W24-20261108"]["value"] == pytest.approx(7.89)
    assert by_window["W24-20261110"]["value"] == pytest.approx(7.50)

    # Nothing anywhere in the trend is a zero that came from an absent run.
    assert not [r for r in rows
                if r["state"] != "data" and r["value"] == 0.0]


# ─────────────────────────────────────────────────────────────────────────────
# `contaminated`: distinct from `gap`, and never a data window showing zero.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_contaminated_window_is_treated_as_a_gap_not_as_a_zero(db):
    """A scraping outage drives every counter toward zero.

    If that were stored as a data window with a low value, three outages in a
    row would close every entry in the ledger as solved. So contamination is
    not evidence. But it stays a distinct state from `gap`, because the human
    fix differs: a gap means "run the tool", contaminated means "fix your
    scraping".
    """
    from detectors.headroom.windows import coverage_state

    assert coverage_state("ok", "ok") == "data"
    assert coverage_state("untrusted", "ok") == "contaminated"
    assert coverage_state("ok", "failed") == "contaminated"

    open_entry(db, "HL-001-prefix-placement", baseline=16_302_000.0,
               first_seen_window="W24-20261105")
    for window in ("W24-20261106", "W24-20261107", "W24-20261108"):
        apply_run(db, window, 0.0, data_trust="untrusted")
        assert coverage_state_of(db, window) == "contaminated"

    assert state_of(db, "HL-001-prefix-placement") == "open", (
        "three contaminated windows closed an entry. Near-zero readings from "
        "a broken scrape are the signature of an outage, not of a fix."
    )
    row = fetch(db, "HL-001-prefix-placement")
    assert int(row["consecutive_data_windows_below"]) == 0

    # And it counts as a gap for aging/coverage, while remaining its own state.
    cov = db.coverage_summary(24)
    assert cov["data"] == 0
    assert cov["contaminated"] >= 3
    assert cov["sufficient"] is False


def test_a_contaminated_run_cannot_overwrite_good_data(db):
    """Last-write-wins applies only among trustworthy writes.

    Otherwise a single bad scrape at the end of a window would erase the good
    measurement taken earlier in it, and the ledger would lose data it had
    already collected correctly.
    """
    from detectors.headroom.windows import should_overwrite

    assert should_overwrite("data", "data") is True
    assert should_overwrite("data", "contaminated") is False
    assert should_overwrite("contaminated", "data") is True
    assert should_overwrite("gap", "data") is True

    apply_run(db, "W24-20261110", 7.89, at="2026-11-10T06:00:00Z")
    apply_run(db, "W24-20261110", 0.01, at="2026-11-10T18:00:00Z",
              data_trust="untrusted")

    assert coverage_state_of(db, "W24-20261110") == "data", (
        "a contaminated run downgraded a good window"
    )
    kept = db.conn.execute(
        "SELECT value FROM measurement WHERE window_index = ?",
        (widx_of("W24-20261110"),)).fetchone()
    assert kept["value"] == pytest.approx(7.89), "the history was corrupted"

    # And the LIVE value too, which is a separate store and the one a reader
    # actually sees. Refusing the measurement row protects the trend; this
    # assertion is what protects the headline. They are easy to get out of
    # step, because the refusal happens in one method and the live value is
    # written by another.
    assert current_value(db, "HL-001-prefix-placement") == pytest.approx(
        7.89), "the refused measurement still moved entry_state.current_value"

    # The refusal is in the event log, so an operator can see it happened.
    refusals = db.conn.execute(
        "SELECT * FROM entry_event WHERE event_type = 'overwrite_refused'"
    ).fetchall()
    assert len(refusals) == 1
    assert refusals[0]["detail"]

    # The run itself is still counted. It happened; it just does not get to
    # change what the window says.
    row = db.window_row(24, widx_of("W24-20261110"))
    assert int(row["run_count"]) == 2
    assert int(row["superseded_count"]) == 0


def test_good_data_upgrades_a_contaminated_window(db):
    """The other direction, which must work, or contamination is permanent.

    A window whose first run hit a broken scrape is not lost. A later run in
    the same window with trustworthy data replaces it and the window becomes
    evidence.
    """
    apply_run(db, "W24-20261110", 0.01, at="2026-11-10T06:00:00Z",
              data_trust="untrusted")
    assert coverage_state_of(db, "W24-20261110") == "contaminated"

    apply_run(db, "W24-20261110", 7.89, at="2026-11-10T18:00:00Z")
    assert coverage_state_of(db, "W24-20261110") == "data"
    assert current_value(db, "HL-001-prefix-placement") == pytest.approx(7.89)

    row = db.window_row(24, widx_of("W24-20261110"))
    assert row["data_trust"] == "ok"
    assert row["state_reason"], "the upgrade must be explained in the row"


# ─────────────────────────────────────────────────────────────────────────────
# Thin coverage is a judgement, reported as such.
# ─────────────────────────────────────────────────────────────────────────────

def test_thin_coverage_reports_as_thin_rather_than_as_a_conclusion(db):
    """Two data windows is not enough to judge, and the ledger says so.

    The alternative — judging anyway — produces a confident verdict from two
    data points, which is exactly the kind of number this package exists to
    refuse.
    """
    from detectors.headroom.windows import MIN_WINDOWS_TO_JUDGE, judge_coverage

    assert MIN_WINDOWS_TO_JUDGE == 3

    thin = judge_coverage(["data", "gap", "data", "gap", "gap", "gap"])
    assert thin["data"] == 2
    assert thin["sufficient"] is False

    enough = judge_coverage(["data", "data", "data", "gap", "gap", "gap"])
    assert enough["sufficient"] is True

    apply_run(db, "W24-20261111", 7.89)
    apply_run(db, "W24-20261112", 7.50)
    cov = db.coverage_summary(24)
    assert cov["sufficient"] is False
    assert cov["data"] == 2
    assert fetch(db, "HL-001-prefix-placement")["judgement"] == (
        "insufficient_coverage")


def test_thin_coverage_blocks_close_out(db):
    """An entry cannot be declared solved on coverage too thin to judge.

    Closing is the ledger's strongest claim: "this is no longer true". It is
    gated on having enough observations to say so.
    """
    open_entry(db, "HL-003-request-waste", baseline=100.0,
               first_seen_window="W24-20261109")
    apply_run(db, "W24-20261110", 1.0, entry_id="HL-003-request-waste")
    apply_run(db, "W24-20261111", 1.0, entry_id="HL-003-request-waste")

    assert state_of(db, "HL-003-request-waste") == "open"
    row = fetch(db, "HL-003-request-waste")
    assert row["judgement"] == "insufficient_coverage"

    # Now give it the third sub-threshold data window, which is what would
    # close it if coverage were not the blocker. Coverage is still thin
    # (3 of 7 is the threshold, but the entry was first seen earlier and the
    # gaps count), so instead of closing, the ledger records WHY in the event
    # log. A silent non-close would be indistinguishable from a bug.
    apply_run(db, "W24-20261112", 1.0, entry_id="HL-003-request-waste")
    row = fetch(db, "HL-003-request-waste")
    if row["status"] == "open" and int(row["consecutive_data_windows_below"]) >= 3:
        blocked = db.conn.execute(
            "SELECT * FROM entry_event WHERE entry_id = ? "
            "AND event_type = 'coverage_insufficient'",
            ("HL-003-request-waste",)).fetchall()
        assert blocked, (
            "the entry hit the close threshold and did not close, and nothing "
            "in the ledger says why. A human cannot act on that."
        )
        assert blocked[-1]["detail"]


def test_a_long_pause_relabels_nothing(db):
    """Coming back after a month does not rewrite what was already observed.

    The entry's recorded history is a sequence of observations. A pause adds
    gaps to that sequence; it does not retroactively change the readings
    taken before it, and it does not change the entry's status by itself.
    """
    apply_run(db, "W24-20261001", 7.89, at="2026-10-01T12:00:00Z")
    before = fetch(db, "HL-001-prefix-placement")
    assert int(before["observed_windows"]) == 1

    apply_run(db, "W24-20261112", 7.50, at="2026-11-12T12:00:00Z")
    after = fetch(db, "HL-001-prefix-placement")

    # The original measurement is untouched.
    first = db.conn.execute(
        "SELECT value, tier FROM measurement WHERE window_id = ?",
        ("W24-20261001",)).fetchone()
    assert first["value"] == pytest.approx(7.89)

    # Age grew by the elapsed windows; observations grew by exactly one.
    assert int(after["observed_windows"]) == 2
    assert int(after["age_windows"]) == (
        widx_of("W24-20261112") - widx_of("W24-20261001"))
    assert int(after["gap_windows_since_first_seen"]) == (
        int(after["age_windows"]) - 2 + 1)
    assert after["status"] == "open"


def test_insufficient_coverage_is_a_judgement_not_a_status(db):
    """The distinction keeps "we do not know" out of the lifecycle.

    `status` says what the entry IS (open / closed / dark). `judgement` says
    how much confidence the coverage supports. Collapsing them would make
    "not enough data" a terminal state an entry has to be rescued from,
    rather than a property that resolves itself when the next run lands.
    """
    valid_status = {"open", "closed", "dark", "suppressed"}

    open_entry(db, "HL-002-prefill-kv-imbalance", baseline=7.89,
               first_seen_window="W24-20261111")
    apply_run(db, "W24-20261112", 7.89,
              entry_id="HL-002-prefill-kv-imbalance")

    row = fetch(db, "HL-002-prefill-kv-imbalance")
    assert row["status"] in valid_status
    assert row["status"] != "insufficient_coverage"
    assert row["judgement"] == "insufficient_coverage"

    # The schema enforces it, so the two vocabularies cannot be mixed up by a
    # future caller either.
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            "UPDATE entry_state SET status = 'insufficient_coverage' "
            "WHERE entry_id = ?", ("HL-002-prefill-kv-imbalance",))


# ─────────────────────────────────────────────────────────────────────────────
# `status` is advisory only. It must not be able to do the real work.
# ─────────────────────────────────────────────────────────────────────────────

def _status(state_dir, *extra, offline=True):
    """Run `status` in-process and return (exit_code, parsed json)."""
    from detectors.headroom import headroom

    argv = ["--state", str(state_dir), "status", "--json", "--cluster", str(CLUSTER_FILE)]
    if offline:
        argv.append("--offline")
    argv.extend(extra)
    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = headroom.main(argv)
    return code, json.loads(buf.getvalue())


def test_status_executes_no_opportunity_model(state_dir, monkeypatch):
    """Booby-trap every model's entry point and confirm none is reached.

    Checking the output for absent numbers would not prove this: a model
    could run, cost a hundred queries, and have its result discarded. The
    only convincing test is to make execution itself fail.
    """
    from .conftest import opportunity_modules

    def booby_trap(*args, **kwargs):
        raise AssertionError(
            "status executed an opportunity model. It is advisory: it must "
            "cost roughly nothing and must never produce a measurement."
        )

    for name, module in opportunity_modules().items():
        monkeypatch.setattr(module, "run", booby_trap)

    code, payload = _status(state_dir)
    assert code in (0, 20, 21, 23, 5)
    assert payload["measured_anything"] is False
    assert payload["is_advisory_only"] is True


def test_status_writes_no_rows_anywhere_including_run(state_dir):
    """Not even a `run` row. §13.4.

    A run row is the ledger's record that an observation was attempted. If
    `status` wrote one, a caller polling status would manufacture attempt
    history, and `last_run()` — which close-out blocking reads — would start
    reflecting status calls instead of measurements.
    """
    from detectors.headroom.state import Ledger

    db_path = state_dir / "headroom_state.db"
    ledger = Ledger(db_path)
    tables = [r[0] for r in ledger.conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'").fetchall()]
    before = {t: int(ledger.conn.execute(
        f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}
    ledger.close()

    mtime_before = db_path.stat().st_mtime_ns

    for _ in range(3):
        code, payload = _status(state_dir)
        assert payload["wrote_anything"] is False

    ledger = Ledger(db_path)
    after = {t: int(ledger.conn.execute(
        f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}
    ledger.close()

    assert after == before, (
        f"status changed row counts: "
        f"{ {t: (before[t], after[t]) for t in tables if before[t] != after[t]} }"
    )
    assert before["run"] == after["run"] == 0, "status wrote a run row"
    assert db_path.stat().st_mtime_ns == mtime_before, (
        "the database file was modified by a status call"
    )


def test_status_does_not_import_any_opportunity_model(state_dir):
    """The structural version of the rule, not the behavioural one.

    Monkeypatching proves the models were not CALLED this time. Import
    absence proves they cannot be called at all without someone first adding
    an import — a change that shows up in review. Checked in a subprocess
    because this process has already imported them.

    `opportunities.base` IS loaded, and that is deliberate rather than a leak:
    it holds the Opportunity/DarkEntry/GuardResult dataclasses, which `state`
    and `guards` need in order to read rows back. It contains no query, no
    metric name, and no model. The five MODEL modules are the ones that cost
    something, and none of them may appear.
    """
    root = str(PKG.parents[1])      # the checkout: `detectors` is importable from it
    script = (
        "import sys, json\n"
        f"sys.path.insert(0, {root!r})\n"
        "from detectors.headroom import headroom\n"
        "headroom.main(['--state', " + repr(str(state_dir))
        + ", 'status', '--json', '--offline', '--cluster', "
        + repr(str(CLUSTER_FILE)) + "])\n"
        "mods = sorted(m for m in sys.modules if 'opportunit' in m)\n"
        "sys.stderr.write(json.dumps(mods))\n"
    )
    proc = subprocess.run([sys.executable, "-c", script],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode in (0, 20, 21, 23, 5), proc.stderr
    imported = json.loads(proc.stderr.strip().splitlines()[-1])

    models = {"prefill_kv_imbalance", "prefix_placement", "nixl_expiry",
              "request_waste", "dark_instrumentation"}
    offending = [m for m in imported if m.split(".")[-1] in models]
    assert offending == [], (
        f"a status call imported {offending}. Importing a model is one line "
        f"away from running one."
    )
    assert set(imported) <= {"detectors.headroom.opportunities",
                             "detectors.headroom.opportunities.base"}, (
        f"status pulled in more of the opportunities package than the "
        f"dataclasses: {imported}"
    )

    # And the models really are importable in that subprocess — otherwise the
    # assertion above would pass because of a broken sys.path rather than
    # because of the design.
    check = subprocess.run(
        [sys.executable, "-c",
         f"import sys; sys.path.insert(0, {root!r});"
         " import detectors.headroom.opportunities.prefix_placement; print('ok')"],
        capture_output=True, text=True, timeout=120)
    assert check.stdout.strip() == "ok", check.stderr


def test_status_offline_makes_no_network_call_at_all(state_dir, monkeypatch):
    """`--offline` means zero reads, not "reads that are allowed to fail".

    A caller with no network path to the metrics backend still wants the
    coverage picture out of SQLite. The flag has to be a real short-circuit,
    or that caller gets a five-second timeout instead of an answer.
    """
    from detectors.headroom import promql

    def boom(*args, **kwargs):
        raise AssertionError("status --offline touched the network")

    monkeypatch.setattr(promql, "raw_get", boom)
    monkeypatch.setattr(promql, "instant", boom, raising=False)

    code, payload = _status(state_dir)
    assert payload["prometheus"]["checked"] is False
    assert payload["prometheus"]["reachable"] is None, (
        "unchecked must render as None, never as False. False is a claim."
    )


def test_status_makes_at_most_one_light_probe_when_online(state_dir,
                                                          monkeypatch):
    """Online, it is still cheap: a health check and one `up` timestamp.

    Neither is an opportunity query. The point of the limit is that a caller
    can poll status without putting load on the metrics backend — if status
    cost the same as a run, nobody would use it and everybody would just run.
    """
    from detectors.headroom import promql

    calls: list[str] = []

    class FakeResp:
        status_code = 200

        @staticmethod
        def json():
            return {"data": {"result": [
                {"value": [0, str(__import__("time").time())]}]}}

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        if params:
            calls.append(params["query"])
        return FakeResp()

    monkeypatch.setattr(promql, "raw_get", fake_get)
    code, payload = _status(state_dir, offline=False)

    urls = [c for c in calls if c.startswith("http")]
    assert len(urls) <= 2, f"status made {len(urls)} HTTP calls: {urls}"
    assert all(u.endswith("/api/v1/query") for u in urls)
    queries = [c for c in calls if not c.startswith("http")]
    for q in queries:
        for banned in ("increase(", "histogram_quantile", "absent_over_time",
                       "llm_d_epp_prefix", "vllm:"):
            assert banned not in q, (
                f"status issued {q!r}, which is model work, not a probe"
            )
    assert payload["prometheus"]["checked"] is True


def test_recommend_is_only_a_hint_and_nothing_reads_it(state_dir):
    """Written, never read. §13.4.

    The field exists so a caller can see the package's own read of the
    situation. It must not become a control signal: nothing here queues,
    remembers, or acts on it, and the payload says so in words rather than
    leaving the reader to assume.
    """
    code, payload = _status(state_dir)
    assert payload["recommend"] in ("run", "no_new_data", "blocked")
    assert payload["recommend_reason"]
    assert "hint" in payload["recommend_is_a_hint"].lower()
    assert "ignore" in payload["recommend_is_a_hint"].lower()

    # Nothing in the package BRANCHES on the field. Printing it is fine — the
    # whole point is that a human or a calling agent can read it. What must
    # not exist is `if recommend == "run": ...`, because that is the line
    # where an advisory hint becomes a control signal and the package starts
    # deciding its own schedule.
    import ast

    branchers: list[str] = []
    for path in package_py_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.If, ast.While, ast.IfExp)):
                continue
            test_src = ast.dump(node.test)
            if "'recommend'" in test_src or '"recommend"' in test_src:
                branchers.append(f"{path.name}:{node.lineno}")
            # Also catch a local variable named `recommend` being tested.
            for sub in ast.walk(node.test):
                if isinstance(sub, ast.Name) and sub.id == "recommend":
                    branchers.append(f"{path.name}:{node.lineno}")
    assert not branchers, (
        f"something branches on `recommend`: {branchers}. It is advisory; a "
        f"consumer of it inside the package would make it a scheduler."
    )
    # No while-loop exists at all, so it cannot be polled on either.
    for path in package_py_files():
        for node in ast.walk(ast.parse(path.read_text())):
            assert not isinstance(node, ast.While), (
                f"{path.name}:{node.lineno} contains a while loop. There is "
                f"no legitimate reason for one here, and a polling loop is "
                f"exactly what it would become."
            )

    # Repeated status calls do not converge on anything or change their mind:
    # the verdict is a pure function of stored state plus the probe.
    again = _status(state_dir)[1]
    assert again["recommend"] == payload["recommend"]


def test_status_and_run_exit_codes_are_disjoint(state_dir):
    """A caller that muddles them must still not be able to misread one.

    The shared table in CONVENTIONS §9: `run` uses 0, 2-5 and 10 (1 is a
    crash, never returned on purpose). `status` verdicts use 0 and 20-23.
    The only shared verdict value is 0, which means the same thing in both
    ("it worked"). Status failing to read its own state uses the shared
    state-error code 5, which means the same thing in both too.
    """
    from detectors.headroom import headroom

    run_codes = {headroom.EXIT_OK, headroom.EXIT_PROM_UNREACHABLE,
                 headroom.EXIT_REPLAY_MISMATCH, headroom.EXIT_CONFIG,
                 headroom.EXIT_PREFLIGHT, headroom.EXIT_STATE}
    status_codes = {headroom.STATUS_RUN, headroom.STATUS_NO_NEW_DATA,
                    headroom.STATUS_UNREACHABLE, headroom.STATUS_BLOCKED}

    assert headroom.EXIT_CONFIG == 2
    assert headroom.EXIT_PREFLIGHT == 3
    assert headroom.EXIT_PROM_UNREACHABLE == 4
    assert headroom.EXIT_STATE == 5
    assert headroom.EXIT_REPLAY_MISMATCH == 10
    assert run_codes == {0, 2, 3, 4, 5, 10}
    assert 1 not in run_codes, "1 is Python's crash code, never on purpose"
    assert status_codes == {0, 20, 21, 23}
    assert run_codes & status_codes == {0}
    assert headroom.STATUS_BROKEN == headroom.EXIT_STATE


def test_blocked_is_distinguishable_from_nothing_to_do(state_dir):
    """23 and 20 are different situations needing different responses.

    "This window is already measured" means wait. "Close-out is blocked
    because scraping is stale" means go fix something. A single non-zero code
    for both would make the difference invisible to any automation.
    """
    from detectors.headroom.state import Ledger

    # An empty ledger says RUN, not blocked. Thin coverage blocks RESOLUTION
    # (close-out), never the run itself: a caller that reads "blocked" as "do
    # not run" would stop the ledger from ever getting off the ground. Same
    # rule as peer-group (CONVENTIONS.md).
    code, payload = _status(state_dir)
    assert code == 0 and payload["recommend"] == "run"
    assert "coverage" in payload["closeout_blocked_reason"].lower()
    assert "Running adds an observation" in payload["recommend_reason"]

    # Three good windows: coverage is sufficient and the current window is
    # unmeasured, so a run would add a new observation.
    ledger = Ledger(state_dir / "headroom_state.db")
    try:
        for window, day in (("W24-20261110", 10), ("W24-20261111", 11),
                            ("W24-20261112", 12)):
            apply_run(ledger, window, 7.89, at=f"2026-11-{day}T12:00:00Z")
    finally:
        ledger.close()

    code, payload = _status(state_dir, "--at", "2026-11-13T12:00:00Z")
    assert code == 0, f"expected STATUS_RUN, got {code}: {payload['recommend_reason']}"
    assert payload["recommend"] == "run"
    assert payload["closeout_blocked"] is False
    assert payload["already_measured_this_window"] is False

    # Ask about a window that IS already measured: a run would supersede, not
    # add. Nothing would age and nothing would close.
    code, payload = _status(state_dir, "--at", "2026-11-12T16:00:00Z")
    assert code == 20, f"expected STATUS_NO_NEW_DATA, got {code}"
    assert payload["recommend"] == "no_new_data"
    assert payload["already_measured_this_window"] is True
    assert "SUPERSEDE" in payload["recommend_reason"]
    assert payload["runs_in_current_window"] == 1

    # Contaminate the latest run: now it is blocked, which is a different
    # verdict with a different fix. 20 says wait; 23 says go fix something.
    ledger = Ledger(state_dir / "headroom_state.db")
    try:
        apply_run(ledger, "W24-20261113", 7.89, at="2026-11-13T12:00:00Z",
                  data_trust="untrusted")
    finally:
        ledger.close()

    code, payload = _status(state_dir, "--at", "2026-11-14T12:00:00Z")
    assert code == 23, f"expected STATUS_BLOCKED, got {code}"
    assert payload["recommend"] == "blocked"
    assert payload["closeout_blocked"] is True
    assert payload["closeout_blocked_reason"]
    assert code != 20, "blocked must not be reported as nothing-to-do"


def test_closeout_stays_blocked_while_stale_endpoints_are_nonzero(state_dir):
    """The specific condition §8 names, checked end to end.

    `llm_d_epp_flow_control_stale_endpoints` above zero means routing
    decisions were made against an out-of-date view of the fleet. Every
    EPP-derived number in that window inherits the doubt, so the window
    cannot be the one that closes an entry.
    """
    from detectors.headroom import guards
    from detectors.headroom.state import Ledger

    # The gauge has two thresholds, and both block close-out. Zero is the
    # only reading that does not. Note the trap the name sets: this metric
    # sounds like a capacity signal and is not — non-zero means telemetry
    # SCRAPING is behind, so the right response is to distrust the data, not
    # to file a headroom entry.
    assert guards.classify_data_trust(0.0)["data_trust"] == "ok"
    assert guards.classify_data_trust(0.0)["blocks_close_out"] is False
    assert guards.classify_data_trust(4.0)["data_trust"] == "degraded"
    assert guards.classify_data_trust(4.0)["blocks_close_out"] is True
    assert guards.classify_data_trust(9.0)["data_trust"] == "untrusted"
    assert guards.classify_data_trust(9.0)["blocks_close_out"] is True
    # Unreadable is degraded, never assumed healthy.
    assert guards.classify_data_trust(None)["blocks_close_out"] is True

    ledger = Ledger(state_dir / "headroom_state.db")
    try:
        open_entry(ledger, "HL-001-prefix-placement", baseline=16_302_000.0,
                   first_seen_window="W24-20261109")
        for window, day in (("W24-20261110", 10), ("W24-20261111", 11),
                            ("W24-20261112", 12)):
            apply_run(ledger, window, 1.0, stale_endpoints=4.0,
                      at=f"2026-11-{day}T12:00:00Z")
        assert state_of(ledger, "HL-001-prefix-placement") == "open", (
            "three near-zero readings taken while scraping was behind closed "
            "the entry. That is the outage signature, not a fix."
        )
    finally:
        ledger.close()

    code, payload = _status(state_dir, "--at", "2026-11-13T12:00:00Z")
    assert code == 23
    reason = payload["closeout_blocked_reason"]
    # `degraded`, not `untrusted`: 4 is below the untrusted threshold of 5.
    # Status must report the SAME verdict `run` would act on, which means it
    # has to read blocks_close_out and not just test for the worst state.
    assert "degraded" in reason, reason
    assert "stale_endpoints" in reason, reason


def test_status_reports_every_field_a_caller_needs(state_dir):
    """§13.4's payload, pinned. A caller should never need to compute.

    "The package computes every number" applies to status too: if a caller
    had to derive "how many of the last seven windows have data" from the
    recent list, two callers would derive it two different ways.
    """
    from detectors.headroom.state import Ledger

    ledger = Ledger(state_dir / "headroom_state.db")
    try:
        apply_run(ledger, "W24-20261110", 7.89, at="2026-11-10T12:00:00Z")
        apply_run(ledger, "W24-20261111", 7.50, at="2026-11-11T12:00:00Z")
    finally:
        ledger.close()

    code, payload = _status(state_dir, "--at", "2026-11-12T12:00:00Z")

    for key in ("kind", "is_advisory_only", "measured_anything",
                "wrote_anything", "window_hours", "current_window",
                "current_window_start", "current_window_end",
                "already_measured_this_window", "current_window_state",
                "runs_in_current_window", "coverage", "open_entries",
                "stale_entries", "near_closeout", "closeout_blocked",
                "closeout_blocked_reason", "dark_entries", "prometheus",
                "recommend", "recommend_reason", "recommend_is_a_hint",
                "exit_code"):
        assert key in payload, f"status payload is missing {key!r}"

    assert payload["kind"] == "status"
    assert payload["current_window"] == "W24-20261112"
    assert payload["window_hours"] == 24
    assert payload["exit_code"] == code

    cov = payload["coverage"]
    for key in ("lookback_windows", "data", "gap", "contaminated",
                "sufficient", "threshold", "recent"):
        assert key in cov
    assert cov["data"] == 2
    assert cov["sufficient"] is False
    assert cov["lookback_windows"] == 7 and cov["threshold"] == 3
    assert len(cov["recent"]) <= 7
    for row in cov["recent"]:
        assert set(row) == {"window_id", "state", "reason"}
        assert row["state"] in ("data", "gap", "contaminated")

    # No calendar-day field anywhere; the ledger is window-keyed.
    from detectors.headroom import headroom

    headroom._assert_no_day_fields(payload)


def test_status_fails_loudly_when_there_is_no_ledger(tmp_path, monkeypatch):
    """Missing database is a status FAILURE, not a verdict about running.

    Returning `recommend: run` here would be a guess dressed as advice: with
    no state there is nothing to base it on. 5 (the shared state-error code)
    says "ask me again once I can read my own records".
    """
    from detectors.headroom import headroom

    monkeypatch.setenv("HEADROOM_STATE", str(tmp_path))
    code = headroom.main(["--state", str(tmp_path), "status", "--offline",
                          "--cluster", str(CLUSTER_FILE)])
    assert code == headroom.STATUS_BROKEN == headroom.EXIT_STATE == 5


# ─────────────────────────────────────────────────────────────────────────────
# No self-scheduling. Anywhere.
# ─────────────────────────────────────────────────────────────────────────────

def test_the_cli_refuses_every_scheduling_flag():
    """Rejected by name, with an explanation, before anything else happens.

    Silently ignoring `--every 1h` would be worse than failing: the caller
    believes it has set up recurring collection and gets one run. Refusal is
    the only honest response, and it has to happen before argparse so the
    message explains the design rather than saying "unrecognized argument".
    """
    from detectors.headroom import headroom

    from detectors.headroom.errors import PreflightError

    assert set(headroom.SCHEDULER_FLAGS) == {
        "--every", "--interval", "--schedule", "--daemon", "--watch"}

    for flag in headroom.SCHEDULER_FLAGS:
        with pytest.raises(PreflightError) as exc:
            headroom.reject_scheduler_flags(["run", flag, "1h"])
        text = str(exc.value).lower()
        assert flag in text
        assert "caller" in text or "calling agent" in text, (
            f"refusing {flag} must say whose decision timing is"
        )

    # Including the `=` form, and case-insensitively, since both are things a
    # caller would plausibly type.
    with pytest.raises(PreflightError):
        headroom.reject_scheduler_flags(["run", "--every=30m"])
    with pytest.raises(PreflightError):
        headroom.reject_scheduler_flags(["run", "--WATCH"])

    # And the exit code is the preflight one, via main().
    assert headroom.main(["run", "--every", "1h"]) == headroom.EXIT_PREFLIGHT
    assert headroom.main(["status", "--watch"]) == headroom.STATUS_BLOCKED


def test_no_scheduler_machinery_is_imported_anywhere():
    """Not argparse-level refusal — actual absence of the capability.

    A tool that can schedule itself has to be trusted not to. A tool with no
    timer, no loop, and no sleep cannot, and that is a much easier thing to
    verify than a promise.
    """
    import ast

    banned_modules = {
        "sched", "apscheduler", "croniter", "crontab", "schedule",
        "signal", "asyncio",
    }
    offences: list[str] = []

    for path in package_py_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0].lower()
                    if root in banned_modules:
                        offences.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0].lower()
                if root in banned_modules:
                    offences.append(f"{path.name}: from {node.module}")
                if root == "threading":
                    offences.append(f"{path.name}: from threading")
            # time.sleep and threading.Timer, by call site.
            if isinstance(node, ast.Call) and isinstance(node.func,
                                                         ast.Attribute):
                owner = getattr(node.func.value, "id", "")
                dotted = f"{owner}.{node.func.attr}"
                if dotted in ("time.sleep", "threading.Timer",
                              "os.fork", "signal.alarm"):
                    offences.append(f"{path.name}: {dotted}()")

    assert not offences, (
        f"scheduling machinery found: {offences}. When to run is the calling "
        f"agent's decision, always."
    )

    # `time` is imported, which is fine — it is used to measure the probe's
    # latency. The point is that nothing sleeps on it. The retry path is the
    # one place that would plausibly want to: §13.7 asks for backoff. It is
    # resolved by making the delay an injected callable that defaults to
    # doing nothing, so the shipped package contains no sleeping code and a
    # host that wants spacing can still have it.
    from detectors.headroom import promql

    assert promql._RETRY_PACER is None, (
        "the default retry pacer must be absent, not a sleeping one"
    )
    seen: list[int] = []
    promql.set_retry_pacer(seen.append)
    try:
        promql._pace(1)
        assert seen == [1], "an installed pacer must actually be called"
    finally:
        promql.set_retry_pacer(None)
    promql._pace(1)
    assert seen == [1], "clearing the pacer must restore the no-op default"


def test_no_cron_syntax_in_any_shipped_file():
    """Including docs and config, because a crontab line is a suggestion.

    An AGENT.md containing `*/15 * * * *` would get copied into a crontab by
    the first operator who read it, and the ledger's window design would then
    be fighting a scheduler it does not know about.
    """
    import re

    from .conftest import package_files

    # Five whitespace-separated cron fields, each cron-ish.
    cron = re.compile(
        r"(^|[\s'\"`])([\d*/,\-]+\s+){4}[\d*/,\-]+(\s|$|['\"`])")
    offences = []
    for path in package_files():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if "*/" not in line and "* *" not in line:
                continue
            if cron.search(line):
                offences.append(f"{path.name}:{n}: {line.strip()}")
    assert not offences, f"cron-like schedule found: {offences}"


def test_no_model_reads_the_wall_clock(fixture):
    """Every model takes its time from the run context, never from now().

    A model that called `datetime.now()` itself would produce a different
    answer depending on how long the run had been going, and `--at` would
    stop pinning the result — which would break reproducibility and the
    golden test with it.
    """
    import ast

    from .conftest import opportunity_modules
    from pathlib import Path

    for name, module in opportunity_modules().items():
        tree = ast.parse(Path(module.__file__).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func,
                                                         ast.Attribute):
                owner = getattr(node.func.value, "id", "")
                assert f"{owner}.{node.func.attr}" not in (
                    "datetime.now", "datetime.utcnow", "time.time",
                    "time.monotonic", "date.today"), (
                    f"{name} reads the wall clock directly. Time comes from "
                    f"the RunContext so that --at pins the answer."
                )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in ("time", "random"), (
                        f"{name} imports {alias.name}; a model must be a pure "
                        f"function of its queries and constants"
                    )


# ─────────────────────────────────────────────────────────────────────────────
# Tool problem #12: never-run windows are gaps, and coverage is judged on
# the 7 windows ending at the window being judged (Phase 1 step 11).
# ─────────────────────────────────────────────────────────────────────────────

def test_the_first_ever_run_counts_the_six_windows_before_it_as_gaps(db):
    from .conftest import apply_run, widx_of

    apply_run(db, "W24-20261113", 10.0)
    cov = db.coverage_summary(24, ending_at=widx_of("W24-20261113"))
    assert (cov["data"], cov["gap"], cov["never_run_windows"]) == (1, 6, 6)
    assert cov["sufficient"] is False


def test_windows_before_the_first_run_are_gaps_not_left_out(db):
    """Nov 13 to 17 ran; Nov 11 and 12 never did. Judged on Nov 17 that is
    5 data and 2 gaps, not 5 data and 0 gaps."""
    from .conftest import apply_run, widx_of

    for day in range(13, 18):
        apply_run(db, f"W24-202611{day}", 10.0)
    cov = db.coverage_summary(24, ending_at=widx_of("W24-20261117"))
    assert (cov["data"], cov["gap"], cov["never_run_windows"]) == (5, 2, 2)
    assert cov["sufficient"] is True


def test_an_older_window_is_judged_on_its_own_seven_windows(db):
    """A back-filled older day judged after newer days must not look at the
    newer ones."""
    from .conftest import apply_run, widx_of

    for day in range(13, 18):
        apply_run(db, f"W24-202611{day}", 10.0)
    old = db.coverage_summary(24, ending_at=widx_of("W24-20261114"))
    assert (old["data"], old["gap"]) == (2, 5)
    assert old["sufficient"] is False


def test_a_materialised_gap_and_a_never_run_window_both_count(db):
    from .conftest import apply_run, widx_of

    apply_run(db, "W24-20261113", 10.0)
    apply_run(db, "W24-20261116", 10.0)   # back-fills 14 and 15 as gap rows
    cov = db.coverage_summary(24, ending_at=widx_of("W24-20261116"))
    assert (cov["data"], cov["gap"], cov["never_run_windows"]) == (2, 5, 3)


# ─────────────────────────────────────────────────────────────────────────────
# status speaks for the pool its state folder holds, and keeps the same
# environment refusals as run (Ascender A11).
# ─────────────────────────────────────────────────────────────────────────────

TWO_POOL_CLUSTER = """\
cluster_id: made-up-cluster
pools:
  - {id: pool-x, namespace: ns-x}
  - {id: pool-y, namespace: ns-y}
epps:
  - {name: epp-x, pool: pool-x, role: active}
  - {name: epp-y, pool: pool-y, role: active}
"""


def _stamp(state_dir, cluster_id: str, pool_id: str) -> None:
    (state_dir / "pool.json").write_text(json.dumps(
        {"schema": "headroom-state-pool/1", "cluster_id": cluster_id,
         "pool_id": pool_id}))


@pytest.mark.parametrize("offline", [True, False])
def test_status_refuses_a_state_folder_that_holds_another_pool(
        state_dir, tmp_path, monkeypatch, capsys, offline):
    from detectors.headroom import headroom
    from detectors.headroom import promql

    def boom(*a, **k):
        raise AssertionError("status sent a request for the wrong pool")

    monkeypatch.setattr(promql, "raw_get", boom)
    cluster = write_cluster(tmp_path / "two.yaml", TWO_POOL_CLUSTER)
    _stamp(state_dir, "made-up-cluster", "pool-x")
    argv = ["--state", str(state_dir), "status", "--json",
            "--cluster", str(cluster), "--pool", "pool-y"]
    if offline:
        argv.append("--offline")
    code = headroom.main(argv)
    out = capsys.readouterr()
    assert code == headroom.STATUS_BROKEN
    assert out.out == ""
    assert "holds the ledger of pool 'pool-x'" in out.err
    # Its own pool is fine.
    code, payload = _status(state_dir, "--cluster", str(cluster), "--pool", "pool-x")
    assert code in (0, 20, 23) and payload["kind"] == "status"


@pytest.mark.parametrize("name,value", [
    ("KUBE_TOKEN", ""), ("MODEL_ENDPOINT", "http://model"),
])
def test_status_sends_nothing_in_an_environment_run_refuses(
        state_dir, monkeypatch, capsys, name, value):
    from detectors.headroom import headroom
    from detectors.headroom import promql

    sent: list = []
    monkeypatch.setattr(promql, "raw_get", lambda *a, **k: sent.append(a))
    monkeypatch.setenv("PROM_TOKEN", "t")
    monkeypatch.setenv(name, value)
    code = headroom.main(["--state", str(state_dir), "status", "--json",
                          "--cluster", str(CLUSTER_FILE)])
    assert sent == []
    assert code == headroom.STATUS_BLOCKED
    assert name in capsys.readouterr().err


def test_status_sends_nothing_when_a_kube_package_is_installed(state_dir, monkeypatch):
    import importlib.util

    from detectors.headroom import headroom
    from detectors.headroom import promql

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda n, *a: object() if n == "kubernetes" else real(n, *a))
    sent: list = []
    monkeypatch.setattr(promql, "raw_get", lambda *a, **k: sent.append(a))
    monkeypatch.setenv("PROM_TOKEN", "t")
    code = headroom.main(["--state", str(state_dir), "status", "--json",
                          "--cluster", str(CLUSTER_FILE)])
    assert sent == [] and code == headroom.STATUS_BLOCKED
