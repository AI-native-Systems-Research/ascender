# Ascender architecture

![Ascender architecture: an agent session follows Ascender's skills and calls the ascender CLI; the CLI reads the llm-d cluster, works through six steps, and keeps all its state in a private workspace](architecture.svg)

## Agent skills around a Python CLI

Ascender has two layers. An agent follows Ascender's skills, and the
skills call a Python command line tool, `ascender`.

**The skills** are 13 plain `SKILL.md` files in `skills/`. Each one is a
set of steps written for an agent: which commands to run, in what order,
and what to do with what comes back. Any agent that can read a file and
run a shell command can follow them (Claude Code, Codex, or another).
Nothing in Ascender needs one agent in particular.

The skills stay in the clone. `ascender skills link` puts a link to each
one in the agents' skills folders (`~/.agents/skills/`, and
`~/.claude/skills/` when Claude Code is in use). A link (a "symlink")
points at the skill's folder in the clone, so a `git pull` updates the
skills and the CLI together. Then the owner calls a skill by its name:
`/ascender-tick` in Claude Code, `$ascender-tick` in Codex. Any agent can
also "follow `~/git/ascender/skills/ascender-tick/SKILL.md`", and scheduled
runs do. Each skill finds the clone by following its own link, and runs
the clone's `.venv/bin/ascender`.

**The agent does the judgment.** It does the work that needs reading and
writing in words: it groups flags into findings, writes a finding's test
plan and its answer, writes notes on what a finding means, and talks with
you in chat.

**The CLI does everything that must be exact.** It reads the cluster,
saves each day, runs the detectors and checks, and keeps every record in
the workspace. It also holds the rules:

- `ascender move-on` tells the agent each finding's next step, and
  whether this session may do it.
- It checks what the agent wrote. For example, every number or line of
  code an answer cites must point at a file that holds it.
- It refuses what a session may not do. A scheduled session starts with
  `ASCENDER_UNATTENDED=1`, and then no command records a choice that
  only you may make. A go needs your own reply with its short code.

So the rules do not depend on the agent behaving well. If the agent
forgets a step or tries a wrong one, the CLI says no.

**Every step is a file.** Each command runs, writes its result to the
workspace, and stops. There is no server and no clock. A scheduler
starts a fresh agent session once a day, and it picks up from the files
where the last one stopped.

Of the 13 skills, you use only a few yourself.

**Scheduled.** Your agent host starts these. You set them up once.

| Skill | What it does |
| --- | --- |
| `ascender-tick` | the daily run: steps 1 to 6 below |
| `ascender-sweep` | weekly, if you want it: looks for what the rules miss |

**You call these.** Ask your agent to follow them.

| Skill | When |
| --- | --- |
| `ascender-bootstrap` | once, to set up Ascender |
| `ascender-guide` | when something waits on you: "walk me through my findings" |
| `ascender-rule-change` | now and then, to turn a rule on or off or change its levels |

**Used by other skills, or for one step by hand.** You rarely call these
yourself.

| Skill | Used by |
| --- | --- |
| `ascender-case` | the tick, to move each finding on. Call it to move one finding on now, or to file an issue you approved |
| `investigation` | each finding's test |
| `ascender-inbox` | the guide, for each item that waits on you |
| `ascender-cluster-setup` | the bootstrap, to draft `cluster.yaml` |
| `ascender-record-daily` | nothing: the tick takes the snapshot itself. Call it to catch up on missed days |
| `llm-d-rule-pack`, `llm-d-peer-group`, `llm-d-headroom` | nothing: the tick runs the detectors itself. Call one for a single detector's report |

## The other parts

**The llm-d cluster.** The cluster you watch. Ascender reads it in two
ways only: PromQL queries to Prometheus or Thanos (vLLM and EPP metrics),
and `kubectl get` and `kubectl logs` on a fixed list of resource types,
never Secrets. It never writes to the cluster. (A study may also make a
read-only Prometheus capture.)

**The workspace.** A private folder, one per cluster, outside this repo.
It holds your settings and everything Ascender records and decides, as
plain files: YAML, JSON, JSONL and Markdown. Nothing in it is ever pushed
to this repo.

**Study tools.** Outside tools that help test a finding. They are
optional and installed on their own. Ascender starts them only through
its study runtime (`ascender/investigation/`), and only after a go when
the run is costly. Run output goes to `runs/` in the workspace.

**GitHub.** The only outside service Ascender writes to: one issue for
llm-d, filed with `gh` (only `ascender/github.py` runs it), in a session
with the owner there.

## One daily run

