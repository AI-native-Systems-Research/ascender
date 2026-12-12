"""Two EPPs that see the same requests (ascender/epp_twins.py): the pool's
numbers come from the one with the user's side. Pool pine: the traffic check
names pine-epp-v1 in use; here it sees only the prefill side."""
from __future__ import annotations

import pytest

import phase3_fakes as fk
from ascender import goals, shape
from test_slo import DAY, DROP, GOALS, INF, NS, _dense, _hist, _objective, _write

PREFILL = {"app_kubernetes_io_name": "pine-epp-v1", "namespace": NS}
DECODE = {"app_kubernetes_io_name": "pine-epp-dec", "namespace": NS}


@pytest.fixture
def ws(tmp_path):
    w = fk.write_workspace(tmp_path / "ws", objective=False)
    _objective(w, [GOALS[0], GOALS[2]])
    return w


def write_day(ws, day=DAY, *, decode_rate=3000.0, others=(), prefill_answers=1.0,
              no_sum=()):
    """Both EPPs carry tier 40's 3000 requests an hour (the decode one
    `decode_rate`). The prefill one: non-streaming, 1-token answers."""
    snap = fk.write_day(ws, day, drop=DROP)
    epps = [(PREFILL, 3000.0), (DECODE, decode_rate)] + [(o, decode_rate) for o in others]
    _write(snap, "llm_d_epp_request_total",
           [(dict(e, priority="40"), _dense(day, n)) for e, n in epps])
    _write(snap, "llm_d_epp_request_error_total",
           [(dict(e, priority="40"), _dense(day, 3.0)) for e, _ in epps])
    rows = _hist(day, dict(PREFILL, priority="40", streaming="false"),
                 lambda h: {4.0: 0.0, 5.0: 0.0, 8.0: 0.0, INF: 3000.0})
    for e, n in epps[1:]:
        rows += _hist(day, dict(e, priority="40", streaming="true"),
                      lambda h, n=n: {4.0: 0.9 * n, 5.0: 0.97 * n, 8.0: n, INF: n})
    _write(snap, "llm_d_epp_request_ttft_seconds_bucket", rows)
    _write(snap, "llm_d_epp_request_output_tokens_sum",
           [(e, v) for e, v in [(PREFILL, _dense(day, 3000.0 * prefill_answers))]
            + [(e, _dense(day, n * 300.0)) for e, n in epps[1:]] if e not in no_sum])
    _write(snap, "llm_d_epp_request_output_tokens_count",
           [(e, _dense(day, n)) for e, n in epps])
    hist = _hist(day, dict(PREFILL, priority="40"),
                 lambda h: {1.0: 3000.0, 256.0: 3000.0, 1024.0: 3000.0, INF: 3000.0})
    for e, n in epps[1:]:
        hist += _hist(day, dict(e, priority="40"),
                      lambda h, n=n: {1.0: 0.0, 256.0: 0.5 * n, 1024.0: n, INF: n})
    _write(snap, "llm_d_epp_request_output_tokens_bucket", hist)
    return snap


def _rows(doc):
    return {g["id"]: g for g in doc["pools"]["pine"]["goals"]}


def test_the_user_side_twin_is_used_for_every_epp_number(ws):
    write_day(ws)
    doc = goals.check_day(ws, DAY)
    (swap,) = doc["pools"]["pine"]["epp_swaps"]
    assert (swap["in_use"], swap["used"]) == ("pine-epp-v1", "pine-epp-dec")
    assert "answers average 1.00 tokens" in swap["why"]
    ttft = _rows(doc)["user-ttft-p95"]
    # the prefill side has no streaming TTFT; the twin's is read
    assert ttft["result"] == "met" and ttft["facts"]["epps"] == ["pine-epp-dec"]
    assert ttft["slo"]["tiers"]["40"]["windows_met"] == 24
    # the errors are the same requests either way
    err = _rows(doc)["errors"]
    assert err["facts"]["epps"] == ["pine-epp-dec"] and err["result"] == "met"


def test_answer_sizes_come_from_the_user_side(ws):
    write_day(ws)
    v = shape.check_day(ws, DAY)["pools"]["pine"]
    assert v["values"]["answer_tokens_p50"]["parts"]["40"] == pytest.approx(256.0)
    assert v["epp_swaps"][0]["used"] == "pine-epp-dec"


def test_no_twin_keeps_the_epp_in_use_and_says_why(ws):
    write_day(ws, decode_rate=2000.0)          # a third fewer: not the same requests
    (swap,) = goals.check_day(ws, DAY)["pools"]["pine"]["epp_swaps"]
    assert swap["used"] == "pine-epp-v1" and "no other EPP" in swap["why"]


