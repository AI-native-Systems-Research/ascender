"""Findings with no goal, and waste flags when waste is not on (#406, phase 6: #494).

**Two reasons.** A group of flags that links no goal must say why, in
`no_goal`, and the default text "not linked to a goal yet" is refused
(`group.validate`). Each reason has its own ending:

    monitoring-gap  something can't be seen. The ending is "fix the
                    monitoring", naming the goals it hides (`hides`). No
                    simulation: the simulator exit refuses it
    no-effect       nothing the owner cares about is touched. One inbox
                    question (`no-effect`): pick a goal, add one, or close
                    the finding

A group needs no reason when one of its flags links a goal (from its key,
its rule's `serves`, or the agent), when the pool's waste is `on` and a
flag is about waste, or when every flag is traffic growth: a growth
finding goes on with its "load xk" lead.

**Waste flags.** A flag is about waste when it is an open headroom entry,
a role's room flag (room at its busiest time, ascender/room.py), or a
rule's flag whose rule serves `cost`. It links only to waste when no
service goal of the pool comes from it too. In a pool whose waste is not
on:

    waste: off      such a flag opens no finding. The tick records it like
                    a watch-only flag (`triage`), and drops any that still
                    wait from signals/pending.json
    no waste key    one inbox question per pool (`waste-goal`): is waste a
                    goal for this pool? It lists the flags, and they wait
                    for it: `group.draft` leaves them out and
                    `group.validate` refuses them. The answer drafts an
                    `ascender objective change` that sets the key, so it
                    still needs the owner's yes with the short code. Once
                    the pool has a key the question closes itself. It is
                    asked only when objective.yaml is confirmed (a change
                    can't be drafted before), and not again while an
                    answer's draft waits. Once a later objective change is
                    approved or rejected, that draft is out of date or
                    turned down: with still no key, it is asked again

The owner's answers to both questions are in ascender/cases/no_goal_answers.py:
the tick imports this module, and must not reach the code those answers
call (tests/test_phase3_tick_safety.py).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from ascender import inbox, ledger, waste_key
from ascender.cases import main_goal

#: The text `group.draft` once wrote for a flag with no goal. Refused now.
DEFAULT_WHY = "not linked to a goal yet"
MONITORING_GAP, NO_EFFECT = "monitoring-gap", "no-effect"
REASONS = (MONITORING_GAP, NO_EFFECT)
#: The inbox kinds this module writes and answers.
NO_EFFECT_KIND = NO_EFFECT
WASTE_KIND = "waste-goal"
KINDS = (NO_EFFECT_KIND, WASTE_KIND)
NO_EFFECT_CHOICES = (
    {"choice": "goal", "means": "it is about one of the pool's goals: name it in `value:`"},
    {"choice": "add-goal", "means": "it is about a goal the pool does not have yet: add it "
     "with `ascender objective change`, then name it with `ascender case goal`"},
    {"choice": "close", "means": "nothing to do: close the finding"})
WASTE_CHOICES = (
    {"choice": "yes", "means": "waste is a goal for this pool: draft waste: on"},
    {"choice": "no", "means": "waste is not a goal for this pool: draft waste: off; its "
     "waste flags open no finding"})


# --------------------------------------------------------------------------- #
# Which flags are about waste
# --------------------------------------------------------------------------- #


def _objective(workspace: Path) -> Mapping[str, Any]:
    """objective.yaml, or {} when it is missing or can't be read."""
    p = Path(workspace) / "objective.yaml"
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else None
    except (OSError, ValueError, yaml.YAMLError):
        doc = None
    return doc if isinstance(doc, Mapping) else {}


def pool_waste(workspace: Path) -> dict[str, Optional[str]]:
    """pool -> its waste state ("on", "off"), or None with no key, for each
    pool objective.yaml names."""
    pools = _objective(workspace).get("pools")
    out: dict[str, Optional[str]] = {}
    for pid, pool in (pools or {}).items() if isinstance(pools, Mapping) else ():
        w = waste_key.waste(pool)
        out[str(pid)] = w["state"] if w else None
    return out


def _source(sig: Mapping[str, Any]) -> Optional[str]:
    return sig.get("source") or (sig.get("key") or {}).get("source")


