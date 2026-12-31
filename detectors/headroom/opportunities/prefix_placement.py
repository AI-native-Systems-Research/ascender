"""HL-001-prefix-placement. §4.1.

Gap A (predicted / best_predicted) says how well the picker does with the
pods that reach it. Gap B (best_predicted / best_available) says how much of
the best cache hit a filter removed before the picker saw it.

Every prefix question reads each producer only on the picks of the role its
index holds ($PREFILL_INDEX_PRODUCERS, $DECODE_INDEX_PRODUCERS, from the
pool's rules/fitted.yaml; decision R3). Summing every producer, as this model
did before, was wrong twice under a prefill/decode split: a producer whose
index holds decode pods counts every token on decode pods as `filtered` on a
prefill pick (so Gap B read about 0.5 and `filtered` most of the misses), and
every producer records the same prompt, so prompt tokens counted once per
producer. Without the fit's producers the model is skipped, saying why.

The recommended action is plugin ORDERING. This cluster's EPP config has no
scorer weight fields at all, so weight-tuning advice would be advice about a
knob that does not exist.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from detectors.headroom.context import RunContext
from detectors.headroom.opportunities.base import (
    NOT_RECORDED, fact_num, given_assumptions,
    ArithmeticStep, Assumption, DarkEntry, GuardResult, Opportunity,
)
from detectors.headroom.promql import epp_query, render
from detectors.headroom.units import (
    gpu_seconds_to_gpu_hours, gpu_seconds_to_usd_per_day, headline_unit,
    prefill_rate, safe_divide, tokens_to_gpu_seconds, worst_tier,
)

ENTRY_ID = "HL-001-prefix-placement"
HAIRCUT = "prefix_placement.filtered_inflation_haircut"
MODEL_VERSION = "1"

# Every metric this model reads. The harness asserts a guard exists for each.
METRICS = (
    "llm_d_epp_prefix_prompt_tokens",
    "llm_d_epp_prefix_gpu_miss_tokens_total",
    "llm_d_epp_prefix_predicted_cached_tokens",
    "llm_d_epp_prefix_best_predicted_cached_tokens",
    "llm_d_epp_prefix_best_available_cached_tokens",
    "vllm:prompt_tokens_by_source_total",
)

# The producers read: each one only on the picks of the role its index
# holds. plugin_type cannot do this (every producer of the ladder has the
# same type), and no plugin_name is written here: the names come from the
# pool's fit. The two roles are joined with `or`.
PRODUCERS = ("$PREFILL_INDEX_PRODUCERS", "$DECODE_INDEX_PRODUCERS")

# The only two miss reasons that placement can fix.
PLACEMENT_REASONS = ("filtered", "not_picked")


def _matched(metric: str, lookback: str) -> str:
    """`increase(m{EPP, prefill producers}[w]) or increase(m{EPP, decode
    producers}[w])`, for the inside of an aggregation."""
    return " or ".join(
        "increase(" + metric + "{$EPP_SELECTOR, " + sel + "}[" + lookback + "])"
        for sel in PRODUCERS)


def _q1(lookback: str) -> str:
    return epp_query(
        "sum(" + _matched("llm_d_epp_prefix_prompt_tokens_sum", lookback) + ")"
    )


def _q2(lookback: str) -> str:
    return epp_query(
        "sum by (reason) ("
        + _matched("llm_d_epp_prefix_gpu_miss_tokens_total", lookback) + ")"
    )


def _ratio_query(numerator: str, denominator: str, lookback: str) -> str:
    return epp_query(
        "sum(" + _matched(numerator + "_sum", lookback) + ")"
        " / sum(" + _matched(denominator + "_sum", lookback) + ")"
    )


def _q5(lookback: str) -> str:
    return render(
        'sum by (source) (increase('
        'vllm:prompt_tokens_by_source_total{$VLLM_SELECTOR}'
        "[" + lookback + "]))"
    )


def _q6(lookback: str) -> str:
    return epp_query(
        "sum by (endpoint_role, reason) ("
        + _matched("llm_d_epp_prefix_gpu_miss_tokens_total", lookback) + ")"
    )


AFFINITY_DECISIONS = "llm_d_epp_prefix_cache_affinity_filter_decisions_total"


def _q7(lookback: str) -> str:
    """Load-override share of affinity-filter decisions. CONVENTIONS §4.

    One counter, label outcome in {sticky, no_match, load_override}.
    """
    return epp_query(
        "sum(increase(" + AFFINITY_DECISIONS
        + '{$EPP_SELECTOR, outcome="load_override"}[' + lookback + "]))"
        " / sum(increase(" + AFFINITY_DECISIONS + "{$EPP_SELECTOR}["
        + lookback + "]))"
    )


def questions(lookback: str) -> list[tuple[str, str]]:
    """Every question run() asks, by the name it asks it under. Only a test
    uses it (detectors/headroom/tests/test_dry_explore.py), to check that
    the dry run lists each of them; the dry run finds them itself
    (dry_explore.py)."""
    return [
        ("Q1_prompt_tokens", _q1(lookback)),
        ("Q2_miss_by_reason", _q2(lookback)),
        ("Q3_gap_a", _ratio_query("llm_d_epp_prefix_predicted_cached_tokens",
                                  "llm_d_epp_prefix_best_predicted_cached_tokens", lookback)),
        ("Q4_gap_b", _ratio_query("llm_d_epp_prefix_best_predicted_cached_tokens",
                                  "llm_d_epp_prefix_best_available_cached_tokens", lookback)),
        ("Q5_tokens_by_source", _q5(lookback)),
        ("Q6_role_mix", _q6(lookback)),
        ("Q7_override_share", _q7(lookback)),
    ]


def verify_query(lookback: str = "24h") -> str:
    """Gap B should RISE. This is the primary verification number."""
    return _ratio_query(
        "llm_d_epp_prefix_best_predicted_cached_tokens",
        "llm_d_epp_prefix_best_available_cached_tokens",
        lookback,
    )


# The numbers in these words are this run's own measurements (decision R17:
# the old baselines of Gap B and the miss shares measured the sum over every
# prefix producer and are dropped), Gap A's baseline when this run has none,
# and the haircut from the pool's cost model (the one the arithmetic uses).
# They are filled in by words_for(); {name} marks each one.
CAVEATS = (
    "`filtered` is read only for prefix producers whose index holds the role of "
    "the pick, so role filtering is not in it; it still mixes every filter in the "
    "profile (load guards and the affinity filter). The cost model's haircut on "
    "`filtered` is {haircut}. {sensitivity}",
    "Gap A is {gap_a}. THE PICKER IS FINE. Do not spend time on picker tuning.",
    "EPP routing-time misses ({miss_share} of prompt tokens) and engine-side "
    "local_compute ({local_compute}) can disagree. Expected — a routing-time "
    "prediction versus an engine-time fact. The smaller is used as a ceiling.",
    "The fourth rung is precise-producer only. If the producer type ever "
    "changes to approx, this entry must go DARK, not degrade quietly.",
    "Dollar figure rests on two declared constants. See the cost model.",
)

RECOMMENDED_ACTION = (
    "Placement could recover at most {placement} of GPU cache misses: not_picked "
    "{not_picked} (a pod that reached the picker held more of the prompt in GPU "
    "memory than the pod picked) and filtered {filtered} (Gap B = {gap_b}). The "
    "rest are lower-tier and uncached misses, which placement cannot fix. This "
    "cluster's EPP config expresses routing as PLUGIN ORDERING; there is no "
    "per-scorer number to adjust. Any change is a human's, in the EPP config:\n"
    "1. Look at not_picked first: which plugin outranked the pod that held the "
    "cache (the load-based scorers, or the affinity filter's threshold).\n"
    "2. Before changing a filter, confirm which one removes the cache-warm pods: "
    "`filtered` mixes the load guards and the affinity filter.\n"
    "3. Do not touch load_override. It is a small share of affinity "
    "decisions (measured each run; see Q7, load_override_share). It is not "
    "the lever.\n"
    "Gap A should stay near {gap_a}; if it DROPS after a change, revert the "
    "change."
)

HOW_TO_VERIFY = (
    "Watch the not_picked and filtered shares of misses ({placement} together now) "
    "downward, Gap B near {gap_b}, and local_compute from {local_compute} downward. "
    "Guard rail: Gap A must stay at or above 0.98."
)


def _measured(value: Any, fmt: str) -> str:
    return NOT_RECORDED if value is None else format(value, fmt)


def words_for(ctx: RunContext, measured: Optional[Mapping[str, Any]] = None
              ) -> dict[str, str]:
    """The numbers for CAVEATS, RECOMMENDED_ACTION and HOW_TO_VERIFY: this
    run's measurements (`measured`: gap_a, gap_b, the filtered and
    not_picked shares of misses, and the miss and local_compute shares of
    prompt tokens, as fractions), Gap A's baseline when
    the run has no Gap A. A number neither gives reads "not recorded for
    this pool"."""
    m = dict(measured or {})
    filtered, not_picked = m.get("filtered"), m.get("not_picked")
    haircut = ctx.entry_setting(HAIRCUT)
    if filtered is None or not_picked is None:
        sensitivity = ("Sensitivity: how far the entry moves with this one constant is "
                       f"{NOT_RECORDED}.")
        placement = None
    else:
        placement = filtered + not_picked
        sensitivity = (f"Sensitivity: the entry ranges from ~{not_picked:.1%} (a full "
                       f"haircut) to ~{placement:.1%} of misses (none).")
    gap_a = m.get("gap_a")
    return {
        "haircut": f"{haircut:.2f}",
        "sensitivity": sensitivity,
        "gap_a": (_measured(gap_a, ".3g") if gap_a is not None
                  else fact_num(ctx.baseline("prefix-gap-a-picking-loss"))),
        "gap_b": _measured(m.get("gap_b"), ".3g"),
        "filtered": _measured(filtered, ".1%"),
        "not_picked": _measured(not_picked, ".1%"),
        "placement": _measured(placement, ".1%"),
        "local_compute": _measured(m.get("local_compute"), ".1%"),
        "miss_share": _measured(m.get("miss_share"), ".1%"),
    }


