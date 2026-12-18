"""The day's traffic for the pool twin, rebuilt from the saved series (#209).

    ascender sim traffic --case ID --day D

writes `twin/traffic.yaml` and `twin/traffic.json` in the finding's study
folder (the folder `ascender sim twin` writes; ascender/sim/twin.py):

  traffic.yaml  a BLIS workload spec: the traffic of the problem's hours,
                window by window. BLIS reads it with `blis run
                --workload-spec traffic.yaml`; the scenario does not name
                it (a Scenario's `workload:` slot takes a catalog shape, a
                trace or a replay, never this file).
  traffic.json  where every number came from: the span and why, each
                window's request count and rate with the saved series it
                was read from (or why it was filled), which size table
                each window uses, and the shared prompt start with how
                rough it is.

**The format** is BLIS's workload spec at the pinned release, v0.26.0
(inference-sim sim/workload/spec.go, distribution.go, generator.go).
`problems()` holds a generated file to its rules: version "2", one client
with `rate_fraction`, a poisson `arrival`, client-level size spreads, and
`lifecycle.windows`, each with `start_us`, `end_us` and its own
`trace_rate`. `aggregate_rate: 0` is BLIS's absolute rate mode: each
window's `trace_rate` is its rate in requests per second, used as it is.
A size spread is `type: empirical` with `params` a table of token count
(an integer, written as a string key) -> probability. A window with its own
sizes gives them as `input_distribution` / `output_distribution`; a window
without takes the client's (the whole span's), as BLIS does. Strict keys:
BLIS refuses a key it does not know.

**Span:** the problem's windows, plus one warm-up hour before, cut into
5-minute windows (on 5-minute lines, inside the day). The problem's
windows are the finding's own when it has them: the windows its goal
missed that day (`verdict/goals.json`, the SLO check). Otherwise the
floor's onset: the hours it found off that day (`cases/ID/floor.json`,
`onset.data.hours_off`; `ascender case floor ID` writes it). With neither,
it stops and says so. The span runs from the first problem window's start
(less the warm-up) to the last one's end, so it has no holes.

**Rate per window:** the increase of the router's request counter
(`llm_d_epp_request_total`, or the older `inference_objective_request_total`)
over the pool's EPPs that day (goals.pool_views). When the router has none
for the pool, vLLM's `request_success_total` summed over the pool's
servers (only the decode servers when the pool has prefill and decode
servers: each request ends on both). How the counters are read
(ascender/windows.py): a counter that goes down restarted, so its new value
is the increase; a step of up to 5 minutes (a few missed scrapes) counts in
the window it starts in; a longer one leaves every window it touches not
read. A window
not read takes the mean of the nearest read windows before and after it,
and traffic.json marks it "filled" with why. A window with no requests has
rate 0. When no window of the span can be read from either counter, it
stops: no empty traffic is built.

**Sizes per window:** the router's prompt and output size histograms
(`llm_d_epp_request_input_tokens`, `..._output_tokens`, or the older
names), else vLLM's (`vllm:request_prompt_tokens`,
`vllm:request_generation_tokens`; the recorder exports those for every
pool, ascender/recorder/rawdata.py check_metrics). Each window's bucket
increases become an empirical table: each bucket stands at its middle (the
top `+Inf` bucket at the highest finite edge), weighted by its requests. A
window with no size data (no requests, or not read) takes the whole span's
table, and traffic.json says so and why. With no size data in the whole
span, it stops: sizes are never invented.

**Shared prompt starts:** one `prefix_group` whose `prefix_length` is the
measured prefix-cache hit rate (`prefix_cache_hits_total` /
`prefix_cache_queries_total` over the pool's servers and the span) times
the span's mean prompt size. This is rough, and traffic.json says so.
At v0.26.0, BLIS adds a group's shared prefix only to requests of clients
without per-window settings (generator.go generateRequestsForWindow does
not add it), so for this file it has no effect yet; the prompt sizes are
therefore not shortened by it. traffic.json says this too.

**With the twin:** both commands write the same `twin/` folder. This
command refuses when the folder holds a twin built for another day (build
both for one day). `ascender sim twin` keeps traffic built for the same day
when it rebuilds the twin, and drops traffic built for another day (its
twin.json notes say which).

Reads saved data only (the day's series, goals.json and floor.json). Runs
nothing. Needs no go.
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger
from ascender import windows as wr

SCHEMA = "pool-traffic/1"
TRAFFIC, RECORD = "traffic.yaml", "traffic.json"
FILES = (TRAFFIC, RECORD)
#: One window of the traffic file, in seconds.
WINDOW_S = 300
#: The warm-up before the problem's first window, in seconds.
WARMUP_S = 3600
#: The BLIS release whose workload spec this file follows.
FORMAT_REF = "v0.26.0"
CLIENT_ID = "replay"
PREFIX_GROUP = "shared-start"

ROUTER_REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
VLLM_REQUESTS = "vllm:request_success_total"
ROUTER_SIZES = {"prompt": ("llm_d_epp_request_input_tokens", "inference_objective_input_tokens"),
                "output": ("llm_d_epp_request_output_tokens",
                           "inference_objective_output_tokens")}
VLLM_SIZES = {"prompt": "vllm:request_prompt_tokens", "output": "vllm:request_generation_tokens"}
CACHE_QUERIES = ("vllm:prefix_cache_queries_total", "vllm:gpu_prefix_cache_queries_total")
CACHE_HITS = ("vllm:prefix_cache_hits_total", "vllm:gpu_prefix_cache_hits_total")

#: What this reads raw from a saved day that no other check asks for:
#: vLLM's own size histograms, the fallback when the router has none. The
#: recorder exports these for every pool (rawdata.check_metrics).
RAW_INPUTS: dict[str, str] = {f"{VLLM_SIZES[k]}_bucket": "namespace" for k in ("prompt", "output")}

ROUGH = ("rough: one shared start for every request, sized from the pool's whole hit rate "
         "over the span; real prompts share many starts of many lengths")
BLIS_PREFIX_NOTE = (f"BLIS {FORMAT_REF} adds a prefix group's tokens only to requests of "
                    "clients without per-window settings (inference-sim sim/workload/"
                    "generator.go, generateRequestsForWindow does not add them), so for this "
                    "file the shared start has no effect yet; the prompt sizes are not "
                    "shortened by it")


class TrafficError(Exception):
    """The traffic can't be built; the message says why."""


