"""Absent / scraped-but-flat / sampled detection. §9.2.

The heart of the design. A missing metric must never produce a confident 0.

Why one check is not enough, stated plainly because it is the single easiest
thing to get wrong here:

    absent_over_time(vllm:estimated_flops_per_gpu_total[7d])  ->  0

Zero means "not absent", i.e. "everything is fine". And it can be a lie.
Where --enable-mfu-metrics is unset, there is one of those series per server,
scraped every interval, and its increase over seven days is EXACTLY 0.
A presence check passes them as healthy. Only the second check, on the
counter's increase, catches it.

So §9.2 requires BOTH checks. Removing the second one would make the MFU blind
spot invisible and would let any dependent model emit a clean, confident,
wrong zero.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Optional

from detectors.headroom.opportunities.base import GuardResult

# Metrics recorded at less than full sample rate. Mirrors
# metrics_manifest.yaml:sampled_metrics; loaded from there at runtime, this
# is the fallback for direct unit-test use.
SAMPLED_METRICS: dict[str, float] = {
    "vllm:kv_block_reuse_gap_seconds": 0.01,
    "vllm:kv_block_lifetime_seconds": 0.01,
    "vllm:kv_block_idle_before_evict_seconds": 0.01,
}

# CONVENTIONS §5. Two windows, two questions. The ABSENT check asks "is there
# any series at all right now?" and uses 24h, the same in all three llm-d
# tools. The FLAT-counter check asks "has this counter moved recently?" and
# keeps 7d, because some counters legitimately move rarely.
DEFAULT_GUARD_WINDOW = "7d"
DEFAULT_ABSENT_WINDOW = "24h"


def is_counter(metric: str, manifest: Optional[dict] = None) -> bool:
    """Counters can be scraped-but-flat. Gauges cannot.

    A gauge legitimately sitting at a constant value is not dark — a KV cache
    at a steady 18% is a real observation. Applying the flat-counter check to
    gauges would manufacture false blind spots.
    """
    if manifest:
        for m in manifest.get("metrics", []):
            if m.get("name") == metric:
                return m.get("type") == "counter"
    return metric.endswith("_total") or metric.endswith("_count")


def _manifest_entry(metric: str, manifest: Optional[dict]) -> dict:
    for m in (manifest or {}).get("metrics", []):
        if m.get("name") == metric:
            return m
    return {}


def check(
    metric: str,
    scope: str,
    window: str = DEFAULT_GUARD_WINDOW,
    q: Callable[[str], Optional[float]] | None = None,
    manifest: Optional[dict] = None,
    sampled: Optional[dict[str, float]] = None,
    absent_window: str = DEFAULT_ABSENT_WINDOW,
) -> GuardResult:
    """Classify one metric. `q` runs a PromQL string and returns a scalar.

    `window` is the flat-counter window (7d). `absent_window` is the absent
    check window (24h). See CONVENTIONS §5.

    Returns one of four states:
      absent            -> no series at all.                blocks_entry=True
      scraped_but_flat  -> series exist, counter never fires. blocks_entry=True
      sampled           -> real data, but partial.          blocks_entry=False
      present           -> real, live data.                 blocks_entry=False
    """
    if q is None:
        raise ValueError("guards.check needs a query callable")
    sampled_map = SAMPLED_METRICS if sampled is None else sampled
    entry = _manifest_entry(metric, manifest)

    # A histogram is never exported under its bare name. Only the _bucket,
    # _count and _sum series exist, so the bare name ALWAYS reads absent.
    # Probe the _count series instead, and treat it as the counter it is.
    probe = metric + "_count" if entry.get("type") == "histogram" else metric
    probe_is_counter = probe != metric or is_counter(metric, manifest)

    # 1. ABSENT
    absent = q(f"absent_over_time({probe}{{{scope}}}[{absent_window}])")
    if absent == 1:
        return GuardResult(
            metric, "absent",
            f"absent_over_time({metric}[{absent_window}]) == 1 — no series "
            f"for the full window",
            blocks_entry=True,
        )

    # 2. SCRAPED BUT FLAT
    # absent_over_time returned 0 above, which reads as "present". For a
    # counter that is not sufficient. This check is NOT optional.
    n_series = q(f"count({probe}{{{scope}}})")
    if probe_is_counter:
        inc = q(f"sum(increase({probe}{{{scope}}}[{window}]))")
        if n_series and n_series > 0 and inc == 0 and entry.get("zero_is_healthy"):
            # An event counter (preemptions, NIXL expiries) at 0 means the
            # bad thing did not happen. That is a real, good reading, not a
            # dead counter. Only counters whose flatness proves nothing is
            # wired up (e.g. MFU) may go dark here.
            return GuardResult(
                metric, "present",
                f"{int(n_series)} series, 0 events over {window} "
                f"(zero is a healthy reading for this counter)",
                blocks_entry=False,
            )
        if n_series and n_series > 0 and inc == 0:
            return GuardResult(
                metric, "scraped_but_flat",
                f"{int(n_series)} series scraped, increase over {window} is "
                f"EXACTLY 0 — counter is wired up but never fires",
                blocks_entry=True,
            )

    # 3. SAMPLED
    if metric in sampled_map:
        return GuardResult(
            metric, "sampled",
            f"sample rate {sampled_map[metric]} — caps any dependent entry at "
            f"tier 'modeled'",
            blocks_entry=False,
        )

    return GuardResult(
        metric, "present",
        f"{int(n_series or 0)} series, increasing",
        blocks_entry=False,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Run-level data trust. §9.5.
# ─────────────────────────────────────────────────────────────────────────────

STALE_ENDPOINTS_UNTRUSTED_AT = 5


def classify_data_trust(stale_endpoints_max: Optional[float]) -> dict:
    """Turn the stale-endpoints gauge into a run-level trust verdict.

    THE TRAP, worth stating twice because the metric name sounds like a
    capacity signal and is not: a non-zero
    llm_d_epp_flow_control_stale_endpoints means telemetry SCRAPING problems,
    not real overload. The correct response is to distrust this run's data,
    not to file a headroom entry.

    And the reason this matters so much: a scraping outage produces a run that
    COMPLETES SUCCESSFULLY and returns low or zero numbers. From the outside
    it looks exactly like good news. Without this, three outages in a row
    would close every entry in the ledger as solved.
    """
    if stale_endpoints_max is None:
        return {
            "data_trust": "degraded",
            "tier_cap": "modeled",
            "reason": (
                "llm_d_epp_flow_control_stale_endpoints could not be read, so "
                "data trust cannot be confirmed. Treated as degraded rather "
                "than assumed healthy."
            ),
            "blocks_close_out": True,
        }
    if stale_endpoints_max == 0:
        return {
            "data_trust": "ok",
            "tier_cap": None,
            "reason": "llm_d_epp_flow_control_stale_endpoints == 0",
            "blocks_close_out": False,
        }
    if stale_endpoints_max < STALE_ENDPOINTS_UNTRUSTED_AT:
        return {
            "data_trust": "degraded",
            "tier_cap": "modeled",
            "reason": (
                f"llm_d_epp_flow_control_stale_endpoints == "
                f"{stale_endpoints_max:g}. This is a telemetry SCRAPING "
                f"problem, not overload. No entry may claim 'measured'; "
                f"close-out is blocked; this window is recorded as "
                f"contaminated, not as a window showing zero."
            ),
            "blocks_close_out": True,
        }
    return {
        "data_trust": "untrusted",
        "tier_cap": "speculative",
        "reason": (
            f"llm_d_epp_flow_control_stale_endpoints == "
            f"{stale_endpoints_max:g}, at or above {STALE_ENDPOINTS_UNTRUSTED_AT}. "
            f"Telemetry scraping is broken. Every entry capped at "
            f"'speculative'; no close-outs, no reopens, no new entries."
        ),
        "blocks_close_out": True,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Run-level data trust, part 2: which EPP carries this pool's traffic is the
# shared traffic check's job (traffic_check.py, detectors.core.traffic). It
# replaced the old 30-minute share query here (Ascender A5, A12, C4).
# ─────────────────────────────────────────────────────────────────────────────

# Share of the pool's EPP traffic the EPP in use must carry before a run
# treats the pool as served by it alone (hand-picked, CONVENTIONS §3).
ACTIVE_EPP_MIN_SHARE = 0.9

_TRUST_ORDER = {"ok": 0, "degraded": 1, "untrusted": 2}
_CAP_ORDER = {None: 0, "modeled": 1, "speculative": 2}


def merge_trust(a: dict, b: dict) -> dict:
    """The worse of two trust verdicts. Reasons from non-ok inputs are kept."""
    if b["data_trust"] == "ok":
        return a
    if a["data_trust"] == "ok":
        return {k: b[k] for k in ("data_trust", "tier_cap", "reason",
                                  "blocks_close_out")}
    return {
        "data_trust": max(a["data_trust"], b["data_trust"],
                          key=_TRUST_ORDER.get),
        "tier_cap": max(a["tier_cap"], b["tier_cap"], key=_CAP_ORDER.get),
        "reason": a["reason"] + " Also: " + b["reason"],
        "blocks_close_out": a["blocks_close_out"] or b["blocks_close_out"],
    }


# ─────────────────────────────────────────────────────────────────────────────
# GPUs per pod. CONVENTIONS §6: measured from DCGM each run, warn on mismatch.
# The configured constant is pinned and still used for dollars; it is never
# silently replaced by the measurement.
# ─────────────────────────────────────────────────────────────────────────────

def gpus_per_pod_queries(dcgm_scope: str) -> tuple[str, str]:
    return (
        f"count(DCGM_FI_DEV_GPU_UTIL{{{dcgm_scope}}})",
        f"count(count by (exported_pod) "
        f"(DCGM_FI_DEV_GPU_UTIL{{{dcgm_scope}}}))",
    )


#: What an empty fleet.gpus_per_pod leaves out (a CPU-only pool has no DCGM
#: to measure it from, and its owner may leave it empty).
NO_GPUS_PER_POD = (
    "The cost model leaves fleet.gpus_per_pod empty (or gives one that is not a "
    "number above 0), so no GPU-second or dollar figure that needs it is shown.")


def usable_gpus_per_pod(value: Any) -> Optional[float]:
    """fleet.gpus_per_pod when headroom can use it, a number above 0; else
    None, read as not given: never a TypeError and never a $0 built on a 0
    (issue #19)."""
    if (value is None or isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        return None
    return value


def configured_gpus_text(configured: Optional[float]) -> str:
    """What the dollar figures use for GPUs per pod, unchecked this run."""
    if configured is None:
        return NO_GPUS_PER_POD
    return (f"Dollar figures use the configured fleet.gpus_per_pod="
            f"{configured:g}, unchecked this run.")


def check_gpus_per_pod(series: Optional[float], pods: Optional[float],
                       configured: Optional[float]) -> Optional[dict]:
    """A warning dict if the measured GPUs/pod is unknown or differs, or the
    cost model does not give it. The measured value is never substituted
    for an empty configured one."""
    if not series or not pods:
        return {
            "code": "gpus_per_pod_unmeasured", "level": "warn",
            "text": (
                "Could not measure GPUs per pod from DCGM "
                f"(series={series}, pods={pods}). "
                + configured_gpus_text(configured)
            ),
        }
    measured = series / pods
    if configured is None:
        return {
            "code": "gpus_per_pod_not_given", "level": "warn",
            "text": (
                f"DCGM shows {series:g} GPUs over {pods:g} pods = "
                f"{measured:.2f} GPUs per pod. {NO_GPUS_PER_POD} Give it in "
                f"the cost model to see them."
            ),
        }
    if abs(measured - float(configured)) > 1e-9:
        return {
            "code": "gpus_per_pod_mismatch", "level": "warn",
            "text": (
                f"DCGM shows {series:g} GPUs over {pods:g} pods = "
                f"{measured:.2f} GPUs per pod, but cost_model.yaml "
                f"fleet.gpus_per_pod is {configured:g}. Dollar figures still "
                f"use the configured value. Re-check it by hand."
            ),
        }
    return None
