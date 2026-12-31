# Changelog

What changed in each version of Ascender, newest first. It lists only what
an owner would notice: new features, changed commands or files, and fixes
that change a result. The pull requests hold the rest.

Versions before 1.0 may change commands and file formats. Such a change is
listed under **Changed**, with what to do about it.

## 0.1.0 (not released yet)

The first release. There is no earlier version to upgrade from, so this is
a list of what it can do.

### Setup

- The `ascender-bootstrap` skill takes you from install to a working daily
  run. Nothing of yours is written before you say yes.
- A fast path drafts everything and asks for two yeses: one for the reads,
  one for the files.
- Ascender drafts `cluster.yaml` from the cluster itself, and finds the
  pools from the router (EPP) deployments when it may not read
  InferencePools.
- A new cluster does not have to wait a week. Early baselines are used at
  once, and findings from them say they are early.
- `ascender bootstrap status` says what is done, what waits and until when.
  `ascender bootstrap report` says what setup did.
- Setup turns on the goal, traffic shape, stall and router checks. The
  tier and busy-period checks only watch until you add them to
  `turned_on:` in `rules/watch-only.yaml`.

### The daily run

- `ascender tick` saves the day's metrics, config and short log tails, runs
  the checks on the saved copy, and turns what they see into flags.
- It only reads the cluster, and never reads Kubernetes Secrets. Secret
  values it recognizes in config and logs are withheld from what it saves.
- Three detectors: fixed health rules, each server against its peers, and
  wasted capacity.
- Checks for your goals and error budget, traffic changes, priority tiers,
  busy periods, stalled vLLM servers and router takeovers.
- Changes in the cluster, such as a new router or image, are noticed and
  shown to you.

### Findings

- Flags with one suspected cause become one finding. Each ends as a
  hand-off for your operators, a drafted issue for llm-d, or "nothing to
  do".
- Ascender tests a finding on the saved data and the code. It can also use
  the BLIS simulator, which is optional (`ascender sim install`).
- Every number or line of code an answer cites must point at a file that
  holds it.
- After a fix, Ascender checks the days that follow against what it
  expected.

### Your choices

- Costly steps wait for your go. The standing rule lets Ascender approve
  smaller steps itself, up to a cost limit you set. It is off by default.
- A scheduled run can't give your go, file an issue, or turn on the
  standing rule.
- See findings and answer questions in the browser (`ascender ui`, this
  machine only), in chat with your agent, or in a terminal
  (`ascender map`).
- The page can change `cluster.yaml`, rule settings and baselines. It
  drafts the change, shows it and asks first.

### Good to know

- You need Python 3.11 or newer, a coding agent, and read-only access to
  Prometheus (or Thanos) and `kubectl`.
- The skills are plain `SKILL.md` files, so any coding agent can follow
  them.
- The stall and router checks can't be replayed on past days yet. The
  shape, tier and busy checks can.
