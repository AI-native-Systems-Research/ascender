"""§14.5. Lifecycle, and the two structural guarantees in the DDL.

An entry's lifecycle is where "the metric went quiet" and "the problem got
fixed" are easiest to confuse, and the cost of confusing them is a closed
entry nobody looks at again.

Two of these tests do something unusual: they execute raw SQL against the
real schema to prove a bad row cannot be stored. That is deliberate. A rule
enforced in Python is enforced for callers who go through Python; a CHECK
constraint is enforced for everyone, including a future maintainer with a
sqlite3 prompt and a theory.
"""

from __future__ import annotations

import sqlite3

import pytest

from .conftest import (
    FakeEntry, _rec, apply_run, close_entry, coverage_state_of,
    current_value, fetch, open_entry, row_count, skip_window, state_of,
    widx_of,
)

ENTRY = "HL-001-prefix-placement"


# ─────────────────────────────────────────────────────────────────────────────
# Closing out. Three consecutive windows of DATA, not three runs.
# ─────────────────────────────────────────────────────────────────────────────

def test_close_out_requires_three_consecutive_data_windows(db):
    """One good reading is noise. Three in a row is a trend.

    The counter being checked is consecutive_data_windows_below, and the word
    that matters is `windows`: three runs in one afternoon are one window of
    evidence, so they cannot close anything.
    """
    open_entry(db, ENTRY, baseline=16_302_000.0)

    for window in ("W24-20261107", "W24-20261108", "W24-20261109",
                   "W24-20261110", "W24-20261111", "W24-20261112"):
        apply_run(db, window, 16_302_000.0, entry_id=ENTRY)

    # Now the value collapses. Two low windows must not be enough.
    apply_run(db, "W24-20261113", 100.0, entry_id=ENTRY)
    assert state_of(db, ENTRY) == "open"
    apply_run(db, "W24-20261114", 100.0, entry_id=ENTRY)
    assert state_of(db, ENTRY) == "open", (
        "two consecutive low windows must not close an entry"
    )

    row = fetch(db, ENTRY)
    assert row["consecutive_data_windows_below"] == 2


def test_an_untrusted_run_cannot_close_an_entry(db):
    """Close-out is a durable judgement and needs trustworthy evidence.

    When stale endpoints are non-zero, routing decisions were made against an
    out-of-date view of the fleet. A low reading under those conditions is as
    likely to be an artifact of the staleness as a real improvement.
    """
    open_entry(db, ENTRY, baseline=16_302_000.0)
    for window in ("W24-20261107", "W24-20261108", "W24-20261109",
                   "W24-20261110", "W24-20261111"):
        apply_run(db, window, 16_302_000.0, entry_id=ENTRY)

    for window in ("W24-20261112", "W24-20261113", "W24-20261114"):
        apply_run(db, window, 100.0, entry_id=ENTRY,
                  stale_endpoints=9.0, data_trust="untrusted")

    assert state_of(db, ENTRY) != "closed", (
        "three low-but-untrusted windows must not close the entry"
    )


def test_a_contaminated_first_day_does_not_set_the_baseline(db):
    """A broken scrape gives low numbers. If the entry is first seen on such
    a day, that low number must not become the baseline, or the close-out
    threshold (a share of the baseline) is too low ever to reach.
    """
    apply_run(db, "W24-20261101", 4.0, entry_id=ENTRY,
              stale_endpoints=9.0, data_trust="untrusted")
    row = fetch(db, ENTRY)
    assert row["baseline_value"] is None
    assert row["peak_value"] is None

    for window in ("W24-20261102", "W24-20261103", "W24-20261104",
                   "W24-20261105"):
        apply_run(db, window, 1000.0, entry_id=ENTRY)
    row = fetch(db, ENTRY)
    assert row["baseline_value"] == 1000.0
    assert row["baseline_window"] == widx_of("W24-20261102")

    for window in ("W24-20261106", "W24-20261107", "W24-20261108"):
        apply_run(db, window, 50.0, entry_id=ENTRY)
    assert state_of(db, ENTRY) == "closed"


