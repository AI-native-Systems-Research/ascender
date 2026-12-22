"""Phase 1 step 5: cluster names come from cluster.yaml, never from the tool.

The real names are read from core's test copy of cluster.yaml
(detectors/core/testdata/cluster-test.yaml); none is written here.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from .conftest import (BASE_TS, CLUSTER, CLUSTER_ARGS, PACKAGE_ROOT, TEST_CLUSTER, code_files,
                      SCOPE, FakeProm, base_responses)
from detectors.peer_group import peer_group as pg
from detectors.core import scope as core_scope

# A made-up cluster with one pool, to prove the names really come from it.
MADE_UP = {
    "cluster_id": "acme",
    "pools": [{"id": "alpha", "namespace": "alpha-serving", "role_label": "acme_role"}],
    "epps": [{"name": "alpha-epp-v7", "pool": "alpha", "role": "active"},
             {"name": "alpha-epp-v6", "pool": "alpha", "role": "spare"}],
}


def _scope(doc):
    cluster = core_scope.cluster_from_dict(doc)
    return cluster, core_scope.pool_scope(cluster, cluster.pool_ids()[0])


def _real_names() -> list[str]:
    names = set(CLUSTER.namespaces()) | {e.name for e in CLUSTER.epps}
    names |= {p.server_label.value for p in CLUSTER.pools if p.server_label}
    return sorted(n for n in names if n)


def _shipped_files() -> list[Path]:
    """Every file the tool ships: its code, config/ (schema.sql too),
    schemas/ and the top-level docs. Tests are left out: they
    hold names on purpose, read from core's test copy of cluster.yaml."""
    out = list(code_files())
    for folder in ("config", "schemas"):
        out += [p for p in (PACKAGE_ROOT / folder).rglob("*")
                if p.is_file() and "__pycache__" not in p.parts]
    out += sorted(PACKAGE_ROOT.glob("*.md")) + sorted(PACKAGE_ROOT.glob("*.txt"))
    # The tool's skill sits in the checkout's skills folder (its name needs
    # a hyphen, which a package folder cannot hold).
    out.append(PACKAGE_ROOT.parents[1] / "skills" / "llm-d-peer-group" / "SKILL.md")
    return sorted(out)


def test_no_cluster_name_in_source_or_config():
    files = _shipped_files()
    names_seen = {p.name for p in files}
    assert {"peer_group.py", "metrics.yaml", "peer_group.toml", "schema.sql",
            "SKILL.md", "README.md"} <= names_seen, names_seen
    assert len(files) >= 10
    names = _real_names()
    assert names, "the test cluster file names nothing"
    for path in files:
        text = path.read_text(encoding="utf-8")
        for name in names:
            assert name not in text, f"{path.name} names {name!r}"


def test_every_template_passes_the_linter(metrics_doc):
    """No namespace or EPP named directly; vLLM and GPU questions scoped
    by their own variables (core's linter, run by validate)."""
    pg.lint_templates(metrics_doc, CLUSTER)
    templates = pg._templates(metrics_doc)
    assert len(templates) >= 30


def test_every_vllm_question_uses_the_vllm_selector(metrics_doc):
    count = 0
    for where, template in pg._templates(metrics_doc):
        for sel in core_scope.iter_selectors(template):
            if sel.name and sel.name.startswith("vllm:"):
                count += 1
                assert "$VLLM_SELECTOR" in sel.matchers, (where, template)
                assert "$NAMESPACE_SELECTOR" not in sel.matchers, (where, template)
    assert count >= 20


def test_rendered_queries_hold_the_pool_names(metrics_doc):
    q = pg.render_promql(metrics_doc["discovery_queries"]["pods"], scope=SCOPE,
                         window_seconds=86400, short_window="30m")
    assert f'exported_namespace="{SCOPE.namespace}"' in q
    active = CLUSTER.active_epps(SCOPE.pool_id)[0].name
    assert pg.epp_selector(SCOPE) == f'app_kubernetes_io_name="{active}"'


