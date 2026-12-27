from pathlib import Path

import pytest
import yaml

from detectors.core import scope
from detectors.core.scope import ServerLabel
from detectors.core.tests import helpers

DETECTORS = Path(__file__).resolve().parents[2]


# --- loading cluster.yaml ---------------------------------------------------------

def test_load_the_shared_test_cluster_file():
    c = helpers.shared()
    assert len(c.pools) == 1 and len(c.epps) == 3
    pool = c.pools[0]
    assert pool.expected_servers == 40 and pool.server_label is not None
    assert pool.expected_pods == {"prefill": 24, "decode": 16, "epp": 3, "proxy": 1}
    assert [e.role for e in c.epps].count("active") == 1
    assert c.prometheus is None        # the test file holds no URL or token


def test_multi_pool_cluster():
    c = helpers.multi()
    assert c.pool_ids() == ["alpha", "beta", "gamma"]
    assert c.shares_namespace("alpha") and c.shares_namespace("beta")
    assert not c.shares_namespace("gamma")
    assert [e.name for e in c.active_epps("alpha")] == ["alpha-epp-v2"]
    assert [e.name for e in c.epps_for("gamma", ["retired"])] == ["gamma-epp-v0"]
    assert c.epp("beta-epp-v7").pool == "beta"
    assert c.epp("beta-epp-v7", "gamma-serving") is None
    assert c.namespaces() == ["gamma-serving", "shared-serving"]
    assert c.epps[0].since == "2026-11-01"


def test_epps_are_hints_a_pool_may_have_none():
    doc = {"cluster_id": "x", "pools": [{"id": "p", "namespace": "n"}]}
    c = scope.cluster_from_dict(doc)
    assert c.active_epps("p") == []


def test_yaml_dates_become_text(tmp_path):
    f = tmp_path / "cluster.yaml"
    f.write_text("cluster_id: x\npools: [{id: p, namespace: n}]\n"
                 "epps: [{name: e, pool: p, role: active, since: 2026-11-01}]\n")
    assert scope.load_cluster(f).epps[0].since == "2026-11-01"


def test_extra_pool_keys_are_kept():
    doc = {"cluster_id": "x", "pools": [{"id": "p", "namespace": "n", "cost_model": "c.yaml"}]}
    assert scope.cluster_from_dict(doc).pools[0].extra == {"cost_model": "c.yaml"}


@pytest.mark.parametrize("doc,needle", [
    ({}, "cluster_id"),
    ({"cluster_id": "x"}, "pools"),
    ({"cluster_id": "x", "pools": []}, "pools"),
    ({"cluster_id": "x", "pools": [{"id": "p"}]}, "namespace"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n"}, {"id": "p", "namespace": "m"}]},
     "unique"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n", "server_label": "v"}]}, "server_label"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n", "expected_servers": -1}]},
     "expected_servers"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n"}],
      "epps": [{"name": "e", "pool": "q", "role": "active"}]}, "not a declared pool"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n"}],
      "epps": [{"name": "e", "pool": "p", "role": "live"}]}, "role"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n"}],
      "epps": [{"name": "e", "pool": "p", "role": "active"}, {"name": "e", "pool": "p", "role": "spare"}]},
     "twice"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n", "inference_pool": "i"},
                                   {"id": "q", "namespace": "n", "inference_pool": "i"}]}, "inference_pool"),
    ({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n", "server_label": {"name": "l", "value": "v"}},
                                   {"id": "q", "namespace": "n", "server_label": {"name": "l", "value": "v"}}]},
     "server_label"),
])
def test_bad_cluster_files_are_refused(doc, needle):
    with pytest.raises(scope.ClusterConfigError, match=needle):
        scope.cluster_from_dict(doc)


def test_missing_file(tmp_path):
    with pytest.raises(scope.ClusterConfigError, match="not found"):
        scope.load_cluster(tmp_path / "cluster.yaml")


def test_unknown_pool():
    with pytest.raises(scope.ScopeError, match="not declared"):
        helpers.multi().pool("zeta")


# --- rendering ----------------------------------------------------------------------

