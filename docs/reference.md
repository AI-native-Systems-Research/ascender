# Ascender reference

How each part of Ascender works, in detail. Paths are from the root of
the checkout.

New here? Read [getting-started.md](getting-started.md) first, and see
[architecture.md](architecture.md) for how the parts fit together.

## What you do

1. **The daily tick flags things.** Once a day it reads each pool (read
   only) and flags what looks off: a rule that warns, an odd server,
   wasted capacity, a missed goal.
2. **Ascender groups the flags into findings** (one suspected cause each)
   and **moves each finding on by itself**. The scheduled run
   (`ascender move-on`) checks out the code, plans a test, runs it, writes
   the answer, gives the verdict and drafts the work item.
3. **You show up only for a go, a question or a setup fix.** A go is your
   yes to something costly, such as a long simulator run. A question is
   one only you can answer, such as a fact Ascender can't find. A setup
   fix is something to fix on your machine, such as a missing key. Ascender
   does every free read itself first: it never asks you for data it has
   saved or code it can fetch (see "How a finding is studied").
4. **Each finding ends** as a drafted work item (a hand-off for operators,
   or an issue for llm-d) or as "nothing to do".

Where you see it:

- **`ascender map`** in a terminal.
- **The page** (`ascender ui`) in your browser.
- **Chat**: ask your agent to follow the `ascender-guide` skill and say
  "walk me through my findings" or "what's waiting on me".

All three show the same map, built by one command.

### Words

| Word | What it means |
| --- | --- |
| flag | one thing the daily tick saw that is worth a look |
| finding | one suspected cause, built from one or more flags |
| in progress | a finding Ascender is still working on; it may need nothing from you |
| done | a finding that ended, and how: a work item, "nothing to do", "can't tell" |
| waiting on you | an inbox item that needs your answer or your go |

The files and the JSON keep their old names, so nothing that reads them
breaks: a finding lives in `cases/<id>/case.json` and has a `case_id`,
flags are in `signals/`. The commands keep their names too:
`ascender cases`, `ascender case show ID`, `--case ID`.

Each finding also has a short ID, like `F-33`. It is given once, when the
finding opens, in the order findings open, and never used again. Findings
from before short IDs get theirs at the next tick; until then the page and
the map show the long ID. Any command that takes a finding's ID takes the
short ID too (`ascender case show F-33`, `ascender map --case F-33`; `f-33`
works as well). The long ID stays the real key in the files.

A finding's title is its plain name, then what was first measured, from
saved data: "Slow evenings: e2e-p95 72.00 s at first, goal < 30 s". That
part is the goal's value on the finding's first day; with no goal, the
first flag's own number; with neither, the pool and the first day. It
never changes, so it says "at first". The newest value is on the
finding's page.

## The map (`ascender map`)

`ascender map` reads the files and writes nothing. Its top part says what
waits on you now:

```
Now (latest data: 2026-11-25):
  1 decision waits on you: run a test for "Slow first replies on chat-a".
  4 findings in progress: 1 waits on you, 1 running a test (since 10:02),
    2 moving on by themselves.
  2 findings have an answer: 1 work item ready, 1 nothing to do.
  Latest flags: 5 were repeats of findings already done, 2 only for
  watching. Nothing new there.
```

Then each finding, with its path to an answer: seen, grouped, code
checked out, test plan, test run, answer, verdict, work item. Each step
says who did it, and what waits on you, if anything. Findings that need
you come first (a go, then a question), then the rest, then the done ones,
newest first.

- `ascender map --top`: the top part only.
- `ascender map --case ID`: one finding, with the full card of any go it
  waits on.
- `ascender map --json`: the same, as data (the skill and the page use it).
- `ascender map --costs`: the cost record (see "The cost limit").

## The page (`ascender ui`)

One window on your own machine, in your browser.

```
$ ascender ui
Ascender UI for workspace ~/ascender-workspaces/<cluster>
Open: http://127.0.0.1:53817/?t=...
Ctrl-C to stop.
```

It is laid out like a mail program: the folders on the left, the cards
of one folder in the middle, and the reading pane on the right. On a
narrow screen the folders go on top and the pane opens in place of the
list. The window uses IBM's Carbon design, in a light or a dark theme
(the moon button, top right).

- **The folders.** Each shows how many cards it holds.
  - **"Needs you"**: only what waits on you, in groups: Fix on this
    machine; Costs money, or can't be undone; Only you know this; A
    finding could go either way; How daily checks work; Routine
    approvals; Steps that need a chat. An empty group is not shown, and
    there is no grand total. The facts with no finding wait together as
    one card. A test plan that is not routine (it changed, you sent one
    back, or its finding can't take a plan go now) is asked on its own
    under "A finding could go either way". A paused finding, or one on
    your test cluster, that waits on you with no item asking it is
    under "Steps that need a chat".
  - **"In progress"**: the findings Ascender moves on by itself:
    running, moving on, waiting for data, stuck, parked.
  - **"Hand-offs"**: the hand-offs ready to ship (see below).
  - **"Done"**: the findings that ended (each says how), then
    "Handled": every answered and handled item, newest first.
  - **"All"**: every finding, in one group per state, and the items on
    no finding.
- **A card** shows its kind (Go, Question, Setup, Hand-off, Config
  change, Routine, Needs a chat), how far over its goal the finding is
  (a miss of 5× or more is red), the title, what it asks, the short ID,
  the pool and its age. A card you have not opened yet is in bold (kept
  in this browser only). Above the list: "New question", a search box
  (it matches a title, a short ID such as `F-33`, an ID or a pool) and
  the pool to show. ↑ and ↓ move along the list; Enter opens the card.
- **Titles**: when the notes give a "Short title:", the cards and the
  pane show it in place of the full title (the full title stays under
  it in the pane). Every title ends with what was first measured ("... at
  first"), and the short ID (`F-33`) shows next to the long ID.
- **The reading pane.** A card with a finding opens that finding; an
  item with no finding opens on its own. The pane shows, in order: the
  title, with the finding's state and its go buttons; the full ID with a
  Copy button; the **Summary** (what happened, why, what to do, how sure,
  what it affects; a line Ascender has not written says so); the
  **Evidence receipts** (the notes, the leads, the plan, the answer, the
  write-up: each opens the file, read only, Markdown laid out); the
  **Investigation checklist** (the leads: open, ruled out or found);
  the **Recommended resolution** (the go card or the verdict and its
  work item); and **Your next step**, with the question's form and the
  finding's buttons. The rest is in folds: the evidence charts, what was
  ruled out, what is not known, what was found, Ascender's notes, worth,
  the path to an answer and the events. At the foot is **"Ask about this
  finding"** (see the helper bot, below).
- **Hand-offs**: one list, grouped by pool. The pool with the worst
  finding comes first, and inside a pool the worst comes first. The
  order uses saved data only: how far over its goal a finding is, then
  goal priority, then days seen, then the newest day, then the finding
  ID. A hand-off you passed on says "Passed on". Tick the hand-offs that
  shipped and press "Mark as shipped". Give the day and your name: the
  check step lists each finding and its `ascender inbox answer` command,
  then one Confirm records each one as a single answer would (`source:
  ui`; the follow-up is due about a week later). If an item changed since
  you opened the list, is no longer an open hand-off, or its finding is
  done, nothing is recorded. If one fails part way, the window says
  which were recorded and which were not. There is no undo.
- **Routine approvals** (in Needs you): the yeses that need no thought of
  yours. A test plan Ascender drafted and saved, unchanged and not sent
  back, is routine because approving it starts nothing (the standing rule
  has no checks of its own for a plan). A paused finding Ascender says can
  go on as it was, and a finding's own decision fact, are routine only
  when every check the standing rule would make passes. Every card is
  ticked, with what Ascender suggests. Untick any you want to answer on
  its own, give your name, and press "Approve all": the check step lists
  each item and its `ascender inbox answer` command, then one Confirm
  records each one on its own, as your own answer (`source: ui`). A
  plan's go uses that plan's own short code. If an item changed, its
  suggestion changed, or it is no longer routine, nothing is recorded and
  the window says which and why. If one fails part way, the window says
  which were recorded and which were not. None is approved under the
  standing rule, and with the rule off nothing is approved by itself.
- **The evidence charts**: each flag from the SLO check, the traffic
  shape alert or the tier check has a small, faint line of what the check
  judged, window by window, like a receipt: the share over target per
  hour against the allowed share (dashed), the traffic numbers across the
  day and the 7 days before against their normal (dotted) and band, and
  each tier's slowdown against its calm level, with busy times shaded
  behind (the day's busy periods from `verdict/busy.json`; on a day
  checked before it existed, the tier check's busy moments). A window
  that could not be judged is a break in the line, never a zero; hover it
  for its numbers. A stall shows a faint strip of requests running and
  tokens made. `ascender evidence --day D --pool P [--check
  slo|shape|tiers] [--json]` prints the same lines as a table (read
  only). The detail stays in `ascender goals --day D`, `ascender shape
  check --day D`, `ascender tiers check --day D`, `ascender stalls show
  --day D` and `ascender routers show`.
- **Configuration** (the gear button, top right) has one tab each:
  - **Cluster**: what Ascender reads from (`cluster.yaml`: Prometheus,
    Kubernetes, the pools, the EPPs), and any file it could not read.
  - **Pools: goals and rules**: each pool's goals, with their target,
    value and result on the newest day and the line of what the check
    judged, window by window; how many of its rules are on, off or blind;
    and each rule, with its state and what it found, pool by pool.
  - **Rule fits**: each pool's rules in `rules/fitted.yaml`: on or off,
    and their alert levels.
  - **Baselines**: each pool's baselines (how many Ascender learned, how
    old, how many early).
  - **Hand-edited files**: the files that have no command after the
    first write, read only: `rules/watch-only.yaml`, `objective.yaml`,
    each `cost-models/<pool>.yaml`, `tiers.yaml`, `shape.yaml`,
    `stalls.yaml`, `routers.yaml`, `windows.yaml` (`busy:`),
    `recording.yaml`, `repos.yaml`, `collect.yaml` and
    `supplied-versions.yaml`. For each setting, pool by pool: its value
    now, and whether the file sets it or it is the default. Each file is
    read by the loader the next run uses, so the page and the run agree. A
    file that can't be read is named with the loader's reason, and the
    rest still shows. Edit these files by hand; the next run reads them.
  - **Standing rule and limits**: what `ascender standing-rule show`
    says. Is the rule on, who turned it on, when, and the event. Each
    step of the list, marked covered, not covered, or "needs turning on
    again" (a step added to the list after you turned it on). What always
    asks you. The cost limit and the loop limits. You can turn the rule
    on (every step, or the ones you tick) or off: one click, then Confirm
    with your name, recorded with `source: ui`. You can also draft new
    limits: that is a `cluster.yaml` change, and your go on its card in
    Needs you puts it in.
  - **Helper bot**: the helper's command and folder (see below).
  - **Environment**: which environment variables are set. Values are not
    shown; the token file shows as its path only.

  Each part names the command that changes it, and its Edit button calls
  that same command (the window writes no config file itself):
  - `cluster.yaml`: change a pool (server label, router mode,
    InferencePools, or retire it), add a pool, add or change an EPP,
    change where Ascender reads from (the Prometheus URL and CA bundle,
    the Kubernetes context and server), the notify command, or the helper
    bot's command. Each is an `ascender
    cluster change draft` with `source: ui`; nothing changes until your
    go on its `cluster-change` card in Needs you, which says what it
    widens.
  - A rule's fit for one pool: off, on, or new alert levels. It is the
    same draft as `ascender rules change draft --pool P --rule R --off
    --why TEXT --by NAME`, with `source: ui`, tried on every stored day;
    its `rule-change` card shows what it would have done on them, and
    your approve there puts it in.
  - A pool's drafted baselines: `ascender rules baselines-adopt --pool P`.
    The check step shows what would change and its short code; Confirm is
    your yes (one click, no code to type), with `source: ui`.
  - Each needs your name, and each is refused in an unattended session.
- **A go is one click, then Confirm.** No code to type: only you can open
  the window (your machine, its secret link). The go is used once and
  recorded with `source: ui`. Before you confirm, the window shows the
  go's card: the finding, what it's worth, the plan, the cost, and what
  Ascender recommends (from its notes, when it wrote one). It also shows
  the command that does the same from a terminal, with a Copy button.
  The first time, it asks your name; it is kept in this browser only.
- **"Not worth it"** ends the finding as "nothing to do", with your
  reason. It is not offered while a test runs.
- **"Change the plan"** takes a note. Ascender redrafts the plan on the
  next scheduled run.
- **"Do this now"** queues the finding's next step for the next scheduled
  run (in `guide/requests/`). It grants nothing: it only puts that finding
  first.
- A question has a short form: pick a choice, add a value or a note if it
  asks for one.
- You can still close, reopen, merge or split a finding, or ask a new
  question ("New question"). Each choice shows the command that does the
  same, then waits for Confirm, and its events say `source: ui`.

### The helper bot

A read-only chat with your own agent, in the window. It has two ways in:
the round button at the bottom right (a general chat, such as "What is
the standing rule?"), and "Ask about this finding" at the foot of the
pane, with two or three quick questions drawn from the finding's open
leads and its next step. Each finding has its own thread; the button's
panel shows the same thread when that finding is open.

- **Set it up** in Configuration, Helper bot, or with `ascender cluster
  change draft --why TEXT --by NAME --set-helper-command '["claude", "-p",
  "--permission-mode", "dontAsk"]'` (or `["codex", "exec", "--sandbox",
  "read-only"]`), with `--set-helper-folder PATH` for its folder.
  `--clear-helper-command` takes both out.
  These write `guide.helper_command` and `guide.helper_folder` in
  `cluster.yaml`, only on your go on the `cluster-change` card. The
  standing rule never applies them. The command is a list, checked as the
  notify command is: no shell, no wrapper, never `kubectl`, `gh` or
  `ascender` as the program. The folder is where the agent runs, with
  that folder's own guards: the scheduled run's folder can be used again.
- **How it runs**: once per question, with the question, the open card's
  map entry and the conversation so far as its last argument. It follows
  `skills/ascender-helper/SKILL.md`. It runs with `ASCENDER_UNATTENDED=1`,
  so every command that records your choice refuses: the helper can
  explain, and only the buttons in the pane act. One reply runs at a
  time; a reply is stopped after 3 minutes, or when you press Stop.
- The conversation is kept only in the running window's memory. It is
  never written to disk, and it is gone when you stop `ascender ui`.
- With no command set, the helper says how to set one.

How it runs:

- It finds the workspace the same way every other command does
  (`--workspace`, then `$ASCENDER_WORKSPACE`, then the current folder if
  it holds a `cluster.yaml`). `--port N` picks the port; `--no-open` does
  not open the browser.
- Every view reads the files again. The window checks every few seconds
  whether a file changed, and redraws when one did. While you type in a
  form or a Confirm is open, it shows a line instead, so nothing you typed
  is lost. If a finding or an item changed since you opened it, Confirm
  records nothing and the window shows the new version.
- It listens on 127.0.0.1 only. Each start makes a new secret token, shown
  once in the link; a request without it is refused. Every choice also
  sends the token in a header, and its Host and Origin must name this
  window, so another web page cannot send one. The window's own files
  are a fixed list, served with a strict content policy (scripts, styles
  and fonts from the window itself only); nothing is loaded from the
  internet. It refuses to start in an unattended session, and the host
  block list names it. The window never writes in `inbox/answers/`.

## In chat: the `ascender-guide` skill

Start the skill (in Claude Code, type `/ascender-guide`; in Codex,
`$ascender-guide`; in any agent, ask it to follow
`~/git/ascender/skills/ascender-guide/SKILL.md`) and say "walk me through
my findings" or "what's waiting on me". The agent:

1. opens with "N decisions wait on you" and the map's top part;
2. takes each finding that needs you, top 3 first: it explains what was
   found and what it means, gives Ascender's recommendation and why, and
   records your answer;
3. if you ask, does a finding's next steps now, instead of waiting for
   the scheduled run;
4. ends with what changed and what still waits.

**In chat, a go still needs the item's short code** in your reply. The
agent writes text too, so the code is what proves the "yes" came from
you. The agent passes your exact words with `--quote` and your name with
`--who`. It never makes up either:

```
ascender inbox answer ITEM --choice go --who NAME --seen DIGEST --quote "go 0123456789ab"
```

A go on a `cluster-change` card is the one exception (issue #418): you
say yes in your own words, and the agent passes the card's short code
itself with `--digest`. Ascender checks it against the card, so the go
still fits only that draft:

```
ascender inbox answer ITEM --choice go --digest 0123456789ab --who NAME --seen DIGEST --quote "yes, change it"
```

Any other answer in chat passes your words with `--quote` too. It needs
no code, and the `inbox-answered` event keeps your words.

`--seen` ties the answer to the version of the card you saw.
`ascender inbox show ITEM --json` gives the card's `digest`, and the agent
passes it back. If the card changed since then, the answer is refused and
nothing is done: the agent shows the card again and asks again.

A card is acted on once, even when two answers to it come at the same
time (chat and the page, or two `ascender inbox apply` runs). Checking
the card, acting on it and marking it handled happen under one lock on
the `inbox/` folder. The second answer waits, then finds the card handled
and is refused.

The `ascender-inbox` and `ascender-case` skills are the steps the guide
follows. You can still use them by themselves.

## Telling you

Nothing here depends on an operating system. When a decision waits on
you, you see it in:

- the first lines of the tick's output;
- the top of the daily view (`views/<day>.md`);
- the map's top part (`ascender map --top`);
- the start of your next agent session: the `ascender-guide` and
  `ascender-case` skills open with "N decisions wait on you".

You can also have Ascender run **a command of your choice**. In
`cluster.yaml`:

```yaml
guide:
  notify_command: ["notify-send", "Ascender"]
