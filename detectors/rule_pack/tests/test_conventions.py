"""The shared llm-d conventions (../CONVENTIONS.md), checked against this pack.

One small test per convention the rule pack has to follow. The other two
tools (peer-group, headroom-ledger) follow the same document.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from .conftest import (
    write_cluster,
    code_files,
    CLUSTER_PATH,
    TEST_SCOPE,
    CONFIG_PATH,
    EMPTY,
    PACKAGE_ROOT,
    RULES_DIR,
    FakeProm,
    cache_for,
    rule_by_id,
    run_rules,
    vec,
)


def _all_queries(rules):
    for rule in rules:
        for promql in rule.all_queries_including_guards_and_corroborate():
            yield rule.id, promql


# --------------------------------------------------------------------------- #
# Section 3: scoping and roles
# --------------------------------------------------------------------------- #


def test_every_dcgm_query_is_scoped_by_exported_namespace(rule_templates, rules):
    """Every DCGM selector in a rule file carries $DCGM_SELECTOR, and the run
    fills it in from cluster.yaml as an exported_namespace matcher."""
    seen = 0
    for rule_id, promql in _all_queries(rule_templates):
        for sel in run_rules.core_scope.iter_selectors(promql):
            if (sel.name or "").startswith("DCGM_FI_"):
                seen += 1
                assert "$DCGM_SELECTOR" in sel.matchers, (rule_id, promql)
    assert seen >= 4, "the pack should still ship its DCGM rules"
    rendered = " ".join(q for _, q in _all_queries(rules) if "DCGM_FI_" in q)
    assert f'exported_namespace="{TEST_SCOPE.namespace}"' in rendered


def test_dcgm_available_baseline_is_the_scoped_count():
    rule = rule_by_id("dcgm-available")
    # The test pool's own GPUs: 40 servers x 4 GPUs (cluster-test.yaml).
    assert rule.baseline == 160
    assert rule.warn_below == 140


def test_no_rule_uses_a_role_label_that_does_not_exist(rules):
    """Only llm_d_ai_role exists. `role` and `llm_d_role` do not."""
    for rule_id, promql in _all_queries(rules):
        assert "llm_d_role" not in promql, rule_id
        assert not re.search(r"(?<![A-Za-z0-9_])role\s*=", promql), rule_id


# --------------------------------------------------------------------------- #
# Section 4: metric names
# --------------------------------------------------------------------------- #


def test_no_rule_queries_request_success(rules):
    for rule_id, promql in _all_queries(rules):
        assert "vllm:request_success" not in promql, rule_id


#: A GPU model string spelled with hyphens (model-memory-HBM), not with the
#: spaces nvidia-smi and the DCGM labels use.
HYPHENATED_GPU = re.compile(r"\b[A-Z]+[0-9]+-[0-9]+GB-HBM[0-9]\w*")


def test_gpu_model_string_uses_spaces_not_hyphens():
    assert HYPHENATED_GPU.search("FAKECO " + "Z9" + "-96GB-" + "HBM9")   # the check can fail
    assert not HYPHENATED_GPU.search("FAKECO Z9 96GB HBM9")
    files = [*code_files()]
    for folder in ("rules", "config", "tests"):
        files += (PACKAGE_ROOT / folder).rglob("*")
    for path in files:
        if path.is_file() and path.suffix in {".py", ".yaml", ".json", ".md"}:
            assert not HYPHENATED_GPU.search(path.read_text(encoding="utf-8")), path


# --------------------------------------------------------------------------- #
# Section 5: absent window
# --------------------------------------------------------------------------- #


def test_every_absent_check_uses_a_24h_window(rules):
    for rule_id, promql in _all_queries(rules):
        for window in re.findall(r"absent_over_time\([^\[\]]*\[([^\]]+)\]\)", promql, re.S):
            assert window == "24h", (rule_id, window)


# --------------------------------------------------------------------------- #
# Section 6: thresholds
# --------------------------------------------------------------------------- #


def test_pool_saturation_rule_matches_the_bands():
    rule = rule_by_id("pool-saturation-present")
    assert rule.warn_above == 0.60  # HIGH
    assert rule.crit_above == 0.85  # CRITICAL
    assert "MEDIUM" in rule.explain


@pytest.mark.parametrize(
    "saturation,expected",
    [
        (0.10, "headroom"),  # LOW
        (0.40, "headroom"),  # MEDIUM still allows headroom
        (0.59, "headroom"),  # MEDIUM
        (0.60, "incident_candidate"),  # HIGH blocks
        (0.85, "incident_candidate"),  # CRITICAL blocks
    ],
)
def test_high_saturation_or_above_blocks_the_downgrade(saturation, expected):
    rule = rule_by_id("prefill-kv-imbalance")
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": vec(saturation)})
    _, classification, _, _, _ = run_rules.apply_downgrade(rule, "crit", cache_for(prom))
    assert classification == expected


def test_missing_saturation_blocks_the_downgrade_on_a_shipped_rule():
    rule = rule_by_id("prefill-kv-imbalance")
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": EMPTY})
    verdict, classification, applied, _, blocked = run_rules.apply_downgrade(
        rule, "crit", cache_for(prom)
    )
    assert (verdict, classification, applied) == ("crit", "n/a", False)
    assert blocked


@pytest.mark.parametrize(
    "rule_id", ["prefill-kv-imbalance", "prefill-kv-imbalance-absolute", "decode-kv-imbalance"]
)
def test_kv_spread_compares_per_pod_window_averages(rule_id):
    rule = rule_by_id(rule_id)
    for key in ("max", "min"):
        flat = "".join(rule.queries[key].split())
        assert flat.startswith(f"{key}(avg_over_time(vllm:kv_cache_usage_perc{{"), flat
        assert flat.endswith("[$LOOKBACK]))"), flat


@pytest.mark.parametrize(
    "rule_id", ["prefill-kv-imbalance", "kv-utilization-cv", "queue-size-cv"]
)
def test_capacity_waiting_gate_is_sustained_not_instant(rule_id):
    flat = "".join(rule_by_id(rule_id).corroborate["capacity_waiting"].split())
    assert flat.startswith("avg_over_time(("), flat
    assert 'reason="capacity"' in flat
    assert "deferred" not in flat
    assert flat.endswith(")[$LOOKBACK:1m])"), flat


def _is_sustained_saturation(promql: str) -> bool:
    flat = "".join(promql.split())
    return (
        flat.startswith("quantile_over_time(0.99,")
        and "llm_d_epp_flow_control_pool_saturation{" in flat
        and 'stage="effective"' in flat
        and flat.endswith("[$LOOKBACK:1m])")
    )


def test_every_pool_saturation_read_is_sustained_not_instant(rules):
    """Section 6, sustained vs spike: every saturation read (the downgrade
    gate, the cross-checks, the sanity rule) is the busiest-1%-of-window level
    in 1m steps, never a single instant."""
    assert _is_sustained_saturation(run_rules.DEFAULT_SATURATION_QUERY)
    seen = 0
    for rule_id, promql in _all_queries(rules):
        if "absent_over_time" in promql:
            continue  # presence guards are not saturation reads
        if "llm_d_epp_flow_control_pool_saturation" in promql:
            seen += 1
            assert _is_sustained_saturation(promql), (rule_id, promql)
    assert seen >= 8


def test_downgrade_gate_reads_saturation_over_the_rule_window():
    rule = rule_by_id("prefill-kv-imbalance")
    prom = FakeProm({"llm_d_epp_flow_control_pool_saturation": vec(0.10)})
    run_rules.apply_downgrade(rule, "crit", cache_for(prom), "1d")
    sent = ["".join(q.split()) for q in prom.queries]
    assert any(q.endswith("[1d:1m])") for q in sent), sent
    assert not any("$LOOKBACK" in q for q in sent), sent


def test_preemption_and_nixl_expiry_thresholds():
    pre = rule_by_id("preemptions")
    assert (pre.warn_above, pre.crit_above) == (0, 100)
    nixl = rule_by_id("nixl-kv-expired-reqs")
    assert (nixl.warn_above, nixl.crit_above) == (0, 500)


# --------------------------------------------------------------------------- #
# Section 2: read-only env refusal
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ["KUBE_TOKEN", "KUBECONFIG_WRITE", "OC_TOKEN_ADMIN"])
def test_write_capable_credentials_refuse_the_run(name, clean_env, monkeypatch, capsys):
    monkeypatch.setenv(name, "not-a-real-credential")
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_SAFETY == 3
    assert name in err
    assert "not-a-real-credential" not in err


def test_write_capable_credentials_block_status(tmp_path, clean_env, prom_url_env, monkeypatch, capsys):
    monkeypatch.setenv("KUBE_TOKEN", "x")
    code = run_rules.main(
        [
            "status",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--state",
            str(tmp_path / "state"),
            "--json",
        ]
    )
    doc = json.loads(capsys.readouterr().out)
    assert code == run_rules.EXIT_STATUS_SAFETY == 23
    assert "KUBE_TOKEN" in doc["reason"]


def test_unrelated_kube_vars_are_not_flagged():
    assert run_rules.find_write_credential_env_vars({"KUBECONFIG": "/x", "PATH": "/bin"}) == []


def test_an_empty_write_credential_is_still_refused():
    """A11: the name alone is enough. An empty KUBE_TOKEN used to pass; a
    later step that fills it in must not find a tool that already started."""
    assert run_rules.find_write_credential_env_vars({"KUBECONFIG": "/x", "KUBE_TOKEN": ""}) == [
        "KUBE_TOKEN"
    ]


def test_an_empty_write_credential_refuses_the_run(clean_env, monkeypatch, capsys):
    monkeypatch.setenv("OC_TOKEN_ADMIN", "")
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    assert code == run_rules.EXIT_SAFETY == 3
    assert "OC_TOKEN_ADMIN" in capsys.readouterr().err


def test_an_installed_kubernetes_library_refuses_the_run(clean_env, monkeypatch, capsys):
    """A11: the headroom tool's check now covers the rule pack too. The
    library is faked as installed; nothing is imported to find out."""
    asked: list[tuple[str, ...]] = []

    def installed(*, modules, find_spec=None):
        asked.append(tuple(modules))
        return [m for m in modules if m == "kubernetes"]

    monkeypatch.setattr(run_rules.core_safety, "find_kube_modules", installed)
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_SAFETY == 3
    assert "kubernetes" in err and "Kubernetes API" in err
    assert asked == [tuple(run_rules.core_safety.KUBE_MODULES)]


def test_the_refusal_lists_are_the_shared_ones():
    """One list for all three detectors (A4, A11), kept in detectors/core."""
    core = run_rules.core_safety
    assert run_rules.INFERENCE_ENV_PATTERNS == core.INFERENCE_ENV_PATTERNS
    assert run_rules.WRITE_CREDENTIAL_ENV_NAMES == core.WRITE_CREDENTIAL_ENV_NAMES
    assert run_rules.KUBE_MODULES == core.KUBE_MODULES


# --------------------------------------------------------------------------- #
# Section 8: CLI
# --------------------------------------------------------------------------- #


TWO_POOLS = """\
cluster_id: made-up
pools:
  - {id: alpha, namespace: zzns-one, expected_pods: {prefill: 4, decode: 6}}
  - {id: beta, namespace: zzns-two, expected_pods: {prefill: 4, decode: 6}}