def test_a_made_up_cluster_gives_its_own_names(metrics_doc):
    cluster, scope = _scope(MADE_UP)
    pg.validate_metrics_doc(metrics_doc, scope=scope, cluster=cluster)
    rendered = [pg.render_promql(t, scope=scope, window_seconds=86400, short_window="30m")
                for _, t in pg._templates(metrics_doc)]
    text = "\n".join(rendered)
    assert 'namespace="alpha-serving"' in text
    assert 'app_kubernetes_io_name="alpha-epp-v7"' in text
    assert "count by (pod, acme_role)" in text
    for name in _real_names():
        assert name not in text


def test_made_up_cluster_end_to_end(config, metrics_doc, state):
    """Names, the live EPP and the role label all follow cluster.yaml."""
    cluster, scope = _scope(MADE_UP)
    real = base_responses(metrics_doc)
    old_ns, new_ns = SCOPE.namespace, "alpha-serving"
    old_epp = CLUSTER.active_epps(SCOPE.pool_id)[0].name
    responses = {q.replace(old_ns, new_ns).replace(old_epp, "alpha-epp-v7"): r
                 for q, r in real.items()}
    from .conftest import traffic_responses
    responses.update(traffic_responses({"alpha-epp-v7": 9000.0, "alpha-epp-v6": 0.0},
                                       namespace=new_ns))
    prom = FakeProm(responses)
    a = pg.Analyzer(prom=prom, config=config, metrics_doc=metrics_doc,
                    state_path=state, scope=scope, at=BASE_TS, cluster=cluster)
    doc, _ = a.run()
    assert doc["cluster"]["namespace"] == new_ns
    assert doc["trust"]["epp_scope_applied"] == 'app_kubernetes_io_name="alpha-epp-v7"'
    assert doc["header"]["traffic"]["status"] == "ok"
    assert doc["header"]["traffic"]["epps"] == ["alpha-epp-v7"]
    assert doc["trust"]["shadow_epps_seen"] == ["alpha-epp-v6"]
    assert all(old_ns not in c and old_epp not in c for c in prom.calls)


def test_unknown_variable_is_an_error():
    with pytest.raises(pg.ConfigError, match=r"unknown variable \$NOPE"):
        pg.render_promql("up{$NOPE}", scope=SCOPE, window_seconds=86400,
                         short_window="30m")


def test_old_placeholders_are_an_error():
    for old in ("{NS}", "{EPP}", "{WIN}"):
        with pytest.raises(pg.ConfigError, match="unknown placeholder"):
            pg.render_promql(f"up{{{old}}}", scope=SCOPE, window_seconds=86400,
                             short_window="30m")


def test_validate_refuses_an_unknown_variable(metrics_doc):
    import copy
    doc = copy.deepcopy(metrics_doc)
    doc["classifier_queries"]["bad"] = "max(llm_d_epp_x{$NAMESPACE_SELECTOR, $EPP_SELECTOR, $POOL})"
    with pytest.raises(pg.ConfigError):
        pg.validate_metrics_doc(doc, scope=SCOPE)


@pytest.mark.parametrize("template,code", [
    ('max(vllm:num_requests_running{namespace="x"})', "namespace"),
    ('max(llm_d_epp_x{$NAMESPACE_SELECTOR, app_kubernetes_io_name="e"})', "EPP"),
    ("max(vllm:num_requests_running{$NAMESPACE_SELECTOR})", "VLLM_SELECTOR"),
    ("max(DCGM_FI_DEV_GPU_UTIL{$NAMESPACE_SELECTOR})", "DCGM_SELECTOR"),
])
def test_validate_refuses_names_and_weak_scopes(metrics_doc, template, code):
    import copy
    doc = copy.deepcopy(metrics_doc)
    doc["classifier_queries"]["bad"] = template
    with pytest.raises(pg.ConfigError, match=code):
        pg.validate_metrics_doc(doc, scope=SCOPE, cluster=CLUSTER)


def test_validate_refuses_a_real_name_in_a_template(metrics_doc):
    import copy
    doc = copy.deepcopy(metrics_doc)
    ns = SCOPE.namespace
    doc["classifier_queries"]["bad"] = f'max(up{{$NAMESPACE_SELECTOR}}) or vector(0) # {ns}'
    with pytest.raises(pg.ConfigError, match="directly"):
        pg.validate_metrics_doc(doc, scope=SCOPE, cluster=CLUSTER)