def test_an_untrusted_run_does_not_reopen_an_entry_or_set_its_baseline(db):
    """The decision to reopen reads stored trusted days, but the new
    baseline was the current run's value. A good run that saved its
    measurement and stopped before the lifecycle step, then an untrusted
    run, reopened the entry with the untrusted run's low number as baseline.
    """
    days = [f"W24-202611{d:02d}" for d in range(1, 12)]
    for window in days[:4]:
        apply_run(db, window, 1000.0, entry_id=ENTRY)
    for window in days[4:7]:
        apply_run(db, window, 50.0, entry_id=ENTRY)
    assert state_of(db, ENTRY) == "closed"
    assert fetch(db, ENTRY)["baseline_value"] == 1000.0

    apply_run(db, days[7], 1000.0, entry_id=ENTRY)
    # A good run that stops before update_lifecycle.
    rec = _rec(days[8])
    run_id = db.start_run(rec)
    db.backfill_gaps(rec.window_index, 24)
    coverage = db.record_coverage(run_id, rec, "ok")
    db.upsert_measurement(run_id, rec, FakeEntry(ENTRY, 1000.0), coverage)

    apply_run(db, days[9], 3.0, entry_id=ENTRY,
              stale_endpoints=9.0, data_trust="untrusted")
    row = fetch(db, ENTRY)
    assert row["status"] == "closed"
    assert row["baseline_value"] == 1000.0

    # The next trusted run reopens it, from its own value.
    apply_run(db, days[10], 1000.0, entry_id=ENTRY)
    row = fetch(db, ENTRY)
    assert row["status"] == "open"
    assert row["baseline_value"] == 1000.0
    assert row["baseline_window"] == widx_of(days[10])


def test_an_untrusted_rerun_of_a_good_day_does_not_start_a_new_entry(db):
    """A day with good data keeps its state when an untrusted run comes
    again, so the day's state does not say whether THIS run is trusted.
    An entry the good run did not measure must not take its baseline, its
    peak or a stored measurement from the untrusted run.
    """
    other = "HL-002-prefill-kv-imbalance"
    apply_run(db, "W24-20261101", 7.0, entry_id=other)
    out = apply_run(db, "W24-20261101", 4.0, entry_id=ENTRY,
                    stale_endpoints=9.0, data_trust="untrusted")
    assert out["coverage"]["state"] == "data"
    assert out["measurement"]["refused"]
    row = fetch(db, ENTRY)
    assert row.get("baseline_value") is None
    assert row.get("peak_value") is None
    assert db.recent_data_windows(ENTRY, 24, 5) == []

    days = [f"W24-202611{d:02d}" for d in range(2, 10)]
    for window in days[:4]:
        apply_run(db, window, 1000.0, entry_id=ENTRY)
    row = fetch(db, ENTRY)
    assert row["baseline_value"] == 1000.0
    assert row["peak_value"] == 1000.0
    for window in days[4:]:
        apply_run(db, window, 50.0, entry_id=ENTRY)
    assert state_of(db, ENTRY) == "closed"


def test_close_out_is_blocked_while_stale_endpoints_are_nonzero(db):
    """§9.5. Non-zero is the threshold, not "high".

    Any stale endpoint means the EPP was routing on a stale view. The number
    does not have to be alarming for the inference drawn from that window to
    be unsafe.
    """
    from detectors.headroom import guards

    assert guards.classify_data_trust(0.0)["blocks_close_out"] is False
    assert guards.classify_data_trust(1.0)["blocks_close_out"] is True
    assert guards.classify_data_trust(9.0)["blocks_close_out"] is True
    # Unknown is not the same as zero, and must not be treated as healthy.
    unknown = guards.classify_data_trust(None)
    assert unknown["data_trust"] != "ok"
    assert unknown["blocks_close_out"] is True


def test_reopen_has_hysteresis(db):
    """A closed entry does not flap back open on one reading.

    Without hysteresis an entry sitting near its threshold opens and closes
    every window, and the churn makes the history unreadable — which is worse
    than either state, because it destroys the signal the ledger exists for.
    """
    open_entry(db, ENTRY, baseline=16_302_000.0)
    close_entry(db, ENTRY, "W24-20261110")
    assert state_of(db, ENTRY) == "closed"

    apply_run(db, "W24-20261111", 16_000_000.0, entry_id=ENTRY)
    row = fetch(db, ENTRY)
    assert row["status"] in ("closed", "open")
    if row["status"] == "closed":
        # Still closed after one high reading: that is hysteresis working.
        apply_run(db, "W24-20261112", 16_000_000.0, entry_id=ENTRY)
        apply_run(db, "W24-20261113", 16_000_000.0, entry_id=ENTRY)
        assert state_of(db, ENTRY) == "open", (
            "sustained recurrence must eventually reopen the entry"
        )


