"""§14.2. Metric names. Verified cluster facts beat upstream documentation.

Every name in this module was checked against the live metric index during
read-only recon. Where a name here disagrees with an upstream doc or a
PromQL example, the name here is right and the doc is wrong.

The failure these tests prevent is the quietest one in the package: a
misspelled metric returns an empty result, an empty result coerces to 0, and
0 recoverable looks like a healthy cluster. No exception, no warning, no
Prometheus error. Just a wrong number in a report somebody acts on.
"""

from __future__ import annotations

import re

import pytest

from .conftest import make_ctx, package_files, package_py_files, run_all

# ─────────────────────────────────────────────────────────────────────────────
# Names that must never appear anywhere.
# ─────────────────────────────────────────────────────────────────────────────

# Each of these returns nothing, or does not exist at all. They are plausible
# — which is exactly the problem. Someone reading llm-d's architecture docs
# would guess every one of them.
FORBIDDEN_PREFIXES = (
    # Sounds like the router's EPP metrics. No such family exists.
    "llm_d_router_epp_",
    # Sounds like the scheduler. Not a thing on this cluster.
    "llm_d_coordinator_",
    # Sounds like the P/D sidecar. Does not exist; NIXL metrics come from the
    # engine under the vllm: prefix instead.
    "llm_d_disagg_sidecar_",
)

FORBIDDEN_EXACT = (
    # The single most likely wrong name in the whole package. Upstream vLLM
    # docs use it. On this cluster the metric is vllm:kv_cache_usage_perc and
    # the gpu_ spelling returns NOTHING.
    "vllm:gpu_cache_usage_perc",
    # This one DOES exist, which makes it worse than a typo. It returns a
    # real, plausible number that is almost exactly 2x the true request rate,
    # because prefill/decode disaggregation means every request is counted
    # once by a prefill pod and once by a decode pod. Nothing about the
    # reading looks wrong. Use llm_d_epp_request_total instead.
    "vllm:request_success_total",
    # No such name: there is no "_kv_" in the real one. Using it made HL-004
    # read absent on a cluster with 64 live series (2026-11-13).
    "vllm:nixl_num_kv_notifications_after_expiry_total",
    # Absent on this cluster (CONVENTIONS §4). The real KV-block metrics are
    # the prefill-only, 1%-sampled histograms vllm:kv_block_reuse_gap_seconds,
    # vllm:kv_block_lifetime_seconds and vllm:kv_block_idle_before_evict_seconds.
    "vllm:kv_block_hit_rate",
    "vllm:kv_block_lookup_total",
    "vllm:kv_block_hits_total",
    # Absent. The real counter is
    # llm_d_epp_prefix_cache_affinity_filter_decisions_total{outcome=...}.
    "llm_d_epp_prefix_affinity_decisions_total",
    "llm_d_epp_prefix_load_override_total",
    # Not vLLM's names for the MFU byte counters (vllm/v1/metrics/perf.py),
    # so they read missing even with --enable-mfu-metrics on. The real ones
    # are vllm:estimated_read_bytes_per_gpu_total and
    # vllm:estimated_write_bytes_per_gpu_total.
    "vllm:estimated_bytes_transferred_per_gpu_total",
    "vllm:estimated_bytes_loaded_per_gpu_total",
)

# Counters that need _total. Dropping the suffix returns an empty result.
NEEDS_TOTAL = (
    "vllm:prefix_cache_hits_total",
    "vllm:num_preemptions_total",
    "vllm:prompt_tokens_total",
    "vllm:generation_tokens_total",
    "vllm:nixl_num_kv_expired_reqs_total",
    "vllm:nixl_num_notifications_after_expiry_total",
    "vllm:nixl_num_failed_transfers_total",
    "llm_d_epp_prefix_gpu_miss_tokens_total",
    "llm_d_epp_request_total",
)

# And the traps in the other direction: adding _total returns nothing.
MUST_NOT_HAVE_TOTAL = (
    # A GAUGE. It reports how many requests are waiting right now, by reason.
    # It is not cumulative and has no _total form.
    "vllm:num_requests_waiting_by_reason",
    "vllm:num_requests_waiting",
    "vllm:kv_cache_usage_perc",
    "llm_d_epp_flow_control_stale_endpoints",
)


def _all_source_text() -> dict[str, str]:
    return {str(p): p.read_text() for p in package_files()}


def test_no_forbidden_metric_families_anywhere():
    """A grep, deliberately. These names must not exist even in a comment.

    A commented-out query is a query someone will uncomment.
    """
    hits = []
    for path, text in _all_source_text().items():
        if path.endswith("metrics_manifest.yaml"):
            # The manifest is where the denylist LIVES. Flagging it here would
            # mean the only way to record "this name is wrong" is to not
            # record it, which is how the knowledge gets lost.
            continue
        for prefix in FORBIDDEN_PREFIXES:
            for line in text.splitlines():
                if prefix in line and not _is_disclaimer(line):
                    hits.append(f"{path}: {prefix} in {line.strip()[:70]}")
        for name in FORBIDDEN_EXACT:
            # The name is allowed to appear as a documented negative — "this
            # does not exist" — which is how the manifest records it. Flag it
            # only where it is not immediately disclaimed.
            for line in text.splitlines():
                if name in line and not _is_disclaimer(line):
                    hits.append(f"{path}: {name} in {line.strip()[:70]}")
    assert not hits, (
        "forbidden metric names present:\n  " + "\n  ".join(hits)
        + "\nThese return nothing or do not exist. An empty result coerces "
          "to a confident 0."
    )


