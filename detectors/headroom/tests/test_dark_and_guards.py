"""§14.1. The absent-vs-zero hazard, and scoping to the active EPP.

These are the tests that matter most. Everything else in this suite checks
that the ledger says sensible things; this module checks that it does not say
confident, plausible, wrong things.

Two failure modes get specific attention:

  1. A missing metric producing a `0`. Prometheus returns an EMPTY RESULT for
     an absent metric, and every naive aggregation of an empty result is a
     scalar `0` in Python's eyes. `0` recoverable tokens looks like good news.
     It is actually "we cannot see".

  2. A metric that is scraped and present but whose counter has never moved.
     `absent_over_time` passes it as healthy. The MFU series (one per
     server) are in exactly that state while --enable-mfu-metrics is unset. A presence-only check reports them as fine.
"""

from __future__ import annotations

import re

import pytest

from .conftest import (
    EPP_SCOPE, OBSERVED, SHADOWS, _epp_rows, make_ctx, opportunity_modules,
    package_py_files, run_all,
)


# ─────────────────────────────────────────────────────────────────────────────
# Absent must never become zero.
# ─────────────────────────────────────────────────────────────────────────────

def test_absent_metric_demotes_to_dark_not_zero(fixture):
    """The headline test of the whole package.

    HL-003's numerator metric is absent on this cluster. Its DENOMINATOR is
    present and healthy (864,000 requests/day). That combination is the trap:
    the model has a real, large, trustworthy denominator and nothing to divide
    into it, and the arithmetic still "works".
    """
    from detectors.headroom.opportunities.base import DarkEntry

    ctx = make_ctx(fixture)
    entry = opportunity_modules()["request_waste"].run(ctx)

    assert isinstance(entry, DarkEntry), (
        "HL-003 must resolve as dark. A fallback number here would be the "
        "exact bug this package exists to prevent."
    )
    assert entry.detection_mode == "absent"
    assert entry.blocked_entry_id == "HL-003-request-waste"


def test_the_fallback_asks_for_a_bucket_vllm_writes():
    """vLLM writes each bucket bound as a float, `le="30.0"`.

    A whole number such as `le="30"` matches no series, so the fallback's
    slow share would be empty on every day.
    """
    from detectors.headroom.opportunities import request_waste

    query = request_waste._fallback_f1("24h")
    bounds = re.findall(r'le="([^"]+)"', query)
    assert bounds == ["30.0"]
    assert all(b == str(float(b)) for b in bounds)


def test_the_coercion_this_prevents_is_real(fixture):
    """The worked demonstration, not a claim about one.

    This test contains the bug on purpose and shows it produces a confident,
    wrong, plausible number. Without it, "absent must not become zero" is an
    assertion about a hazard nobody has seen.
    """
    ctx = make_ctx(fixture)

    # The denominator is fine. 864,000 requests is a real, healthy number.
    denominator = ctx.query(
        "denominator",
        'sum(increase(llm_d_epp_request_total{' + EPP_SCOPE + '}[24h]))',
    )
    assert denominator.value == pytest.approx(OBSERVED["total_requests_24h"])

    # The numerator is absent. Not zero — ABSENT. An empty result.
    numerator = ctx.query(
        "numerator",
        'sum(increase(llm_d_epp_request_outcome_total{' + EPP_SCOPE
        + ', outcome="cancelled"}[24h]))',
    )
    assert numerator.is_empty
    assert numerator.value is None

    # Here is the bug, written out. `sum([])` is 0.0 in Python, and so is any
    # `or 0` / `float(x or 0)` defaulting idiom. Nothing raises.
    naive_rate = (numerator.value or 0) / denominator.value
    assert naive_rate == 0.0

    # And it renders beautifully: "0.00% of requests are cancelled mid-prefill,
    # 0 recoverable tokens/day". A reader would conclude the cluster has no
    # cancellation waste. The truth is that nobody knows.
    assert f"{naive_rate:.2%}" == "0.00%"

    # The package refuses to reach that line at all: require_value() raises
    # rather than defaulting.
    with pytest.raises(Exception):
        numerator.require_value()


