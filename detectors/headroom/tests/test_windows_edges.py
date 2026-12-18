"""Edges of the window helpers that the ledger tests never reach.

The ledger tests drive these helpers with fresh entries and short streaks,
so three behaviours were never checked: a naive query time is refused, the
age marker past 29 windows, and where an above-threshold streak stops.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from detectors.headroom.windows import (
    above_streak, age_buckets, below_streak, window_index,
)


def test_window_index_refuses_a_naive_query_end():
    """A naive time could be local time. Guessing UTC would put the data in
    the wrong window, so it is refused instead."""
    with pytest.raises(ValueError, match="timezone-aware"):
        window_index(datetime(2026, 11, 13, 12, 0), 24)
    # The same instant with a zone is accepted.
    assert window_index(datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc),
                        24) == window_index(
        datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc), 24)


@pytest.mark.parametrize("age, marker", [
    (0, "NEW"),
    (2, "NEW"),
    (3, ""),
    (29, ""),
    (30, "30w+"),
    (89, "30w+"),
    (90, "90w+ — nobody has acted on this"),
    (500, "90w+ — nobody has acted on this"),
])
def test_age_bucket_edges(age, marker):
    """Each marker starts exactly at its edge and not one window early."""
    assert age_buckets(age) == marker


def test_above_streak_stops_at_the_first_window_not_above():
    """Only the newest unbroken run counts. Older windows above the
    threshold do not add to it, and a value equal to the threshold
    breaks it."""
    assert above_streak([0.9, 0.8, 0.3, 0.9, 0.9], 0.5) == 2
    assert above_streak([0.9, 0.5, 0.9], 0.5) == 1
    assert above_streak([0.9, None, 0.9], 0.5) == 1
    assert above_streak([0.1, 0.9], 0.5) == 0
    assert above_streak([], 0.5) == 0


def test_below_streak_stops_at_a_missing_value():
    """A None is not an observation below the threshold: it ends the run."""
    assert below_streak([0.1, None, 0.1], 0.25) == 1
    assert below_streak([0.1, 0.25, 0.1], 0.25) == 1
