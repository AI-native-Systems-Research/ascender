# Getting started with Ascender

This guide gets you from zero to a daily run that works by itself. It
also explains what that run does, and which parts are yours.

The examples use made-up names: the cluster `my-cluster`, the workspace
`~/ascender-workspaces/my-cluster`, and this repo at `~/git/ascender`.
Use your own.

---

## 1. The idea in one minute

- **Every day, a scheduled agent session runs Ascender.** It reads the
  newest day of data from your cluster (read-only), and flags anything
  that looks off.
- **Flags become findings.** A finding is one problem to look into, such
  as "slow first replies on pool chat-a".
- **Ascender moves each finding on by itself.** It checks out the code,
  plans a test, runs it, writes the answer and decides where the fix
  belongs.
- **Each finding ends in one of two ways.** Either it becomes a work item
  ready to use (a hand-off for your operators, or an issue for llm-d), or
  the answer is "nothing to do".
- **You show up only when needed:** for something costly, for something
  only you can answer, to fix something on your machine that a step needs
  (a setup fix), or to file an issue. Ascender never asks you for data it
  has saved or code it can fetch: it reads them itself.
- **Ascender tells you when something waits on you.** You look at the
  map, in your browser or in chat.

Ascender never changes your cluster. It only reads.

---

## 2. Set up once

First, from your own terminal:

```
git clone https://github.com/AI-native-Systems-Research/ascender ~/git/ascender
cd ~/git/ascender
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/ascender skills link
```

`ascender skills link` links each skill from the clone into your agents'
skills folders (section 7). It shows the links and a short code, and
writes nothing until you type the code.

Then the easy way: start the `ascender-bootstrap` skill. In Claude Code,
type `/ascender-bootstrap`. In Codex, type `$ascender-bootstrap`. In any
other agent, ask it to "follow
`~/git/ascender/skills/ascender-bootstrap/SKILL.md`". It takes you through
setup steps 1 to 5 below, one at a time. It does what an agent may do, and
waits for you on the rest: the token, the logins, which pools, the goals,
the cost values, and each yes. It writes your files only on your yes to
the draft it showed you. You don't type a code: the agent passes it. You
can stop at any step; running it again picks up where you left off. It
stops before step 6.

**In a hurry: the fast path.** The skill's first question is whether you
want the interview above or a draft. The draft-and-approve fast path needs
two yeses instead of about ten: one covers every read-only read (listed
in full before you say it), one covers every file. Your pools' goals start
from the usual starting points (change any of them in plain words, then or
later), the cost values stay empty, and the rules run on today's data
before the skill ends. Anything you skip can still be answered part by
part afterwards. The interview path is always there beside it.

The full steps, with every command, are in the starter pages:
open `docs/starter/setup.html` in your browser. In short:

| # | Step | Who |
| --- | --- | --- |
| 1 | Install: clone the repo, then `python3 -m venv .venv` and `.venv/bin/pip install -e '.[test]'`. Then link the skills: `.venv/bin/ascender skills link` shows the links and a short code; you approve with the code (setup step `skills`) | you, or your agent; the links wait for your yes |
| 2 | Make a private workspace folder, then guard your agent: block writes to `inbox/answers/` and the risky commands (`ascender bootstrap guard`) | you pick the folder; your agent writes the guard, you approve |
| 3 | Write the workspace's `cluster.yaml` (Prometheus, Kubernetes, your pools) with the `ascender-cluster-setup` skill, then log in read-only | your agent drafts, you pick and approve; the logins are yours |
| 4 | First data: `ascender record probe --confirm`, the three small files (`ascender bootstrap files draft`, then `approve`), the first `ascender snapshot --confirm`, and `ascender rules pools` | your agent, after your yes |
| 5 | Fit the rules for each pool (`ascender rules onboard`, then `ascender rules adopt`). Write each pool's first baselines file, which says it has none yet (`ascender bootstrap baselines`). Set the goals for all the pools at once (`ascender objective questions`, one `draft` that writes `objective.yaml` as a draft, `check`, then one `ascender objective confirm` with its short code). Then each pool's cost model (`ascender rules cost-draft` drafts it; `ascender bootstrap cost` writes it with the values you give). A pool is watched (its detectors run) only when its fit, its baselines file and its cost model are all there | your agent drafts, you answer and approve |
| 6 | Run one daily run by hand: type `/ascender-tick` in Claude Code or `$ascender-tick` in Codex, or ask your agent to "follow `~/git/ascender/skills/ascender-tick/SKILL.md`" | your agent |
| 7 | Schedule it daily (section 3 below) | you |

If your pools are often scaled to 0 (they run only now and then), read
section 9 first: Ascender assumes each pool is always on.

