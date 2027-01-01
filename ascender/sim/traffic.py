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
                was read from (or how it was spread), which size table
                each window uses, and the shared prefix with how rough
                it is.

**The format** is BLIS's workload spec at the pinned release, v0.26.0
(inference-sim sim/workload/spec.go, distribution.go, generator.go).
`problems()` holds a generated file to its rules: version "2", one client
with `rate_fraction`, a poisson `arrival`, client-level size spreads, and
`lifecycle.windows`, each with `start_us`, `end_us` and its own
`trace_rate`. `aggregate_rate: 0` is BLIS's absolute rate mode: each
window's `trace_rate` is its rate in requests per second, used as it is.
BLIS makes ceil(trace_rate x window seconds) requests in a window
(generator.go generateRequestsForWindow), so each `trace_rate` is written
just under count / 300, never over: the window gets exactly its count.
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
a finding whose simulator round is a capacity question (load xk, one
server fewer or more: the setting the simulator exit named) takes the
day's busiest window (see "The day's busiest window" below; #487): it
checks every goal of the pool, so it needs no missed window. Any other
finding stops and says so. Each problem window gets its own warm-up hour: the
span is one part per problem window, and parts that overlap or touch are
one part. The hours between parts are not replayed (a busy day takes BLIS
many minutes); BLIS's lifecycle windows need not be continuous, so the
file keeps each part at its own time, with no traffic between parts.

**Rate per window:** the increase of the router's request counter
(`llm_d_epp_request_total`, or the older `inference_objective_request_total`)
over the pool's EPPs that day (goals.pool_views). When the router has none
for the pool, vLLM's `request_success_total` summed over the pool's
servers. Each name is tried in turn, and a name counts only when it holds
the pool's own series: another pool's series under the newer name never
hide this pool's under the older one (the same for sizes and the cache). A pool with prefill and decode servers counts each request on
both, so then only its decode servers count: the series must show which
those are (their role label, or "prefill" / "decode" in the pod names).
Whether the pool has prefill servers comes from those series and from the
saved config the twin is built from (twin.config_day, pods.json); when the
config says it has and the series can't be split, or neither can tell, it
stops. How the counters are read (ascender/windows.py): a counter that goes
down restarted, so its new value is the increase; a step of up to 5
minutes (a few missed scrapes) counts in the window it starts in; a longer
one leaves every window it touches not read. A stretch of windows not read
of up to 15 minutes takes the counter's real increase across it, spread
evenly over its windows (traffic.json marks them "spread", with why). A
longer stretch is not filled: that counter is not used (the next one is
tried), since what happened in it can't be told. A window with no requests
has rate 0. When neither counter gives every window of the span, it stops:
no traffic is guessed.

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

