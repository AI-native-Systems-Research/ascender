"""A made-up workspace for the Phase 3 tests: snapshots with verdict outputs
and raw data, built by hand. No real names, no network.

Two pools share the namespace `shared-serving` (oak and elm, told apart by
the server label `llm_d_ai_guide`); pine has its own namespace.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from detectors.core import timing

CLUSTER = {
    "cluster_id": "madeup",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [
        {"id": "oak", "namespace": "shared-serving", "model": "oak-model",
         "server_label": {"name": "llm_d_ai_guide", "value": "oak-guide"},
         "inference_pool": "oak-pool", "expected_servers": 2, "gpu_type": "MADE-UP GPU"},
        {"id": "elm", "namespace": "shared-serving", "model": "elm-model",
         "server_label": {"name": "llm_d_ai_guide", "value": "elm-guide"},
         "inference_pool": "elm-pool", "expected_servers": 2, "gpu_type": "MADE-UP GPU"},
        {"id": "pine", "namespace": "pine-serving", "model": "pine-model",
         "inference_pool": "pine-pool", "expected_servers": 2, "gpu_type": "MADE-UP GPU"},
    ],
    "epps": [
        {"name": "oak-epp-v2", "pool": "oak", "role": "active"},
        {"name": "oak-epp-v1", "pool": "oak", "role": "spare"},
        {"name": "elm-epp-v1", "pool": "elm", "role": "active"},
        {"name": "pine-epp-v1", "pool": "pine", "role": "active"},
    ],
}
POOLS = [p["id"] for p in CLUSTER["pools"]]
NS = {p["id"]: p["namespace"] for p in CLUSTER["pools"]}
EPP = {"oak": "oak-epp-v2", "elm": "elm-epp-v1", "pine": "pine-epp-v1"}
LABEL = {"oak": "oak-guide", "elm": "elm-guide"}


def goals_for(pool: str) -> list[dict[str, Any]]:
    return [
        {"id": "errors", "what": "Under 0.2% of requests fail.",
         "metric": "llm_d_epp_request_error_total / llm_d_epp_request_total",
         "target": "< 0.2 %", "priority": 1},
        {"id": "ttft-p95", "what": "TTFT p95 on prefill pods under 5 s.",
         "metric": "vllm_time_to_first_token_seconds (role prefill)", "target": "< 5 s",
         "priority": 2},
        {"id": "tpot-p50", "what": "TPOT p50 on decode pods under 30 ms.",
         "metric": "vllm_request_time_per_output_token_seconds (role decode)",
         "target": "< 30 ms", "priority": 3},
        {"id": "prefill-waste", "what": "Idle prefill capacity under 3 pods.",
         "metric": "headroom HL-002-prefill-kv-imbalance effective_pods", "target": "< 3",
         "priority": 4},
    ]


def write_workspace(ws: Path, *, objective: bool = True, waste: Optional[str] = None) -> Path:
    """`waste`: each pool's waste state ("on", "off"), or None for no waste
    key. With no key, a flag that links only to waste waits for the pool's
    waste question (#494)."""
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER, sort_keys=False))
    if objective:
        doc = {"status": "draft", "source": "interview", "pools": {
            p: {"priorities": ["reliability", "latency", "cost", "throughput"],
                "goals": goals_for(p), "constraints": [], "changes_allowed": ["config"],
                **({"waste": {"state": waste, "by": "Avery", "at": "2026-11-01"}}
                   if waste else {})}
            for p in POOLS}}
        (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    return ws


def _gz(path: Path, results: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": results}}
    path.write_bytes(gzip.compress(json.dumps(body).encode()))


def _ramp(day: str, total: float, steps: int = 4, start: float = 100.0) -> list[list]:
    t0 = timing.parse_moment(f"{day}T00:00:00Z").timestamp()
    return [[t0 + i * 3600, str(start + total * i / steps)] for i in range(steps + 1)]


def counter(day: str, labels: Mapping[str, str], total: float) -> dict[str, Any]:
    return {"metric": dict(labels), "values": _ramp(day, total)}


def write_series(snap: Path, day: str, *, errors: Mapping[str, tuple[float, float]],
                 ttft: Mapping[str, Mapping[float, float]],
                 tpot: Optional[Mapping[str, Mapping[float, float]]] = None,
                 drop: Iterable[str] = (), role_label: bool = True,
                 pod: str = "{pool}-{role}-0") -> None:
    """errors: pool -> (requests, errors). ttft/tpot: pool -> le -> count over
    the day (cumulative buckets). Metrics in `drop` are left out. Without
    `role_label` the server series carry no role label (some clusters'
    Prometheus does not copy it); `pod` names each pool's server."""
    drop = set(drop)
    req, err = [], []
    for pool, (r, e) in errors.items():
        lab = {"app_kubernetes_io_name": EPP[pool], "namespace": NS[pool]}
        req.append(counter(day, lab, r))
        err.append(counter(day, lab, e))
        # A spare EPP's own counts never count toward the pool.
        if pool == "oak":
            spare = {"app_kubernetes_io_name": "oak-epp-v1", "namespace": NS[pool]}
            req.append(counter(day, spare, 1000.0))
            err.append(counter(day, spare, 900.0))
    if "llm_d_epp_request_total" not in drop:
        _gz(snap / "series" / "llm_d_epp_request_total" / "0000.json.gz", req)
    if "llm_d_epp_request_error_total" not in drop:
        _gz(snap / "series" / "llm_d_epp_request_error_total" / "0000.json.gz", err)
    for metric, role, data in (("vllm_time_to_first_token_seconds_bucket", "prefill", ttft),
                               ("vllm_request_time_per_output_token_seconds_bucket", "decode",
                                tpot or {})):
        if metric in drop or not data:
            continue
        rows = []
        for pool, buckets in data.items():
            for le, n in buckets.items():
                lab = {"__name__": metric, "namespace": NS[pool],
                       "le": "+Inf" if le == float("inf") else str(le),
                       "pod": pod.format(pool=pool, role=role)}
                if role_label:
                    lab["llm_d_ai_role"] = role
                if pool in LABEL:
                    lab["llm_d_ai_guide"] = LABEL[pool]
                rows.append(counter(day, lab, n))
        _gz(snap / "series" / metric / "0000.json.gz", rows)


def rule_pack_doc(pool: str, verdicts: Iterable[tuple[str, str]]) -> dict[str, Any]:
    return {"header": {"pool_id": pool}, "verdicts": [
        {"id": rid, "verdict": level, "title": f"made-up {rid}", "tags": [],
         "confidence": "high", "explain": f"{rid} said {level}", "value_fmt": "1"}
        for rid, level in verdicts]}


def peer_doc(findings: Iterable[Mapping[str, Any]] = (), watch: Iterable[Mapping] = ()):
    return {"findings": list(findings), "watch_candidates": list(watch)}


def peer_finding(pod: str, *, metric: str = "DCGM_FI_DEV_GPU_UTIL", group: str = "role=decode",
                 verdict: str = "HEADROOM", finding_type: str = "peer_outlier",
                 direction: str = "lower_is_idle") -> dict[str, Any]:
    return {"finding_type": finding_type, "direction": direction, "metric": metric,
            "group_key": group, "pod": pod, "verdict": verdict, "confidence": "high",
            "fingerprint": f"pg-{pod}", "evidence": [{"observed": f"{pod} = 70; median 98"}]}


def headroom_doc(*, hl002: Optional[float] = None, suppressed: Optional[str] = None,
                 dark: Iterable[str] = ()) -> dict[str, Any]:
    entries, supp = [], []
    if hl002 is not None:
        entries.append({"entry_id": "HL-002-prefill-kv-imbalance", "title": "Prefill KV imbalance",
                        "headline_unit": "effective_pods", "tier": "modeled", "status": "open",
                        "recoverable": {"effective_pods": {"value": hl002, "tier": "modeled"}}})
    if suppressed:
        supp.append({"entry_id": "HL-002-prefill-kv-imbalance", "status": "suppressed",
                     "suppressed_reason": suppressed})
    return {"entries": entries, "suppressed": supp,
            "dark": [{"entry_id": d, "title": d, "detection": f"{d} absent"} for d in dark]}


def write_day(ws: Path, day: str, *, pools: Iterable[str] = POOLS,
              rules: Optional[Mapping[str, Iterable[tuple[str, str]]]] = None,
              peer: Optional[Mapping[str, Mapping[str, Any]]] = None,
              headroom: Optional[Mapping[str, Mapping[str, Any]]] = None,
              errors: Optional[Mapping[str, tuple[float, float]]] = None,
              ttft: Optional[Mapping[str, Mapping[float, float]]] = None,
              tpot: Optional[Mapping[str, Mapping[float, float]]] = None,
              stopped: Iterable[str] = (), drop: Iterable[str] = (),
              missing_tools: Mapping[str, Iterable[str]] = {}, role_label: bool = True,
              pod: str = "{pool}-{role}-0") -> Path:
    """One made-up snapshot with a verdict of record and raw data."""
    pools = list(pools)
    snap = ws / "snapshots" / day
    stopped = set(stopped)
    summary = {"schema": "detect-run/1", "cluster_id": "madeup", "snapshot_id": day,
               "pools": {}, "cluster_checks": {"traffic": {"pools": {}, "cluster": {
                   "total_traffic": 300.0,
                   "epps": [{"display": EPP[p], "namespace": NS[p], "pool": p,
                             "traffic": 100.0} for p in pools]}}},
               "changes": []}
    for p in pools:
        summary["pools"][p] = {"traffic_status": "unknown" if p in stopped else "ok",
                               "epp_rules_stopped": p in stopped,
                               "epps_in_use": [] if p in stopped else [EPP[p]]}
        summary["cluster_checks"]["traffic"]["pools"][p] = {
            "pool_share_of_cluster": 1 / len(pools),
            "reasons": ([f"no EPP of pool {p} carries traffic"] if p in stopped else
                        [f"{EPP[p]} carries 100.0% of pool {p}'s EPP traffic"]),
            "shares": {EPP[p]: 0.0 if p in stopped else 1.0}}
        base = snap / "verdict" / p
        docs = {"rule_pack": rule_pack_doc(p, (rules or {}).get(p, [])),
                "peer_group": (peer or {}).get(p) or peer_doc(),
                "headroom": (headroom or {}).get(p) or headroom_doc()}
        names = {"rule_pack": "verdicts.json", "peer_group": "findings.json",
                 "headroom": "opportunities.json"}
        for tool, doc in docs.items():
            if tool in set(missing_tools.get(p, ())):
                continue
            (base / tool).mkdir(parents=True, exist_ok=True)
            (base / tool / names[tool]).write_text(json.dumps(doc))
    (snap / "verdict").mkdir(parents=True, exist_ok=True)
    (snap / "verdict" / "summary.json").write_text(json.dumps(summary))
    record = {"schema": "snapshot/1", "snap_id": day, "cluster_id": "madeup", "files": {},
              "pools": [{"pool_id": p, "variables": {
                  "server_label": ({"name": "llm_d_ai_guide", "value": LABEL[p]}
                                   if p in LABEL else None)}} for p in POOLS]}
    write_series(snap, day, errors=errors or {p: (10000.0, 5.0) for p in pools},
                 ttft=ttft or {p: {0.5: 50.0, 1.0: 90.0, 2.0: 100.0, float("inf"): 100.0}
                               for p in pools},
                 tpot=tpot, drop=drop, role_label=role_label, pod=pod)
    from ascender.snapshot import manifest
    record["files"] = manifest.fingerprints(snap)
    (snap / "snapshot.json").write_text(json.dumps(record, sort_keys=True))
    return snap
