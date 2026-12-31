# Grouping playbook

You group the flags that wait in `signals/pending.json` into findings. A
**flag** is one thing worth a look (the files call it a signal). A
**finding** is one suspected cause, built from one or more flags (the files
call it a case, in `cases/`). You may do this unattended: grouping starts
findings and writes inbox items, and launches nothing.

## Steps

1. `ascender group draft` writes `signals/grouping-draft.yaml`: one group
   per waiting flag. Start from it.
2. Read each flag's evidence: the file and field it names
   (`snapshots/<day>/verdict/<pool>/<tool>/...`, `verdict/goals.json`). Read
   the day's view, `views/<day>.md`, for the pool's context.
3. Edit the file: put flags that share one cause in one group, give each
   group a title, a cause label, the goal it affects, and the reason.
4. `ascender group check --file F` until it says the grouping is fine.
5. `ascender group apply --file F`. Report the findings it started, the
   flags it added to findings, and what it wrote to the inbox.

## Hard rules

They hold for what you read and for the reason you write.

1. **Local files only.** Read the snapshot and the workspace. Do not query
   Prometheus, run `kubectl`, `oc` or `curl`, or rerun a detector.
2. **No arithmetic.** Quote only numbers that appear in the files, exactly
   as written. You may put values side by side and say which is larger. Do
   not compute differences, ratios, averages or trends. A number you need
   that is not in the files is "not measured".
3. **Missing is not fine.** `absent`, `dark`, `not collected`,
   `zero_locked`, `not known`, a gap window: each means "we do not know".
   Never read one as zero, healthy or resolved.
4. **Match each tool's confidence words.** Rule pack: `confidence`,
   `threshold_source`. Headroom: `measured`, `modeled`, `speculative`;
   every dollar figure is speculative. Never call a `hand_picked` alert
   level a limit or a target.
5. **Cite everything.** Each claim in a reason names a file and a field,
   rule ID or entry ID.

## How to group

- **One pool per group.** Never put flags of two pools together, even if
  they look the same. `apply` refuses it. If you think one cause drives
  two pools, make a finding in each and say so; the owner may merge them.
- **One cause per group.** Group flags when one cause would explain all
  of them, for example a rule firing, the headroom entry that prices the
  same waste, and the peer-group result on the same metric. Flags that
  only happen on the same day are not one cause.
- **Prefer fewer, clearer findings.** A standing telemetry gap (a metric
  that is absent or dark every day) is one finding for all such flags, not
  one finding each.
- **The goal.** Name the goal in `objective.yaml` the finding affects
  (`goal: <id>`). A missed goal's own flag always names that goal. If no goal
  fits, set `goal: null`, say why in `goal_why`, and give one of two
  reasons in `no_goal` ("not linked to a goal yet" is not a reason):
  - `monitoring-gap`: something can't be seen. The finding's ending is "fix
    the monitoring"; list the goals it hides in `hides`. No simulation is
    run for it.
  - `no-effect`: nothing the owner cares about is touched. One inbox
    question asks the owner to pick a goal, add one, or close it.

  No reason is needed when a flag links a goal already (a goal or SLO
  flag, a rule that serves the goal's kind), when the pool's waste is `on`
  and a flag is about waste, or for traffic growth. `ascender group draft`
  fills in the reason each flag's links give; change it when you know
  better.
- **Waste flags.** A flag about waste only (an open headroom entry, a rule
  that serves only cost) opens nothing in a pool whose waste is `off`. In a
  pool with no `waste` key it waits for the pool's waste question
  (`waste-goal`): the draft leaves it out, and `group check` refuses it.
- **Busy periods.** A `busy` flag on a goal (missed during busy periods,
  `verdict/goals.json` `sets`, windows in `verdict/busy.json`) and a tier
  check `unprotected` flag for the same goal name the same goal ID: put them
  in one finding.
- **The cause label** is a short phrase for the suspected cause, lowercase
  with `-`, such as `prefill-kv-imbalance`. Use the same label for the same
  cause every time: a finding in progress of the same pool with the same
  label takes the group's flags instead of a new finding starting. A done
  "nothing to do" finding with the same label takes them as a repeat.
- **The reason** says why these flags are one cause, with citations. It
  goes into the finding's `grouping.md`, so a wrong grouping is easy to
  spot.
- **Not sure?** Set `unsure: <your question>` on the group. Its flags
  keep waiting and an inbox item asks the owner. Do not guess.

## What you may not do

- Merge, split, end or reopen a finding. Those are the owner's choices
  (`ascender case ...`); they refuse in an unattended session. Suggest
  them in your report instead.
- Write any file in `inbox/answers/`. Only the owner writes there.
- Edit `case.json`, `events.jsonl` or `signals/*.json` by hand.

## The file

```yaml
schema: grouping/1
grouped_by: <your name, for example "claude (scheduled tick)">
groups:
  - pool: <pool id>
    title: <short title>
    cause_label: <label>
    goal: <goal id or null>
    goal_why: <why no goal, when goal is null>
    no_goal: <monitoring-gap or no-effect, when goal is null>
    hides: [<goal ids a monitoring gap hides>]
    signals: [sig-..., sig-...]
    reason: >
      Why these are one cause, with a citation for each claim.
    unsure: null
```
