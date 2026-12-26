"""The order of the Findings page's hand-offs (issue #110): worst first,
from saved data only. Pure functions; made-up findings."""
from __future__ import annotations

import pytest

from ascender import worst_first as wf


def finding(cid, *, pool="oak", target=None, value=None, result="missed", priority=None,
            days=("2026-11-25",), goal=True):
    g = ({"goal_id": "g", "priority": priority, "target": target, "result": result,
          "value": value} if goal else None)
    return {"case_id": cid, "pool_id": pool, "goal": g, "found": {"days": list(days)}}


# -- over_goal ---------------------------------------------------------------- #


@pytest.mark.parametrize("value,target,want", [
    (10.0, "< 2 s", 5.0),             # an upper limit: value / target
    (1.0, "<= 0.2 %", 5.0),
    (300.0, "< 100 ms", 3.0),
    (0.5, ">= 0.95", 1.9),            # a lower limit: target / value
    (2.0, "> 4", 2.0),
    (2.0, "< 2", 1.0),                # on a strict limit: missed, by nothing
])
def test_over_goal_for_upper_and_lower_limits(value, target, want):
    assert wf.over_goal(value, target) == pytest.approx(want)


@pytest.mark.parametrize("value,target", [
    (1.0, "< 2 s"),                   # met
    (2.0, "<= 2 s"),                  # met, on the line
    (0.99, ">= 0.95"),                # met
    (0.0, ">= 0.95"),                 # a zero value
    (3.0, "< 0"),                     # a zero target
    (-1.0, "< 2"),                    # below zero
    (5.0, "== 2"),                    # no side to be over
    (5.0, "about 2"),                 # a target it can't read
    (5.0, None),
    (5.0, ""),
    (None, "< 2"),                    # no number saved
    ("5", "< 2"),                     # not a number
    (True, "< 0.5"),                  # a bool is not a number
    (float("nan"), "< 2"),
    (float("inf"), "< 2"),
])
def test_over_goal_never_guesses(value, target):
    assert wf.over_goal(value, target) is None


def test_miss_reads_only_a_goal_the_map_says_was_missed():
    assert wf.miss(finding("a", target="< 2", value=10.0)) == 5.0
    assert wf.miss(finding("a", target="< 2", value=10.0, result="met")) is None
    assert wf.miss(finding("a", target="< 2", value=10.0, result="not known")) is None
    assert wf.miss(finding("a", goal=False)) is None


# -- the words ------------------------------------------------------------------ #


@pytest.mark.parametrize("x,text", [(5.0, "5×"), (2.0, "2×"), (1.94, "1.9×"),
                                    (1.9, "1.9×"), (4.98, "4.9×"), (12.4, "12×"),
                                    (19.99, "19×"), (1.0, "1×")])
def test_times(x, text):
    assert wf.times(x) == text


def test_label_says_how_far_and_only_red_from_five_times():
    assert wf.label(finding("a", target="< 2", value=10.0)) == ("5× over goal", True)
    # Rounded down, so the words and the red agree.
    assert wf.label(finding("a", target="< 2", value=9.9)) == ("4.9× over goal", False)
    assert wf.label(finding("a", target="< 2 s", value=2.08)) == ("Just over goal", False)
    assert wf.label(finding("a", target=">= 1", value=0.99)) == ("Just under goal", False)
    assert wf.label(finding("a", target="< 2", value=4.0)) == ("2× over goal", False)
    assert wf.label(finding("a", target=">= 0.9", value=0.1)) == ("9× under goal", True)
    assert wf.label(finding("a", goal=False)) == ("No goal", False)
    assert wf.label(finding("a", target="< 2", value=1.0, result="met")) == ("Goal met", False)
    assert wf.label(finding("a", target="odd", value=9.0)) == ("Goal missed", False)
    assert wf.label(finding("a", result="not known")) == ("Goal not known", False)
    assert wf.label(finding("a", result=None)) == ("Goal not checked", False)


# -- the order ------------------------------------------------------------------ #


def ids(fs):
    return [f["case_id"] for f in fs]


def test_the_size_of_the_miss_comes_before_goal_priority():
    """The owner's choice (2026-12-15): a low-priority goal missed by more
    is above a high-priority goal missed by less."""
    big_low = finding("big-low", target="< 1", value=5.0, priority=4)
    small_high = finding("small-high", target="< 1", value=2.0, priority=1)
    met_high = finding("met-high", target="< 1", value=0.5, result="met", priority=1)
    none = finding("none", goal=False)
    assert ids(wf.order([none, met_high, small_high, big_low])) == \
        ["big-low", "small-high", "met-high", "none"]


def test_a_miss_whose_size_cant_be_worked_out_still_comes_before_a_met_goal():
    """A lower limit missed with a value of zero (every request missed) has
    no size, but it is a miss: it goes after the misses with a size and
    before every met goal, whatever the priorities."""
    sized = finding("sized", target="< 1", value=2.0, priority=3)
    zero = finding("zero", target=">= 0.95", value=0.0, priority=2)
    odd = finding("odd", target="odd", value=9.0, priority=4)
    met_high = finding("met-high", target=">= 0.95", value=0.99, result="met", priority=1)
    none = finding("none", goal=False)
    assert ids(wf.order([none, met_high, odd, zero, sized])) == \
        ["sized", "zero", "odd", "met-high", "none"]


def test_then_priority_then_days_seen_then_newest_day_then_id():
    a = finding("a", priority=2, result="met")
    b = finding("b", priority=1, result="met", days=["2026-11-20"])
    c = finding("c", priority=1, result="met", days=["2026-11-21", "2026-11-22"])
    d = finding("d", priority=1, result="met", days=["2026-11-24"])
    e = finding("e", priority=1, result="met", days=["2026-11-24"])
    no_pr = finding("no-pr", result="met", days=["2026-11-01", "2026-11-02", "2026-11-03"])
    assert ids(wf.order([no_pr, e, a, b, d, c])) == ["c", "d", "e", "b", "a", "no-pr"]


def test_ties_are_stable_and_bad_days_or_priorities_sort_last():
    x = finding("x", priority="high", result="met", days=["not-a-day"])
    y = finding("y", priority=float("nan"), result="met", days=[])
    z = finding("z", priority=True, result="met", days=["2026-11-25"])
    got = ids(wf.order([z, y, x]))
    assert got == ids(wf.order([x, y, z])) == ["z", "x", "y"]


def test_the_pool_with_the_worst_finding_comes_first():
    fs = [finding("elm-a", pool="elm", target="< 1", value=2.0),
          finding("oak-a", pool="oak", target="< 1", value=6.0),
          finding("oak-b", pool="oak", goal=False),
          finding("ash-a", pool="ash", goal=False)]
    got = [(p, ids(xs)) for p, xs in wf.by_pool(fs)]
    assert got == [("oak", ["oak-a", "oak-b"]), ("elm", ["elm-a"]), ("ash", ["ash-a"])]
