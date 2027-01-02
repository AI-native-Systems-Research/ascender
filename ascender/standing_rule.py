"""The standing rule: the steps Ascender may approve itself (findings guide
design, owner 2026-11-25, "The one new piece: the standing rule").

The owner turns it on once, in an attended session, and every approval it
gives points back to that choice:

    ascender standing-rule on --who <name>     an event with the name and the date
    ascender standing-rule off --who <name>
    ascender standing-rule show [--json]       is it on, since when, by whom, the
                                               list and the cost limit (reads only)
    ascender standing-rule set on|off [--only STEP] [--without STEP]
                                               the agent's route (below): a preview
                                               and a short code; writes nothing
    ascender standing-rule set on|off ... --write --digest CODE --who NAME
          --by AGENT --quote "the owner's reply"

It is off by default. With it off, every go is exactly as it was before
the rule existed: every check below answers "no", and the callers ask the
owner as they always did.

This module holds the three things the design names, and nothing outside
it decides what qualifies:

**The list** (LIST): a plan, a draft answer, a read-only telemetry
capture, a simulator run under the cost limit, a decision fact, a sweep
rule whose replay is clean, going on with a finding a change paused
when the change named nothing it depends on and its flags are all still
there (owner, 2026-11-30), and putting the cluster changes the daily check
detects into cluster.yaml when Ascender can tell the edit (owner,
2026-12-03: "I want all detected cluster changes picked up automatically";
ascender/cluster_pickup.py), and putting redrafted early baselines in use
(owner, 2026-12-09; ascender/rules/baselines_update.py). Nothing else. Still asking, whatever the rule
says: a simulator run over the cost limit (or with no estimate, or with no
limit set), any other launch, rung 3 (and its need for someone present),
filing an issue, a rule promotion, a sweep fact, and ending a paused
finding as resolved or starting it again on new evidence.

The owner may agree to only some steps of the list (`on --only STEP`); the
on-event then names those, and the others ask as before.

**The check** (`check_*`): does this step, for this case, qualify? Each
returns a Grant. `Grant.ok` is False, with the reason in plain words, when
the rule is off, when the step is not on the list the owner turned on, or
when this case does not qualify (over the limit, no estimate, no limit, an
incomplete replay, a fact that does not restate a verdict). A step that does
not qualify goes to the owner, as today. Each check stops at once when the
rule does not cover the step, so its conditions are not worked out there.

**The reading** (`read_*`, issue #148): the conditions of a check, worked
out whether the rule is on or not, so the guide can tell which items are
routine with the rule off. A `Reading` is not a Grant and never an
approval: it has no `ok`, no `record()` and names no event, and asking it
for one of those raises. With the rule off, nothing may be approved by
anyone but the owner. A check is the rule's yes for the step, then the
step's reading.

**Why this asks you** (issue #36): each check also keeps its whole
checklist (`Grant.checks`: every condition, with yes / no / not known /
not checked), and `Grant.gate` says whether a check said no or the rule
itself did not cover the step (off, not on for it yet). A caller that
refuses stores `Grant.explain()`; `why_lines` and `why_parts` lay it out
for the inbox item, the page and the guide. With the rule off, the rule's
own answer adds nothing; a caller that also stores the step's reading
(`Reading.explain()`) shows which condition failed (issue #148).

**The record** (`Grant.record()`): every approval the rule gives has the
source `standing-rule` (beside chat, inbox and ui; ledger.SOURCES), the who
`ascender`, and names the event that turned the rule on (`rule_event`), who
turned it on and when. Each is still used once: the caller records it the
way it records the owner's go (the study's go record, the runtime's launch
approval, the fact or rule event), and `ascender approvals` lists it.

**The event.** `on` writes a `standing-rule-on` event in the workspace's
events.jsonl: who, when, and the list as it was (`detail.steps`). A step
added to LIST later is not covered by an older event: the owner turns the
rule on again to agree to it. `on` and `off` are the owner's choice, so
both are refused in an unattended session and need a person's name. The
event's source says where the owner made the choice: `chat` (the command)
or `ui` (the local page's Standing rule tab); both are ledger.LIVE_SOURCES.
Since 2026-12-14 the event also keeps the whole list as it was then
(`detail.offered`), so `show` can tell a step the owner left out from one
added to the list later ("needs turning on again").

**The agent's route** (`set`, owner 2026-12-17): during setup the owner may
ask their agent to turn the rule on (or off) for them. The bare `on` and
`off` stay the owner's own terminal form, and the guard keeps agents from
running them. `set` without --write shows what turns on, what is left out,
what always asks, the cost limit, any pool at 0 servers, and a short code
(the first 12 characters of a sha256 over all of that, the rule's newest
on or off event and the cluster). It writes nothing. `--write` runs only
with that code, the owner's name (--who), the agent's (--by) and the
owner's reply word for word (--quote), holding the code. A change to the
rule since the preview makes the code stale. The event is the same one
`on` or `off` writes, from source chat, with `detail.route` "agent" and
the agent, the quote and the code. Refused unattended, like `on` and
`off`; the scheduled sessions' folder also blocks `set` (guard.py).

**The cost limit** is the owner's, in cluster.yaml:

    guide:
      free_run_limit: {hours: 1, dollars: 5}

There is no default: no limit set means every simulator run asks. A part
that is set limits that part; a run whose plan estimate is over either set
part asks, and so does one whose estimate does not give a figure for a set
part (guide.parse_estimate reads it; "not known" asks). A limit that can't
be read (not a number, below zero, an unknown key such as `hour`) is no
limit: every run asks, and `show` says why. The rule of one simulator run
at a time is the launch step's (ascender.cases.stages), and still holds.

**The loop's limits** sit next to it (the cheap loop: ascender.cases.loop):

    guide:
      loop_limits: {steps: 8, captures: 3}

`steps` is the most cheap steps in one study, `captures` the most
read-only captures for one finding. Left out, each is its default (8 and
3). 0 steps is no loop: the study is done as before. Limits that can't be
read are no loop, and `show` says why. The loop approves nothing new: a
free read needs no go, and a capture still needs `capture` on the list.

**One run per finding.** The limit is checked against the run's estimate,
which is for the plan's test, not for each of many runs. For a simulator
run (`blis`, issue #209) Ascender computes it and writes it into the run's
preparation (ascender/sim/cost.py; launch_estimate): the plan's text is not
read for it. For a `blis` run the pool twin's check is part of the run, not
a second one. So the
rule starts at most one simulator run for a finding: the caller says how
many runs the rule already approved for it (`runs_before`), and any more
ask the owner. Otherwise one plan under the limit could start runs one
after another with no bound on their total cost (step 2 review; the
careful reading, under the owner's questions).

**Later checks** (`stood`): a fact, a rule or a go recorded under the rule
is checked again when it is used (a fact given to an agent, a draft copied
to final, a launch). `stood` says whether the event it names turned the rule
on for that step, and the rule had not been turned off between that event
and the approval.

**What a scheduled session may do** (SESSION_STEPS, `session_may`): the
steps of the moving-on run after the tick (ascender/moving_on.py). The ones
a scheduled session did before the rule stay allowed; the agent's steps
that lead to an approval on the list (a rung 1 study, a draft answer, the
verdict after it, a simulator run) only while the rule covers that
approval. It is the one table for it, beside LIST.

Like the unattended flag, none of this is a lock: the events file is a
plain file the owner's account can write. It makes every approval under the
rule deliberate and visible, never hidden.

Stdlib only at import (plus ascender.ledger and ascender.unattended), so
the runtime's unattended table and capture_prom can ask it without loading
more. YAML and the estimate reader are imported only when a check needs them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender import ledger, unattended

#: The approval source of every step the rule approves (ledger.SOURCES).
SOURCE = "standing-rule"
#: Who an approval under the rule names. Not a person: ledger.NOT_A_PERSON.
WHO = "ascender"
ON = "standing-rule-on"
OFF = "standing-rule-off"
KINDS = (ON, OFF)
DECIDED = "findings guide design, owner 2026-11-25"

PLAN = "plan"
DRAFT = "draft"
CAPTURE = "capture"
LAUNCH = "launch"
DECISION_FACT = "decision-fact"
SWEEP_RULE = "sweep-rule"
STALE_KEEP_GOING = "stale-keep-going"
CLUSTER_CHANGE = "cluster-change"
BASELINES_REFRESH = "baselines-refresh"
#: The list: the only steps Ascender may approve itself. To change what
#: needs a go, change this table (and the owner turns the rule on again).
LIST = {
    PLAN: "approving its own test plan (a plan launches nothing)",
    DRAFT: "letting the draft answer become the final answer",
    CAPTURE: "capturing read-only telemetry for a study",
    LAUNCH: "starting a simulator run under the cost limit in cluster.yaml",
    DECISION_FACT: "approving the decision fact drafted at a verdict (it only restates "
                   "the verdict)",
    SWEEP_RULE: "approving a rule drafted by the sweep, once its replay ran on every "
                "stored day with no day left unrecorded",
    STALE_KEEP_GOING: "going on with a finding a change paused, when Ascender looked and "
                      "recommends it, the change named no setting or version the finding "
                      "depends on, and every one of its flags is still seen",
    CLUSTER_CHANGE: "putting the cluster changes the daily check detects into cluster.yaml "
                    "(a new pool or router, a new active EPP, an EPP's pool, a pool with no "
                    "servers 3 days in a row retired), when Ascender can tell the edit. Never "
                    "a pool in a namespace no pool is in: that widens the daily reads (A6, "
                    "A7), so Ascender asks you first. A dated copy of the old file is kept "
                    "(owner, 2026-12-03; issue #423)",
    BASELINES_REFRESH: "putting a redrafted baseline in use while a pool's baselines are "
                       "early (learned from under 7 days, or from part of a day), keeping "
                       "every entry a person edited; a baseline with a week is left alone. "
                       "A dated copy of the old file is kept (owner, 2026-12-09)",
}
STEPS = tuple(LIST)
#: What still asks the owner, whatever the rule says (shown by `show`).
STILL_ASKS = (
    "a simulator run over the cost limit, with no cost estimate, or with no limit set",
    "any launch that is not a simulator run",
    "a rung 3 hand-off (and it needs someone present)",
    "filing an issue on GitHub",
    "a pool in a namespace no pool is in: watching it widens the daily reads (A6, A7)",
    "promoting a rule to the shared library",
    "a fact drafted by the sweep or by hand",
    "ending a finding a change paused as resolved, or starting it again on new evidence",
    "a cluster.yaml change Ascender can't tell how to make from what it saw (servers "
    "two pools claim, say), or one drafted by hand with `ascender cluster change draft`",
    "anything that changes the cluster (Ascender never does that)",
)
#: The launch capabilities that run the simulator (ascender.cases.stages
#: SIM_CAPABILITIES; a test holds them equal). Only these can be a "simulator
#: run under the cost limit". `blis`: the before/after run on a pool twin
#: (issue #209), whose cost estimate Ascender computes (computed_estimate).
SIM_CAPABILITIES = ("blis",)
LIMIT_SECTION = "guide"
LIMIT_KEY = "free_run_limit"
LIMIT_PARTS = ("hours", "dollars")
#: The cheap loop's limits, next to the cost limit (guide.loop_limits; the
#: cheap-loop plan, phase 4, owner's D2): the steps in one study, and the
#: captures for one finding. A part left out takes its default; 0 is no
#: loop (steps) or no capture in it (captures).
LOOP_KEY = "loop_limits"
LOOP_PARTS = ("steps", "captures")
LOOP_DEFAULTS = {"steps": 8, "captures": 3}
#: The pool twin's check tolerance, next to the cost limit (guide.sim_tolerance;
#: issue #209 phase 5): no default; with none set, every check waits for the
#: owner (sim_tolerance).
TOLERANCE_KEY = "sim_tolerance"
TOLERANCE_PARTS = ("level", "shape")
NOT_KNOWN = "not known"
_SLUG = re.compile(r"[^a-z0-9._-]+")


class RuleError(ValueError):
    """The rule can't be turned on or off, or read; the message says why."""


