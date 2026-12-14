"""The standing rule: the steps Ascender may approve itself (findings guide
design, owner 2026-11-25, "The one new piece: the standing rule").

The owner turns it on once, in an attended session, and every approval it
gives points back to that choice:

    ascender standing-rule on --who <name>     an event with the name and the date
    ascender standing-rule off --who <name>
    ascender standing-rule show [--json]       is it on, since when, by whom, the
                                               list and the cost limit (reads only)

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
not qualify goes to the owner, as today.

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

**One run per finding.** The limit is checked against the plan's own
estimate, which is for the plan's test, not for each of many runs. So the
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
import json
import os
import re
from dataclasses import dataclass, field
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
                    "servers 3 days in a row retired), when Ascender can tell the edit; a new "
                    "namespace widens the daily reads to it (A6, A7). A dated copy of the old "
                    "file is kept (owner, 2026-12-03)",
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
    "promoting a rule to the shared library",
    "a fact drafted by the sweep or by hand",
    "ending a finding a change paused as resolved, or starting it again on new evidence",
    "a cluster.yaml change Ascender can't tell how to make from what it saw (servers "
    "two pools claim, say), or one drafted by hand with `ascender cluster change draft`",
    "anything that changes the cluster (Ascender never does that)",
)
#: The launch capabilities that run the simulator (ascender.cases.stages
#: SIM_CAPABILITIES; a test holds them equal). Only these can be a "simulator
#: run under the cost limit".
SIM_CAPABILITIES = ("nous",)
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
NOT_KNOWN = "not known"
_SLUG = re.compile(r"[^a-z0-9._-]+")


class RuleError(ValueError):
    """The rule can't be turned on or off, or read; the message says why."""


# --------------------------------------------------------------------------- #
# The grant
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Grant:
    """The rule's answer for one step. `ok` False: ask the owner, as today
    (`why` says why in plain words). `ok` True: approved under the rule;
    store `record()` with the approval."""
    ok: bool
    step: str
    why: str
    rule_event: Optional[str] = None
    rule_by: Optional[str] = None
    rule_on_at: Optional[str] = None
    facts: Mapping[str, Any] = field(default_factory=dict)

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


def _no(step: str, why: str, **facts: Any) -> Grant:
    return Grant(False, step, why, facts=dict(facts))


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
    w = str(who or "").strip()
    if not w or w.lower() in ledger.NOT_A_PERSON:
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
            source: str = "chat") -> dict[str, Any]:
    """The owner turns the rule on: one event with their name, the date and
    the list. Refused in an unattended session. Already on with the same
    list: nothing is written ({"state": "already"}). With `only`, the rule
    covers just those steps of the list; the others ask as before. `source`
    is where the owner chose: "chat" (the command) or "ui" (the page)."""
    unattended.refuse_if_set("turning the standing rule on", environ)
    source = _source(source)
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
                             "decided": DECIDED})
    _append_once(ws, ev, "on")
    return {"state": "on", "event": ev}


def turn_off(ws: Path, *, who: str, environ: Optional[Mapping[str, str]] = None,
             at: Optional[str] = None, source: str = "chat") -> dict[str, Any]:
    """The owner turns the rule off: from then on every step asks, as before
    the rule. Refused unattended too: it is the owner's choice, recorded with
    their name, and nobody is there to name. Approvals already given stay
    recorded (the map shows them; the owner can undo each one)."""
    unattended.refuse_if_set("turning the standing rule off", environ)
    source = _source(source)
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
                             "decided": DECIDED})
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


def covers(ws: Path, step: str) -> Grant:
    """The rule is on, and its on-event agreed to this step. The checks
    below add what each case must meet; the runtime's launch check asks only
    this (the cost limit was checked when the launch was approved)."""
    if step not in LIST:
        return _no(step, f"{step!r} is not on the standing rule's list")
    try:
        s = state(ws)
    except RuleError as exc:
        return _no(step, f"whether the standing rule is on can't be told ({exc}), so this "
                         "asks you")
    if not s["on"]:
        return _no(step, s["why"])
    ev = s["event"]
    if step not in s["steps"]:
        return _no(step, f"the standing rule was turned on (event {ev['event_id']}) before "
                         f"{LIST[step]} was on its list; turn it on again to agree to it")
    return Grant(True, step, LIST[step], rule_event=ev["event_id"], rule_by=ev["who"],
                 rule_on_at=ev["at"])


