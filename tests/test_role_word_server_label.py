"""A server label that holds a role word (decode, prefill) is not a cluster
name where a rule writes that word as the value of $ROLE_LABEL (issue #413).

All offline: made-up cluster files and the shipped rule library.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ascender import cluster_discover as cd
from ascender.recorder import lists
from detectors.rule_pack import run_rules
from detectors.rule_pack.tests.conftest import CONFIG_PATH, RULES_DIR, write_cluster


def _two_pools(value: str, other: str = "pool-b") -> str:
    return f"""\
cluster_id: made-up
pools:
  - id: pool-a-{value}
    namespace: ns-one
    inference_pool: pool-a-{value}
    server_label: {{name: role_label_x, value: {value}}}
  - id: {other}
    namespace: ns-two
    inference_pool: {other}
epps:
  - {{name: epp-a, pool: pool-a-{value}, role: active}}
  - {{name: epp-b, pool: {other}, role: active}}
"""


def _lint(cluster_path: Path) -> list[str]:
    from detectors.core import scope
    errors, _ = run_rules.lint_rules(run_rules.load_rules(RULES_DIR),
                                     cluster=scope.load_cluster(cluster_path))
    return errors


@pytest.mark.parametrize("value", ["decode", "prefill"])
def test_a_role_word_server_label_lints_clean_against_the_library(tmp_path, value):
    cluster = write_cluster(tmp_path / "cluster.yaml", _two_pools(value))
    assert _lint(cluster) == []


@pytest.mark.parametrize("value", ["decode", "prefill"])
def test_a_role_regex_on_the_role_label_is_not_a_cluster_name(value):
    named = [value, "pool-a"]
    query = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, $ROLE_LABEL=~"prefill|decode"})'
    assert run_rules.cluster_names_in_question(query, named) == []
    assert run_rules.workload_name_problems(query, named) == []
    for op in ("=", "!=", "!~"):
        q = f'sum(vllm:num_requests_running{{$VLLM_SELECTOR, $ROLE_LABEL{op}"{value}"}})'
        assert run_rules.cluster_names_in_question(q, named) == []


def test_a_role_word_against_another_label_is_still_a_cluster_name():
    named = ["decode"]
    query = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, role_label_x="decode"})'
    assert run_rules.cluster_names_in_question(query, named) == ["decode"]
    regex = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, role_label_x=~"prefill|decode"})'
    assert run_rules.workload_name_problems(regex, named)
    # A label that only ends in ROLE_LABEL is not the variable.
    other = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, MY_ROLE_LABEL=~"decode"})'
    assert run_rules.workload_name_problems(other, named)


def test_a_real_name_on_the_role_label_is_still_refused():
    named = ["pool-a", "ns-one", "gpu-x"]
    q = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, $ROLE_LABEL="gpu-x"})'
    assert run_rules.cluster_names_in_question(q, named) == ["gpu-x"]
    q = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, $ROLE_LABEL=~"decode|pool-a"})'
    assert run_rules.cluster_names_in_question(q, named) == ["pool-a"]
    assert run_rules.workload_name_problems(q, named)
    q = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, job="ns-one"})'
    assert run_rules.cluster_names_in_question(q, named) == ["ns-one"]


def test_a_non_role_server_label_value_is_still_refused(tmp_path):
    cluster = write_cluster(tmp_path / "cluster.yaml", _two_pools("decode"))
    from detectors.core import scope
    named = run_rules.cluster_values(scope.load_cluster(cluster))
    assert "decode" in named and "pool-a-decode" in named
    q = 'sum(vllm:num_requests_running{$VLLM_SELECTOR, role_label_x="decode"})'
    assert run_rules.cluster_names_in_question(q, named) == ["decode"]


def _dry_run(cluster: Path, pool: str, capsys) -> str:
    code = run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
                           "--cluster", str(cluster), "--pool", pool, "--dry-run"])
    captured = capsys.readouterr()
    assert code == run_rules.EXIT_OK, captured.err
    return captured.out


def test_both_pools_dry_runs_work_and_their_lists_parse(tmp_path, clean_env, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", _two_pools("decode"))
    for pool in ("pool-a-decode", "pool-b"):
        assert lists.parse_rule_pack(_dry_run(cluster, pool, capsys))


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """As the rule pack's own fixture: no inference-client env vars, and a
    made-up Prometheus token."""
    import os
    for name in list(os.environ):
        if run_rules.find_inference_env_vars({name: "x"}):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN", "test-token-not-a-real-credential")
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)


def _ipool(name: str, role: str) -> dict:
    return {"name": name, "selector": {"llm-d.ai/role": role, "app": "made-up"}}


def test_the_drafted_role_server_label_works_as_drafted(tmp_path, clean_env, capsys):
    """Two InferencePools in one namespace whose selectors differ only by the
    role label: setup drafts a role-word server label, and the list builds
    with no hand edit."""
    entries = [{"id": "pd-prefill", "namespace": "ns-pd",
                "inference_pools": [_ipool("pd-prefill", "prefill")]},
               {"id": "pd-decode", "namespace": "ns-pd",
                "inference_pools": [_ipool("pd-decode", "decode")]}]
    pools = []
    for entry in entries:
        others = [e for e in entries if e is not entry]
        pool, _, _ = cd.build_pool(entry, {}, others)
        pools.append(pool)
    assert {p["server_label"]["value"] for p in pools} == {"prefill", "decode"}
    doc = {"cluster_id": "made-up", "pools": pools,
           "epps": [{"name": f"{p['id']}-epp", "pool": p["id"], "role": "active"}
                    for p in pools]}
    cluster = write_cluster(tmp_path / "cluster.yaml", yaml.safe_dump(doc, sort_keys=False))
    assert _lint(cluster) == []
    for p in pools:
        assert lists.parse_rule_pack(_dry_run(cluster, p["id"], capsys))