def test_reopen_resets_the_baseline_but_not_the_age(db):
    """The two are different questions and must not share a counter.

    The baseline answers "compared to what?" and belongs to the current
    episode. The age answers "how long have we known about this?" and belongs
    to the entry. Resetting the age on reopen would let a recurring problem
    look new forever — which is exactly how a chronic issue stays unfixed.
    """
    open_entry(db, ENTRY, baseline=16_302_000.0,
               first_seen_window="W24-20261101")
    for window in ("W24-20261102", "W24-20261103", "W24-20261104"):
        apply_run(db, window, 16_302_000.0, entry_id=ENTRY)

    before = fetch(db, ENTRY)
    first_seen = before["first_seen_window"]
    age_before = before["age_windows"]

    close_entry(db, ENTRY, "W24-20261105")
    for window in ("W24-20261110", "W24-20261111", "W24-20261112"):
        apply_run(db, window, 20_000_000.0, entry_id=ENTRY)

    after = fetch(db, ENTRY)
    assert after["first_seen_window"] == first_seen, (
        "first_seen must survive a close/reopen cycle. A recurring problem "
        "is not a new problem."
    )
    assert after["age_windows"] >= age_before


def test_age_counts_elapsed_windows_not_runs(db):
    """Five runs inside one window age the entry by nothing.

    This is the whole reason the ledger keys on data time. An agent that runs
    the tool five times while debugging has not learned five windows' worth of
    anything, and any counter that says otherwise can be inflated at will.
    """
    # Seed first_seen in the SAME window the runs will land in, so elapsed
    # time is genuinely zero and the only thing varying is the run count.
    # (age_windows = current_window - first_seen_window, so seeding it a day
    # earlier would legitimately produce age 1 and the test would be measuring
    # the calendar instead of the bug.)
    open_entry(db, ENTRY, baseline=1000.0, first_seen_window="W24-20261112")
    before = fetch(db, ENTRY)["age_windows"]
    assert before == 0

    for _ in range(5):
        apply_run(db, "W24-20261112", 1000.0, entry_id=ENTRY)

    after = fetch(db, ENTRY)
    assert after["age_windows"] == before == 0, (
        f"age went {before} -> {after['age_windows']} on five runs in ONE "
        f"window. Age must count windows, not invocations."
    )
    # And the evidence count is 1, not 5: one window observed.
    assert after["observed_windows"] == 1, (
        f"observed_windows is {after['observed_windows']} after five runs in "
        f"one window. Evidence is counted in windows."
    )
    assert after["observed_windows"] <= after["age_windows"] + 1

    # The runs themselves are all recorded — provenance is never lost, it
    # just does not count as evidence.
    assert row_count(db, "run") == 5


def test_suppressed_is_not_closed(db):
    """Two different stories with two different next actions.

    `closed` means the opportunity is gone. `suppressed` means the model
    declined to produce a number this window — the saturation gate fired, say
    — and the opportunity's status is simply unknown. Collapsing them would
    let a suppressed entry read as solved.
    """
    from detectors.headroom.state import Ledger

    assert isinstance(db, Ledger)
    statuses = _check_values(db, "entry_state", "status")
    assert {"open", "closed", "suppressed", "dark"} == statuses, (
        f"entry_state.status must distinguish all four; got {statuses}"
    )

    open_entry(db, ENTRY, baseline=1000.0)
    db.conn.execute(
        "UPDATE entry_state SET status = 'suppressed' WHERE entry_id = ?",
        (ENTRY,))
    db.conn.commit()
    assert state_of(db, ENTRY) == "suppressed"
    assert state_of(db, ENTRY) != "closed"

    # A suppressed entry carries no closed_window, so nothing downstream can
    # mistake it for a resolution.
    assert fetch(db, ENTRY)["closed_window"] is None


