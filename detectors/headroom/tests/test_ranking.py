"""§14.4. Ordering. The confidence discount, and the actionable-over-notional rule.

Ranking is where a report quietly becomes advice. Whatever sits at the top is
what gets worked on, and a reader does not separately weigh the tier before
deciding — the order already decided for them. So two rules are enforced here
rather than documented:

  1. A big guess cannot outrank a small measurement. The confidence weight is
     applied to the magnitude BEFORE sorting, so `speculative` entries have to
     be five times larger than a `measured` one just to draw level.

  2. The ACTIONABLE figure is ranked, never the notional one. HL-002 can show
     $1,819.03/day of idle capacity, but only $1,728.00/day of that can be
     banked by actually removing pods. Nobody can deposit idle capacity.
"""

from __future__ import annotations

import pytest

from .conftest import make_ctx, run_all


def _ranked(fixture, **kw):
    from detectors.headroom import rank

    from detectors.headroom.opportunities.base import DarkEntry

    ctx = make_ctx(fixture, **kw)
    produced = run_all(ctx)
    openable = [e for e in produced
                if not isinstance(e, DarkEntry) and e.status == "open"]
    return rank.rank_entries(openable), produced


# ─────────────────────────────────────────────────────────────────────────────
# The confidence discount.
# ─────────────────────────────────────────────────────────────────────────────

def test_the_weights_are_what_the_spec_says():
    """Pinned, because changing them silently reorders every report."""
    from detectors.headroom import rank

    assert rank.CONFIDENCE_WEIGHT == {
        "measured": 1.00, "modeled": 0.50, "speculative": 0.20}
    # A speculative entry must be 5x bigger than a measured one to tie.
    assert (rank.CONFIDENCE_WEIGHT["measured"]
            / rank.CONFIDENCE_WEIGHT["speculative"]) == 5.0


def test_a_speculative_giant_cannot_outrank_a_measured_dwarf():
    """The rule, tested at the boundary rather than on the real data.

    Build two entries whose magnitudes are 4x apart and whose tiers differ by
    the full range. The bigger-but-speculative one must lose: 1000 x 0.20 is
    200, and 250 x 1.00 is 250.
    """
    from detectors.headroom import rank

    big_guess = _fake("HL-X-speculative-giant", usd=1000.0,
                      tier="speculative")
    small_fact = _fake("HL-Y-measured-dwarf", usd=250.0, tier="measured")

    ranked = rank.rank_entries([big_guess, small_fact])
    order = [e.entry_id for _, e, _ in ranked]
    assert order[0] == "HL-Y-measured-dwarf", (
        f"the measured entry must rank first; got {order}. A 4x bigger guess "
        f"does not beat a measurement under a 5x discount."
    )

    # And just past the crossover it flips, which is correct: at some ratio a
    # speculative figure really is the better bet. The point is that the
    # threshold is explicit and is 5x, not 1x.
    bigger = _fake("HL-X-speculative-giant", usd=1300.0, tier="speculative")
    ranked = rank.rank_entries([bigger, small_fact])
    assert [e.entry_id for _, e, _ in ranked][0] == "HL-X-speculative-giant"


def test_actionability_is_a_separate_axis():
    """A reversible config change beats an equal-sized investigation.

    Two entries with identical magnitude and identical tier are not equally
    useful if one is a plugin reorder and the other is "go find out why".
    """
    from detectors.headroom import rank

    assert rank.ACTIONABILITY_WEIGHT["plugin_ordering"] == 1.00
    assert rank.ACTIONABILITY_WEIGHT["investigate"] == 0.30
    assert rank.ACTIONABILITY_WEIGHT["none"] < rank.ACTIONABILITY_WEIGHT[
        "investigate"]

    easy = _fake("HL-A-easy", usd=100.0, tier="modeled",
                 action_kind="plugin_ordering")
    hard = _fake("HL-B-hard", usd=100.0, tier="modeled",
                 action_kind="investigate")
    ranked = rank.rank_entries([hard, easy])
    assert [e.entry_id for _, e, _ in ranked] == ["HL-A-easy", "HL-B-hard"]