# --------------------------------------------------------------------------- #
# The grant
# --------------------------------------------------------------------------- #


#: Each step of the list, as "lets Ascender <do this> by itself" says it.
STEP_DO = {
    PLAN: "approve its own test plan",
    DRAFT: "make a draft answer the final answer",
    CAPTURE: "capture read-only telemetry for a study",
    LAUNCH: "start a simulator run under the cost limit",
    DECISION_FACT: "approve the decision fact drafted at a verdict",
    SWEEP_RULE: "approve a rule the sweep drafted",
    STALE_KEEP_GOING: "go on with a paused finding",
    CLUSTER_CHANGE: "put the cluster changes it detects into cluster.yaml",
    BASELINES_REFRESH: "put redrafted early baselines in use",
}

#: The result of one condition of a check (issue #36). "not checked": an
#: earlier condition already said no, so the check stopped there.
YES, NO, NOT_CHECKED = "yes", "no", "not checked"
RESULTS = (YES, NO, NOT_KNOWN, NOT_CHECKED)

#: Why a grant is not ok (Grant.gate). CHECK: the rule covers the step and
#: one of its conditions said no (the checklist says which). The others are
#: one short reason, with no checklist: the rule is off (OFF), it was turned
#: on before this step was on its list (NOT_YET), whether it is on can't be
#: read (UNREADABLE), the step is not on the list at all (NOT_LISTED), or
#: the step is one the rule never covers (NEVER, STILL_ASKS).
CHECK, OFF_GATE, NOT_YET, UNREADABLE, NOT_LISTED, NEVER = (
    "check", "off", "not-yet", "unreadable", "not-on-list", "never")
GATES = (CHECK, OFF_GATE, NOT_YET, UNREADABLE, NOT_LISTED, NEVER)
#: The schema of Grant.explain(): what a caller stores with a refusal.
WHY_SCHEMA = "standing-rule-why/1"


@dataclass(frozen=True)
class Condition:
    """One condition of a check: a plain label, its result (RESULTS), a
    short detail, and, for the one that said no, what that means here."""
    label: str
    result: str
    detail: str = ""
    means: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "result": self.result, "detail": self.detail,
                "means": self.means}


@dataclass(frozen=True)
class Grant:
    """The rule's answer for one step. `ok` False: ask the owner, as today
    (`why` says why in plain words). `ok` True: approved under the rule;
    store `record()` with the approval.

    `checks` is the whole checklist (issue #36): every condition of the
    step's check, in order, with its result; the ones after the first no
    are "not checked". `gate` says why a grant is not ok (GATES). `on` names
    the event that turned the rule on (or off): {event, by, at}, also on a
    refusal, where `rule_event` stays None (only an approval names it).
    `explain()` is what a caller stores with a refusal."""
    ok: bool
    step: str
    why: str
    rule_event: Optional[str] = None
    rule_by: Optional[str] = None
    rule_on_at: Optional[str] = None
    facts: Mapping[str, Any] = field(default_factory=dict)
    checks: Sequence[Condition] = ()
    gate: Optional[str] = None
    on: Mapping[str, Any] = field(default_factory=dict)

    def explain(self) -> dict[str, Any]:
        """The whole answer, as plain data to store beside a refusal (and
        shown by why_lines): the step, its LIST text, the rule's on-event,
        why, and the checklist."""
        return {"schema": WHY_SCHEMA, "ok": self.ok, "step": self.step,
                "list": LIST.get(self.step), "gate": self.gate, "why": self.why,
                "rule": dict(self.on) or None,
                "checks": [c.to_dict() for c in self.checks]}

    def record(self) -> dict[str, Any]:
        """What an approval under the rule stores. Refused for a grant that
        is not ok: such a step asks the owner."""
        if not self.ok or not self.rule_event:
            raise RuleError(f"the standing rule does not approve this {self.step}: "
                            f"{self.why}")
        return {"source": SOURCE, "who": WHO, "step": self.step, "why": self.why,
                "rule_event": self.rule_event, "rule_by": self.rule_by,
                "rule_on_at": self.rule_on_at, "facts": dict(self.facts)}

    def text(self) -> str:
        """One line a person reads."""
        if not self.ok:
            return f"asks you: {self.why}"
        day = str(self.rule_on_at or "")[:10]
        return (f"by Ascender, under the standing rule {self.rule_by} turned on on {day} "
                f"(event {self.rule_event}): {self.why}")


def _no(step: str, why: str, *, gate: str = CHECK, on: Optional[Mapping[str, Any]] = None,
        **facts: Any) -> Grant:
    return Grant(False, step, why, facts=dict(facts), gate=gate, on=dict(on or {}))


#: The schema of Reading.explain() (issue #148).
READING_SCHEMA = "standing-rule-reading/1"
#: What a Reading does not have, because it is not an approval.
_NOT_A_GRANT = ("ok", "record", "rule_event", "rule_by", "rule_on_at", "gate", "on", "text")


@dataclass(frozen=True)
class Reading:
    """What one step's conditions say, worked out whether the rule is on or
    not (issue #148: "know what is routine, with the rule off").

    It is never an approval. It is not a Grant: it has no `ok`, no
    `record()` and names no event, so it can't be stored as an approval or
    used where a Grant is expected (asking it for one of those raises
    AttributeError). With the rule off, nothing may be approved by anyone
    but the owner; a Reading only says which condition would fail.

    `passed`: every condition said yes. `checks`: every condition, in
    order, as a check keeps them (the ones after the first no are "not
    checked"). `facts`: what the check would keep with an approval."""
    step: str
    passed: bool
    why: str
    checks: Sequence[Condition] = ()
    facts: Mapping[str, Any] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        if name in _NOT_A_GRANT:
            raise AttributeError(f"a Reading of {self.step!r} is not an approval: it has no "
                                 f"{name}; only a Grant from a check can approve")
        raise AttributeError(name)

    def failed(self) -> Optional[Condition]:
        """The first condition that said no or can't be told, or None."""
        return next((c for c in self.checks if c.result in (NO, NOT_KNOWN)), None)

    def explain(self, rule_why: str = "") -> dict[str, Any]:
        """As plain data, to store or show (why_parts lays it out).
        `rule_why`: why the rule itself does not approve the step (it is
        off, or not on for this step), as covers() says it."""
        return {"schema": READING_SCHEMA, "step": self.step, "list": LIST.get(self.step),
                "passed": self.passed, "why": self.why, "rule_why": rule_why,
                "checks": [c.to_dict() for c in self.checks]}


def _grant_of(g: Grant, r: Reading) -> Grant:
    """The check's answer once the rule covers the step (`g` is covers()'s
    yes): the reading's refusal, or the approval with its checklist. The
    same Grant the checks gave before readings existed."""
    if not isinstance(g, Grant) or not g.ok or not isinstance(r, Reading) or r.step != g.step:
        raise RuleError(f"{getattr(r, 'step', r)!r}: a reading becomes an answer only under "
                        "the rule's own yes for the same step")
    if not r.passed:
        return Grant(False, g.step, r.why, facts=dict(r.facts), checks=tuple(r.checks),
                     gate=CHECK, on=g.on)
    return replace(_with(g, r.why, **r.facts), checks=tuple(r.checks))


class _Checklist:
    """The conditions of one step, asked in order. `yes` passes the next
    one; `stop` fails it (no, or not known), marks the rest "not checked"
    and gives the reading; `passed` gives the reading once every condition
    passed. It stops at the first no. A check turns the reading into a
    Grant (_grant_of) only when the rule covers the step."""

    def __init__(self, step: str, labels: Sequence[str]):
        self.step, self.labels, self.done = step, list(labels), []

    def _next(self) -> str:
        if len(self.done) >= len(self.labels):
            raise RuntimeError(f"{self.step}: more conditions than labels")
        return self.labels[len(self.done)]

    def yes(self, detail: str = "") -> None:
        self.done.append(Condition(self._next(), YES, detail))

    def _rest(self) -> list[Condition]:
        return [Condition(x, NOT_CHECKED) for x in self.labels[len(self.done):]]

    def stop(self, why: str, *, result: str = NO, detail: Optional[str] = None,
             means: str = "", **facts: Any) -> Reading:
        self.done.append(Condition(self._next(), result, why if detail is None else detail,
                                   means))
        return Reading(self.step, False, why, checks=tuple(self.done + self._rest()),
                       facts=dict(facts))

    def passed(self, why: str, **facts: Any) -> Reading:
        if len(self.done) != len(self.labels):
            raise RuntimeError(f"{self.step}: a condition was not checked")
        return Reading(self.step, True, why, checks=tuple(self.done), facts=dict(facts))


def never(step: str, what: str) -> Grant:
    """A step the rule never covers (STILL_ASKS): one line, no checklist.
    `step` names it for the record (rung3, file, close-resolved...)."""
    return Grant(False, step, f"the standing rule never covers {what}; it always asks you",
                 gate=NEVER)


#: The kinds of step the rule never covers, as never() says them.
NEVER_WHAT = {
    "rung3": "a rung 3 hand-off to your test cluster",
    "file": "filing an issue on GitHub",
    "close-resolved": "ending a paused finding as resolved",
    "re-baseline": "starting a paused finding again on new evidence",
    "new-finding": "ending a paused finding and opening a new one",
}

#: The heading of the block every card shows (issue #36).
WHY_HEAD = "Why this asks you."


