"""§14.8. The golden end-to-end run.

Everything else in the suite tests one rule in isolation. This drives the
whole CLI against the invented test day and asserts the document it produces —
which is the only test that can catch a failure of COMPOSITION: five models
that each behave correctly and a report that nonetheless leads with the wrong
entry, loses a dark entry, or prints a dollar figure the ranking did not use.

The expected numbers are worked out by hand from the invented inputs, and
they are asserted as OUTPUTS of the models rather than fed in:

  HL-002  9.29 effective pods     modeled      (ranked on $1,728.00/day)
  HL-001  3.6M prefill tokens     modeled
  HL-004  150 re-prefills/day     MEASURED     ($0.17/day speculative)
  HL-003  dark                    no number, by design
  HL-005  three dark entries      no number, by design

Note what the ledger leads with. HL-002's dollar figure is the biggest number
in the document and HL-004's 150 is the smallest, and 150 is the only
`measured` one in the whole run. Within an entry the headline is the
best-TIERED unit; across entries the order is magnitude discounted BY tier.
Those are two different rules, and only an end-to-end run exercises both at
once.
"""

from __future__ import annotations

import json

import pytest

from .conftest import CLUSTER_FILE, OBSERVED, _install_baseline, fresh_out, output_doc


AT = "2026-11-12T16:20:00Z"
WINDOW = "W24-20261112"


@pytest.fixture
def wired(golden_fixture, state_dir, monkeypatch):
    """The CLI, pointed at the invented test day instead of the network.

    `promql.instant_query` is the single seam every model's query passes
    through, so replacing it is enough — no model needs to know it is being
    tested, and the run exercises the real context, guard, rank, replay,
    state, and report code paths.
    """
    from detectors.headroom import promql

    monkeypatch.setattr(promql, "instant_query", golden_fixture.query_fn)
    promql.set_allowlist({"prometheus.maple-serving.svc:9090"})
    return golden_fixture, state_dir


def _run(state_dir, *extra) -> tuple[int, dict]:
    """One full CLI invocation. Returns the exit code and the document."""
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    argv = ["--state", str(state_dir), "run", "--at", AT,
            "--out", str(out),
         "--cluster", str(CLUSTER_FILE)]
    argv.extend(extra)
    code = headroom.main(argv)
    return code, output_doc(out)


def _by_id(doc) -> dict:
    return {e["entry_id"]: e for e in doc["entries"]}


# ─────────────────────────────────────────────────────────────────────────────
# The run completes and the document is well-formed.
# ─────────────────────────────────────────────────────────────────────────────

def test_the_golden_run_produces_the_expected_document(wired):
    """One pass over the whole CLI, asserting the shape before the numbers."""
    fixture, state_dir = wired
    code, doc = _run(state_dir)

    assert code == 0, f"the golden run failed with exit {code}"
    assert doc["schema_version"] == "3.1"
    assert doc["window"]["window_id"] == WINDOW
    assert doc["window"]["window_hours"] == 24
    assert doc["run"]["query_end"].startswith("2026-11-12T16:20")
    assert doc["run"]["mode"] == "tokens_and_dollars"
    # The scope is carried as the full label selector, not the bare name, so
    # what the document shows is exactly what was sent. Four shadow EPP
    # deployments emit full metric sets at zero; an unscoped query would
    # average this cluster's real numbers against them.
    assert doc["run"]["epp_scope"] == (
        'app_kubernetes_io_name="maple-production-epp-v7"')
    assert doc["run"]["data_trust"] == "ok"

    # Five models, and every one of them accounted for: nothing may vanish
    # between producing an entry and writing the document.
    ids = ({e["entry_id"] for e in doc["entries"]}
           | {e["entry_id"] for e in doc["dark"]}
           | {e["entry_id"] for e in doc["suppressed"]})
    for expected in ("HL-001-prefix-placement", "HL-002-prefill-kv-imbalance",
                     "HL-003-request-waste", "HL-004-nixl-expiry"):
        assert expected in ids, f"{expected} is missing from the document"
    assert len([i for i in ids if i.startswith("HL-005")]) == 3

    assert doc["totals"]["open_entries"] == 3
    assert doc["totals"]["dark_entries"] == 4


