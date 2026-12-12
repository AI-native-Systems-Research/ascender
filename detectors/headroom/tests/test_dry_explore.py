"""The dry run lists every question a real run asks (dry_explore).

With every reply empty, each model stops at its first value question and
never takes its dark branch. The dry run now runs each model again on
made-up replies held in memory, so the list also holds the later model
steps, the questions past HL-002's gate, and HL-003's fallback. Invented
data only (the test pool); nothing is sent and nothing is written.
"""

from __future__ import annotations

import argparse
import re

import pytest

from .conftest import CLUSTER_FILE, COST_MODEL, make_ctx, run_all
from detectors.core.replies import normalize_query
from detectors.headroom import dry_explore, headroom, promql
from detectors.headroom.config import CostModel, Manifest
from detectors.headroom.opportunities import (
    nixl_expiry, prefill_kv_imbalance, prefix_placement, request_waste,
)

AT = "2026-11-12T16:20:00Z"


def _dry_run_list() -> list[dict]:
    """What `run --dry-run` would print for the test pool, as captured."""
    promql.DRY_RUN_CAPTURE = []
    try:
        headroom._dry_run_collect(argparse.Namespace(at=AT, window_hours=None),
                                  CostModel.load(COST_MODEL), Manifest.load(),
                                  "tokens_and_dollars")
        return list(promql.DRY_RUN_CAPTURE)
    finally:
        promql.DRY_RUN_CAPTURE = None


def _texts(calls) -> set[str]:
    return {normalize_query(c["promql"] if isinstance(c, dict) else c) for c in calls}


# ─────────────────────────────────────────────────────────────────────────────
# The dry run, on the test pool
# ─────────────────────────────────────────────────────────────────────────────

def test_the_dry_run_lists_the_later_model_steps_and_the_hl003_fallback():
    listed = _texts(_dry_run_list())
    lb = "24h"
    wanted = {
        # HL-002: after its first value question, and past its gate.
        "Q3_mean_kv": prefill_kv_imbalance._mean(lb),
        "Q2_spread": prefill_kv_imbalance._spread(lb, prefill_kv_imbalance.PREFILL),
        "Q5_pool_saturation": prefill_kv_imbalance._pool_saturation(lb),
        "Q4_cv": prefill_kv_imbalance._cv_query(),
        "Q7_tokens_per_pod": prefill_kv_imbalance._tokens_per_pod(lb),
        # HL-004: after its first value question.
        "Q5_avg_prompt_tokens": nixl_expiry._avg_prompt_tokens(lb),
        "Q6_total_requests": nixl_expiry._total_requests(lb),
        # HL-003: its live path, and the fallback of its dark branch.
        "Q5_avg_prompt_tokens (HL-003)": request_waste._avg_prompt_tokens(lb),
        "F1_slow_request_fraction": request_waste._fallback_f1(lb),
    }
    # HL-001: every question its run asks.
    wanted.update({name: pql for name, pql in prefix_placement.questions(lb)})
    missing = [name for name, pql in wanted.items() if normalize_query(pql) not in listed]
    assert not missing


OUTCOME = "llm_d_epp_request_outcome_total"


def _outcome_present(f) -> None:
    """The invented day has no outcome counter (HL-003 goes dark). Here it
    is scraped and moving, so HL-003 takes its live path."""
    f.set_pattern(re.escape(OUTCOME), 40.0)
    f.set_pattern(r"absent_over_time\(" + re.escape(OUTCOME) + r"\{", 0.0)
    f.set_pattern(r"count\(" + re.escape(OUTCOME) + r"\{", 4.0)


@pytest.mark.parametrize("case", ["as invented", "outcome present", "more absent"])
def test_every_question_a_real_run_asks_is_in_the_dry_runs_list(fixture, case):
    """A full run of every model on the invented day asks nothing the dry run
    does not list: as invented (HL-003 dark, with its fallback), with the
    outcome counter present (HL-003's live path), and with more metrics
    absent (more dark branches)."""
    if case == "outcome present":
        _outcome_present(fixture)
    if case == "more absent":
        for metric in ("vllm:kv_cache_usage_perc", "vllm:nixl_num_kv_expired_reqs_total"):
            fixture.set_absent(metric)
    run_all_quietly(make_ctx(fixture))
    asked = _texts(r.query for r in fixture.requests)
    assert asked and asked <= _texts(_dry_run_list())
    fallback = normalize_query(request_waste._fallback_f1("24h"))
    live = normalize_query(request_waste._q1_waste_outcomes("24h"))
    assert (fallback in asked) == (case != "outcome present")
    assert (live in asked) == (case == "outcome present")


