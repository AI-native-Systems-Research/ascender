#!/usr/bin/env bash
# Run the whole suite under coverage, child processes included, and check
# both floors in .coveragerc: the total, then each file on its own
# (scripts/check_file_coverage.py). Uses this checkout's .venv (system
# python3 may hold kubernetes, and the detectors refuse to run under it).
# .github/workflows/test.yml runs the same steps split over four machines:
# change them in both places.
#   scripts/coverage.sh [pytest args...]
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
cd "$ROOT"
export COVERAGE_PROCESS_START="$ROOT/.coveragerc"
export COVERAGE_RCFILE="$ROOT/.coveragerc"
export COVERAGE_DATA_DIR="$ROOT"
"$PY" -m coverage erase
status=0
"$PY" -m coverage run -m pytest "$@" || status=$?
"$PY" -m coverage combine -q
"$PY" -m coverage report --skip-covered --sort=cover || status=$?
"$PY" -m coverage json -q --fail-under=0 -o "$ROOT/coverage.json" || status=$?
"$PY" "$ROOT/scripts/check_file_coverage.py" "$ROOT/coverage.json" || status=$?
exit $status