@pytest.mark.parametrize("cmd", ["run", "status", "validate"])
def test_cluster_flag_is_required(cmd, tmp_path, capsys):
    argv = [cmd]
    if cmd != "validate":
        argv += ["--state", str(tmp_path / "s.db")]
    if cmd == "status":
        argv += ["--no-prom-check"]
    assert pg.main(argv, prom_factory=lambda: FakeProm()) == pg.EXIT_CONFIG
    assert "--cluster" in capsys.readouterr().err


def test_pool_is_required_when_several_are_declared(tmp_path, capsys):
    two = tmp_path / "cluster.yaml"
    two.write_text(
        "cluster_id: acme\npools:\n"
        "  - {id: a, namespace: a-serving}\n  - {id: b, namespace: b-serving}\n"
        "epps:\n  - {name: b-epp-v1, pool: b, role: active}\n",
        encoding="utf-8")
    assert pg.main(["validate", "--cluster", str(two)]) == pg.EXIT_CONFIG
    assert "--pool is needed" in capsys.readouterr().err
    assert pg.main(["validate", "--cluster", str(two), "--pool", "c"]) == pg.EXIT_CONFIG
    assert pg.main(["validate", "--cluster", str(two), "--pool", "b"]) == pg.EXIT_OK
    capsys.readouterr()
    # A pool with no EPP in cluster.yaml is valid config since step 7: the
    # traffic check finds its EPPs at run time, or stops its EPP rules.
    assert pg.main(["validate", "--cluster", str(two), "--pool", "a"]) == pg.EXIT_OK


def test_missing_cluster_file_is_a_config_error(tmp_path):
    assert pg.main(["validate", "--cluster", str(tmp_path / "nope.yaml")]) == pg.EXIT_CONFIG


def test_dry_run_prints_the_pool_queries(capsys, tmp_path):
    assert pg.main(["run", "--dry-run", "--at", str(BASE_TS), *CLUSTER_ARGS,
                    "--state", str(tmp_path / "s")]) == pg.EXIT_OK
    out = capsys.readouterr().out
    assert f'namespace="{SCOPE.namespace}"' in out
    assert "$" not in re.sub(r'"\$1"', "", out)


def test_status_probe_is_the_pool_namespace():
    assert pg.status_probe_query(SCOPE) == f'up{{namespace="{SCOPE.namespace}"}}'


def test_the_test_cluster_is_core_testdata():
    assert TEST_CLUSTER.is_file()
    assert TEST_CLUSTER.parent.name == "testdata"
    assert Path(TEST_CLUSTER).resolve().parents[1].name == "core"


def test_a_dry_run_whose_every_phase_raises_fails_and_lists_the_errors(
        capsys, tmp_path, monkeypatch):
    """Issue 415: a broken dry run is not an empty list. It exits non-zero,
    prints no question, and names each error on stderr."""
    def boom(self, *args, **kwargs):
        raise RuntimeError("made up")
    for name in ("resolve_servers", "discover_census", "scrape_coverage", "check_traffic",
                 "liveness", "classifier_inputs", "score_metric"):
        monkeypatch.setattr(pg.Analyzer, name, boom)
    code = pg.main(["run", "--dry-run", "--at", str(BASE_TS), *CLUSTER_ARGS,
                    "--state", str(tmp_path / "s")])
    out = capsys.readouterr()
    assert code != pg.EXIT_OK
    assert "[  1]" not in out.out
    assert "dry run failed: every phase raised" in out.err
    assert "discover_census: RuntimeError: made up" in out.err


def test_a_dry_run_that_asks_nothing_after_an_error_fails(capsys, tmp_path, monkeypatch):
    def boom(self, *args, **kwargs):
        raise RuntimeError("made up")
    for name in ("discover_census", "scrape_coverage", "check_traffic", "liveness",
                 "classifier_inputs", "score_metric"):
        monkeypatch.setattr(pg.Analyzer, name, boom)
    monkeypatch.setattr(pg.Analyzer, "resolve_servers", lambda self: None)
    code = pg.main(["run", "--dry-run", "--at", str(BASE_TS), *CLUSTER_ARGS,
                    "--state", str(tmp_path / "s")])
    assert code != pg.EXIT_OK
    assert "dry run failed: nothing was asked" in capsys.readouterr().err