def test_two_twins_cannot_be_told_apart(ws):
    write_day(ws, others=[{"app_kubernetes_io_name": "pine-epp-dec2", "namespace": NS}])
    (swap,) = goals.check_day(ws, DAY)["pools"]["pine"]["epp_swaps"]
    assert swap["used"] == "pine-epp-v1" and "cannot be told" in swap["why"]


def test_an_epp_with_real_answers_is_never_swapped(ws):
    write_day(ws, prefill_answers=300.0)
    doc = goals.check_day(ws, DAY)
    assert "epp_swaps" not in doc["pools"]["pine"]
    assert _rows(doc)["errors"]["facts"]["epps"] == ["pine-epp-v1"]


# --------------------------------------------------------------------------- #
# side: prefill (tier check plan, step 4)
# --------------------------------------------------------------------------- #

PREFILL_GOAL = {"id": "prefill-p95", "what": "Prefill time p95 under 5 s.",
                "metric": "llm_d_epp_request_duration_seconds p95", "side": "prefill",
                "target": "< 5 s", "tiers": {"40": "< 5 s"}, "priority": 5}


def _durations(ws, day=DAY):
    """Request time: the prefill side's (its prefill time) is slow, the
    user side's (decode) is fast."""
    snap = ws / "snapshots" / day
    rows = _hist(day, dict(PREFILL, priority="40"),
                 lambda h: {4.0: 2700.0, 5.0: 2760.0, 8.0: 3000.0, INF: 3000.0})
    rows += _hist(day, dict(DECODE, priority="40"),
                  lambda h: {4.0: 3000.0, 5.0: 3000.0, 8.0: 3000.0, INF: 3000.0})
    _write(snap, "llm_d_epp_request_duration_seconds_bucket", rows)


def test_a_prefill_side_goal_reads_the_prefill_epp_not_its_twin(ws):
    _objective(ws, [GOALS[0], GOALS[2], PREFILL_GOAL])
    write_day(ws)
    _durations(ws)
    row = _rows(goals.check_day(ws, DAY))["prefill-p95"]
    assert row["facts"]["epps"] == ["pine-epp-v1"] and row["facts"]["side"] == "prefill"
    assert row["result"] == "missed"                 # 8% over 5 s on the prefill side
    t = row["slo"]["tiers"]["40"]
    assert t["basis"]["side"] == "prefill" and t["windows_missed"] == 24
    # the same goal on the user side would have read the fast twin
    user = dict(PREFILL_GOAL, id="user-request-p95")
    user.pop("side")
    _objective(ws, [GOALS[0], user])
    assert _rows(goals.check_day(ws, DAY))["user-request-p95"]["result"] == "met"


def test_a_prefill_side_goal_with_no_split_is_not_known(ws):
    _objective(ws, [GOALS[0], PREFILL_GOAL])
    write_day(ws, prefill_answers=300.0)       # real answers: not a prefill side
    _durations(ws)
    row = _rows(goals.check_day(ws, DAY))["prefill-p95"]
    assert row["result"] == "not known"
    assert row["why"] == "no prefill-side EPP that day (no prefill/decode split)"
    assert row["slo"]["result"] == "not known" and "no prefill-side EPP" in row["slo"]["why"]


def test_the_side_is_part_of_the_basis_only_when_set():
    from ascender import slo
    m, _ = goals.parse_measure(PREFILL_GOAL)
    assert slo._basis(m, 5.0)["side"] == "prefill"
    m2, _ = goals.parse_measure(dict(PREFILL_GOAL, side=None))
    assert "side" not in slo._basis(m2, 5.0)


def test_objective_check_accepts_side_prefill_and_refuses_the_rest(ws):
    import yaml
    from ascender import objective
    from detectors.core import scope
    cluster = scope.load_cluster(ws / "cluster.yaml")
    _objective(ws, [GOALS[0], PREFILL_GOAL])
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    assert not [e for e in objective.validate(doc, cluster) if "side" in e]
    doc["pools"]["pine"]["goals"][1]["side"] = "decode"
    doc["pools"]["pine"]["goals"][0]["side"] = "prefill"
    text = "\n".join(objective.validate(doc, cluster))
    assert "goals[1]: side 'decode': only 'prefill' is known" in text
    assert "goals[0]: side: only a goal on an EPP histogram can set it" in text


# --------------------------------------------------------------------------- #
# Two decode routers that serve together (backlog item 3)
# --------------------------------------------------------------------------- #

DECODE2 = {"app_kubernetes_io_name": "pine-epp-dec2", "namespace": NS}


