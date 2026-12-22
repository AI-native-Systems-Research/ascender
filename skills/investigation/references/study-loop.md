# The cheap loop and the exits

Detail for the investigation skill, step 5. It applies to a rung 1 study
of an Ascender finding. `<repo>` and the commands mean the same as in
the skill's `SKILL.md`.

## The cheap loop

Inside one study, do the cheap steps one at a time, and change your
mind as the facts come in. The plan's case ledger names the methods the loop may use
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
   entry yourself. Give every old lead its `"id"`: a lead with no id is a
   new lead, and one with an old lead's `look` is refused with the id to
   give it. A step must change the list: a lead's state, a new fact, a new
   lead, or a new `kinds_ruled_out` entry (a kind not ruled out before,
   or a file not cited before; rewording an old entry changes nothing).
   A step that changes nothing is refused and not counted. If the step found nothing either way, set its
   lead aside (or mark it blocked) and say why in `after`. Only a loop
   step rules a lead in or out, sets one aside, or cites a new fact:
   without `"ran"`, an update may only add open leads, mark leads
   blocked, or add a `kinds_ruled_out` entry whose evidence is a file the
   list already cites.

The loop stops, and `ascender move-on` says why, when:

- a lead is ruled in: draft the answer from it (step 6);
- no lead you may run is left: mark the open leads you can't run as
  `blocked` (`needs-setup` with `need: capture` when capture is not
  ready; that writes the setup item, and the finding goes on by itself
  once it is fixed), then draft the answer from what the leads found;
- it reaches a limit: the most steps in the study, the most captures for
  the finding, or a step that cited no new fact and settled no lead. A
  step settles a lead when it moves it to ruled in, ruled out, set aside
  or blocked; ruling out a kind of cause counts too. So a step that rules
  a lead out with facts it already cited keeps the loop going. Draft the
  answer from what the leads found.

The question and the plan's scope don't change mid-study: everything
above `## Step log`, and the case ledger block, stays as approved. A loop
step is refused when they changed. A step that needs a method the plan
did not name (Spotlights, a simulator run) needs a new round, with a new
plan and its own go.

## The exits

When the loop stops and no lead is
ruled in, leave by one of these. Ascender checks each one first, and a
refusal says which condition is missing:

- **Ask the owner a fact** (`ascender case ask-value ID --key K --question
  Q --why W --lead N`, or `ask-try-again` at the verdict). Only once every
  lead is ruled in, ruled out, set aside or blocked, no lead you may run is
  open, and lead N is `blocked: needs-person`: only a person knows it.
  If the loop stopped at a limit, mark each cheap lead it did not run
  `blocked: needs-go`, with why: only a new round can run it (the owner's
  try-again). Do the same for a cheap lead this round can't run at all (a
  method the plan did not name, the captures used up, capture not on the
  standing rule). Then `ask-try-again` may be about those leads, even with
  no lead `blocked: needs-person`. The item shows the list, what each step
  found, and the leads not run in this round.
- **Spotlights** (`ascender case escalate ID --to spotlights --lead N`).
  Only once the traffic, hardware, software-settings and measurement leads
  are ruled out or blocked, and each of those four kinds is cleared: a
  lead of that kind ruled out or blocked, or a `kinds_ruled_out` entry for
  it in the leads list (`{kind, why, evidence: [{file, value}]}`, the file
  still holding the value). A kind with no lead at all is not cleared: rule
  it out with a `kinds_ruled_out` entry, or add a lead and run it. While
  the loop runs, an entry that cites a new file goes in the update of the
  step that found it, with `"ran": N`. An entry whose evidence is a file
  the leads list already cites is no new fact: send it without `"ran"`,
  also once the loop has no step left. When no cited file shows it and
  the loop has no step left (a limit), add a lead of that kind marked
  `blocked: needs-go`, with why, so a new round can run it. A vetoed lead does not clear its kind. The router kind is not one of
  the four.
  Also, lead N is a code lead whose `module` is in the
  checkout and says what to look for (`look_for`), and doctor says
  Spotlights is available. Its round's plan and its run always wait for
  the owner's go. After the plan's go, the round's run is the search:
  write the Spotlights request from the exit's file, submit and prepare
  it (step 4), then `ascender case ask-launch ID --prep P`.
- **A simulator run** (`--to simulator --lead N --measured F --value V`).
  Only once lead N is a software-settings lead that names one `setting`
  (or a router lead that names one router setting), `sim_check` says yes
  for it, F (a saved snapshot file, the floor's or a
  check's file, or a capture) holds the value that shows the problem was
  measured on the cluster, and the finding has a goal. The exit also
  reads the files the round's pool twin is built from (no BLIS run): when
  one is missing (say, nothing tells the pool's pods apart from another
  pool's), it is refused until that is fixed; when the saved pool can't be
  a twin at all, the simulator can't answer, so take the rung 3 hand-off
  or name the idea untested. The new round is at
  rung 2. Once its plan is approved, `ascender move-on` names its boxes in
  turn: the pool twin (`ascender sim twin`, from the config saved on the
  problem's day), its traffic (`ascender sim traffic`), the twin's check
  (`ascender sim check`), then the `blis` run itself (step 4). Each box
  writes its own file, so a later session picks up there. A router
  setting gets sim_check's answer only from the pool twin, so when a lead
  names one and the twin of the problem's day is not built yet,
  `ascender move-on` names `ascender sim twin` at the study's end, before
  this exit. When the twin can't be built for now (its last try was
  refused since the newest day, or this session may not build it), the
  study goes on: sim_check says not established, and the idea may be
  named untested with that reason. If BLIS refuses the twin, or refuses part of it in its check,
  or its check fails, the simulator can't answer: that reason
  is the round's answer, and the idea is named untested with it
  (`ascender case untested ID --lead N`). The draft answer carries each
  sim_check warning of the plan word for word.
- **Can't model it**: `sim_check` says no, no effect or not established.
  Then a rung 3 hand-off (`--to rung3 --lead N --rung3-case F`) if its
  check passes (step 8). Otherwise `ascender case untested ID --lead N`:
  the answer names the idea as untested, with the reason, for the
  operators. The draft is refused until it names the setting.
- **No effect**: BLIS proves the setting can't change the result. The lead
  can be ruled out with that proof: `ascender case sim-check ID --lead N`
  writes BLIS's answer to `sim-check/lead-N.json` in the study (no go),
  and the lead cites that file with the value `no effect`. Any other answer
  is refused there, and nothing is written.
- **No answer**: when sim_check can't answer (BLIS's field list was not
  made on this machine, or came from another binary), each exit that
  needs its answer is refused. Run `ascender sim facts` first; a setup gap
  is never "can't model it".

An escalation sets the round aside and starts a new one at its rung, back
at plan, with the same question and the same leads. The same exit can't
start again from the round it started. If the owner sends that round's
plan back, the new plan follows the owner's note; it need not match the
exit any more.
