# Runtime protocol: governed launches (steps 4–5)

Read this before any Nous, Spotlights static or `blis` launch. Those
methods launch **only** through the runtime,
`python -m ascender.investigation.runtime`, never by calling the engine.
Telemetry capture (`capture_prom.py`) is **legacy**: it keeps its own go
from the owner and is not runtime-enforced (owner decision D10; see
`telemetry.md`, which also says when the owner's standing rule covers a
capture instead). The telemetry-driven Spotlights path (`signal-pipeline`) has
no launch path at all (owner decision A17; see `spotlights.md`).

Paths below:

- `RT` = `python -m ascender.investigation.runtime --study $STUDY`. Like every
  tool here, it runs with `python -m`, never by file path (SKILL.md, "Where
  things live").
- `$STUDY`: `<target>/investigations/<slug>/`, or a study made outside the
  checkout with `python -m ascender.investigation.new_study --location --target` (it has a `study.json`).
- `$RUNS`: `<workspace>/runs/<repo-name>/<slug>/` (doctor prints `runs.root`);
  for a `study.json` study, its `runs_dir`.

With a `study.json`, `RT` reads the repo, the checkout and the runs dir from
that file, never from git. `prepare` uses the checkout it names and refuses
`--target` pointing anywhere else. The checkout's path is part of the
approved material: move it between `prepare` and `launch` and the launch is
refused. `collect` and `result` still work after the checkout is removed
(Spotlights citations then need another checkout of the repo, from the
machine config's `repos:`). Check with
`python -m ascender.checkouts --checkout <path>` before removing one; groundwork never creates or removes checkouts.

## What the runtime is, and is not

It records requests, prepares an exact invocation, binds the owner's go to
that invocation's digest, launches it once, tracks it, and collects its
output read-only. It is **not a sandbox**. It enforces rules on requests sent
through it. It cannot stop a process that bypasses it, and the engines it
runs have their own powers (Nous runs its own agent session with
`bypassPermissions`). The trust boundary is: the owner trusts the engines at
the pinned versions, and the runtime makes sure only the approved invocation
of them starts.

State lives in `$RUNS/.runtime/` (`runtime.sqlite3`, `prepared/<prep-id>/`,
`logs/`). That DB is the only authority. `$STUDY/runtime/` holds review
copies (`RT export`); copying them grants nothing. A copy of a study
**without** a `study.json` finds no DB, so it can launch nothing. A copy of a
study **with** a `study.json` points at the same DB as the original
(decision A18): it sees the same requests and approvals. Each approval is
still tied to one exact preparation and is used once, so the copy can't
launch anything twice.

## The flow

```
submit → prepare → paste card in chat → owner's go naming the card's ID and short code
       → approve --source chat → launch → status → collect → result
submit → prepare → inbox-item → owner writes the answer file
       → approve --source inbox → launch → status → collect → result
```

1. **Write the request yourself** as an `ains.experiment-request/v1` JSON
   file in the study, from the owner's plain-language question and the
   agreed plan (shape below; examples in `runtime-schemas/examples/`). The
   owner never writes or edits it; see "Where each field comes from". `RT submit <file>`
   validates and records it and prints a receipt. Same id + same payload
   returns the same receipt; same id + different payload is a `conflict`.
   A receipt grants nothing.
2. **`RT prepare <work-id>`** runs the adapter's checks (engine sha == pin,
   semantics, apparatus locks, collisions, clean tree at the request's
   commit) and writes the exact argv and inputs, read-only, under
   `prepared/<prep-id>/`. It prints the **approval card** (at most 6000 bytes,
   also at `prepared/<prep-id>/card.md`). A refusal lists its reasons; fix the
   request (a new revision) and prepare again.
3. **Paste the card verbatim into your own reply.** Tool output is not
   reliably shown to the owner. Then stop and wait.
4. **The owner's go.** Only an explicit go in chat for *that* card, naming
   its ID (`prep-…`) and quoting its short code, counts. Then, and only then:
   `RT approve <prep-id> --code <short> --source chat --who "<owner's name>" --quote "<owner's reply, verbatim>"`.
   The quote must contain the short code and the card's ID: a repeat of a
   request has the same short code, so the code alone can't tell an old go
   from a new one. If you don't know the owner's name, ask once in plain
   words. Never infer a go, never carry one over from an earlier card or
   from plan approval. When the owner is not in the chat, use the inbox
   instead (next section).

   **From the owner's local page.** Ascender's page (`ascender ui`) can give
   the go too: one click on that one card, then Confirm, with no code to
   type (findings guide design, owner 2026-11-25). Only the owner can open
   the page (this machine, its secret token), so the click is the yes. The
   page takes the item's own short code from the item file it was built
   from, and records the go with `--source ui` and the owner's name; the
   runtime checks the code against the preparation, as for chat, and the go
   is used once. The text need not name the card's ID: the form is bound to
   one card. An agent never runs `--source ui`; it is the page's alone.
5. **`RT launch <prep-id>`** revalidates everything (digest, versions, inputs,
   HEAD, clean tree, env), consumes the approval and reserves the invocation
   in one transaction, starts a detached supervisor, and returns at once with
   an `inv-id`.
6. **`RT status <inv-id>`** every 20–30 minutes. It reconciles with native
   state and prints the lifecycle state. Never read engine output to "help"
   it along, and never edit an engine directory.
7. **`RT collect <inv-id>`** once terminal: read-only, retryable, never
   reruns anything.
8. **`RT result <inv-id> [--answer FILE] [--outcome C --explanation T]`**
   builds and exports `ains.experiment-result/v1` to
   `$STUDY/runtime/results/<inv-id>.json`.

Three more subcommands exist at any point in the flow, all read-only:

- **`RT approvals [--json]`** lists every approval in the study: when, who,
  from chat or the inbox, its short code, and what it led to (the
  invocation, its state, and whether it was launched while unattended).
  **Run it at the start of every session that picks up a study, and show
  the owner the list,** so a go they did not give is visible. Approvals
  made before the runtime recorded who say so.

- **`RT show <id> [--json]`** prints a work item, preparation, invocation or
  message by id (a work id shows its messages, preparations, invocations and
  events; `--json` prints the whole record). A truncated approval card names
  it for the full preparation record.
- **`RT export [--out DIR]`** rewrites `$STUDY/runtime/` review copies from
  the DB (all requests, preparations, approvals, invocations and results;
  `--out DIR` writes elsewhere). `result` and `export` write the same
  review-copy tree; hand edits there are overwritten, never trusted.

Then record the step in `plan.md`'s `## Step log` (below) and stop. The
runtime never chains: a result never starts anything. Any further launch is
a new request, a new preparation, a new card and a new go.

## A go from the inbox (G2)

The owner can answer an approval card later, from their own editor, with
nobody in a chat. The inbox is a folder the owner reads (for Ascender:
`<workspace>/inbox/`).

1. **`RT inbox-item <prep-id> --inbox DIR [--header KEY=VALUE ...]`**
   writes `DIR/<item-id>.md`: a short header (`schema: "inbox-item/1"`,
   the item ID, `kind: "launch-approval"`, the short code, the answer
   file's path, and any `--header` fields such as a finding's `case_id`), then the
   card exactly as `prepare` wrote it, then a blank answer block. It keeps
   a read-only copy beside the DB. Safe to run twice: a preparation has one
   item; a lost item file is written again, a changed one is refused. It
   never writes in `DIR/answers/`.
2. **The owner writes `DIR/answers/<item-id>.yaml`**, and only the owner.
   No agent may write or edit it:

   ```yaml
   item: <item-id>
   choice: go
   code: <the card's short code>
   who: <the owner's name>
   note: <optional>
   ```

   Only these keys, one `key: value` per line; every value is read as text.
   `choice: no` (or no file) approves nothing.
3. **`RT approve <prep-id> --source inbox`** (no `--code`, `--quote` or
   `--who`: they come from the answer). The runtime finds both files from
   its own records, so the command names no path. It accepts only if the
   item file is byte for byte what it wrote, the answer is a go for that
   item with the card's short code and a name, neither file is a symlink,
   and the same answer was not used before. It keeps a read-only copy of
   the answer and records it as the approval's quote, with source `inbox`
   and the owner's name.
4. Then `RT launch` as usual. An unattended session may do steps 1, 3 and
   4 (owner decision A2). It may also launch a go the owner gave earlier in
   chat (owner decision Q4, 2026-11-23). It does nothing else that needs a
   go.

## Approvals that are not launches (G3)

A plan approval, a draft answer becoming final, filing an issue, and a
rung 3 hand-off (`rung3`, G6; the subject is `sim2real/handoff.json`) are
not launches, but they get the same card, short code and answer format,
checked by one command:

- **`RT go-card --kind plan|draft|issue|rung3 --subject FILE [--name N]`** prints
  the card for that exact file: its kind, what a go does, the file's digest
  and the short code. With `--inbox DIR [--header KEY=VALUE ...]` it writes
  the card as an inbox item instead (`kind: "plan-approval"` and so on);
  the owner answers it exactly as for a launch.
- **`RT go-check --kind K --subject FILE (--item ITEM | --quote "<reply>" --who NAME)`**
  checks the go: the item is unchanged down to the last character, the
  answer is a go for that item with the card's code and a name (or the chat
  reply contains the code). It prints the facts to record: kind, who,
  source, code, the file's digest, the item ID and the answer's digest.

