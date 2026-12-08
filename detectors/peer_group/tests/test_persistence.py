"""Spec 12.4 — window keying, idempotency, gaps, and the persistence gate.

The headline case is test_seven_runs_in_one_afternoon_is_one_window. A day-keyed
or run-keyed gate PASSES that test by reporting a finding. A correct
window-keyed gate must refuse to.
"""

from __future__ import annotations

import sqlite3

import pytest

from .conftest import (BASE_TS, WINDOW_SECONDS, IDLE_PREFILL_POD,
                      REPLAY_A_PREFILL, base_responses, run_window)
from detectors.peer_group import peer_group as pg


# ---------------------------------------------------------------------------
# Window keying
# ---------------------------------------------------------------------------
def test_window_id_format():
    """CONVENTIONS.md section 7: W24-YYYYMMDD, aligned to UTC midnight."""
    assert pg.window_id(20769 * 86400, 86400) == "W24-20261112"
    # Other lengths: W<hours>-YYYYMMDDTHH, same as headroom-ledger.
    assert pg.window_id(20769 * 86400 + 6 * 3600, 21600) == "W6-20261112T06"


def test_window_id_embeds_length_in_key_space():
    """Changing the length changes the key space, so old and new never mix."""
    ts = 20769 * 86400
    assert pg.window_id(ts, 86400) != pg.window_id(ts, 21600)
    assert pg.window_id(ts, 21600).startswith("W6-")


def test_window_id_is_epoch_aligned_no_timezone():
    """Same instant, same id, regardless of local time."""
    import os
    import time as _time
    ts = 1794009600
    first = pg.window_id(ts, 86400)
    old = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "Pacific/Auckland"
        if hasattr(_time, "tzset"):
            _time.tzset()
        assert pg.window_id(ts, 86400) == first
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        if hasattr(_time, "tzset"):
            _time.tzset()


def test_two_timestamps_same_window_same_id():
    a = 20769 * 86400 + 60
    b = 20769 * 86400 + 86000
    assert pg.window_id(a, 86400) == pg.window_id(b, 86400)


def test_window_boundary_is_exclusive():
    lo = 20769 * 86400
    assert pg.window_id(lo, 86400) == "W24-20261112"
    assert pg.window_id(lo + 86399, 86400) == "W24-20261112"
    assert pg.window_id(lo + 86400, 86400) == "W24-20261113"


def test_window_derives_from_data_time_not_process_start(config, metrics_doc,
                                                         state):
    """A run pinned to an old timestamp lands in that OLD window."""
    old_ts = (20769 - 30) * 86400 + 100
    doc, _, analyzer = run_window(metrics_doc, config, state,
                                  base_responses(metrics_doc), old_ts)
    assert analyzer.window_id == pg.window_id(old_ts, WINDOW_SECONDS)
    assert doc["run"]["window_id"] == analyzer.window_id


# ---------------------------------------------------------------------------
# THE critical regression test
# ---------------------------------------------------------------------------
def test_seven_runs_in_one_afternoon_is_one_window(config, metrics_doc, state):
    """7 runs, same afternoon, pod outlying every time.

    Must produce windows_with_data == 1 and INSUFFICIENT_COVERAGE with ZERO
    findings. A day-keyed or run-keyed gate would report a PERSISTENT finding
    here, which is exactly the bug this design exists to prevent.
    """
    responses = base_responses(metrics_doc)
    outcomes = []
    for i in range(7):
        at = BASE_TS + i * 600       # 10 minutes apart, all inside one window
        doc, code, analyzer = run_window(metrics_doc, config, state, responses, at)
        outcomes.append(doc["run"]["window_outcome"])
        assert code == 0, "a duplicate window is a no-op success, not an error"

    assert outcomes[0] == "claimed"
    assert outcomes[1:] == ["duplicate"] * 6, (
        "runs 2-7 must be no-ops, not overwrites and not merges")
    assert doc["run"]["windows_with_data"] == 1, (
        "7 runs in one window is ONE observation")
    assert doc["findings"] == [], (
        "no finding may pass the gate on a single window of data")

    blocked = doc["coverage_blocked_candidates"]
    assert blocked, "the candidate must still be visible, just not as a finding"
    assert all(f["persistence"]["verdict"] == "INSUFFICIENT_COVERAGE"
               for f in blocked)
    assert all(f["persistence"]["windows_with_data"] == 1 for f in blocked)


