---
name: ascender-bootstrap
description: 'Take a new owner through Ascender''s first-time setup, phases A to E of docs/starter/setup.html: every step from install to each pool''s fit, baselines, goals and cost model. It runs `ascender bootstrap status`, says what is done, what can be done now and what waits, and does every step that can be done now before it stops (on a new cluster, goals and baselines on day one while the files step waits for the first finished UTC day). It explains, waits for and checks every part the owner owns (the token, logins, goals, cost values, each yes), and writes the owner''s files only through Ascender''s commands, on their yes to the draft shown. It stops when phase E is done or no step can be done now, and says what waits and until when; running it again picks up from there. Use when the owner sets up Ascender for the first time, or asks where setup stands. Attended only: never run it in a scheduled or unattended session. It never runs kubectl itself, never reads the token, and never runs the tick.'
---

# Set up Ascender, phases A to E

The owner is here for all of it. This skill does every setup step an agent
may do. For each step that is the owner's, it says what to do, waits, and
checks the result. It never does the owner's part for them.

## Before you start

1. If `ASCENDER_UNATTENDED` is set (any value but empty, `0`, `false`,
   `no` or `off`), stop. Say that setup needs the owner, and do nothing
   else. If the old name `INVESTIGATION_UNATTENDED` is set, stop too:
   every `ascender` command refuses until it is unset. Tell the owner; don't
   work around it.
2. Ask the owner's name once. You pass it as `--who` on every yes: put
   their real name in place of `<owner-name>`. Never use "agent", "tick",
   "ascender" or "standing-rule" as the name; the commands refuse them, and
   a name that starts with `<` or holds a line break. For `--by` (who
   drafts), give your own name.
3. Say once: this session runs from `<repo>` (it may have started in any
   folder), not from the workspace, so the workspace's guard file does not
   cover it. That is fine for setup: the owner is here, and there is no
   inbox yet. Later sessions should start in the workspace.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links and goes up
two folders. It must hold a `pyproject.toml` with `name = "ascender"`. If
you can't tell which folder this file was read from, try `~/git/ascender`.
If neither holds that file, this skill is a copy, not a link into a clone:
stop, and tell the owner to run `ascender skills link` from their clone.
Each `ascender` command below means `<repo>/.venv/bin/ascender`, run from
`<repo>`. That is not a workspace, so the commands cannot find the
workspace by themselves: give `--workspace <folder>` every time (or set
`ASCENDER_WORKSPACE`), even under `~/ascender-workspaces`.

## The fast path or the interview

Before the loop, ask once: "Do you want me to ask you about your goals and
cost values, or just draft them with the usual starting points and show
you?" The interview is this file, unchanged. The fast path (two yeses: one
for every read, one for every file) is `references/fast-path.md` in this
folder: read it and follow it. Any part can still go to the interview
later (`--leave`). On a fresh start, also ask about the standing rule now,
either way: follow `references/standing-rule.md`.

## The loop

0. If `<repo>/.venv/bin/ascender` is not there yet, no `ascender` command
   can run. Do `tools`, then `install`, then go to 1 (`skills` is next).
1. Run `ascender bootstrap status --workspace <folder> --json`. If setup
   was started in an earlier session, ask the owner for that folder and
   pass it; don't make a new one. Only on a fresh start with no folder
   named yet, leave `--workspace` out. Once you know the agent host, add
   `--host claude-code|codex|other`.