def test_two_decode_routers_whose_sum_matches_are_used_together(ws):
    write_day(ws, decode_rate=1500.0, others=[DECODE2])
    doc = goals.check_day(ws, DAY)
    (swap,) = doc["pools"]["pine"]["epp_swaps"]
    assert swap["used"] == "pine-epp-dec + pine-epp-dec2"
    assert "together saw the same requests" in swap["why"]
    err = _rows(doc)["errors"]
    assert err["facts"]["epps"] == ["pine-epp-dec", "pine-epp-dec2"]
    assert err["result"] == "met"


def test_two_routers_answer_sizes_add_both(ws):
    write_day(ws, decode_rate=1500.0, others=[DECODE2])
    v = shape.check_day(ws, DAY)["pools"]["pine"]
    assert v["values"]["answer_tokens_p50"]["parts"]["40"] == pytest.approx(256.0)
    assert v["epp_swaps"][0]["used"] == "pine-epp-dec + pine-epp-dec2"


def test_two_routers_whose_sum_does_not_match_keep_the_epp_in_use(ws):
    write_day(ws, decode_rate=1000.0, others=[DECODE2])
    (swap,) = goals.check_day(ws, DAY)["pools"]["pine"]["epp_swaps"]
    assert swap["used"] == "pine-epp-v1" and "no other EPP" in swap["why"]


def test_goals_and_shape_on_a_two_router_day_add_both_routers(ws):
    """Two user-side routers measured (active-active): no swap, and the
    pool's numbers add both routers' requests."""
    import json as _json
    snap = write_day(ws, decode_rate=1500.0, others=[DECODE2])
    p = snap / "verdict" / "summary.json"
    s = _json.loads(p.read_text())
    s["pools"]["pine"]["epps_in_use"] = ["pine-epp-dec", "pine-epp-dec2"]
    p.write_text(_json.dumps(s))
    doc = goals.check_day(ws, DAY)
    assert "epp_swaps" not in doc["pools"]["pine"]
    err = _rows(doc)["errors"]
    assert err["facts"]["epps"] == ["pine-epp-dec", "pine-epp-dec2"]
    s["pools"]["pine"]["epps_in_use"] = ["pine-epp-dec"]
    p.write_text(_json.dumps(s))
    alone = _rows(goals.check_day(ws, DAY))["errors"]
    assert err["facts"]["denominator"] == pytest.approx(2 * alone["facts"]["denominator"],
                                                         rel=0.01)
    assert err["facts"]["numerator"] == 2 * alone["facts"]["numerator"]
    s["pools"]["pine"]["epps_in_use"] = ["pine-epp-dec", "pine-epp-dec2"]
    p.write_text(_json.dumps(s))
    v = shape.check_day(ws, DAY)["pools"]["pine"]
    assert v["values"]["answer_tokens_p50"]["parts"]["40"] == pytest.approx(256.0)


def test_an_epp_whose_answer_tokens_were_not_saved_is_not_taken_for_the_prefill_side(ws):
    """Its request count is read but its _sum series is not: the answer size
    is not known, so it is not 0 tokens, and the EPP in use is kept."""
    write_day(ws, prefill_answers=300.0)       # the EPP in use is a user side
    assert goals.check_day(ws, DAY)["pools"]["pine"].get("epp_swaps") in (None, [])
    write_day(ws, prefill_answers=300.0, no_sum=(PREFILL,))
    swaps = goals.check_day(ws, DAY)["pools"]["pine"].get("epp_swaps") or []
    assert not [s for s in swaps if s.get("used") == "pine-epp-dec"], swaps


def test_a_twin_whose_answer_tokens_were_not_saved_is_not_swapped_in(ws):
    """The EPP in use is a real prefill side, but its twin's _sum series was
    not saved: which side the twin shows is not known, so no swap is made
    and the why says the answer size was not read."""
    write_day(ws, no_sum=(DECODE,))
    (swap,) = goals.check_day(ws, DAY)["pools"]["pine"]["epp_swaps"]
    assert swap["used"] == "pine-epp-v1"
    assert "pine-epp-dec saw the same requests but its answer size was not read" in swap["why"]
    assert "shows the user's side, so its numbers are used" not in swap["why"]


def test_a_router_whose_answer_tokens_were_not_saved_is_not_grouped(ws):
    write_day(ws, decode_rate=1500.0, others=[DECODE2], no_sum=(DECODE2,))
    (swap,) = goals.check_day(ws, DAY)["pools"]["pine"]["epp_swaps"]
    assert swap["used"] == "pine-epp-v1"
