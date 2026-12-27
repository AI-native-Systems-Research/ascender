"""HL-003-request-waste. §4.3. THE DARK ONE.

This is the single most important behaviour in the package, so here is the bug
it exists to prevent, written out in full.

`llm_d_epp_request_outcome_total` is ABSENT wherever the latency predictor
is not enabled. If this model naively ran its two queries:

    Q1 (waste outcomes)  -> absent -> the backend returns an EMPTY RESULT
    Q2 (total requests)  -> N requests/day, a healthy count

    waste_fraction = (empty) / N

Depending on how the client coerces that empty result, this is either an
exception or, much worse, a clean `0`. The ledger would then report "request
waste: 0 GPU-seconds/day, measured", and an operator would reasonably conclude
there is no request waste on the pool.

There is no evidence either way. ABSENT IS NOT ZERO.

Note the shape of the trap: the denominator is perfectly healthy. Many
requests a day, a real number from a real counter. It is the healthy
denominator that makes the fabricated zero look so convincing. A guard on the
denominator alone would have passed.

So: the guard trips, blocks_entry is True, and the harness FORCES a DarkEntry.
DarkEntry has no parameter capable of holding a recoverable number, so the
confident zero is not merely avoided — it is unrepresentable.
"""

from __future__ import annotations

from detectors.headroom.context import RunContext
from detectors.headroom.opportunities.base import (
    ArithmeticStep, Assumption, DarkEntry, GuardResult, Opportunity,
    given_assumptions,
)
from detectors.headroom.errors import ScopeUnavailable
from detectors.headroom.promql import ReplyNotRecordedError, epp_query, render
from detectors.headroom.units import (
    gpu_seconds_to_usd_per_day, prefill_rate, safe_divide, tokens_to_gpu_seconds,
    worst_tier,
)

ENTRY_ID = "HL-003-request-waste"
MODEL_VERSION = "1"

METRICS = (
    "llm_d_epp_request_outcome_total",
    "llm_d_epp_request_total",
    "vllm:e2e_request_latency_seconds",
)

# The pool's vLLM servers. Filled from cluster.yaml (promql.render).
NS = "$VLLM_SELECTOR"


def _absent_check(window: str) -> str:
    """The presence check, scoped. Used for display AND as the stated query."""
    return epp_query(
        "absent_over_time(llm_d_epp_request_outcome_total{$EPP_SELECTOR}["
        + window + "])"
    )

# The latency bucket used by the documented fallback. Declared here as a
# query literal, not as a model constant: it is part of a PromQL string, not
# an input to any arithmetic. vLLM writes each bound as a float, and Prometheus
# keeps that form, so the bucket is "30.0": "30" names no series and the
# fallback is always empty.
SLOW_REQUEST_BUCKET = "30.0"


def _q1_waste_outcomes(lookback: str) -> str:
    """Waste outcomes per day. ABSENT while the latency predictor is off."""
    return epp_query(
        'sum(increase(llm_d_epp_request_outcome_total{$EPP_SELECTOR, '
        'outcome=~"evicted|cancelled"}[' + lookback + "]))"
    )


def _q2_total_requests(lookback: str) -> str:
    """Denominator: total requests, CLIENT-FACING.

    USE THIS COUNTER. The engine-side vLLM success counter is 2x because P/D
    double-counts every request. Getting this wrong halves or doubles every
    per-request figure in the ledger.
    """
    return epp_query(
        "sum(increase(llm_d_epp_request_total{$EPP_SELECTOR}[" + lookback + "]))"
    )


def _fallback_f1(lookback: str) -> str:
    """Fraction of requests slower than 30s. A PROXY, never the headline."""
    count = (
        "sum(increase(vllm:e2e_request_latency_seconds_count{" + NS + "}["
        + lookback + "]))"
    )
    fast = (
        "sum(increase(vllm:e2e_request_latency_seconds_bucket{" + NS
        + ', le="' + SLOW_REQUEST_BUCKET + '"}[' + lookback + "]))"
    )
    return render("(" + count + " - " + fast + ") / " + count)