2. Tell the owner, in plain words, what is done and what is next. Each step
   has a `state`:
   - `done`;
   - `next`: the first step that can be done now; you do it;
   - `waiting on you`: it can be done now, but needs the owner. If it is
     the first step that can be done now, it is `next`;
   - `ready`: it can be done now too, after `next`;
   - `not yet`: something it needs is not met. `blocked_by` names the
     steps that hold it up, and `until` says when, if it waits on time.

   `ready` lists every step that can be done now, in order. `waits` lists each
   step that waits on time, with `until_words` (the clock time in UTC and in
   this machine's zone). `summary` says both in plain lines. Read the `next`
   part: its `step`, `why`, `who` and `how`.
3. Do `next`, as the table below says. Then go back to 1. For a step you do
   outside a command, add a note: follow `references/setup-notes.md`.
4. When `next` needs the owner to do something outside this chat (make the
   token file, log in, install a tool, edit a file by hand), say what they
   need to do. Don't stop there: go on to the other steps in `ready`, in
   order, and do each one you can. Then go back to 1.
5. Stop only when status says every step is done (`done` is true, exit code 0; exit 1
   means not done yet), or when no step in `ready` is left that you can do. Then tell
   the owner what is done, what waits on them, and what waits on time and until when
   (status's `waits`, with its `until_words`), and run the setup report
   (`references/setup-notes.md`). Running this skill again picks up from there.
   A `pools` row with `held_out` joined later: say what it needs (`missing`).

When a step waits only on the owner's yes to a draft (status says a draft waits, with
its short code), that is not a stop: show the draft again, and ask for their yes now.

Say it early. As soon as status shows a step that waits on time (on a new cluster: the
probe found no finished day yet), tell the owner at once, in status's own words (its
`summary` lines). Then do the steps that can be done now.

Days are UTC. Never say "tomorrow" alone: give the clock time from
`until_words`, as in "after 00:00 UTC (19:00 EST), plus a few minutes for
the last data to land".

## The steps

The names are status's `step` names, in status's order. The guard comes
right after the workspace folder, so it is in place before any command
writes into the workspace.

| Step | What you do | What waits on the owner |
| --- | --- | --- |
| `tools` | Check Python and git (below). Run the tools check. | Installing anything missing. |
| `install` | Make the `.venv` and install Ascender (below). Run the smoke check. Offer the full suite. | Nothing. |
| `skills` | Run `ascender skills link`. Show the plan. Link on the owner's yes. Name your own skills folder if Ascender does not know it. | The yes. |
| `workspace` | Ask for the folder's path. Make it. | The path. |
| `guard` | Run the guard command. Show the rules. Write them on the owner's yes. | The yes. For another host, setting it up. |
| `cluster-yaml` | Follow `<repo>/skills/ascender-cluster-setup/SKILL.md`. | Pools, names, token path, the yes. |
| `logins` | Check with status. Never touch the token. | The token file, the kubectl login, removing write credentials. |
| `probe` | Preview, then `--confirm` on the owner's yes. Read the result back. | The yes. |
| `files` | Say the start day. Ask where the clones are. Draft. Explain. Approve on their yes. | The answers and the yes. |
| `snapshot` | Preview, then `--confirm` on the owner's yes. Let it finish. | The yes. |
| `pools` | Run `ascender rules pools`. Compare. On a mismatch, draft a cluster.yaml change. | The go on any change. |
| `fit` | For each pool: onboard, explain `report.md`, adopt on their yes. If it waits on a finished day (and `logins` is done), ask once: "Start from today's data so far, or wait for the first full day?" For today's data, follow `references/so-far.md`. | The yes for each pool, and that choice. |
| `baselines` | Show each pool's first baselines file (none yet). Write them on their yes. | The yes. |
| `goals` | For each pool: ask the 6 questions. Offer the starter goals only if asked. Then draft, check, read back, confirm on their yes. | Every answer, and the yes. |
| `cost` | For each pool: run the cost draft. Explain it. Ask for each empty value, saying what headroom leaves out while it stays empty. Show the file; write it on their yes. | Each value (or leaving it empty), and the yes. |

Then the end (below).

A pool is watched (its detectors run) only when its fit, its baselines
file and its cost model are all there; until then it is onboarding. So
setup is done only when every pool has all three.

### tools

`ascender` cannot run before the `.venv` exists, and it stops on a Python
older than 3.11. So check these yourself first: `python3 --version` (3.11
or newer) and `git --version`. If one is missing or too old, tell the owner
what to install, and stop until they have.

Then, from `<repo>` (a git folder), `.venv/bin/python -m ascender.investigation.doctor --offline`
lists the optional tools (BLIS, Spotlights, sim2real; none needed for setup).
Set BLIS up by default anyway, once `install` is done: follow `references/blis.md`.

### install

If `<repo>/.venv` is missing, make it, in `<repo>`:

```
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
```

Never make it with `--system-site-packages`. If the system Python has the
`kubernetes` package, the detectors refuse to start where they can import
it, on purpose. Status says so if the `.venv` has it.

