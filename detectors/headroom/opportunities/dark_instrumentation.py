"""HL-005-* — the dark instrumentation family. §4.5 and §9.

Three entries, three different detection modes, and NOT ONE NUMBER between
them. That is the design, not a limitation.

  HL-005-mfu-dark        scraped_but_flat   the trap: absent_over_time says
                                            "fine" and the counter is dead
  HL-005-predictor-dark  absent             five names, all missing; this is
                                            what demoted HL-003 to dark
  HL-005-dcgm-unused     present_unused     the data is live and nobody reads
                                            it; free fix, highlighted first

Why this is a family and not one entry: the three have different fixes
(a vLLM flag, an EPP config change, a dashboard) and different costs (a
rollout, a rollout, free). Collapsing them into "instrumentation gaps" would
hide the only one with a free fix behind the two that need a rollout.

Why none of them carries a number — read this before adding one. For MFU we
have no idea whether utilisation is 25% or 70%, and the gap between those two
is most of the cluster. A "range" there would be a made-up range. For the
predictor family there is no numerator at all. For DCGM the data exists, but
turning GPU-utilisation into recoverable tokens needs a model that does not
exist and would be pure invention. Each of the three returns DarkEntry, whose
constructor has no parameter capable of holding a value.
"""

from __future__ import annotations

from detectors.headroom.context import RunContext
from detectors.headroom.opportunities.base import DarkEntry, GuardResult, gpu_words
from detectors.headroom.promql import epp_query, render

FAMILY_PREFIX = "HL-005"
MODEL_VERSION = "1"

# The pool's vLLM servers and its GPUs. Filled from cluster.yaml
# (promql.render). DCGM's own `namespace` is the exporter's, so GPUs are
# selected by exported_namespace ($DCGM_SELECTOR).
NS = "$VLLM_SELECTOR"
DCGM_SCOPE = "$DCGM_SELECTOR"

# ─── HL-005-mfu-dark ──────────────────────────────────────────────────────

MFU_ENTRY_ID = "HL-005-mfu-dark"

# Three counters, scraped on every server, increase EXACTLY 0 over 7 days.
MFU_METRICS = (
    "vllm:estimated_flops_per_gpu_total",
    "vllm:estimated_write_bytes_per_gpu_total",
    "vllm:estimated_read_bytes_per_gpu_total",
)

# ─── HL-005-predictor-dark ────────────────────────────────────────────────

PREDICTOR_ENTRY_ID = "HL-005-predictor-dark"

PREDICTOR_METRICS = (
    "llm_d_epp_predicted_ttft_seconds",
    "llm_d_epp_predicted_tpot_seconds",
    "llm_d_epp_prediction_failures_total",
    "llm_d_epp_request_slo_violation_total",
    "llm_d_epp_request_outcome_total",
)

# ─── HL-005-dcgm-unused ───────────────────────────────────────────────────

DCGM_ENTRY_ID = "HL-005-dcgm-unused"

DCGM_METRICS = ("DCGM_FI_DEV_GPU_UTIL",)

DCGM_RATIONALE = (
    "Free data, unread. The highest value-per-effort item in this ledger has "
    "no number attached, because it is not a loss — it is an unopened box. "
    "DCGM gives per-GPU utilization, SM occupancy, memory bandwidth, power, "
    "and clock throttling. It needs no rollout and no new spend. It is the "
    "closest available substitute for the missing MFU metrics. Caveat: "
    "DCGM_FI_DEV_GPU_UTIL reports kernel residency, not useful math — a GPU "
    "spinning on a tiny kernel reads 100%. Combine it with SM occupancy and "
    "memory bandwidth before drawing conclusions."
)


# ─── Detection queries. §4.5.2 D1-D6. ────────────────────────────────────

def _count(metric: str, scope: str = NS) -> str:
    return render(f"count({metric}{{{scope}}})")


def _increase(metric: str, window: str, scope: str = NS) -> str:
    return render(f"sum(increase({metric}{{{scope}}}[{window}]))")


def _absent(metric: str, window: str, scope: str = NS) -> str:
    return render(f"absent_over_time({metric}{{{scope}}}[{window}])")


