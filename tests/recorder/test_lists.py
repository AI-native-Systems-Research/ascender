"""Tests for ascender/recorder/lists.py. Canned dry-run output; no network.

Only `test_real_dry_runs_offline` starts subprocesses (the real detector dry
runs, pointed at a dead local port)."""
from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from ascender import cli
from ascender.recorder import lists
from ascender.recorder.model import CLUSTER, Question, to_json
from detectors.core.tests import helpers

REAL = lists.DEFAULT_DETECTORS
DAY = date(2026, 11, 17)
MOMENT = "2026-11-17T23:59:59Z"
NS = 'namespace="maple-serving"'
EPP = 'app_kubernetes_io_name="maple-production-epp-v7"'

RULE_PACK_OUT = f"""\
# prom-reachable (sanity, lookback 1d)
  value[value]: vector(1)
# pool-saturation-present (sanity, lookback 1d)
  guard[0] presence/nonempty: absent_over_time(llm_d_epp_flow_control_pool_saturation{{ {NS}, {EPP} }}[24h])
  value[value]: quantile_over_time(0.99, max( llm_d_epp_flow_control_pool_saturation{{ {NS}, {EPP}, stage="effective" }} )[1d:1m] )
# kv-utilization-cv (imbalance, lookback 1d)
  guard[0] presence/nonempty: absent_over_time(vllm:kv_cache_usage_perc{{{NS}}}[24h])
  value[std]: stddev(avg_over_time(vllm:kv_cache_usage_perc{{{NS}}}[1d]))
  value[mean]: avg(avg_over_time(vllm:kv_cache_usage_perc{{{NS}}}[1d]))
  corroborate[sat]: quantile_over_time(0.99, max( llm_d_epp_flow_control_pool_saturation{{ {NS}, {EPP}, stage="effective" }} )[1d:1m] )
# latency-predictor-absent (sanity, lookback 1d)
  guard[0] presence/nonempty: absent_over_time(llm_d_epp_request_slo_violation_total{{ {NS}, {EPP} }}[24h])
  value[value]: count(llm_d_epp_request_slo_violation_total{{ {NS}, {EPP} }})
dry run: 4 rules validated, 0 queries sent
"""

PEER_QUERIES = [
    f"avg_over_time(up{{{NS}}}[24h])",
    f"count_over_time(vllm:num_requests_running{{{NS}}}[24h])",
    f"llm_d_epp_std_dev_kv_cache_utilization{{{NS}, {EPP}}}",
    f"llm_d_epp_std_dev_kv_cache_utilization{{{NS}, {EPP}}}",   # per_pod:false metric
]
PEER_LABELS = ["trust.scrape_coverage", "trust.scrape_coverage_fallback",
               "crosscheck.epp_std_dev", "metric.llm_d_epp_kv_cache_dispersion"]

HEADROOM_QUERIES = [
    f"max(llm_d_epp_flow_control_stale_endpoints{{{EPP}}})",
    f"absent_over_time(vllm:kv_cache_usage_perc{{{NS}}}[24h])",
    f"count(vllm:kv_cache_usage_perc{{{NS}}})",
    f"avg by (pod) (avg_over_time(vllm:kv_cache_usage_perc{{{NS}, llm_d_ai_role=\"prefill\"}}[24h]))",
]
HEADROOM_LABELS = ["T0_stale_endpoints", "G_vllm:kv_cache_usage_perc",
                   "G_vllm:kv_cache_usage_perc", "Q1_per_pod_kv"]


def numbered(queries):
    return "".join(f"[{i:3d}] {q}\n" for i, q in enumerate(queries, 1))


def sidecar(labels, queries):
    return [{"label": lab, "query": q} for lab, q in zip(labels, queries)]


def canned_dry():
    return {
        "rule_pack": {"stdout": RULE_PACK_OUT},
        "peer_group": {"stdout": numbered(PEER_QUERIES), "sidecar": sidecar(PEER_LABELS, PEER_QUERIES)},
        "headroom": {"stdout": numbered(HEADROOM_QUERIES),
                     "sidecar": sidecar(HEADROOM_LABELS, HEADROOM_QUERIES)},
    }


@pytest.fixture
def detectors(tmp_path):
    """A minimal fake detectors tree with every file config_files() names."""
    d = tmp_path / "detectors"
    rp = d / "rule_pack"
    (rp / "rules").mkdir(parents=True)
    (rp / "config").mkdir()
    (rp / "rules" / "20-imbalance.yaml").write_text(
        "- id: kv-utilization-cv\n  lookback: 1d\n  severity_if_saturated_below: downgrade\n"
        "- id: other\n  severity_if_saturated_below: none\n")
    (rp / "config" / "prometheus.yaml").write_text("default_lookback: \"1d\"\n")
    (rp / "run_rules.py").write_text(
        'MODEL = "m"\n'
        "DEFAULT_SATURATION_QUERY = (\n"
        '    "quantile_over_time(0.99,\\n"\n'
        '    "  max(\\n"\n'
        '    "    llm_d_epp_flow_control_pool_saturation{\\n"\n'
        '    "      $NAMESPACE_SELECTOR,\\n"\n'
        '    "      $EPP_SELECTOR,\\n"\n'
        "    '      stage=\"effective\"\\n'\n"
        '    "    }\\n"\n'
        '    "  )[$LOOKBACK:1m]\\n"\n'
        '    ")"\n'
        ")\n")
    core = d / "core"
    core.mkdir()
    (core / "scope.py").write_text("# fake\n")
    (core / "traffic").mkdir()
    for name in ("__init__.py", "questions.py"):
        (core / "traffic" / name).write_text("# fake\n")
    pg = d / "peer_group"
    (pg / "config").mkdir(parents=True)
    (pg / "config" / "metrics.yaml").write_text("metrics: []\n")
    (pg / "config" / "peer_group.toml").write_text(
        "[window]\nwindow_seconds = 86400\nshort_rate_window = \"30m\"\n[gate]\ncoverage_windows = 7\n")
    (pg / "peer_group.py").write_text("# fake\n")
    hl = d / "headroom"
    (hl / "opportunities").mkdir(parents=True)
    (hl / "metrics_manifest.yaml").write_text("{}\n")
    (hl / "promql.py").write_text("# fake: every name comes from cluster.yaml\n")
    for name in ("guards.py", "headroom.py", "opportunities/base.py"):
        (hl / name).write_text("# fake\n")
    return d


