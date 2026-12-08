"""Decision R3: each prefix producer is read only on the picks of the role
its index holds.

`llm_d_epp_prefix_gpu_miss_tokens_total{reason="filtered"}` from a producer
whose index holds the other role is not a loss. Which pods each producer
indexes is in the EPP config, which no rule can read: onboarding reads it
from a recorded snapshot into the pool's fit (`prefix_producers`), the owner
confirms it, and the rule pack fills $PREFILL_INDEX_PRODUCERS and
$DECODE_INDEX_PRODUCERS from it. Made-up names only."""
from __future__ import annotations

import json

import pytest
import yaml

from ascender.recorder import lists
from ascender.rules import producers, replay
from detectors.core import facts, scope
from detectors.rule_pack import run_rules

import made_up_cluster as mu

POOL = "alpha"
ROLES = {"pfx-prefill-index": "prefill", "pfx-decode-index": "decode"}


# --------------------------------------------------------------------------- #
# The two variables
# --------------------------------------------------------------------------- #


def test_each_role_reads_only_the_producers_that_index_it():
    values, unavailable = scope.prefix_producer_values(ROLES, pool_id="p", source="fit")
    assert unavailable == {}
    assert values == {
        "PREFILL_INDEX_PRODUCERS": 'endpoint_role="prefill", plugin_name="pfx-prefill-index"',
        "DECODE_INDEX_PRODUCERS": 'endpoint_role="decode", plugin_name="pfx-decode-index"'}


def test_several_producers_of_one_role_are_one_escaped_regex():
    values, _ = scope.prefix_producer_values({"a.b": "prefill", "c": "prefill"},
                                             pool_id="p", source="fit")
    assert values["PREFILL_INDEX_PRODUCERS"] == 'endpoint_role="prefill", plugin_name=~"a\\\\.b|c"'


def test_a_role_no_producer_indexes_matches_no_series():
    values, unavailable = scope.prefix_producer_values({"x": "prefill"}, pool_id="p",
                                                       source="fit")
    assert unavailable == {}
    assert values["DECODE_INDEX_PRODUCERS"] == 'endpoint_role="decode", plugin_name=""'


@pytest.mark.parametrize("roles,why", [
    (None, "does not say which pods each prefix producer's index holds"),
    ({"x": "all"}, "has an index that holds only one role"),
])
def test_no_readable_producer_means_the_rule_asks_nothing(roles, why):
    values, unavailable = scope.prefix_producer_values(roles, pool_id="p", source="fit")
    assert values == {}
    assert set(unavailable) == {"PREFILL_INDEX_PRODUCERS", "DECODE_INDEX_PRODUCERS"}
    assert all(why in r for r in unavailable.values())


def test_a_tool_that_did_not_read_the_fit_says_so():
    with pytest.raises(scope.VariableUnavailable, match="did not read"):
        scope.substitute("x{$PREFILL_INDEX_PRODUCERS}", {})


# --------------------------------------------------------------------------- #
# rules/fitted.yaml
# --------------------------------------------------------------------------- #


def _doc(block):
    entry = {"rules": {}}
    if block is not None:
        entry["prefix_producers"] = block
    return {"schema": "fitted/1", "pools": {"p": entry}}


def test_the_fit_reads_prefix_producers_and_fills_the_scope():
    fit = facts.fitting_from_dict(_doc({"from": "a made-up snapshot", "index_role": ROLES}), "p")
    assert fit.prefix_producers == ROLES
    assert fit.prefix_producers_from == "a made-up snapshot"
    assert fit.as_dict()["prefix_producers"] == ROLES
    cluster = scope.Cluster(cluster_id="c", pools=(scope.Pool(id="p", namespace="ns"),))
    sc = fit.scope_with_producers(scope.pool_scope(cluster, "p"))
    assert scope.substitute("m{$DECODE_INDEX_PRODUCERS}", sc) == \
        'm{endpoint_role="decode", plugin_name="pfx-decode-index"}'


def test_a_fit_without_the_block_is_unchanged():
    fit = facts.fitting_from_dict(_doc(None), "p")
    assert fit.prefix_producers is None and "prefix_producers" not in fit.as_dict()


@pytest.mark.parametrize("block,msg", [
    ({"index_role": ROLES}, "from is required"),
    ({"from": "x", "index_role": {}}, "must map each prefix producer"),
    ({"from": "x", "index_role": {"a": "both"}}, "must be one of"),
    ({"from": "x", "index_role": ROLES, "guess": True}, "unknown key"),
])
def test_a_wrong_block_is_refused(block, msg):
    with pytest.raises(facts.FactsError, match=msg):
        facts.fitting_from_dict(_doc(block), "p")


