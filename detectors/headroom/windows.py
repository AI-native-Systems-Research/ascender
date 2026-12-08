"""Observation windows: ids, bounds, coverage states, lifecycle thresholds. §8.

The core idea, and the reason this module exists at all: the ledger is keyed
on DATA TIME, not on run time and not on calendar days. A burst of five runs
in one afternoon is ONE observation. A week with no runs is a week of gaps,
not a week of zeros. That is what makes a self-paced tool safe to invoke
whenever the caller likes.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from detectors.core import timing as core_timing

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def window_index(query_end: datetime, window_hours: int) -> int:
    """Which bucket of data time does this query's data fall in?

    Keyed on query_end — the timestamp the QUERIES evaluated at — so two
    processes started minutes apart that both evaluate at the same
    `--at` land in the same window, and a run started at 23:58 that
    evaluates `--at 2026-11-13T00:30Z` lands in the NEXT window, which is
    correct: its data is next window's data.
    """
    if query_end.tzinfo is None:
        raise ValueError("query_end must be timezone-aware UTC")
    secs = (query_end.astimezone(timezone.utc) - EPOCH).total_seconds()
    return int(secs // (window_hours * 3600))


def window_id(idx: int, window_hours: int) -> str:
    """Human-readable, sortable, and it encodes the length so a window id
    minted under a different window_hours can never be confused for this
    one."""
    start = EPOCH + timedelta(hours=idx * window_hours)
    return core_timing.window_id(start, window_hours * 3600)


def window_bounds(idx: int, window_hours: int) -> tuple[datetime, datetime]:
    start = EPOCH + timedelta(hours=idx * window_hours)
    return start, start + timedelta(hours=window_hours)


# ─────────────────────────────────────────────────────────────────────────────
# Coverage. Three states, and only one of them is evidence.
# ─────────────────────────────────────────────────────────────────────────────


def coverage_state(data_trust: str, run_status: str) -> str:
    """The single place this decision is made.

    A contaminated window is a GAP, not a window showing zero. A scraping
    outage drives every counter toward zero; if that were stored as a data
    window with a low value, three outages in a row would close every entry
    in the ledger as solved.

    `contaminated` is kept distinct from `gap` even though both are treated
    identically for aging and close-out, because the human fix differs: a gap
    means "run the tool", a contaminated window means "fix your scraping".
    """
    if data_trust != "ok":
        return "contaminated"       # NOT a data window with a low value
    if run_status != "ok":
        return "contaminated"
    return "data"


def should_overwrite(existing_state: str, new_state: str) -> bool:
    """Last write wins — but only among trustworthy writes.

    A legitimate re-run with corrected constants must be able to overwrite.
    A contaminated run must never overwrite good data. Good data upgrades a
    contaminated window.
    """
    if new_state != "data":
        return False            # never overwrite with contaminated/gap
    return True                 # data overwrites data (last write wins)
                                # and data overwrites contaminated (an upgrade)


# ─────────────────────────────────────────────────────────────────────────────
# Lifecycle thresholds. All counted in windows WITH DATA. Never in runs,
# never in days.
# ─────────────────────────────────────────────────────────────────────────────

MIN_WINDOWS_TO_JUDGE      = 3     # same as CLOSE_CONSECUTIVE_WINDOWS (§8.6)
COVERAGE_LOOKBACK_WINDOWS = 7     # how far back we look (CONVENTIONS §7: ≥ 3 of the last 7)
STALE_AFTER_WINDOWS       = 3     # an entry not re-measured within this many
                                  # DATA windows is reported as stale by
                                  # `status` (§13.4). Presentation only: it
                                  # does not change status or judgement.

CLOSE_RATIO = 0.25
CLOSE_CONSECUTIVE_WINDOWS = 3     # windows WITH DATA, not runs, not days

# Close at 25%, reopen at 50%. The gap is hysteresis: without it an entry
# hovering near one threshold would flap window after window and destroy the
# ledger's usefulness as a stable document.
REOPEN_RATIO = 0.50
REOPEN_CONSECUTIVE_WINDOWS = 2    # windows WITH DATA

TREND_WINDOWS = 14


def judge_coverage(states: list[str]) -> dict:
    """Window-keyed coverage facts. Pure read; no measurement.

    `states` is the coverage state of the most recent COVERAGE_LOOKBACK_WINDOWS
    windows, newest first.
    """
    recent = states[:COVERAGE_LOOKBACK_WINDOWS]
    n_data = sum(1 for s in recent if s == "data")
    # A window with no row at all ("never_run", for example before the
    # first ever run) is a gap too: nobody ran. It is counted, never left out.
    n_never = sum(1 for s in recent if s == "never_run")
    n_gap = sum(1 for s in recent if s == "gap") + n_never
    n_contaminated = sum(1 for s in recent if s == "contaminated")
    return {
        "lookback_windows": COVERAGE_LOOKBACK_WINDOWS,
        "threshold": MIN_WINDOWS_TO_JUDGE,
        # Both spellings, because the JSON output uses the explicit
        # `*_windows` names required by §10.3 while callers inside the package
        # read the short ones. One dict, one source of truth, no conversion
        # step where a count could drift.
        "data_windows": n_data,
        "gap_windows": n_gap,
        "contaminated_windows": n_contaminated,
        "data": n_data,
        "gap": n_gap,
        "contaminated": n_contaminated,
        "never_run_windows": n_never,
        "sufficient": n_data >= MIN_WINDOWS_TO_JUDGE,
    }


def age_buckets(age_windows: int) -> str:
    """Presentation marker for how long an entry has been true.

    These count independent OBSERVATIONS, not calendar time. On the default
    24h window one window is one day; at window_hours=6, '90w+' arrives after
    22 days. The report always prints window_hours so the scale is never a
    guess.
    """
    if age_windows <= 2:
        return "NEW"
    if age_windows <= 29:
        return ""
    if age_windows <= 89:
        return "30w+"
    return "90w+ — nobody has acted on this"


def below_streak(values_newest_first: list[float], threshold: float) -> int:
    """Length of the run of DATA windows below `threshold`, newest first.

    Only data windows are ever passed in. Gaps are filtered out by the caller
    before this is called: they do not extend the streak and they do not reset
    it, they are simply not observations.
    """
    streak = 0
    for v in values_newest_first:
        if v is not None and v < threshold:
            streak += 1
        else:
            break
    return streak


def above_streak(values_newest_first: list[float], threshold: float) -> int:
    streak = 0
    for v in values_newest_first:
        if v is not None and v > threshold:
            streak += 1
        else:
            break
    return streak
