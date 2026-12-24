"""§14.3. Per-unit confidence tiers, and the arithmetic that must replay.

The tier system exists because this cluster hands out numbers of wildly
different quality and they all render as the same kind of digit. "150
re-prefills happened" is a counter read. "That cost $0.17" passes through two
constants nobody on this cluster has measured. Printing both as plain numbers
invites a reader to trust them equally.

Tiers are PER UNIT, not per entry, which is the part that makes the design
work: one entry can be `measured` in requests/day and `speculative` in
usd/day at the same time, and the report leads with the strong claim instead
of being dragged down to the weakest one.
"""

from __future__ import annotations

import pytest


from .conftest import COST_MODEL, OBSERVED, make_ctx, run_all


def _open_entries(fixture, **kw):
    from detectors.headroom.opportunities.base import DarkEntry

    ctx = make_ctx(fixture, **kw)
    return [e for e in run_all(ctx)
            if not isinstance(e, DarkEntry) and e.status == "open"]


# ─────────────────────────────────────────────────────────────────────────────
# No dollar figure may ever be `measured`.
# ─────────────────────────────────────────────────────────────────────────────

def test_no_dollar_figure_is_ever_measured(fixture):
    """The load-bearing rule of §5.

    $2.40/GPU-hour is a public list price, not this organization's billing
    rate. Every dollar figure in the ledger passes through it. So no dollar
    figure can be better than `speculative`, no matter how clean the
    measurement upstream of it was.
    """
    for entry in _open_entries(fixture):
        for unit in ("usd/day",):
            if entry.recoverable_in(unit) is None:
                continue
            tier = entry.tier_for(unit)
            assert tier == "speculative", (
                f"{entry.entry_id} claims tier {tier!r} on {unit}. The price "
                f"constant is speculative and worst_tier() must carry that "
                f"through to anything derived from it."
            )


def test_worst_tier_is_what_carries_it(fixture):
    """The mechanism, checked directly rather than only through its effect."""
    from detectors.headroom.units import worst_tier

    assert worst_tier("measured") == "measured"
    assert worst_tier("measured", "modeled") == "modeled"
    assert worst_tier("measured", "speculative") == "speculative"
    assert worst_tier("modeled", "speculative") == "speculative"
    assert worst_tier("measured", "modeled", "speculative") == "speculative"
    # Order of arguments must not matter.
    assert worst_tier("speculative", "measured") == "speculative"
    with pytest.raises(ValueError):
        worst_tier()
    with pytest.raises(ValueError):
        worst_tier("probably_fine")


def test_a_clean_counter_does_not_launder_a_guess(fixture):
    """HL-004 is the case the tier system was built for.

    The expiry count is a real counter read: 150 events happened. The dollar
    figure derived from it is a guess stacked on a guess. Both appear in the
    same entry and they must not share a tier.
    """
    entries = {e.entry_id: e for e in _open_entries(fixture)}
    nixl = entries["HL-004-nixl-expiry"]

    assert nixl.recoverable_in("requests/day") == OBSERVED["nixl_expired_24h"]
    assert nixl.tier_for("requests/day") == "measured"
    assert nixl.tier_for("tokens/day") == "speculative"
    assert nixl.tier_for("gpu_seconds/day") == "speculative"
    assert nixl.tier_for("usd/day") == "speculative"


def test_headline_unit_is_the_best_tier_not_the_biggest_number(fixture):
    """§5.4. The report must lead with the strongest claim.

    HL-004's token figure is ~300,000 and its request figure is 150. Leading
    with the bigger number would mean leading with a guess. The ledger leads
    with 150 because that one is a fact.
    """
    from detectors.headroom.units import TIER_ORDER

    entries = {e.entry_id: e for e in _open_entries(fixture)}
    nixl = entries["HL-004-nixl-expiry"]

    assert nixl.unit == "requests/day"
    assert nixl.recoverable_in("tokens/day") > nixl.recoverable_in(
        "requests/day"), "the tokens figure really is the bigger one"

    # And generally: no entry's headline may be worse-tiered than one of its
    # own secondary units.
    for entry in _open_entries(fixture):
        headline_rank = TIER_ORDER.index(entry.tier_for(entry.unit))
        for unit in entry.all_units():
            tier = entry.tier_for(unit)
            if tier is None:
                continue
            assert headline_rank <= TIER_ORDER.index(tier), (
                f"{entry.entry_id} leads with {entry.unit} (tier "
                f"{entry.tier_for(entry.unit)}) while {unit} is better-tiered "
                f"({tier}). The headline must be the strongest claim."
            )


