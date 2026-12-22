"""ascender/sim/change.py: the after-twin's refusals and the paths the run
tests do not reach (a twin that can't be read, a role-limited change, a
pool.parallel setting, a derived setting, the server-count guards, the
router file's faults, a load with no traffic, current() and describe()).

change.py works on text only, so these tests give it made-up twin files and
BLIS's made-up field list, with no BLIS run and no workspace.
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender.sim import change as CH, twin as T
from ascender.sim import traffic as TR
from blis_fakes import FIELDS, ROUTER_CONFIG, facts_doc

COLOCATED = """\
# A made-up pool twin.
kind: Scenario
cluster: {nodes: 1}
router: {endpoint_picker_config: router.yaml}
---
kind: Deployment
pools:
- role: colocated
  nodes: 1
  parallel: {tp: 2}
  engine: {max_num_seqs: 16}
"""

SPLIT = """\
# A made-up prefill/decode twin.
kind: Scenario
cluster: {nodes: 2}
router: {endpoint_picker_config: router.yaml}
---
kind: Deployment
pools:
- role: prefill
  nodes: 1
  parallel: {tp: 2}
  engine: {max_num_seqs: 8}
- role: decode
  nodes: 1
  parallel: {tp: 2}
  engine: {max_num_seqs: 32}
