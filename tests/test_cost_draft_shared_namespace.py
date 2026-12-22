"""`ascender rules cost-draft` for a pool that shares its namespace. Made-up data only.

Pools `oak` and `elm` share one namespace and are told apart by their
server label. Each one's draft takes only its own servers and its own
EPP's requests, never the whole namespace's.
"""
from __future__ import annotations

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
