"""The pods-form selector (router facts, Step 0, part 5.2).

A labelled pool keeps today's app-label text. Any other pool's routers go by
`namespace="ns", pod=~"<Deployment pattern>"`, which covers every
ReplicaSet of the measured Deployments and never another router's pods.
All names are made up (pool-a, router-v1, ip-a, ns1).

Test names follow the Step 0 design: G6 (the pattern), G11 (the app form is
kept), plus the lint and the provisional flag.
"""
from __future__ import annotations

import re

import pytest

from detectors.core import scope, traffic
from detectors.core.tests import test_traffic_pods as tp

K = "[" + scope.POD_HASH_CHARS + "]"


def pods_of(name, rs, n=2):
    return [f"{name}-{rs}-{s}" for s in tp.SUFFIXES[:n]]


ROUTER_PODS = {
    ("router-v1", "deployment"): pods_of("router-v1", "6fd477d685") + pods_of("router-v1", "5b8f9c7d4"),
    ("router-v2", "deployment"): pods_of("router-v2", "7c9d5b8f4c"),
    ("router", "deployment"): pods_of("router", "6fd477d685"),
    ("router-x", "statefulset"): ["router-x-0", "router-x-1", "router-x-12"],
    ("router-x-0-lone", "pod"): ["router-x-0-lone"],
}


@pytest.mark.parametrize("key", sorted(ROUTER_PODS))
def test_g6_a_pattern_matches_its_own_pods_and_never_another_routers(key):
    pattern = scope.pod_pattern(*key)
    for other, pods in ROUTER_PODS.items():
        for pod in pods:
            assert bool(re.fullmatch(pattern, pod)) == (other == key), (key, pod)
            # The pattern and router_identity agree on every pod.
            if other[1] != "pod":
                assert traffic.router_identity(pod)[:2] == other


def test_g6_the_matcher_text_holds_every_router_sorted_and_escaped():
    text, notes = scope.pod_pattern_matcher([
        {"name": "router-v2", "kind": "deployment"},
        {"name": "router.x", "kind": "statefulset"}])
    assert text == ('pod=~"router-v2-' + K + '{6,10}-' + K + '{5}|router\\\\.x-(0|[1-9][0-9]*)"')
    assert notes == []


def test_g6_a_pattern_that_would_match_another_routers_pod_lists_its_own_pods():
    routers = [{"name": "router-x", "kind": "statefulset", "pods": ["router-x-0", "router-x-1"]},
               {"name": "router-v2", "kind": "deployment"}]
    text, notes = scope.pod_pattern_matcher(routers, avoid=["router-x-7", "other-0"])
    assert text == 'pod=~"router-v2-' + K + '{6,10}-' + K + '{5}|router-x-0|router-x-1"'
    assert len(notes) == 1 and "router-x-7" in notes[0]
    with pytest.raises(scope.ScopeError):
        scope.pod_pattern_matcher([{"name": "router-x", "kind": "statefulset"}],
                                  avoid=["router-x-7"])


def test_g6_the_pods_form_renders_namespace_and_pattern():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    r = tp.check(c, tp.router("router-v1", "ip-a", 0.0),
                 tp.router("router-v2", "ip-a", 1000.0, pods=2, rs=tp.RS_NEW))
    block = r["pools"]["pool-a"]
    s = scope.pool_scope(c, "pool-a", traffic=block)
    assert s.values["EPP_SELECTOR"] == (
        'namespace="ns1", pod=~"router-v2-[bcdfghjklmnpqrstvwxz2456789]{6,10}-'
        '[bcdfghjklmnpqrstvwxz2456789]{5}"')
    assert s.values["EPP_ACTIVE"] == "router-v2"
    assert s.epp_match == block["epp_match"] and s.epp_match["label"] == "pod"
    assert block["epp_selector"]["other_pods"] == [tp.pod_of("router-v1")]
    # The text depends only on the measured Deployments: another ReplicaSet
    # of router-v2 on another day gives the same text.
    r2 = tp.check(c, tp.router("router-v2", "ip-a", 1000.0, rs="5b8f9c7d4"))
    assert scope.pool_scope(c, "pool-a", traffic=r2["pools"]["pool-a"]).values[
        "EPP_SELECTOR"] == s.values["EPP_SELECTOR"]


