"""The `status` subcommand and the exit-code map.

`status` is advisory. It reports readiness facts and nothing else. It must not
evaluate a rule, must not write state, and its `recommend` field must be
written and never read. Those three properties are what keep a wrapper from
quietly turning `status` into a scheduler.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("prom_url_env")
from .conftest import (
    CLUSTER_PATH,
    TEST_SCOPE,
    CONFIG_PATH,
    PACKAGE_ROOT,
    RULES_DIR,
    SCRIPT_PATH,
    FakeProm,
    run_rules,
)


#: The one question status may send, for the test cluster.
FRESHNESS = run_rules.status_freshness_query(TEST_SCOPE)


def status_args(tmp_path: Path, fixtures: Path | None = None, **extra) -> list[str]:
    args = [
        "status",
        "--rules-dir",
        str(RULES_DIR),
        "--cluster",
        str(CLUSTER_PATH),
        "--config",
        str(CONFIG_PATH),
        "--state",
        str(tmp_path / "state"),
        "--reports-dir",
        str(tmp_path / "reports"),
        "--json",
    ]
    if fixtures is not None:
        args += ["--fixtures", str(fixtures)]
    for key, value in extra.items():
        flag = "--" + key.replace("_", "-")
        if value is True:
            args.append(flag)
        else:
            args += [flag, str(value)]
    return args


def run_status(capsys, tmp_path: Path, fixtures: Path | None = None, **extra):
    code = run_rules.main(status_args(tmp_path, fixtures, **extra))
    doc = json.loads(capsys.readouterr().out)
    return code, doc


def snapshot(root: Path) -> dict[str, tuple[int, float]]:
    """Every file under root with its size and mtime."""
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# --------------------------------------------------------------------------- #
# status runs no rules
# --------------------------------------------------------------------------- #


def test_status_issues_no_rule_queries(tmp_path, clean_env, capsys, monkeypatch):
    """The only PromQL `status` may send is the hardcoded freshness probe.

    A FakeProm set to raise on anything unregistered proves it: if `status`
    ever evaluated a rule, the first guard query would blow up here.
    """
    prom = FakeProm(
        {FRESHNESS: {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {}, "value": [1763000000, "1763000000"]}],
            },
        }},
        raise_on_unknown=AssertionError,
    )
    monkeypatch.setattr(run_rules, "PromClient", lambda *a, **k: prom)
    code, doc = run_status(capsys, tmp_path)

    # buildinfo + the one freshness query. Nothing else.
    assert prom.request_count == 2
    assert len(prom.queries) == 1
    assert prom.queries[0] == FRESHNESS
    assert doc["subcommand"] == "status"
    assert code == run_rules.EXIT_STATUS_READY


def test_the_freshness_query_is_hardcoded_not_loaded_from_rules():
    """If the probe came out of rules/ then editing a rule file could change
    what `status` sends. It must not be possible. Its scope comes from
    cluster.yaml (A12), never from a rule file."""
    assert run_rules.STATUS_FRESHNESS_TEMPLATE == "max(timestamp(up{$NAMESPACE_SELECTOR}))"
    assert FRESHNESS == f'max(timestamp(up{{namespace="{TEST_SCOPE.namespace}"}}))'
    blob = "\n".join(p.read_text(encoding="utf-8") for p in sorted(RULES_DIR.glob("*.yaml")))
    assert "timestamp(up{" not in blob


def test_status_never_calls_the_run_path(tmp_path, clean_env, capsys, monkeypatch):
    """Structural. Both work entry points are replaced with landmines."""

    def forbidden(*args, **kwargs):
        raise AssertionError("status must never evaluate rules")

    monkeypatch.setattr(run_rules, "execute_run", forbidden)
    monkeypatch.setattr(run_rules, "evaluate_rule", forbidden)
    monkeypatch.setattr(run_rules, "cmd_run", forbidden)
    code, doc = run_status(capsys, tmp_path)
    assert doc["recommend"] in {"run", "no_new_data", "blocked"}
    assert code in {0, 20, 21, 22, 23}


def test_status_writes_no_run_record(tmp_path, clean_env, capsys):
    """Tree snapshot before and after. `status` is read-only on disk."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "last_run.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "finished_at": "2026-11-12T09:00:00+00:00",
                "exit_code": 1,
                "run_complete": True,
                "newest_sample_at": None,
                "verdicts_path": str(tmp_path / "nope.json"),
                "rules_dir_sha256": "x",
            }
        ),
        encoding="utf-8",
    )
    before = snapshot(tmp_path)
    run_status(capsys, tmp_path)
    assert snapshot(tmp_path) == before


