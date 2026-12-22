"""`ascender move-on`: the scheduled run's moving-on step, after the tick
(findings guide design, owner 2026-11-25, "The scheduled run").

After the tick, the scheduled session moves every finding on as far as it
can without the owner: it groups the waiting flags (asking only when it is
unclear), then does each finding's next step, and the next, until the
finding reaches a go, a question, a running test, or the end. It acts on
the steps queued from the page (ascender.guide_requests), writes
Ascender's notes, and ends with the map's top part.

This module says, from the map (ascender.guide.build_map) and the
standing rule (ascender.standing_rule.session_may), what each finding's
next step is, what the agent does for it, which command records it, and
whether this session may do it now. The agent work (plans, answers,
verdicts, notes) stays in the skills (skills/ascender-tick/SKILL.md); the
gates stay in code: every command named here still refuses on its own
what it refuses, and this list never makes a step allowed that the command
would refuse.

    ascender move-on [--case ID] [--json]   each finding's next step (reads only)
    ascender move-on notes ID [--by WHO]    Ascender's notes, from stdin, to
                                            cases/<id>/guide-notes.md
    ascender move-on requests [--close]     the steps queued from the page

The list is read when it is made: whether the simulator is busy, the
rule, and each finding's stage. So the session lists again after each step
it does (tests/scheduled_fakes.py plays such a session).

**It still** (the design's list, each held by the code that does the
step, not by this list): never gives a go and never launches without one
(the runtime and the stage steps refuse); runs one simulator run at a time
across all findings (stages.launch; this list also says "busy"); files
nothing on GitHub (`ascender case file` and the GitHub CLI refuse
unattended; `inbox apply` leaves an issue go for a session with you);
changes nothing in the cluster (no step here reads or writes it); and
before each step the agent reads the finding's approved facts (`ascender
memory facts --case ID`, named on every step).

**Where a finding stops** (`stop`, when `may_go_on` is false):

    go        a go waits on you (an item at the finding's current step)
    question  your input waits (an item, a paused finding, your test cluster)
    running   a test is running; the run's records are copied first (`first`)
    busy      its next step runs BLIS (the twin's check, or a simulator run),
              and another BLIS run is already going (a finding's run, or the
              workspace's lock, ascender/sim/lock.py)
    session   the next step needs a session with you here (the standing rule
              is off, or does not cover it; or your answer needs someone present)
    parked    you said nobody can tell a value its checkout needs, and the
              evidence is the same: nobody is asked; once it changes, the
              step is Open again (versions.park_check)
    stuck     its step refused when it was last tried (a `step-stopped`
              event), and nothing changed since: no later event, the same
              repos.yaml, no newer snapshot day. Once one changes, the step
              is offered again (ascender.cases.holds.stuck)
    waiting-data
              it waits for a day's snapshot (`ascender case wait-for`);
              once that day is saved, the step is offered again
              (ascender.cases.holds.waiting)
    end       nothing is left for Ascender: the path ended
    unclear   the records don't say what comes next; `ascender case show ID`

A finding that waits for a setup fix (`ascender case ask-setup`: a metrics
key, a tool or a login the host lacks) stops as `stuck` too, its hold
marked `setup`, and says "it waits for a setup fix", not "your input
waits": a setup fix is not a question (ascender.cases.holds.setup_hold).
While one waits, or a setup item is open, "first" names `ascender
preflight`: it checks the host again, and once the ability is ready it
ends the wait, so the finding goes on by itself in the same run (and it
closes a setup item no finding waits for any more).

**The cheap loop** (ascender.cases.loop). At a rung 1 study whose
approved plan names its methods and loop limits, the step is `study` with
"next lead: lead N, ..." while the loop has a lead it may run and is under
its limits: the agent works that lead and records it with `ascender case
leads ID --file F` (with `"ran": N`), and the list is read again. When an
open lead can't run because capture is not ready, or the rule does not
cover capture, the step asks the agent to mark it blocked (a setup fix
writes the setup item and holds the finding). When a lead is ruled in, or
the loop stops (no lead it may run, the step or capture limit, a step that
cited no new fact and settled no lead), the step is the study's end: draft the answer, or take one
of the study's exits (ascender.cases.exits: a Spotlights search, a
simulator run or a rung 3 hand-off as a new round; an idea named as
untested). When a lead names a router setting (a path in the EPP's config)
and the finding's pool twin of its problem day is not built yet, the
study's end is the `twin` step first (`ascender sim twin`, under the same
approval as a rung 2 round's twin box): sim_check answers for a router
setting only from the twin, and the simulator exit and its rung 2 plan
need that yes (_router_twin). When the twin can't be built for now (its
last try was refused since the newest day, or this session may not build
it: unattended, with the rule's launch step not covered), the study goes
on without it, and the idea may be named untested with that reason
(exits.twin_blocked). A round an exit started shows, at its plan
step, what the exit found and what its plan needs; a round for a router
setting whose problem day has no pool twin (say, after a re-baseline)
builds it before its plan (_plan_twin). With no loop
(a limit of 0, or a plan that names none), the study is done as before.

**A rung 2 round's run** (issue #209) is the `blis` run on the finding's
pool twin. Before its launch step, the list names its boxes in turn, each
with its own command, each writing its own file in the study: `twin`
(`ascender sim twin`, from the config saved on the problem's day: the
finding's baseline snapshot), `traffic` and `check` (_sim_chain). They
rest on the rule's launch step, like the run. When a box failed (BLIS
refused the twin, or its check failed or scored nothing), the step is the
draft: the reason is the round's answer, and the idea is named untested
(ascender.cases.exits.twin_failed). A check that waits on the owner stops
as a question. So does every rung 2 round, before its pool twin, after
the owner moved the BLIS pin, until `ascender sim recheck` has shown them
how the new binary fits the kept twins and they said yes (ascender/sim/
recheck.py): building the twin runs the binary too.

With the standing rule off (the default), a scheduled session does what it
did before the rule: act on your inbox answers, start a launch you already
approved, open a finding, draft its plan, write a rung 3 hand-off, draft
the work item, and copy a run's records. Everything else stops as
"session". It reads only: no file, no folder, no event.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender import guide, guide_requests, ledger, standing_rule, unattended
from ascender.cases import holds, store

SCHEMA = "move-on/1"
STOPS = ("go", "question", "running", "busy", "session", "parked", "stuck", "waiting-data",
         "end", "unclear")
#: The kinds of answered items `inbox apply` leaves for a session with you
#: (rung 3 and filing need someone present: decisions Q4, owner 2026-11-24).
NEEDS_SOMEONE = ("issue-approval", "rung3-approval")
#: A simulator run that ran and ended (stages.RUN_FINISHED; a test holds
#: them equal). Copied: this module does not import ascender.cases.stages,
#: which loads the investigation runtime.
RUN_FINISHED = ("completed", "failed", "cancelled")
#: The steps that run BLIS (or start a run that does): one at a time on this
#: machine, so each stops as "busy" while another runs.
SIM_STEPS = ("launch", "start", "check")
#: The step of the map's path each step of the run moves on.
MAP_STEP = {"pickup": None, "baselines": None, "refit": None, "apply": None, "start": "run", "sync": "run", "open": "checkout",
            "floor": "plan", "plan": "plan", "rung3": "run", "launch": "run", "study": "answer",
            "twin": "run", "traffic": "run", "check": "run",
            "collect": "answer", "draft": "answer", "verdict": "verdict",
            "action": "work-item", "notes": None, "stale": None, "finish-reopen": None}
#: How the session asks when the answer can't tell (design, "Your input":
#: "A result that says 'can't tell': always asked: what would answer it,
#: and whether to try again"). It writes a try-again item (owner, 2026-12-02:
#: a blind spot asks only for a fact), so the finding then stops as
#: "question" and the map counts it as waiting on you.
ASK_CMD = "`ascender case ask-try-again {id} --key K --question Q --why W`"
#: What the agent does first, for each step (None: the command alone).
AGENT_WORK = {
    "plan": "Write the study's plan.md (the investigation skill, steps 0 to 2): its "
            "`## What we know` from the floor's facts (floor.json in the study), then "
            "`## Where to look and why`, ending with its `## Case ledger` block (at rung "
            "1 with `methods` and `loop_limits`, so the go covers the cheap loop). Then "
            "record the leads: `ascender case leads` with `--file F`.",
    "rung3": "Write the sim2real bundle in the study (sim2real/baseline.yaml and "
             "sim2real/overlays/NAME.yaml; the investigation skill's references/sim2real.md).",
    "study": "Do the study the plan names (code reading or recorded telemetry; the "
             "investigation skill, steps 3 and 6) and write draft/answer.json.",
    "launch": "Write the experiment request, then submit and prepare it (the investigation "
              "skill, step 4). Use the prep ID it gives in the command.",
    "collect": "Collect the finished run (the investigation skill, step 5), then write "
               "draft/answer.json (step 6).",
    "draft": "Make sure draft/answer.json is written (the investigation skill, step 6).",
    "stale": "A change paused it. Look before the owner is asked. (1) What changed: "
             "`ascender case show {id}` names the changes under stale.checks; read each in "
             "changes/DAY.json and the day's cluster-config. Does it sit on the path of "
             "what the finding is about (its flags, its rule's metric, its goal)? (2) Is it "
             "still there: the finding's flags on the newest day (the pause's symptoms, and "
             "snapshots/DAY/verdict/POOL/), and the metric it is about before and after the "
             "change (snapshots/DAY/series/). (3) Recommend one of the choices its stage "
             "allows (the item lists them). Before verdict: keep-going (the change does "
             "not bear on it, and it is still there), re-baseline (the change bears on "
             "it, or it can't be told), close-resolved (the change fixed it: its flags "
             "are gone on more than one day since). From verdict on the study's answer "
             "is final, so never re-baseline: keep-going (the answer still holds), "
             "new-finding (the change bears on the answer, or it can't be told), "
             "close-resolved (as above). Say in --because what you looked at and what it "
             "showed, and name the files with --evidence.",
    "verdict": "Choose the verdict's level and reason from the final answer, with every "
               "condition the finding holds under, and whether a workaround exists. Give "
               "each ledger field the verdict asks for, or why it has none (--why "
               "FIELD=REASON). If it can't tell: no verdict; update the leads "
               "(`ascender case leads`), then ask with " + ASK_CMD + ".",
}
#: The cheap loop (ascender.cases.loop): what the agent does at the study
#: while the loop runs, and the command that records each loop step.
LOOP_COMMAND = "ascender case leads {id} --file F"
LOOP_WORK = ("The cheap loop, step {n} of at most {max}: work lead {lead} ({look}). It "
             "reads {uses}, and would show {shows}. Read the saved data or the code "
             "yourself, or run a toolbox check (`ascender case check {id} --tool T`){capture}. "
             "Then send the leads list with what the step found: \"ran\": {lead}, \"after\" "
             "(what it found), and each new fact with the file that holds it. A lead added "
             "now goes in as open, saying what it would show either way; a later step runs "
             "it. Ascender adds "
             "the step to the plan's step log; never edit the plan above its step log.")
LOOP_CAPTURE = ("; this lead is a capture: use the investigation skill's capture tool (the "
                "standing rule covers it)")
LOOP_BLOCK_WORK = ("The cheap loop has no lead it may run now. In the leads list, mark "
                   "{marks}, each with why, and send it (`ascender case leads {id} --file "
                   "F`). A lead blocked on a setup fix (`blocked: needs-setup`, `need: "
                   "capture`, and the `token_env` its capture reads) writes the setup item: "
                   "the finding then waits for the fix, and goes on by itself once it is "
                   "made.")
LOOP_RULED_IN_WORK = ("Lead {lead} ({look}) is ruled in. Write draft/answer.json from it and "
                      "the facts the leads cite (the investigation skill, step 6).")
LOOP_EXIT_WORK = ("The cheap loop stopped: {why}. If a costly step would answer it, take "
                  "its exit (the investigation skill, step 5, \"The exits\"): "
                  "`ascender case escalate {id} --to spotlights|simulator|rung3 --lead N` "
                  "starts a new round, and `ascender case untested {id} --lead N` names an "
                  "idea the simulator can't model. When BLIS says a lead's setting has no "
                  "effect, rule that lead out with BLIS's proof (`ascender case sim-check "
                  "{id} --lead N` writes it to a file the lead can cite). Else write "
                  "draft/answer.json from what the "
                  "leads found (the investigation skill, step 6). If it can't tell, say so: "
                  "the verdict asks the owner once every lead is closed (mark a cheap lead the "
                  "loop did not run because of a limit `blocked: needs-go`: a new round runs "
                  "it)."
                  "{left}")
#: The plan step of a round an exit started (ascender.cases.exits).
ESCALATED_WORK = ("This round was started for {words} (lead {lead}, {look}); what the exit "
                  "found is in {request}. Rewrite the study's plan.md for it (the "
                  "investigation skill, step 2), ending with its `## Case ledger` block. "
                  "{next}")
#: The steps where the agent works the finding's study, and so may send its
#: leads list again (ascender.cases.leads.setup_not_asked).
LEADS_STEPS = ("plan", "study", "collect", "draft", "verdict")
#: The command that records each step ({id}: the finding).
COMMANDS = {
    "pickup": "ascender cluster pick-up",
    "baselines": "ascender rules baselines-refresh",
    "refit": "ascender rules early-refit",
    "apply": "ascender inbox apply",
    "start": "ascender approvals --start-approved",
    "sync": "ascender case sync {id}",
    "open": "ascender case open {id}",
    "floor": "ascender case floor {id}",
    "plan": "ascender case plan {id}",
    "rung3": "ascender case rung3 {id}",
    "launch": "ascender case ask-launch {id} --prep P",
    "twin": "ascender sim twin --case {id} --day {day}",
    "traffic": "ascender sim traffic --case {id} --day {day}",
    "check": "ascender sim check --case {id}",
    "study": "ascender case draft {id}",
    "collect": "ascender case draft {id}",
    "draft": "ascender case draft {id}",
    "verdict": "ascender case verdict {id} --level L --reason R --workaround yes|no "
               "[--condition K=V ...] [--why FIELD=REASON ...]",
    "action": "ascender case action {id}",
    "stale": "ascender case stale-recommend {id} --choice C --because B [--evidence F ...]",
    "finish-reopen": "ascender case finish-reopen {id}",
}
FACTS = "ascender memory facts --case {id}"
#: Run first while a finding waits for a setup fix (ascender.preflight).
PREFLIGHT = "ascender preflight"
#: Run first (once a run) for a finding that asked you for a commit at Open.
RECHECK_COMMITS = "ascender case recheck-commits {id}"
NOTES = "ascender move-on notes {id}"
#: What the scheduled run does last. The close command names each request
#: this list shows (guide_requests.close_command), so one the page writes
#: after the run's last list stays open for the next run. Then the map's top
#: part, and last the notice: the daily view's top written again, and the
#: owner's notify command run once for a decision that started waiting
#: (ascender/notify.py; findings guide design, owner 2026-11-25, "Telling you").
LAST = ("ascender move-on requests --close", "ascender map --top", "ascender move-on notify")


class MoveOnError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# The list's shape (what `next_steps` returns, and `--json` prints)
# --------------------------------------------------------------------------- #
#
# {"schema": "move-on/1",
#  "unattended": bool,                  this session runs with ASCENDER_UNATTENDED
#  "rule": {"on": bool, "why": "<text>", "steps": [LIST step]},
#  "first": [{"command", "why"}],       once, at the start of the run, in order:
#                                       inbox apply, start-approved, a sync per
#                                       finding running a test
#  "simulator_busy": [case_id],         findings running a test now (case.json)
#  "flags_waiting": n,                  flags that wait to be grouped (the tick skill
#                                       groups them first)
#  "requests": [open request],          guide_requests.read_requests()["open"]
#  "request_problems": ["<text>"],      bad request files, and reading problems
#  "findings": [Entry],                 in progress: requested ones first (oldest
#                                       request first), then the map's order
#  "done": n,                           findings whose path ended (not listed)
#  "last": [command],                   what the run does last: the close command
#                                       naming each request listed here (ID:SHA),
#                                       then the map's top part
#  "case": "<ID>" | None,
#  "problems": ["<text>"]}              the map's problems
#
# Entry:
#   {"case_id", "title", "stage", "state" (the map's), "state_text",
#    "requested": [{"request_id", "step", "asked_at"}],
#    "step": a SESSION_STEPS key | None,   what to do now (or what would come next)
#    "map_step": a guide.STEPS name | None,
#    "label": "<the step in plain words>" | None,
#    "agent_work": "<what the agent does first>" | None,
#    "command": "<the command that records it>" | None,
#    "facts": "ascender memory facts --case ID",   read before the step
#    "notes": "ascender move-on notes ID",         Ascender's notes, after it
#    "may_go_on": bool,                     this session may do the step now
#    "stop": one of STOPS | None,           None when may_go_on
#    "why": "<one plain line>",
#    "items": [item_id],                    what waits on you, when it stops there
#    "hold": {"kind": "stuck" | "waiting-data", "why", "short", "clears", ...} | None,
#                                           stuck or waiting-data: what holds it, in a
#                                           few words (short), and what lets it go on;
#                                           "setup": the ability, when it waits for a
#                                           setup fix (holds.setup_hold)
#    "loop": {"on", "why", "stop", "next": {id, look, cost} | None, "block", "left",
#             "steps", "captures", "limits"} | None,
#                                           the cheap loop at a rung 1 study
#                                           (ascender.cases.loop.state); while it runs,
#                                           the step is "study" with "next lead: ...",
#                                           and its command is LOOP_COMMAND
#    "owner_note": "<text>" | None}         the owner sent the plan back (at its go or
#                                           the run's) and no plan was drafted since:
#                                           their note, or None (also with no note);
#                                           the plan step's agent_work names it
#    "why_lines": ["<line>", ...]           only on a paused finding the standing
#                                           rule's check sent to you: the "Why this
#                                           asks you" block (issue #36)


def _asks_commit(case: Mapping[str, Any]) -> bool:
    """At Open, and a `commit:` question to you is not answered yet (the same
    test as ascender.cases.stages.commit_questions)."""
    return case.get("status") == "open" and case.get("stage") == "open" and any(
        isinstance(b, Mapping) and not b.get("answered")
        and str(b.get("key", "")).startswith("commit:") and b.get("stage") in (None, "open")
        for b in case.get("blind_spots") or [])


def _blocking(f: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Open items that hold the finding where it is: those at a step not
    done yet. An item at a step already done (a hand-score or a decision
    fact after the verdict) waits on you, but Ascender can still go on."""
    return [w for s in f["steps"] if s["state"] in ("now", "todo", "maybe")
            for w in s["waits"]]


