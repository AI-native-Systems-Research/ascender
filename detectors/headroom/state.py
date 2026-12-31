"""The SQLite ledger. §8.

Everything in here hangs off one idea: the ledger is keyed on DATA TIME.
A window is a bucket of data time, derived from the pinned query_end. Five
runs in one afternoon all write the same window row. A week nobody ran is a
week of materialized `gap` rows.

The second idea, which is really a consequence of the first: lifecycle
counters are RECOMPUTED from `window_coverage` on every run, never incremented
in place. Incrementing is exactly what would let a burst of re-runs close an
entry in an afternoon. Recomputing makes re-running naturally idempotent.

Write order inside `record()` matters and is not arbitrary:

    1. materialize gap rows for every window since the last one
    2. upsert the window_coverage row for THIS window
    3. upsert the measurement / dark_observation row
    4. THEN evaluate lifecycle from stored coverage

Lifecycle reads the ledger, not the run. By the time it looks, this run's
number is already stored, which is why two runs in one window produce the same
lifecycle answer as one run.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from detectors.core import timing as core_timing
from detectors.headroom.errors import StateError
from detectors.headroom.opportunities.base import DarkEntry, Opportunity
from detectors.headroom.windows import (
    CLOSE_CONSECUTIVE_WINDOWS, CLOSE_RATIO, COVERAGE_LOOKBACK_WINDOWS,
    REOPEN_CONSECUTIVE_WINDOWS, REOPEN_RATIO, STALE_AFTER_WINDOWS,
    TREND_WINDOWS, above_streak, below_streak, coverage_state, judge_coverage,
    should_overwrite, window_bounds, window_id,
)

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# How far back gap back-fill will materialize rows in a single run. A first
# run against a fresh database would otherwise try to insert 20,000 gap rows
# back to the epoch, which is both useless and slow: there was no ledger then,
# so "nobody ran the tool" is not a meaningful observation about those windows.
MAX_GAP_BACKFILL = 400


def _now() -> str:
    return core_timing.utc_now().isoformat(timespec="seconds")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _j(obj: Any) -> Optional[str]:
    """JSON, or NULL. Never the string 'null' — a consumer reading that back
    gets a real None instead of a four-character surprise."""
    if obj is None:
        return None
    return json.dumps(obj, default=str)


@dataclass
class RunRecord:
    """Everything the `run` row needs. Assembled by the CLI, not by models."""

    window_index: int
    window_hours: int
    window_id: str
    query_end: datetime
    started_at: str
    mode: str
    lookback_hours: int
    guard_window_days: int
    code_version: str
    cost_model_hash: str
    epp_scope: str
    prom_url: str
    invoked_by: Optional[str] = None
    stale_endpoints_max: Optional[float] = None
    data_trust: str = "ok"
    data_trust_reason: Optional[str] = None
    tier_cap: Optional[str] = None


class Ledger:
    """A connection to the ledger database.

    Read-only against the CLUSTER by construction: this class never sees a
    Prometheus client. It only receives already-computed results.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")

    # ── setup ────────────────────────────────────────────────────────────

    @classmethod
    def initialize(cls, path: str | Path) -> "Ledger":
        ledger = cls(path)
        ledger.apply_schema()
        return ledger

    @classmethod
    def scratch_copy(cls, path: Optional[str | Path]) -> "Ledger":
        """A what-if run's ledger: an in-memory copy of the real one.

        The real database is opened read-only and copied; the run reads its
        history and every write goes to the copy, which is gone when the
        run ends. With no real database (a new pool's empty state folder)
        the copy starts empty, with the schema. The real state is never
        changed by a what-if.
        """
        ledger = cls.__new__(cls)
        ledger.path = ":memory:"
        ledger.conn = sqlite3.connect(":memory:")
        if path is not None:
            # With no unmerged WAL, everything is in the main file: open it
            # as immutable, so SQLite creates and touches no file beside it
            # (and a read-only folder works). With a non-empty -wal file,
            # its rows are needed, so open read-only and let SQLite read it.
            wal = Path(f"{path}-wal")
            pending = wal.is_file() and wal.stat().st_size > 0
            uri = Path(path).resolve().as_uri() + (
                "?mode=ro" if pending else "?mode=ro&immutable=1")
            src = sqlite3.connect(uri, uri=True)
            try:
                src.backup(ledger.conn)
            finally:
                src.close()
        ledger.conn.row_factory = sqlite3.Row
        ledger.conn.execute("PRAGMA foreign_keys = ON")
        if path is None:
            ledger.apply_schema()
        return ledger

    def apply_schema(self) -> None:
        if not SCHEMA_PATH.exists():
            raise StateError(f"schema.sql not found at {SCHEMA_PATH}")
        self.conn.executescript(SCHEMA_PATH.read_text())
        self.conn.commit()

    def schema_sql(self) -> str:
        return SCHEMA_PATH.read_text()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ── registry ─────────────────────────────────────────────────────────

    def known_entry_ids(self) -> set[str]:
        return {
            r["entry_id"]
            for r in self.conn.execute("SELECT entry_id FROM entry_registry")
        }

    def assert_registered(self, entry_id: str) -> None:
        """§8.4 rule 4. A typo is a hard error, not a new entry.

        Without this, renaming an entry_id by accident forks its history into
        a brand-new entry that looks NEW and has no baseline — which would
        read as "a fresh problem appeared" when nothing happened at all.
        """
        if entry_id not in self.known_entry_ids():
            raise StateError(
                f"entry_id {entry_id!r} is not in entry_registry. Entry IDs "
                f"are assigned once by a human and never minted at runtime "
                f"(§8.4). If this is a new model, add it to schema.sql."
            )

    def registry_row(self, entry_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM entry_registry WHERE entry_id = ?", (entry_id,)
        ).fetchone()

    # ── run rows ─────────────────────────────────────────────────────────

    def start_run(self, rec: RunRecord) -> int:
        start, end = window_bounds(rec.window_index, rec.window_hours)
        cur = self.conn.execute(
            """INSERT INTO run (
                   window_index, window_hours, window_id, query_end,
                   window_start, window_end, started_at, invoked_by, mode,
                   lookback_hours, guard_window_days, code_version,
                   cost_model_hash, epp_scope, prom_url, stale_endpoints_max,
                   data_trust, data_trust_reason, tier_cap, status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'running')""",
            (rec.window_index, rec.window_hours, rec.window_id,
             _iso(rec.query_end), _iso(start), _iso(end), rec.started_at,
             rec.invoked_by, rec.mode, rec.lookback_hours,
             rec.guard_window_days, rec.code_version, rec.cost_model_hash,
             rec.epp_scope, rec.prom_url, rec.stale_endpoints_max,
             rec.data_trust, rec.data_trust_reason, rec.tier_cap),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_run_trust(self, run_id: int, rec: RunRecord) -> None:
        """Lower a run's data trust after it started (for example: replies
        missing from a snapshot were found while the models ran)."""
        self.conn.execute(
            "UPDATE run SET data_trust = ?, data_trust_reason = ?, tier_cap = ? "
            "WHERE run_id = ?",
            (rec.data_trust, rec.data_trust_reason, rec.tier_cap, run_id))
        self.conn.commit()

    def finish_run(self, run_id: int, status: str,
                   error: Optional[str] = None) -> None:
        self.conn.execute(
            "UPDATE run SET status = ?, error = ?, finished_at = ? "
            "WHERE run_id = ?",
            (status, error, _now(), run_id),
        )
        self.conn.commit()

    def previous_run(self, run_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM run WHERE run_id < ? AND status = 'ok' "
            "ORDER BY run_id DESC LIMIT 1", (run_id,)
        ).fetchone()

    def last_run(self) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM run ORDER BY run_id DESC LIMIT 1"
        ).fetchone()

    # ── window coverage ──────────────────────────────────────────────────

    def newest_coverage_window(self, window_hours: int) -> Optional[int]:
        row = self.conn.execute(
            "SELECT MAX(window_index) AS w FROM window_coverage "
            "WHERE window_hours = ?", (window_hours,)
        ).fetchone()
        return None if row is None or row["w"] is None else int(row["w"])

    def backfill_gaps(self, window_index: int, window_hours: int) -> list[int]:
        """Materialize a `gap` row for every window nobody ran in. §8.2.2.

        Materializing rather than inferring means "we never looked" is a
        stored fact you can query, and it turns "3 consecutive windows with
        data" into a simple query instead of date arithmetic.
        """
        newest = self.newest_coverage_window(window_hours)
        if newest is None:
            return []
        first_missing = newest + 1
        if first_missing >= window_index:
            return []
        if window_index - first_missing > MAX_GAP_BACKFILL:
            first_missing = window_index - MAX_GAP_BACKFILL
        created: list[int] = []
        for idx in range(first_missing, window_index):
            start, end = window_bounds(idx, window_hours)
            self.conn.execute(
                """INSERT OR IGNORE INTO window_coverage (
                       window_index, window_hours, window_id, window_start,
                       window_end, state, state_reason, run_id, run_count,
                       recorded_at)
                   VALUES (?,?,?,?,?, 'gap', ?, NULL, 0, ?)""",
                (idx, window_hours, window_id(idx, window_hours),
                 _iso(start), _iso(end),
                 "no run landed in this window — this is NOT a zero", _now()),
            )
            created.append(idx)
        self.conn.commit()
        return created

    def record_coverage(self, run_id: int, rec: RunRecord,
                        run_status: str = "ok") -> dict[str, Any]:
        """Upsert this window's coverage row. Returns what happened.

        The returned dict's `overwrote` flag is what drives supersede
        bookkeeping, so the decision lives here and not in two places.
        `state` is the window's state after this run; `run_state` is this
        run's own. They differ when an untrusted run comes again on a day
        that already has good data: the day stays `data`, the run is not.
        """
        new_state = coverage_state(rec.data_trust, run_status)
        existing = self.conn.execute(
            "SELECT * FROM window_coverage "
            "WHERE window_hours = ? AND window_index = ?",
            (rec.window_hours, rec.window_index),
        ).fetchone()
        start, end = window_bounds(rec.window_index, rec.window_hours)

        if existing is None:
            self.conn.execute(
                """INSERT INTO window_coverage (
                       window_index, window_hours, window_id, window_start,
                       window_end, state, state_reason, run_id, run_count,
                       superseded_count, data_trust, recorded_at)
                   VALUES (?,?,?,?,?,?,?,?,1,0,?,?)""",
                (rec.window_index, rec.window_hours, rec.window_id,
                 _iso(start), _iso(end), new_state, rec.data_trust_reason,
                 run_id, rec.data_trust, _now()),
            )
            self.conn.commit()
            return {"state": new_state, "run_state": new_state,
                    "previous_state": None,
                    "overwrote": False, "first_run_in_window": True,
                    "run_count": 1}

        prev_state = existing["state"]
        overwrite = should_overwrite(prev_state, new_state)
        run_count = int(existing["run_count"]) + 1
        if overwrite:
            self.conn.execute(
                """UPDATE window_coverage
                      SET state = ?, state_reason = ?, run_id = ?,
                          run_count = ?, superseded_count = superseded_count + 1,
                          data_trust = ?, recorded_at = ?
                    WHERE window_hours = ? AND window_index = ?""",
                (new_state, rec.data_trust_reason, run_id, run_count,
                 rec.data_trust, _now(), rec.window_hours, rec.window_index),
            )
        else:
            # The run is still counted — it happened — but it does not get to
            # change the window's state. Overwriting good data with untrusted
            # data would be strictly worse than ignoring the run (§8.2.3).
            self.conn.execute(
                """UPDATE window_coverage SET run_count = ?, recorded_at = ?
                    WHERE window_hours = ? AND window_index = ?""",
                (run_count, _now(), rec.window_hours, rec.window_index),
            )
        self.conn.commit()
        return {"state": new_state if overwrite else prev_state,
                "run_state": new_state,
                "previous_state": prev_state, "overwrote": overwrite,
                "first_run_in_window": False, "run_count": run_count}

    def recent_coverage_states(self, window_hours: int,
                               n: int = COVERAGE_LOOKBACK_WINDOWS,
                               ending_at: Optional[int] = None) -> list[str]:
        """The coverage state of the `n` windows ending at `ending_at`,
        newest first (default: the newest window with a row).

        These are the n windows before the window being judged, not the
        newest n rows. A window with no row at all, even one before the
        first ever run, is a gap: nobody ran ("never_run"). Missing is never
        left out of the count.
        """
        if ending_at is None:
            ending_at = self.newest_coverage_window(window_hours)
            if ending_at is None:
                return []
        rows = {
            int(r["window_index"]): r["state"] for r in self.conn.execute(
                "SELECT window_index, state FROM window_coverage "
                "WHERE window_hours = ? AND window_index BETWEEN ? AND ?",
                (window_hours, ending_at - n + 1, ending_at))
        }
        return [rows.get(i, "never_run") for i in range(ending_at, ending_at - n, -1)]

    def coverage_summary(self, window_hours: int = 24,
                         n: int = COVERAGE_LOOKBACK_WINDOWS,
                         ending_at: Optional[int] = None) -> dict[str, Any]:
        return judge_coverage(
            self.recent_coverage_states(window_hours, n, ending_at))

    # ── measurements ─────────────────────────────────────────────────────

    def _supersede_reason(self, old: sqlite3.Row, rec: RunRecord,
                          old_run: Optional[sqlite3.Row],
                          new_outcome: str,
                          prev_coverage_state: Optional[str]) -> tuple[str, str]:
        """Why a window's measurement is being replaced. §8.9.

        This is the recorded answer to "did the cluster change or did we?".
        The window did not change and the data did not change, so if the
        number moved, WE moved.
        """
        if prev_coverage_state in ("contaminated", "gap"):
            return ("data_trust_improved",
                    f"coverage state {prev_coverage_state!r} upgraded to 'data'")
        if old_run is not None:
            if old_run["cost_model_hash"] != rec.cost_model_hash:
                return ("cost_model_changed",
                        f"cost_model_hash {old_run['cost_model_hash'][:12]} -> "
                        f"{rec.cost_model_hash[:12]}; the two numbers are not "
                        f"comparable")
            if old_run["code_version"] != rec.code_version:
                return ("code_version_changed",
                        f"code_version {old_run['code_version']} -> "
                        f"{rec.code_version}")
        return ("rerun_same_inputs",
                "nothing changed; an honest re-run in the same window. Last "
                "write still wins.")

    def _archive(self, old: sqlite3.Row, new_run_id: int, rec: RunRecord,
                 reason: str, detail: str,
                 old_cost_model_hash: Optional[str]) -> None:
        self.conn.execute(
            """INSERT INTO measurement_superseded (
                   old_run_id, new_run_id, entry_id, window_index,
                   window_hours, window_id, old_value, old_unit, old_tier,
                   old_outcome, old_arithmetic_json, old_assumptions_json,
                   old_cost_model_hash, old_model_version, superseded_reason,
                   superseded_detail, superseded_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (old["run_id"], new_run_id, old["entry_id"], old["window_index"],
             old["window_hours"], old["window_id"], old["value"], old["unit"],
             old["tier"], old["outcome"], old["arithmetic_json"],
             old["assumptions_json"], old_cost_model_hash,
             old["model_version"], reason, detail, _now()),
        )

    def upsert_measurement(self, run_id: int, rec: RunRecord,
                           entry: Opportunity | DarkEntry,
                           coverage: dict[str, Any],
                           rank: Optional[int] = None,
                           score: Optional[float] = None) -> dict[str, Any]:
        """One row per (window, entry). Last write wins; the loser is kept.

        Returns a dict describing what happened, for the report's
        "this window was re-measured" line.
        """
        self.assert_registered(entry.entry_id)

        if isinstance(entry, DarkEntry):
            outcome, value, unit, tier = "dark", None, None, None
            secondary = tier_map = arithmetic = assumptions = None
            caveats = list(entry.caveats)
            guards = [g.as_record() for g in entry.guards]
            queries = None
            reason = entry.detection
            model_version = entry.model_version
            discount = None
        elif entry.status == "suppressed":
            outcome, value, unit, tier = "suppressed", None, None, None
            secondary = tier_map = None
            arithmetic = [a.as_record() for a in entry.arithmetic]
            assumptions = [a.as_record() for a in entry.assumptions]
            caveats = list(entry.caveats)
            guards = [g.as_record() for g in entry.guards]
            queries = list(entry.queries)
            reason = entry.suppressed_reason
            model_version = entry.model_version
            discount = entry.discount_applied
        else:
            outcome = "measured"
            value, unit = entry.recoverable, entry.unit
            tier = entry.tier_for(entry.unit) or entry.tier
            secondary = dict(entry.recoverable_secondary)
            tier_map = dict(entry.tier_map)
            arithmetic = [a.as_record() for a in entry.arithmetic]
            assumptions = [a.as_record() for a in entry.assumptions]
            caveats = list(entry.caveats)
            guards = [g.as_record() for g in entry.guards]
            queries = list(entry.queries)
            reason = entry.tier_reason
            model_version = entry.model_version
            discount = entry.discount_applied

        existing = self.conn.execute(
            "SELECT * FROM measurement "
            "WHERE window_hours = ? AND window_index = ? AND entry_id = ?",
            (rec.window_hours, rec.window_index, entry.entry_id),
        ).fetchone()

        result: dict[str, Any] = {"superseded": False, "refused": False,
                                  "write_count": 1}

        if not coverage["overwrote"] and coverage["previous_state"] == "data":
            # A contaminated run on a day that already has good data. It may
            # not replace a good measurement, and it may not add one either:
            # a row stored here would count as that day's good data later.
            # Refuse, loudly and in the event log.
            if existing is not None:
                detail = (
                    f"a run with data_trust={rec.data_trust!r} tried to "
                    f"replace the measurement already recorded for "
                    f"{rec.window_id}. Refused: overwriting good data with "
                    f"untrusted data would be strictly worse than no-op.")
            else:
                detail = (
                    f"a run with data_trust={rec.data_trust!r} tried to add "
                    f"a measurement to {rec.window_id}, which already has "
                    f"good data. Refused: it would count as good data.")
            self.add_event(entry.entry_id, run_id, rec, "overwrite_refused",
                           detail=detail)
            result["refused"] = True
            return result

        if existing is not None:
            old_run = self.conn.execute(
                "SELECT * FROM run WHERE run_id = ?", (existing["run_id"],)
            ).fetchone()
            srsn, sdetail = self._supersede_reason(
                existing, rec, old_run, outcome, coverage["previous_state"])
            self._archive(
                existing, run_id, rec, srsn, sdetail,
                old_run["cost_model_hash"] if old_run else None)
            self.conn.execute(
                "DELETE FROM measurement WHERE measurement_id = ?",
                (existing["measurement_id"],),
            )
            result["superseded"] = True
            result["supersede_reason"] = srsn
            result["supersede_detail"] = sdetail
            result["old_value"] = existing["value"]
            result["old_run_id"] = existing["run_id"]
            result["write_count"] = int(existing["write_count"]) + 1
            self.add_event(
                entry.entry_id, run_id, rec, "measurement_superseded",
                from_value=existing["value"], to_value=value,
                detail=(
                    f"re-measured in the same window ({rec.window_id}): run "
                    f"{run_id} supersedes run {existing['run_id']}. {sdetail}"
                ),
            )

        self.conn.execute(
            """INSERT INTO measurement (
                   run_id, entry_id, window_index, window_hours, window_id,
                   query_end, write_count, value, unit, tier, secondary_json,
                   tier_map_json, rank, score, outcome, outcome_reason,
                   arithmetic_json, assumptions_json, guards_json,
                   queries_json, caveats_json, discount_applied, model_version)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, entry.entry_id, rec.window_index, rec.window_hours,
             rec.window_id, _iso(rec.query_end), result["write_count"],
             value, unit, tier, _j(secondary), _j(tier_map), rank, score,
             outcome, reason, _j(arithmetic), _j(assumptions), _j(guards),
             _j(queries), _j(caveats), discount, model_version),
        )
        self.conn.commit()
        return result

    def record_dark(self, run_id: int, rec: RunRecord,
                    entry: DarkEntry) -> None:
        """The dark detail row. NO VALUE COLUMN — see §8.3 and §14.5.

        Note there is no `value` argument here either. Even if a future caller
        wanted to pass one, there is nowhere for it to go.
        """
        self.assert_registered(entry.entry_id)
        self.conn.execute(
            "DELETE FROM dark_observation "
            "WHERE window_hours = ? AND window_index = ? AND entry_id = ?",
            (rec.window_hours, rec.window_index, entry.entry_id),
        )
        self.conn.execute(
            """INSERT INTO dark_observation (
                   run_id, entry_id, window_index, window_hours, window_id,
                   query_end, detection_mode, series_count, increase_7d,
                   absent_over_7d, detection_query, metrics_json, fix,
                   fix_kind, cost_of_fix, blocked_entry_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, entry.entry_id, rec.window_index, rec.window_hours,
             rec.window_id, _iso(rec.query_end), entry.detection_mode,
             entry.series_count, entry.increase_7d, entry.absent_over_7d,
             entry.detection_query or entry.detection or "(none recorded)",
             _j(list(entry.metrics)), entry.fix, entry.fix_kind,
             entry.cost_of_fix, entry.blocked_entry_id),
        )
        self.conn.commit()

    def recent_data_windows(self, entry_id: str, window_hours: int,
                            n: int) -> list[sqlite3.Row]:
        """The most recent n windows with TRUSTED data for this entry.

        Gaps and contaminated windows are filtered out — not treated as zeros
        and not treated as passes. They are simply absent from the evidence.
        """
        return list(self.conn.execute(
            "SELECT m.value, m.unit, m.tier, c.window_index, c.window_id "
            "FROM measurement m "
            "JOIN window_coverage c USING (window_hours, window_index) "
            "WHERE m.entry_id = ? AND m.window_hours = ? "
            "  AND c.state = 'data' AND m.outcome = 'measured' "
            "ORDER BY c.window_index DESC LIMIT ?",
            (entry_id, window_hours, n),
        ))

    def observed_window_count(self, entry_id: str, window_hours: int) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM measurement m "
            "JOIN window_coverage c USING (window_hours, window_index) "
            "WHERE m.entry_id = ? AND m.window_hours = ? AND c.state = 'data'",
            (entry_id, window_hours),
        ).fetchone()
        return int(row["n"])

    def trend(self, entry_id: str, window_hours: int = 24,
              n: int = TREND_WINDOWS) -> list[dict[str, Any]]:
        """Trend INCLUDING gaps, newest last.

        A gap comes back with value None, never 0. A consumer plotting this
        cannot accidentally draw a week nobody ran as a drop to the floor.
        """
        rows = list(self.conn.execute(
            "SELECT c.window_index, c.window_id, c.state, m.value, m.unit, "
            "       m.tier, m.outcome "
            "FROM window_coverage c "
            "LEFT JOIN measurement m "
            "       ON m.window_index = c.window_index "
            "      AND m.window_hours = c.window_hours "
            "      AND m.entry_id = ? "
            "WHERE c.window_hours = ? "
            "ORDER BY c.window_index DESC LIMIT ?",
            (entry_id, window_hours, n),
        ))
        out = []
        for r in reversed(rows):
            out.append({
                "window_index": r["window_index"],
                "window_id": r["window_id"],
                "state": r["state"],
                "value": r["value"] if r["state"] == "data" else None,
                "unit": r["unit"],
                "tier": r["tier"],
                "outcome": r["outcome"],
            })
        return out

    # ── events ───────────────────────────────────────────────────────────

    def add_event(self, entry_id: str, run_id: int, rec: RunRecord,
                  event_type: str, detail: str,
                  from_value: Optional[float] = None,
                  to_value: Optional[float] = None,
                  from_tier: Optional[str] = None,
                  to_tier: Optional[str] = None) -> None:
        self.conn.execute(
            """INSERT INTO entry_event (
                   entry_id, run_id, window_index, window_hours, window_id,
                   occurred_at, event_type, from_value, to_value, from_tier,
                   to_tier, detail)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (entry_id, run_id, rec.window_index, rec.window_hours,
             rec.window_id, _now(), event_type, from_value, to_value,
             from_tier, to_tier, detail),
        )
        self.conn.commit()

    def events(self, entry_id: Optional[str] = None,
               limit: int = 50) -> list[sqlite3.Row]:
        if entry_id:
            return list(self.conn.execute(
                "SELECT * FROM entry_event WHERE entry_id = ? "
                "ORDER BY event_id DESC LIMIT ?", (entry_id, limit)))
        return list(self.conn.execute(
            "SELECT * FROM entry_event ORDER BY event_id DESC LIMIT ?",
            (limit,)))

    # ── entry state and lifecycle ────────────────────────────────────────

    def entry_state(self, entry_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM entry_state WHERE entry_id = ?", (entry_id,)
        ).fetchone()

    def all_entry_states(self) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT s.*, r.title, r.category FROM entry_state s "
            "JOIN entry_registry r USING (entry_id) "
            "ORDER BY s.current_score DESC NULLS LAST, s.entry_id"))

    def update_lifecycle(self, run_id: int, rec: RunRecord,
                         entry: Opportunity | DarkEntry,
                         coverage: dict[str, Any],
                         close_floor: float = 0.0,
                         rank: Optional[int] = None,
                         score: Optional[float] = None,
                         close_out_blocked: bool = False,
                         close_out_block_reason: str = "",
                         measurement_refused: bool = False) -> dict[str, Any]:
        """Recompute this entry's lifecycle FROM STORED COVERAGE. §8.5-§8.8.

        No counter is incremented here. Every number is derived from
        window_coverage joined to measurement, which is what makes five runs
        in one afternoon produce the same answer as one.

        `measurement_refused` is the other half of the overwrite refusal in
        upsert_measurement, and without it the refusal leaks. Refusing to
        store the measurement row stops the contaminated value from entering
        the HISTORY, but entry_state.current_value is what the report and
        `show` display, and that was still being overwritten from the
        in-memory entry — so a broken scrape could not corrupt the trend but
        could still corrupt the headline, which is the number a reader
        actually sees. A refused measurement must be a complete no-op for the
        entry's live state.
        """
        self.assert_registered(entry.entry_id)
        if measurement_refused:
            existing = self.entry_state(entry.entry_id)
            cov = self.coverage_summary(rec.window_hours,
                                        ending_at=rec.window_index)
            return {
                "status": existing["status"] if existing else None,
                "judgement": ("sufficient_coverage" if cov["sufficient"]
                              else "insufficient_coverage"),
                "new_entry": False,
                "events": [],
                "refused": True,
                "coverage": cov,
            }
        existing = self.entry_state(entry.entry_id)
        w = rec.window_index
        is_dark = isinstance(entry, DarkEntry)
        suppressed = (not is_dark) and entry.status == "suppressed"
        has_value = (not is_dark) and not suppressed

        value = entry.recoverable if has_value else None
        unit = entry.unit if has_value else None
        tier = (entry.tier_for(entry.unit) or entry.tier) if has_value else None

        cov = self.coverage_summary(rec.window_hours,
                                    ending_at=rec.window_index)
        judgement = ("sufficient_coverage" if cov["sufficient"]
                     else "insufficient_coverage")
        this_window_is_data = coverage["state"] == "data"
        # Baseline and peak come from data windows only, and only from a
        # trusted run. A contaminated window is a gap: its low numbers from
        # a broken scrape must not become the baseline the close-out
        # threshold is measured against. The window's state alone does not
        # say this run is trusted: an untrusted run on a day that already
        # has good data leaves the day `data`.
        run_is_data = coverage.get("run_state", coverage["state"]) == "data"
        counts = has_value and this_window_is_data and run_is_data

        events: list[tuple[str, str, Optional[float], Optional[float]]] = []

        if existing is None:
            start, _ = window_bounds(w, rec.window_hours)
            status = "dark" if is_dark else (
                "suppressed" if suppressed else "open")
            self.conn.execute(
                """INSERT INTO entry_state (
                       entry_id, status, judgement, first_seen_window,
                       last_data_window, last_eval_window,
                       first_seen_window_id, first_seen_at, age_windows,
                       observed_windows, gap_windows_since_first_seen,
                       consecutive_data_windows_open,
                       consecutive_data_windows_below, current_value,
                       current_unit, current_tier, current_rank, current_score,
                       baseline_value, baseline_window, peak_value,
                       peak_window, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,0,?,0,?,0,?,?,?,?,?,?,?,?,?,?)""",
                (entry.entry_id, status, judgement, w, w, w,
                 rec.window_id, _iso(start),
                 1 if this_window_is_data else 0,
                 1 if (this_window_is_data and has_value) else 0,
                 value, unit, tier, rank, score,
                 value if counts else None, w if counts else None,
                 value if counts else None, w if counts else None, _now()),
            )
            self.conn.commit()
            events.append(
                ("went_dark" if is_dark else
                 "suppressed" if suppressed else "opened",
                 f"first seen in {rec.window_id}", None, value))
            for etype, detail, fv, tv in events:
                self.add_event(entry.entry_id, run_id, rec, etype, detail,
                               from_value=fv, to_value=tv)
            return {"status": status, "judgement": judgement,
                    "new_entry": True, "events": [e[0] for e in events],
                    "coverage": cov}

        prev_status = existing["status"]
        prev_tier = existing["current_tier"]
        prev_value = existing["current_value"]
        first_seen = int(existing["first_seen_window"])

        age_windows = max(0, w - first_seen)
        observed_windows = self.observed_window_count(
            entry.entry_id, rec.window_hours)
        # The invariant in the DDL is observed_windows <= age_windows + 1.
        # A ledger whose window_hours changed mid-life can break that, so
        # clamp here rather than letting the CHECK abort the run: the number
        # is presentational and the alternative is losing the whole update.
        observed_windows = min(observed_windows, age_windows + 1)
        gap_windows = max(0, age_windows - observed_windows + 1)

        baseline = existing["baseline_value"]
        baseline_window = existing["baseline_window"]
        peak = existing["peak_value"]
        peak_window = existing["peak_window"]
        if counts and (peak is None or value > peak):
            peak, peak_window = value, w
        if baseline is None and counts:
            baseline, baseline_window = value, w

        # Streaks, recomputed from the stored data windows.
        recent = self.recent_data_windows(
            entry.entry_id, rec.window_hours,
            max(CLOSE_CONSECUTIVE_WINDOWS, REOPEN_CONSECUTIVE_WINDOWS))
        recent_values = [r["value"] for r in recent]

        threshold = None
        below = 0
        if baseline is not None:
            ratio_threshold = baseline * CLOSE_RATIO
            threshold = (min(ratio_threshold, close_floor) if close_floor
                         else ratio_threshold)
            below = below_streak(recent_values, threshold)
        open_streak = len([v for v in recent_values if v is not None])

        status = prev_status
        close_reason = existing["close_reason"]
        closed_window = existing["closed_window"]
        reopened_count = int(existing["reopened_count"])
        last_reopened = existing["last_reopened_window"]

        if is_dark:
            if prev_status != "dark":
                events.append(("went_dark",
                               f"{entry.detection_mode}: {entry.detection}",
                               prev_value, None))
            status = "dark"
        elif suppressed:
            if prev_status != "suppressed":
                events.append(("suppressed", entry.suppressed_reason,
                               prev_value, None))
            status = "suppressed"
        else:
            if prev_status == "dark":
                events.append(("came_back_from_dark",
                               "the blocking metric now returns usable series",
                               None, value))
                status = "open"
            elif prev_status == "suppressed":
                events.append(("unsuppressed",
                               "model preconditions hold again", None, value))
                status = "open"

            if status == "closed":
                # §8.7 reopen: above 50% of the ORIGINAL baseline for 2
                # consecutive data windows. Only a trusted run reopens, as
                # its value becomes the new baseline; an untrusted run waits
                # for the next trusted one.
                if baseline is not None and counts:
                    reopen_threshold = baseline * REOPEN_RATIO
                    if (above_streak(recent_values, reopen_threshold)
                            >= REOPEN_CONSECUTIVE_WINDOWS
                            and cov["sufficient"]):
                        reopened_count += 1
                        last_reopened = w
                        status = "open"
                        closed_window = None
                        close_reason = None
                        # Baseline resets to the reopening value so "down 40%"
                        # after a reopen means down from the reopen. first_seen
                        # does NOT reset: an entry that has come back three
                        # times should look old.
                        baseline, baseline_window = value, w
                        below = 0
                        events.append((
                            "reopened",
                            f"value returned above {REOPEN_RATIO:.0%} of "
                            f"baseline for {REOPEN_CONSECUTIVE_WINDOWS} "
                            f"consecutive data windows "
                            f"(reopen #{reopened_count})",
                            None, value))
            elif status == "open" and cov["sufficient"] and threshold is not None:
                enough = len(recent) >= CLOSE_CONSECUTIVE_WINDOWS
                if (enough and below >= CLOSE_CONSECUTIVE_WINDOWS
                        and not close_out_blocked):
                    status = "closed"
                    closed_window = w
                    close_reason = (
                        f"headline value below {CLOSE_RATIO:.0%} of baseline "
                        f"({threshold:.4g}) for {below} consecutive data "
                        f"windows"
                    )
                    events.append(("closed", close_reason, baseline, value))
                elif (enough and below >= CLOSE_CONSECUTIVE_WINDOWS
                        and close_out_blocked):
                    events.append((
                        "coverage_insufficient",
                        f"close-out conditions met but BLOCKED: "
                        f"{close_out_block_reason}",
                        None, None))

        if tier and prev_tier and tier != prev_tier:
            events.append(("tier_changed",
                           f"tier moved {prev_tier} -> {tier}", None, None))
        if judgement != existing["judgement"]:
            events.append((
                "coverage_insufficient" if judgement == "insufficient_coverage"
                else "coverage_restored",
                f"{cov['data_windows']} of the last {cov['lookback_windows']} "
                f"windows have data ({cov['gap_windows']} gaps, "
                f"{cov['contaminated_windows']} contaminated)",
                None, None))
        if (has_value and prev_value not in (None, 0)
                and abs(value - prev_value) / abs(prev_value) > 0.5):
            events.append(("value_jumped",
                           f"value moved {prev_value:.4g} -> {value:.4g}, "
                           f"more than 50%", prev_value, value))

        last_data_window = (w if (this_window_is_data and has_value)
                            else int(existing["last_data_window"]))
        last_eval_window = (w if this_window_is_data
                            else int(existing["last_eval_window"]))

        self.conn.execute(
            """UPDATE entry_state SET
                   status = ?, judgement = ?, last_data_window = ?,
                   last_eval_window = ?, closed_window = ?, close_reason = ?,
                   reopened_count = ?, last_reopened_window = ?,
                   age_windows = ?, observed_windows = ?,
                   gap_windows_since_first_seen = ?,
                   consecutive_data_windows_open = ?,
                   consecutive_data_windows_below = ?,
                   current_value = ?, current_unit = ?, current_tier = ?,
                   current_rank = ?, current_score = ?, baseline_value = ?,
                   baseline_window = ?, peak_value = ?, peak_window = ?,
                   updated_at = ?
               WHERE entry_id = ?""",
            (status, judgement, last_data_window, last_eval_window,
             closed_window, close_reason, reopened_count, last_reopened,
             age_windows, observed_windows, gap_windows,
             min(open_streak, observed_windows), min(below, observed_windows),
             value, unit, tier, rank, score, baseline, baseline_window,
             peak, peak_window, _now(), entry.entry_id),
        )
        self.conn.commit()

        for etype, detail, fv, tv in events:
            self.add_event(entry.entry_id, run_id, rec, etype, detail,
                           from_value=fv, to_value=tv)

        return {
            "status": status, "judgement": judgement, "new_entry": False,
            "events": [e[0] for e in events], "coverage": cov,
            "age_windows": age_windows, "observed_windows": observed_windows,
            "gap_windows": gap_windows,
            "consecutive_data_windows_below": below,
            "close_threshold": threshold, "baseline_value": baseline,
            "peak_value": peak, "reopened_count": reopened_count,
            "is_stale": (last_eval_window is not None
                         and w - last_eval_window > STALE_AFTER_WINDOWS),
        }

    # ── provenance diffs and pinned constants ────────────────────────────

    def provenance_change(self, run_id: int,
                          rec: RunRecord) -> Optional[dict[str, str]]:
        """§8.9. Did the cluster change, or did we?"""
        prev = self.previous_run(run_id)
        if prev is None:
            return None
        if prev["cost_model_hash"] != rec.cost_model_hash:
            return {
                "kind": "cost_model_changed",
                "detail": (
                    f"Constants changed since the last run "
                    f"({prev['window_id']}, hash "
                    f"{prev['cost_model_hash'][:12]}). Window-over-window "
                    f"deltas may reflect our own changes rather than the "
                    f"cluster's."
                ),
                "last_matching_window": self._last_window_with_hash(
                    rec.cost_model_hash, run_id),
            }
        if prev["code_version"] != rec.code_version:
            return {
                "kind": "code_version_changed",
                "detail": (
                    f"Model code changed since the last run "
                    f"({prev['code_version']} -> {rec.code_version}). "
                    f"Deltas may reflect our own changes."
                ),
                "last_matching_window": None,
            }
        return None

    def _last_window_with_hash(self, cost_model_hash: str,
                               before_run_id: int) -> Optional[str]:
        row = self.conn.execute(
            "SELECT window_id FROM run WHERE cost_model_hash = ? "
            "AND run_id < ? AND status = 'ok' ORDER BY run_id DESC LIMIT 1",
            (cost_model_hash, before_run_id),
        ).fetchone()
        return None if row is None else row["window_id"]

    def record_pinned_constants(self, run_id: int,
                                pinned: list[dict[str, Any]]) -> list[dict]:
        """One row per pinned constant, with its human-verified age. §5.4.

        A value not given, or given with no `verified_on` date, has nothing
        a person checked and no age: it gets no row (issue #19). The run's
        output lists it, with a warning."""
        stale = []
        for p in pinned:
            if not p.get("given", True) or not p.get("dated", True) \
                    or p.get("verified_on") in (None, ""):
                continue
            self.conn.execute(
                """INSERT OR REPLACE INTO pinned_constant_check (
                       run_id, key, value_json, verified_on, age_days,
                       is_stale, used_by_json)
                   VALUES (?,?,?,?,?,?,?)""",
                (run_id, p["key"], _j(p.get("value")), p["verified_on"],
                 int(p["age_days"]), 1 if p["is_stale"] else 0,
                 _j(p.get("used_by", []))),
            )
            if p["is_stale"]:
                stale.append(p)
        self.conn.commit()
        return stale

    # ── pruning ──────────────────────────────────────────────────────────

    def prune(self, keep_windows: int, window_hours: int = 24,
              dry_run: bool = True) -> dict[str, int]:
        """Drop history older than keep_windows. §13.3.

        `measurement_superseded` is never pruned ahead of `measurement`: the
        audit trail outliving the thing it audits is the only safe direction.
        """
        newest = self.newest_coverage_window(window_hours)
        if newest is None:
            return {"cutoff_window": 0, "measurements": 0, "dark": 0,
                     "events": 0, "runs": 0, "coverage": 0, "superseded": 0}
        cutoff = newest - keep_windows
        counts = {}
        for name, sql in (
            ("measurements", "SELECT COUNT(*) AS n FROM measurement "
                             "WHERE window_hours = ? AND window_index < ?"),
            ("dark", "SELECT COUNT(*) AS n FROM dark_observation "
                     "WHERE window_hours = ? AND window_index < ?"),
            ("events", "SELECT COUNT(*) AS n FROM entry_event "
                       "WHERE window_hours = ? AND window_index < ?"),
            ("runs", "SELECT COUNT(*) AS n FROM run "
                     "WHERE window_hours = ? AND window_index < ?"),
            ("coverage", "SELECT COUNT(*) AS n FROM window_coverage "
                         "WHERE window_hours = ? AND window_index < ?"),
            ("superseded", "SELECT COUNT(*) AS n FROM measurement_superseded "
                           "WHERE window_hours = ? AND window_index < ?"),
        ):
            counts[name] = int(self.conn.execute(
                sql, (window_hours, cutoff)).fetchone()["n"])
        counts["cutoff_window"] = cutoff
        if dry_run:
            return counts
        # Order: children before parents, and superseded LAST so the audit
        # trail is the final thing to go.
        self.conn.execute(
            "DELETE FROM measurement WHERE window_hours = ? "
            "AND window_index < ?", (window_hours, cutoff))
        self.conn.execute(
            "DELETE FROM dark_observation WHERE window_hours = ? "
            "AND window_index < ?", (window_hours, cutoff))
        self.conn.execute(
            "DELETE FROM entry_event WHERE window_hours = ? "
            "AND window_index < ?", (window_hours, cutoff))
        self.conn.execute(
            "DELETE FROM measurement_superseded WHERE window_hours = ? "
            "AND window_index < ?", (window_hours, cutoff))
        self.conn.execute(
            "DELETE FROM pinned_constant_check WHERE run_id IN "
            "(SELECT run_id FROM run WHERE window_hours = ? "
            " AND window_index < ?)", (window_hours, cutoff))
        self.conn.execute(
            "DELETE FROM window_coverage WHERE window_hours = ? "
            "AND window_index < ?", (window_hours, cutoff))
        self.conn.execute(
            "DELETE FROM run WHERE window_hours = ? AND window_index < ?",
            (window_hours, cutoff))
        self.conn.commit()
        return counts

    # ── read helpers used by `status` and `show` ──────────────────────────

    def superseded_for_window(self, window_hours: int,
                              window_index: int) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM measurement_superseded "
            "WHERE window_hours = ? AND window_index = ? "
            "ORDER BY superseded_id DESC", (window_hours, window_index)))

    def dark_now(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM v_dark_now"))

    def open_ledger(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM v_open_ledger"))

    def measurements_for_window(self, window_hours: int,
                                window_index: int) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM measurement WHERE window_hours = ? "
            "AND window_index = ? ORDER BY rank", (window_hours, window_index)))

    def window_row(self, window_hours: int,
                   window_index: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM window_coverage WHERE window_hours = ? "
            "AND window_index = ?", (window_hours, window_index)).fetchone()

    def distinct_window_hours(self) -> list[int]:
        return [int(r["window_hours"]) for r in self.conn.execute(
            "SELECT DISTINCT window_hours FROM window_coverage "
            "ORDER BY window_hours")]


