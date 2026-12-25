# Risk tiers for changes

This page sorts changes to Ascender by risk, and says what each kind
needs before it is merged. It only collects rules that already live in
[CONTRIBUTING.md](../CONTRIBUTING.md), [AGENTS.md](../AGENTS.md) and
[review-rubric.md](review-rubric.md). If this page and those files ever
disagree, those files win.

No tool sorts a pull request (PR) into a tier. The author and the
reviewer do it by reading the diff. When a PR touches more than one
tier, the highest tier applies.

## What every PR needs

- It branches from `main`, goes to `main`, and names the issue it fixes
  (`Fixes #N`). It changes only what the issue asks.
- The `tests` check is green. CI (the automated checks on GitHub) runs
  the full suite under coverage on every PR, in
  `.github/workflows/test.yml`.
- No real values: no real cluster, pool, namespace, model or host names,
  no real numbers or dates of real checks, no personal names or home
  folder paths. This holds for code, docs, commit messages and the PR
  text.
- Plain English in docs, messages and the PR text.

What is enforced, and what is not:

- **Enforced by CI:** the test suite, the coverage floors and the rule
  tests listed in [quality.md](quality.md). A failure turns the `tests`
  check red.
- **Convention:** no branch rule on GitHub stops a merge when the check
  is red. The rubric says a reviewer approves only when it is green.
- **Convention:** CI cannot check for real values.
  `scripts/check_no_real_values.py` needs a workspace, so it runs only
  on your own machine, by hand or as a pre-push hook.

## Tier 1: docs only

Changes to docs, the README or comments, with no change to how the code
behaves.

- Needs: what every PR needs. Commands named in the README,
  `docs/reference.md` and `docs/architecture.md` must exist in the CLI;
  `tests/test_starter_docs.py` checks this in CI.

## Tier 2: code, tests and skills

Changes to `ascender/`, `detectors/`, `scripts/`, `tests/` or
`skills/`.

- **Tests cover the change**, and a test would fail without it
  (rubric). The author runs the tests for the changed code from the
  project's `.venv` and names them in the PR (convention).
- **Coverage floors** (enforced): `scripts/coverage.sh` fails the CI run
  if total coverage drops below `fail_under` in `[report]` of
  `.coveragerc`, or any one file drops below `fail_under` in
  `[file_floor]`.
- **Warnings fail the run** (enforced: `filterwarnings = ["error"]` in
  `pyproject.toml`).
- **Tests stay safe** (rubric): no real workspace or real data, made-up
  names, and they stop only programs they started, through the
  program's own handle. `tests/test_safety_scan.py` checks the last
  part.
- **Skills:** a changed skill works with any agent, and
  `scripts/check_skill_spec.py skills/<name>` shows no new problem. You
  run that check by hand (convention).

## Tier 3: safety, gates and the owner's steps

Changes to any of these:

- **What Ascender may do to the cluster.** Ascender only reads the
  cluster. A new use of `kubectl`, `gh` or an HTTP write, or a new file
  in `CLI_ALLOWED` in `tests/test_safety_scan.py`, needs a clear reason
  in the PR. `tests/test_safety_scan.py` must still pass (enforced).
- **Code near an owner-only step.** Code must never take an owner-only
  step without the owner's own yes, and a scheduled session
  (`ASCENDER_UNATTENDED=1`) must not record one. The reviewer checks
  this (rubric). The steps are listed below.
- **The gates themselves:** `.coveragerc`, `scripts/coverage.sh`,
  `scripts/check_file_coverage.py` and `.github/workflows/`.
  `tests/test_coverage_config.py` keeps the coverage setup as designed.
  `.coveragerc` says to raise the floors as coverage grows. A change
  under `.github/workflows/` changes what CI runs, and Hive's agents
  cannot push it, so a person pushes it.

Needs: everything in tier 2, plus a reviewer who reads these parts on
purpose. The rubric asks for changes when an owner-only step is
automated.

## Steps no change may take for the owner

These belong to the owner alone. Code must not take them without the
owner's own yes. The full list is in "What only you do" in
[getting-started.md](getting-started.md#what-only-you-do). It includes:

- a go on a costly test;
- filing an issue on GitHub;
- a change to `cluster.yaml` (an agent may draft one; it waits for the
  owner's go);
- deciding on the standing rule (an agent may switch it only on the
  owner's reply with its short code, never in a scheduled run), and
  setting the cost limit.

## PRs from agents

Hive runs agents on this repo at ACMM level 5. Its rules for that level:

- Agents open PRs on a feature branch and stop there. They never merge
  a PR, never push to `main`, and never remove a hold from their own PR.
  A person reviews the PR and merges it.
- More agents may open PRs than at level 4: the scanner, guide,
  architect and strategist may open them too, besides quality, security
  and CI upkeep.

Every agent, Hive or not, also follows [AGENTS.md](../AGENTS.md) and
the past mistakes in [corrections.jsonl](../corrections.jsonl).
