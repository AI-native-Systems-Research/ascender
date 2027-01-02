"""Follow-up: did the shipped change really help? (plan Phase 6)

When the owner says a hand-off shipped (ascender.cases.action), the case
moves to Follow-up with a due date about a week later. On the first tick of
a day on or after that date, `check` compares the stored goal checks
(`snapshots/<day>/verdict/goals.json`) before and after the change:

    before   the median of the goal's value over the 7 days before the day
             it shipped
    after    the median over the days after it shipped, up to the due day

**The gain.** The plan may name its machine check in the case ledger
block (`gain_check`):

    gain_check:
      goal: ttft-p95          # one of the pool's goals in objective.yaml
      change: "-10%"          # the predicted change: relative (%) or in the
                              # goal's own unit ("-0.2")
      holds_if: "-5%"         # optional; half the predicted change if not given

The gain held when the value moved the predicted way by at least
`holds_if`. Without `gain_check`, or without stored values on both sides,
the gain is "not known" (never "held").

**A waste entry.** When the pool's waste is on, `gain_check` may name the
goal `waste` and one of its entries (#491):

    gain_check:
      goal: waste
      entry: HL-002           # the headroom entry the change lowers
      unit: effective_pods    # needed only when the entry has more than one figure
      change: "-50%"          # lower is better, so the change is negative

Its values are read from `verdict/waste.json`: the entry's figure on each
day the result is `measured`. A day the entry was not measured (held back,
not seen, skipped, not listed), or whose data the tool did not trust, has
no value. The pool's service goals are still checked as side effects.

**Side effects.** Every other goal of the case's pool, and every goal of
each pool the verdict named as sharing nodes (`shares_with`), is compared
the same way. A goal is worse when it went from met to missed, or moved
the wrong way by more than 10% of its old value. A pool whose namespace
was not collected (`shares_with.not_known`), or a goal with no values, is
"not known".

**What then.**

    held        the gain held, no side effect is worse and none is unknown:
                the case closes (`shipped`)
    not held    the gain did not hold, or a side effect is worse: a new case
                opens, linked both ways, and this one closes (`shipped`)
    can't tell  anything "not known": an inbox item (kind `follow-up`) asks
                the owner: held, not-held, or check-again (with a day)

The tick is the clock; the check is safe to run twice. What was measured
goes into the case (`measured_gain.production`, `side_effects_seen`,
`follow_up`) and a `follow-up` event. When the prediction check of a
simulator run (ascender/sim/prediction.py) already wrote
`measured_gain.production` in this round, that record stays, and this
check's own measure is in `follow_up.measured` and its event. An earlier
round's record (the finding reopened) is written over.
"""
from __future__ import annotations

import re
import statistics
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import goals as goalmod, inbox, ledger, waste as wastemod
from ascender.cases import ended_cards, store

BEFORE_DAYS = 7
#: The share of the predicted change that must show, when `holds_if` is not given.
HOLD_SHARE = 0.5
#: A side-effect goal moved the wrong way by more than this share of its old value.
SIDE_TOLERANCE = 0.10
JUDGE = ("held", "not-held", "check-again")
JUDGE_CHOICES = [
    {"choice": "held", "means": "the change helped and nothing got worse: mark the finding "
                                "done"},
    {"choice": "not-held", "means": "it did not help, or made something worse: open a new "
                                    "finding linked to this one, and mark this one done"},
    {"choice": "check-again", "means": "wait for more days: give the day as "
                                       "`value: YYYY-MM-DD`"}]