@pytest.fixture
def ws(tmp_path):
    """A workspace with the shared test cluster as its cluster.yaml, and the
    pool's facts beside it (Phase 1 step 8): no rules, since the tools are
    fakes. There is no fallback cluster: every test names its workspace."""
    w = tmp_path / "maple-ws"
    w.mkdir()
    shutil.copyfile(helpers.TEST_CLUSTER, w / "cluster.yaml")
    (w / "cost-models").mkdir()
    (w / "cost-models" / "maple.yaml").write_text(
        "windows:\n  window_hours: 24\n  lookback_hours: 24\n  guard_window_days: 7\n"
        "  absent_window_hours: 24\npinned_config:\n  stale_after_days: 90\n")
    (w / "rules").mkdir()
    (w / "rules" / "fitted.yaml").write_text(
        "schema: fitted/1\npools:\n  maple:\n    rules: {}\n")
    (w / "baselines" / "maple").mkdir(parents=True)
    (w / "baselines" / "maple" / "rule-pack.yaml").write_text(
        "schema: baselines/1\npool: maple\nrules: {}\n")
    return w


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def test_moment_is_end_of_data_day():
    assert lists.moment_for(DAY) == MOMENT
    assert lists._epoch(MOMENT) == 1794959999   # the stored Nov 17 peer-group `at`


def test_parse_rule_pack_labels_and_lookbacks():
    qs = lists.parse_rule_pack(RULE_PACK_OUT)
    labels = [q.label for q in qs]
    assert labels[:3] == ["prom-reachable/value[value]", "pool-saturation-present/guard[0]",
                          "pool-saturation-present/value[value]"]
    assert "kv-utilization-cv/corroborate[sat]" in labels
    assert qs[0].query == "vector(1)" and qs[0].rule == "prom-reachable"
    assert lists.parse_rule_lookbacks(RULE_PACK_OUT)["kv-utilization-cv"] == "1d"


def test_parse_rule_pack_rejects_empty():
    with pytest.raises(ValueError):
        lists.parse_rule_pack("dry run: 0 rules validated, 0 queries sent\n")


def test_parse_numbered_multiline_and_gaps():
    text = "[  1] sum(\n  up)\n[  2] vector(1)\n\n# 2 queries.\n"
    assert lists.parse_numbered(text) == ["sum(\n  up)", "vector(1)"]
    with pytest.raises(ValueError):
        lists.parse_numbered("[  1] a\n[  3] b\n")


def test_sidecar_must_match_printed_list():
    printed = lists.parse_numbered(numbered(PEER_QUERIES))
    got = lists.label_from_sidecar(printed, sidecar(PEER_LABELS, PEER_QUERIES))
    assert [g.label for g in got] == PEER_LABELS
    with pytest.raises(ValueError):
        lists.label_from_sidecar(printed, sidecar(PEER_LABELS[:3], PEER_QUERIES[:3]))
    with pytest.raises(ValueError):
        lists.label_from_sidecar(printed, sidecar(PEER_LABELS, PEER_QUERIES[::-1]))


def test_dedupe_first_label_wins_and_names_made_unique():
    raws = [lists.RawQ(lab, q) for lab, q in zip(HEADROOM_LABELS + ["again"],
                                                 HEADROOM_QUERIES + [HEADROOM_QUERIES[0] + "  "])]
    kept = lists.dedupe(raws)
    assert [k.label for k in kept] == [
        "T0_stale_endpoints", "G_vllm:kv_cache_usage_perc.absent_over_time",
        "G_vllm:kv_cache_usage_perc.count", "Q1_per_pod_kv"]


def test_pool_of():
    pools = lists.load_pools(None, cluster_path=helpers.TEST_CLUSTER)
    assert lists.pool_of("vector(1)", pools) == CLUSTER
    assert lists.pool_of(f"count(x{{{NS}}})", pools) == "maple"
    assert lists.pool_of('count(DCGM{exported_namespace="maple-serving"})', pools) == "maple"
    assert lists.pool_of(f"max(x{{{EPP}}})", pools) == "maple"
    assert lists.pool_of('count(x{namespace="other"})', pools) == CLUSTER


def test_pools_from_cluster_yaml(tmp_path):
    (tmp_path / "cluster.yaml").write_text(
        "pools:\n  - id: p1\n    namespace: ns1\nepps:\n  - {name: e1, pool: p1}\n")
    pools = lists.load_pools(tmp_path)
    assert pools == [{"id": "p1", "namespace": "ns1", "epps": ["e1"]}]
    assert lists.pool_of('x{app_kubernetes_io_name="e1"}', pools) == "p1"


def test_dry_run_env_is_safe(tmp_path):
    env = lists.dry_run_env(tmp_path, base={
        "PATH": "/bin", "MY_ANTHROPIC_KEY": "x", "openai_base": "y",
        "PROM_TOKEN": "secret", "PROM_URL": "https://real.example"})
    # A4: vendor env vars pass through; the detectors no longer refuse them.
    assert env["MY_ANTHROPIC_KEY"] == "x" and env["openai_base"] == "y"
    assert "PROM_TOKEN" not in env
    assert env["PROM_URL"] == "http://127.0.0.1:9"
    assert env["PROM_TOKEN_FILE"] == "/nonexistent"
    assert env["PATH"] == "/bin"
    assert env["HOME"].startswith(str(tmp_path))


# --------------------------------------------------------------------------- #
# Building
# --------------------------------------------------------------------------- #

def test_build_from_canned_output(detectors, ws):
    built = lists._build(DAY, detectors, ws, dry=canned_dry())
    qs = built.questions
    assert all(q.kind == "instant" and q.time == MOMENT and q.start is None for q in qs)
    by_tool = {t: [q for q in qs if q.tool == t] for t in lists.TOOLS}
    # rule pack: 9 printed lines, the saturation query twice -> 8; the
    # downgrade saturation query equals it -> still 8.
    assert len(by_tool["rule_pack"]) == 8
    assert {q.pool for q in by_tool["rule_pack"] if q.query == "vector(1)"} == {CLUSTER}
    assert all(q.pool == "maple" for q in qs if q.query != "vector(1)")
    assert [q.label for q in by_tool["peer_group"]] == PEER_LABELS[:3]
    assert len(by_tool["headroom"]) == 4
    keys = [q.key() for q in qs]
    assert len(keys) == len(set(keys))


def test_downgrade_query_added_when_not_printed(detectors, ws):
    dry = canned_dry()
    dry["rule_pack"]["stdout"] = "# kv-utilization-cv (imbalance, lookback 7d)\n  value[v]: vector(2)\n"
    qs = lists._build(DAY, detectors, ws, dry=dry).questions
    down = [q for q in qs if q.label == "kv-utilization-cv/downgrade_saturation"]
    assert len(down) == 1 and "[7d:1m]" in down[0].query and "\n" not in down[0].query


def test_variables(detectors, ws):
    v = lists.variables(DAY, detectors, ws)
    assert v["moment"] == MOMENT
    assert v["window_id"] == "W24-20261117"
    assert v["cluster_yaml"] == str(ws / "cluster.yaml")
    assert v["rule_pack.$LOOKBACK"] == "1d"
    # Rendered by detectors.core.scope from cluster.yaml, per tool.
    assert v["rule_pack.$EPP_SELECTOR"] == EPP
    assert v["rule_pack.$VLLM_SELECTOR"] == NS
    assert v["peer_group.$LOOKBACK"] == "24h"
    assert v["headroom.$LOOKBACK"] == "24h"
    assert v["headroom.$DCGM_SELECTOR"] == 'exported_namespace="maple-serving"'
    # The Phase 0 keys keep their recorded values (one pool).
    assert v["rule_pack.namespace"] == "maple-serving"
    assert v["rule_pack.epp_scope"] == "maple-production-epp-v7"
    assert v["peer_group.{WIN}"] == "24h"
    assert v["peer_group.{NS}"] == NS
    assert v["peer_group.{EPP}"] == EPP
    assert v["headroom.epp_scope"] == EPP
    assert v["headroom.namespace_scope"] == NS
    assert not [k for k, val in v.items() if "$" in val]   # nothing left unfilled


