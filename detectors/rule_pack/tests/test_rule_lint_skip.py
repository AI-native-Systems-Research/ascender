"""Issue #414: at run time, a rule whose own file fails the lint is left
out, and the pool's other rules still run.

Before, one bad rule made `run` and `run --dry-run` exit 8 and print no
questions, so the recorder left every pool out of the day's list. `lint`
(and CI) stay strict and still exit 8. Errors that are not about one rule
(a duplicate rule ID, a cycle in `requires`) still stop the run.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from .conftest import (CONFIG_PATH, RULES_DIR, TEST_BASELINES, TEST_FITTING, TEST_SCOPE,
                       FakeProm, cache_for, run_rules, write_cluster)

ONE = """\
cluster_id: zz
pools:
  - id: zz-pool
    namespace: zz-ns
    model: zz-org/zz-model
epps:
  - {name: zz-epp, pool: zz-pool, role: active}
"""

#: A namespace written out in a question: an L2 error (the question could
#: read outside the pool's scope).
LITERAL = 'namespace="zz-literal", '


def _break(rules: Path, file_name: str, rule_id: str, old: str) -> None:
    """Write a namespace literal into one rule's questions, in a copy of
    the pack."""
    path = rules / file_name
    text = path.read_text(encoding="utf-8")
    head, sep, tail = text.partition(f"- id: {rule_id}\n")
    assert sep, rule_id
    block, nxt, rest = tail.partition("\n- id: ")
    assert old in block, (rule_id, old)
    block = block.replace(old, old.replace("{", "{" + LITERAL, 1))
    path.write_text(head + sep + block + nxt + rest, encoding="utf-8")


@pytest.fixture
def broken_pack(tmp_path: Path) -> Path:
    rules = tmp_path / "pack-rules"
    shutil.copytree(RULES_DIR, rules)
    _break(rules, "30-waste.yaml", "preemptions",
           "vllm:num_preemptions_total{$VLLM_SELECTOR}[$LOOKBACK]")
    return rules


def _dry_run(rules: Path, cluster: Path, capsys, *extra: str) -> tuple[int, str, str]:
    code = run_rules.main(["run", "--rules-dir", str(rules), "--config", str(CONFIG_PATH),
                           "--cluster", str(cluster), "--dry-run", "--no-state", *extra])
    out = capsys.readouterr()
    return code, out.out, out.err


def _block(out: str, rule_id: str) -> str:
    return out.split(f"# {rule_id} ", 1)[1].split("\n# ", 1)[0]


def test_one_broken_rule_no_longer_stops_the_pool(broken_pack, tmp_path, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    code, out, err = _dry_run(broken_pack, cluster, capsys)
    assert code == run_rules.EXIT_OK, err
    # The broken rule asks nothing, and its block says why.
    block = _block(out, "preemptions")
    assert "not run for this pool" in block and "fails the lint (L2)" in block
    assert "value[" not in block and "guard[" not in block
    assert "zz-literal" not in block.split("not run for this pool", 1)[0]
    # Every other rule still asks.
    other = _block(out, "corrupted-requests")
    assert "value[" in other or "guard[" in other
    # stderr names the skipped rule, its check and its error.
    line = next(l for l in err.splitlines() if l.startswith("lint skip:"))
    assert "rule preemptions (L2)" in line and "zz-pool" in line and "a namespace is named directly" in line


def test_lint_still_fails_on_the_same_rule(broken_pack, tmp_path, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    code = run_rules.main(["lint", "--rules-dir", str(broken_pack), "--cluster", str(cluster)])
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_LINT
    assert "preemptions" in err and "lint FAILED" in err


def test_the_verdict_says_not_run_because_of_the_lint(broken_pack):
    result = run_rules._lint_pass(broken_pack, scope=TEST_SCOPE, fitting=TEST_FITTING,
                                  baselines=TEST_BASELINES, per_rule=True)
    assert result["ok"], result["errors"]
    assert [s["rule"] for s in result["lint_skipped"]] == ["preemptions"]
    assert result["lint_skipped"][0]["checks"] == ["L2"]
    by_id = {r.id: r for r in result["rules"]}
    rule = by_id["preemptions"]
    assert rule.fit_code == run_rules.STOP_RULE_LINT
    v = run_rules.evaluate_rule(rule, cache_for(FakeProm()), {})
    assert (v.verdict, v.skipped_reason) == ("stopped", run_rules.STOP_RULE_LINT)
    assert v.verdict not in {"ok", "quiet"}
    assert "fails the lint (L2)" in v.explain and "a namespace is named directly" in v.explain
    assert "No question was sent" in v.explain
    # The pool's other rules are untouched.
    assert by_id["corrupted-requests"].fit_code is None


def test_without_per_rule_the_pass_still_fails(broken_pack):
    """`lint`, `status` and the other commands keep the whole-pass stop."""
    result = run_rules._lint_pass(broken_pack, scope=TEST_SCOPE, fitting=TEST_FITTING,
                                  baselines=TEST_BASELINES)
    assert not result["ok"]
    assert any("preemptions" in e for e in result["errors"]), result["errors"]
    assert result["lint_skipped"] == []


def test_a_rule_that_requires_a_skipped_rule_does_not_run_as_if_it_passed(tmp_path):
    rules = tmp_path / "pack-rules"
    shutil.copytree(RULES_DIR, rules)
    _break(rules, "00-sanity.yaml", "prefill-pod-scrape-coverage",
           "vllm:kv_cache_usage_perc{$VLLM_SELECTOR}[24h]")
    result = run_rules._lint_pass(rules, scope=TEST_SCOPE, fitting=TEST_FITTING,
                                  baselines=TEST_BASELINES, per_rule=True)
    assert result["ok"], result["errors"]
    by_id = {r.id: r for r in result["rules"]}
    dep = by_id["prefill-pod-scrape-coverage"]
    assert dep.fit_code == run_rules.STOP_RULE_LINT
    dependents = [r for r in result["rules"] if "prefill-pod-scrape-coverage" in r.requires]
    assert dependents
    cache = cache_for(FakeProm())
    prior = {dep.id: run_rules.evaluate_rule(dep, cache, {})}
    for rule in dependents:
        v = run_rules.evaluate_rule(rule, cache, prior)
        assert v.verdict == "skipped", (rule.id, v.verdict)
        assert v.skipped_reason == "precondition_failed:prefill-pod-scrape-coverage"


def test_a_duplicate_rule_id_still_stops_the_run(tmp_path, capsys):
    rules = tmp_path / "pack-rules"
    shutil.copytree(RULES_DIR, rules)
    raw = yaml.safe_load((rules / "30-waste.yaml").read_text(encoding="utf-8"))
    dup = next(r for r in raw if r["id"] == "preemptions")
    (rules / "99-dup.yaml").write_text(yaml.safe_dump([dup]), encoding="utf-8")
    result = run_rules._lint_pass(rules, scope=TEST_SCOPE, fitting=TEST_FITTING,
                                  baselines=TEST_BASELINES, per_rule=True)
    assert not result["ok"]
    assert any("duplicate rule id 'preemptions'" in e for e in result["errors"])
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    code, _out, err = _dry_run(rules, cluster, capsys)
    assert code == run_rules.EXIT_LINT
    assert "nothing ran" in err


def test_a_requires_cycle_still_stops_the_run(tmp_path):
    rules = tmp_path / "pack-rules"
    shutil.copytree(RULES_DIR, rules)
    path = rules / "30-waste.yaml"
    text = path.read_text(encoding="utf-8")
    text = text.replace("- id: preemptions\n",
                        "- id: preemptions\n  requires: [corrupted-requests]\n", 1)
    text = text.replace("- id: corrupted-requests\n",
                        "- id: corrupted-requests\n  requires: [preemptions]\n", 1)
    path.write_text(text, encoding="utf-8")
    result = run_rules._lint_pass(rules, scope=TEST_SCOPE, fitting=TEST_FITTING,
                                  baselines=TEST_BASELINES, per_rule=True)
    assert not result["ok"]
    assert any("cycle" in e for e in result["errors"]), result["errors"]


def test_every_rule_broken_leaves_the_pool_out_with_that_reason(tmp_path, capsys):
    """A pool whose every rule fails the lint asks nothing: it is left out
    (exit 8, with the reason), never listed as a pool that asked nothing."""
    rules = tmp_path / "pack-rules"
    rules.mkdir()
    (rules / "00-x.yaml").write_text(
        "- id: zz-r\n  title: t\n  family: sanity\n  unit: count\n  confidence: high\n"
        "  explain: x\n  query: 'max(llm_d_epp_request_total)'\n", encoding="utf-8")
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    code, out, err = _dry_run(rules, cluster, capsys)
    assert code == run_rules.EXIT_LINT
    assert "every rule of pool zz-pool fails the lint; nothing ran" in err
    assert "lint error:" in err and "zz-r" in err
