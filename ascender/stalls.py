"""The stall check: did a vLLM server hang while it held requests?

Offline, per pool per day, from the stored snapshot only. It writes
`verdict/stalls.json` and runs in the tick right after the tier check. It
reads the 30 s steps (`ascender/steps.py`), not whole days, so a 5-minute
hang is not averaged away.

a. Servers. Every `pod` on `vllm:num_requests_running` that passes the
   pool's filter (namespace, and the server label in a shared namespace),
   one row per pod and `engine` (data parallel), so one hung engine is not
   hidden by the others. The role is the pool's role label (`role_label`);
   with no label, a pod name that says prefill or decode, and the result
   says so. No pod list is written anywhere: a new or renamed pod just
   shows up.

b. Per server and step: requests running, waiting (summed over reasons)
   and KV cache use (gauges); progress (the increase of generated plus
   prompt tokens to the next step); counter resets; `up` (matched by the
   server's scrape address, else its pod); whether it has a vLLM point;
   GPU busy (context only).

c. The four signs:
       A  no progress  requests running (or waiting with none running),
                       the server present, no tokens, for at least
                       `no_progress_steps` steps
       B  metrics gap  `up` is 0, or no vLLM point while the server has
                       points before and after, for at least `gap_steps`
                       steps; or its series ends for good right after A, or
                       with requests running at its last point
       C  restart      a counter went down; a new series for the same pod
                       (a new address); on the newest day, a container's
                       `lastState.terminated.finishedAt` in pods.json inside
                       the day; or its series ended with requests in flight
                       and a new pod of the same role started within
                       `follow_minutes`
       D  router       on the pool's EPPs in use (the day's verdict): errors
                       plus failed outcomes per minute at least
                       `router_error_rise` times the day's own median per
                       minute and at least `router_error_min`; ready servers
                       fell; or stale servers above 0. Pool-wide: it never
                       names a server, it only backs a server's A, B or C.
   The day's median in D only says "errors went up here": not a target,
   not a learned baseline.

d. Events, per server: runs of A and B less than `join_steps` apart are one
   event; a C inside it or within `follow_minutes` after joins it; a D that
   overlaps (1 minute before to `follow_minutes` after) joins it. Kinds:
       stall        A with B, C or D; or B with C when the server had
                    requests running just before the gap (not in a rollout)
       restart      C with no A before it
       single sign  A that recovered, B alone, or D alone: kept in the file
                    and shown, never a flag
   When half or more of a role's servers show A at the same steps, the
   event is `scope: pool` (a shared cause is more likely). An event inside
   an hour where many of its role's pods started or ended, or on a day the
   change check saw a new server image, is `rollout: true`; a restart in a
   rollout is not a flag.

e. Evidence: each event keeps a clip (`context_minutes` each side, 30 s
   steps: the server's own rows, its peers' median tokens, the router's
   rows) and `sources`: the raw chunk files, and on the newest day the pod's
   entry in pods.json, its lines in events.json, its log tail lines (when it
   was the sample pod) and the EPP log lines that name it. Clips are kept
   for 20 events per pool per day. Anything not there says why.

f. Flags (`ascender/signals.py`, source `stalls`, watch-only until the
   owner turns it on): one per kind + role + pool + cluster, the worst event
   as its text and every event's pod and window as evidence. A stall is
   `incident`, a restart `warn`.

Not recorded today, so not read (each needs the owner's go): container
restart counts from kube-state-metrics (the pod health group), the log
from before a restart (`kubectl logs --previous`), and per-server aborts.
On older days restarts are seen only from the series themselves.

Settings, per pool, in the workspace's `stalls.yaml` (all optional):

    defaults: {no_progress_steps: 4, gap_steps: 3, join_steps: 4,
               follow_minutes: 10, context_minutes: 15,
               router_error_rise: 3.0, router_error_min: 3}
    pools:
      <pool>: {no_progress_steps: 6}

Same input, same output: no clock time, sorted output, rounded figures, and
"not known" with a reason, never zero.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from ascender import steps as st
from ascender import windows as wr
from ascender.goals import server_role
from detectors.core import files, scope

SCHEMA = "stalls/1"
FILE = "stalls.json"
CONFIG = "stalls.yaml"
STEPS = st.STEPS
DEFAULTS = {"no_progress_steps": 4, "gap_steps": 3, "join_steps": 4, "follow_minutes": 10,
            "context_minutes": 15, "router_error_rise": 3.0, "router_error_min": 3}
_WHOLE = ("no_progress_steps", "gap_steps", "join_steps")
_MINUTES = ("follow_minutes", "context_minutes")
MAX_CLIPS = 20
_ROUND = 3

RUNNING = "vllm:num_requests_running"
WAITING_BY_REASON = "vllm:num_requests_waiting_by_reason"
WAITING = "vllm:num_requests_waiting"
KV = "vllm:kv_cache_usage_perc"
GEN = "vllm:generation_tokens_total"
PROMPT = "vllm:prompt_tokens_total"
PREEMPT = "vllm:num_preemptions_total"
KV_FAIL = "vllm:nixl_num_failed_transfers_total"
UP = "up"
GPU = "DCGM_FI_DEV_GPU_UTIL"
ERRORS = "llm_d_epp_request_error_total"
OUTCOMES = "llm_d_epp_request_outcome_total"
REQUESTS = "llm_d_epp_request_total"
READY = "llm_d_epp_ready_endpoints"
STALE = "llm_d_epp_flow_control_stale_endpoints"
SAT = "llm_d_epp_flow_control_pool_saturation"
ENGINE = "engine"

#: What this check reads from a stored day, name -> the label that scopes it
#: to a namespace. The recorder exports these for every pool
#: (ascender/recorder/rawdata.py check_metrics), so a day recorded while the
#: pool is onboarding has them too.
RAW_INPUTS: dict[str, str] = {
    **{name: "namespace" for name in (RUNNING, WAITING_BY_REASON, WAITING, KV, GEN, PROMPT,
                                      PREEMPT, KV_FAIL, UP, ERRORS, OUTCOMES, REQUESTS, READY,
                                      STALE, SAT)},
    GPU: "exported_namespace",
}

#: Not recorded today. Each needs the owner's go (spec 4.8).
NOT_RECORDED = {
    "kube restarts": "not recorded: kube_pod_container_status_restarts_total would need the "
                     "pod health group (owner's go)",
    "log before a restart": "not collected: kubectl logs --previous is not on the allow-list "
                            "(owner's go)",
    "per-server aborts": "not recorded: vllm:request_success_total by pod would need a new "
                         "group (owner's go)",
}
#: A short, generic list of messages a hung vLLM server tends to log.
HANG_MESSAGES = (
    ("shared memory broadcast wait", re.compile(r"shm_broadcast|shared memory broadcast", re.I)),
    ("collective (NCCL) watchdog timeout", re.compile(r"watchdog.*(timeout|timed out)|"
                                                      r"collective operation timeout", re.I)),
    ("engine dead", re.compile(r"EngineDeadError|engine core.*(died|dead)|"
                               r"EngineCore.*(died|failed)", re.I)),
    ("CUDA error", re.compile(r"CUDA error|cudaError|CUDA out of memory", re.I)),
)
LOG_SPAN_LINES = 40
LOG_HANG_LINES = 20
LOG_LINE_CHARS = 300
EVENT_LINES = 20


class StallError(ValueError):
    pass


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


def _nk(why: str) -> dict[str, Any]:
    return {"not known": why}


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #


def load_config(workspace: Path) -> tuple[dict[str, Any], Optional[str]]:
    """({"defaults": {...}, "pools": {pool: {...}}}, sha256 of stalls.yaml or None)."""
    p = Path(workspace) / CONFIG
    if not p.is_file():
        return settings_doc({}), None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        # A typo in a hand-edited file stops this check only, not the tick
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise StallError(f"{CONFIG} is not valid YAML{line}") from None
    return settings_doc(doc), hashlib.sha256(p.read_bytes()).hexdigest()


def _check(where: str, s: Any) -> dict[str, Any]:
    if not isinstance(s, Mapping):
        raise StallError(f"{where}: a mapping of settings")
    out: dict[str, Any] = {}
    for k, v in s.items():
        if k not in DEFAULTS:
            raise StallError(f"{where}.{k}: not a setting (one of {', '.join(sorted(DEFAULTS))})")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise StallError(f"{where}.{k}: a number")
        if k in _WHOLE:
            if not isinstance(v, int) or v < 1:
                raise StallError(f"{where}.{k}: a whole number of 30 s steps, 1 or more")
            out[k] = v
        elif k in _MINUTES:
            if v < 0:
                raise StallError(f"{where}.{k}: minutes, 0 or more")
            out[k] = v
        elif k == "router_error_rise":
            if v <= 0:
                raise StallError(f"{where}.{k}: a number above 0")
            out[k] = float(v)
        else:
            if v < 0:
                raise StallError(f"{where}.{k}: errors per minute, 0 or more")
            out[k] = v
    return out


def settings_doc(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise StallError(f"{CONFIG} must be a mapping (defaults:, pools:)")
    pools = doc.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise StallError(f"{CONFIG}: pools must be a mapping of pool id to its settings")
    base = dict(DEFAULTS, **_check(f"{CONFIG}: defaults", doc.get("defaults") or {}))
    return {"defaults": base,
            "pools": {str(pid): dict(base, **_check(f"{CONFIG}: pools.{pid}", p or {}))
                      for pid, p in sorted(pools.items())}}


def pool_settings(config: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    return dict((config.get("pools") or {}).get(pool_id) or config.get("defaults") or DEFAULTS)


def _steps_of_minutes(m: float) -> int:
    return int(math.ceil(float(m) * 60 / st.STEP_S - 1e-9))


# --------------------------------------------------------------------------- #
# Reading one pool's day
# --------------------------------------------------------------------------- #


@dataclass
class Server:
    pod: str
    engine: str
    role: str
    role_from: str
    rows: dict[str, list[Optional[float]]] = field(default_factory=dict)
    present: list[bool] = field(default_factory=list)
    progress: list[Optional[float]] = field(default_factory=list)
    reset: list[bool] = field(default_factory=list)
    #: the vLLM series of this server: (labels, first, last)
    spans: list[tuple[Mapping[str, str], int, int]] = field(default_factory=list)
    up_from: str = "not known"
    node: Optional[str] = None

    @property
    def name(self) -> str:
        return self.pod if not self.engine else f"{self.pod} engine {self.engine}"

    @property
    def first(self) -> Optional[int]:
        idx = [i for i, p in enumerate(self.present) if p]
        return idx[0] if idx else None

    @property
    def last(self) -> Optional[int]:
        for i in range(len(self.present) - 1, -1, -1):
            if self.present[i]:
                return i
        return None


@dataclass
class PoolDay:
    day: str
    pool: str
    namespace: str
    data_end: int
    servers: list[Server] = field(default_factory=list)
    router: dict[str, list[Optional[float]]] = field(default_factory=dict)
    inputs: dict[str, str] = field(default_factory=dict)
    known: dict[str, Any] = field(default_factory=dict)
    epps: list[str] = field(default_factory=list)
    why: Optional[str] = None


#: The role of a server series (ascender/goals.py server_role); the old name
#: stays for ascender/survey.py.
_role_of = server_role


def _input(t: Any, metric: str) -> str:
    if t.known:
        return "stored"
    return "not stored" if "no raw data" in (t.why or "") else "stored, none of it the pool's"


def data_end(snap: Path, day: str) -> int:
    """The step the stored day ends at: the day's end, or a "so far"
    capture's moment."""
    info = Path(snap) / "so-far.json"
    if info.is_file():
        try:
            moment = json.loads(info.read_text(encoding="utf-8")).get("moment")
            t = datetime.strptime(str(moment), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            return max(0, min(STEPS, st.step_of(t.timestamp(), day)))
        except (OSError, ValueError, TypeError):
            return STEPS
    return STEPS


def read_pool(ws: Path, cluster: Any, pool_id: str, day: str, *,
              views: Optional[Mapping[str, Any]] = None,
              series: Optional[wr.Series] = None) -> PoolDay:
    from ascender import goals, tiers
    ws = Path(ws)
    snap = ws / "snapshots" / day
    views = views or goals.pool_views(ws, day, cluster)
    view = views[pool_id]
    pool = cluster.pool(pool_id)
    series = series or wr.Series(snap)
    pd = PoolDay(day, pool_id, pool.namespace, data_end(snap, day))
    if view.shared_namespace and not view.server_label:
        pd.why = ("the pool shares its namespace and the day's snapshot names no server label "
                  "for it, so its servers cannot be told apart")
        return pd
    role_label = pool.role_label

    def server_keep(lab: Mapping[str, str]) -> bool:
        return bool(lab.get("pod")) and goals._in_pool(lab, view)

    by = ("pod", ENGINE)
    running = st.gauge_steps(series, RUNNING, day, by=by, keep=server_keep, how="sum")
    pd.inputs[RUNNING] = _input(running, RUNNING)
    if not running.known:
        pd.why = f"no servers that day: {running.why}"
        return pd
    waiting = st.gauge_steps(series, WAITING_BY_REASON, day, by=by, keep=server_keep, how="sum")
    pd.inputs[WAITING_BY_REASON] = _input(waiting, WAITING_BY_REASON)
    if not waiting.known:
        alt = st.gauge_steps(series, WAITING, day, by=by, keep=server_keep, how="sum")
        if alt.known:
            pd.inputs[WAITING] = "stored (used for waiting)"
            waiting = alt
    kv = st.gauge_steps(series, KV, day, by=by, keep=server_keep, how="max")
    pd.inputs[KV] = _input(kv, KV)
    counters = {}
    for name, metric in (("generation_tokens", GEN), ("prompt_tokens", PROMPT),
                         ("preemptions", PREEMPT), ("kv_transfer_failures", KV_FAIL)):
        counters[name] = st.counter_steps(series, metric, day, by=by, keep=server_keep)
        pd.inputs[metric] = _input(counters[name], metric)

    ns = pool.namespace

    def ns_keep(lab: Mapping[str, str]) -> bool:
        return lab.get("namespace") in (None, ns)
    up = st.gauge_steps(series, UP, day, by=("pod", "instance"), keep=ns_keep, how="min")
    pd.inputs[UP] = _input(up, UP)
    gpu = st.gauge_steps(series, GPU, day, by=("exported_pod",), how="mean",
                         keep=lambda lab: bool(lab.get("exported_pod"))
                         and lab.get("exported_namespace", lab.get("namespace")) in (None, ns))
    pd.inputs[GPU] = _input(gpu, GPU)
    pd.inputs.update(NOT_RECORDED)

    # the servers, their roles and their series
    roles: dict[tuple, tuple[str, str]] = {}
    spans: dict[tuple, list] = defaultdict(list)
    nodes: dict[str, str] = {}
    for s in running.series:
        if s.first is None:
            continue
        roles.setdefault(s.group, _role_of(s.labels, role_label))
        spans[s.group].append((s.labels, s.first, s.last))
    for s in gpu.series:
        host = s.labels.get("Hostname") or s.labels.get("node")
        if host:
            nodes.setdefault(s.group[0], str(host))
    up_by_inst: dict[str, list[Optional[float]]] = {}
    up_by_pod: dict[str, list[list[Optional[float]]]] = defaultdict(list)
    if up.known:
        for (pod, inst), row in up.groups.items():
            if inst:
                up_by_inst[inst] = row
            if pod:
                up_by_pod[pod].append(row)
    for g in sorted(running.groups):
        pod, eng = g
        role, how = roles.get(g, ("unknown", "not known"))
        srv = Server(pod, eng, role, how,
                     spans=sorted(spans.get(g, []), key=lambda x: (x[1], x[2])))
        srv.node = nodes.get(pod)
        srv.rows["running"] = running.groups[g]
        srv.present = [v is not None for v in srv.rows["running"]]
        srv.rows["waiting"] = (waiting.groups.get(g) if waiting.known else None) or [None] * STEPS
        srv.rows["kv"] = (kv.groups.get(g) if kv.known else None) or [None] * STEPS
        srv.reset = [False] * STEPS
        have = []
        for name, t in counters.items():
            row = t.groups.get(g) if t.known else None
            srv.rows[name] = [row.known(i) for i in range(STEPS)] if row else [None] * STEPS
            if row is not None:
                srv.reset = [a or b for a, b in zip(srv.reset, row.reset)]
                if name in ("generation_tokens", "prompt_tokens"):
                    have.append(row)
        srv.progress = [None] * STEPS
        if have:
            for i in range(STEPS):
                vals = [r.known(i) for r in have]
                if all(v is not None for v in vals):
                    srv.progress[i] = sum(vals)
        # up: by the server's scrape address, else by its pod
        insts = sorted({str(lab.get("instance")) for lab, _f, _l in srv.spans
                        if lab.get("instance") and str(lab.get("instance")) in up_by_inst})
        rows = [up_by_inst[i] for i in insts] if insts else up_by_pod.get(pod, [])
        srv.up_from = ("its scrape address" if insts else "its pod" if rows else
                       "no up series stored" if not up.known else "no up series for it")
        srv.rows["up"] = [min((r[i] for r in rows if r[i] is not None), default=None)
                          for i in range(STEPS)]
        srv.rows["gpu_busy"] = (gpu.groups.get((pod,)) if gpu.known else None) or [None] * STEPS
        pd.servers.append(srv)

    # the router, on the EPPs in use that day
    summary = json.loads((snap / "verdict" / "summary.json").read_text(encoding="utf-8"))
    sp = (summary.get("pools") or {}).get(pool_id) or {}
    w = tiers.who(view, sp, pool)
    pd.epps = list(w.in_use)
    if w.why or not w.in_use:
        pd.known["router"] = _nk(w.why or "no EPP in use that day")
        return pd
    keep = tiers._keep(w, w.in_use)
    ips = set(w.inference_pools)

    def keep_ip(lab: Mapping[str, str]) -> bool:
        return keep(lab) and (not ips or lab.get("inference_pool") in (None, *ips))
    errs = st.counter_steps(series, ERRORS, day, keep=keep)
    outs = st.counter_steps(series, OUTCOMES, day, by=("outcome",), keep=keep)
    reqs = st.counter_steps(series, REQUESTS, day, keep=keep)
    ready = st.gauge_steps(series, READY, day, keep=keep, how="max")
    stale = st.gauge_steps(series, STALE, day, keep=keep, how="max")
    sat = st.gauge_steps(series, SAT, day, keep=lambda lab: keep_ip(lab) and (
        lab.get("stage") or "effective") == "effective", how="max")
    for metric, t in ((ERRORS, errs), (OUTCOMES, outs), (REQUESTS, reqs), (READY, ready),
                      (STALE, stale), (SAT, sat)):
        pd.inputs[metric] = _input(t, metric)
    failed = [g for g in outs.groups if "fail" in g[0].lower()] if outs.known else []

    def per_step(rows: list[st.CounterRow]) -> list[Optional[float]]:
        out = []
        for i in range(STEPS):
            vals = [r.known(i) for r in rows if r.known(i) is not None]
            out.append(sum(vals) if vals else None)
        return out
    if errs.known or outs.known:
        pd.router["errors"] = per_step(([errs.groups[()]] if errs.known and () in errs.groups
                                        else []) + [outs.groups[g] for g in failed])
    if reqs.known and () in reqs.groups:
        pd.router["requests"] = per_step([reqs.groups[()]])
    if ready.known and () in ready.groups:
        pd.router["ready_endpoints"] = ready.groups[()]
    if stale.known and () in stale.groups:
        pd.router["stale_endpoints"] = stale.groups[()]
    if sat.known and () in sat.groups:
        pd.router["saturation"] = sat.groups[()]
    if not any(k in pd.router for k in ("errors", "ready_endpoints", "stale_endpoints")):
        pd.known["router"] = _nk("no router errors, outcomes, ready or stale servers stored for "
                                 f"the EPPs in use ({', '.join(w.in_use)})")
    return pd


# --------------------------------------------------------------------------- #
# Signs
# --------------------------------------------------------------------------- #


def _a_flags(srv: Server) -> list[bool]:
    run, wait = srv.rows["running"], srv.rows["waiting"]
    out = []
    for i in range(STEPS):
        r, p = run[i], srv.progress[i]
        if not srv.present[i] or p is None or p > 1e-9 or r is None:
            out.append(False)
            continue
        w = wait[i]
        out.append(r >= 1 or (r == 0 and w is not None and w >= 1))
    return out


def _frozen(srv: Server, s: int, e: int) -> bool:
    run = {srv.rows["running"][i] for i in range(s, e)}
    kv = [srv.rows["kv"][i] for i in range(s, e)]
    return len(run) == 1 and None not in kv and len(set(kv)) == 1


def server_signs(srv: Server, s: Mapping[str, Any], end: int,
                 pods_c: Iterable[tuple[int, str]] = ()) -> dict[str, Any]:
    """The server's own runs of A and B, and its C moments, as step indices."""
    a = _a_flags(srv)
    a_runs = st.runs(a, s["no_progress_steps"])
    first, last = srv.first, srv.last
    b = [False] * STEPS
    hows = [""] * STEPS
    up = srv.rows["up"]
    for i in range(min(STEPS, end)):
        if first is None or i <= first:
            continue            # startup: B needs points before the gap
        if up[i] is not None and up[i] < 0.5:
            b[i], hows[i] = True, "up 0"
        elif i < last and not srv.present[i]:
            b[i], hows[i] = True, "no points"
    b_runs = []
    for bs, be in st.runs(b, s["gap_steps"]):
        how = "up 0" if any(hows[i] == "up 0" for i in range(bs, be)) else "no points"
        before = srv.rows["running"][bs - 1] if bs > 0 else None
        b_runs.append({"start": bs, "end": be, "how": how,
                       "running_before": before})
    ended = None
    if last is not None and last < end - 1:
        a_before = any(ae >= last + 1 - s["join_steps"] for _as, ae in a_runs)
        r_last = srv.rows["running"][last] or 0
        if a_before or r_last >= 1:
            ended = {"start": last + 1, "end": min(end, last + 1 + s["gap_steps"]),
                     "how": "series ended", "running_before": r_last, "for_good": True}
            b_runs.append(ended)
    c: list[tuple[int, str]] = []
    for i in range(STEPS):
        if srv.reset[i] and i < end:
            c.append((i, "counter reset"))
    seen_last = None
    for _lab, f1, l1 in srv.spans:
        if seen_last is not None and f1 > seen_last and f1 > 0:
            c.append((f1, "new series (the pod came back with a new address)"))
        seen_last = l1 if seen_last is None else max(seen_last, l1)
    c += [(i, how) for i, how in pods_c if 0 <= i < end]
    return {"a": a, "a_runs": a_runs, "b_runs": sorted(b_runs, key=lambda x: x["start"]),
            "c": sorted(set(c)), "ended": ended}


def router_signs(pd: PoolDay, s: Mapping[str, Any]) -> tuple[list[bool], list[dict[str, Any]],
                                                              dict[str, Any]]:
    """(D per step, D runs with what was seen, the day's own error level)."""
    d = [False] * STEPS
    what: list[set[str]] = [set() for _ in range(STEPS)]
    level: dict[str, Any] = {}
    errs = pd.router.get("errors")
    if errs is not None:
        mins = []
        for m in range(STEPS // 2):
            vals = [errs[i] for i in (2 * m, 2 * m + 1) if errs[i] is not None]
            mins.append(sum(vals) if vals else None)
        known = [v for v in mins if v is not None]
        med = statistics.median(known) if known else None
        level = {"errors_per_min_median": _r(med), "minutes_read": len(known)}
        if med is not None:
            for m, v in enumerate(mins):
                if v is not None and v >= s["router_error_rise"] * med - 1e-9 \
                        and v >= s["router_error_min"] - 1e-9 and v > 0:
                    for i in (2 * m, 2 * m + 1):
                        d[i] = True
                        what[i].add("errors")
    ready = pd.router.get("ready_endpoints")
    if ready is not None:
        cap = _steps_of_minutes(s["follow_minutes"])
        base, low_for = None, 0
        for i, v in enumerate(ready):
            if v is None:
                continue
            if base is not None and v < base - 1e-9 and low_for < cap:
                d[i] = True
                what[i].add("ready")
                low_for += 1
            else:
                base, low_for = v, 0
    stale = pd.router.get("stale_endpoints")
    if stale is not None:
        for i, v in enumerate(stale):
            if v is not None and v > 0:
                d[i] = True
                what[i].add("stale")
    out = []
    for rs, re_ in st.runs(d, 1, join=2):
        kinds = set().union(*what[rs:re_])
        out.append({"start": rs, "end": re_, "what": sorted(kinds),
                    "detail": _router_detail(pd, rs, re_, kinds, level)})
    return d, out, level


def _router_detail(pd: PoolDay, s: int, e: int, kinds: set[str], level: Mapping[str, Any]
                   ) -> str:
    parts = []
    if "errors" in kinds:
        errs = pd.router["errors"]
        top = max(sum(v for v in (errs[i] for i in (2 * m, 2 * m + 1)) if v is not None)
                  for m in range(s // 2, (e + 1) // 2))
        parts.append(f"errors {top:g}/min against a day median of "
                     f"{level.get('errors_per_min_median') or 0:g}/min")
    if "ready" in kinds:
        ready = pd.router["ready_endpoints"]
        before = next((ready[i] for i in range(s - 1, -1, -1) if ready[i] is not None), None)
        low = min(v for v in ready[s:e] if v is not None)
        parts.append(f"ready servers fell from {before:g} to {low:g}" if before is not None
                     else f"ready servers fell to {low:g}")
    if "stale" in kinds:
        top = max(v for v in pd.router["stale_endpoints"][s:e] if v is not None)
        parts.append(f"{top:g} stale server{'s' if top != 1 else ''}")
    return "; ".join(parts)


# --------------------------------------------------------------------------- #
# Context: rollouts and new images
# --------------------------------------------------------------------------- #


def rollout_steps(pd: PoolDay, role: str) -> list[bool]:
    """Steps inside an hour where many of the role's pods were replaced: at
    least half of the most servers it had at once, and at least 2, started
    (or ended) in that hour. One pod replaced is not a rollout. A pod with
    several engines counts once, as in the churn."""
    mine = [x for x in pd.servers if x.role == role]
    most = max((len({x.pod for x in mine if x.present[i]}) for i in range(STEPS)), default=0)
    need = max(2, math.ceil(most / 2))
    churn: list[tuple[int, str, str]] = []
    for x in mine:
        f, l_ = x.first, x.last
        if f is not None and f > 0:
            churn.append((f, "start", x.pod))
        if l_ is not None and l_ < pd.data_end - 1:
            churn.append((l_ + 1, "end", x.pod))
    churn.sort()
    out = [False] * STEPS
    hour = 3600 // st.STEP_S
    for k, (t, _w, _p) in enumerate(churn):
        inside = [c for c in churn[k:] if c[0] < t + hour]
        n = max(len({q for _u, w, q in inside if w == "start"}),
                len({q for _u, w, q in inside if w == "end"}))
        if n >= need:
            for i in range(t, min(STEPS, inside[-1][0] + 1)):
                out[i] = True
    return out


def new_image(ws: Path, day: str, pool_id: str) -> Any:
    """True or False: the change check saw a new server image that day; else
    "not known" with why."""
    p = Path(ws) / "changes" / f"{day}.json"
    if not p.is_file():
        return _nk("the change check has not run for this day yet (changes/<day>.json)")
    doc = json.loads(p.read_text(encoding="utf-8"))
    v = doc.get("versions") or {}
    for c in v.get("changes") or []:
        if c.get("pool") == pool_id and not str(c.get("component") or "").startswith("epp") \
                and c.get("kind") in ("changed", "appeared"):
            return True
    if v.get("not_known") and not v.get("changes"):
        return _nk(str((v["not_known"][0] or {}).get("why") or "versions not compared"))
    return False


# --------------------------------------------------------------------------- #
# Stored kube and log evidence (the newest day only)
# --------------------------------------------------------------------------- #


def _ts(text: Any) -> Optional[float]:
    if not text:
        return None
    s = str(text).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?$", s)
    if not m:
        return None
    frac = (m.group(2) or "")[:7]
    tz = m.group(3) or "Z"
    try:
        dt = datetime.fromisoformat(m.group(1) + frac + ("+00:00" if tz == "Z" else tz))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).timestamp()


def _not_collected(snap: Path, what: Iterable[str], pool: Optional[str] = None) -> Optional[str]:
    p = Path(snap) / "not_collected.json"
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    want = tuple(what)
    for e in doc if isinstance(doc, list) else []:
        if not isinstance(e, Mapping):
            continue
        w = str(e.get("what") or "")
        if any(w == x or w.startswith(x + ":") for x in want) \
                and (pool is None or e.get("pool") in (None, "_cluster", pool)):
            return str(e.get("why"))
    return None


@dataclass
class Kube:
    """What the newest day's collection holds for one pool."""
    pods: Optional[dict[str, Mapping[str, Any]]] = None
    pods_path: Optional[str] = None
    pods_why: Optional[str] = None
    events: Optional[list[Mapping[str, Any]]] = None
    events_path: Optional[str] = None
    events_why: Optional[str] = None
    logs: list[Mapping[str, Any]] = field(default_factory=list)
    logs_why: Optional[str] = None


def read_kube(ws: Path, day: str, pool_id: str, namespace: str) -> Kube:
    from ascender.collect import infer
    snap = Path(ws) / "snapshots" / day
    k = Kube()
    folder = snap / "cluster-config" / namespace
    rel = f"snapshots/{day}/cluster-config/{namespace}"
    late = _not_collected(snap, ("cluster-config",))
    p = folder / "pods.json"
    if p.is_file():
        doc = json.loads(p.read_text(encoding="utf-8"))
        k.pods = {str((x.get("metadata") or {}).get("name")): x for x in infer.items(doc)}
        k.pods_path = f"{rel}/pods.json"
    else:
        k.pods_why = (_not_collected(snap, (f"cluster-config:{namespace}/pods",)) or late
                      or "not found in the snapshot")
    p = folder / "events.json"
    if p.is_file():
        k.events = list(infer.items(json.loads(p.read_text(encoding="utf-8"))))
        k.events_path = f"{rel}/events.json"
    else:
        k.events_why = (_not_collected(snap, (f"cluster-config:{namespace}/events",)) or late
                        or "not found in the snapshot")
    idx = snap / "logs" / "index.json"
    if idx.is_file():
        k.logs = [e for e in json.loads(idx.read_text(encoding="utf-8"))
                  if isinstance(e, Mapping) and e.get("pool") == pool_id]
    if not k.logs:
        k.logs_why = _not_collected(snap, ("logs",), pool_id) or "not found in the snapshot"
    return k


def pod_restarts(k: Kube, pods: Iterable[str], day: str) -> dict[str, list[tuple[int, str]]]:
    """Per pod: each container's last termination inside the day (sign C)."""
    out: dict[str, list[tuple[int, str]]] = {}
    for pod in pods:
        obj = (k.pods or {}).get(pod)
        if obj is None:
            continue
        for c in (obj.get("status") or {}).get("containerStatuses") or []:
            term = ((c.get("lastState") or {}).get("terminated") or {})
            t = _ts(term.get("finishedAt"))
            if t is None:
                continue
            i = st.step_of(t, day)
            if 0 <= i < STEPS:
                out.setdefault(pod, []).append(
                    (i, f"pods.json: container {c.get('name')} last ended "
                        f"{st.at(i)} ({term.get('reason') or 'no reason'}, exit code "
                        f"{term.get('exitCode', 'not known')})"))
    return out


def _probe(p: Any) -> Optional[dict[str, Any]]:
    if not isinstance(p, Mapping):
        return None
    return {k: p.get(k) for k in ("initialDelaySeconds", "periodSeconds", "timeoutSeconds",
                                  "failureThreshold") if p.get(k) is not None}


def pod_entry(obj: Mapping[str, Any]) -> dict[str, Any]:
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    probes = {}
    for c in spec.get("containers") or []:
        got = {n: _probe(c.get(n)) for n in ("livenessProbe", "readinessProbe", "startupProbe")
               if c.get(n)}
        if got:
            probes[str(c.get("name"))] = got
    conts = []
    for c in status.get("containerStatuses") or []:
        term = (c.get("lastState") or {}).get("terminated") or {}
        conts.append({"name": c.get("name"), "restart_count": c.get("restartCount"),
                      "last_terminated": ({k: term.get(k) for k in
                                           ("reason", "exitCode", "startedAt", "finishedAt")}
                                          if term else None)})
    return {"node": spec.get("nodeName"), "pod_ip": status.get("podIP"),
            "phase": status.get("phase"), "containers": conts, "probes": probes}


def _line_time(line: str) -> Optional[float]:
    return _ts(line.split(" ", 1)[0]) if line else None


def _short(line: str) -> str:
    line = line.rstrip("\n")
    return line if len(line) <= LOG_LINE_CHARS else line[:LOG_LINE_CHARS] + "..."


def _log_lines(path: Path, t0: float, t1: float, names: Iterable[str] = (),
               hang: bool = False) -> tuple[list[str], list[dict[str, str]]]:
    """(lines in [t0, t1) that name one of `names` (any line when none is
    given), hang message lines)."""
    names = [n for n in names if n]
    span: list[str] = []
    hangs: list[dict[str, str]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        t = _line_time(line)
        if t is not None and t0 <= t < t1 and (not names or any(n in line for n in names)):
            if len(span) < LOG_SPAN_LINES:
                span.append(_short(line))
        if hang and len(hangs) < LOG_HANG_LINES:
            for what, rx in HANG_MESSAGES:
                if rx.search(line):
                    hangs.append({"message": what, "line": _short(line)})
                    break
    return span, hangs


def kube_sources(ws: Path, day: str, k: Kube, ev: Mapping[str, Any], t0: float,
                 t1: float) -> list[dict[str, Any]]:
    """Where to look next for one event, from the newest day's collection."""
    out: list[dict[str, Any]] = []
    pod = ev.get("pod")
    snap = Path(ws) / "snapshots" / day
    ip = None
    if k.pods is None:
        out.append({"what": "pods.json", "not collected": k.pods_why})
    elif pod not in k.pods:
        out.append({"what": "pods.json", "path": k.pods_path,
                    "not collected": "the pod is not in it (gone by collection time)"})
    else:
        entry = pod_entry(k.pods[pod])
        ip = entry.get("pod_ip")
        out.append({"what": "pods.json", "path": k.pods_path, "pod": entry})
    if k.events is None:
        out.append({"what": "events.json", "not collected": k.events_why})
    else:
        lines = []
        for e in k.events:
            io = e.get("involvedObject") or {}
            if io.get("name") != pod and pod not in str(e.get("message") or ""):
                continue
            when = e.get("lastTimestamp") or e.get("eventTime") or e.get("firstTimestamp")
            lines.append(_short(f"{when} {e.get('type')} {e.get('reason')}: {e.get('message')}"))
        out.append({"what": "events.json", "path": k.events_path,
                    "lines": sorted(lines)[:EVENT_LINES],
                    **({} if lines else {"note": "no event names the pod (Kubernetes keeps "
                                                 "events for about an hour)"})})
    if not k.logs:
        out.append({"what": "log tail", "not collected": k.logs_why})
        out.append({"what": "router log tail", "not collected": k.logs_why})
        return out
    mine = [e for e in k.logs if e.get("pod") == pod and e.get("component") != "epp"]
    sample = sorted({str(e.get("pod")) for e in k.logs
                     if e.get("component") == ev.get("role")})
    if not mine:
        out.append({"what": "log tail", "not collected": "not the sample pod"
                    + (f" (the sample was {', '.join(sample)})" if sample else "")})
    for e in sorted(mine, key=lambda x: str(x.get("container"))):
        if not e.get("collected") or not e.get("path"):
            out.append({"what": "log tail", "container": e.get("container"),
                        "not collected": str(e.get("why") or "not collected")})
            continue
        path = snap / str(e["path"])
        if not path.is_file():
            out.append({"what": "log tail", "container": e.get("container"),
                        "not collected": "not found in the snapshot"})
            continue
        span, hangs = _log_lines(path, t0, t1, hang=True)
        out.append({"what": "log tail", "container": e.get("container"),
                    "path": f"snapshots/{day}/{e['path']}", "lines": span, "hang_lines": hangs})
    epp = [e for e in k.logs if e.get("component") == "epp"]
    if not epp:
        out.append({"what": "router log tail", "not collected": "no EPP log tail collected"})
    for e in sorted(epp, key=lambda x: (str(x.get("pod")), str(x.get("container")))):
        if not e.get("collected") or not e.get("path") or not (snap / str(e["path"])).is_file():
            out.append({"what": "router log tail", "pod": e.get("pod"),
                        "not collected": str(e.get("why") or "not found in the snapshot")})
            continue
        span, _h = _log_lines(snap / str(e["path"]), t0, t1, names=[str(pod or ""), str(ip or "")])
        out.append({"what": "router log tail", "pod": e.get("pod"),
                    "path": f"snapshots/{day}/{e['path']}", "lines": span})
    return out


def _chunk_files(ws: Path, day: str, metric: str, namespace: str, s: int, e: int) -> list[str]:
    d = Path(ws) / "snapshots" / day / "series" / st.folder(metric)
    if not d.is_dir():
        return []
    fs = sorted(d.glob("*.json.gz"))
    starts = []
    for f in fs:
        parts = f.name.split(".")
        tail = parts[1] if len(parts) > 3 else None
        if tail is not None and tail != namespace:
            continue
        try:
            starts.append((int(parts[0][:2]) * 3600 + int(parts[0][2:4]) * 60, f))
        except ValueError:
            continue
    out = []
    for k, (t, f) in enumerate(starts):
        nxt = starts[k + 1][0] if k + 1 < len(starts) and starts[k + 1][0] > t else wr.DAY_S
        if t < e * st.STEP_S and nxt > s * st.STEP_S:
            out.append(f"snapshots/{day}/series/{st.folder(metric)}/{f.name}")
    return out


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #


def _sign_out(sg: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in sg.items() if not k.startswith("_")}
    if sg["sign"] == "restart":
        out["at"] = st.at(sg["_start"])
    else:
        out["start"] = st.at(sg["_start"])
        out["end"] = st.at(sg["_end"]) if sg["_end"] < STEPS else "24:00:00"
    return out


def _a_detail(srv: Server, s: int, e: int) -> tuple[str, dict[str, Any]]:
    run = [v for v in srv.rows["running"][s:e] if v is not None]
    wait = [v for v in srv.rows["waiting"][s:e] if v is not None]
    top = max(run) if run else 0
    frozen = _frozen(srv, s, e)
    if top >= 1:
        text = f"{top:g} requests running, 0 tokens"
    else:
        text = f"{max(wait) if wait else 0:g} requests waiting, none running, 0 tokens"
    if frozen:
        text += "; metrics frozen"
    return text, {"running": _r(top), "waiting": _r(max(wait) if wait else None),
                  "frozen": frozen}


def pool_events(pd: PoolDay, s: Mapping[str, Any], *,
                kube_c: Optional[Mapping[str, list]] = None, image: Any = False
                ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(events, single signs), each with step indices in `_start`, `_end`."""
    follow = _steps_of_minutes(s["follow_minutes"])
    join = s["join_steps"]
    end = pd.data_end
    d_flags, d_runs, _level = router_signs(pd, s)
    kube_c = kube_c or {}
    signs = {x.name: server_signs(x, s, end, kube_c.get(x.pod, ())) for x in pd.servers}
    roles = sorted({x.role for x in pd.servers})
    roll = {r: rollout_steps(pd, r) for r in roles}
    # per role and step: the pods with no progress, and the pods there (a pod
    # with several engines counts once)
    a_pods: dict[str, list[set]] = {r: [set() for _ in range(STEPS)] for r in roles}
    here_pods: dict[str, list[set]] = {r: [set() for _ in range(STEPS)] for r in roles}
    for x in pd.servers:
        for rs, re_ in signs[x.name]["a_runs"]:
            for i in range(rs, re_):
                a_pods[x.role][i].add(x.pod)
        for i in range(STEPS):
            if x.present[i]:
                here_pods[x.role][i].add(x.pod)
    a_count = {r: [len(v) for v in a_pods[r]] for r in roles}
    here = {r: [len(v) for v in here_pods[r]] for r in roles}
    # a series that ended with requests in flight, and a new pod of the role
    # that started soon after: the old one was replaced
    for x in pd.servers:
        sg = signs[x.name]
        if not sg["ended"] or (sg["ended"]["running_before"] or 0) < 1:
            continue
        last = x.last
        new = sorted((y.first, y.pod) for y in pd.servers
                     if y.role == x.role and y.pod != x.pod and y.first is not None
                     and last < y.first <= last + 1 + follow)
        if new:
            sg["c"] = sorted(set(sg["c"]) | {(new[0][0], f"replaced: {new[0][1]} started")})
    used_d: set[int] = set()
    events: list[dict[str, Any]] = []
    singles: list[dict[str, Any]] = []
    for x in pd.servers:
        sg = signs[x.name]
        parts = [{"sign": "no_progress", "_start": a0, "_end": a1}
                 for a0, a1 in sg["a_runs"]]
        parts += [dict({k: v for k, v in b.items() if k not in ("start", "end")},
                       sign="metrics_gap", _start=b["start"], _end=b["end"])
                  for b in sg["b_runs"]]
        spans = st.join_spans([(p["_start"], p["_end"]) for p in parts], join)
        evs = [{"_start": a0, "_end": a1, "signs": [p for p in parts
                                                    if a0 <= p["_start"] < a1]}
               for a0, a1 in spans]
        loose = []
        for ci, how in sg["c"]:
            for ev in evs:
                if ev["_start"] <= ci <= ev["_end"] + follow:
                    ev["signs"].append({"sign": "restart", "_start": ci, "_end": ci + 1,
                                        "how": how})
                    ev["_end"] = max(ev["_end"], ci + 1)
                    break
            else:
                loose.append((ci, how))
        for a0, a1 in st.join_spans([(ci, ci + 1) for ci, _h in loose], join):
            evs.append({"_start": a0, "_end": a1,
                        "signs": [{"sign": "restart", "_start": ci, "_end": ci + 1, "how": how}
                                  for ci, how in loose if a0 <= ci < a1]})
        for ev in evs:
            for k, dr in enumerate(d_runs):
                if dr["start"] < ev["_end"] + follow and dr["end"] > ev["_start"] - 2:
                    ev["signs"].append({"sign": "router", "_start": dr["start"],
                                        "_end": dr["end"], "detail": dr["detail"]})
                    used_d.add(k)
            out = _name_event(pd, x, ev, roll[x.role], a_count[x.role], here[x.role], image,
                              follow)
            (events if out["kind"] != "single sign" else singles).append(out)
    for k, dr in enumerate(d_runs):
        if k in used_d:
            continue
        singles.append({"kind": "single sign", "pod": None, "role": None, "scope": "pool",
                        "_start": dr["start"], "_end": dr["end"],
                        "signs": [{"sign": "router", "_start": dr["start"], "_end": dr["end"],
                                   "detail": dr["detail"]}], "flag": False})
    order = {"stall": 0, "restart": 1, "single sign": 2}
    key = (lambda e: (order[e["kind"]], e["_start"], str(e.get("pod") or ""),
                      str(e.get("engine") or "")))
    return sorted(events, key=key), sorted(singles, key=key)


def _name_event(pd: PoolDay, x: Server, ev: dict[str, Any], roll: list[bool],
                a_count: list[int], here: list[int], image: Any, follow: int) -> dict[str, Any]:
    kinds = {p["sign"] for p in ev["signs"]}
    a, b, c, d = ("no_progress" in kinds, "metrics_gap" in kinds, "restart" in kinds,
                  "router" in kinds)
    s0 = min(p["_start"] for p in ev["signs"] if p["sign"] != "router")
    s1 = max(p["_end"] for p in ev["signs"] if p["sign"] != "router")
    lo, hi = max(0, s0 - follow), min(STEPS, s1 + follow)
    rollout = any(roll[lo:hi]) or image is True
    b_running = any((p.get("running_before") or 0) >= 1 for p in ev["signs"]
                    if p["sign"] == "metrics_gap")
    a_first = min((p["_start"] for p in ev["signs"] if p["sign"] == "no_progress"),
                  default=None)
    c_first = min((p["_start"] for p in ev["signs"] if p["sign"] == "restart"), default=None)
    if a and (b or c or d):
        kind = "stall"
    elif b and c and b_running and not rollout:
        kind = "stall"
    elif c and (a_first is None or c_first < a_first):
        kind = "restart"
    else:
        kind = "single sign"
    for p in ev["signs"]:
        if p["sign"] == "no_progress":
            p["detail"], facts = _a_detail(x, p["_start"], p["_end"])
            if facts["frozen"]:
                p["frozen"] = True
        elif p["sign"] == "metrics_gap":
            r = p.pop("running_before", None)
            if p.get("for_good"):
                p["detail"] = ("its metrics stopped for good"
                               + (f" with {r:g} requests running" if r else ""))
            else:
                p["detail"] = "up was 0" if p.get("how") == "up 0" else "no metrics"
    scope_ = "server"
    a_steps = [i for p in ev["signs"] if p["sign"] == "no_progress"
               for i in range(p["_start"], p["_end"])]
    if a_steps and any(here[i] >= 2 and a_count[i] * 2 >= here[i] for i in a_steps):
        scope_ = "pool"
    out: dict[str, Any] = {"kind": kind, "pod": x.pod, "role": x.role, "scope": scope_,
                           "_start": s0, "_end": s1,
                           "signs": sorted(ev["signs"], key=lambda p: (p["_start"], p["sign"])),
                           "context": {"rollout": rollout, "new_image": image}}
    if x.engine:
        out["engine"] = x.engine
    if x.node:
        out["node"] = x.node
    if s0 == 0:
        out["open_start"] = True
    if s1 >= pd.data_end - 1:
        out["open_end"] = True
    out["flag"] = kind == "stall" or (kind == "restart" and not rollout)
    if kind == "restart" and rollout:
        out["why_no_flag"] = "inside a rollout: a rollout alone never makes a restart flag"
    return out


def _clip_rows(pd: PoolDay, x: Optional[Server]) -> dict[str, list[Optional[float]]]:
    rows: dict[str, list[Optional[float]]] = {}
    if x is not None:
        for k in ("running", "waiting", "kv", "generation_tokens", "prompt_tokens", "up",
                  "gpu_busy", "preemptions", "kv_transfer_failures"):
            r = x.rows.get(k)
            if r is not None and any(v is not None for v in r):
                rows[k] = r
        peers = [y.progress for y in pd.servers if y.role == x.role and y.name != x.name]
        if peers:
            rows["peers_median_tokens"] = st.median_of(peers)
    for k, r in pd.router.items():
        rows[f"router_{k}" if not k.startswith(("ready", "stale", "saturation")) else k] = r
    return rows


# --------------------------------------------------------------------------- #
# One pool, one day
# --------------------------------------------------------------------------- #


def check_pool(ws: Path, cluster: Any, pool_id: str, day: str, *, config: Mapping[str, Any],
               views: Optional[Mapping[str, Any]] = None,
               series: Optional[wr.Series] = None) -> dict[str, Any]:
    s = pool_settings(config, pool_id)
    out: dict[str, Any] = {"settings": s}
    pd = read_pool(ws, cluster, pool_id, day, views=views, series=series)
    out["inputs"] = dict(sorted(pd.inputs.items()))
    if pd.why:
        return dict(out, result="not known", why=pd.why)
    if pd.data_end < STEPS:
        out["stored_until"] = st.at(pd.data_end)
    servers: dict[str, int] = defaultdict(int)
    for x in pd.servers:
        servers[x.role] += 1
    out["servers"] = dict(sorted(servers.items()))
    guessed = sorted({x.pod for x in pd.servers if x.role_from != "label"})
    if guessed:
        out["roles_inferred"] = {"pods": guessed,
                                 "how": f"no {cluster.pool(pool_id).role_label} label: the role "
                                        "comes from the pod name, or is not known"}
    out["epps"] = pd.epps
    # what each sign could read
    known: dict[str, Any] = {}
    if pd.inputs.get(GEN) != "stored" and pd.inputs.get(PROMPT) != "stored":
        known["no_progress"] = _nk(f"neither {GEN} nor {PROMPT} is stored for the pool")
    elif WAITING not in pd.inputs and pd.inputs.get(WAITING_BY_REASON) != "stored":
        known["no_progress"] = ("checked on requests running only: no waiting requests "
                                "stored")
    else:
        known["no_progress"] = "checked"
    good = ("its scrape address", "its pod")
    missing = sorted({x.up_from for x in pd.servers} - set(good))
    if not missing:
        known["metrics_gap"] = "checked"
    elif pd.inputs.get(UP) != "stored":
        known["metrics_gap"] = "checked from vLLM gaps only: no up series stored"
    else:
        n = sum(1 for x in pd.servers if x.up_from not in good)
        known["metrics_gap"] = (f"checked; from vLLM gaps only for {n} server(s): "
                                + ", ".join(missing))
    k = read_kube(ws, day, pool_id, pd.namespace)
    known["restart"] = ("checked from the series and pods.json" if k.pods is not None else
                        f"checked from the series only (pods.json: not collected: {k.pods_why})")
    known["router"] = pd.known.get("router") or "checked"
    out["signs_known"] = known
    out["kube"] = {"pods.json": k.pods_path or _nk(f"not collected: {k.pods_why}"),
                   "events.json": k.events_path or _nk(f"not collected: {k.events_why}"),
                   "logs": (sorted({f"{e.get('component')}/{e.get('pod')}" for e in k.logs})
                            or _nk(f"not collected: {k.logs_why}"))}
    kube_c = pod_restarts(k, [x.pod for x in pd.servers], day) if k.pods is not None else {}
    for x in pd.servers:
        if x.node is None and k.pods and x.pod in k.pods:
            x.node = (k.pods[x.pod].get("spec") or {}).get("nodeName")
    image = new_image(ws, day, pool_id)
    events, singles = pool_events(pd, s, kube_c=kube_c, image=image)
    _, d_runs, level = router_signs(pd, s)
    if level:
        out["router_level"] = dict(level, note="the same day's own level: it only says "
                                               "\"errors went up here\"; not a target")
    by_name = {x.name: x for x in pd.servers}
    ctx = _steps_of_minutes(s["context_minutes"])
    t0 = wr.day_start(day)
    for n, ev in enumerate(events + singles):
        x = by_name.get(ev["pod"] if not ev.get("engine") else f"{ev['pod']} engine {ev['engine']}")
        if n < MAX_CLIPS:
            ev["clip"] = st.clip(_clip_rows(pd, x), ev["_start"], ev["_end"], ctx)
        else:
            ev["clip"] = _nk(f"more than {MAX_CLIPS} events in the pool that day: the rest are "
                             "listed without clips")
        lo, hi = max(0, ev["_start"] - ctx), min(STEPS, ev["_end"] + ctx)
        files_ = []
        for metric in (RUNNING, GEN, PROMPT, UP):
            files_ += _chunk_files(ws, day, metric, pd.namespace, lo, hi)
        src: list[dict[str, Any]] = [{"what": "raw series", "files": files_}]
        if ev.get("pod"):
            src += kube_sources(ws, day, k, ev, t0 + lo * st.STEP_S, t0 + hi * st.STEP_S)
        ev["sources"] = src
    out["events"] = [_event_out(e) for e in events]
    out["single_signs"] = [_event_out(e) for e in singles]
    dropped = peer_group_dropped(ws, day, pool_id, out["events"] + out["single_signs"])
    if dropped:
        out["peer_group_dropped"] = dropped
    out["counts"] = {"stall": sum(1 for e in events if e["kind"] == "stall"),
                     "restart": sum(1 for e in events if e["kind"] == "restart"),
                     "single sign": len(singles)}
    out["result"] = "checked"
    return out


def peer_group_dropped(ws: Path, day: str, pool_id: str, events: list[Mapping[str, Any]]
                       ) -> list[dict[str, Any]]:
    """The pods the peer group left out for low scrape coverage that day
    (trust.pods_excluded_scrape), each with the stall check's events on it.
    The peer group keeps its drop; this says where to look instead."""
    p = Path(ws) / "snapshots" / day / "verdict" / pool_id / "peer_group" / "findings.json"
    if not p.is_file():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for e in ((doc.get("trust") or {}).get("pods_excluded_scrape") or []):
        pod = e.get("pod") if isinstance(e, Mapping) else e
        if not pod:
            continue
        mine = [{"kind": ev["kind"], "start": ev["start"], "end": ev["end"]}
                for ev in events if ev.get("pod") == pod]
        out.append({"pod": str(pod), "events": mine,
                    **({} if mine else {"note": "no stall sign found for it"})})
    return sorted(out, key=lambda x: x["pod"])


def _event_out(ev: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in ev.items() if not k.startswith("_")}
    out["start"] = st.at(ev["_start"])
    out["end"] = st.at(ev["_end"]) if ev["_end"] < STEPS else "24:00:00"
    out["minutes"] = _r((ev["_end"] - ev["_start"]) * st.STEP_S / 60.0)
    out["signs"] = [_sign_out(p) for p in ev["signs"]]
    return out


# --------------------------------------------------------------------------- #
# One day, every pool
# --------------------------------------------------------------------------- #


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
              config: Optional[Mapping[str, Any]] = None,
              digest: Optional[str] = None) -> dict[str, Any]:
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
    for pool in cluster.pools:
        try:
            doc["pools"][pool.id] = check_pool(ws, cluster, pool.id, snap_id, config=config,
                                               views=views,
                                               series=series.scoped(pool.namespace))
        except (OSError, ValueError, KeyError) as exc:
            doc["pools"][pool.id] = {"result": "not known",
                                     "why": f"could not be read: {type(exc).__name__}: {exc}"}
        series._cache.clear()
    return doc


def _secs(t: str) -> int:
    h, m, s = (int(x) for x in t.split(":"))
    return h * 3600 + m * 60 + s


def _score(ev: Mapping[str, Any]) -> tuple:
    return (len({p["sign"] for p in ev.get("signs") or []}), ev.get("minutes") or 0,
            str(ev.get("start")), str(ev.get("pod")))


def fires(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row per kind + role + pool: its worst event that day, and every
    flagged event of that kind and role."""
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        for ev in p.get("events") or []:
            if ev.get("flag"):
                groups[(ev["kind"], str(ev.get("role") or "unknown"))].append(ev)
        for (kind, role), evs in sorted(groups.items()):
            worst = max(evs, key=lambda e: (_score(e)[0], _score(e)[1],
                                            -_secs(str(e.get("start")))))
            out.append({"pool": pid, "kind": kind, "role": role, "event": worst,
                        "events": [{"pod": e.get("pod"), "engine": e.get("engine"),
                                    "start": e["start"], "end": e["end"], "scope": e.get("scope")}
                                   for e in evs]})
    return out


def _dur(minutes: float) -> str:
    return "30 s" if minutes < 1 else f"{round(minutes * 2) / 2:g} min"


def _span_min(p: Mapping[str, Any]) -> float:
    return (_secs(p["end"]) - _secs(p["start"])) / 60.0


def event_text(ev: Mapping[str, Any], more: int = 0) -> str:
    """The event in plain words, as in the flag."""
    who = ev.get("pod") or "the router"
    if ev.get("engine"):
        who = f"{who} (engine {ev['engine']})"
    signs = ev.get("signs") or []
    router = [p for p in signs if p["sign"] == "router"]
    own = [p for p in signs if p["sign"] != "router"]
    role = ev.get("role") or "unknown"
    if ev["kind"] == "restart":
        how = next((p.get("how") for p in own if p["sign"] == "restart"), None)
        text = (f"{who} restarted at {ev['start'][:5]} UTC with no stall before it"
                + (f" ({how})" if how else "") + ".")
    elif ev["kind"] == "stall":
        parts = []
        for p in own:
            if p["sign"] == "no_progress":
                d = p.get("detail") or ""
                lead = d.split(",")[0] if d else "requests held"
                parts.append(f"{_dur(_span_min(p))} with {lead} and no tokens"
                             + (" (metrics frozen)" if p.get("frozen") else ""))
            elif p["sign"] == "metrics_gap":
                parts.append("its metrics stopped for good" if p.get("for_good")
                             else f"{_dur(_span_min(p))} with no metrics")
            elif p["sign"] == "restart":
                how = p.get("how") or ""
                parts.append("a restart" + (f" ({how})" if how.startswith("replaced") else ""))
        text = (f"{who} stalled {ev['start'][:5]} to {ev['end'][:5]} UTC: "
                + ", then ".join(parts) + ".")
    else:
        text = (f"{who}: a single sign {ev['start'][:5]} to {ev['end'][:5]} UTC ("
                + "; ".join(p.get("detail") or p["sign"] for p in signs) + ").")
        return text
    if router:
        words = set()
        for p in router:
            d = p.get("detail") or ""
            if "errors" in d:
                words.add("router errors rose")
            if "ready" in d:
                words.add("the router saw fewer ready servers")
            if "stale" in d:
                words.add("the router marked servers stale")
        text += " " + " and ".join(sorted(words)).capitalize() + " at the same time."
    if ev.get("scope") == "pool":
        text += (f" Half or more of the {role} servers had no progress at the same time, so "
                 "the cause may be shared (the router, the network or a KV transfer).")
    if ev.get("context", {}).get("rollout"):
        text += " It was during a rollout."
    if ev.get("open_end"):
        text += " It was still going at the end of the stored day."
    if more:
        noun = "stall" if ev["kind"] == "stall" else "restart"
        text += f" {more} more {noun}{'s' if more > 1 else ''} on {role} pods today."
    return text


def fire_text(hit: Mapping[str, Any]) -> str:
    return event_text(hit["event"], more=len(hit["events"]) - 1)


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = path_for(workspace, snap_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/stalls.json, then the snapshot's file list. Unchanged content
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
    """(the day's result, whether it was checked now). A day with a result
    keeps it unless `redo`, or unless stalls.yaml changed."""
    old = read(workspace, snap_id)
    config, digest = load_config(workspace)
    if old is not None and not redo and (old.get("config") or {}).get("sha256") == digest:
        return old, False
    if not (Path(workspace) / "snapshots" / snap_id / "verdict" / "summary.json").is_file():
        raise StallError(f"{snap_id} has no verdict of record yet")
    doc = check_day(workspace, snap_id, cluster=cluster, config=config, digest=digest)
    write(workspace, doc)
    return doc, True


def count_words(p: Mapping[str, Any]) -> str:
    c = p.get("counts") or {}
    def n(k: int, one: str) -> str:
        return f"{k} {one}{'s' if k != 1 else ''}"
    return (f"{n(c.get('stall', 0), 'stall')}, {n(c.get('restart', 0), 'restart')}, "
            f"{n(c.get('single sign', 0), 'single sign')}")


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    hits = fires(doc)
    for pid, p in sorted((doc.get("pools") or {}).items()):
        if p.get("result") == "not known":
            out.append(f"{pid}: not known ({p.get('why')})")
            continue
        mine = [h for h in hits if h["pool"] == pid]
        servers = ", ".join(f"{n} {r}" for r, n in (p.get("servers") or {}).items())
        out.append(f"{pid}: {count_words(p)}; {len(mine)} stall flag(s); servers {servers}")
        out += [f"{pid}   {fire_text(h)}" for h in mine]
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
    except StallError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Stall check for {args.day}"
          + ("" if ran else " (already checked; --redo to check again)") + ":")
    for line in lines(doc):
        print(f"  {line}")
    return 0


CLIP_COLUMNS = (("running", "run"), ("waiting", "wait"), ("generation_tokens", "gen"),
                ("prompt_tokens", "prompt"), ("up", "up"), ("peers_median_tokens", "peers"),
                ("router_errors", "rerr"), ("ready_endpoints", "ready"))


def clip_table(clip: Mapping[str, Any]) -> list[str]:
    rows = clip.get("rows") or {}
    cols = [(k, h) for k, h in CLIP_COLUMNS if k in rows]
    if not cols:
        return ["(no rows)"]
    out = ["time      " + " ".join(f"{h:>7}" for _k, h in cols)]
    for n in range(int(clip.get("steps") or 0)):
        t = st.at(int(clip["first_step"]) + n)
        vals = []
        for k, _h in cols:
            v = rows[k][n]
            vals.append(f"{'-' if v is None else format(v, 'g'):>7}")
        out.append(f"{t}  " + " ".join(vals))
    return out


def dropped_lines(p: Mapping[str, Any]) -> list[str]:
    """One line per pod the peer group left out for low scrape coverage."""
    out = []
    for d in p.get("peer_group_dropped") or []:
        evs = ", ".join(f"{e['kind']} {e['start'][:5]} to {e['end'][:5]}" for e in d["events"])
        out.append(f"the peer group left {d['pod']} out (low scrape coverage); stall check: "
                   + (evs or "no stall sign found for it"))
    return out


def show_lines(doc: Mapping[str, Any], pool: Optional[str] = None) -> list[str]:
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        if pool and pid != pool:
            continue
        if p.get("result") == "not known":
            out.append(f"{pid}: not known ({p.get('why')})")
            continue
        out.append(f"{pid}: {count_words(p)}")
        for k, v in sorted((p.get("signs_known") or {}).items()):
            out.append(f"  {k}: {v if isinstance(v, str) else 'not known: ' + v['not known']}")
        out += [f"  {x}" for x in dropped_lines(p)]
        for ev in (p.get("events") or []) + (p.get("single_signs") or []):
            out.append("")
            out.append(f"  [{ev['kind']}] {event_text(ev)}"
                       + ("" if ev.get("flag") or ev["kind"] == "single sign"
                          else f" No flag: {ev.get('why_no_flag')}"))
            for sg in ev.get("signs") or []:
                when = (f"at {sg['at']}" if "at" in sg else f"{sg['start']} to {sg['end']}")
                out.append(f"    {sg['sign']} {when}: {sg.get('detail') or sg.get('how') or ''}")
            clip = ev.get("clip") or {}
            if "rows" in clip:
                out += ["    " + x for x in clip_table(clip)]
            elif clip:
                out.append(f"    clip: not known: {clip.get('not known')}")
            for src in ev.get("sources") or []:
                if "not collected" in src:
                    out.append(f"    {src['what']}: not collected: {src['not collected']}")
                elif src.get("files") is not None:
                    out.append(f"    {src['what']}: {len(src['files'])} file(s)")
                else:
                    out.append(f"    {src['what']}: {src.get('path')}")
    return out


def _cmd_show(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    doc = read(ws, args.day)
    if doc is None:
        print(f"STOPPED: {args.day} has no stall check yet (ascender stalls check --day "
              f"{args.day})")
        return 1
    for line in show_lines(doc, args.pool):
        print(line)
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("stalls", help="the stall check: vLLM servers that hung while holding "
                                      "requests (offline)")
    sub = p.add_subparsers(dest="stalls_command", required=True)
    c = sub.add_parser("check", help="check one day for stalls and write verdict/stalls.json")
    c.add_argument("--workspace", default=None)
    c.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    c.add_argument("--redo", action="store_true", help="check again even if checked before")
    c.set_defaults(func=_cmd_check)
    s = sub.add_parser("show", help="print a checked day's stalls, their signs and clips")
    s.add_argument("--workspace", default=None)
    s.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    s.add_argument("--pool", default=None, help="only this pool")
    s.set_defaults(func=_cmd_show)
