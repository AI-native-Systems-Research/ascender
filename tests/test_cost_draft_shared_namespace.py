"""`ascender rules cost-draft` for a pool that shares its namespace. Made-up data only.

Pools `oak` and `elm` share one namespace and are told apart by their
server label. Each one's draft takes only its own servers and its own
EPP's requests, never the whole namespace's.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8
from ascender.rules import costdraft
from detectors.core import traffic

DAY = f8.days(1)[0]


@pytest.fixture()
def ws(tmp_path):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    f8.write_day(w, DAY, {"vllm:kv_cache_usage_perc": {"oak": "gauge", "elm": "gauge"}},
                 counted=["vllm:kv_cache_usage_perc"])
    return w


def _draft(ws, pool):
    out = costdraft.draft(ws, pool, day=DAY)
    return yaml.safe_load(Path(out["path"]).read_text(encoding="utf-8"))


def test_each_pool_in_a_shared_namespace_gets_its_own_servers_and_requests(ws):
    # default rows: oak-epp-v1 300 and elm-epp-v1 200 requests; 2 servers each
    oak, elm = _draft(ws, "oak"), _draft(ws, "elm")
    assert oak["fleet"]["servers"] == 2 and elm["fleet"]["servers"] == 2
    assert oak["traffic"]["requests_per_second"] == round(300 / 86400, 3)
    assert elm["traffic"]["requests_per_second"] == round(200 / 86400, 3)
    assert "the pool's own EPPs (oak-epp-v1)" in oak["traffic"]["provenance"]


def test_a_pool_alone_in_its_namespace_still_counts_the_whole_namespace(ws):
    maple = _draft(ws, "maple")
    assert maple["fleet"]["servers"] == 4
    assert maple["traffic"]["requests_per_second"] == round(900 / 86400, 3)
    assert "own EPPs" not in maple["traffic"]["provenance"]


def test_a_shared_namespace_with_no_row_of_the_pools_epp_gives_no_request_rate(ws):
    rows = f8.default_cluster_rows()
    rows["traffic"] = [(lab, v) for lab, v in rows["traffic"]
                       if lab.get(traffic.EPP_LABEL) != "oak-epp-v1"]
    f8.write_cluster_replies(ws / "snapshots" / DAY, DAY, rows)
    assert _draft(ws, "oak")["traffic"]["requests_per_second"] is None


def test_a_server_count_not_known_is_not_left_out_of_the_sum(ws):
    rows = f8.default_cluster_rows()
    rows["servers"] = [(lab, None if lab.get("llm_d_ai_guide") == "maple-guide" else v)
                       for lab, v in rows["servers"]]
    rows["servers"].append(({"namespace": "maple-serving", "llm_d_ai_guide": "x"}, 3))
    f8.write_cluster_replies(ws / "snapshots" / DAY, DAY, rows)
    assert _draft(ws, "maple")["fleet"]["servers"] is None


def _epp_rows(ws, *, inference_pools: bool = True, epps: bool = True):
    """One EPP pod per pool in epp_pool.ready_endpoints (two for maple),
    and cluster.yaml with or without each pool's inference_pool and the
    shared pools' declared EPPs (issue 401)."""
    rows = f8.default_cluster_rows()
    rows["epp_pools_fallback"] = [
        ({"namespace": f8.NS[p], traffic.EPP_LABEL: f8.EPP[p], "name": f"{p}-pool",
          "pod": f"{f8.EPP[p]}-{n}"}, 1) for p in ("maple", "oak", "elm")
        for n in range(2 if p == "maple" else 1)]
    f8.write_cluster_replies(ws / "snapshots" / DAY, DAY, rows)
    doc = copy.deepcopy(f8.CLUSTER)
    if not inference_pools:
        for p in doc["pools"]:
            p.pop("inference_pool")
    if not epps:
        doc["epps"] = [e for e in doc["epps"] if e["pool"] == "maple"]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize("inference_pools", [True, False])
def test_each_pool_in_a_shared_namespace_counts_only_its_own_epp_pods(ws, inference_pools):
    _epp_rows(ws, inference_pools=inference_pools)
    oak, elm = _draft(ws, "oak"), _draft(ws, "elm")
    assert oak["fleet"]["epp_pods"] == 1 and elm["fleet"]["epp_pods"] == 1


def test_a_pool_alone_in_its_namespace_counts_every_epp_pod_there(ws):
    _epp_rows(ws, inference_pools=False)
    assert _draft(ws, "maple")["fleet"]["epp_pods"] == 2


def test_a_shared_pool_with_no_inference_pool_and_no_declared_epp_has_no_epp_count(ws):
    _epp_rows(ws, inference_pools=False, epps=False)
    oak = _draft(ws, "oak")
    assert oak["fleet"]["epp_pods"] is None
    assert oak["traffic"]["requests_per_second"] is None
    assert ", no declared EPPs," in oak["traffic"]["provenance"]
    assert "own EPPs ()" not in oak["traffic"]["provenance"]