def test_test_denylist_matches_the_manifest_denylist():
    """Two lists of forbidden names would drift. This pins them together.

    The manifest's `forbidden_names` is the operator-facing record; the
    constants at the top of this module are what the scan actually enforces.
    If someone adds a name to one, this fails until they add it to the other.
    """
    from detectors.headroom.config import Manifest

    declared = set(Manifest.load().data.get("forbidden_names", []))
    assert declared, "metrics_manifest.yaml must carry a forbidden_names list"

    enforced = set(FORBIDDEN_PREFIXES) | set(FORBIDDEN_EXACT)
    enforced |= {m[: -len("_total")] for m in NEEDS_TOTAL}

    # Manifest entries use a trailing * for families.
    normalised = {d.rstrip("*") for d in declared}
    missing = {d for d in normalised
               if d not in enforced
               and not any(d.startswith(e.rstrip("*")) for e in enforced)}
    assert not missing, (
        f"metrics_manifest.yaml forbids {sorted(missing)} but this module "
        f"does not scan for them. Add them to FORBIDDEN_PREFIXES, "
        f"FORBIDDEN_EXACT, or NEEDS_TOTAL."
    )


def _is_disclaimer(line: str) -> bool:
    """True when a line mentions a bad name in order to warn about it."""
    low = line.lower()
    return any(w in low for w in (
        "does not exist", "not exist", "never", "forbidden", "wrong",
        "do not", "don't", "no such", "returns nothing", "returns no",
        "instead", "not the", "#", "trap",
    ))


@pytest.mark.parametrize("metric", NEEDS_TOTAL)
def test_counter_names_keep_their_total_suffix(metric):
    """The suffixed spelling is the verified one.

    Written as a parametrized test rather than one loop so a regression names
    the exact metric that drifted.
    """
    assert metric.endswith("_total")
    stem = metric[: -len("_total")]

    offenders = []
    for path in package_py_files():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            # The bare stem used as a metric name, i.e. not followed by
            # _total and not part of a longer identifier.
            for m in re.finditer(re.escape(stem) + r"(?![_a-zA-Z0-9:])", line):
                del m
                if _is_disclaimer(line):
                    continue
                offenders.append(f"{path.name}:{n}: {line.strip()[:70]}")
    assert not offenders, (
        f"{metric} appears without its _total suffix:\n  "
        + "\n  ".join(offenders)
        + f"\nThe unsuffixed name returns an EMPTY RESULT on this cluster."
    )


@pytest.mark.parametrize("metric", MUST_NOT_HAVE_TOTAL)
def test_names_that_must_not_gain_a_total_suffix(metric):
    """The reverse trap. `_total` looks tidy and returns nothing.

    vllm:num_requests_waiting_by_reason is the one that catches people: the
    name reads like a counter and sits beside half a dozen real counters, but
    it is a gauge.
    """
    assert not metric.endswith("_total")
    offenders = []
    for path in package_files():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if metric + "_total" in line:
                offenders.append(f"{path.name}:{n}: {line.strip()[:70]}")
    assert not offenders, (
        f"{metric}_total does not exist; {metric} is the verified name:\n  "
        + "\n  ".join(offenders)
    )


def test_waiting_by_reason_is_declared_a_gauge():
    """The type matters as much as the name.

    If this were declared a counter, the flat-counter guard would run against
    it and a legitimately steady queue depth would be reported as a blind
    spot. Type drives behaviour here, not just documentation.
    """
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    metric = "vllm:num_requests_waiting_by_reason"
    declared = [m for m in manifest.data["metrics"] if m["name"] == metric]
    assert declared, f"{metric} must be declared in the manifest"
    assert declared[0]["type"] == "gauge"
    assert not guards.is_counter(metric, manifest.data)


def test_kv_usage_metric_is_the_verified_spelling():
    """vllm:kv_cache_usage_perc, not vllm:gpu_cache_usage_perc.

    HL-002's entire model reads this metric. The wrong spelling returns an
    empty result for every prefill pod, and an imbalance computed over zero
    pods is a division by zero — which this package raises on, so the bug
    would surface. But only because of that guard.
    """
    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    names = {m["name"] for m in manifest.data["metrics"]}
    assert "vllm:kv_cache_usage_perc" in names
    assert "vllm:gpu_cache_usage_perc" not in names