def test_the_three_headline_numbers_are_what_the_cluster_says(wired):
    """The hand-worked figures, as outputs rather than as inputs.

    Each one is reachable by hand from the shown work in the same document,
    which is the point: a reader who distrusts the tool can check it without
    access to the tool.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)
    by_id = _by_id(doc)

    kv = by_id["HL-002-prefill-kv-imbalance"]
    assert kv["headline_unit"] == "effective_pods"
    assert kv["recoverable"]["effective_pods"]["value"] == pytest.approx(
        9.29, abs=0.01)
    assert kv["recoverable"]["effective_pods"]["tier"] == "modeled"
    # 9.2903 x 4 GPUs x 86,400 s = 3,210,735 GPU-seconds of idle prefill
    # capacity per day. The document carries that too, so nobody multiplies.
    assert kv["recoverable"]["gpu_seconds/day"]["value"] == pytest.approx(
        3_210_735, rel=0.005)

    prefix = by_id["HL-001-prefix-placement"]
    assert prefix["headline_unit"] == "tokens/day"
    # R17: filtered + not_picked of the prefill-index producer, no haircut:
    # 400,000 + 3,200,000.
    assert prefix["recoverable"]["tokens/day"]["value"] == pytest.approx(
        3_600_000.0, rel=1e-6)
    assert prefix["recoverable"]["tokens/day"]["tier"] == "modeled"

    nixl = by_id["HL-004-nixl-expiry"]
    assert nixl["headline_unit"] == "requests/day"
    assert nixl["recoverable"]["requests/day"]["value"] == pytest.approx(150.0)
    assert nixl["recoverable"]["requests/day"]["tier"] == "measured", (
        "150 is a counter read and the only measured figure in the run"
    )
    # 150 x 2,000 tokens / 1,000 tokens per GPU-second = 300 GPU-seconds,
    # x $2.00 / 3600 = $0.17.
    assert nixl["recoverable"]["usd/day"]["value"] == pytest.approx(
        0.17, abs=0.01)
    assert nixl["recoverable"]["usd/day"]["tier"] == "speculative"


def test_the_ledger_leads_with_the_strongest_claim_not_the_biggest_number(
        wired):
    """The composition test. §5.4 and §7, together.

    HL-004 carries the smallest figure in the document and the only measured
    one. Within the entry the HEADLINE is the best-tiered unit, so it leads
    with 150 requests rather than with its larger speculative token figure —
    a report that led with the biggest number would make its weakest claim
    its loudest one.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    from detectors.headroom.units import TIER_ORDER

    for entry in doc["entries"]:
        headline = entry["headline_unit"]
        headline_tier = entry["recoverable"][headline]["tier"]
        for unit, body in entry["recoverable"].items():
            assert TIER_ORDER.index(headline_tier) <= TIER_ORDER.index(
                body["tier"]), (
                f"{entry['entry_id']} leads with {headline} ({headline_tier}) "
                f"while {unit} is better-tiered ({body['tier']})"
            )

    # Concretely, for the entry where it matters most.
    nixl = _by_id(doc)["HL-004-nixl-expiry"]
    assert nixl["headline_unit"] == "requests/day"
    assert nixl["recoverable"]["tokens/day"]["value"] > 150.0, (
        "the precondition for this test: a larger but weaker unit exists, "
        "and the headline still did not choose it"
    )

    # Ranks are dense and start at 1.
    assert sorted(e["rank"] for e in doc["entries"]) == [1, 2, 3]

    # No dollar figure anywhere is `measured`. The price constant is a public
    # list price, not this organization's billing rate, so nothing downstream
    # of it can ever be better than speculative.
    for entry in doc["entries"]:
        for unit, body in entry["recoverable"].items():
            if unit.startswith("usd"):
                assert body["tier"] == "speculative", (
                    f"{entry['entry_id']} claims {body['tier']} on {unit}"
                )
        for unit, body in (entry["actionable"] or {}).items():
            if unit.startswith("usd"):
                assert body["tier"] == "speculative"