def _stop(entry: dict[str, Any], stop: str, why: str, items: Sequence[str] = ()
          ) -> dict[str, Any]:
    entry.update(may_go_on=False, stop=stop, why=why, items=list(items))
    return entry


def _sync_held(f: Mapping[str, Any]) -> bool:
    """The map shows a test running whose records can't be copied (its sync
    is stuck) as stuck; it still runs a test."""
    return f.get("state") == "stuck" and (f.get("hold") or {}).get("step") == "sync"


def _hold(entry: dict[str, Any], hold: Mapping[str, Any], *, step: Optional[str] = None
          ) -> dict[str, Any]:
    """Stop as stuck or waiting-data (ascender.cases.holds): the step stays
    named (what would come next), and `hold` says what lets it go on."""
    entry["hold"] = dict(hold, step=hold.get("step") or step)
    return _stop(entry, str(hold["kind"]), str(hold["why"]))


def _step_for(f: Mapping[str, Any], case: Mapping[str, Any], *, rule_covers: Callable[[str], bool]
              ) -> tuple[Optional[str], Optional[str], str]:
    """(step, stop, why) from the finding's stage and record. A step is
    what to do now; a stop is where it stops when there is none."""
    stage = case.get("stage")
    rung = guide._rung(case)
    if store.held_round(case):
        return "finish-reopen", None, ("it was reopened and still holds its old round (an "
                                       "approved plan, an answer or a verdict), so the plan "
                                       "step would refuse it; set the old round aside first")
    if stage == "open":
        return "open", None, "the code is not checked out yet"
    if stage == "plan":
        return "plan", None, "the finding has no test plan yet"
    if stage == "plan-review":
        if rule_covers(standing_rule.PLAN):
            return "plan", None, ("the plan was drafted before the standing rule was on; "
                                  "recording it again lets the rule approve it")
        return None, "unclear", "it is at plan review and no item asks for the plan's go"
    if stage == "run":
        if case.get("waiting") == store.WAITING[0]:
            return None, "question", "it waits for your test cluster (rung 3)"
        if rung == 1:
            from ascender.cases import exits as exits_mod
            if exits_mod.spotlights_round(case):
                # A round an exit started for a Spotlights search: its run is
                # the search, launched like a simulator run (its go asks you).
                return _launch_step(case, rule_covers, "the Spotlights search")
            return "study", None, "rung 1: the study needs no simulator"
        if rung == 3:
            r3 = case.get("rung3") or {}
            if r3.get("imported") or (r3.get("ended") or {}).get("as"):
                return "draft", None, "the test cluster's part is over"
            return "rung3", None, "rung 3: the hand-off to your test cluster is not written"
        if rung == 2:
            return _launch_step(case, rule_covers, "the simulator run")
        return None, "unclear", "it is at the test run and its plan names no rung"
    if stage == "draft-answer":
        return "draft", None, "the draft answer is not final yet"
    if stage == "verdict":
        v = case.get("verdict") or {}
        if not v:
            return "verdict", None, "the answer is final and has no verdict yet"
        if v.get("level") in guide.CLOSE_AFTER_VERDICT:
            return None, "end", "the verdict ends it"
        return "action", None, "the verdict calls for a work item, not drafted yet"
    return None, "end", "the path ended"