def run_all_quietly(ctx) -> None:
    try:
        run_all(ctx)
    except Exception:
        pass  # only the questions matter here


def test_each_question_is_listed_once_after_the_empty_pass():
    """The questions the made-up replies find come after the ones the
    empty pass asks, and none is listed twice."""
    calls = _dry_run_list()
    texts = [normalize_query(c["promql"]) for c in calls]
    first_new = next(i for i, c in enumerate(calls) if c["name"] == "Q3_mean_kv")
    assert len(set(texts[first_new:])) == len(texts[first_new:])
    assert not set(texts[first_new:]) & set(texts[:first_new])


def test_the_made_up_replies_never_reach_the_query_layer(monkeypatch):
    """The search answers its own questions: the dry run's capture sees each
    new question once, with an empty reply, and nothing else."""
    seen: list[str] = []
    real = promql.instant_query

    def counting(name, pql, window, at):
        seen.append(normalize_query(pql))
        return real(name, pql, window, at)

    monkeypatch.setattr(promql, "instant_query", counting)
    calls = _dry_run_list()
    assert len(seen) == len(calls)


def test_the_dry_run_still_sends_nothing_and_writes_nothing(state_dir, capsys):
    before = sorted(p.name for p in state_dir.rglob("*"))
    code = headroom.main(["--state", str(state_dir), "run", "--dry-run", "--at", AT,
                          "--cluster", str(CLUSTER_FILE)])
    out = capsys.readouterr().out
    assert code == 0
    assert normalize_query(request_waste._fallback_f1("24h")) in normalize_query(out)
    assert sorted(p.name for p in state_dir.rglob("*")) == before


# ─────────────────────────────────────────────────────────────────────────────
# The search itself, on toy models
# ─────────────────────────────────────────────────────────────────────────────

def _ctx(qfn):
    return qfn


def test_a_value_question_then_a_gate_of_three_then_a_later_step():
    """The later step needs a value first, then three replies at zero at
    once: no single changed reply reaches it."""
    def model(q):
        v = q("Q1", "first", "24h").value
        if v is None:
            raise ValueError("no data")
        gate = [q(f"G{i}", f"gate {i}", "24h").value for i in range(3)]
        if any(g is None or g > 0 for g in gate):
            return "suppressed"
        q("Q9", "after the gate", "24h")
        return "ok"

    found = [pql for _, pql, _ in dry_explore.explore(model, _ctx)]
    assert found == ["first", "gate 0", "gate 1", "gate 2", "after the gate"]


def test_a_dark_branch_is_taken():
    def model(q):
        if q("G", "absent_over_time(m[24h])", "24h").value == 1:
            q("F1", "the fallback", "24h")
            return "dark"
        q("Q1", "the live path", "24h").require_value()

    found = {pql for _, pql, _ in dry_explore.explore(model, _ctx)}
    assert found == {"absent_over_time(m[24h])", "the fallback", "the live path"}


def test_labels_split_a_reply_and_whitespace_never_counts():
    def model(q):
        by_reason = q("Q1", "by  reason", "24h").labelled("reason")
        if not by_reason:
            raise ValueError("no reasons")
        q("Q2", "next", "24h")
        q("Q2 again", " next ", "24h")

    found = dry_explore.explore(model, _ctx)
    assert [name for name, _, _ in found] == ["Q1", "Q2"]


def test_the_search_always_ends_and_says_so_when_it_was_cut(capsys):
    runs = []

    def model(q):
        runs.append(1)
        q("Q", f"question {len(runs)}", "24h")   # a new question every run

    found = dry_explore.explore(model, _ctx, max_runs=50)
    assert len(runs) == 50 and len(found) == 50
    assert "stopped at 50 runs" in capsys.readouterr().err


