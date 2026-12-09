"""Fixes from the second review of Phase 1 (steps 3-12), batch B.

Each test names the finding it covers. All offline: made-up cluster files,
made-up snapshots, fixtures, and a stand-in Prometheus.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from .conftest import (CLUSTER_PATH, CONFIG_PATH, RULES_DIR, TEST_BASELINES, TEST_CLUSTER,
                      TEST_FITTING, TEST_SCOPE, run_rules)
from .test_history import _rule, _run_line, _write_history
from .test_not_recorded import _keys, by_id
from .test_snapshot_mode import DAY, MOMENT, _run, no_network, write_snapshot  # noqa: F401
from .test_traffic import ONE_POOL, THREE_POOL_TRAFFIC, THREE_POOLS, Scenario, live  # noqa: F401

core_replies = run_rules.core_replies
#: The old router rule's ID ended so (an EPP version came before it).
ROUTER_SUFFIX = "-is-the-only-router"


# --------------------------------------------------------------------------- #
# Finding 1: a what-if run must never write over the day's real report
# --------------------------------------------------------------------------- #


def test_a_whatif_run_does_not_write_over_the_real_report(tmp_path, fixtures_dir, no_network):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    state, reports = tmp_path / "state", tmp_path / "reports"
    _run("--from-snapshot", str(snap), "--state", str(state), "--reports-dir", str(reports))
    real = reports / DAY / "verdicts.json"
    before = real.read_bytes()
    assert json.loads(before)["header"]["run_kind"] == "snapshot"

    _run("--from-snapshot", str(snap), "--run-kind", "whatif", "--only", "prom-reachable",
         "--state", str(state), "--reports-dir", str(reports))
    assert real.read_bytes() == before
    whatif = json.loads((reports / DAY / "whatif" / "verdicts.json").read_text())
    assert whatif["header"]["run_kind"] == "whatif" and whatif["counts"]["total"] == 1
    marker = json.loads((state / "last_run.json").read_text())
    assert marker["verdicts_path"] == str(real)


def test_a_whatif_run_refuses_an_out_path_that_holds_a_real_run(tmp_path, fixtures_dir,
                                                                no_network, capsys):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    out = tmp_path / "v.json"
    _run("--from-snapshot", str(snap), "--out", str(out), "--no-state")
    before = out.read_bytes()
    code = _run("--from-snapshot", str(snap), "--run-kind", "whatif", "--out", str(out),
                "--no-state")
    assert code == run_rules.EXIT_CONFIG
    assert "what-if" in capsys.readouterr().err
    assert out.read_bytes() == before
    # A what-if may write over an earlier what-if.
    other = tmp_path / "w.json"
    for _ in range(2):
        assert _run("--from-snapshot", str(snap), "--run-kind", "whatif", "--out", str(other),
                    "--no-state") != run_rules.EXIT_CONFIG


# --------------------------------------------------------------------------- #
# Finding 2: the old router rule is not a hand-kept gate any more
# --------------------------------------------------------------------------- #


def test_no_rule_requires_the_old_router_rule():
    """Phase 1 step 7: the EPP stop is decided by reading each question
    (the shared traffic check), not by a hand-kept requires list. Step 9
    deleted the old router rule."""
    rules = run_rules.load_rules(RULES_DIR)
    assert not [r.id for r in rules if r.id.endswith(ROUTER_SUFFIX)]
    for rule in rules:
        assert not [x for x in rule.requires if x.endswith(ROUTER_SUFFIX)], rule.id


def test_a_shared_namespace_pool_with_ok_traffic_runs_its_epp_rules(tmp_path, live):
    _code, doc, _sent = live(tmp_path, THREE_POOLS, THREE_POOL_TRAFFIC, pool="pa")
    assert doc["header"]["traffic"]["status"] == "ok"
    verdicts = by_id(doc)
    assert not [r for r in verdicts if r.endswith(ROUTER_SUFFIX)]
    gated = [r for r, v in verdicts.items()
             if (v.get("skipped_reason") or "").startswith("precondition_failed:")
             and ROUTER_SUFFIX in v["skipped_reason"]]
    assert gated == []
    for rid in ("prefix-gap-b-filtering-loss", "affinity-load-override-share",
                "request-outcome-waste", "kv-utilization-cv", "queue-size-cv",
                "running-requests-cv"):
        assert verdicts[rid]["verdict"] not in ("skipped", "stopped"), rid


# --------------------------------------------------------------------------- #
# Finding 4: a reply not recorded is never saved as a failed reply
# --------------------------------------------------------------------------- #


def test_recording_a_snapshot_run_keeps_a_missing_reply_missing(tmp_path, fixtures_dir,
                                                                no_network):
    keys = [k for k in _keys(fixtures_dir, 'llm_d_ai_role="prefill"', "kv_cache_usage_perc{")
            if k.replace(" ", "").startswith("count(vllm:")]
    snap = write_snapshot(tmp_path / DAY, fixtures_dir, drop=tuple(keys))
    rec = tmp_path / "rec" / "replies.jsonl"
    out = tmp_path / "v.json"
    _run("--from-snapshot", str(snap), "--out", str(out), "--no-state",
         "--record-replies", str(rec))
    assert by_id(json.loads(out.read_text()))["prefill-pod-scrape-coverage"]["verdict"] == \
        "not_recorded"
    lines = [json.loads(line) for line in rec.read_text().splitlines() if line]
    assert not any("reply not recorded" in (line.get("error") or "") for line in lines)

    # A snapshot made from that recording still says "not recorded".
    again = tmp_path / "again" / DAY
    (again / "replies").mkdir(parents=True)
    shutil.copy(rec, again / "replies" / "replies.jsonl")
    (again / "manifest.json").write_text(json.dumps({"moment": MOMENT, "snap_id": DAY}))
    out2 = tmp_path / "v2.json"
    _run("--from-snapshot", str(again), "--out", str(out2), "--no-state")
    v = by_id(json.loads(out2.read_text()))["prefill-pod-scrape-coverage"]
    assert v["verdict"] == "not_recorded", v.get("error")


# --------------------------------------------------------------------------- #
# Finding 5: a later run that could not judge never wipes out a judgement
# --------------------------------------------------------------------------- #


def test_a_later_unjudged_line_does_not_replace_a_judged_one(tmp_path):
    state = tmp_path / "state"
    live_line = _run_line(17, [_rule("r1", "warn", 20.0)], source="live", hour=23)
    snap_line = _run_line(17, [_rule("r1", "not_recorded", None)], source="snapshot", hour=23)
    live_line["run_kind"], snap_line["run_kind"] = "live", "snapshot"
    snap_line["run_id"] = "later"
    _write_history(state, runs=[live_line, snap_line])
    report = run_rules.build_history_report(
        state, today=datetime(2026, 11, 17, tzinfo=timezone.utc), days=1)
    row = next(r for r in report["rules"] if r["id"] == "r1")
    assert row["days_with_data"] == 1 and row["fired_days"] == 1
    assert row["not_judged_days"] == 0
    assert run_rules._signal_in_window(state, "r1", "W24-20261117") == "fired"


def test_a_day_with_only_unjudged_lines_is_not_judged(tmp_path):
    state = tmp_path / "state"
    _write_history(state, runs=[_run_line(17, [_rule("r1", "stopped", None)])])
    report = run_rules.build_history_report(
        state, today=datetime(2026, 11, 17, tzinfo=timezone.utc), days=1)
    row = next(r for r in report["rules"] if r["id"] == "r1")
    assert row["days_with_data"] == 0 and row["not_judged_days"] == 1


# --------------------------------------------------------------------------- #
# Finding 6: a shared-namespace pool's server question is listed and loud
# --------------------------------------------------------------------------- #

TWO_POOLS = """\
cluster_id: zz-cluster
pools:
  - id: pa
    namespace: zz-shared
    server_label: {name: llm_d_ai_guide, value: zz-pa-guide}
  - id: pb
    namespace: zz-shared
    server_label: {name: llm_d_ai_guide, value: zz-pb-guide}