def _owner_only_plan(case: Mapping[str, Any], kind: str) -> bool:
    """A plan go card the standing rule never approves (a Spotlights round,
    owner's D4; ascender.cases.exits.owner_only): recording it again does
    nothing, so its go waits on the owner."""
    if kind != "plan-approval":
        return False
    from ascender.cases import exits as exits_mod
    return exits_mod.owner_only(case, (case.get("plan") or {}).get("fields")) is not None


def _launch_step(case: Mapping[str, Any], rule_covers: Callable[[str], bool], what: str
                 ) -> tuple[Optional[str], Optional[str], str]:
    """The run's step when the run is a launch (a rung 2 simulator run, or a
    Spotlights round's search): prepare it, start it once approved, or
    collect it once it ended."""
    launches = [l for l in case.get("launches") or [] if isinstance(l, Mapping)]
    started = {l.get("prep_id") for l in launches}
    waiting = [a for a in case.get("approvals") or [] if isinstance(a, Mapping)
               and a.get("kind") == "launch" and a.get("prep_id") not in started]
    # A run approved under the standing rule starts only while the rule
    # still covers launches (stages.launch refuses it otherwise, and
    # says to prepare it again and ask for the owner's go).
    can_start = [a for a in waiting if a.get("source") != standing_rule.SOURCE
                 or rule_covers(standing_rule.LAUNCH)]
    if can_start:
        return "start", None, "a run is approved and not started yet"
    if any(l.get("state") in RUN_FINISHED for l in launches):
        return "collect", None, f"{what} ended"
    if waiting:
        return "launch", None, ("its run was approved under the standing rule, which "
                                "no longer covers it: prepare it again, and its go "
                                "asks you")
    return "launch", None, f"{what} is not prepared yet"


