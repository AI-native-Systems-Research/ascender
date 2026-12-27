"""The prediction check's can't-tell and refusal paths
(ascender/sim/prediction.py; issue #209, phase 8).

tests/test_sim_prediction.py checks the paths that compare. These check
the ones that read a saved day and can't tell the value, the ones that
refuse, and the small helpers that decide how a measured share reads.
Everything is made up and lives under tmp_path, in the same made-up world
(pool `pool-a` in namespace `ns-a`). No process starts.
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender.sim import prediction as P
from detectors.core import scope
from test_sim_prediction import (CASE, CLUSTER, D, NS, ROUTER, STUDY, Ws, _epp, _server,
                                 _usual, compare_doc)


@pytest.fixture
def w(tmp_path):
    return Ws(tmp_path)


def _write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc))


def _deployments(w, i, items):
    _write(w.ws / "snapshots" / D[i] / "cluster-config" / NS / "deployments.json",
           {"items": items})


def _pool(w):
    return w.cluster.pool("pool-a")


# --------------------------------------------------------------------------- #
# The prediction, from compare.json
# --------------------------------------------------------------------------- #


def test_a_change_kind_the_cluster_cant_show_is_not_checkable():
    pred = P.from_compare(compare_doc({"kind": "image", "setting": "vllm image",
                                       "value": "v2", "role": None, "what": "a new image"}))
    assert pred["checkable"] is False and "(image)" in pred["why"]
    pred = P.from_compare(compare_doc({"setting": "x", "value": 1}))
    assert pred["checkable"] is False and "(not named)" in pred["why"]


def test_a_compare_file_that_is_not_json_is_kept_as_not_checkable(w):
    w.case(shipped=None)
    q = P._q(w.ws)
    c = q.get(CASE)
    c.pop("prediction")
    q.save(c)
    (w.ws / STUDY / "sim" / "inv-1" / "compare.json").write_text("{not json")
    pred = P.keep(w.ws, CASE, by="test agent")
    assert pred["checkable"] is False and "can't be read as JSON" in pred["why"]


def test_a_launch_with_no_study_or_no_run_id_is_skipped(w):
    w.case(shipped=None)
    case = w.get()
    case["launches"] = [{"capability": "blis", "state": "completed", "inv_id": "inv-1"},
                        {"capability": "blis", "state": "completed", "study": STUDY},
                        *case["launches"]]
    assert [rel for _row, rel in P.finished_compares(w.ws, case)] == [
        f"{STUDY}/sim/inv-1/compare.json"]


# --------------------------------------------------------------------------- #
# Reading the setting on a saved day
# --------------------------------------------------------------------------- #


def test_arg_value_tells_unset_redacted_and_dotted_values():
    parsed = {"args": [{"name": "max_num_seqs", "value": "64"},
                       {"name": "api_key", "redacted": True},
                       {"name": "served_model", "unknown_value": True},
                       {"name": "compilation_config", "value": {"level": 3}}]}
    assert P.arg_value(parsed, "max_num_seqs") == (True, "64")
    assert P.arg_value(parsed, "api_key") == (False, None)
    assert P.arg_value(parsed, "served_model") == (False, None)
    assert P.arg_value(parsed, "compilation_config.level") == (True, 3)
    assert P.arg_value(parsed, "compilation_config.mode") == (True, P.NOT_SET)
    assert P.arg_value(parsed, "compilation_config.level.x") == (True, P.NOT_SET)
    assert P.arg_value(parsed, "max_model_len") == (True, P.NOT_SET)


def test_workload_value_says_when_it_cant_tell(w):
    w.day(1)
    ok, v, why = P.workload_value(w.ws, D[1], NS, "statefulsets", "pool-a-vllm", "max_num_seqs")
    assert (ok, v) == (False, None) and "no statefulsets saved" in why
    ok, v, why = P.workload_value(w.ws, D[1], NS, "deployments", "gone", "max_num_seqs")
    assert (ok, v) == (True, P.NOT_SET) and "is not there" in why
    ok, v, why = P.workload_value(w.ws, D[1], NS, "deployments", "pool-a-epp", "max_num_seqs")
    assert (ok, v) == (False, None) and "runs no vLLM server" in why
    # two vLLM containers that disagree
    two = _server(256)
    c = two["spec"]["template"]["spec"]["containers"][0]
    two["spec"]["template"]["spec"]["containers"].append(
        dict(c, name="vllm-2", args=["model-x", "--max-num-seqs", "128"]))
    _deployments(w, 1, [two])
    ok, v, why = P.workload_value(w.ws, D[1], NS, "deployments", "pool-a-vllm", "max_num_seqs")
    assert (ok, v) == (False, None) and "disagree on max_num_seqs" in why
    # the value is redacted in the saved spec
    _deployments(w, 1, [_server(256, extra=("--api-key", "made-up-secret"))])
    ok, v, why = P.workload_value(w.ws, D[1], NS, "deployments", "pool-a-vllm", "api_key")
    assert (ok, v) == (False, None) and "not in the saved spec" in why


def test_other_args_is_empty_when_either_day_has_no_vllm_workload(w):
    w.day(1)
    w.day(2, extra=("--enable-prefix-caching",))
    assert P.other_args(w.ws, D[1], D[2], NS, "deployments", "pool-a-vllm",
                        "max_num_seqs") == ["enable_prefix_caching"]
    assert P.other_args(w.ws, D[1], D[2], NS, "deployments", "gone", "max_num_seqs") == []
    assert P.other_args(w.ws, D[1], D[2], NS, "deployments", "pool-a-epp",
                        "max_num_seqs") == []
    assert P.other_args(w.ws, D[1], D[9], NS, "deployments", "pool-a-vllm",
                        "max_num_seqs") == []


def test_server_count_says_when_no_pods_were_saved(w):
    w.day(1, config=False)
    ok, v, why = P.server_count(w.ws, D[1], w.cluster, _pool(w), None)
    assert (ok, v) == (False, None) and f"no pods saved for {NS}" in why


# --------------------------------------------------------------------------- #
# Router paths and values
# --------------------------------------------------------------------------- #


CFG = {"plugins": [{"type": "queue-scorer", "name": "q1", "parameters": {"t": 4}},
                   {"type": "kv-scorer", "name": "kv1", "parameters": {"t": 1}},
                   {"type": "kv-scorer", "name": "kv2", "parameters": {"t": 2}}],
       "schedulingProfiles": [{"name": "a", "plugins": [{"pluginRef": "q1", "weight": 1},
                                                        {"pluginRef": "kv1", "weight": 2}]},
                              {"name": "b", "plugins": [{"pluginRef": "q1", "weight": 1},
                                                        {"pluginRef": "kv1", "weight": 3}]}],
       "flowControl": {"priorityBands": [{"maxRequests": 10}]}}


def test_router_path_value_refuses_or_says_not_set():
    # a path that is not a path, or a config that is not a mapping
    assert P.router_path_value(CFG, "a..b") == (False, None)
    assert P.router_path_value(CFG, "") == (False, None)
    assert P.router_path_value(["not", "a", "mapping"], "weight.q1") == (False, None)
    # an index out of range, or into something that is not a list
    assert P.router_path_value(CFG, "flowControl.priorityBands[0].maxRequests") == (True, 10)
    assert P.router_path_value(CFG, "flowControl.priorityBands[3].maxRequests") == \
        (True, P.NOT_SET)
    assert P.router_path_value(CFG, "flowControl[0]") == (True, P.NOT_SET)
    # a scorer's weight: the same in every profile, not there, or two values
    assert P.router_path_value(CFG, "weight.q1") == (True, 1)
    assert P.router_path_value(CFG, "weight.none") == (True, P.NOT_SET)
    assert P.router_path_value(CFG, "weight.kv1") == (False, None)
    # a plugin by name, by type when one has it, not there, or two of that type
    assert P.router_path_value(CFG, "q1.t") == (True, 4)
    assert P.router_path_value(CFG, "queue-scorer.t") == (True, 4)
    assert P.router_path_value(CFG, "no-such-plugin.t") == (True, P.NOT_SET)
    assert P.router_path_value(CFG, "kv-scorer.t") == (False, None)


def test_router_value_says_when_it_cant_tell(w, tmp_path):
    w.day(1)
    cm = w.ws / "snapshots" / D[1] / "cluster-config" / NS / "configmaps.json"
    path = "flowControl.priorityBands[0].maxRequests"
    assert P.router_value(w.ws, D[1], w.cluster, _pool(w), path)[:2] == (True, 10)
    # a path the config can't read
    ok, v, why = P.router_value(w.ws, D[1], w.cluster, _pool(w), "a..b")
    assert (ok, v) == (False, None) and "can't be read in the config of EPP" in why
    # a config that is not YAML
    _write(cm, {"items": [{"metadata": {"name": "epp-config"},
                           "data": {"config.yaml": "plugins: [a, b\n  : ]: x"}}]})
    ok, v, why = P.router_value(w.ws, D[1], w.cluster, _pool(w), path)
    assert (ok, v) == (False, None) and "is not YAML" in why
    # no config saved for the EPP
    cm.unlink()
    ok, v, why = P.router_value(w.ws, D[1], w.cluster, _pool(w), path)
    assert (ok, v) == (False, None) and "the config of EPP pool-a-epp" in why
    # no EPP of the pool is known
    other = tmp_path / "other"
    other.mkdir()
    (other / "cluster.yaml").write_text(yaml.safe_dump(dict(CLUSTER, epps=[])))
    cluster = scope.load_cluster(other / "cluster.yaml")
    ok, v, why = P.router_value(other, D[1], cluster, cluster.pool("pool-a"), path)
    assert (ok, v) == (False, None) and "no EPP of pool pool-a is known" in why


def test_router_value_says_when_the_pools_epps_disagree(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    epps = [{"name": n, "pool": "pool-a", "role": "active", "since": None}
            for n in ("pool-a-epp", "pool-a-epp-2")]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(dict(CLUSTER, epps=epps)))
    cluster = scope.load_cluster(ws / "cluster.yaml")
    folder = ws / "snapshots" / D[1] / "cluster-config" / NS
    second = _epp()
    second["metadata"]["name"] = "pool-a-epp-2"
    second["spec"]["template"]["spec"]["volumes"][0]["configMap"]["name"] = "epp-config-2"
    _write(folder / "deployments.json", {"items": [_server(256), _epp(), second]})
    _write(folder / "configmaps.json", {"items": [
        {"metadata": {"name": n}, "data": {"config.yaml": ROUTER.replace("{max_requests}", m)}}
        for n, m in (("epp-config", "700"), ("epp-config-2", "800"))]})
    ok, v, why = P.router_value(ws, D[1], cluster, cluster.pool("pool-a"),
                                "flowControl.priorityBands[0].maxRequests")
    assert (ok, v) == (False, None) and "EPPs disagree" in why


def test_same_reads_text_that_is_not_yaml_as_plain_words():
    assert P.same("a: b: c", " A: B: C ")
    assert not P.same("a: b: c", "a: b")
    assert P.same("8", 8) and P.same("True", True)


# --------------------------------------------------------------------------- #
# Did the change land?
# --------------------------------------------------------------------------- #


def test_no_changes_folder_means_no_change_days(w):
    assert P.change_days(w.ws) == []


def test_matches_only_the_pools_own_change_in_the_settings_place():
    vllm = {"kind": "vllm", "pool_id": "pool-a", "role": None}
    entry = {"pools": ["pool-a"], "type": "deployments", "component": "other",
             "kind": "changed", "fields": [{"path": "spec.template.spec.containers[0].args"}]}
    assert P.matches(entry, vllm)
    # another pool's change, or one no user made
    assert not P.matches(dict(entry, pools=["pool-b"]), vllm)
    assert not P.matches(dict(entry, no_user=True), vllm)
    # the EPP's workload is not a vLLM setting's place
    assert not P.matches(dict(entry, component="epp"), vllm)
    assert not P.matches(dict(entry, epp="pool-a-epp"), vllm)
    assert not P.matches(dict(entry, type="configmaps"), vllm)
    # a change to another field
    assert not P.matches(dict(entry, fields=[{"path": "spec.template.metadata.labels"}]), vllm)
    # a change the watch can't read closely counts
    assert P.matches(dict(entry, kind="appeared", fields=[]), vllm)
    assert P.matches(dict(entry, fields=[{"path": "x", "lines_left_out": 4}]), vllm)
    # a server count: replicas only, and not on the EPP
    count = dict(vllm, kind="server-count")
    assert P.matches(dict(entry, fields=[{"path": "spec.replicas"}]), count)
    assert not P.matches(entry, count)
    assert not P.matches(dict(entry, component="epp", fields=[{"path": "spec.replicas"}]),
                         count)
    # a router setting: the EPP only
    router = dict(vllm, kind="router")
    assert P.matches(dict(entry, component="epp+config"), router)
    assert not P.matches(entry, router)
    # a kind Ascender can't see
    assert not P.matches(entry, dict(vllm, kind="load"))


def test_a_bad_read_time_is_no_read_time(w):
    w.day(1, read_at="not a time")
    assert P.config_at(w.ws, D[1]) is None
    assert P._moment(None) is None


def test_a_matched_change_whose_value_cant_be_read_is_a_note(w):
    _usual(w)
    w.case()
    # the day the change was compared with lost its saved workloads
    (w.ws / "snapshots" / D[3] / "cluster-config" / NS / "deployments.json").unlink()
    r = w.check(8)
    assert r["state"] == P.WAITING_CHANGE
    assert any(n.startswith(f"{D[4]}: ") and "can't be told" in n and
               "no deployments saved" in n for n in r["notes"])
    assert any(x.startswith("note: ") for x in P.lines(r))


def test_a_change_that_leaves_the_setting_as_it_was_is_not_the_change(w):
    # day 4 adds another arg, but max_num_seqs stays 64
    _usual(w, landed=64, extra_on_land=("--enable-prefix-caching",))
    w.case()
    r = w.check(8)
    assert r["state"] == P.WAITING_CHANGE and r["notes"] == []


# --------------------------------------------------------------------------- #
# Measuring
# --------------------------------------------------------------------------- #


SHARE = {"difference_share": {"value": -0.2, "low": -0.25, "high": -0.15}}


@pytest.mark.parametrize("pg,rel,agrees", [
    (SHARE, None, "not known"),
    ({"difference_share": None}, -0.2, "not known"),
    ({"difference_share": {"value": None}}, -0.2, "not known"),
    (SHARE, -0.2, "within the predicted range"),
    (SHARE, -0.5, "the same way, outside the range"),
    (SHARE, 0.0, "outside the range"),
    ({"difference_share": {"value": 0.0, "low": 0.0, "high": 0.0}}, 0.1, "outside the range"),
    (SHARE, 0.1, "the other way"),
])
def test_agreement_reads_the_measured_share_against_the_predicted_one(pg, rel, agrees):
    assert P.agreement(pg, rel)[0] == agrees


def test_confounders_skip_other_pools_and_the_change_itself(tmp_path):
    ws = tmp_path
    land = {"day": D[4], "object": "deployments/pool-a-vllm"}
    _write(ws / "changes" / f"{D[4]}.json", {"signals": [
        {"pool_id": "pool-b", "what": "deployments/pool-b-vllm", "key": {"change": "config"}},
        {"pool_id": "pool-a", "what": "deployments/pool-a-vllm", "key": {"change": "config"}},
        {"pool_id": "pool-a", "what": "a new vLLM version", "title": "vLLM v2",
         "key": {"change": "versions"}}]})
    _write(ws / "changes" / f"{D[5]}.json", {"signals": [
        {"pool_id": "pool-a", "what": "deployments/pool-a-vllm", "key": {"change": "config"}}]})
    assert P.confounders(ws, "pool-a", [D[3], D[4], D[5]], land) == [
        {"day": D[4], "change": "versions", "what": "vLLM v2"},
        {"day": D[5], "change": "config", "what": "deployments/pool-a-vllm"}]


# --------------------------------------------------------------------------- #
# The log
# --------------------------------------------------------------------------- #


def test_the_log_skips_bad_lines_and_writes_each_check_once(tmp_path):
    p = P.log_path(tmp_path)
    _write(p, '{"check_id": "pc-1"}\nnot json\n[1, 2]')
    assert P.read_log(tmp_path) == [{"check_id": "pc-1"}]
    assert P.append_log(tmp_path, {"check_id": "pc-1"}) is False
    assert P.append_log(tmp_path, {"check_id": "pc-2"}) is True
    # the last line had no newline: the new one starts on its own line
    assert p.read_text().splitlines()[-2:] == ["[1, 2]", '{"check_id": "pc-2"}']
    assert [r["check_id"] for r in P.read_log(tmp_path)] == ["pc-1", "pc-2"]


def test_a_symlinked_log_is_not_read_or_written(tmp_path):
    real = tmp_path / "elsewhere.jsonl"
    real.write_text('{"check_id": "pc-1"}\n')
    p = P.log_path(tmp_path / "ws")
    p.parent.mkdir(parents=True)
    p.symlink_to(real)
    assert P.read_log(tmp_path / "ws") == []
    with pytest.raises(P.PredictionError, match="symlink"):
        P.append_log(tmp_path / "ws", {"check_id": "pc-2"})
    assert real.read_text() == '{"check_id": "pc-1"}\n'


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def test_the_check_says_when_there_is_nothing_to_check(w):
    w.day(1)
    w.case(shipped=None)
    r = w.check(1)
    assert r["state"] == "not shipped" and "not shipped" in r["why"]
    q = P._q(w.ws)
    c = q.get(CASE)
    c["prediction"] = dict(c["prediction"], checkable=False, why="made-up why")
    q.save(c)
    assert w.check(1)["state"] == "not checkable" and w.check(1)["why"] == "made-up why"
    c.pop("prediction")
    q.save(c)
    r = w.check(1)
    assert r["state"] == "none" and "kept no prediction" in r["why"]
    assert not P.log_path(w.ws).exists()


def test_the_same_result_twice_is_left_as_it_was(w):
    _usual(w, last=3)
    w.case()
    first = w.check(3)
    assert first["state"] == P.WAITING_CHANGE and first["since"] == D[3]
    events = len(w.events())
    # a later day with no new change says the same: the record keeps the
    # day it was first written
    again = P.check(w.ws, CASE, day=D[4], at=f"{D[4]}T12:00:00Z")
    assert again["state"] == P.WAITING_CHANGE and again["checked_on"] == D[3]
    assert w.get()["prediction"]["check"] == first["case"]["prediction"]["check"]
    assert len(w.events()) == events


def test_too_few_days_with_the_change_end_as_not_seen(w):
    # the change lands on day 4, and no day after it has a goal value
    for i in range(1, 6):
        on = i >= 4
        w.day(i, seqs=128 if on else 64, ttft=None if on else 200.0)
    late = 4 + P.WAIT_DAYS + 1
    w.day(late, seqs=128)
    w.watch()
    w.case()
    assert w.check(5)["state"] == P.WAITING_DAYS
    r = w.check(late)
    assert r["state"] == P.NOT_SEEN and "only 0 day(s) with the change" in r["why"]
    assert P.read_log(w.ws)[0]["outcome"] == P.NOT_SEEN


def test_lines_name_each_other_change_and_note():
    res = {"state": P.COMPARED, "why": "1 goal(s)",
           "goals": [{"goal": "ttft-p95", "agrees": "the other way", "why": "made up"}],
           "confounders": [{"day": D[4], "change": "config", "what": "the same edit also "
                                                                     "changed x"}],
           "notes": ["made-up note"]}
    assert P.lines(res) == [
        "compared: 1 goal(s)", "goal ttft-p95: the other way (made up)",
        f"other change on {D[4]} (config): the same edit also changed x", "note: made-up note"]
