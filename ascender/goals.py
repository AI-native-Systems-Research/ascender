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
from detectors.core import files, scope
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
        """A time histogram (its values are in seconds), not a token count."""
        return self.kind == "histogram" or self.a.endswith("_seconds")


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


def _in_pool(lab: Mapping[str, str], view: PoolView) -> bool:
    ns = lab.get("namespace")
    if ns is not None and ns != view.pool.namespace:
        return False
    if view.server_label:
        if lab.get(view.server_label["name"]) != view.server_label["value"]:
            return False
    return True


def _compute(m: Measure, view: PoolView, series: Series, day: str
             ) -> tuple[Optional[float], dict[str, Any]]:
    """(value in the measure's own unit, facts), or (None, {"why": ...})."""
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
        for lab, pts in rows:
            if lab.get(role_label) != m.role or not _in_pool(lab, view) or "le" not in lab:
                continue
            n += 1
            h = tuple(sorted((k, v) for k, v in lab.items() if k != "le"))
            per[h][float(lab["le"])] += increase(pts)
        if not n:
            return None, {"why": f"no {name} series for role {m.role} on this pool's servers"}
        buckets, dropped = windows.add_buckets(per[h] for h in sorted(per))
        v = quantile(buckets, m.quantile or 0.5)
        if v is None:
            return None, {"why": f"{name} for role {m.role} counted no requests that day"}
        return v, {"series": n, "observations": round(buckets.get(math.inf, 0.0)),
                   "quantile": m.quantile,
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
            return None, {"why": f"{name} counted no requests on the pool's EPPs that day"}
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
        return (role is None or lab.get(role_label) == role) and _in_pool(lab, view)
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
        out[pool.id] = PoolView(
            pool=pool, shared_namespace=cluster.shares_namespace(pool.id),
            server_label=(v.get("server_label") if cluster.shares_namespace(pool.id) else None),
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
    used, notes = epp_twins.user_side(Series(snap), snap_id, pool.namespace, label, names)
    if used == names:
        return epps, match, notes
    if match:
        return used, dict(match, values=used), notes
    return used, None, notes


def objective_doc(workspace: Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    p = Path(workspace) / "objective.yaml"
    if not p.is_file():
        return None, None
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {},
            hashlib.sha256(p.read_bytes()).hexdigest())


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


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
              cache: Any = None) -> dict[str, Any]:
    """One day's goals. `cache`: an slo.Cache shared across days (a replay)."""
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    objective, digest = objective_doc(ws)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "objective": {"file": "objective.yaml", "sha256": digest,
                                         "status": (objective or {}).get("status")},
                           "pools": {}}
    from ascender import slo
    views = pool_views(ws, snap_id, cluster)
    series = Series(ws / "snapshots" / snap_id)
    if cache is None:
        cache = slo.Cache(ws, cluster)
    cache.seed(snap_id, views, series)
    for pool in cluster.pools:
        goals = (((objective or {}).get("pools") or {}).get(pool.id) or {}).get("goals")
        if not goals:
            doc["pools"][pool.id] = {
                "goals": [], "why": ("no objective.yaml" if objective is None
                                     else "objective.yaml has no goals for this pool")}
            continue
        rows = []
        pool_doc = ((objective or {}).get("pools") or {}).get(pool.id) or {}
        for g in goals:
            row = _day_row(g, views[pool.id], series, snap_id)
            row["slo"] = slo.judge(ws, snap_id, g, pool_doc, views[pool.id], series,
                                   cluster=cluster, cache=cache)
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
    path = path_for(workspace, str(doc["snapshot_id"]))
    text = json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n"
    if not (path.is_file() and path.read_text(encoding="utf-8") == text):
        files.atomic_write_text(path, text)
    manifest.refresh_files(path.parents[1])
    return path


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
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        doc, ran = run(ws, args.day, redo=args.redo)
    except GoalError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Goals for {args.day}" + ("" if ran else " (already checked; --redo to check again)")
          + ":")
    for line in lines(doc):
        print(f"  {line}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("goals", help="check each pool's goals against one day's snapshot "
                                     "(offline)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    p.add_argument("--redo", action="store_true", help="check again even if checked before")
    p.set_defaults(func=_cmd)