TWO_POOLS = """\
cluster_id: two
pools:
  - {id: a, namespace: shared, server_label: {name: llm_d_ai_guide, value: a-guide}}
  - {id: b, namespace: shared, server_label: {name: llm_d_ai_guide, value: b-guide}}
epps:
  - {name: a-epp, pool: a, role: active}
"""


def test_variables_per_pool_with_several_pools(tmp_path, detectors):
    (tmp_path / "cluster.yaml").write_text(TWO_POOLS)
    helpers.write_test_facts(tmp_path)
    v = lists.variables(DAY, detectors, tmp_path)
    assert v["cluster_yaml"] == str(tmp_path / "cluster.yaml")
    assert v["peer_group.a.$VLLM_SELECTOR"] == 'namespace="shared", llm_d_ai_guide="a-guide"'
    assert v["peer_group.b.$VLLM_SELECTOR"] == 'namespace="shared", llm_d_ai_guide="b-guide"'
    assert v["rule_pack.a.$EPP_SELECTOR"] == 'app_kubernetes_io_name="a-epp"'
    assert v["headroom.b.$EPP_SELECTOR"].startswith("(not available: ")
    assert "rule_pack.namespace" not in v            # no single pool to name
    # Each pool's own cost model (step 8): its windows, per pool.
    assert v["headroom.a.windows.lookback_hours"] == v["headroom.b.windows.lookback_hours"] == "24"
    assert v["headroom.a.$LOOKBACK"] == "24h"


def test_cluster_file_is_the_workspaces_with_no_fallback(tmp_path):
    with pytest.raises(FileNotFoundError, match="pass the workspace"):
        lists.cluster_file(None)
    with pytest.raises(FileNotFoundError):
        lists.cluster_file(tmp_path)                    # no cluster.yaml there
    (tmp_path / "cluster.yaml").write_text(TWO_POOLS)
    assert lists.cluster_file(tmp_path) == tmp_path / "cluster.yaml"


def test_downgrade_rendered_per_pool_never_unfilled(tmp_path, detectors):
    (tmp_path / "cluster.yaml").write_text(TWO_POOLS)
    got = lists._rule_pack_downgrade(detectors, {"kv-utilization-cv": "7d"},
                                     tmp_path / "cluster.yaml")
    # pool b has no EPP: it cannot ask the EPP question, as the rule pack cannot.
    assert [(q.pool, q.label) for q in got] == [("a", "kv-utilization-cv/downgrade_saturation")]
    assert got[0].query == ('quantile_over_time(0.99, max( llm_d_epp_flow_control_pool_saturation{ '
                            'namespace="shared", app_kubernetes_io_name="a-epp", '
                            'stage="effective" } )[7d:1m] )')
    assert "$" not in got[0].query


def test_build_joins_pools_and_tags_each_pool(tmp_path, detectors):
    (tmp_path / "cluster.yaml").write_text(TWO_POOLS)
    a_q = 'count(vllm:x{namespace="shared", llm_d_ai_guide="a-guide"})'
    b_q = 'count(vllm:x{namespace="shared", llm_d_ai_guide="b-guide"})'
    ns_q = 'count(vllm:y{namespace="shared"})'
    dry = canned_dry()
    dry["rule_pack"] = {"cluster": str(tmp_path / "cluster.yaml"), "runs": [
        {"pool": "a", "stdout": f"# r (sanity, lookback 1d)\n  value[v]: {a_q}\n  value[w]: {ns_q}\n"},
        {"pool": "b", "stdout": f"# r (sanity, lookback 1d)\n  value[v]: {b_q}\n  value[w]: {ns_q}\n"}]}
    qs = [q for q in lists._build(DAY, detectors, tmp_path, dry=dry).questions
          if q.tool == "rule_pack" and not q.label.endswith("downgrade_saturation")]
    # ns_q is one text both pools ask: one question, under the first pool.
    assert [(q.query, q.pool) for q in qs] == [(a_q, "a"), (ns_q, "a"), (b_q, "b")]


def test_shared_traffic_questions_recorded_once_not_under_a_tool(detectors, ws):
    from detectors.core.traffic import traffic_questions
    shared = [q.query for q in traffic_questions(MOMENT)]
    assert len(shared) == 4         # traffic, EPP to pool, its ready_endpoints fallback, servers
    dry = canned_dry()
    for tool in ("peer_group", "headroom"):
        queries = (PEER_QUERIES if tool == "peer_group" else HEADROOM_QUERIES) + shared
        labels = (PEER_LABELS if tool == "peer_group" else HEADROOM_LABELS) + [
            f"traffic.{i}" for i in range(len(shared))]
        dry[tool] = {"stdout": numbered(queries), "sidecar": sidecar(labels, queries)}
    dry["rule_pack"]["stdout"] += "# traffic (sanity, lookback 1d)\n" + "".join(
        f"  value[t{i}]: {q}\n" for i, q in enumerate(shared))
    qs = lists._build(DAY, detectors, ws, dry=dry).questions
    texts = {lists.normalize(q.query) for q in qs}
    assert not texts & {lists.normalize(q) for q in shared}
    # ...and the recorder asks each of them once, as its own extra.
    from ascender.recorder.record import extra_questions
    extras = [lists.normalize(q.query) for q in extra_questions(DAY.isoformat())]
    for q in shared:
        assert extras.count(lists.normalize(q)) == 1


def test_config_files_and_missing(tmp_path, detectors, ws):
    files = lists.config_files(detectors, ws)
    assert any(p.name == "20-imbalance.yaml" for p in files)
    assert not any(p.name == "cost_model.yaml" for p in files)        # per pool since step 8
    assert files[-4:] == [ws / "cluster.yaml",
                          ws / "baselines" / "maple" / "rule-pack.yaml",
                          ws / "cost-models" / "maple.yaml",
                          ws / "rules" / "fitted.yaml"]
    with pytest.raises(FileNotFoundError):
        lists.config_files(detectors)                   # no workspace: no cluster.yaml
    (tmp_path / "cluster.yaml").write_text(TWO_POOLS)
    assert lists.config_files(detectors, tmp_path)[-1] == tmp_path / "cluster.yaml"
    assert lists._tool_of(tmp_path / "cluster.yaml", detectors) == ("cluster",
                                                                    Path("cluster.yaml"))
    helpers.write_test_facts(tmp_path)
    files = lists.config_files(detectors, tmp_path)
    assert tmp_path / "cost-models" / "a.yaml" in files and tmp_path / "rules" / "fitted.yaml" in files
    assert lists._tool_of(tmp_path / "cost-models" / "a.yaml", detectors) == (
        "cluster", Path("cost-models", "a.yaml"))
    assert lists._tool_of(ws / "cost-models" / "maple.yaml", detectors) == (
        "cluster", Path("cost-models", "maple.yaml"))
    assert lists._tool_of(detectors / "core" / "scope.py", detectors) == ("core",
                                                                         Path("scope.py"))
    core_traffic = [p for p in files if p.parent == detectors / "core" / "traffic"]
    assert [p.name for p in core_traffic] == ["__init__.py", "questions.py"]
    assert lists._tool_of(core_traffic[1], detectors) == ("core", Path("traffic", "questions.py"))
    (detectors / "peer_group" / "config" / "metrics.yaml").unlink()
    with pytest.raises(FileNotFoundError, match="config files missing"):
        lists.config_files(detectors, ws)