def test_dark_entry_cannot_hold_a_number(fixture):
    """Structural, not disciplinary. §3.2.

    A writable `recoverable` field would eventually get populated with a
    fallback estimate by someone acting in good faith under deadline. So there
    are three separate locks, and this test checks all three.

    Note what is NOT asserted: that `.recoverable` is missing. It is present
    and permanently None, deliberately, so a consumer can ask any entry for
    its value without type-switching and always gets None from a dark one.
    Absence would push that branch into every caller, and a caller that has to
    special-case is a caller that can forget to.
    """
    from detectors.headroom.opportunities.base import DarkEntry

    ctx = make_ctx(fixture)
    entry = opportunity_modules()["request_waste"].run(ctx)
    assert isinstance(entry, DarkEntry)

    # Lock 1: the value reads as None, in the headline slot and in any unit.
    assert entry.recoverable is None
    assert entry.unit is None
    for unit in ("tokens/day", "requests/day", "usd/day", "gpu_seconds/day"):
        assert entry.recoverable_in(unit) is None
        assert entry.tier_for(unit) is None

    # Lock 2: no slot exists that could hold a number, so one cannot be
    # attached at runtime even by a caller who means well.
    assert hasattr(DarkEntry, "__slots__")
    assert not hasattr(entry, "__dict__"), (
        "a __dict__ would let any attribute be grown at runtime"
    )
    for forbidden in ("recoverable_secondary", "value", "estimate",
                      "tier_map", "usd_per_day", "tokens_per_day",
                      "actionable_secondary"):
        assert forbidden not in DarkEntry.__slots__
        assert not hasattr(entry, forbidden), (
            f"DarkEntry exposes {forbidden!r}. Any writable field that can "
            f"hold a number will eventually hold a guess."
        )

    # Lock 3: assignment raises rather than being silently ignored.
    with pytest.raises(AttributeError):
        entry.recoverable = 123.0  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        entry.unit = "tokens/day"  # type: ignore[attr-defined]
    assert entry.recoverable is None

    # Lock 4: the constructor has no parameter to pass one through.
    with pytest.raises(TypeError):
        DarkEntry(entry_id="x", title="y", recoverable=5.0)  # type: ignore


def test_scraped_but_flat_also_demotes(fixture):
    """Present-and-dead is still dark.

    vllm:prompt_tokens_total only stays flat if nothing is counting tokens.
    Freeze its 7d read and the entry must go dark, not report a confident
    imbalance based on a counter nobody is updating.
    """
    from detectors.headroom.opportunities.base import DarkEntry

    metric = "vllm:prompt_tokens_total"
    # Present: absent_over_time says 0. Series exist: count says 20.
    # But increase over the guard window is EXACTLY 0.
    fixture.set_pattern(r"absent_over_time\(" + re.escape(metric), 0.0)
    fixture.set_pattern(r"count\(" + re.escape(metric), 20.0)
    fixture.set_pattern(
        r"sum\(increase\(" + re.escape(metric) + r"[^[]*\[7d\]", 0.0)

    ctx = make_ctx(fixture)
    entry = opportunity_modules()["prefill_kv_imbalance"].run(ctx)
    assert isinstance(entry, DarkEntry), (
        "A scraped-but-never-firing counter must block its entry. The series "
        "are there, so a presence check passes them."
    )
    assert entry.detection_mode == "scraped_but_flat"


def test_a_healthy_zero_on_an_event_counter_does_not_go_dark(fixture):
    """Zero preemptions in 7 days means nothing was preempted. That is good.

    The real cluster reads exactly this (2026-11-13: 64 series, increase 0).
    Treating it as a dead counter blacked out HL-002, the entry most likely
    to find headroom. Counters marked zero_is_healthy in the manifest must
    report present at 0, never scraped_but_flat.
    """
    from detectors.headroom.opportunities.base import DarkEntry

    metric = "vllm:num_preemptions_total"
    fixture.set_pattern(r"absent_over_time\(" + re.escape(metric), 0.0)
    fixture.set_pattern(r"count\(" + re.escape(metric), 40.0)
    fixture.set_pattern(
        r"sum\(increase\(" + re.escape(metric) + r"[^[]*\[7d\]", 0.0)

    ctx = make_ctx(fixture)
    g = ctx.guard(metric)
    assert g.state == "present" and not g.blocks_entry, g
    entry = opportunity_modules()["prefill_kv_imbalance"].run(ctx)
    assert not (isinstance(entry, DarkEntry)
                and metric in (entry.metrics or ())), entry