Then the smoke check, two short commands in `<repo>`:

- The command runs: `.venv/bin/ascender --help` lists the commands.
- The detectors start in the `.venv`: their own startup check,
  `.venv/bin/python -c "from detectors.core import safety; print(safety.startup_check())"`.
  It prints three `True` values. If it refuses, it says why (a `kubernetes`
  package, or a write credential or model setting in this shell). Tell the
  owner.

Offer the full test suite (`.venv/bin/python -m pytest -q`, about 28
minutes). Run it only if the owner asks.

### skills

A link (a symlink) in an agent's skills folder to `<repo>/skills/<name>`
lets the owner call the skill by name: `/ascender-tick` in Claude Code,
`$ascender-tick` in Codex. A link, not a copy, so a `git pull` updates it.

1. Run `ascender skills link`. It writes nothing. Tell the owner the plan
   in plain words: the folders (`~/.agents/skills` always, `~/.claude/skills`
   when `~/.claude` is there), the links, any stale copy (an old real
   folder) it would move aside, never delete, and the short code.
2. With the owner's yes (`references/yes.md`):
   `ascender skills link approve --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
   If npx keeps a copy: the owner runs `npx skills remove <name> -g`, then preview again.
3. If you are Claude Code, Codex, Gemini CLI, GitHub Copilot or OpenCode,
   that is all. Else, if you know the folder you read the user's skills
   from, and it is not `~/.agents/skills` or `~/.claude/skills`, run
   `ascender skills link --dir <folder>`. It checks it, then shows the
   plan and a short code. On the owner's yes:
   `ascender skills link approve --dir <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
4. If you don't know your folder, or the command refuses it, ask the owner
   where their agent reads skills, or whether to skip this. Skipping is
   fine: "follow `<repo>/skills/<name>/SKILL.md`" still works.
5. If the owner says no to the links, don't ask again this session: go on
   to the steps in `ready`. Setup stays not done until the links are there.

After a `git pull` that adds or removes a skill, status shows this step
as `next` again. Do it again.

### workspace

If setup was started in an earlier session, the folder is already there:
ask the owner for it, and don't make a new one.

Else ask the owner where the workspace folder goes. It is private and never
pushed: it will hold the cluster's data. A folder under
`~/ascender-workspaces` is the usual place, but the
path is the owner's choice. Make it (`mkdir -p <folder>`). From now
on, pass `--workspace <folder>` every time.

### guard

The guard rules keep every agent session in the workspace out of what only the
owner does: writing answers, the page's requests, the bare `standing-rule on`
and `off`, and the risky commands. Ascender writes them, on the owner's yes.

1. Say which agent host this is, if you know; else ask the owner. Then:
   `ascender bootstrap guard --workspace <folder> --host claude-code|codex|other`
   It shows the rules in the host's own form, the file they go in, and a
   short code. It writes nothing.
2. Explain each rule in plain words, and that it only adds rules: it never
   removes one the file holds.
3. With the owner's yes (`references/yes.md`):
   `ascender bootstrap guard --workspace <folder> --host claude-code|codex --write --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
4. Some rules a host cannot hold (Codex holds only some), and another host
   holds none that Ascender can write. Those are the owner's to set up in
   their host. When they say they have, the command gives a code for their
   word; with their yes:
   `ascender bootstrap guard --workspace <folder> --host codex|other --owner-set-up --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
   Ascender cannot check those rules. Say so.

### cluster-yaml

Follow `<repo>/skills/ascender-cluster-setup/SKILL.md`, from its first step. Do not
copy its steps here. When it has written cluster.yaml, come back to this
loop: status picks up from there (the logins come next). If the owner
wanted the standing rule on, turn it on now, as
`references/standing-rule.md` says (a preview, then their yes with its code).

### logins

Status checks these without sending anything: the token file only by its
size, owner and mode (it is never opened), the kubeconfig as a file, and
write credentials by their names only. Say what it found. Each fix is the
owner's, from their own terminal:

