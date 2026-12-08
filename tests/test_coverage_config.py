"""One coverage floor for all of Ascender (merge design, decision 4).

.coveragerc measures ascender/ (with ascender/investigation/), detectors/
and scripts/ together, follows child processes (many tests run code as a
separate program, which would otherwise read 0%), and holds one floor.
scripts/coverage.sh runs it. This pins that contract; the measurement of
scrubbed-environment children is tested end to end in
tests/investigation/test_scrubbed_env_coverage.py (run under coverage).
"""
from __future__ import annotations

import configparser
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


def test_there_is_one_floor_and_it_is_real():
    assert _rc()["report"].getfloat("fail_under") >= 80
    assert not (ROOT / "scripts" / "check_coverage_floor.py").exists()   # groundwork's own


def test_the_runner_uses_the_config_and_the_venv():
    text = (ROOT / "scripts" / "coverage.sh").read_text(encoding="utf-8")
    for s in ('COVERAGE_PROCESS_START="$ROOT/.coveragerc"', 'COVERAGE_DATA_DIR="$ROOT"',
              '.venv/bin/python', "coverage combine", "coverage report"):
        assert s in text
