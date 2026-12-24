"""The goal check's refusals: each way a goal, a day or a busy set ends
"not known" says why, and none is counted as met. Made-up pools only."""
from __future__ import annotations

import argparse
import json

import pytest
import yaml

import phase3_fakes as fk
from ascender import goals, slo
from detectors.core import scope

DAY = "2026-11-14"
T0 = goals.windows.day_start(DAY)
POOL = scope.Pool(id="oak", namespace="shared-serving")


def _view(pool=POOL, **kw):
    base = dict(pool=pool, shared_namespace=False, server_label=None, epps=["oak-epp"],
                epp_why=None, headroom=None, headroom_file=None)
    base.update(kw)
    return goals.PoolView(**base)


@pytest.fixture
def empty(tmp_path):
    """A snapshot folder with no series at all."""
    return goals.Series(tmp_path / "snap")


@pytest.fixture
def ws(tmp_path):
    return fk.write_workspace(tmp_path / "ws")


def _goal(doc, pool, gid):
    return {g["id"]: g for g in doc["pools"][pool]["goals"]}[gid]


# --------------------------------------------------------------------------- #
# Reading a goal
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("text", ["about 2 s", "", None, "< two"])
def test_a_target_not_like_a_comparison_is_refused(text):
    with pytest.raises(goals.GoalError, match="is not like '< 2 s'"):
        goals.parse_target(text)


@pytest.mark.parametrize("metric", [
    "llm_d_epp_request_error_total / llm_d_epp_request_total",
    "vllm_time_to_first_token_seconds (role prefill) p95",
    "headroom HL-002 effective_pods",
])
def test_side_is_refused_on_any_goal_that_is_not_an_epp_histogram(metric):
    m, why = goals.parse_measure({"metric": metric, "side": "prefill"})
    assert m is None and why == "side: only a goal on an EPP histogram can set it"


def test_an_epp_histogram_side_other_than_prefill_is_refused():
    m, why = goals.parse_measure({"metric": "llm_d_epp_request_ttft_seconds p95",
                                  "side": "decode"})
    assert m is None and why == "side 'decode': only 'prefill' is known (or leave it out)"


def test_an_epp_histogram_with_no_quantile_anywhere_is_refused():
    m, why = goals.parse_measure({"id": "ttft", "what": "TTFT is quick.",
                                  "metric": "llm_d_epp_request_ttft_seconds"})
    assert m is None and "is a histogram, but no quantile" in why


def test_the_quantile_can_come_from_the_goal_text():
    m, why = goals.parse_measure({"id": "ttft", "what": "TTFT p90 is quick.",
                                  "metric": "llm_d_epp_request_ttft_seconds"})
    assert why is None and m.quantile == pytest.approx(0.9)


@pytest.mark.parametrize("braces,why", [
    ("{streaming=true}", 'are not like {streaming="true"}'),
    ('{streaming="true", streaming="false"}', "name one label twice"),
])
def test_epp_histogram_labels_that_cannot_be_read_are_refused(braces, why):
    metric = f"llm_d_epp_request_ttft_seconds{braces} p95"
    m, got = goals.parse_measure({"metric": metric})
    assert m is None and got.startswith(f"metric {metric!r}: ") and why in got


def test_epp_histogram_labels_are_sorted():
    m, why = goals.parse_measure(
        {"metric": 'llm_d_epp_request_ttft_seconds{streaming="true", priority="40"} p95'})
    assert why is None and m.match == (("priority", "40"), ("streaming", "true"))


# --------------------------------------------------------------------------- #
# Measures that cannot be read
# --------------------------------------------------------------------------- #


def test_an_unknown_measure_is_not_known_never_a_number(empty):
    m = goals.Measure("made_up", "x")
    assert goals._compute(m, _view(), empty, DAY) == (None, {"why": "unknown measure made_up"})
    assert goals.span_parts(m, _view(), empty, DAY, [(0.0, 60.0)]) == (
        None, "unknown measure made_up")


def test_a_headroom_measure_has_no_spans(empty):
    m = goals.Measure("headroom", "HL-002", "effective_pods")
    assert goals.span_parts(m, _view(), empty, DAY, [(0.0, 60.0)]) == (
        None, "a whole-day figure from the headroom tool")