def test_write_snapshot_is_idempotent_and_keeps_extras(detectors, ws):
    qs = lists._build(DAY, detectors, ws, dry=canned_dry()).questions
    snap = lists.write_snapshot(DAY, ws, detectors, qs)
    extra = Question(tool="extra", label="x", query="sum(up)", kind="instant", time=MOMENT)
    with (snap / "questions.jsonl").open("a") as fh:
        fh.write(to_json(extra) + "\n")
    first = {p.relative_to(snap): p.read_bytes() for p in snap.rglob("*") if p.is_file()}
    lists.write_snapshot(DAY, ws, detectors, qs)
    second = {p.relative_to(snap): p.read_bytes() for p in snap.rglob("*") if p.is_file()}
    assert first == second
    lines = (snap / "questions.jsonl").read_text().splitlines()
    assert len(lines) == len(qs) + 1 and json.loads(lines[-1])["tool"] == "extra"
    assert (snap / "config-used" / "rule_pack" / "rules" / "20-imbalance.yaml").is_file()
    assert (snap / "config-used" / "headroom" / "opportunities" / "base.py").is_file()
    saved = (snap / "config-used" / "cluster" / "cluster.yaml").read_text()
    assert saved == lists.cluster_names_text(ws / "cluster.yaml")
    assert "maple-production-epp-v7" in saved and "prometheus" not in saved
    assert json.loads((snap / "variables.json").read_text())
    assert not [p for p in snap.iterdir() if p.name.startswith(".")]


def test_write_snapshot_keeps_the_pools_facts_byte_for_byte(detectors, ws):
    """Only cluster.yaml is rewritten (its prometheus block goes). The pools'
    facts are byte copies: their comments stay, and the saved cost model's
    sha256 is the cost_model_hash headroom records for the run."""
    import hashlib
    texts = {
        Path("rules/fitted.yaml"):
            "# a hand-made fitting\npools:\n  maple:\n    rules:\n"
            "      r:   {state: on,  levels: {warn_above: 0.01}}  # 1% is tight\n",
        Path("baselines/maple/rule-pack.yaml"):
            "# from an earlier tool\nrules:\n  r: {baseline: 0.5}   # measured Nov 12\n",
        Path("cost-models/maple.yaml"):
            "# provenance: an earlier tool\nwindows:\n  window_hours:   24\n  lookback_hours: 24\n",
    }
    for rel, text in texts.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text)
    qs = lists._build(DAY, detectors, ws, dry=canned_dry()).questions
    snap = lists.write_snapshot(DAY, ws, detectors, qs)
    saved = snap / "config-used" / "cluster"
    got = sorted(p.relative_to(saved) for p in saved.rglob("*") if p.is_file())
    assert got == sorted([Path("cluster.yaml"), *texts])
    for rel, text in texts.items():
        assert (saved / rel).read_text() == text, rel
    cost = (saved / "cost-models" / "maple.yaml").read_bytes()
    assert hashlib.sha256(cost).hexdigest() == hashlib.sha256(
        (ws / "cost-models" / "maple.yaml").read_bytes()).hexdigest()
    assert "prometheus" not in (saved / "cluster.yaml").read_text()


# --------------------------------------------------------------------------- #
# CLI and the real (offline) dry runs
# --------------------------------------------------------------------------- #

def test_cli_has_list_and_no_check_lists():
    """`record list` is there; the old compare with stored runs is gone."""
    with pytest.raises(SystemExit) as exc:
        cli.main(["record", "check-lists", "--day", "2026-11-17"])
    assert exc.value.code != 0
    with pytest.raises(SystemExit) as exc:
        cli.main(["record", "list", "--help"])
    assert exc.value.code == 0


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_real_dry_runs_offline():
    dry = lists.run_dry_runs(REAL, MOMENT, cluster_path=helpers.TEST_CLUSTER)
    for tool in lists.TOOLS:
        assert [r["pool"] for r in dry[tool]["runs"]] == ["maple"]
        assert dry[tool]["cluster"] == str(helpers.TEST_CLUSTER)
    rp = lists.parse_rule_pack(dry["rule_pack"]["stdout"])
    pg = lists.label_from_sidecar(lists.parse_numbered(dry["peer_group"]["stdout"]),
                                  dry["peer_group"]["sidecar"])
    hl = lists.label_from_sidecar(lists.parse_numbered(dry["headroom"]["stdout"]),
                                  dry["headroom"]["sidecar"])
    assert len(rp) > 50 and len(pg) > 20 and len(hl) > 50
    assert pg[0].label == "discovery.pods"
    assert hl[0].label == "T0_stale_endpoints"


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_the_list_holds_headrooms_later_steps_from_its_dry_run(tmp_path):
    """headroom's own dry run lists the later model steps and HL-003's
    fallback (detectors/headroom/dry_explore.py), so the day's list holds
    them with nothing but the dry runs."""
    ws = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, ws)
    (ws / "cluster-test.yaml").rename(ws / "cluster.yaml")
    built = lists._build(DAY, REAL, ws)
    labels = {q.label for q in built.questions if q.tool == "headroom"}
    later = {"Q3_mean_kv", "Q5_pool_saturation", "Q4_cv", "Q7_tokens_per_pod",
             "Q2_miss_by_reason", "Q7_override_share", "Q2_expired_by_pod",
             "Q6_total_requests", "F1_slow_request_fraction"}
    assert later <= labels


# --------------------------------------------------------------------------- #
# A namespace with two declared pools (review findings)
# --------------------------------------------------------------------------- #

SERVERS_TEXT = ('group by (pod) (last_over_time(vllm:kv_cache_usage_perc{namespace="ns", '
                'llm_d_ai_guide="g"}[1d]))')


def test_parse_rule_pack_keeps_the_server_name_question():
    text = ("# the pool's server names (asked once per run, before any rule; not a rule)\n"
            f"  servers[servers.pods]: {SERVERS_TEXT}\n" + RULE_PACK_OUT)
    qs = lists.parse_rule_pack(text)
    assert (qs[0].label, qs[0].query, qs[0].rule) == ("servers.pods", SERVERS_TEXT, None)


