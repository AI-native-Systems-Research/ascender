"""The router check's takeover checks called one by one (ascender/routers.py
check_gap to _prefix): the not-known paths, the midnight gap, the vLLM
running-requests reading, the goal paths and the prefix cache share. Each
test builds a Group and Inputs by hand; no files are read."""
from __future__ import annotations

import math
from typing import Any, Optional

from ascender import routers
from ascender import windows as wr

S = dict(routers.DEFAULTS)
N = routers.STEPS
NK = routers.NOT_KNOWN
A, B = "epp-a/epp-a-1", "epp-b/epp-b-1"
B_AT = 1200


def group(total: Optional[list] = None, states: Optional[list] = None) -> routers.Group:
    g = routers.Group(name="pool-1", epps=["epp-a", "epp-b"])
    g.total = total if total is not None else [20.0] * N
    g.states = states if states is not None else [(routers.SERVING, (A,))] * N
    return g


def takeover(at: int = B_AT, last: Optional[int] = B_AT - 1, midnight: bool = False
             ) -> dict[str, Any]:
    return {"at_step": at, "from_last_step": last, "midnight": midnight, "from": A, "to": B}


def hist(n: float, slow: bool = False) -> dict[float, float]:
    """Cumulative buckets for n requests, all fast or all slow."""
    if slow:
        return {0.5: 0.0, 1.0: 0.0, 2.0: n, math.inf: n}
    return {0.5: n, 1.0: n, 2.0: n, math.inf: n}


# --------------------------------------------------------------------------- #
# _sum, _buckets, _near
# --------------------------------------------------------------------------- #


def test_sum_and_buckets_of_an_empty_range_are_not_known():
    assert routers._sum([1.0] * N, 10, 10) is None
    assert routers._buckets([hist(1)] * N, N, N + 5) == (None, None)


def test_buckets_with_no_requests_give_no_p95_and_zero_requests():
    assert routers._buckets([hist(0)] * 4, 0, 4) == (None, 0.0)


def test_near_finds_nothing_beyond_its_reach():
    vals = [None] * 10
    vals[5] = 3.0
    assert routers._near(vals, 1) is None
    assert routers._near(vals, 3) == 3.0


# --------------------------------------------------------------------------- #
# check_gap across midnight
# --------------------------------------------------------------------------- #


def test_midnight_gap_with_an_unknown_step_before_the_first_serving_step():
    g = group(states=[(NK, ())] + [(routers.SERVING, (B,))] * (N - 1))
    out = routers.check_gap(g, takeover(at=2, last=None, midnight=True), S, routers.Inputs(),
                            {"end": {"tail_quiet_steps": 0, "tail_rate": 20.0}})
    assert out["result"] == NK and "before the first serving step" in out["why"]


def test_midnight_gap_without_the_day_before_s_end_is_not_known():
    g = group(states=[(routers.NONE, ())] * 2 + [(routers.SERVING, (B,))] * (N - 2))
    for before in (None, {}, {"end": {"tail_quiet_steps": None}}):
        out = routers.check_gap(g, takeover(at=2, last=None, midnight=True), S,
                                routers.Inputs(), before)
        assert out["result"] == NK and "day before ended" in out["why"]


def _midnight(quiet: int, rate: Optional[float]) -> dict[str, Any]:
    g = group(states=[(routers.SERVING, (B,))] * N)
    return routers.check_gap(g, takeover(at=0, last=None, midnight=True), S, routers.Inputs(),
                             {"end": {"tail_quiet_steps": quiet, "tail_rate": rate}})


def test_midnight_gap_shorter_than_the_setting_is_ok():
    out = _midnight(0, 20.0)
    assert out["result"] == "ok" and out["steps"] == 1 and out["seconds"] == wr.STEP_S


def test_midnight_gap_as_long_as_the_setting_is_not_ok():
    g = group(states=[(routers.NONE, ())] + [(routers.SERVING, (B,))] * (N - 1))
    out = routers.check_gap(g, takeover(at=1, last=None, midnight=True), S, routers.Inputs(),
                            {"end": {"tail_quiet_steps": 0, "tail_rate": 20.0}})
    assert out["steps"] == routers.length_steps(S["gap"]) and out["result"] == "flag"


