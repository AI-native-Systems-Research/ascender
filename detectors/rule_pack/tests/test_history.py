"""Rule history: the local record that lets rules be tuned, retired and added.

What must hold:
  * `run` appends one line per run, and history never changes a verdict or
    an exit code (not even when the history file cannot be written).
  * `--no-state` writes no history.
  * The report counts days by data window (W24-YYYYMMDD), lets the latest
    run in a window win, treats incomplete runs as no evidence, and skips
    fixture runs unless asked.
  * Review flags fire where they should and stay quiet where quiet is the
    point (any_occurrence and structural rules, values on the line).
  * Labels are only for firings; a non-firing is recorded as a miss.
  * The history commands never touch the network.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from .conftest import CLUSTER_PATH, CONFIG_PATH, RULES_DIR, run_rules

TODAY = datetime(2026, 11, 20, tzinfo=timezone.utc)


def _run_line(window_day: int, rules: list[dict], *, complete=True, source="live", hour=12):
    at = f"2026-11-{window_day:02d}T{hour:02d}:00:00Z"
    return {
        "history_schema": "1",
        "run_id": f"{at}-{source}",
        "window_id": f"W24-202611{window_day:02d}",
        "data_at": at,
        "started_at": at,
        "source": source,
        "run_complete": complete,
        "rules": rules,
    }


def _rule(rid, verdict="ok", value=1.0, *, source="hand_picked", thresholds=None,
          drift=False, sha="aaa", baseline_date=None):
    return {
        "id": rid,
        "family": "cache",
        "verdict": verdict,
        "value": value,
        "thresholds": thresholds if thresholds is not None else {"warn_above": 10.0},
        "threshold_source": source,
        "drift_exceeded": drift,
        "rule_sha": sha,
        "baseline_date": baseline_date,
    }


def _write_history(state: Path, runs=(), labels=(), misses=()):
    h = state / "history"
    h.mkdir(parents=True, exist_ok=True)
    for name, rows in (("runs.jsonl", runs), ("labels.jsonl", labels), ("misses.jsonl", misses)):
        (h / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _report(state: Path, days=30, **kw):
    return run_rules.build_history_report(state, today=TODAY, days=days, **kw)


def _row(report, rid):
    return next(r for r in report["rules"] if r["id"] == rid)


def _flags(report, rid):
    return {f["flag"] for f in _row(report, rid)["flags"]}


def _cli(*args):
    return run_rules.main(list(args))


# --------------------------------------------------------------------------- #
# run writes history; history never changes the run
# --------------------------------------------------------------------------- #


def _fixture_run(tmp_path, fixtures_dir, *extra):
    out = tmp_path / "verdicts.json"
    code = _cli(
        "run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH),
        "--fixtures", str(fixtures_dir), "--out", str(out), *extra,
    )
    return code, json.loads(out.read_text(encoding="utf-8"))


def test_run_appends_one_history_line_per_run(tmp_path, fixtures_dir, clean_env):
    state = tmp_path / "state"
    code, doc = _fixture_run(tmp_path, fixtures_dir, "--state", str(state),
                             "--at", "2026-11-12T12:00:00Z")
    _fixture_run(tmp_path, fixtures_dir, "--state", str(state), "--at", "2026-11-13T12:00:00Z")
    lines = (state / "history" / "runs.jsonl").read_text().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["window_id"] == "W24-20261112"
    assert first["source"] == "fixture"
    assert first["exit_code"] == code
    assert [r["id"] for r in first["rules"]] == [v["id"] for v in doc["verdicts"]]
    assert all(r["rule_sha"] for r in first["rules"])
    by_id = {r["id"]: r for r in first["rules"]}
    for v in doc["verdicts"]:
        assert by_id[v["id"]]["verdict"] == v["verdict"]
        assert by_id[v["id"]]["value"] == v["value"]


def test_no_state_writes_no_history(tmp_path, fixtures_dir, clean_env):
    state = tmp_path / "state"
    _fixture_run(tmp_path, fixtures_dir, "--state", str(state), "--no-state")
    assert not (state / "history").exists()


def test_a_history_write_failure_does_not_change_the_exit_code(
    tmp_path, fixtures_dir, clean_env, monkeypatch
):
    ok_code, ok_doc = _fixture_run(tmp_path, fixtures_dir, "--no-state")

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(run_rules, "_append_jsonl", boom)
    code, doc = _fixture_run(tmp_path, fixtures_dir, "--state", str(tmp_path / "s"))
    assert code == ok_code
    assert doc["counts"] == ok_doc["counts"]


def test_window_id_is_the_utc_day_of_the_data_instant():
    assert run_rules.window_id_for(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)) == "W24-20261112"
    assert run_rules.window_id_for(datetime(2026, 11, 12, 23, 59, tzinfo=timezone.utc)) == "W24-20261112"
    assert run_rules.parse_window("2026-11-12") == "W24-20261112"
    assert run_rules.parse_window("W24-20261112") == "W24-20261112"
    with pytest.raises(ValueError):
        run_rules.parse_window("W24-20261399")


def test_rule_definition_hash_changes_only_when_the_rule_changes(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "a.yaml").write_text("- id: r1\n  x: 1\n- id: r2\n  x: 2\n")
    before = run_rules.rule_definition_hashes(rules)
    (rules / "a.yaml").write_text("- id: r1\n  x: 1\n- id: r2\n  x: 3\n")
    after = run_rules.rule_definition_hashes(rules)
    assert before["r1"] == after["r1"]
    assert before["r2"] != after["r2"]


# --------------------------------------------------------------------------- #
# The report: evidence rules
# --------------------------------------------------------------------------- #


def test_latest_run_in_a_window_wins(tmp_path):
    _write_history(tmp_path, runs=[
        _run_line(19, [_rule("r", "warn", 20)], hour=1),
        _run_line(19, [_rule("r", "ok", 5)], hour=20),
    ])
    row = _row(_report(tmp_path), "r")
    assert row["days_with_data"] == 1
    assert row["fired_days"] == 0
    assert row["value_stats"]["max"] == 5


def test_incomplete_runs_and_fixture_runs_are_not_evidence(tmp_path):
    _write_history(tmp_path, runs=[
        _run_line(18, [_rule("r", "warn")], complete=False),
        _run_line(19, [_rule("r", "warn")], source="fixture"),
    ])
    report = _report(tmp_path)
    assert not any(r["id"] == "r" for r in report["rules"])  # no evidence, no row
    assert report["period"]["incomplete_only_windows"] == ["W24-20261118"]
    assert report["period"]["fixture_runs_skipped"] == 1
    assert report["period"]["days_with_a_complete_run"] == 0
    with_fixtures = _report(tmp_path, include_fixtures=True)
    assert _row(with_fixtures, "r")["fired_days"] == 1


def test_days_outside_the_period_are_ignored(tmp_path):
    _write_history(tmp_path, runs=[_run_line(1, [_rule("r", "warn")]),
                                   _run_line(20, [_rule("r", "ok")])])
    row = _row(_report(tmp_path, days=7), "r")
    assert row["days_with_data"] == 1 and row["fired_days"] == 0


def test_a_torn_line_is_counted_not_guessed(tmp_path):
    _write_history(tmp_path, runs=[_run_line(19, [_rule("r")])])
    with open(tmp_path / "history" / "runs.jsonl", "a") as fh:
        fh.write('{"run_id": "half')
    report = _report(tmp_path)
    assert report["unreadable_lines"]["runs.jsonl"] == 1
    assert _row(report, "r")["days_with_data"] == 1


def test_missing_history_is_an_empty_report_not_an_error(tmp_path):
    report = _report(tmp_path, current_rule_ids=["r"])
    assert _row(report, "r")["days_with_data"] == 0
    assert "no_history" in _flags(report, "r")


def test_review_levels_are_labelled_hand_picked(tmp_path):
    report = _report(tmp_path)
    assert report["review_levels_source"] == "hand_picked"
    assert report["review_levels_note"]
    assert "hand_picked" in run_rules.render_history_text(report)


# --------------------------------------------------------------------------- #
# The report: review flags
# --------------------------------------------------------------------------- #


def test_noisy_needs_enough_days(tmp_path):
    _write_history(tmp_path, runs=[_run_line(d, [_rule("r", "warn", 20)]) for d in range(14, 21)])
    assert "noisy" in _flags(_report(tmp_path), "r")
    _write_history(tmp_path, runs=[_run_line(d, [_rule("r", "warn", 20)]) for d in range(15, 21)])
    assert "noisy" not in _flags(_report(tmp_path), "r")


def test_not_actionable_and_wrong_come_from_labels(tmp_path):
    days = [16, 17, 18, 19]
    _write_history(
        tmp_path,
        runs=[_run_line(d, [_rule("r", "warn", 20)]) for d in days],
        labels=[{"rule": "r", "window_id": f"W24-202611{d}", "outcome": o}
                for d, o in zip(days, ["ignored", "already_knew", "ignored", "wrong"])],
    )
    row = _row(_report(tmp_path), "r")
    assert row["labels"] == {"acted": 0, "already_knew": 1, "ignored": 2, "wrong": 1}
    assert {"not_actionable", "wrong"} <= {f["flag"] for f in row["flags"]}
    assert row["unlabelled_firings"] == []


def test_the_latest_label_wins(tmp_path):
    _write_history(
        tmp_path,
        runs=[_run_line(19, [_rule("r", "warn", 20)])],
        labels=[{"rule": "r", "window_id": "W24-20261119", "outcome": "wrong"},
                {"rule": "r", "window_id": "W24-20261119", "outcome": "acted"}],
    )
    assert _row(_report(tmp_path), "r")["labels"]["acted"] == 1
    assert _row(_report(tmp_path), "r")["labels"]["wrong"] == 0


def test_drift_counts_as_a_signal_to_label(tmp_path):
    _write_history(tmp_path, runs=[_run_line(19, [_rule("r", "ok", 5, drift=True)])])
    row = _row(_report(tmp_path), "r")
    assert row["fired_days"] == 0 and row["drift_days"] == 1
    assert row["unlabelled_firings"] == ["W24-20261119"]


def test_silent_is_raised_for_tunable_rules_only(tmp_path):
    days = range(1, 21)
    _write_history(tmp_path, runs=[_run_line(d, [
        _rule("tunable", "ok", 1),
        _rule("guard", "ok", 0, source="any_occurrence", thresholds={"warn_above": 0.0}),
        _rule("fact", "ok", 1, source="structural"),
    ]) for d in days])
    report = _report(tmp_path)
    assert "silent" in _flags(report, "tunable")
    assert "silent" not in _flags(report, "guard")
    assert "silent" not in _flags(report, "fact")


def test_near_line_but_not_on_the_line(tmp_path):
    days = range(10, 21)
    _write_history(tmp_path, runs=[_run_line(d, [
        _rule("close", "ok", 9.0),
        _rule("on-line", "ok", 20.0, thresholds={"warn_below": 20.0}),
        _rule("far", "ok", 2.0),
    ]) for d in days])
    report = _report(tmp_path)
    assert _row(report, "close")["closest_to_line"] == 0.9
    assert "near_line" in _flags(report, "close")
    assert "near_line" not in _flags(report, "on-line")
    assert "near_line" not in _flags(report, "far")


def test_blind_stale_and_changed(tmp_path):
    _write_history(tmp_path, runs=[
        _run_line(16, [_rule("r", "absent", None, sha="a", baseline_date="2026-07-01")]),
        _run_line(17, [_rule("r", "error", None, sha="a", baseline_date="2026-07-01")]),
        _run_line(18, [_rule("r", "absent", None, sha="b", baseline_date="2026-07-01")]),
    ])
    row = _row(_report(tmp_path), "r")
    flags = {f["flag"] for f in row["flags"]}
    assert {"blind", "stale_baseline", "changed"} <= flags
    assert row["changed_on"] == ["W24-20261118"]
    assert row["baseline_age_days"] == 142


def test_misses_attach_to_a_rule_or_become_new_rule_candidates(tmp_path):
    _write_history(tmp_path, runs=[_run_line(19, [_rule("r")])], misses=[
        {"window_id": "W24-20261119", "what": "x", "rule": "r", "source": "incident"},
        {"window_id": "W24-20261119", "what": "y", "rule": None, "source": "peer-group"},
    ])
    report = _report(tmp_path)
    assert "missed" in _flags(report, "r")
    assert [m["what"] for m in report["misses_without_a_rule"]] == ["y"]


def test_rules_dropped_from_the_pack_are_flagged(tmp_path):
    _write_history(tmp_path, runs=[_run_line(19, [_rule("old")])])
    assert "not_in_pack" in _flags(_report(tmp_path, current_rule_ids=["new"]), "old")


# --------------------------------------------------------------------------- #
# CLI: label, miss, import-history, history
# --------------------------------------------------------------------------- #


def test_label_defaults_to_the_latest_firing(tmp_path):
    _write_history(tmp_path, runs=[_run_line(18, [_rule("r", "warn")]),
                                   _run_line(19, [_rule("r", "warn")]),
                                   _run_line(20, [_rule("r", "ok")])])
    assert _cli("label", "--state", str(tmp_path), "r", "acted") == 0
    labels = (tmp_path / "history" / "labels.jsonl").read_text().splitlines()
    assert json.loads(labels[-1])["window_id"] == "W24-20261119"


def test_label_refuses_a_non_firing_and_points_at_miss(tmp_path, capsys):
    _write_history(tmp_path, runs=[_run_line(19, [_rule("r", "ok")])])
    assert _cli("label", "--state", str(tmp_path), "r", "acted", "--window", "2026-11-19") == 2
    assert "miss" in capsys.readouterr().err
    assert _cli("label", "--state", str(tmp_path), "r", "acted", "--window", "2026-11-01") == 2


def test_miss_rejects_an_unknown_rule(tmp_path):
    assert _cli("miss", "--state", str(tmp_path), "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH),
                "something", "--rule", "no-such-rule") == 2
    assert _cli("miss", "--state", str(tmp_path), "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH),
                "TTFT p99 doubled", "--window", "2026-11-19", "--source", "incident") == 0
    rec = json.loads((tmp_path / "history" / "misses.jsonl").read_text().splitlines()[0])
    assert rec == {**rec, "window_id": "W24-20261119", "rule": None, "source": "incident"}


def test_import_history_skips_duplicates_and_failed_collections(tmp_path, fixtures_dir, clean_env):
    _, _ = _fixture_run(tmp_path, fixtures_dir, "--no-state", "--at", "2026-11-12T12:00:00Z")
    good = tmp_path / "verdicts.json"
    bad = tmp_path / "bad.json"
    bad.write_text("")
    state = tmp_path / "state"
    assert _cli("import-history", "--state", str(state), str(good), str(good), str(bad)) == 0
    lines = (state / "history" / "runs.jsonl").read_text().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["source"] == "import" and rec["window_id"] == "W24-20261112"
    assert all(r["rule_sha"] is None for r in rec["rules"])


def test_history_commands_refuse_no_state(tmp_path):
    for args in (["history"], ["label", "r", "acted"], ["miss", "x"], ["import-history", "x"]):
        assert _cli(args[0], "--no-state", "--state", str(tmp_path), *args[1:]) == 2


def test_history_cli_json_and_out(tmp_path, capsys):
    _write_history(tmp_path, runs=[_run_line(19, [_rule("r", "warn", 20)])])
    out = tmp_path / "report.json"
    code = _cli("history", "--state", str(tmp_path), "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH),
                "--today", "2026-11-20", "--json", "--out", str(out))
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["period"]["last_window"] == "W24-20261120"
    assert json.loads(out.read_text())["rules"] == printed["rules"]
    # every rule in the pack appears, plus the one only history knows
    ids = [r["id"] for r in printed["rules"]]
    assert ids[: len(run_rules.load_rules(RULES_DIR))] == [r.id for r in run_rules.load_rules(RULES_DIR)]
    assert "r" in ids


def test_history_commands_never_touch_the_network(tmp_path, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("history commands must not build a Prometheus client")

    monkeypatch.setattr(run_rules, "PromClient", no_network)
    monkeypatch.setattr(run_rules, "FixtureClient", no_network)
    _write_history(tmp_path, runs=[_run_line(19, [_rule("r", "warn")])])
    assert _cli("history", "--state", str(tmp_path), "--today", "2026-11-20") == 0
    assert _cli("label", "--state", str(tmp_path), "r", "acted") == 0
    assert _cli("miss", "--state", str(tmp_path), "x") == 0