"""

#: A vLLM setting BLIS takes in the pool's parallel block (not in the fake
#: field list the other tests share).
PARALLEL = {"name": "tensor_parallel_size", "source": "config", "status": "modelled",
            "write_as": {"in": "pool.parallel", "path": "tp"},
            "evidence": {"traces": ["made/up/six.json"]},
            "value_classes": {"type": "numeric", "covered_classes": [1]}}

RECORD = {"gpus_per_node": {"value": 8}}


def _files(scenario=COLOCATED, flags=None, router=ROUTER_CONFIG):
    files = {T.SCENARIO: scenario,
             T.FLAGS: json.dumps({"--num-instances": 2} if flags is None else flags)}
    if router is not None:
        files[T.ROUTER] = router
    return files


def _split_files(flags=None):
    return _files(SPLIT, flags if flags is not None else {
        "--prefill-instances": 1, "--decode-instances": 2, "--num-instances": 3})


def _apply(files, change, facts=None, record=RECORD):
    return CH.apply(files, change, facts=facts or facts_doc(), record=record)


def _pools(text):
    return list(yaml.safe_load_all(text))[1]["pools"]


# --------------------------------------------------------------------------- #
# A twin that can't be read
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("scenario,words", [
    ("kind: [unclosed\n", "scenario.yaml can't be read"),
    ("kind: Scenario\n", "no Deployment with its pools"),
    ("kind: Deployment\npools: {not: a-list}\n", "no Deployment with its pools"),
], ids=["bad-yaml", "no-deployment", "pools-not-a-list"])
def test_a_scenario_that_can_t_be_read_is_refused(scenario, words):
    with pytest.raises(CH.ChangeError, match=words):
        _apply(_files(scenario), {"setting": "max_num_seqs", "value": 8})


def test_a_twin_with_no_scenario_document_can_t_count_its_nodes_again():
    no_scenario = COLOCATED.split("---\n", 1)[1]
    with pytest.raises(CH.ChangeError, match="has no Scenario"):
        _apply(_files(no_scenario), {"setting": "replicas", "value": 4})


def test_a_change_with_no_setting_is_refused():
    with pytest.raises(CH.ChangeError, match="names no setting"):
        _apply(_files(), {"setting": "  ", "value": 8})


# --------------------------------------------------------------------------- #
# vLLM settings
# --------------------------------------------------------------------------- #

def test_a_role_limited_setting_changes_only_that_role_s_pool():
    after, what = _apply(_split_files(), {"setting": "max_num_seqs", "value": "64",
                                          "role": "decode"})
    prefill, decode = _pools(after[T.SCENARIO])
    assert prefill["engine"]["max_num_seqs"] == 8
    assert decode["engine"]["max_num_seqs"] == 64
    assert what["role"] == "decode"
    assert what["what"] == "max_num_seqs set to 64 in the engine block of the decode servers"


def test_a_parallel_setting_goes_in_the_parallel_block_and_counts_the_nodes_again():
    facts = facts_doc(fields=FIELDS + [PARALLEL])
    after, what = _apply(_files(flags={"--num-instances": 4}),
                         {"setting": "tensor_parallel_size", "value": "4"}, facts=facts)
    docs = list(yaml.safe_load_all(after[T.SCENARIO]))
    pool = docs[1]["pools"][0]
    assert pool["parallel"]["tp"] == 4
    assert pool["nodes"] == 2 and docs[0]["cluster"]["nodes"] == 2   # 4 servers x 4 GPUs / 8
    assert what["where"] == "pool.parallel" and what["path"] == "tp"
    assert what["what"] == ("tensor_parallel_size set to 4 in the parallel block of the "
                            "colocated servers")


def test_a_modelled_setting_blis_derives_can_t_be_changed_in_the_twin():
    with pytest.raises(CH.ChangeError, match="kv_transfer_config.kv_connector is written .*"
                                             "can't take a change there yet"):
        _apply(_files(), {"setting": "kv_transfer_config.kv_connector", "value": "Other"})


def test_a_value_yaml_can_t_read_is_kept_as_text():
    assert CH.typed("[unclosed") == "[unclosed"
    after, what = _apply(_files(), {"setting": "max_num_seqs", "value": "[unclosed"})
    assert _pools(after[T.SCENARIO])[0]["engine"]["max_num_seqs"] == "[unclosed"
    assert what["value"] == "[unclosed"


# --------------------------------------------------------------------------- #
# Server counts
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("value", ["0", "many", True, -2])
def test_a_server_count_must_be_a_whole_number_of_one_or_more(value):
    with pytest.raises(CH.ChangeError, match="whole number of 1 or more"):
        _apply(_files(), {"setting": "replicas", "value": value})


def test_a_split_twin_needs_the_side_a_server_count_is_for():
    with pytest.raises(CH.ChangeError, match="say which side the count is for"):
        _apply(_split_files(), {"setting": "replicas", "value": 4})


def test_a_side_s_count_sums_the_instances_and_counts_each_pool_again():
    after, what = _apply(_split_files(), {"setting": "prefill replicas", "value": 4})
    flags = json.loads(after[T.FLAGS])
    assert flags["--prefill-instances"] == 4 and flags["--num-instances"] == 6
    docs = list(yaml.safe_load_all(after[T.SCENARIO]))
    assert [p["nodes"] for p in docs[1]["pools"]] == [1, 1] and docs[0]["cluster"]["nodes"] == 2
    assert what["role"] == "prefill"


def test_a_record_with_no_gpus_per_node_can_t_count_the_nodes_again():
    for record in ({}, {"gpus_per_node": {"value": 0}}):
        with pytest.raises(CH.ChangeError, match="no GPUs per node"):
            _apply(_files(), {"setting": "replicas", "value": 4}, record=record)


def test_flags_with_no_count_for_one_side_are_refused():
    with pytest.raises(CH.ChangeError, match="no server count for the decode servers"):
        _apply(_split_files({"--prefill-instances": 1}),
               {"setting": "prefill replicas", "value": 2})


def test_a_scenario_with_no_cluster_block_still_counts_the_pools():
    no_cluster = COLOCATED.replace("cluster: {nodes: 1}\n", "")
    after, _ = _apply(_files(no_cluster), {"setting": "replicas", "value": 8})
    docs = list(yaml.safe_load_all(after[T.SCENARIO]))
    assert docs[1]["pools"][0]["nodes"] == 2 and "cluster" not in docs[0]


def test_one_server_fewer_needs_the_count_in_flags_json():
    with pytest.raises(CH.ChangeError, match=r"no server count \(--num-instances\)"):
        _apply(_files(flags={}), {"setting": "one server fewer"})


# --------------------------------------------------------------------------- #
# Router settings
# --------------------------------------------------------------------------- #

def test_a_scenario_that_names_no_router_file_is_refused():
    no_router = COLOCATED.replace("router: {endpoint_picker_config: router.yaml}\n", "")
    with pytest.raises(CH.ChangeError, match="names no router config file"):
        _apply(_files(no_router), {"setting": "made-up-scorer.threshold", "value": 9})
    with pytest.raises(CH.ChangeError, match="names no router config file"):
        CH.router_name("kind: Scenario\nrouter: {}\n")


def test_a_router_change_with_no_router_file_is_refused():
    with pytest.raises(CH.ChangeError, match="router file router.yaml is not there"):
        _apply(_files(router=None), {"setting": "made-up-scorer.threshold", "value": 9})


def test_a_router_file_that_can_t_be_read_is_refused():
    with pytest.raises(CH.ChangeError, match="router.yaml can't be read"):
        _apply(_files(router="plugins: [unclosed\n"),
               {"setting": "made-up-scorer.threshold", "value": 9})


def test_a_router_path_the_config_does_not_have_is_refused():
    with pytest.raises(CH.ChangeError, match="has no flowControl.noSuchKey"):
        _apply(_files(), {"setting": "epp: flowControl.noSuchKey", "value": 9})


# --------------------------------------------------------------------------- #
# load xk
# --------------------------------------------------------------------------- #

def test_load_with_no_traffic_file_is_refused():
    with pytest.raises(CH.ChangeError, match=f"{TR.TRAFFIC} is not there"):
        _apply(_files(), {"setting": "load xk", "value": 2})


def test_load_with_a_traffic_file_that_is_not_a_workload_is_refused():
    files = dict(_files(), **{TR.TRAFFIC: "- just\n- a list\n"})
    with pytest.raises(CH.ChangeError, match="is not a workload spec"):
        _apply(files, {"setting": "load xk", "value": 2})


# --------------------------------------------------------------------------- #
# current() and describe()
# --------------------------------------------------------------------------- #

def test_current_reads_a_run_flag_the_twin_sets():
    files = _files(flags={"--num-instances": 2, "--api-server-count": 3})
    got = CH.current(files, "api_server_count", facts=facts_doc())
    assert got == {"value": 3, "set": True,
                   "words": "api_server_count is 3 in the twin (the run flag --api-server-count)"}


def test_current_has_no_value_for_a_derived_setting():
    with pytest.raises(CH.ChangeError, match="has no value of it to read"):
        CH.current(_files(), "kv_transfer_config.kv_connector", facts=facts_doc())


def test_current_reads_one_role_or_says_the_roles_differ():
    files = _split_files()
    assert CH.current(files, "max_num_seqs", facts=facts_doc(), role="decode")["value"] == 32
    both = CH.current(files, "max_num_seqs", facts=facts_doc())
    assert both["set"] is False and both["value"] is None
    assert both["words"] == ("the twin's servers set max_num_seqs to different values "
                             "(8, 32), or not at all")


def test_current_reads_a_parallel_setting():
    facts = facts_doc(fields=FIELDS + [PARALLEL])
    got = CH.current(_files(), "tensor_parallel_size", facts=facts)
    assert got == {"value": 2, "set": True, "words": "tensor_parallel_size is 2 in the twin"}


@pytest.mark.parametrize("change,words", [
    (None, "no change"),
    ({}, "no change"),
    ({"setting": "max_num_seqs", "what": "max_num_seqs set to 64"}, "max_num_seqs set to 64"),
    ({"setting": "max_num_seqs"}, "max_num_seqs"),
], ids=["none", "empty", "what", "setting-only"])
def test_describe_says_what_changed(change, words):
    assert CH.describe(change) == words
