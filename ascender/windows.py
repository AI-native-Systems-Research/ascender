"""The window reader: one stored day's series as numbers per group and per window.

The SLO check and the workload shape alert both read stored days through
this module. It holds no check
logic and no targets. It reads only the snapshot's `series/` folder, never
the cluster.

A day is the recorder's day: from 00:00 UTC, one point per series every
30 s (`ascender/recorder/rawdata.py`). A window is any length that divides
the day and is a whole number of steps: `1h` gives 24 windows. Or the
windows are given as spans: `spans=[(start, end), ...]`, in epoch seconds,
the end not included, on 30 s step lines inside the day, sorted and not
overlapping. Spans can have any length and need not touch (the busy
periods of `ascender/busy.py`). A step whose first point is in no span is
counted nowhere; a gap that reaches into a span still marks that span.

How the numbers are made:

    increase    a counter's increase is the sum of its steps, and a step
                where it went down (a restart) counts its new value, as the
                goal check always did. A step belongs to the window its
                first point is in, so the step from 00:59:30 to 01:00:00 is
                in the 00:00 window. The day's last step (23:59:30 to the
                next day's 00:00) is in no stored file, so it is counted
                nowhere, by the daily figure either.
    buckets     a histogram's `_bucket` series, the increase of each `le`
                added up over the group's series: {le: count}, cumulative.
                Two builds of one exporter may use different edges. Adding
                cumulative counts at an edge only some series have gives a
                count that is too low there, so per group and window only
                the edges every series with requests in it has are kept; the
                others are listed in the reading's `edges_dropped`. A
                series' edges are the `le` values it has that day.
    requests    the `+Inf` bucket of a window (or the `_count` counter).
    share over  the share of a window's requests over a threshold, from its
                buckets. Exact when the threshold is a bucket edge;
                otherwise read by a straight line inside the bucket, and
                marked so.
    quantile    read from cumulative buckets by straight lines, as the goal
                check always did.

Missing is never zero. A reading that cannot be made is "not known", and
says which of these it is:

    no series   the snapshot holds no raw data for the metric, or none of
                it is the pool's (after the filter)
    no points   the group has no step that starts in the window
    gap         one of the group's series has no point for longer than
                `max_step_s` across the window, so what happened in it
                cannot be told

A summed series has no `__name__` (see `ascender/recorder/summed.py`): the
metric's name is always the folder's. Chunk files with the namespace in
their names (`0000.<namespace>.json.gz`) are read like the others, so a
filter on the `namespace` label keeps a pool's series. A pool's checks read
through `Series.scoped(namespace)`, which skips the files named for another
namespace: the recorder asks each such file for that namespace alone (by
`namespace`, or `exported_namespace` for GPU metrics), so none of its series
is the pool's. Files with no namespace in the name are always read.

Same input, same output: no clock time, and every result is sorted.

A table is read one chunk file at a time, oldest first, keeping only each
series' last point to join it to the next chunk. A day of the EPP's summed
histograms is millions of points; held whole, one metric is over 1 GB.
"""
from __future__ import annotations

import bisect
import gzip
import json
import math
import re
from array import array
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Union

#: The recorder's step between points, in seconds.
STEP_S = 30
DAY_S = 24 * 3600
#: A longer step than this, inside one series, is a gap.
MAX_STEP_S = 2 * STEP_S

NO_SERIES = "no series"
NO_POINTS = "no points"
GAP = "gap"
MISSING = (NO_SERIES, NO_POINTS, GAP)

Points = list[tuple[float, float]]
Rows = list[tuple[dict[str, str], Points]]
Keep = Callable[[Mapping[str, str]], bool]

_LENGTH = re.compile(r"^\s*(\d+)\s*(s|m|h|d)\s*$")
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": DAY_S}


# --------------------------------------------------------------------------- #
# Reading the snapshot
# --------------------------------------------------------------------------- #


