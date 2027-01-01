"""The goal check: each pool's goals against one day's snapshot (plan Phase 3).

For each pool, every goal in `objective.yaml` gets one of three results:

    met        the day's value meets the target
    missed     it does not; that is a signal (fingerprint: goal + pool + cluster)
    not known  the data is missing, not collected, or the goal names a metric
               this check cannot compute. Never counted as met. The reason
               is always given.

It reads only what the snapshot holds: the raw data in `series/` and the
detectors' outputs in `verdict/`. It asks Prometheus nothing. The same day
always gives the same result: the file holds no clock time, and a day that
has a result is not checked again unless asked (`--redo`).

What a goal's `metric` may say (anything else is "not known", with why):

    A_total / B_total                 two EPP counters: their increase over the
                                      day, A over B, on the EPPs that carried
                                      the pool's traffic that day
    <vllm histogram> (role R)         a quantile of the day's histogram on the
                                      pool's servers of role R. The quantile is
                                      the `pNN` in the goal's metric, id or text
    <epp histogram>{l="v", ...} pNN   a quantile of one of the EPP's per-request
                                      histograms (llm_d_epp_request_* or the older
                                      inference_objective_*), on the EPPs that
                                      carried the pool's traffic, every tier
                                      together; only the series whose labels
                                      match the braces (optional). The SLO check
                                      judges it per tier (the `priority` label).
                                      With `side: prefill`, it is read on the
                                      pool's prefill-side EPPs only (a split
                                      prefill/decode pool, ascender/epp_twins.py):
                                      their request time is the prefill time.
                                      With no prefill-side EPP that day, the
                                      goal is not known; it is never judged on
                                      the other EPP
    headroom <entry id> <unit>        the headroom tool's figure for the day

How the numbers are made (the same way as the owner's hand count of Nov 23,
phase2/interim-goals.md): a counter's increase is the sum of its steps, and a
step where it went down (a restart) counts its new value. Histogram buckets
are added up over every series of the role, and the quantile is read by
straight lines inside a bucket. One difference: each series is read as one
line across the day's chunk files, so the one 30-second step at noon, which
the hand count dropped, is kept.

Each goal row also carries `slo`: the same goal judged per window and
against an error budget, per tier for goals on EPP metrics (see
`ascender/slo.py`). The day's `result` above is unchanged by it.

When the day has busy windows (`verdict/busy.json`, ascender/busy.py), each
row also carries `sets`: the goal judged again on each window set
(`pressure`, `peak`), with the same measure and method as the day (the
windows' counts and buckets added, then one quantile or ratio), the share
of requests over the target beside its allowed share, each window's own
row, and the worst window. A set with fewer than `min_requests` requests
(the SLO check's rule) is "not known", never met. A headroom goal is "not
known": a whole-day figure. The day's `result` is unchanged by it.

The result goes into the snapshot, `verdict/goals.json`, and the snapshot's
file list is brought up to date.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import windows
from ascender.windows import Series, increase, quantile  # noqa: F401  (goals.Series is used)
from detectors.core import scope
from detectors.headroom import state_names

SCHEMA = "goals/1"
FILE = "goals.json"
RESULTS = ("met", "missed", "not known")
EPP_LABEL = "app_kubernetes_io_name"

_TARGET = re.compile(r"^\s*(<=|>=|<|>|==)\s*(-?\d+(?:\.\d+)?)\s*(s|ms|%)?\s*$")
_RATIO = re.compile(r"^\s*(llm_d_epp_[A-Za-z0-9_]+)\s*/\s*(llm_d_epp_[A-Za-z0-9_]+)\s*$")
_HIST = re.compile(r"^\s*(vllm[_:][A-Za-z0-9_:]+?)(?:_bucket)?\s*\(\s*role\s+([A-Za-z0-9_-]+)\s*\)"
                   r"(?:\s+p(\d{1,2}(?:\.\d+)?))?\s*$")
_EPP_HIST = re.compile(r"^\s*((?:llm_d_epp_request|inference_objective)_[A-Za-z0-9_]+?)(?:_bucket)?"
                       r"\s*(\{[^{}]*\})?(?:\s+p(\d{1,2}(?:\.\d+)?))?\s*$")
_MATCHER = re.compile(r'\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"([^"]*)"\s*(?:,|$)')
_HEADROOM = re.compile(r"^\s*headroom\s+(HL-[A-Za-z0-9_-]+)\s+([A-Za-z0-9_/.-]+)\s*$")
_QUANTILE = re.compile(r"(?<![a-z0-9])p(\d{1,2}(?:\.\d+)?)(?![0-9])")


class GoalError(RuntimeError):
    pass


class ObjectiveError(ValueError):
    """objective.yaml is not valid YAML, or is not a mapping. A ValueError,
    so each check the tick runs stops in one line that names the file."""


@dataclass(frozen=True)
class Measure:
    kind: str                    # "epp_ratio" | "histogram" | "epp_histogram" | "headroom"
    a: str                       # metric (ratio numerator / histogram base / entry id)
    b: Optional[str] = None      # ratio denominator / headroom unit
    role: Optional[str] = None
    quantile: Optional[float] = None
    #: epp_histogram: the series' labels must equal these, ((label, value), ...)
    match: tuple[tuple[str, str], ...] = ()
    #: epp_histogram: "prefill" to read the prefill-side EPPs; None: the user's side
    side: Optional[str] = None

    @property
    def seconds(self) -> bool:
        """A time histogram (its values are in seconds), not a token count.
        The name says which: every time histogram vLLM and the EPP write ends
        in `_seconds`, and a size one (`request_prompt_tokens`) does not."""
        return self.a.endswith("_seconds")


def parse_target(text: Any) -> tuple[str, float, Optional[str]]:
    m = _TARGET.match(str(text or ""))
    if not m:
        raise GoalError(f"target {text!r} is not like '< 2 s' or '>= 0.95'")
    return m.group(1), float(m.group(2)), m.group(3)


def parse_measure(goal: Mapping[str, Any]) -> tuple[Optional[Measure], Optional[str]]:
    """(measure, None), or (None, why it cannot be computed)."""
    metric = str(goal.get("metric") or "")
    m = _RATIO.match(metric)
    if m:
        if goal.get("side") is not None:
            return None, "side: only a goal on an EPP histogram can set it"
        return Measure("epp_ratio", m.group(1), m.group(2)), None
    m = _HIST.match(metric)
    if m:
        if goal.get("side") is not None:
            return None, "side: only a goal on an EPP histogram can set it"
        q = _quantile_of(goal, m.group(3))
        if q is None:
            return None, (f"metric {metric!r} is a histogram, but no quantile (like p95) is "
                          "named in the goal's metric, id or text")
        base = m.group(1).replace(":", "_")
        return Measure("histogram", base, role=m.group(2), quantile=q), None
    m = _EPP_HIST.match(metric)
    if m and not m.group(1).endswith("_total"):
        match, why = _matchers(m.group(2))
        if why:
            return None, f"metric {metric!r}: {why}"
        q = _quantile_of(goal, m.group(3))
        if q is None:
            return None, (f"metric {metric!r} is a histogram, but no quantile (like p95) is "
                          "named in the goal's metric, id or text")
        side = goal.get("side")
        if side not in (None, "prefill"):
            return None, f"side {side!r}: only 'prefill' is known (or leave it out)"
        return Measure("epp_histogram", m.group(1), quantile=q, match=match,
                       side=side), None
    if goal.get("side") is not None:
        return None, "side: only a goal on an EPP histogram can set it"
    m = _HEADROOM.match(metric)
    if m:
        return Measure("headroom", m.group(1), m.group(2)), None
    return None, (f"metric {metric!r} is not a form this check can compute (an EPP counter "
                  "ratio, a vLLM histogram with a role, an EPP histogram, or a headroom "
                  "figure)")


def _quantile_of(goal: Mapping[str, Any], named: Optional[str]) -> Optional[float]:
    """The quantile named in the metric, else in the goal's id or text."""
    q = named
    if q is None:
        for text in (str(goal.get("id") or ""), str(goal.get("what") or "")):
            found = _QUANTILE.search(text.lower())
            if found:
                q = found.group(1)
                break
    return None if q is None else float(q) / 100.0