def _with(g: Grant, why: str, **facts: Any) -> Grant:
    return Grant(g.ok, g.step, why, g.rule_event, g.rule_by, g.rule_on_at,
                 dict(g.facts, **facts))


# --------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------- #


def check_stale_keep_going(ws: Path, *, recommended: Optional[str],
                           hits: Sequence[Mapping[str, Any]],
                           seen: Sequence[Optional[bool]], day: Optional[str]) -> Grant:
    """Going on with a finding a change paused (ascender.cases.staleness).
    Approved under the rule only when all of these hold: Ascender looked
    and recommends keep-going; every change that touched it did so only by
    the part of the cluster it is in (`by` "component": none changed a
    flag, setting, version or component the finding's conditions name, and
    each could be read); and on the newest day each of its flags is still
    seen (none gone, at least one seen, none not known). Anything else asks
    the owner, as before. Ending it as resolved, or starting it again on
    new evidence, always asks."""
    g = covers(ws, STALE_KEEP_GOING)
    if not g.ok:
        return g
    if recommended != "keep-going":
        return _no(STALE_KEEP_GOING, f"Ascender recommends {recommended or 'nothing yet'}, "
                                     "not keep-going")
    if not hits:
        return _no(STALE_KEEP_GOING, "the pause names no change")
    named = [h for h in hits if h.get("by") != "component"]
    if named:
        h = named[0]
        return _no(STALE_KEEP_GOING, f"a change touched it by more than its part of the cluster "
                                     f"({h.get('title') or h.get('fingerprint')}: {h.get('why')})")
    if not seen:
        return _no(STALE_KEEP_GOING, "the finding has no flags to look for")
    if any(x is False for x in seen):
        return _no(STALE_KEEP_GOING, f"some of its flags are not seen on {day}: the change "
                                     "may have fixed it")
    if any(x is None for x in seen):
        return _no(STALE_KEEP_GOING, f"whether some of its flags are still there on {day} is "
                                     "not known")
    return _with(g, f"every one of its flags is still seen on {day}, and the change named "
                    "nothing it depends on", day=day, changes=len(hits))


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
    and the plan's own estimate gives a figure for every part the limit
    sets, none of them over it. Anything else asks: a second run, over either
    part, no estimate, no limit, another kind of launch. `estimate_text` is
    the plan's cost_estimate, as written."""
    g = covers(ws, LAUNCH)
    if not g.ok:
        return g
    if capability not in SIM_CAPABILITIES:
        return _no(LAUNCH, f"a {capability or 'unknown'} launch is not a simulator run; "
                           "only a simulator run under the cost limit starts without your go",
                   capability=capability)
    if isinstance(runs_before, bool) or not isinstance(runs_before, int) or runs_before != 0:
        n = runs_before if isinstance(runs_before, int) and not isinstance(runs_before, bool) \
            else "an unknown number of"
        return _no(LAUNCH, f"the standing rule already approved {n} simulator run(s) for this "
                           "finding; the plan's estimate is checked for one run only, so "
                           "another run asks you", capability=capability,
                   runs_before=runs_before)
    lim = cost_limit(ws)
    facts: dict[str, Any] = {"capability": capability, "limit": {k: lim[k] for k in
                                                                 ("hours", "dollars")}}
    if not lim["set"]:
        return _no(LAUNCH, f"{limit_text(lim)}, so every simulator run asks you", **facts)
    from ascender import guide
    est = guide.parse_estimate(estimate_text)
    facts["estimate"] = est
    if not est.get("text"):
        return _no(LAUNCH, "the plan gives no cost estimate, so this run asks you", **facts)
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
        return _no(LAUNCH, f"over the cost limit ({limit_text(lim)}): " + "; ".join(over)
                   + f" (the plan says {est['text']!r})", **facts)
    if missing:
        return _no(LAUNCH, f"the plan's estimate {est['text']!r} gives no figure for "
                           f"{' or '.join(missing)}, which the limit ({limit_text(lim)}) "
                           "sets, so this run asks you", **facts)
    return _with(g, f"under the cost limit ({limit_text(lim)}): the plan says "
                    f"{est['text']!r}", **facts)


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
    writes it). A sweep fact, or any other fact, asks the owner."""
    g = covers(ws, DECISION_FACT)
    if not g.ok:
        return g
    cid = str(case_id or "").strip()
    if not cid:
        return _no(DECISION_FACT, "the fact names no finding, so it is not a verdict's "
                                  "decision fact; it asks you")
    want = f"knowledge/cluster/{decision_slug(cid)}.md"
    if not is_decision_fact(rel, cid) or str((meta or {}).get("type")) != "decision":
        return _no(DECISION_FACT, f"{rel} is not the decision fact of {cid} ({want}, type "
                                  "decision); a fact drafted by the sweep or by hand asks you")
    vpath = Path(ws) / "cases" / cid / "verdict.json"
    if vpath.is_symlink() or not vpath.is_file():
        return _no(DECISION_FACT, f"{cid} has no verdict.json, so the fact restates no "
                                  "verdict; it asks you")
    import hashlib
    vsha = hashlib.sha256(vpath.read_bytes()).hexdigest()
    if vsha[:12] not in str((meta or {}).get("source") or ""):
        return _no(DECISION_FACT, f"the fact's source does not name {cid}'s verdict as it is "
                                  f"now (sha256 {vsha[:12]}...); it asks you")
    return _with(g, f"it restates the verdict of {cid} (verdict.json sha256 {vsha[:12]}...)",
                 case_id=cid, verdict_sha256=vsha, fact=Path(str(rel)).as_posix())


def check_sweep_rule(ws: Path, *, name: str, draft_sha256: str, pools: Sequence[str],
                     replays: Mapping[str, Optional[Mapping[str, Any]]],
                     stored_days: Sequence[str]) -> Grant:
    """A rule draft (from the sweep or `ascender rules propose`): approved
    under the rule only when its replay is clean: for every pool it is for,
    a replay of this very draft (its sha256), complete, with no gaps, on
    exactly the days stored now, and at least one such day. "Clean" is what
    the owner's approval needs today (ascender.rules.drafts.decide)."""
    g = covers(ws, SWEEP_RULE)
    if not g.ok:
        return g
    gaps = []
    if not list(pools):
        gaps.append("the draft names no pool")
    days = list(stored_days)
    if not days:
        gaps.append("no day is stored, so the replay ran on nothing")
    for pid in pools:
        r = replays.get(pid)
        if not isinstance(r, Mapping) or r.get("sha256") != draft_sha256:
            gaps.append(f"pool {pid}: no replay of this draft")
        elif r.get("complete") is not True or r.get("gaps"):
            gaps.append(f"pool {pid}: the replay is not complete ("
                        + "; ".join(str(x) for x in (r.get("gaps") or ["a day was not "
                                                                       "recorded"])) + ")")
        elif list(r.get("days") or []) != days:
            gaps.append(f"pool {pid}: the replay did not run on every stored day")
    if gaps:
        return _no(SWEEP_RULE, f"rule-{name}'s replay is not clean, so it asks you: "
                   + "; ".join(gaps), name=name, sha256=draft_sha256)
    return _with(g, f"rule-{name} replayed cleanly on every stored day ({len(days)}) for "
                    f"{', '.join(pools)}", name=name, sha256=draft_sha256, days=len(days))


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
    return {"on": s["on"], "why": s["why"], "event": ev.get("event_id"),
            "turned_on_by": ev.get("who"), "turned_on_at": ev.get("at"),
            "turned_on_source": ev.get("source"), "last_event": last.get("event_id"),
            "steps": {k: LIST[k] for k in (s["steps"] if s["on"] else STEPS)},
            "list": step_marks(s),
            "still_asks": list(STILL_ASKS), "cost_limit": lim,
            "cost_limit_text": limit_text(lim), "loop_limits": loop,
            "loop_limits_text": loop_text(loop)}


def _lines(doc: Mapping[str, Any]) -> list[str]:
    out = [doc["why"][0].upper() + doc["why"][1:] + "."]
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
    s = sub.add_parser("show", help="is it on, the list, the cost limit, the loop limits "
                                    "(reads only)")
    s.add_argument("--workspace", default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_cmd)
