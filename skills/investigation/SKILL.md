---
name: investigation
description: >-
  Answer a one-off engineering question about the repo you're in (e.g. llm-d,
  vLLM) with evidence someone else can check. Plans which methods fit
  (code reading, a Prometheus telemetry snapshot, Spotlights static or
  telemetry-driven discovery, a Nous campaign in the BLIS simulator, sim2real
  prep), pushes back when none fit, and writes an answer.json where every
  number or code citation points at a file that provably contains it. Use when
  asked to investigate a question, check whether a shipped default still
  holds, explain where/why something happens under load, or answer an
  opportunities row. Never launches anything without the owner's explicit go,
  or Ascender's own approval under the owner's standing rule.
license: Apache-2.0
compatibility: >-
  Designed for Claude Code or similar agents run from inside a git repo.
  Requires git and the Ascender clone's .venv (Python 3.11+, with PyYAML).
  Optional per method: kubectl or network access to Prometheus;
  spotlights-engine; Nous v2 and a BLIS apparatus; a sim2real checkout.
metadata:
  version: "3.0.0"
  runtime-version: "0.2.0"
---

# `investigation`

Answer a one-off question about the repo this session is in, with evidence
someone else can re-check.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone. Each `ascender` command below
means `<repo>/.venv/bin/ascender`, run from `<repo>`.

This skill works in the target repo, so find `<repo>` without leaving it:
do the `cd` in a subshell, for example
`(cd -P <this skill's folder>/../.. && pwd)`. Only the `ascender`
commands run from `<repo>`. Run every other command here from the
target repo, unless a step says otherwise.

## When to use

- The owner asks a one-off question about this repo ("does the 16-token block
  size still hold?", "where does the EPP spend its time under our traffic?").
- The owner asks to run an investigation, or to answer an opportunities row.
- The owner wants to check whether a shipped constant or default still holds.

## Hard gates

These override everything else in this file.

1. **Never launch without a go.** No Nous run/resume/reconfigure, Spotlights
   run, or telemetry capture unless the owner gave a go for *that* launch: in
   this conversation, or in an inbox answer they wrote themselves. Approving
   the plan is not a go for the launches in it. One go per launch. Never run
   `signal-pipeline` at all: it has no checked launch path (A17).
   **One exception: the owner's standing rule** (findings guide design,
   owner 2026-11-25). Only for a study of an Ascender finding, and only
   while the owner has turned the rule on (`ascender standing-rule show`
   lists the step): Ascender's own command `ascender case ask-launch`
   approves a simulator run (Nous in BLIS) under the cost limit in
   `cluster.yaml`, records it with source `standing-rule`, and starts it.
   You never approve it yourself; no runtime command takes that source.
   Over the limit, with no cost estimate, with no limit set, or for a
   second run of the same finding, the owner's go is needed as before. A
   Spotlights run is not on the rule's list: it always needs the owner's
   go. A capture under the rule: step 3. Never turn the rule on or off:
   only the owner does that, in a session they are in. With the rule off
   (the default), this gate holds with no exception.
2. **Governed launches go through the runtime only.** Nous and Spotlights
   static launch only via the runtime,
   `python -m ascender.investigation.runtime` (submit → prepare → approve →
   launch). Never call `nous run`/`nous resume` or `spotlights-engine`
   yourself. Run `approve` or `reconcile` only right after the owner's
   explicit go in chat for *that* card, quoting the owner's reply and the
   card's short code. The go must name the card's ID, and `--who` gives the
   owner's name. For a card in the inbox, `approve --source inbox` reads the
   owner's answer file itself. Never write or edit an inbox answer file.
   Never infer a go or carry one over.
3. **Read-only over engine state.** Never edit a running or finished Nous work
   dir or Spotlights run dir. Never re-run a simulator job to "fix" a result.
   Never tune anything after seeing results.
4. **Show before writing.** Nothing is written into a study's `final/` until
   the owner has seen the draft.