@pytest.mark.parametrize("measure", [
    goals.Measure("epp_ratio", "llm_d_epp_request_error_total", "llm_d_epp_request_total"),
    goals.Measure("epp_histogram", "llm_d_epp_request_ttft_seconds", quantile=0.95),
])
def test_epp_measures_with_no_known_epp_give_the_days_reason(empty, measure):
    view = _view(epps=None, epp_why="the traffic check stopped this pool's EPP rules")
    v, facts = goals._compute(measure, view, empty, DAY)
    assert v is None and facts == {"why": "the traffic check stopped this pool's EPP rules"}
    parts, why = goals.span_parts(measure, view, empty, DAY, [(0.0, 60.0)])
    assert parts is None and why == "the traffic check stopped this pool's EPP rules"
    # with no reason given, a plain one stands in
    _, facts = goals._compute(measure, _view(epps=None), empty, DAY)
    assert facts["why"].startswith("the EPPs that carried the pool's traffic are not known")


def test_a_shared_namespace_with_no_server_label_cannot_read_server_histograms(empty):
    m = goals.Measure("histogram", "vllm_time_to_first_token_seconds", role="prefill",
                      quantile=0.95)
    view = _view(shared_namespace=True, server_label=None)
    _, facts = goals._compute(m, view, empty, DAY)
    assert "its servers cannot be told apart" in facts["why"]
    parts, why = goals.span_parts(m, view, empty, DAY, [(0.0, 60.0)])
    assert parts is None and "its servers cannot be told apart" in why


def test_side_prefill_with_no_prefill_side_epp_is_not_known(empty):
    m = goals.Measure("epp_histogram", "llm_d_epp_request_ttft_seconds", quantile=0.95,
                      side="prefill")
    why = "no prefill-side EPP that day (no prefill/decode split)"
    assert goals._compute(m, _view(), empty, DAY) == (None, {"why": why})
    assert goals.span_parts(m, _view(), empty, DAY, [(0.0, 60.0)]) == (None, why)


def test_side_prefill_keeps_the_epp_match_label_on_the_prefill_epps():
    view = _view(epp_match={"label": "job", "values": ["a", "b"]},
                 epp_swaps=({"in_use": "b"},))
    m = goals.Measure("epp_histogram", "x", quantile=0.5, side="prefill")
    side, why = goals.side_view(view, m)
    assert why is None and side.epps == ["b"]
    assert side.epp_match == {"label": "job", "values": ["b"]}
    assert side.is_pool_epp({"job": "b"}) and not side.is_pool_epp({"job": "a"})


def test_spans_with_nothing_to_read_say_why(empty):
    m = goals.Measure("epp_histogram", "llm_d_epp_request_ttft_seconds", quantile=0.95)
    v, facts = goals._compute(m, _view(), empty, DAY, spans=[(T0, T0 + 60.0)])
    assert v is None and facts["why"]


def test_headroom_entry_with_no_figure_and_no_output_are_not_known():
    m = goals.Measure("headroom", "HL-002", "effective_pods")
    doc = {"entries": [{"entry_id": "HL-002", "recoverable": {"effective_pods": {}}}]}
    _, facts = goals._compute(m, _view(headroom=doc), None, DAY)
    assert facts == {"why": "HL-002 gives no effective_pods figure that day"}
    _, facts = goals._compute(m, _view(headroom={"entries": []}), None, DAY)
    assert facts == {"why": "the headroom tool lists no HL-002 entry that day"}
    _, facts = goals._compute(m, _view(headroom=None), None, DAY)
    assert facts == {"why": "the headroom tool has no output for this day"}


def test_a_token_count_histogram_has_no_unit():
    m = goals.Measure("epp_histogram", "llm_d_epp_request_input_tokens", quantile=0.5)
    assert not m.seconds
    assert goals._in_unit(512.0, m, None) == (512.0, "")
    assert goals._fmt(512.0, "") == "512.00"


def test_a_vllm_size_histogram_is_not_a_time():
    m, why = goals.parse_measure({"metric": "vllm:request_prompt_tokens (role decode) p95"})
    assert why is None and m.kind == "histogram"
    assert not m.seconds
    assert goals._in_unit(4000.0, m, None) == (4000.0, "")


def test_a_vllm_time_histogram_is_still_in_seconds():
    m, _why = goals.parse_measure({"metric": "vllm:time_to_first_token_seconds (role decode) p95"})
    assert m.seconds
    assert goals._in_unit(1.5, m, None) == (1.5, "s")
    assert goals._in_unit(1.5, m, "ms") == (1500.0, "ms")