def _matchers(braces: Optional[str]) -> tuple[tuple[tuple[str, str], ...], Optional[str]]:
    """{l="v", ...} -> ((l, v), ...), sorted; or ((), why it cannot be read)."""
    if not braces:
        return (), None
    inner = braces.strip()[1:-1].strip()
    out, pos = [], 0
    while pos < len(inner):
        m = _MATCHER.match(inner, pos)
        if not m or m.end() == pos:
            return (), f'the labels {braces} are not like {{streaming="true"}}'
        out.append((m.group(1), m.group(2)))
        pos = m.end()
    if len({k for k, _ in out}) != len(out):
        return (), f"the labels {braces} name one label twice"
    return tuple(sorted(out)), None


# --------------------------------------------------------------------------- #
# Reading the snapshot: `Series`, `increase` and `quantile` are the window
# reader's (ascender/windows.py), so the day and its windows use one copy.
# --------------------------------------------------------------------------- #


@dataclass
class PoolView:
    """What the goal check needs to know about one pool on one day."""
    pool: scope.Pool
    shared_namespace: bool
    server_label: Optional[Mapping[str, str]]
    epps: Optional[list[str]]
    epp_why: Optional[str]
    headroom: Optional[Mapping[str, Any]]
    headroom_file: Optional[str]
    #: an EPP with no app label goes by another label (its job): {"label", "values"}
    epp_match: Optional[Mapping[str, Any]] = None
    #: an EPP in use swapped for its user-side twin, or kept, and why (epp_twins.py)
    epp_swaps: tuple = ()

    def is_pool_epp(self, lab: Mapping[str, str]) -> bool:
        if self.epp_match:
            return lab.get(str(self.epp_match["label"])) in set(self.epp_match.get("values") or [])
        return lab.get(EPP_LABEL) in (self.epps or [])


def server_role(lab: Mapping[str, str], role_label: str) -> tuple[str, str]:
    """A server series' role and how it was known: the role label's value
    ("label"), else "prefill" or "decode" read from the pod name ("pod
    name"), else ("unknown", "not known"). Some clusters' Prometheus does not
    copy the pod's role label onto the series."""
    r = lab.get(role_label)
    if r:
        return str(r), "label"
    pod = str(lab.get("pod") or "").lower()
    for name in ("prefill", "decode"):
        if name in pod:
            return name, "pod name"
    return "unknown", "not known"