# --------------------------------------------------------------------------- #
# Reading the EPP config (onboarding)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("selector,role", [
    ("app=x,llm-d.ai/role=prefill", "prefill"),
    ("llm-d.ai/role==decode", "decode"),
    ("llm-d.ai/role in (decode)", "decode"),
    ("llm-d.ai/role in (prefill, decode)", "all"),
    ("app=x", "all"),
    (None, "all"),
    ("llm-d.ai/role!=decode", None),
    ("llm-d.ai/role=both", None),
])
def test_the_role_is_read_from_the_selector(selector, role):
    assert producers.selector_role(selector, "llm_d_ai_role")[0] == role


def _config(*plugins, profiles=2):
    return yaml.safe_dump({"plugins": list(plugins),
                           "schedulingProfiles": [{"name": f"p{i}"} for i in range(profiles)]})


def _producer(name, selector, **kv):
    return {"type": "precise-prefix-cache-producer", "name": name, "parameters": {
        "kvEventsConfig": {"discoverPods": True, **kv,
                           "podDiscoveryConfig": {"podLabelSelector": selector}}}}


def test_only_plugins_with_kv_events_are_producers():
    text = _config({"type": "decode-filter"},
                   _producer("pfx-prefill-index", "m=x,llm-d.ai/role=prefill"),
                   _producer("pfx-decode-index", "m=x,llm-d.ai/role=decode"))
    got = producers.producers_in_config(text, "llm_d_ai_role")
    assert got["index_role"] == ROLES and got["look"] == []


def test_an_index_of_every_pod_without_a_role_split_is_read_as_decode():
    one = producers.producers_in_config(_config(_producer("p", "m=x"), profiles=1),
                                        "llm_d_ai_role")
    two = producers.producers_in_config(_config(_producer("p", "m=x")), "llm_d_ai_role")
    assert one["index_role"] == {"p": "decode"} and two["index_role"] == {"p": "all"}


def test_a_selector_it_cannot_read_is_left_out_and_said():
    got = producers.producers_in_config(
        _config(_producer("p", "llm-d.ai/role notin (decode)")), "llm_d_ai_role")
    assert got["index_role"] == {} and "left out" in got["look"][0]


def _snapshot_config(ws, day, ns, epp, text):
    folder = ws / "snapshots" / day / "cluster-config" / ns
    folder.mkdir(parents=True)
    dep = {"metadata": {"name": epp}, "spec": {"template": {"spec": {
        "containers": [{"name": "epp", "args": ["--config-file", "/config/routing.yaml"],
                        "volumeMounts": [{"name": "cfg", "mountPath": "/config"}]}],
        "volumes": [{"name": "cfg", "configMap": {"name": f"{epp}-cm"}}]}}}}
    cm = {"metadata": {"name": f"{epp}-cm"}, "data": {"routing.yaml": text}}
    (folder / "deployments.json").write_text(json.dumps({"items": [dep]}))
    (folder / "configmaps.json").write_text(json.dumps({"items": [cm]}))


def test_infer_follows_the_epp_to_its_config(tmp_path):
    cluster = scope.Cluster(cluster_id="c", pools=(scope.Pool(id="p", namespace="ns"),),
                            epps=(scope.Epp(name="router-a", pool="p", role="active"),))
    text = _config(_producer("pfx-prefill-index", "llm-d.ai/role=prefill"),
                   _producer("pfx-decode-index", "llm-d.ai/role=decode"))
    _snapshot_config(tmp_path, "2026-01-02", "ns", "router-a", text)
    (tmp_path / "snapshots" / "2026-01-03").mkdir()
    got = producers.infer_newest(tmp_path, cluster, "p", ["2026-01-02", "2026-01-03"])
    assert got["day"] == "2026-01-02" and got["needs_a_look"] == []
    assert got["block"]["index_role"] == ROLES
    assert "router-a-cm key routing.yaml" in got["block"]["from"]


def test_infer_with_no_recorded_config_writes_no_block(tmp_path):
    cluster = scope.Cluster(cluster_id="c", pools=(scope.Pool(id="p", namespace="ns"),),
                            epps=(scope.Epp(name="router-a", pool="p", role="active"),))
    (tmp_path / "snapshots" / "2026-01-02").mkdir(parents=True)
    got = producers.infer_newest(tmp_path, cluster, "p", ["2026-01-02"])
    assert got["block"] is None and "no recorded EPP config" in got["needs_a_look"][0]


# --------------------------------------------------------------------------- #
# The rule pack and the replay
# --------------------------------------------------------------------------- #

