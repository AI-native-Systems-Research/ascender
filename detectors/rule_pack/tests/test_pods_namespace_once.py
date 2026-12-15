"""Router facts, Step 0: on a pods-form day a rule's
`{$NAMESPACE_SELECTOR, $EPP_SELECTOR}` names the pool's namespace once.

The pods-form $EPP_SELECTOR is `namespace="ns", pod=~"..."` (the namespace
is inside, since pod names are unique per namespace only). The rule pack
writes $NAMESPACE_SELECTOR next to it in every EPP selector (its lint
epp_without_namespace), so core.scope.substitute drops the repeat inside
such a block. Question texts are the stored-reply keys, so this is pinned
before any pods-form day is recorded. All names are made up.
"""

from __future__ import annotations

from detectors.core import scope as core_scope
from detectors.core.tests import test_traffic_pods as tp
from detectors.core.tests.test_scope_pods import namespace_matchers_per_block

from .conftest import RULES_DIR, run_rules


def _scopes():
    c = tp.cluster(tp.pool(inference_pool="ip-a"))
    pods_block = tp.check(c, tp.router("router-v2", "ip-a", 1000.0))["pools"]["pool-a"]
    assert pods_block["epp_selector"]["form"] == "pods"
    producers = {"prod-p": "prefill", "prod-d": "decode"}
    pods = core_scope.with_prefix_producers(
        core_scope.pool_scope(c, "pool-a", traffic=pods_block), producers, source="test")
    legacy = core_scope.with_prefix_producers(
        core_scope.pool_scope(c, "pool-a", active_epps=["epp-a"]), producers, source="test")
    return pods, legacy


def _questions():
    """Every question template the shipped rules can send, with the
    default downgrade question."""
    out = [run_rules.DEFAULT_SATURATION_QUERY]
    for rule in run_rules.load_rules(RULES_DIR):
        out.extend(rule.all_queries_including_guards_and_corroborate())
    return out


def test_no_pods_form_rule_question_repeats_the_namespace():
    pods, _legacy = _scopes()
    both = 0
    for template in _questions():
        text = run_rules.render_names(template, pods)
        assert all(n <= 1 for n in namespace_matchers_per_block(text)), text
        if 'namespace="ns1", pod=~"router-v2-' in text:
            both += 1
        # The questions with the EPP selector name the routers by their pods.
        if core_scope.uses_variable(template, "EPP_SELECTOR"):
            assert 'pod=~"router-v2-' in text, text
    assert both > 0


def test_a_legacy_rule_question_is_the_plain_fill_as_before():
    _pods, legacy = _scopes()
    for template in _questions():
        plain = core_scope.VARIABLE_RE.sub(
            lambda m: m.group(0) if m.group(1) == "LOOKBACK" else legacy.values[m.group(1)],
            template)
        assert run_rules.render_names(template, legacy) == plain