def _in_pool(lab: Mapping[str, str], view: PoolView) -> bool:
    ns = lab.get("namespace")
    if ns is not None and ns != view.pool.namespace:
        return False
    if view.server_label:
        if lab.get(view.server_label["name"]) != view.server_label["value"]:
            return False
    return True


def span_parts(m: Measure, view: PoolView, series: Series, day: str,
               spans: list[tuple[float, float]]
               ) -> tuple[Optional[list[dict[str, Any]]], Optional[str]]:
    """Per span, what the measure counts there: {"requests", "num" (a ratio's
    numerator) or "buckets" (a histogram's), "edges_dropped"}, or {"why",
    "missing"} when it cannot be read; or (None, why) for every span. Read
    with the window reader, gaps at the usual MAX_STEP_S."""
    if m.kind == "headroom":
        return None, "a whole-day figure from the headroom tool"
    if m.kind == "epp_ratio":
        if view.epps is None:
            return None, (view.epp_why or "the EPPs that carried the pool's traffic are not "
                                          "known for this day")
        keep = epp_keep(view)
        den = windows.counter_table(series, m.b, day, keep=keep, spans=spans)
        if not den.known:
            return None, den.why
        num = windows.counter_table(series, m.a, day, keep=keep, spans=spans)
        if num.missing == windows.NO_SERIES and not series.files(m.a):
            return None, num.why
        (drow,) = den.groups.values()
        nrow = num.groups.get(()) if num.known else None
        out = []
        for i, d in enumerate(drow):
            if not d.known:
                out.append({"why": d.why, "missing": d.missing})
                continue
            # a numerator with no step in the window counted nothing there; a gap
            # in it is not known
            e = nrow[i] if nrow else None
            if e is not None and e.missing == windows.GAP:
                out.append({"why": e.why, "missing": e.missing})
                continue
            out.append({"requests": float(d.value),
                        "num": float(e.value) if e is not None and e.known else 0.0})
        return out, None
    if m.kind == "histogram":
        if view.shared_namespace and not view.server_label:
            return None, ("the pool shares its namespace and the day's snapshot names no "
                          "server label for it, so its servers cannot be told apart")
        t = windows.bucket_table(series, f"{m.a}_bucket", day,
                                 keep=server_keep(view, m.role), spans=spans)
        if not t.known:
            return None, (t.why if t.missing != windows.NO_SERIES or not series.files(
                f"{m.a}_bucket") else f"no {m.a}_bucket series for role {m.role} on this "
                                      "pool's servers")
    elif m.kind == "epp_histogram":
        if view.epps is None:
            return None, (view.epp_why or "the EPPs that carried the pool's traffic are not "
                                          "known for this day")
        view, why = side_view(view, m)
        if view is None:
            return None, why
        t = windows.bucket_table(series, f"{m.a}_bucket", day, keep=epp_keep(view, m),
                                 spans=spans)
        if not t.known:
            return None, (t.why if "le label" not in (t.why or "") else
                          f"no {m.a}_bucket series on the pool's EPPs"
                          + (f" with {_match_text(m)}" if m.match else ""))
    else:
        return None, f"unknown measure {m.kind}"
    (row,) = t.groups.values()
    out = []
    for r in row:
        if not r.known:
            out.append({"why": r.why, "missing": r.missing})
            continue
        out.append({"requests": float(windows.requests(r.value) or 0.0), "buckets": r.value,
                    "edges_dropped": list(r.edges_dropped)})
    return out, None


def _part_value(m: Measure, parts: list[Mapping[str, Any]]
                ) -> tuple[Optional[float], Optional[dict[float, float]], tuple[float, ...]]:
    """(the value of these parts added together, their buckets, edges dropped)."""
    if not parts:
        return None, None, ()
    if m.kind == "epp_ratio":
        den = sum(p["requests"] for p in parts)
        return (sum(p["num"] for p in parts) / den if den > 0 else None), None, ()
    buckets, dropped = windows.add_buckets(p["buckets"] for p in parts)
    dropped = tuple(sorted(set(dropped)
                           | {e for p in parts for e in p.get("edges_dropped") or ()}))
    return quantile(buckets, m.quantile or 0.5), buckets, dropped


def _unread(buckets: Optional[Mapping[float, float]], no_requests: str) -> str:
    """Why no quantile came from these buckets: no requests, or requests
    but only a +Inf bucket (the series share no finite edge)."""
    if (windows.requests(buckets) or 0.0) > 0:
        return ("the histogram has only a +Inf bucket (its series share no finite bucket "
                "edge), so no quantile can be read")
    return no_requests