# --------------------------------------------------------------------------- #
# BLIS's workload spec, v0.26.0 (inference-sim sim/workload/spec.go)
# --------------------------------------------------------------------------- #

WORKLOAD_KEYS = frozenset((
    "version", "seed", "category", "clients", "cohorts", "aggregate_rate", "horizon",
    "num_requests", "servegen_data", "inference_perf", "goodput_slo_targets", "phases",
    "protocol", "duration_us", "warmup_us", "warmup_requests", "random_range_ratio"))
CLIENT_KEYS = frozenset((
    "id", "tenant_id", "slo_class", "model", "adapter", "rate_fraction", "concurrency",
    "think_time_us", "ramp_up_us", "arrival", "input_distribution", "output_distribution",
    "prefix_group", "prefix_length", "streaming", "network", "lifecycle", "multimodal",
    "reasoning", "timeout", "slo_target_us", "phase", "closed_loop"))
ARRIVAL_KEYS = frozenset(("process", "cv", "shape", "scale"))
DIST_KEYS = frozenset(("type", "params", "file"))
LIFECYCLE_KEYS = frozenset(("windows",))
WINDOW_KEYS = frozenset(("start_us", "end_us", "trace_rate", "arrival", "input_distribution",
                         "output_distribution"))
ARRIVAL_PROCESSES = frozenset(("poisson", "gamma", "weibull", "constant"))
DIST_TYPES = frozenset(("gaussian", "exponential", "pareto_lognormal", "lognormal", "empirical",
                        "constant", "uniform"))
CATEGORIES = frozenset(("", "language", "multimodal", "reasoning"))
SLO_CLASSES = frozenset(("", "critical", "standard", "sheddable", "batch", "background"))
_INT_KEY = re.compile(r"^[+-]?\d+")


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _keys(where: str, doc: Any, allowed: frozenset) -> list[str]:
    if not isinstance(doc, Mapping):
        return [f"{where} is not a mapping"]
    return [f"{where}: BLIS does not know the key {k!r}" for k in doc if k not in allowed]


