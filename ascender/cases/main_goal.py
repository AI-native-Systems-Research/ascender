"""Goals on flags, and the finding's main goal (#406, phase 1: #489).

**Goals on flags.** Each flag of a finding carries `goals`: a list of
`{goal_id, from, why}`. Where they come from:

    goal, slo, busy on a goal      the goal ID in the flag's key (from: key)
    rule_pack, busy on a rule      the rule's `serves` list in
                                   rules/generic/library.yaml (from: rule): a
                                   kind means every service goal of that
                                   kind the pool has now. `cost` means the
                                   pool's waste goal `waste` when its waste
                                   key is "on" (#491), never one waste
                                   limit; and `telemetry` is a monitoring gap
    room                           the pool's waste goal `waste` when its
                                   waste key is "on" (from: key): a role
                                   with room at its busiest time has a
                                   server to spare (#492)
    anything else                  only the agent, when grouping (from:
                                   agent, with who and why)

Links from a key or a rule are worked out again from objective.yaml each
time the main goal is (`refresh`): they are written on the flag for the
reader, never read back. Links the agent made are kept (`AGENT`).

A goal's kind comes from its metric (`goal_kind`), never from words in
objective.yaml: a time histogram is latency, an EPP ratio whose top counter
counts errors is reliability, a headroom figure is a waste limit, and
anything else has no kind (only the agent links it).

**The main goal.** `work_out` picks it and `refresh` writes it to
`case["goal"]`, so code that reads `goal.goal_id` keeps working. Steps 3
to 5 pick only from goals the finding's flags link to:

    1. owner       the goal the owner chose (`ascender case goal`); a goal
                   named before this rule counts as chosen
    2. locked      the goal of an approved plan, until the round ends or
                   the plan is sent back
    3. missed      a linked service goal missed on the finding's days, by
                   priority
    4. waste       the pool's waste goal when linked and its waste key is
                   "on" (always the lowest priority, no number: its result
                   is `measured` or `not known`, from verdict/waste.json),
                   then a linked waste limit, by priority
    5. not-missed  any other linked service goal, by priority. A result that
                   is not known counts as not missed, and says so

Only commands that already write the finding call `refresh`: the tick,
`group apply`, `case goal`, a merge or a split, and `objective change
approve` (every open finding of the pools whose goals changed). A change of main goal other
than the owner's own choice is one `goal-changed` event; no change writes
nothing.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import goals as goalmod, ledger, waste_key

LATENCY = "latency"
RELIABILITY = "reliability"
#: A headroom figure: a waste limit, not a service goal.
WASTE_LIMIT = "waste limit"
SERVICE_KINDS = (LATENCY, RELIABILITY)
#: Where a flag's link comes from.
FROM_KEY, FROM_RULE, AGENT = "key", "rule", "agent"
#: The steps that pick a main goal, in order.
STEPS = ("owner", "locked", "missed", "waste", "not-missed")
#: The event a change of main goal writes.
CHANGED = "goal-changed"
#: Flag sources whose key names a goal.
GOAL_KEYED = ("goal", "slo")
#: The pool's waste goal (#491): not in `goals:`, always the lowest priority.
WASTE = waste_key.WASTE


def goal_kind(goal: Mapping[str, Any]) -> Optional[str]:
    """A goal's kind, worked out from its metric (goals.parse_measure):
    latency, reliability, a waste limit, or None."""
    m, _why = goalmod.parse_measure(goal)
    if m is None:
        return None
    if m.kind == "headroom":
        return WASTE_LIMIT
    if m.kind in ("histogram", "epp_histogram") and m.seconds:
        return LATENCY
    if m.kind == "epp_ratio" and "error" in m.a:
        return RELIABILITY
    return None


class Context:
    """What `refresh` reads, read once: objective.yaml's goals per pool
    and the pools whose waste key is "on", the rule library's `serves`, and
    each day's goal and waste results."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)
        self.goals, self.waste_on = _pool_goals(self.workspace)
        self._serves: Optional[dict[str, tuple[str, ...]]] = None
        self._days: dict[str, dict[str, dict[str, str]]] = {}
        self._waste: dict[tuple[str, str], Optional[str]] = {}

    @property
    def serves(self) -> dict[str, tuple[str, ...]]:
        if self._serves is None:
            from ascender.rules import library
            try:
                lib = library.load()
            except (library.LibraryError, OSError, ValueError):
                lib = None
            self._serves = ({rid: tuple(r.serves) for rid, r in lib.rules.items()}
                            if lib is not None else {})
        return self._serves

    def results(self, day: str) -> dict[str, dict[str, str]]:
        """pool -> goal id -> that day's result (met, missed, not known)."""
        if day not in self._days:
            doc = None
            try:
                doc = goalmod.read(self.workspace, day)
            except (OSError, ValueError):
                doc = None
            out: dict[str, dict[str, str]] = {}
            for pid, p in ((doc or {}).get("pools") or {}).items():
                out[str(pid)] = {str(r.get("id")): str(r.get("result"))
                                 for r in (p or {}).get("goals") or [] if isinstance(r, Mapping)}
            self._days[day] = out
        return self._days[day]

    def waste_result(self, day: str, pool: str) -> Optional[str]:
        """The pool's waste that day, from verdict/waste.json: measured,
        not known, or None (no row)."""
        if (day, pool) not in self._waste:
            from ascender import waste as waste_mod
            row, _p, _why = waste_mod.row(self.workspace, day, pool)
            self._waste[(day, pool)] = str(row["result"]) if row and row.get("result") else None
        return self._waste[(day, pool)]