RULE = {"id": "made-up-filtered-share", "title": "filtered share", "family": "cache",
        "queries": {
            "part": ('sum(rate(llm_d_epp_prefix_gpu_miss_tokens_total{$NAMESPACE_SELECTOR, '
                     '$EPP_SELECTOR, $PREFILL_INDEX_PRODUCERS, reason="filtered"}[$LOOKBACK]) '
                     'or rate(llm_d_epp_prefix_gpu_miss_tokens_total{$NAMESPACE_SELECTOR, '
                     '$EPP_SELECTOR, $DECODE_INDEX_PRODUCERS, reason="filtered"}[$LOOKBACK]))'),
            "whole": ('sum(rate(llm_d_epp_prefix_gpu_miss_tokens_total{$NAMESPACE_SELECTOR, '
                      '$EPP_SELECTOR, $PREFILL_INDEX_PRODUCERS}[$LOOKBACK]) '
                      'or rate(llm_d_epp_prefix_gpu_miss_tokens_total{$NAMESPACE_SELECTOR, '
                      '$EPP_SELECTOR, $DECODE_INDEX_PRODUCERS}[$LOOKBACK]))')},
        "compute": "share", "unit": "percent", "confidence": "high",
        "explain": "Value {value}.", "tags": []}


def test_a_rule_binds_with_the_fits_producers_and_stops_without_them():
    cluster = scope.Cluster(cluster_id="c", pools=(scope.Pool(id="p", namespace="ns"),),
                            epps=(scope.Epp(name="router-a", pool="p", role="active"),))
    sc = scope.pool_scope(cluster, "p")
    rule = run_rules.build_rule(RULE, "draft.yaml")
    bare = run_rules.bind_rule(rule, sc)
    assert "PREFILL_INDEX_PRODUCERS" in (bare.unbound_reason or "")
    fit = facts.fitting_from_dict(_doc({"from": "x", "index_role": ROLES}), "p")
    bound = run_rules.bind_rule(rule, fit.scope_with_producers(sc))
    assert bound.unbound_reason is None
    assert 'endpoint_role="prefill", plugin_name="pfx-prefill-index"' in bound.queries["whole"]


@pytest.fixture(scope="module")
def made_up(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("r3-replay")
        ws = tmp / "ws"
        mu.build(ws, lists.DEFAULT_DETECTORS, tmp / "discover")
        return ws
    finally:
        mp.undo()


def _write(tmp_path, name, doc):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return p


def test_the_replay_carries_the_drafts_prefix_producers(made_up, tmp_path):
    rules = _write(tmp_path, "rules/draft.yaml", [RULE]).parent
    entry = {"rules": {RULE["id"]: {"state": "on", "why": "R3 test", "levels": {}}}}
    # The made-up workspace's own fit already has the test pool's map; an
    # overlay whose producers each index every role leaves none to read.
    bare = _write(tmp_path, "bare.yaml", {"schema": "fitted/1", "pools": {POOL: {
        **entry, "prefix_producers": {"from": "made up", "index_role": {"x": "all"}}}}})
    with_block = _write(tmp_path, "fit.yaml", {"schema": "fitted/1", "pools": {POOL: {
        **entry, "prefix_producers": {"from": "made up", "index_role": ROLES}}}})
    a = replay.replay(made_up, POOL, scratch=tmp_path / "a", rules=rules, fitted=bare)
    b = replay.replay(made_up, POOL, scratch=tmp_path / "b", rules=rules, fitted=with_block)
    # With no readable producer the rule asks nothing; with one, it asks, and the saved
    # replies (recorded before the rule existed) do not hold its question.
    assert all(d["ran"] for d in a["by_day"] + b["by_day"])
    assert a["summary"][RULE["id"]]["reply_not_recorded_on"] == []
    assert a["by_day"][0]["rules"][RULE["id"]]["replay"]["verdict"] != "not_recorded"
    assert b["summary"][RULE["id"]]["reply_not_recorded_on"] == [mu.DAY]
    staged = yaml.safe_load((tmp_path / "b" / "ws" / mu.DAY / "rules" / "fitted.yaml")
                            .read_text(encoding="utf-8"))
    assert staged["pools"][POOL]["prefix_producers"]["index_role"] == ROLES


def test_the_overlay_leaves_the_days_block_when_the_draft_has_none():
    base = {"schema": "fitted/1", "pools": {"p": {"rules": {}, "prefix_producers": {
        "from": "day", "index_role": ROLES}}}}
    out = replay._fit_overlay(base, {"pools": {"p": {"rules": {}}}}, "p")
    assert out["pools"]["p"]["prefix_producers"]["from"] == "day"
