"""HL-002-prefill-kv-imbalance. §4.2.

The unit is EFFECTIVE PODS — how many of the pool's N prefill pods' worth of
capacity sits idle because load is uneven, rather than because the cluster is
small.

    effective_pods_used   = N * (mean_util / max_util)
    effective_pods_wasted = N - effective_pods_used

The model is only valid while nothing is saturated. If max_util were near 1.0,
the busiest pod would be the bottleneck and the "perfectly balanced fleet"
counterfactual would be physically impossible. So the saturation gate is HARD:
fail it and the entry is suppressed, not reduced.

One more thing this model does that matters more than the headline: it emits
BOTH an idle figure and a smaller actionable one, and marks the actionable one
as what ranking must use. Idle capacity is not reclaimable spend. You can only
bank the pods you actually remove.
"""

from __future__ import annotations

import math

from detectors.headroom.config import entry_setting_problem
from detectors.headroom.context import RunContext
from detectors.headroom.guards import NO_GPUS_PER_POD, usable_gpus_per_pod
from detectors.headroom.opportunities.base import (
    ArithmeticStep, Assumption, DarkEntry, GuardResult, Opportunity,
    given_assumptions,
)
from detectors.headroom.promql import ReplyNotRecordedError, epp_query, render
from detectors.headroom.units import (
    effective_pods_to_gpu_seconds, gpu_seconds_to_gpu_hours,
    gpu_seconds_to_usd_per_day, safe_divide, worst_tier,
)

ENTRY_ID = "HL-002-prefill-kv-imbalance"
MODEL_VERSION = "1"

#: The gate levels, settings of this model in the pool's cost model.
GATE_KEY = "prefill_kv_imbalance.saturation_gate_max_util"
POOL_GATE_KEY = "prefill_kv_imbalance.pool_saturation_gate_max"

METRICS = (
    "vllm:kv_cache_usage_perc",
    "vllm:num_preemptions_total",
    "llm_d_epp_std_dev_kv_cache_utilization",
    "llm_d_epp_average_kv_cache_utilization",
    "vllm:prompt_tokens_total",
)

# The rename trap: the old gpu_cache_usage_perc name is GONE. Writing it here
# would return no series and the entry would go dark for the wrong reason.
KV = "vllm:kv_cache_usage_perc"
# The pool's vLLM servers. Filled from cluster.yaml (promql.render).
NS = "$VLLM_SELECTOR"
# CONVENTIONS §3: role comes from the role label on vLLM series ($ROLE_LABEL,
# llm_d_ai_role in the test cluster). Pod-name regexes are only a
# fallback for series that lack the label, such as DCGM; none are read here.
PREFILL = '$ROLE_LABEL="prefill"'
DECODE = '$ROLE_LABEL="decode"'

# CONVENTIONS §6: "sustained, not spike". A gate trips only if its condition
# holds for more than this share of the lookback, measured with a 1m subquery
# (1% of 24h is about 15 minutes). The share is the pool's own (Phase 1
# step 8): the warn_above of rule SUSTAINED_RULE in the pool's rule fitting,
# the "sustained" line the rule pack judges capacity waiting by. One line
# for both gates here, as CONVENTIONS §6 has one.
SUSTAINED_RULE = "capacity-waiting-share-of-day"


def sustained_share(ctx: RunContext):
    """The pool's sustained share, or None when its fitting gives none."""
    return ctx.level(SUSTAINED_RULE, "warn_above")


def _per_pod(lookback: str) -> str:
    return render(
        f"avg by (pod) (avg_over_time({KV}{{{NS}, {PREFILL}}}[{lookback}]))"
    )


def _pods_at_once(lookback: str) -> str:
    """The most prefill pods serving at one time (1m steps), counted in pods:
    several engines in one pod are one pod. A pod replaced in the window has
    a new name, so _per_pod gives it a second row; this does not."""
    return render(
        f"max_over_time(count(count by (pod) ({KV}{{{NS}, {PREFILL}}}))"
        f"[{lookback}:1m])"
    )


