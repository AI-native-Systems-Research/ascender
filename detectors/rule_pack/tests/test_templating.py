"""Startup validation: lint L1-L4, the schema checks, and `explain` templating.

Lint is blocking by design. A rule pack that loads with a bad metric name is
worse than one that refuses to start, because the bad rule returns an empty
result forever and nobody notices.
"""

from __future__ import annotations

import pytest
from .conftest import CLUSTER_PATH, RULES_DIR, TEST_CLUSTER, TEST_SCOPE, make_rule, run_rules


def lint_one(**overrides) -> list[str]:
    rule = make_rule(**overrides)
    errors, _ = run_rules.lint_rules([rule])
    return errors


def lint_checks(**overrides) -> dict[str, str]:
    rule = make_rule(**overrides)
    _, checks = run_rules.lint_rules([rule])
    return checks


# --------------------------------------------------------------------------- #
# The shipped pack must lint clean
# --------------------------------------------------------------------------- #


def test_the_shipped_pack_lints_clean(rule_templates):
    """The rule files as written, with and without the cluster's names to
    look for."""
    for cluster in (None, TEST_CLUSTER):
        errors, checks = run_rules.lint_rules(rule_templates, cluster=cluster)
        assert errors == []
        assert checks == {"L1": "pass", "L2": "pass", "L3": "pass", "L4": "pass"}


def test_the_pack_has_thirty_nine_rules(rules):
    assert len(rules) == 39


def test_rule_ids_are_unique(rules):
    ids = [r.id for r in rules]
    assert len(ids) == len(set(ids))


def test_every_requires_target_exists_and_the_graph_is_acyclic(rules):
    ids = {r.id for r in rules}
    for rule in rules:
        for dep in rule.requires:
            assert dep in ids, f"{rule.id} requires missing {dep}"
    assert run_rules._lint_requires_cycles(rules) == []


def test_requires_graph_resolves_in_evaluation_order(rules):
    """Sanity runs first as a wave, so every dependency must be in `sanity`.
    Otherwise a rule could depend on a verdict that does not exist yet."""
    by_id = {r.id: r for r in rules}
    for rule in rules:
        for dep in rule.requires:
            assert by_id[dep].family == "sanity", (
                f"{rule.id} requires {dep}, which is in family {by_id[dep].family}; "
                "only the sanity wave is guaranteed to have run first"
            )


def test_file_order_is_report_order():
    """Rules are read from *.yaml sorted by filename, so the numeric prefixes
    fix the report order: sanity, cache, imbalance, waste."""
    loaded = run_rules.load_rules(RULES_DIR)
    families = [r.family for r in loaded]
    assert families == sorted(
        families, key=lambda f: ["sanity", "cache", "imbalance", "waste"].index(f)
    )


def test_duplicate_ids_are_caught():
    a = make_rule(id="same")
    b = make_rule(id="same")
    errors, _ = run_rules.lint_rules([a, b])
    assert any("duplicate rule id" in e for e in errors)


def test_a_requires_cycle_is_caught():
    a = make_rule(id="a", requires=["b"])
    b = make_rule(id="b", requires=["a"])
    errors, _ = run_rules.lint_rules([a, b])
    assert any("cycle" in e for e in errors)


# --------------------------------------------------------------------------- #
# L1 — EPP scoping
# --------------------------------------------------------------------------- #


def test_l1_unscoped_epp_query_is_a_lint_failure():
    errors = lint_one(query='sum(rate(llm_d_epp_request_total{$NAMESPACE_SELECTOR}[1d]))')
    assert len(errors) == 1
    assert errors[0].startswith("L1")
    assert "shadow" in errors[0]


def test_l1_passes_when_scoped():
    assert (
        lint_one(
            query=(
                "sum(rate(llm_d_epp_request_total{"
                '$NAMESPACE_SELECTOR, '
                '$EPP_SELECTOR}[1d]))'
            )
        )
        == []
    )


