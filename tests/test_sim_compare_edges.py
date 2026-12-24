"""The before/after compare's edge paths (ascender/sim/compare.py).

tests/test_sim_run.py and tests/test_sim_sweep.py cover the usual answers.
These cover the rest: the goals the simulator can't read and why
(goal_specs), the values that come out empty (percentile, seed_value, the
share of requests that did not complete), a target with no "better" side
(_met, worse, best), and a goal no simulated request has a time for
(build). Everything is made up and runs in-process.
"""
from __future__ import annotations

import pytest

from ascender.sim import compare as CP


def _goals(*goals):
    return {"pools": {"pool-a": {"goals": list(goals)}}}


def _rows(ttfts_ms, t=10.0):
    return [{"arrival_us": int(t * 1e6) + i, "ttft_us": v * 1000, "tpot_us": 20000,
             "e2e_us": v * 1000 + 50000, "scheduling_delay_us": 0, "fate": "completed"}
            for i, v in enumerate(ttfts_ms)]


WINS = [{"start": 0.0, "end": 100.0}]


# --------------------------------------------------------------------------- #
# goal_specs: why a goal can't be read
# --------------------------------------------------------------------------- #


def test_a_goal_that_is_not_a_mapping_is_skipped():
    ok = {"id": "ttft", "target": "< 2 s",
          "metric": "vllm:time_to_first_token_seconds (role colocated) p90"}
    specs = CP.goal_specs(_goals("not a goal", None, ok), "pool-a")
    assert [s["id"] for s in specs] == ["ttft"]


def test_a_target_that_does_not_parse_says_why():
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "fast please",
                                    "metric": "vllm:time_to_first_token_seconds "
                                              "(role colocated) p90"}), "pool-a")
    assert "target 'fast please' is not like" in spec["why"]
    assert "field" not in spec and "op" not in spec


def test_a_metric_that_does_not_parse_says_why():
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "< 2 s",
                                    "metric": "made_up_metric"}), "pool-a")
    assert "metric 'made_up_metric' is not a form" in spec["why"]
    assert spec["op"] == "<" and spec["better"] == "lower" and "field" not in spec


@pytest.mark.parametrize("metric, word", [
    ("headroom HL-001 ms", "headroom figure"),
    ("llm_d_epp_request_input_tokens p90", "histogram of sizes, not times"),
    ("vllm:request_prompt_tokens (role colocated) p95", "histogram of sizes, not times"),
])
def test_a_goal_that_is_not_a_request_time_says_what_it_is(metric, word):
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "< 2", "metric": metric}),
                            "pool-a")
    assert spec["why"].startswith("the simulator gives request times only")
    assert spec["why"].endswith(word) and "field" not in spec


@pytest.mark.parametrize("goal", [
    {"metric": 'inference_objective_request_duration_seconds{streaming="true"} p90'},
    {"metric": "inference_objective_request_duration_seconds p90", "side": "prefill"},
])
def test_a_goal_on_one_tier_or_side_can_not_be_read(goal):
    (spec,) = CP.goal_specs(_goals(dict(goal, id="g", target="< 2 s")), "pool-a")
    assert "carry no tier or prefill-side label" in spec["why"] and "field" not in spec


def test_a_server_time_the_simulator_does_not_give_says_which_it_is():
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "< 2 s",
                                    "metric": "vllm:request_prefill_time_seconds "
                                              "(role colocated) p90"}), "pool-a")
    assert spec["why"].startswith("vllm_request_prefill_time_seconds is not a request time")
    assert "field" not in spec


def test_an_epp_time_goal_is_read_with_no_role_note():
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "< 300 ms",
                                    "metric": "inference_objective_request_duration_seconds "
                                              "p90"}), "pool-a")
    assert (spec["field"], spec["q"], spec["unit"]) == ("e2e", 0.9, "ms")
    assert "role" not in spec["read_as"]


# --------------------------------------------------------------------------- #
# Empty values
# --------------------------------------------------------------------------- #