TWO_POOLS_ONE_NS = """\
cluster_id: maple
pools:
  - id: maple
    namespace: maple-serving
    server_label: {name: llm_d_ai_guide, value: maple-production}
  - id: mapleb
    namespace: maple-serving
    server_label: {name: llm_d_ai_guide, value: maple-b}
epps:
  - {name: maple-production-epp-v7, pool: maple, role: active, since: null}
  - {name: maple-b-epp, pool: mapleb, role: active, since: null}
"""


@pytest.fixture(scope="module")
def two_pool_list(tmp_path_factory):
    ws = tmp_path_factory.mktemp("two-pools")
    (ws / "cluster.yaml").write_text(TWO_POOLS_ONE_NS, encoding="utf-8")
    helpers.write_test_facts(ws)
    return lists._build(DAY, REAL, ws).questions


def test_shared_namespace_records_each_pools_server_name_question(two_pool_list):
    got = {(q.tool, q.pool, q.label): q.query for q in two_pool_list
           if q.label.startswith("servers.")}
    assert set(got) == {("rule_pack", "maple", "servers.pods"),
                        ("rule_pack", "mapleb", "servers.pods")}, got
    for pool, value in (("maple", "maple-production"), ("mapleb", "maple-b")):
        assert got[("rule_pack", pool, "servers.pods")] == (
            f'group by (pod) (last_over_time(vllm:kv_cache_usage_perc'
            f'{{namespace="maple-serving", llm_d_ai_guide="{value}"}}[1d]))'), pool


def test_declaring_a_second_pool_never_relabels_the_first(tmp_path):
    """Labels are unique per pool, so maple's questions keep their labels
    (and so their keys) when another pool is added to cluster.yaml."""
    import yaml
    real = yaml.safe_load(helpers.TEST_CLUSTER.read_text())
    one = tmp_path / "one"
    one.mkdir()
    (one / "cluster.yaml").write_text(yaml.safe_dump(real), encoding="utf-8")
    helpers.write_test_facts(one)
    two = tmp_path / "two"
    two.mkdir()
    doc = dict(real, pools=[*real["pools"], {"id": "oakwood",
                                             "namespace": "oakwood-50-230b-serving"}])
    (two / "cluster.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    helpers.write_test_facts(two)
    pid = real["pools"][0]["id"]
    alone = {(q.tool, q.label, q.query) for q in lists._build(DAY, REAL, one).questions}
    both = lists._build(DAY, REAL, two).questions
    first = {(q.tool, q.label, q.query) for q in both if q.pool in (pid, CLUSTER)}
    assert first == alone
    # Within one pool and tool, labels are still unique.
    for p in {q.pool for q in both}:
        for t in lists.TOOLS:
            labels = [q.label for q in both if q.pool == p and q.tool == t]
            assert len(labels) == len(set(labels)), (p, t)
    # Every question is still one key.
    keys = [q.key() for q in both]
    assert len(keys) == len(set(keys))


# --------------------------------------------------------------------------- #
# The list follows the day's traffic (decisions C2/C4; review findings)
# --------------------------------------------------------------------------- #

ONE_POOL = """\
cluster_id: c
prometheus: {url: "https://p.example.test", token_file: /nonexistent}
pools:
  - id: p
    namespace: ns
    server_label: {name: llm_d_ai_guide, value: p-ip}
epps:
  - {name: p-v1, pool: p, role: active}
  - {name: p-v0, pool: p, role: spare}
"""


def _traffic_day(ws, day, traffic, pools):
    """Saved replies to the shared traffic questions for `day`."""
    from detectors.core import replies as core_replies
    from detectors.core import traffic as core_traffic

    def vec(rows):
        return {"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": m, "value": [0, str(v)]} for m, v in rows]}}
    moment = lists.moment_for(day)
    t = vec([({"namespace": ns, "app_kubernetes_io_name": a}, v) for (ns, a), v in traffic.items()])
    pm = vec([({"namespace": ns, "app_kubernetes_io_name": a, "name": ip}, 1)
              for (ns, a), ip in pools.items()])
    out = []
    for q in core_traffic.traffic_questions(moment):
        body = t if q.query == core_traffic.TRAFFIC_QUERY else pm
        out.append(core_replies.Reply(question=q, captured_at=moment, ok=True, http_status=200,
                                      body=body))
    path = ws / "snapshots" / day.isoformat() / "replies" / "replies.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    core_replies.write_replies(path, out)


def _ws(tmp_path, text=ONE_POOL):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text(text, encoding="utf-8")
    helpers.write_test_facts(ws)          # the pool's facts beside cluster.yaml (step 8)
    return ws


def _effective(ws, day=DAY):
    import yaml as _yaml
    with lists.cluster_for_day(day, ws, REAL) as (path, info):
        return _yaml.safe_load(path.read_text()), path == ws / "cluster.yaml", info


def test_no_saved_traffic_means_cluster_yamls_epps(tmp_path):
    ws = _ws(tmp_path)
    doc, same, info = _effective(ws)
    assert same and "no saved traffic reply" in info["traffic"][CLUSTER]


def test_traffic_that_agrees_keeps_cluster_yaml(tmp_path):
    ws = _ws(tmp_path)
    _traffic_day(ws, DAY, {("ns", "p-v1"): 100.0, ("ns", "p-v0"): 0.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "p-v0"): "p-ip"})
    _doc, same, info = _effective(ws)
    assert same and info["traffic"] == {"p": "ok: p-v1"}


def test_a_rollout_to_an_undeclared_epp_is_what_the_list_asks(tmp_path):
    ws = _ws(tmp_path)
    _traffic_day(ws, DAY, {("ns", "p-v1"): 0.0, ("ns", "p-v2"): 900.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "p-v2"): "p-ip"})
    doc, same, info = _effective(ws)
    assert not same and info["traffic"] == {"p": "adapted: p-v2"}
    roles = {e["name"]: e["role"] for e in doc["epps"]}
    assert roles == {"p-v1": "spare", "p-v0": "spare", "p-v2": "active"}
    assert "prometheus" not in doc
    # The variables say which EPP the questions name, and why.
    v = lists.variables(DAY, REAL, ws)
    assert v["traffic.p"] == "adapted: p-v2"
    assert v["rule_pack.$EPP_ACTIVE"] == "p-v2" and v["cluster_yaml"] == str(ws / "cluster.yaml")


def test_a_split_asks_every_epp_in_use(tmp_path):
    ws = _ws(tmp_path)
    _traffic_day(ws, DAY, {("ns", "p-v1"): 500.0, ("ns", "p-v0"): 500.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "p-v0"): "p-ip"})
    doc, _same, info = _effective(ws)
    assert info["traffic"] == {"p": "mixed: p-v0, p-v1"}
    assert {e["name"] for e in doc["epps"] if e["role"] == "active"} == {"p-v0", "p-v1"}


def test_stopped_epp_rules_keep_cluster_yamls_epps(tmp_path):
    ws = _ws(tmp_path)
    _traffic_day(ws, DAY, {("ns", "p-v1"): 0.0, ("ns", "p-v0"): 0.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "p-v0"): "p-ip"})
    _doc, same, info = _effective(ws)
    assert same and info["traffic"]["p"].startswith("unknown: EPP rules stopped")