def test_no_parts_have_no_value():
    m = goals.Measure("epp_ratio", "a", "b")
    assert goals._part_value(m, []) == (None, None, ())


# --------------------------------------------------------------------------- #
# A day read from a made-up snapshot
# --------------------------------------------------------------------------- #


def test_no_requests_on_the_pools_epps_is_not_known(ws):
    fk.write_day(ws, DAY, errors={p: (0.0, 0.0) for p in fk.POOLS})
    g = _goal(goals.check_day(ws, DAY), "oak", "errors")
    assert g["result"] == "not known"
    assert g["why"] == "llm_d_epp_request_total did not increase on the pool's EPPs that day"


def test_a_server_histogram_that_counted_nothing_is_not_known(ws):
    fk.write_day(ws, DAY, ttft={p: {1.0: 0.0, float("inf"): 0.0} for p in fk.POOLS})
    g = _goal(goals.check_day(ws, DAY), "oak", "ttft-p95")
    assert g["result"] == "not known"
    assert g["why"] == ("vllm_time_to_first_token_seconds_bucket for role prefill counted "
                        "no requests that day")


def test_a_bad_target_in_objective_is_not_known_not_skipped(ws):
    obj = yaml.safe_load((ws / "objective.yaml").read_text())
    obj["pools"]["oak"]["goals"][0]["target"] = "low"
    (ws / "objective.yaml").write_text(yaml.safe_dump(obj))
    fk.write_day(ws, DAY)
    g = _goal(goals.check_day(ws, DAY), "oak", "errors")
    assert g["result"] == "not known" and "is not like" in g["why"]


def test_a_pool_with_no_verdict_that_day_is_not_known(ws):
    fk.write_day(ws, DAY, pools=["oak", "elm"])
    g = _goal(goals.check_day(ws, DAY), "pine", "errors")
    assert g["result"] == "not known"
    assert g["why"] == "the day has no verdict of record for this pool"


def test_objective_with_no_goals_for_a_pool_says_so(ws):
    obj = yaml.safe_load((ws / "objective.yaml").read_text())
    obj["pools"]["pine"]["goals"] = []
    (ws / "objective.yaml").write_text(yaml.safe_dump(obj))
    fk.write_day(ws, DAY)
    doc = goals.check_day(ws, DAY)
    assert doc["pools"]["pine"] == {"goals": [],
                                    "why": "objective.yaml has no goals for this pool"}
    assert "pine: no goals checked (objective.yaml has no goals for this pool)" in \
        goals.lines(doc)


def test_a_day_with_no_verdict_is_refused(ws):
    with pytest.raises(goals.GoalError, match=f"{DAY} has no verdict of record yet"):
        goals.run(ws, DAY)


# --------------------------------------------------------------------------- #
# Busy sets
# --------------------------------------------------------------------------- #


GOAL = {"id": "ttft", "metric": "llm_d_epp_request_ttft_seconds p95", "target": "< 4 s"}


def test_no_busy_entry_for_the_pool_is_not_known(empty):
    assert goals.busy_sets(GOAL, _view(), empty, DAY, None, {}) == {
        "pressure": {"result": "not known", "why": "busy.json has no entry for this pool"}}


def test_busy_periods_not_found_and_peak_not_known_say_why(empty):
    out = goals.busy_sets(GOAL, _view(), empty, DAY,
                          {"result": "not known", "why": "no saturation series",
                           "peak_result": "not known", "peak_why": "no traffic"}, {})
    assert out["pressure"] == {"result": "not known",
                               "why": "busy periods not known: no saturation series"}
    assert out["peak"] == {"result": "not known",
                           "why": "the busiest hour is not known: no traffic"}
    assert goals.set_words("peak", out["peak"]) == (
        "not known in the busiest hour (the busiest hour is not known: no traffic)")


def test_a_pool_busy_all_day_is_marked(empty):
    wins = [{"id": "pressure-0000", "start": T0, "end": T0 + 600.0, "start_text": "00:00",
             "end_text": "00:10"}]
    out = goals.busy_sets(GOAL, _view(), empty, DAY,
                          {"result": "all day", "sets": {"pressure": wins}}, {})
    assert out["pressure"]["busy_most_of_day"] is True
    assert out["pressure"]["result"] == "not known"


@pytest.mark.parametrize("target,metric", [
    ("soon", "llm_d_epp_request_ttft_seconds p95"),
    ("< 4 s", "made_up_metric"),
])
def test_a_set_with_a_goal_that_cannot_be_read_is_not_known(empty, target, metric):
    out = goals.judge_set({"metric": metric, "target": target}, _view(), empty, DAY, [], {})
    assert out["result"] == "not known" and out["why"]
    assert "windows" not in out


