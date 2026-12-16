# Notes for coding agents

This file is for any coding agent working on Ascender's code. It is short
on purpose. [CONTRIBUTING.md](CONTRIBUTING.md) has the full rules, and
[docs/review-rubric.md](docs/review-rubric.md) says what a reviewer
checks.

Ascender is a Python CLI (`ascender/`, `detectors/`) with agent skills
around it (`skills/*/SKILL.md`). [docs/architecture.md](docs/architecture.md)
shows how the parts fit.

## Set up and test

```
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q tests/test_<the code you changed>.py
```

- Use the project's `.venv`, never the system `python3`. A new worktree
  needs its own `.venv`.
- Run only the tests for the code you changed. The full suite takes
  about half an hour; CI runs it, under coverage, on every pull request.

## Rules

- **No real data.** Never read a real workspace (for example under
  `~/ascender-workspaces`) and never copy anything from one into the
  repo. Use made-up names. No personal names, home folder paths or email
  addresses in tracked files; if an example needs a person, use "Avery".
- **Tests stay generic** and never read real data.
- **Tests stop only what they started**, through the program's own handle.
  Never kill by name or by process id.
- **No `git stash`** when several worktrees are in use. The stash is
  shared. Make a work-in-progress commit instead.
- **Don't run the skills** in `skills/` while working on the code unless
  you are asked to. They are for running Ascender against a real cluster.
- **Owner-only steps stay with the owner.** Code must never take one
  without the owner's own yes: a go on a costly test, filing an issue, a
  change to `cluster.yaml`, and the rest of "What only you do" in
  [docs/getting-started.md](docs/getting-started.md).
- **Skills work with any agent.** Keep `SKILL.md` files free of features
  that only one agent has. Check a changed skill with
  `.venv/bin/python scripts/check_skill_spec.py skills/<name>`; it
  should add no new problem (`ascender-tick` is already over the
  500-line limit).
- **Plain English** in docs, messages and pull requests: short sentences,
  common words.
- Add or change only what the task needs.

## Past mistakes

[corrections.jsonl](corrections.jsonl) lists mistakes agents made here
before, one per line, each with why it mattered and what to do instead.
Read it before you start. When you are corrected on something that
could happen again, add a line.