```

The scheduled run ends with `ascender move-on notify`. When a decision
starts waiting, it runs your command once, with one short line as its last
argument: "2 decisions wait on you: <titles>". The line holds finding
titles only, never numbers from the cluster.

- It is a list of words (the program, then its arguments), run with no
  shell, no input, in the workspace folder, and stopped after 30 seconds.
- A shell, `kubectl`, the GitHub CLI or `ascender` itself is refused as
  the program, and so is a program that runs another one from its
  arguments (such as `env` or `nohup`), or a later part naming a shell,
  `kubectl` or the GitHub CLI.
- Each run is recorded in `guide/notified.jsonl`, so the same decision is
  never told twice, even when the command failed.
- Nothing runs when `notify_command` is not set. Ascender ships none.
  Nothing leaves your machine unless your command sends it.
- Set it by hand, or with your go on a draft: `ascender cluster change
  draft --why TEXT --by NAME --set-notify-command '["notify-send",
  "Ascender"]'` (or `--clear-notify-command`), or the Configuration view's Edit form.
  A draft checks the command the same way, so it never writes one that is
  then refused. The standing rule never puts a new command in.
- `ascender move-on notify --dry-run` says what would run, and runs
  nothing.

## The standing rule

With the standing rule on, Ascender approves these steps by itself, so a
finding does not stop for you at each one:

- its own test plan (a plan launches nothing);
- the draft answer, so it becomes the final answer;
- a read-only telemetry capture for a study;
- a simulator run under the cost limit;
- the decision fact drafted at each verdict (it only restates the
  verdict);
- a rule drafted by the sweep, once its replay ran on every stored day
  with none left out;
- putting the cluster changes the daily check detects into `cluster.yaml`,
  when it can tell the edit (`cluster-change`);
- putting redrafted early baselines in use (`baselines-refresh`): only
  while a pool's baselines are early, keeping every entry you edited.

A step added to the list later is not covered until you turn the rule on
again. It is off by default. With it off, every go is exactly as before: each
plan, draft answer and launch waits for you.

Turn it on once, in a session with you there (it is refused in an
unattended session). Do it yourself, from your own terminal:

```
ascender standing-rule on --who NAME
ascender standing-rule off --who NAME
ascender standing-rule show
```

Or let your agent do it (the setup skill asks you up front). The agent
never runs the bare `on` or `off`; the guard blocks them. It runs `set`,
which shows what turns on, what always asks, the cost limit and any pool
at 0 servers, with a short code, and writes nothing. Then, on your reply
holding that code:

```
ascender standing-rule set on --workspace W
ascender standing-rule set on --workspace W --write --digest CODE --who NAME --by agent --quote "yes CODE"
```

`--without STEP` leaves a step out (`--without cluster-change` if a pool
is often scaled to 0); `--only STEP` turns on just that step. `set off`
turns it off the same way. A change to the rule since the preview makes
the code stale. The event is the one `on` or `off` writes, and also keeps
your reply, its code and the agent's name. `set` is refused in a
scheduled session, and the scheduled sessions' folder blocks it too.

`on` writes an event with your name and the date. Every approval under
the rule is recorded with source `standing-rule` and names that event;
`ascender approvals` lists them beside your own gos. Each is used once.
`ascender standing-rule show` says whether it is on, since when, the list
and your cost limit. The page's "Standing rule and limits" tab shows the same, and
turns the rule on or off with `source: ui`.

### Why this asks you

When the rule could have done a step by itself but one of its checks said
no, the card says so in a "Why this asks you" block: the step, each check
with **yes**, **no** or **not known** (checks after the first no are "not
checked"), and one line on what the failed check means here. It is on the
inbox item, on the page's card and in the guide. Cards made before this
block existed keep their one line.

With the rule off, or not on for the step, a paused finding's card (when
Ascender recommends keep going) and a finding's decision fact still say
which check would fail even with the rule on. When every check passes, the
card is as before. One example (made-up names):

> Why this asks you. The standing rule is off (it was never turned on).
> Even with the rule on for this step, Ascender would go on with a paused
> finding by itself (step `stale-keep-going`) only when all of these hold:
> 1. Ascender looked and recommends keep going: yes 2. Every change touched
> it only by its part of the cluster, and none named a setting or version
> it depends on: yes 3. Every one of its warning signs still shows on the
> newest day: no: one is not showing on pool oak. Check 3 failed, so it
> would ask you even with the rule on.

Each step, with one example (made-up names):

- **`stale-keep-going`** (going on with a paused finding): three checks.
  > Your standing rule lets Ascender go on with a paused finding by itself
  > (step `stale-keep-going`, turned on by Avery on 2026-11-20) only when
  > all of these hold: 1. Ascender looked and recommends keep going: yes
  > 2. Every change touched it only by its part of the cluster, and none
  > named a setting or version it depends on: yes 3. Every one of its
  > warning signs still shows on the newest day: no: half are not showing.
  > Check 3 failed, so it asks you. Here, those signs are missing because
  > their rule was turned off for pools oak, pine on 2026-11-19, not
  > because anything was fixed.

  A flag whose rule is turned off for its pool in `rules/fitted.yaml` now
  says so ("its rule epp-thing is turned off for pool oak since
  2026-11-19"), not "the change may have fixed it". It still counts as
  not seen; whether it should count at all is your call, not decided.
- **`launch`** (a simulator run): five checks: a simulator run; no other
  run approved under the rule for this finding; a cost limit set; the
  plan gives an estimate; the estimate is under the limit.
  > ... 5. The estimate is under the limit, with a figure for every part
  > the limit sets: no: 3 hours is over the limit of 1. Check 5 failed, so
  > it asks you. This run may cost more than you let Ascender spend by
  > itself.
- **`decision-fact`**: four checks: the fact names its finding; it is that
  finding's decision fact; the verdict is there; the fact names the
  verdict as it is now.
  > ... 4. The fact's source names that verdict as it is now: no: it does
  > not name sha256 0a1b2c3d4e5f... Check 4 failed, so it asks you. The
  > verdict changed since the fact was drafted, or the fact was drafted
  > from something else.
- **`sweep-rule`**: three checks, all asked: the draft names a pool; a day
  is stored; every pool's replay of this draft is complete on every stored
  day.
  > ... 3. For every pool, a complete replay of this very draft ran on
  > every stored day: no: pool oak: no replay of this draft. Check 3
  > failed, so it asks you. Ascender can't tell how the rule would have
  > acted on every stored day.
- **`plan`, `draft`, `capture`, `cluster-change`, `baselines-refresh`**:
  no checks of their own, so one line when the rule does not cover the
  step yet:
  > Why this asks you. The standing rule was turned on (event ev-...)
  > before approving its own test plan was on its list; turn it on again
  > to agree to it.
- **Steps the rule never covers** (a rung 3 hand-off, filing an issue,
  ending a paused finding as resolved or starting it again): one line.
  > Why this asks you. The standing rule never covers filing an issue on
  > GitHub; it always asks you.

## The cost limit

A simulator run (BLIS) under the limit starts with no go. The limit
is yours, in `cluster.yaml`:

```yaml
guide:
  free_run_limit: {hours: 1, dollars: 5}
```

- There is no default. With no limit set, every simulator run asks you.
- The check uses the plan's own cost estimate. A plan with no estimate
  asks. A run over either part asks.
- A second run for the same finding asks: the plan's estimate is for one
  run.
- One simulator run at a time still holds.

Every finished simulator run adds one line to `guide/run-costs.jsonl`: the
finding, the kind of run, the plan's estimate, and what it really took.
`ascender map --costs` shows them: how many runs, the typical time and
cost, and how far estimates were off. With a limit to try, it also says
what that limit would have let through:

```
ascender map --costs --limit-hours H --limit-dollars D
```

It never sets a limit. Only you do, in `cluster.yaml`: by hand, or with your
go through `ascender cluster change`:

```
ascender cluster change draft --why TEXT --by NAME --set-cost-limit hours=H,dollars=D
ascender cluster change draft --why TEXT --by NAME --clear-cost-limit
ascender cluster change draft --why TEXT --by NAME --set-loop-limits steps=N,captures=N
```

A cost limit you give replaces the whole limit (give one part or both).
The page's "Standing rule and limits" tab drafts the same change.

## The cheap loop's limits

Next to the cost limit, `cluster.yaml` holds the limits of the cheap loop
(see "The cheap loop", below):

```yaml
guide:
  loop_limits: {steps: 8, captures: 3}
```

- `steps` is the most cheap steps in one study. `captures` is the most
  read-only captures for one finding, over all its studies.
- Leave `loop_limits` out and the defaults hold: 8 steps and 3 captures.
  Leave one part out and that part takes its default.
- `steps: 0` means no loop: each study is done as before the loop was
  built. `captures: 0` means the loop makes no capture.
- A value that is not a whole number of 0 or more, or a key other than
  `steps` and `captures`, means no loop. `ascender standing-rule show`
  says why, on its "Cheap loop limits" line.
- A plan may set lower limits for its own round. The loop uses the
  smaller of the two.

The loop approves nothing new, so it has no step of its own on the
standing rule. A free read needs no go, and a capture still needs
`capture` on the rule.

## What still needs you

Whatever the standing rule says, these still wait for you:

- a simulator run over the cost limit, with no estimate, or with no limit
  set (and any launch that is not a simulator run);
- a sim2real hand-off (rung 3): it needs your test cluster and your
  people, and someone present;
- filing an issue on GitHub ("File it"): it is public and can't be taken
  back, so it needs your go and someone present;
- a fact the sweep drafts, or one drafted by hand (the facts with no
  finding wait as one card; each is approved or rejected on its own);
- promoting a rule to the shared library;
- a change to `cluster.yaml` that Ascender can't tell how to make, or one
  drafted by hand (owner, 2026-12-02: "the agent should be able to change
  cluster.yaml with my permission"). The changes the daily check detects
  (a new pool or router, a new active EPP, a pool with no servers 3 days
  in a row) are put in by `ascender cluster pick-up` while the standing
  rule's `cluster-change` step is on (owner, 2026-12-03), with a dated copy
  of the old file; they never wait on you. A pool in a namespace no pool
  is in always waits on you, also under the rule: watching it widens the
  daily reads (A6, A7). Its card names the new reads and says that days
  before your yes are not recorded for the pool. With servers and traffic
  there, the InferencePool's card is the one that asks; the servers card
  is closed, naming it. `ascender cluster pick-up` refuses any draft that
  adds such a namespace, also one made with `--file`, and an answer a
  scheduled run reads waits for a session with you. A pool is not retired while its
  namespace has servers in no endpoint list, or servers it could not
  place. One it can't tell (servers two
  pools claim, say) stays in the inbox: your `declare`, `retire` or `fix`
  there, on the page or in chat, makes the edit at once. An agent drafts
  any other change with `ascender cluster change draft`: a proposed file
  beside yours, a plain diff, what it widens (a new namespace means new
  daily reads, A6) and a go card with a short code; it changes only with
  your go on that card. Besides the pool and EPP edits, it takes
  `--set-prometheus-url URL`, `--set-kube-context NAME` and
  `--set-kube-server URL` (the `kubernetes:` block needs both), and
  `--set-notify-command` / `--clear-notify-command`, and the helper bot's
  `--set-helper-command`, `--set-helper-folder` / `--clear-helper-command`,
  and `--set-min-pause S` and `--set-max-parallel N`. These widen what
  Ascender reads or runs, so only your go puts them in, never the standing
  rule. `--set-min-pause S` writes `prometheus.min_pause_s`: the shortest
  pause between Prometheus requests you allow, from 0 up to the default of
  0.5 s. Every command that reads Prometheus sends its requests with that
  pause between them, and its preview says so. A `--pause` below
  0.5 s is refused unless this setting allows it. `--set-max-parallel N`
  writes `prometheus.max_parallel_requests`: the most requests open at
  once, from 1 to 4. Missing means 1, one at a time. 4 is a hard limit in
  the code (`HARD_MAX_PARALLEL` in `ascender/recorder/pace.py`); no setting,
  flag or environment variable goes above it, and any other value stops a
  command before it sends anything. Only the raw data export's chunks are
  sent in parallel (`record export`, `record daily`, `snapshot`, the
  back-fills, the left-out fetch and `so-far`); the question lists, the
  series counts and every other read still go one at a time, and each
  series count is in before its chunks start. The pause still holds between
  one start and the next. After a slow reply, a token turned down or too
  many errors, no new request starts; the ones still open are waited for
  and saved. The previews say how many go at once. With no `--name`, a second change of the same kind on the same day
  gets the next free name (`<name>-2`). A go is refused once
  `cluster.yaml` changed since the draft (another go, or a hand edit):
  the card then says it is out of date, names the change that moved the
  file, and asks you to draft the same edits again. The page's Configuration view drafts every one. You may still edit the file by hand; the next run
  reads it. A pool with several routers (prefill and decode, each with its
  own InferencePool) lists them all: `inference_pool: [a, b]`. A pool whose
  routers share one InferencePool's traffic on purpose says
  `epp_mode: active-active` (the other modes: `one`, the default, and
  `failover`, which the traffic check reads like `one`; the router check
  judges each of its takeovers). In such a pool every router with
  traffic is measured, a split is not a rollout, nothing is marked mixed
  and nothing is demoted; `ascender pool confirm-epp --pool P --epp E
  --since DAY --who NAME` there keeps the other routers active and
  refuses `--old-role`. In every mode the
  traffic check measures each EPP of the pool with traffic, not only the
  main one (`primary_epp` names the main one). The mode is set by
  `--set-epp-mode POOL=MODE` on `ascender cluster change draft`, by the
  setup draft (two routers with ready pods behind one router service),
  or by an `epps-together` item: the routers served together 3 stored
  days in a row (`ascender pool routers --pool P [--day D]` prints the
  hour-by-hour shares and why). A router that joins such a pool is added;
  one with no traffic 3 stored days in a row is retired. On a split day,
  pick-up changes nothing: it watches;
- a result that says "can't tell": Ascender asks you what would answer it,
  and whether to try again, once every lead it could check is closed (see
  "The exits");
- a fact only you know, such as the commit a pool runs when Ascender
  can't find it;
- a setup fix: a step Ascender can't do until something on your machine
  or in its access changes, such as the metrics key missing from the
  session (see "Three kinds of ask"). There is nothing to decide: you fix
  it, and the finding goes on by itself;
- a Spotlights search of the code: its plan and its run always wait for
  your go (the standing rule never covers it);
- a grouping Ascender can't decide;
- a finding paused by a change: you choose whether to close it, start
  again from the newest data, or go on. Ascender re-checks it on the newest
  data and writes its best guess in its notes, but the choice is still
  yours: no step of the rule makes it yet;
- with the standing rule off, every step the rule would cover, and the
  hand-score of each answer. With the rule off, a step a scheduled session
  may not do (a study, a draft answer, a verdict) needs a session with you:
  the map says so ("needs a session with you").

You can undo what Ascender did by itself, from the map (the page's
buttons, or the command each one names in chat): reject a decision fact
it approved under the rule, reject a work item it drafted (until it is
filed), or reopen a finding that ended. Sending back an answer Ascender
made final is not built: a final answer is never overwritten, so reopen
the finding instead. A sweep rule it approved can't be taken back from the
map yet either.

Ascender never changes the cluster.

## The detectors

The three detectors are Python packages that share `detectors/core`:

- `detectors.rule_pack`: a fixed set of read-only Prometheus rules.
- `detectors.peer_group`: each vLLM server against its peers.
- `detectors.headroom`: wasted capacity, in tokens, GPU-hours and dollars.

`ascender detect` runs each of them once per pool. To run one by hand, from
the root of the checkout: `.venv/bin/python -m detectors.<tool> <command> ...`.

## Starting a detector from an agent's shell

An agent starts a detector the same way a person does: from a plain shell,
at the root of the checkout, with the clone's own Python,
`.venv/bin/python`. It already has what the tools need, so there is
nothing to install. Each detector's skill (`skills/llm-d-*/SKILL.md`)
runs the same command.

```
cd <checkout root>
export PROM_URL=https://<your Prometheus or Thanos querier>
export PROM_TOKEN_FILE=<path to a read-only token file>
.venv/bin/python -m detectors.rule_pack run --cluster <workspace>/cluster.yaml --pool <pool id>
```

Don't use another Python, such as the system `python3`. If it has the
`kubernetes` package, the detectors refuse to start.

The same goes for `detectors.peer_group` and `detectors.headroom`. To run
from a recorded day with no network and no token, add
`--from-snapshot <workspace>/snapshots/<day>`.

- No wrapper, no `PYTHONPATH` and no install of this repo are needed. Start
  from the checkout root, so Python finds this checkout's `detectors/`.
  A tool started by file path refuses and says to use `python -m`.
- The settings an agent host keeps for itself (model API keys and base
  URLs, session settings) do not stop a detector (decision A4).
- A detector still refuses (exit 3) when the shell holds a write-capable
  cluster credential (`KUBE_TOKEN`, `KUBECONFIG_WRITE`, `OC_TOKEN_ADMIN`,
  even empty), a setting that points at a model endpoint (such as
  `MODEL_ENDPOINT` or `INFERENCE_URL`), or a Kubernetes client library.
  The message names what it found. Never unset a credential to get past it.
  The snapshot recorder (`ascender record`, the daily snapshot) and the
  investigation's capture tool refuse on the same names, even empty (not
  the library check).