| Step | What happens | Code | Writes |
| --- | --- | --- | --- |
| 1. Record | Saves the day's Prometheus replies, plus the cluster config, short log tails and image versions | `ascender/recorder/`, `ascender/collect/` | `snapshots/<day>/` |
| 2. Check | Runs the three detectors (rule pack, peer group, headroom) and the goal, SLO, shape, tier, router and stall checks, offline, on the saved day | `detectors/`, `ascender/goals.py`, `slo.py`, `shape.py`, `tiers.py`, `routers.py`, `stalls.py` (with `steps.py`) | `snapshots/<day>/verdict/` |
| 3. Flag | Turns each thing worth a look into a flag. A flag whose cause is already known joins that finding; the rest wait | `ascender/signals.py` | `signals/<day>.json` |
| 4. Group | The agent groups the waiting flags: one suspected cause per finding | `references/grouping.md`, `ascender group draft`, then `apply` | `cases/<id>/` |
| 5. Move on | Takes each finding forward until it needs a go, an answer or a setup fix, or is done | `ascender move-on`, `ascender/cases/`, `ascender/survey.py`, `ascender/preflight.py`, `ascender/investigation/` | `cases/<id>/`, `runs/` |
| 6. Report | Lists what waits on the owner and where each finding is, and runs your notify command | `ascender/inbox.py`, `view.py`, `guide.py`, `ui/`, `notify.py` | `inbox/`, `views/<day>.md` |

Steps 1 to 3 are one command, `ascender tick`. Only step 1 talks to the
cluster; every step after it reads saved files.

On a day that records the EPPs' endpoint lists, steps 1 and 2 scope each
pool by the servers in its lists, not by its server label. An
InferencePool with traffic that no pool holds is then watched from that day
as a provisional pool: step 2 runs the rule pack and the peer group on it
with generic rules, from a temporary folder. It is never written to
`cluster.yaml`. See "Provisional pools" in [reference.md](reference.md).

## A finding's path

```
open → floor → plan → plan review → test → answer → verdict → work item → follow-up
```

A finding ends as a work item (a hand-off for your operators, or a
drafted issue for llm-d) or as "nothing to do". It stops on the way only
for a go (a costly test), a question only you can answer, or a setup fix
(something on your machine a step needs, such as the metrics key). How
much it does alone depends on two settings you choose: the standing rule
and the cost limit (see [getting-started.md](getting-started.md)).

**The floor** is a step of its own, between open and plan. Three checks
run on the saved data: when it started (onset), every server or some
(spread), and what changed near the start (change). They are facts, each
with the file that holds it, and they name no cause. The step needs no
approval. The code is `ascender/survey.py`; `ascender case floor ID` runs
it and writes `cases/<id>/floor.json`. The same file holds the toolbox:
checks the agent may run during the test (`ascender case check ID --tool
load-and-mix|router|measurement|compare`), each writing a file the answer
can cite.

**The test** works a list of leads, the places to look, best first
(`ascender/cases/leads.py`, kept in `cases/<id>/leads.json`). In a test
with no simulator, the cheap loop (`ascender/cases/loop.py`) runs one
lead at a time on saved data, code and, if allowed, a read-only capture.
It stops when a lead is ruled in, when no lead it may run is left, or at
its limits (`guide.loop_limits` in `cluster.yaml`). Then the study leaves
by an exit the code checks first (`ascender/cases/exits.py`): ask you a
fact, or start a new round for Spotlights, a simulator run or a rung 3
hand-off. Free reads (saved data, records, code) are never asked; a
missing key or tool is a setup fix, found by `ascender preflight`
(`ascender/preflight.py`). See "How a finding is studied" in
[reference.md](reference.md).

## Code layout

| Folder | What is in it |
| --- | --- |
| `ascender/` | the `ascender` command: tick, snapshot, findings, inbox, map, page |
| `ascender/recorder/` | saves each day's Prometheus replies |
| `ascender/collect/` | the only code that runs `kubectl` |
| `ascender/cases/` | a finding's steps |
| `ascender/investigation/` | the study runtime and its checks |
| `ascender/ui/` | the page (`ascender ui`): its server, its JSON and the window's own files |
| `detectors/` | the rule pack, peer group and headroom detectors, and their shared core |
| `skills/` | `SKILL.md` files any agent can follow |
| `rules/generic/` | the starting rule library |
| `references/` | the grouping playbook and the agent host setup |
| `tests/` | the tests |

## The page

`ascender ui` is one window in the owner's browser, served from this
machine only.

- `ascender/ui/server.py` starts it on 127.0.0.1, makes a new token each
  start, checks the token, the Host and the Origin of every request, and
  refuses to start in an unattended session. It serves a fixed list of
  files and JSON, with a strict content policy.
- `ascender/ui/api.py` gives each view as JSON: the folders and their
  cards, a finding for the reading pane, the Configuration view. It reads
  through `data.py` and the map (`guide.py`), and sends every choice
  through `actions.py`, the same code the commands use, with
  `source: ui`.
- `ascender/ui/charts.py` draws the evidence charts as SVG, with every
  value escaped. `helper.py` runs the owner's agent for the read-only
  helper bot, with `ASCENDER_UNATTENDED=1`.
- `ascender/ui/web/` is the window itself: plain HTML, CSS and ES
  modules, with no build step. It uses IBM's Carbon design. Its files
  are kept in `web/vendor/`, pinned by hash, so nothing loads from the
  internet; `scripts/vendor_carbon.py --check` checks them, and
  `--update` fetches a new version.

## More

- [getting-started.md](getting-started.md): set up and schedule the daily run.
- [reference.md](reference.md): how each part works, in detail.
- `docs/starter/architecture.html` (open it in a browser): the same
  design, with more pictures and the safety layers.