epps:
  - {name: zzepp-one, pool: alpha, role: active}
  - {name: zzepp-two, pool: beta, role: active}
"""


def test_run_without_cluster_yaml_is_a_config_error(clean_env, capsys):
    """No names live in the script any more: without cluster.yaml there is
    no namespace to ask about, so the run refuses (exit 2) and says why."""
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH), "--dry-run"]
    )
    assert code == run_rules.EXIT_CONFIG == 2
    assert "--cluster" in capsys.readouterr().err


def test_status_without_cluster_yaml_is_blocked(tmp_path, clean_env, prom_url_env, capsys):
    code = run_rules.main(
        ["status", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--state", str(tmp_path / "state"), "--json"]
    )
    doc = json.loads(capsys.readouterr().out)
    assert code == run_rules.EXIT_STATUS_SAFETY
    assert doc["recommend"] == "blocked" and "--cluster" in doc["reason"]


def test_two_pools_need_pool(tmp_path, clean_env, capsys):
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, TWO_POOLS)
    base = ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
            "--cluster", str(cluster), "--dry-run"]
    assert run_rules.main(base) == run_rules.EXIT_CONFIG
    assert "pass --pool" in capsys.readouterr().err
    assert run_rules.main(base + ["--pool", "gamma"]) == run_rules.EXIT_CONFIG
    assert "not declared" in capsys.readouterr().err


def test_pool_picks_its_own_names(tmp_path, clean_env, capsys):
    """--pool beta: every question is scoped to beta's namespace and EPP, and
    alpha's names appear nowhere."""
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, TWO_POOLS)
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(cluster), "--pool", "beta", "--dry-run"]
    )
    out = capsys.readouterr().out
    assert code == run_rules.EXIT_OK
    assert 'namespace="zzns-two"' in out and 'app_kubernetes_io_name="zzepp-two"' in out
    assert 'exported_namespace="zzns-two"' in out
    assert "zzns-one" not in out and "zzepp-one" not in out
    assert "$" not in out.replace("$LOOKBACK", "")  # every other variable is filled in


