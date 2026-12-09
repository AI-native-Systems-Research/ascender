"""The step reader: one stored day's series, one value per 30 s step.

Shared by the stall check (`ascender/stalls.py`) and the router failover
check (item 2). It holds no check logic and no targets. It reads only the
snapshot's `series/` folder, never the cluster.

A day is the recorder's day: from 00:00 UTC, one point per series every
30 s (`ascender/recorder/rawdata.py`), so 2880 steps (STEPS). Step `i`
starts at `i * 30` seconds after midnight. A point before 00:00 or from the
next day (a "so far" capture holds the last 24 hours) is outside the day
and left out.

The interface (item 2 builds on it; keep it as it is):

    STEPS, STEP_S                 2880 steps of 30 s
    folder(metric)                the folder under series/ that holds a metric
                                  (the recorder writes ":" as "_")
    step_of(t, day)               the step an epoch time falls in (may be
                                  below 0 or STEPS and up: outside the day)
    at(i)                         "HH:MM:SS" at the start of step i

    gauge_steps(series, metric, day, by=(), keep=None, how="max") -> StepTable
        One value per step per group: the group's series at that step put
        together by `how` ("max", "min", "sum" or "mean"). None where no
        series of the group has a point. A NaN point is no point.
    counter_steps(series, metric, day, by=(), keep=None,
                  max_step_s=windows.MAX_STEP_S, drops="restart") -> CounterTable
        Per step, the increase from a series' point at that step to its next
        point, summed over the group's series. A step down follows
        `windows.DROPS[drops]` (by default `windows._step`: a restart, so the
        new value is the increase), so the numbers add up to the goal
        check's. Marks per group and per series:
            reset[i]  a series went down arriving at step i (it restarted)
            gap[i]    a series has no point for longer than `max_step_s`
                      across step i; the increase over the gap is in the
                      gap's first step (as windows.py counts it), so a
                      reader that needs the step's own number checks `gap`
                      (CounterRow.known)
        A group's value is None at a step where none of its series has a
        point with a next point. The day's last step (23:59:30) has no next
        point in the stored day, so it is None, as windows.py counts it.
    presence(series, metric, day, by=(), keep=None) -> {group: Presence}
    presence_of(table) -> {group: Presence}
        When each group has points: the steps, the first and the last, and
        each of its series' own first and last step (a pod that came back
        with a new address is a new series in the same group).
    runs(flags, min_len=1, join=1) -> [(start, end)]
        Flagged steps as runs (end not included). Runs shorter than
        `min_len` are dropped first; then runs less than `join` steps apart
        are joined (the steps between them count). join=1 joins nothing;
        `tiers.moments` joins with join=2.
    join_spans(spans, join) -> [(start, end)]
        The same join for spans already found.
    clip(rows, start, end, context) -> dict
        The evidence slice: each row from `context` steps before `start` to
        `context` steps after `end`, cut at the day's edges (and says so),
        values rounded.

`keep(labels) -> bool` filters series as in windows.py (for example
`windows.in_namespace(ns)`). `by` names the labels that make a group; a
label a series does not have counts as "". A table whose metric is not
stored, or none of whose series is kept, is not known (`missing`, `why`),
as in windows.py: missing is never zero.

Same input, same output: no clock time, and every result is sorted. A
metric is read one chunk file at a time, oldest first.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from ascender import windows as wr

STEP_S = wr.STEP_S
STEPS = wr.DAY_S // wr.STEP_S
HOWS = ("max", "min", "sum", "mean")

Group = tuple[str, ...]
Day = Union[date, str]


def folder(metric: str) -> str:
    """The series/ folder of a metric: the recorder writes ":" as "_"."""
    return metric.replace(":", "_")


def step_of(t: float, day: Day) -> int:
    return int(math.floor((float(t) - wr.day_start(day)) / STEP_S + 1e-9))


def at(i: int) -> str:
    s = int(i) * STEP_S
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


@dataclass(frozen=True)
class SeriesSpan:
    """One series of a table: its labels, its group, its first and last step
    in the day (None when it has no point in the day)."""
    labels: Mapping[str, str]
    group: Group
    first: Optional[int]
    last: Optional[int]
    #: counters only: the steps where it went down, and its gaps (start, end)
    resets: tuple[int, ...] = ()
    gaps: tuple[tuple[int, int], ...] = ()


@dataclass
class StepTable:
    """A gauge's value per step: one list of STEPS per group."""
    metric: str
    by: tuple[str, ...]
    groups: dict[Group, list[Optional[float]]] = field(default_factory=dict)
    series: list[SeriesSpan] = field(default_factory=list)
    missing: Optional[str] = None
    why: Optional[str] = None

    @property
    def known(self) -> bool:
        return self.missing is None