**A fresh test cluster: you don't have to wait for a full day.** The daily
run records only finished UTC days. If you'd rather start now, the
bootstrap skill offers to use today's data so far. On your yes,
`ascender record so-far` reads the last 24 hours up to now and keeps them
apart from the days of record. Then the fit and the cost draft run on it
(`ascender rules onboard --pool P --so-far`, `ascender rules cost-draft
--pool P --so-far`). Once the pool has its three files, a second capture
lets the rules run, and `ascender rules baselines --pool P --so-far` drafts
rough baselines (counts scaled to a day). They are rough, and that's fine:

- A baseline from under 7 days (or from part of a day) is **early**. It is
  used at once. A finding from it says the baseline is early.
- Each daily run redrafts early baselines from the new day
  (`ascender rules baselines-refresh`). It puts them in use by itself if
  you turn on the standing rule's `baselines-refresh` step; otherwise it
  asks in your inbox. A baseline with 7 days is left alone after that.
- A fit made from today's data, or from under 7 days, is offered a refit
  in your inbox once full days are stored (`ascender rules early-refit`).

The guard comes before `cluster.yaml`, so it is in place before any
command writes into the workspace. Every step that writes one of your
files shows it first, with a short code, and writes only on your yes. In
chat you just say yes: the agent passes the code, so the yes fits only
that draft, and Ascender refuses it if the draft changed since. After each
yes Ascender says it can't tell whether your agent tool asked you before
the command ran. Today's data so far, the standing rule, inbox go cards
and launch gos still need the code in your reply.

Where does setup stand? Run
`ascender bootstrap status --workspace ~/ascender-workspaces/my-cluster`.
It reads only local files, sends nothing, and names the next step.

Always use `~/git/ascender/.venv/bin/ascender`, not another copy.

**Two choices that decide how much Ascender does alone:**

- **The standing rule.** It is off by default. While it's off, Ascender
  does the easy steps by itself but waits for you before each test plan,
  answer and verdict. While it's on, Ascender does those itself, and asks
  you only for what's costly or unclear. The setup skill asks you about it
  up front. If you want it on, your agent shows you what turns on and a
  short code (`ascender standing-rule set on`), once `cluster.yaml` is
  written, and turns it on only when you reply with that code. Or turn it
  on yourself, from your own terminal:

  ```
  ascender standing-rule on --who "Your Name"
  ```

  With no cost limit (below), every simulator run still asks you. If a
  pool is often scaled to 0, leave out the `cluster-change` step
  (`--without cluster-change`; section 9 says why).

- **The cost limit**, in `cluster.yaml`. It sets how big a simulator run
  may be before it needs your go:

  ```yaml
  guide:
    free_run_limit: {hours: 1, dollars: 5}
  ```

  There is no default. With no limit set, every simulator run asks you.

**The cheap loop's limits**, next to the cost limit, are optional. Before
a study asks you anything, it works its list of leads one cheap step at a
time (section 5). These limits say how far it may go:

```yaml
guide:
  free_run_limit: {hours: 1, dollars: 5}
  loop_limits: {steps: 8, captures: 3}
```

- `steps`: the most cheap steps in one study. `captures`: the most
  read-only captures for one finding.
- Leave `loop_limits` out and the defaults hold: 8 steps and 3 captures.
  A part you leave out takes its default.
- `steps: 0` turns the loop off: each study is done as before.
  `captures: 0` keeps the loop, with no captures in it.
- A value Ascender can't read also turns the loop off.
  `ascender standing-rule show` shows the limits in use, or why there is
  no loop.

### Check what a study can do: the preflight

Some study steps need something only your machine gives: the metrics key
in the session, `kubectl`, `git`. When one is missing, that is a **setup
fix**, not a question. The preflight finds these before a study needs
them:

```
~/git/ascender/.venv/bin/ascender preflight --workspace ~/ascender-workspaces/my-cluster
```

It says for each ability (`capture`, `log-read`, `code-fetch`) whether it
is ready, why not, and how to fix it. It checks that the key's env var
is set (`PROM_TOKEN`, or the name you give with `--token-env VAR`). Then
it sends Prometheus one small read-only query with the key. So a key that
ran out or has no access shows as not ready now, not when a study needs
it. The key is never shown or saved. It writes `preflight.json` in the
workspace. Add `--no-probe` to send nothing: no connect and no query, so
the key is not tried.

The study's capture reads the key from that env var, not from the
`token_file` the daily recording uses. So a daily recording that works
does not make `capture` ready. Set the env var from your token file when
the session starts, so the key is never copied into a file:

```bash
export PROM_TOKEN="$(cat ~/.prom_token)"   # use your token_file path
```

