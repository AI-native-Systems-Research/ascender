"""The router check: which router served each pool at each 30 s step, and
how each takeover went.

A router is one EPP pod, grouped under its EPP (the label that tells EPPs
apart: `app_kubernetes_io_name`, or the scrape job for an EPP with no app
label). In an HA pool several routers wait and one serves; a takeover is
the serving router changing. Offline, per pool per day, from the stored
snapshot only. It writes `verdict/routers.json` (schema `routers/1`) and
runs in the tick after the tier check.

Two layers:

    shared      `timeline(series, day, namespace, label, epps, window)` and
                `classify(timeline)`: each EPP's share of the requests per
                window, and whether the EPPs serve together, hand over once,
                or one serves throughout. Shared with the active-active check
                (monitoring-gaps item 3).
    takeovers   the per-pod router timeline at 30 s and the judging of each
                takeover (monitoring-gaps item 2), below.

a. The routers. The pool's EPPs are those the day's traffic check mapped
   to it, its declared routers (`active` and `spare`) and the EPPs in use.
   Each InferencePool of a pool with several is its own group, like the
   traffic check's `_by_inference_pool`. A series with no `pod` label is
   judged at the EPP level, and the result says so.

b. Serving per step, from `llm_d_epp_request_total` at 30 s by EPP and pod:
       serving    one router's count went up
       both       two or more routers' counts went up
       idle       no router counted a request, and fewer than
                  `min_expected` were expected over the quiet stretch (from
                  the rate in the `expected_from` before it); the last
                  serving router is carried on
       none       no router counted a request, but at least `min_expected`
                  were expected
       not known  a router's series has a gap at that step (never read as
                  zero), or no router reported at all (the day's last step,
                  a capture that ends early)

c. Takeovers. From A to B when B starts serving and A does not serve again
   within `handoff_steps` (default 4 steps, 2 minutes). Up to
   `handoff_steps` of `both` around the switch is a normal handoff. The
   time is B's first serving step. Kinds: `other-epp` (A and B are of
   different EPPs), `new-pod` (B's pod first shows up that day: a restart
   or a rollout), `other-pod` (same EPP, both pods there before). A
   takeover at midnight is found against the day before's last serving
   router, from that day's routers.json. When the day's build info
   (llm_d_epp_info, newest day only) shows another build on the new router,
   a rollout is named as the likely cause; a back-filled day has no build
   info, so its cause is "not collected".

d. Judging each takeover; each check is ok, flag or not known:
       gap        steps of `none` between A's last and B's first serving
                  step; flags at `gap` (60 s) or more while traffic was
                  expected. The vLLM servers' own counters say whether the
                  gateway sent traffic around the router (fail-open) or
                  traffic stopped.
       errors     the error share from `request_error_total` /
                  `request_total` from `errors_before` before to
                  `errors_after` after; flags at `errors_ratio` times the
                  rest of the day and at least `errors_min` errors. With an
                  error goal in objective.yaml, over the goal's allowed
                  share instead.
       latency    the user side's streaming TTFT p95 (ascender/epp_twins.py)
                  in the `latency_window` after against the one before;
                  flags at `latency_ratio` times slower with at least
                  `latency_min_requests` on each side. With a TTFT goal,
                  over its target and slower than before instead.
       ready      B's `ready_endpoints` at its first serving step against
                  A's last value (and the pool's expected_servers); flags
                  when B saw fewer servers ready.
       recovery   the time until the request rate is back to
                  `recovery_rate` of before and the TTFT p95 within
                  `recovery_ttft` of before (and the prefix cache's hit
                  share within `recovery_prefix`, when stored); flags when
                  not back within `recovery_within`, or not by the end of
                  the day. A rate that stays low is "not known: traffic
                  stayed low" (the clients may have gone), never a flag.
   A takeover is `clean` (no flag), `rough` (one or more) or `not known`
   (an input is missing). It never reads clean because data was missing.

e. The day, per pool: `flapping` (3 or more takeovers in one hour: one
   flag), `both-serving` (more than `handoff_steps` of `both` in a row; it
   suggests `epp_mode: active-active` when it lasts most of the day), and
   `standby` (each waiting router: in the metrics, the pods or neither; its
   build against the serving one's; the servers it sees ready). It flags
   `no-standby` only when the pool had a standby on the day before and has
   none now. A waiting pod seen only in the pod list is normal when waiting
   pods are not scraped: reported, never flagged.

The mode: `epp_mode` from cluster.yaml (one, failover or active-active;
"one" when not declared), and the mode the stored days show (inferred and
reported each day; a difference is said, never written to cluster.yaml).
An active-active pool, declared or shown 3 days in a row, gets its timeline
and standby report only: routers serving together is normal there. A day
whose routers' traffic was not read (or not stored) is skipped, not a break
in the row: it is no evidence either way (owner, issue #192).

Flags (`ascender/signals.py`, source `routers`, watch-only until the owner
turns it on): one per kind + pool + cluster; router and pod names are in
the evidence only, so one cause stays one flag across rollouts.

What waits for the owner's go: the per-router recording group (request,
error and ready counts per router pod, summed over fairness_id). Until then
the check reads only what is already stored; a check whose data is not
stored is "not known", never clean.

Settings, per pool, in the workspace's `routers.yaml` (all optional,
judgment calls, not targets):

    defaults: {handoff_steps: 4, gap: 60s, errors_ratio: 2, ...}
    pools:
      <pool>: {min_expected: 20, ...}

Same input, same output: no clock time, sorted output, rounded figures.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import yaml

from ascender import steps, windows as wr
from detectors.core import scope
from detectors.core import cli_args

SCHEMA = "routers/1"
FILE = "routers.json"
CONFIG = "routers.yaml"
STEP = "30s"
STEPS = wr.DAY_S // wr.STEP_S
EPP_LABEL = "app_kubernetes_io_name"
POD = "pod"
_ROUND = 6

REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
ERRORS = ("llm_d_epp_request_error_total", "inference_objective_request_error_total")
READY = ("llm_d_epp_ready_endpoints", "inference_pool_ready_pods")
TTFT = "llm_d_epp_request_ttft_seconds"
PREFIX_CACHED = "llm_d_epp_prefix_predicted_cached_tokens_sum"
PREFIX_PROMPT = "llm_d_epp_prefix_prompt_tokens_sum"
VLLM_SUCCESS = "vllm:request_success_total"
VLLM_RUNNING = "vllm:num_requests_running"
#: What this check reads raw from a stored day, name -> the label that scopes
#: it to a namespace. The recorder exports these for every pool
#: (ascender/recorder/rawdata.py check_metrics). Not TTFT: its histogram is
#: saved summed over fairness_id (ascender/recorder/summed.py), never raw.
RAW_INPUTS: dict[str, str] = {name: "namespace" for name in (
    *REQUESTS, *ERRORS, *READY, PREFIX_CACHED, PREFIX_PROMPT, VLLM_SUCCESS, VLLM_RUNNING)}

#: The flag kinds, in the order they are reported.
KINDS = ("gap", "errors", "latency", "ready", "recovery", "flapping", "both-serving",
         "no-standby")
TAKEOVER_CHECKS = ("gap", "errors", "latency", "ready", "recovery")
#: Lengths are written like "60s", "5m", "10m" (a whole number of 30 s steps).
LENGTHS = ("gap", "errors_before", "errors_after", "latency_window", "recovery_within",
           "expected_from")
DEFAULTS: dict[str, Any] = {
    "handoff_steps": 4, "min_expected": 10, "gap": "60s",
    "errors_before": "5m", "errors_after": "10m", "errors_ratio": 2.0, "errors_min": 20,
    "latency_window": "10m", "latency_ratio": 1.5, "latency_min_requests": 100,
    "recovery_within": "10m", "recovery_rate": 0.9, "recovery_ttft": 1.2,
    "recovery_prefix": 0.1, "flapping": 3, "expected_from": "10m",
}
_WHOLE = ("handoff_steps", "min_expected", "errors_min", "latency_min_requests", "flapping")
_SHARE = ("recovery_rate", "recovery_prefix")
#: Days the mode is inferred from (the day itself and the stored days before).
MODE_DAYS = 7
#: Days in a row of routers serving together before a pool not declared
#: active-active is treated as one (the change pick-up's QUIET_DAYS).
TOGETHER_DAYS = 3
#: Of the steps with a router serving, the share with two or more serving
#: that counts as "most of the day".
MOST_OF_DAY = 0.5
#: Steps of the recovery scan's window and its stride.
RECOVERY_WINDOW_STEPS = 4
RECOVERY_STRIDE_STEPS = 2
RECOVERY_MIN_TTFT_REQUESTS = 20

SERVING, BOTH, IDLE, NONE, NOT_KNOWN = "serving", "both", "idle", "none", "not known"
#: The shared timeline's classes (item 3).
TOGETHER, HANDOVER, ONE = "together", "handover", "one"
CLASSES = (TOGETHER, HANDOVER, ONE, NOT_KNOWN)
DEFAULT_WINDOW = "1h"
MIN_SHARE = 0.05
MIN_WINDOWS = 0.8
_QUIET = "quiet"
_LEN = re.compile(r"^\s*(\d+)\s*(s|m|h)\s*$")
_UNIT_S = {"s": 1, "m": 60, "h": 3600}
NOT_RECORDED = ("the per-router recording group is not built yet (it waits on the owner's "
                "go), so only data already stored is read")


class RouterError(ValueError):
    pass


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


def _nk(why: str) -> dict[str, Any]:
    return {"result": NOT_KNOWN, "why": why}


def _hms(step: int) -> str:
    s = max(0, int(step)) * wr.STEP_S
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def _first_stored(series: wr.Series, names: Sequence[str], suffix: str = "") -> Optional[str]:
    for n in names:
        if series.files(n + suffix):
            return n
    return None


def router_id(epp: str, pod: str) -> str:
    """One router: `<epp>/<pod>`, or the EPP alone when its series carry no pod."""
    return f"{epp}/{pod}" if pod else epp


def epp_of(router: str) -> str:
    return router.split("/", 1)[0]


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #


def length_steps(text: Any, where: str = "length") -> int:
    """'60s', '5m', '1h' as a whole number of 30 s steps."""
    m = _LEN.match(str(text))
    if not m:
        raise RouterError(f"{where}: {text!r} is not a length like '60s', '5m' or '10m'")
    s = int(m.group(1)) * _UNIT_S[m.group(2)]
    if s <= 0 or s % wr.STEP_S:
        raise RouterError(f"{where}: {text!r} must be a whole number of {wr.STEP_S} s steps")
    return s // wr.STEP_S


def _check(where: str, s: Mapping[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in s.items():
        if k not in DEFAULTS:
            raise RouterError(f"{where}.{k}: not a setting (one of {', '.join(sorted(DEFAULTS))})")
        if k in LENGTHS:
            length_steps(v, f"{where}.{k}")
            out[k] = str(v).strip()
        elif k in _WHOLE:
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise RouterError(f"{where}.{k}: a whole number, 1 or more")
            out[k] = v
        elif k in _SHARE:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
                raise RouterError(f"{where}.{k}: a share above 0 and at most 1, like 0.9")
            out[k] = float(v)
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 1:
                raise RouterError(f"{where}.{k}: a ratio above 1, like 1.5")
            out[k] = float(v)
    return out


def settings_doc(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise RouterError(f"{CONFIG} must be a mapping (defaults:, pools:)")
    pools = doc.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise RouterError(f"{CONFIG}: pools must be a mapping of pool id to its settings")
    base = dict(DEFAULTS, **_check(f"{CONFIG}: defaults", doc.get("defaults") or {}))
    return {"defaults": base,
            "pools": {str(pid): dict(base, **_check(f"{CONFIG}: pools.{pid}", p or {}))
                      for pid, p in sorted(pools.items())}}


def load_config(workspace: Path) -> tuple[dict[str, Any], Optional[str]]:
    """({"defaults": {...}, "pools": {pool: {...}}}, sha256 of routers.yaml or None)."""
    p = Path(workspace) / CONFIG
    if not p.is_file():
        return settings_doc({}), None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        # A typo in a hand-edited file stops this check only, not the tick
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise RouterError(f"{CONFIG} is not valid YAML{line}") from None
    return settings_doc(doc), hashlib.sha256(p.read_bytes()).hexdigest()


def pool_settings(config: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    return dict((config.get("pools") or {}).get(pool_id) or config.get("defaults") or DEFAULTS)


# --------------------------------------------------------------------------- #
# Shared with item 3 (active-active routers): each EPP's share per window
# --------------------------------------------------------------------------- #
#
# timeline(series, day, namespace, label, epps, window="1h") -> Timeline
#     {window start (UTC, ISO): {epp: share, or None when not known}}, from
#     llm_d_epp_request_total. Missing is never zero: no raw data, or a gap in
#     a window, is "not known"; an EPP with no series that day is `absent`.
# classify(timeline, min_share=0.05, min_windows=0.8) -> {"class", ...}
#     together | handover | one | not known (with the reason).
# pool_day(...) runs both for one pool on one stored day, inside each
# InferencePool's own routers, from the day's traffic check.


def _epp_keep(namespace: str, label: str, epps: Iterable[str]):
    want = set(epps)

    def keep(lab: Mapping[str, str]) -> bool:
        return lab.get("namespace") in (None, namespace) and lab.get(label) in want
    return keep


class Timeline(dict):
    """{window start (UTC, ISO): {epp: share, or None when not known}}.

    why       None, or why the whole day is not known
    requests  {window start: {epp: requests}} (None when not known)
    absent    the EPPs asked for that have no series that day
    gaps      {window start: why that window is not known}
    """

    def __init__(self, *args: Any, why: Optional[str] = None, metric: Optional[str] = None,
                 window: str = DEFAULT_WINDOW, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.why = why
        self.metric = metric
        self.window = window
        self.requests: dict[str, dict[str, Optional[float]]] = {}
        self.absent: list[str] = []
        self.gaps: dict[str, str] = {}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _metric(series: wr.Series) -> Optional[str]:
    for n in REQUESTS:
        if series.files(n):
            return n
    return None


def _merge_readings(readings: Sequence[wr.Reading]) -> wr.Reading:
    """One router's reading in one window from its pods' readings, as one
    group of several series reads (windows.counter_table): a gap when any
    pod has one, no points when no pod has any, else the sum of the pods'
    known values."""
    first = readings[0]
    gap = next((r for r in readings if r.missing == wr.GAP), None)
    if gap is not None:
        return gap
    known = [r for r in readings if r.known]
    if not known:
        return first
    return wr.Reading(first.start, first.end, float(sum(r.value for r in known)))


def _by_router(t: wr.Table, owner: Mapping[str, str]) -> dict[str, tuple[wr.Reading, ...]]:
    """A table grouped by pod, as {router: readings}: each router's pods
    added together, window by window."""
    pods_of: dict[str, list[tuple[wr.Reading, ...]]] = {}
    for (pod,), row in sorted(t.groups.items()):
        pods_of.setdefault(owner[pod], []).append(row)
    return {e: tuple(_merge_readings([row[i] for row in rows]) for i in range(len(t.windows)))
            for e, rows in pods_of.items()}


def timeline(series: wr.Series, day: str, namespace: str, label: str, epps: Iterable[str],
             window: str = DEFAULT_WINDOW, *,
             pods: Optional[Mapping[str, Iterable[str]]] = None) -> Timeline:
    """Each EPP's share of the listed EPPs' requests in each window of the
    day (see the module doc).

    `pods`: {router: its pods}, for routers told apart by their pods (a
    pods-form day): the series are read by `pod` and each router's pods
    added together; `label` is not used. A router with no pod listed reads
    as absent."""
    wanted = sorted({str(e) for e in epps if e})
    metric = _metric(series)
    if metric is None:
        return Timeline(why=f"no raw data for {REQUESTS[0]} in the snapshot "
                            f"(series/{REQUESTS[0]})", window=window)
    if not wanted:
        return Timeline(why="no router to read", metric=metric, window=window)

    if pods is not None:
        owner = {str(p): e for e in wanted for p in pods.get(e) or ()}

        def keep(lab: Mapping[str, str]) -> bool:
            return lab.get("namespace") in (None, namespace) and lab.get(POD) in owner

        t = wr.counter_table(series, metric, day, window, by=(POD,), keep=keep)
        if not t.known:
            return Timeline(why=t.why, metric=metric, window=window)
        rows = _by_router(t, owner)
    else:
        def keep(lab: Mapping[str, str]) -> bool:
            return lab.get("namespace") in (None, namespace) and lab.get(label) in wanted

        t = wr.counter_table(series, metric, day, window, by=(label,), keep=keep)
        if not t.known:
            return Timeline(why=t.why, metric=metric, window=window)
        rows = {g[0]: row for g, row in t.groups.items()}
    present = sorted(rows)
    out = Timeline(metric=metric, window=window)
    out.absent = [e for e in wanted if e not in present]
    for i, (s, _e) in enumerate(t.windows):
        start = _iso(s)
        rs = {e: rows[e][i] for e in present}
        gap = next((r.why for r in rs.values() if r.missing == wr.GAP), None)
        if gap or all(not r.known for r in rs.values()):
            out[start] = {e: None for e in present}
            out.requests[start] = {e: None for e in present}
            out.gaps[start] = gap or "no router's series has a point in this window"
            continue
        counts = {e: (float(r.value) if r.known else 0.0) for e, r in rs.items()}
        total = sum(counts.values())
        out.requests[start] = counts
        out[start] = {e: (c / total if total > 0 else 0.0) for e, c in counts.items()}
    return out


def _top(shares: Mapping[str, float]) -> str:
    return max(shares, key=lambda e: (shares[e], e))


def classify(tl: Mapping[str, Mapping[str, Optional[float]]], min_share: float = MIN_SHARE,
             min_windows: float = MIN_WINDOWS) -> dict[str, Any]:
    """together, handover, one or not known, with the reason and figures
    (see the module doc)."""
    why = getattr(tl, "why", None)
    base: dict[str, Any] = {"min_share": min_share, "min_windows": min_windows,
                            "window": getattr(tl, "window", DEFAULT_WINDOW)}
    if why:
        return dict(base, **{"class": NOT_KNOWN, "why": why})
    busy: list[tuple[str, Mapping[str, float]]] = []
    unknown: list[str] = []
    for start in sorted(tl):
        shares = tl[start]
        if any(v is None for v in shares.values()):
            unknown.append(start)
        elif sum(shares.values()) > 0:
            busy.append((start, shares))     # type: ignore[arg-type]
    base.update(windows=len(busy), unknown_windows=len(unknown))
    if not busy:
        return dict(base, **{"class": NOT_KNOWN,
                             "why": (f"the routers' traffic is not known in {len(unknown)} "
                                     "window(s) and no other window had traffic") if unknown
                             else "no router carried traffic in any window"})
    both = [(s, sh) for s, sh in busy if sum(1 for v in sh.values() if v >= min_share) >= 2]
    base["together_windows"] = len(both)
    need = min_windows * (len(busy) + len(unknown))
    if both and len(both) >= need:
        epps = sorted({e for _s, sh in both for e, v in sh.items() if v >= min_share})
        mean = {e: sum(sh.get(e, 0.0) for _s, sh in busy) / len(busy) for e in epps}
        return dict(base, **{
            "class": TOGETHER, "epps": epps, "mean_shares": mean,
            "why": f"{' + '.join(epps)} each carried at least {min_share:.0%} of the traffic "
                   f"in {len(both)} of {len(busy) + len(unknown)} window(s)"})
    tops = [(s, _top(sh)) for s, sh in busy]
    runs: list[tuple[str, str]] = []          # (first window, serving EPP)
    for s, e in tops:
        if not runs or runs[-1][1] != e:
            runs.append((s, e))
    note = (f"; {len(unknown)} window(s) not known" if unknown else "")
    if len(runs) == 1:
        return dict(base, **{"class": ONE, "serving": runs[0][1], "epps": [runs[0][1]],
                             "why": f"{runs[0][1]} served throughout{note}"})
    if len(runs) == 2:
        (_s0, a), (at, b) = runs
        hidden = [u for u in unknown if u < at and u > max(s for s, e in tops if e == a)]
        return dict(base, **{"class": HANDOVER, "from": a, "to": b, "at": at,
                             "epps": [a, b], "at_known": not hidden,
                             "why": f"{a} served until {b} took over in the window from {at}"
                                    + (" (the windows just before are not known, so it may "
                                       "have been earlier)" if hidden else "") + note})
    return dict(base, **{"class": NOT_KNOWN, "changes": [{"at": s, "to": e} for s, e in runs[1:]],
                         "epps": sorted({e for _s, e in runs}),
                         "why": f"the serving router changed {len(runs) - 1} times "
                                f"({', '.join(f'{e} from {s}' for s, e in runs)}), so it is "
                                "neither one router, one handover nor routers serving "
                                "together"})


# --------------------------------------------------------------------------- #
# One pool on one stored day
# --------------------------------------------------------------------------- #


def summary(ws: Path, day: str) -> dict[str, Any]:
    p = Path(ws) / "snapshots" / day / "verdict" / "summary.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def groups_of(s: Mapping[str, Any], pool_id: str) -> dict[str, list[str]]:
    """{InferencePool label: the pool's EPP names that report it}, from the
    day's traffic check (each InferencePool's routers are judged on their
    own). EPPs with no app label (shown as namespace/...) are left out."""
    tr = ((s.get("cluster_checks") or {}).get("traffic") or {})
    rows = (tr.get("cluster") or {}).get("epps") or []
    block = (tr.get("pools") or {}).get(pool_id) or {}
    names = {str(n) for n in (block.get("shares") or {})} | {str(n) for n in
                                                             block.get("epps") or []}
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for r in rows:
        name = str(r.get("name") or "")
        if r.get("pool") != pool_id or not name:
            continue
        label = " + ".join(sorted(r.get("inference_pools") or [])) or "(none reported)"
        out.setdefault(label, []).append(name)
        seen.add(name)
    rest = sorted(n for n in names if n not in seen and "/" not in n)
    if rest:
        out.setdefault("(none reported)" if out else "", []).extend(rest)
    return {k: sorted(set(v)) for k, v in sorted(out.items())}


def router_pods(block: Mapping[str, Any]) -> Optional[dict[str, list[str]]]:
    """{router: its pods} when a pool's traffic block (pods form) tells its
    routers apart by their pods (epp_selector form "pods"), else None: the
    routers go by their app label, or the block is a legacy one."""
    if block.get("form") != "pods" or (block.get("epp_selector") or {}).get("form") != "pods":
        return None
    return {str(name): [str(p) for p in r.get("pods") or []]
            for name, r in (block.get("routers") or {}).items()}


def pool_day(ws: Path, day: str, pool_id: str, namespace: str, *,
             series: Optional[wr.Series] = None, window: str = DEFAULT_WINDOW,
             min_share: float = MIN_SHARE, min_windows: float = MIN_WINDOWS,
             with_timeline: bool = False) -> dict[str, Any]:
    """The routers' class for one pool on one stored day: per InferencePool
    group with two or more routers, and for the pool ("class", "epps",
    "groups", "why"). A group with one router is "one"."""
    s = summary(ws, day)
    block = (((s.get("cluster_checks") or {}).get("traffic") or {}).get("pools") or {}) \
        .get(pool_id) or {}
    out: dict[str, Any] = {"pool_id": pool_id, "day": day, "mode": block.get("mode") or "one",
                           "traffic_status": block.get("status"), "groups": {}}
    if not s:
        return dict(out, **{"class": NOT_KNOWN, "why": f"no verdict of record for {day}"})
    pods = router_pods(block)
    if block.get("epp_match") and pods is None:
        return dict(out, **{"class": NOT_KNOWN,
                            "why": "the pool's router is told apart by its job, not by name; "
                                   "its routers cannot be split by name"})
    series = series or wr.Series(Path(ws) / "snapshots" / day)
    groups = groups_of(s, pool_id)
    results: dict[str, dict[str, Any]] = {}
    for label, names in groups.items():
        if len(names) < 2:
            results[label] = {"class": ONE, "epps": names, "serving": names[0] if names else None,
                              "why": "one router" if names else "no router"}
            continue
        tl = timeline(series, day, namespace, EPP_LABEL, names, window=window, pods=pods)
        r = classify(tl, min_share=min_share, min_windows=min_windows)
        if tl.absent:
            r["absent"] = list(tl.absent)
        if with_timeline:
            r["timeline"] = dict(tl)
            r["requests"] = dict(tl.requests)
        results[label] = r
    out["groups"] = results
    if not results:
        return dict(out, **{"class": NOT_KNOWN, "why": "the traffic check names no router "
                                                        "for this pool"})
    classes = {r["class"] for r in results.values()}
    if NOT_KNOWN in classes:
        bad = next(r for r in results.values() if r["class"] == NOT_KNOWN)
        return dict(out, **{"class": NOT_KNOWN, "why": bad["why"]})
    if HANDOVER in classes:
        h = next(r for r in results.values() if r["class"] == HANDOVER)
        return dict(out, **{"class": HANDOVER, "from": h["from"], "to": h["to"], "at": h["at"],
                            "epps": h["epps"], "why": h["why"]})
    if TOGETHER in classes:
        epps = sorted({e for r in results.values() if r["class"] == TOGETHER
                       for e in r["epps"]})
        return dict(out, **{"class": TOGETHER, "epps": epps,
                            "why": "; ".join(r["why"] for r in results.values()
                                             if r["class"] == TOGETHER)})
    return dict(out, **{"class": ONE, "epps": sorted({e for r in results.values()
                                                      for e in r.get("epps") or []}),
                        "why": "; ".join(r["why"] for r in results.values())})


def wanted(block: Mapping[str, Any]) -> bool:
    """Is a pool's day worth a router timeline? A day whose traffic check
    found the pool's traffic split, or measured more than one EPP."""
    return block.get("status") == "mixed" or len(block.get("epps") or []) > 1