def test_ranking_is_stable_for_equal_scores():
    """Ties break on entry_id, so run-to-run diffs mean something.

    Without a deterministic tie-break, two equal entries swap places at
    random and every diff reports a reordering that did not happen.
    """
    from detectors.headroom import rank

    a = _fake("HL-002-second", usd=100.0, tier="modeled")
    b = _fake("HL-001-first", usd=100.0, tier="modeled")
    for inputs in ([a, b], [b, a]):
        ranked = rank.rank_entries(list(inputs))
        assert [e.entry_id for _, e, _ in ranked] == [
            "HL-001-first", "HL-002-second"]


# ─────────────────────────────────────────────────────────────────────────────
# THE ACTIONABLE-OVER-NOTIONAL RULE. The one that would be easiest to get
# wrong and hardest to notice.
# ─────────────────────────────────────────────────────────────────────────────

def test_ranking_uses_the_actionable_figure_not_the_notional_one(fixture):
    """HL-002 shows two dollar figures. Only one of them is bankable.

    $1,783.74/day is the value of the idle capacity: 9.29 effective pods'
    worth of GPUs doing nothing. $1,728.00/day is what you get by actually
    removing whole pods (which must be an integer, so it is the smaller
    number). Ranking the bigger one would overstate this entry against every
    other entry in the ledger, and the overstatement would be invisible
    because both numbers are real and both are correctly labelled.
    """
    from detectors.headroom import rank

    ranked, _ = _ranked(fixture)
    by_id = {e.entry_id: (r, e, s) for r, e, s in ranked}
    _, kv, score = by_id["HL-002-prefill-kv-imbalance"]

    notional = kv.recoverable_in("usd/day")
    actionable = kv.actionable_in("usd/day")

    # $1,783.74, computed from the full-precision 9.2903225... pods
    # (24 x (1 - 0.19 / 0.31)) x 4 GPUs x 24 h x $2.00.
    #
    # Worth being explicit, because the hand-check lands on $1,783.68 and
    # looks like a disagreement. It is not: that figure comes from the
    # DISPLAYED 9.29, via 9.29 x 4 x 86,400 = 3,210,624 GPU-seconds ->
    # 891.84 GPU-hours -> $1,783.68. Both are correct arithmetic on
    # different inputs, and they differ by 0.003% — far inside the 0.5%
    # replay tolerance. The model keeps full precision
    # internally and rounds only for display, which is the right way round:
    # rounding first would bake a display decision into the number.
    assert notional == pytest.approx(1783.74, abs=0.01), (
        f"idle-capacity figure drifted: {notional}"
    )
    hand_check_from_displayed_pods = 9.29 * 4 * 86_400 / 3600 * 2.00
    assert hand_check_from_displayed_pods == pytest.approx(1783.68, abs=0.01)
    assert abs(notional - hand_check_from_displayed_pods) / notional < 0.005, (
        "full-precision and displayed-precision results must agree within "
        "the replay tolerance"
    )
    assert actionable == pytest.approx(1728.00, abs=0.01), (       # 9 whole pods
        f"scale-down figure drifted: {actionable}"
    )
    assert actionable < notional, "the bankable figure is the smaller one"

    # The score is built from the ACTIONABLE figure.
    expected = (actionable
                * rank.CONFIDENCE_WEIGHT[kv.tier_for("usd/day")]
                * rank.ACTIONABILITY_WEIGHT[kv.action_kind])
    assert score == pytest.approx(expected, rel=1e-9)
    assert score == pytest.approx(1728.00 * 0.20 * 1.00, rel=1e-9)

    # Explicitly NOT the notional one. This is the assertion the rule needs.
    wrong = (notional
             * rank.CONFIDENCE_WEIGHT[kv.tier_for("usd/day")]
             * rank.ACTIONABILITY_WEIGHT[kv.action_kind])
    assert score != pytest.approx(wrong, rel=1e-6), (
        "the score was computed from the idle-capacity figure. Idle capacity "
        "cannot be banked; only removed pods can."
    )