def _compute(m: Measure, view: PoolView, series: Series, day: str,
             spans: Optional[list[tuple[float, float]]] = None
             ) -> tuple[Optional[float], dict[str, Any]]:
    """(value in the measure's own unit, facts), or (None, {"why": ...}).
    `spans`: judge these windows added together (the window reader, gaps
    at the usual MAX_STEP_S); None: the whole day, as always."""
    if spans is not None:
        parts, why = span_parts(m, view, series, day, spans)
        if parts is None:
            return None, {"why": why}
        known = [p for p in parts if "why" not in p]
        if not known:
            return None, {"why": next((p["why"] for p in parts), "no window could be read")}
        v, b, dropped = _part_value(m, known)
        if v is None:
            return None, {"why": _unread(b, "no requests in the windows")}
        return v, {"windows": len(parts), "windows_read": len(known),
                   "requests": round(sum(p["requests"] for p in known)),
                   **({"edges_dropped": list(dropped)} if dropped else {})}
    if m.kind == "epp_ratio":
        if view.epps is None:
            return None, {"why": view.epp_why or "the EPPs that carried the pool's traffic are "
                                                  "not known for this day"}
        totals = {}
        for name in (m.a, m.b):
            rows = series.get(name)
            if rows is None:
                return None, {"why": f"no raw data for {name} in the snapshot (series/{name})"}
            totals[name] = sum(increase(p) for lab, p in rows
                               if view.is_pool_epp(lab) and _in_pool_ns(lab, view))
        if totals[m.b] <= 0:
            return None, {"why": f"{m.b} did not increase on the pool's EPPs that day"}
        return totals[m.a] / totals[m.b], {"epps": view.epps, "numerator": round(totals[m.a]),
                                           "denominator": round(totals[m.b])}
    if m.kind == "histogram":
        if view.shared_namespace and not view.server_label:
            return None, {"why": "the pool shares its namespace and the day's snapshot names no "
                                 "server label for it, so its servers cannot be told apart"}
        name = f"{m.a}_bucket"
        rows = series.get(name)
        if rows is None:
            return None, {"why": f"no raw data for {name} in the snapshot (series/{name})"}
        role_label = view.pool.role_label
        # per histogram (a series without its le), so two builds' different
        # edges are not mixed (windows.add_buckets)
        per: dict[tuple, dict[float, float]] = defaultdict(lambda: defaultdict(float))
        n = 0
        from_pod = False
        for lab, pts in rows:
            if not _in_pool(lab, view) or "le" not in lab:
                continue
            role, how = server_role(lab, role_label)
            if role != m.role:
                continue
            n += 1
            from_pod = from_pod or how == "pod name"
            h = tuple(sorted((k, v) for k, v in lab.items() if k != "le"))
            per[h][float(lab["le"])] += increase(pts)
        if not n:
            return None, {"why": f"no {name} series for role {m.role} on this pool's servers"}
        buckets, dropped = windows.add_buckets(per[h] for h in sorted(per))
        v = quantile(buckets, m.quantile or 0.5)
        if v is None:
            return None, {"why": _unread(buckets, f"{name} for role {m.role} counted no "
                                                  "requests that day")}
        return v, {"series": n, "observations": round(buckets.get(math.inf, 0.0)),
                   "quantile": m.quantile,
                   **({"role_from": "pod name"} if from_pod else {}),
                   **({"edges_dropped": list(dropped)} if dropped else {})}
    if m.kind == "epp_histogram":
        if view.epps is None:
            return None, {"why": view.epp_why or "the EPPs that carried the pool's traffic are "
                                                  "not known for this day"}
        view, why = side_view(view, m)
        if view is None:
            return None, {"why": why}
        name = f"{m.a}_bucket"
        # one window, the whole day, read a chunk at a time (windows.py)
        t = windows.bucket_table(series, name, day, "1d", keep=epp_keep(view, m),
                                 max_step_s=math.inf)
        if not t.known:
            why = t.why if "le label" not in (t.why or "") else (
                f"no {name} series on the pool's EPPs"
                + (f" with {_match_text(m)}" if m.match else ""))
            return None, {"why": why}
        ((reading,),) = t.groups.values()
        if not reading.known:
            return None, {"why": reading.why}
        buckets = reading.value
        v = quantile(buckets, m.quantile or 0.5)
        if v is None:
            return None, {"why": _unread(buckets, f"{name} counted no requests on the pool's "
                                                  "EPPs that day")}
        return v, {"epps": view.epps,
                   "observations": round(buckets.get(math.inf, 0.0)), "quantile": m.quantile,
                   **({"match": dict(m.match)} if m.match else {}),
                   **({"side": m.side} if m.side else {}),
                   **({"edges_dropped": list(reading.edges_dropped)}
                      if reading.edges_dropped else {})}
    if m.kind == "headroom":
        doc = view.headroom
        if doc is None:
            return None, {"why": "the headroom tool has no output for this day"}
        for e in doc.get("entries") or []:
            if e.get("entry_id") == m.a:
                rec = (e.get("recoverable") or {}).get(m.b)
                if not isinstance(rec, Mapping) or rec.get("value") is None:
                    return None, {"why": f"{m.a} gives no {m.b} figure that day"}
                return float(rec["value"]), {"tier": rec.get("tier"), "file": view.headroom_file,
                                             "at": f"entries[entry_id={m.a}].recoverable.{m.b}"}
        for e in doc.get("suppressed") or []:
            if e.get("entry_id") == m.a:
                return None, {"why": f"the headroom tool held {m.a} back that day: "
                                     f"{e.get('suppressed_reason')}",
                              "file": view.headroom_file,
                              "at": f"suppressed[entry_id={m.a}]"}
        return None, {"why": f"the headroom tool lists no {m.a} entry that day"}
    return None, {"why": f"unknown measure {m.kind}"}


def prefill_epps(view: PoolView) -> list[str]:
    """The pool's prefill-side EPPs that day: the EPPs in use that
    ascender/epp_twins.py found to see only the prefill side (swapped for
    their twin or kept)."""
    return sorted({str(n["in_use"]) for n in view.epp_swaps or ()})


