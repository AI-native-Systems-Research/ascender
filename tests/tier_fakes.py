"""A made-up workspace for the flow-control and tier check tests. No real
names: pool `oak` in namespace `oak-serving`, served by EPP `oak-epp`, and on
split days by `oak-epp-prefill` (the prefill side) and `oak-epp-decode`."""
from __future__ import annotations

import gzip
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import yaml

from ascender import windows as wr

POOL = "oak"
NS = "oak-serving"
EPP = "oak-epp"
DAY = "2026-11-14"
INF = math.inf

CLUSTER = {
    "cluster_id": "madeup",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [{"id": POOL, "namespace": NS, "inference_pool": "oak-pool"}],
    "epps": [{"name": EPP, "pool": POOL, "role": "active"},
             {"name": "oak-epp-prefill", "pool": POOL, "role": "active"},
             {"name": "oak-epp-decode", "pool": POOL, "role": "active"},
             {"name": "oak-epp-spare", "pool": POOL, "role": "spare"}],
}


def epp_config(*, on: bool = True, bands=(80, 0), default_band: bool = True,
               holdback: Optional[Mapping[str, Any]] = None, ttl: Optional[str] = "900s",
               detector: str = "max") -> str:
    """An EPP config text with (or without) flow control."""
    plugins: list[dict[str, Any]] = [
        {"type": "round-robin-fairness-policy", "name": "rr"},
        {"type": "fcfs-ordering-policy", "name": "fcfs"},
        {"type": "concurrency-detector", "name": "decode-concurrency"},
        {"type": "utilization-detector", "name": "prefill-queue"},
        {"type": "max-saturation-detector", "name": "split",
         "parameters": {"detectors": ["decode-concurrency", "prefill-queue"],
                        "stages": {"decode-concurrency": ["decode"],
                                   "prefill-queue": ["prefill"]}}},
    ]
    cfg: dict[str, Any] = {"apiVersion": "llm-d.ai/v1alpha1", "kind": "EndpointPickerConfig",
                           "plugins": plugins}
    if not on:
        return yaml.safe_dump(cfg)
    fc: dict[str, Any] = {
        "priorityBands": [{"priority": p, "maxRequests": 1000, "fairnessPolicyRef": "rr",
                           "orderingPolicyRef": "fcfs"} for p in bands],
        "saturationDetector": {"pluginRef": "split" if detector == "max" else "decode-concurrency"},
    }
    if ttl is not None:
        fc["defaultRequestTTL"] = ttl
    if default_band:
        fc["defaultPriorityBand"] = {"maxRequests": 1000}
    if holdback is not None:
        plugins.append({"type": "priority-holdback-policy", "name": "hold",
                        "parameters": dict(holdback)})
        fc["usageLimitPolicyPluginRef"] = "hold"
    cfg["featureGates"] = ["flowControl"]
    cfg["flowControl"] = fc
    return yaml.safe_dump(cfg)


def write_cluster(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER), encoding="utf-8")


def write_config(ws: Path, day: str, configs: Mapping[str, str]) -> None:
    """cluster-config/<ns>/{deployments,configmaps}.json: one Deployment and
    ConfigMap per EPP, its config at /config/epp.yaml."""
    folder = ws / "snapshots" / day / "cluster-config" / NS
    folder.mkdir(parents=True, exist_ok=True)
    deps, cms = [], []
    for name, text in sorted(configs.items()):
        deps.append({"metadata": {"name": name}, "spec": {"template": {"spec": {
            "containers": [{"name": "epp", "args": ["--config-file", "/config/epp.yaml"],
                            "volumeMounts": [{"name": "cfg", "mountPath": "/config"}]}],
            "volumes": [{"name": "cfg", "configMap": {"name": f"{name}-cm"}}]}}}})
        cms.append({"metadata": {"name": f"{name}-cm"}, "data": {"epp.yaml": text}})
    (folder / "deployments.json").write_text(json.dumps({"items": deps}), encoding="utf-8")
    (folder / "configmaps.json").write_text(json.dumps({"items": cms}), encoding="utf-8")


def write_verdict(ws: Path, day: str, epps_in_use: Iterable[str]) -> None:
    v = ws / "snapshots" / day / "verdict"
    v.mkdir(parents=True, exist_ok=True)
    (v / "summary.json").write_text(json.dumps(
        {"pools": {POOL: {"epps_in_use": sorted(epps_in_use)}}}), encoding="utf-8")
    (ws / "snapshots" / day / "snapshot.json").write_text(json.dumps(
        {"pools": [{"pool_id": POOL, "variables": {"epps": sorted(epps_in_use)}}]}),
        encoding="utf-8")


def write_series(ws: Path, day: str, metric: str,
                 rows: list[tuple[dict[str, str], list[tuple[float, float]]]],
                 name: str = "0000.json.gz") -> None:
    path = ws / "snapshots" / day / "series" / metric / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": lab, "values": [[t, str(v)] for t, v in pts]} for lab, pts in rows]}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def steps(day: str, start_s: float, end_s: float, value: Callable[[float], float]
          ) -> list[tuple[float, float]]:
    """A point every 30 s from start to end (seconds after midnight, end not
    included); value(seconds after midnight) gives each."""
    t0 = wr.day_start(day)
    out, t = [], start_s
    while t < end_s:
        out.append((t0 + t, value(t)))
        t += wr.STEP_S
    return out


def epp_labels(epp: str = EPP, **more: str) -> dict[str, str]:
    return dict({"namespace": NS, "app_kubernetes_io_name": epp, "pod": f"{epp}-abc12-xyz34"},
                **more)


def counter(day: str, lab: dict[str, str], per_step: Callable[[float], float],
            start_s: float = 0.0, end_s: float = 86400.0) -> tuple[dict[str, str], list]:
    """A counter rising by per_step(t) each 30 s step (t: seconds after midnight)."""
    total = [0.0]
    pts = []
    t0 = wr.day_start(day)
    t = start_s
    while t < end_s:
        pts.append((t0 + t, total[0]))
        total[0] += per_step(t)
        t += wr.STEP_S
    return lab, pts


def gauge(day: str, lab: dict[str, str], value: Callable[[float], float],
          start_s: float = 0.0, end_s: float = 86400.0) -> tuple[dict[str, str], list]:
    return lab, steps(day, start_s, end_s, value)


def histogram(day: str, lab: dict[str, str], edges: Iterable[float],
              per_step: Callable[[float], Mapping[float, float]],
              start_s: float = 0.0, end_s: float = 86400.0
              ) -> list[tuple[dict[str, str], list]]:
    """Bucket series: each step, per_step(t) gives {le: requests in that step
    at or under le} (cumulative over edges); +Inf is added."""
    edges = sorted(set(edges) | {INF})
    rows = []
    for le in edges:
        lab_le = dict(lab, le="+Inf" if math.isinf(le) else f"{le:g}")
        rows.append(counter(day, lab_le, lambda t, le=le: per_step(t).get(le, _top(per_step(t))),
                            start_s, end_s))
    return rows


def _top(d: Mapping[float, float]) -> float:
    return d.get(INF, max(d.values()) if d else 0.0)
