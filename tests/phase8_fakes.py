"""A made-up workspace for the Phase 8 rule tests. No real names, no network.

Pool `maple` has its own namespace; pools `oak` and `elm` share one and are
told apart by the server label `llm_d_ai_guide`. Each stored day holds:

    series/<metric>/0000.json.gz   raw data, as the recorder saves it
    series-count.<namespace>.json  the day's series count, per namespace
    snapshot.json                  the moment and each pool's EPPs in use
    replies/replies.jsonl          the cluster-wide pool questions
    verdict/<pool>/rule_pack/verdicts.json   (when asked for)
"""
from __future__ import annotations

import gzip
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from detectors.core import replies, timing, traffic

CLUSTER = {
    "cluster_id": "madeup",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [
        {"id": "maple", "namespace": "maple-serving", "model": "maple-model",
         "inference_pool": "maple-pool", "expected_servers": 4, "gpu_type": "MADE-UP GPU",
         "expected_pods": {"prefill": 2, "decode": 2}},
        {"id": "oak", "namespace": "shared-serving", "model": "oak-model",
         "server_label": {"name": "llm_d_ai_guide", "value": "oak-guide"},
         "inference_pool": "oak-pool", "expected_servers": 2, "gpu_type": "MADE-UP GPU",
         "expected_pods": {"prefill": 1, "decode": 1}},
        {"id": "elm", "namespace": "shared-serving", "model": "elm-model",
         "server_label": {"name": "llm_d_ai_guide", "value": "elm-guide"},
         "inference_pool": "elm-pool", "expected_servers": 2, "gpu_type": "MADE-UP GPU",
         "expected_pods": {"prefill": 1, "decode": 1}},
    ],
    "epps": [
        {"name": "maple-epp-v2", "pool": "maple", "role": "active"},
        {"name": "maple-epp-v1", "pool": "maple", "role": "spare"},
        {"name": "oak-epp-v1", "pool": "oak", "role": "active"},
        {"name": "elm-epp-v1", "pool": "elm", "role": "active"},
    ],
}
NS = {"maple": "maple-serving", "oak": "shared-serving", "elm": "shared-serving"}
EPP = {"maple": "maple-epp-v2", "oak": "oak-epp-v1", "elm": "elm-epp-v1"}
GUIDE = {"maple": "maple-guide", "oak": "oak-guide", "elm": "elm-guide"}
FIRST_DAY = "2026-10-01"


def days(n: int, first: str = FIRST_DAY) -> list[str]:
    d = date.fromisoformat(first)
    return [(d + timedelta(days=i)).isoformat() for i in range(n)]


def write_workspace(ws: Path, *, objective: bool = True, fitted: Optional[dict] = None) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER, sort_keys=False), encoding="utf-8")
    if objective:
        (ws / "objective.yaml").write_text(yaml.safe_dump({
            "status": "draft", "pools": {"maple": {
                "priorities": ["reliability", "latency", "cost", "throughput"],
                "goals": [
                    {"id": "errors", "metric": "llm_d_epp_request_error_total / "
                     "llm_d_epp_request_total", "target": "< 0.2 %", "priority": 1},
                    {"id": "e2e-p95", "metric": "vllm_e2e_request_latency_seconds (role decode)",
                     "target": "< 60 s", "priority": 2},
                    {"id": "prefill-waste", "metric": "headroom HL-002 effective_pods",
                     "target": "< 3", "priority": 3}]}}}, sort_keys=False), encoding="utf-8")
    if fitted is not None:
        (ws / "rules").mkdir(exist_ok=True)
        (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted, sort_keys=False),
                                                  encoding="utf-8")
    return ws / "cluster.yaml"


def _moment(day: str) -> str:
    return timing.moment_for_day(day)


def _epoch(day: str) -> int:
    return int(timing.RunMoment.of(_moment(day)).epoch)