def test_an_undeclared_pool_beside_the_pool_gets_a_stand_in(tmp_path):
    ws = _ws(tmp_path)
    _traffic_day(ws, DAY, {("ns", "p-v1"): 900.0, ("ns", "q-epp"): 800.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "q-epp"): "q-ip"})
    doc, same, info = _effective(ws)
    assert not same and [p["id"] for p in doc["pools"]] == ["p", "undeclared-pool-1"]
    assert info["pool_ids"] == ["p"] and "q-ip" in info["traffic"]["p"]
    v = lists.variables(DAY, REAL, ws)
    assert v["rule_pack.$VLLM_SELECTOR"] == 'namespace="ns", llm_d_ai_guide="p-ip"'
    assert not [k for k in v if "undeclared-pool" in k]


def test_back_fill_uses_that_days_own_traffic(tmp_path):
    ws = _ws(tmp_path)
    earlier = date(2026, 11, 15)
    _traffic_day(ws, earlier, {("ns", "p-v0"): 900.0, ("ns", "p-v1"): 0.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "p-v0"): "p-ip"})
    _traffic_day(ws, DAY, {("ns", "p-v1"): 900.0, ("ns", "p-v0"): 0.0},
                 {("ns", "p-v1"): "p-ip", ("ns", "p-v0"): "p-ip"})
    assert _effective(ws, earlier)[2]["traffic"] == {"p": "adapted: p-v0"}
    assert _effective(ws, DAY)[2]["traffic"] == {"p": "ok: p-v1"}


# --------------------------------------------------------------------------- #
# A declared pool whose facts are missing (review finding)
# --------------------------------------------------------------------------- #

WITH_UNFITTED = """\
cluster_id: maple
pools:
  - id: maple
    namespace: maple-serving
  - id: flash
    namespace: maple-flash-serving
epps:
  - {name: maple-production-epp-v7, pool: maple, role: active, since: null}
  - {name: flash-epp, pool: flash, role: active, since: null}
"""


def _with_unfitted(ws: Path) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(WITH_UNFITTED, encoding="utf-8")
    helpers.write_test_facts(ws, ["maple"])           # flash has no facts yet
    return ws


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_an_unfitted_pool_is_left_out_and_the_fitted_one_is_listed(tmp_path):
    """One pool with no fitting must not take down the list for the others.
    It is left out, and the list says why."""
    ws = _with_unfitted(tmp_path)
    built = lists._build(DAY, REAL, ws)
    assert {q.pool for q in built.questions} - {CLUSTER} == {"maple"}
    assert not any("flash" in q.query for q in built.questions)
    assert set(built.unlisted) == {"flash"} and "is not fitted" in built.unlisted["flash"]
    v = lists.variables(DAY, REAL, ws)
    assert "is not fitted" in v["unlisted.flash"] and "rule_pack.$EPP_SELECTOR" in v


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_with_no_pool_left_to_list_the_list_is_empty_and_says_why(tmp_path):
    """Every pool is still onboarding, as on a new workspace before its first
    fit: the list is empty, each pool says why, and the day is still
    recorded (the first snapshot comes before any fit)."""
    ws = _with_unfitted(tmp_path / "ws")
    (ws / "rules" / "fitted.yaml").unlink()
    built = lists._build(DAY, REAL, ws)
    assert built.questions == []
    assert set(built.unlisted) == {"maple", "flash"}
    assert all("no rule fitting" in why for why in built.unlisted.values())


def _set_lookback(ws: Path, pid: str, value) -> None:
    """Set the pool's windows.lookback_hours: None as older cost drafts left
    it, or a value headroom refuses, by hand."""
    import yaml
    path = ws / "cost-models" / f"{pid}.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["windows"]["lookback_hours"] = value
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
@pytest.mark.parametrize("value,word", [(None, "is empty"),
                                        ("24h", "is '24h', not a whole number above 0")])
def test_a_broken_headroom_setting_leaves_its_pool_out_and_keeps_the_day_due(
        tmp_path, value, word):
    """Issue #10 and its review: headroom cannot run on it, so the pool is
    left out, naming the setting, and the other pools are listed. The file
    is broken, not a fact not there yet: the day stays due for the pool
    (lists.pools_left_out), and once the file is fixed the next build lists
    the pool again. Nothing stops on it (`_variables` once did: int("24h"))."""
    from ascender.recorder import daily
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text(WITH_UNFITTED, encoding="utf-8")
    helpers.write_test_facts(ws)
    _set_lookback(ws, "flash", value)
    built = lists._build(DAY, REAL, ws)
    assert {q.pool for q in built.questions} - {CLUSTER} == {"maple"}
    assert set(built.unlisted) == set(built.broken) == {"flash"}
    assert f"windows.lookback_hours {word} (headroom's standard: 24)" in built.broken["flash"]
    snap = lists.write_snapshot(DAY, ws, REAL, built=built)
    assert set(lists.pools_left_out(snap)) == {"flash"}
    v = json.loads((snap / "variables.json").read_text())
    assert "windows.lookback_hours" in v["unlisted.flash"]
    assert not any(k.startswith("headroom.flash.") for k in v)
    (snap / "manifest.json").write_text("{}")
    assert not daily.day_complete(ws, DAY, ["maple", "flash"])
    # Fixed by hand: the pool is listed again and its note goes.
    _set_lookback(ws, "flash", 24)
    snap = lists.write_snapshot(DAY, ws, REAL)
    assert lists.pools_left_out(snap) == {}
    assert "flash" in {q.pool for q in lists.build_questions(DAY, REAL, ws)}


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_the_only_pool_with_a_broken_headroom_setting_stops_the_build(tmp_path):
    """With no other pool to list, it is a broken facts file like any other:
    the build stops, so the day takes the fallback and stays due until it
    is fixed (`broken_facts`), and is never stored with no questions."""
    ws = _with_unfitted(tmp_path / "ws")
    _set_lookback(ws, "maple", None)
    with pytest.raises(RuntimeError, match="no declared pool can be listed") as exc:
        lists._build(DAY, REAL, ws)
    assert "windows.lookback_hours is empty" in str(exc.value)
    assert set(lists.broken_facts(ws, ["maple", "flash"])) == {"maple"}


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_variables_skip_a_pool_whose_dry_run_failed(tmp_path):
    """Review of #10: `_variables` reads nothing of a pool the build left
    out (its dry run failed), so a value there can never stop the day."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text(WITH_UNFITTED, encoding="utf-8")
    helpers.write_test_facts(ws)
    v = lists.variables(DAY, REAL, ws, left_out={"flash": "its dry run failed (made up)"})
    assert v["unlisted.flash"] == "its dry run failed (made up)"
    assert not any(k.startswith(("headroom.flash.", "rule_pack.flash.")) for k in v)
    assert v["headroom.windows.lookback_hours"] == "24"     # maple, the one pool left


def _two_pools(tmp_path) -> Path:
    """maple and flash, each with its facts."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text(WITH_UNFITTED, encoding="utf-8")
    helpers.write_test_facts(ws)
    return ws


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_a_pool_still_onboarding_is_left_out_but_never_holds_the_day(tmp_path):
    """A fact not there yet is not broken: no note holds the day due."""
    ws = _with_unfitted(tmp_path / "ws")
    built = lists._build(DAY, REAL, ws)
    assert set(built.unlisted) == {"flash"} and built.broken == {}
    snap = lists.write_snapshot(DAY, ws, REAL, built=built)
    assert lists.pools_left_out(snap) == {}
    assert not (snap / "not_collected.json").exists()


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_a_pool_whose_dry_run_failed_is_left_out_and_keeps_the_day_due(tmp_path):
    """Review of #10: any failed dry run asked nothing for its pool, though
    it should have, so the pool is noted and the day stays due for it."""
    import yaml
    ws = _two_pools(tmp_path)
    path = ws / "cost-models" / "flash.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    del doc["output"]                         # headroom: no key 'output.default_mode'
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    built = lists._build(DAY, REAL, ws)
    assert {q.pool for q in built.questions} - {CLUSTER} == {"maple"}
    assert set(built.unlisted) == set(built.broken) == {"flash"}
    assert built.broken["flash"].startswith("its dry run failed (")
    assert "output.default_mode" in built.broken["flash"]
    snap = lists.write_snapshot(DAY, ws, REAL, built=built)
    assert set(lists.pools_left_out(snap)) == {"flash"}
    v = json.loads((snap / "variables.json").read_text())
    assert v["unlisted.flash"].startswith("its dry run failed (")