def test_midnight_gap_with_too_little_traffic_is_not_known():
    assert _midnight(3, None)["result"] == NK
    out = _midnight(3, 1.0)
    assert out["result"] == NK and out["why"] == "too little traffic to tell"


def test_midnight_gap_with_traffic_expected_flags():
    out = _midnight(3, 20.0)
    assert out["result"] == "flag" and out["expected"] == 80.0
    assert "across midnight" in out["why"] and "120 s" in out["why"]


def test_gap_with_an_unknown_step_between_the_routers_is_not_known():
    states = [(routers.SERVING, (A,))] * N
    states[B_AT - 2] = (NK, ())
    out = routers.check_gap(group(states=states), takeover(last=B_AT - 4), S,
                            routers.Inputs(), None)
    assert out["result"] == NK and "between the two routers" in out["why"]


# --------------------------------------------------------------------------- #
# _servers_during
# --------------------------------------------------------------------------- #


def test_servers_during_no_step_is_not_known():
    assert routers._servers_during(routers.Inputs(), [])["why"] == "no step to read"


def test_servers_during_reads_running_requests_alone():
    running = [0.0] * N
    running[11] = 3.0
    out = routers._servers_during(routers.Inputs(vllm_running=running), [10, 11])
    assert out["result"] == "fail-open" and out["running_max"] == 3.0 and out["finished"] == 0


def test_servers_during_with_zero_running_is_stopped():
    out = routers._servers_during(routers.Inputs(vllm_running=[0.0] * N), [10, 11])
    assert out["result"] == "stopped"


def test_servers_during_with_a_gap_in_running_is_not_known():
    running = [0.0] * N
    running[10] = None
    out = routers._servers_during(routers.Inputs(vllm_running=running, vllm_why="gap"), [10])
    assert out == {"result": NK, "why": "gap"}


# --------------------------------------------------------------------------- #
# check_errors
# --------------------------------------------------------------------------- #


def test_errors_with_a_gap_around_the_takeover_are_not_known():
    total = [20.0] * N
    total[B_AT] = None
    out = routers.check_errors(group(total), takeover(), S, routers.Inputs(errors=[0.0] * N),
                               None)
    assert out["result"] == NK and "gap in the data" in out["why"]


def test_errors_with_no_requests_around_the_takeover_are_not_known():
    out = routers.check_errors(group([0.0] * N), takeover(), S,
                               routers.Inputs(errors=[0.0] * N), None)
    assert out == {"result": NK, "why": "no requests around the takeover"}


def test_errors_with_no_requests_in_the_rest_of_the_day_are_not_known():
    total = [0.0] * N
    for k in range(B_AT - 10, B_AT + 20):
        total[k] = 20.0
    out = routers.check_errors(group(total), takeover(), S, routers.Inputs(errors=[1.0] * N),
                               None)
    assert out["result"] == NK and "rest of the day" in out["why"]
    assert out["rest_of_day_share"] is None


def test_errors_over_the_goal_flag():
    out = routers.check_errors(group(), takeover(), S, routers.Inputs(errors=[2.0] * N),
                               {"goal": "errors", "allowed": 0.05})
    assert out["result"] == "flag" and "over the goal's 5.00%" in out["why"]


def test_errors_under_the_goal_are_ok():
    out = routers.check_errors(group(), takeover(), S, routers.Inputs(errors=[1.0] * N),
                               {"goal": "errors", "allowed": 0.1})
    assert out["result"] == "ok" and out["share"] == 0.05 and out["allowed"] == 0.1


# --------------------------------------------------------------------------- #
# check_latency
# --------------------------------------------------------------------------- #


def test_latency_with_a_step_around_not_known():
    ttft: list = [hist(5)] * N
    ttft[B_AT] = None
    out = routers.check_latency(takeover(), S, routers.Inputs(ttft=ttft), None)
    assert out["result"] == NK and out["why"] == "a step around the takeover is not known"


def test_latency_with_too_few_requests_on_a_side():
    out = routers.check_latency(takeover(), S, routers.Inputs(ttft=[hist(1)] * N), None)
    assert out["result"] == NK and out["why"] == "fewer than 100 requests on a side"


def _goal_latency(slow_after: bool) -> dict[str, Any]:
    ttft = [hist(10, slow=slow_after and k >= B_AT) for k in range(N)]
    return routers.check_latency(takeover(), S, routers.Inputs(ttft=ttft),
                                 {"goal": "ttft", "threshold": 1.0})


