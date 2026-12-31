"""The ONLY place unit conversion happens. §5.3.

The conversion chain and where it breaks:

    raw counter -> tokens/day -> GPU-seconds/day -> GPU-hours/day -> dollars/day
       SOLID         SOLID          WEAK               trivial         WEAK

Two of those links rest on constants that are not measured on the pool.
worst_tier() is what stops that weakness from being laundered into a
confident-looking number: any conversion through a speculative constant
produces a speculative result, so no dollar figure in this ledger can ever
be tier `measured`.
"""

from __future__ import annotations

from typing import Callable

from detectors.headroom.errors import ValidationError

CANONICAL_UNITS = {
    "tokens/day",        # prefill or decode tokens avoidable per day
    "gpu_seconds/day",   # GPU-seconds burned per day
    "usd/day",           # dollars per day
    "effective_pods",    # pods' worth of idle capacity
    "requests/day",      # count of wasted requests
}

DOLLAR_UNITS = {"usd/day"}

# §10.3: in `tokens_only` mode BOTH of these are omitted from the output, not
# set to null and not set to 0. gpu_seconds/day is excluded alongside the
# dollar unit because getting there requires prefill_tokens_per_gpu_second,
# which is exactly the kind of declared constant tokens_only exists to avoid.
# `effective_pods` stays: it is counted from pod-level gauges, not converted.
GPU_SECOND_UNITS = {"gpu_seconds/day"}

TOKENS_ONLY_OMITTED = DOLLAR_UNITS | GPU_SECOND_UNITS

TIER_ORDER = ["measured", "modeled", "speculative"]


def tokens_to_gpu_seconds(tokens: float, phase: str, const: Callable) -> float:
    """phase must be 'prefill' or 'decode'. They differ by ~55x."""
    if phase == "prefill":
        rate = const("throughput.prefill_tokens_per_gpu_second")   # 2600, speculative
    elif phase == "decode":
        rate = const("throughput.decode_tokens_per_gpu_second")    # 47, modeled
    else:
        raise ValueError(f"phase must be prefill|decode, got {phase!r}")
    return safe_divide(tokens, rate, what=f"{phase} throughput")


def prefill_rate(const: Callable) -> tuple[float | None, str | None]:
    """(the prefill throughput, None) when the cost model gives a usable
    one, a number above 0; else (None, the caveat). The throughput is the
    owner's to give (a literature figure or a benchmark), and the cost draft
    leaves it empty: an entry then shows no GPU-second or dollar figure,
    keeps its token and request figures, and says why. Never a crash and
    never a figure built on a missing rate (issue #19)."""
    from detectors.headroom.config import positive_problem

    rate = const("throughput.prefill_tokens_per_gpu_second")
    if positive_problem(rate) is None:
        return rate, None
    what = ("leaves throughput.prefill_tokens_per_gpu_second empty" if rate is None
            else f"gives throughput.prefill_tokens_per_gpu_second as {rate!r}, not a "
                 f"number above 0")
    return None, (f"The cost model {what}, so this entry shows no GPU-second or "
                  f"dollar figure: those need prefill tokens per GPU-second.")


def gpu_seconds_to_usd_per_day(gpu_seconds: float, const: Callable) -> float:
    return (gpu_seconds / 3600.0) * const("cost.usd_per_gpu_hour")


def effective_pods_to_gpu_seconds(pods: float, const: Callable) -> float:
    return pods * const("fleet.gpus_per_pod") * 86400.0


def per_day_factor(lookback: str) -> float:
    """How many lookbacks make one day: 24 hours over the lookback.

    A count read with `increase(...[lookback])` is the total over the
    lookback, not a count per day. Times this factor it is one (issue #370).
    At the standard 24h lookback the factor is 1. A lookback that is not a
    duration above 0 is a ValidationError, never a factor of 1.
    """
    from detectors.core.timing import TimingError, parse_duration

    try:
        seconds = parse_duration(lookback)
    except TimingError as exc:
        raise ValidationError(f"lookback {lookback!r} is not a duration") from exc
    if not seconds > 0:
        raise ValidationError(f"lookback {lookback!r} is not above 0")
    return 86400.0 / seconds


def gpu_seconds_to_gpu_hours(gpu_seconds: float) -> float:
    return gpu_seconds / 3600.0


def worst_tier(*tiers: str) -> str:
    """A conversion can only be as trustworthy as its worst input.

    This is the rule that keeps dollar figures honest: ANY conversion that
    touches usd_per_gpu_hour (speculative) or
    prefill_tokens_per_gpu_second (speculative) produces a value whose tier
    is AT BEST speculative. So no entry may claim `measured` on a dollar
    figure. Ever.
    """
    if not tiers:
        raise ValueError("worst_tier() needs at least one tier")
    for t in tiers:
        if t not in TIER_ORDER:
            raise ValueError(f"not a tier: {t!r}")
    return max(tiers, key=TIER_ORDER.index)


def cap_tier(tier: str, cap: str | None) -> str:
    """Apply a run-level or sampling-level ceiling to a tier."""
    if cap is None:
        return tier
    return worst_tier(tier, cap)


def best_tier(tier_map: dict[str, str]) -> str:
    """The strongest tier present in a unit->tier map."""
    if not tier_map:
        raise ValueError("best_tier() needs a non-empty map")
    return min(tier_map.values(), key=TIER_ORDER.index)


def headline_unit(tier_map: dict[str, str], prefer: tuple[str, ...] = ()) -> str:
    """Pick the unit the report should lead with.

    The best-tier unit wins, NOT the biggest number. This is deliberate: an
    entry that is `modeled` in tokens/day and `speculative` in usd/day should
    lead with tokens, so the headline is the strongest claim we can make
    rather than the most impressive one.

    `prefer` breaks ties in a stable, declared order.
    """
    if not tier_map:
        raise ValueError("headline_unit() needs a non-empty tier map")
    target = best_tier(tier_map)
    candidates = [u for u, t in tier_map.items() if t == target]
    for unit in prefer:
        if unit in candidates:
            return unit
    return sorted(candidates)[0]


def safe_divide(numerator: float | None, denominator: float | None, what: str = "") -> float:
    """Division that refuses to invent a number.

    Division by zero is an ERROR here. It is never 0 and never inf. A zero
    denominator means we do not know the answer, and 0 is a specific,
    confident, wrong answer. Likewise a None operand: that is an empty query
    result, and substituting anything for it is the bug this package exists
    to prevent.
    """
    label = f" ({what})" if what else ""
    if numerator is None:
        raise ValidationError(
            f"refusing to divide: numerator is missing{label}. An absent "
            f"numerator is not zero."
        )
    if denominator is None:
        raise ValidationError(
            f"refusing to divide: denominator is missing{label}."
        )
    if denominator == 0:
        raise ValidationError(
            f"refusing to divide by zero{label}. The answer is unknown, "
            f"which is not the same as 0 and not the same as infinity."
        )
    return numerator / denominator


def assert_canonical(unit: str) -> str:
    if unit not in CANONICAL_UNITS:
        raise ValidationError(
            f"unit {unit!r} is not canonical. Allowed: {sorted(CANONICAL_UNITS)}"
        )
    return unit