def test_prefix_placement_is_modeled_in_tokens_speculative_in_dollars(fixture):
    """The mixed case, pinned to the expected numbers.

    3.6M tokens/day (filtered + not_picked of the prefill-index producer,
    no haircut since R17) is a model over measured miss-reason counters, so
    `modeled`. The dollar conversion adds two speculative constants, so
    `speculative`. Same entry, two tiers.
    """
    entries = {e.entry_id: e for e in _open_entries(fixture)}
    prefix = entries["HL-001-prefix-placement"]

    assert prefix.unit == "tokens/day"
    assert prefix.recoverable_in("tokens/day") == pytest.approx(
        3_600_000.0, rel=1e-9)
    assert prefix.tier_for("tokens/day") == "modeled"
    assert prefix.tier_for("usd/day") == "speculative"


def test_modeled_entries_show_their_work(fixture):
    """A `modeled` number without visible assumptions is just a number.

    The tier is a claim about provenance. If an entry cannot show the
    assumptions, the arithmetic, and the reason for its tier, the claim is
    unverifiable and the tier is decoration.
    """
    for entry in _open_entries(fixture):
        if entry.tier_for(entry.unit) == "measured":
            continue
        assert entry.assumptions, (
            f"{entry.entry_id} is tier "
            f"{entry.tier_for(entry.unit)} but lists no assumptions"
        )
        assert entry.arithmetic, (
            f"{entry.entry_id} shows no arithmetic. A modeled number must be "
            f"reproducible by hand from its own report."
        )
        assert entry.tier_reason and len(entry.tier_reason) > 30, (
            f"{entry.entry_id} has no substantive tier_reason"
        )
        # Every assumption carries its own confidence, so a reader can see
        # WHICH input is the weak one rather than just that something is.
        for assumption in entry.assumptions:
            assert assumption.confidence in (
                "measured", "modeled", "speculative"), (
                f"{entry.entry_id}: assumption {assumption.key} has "
                f"confidence {assumption.confidence!r}"
            )
            assert assumption.source, (
                f"{entry.entry_id}: assumption {assumption.key} cites no "
                f"source. An unsourced assumption is indistinguishable from a "
                f"number someone typed."
            )


def test_every_speculative_entry_names_the_constant_that_makes_it_so(fixture):
    """Actionable provenance: which constant, and how to improve it."""
    from detectors.headroom.config import CostModel

    cost = CostModel.load(COST_MODEL)
    weakest = {w["key"] for w in cost.weakest_links()}
    assert "cost.usd_per_gpu_hour" in weakest
    assert "throughput.prefill_tokens_per_gpu_second" in weakest

    for link in cost.weakest_links():
        assert link.get("how_to_improve"), (
            f"{link['key']} is flagged as a weakest link but offers no route "
            f"to improving it. A speculative constant nobody can fix is a "
            f"permanent ceiling, and the report should say which it is."
        )
        assert link.get("sensitivity")
        assert link.get("uncertainty")


# ─────────────────────────────────────────────────────────────────────────────
# Arithmetic replay. §6.3.
# ─────────────────────────────────────────────────────────────────────────────

def test_arithmetic_replays_to_the_headline(fixture):
    """Every shown step must reproduce its own stated result.

    This is a check on the package, not on the cluster: a mismatch means the
    displayed work and the displayed answer came from different code paths,
    which is the failure that makes a report untrustworthy in a way no reader
    can detect.
    """
    from detectors.headroom import headroom

    for entry in _open_entries(fixture):
        findings = headroom.replay_check(entry)
        mismatches = [f for f in findings if f["status"] == "mismatch"]
        assert not mismatches, (
            f"{entry.entry_id}: shown work does not reproduce its stated "
            f"results: {mismatches}"
        )
        assert any(f["status"] == "ok" for f in findings), (
            f"{entry.entry_id}: no arithmetic step could be replayed at all. "
            f"A 'skipped' sweep would make this check vacuous."
        )