def test_l1_applies_to_guards_and_corroborate_too():
    """A guard or a corroborate query that blends shadow EPPs poisons the note
    just as thoroughly as a value query would."""
    errors = lint_one(
        query='vector(1)',
        guards=[
            {
                "kind": "presence",
                "query": 'absent_over_time(llm_d_epp_ready_endpoints{$NAMESPACE_SELECTOR}[1d])',
                "trips_when": "nonempty",
                "message": "m",
            }
        ],
        corroborate={
            "c": 'max(llm_d_epp_flow_control_pool_saturation{$NAMESPACE_SELECTOR})'
        },
        explain="v {value} c {c.c}",
    )
    assert len([e for e in errors if e.startswith("L1")]) == 2


def test_l1_is_waived_only_by_allow_unscoped_epp():
    errors = lint_one(
        query='sum(rate(llm_d_epp_request_total{$NAMESPACE_SELECTOR}[1d]))',
        allow_unscoped_epp=True,
    )
    assert errors == []


# --------------------------------------------------------------------------- #
# L2 — namespace scoping
# --------------------------------------------------------------------------- #


def test_l2_missing_namespace_is_a_lint_failure():
    errors = lint_one(query="sum(vllm:num_preemptions_total)")
    assert len(errors) == 1
    assert errors[0].startswith("L2")


def test_l2_requires_dcgm_to_carry_exported_namespace():
    """DCGM is no longer exempt. Its `namespace` label is the exporter's own,
    so it must be scoped by exported_namespace: $DCGM_SELECTOR, rendered from
    cluster.yaml. Unscoped it returns GPUs outside the pool too."""
    errors = lint_one(query="count(DCGM_FI_DEV_GPU_UTIL)")
    assert len(errors) == 1 and errors[0].startswith("L2")
    assert "exported_namespace" in errors[0]
    assert lint_one(query='count(DCGM_FI_DEV_GPU_UTIL{$DCGM_SELECTOR})') == []


def test_l2_rejects_dcgm_scoped_by_the_exporter_namespace_label():
    """The pool's namespace on DCGM matches nothing: that label holds the
    exporter's namespace. It is a lint error, not a silent empty result."""
    errors = lint_one(query='count(DCGM_FI_DEV_GPU_UTIL{$NAMESPACE_SELECTOR})')
    assert len(errors) == 1 and errors[0].startswith("L2")
    assert "$DCGM_SELECTOR" in errors[0]


def test_l2_exported_namespace_does_not_satisfy_a_non_dcgm_selector():
    errors = lint_one(
        query='sum(vllm:num_preemptions_total{$DCGM_SELECTOR})'
    )
    assert len(errors) == 1 and errors[0].startswith("L2")


@pytest.mark.parametrize(
    "name",
    [
        "vllm:request_success_total",
        "vllm:nixl_num_kv_notifications_after_expiry_total",
    ],
)
def test_forbidden_metric_names_are_a_lint_failure(name):
    errors = lint_one(query=f'sum(rate({name}{{$VLLM_SELECTOR}}[1d]))')
    assert any(e.startswith("L4") and "forbidden" in e for e in errors), errors


def test_request_success_is_no_longer_a_total_required_name():
    """It is forbidden outright, so the lint must not suggest adding _total."""
    assert "vllm:request_success" not in run_rules.TOTAL_REQUIRED_BARE_NAMES
    assert "vllm:nixl_num_failed_transfers" in run_rules.TOTAL_REQUIRED_BARE_NAMES
    assert "vllm:nixl_num_notifications_after_expiry" in run_rules.TOTAL_REQUIRED_BARE_NAMES


def test_l2_does_not_fire_on_vector_one():
    """vector(1) has no selector, so there is nothing to scope."""
    assert lint_one(query="vector(1)") == []


def test_l2_accepts_the_bare_name_regex_selector():
    """prefix-cohort-consistency selects by __name__ regex, carrying the
    namespace inside the same brace block."""
    errors = lint_one(
        query=(
            'sum by(__name__) (rate({__name__=~"llm_d_epp_prefix_(prompt_tokens)_count",'
            '$NAMESPACE_SELECTOR, '
            '$EPP_SELECTOR}[1d]))'
        )
    )
    assert errors == []