def about_waste(sig: Mapping[str, Any], serves: Mapping[str, tuple[str, ...]]) -> bool:
    """An open headroom entry, a role's room flag, or a rule's flag whose
    rule serves cost."""
    key = sig.get("key") or {}
    source = _source(sig)
    if source in ("headroom", "room"):
        return sig.get("level") == "open"
    if source in ("rule_pack", "busy") and key.get("rule") is not None \
            and key.get("goal") is None:
        return "cost" in (serves.get(str(key["rule"])) or ())
    return False


def monitoring_gap(sig: Mapping[str, Any], serves: Mapping[str, tuple[str, ...]]) -> bool:
    """A dark headroom entry, or a rule's flag whose rule serves only
    telemetry: something Ascender can't see."""
    key = sig.get("key") or {}
    source = _source(sig)
    if source == "headroom":
        return sig.get("level") == "dark"
    if source in ("rule_pack", "busy") and key.get("rule") is not None:
        kinds = set(serves.get(str(key["rule"])) or ())
        return bool(kinds) and kinds <= {"telemetry"}
    return False


def waste_only(sig: Mapping[str, Any], ctx: main_goal.Context) -> bool:
    """About waste, and no service goal of its pool comes from it."""
    pool = str(sig.get("pool_id") or "")
    return about_waste(sig, ctx.serves) and not main_goal.worked_out_links(
        sig, ctx.goals.get(pool) or {}, ctx.serves)


def _growth(sig: Mapping[str, Any]) -> bool:
    from ascender.sim import growth
    return growth.is_growth(sig)


def needs_reason(sigs: Iterable[Mapping[str, Any]], pool: str, ctx: main_goal.Context,
                 waste: Mapping[str, Optional[str]]) -> bool:
    """Whether a group of these flags of `pool`, with no goal named, must
    give a reason (monitoring-gap or no-effect)."""
    sigs = list(sigs)
    if sigs and all(_growth(s) for s in sigs):
        return False
    pool_goals = ctx.goals.get(str(pool)) or {}
    for s in sigs:
        if main_goal.worked_out_links(s, pool_goals, ctx.serves) or main_goal.agent_links(s):
            return False
        if waste.get(str(pool)) == waste_key.WASTE_ON and about_waste(s, ctx.serves):
            return False
    return True


def draft_reason(sig: Mapping[str, Any], ctx: main_goal.Context,
                 waste: Mapping[str, Optional[str]]) -> dict[str, Any]:
    """The draft's goal fields for one flag that names no goal itself:
    `goal_why`, and `no_goal` and `hides` when it needs a reason. Read
    from the flag's links only; nothing is judged."""
    pool = str(sig["pool_id"])
    if not needs_reason([sig], pool, ctx, waste):
        if _growth(sig):
            why = "traffic growth: the finding goes on with its \"load xk\" lead"
        elif about_waste(sig, ctx.serves) and waste.get(pool) == waste_key.WASTE_ON:
            why = f"about waste, a goal of pool {pool}"
        else:
            why = None
        return {"goal_why": why, "no_goal": None, "hides": []}
    if monitoring_gap(sig, ctx.serves):
        return {"goal_why": "the flag is about something Ascender can't see",
                "no_goal": MONITORING_GAP, "hides": []}
    return {"goal_why": f"no flag links to a goal of pool {pool}", "no_goal": NO_EFFECT,
            "hides": []}


def joined_reason(groups: Iterable[Mapping[str, Any]], who: str) -> dict[str, Any]:
    """The goal fields of one group made of these drafted ones, none of
    which links a goal. One monitoring gap among them makes it a monitoring
    gap: no simulation can test what Ascender can't see."""
    groups = list(groups)
    hides = sorted({str(h) for g in groups for h in g.get("hides") or []})
    if any(g.get("no_goal") == MONITORING_GAP for g in groups):
        return {"goal_why": f"{who} grouped them, and a flag is about something Ascender "
                            "can't see", "no_goal": MONITORING_GAP, "hides": hides}
    return {"goal_why": f"{who} grouped them, and no flag links to a goal of pool "
                        f"{groups[0]['pool']}", "no_goal": NO_EFFECT, "hides": []}


