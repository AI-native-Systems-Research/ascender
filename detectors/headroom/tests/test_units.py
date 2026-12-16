"""units.py, checked directly: the rate each phase reads, the refusals, and
the headline pick. The whole-detector tests reach most of this only through
prefill entries, so a decode or unknown-phase slip, or an assert_canonical
that stopped refusing, would otherwise pass. Every rate here is invented.
"""

from __future__ import annotations

import pytest

from detectors.headroom.errors import ValidationError
from detectors.headroom import units

RATES = {
    "throughput.prefill_tokens_per_gpu_second": 1000.0,
    "throughput.decode_tokens_per_gpu_second": 20.0,
    "cost.usd_per_gpu_hour": 3.0,
    "fleet.gpus_per_pod": 2,
}


def const(key):
    return RATES[key]


# tokens_to_gpu_seconds: each phase reads its own rate, anything else refused.

def _watching():
    asked = []

    def read(key):
        asked.append(key)
        return RATES[key]

    return asked, read


def test_prefill_tokens_use_the_prefill_rate():
    asked, read = _watching()
    assert units.tokens_to_gpu_seconds(5000.0, "prefill", read) == 5.0
    assert asked == ["throughput.prefill_tokens_per_gpu_second"]


def test_decode_tokens_use_the_decode_rate():
    asked, read = _watching()
    assert units.tokens_to_gpu_seconds(5000.0, "decode", read) == 250.0
    assert asked == ["throughput.decode_tokens_per_gpu_second"]


@pytest.mark.parametrize("phase", ["Prefill", "both", "", None])
def test_an_unknown_phase_is_refused_before_any_rate_is_read(phase):
    asked, read = _watching()
    # The "|" is escaped: unescaped, it is a regex "or", and the match would
    # pass on any message that merely contains "decode".
    with pytest.raises(ValueError, match=r"phase must be prefill\|decode, got "):
        units.tokens_to_gpu_seconds(5000.0, phase, read)
    assert asked == []


def test_a_zero_rate_is_refused_not_turned_into_zero_or_infinity():
    rates = dict(RATES, **{"throughput.decode_tokens_per_gpu_second": 0})
    with pytest.raises(ValidationError, match=r"divide by zero \(decode throughput\)"):
        units.tokens_to_gpu_seconds(5000.0, "decode", rates.__getitem__)


# The other conversions.

def test_gpu_seconds_to_dollars_goes_through_gpu_hours():
    assert units.gpu_seconds_to_usd_per_day(7200.0, const) == 6.0
    assert units.gpu_seconds_to_gpu_hours(7200.0) == 2.0


def test_effective_pods_become_a_day_of_each_pods_gpus():
    assert units.effective_pods_to_gpu_seconds(1.5, const) == 1.5 * 2 * 86400.0


# assert_canonical: invariant I3 in headroom.py rests on this refusal.

@pytest.mark.parametrize("unit", sorted(units.CANONICAL_UNITS))
def test_every_canonical_unit_passes(unit):
    assert units.assert_canonical(unit) == unit


@pytest.mark.parametrize("unit", ["usd/hour", "tokens", "USD/day", "gpu_hours/day", ""])
def test_a_unit_outside_the_list_is_refused(unit):
    with pytest.raises(ValidationError, match="is not canonical"):
        units.assert_canonical(unit)


def test_tokens_only_omits_exactly_the_dollar_and_gpu_second_units():
    assert units.TOKENS_ONLY_OMITTED == {"usd/day", "gpu_seconds/day"}
    assert units.TOKENS_ONLY_OMITTED <= units.CANONICAL_UNITS


# cap_tier: a ceiling can only lower a tier.

def test_no_ceiling_leaves_the_tier_alone():
    assert units.cap_tier("measured", None) == "measured"


def test_a_ceiling_lowers_a_better_tier_and_never_raises_a_worse_one():
    assert units.cap_tier("measured", "modeled") == "modeled"
    assert units.cap_tier("speculative", "measured") == "speculative"


def test_a_ceiling_that_is_not_a_tier_is_refused():
    with pytest.raises(ValueError, match="not a tier"):
        units.cap_tier("measured", "fine")


# best_tier and headline_unit: lead with the strongest claim.

def test_best_tier_is_the_strongest_present():
    assert units.best_tier({"usd/day": "speculative", "requests/day": "modeled"}) == "modeled"


def test_best_tier_refuses_an_empty_map():
    with pytest.raises(ValueError, match="non-empty"):
        units.best_tier({})


def test_the_headline_is_the_best_tier_unit():
    tiers = {"usd/day": "speculative", "tokens/day": "speculative",
             "requests/day": "measured"}
    assert units.headline_unit(tiers) == "requests/day"


def test_prefer_breaks_a_tie_in_its_own_order():
    tiers = {"tokens/day": "modeled", "requests/day": "modeled",
             "usd/day": "speculative"}
    assert units.headline_unit(tiers, prefer=("tokens/day", "requests/day")) == "tokens/day"
    assert units.headline_unit(tiers, prefer=("requests/day", "tokens/day")) == "requests/day"


def test_prefer_never_promotes_a_worse_tier():
    tiers = {"usd/day": "speculative", "tokens/day": "modeled"}
    assert units.headline_unit(tiers, prefer=("usd/day",)) == "tokens/day"


def test_with_no_preference_a_tie_falls_to_sorted_order():
    tiers = {"tokens/day": "modeled", "requests/day": "modeled"}
    assert units.headline_unit(tiers) == "requests/day"
    assert units.headline_unit(tiers, prefer=("usd/day",)) == "requests/day"


def test_headline_unit_refuses_an_empty_map():
    with pytest.raises(ValueError, match="non-empty tier map"):
        units.headline_unit({})