_CHANGE = re.compile(r"^\s*([+-])\s*(\d+(?:\.\d+)?)\s*(%)?\s*$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: measured_gain.production written by the prediction check (#209, phase 8;
#: ascender/sim/prediction.py). The due-day check never writes over it.
PREDICTION_SOURCE = "prediction-check"


def _prediction_record(case: Mapping[str, Any]) -> bool:
    """Whether measured_gain.production is this round's prediction check's
    record. measured_gain is not set aside when a finding reopens, but its
    prediction is (stages.ROUND_FIELDS): a record whose check is not the
    finding's prediction now is an earlier round's, and is written over."""
    kept = (case.get("measured_gain") or {}).get("production")
    if not (isinstance(kept, Mapping) and kept.get("source") == PREDICTION_SOURCE):
        return False
    chk = ((case.get("prediction") or {}).get("check") or {}).get("check_id")
    return bool(chk) and kept.get("check_id") == chk


class FollowUpError(store.CaseError):
    pass


def _q(ws: Path) -> store.LocalWorkQueue:
    return store.LocalWorkQueue(ws)


def _at_follow_up(case: Mapping[str, Any]) -> None:
    if case["status"] != "open":
        raise FollowUpError(f"{case['case_id']} is done "
                            f"({(case.get('closed') or {}).get('as')})")
    if case.get("waiting") == store.PAUSED_STALE:
        raise FollowUpError(f"{case['case_id']} is paused as stale; the owner chooses first")
    if case["stage"] != "follow-up":
        raise FollowUpError(f"{case['case_id']} is at {case['stage']}, not follow-up")


# --------------------------------------------------------------------------- #
# The plan's gain check
# --------------------------------------------------------------------------- #


def parse_change(text: Any) -> tuple[str, float]:
    """("rel", -0.10) for "-10%"; ("abs", -0.2) for "-0.2". A sign is needed."""
    m = _CHANGE.match(str(text if text is not None else ""))
    if not m:
        raise FollowUpError(f"change {text!r}: a sign and a number, like \"-10%\" or \"+0.5\"")
    v = float(m.group(2)) * (-1 if m.group(1) == "-" else 1)
    if v == 0:
        raise FollowUpError(f"change {text!r}: a predicted change of zero is no gain")
    return ("rel", v / 100.0) if m.group(3) else ("abs", v)


def check_fields(gc: Any) -> list[str]:
    """Errors in a plan's `gain_check` (none when it is not given)."""
    if gc is None:
        return []
    if not isinstance(gc, Mapping):
        return ["gain_check: a mapping with goal and change"]
    errs = []
    goal = str(gc.get("goal") or "").strip()
    if not goal:
        errs.append("gain_check.goal: the goal it moves")
    if goal == wastemod.GOAL_ID:
        if not str(gc.get("entry") or "").strip():
            errs.append("gain_check.entry: the waste entry it lowers, like HL-002")
    elif gc.get("entry") is not None or gc.get("unit") is not None:
        errs.append("gain_check.entry and unit: only for the goal waste")
    try:
        kind, v = parse_change(gc.get("change"))
    except FollowUpError as exc:
        return errs + [f"gain_check.{exc}"]
    if goal == wastemod.GOAL_ID and v > 0:
        errs.append("gain_check.change: lower waste is better, so the change is negative")
    if gc.get("holds_if") is not None:
        try:
            k2, h = parse_change(gc["holds_if"])
        except FollowUpError as exc:
            return errs + [f"gain_check.holds_if: {exc}"]
        if k2 != kind or (h > 0) != (v > 0):
            errs.append("gain_check.holds_if: the same kind (% or not) and sign as change")
    return errs


def gain_check_of(case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    gc = (((case.get("plan") or {}).get("fields")) or {}).get("gain_check")
    if not gc or check_fields(gc):
        return None
    kind, v = parse_change(gc["change"])
    if gc.get("holds_if") is not None:
        holds = str(gc["holds_if"]).strip()
    else:
        h = v * HOLD_SHARE
        holds = (f"{h * 100:+g}%" if kind == "rel" else f"{h:+g}")
    out = {"goal": str(gc["goal"]), "change": str(gc["change"]).strip(), "holds_if": holds}
    if out["goal"] == wastemod.GOAL_ID:
        out["entry"] = str(gc["entry"]).strip()
        if gc.get("unit") is not None:
            out["unit"] = str(gc["unit"]).strip()
    return out


def gain_label(gc: Mapping[str, Any]) -> str:
    """How a gain_check's goal is named: `ttft-p95`, or `waste HL-002`."""
    return f"{gc['goal']} {gc['entry']}" if gc.get("entry") else str(gc["goal"])


# --------------------------------------------------------------------------- #
# Measuring
# --------------------------------------------------------------------------- #


def _days(first: date, last: date) -> list[str]:
    out, d = [], first
    while d <= last:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _rows(ws: Path, day: str, pool_id: str) -> Optional[list[Mapping[str, Any]]]:
    doc = goalmod.read(ws, day)
    if doc is None:
        return None
    return list(((doc.get("pools") or {}).get(pool_id) or {}).get("goals") or [])


#: Each unit a goal's stored value can be in (goals._in_unit): its kind, and
#: how many of the kind's base unit (seconds, or a share) one of it is.
_UNITS = {"s": ("time", 1.0), "ms": ("time", 0.001), "%": ("share", 0.01), "": ("share", 1.0)}


def _unit_of(row: Mapping[str, Any]) -> Optional[str]:
    """The unit a stored value is in: the row's own `unit`, or else (an
    older goal check) the unit its target names."""
    if row.get("unit") is not None:
        return str(row["unit"])
    try:
        return goalmod.parse_target(row.get("target"))[2] or ""
    except goalmod.GoalError:
        return None


def _in(value: float, have: Optional[str], want: Optional[str]) -> Optional[float]:
    """The value in `want`'s unit, or None when the two can't be compared
    (a time and a share, or a unit not known here)."""
    if have == want:
        return value
    a, b = _UNITS.get(str(have)), _UNITS.get(str(want))
    if a is None or b is None or a[0] != b[0]:
        return None
    return value * a[1] / b[1]


def _window(ws: Path, days: list[str], pool_id: str, goal_id: str,
            unit: Optional[str] = None) -> dict[str, Any]:
    """The goal's stored values over `days`, each in one unit: `unit`, or
    else the newest day's. The owner may write a target in s one week and in
    ms the next (`< 2 s`, `< 2000 ms`), and each day's value is stored in its
    target's unit, so the numbers are not compared as they are."""
    found, missing = [], []
    target = None
    for d in days:
        rows = _rows(ws, d, pool_id)
        row = next((r for r in rows or [] if r.get("id") == goal_id), None)
        if row is None or row.get("result") not in ("met", "missed") \
                or not isinstance(row.get("value"), (int, float)):
            missing.append(d)
            continue
        found.append((d, row))
    if unit is None and found:
        unit = _unit_of(found[-1][1])
    vals, results = [], []
    for d, row in found:
        v = _in(float(row["value"]), _unit_of(row), unit)
        if v is None:
            missing.append(d)
            continue
        target = row.get("target")
        vals.append(v)
        results.append(row["result"])
    return {"days": [d for d in days if d not in missing], "missing": sorted(missing),
            "median": statistics.median(vals) if vals else None, "target": target,
            "unit": unit, "met_days": results.count("met"),
            "missed_days": results.count("missed")}


def _waste_figures(ws: Path, day: str, pool_id: str, entry: str
                   ) -> Optional[dict[str, float]]:
    """The waste entry's figures that day ({unit: value}), or None when the
    day has none: no measured waste, data the tool did not trust, or the
    entry not measured."""
    try:
        doc = wastemod.read(ws, day)
    except (OSError, ValueError):
        return None
    row = ((doc or {}).get("pools") or {}).get(pool_id)
    if not isinstance(row, Mapping) or row.get("result") != wastemod.MEASURED \
            or row.get("data_trust"):
        return None
    e = next((e for e in row.get("entries") or [] if e.get("entry_id") == entry), None)
    figs = {str(u): float(f["value"]) for u, f in ((e or {}).get("figures") or {}).items()
            if isinstance(f, Mapping) and isinstance(f.get("value"), (int, float))}
    return figs or None


def _waste_window(ws: Path, days: list[str], pool_id: str, entry: str,
                  unit: Optional[str] = None) -> dict[str, Any]:
    """The waste entry's figures over `days`, in one unit: `unit`, or else
    the newest day's, when the entry has one figure that day. The same shape
    as `_window`; waste is never met or missed, so it has no target."""
    found = [(d, f) for d in days
             if (f := _waste_figures(ws, d, pool_id, entry)) is not None]
    if unit is None and found and len(found[-1][1]) == 1:
        unit = next(iter(found[-1][1]))
    vals = [f[unit] for _d, f in found if unit in f]
    kept = [d for d, f in found if unit in f]
    return {"days": kept, "missing": [d for d in days if d not in kept],
            "median": statistics.median(vals) if vals else None, "target": None,
            "unit": unit, "met_days": 0, "missed_days": 0,
            "units_seen": sorted({u for _d, f in found for u in f})}


def _lower_is_better(target: Any) -> Optional[bool]:
    try:
        op, _t, _u = goalmod.parse_target(target)
    except goalmod.GoalError:
        return None
    return True if op in ("<", "<=") else False if op in (">", ">=") else None


def _meets(value: float, target: Any) -> Optional[bool]:
    try:
        op, t, _u = goalmod.parse_target(target)
    except goalmod.GoalError:
        return None
    return goalmod._meets(value, op, t)


def compare(ws: Path, pool_id: str, goal_id: str, shipped: str, due: str,
            entry: Optional[str] = None, unit: Optional[str] = None) -> dict[str, Any]:
    """The goal's median before and after the change. For the goal `waste`,
    `entry` names the waste entry (and `unit` its figure, when it has more
    than one), read from verdict/waste.json."""
    s, e = date.fromisoformat(shipped), date.fromisoformat(due)
    after_days = _days(s + timedelta(days=1), e)
    before_days = _days(s - timedelta(days=BEFORE_DAYS), s - timedelta(days=1))
    # The days before are read in the unit of the days after, so the two
    # medians and the target are in one unit.
    if goal_id == wastemod.GOAL_ID and entry:
        after = _waste_window(ws, after_days, pool_id, entry, unit)
        before = _waste_window(ws, before_days, pool_id, entry, after["unit"])
        name = f"waste entry {entry}" + (f" ({after['unit']})" if after["unit"] else "")
    else:
        after = _window(ws, after_days, pool_id, goal_id)
        before = _window(ws, before_days, pool_id, goal_id, unit=after["unit"])
        name = goal_id
    out = {"pool_id": pool_id, "goal": goal_id, "before": before, "after": after,
           "target": after["target"] or before["target"]}
    if entry is not None:
        out["entry"] = entry
    if before["median"] is None or after["median"] is None:
        side = "before" if before["median"] is None else "after"
        why = f"no stored value of {name} on pool {pool_id} {side} the change"
        units = after.get("units_seen")
        if goal_id == wastemod.GOAL_ID and after["unit"] is None and units \
                and len(units) > 1:
            why += (f": the entry has more than one figure ({', '.join(units)}), so "
                    "gain_check.unit must name one")
        out.update(change=None, rel_change=None, why=why)
        return out
    b, a = before["median"], after["median"]
    out["change"] = a - b
    out["rel_change"] = (a - b) / abs(b) if b != 0 else None
    return out


def gain_result(cmp: Mapping[str, Any], gc: Mapping[str, Any]) -> tuple[Optional[bool], str]:
    if cmp.get("change") is None:
        return None, cmp.get("why") or "not measured"
    kind, _pred = parse_change(gc["change"])
    _k, need = parse_change(gc["holds_if"])
    got = cmp["rel_change"] if kind == "rel" else cmp["change"]
    if got is None:
        return None, "the value before the change was zero, so a share of it can't tell"
    shown = f"{got * 100:+.1f}%" if kind == "rel" else f"{got:+.4g}"
    ok = got <= need if need < 0 else got >= need
    return ok, (f"{gain_label(gc)} moved {shown} (predicted {gc['change']}, held at "
                f"{gc['holds_if']} or better)")


def side_result(cmp: Mapping[str, Any]) -> tuple[str, str]:
    """("ok" | "worse" | "not known", why)."""
    if cmp.get("change") is None:
        return "not known", cmp.get("why") or "not measured"
    b, a, tgt = cmp["before"]["median"], cmp["after"]["median"], cmp["target"]
    was, now = _meets(b, tgt), _meets(a, tgt)
    if was is True and now is False:
        return "worse", f"{cmp['goal']} went from met to missed ({b:.4g} to {a:.4g}, {tgt})"
    lower = _lower_is_better(tgt)
    if lower is None:
        return ("ok" if now is not False else "not known",
                f"{cmp['goal']}: {b:.4g} to {a:.4g}, no better direction known")
    if cmp["rel_change"] is None:
        return "not known", f"{cmp['goal']}: the value before was zero"
    wrong = cmp["rel_change"] if lower else -cmp["rel_change"]
    if wrong > SIDE_TOLERANCE:
        return "worse", (f"{cmp['goal']} moved the wrong way by {wrong * 100:.1f}% "
                         f"({b:.4g} to {a:.4g})")
    return "ok", f"{cmp['goal']}: {b:.4g} to {a:.4g}"


def _shares(ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    import json
    v = case.get("verdict") or {}
    p = Path(ws) / v["file"] if v.get("file") else None
    if p is not None and p.is_file():
        sw = json.loads(p.read_text(encoding="utf-8")).get("shares_with")
        if sw:
            return sw
    return (case.get("plan") or {}).get("shared") or {"shares": [], "not_known": []}


def _pool_goals(ws: Path, pool_id: str, days: list[str]) -> list[str]:
    ids: list[str] = []
    for d in days:
        for r in _rows(ws, d, pool_id) or []:
            if r.get("id") and r["id"] not in ids:
                ids.append(str(r["id"]))
    return ids


def measure(ws: Path, case: Mapping[str, Any], shipped: str, due: str) -> dict[str, Any]:
    ws = Path(ws)
    gc = gain_check_of(case)
    s = date.fromisoformat(shipped)
    span = _days(s - timedelta(days=BEFORE_DAYS), date.fromisoformat(due))
    out: dict[str, Any] = {"shipped": shipped, "due": due, "gain_check": gc,
                           "predicted_gain": case.get("predicted_gain")}
    if gc is None:
        out["gain"] = {"held": None, "why": "the plan gives no gain_check, so the gain is not "
                                            "measured by itself"}
    else:
        cmp = compare(ws, case["pool_id"], gc["goal"], shipped, due,
                      entry=gc.get("entry"), unit=gc.get("unit"))
        held, why = gain_result(cmp, gc)
        out["gain"] = {"held": held, "why": why, "measure": cmp}
    pools = [case["pool_id"]] + [str(p) for p in case.get("also_pools") or []]
    sw = _shares(ws, case)
    for x in sw.get("shares") or []:
        if x["pool_id"] not in pools:
            pools.append(x["pool_id"])
    sides = []
    for pid in pools:
        for gid in _pool_goals(ws, pid, span):
            if gc is not None and pid == case["pool_id"] and gid == gc["goal"]:
                continue
            cmp = compare(ws, pid, gid, shipped, due)
            res, why = side_result(cmp)
            sides.append({"pool_id": pid, "goal": gid, "result": res, "why": why,
                          "before": cmp["before"]["median"], "after": cmp["after"]["median"]})
    for x in sw.get("not_known") or []:
        if x["pool_id"] != case["pool_id"]:
            sides.append({"pool_id": x["pool_id"], "goal": None, "result": "not known",
                          "why": f"not known whether it shares nodes: {x.get('why')}"})
    out["side_effects"] = sides
    held = out["gain"]["held"]
    worse = [x for x in sides if x["result"] == "worse"]
    unknown = [x for x in sides if x["result"] == "not known"]
    if held is False or worse:
        out["outcome"] = "not-held"
    elif held is True and not unknown:
        out["outcome"] = "held"
    else:
        out["outcome"] = "cant-tell"
    return out


def lines(m: Mapping[str, Any]) -> list[str]:
    g = m["gain"]
    out = [f"shipped {m['shipped']}, checked up to {m['due']}",
           f"predicted gain: {m.get('predicted_gain') or 'not given'}",
           "gain: " + {True: "held", False: "did not hold", None: "not known"}[g["held"]]
           + f" ({g['why']})"]
    for x in m["side_effects"]:
        out.append(f"side effect, pool {x['pool_id']}" + (f" {x['goal']}" if x["goal"] else "")
                   + f": {x['result']} ({x['why']})")
    if not m["side_effects"]:
        out.append("side effects: no goal of the pool or of pools sharing its nodes was "
                   "stored (not known)")
    out.append(f"outcome: {m['outcome']}")
    return out


# --------------------------------------------------------------------------- #
# The tick's check, and the owner's judge
# --------------------------------------------------------------------------- #


def _ev(kind: str, case: Mapping[str, Any], **kw: Any) -> dict[str, Any]:
    return ledger.make(kind, cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                       case_id=case["case_id"], **kw)


def due_entry(case: Mapping[str, Any], day: str) -> Optional[dict[str, Any]]:
    for d in case.get("due") or []:
        if d.get("kind") == "follow-up" and not d.get("noted") and str(d.get("on")) <= day:
            return d
    return None


KEPT = ("kept: the follow-up starts no program; `ascender case tidy` removes the "
        "checkouts groundwork says are safe to remove")


def close_shipped(ws: Path, case: dict[str, Any], *, reason: str, who: str, source: str,
                  at: str) -> None:
    """Close as shipped. The checkouts stay (the tick starts no program);
    `ascender case tidy` removes them later."""
    store.mark_closed(case, {"as": "shipped", "reason": reason, "who": who, "source": source,
                             "at": at})
    q = _q(ws)
    q.save(case)
    ended = ended_cards.end(ws, case, by=f"{who} (finding closed)", at=at)
    q.add_events(case["case_id"], [_ev("closed", case, who=who, source=source, at=at,
                                       key=["closed", "shipped", at],
                                       detail={"as": "shipped", "reason": reason,
                                               "checkouts": [KEPT] if case.get("checkouts")
                                               else [],
                                               **({"ended_items": ended} if ended else {})})])


def _open_linked(ws: Path, case: dict[str, Any], m: Mapping[str, Any], *, day: str, who: str,
                 source: str, at: str) -> str:
    """The new case for a change that did not help. Safe to run twice: the
    follow-up record names it."""
    q = _q(ws)
    old = (case.get("follow_up") or {}).get("new_case")
    if old:
        return old
    label = store.normalize_label(f"{case['cause_label']}"[:64])
    pool = case["pool_id"]
    snap = day if (Path(ws) / "snapshots" / day).is_dir() else \
        (case.get("baseline") or {}).get("snapshot_id") or day
    why = "; ".join([m["gain"]["why"]] + [f"{x['pool_id']} {x['goal']}: {x['why']}"
                                          for x in m["side_effects"]
                                          if x["result"] == "worse"])
    new = store.new_case(
        case_id=q.new_id(pool, day, label), cluster_id=case["cluster_id"], pool_id=pool,
        namespace=case.get("namespace"), title=f"After {case['case_id']}: the change did not "
        "help as predicted"[:120], cause_label=label,
        baseline=store.snapshot_baseline(ws, snap), goal=dict(case.get("goal") or {}),
        opened_by=who, opened_from="follow-up", at=at)
    new["also_pools"] = list(case.get("also_pools") or [])
    new["links"]["related"].append({"case_id": case["case_id"], "why": "follow-up of a "
                                    "shipped change that did not hold"})
    new["questions"].append({"text": f"The change shipped by {case['case_id']} on "
                             f"{m['shipped']} did not help as predicted ({why}). Why, and "
                             "what next?", "who": who, "source": source, "at": at})
    q.save(new)
    q.add_events(new["case_id"], [_ev("opened", new, who=who, source=source, at=at,
                                      key=["follow-up", case["case_id"]],
                                      detail={"from_case": case["case_id"],
                                              "cause_label": label, "why": why})])
    q.append_grouping(new["case_id"], f"## Opened by a follow-up\n\nFinding {case['case_id']}'s "
                      f"change shipped on {m['shipped']} and did not help as predicted: "
                      f"{why}.")
    case["links"]["related"].append({"case_id": new["case_id"], "why": "the follow-up found "
                                     "the gain did not hold"})
    return new["case_id"]


def finish(ws: Path, case: dict[str, Any], m: Mapping[str, Any], outcome: str, *, day: str,
           who: str, source: str, at: str, note: Optional[str] = None) -> dict[str, Any]:
    """held or not-held: open the linked case when it did not hold, then close."""
    q = _q(ws)
    new_id = None
    if outcome == "not-held":
        new_id = _open_linked(ws, case, m, day=day, who=who, source=source, at=at)
        case["follow_up"] = dict(case.get("follow_up") or {}, new_case=new_id)
        q.save(case)
    reason = ("the follow-up found the gain held" if outcome == "held" else
              f"the follow-up found the gain did not hold; new finding {new_id}")
    if note:
        reason += f" ({who}: {note})"
    close_shipped(ws, q.get(case["case_id"]), reason=reason, who=who, source=source, at=at)
    return {"outcome": outcome, "new_case": new_id}


def check(ws: Path, case_id: str, *, day: str, at: Optional[str] = None,
          force: bool = False, by: str = "ascender tick", source: str = "tick"
          ) -> dict[str, Any]:
    """The tick's follow-up of one case, on `day`. Does nothing before the
    due day (unless `force`, for the owner's check-again in chat)."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    _at_follow_up(case)
    d = due_entry(case, day)
    if d is None and not force:
        return {"state": "not-due", "case": case}
    shipped = ((case.get("action") or {}).get("shipped") or {}).get("day")
    if not shipped:
        raise FollowUpError(f"{case_id} has no shipped day")
    at = at or ledger.now_text()
    due = min(day, str(d["on"])) if d else day
    m = measure(ws, case, shipped, due)
    g = m["gain"].get("measure") or {}
    # Missing is never zero: no stored value on either side leaves it None.
    own = None if g.get("change") is None else {
        "goal": g["goal"], **({"entry": g["entry"]} if g.get("entry") else {}),
        "held": m["gain"]["held"], "change": g["change"],
        "rel_change": g["rel_change"], "before": g["before"]["median"],
        "after": g["after"]["median"], "up_to": due}
    # The prediction check's record (ascender/sim/prediction.py) stays: it
    # pairs the simulator's prediction with the days the change was live.
    # This check's own measure is kept in follow_up.measured and its event.
    if not _prediction_record(case):
        case["measured_gain"]["production"] = own
    case["side_effects_seen"] = m["side_effects"]
    case["follow_up"] = dict(case.get("follow_up") or {}, checked_on=day, measured=m)
    if d:
        d["noted"] = True
    q.save(case)
    q.add_events(case_id, [_ev("follow-up", case, who=by, source=source, at=at,
                               snapshot_id=day, key=["follow-up", shipped, due],
                               detail={"outcome": m["outcome"], "gain": m["gain"]["held"],
                                       "gain_why": m["gain"]["why"],
                                       "predicted_gain": m["predicted_gain"],
                                       "measured": own,
                                       "side_effects": m["side_effects"]})])
    if m["outcome"] in ("held", "not-held"):
        res = finish(ws, case, m, m["outcome"], day=day, who=by, source=source, at=at)
        return dict(res, state="closed", measured=m, case=q.get(case_id))
    body = ("The follow-up can't tell by itself whether the change helped:\n\n"
            + "\n".join(f"- {x}" for x in lines(m))
            + "\n\nIn chat: `ascender case follow-up " + case_id
            + " --judge held|not-held|check-again [--day YYYY-MM-DD] --who NAME`.")
    path, _ = inbox.write_item(
        ws, day=day, kind="follow-up", key=[case_id, shipped, due],
        title="Did the shipped change help?", body=body, choices=JUDGE_CHOICES,
        cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=case_id, at=at,
        created_by=by)
    case = q.get(case_id)
    case["follow_up"]["item_id"] = path.stem
    q.save(case)
    return {"state": "asked", "item_id": path.stem, "measured": m, "case": case}