#: The rung 2 run's launch step, once its pool twin passed its check (#209).
SIM_LAUNCH_WORK = ("The pool twin passed its check. Write the experiment request for the "
                   "`blis` run (capability `blis`; semantics: case {id}, the plan's one "
                   "change as setting, value and, for one side of a split pool, role, and the "
                   "workspace), then submit and prepare it (the investigation skill, step 4, "
                   "and its runtime-protocol.md). Ascender computes the run's cost at prepare. "
                   "Use the prep ID it gives in the command.")
#: Added when the plan names a vLLM setting with no value (#209, phase 6):
#: one run tries every value the plan lists for it (a sweep).
SIM_SWEEP_WORK = (" The plan names {setting} with no value, so Ascender listed the values "
                  "to try ({values}): give them as the change's `values` (a list), not "
                  "`value`, and one run tries them all against the twin's current value, "
                  "then `blis front` ranks them, and compare.json names the best value for "
                  "the finding's goal.")
#: Added when the plan names load xk with no k (#209, phase 7): one run tries
#: the default loads.
SIM_LOAD_WORK = (" The plan names {setting} with no k, so the run tries the loads {values} "
                 "(today's requests times each): give them as the change's `values` (a list), "
                 "and one run tries them all against today's load, each with BLIS's settle "
                 "detector, and compare.json names the first k where a goal met today is "
                 "missed or the twin overloads.")
#: The rung 2 round's answer when its pool twin failed (#209; exits.twin_failed).
SIM_FAILED_WORK = ("The simulator can't answer this round: {why}. That is the round's "
                   "answer. Name the plan's idea as untested, with that reason "
                   "(`ascender case untested {id} --lead N`, N the lead the round is for), "
                   "then write draft/answer.json saying the simulator could not answer, why, "
                   "and naming the idea as untested (the investigation skill, step 6).")


#: The study's agent work when a lead names a router setting and the pool
#: twin of the problem's day is not built yet (#209).
ROUTER_TWIN_WORK = ("Lead {lead} names the router setting {setting}. sim_check answers for a "
                    "router setting only from the finding's pool twin (`blis run --check` "
                    "with the change written in), so build the twin first: run the command "
                    "(the saved config and `blis run --check` only). Then the study's exit "
                    "can ask BLIS: `ascender case escalate {id} --to simulator --lead {lead} "
                    "--measured FILE --value V`.")


def _router_twin(ws: Path, case: Mapping[str, Any],
                 environ: Optional[Mapping[str, str]] = None) -> Optional[dict[str, Any]]:
    """At a rung 1 study: the first lead that names one router setting (a
    router lead's, or a software-settings lead's setting shaped like a
    router path; not ruled out, vetoed or named untested already), when the
    finding's pool twin of its problem day is not built yet. sim_check
    answers for a router setting only from the twin, and the simulator exit
    and the rung 2 plan need its yes, so the twin comes first (exits.
    twin_step). Not when the twin can't be built for now (exits.
    twin_blocked: its last try was refused since the newest day, or this
    session may not build it): then the study goes on without it, and the
    idea may be named untested with that reason. {"lead", "setting",
    "day"}, or None. Reads only."""
    if case.get("rung") != 1:
        return None
    from ascender.cases import exits, leads as leads_mod
    rows = (leads_mod.read(ws, case["case_id"]) or {}).get("leads") or []
    named = {str(i.get("lead")) for i in case.get("untested") or [] if isinstance(i, Mapping)}
    for x in rows:
        setting = exits.router_lead(x) if isinstance(x, Mapping) else None
        if setting is None or str(x.get("id")) in named:
            continue
        # Only now the twin's files are read (ascender.sim loads BLIS's lock).
        if exits.twin_step(ws, case) is None or exits.twin_blocked(ws, case, environ):
            return None
        return {"lead": x.get("id"), "setting": setting,
                "day": (case.get("baseline") or {}).get("snapshot_id")}
    return None


#: The agent work when a round the simulator exit started for a router
#: setting has no pool twin of its problem day before its plan (#209).
PLAN_TWIN_WORK = ("This round is for the router setting {setting}. Its rung 2 plan asks "
                  "sim_check for it again on the pool twin of the finding's problem day, "
                  "and that twin is not built (say, the problem day changed with a "
                  "re-baseline): run the command (the saved config and `blis run --check` "
                  "only). Then draft the plan (`ascender case plan {id}`).")