5. **Unattended means no go.** If `ASCENDER_UNATTENDED` is set, nobody is watching: never approve from
   chat, reconcile, file an issue or accept a rung 3 go (the runtime
   refuses anyway; an issue go and a rung 3 go are refused even from the
   inbox: rung 3 needs someone present), and never clear or change the
   flag. Never capture either, unless the owner's standing rule covers
   capture (step 3): `capture_prom.py` checks the rule itself and refuses
   otherwise. Prepare, put the card in the owner's inbox (`inbox-item`;
   for an Ascender finding, `ascender case ask-launch`, gate 1), and stop.
   Leave a rung 3 go in the inbox as it is for an attended session.
   Approve only from an inbox answer the owner wrote; launch only a go the
   owner already gave, in chat or in the inbox, or a simulator run
   Ascender's own commands approved under the standing rule (gate 1),
   while the rule still covers launches. Detail:
   `references/runtime-protocol.md`.

Close to gates: never change the question mid-study without the owner, and
report negative results as results.

**The owner speaks plain language; you write every structured input.** Never
ask the owner for JSON, YAML, a file path to a request, a sha256, a commit, a
module name or a run id. Derive them: the commit and repo from git, engine and
apparatus facts from `python -m ascender.investigation.doctor --json`, binary sha256 and catalog commit by
hashing and reading the apparatus, module names from the tree, ids you make
up. Model ids come from the machine config's `models` key; if one is
missing, ask in plain words ("which model should Nous's session use?") and
offer to save the answer there. Ask the owner only for real decisions (the
question, the arms, a go), never for fields. The approval card is how the
owner reviews what you wrote.

## Where things live

- **Tools, references and assets:** every tool is a Python module of
  Ascender. Run it with the clone's own Python, `<repo>/.venv/bin/python -m`,
  for example `<repo>/.venv/bin/python -m ascender.investigation.doctor --json`.
  Each `python -m` in this file and in its `references/` files means
  `<repo>/.venv/bin/python -m`. Never run a tool by its file path. doctor
  and `new_study` (`--slug`, `--commit-guard`) look at the git repo of the
  folder they run in, so run them from the target repo, still with
  `<repo>/.venv/bin/python`. `RT` below means
  `python -m ascender.investigation.runtime --study <study>`.
  The `references/…` and `assets/…` paths in this file are in this skill's
  folder (`<repo>/skills/investigation/`), never in the target repo.
- **Target repo:** the checkout in the study's `study.json`, else
  `git rev-parse --show-toplevel` of the session.
- **Study:** `<target>/investigations/<slug>/` (small, portable text), or
  anywhere with `python -m ascender.investigation.new_study --location DIR
  --target CHECKOUT`: the study
  then has a `study.json` naming its repo, checkout and runs dir, and every
  script reads that file instead of git (`references/method-plan.md`).
- **Runs dir:** `<workspace>/runs/<repo-name>/<slug>/`, in the Ascender
  workspace (`$ASCENDER_WORKSPACE`), outside the repo and never committed.
  Heavy engine output goes there.
- **Config:** per repo `investigations/config.yaml` (or
  `~/.config/investigation/repos/<repo-name>.yaml` in untracked mode); per machine
  `~/.config/investigation/config.yaml` (engine checkouts, BLIS apparatus
  root, runs dir, default `models` ids). Template: `assets/config.yaml.tmpl`.
- **Committing:** before any commit that touches `investigations/`, run
  `python -m ascender.investigation.new_study --commit-guard`. It refuses when the
  branch's push remote is upstream. Never add `investigations/` to an upstream PR.

## The steps (0–9)

### 0. Preflight

**List every approval first.** When the session picks up a study that has a
runtime DB, run `RT approvals` and show the owner the
whole list: each approval, who gave it, from chat or the inbox, and what it
launched (including any launch made while unattended). If the owner does
not recognise one, stop and say so.

Run `python -m ascender.investigation.doctor --json` (add `--offline` without
network). Read `methods`: the plan may only pick methods with
`available: true`, and it lists the others with doctor's reason. Relay any
pin/version warnings to the owner. Detail: `references/method-plan.md`.

### 1. Intake

Scaffold with `python -m ascender.investigation.new_study --slug <slug> --question "…"`
(first study in a repo: add `--tracking fork|untracked` after asking the
owner). Fill `question.md`: the question, where it came from, the falsifiable
form ("this is wrong if…"), the baseline (usually the shipped default,
"B-ship"), and whether it is **qualitative** or **quantitative**. First grep
earlier `investigations/` and Nous `principles.json` files under the runs dir
for prior learnings. Detail: `references/method-plan.md`.

### 2. Method plan — GATE