def test_the_notional_figure_is_still_reported(fixture):
    """Ranked on the actionable one, but the reader sees both.

    Suppressing the larger figure would be its own kind of dishonesty: the
    idle capacity is real and it is the reason the entry exists. The rule is
    about what drives ORDER, not about what gets shown.
    """
    ranked, _ = _ranked(fixture)
    kv = [e for _, e, _ in ranked
          if e.entry_id == "HL-002-prefill-kv-imbalance"][0]
    assert kv.recoverable_in("usd/day") is not None
    assert kv.actionable_in("usd/day") is not None
    assert kv.actionable_reason, (
        "the entry must say WHY the two figures differ, or a reader will "
        "assume one of them is a mistake"
    )


def test_the_headline_pod_count_is_the_modeled_one(fixture):
    """9.29 effective pods, from mean/max = 0.6129 over 24 pods.

    Pinned because every downstream dollar figure in HL-002 derives from it.
    """
    ranked, _ = _ranked(fixture)
    kv = [e for _, e, _ in ranked
          if e.entry_id == "HL-002-prefill-kv-imbalance"][0]
    assert kv.unit == "effective_pods"
    assert kv.recoverable_in("effective_pods") == pytest.approx(9.29, abs=0.01)
    assert kv.tier_for("effective_pods") == "modeled"
    # 9.2903 pods x 4 GPUs x 86,400 s = 3,210,735 GPU-seconds.
    assert kv.recoverable_in("gpu_seconds/day") == pytest.approx(
        3_210_735, rel=0.001)


# ─────────────────────────────────────────────────────────────────────────────
# Guard rails.
# ─────────────────────────────────────────────────────────────────────────────

def test_dark_entries_are_never_ranked(fixture):
    """They have no magnitude, and rank 0 would read as "least important".

    HL-005-dcgm-unused is arguably the most valuable item in the document —
    560 series of GPU telemetry already paid for and unused — and it has no
    number at all. A ranking that put it last would be actively misleading.
    """
    from detectors.headroom import rank

    from detectors.headroom.opportunities.base import DarkEntry

    ranked, produced = _ranked(fixture)
    ranked_ids = {e.entry_id for _, e, _ in ranked}
    dark = [e for e in produced if isinstance(e, DarkEntry)]
    assert dark

    for entry in dark:
        assert entry.entry_id not in ranked_ids
        assert not rank.is_rankable(entry)

    # Ranks are a dense 1..n over the rankable entries only.
    assert sorted(r for r, _, _ in ranked) == list(range(1, len(ranked) + 1))


def test_a_speculative_top_slot_raises_a_banner(fixture):
    """Guard rail 1. If the lead entry is a guess, say so above the table.

    A reader who scans only the first row must not be able to miss it.
    """
    from detectors.headroom import rank

    spec = _fake("HL-Z-huge-guess", usd=99999.0, tier="speculative")
    warnings = rank.guard_rails(rank.rank_entries([spec]))
    codes = {w["code"] for w in warnings}
    assert "top_rank_speculative" in codes
    banner = [w for w in warnings if w["code"] == "top_rank_speculative"][0]
    assert banner["severity"] == "warning"
    assert "assumption" in banner["text"].lower()


def test_an_empty_measured_list_is_itself_reported(fixture):
    """Guard rail 2. "Nothing here is measured" is a finding, not a blank.

    On this cluster the measured list is nearly empty, and the reason is
    HL-005: the one metric family that would ground these numbers is dark.
    """
    from detectors.headroom import rank

    only_modeled = [_fake("HL-M-one", usd=10.0, tier="modeled")]
    warnings = rank.guard_rails(rank.rank_entries(only_modeled))
    codes = {w["code"] for w in warnings}
    assert "no_measured_entries" in codes
    text = [w for w in warnings
            if w["code"] == "no_measured_entries"][0]["text"]
    assert "HL-005" in text, "the banner must point at the cause"


def test_a_wild_magnitude_ratio_is_called_out(fixture):
    """Guard rail 3. Bigger is not more certain, and order implies otherwise.

    When a speculative entry outsizes a measured one by more than 100x, the
    discount alone is not enough — the ordering still puts the guess on top,
    so the report has to say in words that the position reflects size and not
    confidence.
    """
    from detectors.headroom import rank

    spec = _fake("HL-S-spec", usd=1_000_000.0, tier="speculative")
    meas = _fake("HL-M-meas", usd=100.0, tier="measured")
    warnings = rank.guard_rails(rank.rank_entries([spec, meas]))
    codes = {w["code"] for w in warnings}
    assert "magnitude_ratio_exceeded" in codes
    assert rank.MAGNITUDE_RATIO_CAP == 100.0

    # And below the cap it stays quiet, or the warning means nothing.
    quiet = rank.guard_rails(rank.rank_entries([
        _fake("HL-S-spec", usd=1000.0, tier="speculative"),
        _fake("HL-M-meas", usd=100.0, tier="measured")]))
    assert "magnitude_ratio_exceeded" not in {w["code"] for w in quiet}