def test_one_window_report_never_says_transient_or_resolved(config, metrics_doc,
                                                            state):
    """Thin coverage is its own state. The words are banned for it."""
    doc, _, _ = run_window(metrics_doc, config, state,
                           base_responses(metrics_doc), BASE_TS)
    report = pg.render_report(doc)
    blocked_section = report.split("### Cannot judge")[1].split("## 4.")[0]
    lowered = blocked_section.lower()
    assert "transient" not in lowered
    assert "resolved" not in lowered
    assert "cannot judge" in report.lower()
    assert "we could not look" in lowered


def test_duplicate_run_still_emits_findings_json(config, metrics_doc, state):
    responses = base_responses(metrics_doc)
    run_window(metrics_doc, config, state, responses, BASE_TS)
    doc, code, _ = run_window(metrics_doc, config, state, responses, BASE_TS + 60)
    assert code == 0
    assert doc["run"]["window_outcome"] == "duplicate"
    assert "findings" in doc
    assert pg.dumps(doc)   # serializes


def test_duplicate_run_does_not_add_score_rows(config, metrics_doc, state):
    responses = base_responses(metrics_doc)
    run_window(metrics_doc, config, state, responses, BASE_TS)
    conn = sqlite3.connect(str(state))
    before = conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
    conn.close()
    run_window(metrics_doc, config, state, responses, BASE_TS + 60)
    conn = sqlite3.connect(str(state))
    after = conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
    runs = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    conn.close()
    assert after == before, "a duplicate window must not insert score rows"
    assert runs == 2, "but both runs are still in the audit log"