Write `plan.md`, a **provisional method outline**: methods chosen, why each
and why not the others, a likely order, cost and time, claim kinds, pushback.
It starts with `## In plain words`: four lines for the owner, in everyday
words (what we want to find out, what it affects, what it costs, what you
suggest), with no method names, metric names, IDs or hashes. The go card
shows them first.
Then `## What we know`: facts only, each with its file. For an Ascender
finding, `ascender move-on` names the `floor` step before this one. Run
`ascender case floor ID` yourself (it needs no go). Then the study holds
its `floor.json`: when it started, every server or some, and what
changed. Start from those facts. Then `## Where to look
and why`: your own plan for where to look, and why (step 5 names the
toolbox). For an Ascender finding, record the same places as the
finding's leads list: `ascender case leads ID --file F` (the fields are in
`references/leads.md`, section 4). The list lives with the finding, not in
`plan.md`, and carries over to the next round. The first list covers at
least two kinds of cause, unless a fact already rules the others out.
At rung 1, the plan's `## Case ledger` names `methods` and `loop_limits`,
so its go covers the cheap loop (step 5).
A lead may name what an exit needs (step 5, "The exits"): `setting`, the
one setting a software-settings lead would change, and `module` and
`look_for`, the folder or file in the checkout a code lead points at and
what to look for there. A round that an exit started (`ascender case
escalate`) is planned at the exit's rung, with the same question and leads:
`ascender move-on` names what the exit found (`exits/round-N-TO.json` in the
study). Its plan names the exit's setting in `sim_check` (rung 2) or
`rung3_case` (rung 3), or `spotlights-static` in `methods` (Spotlights);
`ascender case plan` refuses one that doesn't.
It is revised after every result in its `## Step log`. Pushing back is
allowed and can end the study here: unfalsifiable as posed, data we can't
get, already answered, or a pure lookup. BLIS-unrepresentable questions
exclude `nous-blis`; they never get approximated. Ask `python -m ascender.investigation.sim_check` whether
the simulator can model the setting before picking a rung. **Show the plan and wait
for approval.** Approving it grants no launch. To record that go, `RT go-card
--kind plan --subject plan.md` gives its card and code and `RT go-check`
checks the reply (it keeps no memory). Detail:
`references/method-plan.md`, `references/runtime-protocol.md`.

### 3. Telemetry (optional; its own go)

**Legacy gate, not runtime-enforced** (until the runtime governs captures).
Recommend a window in absolute RFC 3339 times, get a go, then capture a
frozen snapshot with `python -m ascender.investigation.capture_prom` into `telemetry/<id>/`.
**Under the owner's standing rule** (findings guide design, owner
2026-11-25): when `ascender standing-rule show` says the rule is on and
lists capture, a read-only capture for a study of an Ascender finding,
inside the workspace, needs no separate go, also unattended. Still choose
the window and say what you captured. Unattended, `capture_prom.py` checks
the rule itself, and refuses a study outside the workspace. Otherwise the
capture's own go comes first, as above. A live
endpoint is never evidence. Tokens come from an env var only and are never
echoed. Data already in an Ascender snapshot is cited where it is (its absolute
path under the workspace's `snapshots/<day>/`): nothing new is read, nothing
is copied, and it needs no capture go; the validator checks the file against
the snapshot's `snapshot.json`.
Detail: `references/telemetry.md`.

### 4. Run methods — GATE per launch

**Nous and Spotlights static** go through the runtime, one step at a time:
write an `experiment-request` JSON, `RT submit`, `RT prepare`,
**paste the approval card verbatim into your reply** and wait (for an
Ascender finding under the standing rule, see gate 1). On the owner's
go naming the card's ID and short code, `RT approve … --source chat --who "…"
--quote "…"`, then `launch`, then `status`. When nobody is in the
chat, `RT inbox-item <prep-id> --inbox DIR` puts the card in the
owner's inbox instead; after they answer it, `RT approve <prep-id> --source
inbox`. (`--source ui` is only for the owner's local page, `ascender ui`;
never run it yourself.) One request, one card, one go per launch. For
Nous, you describe the experiment and lock the tool (BLIS binary path and
sha256, catalog commit); the adapter renders `campaign.yaml`, and Nous
designs, calibrates and runs the experiments itself. Don't pre-build configs,
workloads or a driver. Detail: `references/runtime-protocol.md`,
`references/nous-blis.md`, `references/spotlights.md`.

For an Ascender finding, a Spotlights run or a simulator run comes from an
exit of a rung 1 study (step 5, "The exits"): a new round whose plan names
it. Write the request from the exit's file (`exits/round-N-TO.json`: the
lead, its module and what to look for, or its setting). A Spotlights run's
go always asks the owner, and so does its round's plan, also with the
standing rule on. A first simulator run under the cost limit is approved
under the rule when it covers launches (gate 1).

**Spotlights telemetry-driven** (`signal-pipeline`) is unavailable: it has no
checked launch path (A17). Plan static Spotlights instead. Spotlights output
goes to the runs dir; the study keeps only what it cites.

### 5. Collect, record, decide

Runtime launches: `RT collect <inv-id>`, then `RT result <inv-id>` (add `--outcome … --explanation …` for your verdict; the runtime
never infers one). Legacy paths: `python -m ascender.investigation.collect_spotlights`
(`spotlights`), `python -m ascender.investigation.collect_telemetry` (`telemetry`). All are
read-only and merge their own key into `collection.json`. After each result,
add a `## Step log` entry to `plan.md` (interpretation, remaining
uncertainty, next step or stopping reason, expected information gain,
limits). Then stop, ask the owner, or propose one next step as a new request
with its own card and go. Nothing chains automatically, and stopping needs
no launch. Start the answer from the drafted claims, keeping only each claim's five contract keys
(`id, metric, value, condition, evidence`) and dropping draft-only fields such
as `verified` and `candidate_id`. Detail: `references/answer-contract.md`.

