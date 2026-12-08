"""Phase 3: the goal check, on made-up snapshots with raw data."""
from __future__ import annotations

import json

import pytest

import phase3_fakes as fk
from ascender import goals
from ascender.snapshot import manifest


@pytest.fixture
def ws(tmp_path):
    return fk.write_workspace(tmp_path / "ws")


def _goal(doc, pool, gid):
    return {g["id"]: g for g in doc["pools"][pool]["goals"]}[gid]


def test_errors_at_half_a_percent_is_missed_and_low_errors_are_met(ws):
    fk.write_day(ws, "2026-11-14", errors={"oak": (10000.0, 50.0), "elm": (10000.0, 5.0),
                                           "pine": (10000.0, 5.0)})
    doc = goals.check_day(ws, "2026-11-14")
    oak = _goal(doc, "oak", "errors")
    assert oak["result"] == "missed" and oak["value_text"] == "0.500%"
    # The spare EPP (900 errors in 1000) is not the pool's traffic that day.
    assert oak["facts"]["epps"] == ["oak-epp-v2"] and oak["facts"]["denominator"] == 10000
    assert _goal(doc, "elm", "errors")["result"] == "met"


def test_missing_error_counts_are_not_known_never_met(ws):
    fk.write_day(ws, "2026-11-14", drop=["llm_d_epp_request_error_total"])
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "errors")
    assert g["result"] == "not known"
    assert "llm_d_epp_request_error_total" in g["why"]


def test_a_stopped_pool_cannot_say_which_epp_so_its_errors_are_not_known(ws):
    fk.write_day(ws, "2026-11-14", stopped=["pine"])
    doc = goals.check_day(ws, "2026-11-14")
    assert _goal(doc, "pine", "errors")["result"] == "not known"
    assert "stopped" in _goal(doc, "pine", "errors")["why"]
    assert _goal(doc, "oak", "errors")["result"] == "met"


def test_a_histogram_quantile_is_read_from_the_buckets(ws):
    # 100 requests: 50 under 0.5 s, 90 under 1 s, 100 under 2 s. p95 is halfway
    # through the 1-2 s bucket: 1.5 s.
    fk.write_day(ws, "2026-11-14")
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "ttft-p95")
    assert g["result"] == "met" and g["value"] == pytest.approx(1.5)
    assert g["facts"]["observations"] == 100


def test_pools_that_share_a_namespace_are_kept_apart_by_their_server_label(ws):
    fk.write_day(ws, "2026-11-14", ttft={
        "oak": {1.0: 100.0, 10.0: 100.0, float("inf"): 100.0},
        "elm": {1.0: 0.0, 10.0: 100.0, float("inf"): 100.0},
        "pine": {1.0: 100.0, float("inf"): 100.0}})
    doc = goals.check_day(ws, "2026-11-14")
    assert _goal(doc, "oak", "ttft-p95")["result"] == "met"
    assert _goal(doc, "elm", "ttft-p95")["result"] == "missed"


def test_milliseconds_and_percent_targets_convert_the_value(ws):
    fk.write_day(ws, "2026-11-14", tpot={p: {0.02: 60.0, 0.04: 100.0, float("inf"): 100.0}
                                         for p in fk.POOLS})
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    # p50: 50 of 60 in the first bucket (0 to 20 ms): 16.7 ms.
    assert g["unit"] == "ms" and g["value"] == pytest.approx(1000 * 0.02 * 50 / 60)
    assert g["result"] == "met"


def test_a_role_with_no_raw_data_is_not_known(ws):
    fk.write_day(ws, "2026-11-14")      # no TPOT series at all
    g = _goal(goals.check_day(ws, "2026-11-14"), "oak", "tpot-p50")
    assert g["result"] == "not known" and "no raw data" in g["why"]


def test_headroom_figure_held_back_is_not_known_with_the_tool_reason(ws):
    fk.write_day(ws, "2026-11-14", headroom={"oak": fk.headroom_doc(hl002=5.75),
                                             "elm": fk.headroom_doc(suppressed="saturated")})
    doc = goals.check_day(ws, "2026-11-14")
    assert _goal(doc, "oak", "prefill-waste")["result"] == "missed"
    assert _goal(doc, "oak", "prefill-waste")["value"] == 5.75
    elm = _goal(doc, "elm", "prefill-waste")
    assert elm["result"] == "not known" and "saturated" in elm["why"]
    assert _goal(doc, "pine", "prefill-waste")["result"] == "not known"


def test_a_goal_the_check_cannot_compute_is_not_known_and_says_why(ws):
    import yaml
    obj = yaml.safe_load((ws / "objective.yaml").read_text())
    obj["pools"]["oak"]["goals"].append({"id": "gpu-busy", "what": "GPU use above 60%.",
                                         "metric": "DCGM_FI_DEV_GPU_UTIL busy hours",
                                         "target": "> 60 %", "priority": 9})
    obj["pools"]["oak"]["goals"].append({"id": "e2e", "what": "End to end is quick.",
                                         "metric": "vllm_e2e_request_latency_seconds (role decode)",
                                         "target": "< 5 s", "priority": 10})
    (ws / "objective.yaml").write_text(yaml.safe_dump(obj))
    fk.write_day(ws, "2026-11-14")
    doc = goals.check_day(ws, "2026-11-14")
    ids = [g["id"] for g in doc["pools"]["oak"]["goals"]]
    assert "gpu-busy" in ids and "e2e" in ids          # never skipped quietly
    assert "not a form this check can compute" in _goal(doc, "oak", "gpu-busy")["why"]
    assert "no quantile" in _goal(doc, "oak", "e2e")["why"]


def test_the_same_day_gives_the_same_result_and_the_snapshot_list_follows(ws):
    snap = fk.write_day(ws, "2026-11-14")
    doc, ran = goals.run(ws, "2026-11-14")
    assert ran
    text = goals.path_for(ws, "2026-11-14").read_text()
    again, ran2 = goals.run(ws, "2026-11-14")
    assert not ran2 and again == doc
    assert goals.check_day(ws, "2026-11-14") == json.loads(text)
    assert "checked_at" not in text
    assert manifest.verify(snap) == []          # verdict/goals.json is fingerprinted


def test_no_objective_means_no_goal_is_counted_as_met(tmp_path):
    ws = fk.write_workspace(tmp_path / "ws", objective=False)
    fk.write_day(ws, "2026-11-14")
    doc = goals.check_day(ws, "2026-11-14")
    assert all(p["goals"] == [] and p["why"] == "no objective.yaml" for p in doc["pools"].values())


@pytest.mark.parametrize("text,want", [("< 0.2 %", ("<", 0.2, "%")), (">= 0.95", (">=", 0.95, None)),
                                       ("< 30 ms", ("<", 30.0, "ms"))])
def test_targets_parse(text, want):
    assert goals.parse_target(text) == want
