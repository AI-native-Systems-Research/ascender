"""Phase 1 step 8 review: a pool's numbers in the headroom words and gates
are the pool's own, never maple's written into the code.

- prefix placement: the haircut is the cost model's (the one the arithmetic
  uses); Gap B and the miss and local_compute shares are this run's own
  measurements (R17: the old baselines measured the sum over every prefix
  producer and are dropped); Gap A is the run's, else the pool's baseline;
- the MFU dark entry names the pool's GPUs from cluster.yaml's gpu_type;
- NIXL's escalate level and the KV-imbalance sustained share are the pool's
  rule fitting (the same numbers the rule pack judges by). Missing is never
  a default: the words say "not recorded", and a missing sustained share
  makes the gate unknown.

With the test pool's facts every word is the same as before step 8.
"""
from __future__ import annotations

from .conftest import make_ctx, run_all

from detectors.headroom.opportunities import base, nixl_expiry, prefill_kv_imbalance, prefix_placement


def _facts(levels=None, baselines=None, gpu_type="Madeup GPU M70 48GB"):
    levels = levels or {}
    baselines = baselines or {}
    return {"level_fn": lambda rid, key: levels.get((rid, key)),
            "baseline_fn": lambda rid, label=None: baselines.get((rid, label)),
            "gpu_type": gpu_type}


def _entry(entries, entry_id):
    return next(e for e in entries if e.entry_id == entry_id)


def test_the_test_pool_gets_the_words_it_had_before(fixture):
    entries = run_all(make_ctx(fixture))
    pp = _entry(entries, prefix_placement.ENTRY_ID)
    assert pp.caveats[0].startswith(
        "`filtered` is read only for prefix producers whose index holds the role of the "
        "pick, so role filtering is not in it; it still mixes every filter in the profile "
        "(load guards and the affinity filter). The cost model's haircut on `filtered` is "
        "0.00. Sensitivity: the entry ranges from ~8.0% (a full haircut) to ~9.0% of "
        "misses (none).")
    assert pp.caveats[1] == "Gap A is 0.98. THE PICKER IS FINE. Do not spend time on picker tuning."
    assert pp.recommended_action.startswith(
        "Placement could recover at most 9.0% of GPU cache misses: not_picked 8.0%")
    assert "filtered 1.0% (Gap B = 0.95)" in pp.recommended_action
    assert pp.how_to_verify.startswith(
        "Watch the not_picked and filtered shares of misses (9.0% together now) downward, "
        "Gap B near 0.95, and local_compute from 2.0% downward.")
    mfu = _entry(entries, "HL-D1-mfu-dark") if any(
        e.entry_id == "HL-D1-mfu-dark" for e in entries) else next(
        e for e in entries if "MFU" in getattr(e, "title", ""))
    assert "Whether the M70s are doing useful" in mfu.what_we_cannot_see
    nx = _entry(entries, nixl_expiry.ENTRY_ID)
    assert "climbs past 500/day" in nx.recommended_action
    assert nx.context_metrics["escalate_above_per_day"] == 500


def test_another_pools_words_use_its_own_numbers(fixture):
    facts = _facts(
        levels={("nixl-kv-expired-reqs", "crit_above"): 50,
                ("capacity-waiting-share-of-day", "warn_above"): 0.01},
        baselines={("prefix-gap-a-picking-loss", None): 0.9,
                   ("prefix-gap-b-filtering-loss", None): 1.0,
                   ("gpu-miss-reason-shares", "filtered"): 10.0,
                   ("gpu-miss-reason-shares", "not_picked"): 2.0,
                   ("local-compute-share", None): 0.5},
        gpu_type="MADE-UP GPU")
    entries = run_all(make_ctx(fixture, pool_facts=facts,
                               overrides={"prefix_placement.filtered_inflation_haircut": 0.2}))
    pp = _entry(entries, prefix_placement.ENTRY_ID)
    text = " ".join([*pp.caveats, pp.recommended_action, pp.how_to_verify])
    # The pool's own haircut; the shares and gaps are this run's, never a
    # baseline's (the run measured Gap A, so the pool's 0.9 is not used).
    assert "haircut on `filtered` is 0.20" in text and "~8.0% (a full haircut)" in text
    assert "(Gap B = 0.95)" in text and "Gap A is 0.98." in text
    for old in ("0.497", "70%", "0.50", "~74%", "10%", "0.9."):
        assert old not in text, old
    mfu = next(e for e in entries if "MFU" in getattr(e, "title", ""))
    assert "Whether the MADE-UP GPU GPUs are doing" in mfu.what_we_cannot_see
    nx = _entry(entries, nixl_expiry.ENTRY_ID)
    assert "climbs past 50/day" in nx.recommended_action and "500" not in nx.how_to_verify
    assert nx.context_metrics["escalate_above_per_day"] == 50


def test_the_miss_share_in_the_caveat_is_this_runs_own(fixture):
    # The test pool misses 40M of 1.5B prompt tokens (2.7%), with
    # local_compute at 2.0%. The caveat once said 2.9% and ~2x on every pool.
    entries = run_all(make_ctx(fixture))
    pp = _entry(entries, prefix_placement.ENTRY_ID)
    assert pp.caveats[2].startswith(
        "EPP routing-time misses (2.7% of prompt tokens) and engine-side "
        "local_compute (2.0%) can disagree.")
    text = " ".join(pp.caveats)
    assert "2.9%" not in text and "~2x" not in text


def test_a_fact_the_pool_does_not_record_is_said_never_defaulted(fixture):
    # No Gap A this run, and no baseline for it: said, never defaulted.
    fixture.set_pattern(r"llm_d_epp_prefix_predicted_cached_tokens_sum.*"
                        r"llm_d_epp_prefix_best_predicted_cached_tokens_sum", None)
    entries = run_all(make_ctx(fixture, pool_facts=_facts(gpu_type=None)))
    pp = _entry(entries, prefix_placement.ENTRY_ID)
    assert f"Gap A is {base.NOT_RECORDED}." in pp.caveats[1]
    assert f"Gap A should stay near {base.NOT_RECORDED}" in pp.recommended_action
    nx = _entry(entries, nixl_expiry.ENTRY_ID)
    assert nx.context_metrics["escalate_above_per_day"] is None
    assert f"the pool's critical level ({base.NOT_RECORDED})" in nx.how_to_verify
    mfu = next(e for e in entries if "MFU" in getattr(e, "title", ""))
    assert "Whether the GPUs are doing" in mfu.what_we_cannot_see


def test_no_sustained_share_makes_the_kv_gate_unknown_not_a_pass(fixture):
    assert not hasattr(prefill_kv_imbalance, "SUSTAINED_SHARE")
    kv = prefill_kv_imbalance.run(make_ctx(fixture, pool_facts=_facts()))
    assert kv.status == "suppressed"
    assert kv.suppressed_reason.startswith("saturation unknown, model not applicable: ")
    assert "the sustained share (capacity-waiting-share-of-day warn_above" in kv.suppressed_reason
    ok = prefill_kv_imbalance.run(make_ctx(fixture))         # the test pool: 1%
    assert ok.status != "suppressed"
    assert ok.context_metrics["saturation_gate"]["sustained_share_limit"] == 0.01


def test_gpu_words():
    assert base.gpu_words("Madeup GPU M70 48GB") == "the M70s"
    assert base.gpu_words("NVIDIA A100-SXM4-40GB") == "the A100s"
    assert base.gpu_words("MADE-UP GPU") == "the MADE-UP GPU GPUs"
    assert base.gpu_words(None) == "the GPUs"