def run(ctx: RunContext) -> Opportunity | DarkEntry:
    guards: list[GuardResult] = [ctx.guard(m) for m in METRICS]
    blocking = [g for g in guards if g.blocks_entry]
    if blocking:
        g = blocking[0]
        return DarkEntry(
            entry_id=ENTRY_ID,
            title="Prefix cache placement is unmeasurable",
            detection=g.detail,
            detection_mode="scraped_but_flat"
            if g.state == "scraped_but_flat" else "absent",
            guards=tuple(guards),
            what_we_cannot_see=(
                "Whether cache-warm endpoints are being filtered out before "
                "the picker sees them, and how many prefill tokens that costs."
            ),
            why_it_matters=(
                "Without the prefix ladder there is no way to tell a routing "
                "problem from a filter problem, so no ordering change can be "
                "justified or verified."
            ),
            fix="Restore scraping of the prefix-plugin histograms on the active EPP.",
            fix_kind="epp_config",
            cost_of_fix="Config change plus a rollout.",
            blocked_entry_id=ENTRY_ID,
            metrics=(g.metric,),
            detection_query=g.detail,
            model_version=MODEL_VERSION,
        )

    sampled_cap = "modeled" if any(g.state == "sampled" for g in guards) else None

    lookback = ctx.lookback

    # Step 1. Prompt tokens through the prefix plugin. Q1 and Q2 are totals
    # over the lookback; per_day() makes them counts per day (issue #370).
    prompt_total = ctx.query("Q1_prompt_tokens", _q1(lookback)).require_value()

    # Step 2/3. Miss tokens, split by reason.
    misses_total = ctx.query("Q2_miss_by_reason", _q2(lookback)).labelled("reason")
    if not misses_total:
        raise ValueError(
            "miss counter returned no reason labels; refusing to attribute"
        )
    per_day_steps = ctx.per_day_steps(
        "tokens/day", prompt_tokens=prompt_total,
        total_miss_tokens=sum(misses_total.values()))
    prompt_tokens = ctx.per_day(prompt_total)
    misses_by_reason = {r: ctx.per_day(v) for r, v in misses_total.items()}
    total_misses = sum(misses_by_reason.values())

    filtered = misses_by_reason.get("filtered", 0.0)
    not_picked = misses_by_reason.get("not_picked", 0.0)

    # Gap A and Gap B. Context for the action, not inputs to the number.
    gap_a = ctx.query("Q3_gap_a", _ratio_query(
        "llm_d_epp_prefix_predicted_cached_tokens",
        "llm_d_epp_prefix_best_predicted_cached_tokens", lookback)).value
    gap_b = ctx.query("Q4_gap_b", _ratio_query(
        "llm_d_epp_prefix_best_predicted_cached_tokens",
        "llm_d_epp_prefix_best_available_cached_tokens", lookback)).value

    # Q5. The engine-side cross-check that bounds the model from above.
    by_source = ctx.query("Q5_tokens_by_source", _q5(lookback)).labelled("source")
    source_total = sum(by_source.values())
    local_compute = by_source.get("local_compute", 0.0)
    local_compute_share = (
        safe_divide(local_compute, source_total, what="local_compute share")
        if source_total else None
    )

    role_mix = ctx.query("Q6_role_mix", _q6(lookback)).labelled("endpoint_role")
    override_share = ctx.query("Q7_override_share", _q7(lookback)).value

    # A setting of this model: skipped, saying why, when the cost model
    # leaves it empty. Read after the questions, so a dry run (and the
    # daily recording built from it) still lists them all, and a recorded
    # day can be modelled once the setting is given. The throughput is the
    # owner's: without it the entry keeps its token figure and shows no
    # GPU-second or dollar one.
    haircut = ctx.entry_setting(HAIRCUT)
    rate, no_rate = prefill_rate(ctx.const)
    price = ctx.const("cost.usd_per_gpu_hour")

    # Step 4. Raw placement share.
    raw_placement = filtered + not_picked

    # Step 5. Apply the haircut to the `filtered` share only. not_picked is
    # unambiguous — the picker saw a better option and declined — so it is
    # never discounted.
    kept_filtered = filtered * (1 - haircut)
    adjusted = kept_filtered + not_picked

    # Step 6. Cap by the engine-side ceiling. You cannot save more prefill
    # than the engine admits it recomputed.
    capped = adjusted
    cap_applied = False
    ceiling = None
    if local_compute_share is not None:
        ceiling = prompt_tokens * local_compute_share
        if adjusted > ceiling:
            capped = ceiling
            cap_applied = True

    gpu_seconds = (tokens_to_gpu_seconds(capped, "prefill", ctx.const)
                   if rate is not None else None)

    arithmetic = per_day_steps + [
        ArithmeticStep(
            "prompt_tokens",
            f"{prompt_tokens:.0f}",
            prompt_tokens, "tokens/day",
        ),
        ArithmeticStep(
            "total_miss_tokens = sum(misses by reason)",
            " + ".join(f"{v:.0f}" for v in misses_by_reason.values()),
            total_misses, "tokens/day",
        ),
        ArithmeticStep(
            "raw_placement = filtered + not_picked",
            f"{filtered:.0f} + {not_picked:.0f}",
            raw_placement, "tokens/day",
        ),
        ArithmeticStep(
            "adjusted = filtered * (1 - filtered_inflation_haircut) + not_picked",
            f"{filtered:.0f} * (1 - {haircut}) + {not_picked:.0f}",
            adjusted, "tokens/day",
        ),
    ]
    if ceiling is not None:
        arithmetic.append(ArithmeticStep(
            "engine_ceiling = prompt_tokens * local_compute_share",
            f"{prompt_tokens:.0f} * {local_compute_share:.6f}",
            ceiling, "tokens/day",
        ))
        arithmetic.append(ArithmeticStep(
            "recoverable = min(adjusted, engine_ceiling)",
            f"min({adjusted:.0f}, {ceiling:.0f})",
            capped, "tokens/day",
        ))
    if gpu_seconds is not None:
        arithmetic.append(ArithmeticStep(
            "gpu_seconds = recoverable / prefill_tokens_per_gpu_second",
            f"{capped:.0f} / {rate}",
            gpu_seconds, "gpu_seconds/day",
        ))

    # The token figure is `modeled` because of the haircut. The GPU-second
    # figure runs through a speculative throughput constant, so worst_tier
    # degrades it. The dollar figure runs through a second speculative
    # constant on top of that.
    tokens_tier = "modeled"
    throughput_tier = ctx.const_tier("throughput.prefill_tokens_per_gpu_second")
    price_tier = ctx.const_tier("cost.usd_per_gpu_hour")
    tier_map = {"tokens/day": tokens_tier}
    secondary: dict[str, float] = {}
    if gpu_seconds is not None:
        tier_map["gpu_seconds/day"] = worst_tier(tokens_tier, throughput_tier)
        secondary["gpu_seconds/day"] = gpu_seconds
    if ctx.wants_dollars and gpu_seconds is not None:
        usd = gpu_seconds_to_usd_per_day(gpu_seconds, ctx.const)
        secondary["usd/day"] = usd
        tier_map["usd/day"] = worst_tier(
            tokens_tier, throughput_tier, price_tier)
        arithmetic.append(ArithmeticStep(
            "usd_per_day = (gpu_seconds / 3600) * usd_per_gpu_hour",
            f"({gpu_seconds:.0f} / 3600) * {price}",
            usd, "usd/day",
        ))

    if sampled_cap:
        tier_map = {u: worst_tier(t, sampled_cap) for u, t in tier_map.items()}
    if ctx.tier_cap:
        tier_map = {u: worst_tier(t, ctx.tier_cap) for u, t in tier_map.items()}

    miss_share = (safe_divide(total_misses, prompt_tokens, what="miss share")
                  if prompt_tokens else None)
    words = words_for(ctx, {
        "gap_a": gap_a, "gap_b": gap_b, "local_compute": local_compute_share,
        "miss_share": miss_share,
        "filtered": safe_divide(filtered, total_misses, what="filtered share")
        if total_misses else None,
        "not_picked": safe_divide(not_picked, total_misses, what="not_picked share")
        if total_misses else None})
    caveats = [c.format(**words) for c in CAVEATS]
    if no_rate:
        caveats.append(no_rate)
    if cap_applied:
        caveats.append(
            "The model figure exceeded the engine-side ceiling, so the "
            "ceiling was used. You cannot save more prefill than the engine "
            "admits it computed."
        )

    return Opportunity(
        entry_id=ENTRY_ID,
        title="Prefix cache placement",
        category="headroom",
        recoverable=capped,
        unit="tokens/day",
        recoverable_secondary=secondary,
        tier=tier_map["tokens/day"],
        tier_reason=(
            "modeled, not measured: the headline depends on "
            "filtered_inflation_haircut, which is a judgment call rather than "
            "a measurement. Not speculative either, because every other input "
            "is a real counter read over one request cohort, bounded from "
            "above by an independent engine-side metric."
        ),
        tier_map=tier_map,
        assumptions=given_assumptions(
            Assumption("filtered_inflation_haircut", haircut, "ratio",
                       "From the cost model; 0 since R17, when role filtering "
                       "left `filtered`. `filtered` still mixes every filter.",
                       "speculative"),
            Assumption("reason_mix_stable_over_window", "yes", "boolean",
                       f"Not checked: only the {lookback} window is read",
                       "speculative"),
            Assumption("placement_fixable_reasons",
                       "filtered + not_picked", "set",
                       "Documented reason semantics", "measured"),
            Assumption("four_rungs_one_cohort", "yes", "boolean",
                       "All recorded in one call per request", "measured"),
            Assumption("producers_read_on_their_own_role", "yes", "boolean",
                       "plugin_name and endpoint_role from the pool's fit "
                       "(prefix_producers)", "measured"),
            Assumption("prefill_tokens_per_gpu_second", rate,
                       "tokens/gpu_second", "Declared constant, cost model",
                       "speculative"),
            Assumption("usd_per_gpu_hour", price, "usd/gpu_hour",
                       "Declared constant, cost model", "speculative"),
        ),
        arithmetic=tuple(arithmetic),
        guards=tuple(guards),
        caveats=tuple(caveats),
        recommended_action=RECOMMENDED_ACTION.format(**words),
        action_kind="plugin_ordering",
        action_is_write=True,
        how_to_verify=HOW_TO_VERIFY.format(**words),
        verify_query=verify_query(lookback),
        queries=tuple(ctx.queries_run),
        context_metrics={
            "gap_a_picker_quality": gap_a,
            "gap_b_filter_loss": gap_b,
            "miss_share_of_prompt_tokens": miss_share,
            "local_compute_share_of_prompt_tokens": local_compute_share,
            "load_override_share": override_share,
            "reason_mix": misses_by_reason,
            "endpoint_role_mix": role_mix,
            "raw_placement_tokens_per_day": raw_placement,
            # Whether the engine-side ceiling clamped the answer, and what it
            # was. A reader seeing 19.88M needs to know whether that is the
            # model's own output or the ceiling's — the two mean different
            # things and lead to different next steps. Reported as a value
            # rather than left to the caveat text, because a consumer should
            # never have to parse prose to learn a fact.
            "cap_applied": cap_applied,
            "engine_side_ceiling_tokens_per_day": ceiling,
            "gpu_hours_per_day": (gpu_seconds_to_gpu_hours(gpu_seconds)
                                  if gpu_seconds is not None else None),
            "recoverable_share_of_prompt_tokens": (
                safe_divide(capped, prompt_tokens, what="recoverable share")
                if prompt_tokens else None
            ),
            "haircut_sensitivity": haircut_sensitivity(
                filtered, not_picked, haircut
            ),
        },
        model_version=MODEL_VERSION,
    )


def haircut_sensitivity(filtered: float, not_picked: float,
                        mid_haircut: float) -> dict[str, float]:
    """What the entry becomes at haircut 0.0, the declared value, and 1.0.

    Printed with the entry because this one constant is the dominant
    uncertainty: at 0.0 the entry roughly doubles, at 1.0 it collapses to the
    not_picked floor.
    """
    return {
        "haircut_0.0": filtered + not_picked,
        f"haircut_{float(mid_haircut)}": filtered * (1 - mid_haircut) + not_picked,
        "haircut_1.0": not_picked,
    }
