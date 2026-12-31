"""The tier check: is each priority tier served well when the pool is busy?

Offline, per pool per day, from the stored snapshot only. It writes
`verdict/tiers.json` and runs in the tick after the shape check. In llm-d
a higher `priority` number is more important.

a. Saturation per 30 s step: the max of `stage="effective"`
   `llm_d_epp_flow_control_pool_saturation` over the EPPs in use (the day's
   verdict) only; a spare EPP computes its own saturation, so it is left out.
   The prefill and decode stages are kept apart too, for context.

b. Levels: bands of saturation. With a priority holdback
   (ascender/flow_control.py), one edge at each judged tier's ceiling, plus
   `calm`. Without one: `calm`, 0.75 and 1.0. Plus any `levels` the owner
   adds. A step's level is the band its saturation falls in.

c. Per tier and level: requests, p95 and the share over the tier's target
   (when a goal sets one) of
       ttft      the user side's streaming TTFT
       prefill   the prefill side's request time (split pools only)
       request   the user side's request time
       tpot      streaming TPOT, context only: it comes from the shared
                 decode batch and is the same for every tier
   and the cancelled and failed shares, the flow-control queue time (share
   over 1, 10 and 60 s: its top bucket edge is 60 s, so never a p95), the
   evicted and rejected shares, the arrivals per minute and the average
   prompt size. Latency histograms count a request in the step it
   finished: the check judges moments, never single requests.

d. Calm level: the same tier, the same day, in steps under `calm`. With
   fewer than `min_requests` calm requests that day, the median of the 7
   days before; else "not known". A comparison level, never a target.

e. The squeeze test. The measure: prefill on a split pool, else ttft. For
   each level at or above a lower tier L's ceiling (where the holdback should
   protect the tiers above L) and each higher tier H, both with at least
   `min_requests` there:
       slowdown(T) = T's p95 at the level / T's calm p95
       squeezed     slowdown(H) >= `slowdown` and
                    slowdown(H) > `squeeze_ratio` x slowdown(L)
   and for each busy level (at or above the lowest ceiling) and each tier H
   above the lowest:
       unprotected  H has a target and its share over it at the level is
                    over the allowed share (5% for a p95)
   A pool with one tier that day is never `unprotected`: there is no other
   tier to protect it from, so the flag would only repeat the SLO and busy
   misses (owner, issue #192).
   Cause, from each tier's arrivals at the level against its calm arrivals:
       own burst    H rose 1.5x or more and the lower tiers did not
       lower tiers  a lower tier rose 1.5x or more
       pool         neither: capacity fell or prompts grew (the average
                    prompt size per tier is given)
   With no holdback there are no ceilings: the default levels are used,
   priority is not enforced by a holdback, and only `unprotected` can fire
   (on every tier with a target, at 0.75 and up, when there are two tiers
   or more).

f. Moments: each run of steps at or above the lowest ceiling (0.75 with no
   holdback), runs less than 2 steps apart joined. Start, end, peak and its
   stage, and per-tier figures.

g. Flags (`ascender/signals.py`, source `tiers`, watch-only until the owner
   turns it on): one per kind + higher tier + measure + pool + cluster, the
   worst level that day as its figures.

h. Trace: for the evidence line (ascender/evidence.py), the squeeze
   measure's requests and p95 per tier in windows from 00:00 UTC, one entry
   per window (its start is its place times `length`). A p95 from fewer
   than TRACE_MIN requests is null. `trace_window: auto` (the default)
   picks the shortest of 5m, 15m, 30m and 1h at which every judged tier's
   median window (of the windows with any requests) has at least
   TRACE_MIN requests, and says which and why in `chosen`; even 1h too
   thin: 1h, and the line shows gaps. It is a view of the day; the
   judgment stays per level. The slowdown is not saved: the line works it
   out from p95 and `calm.used`, so there is one source.

Settings, per pool, in the workspace's `tiers.yaml` (all optional):

    defaults: {calm: 0.5, min_requests: 100, slowdown: 1.5, squeeze_ratio: 1.25,
               trace_window: auto}
    pools:
      <pool>: {calm: 0.5, levels: [0.9], min_requests: 100, trace_window: 15m, ...}

Same input, same output: no clock time, sorted output, rounded figures, and
"not known" with a reason, never zero.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from ascender import windows as wr
from detectors.core import scope

SCHEMA = "tiers/1"
FILE = "tiers.json"
CONFIG = "tiers.yaml"
TIER = "priority"
STEP = "30s"
STEPS = wr.DAY_S // wr.STEP_S
CALM_DAYS = 7
SAT = "llm_d_epp_flow_control_pool_saturation"
DEFAULTS = {"calm": 0.5, "min_requests": 100, "slowdown": 1.5, "squeeze_ratio": 1.25,
            "levels": [], "trace_window": "auto"}
#: The trace's window lengths `auto` tries, shortest first.
TRACE_LENGTHS = ("5m", "15m", "30m", "1h")
#: Requests a trace window needs for its p95 (and a median window, for auto).
TRACE_MIN = 20
NO_HOLDBACK_EDGES = (0.75, 1.0)
RISE = 1.5
QUEUE_OVER = (1.0, 10.0, 60.0)
QUEUE_TOP = 60.0
_ROUND = 6

TTFT = "llm_d_epp_request_ttft_seconds"
DURATION = "llm_d_epp_request_duration_seconds"
TPOT = "llm_d_epp_request_streaming_tpot_seconds"
REQUESTS = "llm_d_epp_request_total"
OUTCOMES = "llm_d_epp_request_outcome_total"
PROMPT = "llm_d_epp_request_input_tokens"
QUEUE = "llm_d_epp_flow_control_request_queue_duration_seconds"
FC_REQUESTS = "llm_d_epp_flow_control_requests_total"
#: measure -> (histogram, the EPPs it is read on, extra labels it must have)
MEASURES = {
    "ttft": (TTFT, "user", (("streaming", "true"),)),
    "prefill": (DURATION, "prefill", ()),
    "request": (DURATION, "user", ()),
    "tpot": (TPOT, "user", ()),
}
WORDS = {"ttft": "streaming TTFT", "prefill": "prefill time", "request": "request time",
         "tpot": "streaming TPOT"}
FINISHED = ("latency histograms count a request in the 30 s step it finished; the check "
            "judges moments, never single requests")


class TierError(ValueError):
    pass


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


def _nk(why: str) -> dict[str, Any]:
    return {"not known": why}


def tier_order(tiers: Iterable[str]) -> list[str]:
    """Most important first (the highest priority number)."""
    def key(t: str) -> tuple:
        try:
            return (0, -float(t))
        except ValueError:
            return (1, t)
    return sorted(set(tiers), key=key)


def _num(t: str) -> Optional[float]:
    try:
        return float(t)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #


def load_config(workspace: Path) -> tuple[dict[str, Any], Optional[str]]:
    """({"defaults": {...}, "pools": {pool: {...}}}, sha256 of tiers.yaml or None)."""
    p = Path(workspace) / CONFIG
    if not p.is_file():
        return settings_doc({}), None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        # A typo in a hand-edited file stops this check only, not the tick
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise TierError(f"{CONFIG} is not valid YAML{line}") from None
    return settings_doc(doc), hashlib.sha256(p.read_bytes()).hexdigest()


def _check(where: str, s: Mapping[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in s.items():
        if k not in DEFAULTS:
            raise TierError(f"{where}.{k}: not a setting (one of {', '.join(sorted(DEFAULTS))})")
        if k == "levels":
            if not isinstance(v, list) or any(isinstance(x, bool) or not isinstance(x, (int, float))
                                               or not 0 < x <= 2 for x in v):
                raise TierError(f"{where}.levels: a list of saturation edges, each above 0")
            out[k] = sorted({float(x) for x in v})
        elif k == "trace_window":
            if v != "auto":
                try:
                    if not isinstance(v, str):
                        raise ValueError(f"{v!r} is not a length like '15m'")
                    wr.window_seconds(v)
                except ValueError as exc:
                    raise TierError(f"{where}.trace_window: auto, or a window length that "
                                    f"divides the day, like 5m or 15m ({exc})") from None
            out[k] = str(v)
        elif k == "min_requests":
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise TierError(f"{where}.min_requests: a whole number, 1 or more")
            out[k] = v
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise TierError(f"{where}.{k}: a number above 0")
            if k == "calm" and not v < 1.5:
                raise TierError(f"{where}.calm: a saturation level, like 0.5")
            out[k] = float(v)
    return out


def settings_doc(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise TierError(f"{CONFIG} must be a mapping (defaults:, pools:)")
    pools = doc.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise TierError(f"{CONFIG}: pools must be a mapping of pool id to its settings")
    base = dict(DEFAULTS, **_check(f"{CONFIG}: defaults", doc.get("defaults") or {}))
    return {"defaults": base,
            "pools": {str(pid): dict(base, **_check(f"{CONFIG}: pools.{pid}", p or {}))
                      for pid, p in sorted(pools.items())}}


def pool_settings(config: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    return dict((config.get("pools") or {}).get(pool_id) or config.get("defaults") or DEFAULTS)


# --------------------------------------------------------------------------- #
# Reading one day for one pool
# --------------------------------------------------------------------------- #


@dataclass
class Who:
    """The pool's EPPs that day, by the label that tells them apart."""
    label: str
    in_use: list[str]
    user: list[str]
    prefill: list[str]
    namespace: str
    inference_pools: tuple[str, ...]
    why: Optional[str] = None