def _dist(where: str, d: Any) -> list[str]:
    out = _keys(where, d, DIST_KEYS)
    if out:
        return out
    if d.get("type") not in DIST_TYPES:
        return [f"{where}: unknown distribution type {d.get('type')!r}"]
    params = d.get("params") or {}
    if not isinstance(params, Mapping):
        return [f"{where}.params is not a mapping"]
    for k, v in params.items():
        if not _num(v):
            out.append(f"{where}.params.{k} must be a finite number, got {v!r}")
    if d["type"] == "empirical" and not d.get("file"):
        if not params:
            out.append(f"{where}: an empirical distribution needs a file or inline params")
        for k in params:
            if not isinstance(k, str) or not _INT_KEY.match(k):
                out.append(f"{where}: empirical key {k!r} is not an integer written as a "
                           "string")
        if params and not any(_num(v) and v > 0 for v in params.values()):
            out.append(f"{where}: no token count has a probability above 0")
    return out


def problems(doc: Any) -> list[str]:
    """Why BLIS v0.26.0 would refuse this workload spec ([] = it would load
    it), for the parts a traffic file uses: the keys at every level (BLIS
    reads strictly), the rate mode, the client, its spreads and its
    windows (WorkloadSpec.Validate, validateClient, validateDistSpec,
    NewLengthSampler)."""
    out = _keys("the workload spec", doc, WORKLOAD_KEYS)
    if out:
        return out
    if str(doc.get("version", "")) not in ("", "1", "2"):
        out.append(f"version {doc.get('version')!r} is not 2")
    if doc.get("category", "") not in CATEGORIES:
        out.append(f"unknown category {doc.get('category')!r}")
    clients = doc.get("clients") or []
    if not isinstance(clients, list) or not clients:
        return out + ["the workload spec has no client"]
    rate = doc.get("aggregate_rate", 0)
    if not _num(rate) or rate < 0:
        out.append(f"aggregate_rate {rate!r} must be 0 or a positive number")
    classes = set()
    for i, c in enumerate(clients):
        where = f"clients[{i}]"
        bad = _keys(where, c, CLIENT_KEYS)
        if bad:
            out += bad
            continue
        classes.add(c.get("slo_class", "") != "")
        if c.get("slo_class", "") not in SLO_CLASSES:
            out.append(f"{where}: unknown slo_class {c.get('slo_class')!r}")
        conc = c.get("concurrency", 0) or 0
        windows = (c.get("lifecycle") or {}).get("windows") if isinstance(
            c.get("lifecycle"), Mapping) else None
        if conc == 0:
            rf = c.get("rate_fraction")
            if not _num(rf) or rf <= 0:
                out.append(f"{where}.rate_fraction must be a positive number, got {rf!r}")
            arr = c.get("arrival")
            out += _keys(f"{where}.arrival", arr, ARRIVAL_KEYS)
            if isinstance(arr, Mapping) and arr.get("process") not in ARRIVAL_PROCESSES:
                out.append(f"{where}: unknown arrival process {arr.get('process')!r}")
            if rate == 0 and (not windows or any(
                    not isinstance(w, Mapping) or w.get("trace_rate") is None for w in windows)):
                out.append(f"{where}: aggregate_rate is 0 (absolute rate mode), so every "
                           "lifecycle window needs a trace_rate")
        pl = c.get("prefix_length", 0)
        if not isinstance(pl, int) or isinstance(pl, bool) or pl < 0:
            out.append(f"{where}.prefix_length must be a whole number, 0 or more")
        for k in ("input_distribution", "output_distribution"):
            out += _dist(f"{where}.{k}", c.get(k))
        if "lifecycle" in c:
            out += _keys(f"{where}.lifecycle", c["lifecycle"], LIFECYCLE_KEYS)
            if not windows:
                out.append(f"{where}: lifecycle specified with no windows")
            for j, w in enumerate(windows or []):
                ww = f"{where}.lifecycle.windows[{j}]"
                bad = _keys(ww, w, WINDOW_KEYS)
                if bad:
                    out += bad
                    continue
                s, e = w.get("start_us"), w.get("end_us")
                if not all(isinstance(x, int) and not isinstance(x, bool) for x in (s, e)):
                    out.append(f"{ww}: start_us and end_us must be whole microseconds")
                    continue
                if s < 0:
                    out.append(f"{ww} has a negative start_us ({s})")
                if e <= s:
                    out.append(f"{ww} has end_us ({e}) <= start_us ({s})")
                tr = w.get("trace_rate")
                if tr is not None and (not _num(tr) or tr < 0):
                    out.append(f"{ww}.trace_rate must be a number, 0 or more, got {tr!r}")
                for k in ("input_distribution", "output_distribution"):
                    if k in w:
                        out += _dist(f"{ww}.{k}", w[k])
    if len(classes) > 1:
        out.append("mixed slo_class: if any client states one, all must")
    return out