def test_single_pool_variables_match_todays_spelling():
    s = scope.pool_scope(helpers.single(), "main")
    assert s.values == {
        "NAMESPACE": "main-serving",
        "NAMESPACE_SELECTOR": 'namespace="main-serving"',
        "VLLM_SELECTOR": 'namespace="main-serving"',
        "DCGM_SELECTOR": 'exported_namespace="main-serving"',
        "EPP_SELECTOR": 'app_kubernetes_io_name="main-epp-v4"',
        "EPP_ACTIVE": "main-epp-v4",
        "ROLE_LABEL": "llm_d_ai_role",
        "LOOKBACK": "1d",
    }
    # This pool declares no expected_pods, so the pod counts are unavailable
    # rather than guessed: a rule that needs one is not asked here.
    assert sorted(s.unavailable) == ["DECODE_PODS", "PREFILL_PODS"]
    assert "declares no expected_pods" in s.unavailable["PREFILL_PODS"]
    assert not s.shared_namespace
    assert s.server_label_source == "not_needed" and s.epps_from == "cluster.yaml"


def test_the_pod_counts_come_from_expected_pods():
    c = helpers.single(expected_pods={"prefill": 6, "decode": 10})
    s = scope.pool_scope(c, "main")
    assert (s.values["PREFILL_PODS"], s.values["DECODE_PODS"]) == ("6", "10")
    assert "PREFILL_PODS" not in s.unavailable
    # A role the pool does not list stays unavailable on its own.
    one = scope.pool_scope(helpers.single(expected_pods={"prefill": 6}), "main")
    assert one.values["PREFILL_PODS"] == "6"
    assert "has no decode" in one.unavailable["DECODE_PODS"]


def test_shared_namespace_adds_the_server_label():
    c = helpers.multi()
    a = scope.pool_scope(c, "alpha", servers=["a-0", "a-1"])
    assert a.values["VLLM_SELECTOR"] == 'namespace="shared-serving", llm_d_ai_guide="alpha-prod"'
    assert a.values["DCGM_SELECTOR"] == 'exported_namespace="shared-serving", exported_pod=~"a-0|a-1"'
    assert a.server_label_source == "cluster.yaml"


def test_shared_namespace_without_label_is_unavailable_until_inferred():
    c = helpers.multi()
    b = scope.pool_scope(c, "beta")
    assert "VLLM_SELECTOR" in b.unavailable and "DCGM_SELECTOR" in b.unavailable
    with pytest.raises(scope.VariableUnavailable, match="several pools"):
        scope.substitute("sum(vllm:x{$VLLM_SELECTOR})", b)
    b2 = scope.pool_scope(c, "beta", server_label=ServerLabel("llm_d_ai_guide", "beta-prod"))
    assert b2.values["VLLM_SELECTOR"] == 'namespace="shared-serving", llm_d_ai_guide="beta-prod"'
    assert b2.server_label_source == "inferred"
    assert any("inferred, not confirmed" in n for n in b2.notes)


def test_cluster_yaml_label_beats_an_inferred_one():
    a = scope.pool_scope(helpers.multi(), "alpha", server_label=ServerLabel("llm_d_ai_guide", "other"))
    assert a.values["VLLM_SELECTOR"].endswith('llm_d_ai_guide="alpha-prod"')
    assert any("differs" in n for n in a.notes)


def test_gamma_is_alone_in_its_namespace():
    g = scope.pool_scope(helpers.multi(), "gamma")
    assert g.values["VLLM_SELECTOR"] == 'namespace="gamma-serving"'
    assert g.values["DCGM_SELECTOR"] == 'exported_namespace="gamma-serving"'


def test_epp_selector_one_and_many():
    c = helpers.multi()
    one = scope.pool_scope(c, "alpha", active_epps=["alpha-epp-v3"])
    assert one.values["EPP_SELECTOR"] == 'app_kubernetes_io_name="alpha-epp-v3"'
    many = scope.pool_scope(c, "alpha", active_epps=["alpha-epp-v3", "alpha-epp-v2", "alpha-epp-v3"])
    assert many.values["EPP_SELECTOR"] == 'app_kubernetes_io_name=~"alpha-epp-v2|alpha-epp-v3"'
    assert many.values["EPP_ACTIVE"] == "alpha-epp-v2,alpha-epp-v3"
    assert many.epps_from == "traffic"


