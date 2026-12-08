"""Phase 1 step 12 (a): rule history counts live and snapshot runs, and
never what-if runs. A what-if run never touches the last-run marker or the
history at all."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .conftest import run_rules
from .test_history import _report, _row, _rule, _run_line, _write_history
from .test_snapshot_mode import DAY, _run, no_network, write_snapshot  # noqa: F401


def _line(day, kind, verdict="warn", *, source=None):
    line = _run_line(day, [_rule("r1", verdict, 20.0)], source=source or kind)
    if kind is not None:
        line["run_kind"] = kind
    line["run_id"] = f"{day}-{kind}-{source}"
    return line


def test_live_and_snapshot_runs_count_and_whatif_runs_never_do(tmp_path):
    state = tmp_path / "state"
    _write_history(state, runs=[
        _line(10, "live"),
        _line(11, "snapshot"),
        _line(12, "whatif"),
        _line(13, None, source="live"),  # an old line, from before run kinds
    ])
    report = _report(state)
    row = _row(report, "r1")
    assert row["days_with_data"] == 3 and row["fired_days"] == 3
    assert report["period"]["whatif_runs_skipped"] == 1
    # Not even when fixture runs are asked for.
    assert _row(_report(state, include_fixtures=True), "r1")["days_with_data"] == 3


def test_a_whatif_run_does_not_answer_label_or_latest_firing(tmp_path):
    state = tmp_path / "state"
    _write_history(state, runs=[_line(10, "live", "ok"), _line(12, "whatif", "warn")])
    assert run_rules._latest_fired_window(state, "r1") is None
    assert run_rules._signal_in_window(state, "r1", "W24-20261112") is None
    assert run_rules._signal_in_window(state, "r1", "W24-20261110") == "ok"


def test_a_whatif_run_writes_no_history_and_no_marker(tmp_path, fixtures_dir, no_network):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    state = tmp_path / "state"
    _run("--from-snapshot", str(snap), "--run-kind", "whatif", "--out", str(tmp_path / "w.json"),
         "--state", str(state))
    assert not (state / "history" / "runs.jsonl").exists()
    assert not (state / "last_run.json").exists()

    _run("--from-snapshot", str(snap), "--out", str(tmp_path / "s.json"), "--state", str(state))
    lines = (state / "history" / "runs.jsonl").read_text().splitlines()
    assert [json.loads(l)["run_kind"] for l in lines] == ["snapshot"]
    assert json.loads((state / "last_run.json").read_text())["exit_code"] == 6
    report = run_rules.build_history_report(
        state, today=datetime(2026, 11, 12, tzinfo=timezone.utc), days=1)
    assert report["period"]["days_with_a_complete_run"] == 1