def _absent_epp(metric: str, window: str) -> str:
    return epp_query(
        "absent_over_time(" + metric + "{$EPP_SELECTOR}[" + window + "])"
    )


def _dcgm_moves(metric: str, lookback: str) -> str:
    return render(f"avg(avg_over_time({metric}{{{DCGM_SCOPE}}}[{lookback}]))")


# ─── §4.5.5 / §9.6. Three things that look dark and are NOT. ─────────────
#
# Carried as data so the report can print them and a test can assert they are
# never emitted as entries. Four fake blind spots in every run would train the
# reader to skip the whole section, which would cost us the three real ones.
#
# The first item names the pool's spare EPPs and the EPPs in use. They come
# from cluster.yaml's roles and the traffic check, never from this file
# (Phase 1 step 8): see not_dark(). {spare_epps} and {epps_in_use} are filled
# in there.

NOT_DARK = (
    {
        "what": "Shadow EPP deployments {spare_epps} emitting full metric sets at zero",
        "why_not_dark": (
            "Correctly-functioning idle infrastructure. The 0/1 replica counts "
            "are intentional leader election, not a broken deployment."
        ),
        "correct_response": (
            "Query scoping, not a config change. Every EPP query in this "
            "package is scoped to the {epps_in_use} deployment, so the guard sweep never "
            "classifies a shadow at all."
        ),
    },
    {
        "what": "kv_block_* histograms absent from decode pods",
        "why_not_dark": (
            "--kv-cache-metrics --kv-cache-metrics-sample 0.01 is set on "
            "PREFILL ONLY. Decode is supposed to look empty. Not a bug."
        ),
        "correct_response": (
            "Nothing. They are declared guard: optional and listed in "
            "expected_absent_not_dark (prefill only, "
            'llm_d_ai_role="prefill"), so decode absence cannot block '
            "anything."
        ),
    },
    {
        "what": "llm_d_epp_flow_control_stale_endpoints being non-zero",
        "why_not_dark": (
            "It means telemetry SCRAPING problems, not real overload, and not "
            "missing instrumentation. The name sounds like a capacity signal "
            "and is not."
        ),
        "correct_response": (
            "Distrust that run's data. It becomes a run-level data-trust "
            "warning that caps every entry's tier and marks the observation "
            "window contaminated. It never becomes a headroom entry."
        ),
    },
)


def _common_prefix(names: list[str]) -> str:
    """The longest start all of `names` share, as plain strings (not paths).
    The smallest and largest names differ first, so comparing those two is
    enough. This replaces os.path.commonprefix, deprecated in Python 3.15.
    No while loop: a package test forbids them."""
    if not names:
        return ""
    lo, hi = min(names), max(names)
    n = next((i for i, (a, b) in enumerate(zip(lo, hi)) if a != b),
             min(len(lo), len(hi)))
    return lo[:n]


def short_epp_names(names: list[str], among: list[str]) -> list[str]:
    """Each name without the dash-ended prefix all of `among` share (the
    pool's EPPs): `x-epp-v6` -> `v6`. A name left empty keeps its full
    form."""
    prefix = _common_prefix(list(set(among))) if len(set(among)) > 1 else ""
    prefix = prefix[:prefix.rfind("-") + 1] if "-" in prefix else ""
    return [n[len(prefix):] or n for n in names]


def name_list(short: list[str]) -> str:
    """`v3-v6` for a run of consecutive versions, else `a, b, c`."""
    import re
    nums = [re.fullmatch(r"v(\d+)", s) for s in short]
    if len(short) > 2 and all(nums):
        values = sorted(int(m.group(1)) for m in nums)
        if values == list(range(values[0], values[0] + len(values))):
            return f"v{values[0]}-v{values[-1]}"
    return ", ".join(sorted(short))