def test_epp_selector_from_a_traffic_block():
    c = helpers.multi()
    ok = {"status": "adapted", "epp_rules_stopped": False, "epps": ["alpha-epp-v3"], "reasons": []}
    assert scope.pool_scope(c, "alpha", traffic=ok).values["EPP_SELECTOR"] == \
        'app_kubernetes_io_name="alpha-epp-v3"'
    stop = {"status": "unknown", "epp_rules_stopped": True, "epps": [],
            "reasons": ["no EPP of pool alpha carried traffic"]}
    s = scope.pool_scope(c, "alpha", traffic=stop)
    with pytest.raises(scope.VariableUnavailable, match="stopped.*no EPP of pool alpha"):
        scope.substitute("sum(llm_d_epp_x{$EPP_SELECTOR})", s)
    assert scope.substitute("sum(vllm:x{$VLLM_SELECTOR})",
                            scope.pool_scope(c, "gamma", traffic=stop)) == 'sum(vllm:x{namespace="gamma-serving"})'


def test_no_active_epp_means_epp_selector_unavailable():
    c = scope.cluster_from_dict({"cluster_id": "x", "pools": [{"id": "p", "namespace": "n"}]})
    s = scope.pool_scope(c, "p")
    with pytest.raises(scope.VariableUnavailable, match="no EPP in use"):
        scope.substitute("$EPP_ACTIVE", s)


def test_regex_escaping():
    assert scope.regex_alternation(["a.b", "c-d", "e+f"]) == r"a\.b|c-d|e\+f"
    assert scope.set_matcher("x", ["a.b", "c"]) == 'x=~"a\\\\.b|c"'
    assert scope.promql_string('q"\\') == '"q\\"\\\\"'
    with pytest.raises(scope.ScopeError):
        scope.set_matcher("x", [])


def test_as_dict_for_snapshot_variables():
    d = scope.pool_scope(helpers.single(expected_pods={"prefill": 6, "decode": 10}),
                         "main").as_dict()
    assert d["variables"]["$EPP_SELECTOR"] == 'app_kubernetes_io_name="main-epp-v4"'
    assert d["variables"]["$PREFILL_PODS"] == "6"
    assert d["unavailable"] == {} and d["pool_id"] == "main"


# --- substitution ------------------------------------------------------------------

def test_substitute_and_unknown_variable():
    s = scope.pool_scope(helpers.single(), "main", lookback="7d")
    q = 'sum(rate(vllm:x{$VLLM_SELECTOR, $ROLE_LABEL="prefill"}[$LOOKBACK]))'
    assert scope.substitute(q, s) == 'sum(rate(vllm:x{namespace="main-serving", llm_d_ai_role="prefill"}[7d]))'
    with pytest.raises(scope.UnknownVariable, match=r"\$POOL"):
        scope.substitute("x{$POOL}", s)
    with pytest.raises(scope.UnknownVariable):
        scope.substitute("x{$vllm_selector}", s)


def test_label_replace_dollars_are_not_variables():
    q = 'label_replace(up{$NAMESPACE_SELECTOR}, "pod", "$1", "exported_pod", "(.+)") or ${1}'
    assert scope.variables_in(q) == ["NAMESPACE_SELECTOR"]
    assert '"$1"' in scope.substitute(q, scope.pool_scope(helpers.single(), "main"))


def test_substitute_plain_mapping():
    assert scope.substitute("[$LOOKBACK]", {"$LOOKBACK": "1d"}) == "[1d]"
    with pytest.raises(scope.VariableUnavailable, match="not provided"):
        scope.substitute("$NAMESPACE", {"LOOKBACK": "1d"})


def test_uses_epp_selector():
    assert scope.uses_epp_selector("x{$EPP_SELECTOR}")
    assert scope.uses_epp_selector("label $EPP_ACTIVE")
    assert not scope.uses_epp_selector("x{$EPP_SELECTORS}")   # a different (unknown) name
    assert not scope.uses_epp_selector("vllm:x{$VLLM_SELECTOR}")


# --- the linter -----------------------------------------------------------------------