The kind is part of the code: it is the first 12 hex digits of
sha256(`ains.approval/<kind>`, a newline, the file's digest). A launch's
code is its material digest's own short code. So a plan's code never
approves a launch, and a draft's code never approves a plan. If the file
changes, so does the code.

These two commands are stateless: they open no database and keep no
memory. The same good answer passes every time it is checked. Using a go
is a separate step that writes its one record: a row in the study's
runtime database (`<repo>/ascender/investigation/runtime/goes.py`, table `goes`),
naming the finding (`case_id`), the action, who and source. Its key is
unique, so one insert decides "used once"; a go already used for any
finding in the workspace is refused, and an inbox item must name the one
finding it is used for. `finalize_answer --record-go --case` and
`sim2real_handoff record-go --case` use a go this way; Ascender's own
finding steps do it in process. Unattended, a chat
go is refused for every kind, and so is any go to file an issue or for a
rung 3 hand-off, even from the inbox: rung 3 needs someone present (owner
decision, 2026-11-24). The refusal comes before the item is read, so the
go stays in the inbox, unused, for an attended session.

## Requests

Envelope: `schema`, `message_id`, `work_id`, `revision` (a new revision
supersedes the work's request and any unapproved preparation of it),
`target{repo_name, commit}`, `artifacts[]`. Body: `capability`, `question`,
`task_type`, `objective` (text), `baseline?`, `hypothesis?`, `locks{}`,
`limits{}`, `semantics{}`, `next_step?`, `repeat_of?` + `repeat_reason?`.
Missing fields are refused, never inferred. Unknown fields are refused.

| Capability | Required `semantics` | Required elsewhere |
|---|---|---|
| `nous` | `target_system{description, name?}` (all domain context), `models.session`, `objective{metric, direction: increase\|decrease}`, `blis{knobs[], limitations[]?}`. Optional: `experiment_commands`, `task_limits{max_runs}`, `locked_workload`, `min_improvement`, `stall_iterations`, `effort`, `session_scope`, `secrets`, `run_id` (8–100 chars, the only non-material key) | `limits.max_iterations`; `locks.blis_binary`, `locks.blis_binary_sha256` (rendered verbatim as `locked_parameters`) |
| `spotlights-static` | `include[]` (slash-form module names that exist at the commit), `models{claude, codex}` (both always passed). Optional: `hints[]`, `repo_url`, `secrets` | non-blank `objective`; `limits.max_cost_usd` is advisory |
| `blis` | `case` (the finding's ID: its study holds the pool twin), `change{setting, value, role?}` (the one change: a setting sim_check says yes to, its value, and `role` prefill, decode or colocated for one side of a split pool), `workspace` (the workspace folder, absolute; the only non-material key) | `locks` empty or `{blis_binary_sha256}` (the lock's); `limits` empty: the seeds and each seed's timeout are fixed |

### Where each field comes from

| Field | Source |
|---|---|
| `message_id`, `work_id`, `revision`, `semantics.run_id` | you make them up (long, unique; `revision` 1, then +1 per change) |
| `target.repo_name`, `target.commit` | `doctor.py --json` repo block / `git rev-parse HEAD` |
| `question`, `task_type`, `objective`, `baseline`, `hypothesis` | `question.md` and the approved `plan.md` |
| `semantics.target_system.description`, `blis.knobs`, `objective{metric, direction}` | you write them from the plan (`nous-blis.md`) |
| `locks.blis_binary`, `.blis_binary_sha256` | the pinned binary under `blis_apparatus_root` (`references/upstreams/lock.json` names its file): `shasum -a 256` |
| `semantics.include` (Spotlights) | module dirs at the commit, from the plan |
| `semantics.models.session` (Nous), `semantics.models{claude, codex}` (Spotlights) | machine config `models: {nous_session, spotlights_claude, spotlights_codex}`; if absent, ask the owner in plain words and offer to save it |
| `limits` | the plan's cost/size section; keep them small unless the owner said otherwise |
| `next_step` | the latest `plan.md` step-log entry |
| `semantics.secrets` | names of env vars the engine needs as credentials, e.g. `OPENAI_API_KEY` (see below) |
| `semantics.case`, `.change`, `.workspace` (`blis`) | the finding's ID, the plan's `sim_check` entry (its setting and value), and the workspace folder |

Every `blis.knobs` entry must be in the representable set (`method-plan.md`).
The adapter also scans the question text for unrepresentable topics; that
scan is a guard, the knob list is the contract.

`next_step{interpretation_of_prior, remaining_uncertainty,
expected_information_gain, rationale}` is copied from the latest `plan.md`
step-log entry. Give it on every request after the study's first result:
`prepare` refuses a request without it once the study has a result, and the
card shows it.
`repeat_of` + `repeat_reason` mark a deliberate rerun of an earlier
invocation; "the result was negative or inconclusive" is never a reason.

### `semantics.secrets`

The engines get a closed environment: only base vars (PATH, HOME, locale,
proxy…), the preparation's declared variables and `ANTHROPIC_*`/`CLAUDE_*`
names. `semantics.secrets` lists env-var **names** (never values) that must
also reach the engine, and it is the only route for any other credential —
an undeclared `OPENAI_API_KEY` is silently absent from the engine's
environment. Presence is material: it is recorded at prepare (present/absent
only, never the value), shown on the card, part of the approval digest, and
`launch` refuses when a declared secret's presence or absence changed since
prepare. Values never appear in any stored record or export.

## Lifecycle states

| State | Meaning |
|---|---|
| `accepted` | reserved or spawning: launch in progress |
| `running` | engine alive, or exited and not yet classified |
| `cancel_requested` | a cancel is recorded; the engine is **not** confirmed stopped |
| `completed` | engine finished on its own terms. A negative, inconclusive or no-opportunity finding is still `completed` |
| `failed` | engine failed, or its state can't be classified (`unclassified_native_state`) |
| `cancelled` | cancel confirmed from native evidence |
| `recovery_required` | the runtime can't tell whether the engine started. It never relaunches |
| `rejected` | refused, or reconciled as never launched |

## Approval (D1, G2)

The approval records the owner's consent, given in chat or in an inbox
answer, and who gave it. It does **not** prove who typed it: an agent runs
as the owner and could write either. The checks make a self-written go
deliberate, and `RT approvals` makes it visible. It is single-use and bound to one material digest: any
material change (request, versions, inputs, commit, tree, material env)
makes it unusable, and a new preparation and card are needed. The card shows
what runs, semantics and locks, limits with who enforces each, inferred
defaults, inputs, environment, and how many invocations this study has
recorded so far.

An approval with source `standing-rule` is Ascender's, not the owner's: it
names the event in which the owner turned the standing rule on, and why the
run qualified (a simulator run under the cost limit). Only `ascender case
ask-launch` gives one; it is single-use and bound to its digest like every
approval (findings guide design, owner 2026-11-25).

## Unattended sessions

A scheduled session, with nobody watching, is started with the unattended
flag already set: `ASCENDER_UNATTENDED=1`. Any value but empty, `0`, `false`, `no` or `off` turns it on.
While it is on:

| Action | Unattended |
|---|---|
| `RT approve … --source chat` or `--source ui` | refused: nobody is there to have typed the go |
| `RT reconcile` | refused: only the owner can say a run never launched |
| `capture_prom.py` | refused: a capture needs the owner's go. One exception, below |
| `capture_prom.py` while the owner's standing rule is on for the workspace and covers capture | allowed, only for a study inside that workspace (links followed; a large capture's runs folder too): it reads Prometheus only and costs nothing. The tool checks the rule itself and records the approval in `capture.json` (findings guide design, owner 2026-11-25) |
| `RT approve` from an inbox answer the owner wrote | allowed (owner decision A2) |
| A simulator run approved under the owner's standing rule, under the cost limit | allowed, by Ascender's own command `ascender case ask-launch`, never by `RT approve` (it takes no `standing-rule` source). The standing rule alone decides whether the run qualifies, attended or not (findings guide design, owner 2026-11-25) |
| `RT launch` of a go the owner already gave, in chat, the ui or the inbox | allowed (owner decision Q4, 2026-11-23) |
| `RT launch` of an approval with source `standing-rule` | allowed only while the rule is still on for the workspace and covers launches; refused once it is off, attended too, and when the workspace can't be told |
| `RT go-check --quote …` (any kind, `--source chat` or `ui`) | refused |
| `RT go-check --item …` for a plan or a draft | allowed |
| `RT go-check` for an issue | refused: an unattended run never files, even with an inbox go (Q4) |
| `RT go-check` for a rung 3 hand-off, and `python -m ascender.investigation.sim2real_handoff record-go` | refused, even with an inbox go: rung 3 needs someone present (owner decision, 2026-11-24). The go stays in the inbox, unused |
| `sim2real_handoff.py prepare` and `show`, and `import_sim2real.py` for a rung 3 go recorded from the inbox in an attended session | allowed: they accept no new go |
| `submit`, `prepare`, `show`, `status`, `collect`, `result`, `export`, `recover` | allowed: they launch nothing |

The checks sit inside the runtime's functions, not only in the CLI. Every
launch made while the flag is on is recorded, and `RT approvals` shows it. The flag is not a lock: a session that clears it gets past it. It makes a
self-given go deliberate, not impossible. Never clear or change it.

The standing rule is the owner's choice. Only the owner turns the rule on
or off, in a session they are in (`ascender standing-rule on|off` refuses
unattended); never do it yourself. `ascender standing-rule show` says
whether it is on and what it covers. With the rule off (the default), the
table above is exactly as it was before the rule: every capture is refused
unattended, and every launch needs the owner's go. Over the cost limit,
with no cost estimate, with no limit set, or for any launch that is not a
simulator run (Spotlights static), the owner's go is needed, rule or not.

## Limits (D7, D8)

Every limit is labelled `enforced_by: runtime | engine | advisory`.

- **Runtime:** one approval per invocation; no automatic retry or chaining;
  no second equivalent invocation without `repeat_of`; Nous requests must
  carry `max_iterations`.
- **Engine:** Nous `max_iterations`, `stall_iterations`, and its failure
  breaker. A `blis` run's seeds (5, the same before and after), each BLIS
  process's timeout (it is stopped through its own handle), and one BLIS
  process at a time (the workspace's lock, `sim/blis.lock`, also held by
  `ascender sim check`).
- **Advisory:** money (Spotlights `--max-cost` and any budget are reported,
  never caps) and time (elapsed time is reported against a stated budget;
  nothing is ever killed for time). Nous `task_limits.max_runs` marks an
  iteration partial; it is not a stop.
- No invocation-count caps (D8). The count is on every card.

## Cancellation

Only when the owner asks: `RT cancel <inv-id> --reason "<why>"`.

- **Nous:** `nous stop` (the STOP sentinel). It takes effect only after the
  current iteration's EXECUTE phase, and REPORT then still runs (a full model
  turn). `--interrupt` sends SIGINT instead (exit 130, resumable).
