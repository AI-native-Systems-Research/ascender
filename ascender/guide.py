"""`ascender map`: each finding's path, from the files (findings guide
design, owner 2026-11-25).

A finding is a case (the files keep the name: `cases/`, `case_id`). The map
says, for each one, what was found, what it means, what is done, what is
left, and what waits on you. The browser page (`ascender ui`) and the chat
guide (`ascender-guide`) show the same map, from `build_map`.

    ascender map                     the top part, every finding, the done ones,
                                     and what else waits on you
    ascender map --case ID           one finding
    ascender map --json              the same content as data (the skill and the page)
    ascender map --top               the top part only ("Now ..."): the scheduled
                                     run ends with it (ascender/moving_on.py)
    ascender map --costs             the simulator runs recorded so far, and what
      [--limit-hours H]              a cost limit WOULD have let through. It never
      [--limit-dollars D]            sets one: only you do, in cluster.yaml (by
                                     hand, or with your go through `ascender
                                     cluster change`).

**It reads, and never writes** (no file, no folder, no event, no cache):

    cases/<id>/case.json         stage, waiting, plan, approvals, launches,
                                 draft, answer, verdict, action, rung3, stale
    cases/<id>/events.jsonl      who did each step, and from where
    cases/<id>/guide-notes.md    Ascender's notes ("What it means")
    inbox/*.md, inbox/answers/, inbox/handled.json
                                 what waits on you (an item that is open)
    signals/ticks.jsonl          the newest tick: "latest data" and "latest flags"
    signals/pending.json         flags that wait to be grouped (not findings yet)
    snapshots/<day>/verdict/goals.json   the goal check: "What was found"
    objective.yaml               goal priorities, for the order
    guide/run-costs.jsonl        for --costs and the go card's cost line
    guide/requests/              open "Do this now" requests from the page
    cluster.yaml                 the cost limit, for the go card, asked of
                                 ascender/standing_rule.py (never read here)

It reads launches, and launch approvals, as the last case step or
`ascender case sync` copied them into case.json. So a run that ended since
then still shows as running until the next sync. It never opens the
runtime's database (that would write beside it) and never runs a program.

**Notes never hold a state.** The numbers and states come from code, so
they are always right. "What it means" is the agent's text in
`cases/<id>/guide-notes.md`, shown as it is, marked "notes by Ascender,
<date>". Nothing the map says is read from it.

**The cost record** (`guide/run-costs.jsonl`, owner 2026-11-25). One line per
finished simulator run, written by the run's collect step (build step 2)
with `append_run_cost`; the map only reads it. It is the reference for the
cost limit, never the limit itself. One line:

    {"schema": "run-cost/1",
     "case_id": "<the finding>",
     "kind": "<kind of run: the launch's capability, e.g. blis>",
     "inv_id": "<the runtime's invocation ID; one line per run>",
     "state": "<how the run ended: completed, failed, cancelled>",
     "estimate": {"text": "<the plan's cost_estimate, as written>",
                  "hours": <number> | "not known",
                  "dollars": <number> | "not known"},
     "took": {"started_at": "<the runtime's start>" | null,
              "ended_at": "<the runtime's end>" | null,
              "hours": <wall time from start to end> | "not known",
              "dollars": <number> | "not known",
              "tokens": <number> | "not known"},
     "recorded_at": "<when the line was written>", "recorded_by": "<who wrote it>"}

Missing is never zero: a value the run does not report is "not known".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from ascender import inbox, ledger, plain, waste as waste_mod
from ascender.cases import leads as leads_mod, measured, numbers, store
from detectors.core import files, timing

NOT_KNOWN = "not known"
MAP_SCHEMA = "guide-map/1"
GUIDE_DIR = "guide"
NOTES_FILE = "guide-notes.md"
#: Ascender's notes are shown up to this size; the rest is cut, and says so.
MAX_NOTES_BYTES = 64 * 1024


class GuideError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# The map's shape (what `build_map` returns, and `--json` prints)
# --------------------------------------------------------------------------- #
#
# {"schema": "guide-map/1",
#  "latest_data": "<newest snapshot_id in signals/ticks.jsonl>" | None,
#  "top": {                     the whole workspace, also with --case
#     "decisions": [{"item_id", "case_id", "title", "what", "pool_id"}],  gos waiting on you
#     "questions": [{"item_id", "case_id", "title", "what", "pool_id"}],  input waiting on you
#                  (the drafted facts with no finding are one row, the batch card:
#                  also "item_ids" [its items] and "batch": FACT_BATCH)
#                  (title: the finding's, or None for an item in "other")
#     "in_progress": {"total", "waits_on_you", "running", "running_since": [HH:MM],
#                     "needs_session", "parked", "stuck", "stuck_why": [short reason],
#                     "waiting_data", "waiting_until": [short "until ... is saved"],
#                     "moving_on"},
#                                         waits_on_you: group go or input (not
#                                         needs-session); needs_session: state
#                                         needs-session; running:
#                                         the rest that run a test; parked, stuck,
#                                         waiting_data: those states (never "waits on
#                                         you", never "moving on"); moving_on: the rest
#     "answered": {"total", "work_items", "work_items_finished", "nothing_to_do",
#                  "other"},   the done ones. work_items: ready, something is left for
#                  you; work_items_finished: filed or shipped, nothing is left
#     "latest_flags": {"snapshot_id", "signals", "attached", "repeats", "watch_only",
#                      "waiting", "opened", "pending_now", "text"} | None,
#     "rule_notes": n},          open rule notes (rules/notes/), for the sweep
#                     (the newest tick line's counts; pending_now: signals/pending.json)
#  "findings": [Finding],        in progress, in map order (ORDER below)
#  "done": [Finding],            the path ended, newest first (ties: by case_id)
#  "other": [ItemRef],           waiting on you, and in no finding
#  "other_answered": [ItemRef],  answered, in no finding: Ascender acts on it next run
#  "case": "<ID>" | None,        --case: findings/done hold that one finding only, and
#                                other/other_answered are empty
#  "problems": ["<text>"]}       a file the map could not read (it still shows the rest)
#
# Finding:
#   {"case_id", "title", "pool_id", "also_pools", "status" (open | closed),
#    "short_id": "F-33" | None   (None until the tick numbers an older finding),
#    "measured": "<the measured part of the title, frozen: "... at first">" | None,
#    "stage", "waiting" (the case's own field),
#    "group": "go" | "input" | "rest" | "done",
#    "state": one of STATES, "state_text": "<one plain line>",
#    "hold": moving_on's hold (state stuck or waiting-data: why, short, clears) | None,
#    "running_since": "HH:MM" | None   (state running: the newest run's start, UTC),
#    "found": {"text", "days": [..], "flags": n, "grouped": bool},
#    "goal": {"goal_id", "priority", "target", "result" (met | missed | not known | None:
#             not checked), "value" (the number, in the target's unit) | None,
#             "value_text", "why", "what", "day"} | None,
#    "worth": "<text>" | None,
#    "notes": {"text", "date", "file", "cut": bool} | None,
#    "plain": {"short", "affects", "title", "why", "todo", "sure", "ruled_out": [..],
#              "not_known": [..]}   the notes' "In short:", "What it affects:",
#             "Short title:", "Why it happened:", "What to do:", "How sure:",
#             "Ruled out:" and "Not known:" lines (ascender.plain.notes_plain;
#             issue #110); each None (or []) when not written,
#    "write_up": "cases/<id>/..." | None   the drafted work item's file (the
#                hand-off's write-up), when it is in the finding's folder,
#    "answer": {"kind" (final | draft | earlier: a round set aside at a reopen),
#               "text", "file", "problem", "level", "round", "set_aside_at",
#               "why"} | None   the study's answer (_answer),
#    "rounds_aside": n   rounds set aside at a reopen,
#    "steps": [Step] (always the eight STEPS, in order),
#    "answered": [ItemRef]   your answer is in; Ascender acts on it next run,
#    "ended": {"as" (closed.as, or "work-item" at stage action, "shipped" at
#              follow-up), "at", "text", "left_for_you": "<text>" | None} | None,
#    "passed_on": bool   a hand-off the owner passed to the operators (the
#                 case's action.approved), not shipped yet,
#    "next": "<one line: what happens next, or what you do>",
#    "requested": [{"request_id", "step", "asked_at"}]   open "Do this now" requests
#                 from the page (guide/requests/, ascender.guide_requests), oldest first,
#    "buttons": [Button]}     what the page offers on this finding (build step 4)
#
# Button (the page's buttons, and the chat guide's choices; findings guide
# design, owner 2026-11-25, "One finding" and "In the browser: the page"):
#   {"do": one of BUTTONS, "label": "<the button's words>",
#    "item_id": "<the item it answers>" | None, "kind": "<that item's kind>" | None,
#    "step": "<the path step it asks for>" | None   (do-now only),
#    "why": "<one plain line: what pressing it does>",
#    "command": "<the same thing from chat or a terminal>" | None   (the undo ones),
#    "fact": {"path", "digest"} | None   (reject-fact only: the fact and its draft's
#            sha256)}
#   go            one per open go item on this finding: one click, then Confirm
#   answer        one per open input item: a short form
#   not-worth-it  in progress and no test running: ends it as "nothing to do"
#   change-plan   a plan you can still change: at its plan go (stage plan-review,
#                 with its open plan-approval item), or at the run go (stage run)
#                 while no run was approved or started and no answer to a run's
#                 go waits to be acted on. A note; Ascender redrafts
#   do-now        moving on by itself: queue its next step for the next scheduled
#                 run (guide/requests/, a list of steps, nothing else)
#   The undo buttons (design, "No longer needs you": "You can undo any of them
#   from the map"), each your choice, attended only, calling the same code as
#   its command:
#   reject-fact       the verdict's decision fact, approved by Ascender under
#                     the standing rule and still approved: set to deprecated
#   reject-work-item  a work item drafted and not filed (stage action): the
#                     finding ends as rejected, with your note
#   reopen-finding    a done finding that ended (closed; not merged): it goes
#                     back in progress, with your reason
#
# Step:
#   {"step": one of STEPS, "label": STEP_LABELS[step],
#    "state": one of STEP_STATES, "text": "<what it is for this finding>",
#    "by": "<who_text(...)>" | None, "under_standing_rule": bool,
#    "waits": [ItemRef]}     the items waiting on you at this step
#
# ItemRef (one inbox item):
#   {"item_id", "kind", "need": "go" | "input", "what": "<what it asks, in a few words>",
#    "state": "open" | "answered", "case_id" | None, "pool_id" | None, "title" (the
#    item's own heading), "day", "short_code" | None, "file": "inbox/<id>.md",
#    "step": step | None, "affects": "<how it affects findings>" (items in "other"),
#    "best_guess": {"text", "why", "date", "said"}   (input items on a finding: from
#             Ascender's notes, best_guess(); text None when none is written; for a
#             paused finding, or a change re-check, Ascender's saved choice instead:
#             stale_recommendation, recheck_recommendation),
#    "list": a key of LISTS   (open items only: the to-do list it is under; issue #148),
#    "routine": routine()'s answer   (open items only: whether it is routine, and if
#             not, the condition that failed; it approves nothing),
#    "batch": FACT_BATCH, "fact": "<the fact's path>"   (only a fact-approval item
#             with no finding: the facts wait as one card),
#    "card": GoCard | None,   an open go placed on a finding; None otherwise
#    "plain": {"ask", "affects", "choices": [{"choice", "plain"}]}  the item in
#             plain words (ascender.plain.item_plain); "ask" is the notes' own
#             "In plain words (<item ID>): ..." line when Ascender wrote one}
#
# GoCard (design, "A go (costly)": "One card per go: the finding, what it's
# worth, the plan in a few lines, the cost, and Ascender's recommendation"):
#   {"item_id", "kind", "ask": GO_ASK[kind], "label": GO_LABEL[kind],
#    "finding": {"case_id", "title", "pool_id"},
#    "found": "<what was found>", "worth": "<text>" (or "not known yet"),
#    "plan": ["<line>", ...]   the plan in a few lines (at most PLAN_LINES), from
#                              case.json's plan fields; [] when there is no plan yet,
#    "plan_file": "<cases/.../plan.md>" | None,
#    "plan_plain": ["<line>", ...]  the plan's "## In plain words" lines
#                              (ascender.plain.plan_plain); [] when it has none,
#    "cost": {"text": "<what it costs, in plain words>",
#             "estimate": "<the plan's cost_estimate>" | None,
#             "hours": number | "not known" | None, "dollars": number | "not known" | None},
#                              (hours and dollars: launch and plan gos only)
#    "limit": "<standing_rule.limit_text>" | None   (launch and plan gos only),
#    "needs_you": "<why this needs your go>"        (NEEDS_YOU[kind]),
#    "cost_history": "<cost_history_line>" | None   (launch and plan gos only),
#    "recommendation": {"text": "<what Ascender recommends>" | None,
#                       "why": "<why>" | None, "date": "<notes date>" | None,
#                       "said": "<one plain line for the card>"},
#    "why_asks": <standing_rule Grant.explain()> | None,
#    "why_lines": ["<line>", ...]}   the "Why this asks you" block (issue #36):
#                              what the standing rule's check kept for this item
#                              (case.json `why_asks`), or one line for a kind
#                              it never covers (NEVER_KIND); [] for an older card
#   The recommendation is Ascender's own: the line "Ascender recommends: ..."
#   in its notes (cases/<id>/guide-notes.md), which the scheduled run writes.
#   The map never makes one up: with no such line, "text" is None and "said"
#   says none is written yet.
#
# Every inbox item that waits on you (state "open") is placed exactly once:
# in one Step's "waits" of one finding (in progress or done), or in "other".
# `placed_items` lists them; a test holds that to every item.
#
# Where an open item goes: an item naming an existing case goes to that
# finding, at ITEM_STEP[kind]; a blind spot about the code's version
# (its key starts with commit:, clone: or fetch:) at "checkout"; any other
# at the finding's current step (its "now" step; for a done one, its last
# done step). An item naming no case, or a case that is not there, goes to
# "other". An answered item waits on Ascender, not on you: it goes to the
# finding's "answered" (or "other_answered"); a handled one is not shown.

#: The path to an answer, in order (design, "The steps").
STEPS = ("seen", "grouped", "checkout", "plan", "run", "answer", "verdict", "work-item")
STEP_LABELS = {"seen": "Seen", "grouped": "Grouped", "checkout": "Code checked out",
               "plan": "Test plan", "run": "Test run", "answer": "Answer",
               "verdict": "Verdict", "work-item": "Work item"}
#: done; now (the step the finding is at); todo (comes later); maybe (may
#: not happen); skipped (not needed for this finding, with why).
STEP_STATES = ("done", "now", "todo", "maybe", "skipped")
#: The marks the text map shows for each step state.
STEP_MARKS = {"done": "✓", "now": "→", "todo": " ", "maybe": "?", "skipped": "-"}
#: A finding's state, for its one line and the top part.
#:   waits-go        a go waits on you         waits-input   a question waits on you
#:   running         a test is running         test-cluster  rung 3: waiting on your test cluster
#:   paused          paused by a change        moving-on     Ascender moves it on by itself
#:   parked          you said nobody can tell a value its code checkout needs;
#:                   nobody is asked again until the evidence changes
#:                   (store.PARKED; owner, 2026-12-04)
#:   needs-session   its next step needs a session with you here (the scheduled
#:                   run may not do it: the standing rule is off, or does not
#:                   cover it; or your answer needs someone present)
#:   stuck           its step refused when it was last tried, and nothing changed
#:                   since: Ascender tries again once something does
#:                   (ascender.cases.holds; owner, 2026-12-04)
#:   waiting-data    it waits for a day's snapshot (`ascender case wait-for`);
#:                   it goes on by itself once that day is saved
#:   done            the path ended (a work item, or nothing to do)
#: Stuck and waiting-data are in group "rest": they wait on no one, and put
#: nothing in the inbox (owner's decision, 2026-12-04).
STATES = ("waits-go", "waits-input", "running", "test-cluster", "paused", "parked",
          "moving-on", "needs-session", "stuck", "waiting-data", "done")
#: Findings that need you first: a go, then input, then the rest. Within a
#: group, the order `ascender cases` uses (store.LocalWorkQueue.ordered).
ORDER = ("go", "input", "rest")
#: The guide shows this many findings, then asks whether to go on.
TOP_N = 3
#: A go: costly, and yours only. Every other kind is your input. A
#: `cluster-change` go names no finding: it waits in the part for items
#: that are not a finding, as a go.
GO_KINDS = inbox.GO_KINDS
#: The step an item of each kind belongs to. A kind not here, on a
#: finding, goes to the finding's current step; with no finding, to "other".
ITEM_STEP = {
    "grouping-unsure": "grouped", "which-case": "grouped", "merge-offer": "grouped",
    "plan-approval": "plan",
    "launch-approval": "run", "rung3-approval": "run", "rung3-results": "run",
    "draft-approval": "answer", "hand-score": "answer",
    "fact-approval": "verdict", "try-again": "verdict",
    "handoff": "work-item", "issue-approval": "work-item", "follow-up": "work-item",
}


#: What the run step's line adds for a launch under the standing rule: only
#: a simulator run under the cost limit is launched under it (findings guide
#: design, owner 2026-11-25: "under the standing rule, under the cost
#: limit"). The step's `by` stays who_text's.
RUN_UNDER_RULE = ", under the cost limit"


def who_text(who: Optional[str], source: Optional[str]) -> str:
    """Who did a step, in plain words. An approval build step 2 records
    with source `standing-rule` reads "by Ascender, under the standing
    rule"; a step by the loop itself reads "by Ascender"; the owner's
    choice names them and where they gave it."""
    src = str(source or "")
    if src == "standing-rule":
        return "by Ascender, under the standing rule"
    if src in ledger.HUMAN_SOURCES:
        where = {"chat": "in chat", "inbox": "in the inbox", "ui": "on the page"}[src]
        # A person's choice is never credited to Ascender, even when the
        # record lost the name.
        return f"by {str(who or '').strip() or 'the owner'}, {where}"
    return "by Ascender"


# --------------------------------------------------------------------------- #
# Building the map (reads only)
# --------------------------------------------------------------------------- #

#: Copied from ascender.cases.stages, which this module does not import:
#: stages pulls in the investigation runtime, and the map only reads files.
#: tests/test_guide_map.py holds each equal to stages' own.
IN_FLIGHT = ("accepted", "running", "cancel_requested", "recovery_required")
LEVELS = {
    "deployment-config": "operators", "infrastructure": "operators",
    "workload-policy": "operators", "docs-usability": "operators, then llm-d docs",
    "project-bug": "llm-d developers", "project-feature": "llm-d developers",
    "project-architecture": "llm-d developers, as a question",
    "project-direction": "maintainers, as a question",
    "nothing-to-do": "the ledger", "cant-tell": "the owner",
}
CLOSE_AFTER_VERDICT = ("nothing-to-do", "cant-tell")
#: Stages where the path ended at a drafted work item: the finding is done
#: on the map, though case.json still says open (the hand-off or the issue
#: is left for you, after the path's end).
DONE_STAGES = ("action", "follow-up")
#: Stages after the test run.
AFTER_RUN = ("draft-answer", "verdict", "action", "follow-up")
#: How each rung tests the plan (design, "The steps").
METHODS = {1: "code reading or telemetry, no simulator", 2: "simulator",
           3: "sim2real on your test cluster"}
ROUTE_TEXT = {"handoff": "a hand-off for operators", "issue": "an issue for llm-d",
              "question": "a question for llm-d maintainers"}
#: A blind spot about the code's version sits at "Code checked out".
CHECKOUT_KEYS = ("commit:", "clone:", "fetch:")
#: What each go asks, in the top part ("<what> for "<title>"") ...
GO_WHAT = {"plan-approval": "approve a test plan", "launch-approval": "run a test",
           "rung3-approval": "hand a test to your test cluster",
           "draft-approval": "approve an answer", "issue-approval": "file an issue on GitHub",
           "cluster-change": "change cluster.yaml"}
#: ... and under its step.
GO_ASK = {"plan-approval": "approve the test plan?", "launch-approval": "run it?",
          "rung3-approval": "hand it to your test cluster?",
          "draft-approval": "approve the answer?", "issue-approval": "file it?",
          "cluster-change": "change cluster.yaml as drafted?"}
#: What each kind of question asks you, in a few words.
INPUT_WHAT = {
    "blind-spot": "give a fact Ascender can't find",
    "try-again": "say whether Ascender should try again",
    "grouping-unsure": "say whether some warning signs are one problem",
    "which-case": "say which finding a warning sign belongs to",
    "merge-offer": "say whether two findings are one",
    "staleness": "say whether a change made its data out of date",
    "change-recheck": "check a change", "metric-change": "check a change",
    "pool-change": "check a change", "epp-rollout": "check a change",
    "code-review": "help Ascender read a new software version",
    "rung3-results": "tell us when results are ready",
    "handoff": "say when the hand-off shipped", "follow-up": "check a shipped change",
    "hand-score": "score an answer", "fact-approval": "approve a fact",
    "rule-approval": "approve a rule", "rule-change": "change a rule for one pool",
    "rule-promotion": "approve a rule for the shared library",
    "due": "act on something that is due", "traffic-stop": "say which router a pool uses",
    "goal-not-known": "say how to check a goal", "objective-change": "check a goal change",
    "baselines-update": "approve better early baselines",
    "early-refit": "re-tune checks set up from little data",
    "pool-onboarding": "set up a pool that joined after setup",
    "setup": "fix something on this machine or in its access",
    "checks-review": "choose which checks open findings",
    "no-effect": "say which goal a finding is about",
    "waste-goal": "say whether waste is a goal for a pool",
    "rule-lint": "see a rule the daily run left out",
}
#: How an item that belongs to no finding affects findings (design,
#: "Waiting on you, but not a finding").
_CHANGE_AFFECTS = "findings on that pool or software version may be affected"
AFFECTS = {
    "traffic-stop": "Ascender stopped checking the pool's router, so it may miss problems there",
    "goal-not-known": "Ascender can't tell if that goal was met",
    "due": "something planned that is due now",
    "change-recheck": _CHANGE_AFFECTS, "metric-change": _CHANGE_AFFECTS,
    "pool-change": _CHANGE_AFFECTS, "epp-rollout": _CHANGE_AFFECTS,
    "staleness": _CHANGE_AFFECTS, "code-review": _CHANGE_AFFECTS,
    "rule-approval": "later findings would use them",
    "rule-change": "what the pool's daily checks warn about",
    "cluster-change": "what Ascender watches and reads each day",
    "rule-promotion": "later findings would use them",
    "fact-approval": "later findings would use them",
    "grouping-unsure": "warning signs waiting to be sorted into findings",
    "which-case": "warning signs waiting to be sorted into findings",
    "merge-offer": "how findings are sorted",
    "objective-change": "goals and the order may change",
    "baselines-update": "how far from typical a day must be before Ascender warns",
    "early-refit": "what the pool's daily checks warn about",
    "pool-onboarding": "the pool runs no daily check until it is set up",
    "setup": "the findings it lists wait until it is fixed",
    "checks-review": "which checks open findings, on every pool",
    "waste-goal": "the pool's waste warning signs wait for it",
    "rule-lint": "the rule asks nothing on the pools it names until its file lints clean",
}
DEFAULT_AFFECTS = "affects no finding directly"
#: How a closed finding ended (store.CLOSED_AS), in plain words.
ENDED_TEXT = {"nothing-to-do": "nothing to do", "cant-tell": "can't tell from here",
              "merged": "merged into {other}", "duplicate": "a duplicate of {other}",
              "denied": "plan denied", "resolved": "resolved by a change",
              "filed": "issue filed", "rejected": "work item rejected", "shipped": "shipped",
              "replaced": "replaced by {other}"}
NO_NOTES = "not written yet (Ascender writes it in its scheduled run)"
ANSWERED_TEXT = "your answer is in; Ascender acts on it on the next run"
#: A name the map may put in a path (a day, a case ID from case.json).
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")


def _n(count: int, one: str, many: Optional[str] = None) -> str:
    """"1 finding", "2 findings"."""
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _short_day(day: str) -> str:
    """"2026-11-25" -> "11-25"."""
    return day[5:] if re.match(r"^\d{4}-\d{2}-\d{2}$", str(day)) else str(day)


def _in_a_row(days: Sequence[str]) -> bool:
    import datetime as dt
    try:
        ds = [dt.date.fromisoformat(d) for d in days]
    except ValueError:
        return False
    return len(ds) > 1 and all((b - a).days == 1 for a, b in zip(ds, ds[1:]))


def _days_text(days: Sequence[str]) -> str:
    """"3 days in a row: 11-23, 11-24, 11-25"; at most five days, then "and
    N more"."""
    shown = ", ".join(_short_day(d) for d in days[:5])
    more = f" and {len(days) - 5} more" if len(days) > 5 else ""
    row = " in a row" if _in_a_row(days) else ""
    return f"{_n(len(days), 'day')}{row}: {shown}{more}"


