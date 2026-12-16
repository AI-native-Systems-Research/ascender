---
name: ascender-sweep
description: 'The open-ended sweep. Read recent stored days on which no rule fired for one pool, and ask "what is off that our rules do not catch?". Also read the open rule notes (a session said a rule looks wrong) and turn each into a change draft for the owner, a new rule draft, or a close with a reason. Anything found becomes a draft fact (always for the owner to approve; the facts wait as one card) or a draft rule (for the owner to approve, or, with the owner''s standing rule on, approved by `ascender rules propose` itself once its replay is complete and clean). Use when asked to run the sweep, look for what the rules miss, or when a scheduled sweep session starts (weekly, say). Offline: it reads stored snapshots only. Safe to run unattended. The agent itself approves, edits and applies nothing.'
---

# The open-ended sweep

This skill runs a few `ascender` commands and asks you to read and think.
The commands keep their own safety rules. Any agent can follow it, by hand
or on a schedule. Ascender has no scheduler: how a session gets started is
up to whoever runs the agent.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone. Each `ascender` command below
means `<repo>/.venv/bin/ascender`, run from `<repo>`.

The workspace is found as for every `ascender` command:
`--workspace PATH`, else `$ASCENDER_WORKSPACE`, else the current folder if
it holds a `cluster.yaml`. Run from `<repo>` with neither set, a command
stops and lists the workspaces it found: ask the owner which one and pass
`--workspace` from then on (unattended, stop and say so).
Short paths in this file such as `rules/`, `cases/`, `snapshots/` and
`inbox/` are in the workspace, not in `<repo>`: read and write them
there.

## Steps

1. Pick one pool (`cluster.yaml`). Run
   `ascender rules sweep prepare --pool P --by <your name> [--days N]`.
   It reads the newest N stored days (7 by default) and writes the
   material under `runs/sweep/<pool>-<day>-<id>/`. It names the run folder
   and the finish command.
2. Read `material.md` in that folder. It lists:
   - the quiet days: no rule fired for the pool. Read only these.
   - days a rule fired, and days not judged (no verdicts). Leave them.
   - the metrics the day's series count holds that no rule reads, with
     their state (live, flat, zero, absent).
   - the open rule notes for this pool, each with the rule's verdicts on
     every stored day.
   - the approved facts you may read, and the drafts there already.
   If there is no quiet day, say so, do the notes (step 3), and go to
   step 6.
3. For each open rule note: check what it says on every stored day (the
   verdicts in the material, and the snapshot folders), not one. Then do
   one of these:
   - The rule's fit is wrong (it should be off, on, or have other levels):
     `ascender rules change draft --pool P --rule R (--off | --on | --level K=V ...) --why "R" --by <you>`.
     It tries the change on every stored day and asks the owner. Only the
     owner approves a change, never you and never the standing rule.
   - A new rule would catch what this one misses: draft it as in step 5.
   - Neither: say why.
   Then close the note with what you did:
   `ascender rules note close ID --why "R" --by <you> --draft NAME`
   (leave out `--draft` when nothing was drafted). If a rule looks wrong
   on another pool, leave a note for it:
   `ascender rules note add --pool P --rule R --why "R" --by <you>`.
4. Look in the quiet days' snapshot folders (`snapshots/<day>/`: the saved
   replies, the raw data under `series/`, the verdicts) for what is off
   that no rule catches. Start with the live metrics no rule reads. Check
   a hunch on every quiet day, not one.
5. Write each thing you found as a draft, and only as a draft:
   - A fact: `ascender knowledge draft --folder generic|cluster --slug S
     --title T --type gotcha --source "sweep of <days>" --author <you>
     --by <you> [--tag repo:<org>/<name>] [--cond KEY=VALUE]` with the body
     on stdin. A generic fact names nothing of this cluster (no cluster,
     namespace, pool, EPP or server name); it is refused if it does.
   - A rule: write `rules/drafts/rule-<name>/rules/<name>.yaml` (rules in
     the rule pack's format, with new IDs only, no named namespace) and
     `rules/drafts/rule-<name>/fitted.yaml` (this pool's entry for the new
     rule only: `state`, `why`, `threshold_source`, `levels`). Then
     `ascender rules propose <name> --by <you>`: it checks the draft,
     replays it on every stored day, and asks the owner. With the owner's
     standing rule on, a rule whose replay is complete and clean is
     approved by `ascender rules propose` itself, under the rule; you
     still approve nothing. Add `--local` if it says a question was never
     saved.
   Levels you pick from these days are typical, not targets (decision
   Q13). Say so in the rule's `why`. Never change another rule's levels.
   If the owner asks to change an existing rule, use the
   ascender-rule-change skill. Do not edit `rules/fitted.yaml`.
6. Run the finish command: `ascender rules sweep finish <run> --by <you>`.
   It checks that you wrote only drafts. Fix what it lists under "TO FIX".
   If it says "NOT OK", something other than a draft changed: say what, in
   plain words, and stop. Do not undo it yourself; the owner looks.
7. Report in a few lines: the pool, the quiet days read, each note and
   what became of it, each draft and its inbox item, and what you looked
   at and found nothing in. The draft
   facts wait on the owner as one card (the map's "Other things waiting on
   you", the page, `ascender map`), each approved or rejected on its own.

## Reading the result

| Exit code | Meaning |
| --- | --- |
| 0 | Done. `finish`: only drafts were written. |
| 1 | Stopped, or `finish` found a change that was not a draft. |
| 2 | Nothing was done (a wrong argument). |

## Rules

- Never approve anything. Never run `ascender rules approve`,
  `ascender rules promotion approve`, `ascender knowledge approve`, the
  change approve or record steps, or any other approve command, and never
  write a file in `inbox/answers/`.
- Never edit an approved rule (`rules/approved/`), `rules/fitted.yaml`,
  `baselines/`, `cluster.yaml`, `objective.yaml`, a finding's files, a snapshot or
  `events.jsonl` by hand.
- Never contact Prometheus, the cluster, GitHub or a registry. Read stored
  files only.
- Don't commit or push anything.
