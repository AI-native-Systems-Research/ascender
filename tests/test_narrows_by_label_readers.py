"""Readers of saved rows for a pool that sits next to an InferencePool the
owner did not pick (issue #405). Made-up data only.

Pool maple is alone in cluster.yaml for maple-serving and declares a
server_label. The namespace also holds beta, an InferencePool nobody
picked, with its own servers, GPUs and router. Each reader takes only
maple's rows, as `collect.infer.pod_pools` and `discover.servers_counted`
already do.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8
from ascender.rules import costdraft, discover, library, onboard
from detectors.core import scope, traffic

DAY = f8.days(1)[0]
NS = "maple-serving"
KV = "vllm:kv_cache_usage_perc"
GPU = "DCGM_FI_DEV_GPU_UTIL"


def _pods(snap: Path) -> None:
    """The day's saved pod list: two maple servers and two of beta's."""
    folder = snap / "cluster-config" / NS
    folder.mkdir(parents=True, exist_ok=True)
    items = [{"metadata": {"name": f"{p}-srv-{i}", "labels": {"llm_d_ai_guide": f"{p}-guide"}}}
             for p in ("maple", "beta") for i in range(2)]
    (folder / "pods.json").write_text(json.dumps({"items": items}), encoding="utf-8")


def _count(snap: Path, n: int) -> None:
    """The namespace's series count says `n` GPU series: all of them, beta's too."""
    p = snap / f"series-count.{NS}.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    for r in doc["body"]["data"]["result"]:
        if r["metric"]["metric"] == GPU:
            r["value"][1] = str(n)
    p.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    doc = copy.deepcopy(f8.CLUSTER)
    doc["pools"][0]["server_label"] = {"name": "llm_d_ai_guide", "value": "maple-guide"}
    (w / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    monkeypatch.setitem(f8.NS, "beta", NS)
    monkeypatch.setitem(f8.EPP, "beta", "beta-epp")
    monkeypatch.setitem(f8.GUIDE, "beta", "beta-guide")
    rows = f8.default_cluster_rows()
    rows["traffic"].append(({"namespace": NS, traffic.EPP_LABEL: "beta-epp"}, 500.0))
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    snap = f8.write_day(w, DAY, {KV: {"maple": "gauge", "beta": "gauge"},
                                 GPU: {"maple": "gauge", "beta": "gauge"}},
                        counted=names, cluster_rows=rows,
                        epps_in_use={p: [f8.EPP[p]] for p in ("maple", "oak", "elm")})
    _pods(snap)
    return w


def _cluster(ws):
    return scope.load_cluster(ws / "cluster.yaml")


def test_census_counts_only_the_pools_own_vllm_series(ws):
    cen = discover.metric_census(ws, _cluster(ws), "maple", days=[DAY], names=[KV], workers=1)
    assert cen["metrics"][KV]["series"] == 2          # beta's two are left out


def test_census_counts_only_the_pools_own_gpu_series(ws):
    cen = discover.metric_census(ws, _cluster(ws), "maple", days=[DAY], names=[GPU], workers=1)
    assert cen["metrics"][GPU]["series"] == 2


def test_census_takes_every_gpu_series_when_the_day_saved_no_pod_list(ws):
    (ws / "snapshots" / DAY / "cluster-config" / NS / "pods.json").unlink()
    cen = discover.metric_census(ws, _cluster(ws), "maple", days=[DAY], names=[GPU], workers=1)
    assert cen["metrics"][GPU]["series"] == 4         # as before: no way to tell them apart


def test_cost_draft_takes_only_the_pools_own_requests(ws):
    out = costdraft.draft(ws, "maple", day=DAY)
    doc = yaml.safe_load(Path(out["path"]).read_text(encoding="utf-8"))
    assert doc["traffic"]["requests_per_second"] == round(900 / 86400, 3)   # not 1400


def test_cost_draft_reads_gpu_facts_from_the_pools_own_pods(ws):
    snap = ws / "snapshots" / DAY
    f8._gz(snap / "series" / "DCGM_FI_DEV_GPU_UTIL" / "0000.json.gz", [
        {"metric": {"exported_namespace": NS, "exported_pod": pod, "gpu": g, "modelName": m},
         "values": [[0, "50"]]}
        for pod, g, m in [("maple-srv-0", "0", "GPU-X"), ("maple-srv-0", "1", "GPU-X"),
                          ("maple-srv-1", "0", "GPU-X"), ("maple-srv-1", "1", "GPU-X"),
                          ("beta-srv-0", "0", "GPU-Y"), ("beta-srv-1", "0", "GPU-Y")]])
    out = costdraft.draft(ws, "maple", day=DAY)
    fleet = yaml.safe_load(Path(out["path"]).read_text(encoding="utf-8"))["fleet"]
    assert fleet["gpu_model"] == "GPU-X"              # not beta's GPU-Y mixed in
    assert fleet["gpus_per_pod"] == 2                 # not {1, 2}


def test_onboarding_fit_takes_the_pools_own_gpu_series(ws, monkeypatch):
    _count(ws / "snapshots" / DAY, 4)
    seen = {}
    real = onboard.lib_mod.pool_facts

    def spy(**kw):
        seen.update(kw)
        return real(**kw)

    monkeypatch.setattr(onboard.lib_mod, "pool_facts", spy)
    onboard.onboard(ws, "maple", workers=1)
    assert seen["gpu_series"] == 2                    # the namespace count says 4