def _clock(at: Any, latest_day: Optional[str]) -> Optional[tuple[str, str]]:
    """(HH:MM, "HH:MM UTC" with the date when it is not the latest data
    day), or None when the time can't be read."""
    if not at:
        return None
    try:
        t = timing.parse_moment(str(at))
    except (timing.TimingError, ValueError, TypeError):
        return None
    hm, day = t.strftime("%H:%M"), t.strftime("%Y-%m-%d")
    return hm, (f"{hm} UTC" if day == latest_day else f"{hm} UTC on {day}")


def _read_json(path: Path) -> Optional[Any]:
    """A JSON file's content, or None (not there, a link, or not JSON)."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _latest_tick(workspace: Path, problems: list[str]) -> Optional[dict[str, Any]]:
    """The newest line of signals/ticks.jsonl (by snapshot), or None."""
    from ascender import tick      # here: tick's output shows the top part (later steps)
    try:
        rows = tick.ticked(workspace)
        # A line of the wrong shape (a list for a line, a number for its
        # day) is a problem to show, not a crash.
        days = [k for k in rows if isinstance(k, str) and _SAFE_NAME.match(k)]
        if len(days) < len(rows):
            problems.append(f"signals/{tick.TICKS}: a line with no day was left out")
        return dict(rows[max(days)]) if days else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        problems.append(f"signals/{tick.TICKS} could not be read ({exc}); no latest data")
        return None


def _pending_count(workspace: Path, problems: list[str]) -> int:
    from ascender.cases import group
    try:
        return len(group.read_pending(workspace))
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        problems.append(f"signals/{group.PENDING} could not be read ({exc})")
        return 0


def _item_words(it: Mapping[str, Any]) -> str:
    try:
        return inbox.item_text(it)
    except OSError:
        return ""


def _item_title(it: Mapping[str, Any], words: Optional[str] = None) -> str:
    words = _item_words(it) if words is None else words
    return next((l[2:].strip() for l in words.splitlines() if l.startswith("# ")),
                str(it["item_id"]))


#: The items that show the finding's leads list: a question for a fact.
LEADS_KINDS = ("try-again", "blind-spot")


def item_leads(ws: Path, it: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The finding's leads list (ascender.cases.leads), as plain lines for a
    question's page: {"checked": [line], "leads": [line], "summary"}, or
    None when the item is not a question of a finding, or the finding has
    no list."""
    cid = it.get("case_id")
    if it.get("kind") not in LEADS_KINDS or not cid or not _SAFE_NAME.match(str(cid)) \
            or cid in (".", ".."):
        return None
    doc = leads_mod.read(ws, str(cid))
    if not doc or not doc.get("leads"):
        return None
    return {"checked": [f"{c['look']}: {c['found']}" for c in doc.get("checked") or []],
            "leads": [leads_mod.lead_line(n, x) for n, x in enumerate(doc["leads"], 1)],
            "summary": leads_mod.summary_words(leads_mod.summary(ws, str(cid)))}


def item_plain_for(ws: Path, it: Mapping[str, Any], words: Optional[str] = None
                   ) -> dict[str, Any]:
    """One item in plain words (ascender.plain.item_plain), with the notes'
    own plain words for it when Ascender wrote some ("In plain words (ID):
    ..."). For the page and `ascender inbox show`; the map does the same
    from the notes it already read. Also, for the inbox list: `few` (the
    notes' "In a few words (ID): ..." line, else the kind's few words) and
    `tag` (plain.NEED_TAG)."""
    words = _item_words(it) if words is None else words
    out = plain.item_plain(it, words)
    out["suggest"] = None
    iid = str(it["item_id"])
    cid = it.get("case_id")
    if cid and _SAFE_NAME.match(str(cid)) and cid not in (".", ".."):
        try:
            notes = read_notes(ws, str(cid))
        except (OSError, ValueError):
            notes = None
        rec = (recommendation(notes) if it.get("kind") in GO_KINDS
               else best_guess(notes, iid))
    elif not cid:
        notes = read_other_notes(ws)
        rec = best_guess(notes, iid) if _names_item(notes, iid) else {}
    else:
        notes, rec = None, {}
    said = plain.item_note(notes, iid)
    if said:
        out["ask"] = said
    out["leads"] = item_leads(ws, it)
    kind = str(it.get("kind") or "")
    if kind == STALE_KIND and cid and _SAFE_NAME.match(str(cid)) and cid not in (".", ".."):
        out.update(stale_card(ws, str(cid), iid, why=True))
    if kind == "cluster-change" and (it.get("state") or inbox.status(ws, it)) != "handled":
        # A go that would be refused now says why on the card (issue #252).
        from ascender import cluster_change
        out["out_of_date"] = cluster_change.out_of_date(ws, it)
    what = GO_WHAT.get(kind, "give your go") if kind in GO_KINDS \
        else INPUT_WHAT.get(kind, "answer a question")
    out["few"] = plain.item_few(notes, iid) or what[:1].upper() + what[1:]
    out["tag"] = plain.NEED_TAG.get(kind, "Answer")
    if rec.get("text"):
        out["suggest"] = rec["said"]
    return out


