"""A lookback other than 24h still gives figures per day (issue #370).

HL-001, HL-003 and HL-004 read counts with `increase(...[lookback])`, which
is the total over the lookback. On a steady pool a 48h lookback reads twice
the 24h total; the per-day figures must come out the same either way.
"""

from __future__ import annotations

import dataclasses
import re

import pytest

from detectors.headroom import headroom
from detectors.headroom.errors import ValidationError
from detectors.headroom.opportunities.base import DarkEntry, Opportunity
from detectors.headroom.tests.conftest import make_ctx
from detectors.headroom.units import per_day_factor

OUTCOME = "llm_d_epp_request_outcome_total"


def _outcome_present(f) -> None:
    """HL-003 takes its live path: the outcome counter is scraped and moving."""
    f.set_pattern(re.escape(OUTCOME), 40.0)
    f.set_pattern(r"absent_over_time\(" + re.escape(OUTCOME) + r"\{", 0.0)
    f.set_pattern(r"count\(" + re.escape(OUTCOME) + r"\{", 4.0)


def _steady_ctx(f, hours: int):
    """A context with an `hours` lookback on a steady pool: a total over the
    lookback is the 24h total times hours/24; a ratio of two totals and any
    question over another window are as at 24h."""
    ctx = make_ctx(f)
    base = ctx.query_fn
    window = f"[{hours}h"

    def query_fn(name, pql, lookback):
        result = base(name, pql.replace(window, "[24h"), "24h")
        if window in pql and "increase(" in pql and "/" not in pql and result.samples:
            result = dataclasses.replace(result, samples=tuple(
                {**s, "value": float(s["value"]) * hours / 24}
                for s in result.samples))
        return result

    return dataclasses.replace(ctx, query_fn=query_fn, lookback=f"{hours}h",
                               queries_run=[])


def _models():
    from detectors.headroom.opportunities import (
        nixl_expiry, prefix_placement, request_waste,
    )
    return {"HL-001-prefix-placement": prefix_placement,
            "HL-003-request-waste": request_waste,
            "HL-004-nixl-expiry": nixl_expiry}


@pytest.mark.parametrize("hours", [12, 48])
@pytest.mark.parametrize("entry_id", sorted(_models()))
def test_a_lookback_other_than_a_day_gives_the_same_figures_per_day(
        fixture, entry_id, hours):
    _outcome_present(fixture)
    model = _models()[entry_id]
    day = model.run(_steady_ctx(fixture, 24))
    other = model.run(_steady_ctx(fixture, hours))
    assert isinstance(day, Opportunity) and isinstance(other, Opportunity)
    assert other.unit == day.unit
    assert other.recoverable == pytest.approx(day.recoverable)
    assert set(other.recoverable_secondary) == set(day.recoverable_secondary)
    for unit, value in day.recoverable_secondary.items():
        assert other.recoverable_secondary[unit] == pytest.approx(value), unit
    # The scaling is shown work, and every step replays.
    checks = headroom.replay_check(other)
    assert not [c for c in checks if c["status"] == "mismatch"], checks
    shown = [c for c in checks if "_over_" in c["expr"]]
    assert shown and all(c["status"] == "ok" for c in shown), shown
    assert not any("_over_" in s.expr for s in day.arithmetic)


@pytest.mark.parametrize("hours", [12, 48])
def test_hl004_words_and_counts_are_per_day(fixture, hours):
    from detectors.headroom.opportunities import nixl_expiry

    day = nixl_expiry.run(_steady_ctx(fixture, 24))
    other = nixl_expiry.run(_steady_ctx(fixture, hours))
    for key in ("expired_per_day", "notification_to_expiry_ratio",
                "expiry_share_of_requests"):
        assert other.context_metrics[key] == pytest.approx(
            day.context_metrics[key]), key
    # The 7d average caveat compares a count per day with a count per day.
    assert other.caveats == day.caveats


def test_hl003_dark_entry_gives_requests_per_day(fixture):
    from detectors.headroom.opportunities import request_waste

    day = request_waste.run(_steady_ctx(fixture, 24))
    other = request_waste.run(_steady_ctx(fixture, 48))
    assert isinstance(day, DarkEntry) and isinstance(other, DarkEntry)
    assert (other.context["total_requests_per_day"]["value"]
            == pytest.approx(day.context["total_requests_per_day"]["value"]))
    assert other.why_it_matters == day.why_it_matters


@pytest.mark.parametrize("lookback, factor", [("24h", 1.0), ("48h", 0.5),
                                              ("12h", 2.0), ("1d", 1.0)])
def test_per_day_factor(lookback, factor):
    assert per_day_factor(lookback) == factor


@pytest.mark.parametrize("lookback", ["0h", "soon", ""])
def test_a_lookback_that_is_no_duration_is_refused(lookback):
    with pytest.raises(ValidationError):
        per_day_factor(lookback)