epps:
  - {name: zz-pa-epp, pool: pa, role: active}
  - {name: zz-pb-epp, pool: pb, role: active}
"""


def _cluster(tmp_path: Path, text: str) -> Path:
    from .conftest import write_cluster
    return write_cluster(tmp_path / "cluster.yaml", text)


def test_the_dry_run_lists_the_server_question_of_a_shared_namespace_pool(tmp_path, capsys,
                                                                         clean_env):
    cluster = _cluster(tmp_path, TWO_POOLS)
    code = run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
                           "--cluster", str(cluster), "--pool", "pa", "--dry-run", "--no-state"])
    out = capsys.readouterr().out
    assert code == run_rules.EXIT_OK
    want = run_rules.render_names(
        run_rules.SERVER_PODS_TEMPLATE,
        run_rules.core_scope.pool_scope(run_rules.core_scope.load_cluster(cluster), "pa"))
    assert f"servers[{run_rules.SERVER_PODS_LABEL}]: {want}" in out
    # The GPU rules say their question waits for that reply.
    dcgm = out.split("# dcgm-available", 1)[1].split("\n# ", 1)[0]
    assert run_rules.SERVER_PODS_LABEL in dcgm


def test_a_missing_server_reply_makes_the_gpu_rules_not_recorded(tmp_path, no_network):
    cluster = _cluster(tmp_path, TWO_POOLS)
    snap = tmp_path / DAY
    (snap / "replies").mkdir(parents=True)
    core_replies.write_replies(snap / "replies" / "replies.jsonl", [core_replies.Reply(
        question=core_replies.Question(tool="extra", label="_buildinfo", query=""),
        captured_at="2026-11-20T10:00:00Z", ok=True, http_status=200,
        body={"status": "success", "data": {"version": "x"}})])
    (snap / "manifest.json").write_text(json.dumps({"moment": MOMENT, "snap_id": DAY}))
    out = tmp_path / "v.json"
    run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
                    "--cluster", str(cluster), "--pool", "pa", "--from-snapshot", str(snap),
                    "--out", str(out), "--no-state"])
    doc = json.loads(out.read_text())
    assert any(i["label"] == run_rules.SERVER_PODS_LABEL for i in doc["replies_not_recorded"])
    for rid in ("dcgm-available", "gpu-util-spread-dcgm"):
        v = by_id(doc)[rid]
        assert v["verdict"] == "not_recorded", (rid, v["verdict"], v.get("skipped_reason"))
        assert v["replies_not_recorded"] == [run_rules.SERVER_PODS_LABEL], rid


# --------------------------------------------------------------------------- #
# Finding 7: no rule may pick an EPP (or a server) by name, in any metric
# --------------------------------------------------------------------------- #

PICKS = [
    'sum(affinity_filter_decisions_total{$NAMESPACE_SELECTOR, pod=~".*-epp-v7-.*"})',
    'sum(rate(some_counter_total{$NAMESPACE_SELECTOR, app="maple-production-epp-v7"}[5m]))',
    'sum(process_cpu_seconds_total{$NAMESPACE_SELECTOR, container=~"epp"})',
    'max(vllm:num_requests_running{$VLLM_SELECTOR, pod="some-server-0"})',
]


@pytest.mark.parametrize("query", PICKS)
@pytest.mark.parametrize("with_cluster", [True, False])
def test_a_rule_that_picks_a_workload_by_name_is_refused(query, with_cluster):
    rule = run_rules.build_rule_template(
        {"id": "pick", "title": "t", "family": "sanity", "unit": "count",
         "confidence": "high", "explain": "v {value}", "query": query}, "x.yaml")
    errors, _ = run_rules.lint_rules([rule], cluster=TEST_CLUSTER if with_cluster else None)
    assert any("pick" in e and "by name" in e for e in errors), errors


def test_the_shipped_pack_still_lints_clean():
    errors, _ = run_rules.lint_rules(run_rules.load_rules(RULES_DIR), cluster=TEST_CLUSTER)
    assert errors == []


# --------------------------------------------------------------------------- #
# Finding 8: history never adds up two pools
# --------------------------------------------------------------------------- #


def _pool_line(pool: str, verdict: str) -> dict:
    line = _run_line(17, [_rule("r1", verdict, 20.0)], hour=23)
    line.update(pool_id=pool, cluster_id="zz-cluster", run_kind="live", run_id=f"run-{pool}")
    return line


def test_history_keeps_each_pool_apart(tmp_path):
    state = tmp_path / "state"
    _write_history(state, runs=[_pool_line("pa", "warn"), _pool_line("pb", "ok")])
    today = datetime(2026, 11, 17, tzinfo=timezone.utc)
    for pool, fired in (("pa", 1), ("pb", 0)):
        report = run_rules.build_history_report(state, today=today, days=1, pool_id=pool)
        row = next(r for r in report["rules"] if r["id"] == "r1")
        assert row["days_with_data"] == 1 and row["fired_days"] == fired, pool
        assert report["period"]["other_pool_runs_skipped"] == 1
        assert report["pool_id"] == pool
    with pytest.raises(run_rules.HistoryError, match="pa, pb"):
        run_rules.build_history_report(state, today=today, days=1)
    assert run_rules._signal_in_window(state, "r1", "W24-20261117", pool_id="pb") == "ok"
    assert run_rules._latest_fired_window(state, "r1", pool_id="pb") is None
    assert run_rules._latest_fired_window(state, "r1", pool_id="pa") == "W24-20261117"


def test_history_cli_takes_the_pool(tmp_path, capsys):
    state = tmp_path / "state"
    _write_history(state, runs=[_pool_line("pa", "warn"), _pool_line("pb", "ok")])
    cluster = _cluster(tmp_path, TWO_POOLS)
    base = ["--rules-dir", str(RULES_DIR), "--state", str(state), "--cluster", str(cluster)]
    code = run_rules.main(["history", *base, "--pool", "pb", "--today", "2026-11-17",
                           "--days", "1", "--json"])
    assert code == run_rules.EXIT_OK
    assert json.loads(capsys.readouterr().out)["pool_id"] == "pb"
    assert run_rules.main(["history", "--rules-dir", str(RULES_DIR), "--state", str(state),
                           "--today", "2026-11-17", "--days", "1"]) == run_rules.EXIT_STATE
    assert "pa, pb" in capsys.readouterr().err
    # A label names its pool, and is looked up in that pool's lines only.
    assert run_rules.main(["label", *base, "--pool", "pa", "r1", "acted"]) == run_rules.EXIT_OK
    labels = (state / "history" / "labels.jsonl").read_text().splitlines()
    assert json.loads(labels[-1])["pool_id"] == "pa"
    assert run_rules.main(["label", *base, "--pool", "pb", "r1", "acted"]) == run_rules.EXIT_CONFIG


# --------------------------------------------------------------------------- #
# Finding 9: a stopped rule's dependents are skipped, checked on a dependent
# --------------------------------------------------------------------------- #

GATE_RULES = """\
- id: zz-epp-gate
  title: "EPP gate"
  family: sanity
  query: 'max(llm_d_epp_ready_endpoints{$NAMESPACE_SELECTOR, $EPP_SELECTOR})'
  unit: count
  confidence: high
  explain: "gate {value}"