def who(view: Any, summary_pool: Mapping[str, Any], pool: Any) -> Who:
    from ascender import goals
    match = summary_pool.get("epp_match") or None
    label = str(match["label"]) if match else goals.EPP_LABEL
    in_use = sorted((match or {}).get("values") or summary_pool.get("epps_in_use") or [])
    if view.epps is None:
        return Who(label, in_use, [], [], pool.namespace, tuple(pool.inference_pools or ()),
                   why=view.epp_why or "the EPPs that carried the pool's traffic are not known")
    user = sorted(view.epp_match.get("values") or []) if view.epp_match else sorted(view.epps)
    return Who(label, in_use, user, goals.prefill_epps(view), pool.namespace,
               tuple(pool.inference_pools or ()))


@dataclass
class Day:
    """One pool's day, per 30 s step."""
    day: str
    pool: str
    who: Who
    sat: list[Optional[float]] = field(default_factory=list)
    stage: dict[str, list[Optional[float]]] = field(default_factory=dict)
    sat_why: Optional[str] = None
    #: measure -> tier -> [buckets or None per step]; or measure -> why (str)
    hist: dict[str, Any] = field(default_factory=dict)
    #: name -> (tier, other label value) -> [count or None per step]; or why
    counters: dict[str, Any] = field(default_factory=dict)
    edges_dropped: dict[str, list[float]] = field(default_factory=dict)


def _keep(w: Who, values: list[str], extra: tuple = ()):
    want = set(values)

    def keep(lab: Mapping[str, str]) -> bool:
        return (lab.get("namespace") in (None, w.namespace) and lab.get(w.label) in want
                and all(lab.get(k) == v for k, v in extra))
    return keep


def _saturation(series: wr.Series, day: str, w: Who
                ) -> tuple[list[Optional[float]], dict[str, list[Optional[float]]], Optional[str]]:
    """The pool's saturation per step (one copy, in ascender/busy.py)."""
    from ascender import busy
    return busy.saturation_steps(series, day, namespace=w.namespace, label=w.label,
                                 epps=w.in_use, inference_pools=w.inference_pools)


def _hist_steps(series: wr.Series, day: str, w: Who, metric: str,
                sides: Mapping[str, list[str]], extra: tuple, drops: str = "restart"
                ) -> dict[str, tuple[Optional[dict[str, list]], Optional[str], list[float]]]:
    """Per name in `sides` (name -> the EPPs it is read on): ({tier: [buckets
    or None per step]}, why not, edges dropped). The metric is read once."""
    out: dict[str, tuple] = {n: (None, "no EPP for it that day", []) for n, v in sides.items()
                             if not v}
    want = {n: set(v) for n, v in sides.items() if v}
    if not want:
        return out
    if not series.files(metric + "_bucket"):
        return dict(out, **{n: (None, f"no {metric}_bucket stored", []) for n in want})
    every = sorted(set().union(*want.values()))
    t = wr.bucket_table(series, metric, day, STEP, by=(TIER, w.label),
                        keep=_keep(w, every, extra), max_step_s=math.inf, drops=drops,
                        lump_s=wr.MAX_STEP_S)
    if not t.known:
        return dict(out, **{n: (None, t.why, []) for n in want})
    for name, epps in want.items():
        by_tier: dict[str, list] = defaultdict(list)
        dropped: set[float] = set()
        for (tier, epp), row in t.groups.items():
            if epp not in epps:
                continue
            by_tier[tier].append(row)
            for r in row:
                dropped.update(r.edges_dropped)
        steps_of = {}
        for tier, rows in by_tier.items():
            steps = []
            for i in range(STEPS):
                parts = [row[i].value for row in rows if row[i].known]
                if not parts:
                    steps.append(None)
                    continue
                b, d = wr.add_buckets(parts)
                dropped.update(d)
                steps.append(b)
            steps_of[tier] = steps
        out[name] = (steps_of, None, sorted(dropped))
    return out


def _counter_steps(series: wr.Series, day: str, w: Who, metric: str, values: list[str],
                   other: Optional[str] = None) -> tuple[Optional[dict], Optional[str]]:
    """{(tier, other value): [count or None per step]}, why not."""
    if not values:
        return None, "no EPP for it that day"
    if not series.files(metric):
        return None, f"no {metric} stored"
    by = (TIER, other) if other else (TIER,)
    t = wr.counter_table(series, metric, day, STEP, by=by, keep=_keep(w, values),
                         max_step_s=math.inf, lump_s=wr.MAX_STEP_S)
    if not t.known:
        return None, t.why
    out = {}
    for g, row in t.groups.items():
        key = (g[0], g[1] if other else "")
        out[key] = [r.value if r.known else None for r in row]
    return out, None