def test_status_does_not_create_the_state_directory(tmp_path, clean_env, capsys):
    run_status(capsys, tmp_path)
    assert not (tmp_path / "state").exists()
    assert not (tmp_path / "reports").exists()


# --------------------------------------------------------------------------- #
# No marker: unknown, and never a guess
# --------------------------------------------------------------------------- #


def test_no_marker_reports_known_false_and_nulls(tmp_path, clean_env, capsys):
    _, doc = run_status(capsys, tmp_path)
    last = doc["last_run"]
    assert last["known"] is False
    for field in (
        "finished_at",
        "age_s",
        "age_human",
        "exit_code",
        "run_complete",
        "newest_sample_at",
        "verdicts_path",
    ):
        assert last[field] is None, f"{field} must be null, not invented"


def test_no_marker_does_not_fall_back_to_a_directory_mtime(tmp_path, clean_env, capsys):
    """A reports/ directory mtime is NOT a last-run time. It changes when
    anything at all is written there, and it would read as a successful run
    that never happened."""
    reports = tmp_path / "reports" / "2026-11-12"
    reports.mkdir(parents=True)
    (reports / "verdicts.json").write_text("{}", encoding="utf-8")
    _, doc = run_status(capsys, tmp_path)
    assert doc["last_run"]["known"] is False
    assert doc["last_run"]["finished_at"] is None


def test_no_marker_is_not_blocking(tmp_path, clean_env, capsys, monkeypatch):
    """"I have never run" is not an error state."""
    monkeypatch.setattr(run_rules, "PromClient", lambda *a, **k: FakeProm({}))
    code, doc = run_status(capsys, tmp_path)
    assert doc["recommend"] == "run"
    assert "Nothing is blocking" in doc["reason"]
    assert code == run_rules.EXIT_STATUS_READY


def test_no_state_flag_skips_the_marker_entirely(tmp_path, clean_env, capsys):
    state = tmp_path / "state"
    state.mkdir()
    (state / "last_run.json").write_text(
        json.dumps({"finished_at": "2026-11-12T09:00:00+00:00", "exit_code": 0}),
        encoding="utf-8",
    )
    _, doc = run_status(capsys, tmp_path, no_state=True)
    assert doc["last_run"]["known"] is False, "--no-state must not read the marker"


def test_a_corrupt_marker_degrades_to_unknown(tmp_path, clean_env, capsys):
    state = tmp_path / "state"
    state.mkdir()
    (state / "last_run.json").write_text("{not json at all", encoding="utf-8")
    _, doc = run_status(capsys, tmp_path)
    assert doc["last_run"]["known"] is False
    assert "unreadable" in doc["last_run"]["problem"]
    assert "unreadable" in doc["reason"], "the reason must say why, not stay silent"


def test_a_marker_that_is_a_list_degrades_to_unknown(tmp_path, clean_env, capsys):
    state = tmp_path / "state"
    state.mkdir()
    (state / "last_run.json").write_text("[1,2,3]", encoding="utf-8")
    _, doc = run_status(capsys, tmp_path)
    assert doc["last_run"]["known"] is False