def _avg_prompt_tokens(lookback: str) -> str:
    return epp_query(
        "sum(increase(llm_d_epp_prefix_prompt_tokens_sum{$EPP_SELECTOR}["
        + lookback + "]))"
        " / sum(increase(llm_d_epp_prefix_prompt_tokens_count{$EPP_SELECTOR}["
        + lookback + "]))"
    )


FALLBACK_LABEL = (
    "PROXY ONLY — this is a latency tail, not a waste rate. It cannot be "
    "converted to GPU-seconds."
)

FALLBACK_REASONS = (
    "A slow request is not a cancelled request. This measures latency, not "
    "abandonment.",
    "vllm:e2e_request_latency_seconds is engine-side, so it carries the same "
    "P/D double-count hazard as the engine-side success counter. Its _count "
    "does not equal llm_d_epp_request_total.",
    "It cannot see a request cancelled DURING prefill — the exact case that "
    "wastes the most GPU time. Such a request never produces an e2e latency "
    "sample at all.",
    "It has no `reason` label, so no action attaches to it.",
)

RECOMMENDED_FIX = (
    "Enable the latency predictor in the EPP config. That single change "
    "lights up five absent metric families at once: request_outcome_total, "
    "request_slo_violation_total, predicted_ttft_seconds, "
    "predicted_tpot_seconds, and prediction_failures_total. Until then, the "
    "cluster's 0% error rate is not evidence of zero waste — it is evidence "
    "of zero visibility."
)


#: The plausible waste rate the dark entry sizes the blind spot with.
PLAUSIBLE_WASTE_RATE = 0.005


def _why_it_matters(total_requests: float | None) -> str:
    """What would go unseen at a plausible waste rate, from the pool's own
    request count when the run read it."""
    tail = " We cannot distinguish 0% from 5%. The ledger refuses to guess."
    if not isinstance(total_requests, (int, float)) or total_requests <= 0:
        return ("Even a 0.5% evicted+cancelled rate would waste prefill work "
                "every day." + tail)
    return (f"At ~{total_requests:,.0f} requests/day, even a 0.5% "
            f"evicted+cancelled rate would be "
            f"~{total_requests * PLAUSIBLE_WASTE_RATE:,.0f} wasted prefills/day."
            + tail)