def read_day(ws: Path, cluster: Any, pool_id: str, day: str, *,
             views: Optional[Mapping[str, Any]] = None,
             series: Optional[wr.Series] = None, calm_only: bool = False) -> Day:
    from ascender import goals
    snap = Path(ws) / "snapshots" / day
    views = views or goals.pool_views(ws, day, cluster)
    view = views[pool_id]
    summary = json.loads((snap / "verdict" / "summary.json").read_text(encoding="utf-8"))
    sp = (summary.get("pools") or {}).get(pool_id) or {}
    series = series or wr.Series(snap)
    w = who(view, sp, cluster.pool(pool_id))
    d = Day(day, pool_id, w)
    d.sat, d.stage, d.sat_why = _saturation(series, day, w)
    if w.why:
        return d
    wanted = ("ttft", "prefill") if calm_only else tuple(MEASURES)
    # one read per metric and label match, for every measure on it
    reads: dict[tuple, dict[str, list[str]]] = {}
    for name in wanted:
        metric, side, extra = MEASURES[name]
        reads.setdefault((metric, extra), {})[name] = w.prefill if side == "prefill" else w.user
    for (metric, extra), sides in reads.items():
        for name, (got, why, dropped) in _hist_steps(series, day, w, metric, sides,
                                                     extra).items():
            d.hist[name] = got if got is not None else why
            if dropped:
                d.edges_dropped[name] = dropped
    d.counters["arrivals"] = _either(_counter_steps(series, day, w, REQUESTS, w.user))
    if calm_only:
        return d
    d.counters["outcomes"] = _either(_counter_steps(series, day, w, OUTCOMES, w.user, "outcome"))
    d.counters["prompt_sum"] = _either(_counter_steps(series, day, w, PROMPT + "_sum", w.user))
    d.counters["prompt_count"] = _either(_counter_steps(series, day, w, PROMPT + "_count", w.user))
    # the flow-control queue is on the EPPs in use (where requests wait), not their twins
    # summed over fairness_id, whose series the EPP deletes: a drop is a flow gone
    got, why, dropped = _hist_steps(series, day, w, QUEUE, {"queue": w.in_use}, (),
                                    drops="deleted")["queue"]
    d.hist["queue"] = got if got is not None else why
    if dropped:
        d.edges_dropped["queue"] = dropped
    d.counters["fc_outcomes"] = _either(_counter_steps(series, day, w, FC_REQUESTS, w.in_use,
                                                       "outcome"))
    return d


def _either(pair: tuple[Optional[dict], Optional[str]]) -> Any:
    return pair[0] if pair[0] is not None else pair[1]


# --------------------------------------------------------------------------- #
# Levels
# --------------------------------------------------------------------------- #


def level_edges(settings: Mapping[str, Any], ceilings: Optional[Mapping[str, float]]
                ) -> list[float]:
    """The level edges, low to high: calm, then each judged tier's ceiling
    (or the defaults with no holdback), then the owner's extra edges."""
    edges = {float(settings["calm"])}
    if ceilings:
        edges |= {float(c) for c in ceilings.values()}
    else:
        edges |= set(NO_HOLDBACK_EDGES)
    edges |= {float(x) for x in settings.get("levels") or []}
    return sorted(round(e, 6) for e in edges)


def level_names(edges: list[float]) -> list[str]:
    return ([f"under {edges[0]:g}"] + [f"{a:g} to {b:g}" for a, b in zip(edges, edges[1:])]
            + [f"{edges[-1]:g} and up"])


def level_of(v: Optional[float], edges: list[float]) -> Optional[int]:
    if v is None:
        return None
    for i, e in enumerate(edges):
        if v < e - 1e-12:
            return i
    return len(edges)


# --------------------------------------------------------------------------- #
# Adding up steps
# --------------------------------------------------------------------------- #


def _buckets(steps: list, idx: Iterable[int]) -> tuple[dict[float, float], tuple[float, ...]]:
    return wr.add_buckets(steps[i] for i in idx if steps[i] is not None)


def _count(steps: list, idx: Iterable[int]) -> Optional[float]:
    vals = [steps[i] for i in idx if steps[i] is not None]
    return sum(vals) if vals else None


def hist_figures(d: Day, name: str, tier: str, idx: list[int], *,
                 threshold: Optional[float] = None) -> dict[str, Any]:
    got = d.hist.get(name)
    if not isinstance(got, dict):
        return _nk(str(got or "not read"))
    steps = got.get(tier)
    if steps is None:
        return {"requests": 0.0}
    if not any(steps[i] is not None for i in idx):
        # No step read is not "0 requests".
        return _nk(f"no step of {name} was read at this level")
    b, dropped = _buckets(steps, idx)
    n = wr.requests(b) if b else None
    out: dict[str, Any] = {"requests": _r(n or 0.0)}
    if n:
        out["p95"] = _r(wr.quantile(b, 0.95))
        if threshold is not None:
            sh = wr.share_over(b, threshold)
            out["share_over_target"] = _r(sh.value) if sh.value is not None else _nk(str(sh.why))
            if sh.value is not None and not sh.exact:
                out["target_read_inside_bucket"] = True
    if dropped:
        out["edges_dropped"] = list(dropped)
    return out


def queue_figures(d: Day, tier: str, idx: list[int]) -> dict[str, Any]:
    got = d.hist.get("queue")
    if not isinstance(got, dict):
        return _nk(str(got or "not read"))
    steps = got.get(tier)
    if steps is None:
        return {"requests": 0.0}
    if not any(steps[i] is not None for i in idx):
        return _nk("no step of the queue histogram was read at this level")
    b, _dropped = _buckets(steps, idx)
    n = wr.requests(b) if b else None
    out: dict[str, Any] = {"requests": _r(n or 0.0)}
    if n:
        for x in QUEUE_OVER:
            sh = wr.share_over(b, x)
            out[f"share_over_{x:g}s"] = _r(sh.value) if sh.value is not None else _nk(str(sh.why))
    # the histogram is summed over fairness_id and loses a step's increase
    # when a flow's series is deleted: say how many of the requests it holds
    fc = d.counters.get("fc_outcomes")
    if isinstance(fc, dict):
        total = sum(_count(v, idx) or 0.0 for (t, _o), v in fc.items() if t == tier)
        if total > 0:
            out["counted_share"] = _r(min(1.0, (n or 0.0) / total))
    return out


def outcome_figures(d: Day, name: str, tier: str, idx: list[int],
                    want: Mapping[str, Iterable[str]]) -> dict[str, Any]:
    """{"requests", "<kind>_share"}: want maps a kind to words its outcome
    values hold (read from the data, never a fixed list)."""
    got = d.counters.get(name)
    if not isinstance(got, dict):
        return _nk(str(got or "not read"))
    per: dict[str, float] = {}
    for (t, outcome), steps in got.items():
        if t != tier:
            continue
        n = _count(steps, idx)
        if n is not None:
            per[outcome] = per.get(outcome, 0.0) + n
    total = sum(per.values())
    out: dict[str, Any] = {"requests": _r(total)}
    if total > 0:
        for kind, words in want.items():
            out[f"{kind}_share"] = _r(sum(v for o, v in per.items()
                                          if any(x in o.lower() for x in words)) / total)
        out["outcomes"] = sorted(per)
    return out


