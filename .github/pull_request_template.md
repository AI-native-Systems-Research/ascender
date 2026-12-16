## What and why

<!-- One or two short sentences. Which issue does this fix? -->

Fixes #

## Tests run

<!-- Name the test files you ran, for example:
`.venv/bin/python -m pytest -q tests/test_starter_docs.py`
CI runs the full suite under coverage. -->

## Checklist

- [ ] Tests cover the code I changed, and I ran them from the project's `.venv`.
- [ ] No test reads a real workspace or real data, and no test kills a program by name.
- [ ] No real cluster, pool, namespace, model or host names, no real numbers, no personal names or home folder paths. (If you have a workspace: `scripts/check_no_real_values.py` passes.)
- [ ] If I changed a skill: `.venv/bin/python scripts/check_skill_spec.py skills/<name>` shows no new problem.
- [ ] Docs are updated where a user would see a change, in plain English.
- [ ] No owner-only step happens without the owner's own yes.

See [CONTRIBUTING.md](https://github.com/AI-native-Systems-Research/ascender/blob/main/CONTRIBUTING.md) and [docs/review-rubric.md](https://github.com/AI-native-Systems-Research/ascender/blob/main/docs/review-rubric.md).
