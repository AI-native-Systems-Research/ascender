"""Whether the pool twin of a finding's problem day can be built from the
files saved for it, read before a rung 2 round starts (cases/exits.
twin_gap, issue #252: a round went up to rung 2 only to stop at its twin).
Made-up workspaces from test_sim_twin; BLIS is never run."""

from __future__ import annotations

import json

from ascender.cases import exits
from ascender.sim import twin as T
from test_sim_twin import DAY, NS, SERVE, SHARED, Ws, _ips, _pod, _shared_pods


def _gap(w):
    return exits.twin_gap(w.ws, w.case())


def test_no_gap_when_the_saved_files_hold_what_the_twin_needs(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    assert _gap(w) is None
    assert w.calls() == []          # BLIS is not run
    assert not (w.study / "twin").exists()


def test_a_shared_pool_with_no_way_to_tell_its_pods_apart_is_a_missing_input(tmp_path,
                                                                            monkeypatch):
    w = Ws(tmp_path, monkeypatch, cluster=SHARED, pods=_shared_pods())
    gap = _gap(w)
    assert gap is not None and gap["unfit"] is False and gap["day"] == DAY
    assert "no running vLLM server of pool pool-a" in gap["why"]
    assert "Set server_label in cluster.yaml" in gap["why"]
    # With the day's InferencePools saved, the twin takes its own pool's pods.
    (w.ws / "snapshots" / DAY / "cluster-config" / NS / "inferencepools.json").write_text(
        json.dumps(_ips()))
    assert _gap(w) is None


def test_no_saved_config_for_the_day_is_a_missing_input(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, day="2026-01-11")
    gap = _gap(w)
    assert gap["unfit"] is False and "no saved day on or before 2026-01-10" in gap["why"]


def test_no_router_config_is_a_missing_input(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    (w.ws / "snapshots" / DAY / "cluster-config" / NS / "configmaps.json").write_text(
        json.dumps({"items": []}))
    gap = _gap(w)
    assert gap["unfit"] is False and "no EPP config of the pool could be read" in gap["why"]


def test_a_pods_file_that_does_not_parse_is_a_missing_input(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    (w.ws / "snapshots" / DAY / "cluster-config" / NS / "pods.json").write_text("{not json")
    gap = _gap(w)
    assert gap["unfit"] is False and f"the config saved for {DAY} can't be read" in gap["why"]


def test_servers_that_disagree_can_t_be_a_twin(tmp_path, monkeypatch):
    other = [*SERVE[:4], "32", *SERVE[5:]]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=SERVE),
                                        _pod("pool-a-vllm-5d9f-bbbbb", args=other),
                                        _pod("pool-a-epp-6c8d-ddddd", app="pool-a-epp")])
    gap = _gap(w)
    assert gap["unfit"] is True and "do not all run the same vLLM command line" in gap["why"]
    assert not (w.study / T.UNFIT).exists()     # reading writes nothing


def test_a_try_that_found_the_day_unfit_counts_and_another_day_s_does_not(tmp_path,
                                                                           monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    T.note_unfit(w.ws, w.case()["case_id"], "twin", DAY, "made-up: a layout BLIS has no "
                 "place for", by="test")
    gap = _gap(w)
    assert gap == {"day": DAY, "why": "made-up: a layout BLIS has no place for", "unfit": True}
    T.note_unfit(w.ws, w.case()["case_id"], "twin", "2026-01-09", "made-up", by="test")
    assert _gap(w) is None


def test_no_gap_once_the_twin_of_the_day_is_built(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    assert w.build()["state"] == "built"
    (w.ws / "snapshots" / DAY / "cluster-config" / NS / "pods.json").write_text("{not json")
    assert _gap(w) is None


def test_a_finding_with_no_problem_day_has_no_gap(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    case = dict(w.case(), baseline={})
    assert exits.twin_gap(w.ws, case) is None