def arrivals_per_min(d: Day, tier: str, idx: list[int]) -> Optional[float]:
    got = d.counters.get("arrivals")
    if not isinstance(got, dict) or not idx:
        return None
    steps = got.get((tier, ""))
    if steps is None:
        return 0.0
    n = _count(steps, idx)
    known = sum(1 for i in idx if steps[i] is not None)
    return None if n is None or not known else n / (known * wr.STEP_S / 60.0)


def prompt_mean(d: Day, tier: str, idx: list[int]) -> Optional[float]:
    s, c = d.counters.get("prompt_sum"), d.counters.get("prompt_count")
    if not isinstance(s, dict) or not isinstance(c, dict):
        return None
    a = _count(s.get((tier, ""), [None] * STEPS), idx)
    b = _count(c.get((tier, ""), [None] * STEPS), idx)
    return a / b if a is not None and b else None


def tiers_of(d: Day) -> list[str]:
    seen: set[str] = set()
    for v in d.hist.values():
        if isinstance(v, dict):
            seen |= {t for t in v if t != ""}
    arr = d.counters.get("arrivals")
    if isinstance(arr, dict):
        seen |= {t for (t, _o) in arr if t != ""}
    return tier_order(seen)


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #


def targets(objective: Optional[Mapping[str, Any]], pool_id: str) -> dict[str, Any]:
    """measure -> {"goal", "threshold" per tier, "allowed" per tier, "target" per tier,
    "default"} from the pool's goals in objective.yaml (the owner's), or {}."""
    from ascender import goals, slo
    out: dict[str, Any] = {}
    gl = (((objective or {}).get("pools") or {}).get(pool_id) or {}).get("goals") or []
    for g in sorted(gl, key=lambda g: (g.get("priority") or 99, str(g.get("id")))):
        m, _why = goals.parse_measure(g)
        if m is None or m.kind != "epp_histogram":
            continue
        for name, (metric, side, extra) in MEASURES.items():
            if name in out or m.a != metric:
                continue
            if (m.side == "prefill") != (side == "prefill"):
                continue
            if tuple(sorted(m.match)) != tuple(sorted(extra)):
                continue
            tiers = {str(k): str(v) for k, v in (g.get("tiers") or {}).items()}
            out[name] = {"goal": str(g.get("id")), "default": str(g.get("target")),
                         "tiers": tiers, "measure": m}
    return out


def tier_limit(t: Mapping[str, Any], tier: str) -> Optional[dict[str, Any]]:
    from ascender import slo
    text = t["tiers"].get(tier, t["default"])
    lim, _why = slo._limit(t["measure"], text)
    return dict(lim, target=text) if lim else None


# --------------------------------------------------------------------------- #
# Calm levels
# --------------------------------------------------------------------------- #


def own_calm(d: Day, settings: Mapping[str, Any]) -> dict[str, Any]:
    """{measure: {tier: {"requests", "p95"}}, "arrivals": {tier: per min},
    "prompt": {tier: mean}} from the day's own calm steps."""
    calm = [i for i, v in enumerate(d.sat) if v is not None and v < settings["calm"] - 1e-12]
    out: dict[str, Any] = {"steps": len(calm), "measures": {}, "arrivals": {}}
    for name in ("ttft", "prefill"):
        got = d.hist.get(name)
        if not isinstance(got, dict):
            continue
        out["measures"][name] = {}
        for tier in got:
            f = hist_figures(d, name, tier, calm)
            out["measures"][name][tier] = {"requests": f.get("requests"), "p95": f.get("p95")}
    for tier in tiers_of(d):
        a = arrivals_per_min(d, tier, calm)
        if a is not None:
            out["arrivals"][tier] = _r(a)
    return out


class Cache:
    """Each day's own calm levels, read from its stored tiers.json when it
    counted the same way, else from its snapshot."""

    def __init__(self, ws: Path, cluster: Any, config: Mapping[str, Any]) -> None:
        self.ws, self.cluster, self.config = Path(ws), cluster, config
        self._calm: dict[tuple[str, str], Optional[dict[str, Any]]] = {}

    def remember(self, day: str, pool_id: str, calm: Mapping[str, Any]) -> None:
        self._calm[(day, pool_id)] = dict(calm)

    def calm(self, day: str, pool_id: str) -> Optional[dict[str, Any]]:
        key = (day, pool_id)
        if key in self._calm:
            return self._calm[key]
        s = pool_settings(self.config, pool_id)
        got = None
        doc = read(self.ws, day)
        p = ((doc or {}).get("pools") or {}).get(pool_id) or {}
        own = (p.get("calm") or {}).get("own")
        if own is not None and (p.get("settings") or {}).get("calm") == s["calm"]:
            got = own
        else:
            snap = self.ws / "snapshots" / day
            if (snap / "verdict" / "summary.json").is_file() and (snap / "series").is_dir():
                try:
                    got = own_calm(read_day(self.ws, self.cluster, pool_id, day, calm_only=True), s)
                except (OSError, ValueError, KeyError):
                    got = None
        self._calm[key] = got
        return got


def _days_before(day: str, n: int) -> list[str]:
    d = date.fromisoformat(day)
    return [(d - timedelta(days=i)).isoformat() for i in range(n, 0, -1)]


def calm_levels(d: Day, settings: Mapping[str, Any], cache: Cache) -> dict[str, Any]:
    """Per measure and tier: the calm p95 and arrivals the squeeze test
    compares with, and where each came from."""
    own = own_calm(d, settings)
    cache.remember(d.day, d.pool, own)
    out: dict[str, Any] = {"own": own, "measures": {}, "arrivals": {}}
    before = None
    for name in ("ttft", "prefill"):
        mine = own["measures"].get(name)
        if mine is None:
            continue
        out["measures"][name] = {}
        for tier in tier_order(mine):
            f = mine[tier]
            if (f.get("requests") or 0) >= settings["min_requests"] and f.get("p95"):
                out["measures"][name][tier] = {"p95": f["p95"], "from": "this day",
                                               "requests": f["requests"]}
                continue
            if before is None:
                before = [(x, cache.calm(x, d.pool)) for x in _days_before(d.day, CALM_DAYS)]
            vals = [c["measures"][name][tier]["p95"] for _x, c in before
                    if c and tier in (c.get("measures") or {}).get(name, {})
                    and (c["measures"][name][tier].get("requests") or 0) >= settings["min_requests"]
                    and c["measures"][name][tier].get("p95")]
            if vals:
                out["measures"][name][tier] = {"p95": _r(statistics.median(vals)),
                                               "from": f"median of {len(vals)} of the "
                                                       f"{CALM_DAYS} days before",
                                               "requests_this_day": f.get("requests")}
            else:
                out["measures"][name][tier] = _nk(
                    f"{f.get('requests') or 0:g} calm requests this day (fewer than "
                    f"{settings['min_requests']}) and none of the {CALM_DAYS} days before had "
                    "enough")
    # every tier, not only those with calm arrivals this day: a day with no
    # calm step has none, and still takes the days before
    for tier in tiers_of(d):
        a = own["arrivals"].get(tier)
        if own["steps"] >= 10:
            if a is not None:
                out["arrivals"][tier] = {"per_min": a, "from": "this day"}
            continue
        if before is None:
            before = [(x, cache.calm(x, d.pool)) for x in _days_before(d.day, CALM_DAYS)]
        vals = [c["arrivals"][tier] for _x, c in before if c and tier in (c.get("arrivals") or {})]
        out["arrivals"][tier] = ({"per_min": _r(statistics.median(vals)),
                                  "from": f"median of {len(vals)} days before"} if vals else
                                 _nk("too few calm steps this day and on the days before"))
    return out


