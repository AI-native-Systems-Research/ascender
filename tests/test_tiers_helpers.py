"""The tier check's small helpers (ascender/tiers.py), called directly on
made-up figures: tier order, the settings refusals, the queue, outcome,
arrivals and prompt figures, the trace window choice, the words for a cause
not known, and the command's refusal when a day has no verdict yet."""
from __future__ import annotations

import argparse
import math

import pytest

from ascender import tiers as tm

INF = math.inf


def day(**kw):
    w = tm.Who("pod", ["oak-epp"], ["oak-epp"], [], "oak-serving", ("oak-pool",))
    return tm.Day(day="2026-11-14", pool="oak", who=w, **kw)


def buckets(n, under_1=0.0, under_10=0.0, under_60=0.0):
    """Cumulative queue buckets: n requests, some under 1, 10 and 60 s."""
    return {1.0: under_1, 10.0: under_10, 60.0: under_60, INF: n}


# --- order and numbers ------------------------------------------------------ #


def test_tier_order_puts_numbers_first_then_names():
    assert tm.tier_order(["40", "b", "60", "a", "60"]) == ["60", "40", "a", "b"]


@pytest.mark.parametrize("text,want", [("2.5", 2.5), ("x", None), (None, None)])
def test_num_reads_a_number_or_none(text, want):
    assert tm._num(text) == want


# --- settings --------------------------------------------------------------- #


@pytest.mark.parametrize("doc,words", [
    (["calm"], "must be a mapping"),
    ({"pools": ["oak"]}, "pools must be a mapping"),
    ({"defaults": {"calm": 1.5}}, "calm: a saturation level"),
    ({"defaults": {"trace_window": 15}}, "trace_window: auto, or a window length"),
    ({"defaults": {"trace_window": "7m"}}, "trace_window: auto, or a window length"),
    ({"defaults": {"min_requests": True}}, "min_requests: a whole number"),
    ({"defaults": {"levels": [0.9, 3]}}, "levels: a list of saturation edges"),
    ({"pools": {"oak": {"slowdown": 0}}}, "pools.oak.slowdown: a number above 0"),
    ({"defaults": {"colour": 1}}, "defaults.colour: not a setting"),
])
def test_settings_doc_refuses_a_bad_setting(doc, words):
    with pytest.raises(tm.TierError, match=words):
        tm.settings_doc(doc)


def test_settings_doc_keeps_auto_and_a_window_length():
    got = tm.settings_doc({"defaults": {"trace_window": "auto"},
                           "pools": {"oak": {"trace_window": "15m"}}})
    assert got["defaults"]["trace_window"] == "auto"
    assert got["pools"]["oak"]["trace_window"] == "15m"


def test_pool_settings_falls_back_to_the_defaults():
    assert tm.pool_settings({}, "oak") == tm.DEFAULTS
    cfg = tm.settings_doc({"defaults": {"calm": 0.4}})
    assert tm.pool_settings(cfg, "oak")["calm"] == 0.4


def test_load_config_without_a_file_is_the_defaults(tmp_path):
    cfg, sha = tm.load_config(tmp_path)
    assert sha is None and cfg["defaults"] == tm.DEFAULTS


# --- queue figures ---------------------------------------------------------- #


def test_queue_figures_not_read_is_not_known():
    assert tm.queue_figures(day(hist={"queue": "no series"}), "60", [0]) == \
        {"not known": "no series"}
    assert tm.queue_figures(day(), "60", [0]) == {"not known": "not read"}


def test_queue_figures_tier_with_no_series_is_zero_requests():
    assert tm.queue_figures(day(hist={"queue": {"40": [None]}}), "60", [0]) == \
        {"requests": 0.0}


def test_queue_figures_no_step_read_is_not_zero():
    got = tm.queue_figures(day(hist={"queue": {"60": [None, None]}}), "60", [0, 1])
    assert "not known" in got and "no step" in got["not known"]


def test_queue_figures_shares_and_counted_share():
    d = day(hist={"queue": {"60": [buckets(10, 6, 9, 10), None]}},
            counters={"fc_outcomes": {("60", "dispatched"): [16.0, 4.0],
                                      ("40", "dispatched"): [100.0, None]}})
    got = tm.queue_figures(d, "60", [0, 1])
    assert got["requests"] == 10.0
    assert got["share_over_1s"] == 0.4
    assert got["share_over_10s"] == 0.1
    assert got["share_over_60s"] == 0.0
    # 10 of the tier's 20 counted requests: the other tier's are not added
    assert got["counted_share"] == 0.5


def test_queue_figures_counted_share_left_out_with_no_outcomes():
    d = day(hist={"queue": {"60": [buckets(10, 10, 10, 10)]}},
            counters={"fc_outcomes": {("60", "dispatched"): [None]}})
    assert "counted_share" not in tm.queue_figures(d, "60", [0])


# --- outcome figures -------------------------------------------------------- #


def test_outcome_figures_not_read_is_not_known():
    assert tm.outcome_figures(day(counters={"outcomes": "gap"}), "outcomes", "60", [0],
                              {"failed": ("fail",)}) == {"not known": "gap"}


