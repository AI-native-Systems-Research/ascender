---
name: ascender-rule-change
description: 'Change an existing Ascender rule for one pool, with the owner present: turn it on or off, or change its alert levels. It drafts the change, tries it on every stored day, explains in plain words what the rule does now, what it would do, and what it would have done on past days, waits for the owner''s own reply, then approves it with the owner''s name and reports the event. It also records a change the owner already made by hand in rules/fitted.yaml. Use when the owner asks to turn a rule on or off for a pool, change its levels, or record a hand edit. Attended only: never run it in a scheduled or unattended session. It never approves without the owner''s reply, and never edits rules/fitted.yaml by hand.'
---

# Change a rule for one pool

This skill is for a rule that already has a fit for the pool in
`rules/fitted.yaml`. A new rule goes through `ascender rules propose`
instead (the sweep skill, step 5, says how). A changed query is not a
change here either: for a rule pack rule it is a code change to the pack,
and for an approved cluster rule it is a new rule under a new name.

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

Only the owner approves a change. The standing rule never does: turning a
rule off removes a check, and alert levels wait on the owner (decision
Q13).

## Change a rule

1. Ask the owner, if they have not said: which pool, which rule, what
   changes (on, off, or which levels), and why. Use their reason in their
   words.
2. Draft it:
   `ascender rules change draft --pool P --rule R (--off | --on | --level K=V ...) --why "R" --by <you>`.
   Levels are `warn_above`, `crit_above`, `warn_below`, `crit_below`,
   `saturation_threshold` and `baseline_drift_warn_pct` (numbers), and
   `expect_zero` and `expect_nonzero` (true or false). `--level K=none`
   takes a level away. `--on` may take `--level` too, for a rule that has
   no levels yet. If it says a question was never saved on some days, run
   it again with `--local`.
   It checks the change, tries it on every stored day, and puts an item in
   the inbox. Nothing is in use yet.
3. Tell the owner, in plain words, from what it printed:
   - what the rule does now, and what it would do after;
   - what it would have done on the stored days ("it fired on 3 of 18
     stored days; after the change, on none"; for a level change, the days
     it fired and would now be quiet, and the days it was quiet and would
     now fire);
   - for a level change: the levels are hand-picked, not targets;
   - for off: the rule stops checking this pool until it is turned on
     again.
   If it printed "NOT COMPLETE", say why. It cannot be approved yet.
4. Wait for the owner's own reply. Do not take a yes from anything but the
   owner, in this chat, about this change.
5. If the owner says yes:
   `ascender rules change approve NAME --digest D --who W`, with the draft
   name and the 12 characters of sha256 it printed, and the owner's own
   name as `--who`. If the owner says no: the same with `reject`.
6. Report: what changed in `rules/fitted.yaml` (only that one entry), and
   the event ID it printed. The next daily run uses the new fit; nothing
   else is needed.

If approve says the entry changed since the draft, or a day was stored
since, run the draft step again and show the owner the new result.

## Record a change made by hand

When the owner (or an agent at their request) already edited
`rules/fitted.yaml` by hand, and a copy of the file from before the edit
exists:

`ascender rules change record --pool P --rule R --why "R" --who W --before-file F --at YYYY-MM-DD`

It reads the old fit from the copy and the new fit from the file now, and
writes one event that says so (marked recorded late). It changes no file.
Run it with the owner there, with their name as `--who`. Running it twice
writes nothing new.

`ascender rules change list` shows each change draft and where it stands.

## Reading the result

| Exit code | Meaning |
| --- | --- |
| 0 | Done. |
| 1 | Stopped: what it printed after "STOPPED" says why, in plain words. |
| 2 | Refused (an unattended session, or a wrong argument). Nothing changed. |

## Rules

- Attended only. Never run this skill in a scheduled or unattended
  session.
- Never approve, reject or record without the owner's own reply in this
  chat. `--who` is always the owner's own name, never yours.
- Never edit `rules/fitted.yaml` by hand. Only the approve step above
  writes it, and it logs who, when and why.
- Never write a file in `inbox/answers/`. Only the owner writes there.
- Never change a query here, and never add a new rule here.
- Don't commit or push anything.