**Free reads are done, never offered.** A free read costs nothing and
needs no go: the saved snapshot data (`snapshots/<day>/`), the workspace's
records, and code at any version you can fetch. For an Ascender finding,
`ascender case checkout ID --repo R --commit C` makes a second checkout at
another commit (say, the router version another day ran), fetched the way
Open fetches. Do every free read before you ask anyone, and never offer
one to the owner as a choice or a question.

**The three kinds of ask.** When you must ask, know which kind it is:

- a **fact** only a person knows (a change nobody recorded, a target):
  `ascender case ask-value ID --key K --question Q --why W [--lead N]`, or
  `ask-try-again ... [--lead N]` at the verdict (`--lead N` is needed for
  `ask-value` when the finding has a leads list);
- a **go** for a costly step: its go card, as above;
- a **setup fix**: a step you can't do until something on the host or in
  its access changes (the metrics key is not in the session, a tool is
  missing, a login ran out). It is never a question. `ascender preflight`
  says what is ready, and never reads the key. For an Ascender finding,
  record it with `ascender case ask-setup ID --need N --why W` (N is
  `capture`, `log-read` or `code-fetch`; for `capture`, add `--token-env
  VAR`, the env var your capture reads the key from). It writes one setup
  item for the owner, and the finding waits until the preflight says it is
  ready; then it goes on by itself. When the step itself was refused (a
  key or login that ran out, or a permission the account lacks), the
  preflight can't see it: add `--seen "<the step's error line>"`, and the
  wait ends once the owner answers `fixed`. Data no tool collects (the preflight lists it) is
  not a setup fix: say in the answer that it was not collected.

**The toolbox, for an Ascender finding.** Besides doing the free reads
yourself, you may run `ascender case check ID --tool T` (run from
`<repo>`), with T one of:

- `load-and-mix`: did load, prompt length, reply length, new (uncached)
  prompt text, or one sender's or tier's share change?
- `router`: did work spread less evenly over the servers?
- `measurement`: did what is counted change (the routers in use, the
  saved metric names, what was not saved, gaps)?
- `compare`: any saved series, these servers against those, or these
  hours or days against those (`--metric M`, and `--servers`, `--hours`
  or `--against-day`).

Each check does the math and writes `checks/<n>-<tool>.json` in the
study. Each fact in it names its file and field, and the file passes the
answer validator, so a claim can cite it as it is. None of them names a
cause. You pick what to run, if anything, from what the floor and your
own reading show: it is a help, not a list to work through, and not a
fence. `references/leads.md` says where people usually look for each kind
of symptom. Write each check, and what it found, in the step log.