def _plan_twin(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Before the plan of a round the simulator exit started for a router
    setting (exits.router_escalation): the pool twin of the problem's day,
    when it is not built yet (exits.twin_step). record_plan asks sim_check
    for the setting on that twin only (plan decision 3), so after a
    re-baseline the twin is built again first. {"setting", "day", "why"},
    or None. Reads only."""
    if case.get("stage") != "plan":
        return None
    from ascender.cases import exits
    setting = exits.router_escalation(ws, case)
    if setting is None or exits.twin_step(ws, case) is None:
        return None
    day = (case.get("baseline") or {}).get("snapshot_id")
    return {"setting": setting, "day": day,
            "why": (f"this round is for the router setting {setting}, and its plan's "
                    f"sim_check answers for it only from the pool twin of the problem's day "
                    f"({day}), not built yet")}


def _loop_at_exit(lp: Optional[Mapping[str, Any]]) -> bool:
    """Whether the study is at its end, where its exits are taken: no cheap
    loop, or a loop that stopped with no lead to work or mark (_loop_entry,
    LOOP_EXIT_WORK)."""
    if lp is None or not lp.get("on"):
        return True
    if lp.get("next") or lp.get("stop") in ("list-unreadable", "ruled-in"):
        return False
    return not (lp.get("stop") == "no-lead" and lp.get("block"))


def _sim_chain(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Before a rung 2 round's `blis` run is prepared (issue #209): the
    finding's pool twin, from the config saved on the problem's day (the
    finding's baseline snapshot), its traffic, and its check, each a step
    that writes its own file, so a later session picks up where this one
    stopped. Then the run itself (None: the launch step, as before).
    {"step", "why", "day", "work"} for the next box, or {"stop", "why"}.
    A failed box (the twin or its traffic can't represent the pool, BLIS
    refused the twin, its check failed or scored nothing) makes the round's
    answer: the draft step, with the reason. A twin, traffic or check of
    another day than the problem's (say, after a re-baseline) is stale: the
    twin step for the problem's day comes again.
    With no study folder, None (the launch step, as before). Reads only."""
    from ascender.cases import exits
    from ascender.sim import check as CK, traffic as TR, twin as T
    sp = T.study_of(ws, case)
    if sp is None or not sp.is_dir():
        return None
    cid = case["case_id"]
    day = (case.get("baseline") or {}).get("snapshot_id")
    if not day:
        return {"stop": "unclear", "why": "the simulator run needs the pool twin of the "
                "problem's day, and the finding names no day (no baseline snapshot)"}
    from ascender.sim import recheck as RC
    gate = RC.gate(ws)
    if gate["state"] != "ok":
        # After the owner moved the BLIS pin: the recheck and the owner's yes
        # come before this round's twin, check and run use the new binary
        # (building the twin runs it), and before a refusal by it is taken
        # as the round's answer.
        return {"stop": "question", "why": gate["why"]}
    failed = exits.twin_failed(ws, case)
    if failed is not None:
        return {"step": "draft", "why": f"the simulator can't answer this round: {failed}",
                "work": SIM_FAILED_WORK.format(why=failed, id=cid)}
    twin = T.found(sp)
    if twin is None:
        return {"step": "twin", "day": day, "why": "the simulator run needs the finding's pool "
                f"twin, built from the config saved on the problem's day ({day})"}
    try:
        rec = json.loads((twin / T.RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = None
    tday = rec.get("day") if isinstance(rec, Mapping) else None
    if tday != day:
        # Plan decision 3: the twin is of the problem's day. One of another
        # day (built before a re-baseline), with its traffic and check, is
        # stale: build it again for the problem's day.
        return {"step": "twin", "day": day, "why": "the pool twin in the study was built for "
                f"{tday or 'an unknown day'}, and the finding's problem day is {day}: build "
                f"it again from the config saved on {day} (its old traffic and check are "
                "not used)"}
    if not ((rec or {}).get("check") or {}).get("valid"):
        return {"step": "twin", "day": day, "why": "`blis run --check` could not run "
                "on the pool twin when it was built, so it is not checked; build it again"}
    try:
        trec = json.loads((twin / TR.RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        trec = None
    if not (twin / TR.TRAFFIC).is_file() or not isinstance(trec, Mapping) \
            or trec.get("day") != day:
        return {"step": "traffic", "day": day, "why": "the pool twin has no traffic "
                f"yet: the problem's hours on {day}, rebuilt from the saved series"}
    doc, why = CK.current(twin, day=day)
    if doc is None:
        return {"step": "check", "why": f"the pool twin is not checked against its day: {why}"}
    now = CK.outcome(case, doc)
    if now["outcome"] == "waits":
        return {"stop": "question", "why": "whether the pool twin matches its day waits on "
                f"you: {now['why']}"}
    if now["outcome"] != "passed":
        return {"stop": "unclear", "why": f"the pool twin's check says {now['outcome']!r}: "
                f"{now['why']}"}
    return None


def _nobody_can_tell(case: Mapping[str, Any]) -> list[str]:
    """The keys of values asked at the verdict (the answer could not tell;
    ASK_CMD) that you answered "nobody can tell". Then only a session with
    you goes on: the verdict refuses "can't tell" unattended, and whether to
    try again is your choice (design, "Your input"). A value asked earlier
    (say the commit, when the code was checked out) does not count here."""
    out = []
    for b in case.get("blind_spots") or []:
        if isinstance(b, Mapping) and b.get("stage") == "verdict" \
                and (b.get("answered") or {}).get("choice") == "unknown":
            out.append(str(b.get("key")))
    return out


#: What the agent does when the owner sent the plan back ({said}: their
#: note, in quotes, or that they gave none; {from_}: " from that note", or "").
REDRAFT_WORK = ("The owner sent the plan back{said}. Redraft plan.md{from_} (the "
                "investigation skill, steps 0 to 2), ending with its `## Case ledger` block.")


def _sent_back(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The owner's newest send-back of the plan, while it waits on a
    redraft: at stage Plan, a `plan-reworked` event from a person (chat, the
    inbox or the page) newer than the newest `plan-drafted` event. Then
    {"note": the note or None, "event_id"}; else None (findings guide
    design, owner 2026-11-25: "Change the plan takes a note; Ascender
    redrafts the plan on the next run"). Reads the finding's events only."""
    if case.get("stage") != "plan":
        return None
    try:
        evs = store.LocalWorkQueue(ws).events(case["case_id"])
    except (OSError, ValueError, KeyError):
        return None
    last: Optional[Mapping[str, Any]] = None
    for ev in evs:
        if ev.get("kind") == "plan-drafted":
            last = None
        elif ev.get("kind") == "plan-reworked" and ev.get("source") in ledger.HUMAN_SOURCES:
            last = ev
    if last is None:
        return None
    note = (last.get("detail") or {}).get("note")
    note = " ".join(str(note).split()) if note is not None else ""
    return {"note": note or None, "event_id": last.get("event_id")}


def _redraft_work(note: Optional[str]) -> str:
    """The plan step's agent work after a send-back. The note is the
    owner's words, as text only: it never goes into a command."""
    if note:
        return REDRAFT_WORK.format(said=f': "{note}"', from_=" from that note")
    return REDRAFT_WORK.format(said=" (with no note)", from_="")


def _sweep_work(case: Mapping[str, Any]) -> str:
    """SIM_SWEEP_WORK for each setting the plan lists candidate values for
    (the plan's `sim_candidates`, stages.record_plan), or ""."""
    out = []
    for setting, c in (((case.get("plan") or {}).get("sim_candidates")) or {}).items():
        vals = c.get("values") if isinstance(c, Mapping) else None
        if vals and c.get("type") == "load":
            out.append(SIM_LOAD_WORK.format(setting=setting,
                                            values=", ".join(f"{v:g}" for v in vals)))
        elif vals:
            out.append(SIM_SWEEP_WORK.format(
                setting=setting, values=", ".join(
                    ("true" if v else "false") if isinstance(v, bool) else str(v)
                    for v in vals)))
    return "".join(out)


def _has_study(ws: Path, case: Mapping[str, Any]) -> bool:
    """Whether the finding's study folder is there (ascender.sim.twin)."""
    from ascender.sim import twin as T
    sp = T.study_of(ws, case)
    return sp is not None and sp.is_dir()


def _entry(ws: Path, f: Mapping[str, Any], case: Mapping[str, Any], *,
           busy: Sequence[str], requested: Sequence[Mapping[str, Any]],
           environ: Optional[Mapping[str, str]], unattended_: bool,
           rule_covers: Callable[[str], bool], sim_lock: Optional[str] = None
           ) -> dict[str, Any]:
    cid = f["case_id"]
    sim_day: Optional[str] = None    # the problem's day, for the twin and traffic steps
    sim_work: Optional[str] = None   # the rung 2 run's own agent work (#209)
    wait: Optional[dict[str, Any]] = None    # waiting for data, once the step is known
    loop_now: Optional[dict[str, Any]] = None    # the cheap loop, at a rung 1 study
    e: dict[str, Any] = {
        "case_id": cid, "title": f["title"], "stage": f["stage"], "state": f["state"],
        "state_text": f["state_text"], "requested": list(requested), "step": None,
        "map_step": None, "label": None, "agent_work": None, "command": None,
        "facts": FACTS.format(id=cid), "notes": NOTES.format(id=cid), "may_go_on": False,
        "stop": None, "why": "", "items": [], "owner_note": None, "hold": None,
        "loop": None}
    sent_back = _sent_back(ws, case)
    if sent_back is not None:
        e["owner_note"] = sent_back["note"]
    st = f["state"]
    if st == "running" or _sync_held(f):
        held = holds.stuck(ws, case, "sync")
        if held is not None:
            return _hold(e, held)
        return _stop(e, "running", f["state_text"])
    answered = [w for w in f.get("answered") or []]
    if answered:
        if unattended_ and all(w["kind"] in NEEDS_SOMEONE for w in answered):
            return _stop(e, "session", "your answer is in, and it needs someone present "
                         "(rung 3, or filing on GitHub): a session with you acts on it",
                         [w["item_id"] for w in answered])
        step, why = "apply", "your answer is in; Ascender acts on it first"
    else:
        rec = case.get("stale") or {}
        if st == "paused" and case.get("waiting") == store.PAUSED_STALE and rec \
                and not rec.get("choice") and not rec.get("recommendation"):
            step, why = "stale", ("a change paused it, and Ascender has not looked at the "
                                  "change yet")
        else:
            if st in ("test-cluster", "paused"):
                _stop(e, "question", f["state_text"], [w["item_id"] for w in _blocking(f)])
                # The standing rule's whole answer, when it is why this asks
                # (issue #36): the step, its checks, which one said no.
                rec = guide.stale_recommendation(case) if st == "paused" else None
                if rec and rec.get("why_lines"):
                    e["why_lines"] = list(rec["why_lines"])
                return e
            parked = None
            if case.get("waiting") == store.PARKED:
                from ascender.cases import versions
                parked = versions.park_check(ws, case)
                if parked["held"]:
                    return _stop(e, "parked", parked["why"])
            block = _blocking(f)
            goes = [w for w in block if w["need"] == "go"]
            # A plan or draft carded before the rule was on: recording it again
            # lets the rule approve it (stages: record_plan, draft_ready), unless
            # the owner already answered it (then it is "answered", above).
            again = {"plan-approval": ("plan", standing_rule.PLAN),
                     "draft-approval": ("draft", standing_rule.DRAFT)}
            if goes and len({w["kind"] for w in block}) == 1 and goes[0]["kind"] in again \
                    and len(goes) == len(block) and rule_covers(again[goes[0]["kind"]][1]) \
                    and not _owner_only_plan(case, goes[0]["kind"]):
                step = again[goes[0]["kind"]][0]
                why = "its go card was written before the standing rule was on"
            elif goes:
                return _stop(e, "go", "a go waits on you: " + "; ".join(
                    dict.fromkeys(w["what"] for w in goes)), [w["item_id"] for w in goes])
            elif block:
                return _stop(e, "question", "your input waits: " + "; ".join(
                    dict.fromkeys(w["what"] for w in block)), [w["item_id"] for w in block])
            else:
                step, stop, why = _step_for(f, case, rule_covers=rule_covers)
                if step == "launch" and case.get("rung") == 2:
                    # The rung 2 run is the `blis` run on the pool twin (#209):
                    # its twin, traffic and check come first.
                    chain = _sim_chain(ws, case)
                    if chain is not None and chain.get("stop"):
                        return _stop(e, chain["stop"], chain["why"])
                    if chain is not None:
                        step, why = chain["step"], chain["why"]
                        sim_day, sim_work = chain.get("day"), chain.get("work")
                    elif _has_study(ws, case):
                        sim_work = SIM_LAUNCH_WORK.format(id=cid) + _sweep_work(case)
                if step is None:
                    return _stop(e, stop or "unclear", why)
                if step == "study":
                    # Rung 1: the cheap loop, while the plan's go covers it.
                    from ascender.cases import loop as loop_mod
                    loop_now = loop_mod.state(ws, case, environ=environ,
                                              rule_covers=rule_covers)
                    if loop_now["on"]:
                        why = loop_now["why"]
                    rt = _router_twin(ws, case, environ) if _loop_at_exit(loop_now) else None
                    if rt is not None:
                        # A router setting's sim_check answer comes from the
                        # pool twin: build it before the simulator exit (#209).
                        step, sim_day, loop_now = "twin", rt["day"], None
                        why = (f"lead {rt['lead']} names the router setting {rt['setting']}, "
                               "and sim_check answers for it only from the pool twin of the "
                               f"problem's day ({rt['day']}), not built yet")
                        sim_work = ROUTER_TWIN_WORK.format(lead=rt["lead"],
                                                           setting=rt["setting"], id=cid)
                if step == "plan":
                    # The floor (ascender/survey.py) runs before the round's plan.
                    from ascender import survey
                    due = survey.floor_due(ws, case)
                    if due is not None:
                        step, why = "floor", due
                    else:
                        pt = _plan_twin(ws, case)
                        if pt is not None:
                            step, sim_day, why = "twin", pt["day"], pt["why"]
                            sim_work = PLAN_TWIN_WORK.format(setting=pt["setting"], id=cid)
                wait = holds.setup_hold(ws, case) or holds.waiting(ws, case)
                if parked is not None and step == "open":
                    why = parked["why"]
                nobody = _nobody_can_tell(case) if step == "verdict" else []
                if nobody and unattended_:
                    return _stop(e, "session", (
                        "you said nobody can tell " + ", ".join(nobody) + "; a \"can't tell\" "
                        "verdict, or trying again, needs a session with you here"))
    work = AGENT_WORK.get(step)
    e.update(step=step, map_step=MAP_STEP[step], label=standing_rule.SESSION_TEXT[step],
             agent_work=work.replace("{id}", cid) if work else None,
             command=COMMANDS[step].format(id=cid, day=sim_day or "D"))
    if sim_work is not None:
        e["agent_work"] = sim_work
    if step == "plan" and case.get("stage") == "plan-review":
        e["agent_work"] = None
    elif step == "plan" and sent_back is not None:
        e["agent_work"] = _redraft_work(sent_back["note"])
    elif step == "plan" and isinstance(case.get("escalation"), Mapping) \
            and case["escalation"].get("to"):
        from ascender.cases import exits as exits_mod
        esc = case["escalation"]
        e["agent_work"] = ESCALATED_WORK.format(
            words=exits_mod.EXIT_WORDS.get(esc["to"], esc["to"]), lead=esc.get("lead"),
            look=esc.get("look"), request=esc.get("request"),
            next=exits_mod.next_text(cid, str(esc["to"])))
    elif step == "launch" and case.get("rung") != 2:
        from ascender.cases import exits as exits_mod
        esc = exits_mod.spotlights_round(case)
        if esc is not None:
            e["agent_work"] = exits_mod.launch_text(cid, esc)
    if loop_now is not None:
        _loop_entry(e, loop_now)
    if wait is None and e["agent_work"] and step in LEADS_STEPS:
        # A lead waited its turn for a setup fix while another fix held the
        # finding; that wait is over now, so the next leads update asks.
        from ascender.cases import leads as leads_mod
        ids = leads_mod.setup_not_asked(ws, case)
        if ids:
            e["agent_work"] = (
                f"First, send the leads list again (`ascender case leads {cid} --file F`; "
                f"the same list is fine): lead{'s' if len(ids) > 1 else ''} "
                f"{', '.join(map(str, ids))} "
                f"{'waits' if len(ids) == 1 else 'wait'} for a setup fix Ascender has not "
                "asked for yet, and the update asks for it. Then: " + e["agent_work"])
    if wait is not None:
        return _hold(e, wait, step=step)
    held = holds.stuck(ws, case, step)
    if held is not None:
        return _hold(e, held)
    ok, may_why = standing_rule.session_may(ws, step, environ)
    if not ok:
        return _stop(e, "session", f"{why}; {may_why}")
    if step in SIM_STEPS and busy:
        return _stop(e, "busy", "a simulator run is already going (finding "
                     + ", ".join(busy) + "); one at a time, so this waits for the next run")
    if step in SIM_STEPS and sim_lock:
        return _stop(e, "busy", f"a BLIS run is already going ({sim_lock}); one at a time, "
                     "so this waits for the next run")
    e.update(may_go_on=True, stop=None, why=f"{why}; {may_why}")
    return e


def _loop_entry(e: dict[str, Any], lp: Mapping[str, Any]) -> None:
    """The study step while the cheap loop runs (ascender.cases.loop): the
    next lead to work, the leads to mark blocked, or the loop's end."""
    cid = e["case_id"]
    lim = lp.get("limits") or {}
    e["loop"] = {"on": lp["on"], "why": lp["why"], "stop": lp.get("stop"),
                 "next": ({k: lp["next"].get(k) for k in ("id", "look", "cost")}
                          if lp.get("next") else None),
                 "block": list(lp.get("block") or []), "left": list(lp.get("left") or []),
                 "steps": lp.get("steps"), "captures": lp.get("captures"),
                 "limits": {k: lim.get(k) for k in ("steps", "captures")} if lim else None}
    if not lp["on"]:
        return
    x = lp.get("next")
    if x:
        e["agent_work"] = LOOP_WORK.format(
            n=int(lp["steps"]) + 1, max=lim["steps"], lead=x["id"], look=x.get("look"),
            uses=x.get("uses"), shows=x.get("shows"), id=cid,
            capture=LOOP_CAPTURE if x.get("cost") == "capture" else "")
        e["command"] = LOOP_COMMAND.format(id=cid)
        return
    if lp.get("stop") == "no-lead" and lp.get("block"):
        marks = "; ".join(f"lead {b['lead']} ({b['look']}) `blocked: {b['blocked']}`"
                          + (f" (`need: {b['need']}`)" if b.get("need") else "")
                          + f": {b['why']}" for b in lp["block"])
        e["agent_work"] = LOOP_BLOCK_WORK.format(marks=marks, id=cid)
        e["command"] = LOOP_COMMAND.format(id=cid)
        return
    if lp.get("stop") == "list-unreadable":
        e["agent_work"] = f"{lp['why']} Nothing else is done for this finding until it is."
        return
    if lp.get("stop") == "ruled-in":
        r = lp.get("ruled_in") or {}
        e["agent_work"] = LOOP_RULED_IN_WORK.format(lead=r.get("id"), look=r.get("look"))
        return
    left = lp.get("left") or []
    e["agent_work"] = LOOP_EXIT_WORK.format(
        why=lp["why"].removeprefix("the loop stopped: "), id=cid,
        left=(" Leads it could not run: " + "; ".join(
            f"lead {r['lead']} ({r['look']}): {r['why']}" for r in left) + ".") if left else "")


def next_steps(workspace: Path, *, case_id: Optional[str] = None,
               environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The list (the shape above), read fresh. Writes nothing. With
    `case_id`, that one finding only (MoveOnError when there is none)."""
    ws = Path(workspace)
    try:
        doc = guide.build_map(ws, case_id=case_id)
    except guide.GuideError as exc:
        raise MoveOnError(str(exc)) from None
    unattended_ = unattended.is_set(environ)
    try:
        rs = standing_rule.state(ws)
        rule = {"on": rs["on"], "why": rs["why"], "steps": list(rs["steps"])}
    except standing_rule.RuleError as exc:
        rule = {"on": False, "why": f"the standing rule can't be read ({exc})", "steps": []}

    def rule_covers(step: str) -> bool:
        return standing_rule.covers(ws, step).ok

    reqs = guide_requests.read_requests(ws)
    requested = guide_requests.requested_steps(ws, reqs)
    q = store.LocalWorkQueue(ws)
    # Busy across the whole workspace, also with --case.
    whole = doc if case_id is None else guide.build_map(ws)
    busy = [f["case_id"] for f in whole["findings"] if f["state"] == "running"
            or _sync_held(f)]
    from ascender.sim import lock as lock_mod
    held = lock_mod.holder(ws)
    sim_lock = lock_mod.words(held) if held else None
    entries = [_entry(ws, f, q.get(f["case_id"]), busy=busy,
                      requested=requested.get(f["case_id"], []), environ=environ,
                      unattended_=unattended_, rule_covers=rule_covers, sim_lock=sim_lock)
               for f in doc["findings"]]
    first_ask = {}
    for e in entries:
        if e["requested"]:
            first_ask[e["case_id"]] = min(r["asked_at"] for r in e["requested"])
    entries.sort(key=lambda e: (0, first_ask[e["case_id"]]) if e["case_id"] in first_ask
                 else (1, ""))
    first = [{"command": COMMANDS["pickup"], "why": "put the cluster changes the daily check "
                                                    "found into cluster.yaml (under the "
                                                    "standing rule; the rest wait on you)"},
             {"command": COMMANDS["baselines"], "why": "redraft early baselines from the new "
                                                       "day and put them in use (under the "
                                                       "standing rule; else the inbox asks)"},
             {"command": COMMANDS["refit"], "why": "offer a refit for a pool fitted from "
                                                   "little data, once full days are stored"},
             *([{"command": PREFLIGHT, "why": "check again what this machine can do: a "
                                              "finding waits for a setup fix, and goes on "
                                              "once the check says it is ready"}]
               if any((e.get("hold") or {}).get("setup") for e in entries)
               or any(o.get("kind") == "setup" for o in whole.get("other") or []) else []),
             {"command": COMMANDS["apply"], "why": "act on the answers you wrote"},
             {"command": COMMANDS["start"], "why": "start a run you already approved, when "
                                                   "the simulator is free"}]
    # Every finding running a test, also with --case: busy is workspace-wide,
    # and entries hold only the one finding then.
    stuck_sync = {c for c in busy if holds.stuck(ws, q.get(c), "sync") is not None}
    first += [{"command": COMMANDS["sync"].format(id=c),
               "why": "copy its run's records, to see whether the test ended"} for c in busy
              if c not in stuck_sync]
    first += [{"command": RECHECK_COMMITS.format(id=e["case_id"]),
               "why": "look again for the commit it asked you for: a new snapshot may name it"}
              for e in entries if _asks_commit(q.get(e["case_id"]))]
    flags = (((whole.get("top") or {}).get("latest_flags") or {}).get("pending_now"))
    if flags is None:
        from ascender.cases import group
        try:
            flags = len(group.read_pending(ws))
        except (OSError, ValueError, TypeError, AttributeError):
            flags = 0
    return {"schema": SCHEMA, "unattended": unattended_, "rule": rule, "first": first,
            "simulator_busy": busy, "flags_waiting": int(flags or 0),
            "requests": reqs["open"],
            "request_problems": [f"{b['file']}: {b['why']}" for b in reqs["bad"]]
            + list(reqs["problems"]),
            "findings": entries, "done": len(doc["done"]),
            "last": [guide_requests.close_command(reqs["open"]), *LAST[1:]],
            "case": case_id, "problems": list(doc.get("problems") or [])}


# --------------------------------------------------------------------------- #
# Text, notes, the command (build step 3 worker: lines, write_notes)
# --------------------------------------------------------------------------- #


#: Where a finding stops, in plain words (lines()).
STOP_TEXT = {
    "go": "a go waits on you",
    "question": "your input waits",
    "running": "a test is running",
    "busy": "the simulator is busy",
    "session": "it needs a session with you here",
    "parked": "parked until the evidence changes",
    "stuck": "stuck: its step refused, and nothing changed since",
    "waiting-data": "it waits for a day's data",
    "end": "nothing is left for Ascender",
    "unclear": "the records don't say what comes next",
}
#: A stuck finding whose hold is a setup fix (holds.setup_hold) says so.
SETUP_STOP_TEXT = "it waits for a setup fix"


def _cmd_text(command: str) -> str:
    return f"`{command}`"


def lines(doc: Mapping[str, Any]) -> list[str]:
    """The list as text lines a person (or the agent) reads. Says
    "finding", never "case", except inside commands and IDs."""
    out: list[str] = []
    rule = doc.get("rule") or {}
    who = "unattended (nobody is here)" if doc.get("unattended") else "with you here"
    why = str(rule.get("why") or "")
    if not why.startswith("the standing rule is "):
        why = f"the standing rule is {'on' if rule.get('on') else 'off'}" + \
            (f" ({why})" if why else "")
    out.append(f"Moving on: {why}; this session runs {who}.")
    if doc.get("case"):
        out.append(f"One finding only: {doc['case']}.")
    out.append("First, run:")
    for f in doc.get("first") or []:
        out.append(f"  {_cmd_text(f['command'])}: {f['why']}")
    n = int(doc.get("flags_waiting") or 0)
    if n:
        out.append(f"{n} flag{'s wait' if n != 1 else ' waits'} to be grouped: group them "
                   "first, as the grouping playbook says.")
    reqs = doc.get("requests") or []
    if reqs:
        out.append(f"Asked from the page ({len(reqs)}):")
        for r in reqs:
            steps = ", ".join(f"{s['case_id']} {s['step']}" for s in r.get("steps") or [])
            out.append(f"  {r.get('request_id')} ({r.get('asked_at')}): {steps}")
    for p in doc.get("request_problems") or []:
        out.append(f"Not a request, never acted on: {p}")
    entries = doc.get("findings") or []
    if not entries:
        out.append("No finding is in progress.")
    else:
        out.append(f"{len(entries)} finding{'s' if len(entries) != 1 else ''} in progress:")
    for e in entries:
        out.append(f"- {e['case_id']}: {e.get('title') or ''}".rstrip())
        if e.get("requested"):
            asked = ", ".join(dict.fromkeys(r["step"] for r in e["requested"]))
            out.append(f"  Asked from the page: {asked}.")
        if e.get("owner_note"):
            out.append(f"  The owner's note on the plan: \"{e['owner_note']}\"")
        if e.get("may_go_on"):
            out.append(f"  Next: {e.get('label')}.")
            out.append(f"  Facts first: {_cmd_text(e['facts'])}")
            if e.get("agent_work"):
                out.append(f"  Do: {e['agent_work']}")
            if e.get("command"):
                out.append(f"  Then run: {_cmd_text(e['command'])}")
            out.append(f"  Why: {e.get('why')}")
        else:
            stop = e.get("stop") or "unclear"
            said, why = STOP_TEXT.get(stop, stop), str(e.get("why") or "")
            if (e.get("hold") or {}).get("setup"):
                said = SETUP_STOP_TEXT
            if why.startswith(said):
                out.append(f"  Stops: {why}.")
            else:
                out.append(f"  Stops: {said}.")
                out.append(f"  Why: {why}")
            out += [f"    {x}" for x in e.get("why_lines") or []]
            if stop == "unclear":
                out.append(f"  See {_cmd_text('ascender case show ' + e['case_id'])}.")
            if (e.get("hold") or {}).get("clears"):
                out.append(f"  Goes on: {e['hold']['clears']}")
            if e.get("items"):
                out.append("  Waits: item " + ", item ".join(e["items"]) + ".")
    if entries:
        out.append(f"After each step, list again; then write Ascender's notes on each finding "
                   f"that moved: {_cmd_text(NOTES.format(id='ID'))} (the text on stdin).")
    done = int(doc.get("done") or 0)
    if done:
        out.append(f"{done} finding{'s are' if done != 1 else ' is'} done (not listed here; "
                   f"{_cmd_text('ascender map')} shows them).")
    out.append("Last, run:")
    for c in doc.get("last") or []:
        out.append(f"  {_cmd_text(c)}")
    for p in doc.get("problems") or []:
        out.append(f"Problem: {p}")
    return out


def _refuse_link(p: Path, what: str, *, want_dir: bool) -> bool:
    """False when `p` is not there; MoveOnError when it is a link or not
    the kind of thing it should be (lstat: a link is never followed)."""
    import stat
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise MoveOnError(f"{what} can't be read ({exc})") from None
    ok = stat.S_ISDIR(st.st_mode) if want_dir else stat.S_ISREG(st.st_mode)
    if not ok:
        kind = "a folder" if want_dir else "a regular file"
        raise MoveOnError(f"{what} is not {kind} (a link?); nothing was written")
    return True


def write_notes(workspace: Path, case_id: str, text: str, *, by: str) -> Path:
    """Write Ascender's notes on one finding to cases/<id>/guide-notes.md
    (design, "Ascender's notes": the cost, how sure we are, what is still
    unknown; rewritten when the finding moves on). The finding must exist.
    Refuses a link or a non-regular file there; cuts nothing silently (over
    guide.MAX_NOTES_BYTES is refused); writes temp then rename. Writes no
    state: the map never reads one from the notes."""
    from detectors.core import files
    ws = Path(workspace)
    cid = str(case_id or "")
    if not guide._SAFE_NAME.match(cid):
        raise MoveOnError(f"{cid!r} is not a finding ID")
    if not str(by or "").strip():
        raise MoveOnError("say who wrote the notes (--by)")
    body = str(text or "")
    if not body.strip():
        raise MoveOnError("the notes are empty; nothing was written")
    size = len(body.encode("utf-8"))
    if size > guide.MAX_NOTES_BYTES:
        raise MoveOnError(f"the notes are {size} bytes, over {guide.MAX_NOTES_BYTES}; nothing "
                          "was written (they are never cut)")
    cases = ws / store.CASES
    d = store.case_dir(ws, cid)
    if not _refuse_link(cases, f"{store.CASES}/", want_dir=True) \
            or not _refuse_link(d, f"{store.CASES}/{cid}", want_dir=True) \
            or not _refuse_link(d / store.CASE_FILE, f"{store.CASES}/{cid}/{store.CASE_FILE}",
                                want_dir=False):
        raise MoveOnError(f"no finding {cid}")
    p = d / guide.NOTES_FILE
    _refuse_link(p, f"{store.CASES}/{cid}/{guide.NOTES_FILE}", want_dir=False)
    if not body.endswith("\n"):
        body += "\n"
    files.atomic_write_text(p, body)
    return p


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        doc = next_steps(ws, case_id=args.case)
    except MoveOnError as exc:
        out(f"STOPPED: {exc}")
        return 1
    if args.json:
        out(json.dumps(doc, indent=1, sort_keys=True))
    else:
        for line in lines(doc):
            out(line)
    return 0


def write_other_notes(workspace: Path, text: str, *, by: str) -> Path:
    """Write Ascender's notes on the items that wait on the owner and belong
    to no finding, to guide/other-notes.md: an `In plain words (ITEM ID):`
    line, and maybe an `Ascender's best guess (ITEM ID):` line, per item.
    The same checks as write_notes; the file is written whole each time."""
    from detectors.core import files
    ws = Path(workspace)
    if not str(by or "").strip():
        raise MoveOnError("say who wrote the notes (--by)")
    body = str(text or "")
    if not body.strip():
        raise MoveOnError("the notes are empty; nothing was written")
    size = len(body.encode("utf-8"))
    if size > guide.MAX_NOTES_BYTES:
        raise MoveOnError(f"the notes are {size} bytes, over {guide.MAX_NOTES_BYTES}; nothing "
                          "was written (they are never cut)")
    p = ws / guide.OTHER_NOTES_FILE
    _refuse_link(p.parent, f"{p.parent.name}/", want_dir=True)
    p.parent.mkdir(parents=True, exist_ok=True)
    _refuse_link(p, guide.OTHER_NOTES_FILE, want_dir=False)
    if not body.endswith("\n"):
        body += "\n"
    files.atomic_write_text(p, body)
    return p


def _notes_cmd(args: argparse.Namespace, out: Callable[[str], None] = print,
               stdin: Optional[Any] = None) -> int:
    """`ascender move-on notes ID`: the notes come on stdin. Allowed
    unattended: notes hold no state and approve nothing."""
    import sys
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    src = stdin if stdin is not None else sys.stdin
    data = src.read(guide.MAX_NOTES_BYTES + 1)     # more is refused, never cut
    if bool(args.other) == bool(args.case_id):
        out("STOPPED: give a finding ID, or --other for the items on no finding (not both)")
        return 1
    try:
        p = (write_other_notes(ws, data, by=args.by) if args.other
             else write_notes(ws, args.case_id, data, by=args.by))
    except MoveOnError as exc:
        out(f"STOPPED: {exc}")
        return 1
    out(f"notes: {p.relative_to(ws).as_posix()}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("move-on", help="the scheduled run's moving-on step: each finding's "
                                       "next step, and whether it may go on (reads only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--case", default=None, metavar="ID", help="one finding")
    p.add_argument("--json", action="store_true", help="the same as data")
    p.set_defaults(func=_cmd)
    sub = p.add_subparsers(dest="move_command")
    n = sub.add_parser("notes", help="Ascender's notes on one finding, from stdin, to "
                                     "cases/<id>/guide-notes.md (--other: on the items "
                                     "that belong to no finding, to guide/other-notes.md)")
    n.add_argument("case_id", metavar="ID", nargs="?", default=None)
    n.add_argument("--other", action="store_true",
                   help="the notes are on the items that wait on you and belong to no finding")
    # SUPPRESS: `move-on --workspace W notes ID` keeps the W given before.
    n.add_argument("--workspace", default=argparse.SUPPRESS)
    n.add_argument("--by", default="ascender move-on", help="who wrote them")
    n.set_defaults(func=_notes_cmd)
    guide_requests.add_requests_parser(sub)
    from ascender import notify
    notify.add_parser(sub)