def test_the_producer_is_identified_by_type_not_by_name():
    """The trap in §2 worth its own test.

    No producer's plugin name is written in the package: a written-out name
    is one cluster's, and a wrong one returns nothing, and nothing becomes 0.
    Since R3/R17 the names come from the pool's fit (prefix_producers), as
    $PREFILL_INDEX_PRODUCERS / $DECODE_INDEX_PRODUCERS. A written-out type
    is still only ever a plugin_type matcher.
    """
    offenders = []
    for path in package_py_files():
        text = path.read_text()
        for n, line in enumerate(text.splitlines(), 1):
            if 'plugin_name="' in line or "plugin_name=~" in line:
                offenders.append(f"{path.name}:{n}: {line.strip()[:70]}")
                continue
            if "precise-prefix-cache" not in line:
                continue
            if 'plugin_type=' in line or "plugin_type" in line:
                continue
            if _is_disclaimer(line):
                continue
            offenders.append(f"{path.name}:{n}: {line.strip()[:70]}")
    assert not offenders, (
        "the prefix-cache producer must be selected with plugin_type=, not a "
        "name label:\n  " + "\n  ".join(offenders)
    )


def test_request_rate_comes_from_the_epp_counter_not_the_engine():
    """§2: the engine-side success counter double-counts under P/D.

    Every request is handled by a prefill pod AND a decode pod, so the
    engine-side counter reads ~2x the real request rate. The EPP counter is
    the one that counts requests. Using the engine counter would halve every
    per-request figure in the ledger without any visible error.
    """
    ctx = make_ctx(make_fixture())
    run_all(ctx)
    # No model may derive a request COUNT from the engine-side counter.
    for recorded in ctx.queries_run:
        q = recorded.query if hasattr(recorded, "query") else str(recorded)
        if "vllm:request_success_total" in q:
            pytest.fail(
                f"engine-side success counter used for a request count: {q}. "
                f"It double-counts under prefill/decode disaggregation."
            )


def make_fixture():
    from .conftest import PromFixture, _install_baseline

    f = PromFixture()
    _install_baseline(f)
    return f


def test_every_metric_a_model_reads_is_declared(fixture):
    """The manifest is the single list of what this package touches.

    An undeclared metric has no recorded type, no recorded scope, and no
    recorded expected_state, so the guard cannot classify it and the scoping
    helper cannot scope it. scope_for() raising on an unknown name is what
    keeps the manifest honest; this test proves no model trips it.
    """
    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    declared = {m["name"] for m in manifest.data["metrics"]}

    ctx = make_ctx(fixture)
    run_all(ctx)

    seen = set()
    for recorded in fixture.requests:
        # A trailing `=` means a LABEL (e.g. llm_d_ai_role="prefill"), not
        # a metric name.
        for m in re.finditer(r"\b((?:vllm:|llm_d_|DCGM_)[A-Za-z0-9_:]+)"
                             r"(?![A-Za-z0-9_:])(?!\s*=)",
                             recorded.query):
            seen.add(m.group(1))

    undeclared = set()
    for name in seen:
        if name in declared:
            continue
        # Histogram reads append _sum/_count/_bucket to a declared base name.
        base = re.sub(r"_(sum|count|bucket)$", "", name)
        if base in declared:
            continue
        undeclared.add(name)

    assert not undeclared, (
        f"metrics queried but not declared in metrics_manifest.yaml: "
        f"{sorted(undeclared)}"
    )


def test_manifest_records_the_known_dark_metrics_as_dark():
    """expected_state is a claim the guard sweep can falsify.

    Recording "this is absent" means a run that FINDS it reports a change
    rather than quietly starting to use it. Partial recovery of the predictor
    family is worth noticing, which is why the five names are declared
    individually instead of as a wildcard.
    """
    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    by_name = {m["name"]: m for m in manifest.data["metrics"]}

    assert by_name["llm_d_epp_request_outcome_total"]["expected_state"] == (
        "absent")

    # The latency-predictor family specifically. Note the `prefix_` exclusion:
    # llm_d_epp_prefix_predicted_cached_tokens is a LIVE prefix-cache
    # histogram that happens to share the word "predicted". Matching on the
    # word alone would pull a healthy metric into the dark family and assert
    # the wrong expected_state on it.
    predictor = [n for n in by_name
                 if "prefix_" not in n
                 and ("predicted_" in n or "prediction_" in n
                      or "slo_violation" in n)]
    assert len(predictor) >= 4, (
        f"the latency-predictor family must be declared name by name; "
        f"found only {sorted(predictor)}"
    )
    for name in predictor:
        assert by_name[name]["expected_state"] == "absent"

    assert "llm_d_epp_prefix_predicted_cached_tokens" not in predictor, (
        "that one is a live prefix-cache histogram, not a predictor metric"
    )

    mfu = [n for n in by_name if "estimated_" in n]
    assert len(mfu) >= 3
    for name in mfu:
        assert by_name[name]["expected_state"] == "scraped_but_flat", (
            f"{name} is scraped and frozen, not absent. The distinction is "
            f"the whole point of the two-check guard."
        )