`tests/test_agent_shell.py` starts each detector this way, from
`bash --norc -c`, in a shell that holds an agent host's settings.

## Snapshots and the daily run

`ascender snapshot` is the daily run. Without `--confirm` it only prints
what it would do. With it, in order:

1. It records every day due (the same Prometheus requests as
   `ascender record daily`, no more).
2. For the newest finished day, when it is less than a day old, it reads
   the cluster's config, a few capped log tails and the image versions with
   `kubectl`: only `get` and `logs`, only on a fixed list of resource
   types, only in declared pools' namespaces, never Secrets. That needs a
   `kubernetes: {context, server}` block in `cluster.yaml`; without one,
   kubectl is never run.
3. It runs every detector from each new day's saved replies into the real
   state, oldest first. That run is the verdict of record. Its outputs and
   the state after it are kept in the snapshot.
4. It writes `snapshot.json` (every part, every file's fingerprint, a token
   scan) and `not_collected.json` (every missing part, and why).

**Progress lines.** A long run says how it is going on stderr, so you can
tell a working run from a stuck one. `ascender snapshot --confirm`,
`ascender tick --confirm` and the read of today's data so far print lines
that start with `progress:`, such as
`progress: day 2 of 5, recording 2026-11-14, 30 of 100 requests, about 8 min left`.
One comes before each step that may be slow (a day's questions, its raw
data, the kubectl reads, each verdict run, each check of the tick), and at
least one every 30 seconds while the run is on. The count grows as the run
goes: the raw data export knows its requests only once it has the series
counts, so the time left is for the requests planned so far. With too
little to go on, the line says the time left is not known. The lines hold
no token, URL or query. A preview prints none.

**A tool that asked nothing.** When a tool has nothing to ask for a pool
(every rule off for it, or a provisional pool headroom skips), it says why,
and the day's list keeps that in `asked_nothing.json`. The day's verdict
names each such pool and tool, with the reason, and so does the top of
`ascender map` for the latest day. That pool's day is not a quiet one for
that tool: the tool did not look.

**Moving the recording start.** `ascender recording set-start DAY` moves
`start` in `recording.yaml` and keeps the verdict chain in step. Without
`--confirm` it only says which days become due or stop being due, and what
happens to the chain. With `--confirm --by NAME` it keeps the old file as
`recording.yaml.bak-<day>`, changes only `start`, and adds an event to
`events.jsonl`. If the chain would wait on a day before the new start that
is not complete (the daily run never records it), the chain starts again:
its verdicts, the ledger, `seed.json` and every pool's state move to
`set-aside/verdicts-<day>/` (never deleted; the seeds stay), and the next
`ascender snapshot` runs verdicts from the new start. Moving the start
later over complete days only moves the start. Moving it earlier records
the new early days, but the chain does not judge them unless you add
`--restart`; then the verdicts run again offline from the stored days, and
the next tick runs those days again. A chain that waits on a day before
the start is named by `ascender snapshot` and `ascender bootstrap status`,
with this command. It is refused in an unattended session.

**Summed exports.** The EPP's per-request histograms (time to first
token, request time, time per output token, prompt, answer and cached
tokens) carry `fairness_id`, one value per caller, which makes them about
8 times the rest of the recording. They are saved summed over that one
label (`sum without (fairness_id)`), every other label kept, pod included,
so counter resets stay clean and no caller's ID is stored. vLLM's queue
time per request (`vllm:request_queue_time_seconds`) rides along, asked
as it is (it has no per-caller label). From the day
`summed_from` in `recording.yaml` names, the daily run asks them and a day
is complete only with them; days before it stay as they were.
`ascender record backfill-summed --from D --to D` adds them to those days
(`--counts-only` first, so the preview is exact; then `--confirm`). The
list is in `ascender/recorder/summed.py`.

**Flow-control exports.** Where an EPP has flow control on, the daily run
also asks the flow-control metrics (queue time and size summed over
`fairness_id`; request outcomes, detector saturation and capacity use as
they are), from the day `flow_control_from` in `recording.yaml` names.
Each day's `flow-control.json` says which namespaces were asked, and why.
`ascender record backfill-summed --group flow-control --from D --to D`
adds them to earlier days, with the same preview, `--counts-only` and
`--confirm` steps; above 20,000 series on a day it stops to ask you.

**Per-pod traffic.** From the day `pod_traffic_from` in `recording.yaml`
names, the daily run asks the traffic question by router pod, not by app
label (the "pods" form, router facts Step 0). A day keeps the text it was
asked with, so moving or removing the key never makes a stored day due
again. Without the key, nothing changes. Each pods day gets a frozen
`snapshots/<day>/traffic-carry.json` (schema `traffic-carry/1`): the
history the traffic check needs from the last stored day. It is written
once and never rewritten. A carry file that cannot be read, or is not a
`traffic-carry/1` document, is skipped: the check goes on without it and
says so. When a pool's router is gone and
a new InferencePool cannot be placed (rule d), the pool runs on it
provisionally: that pool-day's flags are watch-only, and the day raises
one item, a possible new pool. See "The pods form" in
`detectors/core/README.md`.

**Endpoint lists.** From the day `endpoint_lists_from` in
`recording.yaml` names, the daily run also asks each EPP's endpoint list:
the servers it routes to, per InferencePool. It is one question over every
namespace, like the other extra questions:
`group by (namespace, pod, app_kubernetes_io_name, name,
model_server_endpoint) (last_over_time(llm_d_epp_per_endpoint_queue_size[1d]))`.
In a workspace that has a `recording.yaml` already, adding the key is your
step (`ascender bootstrap files draft --by NAME` puts it in a new one). A day before
the key never asks it. A stored day on or after it becomes due again, and
the daily run asks it this question: a new read on a past day (A6). So set
the key to the next day to be recorded. Without the key, nothing changes. The daily check
(`ascender detect`, and the daily view) then says, for each EPP, whether its
endpoint names look like pod names, pod names with a rank suffix (data
parallel), IP addresses, or something else, or that the EPP gave no
endpoint list. This is how you check, on your own cluster, that the names
map to pods. A day recorded without the question says "not recorded this
day", never "no endpoint list"; a live run says "not read in a live run".