- Put a Prometheus token in the token file cluster.yaml names. Tell the
  owner to log in with `oc login` to the cluster the workspace watches,
  then run this from their own terminal:
  `<repo>/scripts/refresh-prom-token.sh --workspace <folder>`.
  It stops, and writes nothing, if `oc` is logged in to another cluster.
  It saves the token so only the owner can read it, never prints it, and
  then runs the logins check. They run it again each time the token
  expires.
- Say this plainly: "Your `oc` login token works. A read-only
  service-account token (for example with `cluster-monitoring-view`) is
  safer. Put that one in the file by hand instead if you have it." By hand
  means: in the token file, readable only by them (`chmod 600 <file>`).
- Log kubectl in to the cluster, read-only.
- Unset any write credential status names, in the shell that starts this
  agent. That may mean starting a new session.

Never run the token script yourself, even if asked: only the owner runs
it, from their own terminal. Later sessions in the workspace have a guard
rule that blocks it. This session does not run in the workspace, so
nothing blocks it here but you. Never ask for the token, never read it,
and never offer to write it. Wait, or stop and say that running this skill
again picks up from here.

### probe

The first real read: it asks Prometheus how far back it keeps data.

1. Preview, and send nothing: `ascender record probe --workspace <folder>`.
   Say how many requests it will send.
2. With the owner's yes: `ascender record probe --workspace <folder> --confirm`
3. Read the result back in plain words (status shows it too): data is
   held from about a time on (the oldest point with vLLM data), and the
   oldest day Prometheus fully holds. If only the newest points have data,
   the pools are new or were off before: say so, and that no finished day
   may be held yet. Then say what can be done now and what waits until
   when ("Say it early" above): status gives the time to run the probe
   again, in UTC and in this machine's zone. An empty point between
   points with data means the pools were off then, not that data aged out.

If it found no data, read status's reason:

- **Prometheus answered but holds no vLLM data:** no vLLM server ran in
  those windows, or its metrics are not scraped. Say so; there is no token
  to fix. The probe looks only at finished days (UTC days, up to the end
  of yesterday), so run it again after today's UTC day ends (the probe and
  status give the clock time), once a server has run.
- **Prometheus refused the token (HTTP 401/403):** the owner logs in again
  with `oc login` and runs the token script again from their own terminal
  (see logins, with its note on a read-only token).
- **Any other failure:** give the first error.

Then run the preview again, and `--confirm` only on the owner's new yes.

For a certificate error (`CERTIFICATE_VERIFY_FAILED`), or a pool's server
label that matches no vLLM series, follow `references/probe-problems.md`
in this skill's folder.

### files

Three small files: `recording.yaml` (the first day to record),
`repos.yaml` (where the code clones are) and `collect.yaml` (which env
values may be stored). The draft adds `shape.yaml` (default shape bands)
and `rules/watch-only.yaml` (four new checks on; tiers and busy only watch).

This step needs a finished day: a whole UTC day that Prometheus fully
holds. On a new cluster there is none yet, and status shows this step
`not yet`, with `until`. Part-days are refused on purpose. Say why in one
line: the rules learn each pool's normal levels from whole days, so a
part-day would skew them. When the time has passed, status says to run the
probe again first (the probe step is `next` again).

1. Say the start day: 14 finished days back by default, but never before
   the oldest day Prometheus fully holds. Ask if that is right. The owner
   may pick another count (`--days N`) or a day (`--start YYYY-MM-DD`).
   Say that the first snapshot reads every day from the start, so more days
   take longer.
2. Ask where the owner's local clones are: vLLM (name `vllm`) and the llm-d
   router (name `llm-d-router`), and any other repo they want. Each path
   must be the top folder of a git clone. A name Ascender does not know
   needs `--components NAME=A,B` (the draft says which). If the owner has
   no clone yet, they make one, or ask you to with the URL they give.
3. Ask if any env values may be stored. The default is none (every value
   withheld). Names that look like secrets are refused. Ask if the six
   checks should open findings from day one (the default), or only watch
   (`--checks-off`). Either way, after a week one inbox item asks again.
4. Draft:
   `ascender bootstrap files draft --workspace <folder> --by <you> --clone vllm=<path> --clone llm-d-router=<path>`
   Add `--days N` or `--start YYYY-MM-DD`, and `--env NAME` for each name
   the owner gave. The owner edits a file already there by hand. To move recording.yaml's start,
   preview `ascender recording set-start DAY`; on their yes add `--confirm --by <owner-name>`.