def test_empty_inputs_give_no_value_rather_than_raise():
    assert CP.percentile([], 0.9) is None
    assert CP.percentile([5.0], 0.9) == 5.0
    assert CP.seed_value([{"arrival_us": 0, "fate": "dropped"}], "ttft", 0.5) is None
    assert CP.seed_value([], "ttft", 0.5) is None
    assert CP.seed_value(_rows([200]), "ttft", 0.5, unit="s") == pytest.approx(0.2)


def test_a_seed_with_no_request_in_the_windows_has_no_share():
    empty = CP.requests_side([[]], [[]])
    assert empty["before"] is None and empty["after"] is None
    assert empty["difference"] is None and empty["worse"] is None
    assert empty["fates"] == {"before": [{}], "after": [{}]}


# --------------------------------------------------------------------------- #
# A target with no better side
# --------------------------------------------------------------------------- #


def test_met_needs_a_value_an_operator_and_a_number():
    assert CP._met(None, "<", 2) is None
    assert CP._met(1.0, None, 2) is None
    assert CP._met(1.0, "<", "two") is None
    assert CP._met(2.0, "==", 2) == "met"
    assert CP._met(2.5, "==", 2) == "missed"
    assert CP._met(2.0, "<=", 2) == "met" and CP._met(2.0, "<", 2) == "missed"
    assert CP._met(2.0, ">=", 2) == "met" and CP._met(2.0, ">", 2) == "missed"


def test_worse_needs_a_difference_and_a_better_side():
    rise = CP.side([1.0, 1.0], [2.0, 3.0])
    assert CP.worse(rise, "lower") == "yes"
    assert CP.worse(rise, None) is None
    assert CP.worse(rise, "sideways") is None
    fall = CP.side([2.0, 3.0], [1.0, 1.0])
    assert CP.worse(fall, "higher") == "yes"
    assert CP.worse(fall, None) is None
    assert CP.worse(fall, "sideways") is None
    assert CP.worse({"difference": None}, "lower") is None


def test_an_equals_target_is_compared_but_never_a_side_effect():
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "== 0.2 s",
                                    "metric": "vllm:time_to_first_token_seconds "
                                              "(role colocated) p50"}), "pool-a")
    assert spec["better"] is None
    got = CP.build([_rows([200, 200, 200])], [_rows([900, 900, 900])], specs=[spec],
                   t0=0.0, wins=WINS)
    g = got["goals"][0]
    assert g["known"] and g["worse"] is None
    assert (g["result_before"], g["result_after"]) == ("met", "missed")
    assert got["side_effects"] == []


def test_best_needs_a_target_that_says_lower_or_higher():
    g = {"id": "g1", "known": True, "unit": "s", "better": None, **CP.side([1.0], [0.5])}
    cand = {"id": "v1", "value": 8, "what": "x set to 8", "goals": [g],
            "requests": {"worse": None}, "side_effects": []}
    got = CP.best("g1", {"value": 16, "words": "x is 16"}, [cand])
    assert got["value"] is None and got["is_current"] is None
    assert got["why"] == "goal g1's target does not say whether lower or higher is better"


# --------------------------------------------------------------------------- #
# A goal no simulated request has a time for
# --------------------------------------------------------------------------- #


def test_a_goal_with_no_time_before_or_after_is_not_known():
    """Every request in the windows was dropped, so none has a TTFT: the
    goal is not known, and it gets no result or side effect."""
    (spec,) = CP.goal_specs(_goals({"id": "g", "target": "< 2 s",
                                    "metric": "vllm:time_to_first_token_seconds "
                                              "(role colocated) p90"}), "pool-a")
    dropped = [{"arrival_us": 10_000_000 + i, "fate": "dropped"} for i in range(3)]
    got = CP.build([dropped], [_rows([100, 110, 120])], specs=[spec], t0=0.0, wins=WINS)
    g = got["goals"][0]
    assert g["known"] is False and g["before"] is None and g["after"] is not None
    assert g["why"] == ("no simulated request in the problem's windows has this time, "
                        "before or after")
    assert "result_before" not in g and "worse" not in g
    assert not any(e.startswith("goal g ") for e in got["side_effects"])
    outside = CP.build([_rows([100], t=500.0)], [_rows([100], t=500.0)], specs=[spec],
                       t0=0.0, wins=WINS)
    assert outside["goals"][0]["known"] is False
    assert outside["measures"]["ttft_p50"]["before"] is None