**Pool members from the endpoint lists (issue 177 step 2).** On a pods day
that asks the endpoint-list question and has its answer saved before the
day's list is built, the day's carry says so
(`scope_by_endpoints`), and the traffic check takes each pool's servers
from the lists: pod to InferencePool (its EPPs' lists) to pool. Only names
that are pod names, or pod names with a rank suffix (the suffix is
dropped), are used. A pool gets its servers from the lists only when every
InferencePool it holds that day has a usable list; else it is scoped by its
server label as before, and the daily check says why ("by label: ...").
When the endpoint-list question failed before the list was built, the whole
day stays by label, even if a later retry gets the answer. A pool that lost
its router and runs on an unplaced InferencePool takes that one's list
only when it is the only such InferencePool and the pool its only
candidate; else the pool stays by label ("cannot tell which unplaced
InferencePool is the pool's").
A pool whose EPP rules stopped is scoped by label too. With the lists, the
vLLM selector is `namespace="ns", pod=~"p1|p2"` and the GPU selector
`exported_namespace="ns", exported_pod=~"p1|p2"` in every namespace (the
names are escaped for PromQL), so a pool in a namespace with several pools
has both. The server label is then a hint, not a gate: the servers check
counts the listed servers, and a pod in the lists of two pools is "in two
pools". A server the lists name is never reported as "in no pool" by its
label, and a namespace where every pool and InferencePool with traffic has
a list reports no label rows. Days before the switch, legacy days, live runs and so-far captures
stay label-based. The daily recorder's list, the snapshot record, the rule
pack, the peer group and headroom all read the same lists.

**Provisional pools (issue 177 step 2).** On such a day, an InferencePool
that carries traffic, that no pool holds and the traffic check cannot
place (rule d with no candidate pool, or waiting its one day for a pool
that may take it over, and no single name match), in a
namespace that has a declared pool, and that has a usable endpoint list, is
watched from that day as a provisional pool. Its id is the InferencePool's
name (or `<namespace>-<name>` when that is taken). It is never written to
`cluster.yaml`: naming it, or merging it into a pool, stays your
`cluster.yaml` change. The carry keeps it (`provisional_pools`), so it
keeps its name while it is quiet. The rule pack and the peer group run on it
with generic rules (every rule fitted as onboarding fits it with no data
checked) and early baselines from its own stored verdicts (at most 7
days); headroom does not (no cost model). This runs from a temporary
folder under `runs/detect/<kind>/_provisional/<day>/`; the workspace's own
`cluster.yaml`, `rules/fitted.yaml` and `baselines/` are not changed. Its
outputs and state are kept with the day's verdict like a pool's
(`verdict/<pool>/`, `state-after/<pool>/`; the ledger line keeps them under
`provisional_outcomes`); on a day it is quiet its state is still copied
to `state-after/<pool>/`, so a later rerun starts from it. `snapshot.json`
lists it under
`provisional_pools`. Nothing it finds opens a finding yet. An InferencePool
with traffic in a namespace with no declared pool is not watched: the daily
check says "Not watched" and why (watching a new namespace needs your go,
A6 and A7).

The same section gives the share of requests not fully judged: of the
requests the EPPs counted that day (summed per router; a request that two
routers both count, such as prefill and decode, is counted twice), the
share whose pool was not fully judged. A request counts as judged only when
its pool's checks ran (not onboarding, not left out of the day's list,
every detector gave an output) with its vLLM, GPU and router selectors
(`$VLLM_SELECTOR`, `$DCGM_SELECTOR`, `$EPP_SELECTOR`) available, worked
out as the recorder scopes the pool (`pool_scope` from cluster.yaml and the day's traffic
check). On a day without the endpoint lists there are no server names, so a
pool in a namespace with several pools counts its GPU selector as
unavailable; on a day scoped by the lists it has both, so the number drops.
A pool whose router the traffic check could not tell apart counts its
router selector as unavailable (the rule pack stops its EPP rules), on any
day. Requests to an InferencePool in no pool are not judged either. A
provisional pool counts as judged when its checks ran with every selector,
and its share is shown on its own line ("Watched as provisional pools, not
set up yet"). Each reason has its own line, and a pool that
runs provisionally (rule d) has a line of its own. Missing data is never
0: when a traffic input was not read, a router has no request count, or
only some pools or detectors ran, the line says it cannot be worked out.
The number is watch only: it opens no finding and adds no problem.

**Fewer questions (issue 177 step 3).** On a day scoped by the endpoint
lists, a server is in a pool when an EPP's list names it, so Ascender no
longer asks about it:

- A server in an endpoint list gets no "in no pool" card, also when the
  list's InferencePool is not in a pool yet (that InferencePool has its
  own card, or is watched as a provisional pool).
- A server in no endpoint list, in a namespace where every EPP gave a
  usable list, gets no inbox card. The daily view names it in a footnote
  ("in no endpoint list we saw"), and its GPU-hours are counted as
  unrouted waste for the whole cluster, not as any pool's. They come from
  the day's stored GPU series; no new Prometheus question is asked. When
  the day has no stored vLLM series, the footnote says the pods are not
  known.
- When an EPP in that namespace gave no usable list (also one no
  traffic row names), its servers cannot be placed: the footnote says so
  and names the EPP ("not placed: EPP X gave no endpoint list"), and they
  are not counted as strays or waste.
- `ascender cluster pick-up` does not retire a pool as empty in a
  namespace that has such servers.
- A new InferencePool that is watched as a provisional pool, or that the
  one pool that lost its router runs on (when no other new InferencePool
  names that pool), gets no card. One that matches several pools gets a
  card that names them. A provisional pool whose list names a server
  another pool's list names too gets its card, so the owner can add it
  to that pool.
- Servers in two pools' endpoint lists are one card ("servers in two
  pools") per namespace and exact set of pools, not one per pod. It says
  how many servers they share, names a few of them and counts the rest.
  A pod also in a third pool's list is on the card for the three pools,
  not on the first one. The daily view has one "To confirm" line for the
  set. The card offers only `wait` and `say`, and neither edits anything.
  `wait` means Ascender stops asking while the overlap lasts; the daily
  view still shows it. The InferencePools' pod selectors overlap, so the
  same servers are checked for each pool, and one problem may show up as
  two findings. If the pools are really one pool behind two routers,
  declaring both InferencePools under one pool settles it (`ascender
  cluster change draft --why TEXT --by NAME --add-inference-pool POOL=IP
  --retire-pool OTHER`); the card says how. When one is a provisional
  pool, adding its InferencePool to the other pool settles it (its
  possible-new-pool card's `declare` with `value:` that pool); the card
  says so.
- The card stays the same while the overlap lasts, also when a rollout
  gives every pod a new name. On each later day whose endpoint lists
  were usable for each of its pools, an open card shows the count that
  day and the count when first seen. A day whose lists could not be read
  changes nothing and closes nothing, and the day after it asks nothing
  new. An overlap that ended and came back gets a new card. A card the
  owner answered is never written again; its `change-answered` event
  keeps the pools, the count and the pod names the card showed. Cards
  written one per pod before this are marked "replaced by" the card for
  their set of pools.
- Setup asks about such a set before `cluster.yaml` is written (issue
  #421). The cluster draft names each set of InferencePools in one read
  namespace that match the same workloads, picked or not: how many
  servers they share, all or part of each, and which was not picked. The
  fast path shows no bundle code until the owner answers each set once
  with `bootstrap fast draft --overlap SET=ANSWER`: `merge` (one pool
  with both InferencePools and their routers; never the default),
  `drop:NAME` (as `--drop` does; the dropped InferencePool may be asked
  about later if it carries traffic) or `keep` (with the owner's own
  `--who` and `--quote`). Yes 2 records a keep as a `pool-overlap-kept`
  event for that exact set; the daily check then writes no card for it,
  and the daily view still shows its one line. A different set of pools
  still asks. Nothing extra is read for any of it.

On a day scoped by label, the cards stay, but each offers only choices
that can be acted on. A `fix` shows the form its value needs in the
answer template. A declared pool with no servers counted is a headline
in the daily view ("Declared pool empty"); it says the card closes by
itself only while that card is still open.

An earlier day's server card (`server-in-no-pool`, `server-in-two-pools`,
`pool-no-servers`) closes by itself on the first later day whose servers
check was read and no longer shows it, and no later stored day shows it
again. A day that cannot place the servers (an EPP in the namespace gave
no usable list, or the pods' names are not known) closes nothing, and a
card about servers in two pools' endpoint lists closes only on a day
whose lists were read and usable for each of its pools, once no server
is in all of their lists. When the servers are in another set of pools'
lists instead, it says so and names that set's card. A `possible-new-pool` card closes once its InferencePool is
watched as a provisional pool. Only open cards with no answer close, and
a day ticked again out of order closes nothing newer than itself. The
card is marked handled by the tick, with why; nothing in `cluster.yaml`
changes and no answer is written, so this runs with the standing rule on
or off.

**What a day left out.** A day's question list is built once, from
`cluster.yaml` as it was that day. When `cluster.yaml` was wrong then (a
namespace counted as holding several pools, so a pool's GPU questions
could not be scoped), the day is complete without that data, and the
daily run never asks it again. `ascender record left-out --pool P --from D
[--to D]` builds the pool's list twice, with today's `cluster.yaml` and
with the day's own, and shows what the day left out and why (offline; it
sends nothing). With `--confirm --who <owner>` it fetches only that: new
reads on past days, so the owner's go (A6), refused unattended and never
under the standing rule. Nothing the day holds changes; the added replies
go in `snapshots/<day>/left-out/` (not `replies/`, so the day's verdict
reruns as it was), the raw series beside the day's others, and
`left-out/record.json` and an event say who, when, with which
`cluster.yaml`, and what. `ascender snapshot check --day D` still passes on the day
and still catches a real change. Those days are not judged again (the
owner's choice, 2026-12-02): their verdicts of record stay as they were.
See `ascender/recorder/leftout.py`.

**Reading a day by window.** `ascender/windows.py` turns a stored day's
series into numbers per group (such as `priority`) and per window (such as
each hour from 00:00 UTC): a counter's increase, a histogram's buckets,
the share of requests over a threshold, and a quantile. It is offline and
holds no targets. A window it cannot read is "not known", with why (no
series, no points, or a gap), never zero. The goal check reads its
series through it.

Running it twice does nothing new. Other commands, all offline:
`ascender snapshot wrap` (describe the Phase 0 days as snapshots),
`ascender snapshot seed list` (and `seed capture`, `show`, `verify` and `use`;
seeds, below),
`ascender snapshot check --day D` (fingerprints, and a rerun of the verdict
on a scratch copy), `ascender snapshot labels --day D`, and
`ascender objective questions|draft|check` (each pool's goals), and
`ascender objective change draft|approve|reject|list|show`: a change to
confirmed goals, drafted beside `objective.yaml` with the old and new side
by side and each saved day's result under both, then the owner's yes with
the short code (refused unattended; the old file is kept as a dated copy).

A day whose own question list could not be built is recorded with another
day's list. It stays due, and every later verdict waits on it. The preview,
`ascender bootstrap status` and `ascender map --top` name the day and the
error. `ascender snapshot --redo DAY` records one day afresh: a preview
by default, `--confirm` to run. It moves the day's folder to
`snapshots/_set-aside/` (never deleted) and logs an event. It refuses a
day the verdict ledger holds, and a day Prometheus no longer fully holds.

**Seeds: where a pool's memory starts.** The detectors remember past
windows per pool (`tool-state/<pool>/`). A seed is that memory as of the
end of one day, frozen and named: `tool-state/_seeds/<pool>/<seed-id>/`,
read only, with a `seed.json` record (how it was made, a digest of each
tool's copy, and five checks: same pool, ends at the through day, same
definitions, good data, unchanged). `ascender snapshot seed capture --pool P
--kind chain|rebuild|import|empty` makes one: a copy of a day's
`state-after/`, a replay of the saved days through today's detectors
(offline, in a scratch folder), a copy of a folder in Ascender's layout, or
a record of an empty start. It prints the plan and writes only with
`--confirm`; a failed check writes nothing. `seed verify SEED` runs the
checks again. `seed use --pool P SEED --confirm` starts a pool that has no
state yet from a seed; it never replaces a pool's state. A pool with no
state and no seed starts empty at its first verdict, and that empty seed is
written down too. `tool-state/_cluster/seed.json` keeps each pool's start
(`pools`), and `ascender snapshot check --day D` reruns a pool's first day
from its seed. See `ascender/snapshot/seeds.py`.

The kubectl code lives in `ascender/collect/`, outside `detectors/`: the
detectors never start a program.

### Today's data so far, and early baselines

The daily run records only finished UTC days. For a fresh cluster you can
start sooner (owner, 2026-12-09):

```
ascender record so-far                      # what it reads, and a short code
ascender record so-far --digest CODE --who NAME --quote "yes"
ascender rules onboard --pool P --so-far    # fit from it
ascender rules cost-draft --pool P --so-far
ascender rules baselines --pool P --so-far  # once the rules ran on a capture
ascender rules baselines-adopt --pool P     # what changes, and a short code
```

`record so-far` reads the last 24 hours up to now, asked at now instead of
23:59:59. It needs your yes: the daily run's pre-approval covers finished
days only. It is kept in `so-far/ws/`, a scratch workspace that links to
your config files (`cluster.yaml` and the rest), `rules/`, `baselines/`
and `cost-models/`, and keeps its own `snapshots/` and detector state. The
days of record, the verdicts and replay never read it. On a fresh workspace
the capture first makes the empty `rules/`, `baselines/` and `cost-models/`,
so the links are always there. Drafts from a capture are written straight
to the workspace's own folders. A capture checks first that nothing is in
the way, and the preview (without `--digest`) runs the same check. The
capture stops before it changes anything, and any last capture is kept, if
an older version left a real `rules/`, `baselines/` or `cost-models/` folder
in `so-far/ws/`; if your own one is a file, a broken link or a link into
`so-far/ws/`; if `so-far/`, `so-far/ws/` or a `.last` folder in it is a
link; or if a folder it must
clear or make something in cannot be written to. For a stray folder it
gives the `mv` that keeps each draft first, names each file that is not a
draft (it would be live in the workspace, and `rm -r` deletes it), and then
the `rm -r` that removes the folder, once the preview, run again, gives no
`mv`; a so-far draft can be made again. It never moves a file into the
workspace itself.
Only the newest capture is kept, and the last one is removed only once the
new one is whole: a capture that stops part way (a read or a write that
fails, or Ctrl-C) puts the last one back, and the `STOPPED` line says
whether it is kept. One that is killed leaves it in `so-far/ws/.last/`, and
the next capture puts it back first. A fit
from it is its own draft (`rules/drafts/onboard-<pool>-<day>-so-far/`,
`fitted_on: <day>-so-far`).
Counts it gives (requests per second, `unit: count` rule values) are
scaled by the hours it holds.

A baseline entry says how many days it is the median of (`baseline_days`),
and `baseline_hours` when it came from part of a day. Under 7 days, or
from part of a day, it is **early**: its drift is judged as usual and can
open a finding, which says the baseline is early. Each moving-on run:

- `ascender rules baselines-refresh` redrafts every early pool's baselines
  from the stored days (from the capture until a full day has a value). It
  puts them in use under the standing rule's `baselines-refresh` step, or
  leaves one `baselines-update` item. An entry you edited is kept; a
  baseline with 7 days is never changed by it.
- `ascender rules early-refit` offers a refit (one `early-refit` item) for
  a fit from a capture once a full day is stored, and for a fit from under
  7 days once 7 are. Each once. It is never approved by Ascender. For a
  pool that joined after setup and has no fit, once a full day of it is
  stored, it drafts the pool's fit and cost model and leaves one
  `pool-onboarding` item that says what is left for you (`adopt` puts the
  fit in use). It writes nothing in use.

## The tick: flags, findings and the inbox

`ascender tick` is one turn of the loop, and the only clock: a scheduled
agent session runs it through `skills/ascender-tick/SKILL.md`. Its first
lines say what waits on you. Without `--confirm` it only prints what it
would do. With it: the daily snapshot (above), then for each new day,
offline:

1. **The goal check** (`verdict/goals.json` in the snapshot): each goal in
   `objective.yaml` is met, missed, or not known (with why), from the
   snapshot's raw data and the detectors' outputs. `ascender goals --day D`
   runs it alone. Each goal is also judged **per window and against an
   error budget** (its `slo` block, `ascender/slo.py`): "p95 under 5 s"
   means at most 5% of requests over 5 s, in each hour from 00:00 UTC
   and over a rolling 7 days. A goal on EPP metrics is judged per tier
   (the `priority` label). An hour with too few requests is not known,
   never met. Settings per goal, or per pool under `slo:`: `window`,
   `budget_days`, `min_requests`, `window_overage`, and `tiers` (a target
   per tier). A missed hour is always kept as missed, but the missed hours
   open a finding only when, together, they went over their limits by at
   least `window_overage` (default 0.1, so 10%) of the day's error budget:
   the failed or slow requests over each missed hour's limit, added up,
   divided by the requests allowed over the target in all the hours read
   that day. One hour just over its target on a healthy day then opens
   nothing. The rolling 7-day budget is judged as before. A goal
   may also name an EPP histogram, such as
   `llm_d_epp_request_ttft_seconds{streaming="true"} p95` (judge time to
   first token on streaming requests only: for the others it is the whole
   request time). When two EPPs see the same requests (prefill and decode
   split), the numbers come from the one with the user's side
   (`ascender/epp_twins.py`); `goals.json` lists the swap.
   **The shape check** (`verdict/shape.json`, `ascender/shape.py`) then
   compares each pool's traffic with the median of the 7 days before:
   request rate (mean, busiest hour), prompt and answer size per tier, the
   tier, model and API-type mix, and the cached share of prompt tokens. A
   number fires when it is outside its band 2 days in a row, the same way
   both days (a drop then a rise, such as a quiet Sunday then a busy
   Monday, fires nothing); a tier or model newly over 1% of requests fires
   too. When the days before are not read, a change can become the new
   normal before the check can judge it. Bands are yours to set, in
   `shape.yaml` (see `ascender/shape.py`); a number with no band fires
   nothing. Bands under `defaults:` apply to every pool; a pool's own
   `bands:` replace them for that pool. `ascender shape check --day D`
   runs it alone.
   `ascender shape replay [--from D --to D] [--bands F|--default-bands]
   [--out F]` shows what both checks would have fired on every stored day,
   and how far each number moved from its normal, so you can choose bands.
   `--default-bands` tries the cautious default bands on every pool (2x
   for the busiest hour's request rate and the p95 prompt and answer
   sizes, 15 points for the tier and model mix). It writes nothing.
   **The tier check** (`verdict/tiers.json`, `ascender/tiers.py`) then asks,
   per pool, whether each priority tier was served as its priority says
   when the pool was busy. It reads the flow-control saturation per 30 s
   step, cuts it into levels at each tier's holdback ceiling (read from the
   EPP's stored config: `ascender flow-control show --day D`), and compares
   each tier's p95 at each level with its own calm level. A higher tier
   that slowed more than the tier below it is "squeezed"; one over its own
   target at a busy level is "unprotected"; each says whose traffic rose.
   A pool with one tier is never "unprotected": there is no other tier to
   protect it from, so the flag would only repeat the SLO and busy misses.
   Settings in `tiers.yaml`; targets only from `objective.yaml` (a goal may
   say `side: prefill` to judge the prefill EPP's time on a split pool).
   For the evidence line it also saves a `trace`: each tier's requests and
   p95 in short windows from 00:00 UTC (a p95 from fewer than 20 requests
   is left out). The window length adapts: by default (`trace_window:
   auto`) the shortest of 5m, 15m, 30m and 1h at which each judged tier's
   median window has at least 20 requests, and `chosen` says which and
   why. Set `trace_window: 15m` (any length that divides the day) under
   `defaults:` or a pool in `tiers.yaml` to fix it. The trace changes no
   result; a day checked before it was added shows no line until
   `ascender tiers check --day D --redo`.
   `ascender tiers check --day D` runs it alone; `ascender tiers replay
   [--from D --to D] [--settings F] [--objective F] [--out DIR]` shows what
   it would have said on every stored day, and writes nothing.
   **The router check** (`verdict/routers.json`, `ascender/routers.py`) then
   works out, per pool, which router (one EPP pod) served at each 30 s
   step, from the stored request counter, never from `cluster.yaml`. Each
   takeover (the serving router changes) is an event with a time, judged
   on its own: a gap with no router serving (and whether the vLLM servers
   still got requests meanwhile), errors and TTFT around it, whether the
   new router saw as many servers ready, and how fast traffic got back to
   normal. A takeover is clean, rough or not known; it never reads clean
   because data was missing. The day also gets flapping (3 or more
   takeovers in an hour), both-serving (two routers at once for longer than
   a 2-minute handoff) and the waiting routers (in the metrics, the pods or
   neither, same build or not). The pool's `epp_mode` in `cluster.yaml`
   (`one`, `failover` or `active-active`; `one` when not set) says how its
   routers serve; the check also reports the mode the stored days show,
   and says so when they differ (it never edits `cluster.yaml`). Routers
   serving together 3 stored days in a row are judged as active-active; a
   day whose routers' traffic was not read is skipped, not a break in the
   row. Settings
   in `routers.yaml` (every key optional, judgment calls, not targets: see
   `ascender/routers.py`). A check whose data is not stored (the per-router
   ready and error counts wait on your go for a new recording group) reads
   "not known". Clean takeovers reach no inbox: they are listed in the
   daily view and on the page. `ascender routers check --day D [--pool P]`
   runs it alone; `ascender routers show [--pool P] [--days 7]` prints the
   takeovers of the stored days.
   **The stall check** (`verdict/stalls.json`, `ascender/stalls.py`) then
   reads the 30 s steps of each vLLM server (one row per pod and engine)
   and looks for four signs: requests held with no tokens made (A), no
   metrics (`up` 0, or a gap in the server's own series) (B), a restart
   (a counter back to zero, a new series for the pod, a pod replaced while
   it held requests, or, on the newest day, a container's last end in
   `pods.json`) (C), and router trouble at the same time (errors rising
   against the same day's own median, fewer ready servers, stale servers)
   (D). A with B, C or D is a **stall**; a restart with no stall before it
   is a **restart**; one sign alone is kept and shown, never flagged. Idle
   servers, scale-downs, startups and rollouts make no flag. Each event
   keeps a small clip of the steps around it and where to look next (the
   raw files, and on the newest day the pod's `pods.json` entry, its
   events and log lines). Settings in `stalls.yaml` (`no_progress_steps`,
   `gap_steps`, `join_steps`, `follow_minutes`, `context_minutes`,
   `router_error_rise`, `router_error_min`). `ascender stalls check --day
   D [--redo]` runs it alone; `ascender stalls show --day D [--pool P]`
   prints each event, its signs and its clip. Container restart counts
   from kube-state-metrics, the log from before a restart and per-server
   aborts are not recorded; each needs your go.
   The step reader the stall check reads with (`ascender/steps.py`) is
   shared with the router checks.
   **Busy periods** (`verdict/busy.json`, `ascender/busy.py`) come just
   before the goal check. Each pool gets two sets of windows: `pressure`
   (the flow-control saturation at or above an edge, or requests waiting
   for capacity; the edge is the lowest holdback ceiling of the tiers the
   tier check judges, else 0.75) and `peak` (the busiest hour of
   requests). Runs closer than 2 minutes join; runs under 5 minutes are
   dropped and counted; each window gets a 1-minute tail. A day with no
   saturation and no waiting reading is "not known", never "not busy".
   Each goal is then also judged on those minutes alone: `goals.json` gives
   a `sets` block per goal (the figure over all windows, each window, the
   worst one), and too few requests in the windows is "not known".
   Settings go in a `busy:` section of `windows.yaml` (`defaults:` and
   `pools:`; `pressure.saturation_edge`, `pressure.capacity_waiting`,
   `peak`, `min_length`, `join_gap`, `tail`, `rules`, `max_rule_windows`).
   `ascender busy check --day D [--pool P] [--redo]` runs it alone;
   `ascender busy replay [--from D --to D] [--config F] [--out DIR]` shows
   what it would find on every stored day, and writes nothing.
   With `rules: on` for a pool (off by default), `ascender busy rules --day
   D --pool P` runs the unchanged rule pack on the day's longest busy
   windows (up to 3), through the pinned local Prometheus loaded with the
   stored raw data (`ascender rules tools install` first). Each rule's
   `busy:` value in `rules/generic/library.yaml` says how: `judge` (a share
   or ratio, judged on the window), `context` ("N of the day's M fell in
   busy windows"), `skip` or `not yet`. If the local copy does not answer
   like the saved replies, every busy rule result that day is "not known".
   The tick only says when it is due; then `ascender tick --snapshot D`
   raises its flags.
2. **Flags** (`signals/<day>.json`): every rule that warns, every odd
   server the peer group finds, every headroom entry and every missed goal,
   each with a fingerprint that names no pod, so one cause stays one flag.
   The SLO check adds a flag per goal and tier whose missed hours went over
   by `window_overage` of the day's budget, and per goal and tier over its
   budget; the shape check, one per number that
   fires; the tier check, one per tier squeezed or unprotected; the router
   check, one per kind of rough takeover or day check (no router or pod
   name in it); the stall check, one per kind (stall or restart) and role,
   with every pod and window as evidence; busy periods, one per goal
   missed during busy periods while met over the day (a goal missed over
   the day too is one goal flag that also gives the busy figures; a pool
   busy most of the day gets none), and one per rule the busy rules pass
   flags. These are only for watching (they open no finding) until you
   turn them on: `turned_on: [slo, shape, tiers, routers, stalls, busy]`
   in `rules/watch-only.yaml`. To turn one off again, take it out of
   `turned_on`. Setup's files step writes that line without `tiers` and
   `busy`, and `shape.yaml` with default bands, on your yes
   (`--checks-off` leaves all six only watching). The tier and busy-period
   checks only watch for now: a pool with one tier can still be flagged
   `unprotected`, and a busy-time miss of an hour or more is also an SLO
   window miss. Add one to `turned_on` to turn it on. Once a week of days with flags is stored, the tick asks once
   (a `checks-review` inbox item) which checks open findings: it lists
   what each found, and for a pool with no shape band, what the default
   bands would have fired. Answer `keep`, `all-on`, or `pick` with
   `value: slo, tiers` (`value: none` turns all six off). A pool's
   `rules/watch-only.yaml` entry with `source: stalls` and `id: stall` or
   `id: restart` silences that kind for that pool.
3. **Sorting.** A flag that belongs to a finding in progress is attached
   to it. One that belongs to a finding done as "nothing to do" or "can't
   tell" is a repeat; nothing reopens. The rest wait for grouping
   (`signals/pending.json`), apart from a traffic shape change. A traffic
   change is a cause, not a problem: alone it is a notice. It opens no
   finding, and the pool's page says "Traffic changed on these days". A
   finding with a problem (a flag linked to a goal, a main goal, or idle
   servers) gets each shape change of its pool on its days, or the day
   after, as a traffic lead in its question: settings tuned for the old
   traffic may no longer fit, and the agent names the setting to sweep.
   The change is looked up by date in `signals/<day>.json`, so one change
   is a lead for every finding of its days. Growth (a request rate above
   its normal) still waits for grouping and opens a finding with the
   "load xk" lead; on a problem finding of the same days it is a "load xk"
   lead too. A shape flag already on a finding stays there. Watch-only
   shape flags are none of these.
4. **The inbox** (`inbox/<item>.md`): a traffic stop, a merge offer, a
   question the loop is not sure of. An item about a finding names it in
   its first line. You answer on the page (`ascender ui`), in chat (the
   `ascender-guide` skill, which follows the `ascender-inbox` skill and runs
   `ascender inbox answer`), or in `inbox/answers/<item>.yaml` from your
   own editor. No code and no agent writes in that folder.

   **When chat asks.** If you started the tick or a finding's work in
   chat, or wrote in that session, the agent asks about the new items at
   the end, after the report. `ascender inbox new --since TIME` (TIME:
   when the run started) lists the items made since then that wait on
   you, in groups of the same kind and choices, and writes nothing. A group is `ask-now`
   (the agent asks up to 3 of these one at a time, then asks whether to go
   on), `can-wait` (a go, a costly step or a long form: one line, it waits
   in the inbox) or `tell-only` (one line, nothing to choose; an item whose
   only choices are `wait` and `say` is always this). The card stays the
   record, and your answer goes through `ascender inbox answer` as always.
   Chat never asks while an Ascender command still runs, a helper never
   asks, and an unattended session never asks (`may_ask: false`).
5. **The daily view** (`views/<day>.md`): what waits on you at the top,
   then each pool side by side, grouped by namespace, with the traffic
   split between pools as context only. A day checked since issue 177
   step 1 also has a watch-only section: the share of requests not fully
   judged, and each EPP's endpoint list (see "Endpoint lists"). From
   step 2 on it also says where each pool's servers came from, the
   provisional pools, and the InferencePools with traffic that are not
   watched. From step 3 on it also names the servers in no endpoint list
   and the cluster's unrouted waste (see "Fewer questions").

The agent then groups the waiting flags into findings, as the grouping
playbook says (`references/grouping.md`): `ascender group draft`, edit,
`ascender group apply --file F`. `ascender cases` lists the findings in
progress, most important goal first (`--all` adds the done ones);
`ascender ask "QUESTION" --who NAME` opens one from your own question.

When the agent is not sure how to group some flags, a grouping question
(`grouping-unsure`) asks you, and the flags wait. You answer it like any
other card. `one-case` puts the flags that still wait in one finding.
`separate` gives each its own finding. `watch-only` opens no finding: the
flags stop waiting in `signals/pending.json`, and a later sighting waits
again. `say` needs a note; the flags keep waiting for the next grouping.
A later grouping that places all the flags also closes the card.

A group whose flags link no goal must say why, with one of two reasons
in `no_goal`; "not linked to a goal yet" is refused. `monitoring-gap`
(something can't be seen) ends as "fix the monitoring", naming the goals
it hides (`hides`), and the simulator exit refuses it. `no-effect`
(nothing you care about is touched) asks you one question (`no-effect`):
`goal` names one of the pool's goals (`value:`), `add-goal` says to add one
first, as an objective change, `close` closes the finding as
nothing to do. A growth finding needs neither. A flag about waste only
(an open headroom entry, a role with room at its busiest time, or a rule
that serves only cost) opens nothing in
a pool whose waste is `off`. In a pool with no `waste` key it waits, and
one question per pool (`waste-goal`) asks whether waste is a goal there.
It is asked only once objective.yaml is confirmed, and not again while
the change your answer drafted waits for your yes.
`yes` or `no` drafts an objective change that sets the key (`ascender
objective change list` shows it), so it changes `objective.yaml` only
after your yes with its short code. The question closes itself once the
pool has a key.

Your choices on a finding are `ascender case merge|split|close|reopen` and
`ascender ask`. Each names who, is an event in every finding it touches,
and refuses when `ASCENDER_UNATTENDED` is set, as it is in a scheduled
session.

Goals live on a finding's flags. A goal or SLO flag links the goal in its
key; a rule's flag links each goal of the pool whose kind the rule serves
(`serves` in `rules/generic/library.yaml`). A rule that serves `cost` links
the pool's waste goal (`waste`) when its `waste` key is `on`, never a waste
limit. The agent may link others when grouping. A goal's kind comes from
its metric: a time histogram is latency, an EPP error ratio is reliability,
a headroom figure is a waste limit. `ascender objective check` names each
goal with no kind: only the agent links it. The finding's main goal is
worked out from its flags' goals, in this order: the goal you chose, the
goal of an approved plan (locked until the round ends or the plan is sent
back), a linked goal missed on the finding's days, the pool's waste goal if
linked and `on`, a linked waste limit, then any other linked goal, each by
priority. The waste goal's priority number is always the pool's last, but
this order still picks it before a linked goal that was not missed. It has
no target, so its result is `measured` or `not known`, never met or missed.
The tick, `group apply`, `case goal`, a merge and a split work it out
again; a change is a `goal-changed` event. A plan drafted for another main
goal is not approved: the finding goes back to Plan. Choose the main goal
with `ascender case goal ID --goal G --who NAME --reason WHY` (also in
place of one already named), or hand it back with `--auto`; a traffic
replay can then use the windows that goal missed. A goal named before goals
lived on flags counts as chosen. A merge keeps the merged finding's answers
to the pool twin's questions (model, chip) when both findings are of one
pool, and closes the kept finding's own open question on the same thing.
The host's own guards are in `references/host-setup.md`.

Waste can be a goal of its own, set per pool in `objective.yaml` outside
the `goals:` list: `waste: {state: "on", by: Avery, at: "2026-12-22",
servers: may-change, keep_spare: 0}`. The state is `on` or `off`, and
`off` says who turned it off and on which day; no `waste` key means
nobody has decided yet. YAML reads a bare `on` as true, so `on`, `"on"`
and `true` mean the same. `servers` (`may-change`, the default, or
`fixed`) says whether the number of servers may change, and `keep_spare`
(0 by default, or per role like `{prefill: 1}`) how many spare servers
you keep. A key that leaves them out means the defaults, and Ascender
writes both whenever it writes the key. The goal ID `waste` is kept for
it: `ascender objective check` refuses a goal in `goals:` with that ID.

Each day, after the goal check, the tick writes `verdict/waste.json`
(`ascender goals --day D` writes it too, and `--redo` checks it again).
For a pool whose waste is `on` it lists each entry of the headroom tool
that day with its figures, each in its own unit and never added into
one number. The result is `measured`, never met or missed, since waste
has no target. It is `not known` when the headroom tool wrote nothing
for the pool that day. What the tool did not measure is listed too:
entries it held back or skipped, with the reason, blind spots by name,
and anything else with no saved reply. A day the headroom tool marks its
own data degraded or untrusted (telemetry scraping was broken) says so,
with the tool's reason. The page says "no waste found" only when there is
nothing of that kind. Waste never goes into
`goals.json`. A finding may have `waste` as its goal for such a pool: set
it with `ascender case goal`. (A grouping's link to `waste` does not set
the finding's goal yet.) It always comes last among the pool's goals, and
the finding's page shows the waste measured, not "not checked".

## The scheduled run

After the tick and the grouping, the same scheduled session runs the
moving-on step (step 4 of `skills/ascender-tick/SKILL.md`):

1. `ascender inbox apply` acts on the answers you wrote, and
   `ascender approvals --start-approved` starts a run you already
   approved. While a finding waits for a setup fix (or a setup item
   waits on you), `ascender preflight` runs before them, so a fix you made
   since the last run is picked up.
2. `ascender move-on` lists each finding in progress, with its next step
   and whether this session may do it. The session does it, lists again,
   and goes on until the finding reaches a go, a question, a running test
   or its end. Steps you queued with "Do this now" come first.
3. `ascender move-on notes ID` writes Ascender's notes on each finding
   ("what it means", and what Ascender recommends at a go).
4. It ends with `ascender move-on requests --close` (word for word as the
   list gives it), `ascender map --top` and `ascender move-on notify`.

It never gives your go and never launches without one (yours, or the
standing rule's under the cost limit). It runs one simulator run at a
time, files nothing on GitHub, and changes nothing in the cluster. With
the standing rule off, a scheduled session still drafts plans, hand-offs
and work items and acts on your answers; the study, a simulator run, the
answer and the verdict then wait for a session with you there.

## How a finding is studied

A finding's test is a study: a folder with its question, its plan, what
it found and its answer. Ascender does every cheap step it may before it
takes a costly step or asks you. In order:

1. **The floor**: three checks that always run before the plan.
2. **The leads list**: the places to look, best first, written with the
   plan.
3. **The cheap loop**: one lead at a time, on saved data, code and (if
   allowed) a capture, until a lead is ruled in or the loop stops.
4. **An exit**: draft the answer, ask you a fact, or start a new round
   with a costlier method (Spotlights, a simulator run, a rung 3
   hand-off).

### Free reads

A free read costs nothing and needs no go:

- the saved snapshot data (`snapshots/<day>/`);
- the workspace's own records (the findings, their events, the inbox);
- code at any version Ascender can fetch. `ascender case checkout ID
  --repo R --commit C` adds a second checkout at another commit (say, the
  router's version on another day), by the same rules as the first one.

Ascender does every free read itself. It never asks you for one, and it
never offers one as a choice.

### Three kinds of ask

When Ascender must ask you, the ask is one of three kinds, and the code
knows which:

| Kind | What it is | The inbox item |
| --- | --- | --- |
| a fact | something only a person knows: a deploy that was not recorded, what a sender's team changed, a target | `blind-spot` or `try-again` |
| a go | your yes to a costly step | a go card, with its short code |
| a setup fix | a step can't be done until something on this machine or in its access changes: the metrics key is not in the session, a tool is missing, a login ran out | `setup` |

**A setup fix is not a question.** There is nothing to decide. Its item
says what is blocked, how to fix it, and which findings wait for it. Its
one choice is `fixed`. There is one item per ability, and it lists every
finding that waits. Each of those findings stops as stuck ("it waits for
a setup fix"), and goes on by itself once the fix is made.

The agent records the wait with `ascender case ask-setup ID --need
capture|log-read|code-fetch --why W`. For `capture`, `--token-env VAR`
names the env var the study's capture reads the key from (default
`PROM_TOKEN`). Only the name is kept, never the key. The command runs the
preflight first. When it says the ability is ready, the command refuses
and records nothing: the step just goes on. A key that ran out or has no
access makes the preflight say not ready (its test query is refused), so
that needs no `--seen`. But the step itself may have been refused in a
way the preflight can't see (a login that ran out, a permission the test
query did not need). Then `--seen TEXT` records the step's own
error, and the wait ends only on your `fixed`. `--clear` ends a wait
sooner (say, the study found another way).

To answer a setup item in chat or from a terminal, once you fixed it:

```
ascender inbox answer ITEM --choice fixed --who NAME
```

`fixed` runs the preflight again at once. If it still says the ability
is not ready, the item stays and the finding waits on. Your `fixed` is
kept, though: if the fix is only in the scheduled run's session, that run
checks again, and the finding goes on once its check says ready.

**A fact is asked last.** Ascender asks you a fact only once the leads
it could check are closed (see "The exits").

### The preflight (`ascender preflight`)

The preflight finds setup problems before a study needs them. It checks
three abilities, and says for each one whether it is ready, and why:

| Ability | Ready when |
| --- | --- |
| `capture` | the capture tool is there; `cluster.yaml` names a Prometheus URL the tool takes; the session holds no setting the tool refuses (a write-capable credential, say); the metrics key's env var is set (not needed for a Prometheus on this machine); the host answers on its port; and Prometheus answers one small read-only query sent with the key (a refused key, an HTTP error and a timeout each say so) |
| `log-read` | the cluster tool (`kubectl`) is on PATH, `cluster.yaml` has a `kubernetes: {context, server}` block, and your kubeconfig's context points at that server |
| `code-fetch` | `git` is on PATH, and `repos.yaml` names at least one repo |

It also lists the kinds of data no Ascender tool collects, such as
request traces. Those are never a setup fix: the answer says they were
not collected.

- `--token-env VAR` names the metrics key's env var (default
  `PROM_TOKEN`). Each env var a waiting finding names is checked too.
- `--no-probe` sends nothing: no connect to Prometheus and no query.
  Whether it answers, and whether it takes the key, is then not checked,
  so this run ends no finding's wait for capture. `--json` gives the
  same as data.
- **No secret is shown or saved.** The key is sent only in the one test
  query, by the capture tool's own client, which reads it from the env
  var when it sends the request. It is never printed, written, or kept
  in an error. The kubeconfig's logins are never read.
- It writes `preflight.json` in the workspace, with the env var's name
  only. Then each finding that waited for an ability that is ready now
  goes on (a `setup-fixed` event), and a setup item no finding waits for
  any more is marked handled.

It checks the session it runs in, so a key set only in your own shell
does not help the scheduled run. Run it yourself after you fix something,
or leave it to the next scheduled run. If the item says a step saw the
problem itself (a login that ran out, or a permission the test query did
not need), answer it `fixed`: the preflight can't check that, so the
finding waits for your answer.

### The floor (`ascender case floor ID`)

Before the plan is written, three checks run on the saved data for the
finding's pool and days:

| Check | What it answers |
| --- | --- |
| onset | When did it start? Which hours? (the flags and their days, the goal's missed hours, and the measure hour by hour against the same hour on up to 3 saved days before) |
| spread | Every server, or some? Which nodes? (each server against the servers of its role before, and the nodes from `pods.json`) |
| change | Restarts, pod starts, node moves, warning events, image and setting changes near the start, servers and router pods whose saved series ended or began (a rollout or a replacement, even when pods and events were saved late), the pool's Deployments whose revision stepped (one step per rollout), and what the change record could not see |

They are facts, not guesses: they name no cause. `ascender move-on` names
this step `floor`, between Open and the plan. It needs no approval and may
run unattended. It writes `cases/<id>/floor.json`, and a copy as
`floor.json` in each study. `--metric M` picks the saved series to read
(by default: the goal's, a flag's, or a per-server latency). The plan's
`## What we know` part starts from these facts.

### The toolbox (`ascender case check ID --tool load-and-mix|router|measurement|compare`)

More checks, which the agent calls when its own judgment says they help.
Each does the math on saved data and writes a file the study can cite,
`<study>/checks/<n>-<tool>.json`:

| Tool | What it answers |
| --- | --- |
| `load-and-mix` | Did load, prompt length, output length, new (uncached) prompt text, or one sender's or tier's share change? |
| `router` | Did work spread less evenly over the servers? |
| `measurement` | Did what is counted change: the routers in use, the saved metric names, what was not saved, the goal's windows, gaps? |
| `compare` | Any saved series: these servers against those, or these hours or days against those |

In `load-and-mix`, requests whose router series have no value for the
label are not a sender or tier. They stay in the total as one group,
`no label`, and facts say how many there were. That group is never "the
value whose share changed most". If a real value is spelled `no label`,
the group gets brackets, like `(no label)`, and a fact names it.

For example, `ascender case check ID --tool compare --metric M --servers
POD,POD --hours 7-12`. The other options are `--label`, `--against`,
`--against-hours`, `--day`, `--against-day`, `--q` and `--study` (its
`--help` says what each does).

Each fact in a floor or check file has `what`, `value`, `file` and
`field`. It is checked against its file before it is kept (a snapshot
file against its `snapshot.json` too), so an answer can cite it as it is.
A fact that fails the check moves to `not_cited`, with why. The toolbox is
a help, not a fence: the agent may also read any saved data or code
itself. No check names a pool, sender or cluster.

### The leads list (`cases/<id>/leads.json`)

Each finding keeps one list of possible causes, best first. The agent
writes it with the first plan, from the floor's facts and its own reading.
It changes as the evidence comes in, and it carries over from round to
round.

Each lead says where to look (`look`), what it would show either way
(`shows`), what it reads (`uses`), what it costs (`cost`), how likely it
seems (`likely`: `high`, `medium` or `low`), what points there (`saw`),
its kind of cause (`kind`), and its state:

- `cost`: `saved-data` or `code` (both free reads), `capture`,
  `simulator`, `spotlights` or `person`;
- `kind`: `traffic`, `hardware`, `router`, `software-settings` or
  `measurement`;
- `state`: `open`; `ruled-in` or `ruled-out` (each cites the file that
  shows it); `set-aside` (less likely now, but not ruled out); or
  `blocked`, with one reason: `day-not-saved`,
  `not-collected-and-not-capturable`, `needs-person`, `needs-go` or
  `needs-setup`.

The agent sends each new version with `ascender case leads ID --file F`.
It needs no go and may run unattended. The command checks the new version
against the last one, and refuses with every problem at once:

- a lead moved to ruled in or ruled out cites a file that holds the
  value, by the same check as an answer's claims;
- a ruled-out lead comes back only with evidence it has not cited before;
- no lead is dropped: it changes state instead;
- once a list exists, every old lead carries its `id`: a lead with no id
  is a new lead, and one whose `look` is an old lead's is refused, naming
  the id to give it (the first list needs no ids; an old row with no id,
  from a hand-edited file, is still matched by its look);
- the first list covers at least two kinds of cause, unless a fact already
  rules the others out (`kinds_ruled_out` says which, why, and the file);
- every state but `open` says why, and each later version says which step
  it follows (`after`);
- a lead `blocked: day-not-saved` makes the finding wait for that day (as
  `case wait-for` does), and one `blocked: needs-setup` writes the setup
  item (as `case ask-setup` does).

Each version is one `leads-updated` event in the finding's
`events.jsonl`, so the list keeps its history. The map names how many
leads there are and the one Ascender would do next. The finding's page
shows the whole list and how it changed, update by update ("Lead 3 (...)
moved up from 4 to 1, because ...").

**You can steer it.** Pin a lead to the top, or veto one so Ascender does
not run it. Write `pin lead N` or `veto lead N` in the note of an answer
(a try-again, a plan sent back), or, in a session with you there:

```
ascender case leads ID --pin N --who NAME
ascender case leads ID --veto N --who NAME
ascender case leads ID --clear N --who NAME
```

`unpin lead N` and `unveto lead N` in a note clear a mark too. The agent
keeps your marks as they are: a pinned lead stays on top, and a vetoed one
stays last, with its state unchanged until you clear it. `ascender case
leads ID` with no option shows the list.

### The cheap loop

Inside one rung 1 study (no simulator), the study is a loop of cheap
steps:

1. Take the top open lead this session may run: a `saved-data` or `code`
   lead always; a `capture` lead only when the standing rule covers
   capture, the preflight says capture is ready, and the finding is under
   its capture limit. A lead the plan's go does not cover is not run.
2. Run it: read the saved data or the code, run a toolbox check, or
   capture.
3. Send the leads list with what the step found, naming the lead it ran
   (`"ran": N` in the file). The update is checked as every update is. A
   step that changes nothing on the list (no lead's state, no new fact,
   no new lead, no new `kinds_ruled_out` entry; rewording an old entry,
   or spelling its file another way, is no change) is refused, and no step
   is counted: a step that found nothing either way sets its lead aside
   (or blocks it) and says why in `after`.
4. Stop when:
   - a lead is ruled in: draft the answer from it;
   - no lead it may run is left: go to the exits (a capture lead that
     waits for a setup fix is first marked `blocked: needs-setup`, which
     writes the setup item);
   - a limit is reached: the most steps in the study, the most captures
     for the finding (see "The cheap loop's limits"), or a step that cited
     no new fact and settled no lead. A step settles a lead when it moves
     it to ruled in, ruled out, set aside or blocked; ruling out a kind of
     cause counts too. The step's record and its step log entry ("Leads
     settled: ...") say what it settled.

`ascender move-on` shows where the loop stands: while it runs, the step is
`study`, with "next lead: lead N, ..." and the step number. Each step adds
one entry to the plan's `## Step log`, and one `loop-step` event. The loop
makes no new round and sends no notice while it runs: only its end is
reported, and the page shows its history.

**One round is one plan and one go.** The loop runs only when the approved
plan names, in its `## Case ledger` block, the methods it may use
(`methods`: `saved-data`, `code-reading`, `telemetry-snapshot`) and its
`loop_limits`. Without them, a rung 1 study is done as before. At each
approval (yours, or the standing rule's), the plan is copied to
`plan.approved.md` beside `plan.md`. Everything above `## Step log`, and
the `## Case ledger` block, is the plan's scope: the question, the
methods, the rung, the loop limits, the predicted gain and the side
effects. Before each loop step and before the draft answer, Ascender checks
that the scope still matches the approved copy. A change is refused: a
new method, a new rung or more steps need a new round, with a new plan and
its own go. Only the step log may grow. When a study folder is used again
for a new round, the old copy is kept (as `plan.approved-round-N.md`, say),
never written over.

### The exits

When the loop stops with no lead ruled in, the study leaves by one of
these exits. Each is checked by code first, and a refusal names every
condition that is missing. Each escalation (Spotlights, a simulator run,
rung 3) also checks that the plan's scope is as approved, and so does the
draft answer.

**Ask you a fact** (`ascender case ask-value ID --key K --question Q --why
W --lead N`, or `ascender case ask-try-again ID --key K --question Q --why
W` when the answer can't tell). Only once:

- every lead is ruled in, ruled out, set aside or blocked (a lead you
  vetoed does not count);
- no lead the session may run is open (a lead whose setup fix is ready
  now runs first);
- the question is about a lead `blocked: needs-person`.

When the loop stopped at a limit, the cheap leads it did not run are
marked `blocked: needs-go` first: only a new round can run them, and
trying again is how one starts. So are the cheap leads this round can't
run at all: one that needs a method the plan did not name, a capture when
the finding had all its captures, or a capture when the standing rule
does not cover capture. Then whether to try again may be asked about
those leads, even when no lead is `blocked: needs-person`. The item shows
the leads list, what each step found, and each lead not run in this
round, with what lets a new round run it. When you answer "try again", the new round's question
stays short (your note, or the top lead), and the list carries over.

**Spotlights** (`ascender case escalate ID --to spotlights --lead N`).
Allowed when the `traffic`, `hardware`, `software-settings` and
`measurement` leads are ruled out or blocked, and each of those four kinds
of cause is cleared: a lead of that kind is ruled out or blocked, or the
leads list has a `kinds_ruled_out` entry for it, with why and a cited file
that still holds the value. A kind with no lead at all is not cleared, and
the refusal names each kind that is not. While the cheap loop runs, an
entry that cites a new file comes with a loop step (`"ran": N`); one whose
evidence is a file the leads list already cites is no new fact, so an
update without `"ran"` may add it, also once the loop has no step left.
When no cited file shows it and the loop has no step left, such a kind is
cleared by a new lead of that kind marked `blocked: needs-go`, with why,
so a new round can run it. A lead you vetoed does not
stop the exit, but it does not clear its kind either. (The `router` kind is not
one of the four.) Also, the lead is a code lead that
names a `module` in the checkout and what to look for (`look_for`); and
doctor says Spotlights is ready. Then the round is set aside, the request
is written in the study (`exits/round-N-spotlights.json`), and the
finding goes back to the plan. The new plan, and its run, always wait for
your go.

**A simulator run (BLIS)** (`ascender case escalate ID --to simulator
--lead N --measured F --value V`). Allowed when a `software-settings`
lead names the one `setting` to change, the simulator can model that
setting (`sim_check` says yes), the problem was measured on the real
cluster (`--measured` names the file that holds the value: a saved
snapshot file, the floor's file, a check's file or a capture), and the
finding names a goal. A capacity question ("load xk", "one server fewer"
or more) needs no goal: it checks every goal of the pool. It also reads the files the round's pool twin is
built from (the config saved on the problem's day, the router config, the
pool's servers), without running BLIS. When one is missing, say a pool
that shares its namespace and has no way to tell its pods apart, the exit
is refused until it is fixed, so the round does not go up to rung 2 only
to stop at its twin. When the saved pool can't be a twin at all (servers
that disagree, say), the simulator can't answer: take the rung 3 hand-off,
or name the idea untested. Then a new round at rung 2 starts, with the leads
list. Its plan is approved under the standing rule's `plan` step if that
is on, and its run under `launch` if it fits the cost limit and is the
finding's first run.

`sim_check` answers from BLIS's own field list (`blis fields`, saved by
`ascender sim facts`): **yes** for a vLLM setting BLIS models (with where
to write it), a server count (the instance run flags; also one server
fewer or more), load xk (see "Capacity questions" below), or a router
setting
`blis run --check` accepts on the pool's twin with the change written in;
**no** for one it does not model (with its BLIS issue), or a router change
BLIS refuses while it accepts the twin as it is; **no effect** for one BLIS
proves can't change the result; **not established** for the rest. With no
field list made on this machine (or one from another binary), there is no
answer: each exit that needs one is refused, saying to run `ascender sim
facts`. vLLM's own KV offload
fields are not established, not no: BLIS models KV offload from the
scenario's Deployment offload block, and how to use it waits for your
answer (open question 5 on issue #209). A router setting is not
established until the finding's pool twin is built (`ascender sim twin
--case ID --day D`, below); once it is in the study, the exits use it. A
lead names the value it would set in `value`. A value outside the ones BLIS
was tested on still says yes, with a warning that goes with the exit; the
simulator round's draft answer is refused until it carries each warning,
word for word.

**Can't model it.** When the simulator can't model the setting (`sim_check`
says no, no effect, or not established):

- a rung 3 hand-off (`ascender case escalate ID --to rung3 --lead N
  --rung3-case F`), if the sim2real hand-off check passes on the reasons
  in F. It needs your own go, with you there;
- otherwise the answer names the idea as untested, with the reason, for
  your operators (`ascender case untested ID --lead N`). The draft answer
  is refused until it names that setting.

**No effect.** When `sim_check` says no effect, the lead can also be ruled
out with BLIS's proof: `ascender case sim-check ID --lead N` writes BLIS's
answer to the study's `sim-check/lead-N.json` (it reads the field list
only and needs no go), and the lead cites that file with the value
`no effect`. It writes only that answer: any other, such as "BLIS thinks it
has no effect but has not proven it", is refused, and nothing is written.

Each escalation is one `escalated` event, and each untested idea one
`idea-untested` event.

**The pinned BLIS.** `skills/investigation/references/upstreams/lock.json`
pins one BLIS release: the binary's file under `blis_apparatus_root`, its
sha256 per platform, its tag and commit, how to build it again, and what `blis version
--json` prints. Its catalog and registry are built into the binary. Moving
the pin is your step. `ascender sim install` builds the pinned binary on
this machine: it gets the pinned commit through Ascender's own git
(a clone you name with `--from-clone`, else its own bare clone under the
root, from the lock's repo URL), refuses a tag that moved, unpacks the
commit's files into a new empty temp folder, runs the lock's Go build
there (`binary.build`: `env` and `args`, with a timeout), checks that
`blis version --json` prints the lock's `version`, then checks the
sha256 against the lock's for this platform (`binaries`, keyed like
`darwin/arm64`). A wrong version or sha256 installs nothing. When the
lock has no sha256 for this platform, the binary is installed with an
install record next to it (platform, sha256, commit, version, when), and
the line to add to the lock is printed for a pull request. The pin check
(one function, `upstreams.blis_pin_problems`, used everywhere a binary is
run or a sha256 is compared) accepts the lock's sha256 for this platform,
or else the install record's while its platform, commit and version are
the lock's. It refuses anything else. `install` needs Go (`--go PATH` if
it is not on PATH), and Go downloads its toolchain and modules. It is
attended only: an unattended session is refused, and the tick and
`ascender move-on` never run it. It does nothing when the binary is
there and passes the pin check, unless `--redo`. Exit 0 installed or
already right, 1 refused for a reason you can fix (no root, no Go, a
moved tag, a wrong version or sha256, unattended), 2 it could not run.
`ascender sim facts` runs the pinned binary once and
saves its field list (`blis fields`: each vLLM setting's status, where to
write it, its evidence and tested values) and its router configs to
`blis-facts.json` next to the lock. That file is not in git; each machine
makes its own, and Ascender refuses it when it came from another binary.
`ascender sim facts --check` says whether it is current. The investigation
doctor says whether the pinned binary is there and passes the pin check,
and names `ascender sim install` when it is missing.

**The pool twin.** `ascender sim twin --case ID --day D` builds the BLIS
copy of the finding's pool from the config saved on day D (or the newest
saved before it), and writes `twin/` in the finding's study folder:

- `scenario.yaml`: BLIS's Scenario and Deployment. The servers and their
  roles come from the saved pod specs. Each server's vLLM settings come
  from its container args; only the ones BLIS's field list writes in the
  `engine:` block or the pool's `parallel:` block are kept. The model
  comes from the args (or cluster.yaml `model`) and the chip from
  cluster.yaml `gpu_type`, each looked up in BLIS's catalog (`blis catalog
  resolve`). GPUs per node come from the chip's catalog entry, otherwise
  from one server's GPUs.
- `router.yaml`: the EPP's config, as it was saved.
- `flags.json`: the server counts and the settings BLIS takes as run flags
  (`--api-server-count`).
- `twin.json`: every value with the saved file it came from, and every arg
  left out and why: not modelled, unknown (a Kubernetes `$(NAME)`, or a
  `$NAME` a shell wrapper fills in), redacted (a value that looks secret is
  never kept, nor a secret-looking key inside a JSON value), no place in
  BLIS, or KV offload, which waits for your answer to open question 5 on
  issue #209.

A server's role is its pod's role label. When every server is labelled
`decode` and the EPP config has one scheduling profile (llm-d's usual
layout with only a decode Deployment), the pool has no prefill/decode
split, and the twin is colocated. A pod that runs more than one vLLM
server stops the build: the twin counts one server per pod. So does a
parallel width the saved spec does not resolve (`--tensor-parallel-size
$TP`): it is never taken as vLLM's default.

Then it runs `blis run --check`. A refusal stops there, with BLIS's own
message (in twin.json too). When the check itself could not run (the
binary did not start, printed no answer, or exited 2), the twin is not
checked: a setup gap, never a refusal. When the servers load the model
from a local path that BLIS's catalog does not know, Ascender also tries
the repo name the path holds (`/models/org/name`, or a Hugging Face
cache's `models--org--name`), then the name alone, each also in
lowercase. When `gpu_type` holds a GPU product name the catalog does not
know (`NVIDIA-H100-80GB-HBM3`, as the node label gives it), Ascender also
tries it in lowercase without the vendor, then its shorter leading parts
(`h100-80gb`, then `h100`). The catalog still decides, and twin.json says
which name was used. When Ascender can't tell a fact from the saved
config (no model, a model or chip BLIS's catalog does not have, no
`gpu_type`, or the network between nodes for a twin of more than one
node), it asks you one question in the inbox (`twin:model`, `twin:chip` or
`twin:fabric`), and never guesses. The chip question also lists what the
saved pod specs say about the GPU (the `nvidia.com/gpu.product` node
selector and the catalog name it matches, the nodes, the image and the
GPUs each server asks for) and the GPU model the day's saved DCGM series
name for those servers (`modelName`), so you can confirm a name. Answer with a name
from BLIS's catalog (`ascender case supply ID --key twin:chip --value CHIP
--who NAME`), then run it again. It reads saved data only and needs no go. Exit 0: built,
and BLIS accepts it; 1: BLIS refuses it, or a question waits on you; 2: it
can't be built, with why, or the check could not run.

**The day's traffic.** `ascender sim traffic --case ID --day D` rebuilds the
traffic of the problem's hours from the series saved on day D, and writes
two files in the same `twin/` folder:

- `traffic.yaml`: a BLIS workload spec (the format of the pinned release,
  v0.26.0). A run reads it with `blis run --workload-spec traffic.yaml`. It
  has one client with one window per 5 minutes; each window has its own
  request rate (`trace_rate`, in requests per second) and, when it has
  size data, its own prompt and output size tables (`empirical`: token
  count -> share of requests). BLIS makes ceil(`trace_rate` x 300)
  requests in a window, so the rate is written just under count / 300:
  each window gets exactly its count.
- `traffic.json`: where each number came from. The span and why, each
  window's request count with the saved series it was read from (or how
  it was spread), which size table each window uses, and the shared
  prefix (the opening tokens many prompts have in common, which vLLM's
  prefix cache reuses), with how rough it is.

The span is each problem window plus one warm-up hour before it. Problem
windows close together share one part; the hours between parts far apart
are not replayed (a whole busy day takes BLIS many minutes), and the file
keeps each part at its own time. The problem's windows are the ones the
finding's goal missed that day (`verdict/goals.json`), else the hours the
floor's onset found off that day (`ascender case floor ID`). With neither,
a round for a capacity question ("load xk", "one server fewer" or more)
takes the day's busiest 5-minute window, and `traffic.json` says
`day_peak: true`. Its answer says it is safe for that day's traffic only.
The request
rate comes from the router's request counter (`llm_d_epp_request_total`)
for the pool's EPPs, else from vLLM's `request_success_total` over the
pool's servers. In a pool with prefill and decode servers only the decode
servers count, since each request is counted on both; when the saved
config shows such a pool and the series don't show which servers are
which (no role label, no "prefill" or "decode" in the pod names), or
neither can tell, it stops. A counter that restarts counts its new value.
A few missed scrapes are fine; a gap longer than 5 minutes leaves the
windows it touches not read. A stretch not read of up to 15 minutes takes
the counter's real increase across it, spread evenly over its windows and
marked "spread". A longer one is never filled: that counter is not used,
and with no other it stops. The sizes come from the
router's prompt and output size histograms, else vLLM's
(`request_prompt_tokens`, `request_generation_tokens`, which the recorder
now saves for every pool). A window with no size data takes the whole
span's table. The shared prefix (`prefix_group`) is sized from the
measured prefix-cache hit rate times the mean prompt size. It is rough, and
BLIS v0.26.0 does not yet add it for a client with per-window rates, so it
has no effect for now; `traffic.json` says both.

It stops, with why, and writes nothing when the day has no problem window,
no usable request rate, or no size data: it never builds empty traffic and
never invents a rate or sizes. It also stops when `twin/` holds a twin built for
another day; build the twin and its traffic for one day. A twin rebuild
keeps the traffic of the same day and drops another day's. It reads saved
data only, runs nothing, and needs no go. Exit 0: written; 2: it can't be
built, with why.

A busy day can have so many problem windows that BLIS runs out of memory.
Two options make the traffic smaller. `--busiest N` keeps only the N
problem windows with the most requests. `--max-requests M` adds the
busiest problem windows one by one while the whole traffic, warm-up
windows too, stays at M requests or fewer, and skips one that would go
over. Each kept window still has its warm-up hour. `traffic.json`
`trimmed` says which windows were kept and which were left out.

Before the first seed, every BLIS run (the check, a before/after run and
the recheck) counts the requests its traffic makes and estimates the
memory they need. BLIS keeps every request in memory to the end, so the
estimate grows with the requests. It is rough: it comes from one run the
system killed for lack of memory. When it is over 80% of this
computer's memory, the run does not start, and it says how many requests
would fit and which `--max-requests` to build the traffic with. When a run
finds the BLIS lock left by a run that is gone (killed, say), it clears
the lock, takes it, and says so.

**The check.** `ascender sim check --case ID` runs the finding's twin on its
traffic in BLIS with 5 seeds, one run after another, and compares the
simulated requests with what was measured that day, window by window. It
runs only the pinned binary, on this computer's CPU (no GPU, no money), and
needs no go. Each run takes from seconds to many minutes, by the number of
requests in the span. Warm-up windows are run but not scored.

- Measured, from the saved series of the pool's servers (in a pool with
  prefill and decode servers, its decode servers): TTFT p50 and p90 and
  time per output token p50 and p90 (from vLLM's histograms), throughput
  (output tokens per second, from `generation_tokens_total`) and the
  waiting queue (`num_requests_waiting`, summed over the servers). The
  waiting queue is not compared in a pool with prefill and decode servers.
- Simulated, from each seed's Result rows, grouped into the same windows
  by arrival time. Each window gets the median over the seeds, and the
  lowest and highest as its range.
- Two scores per measure. **Level**: the median error over the windows
  (|simulated - measured| / measured). **Shape**: the rank correlation
  (Spearman) of simulated and measured across the windows: do they rise
  and fall in the same windows? Fewer than 6 windows, or values that do
  not change, give no shape score, and the check says why. The check's
  scores are the worst measure's: the highest level and the lowest shape.

It writes `check.json` in the `twin/` folder (each window's measured value,
simulated value and range, the scores, and the known gaps) and adds one
line to `sim/checks.jsonl` in the workspace, so each pool builds a record
of how well BLIS fits it. The first known gap: BLIS v0.26.0 ignores the
shared prefix for traffic with per-window rates, so the replay has no
prefix-cache hits, and simulated TTFT tends to run high.

The check passes when both scores are within your tolerance, in
`cluster.yaml`:

```yaml
guide:
  sim_tolerance: {level: 0.25, shape: 0.7}
```

`level` is the most error allowed (0.25 is 25%); `shape` the least rank
correlation. There is no default. With no tolerance set (or one that can't
be read), or no shape score, every check is shown to you as one inbox
question (`twin:check:CHECK`, CHECK being the check's ID): answer `pass`
or `fail` (`ascender case supply ID --key twin:check:CHECK --value pass
--who NAME`). Your answer holds for that check only; a rebuilt twin or traffic is
a new check. So is a new pinned BLIS binary: a check made with another
binary is not current, and move-on names the check again. Exit 0: it
passed; 1: it failed, waits on you, or nothing could be scored; 2: it can't run, with why (no twin or traffic, BLIS failed
or took too long, or another BLIS run holds the workspace's lock).

**One BLIS run at a time.** The check and the before/after run each hold
the workspace's lock, `sim/blis.lock`, while they run BLIS. It names the
process that holds it. A second one stops and says which run holds it;
`ascender move-on` shows the finding as "busy". A lock left by a process
that is gone is cleared by the next run. Nothing is ever stopped to get it.

**The before/after run.** At a rung 2 round (a finding's simulator exit),
`ascender move-on` names the boxes in turn: the twin (of the problem's day,
the finding's baseline snapshot), its traffic, its check, then the run.
Each box writes its file in the study, so a later session picks up there.
A box that can't be done yet (exit 2) while move-on offers it holds the
finding as stuck until something changes. If the twin or its traffic
can't represent the pool at all (exit 1: say, its servers disagree, its
roles serve different models, or the saved day has no usable request
rate; recorded in the study as `twin-unfit.json`), BLIS refuses the twin,
or the check fails or scores nothing, the simulator can't answer this
round: the reason is the round's answer, and the idea is named untested
with it (`ascender case untested ID --lead N`).

The run is a launch of the investigation runtime, with capability `blis`
(the request's `semantics`: `case`, `change` {setting, value, role} and
`workspace`). The change must be the plan's: a setting the finding's rung
2 plan names in `sim_check`, with the plan's value when the plan gives
one, and the run is prepared in that finding's own study; anything else
is refused at prepare and again at launch. At prepare it writes the
after-twin (the twin with the one change: a vLLM setting in the engine block or a run flag, a server count,
or a router setting), runs `blis run --check` on it, and computes the
run's cost: CPU minutes = requests x 5 seeds x 2 runs / the requests per
second the check measured, and $0. That estimate is part of what is
approved, it is written into the plan's record, and the standing rule's
cost limit (`guide.free_run_limit`) is checked against it, never against
the plan's text. The check is part of the run: the rule's one simulator
run per finding still holds. Once approved, the runtime starts `python -m
ascender.sim.run PREP`: BLIS on the twin before and after, with the same 5
seeds, one process at a time. It writes `compare.json`: for every goal of
the pool (`objective.yaml`) the value before, after and the difference,
each with its range over the seeds; a goal BLIS can't read (a counter
ratio, one tier, a vLLM server histogram in a prefill/decode pool) is "not
known", with why. The EPP's normalized time per output token is read as
end-to-end time / output tokens, and vLLM's queue time as the wait in the
server's own queue. A goal that gets worse is named as a side effect. So
is a rise in the share of requests that did not complete (dropped, timed
out, or still queued or running at the end): the time goals count only
requests that finished, so a change that sheds load would otherwise look
like a gain. `compare.json` also holds the preemptions of the requests in
the problem's windows, before and after. Collect copies
`compare.json` and `check.json` into the
study (`sim/<run>/`), and the draft answer cites them as "measured (sim)".
The draft must also carry each sim_check warning of the plan word for
word, and the warning for the value the run set, when that value is
outside the ones BLIS was tested on. A cancel stops the one BLIS process
the run started, through its own handle.

**"What value is best?" (a sweep).** When a lead names a vLLM setting but
no value, the rung 2 plan's `sim_check` row names the setting with no
value, and `ascender case plan ID` lists the values to try in the plan's
record (`sim_candidates`). Ascender picks them from the ranges BLIS says it
tested the setting on (`blis fields`), never from a guess: for a number,
each tested range gives its lowest value and its middle (a range open at
the top gives its lowest value and twice that; one open at the bottom, its
highest value and half of it); a true/false setting tries both (one BLIS
did not test carries the out-of-range warning); a setting with named
values tries the ones BLIS tested. At most 5 are kept, evenly spread, so
with the twin's current value at most 6 are compared. A setting BLIS gives
no tested values for, a server count and a router setting get none: the
lead must name the value. The request then gives `change` {setting,
values} instead of a value, each one of the plan's values (anything else is
refused). It is one launch and one run (the rule's one simulator run per
finding still holds): BLIS runs the twin as it is, then the twin with each
value, with the same seeds, and the computed cost counts every one of
those runs. At prepare, a value the twin already has is the before run,
and a value `blis run --check` refuses is left out, with BLIS's message.
The first seed's Result of each value goes to `blis front`, which says
which values are on each front (throughput, interactivity and TTFT, in
pairs and all three) with a front score; Ascender gives it the workload's
lengths (`--context`), never the model's or chip's figures, so when BLIS's
own artifact lacks those it refuses and the sweep says so. `compare.json`
then holds each value's before and after on every goal, the front, and
the best value for the finding's goal (the best median over the seeds; a
value after which fewer requests complete is never the best; on a tie the
current value wins). When the finding's goal is waste, the best value is
the one that saves most preemptions among the values that keep every
judged goal met on every seed. A judged goal is a service goal the twin
meets on every seed before the change; the others are listed as not
tested and refuse no value. BLIS leaves a request's preemption count out
when it is 0, so a missing count is read as 0. With no judged goal, or
when no seed has requests to count both before and after, no value is
picked, and `best` says why. The answer must say that `blis front`'s scores only
rank the values tried in this run: that sentence is one of the run's
warnings, so the draft is refused until it carries it.

**Capacity questions.** Two changes are not a vLLM setting:

- **Load xk** (the lead's `setting` is `load`, or `load xk`): every
  5-minute window of the twin's traffic carries k times its requests,
  rounded to whole requests, with the prompt and output sizes kept.
  `sim_check` says yes (a k it is given must be a number above 0). The
  run needs the finding's twin and its traffic, as every run does:
  `ascender move-on` names `ascender sim twin --case ID --day D` and
  `ascender sim traffic --case ID --day D` before the launch. With no k in the plan, the run tries k = 1.2, 1.5 and 2 (the
  plan's `sim_candidates`; give them as `change.values`). Every run, today's
  load too, uses BLIS's settle detector (`--detectors settle`), which says
  whether the backlog of requests keeps growing (overloaded). It is one
  launch and one run, and the cost counts each run's own requests.
  `compare.json` holds each k against today's load on every goal, the
  settle verdicts, and `limit`: the first k where a goal the pool meets
  today is missed (its median over the seeds) or the twin overloads (more
  than half the seeds say so). Goals already missed today are listed apart,
  and overload marks no limit when the twin is overloaded at today's load
  already. A load where the twin can't tell is never taken as fine: the
  settle detector INCOMPLETE (BLIS says so for a heavy latency tail before
  it tests whether the backlog grows) or split, a goal with no value, or
  more requests left unfinished than today. Then the limit is "that k or
  lower", or "no limit is shown", with why (`limit.sure`, `limit.unsure`).
  The run's warning that the twin was checked at today's load only goes
  in the draft answer word for word (the draft is refused until it does).
- **One server fewer, or more** (`one server fewer`, `one decode server
  more`, ...): the instance run flag one down or up from the twin's count
  (or by more: `two decode servers fewer`). In a pool with prefill and decode servers, say which side (in the name,
  or the change's `role`). It takes no value. Before and after both run on
  the day's busiest 5-minute window only (the most requests by the pool's
  request counter over the whole saved day), with the hour before it as
  warm-up: its traffic is built from the saved series as the twin's is. The
  cost counts those requests. When the whole day can't be read, the run
  covers the busiest of the problem's windows instead. The run's warnings
  say which window ran, that no other did, and when the day's peak could
  not be read or the twin's check did not cover that window; the draft
  answer carries them word for word.

Both are bound to the plan like any change: the request's setting must be
the one the plan's `sim_check` row names (`load` and `load xk` are one
setting, and a server step whose row names no side covers either side),
and a k the plan names is the one the run sets. The same match binds a
round an exit started to its plan. A capacity lead may be a traffic or hardware lead, not
only a software-settings lead. A workload shape flag that the request rate
rose above its normal (the median of the 7 days before) points to "load".
A headroom flag that servers sit idle points to "one server fewer" only for
a role with room at its busiest time (below). When the pool's waste goal
keeps servers spare (`keep_spare`), the lead keeps them: with 1 kept it is
"two servers fewer", so a run that holds means one server can go and one
stays spare. There is no lead when the role has no server more than it
keeps. When the waste goal says `servers: fixed`, the number of servers may
not change: there is no "one server fewer" lead at all, and the question
says why. The finding's question names
these leads; they are leads only, and a flag never starts a run: a twin run
still needs its plan and its go. A peer-group flag is not a
"one server fewer" lead, whether the server is above or below its peers:
one server differing from its peers means load is uneven or that server
has a problem, not that a server is spare. Its question points to the
`router` check (left out for a pool with no router) and the `compare`
check instead, as suggestions only.

**Room at peak** (`ascender room --day D [--pool P] [--json]`,
`ascender/room.py`). Could each role lose one server at its busiest time?
For each role (prefill, decode, or all servers in a pool with no
prefill/decode split) it answers `room`, `no room` or `can't tell`, with the
numbers and the saved files behind it. It reads the stored day only, sends
nothing and writes nothing. The busiest time is the role's own: the
5 minutes with the most requests running on its servers, the length the
twin's "one server fewer" run covers. The answer names that window. With N
the most servers of the role at one time in it, it works out each number
as if the role had N - 1 servers:

- requests running per server, at most `load_max` (0.8) of the most one
  server of the role ran at one time that day;
- KV cache use per server, at most `kv_max` (0.8), since a server lost
  takes its cache space with it;
- requests waiting for capacity, at most `waiting_max` (0) at any step;
- preemptions in the window, at most `preemptions_max` (0);
- and every latency goal of the pool met, in the busiest hour where the
  goal check judged it, else over the day.

One of these over its level, or a role with one server, is `no room`.
Otherwise a number that could not be read is `can't tell`, and so is a
pool with no latency goal, or a window with fewer than `min_read` (0.9) of
its steps read: a missing input is never `room`. The levels are the owner's,
in the `room:` section of `windows.yaml` (`defaults:` and `pools:`, like
its `busy:` section; `window: 5m` sets the length), and the settings page
shows them. Only `room` leads to "one server fewer", for that role: the
finding's question names the lead when the check, on the newest stored day
of the finding's idle-server flags, says `room`, and says why not when no
role has room. It is a filter for what is worth testing; the twin run
still decides whether the goals hold with one server fewer.

Each day, a role with `room` also raises a flag (source `room`, one per
role, in `signals/<day>.json`); `no room` and `can't tell` raise none. The
flag is about waste, so the pool's waste key decides whether it opens a
finding, as for an open headroom entry. It is an idle-server flag, so its
finding gets the "one server fewer" lead. It only watches when the pool's
waste goal says `servers: fixed`, or keeps spare every server the role
could lose (`keep_spare`). To keep one role's flag only watching, list it
in `rules/watch-only.yaml` (`source: room`, `id: decode`).

**Checking the prediction after a real change.** At the verdict, a
finding with a finished `blis` run keeps its prediction (`prediction` in
the finding): the setting, the value (for a sweep, the value it picked) and
each goal's expected change with its range, from the run's
`compare.json`. With several runs, it keeps the newest one that can be
checked (a setting's run over a later load run), and lists the others.
Load xk is not checked this way: traffic is not a setting you change, so
the record says so. Once you say the change shipped, the tick looks for it
each day in the change watch's day files (`changes/<day>.json`): a change
to the pool's server workloads' args (a vLLM setting), their `replicas` (a
server count; in a pool with prefill and decode servers, only the side
the count is for), or the EPP's config (a router setting). The daily run
reads a day's config during the next day, so a change made on the
verdict's own day can show in the day before's file; that file is read
too. It reads the setting's value on that day and on the day it was
compared with: from the workload's vLLM args, the pool's running vLLM
pods, or the EPP's config. When the value changed to the predicted one,
it waits until 3 days wholly with the change have a saved goal check with
a value for each predicted goal, then compares them with 3 such days
before. The landing day and the day after it (when that day's config was
read, so the change may have been made on either), and any day between
two saved configs, are left out. With fewer than 3 such days before, it
ends as "too few days before" and compares nothing. For each goal it gives
the share the goal moved beside the predicted share: within the predicted
range, the same way but outside it, or the other way. The shares are compared, not
the values: the prediction is for the problem's windows, the goal check
for whole days. Every other change the watch saw for the pool in those
days, and any other vLLM arg the same edit changed, is listed as something
that may have moved the goals too. A change to another value is recorded
as "changed to another value", and nothing is compared. A change not seen
within 14 days after it shipped (or 3 days with it not saved within 14
days after it landed) ends as "not seen". The result goes in the finding
(`measured_gain.production`, which the report pairs with the predicted
gain; the follow-up's own check leaves it in place, unless the finding was
reopened since) and in one line of `sim/predictions.jsonl` in the
workspace. It reads saved data only, runs
no BLIS and needs no go. `ascender sim prediction --case ID [--day D]`
shows the prediction and its check (with `--day`, it runs the check as of
that day first).

**Moving to a new BLIS release.** Moving the pin (lock.json
`upstreams.blis`) is your step; no code edits the lock. Then run
`ascender sim recheck`. It reruns the check of every past study whose twin
files are kept, on the binary the lock pins now, one twin at a time, with
the old check's seeds. Each twin is scored against what its old check
measured on the day. The result goes beside the old one, never over it
(`twin/rechecks/<sha>/check.json`, with `old-check.json`, a copy of the old
check), and a line goes in `sim/checks.jsonl` (`recheck_of` names the old
check). Then `sim/rechecks/<sha>.json` shows each twin's level and shape
with the old binary and the new, and the change per pool. A twin whose
level rose by more than 1 point, whose shape fell by more than 0.02, whose
check no longer passes by the same tolerance, or that the new binary could
not run is "worse": a drop in accuracy, shown first. A smaller move is
shown but not counted, since a new binary nearly always moves the scores a
little. "The same tolerance" is your `guide.sim_tolerance` now, used on the
old scores too, so a check you passed by hand is not read as a drop; with
no tolerance set, only the level and shape count. A twin
whose files changed since its check, or whose check already used the new
binary, is skipped, with why. It holds the workspace's BLIS lock and runs
on this computer's CPU (no GPU, no money). Each twin takes about as long as
its first check did, so many twins can take hours. Stop it any time and
run it again to go on: twins already rechecked on this binary are not run
again.

Until you have seen the recheck and said yes, no question run uses the new
binary: `ascender sim check --case ID` and `ascender sim twin --case ID
--day D` refuse, `sim_check` gives no answer for a router setting (its
answer runs `blis run --check`), `ascender move-on` stops a rung 2 round before its pool
twin, its check and its run (a question for you), and the `blis` run's
validate refuses. Each names `ascender sim recheck`.
`ascender sim recheck --show` shows where the move stands and the newest
summary. Your yes is
`ascender sim recheck --approve CODE --who NAME --quote "yes CODE"`: CODE
is the summary's short code, and the quote is your own words, with the
code. It is recorded as a `blis-move-approved` event, and refused in an
unattended session and for anyone but a person. With no kept twin to
recheck, the recheck says so, and only your yes is needed. The
investigation doctor says "pin moved, recheck not done" until then. A move
is seen when a kept check or a line of `sim/checks.jsonl` names another
binary; a workspace that never ran a check has nothing to compare.

## Tests

One run, from the root of the checkout, runs every test: the runner and
the recorder, the shared core, and the three detectors.

```
python -m pytest -q
```

## Where the design and the plan are

The starter pages, for a first read, are in `docs/starter/` (open
`index.html`).

The overall design (`AscenderDesign.md`) and the implementation plan
(`AscenderImplementationPlan.md`) name the real cluster, so they are not in
this repo. They live in the cluster's private workspace, in its `docs/`
folder.

The workspace is the folder that holds `cluster.yaml`. Ascender finds it
through configuration: `--workspace PATH`, else `$ASCENDER_WORKSPACE`, else
the current folder if it holds a `cluster.yaml`. With none of these, a
command stops and lists the workspaces under `~/ascender-workspaces`; it
never picks one on its own, as that may not be the one you are looking at.

## Names

No file in this repo names a real cluster. The test data uses made-up
names. The link to the real names is the workspace's `name-map.yaml`;
`scripts/swap_names.py` swaps names either way and checks that a swap
changes nothing else.

No real value goes into the repo either: not the cluster's shape, its
measurements or the dates of its checks, and not a digest of any of them.
So that check is local. `scripts/check_no_real_values.py` reads the real
values from the workspace and searches the files given, or every tracked
file; it prints only the file, the line and the kind of value. Common data
center GPU names (such as an H100 or an A100, with or without the vendor,
size or form) are allowed: many clusters use the same few, and the code and
docs name them as examples. The script keeps that list itself, the same for
everyone. A GPU that is not on it is still found. Install it once per clone
as git's pre-push hook:

    .venv/bin/python scripts/check_no_real_values.py --install-hook
