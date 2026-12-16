"""Reading which pods each prefix producer indexes: the cases it does not read.

ascender/rules/producers.py reads the EPP config from a recorded snapshot.
Anything it cannot read for sure goes under "needs a look" and that producer
is left out, so no rule is fed a guess. These tests pin each of those cases,
and the few selector and config shapes the main tests do not use.
Made-up names only."""
from __future__ import annotations

import gzip
import json

import pytest
import yaml

from ascender.rules import producers
from detectors.core import scope

ROLE = "llm_d_ai_role"
DAY = "2026-01-02"


def _cluster(*epps):
    return scope.Cluster(cluster_id="c", pools=(scope.Pool(id="p", namespace="ns"),),
                         epps=tuple(scope.Epp(name=e, pool="p", role="active") for e in epps))


def _producer(name, selector, **kv):
    return {"type": "precise-prefix-cache-producer", "name": name, "parameters": {
        "kvEventsConfig": {"discoverPods": True, **kv,
                           "podDiscoveryConfig": {"podLabelSelector": selector}}}}


def _config(*plugins):
    return yaml.safe_dump({"plugins": list(plugins),
                           "schedulingProfiles": [{"name": "a"}, {"name": "b"}]})


def _deployment(name, args, mount="/config", cm=None):
    return {"metadata": {"name": name}, "spec": {"template": {"spec": {
        "containers": [{"name": "epp", "args": args,
                        "volumeMounts": [{"name": "cfg", "mountPath": mount}]}],
        "volumes": [{"name": "cfg", "configMap": {"name": cm or f"{name}-cm"}}]}}}}


def _record(ws, deployments, configmaps):
    folder = ws / "snapshots" / DAY / "cluster-config" / "ns"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "deployments.json").write_text(json.dumps({"items": deployments}))
    (folder / "configmaps.json").write_text(json.dumps({"items": configmaps}))


def _cm(name, text, key="routing.yaml"):
    return {"metadata": {"name": name}, "data": {key: text}}


def _epp(name, text):
    """A Deployment and its ConfigMap, wired the usual way."""
    return (_deployment(name, ["--config-file", "/config/routing.yaml"]),
            _cm(f"{name}-cm", text))