- **By hand:** run that line in your terminal, then start the agent from
  the same terminal.
- **The scheduled run:** Option C's `run.sh` (section 3) has that line.
  Remove its `#`. It reads the file again at each run.
  Options A and B have no place for this line, so for studies that need
  a capture, use Option C.
- **Don't** paste the key into `.claude/settings.json`, `.codex/config.toml`
  or any other settings file. Those are plain files, and a copied key
  goes stale when you refresh the token. Never paste the key in chat.
- A key in the session's env var can be seen by the agent in that
  session. That is why it must be a read-only key.
- After you refresh the token file, start a new session. A session that
  is already open keeps the old key.

It checks the session it runs in. The scheduled run has its own
settings, so the key and the tools must be where that run sees them too.
While a finding waits for a setup fix, the scheduled run runs the
preflight by itself.

When a study is blocked anyway, you get one `setup` item in your inbox:
what is blocked, how to fix it, and which findings wait. Fix it, then
answer it `fixed`, or leave it for the next scheduled run to check. The
findings go on by themselves. If the item says a step saw the problem
itself (a login that ran out, or a permission the test query did not
need), answer it `fixed`: the preflight can't check that, so the finding
waits for your answer.

### The simulator (optional): build BLIS

Simulator runs use one pinned release of BLIS, the simulator, built on
your machine. Setup does not need it. When you want simulator runs:

1. Pick a folder for it, and add it to the machine config
   (`~/.config/investigation/config.yaml`):

   ```yaml
   blis_apparatus_root: ~/blis-apparatus
   ```

2. Install Go (go.dev/dl), then run, with you there:

   ```
   ~/git/ascender/.venv/bin/ascender sim install
   ```

It clones the BLIS repo into that folder (or uses a clone you name with
`--from-clone`), builds the pinned commit the way the lock says, and
checks the result's version and sha256 (its fingerprint) against the
lock. Go downloads its own toolchain and BLIS's Go modules the first
time. If your platform (say `linux/amd64`) has no sha256 in the lock
yet, it keeps the build with a small install record next to it, and
prints the line to add to the lock in a pull request. Then it runs
`ascender sim facts`. It reaches the network and builds code, so a
scheduled run never runs it. The investigation doctor names it when the
binary is missing.

### Updates

The skills are links into the clone, so one pull updates the skills and
the CLI together. From your own terminal:

```
cd ~/git/ascender
git pull --ff-only
.venv/bin/ascender bootstrap status --workspace ~/ascender-workspaces/my-cluster
```

- If the pull added or removed a skill, status shows the `skills` step as
  next. Run `.venv/bin/ascender skills link` again.
- If `pyproject.toml` gained a package, run
  `.venv/bin/pip install -e '.[test]'` again.
- Scheduled runs keep naming the clone's full path ("follow
  `~/git/ascender/skills/ascender-tick/SKILL.md`"), so they need no change.

The daily run never pulls. The pull is yours: from your own terminal, or
in a session you watch, on your yes.

---

## 3. Schedule the daily run

Ascender has no clock of its own. Your agent's scheduler starts the run.

### What every schedule needs

1. **A fresh session once a day, on your own machine.** The run needs
   your local files and logins, so a cloud task won't work.