def _gz(path: Path, results: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": results}}
    path.write_bytes(gzip.compress(json.dumps(body).encode("utf-8"), mtime=0))


def labels_for(metric: str, pool: str, i: int, *, epp: Optional[str] = None) -> dict[str, str]:
    lab = {"__name__": metric}
    if metric.startswith("DCGM_"):
        lab.update({"exported_namespace": NS[pool], "exported_pod": f"{pool}-srv-{i}",
                    "gpu": str(i)})
    elif metric.startswith("llm_d_epp_"):
        lab.update({"namespace": NS[pool], traffic.EPP_LABEL: epp or EPP[pool],
                    "pod": f"{epp or EPP[pool]}-pod"})
    else:
        role = "prefill" if i % 2 == 0 else "decode"
        lab.update({"namespace": NS[pool], "pod": f"{pool}-srv-{i}",
                    "llm_d_ai_guide": GUIDE[pool], "llm_d_ai_role": role})
    return lab


def series(day: str, *, kind: str, base: float = 10.0, steps: int = 4) -> list[list]:
    """kind: live (a rising counter), zero, flat (a counter that never moves),
    gauge (a moving gauge)."""
    start = _epoch(day) - 86399
    pts = []
    for k in range(steps):
        t = start + k * 3600
        v = {"live": base + 5 * k, "zero": 0.0, "flat": base,
             "gauge": base + (k % 2)}[kind]
        pts.append([t, str(v)])
    return pts


def write_day(ws: Path, day: str, metrics: Mapping[str, Any], *,
              counted: Optional[Iterable[str]] = None,
              epps_in_use: Optional[Mapping[str, list[str]]] = None,
              cluster_rows: Optional[Mapping[str, list[tuple[dict, float]]]] = None) -> Path:
    """One stored day. `metrics`: name -> {pool: kind} or {pool: [(kind, labels)]}.
    `counted`: the names the day's series count asks about (default: every
    name in `metrics`); a counted name with no series for a pool is absent."""
    snap = ws / "snapshots" / day
    for name, per_pool in metrics.items():
        results = []
        for pool, spec in per_pool.items():
            rows = spec if isinstance(spec, list) else [(spec, None)] * 2
            for i, (kind, extra) in enumerate(rows):
                lab = labels_for(name, pool, i)
                lab.update(extra or {})
                results.append({"metric": lab, "values": series(day, kind=kind)})
        if results:
            _gz(snap / "series" / name.replace(":", "_") / "0000.json.gz", results)
    names = sorted(set(counted if counted is not None else metrics))
    (snap).mkdir(parents=True, exist_ok=True)
    # The recorder keeps one series count per namespace on a day that
    # records several (series-count.<namespace>.json).
    for ns in sorted(set(NS.values())):
        pools = {p for p, n in NS.items() if n == ns}
        count_rows = [{"metric": {"metric": n}, "value": [_epoch(day), "2"]}
                      for n in names if any(v for p, v in metrics.get(n, {}).items()
                                            if p in pools)]
        query = ('count by (metric) (label_replace({__name__=~"^(' + "|".join(names)
                 + f')$", namespace="{ns}"}}, "metric", "$1", "__name__", "(.+)"))')
        (snap / f"series-count.{ns}.json").write_text(json.dumps({
            "ok": True, "question": {"query": query, "label": "series_count", "kind": "instant"},
            "body": {"status": "success", "data": {"resultType": "vector",
                                                   "result": count_rows}}}),
            encoding="utf-8")
    use = epps_in_use or {p: [EPP[p]] for p in NS}
    (snap / "snapshot.json").write_text(json.dumps({
        "snap_id": day, "moment": _moment(day), "cluster_id": CLUSTER["cluster_id"],
        "pools": [{"pool_id": p, "variables": {"epps": e}} for p, e in use.items()]}),
        encoding="utf-8")
    write_cluster_replies(snap, day, cluster_rows)
    return snap


def default_cluster_rows() -> dict[str, list[tuple[dict, float]]]:
    t = {"namespace": "maple-serving", traffic.EPP_LABEL: "maple-epp-v2"}
    s = {"namespace": "maple-serving", traffic.EPP_LABEL: "maple-epp-v1"}
    o = {"namespace": "shared-serving", traffic.EPP_LABEL: "oak-epp-v1"}
    e = {"namespace": "shared-serving", traffic.EPP_LABEL: "elm-epp-v1"}
    n = {"namespace": "new-serving"}
    return {
        "traffic": [(t, 900.0), (s, 0.0), (o, 300.0), (e, 200.0), (n, 100.0)],
        "epp_pools": [({**t, "name": "maple-pool"}, 1), ({**s, "name": "maple-pool"}, 1),
                      ({**o, "name": "oak-pool"}, 1), ({**e, "name": "elm-pool"}, 1),
                      ({**n, "name": "new-pool"}, 1)],
        "epp_pools_fallback": [],
        "servers": [({"namespace": "maple-serving", "llm_d_ai_guide": "maple-guide"}, 4),
                    ({"namespace": "shared-serving", "llm_d_ai_guide": "oak-guide"}, 2),
                    ({"namespace": "shared-serving", "llm_d_ai_guide": "elm-guide"}, 2),
                    ({"namespace": "new-serving"}, 1)],
    }


def write_cluster_replies(snap: Path, day: str,
                          rows: Optional[Mapping[str, list[tuple[dict, float]]]] = None) -> None:
    rows = default_cluster_rows() if rows is None else rows
    texts = {"traffic": traffic.TRAFFIC_QUERY, "epp_pools": traffic.EPP_POOL_QUERY,
             "epp_pools_fallback": traffic.EPP_POOL_FALLBACK_QUERY,
             "servers": traffic.SERVERS_BY_LABEL_QUERY}
    out = []
    for key, query in texts.items():
        if key not in rows:
            continue
        body = {"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": lab, "value": [_epoch(day), str(v)]} for lab, v in rows[key]]}}
        out.append(replies.Reply(question=replies.Question(
            tool="extra", label=traffic.QUESTION_LABELS.get(key, key), query=query,
            kind="instant", time=_moment(day), pool="_cluster"),
            captured_at=_moment(day), ok=True, http_status=200, body=body))
    (snap / "replies").mkdir(parents=True, exist_ok=True)
    replies.write_replies(snap / "replies" / "replies.jsonl", out)


