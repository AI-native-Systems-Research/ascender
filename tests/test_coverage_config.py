"""One coverage floor for all of Ascender (merge design, decision 4), plus a
floor for each file on its own (issue #65).

.coveragerc measures ascender/ (with ascender/investigation/), detectors/
and scripts/ together, follows child processes (many tests run code as a
separate program, which would otherwise read 0%), and holds one total floor
and one per-file floor. scripts/coverage.sh runs it and checks both. This pins that contract; the measurement of
scrubbed-environment children is tested end to end in
tests/investigation/test_scrubbed_env_coverage.py (run under coverage).
"""
from __future__ import annotations

import configparser
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RC = ROOT / ".coveragerc"


def _rc() -> configparser.ConfigParser:
    cp = configparser.ConfigParser()
    assert cp.read(RC, encoding="utf-8") == [str(RC)]
    return cp


def _lines(value: str) -> set[str]:
    return {v.strip() for v in value.replace(",", "\n").splitlines() if v.strip()}


def test_one_source_scope_covers_every_python_root():
    assert _lines(_rc()["run"]["source"]) == {"ascender", "detectors", "scripts"}
    assert (ROOT / "ascender" / "investigation").is_dir()   # inside ascender/


def test_children_are_measured():
    run = _rc()["run"]
    assert _lines(run["patch"]) >= {"subprocess", "_exit"}
    assert run.getboolean("parallel") and run.getboolean("branch")
    # every process writes its data in the checkout root, wherever it ran
    assert run["data_file"].startswith("${COVERAGE_DATA_DIR")


def test_there_is_one_total_floor_and_it_is_real():
    assert _rc()["report"].getfloat("fail_under") >= 80
    assert not (ROOT / "scripts" / "check_coverage_floor.py").exists()   # groundwork's own


def test_each_file_has_its_own_floor_under_the_total():
    rc = _rc()
    assert 50 <= rc["file_floor"].getfloat("fail_under") <= rc["report"].getfloat("fail_under")


def test_the_file_floor_keeps_up_with_the_total():
    # A file floor left far under the total lets one file slide a long way
    # before CI notices. Raise both together.
    rc = _rc()
    assert rc["report"].getfloat("fail_under") - rc["file_floor"].getfloat("fail_under") <= 10


def test_coverage_itself_does_not_object_to_the_per_file_section():
    env = {k: v for k, v in os.environ.items() if not k.startswith("COVERAGE_")}
    env["COVERAGE_RCFILE"] = str(RC)
    run = subprocess.run([sys.executable, "-m", "coverage", "debug", "config"],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert str(RC) in run.stdout                    # it read this config
    assert "nrecognized" not in run.stdout + run.stderr


def test_the_runner_uses_the_config_and_the_venv():
    text = (ROOT / "scripts" / "coverage.sh").read_text(encoding="utf-8")
    for s in ('COVERAGE_PROCESS_START="$ROOT/.coveragerc"', 'COVERAGE_DATA_DIR="$ROOT"',
              '.venv/bin/python', "coverage combine", "coverage report"):
        assert s in text


def test_the_runner_checks_each_file_after_the_report():
    text = (ROOT / "scripts" / "coverage.sh").read_text(encoding="utf-8")
    report = text.index("coverage report")
    json_at = text.index('coverage json -q --fail-under=0 -o "$ROOT/coverage.json"')
    check = text.index('scripts/check_file_coverage.py" "$ROOT/coverage.json" || status=$?')
    assert report < json_at < check
