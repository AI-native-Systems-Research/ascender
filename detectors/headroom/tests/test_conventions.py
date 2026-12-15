"""CONVENTIONS.md (shared by the three llm-d tools). One small test per rule
this package had to change to follow it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest


from .conftest import COST_MODEL, CLUSTER_FILE, OBSERVED, fresh_out, make_ctx, output_doc

AT = "2026-11-12T16:20:00Z"


def _kv(fixture):
    from detectors.headroom.opportunities import prefill_kv_imbalance

    ctx = make_ctx(fixture)
    return prefill_kv_imbalance.run(ctx), ctx


# ── §6 KV-imbalance gate: capacity only, sustained not spike ─────────────────

def test_kv_gate_spike_does_not_suppress(fixture):
    """The 2026-11-13 shape: ~0.1% of the day at the gate is a spike."""
    entry, ctx = _kv(fixture)
    assert entry.status == "open", entry.suppressed_reason
    gate = entry.context_metrics["saturation_gate"]
    assert gate["kv_share_at_gate"] == pytest.approx(0.001)
    assert gate["waiting_capacity_share"] == pytest.approx(0.001)


def test_kv_gate_reads_capacity_only_and_role_label(fixture):
    _, ctx = _kv(fixture)
    pql = [q["promql"] for q in ctx.queries_run]
    waits = [q for q in pql if "num_requests_waiting" in q]
    assert waits and all('reason="capacity"' in q for q in waits), waits
    assert not any("vllm:num_requests_waiting{" in q for q in pql), (
        "the any-reason gauge includes reason=deferred, which is policy")
    assert all("pod=~" not in q for q in pql)
    assert any('llm_d_ai_role="prefill"' in q for q in pql)
    assert any('llm_d_ai_role="decode"' in q for q in pql)
    sustained = [q for q in pql if q.startswith("avg_over_time((max(")]
    assert len(sustained) == 2 and all(":1m])" in q for q in sustained)


@pytest.mark.parametrize("pattern", [
    r"^avg_over_time\(\(max\(vllm:kv_cache_usage_perc",
    r"^avg_over_time\(\(max\(vllm:num_requests_waiting_by_reason",
])
def test_kv_gate_sustained_condition_suppresses(fixture, pattern):
    fixture.set_pattern(pattern, 0.05)  # 5% of the day: sustained
    entry, _ = _kv(fixture)
    assert entry.status == "suppressed"
    assert "5.00%" in entry.suppressed_reason


@pytest.mark.parametrize("pattern", [
    r"^avg_over_time\(\(max\(vllm:kv_cache_usage_perc",
    r"^avg_over_time\(\(max\(vllm:num_requests_waiting_by_reason",
    r"sum\(increase\(vllm:num_preemptions_total[^[]*\[24h\]",
])
def test_kv_gate_missing_input_is_unknown_not_zero(fixture, pattern):
    """§5: a missing gate input must never pass the gate."""
    fixture.set_pattern(pattern, None)
    entry, _ = _kv(fixture)
    assert entry.status == "suppressed"
    assert "UNKNOWN" in entry.suppressed_reason


def test_kv_gate_any_prefill_preemption_suppresses(fixture):
    fixture.set_pattern(
        r"sum\(increase\(vllm:num_preemptions_total[^[]*\[24h\]", 1.0)
    entry, _ = _kv(fixture)
    assert entry.status == "suppressed"
    assert "preemptions" in entry.suppressed_reason


# ── §4 names ─────────────────────────────────────────────────────────────────

def test_q7_uses_the_real_affinity_filter_counter(fixture):
    from detectors.headroom.opportunities import prefix_placement

    q = prefix_placement._q7("24h")
    assert q.count(
        "llm_d_epp_prefix_cache_affinity_filter_decisions_total") == 2
    assert 'outcome="load_override"' in q
    assert "maple-production-epp-v7" in q
    assert "0.4%" not in prefix_placement.RECOMMENDED_ACTION
    ctx = make_ctx(fixture)
    entry = prefix_placement.run(ctx)
    assert entry.context_metrics["load_override_share"] == pytest.approx(0.008)


def test_kv_block_histograms_are_declared_sampled_and_optional():
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest

    m = Manifest.load()
    names = ("vllm:kv_block_reuse_gap_seconds", "vllm:kv_block_lifetime_seconds",
             "vllm:kv_block_idle_before_evict_seconds")
    for n in names:
        entry = m.get(n)
        assert entry["type"] == "histogram" and entry["guard"] == "optional"
        assert m.sampled_metrics[n] == 0.01
        assert guards.SAMPLED_METRICS[n] == 0.01
    absent = {e["metric"] for e in m.data["expected_absent_not_dark"]}
    assert absent == set(names)


def test_gpu_model_string_has_spaces():
    from detectors.headroom.config import CostModel

    assert CostModel.load(COST_MODEL).const("fleet.gpu_model") == "Madeup GPU M70 48GB"


# ── §5 absent window 24h, flat window 7d ─────────────────────────────────────

def test_absent_check_is_24h_and_flat_check_is_7d():
    from detectors.headroom import guards

    seen: list[str] = []

    def q(pql):
        seen.append(pql)
        return 0.0 if pql.startswith("absent") else 5.0

    guards.check("vllm:prompt_tokens_total", 'namespace="x"', "7d", q=q)
    assert any(p.startswith("absent_over_time(") and "[24h]" in p for p in seen)
    assert any(p.startswith("sum(increase(") and "[7d]" in p for p in seen)


def test_dark_entries_use_24h_absent_window(fixture):
    from detectors.headroom.opportunities import dark_instrumentation

    ctx = make_ctx(fixture)
    dark_instrumentation.run(ctx)
    absent = [q["promql"] for q in ctx.queries_run
              if q["promql"].startswith("absent_over_time(")]
    assert absent and all("[24h]" in q for q in absent), absent


# ── §7 persistence: 3 of the last 7 ──────────────────────────────────────────

def test_coverage_looks_back_seven_windows():
    from detectors.headroom.windows import (
        COVERAGE_LOOKBACK_WINDOWS, MIN_WINDOWS_TO_JUDGE, judge_coverage,
    )

    assert COVERAGE_LOOKBACK_WINDOWS == 7 and MIN_WINDOWS_TO_JUDGE == 3
    states = ["data", "gap", "gap", "gap", "gap", "data", "data", "data"]
    cov = judge_coverage(states)
    assert cov["data"] == 3 and cov["sufficient"] is True


# ── §6 NIXL ──────────────────────────────────────────────────────────────────

def test_nixl_escalates_above_500_per_day(fixture):
    """500 a day is the test pool's crit_above for nixl-kv-expired-reqs, in
    its rule fitting: the tool holds no such number (Phase 1 step 8)."""
    from .conftest import make_ctx
    from detectors.headroom.opportunities import nixl_expiry

    assert not hasattr(nixl_expiry, "ESCALATE_ABOVE_PER_DAY")
    assert nixl_expiry.escalate_above_per_day(make_ctx(fixture)) == 500
    assert "1,000" not in nixl_expiry.RECOMMENDED_ACTION
    assert "1,000" not in nixl_expiry.HOW_TO_VERIFY


# ── §3 shadow EPPs, §6 GPUs per pod: run-level checks ────────────────────────

def test_trust_verdicts_merge_to_the_worse_one():
    from detectors.headroom import guards
    from detectors.headroom import traffic_check

    stopped = traffic_check.trust({"pool_id": "p", "status": "unknown",
                                   "epp_rules_stopped": True,
                                   "reasons": ["no EPP traffic"]})
    assert stopped["data_trust"] == "degraded" and stopped["blocks_close_out"]
    assert stopped["tier_cap"] == "modeled" and "no EPP traffic" in stopped["reason"]
    merged = guards.merge_trust(guards.classify_data_trust(9.0), stopped)
    assert merged["data_trust"] == "untrusted"
    assert merged["tier_cap"] == "speculative"
    assert "no EPP traffic" in merged["reason"]


def test_gpus_per_pod_check():
    from detectors.headroom import guards

    assert guards.check_gpus_per_pod(160.0, 40.0, 4) is None
    w = guards.check_gpus_per_pod(160.0, 80.0, 4)
    assert w["code"] == "gpus_per_pod_mismatch" and "2.00" in w["text"]
    assert guards.check_gpus_per_pod(None, 40.0, 4)["code"] == (
        "gpus_per_pod_unmeasured")


@pytest.fixture
def wired(golden_fixture, state_dir, monkeypatch):
    from detectors.headroom import promql

    monkeypatch.setattr(promql, "instant_query", golden_fixture.query_fn)
    promql.set_allowlist({"prometheus.maple-serving.svc:9090"})
    return golden_fixture, state_dir


def _run(state_dir):
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    code = headroom.main(["--state", str(state_dir), "run", "--at", AT,
                            "--out", str(out),
         "--cluster", str(CLUSTER_FILE)])
    return code, output_doc(out)


def test_run_is_clean_on_the_verified_cluster(wired):
    from detectors.headroom import traffic_check

    fixture, state_dir = wired
    code, doc = _run(state_dir)
    assert code == 0
    codes = {w["code"] for w in doc["warnings"]}
    assert not codes & {"epp_rules_stopped", "active_epp_changed",
                        "epp_traffic_mixed", "entry_skipped"}
    assert not codes & {"gpus_per_pod_mismatch", "gpus_per_pod_unmeasured"}
    assert doc["run"]["data_trust"] == "ok"
    assert doc["header"]["traffic"]["status"] == "ok" and doc["skipped"] == []
    asked = [r.query for r in fixture.requests]
    from detectors.core import traffic as core_traffic
    # A live run asks the pods form's three questions first.
    assert asked[:3] == [q for _, q in core_traffic.tool_questions("pods")]
    assert traffic_check.QUESTIONS == core_traffic.TOOL_QUESTIONS


def test_run_warns_on_gpus_per_pod_mismatch(wired):
    fixture, state_dir = wired
    fixture.set_pattern(r"count\(count by \(exported_pod\) \(DCGM_FI_DEV_GPU_UTIL",
                        OBSERVED["dcgm_pods"] * 2)
    code, doc = _run(state_dir)
    assert code == 0
    assert "gpus_per_pod_mismatch" in {w["code"] for w in doc["warnings"]}


# ── §8 default state dir, §2 / §14 stale text ────────────────────────────────

def test_default_state_dir_is_xdg_state(monkeypatch):
    from detectors.headroom import headroom

    monkeypatch.delenv("HEADROOM_STATE", raising=False)
    assert headroom._default_state_dir() == (
        Path.home() / ".local" / "state" / "llm-d-headroom-ledger")
    monkeypatch.setenv("HEADROOM_STATE", "/tmp/somewhere")
    assert headroom._default_state_dir() == Path("/tmp/somewhere")


def test_no_source_claims_a_post_is_sent():
    from detectors.headroom import headroom
    from detectors.headroom import promql

    for mod in (headroom, promql):
        text = Path(mod.__file__).read_text()
        assert not re.search(r"deliberate POST|sends a POST|no POST was sent",
                             text), mod.__name__
    help_text = headroom.build_parser()._subparsers._group_actions[0] \
        .choices["run"].format_help()
    # Phase 1 step 14 dropped the deprecated --skip-write-probe: no flag
    # in the help is kept only for old command lines.
    assert "DEPRECATED" not in help_text and "skip-write-probe" not in help_text


# ── Tool problem #11: the HL-002 gate reads pool saturation ──────────────────

def _pool_saturation(fixture, value):
    fixture.set_pattern(r"llm_d_epp_flow_control_pool_saturation", value)


def test_hl002_is_suppressed_when_the_pool_is_under_high_load(fixture):
    """Pool saturation p99 at 0.70 with every other gate input passing.
    HL-002 must not recommend a routing change then."""
    from detectors.headroom.opportunities import prefill_kv_imbalance

    _pool_saturation(fixture, 0.70)
    entry = prefill_kv_imbalance.run(make_ctx(fixture))
    assert entry.status == "suppressed"
    assert entry.suppressed_reason.startswith("saturated, model not applicable")
    assert "pool saturation p99 over 24h = 0.700, at or above 0.6" in entry.suppressed_reason


def test_hl002_stays_open_below_the_pool_saturation_level(fixture):
    from detectors.headroom.opportunities import prefill_kv_imbalance

    for value in (0.3555852272727271, 0.5313749999999999, 0.5999):
        _pool_saturation(fixture, value)
        entry = prefill_kv_imbalance.run(make_ctx(fixture))
        assert entry.status == "open", (value, entry.suppressed_reason)
        gate = entry.context_metrics["saturation_gate"]
        assert (gate["pool_saturation_p99"], gate["pool_saturation_gate_max"]) == (
            value, 0.60)


def test_hl002_is_suppressed_at_the_start_of_the_high_band(fixture):
    """The peer group's HIGH band starts at 0.60, inclusive. HIGH blocks a
    headroom verdict there, so HL-002 must not stay open at the same
    reading."""
    from detectors.headroom.opportunities import prefill_kv_imbalance

    _pool_saturation(fixture, 0.60)
    entry = prefill_kv_imbalance.run(make_ctx(fixture))
    assert entry.status == "suppressed"
    assert "pool saturation p99 over 24h = 0.600, at or above 0.6" in entry.suppressed_reason


def test_a_missing_pool_saturation_is_unknown_never_a_pass(fixture):
    from detectors.headroom.opportunities import prefill_kv_imbalance

    _pool_saturation(fixture, None)
    entry = prefill_kv_imbalance.run(make_ctx(fixture))
    assert entry.status == "suppressed"
    assert "saturation unknown" in entry.suppressed_reason
    assert "pool saturation (p99, effective stage)" in entry.suppressed_reason


def _asked_names(ctx) -> list[str]:
    return [q["name"] for q in ctx.queries_run]


def test_an_empty_kv_gate_level_is_unknown_and_its_question_is_not_asked(fixture):
    """The cost model leaves saturation_gate_max_util empty. No question is
    built with an empty level in it, and the gate fails as UNKNOWN."""
    from detectors.headroom.opportunities import prefill_kv_imbalance

    ctx = make_ctx(fixture, overrides={
        "prefill_kv_imbalance.saturation_gate_max_util": None})
    entry = prefill_kv_imbalance.run(ctx)
    assert entry.status == "suppressed"
    assert entry.suppressed_reason.startswith("saturation unknown")
    assert "saturation_gate_max_util is empty" in entry.suppressed_reason
    assert "Q5_kv_share_at_gate" not in _asked_names(ctx)
    assert not any("None" in r.query for r in fixture.requests)
    # The gate cannot pass without its level, so the questions past it are
    # asked here: a recorded day has their replies once the level is given.
    assert {"Q4_cv", "Q7_tokens_per_pod"} <= set(_asked_names(ctx))


def test_past_a_gate_that_fails_on_its_levels_nothing_more_is_asked(fixture):
    """With both levels given, a gate that fails on the data asks nothing
    past it, as before."""
    from detectors.headroom.opportunities import prefill_kv_imbalance

    _pool_saturation(fixture, 0.95)
    ctx = make_ctx(fixture)
    entry = prefill_kv_imbalance.run(ctx)
    assert entry.status == "suppressed"
    assert entry.suppressed_reason.startswith("saturated")
    assert "Q4_cv" not in _asked_names(ctx)


def test_an_empty_pool_saturation_level_is_unknown_but_still_asked(fixture):
    """The cost model leaves pool_saturation_gate_max empty. The gate fails
    as UNKNOWN; it is never compared with an empty level. Its question
    does not hold the level, so it is still asked: a dry run lists it, and
    a recorded day has its answer once the level is given."""
    from detectors.headroom.opportunities import prefill_kv_imbalance

    _pool_saturation(fixture, 0.30)
    ctx = make_ctx(fixture, overrides={
        "prefill_kv_imbalance.pool_saturation_gate_max": None})
    entry = prefill_kv_imbalance.run(ctx)
    assert entry.status == "suppressed"
    assert entry.suppressed_reason.startswith("saturation unknown")
    assert "pool_saturation_gate_max is empty" in entry.suppressed_reason
    assert "Q5_pool_saturation" in _asked_names(ctx)
    assert "0.300" not in entry.suppressed_reason


def test_with_both_gate_levels_set_both_gate_questions_are_asked(fixture):
    from detectors.headroom.opportunities import prefill_kv_imbalance

    ctx = make_ctx(fixture)
    entry = prefill_kv_imbalance.run(ctx)
    assert entry.status == "open", entry.suppressed_reason
    names = _asked_names(ctx)
    assert {"Q5_kv_share_at_gate", "Q5_pool_saturation", "Q4_cv"} <= set(names)


def test_the_pool_saturation_question_is_the_peer_groups_recorded_text(fixture):
    """A new question must reuse a question text already recorded: the peer
    group's classifier.saturation_effective."""
    from detectors.headroom.opportunities import prefill_kv_imbalance

    prefill_kv_imbalance.run(make_ctx(fixture))
    asked = [r.query for r in fixture.requests
             if "llm_d_epp_flow_control_pool_saturation" in r.query]
    assert asked == [
        'quantile_over_time(0.99, max(llm_d_epp_flow_control_pool_saturation'
        '{namespace="maple-serving", app_kubernetes_io_name='
        '"maple-production-epp-v7", stage="effective"})[24h:1m])']


def test_the_pool_saturation_level_is_declared_and_hand_picked():
    from detectors.headroom.config import CostModel

    cost = CostModel.load(COST_MODEL)
    assert cost.const("prefill_kv_imbalance.pool_saturation_gate_max") == 0.60
    assert "HAND-PICKED" in cost.const(
        "prefill_kv_imbalance.pool_saturation_gate_provenance")