**The leads list, for an Ascender finding.** After each check, update the
list: `ascender case leads ID --file F`, with `after` saying which step
it follows and what it found. Change a lead's state; never drop one. A
lead is ruled in or out only with `evidence`: the file that holds it and
the value in it, checked as an answer's claim is. A ruled-out lead comes
back only with evidence it has not cited yet. A lead you can't check from
here is `blocked`: `day-not-saved` (with `days`) makes the finding wait
for the snapshot, and `needs-setup` (with `need`) writes the setup item,
as `ask-setup` does. A finding waits for one setup fix at a time: once
that wait ends, send the list again (the same list is fine), and the
update asks for the next fix. The owner may pin a lead to the top or veto
one: keep their marks as they are.

**The cheap loop, in a rung 1 study of an Ascender finding.** Inside one
study, do the cheap steps one at a time, and change your mind as the
facts come in. The plan's case ledger names the methods the loop may use
(`methods`: `saved-data`, `code-reading`, and `telemetry-snapshot` for a
capture) and its limits (`loop_limits: {steps: N, captures: N}`, at most
what `ascender standing-rule show` gives). Then the plan's go covers the
loop. With no `methods` and `loop_limits`, or a limit of 0, there is no
loop: do the study as before. Each turn:

1. Take the lead `ascender move-on` names ("next lead: lead N"): the top
   open lead you may run. Saved data and code always; a capture only when
   the standing rule covers capture and the preflight says capture is
   ready. Run that lead, not another: a step that names a different lead
   is refused. A lead the owner pinned comes first.
2. Run it: read the saved data or the code, or run a toolbox check, or
   capture with the capture tool. A lead you add now goes in as `open`
   and says what it would show either way; a later step runs it.
3. Send the leads list with `"ran": N` and `after` (what the step found),
   citing each new fact's file: `ascender case leads ID --file F`. Ascender
   counts the step and adds it to the plan's step log. Don't write that
   entry yourself. Only a loop step rules a lead in or out, sets one
   aside, or cites a new fact: without `"ran"`, an update may only add
   open leads or mark leads blocked.

The loop stops, and `ascender move-on` says why, when:

- a lead is ruled in: draft the answer from it (step 6);
- no lead you may run is left: mark the open leads you can't run as
  `blocked` (`needs-setup` with `need: capture` when capture is not
  ready; that writes the setup item, and the finding goes on by itself
  once it is fixed), then draft the answer from what the leads found;
- it reaches a limit: the most steps in the study, the most captures for
  the finding, or a step that cited no new fact. Draft the answer from
  what the leads found.

The question and the plan's scope don't change mid-study: everything
above `## Step log`, and the case ledger block, stays as approved. A loop
step is refused when they changed. A step that needs a method the plan
did not name (Spotlights, a simulator run) needs a new round, with a new
plan and its own go.

**The exits, for an Ascender finding.** When the loop stops and no lead is
ruled in, leave by one of these. Ascender checks each one first, and a
refusal says which condition is missing:

- **Ask the owner a fact** (`ascender case ask-value ID --key K --question
  Q --why W --lead N`, or `ask-try-again` at the verdict). Only once every
  lead is ruled in, ruled out, set aside or blocked, no lead you may run is
  open, and lead N is `blocked: needs-person`: only a person knows it.
  If the loop stopped at a limit, mark each cheap lead it did not run
  `blocked: needs-go`, with why: only a new round can run it (the owner's
  try-again). The item shows the list, what each step found, and the leads
  not run in this round.
- **Spotlights** (`ascender case escalate ID --to spotlights --lead N`).
  Only once the traffic, hardware, software-settings and measurement leads
  are ruled out or blocked, lead N is a code lead whose `module` is in the
  checkout and says what to look for (`look_for`), and doctor says
  Spotlights is available. Its round's plan and its run always wait for
  the owner's go. After the plan's go, the round's run is the search:
  write the Spotlights request from the exit's file, submit and prepare
  it (step 4), then `ascender case ask-launch ID --prep P`.