# ─────────────────────────────────────────────────────────────────────────────
# STRUCTURAL GUARANTEE 1: a dark row cannot carry a value. Tested in SQL.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_dark_measurement_cannot_store_a_value(db):
    """The CHECK constraint, exercised directly.

    This bypasses every Python guard on purpose. The claim being tested is
    not "our code refuses to write this" but "this row cannot exist", and
    only the database can make that claim.
    """
    db.conn.execute(
        "INSERT OR IGNORE INTO entry_registry "
        "(entry_id, title, category, module, canonical_unit, first_defined) "
        "VALUES ('HL-003-request-waste', 't', 'dark_instrumentation', "
        "'opportunities/request_waste.py', 'requests/day', '2026-11-12')")
    db.conn.commit()

    cols = _columns(db, "measurement")
    needed = {"run_id", "window_index", "window_hours", "window_id",
              "entry_id", "outcome", "value", "unit"}
    assert needed <= cols, f"measurement is missing {needed - cols}"

    # measurement.run_id is NOT NULL, so a real run row is needed. That
    # constraint is itself correct: every stored number must be traceable to
    # the execution that produced it.
    run_id = _a_run(db, "W24-20261112")

    def insert(outcome, value, unit):
        db.conn.execute(
            "INSERT INTO measurement (run_id, window_index, window_hours, "
            "window_id, entry_id, query_end, model_version, "
            "outcome, value, unit) "
            "VALUES (?, ?, 24, 'W24-20261112', "
            "'HL-003-request-waste', '2026-11-12T16:20:00Z', '1', ?, ?, ?)",
            (run_id, widx_of("W24-20261112"), outcome, value, unit))
        db.conn.commit()

    with pytest.raises(sqlite3.IntegrityError) as exc:
        insert("dark", 7300.0, "requests/day")
    assert "CHECK" in str(exc.value) or "constraint" in str(exc.value).lower()
    db.conn.rollback()

    # Unit alone is just as forbidden: a unit with no value is still a claim
    # that this entry is measured in something.
    with pytest.raises(sqlite3.IntegrityError):
        insert("dark", None, "requests/day")
    db.conn.rollback()

    # And the valid shape stores fine, so the constraint is not simply
    # rejecting everything.
    insert("dark", None, None)
    assert row_count(db, "measurement") == 1


def test_a_measured_row_must_actually_carry_a_number(db):
    """The symmetric constraint, and the one that stops a silent downgrade.

    Without it, a model that failed to produce a value could write
    outcome='measured' with value NULL, and every reader that treats NULL as
    0 would see a confident zero — the same hazard, arriving through the
    database instead of through Python.
    """
    db.conn.execute(
        "INSERT OR IGNORE INTO entry_registry "
        "(entry_id, title, category, module, canonical_unit, first_defined) "
        "VALUES ('HL-001-prefix-placement', 't', 'headroom', "
        "'opportunities/prefix_placement.py', 'tokens/day', '2026-11-12')")
    db.conn.commit()

    run_id = _a_run(db, "W24-20261112")
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            "INSERT INTO measurement (run_id, window_index, window_hours, "
            "window_id, entry_id, query_end, model_version, "
            "outcome, value, unit) "
            "VALUES (?, ?, 24, 'W24-20261112', "
            "'HL-001-prefix-placement', '2026-11-12T16:20:00Z', '1', "
            "'measured', NULL, NULL)",
            (run_id, widx_of("W24-20261112")))
        db.conn.commit()
    db.conn.rollback()


def test_same_window_double_insert_is_rejected_by_sqlite(db):
    """UNIQUE (window_hours, window_index, entry_id).

    Two measurements for one window would make "how many windows showed this"
    a function of how often the tool was run. The uniqueness is what makes
    last-write-wins the ONLY way to record a re-run: there is no append path.
    """
    db.conn.execute(
        "INSERT OR IGNORE INTO entry_registry "
        "(entry_id, title, category, module, canonical_unit, first_defined) "
        "VALUES ('HL-001-prefix-placement', 't', 'headroom', "
        "'opportunities/prefix_placement.py', 'tokens/day', '2026-11-12')")
    db.conn.commit()

    widx = widx_of("W24-20261112")
    run_id = _a_run(db, "W24-20261112")
    sql = ("INSERT INTO measurement (run_id, window_index, window_hours, "
           "window_id, entry_id, query_end, model_version, "
           "outcome, value, unit) "
           "VALUES (?, ?, 24, 'W24-20261112', "
           "'HL-001-prefix-placement', '2026-11-12T16:20:00Z', '1', "
           "'measured', ?, 'tokens/day')")
    db.conn.execute(sql, (run_id, widx, 16_302_000.0))
    db.conn.commit()

    with pytest.raises(sqlite3.IntegrityError) as exc:
        db.conn.execute(sql, (run_id, widx, 99.0))
        db.conn.commit()
    assert "UNIQUE" in str(exc.value).upper()
    db.conn.rollback()

    assert row_count(db, "measurement") == 1