def test_latency_over_the_goal_s_threshold_flags():
    out = _goal_latency(True)
    assert out["result"] == "flag" and out["target_s"] == 1.0 and "over the goal" in out["why"]


def test_latency_under_the_goal_s_threshold_is_ok():
    out = _goal_latency(False)
    assert out["result"] == "ok" and out["goal"] == "ttft"


# --------------------------------------------------------------------------- #
# check_ready
# --------------------------------------------------------------------------- #


def test_ready_with_no_value_for_the_new_router_is_not_known():
    out = routers.check_ready(takeover(), routers.Inputs(ready={A: [8.0] * N}), 8)
    assert out["result"] == NK and B in out["why"]


def test_ready_falls_back_to_expected_servers():
    inp = routers.Inputs(ready={B: [6.0] * N})
    low = routers.check_ready(takeover(last=None), inp, 8)
    assert low["result"] == "flag" and "6 of 8" in low["why"]
    assert routers.check_ready(takeover(last=None), inp, 6)["result"] == "ok"


def test_ready_with_neither_the_old_value_nor_expected_is_not_known():
    out = routers.check_ready(takeover(), routers.Inputs(ready={B: [8.0] * N}), None)
    assert out["result"] == NK and "expected_servers" in out["why"]


# --------------------------------------------------------------------------- #
# check_recovery and _prefix
# --------------------------------------------------------------------------- #


def test_recovery_with_a_gap_before_the_takeover_is_not_known():
    total = [20.0] * N
    total[B_AT - 3] = None
    out = routers.check_recovery(group(total), takeover(), S, routers.Inputs())
    assert out["result"] == NK and "before the takeover is not known" in out["why"]


def test_recovery_with_too_little_traffic_before_is_not_known():
    out = routers.check_recovery(group([0.0] * N), takeover(), S, routers.Inputs())
    assert out == {"result": NK, "why": "too little traffic before the takeover to tell"}


def test_recovery_when_the_data_ends_before_it_was_back_is_not_known():
    total = [20.0] * B_AT + [0.0] * 40 + [None] * (N - B_AT - 40)
    states = [(routers.SERVING, (A,))] * (B_AT + 40) + [(NK, ())] * (N - B_AT - 40)
    out = routers.check_recovery(group(total, states), takeover(), S, routers.Inputs())
    assert out["result"] == NK and "capture that ends early" in out["why"]


def test_recovery_flags_ttft_not_back_by_the_end_of_the_day():
    ttft = [hist(50, slow=k >= B_AT) for k in range(N)]
    out = routers.check_recovery(group(), takeover(), S, routers.Inputs(ttft=ttft))
    assert out["result"] == "flag" and "end of the day" in out["why"]


def _prefix_inputs(after_share: float, *, gap: bool = False) -> routers.Inputs:
    cached = [50.0 if k < B_AT else after_share * 100 for k in range(N)]
    prompt = [100.0] * N
    if gap:
        prompt[B_AT] = None
    return routers.Inputs(prefix=(cached, prompt))


def test_recovery_flags_a_prefix_cache_share_that_dropped():
    out = routers.check_recovery(group(), takeover(), S, _prefix_inputs(0.2))
    assert out["result"] == "flag" and "prefix cache hit share was 20%" in out["why"]
    assert out["prefix"]["share_before"] == 0.5 and out["prefix"]["share_after"] == 0.2


def test_recovery_with_the_same_prefix_share_is_ok():
    out = routers.check_recovery(group(), takeover(), S, _prefix_inputs(0.5))
    assert out["result"] == "ok" and out["prefix"]["result"] == "ok"


def test_prefix_with_a_gap_or_no_prompt_tokens_is_not_known():
    w = routers.length_steps(S["latency_window"])
    gap = routers._prefix(_prefix_inputs(0.5, gap=True), B_AT, B_AT, w, S)
    assert gap["result"] == NK
    none = routers._prefix(routers.Inputs(prefix=([0.0] * N, [0.0] * N)), B_AT, B_AT, w, S)
    assert none["result"] == NK
    assert routers._prefix(routers.Inputs(), B_AT, B_AT, w, S) is None
