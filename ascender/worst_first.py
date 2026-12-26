"""Worst first: the order of the findings on the Findings page (issue #110).

Worked out from saved data only (the map's goal row, the days a finding was
seen, its ID), never by an agent. Inside a pool, the order is:

  1. goals missed, by how far over the goal they are (the most first),
     then a goal missed by an amount that can't be worked out (a value of
     zero, or a target that can't be read): it is still a miss, so it
     comes before every goal that was met or not checked;
  2. then goal priority (1 first; no priority last);
  3. then the number of days seen (the most first);
  4. then the newest day seen (the newest first), then the finding ID, so
     the order is stable.

The owner chose the size of the miss before goal priority (2026-12-15), and
red only for a miss of RED_AT times or more, so red stays rare.

Pure functions, no page code: the page (ascender.ui.api) shows what these say.
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any, Iterable, Mapping, Optional, Sequence

from ascender import goals

#: A miss this many times over the goal (or more) gets the red label.
RED_AT = 5.0
#: Upper limits: a smaller value is better.
UPPER = ("<", "<=")
#: Lower limits: a larger value is better.
LOWER = (">", ">=")


def _real(x: Any) -> Optional[float]:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        return None
    return float(x)


def over_goal(value: Any, target: Any) -> Optional[float]:
    """How many times over its goal a value is: value / target for an upper
    limit ("< 2 s"), target / value for a lower limit (">= 0.95").

    None (never a guess) when the goal was met, when the value or the target
    is zero or below zero, when the target can't be read, or when it is an
    "==" target (it has no side to be over)."""
    v = _real(value)
    if v is None:
        return None
    try:
        op, t, _unit = goals.parse_target(target)
    except goals.GoalError:
        return None
    if v <= 0 or t <= 0 or op not in UPPER + LOWER:
        return None
    met = {"<": v < t, "<=": v <= t, ">": v > t, ">=": v >= t}[op]
    if met:
        return None
    return v / t if op in UPPER else t / v


def side(target: Any) -> Optional[str]:
    """"over" for an upper limit, "under" for a lower one, else None."""
    try:
        op = goals.parse_target(target)[0]
    except goals.GoalError:
        return None
    return "over" if op in UPPER else "under" if op in LOWER else None


def miss(f: Mapping[str, Any]) -> Optional[float]:
    """How far over its goal a finding is: only for a goal the map says was
    missed, and only from the number saved with it."""
    g = f.get("goal") or {}
    if g.get("result") != "missed":
        return None
    return over_goal(g.get("value"), g.get("target"))


def times(x: float) -> str:
    """"5×", "2.5×", "12×": one decimal below 10, none from 10 up, always
    rounded down, so a row that says 5× is at least 5× (and red)."""
    text = str(math.floor(x + 1e-9)) if x >= 10 else \
        f"{math.floor(x * 10 + 1e-9) / 10:.1f}".removesuffix(".0")
    return text + "×"


def label(f: Mapping[str, Any]) -> tuple[str, bool]:
    """(the words beside a finding, red or not): how far over its goal, else
    what is known about its goal. Never a number the saved data does not
    hold."""
    g = f.get("goal")
    if not g:
        return "No goal", False
    x = miss(f)
    if x is not None:
        way = side(g.get("target")) or "over"
        if times(x) == "1×":      # missed, by less than a tenth
            return f"Just {way} goal", False
        return f"{times(x)} {way} goal", x >= RED_AT
    result = g.get("result")
    if result == "missed":
        return "Goal missed", False
    if result == "met":
        return "Goal met", False
    if result == "not known":
        return "Goal not known", False
    if result == "measured":        # waste: no target, so never met or missed
        return "Waste measured", False
    return "Goal not checked", False


def _priority(f: Mapping[str, Any]) -> tuple[bool, float]:
    pr = (f.get("goal") or {}).get("priority")
    try:
        n = float(pr) if pr is not None and not isinstance(pr, bool) else None
    except (TypeError, ValueError):
        n = None
    if n is not None and not math.isfinite(n):
        n = None
    return (n is None, n if n is not None else 0.0)


def _days(f: Mapping[str, Any]) -> Sequence[str]:
    days = (f.get("found") or {}).get("days") or []
    return [str(d) for d in days if d]


def _newest(days: Iterable[str]) -> Optional[int]:
    """The newest day seen, as a day number (None when no day can be read)."""
    best = None
    for d in days:
        try:
            n = date.fromisoformat(d[:10]).toordinal()
        except ValueError:
            continue
        best = n if best is None else max(best, n)
    return best


def key(f: Mapping[str, Any]) -> tuple:
    """The sort key: sort ascending and the worst comes first."""
    x = miss(f)
    missed = (f.get("goal") or {}).get("result") == "missed"
    days = _days(f)
    newest = _newest(days)
    tier = 0 if x is not None else 1 if missed else 2
    return ((tier, -(x or 0.0)), _priority(f), -len(set(days)),
            (newest is None, -(newest or 0)), str(f.get("case_id") or ""))


def order(findings: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The findings, worst first."""
    return sorted(findings, key=key)


def by_pool(findings: Iterable[Mapping[str, Any]]) -> list[tuple[str, list]]:
    """[(pool, its findings worst first)], the pool with the worst finding
    first (ties: by the pool's name)."""
    pools: dict[str, list] = {}
    for f in findings:
        pools.setdefault(str(f.get("pool_id") or "-"), []).append(f)
    out = [(p, order(fs)) for p, fs in pools.items()]
    out.sort(key=lambda pf: (key(pf[1][0]), pf[0]))
    return out