def run(ctx: RunContext) -> Opportunity | DarkEntry:
    guards: list[GuardResult] = [ctx.guard(m) for m in METRICS]
    outcome_guard = guards[0]

    if outcome_guard.blocks_entry:
        # The fallback is computed for CONTEXT and carried on the dark entry
        # as a clearly-labelled proxy. It is deliberately not a value field.
        context: dict = {}
        try:
            slow_fraction = ctx.query(
                "F1_slow_request_fraction", _fallback_f1(ctx.lookback)).value
            total_requests = ctx.per_day(ctx.query(
                "Q2_total_requests", _q2_total_requests(ctx.lookback)).value)
            context = {
                "fallback_f1_slow_request_fraction": {
                    "value": slow_fraction,
                    "label": FALLBACK_LABEL,
                    "query": _fallback_f1(ctx.lookback),
                    "why_not_the_headline": list(FALLBACK_REASONS),
                },
                "total_requests_per_day": {
                    "value": total_requests,
                    "note": (
                        "The healthy denominator. This is what would have made "
                        "a fabricated zero look convincing: an empty numerator "
                        "over this number coerces to a clean, confident, wrong "
                        "0."
                    ),
                },
            }
        except (ReplyNotRecordedError, ScopeUnavailable):
            # Not a failed fallback. A reply that was never recorded, or an
            # EPP stop, is its own result: the run lists HL-003 as skipped
            # and writes no row. It is never turned into a dark entry.
            raise
        except Exception as exc:  # the fallback is optional context, never load-bearing
            context = {"fallback_f1_unavailable": str(exc)}

        return DarkEntry(
            entry_id=ENTRY_ID,
            title="Request waste (evicted/cancelled) is unmeasurable",
            # Built through epp_query() rather than pasted, so the scope
            # shown to the human is always the scope that actually ran. A
            # hand-written copy drifts the moment traffic moves to a new EPP, and
            # the drift lands in the one field a reader would trust most.
            detection=(
                _absent_check(ctx.absent_window)
                + " == 1 — series absent for the full "
                + ctx.absent_window
                + " window, not zero-valued."
            ),
            detection_mode=(
                "scraped_but_flat"
                if outcome_guard.state == "scraped_but_flat" else "absent"
            ),
            guards=tuple(guards),
            what_we_cannot_see=(
                "How many requests are evicted or cancelled after the GPU has "
                "already started prefill. This work is thrown away and it does "
                "NOT appear in the error rate, which reads 0%."
            ),
            why_it_matters=_why_it_matters(
                (context.get("total_requests_per_day") or {}).get("value")),
            fix=RECOMMENDED_FIX,
            fix_kind="epp_config",
            cost_of_fix=(
                "EPP config change + rollout. Human action, not the ledger's."
            ),
            blocked_entry_id=ENTRY_ID,
            metrics=("llm_d_epp_request_outcome_total",),
            series_count=0,
            absent_over_7d=1,
            detection_query=_absent_check(ctx.absent_window),
            caveats=(
                FALLBACK_LABEL,
                "A 0% error rate on this pool is evidence of zero "
                "visibility, not evidence of zero waste.",
            ),
            # The worked demonstration travels WITH the entry. Computing it
            # and then dropping it on the floor would leave the reader with
            # a bare "metric absent", which reads as "nothing to see here"
            # rather than as "the alternative was a convincing wrong zero".
            # Every figure in here is label-wrapped; see
            # base._validate_dark_context for why that is enforced rather
            # than merely intended.
            context=context,
            model_version=MODEL_VERSION,
        )

    return _live_path(ctx, guards)