@dataclass
class CounterRow:
    """One group's counter per step."""
    values: list[Optional[float]]
    reset: list[bool]
    gap: list[bool]

    def known(self, i: int) -> Optional[float]:
        """The step's own increase, or None (no point, or inside a gap)."""
        return None if self.gap[i] else self.values[i]


@dataclass
class CounterTable:
    metric: str
    by: tuple[str, ...]
    groups: dict[Group, CounterRow] = field(default_factory=dict)
    series: list[SeriesSpan] = field(default_factory=list)
    missing: Optional[str] = None
    why: Optional[str] = None

    @property
    def known(self) -> bool:
        return self.missing is None


@dataclass(frozen=True)
class Presence:
    """When one group has points that day."""
    steps: tuple[bool, ...]
    first: Optional[int]
    last: Optional[int]
    #: each series of the group, by its first step: (labels, first, last)
    series: tuple[tuple[Mapping[str, str], int, int], ...] = ()


def _group(lab: Mapping[str, str], by: Sequence[str]) -> Group:
    return tuple(str(lab.get(x, "")) for x in by)


def _not_known(series: wr.Series, metric: str, any_data: bool) -> tuple[str, str]:
    if not any_data:
        return (wr.NO_SERIES, f"no raw data for {metric} in the snapshot "
                              f"(series/{folder(metric)})")
    return wr.NO_SERIES, f"none of {metric}'s series is the pool's"


def gauge_steps(series: wr.Series, metric: str, day: Day, by: Iterable[str] = (),
                keep: Optional[wr.Keep] = None, how: str = "max") -> StepTable:
    """One value per step per group (see the module's notes)."""
    if how not in HOWS:
        raise ValueError(f"how must be one of {HOWS}")
    by = tuple(by)
    t0 = wr.day_start(day)
    out = StepTable(metric, by)
    acc: dict[Group, list[Any]] = {}
    count: dict[Group, list[int]] = {}
    spans: dict[tuple, list[Any]] = {}
    any_data = False
    for chunk in series.chunks(folder(metric)):
        any_data = True
        for lab, pts in chunk:
            if keep is not None and not keep(lab):
                continue
            g = _group(lab, by)
            if g not in acc:
                acc[g] = [None] * STEPS
                count[g] = [0] * STEPS
            arr, cnt = acc[g], count[g]
            k = tuple(sorted(lab.items()))
            span = spans.setdefault(k, [lab, g, None, None])
            for t, v in pts:
                if math.isnan(v):
                    continue
                i = int(math.floor((t - t0) / STEP_S + 1e-9))
                if not 0 <= i < STEPS:
                    continue
                span[2] = i if span[2] is None else min(span[2], i)
                span[3] = i if span[3] is None else max(span[3], i)
                if arr[i] is None:
                    arr[i] = v
                elif how == "max":
                    arr[i] = max(arr[i], v)
                elif how == "min":
                    arr[i] = min(arr[i], v)
                else:
                    arr[i] += v
                cnt[i] += 1
    if not acc:
        out.missing, out.why = _not_known(series, metric, any_data)
        return out
    for g in sorted(acc):
        arr = acc[g]
        if how == "mean":
            arr = [None if v is None else v / count[g][i] for i, v in enumerate(arr)]
        out.groups[g] = arr
    out.series = sorted((SeriesSpan(dict(s[0]), s[1], s[2], s[3]) for s in spans.values()),
                        key=lambda s: (s.group, s.first if s.first is not None else -1,
                                       tuple(sorted(s.labels.items()))))
    return out


def counter_steps(series: wr.Series, metric: str, day: Day, by: Iterable[str] = (),
                  keep: Optional[wr.Keep] = None, max_step_s: float = wr.MAX_STEP_S,
                  drops: str = "restart") -> CounterTable:
    """Per step increase per group, with reset and gap marks (see the
    module's notes)."""
    step = wr.DROPS[drops]
    by = tuple(by)
    t0 = wr.day_start(day)
    out = CounterTable(metric, by)
    rows: dict[Group, CounterRow] = {}
    last: dict[tuple, tuple[float, float]] = {}
    info: dict[tuple, dict[str, Any]] = {}
    any_data = False
    for chunk in series.chunks(folder(metric)):
        any_data = True
        for lab, pts in chunk:
            if keep is not None and not keep(lab):
                continue
            g = _group(lab, by)
            if g not in rows:
                rows[g] = CounterRow([None] * STEPS, [False] * STEPS, [False] * STEPS)
            row = rows[g]
            k = tuple(sorted(lab.items()))
            s = info.setdefault(k, {"labels": lab, "group": g, "first": None, "last": None,
                                    "resets": [], "gaps": []})
            prev = last.get(k)
            for tb, b in pts:
                if math.isnan(b):
                    continue
                j = int(math.floor((tb - t0) / STEP_S + 1e-9))
                if 0 <= j < STEPS:
                    s["first"] = j if s["first"] is None else min(s["first"], j)
                    s["last"] = j if s["last"] is None else max(s["last"], j)
                if prev is None:
                    prev = (tb, b)
                    continue
                ta, a = prev
                if tb <= ta:
                    continue
                prev = (tb, b)
                i = int(math.floor((ta - t0) / STEP_S + 1e-9))
                if b < a and 0 <= j < STEPS:
                    row.reset[j] = True
                    s["resets"].append(j)
                if not 0 <= i < STEPS:
                    continue
                d = step(a, b)
                row.values[i] = d if row.values[i] is None else row.values[i] + d
                if tb - ta > max_step_s:
                    end = min(STEPS - 1, j - 1 if 0 <= j <= STEPS else STEPS - 1)
                    for x in range(i, max(i, end) + 1):
                        row.gap[x] = True
                    s["gaps"].append((i, max(i, end) + 1))
            if prev is not None:
                last[k] = prev
    if not rows:
        out.missing, out.why = _not_known(series, metric, any_data)
        return out
    out.groups = {g: rows[g] for g in sorted(rows)}
    out.series = sorted((SeriesSpan(dict(s["labels"]), s["group"], s["first"], s["last"],
                                    tuple(sorted(set(s["resets"]))), tuple(s["gaps"]))
                         for s in info.values()),
                        key=lambda s: (s.group, s.first if s.first is not None else -1,
                                       tuple(sorted(s.labels.items()))))
    return out


