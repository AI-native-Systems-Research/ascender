# Ascender Roadmap

This document describes what is being worked on now, what is planned next, and
where the project is headed. It is a snapshot: the issues and pull requests
listed here are the authoritative record; this file gives a quick overview.

---

## Near-term (in progress or on the queue)

### Traffic-driven attribution — watch first, name later (issue [#177](https://github.com/AI-native-Systems-Research/ascender/issues/177))
Ascender today asks what pools to watch at setup. This three-step change
switches it to watching first, based on EPP endpoint lists, and asking for
names only once traffic is seen. That removes a setup step and lets Ascender
start watching provisional pools on day one.

### Turn the six watch-only checks on for new workspaces (issue [#192](https://github.com/AI-native-Systems-Research/ascender/issues/192))
Six checks (SLO, shape, tiers, busy, stalls, routers) start watch-only. New
owners who never edit `rules/watch-only.yaml` never see findings from them.
This change turns all six on for new workspaces during bootstrap (with the
owner's yes), adds a default `shape.yaml` with cautious bands, and sends
existing workspaces one inbox item to ask which checks they want on.

### UI: show hand-edited config files in the Config tab (issue [#35](https://github.com/AI-native-Systems-Research/ascender/issues/35))
Most settings can only be changed by hand today. The Config tab (added in
PR [#174](https://github.com/AI-native-Systems-Research/ascender/pull/174)) shows no view of them. This change adds a read-only display of each
config file's current values, using the same loaders the daily run uses, so
the page and the next tick agree.

---

## Mid-term (planned)

### Edit config files from the UI
The Config tab will show config files read-only first (above). The next step
is an owner-gated write path: draft a change, check it with the loader, show
the diff, ask for a go, write a dated copy, record an event. Each file needs
its own flow.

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