# ─────────────────────────────────────────────────────────────────────────────
# What a state folder holds, read only (seed capture, ascender/snapshot/seeds.py)
# ─────────────────────────────────────────────────────────────────────────────

#: The pool mark a first run writes (headroom.POOL_STAMP; not imported from
#: there, because headroom.py imports this module).
POOL_STAMP = "pool.json"


def _open_read_only(db: Path) -> tuple[sqlite3.Connection, Optional[Path]]:
    """A connection that writes nothing, in or beside `db`, so a read-only
    folder works. With an unmerged -wal file its rows are needed, so the two
    files are copied to a temp folder first. Returns (conn, temp folder)."""
    import tempfile
    wal = Path(f"{db}-wal")
    tmp: Optional[Path] = None
    if wal.is_file() and wal.stat().st_size > 0:
        tmp = Path(tempfile.mkdtemp(prefix="headroom-span-"))
        (tmp / db.name).write_bytes(db.read_bytes())
        (tmp / wal.name).write_bytes(wal.read_bytes())
        conn = sqlite3.connect(str(tmp / db.name))
    else:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    return conn, tmp


def _close(conn: sqlite3.Connection, tmp: Optional[Path]) -> None:
    conn.close()
    if tmp is not None:
        for p in tmp.iterdir():
            p.unlink()
        tmp.rmdir()


