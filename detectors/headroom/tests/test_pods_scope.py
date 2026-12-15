"""G13 (router facts, Step 0): a pods-form selector already names the pool's
namespace, so headroom adds no second one, even when a router name repeats
in another namespace. The app-label form still gets the prefix, as before.

All names are made up. No network.
"""

from __future__ import annotations

from detectors.core import scope as core_scope
from detectors.core.tests import test_traffic_pods as tp
from detectors.headroom import promql


def _cluster():
    return core_scope.cluster_from_dict({
        "cluster_id": "made-up-cluster",
        "pools": [{"id": "pool-a", "namespace": "ns1", "model": "m-1",
                   "inference_pool": "ip-a"},
                  {"id": "pool-b", "namespace": "ns2", "model": "m-1"}],
        "epps": [{"name": "router-v2", "pool": "pool-b", "role": "active"}],
    })


def test_g13_no_double_namespace_prefix_for_the_pods_form():
    c = _cluster()
    block = tp.check(c, tp.router("router-v2", "ip-a", 1000.0))["pools"]["pool-a"]
    assert block["epp_selector"]["form"] == "pods"
    s = promql.pool_scope_for(c, "pool-a", "24h", traffic=block,
                              seen=(("ns2", "router-v2"),))
    sel = s.values["EPP_SELECTOR"]
    assert sel.startswith('namespace="ns1", pod=~"router-v2-')
    assert sel.count('namespace="ns1"') == 1
    assert not any("also exist outside" in n for n in s.notes)


def test_g13_the_app_form_still_gets_the_namespace_in_front():
    c = _cluster()
    block = tp.check(c, tp.router("router-v1", "ip-a", 1000.0, app="router-v2"))[
        "pools"]["pool-a"]
    assert block["epp_selector"]["form"] == "app"
    s = promql.pool_scope_for(c, "pool-a", "24h", traffic=block)
    assert s.values["EPP_SELECTOR"] == 'namespace="ns1", app_kubernetes_io_name="router-v2"'


def test_a_template_with_both_variables_names_the_namespace_once_in_the_pods_form():
    """prefill_kv_imbalance's saturation question writes
    {$NAMESPACE_SELECTOR, $EPP_SELECTOR}: on a pods-form day the namespace
    is written once there, and kept where $EPP_SELECTOR stands alone."""
    from detectors.headroom.opportunities import prefill_kv_imbalance as pkv
    c = _cluster()
    block = tp.check(c, tp.router("router-v2", "ip-a", 1000.0))["pools"]["pool-a"]
    s = promql.pool_scope_for(c, "pool-a", "24h", traffic=block,
                              seen=(("ns2", "router-v2"),))
    pods = s.values["EPP_SELECTOR"][len('namespace="ns1", '):]
    with promql.using_scope(s, c):
        got = pkv._pool_saturation("24h")
        alone = promql.epp_query("max(llm_d_epp_flow_control_stale_endpoints{$EPP_SELECTOR})")
    assert got == ('quantile_over_time(0.99, max(llm_d_epp_flow_control_pool_saturation'
                   '{namespace="ns1", ' + pods + ', stage="effective"})[24h:1m])')
    assert got.count('namespace="ns1"') == 1
    assert alone == ('max(llm_d_epp_flow_control_stale_endpoints'
                     '{namespace="ns1", ' + pods + '})')


def test_the_app_form_with_the_namespace_in_front_keeps_its_text():
    """The legacy shared-name case is legacy text: unchanged, byte for byte."""
    from detectors.headroom.opportunities import prefill_kv_imbalance as pkv
    c = _cluster()
    block = tp.check(c, tp.router("router-v1", "ip-a", 1000.0, app="router-v2"))[
        "pools"]["pool-a"]
    s = promql.pool_scope_for(c, "pool-a", "24h", traffic=block)
    with promql.using_scope(s, c):
        got = pkv._pool_saturation("24h")
    assert got == ('quantile_over_time(0.99, max(llm_d_epp_flow_control_pool_saturation'
                   '{namespace="ns1", namespace="ns1", app_kubernetes_io_name="router-v2", '
                   'stage="effective"})[24h:1m])')


def test_a_declared_pod_label_with_the_namespace_in_front_keeps_its_text():
    """Legacy text, unchanged: two EPPs declared by a pod label, one of whose
    names is also used in another namespace. headroom puts the namespace in
    front, so the value looks like the pods form (`namespace="ns1",
    pod=~"a|b"`), but it is not the pods form: the block keeps its repeat,
    as before Step 0."""
    from detectors.headroom.opportunities import prefill_kv_imbalance as pkv
    c = core_scope.cluster_from_dict({
        "cluster_id": "made-up-cluster",
        "pools": [{"id": "pool-a", "namespace": "ns1", "model": "m-1"},
                  {"id": "pool-b", "namespace": "ns2", "model": "m-1"}],
        "epps": [{"name": "epp-a", "pool": "pool-a", "role": "active",
                  "match": {"label": "pod", "value": "epp-a-0"}},
                 {"name": "epp-b", "pool": "pool-a", "role": "active",
                  "match": {"label": "pod", "value": "epp-b-0"}},
                 {"name": "epp-a", "pool": "pool-b", "role": "active"}],
    })
    s = promql.pool_scope_for(c, "pool-a", "1d")
    assert s.values["EPP_SELECTOR"] == 'namespace="ns1", pod=~"epp-a-0|epp-b-0"'
    assert s.epp_form == "app"
    with promql.using_scope(s, c):
        got = pkv._pool_saturation("1d")
    assert got == ('quantile_over_time(0.99, max(llm_d_epp_flow_control_pool_saturation'
                   '{namespace="ns1", namespace="ns1", pod=~"epp-a-0|epp-b-0", '
                   'stage="effective"})[1d:1m])')
    # The stored values render the same text.
    stored = s.as_dict()["variables"]
    assert core_scope.substitute("x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}", stored) == \
        'x{namespace="ns1", namespace="ns1", pod=~"epp-a-0|epp-b-0"}'