class Series:
    """A snapshot's raw data, read once per metric.

    `scoped(namespace)` gives a view for one pool's checks: it reads only
    the chunk files with no namespace in the name and those named for that
    namespace. `files` still lists every file, so "nothing stored" and
    "nothing of the pool's" read as before. The view shares this object's
    cache (`_cache`), so clearing it clears the views too."""

    def __init__(self, snapshot: Path) -> None:
        self.root = Path(snapshot) / "series"
        self.namespace: Optional[str] = None
        self._cache: dict[Any, Optional[Rows]] = {}
        self._views: dict[str, Series] = {}

    def scoped(self, namespace: Optional[str]) -> "Series":
        """This snapshot, read for one namespace (None: every namespace)."""
        if namespace is None or namespace == self.namespace:
            return self
        if self.namespace is not None:
            raise ValueError(f"a view for {self.namespace} cannot be scoped to {namespace}")
        view = self._views.get(namespace)
        if view is None:
            view = Series.__new__(Series)
            view.root, view.namespace = self.root, namespace
            view._cache, view._views = self._cache, {}
            self._views[namespace] = view
        return view

    def files(self, metric: str) -> list[Path]:
        d = self.root / metric
        return sorted(d.glob("*.json.gz")) if d.is_dir() else []

    def _read(self, fs: list[Path]) -> list[Path]:
        """Of a metric's files, the ones this view reads (all, unscoped)."""
        if self.namespace is None:
            return fs
        return [f for f in fs if file_namespace(f) in (None, self.namespace)]

    def _cached(self, metric: str) -> tuple[bool, Optional[Rows]]:
        """(found, rows): the metric read whole, or read for this view."""
        if metric in self._cache:
            return True, self._cache[metric]
        key = (metric, self.namespace)
        if self.namespace is not None and key in self._cache:
            return True, self._cache[key]
        return False, None

    def get(self, metric: str) -> Optional[Rows]:
        """[(labels, points)] with each series joined across chunk files, or
        None when the snapshot holds no raw data for the metric. A scoped
        view gives [] when every file is another namespace's."""
        found, rows = self._cached(metric)
        if found:
            return rows
        fs = self.files(metric)
        if not fs:
            self._cache[metric] = None
            return None
        read = self._read(fs)
        # skipping no file reads the metric whole: kept for every view
        key = metric if len(read) == len(fs) else (metric, self.namespace)
        joined: dict[tuple, dict[float, float]] = defaultdict(dict)
        labels: dict[tuple, dict[str, str]] = {}
        for f in read:
            for lab, pts in read_chunk(f):
                k = tuple(sorted(lab.items()))
                labels[k] = lab
                joined[k].update(pts)
        out = [(labels[k], sorted(pts.items())) for k, pts in sorted(joined.items())]
        self._cache[key] = out
        return out

    def chunks(self, metric: str) -> Iterable[Rows]:
        """The metric's chunk files one at a time, oldest first (the file
        names start with HHMM), so a day is read without holding all of it.
        A metric already read whole is given as one chunk. A scoped view
        whose files are all another namespace's gives one empty chunk, so a
        reader still sees that the metric is stored."""
        found, rows = self._cached(metric)
        if found:
            if rows is not None:
                yield rows
            return
        fs = self.files(metric)
        read = self._read(fs)
        if fs and not read:
            yield []
            return
        for f in read:
            yield read_chunk(f)


def file_namespace(path: Path) -> Optional[str]:
    """The namespace a chunk file is named for (`<HHMM>.<namespace>.json.gz`),
    or None (`<HHMM>.json.gz`). Metric names, HHMM and namespaces hold no
    "." (ascender/recorder/rawdata.py `_chunk_path`)."""
    name = Path(path).name
    if not name.endswith(".json.gz"):
        return None
    parts = name[:-len(".json.gz")].split(".")
    return parts[1] if len(parts) == 2 else None


def read_chunk(path: Path) -> Rows:
    """One stored reply: [(labels, points)], each series' points sorted."""
    doc = json.loads(gzip.decompress(Path(path).read_bytes()))
    body = doc.get("body", doc) if isinstance(doc, dict) else {}
    out = []
    for r in ((body or {}).get("data") or {}).get("result") or []:
        pts = sorted((float(t), float(v)) for t, v in r.get("values") or [])
        out.append((dict(r.get("metric") or {}), pts))
    return out


# --------------------------------------------------------------------------- #
# The day's arithmetic (one copy; the goal check uses these too)
# --------------------------------------------------------------------------- #


def increase(points: Iterable[tuple[float, float]]) -> float:
    """The sum of the steps; a step down (a restart) counts its new value."""
    pts = list(points)
    return sum(_step(a, b) for (_, a), (_, b) in zip(pts, pts[1:]))


def _step(a: float, b: float) -> float:
    return (b - a) if b >= a else b


def _step_deleted(a: float, b: float) -> float:
    """A sum whose members can be deleted (see DROPS): a step down is a
    member gone, not a restart, so the step adds nothing."""
    return (b - a) if b >= a else 0.0