def test_the_final_step_lands_on_the_headline_value(fixture):
    """§10.3. The last step in the headline unit IS the headline number."""
    for entry in _open_entries(fixture):
        steps = [s for s in entry.arithmetic if s.unit == entry.unit]
        if not steps:
            continue
        stated = entry.recoverable_in(entry.unit)
        assert steps[-1].result == pytest.approx(stated, rel=0.005), (
            f"{entry.entry_id}: last {entry.unit} step gives "
            f"{steps[-1].result} but the headline says {stated}"
        )


def test_replay_detects_a_planted_mismatch(fixture):
    """The replay check must be able to fail.

    A validator that passes everything is worse than no validator, because it
    reports confidence it is not generating. So: break a number by 10% and
    confirm the checker objects.
    """
    from detectors.headroom import headroom

    entries = {e.entry_id: e for e in _open_entries(fixture)}
    prefix = entries["HL-001-prefix-placement"]

    step = prefix.arithmetic[-1]
    broken = type(step)(step.expr, step.substituted,
                        step.result * 1.10, step.unit)
    object.__setattr__(prefix, "arithmetic",
                       tuple(prefix.arithmetic[:-1]) + (broken,))

    findings = headroom.replay_check(prefix)
    mismatches = [f for f in findings if f["status"] == "mismatch"]
    assert mismatches, "a 10% error must be caught"
    assert mismatches[0]["drift"] > headroom.REPLAY_TOLERANCE


def test_replay_tolerance_is_half_a_percent():
    """Tight enough to catch a real error, loose enough for display rounding.

    The shown work is formatted for humans, so a step printed as `0.6053`
    replays slightly off the full-precision value. 0.5% absorbs that and
    nothing larger.
    """
    from detectors.headroom import headroom

    assert headroom.REPLAY_TOLERANCE == 0.005


def test_replay_does_not_use_eval():
    """The validator parses arithmetic; it does not execute source.

    The strings being replayed are built from metric values, and `eval()` on
    anything derived from fetched data is a remote-code-execution path. An AST
    walk with a numeric-only whitelist costs a few lines and removes it.
    """
    import ast
    from pathlib import Path

    # Parsed, not grepped. A source scan trips over the comment that says
    # "deliberately NOT eval()", and a scan loose enough to permit that
    # comment is loose enough to permit the call. The AST knows the
    # difference between a word in a string and a function being called.
    tree = ast.parse(Path(headroom_path()).read_text())
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    for danger in ("eval", "exec", "compile", "__import__"):
        assert danger not in called, (
            f"{danger}() is called in the replay path. The strings being "
            f"replayed are built from fetched metric values, so there must be "
            f"no code-execution path here at all — not even a whitelisted "
            f"one, because whitelists get widened."
        )

    from detectors.headroom import headroom

    # Positive control: arithmetic works, including the formatting the shown
    # work actually uses (underscores, decimals, parentheses, exponents).
    assert headroom._eval_substituted("2 + 3 * 4") == 14
    assert headroom._eval_substituted("41_800_000 * 0.39") == pytest.approx(
        16_302_000.0)
    assert headroom._eval_substituted("(5453568 / 3600) * 2.40") == (
        pytest.approx(3635.712))
    assert headroom._eval_substituted("-2 + 1") == -1

    # Anything that is not arithmetic is refused, not executed.
    for hostile in ("__import__('os').system('true')",
                    "open('/etc/passwd').read()",
                    "(1).__class__.__bases__",
                    "[].__class__",
                    "1 if True else 2",
                    "True",
                    "2 ** 4096"):
        assert headroom._eval_substituted(hostile) is None, (
            f"{hostile!r} must not evaluate"
        )

    # Division by zero is a SKIPPED step, never an inf and never a 0 (§3.1).
    result = headroom._eval_substituted("1 / 0")
    assert result is None, (
        f"got {result!r}; a zero denominator must not produce a number"
    )