def test_l2_does_not_mistake_a_duration_for_a_metric():
    """`[1d]` must not be read as a metric named `d`, and `[$LOOKBACK]` must
    not be read as a metric named LOOKBACK."""
    assert lint_one(query='absent_over_time(DCGM_FI_DEV_GPU_UTIL{$DCGM_SELECTOR}[1d])') == []
    assert (
        lint_one(
            query='sum(increase(vllm:corrupted_requests_total{$VLLM_SELECTOR}[$LOOKBACK]))'
        )
        == []
    )


# --------------------------------------------------------------------------- #
# Step 5: names come from cluster.yaml; a rule writes variables
# --------------------------------------------------------------------------- #


def test_a_rule_that_names_the_namespace_is_refused():
    """Without this, a later draft rule could reach another namespace."""
    errors = lint_one(query='sum(vllm:num_preemptions_total{namespace="other-ns"})')
    assert any(e.startswith("L2") and "namespace is named directly" in e for e in errors), errors
    errors = lint_one(
        query='count(DCGM_FI_DEV_GPU_UTIL{exported_namespace="other-ns"})'
    )
    assert any(e.startswith("L2") and "namespace is named directly" in e for e in errors), errors


def test_a_rule_that_names_an_epp_is_refused():
    """Without this, a later draft rule could dodge the traffic stop."""
    errors = lint_one(
        query='sum(rate(llm_d_epp_request_total{$NAMESPACE_SELECTOR, app_kubernetes_io_name="x"}[1d]))'
    )
    assert any(e.startswith("L1") and "EPP is named directly" in e for e in errors), errors


def test_a_vllm_question_scoped_only_by_the_namespace_is_refused():
    """Two pools may share a namespace. A vLLM question needs $VLLM_SELECTOR."""
    errors = lint_one(query="sum(vllm:num_preemptions_total{$NAMESPACE_SELECTOR})")
    assert len(errors) == 1 and errors[0].startswith("L2")
    assert "$VLLM_SELECTOR" in errors[0]
    assert lint_one(query="sum(vllm:num_preemptions_total{$VLLM_SELECTOR})") == []


def test_a_gpu_question_scoped_only_by_the_namespace_is_refused():
    errors = lint_one(query="avg(DCGM_FI_DEV_GPU_UTIL{$NAMESPACE_SELECTOR})")
    assert len(errors) == 1 and errors[0].startswith("L2")
    assert "$DCGM_SELECTOR" in errors[0]


def test_an_unknown_variable_is_an_error():
    errors = lint_one(query="sum(vllm:num_preemptions_total{$VLLM_SELECTOR, $POOL})")
    assert any("unknown variable $POOL" in e for e in errors), errors
    errors = lint_one(title="Preemptions in $POOL_NAME")
    assert any("unknown variable $POOL_NAME" in e for e in errors), errors


def test_an_unknown_variable_anywhere_in_a_rule_file_is_an_error(tmp_path):
    """Comments too: a file is filled in as a whole before it is read."""
    (tmp_path / "x.yaml").write_text(
        "# reads $SOMETHING\n- id: x\n  title: t\n  family: sanity\n  unit: count\n"
        "  confidence: high\n  explain: 'v {value}'\n  query: 'vector(1)'\n",
        encoding="utf-8",
    )
    with pytest.raises(run_rules.LintError, match=r"unknown variable.*\$SOMETHING"):
        run_rules.load_rules(tmp_path)


def test_with_the_cluster_no_rule_may_write_one_of_its_names():
    """In a question, or in its words. Words use $NAMESPACE or $EPP_ACTIVE."""
    ns = TEST_SCOPE.namespace
    epp = TEST_SCOPE.values["EPP_ACTIVE"]
    rule = make_rule(query=f'sum(rate(x{{$NAMESPACE_SELECTOR, job="{ns}"}}[1d]))')
    errors, _ = run_rules.lint_rules([rule], cluster=TEST_CLUSTER)
    assert any("names" in e and ns in e for e in errors), errors
    rule = make_rule(title=f"Router {epp} carries traffic")
    errors, _ = run_rules.lint_rules([rule], cluster=TEST_CLUSTER)
    assert any(e.startswith("L2") and "(title)" in e for e in errors), errors
    assert run_rules.lint_rules([make_rule(title="Router $EPP_ACTIVE")], cluster=TEST_CLUSTER)[0] == []