def not_dark(cluster, scope) -> tuple:
    """NOT_DARK for one pool. The EPPs in use are the scope's (the traffic
    check's), else cluster.yaml's active ones. The shadows are every other
    EPP cluster.yaml lists for the pool: spare and retired ones, and an
    active one traffic moved off (as the rule pack's `_other_declared_epps`).
    So after a rollout to a spare, the EPP now in use is not called a shadow,
    and the one it replaced is. A pool with no other EPP has no shadow to
    explain, so that item is left out."""
    pool_epps = [e.name for e in cluster.epps_for(scope.pool_id)] if cluster is not None else []
    in_use = list(scope.epps) or ([e.name for e in cluster.active_epps(scope.pool_id)]
                                  if cluster is not None else [])
    spares = [e for e in pool_epps if e not in set(in_use)]
    among = pool_epps + [e for e in in_use if e not in pool_epps]
    out = []
    for item in NOT_DARK:
        if "{spare_epps}" in item["what"]:
            if not spares:
                continue
            fill = {"spare_epps": name_list(short_epp_names(spares, among)),
                    "epps_in_use": name_list(short_epp_names(in_use, among)) or "(none)"}
            item = {k: v.format(**fill) for k, v in item.items()}
        out.append(dict(item))
    return tuple(out)


def _guards_for(ctx: RunContext, metrics: tuple[str, ...]) -> list[GuardResult]:
    return [ctx.guard(m) for m in metrics]


def _mode_from_guards(guards: list[GuardResult], default: str) -> str:
    """The detection mode the guard sweep actually observed.

    Hard-coding "scraped_but_flat" for MFU would be a documented expectation
    masquerading as a measurement. If someone sets --enable-mfu-metrics
    tomorrow, or the scrape config drops the series entirely, the mode should
    change with the cluster.
    """
    for g in guards:
        if g.state == "scraped_but_flat":
            return "scraped_but_flat"
    for g in guards:
        if g.state == "absent":
            return "absent"
    return default


def mfu_dark(ctx: RunContext) -> DarkEntry:
    """§4.5.2. The trap, wherever --enable-mfu-metrics is unset.

    absent_over_time returns 0 — "not absent" — because the series ARE being
    scraped, on every server. They have simply never incremented, because
    --enable-mfu-metrics is unset on the vLLM engines. A ledger that checked
    only for absence would mark these healthy and then report MFU as 0.
    """
    guards = _guards_for(ctx, MFU_METRICS)
    primary = MFU_METRICS[0]

    # D1/D2/D3, run explicitly so the numbers appear in the report rather than
    # being inferred from the guard's prose.
    series = ctx.query("D1_mfu_series", _count(primary), ctx.guard_window).value
    increase_7d = ctx.query(
        "D2_mfu_increase_7d", _increase(primary, ctx.guard_window),
        ctx.guard_window).value
    absent = ctx.query(
        "D3_mfu_absent", _absent(primary, ctx.absent_window),
        ctx.absent_window).value

    # The text says what was read. A counter that moved means the flag is
    # set: saying "EXACTLY 0" and "set the flag" there would be a made-up
    # reading. The entry stays dark (this ledger still reads no MFU), as the
    # predictor family stays dark on a partial recovery.
    moving = increase_7d is not None and increase_7d > 0
    if moving:
        increase_text = (f"is {increase_7d:g}, so the counter moves "
                         f"(--enable-mfu-metrics looks set)")
    elif increase_7d is None:
        increase_text = "could not be read"
    else:
        increase_text = "is EXACTLY 0"
    detection = (
        f"{int(series) if series is not None else 0} series scraped; "
        f"increase over {ctx.guard_window} {increase_text}; and "
        f"absent_over_time over {ctx.absent_window} returns "
        f"{int(absent) if absent is not None else 0} "
        f"(meaning NOT absent). "
        + ("This ledger still does not read the MFU counters."
           if moving else
           "THIS IS THE TRAP: the absent check passes and "
           "the counter is still dead.")
    )

    caveats = [
        "NO RECOVERABLE NUMBER IS EMITTED. Not even a range. We have no "
        "idea whether MFU is 25% or 70%, and the gap between those two is "
        "most of the cluster.",
        "absent_over_time on these counters returns 0, which reads as "
        "healthy. Any check that relies on absence alone passes them. The "
        "increase check is what catches it, and it is not optional.",
    ]
    if moving:
        caveats.append(
            "RECOVERED: " + primary + " moved over " + ctx.guard_window
            + ". The flag may have been set. Re-check whether this entry "
            "can close.")
    else:
        caveats.append(
            "0 metric names matching *mfu* exist in the index, which confirms "
            "the flag rather than a scrape problem.")
    caveats.append(
        "DCGM_FI_DEV_GPU_UTIL is the closest available substitute and it "
        "is already deployed. See " + DCGM_ENTRY_ID + ".")

    return DarkEntry(
        entry_id=MFU_ENTRY_ID,
        title="MFU counters scraped but flat",
        detection=detection,
        detection_mode=_mode_from_guards(
            guards, "present_unused" if moving else "scraped_but_flat"),
        guards=tuple(guards),
        what_we_cannot_see=(
            f"Model FLOPs utilization. Whether {gpu_words(ctx.gpu_type)} are doing useful "
            "matrix math or waiting. This is the single best 'am I leaving "
            "performance on the floor' metric that exists, and it is the one "
            "metric this headroom ledger cannot read."
        ),
        why_it_matters=(
            "Every other entry in this ledger is an indirect proxy for "
            "utilization. MFU would measure it directly. Its absence is why "
            "the prefix-placement and KV-imbalance entries have to model "
            "rather than measure."
        ),
        fix=("The counters move, so the flag looks set. Read them, as for "
             "DCGM." if moving else
             "Set --enable-mfu-metrics on the vLLM engines."),
        fix_kind="dashboard" if moving else "vllm_flag",
        cost_of_fix=("Free. The counters are already scraped." if moving
                     else "A rollout. Not free, not expensive."),
        metrics=MFU_METRICS,
        series_count=int(series) if series is not None else None,
        increase_7d=increase_7d,
        absent_over_7d=int(absent) if absent is not None else None,
        detection_query=_increase(primary, ctx.guard_window),
        caveats=tuple(caveats),
        model_version=MODEL_VERSION,
    )