2. **Settings in the session's environment:**
   - `ASCENDER_UNATTENDED=1`. It tells Ascender that nobody is there, so
     it never records a choice that is yours.
   - `ASCENDER_WORKSPACE`, set to your workspace folder.
   - For a study's capture, also `PROM_TOKEN`, read from your token file
     at each run (Option C's `run.sh` shows how). Never put the key itself
     in a settings file.
3. **The prompt** (below).
4. **The guards** from setup step 2, in the scheduled runs' own folder
   too (below).

### The prompt (the same for every agent)

```
First run: echo "$ASCENDER_UNATTENDED"
If it does not print 1, stop and reply "Not set up as a scheduled run:
ASCENDER_UNATTENDED is not 1." Do nothing else.
Otherwise follow ~/git/ascender/skills/ascender-tick/SKILL.md, and report
in a few lines.
```

The first line is a safety check. If the setting is missing, the run
stops instead of running as if you were there.

### Make a separate folder for scheduled runs

Your own sessions must not get `ASCENDER_UNATTENDED=1`. So the scheduled
runs start in a folder of their own, and only that folder sets it:

```
mkdir -p ~/ascender-workspaces/my-cluster-daily
```

This folder holds only settings. Your data stays in the workspace.

Now pick one of the three options below.

---

### Option A: Claude Code (the desktop app)

**1. Add the settings for the folder.** Write
`~/ascender-workspaces/my-cluster-daily/.claude/settings.json`:

```json
{
  "env": {
    "ASCENDER_UNATTENDED": "1",
    "ASCENDER_WORKSPACE": "/Users/YOU/ascender-workspaces/my-cluster"
  },
  "permissions": {
    "additionalDirectories": [
      "~/ascender-workspaces/my-cluster",
      "~/git/ascender"
    ],
    "deny": [
      "Edit(~/ascender-workspaces/my-cluster/inbox/answers/**)",
      "Bash(*inbox/answers*)",
      "Edit(~/ascender-workspaces/my-cluster/guide/requests/**)",
      "Bash(*guide/requests*)",
      "Edit(~/ascender-workspaces/my-cluster/cluster.yaml)",
      "Bash(gh *)",
      "Bash(*ascender case file*)",
      "Bash(*capture_prom*)",
      "Bash(*reconcile*)",
      "Bash(*ascender ui*)",
      "Bash(*ascender standing-rule on*)",
      "Bash(*ascender standing-rule off*)",
      "Bash(*ascender standing-rule set*)",
      "Bash(*refresh-prom-token*)"
    ]
  }
}
```

The `deny` list is the guard list from `references/host-setup.md`, with
the workspace's full path, and two lines for scheduled runs only: the
`cluster.yaml` edit, and `ascender standing-rule set` (your agent may turn
the rule on or off for you, on your reply with its short code, but never
in a scheduled run). Once the standing rule is on, you may drop the
`capture_prom` line (`references/host-setup.md` says why).

**2. Make the task.** In the desktop app:

1. Open the **Code** tab, then **Scheduled** in the sidebar.
2. Click **New task**. If asked, choose **Set up manually**.
3. Name it, for example `ascender-daily`.
4. Paste the prompt above.
5. Under **Advanced settings**, turn on **Only on this computer**.
6. Set **Local folder** to `~/ascender-workspaces/my-cluster-daily`.
7. Set **Trigger** to **Daily**, at a time after midnight UTC (say 7:00).
8. Pick a permission mode. **Auto** works well if your app offers it.
9. Click **Create**, then **Run now** to test it.

**3. Test it.** The first test run may stop on a permission prompt.
Choose **Always allow** for the `ascender` commands it asks about. The
app saves those choices for this task. Then check that the report starts
with Ascender's top lines, not with "Not set up as a scheduled run".

**Good to know:**

- The task runs only while the desktop app is open and the computer is
  awake. If a run is missed, the app runs it once when it can.
- The Claude Code docs don't promise that a folder's `env` setting
  reaches scheduled tasks. The first line of the prompt checks it. If
  your test run says "Not set up", use Option C.
- Docs: <https://code.claude.com/docs/en/desktop-scheduled-tasks>

---

### Option B: Codex (Codex in the ChatGPT desktop app)

**1. Add the settings for the folder.** Write
`~/ascender-workspaces/my-cluster-daily/.codex/config.toml`:

```toml
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
network_access = true          # Prometheus and kubectl need the network
writable_roots = [
  "/Users/YOU/ascender-workspaces/my-cluster",
  "/Users/YOU/git/vllm",       # each clone in your repos.yaml:
  "/Users/YOU/git/llm-d",      # Ascender checks out code there
]

[shell_environment_policy]
set = { ASCENDER_UNATTENDED = "1", ASCENDER_WORKSPACE = "/Users/YOU/ascender-workspaces/my-cluster" }
```

Codex reads a folder's settings only once you trust the folder. Open the
folder in Codex once, and say yes when it asks.

Codex has no file block list like Claude's. Its sandbox keeps writes
inside the folders above. While `ASCENDER_UNATTENDED=1` is set, Ascender
itself refuses to file issues, start the page, or turn the standing rule
on or off. As a second guard, block the GitHub CLI and
`ascender standing-rule set` with Codex rules, in
`~/ascender-workspaces/my-cluster-daily/.codex/rules/default.rules`:

```
prefix_rule(pattern=["gh"], decision="forbidden")
prefix_rule(pattern=["ascender", "standing-rule", "set"], decision="forbidden")
```

**2. Make the task.** In the ChatGPT desktop app:

1. Open a chat in the folder `~/ascender-workspaces/my-cluster-daily`.
2. Type: "Every day at 7:00, start a new chat and do this:" followed by
   the prompt above. Codex drafts the scheduled task.
3. Find it under **Scheduled** in the sidebar. Check that it runs in the
   **local project**, not a new worktree.
4. Run it once by hand, and read the report.

**Good to know:**

- Keep the computer on and the app running when a run is due.
- Codex doesn't say whether scheduled tasks read a folder's
  `config.toml`. The prompt's first line checks the setting. If your test
  run says "Not set up", use Option C.
- Codex's screens change often. Docs:
  <https://learn.chatgpt.com/docs/automations>

---

### Option C: any agent, from your computer's own scheduler

This works with any agent that has a command-line mode. The setting is
always there, because your script sets it. On a Mac, launchd also runs a
missed job when the computer wakes up.

**1. Write the script.** Save it as
`~/ascender-workspaces/my-cluster-daily/run.sh`:

```bash
#!/bin/bash
# Ascender's daily run. The computer's scheduler starts this once a day.
export ASCENDER_UNATTENDED=1
export ASCENDER_WORKSPACE="$HOME/ascender-workspaces/my-cluster"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
# For a study's capture: the metrics key, read from your token file at
# each run (see "the preflight" in section 2). Remove the # to use it.
# export PROM_TOKEN="$(cat ~/.prom_token)"
cd "$HOME/ascender-workspaces/my-cluster-daily" || exit 1

PROMPT='First run: echo "$ASCENDER_UNATTENDED". If it does not print 1, stop and reply "Not set up as a scheduled run". Otherwise follow ~/git/ascender/skills/ascender-tick/SKILL.md, and report in a few lines.'

# Claude Code (reads .claude/settings.json in this folder):
claude -p "$PROMPT" --permission-mode auto > last-run.txt 2>&1

# Codex instead (reads .codex/config.toml in this folder):
# codex exec --sandbox workspace-write --skip-git-repo-check -o last-run.txt "$PROMPT"
```

Keep the folder's settings file from Option A or B: it holds the guards.
If your Claude plan has no auto mode, use `--permission-mode dontAsk`
and list the commands it may run under `permissions.allow`.

**2. Schedule it.**

On a Mac, save this as `~/Library/LaunchAgents/ascender.daily.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>ascender.daily</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string>
    <string>/Users/YOU/ascender-workspaces/my-cluster-daily/run.sh</string>
  </array>
  <key>StartCalendarInterval</key><dict>
    <key>Hour</key><integer>7</integer>
    <key>Minute</key><integer>0</integer>
  </dict>
</dict></plist>
```

Then run `launchctl load ~/Library/LaunchAgents/ascender.daily.plist`.

On Linux, add one line with `crontab -e`:

```
0 7 * * * /bin/bash $HOME/ascender-workspaces/my-cluster-daily/run.sh
```

**3. Test it** by running `bash run.sh` once, then read `last-run.txt`.

---

### Check that the schedule works

After the first scheduled run:

- The report (or `last-run.txt`) starts with lines like
  "No decision waits on you" or "1 decision waits on you: ...".
- `ascender map --top` shows today's date as the latest data.
- `ascender approvals` lists nothing you didn't expect.

### Optional: a weekly sweep

The sweep looks for problems your rules don't catch. Schedule it weekly
in the same way, with this prompt (one pool per run):

```
First run: echo "$ASCENDER_UNATTENDED". If it does not print 1, stop.
Otherwise follow ~/git/ascender/skills/ascender-sweep/SKILL.md for pool chat-a.
```

---

## 4. What happens in each scheduled run

```
  read the newest day ──► flag what's off ──► group flags into findings
                                                      │
        ┌─────────────────────────────────────────────┘
        ▼
  move each finding on, step by step, until it stops
        │
        ▼
  write Ascender's notes ──► show what waits on you ──► tell you
```

In more detail:

1. **The tick.** Ascender saves the newest day of data, checks each
   pool's goals, and runs its detectors. What they see becomes flags.
2. **Grouping.** Flags about the same problem join one finding. A new
   problem starts a new finding. When it's not clear, Ascender asks you.
3. **First, your answers.** Ascender acts on the answers you gave since
   the last run, starts any test you approved, and checks on tests that
   are running.
4. **Moving on.** For each finding, Ascender does the next step, then the
   next, until the finding stops (see the table below). Findings you asked
   for on the page go first.
5. **Notes.** For each finding that moved, Ascender writes a short note:
   what it means, how sure we are, and what it recommends.
6. **Telling you.** The run ends with what waits on you. If you set a
   notify command, it runs once for each new decision.

**Where a finding stops:**

| Stop | What it means | What you do |
| --- | --- | --- |
| go | A costly step waits: a simulator run over your cost limit, a Spotlights search of the code, or a test on your own test cluster (rung 3) | Say yes or no |
| question | Something only you know, or a choice Ascender can't make from the data. In a study, a question comes only after Ascender checked every lead it could | Answer it |
| setup fix | A step needs something on your machine or in its access: a key, a tool, a login. It waits as "stuck", with one `setup` item in your inbox | Fix it, then answer `fixed`. The finding goes on by itself |
| running | A test is running | Nothing. The next run checks on it |
| busy | Another simulator run is going. Only one runs at a time | Nothing. It goes next |
| session | The next step needs you there (often because the standing rule is off) | Open the guide in chat, or turn the rule on |
| end | The finding is done | See its work item |

**The run never:** gives your go for you, starts a costly test without
your go, files on GitHub, changes your cluster, or turns the standing
rule on or off.

---

## 5. How a finding moves forward

Every finding follows the same path. The map shows where each one is.

```
✓ Seen  ✓ Grouped  ✓ Code checked out  ✓ Test plan  → Test run  · Answer  · Verdict  · Work item
```

| Step | What happens | Needs you when |
| --- | --- | --- |
| Seen | The flag showed up, maybe several days in a row | never |
| Grouped | Flags about one problem are joined | it's unclear which finding a flag fits |
| Code checked out | Ascender gets the code your pool runs | it can't find the commit |
| Test plan | First, three checks on the saved data (the floor): when it started, which servers, what changed. Then Ascender picks a way to test (read the code, look at the data, or run a simulator) and writes its list of leads: the places to look, best first | standing rule off: you approve it |
| Test run | The test runs. For a plan with no simulator, that is the cheap loop: one lead at a time, on saved data, code and (if allowed) a read-only capture, until a lead is ruled in or the loop stops | a simulator run over your cost limit, a Spotlights search, a rung 3 test, or a setup fix |
| Answer | Ascender writes up what the test showed | standing rule off: you approve it. Also when the result is "can't tell" |
| Verdict | Where the fix belongs: settings, code, or nothing | standing rule off: in a session with you |
| Work item | A hand-off for operators, or an issue for llm-d, drafted and ready | never. Filing on GitHub comes after, with your go |

A finding that needs no simulator (just reading code or data) can go from
plan to work item in one run, with no stop at all, while the standing
rule is on.

**When the cheap loop stops** with no lead ruled in, the study leaves by
one exit, and the code checks each one first:

- Ascender asks you a fact, but only once every lead is closed and the
  question is about a lead only a person can check.
- A Spotlights search of the code, when the cause looks like it is in the
  code. It always waits for your go.
- A simulator run, when one setting is the suspect and the simulator can
  model it. A new round starts, with the same leads.
- When the simulator can't model it: a rung 3 test on your own test
  cluster, or the answer names the idea as untested, for your operators.
  When BLIS proves the setting has no effect, the lead is ruled out with
  that proof.

You can steer the leads: write `pin lead N` or `veto lead N` in the note
of an answer, and the finding's page shows the list and why each lead
moved. `docs/reference.md` ("How a finding is studied") has the details.

You can always step in from the map: say a test is not worth it, change
the plan, reject a work item, or reopen a finding.

---

## 6. Your part

### How you hear that something waits

- The first lines of each run's report.
- The top of the daily view, `views/<day>.md` in your workspace.
- Your own notify command, if you set one in `cluster.yaml`, for example
  `guide: {notify_command: ["notify-send", "Ascender"]}` for a desktop
  notice. Ascender ships none.
- The guide skill opens with "N decisions wait on you".

### Where you look

- **In your browser:** run this in your own terminal (not through an
  agent):

  ```
  ~/git/ascender/.venv/bin/ascender ui --workspace ~/ascender-workspaces/my-cluster
  ```

  It is one window: folders on the left, cards in the middle, the
  finding you opened on the right. The "Needs you" folder holds only what
  needs you; "In progress", "Hand-offs", "Done" and "All" hold the rest.
  The list stays beside the finding you opened. A go is one click, then
  Confirm. The "Routine approvals" group takes one button, "Approve all"
  (untick any first), then one Confirm; each is recorded as your own
  answer. The Configuration view (the gear button) shows what Ascender
  reads, and drafts a change to it. The helper bot (the round button,
  and "Ask about this finding") is a read-only chat with your own agent,
  once you set its command (docs/reference.md, "The helper bot").
- **In chat:** ask your agent "walk me through my findings" (the
  `ascender-guide` skill). A go in chat needs your reply with the item's
  short code.
- **In a terminal:** `ascender map`, or `ascender map --case ID` for one
  finding. A finding's short ID (`F-33`) works wherever its long ID does.

### What only you do

- Say yes or no to a costly test.
- Answer a question only you can.
- Fix a setup problem a `setup` item names (a key, a tool, a login), then
  answer it `fixed`.
- File an issue on GitHub, in a session with you there.
- Hand a work item to your operators.
- Decide on the standing rule, and set the cost limit, the simulator's
  tolerance (`guide.sim_tolerance`; until you set it, you judge each
  check of a pool twin) and the notify command. Your agent may switch
  the rule on or off for you, but only on your reply with its short code
  (`ascender standing-rule set`), and never in a scheduled run.
- Give your go on a change to `cluster.yaml`. An agent may draft one
  (`ascender cluster change draft`), and a `declare`, `retire` or `fix`
  answer on a pool-change item drafts one; it waits as a go card with a
  short code, and changes nothing until you give your go. Or edit the
  file by hand, as before. A server or pool card whose question is gone
  on a later day closes by itself, and says why; you need not answer it.
- Approve new facts from the sweep, and rules shared with other clusters.
- Move the BLIS pin to a new release, then run `ascender sim recheck` and
  read how the new binary fits your kept pool twins. No simulator run
  uses the new binary until you say yes with the recheck's short code
  (`ascender sim recheck --approve CODE --who NAME --quote "yes CODE"`).

---

## 7. The skills: who calls what

A skill is a set of instructions your agent follows. The skills live in
the clone, in `~/git/ascender/skills/`. `ascender skills link` (section 2)
puts a link to each one in your agents' skills folders. A link (a
"symlink") is a small file that points at a folder somewhere else, so a
`git pull` in the clone updates every skill at once. Nothing is copied.