def problems(g: Mapping[str, Any], w: str, pool_goals: Iterable[str]) -> list[str]:
    """Problems with a group's reason for naming no goal."""
    errs = []
    why = " ".join(str(g.get("goal_why") or "").split())
    if not why:
        errs.append(f"{w}: name the goal it affects (goal), or say why none (goal_why)")
    elif why.lower() == DEFAULT_WHY:
        errs.append(f"{w}.goal_why {DEFAULT_WHY!r} is not a reason: name the goal it affects "
                    "(goal), or say why none")
    if g.get("no_goal") not in REASONS:
        errs.append(f"{w}.no_goal: with no goal, say which: {MONITORING_GAP} (something "
                    f"can't be seen) or {NO_EFFECT} (nothing the owner cares about is "
                    "touched)")
    hides = g.get("hides")
    if hides is not None and not isinstance(hides, list):
        errs.append(f"{w}.hides: a list of the goals the gap hides")
    elif hides:
        if g.get("no_goal") != MONITORING_GAP:
            errs.append(f"{w}.hides: only a {MONITORING_GAP} hides goals")
        have = set(pool_goals)
        for h in hides:
            if str(h) not in have:
                errs.append(f"{w}.hides: {h!r} is not a goal of pool {g.get('pool')!r}")
    return errs


def ending_words(goal: Mapping[str, Any]) -> Optional[str]:
    """The ending of a finding with no main goal, in plain words, or None."""
    if goal.get("goal_id"):
        return None
    reason = goal.get("no_goal")
    if reason == MONITORING_GAP:
        hides = [str(h) for h in goal.get("hides") or []]
        return ("a monitoring gap: fix the monitoring. "
                + (f"It hides the goals {', '.join(hides)}." if hides
                   else "It names no goal it hides.")
                + " No simulation is run for it.")
    if reason == NO_EFFECT:
        return ("nothing the owner cares about is touched: one question asks the owner to "
                "pick a goal, add one, or close it.")
    return None


def simulator_problem(case: Mapping[str, Any]) -> Optional[str]:
    """Why the simulator exit is refused for a monitoring gap, or None."""
    goal = case.get("goal") or {}
    if goal.get("goal_id") or goal.get("no_goal") != MONITORING_GAP:
        return None
    hides = [str(h) for h in goal.get("hides") or []]
    return (f"finding {case['case_id']} is a monitoring gap: fix the monitoring first"
            + (f" (it hides the goals {', '.join(hides)})" if hides else "")
            + "; no simulation is run for it")


# --------------------------------------------------------------------------- #
# The no-effect question
# --------------------------------------------------------------------------- #


def ask_no_effect(workspace: Path, case: Mapping[str, Any], *, day: str,
                  goals: Iterable[str], at: Optional[str] = None) -> Optional[Path]:
    """One question for a finding opened with the reason no-effect and no
    main goal. None when the finding has a main goal or another reason."""
    goal = case.get("goal") or {}
    if goal.get("goal_id") or goal.get("no_goal") != NO_EFFECT:
        return None
    have = sorted(str(g) for g in goals)
    path, _ = inbox.write_item(
        workspace, day=day, kind=NO_EFFECT_KIND, key=[case["case_id"]],
        title=f"No goal: {case['title']}",
        body=(f"Finding `{case['case_id']}` (pool `{case['pool_id']}`) links to no goal of "
              f"the pool: {goal.get('why') or 'no flag links to a goal'}. Nothing you care "
              "about seems touched, so Ascender does not test it.\n\n"
              + (f"The pool's goals: {', '.join(have)}.\n\n" if have else
                 "The pool has no goals in objective.yaml.\n\n")
              + "Pick one of them (`goal`, with its id in `value:`), add a goal it is about "
              "(`add-goal`), or close the finding (`close`)."),
        choices=list(NO_EFFECT_CHOICES), cluster_id=case["cluster_id"],
        pool_id=case["pool_id"], case_id=case["case_id"], at=at,
        refs=[f"cases/{case['case_id']}/case.json"])
    return path


# --------------------------------------------------------------------------- #
# The per-pool waste question
# --------------------------------------------------------------------------- #