# --------------------------------------------------------------------------- #
# One pool, one day
# --------------------------------------------------------------------------- #


def check_pool(ws: Path, cluster: Any, pool_id: str, day: str, *, config: Mapping[str, Any],
               objective: Optional[Mapping[str, Any]], cache: Cache,
               views: Optional[Mapping[str, Any]] = None,
               series: Optional[wr.Series] = None, collect: Any = None) -> dict[str, Any]:
    """One pool's tier check. `collect(day, edges, names, levels)` gets the
    day's per-step data (the replay adds it up over days)."""
    from ascender import flow_control
    s = pool_settings(config, pool_id)
    out: dict[str, Any] = {"settings": s, "note": FINISHED}
    fc = flow_control.pool_day(ws, cluster, pool_id, day, series=series)
    out["flow_control"] = {"on": fc.get("on"), "summary": flow_control.summary_line(fc),
                           "ceilings": fc.get("ceilings"), "notes": fc.get("notes") or [],
                           **({"why": fc["why"]} if fc.get("why") else {})}
    d = read_day(ws, cluster, pool_id, day, views=views, series=series)
    if d.who.why:
        return dict(out, result="not known", why=d.who.why)
    out["epps"] = {"in_use": d.who.in_use, "user_side": d.who.user, "prefill_side": d.who.prefill}
    if d.sat_why:
        return dict(out, result="not known", why=f"no saturation data: {d.sat_why}")
    tiers = tiers_of(d)
    measure = "prefill" if isinstance(d.hist.get("prefill"), dict) and d.hist["prefill"] else "ttft"
    out["squeeze_measure"] = measure
    tg = targets(objective, pool_id)
    min_req = s["min_requests"]

    # which tiers have a ceiling: tiers with enough requests that day
    # (a tier with no step read has no count: it is left out, and said)
    day_req = {t: hist_figures(d, measure, t, list(range(STEPS))).get("requests")
               for t in tiers}
    req_unread = [t for t in tiers if day_req[t] is None]
    judged = [t for t in tiers if day_req[t] is not None and day_req[t] >= min_req]
    all_ceil = ((fc.get("ceilings") or {}).get("by_tier") or {}) if fc.get("on") in ("on", "mixed") \
        else {}
    ceilings = {t: c for t, c in all_ceil.items() if t in judged}
    edges = level_edges(s, ceilings or None)
    names = level_names(edges)
    lv = [level_of(v, edges) for v in d.sat]
    out["levels"] = {"edges": edges, "names": names,
                     "from": ("the holdback ceilings of the tiers with at least "
                              f"{min_req} requests, plus calm" if ceilings else
                              "no holdback ceilings: calm, 0.75 and 1.0")}
    hist_why = None if isinstance(d.hist.get(measure), dict) else str(d.hist.get(measure)
                                                                       or "not read")
    unread_ceil = [t for t in req_unread if t in all_ceil]
    if not ceilings and all_ceil and (hist_why or unread_ceil):
        # A holdback is set, but which tiers have enough requests was not
        # read: that is not "no holdback".
        what = hist_why or f"no step read for tier {', '.join(unread_ceil)}"
        out["levels"]["from"] = (f"the tiers' requests were not read ({measure}: {what}), "
                                 "so no tier's ceiling could be judged: calm, 0.75 and 1.0")
        out["levels"]["note"] = ("a holdback is set, but which tiers it holds back could not "
                                 "be told")
    elif unread_ceil:
        out["levels"]["unread"] = (f"no step of {measure} was read for tier "
                                   f"{', '.join(unread_ceil)}, so its ceiling is left out "
                                   "(not known, not too few requests)")
    elif not ceilings:
        out["levels"]["note"] = ("no priority holdback: priority is not enforced by a holdback "
                                 "here, so only 'unprotected' can fire")
    out["ceilings"] = {t: ceilings[t] for t in tier_order(ceilings)}
    if (fc.get("ceilings") or {}).get("approximate"):
        out["levels"]["approximate"] = True
    idx_of = [[i for i, x in enumerate(lv) if x == k] for k in range(len(names))]
    out["steps"] = {"read": sum(1 for v in d.sat if v is not None),
                    "per_level": {names[k]: len(idx_of[k]) for k in range(len(names))},
                    "at_or_over_1": sum(1 for v in d.sat if v is not None and v >= 1.0)}
    if d.edges_dropped:
        out["edges_dropped"] = {k: v for k, v in sorted(d.edges_dropped.items())}
    calm = calm_levels(d, s, cache)
    out["calm"] = {"own": calm["own"], "used": {"measures": calm["measures"],
                                                 "arrivals": calm["arrivals"]},
                   "note": "a comparison level, never a target"}
    out["tiers"] = tiers
    out["judged_tiers"] = judged
    out["targets"] = {m: {"goal": t["goal"],
                          "per_tier": {x: (tier_limit(t, x) or {}).get("target") for x in tiers}}
                      for m, t in sorted(tg.items())}

    # per level, per tier
    per_level = {}
    for k, name in enumerate(names):
        idx = idx_of[k]
        if not idx:
            continue
        row: dict[str, Any] = {"steps": len(idx), "minutes": _r(len(idx) * wr.STEP_S / 60.0),
                               "tiers": {}}
        for tier in tiers:
            fig: dict[str, Any] = {}
            for mname in MEASURES:
                lim = tier_limit(tg[mname], tier) if mname in tg else None
                if mname == "prefill" and not d.who.prefill:
                    continue
                fig[mname] = hist_figures(d, mname, tier, idx,
                                          threshold=lim["threshold"] if lim else None)
                if lim:
                    fig[mname]["allowed_share"] = _r(lim["allowed"])
            fig["outcomes"] = outcome_figures(d, "outcomes", tier, idx,
                                              {"cancelled": ("cancel",), "failed": ("fail",)})
            fig["queue"] = queue_figures(d, tier, idx)
            fig["flow_control_outcomes"] = outcome_figures(
                d, "fc_outcomes", tier, idx, {"evicted": ("evict",), "rejected": ("reject",)})
            a = arrivals_per_min(d, tier, idx)
            fig["arrivals_per_min"] = _r(a) if a is not None else _nk("no request counter")
            pm = prompt_mean(d, tier, idx)
            fig["prompt_tokens_mean"] = _r(pm) if pm is not None else _nk("no prompt size")
            row["tiers"][tier] = fig
        per_level[name] = row
    out["per_level"] = per_level
    out["trace"] = trace(d, s, measure, tiers, judged)
    if collect is not None:
        collect(d, edges, names, lv)
    out["queue_note"] = (f"the queue time histogram's top edge is {QUEUE_TOP:g} s, but a request "
                         "may wait up to the request TTL: longer waits are in +Inf, so only "
                         "shares over 1, 10 and 60 s are given, never a p95. It is stored "
                         "summed over fairness_id, and the EPP deletes an idle flow's series: "
                         "a step where that happens adds nothing, so counted_share says how "
                         "many of the flow-control requests it holds")
    findings, checks = squeeze(d, s, names, edges, idx_of, ceilings, tiers, measure, calm, tg)
    out["checks"] = checks
    out["findings"] = findings
    out["moments"] = moments(d, s, edges, ceilings, tiers, measure, calm)
    out["result"] = ("flagged" if findings else "clear" if checks["judged"] else "not known")
    if out["result"] == "not known":
        out["why"] = checks.get("why") or "no tier pair or target could be judged at a busy level"
    return out