def test_a_marker_with_an_unparseable_timestamp_leaves_age_null(tmp_path, clean_env, capsys):
    state = tmp_path / "state"
    state.mkdir()
    (state / "last_run.json").write_text(
        json.dumps({"finished_at": "last Tuesday", "exit_code": 0}), encoding="utf-8"
    )
    _, doc = run_status(capsys, tmp_path)
    assert doc["last_run"]["known"] is True
    assert doc["last_run"]["age_s"] is None
    assert doc["last_run"]["age_human"] is None


# --------------------------------------------------------------------------- #
# run writes the marker; status only reads it
# --------------------------------------------------------------------------- #


def test_run_writes_the_marker(tmp_path, clean_env, fixtures_dir, capsys):
    code = run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--out",
            str(tmp_path / "verdicts.json"),
            "--state",
            str(tmp_path / "state"),
        ]
    )
    capsys.readouterr()
    marker = json.loads((tmp_path / "state" / "last_run.json").read_text(encoding="utf-8"))
    assert marker["exit_code"] == code
    assert marker["run_complete"] is True
    assert marker["verdicts_path"] == str(tmp_path / "verdicts.json")
    assert marker["rules_dir_sha256"]


def test_run_with_no_state_writes_no_marker(tmp_path, clean_env, fixtures_dir, capsys):
    run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--out",
            str(tmp_path / "verdicts.json"),
            "--state",
            str(tmp_path / "state"),
            "--no-state",
        ]
    )
    capsys.readouterr()
    assert not (tmp_path / "state" / "last_run.json").exists()


def test_status_reads_what_run_wrote(tmp_path, clean_env, fixtures_dir, capsys):
    run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--out",
            str(tmp_path / "verdicts.json"),
            "--state",
            str(tmp_path / "state"),
        ]
    )
    capsys.readouterr()
    _, doc = run_status(capsys, tmp_path, fixtures=fixtures_dir)
    assert doc["last_run"]["known"] is True
    assert doc["last_run"]["age_s"] is not None
    assert doc["last_run"]["verdicts_readable"] == "ok"


def test_an_unwritable_state_dir_does_not_fail_the_run(tmp_path, clean_env, fixtures_dir, capsys):
    """The marker is an optimisation. Losing it must never cost a run."""
    blocked = tmp_path / "blocked"
    blocked.write_text("I am a file, not a directory", encoding="utf-8")
    code = run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--out",
            str(tmp_path / "verdicts.json"),
            "--state",
            str(blocked),
        ]
    )
    capsys.readouterr()
    assert code in {0, 6, 7}
    assert (tmp_path / "verdicts.json").is_file()


# --------------------------------------------------------------------------- #
# Exit codes
# --------------------------------------------------------------------------- #


def test_status_exit_codes_do_not_collide_with_run_codes():
    """The numbering gap is deliberate (CONVENTIONS.md section 9). A wrapper
    must not be able to read "status: nothing new" as "run: found warnings"."""
    run_codes = {
        run_rules.EXIT_OK,
        run_rules.EXIT_CONFIG,
        run_rules.EXIT_FINDINGS,
        run_rules.EXIT_DEGRADED,
        run_rules.EXIT_LINT,
        run_rules.EXIT_SAFETY,
        run_rules.EXIT_UNREACHABLE,
        run_rules.EXIT_BUDGET,
    }
    status_codes = {
        run_rules.EXIT_STATUS_NO_NEW_DATA,
        run_rules.EXIT_STATUS_LINT,
        run_rules.EXIT_STATUS_UNREACHABLE,
        run_rules.EXIT_STATUS_SAFETY,
    }
    assert run_codes == {0, 2, 3, 4, 6, 7, 8, 9}
    assert 1 not in run_codes, "1 is Python's crash code; never returned on purpose"
    assert status_codes == {20, 21, 22, 23}
    assert run_codes & status_codes == set(), "the gap between 9 and 20 is the whole point"
    assert run_rules.EXIT_STATUS_READY == 0, "both subcommands agree that 0 means fine"