def test_histograms_are_guarded_on_their_count_series():
    """A histogram has no bare-name series, only _bucket/_count/_sum.

    Probing the bare name made llm_d_epp_prefix_prompt_tokens read absent on
    a cluster where it has 200 bucket series.
    """
    from detectors.headroom import guards
    from detectors.headroom.config import Manifest

    seen: list[str] = []

    def q(pql):
        seen.append(pql)
        if pql.startswith("absent_over_time"):
            return None if "_count{" in pql else 1.0
        if pql.startswith("count("):
            return 2.0 if "_count{" in pql else None
        return 100.0

    g = guards.check("llm_d_epp_prefix_prompt_tokens", "x=\"y\"", "7d",
                     q=q, manifest=Manifest.load().data, sampled={})
    assert g.state == "present", (g, seen)
    assert all("llm_d_epp_prefix_prompt_tokens_count{" in s for s in seen)


def test_dcgm_is_scoped_by_exported_namespace():
    """DCGM's `namespace` label is the exporter's, nvidia-gpu-operator."""
    from detectors.headroom.config import Manifest

    scope = Manifest.load().scope_for("DCGM_FI_DEV_GPU_UTIL")
    assert scope == 'exported_namespace="maple-serving"'


def test_absent_check_alone_would_have_missed_mfu(fixture):
    """§9.2 requires BOTH checks. This is the regression test for that.

    The MFU family is the case that proves one check is not enough: 64 series
    exist, they are scraped on every interval, `absent_over_time` returns 0,
    and the increase over seven days is exactly 0 because
    --enable-mfu-metrics is unset.
    """
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    metric = "vllm:estimated_flops_per_gpu_total"
    scope = manifest.scope_for(metric)

    # Check 1 on its own says "fine".
    absent_reading = fixture.eval(
        f"absent_over_time({metric}{{{scope}}}[7d])")
    assert absent_reading == 0.0, (
        "This metric is NOT absent. That is the whole difficulty."
    )
    series_reading = fixture.eval(f"count({metric}{{{scope}}})")
    assert series_reading == OBSERVED["mfu_series"] == 40.0

    # An absent-only guard would therefore return `present` and let a model
    # compute an MFU-based number from a counter frozen for a week.
    assert absent_reading != 1, "absent-only logic concludes healthy here"

    # Check 2 is what catches it.
    increase_reading = fixture.eval(
        f"sum(increase({metric}{{{scope}}}[7d]))")
    assert increase_reading == 0.0

    # And the real guard, running both, classifies it correctly and blocks.
    result = guards.check(
        metric, scope, "7d", q=fixture.eval, manifest=manifest.data,
        sampled=manifest.sampled_metrics)
    assert result.state == "scraped_but_flat"
    assert result.blocks_entry is True
    assert "0" in result.detail


def test_flat_check_does_not_fire_on_gauges(fixture):
    """The symmetric error: do not manufacture blind spots.

    A gauge sitting at a constant value is a real observation. Applying the
    flat-counter rule to gauges would darken a perfectly good KV-usage read.
    """
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    gauge = "vllm:num_requests_waiting_by_reason"
    assert not guards.is_counter(gauge, manifest.data), (
        f"{gauge} is a GAUGE on this cluster. It has no _total suffix and "
        f"must not be subjected to the increase check."
    )

    fixture.set_pattern(r"absent_over_time\(" + re.escape(gauge), 0.0)
    fixture.set_pattern(r"count\(" + re.escape(gauge), 44.0)
    fixture.set_pattern(r"sum\(increase\(" + re.escape(gauge), 0.0)

    result = guards.check(
        gauge, manifest.scope_for(gauge), "7d", q=fixture.eval,
        manifest=manifest.data, sampled=manifest.sampled_metrics)
    assert result.state == "present"
    assert result.blocks_entry is False