# --------------------------------------------------------------------------- #
# Words
# --------------------------------------------------------------------------- #


def _pct(x: Any) -> str:
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:.0f}%"


def share_line(block: Mapping[str, Any]) -> Optional[str]:
    """"Routers (active-active): epp-1 52%, epp-2 48%" for a traffic block
    that measured several EPPs, or an active-active one; None otherwise."""
    epps = [str(e) for e in block.get("epps") or []]
    mode = str(block.get("mode") or "one")
    if len(epps) < 2 and mode != "active-active":
        return None
    shares = block.get("shares") or {}
    parts = [f"{e} {_pct(shares.get(e))}" for e in sorted(epps, key=lambda e: (
        -(shares.get(e) or 0.0), e))]
    left = list((block.get("router_changes") or {}).get("left") or [])
    text = f"Routers ({mode}): " + (", ".join(parts) or "none carried traffic")
    if block.get("primary_epp") and mode != "active-active":
        text += f"; main router {block['primary_epp']}"
    if left:
        text += f"; no traffic: {', '.join(left)}"
    return text


def timeline_lines(res: Mapping[str, Any]) -> list[str]:
    """`ascender pool routers` output: the class, then each group's windows."""
    out = [f"pool {res['pool_id']} on {res['day']} (epp_mode {res.get('mode')}, traffic "
           f"{res.get('traffic_status') or 'not known'}): {res['class']}: {res.get('why')}"]
    for label, r in (res.get("groups") or {}).items():
        out.append(f"  InferencePool {label or '(one)'}: {r['class']}: {r.get('why')}")
        tl = r.get("timeline") or {}
        reqs = r.get("requests") or {}
        if r.get("absent"):
            out.append(f"    no series that day: {', '.join(r['absent'])}")
        for start in sorted(tl):
            shares = tl[start]
            if any(v is None for v in shares.values()):
                out.append(f"    {start[11:16]}  not known")
                continue
            cells = ", ".join(f"{e} {_pct(v)} ({(reqs.get(start) or {}).get(e) or 0:.0f})"
                              for e, v in sorted(shares.items()))
            out.append(f"    {start[11:16]}  {cells}")
    return out