def _gpu_miss(ws, results):
    folder = ws / "snapshots" / DAY / "series" / producers.GPU_MISS
    folder.mkdir(parents=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": results}}
    (folder / "0.json.gz").write_bytes(gzip.compress(json.dumps(body).encode()))


def _series(plugin, epp="router-a", ns="ns"):
    return {"metric": {"namespace": ns, "app_kubernetes_io_name": epp,
                       **({"plugin_name": plugin} if plugin else {})}, "values": []}


GOOD = _config(_producer("pfx-prefill", "llm-d.ai/role=prefill"),
               _producer("pfx-decode", "llm-d.ai/role=decode"))


# --------------------------------------------------------------------------- #
# The selector
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("selector,role,why", [
    ("llm-d.ai/role=prefill,llm-d.ai/role=prefill", None, "appears twice"),
    ("llm-d.ai/role", None, "does not name the role it keeps"),
    ("llm-d.ai/role in (prefill), app in (a,b)", "prefill", "llm_d_ai_role prefill"),
    ("   ", "all", "no podLabelSelector"),
])
def test_selector_shapes_the_main_tests_do_not_use(selector, role, why):
    got, how = producers.selector_role(selector, ROLE)
    assert got == role and why in how


def test_a_set_term_with_a_comma_inside_is_one_term():
    assert producers._terms("a in (x,y),b=c,") == ["a in (x,y)", "b=c"]


# --------------------------------------------------------------------------- #
# One EPP config
# --------------------------------------------------------------------------- #


def test_a_config_that_is_not_yaml_is_said_and_reads_nothing():
    got = producers.producers_in_config("plugins: [\n", ROLE)
    assert got["index_role"] == {} and "is not YAML" in got["look"][0]


def test_a_producer_that_does_not_discover_pods_is_left_out():
    got = producers.producers_in_config(
        _config(_producer("p", "llm-d.ai/role=decode", discoverPods=False)), ROLE)
    assert got["index_role"] == {}
    assert got["look"] == ["producer p: discoverPods is false, so its pods are not chosen "
                           "by a selector; left out"]


def test_a_producer_without_a_name_is_named_by_its_type():
    plugin = _producer("x", "llm-d.ai/role=decode")
    del plugin["name"]
    got = producers.producers_in_config(_config(plugin), ROLE)
    assert got["index_role"] == {"precise-prefix-cache-producer": "decode"}


# --------------------------------------------------------------------------- #
# From the Deployment to its config text
# --------------------------------------------------------------------------- #


def test_the_equals_form_of_config_file_is_followed():
    dep = _deployment("e", ["--config-file=/config/routing.yaml"])
    text, where = producers._config_of(dep, {"e-cm": _cm("e-cm", "x: 1")})
    assert text == "x: 1" and where == "configmap e-cm key routing.yaml"


@pytest.mark.parametrize("dep,cms,why", [
    (_deployment("e", ["--other"]), {}, "no container passes --config-file"),
    (_deployment("e", ["--config-file"]), {}, "no container passes --config-file"),
    (_deployment("e", ["--config-file", "/elsewhere/r.yaml"]), {},
     "no recorded volume holds --config-file /elsewhere/r.yaml"),
    (_deployment("e", ["--config-file", "/config/r.yaml"]), {"e-cm": _cm("e-cm", "x")},
     "configmap 'e-cm' key 'r.yaml' is not in the recorded configmaps"),
    (_deployment("e", ["--config-file", "/config/routing.yaml"]), {},
     "configmap 'e-cm' key 'routing.yaml' is not in the recorded configmaps"),
])
def test_a_config_it_cannot_reach_says_where_it_stopped(dep, cms, why):
    assert producers._config_of(dep, cms) == (None, why)


def test_a_mount_that_is_a_prefix_of_another_path_is_not_taken():
    """/config does not hold /configuration/r.yaml."""
    dep = _deployment("e", ["--config-file", "/configuration/r.yaml"])
    assert producers._config_of(dep, {"e-cm": _cm("e-cm", "x", key="r.yaml")})[0] is None


# --------------------------------------------------------------------------- #
# infer: every EPP of the pool
# --------------------------------------------------------------------------- #


def test_an_epp_without_a_recorded_deployment_is_said(tmp_path):
    dep, cm = _epp("router-a", GOOD)
    _record(tmp_path, [dep], [cm])
    got = producers.infer(tmp_path, _cluster("router-a", "router-b"), "p", DAY)
    assert "prefix producers: EPP router-b has no recorded Deployment" in got["needs_a_look"]
    assert got["index_role"] == {"pfx-decode": "decode", "pfx-prefill": "prefill"}
    assert got["block"] is not None and "router-b" not in got["from"]


def test_an_epp_whose_config_is_not_recorded_is_said(tmp_path):
    dep, _ = _epp("router-a", GOOD)
    _record(tmp_path, [dep], [_cm("other-cm", "x")])
    got = producers.infer(tmp_path, _cluster("router-a"), "p", DAY)
    assert got["config_found"] is True and got["block"] is None and got["index_role"] == {}
    assert got["needs_a_look"] == [
        "prefix producers: EPP router-a: configmap 'router-a-cm' key 'routing.yaml' is not "
        "in the recorded configmaps"]


def test_a_pool_with_no_epp_in_use_is_said(tmp_path):
    dep, cm = _epp("router-a", GOOD)
    _record(tmp_path, [dep], [cm])
    got = producers.infer(tmp_path, _cluster(), "p", DAY)
    assert got["config_found"] is True and got["block"] is None
    assert got["needs_a_look"] == [f"prefix producers: no EPP in use for pool p on {DAY}"]


def test_the_snapshots_own_epps_come_before_cluster_yaml(tmp_path):
    dep, cm = _epp("router-b", GOOD)
    _record(tmp_path, [dep], [cm])
    (tmp_path / "snapshots" / DAY / "snapshot.json").write_text(json.dumps(
        {"pools": [{"pool_id": "p", "variables": {"epps": ["router-b"]}}]}))
    got = producers.infer(tmp_path, _cluster("router-a"), "p", DAY)
    assert got["epps"] == ["router-b"] and got["needs_a_look"] == []
    assert "EPP router-b" in got["from"]


def test_epps_that_disagree_give_no_block(tmp_path):
    a, cm_a = _epp("router-a", GOOD)
    b, cm_b = _epp("router-b", _config(_producer("pfx-prefill", "llm-d.ai/role=decode")))
    _record(tmp_path, [a, b], [cm_a, cm_b])
    got = producers.infer(tmp_path, _cluster("router-a", "router-b"), "p", DAY)
    assert got["block"] is None and got["index_role"] == {}
    assert len(got["needs_a_look"]) == 1
    assert got["needs_a_look"][0].startswith(
        "prefix producers: the EPPs in use disagree on which pods each producer indexes (")
    assert got["needs_a_look"][0].endswith("); left out until it is clear")


def test_epps_that_agree_give_one_block_naming_both(tmp_path):
    a, cm_a = _epp("router-a", GOOD)
    b, cm_b = _epp("router-b", GOOD)
    _record(tmp_path, [a, b], [cm_a, cm_b])
    got = producers.infer(tmp_path, _cluster("router-a", "router-b"), "p", DAY)
    assert got["needs_a_look"] == []
    assert "EPP router-a (" in got["from"] and "EPP router-b (" in got["from"]


def test_a_config_whose_producers_are_all_left_out_gives_no_block(tmp_path):
    dep, cm = _epp("router-a", _config(_producer("p", "llm-d.ai/role notin (decode)")))
    _record(tmp_path, [dep], [cm])
    got = producers.infer(tmp_path, _cluster("router-a"), "p", DAY)
    assert got["block"] is None and got["from"] is None
    assert got["needs_a_look"][0].startswith("prefix producers: EPP router-a: producer p: ")
    assert got["needs_a_look"][-1] == "prefix producers: no producer's index role could be read"


def test_a_producer_seen_in_the_data_but_not_the_config_is_said(tmp_path):
    dep, cm = _epp("router-a", GOOD)
    _record(tmp_path, [dep], [cm])
    _gpu_miss(tmp_path, [_series("pfx-prefill"), _series("pfx-extra"), _series(None),
                         _series("pfx-other-ns", ns="elsewhere"),
                         _series("pfx-other-epp", epp="router-z")])
    got = producers.infer(tmp_path, _cluster("router-a"), "p", DAY)
    assert got["needs_a_look"] == [
        f"prefix producers: the {DAY} data has producer(s) pfx-extra that the config does "
        "not show; their series are not read"]
    assert got["block"]["index_role"] == {"pfx-decode": "decode", "pfx-prefill": "prefill"}


def test_data_that_shows_only_the_configs_producers_says_nothing(tmp_path):
    dep, cm = _epp("router-a", GOOD)
    _record(tmp_path, [dep], [cm])
    _gpu_miss(tmp_path, [_series("pfx-prefill"), _series("pfx-decode")])
    assert producers.infer(tmp_path, _cluster("router-a"), "p", DAY)["needs_a_look"] == []


def test_infer_newest_with_no_days_reads_nothing(tmp_path):
    assert producers.infer_newest(tmp_path, _cluster("router-a"), "p", []) == {}


def test_infer_newest_names_the_days_it_read_when_none_has_a_config(tmp_path):
    for day in ("2026-01-01", "2026-01-03"):
        (tmp_path / "snapshots" / day).mkdir(parents=True)
    got = producers.infer_newest(tmp_path, _cluster("router-a"), "p",
                                 ["2026-01-03", "2026-01-01"])
    assert got["block"] is None and got["day"] == "2026-01-01"
    assert got["needs_a_look"] == [
        "prefix producers: no recorded EPP config on any day read (2026-01-01..2026-01-03), "
        "so which pods each prefix producer indexes is not known; the rules that need it "
        "ask nothing"]
