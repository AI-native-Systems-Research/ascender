"""Fixes from the review of Phase 1 steps 3-5.

Each test names the finding it covers. All offline: made-up cluster files,
fixtures, and the shared reply writer on a temp file.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from .conftest import (
    write_cluster,
    CLUSTER_PATH,
    CONFIG_PATH,
    RULES_DIR,
    TEST_CLUSTER,
    TEST_SCOPE,
    make_rule,
    run_rules,
)


def lint_one(**overrides) -> list[str]:
    errors, _ = run_rules.lint_rules([make_rule(**overrides)])
    return errors


# --------------------------------------------------------------------------- #
# Finding 1: an EPP selector must also carry the pool's namespace (L2)
# --------------------------------------------------------------------------- #


def test_an_epp_selector_without_the_namespace_is_refused():
    """$EPP_SELECTOR carries no namespace. The old linter refused any
    selector without namespace="<ns>"; this keeps that."""
    errors = lint_one(query="max(llm_d_epp_ready_endpoints{$EPP_SELECTOR})")
    assert any(e.startswith("L2") and "carries no namespace" in e for e in errors), errors
    errors = lint_one(query="sum(up{$EPP_SELECTOR})")
    assert any(e.startswith("L2") and "carries no namespace" in e for e in errors), errors
    assert lint_one(query="max(llm_d_epp_ready_endpoints{$NAMESPACE_SELECTOR, $EPP_SELECTOR})") == []


def test_the_shipped_pack_with_the_namespace_removed_does_not_lint(tmp_path, capsys):
    """The reviewer's case: the cache rules' EPP queries without
    `$NAMESPACE_SELECTOR, ` (in 10-cache.yaml). Before the fix this linted
    clean."""
    rules = tmp_path / "rules"
    shutil.copytree(RULES_DIR, rules)
    path = rules / "10-cache.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count("$NAMESPACE_SELECTOR, ") >= 8
    path.write_text(text.replace("$NAMESPACE_SELECTOR, ", ""), encoding="utf-8")
    code = run_rules.main(["lint", "--rules-dir", str(rules), "--cluster", str(CLUSTER_PATH)])
    err = capsys.readouterr().err
    assert code == run_rules.EXIT_LINT
    assert "carries no namespace" in err


# --------------------------------------------------------------------------- #
# Finding 7: a metric-name pattern cannot hide its family
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "query",
    [
        'sum({__name__=~"vll.*", $NAMESPACE_SELECTOR})',
        'sum({__name__=~".+", $NAMESPACE_SELECTOR})',
        'sum({__name__=~"up|vll.*", $NAMESPACE_SELECTOR})',
        'sum({__name__=~"(?i)VLLM:.*", $NAMESPACE_SELECTOR})',
    ],
)
def test_a_metric_name_pattern_that_could_be_vllm_is_refused(query):
    errors = lint_one(query=query)
    assert any(e.startswith("L2") and "could match" in e for e in errors), errors


def test_a_vllm_name_pattern_needs_the_vllm_selector():
    errors = lint_one(query='sum({__name__=~"vllm:.*", $NAMESPACE_SELECTOR})')
    assert any("$VLLM_SELECTOR" in e for e in errors), errors
    assert lint_one(query='sum({__name__=~"vllm:a|vllm:b", $VLLM_SELECTOR})') == []


def test_an_excluded_name_and_a_nameless_selector_are_refused():
    errors = lint_one(query='sum({__name__!~"vllm:.*", $NAMESPACE_SELECTOR})')
    assert any("reads every other metric" in e for e in errors), errors
    errors = lint_one(query="sum({$NAMESPACE_SELECTOR})")
    assert any("names no metric" in e for e in errors), errors


def test_a_family_pattern_with_a_group_is_still_accepted():
    """The 10-cache style: a literal family prefix, then a group."""
    query = (
        'sum(rate({__name__=~"llm_d_epp_prefix_(prompt_tokens|best_available_cached_tokens)_count",'
        " $NAMESPACE_SELECTOR, $EPP_SELECTOR}[1d]))"
    )
    assert lint_one(query=query) == []


# --------------------------------------------------------------------------- #
# Finding 5: cluster names are matched whole, not as part of a word
# --------------------------------------------------------------------------- #

SHORT_NAMES = """\
cluster_id: shorty
pools:
  - id: alpha
    namespace: shared
    server_label: {name: guide, value: a}
  - id: beta
    namespace: shared
    server_label: {name: guide, value: b}