def test_a_run_fills_in_the_names_from_cluster_yaml(rules, rule_templates):
    """The templates carry variables only; the run's rules carry the names,
    rendered by detectors/core from cluster.yaml."""
    ns = TEST_SCOPE.namespace
    blob_t = " ".join(q for r in rule_templates for q in r.all_queries_including_guards_and_corroborate())
    blob_r = " ".join(q for r in rules for q in r.all_queries_including_guards_and_corroborate())
    assert ns not in blob_t and "$VLLM_SELECTOR" in blob_t
    assert ns in blob_r
    for name in run_rules.CLUSTER_VARIABLES:
        assert f"${name}" not in blob_r, name
    assert "$LOOKBACK" in blob_r  # filled in per rule, at run time


def test_the_two_fixed_values_come_from_cluster_yaml():
    """A12: the status question and the GPU filter are fixed in the script,
    never in a rule file, and their scope comes from cluster.yaml."""
    ns = TEST_SCOPE.namespace
    assert run_rules.status_freshness_query(TEST_SCOPE) == f'max(timestamp(up{{namespace="{ns}"}}))'
    assert ns not in run_rules.STATUS_FRESHNESS_TEMPLATE
    assert TEST_SCOPE.values["DCGM_SELECTOR"] == f'exported_namespace="{ns}"'


def test_no_cluster_name_is_left_in_the_rule_files():
    """Step 5 left one thing no variable could say: the old router rule's
    per-EPP baselines for the spare EPPs. They now come from
    cluster.yaml's roles (_other_declared_epps), so no rule file holds any
    of the cluster's names (the second review's finding on this)."""
    named = run_rules.cluster_values(TEST_CLUSTER)
    left = []
    for path in sorted(RULES_DIR.glob("*.yaml")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(v in line for v in named):
                left.append((path.name, number, line.strip()))
    assert left == []


def test_lint_with_the_cluster_through_the_cli(capsys):
    assert run_rules.main(["lint", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH)]) == 0
    assert "lint ok: 39 rules" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# L3 — banned metric names
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "promql,needle",
    [
        ('sum(llm_d_router_epp_requests{$NAMESPACE_SELECTOR})', "llm_d_router_epp_"),
        ('sum(llm_d_coordinator_x{$NAMESPACE_SELECTOR})', "llm_d_coordinator_"),
        ('sum(llm_d_disagg_sidecar_y{$NAMESPACE_SELECTOR})', "llm_d_disagg_sidecar_"),
        ('max(vllm:gpu_cache_usage_perc{$VLLM_SELECTOR})', "vllm:gpu_cache_usage_perc"),
    ],
)
def test_l3_banned_names_are_lint_failures(promql, needle):
    errors = lint_one(query=promql)
    l3 = [e for e in errors if e.startswith("L3")]
    assert len(l3) == 1
    assert needle in l3[0]


def test_l3_names_the_replacement_for_the_renamed_metric():
    errors = lint_one(query='max(vllm:gpu_cache_usage_perc{$VLLM_SELECTOR})')
    assert "vllm:kv_cache_usage_perc" in errors[0]


def test_no_shipped_rule_mentions_a_banned_name(rules):
    for rule in rules:
        blob = " ".join(rule.all_queries_including_guards_and_corroborate())
        for banned in run_rules.BANNED_PREFIXES:
            assert banned not in blob, f"{rule.id} references banned {banned}"


# --------------------------------------------------------------------------- #
# L4 — the _total suffix, in BOTH directions
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bare", run_rules.TOTAL_REQUIRED_BARE_NAMES)
def test_l4_bare_counter_name_is_a_lint_failure(bare):
    errors = lint_one(query=f'sum(rate({bare}{{$VLLM_SELECTOR}}[1d]))')
    l4 = [e for e in errors if e.startswith("L4")]
    assert len(l4) == 1
    assert bare in l4[0]