- **Spotlights static:** no native stop. The runtime signals every process
  group of the engine and its descendants (SIGTERM, then SIGKILL). Best
  effort; final reports are not written, and survivors are listed.
- **`blis`:** no native stop either. The runtime signals the run's process
  group; on SIGTERM the run stops the one BLIS process it started, through
  that process's own handle, starts no other, and writes `error.json`. No
  `compare.json` is written.

A cancel receipt is not a stop. `status` reports `cancel_requested` until
native evidence confirms a terminal state, and if the engine finished first
the real terminal state is reported. Partial artifacts are always kept.
Resuming is a new request with `repeat_of`, a new preparation and a new go.

## Recovery

`status` and `RT recover` reconcile invocations stuck in flight after a
crash. When the runtime can't prove whether the engine started, the
invocation becomes `recovery_required`, with the evidence (live processes
matching the argv, native artifacts). Show the owner that evidence. Only if
the owner confirms in chat that it never launched:
`RT reconcile <inv-id> --mark-not-launched --quote "<owner's reply>"`.
It refuses while a matching process is alive. The approval stays used, so
any new attempt needs a new preparation and a new go.

## Results

`collect` and `result` keep four axes apart:

| Axis | Values | Note |
|---|---|---|
| `execution` | the lifecycle state, native stop reason, exit code | never changed by collection or validation |
| `collection` | `not_run \| collected \| unavailable \| failed` + reason | a failure leaves execution and native output as they were |
| `outcome` | `supported \| not_supported \| inconclusive \| other \| unavailable`, `classified_by: runtime \| coordinator` | the runtime never infers a verdict |
| `validation` | `not_run \| passed \| failed` | `validate_answer.py`, report linked as `report_ref` |

