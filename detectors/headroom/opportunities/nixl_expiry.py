"""HL-004-nixl-expiry. §4.4. The speculative one.

This is the entry the tier system exists for.

The expiry count is a clean counter read. The prompt length is MEASURED. But
the entire conversion from "a KV transfer expired" to "a full prefill was
redone" rests on an unverified causal assumption, and the logs may hold no
matching lines to check it against. We know N things happened. We are
guessing what they cost.

The dollar figure can land at cents a day, which is trivial. That is
precisely why it is a good test of the machinery: if the same chain of
reasoning had produced $4,000/day, a `speculative` tier would be the only
thing stopping someone from reorganising their quarter around it.

The honest summary: a real, unexplained anomaly with an unknown and possibly
tiny cost. And when the pool's pinned `engine_ttl` is -1, which means
infinite, it should not be happening at all: a thing that cannot happen is
happening N times a day. The words say so only then. With a finite TTL some
expiry may be expected, and with none given (the owner has not pinned it
yet) whether it should happen is not known (ttl_words).
"""

from __future__ import annotations

from detectors.headroom.context import RunContext
from detectors.headroom.opportunities.base import (
    NOT_RECORDED, ArithmeticStep, Assumption, DarkEntry, GuardResult, Opportunity,
    given_assumptions,
)
from detectors.headroom.promql import epp_query, render
from detectors.headroom.units import (
    gpu_seconds_to_gpu_hours, gpu_seconds_to_usd_per_day, prefill_rate, safe_divide,
    tokens_to_gpu_seconds, worst_tier,
)

ENTRY_ID = "HL-004-nixl-expiry"
MODEL_VERSION = "1"

METRICS = (
    "vllm:nixl_num_kv_expired_reqs_total",
    "vllm:nixl_num_notifications_after_expiry_total",
    "vllm:nixl_num_failed_transfers_total",
    "llm_d_epp_prefix_prompt_tokens",
    "llm_d_epp_request_total",
)

# The pool's vLLM servers. Filled from cluster.yaml (promql.render).
NS = "$VLLM_SELECTOR"
PRODUCER = 'plugin_type="precise-prefix-cache-producer"'

# NAME TRAP: the llm-d PromQL docs write this WITHOUT _total. The name vLLM
# exports HAS _total. What the exporter serves wins over docs. Do not "fix"
# this suffix back to the upstream spelling.
EXPIRED = "vllm:nixl_num_kv_expired_reqs_total"
NOTIFICATIONS = "vllm:nixl_num_notifications_after_expiry_total"
# Has _total too.
FAILED_TRANSFERS = "vllm:nixl_num_failed_transfers_total"

# CONVENTIONS §6: above the critical level a day is "escalate". The level is
# the pool's own (Phase 1 step 8): the crit_above of rule ESCALATE_RULE in the
# pool's rule fitting, the same number the rule pack judges this counter by.
ESCALATE_RULE = "nixl-kv-expired-reqs"


def escalate_above_per_day(ctx: RunContext):
    """The pool's escalate level (expiries a day), or None when its fitting
    gives none: unknown, never a default."""
    return ctx.level(ESCALATE_RULE, "crit_above")


def _sum(metric: str, lookback: str) -> str:
    return render(f"sum(increase({metric}{{{NS}}}[{lookback}]))")


def _by_pod(metric: str, lookback: str) -> str:
    return render(f"sum by (pod) (increase({metric}{{{NS}}}[{lookback}]))")


def _avg_prompt_tokens(lookback: str) -> str:
    """MEASURED, not guessed. Histogram sum/count, scoped to the active EPP."""
    return epp_query(
        "sum(increase(llm_d_epp_prefix_prompt_tokens_sum{$EPP_SELECTOR, "
        + PRODUCER + "}[" + lookback + "]))"
        " / sum(increase(llm_d_epp_prefix_prompt_tokens_count{$EPP_SELECTOR, "
        + PRODUCER + "}[" + lookback + "]))"
    )