@pytest.mark.parametrize(
    "hint,reason,expected",
    [
        ("run", "all good", 0),
        ("no_new_data", "nothing newer", 20),
        ("blocked", "Lint failed: 2 error(s)", 22),
        ("blocked", "Prometheus unreachable at http://x: timeout", 21),
        ("blocked", "Startup safety check failed: bad path", 23),
    ],
)
def test_status_exit_code_map(hint, reason, expected):
    assert run_rules.status_exit_code({"recommend": hint, "reason": reason}) == expected


def test_lint_failure_blocks_status_with_code_twenty_two(tmp_path, clean_env, capsys):
    bad = tmp_path / "rules"
    bad.mkdir()
    (bad / "bad.yaml").write_text(
        "- id: bad\n"
        "  title: t\n"
        "  family: sanity\n"
        "  unit: count\n"
        "  confidence: high\n"
        "  explain: 'v {value}'\n"
        "  query: 'sum(vllm:num_preemptions_total)'\n",
        encoding="utf-8",
    )
    code = run_rules.main(
        [
            "status",
            "--rules-dir",
            str(bad),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--state",
            str(tmp_path / "state"),
            "--json",
        ]
    )
    doc = json.loads(capsys.readouterr().out)
    assert code == run_rules.EXIT_STATUS_LINT == 22
    assert doc["recommend"] == "blocked"
    assert doc["lint"]["ok"] is False


def test_unreachable_prometheus_blocks_status_with_code_twenty_one(
    tmp_path, clean_env, capsys, monkeypatch
):
    class Dead:
        def buildinfo(self, timeout=None):
            raise run_rules.PromUnreachable("connection refused")

        def query(self, promql, timeout=None):
            raise AssertionError("must not query an unreachable Prometheus")

        def close(self):
            return None

    monkeypatch.setattr(run_rules, "PromClient", lambda *a, **k: Dead())
    code, doc = run_status(capsys, tmp_path)
    assert code == run_rules.EXIT_STATUS_UNREACHABLE == 21
    assert doc["prometheus"]["reachable"] is False
    assert "connection refused" in doc["prometheus"]["error"]