def _live_path(ctx: RunContext, guards: list[GuardResult]) -> Opportunity:
    """§4.3.6. Written out now so the arithmetic is reviewed before it is ever
    used. Unreachable while the outcome counter is absent.

    Tier would be `modeled`, not `measured`, because converting a cancelled
    request into GPU-seconds needs an assumption about how far it got.
    """
    lookback = ctx.lookback
    # Q1 and Q2 are totals over the lookback; per_day() makes them counts
    # per day (issue #370).
    wasted_total = ctx.query(
        "Q1_waste_outcomes", _q1_waste_outcomes(lookback)).require_value()
    total_requests_total = ctx.query(
        "Q2_total_requests", _q2_total_requests(lookback)).require_value()
    per_day_steps = ctx.per_day_steps(
        "requests/day", wasted_requests=wasted_total,
        total_requests=total_requests_total)
    wasted_requests = ctx.per_day(wasted_total)
    total_requests = ctx.per_day(total_requests_total)
    avg_tokens = ctx.query(
        "Q5_avg_prompt_tokens", _avg_prompt_tokens(lookback)).require_value()

    # A setting of this model: skipped, saying why, when the cost model
    # leaves it empty. Read after the questions, so a dry run (and the
    # daily recording built from it) still lists them all, and a recorded
    # day can be modelled once the setting is given. The throughput is the
    # owner's: without it the entry keeps its request figure and shows no
    # GPU-second or dollar one.
    fraction = ctx.entry_setting("request_waste.wasted_prefill_fraction")
    rate, no_rate = prefill_rate(ctx.const)
    price = ctx.const("cost.usd_per_gpu_hour")

    waste_rate = safe_divide(wasted_requests, total_requests, what="waste rate")
    wasted_tokens = wasted_requests * avg_tokens * fraction
    gpu_seconds = (tokens_to_gpu_seconds(wasted_tokens, "prefill", ctx.const)
                   if rate is not None else None)

    arithmetic = per_day_steps + [
        ArithmeticStep(
            "waste_rate = wasted_requests / total_requests",
            f"{wasted_requests:.0f} / {total_requests:.0f}",
            waste_rate, "ratio",
        ),
        ArithmeticStep(
            "wasted_tokens = wasted_requests * avg_prompt_tokens "
            "* wasted_prefill_fraction",
            f"{wasted_requests:.0f} * {avg_tokens:.0f} * {fraction}",
            wasted_tokens, "tokens/day",
        ),
    ]
    if gpu_seconds is not None:
        arithmetic.append(ArithmeticStep(
            "gpu_seconds = wasted_tokens / prefill_tokens_per_gpu_second",
            f"{wasted_tokens:.0f} / {rate}",
            gpu_seconds, "gpu_seconds/day",
        ))

    base_tier = "modeled"
    throughput_tier = ctx.const_tier("throughput.prefill_tokens_per_gpu_second")
    price_tier = ctx.const_tier("cost.usd_per_gpu_hour")
    tier_map = {"requests/day": base_tier}
    secondary: dict[str, float] = {}
    if gpu_seconds is not None:
        tier_map["gpu_seconds/day"] = worst_tier(base_tier, throughput_tier)
        secondary["gpu_seconds/day"] = gpu_seconds
    if ctx.wants_dollars and gpu_seconds is not None:
        usd = gpu_seconds_to_usd_per_day(gpu_seconds, ctx.const)
        secondary["usd/day"] = usd
        tier_map["usd/day"] = worst_tier(base_tier, throughput_tier, price_tier)
        arithmetic.append(ArithmeticStep(
            "usd_per_day = (gpu_seconds / 3600) * usd_per_gpu_hour",
            f"({gpu_seconds:.0f} / 3600) * {price}",
            usd, "usd/day",
        ))

    if ctx.tier_cap:
        tier_map = {u: worst_tier(t, ctx.tier_cap) for u, t in tier_map.items()}

    return Opportunity(
        entry_id=ENTRY_ID,
        title="Request waste (evicted/cancelled)",
        category="headroom",
        recoverable=wasted_requests,
        unit="requests/day",
        recoverable_secondary=secondary,
        tier=tier_map["requests/day"],
        tier_reason=(
            "modeled: the outcome counts are measured, but converting a "
            "cancelled request into GPU-seconds needs an assumption about how "
            "far through prefill it got."
        ),
        tier_map=tier_map,
        assumptions=given_assumptions(
            Assumption("wasted_prefill_fraction", fraction, "ratio",
                       "A request cancelled at a uniformly random point in "
                       "prefill averages halfway through it.", "speculative"),
            Assumption("avg_prompt_tokens", avg_tokens, "tokens/request",
                       "Measured from the prefix histogram sum/count",
                       "measured"),
            Assumption("prefill_tokens_per_gpu_second", rate,
                       "tokens/gpu_second", "Declared constant, cost model",
                       "speculative"),
            Assumption("usd_per_gpu_hour", price, "usd/gpu_hour",
                       "Declared constant, cost model", "speculative"),
        ),
        arithmetic=tuple(arithmetic),
        guards=tuple(guards),
        caveats=(
            "This path became live when llm_d_epp_request_outcome_total "
            "appeared. Confirm the latency predictor was enabled deliberately "
            "before trusting the counts.",
        ) + ((no_rate,) if no_rate else ()),
        recommended_action=(
            "Investigate what is evicting or cancelling requests, using the "
            "`outcome` label to attribute it."
        ),
        action_kind="investigate",
        action_is_write=False,
        how_to_verify=(
            "Watch the evicted+cancelled rate against total requests over "
            "subsequent windows."
        ),
        verify_query=_q1_waste_outcomes(lookback),
        queries=tuple(ctx.queries_run),
        context_metrics={"waste_rate": waste_rate},
        model_version=MODEL_VERSION,
    )