def headroom_path() -> str:
    from detectors.headroom import headroom

    return headroom.__file__


# ─────────────────────────────────────────────────────────────────────────────
# Tier caps: sampling and run-level data trust.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_run_level_tier_cap_degrades_everything(fixture):
    """Untrusted data cannot produce a measured number.

    When the EPP reports stale endpoints, routing decisions were made against
    an out-of-date view and every EPP-derived figure inherits that doubt.
    """
    entries = {e.entry_id: e for e in _open_entries(fixture, tier_cap="modeled")}
    nixl = entries["HL-004-nixl-expiry"]
    assert nixl.tier_for("requests/day") == "modeled", (
        "a measured counter read still cannot outrank the trustworthiness of "
        "the run that produced it"
    )


def test_sampled_metrics_cap_at_modeled():
    """A 1% sample is real data, not absent data — but it is not measured.

    The kv_block_* histograms are recorded at --kv-cache-metrics-sample 0.01.
    Extrapolating 100x from a 1% sample is a model, so anything built on them
    caps at `modeled`. Treating them as absent would throw away usable
    information; treating them as measured would overstate it.
    """
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest
    from detectors.headroom.units import cap_tier

    manifest = Manifest.load()
    sampled = manifest.sampled_metrics
    assert sampled, "the manifest must record the sampled metrics"

    for metric, rate in sampled.items():
        assert 0 < rate < 1
        result = guards.check(
            metric, manifest.scope_for(metric), "7d",
            q=lambda pql: 0.0 if pql.startswith("absent") else 100.0,
            manifest=manifest.data, sampled=sampled)
        assert result.state == "sampled"
        assert result.blocks_entry is False, (
            "sampled data is usable; it just cannot be called measured"
        )

    assert cap_tier("measured", "modeled") == "modeled"
    assert cap_tier("speculative", "modeled") == "speculative"
    assert cap_tier("measured", None) == "measured"


# ─────────────────────────────────────────────────────────────────────────────
# Sensitivity: the haircut, and the engine-side ceiling.
# ─────────────────────────────────────────────────────────────────────────────

def test_haircut_sensitivity_spans_the_stated_range(fixture):
    """§14.3, since R17. `filtered` is read only for the producer whose index
    holds the pick's role, so it is small (1% of misses here), and the
    cost model's haircut is 0: the headline is filtered + not_picked. At a
    full haircut only the `not_picked` floor remains. The entry publishes
    both ends."""
    key = "prefix_placement.filtered_inflation_haircut"

    today = _open_by_id(fixture)
    assert today.recoverable_in("tokens/day") == pytest.approx(
        OBSERVED["miss_filtered"] + OBSERVED["miss_not_picked"], rel=1e-9)
    assert today.context_metrics["cap_applied"] is False

    floor = _open_by_id(fixture, overrides={key: 1.00})
    assert floor.recoverable_in("tokens/day") == pytest.approx(
        OBSERVED["miss_not_picked"], rel=1e-9), (
        "at a full haircut only the not_picked floor remains"
    )
    assert floor.recoverable_in("tokens/day") < today.recoverable_in("tokens/day")

    sensitivity = today.context_metrics["haircut_sensitivity"]
    assert sensitivity["haircut_1.0"] == pytest.approx(OBSERVED["miss_not_picked"])
    assert sensitivity["haircut_0.0"] == pytest.approx(3_600_000.0)


def test_the_engine_side_ceiling_caps_the_entry(fixture):
    """You cannot recover more prefill than the engine admits it recomputed.
    With vLLM's local-compute share at 0.1% of 1.5B prompt tokens (1.5M),
    the 3.6M placement figure is clamped to it."""
    fixture.set_series(
        r"sum by \(source\) \(increase\(vllm:prompt_tokens_by_source_total",
        [{"source": "local_compute", "value": OBSERVED["prompt_tokens_24h"] * 0.001},
         {"source": "local_cache", "value": OBSERVED["prompt_tokens_24h"] * 0.999}])
    entry = _open_by_id(fixture)
    assert entry.context_metrics["cap_applied"] is True
    assert entry.recoverable_in("tokens/day") == pytest.approx(
        OBSERVED["prompt_tokens_24h"] * 0.001, rel=1e-9)