5. Explain each file from what it printed, and show the files. Ask the
   owner one clear yes or no question about them (`references/yes.md`).
6. `ascender bootstrap files approve --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`

### snapshot

The first stored days. It reads Prometheus for every day from the start.
It runs kubectl's read-only calls only for the newest finished day, and
only when cluster.yaml has a `kubernetes:` block.

1. Preview, and send nothing: `ascender snapshot --workspace <folder>`.
   Tell the owner the counts the preview itself prints (days, requests,
   and any kubectl calls).
2. With the owner's yes: `ascender snapshot --workspace <folder> --confirm`
3. It can take minutes per day. Let it finish: give it a long time limit,
   or run it in the background if your host can, and wait. Don't start a
   second one. If it stops part way (status says when a day is started
   but not complete), run the preview again: it asks only for what is
   still missing. Then `--confirm` only on the owner's new yes.

### pools

Check that the pools the EPPs report match cluster.yaml. Offline, from the
stored replies:
`ascender rules pools --workspace <folder> --day YYYY-MM-DD`, with the day
status names.

- **They match:** say so. Pools the EPPs report that are not in
  cluster.yaml are listed too; watching one is the owner's choice.
- **They differ** (a pool missing, or its traffic goes through another
  EPP): explain the difference, and ask the owner what changed and why.
  Then draft the change, with the edit that fits (such as `--set-epp`):
  `ascender cluster change draft --workspace <folder> --why "<the owner's reason>" --by <you> --set-epp NAME=POOL:ROLE`
  It prints the change and the go card's short code. cluster.yaml is not
  changed until the owner's go. With their go (`references/yes.md`):
  `ascender cluster change approve NAME --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`

### fit

For each pool in cluster.yaml, one at a time:

1. `ascender rules onboard --workspace <folder> --pool P`
   Offline. It writes `rules/drafts/onboard-<pool>-<day>/` with
   `fitted.yaml` and `report.md`.