# --------------------------------------------------------------------------- #
# Trace: the day in windows, for the evidence line
# --------------------------------------------------------------------------- #


def _window_requests(per_step: list[Optional[float]], k: int) -> list[Optional[float]]:
    """Requests per window of k steps; None when no step in it was read."""
    out = []
    for a in range(0, STEPS, k):
        got = [x for x in per_step[a:a + k] if x is not None]
        out.append(sum(got) if got else None)
    return out


def trace_length(per_step: Mapping[str, list[Optional[float]]], basis: list[str],
                 setting: str) -> tuple[str, str]:
    """(the window length, why it was chosen)."""
    if setting != "auto":
        return setting, f"set in {CONFIG}: trace_window {setting}"
    head = (f"auto: the shortest of {', '.join(TRACE_LENGTHS)} where each judged tier's "
            f"median window has at least {TRACE_MIN} requests")
    if not basis:
        return TRACE_LENGTHS[-1], f"auto: no tier had requests that day, so {TRACE_LENGTHS[-1]}"
    thin = []
    for length in TRACE_LENGTHS:
        k = wr.window_seconds(length) // wr.STEP_S
        short = []
        for t in basis:
            busy = [x for x in _window_requests(per_step.get(t) or [None] * STEPS, k) if x]
            med = statistics.median(busy) if busy else 0.0
            if med < TRACE_MIN:
                short.append(f"tier {t}'s median window had {med:g}")
        if not short:
            return length, head + (f" ({'; '.join(thin)})" if thin else "")
        thin.append(f"{length} too thin: {', '.join(short)}")
    return TRACE_LENGTHS[-1], (head + f"; even {TRACE_LENGTHS[-1]} was too thin "
                               f"({thin[-1]}), so {TRACE_LENGTHS[-1]} with gaps")


def trace(d: Day, s: Mapping[str, Any], measure: str, tiers: list[str],
          judged: list[str]) -> dict[str, Any]:
    """The squeeze measure per tier and window: requests and p95 (null under
    TRACE_MIN requests). Built from the day already read: no new data."""
    got = d.hist.get(measure)
    if not isinstance(got, dict):
        return {"measure": measure, "why": str(got or "not read")}
    per_step = {t: [wr.requests(b) if b is not None else None for b in got[t]]
                for t in tiers if t in got}
    basis = [t for t in judged if t in per_step] or [
        t for t in per_step if any(per_step[t][i] for i in range(STEPS))]
    length, chosen = trace_length(per_step, basis, str(s.get("trace_window") or "auto"))
    k = wr.window_seconds(length) // wr.STEP_S
    out_tiers = {}
    for t in tier_order(per_step):
        steps = got[t]
        reqs: list[Optional[float]] = []
        p95s: list[Optional[float]] = []
        for a in range(0, STEPS, k):
            idx = list(range(a, min(a + k, STEPS)))
            if all(steps[i] is None for i in idx):
                reqs.append(None)
                p95s.append(None)
                continue
            b, _dropped = _buckets(steps, idx)
            n = (wr.requests(b) if b else None) or 0.0
            reqs.append(_r(n))
            p95s.append(_r(wr.quantile(b, 0.95)) if n >= TRACE_MIN else None)
        out_tiers[t] = {"requests": reqs, "p95": p95s}
    return {"measure": measure, "length": length, "chosen": chosen,
            "min_point_requests": TRACE_MIN, "tiers": out_tiers}


def _arr_rise(d: Day, tier: str, idx: list[int], calm: Mapping[str, Any]) -> Optional[float]:
    c = calm["arrivals"].get(tier) or {}
    a = arrivals_per_min(d, tier, idx)
    if a is None or not isinstance(c, Mapping) or not c.get("per_min"):
        return None
    return a / c["per_min"]


def _cause(d: Day, high: str, lows: list[str], idx: list[int], calm: Mapping[str, Any],
           measure: str, min_req: int) -> dict[str, Any]:
    """Whose arrivals rose at the level. A lower tier with fewer than
    `min_requests` there is left out: a rise from a handful of requests says
    nothing."""
    # a tier whose histogram was not read there is not "few": not known is
    # never zero, and its arrivals come from the counter
    reqs = {t: hist_figures(d, measure, t, idx).get("requests") for t in lows}
    few = [t for t in lows if reqs[t] is not None and reqs[t] < min_req]
    lows = [t for t in lows if t not in few]
    rh = _arr_rise(d, high, idx, calm)
    rl = {t: _arr_rise(d, t, idx, calm) for t in lows}
    risen = [t for t, r in rl.items() if r is not None and r >= RISE]
    if rh is None or any(r is None for r in rl.values()):
        kind = "not known"
    elif risen:
        kind = "lower tiers"
    elif rh >= RISE:
        kind = "own burst"
    else:
        kind = "pool"
    out: dict[str, Any] = {"kind": kind, "arrivals_rise": {high: _r(rh), **{t: _r(r) for t, r in rl.items()}}}
    if few:
        out["left_out"] = {"tiers": few, "why": f"fewer than {min_req} requests at the level"}
    if kind in ("pool", "not known"):
        out["prompt_tokens_mean"] = {t: _r(prompt_mean(d, t, idx)) for t in [high] + lows}
    return out


def _cause_words(c: Mapping[str, Any], high: str) -> str:
    rise = c.get("arrivals_rise") or {}
    parts = ", ".join(f"tier {t} x{v:.2f}" for t, v in rise.items() if v is not None)
    lo = c.get("left_out") or {}
    if lo:
        tiers = ", ".join(f"tier {t}" for t in lo["tiers"])
        parts += f"; {tiers} left out: {lo['why']}"
    if c["kind"] == "own burst":
        return f"tier {high}'s own burst: its arrivals rose and the lower tiers' did not ({parts})"
    if c["kind"] == "lower tiers":
        return f"the lower tiers: their arrivals rose ({parts})"
    if c["kind"] == "pool":
        pm = c.get("prompt_tokens_mean") or {}
        sizes = ", ".join(f"tier {t} {v:,.0f}" for t, v in pm.items() if v is not None)
        return (f"the pool: no tier's arrivals rose 1.5x ({parts}), so capacity fell or prompts "
                f"grew (average prompt tokens: {sizes or 'not known'})")
    return "not known: a tier's calm arrivals are not known"