def together_streak(days_back: Sequence[Optional[Mapping[str, Any]]]) -> tuple[int, list[str]]:
    """(stored days in a row, newest first, whose routers served together
    over the same EPPs, those EPPs). `days_back`: each day's pool_day
    result, newest first (None: not computed that day)."""
    n, epps = 0, []
    for r in days_back:
        if not r or r.get("class") != TOGETHER:
            break
        if n and list(r.get("epps") or []) != epps:
            break
        epps = list(r.get("epps") or [])
        n += 1
        if n >= TOGETHER_DAYS:
            break
    return n, epps



# --------------------------------------------------------------------------- #
# Reading the day per 30 s step
# --------------------------------------------------------------------------- #


def _gauge_steps(series: wr.Series, metric: str, day: str, by: Sequence[str], keep: Any
                 ) -> Optional[dict[tuple[str, ...], list[Optional[float]]]]:
    """{group: [value or None per step]}, the max over each group's series
    at a step; None when the metric is not stored. The shared step reader
    (ascender/steps.py) reads it, and maps a "vllm:" name to its folder."""
    if not series.files(steps.folder(metric)):
        return None
    return dict(steps.gauge_steps(series, metric, day, by, keep).groups)


@dataclass
class Group:
    """One InferencePool's routers on one day."""
    name: str
    epps: list[str]
    #: router -> per step: the count (float), None (no point: not there) or
    #: wr.GAP (a gap in its series)
    req: dict[str, list[Any]] = field(default_factory=dict)
    pods: bool = True
    states: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    #: per step: the requests all routers counted, None when not known
    total: list[Optional[float]] = field(default_factory=list)
    expected: dict[int, Optional[float]] = field(default_factory=dict)


def read_requests(series: wr.Series, day: str, namespace: str, label: str,
                  epps: Iterable[str]) -> tuple[Optional[str], dict[str, list[Any]], bool,
                                                Optional[str]]:
    """(metric, {router: [count, None or GAP per step]}, pods told apart, why not)."""
    epps = sorted(set(epps))
    metric = _first_stored(series, REQUESTS)
    if metric is None:
        return None, {}, False, (f"no raw data for {REQUESTS[0]} in the snapshot; "
                                 + NOT_RECORDED)
    t = wr.counter_table(series, metric, day, STEP, by=(label, POD),
                         keep=_epp_keep(namespace, label, epps))
    if not t.known:
        return metric, {}, False, t.why
    out: dict[str, list[Any]] = {}
    pods = any(g[1] for g in t.groups)
    for (e, pod), row in sorted(t.groups.items()):
        rid = router_id(e, pod if pods else "")
        vals = [r.value if r.known else (wr.GAP if r.missing == wr.GAP else None) for r in row]
        if rid in out:      # several series of one EPP with no pod label
            vals = [_add(a, b) for a, b in zip(out[rid], vals)]
        out[rid] = vals
    return metric, out, pods, None


def _add(a: Any, b: Any) -> Any:
    if a == wr.GAP or b == wr.GAP:
        return wr.GAP
    if a is None:
        return b
    if b is None:
        return a
    return a + b


def step_states(g: Group, s: Mapping[str, Any]) -> None:
    """Fill g.states (per step: state, routers) and g.total."""
    states: list[tuple[str, tuple[str, ...]]] = []
    total: list[Optional[float]] = []
    for i in range(STEPS):
        vals = {r: v[i] for r, v in g.req.items()}
        if any(v == wr.GAP for v in vals.values()):
            states.append((NOT_KNOWN, ()))
            total.append(None)
            continue
        present = {r: v for r, v in vals.items() if v is not None}
        if not present:
            states.append((NOT_KNOWN, ()))
            total.append(None)
            continue
        served = tuple(sorted(r for r, v in present.items() if v > 0))
        total.append(float(sum(max(v, 0.0) for v in present.values())))
        states.append((SERVING, served) if len(served) == 1 else (BOTH, served) if served
                      else (_QUIET, ()))
    g.total = total
    # quiet stretches: idle or none, from the rate before
    back = length_steps(s["expected_from"])
    i = 0
    while i < STEPS:
        if states[i][0] != _QUIET:
            i += 1
            continue
        j = i
        while j < STEPS and states[j][0] == _QUIET:
            j += 1
        before = [total[k] for k in range(max(0, i - back), i) if total[k] is not None]
        exp = (sum(before) / len(before)) * (j - i) if before else None
        g.expected[i] = _r(exp)
        st = NONE if exp is not None and exp >= s["min_expected"] else IDLE
        for k in range(i, j):
            states[k] = (st, ())
        i = j
    g.states = states