def test_the_ranked_dollar_figure_is_the_actionable_one(wired):
    """$1,728.00, not $1,783.74. The rule that is easiest to get wrong.

    Idle capacity is real and it is the reason the entry exists, so the
    document shows both. But only whole pods can be removed, so only
    $1,728.00/day can be banked — and that is the figure the ordering uses.
    Ranking the larger one would overstate this entry against every other,
    invisibly, because both numbers are correct and correctly labelled.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)
    kv = _by_id(doc)["HL-002-prefill-kv-imbalance"]

    notional = kv["recoverable"]["usd/day"]["value"]
    actionable = kv["actionable"]["usd/day"]["value"]

    # 9.2903 pods x 4 GPUs x 24 h x $2.00 = $1,783.74; whole pods only:
    # 9 x 4 x 24 x $2.00 = $1,728.00.
    assert notional == pytest.approx(1783.74, abs=0.05)
    assert actionable == pytest.approx(1728.00, abs=0.01)
    assert actionable < notional

    # 0.20 for speculative, x 1.00 actionability for a plugin-ordering fix.
    assert kv["rank_score"] == pytest.approx(1728.00 * 0.20, rel=1e-6)
    assert kv["rank_score"] != pytest.approx(notional * 0.20, rel=1e-4)
    assert kv["rank"] == 1

    assert "not what the ranking" in kv["actionable"]["note"].lower() or (
        "idle capacity cannot be banked" in kv["actionable"]["note"].lower()
    ), (
        "a reader seeing two dollar figures will assume one is a mistake "
        "unless the document says which one is load-bearing and why"
    )


def test_the_recommended_actions_are_ordering_changes_not_weight_tuning(
        wired):
    """§4 throughout. This config has no weight fields.

    Weight-tuning advice would be the most natural thing to say about a
    scheduler and it would be unexecutable here, which is worse than saying
    nothing: the reader would go looking for a field that does not exist and
    conclude the tool had read a different cluster.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    for entry in doc["entries"]:
        action = entry["recommended_action"]
        assert action, f"{entry['entry_id']} recommends nothing"
        # `action_is_write` describes the HUMAN's fix, and for a scheduler
        # config change it is correctly True. What matters is that the flag
        # exists and is explicit, so a calling agent can see at a glance
        # that this item needs a person — the ledger never applies either
        # kind, and nothing in this package has a write verb to apply it
        # with (see test_constraints).
        assert isinstance(entry["action_is_write"], bool)
        assert entry["action_kind"] in (
            "plugin_ordering", "plugin_filter", "investigate", "none"), (
            f"{entry['entry_id']} recommends a {entry['action_kind']!r} "
            f"change. The executable levers on this cluster are plugin "
            f"ordering and filter thresholds."
        )
        # A bare search for "weight" is the wrong test, because the most
        # useful thing an entry can say about weights is that there are none
        # — HL-002 says "(there are no weights to tune)" and that sentence
        # is doing real work. So the scan looks for advice-SHAPED phrasing:
        # an imperative verb attached to a weight.
        lowered = action.lower()
        for banned in ("set weight", "set the weight", "adjust the weight",
                       "adjust weight", "tune the weight", "tune weight",
                       "increase the weight", "decrease the weight",
                       "raise the weight", "lower the weight",
                       "bump the weight", "weight:", "weight ="):
            assert banned not in lowered, (
                f"{entry['entry_id']} recommends weight tuning: "
                f"{action!r}. There are no weight fields in this config, so "
                f"this advice cannot be carried out."
            )
        assert entry["how_to_verify"] and entry["verify_query"], (
            "an action nobody can check afterwards is not actionable"
        )

    # Positively: the two scale entries express their fix as an ORDERING
    # change, which is the lever this config actually exposes.
    for entry_id in ("HL-001-prefix-placement",
                     "HL-002-prefill-kv-imbalance"):
        entry = _by_id(doc)[entry_id]
        assert entry["action_kind"] == "plugin_ordering"
        assert "ordering" in entry["recommended_action"].lower()

    # And HL-002 says out loud that the field a reader would reach for
    # first does not exist here.
    assert "no weights to tune" in (
        _by_id(doc)["HL-002-prefill-kv-imbalance"]["recommended_action"]
        .lower()), (
        "naming the absent lever is more useful than silence about it: a "
        "reader told only to 'rebalance' will go hunting for a weight field"
    )

    # The two ordering changes interact, and acting on one alone can worsen
    # the other. A ledger that ranked them independently without saying so
    # would be setting up a regression.
    kv_action = _by_id(doc)["HL-002-prefill-kv-imbalance"][
        "recommended_action"]
    assert "HL-001" in kv_action, (
        "HL-002 wants load-balancing last and HL-001 wants affinity to "
        "survive longer; the entry must say they are only compatible in "
        "one order"
    )


# ─────────────────────────────────────────────────────────────────────────────
# The dark entries. The ones with no number, which is the finding.
# ─────────────────────────────────────────────────────────────────────────────