def test_a_safety_failure_blocks_status_with_code_twenty_three(tmp_path, clean_env, capsys, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://a-model-endpoint.invalid")
    code, doc = run_status(capsys, tmp_path)
    assert code == run_rules.EXIT_STATUS_SAFETY == 23
    assert doc["recommend"] == "blocked"
    assert "LLM_BASE_URL" in doc["reason"]


def test_no_new_data_gets_code_twenty(tmp_path, clean_env, capsys, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    (state / "last_run.json").write_text(
        json.dumps(
            {
                "finished_at": "2024-11-12T09:00:00+00:00",
                "exit_code": 0,
                "run_complete": True,
                # The last run already saw data from this instant.
                "newest_sample_at": "2024-11-12T09:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    # Prometheus' newest scrape is OLDER than what the last run saw.
    prom = FakeProm(
        {
            FRESHNESS: {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{"metric": {}, "value": [1, "1763024400"]}],
                },
            }
        }
    )
    monkeypatch.setattr(run_rules, "PromClient", lambda *a, **k: prom)
    code, doc = run_status(capsys, tmp_path)
    # Epoch 1763024400 is 2025-11-13T09:00:00Z, which is after the last run's
    # recorded view, so there IS new data.
    assert doc["prometheus"]["newest_sample_at"] == "2025-11-13T09:00:00Z"
    assert doc["last_run"]["newest_sample_at"] == "2024-11-12T09:00:00+00:00"
    # Newer, so this is a `run`, code 0.
    assert doc["recommend"] == "run"
    assert code == 0
    # Now make the last run's view newer than the newest scrape.
    (state / "last_run.json").write_text(
        json.dumps(
            {
                "finished_at": "2026-11-13T10:00:00+00:00",
                "exit_code": 0,
                "run_complete": True,
                # Now the last run's view is NEWER than the newest scrape.
                "newest_sample_at": "2026-11-13T10:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    code, doc = run_status(capsys, tmp_path)
    assert doc["recommend"] == "no_new_data"
    assert code == run_rules.EXIT_STATUS_NO_NEW_DATA == 20


def test_safety_outranks_lint_which_outranks_unreachable(tmp_path, clean_env, capsys, monkeypatch):
    """First match wins, top to bottom. A safety failure must not be reported
    as a lint problem just because lint also fails."""
    bad = tmp_path / "rules"
    bad.mkdir()
    (bad / "bad.yaml").write_text(
        "- id: bad\n  title: t\n  family: sanity\n  unit: count\n"
        "  confidence: high\n  explain: 'v {value}'\n"
        "  query: 'sum(vllm:num_preemptions_total)'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MODEL_ENDPOINT", "http://model.invalid")
    code = run_rules.main(
        [
            "status",
            "--rules-dir",
            str(bad),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--state",
            str(tmp_path / "state"),
            "--json",
        ]
    )
    capsys.readouterr()
    assert code == run_rules.EXIT_STATUS_SAFETY


# --------------------------------------------------------------------------- #
# recommend is advisory, and nothing reads it
# --------------------------------------------------------------------------- #


def test_recommend_is_marked_advisory_only(tmp_path, clean_env, capsys):
    _, doc = run_status(capsys, tmp_path)
    assert doc["advisory_only"] is True
    assert doc["recommend"] in {"run", "no_new_data", "blocked"}


def test_the_reason_is_never_blank(tmp_path, clean_env, capsys, monkeypatch):
    """A bare hint with no reason invites a wrapper to act on the hint alone.
    Every branch of the decision table must say why in prose."""
    monkeypatch.setattr(run_rules, "PromClient", lambda *a, **k: FakeProm({}))
    for extra in ({}, {"no_state": True}):
        _, doc = run_status(capsys, tmp_path, **extra)
        assert doc["reason"].strip()
        assert len(doc["reason"]) > 20


@pytest.mark.parametrize(
    "hint,reason",
    [
        ("blocked", "Startup safety check failed: x"),
        ("blocked", "Lint failed: 1 error(s). Rules would not load."),
        ("blocked", "Prometheus unreachable at http://x: no response."),
        ("no_new_data", "Newest scrape is not newer."),
        ("run", "Lint clean. Prometheus reachable."),
    ],
)
def test_every_hint_branch_has_prose(hint, reason):
    assert run_rules.status_exit_code({"recommend": hint, "reason": reason}) in {0, 20, 21, 22, 23}
    assert reason.strip()


def test_nothing_in_the_package_reads_recommend():
    """`recommend` is written and never read.

    Any read would be the first step toward the package deciding for itself
    when to run, which is exactly the authority it must not have. Exactly
    three mentions are allowed, and none of them is a decision:

      1. the dict literal in build_status that writes the field,
      2. status_exit_code, which is handed a document and maps it to a number,
      3. the print that shows the hint to a human.

    Anything else -- a branch, a comparison, a stored attribute -- would mean
    the package was acting on its own advice.
    """
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    reads = [
        line.strip()
        for line in source.splitlines()
        if '"recommend"' in line or "'recommend'" in line
    ]
    assert len(reads) == 3, reads
    assert any(line.startswith('"recommend":') for line in reads)
    assert any(line.startswith("hint = doc[") for line in reads)
    assert any(line.startswith("print(") for line in reads)

    # No control flow anywhere keys on the hint value.
    for pattern in ("if recommend", "recommend ==", "== recommend", ".recommend"):
        assert pattern not in source, pattern
    # And the only place that compares a hint string at all is the exit-code
    # map, which is a pure function of its argument.
    start = source.index("def status_exit_code(")
    end = source.index("def _parse_iso(")
    outside = source[:start] + source[end:]
    assert 'hint ==' not in outside


def test_no_branch_in_the_package_acts_on_the_hint():
    """Spot-check: `cmd_run` must not consult status at all."""
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    start = source.index("def cmd_run(")
    end = source.index("def cmd_status(")
    body = source[start:end]
    for forbidden in ("build_status", "status_exit_code", "recommend", "read_last_run_marker"):
        assert forbidden not in body, f"cmd_run must not touch {forbidden}"


def test_status_does_not_import_or_call_run(tmp_path, clean_env, capsys, monkeypatch):
    """The other direction: `status` must not call into `run` either."""
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    start = source.index("def cmd_status(")
    end = source.index("def main(")
    body = source[start:end]
    for forbidden in ("cmd_run(", "execute_run(", "evaluate_rule(", "write_last_run_marker("):
        assert forbidden not in body, f"cmd_status must not call {forbidden}"


# --------------------------------------------------------------------------- #
# classify_report_input
# --------------------------------------------------------------------------- #


def test_classify_is_two_valued_on_purpose():
    """Only "ok" and "collection_failed" exist.

    A richer vocabulary would tempt a caller into treating some failures as
    softer than others, and every one of them means the same thing: do not
    read this file as cluster facts.
    """
    import inspect

    source = inspect.getsource(run_rules.classify_report_input)
    returned = {line.split("return")[1].strip().strip('"') for line in source.splitlines() if "return " in line}
    assert returned == {"collection_failed", "ok"}


def test_classify_missing_file_is_collection_failed(tmp_path):
    assert run_rules.classify_report_input(tmp_path / "gone.json") == "collection_failed"


def test_classify_empty_file_is_not_ok(tmp_path):
    """An empty file is the signature of a crashed writer. Treating it as a
    zero-finding report would read as "the cluster is clean"."""
    path = tmp_path / "v.json"
    path.write_text("", encoding="utf-8")
    assert run_rules.classify_report_input(path) == "collection_failed"


def test_classify_unparseable_file(tmp_path):
    path = tmp_path / "v.json"
    path.write_text("{oops", encoding="utf-8")
    assert run_rules.classify_report_input(path) == "collection_failed"


def test_classify_a_report_without_a_schema_version_is_collection_failed(tmp_path):
    path = tmp_path / "v.json"
    path.write_text(json.dumps({"run_complete": True, "verdicts": []}), encoding="utf-8")
    assert run_rules.classify_report_input(path) == "collection_failed"


def test_classify_missing_run_complete_is_collection_failed(tmp_path):
    """Absent `run_complete` must not be read as `true`. An older or partial
    writer that omitted the key did not finish."""
    path = tmp_path / "v.json"
    path.write_text(json.dumps({"verdicts": []}), encoding="utf-8")
    assert run_rules.classify_report_input(path) == "collection_failed"


def test_classify_run_complete_false_is_collection_failed(tmp_path):
    path = tmp_path / "v.json"
    path.write_text(
        json.dumps({"run_complete": False, "verdicts": [], "counts": {}}), encoding="utf-8"
    )
    assert run_rules.classify_report_input(path) == "collection_failed"


def test_classify_a_good_report_is_ok(tmp_path):
    path = tmp_path / "v.json"
    path.write_text(
        json.dumps(
            {"schema_version": "1.0", "run_complete": True, "counts": {}, "verdicts": []}
        ),
        encoding="utf-8",
    )
    assert run_rules.classify_report_input(path) == "ok"


# --------------------------------------------------------------------------- #
# Atomic writes
# --------------------------------------------------------------------------- #


def test_write_json_atomic_leaves_no_temp_file(tmp_path):
    target = tmp_path / "deep" / "verdicts.json"
    run_rules.write_json_atomic(target, {"a": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}
    assert sorted(p.name for p in target.parent.iterdir()) == ["verdicts.json"]


def test_write_json_atomic_does_not_truncate_on_failure(tmp_path, monkeypatch):
    """A reader must never see a half-written report. The old file stays
    intact until os.replace swaps in the complete new one."""
    target = tmp_path / "verdicts.json"
    run_rules.write_json_atomic(target, {"generation": 1})

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(run_rules.os, "replace", boom)
    with pytest.raises(OSError):
        run_rules.write_json_atomic(target, {"generation": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"generation": 1}