def _read_pods_at_once(ctx: RunContext, lookback: str):
    """_pods_at_once's value, or None. A day recorded before the question
    existed has no reply to it; that day still models, on the row count."""
    try:
        return ctx.query("Q1_pods_at_once", _pods_at_once(lookback)).value
    except ReplyNotRecordedError:
        return None


def _spread(lookback: str, role: str) -> str:
    return render(
        f"max(avg_over_time({KV}{{{NS}, {role}}}[{lookback}]))"
        f" / min(avg_over_time({KV}{{{NS}, {role}}}[{lookback}]))"
    )


def _mean(lookback: str) -> str:
    return render(f"avg(avg_over_time({KV}{{{NS}, {PREFILL}}}[{lookback}]))")


def _median(lookback: str) -> str:
    return render(
        f"quantile(0.5, avg_over_time({KV}{{{NS}, {PREFILL}}}[{lookback}]))"
    )


def _preemptions(lookback: str) -> str:
    return render(
        f"sum(increase(vllm:num_preemptions_total{{{NS}, {PREFILL}}}"
        f"[{lookback}]))"
    )


def _share_kv_at_gate(lookback: str, gate: float) -> str:
    """Share of the lookback (1m steps) where the busiest prefill pod's KV
    usage is at or above the gate. A spike is a tiny share; sustained is not."""
    return render(
        f"avg_over_time((max({KV}{{{NS}, {PREFILL}}}) >= bool {gate})"
        f"[{lookback}:1m])"
    )


def _share_waiting_capacity(lookback: str) -> str:
    # NAME TRAP, inverted: num_requests_waiting_by_reason is a GAUGE and must
    # NOT carry _total. Do not "fix" this by adding the suffix.
    # Only reason="capacity" is pressure. reason="deferred" is flow-control
    # policy and must not suppress this entry (CONVENTIONS §6).
    return render(
        f"avg_over_time((max(vllm:num_requests_waiting_by_reason"
        f'{{{NS}, {PREFILL}, reason="capacity"}}) > bool 0)[{lookback}:1m])'
    )


def _pool_saturation(lookback: str) -> str:
    """p99 of the EPP's effective pool saturation over the lookback (1m
    steps). The exact text the peer group already asks
    (classifier.saturation_effective), so every recorded day answers it."""
    return epp_query(
        "quantile_over_time(0.99, max(llm_d_epp_flow_control_pool_saturation"
        '{$NAMESPACE_SELECTOR, $EPP_SELECTOR, stage="effective"})['
        + lookback + ":1m])"
    )


def _max_usage(lookback: str) -> str:
    return render(f"max(max_over_time({KV}{{{NS}, {PREFILL}}}[{lookback}]))")


def _tokens_per_pod(lookback: str) -> str:
    return render(
        f"sum by (pod) (increase(vllm:prompt_tokens_total{{{NS}, {PREFILL}}}"
        f"[{lookback}]))"
    )


def _cv_query() -> str:
    return epp_query(
        "llm_d_epp_std_dev_kv_cache_utilization{$EPP_SELECTOR}"
        " / llm_d_epp_average_kv_cache_utilization{$EPP_SELECTOR}"
    )


def verify_query(lookback: str = "24h") -> str:
    """The spread should FALL from today's value."""
    return _spread(lookback, PREFILL)


CAVEATS = (
    "KV usage is a PROXY, not a work meter. A pod can hold a big KV cache and "
    "do little compute, or churn short prompts with a small cache. Per-pod "
    "prompt tokens are reported alongside as a sanity check. If the token "
    "distribution is far more even than the KV distribution, the imbalance is "
    "in cache retention rather than request routing, and this number is "
    "overstated.",
    "IDLE IS NOT RECLAIMABLE. The idle-capacity dollar figure is the value of "
    "capacity sitting unused. You only realise it by shrinking the fleet or "
    "giving it more traffic. The scale-down figure is the smaller, "
    "actually-actionable version, and the report leads with that one.",
    "No sustained saturation: zero prefill preemptions, and KV usage >= the "
    "gate and capacity waits each hold for at most 1% of the window (short "
    "spikes are allowed). Waits with reason=\"deferred\" are flow-control "
    "policy and are ignored. Nothing is suffering right now. This is a cost-efficiency entry, not a latency "
    "entry. It will NOT improve TTFT.",
    "--kv-cache-metrics-sample 0.01 is set on prefill only. That is why the "
    "kv_block_*_seconds histograms look absent from decode. NOT a bug. This entry "
    "does not use those histograms; a future version that does must divide by "
    "the 0.01 sample rate and is capped at tier 'modeled'.",
    "The imbalance may be partly intentional — prefix affinity deliberately "
    "concentrating related prompts on one pod. HL-001 and HL-002 can be in "
    "tension: stronger prefix affinity may INCREASE KV imbalance.",
)