def write_verdicts(ws: Path, day: str, pool: str, verdicts: Iterable[Mapping[str, Any]]) -> Path:
    p = ws / "snapshots" / day / "verdict" / pool / "rule_pack" / "verdicts.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"header": {"run_kind": "snapshot"}, "verdicts": list(verdicts)}),
                 encoding="utf-8")
    return p


def verdict(rid: str, level: str, value: Optional[float] = None,
            by_label: Optional[Mapping[str, float]] = None) -> dict[str, Any]:
    v: dict[str, Any] = {"id": rid, "verdict": level, "value": value}
    if by_label:
        v["sub_verdicts"] = [{"label": k, "value": x} for k, x in by_label.items()]
    return v


def write_case(ws: Path, case_id: str, *, pool: str, rules: Iterable[str],
               closed_as: Optional[str], repeats: int = 0) -> None:
    sigs = [{"fingerprint": f"sig-{case_id}-{r}", "key": {"source": "rule_pack", "rule": r,
                                                           "pool": pool}} for r in rules]
    case = {"schema": "case/1", "case_id": case_id, "pool_id": pool, "cluster_id": "madeup",
            "status": "closed" if closed_as else "open",
            "closed": {"as": closed_as} if closed_as else None, "signals": sigs,
            "repeats": [{"snapshot_id": f"day{i}", "fingerprints": [s["fingerprint"]
                                                                    for s in sigs],
                         "how": "exact"} for i in range(repeats)], "also_pools": []}
    p = ws / "cases" / case_id / "case.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(case), encoding="utf-8")


def tree(path: Path) -> dict[str, bytes]:
    """Every file under `path` and its bytes, to prove nothing changed."""
    return {p.relative_to(path).as_posix(): p.read_bytes()
            for p in sorted(Path(path).rglob("*")) if p.is_file()}