def side_view(view: PoolView, m: Optional[Measure]
              ) -> tuple[Optional[PoolView], Optional[str]]:
    """The view a measure reads: as it is, or for `side: prefill` the same
    view on the prefill-side EPPs only; (None, why) when there is none."""
    if m is None or m.side != "prefill":
        return view, None
    pre = prefill_epps(view)
    if not pre:
        return None, "no prefill-side EPP that day (no prefill/decode split)"
    import dataclasses
    match = dict(view.epp_match, values=pre) if view.epp_match else None
    return dataclasses.replace(view, epps=pre, epp_match=match), None


def _in_pool_ns(lab: Mapping[str, str], view: PoolView) -> bool:
    ns = lab.get("namespace")
    return ns is None or ns == view.pool.namespace


def epp_keep(view: PoolView, m: Optional[Measure] = None):
    """A filter for the pool's EPP series (and the measure's labels, if any)."""
    match = dict(m.match) if m is not None else {}

    def keep(lab: Mapping[str, str]) -> bool:
        return (view.is_pool_epp(lab) and _in_pool_ns(lab, view)
                and all(lab.get(k) == v for k, v in match.items()))
    return keep


def server_keep(view: PoolView, role: Optional[str]):
    """A filter for the pool's server series of one role."""
    role_label = view.pool.role_label

    def keep(lab: Mapping[str, str]) -> bool:
        return ((role is None or server_role(lab, role_label)[0] == role)
                and _in_pool(lab, view))
    return keep


def _match_text(m: Measure) -> str:
    return "{" + ", ".join(f'{k}="{v}"' for k, v in m.match) + "}"


def _in_unit(value: float, m: Measure, unit: Optional[str]) -> tuple[float, str]:
    if m.kind == "epp_ratio":
        return (value * 100.0, "%") if unit == "%" else (value, "")
    if m.kind in ("histogram", "epp_histogram"):
        if not m.seconds:
            return value, ""
        return (value * 1000.0, "ms") if unit == "ms" else (value, "s")
    return value, m.b or ""


def unit_problem(goal: Mapping[str, Any]) -> Optional[str]:
    """Why the target's unit can't be the metric's, or None. `_in_unit`
    reads a unit only where it fits (`%` on a ratio, `s` or `ms` on a time
    histogram) and drops it elsewhere, so `< 500 %` on a latency would be
    judged as `< 500 s`, and `< 200 ms` on a ratio as `< 200`. A goal
    whose target or metric can't be read, or a headroom goal, is left to
    the checks that already cover it."""
    try:
        _op, _t, unit = parse_target(goal.get("target"))
    except GoalError:
        return None
    m, _why = parse_measure(goal)
    if unit is None or m is None or m.kind == "headroom":
        return None
    if m.kind == "epp_ratio":
        fits: tuple[str, ...] = ("%",)
        what = "a ratio (give a share like 0.005, or a percent like 0.5 %)"
    elif m.seconds:
        fits = ("s", "ms")
        what = "a time (give s or ms)"
    else:
        fits = ()
        what = "a count, with no unit (give a plain number)"
    if unit in fits:
        return None
    return (f"target {goal.get('target')!r}: the unit {unit!r} can't be used here, "
            f"since metric {goal.get('metric')!r} is {what}")


def _meets(value: float, op: str, target: float) -> bool:
    return {"<": value < target, "<=": value <= target, ">": value > target,
            ">=": value >= target, "==": value == target}[op]


def _fmt(value: float, unit: str) -> str:
    if unit == "%":
        return f"{value:.3f}%"
    if unit == "ms":
        return f"{value:.1f} ms"
    if unit == "s":
        return f"{value:.2f} s"
    return f"{value:.2f}" + (f" {unit}" if unit else "")


# --------------------------------------------------------------------------- #
# One day
# --------------------------------------------------------------------------- #


def _load_json(p: Path) -> Optional[Any]:
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def pool_views(workspace: Path, snap_id: str, cluster: scope.Cluster) -> dict[str, PoolView]:
    snap = Path(workspace) / "snapshots" / snap_id
    summary = _load_json(snap / "verdict" / "summary.json") or {}
    record = _load_json(snap / "snapshot.json") or {}
    variables = {p.get("pool_id"): (p.get("variables") or {}) for p in record.get("pools") or []}
    out = {}
    for pool in cluster.pools:
        s = (summary.get("pools") or {}).get(pool.id) or {}
        v = variables.get(pool.id) or {}
        epps, why = None, None
        if not s:
            why = "the day has no verdict of record for this pool"
        elif s.get("epp_rules_stopped"):
            why = ("the traffic check stopped this pool's EPP rules that day "
                   f"(traffic {s.get('traffic_status')}), so which EPP served it is not known")
        else:
            epps = list(s.get("epps_in_use") or []) or None
            if epps is None:
                why = "the verdict names no EPP in use for this pool"
        match = (s.get("epp_match") if epps else None)
        swaps: list = []
        if epps:
            epps, match, swaps = _user_side(snap, snap_id, pool, epps, match)
        hpath = state_names.output_file(snap / "verdict" / pool.id / "headroom")
        # A declared label is used even when cluster.yaml names no other
        # pool in the namespace: an InferencePool the owner did not pick
        # may still serve there (#400). The day's saved label comes first;
        # a day that did not see the namespace as shared saved none.
        label = v.get("server_label") if cluster.shares_namespace(pool.id) else None
        if not label and pool.server_label is not None:
            label = {"name": pool.server_label.name, "value": pool.server_label.value}
        out[pool.id] = PoolView(
            pool=pool, shared_namespace=cluster.shares_namespace(pool.id),
            server_label=label,
            epps=epps, epp_why=why, headroom=_load_json(hpath),
            epp_match=match, epp_swaps=tuple(swaps),
            headroom_file=(f"snapshots/{snap_id}/verdict/{pool.id}/headroom/{hpath.name}"
                           if hpath.is_file() else None))
    return out