def squeeze(d: Day, s: Mapping[str, Any], names: list[str], edges: list[float],
            idx_of: list[list[int]], ceilings: Mapping[str, float], tiers: list[str],
            measure: str, calm: Mapping[str, Any], tg: Mapping[str, Any]
            ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    min_req = s["min_requests"]
    cm = calm["measures"].get(measure) or {}
    findings: list[dict[str, Any]] = []
    checks: dict[str, Any] = {"pairs": [], "targets": [], "judged": 0}
    lowest = min(ceilings.values()) if ceilings else NO_HOLDBACK_EDGES[0]
    lows_of = {t: [x for x in tiers if _num(x) is not None and _num(t) is not None
                   and _num(x) < _num(t)] for t in tiers}

    def fig(tier: str, idx: list[int]) -> dict[str, Any]:
        return hist_figures(d, measure, tier, idx)

    def slow(tier: str, f: Mapping[str, Any]) -> Optional[float]:
        c = cm.get(tier) or {}
        if not isinstance(c, Mapping) or not c.get("p95") or not f.get("p95"):
            return None
        return f["p95"] / c["p95"]
    for k, name in enumerate(names):
        idx = idx_of[k]
        lo = edges[k - 1] if k > 0 else 0.0
        if not idx or lo < lowest - 1e-9:
            continue
        # squeezed: a lower tier L whose ceiling this level is at or above
        for low in tiers:
            if low not in ceilings or lo < ceilings[low] - 1e-9:
                continue
            fl = fig(low, idx)
            for high in tiers:
                if _num(high) is None or _num(low) is None or _num(high) <= _num(low):
                    continue
                fh = fig(high, idx)
                pair = {"level": name, "higher": high, "lower": low,
                        "requests": {high: fh.get("requests"), low: fl.get("requests")}}
                unread = fh.get("not known") or fl.get("not known")
                if unread:
                    checks["pairs"].append(dict(pair, result="not known", why=unread))
                    continue
                if (fh.get("requests") or 0) < min_req or (fl.get("requests") or 0) < min_req:
                    checks["pairs"].append(dict(pair, result="not known",
                                                why=f"fewer than {min_req} requests"))
                    continue
                sh, sl = slow(high, fh), slow(low, fl)
                if sh is None or sl is None:
                    checks["pairs"].append(dict(pair, result="not known",
                                                why="a calm level is not known"))
                    continue
                checks["judged"] += 1
                hit = sh >= s["slowdown"] - 1e-12 and sh > s["squeeze_ratio"] * sl + 1e-12
                pair.update(slowdown={high: _r(sh), low: _r(sl)},
                            p95={high: fh.get("p95"), low: fl.get("p95")},
                            result="squeezed" if hit else "protected")
                checks["pairs"].append(pair)
                if hit:
                    cause = _cause(d, high, [low], idx, calm, measure, min_req)
                    findings.append({"kind": "squeezed", "tier": high, "lower": low,
                                     "measure": measure, "level": name, "slowdown": pair["slowdown"],
                                     "p95": pair["p95"], "requests": pair["requests"],
                                     "calm_p95": {t: (cm.get(t) or {}).get("p95") for t in (high, low)},
                                     "cause": cause, "cause_text": _cause_words(cause, high)})
        # unprotected: over its own target while the pool is busy. Not with
        # one tier: there is no other tier to protect it from.
        t = tg.get(measure)
        judged_tiers = ([] if len(tiers) < 2 else
                        [x for x in tiers if lows_of.get(x)] if ceilings else list(tiers))
        for high in judged_tiers:
            if t is None:
                continue
            lim = tier_limit(t, high)
            if lim is None:
                continue
            f = hist_figures(d, measure, high, idx, threshold=lim["threshold"])
            row = {"level": name, "tier": high, "target": lim["target"],
                   "requests": f.get("requests")}
            if f.get("not known"):
                # no step read at this level is not a small count
                checks["targets"].append(dict(row, result="not known", why=f["not known"]))
                continue
            if (f.get("requests") or 0) < min_req:
                checks["targets"].append(dict(row, result="not known",
                                              why=f"fewer than {min_req} requests"))
                continue
            share = f.get("share_over_target")
            if not isinstance(share, (int, float)):
                checks["targets"].append(dict(row, result="not known",
                                              why=str((share or {}).get("not known"))))
                continue
            checks["judged"] += 1
            hit = share > lim["allowed"] + 1e-12
            row.update(share_over=share, allowed=_r(lim["allowed"]),
                       result="unprotected" if hit else "within")
            checks["targets"].append(row)
            if hit:
                lows = lows_of.get(high) or []
                cause = _cause(d, high, lows, idx, calm, measure, min_req)
                findings.append({"kind": "unprotected", "tier": high, "measure": measure,
                                 "level": name, "target": lim["target"], "goal": t["goal"],
                                 "share_over": share, "allowed": _r(lim["allowed"]),
                                 "p95": f.get("p95"), "requests": f.get("requests"),
                                 "cause": cause, "cause_text": _cause_words(cause, high)})
    if not checks["judged"] and not checks["pairs"] and not checks["targets"]:
        checks["why"] = ("one tier only: no tier pair, and no other tier to protect it from"
                         if len(tiers) < 2 else f"no step at or above {lowest:g}" if not any(
            idx_of[k] for k in range(len(names)) if (edges[k - 1] if k else 0) >= lowest - 1e-9)
            else "no tier pair and no tier target to judge")
    return findings, checks


# --------------------------------------------------------------------------- #
# Moments
# --------------------------------------------------------------------------- #


def moments(d: Day, s: Mapping[str, Any], edges: list[float], ceilings: Mapping[str, float],
            tiers: list[str], measure: str, calm: Mapping[str, Any]) -> list[dict[str, Any]]:
    from ascender import busy as busymod
    cut = min(ceilings.values()) if ceilings else NO_HOLDBACK_EDGES[0]
    marks = [v is not None and v >= cut - 1e-12 for v in d.sat]
    # less than 2 steps apart: one moment; no minimum length, no tail
    runs, _dropped = busymod.find_runs(marks, join=1)
    t0 = wr.day_start(d.day)
    cm = calm["measures"].get(measure) or {}
    out = []
    for r in runs:
        idx = list(range(r.start, r.end))
        peak_i = max((i for i in idx if marks[i]), key=lambda i: (d.sat[i], -i))
        stage = None
        for st, arr in d.stage.items():
            if arr[peak_i] is not None and abs(arr[peak_i] - d.sat[peak_i]) < 1e-9:
                stage = st if stage is None else f"{stage} and {st}"
        per = {}
        for tier in tiers:
            f = hist_figures(d, measure, tier, idx)
            c = cm.get(tier) or {}
            a = arrivals_per_min(d, tier, idx)
            per[tier] = {"requests": f.get("requests"), "p95": f.get("p95"),
                         "slowdown": (_r(f["p95"] / c["p95"]) if f.get("p95")
                                      and isinstance(c, Mapping) and c.get("p95") else None),
                         "arrivals_per_min": _r(a)}
        out.append({"start": wr._hhmm(t0 + r.start * wr.STEP_S),
                    "end": wr._hhmm(t0 + r.end * wr.STEP_S),
                    "steps": len(idx), "peak": _r(d.sat[peak_i]),
                    "peak_at": wr._hhmm(t0 + peak_i * wr.STEP_S),
                    "peak_stage": stage or "effective only",
                    "measure": measure, "tiers": per})
    return out


# --------------------------------------------------------------------------- #
# One day, every pool
# --------------------------------------------------------------------------- #


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
              config: Optional[Mapping[str, Any]] = None, cache: Optional[Cache] = None,
              digest: Optional[str] = None, collect: Any = None,
              objective_file: Optional[Path] = None) -> dict[str, Any]:
    """`objective_file`: goals to judge against instead of the workspace's
    objective.yaml (the replay tries draft targets this way)."""
    from ascender import goals
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if config is None:
        config, digest = load_config(ws)
    if objective_file is not None:
        text = Path(objective_file).read_bytes()
        objective = yaml.safe_load(text) or {}
        odigest = hashlib.sha256(text).hexdigest()
    else:
        objective, odigest = goals.objective_doc(ws)
    cache = cache or Cache(ws, cluster, config)
    views = goals.pool_views(ws, snap_id, cluster)
    series = wr.Series(ws / "snapshots" / snap_id)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "config": {"file": CONFIG, "sha256": digest},
                           "objective": {"file": str(objective_file) if objective_file
                                         else "objective.yaml", "sha256": odigest},
                           "pools": {}}
    for pool in cluster.pools:
        try:
            doc["pools"][pool.id] = check_pool(ws, cluster, pool.id, snap_id, config=config,
                                               objective=objective, cache=cache, views=views,
                                               series=series.scoped(pool.namespace),
                                               collect=collect)
        except (OSError, ValueError, KeyError) as exc:
            doc["pools"][pool.id] = {"result": "not known",
                                     "why": f"could not be read: {type(exc).__name__}: {exc}"}
        series._cache.clear()
    return doc