def presence_of(table: Union[StepTable, CounterTable]) -> dict[Group, Presence]:
    """When each group of an already-read table has points."""
    out: dict[Group, Presence] = {}
    per: dict[Group, list[SeriesSpan]] = {}
    for s in table.series:
        per.setdefault(s.group, []).append(s)
    for g in table.groups:
        steps = [False] * STEPS
        if isinstance(table, StepTable):
            steps = [v is not None for v in table.groups[g]]
        mine = [s for s in per.get(g, []) if s.first is not None]
        if isinstance(table, CounterTable):
            # a counter's point at step i shows as a value at i (it has a next
            # point) or as its series' last step
            row = table.groups[g]
            steps = [v is not None for v in row.values]
            for s in mine:
                steps[s.last] = True
        idx = [i for i, x in enumerate(steps) if x]
        out[g] = Presence(tuple(steps), idx[0] if idx else None, idx[-1] if idx else None,
                          tuple(sorted(((s.labels, s.first, s.last) for s in mine),
                                       key=lambda x: (x[1], x[2], tuple(sorted(x[0].items()))))))
    return out


def presence(series: wr.Series, metric: str, day: Day, by: Iterable[str] = (),
             keep: Optional[wr.Keep] = None) -> dict[Group, Presence]:
    """When each group's series has points that day ({} when none is stored)."""
    t = gauge_steps(series, metric, day, by=by, keep=keep, how="max")
    return presence_of(t) if t.known else {}


def join_spans(spans: Iterable[tuple[int, int]], join: int) -> list[tuple[int, int]]:
    """Spans (end not included) less than `join` steps apart, joined."""
    out: list[list[int]] = []
    for s, e in sorted(spans):
        if out and s - out[-1][1] < join:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def runs(flags: Sequence[Any], min_len: int = 1, join: int = 1) -> list[tuple[int, int]]:
    """Flagged steps as runs (see the module's notes)."""
    raw: list[tuple[int, int]] = []
    start = None
    for i, f in enumerate(list(flags) + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            raw.append((start, i))
            start = None
    return join_spans([r for r in raw if r[1] - r[0] >= min_len], join)


def _round(v: Optional[float], digits: int) -> Optional[float]:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    r = round(float(v), digits)
    return int(r) if r == int(r) and abs(r) < 1e15 else r


def clip(rows: Mapping[str, Sequence[Optional[float]]], start: int, end: int,
         context: int, *, digits: int = 3) -> dict[str, Any]:
    """The steps from `context` before `start` to `context` after `end` (end
    not included) of each row, cut at the day's edges."""
    n = min((len(r) for r in rows.values()), default=STEPS)
    lo, hi = max(0, start - context), min(n, end + context)
    return {"from": at(lo), "to": at(hi) if hi < STEPS else "24:00:00", "step_s": STEP_S,
            "steps": hi - lo, "first_step": lo,
            "cut_at_start": start - context < 0, "cut_at_end": end + context > n,
            "rows": {name: [_round(v, digits) for v in list(r)[lo:hi]]
                     for name, r in sorted(rows.items())}}


def median_of(rows: Iterable[Sequence[Optional[float]]], n: int = STEPS) -> list[Optional[float]]:
    """Per step, the median of the rows that have a value there (None when none)."""
    rows = list(rows)
    out: list[Optional[float]] = []
    for i in range(n):
        vals = [r[i] for r in rows if r[i] is not None]
        out.append(statistics.median(vals) if vals else None)
    return out