def _total_requests(lookback: str) -> str:
    """EPP counter, not the engine-side one, which double-counts P/D."""
    return epp_query(
        "sum(increase(llm_d_epp_request_total{$EPP_SELECTOR}[" + lookback + "]))"
    )


def verify_query(lookback: str = "24h") -> str:
    return _sum(EXPIRED, lookback)


RECOMMENDED_ACTION = (
    "Do not spend engineering time on cost recovery here — it is a dime a "
    "day. Spend a small amount on understanding it{why_look}.\n"
    "1. Compare the affected pods against the unaffected ones (the per-pod "
    "breakdown lists them). Look for a shared node, NIC, rack, or decode-peer "
    "set. This is a free comparison and the highest-information next step.\n"
    "2. Watch the 7d trend, not the single-window number. The ledger history "
    "keeps both. If the 7d rate climbs past {escalate}, re-rank this entry up "
    "and escalate.\n"
    "3. {ttl_step}\n"
    "4. Confirm the transport-failure bug stays irrelevant by keeping "
    "nixl_num_failed_transfers at 0 in every run."
)

HOW_TO_VERIFY = (
    "Watch the 24h expiry count and the 7d rate. Escalate if the 7d rate "
    "exceeds {escalate}. Also watch that nixl_num_failed_transfers stays 0 — "
    "if it leaves 0, this stops being a bookkeeping curiosity and becomes "
    "upstream issue #3104, which is a different and more serious entry."
)


def pinned_engine_ttl(ctx: RunContext):
    """The pool's pinned engine_ttl, or None when its cost model does not
    give it. A pinned value is `{value: ..., verified_on: ...}`, or a bare
    value (the same reading as CostModel.pinned_constants)."""
    body = ctx.const_or("pinned_config.values.engine_ttl", None)
    if isinstance(body, dict):
        return ctx.const_or("pinned_config.values.engine_ttl.value", None)
    return body


def _infinite(ttl) -> bool:
    return not isinstance(ttl, bool) and isinstance(ttl, (int, float)) and ttl == -1


def ttl_words(ttl) -> dict[str, str]:
    """The words that depend on the pinned TTL: an expiry is a puzzle only
    when the TTL is infinite (-1); with a finite one it may be the TTL at
    work; with none given, which of the two is not known."""
    if _infinite(ttl):
        return {
            "why_look": (", because an unexplained expiry with an infinite TTL "
                         "means the TTL is not the mechanism doing the expiring"),
            "ttl_step": ("Do NOT raise engine_ttl. It is already infinite. Whatever "
                         "is expiring these requests is not reading that setting."),
            "puzzle": ("it should not be happening at all with an infinite "
                       "engine_ttl, and 'a thing that cannot happen is happening "
                       "~{n} times a day' is worth understanding before it scales."),
            "dark_why": ("engine_ttl is -1, meaning infinite. Expiry should be "
                         "impossible. Without the counter there is no way to know "
                         "whether it is happening."),
        }
    if ttl is None:
        return {
            "why_look": (". The pool's cost model does not give engine_ttl, so "
                         "whether these expiries should happen at all is not known: "
                         "with an infinite TTL (-1) they should not"),
            "ttl_step": ("Do not change engine_ttl before its value is known. Read "
                         "it from the connector's config and give it in the pool's "
                         "cost model (pinned_config.values.engine_ttl)."),
            "puzzle": ("engine_ttl is not given, so whether ~{n} expiries a day "
                       "should happen at all is not known; that is worth finding "
                       "out before it scales."),
            "dark_why": ("Expired KV transfers force prefill to be redone. Without "
                         "the counter there is no way to know whether it is "
                         "happening (and engine_ttl is not given in the pool's "
                         "cost model, so whether it should is not known either)."),
        }
    return {
        "why_look": (f": engine_ttl is pinned at {ttl}, so check whether these "
                     f"expiries are that TTL at work or something else"),
        "ttl_step": (f"Before changing engine_ttl, check the expired transfers "
                     f"against its pinned value ({ttl}). This tool does not read "
                     f"the live setting."),
        "puzzle": (f"with engine_ttl pinned at {ttl} some expiry may be expected; "
                   "whether ~{n} a day is that TTL at work is worth checking "
                   f"before it scales."),
        "dark_why": (f"engine_ttl is pinned at {ttl}. Without the counter there is "
                     f"no way to know whether KV transfers expire and force "
                     f"prefill to be redone."),
    }