def fires(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row per kind + tier + measure + pool, its worst finding that day."""
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        best: dict[tuple, dict[str, Any]] = {}
        for f in p.get("findings") or []:
            key = (f["kind"], f["tier"], f["measure"])
            score = ((f.get("slowdown") or {}).get(f["tier"]) or 0.0) if f["kind"] == "squeezed" \
                else (f.get("share_over") or 0.0)
            if key not in best or score > best[key]["_score"]:
                best[key] = dict(f, _score=score, levels=[])
            best[key].setdefault("levels", [])
        for f in p.get("findings") or []:
            key = (f["kind"], f["tier"], f["measure"])
            if f["level"] not in best[key]["levels"]:
                best[key]["levels"].append(f["level"])
        for key in sorted(best):
            f = dict(best[key])
            f.pop("_score", None)
            out.append({"pool": pid, "finding": f, "moment": _moment_for(p, f)})
    return out


def _moment_for(p: Mapping[str, Any], f: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The moment where the finding's tier did worst."""
    best = None
    for m in p.get("moments") or []:
        t = (m.get("tiers") or {}).get(f["tier"]) or {}
        sd = t.get("slowdown")
        if (t.get("requests") or 0) and (best is None or (sd or 0) > (best[0] or 0)):
            best = (sd, m)
    return None if best is None else {k: best[1][k] for k in ("start", "end", "peak", "peak_at",
                                                               "peak_stage")}


def finding_text(f: Mapping[str, Any], moment: Optional[Mapping[str, Any]]) -> str:
    when = (f" (worst at {moment['start']} to {moment['end']} UTC, peak saturation "
            f"{moment['peak']:g} at {moment['peak_at']})" if moment else "")
    w = WORDS.get(f["measure"], f["measure"])
    if f["kind"] == "squeezed":
        sd, p95 = f["slowdown"], f["p95"]
        return (f"tier {f['tier']} was squeezed at saturation {f['level']}{when}: its {w} p95 "
                f"was {p95[f['tier']]:.2f} s, {sd[f['tier']]:.2f}x its calm level, while tier "
                f"{f['lower']} below it was {sd[f['lower']]:.2f}x ({p95[f['lower']]:.2f} s). "
                f"Cause: {f['cause_text']}.")
    return (f"tier {f['tier']} was over its own target ({f['target']}) at saturation "
            f"{f['level']}{when}: {f['share_over']:.1%} of its {f.get('requests') or 0:,.0f} "
            f"requests were over it (allowed {f['allowed']:.0%}); p95 {f.get('p95') or 0:.2f} s. "
            f"Cause: {f['cause_text']}.")


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = path_for(workspace, snap_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/tiers.json, then the snapshot's file list. Unchanged content
    leaves both as they are."""
    from ascender.snapshot import manifest
    return manifest.write_verdict(path_for(workspace, str(doc["snapshot_id"])), doc)


def run(workspace: Path, snap_id: str, *, redo: bool = False,
        cluster: Optional[scope.Cluster] = None) -> tuple[dict[str, Any], bool]:
    """(the day's result, whether it was checked now). A day with a result
    keeps it unless `redo`, or unless tiers.yaml or objective.yaml changed."""
    from ascender import goals
    old = read(workspace, snap_id)
    config, digest = load_config(workspace)
    _obj, odigest = goals.objective_doc(Path(workspace))
    if (old is not None and not redo and (old.get("config") or {}).get("sha256") == digest
            and (old.get("objective") or {}).get("sha256") == odigest):
        return old, False
    if not (Path(workspace) / "snapshots" / snap_id / "verdict" / "summary.json").is_file():
        raise TierError(f"{snap_id} has no verdict of record yet")
    doc = check_day(workspace, snap_id, cluster=cluster, config=config, digest=digest)
    write(workspace, doc)
    return doc, True


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    hits = fires(doc)
    for pid, p in sorted((doc.get("pools") or {}).items()):
        if p.get("result") == "not known":
            out.append(f"{pid}: not known ({p.get('why')})")
            continue
        mine = [h for h in hits if h["pool"] == pid]
        lvls = p.get("levels") or {}
        busy = sum(n for name, n in (p.get("steps") or {}).get("per_level", {}).items()
                   if not name.startswith("under"))
        out.append(f"{pid}: {len(mine)} tier flag(s); {len(p.get('moments') or [])} busy "
                   f"moment(s); levels {', '.join(f'{e:g}' for e in lvls.get('edges') or [])}; "
                   f"{(p.get('flow_control') or {}).get('summary')}"
                   + (f"; {busy} steps above calm" if busy else ""))
        out += [f"{pid}   {finding_text(h['finding'], h['moment'])}" for h in mine]
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _cmd_check(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        doc, ran = run(ws, args.day, redo=args.redo)
    except TierError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Tier check for {args.day}"
          + ("" if ran else " (already checked; --redo to check again)") + ":")
    for line in lines(doc):
        print(f"  {line}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("tiers", help="the tier check: each priority tier at busy moments "
                                     "(offline)")
    sub = p.add_subparsers(dest="tiers_command", required=True)
    c = sub.add_parser("check", help="check one day's tiers and write verdict/tiers.json")
    c.add_argument("--workspace", default=None)
    c.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    c.add_argument("--redo", action="store_true", help="check again even if checked before")
    c.set_defaults(func=_cmd_check)
    from ascender import tier_replay
    tier_replay.add_parser(sub)