def test_each_real_model_ends_well_under_the_cap(monkeypatch, capsys):
    """On the test pool, each model's search ends far below MAX_RUNS, so a
    later change has room before the cap could cut a list short."""
    runs: dict[str, int] = {}
    real = dry_explore._ask

    def counting(run, make_ctx, plan):
        key = f"{run.__module__}.{run.__name__}"
        runs[key] = runs.get(key, 0) + 1
        return real(run, make_ctx, plan)

    monkeypatch.setattr(dry_explore, "_ask", counting)
    _dry_run_list()
    assert len(runs) == 7                     # four models, and the three dark ones
    over = {k: n for k, n in runs.items() if n >= dry_explore.MAX_RUNS // 4}
    assert not over
    assert "warning" not in capsys.readouterr().err


#: Two made-up pools in one namespace, told apart by their server label.
SHARED = {
    "cluster_id": "madeup",
    "pools": [
        {"id": "alpha", "namespace": "shared-serving", "model": "alpha-model-7b",
         "server_label": {"name": "llm_d_ai_guide", "value": "alpha-guide"},
         "inference_pool": "alpha-pool", "expected_servers": 4, "gpu_type": "MADE-UP GPU"},
        {"id": "beta", "namespace": "shared-serving", "model": "beta-model-70b",
         "server_label": {"name": "llm_d_ai_guide", "value": "beta-guide"},
         "inference_pool": "beta-pool", "expected_servers": 3, "gpu_type": "MADE-UP GPU"},
    ],
    "epps": [
        {"name": "alpha-epp-v2", "pool": "alpha", "role": "active"},
        {"name": "beta-epp-v5", "pool": "beta", "role": "active"},
    ],
}


def test_a_pool_in_a_shared_namespace_still_lists_the_mfu_and_predictor_questions(tmp_path):
    """In a shared namespace $DCGM_SELECTOR cannot be filled, so the DCGM
    model stops. The MFU and predictor models are asked on their own, as a
    real run builds them."""
    import yaml
    path = tmp_path / "cluster.yaml"
    path.write_text(yaml.safe_dump(SHARED), encoding="utf-8")
    promql.set_scope(promql.load_scope(str(path), "alpha", "24h"), promql.load_cluster(str(path)))
    names = {c["name"] for c in _dry_run_list()}
    assert "D1_mfu_series" in names
    assert any(n.startswith("D4_absent_") for n in names)
    assert not any(n.startswith("D5_dcgm") for n in names)    # the DCGM model stopped


def test_made_up_replies_by_shape():
    r = dry_explore.made_up_reply
    assert r("n", "q", "5m", "empty").is_empty
    assert r("n", "q", "5m", "zero").value == 0
    assert r("n", "q", "5m", "one").value == 1
    two = r("n", "q", "5m", "two")
    assert two.values == (2.0, 1.0)
    assert len(two.labelled("pod")) == 2


def test_empty_entry_settings_leave_the_dry_runs_list_whole():
    """A cost model that leaves every per-entry setting empty (an older
    draft) still lists every question: each entry reads its settings after
    its questions, so the daily recording keeps the replies a day needs
    once the owner gives them. The one question left out is HL-002's KV
    share at the gate, whose text holds the gate level."""
    import copy

    from detectors.headroom.config import ENTRY_SETTINGS

    full = _texts(_dry_run_list())
    cost = CostModel.load(COST_MODEL)
    data = copy.deepcopy(cost.data)
    for key in ENTRY_SETTINGS:
        section, leaf = key.split(".")
        data[section][leaf] = None
    promql.DRY_RUN_CAPTURE = []
    try:
        headroom._dry_run_collect(argparse.Namespace(at=AT, window_hours=None),
                                  CostModel(data), Manifest.load(), "tokens_and_dollars")
        empty = _texts(promql.DRY_RUN_CAPTURE)
    finally:
        promql.DRY_RUN_CAPTURE = None
    assert empty <= full
    missing = full - empty
    assert len(missing) == 1, missing
    gate = cost.const("prefill_kv_imbalance.saturation_gate_max_util")
    assert missing == {normalize_query(prefill_kv_imbalance._share_kv_at_gate(
        f"{cost.setting('windows.lookback_hours')}h", gate))}