def test_cluster_and_pool_flags_are_on_every_subcommand():
    for sub in ("run", "status", "lint"):
        args = run_rules.build_parser().parse_args([sub, "--cluster", "c.yaml", "--pool", "p"])
        assert str(args.cluster) == "c.yaml" and args.pool == "p"


def test_state_names_the_state_folder_and_the_old_flags_are_gone():
    """`--state` is the one spelling (Phase 1 step 14 dropped `--state-dir`,
    `run --lint` and `--no-color`, which nothing used)."""
    args = run_rules.build_parser().parse_args(["run", "--state", "/tmp/somewhere"])
    assert args.state_dir == Path("/tmp/somewhere")
    for old in (["run", "--state-dir", "/tmp/x"], ["run", "--lint"], ["lint", "--no-color"]):
        with pytest.raises(SystemExit):
            run_rules.build_parser().parse_args(old)


def test_run_with_state_writes_the_marker_in_that_directory(tmp_path, clean_env, fixtures_dir, capsys):
    run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir),
            "--out",
            str(tmp_path / "verdicts.json"),
            "--state",
            str(tmp_path / "st"),
        ]
    )
    capsys.readouterr()
    assert (tmp_path / "st" / "last_run.json").is_file()


# --------------------------------------------------------------------------- #
# Section 9: exit codes
# --------------------------------------------------------------------------- #