def _rows(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]],
                                                      Optional[tuple[int, str, str]]]:
    """The rows of a checklist as the block shows them, and the first one
    that failed: (n, result, what it means here), or None."""
    out, failed = [], None
    for i, r in enumerate(rows, 1):
        res = str(r.get("result") or "")
        detail = " ".join(str(r.get("detail") or "").split())
        out.append({"n": i, "label": str(r.get("label") or ""), "result": res,
                    "detail": detail if res != YES else ""})
        if failed is None and res in (NO, NOT_KNOWN):
            failed = (i, res, " ".join(str(r.get("means") or "").split()))
    return out, failed


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def why_parts(doc: Any) -> Optional[dict[str, Any]]:
    """A stored Grant.explain() as the parts of the "Why this asks you"
    block: {"head", "rows": [{"n", "label", "result", "detail"}], "tail"}.
    The inbox item, the page and the guide each lay them out. None when
    there is nothing to show: an approval, or not a stored explanation (an
    old item's one-line reason is shown as it is by its caller), or the rule
    is off: with it off, the rule's own answer adds nothing to the card (the
    reason is still stored). With no checklist (not on for this step yet,
    never covers it, can't be read, or a reason outside the checks), only
    "head" is set.

    A stored Reading.explain() (issue #148: the rule is off, or does not
    cover the step, and its conditions were worked out all the same) shows
    which condition failed. One whose conditions all pass shows nothing:
    the rule itself is then the only reason, as before."""
    if isinstance(doc, Mapping) and doc.get("schema") == READING_SCHEMA:
        return _reading_parts(doc)
    if not isinstance(doc, Mapping) or doc.get("schema") != WHY_SCHEMA or doc.get("ok") \
            or doc.get("gate") == OFF_GATE:
        return None
    why = " ".join(str(doc.get("why") or "").split())
    rows = [r for r in doc.get("checks") or [] if isinstance(r, Mapping)]
    if doc.get("gate") != CHECK or not rows:
        return {"head": (_cap(why) + ".") if why else "It asks you.", "rows": [], "tail": ""}
    step = str(doc.get("step") or "")
    rule = doc.get("rule") or {}
    who = (f"turned on by {rule.get('by')} on {str(rule.get('at') or '')[:10]}"
           if rule.get("by") else "turned on")
    head = (f"Your standing rule lets Ascender {STEP_DO.get(step, 'do this step')} by itself "
            f"(step `{step}`, {who}) only when all of these hold:")
    out, failed = _rows(rows)
    tail = ""
    if failed:
        n, res, means = failed
        tail = (f"Check {n} failed, so it asks you." if res == NO else
                f"Check {n} can't be told, so it asks you.")
        if means:
            tail += f" {_cap(means)}."
    return {"head": head, "rows": out, "tail": tail}