@pytest.mark.parametrize("text,word", [
    ("windows: [unclosed\n", "does not load"),
    ("- a list\n", "is not a mapping"),
    (None, "windows.guard_window_days is missing"),
])
def test_a_cost_model_headroom_cannot_load_is_broken(tmp_path, text, word):
    """Review of #10: not only an empty setting. A cost model that does not
    load, is not a mapping, or has no such key stops headroom's dry run
    too, so it is broken (the day stays due), never a pool onboarding."""
    import yaml
    ws = _two_pools(tmp_path)
    path = ws / "cost-models" / "flash.yaml"
    if text is None:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        del doc["windows"]["guard_window_days"]
        text = yaml.safe_dump(doc, sort_keys=False)
    path.write_text(text, encoding="utf-8")
    for found in (lists.unfitted_pools(ws / "cluster.yaml", ["maple", "flash"]),
                  lists.broken_facts(ws, ["maple", "flash"])):
        assert set(found) == {"flash"} and word in found["flash"], found


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_variables_never_stop_on_a_setting_headroom_refuses(tmp_path, monkeypatch):
    """The last guard: were such a pool ever listed, `_variables` notes it
    as unlisted and goes on, never int("24h")."""
    ws = _two_pools(tmp_path)
    _set_lookback(ws, "flash", "24h")
    monkeypatch.setattr(lists, "unfitted_pools", lambda *a, **k: {})
    v = lists.variables(DAY, REAL, ws)
    assert "windows.lookback_hours is '24h'" in v["unlisted.flash"]
    assert v["unlisted.flash"].startswith("cost model: ")
    assert not any(k.startswith("headroom.flash.") for k in v)
    assert "headroom.maple.windows.lookback_hours" in v


def test_a_not_collected_file_that_is_not_a_list_is_an_error(tmp_path):
    """Never read as "nothing missing" (the day would count as complete),
    and never overwritten."""
    from ascender.snapshot import not_collected as nc
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "not_collected.json").write_text('{"what": "x"}\n')
    for call in (lambda: lists.pools_left_out(snap),
                 lambda: lists._set_pool_notes(snap, {"q": "broken"}),
                 lambda: nc.recorder_entries_only(snap)):
        with pytest.raises(ValueError, match="not a list"):
            call()
    assert (snap / "not_collected.json").read_text() == '{"what": "x"}\n'


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_a_fitted_yaml_with_no_entry_for_any_pool_yet_is_still_onboarding(tmp_path):
    ws = _with_unfitted(tmp_path / "ws")
    (ws / "rules" / "fitted.yaml").write_text("schema: fitted/1\npools: {}\n", encoding="utf-8")
    built = lists._build(DAY, REAL, ws)
    assert built.questions == [] and set(built.unlisted) == {"maple", "flash"}


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
@pytest.mark.parametrize("path,text", [
    ("rules/fitted.yaml", "pools: [unclosed\n"),             # not YAML
    ("rules/fitted.yaml", "schema: fitted/9\npools: {}\n"),   # the wrong shape
    ("baselines/maple/rule-pack.yaml", "schema: baselines/1\npool: flash\nrules: {}\n"),
])
def test_a_facts_file_that_does_not_load_is_not_taken_for_a_new_pool(tmp_path, path, text):
    """A hand edit gone wrong turns every pool unlistable. That is not a new
    workspace: the build stops, so the day takes the fallback and stays due
    until the file is fixed, and is never stored with no detector questions."""
    ws = _with_unfitted(tmp_path / "ws")
    if path.startswith("baselines"):
        (ws / "rules" / "fitted.yaml").unlink()
    (ws / path).write_text(text, encoding="utf-8")
    with pytest.raises(RuntimeError, match="no declared pool can be listed") as exc:
        lists._build(DAY, REAL, ws)
    assert "maple" in str(exc.value)
    assert not lists.broken_facts(ws, []) and lists.broken_facts(ws, ["maple"])


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_one_broken_approved_rule_no_longer_takes_every_pool_out(tmp_path):
    """Issue #414: every pool loads the workspace's approved rules, so one
    rule that fails the lint at run time once left every pool out of the
    day's list. Now only that rule asks nothing; both pools are listed, and
    the rule keeps no pool, and so not the day, due."""
    import yaml
    from detectors.core import facts as core_facts
    ws = _two_pools(tmp_path)
    pack = yaml.safe_load((REAL / "rule_pack" / "rules" / "30-waste.yaml")
                          .read_text(encoding="utf-8"))
    rule = dict(next(r for r in pack if r["id"] == "preemptions"))
    rule["id"] = "zz-broken-cluster-rule"
    rule["query"] = 'sum(increase(vllm:num_preemptions_total{namespace="zz-literal"}[1d]))'
    rule.pop("guards", None)
    approved = ws / core_facts.APPROVED_RULES_DIR
    approved.mkdir(parents=True)
    (approved / "zz-broken.yaml").write_text(yaml.safe_dump([rule]), encoding="utf-8")
    built = lists._build(DAY, REAL, ws)
    assert {q.pool for q in built.questions} - {CLUSTER} == {"maple", "flash"}
    assert not any("zz-literal" in q.query for q in built.questions)
    assert built.broken == {}
    snap = lists.write_snapshot(DAY, ws, REAL, built=built)
    assert lists.pools_left_out(snap) == {}


# --------------------------------------------------------------------------- #
# A dry run with nothing to ask (issue 415)
# --------------------------------------------------------------------------- #

