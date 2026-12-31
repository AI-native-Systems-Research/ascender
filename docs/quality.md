# Quality signals

This page lists the quality signals Ascender has today and where to see
each one. There is no dashboard page; each signal lives where it is made.

## CI tests

The `tests` workflow (`.github/workflows/test.yml`) runs on every pull
request and on every push to `main`. It installs Ascender in a `.venv`
and runs the full test suite under coverage. The suite is split by test
file into four `shard` jobs. The `suite` job then puts their coverage
together and checks the floors.

- **Where to see it:** the checks on each pull request, and the
  repo's **Actions** tab.
- **From a terminal:** `gh run list --workflow test.yml --branch main`

## Coverage floor

One coverage floor covers `ascender/`, `detectors/` and `scripts/`. It
is `fail_under` in `.coveragerc`. If coverage drops below it, the CI run
fails.

- **Where to see it:** the coverage report in the `suite` job's
  "Coverage floors" step in each CI run's log. It lists each file below 100%,
  lowest first.
- **Locally:** `scripts/coverage.sh` runs the full suite under coverage and
  prints the same report. It takes a while.

Coverage is not uploaded anywhere, and there is no coverage badge.

## Checks inside the test suite

Some tests guard rules, not features. They run in CI with the rest.

| Test | What it guards |
| --- | --- |
| `tests/test_safety_scan.py` | Ascender only reads the cluster; only listed files run `kubectl` or `gh`; nothing kills a program by name or process id |
| `tests/test_no_cluster_names.py` | no name map (real to made-up names) is tracked |
| `tests/test_starter_docs.py` | the docs and starter pages match the code, and name no real person |
| `tests/test_coverage_config.py` | the coverage setup in `.coveragerc` stays as designed |
| `conftest.py` | every test starts with an empty workspace and its own git config |

Warnings fail the run too (`filterwarnings = ["error"]` in
`pyproject.toml`).

## Check scripts

- `scripts/check_no_real_values.py`: finds real cluster values (names,
  hosts, measurements, dates) in files before they leave your machine. It
  reads the real values from your workspace, so it runs only locally:
  by hand, or as a pre-push hook. It does not run in CI. See "Names" in
  [reference.md](reference.md).
- `scripts/check_skill_spec.py skills/<name>`: checks a skill against the
  Agent Skills spec. Some tests run it on some skills; run it by hand on
  any skill you change. Today every skill passes but `ascender-tick`,
  whose `SKILL.md` is over the 500-line limit.

## Issues

Bugs carry the `bug` label and new work the `enhancement` label.

- **Open bugs:** `gh issue list --label bug`, or the repo's **Issues**
  tab filtered by `label:bug`.
- Some issues are filed by an outside automation and carry its labels
  (for example `acmm`).

## Pull requests

How to measure how many pull requests get merged, and how fast, is in
[metrics.md](metrics.md).
