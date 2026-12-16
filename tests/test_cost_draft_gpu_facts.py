"""`ascender rules cost-draft` reads the GPU model and GPUs per pod from DCGM (issue #116).

The draft takes `fleet.gpu_model` and `fleet.gpus_per_pod` from the day's
raw DCGM data when the day covers the pool's namespace. The check once
asked whether the namespace was in the list of days, which is never true,
so DCGM was never read. These tests build one made-up day with a series
count and DCGM results, and check what the draft infers and what it
leaves to the owner. Made-up data only.
"""
from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8
from ascender import unattended
from ascender.rules import costdraft
from detectors.core.tests import helpers

DAY = "2026-11-11"
NS = "maple-serving"
GPU_TYPE = "Madeup GPU M70 48GB"   # cluster-test.yaml's gpu_type
GPUS_OWNER = "fleet.gpus_per_pod: GPUs per server pod"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """The test pool's workspace, with one stored day of saved replies."""
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, w)
    (w / "cluster-test.yaml").rename(w / "cluster.yaml")
    f8.write_cluster_replies(w / "snapshots" / DAY, DAY)
    return w


def _count(ws, ns=NS):
    """The day's series count for a namespace: the day covers it."""
    p = ws / "snapshots" / DAY / f"series-count.{ns}.json"
    p.write_text("{}", encoding="utf-8")


def _dcgm(ws, rows):
    """DCGM GPU-use results: (namespace, pod, gpu, modelName) each."""
    folder = ws / "snapshots" / DAY / "series" / "DCGM_FI_DEV_GPU_UTIL"
    folder.mkdir(parents=True, exist_ok=True)
    result = [{"metric": {"exported_namespace": ns, "exported_pod": pod, "gpu": gpu,
                          "modelName": model},
               "values": [[0, "50"]]} for ns, pod, gpu, model in rows]
    doc = {"body": {"status": "success", "data": {"resultType": "matrix", "result": result}}}
    (folder / "0.json.gz").write_bytes(gzip.compress(json.dumps(doc).encode()))


TWO_BY_TWO = [(NS, "a", "0", "GPU-X"), (NS, "a", "1", "GPU-X"),
              (NS, "b", "0", "GPU-X"), (NS, "b", "1", "GPU-X")]


def _fleet(out):
    return yaml.safe_load(Path(out["path"]).read_text(encoding="utf-8"))["fleet"]


def test_one_model_and_one_count_are_both_read_from_dcgm(ws):
    _count(ws)
    _dcgm(ws, TWO_BY_TWO)
    out = costdraft.draft(ws, "maple", day=DAY)
    assert f"fleet.gpu_model 'GPU-X': DCGM modelName in snapshots/{DAY}/series" in out["inferred"]
    assert "fleet.gpus_per_pod 2: DCGM series per pod" in out["inferred"]
    assert not any(o.startswith(("fleet.gpu_model", "fleet.gpus_per_pod")) for o in out["owner"])
    fleet = _fleet(out)
    assert fleet["gpu_model"] == "GPU-X"
    assert fleet["gpus_per_pod"] == 2


def test_two_models_fall_back_to_cluster_gpu_type(ws):
    _count(ws)
    _dcgm(ws, [(NS, "a", "0", "GPU-X"), (NS, "a", "1", "GPU-X"),
               (NS, "b", "0", "GPU-Y"), (NS, "b", "1", "GPU-Y")])
    out = costdraft.draft(ws, "maple", day=DAY)
    assert f"fleet.gpu_model {GPU_TYPE!r}: cluster.yaml gpu_type" in out["inferred"]
    assert "fleet.gpus_per_pod 2: DCGM series per pod" in out["inferred"]
    assert _fleet(out)["gpu_model"] == GPU_TYPE


def test_two_counts_per_pod_leave_gpus_per_pod_to_the_owner(ws):
    _count(ws)
    _dcgm(ws, [(NS, "a", "0", "GPU-X"), (NS, "a", "1", "GPU-X"), (NS, "b", "0", "GPU-X")])
    out = costdraft.draft(ws, "maple", day=DAY)
    assert f"fleet.gpu_model 'GPU-X': DCGM modelName in snapshots/{DAY}/series" in out["inferred"]
    assert not any(i.startswith("fleet.gpus_per_pod") for i in out["inferred"])
    assert any(o.startswith(GPUS_OWNER) for o in out["owner"])
    assert _fleet(out)["gpus_per_pod"] is None


def test_results_from_another_namespace_are_ignored(ws):
    _count(ws)
    _dcgm(ws, TWO_BY_TWO + [("oak-serving", "c", "0", "GPU-Y"),
                            ("oak-serving", "c", "1", "GPU-Y"),
                            ("oak-serving", "c", "2", "GPU-Y")])
    out = costdraft.draft(ws, "maple", day=DAY)
    fleet = _fleet(out)
    assert fleet["gpu_model"] == "GPU-X"
    assert fleet["gpus_per_pod"] == 2


def test_dcgm_is_not_read_when_the_day_has_no_series_count_for_the_namespace(ws):
    _count(ws, "oak-serving")
    _dcgm(ws, TWO_BY_TWO)
    out = costdraft.draft(ws, "maple", day=DAY)
    assert f"fleet.gpu_model {GPU_TYPE!r}: cluster.yaml gpu_type" in out["inferred"]
    assert any(o.startswith(GPUS_OWNER) for o in out["owner"])
    fleet = _fleet(out)
    assert fleet["gpu_model"] == GPU_TYPE
    assert fleet["gpus_per_pod"] is None


def test_a_pool_not_in_cluster_yaml_is_refused(ws):
    with pytest.raises(costdraft.CostDraftError, match="'oak' is not in cluster.yaml"):
        costdraft.draft(ws, "oak", day=DAY)


def test_a_workspace_with_no_stored_replies_is_refused(ws):
    shutil.rmtree(ws / "snapshots" / DAY / "replies")
    with pytest.raises(costdraft.CostDraftError, match="no stored snapshot with saved replies"):
        costdraft.draft(ws, "maple", day=DAY)