def test_exit_code_numbers_match_the_shared_table():
    assert run_rules.EXIT_OK == 0
    assert run_rules.EXIT_CONFIG == 2
    assert run_rules.EXIT_SAFETY == 3
    assert run_rules.EXIT_UNREACHABLE == 4
    assert run_rules.EXIT_DEGRADED == 6
    assert run_rules.EXIT_FINDINGS == 7
    assert run_rules.EXIT_LINT == 8
    assert run_rules.EXIT_BUDGET == 9
    assert run_rules.EXIT_STATUS_NO_NEW_DATA == 20
    assert run_rules.EXIT_STATUS_UNREACHABLE == 21
    assert run_rules.EXIT_STATUS_LINT == 22
    assert run_rules.EXIT_STATUS_SAFETY == 23


@pytest.mark.parametrize(
    "counts,budget,expected",
    [
        ({}, False, 0),
        ({"warn": 1}, False, 7),
        ({"crit": 1}, False, 7),
        ({"warn": 1, "absent": 1}, False, 6),
        ({"error": 1}, False, 6),
        ({"warn": 1}, True, 9),
    ],
)
def test_run_exit_code_mapping(counts, budget, expected):
    assert run_rules.run_exit_code(counts, budget) == expected


def test_missing_prom_url_is_a_config_error_exit_two(clean_env, capsys):
    code = run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH)])
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_CONFIG == 2
    assert "PROM_URL" in err