**Shared prefix** (the opening tokens many prompts have in common, which
vLLM's prefix cache keeps and reuses): one `prefix_group` whose
`prefix_length` is the
measured prefix-cache hit rate (`prefix_cache_hits_total` /
`prefix_cache_queries_total` over the pool's servers and the span) times
the span's mean prompt size. This is rough, and traffic.json says so.
At v0.26.0, BLIS adds a group's shared prefix only to requests of clients
without per-window settings (generator.go generateRequestsForWindow does
not add it), so for this file it has no effect yet; the prompt sizes are
therefore not shortened by it. traffic.json says this too.

**A smaller replay** (#252, item 9). A busy day can have so many problem
windows that BLIS runs out of memory (blisrun's memory check says so
before it starts). Two options make the traffic smaller; both pick whole
problem windows, each still with its warm-up hour:

  --busiest N         only the N problem windows with the most requests
  --max-requests M    the busiest problem windows, one by one, as long as
                      the traffic (warm-up windows too) stays at M requests
                      or fewer; a window that would go over is skipped and
                      the next smaller one is tried. When even the busiest
                      one is over M, it stops and says so.

With both, --busiest picks first. A window is ranked by the requests in
its 5-minute windows (the same counts the file gets); a tie goes to the
earlier one. traffic.json `trimmed` says what was asked, which problem
windows were kept and which left out, and the requests before and after.
A problem window left out that falls inside a kept one's warm-up hour is
replayed as warm-up, not scored: the replay starts there with an empty
simulator, so it has no warm-up of its own. One left out that falls after
a kept window in the same part is still scored, as that part is warm by
then.

**With the twin:** both commands write the same `twin/` folder. This
command refuses when the folder holds a twin built for another day (build
both for one day). `ascender sim twin` keeps traffic built for the same day
when it rebuilds the twin, and drops traffic built for another day (its
twin.json notes say which).

**The day's busiest window** (day_peak; #209, phase 7). One server fewer
or more runs on the day's busiest 5-minute window, which need not be among
the problem's. day_peak reads the request count of every window of the
saved day (the same counters and rules as above), picks the window with the
most requests, and builds that window with its warm-up hour as above. It
writes nothing: the `blis` run's preparation keeps the text. When the whole
day can't be read, it says why. `ascender sim traffic` builds the same
window for a capacity question with no problem window of its own (above),
and traffic.json then says `day_peak: true`.

**The goals the pool missed that day** (missed_that_day; #406, phase 4:
#492). The service goals of the pool that the day's goal check
(`verdict/goals.json`) found missed. A waste limit (a headroom goal) is not
a service goal. A run's answer lists them, so that "a server can go" is
never read without them (skills/investigation/references/leads.md).

Reads saved data only (the day's series, goals.json, floor.json and the
saved pods.json). Runs nothing. Needs no go.
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger
from ascender import windows as wr
from ascender.sim.metrics import VLLM_SIZES
from detectors.core import files

SCHEMA = "pool-traffic/1"
TRAFFIC, RECORD = "traffic.yaml", "traffic.json"
FILES = (TRAFFIC, RECORD)
#: One window of the traffic file, in seconds.
WINDOW_S = 300
#: The warm-up before each problem window, in seconds.
WARMUP_S = 3600
#: The longest stretch of windows not read that takes the counter's increase
#: across it, spread evenly. A longer one is not filled.
MAX_SPREAD_S = 900
#: The BLIS release whose workload spec this file follows.
FORMAT_REF = "v0.26.0"
CLIENT_ID = "replay"
PREFIX_GROUP = "shared-prefix"

ROUTER_REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
VLLM_REQUESTS = "vllm:request_success_total"
ROUTER_SIZES = {"prompt": ("llm_d_epp_request_input_tokens", "inference_objective_input_tokens"),
                "output": ("llm_d_epp_request_output_tokens",
                           "inference_objective_output_tokens")}
CACHE_QUERIES = ("vllm:prefix_cache_queries_total", "vllm:gpu_prefix_cache_queries_total")
CACHE_HITS = ("vllm:prefix_cache_hits_total", "vllm:gpu_prefix_cache_hits_total")

#: VLLM_SIZES, and the raw series this reads that no other check asks for
#: (metrics.RAW_INPUTS), live in ascender/sim/metrics.py, so the recorder
#: can list them without importing this module.

ROUGH = ("rough: one shared prefix for every request, sized from the pool's whole hit rate "
         "over the span; real prompts share many prefixes of many lengths")
BLIS_PREFIX_NOTE = (f"BLIS {FORMAT_REF} adds a prefix group's tokens only to requests of "
                    "clients without per-window settings (inference-sim sim/workload/"
                    "generator.go, generateRequestsForWindow does not add them), so for this "
                    "file the shared prefix has no effect yet; the prompt sizes are not "
                    "shortened by it")


class TrafficError(Exception):
    """The traffic can't be built; the message says why."""


class Unfit(TrafficError):
    """The saved day can't give the traffic BLIS needs (no usable request
    rate or sizes for the pool), and trying again will not change that: the
    day's series are saved once. The reason is the round's answer
    (cases/exits.twin_failed), never a stuck step. build() records it in
    the study (twin.UNFIT)."""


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


def missed_that_day(ws: Path, day: str, pool_id: str) -> dict[str, Any]:
    """The pool's service goals missed on `day` (module doc): {"day",
    "file", "goals": [{id, what}]}, with "why" and no "goals" when the
    day's goal check can't be read or has no result for the pool."""
    from ascender import goals
    out: dict[str, Any] = {"day": day, "file": f"snapshots/{day}/verdict/goals.json"}
    try:
        doc = goals.read(ws, day)
    except (OSError, ValueError) as exc:
        return dict(out, why=f"the day's goal check can't be read: {exc}")
    pool = ((doc or {}).get("pools") or {}).get(pool_id) if isinstance(doc, Mapping) else None
    if not isinstance(pool, Mapping):
        return dict(out, why=("the day has no goal check" if doc is None
                              else f"the day's goal check has no result for pool {pool_id}"))
    out["goals"] = [{"id": g.get("id"), "what": g.get("what")}
                    for g in pool.get("goals") or []
                    if isinstance(g, Mapping) and g.get("result") == "missed"
                    and g.get("measure") != "headroom"]
    return out


def missed_words(missed: Optional[Mapping[str, Any]]) -> Optional[str]:
    """One line for a run's answer: the service goals the pool missed that
    day, none, or why that is not known. None for a run prepared before
    runs carried it."""
    if not missed:
        return None
    day = missed.get("day")
    if "goals" not in missed:
        return (f"whether the pool missed a service goal on {day} is not known: "
                f"{missed.get('why')}")
    if not missed["goals"]:
        return f"the pool missed no service goal on {day} ({missed.get('file')})"
    return (f"the pool missed {len(missed['goals'])} service goal(s) on {day} "
            f"({missed.get('file')}): "
            + "; ".join(f"goal {g.get('id')}" + (f" ({g['what']})" if g.get("what") else "")
                        for g in missed["goals"]))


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
    """The span: one part per problem window, each with the warm-up hour
    before it, on 5-minute lines and inside the day. Parts that overlap or
    touch are one part; the hours between parts are left out."""
    t0 = wr.day_start(day)
    notes: list[str] = []
    parts: list[dict[str, float]] = []
    for s, e in sorted(problem["windows"]):
        start = max(t0, math.floor((s - WARMUP_S - t0) / WINDOW_S) * WINDOW_S + t0)
        end = min(t0 + wr.DAY_S, math.ceil((e - t0) / WINDOW_S) * WINDOW_S + t0)
        if parts and start <= parts[-1]["end"]:
            parts[-1]["end"] = max(parts[-1]["end"], end)
            parts[-1]["problem_end"] = max(parts[-1]["problem_end"], e)
        else:
            parts.append({"start": start, "end": end, "problem_start": s, "problem_end": e})
    first = parts[0]["problem_start"]
    if first - WARMUP_S < t0:
        notes.append(f"the warm-up is {int((first - t0) // 60)} minutes, not 60: the saved day "
                     "starts at 00:00 UTC")
    if any((s - t0) % WINDOW_S or (e - t0) % WINDOW_S for s, e in problem["windows"]):
        notes.append("the problem's windows are not on 5-minute lines; the span is widened "
                     "to them")
    if len(parts) > 1:
        notes.append(f"the span is {len(parts)} parts, each with its own warm-up; the hours "
                     "between them are not replayed and have no traffic in the file")
    return {"start": parts[0]["start"], "end": parts[-1]["end"], "problem_start": first,
            "problem_end": max(p["problem_end"] for p in parts), "parts": parts,
            "notes": notes}


def _windows_of(sp: Mapping[str, Any]) -> list[tuple[float, float]]:
    return [(t, t + WINDOW_S) for p in sp["parts"]
            for t in range(int(p["start"]), int(p["end"]), WINDOW_S)]


# --------------------------------------------------------------------------- #
# Reading the series
# --------------------------------------------------------------------------- #


def _folder(metric: str) -> str:
    return metric.replace(":", "_")


def _has(series: wr.Series, folder: str, keep: Any) -> bool:
    """Whether a saved series of the metric is one `keep` takes (the pool's)."""
    for chunk in series.chunks(folder):
        if any(keep(lab) for lab, _pts in chunk):
            return True
    return False


def _first(series: wr.Series, names: Sequence[str], keep: Any, suffix: str = ""
           ) -> Optional[str]:
    """The first of `names` (as its folder) with a saved series of the pool.
    A name whose series are all another pool's does not count, so the next
    name is tried."""
    for n in names:
        if series.files(_folder(n) + suffix) and _has(series, _folder(n) + suffix, keep):
            return _folder(n)
    return None


def _none_of(series: wr.Series, names: Sequence[str], suffix: str = "") -> str:
    """Why none of `names` gave the pool's series."""
    saved = [_folder(n) + suffix for n in names if series.files(_folder(n) + suffix)]
    if not saved:
        return f"no {_folder(names[0]) + suffix} saved that day"
    return f"none of the saved {' or '.join(saved)} series is the pool's"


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


#: (the roles of the pool's running server pods, the file), or (None, why not)
Config = tuple[Optional[set[str]], str]


def config_roles(ws: Path, cluster: Any, pool: Any, day: str) -> Config:
    """The roles of the pool's running server pods ("prefill", "decode", or
    "colocated" for neither) in the saved config that stands for `day`, the
    one the twin is built from (twin.config_day); or (None, why not)."""
    from ascender.collect import infer
    from ascender.sim import twin as T
    try:
        cday = T.config_day(ws, pool.namespace, day)
    except T.TwinError as e:
        return None, str(e)
    rel = f"snapshots/{cday}/cluster-config/{pool.namespace}/pods.json"
    try:
        pods = json.loads((Path(ws) / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"{rel} can't be read: {e}"
    members = next((m["value"] for m in infer.membership(pods, cluster, pool.namespace)
                    if m["pool"] == pool.id), [])
    by_name = {str((p.get("metadata") or {}).get("name")): p for p in infer.items(pods)}
    epp_names = [e.name for e in cluster.epps]
    roles = set()
    for name in members:
        pod = by_name.get(name) or {}
        if (pod.get("status") or {}).get("phase") not in (None, "Running"):
            continue
        comp = infer.component_of(pod, pool, epp_names)
        if comp != "epp":
            roles.add(comp if comp in ("prefill", "decode") else "colocated")
    if not roles:
        return None, f"{rel} has no running server pod of pool {pool.id}"
    return roles, rel


def _server_side(series: wr.Series, folder: str, view: Any, config: Config
                 ) -> tuple[Optional[Any], Optional[str], Optional[str]]:
    """(the filter for the pool's servers, words for it, why not). A pool
    with prefill and decode servers counts each request on both, so only its
    decode servers count, and its series must show which those are."""
    from ascender import goals
    if view.shared_namespace and not view.server_label:
        return None, None, ("the pool shares its namespace and has no server_label, so its "
                            "servers' series can't be told apart")
    roles = server_roles(series, folder, view)
    if {"prefill", "decode"} <= roles:
        return (goals.server_keep(view, "decode"),
                "the pool's decode servers only (it has prefill and decode servers, and each "
                "request is counted on both)", None)
    pods, where = config
    unsplit = (f"its {folder} series do not show which are the decode servers (not every "
               f"one has the {view.pool.role_label} label, or prefill or decode in its pod "
               "name), so each request would be counted twice, once on each side")
    if "prefill" in roles:
        return None, None, f"some of the pool's servers are prefill servers, and {unsplit}"
    if pods is not None and "prefill" in pods:
        return None, None, f"{where} shows prefill and decode servers, and {unsplit}"
    if pods is not None:
        return (goals.server_keep(view, None),
                f"the pool's servers ({where} has no prefill server)", None)
    if "unknown" in roles:
        return None, None, ("whether the pool has prefill servers can't be told: no saved "
                            f"config says ({where}), and its {folder} series show no role, so "
                            "each request may be counted once or twice")
    return (goals.server_keep(view, None),
            "the pool's servers (their series show no prefill server)", None)


def _epp_side(view: Any) -> tuple[Optional[Any], Optional[str]]:
    from ascender import goals
    if view.epps is None:
        return None, view.epp_why or "the pool's EPPs that day are not known"
    return goals.epp_keep(view), None


#: One window's request count, and for a window not read how it was got
#: ({"stretch", "total", "windows", "why"}), or None when read.
Count = tuple[int, Optional[dict[str, Any]]]


def _guarded(day: str, wins: list) -> list[tuple[float, float]]:
    """The windows to read: the span's, plus MAX_SPREAD_S of windows before
    and after each (inside the day), so a stretch not read at a part's edge
    is seen whole: one that reaches past them is too long anyway."""
    t0, g = wr.day_start(day), MAX_SPREAD_S // WINDOW_S
    ks: set[int] = set()
    for s, _e in wins:
        k = int((s - t0) // WINDOW_S)
        ks.update(range(max(0, k - g), min(wr.DAY_S // WINDOW_S, k + g + 1)))
    return [(t0 + k * WINDOW_S, t0 + (k + 1) * WINDOW_S) for k in sorted(ks)]


def spread(total: int, n: int) -> list[int]:
    """`total` requests over `n` windows, as even as whole numbers go (the
    first windows take one more), adding up to `total`."""
    base, extra = divmod(max(int(total), 0), n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def counts(series: wr.Series, folder: str, day: str, wins: list, keep: Any
           ) -> tuple[Optional[list[Count]], Optional[str]]:
    """(each window's request count, why not). A stretch of windows not read
    of up to MAX_SPREAD_S takes the counter's increase across it (read with
    no limit on the step), spread evenly; a longer one, or one whose increase
    can't be read, is why not."""
    ext = _guarded(day, wins)
    row, why = _row(_table("counter", series, folder, day, ext, keep), len(ext))
    if row is None:
        return None, why
    got: dict[float, Count] = {}
    i = 0
    while i < len(ext):
        if row[i].known:
            got[ext[i][0]] = (int(round(row[i].value)), None)
            i += 1
            continue
        j = i
        while j + 1 < len(ext) and not row[j + 1].known and ext[j + 1][0] == ext[j][1]:
            j += 1
        a, b = ext[i][0], ext[j][1]
        what = next((r.why or r.missing for r in row[i:j + 1] if r.why or r.missing), "")
        stretch = f"{_hhmm(a)} to {_hhmm(b)} UTC"
        if any(a <= s < b for s, _e in wins):
            if b - a > MAX_SPREAD_S:
                return None, (f"no window from {stretch} can be read ({what}); a stretch over "
                              f"{MAX_SPREAD_S // 60} minutes is not filled: what happened in "
                              "it can't be told")
            r2, why2 = _row(wr.counter_table(series, folder, day, keep=keep, spans=[(a, b)],
                                             max_step_s=math.inf), 1)
            if r2 is None or not r2[0].known:
                return None, (f"no window from {stretch} can be read ({what}), and the "
                              "counter's increase across it can't be read either ("
                              + str(why2 or (r2[0].why or r2[0].missing if r2 else "")) + ")")
            total = int(round(r2[0].value))
            for k, n in zip(range(i, j + 1), spread(total, j - i + 1)):
                got[ext[k][0]] = (n, {"stretch": stretch, "total": total,
                                      "windows": j - i + 1, "why": what})
        i = j + 1
    return [got[s] for s, _e in wins], None


def rates(series: wr.Series, view: Any, day: str, wins: list, config: Config
          ) -> tuple[dict[str, Any], list[Count]]:
    """(the source, each window's request count). The router's counter
    first, else vLLM's; each must give every window of the span."""
    tried = []
    keep, why = _epp_side(view)
    name = _first(series, ROUTER_REQUESTS, keep) if keep is not None else None
    if name is not None:
        got, why = counts(series, name, day, wins, keep)
        if got is not None:
            return ({"source": "router", "metric": name, "file": f"snapshots/{day}/series/{name}/",
                     "over": f"the pool's EPPs: {', '.join(view.epps or [])}"}, got)
    tried.append(f"router ({ROUTER_REQUESTS[0]}): "
                 + (why if keep is None or name is not None
                    else _none_of(series, ROUTER_REQUESTS)))
    folder = _folder(VLLM_REQUESTS)
    if not series.files(folder):
        tried.append(f"vLLM ({VLLM_REQUESTS}): none saved that day")
    else:
        keep, words, why = _server_side(series, folder, view, config)
        if keep is not None:
            got, why = counts(series, folder, day, wins, keep)
            if got is not None:
                return ({"source": "vllm", "metric": folder,
                         "file": f"snapshots/{day}/series/{folder}/", "over": words,
                         "router_not_used": tried[0]}, got)
        tried.append(f"vLLM ({VLLM_REQUESTS}): {why}")
    raise Unfit("the saved day has no usable request rate for the pool, so no traffic "
                       "is built: " + "; ".join(tried))


def trace_rate(n: int) -> float:
    """The `trace_rate` for `n` requests in one window. BLIS v0.26.0 makes
    ceil(trace_rate x window seconds) requests (generator.go
    generateRequestsForWindow), so a rate rounded up even a little makes
    one request too many: it is written at 6 decimals, just under n / 300
    when needed, so the window gets exactly n."""
    if n <= 0:
        return 0.0
    r = round(n / WINDOW_S, 6)
    while math.ceil(r * WINDOW_S) > n:
        r = round(r - 1e-6, 6)
    return r


def size_tables(series: wr.Series, view: Any, day: str, wins: list, which: str,
                config: Config) -> tuple[dict[str, Any], tuple]:
    """(the source, each window's reading) for prompt or output sizes: the
    router's histogram first, else vLLM's."""
    tried = []
    keep, why = _epp_side(view)
    name = _first(series, ROUTER_SIZES[which], keep, "_bucket") if keep is not None else None
    if name is not None:
        row, why = _row(_table("bucket", series, name + "_bucket", day, wins, keep), len(wins))
        if row is not None and any((wr.requests(r.value) or 0) > 0 for r in row if r.known):
            return ({"source": "router", "metric": name + "_bucket",
                     "file": f"snapshots/{day}/series/{name}_bucket/",
                     "over": f"the pool's EPPs: {', '.join(view.epps or [])}"}, row)
        why = why or "no request in the span"
    tried.append(f"router ({ROUTER_SIZES[which][0]}): "
                 + (why if keep is None or name is not None
                    else _none_of(series, ROUTER_SIZES[which], "_bucket")))
    folder = _folder(VLLM_SIZES[which]) + "_bucket"
    if not series.files(folder):
        tried.append(f"vLLM ({VLLM_SIZES[which]}): none saved that day")
    else:
        keep, words, why = _server_side(series, folder, view, config)
        if keep is not None:
            row, why = _row(_table("bucket", series, folder, day, wins, keep), len(wins))
            if row is not None and any((wr.requests(r.value) or 0) > 0 for r in row if r.known):
                return ({"source": "vllm", "metric": folder,
                         "file": f"snapshots/{day}/series/{folder}/", "over": words,
                         "router_not_used": tried[0]}, row)
            why = why or "no request in the span"
        tried.append(f"vLLM ({VLLM_SIZES[which]}): {why}")
    raise Unfit(f"the saved day has no {which} sizes for the pool in the span, and "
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


def hit_rate(series: wr.Series, view: Any, day: str, parts: Sequence[tuple[float, float]]
             ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """({"hits", "queries", "rate", "files"}, why not) over the span's parts
    and the pool's servers."""
    from ascender import goals
    if view.shared_namespace and not view.server_label:
        return None, ("the pool shares its namespace and has no server_label, so its servers' "
                      "series can't be told apart")
    got = {}
    keep = goals.server_keep(view, None)
    for key, names in (("queries", CACHE_QUERIES), ("hits", CACHE_HITS)):
        name = _first(series, names, keep)
        if name is None:
            return None, _none_of(series, names)
        # A ratio over each whole part: a gap's increase still counts.
        t = wr.counter_table(series, name, day, keep=keep,
                             spans=list(parts), max_step_s=math.inf)
        row, why = _row(t, len(parts))
        if row is None:
            return None, f"{name}: {why}"
        off = next((r for r in row if not r.known), None)
        if off is not None:
            return None, f"{name}: {off.why or off.missing}"
        got[key] = (sum(r.value for r in row), f"snapshots/{day}/series/{name}/")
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
        files.atomic_write_text(target / name, text)


def build(ws: Path, case_id: str, day: str, *, by: str = "ascender sim traffic",
          busiest: Optional[int] = None, max_requests: Optional[int] = None
          ) -> dict[str, Any]:
    """_build, and the study's record of traffic the saved day can't give
    (twin.UNFIT): written when Unfit is raised, dropped once traffic is
    built. `busiest` and `max_requests` make it smaller (see the module
    doc, "A smaller replay")."""
    from ascender.sim import twin as T
    for name, v in (("--busiest", busiest), ("--max-requests", max_requests)):
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
            raise TrafficError(f"{name} must be a whole number, 1 or more, got {v!r}")
    try:
        out = _build(ws, case_id, day, by=by, busiest=busiest, max_requests=max_requests)
    except Unfit as e:
        T.note_unfit(ws, case_id, "traffic", day, str(e), by=by)
        raise
    T.clear_unfit(Path(out["traffic"]).parent.parent, "traffic")
    return out


def _build(ws: Path, case_id: str, day: str, *, by: str = "ascender sim traffic",
           busiest: Optional[int] = None, max_requests: Optional[int] = None
           ) -> dict[str, Any]:
    """Build the finding's traffic for `day`. Returns {"traffic", "record"}.
    Raises TrafficError when it can't be built, with why (Unfit when the
    saved day can't give it)."""
    from ascender.sim import twin as T
    ws = Path(ws)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(day)):
        raise TrafficError(f"--day {day!r} is not a day (YYYY-MM-DD)")
    case = _case(ws, case_id)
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
    src = _sources(ws, case, day)
    problem = goal_windows(ws, case, day, src["pool"].id) or onset_hours(ws, case_id, day)
    peak = None
    if problem is None and capacity_question(case):
        # A capacity question checks every goal of the pool, so it needs no
        # missed window: it runs on the day's busiest one (#487).
        problem, peak = _peak_problem(src, day)
    if problem is None:
        why = (f"no problem window on {day}: the finding's goal missed no window that day "
               "(or it names no goal), and the floor's onset found no hour off that day")
        if _problem_settled(ws, case, case_id, day, src["pool"].id):
            # The day's verdict and the floor are written once: building
            # again finds no window again. The round's answer, not a stuck step.
            raise Unfit(f"{why}, so there is no problem traffic to replay")
        raise TrafficError(f"{why}. Run the floor (`ascender case floor {case_id}`), or pick "
                           "a day with a flag")
    doc, record, head = _compose(case_id, day, problem, src, by=by,
                                 trim={"busiest": busiest, "max_requests": max_requests})
    if peak is not None:
        record["day_peak"] = True
        head += PEAK_HEAD
    write(target, doc, head, record)
    return {"case_id": case_id, "day": day, "traffic": str(target / TRAFFIC), "record": record}


def capacity_question(case: Mapping[str, Any]) -> Optional[str]:
    """The capacity question (load xk, one server fewer or more) the
    finding's simulator round is for: the setting the simulator exit named
    (the finding's `escalation`), or None."""
    from ascender.sim import fields as FD
    esc = case.get("escalation")
    if not isinstance(esc, Mapping) or esc.get("to") != "simulator" or not esc.get("setting"):
        return None
    setting = str(esc["setting"])
    return setting if FD.capacity(FD._split(setting)[0]) is not None else None


def _problem_settled(ws: Path, case: Mapping[str, Any], case_id: str, day: str,
                     pool_id: str) -> bool:
    """Whether "no problem window on `day`" is settled: the floor was run
    (its file reads), and the finding names no goal or the day's goal
    verdict reads (so "missed none" is what it says, not a missing file).
    Then building the traffic again finds no window again."""
    from ascender import goals, survey
    try:
        floor = json.loads(survey.floor_path(ws, case_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(floor, Mapping):
        return False
    if not (case.get("goal") or {}).get("goal_id"):
        return True
    try:
        doc = goals.read(ws, day)
    except (OSError, ValueError):
        return False
    return isinstance(doc, Mapping) and pool_id in (doc.get("pools") or {})


def _case(ws: Path, case_id: str) -> dict[str, Any]:
    from ascender.cases import store
    try:
        return store.LocalWorkQueue(ws).get(case_id)
    except (store.CaseError, OSError, ValueError, KeyError) as e:
        raise TrafficError(f"finding {case_id}: {e}") from None


def _sources(ws: Path, case: Mapping[str, Any], day: str) -> dict[str, Any]:
    """What the traffic is read from: the pool (cluster.yaml), its view (the
    EPPs and servers that day), the day's saved series and the pool's
    roles."""
    from ascender import goals
    from detectors.core import scope
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
        pool = cluster.pool(str(case["pool_id"]))
    except scope.ScopeError as e:
        raise TrafficError(str(e)) from None
    snap = ws / "snapshots" / day
    if not (snap / "series").is_dir():
        raise TrafficError(f"no series are saved for {day} (snapshots/{day}/series/)")
    view = goals.pool_views(ws, day, cluster).get(pool.id)
    if view is None:
        raise TrafficError(f"pool {pool.id} is not in cluster.yaml")
    return {"pool": pool, "view": view, "series": wr.Series(snap),
            "config": config_roles(ws, cluster, pool, day)}


def trim_windows(day: str, problem: Mapping[str, Any], wins: Sequence[tuple[float, float]],
         got: Sequence[Count], *, busiest: Optional[int] = None,
         max_requests: Optional[int] = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the problem with only the windows kept, traffic.json's `trimmed`),
    for --busiest and --max-requests (the module doc, "A smaller replay").
    `wins` and `got` are the whole span's windows and their counts."""
    count = {s: n for (s, _e), (n, _how) in zip(wins, got)}
    pw = [tuple(w) for w in sorted(problem["windows"])]

    def requests(keep: Sequence[int]) -> int:
        sp = span(day, dict(problem, windows=[pw[k] for k in keep]))
        return sum(count[s] for s, _e in _windows_of(sp))

    own = [sum(n for s, n in count.items() if s < e and a < s + WINDOW_S) for a, e in pw]
    order = sorted(range(len(pw)), key=lambda j: (-own[j], j))
    if busiest is not None:
        order = order[:busiest]
    keep: list[int] = []
    over: list[int] = []
    for j in order:
        if max_requests is None or requests(sorted(keep + [j])) <= max_requests:
            keep.append(j)
        else:
            over.append(j)
    if not keep:
        top = order[0]
        raise TrafficError(
            f"the busiest problem window ({_hhmm(pw[top][0])} UTC), with its warm-up hour, has "
            f"{requests([top])} requests, over --max-requests {max_requests}: raise the cap, "
            "or leave it off")
    keep.sort()
    left = [j for j in range(len(pw)) if j not in keep]
    rec = {"busiest": busiest, "max_requests": max_requests,
           "problem_windows": len(pw), "kept": len(keep),
           "requests_before": sum(n for n, _how in got), "requests_after": requests(keep),
           "kept_windows": [[_hhmm(pw[j][0]), _hhmm(pw[j][1]), own[j]] for j in keep],
           "left_out": [[_hhmm(pw[j][0]), _hhmm(pw[j][1]), own[j],
                         "over --max-requests" if j in over else "not among the busiest"]
                        for j in left],
           "how": ("problem windows ranked by their requests (a tie goes to the earlier "
                   "one); --busiest keeps the top N; --max-requests then adds them busiest "
                   "first while the whole traffic, warm-up windows too, stays at the cap or "
                   "under, and skips one that would go over. Each row is [start, end, "
                   "requests]")}
    return dict(problem, windows=[list(pw[j]) for j in keep]), rec


def _compose(case_id: str, day: str, problem: Mapping[str, Any], src: Mapping[str, Any], *,
             by: str, trim: Optional[Mapping[str, Any]] = None
             ) -> tuple[dict[str, Any], dict[str, Any], str]:
    """The traffic of the problem's windows, each with its warm-up hour:
    (the workload spec, traffic.json's record, the file's head). `trim`
    ({"busiest", "max_requests"}) keeps only some problem windows (see
    trim_windows()); a window left out before the first kept one of its part
    is warm-up, one after it is still a problem window."""
    from ascender.sim import facts as F
    pool, view, series, config = src["pool"], src["view"], src["series"], src["config"]
    sp = span(day, problem)
    wins = _windows_of(sp)
    rate_src, got = rates(series, view, day, wins, config)
    trimmed = None
    if trim and any(v is not None for v in trim.values()):
        kept, trimmed = trim_windows(day, problem, wins, got, busiest=trim.get("busiest"),
                                 max_requests=trim.get("max_requests"))
        by_start = {s: g for (s, _e), g in zip(wins, got)}
        sp = span(day, kept)
        sp["notes"].append(
            f"made smaller: {trimmed['kept']} of the {trimmed['problem_windows']} problem "
            f"windows kept ({trimmed['requests_before']} requests before, "
            f"{trimmed['requests_after']} after; `trimmed` says which and why)")
        wins = _windows_of(sp)
        got = [by_start[s] for s, _e in wins]
    sizes = {k: size_tables(series, view, day, wins, k, config) for k in ("prompt", "output")}
    whole = {}
    for k, (src, row) in sizes.items():
        added, dropped = wr.add_buckets(r.value for r in row if r.known)
        whole[k] = empirical(added)
        if whole[k] is None:
            raise Unfit(f"the {k} sizes of the span ({src['metric']}) give no table, and "
                               "sizes are never invented")
        if dropped:
            src["edges_note"] = wr.edges_note(dropped)

    t0 = sp["start"]
    rows, windows = [], []
    for i, (s, e) in enumerate(wins):
        n, how = got[i]
        rate = trace_rate(n)
        w: dict[str, Any] = {"start_us": int((s - t0) * 1_000_000),
                             "end_us": int((e - t0) * 1_000_000), "trace_rate": rate}
        # Before its part's first problem window, a window is the part's
        # warm-up, even when a problem window left out by trimming falls there.
        first = next(p["problem_start"] for p in sp["parts"] if p["start"] <= s < p["end"])
        row: dict[str, Any] = {"start": _hhmm(s), "end": _hhmm(e),
                               "warm_up": e <= first or not any(
                                   ps < e and s < pe for ps, pe in problem["windows"]),
                               "requests": n, "rate_per_s": rate}
        if how is None:
            row["rate_from"] = "read"
        else:
            row["rate_from"] = "spread"
            row["why"] = (f"not read ({how['why'] or 'no point'}); the counter rose by "
                          f"{how['total']} from {how['stretch']}, spread evenly over the "
                          f"{how['windows']} windows of that stretch")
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
    hr, hwhy = hit_rate(series, view, day, [(p["start"], p["end"]) for p in sp["parts"]])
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
                 "parts": [{"start": _hhmm(p["start"]), "end": _hhmm(p["end"]),
                            "warm_up_minutes": int((p["problem_start"] - p["start"]) // 60),
                            "windows": int((p["end"] - p["start"]) // WINDOW_S),
                            "start_us": int((p["start"] - t0) * 1_000_000)}
                           for p in sp["parts"]],
                 "notes": sp["notes"]},
        "rate": dict(rate_src, how=(
            "each window's increase of the counter, summed over the series kept; a step down "
            "is a restart (its new value is the increase); a step of up to 5 minutes counts "
            "in the window it starts in, a longer one leaves every window it touches not "
            f"read; a stretch not read of up to {MAX_SPREAD_S // 60} minutes takes the "
            "counter's increase across it, spread evenly, and a longer one is not used. "
            "trace_rate is written just under requests / 300, as BLIS makes "
            "ceil(trace_rate x 300) requests in a window"),
            spread=sum(r["rate_from"] == "spread" for r in rows)),
        "sizes": {k: dict(src, how=(
            "each window's bucket increases, summed over the series kept, as an empirical "
            "table: each bucket stands at its middle, the +Inf bucket at the highest finite "
            "edge; a window with no size data takes the whole span's table"),
            own_windows=sum(r[f"{k}_sizes"] == "this window's" for r in rows))
            for k, (src, _row) in sizes.items()},
        "requests": sum(n for n, _how in got),
        "trimmed": trimmed,
        "prefix": prefix,
        "windows": rows}
    if pin.get("ref") != FORMAT_REF:
        record["warning"] = (f"the lock pins BLIS {pin.get('ref')}, and this file follows "
                             f"{FORMAT_REF}'s workload spec: check the format before a run")
    head = (f"# The traffic of {pool.id} on {day}, {record['span']['start']} to "
            f"{record['span']['end']} UTC, built by `ascender sim traffic` from the saved "
            f"series.\n# Run with `blis run --workload-spec {TRAFFIC}`. traffic.json says "
            "where each number came from.\n")
    return doc, record, head


def day_peak(ws: Path, case_id: str, day: str, *, by: str = "ascender sim traffic"
             ) -> dict[str, Any]:
    """The day's busiest 5-minute window (#209, phase 7: one server fewer or
    more runs there) and its traffic: that window with its warm-up hour,
    built as `ascender sim traffic` builds the problem's hours. The window
    is the one with the most requests by the pool's request counter over
    the whole saved day (the counter `rates` picks, by the same rules; the
    first on a tie). Returns {"peak": {"start", "end", "requests", "rate"},
    "traffic" (the traffic.yaml text), "record" (its traffic.json)}. Writes
    nothing. Raises TrafficError when the whole day can't be read, with why.
    """
    ws = Path(ws)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(day)):
        raise TrafficError(f"{day!r} is not a day (YYYY-MM-DD)")
    src = _sources(ws, _case(ws, case_id), day)
    problem, peak = _peak_problem(src, day)
    doc, record, head = _compose(case_id, day, problem, src, by=by)
    record["day_peak"] = True
    head += PEAK_HEAD
    return {"peak": peak, "traffic": head + yaml.safe_dump(dict(doc), sort_keys=False),
            "record": record}


#: The traffic.yaml head line for the day's busiest window.
PEAK_HEAD = ("# The day's busiest 5-minute window only, with its warm-up hour (#209, phase 7: "
             "one server fewer or more).\n")


def _peak_problem(src: Mapping[str, Any], day: str
                  ) -> tuple[dict[str, Any], dict[str, Any]]:
    """The day's busiest 5-minute window as the problem's window (the most
    requests by the pool's request counter over the whole saved day, the
    first on a tie), and {"start", "end", "requests", "rate"}. Raises
    TrafficError when the whole day can't be read."""
    t0 = wr.day_start(day)
    wins = [(t0 + i * WINDOW_S, t0 + (i + 1) * WINDOW_S) for i in range(wr.DAY_S // WINDOW_S)]
    try:
        rate_src, got = rates(src["series"], src["view"], day, wins, src["config"])
    except Unfit as e:
        raise TrafficError(f"the whole day's request count can't be read: {e}") from None
    i = max(range(len(wins)), key=lambda j: (got[j][0], -j))
    s, e = wins[i]
    problem = {"what": f"the day's busiest 5-minute window ({_hhmm(s)} UTC) by the pool's "
                       f"request counter ({rate_src['metric']})",
               "file": rate_src["file"], "field": f"the busiest window of {day}",
               "windows": [[s, e]]}
    return problem, {"start": _hhmm(s), "end": _hhmm(e), "requests": got[i][0],
                     "rate": rate_src}


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).relative_to(Path(ws)).as_posix()
    except ValueError:
        return str(p)
