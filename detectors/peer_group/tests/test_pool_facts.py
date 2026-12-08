"""Phase 1 step 8: the peer group reads each pool's facts from cluster.yaml.

The model, the GPU model and the expected census are the pool's own
(cluster.yaml model, gpu_type, expected_pods), never the tool config's and
never another pool's. A census cluster.yaml does not declare is unknown:
the drift is null, the reason is given, and the z bar goes up as for a
drift. It is never read as 0 expected pods.
"""
from __future__ import annotations

import copy

import pytest
from .conftest import CLUSTER, pg
from .test_traffic_check import (THREE_EPP_POOLS, THREE_POOLS, THREE_TRAFFIC, PoolsFake,
                                _pods, _run_pool)

core_scope = pg.core_scope


def test_the_tool_config_holds_no_pool_fact():
    config = pg.load_config()
    assert "cluster" not in config


def test_the_shared_test_pools_facts_come_from_cluster_yaml():
    a = pg.Analyzer.__new__(pg.Analyzer)
    a.cluster, a.pool_id = CLUSTER, CLUSTER.pool_ids()[0]
    assert a.pool_facts() == {      # detectors/core/testdata/cluster-test.yaml
        "model": "madeup-org/maple-lm-4", "gpu_model": "Madeup GPU M70 48GB",
        "pods_expected": {"prefill": 24, "decode": 16, "epp": 3, "proxy": 1}}
    assert list(a.pool_facts()["pods_expected"]) == ["prefill", "decode", "epp", "proxy"]


@pytest.fixture()
def runs(config, metrics_doc, state):
    doc = copy.deepcopy(THREE_POOLS)
    doc["pools"][0].update({"gpu_type": "GPU-A", "expected_pods": {"prefill": 6, "decode": 6}})
    doc["pools"][1].update({"expected_pods": {"prefill": 24, "decode": 16}})
    # pc declares no expected_pods.
    cluster = core_scope.cluster_from_dict(doc)
    fake = PoolsFake(cluster, {
        "pa": {"pods": _pods("pa")}, "pb": {"pods": _pods("pb")}, "pc": {"pods": _pods("pc")}},
        traffic=THREE_TRAFFIC, epp_pools=THREE_EPP_POOLS)
    return {pid: _run_pool(fake, cluster, pid, config, metrics_doc, state)[0]
            for pid in ("pa", "pb", "pc")}


def test_each_pool_reports_its_own_facts(runs):
    pa, pb, pc = (runs[p]["cluster"] for p in ("pa", "pb", "pc"))
    assert (pa["model"], pa["gpu_model"], pa["pods_expected"]) == (
        "model-a", "GPU-A", {"prefill": 6, "decode": 6})
    assert (pb["model"], pb["gpu_model"]) == ("model-b", None)   # none declared: never another's
    assert pa["census_drift"] is False                            # 6 + 6 found, 6 + 6 expected
    assert pb["census_drift"] is True                             # 6 + 6 found, 24 + 16 expected
    assert "census_unknown" not in pa and "census_unknown" not in pb


def test_an_undeclared_census_is_unknown_not_zero(runs):
    pc = runs["pc"]["cluster"]
    assert pc["pods_expected"] is None
    assert pc["census_drift"] is None
    assert "declares no expected_pods for prefill, decode in pool pc" in pc["census_unknown"]