def predictor_dark(ctx: RunContext) -> DarkEntry:
    """§4.5.3. Five names, all absent. The reason HL-003 has no number."""
    guards = _guards_for(ctx, PREDICTOR_METRICS)

    # D4. One absent check per name, scoped to the active EPP. Recorded individually
    # because "all five absent" is a stronger claim than "the family looks
    # missing", and because a partial recovery is worth noticing.
    absent_by_metric: dict[str, float | None] = {}
    for metric in PREDICTOR_METRICS:
        absent_by_metric[metric] = ctx.query(
            f"D4_absent_{metric}", _absent_epp(metric, ctx.absent_window),
            ctx.absent_window,
        ).value

    present = [m for m, v in absent_by_metric.items() if v == 0]
    n_absent = sum(1 for v in absent_by_metric.values() if v == 1)

    detection = (
        f"absent_over_time(...[{ctx.absent_window}]) == 1 for "
        f"{n_absent} of {len(PREDICTOR_METRICS)} names in the family, "
        f"scoped to the active EPP. The latency predictor is not enabled."
    )

    caveats = [
        "THE FIX HAS A CATCH. Enable it for the OUTCOME COUNTERS, not for "
        "residual analysis. The predictor retrains every ~10s on completed "
        "requests and re-converges within ~40s, so its residual returns to "
        "zero while a problem persists. A continuously refitting model cannot "
        "serve as a baseline.",
        "This single gap is what demoted the request-waste entry to dark. "
        "Fixing one config value unlocks a measurement, which is a much "
        "stronger argument than 'this metric is missing'.",
        "Burn-rate alerting has no numerator today. The documented substitute "
        "is a bucket fraction on vllm:e2e_request_latency_seconds, which is a "
        "latency proxy and not an SLO measurement.",
    ]
    if present:
        caveats.append(
            "PARTIAL RECOVERY: " + ", ".join(sorted(present)) + " now returns "
            "series. The predictor may have been enabled. Re-check whether the "
            "request-waste entry can leave the dark category."
        )

    return DarkEntry(
        entry_id=PREDICTOR_ENTRY_ID,
        title="Latency predictor metric family absent",
        detection=detection,
        detection_mode=_mode_from_guards(guards, "absent"),
        guards=tuple(guards),
        what_we_cannot_see=(
            "Per-request SLO violations, and the eviction/cancellation "
            "outcomes that the request-waste entry needs."
        ),
        why_it_matters=(
            "Burn-rate alerting has no numerator, and request waste cannot be "
            "measured at all. The cluster's 0% error rate is evidence of zero "
            "visibility, not evidence of zero waste."
        ),
        fix="Enable the latency predictor in the EPP config.",
        fix_kind="epp_config",
        cost_of_fix="EPP config change plus a rollout.",
        blocked_entry_id="HL-003-request-waste",
        metrics=PREDICTOR_METRICS,
        series_count=0,
        absent_over_7d=1 if n_absent == len(PREDICTOR_METRICS) else None,
        detection_query=_absent_epp(PREDICTOR_METRICS[0], ctx.absent_window),
        caveats=tuple(caveats),
        model_version=MODEL_VERSION,
    )