def codes(q, **kw):
    return [p.code for p in scope.lint_query(q, **kw)]


@pytest.mark.parametrize("q", [
    'sum by (pod) (rate(vllm:x_total{$VLLM_SELECTOR}[$LOOKBACK]))',
    'avg(vllm:kv_cache_usage_perc{$VLLM_SELECTOR, $ROLE_LABEL="decode"})',
    'count(DCGM_FI_DEV_GPU_UTIL{$DCGM_SELECTOR})',
    'max(llm_d_epp_flow_control_stale_endpoints{$EPP_SELECTOR})',
    'sum(llm_d_epp_x{$NAMESPACE_SELECTOR, $EPP_SELECTOR}) / on() group_left() max(up{$NAMESPACE_SELECTOR})',
    'quantile_over_time(0.99, max(llm_d_epp_s{$NAMESPACE_SELECTOR, $EPP_SELECTOR, stage="effective"})[$LOOKBACK:1m])',
    'avg by (pod) (label_replace(DCGM_FI_DEV_GPU_UTIL{$DCGM_SELECTOR}, "pod", "$1", "exported_pod", "(.+)"))',
    'histogram_quantile(0.9, sum by (le) (rate(vllm:e2e_bucket{$VLLM_SELECTOR}[5m]))) > 1e-9',
    'sum(rate(vllm:a{$VLLM_SELECTOR}[5m] offset 1d))',
    "sum({__name__='vllm:x', $VLLM_SELECTOR})",
    'sum({"vllm:x", $VLLM_SELECTOR, job="a"})',
])
def test_good_templates_lint_clean(q):
    assert codes(q) == []


@pytest.mark.parametrize("q,code", [
    ('sum(vllm:x{namespace="ns"})', "names_namespace"),
    ('count(DCGM_X{exported_namespace="ns"})', "names_namespace"),
    ('sum(llm_d_epp_x{$EPP_SELECTOR, namespace=~"a|b"})', "names_namespace"),
    ('sum(llm_d_epp_x{app_kubernetes_io_name="e"})', "names_epp"),
    ('sum(vllm:x{$NAMESPACE_SELECTOR})', "vllm_scoped_by_namespace_only"),
    ('sum(vllm:x)', "vllm_unscoped"),
    ('count(DCGM_X{$NAMESPACE_SELECTOR})', "dcgm_scoped_by_namespace_only"),
    ('count(DCGM_X{$VLLM_SELECTOR})', "dcgm_unscoped"),
    ('sum(llm_d_epp_x{$NAMESPACE_SELECTOR})', "epp_unscoped"),
    ('sum(up)', "unscoped_selector"),
    ('sum(up{job="x"})', "unscoped_selector"),
    ('x{$POOL_SELECTOR}', "unknown_variable"),
    ('sum(llm_d_epp_x{$EPP_SELECTOR, name="$EPP_ACTIVE"})', "display_variable_in_matcher"),
    ('sum(up{$NAMESPACE_SELECTOR, ns="$NAMESPACE"})', "display_variable_in_matcher"),
    ('count({__name__=~"vllm:.*", $NAMESPACE_SELECTOR})', "vllm_scoped_by_namespace_only"),
    # A one-name pattern with anchors or brackets keeps its family too.
    ('sum({__name__=~"^vllm:x$", $NAMESPACE_SELECTOR})', "vllm_scoped_by_namespace_only"),
    ('sum({__name__=~"(vllm:x)", $NAMESPACE_SELECTOR})', "vllm_scoped_by_namespace_only"),
    ('avg({__name__=~"^DCGM_X$", $NAMESPACE_SELECTOR})', "dcgm_scoped_by_namespace_only"),
    ('sum({__name__=~"^llm_d_epp_x$", $NAMESPACE_SELECTOR})', "epp_unscoped"),
    # The name in single quotes, in backticks, or as Prometheus 3's quoted
    # name keeps its family too.
    ("sum({__name__='vllm:x', $NAMESPACE_SELECTOR})", "vllm_scoped_by_namespace_only"),
    ("sum({__name__=~'vllm:x', $NAMESPACE_SELECTOR})", "vllm_scoped_by_namespace_only"),
    ('sum({__name__=~`vllm:x`, $NAMESPACE_SELECTOR})', "vllm_scoped_by_namespace_only"),
    ('sum({"vllm:x", $NAMESPACE_SELECTOR})', "vllm_scoped_by_namespace_only"),
    ('sum({$NAMESPACE_SELECTOR, "vllm:x"})', "vllm_scoped_by_namespace_only"),
    ("avg({__name__='DCGM_X', $NAMESPACE_SELECTOR})", "dcgm_scoped_by_namespace_only"),
    ("sum({'llm_d_epp_x', $NAMESPACE_SELECTOR})", "epp_unscoped"),
])
def test_bad_templates_are_refused(q, code):
    assert code in codes(q)