#: What a step down in a counter means. "restart": the process restarted, so
#: the new value is the increase (Prometheus's rule). "deleted": the series
#: is a sum over a label whose series the exporter deletes (llm-d's
#: flow-control queue series, summed over fairness_id, lose a flow's series
#: when the idle flow is cleaned up), so the drop is a member gone and the
#: step adds nothing; the increase of the members left in that step is lost.
DROPS = {"restart": _step, "deleted": _step_deleted}


def quantile(buckets: Mapping[float, float], q: float) -> Optional[float]:
    """Read a quantile from cumulative buckets (le -> count), by straight lines.
    None when there are no requests, or when the quantile falls in the
    `+Inf` bucket and no finite edge is below it (a histogram with only a
    `+Inf` bucket, as when added series share no finite edge): there is
    no edge to read it from, and 0 would be a made-up value."""
    bs = sorted(buckets.items())
    total = bs[-1][1] if bs else 0.0
    if total <= 0:
        return None
    want = q * total
    prev_le, prev_c = 0.0, 0.0
    for i, (le, c) in enumerate(bs):
        if c >= want:
            if math.isinf(le):
                return prev_le if i else None
            frac = (want - prev_c) / (c - prev_c) if c > prev_c else 0.0
            return prev_le + (le - prev_le) * frac
        prev_le, prev_c = le, c
    return None


def requests(buckets: Optional[Mapping[float, float]]) -> Optional[float]:
    """A window's request count: its `+Inf` bucket, or None."""
    if not buckets or math.inf not in buckets:
        return None
    return buckets[math.inf]


@dataclass(frozen=True)
class Share:
    """The share of requests over a threshold, or "not known" with why."""
    value: Optional[float]
    exact: bool
    requests: Optional[float]
    why: Optional[str] = None


def share_over(buckets: Optional[Mapping[float, float]], threshold: float) -> Share:
    """The share of the window's requests over `threshold`, from cumulative
    buckets. Exact on a bucket edge; between edges, read by a straight line
    inside the bucket (`exact` False). Above the highest finite edge it
    cannot be read."""
    total = requests(buckets)
    if total is None:
        return Share(None, False, None, "no +Inf bucket, so the request count is not known")
    if total <= 0:
        return Share(None, False, total, "no requests in the window")
    finite = sorted((le, c) for le, c in buckets.items() if not math.isinf(le))
    prev_le, prev_c = 0.0, 0.0
    for le, c in finite:
        if math.isclose(le, threshold, rel_tol=1e-9, abs_tol=1e-12):
            return Share(max(0.0, total - c) / total, True, total)
        if le > threshold:
            under = prev_c + (c - prev_c) * (threshold - prev_le) / (le - prev_le)
            return Share(max(0.0, total - under) / total, False, total)
        prev_le, prev_c = le, c
    top = finite[-1][0] if finite else None
    return Share(None, False, total,
                 f"{threshold:g} is above the highest finite bucket edge ({top:g})"
                 if top is not None else "the histogram has only a +Inf bucket")


def add_buckets(parts: Iterable[Optional[Mapping[float, float]]]
                ) -> tuple[dict[float, float], tuple[float, ...]]:
    """Cumulative buckets added up, keeping only the edges every part with
    requests has ({le: count}, the edges dropped). A part with no requests
    adds nothing, so its edges do not matter. Use it wherever buckets from
    different windows, days or series are added."""
    parts = [p for p in parts if p]
    live = [p for p in parts if (requests(p) or 0.0) > 0]
    if not live:
        out: dict[float, float] = defaultdict(float)
        for p in parts:
            for le, c in p.items():
                out[le] += c
        return dict(sorted(out.items())), ()
    common = set(live[0])
    every: set[float] = set(live[0])
    for p in live[1:]:
        common &= set(p)
        every |= set(p)
    out = {le: sum(p.get(le, 0.0) for p in live) for le in sorted(common)}
    return out, tuple(sorted(every - common))


def edges_note(dropped: Iterable[float]) -> Optional[str]:
    """Words for the edges left out, or None."""
    ds = sorted(set(dropped))
    if not ds:
        return None
    return ("the series had different bucket edges, so only the edges all of them have "
            "were used; left out: " + ", ".join(f"{d:g}" for d in ds))


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #


def window_seconds(length: Union[str, int]) -> int:
    """'1h', '30m', '90s', '1d' or a number of seconds. It must divide the
    day and be a whole number of 30 s steps."""
    if isinstance(length, int):
        s = length
    else:
        m = _LENGTH.match(str(length))
        if not m:
            raise ValueError(f"window {length!r} is not like '1h', '30m' or '1d'")
        s = int(m.group(1)) * _UNIT_S[m.group(2)]
    if s <= 0 or DAY_S % s or s % STEP_S:
        raise ValueError(f"window {length!r} ({s} s) must divide the day and be a whole "
                         f"number of {STEP_S} s steps")
    return s


def day_start(day: Union[date, str]) -> float:
    d = date.fromisoformat(day) if isinstance(day, str) else day
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()


def windows(day: Union[date, str], length: Union[str, int]) -> list[tuple[float, float]]:
    """[(start, end)] in epoch seconds, end not included."""
    t0, w = day_start(day), window_seconds(length)
    return [(t0 + i * w, t0 + (i + 1) * w) for i in range(DAY_S // w)]


Spans = list[tuple[float, float]]


def check_spans(day: Union[date, str], spans: Iterable[tuple[float, float]]) -> Spans:
    """The spans as [(start, end)], or ValueError: each on 30 s step lines,
    inside the day, longer than nothing, sorted and not overlapping."""
    t0 = day_start(day)
    out: Spans = []
    for s, e in spans:
        s, e = float(s), float(e)
        if not t0 <= s < e <= t0 + DAY_S:
            raise ValueError(f"span {_hhmm(s)}-{_hhmm(e)} is not inside the day")
        if (s - t0) % STEP_S or (e - t0) % STEP_S:
            raise ValueError(f"span {_hhmm(s)}-{_hhmm(e)} is not on {STEP_S} s step lines")
        if out and s < out[-1][1]:
            raise ValueError("spans must be sorted and must not overlap")
        out.append((s, e))
    if not out:
        raise ValueError("no span given")
    return out


@dataclass(frozen=True)
class Reading:
    """One group's number in one window, or "not known" with why."""
    start: float
    end: float
    #: a float (counters) or {le: count} (buckets); None when not known
    value: Any
    missing: Optional[str] = None
    why: Optional[str] = None
    #: buckets only: the edges left out because not every series had them
    edges_dropped: tuple[float, ...] = ()

    @property
    def known(self) -> bool:
        return self.missing is None


@dataclass(frozen=True)
class Table:
    """A metric's readings for one day: one row of windows per group."""
    metric: str
    by: tuple[str, ...]
    windows: tuple[tuple[float, float], ...]
    #: group key (the `by` labels' values, "" when absent) -> one Reading per window
    groups: dict[tuple[str, ...], tuple[Reading, ...]]
    missing: Optional[str] = None
    why: Optional[str] = None

    @property
    def known(self) -> bool:
        return self.missing is None


def counter_table(series: Series, metric: str, day: Union[date, str],
                  length: Optional[Union[str, int]] = None, *, by: Iterable[str] = (),
                  keep: Optional[Keep] = None, max_step_s: float = MAX_STEP_S,
                  drops: str = "restart",
                  spans: Optional[Iterable[tuple[float, float]]] = None,
                  lump_s: float = math.inf) -> Table:
    """A counter's increase per window, summed over each group's series.
    The windows: equal ones of `length`, or the given `spans`.
    `drops`: what a step down means (DROPS). `lump_s`: see _table."""
    return _table(series, metric, day, length, tuple(by), keep, max_step_s, buckets=False,
                  drops=drops, spans=spans, lump_s=lump_s)


def bucket_table(series: Series, metric: str, day: Union[date, str],
                 length: Optional[Union[str, int]] = None, *, by: Iterable[str] = (),
                 keep: Optional[Keep] = None, max_step_s: float = MAX_STEP_S,
                 drops: str = "restart",
                 spans: Optional[Iterable[tuple[float, float]]] = None,
                 lump_s: float = math.inf) -> Table:
    """A histogram's buckets per window: {le: increase}, cumulative, added
    up over each group's series. `metric` may be the family name or its
    `_bucket` series. The windows: equal ones of `length`, or the given
    `spans`. `drops`: what a step down means (DROPS). `lump_s`: see
    _table."""
    name = metric if metric.endswith("_bucket") else f"{metric}_bucket"
    return _table(series, name, day, length, tuple(by), keep, max_step_s, buckets=True,
                  drops=drops, spans=spans, lump_s=lump_s)


def in_namespace(namespace: str, server_label: Optional[Mapping[str, str]] = None) -> Keep:
    """A filter for a pool's series: its namespace (a series with no
    namespace label is kept), and, when given, its server label
    ({"name", "value"})."""
    def keep(lab: Mapping[str, str]) -> bool:
        ns = lab.get("namespace")
        if ns is not None and ns != namespace:
            return False
        if server_label and lab.get(server_label["name"]) != server_label["value"]:
            return False
        return True
    return keep


def _locator(spans: Spans, equal: bool) -> tuple[Callable[[float], int],
                                                 Callable[[float, float], range]]:
    """(the window a time is in, or -1; the windows a stretch (a, b) touches)."""
    n = len(spans)
    if equal:
        t0, w = spans[0][0], spans[0][1] - spans[0][0]

        def find(t: float) -> int:
            i = int((t - t0) // w)
            return i if 0 <= i < n else -1

        def touched(a: float, b: float) -> range:
            lo = max(0, int((a - t0) // w))
            hi = min(n - 1, int((b - t0 - 1e-6) // w))
            return range(lo, hi + 1)
        return find, touched
    starts = [s for s, _ in spans]
    ends = [e for _, e in spans]

    def find_span(t: float) -> int:
        i = bisect.bisect_right(starts, t) - 1
        return i if i >= 0 and t < ends[i] else -1

    def touched_spans(a: float, b: float) -> range:
        lo = bisect.bisect_right(ends, a)
        hi = bisect.bisect_left(starts, b)
        return range(lo, hi)
    return find_span, touched_spans


def _table(series: Series, metric: str, day: Union[date, str],
           length: Optional[Union[str, int]], by: tuple[str, ...], keep: Optional[Keep],
           max_step_s: float, *, buckets: bool, drops: str = "restart",
           spans: Optional[Iterable[tuple[float, float]]] = None,
           lump_s: float = math.inf) -> Table:
    """The table. A step longer than `lump_s` (a reader that keeps
    max_step_s off, so a gap does not make every window it touches not
    known) is not put in the window it starts in: its increase happened
    somewhere in the gap, so that one window is a gap (not known), never
    the whole gap's increase in one step."""
    step = DROPS[drops]
    if spans is not None:
        spans = check_spans(day, spans)
        find, touched = _locator(spans, equal=False)
    else:
        if length is None:
            raise ValueError("give a window length or spans")
        spans = windows(day, length)
        find, touched = _locator(spans, equal=True)
    n = len(spans)

    # per group: per window, the sum (float, or le -> float), whether any step
    # started there, and the first gap seen there
    sums: dict[tuple, list[Any]] = {}
    seen: dict[tuple, list[bool]] = {}
    gaps: dict[tuple, list[Optional[str]]] = {}
    last: dict[tuple, tuple[float, float]] = {}     # series -> its last point so far
    what: dict[tuple, Optional[tuple]] = {}         # series -> (group, le, histogram), or None
    # buckets: per histogram (a series without its le), its edges, its group,
    # and per window its +Inf increase and whether it had a step there
    edges: dict[tuple, set[float]] = {}
    group_of: dict[tuple, tuple] = {}
    inf_in: dict[tuple, array] = {}
    seen_in: dict[tuple, bytearray] = {}
    any_data = any_kept = False
    for chunk in series.chunks(metric):
        any_data = True
        for lab, pts in chunk:
            k = tuple(sorted(lab.items()))
            if k not in what:
                ok = (keep is None or keep(lab)) and (not buckets or "le" in lab)
                if not ok:
                    what[k] = None
                elif buckets:
                    le0 = float(lab["le"])
                    h = tuple(kv for kv in k if kv[0] != "le")
                    what[k] = (tuple(lab.get(x, "") for x in by), le0, h)
                    edges.setdefault(h, set()).add(le0)
                    group_of[h] = what[k][0]
                    if h not in seen_in:
                        seen_in[h] = bytearray(n)
                        inf_in[h] = array("d", bytes(8 * n))
                else:
                    what[k] = (tuple(lab.get(x, "") for x in by), None, None)
            if what[k] is None:
                continue
            any_kept = True
            g, le, h = what[k]
            if g not in sums:
                sums[g] = [defaultdict(float) if buckets else 0.0 for _ in range(n)]
                seen[g] = [False] * n
                gaps[g] = [None] * n
            prev = last.get(k)
            for tb, b in pts:
                if prev is None:
                    prev = (tb, b)
                    continue
                ta, a = prev
                if tb <= ta:
                    continue
                prev = (tb, b)
                i = find(ta)
                if i < 0:
                    if tb - ta > max_step_s:
                        # a gap that starts outside every window and reaches into one
                        why = (f"{_describe(lab)} has no point from {_hhmm(ta)} to "
                               f"{_hhmm(tb)} UTC")
                        for j in touched(ta, tb):
                            gaps[g][j] = gaps[g][j] or why
                    continue
                if tb - ta > lump_s:
                    why = f"{_describe(lab)} has no point from {_hhmm(ta)} to {_hhmm(tb)} UTC"
                    gaps[g][i] = gaps[g][i] or why
                    continue
                if buckets:
                    d = step(a, b)
                    sums[g][i][le] += d
                    seen_in[h][i] = 1
                    if le == math.inf:
                        inf_in[h][i] += d
                else:
                    sums[g][i] += step(a, b)
                seen[g][i] = True
                if tb - ta > max_step_s:
                    why = f"{_describe(lab)} has no point from {_hhmm(ta)} to {_hhmm(tb)} UTC"
                    for j in touched(ta, tb):
                        gaps[g][j] = gaps[g][j] or why
            if prev is not None:
                last[k] = prev
    if not any_data:
        return Table(metric, by, tuple(spans), {}, NO_SERIES,
                     f"no raw data for {metric} in the snapshot (series/{metric})")
    if not any_kept:
        return Table(metric, by, tuple(spans), {}, NO_SERIES,
                     f"none of {metric}'s series is the pool's"
                     + (" (or none has an le label)" if buckets else ""))

    mixed = _mixed_edges(edges, group_of, inf_in, seen_in, n) if buckets else {}
    groups: dict[tuple[str, ...], tuple[Reading, ...]] = {}
    for g in sorted(sums):
        out = []
        for i, (s, e) in enumerate(spans):
            if gaps[g][i]:
                out.append(Reading(s, e, None, GAP, gaps[g][i]))
            elif not seen[g][i]:
                out.append(Reading(s, e, None, NO_POINTS,
                                   f"no step of {metric} starts in {_hhmm(s)}-{_hhmm(e)} UTC"))
            elif buckets:
                v = sums[g][i]
                keep_edges, drop = mixed.get(g, {}).get(i, (None, ()))
                out.append(Reading(s, e, {le: c for le, c in sorted(v.items())
                                          if keep_edges is None or le in keep_edges},
                                   edges_dropped=drop))
            else:
                out.append(Reading(s, e, sums[g][i]))
        groups[g] = tuple(out)
    return Table(metric, by, tuple(spans), groups)


def _mixed_edges(edges: Mapping[tuple, set[float]], group_of: Mapping[tuple, tuple],
                 inf_in: Mapping[tuple, array], seen_in: Mapping[tuple, bytearray], n: int
                 ) -> dict[tuple, dict[int, tuple[set[float], tuple[float, ...]]]]:
    """{group: {window: (the edges to keep, the edges dropped)}} where a
    group's histograms do not all have the same edges. In a window, a
    histogram counts when it had requests there (its +Inf rose); one with no
    +Inf series counts when it had a step. An edge only a histogram with no
    requests has is left out too (its count there would be only that
    histogram's zero), but it is not listed: nothing was lost."""
    by_group: dict[tuple, list[tuple]] = defaultdict(list)
    for h, g in group_of.items():
        by_group[g].append(h)
    out: dict[tuple, dict[int, tuple[set[float], tuple[float, ...]]]] = {}
    for g, hs in by_group.items():
        if len({frozenset(edges[h]) for h in hs}) <= 1:
            continue
        per: dict[int, tuple[set[float], tuple[float, ...]]] = {}
        for i in range(n):
            sets = [edges[h] for h in hs
                    if (inf_in[h][i] > 0 if math.inf in edges[h] else seen_in[h][i])]
            if not sets:
                continue
            common = set.intersection(*sets)
            per[i] = (common, tuple(sorted(set.union(*sets) - common)))
        if per:
            out[g] = per
    return out


def _describe(lab: Mapping[str, str]) -> str:
    keys = [k for k in sorted(lab) if k != "__name__"]
    return "the series {" + ", ".join(f"{k}={lab[k]}" for k in keys) + "}"


def _hhmm(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%H:%M:%S").removesuffix(":00")