- **Outcome.** Nous comes back `unavailable` (Nous records no study-level
  verdict); Spotlights `candidates_found` / `no_opportunity` come back
  `other`; a `blis` run comes back `other`, with each goal's before, after
  and difference as claims citing `sim/<inv-id>/compare.json` (and the
  check's level citing `sim/<inv-id>/check.json`), copied into the study,
  and each goal that gets worse as a side effect in the notes. You set the verdict with `--outcome C --explanation T`, only for a
  completed, collected run, and `supported` / `not_supported` /
  `inconclusive` only when the request stated a hypothesis.
- **Validation.** The answer checked is `--answer`, else
  `$STUDY/final/answer.json`, else the engine's own `answer.json` (Nous).
  `failed` means **fix the answer** and run `result` again. Never rerun the
  experiment because validation failed.
- **Findings** appear only for collected runs: completed, or failed /
  cancelled with native evidence labelled `partial` (a Nous halt). Claims
  carry the answer contract's five keys only. A Spotlights estimate is never
  a claim value; a claim matching one fails the collection.

## After a result: step log, then stop or ask

Write a `## Step log` entry in `plan.md`: interpretation, remaining
uncertainty, the proposed next step **or** the stopping reason, expected
information gain, and the limits that apply. Then one of:

- **Stop.** The answer is good enough, or nothing affordable would change it.
  Stopping needs no launch.
- **Clarify.** Ask the owner; launch nothing.
- **Propose one next step.** For example, a Spotlights candidate becomes a
  Nous request whose `target_system.description` cites the candidate id.
  It is a new request with its own `next_step` block, its own card and its
  own go. Never chain automatically.

## What the adapter runs

This section documents the commands the **runtime's adapters** build and the
supervisor spawns. They are here so the owner can read the card's `argv`.
**Never run them yourself.**

Nous (cwd: the target toplevel; env `NOUS_CAMPAIGN_PARENT=$RUNS`):

```
nous run <prepared>/campaign.yaml --run-id <run_id>
nous stop <work_dir> --reason "ains-runtime cancel <inv-id>"     # on cancel
```

`campaign.yaml` is rendered by the adapter from the request (no `prompts.*`,
`metadata`, `human_gates`). There is no `nous validate` step at prepare: at
the pin it needs a work dir (`nous validate {baseline|design|execute|report}
--dir D`) and has no dry-run mode. A resume (`nous resume`) is not offered;
it would be a new preparation.

Spotlights static:

```
spotlights-engine --repo <target> --include <module> [...] --objective=<text> \
  [--hint=<h> ...] [--repo-url=<url>] --claude-model=<m> --codex-model=<m> \
  [--max-cost=<usd, advisory>] --output-folder $RUNS/spotlights-<prep-id> \
  --artifacts-dir $RUNS/spotlights-<prep-id>/artifacts --no-resume
```

At prepare it also runs the same argv with `--dry-run` (no model or network
call), against a temp dir that is deleted afterwards, to record the models
the engine resolves.

`blis` (cwd: `$RUNS`; env `PYTHONPATH` set to the Ascender clone):

```
python -m ascender.sim.run <prepared>
```

`<prepared>` holds `run.json`, `before/` (the pool twin as checked),
`after/` (the same files with the change) and `check.json`. The run takes
the workspace's BLIS lock, runs the pinned `blis` on `before/`, then on
`after/`, seed by seed, and writes `compare.json` in
`$RUNS/blis-<prep-id>/`. At prepare the adapter runs `blis run --check` on
the after-twin, and computes the run's cost (CPU minutes from the traffic's
requests, the seeds, two runs and the check's measured speed; dollars 0).
That computed cost is in the approved material, and the standing rule's
cost limit is checked against it.

A sweep ("what value is best?": `change` {setting, values}, for a vLLM
setting the plan names with no value; each value one of the plan's
`sim_candidates`) prepares one folder per value (`after-1/`, `after-2/`,
...), each with its Deployment named apart, and checks each with `blis
run --check` (a refused value is left out, with BLIS's message; a value
the twin already has is the before run). The run takes the lock once and
runs `before/`, then each value's folder, seed by seed. Then it runs:

```
blis front --context <out>/front-context.json <first seed's Result of each value>
```

and writes `compare.json` with each value's before and after, the front,
and the best value for the finding's goal. The cost counts every run
(1 + the values). `blis front`'s scores only rank the values tried in
this run; that sentence is one of the run's warnings, so the answer carries it.

Capacity questions. `change` {setting: "load", values: [1.2, 1.5, 2]}
(or one `value`, the plan's k) prepares one folder per k, each with the
twin's traffic times k (whole requests, the sizes kept); every run gets
`--detectors settle`, and `compare.json` holds each k against today's
load and `limit`, the first k where a goal met today is missed or the twin
overloads (or, where the twin can't tell, "that k or lower"). The cost
counts each run's own requests. `change` {setting: "one server fewer"} (or
more; `role` or the name says the side in a prefill/decode pool, and a
plan row that names no side covers either; no value) steps the instance
flag by one and runs before and after on the day's busiest window, with
its warm-up hour, only (the busiest of the problem's windows when the day
can't be read whole). Each one's caveats are the run's `warnings`: the
answer carries them word for word.