def _user_side(snap: Path, snap_id: str, pool: scope.Pool, epps: list[str],
               match: Optional[Mapping[str, Any]]
               ) -> tuple[list[str], Optional[Mapping[str, Any]], list]:
    """The EPPs whose numbers stand for the pool (ascender/epp_twins.py)."""
    from ascender import epp_twins
    label = str(match["label"]) if match else EPP_LABEL
    names = list(match.get("values") or []) if match else list(epps)
    used, notes = epp_twins.user_side(Series(snap).scoped(pool.namespace), snap_id,
                                      pool.namespace, label, names)
    if used == names:
        return epps, match, notes
    if match:
        return used, dict(match, values=used), notes
    return used, None, notes


def objective_doc(workspace: Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    p = Path(workspace) / "objective.yaml"
    if not p.is_file():
        return None, None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise ObjectiveError(f"objective.yaml is not valid YAML{line}") from None
    if not isinstance(doc, dict):
        raise ObjectiveError(f"objective.yaml must be a mapping, not a {type(doc).__name__}")
    return doc, hashlib.sha256(p.read_bytes()).hexdigest()


def _day_row(g: Mapping[str, Any], view: PoolView, series: Series, day: str
             ) -> dict[str, Any]:
    """One goal's result for the whole day."""
    row: dict[str, Any] = {"id": g.get("id"), "what": g.get("what"),
                           "metric": g.get("metric"), "target": g.get("target"),
                           "priority": g.get("priority")}
    try:
        op, target, unit = parse_target(g.get("target"))
    except GoalError as exc:
        return dict(row, result="not known", why=str(exc))
    m, why = parse_measure(g)
    if m is None:
        return dict(row, result="not known", why=why)
    raw, facts_ = _compute(m, view, series, day)
    if raw is None:
        return dict(row, result="not known", why=facts_.pop("why"),
                    measure=m.kind, **({"facts": facts_} if facts_ else {}))
    value, vunit = _in_unit(raw, m, unit)
    return dict(row, result="met" if _meets(value, op, target) else "missed",
                value=value, unit=vunit, value_text=_fmt(value, vunit),
                measure=m.kind, facts=facts_)


#: A busy set's fewest requests when the goal's own SLO rule gives no number
#: (a lower limit, like a hit rate over 50%): the p95 figure, 5 / 0.05.
SET_MIN_REQUESTS = 100
SET_WORDS = {"pressure": "during busy periods", "peak": "in the busiest hour"}


def _set_min_requests(g: Mapping[str, Any], pool_doc: Mapping[str, Any],
                      lim: Optional[Mapping[str, Any]]) -> tuple[int, str]:
    """(min_requests, where it came from): the SLO check's rule (slo.py)."""
    from ascender import slo
    try:
        own = slo.settings(g, pool_doc).get("min_requests")
    except slo.SloError:
        own = None
    if own:
        return int(own), "the goal's min_requests"
    if lim:
        return (math.ceil(slo.BAD_FOR_A_MISS / lim["allowed"] - 1e-9),
                f"enough that {slo.BAD_FOR_A_MISS} bad requests make a miss")
    return SET_MIN_REQUESTS, (f"the target is not an upper limit: {SET_MIN_REQUESTS}, as for "
                              "a p95")


def _worst(rows: list[dict[str, Any]], op: str, target: float) -> Optional[dict[str, Any]]:
    judged = [r for r in rows if r.get("value") is not None and r.get("result") != "not known"]
    if not judged:
        return None
    if op in ("<", "<="):
        w = max(judged, key=lambda r: (r["value"], r["id"]))
    elif op in (">", ">="):
        w = min(judged, key=lambda r: (r["value"], r["id"]))
    else:
        w = max(judged, key=lambda r: (abs(r["value"] - target), r["id"]))
    return {k: w[k] for k in ("id", "start_text", "end_text", "value_text", "result")}


def judge_set(g: Mapping[str, Any], view: PoolView, series: Series, day: str,
              wins: list[Mapping[str, Any]], pool_doc: Mapping[str, Any], *,
              cache: Any = None) -> dict[str, Any]:
    """One goal on one window set: the windows added together, and each alone."""
    from ascender import slo
    try:
        op, target, unit = parse_target(g.get("target"))
    except GoalError as exc:
        return {"result": "not known", "why": str(exc)}
    m, why = parse_measure(g)
    if m is None:
        return {"result": "not known", "why": why}
    head: dict[str, Any] = {"windows": len(wins),
                            "minutes": round(sum(w["end"] - w["start"] for w in wins) / 60.0, 1)}
    if m.kind == "headroom":
        return dict(head, result="not known", why="a whole-day figure from the headroom tool")
    spans = [(float(w["start"]), float(w["end"])) for w in wins]
    parts, why = span_parts(m, view, series, day, spans)
    if parts is None:
        return dict(head, result="not known", why=why)
    lim, lwhy = slo._limit(m, str(g.get("target")))
    min_req, min_from = _set_min_requests(g, pool_doc, lim)
    rows = []
    for w, p in zip(wins, parts):
        row: dict[str, Any] = {"id": w["id"], "start_text": w["start_text"],
                               "end_text": w["end_text"]}
        if "why" in p:
            rows.append(dict(row, result="not known", why=p["why"],
                             **({"gap": True} if p.get("missing") == windows.GAP else {})))
            continue
        row["requests"] = round(p["requests"])
        v, _b, _d = _part_value(m, [p])
        if v is not None:
            value, vunit = _in_unit(v, m, unit)
            row.update(value=value, value_text=_fmt(value, vunit))
        if p["requests"] < min_req:
            rows.append(dict(row, result="not known",
                             why=f"{p['requests']:g} requests, fewer than min_requests "
                                 f"({min_req})"))
        elif v is None:
            rows.append(dict(row, result="not known", why="no requests in the window"))
        else:
            rows.append(dict(row, result="met" if _meets(row["value"], op, target)
                             else "missed"))
    known = [p for p in parts if "why" not in p]
    out: dict[str, Any] = dict(head, windows_read=len(known), min_requests=min_req,
                               min_requests_from=min_from, per_window=rows)
    if not known:
        return dict(out, result="not known",
                    why=(f"no window could be read ({rows[0].get('why')})" if rows
                         else "no window"))
    req = sum(p["requests"] for p in known)
    out["requests"] = round(req)
    if len(known) < len(parts):
        out["note"] = (f"{len(parts) - len(known)} of the {len(parts)} windows could not be "
                       "read; the rest are judged")
    v, buckets, dropped = _part_value(m, known)
    if dropped:
        out["edges_dropped"] = list(dropped)
    if v is not None:
        value, vunit = _in_unit(v, m, unit)
        out.update(value=value, unit=vunit, value_text=_fmt(value, vunit))
    if lim is not None:
        out["allowed_share"] = round(lim["allowed"], 6)
        share = None
        if m.kind == "epp_ratio":
            share = v
        elif buckets:
            sh = windows.share_over(buckets, lim["threshold"])
            share = sh.value
            if sh.value is None:
                out["share_why"] = sh.why
        if share is not None:
            out["share_over_target"] = round(share, 6)
    else:
        out["share_why"] = lwhy
    worst = _worst(rows, op, target)
    if worst:
        out["worst"] = worst
    if req < min_req:
        return dict(out, result="not known",
                    why=f"{req:g} requests in the windows, fewer than min_requests ({min_req})")
    if v is None:
        return dict(out, result="not known", why="no requests in the windows")
    out["result"] = "met" if _meets(out["value"], op, target) else "missed"
    if out["result"] == "missed" and worst is not None and cache is not None:
        w = next(x for x in wins if x["id"] == worst["id"])
        out["context"] = slo.context(cache, day, view, series, None, 0, None,
                                     spans=[(float(w["start"]), float(w["end"]))])
    return out


def busy_sets(g: Mapping[str, Any], view: PoolView, series: Series, day: str,
              bpool: Optional[Mapping[str, Any]], pool_doc: Mapping[str, Any], *,
              cache: Any = None) -> dict[str, Any]:
    """The goal's `sets` block, one entry per busy window set of the day."""
    if bpool is None:
        return {"pressure": {"result": "not known",
                             "why": "busy.json has no entry for this pool"}}
    out: dict[str, Any] = {}
    res = bpool.get("result")
    wins = (bpool.get("sets") or {}).get("pressure") or []
    if res == "none":
        from ascender import busy as busymod
        out["pressure"] = {"result": "none", "why": busymod.none_words(bpool)}
    elif res not in ("found", "all day") or not wins:
        out["pressure"] = {"result": "not known",
                           "why": f"busy periods not known: {bpool.get('why') or 'no windows'}"}
    else:
        out["pressure"] = judge_set(g, view, series, day, wins, pool_doc, cache=cache)
        if res == "all day":
            out["pressure"]["busy_most_of_day"] = True
    pr = bpool.get("peak_result")
    if pr == "found" and (bpool.get("sets") or {}).get("peak"):
        out["peak"] = judge_set(g, view, series, day, bpool["sets"]["peak"], pool_doc,
                                cache=cache)
    elif pr == "not known":
        out["peak"] = {"result": "not known",
                       "why": f"the busiest hour is not known: {bpool.get('peak_why')}"}
    return out


def set_words(name: str, b: Mapping[str, Any]) -> str:
    """One set's result in words: "missed during busy periods (6.8 s over
    42 min in 3 windows; worst 14:20-14:55 UTC)"."""
    where = SET_WORDS.get(name, f"in the {name} windows")
    res = b.get("result")
    if res == "none":
        # the why says when only part of the day was read
        return str(b.get("why") or "no busy period today")
    if res == "not known":
        return f"not known {where} ({b.get('why')})"
    if name == "peak":
        w = (b.get("per_window") or [{}])[0]
        return (f"{res} {where} ({b.get('value_text')}, {w.get('start_text')}-"
                f"{w.get('end_text')} UTC)")
    n = b.get("windows")
    part = (f"{res} {where} ({b.get('value_text')} over {b.get('minutes'):g} min in {n} "
            f"window{'s' if n != 1 else ''}")
    w = b.get("worst")
    if res == "missed" and w:
        part += f"; worst {w['start_text']}-{w['end_text']} UTC"
    part += ")"
    if b.get("busy_most_of_day"):
        part += "; busy most of the day"
    return part


def day_and_busy_words(g: Mapping[str, Any]) -> Optional[str]:
    """"met over the day (2.1 s); missed during busy periods (...)", or None
    when the row has no busy sets."""
    sets = g.get("sets") or {}
    if not sets:
        return None
    day = (f"{g['result']} over the day ({g.get('value_text')})"
           if g.get("result") != "not known" else f"not known over the day ({g.get('why')})")
    return "; ".join([day] + [set_words(k, sets[k]) for k in ("pressure", "peak") if k in sets])


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
              cache: Any = None) -> dict[str, Any]:
    """One day's goals. `cache`: an slo.Cache shared across days (a replay)."""
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    try:
        objective, digest = objective_doc(ws)
    except ObjectiveError as exc:
        raise GoalError(str(exc)) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise GoalError(f"objective.yaml can't be read: {exc}") from exc
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "objective": {"file": "objective.yaml", "sha256": digest,
                                         "status": (objective or {}).get("status")},
                           "pools": {}}
    from ascender import busy, slo
    views = pool_views(ws, snap_id, cluster)
    series = Series(ws / "snapshots" / snap_id)
    if cache is None:
        cache = slo.Cache(ws, cluster)
    cache.seed(snap_id, views, series)
    bdoc = busy.read(ws, snap_id)
    if bdoc is not None:
        bp = busy.path_for(ws, snap_id)
        doc["busy"] = {"file": f"snapshots/{snap_id}/verdict/{busy.FILE}",
                       "sha256": hashlib.sha256(bp.read_bytes()).hexdigest()}
    for pool in cluster.pools:
        goals = (((objective or {}).get("pools") or {}).get(pool.id) or {}).get("goals")
        if not goals:
            doc["pools"][pool.id] = {
                "goals": [], "why": ("no objective.yaml" if objective is None
                                     else "objective.yaml has no goals for this pool")}
            continue
        rows = []
        pool_doc = ((objective or {}).get("pools") or {}).get(pool.id) or {}
        here = series.scoped(pool.namespace)
        for g in goals:
            row = _day_row(g, views[pool.id], here, snap_id)
            row["slo"] = slo.judge(ws, snap_id, g, pool_doc, views[pool.id], here,
                                   cluster=cluster, cache=cache)
            if bdoc is not None:
                row["sets"] = busy_sets(g, views[pool.id], here, snap_id,
                                        (bdoc.get("pools") or {}).get(pool.id), pool_doc,
                                        cache=cache)
            rows.append(row)
        doc["pools"][pool.id] = {"goals": rows,
                                 **({"epp_swaps": list(views[pool.id].epp_swaps)}
                                    if views[pool.id].epp_swaps else {})}
    return doc


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    return _load_json(path_for(workspace, snap_id))


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/goals.json, then the snapshot's file list. Unchanged content
    leaves both as they are."""
    from ascender.snapshot import manifest
    return manifest.write_verdict(path_for(workspace, str(doc["snapshot_id"])), doc)


def run(workspace: Path, snap_id: str, *, redo: bool = False,
        cluster: Optional[scope.Cluster] = None) -> tuple[dict[str, Any], bool]:
    """(the day's result, whether it was checked now). A day with a result
    keeps it unless `redo`."""
    old = read(workspace, snap_id)
    if old is not None and not redo:
        return old, False
    if not (Path(workspace) / "snapshots" / snap_id / "verdict" / "summary.json").is_file():
        raise GoalError(f"{snap_id} has no verdict of record yet")
    doc = check_day(workspace, snap_id, cluster=cluster)
    write(workspace, doc)
    return doc, True


def lines(doc: Mapping[str, Any]) -> list[str]:
    from ascender import slo
    out = []
    for pid, p in (doc.get("pools") or {}).items():
        if not p.get("goals"):
            out.append(f"{pid}: no goals checked ({p.get('why')})")
        for g in p.get("goals") or []:
            tail = g.get("value_text") if g["result"] != "not known" else g.get("why")
            out.append(f"{pid} {g['id']}: {g['result']} ({tail}; target {g['target']})")
            out += [f"{pid} {g['id']}   {line}" for line in slo.lines(g.get("slo"))]
            words = day_and_busy_words(g)
            if words:
                out.append(f"{pid} {g['id']}   busy: {words}")
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    if args.redo:
        # an old day gets its busy windows too, so its goals are judged on them
        from ascender import busy
        try:
            busy.run(ws, args.day)
        except (busy.BusyError, OSError, ValueError) as exc:
            print(f"  busy periods: not found ({exc}); the goals are judged on the day only")
    try:
        doc, ran = run(ws, args.day, redo=args.redo)
    except GoalError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Goals for {args.day}" + ("" if ran else " (already checked; --redo to check again)")
          + ":")
    for line in lines(doc):
        print(f"  {line}")
    from ascender import waste
    try:
        wdoc, _ran = waste.run(ws, args.day, redo=args.redo)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"  waste check: STOPPED: {exc}")
        return 1
    for line in waste.lines(wdoc):
        print(f"  {line}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("goals", help="check each pool's goals against one day's snapshot "
                                     "(offline)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    p.add_argument("--redo", action="store_true", help="check again even if checked before")
    p.set_defaults(func=_cmd)
