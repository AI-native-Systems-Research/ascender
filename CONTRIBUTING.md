# Contributing to Ascender

Thanks for helping. This guide says how to set up, test and send a
change. For what a reviewer checks, see
[docs/review-rubric.md](docs/review-rubric.md).

## Set up

You need Python 3.11 or newer.

```
git clone https://github.com/AI-native-Systems-Research/ascender
cd ascender
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
```

Always use the project's `.venv`. Your system `python3` may have the
`kubernetes` package, and the detectors refuse to run when it is there.

If you work in a git worktree, give each worktree its own `.venv` (run
the two lines above in it).

## Run the tests

Run only the tests for the code you changed. Name the test files:

```
.venv/bin/python -m pytest -q tests/test_starter_docs.py
```

The full suite (`.venv/bin/python -m pytest -q`) takes about half an
hour. You don't need to run it. CI runs it on every pull request (the
`tests` workflow in `.github/workflows/test.yml`).

CI runs the suite under coverage, split over four machines. The coverage
floor is `fail_under` in `.coveragerc`. A pull request that drops coverage
below it fails. `scripts/coverage.sh` makes the same checks in one run. It
uses the same `.venv` and takes pytest arguments, so you can run it yourself.

A warning is a test failure (`filterwarnings = ["error"]` in
`pyproject.toml`).

## Rules for tests

- **No real data.** A test never reads a real workspace, a real cluster
  or real data. It makes what it needs in a temp folder, with made-up
  names (see `tests/made_up_cluster.py`). `conftest.py` points every test
  at an empty workspace, so a test that forgets this finds nothing.
- **Keep tests generic.** Don't shape a test, or the code, around one
  real workspace or cluster.
- **Stop only what you started.** A test stops a program through the
  handle it got when it started it (`proc.terminate()`, `proc.kill()`).
  Never kill by name or by process id, and never pick from the machine's
  process list. `tests/test_safety_scan.py` checks this.
- **No machine git config.** `conftest.py` gives the run its own git
  config. A test that needs the machine's own asks for the
  `machine_git_config` fixture.

## No real values in the repo

Nothing in this repo may name or describe a real cluster: no real
cluster, pool, namespace, model or host names, no real measurements, no
dates of real checks, and no personal names or home folder paths. Use
made-up names. If an example needs a person, use "Avery".

If you have an Ascender workspace, install the local check as your
pre-push hook. It reads the real values from your workspace and stops a
push that holds one:

```
.venv/bin/python scripts/check_no_real_values.py --install-hook
```

You can also run it on files by hand:
`.venv/bin/python scripts/check_no_real_values.py PATH ...`. It needs a
workspace, so it does not run in CI.

## Skills

The skills are plain `SKILL.md` files in `skills/<name>/`. Any coding
agent can follow them, so don't write one for a single agent. A skill
runs its tools as `python -m <module>`, never by file path. To check a
skill against the Agent Skills spec:

```
.venv/bin/python scripts/check_skill_spec.py skills/<name>
```

A change should add no new problem. Today one skill already fails it:
`ascender-tick`, whose `SKILL.md` is over the spec's 500-line limit.

## Safety rules in the code

- Ascender only reads the cluster. It sends no HTTP writes, and only a
  short list of files may run `kubectl` or `gh` (`CLI_ALLOWED` in
  `tests/test_safety_scan.py`, which checks all of this). The daily
  snapshot runs `kubectl` only through `ascender/collect/`, with only
  `get` and `logs`. Only `ascender/github.py` runs `gh`. Don't add a new
  file to that list without a good reason, and say why in the pull
  request.
- Some steps belong to the owner only: a go on a costly test, a change to
  `cluster.yaml`, filing an issue, and the others listed under "What
  only you do" in [docs/getting-started.md](docs/getting-started.md).
  Code must not take these steps without the owner's own yes, and a
  scheduled session (`ASCENDER_UNATTENDED=1`) must not record them.
- One card per decision; pods, days and flags are evidence. When many
  things ask the owner the same question with the same choices, write
  one inbox card and list them on it. Key the card by what the owner
  decides (a namespace and a set of pools, say), not by a pod name, so a
  rollout or a day with missing data does not ask again.

## Docs

Write in plain English: short sentences and common words. Use the
correct technical term and explain it the first time you use it. Never
invent a stand-in: write "decode server", not "reply server". The term
lists in `skills/ascender-tick/plain-words.md` show which words to keep. Update the docs when a change
alters what a user sees or does.

## Git

- Branch from `main` and open a pull request against `main`.
- Say which issue it fixes (`Fixes #N`) and which tests you ran.
- If you use several worktrees, don't use `git stash`. The stash is
  shared by all worktrees of a clone. Make a work-in-progress commit
  instead.