def stale_card(ws: Path, case_id: str, item_id: str, *, why: bool = False,
               case: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """What a pause's card adds to its plain words (issue #184): the
    changes that touched the finding, as the inbox item lists them
    ("changes", seen on "changes_day"), how many came on later days
    ("changes_more"), and with `why`, the standing rule's answer kept with
    Ascender's recommendation ("why_asks"; the page draws it from
    "why_parts"). The finding page leaves `why` off: it shows that answer
    beside the recommendation already. {} when the finding has no pause
    for this item, or can't be read."""
    if case is None:
        try:
            case = store.LocalWorkQueue(ws).get(case_id)
        except (OSError, ValueError):
            return {}
    from ascender.changes import stale as stale_mod
    facts = stale_mod.card_facts(case, item_id)
    if not facts:
        return {}
    out: dict[str, Any] = {"changes": facts["changes"], "changes_day": facts["day"],
                           "changes_more": facts["more"]}
    if why:
        rec = stale_recommendation(case)
        out["why_asks"] = (rec["why_asks"] if rec and rec.get("item_id") in (None, item_id)
                           else None)
    return out


def _item_ref(it: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(it.get("kind") or "")
    need = "go" if kind in GO_KINDS else "input"
    words = _item_words(it)
    return {"item_id": str(it["item_id"]), "kind": kind, "need": need,
            "what": GO_WHAT.get(kind, "give your go") if need == "go"
            else INPUT_WHAT.get(kind, "answer a question"),
            "state": it.get("state"), "case_id": it.get("case_id") or None,
            "pool_id": it.get("pool_id") or None, "title": _item_title(it, words),
            "day": it.get("day"), "short_code": it.get("short_code") or None,
            "file": f"{inbox.INBOX}/{it['item_id']}.md", "step": None, "card": None,
            "plain": plain.item_plain(it, words)}


def _approval(case: Mapping[str, Any], events: Sequence[Mapping[str, Any]], kinds: Sequence[str],
              event_kinds: Sequence[str]) -> Optional[tuple[Any, Any]]:
    """(who, source) of the newest approval of these kinds: the case's own
    record first, then its event. Build step 2 records approvals under the
    standing rule the same way, with source "standing-rule"."""
    if "plan" in kinds:
        rec = (case.get("plan") or {}).get("approved")
        if isinstance(rec, Mapping) and rec:
            return rec.get("who"), rec.get("source")
    recs = [a for a in case.get("approvals") or [] if isinstance(a, Mapping)
            and a.get("kind") in kinds]
    if recs:
        return recs[-1].get("who"), recs[-1].get("source")
    evs = [e for e in events if e.get("kind") in event_kinds]
    if evs:
        return evs[-1].get("who"), evs[-1].get("source")
    return None


def _step(name: str, state: str, text: str, who_source: Optional[tuple[Any, Any]] = None,
          *, by: Optional[str] = None) -> dict[str, Any]:
    if who_source is not None:
        by = who_text(*who_source)
    return {"step": name, "label": STEP_LABELS[name], "state": state, "text": text,
            "by": by, "under_standing_rule": bool(who_source is not None
                                                  and who_source[1] == "standing-rule"),
            "waits": []}


def _days(case: Mapping[str, Any]) -> list[str]:
    return sorted({str(d) for s in case.get("signals") or [] for d in s.get("days") or []})


def _rung(case: Mapping[str, Any]) -> Any:
    r = case.get("rung")
    if r is None:
        r = (((case.get("plan") or {}).get("fields") or {}).get("rung"))
    return r if r in METHODS else None


def _estimate(case: Mapping[str, Any]) -> Any:
    """The plan's cost estimate (its text); for a simulator run, the newest
    one Ascender computed and wrote into the plan's record
    (stages._write_estimate), as it is: a mapping parse_estimate takes
    whole, never re-read from its words. _estimate_text gives its words."""
    plan = case.get("plan") or {}
    computed = [e for e in (plan.get("cost_computed") or {}).values()
                if isinstance(e, Mapping) and e.get("computed") is True]
    if computed:
        return dict(computed[-1])
    return (plan.get("fields") or {}).get("cost_estimate")


def _estimate_text(est: Any) -> Optional[str]:
    """The words of an estimate _estimate gave: a computed one's text (or why
    it has no figure), else the plan's text."""
    if isinstance(est, Mapping) and est.get("computed") is True:
        return str(est.get("text") or est.get("why_not") or "") or None
    return str(est) if est is not None and str(est).strip() else None


def _launch_text(launches: Sequence[Mapping[str, Any]]) -> str:
    parts = []
    for l in launches:
        p = str(l.get("state") or "state not known")
        secs = l.get("seconds")
        if _known(secs):
            p += f", took {duration_text(secs / 3600.0)}"
        parts.append(p)
    return f"{_n(len(launches), 'run')}: " + "; ".join(parts)


def _steps(case: Mapping[str, Any], events: Sequence[Mapping[str, Any]], *, done: bool,
           latest_day: Optional[str]) -> list[dict[str, Any]]:
    """The eight steps, each from the case's own record: its stage, its
    fields, its approvals and its events. Nothing here comes from the notes."""
    stage, waiting = case.get("stage"), case.get("waiting")
    pool = case.get("pool_id")
    opened = next((e for e in events if e.get("kind") == "opened"), None)
    opened_by = (opened.get("who"), opened.get("source")) if opened else None
    question = case.get("opened_from") == "question"
    days = _days(case)
    out = []

    # Seen
    if question:
        qs = case.get("questions") or []
        qtext = (qs[0].get("text") if qs and isinstance(qs[0], Mapping) else None) \
            or case.get("title")
        out.append(_step("seen", "done", f'asked by you: "{qtext}"', opened_by))
    else:
        out.append(_step("seen", "done", _days_text(days) if days else "no day recorded",
                         by="by Ascender"))

    # Grouped
    sigs = case.get("signals") or []
    if question:
        out.append(_step("grouped", "skipped", "asked as a question: no flags to group"))
    else:
        text = _n(len(sigs), "flag")
        split_from = (case.get("links") or {}).get("split_from")
        if case.get("opened_from") == "split" and split_from:
            text += f", split from finding {split_from}"
        if case.get("opened_from") == "stale":
            older = next((r.get("case_id") for r in (case.get("links") or {}).get("related")
                          or [] if isinstance(r, Mapping) and r.get("case_id")), None)
            if older:
                text += f", carried from finding {older} (a change made its data out of date)"
        by = who_text(*opened_by) if opened_by else "by Ascender"
        out.append(_step("grouped", "done", text, by=by))

    # Code checked out
    cos = [c for c in case.get("checkouts") or [] if isinstance(c, Mapping)]
    if stage == "open" and not any(not c.get("removed") for c in cos):
        cos = []          # back at Open after a reopen: the old checkout was removed
    if cos:
        shorts = ", ".join(str(c.get("commit") or "?")[:7] for c in cos)
        out.append(_step("checkout", "done", f"at the version {pool} runs (commit {shorts})",
                         by="by Ascender"))
    elif stage == "open":
        text = f"Ascender checks out the code at the version {pool} runs"
        if waiting == "blind-spot":
            text += "; it can't find the commit by itself"
        elif waiting == store.PARKED:
            text += "; parked: you said nobody can tell " + _parked_keys(case)
        out.append(_step("checkout", "now", text))
    else:
        out.append(_step("checkout", "skipped", "no code checked out"))

    # Test plan
    plan = case.get("plan") or {}
    rung = _rung(case)
    est = _estimate_text(_estimate(case))
    method = METHODS.get(rung, "the method is not chosen yet")
    desc = method + (f" ({est})" if est else "")
    plan_ok = _approval(case, events, ("plan",), ("plan-approved",))
    closed_as = (case.get("closed") or {}).get("as")
    if plan_ok and (plan.get("approved") or stage not in ("open", "plan", "plan-review")):
        out.append(_step("plan", "done", desc, plan_ok))
    elif closed_as == "denied":
        c = case["closed"]
        out.append(_step("plan", "skipped", f"{desc}: denied", (c.get("who"), c.get("source"))))
    elif stage in ("plan", "plan-review"):
        out.append(_step("plan", "now", f"{desc}; drafted" if plan else
                         "Ascender drafts a test plan"))
    elif stage == "open":
        out.append(_step("plan", "todo", "Ascender drafts a test plan"))
    else:
        out.append(_step("plan", "skipped", "no plan recorded"))

    # Test run
    launches = [l for l in case.get("launches") or [] if isinstance(l, Mapping)]
    r3 = case.get("rung3") or {}
    run_ok = _approval(case, events, ("launch", "rung3"), ("launch-approved", "rung3-approved"))
    in_flight = [l for l in launches if l.get("state") in IN_FLIGHT]
    if rung is None:
        out.append(_step("run", "maybe",
                         "a test run, if the plan needs a simulator or your test cluster"))
    elif rung == 1:
        out.append(_step("run", "skipped", "not needed: no simulator"))
    elif in_flight:
        since = _clock(in_flight[-1].get("started_at"), latest_day)
        out.append(_step("run", "now", f"running since {since[1]}" if since else "running",
                         run_ok))
    elif waiting == store.WAITING[0]:
        if r3.get("approved"):
            out.append(_step("run", "now", "on your test cluster; waiting for its results",
                             run_ok))
        else:
            out.append(_step("run", "now", "a sim2real run on your test cluster, after your go"))
    elif (r3.get("ended") or {}).get("as") and not r3.get("imported"):
        out.append(_step("run", "skipped", "no results came from your test cluster",
                         ((r3["ended"]).get("who"), (r3["ended"]).get("source"))))
    elif (launches or r3.get("imported")) and (case.get("answer") or stage in AFTER_RUN
                                                or stage == "closed"):
        text = _launch_text(launches) if launches else \
            "results from your test cluster imported"
        out.append(_step("run", "done", text, run_ok))
    elif stage == "run" and launches:
        out.append(_step("run", "now", _launch_text(launches), run_ok))
    elif stage == "run":
        out.append(_step("run", "now", "Ascender starts a simulator run" if rung == 2 else
                         "Ascender hands it to your test cluster"))
    elif stage in ("open", "plan", "plan-review"):
        out.append(_step("run", "todo", "a simulator run" if rung == 2 else
                         "a sim2real run on your test cluster"))
    else:
        out.append(_step("run", "skipped", "no test was run"))

    # Answer
    answer_ok = _approval(case, events, ("draft",), ("draft-approved",))
    if case.get("answer"):
        out.append(_step("answer", "done", "written up", answer_ok))
    elif stage == "draft-answer":
        out.append(_step("answer", "now", "the draft is written" if case.get("draft") else
                         "Ascender writes it up"))
    elif stage == "run" and rung == 1:
        out.append(_step("answer", "now", "Ascender writes it up"))
    elif case.get("verdict"):
        out.append(_step("answer", "skipped", "no answer: the study ended without one"))
    else:
        out.append(_step("answer", "todo", "Ascender writes it up"))

    # Verdict
    v = case.get("verdict") or {}
    level = v.get("level")
    if v:
        out.append(_step("verdict", "done", f"{level}: goes to {LEVELS.get(level, 'not known')}",
                         (v.get("by"), "agent")))
    elif stage == "verdict":
        out.append(_step("verdict", "now", "where the fix belongs"))
    else:
        out.append(_step("verdict", "todo", "where the fix belongs"))

    # Work item
    from ascender.seams import actions as actions_mod
    a = case.get("action") or {}
    route = a.get("route") or actions_mod.ROUTES.get(level)
    if not v:
        out.append(_step("work-item", "maybe", "a hand-off, an issue, or nothing to do"))
    elif level in CLOSE_AFTER_VERDICT:
        out.append(_step("work-item", "skipped", "nothing to do" if level == "nothing-to-do"
                         else "nothing to do: can't tell from here"))
    elif a.get("file") or a.get("drafted_at"):
        text = ROUTE_TEXT.get(route, str(route))
        if (a.get("filed") or {}).get("url"):
            text += f", filed: {a['filed']['url']}"
        elif a.get("filed"):
            text += ", filed"
        if (a.get("shipped") or {}).get("day"):
            text += f", shipped on {a['shipped']['day']}"
        out.append(_step("work-item", "done", text, (a.get("drafted_by"), "agent")))
    elif route in ROUTE_TEXT:
        out.append(_step("work-item", "now" if stage == "verdict" else "todo",
                         f"Ascender drafts {ROUTE_TEXT[route]}"))
    else:
        out.append(_step("work-item", "maybe", "a hand-off, an issue, or nothing to do"))

    if done:
        for s in out:
            if s["state"] in ("now", "todo", "maybe"):
                s["state"], s["text"] = "skipped", "not reached: the finding ended"
    return out


def _now_step(steps: Sequence[Mapping[str, Any]]) -> str:
    """The step the finding is at; for a finding with none, its last done
    step."""
    now = [s["step"] for s in steps if s["state"] == "now"]
    if now:
        return now[0]
    done = [s["step"] for s in steps if s["state"] == "done"]
    return done[-1] if done else STEPS[0]


def _goal_rows(doc: Any, pool_id: Any) -> Optional[list[Any]]:
    """The pool's goal rows in a goals.json ([] when the day or the pool is
    not there), or None when the file is not in the shape the map reads."""
    if doc is None:
        return []
    if not isinstance(doc, Mapping) or not isinstance(doc.get("pools") or {}, Mapping):
        return None
    pool = (doc.get("pools") or {}).get(pool_id)
    if pool is None:
        return []
    if not isinstance(pool, Mapping) or not isinstance(pool.get("goals") or [], list):
        return None
    return list(pool.get("goals") or [])


def _goal_links_words(case: Mapping[str, Any]) -> list[str]:
    """Why the main goal is the one it is, and why each goal the flags link
    is there ("from the rule prefill-kv-imbalance"; ascender.cases.main_goal).
    A finding not worked out since goals lived on flags says nothing more."""
    from ascender.cases import main_goal
    main = case.get("goal") or {}
    out = []
    why = main_goal.words(main) if main.get("goal_id") else ""
    if why:
        out.append(f"Main goal: {why}.")
    linked = main.get("linked") or {}
    if isinstance(linked, Mapping) and linked:
        out.append("Goals its flags link: " + "; ".join(
            f"{gid} ({', '.join(str(w) for w in whys) or 'no reason given'})"
            for gid, whys in sorted(linked.items())) + ".")
    return out


def _waste_row(ws: Path, case: Mapping[str, Any], days: Sequence[str],
               latest_day: Optional[str]) -> tuple[Optional[str], dict[str, Any]]:
    """(the day, the pool's waste row that day) for a finding on the goal
    `waste`, which is in verdict/waste.json, not goals.json: the newest of
    the finding's days with a waste check, else the newest day."""
    day = next((d for d in reversed(days) if _SAFE_NAME.match(d)
                and waste_mod.path_for(ws, d).is_file()), None) or latest_day
    if not day or not _SAFE_NAME.match(day):
        return day, {}
    row, _p, _why = waste_mod.row(ws, day, case.get("pool_id"))
    return day, dict(row or {})


def _found(ws: Path, case: Mapping[str, Any], goals_by_pool: Mapping[str, Mapping[str, int]],
           latest_day: Optional[str], problems: list[str]
           ) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """What was found: the goal against its target, the days, the flags."""
    from ascender import goals as goals_mod
    days = _days(case)
    sigs = case.get("signals") or []
    goal = None
    gid = (case.get("goal") or {}).get("goal_id")
    if gid:
        day = next((d for d in reversed(days) if _SAFE_NAME.match(d)
                    and goals_mod.path_for(ws, d).is_file()), None) or latest_day
        doc = None
        if day and _SAFE_NAME.match(day):
            try:
                doc = goals_mod.read(ws, day)
            except (OSError, ValueError) as exc:
                problems.append(f"the goal check of {day} could not be read ({exc})")
        rows = _goal_rows(doc, case.get("pool_id"))
        if rows is None:
            problems.append(f"the goal check of {day} is not in the shape the map reads")
            rows = []
        row = next((g for g in rows if isinstance(g, Mapping) and str(g.get("id")) == str(gid)),
                   None) or {}
        if not row and str(gid) == waste_mod.GOAL_ID:
            day, row = _waste_row(ws, case, days, latest_day)
        pr = (goals_by_pool.get(case.get("pool_id")) or {}).get(str(gid))
        if pr is None:
            pr = (case.get("goal") or {}).get("priority")
        if pr is None:
            pr = row.get("priority")
        goal = {"goal_id": str(gid), "priority": pr, "target": row.get("target"),
                "result": row.get("result") if row else None,
                "value": _number(row.get("value")), "value_text": row.get("value_text"), "why": row.get("why"),
                "what": row.get("what"), "day": day if row else None}
    parts = []
    if case.get("opened_from") == "question":
        qs = case.get("questions") or []
        qtext = (qs[0].get("text") if qs and isinstance(qs[0], Mapping) else None) \
            or case.get("title")
        parts.append(f'Asked by you: "{qtext}".')
    if goal:
        yours = f"your goal ({goal['goal_id']}, priority " \
                f"{goal['priority'] if goal['priority'] is not None else 'not set'})"
        if goal["result"] in ("met", "missed"):
            parts.append(f"{goal['value_text']} against a target of {goal['target']}: "
                         f"{yours}, {goal['result']} on {goal['day']}.")
        elif goal["result"] == waste_mod.MEASURED:
            parts.append(f"{yours[0].upper()}{yours[1:]}, measured on {goal['day']}: "
                         f"{goal['value_text']}.")
        elif goal["result"]:
            parts.append(f"{yours[0].upper()}{yours[1:]} is not known on {goal['day']}: "
                         f"{goal['why'] or 'no reason given'}.")
        else:
            parts.append(f"{yours[0].upper()}{yours[1:]} was not checked"
                         + (" on a day of this finding." if days else "."))
    elif case.get("opened_from") != "question":
        why = (case.get("goal") or {}).get("why")
        parts.append("Linked to no goal" + (f" ({why})." if why else "."))
    parts += _goal_links_words(case)
    if days:
        parts.append(f"Seen {_days_text(days)}.")
    if len(sigs) > 1:
        parts.append(f"{_n(len(sigs), 'flag')}, grouped as one.")
    return ({"text": " ".join(parts), "days": days, "flags": len(sigs),
             "grouped": len(sigs) > 1}, goal)


def _worth(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    """The plan's predicted gain, else a headroom flag's figure, else None."""
    pg = case.get("predicted_gain") or \
        (((case.get("plan") or {}).get("fields") or {}).get("predicted_gain"))
    if pg:
        return str(pg)
    rows = sorted((s for s in case.get("signals") or [] if isinstance(s, Mapping)
                   and s.get("source") == "headroom"),
                  key=lambda s: str(s.get("last_seen") or ""), reverse=True)
    for s in rows:
        day = str(s.get("last_seen") or "")
        if not _SAFE_NAME.match(day):
            continue
        doc = _read_json(Path(ws) / "signals" / f"{day}.json")
        for sig in (doc.get("signals") if isinstance(doc, Mapping) else None) or []:
            if not isinstance(sig, Mapping):
                continue
            val = sig.get("value")
            if sig.get("fingerprint") == s.get("fingerprint") and isinstance(val, Mapping) \
                    and _known(val.get("value")):
                return f"up to {val['value']:g} {val.get('unit') or ''}".rstrip() \
                    + f" (headroom estimate, {day})"
    return None


#: How much of a study's answer the map keeps (the page shows it in full
#: from the study files).
MAX_ANSWER_CHARS = 4000


def _answer_text(ws: Path, rec: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """The "answer" field of the answer.json `rec` names, and a problem when
    it can't be read or no longer matches the digest it was approved with."""
    rel = str(rec.get("file") or "")
    if not rel:
        return None, None
    path = (Path(ws) / rel).resolve()
    if not path.is_relative_to(Path(ws).resolve()):
        return None, f"{rel} is outside the workspace"
    try:
        raw = path.read_bytes()
        doc = json.loads(raw)
    except (OSError, ValueError) as exc:
        return None, f"{rel} can't be read: {exc}"
    text = doc.get("answer") if isinstance(doc, Mapping) else None
    if not isinstance(text, str) or not text.strip():
        return None, f"{rel} has no answer"
    want = str(rec.get("sha256") or "")
    changed = f"{rel} changed after it was written up" \
        if want and hashlib.sha256(raw).hexdigest() != want else None
    return text.strip()[:MAX_ANSWER_CHARS], changed


def _answer(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The study's answer, for the top of the finding page: the final answer,
    else the draft (not approved yet), else the last round set aside at a
    reopen (its final answer, or its verdict's reason). None when there is
    none yet.
      {"kind": "final" | "draft" | "earlier", "text", "file", "problem",
       "level" (the verdict's), "round", "set_aside_at", "why"}"""
    def pick(rec_answer: Any, rec_draft: Any, verdict: Any) -> Optional[dict[str, Any]]:
        v = verdict if isinstance(verdict, Mapping) else {}
        for kind, rec in (("final", rec_answer), ("draft", rec_draft)):
            if isinstance(rec, Mapping) and rec.get("file"):
                text, problem = _answer_text(ws, rec)
                if text or problem:
                    return {"kind": kind, "text": text, "file": rec["file"],
                            "problem": problem, "level": v.get("level")}
        if v.get("reason"):
            return {"kind": "final", "text": str(v["reason"])[:MAX_ANSWER_CHARS],
                    "file": v.get("file"), "problem": None, "level": v.get("level")}
        return None

    now = pick(case.get("answer"), case.get("draft"), case.get("verdict"))
    if now:
        return dict(now, round=None, set_aside_at=None, why=None)
    rounds = [r for r in case.get("rounds") or [] if isinstance(r, Mapping)]
    for r in reversed(rounds):
        old = pick(r.get("answer"), None, r.get("verdict"))
        if old:
            return dict(old, kind="earlier", round=r.get("round"),
                        set_aside_at=r.get("set_aside_at"), why=r.get("why"))
    return None


#: The answer's label, by its kind (_answer).
ANSWER_LABEL = {"final": "Answer", "draft": "Draft answer", "earlier": "Last answer"}


def answer_head(a: Mapping[str, Any]) -> tuple[str, str]:
    """(label, the line before the answer's text) for the map and the page."""
    kind = a.get("kind")
    head = []
    if kind == "draft":
        head.append("Not approved yet.")
    elif kind == "earlier":
        when = str(a.get("set_aside_at") or "")[:10]
        head.append(f"From the earlier round{' ' + str(a['round']) if a.get('round') else ''}"
                    f", set aside{' on ' + when if when else ''} when the finding was "
                    "reopened. Ascender is looking again; this may change.")
    if a.get("level"):
        head.append(f"Verdict: {a['level']}.")
    return ANSWER_LABEL.get(kind, "Answer"), " ".join(head)


def rounds_line(f: Mapping[str, Any]) -> Optional[str]:
    """Under the path of a reopened finding: the path below is the new round."""
    n = int(f.get("rounds_aside") or 0)
    if not n:
        return None
    return (f"Round {n + 1}: the path below is the new round. The earlier "
            f"{'round was' if n == 1 else f'{n} rounds were'} set aside when the finding was "
            "reopened; its plan, answer and verdict are kept in the Ledger.")


def _ended(case: Mapping[str, Any]) -> dict[str, Any]:
    a = case.get("action") or {}
    route = a.get("route")
    if case.get("status") == "closed":
        c = case.get("closed") or {}
        as_ = c.get("as")
        other = (case.get("links") or {}).get("merged_into") or c.get("into") \
            or "another finding"
        text = ENDED_TEXT.get(as_, str(as_ or "closed")).format(other=other)
        return {"as": as_, "at": c.get("at"), "text": text, "left_for_you": None}
    shipped = (a.get("shipped") or {}).get("day")
    if case.get("stage") == "follow-up":
        return {"as": "shipped", "at": shipped or a.get("drafted_at"),
                "text": f"shipped on {shipped or 'a day not recorded'}; Ascender checks it "
                        "about a week later", "left_for_you": None}
    left = None
    if route == "handoff":
        left = "hand it to the operators, then tell Ascender when it shipped"
    elif route in ("issue", "question") and not a.get("filed"):
        left = f"file the {route} (your go)"
    what = f": {ROUTE_TEXT[route]}" if route in ROUTE_TEXT else ""
    return {"as": "work-item", "at": a.get("drafted_at"),
            "text": (f"work item filed{what}" if a.get("filed") and route != "handoff"
                     else f"work item ready{what}"),
            "left_for_you": left}


#: The item a pause by a change asks with (ascender.changes.stale.KIND;
#: tests/test_guide_map.py holds it equal), and the choices it offers
#: (ascender.changes.stale.choices_at: they depend on the stage), in plain
#: words.
STALE_KIND = "staleness"
STALE_CHOICES = ("close it as resolved, start again from the newest data, or go on as it "
                 "was")
#: From verdict on, the study's answer is final: no re-baseline.
STALE_CHOICES_FINAL = ("go on as it was (its answer still holds), close it as resolved, or "
                       "end it and open a new finding on the newest data")


def stale_choices(stage: Any) -> str:
    """The choices a finding paused at this stage may take, in plain words."""
    from ascender.changes import stale as stale_mod
    return STALE_CHOICES_FINAL if stale_mod.answer_final(stage) else STALE_CHOICES


def _on_test_cluster(case: Mapping[str, Any]) -> bool:
    """Rung 3, after your go: the test runs on your test cluster."""
    return case.get("waiting") == store.WAITING[0] and bool((case.get("rung3") or {})
                                                            .get("approved"))


def _item_state(f: Mapping[str, Any], kind: str) -> Optional[str]:
    """"open" when an item of this kind waits on you for this finding,
    "answered" when your answer is in, else None (no item asks it)."""
    if any(w["kind"] == kind for s in f["steps"] for w in s["waits"]):
        return "open"
    if any(w["kind"] == kind for w in f.get("answered") or []):
        return "answered"
    return None


def _waits_with_no_item(f: Mapping[str, Any], case: Mapping[str, Any]) -> bool:
    """A paused finding, or one on your test cluster, waits on you even when
    no item asks it: today nothing else moves it on. Once your answer is in,
    Ascender acts on it."""
    if _on_test_cluster(case):
        return _item_state(f, "rung3-results") is None
    if case.get("waiting") == store.PAUSED_STALE:
        return _item_state(f, STALE_KIND) is None
    return False


def _state(f: Mapping[str, Any], case: Mapping[str, Any], latest_day: Optional[str]
           ) -> tuple[str, str]:
    """A finding's state and its one line (the first that holds)."""
    if f["group"] == "done":
        return "done", f["ended"]["text"] + "."
    launches = [l for l in case.get("launches") or [] if isinstance(l, Mapping)
                and l.get("state") in IN_FLIGHT]
    if launches:
        since = _clock(launches[-1].get("started_at"), latest_day)
        hours = parse_estimate(_estimate(case))["hours"]
        head = ((f"Running since {since[1]}, " if since else "Running, ")
                + (f"about {duration_text(hours)}" if _known(hours) else "time not known"))
        if f["group"] in ("go", "input"):
            # "Nothing to do" would be wrong while something else waits on
            # you (a second go, a question): say so instead.
            whats = list(dict.fromkeys(w["what"] for s in f["steps"] for w in s["waits"]))
            return "running", (f"{head}. Also waiting on you: "
                               + ("; ".join(whats) or "your choice, in chat") + ".")
        return "running", f"{head}. Nothing to do."
    if _on_test_cluster(case):
        held = _item_state(f, "rung3-results")
        if held == "answered":
            return "test-cluster", ("On your test cluster: your answer about its results is in; "
                                    "Ascender acts on it on the next run.")
        ask = "YOUR INPUT: tell us when results are ready, or that none will come"
        # No item asks it (handled, or never written): you say so in chat.
        return "test-cluster", ask + ("." if held == "open" else " (in chat: no item asks it).")
    if case.get("waiting") == store.PAUSED_STALE:
        days = ", ".join(str(d) for d in (case.get("stale") or {}).get("days") or []) \
            or "a later day"
        # With the standing rule off (today), only your choice moves a paused
        # finding on (ascender/cases/staleness.py). Re-checking it by itself
        # on the newest data is a standing-rule step (findings guide design,
        # owner 2026-11-25, "No longer needs you"), so the map does not
        # promise it.
        held = _item_state(f, STALE_KIND)
        if held == "answered":
            return "paused", (f"Paused by a change on {days}: your choice is in; Ascender acts "
                              "on it on the next run.")
        rec = stale_recommendation(case)
        said = rec["said"] if rec else STALE_LOOKS_FIRST
        where = "" if held == "open" else " (in chat: no item asks it)"
        return "paused", (f"Paused by a change on {days}: it waits for your choice{where}: "
                          f"{stale_choices(case.get('stage'))}. {said}")
    waits = [w for s in f["steps"] for w in s["waits"]]
    if f["group"] == "go":
        whats = list(dict.fromkeys(w["what"] for w in waits if w["need"] == "go"))
        return "waits-go", "Waits on your go: " + "; ".join(whats) + "."
    if f["group"] == "input":
        whats = list(dict.fromkeys(w["what"] for w in waits if w["need"] == "input"))
        return "waits-input", "Waits on your input: " + "; ".join(whats) + "."
    if case.get("waiting") == store.PARKED:
        return "parked", parked_text(case)
    return "moving-on", "Ascender moves it on by itself."


def _parked_keys(case: Mapping[str, Any]) -> str:
    held = (case.get("parked") or {}).get("held") or []
    return ", ".join(str(h.get("key")) for h in held if isinstance(h, Mapping)) or \
        "a value it needs"


def parked_text(case: Mapping[str, Any]) -> str:
    """A parked finding's one line: what is held, who said so, and when it
    is looked at again. From the case's own record (no snapshot is read)."""
    from ascender.cases import versions
    held = [h for h in (case.get("parked") or {}).get("held") or [] if isinstance(h, Mapping)]
    if not held:
        return "Parked: nobody can tell a value it needs; Ascender looks again once that changes."
    return ("Parked: " + "; ".join(versions.held_text(h) for h in held)
            + ". Nobody is asked again; Ascender looks again by itself once that changes.")


def _next(f: Mapping[str, Any]) -> str:
    st = f["state"]
    if st == "done":
        left = (f.get("ended") or {}).get("left_for_you")
        return f"Left for you: {left}." if left else "Nothing: it is done."
    if st == "running" and f["group"] in ("go", "input"):
        return "You answer what waits under its step; the test runs on."
    if st == "running":
        return "Nothing: when the test ends, Ascender picks it up."
    if st in ("test-cluster", "paused"):
        held = _item_state(f, "rung3-results" if st == "test-cluster" else STALE_KIND)
        if held is None:
            return ("You tell Ascender in chat when the results from your test cluster are "
                    "ready, or that none will come." if st == "test-cluster" else
                    f"You choose in chat: {stale_choices(f.get('stage'))}.")
        if any(s["waits"] for s in f["steps"]):
            return "You answer what waits under its step."
        return "Ascender acts on your answer on the next run."
    if st in ("waits-go", "waits-input"):
        return "You answer what waits under its step."
    if st == "parked":
        return ("Nothing. If you learn the value, give it in chat (`ascender case supply "
                f"{f['case_id']} --key KEY --value VALUE --who NAME`).")
    now = next((s for s in f["steps"] if s["state"] == "now"), None)
    return f"Ascender does the next step: {now['label']}." if now else \
        "Ascender moves it on by itself."


def _finding(ws: Path, case: Mapping[str, Any], events: Sequence[Mapping[str, Any]], *,
             goals_by_pool: Mapping[str, Mapping[str, int]], latest_day: Optional[str],
             problems: list[str]) -> dict[str, Any]:
    done = case.get("status") == "closed" or case.get("stage") in DONE_STAGES
    found, goal = _found(ws, case, goals_by_pool, latest_day, problems)
    steps = _steps(case, events, done=done, latest_day=latest_day)
    return {"case_id": case["case_id"], "title": case.get("title") or case["case_id"],
            "short_id": numbers.short_id(case),
            "measured": measured.words(measured.for_case(ws, case)),
            "pool_id": case.get("pool_id"), "also_pools": list(case.get("also_pools") or []),
            "status": case.get("status"), "stage": case.get("stage"),
            "waiting": case.get("waiting"), "group": "done" if done else "rest",
            "state": None, "state_text": None, "found": found, "goal": goal,
            "worth": _worth(ws, case), "notes": (notes := read_notes(ws, case["case_id"])),
            "plain": plain.notes_plain(notes), "answer": _answer(ws, case),
            "rounds_aside": len([r for r in case.get("rounds") or []
                                 if isinstance(r, Mapping)]),
            "steps": steps, "answered": [], "ended": _ended(case) if done else None,
            "next": None, "running_since": None, "requested": [], "buttons": [],
            "hold": None, "leads": leads_mod.summary(ws, case["case_id"]),
            "passed_on": _passed_on(case), "write_up": _write_up(case)}


def _write_up(case: Mapping[str, Any]) -> Optional[str]:
    """The drafted work item's file, when it is in the finding's own folder
    (the page links to it there); else None."""
    a = case.get("action")
    rel = str((a.get("file") if isinstance(a, Mapping) else None) or "")
    prefix = f"cases/{case['case_id']}/"
    if not rel.startswith(prefix) or ".." in rel.split("/"):
        return None
    return rel


def _passed_on(case: Mapping[str, Any]) -> bool:
    """A hand-off the owner passed on (the "approved" answer) and that has
    not shipped: what the page shows as "Passed on"."""
    a = case.get("action")
    if not isinstance(a, Mapping) or a.get("route") != "handoff":
        return False
    return bool(a.get("approved")) and not (a.get("shipped") or {}).get("day") \
        and case.get("status") != "closed"


def _number(x: Any) -> Optional[float]:
    """A goal row's value when it is a real, finite number; else None."""
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        return None
    return float(x)


def _place(f: dict[str, Any], case: Mapping[str, Any], ref: dict[str, Any]) -> None:
    """Put one open item under its step of this finding."""
    kind = ref["kind"]
    step = ITEM_STEP.get(kind)
    if step is None and kind == "blind-spot":
        for b in case.get("blind_spots") or []:
            if isinstance(b, Mapping) and b.get("item_id") == ref["item_id"] \
                    and str(b.get("key") or "").startswith(CHECKOUT_KEYS):
                step = "checkout"
    if step is None:
        step = _now_step(f["steps"])
    ref["step"] = step
    # A question shows the finding's leads list: the map names how many, and
    # the one Ascender would do next; the page shows them all.
    if kind in LEADS_KINDS:
        ref["leads"] = f.get("leads") or ({"count": 0} if kind == "try-again" else None)
    next(s for s in f["steps"] if s["step"] == step)["waits"].append(ref)


def _finish(f: dict[str, Any], case: Mapping[str, Any], latest_day: Optional[str]) -> None:
    waits = [w for s in f["steps"] for w in s["waits"]]
    if f["group"] != "done":
        f["group"] = "go" if any(w["need"] == "go" for w in waits) else \
            "input" if waits or _waits_with_no_item(f, case) else "rest"
    wi = next(s for s in f["steps"] if s["step"] == "work-item")
    if any(w["kind"] == "issue-approval" for w in wi["waits"]):
        wi["text"] += "; file it? (filing on GitHub comes after the path's end, with your go)"
    f["state"], f["state_text"] = _state(f, case, latest_day)
    f["next"] = _next(f)
    flying = [l for l in case.get("launches") or [] if isinstance(l, Mapping)
              and l.get("state") in IN_FLIGHT]
    clock = _clock(flying[-1].get("started_at"), latest_day) if flying else None
    f["running_since"] = clock[0] if clock and f["state"] == "running" else None


#: The scheduled session's environment, as `ascender move-on` sees it there.
#: The map says "moves it on by itself" only for a step that session may do.
SCHEDULED = {"ASCENDER_UNATTENDED": "1"}
NEEDS_SESSION_NEXT = ("You open a chat with Ascender (the ascender-guide skill); with you "
                      "there, it does this step. Any go still asks you.")


def _needs_session(ws: Path, findings: Mapping[str, dict[str, Any]],
                   cases: Mapping[str, Mapping[str, Any]], problems: list[str]) -> None:
    """A finding the map would call "moving on by itself" whose next step
    the scheduled run may not do (`ascender move-on` stops it as "session":
    the standing rule is off or does not cover the step, or an answer needs
    someone present) waits on a session with you instead. One whose step
    refused last time, with nothing changed since (move-on's "stuck"), is
    stuck; one waiting for a day's snapshot ("waiting-data") waits for data.
    A test running whose records can't be copied (sync stuck) is stuck too.
    The map asks the same code `ascender move-on` asks (moving_on's entry,
    standing_rule.session_may, as a scheduled session), so the two never
    disagree, and it never promises what the scheduled run won't do
    (findings guide design, owner 2026-11-25; final check, open question
    (al); owner 2026-12-04). Reads only."""
    from ascender import moving_on, standing_rule
    rest = [f for f in findings.values() if f["group"] == "rest"
            and f["state"] in ("moving-on", "running")]
    if not rest:
        return
    busy = [f["case_id"] for f in findings.values() if f["state"] == "running"]

    def covers(step: str) -> bool:
        return standing_rule.covers(ws, step).ok
    for f in rest:
        try:
            e = moving_on._entry(ws, f, cases[f["case_id"]], busy=busy, requested=[],
                                 environ=SCHEDULED, unattended_=True, rule_covers=covers)
        except (OSError, ValueError, KeyError, TypeError, standing_rule.RuleError) as exc:
            problems.append(f"finding {f['case_id']}: what the scheduled run may do could "
                            f"not be read ({exc})")
            continue
        hold = e.get("hold") or {}
        if e.get("stop") in ("stuck", "waiting-data") and hold:
            f["state"] = e["stop"]
            f["hold"] = dict(hold)
            if hold.get("setup"):
                # A wait for a setup fix (`ascender case ask-setup`) is held
                # as stuck, but says what it waits for.
                why = str(hold.get("why")).rstrip(".")
                f["state_text"] = why[:1].upper() + why[1:] + "."
            elif e["stop"] == "stuck":
                f["state_text"] = "Stuck: " + str(hold.get("why")).rstrip(".") + "."
            else:
                f["state_text"] = (f"Waits for data {hold.get('short')}: "
                                   f"{hold.get('reason')}.")
            f["next"] = ("Nothing from you. " if e["stop"] == "waiting-data" else "") \
                + str(hold.get("clears"))
            continue
        if f["state"] != "moving-on" or e.get("stop") != "session":
            continue
        f["group"], f["state"] = "input", "needs-session"
        f["state_text"] = ("Its next step needs a session with you: "
                           + str(e.get("why") or "the scheduled run may not do it") + ".")
        f["next"] = NEEDS_SESSION_NEXT


# --------------------------------------------------------------------------- #
# The page's buttons and go cards (build step 4; findings guide design, owner
# 2026-11-25). Here, not in ascender/ui/, so the page and the chat guide
# offer the same choices from one map (`ascender map --json`).
# --------------------------------------------------------------------------- #

#: What a button does (the shape block, "Button").
BUTTONS = ("go", "answer", "not-worth-it", "change-plan", "do-now", "reject-fact",
           "reject-work-item", "reopen-finding")
#: The undo buttons: what Ascender did by itself (or how a finding ended)
#: taken back by you (design, "No longer needs you"). Shown on every finding
#: they apply to, done ones too, and named with their command in chat.
UNDO = ("reject-fact", "reject-work-item", "reopen-finding")
#: The closed ways a finding can't be reopened from: reopen the finding it
#: went into instead (edit.reopen refuses them).
NOT_REOPENED = ("merged", "duplicate")
#: A go button's words, by the item's kind.
GO_LABEL = {"launch-approval": "Run it", "plan-approval": "Approve the plan",
            "draft-approval": "Approve the answer",
            "rung3-approval": "Hand it to your test cluster", "issue-approval": "File it"}
#: Why each go needs you (design, "A go (costly)" and "Stays outside the map").
NEEDS_YOU = {
    "launch-approval": "A simulator run costs compute time and money.",
    "rung3-approval": "A sim2real hand-off needs your test cluster and your people.",
    "issue-approval": "Filing on GitHub is public and can't be taken back.",
    "plan-approval": "The standing rule does not approve this plan, so it waits for you.",
    "draft-approval": "The standing rule does not approve this answer, so it waits for you.",
}
#: What each go costs, in plain words, when the plan's estimate is not the
#: point (the plan and launch gos show the estimate itself).
COST_TEXT = {
    "rung3-approval": "your test cluster and your people's time",
    "issue-approval": "no money; it is public and can't be taken back",
    "draft-approval": "nothing: approving an answer launches nothing",
}
#: Kinds whose card shows the plan's estimate, the limit and the past runs.
COSTED = ("launch-approval", "plan-approval")
#: The go card shows the plan in at most this many lines, each cut to
#: PLAN_LINE_CHARS characters (the plan file has all of it).
PLAN_LINES = 4
PLAN_LINE_CHARS = 240
#: Ascender's recommendation, as its notes say it: one line
#: "Ascender recommends: <what>[, because <why>]" (a leading "- " or "**"
#: is allowed). The scheduled run writes it (skills/ascender-tick).
_RECOMMENDS = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?ascender recommends(?:\*\*)?\s*:"
                         r"\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
_BECAUSE = re.compile(r"[,;]?\s+because\s+", re.I)
NO_RECOMMENDATION = ("Ascender has not written a recommendation yet (its notes on this "
                     "finding give none). Decide from the plan and the cost.")


def _short(text: Any, limit: int = PLAN_LINE_CHARS) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= limit else t[:limit - 3].rstrip() + "..."


def recommendation(notes: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Ascender's recommendation from its notes (the shape block, GoCard).
    The newest note wins: the first matching line of the file. Never made
    up: with none written, text is None. A line that names nothing
    ("Ascender recommends:" and no words after it) is not one."""
    for line in str((notes or {}).get("text") or "").splitlines():
        m = _RECOMMENDS.match(line)
        if not m:
            continue
        parts = _BECAUSE.split(m.group(1).strip("* "), maxsplit=1)
        text = _short(parts[0].rstrip(" .,;*"), 400)
        if not text:
            continue
        why = _short(parts[1].rstrip(" ."), 600) if len(parts) > 1 else None
        date = (notes or {}).get("date")
        said = f"Ascender recommends: {text}" + (f", because {why}" if why else "") \
            + f" (from its notes, {date})."
        return {"text": text, "why": why, "date": date, "said": said}
    return {"text": None, "why": None, "date": None, "said": NO_RECOMMENDATION}


#: Ascender's best guess on a question that waits on you, as its notes say
#: it: one line "Ascender's best guess: <what>[, because <why>]", or, for one
#: item of several, "Ascender's best guess (<item ID>): ...". The scheduled
#: run writes it when it has one (skills/ascender-tick). Findings guide
#: design, owner 2026-11-25, "Your input": "Each one asks one plain question,
#: gives Ascender's best guess when it has one".
_GUESS = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?ascender(?:'|’)?s best guess"
                    r"(?:\s*\(([^)]*)\))?(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.I)
NO_GUESS = ("Ascender has written no best guess for this (its notes give none). Answer "
            "from what you know.")


#: What the map says of a paused finding Ascender has not looked at yet.
STALE_LOOKS_FIRST = ("Ascender looks at the change on its next run, and then recommends "
                     "one.")
#: A paused finding's recommendation, in plain words (ascender.cases.staleness.LABEL).
STALE_WORDS = {"close-resolved": "end it as resolved",
               "re-baseline": "start again from the newest data",
               "keep-going": "go on as it was",
               "new-finding": "end it and open a new finding on the newest data"}


def stale_recommendation(case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Ascender's recommendation on a finding a change paused (`ascender
    case stale-recommend`), or None when it has not looked yet."""
    rec = ((case.get("stale") or {}).get("recommendation")) or None
    if not isinstance(rec, Mapping) or rec.get("choice") not in STALE_WORDS:
        return None
    from ascender import standing_rule
    text = STALE_WORDS[rec["choice"]]
    why = _short(rec.get("because"), 600) or None
    asks = rec.get("asks_you_because")
    # The standing rule's whole answer (issue #36), when it was stored; an
    # older recommendation has only its one line, shown as it is. With the
    # rule not covering the step, the conditions worked out all the same
    # (issue #148) say which one failed.
    doc = rec.get("why_asks")
    block = standing_rule.why_lines(doc, markdown=False)
    if not block:
        doc = rec.get("reading")
        block = standing_rule.why_lines(doc, markdown=False)
    said = (f"Ascender recommends: {text}" + (f", because {why}" if why else "") + "."
            + (f" It asks you because {asks}." if asks else ""))
    return {"text": text, "why": why, "date": str(rec.get("at") or "")[:10] or None,
            "said": said, "choice": rec["choice"], "item_id": rec.get("item_id"),
            "why_asks": doc if block else None, "why_lines": block}


def best_guess(notes: Optional[Mapping[str, Any]], item_id: str) -> dict[str, Any]:
    """Ascender's best guess on one question, from its notes (ItemRef
    "best_guess"): the line naming this item wins, else the first line
    naming no item. Never made up: with none written, text is None."""
    general = None
    for line in str((notes or {}).get("text") or "").splitlines():
        m = _GUESS.match(line)
        if not m:
            continue
        named = (m.group(1) or "").strip()
        if named and named != item_id:
            continue
        parts = _BECAUSE.split(m.group(2).strip("* "), maxsplit=1)
        text = _short(parts[0].rstrip(" .,;*"), 400)
        if not text:
            continue
        why = _short(parts[1].rstrip(" ."), 600) if len(parts) > 1 else None
        date = (notes or {}).get("date")
        got = {"text": text, "why": why, "date": date,
               "said": f"Ascender's best guess: {text}" + (f", because {why}" if why else "")
               + f" (from its notes, {date})."}
        if named:
            return got
        general = general or got
    return general or {"text": None, "why": None, "date": None, "said": NO_GUESS}


def _plan_lines(case: Mapping[str, Any]) -> list[str]:
    fields = ((case.get("plan") or {}).get("fields") or {})
    if not isinstance(fields, Mapping) or not fields:
        return []
    out = []
    rung = _rung(case)
    if rung is not None:
        out.append("How: " + METHODS[rung] + ".")
    for key, words in (("rung_why", "Why this way"), ("predicted_gain", "Expected gain")):
        if str(fields.get(key) or "").strip():
            out.append(f"{words}: {_short(fields[key])}")
    side = fields.get("side_effects_to_watch")
    if isinstance(side, list) and side:
        out.append("Watch for: " + _short("; ".join(str(x) for x in side)))
    elif str(side or "").strip():
        out.append("Watch for: " + _short(side))
    return [_short(x) for x in out[:PLAN_LINES]]


#: The plan file is read up to this size for its plain section.
MAX_PLAN_BYTES = 256 * 1024


def _plan_plain(ws: Path, case: Mapping[str, Any]) -> list[str]:
    """The plan's "## In plain words" lines (ascender.plain.plan_plain), or
    [] when the plan has none, or its file is not a plain file under the
    finding's folder."""
    rel = (case.get("plan") or {}).get("file")
    if not isinstance(rel, str) or not rel:
        return []
    root = store.case_dir(ws, case["case_id"]).resolve()
    p = (Path(ws) / rel).resolve()
    if root not in p.parents or not p.is_file():
        return []
    try:
        with open(p, "rb") as fh:
            data = fh.read(MAX_PLAN_BYTES)
    except OSError:
        return []
    return [_short(x) for x in plain.plan_plain(data.decode("utf-8", errors="replace"))]


def _go_card(f: Mapping[str, Any], case: Mapping[str, Any], ref: Mapping[str, Any], *,
             cost_rows: Sequence[Mapping[str, Any]], limit: Optional[str]) -> dict[str, Any]:
    """One go's card (the shape block, GoCard). Reads nothing itself."""
    kind = ref["kind"]
    plan = case.get("plan") or {}
    costed = kind in COSTED
    est = _estimate(case)
    cost: dict[str, Any] = {"text": COST_TEXT.get(kind, ""), "estimate": None,
                            "hours": None, "dollars": None}
    if costed:
        p = parse_estimate(est)
        words = _estimate_text(est)
        computed = isinstance(est, Mapping) and est.get("computed") is True
        cost.update(estimate=_short(words, 400) if words else None,
                    hours=p["hours"], dollars=p["dollars"])
        whose = "Ascender's computed estimate" if computed else "the plan's estimate"
        cost["text"] = (f"{whose}: {cost['estimate']}" if cost["estimate"]
                        else "the plan gives no cost estimate")
    return {"item_id": ref["item_id"], "kind": kind, "ask": GO_ASK.get(kind, "give your go?"),
            "label": GO_LABEL.get(kind, "Give the go"),
            "finding": {"case_id": f["case_id"], "title": f["title"], "pool_id": f["pool_id"],
                        "short_id": f.get("short_id"), "measured": f.get("measured")},
            "found": (f.get("found") or {}).get("text") or "nothing recorded",
            "worth": f.get("worth") or "not known yet",
            "plan": _plan_lines(case),
            "plan_file": plan.get("file") if isinstance(plan.get("file"), str) else None,
            "cost": cost, "limit": limit if costed else None,
            "needs_you": NEEDS_YOU.get(kind, "It needs your go."),
            "cost_history": cost_history_line(cost_rows) if costed else None,
            "recommendation": recommendation(f.get("notes")),
            **_why_asks(case, ref)}


#: Go kinds the standing rule never covers (standing_rule.STILL_ASKS):
#: their card says so in one line.
NEVER_KIND = {"rung3-approval": "rung3", "issue-approval": "file"}


def _why_asks(case: Mapping[str, Any], ref: Mapping[str, Any]) -> dict[str, Any]:
    """The card's "Why this asks you" (issue #36): the standing rule's
    answer the step kept for this very item (case.json `why_asks`), or, for
    a kind the rule never covers, one line saying so. None kept (an older
    card): nothing, and the card shows what it always did."""
    from ascender import standing_rule
    kind = ref.get("kind")
    if kind in NEVER_KIND:
        doc = standing_rule.never(NEVER_KIND[kind],
                                  standing_rule.NEVER_WHAT[NEVER_KIND[kind]]).explain()
    else:
        doc = (case.get("why_asks") or {}).get(ref.get("item_id"))
    lines = standing_rule.why_lines(doc, markdown=False)
    return {"why_asks": doc if lines else None, "why_lines": lines}


def _plan_changeable(case: Mapping[str, Any]) -> bool:
    """At the run go, the plan may still change: it is approved, and no run
    was approved or started under it yet (no launch, no launch or rung 3
    approval, no rung 3 go). The same rule as stages.review_plan's rework at
    stage run (a test holds the two together)."""
    if case.get("stage") != "run" or not (case.get("plan") or {}).get("approved"):
        return False
    if case.get("launches") or (case.get("rung3") or {}).get("approved"):
        return False
    return not any(isinstance(a, Mapping) and a.get("kind") in ("launch", "rung3")
                   for a in case.get("approvals") or [])


def undoable_fact(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The finding's decision fact when Ascender approved it under the
    standing rule and that approval still stands as the fact's newest
    choice: {"path", "digest" (the draft's sha256)}; else None. You can
    reject it (knowledge.decide takes a rule's approval back; findings guide
    design, owner 2026-11-25, "No longer needs you"). Reads only."""
    row = (case.get("verdict") or {}).get("decision_fact") or {}
    if not isinstance(row, Mapping) or not row.get("approved_under_rule"):
        return None
    from ascender import knowledge
    try:
        return knowledge.rule_approval_to_undo(ws, str(row.get("path") or ""),
                                               event_id=str(row["approved_under_rule"]))
    except (OSError, ValueError, knowledge.KnowledgeError):
        return None


def _work_item_rejectable(case: Mapping[str, Any]) -> bool:
    """A drafted work item you can still reject: the finding is at stage
    action, its work item is drafted, and nothing was filed on GitHub (that
    can't be taken back)."""
    a = case.get("action") or {}
    return (case.get("status") == "open" and case.get("stage") == "action"
            and bool(a.get("file") or a.get("drafted_at")) and not a.get("filed"))


def _undo_buttons(f: Mapping[str, Any], case: Mapping[str, Any], add: Callable[..., None],
                  fact: Optional[Mapping[str, Any]]) -> None:
    cid = f["case_id"]
    if fact:
        add("reject-fact", "Reject the decision fact",
            "Ascender approved this finding's decision fact under the standing rule. "
            "Rejected, it is set to deprecated and reaches no agent. Your note says why.",
            command=f"ascender knowledge reject {fact['path']} --digest "
                    f"{str(fact['digest'])[:12]} --who NAME --note WHY",
            fact={"path": fact["path"], "digest": fact["digest"]})
    if _work_item_rejectable(case):
        add("reject-work-item", "Reject the work item",
            "Takes back the work item Ascender drafted: the finding ends as rejected, with "
            "your note. You can reopen it after.",
            command=f"ascender case act {cid} --choice rejected --who NAME --note WHY")
    closed = case.get("closed") or {}
    if case.get("status") == "closed" and closed.get("as") not in NOT_REOPENED:
        add("reopen-finding", "Reopen it",
            "Takes back how it ended: the finding goes back in progress, with your reason, "
            "and Ascender takes it on from the start.",
            command=f"ascender case reopen {cid} --who NAME --reason WHY")


def _buttons(f: Mapping[str, Any], case: Mapping[str, Any],
             fact: Optional[Mapping[str, Any]] = None) -> list[dict[str, Any]]:
    """The finding's buttons (the shape block, Button), in the order shown.
    `fact`: undoable_fact's answer for this finding (read by the caller)."""
    out: list[dict[str, Any]] = []

    def add(do: str, label: str, why: str, *, item: Optional[Mapping[str, Any]] = None,
            step: Optional[str] = None, command: Optional[str] = None,
            fact: Optional[Mapping[str, Any]] = None) -> None:
        out.append({"do": do, "label": label, "why": why,
                    "item_id": item["item_id"] if item else None,
                    "kind": item["kind"] if item else None, "step": step,
                    "command": command, "fact": dict(fact) if fact else None})
    waits = [w for s in f["steps"] for w in s["waits"]]
    for w in waits:
        if w["need"] == "go":
            add("go", GO_LABEL.get(w["kind"], "Give the go"),
                "One click, then Confirm. No code to type: the go is used once and "
                "recorded as yours, from the page.", item=w)
    for w in waits:
        if w["need"] == "input":
            add("answer", "Answer: " + w["what"], "A short form: your answer, then Confirm.",
                item=w)
    _undo_buttons(f, case, add, fact)
    if f["group"] == "done" or f["state"] == "running":
        return out
    plan_item = next((w for w in waits if w["kind"] == "plan-approval"), None)
    # Your answer to a run's go is in and waits for Ascender to act on it:
    # the run is as good as approved, so the plan is no longer offered for
    # change (the careful reading; findings guide design, owner 2026-11-25,
    # build step 4).
    run_answered = any(w["kind"] in ("launch-approval", "rung3-approval")
                       for w in f.get("answered") or [])
    if (case.get("stage") == "plan-review" and plan_item) or (
            _plan_changeable(case) and not run_answered):
        add("change-plan", "Change the plan",
            "Sends the plan back with your note; Ascender redrafts it from your note on the "
            "next run.", item=plan_item if case.get("stage") == "plan-review" else None)
    add("not-worth-it", "Not worth it",
        "Ends the finding as \"nothing to do\", with your reason.")
    if f["state"] == "moving-on":
        from ascender import guide_requests
        nxt = next((s["step"] for s in f["steps"] if s["state"] in ("now", "todo")
                    and s["step"] in guide_requests.REQUEST_STEPS), None)
        asked = {r.get("step") for r in f.get("requested") or []}
        if nxt and nxt not in asked:
            add("do-now", "Do this now",
                f"Queues \"{STEP_LABELS[nxt]}\" for the next scheduled run. It grants "
                "nothing: a go still asks you.", step=nxt)
    return out


def _page_parts(ws: Path, findings: Mapping[str, dict[str, Any]],
                cases: Mapping[str, Mapping[str, Any]], problems: list[str]) -> None:
    """Fill each finding's requested, buttons and go cards. Reads only: the
    request queue (guide/requests/), the cost record and the cost limit
    (asked of standing_rule; guide.py never reads the limit itself)."""
    from ascender import guide_requests, standing_rule
    try:
        req = guide_requests.requested_steps(ws)
    except (OSError, ValueError, TypeError) as exc:
        problems.append(f"the page's requests could not be read ({exc})")
        req = {}
    goes = [(f, w) for f in findings.values() for s in f["steps"] for w in s["waits"]
            if w["need"] == "go"]
    rows: list[dict[str, Any]] = []
    limit = None
    if goes:
        rows = read_run_costs(ws, problems)
        limit = standing_rule.limit_text(standing_rule.cost_limit(ws))
    for f, w in goes:
        w["card"] = _go_card(f, cases[f["case_id"]], w, cost_rows=rows, limit=limit)
        w["card"]["plan_plain"] = _plan_plain(ws, cases[f["case_id"]])
    for f in findings.values():
        for st in f["steps"]:
            for w in st["waits"]:
                said = plain.item_note(f.get("notes"), w["item_id"])
                if said and w.get("plain"):
                    w["plain"] = dict(w["plain"], ask=said)
                if w.get("kind") == STALE_KIND and w.get("plain"):
                    w["plain"] = dict(w["plain"], **stale_card(
                        ws, f["case_id"], w["item_id"], case=cases[f["case_id"]]))
                if w["need"] == "input":
                    rec = stale_recommendation(cases[f["case_id"]]) \
                        if w.get("kind") == STALE_KIND else \
                        recheck_recommendation(cases[f["case_id"]], w["item_id"]) \
                        if w.get("kind") == "change-recheck" else None
                    w["best_guess"] = (dict(rec, said=rec["said"]) if rec
                                       and rec.get("item_id") in (None, w["item_id"])
                                       else best_guess(f.get("notes"), w["item_id"]))
    for cid, f in findings.items():
        f["requested"] = list(req.get(cid) or [])
        f["buttons"] = _buttons(f, cases[cid], undoable_fact(ws, cases[cid]))


def _top(doc: Mapping[str, Any], tick_line: Optional[Mapping[str, Any]], pending: int
         ) -> dict[str, Any]:
    titles = {f["case_id"]: f["title"] for f in list(doc["findings"]) + list(doc["done"])}
    refs = [w for f in list(doc["findings"]) + list(doc["done"]) for s in f["steps"]
            for w in s["waits"]] + list(doc["other"])

    def row(w: Mapping[str, Any]) -> dict[str, Any]:
        return {"item_id": w["item_id"], "case_id": w["case_id"],
                "title": titles.get(w["case_id"]), "what": w["what"],
                "pool_id": w.get("pool_id")}
    inprog = doc["findings"]
    session = [f for f in inprog if f["state"] == "needs-session"]
    parked = [f for f in inprog if f["group"] == "rest" and f["state"] == "parked"]
    stuck = [f for f in inprog if f["group"] == "rest" and f["state"] == "stuck"]
    waiting = [f for f in inprog if f["group"] == "rest" and f["state"] == "waiting-data"]
    waits = [f for f in inprog if f["group"] in ("go", "input") and f not in session]
    running = [f for f in inprog if f["group"] == "rest" and f["state"] == "running"]
    since = [f["running_since"] for f in running if f.get("running_since")]
    done = doc["done"]
    # A work item with something left for you is "ready"; one already filed
    # or shipped is finished, and nothing is left.
    work = [f for f in done if f["ended"]["as"] == "work-item" and f["ended"]["left_for_you"]]
    finished = [f for f in done if f["ended"]["as"] in ("shipped", "filed")
                or (f["ended"]["as"] == "work-item" and not f["ended"]["left_for_you"])]
    nothing = [f for f in done if f["ended"]["as"] == "nothing-to-do"]
    flags = None
    if tick_line is not None:
        keys = ("signals", "attached", "repeats", "watch_only", "waiting", "opened")
        flags = {"snapshot_id": tick_line.get("snapshot_id"),
                 **{k: _count(tick_line.get(k)) for k in keys}, "pending_now": pending}
        flags["text"] = _flags_text(flags)
    elif pending:
        flags = {"snapshot_id": None, "signals": 0, "attached": 0, "repeats": 0,
                 "watch_only": 0, "waiting": 0, "opened": 0, "pending_now": pending}
        flags["text"] = _flags_text(flags)
    questions: list[dict[str, Any]] = []
    batch = [w for w in refs if w.get("batch") == FACT_BATCH]
    for w in refs:
        if w["need"] != "input":
            continue
        if w.get("batch") == FACT_BATCH:
            if w is batch[0]:      # the batch is one row, where its first item is
                questions.append({"item_id": w["item_id"], "case_id": None, "title": None,
                                  "what": batch_what(len(batch)), "pool_id": None,
                                  "item_ids": [b["item_id"] for b in batch],
                                  "batch": FACT_BATCH})
            continue
        questions.append(row(w))
    return {"decisions": [row(w) for w in refs if w["need"] == "go"],
            "questions": questions,
            "in_progress": {"total": len(inprog), "waits_on_you": len(waits),
                            "running": len(running), "running_since": since,
                            "needs_session": len(session), "parked": len(parked),
                            "stuck": len(stuck),
                            "stuck_why": list(dict.fromkeys(
                                str((f.get("hold") or {}).get("short")) for f in stuck)),
                            "waiting_data": len(waiting),
                            "waiting_until": list(dict.fromkeys(
                                str((f.get("hold") or {}).get("short")) for f in waiting)),
                            "moving_on": len(inprog) - len(waits) - len(running)
                            - len(session) - len(parked) - len(stuck) - len(waiting)},
            "answered": {"total": len(done), "work_items": len(work),
                         "work_items_finished": len(finished),
                         "nothing_to_do": len(nothing),
                         "other": len(done) - len(work) - len(finished) - len(nothing)},
            "latest_flags": flags}


def _verdicts_wait(ws: Path, problems: list[str]) -> Optional[str]:
    """The day recorded with another day's list that every later verdict
    waits on, with its current error (#417); None when there is none."""
    from ascender.snapshot import daily as sdaily
    try:
        return sdaily.reused_wait_line(ws)
    except (OSError, ValueError) as exc:
        problems.append(f"could not read the snapshot days: {exc}")
        return None


def _open_notes(ws: Path, problems: list[str]) -> int:
    """How many rule notes are open (rules/notes/): the sweep reads them."""
    from ascender.rules import notes
    try:
        return notes.open_count(ws)
    except (OSError, ValueError) as exc:
        problems.append(f"the rule notes could not be read ({exc})")
        return 0


def _asked_nothing(ws: Path, day: Optional[str], problems: list[str]
                   ) -> dict[str, dict[str, str]]:
    """{pool: {tool: why}} for each pool a tool asked nothing for on the
    latest day (recorder.lists.pools_asked_nothing): not a quiet day."""
    if not day:
        return {}
    from ascender.recorder import lists
    try:
        return lists.pools_asked_nothing(ws / "snapshots" / day)
    except (OSError, ValueError) as exc:
        problems.append(f"which tool asked nothing for which pool could not be read ({exc})")
        return {}


def _count(x: Any) -> int:
    """A tick line's count; 0 for anything that is not a whole number."""
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else 0


def _flags_text(fl: Mapping[str, Any]) -> str:
    parts = []
    if fl["attached"]:
        parts.append(f"{fl['attached']} joined findings in progress")
    if fl["repeats"]:
        parts.append(f"{fl['repeats']} " + ("was a repeat of a finding already done"
                                            if fl["repeats"] == 1 else
                                            "were repeats of findings already done"))
    if fl["watch_only"]:
        parts.append(f"{fl['watch_only']} only for watching")
    if fl["waiting"]:
        parts.append(f"{fl['waiting']} new, waiting to be grouped")
    if fl["opened"]:
        parts.append(f"{_n(fl['opened'], 'new finding')} opened")
    if fl["snapshot_id"] is None:
        text = "No tick yet."
    elif parts:
        text = ", ".join(parts) + "."
    else:
        text = "no flags."
    if fl["snapshot_id"] is not None and not fl["waiting"] and not fl["opened"]:
        text += " Nothing new there."
    if fl["pending_now"]:
        n = fl["pending_now"]
        text += f" {_n(n, 'flag')} {'waits' if n == 1 else 'wait'} to be grouped into findings."
    return text


# --------------------------------------------------------------------------- #
# The to-do lists, and which items are routine (issue #148, part 2). The map
# gives each open item its list and whether it is routine; the pages show
# them (part 3), and approving routine items together is part 4. Reads only.
# --------------------------------------------------------------------------- #

#: The to-do lists, in order (issue #148, "Which question goes where"): key,
#: then the name the page shows. The first five are the questions; the last
#: three are the quick ones.
LISTS = {
    "fix-here": "Fix on this machine",
    "costly": "Costs money, or can't be undone",
    "only-you": "Only you know this",
    "either-way": "A finding could go either way",
    "daily-checks": "How daily checks work",
    "routine": "Routine approvals",
    "handoffs": "Hand-offs",
    "needs-chat": "Steps that need a chat",
}
#: Each inbox kind's list when it is not routine. Every kind in inbox.KINDS
#: is here (a test holds that): a new kind fails that test until it is
#: placed. A `staleness` or `fact-approval` that qualifies as routine goes
#: under "routine" instead (ROUTINE_KINDS). The table names `plan-approval`
#: only under "Routine approvals"; one that does not qualify (no plan saved
#: for it, a Spotlights round, a plan you sent back) is asked on its own,
#: beside the draft answers.
KIND_LIST = {
    "setup": "fix-here",
    **{k: "costly" for k in ("launch-approval", "rung3-approval", "issue-approval",
                             "cluster-change")},
    **{k: "only-you" for k in ("blind-spot", "rung3-results", "traffic-stop", "epp-rollout",
                               "goal-not-known", "hand-score", "code-review")},
    **{k: "either-way" for k in ("staleness", "try-again", "change-recheck", "follow-up",
                                 "draft-approval", "grouping-unsure", "which-case",
                                 "merge-offer", "due", "plan-approval", "no-effect")},
    **{k: "daily-checks" for k in ("metric-change", "rule-change", "rule-promotion",
                                   "early-refit", "objective-change", "pool-change",
                                   "rule-approval", "baselines-update", "fact-approval",
                                   "checks-review", "rule-lint", "waste-goal",
                                   "pool-onboarding")},
    "handoff": "handoffs",
}
#: The list of the findings whose next step needs a session with you (state
#: needs-session): no item asks them.
NEEDS_CHAT_STATE = "needs-session"
#: The kinds that can be routine. Only a finding's own decision fact can be
#: (standing_rule.check_decision_fact): the facts with no finding wait as one
#: card, and that card is never routine.
ROUTINE_KINDS = ("plan-approval", STALE_KIND, "fact-approval")
#: Approvals that are never routine, whatever their checks say, and why.
NEVER_ROUTINE = {
    "draft-approval": "accepting a draft answer accepts Ascender's conclusion, so each is "
                      "asked on its own",
    "rule-approval": "a new rule changes when Ascender flags a day, so each is asked on its "
                     "own (owner, 2026-12-16)",
    "baselines-update": "new baselines change when Ascender flags a day, so each is asked on "
                        "its own (owner, 2026-12-16)",
    "launch-approval": "a run can cost money",
    "rung3-approval": "a test on your test cluster needs your people and can't be undone",
    "issue-approval": "filing an issue on GitHub can't be undone",
    "cluster-change": "a change to cluster.yaml can widen what Ascender reads",
}
#: Why any other kind is never routine.
NOT_AN_APPROVAL = ("it is not an approval Ascender suggests: it asks what only you can "
                   "choose or say")
#: What makes an item routine (issue #148, "Routine approvals"). All three
#: must hold; "not known" counts as no.
ROUTINE_CONDITIONS = (
    "Ascender suggests it, and the suggestion is saved as a choice",
    "Saying yes costs no money, closes no finding and does not widen what Ascender reads",
    "Every check the standing rule makes for this step passes",
)
#: A plan's third condition: the rule has no checks of its own for a plan,
#: so it is shown as this, never as "yes" (issue #148: the page must not say
#: a plan "passed every check").
NO_CHECKS = "none to make"
PLAN_NO_CHECKS = "The standing rule has no checks of its own for a plan"
#: The standing rule's step for each kind that can be routine.
ROUTINE_STEP = {"plan-approval": "plan", STALE_KIND: "stale-keep-going",
                "fact-approval": "decision-fact"}
#: The events of the owner sending a plan back (stages.SENT_BACK["plan"]; a
#: test holds them equal): the rule never approves those very bytes.
PLAN_SENT_BACK = ("plan-reworked", "plan-denied")
#: A choice that ends the finding: saying yes to it is never routine.
_CLOSES = ("close-resolved", "new-finding")
_DRAFT_SHA = re.compile(r"Draft sha256: `([0-9a-f]{64})`")


class _Routine:
    """The three routine conditions of one item, asked in order: the first
    that fails (no, or not known) ends it, and the rest are "not checked"."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.suggests: Optional[str] = None
        self.checks: list[dict[str, Any]] = []
        self.own_checks = True
        self.lines: list[str] = []

    def yes(self, detail: str = "") -> None:
        self.rows.append({"n": len(self.rows) + 1, "label": ROUTINE_CONDITIONS[len(self.rows)],
                          "result": "yes", "detail": detail})

    def _out(self, ok: bool, failed: Optional[dict[str, Any]], why: str,
             kind: str) -> dict[str, Any]:
        rest = [{"n": i + 1, "label": ROUTINE_CONDITIONS[i], "result": "not checked",
                 "detail": ""} for i in range(len(self.rows), len(ROUTINE_CONDITIONS))]
        return {"routine": ok, "list": "routine" if ok else KIND_LIST.get(kind, "either-way"),
                "suggests": self.suggests, "conditions": self.rows + rest, "failed": failed,
                "checks": self.checks, "own_checks": self.own_checks, "why": why,
                "why_lines": [why] + self.lines}

    def stop(self, detail: str, kind: str, *, result: str = "no") -> dict[str, Any]:
        row = {"n": len(self.rows) + 1, "label": ROUTINE_CONDITIONS[len(self.rows)],
               "result": result, "detail": detail}
        self.rows.append(row)
        why = (f"Not routine: {row['label'][:1].lower()}{row['label'][1:]}: "
               + ("can't be told" if result == NOT_KNOWN else "no") + f" ({detail}).")
        return self._out(False, row, why, kind)

    def none(self, label: str, detail: str = "") -> None:
        """A condition that holds because there is nothing to check (a
        plan's checks): shown with its own label and result NO_CHECKS, never
        as "yes", so no page says it passed every check."""
        self.rows.append({"n": len(self.rows) + 1, "label": label, "result": NO_CHECKS,
                          "detail": detail})

    def done(self, why: str, kind: str) -> dict[str, Any]:
        return self._out(True, None, why, kind)


def never_routine(kind: str, why: str) -> dict[str, Any]:
    """An item that can never be routine: its list, and why."""
    failed = {"n": None, "label": "It is a kind of approval that can be routine",
              "result": "no", "detail": why}
    line = f"Not routine: {why}."
    return {"routine": False, "list": KIND_LIST.get(kind, "either-way"), "suggests": None,
            "conditions": [], "failed": failed, "checks": [], "own_checks": False,
            "why": line, "why_lines": [line]}


def _choices(it: Mapping[str, Any]) -> list[str]:
    return [str(c.get("choice")) if isinstance(c, Mapping) else str(c)
            for c in it.get("choices") or []]


def _reading_into(r: _Routine, reading: Any, rule_why: str) -> Optional[dict[str, Any]]:
    """Condition 3 from the standing rule's reading of the step (never an
    approval): None when it passed (the caller goes on), else the stop."""
    from ascender import standing_rule
    r.checks = [c.to_dict() for c in reading.checks]
    bad = reading.failed()
    if bad is None:
        return None
    n = list(reading.checks).index(bad) + 1
    r.lines = standing_rule.why_lines(reading.explain(rule_why=rule_why), markdown=False)
    return {"result": bad.result, "detail": f"check {n}, {bad.label[:1].lower()}"
            f"{bad.label[1:]}: {bad.detail or bad.result}"}


def _plan_routine(ws: Path, it: Mapping[str, Any], case: Optional[Mapping[str, Any]]
                  ) -> dict[str, Any]:
    kind, r = "plan-approval", _Routine()
    plan = (case or {}).get("plan") or {}
    if not case or plan.get("item_id") != it["item_id"] or not plan.get("sha256"):
        return r.stop("no plan of Ascender's is saved for this question", kind)
    root = store.case_dir(ws, case["case_id"]).resolve()
    p = (Path(ws) / str(plan.get("file") or "")).resolve()
    if root not in p.parents or not p.is_file():
        return r.stop("the saved plan's file can't be read", kind, result=NOT_KNOWN)
    if hashlib.sha256(p.read_bytes()).hexdigest() != plan["sha256"]:
        return r.stop("the plan changed since Ascender saved it", kind)
    r.suggests = inbox.GO
    r.yes(f"the plan saved for this finding (sha256 {plan['sha256'][:12]}...)")
    r.yes("approving a plan starts nothing; each run in it asks on its own")
    # A plan has no conditions of its own (standing_rule.check_plan asks
    # only whether the rule is on), so the page must not say it "passed
    # every check". What the rule's plan step still refuses, it refuses here.
    r.own_checks = False
    from ascender.cases import exits, stages
    try:
        # The owner's go and the rule's plan step both refuse a finding that
        # is done, paused by a change, waiting at rung 3 or past plan review.
        stages._need(case, "plan-review")
    except stages.StageError as exc:
        return r.stop(f"the finding can't take a plan go now: {exc}", kind)
    held = exits.owner_only(case, plan.get("fields") if isinstance(plan.get("fields"),
                                                                  Mapping) else None)
    if held:
        return r.stop(held, kind)
    sent = [e for e in store.LocalWorkQueue(ws).events(case["case_id"])
            if e.get("kind") in PLAN_SENT_BACK
            and e.get("source") in ledger.HUMAN_SOURCES
            and (e.get("detail") or {}).get("sha256") == plan["sha256"]]
    if sent:
        return r.stop(f"you sent this very plan back ({sent[-1].get('event_id')})", kind)
    r.none(PLAN_NO_CHECKS, "each run in it asks on its own")
    return r.done("Routine: Ascender drafted this plan, and approving it starts nothing (a "
                  "plan has no checks of its own; each run in it asks on its own).", kind)


def _stale_routine(ws: Path, it: Mapping[str, Any], case: Optional[Mapping[str, Any]],
                   rule_why: Callable[[str], str]) -> dict[str, Any]:
    from ascender.changes import pause_look
    kind, r = STALE_KIND, _Routine()
    if not case:
        return r.stop("it names no finding", kind)
    if (case.get("stale") or {}).get("item_id") != it["item_id"]:
        return r.stop("it is not the question of the finding's pause", kind)
    kr = pause_look.keep_going_reading(ws, case)
    if kr is None or kr["recommendation"] is None:
        return r.stop("Ascender has not suggested a choice yet", kind)
    if kr["changed"]:
        return r.stop(f"Ascender's suggestion no longer fits: {kr['changed']}", kind,
                      result=NOT_KNOWN if "not known" in kr["changed"] else "no")
    choice = str(kr["recommendation"]["choice"])
    if choice not in _choices(it):
        return r.stop(f"it suggests {choice}, which this question does not offer", kind)
    r.suggests = choice
    r.yes(f"it suggests {STALE_WORDS.get(choice, choice)}")
    if choice in _CLOSES:
        return r.stop(f"{STALE_WORDS[choice]} closes the finding", kind)
    r.yes()
    bad = _reading_into(r, kr["reading"], rule_why(ROUTINE_STEP[kind]))
    if bad:
        return r.stop(bad["detail"], kind, result=bad["result"])
    r.yes(f"all {len(r.checks)} pass")
    return r.done(f"Routine: Ascender suggests to {STALE_WORDS[choice]}, and every check the "
                  "standing rule makes for that passes.", kind)


def _fact_routine(ws: Path, it: Mapping[str, Any], case: Optional[Mapping[str, Any]],
                  rule_why: Callable[[str], str]) -> dict[str, Any]:
    from ascender import knowledge, standing_rule
    kind, r = "fact-approval", _Routine()
    cid = str((case or {}).get("case_id") or "")
    refs = [str(x) for x in it.get("refs") or []]
    m = _DRAFT_SHA.search(_item_words(it))
    if not cid or len(refs) != 1 or not m:
        return r.stop("it does not name one drafted fact of a finding", kind,
                      result=NOT_KNOWN)
    rel, digest = refs[0], m.group(1)
    root = (Path(ws) / knowledge.KNOWLEDGE).resolve()
    p = Path(ws) / rel
    if p.is_symlink() or not p.is_file() or root not in p.resolve().parents:
        return r.stop(f"{rel} can't be read", kind, result=NOT_KNOWN)
    data = p.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        return r.stop("the fact changed since Ascender drafted it", kind)
    drafted = [e for e in ledger.read(ledger.workspace_events(ws))
               if e.get("kind") == "fact-drafted" and e.get("source") == "agent"
               and (e.get("detail") or {}).get("fact") == rel
               and (e.get("detail") or {}).get("sha256") == digest
               and (e.get("detail") or {}).get("case_id") == cid]
    if not drafted:
        return r.stop("Ascender's draft of it for this finding is not recorded", kind)
    r.suggests = "approve"
    r.yes(f"drafted for this finding (sha256 {digest[:12]}...)")
    r.yes("approving a fact costs nothing, closes nothing and reads nothing new")
    meta, _body, _problem = knowledge.split(data.decode("utf-8", errors="replace"))
    reading = standing_rule.read_decision_fact(ws, rel=rel, meta=meta or {}, case_id=cid)
    bad = _reading_into(r, reading, rule_why(ROUTINE_STEP[kind]))
    if bad:
        return r.stop(bad["detail"], kind, result=bad["result"])
    r.yes(f"all {len(r.checks)} pass")
    return r.done("Routine: it is the decision fact Ascender drafted from this finding's "
                  "verdict, and every check the standing rule makes for that passes.", kind)


def routine(ws: Path, it: Mapping[str, Any], case: Optional[Mapping[str, Any]], *,
            rule_why: Optional[Callable[[str], str]] = None) -> dict[str, Any]:
    """Whether one open inbox item is routine, and its list (issue #148,
    "Routine approvals"). Routine only when all three ROUTINE_CONDITIONS
    hold; "not known" counts as no. Reads only, and approves nothing: with
    the standing rule off, every item still waits for the owner's own yes.

    `it`: the inbox item (inbox.items' row); `case`: its finding's case.json,
    or None. `rule_why(step)`: why the standing rule does not approve that
    step by itself (for the "Why this asks you" lines); by default asked of
    standing_rule.covers.

    {"routine": bool, "list": a key of LISTS, "suggests": the choice Ascender
    suggests | None, "conditions": the three conditions [{n, label, result,
    detail}], "failed": the condition that failed | None, "checks": the
    standing rule's conditions for the step, as read now (Condition dicts;
    [] for a plan), "own_checks": False when the step has no checks of its
    own (a plan: never say it "passed every check"), "why": one plain line,
    "why_lines": that line, then which of the rule's checks failed}."""
    kind = str(it.get("kind") or "")
    if rule_why is None:
        def rule_why(step: str) -> str:
            from ascender import standing_rule
            g = standing_rule.covers(ws, step)
            return "" if g.ok else g.why
    if kind not in ROUTINE_KINDS:
        return never_routine(kind, NEVER_ROUTINE.get(kind, NOT_AN_APPROVAL))
    if kind == "fact-approval" and not it.get("case_id"):
        return never_routine(kind, "a fact with no finding was drafted by the sweep or by "
                                   "hand; those facts wait as one card, which is never routine")
    try:
        if kind == "plan-approval":
            return _plan_routine(ws, it, case)
        if kind == STALE_KIND:
            return _stale_routine(ws, it, case, rule_why)
        return _fact_routine(ws, it, case, rule_why)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return _Routine().stop(f"it could not be read ({exc})", kind, result=NOT_KNOWN)


def _routine_all(ws: Path, placed: Sequence[tuple[dict[str, Any], Mapping[str, Any]]],
                 cases: Mapping[str, Mapping[str, Any]], problems: list[str]) -> None:
    """Give each open item (ItemRef, with its inbox row) its list and
    whether it is routine: ItemRef "list" and "routine"."""
    from ascender import standing_rule
    why: dict[str, str] = {}

    def rule_why(step: str) -> str:
        if step not in why:
            g = standing_rule.covers(ws, step)
            why[step] = "" if g.ok else g.why
        return why[step]
    for ref, it in placed:
        if ref.get("batch") == FACT_BATCH:
            ref["routine"] = never_routine(ref["kind"], "the facts with no finding wait as "
                                           "one card, which is never routine")
        else:
            ref["routine"] = routine(ws, it, cases.get(str(ref.get("case_id"))),
                                     rule_why=rule_why)
        ref["list"] = ref["routine"]["list"]
        if ref["routine"]["failed"] and ref["routine"]["failed"]["result"] == NOT_KNOWN \
                and "could not be read" in str(ref["routine"]["failed"]["detail"]):
            problems.append(f"item {ref['item_id']}: whether it is routine "
                            f"{ref['routine']['failed']['detail']}")


#: A change re-check's suggestion, in plain words (change_answers.RECHECK_SUGGESTS).
RECHECK_WORDS = {"keep-open": "leave it in progress and look again",
                 "close-again": "close it again: the change does not touch it"}


def recheck_recommendation(case: Mapping[str, Any], item_id: str
                           ) -> Optional[dict[str, Any]]:
    """Ascender's suggestion on a change re-check (`ascender case
    recheck-recommend`), saved as a choice, for this very item; None when
    there is none, or it was for another item. The shape of best_guess,
    plus "choice" and "item_id"."""
    rec = case.get("recheck_recommendation")
    if not isinstance(rec, Mapping) or rec.get("choice") not in RECHECK_WORDS \
            or rec.get("item_id") != item_id:
        return None
    text = RECHECK_WORDS[rec["choice"]]
    why = _short(rec.get("because"), 600) or None
    return {"text": text, "why": why, "date": str(rec.get("at") or "")[:10] or None,
            "said": f"Ascender recommends: {text}" + (f", because {why}" if why else "") + ".",
            "choice": rec["choice"], "item_id": item_id}


def build_map(workspace: Path, *, case_id: Optional[str] = None) -> dict[str, Any]:
    """The whole map (the shape above), read fresh from the files. With
    `case_id`, that one finding only (findings or done holds it; "other" is
    empty). Writes nothing. A case that does not exist: GuideError."""
    ws = Path(workspace)
    if case_id is not None:
        from ascender.ui import data as ui_data   # here: the page imports this module
        try:
            ui_data.check_case_id(ws, case_id)
        except ui_data.NotFound:
            raise GuideError(f"no finding {case_id}") from None
    problems: list[str] = []
    q = store.LocalWorkQueue(ws)
    cases = {c["case_id"]: c for c in q.all()}
    prios = store.goal_priorities(ws)
    rank = {c["case_id"]: i for i, c in enumerate(q.ordered(prios))}
    tick_line = _latest_tick(ws, problems)
    latest_day = str(tick_line["snapshot_id"]) if tick_line else None
    findings: dict[str, dict[str, Any]] = {}
    for cid, case in cases.items():
        findings[cid] = _finding(ws, case, q.events(cid), goals_by_pool=prios,
                                 latest_day=latest_day, problems=problems)
    try:
        rows = inbox.walk(ws)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        problems.append(f"the inbox could not be read ({exc})")
        rows = []
    other, other_answered = [], []
    placed: list[tuple[dict[str, Any], Mapping[str, Any]]] = []
    for it in rows:
        if it["state"] == "handled":
            continue
        ref = _item_ref(it)
        f = findings.get(str(ref["case_id"])) if ref["case_id"] else None
        if it["state"] == "answered":
            (f["answered"] if f else other_answered).append(ref)
            continue
        if f is None:
            ref["affects"] = AFFECTS.get(ref["kind"], DEFAULT_AFFECTS)
            if ref["kind"] == FACT_BATCH_KIND:
                refs = [str(x) for x in it.get("refs") or []]
                ref.update(batch=FACT_BATCH, fact=refs[0] if refs else None)
            other.append(ref)
            placed.append((ref, it))
            continue
        _place(f, cases[f["case_id"]], ref)
        placed.append((ref, it))
    for cid, f in findings.items():
        _finish(f, cases[cid], latest_day)
    _needs_session(ws, findings, cases, problems)
    _page_parts(ws, findings, cases, problems)
    _routine_all(ws, placed, cases, problems)
    _other_plain(read_other_notes(ws), other)
    order = {g: i for i, g in enumerate(ORDER)}
    inprog = sorted((f for f in findings.values() if f["group"] != "done"),
                    key=lambda f: (order[f["group"]], rank.get(f["case_id"], len(rank)),
                                   f["case_id"]))
    done = sorted((f for f in findings.values() if f["group"] == "done"),
                  key=lambda f: f["case_id"])
    done.sort(key=lambda f: str(f["ended"].get("at") or ""), reverse=True)
    doc: dict[str, Any] = {"schema": MAP_SCHEMA, "latest_data": latest_day,
                           "findings": inprog, "done": done, "other": other,
                           "other_answered": other_answered, "case": case_id,
                           "problems": problems}
    doc["top"] = _top(doc, tick_line, _pending_count(ws, problems))
    doc["top"]["rule_notes"] = _open_notes(ws, problems)
    doc["top"]["verdicts_wait"] = _verdicts_wait(ws, problems)
    doc["top"]["asked_nothing"] = _asked_nothing(ws, latest_day, problems)
    if case_id is not None:
        doc["findings"] = [f for f in inprog if f["case_id"] == case_id]
        doc["done"] = [f for f in done if f["case_id"] == case_id]
        doc["other"], doc["other_answered"] = [], []
    return doc


def placed_items(doc: Mapping[str, Any]) -> list[str]:
    """The ID of every item the map places as waiting on you, once per
    place it is shown: each Step's "waits" of every finding and done
    finding, then "other". A right map lists each open item once."""
    out = [w["item_id"] for f in list(doc.get("findings") or []) + list(doc.get("done") or [])
           for s in f["steps"] for w in s["waits"]]
    return out + [w["item_id"] for w in doc.get("other") or []]


#: Facts drafted with no finding (the weekly sweep's, or by hand) wait on
#: you as one card, not one question each (findings guide design, owner
#: 2026-11-25, "Facts and rules": "The weekly batch comes as one card").
#: Each keeps its own item, approved or rejected on its own; the map, the
#: page and the notices show them together. ItemRef "batch" is FACT_BATCH,
#: and "fact" the fact's path.
FACT_BATCH = "facts"
FACT_BATCH_KIND = "fact-approval"


def batch_what(n: int) -> str:
    """The batch card's words, in the top part and the other list."""
    return (f"approve {_n(n, 'drafted fact')}, as one card (the weekly sweep's, or "
            "drafted by hand)")


#: The top part names at most this many decisions or questions; the rest
#: are counted ("and N more, below"). The data keeps them all.
TOP_LIST = 5


def _list_text(rows: Sequence[Mapping[str, Any]]) -> str:
    def one(r: Mapping[str, Any]) -> str:
        if r.get("title"):
            return f'{r["what"]} for "{r["title"]}"'
        pool = r.get("pool_id")
        return r["what"] + (f" on pool {pool}" if pool and pool != ledger.CLUSTER else "")
    text = "; ".join(one(r) for r in rows[:TOP_LIST])
    if len(rows) > TOP_LIST:
        text += f"; and {len(rows) - TOP_LIST} more, below"
    return text


def _reasons(rows: Any, most: int = 2) -> str:
    """A few short reasons, joined; the rest counted ("and 2 more")."""
    rows = [str(r) for r in rows or [] if r]
    text = "; ".join(rows[:most]) or "see the finding"
    return text + (f"; and {len(rows) - most} more" if len(rows) > most else "")


def top_lines(doc: Mapping[str, Any]) -> list[str]:
    """The map's top part, as text (the tick's output and the daily view
    show it too, in later steps). The current state only: no history."""
    t = doc["top"]
    out = [f"Now (latest data: {doc.get('latest_data') or 'no tick yet'}):"]
    d, qs = t["decisions"], t["questions"]
    if d:
        out.append(f"  {_n(len(d), 'decision')} {'waits' if len(d) == 1 else 'wait'} on you: "
                   f"{_list_text(d)}.")
    else:
        out.append("  No decision waits on you.")
    if qs:
        out.append(f"  {_n(len(qs), 'question')} {'waits' if len(qs) == 1 else 'wait'} on you: "
                   f"{_list_text(qs)}.")
    ip = t["in_progress"]
    if ip["total"]:
        parts = []
        if ip["waits_on_you"]:
            parts.append(f"{ip['waits_on_you']} {'waits' if ip['waits_on_you'] == 1 else 'wait'}"
                         " on you")
        if ip["running"]:
            parts.append(f"{ip['running']} running a test"
                         + (f" (since {', '.join(ip['running_since'])})"
                            if ip["running_since"] else ""))
        if ip.get("needs_session"):
            parts.append(f"{ip['needs_session']} "
                         + ("needs" if ip["needs_session"] == 1 else "need")
                         + " a session with you (in chat)")
        if ip.get("parked"):
            parts.append(f"{ip['parked']} parked (nobody can tell a value its code needs)")
        if ip.get("stuck"):
            parts.append(f"{ip['stuck']} stuck ({_reasons(ip.get('stuck_why'))})")
        if ip.get("waiting_data"):
            parts.append(f"{ip['waiting_data']} waiting for data "
                         f"({_reasons(ip.get('waiting_until'))})")
        if ip["moving_on"]:
            parts.append(f"{ip['moving_on']} moving on by "
                         + ("itself" if ip["moving_on"] == 1 else "themselves"))
        out.append(f"  {_n(ip['total'], 'finding')} in progress: {', '.join(parts)}.")
    else:
        out.append("  No findings in progress.")
    an = t["answered"]
    if an["total"]:
        parts = []
        if an["work_items"]:
            parts.append(f"{_n(an['work_items'], 'work item')} ready")
        if an.get("work_items_finished"):
            parts.append(f"{_n(an['work_items_finished'], 'work item')} filed or shipped")
        if an["nothing_to_do"]:
            parts.append(f"{an['nothing_to_do']} nothing to do")
        if an["other"]:
            parts.append(f"{an['other']} ended another way")
        out.append(f"  {_n(an['total'], 'finding')} {'has' if an['total'] == 1 else 'have'} an "
                   f"answer: {', '.join(parts)}.")
    fl = t.get("latest_flags")
    out.append(f"  Latest flags: {fl['text']}" if fl else "  Latest flags: no tick yet.")
    if t.get("verdicts_wait"):
        out.append(f"  Verdicts wait: {t['verdicts_wait']}")
    for pid, tools in sorted((t.get("asked_nothing") or {}).items()):
        for tool, why in sorted(tools.items()):
            out.append(f"  Pool {pid}: {tool} asked nothing on {doc.get('latest_data')} ({why}), "
                       "so that day is not a quiet one for it.")
    rn = t.get("rule_notes") or 0
    if rn:
        out.append(f"  {_n(rn, 'rule note')} open: a session said a rule looks wrong; the "
                   "next sweep reads " + ("it." if rn == 1 else "them."))
    return out


def _wait_line(w: Mapping[str, Any], where: str = "", affects: str = "") -> str:
    """One item waiting on you. Its ID is named once, so a reader (and a
    test) can count it."""
    how = "answer with `ascender inbox answer`."
    if w["need"] == "go":
        ask = GO_ASK.get(w["kind"], "give your go?")
        code = f", code {w['short_code']}" if w.get("short_code") else ""
        return f"YOUR GO: {ask}{where}{affects} Item {w['item_id']}{code}: {how}"
    return f"YOUR INPUT: {w['what']}{where}.{affects}{leads_words(w.get('leads'))} " \
           f"Item {w['item_id']}: {how}"


def leads_words(s: Optional[Mapping[str, Any]]) -> str:
    """A question's leads in a few words, for the map: how many, and the one
    Ascender would do next. Empty when the question shows none."""
    if not s:
        return ""
    if not s.get("count"):
        return " Ascender has no leads list for it yet."
    n = s["count"]
    t = s.get("top")
    return (f" Ascender has {n} lead{'s' if n != 1 else ''} ({s.get('open', 0)} open)"
            + (f"; it would start with: {t['look']}." if t else "; none is open."))


def _cost_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def card_lines(card: Mapping[str, Any]) -> list[str]:
    """One go's card as text (a GoCard, from `build_map`): the same rows the
    page's Confirm shows (web/app.js, from the GoCard), so chat and the page show
    the same card (findings guide design, owner 2026-11-25: "One card per go:
    the finding, what it's worth, the plan in a few lines, the cost, and
    Ascender's recommendation"). The `ascender-guide` skill shows it before
    it asks for a go. It never names the item's ID or its short code: the
    wait line above it does, once (a reader and a test count each ID)."""
    f = card.get("finding") or {}
    out = [f"Your go: {card.get('ask') or 'give your go?'}",
           f"Finding: {f.get('title')}" + (f" (pool {f['pool_id']})" if f.get("pool_id") else ""),
           f"What was found: {card.get('found') or 'nothing recorded'}",
           f"Worth: {card.get('worth') or 'not known yet'}"]
    if card.get("plan_plain"):
        out.append("The plan, in plain words:")
        out += [f"  {x}" for x in card["plan_plain"]]
    plan = [str(x) for x in card.get("plan") or []]
    if plan or card.get("plan_file"):
        out.append("The plan:")
        out += [f"  {x}" for x in plan]
        if card.get("plan_file"):
            out.append(f"  All of it: {card['plan_file']}")
    cost = card.get("cost") or {}
    nums = [f"{cost['hours']:g} h" if _cost_number(cost.get("hours")) else "",
            f"${cost['dollars']:g}" if _cost_number(cost.get("dollars")) else ""]
    nums = [x for x in nums if x]
    out.append(f"Cost: {cost.get('text') or NOT_KNOWN}"
               + (f" (read as {', '.join(nums)})" if nums else ""))
    if card.get("limit"):
        out.append(f"Cost limit: {card['limit']}")
    if card.get("cost_history"):
        out.append(f"Past runs: {card['cost_history']}")
    out.append(f"Why it needs you: {card.get('needs_you')}")
    out += [f"  {x}" for x in card.get("why_lines") or []]
    rec = card.get("recommendation") or {}
    out.append(str(rec.get("said") or NO_RECOMMENDATION))
    return out


def id_words(f: Mapping[str, Any]) -> str:
    """"F-33, <long ID>", or the long ID alone before it has a number."""
    return f"{f['short_id']}, {f['case_id']}" if f.get("short_id") else str(f["case_id"])


def _finding_lines(f: Mapping[str, Any], *, cards: bool = False) -> list[str]:
    """One finding as text. With `cards` (the one-finding view, `ascender
    map --case ID`), each open go's card is shown under its wait line."""
    pools = ", ".join([str(f["pool_id"])] + [str(p) for p in f.get("also_pools") or []])
    out = [f"{f['title']}, on pool {pools} (finding {id_words(f)})"]
    p = f.get("plain") or {}
    if p.get("title"):
        out.append(f"  Short title: {p['title']}")
    if f.get("measured"):
        out.append(f"  Measured: {f['measured']}")
    out.append(f"  In short: {p.get('short') or plain.NO_SHORT}")
    if p.get("affects"):
        out.append(f"  What it affects: {p['affects']}")
    # The lines that lead the finding's page (issue #110): shown here too,
    # since the notes below leave them out.
    for key, label in (("why", "Why it happened"), ("todo", "What to do"),
                       ("sure", "How sure")):
        if p.get(key):
            out.append(f"  {label}: {p[key]}")
    for key, label in (("ruled_out", "Ruled out"), ("not_known", "Not known")):
        out += [f"  {label}: {x}" for x in p.get(key) or []]
    out.append(f"  What was found: {f['found']['text'] or 'nothing recorded'}")
    a = f.get("answer")
    if a and cards:
        label, head = answer_head(a)
        out.append(f"  {label}:" + (f" {head}" if head else ""))
        if a.get("text"):
            out.append(f"    {a['text']}")
        if a.get("problem"):
            out.append(f"    ({a['problem']})")
    n = f.get("notes")
    if n:
        out.append(f"  What it means (notes by Ascender, {n['date']}):")
        out += [f"    {line}".rstrip()
                for line in plain.notes_details(n["text"]).splitlines()]
        if n.get("cut"):
            out.append(f"    [cut: the notes are over {MAX_NOTES_BYTES} bytes]")
    else:
        out.append(f"  What it means: {NO_NOTES}")
    out.append(f"  Worth: {f.get('worth') or 'not known yet'}")
    if f.get("leads"):
        out.append(f"  Leads: {leads_mod.summary_words(f['leads'])}")
    out.append(f"  Now: {f['state_text']}")
    out.append("  Path to an answer:")
    if rounds_line(f):
        out.append(f"    {rounds_line(f)}")
    width = max(len(v) for v in STEP_LABELS.values()) + 2
    for s in f["steps"]:
        text = s["text"] + (f", {s['by']}" if s.get("by") else "") \
            + (RUN_UNDER_RULE if s["step"] == "run" and s.get("under_standing_rule") else "") \
            + (" (maybe)" if s["state"] == "maybe" else "")
        out.append(f"  {STEP_MARKS[s['state']]} {s['label']:<{width}}{text}")
        for w in s["waits"]:
            out.append(f"      {_wait_line(w)}")
            if (w.get("plain") or {}).get("ask"):
                out.append(f"        In plain words: {w['plain']['ask']}")
            if cards and w.get("card"):
                out += [f"        {line}".rstrip() for line in card_lines(w["card"])]
            if cards and w.get("best_guess"):
                out.append(f"        {w['best_guess']['said']}")
                out += [f"        {x}" for x in w["best_guess"].get("why_lines") or []]
    for w in f.get("answered") or []:
        out.append(f"  Item {w['item_id']} ({w['what']}): {ANSWERED_TEXT}.")
    if cards:
        undo = [b for b in f.get("buttons") or [] if b["do"] in UNDO]
        if undo:
            out.append("  You can undo (your choice, with you here):")
            out += [f"    {b['label']}: `{b['command']}`" for b in undo]
    return out


def render(doc: Mapping[str, Any]) -> list[str]:
    """The whole map as text lines: the top part, each finding with its
    path, the done findings one line each, then "Other things waiting on
    you". Each item waiting on you is named (by its ID) exactly once. The
    one-finding view (`case`) also shows each open go's card (card_lines),
    for the chat guide."""
    out = top_lines(doc)
    if doc.get("case"):
        for f in list(doc["findings"]) + list(doc["done"]):
            out += [""] + _finding_lines(f, cards=True)
            if f.get("ended"):
                e = f["ended"]
                out.append(f"  Ended: {e['text']}" + (f", {str(e['at'])[:10]}" if e.get("at")
                                                       else "") + ".")
        return out
    if doc["findings"]:
        out += ["", "In progress:"]
        for f in doc["findings"]:
            out += [""] + _finding_lines(f)
    elif not doc["done"]:
        out += ["", "No findings yet."]
    if doc["done"]:
        out += ["", "Done:"]
        for f in doc["done"]:
            e = f["ended"]
            line = f"  {f['title']} (finding {id_words(f)}): {e['text']}" \
                + (f", {str(e['at'])[:10]}" if e.get("at") else "") + "."
            if e.get("left_for_you"):
                line += f" Left for you: {e['left_for_you']}."
            out.append(line)
            out += [f"      {_wait_line(w)}" for s in f["steps"] for w in s["waits"]]
            out += [f"      Item {w['item_id']} ({w['what']}): {ANSWERED_TEXT}."
                    for w in f.get("answered") or []]
    if doc["other"] or doc.get("other_answered"):
        out += ["", "Other things waiting on you:"]
        batch = [w for w in doc["other"] if w.get("batch") == FACT_BATCH]
        for w in doc["other"]:
            if w.get("batch") == FACT_BATCH:
                if w is batch[0]:
                    out.append(f"  YOUR INPUT: {batch_what(len(batch))}. Each is approved or "
                               "rejected on its own; a draft reaches no agent until you "
                               "approve it.")
                    out += [f"      Item {b['item_id']}: the fact `{b.get('fact') or '?'}`: "
                            "answer with `ascender inbox answer`." for b in batch]
                continue
            where = ", ".join(x for x in (f"pool {w['pool_id']}" if w.get("pool_id")
                                          and w["pool_id"] != ledger.CLUSTER else None,
                                          w.get("day")) if x)
            out.append("  " + _wait_line(w, f" ({where})" if where else "",
                                         f" It affects: {w['affects']}."))
            if (w.get("plain") or {}).get("ask"):
                out.append(f"      In plain words: {w['plain']['ask']}")
            if w.get("best_guess"):
                out.append(f"      {w['best_guess']['said']}")
        for w in doc.get("other_answered") or []:
            out.append(f"  Item {w['item_id']} ({w['what']}): {ANSWERED_TEXT}.")
    for p in doc.get("problems") or []:
        out.append(f"Problem: {p}")
    return out


#: Ascender's notes on the items that wait on you and belong to no finding
#: ("In plain words (ID): ..." and "Ascender's best guess (ID): ..." lines),
#: written by `ascender move-on notes --other`.
OTHER_NOTES_FILE = "guide/other-notes.md"


def read_other_notes(workspace: Path) -> Optional[dict[str, Any]]:
    """`guide/other-notes.md`, read the way read_notes reads a finding's
    notes (a link or a file that is not regular is not read), or None."""
    import datetime as dt
    import stat
    p = Path(workspace) / OTHER_NOTES_FILE
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or os.path.islink(p.parent):
            return None
        with open(p, "rb") as fh:
            data = fh.read(MAX_NOTES_BYTES + 1)
    except OSError:
        return None
    day = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).strftime("%Y-%m-%d")
    return {"text": data[:MAX_NOTES_BYTES].decode("utf-8", errors="replace"), "date": day,
            "file": OTHER_NOTES_FILE, "cut": len(data) > MAX_NOTES_BYTES}


def _other_plain(notes: Optional[Mapping[str, Any]], other: Sequence[dict[str, Any]]) -> None:
    """The plain words and best guess the other-notes give each item there.
    Only a line naming the item counts: these items have nothing in common."""
    for w in other:
        said = plain.item_note(notes, w["item_id"])
        if said and w.get("plain"):
            w["plain"] = dict(w["plain"], ask=said)
        g = best_guess(notes, w["item_id"])
        if g.get("text") and _names_item(notes, w["item_id"]):
            w["best_guess"] = g


def _names_item(notes: Optional[Mapping[str, Any]], item_id: str) -> bool:
    for line in str((notes or {}).get("text") or "").splitlines():
        m = _GUESS.match(line)
        if m and (m.group(1) or "").strip() == item_id:
            return True
    return False


def read_notes(workspace: Path, case_id: str) -> Optional[dict[str, Any]]:
    """Ascender's notes on one finding, `cases/<id>/guide-notes.md`, or None.
    {"text", "date" (the file's day, UTC), "file", "cut"}. A symlink or a
    file that is not regular is not read, the way the case page refuses
    one (ui/data.case_file). The notes are shown as they are: nothing the
    map says comes from them."""
    import datetime as dt
    import stat
    if not _SAFE_NAME.match(str(case_id or "")):
        return None
    d = store.case_dir(workspace, case_id)
    p = d / NOTES_FILE
    try:
        if not stat.S_ISDIR(os.lstat(d).st_mode):
            return None
        st = os.lstat(p)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_NOTES_BYTES + 1)
    day = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).strftime("%Y-%m-%d")
    return {"text": data[:MAX_NOTES_BYTES].decode("utf-8", errors="replace"), "date": day,
            "file": f"{store.CASES}/{case_id}/{NOTES_FILE}", "cut": len(data) > MAX_NOTES_BYTES}


# --------------------------------------------------------------------------- #
# The cost record: guide/run-costs.jsonl (owner 2026-11-25)
# --------------------------------------------------------------------------- #

COST_SCHEMA = "run-cost/1"
RUN_COSTS = "run-costs.jsonl"
COST_KEYS = ("schema", "case_id", "kind", "inv_id", "state", "estimate", "took",
             "recorded_at", "recorded_by")

_NUM = r"(\d+(?:\.\d+)?)"
_RANGE = rf"{_NUM}(?:\s*(?:-|–|to)\s*{_NUM})?"
_HOURS = re.compile(rf"(?<![\w.$-]){_RANGE}\s*(?:h|hr|hrs|hour|hours)\b", re.I)
_MINUTES = re.compile(rf"(?<![\w.$-]){_RANGE}\s*(?:min|mins|minute|minutes)\b", re.I)
_DOLLARS = re.compile(rf"\$\s*{_RANGE}|(?<![\w.$-]){_RANGE}\s*(?:dollars?|usd)\b", re.I)
#: A rate or a product is not a total: "30 min per arm", "$2 per hour",
#: "5 min each", "$6/h", "12 x 30 min". Both parts are then "not known".
_RATE = re.compile(r"\b(?:per|each|every|apiece|times)\b"
                   r"|/\s*(?:h|hr|hrs|hour|hours|min|mins|minute|minutes|run|runs|arm|arms|"
                   r"launch|launches|day|days|gpu|gpus)\b"
                   r"|[×*]|\d\s*x\b|\bx\s*\d", re.I)
#: A scale after a figure: "$5k", "$1.2 M", "2 thousand dollars".
_SCALE = re.compile(r"\s*(?:k|m|mm|b|bn|thousand|million|billion)\b", re.I)


def run_costs_path(workspace: Path) -> Path:
    return Path(workspace) / GUIDE_DIR / RUN_COSTS


def _upper(m: "re.Match[str]") -> float:
    """A figure, or the top of a range ("2-3 h" is 3): the careful side for
    a cost limit."""
    nums = [float(x) for x in m.groups() if x is not None]
    return max(nums)


def _readable(s: str, m: "re.Match[str]") -> bool:
    """False when a figure of the match is only part of a bigger number:
    after or before a thousands comma ("$1,200", "2,000 dollars"), or
    followed by a scale ("$5k"). Read alone, it would be far too small."""
    for i in range(1, (m.re.groups or 0) + 1):
        if m.group(i) is None:
            continue
        a, b = m.span(i)
        if a >= 2 and s[a - 1] in ",." and s[a - 2].isdigit():
            return False
        if re.match(r"[,.]\d", s[b:b + 2]) or _SCALE.match(s, b):
            return False
    return True


def parse_estimate(text: Any) -> dict[str, Any]:
    """The plan's cost estimate as numbers: {"text", "hours", "dollars"}.
    Only a total the text gives once is read ("about 2 h, ~$6"; "1 h 30
    min"; a range counts as its top). Anything else is "not known", so a
    check on it asks you (build step 2's cost limit reads it this way):
    two times, two prices, GPU-hours, "none", a rate or a product ("30 min
    per arm", "$2 per hour", "12 x 30 min"), and a figure with a thousands
    comma or a scale ("$1,200", "$5k"). Never a small figure where the
    text meant a big one.

    A simulator run's estimate is not text: Ascender computes it
    (ascender/sim/cost.py, {"computed": True, "text", "hours", "dollars"}),
    and it is taken as it is, with nothing read from words."""
    if isinstance(text, Mapping) and text.get("computed") is True:
        return {"text": text.get("text") or None,
                "hours": text["hours"] if _known(text.get("hours")) else NOT_KNOWN,
                "dollars": text["dollars"] if _known(text.get("dollars")) else NOT_KNOWN}
    s = "" if text is None else str(text)
    hours: Any = NOT_KNOWN
    h = list(_HOURS.finditer(s))
    m = list(_MINUTES.finditer(s))
    d = list(_DOLLARS.finditer(s))
    rate = bool(_RATE.search(s))
    if rate or not all(_readable(s, x) for x in h + m):
        pass
    elif len(h) == 1 and not m:
        hours = _upper(h[0])
    elif not h and len(m) == 1:
        hours = _upper(m[0]) / 60.0
    elif len(h) == 1 and len(m) == 1 and 0 <= m[0].start() - h[0].end() <= 3 \
            and h[0].group(2) is None:
        hours = _upper(h[0]) + _upper(m[0]) / 60.0
    dollars: Any = _upper(d[0]) if len(d) == 1 and not rate and _readable(s, d[0]) \
        else NOT_KNOWN
    return {"text": s.strip() or None, "hours": hours, "dollars": dollars}


def _known(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _wall_hours(started_at: Optional[str], ended_at: Optional[str]) -> Any:
    if not started_at or not ended_at:
        return NOT_KNOWN
    try:
        secs = (timing.parse_moment(ended_at) - timing.parse_moment(started_at)).total_seconds()
    except (timing.TimingError, ValueError, TypeError):
        return NOT_KNOWN
    return secs / 3600.0 if secs >= 0 else NOT_KNOWN


def run_cost_line(*, case_id: str, kind: str, inv_id: str, state: str,
                  estimate_text: Any, started_at: Optional[str], ended_at: Optional[str],
                  dollars: Any = None, tokens: Any = None, recorded_by: str,
                  at: Optional[str] = None) -> dict[str, Any]:
    """One line of guide/run-costs.jsonl (the module docstring shows it).
    The wall time is from the runtime's start and end. `dollars`, `tokens`:
    only when the run reports them; otherwise "not known"."""
    for k, v in (("case_id", case_id), ("kind", kind), ("inv_id", inv_id), ("state", state),
                 ("recorded_by", recorded_by)):
        if not str(v or "").strip():
            raise GuideError(f"a run-cost line needs {k}")
    return {"schema": COST_SCHEMA, "case_id": str(case_id), "kind": str(kind),
            "inv_id": str(inv_id), "state": str(state),
            "estimate": parse_estimate(estimate_text),
            "took": {"started_at": started_at, "ended_at": ended_at,
                     "hours": _wall_hours(started_at, ended_at),
                     "dollars": dollars if _known(dollars) else NOT_KNOWN,
                     "tokens": tokens if _known(tokens) else NOT_KNOWN},
            "recorded_at": at or ledger.now_text(), "recorded_by": str(recorded_by)}


def _check_line(row: Any) -> Optional[str]:
    if not isinstance(row, Mapping) or row.get("schema") != COST_SCHEMA:
        return f"not a {COST_SCHEMA} line"
    missing = [k for k in COST_KEYS if k not in row]
    if missing:
        return "it has no " + ", ".join(missing)
    if not isinstance(row["estimate"], Mapping) or not isinstance(row["took"], Mapping):
        return "its estimate and took must be objects"
    return None


def read_run_costs(workspace: Path, problems: Optional[list[str]] = None
                   ) -> list[dict[str, Any]]:
    """Every good line of guide/run-costs.jsonl, oldest first ([] when the
    file is not there). A line that is not a run-cost line is left out, and
    said in `problems` when given. Writes nothing."""
    p = run_costs_path(workspace)
    if not p.is_file() or p.is_symlink():
        return []
    out = []
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row, why = None, "not JSON"
        else:
            why = _check_line(row)
        if why:
            if problems is not None:
                problems.append(f"{RUN_COSTS} line {n}: {why}; left out")
            continue
        out.append(dict(row))
    return out


def append_run_cost(workspace: Path, line: Mapping[str, Any]) -> bool:
    """Add one run's line to guide/run-costs.jsonl. Safe to run twice: a run
    (case_id + inv_id) already there is not added again (False, nothing
    written). The file is rewritten whole, temp then rename, as the event
    logs are, so a reader never sees half a line."""
    why = _check_line(line)
    if why:
        raise GuideError(f"not a run-cost line: {why}")
    p = run_costs_path(workspace)
    if p.is_symlink():
        # The reader skips a link, so the repeat check would see no rows,
        # and the rename would put a plain file where the link was.
        raise GuideError(f"{GUIDE_DIR}/{RUN_COSTS} is a symlink; not written")
    old_text = p.read_text(encoding="utf-8") if p.is_file() else ""
    for row in read_run_costs(workspace):
        if (row["case_id"], row["inv_id"]) == (line["case_id"], line["inv_id"]):
            return False
    body = old_text if not old_text or old_text.endswith("\n") else old_text + "\n"
    files.atomic_write_text(p, body + json.dumps(dict(line), sort_keys=True) + "\n")
    return True


def _median(xs: Sequence[float]) -> Optional[float]:
    return statistics.median(xs) if xs else None


def cost_summary(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """How many runs, the typical (median) time and cost, and how far the
    estimates were off: the median of (what it took / the estimate) - 1,
    over runs where both are known. Above 0: the estimates ran low."""
    rows = list(rows)
    hours = [r["took"]["hours"] for r in rows if _known(r["took"].get("hours"))]
    dollars = [r["took"]["dollars"] for r in rows if _known(r["took"].get("dollars"))]
    tokens = [r["took"]["tokens"] for r in rows if _known(r["took"].get("tokens"))]

    def off(part: str) -> tuple[Optional[float], int]:
        ratios = [r["took"][part] / r["estimate"][part] for r in rows
                  if _known(r["took"].get(part)) and _known(r["estimate"].get(part))
                  and r["estimate"][part] > 0]
        m = _median(ratios)
        return (m - 1.0 if m is not None else None), len(ratios)

    hours_off, n_hours_off = off("hours")
    dollars_off, n_dollars_off = off("dollars")
    kinds: dict[str, int] = {}
    for r in rows:
        kinds[str(r["kind"])] = kinds.get(str(r["kind"]), 0) + 1
    return {"runs": len(rows), "kinds": dict(sorted(kinds.items())),
            "typical_hours": _median(hours), "hours_known": len(hours),
            "typical_dollars": _median(dollars), "dollars_known": len(dollars),
            "typical_tokens": _median(tokens), "tokens_known": len(tokens),
            "hours_off": hours_off, "hours_off_runs": n_hours_off,
            "dollars_off": dollars_off, "dollars_off_runs": n_dollars_off}


def would_allow(rows: Iterable[Mapping[str, Any]], *, hours: Optional[float] = None,
                dollars: Optional[float] = None) -> dict[str, Any]:
    """What a limit WOULD have let through with no go, from each run's own
    estimate, as the standing rule's check reads it: over either part asks,
    and so does a part the estimate does not give. It sets nothing.
    `over_in_fact`: of the runs let through, how many really took more.
    `no_estimate` counts only runs that asked for want of a figure: a run
    already over on one part asks for that, whatever the other part says."""
    if hours is None and dollars is None:
        raise GuideError("give a limit: hours, dollars or both")
    rows = list(rows)
    through, no_estimate, over = 0, 0, 0
    for r in rows:
        est, took = r["estimate"], r["took"]
        missing = above = False
        for part, limit in (("hours", hours), ("dollars", dollars)):
            if limit is None:
                continue
            if not _known(est.get(part)):
                missing = True
            elif est[part] > limit:
                above = True
        if missing and not above:
            no_estimate += 1
        if missing or above:
            continue
        through += 1
        if any(limit is not None and _known(took.get(part)) and took[part] > limit
               for part, limit in (("hours", hours), ("dollars", dollars))):
            over += 1
    return {"limit": {"hours": hours, "dollars": dollars}, "runs": len(rows),
            "let_through": through, "asked": len(rows) - through,
            "no_estimate": no_estimate, "over_in_fact": over}


def duration_text(hours: Any) -> str:
    """"40 min", "1 h", "2.5 h"; "not known" for anything but a number."""
    if not _known(hours):
        return NOT_KNOWN
    mins = int(round(hours * 60))
    if mins < 60:
        return f"{mins} min"
    return f"{mins / 60:.1f}".rstrip("0").rstrip(".") + " h"


def _money(x: Any) -> str:
    return f"${x:.2f}".replace(".00", "") if _known(x) else NOT_KNOWN


def _off_text(off: Optional[float]) -> Optional[str]:
    if off is None:
        return None
    pct = int(round(abs(off) * 100))
    if pct < 5:
        return "estimates were about right"
    return f"estimates ran {pct}% {'low' if off > 0 else 'high'}"


def limit_text(hours: Optional[float], dollars: Optional[float]) -> str:
    """"1 h / $5", "1 h", "$5"."""
    parts = ([duration_text(hours)] if hours is not None else []) \
        + ([_money(dollars)] if dollars is not None else [])
    return " / ".join(parts)


def cost_history_line(rows: Iterable[Mapping[str, Any]]) -> str:
    """The go card's one line: "past 6 runs: typical 40 min; estimates ran
    20% low". Says so when no run is recorded yet."""
    s = cost_summary(rows)
    if not s["runs"]:
        return "no past simulator runs recorded yet"
    head = f"past {s['runs']} run{'s' if s['runs'] != 1 else ''}: typical " \
           f"{duration_text(s['typical_hours'])}"
    if s["typical_dollars"] is not None:
        head += f", {_money(s['typical_dollars'])}"
    off = _off_text(s["hours_off"])
    return head + "; " + (off or "no estimate to compare")


def cost_lines(workspace: Path, *, hours: Optional[float] = None,
               dollars: Optional[float] = None) -> list[str]:
    """`ascender map --costs`: the summary, and what a given limit would
    have let through. Never sets a limit."""
    problems: list[str] = []
    rows = read_run_costs(workspace, problems)
    s = cost_summary(rows)
    out = [f"Simulator runs recorded ({GUIDE_DIR}/{RUN_COSTS}): {s['runs']}"]
    if s["runs"]:
        out.append(f"  Typical time: {duration_text(s['typical_hours'])} "
                   f"({s['hours_known']} of {s['runs']} known).")
        out.append(f"  Typical cost: {_money(s['typical_dollars'])} "
                   f"({s['dollars_known']} of {s['runs']} report it).")
        off = _off_text(s["hours_off"])
        out.append(f"  Time estimates: {off or NOT_KNOWN} "
                   f"({s['hours_off_runs']} of {s['runs']} had an estimate to compare).")
        if s["dollars_off"] is not None:
            out.append(f"  Cost estimates: {_off_text(s['dollars_off'])} "
                       f"({s['dollars_off_runs']} of {s['runs']} had both).")
        out.append("  By kind: " + ", ".join(f"{k} {n}" for k, n in s["kinds"].items()) + ".")
    if (hours is not None or dollars is not None) and not s["runs"]:
        out.append(f"No run is recorded yet to try a {limit_text(hours, dollars)} limit on. "
                   "This sets no limit. Only you do, in cluster.yaml (by hand, or with "
                   "your go through `ascender cluster change`).")
    elif hours is not None or dollars is not None:
        w = would_allow(rows, hours=hours, dollars=dollars)
        line = (f"A {limit_text(hours, dollars)} limit would have skipped the go on "
                f"{w['let_through']} of {w['runs']}")
        if w["let_through"]:
            line += f" ({w['over_in_fact']} of those really ran over)"
        if w["no_estimate"]:
            line += f"; {w['no_estimate']} had no estimate, so they would ask"
        out.append(line + ".")
        out.append("This sets no limit. Only you do, in cluster.yaml (by hand, or with your go "
                   "through `ascender cluster change`).")
    else:
        if not s["runs"]:
            out.append("  No simulator run is recorded yet.")
        out.append("To see what a limit would have let through: --limit-hours H, "
                   "--limit-dollars D. Nothing here sets one.")
    out += [f"  problem: {p}" for p in problems]
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    if args.costs:
        if args.json:
            rows = read_run_costs(ws)
            doc: dict[str, Any] = {"summary": cost_summary(rows), "rows": rows,
                                   "history_line": cost_history_line(rows)}
            if args.limit_hours is not None or args.limit_dollars is not None:
                doc["would_allow"] = would_allow(rows, hours=args.limit_hours,
                                                 dollars=args.limit_dollars)
            out(json.dumps(doc, indent=1, sort_keys=True))
        else:
            for line in cost_lines(ws, hours=args.limit_hours, dollars=args.limit_dollars):
                out(line)
        return 0
    if args.limit_hours is not None or args.limit_dollars is not None:
        out("STOPPED: --limit-hours and --limit-dollars go with --costs")
        return 2
    try:
        doc = build_map(ws, case_id=args.case)
    except GuideError as exc:
        out(f"STOPPED: {exc}")
        return 1
    if args.json:
        out(json.dumps(doc["top"] if args.top else doc, indent=1, sort_keys=True))
    else:
        for line in (top_lines(doc) if args.top else render(doc)):
            out(line)
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("map", help="each finding's path: what was found, what is done, what "
                                   "is left, what waits on you (read-only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--case", default=None, metavar="ID", help="one finding")
    p.add_argument("--json", action="store_true", help="the same content as data")
    p.add_argument("--top", action="store_true",
                   help="the top part only (what the scheduled run ends with)")
    p.add_argument("--costs", action="store_true",
                   help="the simulator runs recorded so far (guide/run-costs.jsonl)")
    p.add_argument("--limit-hours", type=float, default=None, metavar="H",
                   help="with --costs: what a limit of H hours would have let through")
    p.add_argument("--limit-dollars", type=float, default=None, metavar="D",
                   help="with --costs: what a limit of D dollars would have let through")
    p.set_defaults(func=_cmd)