def served_at(g: Group, i: int) -> tuple[str, ...]:
    st, rs = g.states[i]
    return rs if st in (SERVING, BOTH) else ()


def runs(g: Group) -> list[dict[str, Any]]:
    """The timeline as runs: {state, routers, from, to, steps}; idle runs
    carry the last serving router on."""
    out: list[dict[str, Any]] = []
    last: Optional[str] = None
    for i, (st, rs) in enumerate(g.states):
        who = list(rs)
        if st == IDLE and last:
            who = [last]
        if st == SERVING:
            last = rs[0]
        key = (st, tuple(who))
        if out and (out[-1]["state"], tuple(out[-1]["routers"])) == key \
                and out[-1]["to_step"] == i:
            out[-1]["to_step"] = i + 1
            continue
        out.append({"state": st, "routers": who, "from_step": i, "to_step": i + 1})
    for r in out:
        r["from"], r["to"] = _hms(r["from_step"]), _hms(r["to_step"])
        r["steps"] = r["to_step"] - r["from_step"]
    return out


# --------------------------------------------------------------------------- #
# Takeovers
# --------------------------------------------------------------------------- #


def _pick(g: Group, i: int, among: Iterable[str]) -> str:
    return max(sorted(among), key=lambda r: (g.req[r][i] if isinstance(g.req[r][i], float)
                                             else 0.0))


def _first_present(g: Group, r: str) -> Optional[int]:
    for i, v in enumerate(g.req.get(r) or ()):
        if v is not None:
            return i
    return None


def find_takeovers(g: Group, handoff: int, before: Optional[str]
                   ) -> tuple[list[dict[str, Any]], Optional[str], Optional[int]]:
    """(takeovers, the router serving at the end, its last serving step).
    `before`: the router serving at the end of the day before, or None."""
    out: list[dict[str, Any]] = []
    cur, cur_last = before, (-1 if before else None)
    prev_to = -1
    for i in range(STEPS):
        here = served_at(g, i)
        if not here:
            continue
        if cur is None:
            cur, cur_last = (here[0] if len(here) == 1 else _pick(g, i, here)), i
            continue
        if cur in here:
            cur_last = i
            continue
        if any(cur in served_at(g, j) for j in range(i + 1, min(STEPS, i + 1 + handoff))):
            continue
        ahead = range(i, min(STEPS, i + 1 + 2 * handoff))
        cands = sorted({r for j in ahead for r in served_at(g, j)} - {cur})
        new = max(cands, key=lambda r: (sum(1 for j in ahead if r in served_at(g, j)),
                                        sum(g.req[r][j] for j in ahead
                                            if isinstance(g.req[r][j], float)), r)) \
            if len(cands) > 1 else (cands[0] if cands else here[0])
        # B's first step: the start of its run of serving steps up to here
        # (it may have served beside A in a handoff), never before the last
        # takeover. When B does not serve here (a third router served for a
        # moment), its first serving step ahead.
        if new in here:
            to_first = i
            while to_first - 1 > prev_to and new in served_at(g, to_first - 1):
                to_first -= 1
        else:
            to_first = next((j for j in ahead if new in served_at(g, j)), i)
        out.append(_takeover(g, cur, new, cur_last if cur_last is not None and cur_last >= 0
                             else None, to_first))
        prev_to, cur, cur_last = to_first, new, max(i, to_first)
    return out, cur, cur_last


def _takeover(g: Group, a: str, b: str, a_last: Optional[int], b_first: int
              ) -> dict[str, Any]:
    if epp_of(a) != epp_of(b):
        kind = "other-epp"
    else:
        fp = _first_present(g, b)
        kind = "new-pod" if fp is not None and fp > 0 else "other-pod"
    overlap = (sum(1 for j in range(b_first, a_last + 1) if len(served_at(g, j)) > 1)
               if a_last is not None and a_last >= b_first else 0)
    return {"from": a, "to": b, "kind": kind, "at": _hms(b_first), "at_step": b_first,
            "from_last": _hms(a_last) if a_last is not None else None,
            "from_last_step": a_last, "overlap_steps": overlap,
            "midnight": a_last is None}


# --------------------------------------------------------------------------- #
# Other series, per step, for the judging
# --------------------------------------------------------------------------- #


@dataclass
class Inputs:
    """What the judging reads besides the request counter, per group."""
    errors: Optional[list[Optional[float]]] = None
    errors_why: Optional[str] = None
    ttft: Optional[list[Optional[dict]]] = None
    ttft_why: Optional[str] = None
    ttft_side: list[str] = field(default_factory=list)
    ready: Optional[dict[str, list[Optional[float]]]] = None
    ready_why: Optional[str] = None
    prefix: Optional[tuple[list[Optional[float]], list[Optional[float]]]] = None
    prefix_why: Optional[str] = None
    vllm_success: Optional[list[Optional[float]]] = None
    vllm_running: Optional[list[Optional[float]]] = None
    vllm_why: Optional[str] = None


def _per_step_sum(series: wr.Series, metric: str, day: str, keep: Any, *, by=(),
                  present: Optional[list[Optional[float]]] = None, any_known: bool = False
                  ) -> tuple[Optional[list[Optional[float]]], Optional[str]]:
    """A counter's increase per step, summed over its kept series. A step
    with a gap is None, and so is a group with no point there, except:
    with `present` (the routers' request totals per step), where the
    routers reported (an error counter starts at a router's first error);
    with `any_known`, where another group has a point (a server pod that is
    not there adds nothing)."""
    if not series.files(metric):
        return None, f"no raw data for {metric} in the snapshot"
    t = wr.counter_table(series, metric, day, STEP, by=by, keep=keep)
    if not t.known:
        return None, t.why
    out: list[Optional[float]] = []
    for i in range(STEPS):
        v = 0.0
        for row in t.groups.values():
            r = row[i]
            if r.missing == wr.GAP:
                v = None
                break
            if r.known:
                v += float(r.value)
            elif any_known and any(x[i].known for x in t.groups.values()):
                continue
            elif present is None or present[i] is None:
                v = None
                break
        out.append(v)
    return out, None


def read_inputs(series: wr.Series, day: str, pool: scope.Pool, label: str, g: Group,
                user_side: list[str], server_label: Optional[Mapping[str, str]]) -> Inputs:
    inp = Inputs()
    keep = _epp_keep(pool.namespace, label, g.epps)
    em = _first_stored(series, ERRORS)
    if em is None:
        inp.errors_why = f"no raw data for {ERRORS[0]} in the snapshot; " + NOT_RECORDED
    else:
        inp.errors, inp.errors_why = _per_step_sum(series, em, day, keep, by=(label,),
                                                   present=g.total)
    # TTFT on the user side (streaming only, as the tier check reads it)
    if not series.files(TTFT + "_bucket"):
        inp.ttft_why = f"no {TTFT}_bucket stored"
    else:
        want = set(user_side)

        def tkeep(lab: Mapping[str, str]) -> bool:
            return (lab.get("namespace") in (None, pool.namespace) and lab.get(label) in want
                    and lab.get("streaming") in (None, "true"))
        t = wr.bucket_table(series, TTFT, day, STEP, by=(), keep=tkeep, max_step_s=math.inf)
        if not t.known:
            inp.ttft_why = t.why
        else:
            row = next(iter(t.groups.values()))
            inp.ttft = [r.value if r.known else None for r in row]
        inp.ttft_side = sorted(want)
    rm = _first_stored(series, READY)
    if rm is None:
        inp.ready_why = f"no raw data for {READY[0]} in the snapshot; " + NOT_RECORDED
    else:
        got = _gauge_steps(series, rm, day, (label, POD), keep)
        inp.ready = {router_id(e, pod if g.pods else ""): v for (e, pod), v in sorted(got.items())}
        if not inp.ready:
            inp.ready, inp.ready_why = None, f"none of {rm}'s series is the pool's routers'"
    if series.files(PREFIX_CACHED) and series.files(PREFIX_PROMPT):
        a, wa = _per_step_sum(series, PREFIX_CACHED, day, keep)
        b, wb = _per_step_sum(series, PREFIX_PROMPT, day, keep)
        if a is not None and b is not None:
            inp.prefix = (a, b)
        else:
            inp.prefix_why = wa or wb
    else:
        inp.prefix_why = "the prefix cache counters are not stored"
    vkeep = wr.in_namespace(pool.namespace, server_label)
    # The recorder writes "vllm:x" in series/vllm_x/ (recorder/rawdata.py).
    success = steps.folder(VLLM_SUCCESS)
    if series.files(success):
        inp.vllm_success, inp.vllm_why = _per_step_sum(series, success, day, vkeep,
                                                        by=("pod",), any_known=True)
    if series.files(steps.folder(VLLM_RUNNING)):
        got = _gauge_steps(series, VLLM_RUNNING, day, (), vkeep) or {}
        inp.vllm_running = got.get(()) if got else None
    if inp.vllm_success is None and inp.vllm_running is None:
        inp.vllm_why = inp.vllm_why or "the vLLM servers' request counters are not stored"
    return inp


# --------------------------------------------------------------------------- #
# Judging one takeover
# --------------------------------------------------------------------------- #


def _sum(vals: Sequence[Optional[float]], lo: int, hi: int) -> Optional[float]:
    lo, hi = max(0, lo), min(STEPS, hi)
    if hi <= lo:
        return None
    part = vals[lo:hi]
    if any(v is None for v in part):
        return None
    return float(sum(part))


def _buckets(ttft: Sequence[Optional[dict]], lo: int, hi: int
             ) -> tuple[Optional[float], Optional[float]]:
    """(p95, requests) over the steps, or (None, None) when a step is not known."""
    lo, hi = max(0, lo), min(STEPS, hi)
    if hi <= lo:
        return None, None
    part = ttft[lo:hi]
    if any(b is None for b in part):
        return None, None
    b, _d = wr.add_buckets(part)
    n = wr.requests(b) if b else 0.0
    return (wr.quantile(b, 0.95) if n else None), (n or 0.0)