def test_two_windows_keep_a_quiet_counter_alive(fixture):
    """A counter at zero today but non-zero this week is alive, not dark.

    The guard sweep reads 7d ("has this ever moved?"). The saturation gate
    reads 24h ("is anything saturated right now?"). Collapsing them to one
    window breaks one question or the other.
    """
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    metric = "vllm:num_preemptions_total"

    assert fixture.eval(
        f"sum(increase({metric}{{{manifest.scope_for(metric)}}}[24h]))") == 0.0
    assert fixture.eval(
        f"sum(increase({metric}{{{manifest.scope_for(metric)}}}[7d]))") > 0

    result = guards.check(
        metric, manifest.scope_for(metric), "7d", q=fixture.eval,
        manifest=manifest.data, sampled=manifest.sampled_metrics)
    assert result.state == "present", (
        "Zero preemptions in 24h is good news, not a blind spot."
    )


# ─────────────────────────────────────────────────────────────────────────────
# Active-EPP scoping. Two warm shadows emit full metric sets at zero.
# ─────────────────────────────────────────────────────────────────────────────

def test_every_epp_query_is_scoped_to_the_active_epp(fixture):
    """Every EPP query the five models issue carries the active EPP's selector.

    Checked on the queries actually executed, not by reading source. A query
    assembled at runtime from fragments would pass a source grep and still go
    out unscoped.
    """
    ctx = make_ctx(fixture)
    run_all(ctx)

    epp_queries = [q for q in fixture.requests if "llm_d_epp_" in q.query]
    assert epp_queries, "no EPP queries ran; the fixture or models are wrong"

    for recorded in epp_queries:
        assert EPP_SCOPE in recorded.query, (
            f"UNSCOPED EPP QUERY:\n  {recorded.query}\n"
            f"Two shadow deployments (v5, v6) emit this metric at zero. An "
            f"unscoped avg() is divided by three; an unscoped sum() silently "
            f"mixes dead deployments into a live number."
        )


def test_epp_query_helper_rejects_unscoped_template():
    """§14.1: epp_query() must RAISE, not pass the template through."""
    from detectors.headroom.errors import ScopingError
    from detectors.headroom.promql import epp_query

    with pytest.raises(ScopingError):
        epp_query("sum(rate(llm_d_epp_request_total[5m]))")

    # A selector of some other kind is not a slot for the EPP.
    with pytest.raises(ScopingError):
        epp_query("sum(rate(llm_d_epp_request_total{$NAMESPACE_SELECTOR}[5m]))")

    # And the slot-bearing form works, substituting literally. The slot is
    # the shared $EPP_SELECTOR variable, filled from cluster.yaml.
    out = epp_query("sum(rate(llm_d_epp_request_total{$EPP_SELECTOR}[5m]))")
    assert EPP_SCOPE in out
    assert "$EPP_SELECTOR" not in out
    # Literal PromQL braces survive: this is why it is replace(), not format().
    assert out.count("{") == out.count("}")


def test_shadow_zeros_do_not_dilute_a_denominator(fixture):
    """The quantitative version of the scoping rule.

    Register one live v7 series at 100 alongside two shadows at 0. An
    unscoped avg() reads 33.3. A scoped avg() reads 100. The difference is a
    factor of three applied silently to a number nobody would question.
    """
    rows = _epp_rows(100.0)
    assert len(rows) == 1 + len(SHADOWS)

    live = [r for r in rows
            if r["app_kubernetes_io_name"].endswith("v7")]
    shadow = [r for r in rows if r not in live]
    assert len(live) == 1 and len(shadow) == 2
    assert all(r["value"] == 0.0 for r in shadow), (
        "Shadows emit ZERO, not nothing. That is why they are dangerous: "
        "absent_over_time finds series and every guard passes."
    )

    unscoped_avg = sum(r["value"] for r in rows) / len(rows)
    scoped_avg = live[0]["value"]
    assert unscoped_avg == pytest.approx(100.0 / 3)
    assert scoped_avg == 100.0
    assert scoped_avg / unscoped_avg == pytest.approx(3.0)