def _reading_parts(doc: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """why_parts for a stored Reading.explain(): the rule's own reason
    first, then the conditions, and which one failed. None when every
    condition passed (nothing failed to show)."""
    rows = [r for r in doc.get("checks") or [] if isinstance(r, Mapping)]
    out, failed = _rows(rows)
    if doc.get("passed") or failed is None:
        return None
    step = str(doc.get("step") or "")
    do = STEP_DO.get(step, "do this step")
    rule_why = " ".join(str(doc.get("rule_why") or "").split()).rstrip(".")
    n, res, means = failed
    told = "failed" if res == NO else "can't be told"
    if rule_why:
        # The rule does not cover the step (off, say): say what it would do.
        head = (f"{_cap(rule_why)}. Even with the rule on for this step, Ascender would "
                f"{do} by itself (step `{step}`) only when all of these hold:")
        tail = f"Check {n} {told}, so it would ask you even with the rule on."
    else:
        # The rule covers the step: say it as the rule's own refusal does.
        head = (f"Your standing rule lets Ascender {do} by itself (step `{step}`) only when "
                "all of these hold:")
        tail = f"Check {n} {told}, so it asks you."
    if means:
        tail += f" {_cap(means)}."
    return {"head": head, "rows": out, "tail": tail}


def why_lines(doc: Any, *, markdown: bool = True) -> list[str]:
    """The "Why this asks you" block as lines: markdown for an inbox item,
    plain text for chat and the guide. [] when there is nothing to show."""
    parts = why_parts(doc)
    if parts is None:
        return []
    b = (lambda t: f"**{t}**") if markdown else (lambda t: t)
    first = f"{b(WHY_HEAD)} {parts['head']}"
    if not parts["rows"]:
        return [first]
    out = [first, ""] if markdown else [first]
    for r in parts["rows"]:
        line = f"{r['n']}. {r['label']}: {b(r['result'])}"
        if r["detail"]:
            line += f": {r['detail']}"
        out.append(line)
    if parts["tail"]:
        out += ["", parts["tail"]] if markdown else [parts["tail"]]
    return out


# --------------------------------------------------------------------------- #
# The event, and the rule's state
# --------------------------------------------------------------------------- #


def _events(ws: Path) -> list[dict[str, Any]]:
    try:
        rows = ledger.read(ledger.workspace_events(ws))
    except (OSError, ValueError) as exc:
        raise RuleError(f"the workspace's events.jsonl can't be read: {exc}") from None
    return [e for e in rows if isinstance(e, dict) and e.get("kind") in KINDS]


def _person(who: Any) -> Optional[str]:
    """The name, or None when it is not a person's: empty, Ascender's own
    names (ledger.NOT_A_PERSON, "standing-rule"), a placeholder such as
    `<owner-name>`, or text with a line break."""
    raw = str(who or "")
    w = raw.strip()
    if not w or w.lower() in ledger.NOT_A_PERSON or w.lower() == SOURCE \
            or w.startswith("<") or "\n" in raw or "\r" in raw:
        return None
    return w


def _good_on(ev: Mapping[str, Any]) -> bool:
    """An on-event the owner made: from chat (attended), naming a person,
    with the list it agreed to."""
    steps = (ev.get("detail") or {}).get("steps")
    return (ev.get("kind") == ON and ev.get("source") in ledger.LIVE_SOURCES
            and _person(ev.get("who")) is not None and isinstance(steps, list)
            and bool(steps) and all(isinstance(s, str) for s in steps)
            and bool(ev.get("event_id")) and _moment(ev.get("at")) is not None)


def state(ws: Path) -> dict[str, Any]:
    """Whether the rule is on: {"on", "event" (the on-event, or None),
    "last" (the newest on or off event), "steps" (what the on-event agreed
    to, and LIST still holds), "why"}. Reads only."""
    evs = _events(Path(ws))
    last = evs[-1] if evs else None
    if last is None:
        return {"on": False, "event": None, "last": None, "steps": [],
                "why": "the standing rule is off (it was never turned on)"}
    if last.get("kind") == OFF:
        return {"on": False, "event": None, "last": last, "steps": [],
                "why": f"the standing rule is off ({last.get('who')} turned it off on "
                       f"{str(last.get('at'))[:10]})"}
    if not _good_on(last):
        return {"on": False, "event": None, "last": last, "steps": [],
                "why": f"the standing rule is off: its newest event "
                       f"({last.get('event_id')}) is not one the owner made in an "
                       "attended session with a name and the list"}
    steps = [s for s in last["detail"]["steps"] if s in LIST]
    return {"on": True, "event": last, "last": last, "steps": steps,
            "why": f"the standing rule is on ({last['who']} turned it on on "
                   f"{str(last['at'])[:10]}, event {last['event_id']})"}


def _cluster_id(ws: Path) -> str:
    doc = _cluster_doc(ws)
    cid = doc.get("cluster_id") if isinstance(doc, Mapping) else None
    if not (isinstance(cid, str) and cid.strip()):
        raise RuleError(f"{Path(ws) / 'cluster.yaml'} names no cluster_id: is this an "
                        "Ascender workspace?")
    return cid.strip()


def _source(source: str) -> str:
    """Where the owner made the choice: the command (chat) or the page (ui)."""
    if source not in ledger.LIVE_SOURCES:
        raise RuleError(f"the standing rule is turned on or off by the owner, in chat or on "
                        f"the page ({', '.join(ledger.LIVE_SOURCES)}), not from {source!r}")
    return source


def turn_on(ws: Path, *, who: str, environ: Optional[Mapping[str, str]] = None,
            at: Optional[str] = None, only: Optional[Sequence[str]] = None,
            source: str = "chat", via: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The owner turns the rule on: one event with their name, the date and
    the list. Refused in an unattended session. Already on with the same
    list: nothing is written ({"state": "already"}). With `only`, the rule
    covers just those steps of the list; the others ask as before. `source`
    is where the owner chose: "chat" (the command) or "ui" (the page).
    `via`: the agent's route (set_with_yes), kept in the event's detail."""
    unattended.refuse_if_set("turning the standing rule on", environ)
    source = _source(source)
    via = _via(via)
    name = _person(who)
    if name is None:
        raise RuleError("say who turns the standing rule on (--who <your name>); "
                        f"{str(who or '').strip() or 'nobody'!r} is not a person")
    steps = list(STEPS)
    if only:
        bad = [x for x in only if x not in LIST]
        if bad:
            raise RuleError(f"not on the standing rule's list: {', '.join(bad)} (the list: "
                            f"{', '.join(STEPS)})")
        steps = [x for x in STEPS if x in set(only)]
    ws = Path(ws)
    now = state(ws)
    if now["on"] and list(now["event"]["detail"]["steps"]) == steps:
        return {"state": "already", "event": now["event"]}
    at = at or ledger.now_text()
    ev = ledger.make("standing-rule-on", who=name, source=source, cluster_id=_cluster_id(ws),
                     pool_id=ledger.CLUSTER, at=at,
                     detail={"steps": steps, "list": {k: LIST[k] for k in steps},
                             "offered": list(STEPS),
                             "still_asks": list(STILL_ASKS), "day": at[:10],
                             "was": (now["last"] or {}).get("event_id"),
                             "decided": DECIDED, **via})
    _append_once(ws, ev, "on")
    return {"state": "on", "event": ev}


def turn_off(ws: Path, *, who: str, environ: Optional[Mapping[str, str]] = None,
             at: Optional[str] = None, source: str = "chat",
             via: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The owner turns the rule off: from then on every step asks, as before
    the rule. Refused unattended too: it is the owner's choice, recorded with
    their name, and nobody is there to name. Approvals already given stay
    recorded (the map shows them; the owner can undo each one). `via`: the
    agent's route (set_with_yes), kept in the event's detail."""
    unattended.refuse_if_set("turning the standing rule off", environ)
    source = _source(source)
    via = _via(via)
    name = _person(who)
    if name is None:
        raise RuleError("say who turns the standing rule off (--who <your name>); "
                        f"{str(who or '').strip() or 'nobody'!r} is not a person")
    ws = Path(ws)
    now = state(ws)
    if not now["on"] and (now["last"] is None or now["last"].get("kind") == OFF):
        return {"state": "already", "event": now["last"]}
    at = at or ledger.now_text()
    ev = ledger.make("standing-rule-off", who=name, source=source, cluster_id=_cluster_id(ws),
                     pool_id=ledger.CLUSTER, at=at,
                     detail={"day": at[:10], "was": (now["last"] or {}).get("event_id"),
                             "decided": DECIDED, **via})
    _append_once(ws, ev, "off")
    return {"state": "off", "event": ev}


def _append_once(ws: Path, ev: Mapping[str, Any], what: str) -> None:
    """Write the on or off event, or say it was not written. Each event names
    the one before it ("was"), so turning the rule on, off and on again in
    the same second still gives each event its own ID; ledger.append drops
    an event whose ID is already there, and the rule would then not be what
    the command said."""
    if not ledger.append(ledger.workspace_events(ws), [ev]):
        raise RuleError(f"the standing rule was not turned {what}: an event with the same ID "
                        f"({ev['event_id']}) is already recorded; try again")


# --------------------------------------------------------------------------- #
# The agent's route: `set`, on the owner's reply with its short code
# --------------------------------------------------------------------------- #


#: The route an event names when the agent turned the rule on or off for the
#: owner (`set --write`), and what that event's detail keeps of it.
AGENT_ROUTE = "agent"
VIA_KEYS = ("route", "by", "quote", "short_code", "sha256")
CODE_LEN = 12
ACTIONS = ("on", "off")
#: The cost-limit line of the preview when no limit is set.
NO_LIMIT_LINE = "with no cost limit, every simulator run still asks you"


def _via(via: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The agent's route for the event's detail, checked: {} for the owner's
    own command or the page."""
    if not via:
        return {}
    extra = sorted(set(via) - set(VIA_KEYS))
    if extra or via.get("route") != AGENT_ROUTE or not all(via.get(k) for k in VIA_KEYS):
        raise RuleError("the agent's route needs route, by, quote, short_code and sha256, "
                        "and nothing else")
    return {k: via[k] for k in VIA_KEYS}


def _set_steps(action: str, only: Optional[Sequence[str]],
               without: Optional[Sequence[str]]) -> list[str]:
    """The steps `set on` turns on: all of the list, only some, or all but
    some. `set off` takes neither."""
    if action not in ACTIONS:
        raise RuleError(f"say on or off, not {action!r}")
    only, without = list(only or []), list(without or [])
    if action == "off":
        if only or without:
            raise RuleError("--only and --without are for turning it on; off turns every step "
                            "off")
        return []
    if only and without:
        raise RuleError("give --only or --without, not both")
    bad = [x for x in only + without if x not in LIST]
    if bad:
        raise RuleError(f"not on the standing rule's list: {', '.join(bad)} (the list: "
                        f"{', '.join(STEPS)})")
    if only:
        return [x for x in STEPS if x in set(only)]
    steps = [x for x in STEPS if x not in set(without)]
    if not steps:
        raise RuleError("--without leaves no step to turn on; to keep every step asking, "
                        "leave the rule off")
    return steps


def _pools_at_zero(ws: Path) -> list[str]:
    """The pools cluster.yaml expects to have no servers (expected_servers 0)."""
    doc = _cluster_doc(ws)
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    out = []
    for p in pools if isinstance(pools, list) else []:
        n = p.get("expected_servers") if isinstance(p, Mapping) else None
        if _number(n) and n == 0:
            out.append(str(p.get("id")))
    return out


def plan_set(ws: Path, action: str, *, only: Optional[Sequence[str]] = None,
             without: Optional[Sequence[str]] = None,
             environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """What `set on|off` would do, and its short code. Reads only. Refused
    unattended, and with no cluster.yaml yet (the rule is turned on after
    it). Already like that: {"state": "already"}, with no code. Else
    {"state": "preview", "lines", "code", "sha256", ...}. The code is over
    the action, the steps and their words, what always asks, the rule's
    newest on or off event, the cluster, the cost-limit line and the pools
    at 0 (when cluster-change is covered), so a change to any of them makes
    an older code stale."""
    unattended.refuse_if_set(f"turning the standing rule {action}", environ)
    steps = _set_steps(action, only, without)
    ws = Path(ws)
    if not (ws / "cluster.yaml").is_file():
        raise RuleError(f"{ws} has no cluster.yaml yet: the standing rule is turned on or off "
                        "once cluster.yaml is written")
    cid = _cluster_id(ws)
    now = state(ws)
    last = now["last"] or {}
    if action == "on" and now["on"] and list(now["event"]["detail"]["steps"]) == steps:
        return {"state": "already", "action": action, "event": now["event"]}
    if action == "off" and not now["on"] and (not last or last.get("kind") == OFF):
        return {"state": "already", "action": action, "event": now["last"]}
    cost, zero = "", []
    if action == "on":
        if LAUNCH in steps:
            lim = cost_limit(ws)
            cost = (f"a simulator run under your cost limit ({limit_text(lim)}) starts with "
                    "no go; a bigger one asks you") if lim.get("set") else (
                NO_LIMIT_LINE + (f" ({lim['problem']})" if lim.get("problem") else ""))
        if CLUSTER_CHANGE in steps:
            zero = _pools_at_zero(ws)
    payload = {"action": action, "steps": steps, "list": {k: LIST[k] for k in steps},
               "still_asks": list(STILL_ASKS), "version": str(last.get("event_id") or ""),
               "cluster_id": cid, "cost": cost, "pools_at_zero": zero}
    sha = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    code = sha[:CODE_LEN]
    left = [k for k in STEPS if k not in steps]
    lines = [f"Now: {now['why']}."]
    if action == "on":
        lines.append("Turning it on lets Ascender approve by itself:")
        lines += [f"  - {k}: {LIST[k]}" for k in steps]
        if left:
            lines.append("Left out (these still ask you):")
            lines += [f"  - {k}: {LIST[k]}" for k in left]
        lines.append("Always asks you, whatever the rule says:")
        lines += [f"  - {x}" for x in STILL_ASKS]
        if cost:
            lines.append(f"Cost limit: {cost}.")
        if zero:
            lines.append(f"Pools at 0 servers in cluster.yaml: {', '.join(zero)}. With "
                         "cluster-change on, a pool with no server 3 days in a row is taken "
                         "out of cluster.yaml. If a pool is often scaled to 0, add "
                         "--without cluster-change.")
    else:
        lines.append("Turning it off makes every step ask you again, as before the rule. "
                     "Approvals it already gave stay recorded.")
    lines.append("You can change it any time: `ascender standing-rule show`, `on --who` or "
                 "`off --who` in your own terminal, or the Standing rule tab of `ascender ui`.")
    lines.append(f"short code: {code}")
    return {"state": "preview", "action": action, "steps": steps, "left": left,
            "still_asks": list(STILL_ASKS), "cost_line": cost, "pools_at_zero": zero,
            "version": payload["version"], "cluster_id": cid, "sha256": sha, "code": code,
            "lines": lines}


def set_with_yes(ws: Path, action: str, *, digest: str, who: str, by: str, quote: str,
                 only: Optional[Sequence[str]] = None,
                 without: Optional[Sequence[str]] = None,
                 environ: Optional[Mapping[str, str]] = None,
                 at: Optional[str] = None) -> dict[str, Any]:
    """The agent turns the rule on or off for the owner, on the owner's own
    reply: `digest` is the preview's code (12+ characters of its sha256,
    worked out again now, so a rule changed since makes it stale), `who` the
    owner, `by` the agent, `quote` the owner's reply word for word, holding
    the code. Every check runs before the write. Refused unattended. The
    event is turn_on's or turn_off's, from source chat, with the route."""
    from ascender import cluster_change
    what = f"turning the standing rule {action} through the agent"
    unattended.refuse_if_set(what, environ)
    try:
        name = cluster_change._person(who, what)
    except cluster_change.ClusterChangeError as exc:
        raise RuleError(str(exc)) from None
    # `by` names the agent, not a person: "agent" is fine, a placeholder or
    # an empty name is not.
    agent = str(by or "").strip()
    if not agent or agent.startswith("<") or "\n" in agent:
        raise RuleError(f"{what}: say which agent sends it (--by, the agent's name)")
    plan = plan_set(ws, action, only=only, without=without, environ=environ)
    if plan["state"] == "already":
        return {"state": "already", "event": plan["event"]}
    want = str(digest or "").strip().lower()
    if len(want) < CODE_LEN or not plan["sha256"].startswith(want):
        raise RuleError(f"the code {want or 'none'} does not fit: the rule, cluster.yaml or "
                        f"the steps changed since the preview (its code is now {plan['code']}); "
                        "show the owner the preview again")
    if plan["code"] not in str(quote or ""):
        raise RuleError(f"the owner's words do not hold the short code ({plan['code']}); a "
                        "yes names it")
    via = {"route": AGENT_ROUTE, "by": agent, "quote": str(quote),
           "short_code": plan["code"], "sha256": plan["sha256"]}
    if action == "on":
        steps = plan["steps"]
        return turn_on(ws, who=name, environ=environ, at=at,
                       only=None if steps == list(STEPS) else steps, via=via)
    return turn_off(ws, who=name, environ=environ, at=at, via=via)


def covers(ws: Path, step: str) -> Grant:
    """The rule is on, and its on-event agreed to this step. The checks
    below add what each case must meet; the runtime's launch check asks only
    this (the cost limit was checked when the launch was approved)."""
    if step not in LIST:
        return _no(step, f"{step!r} is not on the standing rule's list", gate=NOT_LISTED)
    try:
        s = state(ws)
    except RuleError as exc:
        return _no(step, f"whether the standing rule is on can't be told ({exc}), so this "
                         "asks you", gate=UNREADABLE)
    if not s["on"]:
        last = s["last"] or {}
        return _no(step, s["why"], gate=OFF_GATE,
                   on=_on_of(last, off=True) if last else None)
    ev = s["event"]
    if step not in s["steps"]:
        return _no(step, f"the standing rule was turned on (event {ev['event_id']}) before "
                         f"{LIST[step]} was on its list; turn it on again to agree to it",
                   gate=NOT_YET, on=_on_of(ev))
    return Grant(True, step, LIST[step], rule_event=ev["event_id"], rule_by=ev["who"],
                 rule_on_at=ev["at"], on=_on_of(ev))


def _on_of(ev: Mapping[str, Any], *, off: bool = False) -> dict[str, Any]:
    """The rule's event, as a refusal stores it: {event, by, at, kind}."""
    return {"event": ev.get("event_id"), "by": ev.get("who"), "at": ev.get("at"),
            "kind": ev.get("kind") if off else ON}


def _with(g: Grant, why: str, **facts: Any) -> Grant:
    return replace(g, why=why, facts=dict(g.facts, **facts))


# --------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------- #


def check_stale_keep_going(ws: Path, *, recommended: Optional[str],
                           hits: Sequence[Mapping[str, Any]],
                           seen: Sequence[Optional[bool]], day: Optional[str],
                           turned_off: Sequence[Optional[Mapping[str, Any]]] = ()) -> Grant:
    """Going on with a finding a change paused (ascender.cases.staleness).
    Approved under the rule only when all of these hold: Ascender looked
    and recommends keep-going; every change that touched it did so only by
    the part of the cluster it is in (`by` "component": none changed a
    flag, setting, version or component the finding's conditions name, and
    each could be read); and on the newest day each of its flags is still
    seen (none gone, at least one seen, none not known). Anything else asks
    the owner, as before. Ending it as resolved, or starting it again on
    new evidence, always asks.

    `turned_off`, beside `seen`: for a flag not seen because its rule is
    turned off for its pool in rules/fitted.yaml, {pool, rule, since}
    (ascender.changes.stale.symptoms). It changes only the reason, never
    whether the check passes: such a flag still counts as not seen. Whether
    it should count at all is the owner's call (issue #36), not decided.

    It stops at once when the rule does not cover the step; the conditions
    alone are read_stale_keep_going's."""
    g = covers(ws, STALE_KEEP_GOING)
    if not g.ok:
        return g
    return _grant_of(g, read_stale_keep_going(recommended=recommended, hits=hits, seen=seen,
                                              day=day, turned_off=turned_off))


def read_stale_keep_going(*, recommended: Optional[str], hits: Sequence[Mapping[str, Any]],
                          seen: Sequence[Optional[bool]], day: Optional[str],
                          turned_off: Sequence[Optional[Mapping[str, Any]]] = ()) -> Reading:
    """The conditions of check_stale_keep_going, worked out whether the rule
    is on or not (issue #148). A Reading, never an approval."""
    c = _Checklist(STALE_KEEP_GOING, STALE_CONDITIONS)
    if recommended != "keep-going":
        return c.stop(f"Ascender recommends {recommended or 'nothing yet'}, not keep-going",
                      detail=f"it recommends {recommended or 'nothing yet'}",
                      means="going on is only Ascender's to do when it recommends it; any "
                            "other choice is yours")
    c.yes()
    if not hits:
        return c.stop("the pause names no change", means="Ascender can't tell what touched "
                      "it, so it can't tell the change left it alone")
    named = [h for h in hits if h.get("by") != "component"]
    if named:
        h = named[0]
        return c.stop(f"a change touched it by more than its part of the cluster "
                      f"({h.get('title') or h.get('fingerprint')}: {h.get('why')})",
                      detail=f"{h.get('title') or h.get('fingerprint')}: {h.get('why')}",
                      means="that change may touch what the finding depends on, so its "
                            "evidence may be stale")
    c.yes(f"{len(hits)} change{'s' if len(hits) != 1 else ''}, each by its part of the "
          "cluster only")
    n = len(seen)
    if not seen:
        return c.stop("the finding has no flags to look for", means="with no warning sign to "
                      "look for, Ascender can't tell whether the problem is still there")
    gone = [i for i, x in enumerate(seen) if x is False]
    if gone:
        off = [turned_off[i] for i in gone if i < len(turned_off) and turned_off[i]]
        why = f"some of its flags are not seen on {day}: the change may have fixed it"
        means = "the change may have fixed it"
        if off and len(off) == len(gone):
            why = (f"some of its flags are not seen on {day} because their rule is turned "
                   "off for their pool, not because the change fixed it")
            means = (f"here, those signs are missing because their rule was turned off for "
                     f"{_pools_words(off)}{_since_words(off)}, not because anything was fixed")
        elif off:
            means = (f"{len(off)} of the {len(gone)} missing signs are missing because their "
                     f"rule was turned off for {_pools_words(off)}{_since_words(off)}, not "
                     "because anything was fixed; for the rest, the change may have fixed it")
        return c.stop(why, detail=f"{_part(len(gone), n)} not showing", means=means)
    if any(x is None for x in seen):
        k = sum(1 for x in seen if x is None)
        return c.stop(f"whether some of its flags are still there on {day} is not known",
                      result=NOT_KNOWN, detail=f"for {_part(k, n)}, it can't be told",
                      means="Ascender can't tell whether the problem is still there")
    c.yes(f"all {n} on {day}")
    return c.passed(f"every one of its flags is still seen on {day}, and the change named "
                   "nothing it depends on", day=day, changes=len(hits))


#: The conditions of check_stale_keep_going, in order.
STALE_CONDITIONS = (
    "Ascender looked and recommends keep going",
    "Every change touched it only by its part of the cluster, and none named a setting or "
    "version it depends on",
    "Every one of its warning signs still shows on the newest day",
)


def _part(k: int, n: int) -> str:
    """'half are', 'all 4 are', '1 of 3 is'."""
    if k == n:
        return f"all {n} are" if n != 1 else "it is"
    if 2 * k == n:
        return "half are"
    return f"{k} of {n} {'is' if k == 1 else 'are'}"


def _pools_words(off: Sequence[Mapping[str, Any]]) -> str:
    pools = sorted({str(o.get("pool")) for o in off if o.get("pool")})
    if not pools:
        return "their pool"
    return f"pool {pools[0]}" if len(pools) == 1 else "pools " + ", ".join(pools)


def _since_words(off: Sequence[Mapping[str, Any]]) -> str:
    if not off or any(not o.get("since") for o in off):
        return ""                 # a day not known for one of them: say no day
    days = sorted({str(o["since"]) for o in off})
    return f" on {days[0]}" if len(days) == 1 else f" (on {', '.join(days)})"


def check_plan(ws: Path) -> Grant:
    """A test plan: approved under the rule when it is on. A plan launches
    nothing: every launch in it still passes its own check (check_launch),
    and a rung 3 hand-off still needs the owner's go."""
    g = covers(ws, PLAN)
    return _with(g, "a plan launches nothing; each launch in it is checked on its own")\
        if g.ok else g


def check_draft(ws: Path) -> Grant:
    """A draft answer becoming final: approved under the rule when it is on.
    The verdict that follows is Ascender's; a "can't tell" there still asks
    the owner what would answer it."""
    g = covers(ws, DRAFT)
    return _with(g, "the draft answer becomes the final answer; you can send it back "
                    "from the map") if g.ok else g


def check_capture(ws: Path) -> Grant:
    """A read-only telemetry capture (capture_prom.py): allowed under the
    rule, also unattended. It reads Prometheus only and costs nothing."""
    g = covers(ws, CAPTURE)
    return _with(g, "a read-only telemetry capture: it changes nothing and costs "
                    "nothing") if g.ok else g


def _cluster_doc(ws: Path) -> Any:
    p = Path(ws) / "cluster.yaml"
    if not p.is_file():
        raise RuleError(f"{p} not found: is this an Ascender workspace?")
    try:
        import yaml
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError) as exc:
        raise RuleError(f"{p} can't be read: {exc}") from None
    except Exception as exc:          # yaml.YAMLError, without importing yaml at the top
        raise RuleError(f"{p} is not valid YAML: {exc}") from None


def _number(v: Any) -> bool:
    import math
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def cost_limit(ws: Path) -> dict[str, Any]:
    """The owner's cost limit from cluster.yaml (guide.free_run_limit):
    {"set": bool, "hours": number | None, "dollars": number | None,
    "problem": text | None}. Not set, or not readable: "set" is False and
    every simulator run asks. There is no default."""
    out: dict[str, Any] = {"set": False, "hours": None, "dollars": None, "problem": None}
    try:
        doc = _cluster_doc(ws)
    except RuleError as exc:
        return dict(out, problem=str(exc))
    sec = doc.get(LIMIT_SECTION) if isinstance(doc, Mapping) else None
    if sec is None:
        return out
    if not isinstance(sec, Mapping):
        return dict(out, problem=f"cluster.yaml `{LIMIT_SECTION}:` is not a mapping")
    lim = sec.get(LIMIT_KEY)
    if lim is None:
        return out
    where = f"cluster.yaml `{LIMIT_SECTION}.{LIMIT_KEY}`"
    if not isinstance(lim, Mapping) or not lim:
        return dict(out, problem=f"{where} must be a mapping such as {{hours: 1, dollars: 5}}")
    extra = sorted(str(k) for k in lim if k not in LIMIT_PARTS)
    if extra:
        return dict(out, problem=f"{where} has {', '.join(extra)}: only hours and dollars "
                                 "are read, so the limit is not used")
    for part in LIMIT_PARTS:
        v = lim.get(part)
        if v is None:
            continue
        if not _number(v) or v < 0:
            return dict(out, problem=f"{where}.{part} is {v!r}: give a number of 0 or more")
        out[part] = float(v)
    if out["hours"] is None and out["dollars"] is None:
        return dict(out, problem=f"{where} sets neither hours nor dollars")
    out["set"] = True
    return out


def loop_limits(ws: Path) -> dict[str, Any]:
    """The cheap loop's limits from cluster.yaml (guide.loop_limits):
    {"steps": n, "captures": n, "set": bool, "problem": text | None}. A part
    left out takes LOOP_DEFAULTS. Limits that can't be read are 0 (no loop),
    with the problem: a loop no one can bound does not run."""
    out: dict[str, Any] = dict(LOOP_DEFAULTS, set=False, problem=None)
    try:
        doc = _cluster_doc(ws)
    except RuleError as exc:
        return dict(out, steps=0, captures=0, problem=str(exc))
    sec = doc.get(LIMIT_SECTION) if isinstance(doc, Mapping) else None
    lim = sec.get(LOOP_KEY) if isinstance(sec, Mapping) else None
    if sec is not None and not isinstance(sec, Mapping):
        return dict(out, steps=0, captures=0,
                    problem=f"cluster.yaml `{LIMIT_SECTION}:` is not a mapping")
    if lim is None:
        return out
    where = f"cluster.yaml `{LIMIT_SECTION}.{LOOP_KEY}`"
    if not isinstance(lim, Mapping):
        return dict(out, steps=0, captures=0,
                    problem=f"{where} must be a mapping such as {{steps: 8, captures: 3}}")
    extra = sorted(str(k) for k in lim if k not in LOOP_PARTS)
    if extra:
        return dict(out, steps=0, captures=0,
                    problem=f"{where} has {', '.join(extra)}: only steps and captures are "
                            "read")
    for part in LOOP_PARTS:
        if part not in lim or lim[part] is None:
            continue
        v = lim[part]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return dict(out, steps=0, captures=0,
                        problem=f"{where}.{part} is {v!r}: give a whole number of 0 or more")
        out[part] = v
    out["set"] = True
    return out


def loop_text(lim: Mapping[str, Any]) -> str:
    """The loop's limits in plain words."""
    if lim.get("problem"):
        return f"no loop ({lim['problem']})"
    if not lim.get("steps"):
        return "no loop (steps is 0): each study is done as before"
    return (f"{lim['steps']} steps in a study, {lim['captures']} captures for a finding"
            + ("" if lim.get("set") else " (the defaults)"))


def sim_tolerance(ws: Path) -> dict[str, Any]:
    """The owner's tolerance for the pool twin's check (`ascender sim check`,
    ascender/sim/check.py), from cluster.yaml guide.sim_tolerance:
    {"set": bool, "level": number | None, "shape": number | None,
    "problem": text | None}. `level` is the most the twin's level score (the
    median error over the windows, 0.25 = 25%) may be; `shape` the least
    its shape score (the rank correlation, -1 to 1) may be. Both parts are
    needed. Not set, or not readable: "set" is False and every check waits
    for the owner. There is no default."""
    out: dict[str, Any] = {"set": False, "level": None, "shape": None, "problem": None}
    try:
        doc = _cluster_doc(ws)
    except RuleError as exc:
        return dict(out, problem=str(exc))
    sec = doc.get(LIMIT_SECTION) if isinstance(doc, Mapping) else None
    if sec is None:
        return out
    if not isinstance(sec, Mapping):
        return dict(out, problem=f"cluster.yaml `{LIMIT_SECTION}:` is not a mapping")
    tol = sec.get(TOLERANCE_KEY)
    if tol is None:
        return out
    where = f"cluster.yaml `{LIMIT_SECTION}.{TOLERANCE_KEY}`"
    if not isinstance(tol, Mapping) or not tol:
        return dict(out, problem=f"{where} must be a mapping such as "
                                 "{level: 0.25, shape: 0.7}")
    extra = sorted(str(k) for k in tol if k not in TOLERANCE_PARTS)
    if extra:
        return dict(out, problem=f"{where} has {', '.join(extra)}: only level and shape "
                                 "are read, so the tolerance is not used")
    got: dict[str, float] = {}
    for part in TOLERANCE_PARTS:
        v = tol.get(part)
        if v is None:
            return dict(out, problem=f"{where} has no {part}: give both level and shape")
        if not _number(v):
            return dict(out, problem=f"{where}.{part} is {v!r}: give a number")
        if part == "level" and v < 0:
            return dict(out, problem=f"{where}.level is {v!r}: give a share of 0 or more "
                                     "(0.25 is 25%)")
        if part == "shape" and not -1 <= v <= 1:
            return dict(out, problem=f"{where}.shape is {v!r}: give a rank correlation "
                                     "from -1 to 1")
        got[part] = float(v)
    return dict(out, set=True, **got)


def tolerance_text(tol: Mapping[str, Any]) -> str:
    """The tolerance in plain words, or why there is none."""
    if not tol.get("set"):
        return "no tolerance set" + (f" ({tol['problem']})" if tol.get("problem") else "")
    return (f"level error up to {tol['level']:.0%}, shape (rank correlation) at least "
            f"{tol['shape']:g}")


def limit_text(lim: Mapping[str, Any]) -> str:
    """The limit in plain words: "1 h / $5", or why there is none."""
    if not lim.get("set"):
        return "no cost limit set" + (f" ({lim['problem']})" if lim.get("problem") else "")
    parts = []
    if lim.get("hours") is not None:
        parts.append(f"{lim['hours']:g} h")
    if lim.get("dollars") is not None:
        parts.append(f"${lim['dollars']:g}")
    return " / ".join(parts)


def check_launch(ws: Path, *, capability: Optional[str], estimate_text: Any,
                 runs_before: int) -> Grant:
    """A launch: approved under the rule only when it is a simulator run
    (SIM_CAPABILITIES), the rule approved no other run for this finding
    (`runs_before`, the count of the finding's other launches approved under
    the rule: one run per finding, module docstring), a cost limit is set,
    and the estimate Ascender computed for the run gives a figure for every
    part the limit sets, none of them over it. Anything else asks: a second
    run, over either part, no estimate, no limit, another kind of launch.
    `estimate_text` is launch_estimate's: the computed estimate (a mapping,
    ascender/sim/cost.py); anything else, such as the plan's text, counts
    as no estimate. It stops at once when the rule
    does not cover the step; the conditions alone are read_launch's."""
    g = covers(ws, LAUNCH)
    if not g.ok:
        return g
    return _grant_of(g, read_launch(ws, capability=capability, estimate_text=estimate_text,
                                    runs_before=runs_before))


def read_launch(ws: Path, *, capability: Optional[str], estimate_text: Any,
                runs_before: int) -> Reading:
    """The conditions of check_launch, worked out whether the rule is on or
    not (issue #148). A Reading, never an approval."""
    c = _Checklist(LAUNCH, LAUNCH_CONDITIONS)
    if capability not in SIM_CAPABILITIES:
        return c.stop(f"a {capability or 'unknown'} launch is not a simulator run; "
                      "only a simulator run under the cost limit starts without your go",
                      detail=f"it is a {capability or 'unknown'} launch",
                      means="only a simulator run can start without your go",
                      capability=capability)
    c.yes(f"a {capability} run")
    if isinstance(runs_before, bool) or not isinstance(runs_before, int) or runs_before != 0:
        n = runs_before if isinstance(runs_before, int) and not isinstance(runs_before, bool) \
            else "an unknown number of"
        return c.stop(f"the standing rule already approved {n} simulator run(s) for this "
                      "finding; the plan's estimate is checked for one run only, so "
                      "another run asks you", detail=f"it already approved {n}",
                      means="the plan's estimate covers one run, so the total cost of more "
                            "runs is not bounded",
                      capability=capability, runs_before=runs_before)
    c.yes()
    lim = cost_limit(ws)
    facts: dict[str, Any] = {"capability": capability, "limit": {k: lim[k] for k in
                                                                 ("hours", "dollars")}}
    if not lim["set"]:
        return c.stop(f"{limit_text(lim)}, so every simulator run asks you",
                      detail=limit_text(lim), means="with no limit, there is nothing to hold "
                      "the run's cost to", **facts)
    c.yes(limit_text(lim))
    from ascender import guide
    # A simulator run's estimate is Ascender's own (launch_estimate): text an
    # agent wrote in the plan is never read for it.
    computed = is_computed(estimate_text)
    est = guide.parse_estimate(estimate_text if computed else None)
    facts["estimate"] = est
    says = "Ascender computed"
    if not est.get("text"):
        why_not = estimate_text.get("why_not") if computed else None
        return c.stop(f"Ascender could not compute this run's cost ({why_not}), so this run "
                      "asks you" if why_not else
                      "Ascender computed no cost estimate for this run (its preparation "
                      "holds none), so this run asks you",
                      detail="none was computed",
                      means="with no estimate, Ascender can't "
                      "tell whether the run stays under the limit", **facts)
    c.yes(repr(est["text"]))
    over, missing = [], []
    for part, unit in (("hours", "h"), ("dollars", "$")):
        cap = lim[part]
        if cap is None:
            continue
        v = est.get(part)
        if not _number(v):
            missing.append(part)
        elif v > cap:
            over.append(f"{v:g} {part} is over the limit of {cap:g}")
    if over:
        return c.stop(f"over the cost limit ({limit_text(lim)}): " + "; ".join(over)
                      + f" ({says} {est['text']!r})", detail="; ".join(over),
                      means="this run may cost more than you let Ascender spend by itself",
                      **facts)
    if missing:
        return c.stop(f"the computed estimate {est['text']!r} gives no figure for "
                      f"{' or '.join(missing)}, which the limit ({limit_text(lim)}) "
                      "sets, so this run asks you",
                      detail=f"it gives no figure for {' or '.join(missing)}",
                      result=NOT_KNOWN, means="Ascender can't tell whether the run stays "
                      "under the limit", **facts)
    c.yes(f"under {limit_text(lim)}")
    return c.passed(f"under the cost limit ({limit_text(lim)}): {says} "
                   f"{est['text']!r}", **facts)


def is_computed(estimate: Any) -> bool:
    """Whether a cost estimate is one Ascender computed (ascender/sim/cost.py),
    not text an agent wrote in the plan."""
    return isinstance(estimate, Mapping) and estimate.get("computed") is True


def computed_estimate(record: Any) -> Optional[dict[str, Any]]:
    """The cost estimate Ascender computed for a simulator run's preparation
    (the adapter's material, `cost_estimate`; ascender/sim/cost.py), or None."""
    mat = record.get("material") if isinstance(record, Mapping) else None
    am = mat.get("adapter_material") if isinstance(mat, Mapping) else None
    est = am.get("cost_estimate") if isinstance(am, Mapping) else None
    return dict(est) if is_computed(est) else None


def launch_estimate(capability: Any, record: Any, plan_estimate: Any) -> Any:
    """What a launch's cost is checked against: for a simulator run, the
    estimate Ascender computed and wrote into its preparation (None when it
    has none: then the run asks), never the plan's text; for any other
    launch, the plan's cost_estimate as written."""
    if capability in SIM_CAPABILITIES:
        return computed_estimate(record)
    return plan_estimate


#: The conditions of check_launch, in order.
LAUNCH_CONDITIONS = (
    "It is a simulator run",
    "The standing rule approved no other simulator run for this finding",
    "A cost limit is set in cluster.yaml",
    "Ascender computed the run's cost",
    "The estimate is under the limit, with a figure for every part the limit sets",
)


def decision_slug(case_id: str, round_: int = 1) -> str:
    """The slug of a case's decision fact (ascender.knowledge.decision_slug;
    a test holds them equal). A finding reopened and run again has one per
    round: round 2 on end in `-round-N`."""
    base = _SLUG.sub("-", f"decision-{case_id}".lower()).strip("-")
    return base if round_ <= 1 else f"{base}-round-{round_}"


def is_decision_fact(rel: str, case_id: str) -> bool:
    """Whether `rel` is one of the case's decision facts
    (knowledge/cluster/decision-<case>.md, or a later round's)."""
    base = re.escape(decision_slug(case_id))
    return re.fullmatch(rf"knowledge/cluster/{base}(-round-[2-9][0-9]*|-round-1[0-9]+)?\.md",
                        Path(str(rel)).as_posix()) is not None


def check_decision_fact(ws: Path, *, rel: str, meta: Mapping[str, Any],
                        case_id: Optional[str]) -> Grant:
    """A decision fact drafted at a verdict: approved under the rule when it
    only restates a verdict already made. It qualifies when it is the case's
    own decision fact (knowledge/cluster/decision-<case>.md, type decision),
    the case's verdict.json is there, and the fact's source names that
    verdict's sha256 (its first 12 digits, as knowledge.draft_decision
    writes it). A sweep fact, or any other fact, asks the owner. It stops at
    once when the rule does not cover the step; the conditions alone are
    read_decision_fact's."""
    g = covers(ws, DECISION_FACT)
    if not g.ok:
        return g
    return _grant_of(g, read_decision_fact(ws, rel=rel, meta=meta, case_id=case_id))


def read_decision_fact(ws: Path, *, rel: str, meta: Mapping[str, Any],
                       case_id: Optional[str]) -> Reading:
    """The conditions of check_decision_fact, worked out whether the rule is
    on or not (issue #148). A Reading, never an approval."""
    c = _Checklist(DECISION_FACT, FACT_CONDITIONS)
    cid = str(case_id or "").strip()
    if not cid:
        return c.stop("the fact names no finding, so it is not a verdict's decision fact; "
                      "it asks you", detail="it names none",
                      means="a fact that restates no verdict is yours to approve")
    c.yes(cid)
    want = f"knowledge/cluster/{decision_slug(cid)}.md"
    if not is_decision_fact(rel, cid) or str((meta or {}).get("type")) != "decision":
        return c.stop(f"{rel} is not the decision fact of {cid} ({want}, type decision); a "
                      "fact drafted by the sweep or by hand asks you",
                      detail=f"{rel} is not {want}, type decision",
                      means="a fact drafted by the sweep or by hand is yours to approve")
    c.yes(want)
    vpath = Path(ws) / "cases" / cid / "verdict.json"
    if vpath.is_symlink() or not vpath.is_file():
        return c.stop(f"{cid} has no verdict.json, so the fact restates no verdict; it asks "
                      "you", detail="there is none",
                      means="with no verdict, the fact restates nothing already decided")
    c.yes()
    import hashlib
    vsha = hashlib.sha256(vpath.read_bytes()).hexdigest()
    if vsha[:12] not in str((meta or {}).get("source") or ""):
        return c.stop(f"the fact's source does not name {cid}'s verdict as it is now (sha256 "
                      f"{vsha[:12]}...); it asks you",
                      detail=f"it does not name sha256 {vsha[:12]}...",
                      means="the verdict changed since the fact was drafted, or the fact "
                            "was drafted from something else")
    c.yes(f"sha256 {vsha[:12]}...")
    return c.passed(f"it restates the verdict of {cid} (verdict.json sha256 {vsha[:12]}...)",
                   case_id=cid, verdict_sha256=vsha, fact=Path(str(rel)).as_posix())


#: The conditions of check_decision_fact, in order.
FACT_CONDITIONS = (
    "The fact names its finding",
    "It is that finding's own decision fact (type decision)",
    "The finding has its verdict (verdict.json)",
    "The fact's source names that verdict as it is now",
)


def check_sweep_rule(ws: Path, *, name: str, draft_sha256: str, pools: Sequence[str],
                     replays: Mapping[str, Optional[Mapping[str, Any]]],
                     stored_days: Sequence[str]) -> Grant:
    """A rule draft (from the sweep or `ascender rules propose`): approved
    under the rule only when its replay is clean: for every pool it is for,
    a replay of this very draft (its sha256), complete, with no gaps, on
    exactly the days stored now, and at least one such day. "Clean" is what
    the owner's approval needs today (ascender.rules.drafts.decide). It
    stops at once when the rule does not cover the step; the conditions
    alone are read_sweep_rule's."""
    g = covers(ws, SWEEP_RULE)
    if not g.ok:
        return g
    return _grant_of(g, read_sweep_rule(name=name, draft_sha256=draft_sha256, pools=pools,
                                        replays=replays, stored_days=stored_days))


def read_sweep_rule(*, name: str, draft_sha256: str, pools: Sequence[str],
                    replays: Mapping[str, Optional[Mapping[str, Any]]],
                    stored_days: Sequence[str]) -> Reading:
    """The conditions of check_sweep_rule, worked out whether the rule is on
    or not (issue #148). A Reading, never an approval."""
    # Every condition is asked (the reason names every gap, as before).
    gaps, conds = [], []
    no_pool = not list(pools)
    if no_pool:
        gaps.append("the draft names no pool")
    conds.append(Condition(SWEEP_CONDITIONS[0], NO if no_pool else YES,
                           "it names none" if no_pool else ", ".join(pools)))
    days = list(stored_days)
    if not days:
        gaps.append("no day is stored, so the replay ran on nothing")
    conds.append(Condition(SWEEP_CONDITIONS[1], YES if days else NO,
                           f"{len(days)} stored" if days else "none is stored"))
    pool_gaps = []
    for pid in pools:
        r = replays.get(pid)
        if not isinstance(r, Mapping) or r.get("sha256") != draft_sha256:
            pool_gaps.append(f"pool {pid}: no replay of this draft")
        elif r.get("complete") is not True or r.get("gaps"):
            pool_gaps.append(f"pool {pid}: the replay is not complete ("
                             + "; ".join(str(x) for x in (r.get("gaps") or ["a day was not "
                                                                            "recorded"]))
                             + ")")
        elif list(r.get("days") or []) != days:
            pool_gaps.append(f"pool {pid}: the replay did not run on every stored day")
    gaps += pool_gaps
    conds.append(Condition(SWEEP_CONDITIONS[2],
                           NO if pool_gaps else NOT_CHECKED if no_pool else YES,
                           "; ".join(pool_gaps)))
    if gaps:
        conds = [replace(x, means="Ascender can't tell how the rule would have acted on "
                                  "every stored day") if x.result == NO else x for x in conds]
        return Reading(SWEEP_RULE, False, f"rule-{name}'s replay is not clean, so it asks "
                       "you: " + "; ".join(gaps), checks=tuple(conds),
                       facts={"name": name, "sha256": draft_sha256})
    return Reading(SWEEP_RULE, True, f"rule-{name} replayed cleanly on every stored day "
                   f"({len(days)}) for {', '.join(pools)}", checks=tuple(conds),
                   facts={"name": name, "sha256": draft_sha256, "days": len(days)})


#: The conditions of check_sweep_rule (all asked: the reason names each gap).
SWEEP_CONDITIONS = (
    "The draft names at least one pool",
    "At least one day is stored",
    "For every pool, a complete replay of this very draft ran on every stored day",
)


# --------------------------------------------------------------------------- #
# Checking a recorded approval again
# --------------------------------------------------------------------------- #


def _moment(at: Any):
    from detectors.core import timing
    try:
        return timing.parse_moment(str(at))
    except Exception:
        return None


def stood(ws: Path, rule_event: Any, *, at: Any, step: str) -> tuple[bool, str]:
    """Whether an approval under the rule, recorded at `at` and naming
    `rule_event`, was the rule's to give: that event is an on-event the owner
    made, it agreed to `step`, and the rule was not turned off between it
    and `at`. (ok, why). An approval at the same second as an off-event
    fails: the order can't be told."""
    if step not in LIST:
        return False, f"{step!r} is not on the standing rule's list"
    try:
        evs = _events(Path(ws))
    except RuleError as exc:
        return False, str(exc)
    idx = next((i for i, e in enumerate(evs) if e.get("event_id") == rule_event), None)
    if idx is None:
        return False, f"no event {rule_event!r} turned the standing rule on here"
    on = evs[idx]
    if not _good_on(on):
        return False, f"event {rule_event} is not one the owner made to turn the rule on"
    if step not in on["detail"]["steps"] or step not in LIST:
        return False, f"event {rule_event} did not agree to {LIST[step]}"
    when, start = _moment(at), _moment(on.get("at"))
    if when is None or start is None or when < start:
        return False, f"the approval's time {at!r} is not after event {rule_event}"
    for e in evs[idx + 1:]:
        if e.get("kind") == OFF:
            t = _moment(e.get("at"))
            if t is None or t <= when:
                return False, (f"the standing rule was turned off ({e.get('event_id')}) "
                               "before this approval")
    return True, f"under the standing rule of {on['who']}, {str(on['at'])[:10]} ({rule_event})"


# --------------------------------------------------------------------------- #
# What a scheduled session may do itself (the moving-on step)
# --------------------------------------------------------------------------- #

#: The steps of the scheduled run (`ascender move-on`, ascender/moving_on.py;
#: findings guide design, owner 2026-11-25, "The scheduled run"), and what
#: each rests on when nobody is there. None: a scheduled session did it
#: before the rule existed (ascender/unattended.py's list, the ascender-case
#: skill's), and still does with the rule off. A step on LIST: only while
#: the rule covers that step. None of these is a go: a session never gives
#: the owner's go, and every command still refuses on its own what it
#: refuses. To change what a scheduled session may do, change this table.
SESSION_STEPS: dict[str, Optional[str]] = {
    "apply": None,       # `ascender inbox apply`: act on answers the owner wrote
    "start": None,       # `ascender approvals --start-approved`: a go already given
    "sync": None,        # `ascender case sync`: copy the runtime's records (approves nothing)
    "open": None,        # check out the code, make the study
    "floor": None,       # the floor's checks on saved data (approves nothing)
    "plan": None,        # draft the plan (the rule, when on, approves it in record_plan)
    "rung3": None,       # write a rung 3 hand-off (files only; its go stays the owner's)
    "action": None,      # draft the work item (files nothing)
    "notes": None,       # Ascender's notes (cases/<id>/guide-notes.md)
    "stale": None,       # look at a change that paused a finding, and recommend (the
                         # keep-going it may then apply is checked on its own,
                         # check_stale_keep_going)
    "finish-reopen": None,  # set aside the old round a reopen kept (approves nothing)
    "study": DRAFT,      # rung 1: do the study and draft its answer
    "launch": LAUNCH,    # prepare a simulator run and ask for it (the rule or the owner)
    # A rung 2 round's `blis` run (issue #209): its pool twin, the twin's
    # traffic and its check come first. They are part of the run, so they
    # rest on the run's step: unattended only while the rule covers launches.
    "twin": LAUNCH,      # `ascender sim twin`: build the pool twin from saved config
    "traffic": LAUNCH,   # `ascender sim traffic`: the problem's hours, from saved series
    "check": LAUNCH,     # `ascender sim check`: run the twin in BLIS against its day
    "collect": DRAFT,    # a run ended: collect it and draft the answer
    "draft": DRAFT,      # make the draft answer final
    # The verdict follows the answer: under the rule Ascender finishes both
    # (design: "Answer, verdict, work item: No go"). With the rule off, a
    # session with the owner gives it, as before.
    "verdict": DRAFT,
    # `ascender cluster pick-up`: the detected cluster changes into cluster.yaml
    "pickup": CLUSTER_CHANGE,
    "refit": None,       # `ascender rules early-refit`: drafts a fit and asks (approves nothing)
    "baselines": None,   # `ascender rules baselines-refresh`: puts early baselines in use only
                         # under BASELINES_REFRESH (checked inside); else it asks in the inbox
}
#: What each step of the scheduled run is, in plain words.
SESSION_TEXT = {
    "apply": "acting on the answers you wrote", "start": "starting a run you already approved",
    "sync": "copying a run's records into the finding", "open": "checking out the code",
    "floor": "checking when it started, which servers, and what changed, from saved data",
    "plan": "drafting the test plan", "rung3": "writing a hand-off for your test cluster",
    "action": "drafting the work item", "notes": "writing Ascender's notes",
    "stale": "looking at the change that paused it, and recommending what to do",
    "study": "doing the study and drafting its answer",
    "launch": "preparing a simulator run and asking for it",
    "twin": "building the finding's pool twin for the simulator",
    "traffic": "rebuilding the problem's traffic for the simulator",
    "check": "checking the pool twin against its day in the simulator",
    "collect": "collecting a finished run and drafting its answer",
    "draft": "making the draft answer final", "verdict": "giving the verdict",
    "finish-reopen": "setting aside the old round of a reopened finding",
    "pickup": "putting the detected cluster changes into cluster.yaml",
    "baselines": "updating early baselines from the new day",
    "refit": "offering a refit for a pool fitted from little data",
}


def session_may(ws: Path, step: str, environ: Optional[Mapping[str, str]] = None
                ) -> tuple[bool, str]:
    """May this session do this step of the moving-on run? (ok, why).
    Attended, yes: you are there (the gos still ask you). Unattended: the
    steps a scheduled session always did, yes; the others only while the
    rule covers the step they rest on (SESSION_STEPS). Reads only."""
    if step not in SESSION_STEPS:
        return False, f"{step!r} is not a step of the scheduled run"
    what = SESSION_TEXT[step]
    if not unattended.is_set(environ):
        return True, f"{what}: you are here (any go still asks you)"
    rest = SESSION_STEPS[step]
    if rest is None:
        return True, f"{what}: a scheduled session may do this"
    g = covers(ws, rest)
    if not g.ok:
        return False, f"{what} needs a session with you here: {g.why}"
    return True, f"{what}: under the standing rule ({g.rule_by}, event {g.rule_event})"


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


#: Each step's mark in `show` ("list"): what the current on-event says of it.
COVERED = "covered"
NOT_COVERED = "not covered"
NEEDS_ON_AGAIN = "needs turning on again"
OFF_MARK = "off"


def step_marks(s: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every step on LIST, in order, with its mark under the rule's state
    `s` (from `state`): covered by the on-event; not covered (the owner
    left it out); needs turning on again (added to LIST after the on-event:
    the event's `offered` list does not name it); or off (the rule is off).
    An older on-event with no `offered` can't tell the last two apart: a
    step it does not name is "not covered", and turning on again adds it."""
    ev = s.get("event") or {}
    offered = (ev.get("detail") or {}).get("offered")
    out = []
    for k in STEPS:
        if not s.get("on"):
            mark, why = OFF_MARK, "asks you: the standing rule is off"
        elif k in s["steps"]:
            mark, why = COVERED, "Ascender approves it by itself"
        elif isinstance(offered, list) and k not in offered:
            mark, why = NEEDS_ON_AGAIN, (f"added to the list after the rule was turned on "
                                         f"(event {ev.get('event_id')}); it asks you until you "
                                         "turn the rule on again")
        else:
            mark, why = NOT_COVERED, "asks you: the rule was turned on without it"
        out.append({"step": k, "words": LIST[k], "mark": mark, "why": why})
    return out


def show(ws: Path) -> dict[str, Any]:
    """What `ascender standing-rule show` prints. Reads only."""
    s = state(ws)
    lim = cost_limit(ws)
    loop = loop_limits(ws)
    ev = s["event"] or {}
    last = s["last"] or {}
    det = last.get("detail") if isinstance(last.get("detail"), Mapping) else {}
    agent = det.get("route") == AGENT_ROUTE
    return {"on": s["on"], "why": s["why"], "event": ev.get("event_id"),
            "turned_on_by": ev.get("who"), "turned_on_at": ev.get("at"),
            "turned_on_source": ev.get("source"), "last_event": last.get("event_id"),
            "last_kind": last.get("kind"), "last_who": last.get("who"),
            "route": AGENT_ROUTE if agent else None,
            "route_by": det.get("by") if agent else None,
            "steps": {k: LIST[k] for k in (s["steps"] if s["on"] else STEPS)},
            "list": step_marks(s),
            "still_asks": list(STILL_ASKS), "cost_limit": lim,
            "cost_limit_text": limit_text(lim), "loop_limits": loop,
            "loop_limits_text": loop_text(loop)}


def _lines(doc: Mapping[str, Any]) -> list[str]:
    out = [doc["why"][0].upper() + doc["why"][1:] + "."]
    if doc.get("route") == AGENT_ROUTE:
        how = "on" if doc.get("last_kind") == ON else "off"
        out.append(f"It was turned {how} through the agent (by {doc.get('route_by')}), on "
                   f"{doc.get('last_who')}'s yes with its short code.")
    out.append("Under it, Ascender approves by itself:" if doc["on"] else
               "When it is on, Ascender approves by itself:")
    out += [f"  - {t}" for t in doc["steps"].values()]
    left = [r for r in doc.get("list") or [] if r["mark"] in (NOT_COVERED, NEEDS_ON_AGAIN)]
    if doc["on"] and left:
        out.append("Not covered (these ask you):")
        out += [f"  - {r['words']} ({r['mark']})" for r in left]
    out.append(f"Cost limit for a simulator run: {doc['cost_limit_text']}.")
    if doc.get("loop_limits_text"):
        out.append(f"Cheap loop limits: {doc['loop_limits_text']}.")
    out.append("Always asks you:")
    out += [f"  - {t}" for t in doc["still_asks"]]
    return out


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        if args.rule_command == "show":
            doc = show(ws)
            if args.json:
                out(json.dumps(doc, indent=1, sort_keys=True))
            else:
                for line in _lines(doc):
                    out(line)
            return 0
        if args.rule_command == "set":
            return _cmd_set(args, ws, out)
        if args.rule_command == "on":
            res = turn_on(ws, who=args.who, only=getattr(args, "only", None))
        else:
            res = turn_off(ws, who=args.who)
    except unattended.Refused as exc:
        out(f"REFUSED: {exc}")
        return 2
    except (RuleError, ledger.EventError) as exc:
        out(f"STOPPED: {exc}")
        return 1
    ev = res.get("event") or {}
    if res["state"] == "already":
        out(f"The standing rule is already {args.rule_command}"
            + (f" (event {ev.get('event_id')})." if ev else "."))
    elif res["state"] == "on":
        steps = (ev.get("detail") or {}).get("steps") or []
        only = "" if list(steps) == list(STEPS) else f" for {', '.join(steps)} only"
        out(f"The standing rule is on{only}: event {ev['event_id']}, by {ev['who']}, "
            f"{ev['at'][:10]}. Every approval under it names this event "
            "(`ascender approvals`).")
    else:
        out(f"The standing rule is off: event {ev['event_id']}, by {ev['who']}. Every go "
            "asks you again.")
    return 0


#: The parts of the owner's yes, for `set --write`.
YES_PARTS = ("digest", "who", "by", "quote")


def _cmd_set(args: argparse.Namespace, ws: Path, out: Callable[[str], None]) -> int:
    """`set on|off`: the preview, or with --write the owner's yes. RuleError
    and Refused go to _cmd's handlers."""
    given = [k for k in YES_PARTS if getattr(args, k, None)]
    if not args.write:
        if given:
            out(f"STOPPED: --{', --'.join(given)}: the parts of the owner's yes go only with "
                "--write; without it, `set` only shows the preview")
            return 2
        plan = plan_set(ws, args.action, only=args.only, without=args.without)
        if plan["state"] == "already":
            ev = plan.get("event") or {}
            out(f"The standing rule is already {args.action}"
                + (f" (event {ev.get('event_id')})." if ev else ".") + " Nothing to do.")
            return 0
        for line in plan["lines"]:
            out(line)
        flags = "".join(f" --only {k}" for k in args.only or []) \
            + "".join(f" --without {k}" for k in args.without or [])
        out(f"Nothing is written until the owner replies with the code {plan['code']}; then:")
        out(f"  ascender standing-rule set {args.action}{flags} --workspace "
            f"{shlex.quote(str(ws))} --write --digest {plan['code']} --who <owner-name> "
            "--by <agent> --quote \"<the owner's reply, word for word>\"")
        return 0
    missing = [k for k in YES_PARTS if not getattr(args, k, None)]
    if missing:
        out(f"STOPPED: --write needs --{', --'.join(missing)} (the code, the owner's name, "
            "the agent's name and the owner's reply holding the code)")
        return 2
    res = set_with_yes(ws, args.action, digest=args.digest, who=args.who, by=args.by,
                       quote=args.quote, only=args.only, without=args.without)
    ev = res.get("event") or {}
    if res["state"] == "already":
        out(f"The standing rule is already {args.action}"
            + (f" (event {ev.get('event_id')})." if ev else ".") + " Nothing was written.")
        return 0
    out(f"The standing rule is {res['state']}: event {ev['event_id']}, on {ev['who']}'s yes, "
        f"through the agent ({args.by}). Every approval under it names this event "
        "(`ascender approvals`)." if res["state"] == "on" else
        f"The standing rule is off: event {ev['event_id']}, on {ev['who']}'s yes, through the "
        f"agent ({args.by}). Every go asks you again.")
    out("To change it later: `ascender standing-rule show`, `on --who` or `off --who` in your "
        "own terminal, or the Standing rule tab of `ascender ui`.")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("standing-rule", help="turn on or off the steps Ascender may approve "
                                             "itself (the owner's choice, attended only)")
    sub = p.add_subparsers(dest="rule_command", required=True)
    for name, help_ in (("on", "turn the standing rule on (refused unattended)"),
                        ("off", "turn the standing rule off (refused unattended)")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("--who", required=True, help="your name")
        s.add_argument("--workspace", default=None)
        if name == "on":
            s.add_argument("--only", action="append", choices=STEPS, metavar="STEP",
                           help="cover only this step of the list (again for more): "
                                + ", ".join(STEPS))
        s.set_defaults(func=_cmd)
    s = sub.add_parser("set", help="the agent's route: show what turns on or off and a short "
                                   "code; --write on the owner's reply with that code "
                                   "(refused unattended)")
    s.add_argument("action", choices=ACTIONS, help="on or off")
    s.add_argument("--only", action="append", choices=STEPS, metavar="STEP",
                   help="turn on only this step of the list (again for more): "
                        + ", ".join(STEPS))
    s.add_argument("--without", action="append", choices=STEPS, metavar="STEP",
                   help="turn on every step but this one (again for more); not with --only")
    s.add_argument("--workspace", default=None)
    s.add_argument("--write", action="store_true",
                   help="the owner's yes: needs --digest, --who, --by and --quote")
    s.add_argument("--digest", default=None, help="the preview's short code")
    s.add_argument("--who", default=None, help="the owner's name")
    s.add_argument("--by", default=None, help="the agent's name")
    s.add_argument("--quote", default=None,
                   help="the owner's reply, word for word, holding the code")
    s.set_defaults(func=_cmd)
    s = sub.add_parser("show", help="is it on, the list, the cost limit, the loop limits "
                                    "(reads only)")
    s.add_argument("--workspace", default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_cmd)