def test_allow_unscoped_epp_for_the_one_cross_epp_question():
    q = 'sum by (app_kubernetes_io_name) (rate(llm_d_epp_d_total{$NAMESPACE_SELECTOR}[30m]))'
    assert codes(q) == ["epp_unscoped"]
    assert codes(q, allow_unscoped_epp=True) == []
    assert codes("sum(llm_d_epp_d_total)", allow_unscoped_epp=True) == ["unscoped_selector"]


def test_linter_with_cluster_catches_names_anywhere():
    c = helpers.multi()
    assert "names_cluster_value" in codes('label_replace(up{$NAMESPACE_SELECTOR}, "a", "shared-serving", "", "")',
                                          cluster=c)
    assert "names_cluster_value" in codes('x{$EPP_SELECTOR} and on() y{job="alpha-epp-v1"}', cluster=c)
    assert codes("sum(vllm:x{$VLLM_SELECTOR})", cluster=c) == []


def test_selector_scanner_skips_grouping_labels_and_functions():
    sels = list(scope.iter_selectors(
        'sum by (pod, namespace) (rate(vllm:x{$VLLM_SELECTOR}[5m])) / on(pod) group_left(node) '
        'max without (instance) (up{$NAMESPACE_SELECTOR}) offset 5m'))
    assert [(s.name, s.matchers) for s in sels] == [("vllm:x", "{$VLLM_SELECTOR}"),
                                                     ("up", "{$NAMESPACE_SELECTOR}")]


# --- the tools' templates: lint clean, and they fill ----------------------------
#
# Since Phase 1 step 5 no tool holds a cluster name: the rule pack's rule
# files, the peer group's metrics.yaml and the headroom tool's queries are
# templates. Each template must lint clean against the test cluster and fill
# with no variable left over.

RULES_DIR = DETECTORS / "rule_pack" / "rules"
RULE_DEFAULT_LOOKBACK = "1d"