#: The events after which an earlier drafted change no longer waits: it was
#: approved or rejected itself, or another approved one made it out of date
#: (ascender/objective_change.py, which the tick must not import).
_DECIDED = ("objective-changed", "objective-change-rejected")
#: How `settle_waste_questions` starts the result of a question it ended.
_NOT_NEEDED = "not needed: "


def waste_question(workspace: Path, pool: str) -> Optional[dict[str, Any]]:
    """The pool's waste question that still stands, in any state: open,
    answered, or acted on (its drafted objective change waits for the
    owner's yes). Not one the tick ended because the pool had a key, nor
    one acted on before the newest decided objective change (_DECIDED): its
    draft no longer waits, so a pool still with no key may be asked again."""
    ws = Path(workspace)
    done = inbox.handled(ws)
    decided = max((str(e.get("at") or "") for e in ledger.read(ledger.workspace_events(ws))
                   if e.get("kind") in _DECIDED), default="")
    for it in inbox.walk(ws):
        if it.get("kind") != WASTE_KIND or str(it.get("pool_id")) != str(pool):
            continue
        row = done.get(str(it["item_id"]))
        if row is None or not (str(row.get("result") or "").startswith(_NOT_NEEDED)
                               or str(row.get("at") or "") <= decided):
            return it
    return None


def _confirmed(workspace: Path) -> bool:
    """Whether objective.yaml is confirmed, so a change to it can be drafted."""
    return _objective(workspace).get("status") == "confirmed"


def waste_wait_words(workspace: Path, pool: str) -> str:
    """What the pool's waste flags wait for now, in plain words."""
    q = waste_question(workspace, pool)
    if q is None:
        return ("the next tick asks it" if _confirmed(workspace) else
                "it is asked once objective.yaml is confirmed")
    if q["state"] == "handled":
        return f"{q['item_id']} is answered; its objective change waits for the owner's yes"
    return str(q["item_id"])


def ask_waste(workspace: Path, *, pool: str, cluster_id: str, day: str,
              sigs: Iterable[Mapping[str, Any]], at: Optional[str] = None) -> Optional[Path]:
    """One question per pool: is waste a goal here? Not written while one
    still stands (waste_question), nor before objective.yaml is confirmed:
    its answer drafts an objective change, which needs a confirmed file.
    The flags it lists, and any later ones, wait for it."""
    if not _confirmed(workspace) or waste_question(workspace, pool) is not None:
        return None
    lines = "\n".join(f"- `{s['fingerprint']}` {s.get('key_text') or s.get('what')}"
                      for s in sorted(sigs, key=lambda s: s["fingerprint"]))
    path, _ = inbox.write_item(
        workspace, day=day, kind=WASTE_KIND, key=[str(pool)],
        title=f"Is waste a goal for pool {pool}?",
        body=(f"These flags of pool `{pool}` are about waste (servers or work that are not "
              f"needed), and nobody has said yet whether waste is a goal for the pool:\n\n"
              f"{lines}\n\nThey wait in signals/pending.json for your answer, and so do later "
              "ones. `yes` drafts waste: on for the pool, `no` drafts waste: off (its waste "
              "flags then open no finding). Either way it is an `ascender objective change` "
              "draft, so it changes objective.yaml only after your yes with its short code."),
        choices=list(WASTE_CHOICES), cluster_id=cluster_id, pool_id=str(pool), at=at)
    return path


def settle_waste_questions(workspace: Path, *, by: str,
                           waste: Optional[Mapping[str, Optional[str]]] = None) -> list[str]:
    """Mark handled each open waste question whose pool has a waste key
    now. An item the owner wrote an answer file for is left for `inbox
    apply`."""
    ws = Path(workspace)
    waste = pool_waste(ws) if waste is None else waste
    out = []
    for it in inbox.walk(ws):
        if it["state"] != "open" or it.get("kind") != WASTE_KIND:
            continue
        state = waste.get(str(it.get("pool_id")))
        if state is None:
            continue
        result = f"{_NOT_NEEDED}pool {it.get('pool_id')}'s waste is {state} now"
        inbox.mark_handled(ws, str(it["item_id"]), by=by, result=result, answer_digest=None)
        out.append(f"{it['item_id']}: {result}")
    return out