Where the links go:

- `~/.agents/skills/`, always (made if it is missing). Codex, Gemini CLI,
  GitHub Copilot and OpenCode read skills from there.
- `~/.claude/skills/`, only when `~/.claude` is there (Claude Code is in
  use). It is made if it is missing.
- Another agent's folder, if you name it with
  `ascender skills link --dir <folder>` and say yes. Ascender remembers it
  in `~/.config/ascender/skill-links.json`.

`ascender skills link` writes nothing until you say yes. At your own
terminal, it asks you to type its short code. In an agent session, the
agent shows you the plan and, on your yes, runs
`ascender skills link approve --digest CODE --who NAME --quote "..."` with
the code and your reply, word for word. A skill folder that is already there as a real
folder (an old copy) is moved aside to `~/.local/state/ascender/stale-skills/`,
never deleted. If the npx installer put that copy there, it is left as it
is, and the plan says to run `npx skills remove <name> -g` first.
`ascender skills unlink` removes the links again.

How you call a skill, once it is linked:

- **Claude Code:** type `/<name>`, such as `/ascender-guide`.
- **Codex:** type `$<name>`, such as `$ascender-guide`, or pick it from
  `/skills`.
- **Any agent**, linked or not: say "follow
  `~/git/ascender/skills/<name>/SKILL.md`". Scheduled runs do this, so
  they work with or without the links.

