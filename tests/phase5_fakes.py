"""Made-up snapshots for the Phase 5 change-signal tests: cluster config,
versions, series counts and the verdict's cluster checks, built by hand.

The cluster is phase3_fakes' (oak and elm share `shared-serving`; pine
has `pine-serving`). No real names, no network.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import phase3_fakes as fk
from ascender.cases import store
from ascender.collect import redact

WITHHELD = redact.WITHHELD


def vllm_script(max_seqs: int = 64, block: int = 64) -> str:
    return ("set -euo pipefail\n"
            "exec vllm serve made-up-model \\\n"
            f"  --max-num-seqs {max_seqs} \\\n"
            f"  --block-size {block} \\\n"
            "  --port 8000\n")


def lws(name: str, role: str, *, guide: Optional[str] = None, script: Optional[str] = None,
        env: Optional[list[dict[str, Any]]] = None, image: str = "example.invalid/vllm:1") -> dict:
    labels = {"llm-d.ai/role": role}
    if guide:
        labels["llm-d.ai/guide"] = guide
    return {"metadata": {"name": name, "labels": {"app": name}},
            "spec": {"replicas": 2, "leaderWorkerTemplate": {"size": 2, "workerTemplate": {
                "metadata": {"labels": labels},
                "spec": {"containers": [{
                    "name": "vllm", "image": image, "command": ["/bin/bash", "-c"],
                    "args": [script or vllm_script()],
                    "env": env if env is not None else [{"name": "MAX_NUM_SEQS",
                                                         "value": WITHHELD}]}]}}}},
            "status": {"replicas": 2}}


def epp_deploy(name: str, pool_name: str, *, args: Iterable[str] = ()) -> dict:
    return {"metadata": {"name": name, "labels": {"app.kubernetes.io/name": name},
                         "resourceVersion": "1"},
            "spec": {"replicas": 1, "template": {
                "metadata": {"labels": {"app.kubernetes.io/name": name,
                                        "llm-d.ai/component": "epp"}},
                "spec": {"containers": [{
                    "name": "epp", "image": "example.invalid/epp:1",
                    "args": ["--pool-name", pool_name, "--config-file", "/config/routing.yaml",
                             *args]}],
                    "volumes": [{"name": "cfg", "configMap": {"name": name}}]}}}}


def configmap(name: str, data: Mapping[str, str]) -> dict:
    return {"metadata": {"name": name}, "data": dict(data)}


def base_config() -> dict[str, dict[str, list[dict]]]:
    """namespace -> type -> items: one EPP and one decode LWS per pool."""
    return {
        "pine-serving": {
            "deployments": [epp_deploy("pine-epp-v1", "pine-pool")],
            "leaderworkersets": [lws("pine-abc123-decode", "decode"),
                                 lws("pine-abc123-prefill", "prefill")],
            "configmaps": [configmap("pine-epp-v1", {"routing.yaml": "plugins:\n- prefix\n"})],
            "statefulsets": [{"metadata": {"name": "pine-abc123-decode-0", "ownerReferences": [
                {"kind": "Pod", "name": "pine-abc123-decode-0"}]}, "spec": {"x": 1}}],
            "services": [{"metadata": {"name": "pine-svc"},
                          "spec": {"clusterIP": "10.0.0.1", "ports": [{"name": "http",
                                                                        "port": 8000}]}}],
        },
        "shared-serving": {
            "deployments": [epp_deploy("oak-epp-v2", "oak-pool"),
                            epp_deploy("elm-epp-v1", "elm-pool")],
            "leaderworkersets": [lws("oak-1-decode", "decode", guide="oak-guide"),
                                 lws("elm-1-decode", "decode", guide="elm-guide")],
            "configmaps": [], "statefulsets": [], "services": [],
        },
    }


def versions(vllm: str = "sha256:aaa", epp: str = "sha256:eee") -> dict[str, Any]:
    pools = {}
    for p in fk.POOLS:
        pools[p] = {"decode": [{"container": "vllm", "image": "example.invalid/vllm@" + vllm,
                                "image_id": "example.invalid/vllm@" + vllm}],
                    "epp": [{"container": "epp", "image": "example.invalid/epp@" + epp,
                             "image_id": "example.invalid/epp@" + epp}]}
    return {"captured_at": "2026-10-22T04:00:00Z", "pools": pools, "supplied": []}


NAMES = ["llm_d_epp_request_total", "vllm:kv_cache_usage_perc", "vllm:old_metric_total"]


def series_count(day: str, counts: Mapping[str, int], asked: Iterable[str] = NAMES,
                 ok: bool = True) -> dict[str, Any]:
    q = ('count by (metric) (label_replace({__name__=~"^(' + "|".join(asked)
         + ')$", namespace="pine-serving"}, "metric", "$1", "__name__", "(.+)"))')
    return {"ok": ok, "error": None if ok else "HTTP 500", "http_status": 200 if ok else 500,
            "question": {"query": q, "label": "series_count", "time": f"{day}T23:59:59Z"},
            "body": {"data": {"result": [{"metric": {"metric": n}, "value": [0, str(v)]}
                                         for n, v in counts.items()]}} if ok else None}


def cluster_checks(*, new_pools: Iterable[tuple[str, str]] = (), traffic_ok: bool = True,
                   servers_ok: bool = True, statuses: Optional[Mapping[str, str]] = None,
                   no_servers: Iterable[str] = ()) -> dict[str, Any]:
    statuses = dict(statuses or {})
    pools = {}
    for p in fk.POOLS:
        st = statuses.get(p, "ok")
        b = {"status": st, "epps": [fk.EPP[p]], "expected_epps": [fk.EPP[p]],
             "declared_active": [fk.EPP[p]], "changes": [], "to_confirm": [], "reasons": [],
             "shares": {fk.EPP[p]: 1.0}}
        if st == "adapted":
            b["epps"] = [f"{p}-epp-v9"]
            b["changes"] = [f"active EPP changed from {fk.EPP[p]} to {p}-epp-v9"]
            b["to_confirm"] = [f"EPP {p}-epp-v9 is not in cluster.yaml; add it to pool {p}"]
            b["shares"] = {fk.EPP[p]: 0.0, f"{p}-epp-v9": 1.0}
        if st == "mixed":
            b["epps"] = [fk.EPP[p], f"{p}-epp-v9"]
            b["reasons"] = ["traffic is split"]
            b["shares"] = {fk.EPP[p]: 0.5, f"{p}-epp-v9": 0.5}
        pools[p] = b
    findings = [{"kind": "possible_new_pool", "namespace": ns, "inference_pool": ip,
                 "epps": [f"{ns}/{ip}"], "traffic": 100.0,
                 "message": f"namespace {ns}: possible new pool {ip}"} for ns, ip in new_pools]
    epps = [{"namespace": fk.NS[p], "name": fk.EPP[p], "display": fk.EPP[p], "traffic": 100.0,
             "pool": p, "inference_pools": [f"{p}-pool"]} for p in fk.POOLS]
    epps.append({"namespace": "far-serving", "name": "", "display": "far-serving/far-router",
                 "traffic": None, "pool": None, "inference_pools": ["far-router"]})
    return {"traffic": {"pools": pools, "cluster": {
                "inputs": {"traffic": "ok" if traffic_ok else "reply not recorded",
                           "epp_pools": "ok"},
                "epps": epps, "findings": findings}},
            "servers": {"inputs": {"by_label": "ok" if servers_ok else "reply not recorded"},
                        "pools": {p: {"namespace": fk.NS[p],
                                      "servers_counted": 0 if p in no_servers else 2,
                                      "expected_servers": 2} for p in fk.POOLS},
                        "unassigned": [], "in_two_pools": []}}


def write_snapshot(ws: Path, day: str, *, config: Optional[Mapping] = None,
                   versions_doc: Optional[Mapping] = None, counts: Optional[Mapping] = None,
                   checks: Optional[Mapping] = None,
                   not_collected: Iterable[Mapping[str, str]] = ()) -> Path:
    """One made-up snapshot. A part given as None is left out (not collected),
    with a not-collected entry saying "captured late"."""
    snap = ws / "snapshots" / day
    snap.mkdir(parents=True, exist_ok=True)
    nc = list(not_collected)
    if config is not None:
        for ns, types in config.items():
            for rtype, items_ in types.items():
                p = snap / "cluster-config" / ns / f"{rtype}.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"items": items_}))
    else:
        nc.append({"pool": "_cluster", "what": "cluster-config", "why": "captured late"})
    if versions_doc is not None:
        (snap / "versions.json").write_text(json.dumps(versions_doc))
    else:
        nc.append({"pool": "_cluster", "what": "versions", "why": "captured late"})
    if counts is not None:
        (snap / "series-count.json").write_text(json.dumps(counts))
    if checks is not None:
        (snap / "verdict").mkdir(parents=True, exist_ok=True)
        (snap / "verdict" / "summary.json").write_text(json.dumps(
            {"snapshot_id": day, "cluster_checks": checks, "pools": {}}))
    (snap / "not_collected.json").write_text(json.dumps(nc))
    (snap / "snapshot.json").write_text(json.dumps({"schema": "snapshot/1", "snap_id": day,
                                                     "cluster_id": "madeup"}))
    return snap


def closed_case(ws: Path, case_id: str, *, pool: str, signals: Iterable[Mapping[str, Any]],
                last_seen: str, closed_as: str = "nothing-to-do", status: str = "closed",
                baseline: Optional[str] = None,
                conditions: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=case_id, cluster_id="madeup", pool_id=pool,
                       namespace=fk.NS[pool], title=f"made-up {case_id}",
                       cause_label="made-up-cause", baseline={"snapshot_id": baseline or last_seen},
                       goal={"goal_id": None}, opened_by="test", opened_from="signals",
                       at="2026-10-20T00:00:00Z")
    c["conditions"] = dict(conditions or {})
    for i, key in enumerate(signals):
        k = dict(key, pool=pool, cluster="madeup")
        store.add_signal(c, {"fingerprint": f"sig-{case_id}-{i}", "key": k,
                             "snapshot_id": last_seen, "level": "warn"})
    if status == "closed":
        c["status"], c["stage"] = "closed", "closed"
        c["closed"] = {"as": closed_as, "reason": "made-up reason", "who": "the owner",
                       "source": "chat", "at": "2026-10-20T00:00:00Z"}
    q.save(c)
    return c


def changed(config: Mapping, ns: str, rtype: str, name: str, fn) -> dict:
    """A copy of `config` with one object changed by fn(obj)."""
    out = copy.deepcopy(dict(config))
    for obj in out[ns][rtype]:
        if obj["metadata"]["name"] == name:
            fn(obj)
    return out