- **A simulator run** (`--to simulator --lead N --measured F --value V`).
  Only once lead N is a software-settings lead that names one `setting`,
  `sim_check` says yes for it, F (a saved snapshot file, the floor's or a
  check's file, or a capture) holds the value that shows the problem was
  measured on the cluster, and the finding has a goal. The new round is at
  rung 2.
- **Can't model it**: `sim_check` says no or not established. Then a
  rung 3 hand-off (`--to rung3 --lead N --rung3-case F`) if its check
  passes (step 8). Otherwise `ascender case untested ID --lead N`: the
  answer names the idea as untested, with the reason, for the operators.
  The draft is refused until it names the setting.

An escalation sets the round aside and starts a new one at its rung, back
at plan, with the same question and the same leads. The same exit can't
start again from the round it started. If the owner sends that round's
plan back, the new plan follows the owner's note; it need not match the
exit any more.

### 6. Answer — GATE

Draft `draft/answer.json` with exactly `{answer, deliverable, repro, claims}`.
Every number in the prose is a claim. Code citations are allowed only for
qualitative questions. A Spotlights estimate is never a claim value. Show the
draft to the owner and set `python -m ascender.investigation.study_status --study <study>
set draft_review`. Get their go with `RT go-card --kind draft --subject
<study>/draft/answer.json` (add `--inbox DIR --header case_id=CASE` for an
inbox item), then record it with `python -m ascender.investigation.finalize_answer --study <study>
--record-go --case CASE`
(`--item ITEM`, or `--quote "<reply>" --who NAME`). That runs G3's check and
records the go as used, once, for that Ascender finding (the `--case` ID), in
the study's runtime database (an inbox item must name the finding). `python -m ascender.investigation.finalize_answer --study <study>` then
copies the draft to `final/answer.json`; it refuses without a go recorded for the
draft's hash, or when G3's check no longer passes for it. A study made before
the go record keeps its review record in `reviews/`, which still counts for a
go given before then.
Older studies that wrote `final/answer.json` after showing the draft still
validate. Detail: `references/answer-contract.md` (see "Evidence kinds (v2)").

**Study state.** `python -m ascender.investigation.study_status` records where a study is:
planning, running, draft_review, answered, pushback, no_answer, denied. Set
it as the study moves; an ending (pushback, no_answer, denied) needs a reason.

### 7. Validate

`python -m ascender.investigation.validate_answer <study>/final/answer.json`, plus
`--check-citations [--repo NAME=PATH]` when there are code citations. It must
exit 0. Fix the claims, never the validator, and never rerun the experiment
because validation failed. For runtime launches, run `RT result <inv-id>`
again so the result record carries the passing validation. Detail:
`references/answer-contract.md`.

### 8. sim2real prep (optional)

After a Nous win, if the owner wants a path to a real validation, prepare
(never deploy) a bundle under `sim2real/`: algorithm bootstrap or `--byo`
knob overlay, plus the printed register command. A config-only finding may get
a rung 3 hand-off without a simulator win only when
`python -m ascender.investigation.sim2real_handoff check` passes its five evidence checks; the
hand-off needs its own go, with the cost shown. For an Ascender finding,
this is the "can't model it" exit (step 5): when `sim_check` says no or not
established for the lead's setting, `ascender case escalate ID --to rung3
--lead N --rung3-case F` runs that check on F and, if it passes, starts a
rung 3 round. If it does not pass, name the idea as untested instead
(`ascender case untested ID --lead N`), with the reason. Results come back with
`python -m ascender.investigation.import_sim2real` into a follow-up study. Detail:
`references/sim2real.md`.

### 9. Hand-score

`new_study.py` already put `hand-score.md` in the study. Walk the owner
through the items (including "was the method plan right in hindsight?") and
record their scores, then write them for programs with
`python -m ascender.investigation.hand_score --study <study> --from-md --by
<owner>`. Detail:
`references/hand-scoring.md`.

## What this skill will never do

- Launch, resume or reconfigure Nous, Spotlights, or a telemetry capture
  without an explicit go for that launch, or Ascender's own approval under
  the owner's standing rule (gate 1, step 3).
- Approve anything under the standing rule itself, or turn the rule on or
  off. Only Ascender's commands approve under it; only the owner turns it
  on or off.
- Run signal-pipeline, at any stage.
- Write or edit an inbox answer file. Only the owner writes those.
- Launch Nous or Spotlights static around the runtime, or chain one method's
  result into another launch without a new request and a new go.
- Deploy anything (sim2real deploy, Tekton).
- Edit anything inside a Nous work dir, a Spotlights run dir, or the BLIS
  apparatus.
- Cite a live endpoint, or invent, round, or estimate a value that isn't in an
  evidence file.
- Echo or write a token or credential.
- Commit `investigations/` to an upstream remote or an upstream PR.
- Change the question mid-study without the owner.
- Report only good news.