def test_hl003_resolves_as_dark_and_not_as_a_fallback_number(wired):
    """The heart of the design, end to end.

    `vllm:num_requests_waiting_by_reason` is a gauge this cluster does not
    emit. The denominator — 864,000 requests/day — is healthy and present. An
    empty numerator over a healthy denominator coerces to a confident `0`,
    which renders as "0.00% of requests wasted" and reads as very good news.
    So HL-003 is DARK: no number, named blocking metric, stated fix.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    dark = {e["entry_id"]: e for e in doc["dark"]}
    assert "HL-003-request-waste" in dark, (
        "HL-003 produced a number. The metric it needs is absent, and any "
        "number here is manufactured."
    )
    entry = dark["HL-003-request-waste"]

    assert entry["detection_mode"] == "absent"
    assert entry["metrics"] == ("llm_d_epp_request_outcome_total",) or (
        list(entry["metrics"]) == ["llm_d_epp_request_outcome_total"]), (
        f"the blocking metric must be named exactly, got {entry['metrics']}"
    )
    assert entry["absent_over_7d"] == 1 and entry["series_count"] == 0
    # The detection query is built through epp_query(), so the scope shown
    # to the reader is the scope that actually ran. A pasted copy drifts the
    # moment traffic moves to a new EPP, and the drift lands in the one field a
    # reader would trust most.
    assert 'app_kubernetes_io_name="maple-production-epp-v7"' in (
        entry["detection_query"])
    assert "absent_over_time" in entry["detection_query"]
    assert entry["fix"] and entry["cost_of_fix"]
    assert entry["what_we_cannot_see"] and entry["why_it_matters"]

    # Structural: `recoverable` is a single null, not a map of units to
    # nulls, so there is nowhere for a number to be written and nothing for
    # a consumer to iterate looking for one.
    assert entry["recoverable"] is None
    assert entry["tier"] is None
    for forbidden in ("value", "actionable", "rank", "rank_score",
                      "estimate", "approximate", "fallback_value",
                      "headline_unit"):
        assert forbidden not in entry, (
            f"the dark entry carries a {forbidden!r} field. The whole point "
            f"is that there is nothing there to coerce."
        )


def test_the_worked_demonstration_of_the_zero_hazard_is_in_the_document(
        wired):
    """HL-003 has to SHOW why it is dark, not merely declare it.

    "Metric absent" is easy to read as "nothing to see here". The entry has
    to carry the arithmetic that would have been done — empty numerator over
    864,000 healthy requests — so the reader understands that the alternative
    was not a missing number but a convincing wrong one.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)
    entry = {e["entry_id"]: e for e in doc["dark"]}["HL-003-request-waste"]

    blob = json.dumps(entry)
    context = entry["context"]

    # The healthy denominator, which is what would have made a manufactured
    # zero look trustworthy. It travels WITH the entry rather than being
    # computed and dropped, because "metric absent" on its own reads as
    # "nothing to see here".
    denom = context["total_requests_per_day"]
    assert denom["value"] == pytest.approx(864_000.0)
    assert "fabricated zero" in denom["note"] or "confident" in denom["note"]
    assert "864,000" in entry["why_it_matters"], (
        "the pool's own request count must appear; it is what makes "
        "the fabricated zero convincing"
    )

    # And it is label-wrapped, not a bare float sitting where a consumer
    # walking the tree for numbers would find it.
    for key, value in context.items():
        assert not isinstance(value, (int, float)), (
            f"dark context {key!r} is a bare number"
        )
        if isinstance(value, dict) and "value" in value:
            assert any(k in value for k in
                       ("label", "note", "why_not_the_headline")), key
    # A magnitude for what would be invisible at a plausible rate, so "no
    # number" does not read as "no problem".
    # 0.5% of 864,000 requests = 4,320 prefills a day.
    assert "0.5%" in entry["why_it_matters"]
    assert "4,320" in entry["why_it_matters"]
    # And the sentence that names the trap directly.
    assert any("evidence of zero visibility" in c for c in entry["caveats"]), (
        "the entry must say that a 0% error rate here is evidence of zero "
        "VISIBILITY, not evidence of zero waste"
    )
    assert "refuses to guess" in entry["why_it_matters"]

    # The latency-bucket proxy is offered, but only as a labelled proxy
    # carrying its own reasons for not being the headline. Without those
    # reasons it becomes the headline by default, because it is the only
    # number on the page.
    assert "PROXY ONLY" in blob, (
        "the e2e_request_latency_seconds fallback must be labelled, or a "
        "reader will quote the only number in sight as the waste rate"
    )
    assert "cancelled DURING prefill" in blob, (
        "the decisive reason: the proxy cannot see the exact case that "
        "wastes the most GPU time"
    )


def test_a_dark_entry_cannot_smuggle_a_number_in_through_context(wired):
    """`context` is the one field that may hold a figure, so it is policed.

    This is the pressure point the design invites: a model that wants to
    report a number but has been told it cannot will reach for whatever
    free-form field is available. So the constructor rejects a bare number
    outright, and rejects a wrapped one that arrives without the caveat that
    makes it safe to read.
    """
    from detectors.headroom.errors import ValidationError
    from detectors.headroom.opportunities.base import DarkEntry

    # Still no way to set a recoverable value. That has not been loosened.
    with pytest.raises(TypeError):
        DarkEntry("HL-X", "t", recoverable=5.0)  # type: ignore[call-arg]

    # A bare float is refused, with the reason.
    with pytest.raises(ValidationError, match="bare number"):
        DarkEntry("HL-X", "t", context={"waste_rate": 0.05})

    # So is a wrapped one with no label to read it beside.
    with pytest.raises(ValidationError, match="no label"):
        DarkEntry("HL-X", "t", context={"waste": {"value": 0.05}})

    # Labelled evidence is allowed, which is the point of the field.
    ok = DarkEntry("HL-X", "t", context={
        "waste": {"value": 0.05, "label": "PROXY ONLY — a latency tail"}})
    assert ok.context["waste"]["value"] == 0.05
    assert ok.recoverable is None and ok.unit is None
    assert ok.recoverable_in("usd/day") is None
    assert ok.tier_for("usd/day") is None