def _pool_goals(workspace: Path) -> tuple[dict[str, dict[str, dict[str, Any]]], set[str]]:
    """(pool -> goal id -> the goal as objective.yaml writes it, the pools
    whose waste key is "on")."""
    p = Path(workspace) / "objective.yaml"
    if not p.is_file():
        return {}, set()
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return {}, set()
    out: dict[str, dict[str, dict[str, Any]]] = {}
    on: set[str] = set()
    for pid, pool in ((doc.get("pools") or {}) if isinstance(doc, Mapping) else {}).items():
        out[str(pid)] = {str(g.get("id")): dict(g) for g in (pool or {}).get("goals") or []
                         if isinstance(g, Mapping) and g.get("id") is not None}
        w = waste_key.waste(pool)
        if w and w["state"] == waste_key.WASTE_ON:
            on.add(str(pid))
    return out, on


def _priority(goal: Mapping[str, Any]) -> int:
    try:
        return int(goal.get("priority") or 0)
    except (TypeError, ValueError):
        return 0


def _order(pool_goals: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(pool_goals, key=lambda g: (_priority(pool_goals[g]), g))


def worked_out_links(sig: Mapping[str, Any], pool_goals: Mapping[str, Mapping[str, Any]],
                     serves: Mapping[str, tuple[str, ...]], *,
                     waste_on: bool = False) -> list[dict[str, Any]]:
    """The links a flag gets from its key or its rule, from objective.yaml now.
    `waste_on`: the pool's waste key is "on", so a rule that serves cost
    links the waste goal too (never a waste limit), and so does a room flag."""
    key = sig.get("key") or {}
    source = sig.get("source") or key.get("source")
    if source == "room":
        if not waste_on:
            return []
        return [{"goal_id": WASTE, "from": FROM_KEY,
                 "why": "the flag is about a server to spare, which is waste"}]
    gid = key.get("goal")
    if gid is not None and (source in GOAL_KEYED or source == "busy"):
        gid = str(gid)
        if gid in pool_goals:
            return [{"goal_id": gid, "from": FROM_KEY, "why": f"the flag is about goal {gid}"}]
        return []
    rid = key.get("rule")
    if rid is not None and source in ("rule_pack", "busy"):
        kinds = serves.get(str(rid)) or ()
        out = []
        for g in _order(pool_goals):
            kind = goal_kind(pool_goals[g])
            if kind in SERVICE_KINDS and kind in kinds:
                out.append({"goal_id": g, "from": FROM_RULE, "rule": str(rid),
                            "why": f"from the rule {rid}, which serves {kind}"})
        if waste_on and "cost" in kinds:
            out.append({"goal_id": WASTE, "from": FROM_RULE, "rule": str(rid),
                        "why": f"from the rule {rid}, which serves cost"})
        return out
    return []


def agent_links(sig: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The links the agent made on a flag: the only ones kept."""
    return [dict(x) for x in sig.get("goals") or []
            if isinstance(x, Mapping) and x.get("from") == AGENT]


def agent_link(goal_id: str, *, who: str, why: str, at: str) -> dict[str, Any]:
    return {"goal_id": str(goal_id), "from": AGENT, "who": str(who), "why": str(why), "at": at}


def add_agent_link(sig: dict[str, Any], link: Mapping[str, Any]) -> bool:
    """Keep an agent's link on a flag record, once per goal. True: added."""
    have = {x.get("goal_id") for x in agent_links(sig)}
    if link.get("goal_id") in have:
        return False
    sig["goals"] = list(sig.get("goals") or []) + [dict(link)]
    return True


def set_links(case: dict[str, Any], ctx: Context) -> None:
    """Write each flag's `goals`: the ones worked out now, then the agent's."""
    for s in case.get("signals") or []:
        pool = str(s.get("pool_id") or case["pool_id"])
        s["goals"] = (worked_out_links(s, ctx.goals.get(pool) or {}, ctx.serves,
                                       waste_on=pool in ctx.waste_on)
                      + agent_links(s))


def _linked(case: Mapping[str, Any]) -> dict[str, list[str]]:
    """goal id -> why each flag of the finding's own pool links it."""
    out: dict[str, list[str]] = {}
    for s in case.get("signals") or []:
        if str(s.get("pool_id") or case["pool_id"]) != str(case["pool_id"]):
            continue
        for x in s.get("goals") or []:
            if isinstance(x, Mapping) and x.get("goal_id"):
                why = str(x.get("why") or "")
                out.setdefault(str(x["goal_id"]), [])
                if why and why not in out[str(x["goal_id"])]:
                    out[str(x["goal_id"])].append(why)
    return out


def _days(case: Mapping[str, Any]) -> list[str]:
    return sorted({str(d) for s in case.get("signals") or [] for d in s.get("days") or []})


def result_on_days(case: Mapping[str, Any], goal_id: str, goal: Mapping[str, Any],
                   ctx: Context) -> str:
    """missed (on any of the finding's days), met (on some, missed on none),
    or not known. A goal with no target is never missed."""
    if not str(goal.get("target") or "").strip():
        return "not known"
    seen = [ctx.results(d).get(str(case["pool_id"]), {}).get(goal_id) for d in _days(case)]
    if "missed" in seen:
        return "missed"
    return "met" if "met" in seen else "not known"


def waste_on_days(case: Mapping[str, Any], ctx: Context) -> str:
    """The waste goal on the finding's days: measured (on any of them) or
    not known. Never met or missed: it has no target."""
    pool = str(case["pool_id"])
    seen = [ctx.waste_result(d, pool) for d in _days(case)]
    return "measured" if "measured" in seen else "not known"


def chosen(case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The owner's choice, if the main goal is one. A goal named before
    goals lived on flags (no `step`) counts as chosen when it opened."""
    g = case.get("goal") or {}
    if g.get("chosen"):
        return dict(g["chosen"])
    if g.get("goal_id") and "step" not in g:
        return {"named_at_open": True}
    return None


def locked_goal(case: Mapping[str, Any]) -> tuple[bool, Optional[str]]:
    """(locked, goal): the main goal is locked while the plan is approved,
    to the goal the plan was drafted for."""
    plan = case.get("plan") or {}
    if not plan.get("approved"):
        return False, None
    if "goal_id" in plan:
        return True, plan.get("goal_id")
    return True, (case.get("goal") or {}).get("goal_id")


def work_out(case: Mapping[str, Any], ctx: Context) -> dict[str, Any]:
    """The finding's main goal: {goal_id, priority, why, step, result,
    chosen, linked}. Reads the flags' `goals` as set_links wrote them."""
    pool = str(case["pool_id"])
    pool_goals = ctx.goals.get(pool) or {}
    old = case.get("goal") or {}
    linked = _linked(case)

    def row(gid: Optional[str], step: Optional[str], *, why: Optional[str] = None,
            pick: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        g = pool_goals.get(str(gid)) if gid else None
        res = result_on_days(case, str(gid), g, ctx) if g is not None else None
        if g is not None:
            pr = _priority(g)
        elif gid == WASTE and pool in ctx.waste_on:
            res = waste_on_days(case, ctx)
            pr = max((_priority(x) for x in pool_goals.values()), default=0) + 1
        else:                       # a goal no longer in objective.yaml keeps its number
            pr = old.get("priority") if gid and gid == old.get("goal_id") else None
        return {"goal_id": gid, "priority": pr, "why": why, "step": step, "result": res,
                "chosen": dict(pick) if pick else None,
                "linked": {k: linked[k] for k in sorted(linked)}}

    pick = chosen(case)
    if pick:
        return row(old.get("goal_id"), "owner", pick=pick)
    locked, gid = locked_goal(case)
    if locked:
        return row(gid, "locked", why="the approved plan was made for this goal")
    service = [g for g in _order(pool_goals) if g in linked
               and goal_kind(pool_goals[g]) != WASTE_LIMIT]
    missed = [g for g in service if result_on_days(case, g, pool_goals[g], ctx) == "missed"]
    if missed:
        return row(missed[0], "missed")
    waste = ([WASTE] if WASTE in linked and pool in ctx.waste_on else []) + [
        g for g in _order(pool_goals) if g in linked and goal_kind(pool_goals[g]) == WASTE_LIMIT]
    if waste:
        return row(waste[0], "waste")
    if service:
        return row(service[0], "not-missed")
    why = old.get("why") if not old.get("goal_id") and old.get("why") else \
        f"no flag links to a goal of pool {pool}"
    out = row(None, None, why=why)
    if not old.get("goal_id") and old.get("no_goal"):
        # The grouping's reason for no goal, and its ending (no_goal, #494).
        out.update(no_goal=old["no_goal"], hides=list(old.get("hides") or []))
    return out


STEP_WORDS = {"owner": "the owner chose it", "locked": "the approved plan was made for it",
              "missed": "a linked goal missed on the finding's days",
              "waste": "a linked waste limit", "not-missed": "a linked goal, not missed"}
#: Step 4 when it picks the waste goal itself.
WASTE_GOAL_WORDS = "the pool's waste goal, linked (no linked goal was missed)"


def words(goal: Mapping[str, Any]) -> str:
    """Why the main goal is this one, in plain words."""
    step = goal.get("step")
    if step == "owner" and (goal.get("chosen") or {}).get("named_at_open"):
        return "named when the finding opened"
    if step == "waste" and goal.get("goal_id") == WASTE:
        return WASTE_GOAL_WORDS
    text = STEP_WORDS.get(str(step), "")
    if step == "not-missed" and goal.get("result") == "not known":
        text += " (its result is not known)"
    return text


def refresh(case: dict[str, Any], ctx: Context, *, what: str, who: str = "ascender",
            source: str = "tick", at: Optional[str] = None,
            event: bool = True) -> Optional[dict[str, Any]]:
    """Set the flags' links and the main goal on `case` (the caller saves
    it). Returns the `goal-changed` event when the main goal changed (and
    `event`), else None. `what`: what made the change."""
    old = case.get("goal") or {}
    set_links(case, ctx)
    new = work_out(case, ctx)
    case["goal"] = new
    if not event or new.get("goal_id") == old.get("goal_id"):
        return None
    at = at or ledger.now_text()
    detail = {"from": old.get("goal_id"), "to": new.get("goal_id"), "step": new.get("step"),
              "what": what}
    return ledger.make(CHANGED, who=who, source=source, cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"], detail=detail,
                       key=[old.get("goal_id"), new.get("goal_id"), new.get("step"), what, at],
                       at=at)


def refresh_open(workspace: Path, *, at: Optional[str] = None,
                 queue: Optional[Any] = None, pools: Optional[Any] = None,
                 what: str = "the tick", who: str = "ascender",
                 source: str = "tick") -> list[str]:
    """The tick's part: refresh every finding in progress (only those of
    `pools`, when given: `objective change approve` names the pools whose
    goals changed). Saves only what changed. Returns a line per change of
    main goal."""
    from ascender.cases import store
    ws = Path(workspace)
    q = queue or store.LocalWorkQueue(ws)
    ctx = Context(ws)
    keep = None if pools is None else {str(p) for p in pools}
    out = []
    for case in q.open_cases():
        if keep is not None and str(case.get("pool_id")) not in keep:
            continue
        before = dict(case.get("goal") or {}), [s.get("goals") for s in case["signals"]]
        ev = refresh(case, ctx, what=what, who=who, source=source, at=at)
        if (case["goal"], [s.get("goals") for s in case["signals"]]) == before:
            continue
        q.save(case)
        if ev is not None:
            q.add_events(case["case_id"], [ev])
            out.append(f"{case['case_id']}: main goal {ev['detail']['from'] or 'none'} -> "
                       f"{ev['detail']['to'] or 'none'}"
                       + (f": {words(case['goal'])}" if case["goal"].get("goal_id") else ""))
    return out


def stale_plan(case: Mapping[str, Any]) -> Optional[str]:
    """Why a plan may not be approved now: it was drafted for another main
    goal. None: fine (or a plan recorded before plans kept their goal)."""
    plan = case.get("plan") or {}
    if "goal_id" not in plan:
        return None
    now = (case.get("goal") or {}).get("goal_id")
    if plan.get("goal_id") == now:
        return None
    return (f"the plan was drafted for goal {plan.get('goal_id') or 'none'}, but the "
            f"finding's main goal is now {now or 'none'}; draft the plan again")