epps:
  - {name: e1, pool: alpha, role: active}
  - {name: e2, pool: beta, role: active}
"""


def test_short_cluster_names_do_not_match_ordinary_words(tmp_path, clean_env, capsys):
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, SHORT_NAMES)
    assert run_rules.main(["lint", "--rules-dir", str(RULES_DIR), "--cluster", str(cluster)]) == 0
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(cluster), "--pool", "alpha", "--dry-run"]
    )
    captured = capsys.readouterr()
    assert code == run_rules.EXIT_OK, captured.err
    assert "names 'a' directly" not in captured.err


def test_a_written_out_name_is_still_refused_whole():
    named = run_rules.cluster_values(TEST_CLUSTER)
    ns = TEST_SCOPE.namespace
    assert run_rules.cluster_names_in_question(f'up{{job="{ns}"}}', named) == [ns]
    assert run_rules.cluster_names_in_question(f'up{{job=~"x|{ns}"}}', named) == [ns]
    assert run_rules.cluster_names_in_question("up{job=\"other\"}", named) == []
    assert run_rules.cluster_names_in_words(f"Pods in {ns}.", named) == [ns]
    assert run_rules.cluster_names_in_words("a plain sentence", ["a", "prod"]) == []


# --------------------------------------------------------------------------- #
# Finding 2: one variable a pool cannot fill stops only its own questions
# --------------------------------------------------------------------------- #

SPARE_ONLY = """\
cluster_id: spare
pools:
  - id: solo
    namespace: zzns-solo
    expected_pods: {prefill: 4, decode: 6}
epps:
  - {name: zzepp-old, pool: solo, role: spare}
"""

#: The same, in the fixture cluster's namespace, so the canned replies answer.
SPARE_ONLY_FIXTURE_NS = SPARE_ONLY.replace("zzns-solo", TEST_SCOPE.namespace)

SHARED_NS = """\
cluster_id: shared
pools:
  - id: alpha
    namespace: zzns-shared
    server_label: {name: llm_d_ai_guide, value: zz-alpha}
  - id: beta
    namespace: zzns-shared
    server_label: {name: llm_d_ai_guide, value: zz-beta}
epps:
  - {name: zzepp-alpha, pool: alpha, role: active}
  - {name: zzepp-beta, pool: beta, role: active}
