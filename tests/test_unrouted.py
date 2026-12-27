"""Servers in no endpoint list (issue 177 step 3, Rule 2): their names and
GPU-hours from the day's stored raw series (ascender/unrouted.py), and the
servers check on a day scoped by the endpoint lists.

Every name, day and number here is made up; the series are written under
tmp_path the way the recorder stores them. No test reads a workspace, the
home folder or the network.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import test_provisional_pools as tp
import test_router_facts_step0 as s0
from ascender import blindness, detect, unrouted
from ascender.changes import pools as change_pools
from detectors.core import scope, timing

T0 = 1_700_000_000.0


def _series(snap: Path, metric: str, rows, name: str = "0000.json.gz") -> None:
    """rows: (labels, number of 30 s points)."""
    folder = snap / "series" / metric.replace(":", "_")
    folder.mkdir(parents=True, exist_ok=True)
    result = [{"metric": dict(lab), "values": [[T0 + 30 * i, "1"] for i in range(n)]}
              for lab, n in rows]
    doc = {"body": {"status": "success", "data": {"resultType": "matrix", "result": result}}}
    (folder / name).write_bytes(gzip.compress(json.dumps(doc).encode()))


def _vllm(snap: Path, *pods, name: str = "0000.json.gz") -> None:
    _series(snap, unrouted.VLLM_METRIC, [({"namespace": ns, "pod": p}, 3) for ns, p in pods],
            name)


def _dcgm(snap: Path, rows, name: str = "0000.json.gz") -> None:
    """rows: (namespace, pod, gpu, points)."""
    _series(snap, unrouted.GPU_METRIC,
            [({"exported_namespace": ns, "exported_pod": p, "gpu": g}, n) for ns, p, g, n in rows],
            name)


def test_seen_pods_are_read_per_namespace(tmp_path):
    _vllm(tmp_path, ("ns1", "srv-a-0"), ("ns1", "srv-old-0"), ("ns9", "srv-z-0"))
    _vllm(tmp_path, ("ns2", "srv-b-0"), name="0000.ns2.json.gz")
    assert unrouted.seen_pods(tmp_path, ["ns1", "ns2"]) == {
        "ns1": {"srv-a-0", "srv-old-0"}, "ns2": {"srv-b-0"}}
    assert unrouted.seen_pods(tmp_path / "none", ["ns1"]) == {}


def test_gpu_hours_are_the_steps_with_a_point_times_30_s(tmp_path):
    _dcgm(tmp_path, [("ns1", "srv-old-0", "0", 120), ("ns1", "srv-old-0", "1", 120),
                     ("ns1", "srv-a-0", "0", 2880)])
    # The same GPU in a second chunk: its steps are counted once.
    _dcgm(tmp_path, [("ns1", "srv-old-0", "0", 120)], name="0100.json.gz")
    got, why = unrouted.gpu_hours(tmp_path, {"ns1": ["srv-old-0"]})
    assert why is None
    assert got == {"ns1": {"gpus": 2, "gpu_hours": 2.0}}


def test_namespace_qualified_files_are_filtered_by_label(tmp_path):
    _dcgm(tmp_path, [("ns2", "srv-old-0", "0", 240)], name="0000.ns2.json.gz")
    _dcgm(tmp_path, [("ns1", "srv-old-0", "0", 120)], name="0000.ns1.json.gz")
    got, _ = unrouted.gpu_hours(tmp_path, {"ns1": ["srv-old-0"]})
    assert got == {"ns1": {"gpus": 1, "gpu_hours": 1.0}}


def test_no_gpu_data_is_not_known_never_zero(tmp_path):
    got, why = unrouted.gpu_hours(tmp_path, {"ns1": ["srv-old-0"]})
    assert got is None and why == unrouted.NO_GPU_DATA
    _dcgm(tmp_path, [("ns1", "srv-a-0", "0", 10)])
    got, _ = unrouted.gpu_hours(tmp_path, {"ns1": ["srv-old-0"]})
    assert got["ns1"]["gpu_hours"] is None and "none of these pods" in got["ns1"]["gpu_why"]
    block = {"namespaces": {"ns1": {"state": "unrouted", "pods": ["srv-old-0"]}}}
    unrouted.add_gpu(block, tmp_path)
    assert block["gpu_hours"] is None and "ns1" in block["gpu_why"]


def test_a_pod_without_a_gpu_series_makes_the_namespace_not_known(tmp_path):
    # srv-old-1 has no stored GPU series: its GPU-hours are not known, so
    # the namespace's sum and the cluster total are not known either.
    _dcgm(tmp_path, [("ns1", "srv-old-0", "0", 120)])
    got, why = unrouted.gpu_hours(tmp_path, {"ns1": ["srv-old-0", "srv-old-1"]})
    assert why is None
    assert got["ns1"]["gpus"] is None and got["ns1"]["gpu_hours"] is None
    assert "srv-old-1" in got["ns1"]["gpu_why"] and "srv-old-0" not in got["ns1"]["gpu_why"]
    block = {"namespaces": {"ns1": {"state": "unrouted", "pods": ["srv-old-0", "srv-old-1"]}}}
    unrouted.add_gpu(block, tmp_path)
    assert block["gpu_hours"] is None and "ns1" in block["gpu_why"]


def test_the_cluster_total_adds_the_unrouted_namespaces(tmp_path):
    _dcgm(tmp_path, [("ns1", "srv-old-0", "0", 120), ("ns2", "srv-q-0", "0", 240)])
    block = {"namespaces": {"ns1": {"state": "unrouted", "pods": ["srv-old-0"]},
                            "ns2": {"state": "unrouted", "pods": ["srv-q-0"]},
                            "ns3": {"state": "not_placed", "servers": 2, "epps": []}}}
    unrouted.add_gpu(block, tmp_path)
    assert block["gpu_hours"] == 3.0 and block["gpu_why"] is None
    assert block["namespaces"]["ns2"] == {"state": "unrouted", "pods": ["srv-q-0"],
                                          "gpus": 1, "gpu_hours": 2.0}
    assert "gpus" not in block["namespaces"]["ns3"]
    # Pods whose names are not known: the total is not known either.
    block = {"namespaces": {"ns1": {"state": "names_not_known", "why": "x"}}}
    unrouted.add_gpu(block, tmp_path)
    assert block["gpu_hours"] is None and "ns1" in block["gpu_why"]
    # Nothing in no list: a real zero.
    block = {"namespaces": {}}
    assert unrouted.add_gpu(block, tmp_path)["gpu_hours"] == 0


def _list_day_checks(ws: Path) -> dict:
    cluster = scope.load_cluster(ws / "cluster.yaml")
    snap = ws / "snapshots" / s0.D2
    return detect.cluster_checks(cluster, rm=timing.RunMoment.of(timing.moment_for_day(s0.D2)),
                                 snapshot=snap)


def test_a_list_day_names_the_stray_and_asks_nothing(tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    ws = tp.make_ws(tmp_path / "ws")
    snap = ws / "snapshots" / s0.D2
    pods = [("ns1", f"srv-a-{i}") for i in range(4)] + [("ns1", "srv-old-0")]
    _vllm(snap, *pods)
    _dcgm(snap, [("ns1", "srv-old-0", "0", 2880), ("ns1", "srv-old-0", "1", 2880)])
    checks = _list_day_checks(ws)
    un = checks["servers"]["unrouted"]
    assert un["namespaces"]["ns1"] == {"state": "unrouted", "pods": ["srv-old-0"], "gpus": 2,
                                       "gpu_hours": 48.0}
    assert un["gpu_hours"] is None    # ns2's pods have no stored series: not known
    assert un["namespaces"]["ns2"]["state"] == "names_not_known"
    assert checks["servers"]["unassigned"] == []
    cluster = scope.load_cluster(ws / "cluster.yaml")
    assert not [c for c in detect.changes_from_checks(cluster, checks)
                if c["kind"] == "server_in_no_pool"]
    # The change step sees no server in no pool, and names the namespace as
    # holding strays (pick-up does not retire a pool there).
    p = tmp_path / "day" / "verdict" / "summary.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"cluster_checks": checks}, default=str))
    facts = change_pools.pool_facts(p.parent.parent)
    assert not [k for k in facts["things"] if k.startswith("server-in-no-pool")]
    assert facts["strays_in"] == ["ns1"]
    words = "\n".join(blindness.unrouted_lines(checks["servers"]))
    assert ("- 1 pod in no endpoint list we saw (namespace ns1): srv-old-0. No router Ascender "
            "sees sends it requests, so it is in no pool. It held 2 GPUs for 48.0 GPU-hours, "
            "counted as unrouted waste, not as any pool's.") in words
    assert "- Pods in no endpoint list (namespace ns2): not known;" in words
    assert "- Unrouted waste, whole cluster: not known" in words