@pytest.mark.parametrize("bare", run_rules.TOTAL_REQUIRED_BARE_NAMES)
def test_l4_the_total_form_passes(bare):
    errors = lint_one(query=f'sum(rate({bare}_total{{$VLLM_SELECTOR}}[1d]))')
    assert [e for e in errors if e.startswith("L4")] == []


def test_l4_gauge_with_total_suffix_is_also_a_lint_failure():
    """The mirror-image mistake. vllm:num_requests_waiting_by_reason is a
    GAUGE: appending _total to it is just as wrong as omitting _total from a
    counter, and just as silent."""
    errors = lint_one(
        query='sum(vllm:num_requests_waiting_by_reason_total{$VLLM_SELECTOR})'
    )
    l4 = [e for e in errors if e.startswith("L4")]
    assert len(l4) == 1
    assert "GAUGE" in l4[0]


def test_l4_the_gauge_without_total_passes():
    errors = lint_one(query='sum(vllm:num_requests_waiting_by_reason{$VLLM_SELECTOR})')
    assert [e for e in errors if e.startswith("L4")] == []


def test_l4_checks_both_directions_not_just_one():
    """Both rules must be live at once, or half the class of error slips by."""
    missing_total = lint_one(
        query='sum(rate(vllm:prefix_cache_hits{$VLLM_SELECTOR}[1d]))'
    )
    extra_total = lint_one(
        query='sum(vllm:num_requests_waiting_by_reason_total{$VLLM_SELECTOR})'
    )
    assert [e for e in missing_total if e.startswith("L4")]
    assert [e for e in extra_total if e.startswith("L4")]


def test_l4_explains_why_the_doc_spelling_is_wrong():
    errors = lint_one(query='sum(rate(vllm:prefix_cache_hits{$VLLM_SELECTOR}[1d]))')
    detail = errors[0]
    assert "absent_over_time will not catch" in detail, (
        "the message must say why this is silent, not just that it is wrong"
    )


def test_shipped_rules_use_the_total_suffix_where_required(rules):
    """The positive form of L4, asserted over the real pack."""
    for rule in rules:
        blob = " ".join(rule.all_queries_including_guards_and_corroborate())
        for bare in run_rules.TOTAL_REQUIRED_BARE_NAMES:
            import re

            assert not re.search(re.escape(bare) + r"(?![A-Za-z0-9_:])", blob), (
                f"{rule.id} uses the bare counter name {bare}"
            )


def test_shipped_rules_never_add_total_to_the_gauge(rules):
    for rule in rules:
        blob = " ".join(rule.all_queries_including_guards_and_corroborate())
        assert "vllm:num_requests_waiting_by_reason_total" not in blob


def test_the_do_not_fix_comments_survive_in_the_rule_files():
    """The suffix comments are load-bearing documentation: without them the
    next reader "fixes" the spelling back to the upstream doc and the rule
    silently measures nothing."""
    import pathlib

    blob = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(RULES_DIR.glob("*.yaml"))
    ).lower()
    assert blob.count("do not \"fix\"") + blob.count("do not 'fix'") >= 4
    assert "_total suffix is required" in blob


# --------------------------------------------------------------------------- #
# Schema checks
# --------------------------------------------------------------------------- #


def test_queries_without_compute_is_an_error():
    errors = lint_one(query=None, queries={"a": 'vector(1)', "b": 'vector(2)'})
    assert any("`compute` is not" in e for e in errors)


def test_both_query_and_queries_is_an_error():
    errors = lint_one(query='vector(1)', queries={"value": 'vector(1)'}, compute="passthrough")
    assert any("exactly one" in e for e in errors)


def test_neither_query_nor_queries_is_an_error():
    errors = lint_one(query=None)
    assert any("is required" in e for e in errors)


def test_compute_with_missing_query_keys_is_an_error():
    errors = lint_one(query=None, queries={"numerator": 'vector(1)'}, compute="ratio")
    assert any("needs queries keys ['denominator']" in e for e in errors)