"""


def _dry_run(tmp_path, text, *extra, capsys):
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, text)
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(cluster), "--dry-run", *extra]
    )
    return code, capsys.readouterr()


def test_a_pool_with_no_active_epp_still_runs_its_other_rules(tmp_path, clean_env, capsys):
    """Before: "$EPP_SELECTOR cannot be used" for all four files, lint
    FAILED, nothing ran (exit 8)."""
    code, out = _dry_run(tmp_path, SPARE_ONLY, capsys=capsys)
    assert code == run_rules.EXIT_OK, out.err
    assert "lint FAILED" not in out.err
    assert 'vllm:kv_cache_usage_perc{namespace="zzns-solo"' in out.out
    assert 'DCGM_FI_DEV_GPU_UTIL{exported_namespace="zzns-solo"}' in out.out
    blocks = out.out.split("\n# ")
    epp = next(b for b in blocks if b.startswith("epp-ready-endpoints "))
    assert "not run for this pool" in epp and "$EPP_SELECTOR" in epp
    assert "llm_d_epp_ready_endpoints" not in epp


def test_two_pools_in_one_namespace_run_their_vllm_rules(tmp_path, clean_env, capsys):
    """Before: "$DCGM_SELECTOR cannot be used" for two files, nothing ran.
    Now the vLLM questions carry the pool's server label and only the GPU
    questions (which need the pool's server names) are not listed: they are
    asked after the server-name question, which the dry run lists (second
    review, finding 6)."""
    code, out = _dry_run(tmp_path, SHARED_NS, "--pool", "alpha", capsys=capsys)
    assert code == run_rules.EXIT_OK, out.err
    assert 'namespace="zzns-shared", llm_d_ai_guide="zz-alpha"' in out.out
    assert "zz-beta" not in out.out and "zzepp-beta" not in out.out
    blocks = out.out.split("\n# ")
    dcgm = next(b for b in blocks if b.startswith("dcgm-available "))
    assert "asked after servers[servers.pods]" in dcgm and "DCGM_FI_DEV_GPU_UTIL{" not in dcgm
    gpu = next(b for b in blocks if b.startswith("gpu-util-spread-dcgm "))
    assert "asked after servers[servers.pods]" in gpu
    assert 'servers[servers.pods]: group by (pod)' in out.out


def _no_epp_traffic(fixtures_dir):
    """The fixture cluster with no EPP traffic anywhere. Otherwise the real
    EPPs' InferencePool would be an undeclared pool beside `solo` in its
    namespace, and `solo` could not be told apart by namespace alone (its
    vLLM questions would stop too; see the next test)."""
    from detectors.core import traffic as core_traffic
    path = fixtures_dir / "queries.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    # Both forms' traffic texts (a fixture run asks the pods form).
    keys = {" ".join(t.split()) for t in (core_traffic.TRAFFIC_QUERY,
                                          core_traffic.POD_TRAFFIC_QUERY)}
    hits = [k for k in doc if " ".join(k.split()) in keys]
    assert len(hits) == 2
    for k in hits:
        for row in doc[k]["data"]["result"]:
            row["value"] = [row["value"][0], "0"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    return fixtures_dir


def test_an_unbound_rule_asks_nothing_and_says_why(tmp_path, clean_env, fixtures_dir, capsys):
    fixtures_dir = _no_epp_traffic(fixtures_dir)
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, SPARE_ONLY_FIXTURE_NS)
    out = tmp_path / "v.json"
    run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(cluster), "--fixtures", str(fixtures_dir), "--out", str(out),
         "--no-state"]
    )
    doc = json.loads(out.read_text(encoding="utf-8"))
    by_id = {v["id"]: v for v in doc["verdicts"]}
    stopped = by_id["epp-ready-endpoints"]
    assert stopped["verdict"] == "stopped" and stopped["skipped_reason"] == "epp_rules_stopped"
    assert stopped["queries"] == {} and stopped["guards"] == []
    assert "$EPP_SELECTOR cannot be used for this pool" in stopped["explain"]
    # A vLLM rule whose downgrade question needs the EPP keeps its raw severity.
    imb = by_id["prefill-kv-imbalance"]
    assert imb["verdict"] not in {"skipped", "stopped"}
    assert imb["corroborate"]["pool_saturation"]["value_fmt"] == "not asked"
    if imb["raw_verdict"] in {"warn", "crit"}:
        assert imb["verdict"] == imb["raw_verdict"]
        assert imb["downgrade_blocked_reason"].startswith("saturation not asked")


def test_an_undeclared_pool_beside_a_lone_pool_stops_its_unlabelled_vllm_rules(
        tmp_path, clean_env, fixtures_dir, capsys):
    """The real EPPs carry traffic for an InferencePool no declared pool
    claims, in `solo`'s namespace. Their servers carry that namespace too, so
    `solo` (no server_label) cannot be told apart by namespace: its vLLM and
    GPU rules stop with the reason, never reading the other pool's servers."""
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, SPARE_ONLY_FIXTURE_NS)
    # The pods form (a fixture run, like a live one) runs a pool that lost
    # its router on an InferencePool it cannot place. Here the last stored
    # day says `solo` lost nothing: the real EPPs' InferencePool already
    # carried traffic then, placed in no pool. So it stays undeclared.
    previous = tmp_path / "previous.json"
    carry = run_rules.core_traffic.empty_carry("2026-11-11")
    carry["serving_ips"] = {f"{TEST_SCOPE.namespace}/maple-production":
                            {"pool": None, "traffic": 1000.0}}
    previous.write_text(json.dumps({"discovery": carry}), encoding="utf-8")
    out = tmp_path / "v.json"
    run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(cluster), "--fixtures", str(fixtures_dir), "--out", str(out),
         "--no-state", "--traffic-previous", str(previous)]
    )
    doc = json.loads(out.read_text(encoding="utf-8"))
    block = doc["traffic"] if "traffic" in doc else doc["header"]["traffic"]
    assert block["other_inference_pools"]
    imb = {v["id"]: v for v in doc["verdicts"]}["prefill-kv-imbalance"]
    assert imb["verdict"] == "stopped" and imb["queries"] == {}
    assert "$VLLM_SELECTOR" in imb["explain"]