- id: zz-after-gate
  title: "Runs after the gate"
  family: sanity
  query: 'count(up{$NAMESPACE_SELECTOR})'
  unit: count
  confidence: high
  requires: [zz-epp-gate]
  explain: "after {value}"
"""


def test_a_stopped_rule_leaves_a_dependent_that_could_run_skipped(tmp_path, monkeypatch, live):
    rules = tmp_path / "pack-rules"  # not the workspace's rules/ (fitted.yaml)
    rules.mkdir()
    (rules / "00-x.yaml").write_text(GATE_RULES, encoding="utf-8")
    monkeypatch.setattr("detectors.rule_pack.tests.test_traffic.RULES_DIR", rules)
    _code, doc, _sent = live(tmp_path, ONE_POOL, Scenario([("zz-ns", "zz-epp-v1", "zz-ip", 0.0)]))
    verdicts = by_id(doc)
    assert verdicts["zz-epp-gate"]["verdict"] == "stopped"
    after = verdicts["zz-after-gate"]
    assert after["verdict"] == "skipped"
    assert after["skipped_reason"] == "precondition_failed:zz-epp-gate"


# --------------------------------------------------------------------------- #
# Finding 10: a pool's output carries its own facts, never another pool's
# --------------------------------------------------------------------------- #

MODELS = """\
cluster_id: zz-cluster
pools:
  - id: pa
    namespace: zz-a
    model: zz-org/model-a
  - id: pb
    namespace: zz-b