def _rules():
    out = {}
    for f in sorted(RULES_DIR.glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        for rule in doc if isinstance(doc, list) else doc.get("rules", []):
            out[rule["id"]] = rule
    return out


def _rule_templates(rule):
    """(part label, template) for every query text of one rule, labelled as
    the rule pack's dry run labels it."""
    qs = rule.get("queries")
    if isinstance(qs, dict):
        for name, text in qs.items():
            yield f"value[{name}]", text
    if isinstance(rule.get("query"), str):
        yield "value[value]", rule["query"]
    for name, text in (rule.get("corroborate") or {}).items():
        yield f"corroborate[{name}]", text
    for i, g in enumerate(rule.get("guards") or []):
        if isinstance(g, dict) and isinstance(g.get("query"), str):
            yield f"guard[{i}]", g["query"]
    if isinstance(rule.get("saturation_query"), str):
        yield "downgrade_saturation", rule["saturation_query"]


def _fill_rule(rule, template, values):
    return scope.substitute(template, {**values, "LOOKBACK": str(rule.get("lookback")
                                                                   or RULE_DEFAULT_LOOKBACK)})


def _values(c):
    """The pool's variables, with the prefix producers of the test fit."""
    from detectors.core import facts
    pid = c.pools[0].id
    fit = facts.fitting_from_dict(
        yaml.safe_load(facts.fitted_path(helpers.TESTDATA).read_text(encoding="utf-8")),
        helpers.shared().pools[0].id)
    return fit.scope_with_producers(scope.pool_scope(c, pid)).values


def test_rule_pack_templates_lint_clean_and_fill():
    c = helpers.shared()
    values = _values(c)
    names = [p.namespace for p in c.pools] + [e.name for e in c.epps]
    seen = 0
    for rule in _rules().values():
        for part, t in _rule_templates(rule):
            seen += 1
            assert not [n for n in names if n in t], (rule["id"], part, "names the cluster")
            assert scope.lint_query(t, cluster=c, allow_unscoped_epp=rule.get(
                "allow_unscoped_epp", False)) == [], (rule["id"], part)
            filled = _fill_rule(rule, t, values)
            assert not scope.variables_in(filled), (rule["id"], part)
    assert seen >= 100


def test_no_tool_constant_holds_a_cluster_name():
    """The old literal scopes (rule pack NAMESPACE / EPP_SCOPE, headroom
    EPP_SCOPE / NAMESPACE_SCOPE / DCGM_SCOPE, peer group metrics.yaml
    namespace / epp_scope) are gone: no tool source or config file names a
    namespace, EPP, InferencePool or server label of the real cluster. Every
    name comes from cluster.yaml through pool_scope."""
    c = helpers.shared()
    names = {p.namespace for p in c.pools} | {e.name for e in c.epps}
    names |= {p.server_label.value for p in c.pools if p.server_label}
    names |= {p.inference_pool for p in c.pools if p.inference_pool}
    checked, offences = set(), []
    for tool in ("rule_pack", "peer_group", "headroom"):
        for f in sorted((DETECTORS / tool).rglob("*")):
            rel = f.relative_to(DETECTORS / tool)
            if not f.is_file() or rel.parts[0] == "tests" \
                    or f.suffix not in (".py", ".yaml", ".yml", ".toml", ".sql") \
                    or "__pycache__" in rel.parts or f.name == "cost_model.yaml":
                continue   # cost_model.yaml moves to the pool's workspace in step 8
            checked.add(f"{tool}/{rel.as_posix()}")
            text = f.read_text(encoding="utf-8")
            offences += [f"{tool}/{rel}: {n}" for n in sorted(names) if n in text]
    assert len(checked) >= 20
    # Each tool's main code and question files were read: a moved file is
    # never silently left out.
    assert {"rule_pack/run_rules.py", "rule_pack/rules/00-sanity.yaml",
            "peer_group/peer_group.py", "peer_group/config/metrics.yaml",
            "headroom/headroom.py", "headroom/promql.py"} <= checked, sorted(checked)
    assert offences == []
    pg = yaml.safe_load((DETECTORS / "peer_group" / "config" / "metrics.yaml")
                        .read_text(encoding="utf-8"))
    assert "namespace" not in pg and "epp_scope" not in pg
    # ...and the values pool_scope gives the real pool are the ones the
    # tools sent before step 5.
    v = scope.pool_scope(c, c.pools[0].id).values
    assert v["NAMESPACE_SELECTOR"] == f'namespace="{c.pools[0].namespace}"'
    assert v["EPP_SELECTOR"] == f'app_kubernetes_io_name="{c.active_epps(c.pools[0].id)[0].name}"'
    assert v["DCGM_SELECTOR"] == f'exported_namespace="{c.pools[0].namespace}"'


def _peer_group_metrics():
    doc = yaml.safe_load((DETECTORS / "peer_group" / "config" / "metrics.yaml")
                         .read_text(encoding="utf-8"))
    return [m for m in doc["metrics"] if isinstance(m.get("promql_template"), str)]


def _peer_group_lookback():
    import tomllib
    toml = tomllib.loads((DETECTORS / "peer_group" / "config" / "peer_group.toml")
                         .read_text(encoding="utf-8"))
    seconds = int(toml.get("window", {}).get("window_seconds", 86400))
    return "24h" if seconds == 86400 else f"{seconds}s"


def test_peer_group_templates_lint_clean_and_fill():
    c = helpers.shared()
    s = scope.pool_scope(c, c.pools[0].id, lookback=_peer_group_lookback())
    metrics = _peer_group_metrics()
    assert len(metrics) >= 10
    for m in metrics:
        t = m["promql_template"]
        assert "{NS}" not in t and "{EPP}" not in t and "{WIN}" not in t, m["name"]
        assert scope.lint_query(t, cluster=c) == [], m["name"]
        assert not scope.variables_in(scope.substitute(t, s)), m["name"]
        assert scope.uses_epp_selector(t) == bool(m.get("requires_epp_scope")), m["name"]


@pytest.mark.parametrize("bad_id", ["a/b", "../../escaped", "_cluster", "..", ".", "a.b",
                                    "-x", "a b", "x" * 81, ""])
def test_a_pool_id_that_is_not_a_safe_folder_name_is_refused(bad_id):
    """Every tool and the runner use the pool ID as a folder name, so core
    refuses an unsafe one when cluster.yaml is loaded."""
    doc = {"cluster_id": "c", "pools": [{"id": bad_id, "namespace": "n"}]}
    with pytest.raises(scope.ClusterConfigError):
        scope.cluster_from_dict(doc)


@pytest.mark.parametrize("good_id", ["maple", "a-b_c", "A1", "x" * 80])
def test_safe_pool_ids_are_kept(good_id):
    doc = {"cluster_id": "c", "pools": [{"id": good_id, "namespace": "n"}]}
    assert scope.cluster_from_dict(doc).pool_ids() == [good_id]


# --- epp_mode (backlog item 3) -------------------------------------------------------------

def _mode_doc(mode=None):
    pool = {"id": "pool-a", "namespace": "ns-a"}
    if mode is not None:
        pool["epp_mode"] = mode
    return {"cluster_id": "c", "pools": [pool],
            "epps": [{"name": "pool-a-epp-1", "pool": "pool-a", "role": "active"}]}


def test_epp_mode_defaults_to_one_and_takes_the_three_values():
    c = scope.cluster_from_dict(_mode_doc())
    assert c.pool("pool-a").epp_mode == "one" and c.epp_mode("pool-a") == "one"
    assert "epp_mode" not in c.pool("pool-a").extra
    for mode in scope.EPP_MODES:
        assert scope.cluster_from_dict(_mode_doc(mode)).epp_mode("pool-a") == mode
    assert scope.EPP_MODES == ("one", "failover", "active-active")


@pytest.mark.parametrize("bad", ["both", "Active-Active", "active_active"])
def test_a_bad_epp_mode_gives_a_plain_error(bad):
    with pytest.raises(scope.ClusterConfigError, match=r"pools\[0\]\.epp_mode must be one of "
                                                       r"one, failover, active-active"):
        scope.cluster_from_dict(_mode_doc(bad))


def test_a_file_without_epp_mode_loads_as_before():
    c = helpers.multi()
    assert all(p.epp_mode == "one" for p in c.pools)
    assert [e.role for e in c.epps] == ["active", "spare", "active", "active", "retired"]


def test_primary_epp_is_carried_only_when_several_epps_are_in_use():
    c = scope.cluster_from_dict(_mode_doc())
    one = scope.pool_scope(c, "pool-a", traffic={"epps": ["pool-a-epp-1"],
                                                 "primary_epp": "pool-a-epp-1"})
    assert one.primary_epp is None and "primary_epp" not in one.as_dict()
    two = scope.pool_scope(c, "pool-a", traffic={"epps": ["pool-a-epp-1", "pool-a-epp-2"],
                                                 "primary_epp": "pool-a-epp-1"})
    assert two.primary_epp == "pool-a-epp-1"
    none = scope.pool_scope(c, "pool-a", traffic={"epps": ["pool-a-epp-1", "pool-a-epp-2"],
                                                  "primary_epp": None})
    assert none.primary_epp is None


def test_narrows_by_label_when_shared_or_labelled():
    doc = {"cluster_id": "x", "pools": [
        {"id": "alpha", "namespace": "a", "server_label": {"name": "app", "value": "alpha"}},
        {"id": "solo", "namespace": "s"},
        {"id": "p", "namespace": "n"}, {"id": "q", "namespace": "n"}]}
    c = scope.cluster_from_dict(doc)
    assert c.narrows_by_label("alpha") and not c.shares_namespace("alpha")
    assert not c.narrows_by_label("solo")
    assert c.narrows_by_label("p") and c.narrows_by_label("q")
