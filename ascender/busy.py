"""Busy periods: each pool's busy windows on one day, from the 30 s data.

Most checks judge a whole UTC day. A 20-minute surge with slow answers can
leave a whole-day goal met. This step finds each pool's busy periods so the
goals (and, offline, the rules) can be judged on them too, next to the day.
It writes `verdict/busy.json`: the windows found. It judges nothing itself.

Offline, from the stored snapshot only. It asks Prometheus nothing.

Two kinds of busy window (a "window set" each), per 30 s step:

    pressure  the pool was near its limit: the pool's saturation (the max of
              `stage="effective"` `llm_d_epp_flow_control_pool_saturation`
              over the EPPs in use) at or over the edge, or requests waiting
              for capacity at a server (`vllm:num_requests_waiting_by_reason
              {reason="capacity"}` summed over the pool's servers above 0).
              The edge is `auto` by default: the lowest holdback ceiling of
              the tiers the tier check judges, else 0.75 (the tier check's
              own cut, ascender/tiers.py). These are facts about capacity,
              not about what is usual for the pool: a pool full every
              afternoon is busy every afternoon.
    peak      the day's own busiest stretch of `peak.length` (1 h), sliding
              on 30 s steps, by requests on the pool's EPPs. The same day
              only, never the 7-day normal (normal is typical, not a target).

Steps to windows (`find_runs`, which the tier check's moments use too):

    1. Each step is busy, calm or not read. A step not read is never busy.
    2. Busy runs with a gap of at most `join_gap` (2 min) are joined.
    3. Runs shorter than `min_length` (5 min) are dropped and counted
       (`dropped_short`), so short bursts are not lost from view.
    4. `tail` (1 min) is added after each run: latency histograms count a
       request in the step it finished, so slow requests that started in the
       surge land just after it.
    5. Clipped to the day; a run that reaches the day's end says
       `continues: next day`.
    6. Overlaps after the tail are merged: windows are sorted, never overlap.

When `pressure` covers 90% or more of the steps read, the result is
`all day`: the windows are still judged, but they raise no flag of their
own, since the day's result already covers it.

Also saved, for comparison: the "busiest 1%" level, worked out from the raw
series the way the rule pack asks it (the 99th percentile of the minute
readings of the pool's saturation), so a day where a rule was softened to
warn while busy windows were found can be seen.

Settings: the `busy:` section of the workspace's `windows.yaml` (the
owner's file; Ascender never writes it). All optional:

    busy:
      defaults:
        pressure: {saturation_edge: auto, capacity_waiting: true}
        peak: {on: true, length: 1h}
        min_length: 5m
        join_gap: 2m
        tail: 1m
        rules: off             # run the rule pack on busy windows (ascender busy rules)
        max_rule_windows: 3    # longest first, per pool per day
      pools:
        pool-a: {pressure: {saturation_edge: 0.6}}

`auto` is worked out again each day from that day's stored router config.
When the edge moves, `busy.json` says from what to what and why.

Same input, same output: no clock time, sorted output, "not known" with a
reason, never zero.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import yaml

from ascender import windows as wr
from detectors.core import files, scope

SCHEMA = "busy/1"
FILE = "busy.json"
RULES_FILE = "busy-rules.json"
CONFIG = "windows.yaml"
SECTION = "busy"
SAT = "llm_d_epp_flow_control_pool_saturation"
#: The recorder's folder name for vllm:num_requests_waiting_by_reason.
WAITING = "vllm_num_requests_waiting_by_reason"
WAITING_REASON = "capacity"
#: The EPP request counter, newest name first, then the older EPP name.
REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
STEPS = wr.DAY_S // wr.STEP_S
SETS = ("pressure", "peak")
RESULTS = ("found", "none", "all day", "not known")
_ROUND = 6

# Hand-picked, pending research (backlog, "Open research: the right time
# windows"). Each is a one-line change.
MIN_LENGTH = "5m"
JOIN_GAP = "2m"
TAIL = "1m"
PEAK_LENGTH = "1h"
#: The edge with no holdback: the tier check's own default cut (tiers.py).
NO_HOLDBACK_EDGE = 0.75
#: Pressure on this share of the steps read or more: busy most of the day.
ALL_DAY_SHARE = 0.9
MAX_RULE_WINDOWS = 3
#: The rule pack's "busiest 1%" reading (run_rules.py DEFAULT_SATURATION_QUERY).
BUSIEST_Q = 0.99

DEFAULTS: dict[str, Any] = {
    "pressure": {"saturation_edge": "auto", "capacity_waiting": True},
    "peak": {"on": True, "length": PEAK_LENGTH},
    "min_length": MIN_LENGTH, "join_gap": JOIN_GAP, "tail": TAIL,
    "rules": "off", "max_rule_windows": MAX_RULE_WINDOWS,
}
_NESTED = {"pressure": ("saturation_edge", "capacity_waiting"), "peak": ("on", "length")}


class BusyError(ValueError):
    pass


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


def _nk(why: str) -> dict[str, Any]:
    return {"not known": why}


# --------------------------------------------------------------------------- #
# Settings (windows.yaml, the busy: section)
# --------------------------------------------------------------------------- #


def _key(k: Any) -> str:
    # YAML 1.1 reads a bare `on:` key as True and `off:` as False
    return "on" if k is True else "off" if k is False else str(k)


def _onoff(v: Any, where: str) -> str:
    if v is True or v == "on":
        return "on"
    if v is False or v == "off":
        return "off"
    raise BusyError(f"{where}: on or off")


def _seconds(v: Any, where: str, *, zero_ok: bool) -> int:
    if isinstance(v, bool):
        raise BusyError(f"{where}: a length like 5m, 90s or 1h")
    if isinstance(v, int):
        s = v
    else:
        m = wr._LENGTH.match(str(v))
        if not m:
            raise BusyError(f"{where}: a length like 5m, 90s or 1h, not {v!r}")
        s = int(m.group(1)) * wr._UNIT_S[m.group(2)]
    if s < 0 or (s == 0 and not zero_ok) or s % wr.STEP_S or s > wr.DAY_S:
        raise BusyError(f"{where}: {v!r} must be a whole number of {wr.STEP_S} s steps, "
                        + ("0" if zero_ok else f"{wr.STEP_S} s") + " to 1 day")
    return s


def _check(where: str, raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise BusyError(f"{where}: a mapping of settings")
    out: dict[str, Any] = {}
    for k0, v in raw.items():
        k = _key(k0)
        if k not in DEFAULTS:
            raise BusyError(f"{where}.{k}: not a setting (one of {', '.join(sorted(DEFAULTS))})")
        if k in _NESTED:
            if not isinstance(v, Mapping):
                raise BusyError(f"{where}.{k}: a mapping ({', '.join(_NESTED[k])})")
            sub = {}
            for k2_0, v2 in v.items():
                k2 = _key(k2_0)
                if k2 not in _NESTED[k]:
                    raise BusyError(f"{where}.{k}.{k2}: not a setting (one of "
                                    f"{', '.join(_NESTED[k])})")
                sub[k2] = v2
            out[k] = sub
        else:
            out[k] = v
    return out


def _merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(base))
    for k, v in over.items():
        if k in _NESTED:
            out[k] = dict(out.get(k) or {}, **v)
        else:
            out[k] = v
    return out


def _normal(where: str, s: Mapping[str, Any]) -> dict[str, Any]:
    """Settings checked and in one form."""
    p = s["pressure"]
    edge = p.get("saturation_edge", "auto")
    if edge != "auto":
        if isinstance(edge, bool) or not isinstance(edge, (int, float)) or not 0 < edge <= 2:
            raise BusyError(f"{where}.pressure.saturation_edge: auto, or a saturation level "
                            "above 0, like 0.75")
        edge = float(edge)
    cap = p.get("capacity_waiting", True)
    if not isinstance(cap, bool):
        raise BusyError(f"{where}.pressure.capacity_waiting: true or false")
    pk = s["peak"]
    peak_on = _onoff(pk.get("on", True), f"{where}.peak.on") == "on"
    peak_len = _seconds(pk.get("length", PEAK_LENGTH), f"{where}.peak.length", zero_ok=False)
    mrw = s["max_rule_windows"]
    if isinstance(mrw, bool) or not isinstance(mrw, int) or mrw < 1:
        raise BusyError(f"{where}.max_rule_windows: a whole number, 1 or more")
    return {"pressure": {"saturation_edge": edge, "capacity_waiting": cap},
            "peak": {"on": peak_on, "length_s": peak_len},
            "min_length_s": _seconds(s["min_length"], f"{where}.min_length", zero_ok=False),
            "join_gap_s": _seconds(s["join_gap"], f"{where}.join_gap", zero_ok=True),
            "tail_s": _seconds(s["tail"], f"{where}.tail", zero_ok=True),
            "rules": _onoff(s["rules"], f"{where}.rules"),
            "max_rule_windows": mrw}


def settings_doc(doc: Any, name: str = CONFIG) -> dict[str, Any]:
    """{"defaults": {...}, "pools": {pool: {...}}} from a windows.yaml's
    content (its other sections are not this step's)."""
    if doc is None:
        doc = {}
    if not isinstance(doc, Mapping):
        raise BusyError(f"{name} must be a mapping")
    sec = doc.get(SECTION) or {}
    if not isinstance(sec, Mapping):
        raise BusyError(f"{name}: {SECTION}: must be a mapping (defaults:, pools:)")
    unknown = sorted(set(map(str, sec)) - {"defaults", "pools"})
    if unknown:
        raise BusyError(f"{name}: {SECTION}.{unknown[0]}: not a part (defaults or pools)")
    pools = sec.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise BusyError(f"{name}: {SECTION}.pools must be a mapping of pool id to its settings")
    where = f"{name}: {SECTION}"
    base = _merge(DEFAULTS, _check(f"{where}.defaults", sec.get("defaults")))
    out = {"defaults": _normal(f"{where}.defaults", base), "pools": {}}
    for pid, raw in sorted(pools.items(), key=lambda kv: str(kv[0])):
        mine = _merge(base, _check(f"{where}.pools.{pid}", raw))
        out["pools"][str(pid)] = _normal(f"{where}.pools.{pid}", mine)
    return out


def load_config(workspace: Path, path: Optional[Path] = None
                ) -> tuple[dict[str, Any], Optional[str]]:
    """(settings, sha256 of the file or None). No file: the defaults."""
    p = Path(path) if path is not None else Path(workspace) / CONFIG
    if not p.is_file():
        return settings_doc({}), None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise BusyError(f"{p.name} is not YAML: {str(exc).splitlines()[0]}") from None
    return settings_doc(doc, p.name), hashlib.sha256(p.read_bytes()).hexdigest()


def pool_settings(config: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    return dict((config.get("pools") or {}).get(pool_id) or config["defaults"])


# --------------------------------------------------------------------------- #
# Runs of busy steps (one copy; the tier check's moments use it too)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Run:
    """Steps `start` to `end` (end not included, tail added); `last` is the
    last busy step."""
    start: int
    end: int
    last: int


def find_runs(busy: Sequence[Any], *, join: int, min_steps: int = 1, tail: int = 0
              ) -> tuple[list[Run], int]:
    """(runs, how many were dropped as too short). `busy`: per step, truthy
    when busy (None and False are not). `join`: runs with at most this many
    steps between them are one. `min_steps`: shorter runs (before the tail)
    are dropped. `tail`: steps added after each run, clipped to the day.
    Runs that overlap after the tail are merged."""
    n = len(busy)
    raw: list[list[int]] = []
    for i, b in enumerate(busy):
        if not b:
            continue
        if raw and i - raw[-1][1] - 1 <= join:
            raw[-1][1] = i
        else:
            raw.append([i, i])
    kept: list[Run] = []
    dropped = 0
    for a, last in raw:
        if last - a + 1 < min_steps:
            dropped += 1
            continue
        kept.append(Run(a, min(n, last + 1 + tail), last))
    out: list[Run] = []
    for r in kept:
        if out and r.start < out[-1].end:
            prev = out[-1]
            out[-1] = Run(prev.start, max(prev.end, r.end), max(prev.last, r.last))
        else:
            out.append(r)
    return out, dropped


# --------------------------------------------------------------------------- #
# Reading the day
# --------------------------------------------------------------------------- #


def saturation_steps(series: wr.Series, day: str, *, namespace: str, label: str,
                     epps: Sequence[str], inference_pools: Sequence[str] = ()
                     ) -> tuple[list[Optional[float]], dict[str, list[Optional[float]]],
                                Optional[str]]:
    """(effective saturation per step, {other stage: per step}, why not).
    The max over the EPPs in use only: a spare EPP computes its own."""
    if not series.files(SAT):
        return [None] * STEPS, {}, f"no {SAT} stored"
    if not epps:
        return [None] * STEPS, {}, "no EPP in use that day"
    t0 = wr.day_start(day)
    eff: list[Optional[float]] = [None] * STEPS
    stages: dict[str, list[Optional[float]]] = {}
    want = set(epps)
    ips = set(inference_pools)
    any_kept = False
    for chunk in series.chunks(SAT):
        for lab, pts in chunk:
            if lab.get("namespace") not in (None, namespace) or lab.get(label) not in want:
                continue
            if ips and lab.get("inference_pool") not in ips:
                continue
            st = lab.get("stage") or "effective"
            arr = eff if st == "effective" else stages.setdefault(st, [None] * STEPS)
            any_kept = True
            for t, v in pts:
                i = int((t - t0) // wr.STEP_S)
                if 0 <= i < STEPS and not math.isnan(v):
                    arr[i] = v if arr[i] is None else max(arr[i], v)
    if not any_kept:
        return eff, stages, f"no {SAT} series on the EPPs in use ({', '.join(epps)})"
    return eff, dict(sorted(stages.items())), None


def capacity_steps(series: wr.Series, day: str, keep: Any
                   ) -> tuple[Optional[list[Optional[float]]], Optional[str]]:
    """(requests waiting for capacity per step, summed over the pool's
    servers; None where no server reported), or (None, why)."""
    if not series.files(WAITING):
        return None, "no vllm:num_requests_waiting_by_reason stored"
    t0 = wr.day_start(day)
    out: list[Optional[float]] = [None] * STEPS
    any_kept = False
    for chunk in series.chunks(WAITING):
        for lab, pts in chunk:
            if lab.get("reason") != WAITING_REASON or not keep(lab):
                continue
            any_kept = True
            for t, v in pts:
                i = int((t - t0) // wr.STEP_S)
                if 0 <= i < STEPS and not math.isnan(v):
                    out[i] = v if out[i] is None else out[i] + v
    if not any_kept:
        return None, (f'no vllm:num_requests_waiting_by_reason{{reason="{WAITING_REASON}"}} '
                      "series on the pool's servers")
    return out, None


def request_steps(series: wr.Series, day: str, keep: Any
                  ) -> tuple[Optional[list[Optional[float]]], Optional[str], Optional[str]]:
    """(requests per step on the pool's EPPs, the counter read, why not)."""
    name = next((n for n in REQUESTS if series.files(n)), None)
    if name is None:
        return None, None, "no EPP request counter stored"
    t = wr.counter_table(series, name, day, f"{wr.STEP_S}s", keep=keep, max_step_s=math.inf)
    if not t.known:
        return None, name, t.why
    (row,) = t.groups.values()
    return [r.value if r.known else None for r in row], name, None


def busiest_1pct(sat: Sequence[Optional[float]]) -> Optional[float]:
    """The rule pack's busiest-1% level from the 30 s steps: the 99th
    percentile (Prometheus' quantile_over_time) of the readings at each
    minute, the subquery's 1 m steps."""
    vals = sorted(v for i, v in enumerate(sat) if i % 2 == 0 and v is not None)
    if not vals:
        return None
    rank = BUSIEST_Q * (len(vals) - 1)
    lo = math.floor(rank)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (rank - lo)


def _judged_tier_requests(series: wr.Series, day: str, who: Any
                          ) -> tuple[Optional[dict[str, float]], Optional[str]]:
    """(per tier, the day's requests in the measure the tier check judges
    (the prefill side's request time on a split pool, else streaming TTFT),
    from the +Inf bucket only; why not). None with why when that histogram
    is not stored or can't be read: not read is never "no requests"."""
    from ascender import tiers as tm

    def inf_counts(metric: str, epps: list[str], extra: tuple
                   ) -> tuple[Optional[dict[str, float]], Optional[str]]:
        if not epps:
            return None, f"no EPP to read {metric} on"
        if not series.files(metric + "_bucket"):
            return None, f"no {metric}_bucket stored"
        base = tm._keep(who, epps, extra)

        def keep(lab: Mapping[str, str]) -> bool:
            return lab.get("le") in ("+Inf", "inf", "Inf") and base(lab)
        t = wr.bucket_table(series, metric, day, "1d", by=(tm.TIER,), keep=keep,
                            max_step_s=math.inf)
        if not t.known:
            return None, t.why
        return {g[0]: float((row[0].value or {}).get(math.inf, 0.0))
                for g, row in t.groups.items() if row[0].known and g[0] != ""}, None
    pre, _why = inf_counts(tm.DURATION, who.prefill, ())
    return (pre, None) if pre else inf_counts(tm.TTFT, who.user, (("streaming", "true"),))


def edge_for(ws: Path, cluster: Any, pool_id: str, day: str, s: Mapping[str, Any],
             series: wr.Series, who: Any) -> dict[str, Any]:
    """{"saturation": the edge, "from": why that value}."""
    from ascender import flow_control, tiers as tm
    set_edge = s["pressure"]["saturation_edge"]
    if set_edge != "auto":
        return {"saturation": set_edge, "from": f"set in {CONFIG}"}
    fc = flow_control.pool_day(ws, cluster, pool_id, day, series=series)
    all_ceil = (((fc.get("ceilings") or {}).get("by_tier") or {})
                if fc.get("on") in ("on", "mixed") else {})
    if all_ceil:
        tconfig, _ = tm.load_config(ws)
        min_req = tm.pool_settings(tconfig, pool_id)["min_requests"]
        per, why = _judged_tier_requests(series, day, who)
        if per is None:
            return {"saturation": NO_HOLDBACK_EDGE,
                    "from": (f"a holdback is set, but the tiers' requests were not read ({why}), "
                             "so which tiers the tier check judges is not known: the tier "
                             "check's default")}
        judged = {t: c for t, c in all_ceil.items() if per.get(t, 0.0) >= min_req}
        if judged:
            low = min(judged, key=lambda t: (judged[t], t))
            return {"saturation": float(judged[low]),
                    "from": (f"the lowest holdback ceiling of the tiers the tier check judges "
                             f"(tier {low}; tiers with at least {min_req} requests)")}
        return {"saturation": NO_HOLDBACK_EDGE,
                "from": (f"a holdback is set, but no tier had {min_req} requests: the tier "
                         "check's default")}
    if fc.get("on") == "not known":
        return {"saturation": NO_HOLDBACK_EDGE,
                "from": f"the router config is not known ({fc.get('why')}): the tier check's "
                        "default"}
    return {"saturation": NO_HOLDBACK_EDGE, "from": "no holdback: the tier check's default"}


# --------------------------------------------------------------------------- #
# One pool, one day
# --------------------------------------------------------------------------- #


def _text(day: str, t: float) -> str:
    if t >= wr.day_start(day) + wr.DAY_S:
        return "24:00"
    return wr._hhmm(t)


def _wid(kind: str, text: str) -> str:
    return f"{kind}-{text.replace(':', '')}"


def _summary_pool(ws: Path, day: str, pool_id: str) -> dict[str, Any]:
    p = Path(ws) / "snapshots" / day / "verdict" / "summary.json"
    if not p.is_file():
        return {}
    return ((json.loads(p.read_text(encoding="utf-8")).get("pools") or {}).get(pool_id)) or {}


def find_pool(ws: Path, cluster: Any, pool_id: str, day: str, *, settings: Mapping[str, Any],
              views: Mapping[str, Any], series: wr.Series) -> dict[str, Any]:
    from ascender import goals, tiers as tm
    s = dict(settings)
    view = views[pool_id]
    pool = cluster.pool(pool_id)
    who = tm.who(view, _summary_pool(ws, day, pool_id), pool)
    t0 = wr.day_start(day)
    out: dict[str, Any] = {"settings": _settings_words(s), "epps": {"in_use": who.in_use},
                           "signals": {}, "sets": {"pressure": [], "peak": []}}

    # what tells a step is busy
    sat, stages, sat_why = saturation_steps(series, day, namespace=who.namespace,
                                            label=who.label, epps=who.in_use,
                                            inference_pools=who.inference_pools)
    out["signals"]["saturation"] = "read" if sat_why is None else _nk(sat_why)
    cap: Optional[list[Optional[float]]] = None
    if not s["pressure"]["capacity_waiting"]:
        out["signals"]["capacity_waiting"] = f"off in {CONFIG}"
    elif view.shared_namespace and not view.server_label:
        out["signals"]["capacity_waiting"] = _nk(
            "the pool shares its namespace and the day's snapshot names no server label for "
            "it, so its servers cannot be told apart")
    else:
        cap, cap_why = capacity_steps(series, day, goals.server_keep(view, None))
        out["signals"]["capacity_waiting"] = "read" if cap_why is None else _nk(cap_why)

    edge = edge_for(ws, cluster, pool_id, day, s, series, who)
    out["edge"] = dict(edge)
    cut = edge["saturation"]
    # With no saturation all day, no waiting for capacity says the step is
    # calm only when the router's flow control is known to be off. When it
    # is on (or not known), the EPP may hold requests back, so the servers
    # do not queue, and a step with no waiting is not read.
    fc_on: Optional[str] = None
    if sat_why is not None and cap is not None:
        from ascender import flow_control
        fc_on = flow_control.pool_day(ws, cluster, pool_id, day, series=series).get("on")
    waiting_alone = sat_why is not None and fc_on == "off"
    marks: list[Optional[bool]] = []
    why_at: list[tuple[bool, bool]] = []
    sat_gaps = 0
    for i in range(STEPS):
        v = sat[i] if sat_why is None else None
        c = cap[i] if cap is not None else None
        hot = v is not None and v >= cut - 1e-12
        waits = c is not None and c > 0
        # Saturation not read at this step: no waiting for capacity says
        # nothing (the EPP holds requests back, so the servers do not
        # queue), so the step is not read unless requests waited.
        if (v is None and c is None) or (v is None and not waits and not waiting_alone):
            sat_gaps += v is None and c is not None
            marks.append(None)
            why_at.append((False, False))
            continue
        marks.append(hot or waits)
        why_at.append((hot, waits))
    read = sum(1 for m in marks if m is not None)
    out["steps"] = {"read": read, "pressure": sum(1 for m in marks if m),
                    "saturation_at_edge": sum(1 for h, _w in why_at if h),
                    "capacity_waiting": sum(1 for _h, w in why_at if w)}
    b1 = busiest_1pct(sat) if sat_why is None else None
    out["busiest_1pct"] = _r(b1) if b1 is not None else _nk(sat_why or "no saturation reading")

    # pressure windows
    if sat_why is not None and cap is None:
        why = "; ".join(f"{k.replace('_', ' ')}: {v['not known'] if isinstance(v, Mapping) else v}"
                        for k, v in out["signals"].items())
        out["result"] = "not known"
        out["why"] = f"neither busy measure could be read ({why})"
    else:
        step = wr.STEP_S
        runs, dropped = find_runs(marks, join=s["join_gap_s"] // step,
                                  min_steps=s["min_length_s"] // step, tail=s["tail_s"] // step)
        out["dropped_short"] = dropped
        wins = []
        for r in runs:
            start, end = t0 + r.start * step, t0 + r.end * step
            idx = range(r.start, r.end)
            w: dict[str, Any] = {"start": int(start), "end": int(end),
                                 "start_text": _text(day, start), "end_text": _text(day, end),
                                 "steps": r.end - r.start}
            w["id"] = _wid("pressure", w["start_text"])
            w["why"] = sorted({"saturation" for i in idx if why_at[i][0]}
                              | {"capacity waiting" for i in idx if why_at[i][1]})
            hot = [i for i in idx if sat_why is None and sat[i] is not None]
            if hot:
                pk = max(hot, key=lambda i: (sat[i], -i))
                w["peak"] = _r(sat[pk])
                w["peak_at"] = _text(day, t0 + pk * step)
                for st, arr in stages.items():
                    vals = [arr[i] for i in idx if arr[i] is not None]
                    if vals:
                        w.setdefault("stages", {})[st] = _r(max(vals))
            unread = sum(1 for i in idx if marks[i] is None)
            if unread:
                w["gap"] = f"{unread} of its {len(idx)} steps were not read"
            if r.last == STEPS - 1:
                w["continues"] = "next day"
            wins.append(w)
        out["sets"]["pressure"] = wins
        if not read:
            out["result"] = "not known"
            out["why"] = "no step of the day could be read"
        elif not wins:
            out["result"] = "none"
        elif out["steps"]["pressure"] >= ALL_DAY_SHARE * read and \
                (sat_why is None or waiting_alone):
            # (with only the waiting steps read, every step read is busy:
            # whether the day was busy most of the time is not known)
            out["result"] = "all day"
            out["note"] = (f"busy most of the day ({out['steps']['pressure']} of {read} steps "
                           "read): a capacity question for the tier check and the rules")
        else:
            out["result"] = "found"
        notes = []
        if waiting_alone:
            notes.append(f"no saturation data ({sat_why}): pressure windows come from "
                         "capacity waiting alone (flow control is off)")
        elif sat_why is not None:
            notes.append(f"no saturation data ({sat_why}) and flow control is "
                         f"{'on' if fc_on in ('on', 'mixed') else 'not known'}: only steps "
                         "where requests waited for capacity are read; the rest are not "
                         "read, not calm")
        if sat_gaps and not sat_why:
            notes.append(f"saturation was not read in {sat_gaps} steps with no request "
                         "waiting for capacity: those steps are not read, not calm")
        if read < STEPS:
            notes.append(f"{read} of the day's {STEPS} steps could be read; only those were "
                         "searched")
        if notes:
            out["notes"] = notes

    # the peak window
    if not s["peak"]["on"]:
        out["peak_result"] = "off"
        out["signals"]["requests"] = f"peak off in {CONFIG}"
    elif view.epps is None:
        out["peak_result"] = "not known"
        out["peak_why"] = view.epp_why or "the EPPs that carried the pool's traffic are not known"
        out["signals"]["requests"] = _nk(out["peak_why"])
    else:
        reqs, name, rwhy = request_steps(series, day, goals.epp_keep(view))
        out["signals"]["requests"] = "read" if rwhy is None else _nk(rwhy)
        if reqs is None:
            out["peak_result"] = "not known"
            out["peak_why"] = rwhy
        else:
            pk = _peak(day, reqs, s["peak"]["length_s"] // wr.STEP_S)
            if pk is None:
                out["peak_result"] = "not known"
                out["peak_why"] = f"no requests counted on the pool's EPPs ({name})"
            else:
                out["peak_result"] = "found"
                out["sets"]["peak"] = [pk]
    return out


def none_words(bpool: Mapping[str, Any]) -> str:
    """Why a pool's result is "none", in words: the whole day, or only the
    steps read (the rest was not read, so is not "calm")."""
    read = (bpool.get("steps") or {}).get("read")
    if isinstance(read, int) and read < STEPS:
        return (f"no busy period in the {read} of the day's {STEPS} steps read (the rest "
                "was not read)")
    return "no busy period today"


def _peak(day: str, reqs: Sequence[Optional[float]], length: int) -> Optional[dict[str, Any]]:
    """The busiest stretch of `length` steps (the earliest on a tie), or
    None when no request was counted."""
    vals = [v or 0.0 for v in reqs]
    if not any(v > 0 for v in vals):
        return None
    length = max(1, min(length, len(vals)))
    run = sum(vals[:length])
    best, best_i = run, 0
    for i in range(1, len(vals) - length + 1):
        run += vals[i + length - 1] - vals[i - 1]
        if run > best + 1e-9:
            best, best_i = run, i
    t0 = wr.day_start(day)
    start, end = t0 + best_i * wr.STEP_S, t0 + (best_i + length) * wr.STEP_S
    w: dict[str, Any] = {"start": int(start), "end": int(end), "start_text": _text(day, start),
                         "end_text": _text(day, end), "steps": length,
                         "requests": _r(sum(vals[best_i:best_i + length]))}
    w["id"] = _wid("peak", w["start_text"])
    unread = sum(1 for v in reqs[best_i:best_i + length] if v is None)
    if unread:
        w["gap"] = f"{unread} of its {length} steps were not read"
    return w


def _settings_words(s: Mapping[str, Any]) -> dict[str, Any]:
    def ln(x: int) -> str:
        return f"{x // 3600}h" if x and x % 3600 == 0 else f"{x // 60}m" if x % 60 == 0 \
            else f"{x}s"
    return {"pressure": dict(s["pressure"]),
            "peak": {"on": s["peak"]["on"], "length": ln(s["peak"]["length_s"])},
            "min_length": ln(s["min_length_s"]), "join_gap": ln(s["join_gap_s"]),
            "tail": ln(s["tail_s"]), "rules": s["rules"],
            "max_rule_windows": s["max_rule_windows"]}


def _edge_change(ws: Path, day: str, pool_id: str, edge: Mapping[str, Any]
                 ) -> Optional[dict[str, Any]]:
    """The edge's move since the day before, when its busy.json says another."""
    before = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    old = read(ws, before)
    pe = ((((old or {}).get("pools") or {}).get(pool_id) or {}).get("edge") or {})
    if pe.get("saturation") is None or pe.get("saturation") == edge.get("saturation"):
        return None
    return {"from": pe.get("saturation"), "to": edge.get("saturation"), "since": before,
            "why": f"was {pe.get('from')}; now {edge.get('from')}"}


def find_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
             config: Optional[Mapping[str, Any]] = None, digest: Optional[str] = None,
             pools: Optional[Iterable[str]] = None) -> dict[str, Any]:
    """Every pool's busy windows on one day (or the `pools` named)."""
    from ascender import goals
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if config is None:
        config, digest = load_config(ws)
    views = goals.pool_views(ws, snap_id, cluster)
    series = wr.Series(ws / "snapshots" / snap_id)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "config": {"file": CONFIG, "sha256": digest}, "pools": {}}
    want = set(pools) if pools is not None else None
    for pool in cluster.pools:
        if want is not None and pool.id not in want:
            continue
        try:
            p = find_pool(ws, cluster, pool.id, snap_id, settings=pool_settings(config, pool.id),
                          views=views, series=series.scoped(pool.namespace))
            ch = _edge_change(ws, snap_id, pool.id, p["edge"])
            if ch:
                p["edge"]["changed"] = ch
            doc["pools"][pool.id] = p
        except (OSError, ValueError, KeyError) as exc:
            doc["pools"][pool.id] = {"result": "not known", "sets": {"pressure": [], "peak": []},
                                     "why": f"could not be read: {type(exc).__name__}: {exc}"}
        series._cache.clear()
    return doc


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def rules_path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / RULES_FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = path_for(workspace, snap_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def read_rules(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = rules_path_for(workspace, snap_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/busy.json, then the snapshot's file list. Unchanged content
    leaves both as they are."""
    from ascender.snapshot import manifest
    path = path_for(workspace, str(doc["snapshot_id"]))
    text = json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n"
    if not (path.is_file() and path.read_text(encoding="utf-8") == text):
        files.atomic_write_text(path, text)
    manifest.refresh_files(path.parents[1])
    return path


def run(workspace: Path, snap_id: str, *, redo: bool = False,
        cluster: Optional[scope.Cluster] = None) -> tuple[dict[str, Any], bool]:
    """(the day's busy windows, whether they were found now). A day with a
    result keeps it unless `redo`, or unless windows.yaml changed."""
    old = read(workspace, snap_id)
    config, digest = load_config(workspace)
    if old is not None and not redo and (old.get("config") or {}).get("sha256") == digest:
        return old, False
    if not (Path(workspace) / "snapshots" / snap_id / "verdict" / "summary.json").is_file():
        raise BusyError(f"{snap_id} has no verdict of record yet")
    doc = find_day(workspace, snap_id, cluster=cluster, config=config, digest=digest)
    write(workspace, doc)
    return doc, True


def spans_of(pool_doc: Optional[Mapping[str, Any]], set_name: str) -> list[tuple[int, int]]:
    """A set's windows as [(start, end)]."""
    return [(int(w["start"]), int(w["end"]))
            for w in ((pool_doc or {}).get("sets") or {}).get(set_name) or []]


def _minutes(wins: Sequence[Mapping[str, Any]]) -> float:
    return round(sum(w["end"] - w["start"] for w in wins) / 60.0, 1)


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        res = p.get("result")
        wins = (p.get("sets") or {}).get("pressure") or []
        if res == "not known":
            part = f"busy periods not known ({p.get('why')})"
        elif res == "none":
            part = none_words(p)
        else:
            part = (f"{len(wins)} busy period(s), {_minutes(wins):g} min: "
                    + ", ".join(f"{w['start_text']}-{w['end_text']}" for w in wins) + " UTC")
            if res == "all day":
                part += " (busy most of the day)"
        edge = p.get("edge") or {}
        if edge.get("saturation") is not None:
            part += f"; edge {edge['saturation']:g} ({edge.get('from')})"
        if (edge.get("changed") or {}).get("from") is not None:
            ch = edge["changed"]
            part += f"; the edge moved from {ch['from']:g} to {ch['to']:g} since {ch['since']}"
        if p.get("dropped_short"):
            part += f"; {p['dropped_short']} short burst(s) left out"
        peak = (p.get("sets") or {}).get("peak") or []
        if peak:
            part += (f"; busiest hour {peak[0]['start_text']}-{peak[0]['end_text']} UTC "
                     f"({peak[0].get('requests'):g} requests)")
        elif p.get("peak_result") == "not known":
            part += f"; busiest hour not known ({p.get('peak_why')})"
        out.append(f"{pid}: {part}")
    return out


def rules_due(workspace: Path, snap_id: str, doc: Optional[Mapping[str, Any]]
              ) -> list[str]:
    """For the tick: each pool whose busy settings say `rules: on`, with busy
    windows that day and no busy rule result yet. The tick does not start
    the local Prometheus itself; the lines say which command does."""
    if not doc:
        return []
    config, _ = load_config(workspace)
    done = (read_rules(workspace, snap_id) or {}).get("pools") or {}
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        if pool_settings(config, pid)["rules"] != "on" or pid in done:
            continue
        if not (p.get("sets") or {}).get("pressure"):
            continue
        out.append(f"{pid}: busy rules are on and not run for {snap_id} yet: run "
                   f"`ascender busy rules --day {snap_id} --pool {pid}` (it starts the local "
                   f"Prometheus), then `ascender tick --snapshot {snap_id}` raises their flags")
    return out