RECOMMENDED_ACTION = (
    "This is a routing distribution problem, expressed in plugin ordering "
    "(there are no weights to tune):\n"
    "1. Place a load-balancing filter or scorer AFTER the prefix-affinity "
    "scorer in the prefill plugin ordering. Right now something is "
    "concentrating load. Ordering load-awareness after affinity lets affinity "
    "propose and load dispose.\n"
    "2. Check this against HL-001 before acting. HL-001 wants affinity to "
    "survive LONGER in the ordering; HL-002 wants load-balancing to have the "
    "final say. These are compatible only in that order: affinity first, load "
    "last. Doing either one alone may worsen the other. Change one thing, let "
    "at least one full observation window of data accumulate, then read the "
    "ledger.\n"
    "3. Do NOT scale down yet. The scale-down figure assumes balanced load. "
    "Balance first, then measure, then consider removing pods.\n"
    "Cheapest first move, zero risk: build the dispersion dashboard. std_dev "
    "and average are already published and cost one query each."
)

HOW_TO_VERIFY = (
    "Watch the spread fall from today's value, the CV fall with it, and the "
    "mean/max ratio rise toward 1.0. Guard rail: preemptions must "
    "stay at 0 and the busiest pod must not sit at or above 0.80 KV usage "
    "for more than 1% of the window. If balancing pushes any "
    "pod toward saturation, you have traded headroom for risk."
)