def test_primary_key_blocks_double_count():
    """The schema, not the code, is what prevents inflation."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "s.db"
        pg.init_db(path)
        conn = sqlite3.connect(str(path))
        conn.execute("INSERT INTO runs (window_id, query_ts, started_at,"
                     " prom_url, package_version) VALUES ('w1',1,'t','u','v')")
        conn.execute("INSERT INTO window_coverage (window_id, window_idx,"
                     " window_seconds, window_start, window_end, status, run_id)"
                     " VALUES ('w1',1,86400,'a','b','data',1)")
        args = ("w1", 1, "p", "prefill", "m", "role=prefill", 24, "h", "robust_z")
        sql = ("INSERT INTO scores (window_id, run_id, pod, role, metric,"
               " group_key, group_n, membership_hash, score_mode)"
               " VALUES (?,?,?,?,?,?,?,?,?)")
        conn.execute(sql, args)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, args)
        conn.close()


def test_window_coverage_unique_constraint():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "s.db"
        pg.init_db(path)
        conn = sqlite3.connect(str(path))
        conn.execute("INSERT INTO window_coverage (window_id, window_idx,"
                     " window_seconds, window_start, window_end, status)"
                     " VALUES ('w86400-1',1,86400,'a','b','gap')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO window_coverage (window_id, window_idx,"
                         " window_seconds, window_start, window_end, status)"
                         " VALUES ('other',1,86400,'a','b','gap')")
        conn.close()


def test_force_is_the_only_overwrite_path(config, metrics_doc, state):
    responses = base_responses(metrics_doc)
    run_window(metrics_doc, config, state, responses, BASE_TS)
    doc, _, _ = run_window(metrics_doc, config, state, responses, BASE_TS + 60,
                           force=True)
    assert doc["run"]["window_outcome"] == "forced"
    conn = sqlite3.connect(str(state))
    row = conn.execute("SELECT note FROM window_coverage WHERE window_id = ?",
                       (doc["run"]["window_id"],)).fetchone()
    outcome = conn.execute(
        "SELECT window_outcome, notes FROM runs ORDER BY run_id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert "forced" in (row[0] or "")
    assert outcome[0] == "forced"
    assert "--force" in (outcome[1] or ""), "the overwrite must leave a trail"


# ---------------------------------------------------------------------------
# Gaps
# ---------------------------------------------------------------------------
def test_gap_rows_are_explicit_not_inferred(config, metrics_doc, state):
    doc, _, analyzer = run_window(metrics_doc, config, state,
                                  base_responses(metrics_doc), BASE_TS)
    conn = sqlite3.connect(str(state))
    gaps = conn.execute(
        "SELECT window_id, status FROM window_coverage WHERE status='gap'"
        " ORDER BY window_idx").fetchall()
    conn.close()
    assert len(gaps) == 6, "the 6 trailing windows with no run are GAP rows"
    assert all(g[1] == "gap" for g in gaps)
    assert doc["run"]["windows_gap"] == 6


def test_gap_is_never_a_zero_or_a_clean_window(config, metrics_doc, state):
    run_window(metrics_doc, config, state, base_responses(metrics_doc), BASE_TS)
    conn = sqlite3.connect(str(state))
    rows = conn.execute(
        "SELECT w.window_id, COUNT(s.pod) FROM window_coverage w"
        " LEFT JOIN scores s ON s.window_id = w.window_id"
        " WHERE w.status='gap' GROUP BY w.window_id").fetchall()
    conn.close()
    assert all(count == 0 for _, count in rows), (
        "a gap must have NO score rows, not rows of zero")


def test_backfill_is_idempotent_and_never_downgrades_data(state):
    conn = pg.connect_rw(state)
    conn.execute("INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
                 " package_version) VALUES ('w86400-100',1,'t','u','v')")
    conn.execute("INSERT INTO window_coverage (window_id, window_idx,"
                 " window_seconds, window_start, window_end, status, run_id)"
                 " VALUES ('w86400-100',100,86400,'a','b','data',1)")
    conn.commit()
    pg.backfill_gaps(conn, 103, 86400, 7)
    pg.backfill_gaps(conn, 103, 86400, 7)
    conn.commit()
    row = conn.execute("SELECT status FROM window_coverage WHERE window_idx=100"
                       ).fetchone()
    total = conn.execute("SELECT COUNT(*) FROM window_coverage").fetchone()[0]
    conn.close()
    assert row[0] == "data", "a window with data must never become a gap"
    assert total == 6, "backfill must be idempotent (indices 97..102)"


def test_backfill_only_materializes_trailing_lookback(state):
    conn = pg.connect_rw(state)
    pg.backfill_gaps(conn, 1000, 86400, 7)
    conn.commit()
    lo = conn.execute("SELECT MIN(window_idx) FROM window_coverage").fetchone()[0]
    conn.close()
    assert lo == 994, "older missing windows stay absent; the gate never reads them"


# ---------------------------------------------------------------------------
# The three-way verdict
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("outlying,with_data,expected", [
    (0, 0, "INSUFFICIENT_COVERAGE"),
    (1, 1, "INSUFFICIENT_COVERAGE"),
    (2, 2, "INSUFFICIENT_COVERAGE"),
    (3, 3, "PERSISTENT"),
    (1, 3, "NOT_PERSISTENT"),
    (2, 7, "NOT_PERSISTENT"),
    (3, 7, "PERSISTENT"),
    (6, 7, "PERSISTENT"),
])
def test_persistence_verdict_table(outlying, with_data, expected):
    assert pg.persistence_verdict(outlying, with_data) == expected


def test_min_windows_to_judge_is_three():
    assert pg.MIN_WINDOWS_TO_JUDGE == 3


def test_insufficient_coverage_is_not_a_negative_result():
    """2-of-2 outlying is NOT 'not persistent'. It is 'cannot judge'."""
    assert pg.persistence_verdict(2, 2) == "INSUFFICIENT_COVERAGE"
    assert pg.persistence_verdict(0, 2) == "INSUFFICIENT_COVERAGE"


def test_coverage_text_says_cannot_judge_for_thin():
    text = pg.coverage_text(2, 2, 5, "INSUFFICIENT_COVERAGE")
    assert "cannot judge" in text
    assert "transient" not in text


# ---------------------------------------------------------------------------
# Warmup
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("n,mode", [
    (0, "WARMUP_W1"), (1, "WARMUP_W1"), (2, "WARMUP_W2"),
    (3, "WARMUP_PARTIAL"), (6, "WARMUP_PARTIAL"), (7, "STEADY"), (9, "STEADY")])
def test_warmup_counts_windows_not_days(n, mode):
    assert pg.warmup_mode(n) == mode


# ---------------------------------------------------------------------------
# Gate accumulation across real windows
# ---------------------------------------------------------------------------
def test_three_distinct_windows_make_a_finding(config, metrics_doc, state):
    """Same outlier, 3 consecutive windows -> PERSISTENT and reported."""
    responses = base_responses(metrics_doc)
    doc = None
    for i in range(3):
        at = BASE_TS + i * WINDOW_SECONDS
        doc, code, _ = run_window(metrics_doc, config, state, responses, at)
        assert code == 0
    assert doc["run"]["windows_with_data"] == 3
    named = [f for f in doc["findings"]
             if f.get("pod") == IDLE_PREFILL_POD
             and f["metric"] == "vllm:kv_cache_usage_perc"]
    assert named, "the idle prefill pod must be reported after 3 windows"
    f = named[0]
    assert f["persistence"]["verdict"] == "PERSISTENT"
    assert f["persistence"]["windows_outlying"] == 3
    assert "absolute_span" in f["score_modes"]


def test_self_history_skips_gaps_rather_than_zeroing_them(state):
    conn = pg.connect_rw(state)
    for i, (status, value) in enumerate([
            ("data", 0.1), ("gap", None), ("data", 0.12), ("gap", None),
            ("data", 0.11)]):
        idx = 100 + i
        wid = f"w86400-{idx}"
        if status == "data":
            run_id = conn.execute(
                "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
                " package_version) VALUES (?,1,'t','u','v')", (wid,)).lastrowid
            conn.execute(
                "INSERT INTO window_coverage (window_id, window_idx,"
                " window_seconds, window_start, window_end, status, run_id)"
                " VALUES (?,?,86400,'a','b','data',?)", (wid, idx, run_id))
            conn.execute(
                "INSERT INTO scores (window_id, run_id, pod, role, metric,"
                " group_key, group_n, membership_hash, value, score_mode)"
                " VALUES (?,?,'p','prefill','m','role=prefill',24,'h',?,'robust_z')",
                (wid, run_id, value))
        else:
            conn.execute(
                "INSERT INTO window_coverage (window_id, window_idx,"
                " window_seconds, window_start, window_end, status)"
                " VALUES (?,?,86400,'a','b','gap')", (wid, idx))
    conn.commit()
    out = pg.self_history(conn, "p", "m", "role=prefill", 86400, 100, 104)
    conn.close()
    assert out["baseline"] == "self_7w"
    assert out["windows_used"] == 3, "gaps are skipped, not counted"
    assert out["median"] == 0.11, "a gap must not drag the median toward 0"


def test_self_history_thin_when_under_three_windows(state):
    conn = pg.connect_rw(state)
    out = pg.self_history(conn, "p", "m", "role=prefill", 86400, 1, 7)
    conn.close()
    assert out["baseline"] == "self_history_thin"
    assert out["median"] is None


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------
def test_six_of_seven_outranks_three_of_three():
    """Without the coverage discount, 3-of-3 would win. It must not."""
    thorough = pg.rank_score(5.0, 6, 7, "HEADROOM", 16, "high", size_ref=24)
    thin = pg.rank_score(5.0, 3, 3, "HEADROOM", 16, "high", size_ref=24)
    assert thorough > thin


def test_persistence_outweighs_magnitude():
    """z=400 once ranks below z=5 six times."""
    spike = pg.rank_score(400.0, 1, 7, "HEADROOM", 16, "high", size_ref=24)
    durable = pg.rank_score(5.0, 6, 7, "HEADROOM", 16, "high", size_ref=24)
    assert durable > spike


def test_rank_score_is_finite_and_serializable():
    score = pg.rank_score(float(10**6), 7, 7, "INCIDENT", 24, "high", size_ref=24)
    assert 0 <= score <= 100
    assert "Infinity" not in pg.dumps({"rank_score": score})


def test_rank_score_handles_null_magnitude():
    assert pg.rank_score(None, 3, 3, "HEADROOM", 16, "high", size_ref=24) >= 0


# ---------------------------------------------------------------------------
# Window length change
# ---------------------------------------------------------------------------
def test_window_length_change_resets_cold_and_is_flagged(config, metrics_doc,
                                                         state):
    responses = base_responses(metrics_doc)
    for i in range(3):
        run_window(metrics_doc, config, state, responses,
                   BASE_TS + i * WINDOW_SECONDS)
    short = base_responses(metrics_doc, window_seconds=21600)
    doc, _, _ = run_window(metrics_doc, config, state, short, BASE_TS,
                           window_seconds=21600)
    assert doc["run"]["window_seconds"] == 21600
    assert doc["run"]["window_id"].startswith("W6-")
    assert doc["run"]["window_length_changed"] == {"from": 86400, "to": 21600}
    assert doc["run"]["windows_with_data"] == 1, "new key space starts cold"
    report = pg.render_report(doc)
    assert "WINDOW LENGTH CHANGED" in report
    assert "Not data loss" in report


# ---------------------------------------------------------------------------
# Old-format window ids ('w86400-20769') already in a state file
# ---------------------------------------------------------------------------
def _seed_legacy_window(state, idx, status="data"):
    conn = sqlite3.connect(str(state))
    run_id = conn.execute(
        "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
        " package_version) VALUES (?,?,'t','u','v')",
        (f"w86400-{idx}", idx * 86400)).lastrowid
    conn.execute(
        "INSERT INTO window_coverage (window_id, window_idx, window_seconds,"
        " window_start, window_end, status, run_id) VALUES (?,?,86400,'a','b',?,?)",
        (f"w86400-{idx}", idx, status, run_id if status == "data" else None))
    conn.commit()
    conn.close()


def test_old_format_window_ids_are_tolerated(config, metrics_doc, state):
    """Rows written under the old id format must not crash a run. They are
    looked up by window index, so they still count."""
    _seed_legacy_window(state, 20767)
    _seed_legacy_window(state, 20768, status="gap")
    doc, code, _ = run_window(metrics_doc, config, state,
                              base_responses(metrics_doc), BASE_TS)
    assert code == 0
    assert doc["run"]["window_id"] == "W24-20261112"
    ids = [w["window_id"] for w in doc["coverage"]["windows"]]
    assert "w86400-20767" in ids and "W24-20261112" in ids
    assert doc["run"]["windows_with_data"] == 2


def test_force_over_an_old_format_window_rewrites_it(config, metrics_doc, state):
    _seed_legacy_window(state, 20769)
    doc, code, _ = run_window(metrics_doc, config, state,
                              base_responses(metrics_doc), BASE_TS)
    assert code == 0 and doc["run"]["window_outcome"] == "duplicate"
    doc, code, _ = run_window(metrics_doc, config, state,
                              base_responses(metrics_doc), BASE_TS, force=True)
    assert code == 0 and doc["run"]["window_outcome"] == "forced"
    conn = sqlite3.connect(str(state))
    ids = [r[0] for r in conn.execute(
        "SELECT window_id FROM window_coverage WHERE window_idx = 20769")]
    conn.close()
    assert ids == ["W24-20261112"]


def test_group_size_is_measured_against_the_pools_own_largest_role():
    """An earlier version capped the size factor at one pool's decode count.
    Each pool now uses its own: a 128-pod group beats a 24-pod group in a
    128-pod pool, and a full group of 6 in a 6+6 pool gets the full size
    factor."""
    big = dict(magnitude=5.0, windows_outlying=4, windows_with_data=7,
               verdict="HEADROOM", confidence="high")
    # A full group: 100 x (0.40 x 4/7 + 0.30 x 5/50 + 0.15 x 1 + 0.15 x 0.85).
    assert pg.rank_score(group_n=24, size_ref=24, **big) == 53.61
    assert pg.rank_score(group_n=128, size_ref=128, **big) > pg.rank_score(
        group_n=24, size_ref=128, **big)
    assert pg.rank_score(group_n=6, size_ref=6, **big) == pg.rank_score(
        group_n=24, size_ref=24, **big)
    # The test cluster's shape: the largest role group is prefill's 24.
    assert pg.group_size_ref({"prefill": 24, "decode": 16, "epp": 3, "proxy": 1},
                             {"prefill": 0, "decode": 0}) == 24
    assert pg.group_size_ref({"prefill": 6, "decode": 6}, {"prefill": 9, "decode": 9}) == 6
    # No expected pods declared: the census this run found, never another pool's.
    assert pg.group_size_ref(None, {"prefill": 3, "decode": 7, "unknown": 1}) == 7
    assert pg.group_size_ref({}, {"prefill": 0, "decode": 0}) == 1