def test_an_unknown_variable_is_still_a_lint_error_in_words():
    with pytest.raises(run_rules.LintError):
        run_rules.bind_rule(make_rule(title="In $POOL_NAME"), TEST_SCOPE)


# --------------------------------------------------------------------------- #
# Finding 4: a failed reply is never hidden behind an older ok one
# --------------------------------------------------------------------------- #


def test_a_later_failed_reply_replaces_the_ok_one_and_is_kept(tmp_path):
    path = tmp_path / "replies.jsonl"
    sent = datetime(2026, 11, 20, tzinfo=timezone.utc)
    ok = run_rules.ReplyRecorder(path, token="t0k", pool="p", at="2026-11-17T23:59:59Z")
    ok.write(label="r/value[v]", query="vector(1)", sent=sent, ok=True, http_status=200,
             body={"status": "success"}, error=None, elapsed_s=0.1)
    ok.close()
    bad = run_rules.ReplyRecorder(path, token="t0k", pool="p", at="2026-11-17T23:59:59Z")
    bad.write(label="r/value[v]", query="vector(1)", sent=sent, ok=False, http_status=503,
              body=None, error="HTTP 503 from Prometheus", elapsed_s=0.1)
    bad.close()
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1 and lines[0]["ok"] is False and lines[0]["http_status"] == 503
    assert bad.lines == 1
    errors = [json.loads(l) for l in (tmp_path / "errors.jsonl").read_text().splitlines()]
    assert len(errors) == 1 and errors[0]["error"] == "HTTP 503 from Prometheus"


def test_no_errors_file_when_nothing_failed(tmp_path):
    path = tmp_path / "day.jsonl"
    rec = run_rules.ReplyRecorder(path, token="", pool="p", at=None)
    rec.write(label="x", query="vector(1)", sent=datetime(2026, 11, 20, tzinfo=timezone.utc),
              ok=True, http_status=200, body={"status": "success"}, error=None, elapsed_s=0.0)
    rec.close()
    assert run_rules.errors_path_for(path) == tmp_path / "day.errors.jsonl"
    assert not (tmp_path / "day.errors.jsonl").exists()


# --------------------------------------------------------------------------- #
# Finding 6: every output says which pool it is for
# --------------------------------------------------------------------------- #


def test_the_output_names_the_cluster_and_the_pool(tmp_path, clean_env, fixtures_dir):
    out = tmp_path / "v.json"
    run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(CLUSTER_PATH), "--fixtures", str(fixtures_dir), "--out", str(out),
         "--no-state"]
    )
    cluster = json.loads(out.read_text(encoding="utf-8"))["run"]["cluster"]
    assert cluster["cluster_id"] == TEST_SCOPE.cluster_id
    assert cluster["pool_id"] == TEST_SCOPE.pool_id


def test_several_pools_get_their_own_default_folders(tmp_path):
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, SHARED_NS)
    root = run_rules.package_root()
    parser = run_rules.build_parser()

    args = parser.parse_args(["run", "--cluster", str(cluster), "--pool", "beta"])
    assert run_rules.pool_dirs(args) is None
    assert args.state_dir == root / "state" / "beta"
    assert args.reports_dir == root / "reports" / "beta"

    args = parser.parse_args(["history", "--cluster", str(cluster)])
    assert "pass --pool" in run_rules.pool_dirs(args)

    args = parser.parse_args(["run", "--cluster", str(CLUSTER_PATH)])
    run_rules.pool_dirs(args)
    assert args.state_dir == root / "state" and args.reports_dir == root / "reports"

    args = parser.parse_args(["run", "--cluster", str(cluster), "--pool", "beta",
                              "--state", str(tmp_path / "s")])
    run_rules.pool_dirs(args)
    assert args.state_dir == tmp_path / "s"


def test_history_with_several_pools_and_no_pool_refuses(tmp_path, capsys):
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, SHARED_NS)
    assert run_rules.main(["history", "--cluster", str(cluster)]) == run_rules.EXIT_CONFIG
    assert "pass --pool" in capsys.readouterr().err