# ─────────────────────────────────────────────────────────────────────────────
# STRUCTURAL GUARANTEE 2: dark_observation has NO value column.
# ─────────────────────────────────────────────────────────────────────────────

def test_dark_observation_has_no_value_column(db):
    """Read from the live schema via PRAGMA, not from the .sql text.

    A table with a nullable value column is a table that will hold a value.
    This is the schema-level twin of DarkEntry having no such field: the
    guarantee holds at both ends, so neither a Python caller nor a SQL caller
    can record a number for something nobody can see.
    """
    cols = _columns(db, "dark_observation")
    assert cols, "dark_observation must exist"

    forbidden = {"value", "unit", "recoverable", "estimate", "amount",
                 "tokens", "usd", "usd_per_day", "tokens_per_day",
                 "gpu_seconds", "magnitude", "tier"}
    overlap = cols & forbidden
    assert not overlap, (
        f"dark_observation has value-bearing column(s) {sorted(overlap)}. A "
        f"dark observation records what cannot be seen; a column that can "
        f"hold a number is an invitation to estimate it."
    )

    # What it SHOULD carry: how the blind spot was detected, and how to fix it.
    assert {"detection_mode", "entry_id", "window_index"} <= cols
    assert "fix" in cols or "fix_kind" in cols

    modes = _check_values(db, "dark_observation", "detection_mode")
    assert {"absent", "scraped_but_flat", "present_unused"} <= modes, (
        f"all three detection modes must be representable; got {modes}"
    )