def test_g11_a_labelled_pool_keeps_todays_app_label_text():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    pods_block = tp.check(c, tp.router("router-v1", "ip-a", 0.0, app="epp-v1"),
                          tp.router("router-v2", "ip-a", 1000.0, app="epp-v2",
                                    rs=tp.RS_NEW))["pools"]["pool-a"]
    _tr, rd = tp.router("router-v1", "ip-a", 0.0, app="epp-v1")
    _tr2, rd2 = tp.router("router-v2", "ip-a", 1000.0, app="epp-v2", rs=tp.RS_NEW)
    legacy_tr = tp.vector([({"namespace": "ns1", tp.APP: "epp-v1"}, 0.0),
                           ({"namespace": "ns1", tp.APP: "epp-v2"}, 1000.0)])
    legacy_block = traffic.check_traffic(c, legacy_tr, [tp.vector(rd + rd2)])["pools"]["pool-a"]
    new = scope.pool_scope(c, "pool-a", traffic=pods_block)
    old = scope.pool_scope(c, "pool-a", traffic=legacy_block)
    assert pods_block["epp_selector"]["form"] == "app"
    assert new.values["EPP_SELECTOR"] == old.values["EPP_SELECTOR"] == \
        'app_kubernetes_io_name="epp-v2"'
    assert new.epps == old.epps and new.epp_match is None
    assert "provisional" not in new.as_dict()


def test_a_stopped_pods_block_leaves_the_selector_unavailable():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    block = tp.check(c, tp.router("router-v1", "ip-a", 0.0))["pools"]["pool-a"]
    s = scope.pool_scope(c, "pool-a", traffic=block)
    assert "EPP_SELECTOR" in s.unavailable and "EPP_SELECTOR" not in s.values
    assert "no router of pool pool-a carried traffic" in s.unavailable["EPP_SELECTOR"]


def test_a_provisional_block_makes_a_provisional_scope():
    c = tp.cluster(tp.pool())
    carry = tp._history(c)
    block = tp.check(c, tp.router("router-v1", "ip-a", 0.0),
                     tp.router("router-v2", "ip-a2", 1000.0, model="m-9", rs=tp.RS_NEW),
                     carry=carry)["pools"]["pool-a"]
    s = scope.pool_scope(c, "pool-a", traffic=block)
    assert s.provisional is True and s.as_dict()["provisional"] is True
    assert s.values["EPP_SELECTOR"].startswith('namespace="ns1", pod=~"router-v2-')
    assert scope.pool_scope(c, "pool-a").provisional is False


@pytest.mark.parametrize("q", [
    'sum(llm_d_epp_x{$EPP_SELECTOR, pod="router-v1-6fd477d685-4njlx"})',
    'max(vllm:x{$VLLM_SELECTOR, pod=~"srv-.*"})',
    'sum(llm_d_epp_x{$EPP_SELECTOR, pod!=""})',
])
def test_the_lint_flags_a_literal_pod_matcher(q):
    assert "names_pod" in [p.code for p in scope.lint_query(q)]


def test_the_lint_leaves_exported_pod_and_the_scope_variables_alone():
    for q in ('count(DCGM_X{$DCGM_SELECTOR, exported_pod!=""})',
              'sum by (pod) (llm_d_epp_x{$NAMESPACE_SELECTOR, $EPP_SELECTOR})'):
        assert "names_pod" not in [p.code for p in scope.lint_query(q)]


def test_a_pods_selector_with_no_router_pods_is_unavailable_not_guessed():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    block = {"form": "pods", "epps": ["epp-a"], "epp_rules_stopped": False,
             "epp_selector": {"form": "pods", "routers": [], "other_pods": []}}
    s = scope.pool_scope(c, "pool-a", traffic=block)
    assert "EPP_SELECTOR" not in s.values and "no pod label" in s.unavailable["EPP_SELECTOR"]


