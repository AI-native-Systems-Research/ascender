"""Candidate values for "what value is best?" (#209, phase 6).

When a lead names a vLLM setting but no value, the rung 2 plan lists the
values to try, and one `blis` run tries them all (a sweep). This module
picks them. It picks only from what BLIS says it tested the setting on
(`blis fields`, the field's `value_classes`; ascender/sim/facts.py), never
from a guess.

The run compares at most LIMIT values: the twin's current value (the
before run, read from the twin when the run is prepared) and up to
LIMIT - 1 values from the tested ranges, picked here:

  numeric    BLIS splits the values into ranges at the numbers vLLM
             compares the setting with (`thresholds`) and says which ranges
             it tested (`covered_classes`). Each tested range gives two
             values: its lowest value and its middle (rounded down to a
             whole number when every threshold is a whole number). A range
             open at the top ("512 and up") gives its lowest value and twice
             that; a range open at the bottom ("below 8") gives its highest
             value and half of it. These are all inside a tested range.
             A range with no lowest value of its own (its threshold takes
             the value equal to it into the range below, and the numbers are
             not whole) gives its middle only. An open range with no end
             value of its own gives none; with no value from any range,
             there are no candidates, and why.
  boolean    true and false: a boolean has no other value, so the other one
             is the only question to ask. A value BLIS did not test is kept,
             with the out-of-range warning (sim_check.outside_tested), as the
             plan's rule allows a value outside the tested ones with that
             warning (phase 2).
  enumerated the values BLIS tested (`covered`), in BLIS's order. Values
             vLLM accepts but BLIS did not test are left out: there may be
             many, and nothing says which matter.
  missing    no tested values (no value_classes, or none covered): no
             candidates, and why. The lead must name the value then.

When the ranges give more than LIMIT - 1 values, an even spread of them is
kept, the lowest and the highest always among them.

A server count or a router setting is not a field BLIS lists with tested
values, so it gets no candidates here: its lead must name the value.

Load xk with no k (#209, phase 7) gets the default loads,
sim_check.DEFAULT_LOADS (1.2, 1.5 and 2): one run tries them all against
today's traffic (type "load").
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Optional

#: The most values one run compares: the twin's current value and up to
#: LIMIT - 1 candidates.
LIMIT = 6
PICK = LIMIT - 1

HOW = {
    "numeric": "each range BLIS tested gives its lowest value and its middle (a range open "
               "at the top: its lowest value and twice that; open at the bottom: its highest "
               "value and half of it)",
    "boolean": "true and false, the only two values (one BLIS did not test carries the "
               "out-of-range warning)",
    "enumerated": "the values BLIS tested, in BLIS's order",
}


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _thresholds(vc: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [dict(t) for t in vc.get("thresholds") or [] if isinstance(t, Mapping)
            and _num(t.get("value"))]


def _clean(v: float, whole: bool) -> Any:
    if whole or float(v).is_integer():
        return int(v)
    return round(float(v), 6)


def _numeric(vc: Mapping[str, Any]) -> tuple[list[Any], Optional[str]]:
    th = _thresholds(vc)
    cov = sorted({c for c in vc.get("covered_classes") or []
                  if isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= len(th)})
    if not th or not cov:
        return [], ("BLIS lists no tested ranges for it" if not cov else
                    "BLIS compares it with no numbers, so its tested values have no range")
    whole = all(float(t["value"]).is_integer() for t in th)
    out: list[float] = []
    for c in cov:
        lo = th[c - 1] if c > 0 else None
        hi = th[c] if c < len(th) else None
        low = None
        if lo is not None:
            low = float(lo["value"]) if lo.get("closed") == "above" else (
                float(lo["value"]) + 1 if whole else None)
        high = None
        if hi is not None:
            high = float(hi["value"]) if hi.get("closed") == "below" else (
                float(hi["value"]) - 1 if whole else None)
        if hi is None:                              # open at the top
            if low is not None:
                out.append(low)
                if low > 0:
                    out.append(low * 2)
            continue
        if lo is None:                              # open at the bottom
            if high is not None:
                out.append(high)
                if high > 1:
                    out.append(math.floor(high / 2) if whole else high / 2)
            continue
        mid = (float(lo["value"]) + float(hi["value"])) / 2
        mid = math.floor(mid) if whole else mid
        for v in (low, mid):
            if v is None:
                continue
            if (low is not None and v < low) or (high is not None and v > high):
                continue
            out.append(v)
    vals = sorted(set(out))
    if not vals:
        # Numbers that are not whole, and each tested range open at one end
        # with its one number taken by the next range: no value to name.
        return [], ("no range BLIS tested for it has a value Ascender can name (each is "
                    "open at one end, and its one number belongs to the next range)")
    return [_clean(v, whole) for v in vals], None


def _spread(values: list[Any], k: int) -> list[Any]:
    """k values evenly spread over the sorted list, the ends kept."""
    if len(values) <= k:
        return list(values)
    if k == 1:
        return [values[0]]
    idx = sorted({round(i * (len(values) - 1) / (k - 1)) for i in range(k)})
    return [values[i] for i in idx]


def pick(field: Optional[str], value_classes: Any, *, limit: int = PICK) -> dict[str, Any]:
    """The candidate values for one vLLM field: {"field", "values", "type",
    "how", "warnings": {value text: warning}} and, when there are none,
    "why". `value_classes` is the field's `blis fields` entry's."""
    from ascender.sim import fields as FD
    out: dict[str, Any] = {"field": field, "values": [], "type": None, "how": None,
                           "warnings": {}}
    vc = value_classes if isinstance(value_classes, Mapping) else None
    if vc is None:
        out["why"] = (f"BLIS gives no tested values for {field}, so Ascender can't pick "
                      "values to try: the lead must name the value")
        return out
    kind = vc.get("type")
    out["type"] = kind
    if kind == "numeric":
        vals, why = _numeric(vc)
    elif kind == "boolean":
        vals, why = [True, False], None
    elif kind == "enumerated":
        vals = [str(x) for x in vc.get("covered") or [] if str(x).strip()]
        why = None if vals else "BLIS lists no tested values for it"
    else:
        vals, why = [], f"BLIS gives its values a kind Ascender does not know ({kind!r})"
    if why:
        out["why"] = (f"{why}, so Ascender can't pick values of {field} to try: the lead must "
                      "name the value")
        return out
    out["values"] = _spread(vals, limit)
    out["how"] = HOW[kind] + (f"; {len(out['values'])} of {len(vals)} kept, evenly spread"
                              if len(out["values"]) < len(vals) else "")
    for v in out["values"]:
        w = FD.outside_tested(text(v), vc)
        if w:
            out["warnings"][text(v)] = f"{w}, so BLIS's answer for it is less sure"
    return out


def text(value: Any) -> str:
    """A value as the plan and the run write it ("true", "8", "fcfs")."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def from_answer(answer: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The candidates for a sim_check answer: a yes for a vLLM setting with
    no value, or for load xk with no k. None for anything else (a server
    count, a router setting, a value given, or not a yes)."""
    if answer.get("answer") != "yes" or answer.get("value") is not None:
        return None
    if answer.get("kind") == "load":
        from ascender.sim import fields as FD
        return {"field": "load", "values": list(FD.DEFAULT_LOADS), "type": "load",
                "how": ("the default loads: today's traffic times each of "
                        + ", ".join(f"{k:g}" for k in FD.DEFAULT_LOADS)
                        + ", each with BLIS's settle detector"), "warnings": {}}
    if answer.get("kind") != "vllm":
        return None
    return pick(answer.get("field"), answer.get("tested"))


def words(values: list[Any]) -> str:
    return ", ".join(text(v) for v in values)
