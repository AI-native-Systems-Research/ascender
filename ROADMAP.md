# Ascender Roadmap

This document describes what is being worked on now, what is planned next, and
where the project is headed. It is a snapshot: the issues and pull requests
listed here are the authoritative record; this file gives a quick overview.

---

## Near-term (in progress or on the queue)

### Turn the six watch-only checks on for new workspaces (issue [#192](https://github.com/AI-native-Systems-Research/ascender/issues/192))
The code is merged: setup turns on six checks (SLO, shape, tiers, busy,
stalls, routers), with the owner's yes, and existing workspaces are asked
once which checks they want on. What is left is a noise check on stored
days, to see if any default opens too many findings.

---

## First release: 0.1.0

Ascender has no tagged release yet. The first one is `0.1.0`: ready to use,
but commands and file formats may still change. It can be made when all of
these are true:

- [x] **Watch traffic first, ask for names later** is on `main` (issue
      [#177](https://github.com/AI-native-Systems-Research/ascender/issues/177)).
- [ ] **The six checks are settled** (issue [#192](https://github.com/AI-native-Systems-Research/ascender/issues/192)): the
      noise check is done, and any default that is too noisy is fixed or
      left off.
- [ ] **One clean setup on a new workspace**, from install until
      `ascender bootstrap status` says setup is done, with no fix by hand.
- [ ] **A changelog is started**: a `CHANGELOG.md` that says what is in
      `0.1.0`.
- [ ] **No known case where Ascender saves a secret.** Open now: issues
      [#617](https://github.com/AI-native-Systems-Research/ascender/issues/617) and [#623](https://github.com/AI-native-Systems-Research/ascender/issues/623).
- [ ] **CI passes on the commit to be released.**

Making the release is a maintainer's step: set the version in
`pyproject.toml`, tag the commit and publish. No agent does it.

---

## Mid-term (planned)

### Edit more config files from the UI
The Config tab can change `cluster.yaml`, rule settings and baselines (PR
[#96](https://github.com/AI-native-Systems-Research/ascender/pull/96)). It shows the other hand-edited config files read-only.
The next step is an owner-gated write path for those: draft a change, check
it with the loader, show the diff, ask for a go, write a dated copy, record
an event. Each file needs its own flow.

### Shape findings to the simulator
The shape check flags traffic changes (rate, prompt size, answer size, model
mix). Today those flags do not carry a goal or a software-settings lead, so
they cannot exit through the simulator. When a shape flag shares a finding
with a missed goal, it can carry that lead. That connection is the missing
piece.

### Replay commands for stalls and routers
`stalls` and `routers` have no replay command today. Existing workspaces do
not need one for the watch-only activation (the saved flags are already there).
If owners want to test new settings on stored days, replay commands make that
possible.

---

## Long-term (direction, no commitment)

- **More attribution types.** EPP endpoint lists cover one source. Other
  signals (service labels, namespace ownership, cost model data) could
  extend attribution without changing the existing path.
- **More detector types.** The detector framework (`detectors/`) is
  designed to be extended. New detectors for memory pressure, scheduling
  delays, or model version drift are natural next steps.
- **Simulator breadth.** More finding types reaching the simulator means
  more automated answers and fewer hand-offs that wait on the owner.

---

## How to contribute

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, test, and PR rules.
See [docs/review-rubric.md](docs/review-rubric.md) for what a reviewer checks.

The near-term items above have open issues with detailed specs. If you want
to pick one up, comment on the issue first.
