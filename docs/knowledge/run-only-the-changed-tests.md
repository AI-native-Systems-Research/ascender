---
title: Run only the tests for the code you changed, and let CI run the full suite
type: decision
layer: project
state: approved
tags: [repo:AI-native-Systems-Research/ascender, testing, ci, coverage]
source: CONTRIBUTING.md and corrections.jsonl (focused-tests-only)
---

Run only the test files for the code you changed, for example
`.venv/bin/python -m pytest -q tests/test_<module>.py`.

Why: the full suite takes about half an hour. CI runs all of it on every
pull request, under coverage, split over four machines. It then checks
two floors set in `.coveragerc`: the total, and each file on its own. A pull
request that drops below either one fails. You can run the same
checks with `scripts/coverage.sh` yourself (it takes pytest arguments), but you don't have to.

A warning counts as a test failure here (`filterwarnings = ["error"]` in
`pyproject.toml`), so fix warnings rather than ignore them.