# --------------------------------------------------------------------------- #
# The span
# --------------------------------------------------------------------------- #


def _at(day: str, hhmm: str) -> float:
    m = re.match(r"^(\d{2}):(\d{2})(?::(\d{2}))?$", str(hhmm))
    if not m:
        raise TrafficError(f"{hhmm!r} is not a time of day (HH:MM)")
    return wr.day_start(day) + int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(
        m.group(3) or 0)


def _hhmm(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%H:%M")


def goal_windows(ws: Path, case: Mapping[str, Any], day: str, pool_id: str
                 ) -> Optional[dict[str, Any]]:
    """The windows the finding's goal missed on `day` (the finding's own), or
    None when it names no goal or missed none that day."""
    from ascender import goals
    gid = (case.get("goal") or {}).get("goal_id")
    if not gid:
        return None
    try:
        doc = goals.read(ws, day)
    except (OSError, ValueError):
        return None
    row = next((g for g in (((doc or {}).get("pools") or {}).get(pool_id) or {}).get("goals")
                or [] if isinstance(g, Mapping) and str(g.get("id")) == str(gid)), None)
    slo = (row or {}).get("slo") or {}
    try:
        length = wr.window_seconds(slo.get("window") or "")
    except ValueError:
        return None
    starts = sorted({str(w.get("start")) for t in (slo.get("tiers") or {}).values()
                     if isinstance(t, Mapping) for w in t.get("windows") or []
                     if isinstance(w, Mapping) and w.get("result") == "missed"})
    if not starts:
        return None
    return {"what": f"the windows goal {gid} missed on {day} (the finding's own)",
            "file": f"snapshots/{day}/verdict/goals.json",
            "field": f"pools.{pool_id}.goals[id={gid}].slo.tiers",
            "windows": [[_at(day, s), _at(day, s) + length] for s in starts]}


def onset_hours(ws: Path, case_id: str, day: str) -> Optional[dict[str, Any]]:
    """The hours the floor's onset found off on `day`, or None."""
    from ascender import survey
    p = survey.floor_path(ws, case_id)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    hours = ((((doc or {}).get("onset") or {}).get("data") or {}).get("hours_off") or {}).get(day)
    if not hours:
        return None
    return {"what": f"the hours the floor's onset found off on {day}",
            "file": f"cases/{case_id}/{survey.FLOOR_FILE}", "field": f"onset.data.hours_off.{day}",
            "windows": [[_at(day, h), _at(day, h) + 3600] for h in sorted(set(hours))]}


def span(day: str, problem: Mapping[str, Any]) -> dict[str, Any]:
    """The span: the problem's windows, plus the warm-up hour before, on
    5-minute lines and inside the day."""
    t0 = wr.day_start(day)
    first = min(s for s, _e in problem["windows"])
    last = max(e for _s, e in problem["windows"])
    notes = []
    start = math.floor((first - WARMUP_S - t0) / WINDOW_S) * WINDOW_S + t0
    end = math.ceil((last - t0) / WINDOW_S) * WINDOW_S + t0
    if start < t0:
        notes.append(f"the warm-up is {int((first - t0) // 60)} minutes, not 60: the saved day "
                     "starts at 00:00 UTC")
        start = t0
    if end > t0 + wr.DAY_S:
        end = t0 + wr.DAY_S
    if (first - t0) % WINDOW_S or (last - t0) % WINDOW_S:
        notes.append("the problem's windows are not on 5-minute lines; the span is widened "
                     "to them")
    return {"start": start, "end": end, "problem_start": first, "problem_end": last,
            "notes": notes}


# --------------------------------------------------------------------------- #
# Reading the series
# --------------------------------------------------------------------------- #


def _folder(metric: str) -> str:
    return metric.replace(":", "_")


def _first(series: wr.Series, names: Sequence[str], suffix: str = "") -> Optional[str]:
    for n in names:
        if series.files(_folder(n) + suffix):
            return _folder(n)
    return None


def _table(kind: str, series: wr.Series, folder: str, day: str, wins: list, keep: Any
           ) -> wr.Table:
    fn = wr.counter_table if kind == "counter" else wr.bucket_table
    # A step of up to one window (a few missed scrapes) counts where it
    # starts; a longer one leaves every window it touches not read, never
    # the gap's whole increase in one window.
    return fn(series, folder, day, keep=keep, spans=wins, max_step_s=WINDOW_S)


def _row(t: wr.Table, n: int) -> tuple[Optional[tuple], Optional[str]]:
    """(the one group's readings, why not). The table has no `by`, so one
    group."""
    if not t.known:
        return None, t.why
    row = t.groups.get(())
    if row is None or len(row) != n:
        return None, "none of its series is the pool's"
    if not any(r.known for r in row):
        why = next((r.why for r in row if r.why), None)
        return None, "no window of the span can be read" + (f" ({why})" if why else "")
    return row, None


def server_roles(series: wr.Series, folder: str, view: Any) -> set[str]:
    """The roles of the pool's server series of a metric (goals.server_role)."""
    from ascender import goals
    keep = goals.server_keep(view, None)
    out: set[str] = set()
    for chunk in series.chunks(folder):
        for lab, _pts in chunk:
            if keep(lab):
                out.add(goals.server_role(lab, view.pool.role_label)[0])
    return out


def _server_side(series: wr.Series, folder: str, view: Any
                 ) -> tuple[Optional[Any], Optional[str], Optional[str]]:
    """(the filter for the pool's servers, words for it, why not)."""
    from ascender import goals
    if view.shared_namespace and not view.server_label:
        return None, None, ("the pool shares its namespace and has no server_label, so its "
                            "servers' series can't be told apart")
    roles = server_roles(series, folder, view)
    if {"prefill", "decode"} <= roles:
        return (goals.server_keep(view, "decode"),
                "the pool's decode servers only (it has prefill and decode servers, and each "
                "request is counted on both)", None)
    return goals.server_keep(view, None), "the pool's servers", None


def _epp_side(view: Any) -> tuple[Optional[Any], Optional[str]]:
    from ascender import goals
    if view.epps is None:
        return None, view.epp_why or "the pool's EPPs that day are not known"
    return goals.epp_keep(view), None


def rates(series: wr.Series, view: Any, day: str, wins: list
          ) -> tuple[dict[str, Any], list[Optional[float]], list[str]]:
    """(the source, each window's request count or None, why each is not
    read). The router's counter first, else vLLM's."""
    tried = []
    keep, why = _epp_side(view)
    name = _first(series, ROUTER_REQUESTS)
    if keep is not None and name is not None:
        row, why = _row(_table("counter", series, name, day, wins, keep), len(wins))
        if row is not None:
            return ({"source": "router", "metric": name, "file": f"snapshots/{day}/series/{name}/",
                     "over": f"the pool's EPPs: {', '.join(view.epps or [])}"},
                    [r.value if r.known else None for r in row],
                    [r.why or r.missing or "" for r in row])
    tried.append(f"router ({ROUTER_REQUESTS[0]}): "
                 + (why if keep is None or name is not None
                    else f"no {ROUTER_REQUESTS[0]} saved that day"))
    folder = _folder(VLLM_REQUESTS)
    if not series.files(folder):
        tried.append(f"vLLM ({VLLM_REQUESTS}): none saved that day")
    else:
        keep, words, why = _server_side(series, folder, view)
        if keep is not None:
            row, why = _row(_table("counter", series, folder, day, wins, keep), len(wins))
            if row is not None:
                return ({"source": "vllm", "metric": folder,
                         "file": f"snapshots/{day}/series/{folder}/", "over": words,
                         "router_not_used": tried[0]},
                        [r.value if r.known else None for r in row],
                        [r.why or r.missing or "" for r in row])
        tried.append(f"vLLM ({VLLM_REQUESTS}): {why}")
    raise TrafficError("the saved day has no usable request rate for the pool, so no traffic "
                       "is built: " + "; ".join(tried))


def fill(values: Sequence[Optional[float]]) -> list[tuple[float, Optional[list[int]]]]:
    """Each value, or for a None the mean of the nearest known values before
    and after it, with the windows it came from."""
    known = [i for i, v in enumerate(values) if v is not None]
    out = []
    for i, v in enumerate(values):
        if v is not None:
            out.append((float(v), None))
            continue
        near = [k for k in (max((k for k in known if k < i), default=None),
                            min((k for k in known if k > i), default=None)) if k is not None]
        out.append((sum(values[k] for k in near) / len(near), near))
    return out


def size_tables(series: wr.Series, view: Any, day: str, wins: list, which: str
                ) -> tuple[dict[str, Any], tuple]:
    """(the source, each window's reading) for prompt or output sizes: the
    router's histogram first, else vLLM's."""
    tried = []
    keep, why = _epp_side(view)
    name = _first(series, ROUTER_SIZES[which], "_bucket")
    if keep is not None and name is not None:
        row, why = _row(_table("bucket", series, name + "_bucket", day, wins, keep), len(wins))
        if row is not None and any((wr.requests(r.value) or 0) > 0 for r in row if r.known):
            return ({"source": "router", "metric": name + "_bucket",
                     "file": f"snapshots/{day}/series/{name}_bucket/",
                     "over": f"the pool's EPPs: {', '.join(view.epps or [])}"}, row)
        why = why or "no request in the span"
    tried.append(f"router ({ROUTER_SIZES[which][0]}): "
                 + (why if keep is None or name is not None
                    else f"no {ROUTER_SIZES[which][0]}_bucket saved that day"))
    folder = _folder(VLLM_SIZES[which]) + "_bucket"
    if not series.files(folder):
        tried.append(f"vLLM ({VLLM_SIZES[which]}): none saved that day")
    else:
        keep, words, why = _server_side(series, folder, view)
        if keep is not None:
            row, why = _row(_table("bucket", series, folder, day, wins, keep), len(wins))
            if row is not None and any((wr.requests(r.value) or 0) > 0 for r in row if r.known):
                return ({"source": "vllm", "metric": folder,
                         "file": f"snapshots/{day}/series/{folder}/", "over": words,
                         "router_not_used": tried[0]}, row)
            why = why or "no request in the span"
        tried.append(f"vLLM ({VLLM_SIZES[which]}): {why}")
    raise TrafficError(f"the saved day has no {which} sizes for the pool in the span, and "
                       "sizes are never invented: " + "; ".join(tried))


def empirical(buckets: Optional[Mapping[float, float]]) -> Optional[dict[str, float]]:
    """A histogram's cumulative buckets as BLIS's empirical table: token count
    (as a string) -> probability. Each bucket stands at its middle; the top
    `+Inf` bucket at the highest finite edge. None with no requests."""
    if not buckets:
        return None
    weights: dict[int, float] = defaultdict(float)
    prev_le = prev_c = 0.0
    for le, c in sorted(buckets.items()):
        n = c - prev_c
        if math.isinf(le):
            if n > 0 and prev_le > 0:
                weights[max(1, int(round(prev_le)))] += n
            break
        if n > 0:
            weights[max(1, int(round((prev_le + le) / 2)))] += n
        prev_le, prev_c = le, max(c, prev_c)
    total = sum(weights.values())
    if total <= 0:
        return None
    table = {str(k): round(w / total, 6) for k, w in sorted(weights.items())}
    return {k: p for k, p in table.items() if p > 0} or None


def mean_of(table: Mapping[str, float]) -> float:
    tot = sum(table.values())
    return sum(int(k) * p for k, p in table.items()) / tot if tot else 0.0


def hit_rate(series: wr.Series, view: Any, day: str, start: float, end: float
             ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """({"hits", "queries", "rate", "files"}, why not) over the span and the
    pool's servers."""
    from ascender import goals
    if view.shared_namespace and not view.server_label:
        return None, ("the pool shares its namespace and has no server_label, so its servers' "
                      "series can't be told apart")
    got = {}
    for key, names in (("queries", CACHE_QUERIES), ("hits", CACHE_HITS)):
        name = _first(series, names)
        if name is None:
            return None, f"no {names[0]} saved that day"
        # A ratio over the whole span: a gap's increase still counts.
        t = wr.counter_table(series, name, day, keep=goals.server_keep(view, None),
                             spans=[(start, end)], max_step_s=math.inf)
        row, why = _row(t, 1)
        if row is None:
            return None, f"{name}: {why}"
        got[key] = (row[0].value, f"snapshots/{day}/series/{name}/")
    q, h = got["queries"][0], got["hits"][0]
    if q <= 0:
        return None, "no prefix-cache query in the span"
    return {"hits": h, "queries": q, "rate": min(max(h / q, 0.0), 1.0),
            "files": [got["hits"][1], got["queries"][1]]}, None


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def write(target: Path, doc: Mapping[str, Any], head: str, record: Mapping[str, Any]) -> None:
    """traffic.yaml then traffic.json, each written whole and moved in place."""
    target.mkdir(parents=True, exist_ok=True)
    for name, text in ((TRAFFIC, head + yaml.safe_dump(dict(doc), sort_keys=False)),
                       (RECORD, json.dumps(record, indent=1, default=str) + "\n")):
        tmp = target / (name + ".new")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target / name)


def build(ws: Path, case_id: str, day: str, *, by: str = "ascender sim traffic"
          ) -> dict[str, Any]:
    """Build the finding's traffic for `day`. Returns {"traffic", "record"}.
    Raises TrafficError when it can't be built, with why."""
    from ascender import goals
    from ascender.cases import store
    from ascender.sim import facts as F, twin as T
    from detectors.core import scope
    ws = Path(ws)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(day)):
        raise TrafficError(f"--day {day!r} is not a day (YYYY-MM-DD)")
    try:
        case = store.LocalWorkQueue(ws).get(case_id)
    except (store.CaseError, OSError, ValueError, KeyError) as e:
        raise TrafficError(f"finding {case_id}: {e}") from None
    study = T.study_of(ws, case)
    if study is None or not study.is_dir():
        raise TrafficError(f"{case_id} has no study folder to build the traffic in (its plan "
                           "names none, or it has more than one): open the finding first")
    target = T.twin_dir(study)
    if (target / T.RECORD).is_file():
        try:
            tday = json.loads((target / T.RECORD).read_text(encoding="utf-8")).get("day")
        except (OSError, ValueError):
            tday = None
        if tday != day:
            raise TrafficError(f"{_rel(ws, target)} holds the twin built for {tday}, not {day}; "
                               "the twin and its traffic are of one day. Build the twin for "
                               f"{day} first (`ascender sim twin --case {case_id} --day {day}`), "
                               f"or the traffic for {tday}")
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
        pool = cluster.pool(str(case["pool_id"]))
    except scope.ScopeError as e:
        raise TrafficError(str(e)) from None
    snap = ws / "snapshots" / day
    if not (snap / "series").is_dir():
        raise TrafficError(f"no series are saved for {day} (snapshots/{day}/series/)")
    problem = goal_windows(ws, case, day, pool.id) or onset_hours(ws, case_id, day)
    if problem is None:
        raise TrafficError(
            f"no problem window on {day}: the finding's goal missed no window that day "
            "(or it names no goal), and the floor's onset found no hour off that day. Run "
            f"the floor (`ascender case floor {case_id}`), or pick a day with a flag")
    sp = span(day, problem)
    wins = [(t, t + WINDOW_S) for t in range(int(sp["start"]), int(sp["end"]), WINDOW_S)]
    view = goals.pool_views(ws, day, cluster).get(pool.id)
    if view is None:
        raise TrafficError(f"pool {pool.id} is not in cluster.yaml")
    series = wr.Series(snap)

    rate_src, counts, whys = rates(series, view, day, wins)
    filled = fill(counts)
    sizes = {k: size_tables(series, view, day, wins, k) for k in ("prompt", "output")}
    whole = {}
    for k, (src, row) in sizes.items():
        added, dropped = wr.add_buckets(r.value for r in row if r.known)
        whole[k] = empirical(added)
        if whole[k] is None:
            raise TrafficError(f"the {k} sizes of the span ({src['metric']}) give no table, and "
                               "sizes are never invented")
        if dropped:
            src["edges_note"] = wr.edges_note(dropped)

    t0 = sp["start"]
    rows, windows = [], []
    for i, (s, e) in enumerate(wins):
        value, near = filled[i]
        rate = value / WINDOW_S
        w: dict[str, Any] = {"start_us": int((s - t0) * 1_000_000),
                             "end_us": int((e - t0) * 1_000_000), "trace_rate": _r(rate)}
        row: dict[str, Any] = {"start": _hhmm(s), "end": _hhmm(e),
                               "warm_up": s < sp["problem_start"],
                               "requests": _r(value, 3), "rate_per_s": _r(rate)}
        if near is None:
            row["rate_from"] = "read"
        else:
            row["rate_from"] = "filled"
            row["why"] = (f"not read ({whys[i] or 'no point'}); the mean of the nearest read "
                          f"windows ({', '.join(_hhmm(wins[k][0]) for k in near)})")
        for k, key in (("prompt", "input_distribution"), ("output", "output_distribution")):
            r = sizes[k][1][i]
            table = empirical(r.value) if r.known else None
            if table is not None:
                w[key] = {"type": "empirical", "params": table}
                row[f"{k}_sizes"] = "this window's"
                if r.edges_dropped:
                    row[f"{k}_note"] = wr.edges_note(r.edges_dropped)
            else:
                row[f"{k}_sizes"] = ("the whole span's (" + ("no request in this window"
                                                             if r.known else
                                                             f"not read: {r.why or r.missing}")
                                     + ")")
        windows.append(w)
        rows.append(row)

    client: dict[str, Any] = {
        "id": CLIENT_ID, "rate_fraction": 1.0, "arrival": {"process": "poisson"},
        "input_distribution": {"type": "empirical", "params": whole["prompt"]},
        "output_distribution": {"type": "empirical", "params": whole["output"]}}
    hr, hwhy = hit_rate(series, view, day, sp["start"], sp["end"])
    prefix: dict[str, Any] = {"group": None, "length": None, "rough": ROUGH,
                              "blis": BLIS_PREFIX_NOTE}
    if hr is None:
        prefix["why_none"] = f"the hit rate can't be read: {hwhy}"
    else:
        mean_prompt = mean_of(whole["prompt"])
        length = int(round(hr["rate"] * mean_prompt))
        prefix.update(hit_rate=_r(hr["rate"]), hits=_r(hr["hits"], 3),
                      queries=_r(hr["queries"], 3), files=hr["files"],
                      mean_prompt_tokens=_r(mean_prompt, 3),
                      how="prefix_length = the hit rate (hits / queries over the pool's servers "
                          "and the span) x the span's mean prompt size (from its prompt table)")
        if length >= 1:
            client["prefix_group"], client["prefix_length"] = PREFIX_GROUP, length
            prefix.update(group=PREFIX_GROUP, length=length)
        else:
            prefix["why_none"] = "the hit rate times the mean prompt size is under one token"
    client["lifecycle"] = {"windows": windows}
    doc = {"version": "2", "aggregate_rate": 0.0, "clients": [client]}
    bad = problems(doc)
    if bad:  # a fault here, never the data's: say it rather than write a file BLIS refuses
        raise TrafficError("the traffic file would not load in BLIS: " + "; ".join(bad))

    pin = F.pin()
    record = {
        "schema": SCHEMA, "case_id": case_id, "pool_id": pool.id, "namespace": pool.namespace,
        "day": day, "built_at": ledger.now_text(), "built_by": by, "file": TRAFFIC,
        "format": {"blis": FORMAT_REF, "spec": "inference-sim sim/workload/spec.go",
                   "run_with": f"blis run --workload-spec {TRAFFIC}"},
        "blis_pin": {"ref": pin.get("ref"), "commit": pin.get("commit")},
        "span": {"start": _hhmm(sp["start"]), "end": _hhmm(sp["end"]),
                 "problem_start": _hhmm(sp["problem_start"]),
                 "problem_end": _hhmm(sp["problem_end"]),
                 "warm_up_minutes": int((sp["problem_start"] - sp["start"]) // 60),
                 "window_seconds": WINDOW_S, "windows": len(wins),
                 "from": {k: problem[k] for k in ("what", "file", "field")},
                 "problem_windows": [[_hhmm(s), _hhmm(e)] for s, e in problem["windows"]],
                 "notes": sp["notes"]},
        "rate": dict(rate_src, how=(
            "each window's increase of the counter, summed over the series kept; a step down "
            "is a restart (its new value is the increase); a step of up to 5 minutes counts "
            "in the window it starts in, a longer one leaves every window it touches not "
            "read"),
            filled=sum(r["rate_from"] == "filled" for r in rows)),
        "sizes": {k: dict(src, how=(
            "each window's bucket increases, summed over the series kept, as an empirical "
            "table: each bucket stands at its middle, the +Inf bucket at the highest finite "
            "edge; a window with no size data takes the whole span's table"),
            own_windows=sum(r[f"{k}_sizes"] == "this window's" for r in rows))
            for k, (src, _row) in sizes.items()},
        "requests": _r(sum(v for v, _n in filled), 3),
        "prefix": prefix,
        "windows": rows}
    if pin.get("ref") != FORMAT_REF:
        record["warning"] = (f"the lock pins BLIS {pin.get('ref')}, and this file follows "
                             f"{FORMAT_REF}'s workload spec: check the format before a run")
    head = (f"# The traffic of {pool.id} on {day}, {record['span']['start']} to "
            f"{record['span']['end']} UTC, built by `ascender sim traffic` from the saved "
            f"series.\n# Run with `blis run --workload-spec {TRAFFIC}`. traffic.json says "
            "where each number came from.\n")
    write(target, doc, head, record)
    return {"case_id": case_id, "day": day, "traffic": str(target / TRAFFIC), "record": record}


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).relative_to(Path(ws)).as_posix()
    except ValueError:
        return str(p)