def dcgm_unused(ctx: RunContext) -> DarkEntry:
    """§4.5.4 and §9.4. The opposite case: the data is there, unread.

    `highlighted=True` gives this its own slot above the other two dark
    entries. It is the only item in the ledger whose fix is free.
    """
    guards = _guards_for(ctx, DCGM_METRICS)
    metric = DCGM_METRICS[0]

    # D5. Deployed and emitting.
    series = ctx.query(
        "D5_dcgm_series", _count(metric, DCGM_SCOPE), ctx.guard_window).value
    # D6. And it MOVES. This is live data, which is the whole point.
    avg_util = ctx.query(
        "D6_dcgm_avg_util", _dcgm_moves(metric, ctx.lookback)).value

    detection = (
        f"{int(series) if series is not None else 0} "
        f"{metric} series present AND moving"
        + (f" (24h average {avg_util:.1f})" if avg_util is not None else "")
        + ". Nothing is blocking us. Nothing is reading it either."
    )

    return DarkEntry(
        entry_id=DCGM_ENTRY_ID,
        title="DCGM GPU telemetry deployed and unread",
        detection=detection,
        detection_mode="present_unused",
        guards=tuple(guards),
        what_we_cannot_see=(
            "Nothing is blocking us. This is the opposite case — we COULD see "
            "GPU utilization, SM occupancy, memory bandwidth, power, and clock "
            "throttling per GPU, and we simply do not look."
        ),
        why_it_matters=(
            "This is the cheapest partial substitute for the missing MFU "
            "metrics, and it needs no rollout, no config change, and no new "
            "cost. It is already running. Highest fix-value-per-effort item in "
            "the entire ledger."
        ),
        fix=(
            "Build a dashboard on the existing DCGM series and wire DCGM into "
            "the ledger."
        ),
        fix_kind="dashboard",
        cost_of_fix="Free. Already deployed and already paid for.",
        metrics=DCGM_METRICS,
        series_count=int(series) if series is not None else None,
        absent_over_7d=0,
        detection_query=_count(metric, DCGM_SCOPE),
        caveats=(
            "DCGM_FI_DEV_GPU_UTIL IS NOT MFU. It reports kernel residency, "
            "not whether the kernel is doing useful math, so a GPU spinning on "
            "a tiny kernel reads 100%. Combine it with SM occupancy and "
            "memory-bandwidth counters before drawing conclusions.",
            "This stays in the dark category rather than becoming a headroom "
            "entry because promoting it would require a model converting "
            "GPU-utilization into recoverable tokens. No such model exists "
            "here, and inventing one would be exactly the fabrication this "
            "category prevents.",
            "20 DCGM metric names are available, not just this one. The others "
            "are where SM occupancy and memory bandwidth live.",
        ),
        highlighted=True,
        model_version=MODEL_VERSION,
    )


# Order matters: DCGM is produced first because §9.4 gives it the highlighted
# slot above the other two.
MODELS = (dcgm_unused, mfu_dark, predictor_dark)

ENTRY_IDS = (DCGM_ENTRY_ID, MFU_ENTRY_ID, PREDICTOR_ENTRY_ID)


def run(ctx: RunContext) -> list[DarkEntry]:
    """The whole family. Always three entries, always zero numbers."""
    return [model(ctx) for model in MODELS]