def test_outcome_figures_shares_by_words_in_the_outcome():
    d = day(counters={"outcomes": {("60", "Success"): [6.0, 1.0],
                                   ("60", "Failed"): [2.0, None],
                                   ("60", "cancelled"): [1.0, None],
                                   ("40", "Failed"): [50.0, 50.0]}})
    got = tm.outcome_figures(d, "outcomes", "60", [0, 1],
                             {"failed": ("fail",), "cancelled": ("cancel",)})
    assert got["requests"] == 10.0
    assert got["failed_share"] == 0.2
    assert got["cancelled_share"] == 0.1
    assert got["outcomes"] == ["Failed", "Success", "cancelled"]


def test_outcome_figures_no_requests_gives_no_shares():
    d = day(counters={"outcomes": {("60", "Success"): [None]}})
    assert tm.outcome_figures(d, "outcomes", "60", [0], {"failed": ("fail",)}) == \
        {"requests": 0.0}


# --- arrivals and prompt size ----------------------------------------------- #


def test_arrivals_per_min():
    d = day(counters={"arrivals": {("60", ""): [10.0, None, 20.0]}})
    assert tm.arrivals_per_min(d, "60", []) is None
    assert tm.arrivals_per_min(d, "40", [0]) == 0.0
    assert tm.arrivals_per_min(d, "60", [1]) is None
    # 30 requests in the two steps read: one minute
    assert tm.arrivals_per_min(d, "60", [0, 1, 2]) == 30.0
    assert tm.arrivals_per_min(day(counters={"arrivals": "no series"}), "60", [0]) is None


def test_prompt_mean():
    assert tm.prompt_mean(day(), "60", [0]) is None
    d = day(counters={"prompt_sum": {("60", ""): [300.0, 100.0]},
                      "prompt_count": {("60", ""): [3.0, 1.0], ("40", ""): [0.0, 0.0]}})
    assert tm.prompt_mean(d, "60", [0, 1]) == 100.0
    # no sum series for the tier, and a count of 0: not known, never 0
    assert tm.prompt_mean(d, "40", [0, 1]) is None


def test_tiers_of_reads_histograms_and_arrivals():
    d = day(hist={"ttft": {"60": [], "": []}, "queue": "no series"},
            counters={"arrivals": {("40", ""): [], ("", ""): []}})
    assert tm.tiers_of(d) == ["60", "40"]


# --- trace window ----------------------------------------------------------- #


def test_trace_length_set_by_the_owner():
    assert tm.trace_length({}, ["60"], "15m") == ("15m", "set in tiers.yaml: trace_window 15m")


def test_trace_length_with_no_tier():
    length, why = tm.trace_length({}, [], "auto")
    assert length == "1h" and "no tier had requests" in why


def test_trace_length_picks_the_shortest_full_window():
    # 1 request a step: 10 in a 5m window (too thin), 30 in 15m
    length, why = tm.trace_length({"60": [1.0] * tm.STEPS}, ["60"], "auto")
    assert length == "15m"
    assert "5m too thin: tier 60's median window had 10" in why


def test_trace_length_too_thin_even_at_an_hour():
    per = [None] * tm.STEPS
    per[0] = 1.0
    length, why = tm.trace_length({"60": per}, ["60"], "auto")
    assert length == "1h" and "even 1h was too thin" in why and "with gaps" in why


# --- words and lines -------------------------------------------------------- #


def test_cause_words_not_known():
    assert tm._cause_words({"kind": "not known"}, "60") == \
        "not known: a tier's calm arrivals are not known"


def test_cause_words_names_a_left_out_tier():
    c = {"kind": "own burst", "arrivals_rise": {"60": 2.0, "40": None},
         "left_out": {"tiers": ["20"], "why": "fewer than 100 requests at the level"}}
    assert tm._cause_words(c, "60") == (
        "tier 60's own burst: its arrivals rose and the lower tiers' did not (tier 60 x2.00; "
        "tier 20 left out: fewer than 100 requests at the level)")


def test_lines_names_a_pool_not_known():
    doc = {"pools": {"oak": {"result": "not known", "why": "could not be read: OSError: gone"}}}
    assert tm.lines(doc) == ["oak: not known (could not be read: OSError: gone)"]


def test_read_with_no_file_is_none(tmp_path):
    assert tm.read(tmp_path, "2026-11-14") is None


# --- the command ------------------------------------------------------------ #


def test_run_refuses_a_day_with_no_verdict(tmp_path):
    with pytest.raises(tm.TierError, match="2026-11-14 has no verdict of record yet"):
        tm.run(tmp_path, "2026-11-14")


def test_check_command_stops_on_a_day_with_no_verdict(tmp_path, capsys):
    args = argparse.Namespace(workspace=str(tmp_path), day="2026-11-14", redo=False)
    assert tm._cmd_check(args) == 1
    assert capsys.readouterr().out == "STOPPED: 2026-11-14 has no verdict of record yet\n"


def test_check_command_stops_on_a_bad_tiers_yaml(tmp_path, capsys):
    (tmp_path / "tiers.yaml").write_text("defaults: {calm: 2}\n", encoding="utf-8")
    args = argparse.Namespace(workspace=str(tmp_path), day="2026-11-14", redo=False)
    assert tm._cmd_check(args) == 1
    assert "STOPPED: tiers.yaml: defaults.calm: a saturation level" in capsys.readouterr().out