If a new link does not show in Claude Code, type `/reload-skills`. In
Codex, restart it. Plain requests in the "Say" column also work, when your
agent knows the skills.

| Skill | What it does | The scheduled run | You call it when | Say |
| --- | --- | --- | --- | --- |
| `ascender-bootstrap` | First-time setup, phases A to E: install, the skill links, the workspace, the guard, `cluster.yaml`, first data, each pool's fit, baselines file, goals and cost model. It runs `ascender bootstrap status` and does every step that can be done now, then says what waits and until when | never (it stops when `ASCENDER_UNATTENDED` is set) | you set up Ascender, or want to know where setup stands | "set up Ascender", "where does setup stand?" |
| `ascender-cluster-setup` | Drafts `cluster.yaml` from the cluster (read-only), with your picks and your yes. The bootstrap skill follows it | never | you set up a workspace, or want a fresh draft of `cluster.yaml` | "set up cluster.yaml" |
| `ascender-tick` | The daily run: tick, grouping, moving every finding on | runs it every day | you want a run now | "run the tick" |
| `ascender-sweep` | Looks for problems your rules miss, one pool at a time | weekly, if you schedule it | you want a sweep now | "run the sweep for pool chat-a" |
| `ascender-guide` | Walks you through what waits on you, top 3 first | no (unattended it only shows the top lines) | you want to catch up | "walk me through my findings", "what's waiting on me" |
| `ascender-inbox` | Goes through the inbox one item at a time | no | you want the plain inbox list | "go through my inbox" |
| `ascender-case` | Works on one finding, step after step | the tick follows its steps | you want one finding moved on now, or to file an issue you approved | "work finding my-cluster-20261124-slow-first-token now", "file the issue for it" |
| `investigation` | Studies one question, with evidence someone can check | used inside each finding's test | you have a one-off question | "investigate whether ..." |
| `ascender-record-daily` | Only the daily data snapshot | no (the tick takes the snapshot itself) | you want to catch up on missed days | "run the daily recording" |
| `llm-d-rule-pack`, `llm-d-peer-group`, `llm-d-headroom` | Each detector's own report on one pool | no (the tick runs the detectors itself) | you want one detector's report | "run the rule pack on pool chat-a" |