def test_unknown_compute_is_an_error():
    errors = lint_one(query=None, queries={"a": 'vector(1)'}, compute="median")
    assert any("unknown compute" in e for e in errors)


def test_unknown_field_is_an_error():
    with pytest.raises(run_rules.LintError) as info:
        make_rule(wishful_thinking=True)
    assert "unknown field" in str(info.value)


@pytest.mark.parametrize(
    "field,value",
    [("family", "vibes"), ("unit", "furlongs"), ("confidence", "pretty-sure")],
)
def test_enum_fields_are_validated(field, value):
    with pytest.raises(run_rules.LintError):
        make_rule(**{field: value})


@pytest.mark.parametrize("field", ["title", "family", "unit", "confidence", "explain"])
def test_required_fields_are_required(field):
    raw = {
        "id": "x",
        "title": "t",
        "family": "sanity",
        "unit": "count",
        "confidence": "high",
        "explain": "v {value}",
        "query": "vector(1)",
    }
    del raw[field]
    with pytest.raises(run_rules.LintError) as info:
        run_rules.build_rule(raw, "t.yaml")
    assert field in str(info.value)


def test_threshold_sanity_warn_above_must_not_exceed_crit_above():
    errors = lint_one(warn_above=100, crit_above=20)
    assert any("must be <=" in e for e in errors)


def test_threshold_sanity_warn_below_must_not_be_under_crit_below():
    errors = lint_one(warn_below=0.1, crit_below=0.9)
    assert any("must be >=" in e for e in errors)


@pytest.mark.parametrize("confidence", ["low", "medium"])
def test_low_confidence_without_a_note_is_an_error(confidence):
    errors = lint_one(confidence=confidence)
    assert any("requires a `confidence_note`" in e for e in errors)


@pytest.mark.parametrize("confidence", ["low", "medium"])
def test_low_confidence_with_a_note_passes(confidence):
    assert lint_one(confidence=confidence, confidence_note="because reasons") == []


def test_every_low_or_medium_rule_in_the_pack_has_a_note(rules):
    for rule in rules:
        if rule.confidence in {"low", "medium"}:
            assert rule.confidence_note, f"{rule.id} is {rule.confidence} with no note"


def test_every_rule_has_an_explain(rules):
    for rule in rules:
        assert rule.explain.strip(), f"{rule.id} has no explain"


def test_guard_below_without_a_threshold_is_an_error():
    with pytest.raises(run_rules.LintError) as info:
        make_rule(
            guards=[{"kind": "below", "query": 'count(x{$NAMESPACE_SELECTOR})'}]
        )
    assert "requires `threshold`" in str(info.value)


def test_unknown_guard_kind_is_an_error():
    with pytest.raises(run_rules.LintError):
        make_rule(guards=[{"kind": "vibes", "query": "vector(1)", "trips_when": "zero"}])


def test_unknown_trips_when_is_an_error():
    with pytest.raises(run_rules.LintError):
        make_rule(guards=[{"kind": "presence", "query": "vector(1)", "trips_when": "sideways"}])


# --------------------------------------------------------------------------- #
# Templating
# --------------------------------------------------------------------------- #


def test_unknown_template_variable_is_a_lint_failure():
    errors = lint_one(explain="the value is {vlaue}")
    assert any("unknown template variable" in e for e in errors)
    assert any("{vlaue}" in e for e in errors)


def test_q_prefix_must_name_a_real_query_key():
    errors = lint_one(
        query=None,
        queries={"numerator": 'vector(1)', "denominator": 'vector(2)'},
        compute="ratio",
        explain="{q.numerator} over {q.denomenator}",
    )
    assert any("names no key in `queries`" in e for e in errors)


def test_c_prefix_must_name_a_real_corroborate_key():
    errors = lint_one(corroborate={"real": 'vector(1)'}, explain="{c.imaginary}")
    assert any("names no key in `corroborate`" in e for e in errors)