epps:
  - {name: zz-a-epp, pool: pa, role: active}
  - {name: zz-b-v1, pool: pb, role: active}
  - {name: zz-b-v0, pool: pb, role: spare}
  - {name: zz-b-old, pool: pb, role: retired}
"""


def test_each_pool_reports_its_own_model(tmp_path, live):
    scenario = Scenario([("zz-a", "zz-a-epp", "zz-a-ip", 10.0), ("zz-b", "zz-b-v1", "zz-b-ip", 10.0)])
    _c, doc_a, _s = live(tmp_path, MODELS, scenario, pool="pa")
    _c, doc_b, _s = live(tmp_path, MODELS, scenario, pool="pb")
    assert doc_a["run"]["cluster"]["model"] == "zz-org/model-a"
    assert doc_b["run"]["cluster"]["model"] is None  # pb declares none: never another pool's


def test_epp_role_keys_in_baselines_come_from_cluster_yaml_roles():
    """No shipped rule uses these keys since the old router rule was deleted
    (Phase 1 step 9), but the baselines file may: `$EPP_ACTIVE` and
    `_other_declared_epps` stand for the pool's EPPs by cluster.yaml's roles."""
    import dataclasses
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(RULES_DIR.glob("*.yaml")))
    assert not any(e.name in text for e in TEST_CLUSTER.epps)
    cluster = run_rules.core_scope.cluster_from_dict(__import__("yaml").safe_load(MODELS))
    scope = run_rules.core_scope.pool_scope(cluster, "pb")
    template = next(r for r in run_rules.load_rules(RULES_DIR) if r.id == "cached-by-source-tier-mix")
    template = dataclasses.replace(
        run_rules.fit_rule(template, TEST_FITTING, TEST_BASELINES),
        by_label="app_kubernetes_io_name",
        baseline_by_label={"$EPP_ACTIVE": 100.0, "_other_declared_epps": 0.0})
    bound = run_rules.bind_rule(template, scope, other_epps=run_rules.other_epps(cluster, scope))
    assert bound.baseline_by_label == {"zz-b-v1": 100.0, "zz-b-v0": 0.0, "zz-b-old": 0.0}
    real = run_rules.bind_rule(template, TEST_SCOPE,
                               other_epps=run_rules.other_epps(TEST_CLUSTER, TEST_SCOPE))
    assert real.baseline_by_label == {e.name: (100.0 if e.role == "active" else 0.0)
                                      for e in TEST_CLUSTER.epps}


def test_epp_active_baseline_goes_to_the_primary_when_several_epps_are_measured():
    """Every EPP with traffic is measured (backlog item 3): a 95/5 day has
    two EPPs in use. The hand-written $EPP_ACTIVE baseline is the main
    router's (the traffic check's primary_epp); the other has none. With no
    primary (a split), none has one, as before."""
    import dataclasses
    cluster = run_rules.core_scope.cluster_from_dict(__import__("yaml").safe_load(MODELS))
    template = next(r for r in run_rules.load_rules(RULES_DIR) if r.id == "cached-by-source-tier-mix")
    template = dataclasses.replace(
        run_rules.fit_rule(template, TEST_FITTING, TEST_BASELINES),
        by_label="app_kubernetes_io_name", baseline_by_label={"$EPP_ACTIVE": 100.0})
    block = {"epps": ["zz-b-v0", "zz-b-v1"], "primary_epp": "zz-b-v1"}
    scope = run_rules.core_scope.pool_scope(cluster, "pb", traffic=block)
    bound = run_rules.bind_rule(template, scope)
    assert bound.baseline_by_label == {"zz-b-v1": 100.0, "zz-b-v0": None}
    split = run_rules.core_scope.pool_scope(cluster, "pb", traffic=dict(block, primary_epp=None))
    assert run_rules.bind_rule(template, split).baseline_by_label == {"zz-b-v0": None,
                                                                      "zz-b-v1": None}