def test_guard_sweep_ignores_shadows(fixture):
    """A guard must not call a metric healthy because a shadow emits it.

    Zero out the v7 series and leave both shadows reporting. The metric
    then LOOKS present (three series exist, absent_over_time is 0) while the
    only deployment that routes traffic reports nothing.
    """
    from detectors.headroom import guards

    from detectors.headroom.config import Manifest

    manifest = Manifest.load()
    metric = "llm_d_epp_request_outcome_total"
    scope = manifest.scope_for(metric)
    assert EPP_SCOPE in scope, (
        f"{metric} must be declared with the active EPP's scope in the manifest"
    )

    # Shadows alive, v7 silent. Scoped reads find nothing.
    fixture.set_pattern(
        r"absent_over_time\(" + re.escape(metric) + r"\{app_kubernetes_io_name="
        r"\"maple-production-epp-v7\"", 1.0)

    result = guards.check(
        metric, scope, "7d", q=fixture.eval, manifest=manifest.data,
        sampled=manifest.sampled_metrics)
    assert result.state == "absent", (
        "Four shadows reporting zero must not be mistaken for the live "
        "deployment reporting."
    )
    assert result.blocks_entry is True


def test_scope_is_not_hardcoded_in_five_places():
    """One definition of the scope, so a move to a new EPP is one edit.

    Models build EPP queries through epp_query(); they must not paste the
    selector in by hand, or a version bump leaves stragglers reading shadows.
    """
    offenders = []
    for path in package_py_files():
        if path.name in ("promql.py", "config.py"):
            continue  # the definition itself, and the manifest loader
        text = path.read_text()
        if "maple-production-epp-v" in text:
            offenders.append(path.name)
    assert not offenders, (
        f"{offenders} hardcode an EPP deployment name. Use epp_query() so "
        f"there is exactly one place to change when traffic moves to a new EPP."
    )


def test_dark_entries_name_the_blocking_metric(fixture):
    """A dark entry has to be actionable, which means naming the gap."""
    from detectors.headroom.opportunities.base import DarkEntry

    ctx = make_ctx(fixture)
    dark = [e for e in run_all(ctx) if isinstance(e, DarkEntry)]
    assert len(dark) >= 4, "expect HL-003 plus the three HL-005 entries"

    modes = {e.detection_mode for e in dark}
    assert modes <= {"absent", "scraped_but_flat", "present_unused"}
    assert {"absent", "scraped_but_flat", "present_unused"} <= modes, (
        "All three detection modes occur on this cluster and each one is a "
        "different human fix. Collapsing them loses that."
    )

    for entry in dark:
        assert entry.metrics, f"{entry.entry_id} names no metric"
        assert entry.fix, f"{entry.entry_id} has no fix"
        assert entry.what_we_cannot_see
        assert entry.why_it_matters


def test_mfu_entry_says_what_it_read_when_the_counters_move(fixture):
    """Where --enable-mfu-metrics is set, the MFU counters move. The entry
    must not say their increase is EXACTLY 0, nor tell the owner to set a
    flag that is already set. It stays dark: this ledger still reads no MFU.
    The baseline day (counters flat) keeps the trap text and the flag fix."""
    from detectors.headroom.opportunities.base import DarkEntry

    dark = opportunity_modules()["dark_instrumentation"]
    flat = dark.mfu_dark(make_ctx(fixture))
    assert "EXACTLY 0" in flat.detection
    assert flat.detection_mode == "scraped_but_flat"
    assert flat.fix_kind == "vllm_flag"

    for metric in dark.MFU_METRICS:
        fixture.set_pattern(r"sum\(increase\(" + re.escape(metric), 3.5e15)
    entry = dark.mfu_dark(make_ctx(fixture))

    assert isinstance(entry, DarkEntry)
    assert entry.increase_7d == 3.5e15
    assert "EXACTLY 0" not in entry.detection
    assert "TRAP" not in entry.detection
    assert "3.5e+15" in entry.detection
    assert entry.detection_mode == "present_unused"
    assert "--enable-mfu-metrics on the vLLM" not in entry.fix
    assert entry.fix_kind == "dashboard"
    assert any(c.startswith("RECOVERED") for c in entry.caveats)
    assert not any("confirms the flag" in c for c in entry.caveats)