def test_set_words_for_a_set_busy_most_of_the_day():
    b = {"result": "met", "value_text": "1.20 s", "minutes": 600, "windows": 1,
         "busy_most_of_day": True}
    assert goals.set_words("pressure", b) == (
        "met during busy periods (1.20 s over 600 min in 1 window); busy most of the day")


def test_set_words_for_a_set_with_another_name():
    assert goals.set_words("night", {"result": "not known", "why": "x"}) == (
        "not known in the night windows (x)")


def test_day_words_when_the_whole_day_is_not_known():
    g = {"result": "not known", "why": "no data",
         "sets": {"pressure": {"result": "none", "why": "no busy period today"}}}
    assert goals.day_and_busy_words(g) == "not known over the day (no data); no busy period today"
    assert goals.day_and_busy_words({"result": "met"}) is None


# --------------------------------------------------------------------------- #
# min_requests and the worst window
# --------------------------------------------------------------------------- #


def test_min_requests_comes_from_the_goal_first():
    assert goals._set_min_requests({"min_requests": 40}, {}, None) == (
        40, "the goal's min_requests")


def test_min_requests_with_bad_slo_settings_falls_back():
    # the SLO check reports bad settings itself; the set uses the default
    n, why = goals._set_min_requests({"min_requests": 0}, {}, None)
    assert n == goals.SET_MIN_REQUESTS and "not an upper limit" in why
    with pytest.raises(slo.SloError):
        slo.settings({"min_requests": 0}, {})


def test_min_requests_from_the_allowed_share():
    n, why = goals._set_min_requests({}, {}, {"allowed": 0.01, "threshold": 4.0})
    assert n == 500 and why == f"enough that {slo.BAD_FOR_A_MISS} bad requests make a miss"


def _row(i, v, result="met"):
    return {"id": f"w{i}", "start_text": "a", "end_text": "b", "value": v,
            "value_text": str(v), "result": result}


def test_the_worst_window_for_a_lower_limit_is_the_lowest():
    rows = [_row(1, 0.9), _row(2, 0.4, "missed"), _row(3, None), _row(4, 0.1, "not known")]
    assert goals._worst(rows, ">=", 0.5)["id"] == "w2"


def test_the_worst_window_for_an_exact_target_is_the_farthest():
    rows = [_row(1, 9.0), _row(2, 12.5), _row(3, 10.2)]
    assert goals._worst(rows, "==", 10.0)["id"] == "w2"
    assert goals._worst([_row(1, None)], "<", 1.0) is None


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _args(ws, redo=False):
    return argparse.Namespace(workspace=str(ws), day=DAY, redo=redo)


def test_the_command_stops_on_a_day_with_no_verdict(ws, capsys):
    assert goals._cmd(_args(ws)) == 1
    assert capsys.readouterr().out == f"STOPPED: {DAY} has no verdict of record yet\n"


def test_the_command_prints_the_goals_and_then_says_they_were_checked(ws, capsys):
    fk.write_day(ws, DAY)
    assert goals._cmd(_args(ws)) == 0
    first = capsys.readouterr().out
    assert first.startswith(f"Goals for {DAY}:\n") and "  oak errors: met" in first
    assert goals._cmd(_args(ws)) == 0
    assert capsys.readouterr().out.startswith(
        f"Goals for {DAY} (already checked; --redo to check again):")


def test_redo_judges_on_the_day_alone_when_busy_periods_cannot_be_found(ws, capsys):
    fk.write_day(ws, DAY)
    assert goals._cmd(_args(ws)) == 0
    capsys.readouterr()
    # the made-up day has no saturation series, so busy periods are not found
    assert goals._cmd(_args(ws, redo=True)) == 0
    out = capsys.readouterr().out
    assert f"Goals for {DAY}:" in out
    doc = json.loads(goals.path_for(ws, DAY).read_text())
    assert doc["snapshot_id"] == DAY


def test_the_command_needs_a_workspace(monkeypatch, tmp_path):
    from detectors.core import facts

    def nowhere():
        raise facts.FactsError("no workspace here")
    monkeypatch.setattr(facts, "find_workspace", nowhere)
    assert goals._cmd(argparse.Namespace(workspace=None, day=DAY, redo=False)) == 2