def test_dark_instrumentation_reports_three_entries_and_no_number(wired):
    """HL-005 is x3, by design, and arguably the most valuable item here.

    GPU telemetry already paid for and unused; MFU series scraped and
    frozen; predictor metrics that do not exist. None of it has
    a magnitude, so none of it is ranked — a rank would read as "least
    important", which would be actively misleading.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    hl005 = [e for e in doc["dark"] if e["entry_id"].startswith("HL-005")]
    assert len(hl005) == 3, (
        f"expected three dark-instrumentation entries, got "
        f"{[e['entry_id'] for e in hl005]}"
    )

    # All three detection modes are represented, which is what makes the
    # absent-vs-flat distinction worth having at all.
    modes = {e["detection_mode"] for e in hl005}
    assert modes == {"absent", "scraped_but_flat", "present_unused"}, modes

    for entry in hl005:
        assert entry["fix"] and entry["fix_kind"]
        assert entry["cost_of_fix"]
        assert entry["recoverable"] is None
        assert "value" not in entry

    # None of them is ranked.
    ranked_ids = {e["entry_id"] for e in doc["entries"]}
    for entry in hl005:
        assert entry["entry_id"] not in ranked_ids
        assert "rank" not in entry


def test_the_frozen_mfu_metrics_are_caught_by_the_liveness_check(wired):
    """§9.2, end to end. The case a presence check passes as healthy.

    The MFU series (one per server) are scraped every interval and have not
    moved in seven days, because `--enable-mfu-metrics` is unset. `absent_over_time()`
    returns 0 for them — present — so presence alone would have called this
    the best-instrumented thing on the cluster.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    flat = [e for e in doc["dark"]
            if e["detection_mode"] == "scraped_but_flat"]
    assert len(flat) == 1, [e["entry_id"] for e in flat]
    entry = flat[0]

    assert entry["series_count"] == 40, (
        "the series count is the evidence that these are scraped, not "
        "missing, and it must be shown"
    )
    assert entry["increase_7d"] == 0.0, (
        "zero increase over seven days is the whole finding"
    )
    assert entry["absent_over_7d"] in (0, 0.0, False), (
        "the precondition for this test: a presence check PASSES these, so "
        "the liveness check is the only thing standing between the reader "
        "and a false clean bill of health"
    )
    assert "enable-mfu-metrics" in json.dumps(entry), (
        "the fix is one unset flag and the entry must name it"
    )