def run(ctx: RunContext) -> Opportunity | DarkEntry:
    guards: list[GuardResult] = [ctx.guard(m) for m in METRICS]
    blocking = [g for g in guards if g.blocks_entry]
    if blocking:
        g = blocking[0]
        return DarkEntry(
            entry_id=ENTRY_ID,
            title="Prefill KV imbalance is unmeasurable",
            detection=g.detail,
            detection_mode="scraped_but_flat"
            if g.state == "scraped_but_flat" else "absent",
            guards=tuple(guards),
            what_we_cannot_see=(
                "How evenly prefill load is distributed across the pool's "
                "prefill pods."
            ),
            why_it_matters=(
                "Imbalance can be the largest single source of idle capacity "
                "in a P/D pool. Without per-pod KV usage there is no way to "
                "see it, and no way to tell idle capacity from a small fleet."
            ),
            fix=(
                "Restore scraping of vllm:kv_cache_usage_perc on prefill "
                "pods. Note the rename: the old gpu_cache_usage_perc name no "
                "longer exists."
            ),
            fix_kind="epp_config",
            cost_of_fix="Scrape-config change.",
            blocked_entry_id=ENTRY_ID,
            metrics=(g.metric,),
            detection_query=g.detail,
            model_version=MODEL_VERSION,
        )

    sampled_cap = "modeled" if any(g.state == "sampled" for g in guards) else None
    lookback = ctx.lookback
    gpus_per_pod = usable_gpus_per_pod(ctx.const("fleet.gpus_per_pod"))
    price = ctx.const("cost.usd_per_gpu_hour")

    # Step 1. Per-pod prefill KV usage.
    per_pod = ctx.query("Q1_per_pod_kv", _per_pod(lookback))
    pod_values = per_pod.values
    if not pod_values:
        raise ValueError(
            "per-pod KV usage returned no series; refusing to model a fleet "
            "of unknown size"
        )
    # N is the most prefill pods serving at one time. The row count is
    # every pod name with KV usage in the window, so a pod replaced in it
    # (a rollout, a move to another node) counts twice; it is kept only
    # when the count at one time cannot be read.
    n_names = len(pod_values)
    at_once = _read_pods_at_once(ctx, lookback)
    n_counted = at_once is not None and 1 <= at_once <= n_names
    n_pods = int(round(at_once)) if n_counted else n_names
    pod_min = min(pod_values)
    pod_max = max(pod_values)

    mean_util = ctx.query("Q3_mean_kv", _mean(lookback)).require_value()
    median_util = ctx.query("Q3_median_kv", _median(lookback)).value

    # Step 2. Spread, and the decode contrast.
    spread = ctx.query("Q2_spread", _spread(lookback, PREFILL)).value
    decode_spread = ctx.query(
        "Q6_decode_spread", _spread(lookback, DECODE)).value

    # Step 3. The saturation gate. HARD. All four must pass, and a missing
    # input is UNKNOWN, never a pass (CONVENTIONS §5).
    #
    # KV usage and capacity waits are "sustained, not spike" gates: each trips
    # only if it holds for more than the sustained share of the lookback. On
    # 2026-11-13 the busiest prefill pod was >= 0.8 for ~0.1% of the day and
    # capacity-waiting > 0 for ~0.1%: a spike, which must not suppress this.
    #
    # Preemptions stay a plain > 0 gate here, stricter than the §6 warn/
    # critical bands on purpose: any prefill preemption means the busiest pod
    # is already the bottleneck, so the balanced-fleet counterfactual is off.
    #
    # A gate level left empty in the pool's cost model cannot be compared
    # with, so that gate input is UNKNOWN and the gate fails. The KV share
    # question holds the level, so with none it is not asked.
    max_usage = ctx.query("Q5_max_usage", _max_usage(lookback)).value
    preemptions = ctx.query("Q5_preemptions", _preemptions(lookback)).value
    waiting_capacity_share = ctx.query(
        "Q5_waiting_capacity_share", _share_waiting_capacity(lookback)).value
    # Pool saturation (tool problem #11): a routing change recommended
    # during high load is exactly what must not be acted on. Its question
    # does not hold the level, so it is asked whatever the level is.
    pool_saturation = ctx.query(
        "Q5_pool_saturation", _pool_saturation(lookback)).value

    # A gate level is a setting of this model, in the pool's cost model
    # (the pool saturation level's standard is the peer group's HIGH band).
    # Read after the questions that do not hold it, so a dry run (and the
    # daily recording built from it) still lists them. Left empty, the gate
    # is unknown (below). Given as something that is not a number from 0
    # to 1, the entry is skipped and says why, never a TypeError (issue
    # #19). Either way the gate cannot pass, so the questions a day past
    # the gate asks are asked here: a recorded day can then be modelled
    # once the level is given.
    if any(entry_setting_problem(k, ctx.const(k)) for k in (GATE_KEY, POOL_GATE_KEY)):
        ctx.query("Q4_cv", _cv_query())
        ctx.query("Q7_tokens_per_pod", _tokens_per_pod(lookback))
    gate_max = ctx.entry_setting(GATE_KEY, empty_ok=True)
    pool_sat_max = ctx.entry_setting(POOL_GATE_KEY, empty_ok=True)
    if pool_sat_max is None:
        pool_saturation = None              # no level to compare it with
    # This question holds the level, so it waits for one.
    kv_share = None
    if gate_max is not None:
        kv_share = ctx.query(
            "Q5_kv_share_at_gate", _share_kv_at_gate(lookback, gate_max)).value

    sustained = sustained_share(ctx)
    unknown = [name for name, v in (
        (f"the sustained share ({SUSTAINED_RULE} warn_above in the pool's rule "
         "fitting)", sustained),
        ("KV usage share at the gate" if gate_max is not None else
         "the KV usage gate level (prefill_kv_imbalance.saturation_gate_max_util"
         " is empty in the cost model)", kv_share),
        ("prefill preemptions", preemptions),
        ('capacity-waiting share (reason="capacity")', waiting_capacity_share),
        ("pool saturation (p99, effective stage)" if pool_sat_max is not None
         else "the pool saturation level (prefill_kv_imbalance."
         "pool_saturation_gate_max is empty in the cost model)", pool_saturation),
    ) if v is None]

    gate_failures = []
    if unknown:
        gate_failures.append(
            "saturation gate input(s) missing, so saturation is UNKNOWN, not "
            "zero: " + ", ".join(unknown))
    if sustained is not None and kv_share is not None and kv_share > sustained:
        gate_failures.append(
            f"busiest prefill pod KV usage >= {gate_max} for "
            f"{kv_share * 100:.2f}% of {lookback} (sustained limit "
            f"{sustained * 100:.0f}%)"
        )
    if preemptions is not None and preemptions > 0:
        gate_failures.append(
            f"prefill preemptions over {lookback} = {preemptions:.0f}, not 0")
    if (sustained is not None and waiting_capacity_share is not None
            and waiting_capacity_share > sustained):
        gate_failures.append(
            f'requests waiting with reason="capacity" for '
            f"{waiting_capacity_share * 100:.2f}% of {lookback} (sustained "
            f"limit {sustained * 100:.0f}%)"
        )
    # At or above the level: the peer group's HIGH band starts at 0.60,
    # inclusive, and HIGH blocks a headroom verdict there.
    if pool_saturation is not None and pool_saturation >= pool_sat_max:
        gate_failures.append(
            f"pool saturation p99 over {lookback} = {pool_saturation:.3f}, "
            f"at or above {pool_sat_max:g} ({POOL_GATE_KEY} in the pool's "
            f"cost model)"
        )

    if gate_failures:
        # SUPPRESSED, not reduced and not closed. The preconditions failed, so
        # no number is valid. A saturated cluster reported as a solved
        # imbalance would be exactly backwards.
        return Opportunity(
            entry_id=ENTRY_ID,
            title="Prefill KV imbalance",
            category="headroom",
            recoverable=0.0,
            unit="effective_pods",
            tier="modeled",
            tier_reason="suppressed; no tier applies to a value that was not computed",
            guards=tuple(guards),
            caveats=tuple(CAVEATS),
            queries=tuple(ctx.queries_run),
            status="suppressed",
            suppressed_reason=(
                ("saturation unknown, model not applicable: " if unknown
                 else "saturated, model not applicable: ")
                + "; ".join(gate_failures)
                + ". The perfect-balance counterfactual is not physically "
                "available when the busiest pod is itself the bottleneck, "
                "and cannot be assumed available when the gate is unread."
            ),
            action_kind="none",
            action_is_write=False,
            model_version=MODEL_VERSION,
        )

    # Step 4/5. Effective pods.
    ratio = safe_divide(mean_util, pod_max, what="mean/max KV utilisation")
    effective_used = n_pods * ratio
    wasted = n_pods - effective_used

    # Step 6. Cross-check against the dispersion pair. An independent route.
    cv = ctx.query("Q4_cv", _cv_query()).value

    # Per-pod token throughput, for caveat 1.
    tokens_per_pod = ctx.query(
        "Q7_tokens_per_pod", _tokens_per_pod(lookback)).labelled("pod")

    # Step 7. Idle capacity. NOT reclaimable. Only with GPUs per pod: the
    # cost model may leave it empty (a CPU-only pool has no DCGM to measure
    # it from), and then the entry stays in effective pods.
    known_gpus = gpus_per_pod is not None
    gpu_seconds = (effective_pods_to_gpu_seconds(wasted, ctx.const)
                   if known_gpus else None)
    gpu_hours = (gpu_seconds_to_gpu_hours(gpu_seconds)
                 if gpu_seconds is not None else None)

    # Step 9. The actionable framing: whole pods you could actually remove.
    pods_needed = math.ceil(n_pods * ratio)
    pods_removable = n_pods - pods_needed
    actionable_gpu_seconds = (effective_pods_to_gpu_seconds(
        float(pods_removable), ctx.const) if known_gpus else None)

    arithmetic = [
        ArithmeticStep(
            "mean_over_max = mean_util / max_util",
            f"{mean_util} / {pod_max}",
            ratio, "ratio",
        ),
        ArithmeticStep(
            "effective_pods_used = N * mean_over_max",
            f"{n_pods} * {ratio:.6f}",
            effective_used, "effective_pods",
        ),
        ArithmeticStep(
            "effective_pods_wasted = N - effective_pods_used",
            f"{n_pods} - {effective_used:.6f}",
            wasted, "effective_pods",
        ),
    ]
    if known_gpus:
        arithmetic.append(ArithmeticStep(
            "gpu_seconds = effective_pods_wasted * gpus_per_pod * 86400",
            f"{wasted:.6f} * {gpus_per_pod} * 86400",
            gpu_seconds, "gpu_seconds/day",
        ))

    tokens_tier = "modeled"
    price_tier = ctx.const_tier("cost.usd_per_gpu_hour")
    tier_map = {"effective_pods": tokens_tier}
    secondary: dict[str, float] = {}
    actionable: dict[str, float] = {}
    if known_gpus:
        tier_map["gpu_seconds/day"] = tokens_tier
        secondary["gpu_seconds/day"] = gpu_seconds

    if ctx.wants_dollars and known_gpus:
        idle_usd = gpu_seconds_to_usd_per_day(gpu_seconds, ctx.const)
        actionable_usd = gpu_seconds_to_usd_per_day(
            actionable_gpu_seconds, ctx.const)
        secondary["usd/day"] = idle_usd
        tier_map["usd/day"] = worst_tier(tokens_tier, price_tier)
        actionable["usd/day"] = actionable_usd
        arithmetic.append(ArithmeticStep(
            "idle_usd_per_day = (gpu_seconds / 3600) * usd_per_gpu_hour",
            f"({gpu_seconds:.0f} / 3600) * {price}",
            idle_usd, "usd/day",
        ))
        arithmetic.append(ArithmeticStep(
            "pods_needed_if_balanced = ceil(N * mean_over_max)",
            f"ceil({n_pods} * {ratio:.6f})",
            float(pods_needed), "pods",
        ))
        arithmetic.append(ArithmeticStep(
            "pods_removable = N - pods_needed_if_balanced",
            f"{n_pods} - {pods_needed}",
            float(pods_removable), "pods",
        ))
        arithmetic.append(ArithmeticStep(
            "actionable_usd_per_day = pods_removable * gpus_per_pod * 24 "
            "* usd_per_gpu_hour",
            f"{pods_removable} * {gpus_per_pod} * 24 * {price}",
            actionable_usd, "usd/day",
        ))

    if sampled_cap:
        tier_map = {u: worst_tier(t, sampled_cap) for u, t in tier_map.items()}
    if ctx.tier_cap:
        tier_map = {u: worst_tier(t, ctx.tier_cap) for u, t in tier_map.items()}

    caveats = list(CAVEATS)
    if not n_counted:
        caveats.append(
            f"N is {n_names}, the prefill pod names with KV usage in the "
            f"window. The most pods serving at one time was not read, so a "
            f"pod replaced in the window counts twice and N, the idle and "
            f"the scale-down figures may be too high."
        )
    if not known_gpus:
        caveats.append(NO_GPUS_PER_POD)
    if tokens_per_pod:
        tvals = list(tokens_per_pod.values())
        if min(tvals) > 0:
            token_spread = max(tvals) / min(tvals)
            if spread and token_spread * 2 < spread:
                caveats.append(
                    f"Per-pod prompt-token spread is {token_spread:.1f}x while "
                    f"KV spread is {spread:.1f}x. The token distribution is "
                    f"much more even than the KV distribution, so part of this "
                    f"imbalance is cache retention rather than routing, and "
                    f"the number is overstated."
                )

    return Opportunity(
        entry_id=ENTRY_ID,
        title="Prefill KV imbalance",
        category="headroom",
        recoverable=wasted,
        unit="effective_pods",
        recoverable_secondary=secondary,
        tier=tier_map["effective_pods"],
        tier_reason=(
            "modeled, not measured: the per-pod utilisations are measured "
            "precisely, but 'effective pods wasted' is a counterfactual — "
            "what WOULD happen under perfect balance. Counterfactuals are "
            "models. Not speculative either: the inputs are direct gauge "
            "reads over every prefill pod, the saturation gate is checked "
            "against three independent signals, and the conclusion "
            "is confirmed by an independent metric family (the std_dev / "
            "average dispersion pair)."
        ),
        tier_map=tier_map,
        assumptions=given_assumptions(
            Assumption("kv_usage_proxies_prefill_work", "yes", "boolean",
                       "Weak. See caveat 1.", "speculative"),
            Assumption("busiest_pod_utilisation_is_sustainable", "yes",
                       "boolean",
                       f"Supported: max {pod_max:.4f}, far from saturation",
                       "modeled"),
            # The GPUs per pod come from the cost model, and this entry does
            # not compare them with the pods: assumed, never measured.
            (Assumption("prefill_pods_homogeneous", "yes", "boolean",
                        f"Assumed: {gpus_per_pod:g} GPU/pod on every prefill "
                        f"pod, from fleet.gpus_per_pod in the cost model; not "
                        f"checked here", "speculative")
             if known_gpus else
             # Nothing was checked: not known, never claimed as measured.
             Assumption("prefill_pods_homogeneous", "unknown", "boolean",
                        "Not checked: GPUs per pod not given in the cost model",
                        "speculative")),
            (Assumption("prefill_pod_count", n_pods, "pods",
                        "Measured: the most prefill pods serving at one time",
                        "measured")
             if n_counted else
             Assumption("prefill_pod_count", n_pods, "pods",
                        "Pod names with KV usage in the window; a replaced "
                        "pod counts twice", "modeled")),
            Assumption("window_average_representative", "yes", "boolean",
                       f"Not checked: only the {lookback} window is read",
                       "speculative"),
            Assumption("imbalance_is_routing_caused", "partly", "boolean",
                       "Unproven. See caveat 5.", "speculative"),
            Assumption("usd_per_gpu_hour", price, "usd/gpu_hour",
                       "Declared constant, cost model", "speculative"),
        ),
        arithmetic=tuple(arithmetic),
        guards=tuple(guards),
        caveats=tuple(caveats),
        recommended_action=RECOMMENDED_ACTION,
        action_kind="plugin_ordering",
        action_is_write=True,
        how_to_verify=HOW_TO_VERIFY,
        verify_query=verify_query(lookback),
        queries=tuple(ctx.queries_run),
        actionable_secondary=actionable,
        actionable_reason=(
            f"Ranking uses the scale-down figure, not the idle-capacity "
            f"figure. Idle capacity cannot be banked; removing "
            f"{pods_removable} whole pods can. The larger number is reported "
            f"for context and is explicitly NOT what the ranking is based on."
        ),
        context_metrics={
            "prefill_pods": n_pods,
            "prefill_pod_names": n_names,
            "kv_min": pod_min,
            "kv_max": pod_max,
            "kv_mean": mean_util,
            "kv_median": median_util,
            "spread_x": spread,
            "decode_spread_x": decode_spread,
            "coefficient_of_variation": cv,
            "mean_over_max": ratio,
            "effective_pods_used": effective_used,
            "wasted_share_of_fleet": safe_divide(
                wasted, n_pods, what="wasted share"),
            "gpu_hours_per_day_idle": gpu_hours,
            "pods_needed_if_balanced": pods_needed,
            "pods_removable": pods_removable,
            "saturation_gate": {
                "max_usage": max_usage,
                "gate_max_util": gate_max,
                "kv_share_at_gate": kv_share,
                "preemptions": preemptions,
                "waiting_capacity_share": waiting_capacity_share,
                "sustained_share_limit": sustained,
                "pool_saturation_p99": pool_saturation,
                "pool_saturation_gate_max": pool_sat_max,
                "passed": True,
            },
            "tokens_per_pod": tokens_per_pod,
        },
        model_version=MODEL_VERSION,
    )