def run(ctx: RunContext) -> Opportunity | DarkEntry:
    guards: list[GuardResult] = [ctx.guard(m) for m in METRICS]
    escalate = escalate_above_per_day(ctx)
    # The pinned TTL is the owner's: without it the words say it is not known.
    engine_ttl = pinned_engine_ttl(ctx)
    ttl = ttl_words(engine_ttl)
    words = {"escalate": (f"{escalate:g}/day" if escalate is not None else
                          f"the pool's critical level ({NOT_RECORDED})"),
             "why_look": ttl["why_look"], "ttl_step": ttl["ttl_step"]}

    # nixl_num_failed_transfers_total is guard: optional and sits at zero here, so
    # a flat-counter verdict on it must not black out the entry. That is
    # expected-and-fine, not a blind spot.
    blocking = [
        g for g in guards
        if g.blocks_entry and g.metric != FAILED_TRANSFERS
    ]
    if blocking:
        g = blocking[0]
        return DarkEntry(
            entry_id=ENTRY_ID,
            title="NIXL KV expiry is unmeasurable",
            detection=g.detail,
            detection_mode="scraped_but_flat"
            if g.state == "scraped_but_flat" else "absent",
            guards=tuple(guards),
            what_we_cannot_see=(
                "Whether KV transfers between prefill and decode are expiring "
                "and forcing prefill to be redone."
            ),
            why_it_matters=ttl["dark_why"],
            fix="Restore scraping of the NIXL counters on prefill pods.",
            fix_kind="vllm_flag",
            cost_of_fix="Scrape-config change.",
            blocked_entry_id=ENTRY_ID,
            metrics=(g.metric,),
            detection_query=g.detail,
            model_version=MODEL_VERSION,
        )

    lookback = ctx.lookback

    # Step 1. Expired requests. Q1, Q3, Q4 and Q6 are totals over the
    # lookback; per_day() makes them counts per day (issue #370).
    expired_total = ctx.query("Q1_expired", _sum(EXPIRED, lookback)).require_value()
    expired = ctx.per_day(expired_total)
    expired_by_pod = ctx.query(
        "Q2_expired_by_pod", _by_pod(EXPIRED, lookback)).labelled("pod")
    # Every pod that serves the counter has a row, at 0 when nothing expired
    # there. Only a pod with an expiry is affected; the rest are the
    # unaffected ones the recommended action compares them against.
    affected = sorted(p for p, v in expired_by_pod.items() if v > 0)
    unaffected = sorted(p for p, v in expired_by_pod.items() if not v > 0)
    expired_7d = ctx.query("Q7_expired_7d", _sum(EXPIRED, "7d"), "7d").value

    # Step 2. Rule out the transport-failure bug.
    failed = ctx.per_day(ctx.query(
        "Q4_failed_transfers", _sum(FAILED_TRANSFERS, lookback)).value)
    notifications = ctx.per_day(ctx.query(
        "Q3_notifications", _sum(NOTIFICATIONS, lookback)).value)

    # Step 4. Average prompt length. MEASURED.
    avg_tokens = ctx.query(
        "Q5_avg_prompt_tokens", _avg_prompt_tokens(lookback)).require_value()

    total_requests = ctx.per_day(ctx.query(
        "Q6_total_requests", _total_requests(lookback)).value)

    # A setting of this model: skipped, saying why, when the cost model
    # leaves it empty. Read after the questions, so a dry run (and the
    # daily recording built from it) still lists them all, and a recorded
    # day can be modelled once the setting is given. The throughput is the
    # owner's: without it the entry shows no GPU-second or dollar figure.
    reprefills_per_expiry = ctx.entry_setting("nixl_expiry.reprefills_per_expiry")
    rate, no_rate = prefill_rate(ctx.const)
    price = ctx.const("cost.usd_per_gpu_hour")

    # Step 3/5. Duplicate prefill tokens.
    reprefills = expired * reprefills_per_expiry
    duplicate_tokens = reprefills * avg_tokens

    # Step 6/7.
    gpu_seconds = (tokens_to_gpu_seconds(duplicate_tokens, "prefill", ctx.const)
                   if rate is not None else None)
    gpu_hours = (gpu_seconds_to_gpu_hours(gpu_seconds)
                 if gpu_seconds is not None else None)

    arithmetic = ctx.per_day_steps("requests/day", expired=expired_total) + [
        ArithmeticStep(
            "re_prefills = expired * reprefills_per_expiry",
            f"{expired:.0f} * {reprefills_per_expiry}",
            reprefills, "requests/day",
        ),
        ArithmeticStep(
            "duplicate_tokens = re_prefills * avg_prompt_tokens",
            f"{reprefills:.0f} * {avg_tokens:.0f}",
            duplicate_tokens, "tokens/day",
        ),
    ]
    if gpu_seconds is not None:
        arithmetic.append(ArithmeticStep(
            "gpu_seconds = duplicate_tokens / prefill_tokens_per_gpu_second",
            f"{duplicate_tokens:.0f} / {rate}",
            gpu_seconds, "gpu_seconds/day",
        ))

    # The expiry COUNT is measured. Everything downstream of the causal
    # assumption is speculative, and worst_tier is what carries that forward
    # rather than letting the clean counter read lend its credibility to the
    # conversion.
    causal_tier = "speculative"
    throughput_tier = ctx.const_tier("throughput.prefill_tokens_per_gpu_second")
    price_tier = ctx.const_tier("cost.usd_per_gpu_hour")
    tier_map = {
        "requests/day": "measured",
        "tokens/day": worst_tier("measured", causal_tier),
    }
    secondary: dict[str, float] = {"tokens/day": duplicate_tokens}
    if gpu_seconds is not None:
        tier_map["gpu_seconds/day"] = worst_tier("measured", causal_tier,
                                                 throughput_tier)
        secondary["gpu_seconds/day"] = gpu_seconds
    if ctx.wants_dollars and gpu_seconds is not None:
        usd = gpu_seconds_to_usd_per_day(gpu_seconds, ctx.const)
        secondary["usd/day"] = usd
        tier_map["usd/day"] = worst_tier(
            "measured", causal_tier, throughput_tier, price_tier)
        arithmetic.append(ArithmeticStep(
            "usd_per_day = (gpu_seconds / 3600) * usd_per_gpu_hour",
            f"({gpu_seconds:.4f} / 3600) * {price}",
            usd, "usd/day",
        ))

    if ctx.tier_cap:
        tier_map = {u: worst_tier(t, ctx.tier_cap) for u, t in tier_map.items()}

    notification_ratio = (
        safe_divide(notifications, expired, what="notification ratio")
        if notifications is not None and expired else None
    )
    expired_7d_per_day = (expired_7d / 7) if expired_7d is not None else None
    request_share = (
        safe_divide(expired, total_requests, what="expiry share of requests")
        if total_requests else None
    )

    caveats = [
        "THE DOLLAR FIGURE CAN BE SMALL WHILE THE MYSTERY IS NOT. Rank it by "
        "its dollars. But " + ttl["puzzle"].replace("{n}", f"{expired:.0f}"),
        "COUNTER-ONLY VISIBILITY. The counters do not say why. Unless the logs "
        "hold matching lines, there is no way to confirm the causal chain "
        "without a code read or a vendor conversation.",
        "If the expiries sit on prefill only, on a subset of pods, that "
        "pattern suggests a per-pod condition (node, NIC, peer topology), not "
        "a global config problem.",
        (f"engine_ttl is {engine_ttl}, a PINNED constant and not a live read: "
         f"this tool does not read the connector's config. If someone changed "
         f"the TTL, this entry's central puzzle evaporates and the ledger "
         f"would not know." if engine_ttl is not None else
         "engine_ttl is not given in the pool's cost model "
         "(pinned_config.values.engine_ttl), and this tool does not read the "
         "connector's config: whether expiry should happen at all is not known "
         "for this pool."),
    ]
    if no_rate:
        caveats.append(no_rate)
    if expired_7d_per_day is not None and expired_7d_per_day > expired:
        caveats.append(
            f"Today's {expired:.0f} is BELOW the 7d average of "
            f"{expired_7d_per_day:.0f}/day. The rate is uneven. Do not read a "
            f"single window as the level."
        )
    if notification_ratio is not None:
        caveats.append(
            f"The {notification_ratio:.1f}:1 notification-to-expiry ratio "
            f"suggests a bookkeeping race, not transport failure. Consistent "
            f"with failed transfers = 0."
        )
    if failed and failed > 0:
        caveats.append(
            f"nixl_num_failed_transfers is {failed:.0f}, NOT 0. This is no "
            f"longer a bookkeeping curiosity — upstream issue #3104 may now "
            f"be in play, which is a different and more serious problem."
        )

    return Opportunity(
        entry_id=ENTRY_ID,
        title="NIXL KV expiry forcing re-prefills",
        category="headroom",
        # HEADLINE IS requests/day, NOT tokens/day. §5.4: the headline unit is
        # the BEST-TIER unit, not the biggest number. `requests/day` is a
        # clean counter read — N expiries happened, that is a fact. Every
        # other unit here is speculative because it passes through
        # reprefills_per_expiry, which nobody verified. So the report leads
        # with "N forced re-prefills/day" and relegates the token and dollar
        # figures to secondary. Leading with tokens would trade a fact for
        # a bigger-looking guess.
        recoverable=reprefills,
        unit="requests/day",
        recoverable_secondary=secondary,
        tier=tier_map["requests/day"],
        tier_reason=(
            "measured in requests/day and speculative in every unit below "
            "that. The expiry count is a clean counter read and the prompt "
            "length is measured, but the entire conversion from 'expiry' to "
            "'full re-prefill' rests on an unverified causal assumption with "
            "no log line to check it against. We know the events happened. "
            "We are guessing what they cost."
        ),
        tier_map=tier_map,
        assumptions=given_assumptions(
            Assumption("reprefills_per_expiry", reprefills_per_expiry,
                       "re-prefills/expiry",
                       "UNVERIFIED. Could be a partial re-prefill, a failed "
                       "request, or a silent retry. Without matching log "
                       "lines we cannot check.", "speculative"),
            Assumption("avg_prompt_tokens", avg_tokens, "tokens/request",
                       "MEASURED from prefix_prompt_tokens_sum/_count",
                       "measured"),
            Assumption("expired_requests_have_average_prompts", "yes",
                       "boolean",
                       "Unverified. Long prompts may expire more often "
                       "(longer transfer window), which would make this an "
                       "UNDERestimate.", "speculative"),
            Assumption("engine_ttl", engine_ttl, "seconds",
                       "PINNED constant; this tool does not read the "
                       "connector's config to re-derive it.", "modeled"),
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
        action_kind="investigate",
        action_is_write=False,
        how_to_verify=HOW_TO_VERIFY.format(**words),
        verify_query=verify_query(lookback),
        queries=tuple(ctx.queries_run),
        context_metrics={
            "expired_per_day": expired,
            "expired_7d_total": expired_7d,
            "expired_7d_per_day": expired_7d_per_day,
            "notifications_after_expiry": notifications,
            "notification_to_expiry_ratio": notification_ratio,
            "failed_transfers": failed,
            "avg_prompt_tokens": avg_tokens,
            "expiry_share_of_requests": request_share,
            "affected_pods": affected,
            "affected_pod_count": len(affected),
            "unaffected_pods": unaffected,
            "gpu_hours_per_day": gpu_hours,
            "escalate_above_per_day": escalate,
        },
        model_version=MODEL_VERSION,
    )
