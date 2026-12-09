"""A made-up workspace for the router check tests. No real names: pool
`pool-a` in namespace `team-a`, routers of EPPs `epp-a` and `epp-b`; pool
`pool-b` for a second pool. Every series is written from a per-step rule as
fake `series/<metric>/<HHMM>.json.gz` chunks."""
from __future__ import annotations

import gzip
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

import yaml

from ascender import windows as wr

POOL = "pool-a"
NS = "team-a"
DAY = "2026-11-14"
DAY_BEFORE = "2026-11-13"
STEPS = wr.DAY_S // wr.STEP_S
REQ = "llm_d_epp_request_total"
ERR = "llm_d_epp_request_error_total"
READY = "llm_d_epp_ready_endpoints"
TTFT = "llm_d_epp_request_ttft_seconds"
INF = math.inf


def cluster_doc(*, mode: Optional[str] = "failover", epps: Optional[list] = None,
                expected_servers: Optional[int] = None) -> dict[str, Any]:
    pool: dict[str, Any] = {"id": POOL, "namespace": NS, "inference_pool": "pool-a-ip"}
    if mode is not None:
        pool["epp_mode"] = mode
    if expected_servers is not None:
        pool["expected_servers"] = expected_servers
    return {"cluster_id": "madeup",
            "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
            "pools": [pool],
            "epps": epps if epps is not None else [
                {"name": "epp-a", "pool": POOL, "role": "active"},
                {"name": "epp-b", "pool": POOL, "role": "spare"}]}


def write_cluster(ws: Path, **kw: Any) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(yaml.safe_dump(cluster_doc(**kw)), encoding="utf-8")


def write_verdict(ws: Path, day: str, in_use: Iterable[str], *,
                  roles: Optional[Mapping[str, str]] = None, extra: Optional[dict] = None) -> None:
    v = ws / "snapshots" / day / "verdict"
    v.mkdir(parents=True, exist_ok=True)
    in_use = sorted(in_use)
    roles = dict(roles or {"epp-a": "active", "epp-b": "spare"})
    pool = {"epps_in_use": in_use, "traffic_status": "ok"}
    pool.update(extra or {})
    (v / "summary.json").write_text(json.dumps(
        {"pools": {POOL: pool},
         "cluster_checks": {"traffic": {"pools": {POOL: {"epps": in_use, "roles": roles}}}}}),
        encoding="utf-8")
    (ws / "snapshots" / day / "snapshot.json").write_text(json.dumps(
        {"pools": [{"pool_id": POOL, "variables": {"epps": in_use}}]}), encoding="utf-8")


def write_series(ws: Path, day: str, metric: str, rows: list[tuple[dict, list]],
                 name: str = "0000.json.gz") -> None:
    # As the recorder names the folder (recorder/rawdata.py): ":" is written "_".
    path = ws / "snapshots" / day / "series" / metric.replace(":", "_") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": lab, "values": [[t, str(v)] for t, v in pts]} for lab, pts in rows]}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def labels(epp: str, pod: Optional[str], **more: str) -> dict[str, str]:
    lab = {"namespace": NS, "app_kubernetes_io_name": epp}
    if pod:
        lab["pod"] = pod
    lab.update(more)
    return lab


def counter(day: str, lab: dict, per_step: Callable[[int], Optional[float]],
            start: int = 0, end: int = STEPS) -> tuple[dict, list]:
    """A counter with one point per step from step `start` to `end` (end not
    included); it rises by per_step(i) from step i to i+1. per_step(i) None:
    no point at step i (a gap)."""
    t0 = wr.day_start(day)
    total, pts = 0.0, []
    for i in range(start, end):
        inc = per_step(i)
        if inc is None:
            continue
        pts.append((t0 + i * wr.STEP_S, total))
        total += inc
    return lab, pts


def gauge(day: str, lab: dict, value: Callable[[int], Optional[float]],
          start: int = 0, end: int = STEPS) -> tuple[dict, list]:
    t0 = wr.day_start(day)
    pts = [(t0 + i * wr.STEP_S, value(i)) for i in range(start, end) if value(i) is not None]
    return lab, pts


def histogram(day: str, lab: dict, edges: Sequence[float],
              per_step: Callable[[int], Mapping[float, float]],
              start: int = 0, end: int = STEPS) -> list[tuple[dict, list]]:
    """Bucket series: per_step(i) gives {le: requests at or under le} for
    the step (cumulative); +Inf is the request count."""
    out = []
    for le in sorted(set(edges) | {INF}):
        lab_le = dict(lab, le="+Inf" if math.isinf(le) else f"{le:g}")

        def inc(i: int, le: float = le) -> float:
            d = per_step(i)
            return d.get(le, d.get(INF, 0.0))
        out.append(counter(day, lab_le, inc, start, end))
    return out


def at(hhmm: str) -> int:
    """The step of a time like "10:42" or "10:42:30"."""
    parts = [int(x) for x in hhmm.split(":")]
    h, m = parts[0], parts[1]
    s = parts[2] if len(parts) > 2 else 0
    return (h * 3600 + m * 60 + s) // wr.STEP_S


def serving(spans: Sequence[tuple[str, int, int]], rate: float = 20.0
            ) -> dict[str, Callable[[int], float]]:
    """{router: per_step} where each (router, from step, to step) serves
    `rate` requests a step in its span, and 0 elsewhere."""
    out: dict[str, list[tuple[int, int]]] = {}
    for r, a, b in spans:
        out.setdefault(r, []).append((a, b))

    def rule(ranges: list[tuple[int, int]]) -> Callable[[int], float]:
        return lambda i: rate if any(a <= i < b for a, b in ranges) else 0.0
    return {r: rule(rs) for r, rs in out.items()}


def write_requests(ws: Path, day: str, rules: Mapping[str, Callable[[int], Optional[float]]],
                   present: Optional[Mapping[str, tuple[int, int]]] = None,
                   metric: str = REQ) -> None:
    """The request counter of each router ("<epp>/<pod>", or "<epp>" for a
    series with no pod label), each there over `present[router]` (steps,
    end not included; the whole day when not given)."""
    rows = []
    for r, rule in sorted(rules.items()):
        epp, _, pod = r.partition("/")
        a, b = (present or {}).get(r, (0, STEPS))
        rows.append(counter(day, labels(epp, pod or None), rule, a, b))
    write_series(ws, day, metric, rows)


def write_day(ws: Path, day: str, rules: Mapping[str, Callable[[int], Optional[float]]], *,
              present: Optional[Mapping[str, tuple[int, int]]] = None,
              in_use: Optional[Iterable[str]] = None) -> None:
    """A stored day: its verdict of record and its routers' request counters."""
    epps = sorted({r.split("/", 1)[0] for r in rules})
    write_verdict(ws, day, in_use if in_use is not None else epps)
    write_requests(ws, day, rules, present)