def state_span(folder: str | Path) -> dict[str, Any]:
    """Read only: which pool this state folder is for, and the windows it holds.

    {"present", "pools", "clusters", "window_seconds", "first_window",
    "last_window", "windows": {window index: "data" | "gap" | "contaminated"}}.
    Only the most used window length counts. Gap rows before the first run
    are left out: they say nothing about this state. Moves no old file name
    and changes nothing."""
    from detectors.headroom import state_names
    folder = Path(folder)
    out: dict[str, Any] = {"present": False, "pools": [], "clusters": [],
                           "window_seconds": None, "first_window": None,
                           "last_window": None, "windows": {}}
    stamp = folder / POOL_STAMP
    if stamp.is_file():
        try:
            doc = json.loads(stamp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateError(f"{stamp} is not readable: {exc}") from exc
        out["pools"] = [str(doc["pool_id"])] if doc.get("pool_id") else []
        out["clusters"] = [str(doc["cluster_id"])] if doc.get("cluster_id") else []
    db = state_names.db_path(folder)
    if not db.is_file():
        return out
    out["present"] = True
    conn, tmp = _open_read_only(db)
    try:
        hours = conn.execute(
            "SELECT window_hours, COUNT(*) AS n FROM window_coverage "
            "GROUP BY window_hours ORDER BY n DESC, window_hours LIMIT 1").fetchone()
        if hours is None:
            return out
        rows = conn.execute(
            "SELECT window_index, state FROM window_coverage WHERE window_hours = ? "
            "ORDER BY window_index", (hours["window_hours"],)).fetchall()
    except sqlite3.DatabaseError as exc:
        raise StateError(f"{db} could not be read: {exc}") from exc
    finally:
        _close(conn, tmp)
    windows = {int(r["window_index"]): str(r["state"]) for r in rows}
    ran = [i for i, s in windows.items() if s != "gap"]
    if not ran:
        return out
    first = min(ran)
    out.update(window_seconds=int(hours["window_hours"]) * 3600, first_window=first,
               last_window=max(windows),
               windows={i: s for i, s in windows.items() if i >= first})
    return out


def baseline_cost_models(folder: str | Path) -> list[dict[str, Any]]:
    """Read only: for each entry with a baseline, the cost_model_hash of the
    run that measured it. [{"entry_id", "baseline_window", "cost_model_hash"}].
    The hash is None when that window's measurement is no longer there."""
    from detectors.headroom import state_names
    db = state_names.db_path(Path(folder))
    if not db.is_file():
        return []
    conn, tmp = _open_read_only(db)
    try:
        rows = conn.execute(
            "SELECT e.entry_id, e.baseline_window, "
            " (SELECT r.cost_model_hash FROM measurement m JOIN run r USING (run_id) "
            "  WHERE m.entry_id = e.entry_id AND m.window_index = e.baseline_window "
            "  ORDER BY m.window_hours LIMIT 1) AS cost_model_hash "
            "FROM entry_state e WHERE e.baseline_window IS NOT NULL "
            "ORDER BY e.entry_id").fetchall()
    except sqlite3.DatabaseError as exc:
        raise StateError(f"{db} could not be read: {exc}") from exc
    finally:
        _close(conn, tmp)
    return [{"entry_id": r["entry_id"], "baseline_window": int(r["baseline_window"]),
             "cost_model_hash": r["cost_model_hash"]} for r in rows]