# --------------------------------------------------------------------------- #
# One namespace per selector block: a pods-form $EPP_SELECTOR already holds
# the namespace, so in a block that also has $NAMESPACE_SELECTOR it is
# written once. $EPP_SELECTOR alone keeps it. Legacy values are unchanged.
# --------------------------------------------------------------------------- #

_NS_MATCHER = re.compile(r"(?<![A-Za-z0-9_])namespace\s*(?:=~|!~|!=|=)")


def namespace_matchers_per_block(text):
    """How many `namespace` matchers each `{...}` block of a rendered text
    holds (quoted strings skipped, so a regex's `{6,10}` is no block)."""
    masked = scope._mask_strings(text)
    return [len(_NS_MATCHER.findall(masked[m.start():m.end()]))
            for m in re.finditer(r"\{[^{}]*\}", masked)]


def repeats_namespace(text):
    return any(n > 1 for n in namespace_matchers_per_block(text))


def _pods_scope():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    block = tp.check(c, tp.router("router-v2", "ip-a", 1000.0))["pools"]["pool-a"]
    s = scope.pool_scope(c, "pool-a", traffic=block)
    assert s.values["EPP_SELECTOR"].startswith('namespace="ns1", pod=~"router-v2-')
    return s


PODS = 'pod=~"router-v2-' + K + '{6,10}-' + K + '{5}"'


def test_pods_value_in_a_block_with_both_variables_names_the_namespace_once():
    s = _pods_scope()
    got = scope.substitute(
        'sum(increase(llm_d_epp_request_total{$NAMESPACE_SELECTOR, $EPP_SELECTOR}[1d]))', s)
    assert got == ('sum(increase(llm_d_epp_request_total{namespace="ns1", ' + PODS + '}[1d]))')
    assert not repeats_namespace(got)
    # Either order, other matchers, and a block over several lines.
    got = scope.substitute('max(x{$EPP_SELECTOR, stage="e", $NAMESPACE_SELECTOR})', s)
    assert got == 'max(x{' + PODS + ', stage="e", namespace="ns1"})'
    got = scope.substitute('max(x{\n  $NAMESPACE_SELECTOR,\n  $EPP_SELECTOR,\n'
                           '  stage="effective"\n})', s)
    assert got == 'max(x{\n  namespace="ns1",\n  ' + PODS + ',\n  stage="effective"\n})'


def test_pods_value_alone_in_a_block_keeps_the_namespace():
    s = _pods_scope()
    assert scope.substitute("max(llm_d_epp_x{$EPP_SELECTOR})", s) == \
        'max(llm_d_epp_x{namespace="ns1", ' + PODS + '})'
    assert scope.substitute("$EPP_SELECTOR", s) == s.values["EPP_SELECTOR"]
    # A $NAMESPACE_SELECTOR in another block does not count.
    assert scope.substitute("a{$NAMESPACE_SELECTOR} / b{$EPP_SELECTOR}", s) == \
        'a{namespace="ns1"} / b{namespace="ns1", ' + PODS + '}'


@pytest.mark.parametrize("epp, want", [
    # Today's app-label text.
    ('app_kubernetes_io_name="epp-a"', 'namespace="ns1", app_kubernetes_io_name="epp-a"'),
    # headroom's shared-name case: the namespace in front of an app label.
    # Its repeat is legacy text and stays, byte for byte.
    ('namespace="ns1", app_kubernetes_io_name=~"epp-a|epp-b"',
     'namespace="ns1", namespace="ns1", app_kubernetes_io_name=~"epp-a|epp-b"'),
    # An EPP told apart by its job, and a pod label with no namespace.
    ('job="epp-a"', 'namespace="ns1", job="epp-a"'),
    ('pod=~"epp-a-.*"', 'namespace="ns1", pod=~"epp-a-.*"'),
    # Another namespace's pods: not this pool's namespace, so not dropped.
    ('namespace="ns2", pod=~"epp-a-.*"', 'namespace="ns1", namespace="ns2", pod=~"epp-a-.*"'),
])
def test_legacy_values_render_exactly_as_before(epp, want):
    values = {"NAMESPACE_SELECTOR": 'namespace="ns1"', "EPP_SELECTOR": epp}
    assert scope.pods_epp_without_namespace(values) is None
    assert scope.substitute("x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}", values) == "x{" + want + "}"
    # Exactly the plain fill, as before the change.
    plain = "x{" + values["NAMESPACE_SELECTOR"] + ", " + values["EPP_SELECTOR"] + "}"
    assert scope.substitute("x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}", values) == plain