def test_the_document_says_plainly_that_almost_nothing_is_measured(wired):
    """"Nothing here is measured" is a finding, not a blank.

    On this cluster exactly one figure is `measured`, and the reason the rest
    are not is HL-005: the metric family that would ground them is dark. A
    report that did not say so would simply look like a confident document.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    totals = doc["totals"]
    assert totals["entries_by_tier"].get("measured", 0) <= 1, (
        f"more entries claim `measured` than this cluster can support: "
        f"{totals['entries_by_tier']}"
    )
    assert "MFU" in totals["fully_measured_note"], (
        "the totals must point at the cause of their own weak tiers"
    )
    assert "HL-005" in totals["fully_measured_note"]

    # The weakest constants name themselves and offer a route to improvement.
    weakest = {w["key"] for w in doc["provenance"]["weakest_links"]}
    assert "cost.usd_per_gpu_hour" in weakest
    assert "throughput.prefill_tokens_per_gpu_second" in weakest
    for link in doc["provenance"]["weakest_links"]:
        assert link["how_to_improve"], (
            f"{link['key']} is named as a weak link with no way to fix it, "
            f"which is just a complaint"
        )

    # And the things that LOOK dark but are not, so a reader does not go
    # fixing correctly-functioning idle infrastructure.
    not_dark = json.dumps(doc["not_dark"])
    assert "shadow" in not_dark.lower() or "v5" in not_dark
    assert "stale_endpoints" in not_dark
    for item in doc["not_dark"]:
        assert item["why_not_dark"] and item["correct_response"]


# ─────────────────────────────────────────────────────────────────────────────
# Reproducibility, and the state it leaves behind.
# ─────────────────────────────────────────────────────────────────────────────

def test_the_same_fixture_and_the_same_at_give_the_same_numbers(wired):
    """`--at` pins the answer, so a document can be re-derived later.

    Without this, re-running to check a figure produces a different figure
    and there is no way to tell a real change from nondeterminism. The run
    id and timestamps differ between the two runs; nothing else may.
    """
    fixture, state_dir = wired
    _, first = _run(state_dir)
    _, second = _run(state_dir)

    def numbers(doc):
        out = {}
        for entry in doc["entries"]:
            for unit, body in entry["recoverable"].items():
                out[f"{entry['entry_id']}/{unit}"] = (
                    body["value"], body["tier"])
            out[f"{entry['entry_id']}/rank"] = entry["rank"]
        return out

    assert numbers(first) == numbers(second)
    assert first["window"]["window_id"] == second["window"]["window_id"]

    # The second run SUPERSEDED the first rather than adding an observation,
    # because both land in the same window. That is the window design doing
    # its job, and it is visible in the document.
    assert second["window"]["runs_in_this_window"] == 2
    assert second["window"]["first_run_in_window"] is False
    assert second["window"]["coverage"]["data_windows"] == 1, (
        "two runs in one window must be one observation, not two"
    )


def test_the_run_leaves_a_consistent_ledger_behind(wired):
    """The state is the product; the JSON is a view of it.

    Checked after the run rather than during, because the failure this
    catches is a document that looks right while the stored rows the next
    run will read from do not match it.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)
    widx = doc["window"]["window_index"]

    from detectors.headroom.state import Ledger

    with Ledger(state_dir / "headroom_state.db") as ledger:
        assert ledger.conn.execute(
            "SELECT COUNT(*) FROM run WHERE status = 'ok'"
        ).fetchone()[0] == 1

        cov = ledger.window_row(24, widx)
        assert cov["state"] == "data"
        assert cov["data_trust"] == "ok"

        # Every ranked entry has a measurement row carrying the same number
        # the document printed, in the same unit.
        for entry in doc["entries"]:
            row = ledger.conn.execute(
                "SELECT * FROM measurement WHERE entry_id = ? "
                "AND window_index = ? AND window_hours = 24",
                (entry["entry_id"], widx)).fetchone()
            assert row is not None, f"{entry['entry_id']} stored no row"
            assert row["value"] == pytest.approx(
                entry["recoverable"][entry["headline_unit"]]["value"])
            assert row["unit"] == entry["headline_unit"]
            assert row["tier"] == entry["recoverable"][
                entry["headline_unit"]]["tier"]

        # Every dark entry has a dark_observation row, and the table has no
        # column that could hold a value even if a model tried to write one.
        cols = {r[1] for r in ledger.conn.execute(
            "PRAGMA table_info(dark_observation)")}
        assert not (cols & {"value", "amount", "estimate", "recoverable"}), (
            f"dark_observation grew a value column: {sorted(cols)}"
        )
        for entry in doc["dark"]:
            row = ledger.conn.execute(
                "SELECT * FROM dark_observation WHERE entry_id = ? "
                "AND window_index = ?",
                (entry["entry_id"], widx)).fetchone()
            assert row is not None, f"{entry['entry_id']} stored no dark row"

        # Lifecycle: first window, so everything is new and nothing is aged.
        states = ledger.all_entry_states()
        assert states, "the run recorded no entry state at all"
        for row in states:
            assert int(row["age_windows"]) == 0
            assert int(row["observed_windows"]) == 1
            assert row["judgement"] == "insufficient_coverage", (
                "one window cannot support a judgement, and the ledger must "
                "say so rather than ranking on it silently"
            )
            assert row["status"] != "insufficient_coverage", (
                "coverage is a judgement, never a status"
            )


