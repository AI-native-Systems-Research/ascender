"""Phase 8: onboarding one pool from stored snapshots, offline. Discovery
tells live from stuck at zero; the fit follows the library; the draft loads
like a real fit; nothing in use is written."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ascender.rules import discover, library, onboard
from detectors.core import facts, scope
from detectors.rule_pack import run_rules

import phase8_fakes as f8

DAYS = f8.days(3)
#: maple's metrics on every day: what each is, per pool.
LIVE = {
    "vllm:kv_cache_usage_perc": {"maple": "gauge", "oak": "gauge", "elm": "zero"},
    "vllm:num_preemptions_total": {"maple": "zero"},
    "vllm:estimated_flops_per_gpu_total": {"maple": "zero"},
    "vllm:prefix_cache_hits_total": {"maple": "live"},
    "vllm:prefix_cache_queries_total": {"maple": "zero"},
    "vllm:e2e_request_latency_seconds_bucket": {"maple": "live"},
    "vllm:e2e_request_latency_seconds_count": {"maple": "live"},
    "llm_d_epp_request_total": {"maple": "live"},
    "llm_d_epp_request_error_total": {"maple": "zero"},
    "vllm:corrupted_requests_total": {"maple": "flat"},
    "DCGM_FI_DEV_GPU_UTIL": {"maple": "gauge"},
}


@pytest.fixture()
def ws(tmp_path):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    for d in DAYS:
        f8.write_day(w, d, LIVE, counted=names)
    return w


def _fit(ws, pool="maple"):
    res = onboard.onboard(ws, pool, workers=1)
    doc = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))
    return res, doc["pools"][pool]["rules"]


def test_discovery_tells_live_from_stuck_at_zero_and_missing(ws):
    c = scope.load_cluster(ws / "cluster.yaml")
    cen = discover.metric_census(ws, c, "maple", days=DAYS, workers=1,
                                 names=[*LIVE, "llm_d_epp_request_slo_violation_total",
                                        "vllm:made_up_total"])
    st = {n: m["status"] for n, m in cen["metrics"].items()}
    assert st["vllm:prefix_cache_hits_total"] == "live"
    assert st["vllm:num_preemptions_total"] == "zero"
    assert st["vllm:corrupted_requests_total"] == "flat"
    assert st["llm_d_epp_request_slo_violation_total"] == "absent"   # counted, no row
    assert st["vllm:made_up_total"] == "not_checked"                 # never asked about
    assert cen["metrics"]["vllm:prefix_cache_hits_total"]["live_days"] == 3


def test_a_shared_namespace_is_split_by_the_server_label(ws):
    c = scope.load_cluster(ws / "cluster.yaml")
    st = {p: discover.metric_census(ws, c, p, days=DAYS, names=["vllm:kv_cache_usage_perc"],
                                    workers=1)["metrics"]["vllm:kv_cache_usage_perc"]["status"]
          for p in ("oak", "elm")}
    assert st == {"oak": "live", "elm": "zero"}


def test_epp_metrics_are_read_only_for_the_epps_in_use(tmp_path):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    spare = f8.labels_for("llm_d_epp_request_total", "maple", 0, epp="maple-epp-v1")
    f8.write_day(w, DAYS[0], {"llm_d_epp_request_total": {
        "maple": [("zero", None), ("live", {"app_kubernetes_io_name": "maple-epp-v1",
                                            "pod": spare["pod"]})]}})
    c = scope.load_cluster(w / "cluster.yaml")
    m = discover.metric_census(w, c, "maple", days=DAYS[:1], names=["llm_d_epp_request_total"],
                               workers=1)["metrics"]["llm_d_epp_request_total"]
    assert m["status"] == "zero" and m["series"] == 1


def test_the_fit_follows_the_library(ws):
    res, fit = _fit(ws)
    # live: on, with levels worked out from cluster.yaml's expected pods
    assert fit["prefill-pod-scrape-coverage"]["state"] == "on"
    assert fit["prefill-pod-scrape-coverage"]["levels"] == {"warn_below": 2, "crit_below": 2}
    assert fit["epp-ready-endpoints"]["state"] == "off"          # no ready-endpoint series
    # stuck at zero where zero is healthy: on
    assert fit["preemptions"]["state"] == "on"
    assert "healthy value" in fit["preemptions"]["why"]
    # stuck at zero, and the rule exists to say so: on, a standing check
    assert fit["mfu-metrics-structurally-dead"]["state"] == "on"
    assert "standing check" in fit["mfu-metrics-structurally-dead"]["why"]
    # stuck at zero where the number would mean nothing: blind
    assert fit["vllm-prefix-cache-hit-rate"]["state"] == "blind"
    # missing, and the rule reports the absence: on; missing otherwise: off
    assert fit["latency-predictor-absent"]["state"] == "on"
    assert fit["request-outcome-waste"]["state"] == "on"
    assert fit["nixl-failed-transfers"]["state"] == "off"
    # zero errors is fine, zero requests would not be
    assert fit["request-error-rate-fallback"]["state"] == "on"
    # a never-moving counter where zero is healthy: on
    assert fit["corrupted-requests"]["state"] == "on"


def test_levels_sized_for_another_fleet_are_kept_and_flagged(ws):
    res, fit = _fit(ws)
    assert fit["nixl-kv-expired-reqs"]["levels"]["crit_above"] == 500
    assert "set for a pool of 40 servers" in fit["nixl-kv-expired-reqs"]["threshold_note"]
    assert any("dcgm-available: warn_below needs gpu_series" not in x for x in res.needs_a_look)
    assert any(x.startswith("nixl-kv-expired-reqs: levels sized for 40") for x in res.needs_a_look)


def test_the_draft_loads_like_a_real_fit_and_nothing_in_use_is_written(ws):
    before = f8.tree(ws)
    res, _fit_ = _fit(ws)
    doc = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))
    pf = facts.fitting_from_dict(doc, "maple", "draft")
    assert len(pf.rules) == len(library.load().rules)
    assert not (ws / "rules" / "fitted.yaml").exists()
    after = f8.tree(ws)
    new = sorted(set(after) - set(before))
    assert all(p.startswith("rules/drafts/onboard-maple-") for p in new), new
    assert all(before[p] == after[p] for p in before)


def test_running_twice_writes_the_same_bytes(ws):
    first = _fit(ws)[0]
    one = f8.tree(first.folder)
    second = _fit(ws)[0]
    assert second.changed is False and f8.tree(second.folder) == one


def test_from_scratch_it_needs_no_current_fit_and_then_shows_the_difference(ws):
    res, fit = _fit(ws)
    assert res.diff and all(v == {"only_in": "draft"} for v in res.diff.values())
    current = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))
    current["pools"]["maple"]["rules"]["preemptions"]["state"] = "off"
    current["pools"]["maple"]["rules"]["preemptions"]["levels"] = {}
    current["pools"]["maple"]["rules"]["prom-reachable"]["levels"] = {"expect_nonzero": True}
    (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(current), encoding="utf-8")
    res2, _ = _fit(ws)
    assert res2.diff == {"preemptions": {"state": ["off", "on"],
                                         "levels": [{}, fit["preemptions"]["levels"]]}}
    assert "preemptions: state off -> on" in res2.report.read_text(encoding="utf-8")


def test_the_objective_review_names_goals_and_a_looser_level(ws):
    res, _ = _fit(ws)
    report = res.report.read_text(encoding="utf-8")
    assert "objective.yaml is 'draft', not confirmed" in report
    assert "request-error-rate-fallback warns only above 0.005" in report
    assert "goal e2e-p95 (latency, priority 2): rules that read its metric: " \
           "e2e-latency-under-10s-fraction" in report
    assert "goal prefill-waste: no rule reads its metric" in report


def test_pools_are_listed_and_undeclared_ones_need_a_go(ws):
    c = scope.load_cluster(ws / "cluster.yaml")
    doc = discover.pool_census(ws, c, DAYS[-1])
    by = {p["inference_pool"]: p for p in doc["pools"]}
    assert by["maple-pool"]["declared_as"] == "maple"
    assert by["maple-pool"]["active_epp"] == "maple-epp-v2"
    assert [e["role"] for e in by["maple-pool"]["epps"]] == ["spare", "active"]
    assert by["oak-pool"]["server_label"] == {"name": "llm_d_ai_guide", "value": "oak-guide"}
    assert by["oak-pool"]["server_label_how"] == "declared in cluster.yaml"
    assert by["oak-pool"]["servers"] == 2
    assert by["new-pool"]["declared_as"] is None
    assert "needs your go (A6)" in by["new-pool"]["advice"]
    assert doc["namespaces"] == ["maple-serving", "new-serving", "shared-serving"]


def test_a_missing_cluster_wide_reply_is_said_not_guessed(ws):
    snap = ws / "snapshots" / DAYS[-1]
    f8.write_cluster_replies(snap, DAYS[-1], {"traffic": f8.default_cluster_rows()["traffic"]})
    c = scope.load_cluster(ws / "cluster.yaml")
    doc = discover.pool_census(ws, c, DAYS[-1])
    assert any(p.startswith("epp_pools: reply not recorded") for p in doc["problems"])
    assert any(p.startswith("servers: reply not recorded") for p in doc["problems"])


def test_an_undeclared_pool_is_refused(ws):
    with pytest.raises(onboard.OnboardError, match="not in cluster.yaml"):
        onboard.onboard(ws, "birch", workers=1)


def test_refit_is_the_same_call_for_a_change_signal():
    assert onboard.refit is onboard.onboard


def test_onboarding_can_be_called_from_the_tick():
    """A change signal (Phase 5) may call onboard() inside the tick, so its
    code starts no program and names no go, launch or GitHub."""
    import test_phase3_tick_safety as ts
    mods = ts.closure("ascender.rules.onboard")
    assert "ascender.rules.onboard" in mods and "ascender.rules.promlocal" not in mods
    ts.test_only_the_pinned_files_start_programs(mods)
    ts.test_no_tick_code_names_a_go_a_launch_a_capture_or_github(mods)
    ts.test_the_tick_imports_nothing_outside_this_repo_but_the_standard_library(mods)


def test_a_goal_is_read_by_rules_that_need_its_histogram_not_by_context(tmp_path):
    (tmp_path / "objective.yaml").write_text(yaml.safe_dump({
        "status": "draft", "pools": {"maple": {
            "priorities": ["reliability", "latency"],
            "goals": [
                {"id": "ttft-p95", "metric": "vllm_time_to_first_token_seconds (role prefill)",
                 "target": "< 5 s", "priority": 1},
                {"id": "e2e-p50", "metric": "vllm_e2e_request_latency_seconds (role decode)",
                 "target": "< 5 s", "priority": 2},
                {"id": "e2e-bucket", "metric": "vllm:e2e_request_latency_seconds_bucket",
                 "target": "< 5 s", "priority": 3}]}}}))
    review = onboard.review_objective(tmp_path, "maple", library.load(), {})
    goals = {g["id"]: g for g in review["goals"]}
    for gid in ("e2e-p50", "e2e-bucket"):
        assert "e2e-latency-under-10s-fraction" in goals[gid]["rules_reading_its_metric"], gid
    # that rule only shows the TTFT histogram as context: it does not read the goal
    assert "e2e-latency-under-10s-fraction" not in goals["ttft-p95"]["rules_reading_its_metric"]
    assert "e2e-latency-under-10s-fraction" in goals["ttft-p95"]["rules_with_it_as_context"]
    assert any(n.startswith("goal ttft-p95: no rule reads its metric") and "context" in n
               for n in review["notes"])


#: The rules whose library levels are sized from the pool's prefill servers.
PREFILL_SIZED = ("prefill-pod-scrape-coverage", "kv-block-histograms-prefill-only")
PACK = Path(run_rules.__file__).resolve().parent / "rules"
#: Rules whose library default has a note and no threshold source: the note
#: says why there are no alert levels, and stays.
NOTE_ONLY = ("latency-predictor-absent", "gpu-miss-reason-shares", "cached-by-source-tier-mix")


def _no_prefill_role(ws):
    doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    pool = next(p for p in doc["pools"] if p["id"] == "maple")
    pool["expected_pods"] = {"decode": 2}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _lints(fitting):
    """The pack's lint on the pool's fit, with an entry that does not lint
    counted as an error too. Since issue #13 such an entry stops only its
    rule (`bad_fit_entry`) and the pass stays ok, but these tests ask whether
    the fit is clean, so a stopped entry still fails them."""
    pb = facts.baselines_from_dict({"schema": facts.BASELINES_SCHEMA, "pool": "maple",
                                    "rules": {}}, "maple")
    out = run_rules._lint_pass(PACK, fitting=fitting, baselines=pb)
    bad = [f"{r.id}: {r.fit_reason}" for r in out["fitted"]
           if r.fit_code == run_rules.STOP_BAD_FIT_ENTRY]
    return dict(out, ok=out["ok"] and not bad, errors=[*out["errors"], *bad])


def test_a_pool_with_no_prefill_role_fits_the_prefill_only_rules_off(ws):
    # issue #14: an aggregated pool (expected_pods with no prefill role) has
    # zero prefill pods, a fact, not a question. The prefill-only rules are
    # fitted off with the reason, and "needs a look" does not ask the owner
    # for expected.prefill. The fit must also keep passing the pack's lint
    # (issue #4): no threshold source for levels that resolve to nothing.
    _no_prefill_role(ws)
    res, fit = _fit(ws)
    draft = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))
    out = _lints(facts.fitting_from_dict(draft, "maple", "draft"))
    assert out["ok"], out["errors"]
    for rid in PREFILL_SIZED:
        assert fit[rid]["state"] == "off", rid
        assert fit[rid]["levels"] == {}, rid
        assert "no prefill role" in fit[rid]["why"], rid
        assert "threshold_source" not in fit[rid], rid
        assert "threshold_note" not in fit[rid], rid
        assert not any(x.startswith(f"{rid}: ") for x in res.needs_a_look), rid
    assert not any("needs expected.prefill" in x for x in res.needs_a_look)
    lib = library.load()
    for rid in NOTE_ONLY:
        assert not lib.rules[rid].default.threshold_source, rid
        assert fit[rid]["threshold_note"] == lib.rules[rid].default.note, rid


def test_a_pool_with_no_expected_pods_at_all_keeps_asking_the_owner(ws):
    # issue #14: with no expected_pods in cluster.yaml the counts are unknown,
    # not zero, so the prefill-only rules stay on with levels that resolve to
    # nothing, and "needs a look" still asks the owner for them (issue #4's
    # behaviour, unchanged)
    doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    pool = next(p for p in doc["pools"] if p["id"] == "maple")
    del pool["expected_pods"]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    res, fit = _fit(ws)
    assert fit["prefill-pod-scrape-coverage"]["state"] == "on"
    for rid in PREFILL_SIZED:
        assert "no prefill role" not in fit[rid]["why"], rid
        assert fit[rid]["levels"] == {}, rid
        assert "threshold_source" not in fit[rid], rid
        assert any(x.startswith(f"{rid}: ") and "needs expected.prefill" in x
                   for x in res.needs_a_look), rid


def test_a_prefill_only_pool_fits_the_decode_rule_off(ws):
    # issue #14, the mirror case: a pool with no decode role has zero decode
    # pods, so decode-pod-scrape-coverage is off with the reason, not a
    # question for the owner
    doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    pool = next(p for p in doc["pools"] if p["id"] == "maple")
    pool["expected_pods"] = {"prefill": 2}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    res, fit = _fit(ws)
    rid = "decode-pod-scrape-coverage"
    assert fit[rid]["state"] == "off"
    assert fit[rid]["levels"] == {}
    assert "no decode role" in fit[rid]["why"]
    assert not any(x.startswith(f"{rid}: ") for x in res.needs_a_look)
    # the prefill rules still fit from the pool's expected prefill count
    assert fit["prefill-pod-scrape-coverage"]["state"] == "on"
    assert fit["prefill-pod-scrape-coverage"]["levels"] == {"warn_below": 2, "crit_below": 2}


#: Rules whose value questions filter on one role, with fixed-number levels.
PREFILL_FILTERED = ("prefill-kv-imbalance", "prefill-kv-imbalance-absolute")
DECODE_FILTERED = ("decode-kv-imbalance",)


def _expected_pods(ws, pods):
    doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    pool = next(p for p in doc["pools"] if p["id"] == "maple")
    pool["expected_pods"] = pods
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def lib_levels(lib, rid):
    return library.resolve_levels(lib.rules[rid], {})[0]


def test_a_rule_filtered_on_a_missing_role_is_off_even_with_fixed_levels(ws):
    # issue #238: the prefill KV imbalance rules read only prefill pods and
    # have fixed levels, so the sized-role check (issue #14) kept them on
    _no_prefill_role(ws)
    res, fit = _fit(ws)
    lib = library.load()
    for rid in PREFILL_FILTERED:
        assert fit[rid]["state"] == "off", rid
        assert "reads only prefill pods" in fit[rid]["why"], rid
        assert fit[rid]["levels"] == lib_levels(lib, rid), rid
        assert not any(x.startswith(f"{rid}: ") for x in res.needs_a_look), rid
    for rid in DECODE_FILTERED:
        assert "no decode role" not in fit[rid]["why"], rid
    # a rule whose value reads every pod is not turned off by a role filter
    # in its corroborating questions
    assert "role" not in fit["nixl-kv-expired-reqs"]["why"]
    draft = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))
    out = _lints(facts.fitting_from_dict(draft, "maple", "draft"))
    assert out["ok"], out["errors"]


def test_a_pool_whose_servers_all_run_both_roles_fits_every_role_filtered_rule_off(ws):
    # issue #238: role `both` matches neither $ROLE_LABEL="prefill" nor "decode"
    _expected_pods(ws, {"both": 2})
    _res, fit = _fit(ws)
    for rid in PREFILL_FILTERED + DECODE_FILTERED:
        assert fit[rid]["state"] == "off", rid
        assert "this pool has no" in fit[rid]["why"], rid


def test_a_rule_filtered_on_a_role_stays_as_its_metrics_say_without_expected_pods(ws):
    doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    pool = next(p for p in doc["pools"] if p["id"] == "maple")
    del pool["expected_pods"]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    _res, fit = _fit(ws)
    for rid in PREFILL_FILTERED + DECODE_FILTERED:
        assert "this pool has no" not in fit[rid]["why"], rid


def test_pack_rule_roles_reads_only_the_value_questions(tmp_path):
    (tmp_path / "10-x.yaml").write_text(yaml.safe_dump([
        {"id": "only-prefill", "query": 'max(m{$VLLM_SELECTOR, $ROLE_LABEL="prefill"})'},
        {"id": "both-spreads", "queries": {
            "max": 'max(m{$VLLM_SELECTOR, $ROLE_LABEL="decode"})',
            "min": 'min(m{$VLLM_SELECTOR, $ROLE_LABEL="prefill"})'}},
        {"id": "one-unfiltered", "queries": {
            "max": 'max(m{$VLLM_SELECTOR, $ROLE_LABEL="decode"})',
            "min": "min(m{$VLLM_SELECTOR})"}},
        {"id": "context-only", "query": "sum(m{$VLLM_SELECTOR})",
         "corroborate": {"p": 'sum(m{$VLLM_SELECTOR, $ROLE_LABEL="prefill"})'}},
        {"id": "no-filter", "query": "sum(m{$VLLM_SELECTOR})"},
    ]), encoding="utf-8")
    assert library.pack_rule_roles(tmp_path) == {"only-prefill": {"prefill"},
                                                 "both-spreads": {"decode", "prefill"}}


def test_a_refit_mends_a_fit_from_before_the_fix_whose_draft_is_gone(ws):
    # issue #4: a fitted.yaml written before the fix names a threshold source
    # (and its note) for levels: {}. Its draft folder is gone, so adopt cannot
    # tell what onboarding wrote; the broken entry must still be replaced.
    from ascender.rules import adopt
    _no_prefill_role(ws)
    res, _fit_ = _fit(ws)
    old = yaml.safe_load(res.fitted.read_text(encoding="utf-8"))
    pool = old["pools"]["maple"]
    pool["fitted_on"] = "2026-01-01"                   # no draft folder for that day
    lib = library.load()
    for rid in PREFILL_SIZED:
        pool["rules"][rid]["state"] = "on"             # as onboarding wrote it then
        pool["rules"][rid]["threshold_source"] = lib.rules[rid].default.threshold_source
        pool["rules"][rid]["threshold_note"] = lib.rules[rid].default.note
    (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(old, sort_keys=False),
                                              encoding="utf-8")
    assert not _lints(facts.load_fitting(ws, "maple"))["ok"]    # the issue, as it was
    folder = f"rules/drafts/{res.folder.name}"
    pv = adopt.preview(ws, pool="maple", folder=folder)
    adopt.approve(ws, pool="maple", folder=pv["folder"], digest=pv["code"], who="Robin",
                  quote=f"yes {pv['code']}")
    out = _lints(facts.load_fitting(ws, "maple"))
    assert out["ok"], out["errors"]


def _rule_fields():
    return {"id": "made-up", "title": "made up", "family": "sanity", "unit": "count",
            "confidence": "high", "explain": "made up"}


@pytest.mark.parametrize("levels, alert", [
    ({}, False),
    ({"warn_above": 0}, True),                          # zero is a level, not "none"
    ({"crit_below": 2}, True),
    ({"warn_above": None}, False),
    ({"baseline_drift_warn_pct": 5}, False),            # drift alone is not an alert level
    ({"saturation_threshold": 0.6}, False),
    ({"expect_zero": True}, True),
    ({"expect_nonzero": True}, True),
    ({"expect_zero": False}, False),
    ({"baseline_drift_warn_pct": 5, "warn_above": 1}, True),
])
def test_alert_levels_are_what_the_rule_packs_lint_counts(levels, alert):
    assert facts.has_alert_levels(levels) is alert
    rule = run_rules.Rule(**_rule_fields(), **levels)
    assert rule.has_thresholds() is alert


@pytest.mark.parametrize("prefill, named", [(None, False), (2, True)])
def test_a_blind_rule_names_a_threshold_source_only_for_levels_it_has(prefill, named):
    # issue #4, the older-metric-name branch: the rule is blind, and its levels
    # still need the pool's prefill servers to be known
    lib = library.load()
    rule = lib.rules["prefill-pod-scrape-coverage"]
    (need,) = rule.needs
    older = lib.metrics[need].older_name
    assert older, "the library records the older name this test reads"
    census = {"metrics": {need: {"status": "absent", "days": {}}}, "days": []}
    entry = onboard.fit_rule(rule, census, {"expected.prefill": prefill}, library=lib,
                             older_census={"metrics": {older: {"status": "live"}}})
    assert entry["state"] == "blind"
    assert bool(entry["levels"]) is named
    assert ("threshold_source" in entry) is named