# ─────────────────────────────────────────────────────────────────────────────
# tokens_only mode.
# ─────────────────────────────────────────────────────────────────────────────

def test_tokens_only_omits_dollar_and_gpu_second_keys(fixture):
    """§7.5. OMITTED, not null, and not zero.

    A null invites `value or 0`. A zero is a lie. An absent key makes a
    consumer that wanted dollars raise a KeyError, which is the correct
    outcome when it was told dollars are unavailable.
    """
    from detectors.headroom import headroom

    ctx = make_ctx(fixture, mode="tokens_only")
    from detectors.headroom.opportunities.base import DarkEntry

    produced = [e for e in run_all(ctx)
                if not isinstance(e, DarkEntry) and e.status == "open"]
    assert produced

    for entry in produced:
        doc = headroom._entry_json(entry, 1, 1.0, "tokens_only", None)
        assert "usd/day" not in doc["recoverable"], (
            f"{entry.entry_id} leaks a dollar figure in tokens_only mode"
        )
        assert "gpu_seconds/day" not in doc["recoverable"], (
            f"{entry.entry_id} leaks a GPU-second figure. GPU-seconds are one "
            f"multiplication away from dollars and carry the same "
            f"speculative throughput constant."
        )
        for unit, body in doc["recoverable"].items():
            assert body["value"] is not None, (
                f"{entry.entry_id}/{unit} is present but null. Omit the key."
            )


def test_tokens_only_offers_no_combined_ranking(fixture):
    """Without a dollar bridge there is no honest cross-unit comparison.

    Tokens, pods, and requests do not convert into each other without the
    speculative constants that tokens_only mode exists to avoid. So the mode
    publishes separate per-unit lists and says plainly that no combined
    ordering is offered — rather than inventing one.
    """
    from detectors.headroom import rank

    ctx = make_ctx(fixture, mode="tokens_only")
    from detectors.headroom.opportunities.base import DarkEntry

    produced = [e for e in run_all(ctx)
                if not isinstance(e, DarkEntry) and e.status == "open"]

    token_list = rank.rank_within_unit(produced, "tokens/day")
    assert token_list, "at least one entry has a token figure"
    for _, entry, _ in token_list:
        assert entry.recoverable_in("tokens/day") is not None

    # An entry with no token figure is absent from the token list rather than
    # appearing in it with a zero.
    pods_only = [e for e in produced
                 if e.recoverable_in("tokens/day") is None]
    token_ids = {e.entry_id for _, e, _ in token_list}
    for entry in pods_only:
        assert entry.entry_id not in token_ids


# ─────────────────────────────────────────────────────────────────────────────

def _fake(entry_id: str, usd: float, tier: str,
          action_kind: str = "plugin_ordering"):
    """A minimal Opportunity-shaped object for boundary tests.

    Built by hand rather than by running a model, so the magnitudes can sit
    exactly on the crossover points the weights define. Running a real model
    would only let us test the numbers the cluster happens to produce.
    """
    from detectors.headroom.opportunities.base import ArithmeticStep, Assumption, Opportunity

    return Opportunity(
        entry_id=entry_id,
        title=entry_id,
        category="headroom",
        recoverable=usd,
        unit="usd/day",
        recoverable_secondary={},
        tier=tier,
        tier_reason="synthetic fixture for a boundary test",
        tier_map={"usd/day": tier},
        assumptions=(Assumption("synthetic", 1.0, "ratio", "test", tier),),
        arithmetic=(ArithmeticStep("usd = usd", f"{usd}", usd, "usd/day"),),
        guards=(),
        caveats=(),
        recommended_action="synthetic",
        action_kind=action_kind,
        action_is_write=False,
        how_to_verify="synthetic",
        model_version="1",
    )