2. Explain `report.md` in plain words: which rules are **on**, which are
   **off** (the metric is missing) and which are **blind** (the metric is
   there but can't be trusted), and why for each.
3. Show what changes, and the short code:
   `ascender rules adopt --workspace <folder> --pool P --draft rules/drafts/onboard-<pool>-<day>`
4. With the owner's yes for this pool:
   `ascender rules adopt approve --workspace <folder> --pool P --draft rules/drafts/onboard-<pool>-<day> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`

### baselines

A new pool has no baselines yet (what a typical day looks like). Until
its baselines file is there, no detector runs for the pool. So the first
file says "none yet" (`rules: {}`). This step needs only cluster.yaml, so
do it while later steps wait.

1. `ascender bootstrap baselines --workspace <folder>` shows each pool's
   file and one short code. It changes nothing. Tell the owner what the
   file says: none yet. The first come from the first stored day (or
   today's data so far); under 7 days they are early, used at once, and
   redrafted each day.
2. With the owner's yes:
   `ascender bootstrap baselines approve --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`

It never replaces a file that is there. If one is there and does not
load, it names it: that file is the owner's to fix by hand.

### goals

The goals are the owner's. Nothing here takes them from past data. This
step needs only cluster.yaml, so do it while later steps wait (on a new
cluster, while the files step waits for the first finished day).

1. `ascender objective questions --workspace <folder>` prints the 6
   questions, once per pool, with what Ascender already knows of the pool,
   and a starter goal set for each pool.
2. For each pool, ask the questions one at a time, in the owner's words.
   Never answer one for them. Offer no default the command does not give.
   Follow `references/goals-interview.md` for the priorities, the changes
   a finding may propose, and the starter goals.
3. After each pool, read its goals back in plain words, and ask if they are
   right. Each goal needs a `metric` that Ascender can measure: the top of
   `<repo>/ascender/goals.py` lists what a metric may say. If you can't tell which
   metric the owner means, ask them.
4. When every pool has its answers, write them to
   `<folder>/bootstrap/objective-answers.yaml`, in the objective.yaml shape
   (`pools: <id>: ...`; the top of `<repo>/ascender/objective.py` shows it). This
   file is only the answers; the command writes objective.yaml.
5. `ascender objective draft --workspace <folder> --answers <folder>/bootstrap/objective-answers.yaml`
   It fills in what the owner left out (the rest of the priorities, and
   `changes_allowed`) and says so. Then
   `ascender objective check --workspace <folder>`. If either finds a
   problem, ask the owner about it, fix the answers file, and run both
   again.
6. `ascender objective confirm --workspace <folder>` reads every pool's
   goals back, with a short code. Read them to the owner.
7. With the owner's yes:
   `ascender objective confirm approve --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`

`objective check` needs every pool's goals, and the short code covers the
whole file. So the owner confirms each pool's goals as you read them back
(step 3), and gives one yes at the end for all of them.

### cost

Each pool needs its own cost model, `cost-models/<pool>.yaml`, before it
is watched. For each pool:

1. `ascender rules cost-draft --workspace <folder> --pool P`
   Offline. It drafts the pool's cost model in
   `rules/drafts/onboard-<pool>-<day>/cost-model.yaml`, says what the
   stored data gives, and what the owner needs to supply.
2. Explain what it printed. The values are the owner's. The draft gives
   headroom's own settings at their standard values.
3. `ascender bootstrap cost --workspace <folder> --pool P` shows the file
   and each value still empty, with what headroom leaves out while it is
   (an empty price or prefill throughput: tokens only; the draft leaves
   both empty), changing nothing. Ask for each, one at a
   time; never give or guess one. Each may be left empty: headroom still
   runs. Say what is lost, as the preview gives it. A pinned value's date
   is its own `--set pinned_config.values.<name>.verified_on=<date>`.
4. Show the file again with their values: one `--set NAME=VALUE` for each
   value they gave, such as
   `ascender bootstrap cost --workspace <folder> --pool P --set cost.usd_per_gpu_hour=2.5`.
   Read the values back, and the short code.
5. With the owner's yes, the same command with the same `--set` values:
   `ascender bootstrap cost approve --workspace <folder> --pool P --set <NAME=VALUE> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`

It never replaces a file that is there: that one is the owner's to edit
by hand. Status notes the values a cost model still leaves empty.

## The end

When status says every step is done, tell the owner: setup is done, phases
A to E. Ascender sets up nothing more by itself. The next step is the first
tick: `<repo>/skills/ascender-tick/SKILL.md`. Say where the standing rule
stands (`ascender standing-rule show --workspace <folder>`), and status's BLIS line. Run
the setup report with `--write` (`references/setup-notes.md`). Phase F of
`<repo>/docs/starter/setup.html` (the schedule) is the owner's to read. Do not run the
tick, and do not set up a schedule.

## Reading the result

| Exit code | Meaning |
| --- | --- |
| 0 | done; read what it printed |
| 1 | `STOPPED: ...` says why, and nothing was written. Or a check found problems: `ascender objective check` lists each one on a `- ` line, and for `ascender bootstrap status` setup is not done yet |
| 2 | `REFUSED: ...` (unattended), no workspace given, or a wrong mix of options (`STOPPED: ...` says which, such as a yes with a part missing) |

## Rules

- Attended only. Never run this skill in a scheduled or unattended
  session.
- Every cluster read goes through `ascender` commands, each with a preview
  and the owner's yes before `--confirm`. Never run kubectl or oc.
- Never open, print or copy the token file.
- Never write the owner's files by hand: cluster.yaml, recording.yaml,
  repos.yaml, collect.yaml, `rules/fitted.yaml`, objective.yaml, the guard
  file, the baselines files, the cost models in `cost-models/`. Only
  through the commands above, on the owner's yes to the draft shown.
- Never answer an interview question for the owner. Offer a default only
  where the command gives one.
- Never run the full test suite unasked (about 28 minutes).
- Take a yes only from the owner, in this chat, about this draft, as
  `references/yes.md` says. `--quote` is their reply, word for word.
  `--who` is always the owner's own name, never yours.
- Never run the tick. Don't commit or push anything.
- Turn the standing rule on or off only with `ascender standing-rule set`,
  on the owner's yes with its code. Never the bare `on` or `off`.
