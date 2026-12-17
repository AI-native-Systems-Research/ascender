# Pull request review rubric

What a reviewer checks on an Ascender pull request (PR). The rules behind
each point are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## 1. It does what it says

- The PR names the issue it fixes, and the change does what the issue
  asks. It changes nothing else.
- The code is correct, including edge cases: empty or missing files, a
  day with no data, a pool with no traffic, a refused command.
- A failure is reported plainly. A check that could not run says so, and
  does not pass by default.

## 2. Tests

- The changed code has tests, and a test would fail without the change.
- The PR says which test files the author ran.
- The `tests` CI check is green. That run is the full suite under
  coverage, with the floor in `.coveragerc`.
- Tests read no real workspace and no real data, and use made-up names.
- Tests stop only programs they started, through the program's own
  handle. Nothing kills by name or process id.
- No sleeps or network calls a test does not need.

## 3. No real values

- No real cluster, pool, namespace, model, host or finding names. No real
  measurements or dates of real checks. No personal names, home folder
  paths or email addresses. Examples use made-up names, and "Avery" for a
  person.
- This applies to code, tests, docs, commit messages and the PR text.
- CI cannot check this. If you have a workspace, run
  `scripts/check_no_real_values.py` on the changed files.

## 4. Safety and the owner's steps

- Ascender still only reads the cluster. A new use of `kubectl`, `gh` or
  an HTTP write needs a clear reason, and `tests/test_safety_scan.py`
  must still pass.
- No owner-only step happens without the owner's own yes: a go on a
  costly test, filing an issue, a change to `cluster.yaml`, and the rest
  of "What only you do" in [getting-started.md](getting-started.md).
- A scheduled session (`ASCENDER_UNATTENDED=1`) still cannot record a
  choice only the owner may make.

## 5. Skills

- A changed skill still works with any agent: no feature only one agent
  has.
- `scripts/check_skill_spec.py skills/<name>` shows no new problem.
  (`ascender-tick` already fails it: its `SKILL.md` is over 500 lines.)
- Commands the skill names exist in the `ascender` CLI.

## 6. Docs and words

- Docs are updated where a user would see the change.
- Docs, messages and the PR text are in plain English: short sentences,
  common words, a technical term explained the first time.
- Technical terms are the correct ones ("decode server", not a made-up
  "reply server"), as listed in `skills/ascender-tick/plain-words.md`.
- Commands named in the README, `docs/reference.md` and
  `docs/architecture.md` exist (`tests/test_starter_docs.py` checks
  this).

## Verdict

- **Approve** when every point above holds.
- **Request changes** for a wrong result, a missing test, a real value,
  or an owner-only step that is automated. Say what to change and why.
- Small wording points can be comments, not a reason to block.