def test_every_number_in_the_document_replays_from_its_own_shown_work(wired):
    """§6.3, applied to the finished document rather than to one entry.

    The failure being caught is a document whose displayed work and
    displayed answer came from different code paths. A reader cannot detect
    that, and it destroys the value of showing the work at all — so the run
    aborts rather than publishing it.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    from detectors.headroom import headroom

    checked = 0
    for entry in doc["entries"]:
        steps = entry["arithmetic"]
        assert steps, f"{entry['entry_id']} shows no work"
        for step in steps:
            replayed = headroom._eval_substituted(step["substituted"])
            if replayed is None:
                continue  # not all steps are closed-form arithmetic
            stated = step["result"]
            drift = (abs(replayed - stated) / abs(stated)) if stated else 0.0
            assert drift <= headroom.REPLAY_TOLERANCE, (
                f"{entry['entry_id']}: `{step['substituted']}` evaluates to "
                f"{replayed} but the document states {stated} "
                f"({drift:.2%} drift)"
            )
            checked += 1

        # The headline must be one of the replayed steps, not an unshown
        # number sitting beside some arithmetic about something else.
        headline = entry["headline_unit"]
        assert any(s["unit"] == headline for s in steps), (
            f"{entry['entry_id']} shows no step in its headline unit "
            f"{headline}"
        )

    assert checked >= 8, (
        f"only {checked} steps were replayable; the check is not actually "
        f"exercising the document"
    )


def test_a_planted_arithmetic_error_aborts_the_whole_run(wired, monkeypatch):
    """The abort has to be real, or the replay check is decoration.

    Publishing a document with a known-bad number and a warning attached
    would be worse than publishing nothing: the number gets quoted and the
    warning does not.
    """
    fixture, state_dir = wired

    from detectors.headroom import headroom
    from detectors.headroom.opportunities import prefix_placement

    real_run = prefix_placement.run

    def sabotaged(ctx):
        entry = real_run(ctx)
        # The shown work stays correct; only the answer moves. That is the
        # realistic shape of this bug — a refactor that changes one path.
        object.__setattr__(entry, "recoverable", entry.recoverable * 1.25)
        return entry

    monkeypatch.setattr(prefix_placement, "run", sabotaged)

    out = fresh_out(state_dir)
    code = headroom.main(
        ["--state", str(state_dir), "run", "--at", AT,
         "--out", str(out),
         "--cluster", str(CLUSTER_FILE)])
    assert code == headroom.EXIT_REPLAY_MISMATCH, (
        f"a 25% arithmetic error produced exit {code}. The run must abort."
    )
    assert not list((state_dir / "runs").glob("*.json")) and output_doc(out) == {}, (
        "a document was written despite a known-bad number in it"
    )


# ─────────────────────────────────────────────────────────────────────────────
# The rendered report, and tokens_only.
# ─────────────────────────────────────────────────────────────────────────────

def test_the_markdown_report_renders_and_shows_its_work(wired):
    """The human artifact. A number without visible work is just a number."""
    fixture, state_dir = wired
    code, _ = _run(state_dir, "--report", "{state}/reports/{window_id}.md")
    assert code == 0

    text = (state_dir / "reports" / f"{WINDOW}.md").read_text()

    assert "9.29" in text
    assert "3,600,000" in text or "3.6" in text
    assert "150" in text
    assert "1,728.00" in text or "1728.00" in text

    # Tier words appear beside the figures, not only in a legend.
    for word in ("measured", "modeled", "speculative"):
        assert word in text.lower()

    # The dark entries are in the report, not filtered out for having no
    # number to put in a table.
    assert "HL-003" in text
    assert "HL-005" in text
    assert "dark" in text.lower()

    # The window, and its length, so nobody reads "1 window" as "1 day"
    # without being told the scale.
    assert WINDOW in text
    assert "24" in text

    # Thin coverage is stated in the human artifact too, not only in the
    # JSON a human will not read.
    assert "coverage" in text.lower()


def test_tokens_only_mode_omits_every_dollar_figure(wired):
    """§7.5. OMITTED, never null and never zero.

    A null invites `value or 0`. A zero is a lie. An absent key makes a
    consumer that wanted dollars raise a KeyError — the correct outcome when
    it has been told dollars are unavailable.
    """
    fixture, state_dir = wired
    code, doc = _run(state_dir, "--mode", "tokens_only")
    assert code == 0
    assert doc["run"]["mode"] == "tokens_only"

    for entry in doc["entries"]:
        assert "usd/day" not in entry["recoverable"], (
            f"{entry['entry_id']} leaks a dollar figure"
        )
        assert "gpu_seconds/day" not in entry["recoverable"], (
            f"{entry['entry_id']} leaks GPU-seconds, which are one "
            f"multiplication from dollars and carry the same speculative "
            f"throughput constant"
        )
        for unit, body in entry["recoverable"].items():
            assert body["value"] is not None, (
                f"{entry['entry_id']}/{unit} is present but null"
            )
        for unit in (entry["actionable"] or {}):
            assert not unit.startswith("usd"), (
                f"{entry['entry_id']} leaks dollars via actionable/{unit}"
            )

    assert doc["totals"]["sum_usd_per_day_actionable"] is None
    assert "tokens_only" in doc["totals"]["sum_usd_per_day_note"]

    # And the mode is recorded in the ledger, under a CHECK, so a later
    # reader of this window cannot mistake "no dollars were asked for" for
    # "dollars came out zero".
    from detectors.headroom.state import Ledger

    with Ledger(state_dir / "headroom_state.db") as ledger:
        assert ledger.conn.execute(
            "SELECT mode FROM run ORDER BY run_id DESC LIMIT 1"
        ).fetchone()[0] == "tokens_only"


def test_the_last_line_of_stdout_is_the_json_path(wired, capsys):
    """The CLI contract a calling agent depends on. §13.3.

    Warnings go to stderr precisely so this stays true no matter how many of
    them there are — and on this cluster there is at least one.
    """
    fixture, state_dir = wired

    from detectors.headroom import headroom

    code = headroom.main(
        ["--state", str(state_dir), "run", "--at", AT,
         "--out", str(fresh_out(state_dir)),
         "--cluster", str(CLUSTER_FILE)])
    assert code == 0

    captured = capsys.readouterr()
    last = captured.out.strip().splitlines()[-1]
    assert last.endswith(".json")
    with open(last) as fh:
        assert json.load(fh)["window"]["window_id"] == WINDOW

    # The warnings really did go to stderr, or the contract held by accident.
    assert captured.err.strip(), (
        "this cluster produces warnings; if none reached stderr, the "
        "stdout-is-just-the-path property has not actually been tested"
    )
    assert "coverage" in captured.err.lower()


def test_no_calendar_day_field_appears_anywhere_in_the_output(wired):
    """The ledger is window-keyed, and the document must not suggest otherwise.

    A `days_since` field would invite a consumer to reason in calendar time,
    and the whole point of windows is that five runs in one afternoon are one
    observation while a quiet week is a week of gaps.
    """
    fixture, state_dir = wired
    _, doc = _run(state_dir)

    from detectors.headroom import headroom

    # Raises on any disallowed key, naming its path in the document.
    headroom._assert_no_day_fields(doc)

    # The one legitimate exception is the pinned constants, which measure how
    # long ago a PERSON read a config file the tool is forbidden to read.
    pinned = doc["provenance"]["pinned_constants"]
    assert pinned, "the pinned constants must be recorded with every run"
    for row in pinned:
        assert "age_days" in row and row["verified_on"]
        assert row["provenance"]
        assert row["is_stale"] is False
    keys = {p["key"] for p in pinned}
    assert "engine_ttl" in keys, (
        "engine_ttl: -1 is HL-004's central puzzle — expiry happening every "
        "day under an infinite TTL — and the ledger must record that it was "
        "assumed rather than read"
    )


def test_the_values_the_fixture_feeds_in_are_the_invented_ones():
    """A guard on the test data itself.

    Every number above is only meaningful if the fixture holds the invented
    day as written down here. If someone adjusts a fixture value to make a
    test pass, this fails and says so.
    """
    assert OBSERVED["nixl_expired_24h"] == 150.0
    # R3/R17: the prefill-index producer's own misses (1% filtered, 8%
    # not_picked); the decode-index producer's 38M `filtered` is in the
    # fixture only to prove it is not read.
    assert OBSERVED["miss_filtered"] == pytest.approx(400_000.0, rel=1e-3)
    assert OBSERVED["miss_not_picked"] == pytest.approx(3_200_000.0, rel=1e-3)
    assert OBSERVED["decode_index_filtered"] == pytest.approx(38_000_000.0)
    assert OBSERVED["prompt_tokens_24h"] == pytest.approx(1.5e9, rel=0.01)
    assert OBSERVED["local_compute_share"] == pytest.approx(0.02, rel=0.05)
    assert OBSERVED["total_requests_24h"] == 864_000.0
    assert OBSERVED["mfu_series"] == 40.0
    assert OBSERVED["dcgm_series"] == 160.0  # scoped: 40 pods x 4 GPUs
    assert OBSERVED["stale_endpoints"] == 0.0
    assert OBSERVED["prefill_pods"] == 24

    # And the two headline figures, by hand, from those inputs alone.
    assert (OBSERVED["miss_filtered"] * (1 - 0)
            + OBSERVED["miss_not_picked"]) == pytest.approx(
        3_600_000.0, rel=1e-6)
    # mean/max = 0.19 / 0.31 = 0.6129, so 24 - 24 x 0.6129 = 9.29
    # effective pods idle.
    effective = (OBSERVED["prefill_pods"]
                 - OBSERVED["prefill_pods"]
                 * OBSERVED["kv_mean"] / OBSERVED["kv_max"])
    assert effective == pytest.approx(9.29, abs=0.01)
    assert 9.29 * 4 * 86_400 / 3600 * 2.00 == pytest.approx(1783.68, abs=0.01)


def test_the_baseline_fixture_is_what_the_golden_fixture_installs(
        golden_fixture):
    """`golden_fixture` must be the invented test day, not an empty stub.

    If the baseline ever stops being installed, every assertion above would
    fail loudly — but with a confusing "no series" error rather than the
    real cause, so this names it.
    """
    fresh = type(golden_fixture)()
    _install_baseline(fresh)
    assert fresh.patterns, "the baseline installs no patterns at all"
    assert len(golden_fixture.patterns) == len(fresh.patterns)