**In short:** set up with `ascender-bootstrap`. Schedule `ascender-tick`
(and `ascender-sweep`, if you want). Call `ascender-guide` when something
waits. The rest is there when you want to do a step yourself.

---

## 8. Commands you'll use

| Command | What it does |
| --- | --- |
| `ascender map` | Every finding, its path, and what waits on you. Changes nothing |
| `ascender map --top` | Just the top lines |
| `ascender map --costs` | What past simulator runs took, to help you pick a cost limit |
| `ascender ui` | The page in your browser |
| `ascender inbox` | What waits on you, as a list |
| `ascender standing-rule show` | Whether the rule is on, and what it covers |
| `ascender standing-rule set on` | Shows what turns on, and a short code. Your agent turns the rule on only on your reply with that code (`set off` turns it off). Your own terminal: `on --who` or `off --who` |
| `ascender approvals` | Every go and approval, and who gave it |
| `ascender move-on` | Each finding's next step, and whether a run may do it |
| `ascender sim install` | Builds the pinned BLIS binary on this machine and checks it against the lock. Needs Go and the network; you run it, never a scheduled run |
| `ascender preflight` | What a study can do on this machine: capture, log read, code fetch. Says what to fix. Tries the key with one small read-only query; never shows or saves it |
| `ascender case leads ID` | One finding's leads list. Changes nothing |
| `ascender cluster change list` | Each drafted change to `cluster.yaml`, and where it stands |
| `ascender pool routers --pool P` | A pool's routers hour by hour on the newest stored day, and whether they serve together. Changes nothing |
| `ascender bootstrap status` | Each setup step: done, next, waiting on you, ready, or not yet (and what it waits on, until when). Each pool's state too: a pool that joined after setup is listed as onboarding and does not undo "done". Reads local files only |
| `ascender bootstrap report` | What setup did, from the workspace's records: what needs you, what was not the normal path, what is still in force, what is set up, and what to watch. It names each of your files edited by hand since Ascender last wrote it. Reads local files only; `--write` saves it to `bootstrap/setup-report.md` |
| `ascender skills link` | Shows the links from your agents' skills folders into the clone, and a short code. Writes only on your yes |