def test_the_model_ignores_the_unfixable_miss_reasons(fixture):
    """Only `filtered` and `not_picked` are placement-fixable.

    The other three reasons (lower_tier, peer_lower_tier, uncached) are in the
    fixture specifically so this test can prove the model does not simply sum
    everything it was handed. 40M total misses would be a far more
    impressive headline and a false one.
    """
    entry = _open_by_id(fixture)
    headline = entry.recoverable_in("tokens/day")

    # Nowhere near the 40M total.
    assert headline < OBSERVED["miss_total"] * 0.10

    # Exactly: `filtered` (no haircut since R17) plus `not_picked`. The three
    # unfixable reasons contribute nothing at all.
    expected = OBSERVED["miss_filtered"] + OBSERVED["miss_not_picked"]
    assert headline == pytest.approx(expected, rel=1e-9)

    unfixable = (OBSERVED["miss_lower_tier"]
                 + OBSERVED["miss_peer_lower_tier"]
                 + OBSERVED["miss_uncached"])
    assert unfixable > 36_000_000         # 18M + 0.4M + 18M
    assert headline < OBSERVED["miss_total"] - unfixable + 1


def test_the_producer_that_indexes_the_other_role_is_never_read(fixture):
    """R3/R17. The fixture also holds the decode-index producer's series on
    the same prefill picks: 40M `filtered` tokens and a second copy of every
    prompt. A decode pod can never serve the prefill, so none of it may be
    read: not as filtered, not as prompt tokens (the old sum doubled them,
    and with them the engine-side ceiling)."""
    entry = _open_by_id(fixture)
    mix = entry.context_metrics["reason_mix"]
    assert mix["filtered"] == pytest.approx(OBSERVED["miss_filtered"])
    assert sum(mix.values()) == pytest.approx(OBSERVED["miss_total"])
    assert entry.context_metrics["engine_side_ceiling_tokens_per_day"] == pytest.approx(
        OBSERVED["prompt_tokens_24h"] * OBSERVED["local_compute_share"])
    q1 = next(q for q in entry.queries if q["name"] == "Q1_prompt_tokens")
    assert 'endpoint_role="prefill", plugin_name="approx-prefix-cache-producer"' in q1["promql"]
    assert 'endpoint_role="decode", plugin_name="decode-prefix-producer"' in q1["promql"]


def _open_by_id(fixture, entry_id="HL-001-prefix-placement", **kw):
    ctx = make_ctx(fixture, **kw)
    from detectors.headroom.opportunities import prefix_placement

    if entry_id == "HL-001-prefix-placement":
        return prefix_placement.run(ctx)
    raise AssertionError(entry_id)


def test_an_assumption_nothing_checked_is_not_claimed_as_seen(fixture):
    """An assumption only says `measured`, or that something was seen, when
    the entry read it. HL-002's GPUs per pod come from the cost model and
    are compared with nothing, and neither HL-001 nor HL-002 reads more than
    its one window, so none of these can be `measured` or `Verified`, and
    no "stable across 7d" can be shown."""
    by_entry = {e.entry_id: {a.key: a for a in e.assumptions}
                for e in _open_entries(fixture)}
    checked = {
        "HL-002-prefill-kv-imbalance": (
            "prefill_pods_homogeneous", "window_average_representative"),
        "HL-001-prefix-placement": ("reason_mix_stable_over_window",),
    }
    for entry_id, keys in checked.items():
        assert entry_id in by_entry, f"{entry_id} did not model on the fixture"
        for key in keys:
            a = by_entry[entry_id][key]
            assert a.confidence == "speculative", (entry_id, key, a.confidence)
            assert "Verified" not in a.source, (entry_id, key, a.source)
            assert "7d" not in a.source, (entry_id, key, a.source)
    assert "cost model" in (
        by_entry["HL-002-prefill-kv-imbalance"]["prefill_pods_homogeneous"]
        .source)
