# AI contributions: security policy

Coding agents write much of Ascender's code. This page says what an agent
may change, what it must not, and how a person checks its work. It only
gathers rules that live elsewhere; the full rules are in
[AGENTS.md](AGENTS.md), [CONTRIBUTING.md](CONTRIBUTING.md) and
[docs/review-rubric.md](docs/review-rubric.md).

## What an agent may do

- Change code, tests, docs and skills on a branch, and open a pull
  request (PR) against `main` that says which issue it fixes
  (`Fixes #N`) and which tests it ran.
- Change only what the task needs.

Every agent change goes through a PR. A person reviews it and decides
whether it merges.

## What an agent must not do

**In the repo.** These rules are in [AGENTS.md](AGENTS.md) and
[CONTRIBUTING.md](CONTRIBUTING.md):

- **No real data.** Nothing from a real workspace or cluster goes into the
  repo: no cluster, pool, namespace, model or host names, no real numbers,
  no dates of real checks. An agent never reads a real workspace. Use
  made-up names.
- **No personal details.** No personal names, home folder paths or email
  addresses in tracked files. If an example needs a person, use "Avery".
- **No stored keys or certificates.** Never commit a PEM certificate or
  key, even a fake one. A secret scanner blocks the commit. Tests make
  certificates at run time with `tests/fake_certs.py`.
- **Tests stay safe.** A test never reads real data, the home folder or
  the network. It stops only the programs it started, through their own
  handle, and never kills by name or process id.
  `tests/test_safety_scan.py` checks this.
- **Ascender stays read-only.** No writes to the cluster, no HTTP writes,
  no Kubernetes Secrets. Only a short list of files may run `kubectl` or
  `gh` (`CLI_ALLOWED` in `tests/test_safety_scan.py`). A new entry needs
  a reason in the PR.
- **No workflow changes.** Agents do not push changes under
  `.github/workflows/`. A workflow change alters what CI runs.
- **No `git stash`** when several worktrees are in use. The stash is
  shared, and agents once swapped each other's work.
- **Skills work with any agent.** No launcher, settings file, permission
  mode or hook that only one agent has. Safety rules go in the `ascender`
  command itself.

[corrections.jsonl](corrections.jsonl) lists mistakes agents made here
before, with why each mattered. Agents read it before they start.

## Ascender's own safety at run time

Ascender is run by agents too, through its skills. The code, not the
agent, enforces the owner's choices:

- **Owner-only steps need the owner's own yes.** A go on a costly test,
  a change to `cluster.yaml`, filing an issue, and the rest of "What only
  you do" in [docs/getting-started.md](docs/getting-started.md). A go
  needs the owner's own reply with the item's short code. An agent never
  gives the owner's go and never chooses for the owner.
- **Unattended runs are limited.** In a scheduled session
  (`ASCENDER_UNATTENDED=1`), Ascender refuses to record a choice only the
  owner may make, to file an issue, or to turn the standing rule on or
  off.
- **The standing rule.** It is off by default. Only the owner turns it
  on, in a session with them there. While it is on, the `ascender`
  command approves a fixed list of low-risk steps itself, and records
  each approval. See "The standing rule" in
  [docs/reference.md](docs/reference.md).
- **The guard.** At setup, the agent is blocked from writing the owner's
  answers (`inbox/answers/`) and from the risky commands
  (`ascender bootstrap guard`).

## Hive's agents on this repo

Hive (<https://github.com/hivecommons/hive>) runs agents on this repo at
ACMM Level 5 (ACMM is the AI Codebase Maturity Model). Hive files issues
with the `ai-fix-requested` label and works them. Its Level 5 rules say
that no agent may:

- merge a pull request;
- push to `main` (agents use feature branches);
- remove a hold or review label from its own PR;
- force-push or rewrite published history;
- close an issue without evidence (a merged PR, or why the issue is
  invalid or a duplicate).

A PR a Hive agent opens waits for a person. A person reviews it and
decides whether to merge it; a reviewer agent's comments do not. See
Hive's
[ACMM policy matrix](https://github.com/hivecommons/hive/blob/v6/src/docs/acmm-policy-matrix.md)
and [Level 5 rules](https://github.com/hivecommons/hive/blob/v6/examples/acmm/l5.md).

This repo has **no in-repo AI-fix workflow, on purpose**. Hive already
does that work. A second agent inside this repo's CI, with write rights
and an API key, would add a second trust boundary to guard. One is
enough. See Hive's
[ACMM waivers](https://github.com/hivecommons/hive/blob/v6/src/docs/acmm-waivers.md).

## How a person reviews agent work

A person reviews every agent PR with
[docs/review-rubric.md](docs/review-rubric.md), the same as any other PR:

- It does what the issue asks and nothing else.
- The changed code has tests, and the `tests` CI check is green.
- No real values, personal names or home folder paths, in code, tests,
  docs, commit messages or the PR text. CI cannot check this. A reviewer
  with a workspace runs `scripts/check_no_real_values.py` on the changed
  files.
- Ascender still only reads the cluster, and no owner-only step happens
  without the owner's yes.
- A changed skill still works with any agent.

The checklist in
[.github/pull_request_template.md](.github/pull_request_template.md)
covers the same points. Request changes for a wrong result, a missing
test, a real value, or an automated owner-only step.

## Reporting a security problem

Do not open a public issue for a security problem. Contact the
maintainers privately.