def test_an_empty_list_is_taken_only_with_a_reason():
    why = "# nothing to ask: no rule runs for this pool (2 rules, each says why above)\n"
    assert lists.parse_rule_pack("# r (sanity, lookback 1d)\n  not run for this pool: off\n"
                                 + why) == []
    assert lists.parse_numbered(why) == []
    assert lists.nothing_to_ask(why).startswith("no rule runs for this pool")
    with pytest.raises(ValueError, match="no reason"):
        lists.parse_numbered("\n# 0 queries.\n")
    with pytest.raises(ValueError, match="no reason"):
        lists.parse_rule_pack("# r (sanity, lookback 1d)\n  not run for this pool: off\n")


def test_no_run_for_any_pool_is_not_canned_output():
    """headroom has no run on a day whose only listed pool is provisional:
    an empty `runs` is no run, never one run of empty canned text."""
    assert lists._runs({"runs": [], "stdout": ""}) == []
    assert lists._runs({"stdout": "x"}) == [{"pool": None, "stdout": "x", "sidecar": None}]


def _two_pool_dry(tmp_path, b_peer_stdout):
    (tmp_path / "cluster.yaml").write_text(TWO_POOLS)
    a_q = 'count(vllm:x{namespace="shared", llm_d_ai_guide="a-guide"})'
    b_q = 'count(vllm:x{namespace="shared", llm_d_ai_guide="b-guide"})'
    dry = canned_dry()
    dry["rule_pack"] = {"cluster": str(tmp_path / "cluster.yaml"), "runs": [
        {"pool": p, "stdout": f"# r (sanity, lookback 1d)\n  value[v]: {q}\n"}
        for p, q in (("a", a_q), ("b", b_q))]}
    dry["peer_group"] = {"runs": [
        {"pool": "a", "stdout": numbered([a_q + " > 0"]),
         "sidecar": sidecar(["pa"], [a_q + " > 0"])},
        {"pool": "b", "stdout": b_peer_stdout, "sidecar": []}]}
    dry["headroom"] = {"runs": []}
    return dry


def test_one_pools_empty_output_with_no_reason_leaves_only_that_pool_out(tmp_path, detectors):
    dry = _two_pool_dry(tmp_path, "")
    built = lists._build(DAY, detectors, tmp_path, dry=dry)
    assert {q.pool for q in built.questions} - {CLUSTER} == {"a"}
    assert set(built.broken) == set(built.unlisted) == {"b"}
    assert "peer_group" in built.broken["b"] and "no reason" in built.broken["b"]
    assert built.asked_nothing == {}


def test_one_pools_empty_output_with_a_reason_is_listed_and_says_why(tmp_path, detectors):
    dry = _two_pool_dry(tmp_path, "# nothing to ask: made up\n")
    built = lists._build(DAY, detectors, tmp_path, dry=dry)
    assert {q.pool for q in built.questions} - {CLUSTER} == {"a", "b"}
    assert built.broken == {} and built.unlisted == {}
    assert built.asked_nothing == {"b": {"peer_group": "made up"}}


def test_every_pools_output_failing_still_fails_the_list(tmp_path, detectors):
    dry = _two_pool_dry(tmp_path, "")
    dry["peer_group"]["runs"][0]["stdout"] = ""
    dry["peer_group"]["runs"][0]["sidecar"] = []
    with pytest.raises(ValueError, match="no reason"):
        lists._build(DAY, detectors, tmp_path, dry=dry)


@pytest.mark.skipif(not (REAL / "rule_pack").is_dir(), reason="no detectors copy")
def test_a_pool_with_every_rule_off_is_listed_with_the_reason(tmp_path):
    """The rule pack asks nothing and says why; peer group and headroom ask
    as usual, and the day is not held for the pool."""
    import yaml
    ws = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, ws)
    (ws / "cluster-test.yaml").rename(ws / "cluster.yaml")
    path = ws / "rules" / "fitted.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    rules = doc["pools"]["maple"]["rules"]
    for rid in rules:
        rules[rid] = {"state": "off", "why": "made up"}
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    built = lists._build(DAY, REAL, ws)
    tools = {q.tool for q in built.questions if q.pool == "maple"}
    assert {"peer_group", "headroom"} <= tools
    # Only the recorder's own extra (`_rule_pack_downgrade`) is left.
    assert all(q.label.endswith("/downgrade_saturation") for q in built.questions
               if q.tool == "rule_pack")
    assert built.broken == {} and built.unlisted == {}
    assert built.asked_nothing["maple"]["rule_pack"].startswith("no rule runs for this pool")
    snap = lists.write_snapshot(DAY, ws, REAL, built=built)
    assert lists.pools_left_out(snap) == {}
    # Kept beside the list, for the verdict and the map (issue #415).
    assert lists.pools_asked_nothing(snap) == built.asked_nothing


def test_which_tool_asked_nothing_is_kept_with_the_day_and_cleared_when_none(tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    assert lists.pools_asked_nothing(snap) == {}
    lists._set_asked_nothing(snap, {"a": {"rule_pack": "made up"}})
    assert lists.pools_asked_nothing(snap) == {"a": {"rule_pack": "made up"}}
    lists._set_asked_nothing(snap, {})
    assert not (snap / lists.ASKED_NOTHING).exists()


@pytest.mark.parametrize("text", ["[]", '{"a": "made up"}', '{"a": {"rule_pack": 3}}'])
def test_an_asked_nothing_file_of_the_wrong_shape_is_an_error_naming_it(tmp_path, text):
    (tmp_path / lists.ASKED_NOTHING).write_text(text)
    with pytest.raises(ValueError, match="asked_nothing.json"):
        lists.pools_asked_nothing(tmp_path)


def test_a_reused_list_drops_what_the_day_said_it_asked_nothing_for(tmp_path):
    ws = tmp_path / "ws"
    other = ws / "snapshots" / "2026-11-16"
    other.mkdir(parents=True)
    (other / "questions.jsonl").write_text("")
    snap = ws / "snapshots" / DAY.isoformat()
    snap.mkdir(parents=True)
    lists._set_asked_nothing(snap, {"a": {"rule_pack": "made up"}})
    assert lists.write_fallback_snapshot(DAY, ws, "made up") == "2026-11-16"
    assert lists.pools_asked_nothing(snap) == {}


def test_record_list_says_which_tool_asked_nothing_and_which_pool_is_left_out(
        tmp_path, monkeypatch, capsys):
    built = lists.Built(questions=[], unlisted={"b": "its peer_group question list did not "
                                                     "parse (made up)"},
                        asked_nothing={"a": {"rule_pack": "made up"}})
    monkeypatch.setattr(lists, "_build", lambda day, det, ws: built)
    monkeypatch.setattr(lists, "write_snapshot", lambda *a, **k: tmp_path)
    args = type("A", (), {"day": DAY, "workspace": str(tmp_path), "detectors": str(tmp_path)})
    assert lists._cmd_list(args) == 0
    out = capsys.readouterr().out
    assert "  a: rule_pack asks nothing: made up" in out
    assert "  b: not listed: its peer_group question list did not parse" in out