def test_legacy_pool_scopes_render_as_before():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    s = scope.pool_scope(c, "pool-a", active_epps=["epp-a"])
    t = "x{$NAMESPACE_SELECTOR, $EPP_SELECTOR} / y{$EPP_SELECTOR}"
    assert scope.substitute(t, s) == ('x{namespace="ns1", app_kubernetes_io_name="epp-a"} / '
                                      'y{app_kubernetes_io_name="epp-a"}')


def test_two_blocks_one_with_both_variables_and_one_with_the_epp_only():
    s = _pods_scope()
    t = ('sum(llm_d_epp_a{$NAMESPACE_SELECTOR, $EPP_SELECTOR, x=~"a{2}"})'
         ' / sum(llm_d_epp_b{$EPP_SELECTOR})')
    got = scope.substitute(t, s)
    assert got == ('sum(llm_d_epp_a{namespace="ns1", ' + PODS + ', x=~"a{2}"})'
                   ' / sum(llm_d_epp_b{namespace="ns1", ' + PODS + '})')
    assert namespace_matchers_per_block(got) == [1, 1]


def test_a_plain_mapping_gives_the_same_text_as_the_pool_scope():
    s = _pods_scope()
    assert s.epp_form == "pods"
    stored = s.as_dict()["variables"]          # keys with `$`, as a snapshot keeps them
    assert stored["$EPP_FORM"] == "pods"
    for t in ("x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}[1d]",
              "x{$EPP_SELECTOR} + y{$NAMESPACE_SELECTOR, $EPP_SELECTOR, a=\"b\"}",
              "$EPP_SELECTOR"):
        assert scope.substitute(t, stored) == scope.substitute(t, s.mapping()) == \
            scope.substitute(t, s)
    assert not repeats_namespace(scope.substitute("x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}", stored))


def test_the_rule_goes_by_the_pods_marker_not_by_how_the_value_looks():
    """A legacy value can have the pods form's shape: headroom's shared-name
    prefix on a declared pod label with two values gives
    `namespace="ns1", pod=~"a|b"`. Without the marker it keeps its repeat."""
    shaped = {"NAMESPACE_SELECTOR": 'namespace="ns1"',
              "EPP_SELECTOR": 'namespace="ns1", pod=~"epp-a-0|epp-b-0"'}
    t = "x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}"
    assert scope.pods_epp_without_namespace(shaped) is None
    assert scope.substitute(t, shaped) == \
        'x{namespace="ns1", namespace="ns1", pod=~"epp-a-0|epp-b-0"}'
    # The same value marked as the pods form names the namespace once.
    for key in ("EPP_FORM", "$EPP_FORM"):
        assert scope.substitute(t, {**shaped, key: "pods"}) == \
            'x{namespace="ns1", pod=~"epp-a-0|epp-b-0"}'
    # A pool scope that is not the pods form has no marker, stored or not.
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    legacy = scope.pool_scope(c, "pool-a", active_epps=["epp-a"])
    assert legacy.epp_form == "app" and "EPP_FORM" not in legacy.mapping()
    assert "$EPP_FORM" not in legacy.as_dict()["variables"]


def test_a_template_with_both_variables_still_lints_clean():
    q = 'sum(increase(llm_d_epp_request_total{$NAMESPACE_SELECTOR, $EPP_SELECTOR}[$LOOKBACK]))'
    assert scope.lint_query(q) == []