def test_explain_absent_is_templated_too():
    errors = lint_one(explain="ok {value}", explain_absent="absent {nonsense}")
    assert any("explain_absent" in e for e in errors)


@pytest.mark.parametrize("var", sorted(run_rules.TEMPLATE_VARS))
def test_every_documented_template_var_is_accepted(var):
    assert lint_one(explain=f"value: {{{var}}}") == []


def test_render_treats_dotted_names_as_flat_keys():
    out = run_rules.render_template(
        "{q.numerator} / {q.denominator} = {value}",
        {"q.numerator": "2", "q.denominator": "8", "value": "0.250"},
    )
    assert out == "2 / 8 = 0.250"


def test_render_collapses_whitespace_from_yaml_block_scalars():
    out = run_rules.render_template("a\n  b\n\n   c", {})
    assert out == "a b c"


def test_render_raises_on_a_missing_key_rather_than_printing_a_brace():
    with pytest.raises(run_rules.RuleError) as info:
        run_rules.render_template("{nope}", {})
    assert info.value.reason == "template_error"


def test_shipped_explains_all_render(rules):
    """Every template in the pack must render with a full context, so a rule
    cannot fail at report time on a typo that lint missed."""
    for rule in rules:
        context = {
            "value": "1",
            "value_raw": "1.0",
            "baseline": "1",
            "baseline_date": "2026-11-12",
            "drift_pct": "0.0",
            "verdict": "ok",
            "classification": "n/a",
            "label": "x",
            "lookback": "1d",
            "warn_above": "-",
            "crit_above": "-",
            "warn_below": "-",
            "crit_below": "-",
        }
        context.update({f"q.{k}": "1" for k in rule.value_queries()})
        context.update({f"c.{k}": "1" for k in rule.corroborate})
        run_rules.render_template(rule.explain, context)
        if rule.explain_absent:
            run_rules.render_template(rule.explain_absent, context)


def test_absent_rules_render_without_inventing_a_number(rules):
    """An explain_absent template must not be fed a numeric value."""
    for rule in rules:
        if not rule.explain_absent:
            continue
        rendered = run_rules.render_template(
            rule.explain_absent, run_rules._absent_context(rule, "1d")
        )
        assert rendered.strip()


# --------------------------------------------------------------------------- #
# Lint is blocking
# --------------------------------------------------------------------------- #


def test_lint_reports_every_error_not_just_the_first():
    a = make_rule(id="a", query="sum(vllm:num_preemptions_total)")
    b = make_rule(id="b", query='sum(llm_d_coordinator_x{$NAMESPACE_SELECTOR})')
    errors, _ = run_rules.lint_rules([a, b])
    assert len(errors) >= 2
    assert any(e.startswith("L2") for e in errors)
    assert any(e.startswith("L3") for e in errors)


def test_lint_exit_code_is_eight(tmp_path):
    (tmp_path / "bad.yaml").write_text(
        "- id: bad\n"
        "  title: t\n"
        "  family: sanity\n"
        "  unit: count\n"
        "  confidence: high\n"
        "  explain: 'v {value}'\n"
        "  query: 'sum(vllm:num_preemptions_total)'\n",
        encoding="utf-8",
    )
    code = run_rules.main(["lint", "--rules-dir", str(tmp_path)])
    assert code == run_rules.EXIT_LINT == 8


def test_lint_exit_code_is_zero_on_the_shipped_pack():
    assert run_rules.main(["lint", "--rules-dir", str(RULES_DIR)]) == 0


def test_a_malformed_yaml_file_fails_lint_rather_than_loading_partially(tmp_path):
    (tmp_path / "broken.yaml").write_text("- id: [unclosed\n", encoding="utf-8")
    with pytest.raises(run_rules.LintError):
        run_rules.load_rules(tmp_path)


def test_a_rule_file_that_is_not_a_list_fails_lint(tmp_path):
    (tmp_path / "mapping.yaml").write_text("id: solo\n", encoding="utf-8")
    with pytest.raises(run_rules.LintError) as info:
        run_rules.load_rules(tmp_path)
    assert "YAML list" in str(info.value)