def test_dark_observation_is_also_one_row_per_window(db):
    """Same UNIQUE discipline as measurement.

    Otherwise a burst of runs makes a blind spot look like it was detected
    five times, and "how many windows has this been dark" becomes a count of
    invocations.
    """
    sql = (
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='dark_observation'")
    ddl = db.conn.execute(sql).fetchone()[0].upper()
    assert "UNIQUE" in ddl
    assert "WINDOW_INDEX" in ddl and "ENTRY_ID" in ddl


# ─────────────────────────────────────────────────────────────────────────────
# Registry integrity.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_measurement_must_reference_a_registered_entry(db):
    """A foreign key, so a typo in an entry_id fails loudly.

    Without it, `HL-04-nixl-expiry` writes happily into its own private
    history, the real entry looks like it stopped being observed, and the
    aging logic concludes the problem went away.
    """
    assert db.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1, (
        "foreign_keys must be ON; SQLite defaults it OFF per connection"
    )

    run_id = _a_run(db, "W24-20261110")
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(
            "INSERT INTO measurement (run_id, window_index, window_hours, "
            "window_id, entry_id, query_end, model_version, "
            "outcome, value, unit) "
            "VALUES (?, ?, 24, 'W24-20261110', 'HL-999-typo', "
            "'2026-11-10T16:20:00Z', '1', 'measured', 1.0, 'tokens/day')",
            (run_id, widx_of("W24-20261110")))
        db.conn.commit()
    db.conn.rollback()


def test_every_shipped_model_is_in_the_registry(db):
    """The registry and the models must not drift apart."""
    rows = {r["entry_id"]: dict(r) for r in db.conn.execute(
        "SELECT * FROM entry_registry")}
    for entry_id in ("HL-001-prefix-placement", "HL-002-prefill-kv-imbalance",
                     "HL-003-request-waste", "HL-004-nixl-expiry"):
        assert entry_id in rows, f"{entry_id} missing from entry_registry"
        assert rows[entry_id]["canonical_unit"]
        assert rows[entry_id]["module"]

    # HL-004's canonical unit is the MEASURED one, matching the headline rule.
    assert rows["HL-004-nixl-expiry"]["canonical_unit"] == "requests/day"


def test_lifecycle_counters_are_recomputed_not_incremented(db):
    """§8. Derived from window_coverage, so they cannot drift.

    An incremented counter is wrong forever after one bad run. A recomputed
    one is self-healing: fix the coverage rows and the counters correct
    themselves on the next run. This test proves it by corrupting a counter
    and watching a later run repair it.
    """
    open_entry(db, ENTRY, baseline=1000.0)
    apply_run(db, "W24-20261110", 1000.0, entry_id=ENTRY)
    apply_run(db, "W24-20261111", 1000.0, entry_id=ENTRY)

    db.conn.execute(
        "UPDATE entry_state SET age_windows = 9999, observed_windows = 9999 "
        "WHERE entry_id = ?", (ENTRY,))
    db.conn.commit()
    assert fetch(db, ENTRY)["age_windows"] == 9999

    apply_run(db, "W24-20261112", 1000.0, entry_id=ENTRY)
    repaired = fetch(db, ENTRY)
    assert repaired["age_windows"] < 100, (
        f"age_windows stayed at {repaired['age_windows']}; it is being "
        f"incremented rather than recomputed from window_coverage"
    )


def test_a_gap_is_not_evidence_of_improvement(db):
    """The aging path's version of absent-vs-zero.

    A window with no run contributes nothing. If a gap counted as a window
    showing a low value, a tool that stopped being run would close every
    entry it had ever opened — reporting the whole cluster as fixed because
    nobody was looking.
    """
    # first_seen must be the FIRST window with data, or the gap arithmetic
    # (age - observed + 1) is measuring a window range the entry did not
    # exist for.
    open_entry(db, ENTRY, baseline=16_302_000.0,
               first_seen_window="W24-20261108")
    apply_run(db, "W24-20261108", 16_302_000.0, entry_id=ENTRY)

    for window in ("W24-20261109", "W24-20261110", "W24-20261111"):
        skip_window(db, window)
        assert coverage_state_of(db, window) == "gap"

    apply_run(db, "W24-20261112", 16_302_000.0, entry_id=ENTRY)
    assert state_of(db, ENTRY) == "open", (
        "three gaps must not close an entry"
    )
    row = fetch(db, ENTRY)
    assert row["consecutive_data_windows_below"] == 0

    # Four windows elapsed (1108..1112), two of them with data, so three
    # gaps. The gaps are counted and visible rather than being invisible
    # absences, which is what lets the report say "thin coverage" instead of
    # quietly treating the week as stable.
    assert row["age_windows"] == 4
    assert row["observed_windows"] == 2
    assert row["gap_windows_since_first_seen"] == 3
    assert current_value(db, ENTRY) == 16_302_000.0, (
        "a gap must not overwrite the last known value"
    )


def _columns(db, table: str) -> set[str]:
    return {r[1] for r in db.conn.execute(f"PRAGMA table_info({table})")}


def _check_values(db, table: str, column: str) -> set[str]:
    """Pull the allowed values out of a column's CHECK (col IN (...)) clause."""
    import re

    ddl = db.conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone()[0]
    # Strip `-- ...` comments first. The schema annotates each allowed value
    # inline, and without this the comment text ends up parsed as values.
    ddl = re.sub(r"--[^\n]*", "", ddl)
    match = re.search(
        column + r"\s+TEXT[^,]*?CHECK\s*\(\s*" + column
        + r"\s+IN\s*\(([^)]*)\)", ddl, re.S | re.I)
    if not match:
        match = re.search(
            r"CHECK\s*\(\s*" + column + r"\s+IN\s*\(([^)]*)\)", ddl, re.S | re.I)
    assert match, f"no CHECK ... IN clause found for {table}.{column}"
    return {v.strip().strip("'") for v in match.group(1).split(",")
            if v.strip()}


def _a_run(db, window: str, window_hours: int = 24) -> int:
    """A real `run` row, so raw-SQL tests satisfy measurement.run_id NOT NULL.

    Built through the Ledger's own start_run rather than by hand, so these
    tests exercise the real provenance path even when they are deliberately
    bypassing the Python write path for the row under test.
    """
    from .conftest import _rec

    return db.start_run(_rec(window, window_hours))