Use them from `~/git/ascender/.venv/bin/`. Add `--workspace PATH`, or set
`ASCENDER_WORKSPACE` in your own shell.

More: [architecture.md](architecture.md) (how the parts fit together),
[reference.md](reference.md) (how each part works, in detail),
`references/host-setup.md` (the guards in detail), `docs/starter/` (the
illustrated pages).

---

## 9. A limit today: Ascender assumes each pool is always on

Ascender was built on a cluster where every pool runs all day, every day.
Much of it still assumes that. If your pools are often scaled to 0 (for
example, they run only during benchmarks), expect wrong flags on the
days they are off, and blind spots on the days they run.

The root of most of it: each day's metrics are read at one moment, the
end of the day (23:59:59 UTC). A pool that ran from 10:00 to 14:00 and was
off at midnight looks, for most checks, like it never ran.

What you may see on a day a pool is off:

- **The pool is taken out of `cluster.yaml`.** After 3 days in a row with
  no server, the change check says the pool is gone. With the standing
  rule on and its `cluster-change` step on, Ascender removes the pool by
  itself. A quiet weekend is enough.
- **A question in your inbox every idle day:** "the traffic check stopped
  this pool's EPP rules", because no EPP carried traffic.
- **"Metric not collected" flags** from the vLLM and GPU rules, which can
  open findings.
- **"Metric gone" or "metric appeared" changes, and "vLLM image gone"**,
  when the pool is off at midnight one day and on the next. These draft a
  refit and can pause open findings as maybe out of date.

On days a pool does run:

- The ready-servers check can go crit if the pool scaled down before
  midnight.
- Goals are judged even on a day with only a handful of requests.
- Rule fitting and baselines see the midnight value, not the benchmark.
  A pool that runs 2 days a week takes about a month to get 7 days of
  baselines (until then they are early).
- Headroom and cost count a pod as running for 24 hours, so savings for a
  pool that runs 3 hours a day are overstated about 8 times.

Also, `ascender cluster discover draft` writes `expected_servers: 0` when
it runs while the pools are at 0. Set the real counts with `ascender
cluster change` once you know them.

Fixed already: the retention probe (`ascender record probe`) asks about
whole windows, so a pool that ran for an hour still counts as held data.

**What to do for now** if your pools are often off: keep the standing
rule off. Or turn it on with `--only` for each step you want, and leave
out `cluster-change`, so no pool is removed by itself. Expect the
questions and flags above on idle days. Answer the traffic question with
"wait", and close the flags as "nothing to do".