def check_gap(g: Group, t: Mapping[str, Any], s: Mapping[str, Any], inp: Inputs,
              before_day: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    gap_steps = length_steps(s["gap"])
    b = t["at_step"]
    if t["midnight"]:
        lead = g.states[:b]
        if any(st == NOT_KNOWN for st, _ in lead):
            return _nk("a step before the first serving step of the day is not known")
        end = (before_day or {}).get("end") or {}
        if not end or end.get("tail_quiet_steps") is None:
            return _nk("how the day before ended is not known (no routers.json for it, or it "
                       "has no end)")
        steps = int(end["tail_quiet_steps"]) + 1 + len(lead)
        rate = end.get("tail_rate")
        out = {"steps": steps, "seconds": steps * wr.STEP_S,
               "note": "across midnight: the day before's last quiet steps, the step "
                       "23:59:30-00:00 (in no stored file) and this day's first"}
        if steps < gap_steps:
            return dict(out, result="ok")
        if rate is None or rate * steps < s["min_expected"]:
            return dict(out, result=NOT_KNOWN, why="too little traffic to tell")
        return dict(out, result="flag", expected=_r(rate * steps),
                    why=f"no router served for {steps * wr.STEP_S} s across midnight while "
                        "traffic was expected")
    a = t["from_last_step"]
    between = g.states[a + 1:b] if b > a + 1 else []
    if not between:
        return {"result": "ok", "steps": 0, "seconds": 0, "words": "no gap"}
    if any(st == NOT_KNOWN for st, _ in between):
        return _nk("a step between the two routers is not known (a gap in the data)")
    none = sum(1 for st, _ in between if st == NONE)
    out: dict[str, Any] = {"steps": len(between), "seconds": len(between) * wr.STEP_S,
                           "none_steps": none}
    if none:
        out["servers"] = _servers_during(inp, [k for k in range(a + 1, b)
                                               if g.states[k][0] == NONE])
    if none >= gap_steps:
        return dict(out, result="flag",
                    why=f"no router served for {none * wr.STEP_S} s while traffic was expected")
    if len(between) >= gap_steps:
        return dict(out, result=NOT_KNOWN, why="too little traffic to tell")
    return dict(out, result="ok")


def _servers_during(inp: Inputs, idx: list[int]) -> dict[str, Any]:
    """Did the vLLM servers still get requests while no router counted any?"""
    if not idx:
        return {"result": NOT_KNOWN, "why": "no step to read"}
    got, known = 0.0, False
    if inp.vllm_success is not None:
        vals = [inp.vllm_success[k] for k in idx]
        if all(v is not None for v in vals):
            got += sum(vals)
            known = True
    running = None
    if inp.vllm_running is not None:
        rv = [inp.vllm_running[k] for k in idx]
        if all(v is not None for v in rv):
            running = max(rv)
            known = True
    if not known:
        return {"result": NOT_KNOWN, "why": inp.vllm_why or "the vLLM servers' counters have "
                                                             "gaps in these steps"}
    if got > 0 or (running or 0) > 0:
        return {"result": "fail-open", "finished": _r(got), "running_max": _r(running),
                "words": "the servers kept getting requests while no router counted any: the "
                         "gateway sent traffic around the router"}
    return {"result": "stopped", "finished": _r(got), "running_max": _r(running),
            "words": "the servers got nothing: traffic stopped"}


def check_errors(g: Group, t: Mapping[str, Any], s: Mapping[str, Any], inp: Inputs,
                 goal: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if inp.errors is None:
        return _nk(inp.errors_why or "the error counter is not stored")
    b = t["at_step"]
    lo, hi = b - length_steps(s["errors_before"]), b + length_steps(s["errors_after"])
    req, err = _sum(g.total, lo, hi), _sum(inp.errors, lo, hi)
    if req is None or err is None:
        return _nk("a step around the takeover is not known (a gap in the data)")
    if req <= 0:
        return _nk("no requests around the takeover")
    rest_req = sum(v for k, v in enumerate(g.total) if not lo <= k < hi and v is not None
                   and inp.errors[k] is not None)
    rest_err = sum(inp.errors[k] for k, v in enumerate(g.total) if not lo <= k < hi
                   and v is not None and inp.errors[k] is not None)
    share = err / req
    rest = (rest_err / rest_req) if rest_req > 0 else None
    out = {"errors": _r(err), "requests": _r(req), "share": _r(share),
           "rest_of_day_share": _r(rest), "from": _hms(lo), "to": _hms(hi)}
    if goal is not None:
        out["goal"] = goal["goal"]
        out["allowed"] = _r(goal["allowed"])
        if err >= s["errors_min"] and share > goal["allowed"]:
            return dict(out, result="flag", why=f"error share {share:.2%} around the takeover, "
                                                f"over the goal's {goal['allowed']:.2%}")
        return dict(out, result="ok")
    if rest is None:
        return dict(out, result=NOT_KNOWN, why="no requests in the rest of the day to compare")
    if err >= s["errors_min"] and (rest == 0 or share >= s["errors_ratio"] * rest):
        return dict(out, result="flag",
                    why=f"error share {share:.2%} around the takeover against {rest:.2%} the rest "
                        "of the day")
    return dict(out, result="ok")


def check_latency(t: Mapping[str, Any], s: Mapping[str, Any], inp: Inputs,
                  goal: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if inp.ttft is None:
        return _nk(inp.ttft_why or "TTFT is not stored")
    b, w = t["at_step"], length_steps(s["latency_window"])
    p_before, n_before = _buckets(inp.ttft, b - w, b)
    p_after, n_after = _buckets(inp.ttft, b, b + w)
    out = {"p95_before": _r(p_before), "p95_after": _r(p_after), "requests_before": _r(n_before),
           "requests_after": _r(n_after), "side": inp.ttft_side}
    if n_before is None or n_after is None:
        return dict(out, **_nk("a step around the takeover is not known"))
    m = s["latency_min_requests"]
    if n_before < m or n_after < m or p_before is None or p_after is None:
        return dict(out, **_nk(f"fewer than {m} requests on a side"))
    ratio = p_after / p_before if p_before > 0 else None
    out["ratio"] = _r(ratio)
    if goal is not None and goal.get("threshold") is not None:
        out["goal"], out["target_s"] = goal["goal"], _r(goal["threshold"])
        if p_after > goal["threshold"] and p_after > p_before:
            return dict(out, result="flag", why=f"TTFT p95 {p_after:.2f} s after the takeover, "
                                                f"over the goal's {goal['threshold']:g} s "
                                                f"(before {p_before:.2f} s)")
        return dict(out, result="ok")
    if ratio is not None and ratio >= s["latency_ratio"]:
        return dict(out, result="flag", why=f"TTFT p95 {ratio:.2f}x slower after the takeover "
                                            f"({p_before:.2f} s to {p_after:.2f} s)")
    return dict(out, result="ok")


def _near(vals: Sequence[Optional[float]], i: int, reach: int = 2) -> Optional[float]:
    for d in range(reach + 1):
        for k in (i - d, i + d):
            if 0 <= k < len(vals) and vals[k] is not None:
                return vals[k]
    return None


def check_ready(t: Mapping[str, Any], inp: Inputs, expected: Optional[int]) -> dict[str, Any]:
    if inp.ready is None:
        return _nk(inp.ready_why or "ready servers are not stored")
    bv = inp.ready.get(t["to"])
    b_ready = _near(bv, t["at_step"]) if bv else None
    av = inp.ready.get(t["from"])
    a_ready = (_near(av, t["from_last_step"]) if av and t["from_last_step"] is not None
               else None)
    out = {"to_ready": _r(b_ready), "from_ready": _r(a_ready), "expected_servers": expected}
    if b_ready is None:
        return dict(out, **_nk(f"{t['to']}'s ready servers are not known at its first step"))
    if a_ready is not None:
        if b_ready < a_ready:
            return dict(out, result="flag", why=f"{t['to']} saw {b_ready:g} servers ready, "
                                                f"{t['from']} saw {a_ready:g}")
        return dict(out, result="ok")
    if expected is not None:
        if b_ready < expected:
            return dict(out, result="flag", why=f"{t['to']} saw {b_ready:g} of {expected} "
                                                "servers ready")
        return dict(out, result="ok")
    return dict(out, **_nk(f"{t['from']}'s last value and the pool's expected_servers are not "
                           "known"))


def _data_end(g: Group) -> Optional[int]:
    """The last step with data (the day's last step, 23:59:30, is in no
    stored file, so a whole day ends at STEPS - 2)."""
    return max((i for i, (st, _) in enumerate(g.states) if st != NOT_KNOWN), default=None)


def check_recovery(g: Group, t: Mapping[str, Any], s: Mapping[str, Any], inp: Inputs
                   ) -> dict[str, Any]:
    b = t["at_step"]
    ref = t["from_last_step"] + 1 if t["from_last_step"] is not None else b
    w = length_steps(s["latency_window"])
    rate_sum = _sum(g.total, ref - w, ref)
    if rate_sum is None:
        return _nk("the traffic before the takeover is not known (a gap, or it was at "
                   "midnight)")
    if rate_sum < s["min_expected"]:
        return _nk("too little traffic before the takeover to tell")
    rate = rate_sum / min(w, ref)
    p_before, n_before = (_buckets(inp.ttft, ref - w, ref) if inp.ttft is not None
                          else (None, None))
    ttft_ok = p_before is not None and (n_before or 0) >= RECOVERY_MIN_TTFT_REQUESTS
    within = length_steps(s["recovery_within"])
    end = _data_end(g)
    whole_day = end is not None and end >= STEPS - 2
    out: dict[str, Any] = {"rate_before_per_min": _r(rate * 60 / wr.STEP_S),
                           "p95_before": _r(p_before)}
    if not ttft_ok:
        out["ttft_note"] = "TTFT before the takeover is not known, so only the rate is read"
    rate_back = None
    for k in range(b, STEPS - RECOVERY_WINDOW_STEPS + 1, RECOVERY_STRIDE_STEPS):
        if end is None or k + RECOVERY_WINDOW_STEPS > end + 1:
            break
        r = _sum(g.total, k, k + RECOVERY_WINDOW_STEPS)
        if r is None or r / RECOVERY_WINDOW_STEPS < s["recovery_rate"] * rate:
            continue
        if rate_back is None:
            rate_back = k
        if ttft_ok:
            p, n = _buckets(inp.ttft, k, k + RECOVERY_WINDOW_STEPS)
            if p is not None and (n or 0) >= RECOVERY_MIN_TTFT_REQUESTS \
                    and p > s["recovery_ttft"] * p_before:
                continue
        secs = (k - b) * wr.STEP_S
        out.update(seconds=secs, back_at=_hms(k))
        pref = _prefix(inp, ref, b, w, s)
        if pref:
            out["prefix"] = pref
        if secs > within * wr.STEP_S:
            return dict(out, result="flag", why=f"back to normal only after {secs // 60} min")
        if pref and pref.get("result") == "flag":
            return dict(out, result="flag", why=pref["why"])
        return dict(out, result="ok")
    if not whole_day:
        return dict(out, **_nk("the data ends before it was back (a capture that ends early)"))
    if rate_back is None:
        return dict(out, **_nk("traffic stayed low (the clients may have gone; it does not "
                               "flag)"))
    return dict(out, result="flag", why="TTFT was not back to normal by the end of the day")


def _prefix(inp: Inputs, ref: int, b: int, w: int, s: Mapping[str, Any]
            ) -> Optional[dict[str, Any]]:
    if inp.prefix is None:
        return None
    cached, prompt = inp.prefix
    cb, pb = _sum(cached, ref - w, ref), _sum(prompt, ref - w, ref)
    ca, pa = _sum(cached, b, b + w), _sum(prompt, b, b + w)
    if None in (cb, pb, ca, pa) or not pb or not pa:
        return {"result": NOT_KNOWN, "why": "the prefix counters are not known around it"}
    before, after = cb / pb, ca / pa
    out = {"share_before": _r(before), "share_after": _r(after)}
    if after < (1.0 - s["recovery_prefix"]) * before:
        return dict(out, result="flag",
                    why=f"the prefix cache hit share was {after:.0%} in the {w // 2} min after, "
                        f"against {before:.0%} before (a new router starts with an empty index)")
    return dict(out, result="ok")


def judge(g: Group, t: dict[str, Any], s: Mapping[str, Any], inp: Inputs, *,
          expected: Optional[int], goals: Mapping[str, Any],
          before_day: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    checks = {"gap": check_gap(g, t, s, inp, before_day),
              "errors": check_errors(g, t, s, inp, goals.get("errors")),
              "latency": check_latency(t, s, inp, goals.get("ttft")),
              "ready": check_ready(t, inp, expected),
              "recovery": check_recovery(g, t, s, inp)}
    flags = [k for k in TAKEOVER_CHECKS if checks[k]["result"] == "flag"]
    unknown = [k for k in TAKEOVER_CHECKS if checks[k]["result"] == NOT_KNOWN]
    t["checks"] = checks
    t["verdict"] = "rough" if flags else NOT_KNOWN if unknown else "clean"
    t["flags"] = flags
    if unknown and not flags:
        t["not_known"] = unknown
    t["text"] = takeover_text(t)
    return t


def takeover_text(t: Mapping[str, Any]) -> str:
    """One line, e.g. "10:42:00 UTC epp-a/p1 -> epp-b/p2 (other EPP): no gap,
    errors 0.30% (rest of day 0.10%), 8 of 8 servers ready, back to normal
    in 3 min: clean"."""
    c = t.get("checks") or {}
    kind = {"other-epp": "other EPP", "other-pod": "other pod", "new-pod": "new pod"}[t["kind"]]
    parts = []
    gp = c.get("gap") or {}
    if gp.get("result") == NOT_KNOWN:
        parts.append(f"gap not known ({gp.get('why')})")
    elif gp.get("seconds"):
        sv = (gp.get("servers") or {}).get("result")
        parts.append(f"{gp['seconds']} s with no router" + (f" ({sv})" if sv and sv != NOT_KNOWN
                                                           else ""))
    else:
        parts.append("no gap")
    er = c.get("errors") or {}
    if er.get("share") is not None:
        ref = (f"goal {er['allowed']:.2%}" if er.get("allowed") is not None else
               f"rest of day {er['rest_of_day_share']:.2%}" if er.get("rest_of_day_share")
               is not None else "rest of day not known")
        parts.append(f"errors {er['share']:.2%} ({ref})")
    else:
        parts.append("errors not known")
    la = c.get("latency") or {}
    if la.get("ratio") is not None:
        parts.append(f"TTFT p95 x{la['ratio']:.2f}")
    else:
        parts.append("latency not known")
    rd = c.get("ready") or {}
    if rd.get("to_ready") is not None:
        of = (f" of {rd['from_ready']:g}" if rd.get("from_ready") is not None else
              f" of {rd['expected_servers']}" if rd.get("expected_servers") is not None else "")
        parts.append(f"{rd['to_ready']:g}{of} servers ready")
    else:
        parts.append("ready servers not known")
    rc = c.get("recovery") or {}
    if rc.get("seconds") is not None:
        parts.append(f"back to normal in {max(1, round(rc['seconds'] / 60))} min"
                     if rc["seconds"] else "no dip")
    else:
        parts.append("recovery not known")
    head = f"{t['at']} UTC {t['from']} -> {t['to']} ({kind})"
    return f"{head}: {', '.join(parts)}: {t.get('verdict', 'not judged')}"


# --------------------------------------------------------------------------- #
# The day, per pool
# --------------------------------------------------------------------------- #


def flapping(takeovers: Sequence[Mapping[str, Any]], s: Mapping[str, Any]) -> dict[str, Any]:
    n = s["flapping"]
    at = sorted(t["at_step"] for t in takeovers)
    hour = 3600 // wr.STEP_S
    worst, start = 0, None
    for i in range(len(at)):
        k = sum(1 for x in at[i:] if x - at[i] < hour)
        if k > worst:
            worst, start = k, at[i]
    out = {"most_in_an_hour": worst, "limit": n}
    if worst >= n:
        return dict(out, result="flag", at=_hms(start),
                    why=f"{worst} takeovers within an hour from {_hms(start)} UTC")
    return dict(out, result="ok")


def both_serving(g: Group, handoff: int) -> dict[str, Any]:
    longest, start, total = 0, None, 0
    i = 0
    while i < STEPS:
        if g.states[i][0] != BOTH:
            i += 1
            continue
        j = i
        while j < STEPS and g.states[j][0] == BOTH:
            j += 1
        total += j - i
        if j - i > longest:
            longest, start = j - i, i
        i = j
    serving = sum(1 for st, _ in g.states if st in (SERVING, BOTH))
    share = total / serving if serving else None
    out: dict[str, Any] = {"longest_steps": longest, "both_steps": total,
                           "share_of_serving_steps": _r(share)}
    if longest > handoff:
        routers = sorted({r for st, rs in g.states[start:start + longest] for r in rs})
        out.update(result="flag", at=_hms(start), routers=routers,
                   why=f"{len(routers)} routers served at once for {longest * wr.STEP_S} s from "
                       f"{_hms(start)} UTC (a handoff is at most {handoff * wr.STEP_S} s)")
        if share is not None and share >= MOST_OF_DAY:
            out["suggest"] = ("this lasted most of the day: if the routers serve together on "
                              "purpose, set epp_mode: active-active for the pool in cluster.yaml")
        return out
    return dict(out, result="ok")


def _pods_doc(snap: Path, namespace: str) -> Optional[list[Mapping[str, Any]]]:
    p = snap / "cluster-config" / namespace / "pods.json"
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    from ascender.collect import infer
    return list(infer.items(doc))


def _builds(snap: Path, namespace: str) -> Optional[dict[str, tuple]]:
    p = snap / "versions.json"
    if not p.is_file():
        return None
    try:
        rows = json.loads(p.read_text(encoding="utf-8")).get("epp_info")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(rows, list):
        return None
    return {str(r.get("pod")): (r.get("commit"), r.get("build_ref")) for r in rows
            if isinstance(r, Mapping) and r.get("namespace") == namespace}


def standby(g: Group, snap: Path, pool: scope.Pool, end_router: Optional[str],
            inp: Inputs, declared: Sequence[str]) -> dict[str, Any]:
    """Each waiting router at the end of the day."""
    last = max((i for i, (st, _) in enumerate(g.states) if st != NOT_KNOWN), default=None)
    present_end = {r for r, v in g.req.items()
                   if last is not None and any(x is not None for x in v[max(0, last - 120):last + 1])}
    waiting = sorted(present_end - {end_router} if end_router else present_end)
    pods = _pods_doc(snap, pool.namespace)
    builds = _builds(snap, pool.namespace)
    end_pod = end_router.split("/", 1)[1] if end_router and "/" in end_router else None
    rows: list[dict[str, Any]] = []
    seen_pods = {r.split("/", 1)[1] for r in g.req if "/" in r}
    for r in waiting:
        pod = r.split("/", 1)[1] if "/" in r else None
        row: dict[str, Any] = {"router": r, "in_metrics": True}
        row["in_pods"] = (None if pods is None else
                          any((p.get("metadata") or {}).get("name") == pod for p in pods))
        if builds is not None and pod and end_pod:
            mine, theirs = builds.get(pod), builds.get(end_pod)
            row["same_build"] = (None if mine is None or theirs is None else mine == theirs)
        else:
            row["same_build"] = None
        if inp.ready is not None and end_router:
            a = _last_known(inp.ready.get(r))
            b = _last_known(inp.ready.get(end_router))
            row["ready"], row["serving_ready"] = _r(a), _r(b)
        rows.append(row)
    pods_only: list[str] = []
    if pods is not None:
        from ascender.collect import infer
        for p in pods:
            name = str((p.get("metadata") or {}).get("name"))
            e = infer.epp_name_of(p, g.epps)
            if e is None or name in seen_pods or name == end_pod:
                continue
            pods_only.append(router_id(e, name))
    seen_epps = {epp_of(r) for r in g.req}
    out: dict[str, Any] = {"waiting": rows, "pods_only": sorted(pods_only),
                           "declared_not_seen": sorted(e for e in declared
                                                       if e in g.epps and e not in seen_epps),
                           "count": len(rows) + len(pods_only)}
    if pods is None:
        out["pods_note"] = "no pod list for this day (it is saved for the newest day only)"
    if pods_only:
        out["pods_only_note"] = ("seen only in the pod list, not in the metrics: normal when "
                                 "waiting pods are not scraped (reported, not flagged)")
    return out


def cause_hint(t: Mapping[str, Any], builds: Optional[Mapping[str, tuple]]) -> dict[str, Any]:
    """A likely cause from the routers' builds (llm_d_epp_info, saved for
    the newest day only): another build on the new router points at a
    rollout. A hint, never a judgment."""
    if builds is None:
        return {"result": "not collected",
                "why": "no build info for this day (it is saved for the newest day only)"}
    pa = t["from"].split("/", 1)[1] if "/" in t["from"] else None
    pb = t["to"].split("/", 1)[1] if "/" in t["to"] else None
    a, b = builds.get(pa or ""), builds.get(pb or "")
    if a is None or b is None:
        return {"result": NOT_KNOWN, "why": "a router's build is not in the saved build info"}
    if a != b:
        return {"result": "rollout", "from_build": list(a), "to_build": list(b),
                "words": "the new router runs another build: a rollout is the likely cause"}
    return {"result": "same build", "build": list(a)}


def _last_known(vals: Optional[Sequence[Optional[float]]]) -> Optional[float]:
    for v in reversed(vals or ()):
        if v is not None:
            return v
    return None


def end_of_day(g: Group, end_router: Optional[str], end_step: Optional[int],
               s: Mapping[str, Any]) -> dict[str, Any]:
    """How the day ended, for the next day's midnight check."""
    last_data = max((i for i, (st, _) in enumerate(g.states) if st != NOT_KNOWN), default=None)
    out: dict[str, Any] = {"router": end_router,
                           "last_serving_at": _hms(end_step) if end_step is not None else None}
    if last_data is None:
        return dict(out, tail_quiet_steps=None, tail_rate=None)
    tail = 0
    k = last_data
    while k >= 0 and g.states[k][0] in (IDLE, NONE):
        tail += 1
        k -= 1
    back = length_steps(s["expected_from"])
    before = [g.total[j] for j in range(max(0, k - back + 1), k + 1) if g.total[j] is not None]
    # the steps after the last data step and before midnight are in no file
    # (the day's last step), or the data ended early: only the last step is
    # bridged
    bridged = last_data >= STEPS - 2
    return dict(out, tail_quiet_steps=tail if bridged else None,
                tail_rate=_r(sum(before) / len(before)) if before else None)


# --------------------------------------------------------------------------- #
# The mode
# --------------------------------------------------------------------------- #


def _days_before(day: str, n: int) -> list[str]:
    d = date.fromisoformat(day)
    return [(d - timedelta(days=i)).isoformat() for i in range(1, n + 1)]


def infer_mode(ws: Path, day: str, pool_id: str, today: Mapping[str, Any]) -> dict[str, Any]:
    """The mode the data shows, from the day and the stored days before.
    `today`: {"routers_seen": n, "both_share": share or None}."""
    rows = [(day, today)]
    for d in _days_before(day, MODE_DAYS - 1):
        doc = read(ws, d)
        p = ((doc or {}).get("pools") or {}).get(pool_id) or {}
        if p.get("seen"):
            rows.append((d, p["seen"]))
    known = [(d, r) for d, r in rows if r.get("routers_seen") is not None]
    if not known:
        return {"inferred": NOT_KNOWN, "why": "no stored day shows the routers", "days": 0}
    together = 0
    for _d, r in rows:
        if r.get("both_share") is None:
            continue    # not read: no evidence either way, so the count goes on
        if r["both_share"] >= MOST_OF_DAY:
            together += 1
        else:
            break
    if together >= 1 and (today.get("both_share") or 0) >= MOST_OF_DAY:
        mode = "active-active"
    elif any((r.get("routers_seen") or 0) >= 2 for _d, r in known):
        mode = "failover"
    else:
        mode = "one"
    return {"inferred": mode, "days": len(known), "together_days_in_a_row": together}


def _mode(pool: scope.Pool, inferred: Mapping[str, Any]) -> dict[str, Any]:
    declared = pool.epp_mode
    out = {"declared": declared, "from": "cluster.yaml epp_mode (one when not set)",
           **inferred}
    inf = inferred.get("inferred")
    if declared == "active-active":
        out["used"] = "active-active"
    elif inf == "active-active" and inferred.get("together_days_in_a_row", 0) >= TOGETHER_DAYS:
        out["used"] = "active-active"
        out["note"] = (f"cluster.yaml says epp_mode {declared}, but the routers served together "
                       f"on {inferred['together_days_in_a_row']} stored days in a row (a day "
                       "not read is skipped): judged as "
                       "active-active; set epp_mode: active-active in cluster.yaml if that is "
                       "on purpose")
    else:
        out["used"] = "failover" if declared == "failover" or inf == "failover" else "one"
        if inf not in (None, NOT_KNOWN) and inf != declared:
            out["note"] = (f"cluster.yaml says epp_mode {declared}; the stored days look like "
                           f"{inf}. Takeovers are judged either way; nothing is written to "
                           "cluster.yaml")
    return out


# --------------------------------------------------------------------------- #
# One pool, one day
# --------------------------------------------------------------------------- #


def pool_epps(cluster: scope.Cluster, pool: scope.Pool, summary: Mapping[str, Any]
              ) -> tuple[str, dict[str, list[str]], list[str]]:
    """(the label that tells the EPPs apart, {group name: its EPPs}, the
    declared routers' names). Groups: one per InferencePool when the pool
    declares several and the traffic check placed its EPPs, else one, "all"."""
    sp = (summary.get("pools") or {}).get(pool.id) or {}
    tr = ((((summary.get("cluster_checks") or {}).get("traffic") or {}).get("pools") or {})
          .get(pool.id) or {})
    match = sp.get("epp_match") or tr.get("epp_match") or None
    label = str(match["label"]) if match else EPP_LABEL
    routers = cluster.routers(pool.id)
    retired = {e.name for e in cluster.epps_for(pool.id, ("retired",))}
    if match:
        declared = sorted({e.match.value for e in routers
                           if e.match is not None and e.match.name == label})
        names = set(match.get("values") or []) | set(declared)
    else:
        declared = sorted(e.name for e in routers if e.match is None)
        names = set(declared) | set(sp.get("epps_in_use") or []) | set(tr.get("epps") or [])
        names |= {k for k, role in (tr.get("roles") or {}).items() if role != "retired"}
        names -= retired - set(sp.get("epps_in_use") or [])
    names = {n for n in names if n}
    groups: dict[str, list[str]] = {}
    ips = tr.get("inference_pool_shares") or {}
    if len(pool.inference_pools) > 1 and len(ips) > 1:
        placed: set[str] = set()
        for ip, block in sorted(ips.items()):
            mine = sorted(set((block or {}).get("shares") or {}) & names)
            if mine:
                groups[ip] = mine
                placed |= set(mine)
        rest = sorted(names - placed)
        if rest:
            groups["(not placed)"] = rest
    else:
        groups["all"] = sorted(names)
    return label, groups, declared


def _goal_targets(objective: Optional[Mapping[str, Any]], pool_id: str) -> dict[str, Any]:
    """{"errors": {"goal", "allowed"}, "ttft": {"goal", "threshold"}} from the
    pool's goals in objective.yaml, when it sets them."""
    from ascender import goals, slo, tiers
    out: dict[str, Any] = {}
    gl = (((objective or {}).get("pools") or {}).get(pool_id) or {}).get("goals") or []
    for g in sorted(gl, key=lambda g: (g.get("priority") or 99, str(g.get("id")))):
        m, _why = goals.parse_measure(g)
        if m is None or "errors" in out:
            continue
        if m.kind == "epp_ratio" and m.a in ERRORS and m.b in REQUESTS:
            lim, _w = slo._limit(m, str(g.get("target")))
            if lim:
                out["errors"] = {"goal": str(g.get("id")), "allowed": lim["allowed"]}
    t = tiers.targets(objective, pool_id).get("ttft")
    if t:
        lim = tiers.tier_limit(t, "all")
        if lim and lim.get("threshold") is not None:
            out["ttft"] = {"goal": t["goal"], "threshold": lim["threshold"]}
    return out


def check_pool(ws: Path, cluster: scope.Cluster, pool_id: str, day: str, *,
               config: Mapping[str, Any], objective: Optional[Mapping[str, Any]],
               summary: Mapping[str, Any], series: wr.Series) -> dict[str, Any]:
    from ascender import epp_twins
    s = pool_settings(config, pool_id)
    pool = cluster.pool(pool_id)
    snap = Path(ws) / "snapshots" / day
    label, groups, declared = pool_epps(cluster, pool, summary)
    out: dict[str, Any] = {"settings": s, "label": label, "declared_routers": declared,
                           "groups": {}, "takeovers": [], "checks": {}, "not_known": []}
    if not any(groups.values()):
        return dict(out, result=NOT_KNOWN,
                    why="no EPP is known for this pool that day (none in cluster.yaml, none "
                        "in the traffic check)")
    before_doc = read(ws, _days_before(day, 1)[0])
    before_pool = ((before_doc or {}).get("pools") or {}).get(pool_id) or {}
    goal_t = _goal_targets(objective, pool_id)
    handoff = s["handoff_steps"]
    server_label = None
    if pool.server_label:          # alone in cluster.yaml, but maybe not in the namespace
        server_label = {"name": pool.server_label.name, "value": pool.server_label.value}
    builds = _builds(snap, pool.namespace)
    seen_routers: set[str] = set()
    both_steps = serving_steps = 0
    flags_both: list[dict[str, Any]] = []
    standby_count = 0
    for name, epps in sorted(groups.items()):
        metric, req, pods, why = read_requests(series, day, pool.namespace, label, epps)
        gd: dict[str, Any] = {"epps": epps, "metric": metric}
        if why or not req:
            gd.update(result=NOT_KNOWN, why=why or f"none of the request counter's series is "
                                                    f"these EPPs' ({', '.join(epps)})")
            out["groups"][name] = gd
            continue
        g = Group(name, epps, req, pods)
        step_states(g, s)
        if not pods:
            gd["note"] = ("the EPP's series carry no pod label, so takeovers are judged at the "
                          "EPP level: one between pods of one EPP cannot be seen")
        gd["routers"] = sorted(req)
        seen_routers |= set(req)
        gd["timeline"] = runs(g)
        gaps = [r for r in gd["timeline"] if r["state"] == NOT_KNOWN
                and all(g.req[x][r["from_step"]] == wr.GAP for x in g.req)]
        if gaps:
            gd["scrape_gaps"] = [{"from": r["from"], "to": r["to"]} for r in gaps]
            gd["scrape_gaps_note"] = ("every router has a gap in these steps: a Prometheus or "
                                      "scrape gap, reported, not judged")
        bs = both_serving(g, handoff)
        both_steps += bs["both_steps"]
        serving_steps += sum(1 for st, _ in g.states if st in (SERVING, BOTH))
        user = epp_twins.user_side(series, day, pool.namespace, label, epps)[0]
        inp = read_inputs(series, day, pool, label, g, user, server_label)
        gd["inputs"] = {k: v for k, v in (("errors", inp.errors_why), ("ttft", inp.ttft_why),
                                          ("ready", inp.ready_why), ("prefix", inp.prefix_why),
                                          ("vllm", inp.vllm_why)) if v}
        gd["_g"], gd["_inp"], gd["_bs"] = g, inp, bs
        out["groups"][name] = gd
    # the mode, then what is judged under it
    today = {"routers_seen": len(seen_routers) if seen_routers else None,
             "both_share": _r(both_steps / serving_steps) if serving_steps else None}
    mode = _mode(pool, infer_mode(ws, day, pool_id, today))
    out["mode"] = mode
    out["seen"] = today
    together = mode["used"] == "active-active"
    for name, gd in sorted(out["groups"].items()):
        g = gd.pop("_g", None)
        inp = gd.pop("_inp", None)
        bs = gd.pop("_bs", None)
        if g is None:
            continue
        prev_end = ((before_pool.get("groups") or {}).get(name) or {}).get("end") or {}
        prev_router = prev_end.get("router")
        if together:
            gd["takeovers"] = []
            gd["note_mode"] = ("active-active: routers serving together is normal here, so "
                               "takeovers are not judged; a router leaving is the active-active "
                               "check's")
            end_router = max(g.req, key=lambda r: sum(v for v in g.req[r][-240:]
                                                      if isinstance(v, float))) if g.req else None
            end_step = None
        else:
            tos, end_router, end_step = find_takeovers(g, handoff, prev_router)
            if prev_router is None:
                gd["first_note"] = ("no routers.json for the day before, so a takeover at "
                                    "midnight cannot be seen")
            for t in tos:
                t["group"] = name
                judge(g, t, s, inp, expected=pool.expected_servers, goals=goal_t,
                      before_day=(before_pool.get("groups") or {}).get(name))
                t["cause"] = cause_hint(t, builds)
            gd["takeovers"] = [t["at"] for t in tos]
            out["takeovers"] += tos
            gd["both_serving"] = bs
            if bs["result"] == "flag":
                flags_both.append(dict(bs, group=name))
        gd["end"] = end_of_day(g, end_router, end_step, s)
        sb = standby(g, snap, pool, end_router, inp, declared)
        gd["standby"] = sb
        standby_count += sb["count"]
    out["takeovers"].sort(key=lambda t: (t["at_step"], t["group"]))
    out["standby_count"] = standby_count
    checks: dict[str, Any] = {}
    if not together:
        checks["flapping"] = flapping(out["takeovers"], s)
        checks["both_serving"] = (dict(flags_both[0], groups=[f["group"] for f in flags_both])
                                  if flags_both else {"result": "ok"})
    had = before_pool.get("standby_count")
    if standby_count == 0 and isinstance(had, int) and had > 0:
        checks["no_standby"] = {"result": "flag", "had_before": had,
                                "why": f"the pool had {had} waiting router(s) the day before and "
                                       "has none now"}
    elif had is None:
        checks["no_standby"] = {"result": "ok" if standby_count else NOT_KNOWN,
                                "why": None if standby_count else
                                "no earlier day to compare with"}
    else:
        checks["no_standby"] = {"result": "ok", "had_before": had}
    out["checks"] = checks
    known_groups = [n for n, gd in out["groups"].items() if gd.get("result") != NOT_KNOWN]
    if not known_groups:
        out["result"] = NOT_KNOWN
        out["why"] = "; ".join(sorted({gd.get("why") or "" for gd in out["groups"].values()}))
    else:
        rough = [t for t in out["takeovers"] if t["verdict"] == "rough"]
        day_flags = [k for k, c in checks.items() if c.get("result") == "flag"]
        out["result"] = "flagged" if (rough or day_flags) else "clear"
    out["not_known"] = sorted({f"{n}: {gd['why']}" for n, gd in out["groups"].items()
                               if gd.get("result") == NOT_KNOWN})
    out["summary"] = {"takeovers": len(out["takeovers"]),
                      "clean": sum(1 for t in out["takeovers"] if t["verdict"] == "clean"),
                      "rough": sum(1 for t in out["takeovers"] if t["verdict"] == "rough"),
                      "not_known": sum(1 for t in out["takeovers"] if t["verdict"] == NOT_KNOWN)}
    out["note"] = NOT_RECORDED
    return out


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
              config: Optional[Mapping[str, Any]] = None,
              digest: Optional[str] = None) -> dict[str, Any]:
    from ascender import goals
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if config is None:
        config, digest = load_config(ws)
    objective, odigest = goals.objective_doc(ws)
    snap = ws / "snapshots" / snap_id
    summary = json.loads((snap / "verdict" / "summary.json").read_text(encoding="utf-8"))
    series = wr.Series(snap)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "config": {"file": CONFIG, "sha256": digest},
                           "objective": {"file": "objective.yaml", "sha256": odigest},
                           "pools": {}}
    for pool in cluster.pools:
        try:
            doc["pools"][pool.id] = check_pool(ws, cluster, pool.id, snap_id, config=config,
                                               objective=objective, summary=summary,
                                               series=series.scoped(pool.namespace))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            doc["pools"][pool.id] = {"result": NOT_KNOWN,
                                     "why": f"could not be read: {type(exc).__name__}: {exc}"}
        series._cache.clear()
    return doc


# --------------------------------------------------------------------------- #
# Reading the result
# --------------------------------------------------------------------------- #


def fires(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row per kind + pool that flags that day: {pool, kind, items}, each
    item a takeover (with the check's figures) or the day's check."""
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        by: dict[str, list[dict[str, Any]]] = {}
        for t in p.get("takeovers") or []:
            for k in t.get("flags") or []:
                c = (t.get("checks") or {}).get(k) or {}
                by.setdefault(k, []).append({"takeover": t["at"], "from": t["from"],
                                             "to": t["to"], "kind": t["kind"],
                                             "why": c.get("why"), "text": t.get("text")})
        for name, kind in (("flapping", "flapping"), ("both_serving", "both-serving"),
                           ("no_standby", "no-standby")):
            c = (p.get("checks") or {}).get(name) or {}
            if c.get("result") == "flag":
                by.setdefault(kind, []).append({"why": c.get("why"),
                                                **({"routers": c["routers"]}
                                                   if c.get("routers") else {})})
        for k in KINDS:
            if k in by:
                out.append({"pool": pid, "kind": k, "items": by[k]})
    return out


WORDS = {"gap": "no router served for a while during a takeover",
         "errors": "errors rose around a takeover",
         "latency": "time to first token rose after a takeover",
         "ready": "the new router saw fewer servers ready",
         "recovery": "traffic was slow to get back to normal after a takeover",
         "flapping": "the routers took over from each other again and again",
         "both-serving": "two or more routers served at once, longer than a handoff",
         "no-standby": "no router waits to take over any more"}


def fire_text(f: Mapping[str, Any]) -> str:
    whys = [i.get("why") for i in f["items"] if i.get("why")]
    where = [f"{i['takeover']} UTC {i['from']} -> {i['to']}" for i in f["items"]
             if i.get("takeover")]
    return (WORDS[f["kind"]].capitalize() + ": " + "; ".join(whys)
            + (f" ({', '.join(where)})" if where else ""))


def serving_at(doc: Mapping[str, Any], pool_id: str, step: int,
               group: Optional[str] = None) -> Optional[list[str]]:
    """The routers that served the pool at a 30 s step (index from 00:00
    UTC), from a day's routers.json; [] when none did; None when not known.
    For a reader of gauges that must use the serving router only (the tier
    check, later)."""
    p = (doc.get("pools") or {}).get(pool_id) or {}
    out: Optional[list[str]] = []
    for name, gd in sorted((p.get("groups") or {}).items()):
        if group is not None and name != group:
            continue
        for r in gd.get("timeline") or []:
            if r["from_step"] <= step < r["to_step"]:
                if r["state"] == NOT_KNOWN:
                    return None
                if r["state"] in (SERVING, BOTH, IDLE):
                    out = sorted(set(out or []) | set(r["routers"]))
                break
        else:
            if gd.get("result") == NOT_KNOWN:
                return None
    return out


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = path_for(workspace, snap_id)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/routers.json, then the snapshot's file list. Unchanged content
    leaves both as they are."""
    from ascender.snapshot import manifest
    return manifest.write_verdict(path_for(workspace, str(doc["snapshot_id"])), doc)


def run(workspace: Path, snap_id: str, *, redo: bool = False,
        cluster: Optional[scope.Cluster] = None) -> tuple[dict[str, Any], bool]:
    """(the day's result, whether it was checked now). A day with a result
    keeps it unless `redo`, or unless routers.yaml or objective.yaml changed."""
    from ascender import goals
    old = read(workspace, snap_id)
    config, digest = load_config(workspace)
    _obj, odigest = goals.objective_doc(Path(workspace))
    if (old is not None and not redo and (old.get("config") or {}).get("sha256") == digest
            and (old.get("objective") or {}).get("sha256") == odigest):
        return old, False
    if not (Path(workspace) / "snapshots" / snap_id / "verdict" / "summary.json").is_file():
        raise RouterError(f"{snap_id} has no verdict of record yet")
    doc = check_day(workspace, snap_id, cluster=cluster, config=config, digest=digest)
    write(workspace, doc)
    return doc, True


def pool_lines(pid: str, p: Mapping[str, Any]) -> list[str]:
    if p.get("result") == NOT_KNOWN and not p.get("takeovers"):
        return [f"{pid}: not known ({p.get('why')})"]
    sm = p.get("summary") or {}
    mode = p.get("mode") or {}
    head = (f"{pid}: {sm.get('takeovers', 0)} takeover(s) ({sm.get('clean', 0)} clean, "
            f"{sm.get('rough', 0)} rough, {sm.get('not_known', 0)} not known); "
            f"mode {mode.get('used')} (cluster.yaml {mode.get('declared')}, the data shows "
            f"{mode.get('inferred')}); {p.get('standby_count', 0)} waiting router(s)")
    out = [head]
    if mode.get("note"):
        out.append(f"{pid}   {mode['note']}")
    out += [f"{pid}   {t['text']}" for t in p.get("takeovers") or []]
    for name, c in sorted((p.get("checks") or {}).items()):
        if c.get("result") == "flag":
            out.append(f"{pid}   {name.replace('_', '-')}: {c.get('why')}"
                       + (f" ({c['suggest']})" if c.get("suggest") else ""))
    out += [f"{pid}   not known: {w}" for w in p.get("not_known") or []]
    return out


def lines(doc: Mapping[str, Any], pool: Optional[str] = None) -> list[str]:
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        if pool is None or pid == pool:
            out += pool_lines(pid, p)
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
    except (RouterError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    if args.pool and args.pool not in (doc.get("pools") or {}):
        print(f"STOPPED: pool {args.pool!r} is not in the check of {args.day}")
        return 1
    print(f"Router check for {args.day}"
          + ("" if ran else " (already checked; --redo to check again)") + ":")
    for line in lines(doc, args.pool):
        print(f"  {line}")
    return 0


def stored_days(ws: Path) -> list[str]:
    root = Path(ws) / "snapshots"
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            date.fromisoformat(d.name)
        except ValueError:
            continue
        if path_for(ws, d.name).is_file():
            out.append(d.name)
    return out


def _cmd_show(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    days = stored_days(ws)[-args.days:][::-1]
    if not days:
        print("No day has a router check yet (ascender routers check --day D, or the tick).")
        return 0
    for d in days:
        doc = read(ws, d) or {}
        print(f"{d}:")
        for line in lines(doc, args.pool):
            print(f"  {line}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("routers", help="the router check: which router served each pool, "
                                       "and how each takeover went (offline)")
    sub = p.add_subparsers(dest="routers_command", required=True)
    c = sub.add_parser("check", help="check one day's routers and write verdict/routers.json")
    c.add_argument("--workspace", default=None)
    c.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    c.add_argument("--pool", default=None, help="print only this pool (the file holds every "
                                                "pool)")
    c.add_argument("--redo", action="store_true", help="check again even if checked before")
    c.set_defaults(func=_cmd_check)
    s = sub.add_parser("show", help="the takeovers and their verdicts, newest day first, as "
                                    "plain text (reads routers.json only)")
    s.add_argument("--workspace", default=None)
    s.add_argument("--pool", default=None)
    s.add_argument("--days", type=cli_args.at_least(1), default=7, help="how many stored days (default 7)")
    s.set_defaults(func=_cmd_show)
