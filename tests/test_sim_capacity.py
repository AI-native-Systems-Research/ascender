"""Capacity questions on the pool twin (issue #209, phase 7).

sim_check's answers for load xk and one server fewer or more,
ascender/sim/capacity.py (the traffic times k, the busiest window, the
settle detector, the limit, the leads), change.apply for both, the cost,
the `blis` adapter's load and server-step runs, the simulator exit,
move-on's work text and the finding's question.

Everything is made up and lives under tmp_path: the workspace, finding,
twin and traffic of tests/test_sim_run.py (pool `pool-a`, two colocated
servers, made-up rates of 0.1 to 0.4 requests per second), BLIS's made-up
field list and a fake `blis` (tests/blis_fakes.py): its TTFT grows with the
rate, and with $FAKE_BLIS_OVERLOAD=R its settle detector says OVERLOADED
when a window's rate is above R. No workspace is read and no real binary
runs. Every process a test starts is stopped through its own handle.
"""
from __future__ import annotations

import json
import math

import pytest
import yaml

from ascender.cases import exits, stages, store
from ascender.investigation import sim_check as SC
from ascender.sim import (candidates as CA, capacity as CAP, change as CH, cost as CO,
                          run as RUN, traffic as TR, twin as T)
from ascender.investigation.runtime.adapters import blis as blis_adapter
from blis_fakes import facts_doc
from test_sim_check_run import CASE, DAY
from test_sim_run import World, _adapter, _ctx, _files, _prepare, _request

#: The fake's TTFT p90 is 108 + the seed ms at today's load, and grows with
#: the rate: 112.6 ms at k = 1.2, 115 at 1.5, 119 at 2 (median seed 3). So
#: this goal is met today and at 1.2, and missed from 1.5 on.
GOALS = {"pools": {"pool-a": {"goals": [
    {"id": "ttft-p90", "what": "TTFT p90", "target": "< 0.114 s",
     "metric": "vllm:time_to_first_token_seconds (role colocated) p90"},
]}}}


def _facts():
    return facts_doc()


# --------------------------------------------------------------------------- #
# sim_check
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name,want", [
    ("load", {"kind": "load"}), ("load xk", {"kind": "load"}), ("Load ×k", {"kind": "load"}),
    ("traffic load", {"kind": "load"}),
    ("one server fewer", {"kind": "server-step", "step": -1, "role": None}),
    ("one decode server more", {"kind": "server-step", "step": 1, "role": "decode"}),
    ("one fewer prefill server", {"kind": "server-step", "step": -1, "role": "prefill"}),
    ("one-replica-less", {"kind": "server-step", "step": -1, "role": None}),
    ("loads", None), ("decode servers", None), ("max_num_seqs", None),
])
def test_capacity_questions_are_named_in_plain_words(name, want):
    assert SC.capacity(name) == want


def test_one_key_matches_each_way_of_writing_a_setting():
    assert SC.setting_key("load xk") == SC.setting_key("load") == "load"
    assert SC.setting_key("one decode server fewer") == "server-1:decode"
    assert SC.setting_key("one server fewer", "decode") == "server-1:decode"
    assert SC.setting_key("one server fewer") == "server-1:all"
    assert SC.setting_key("one server more") != SC.setting_key("one server fewer")
    assert SC.setting_key("--max-num-seqs=64") == SC.setting_key("max_num_seqs")
    assert SC.setting_key("one server fewer", "colocated") == "server-1:all"


@pytest.mark.parametrize("row,change,ok", [
    # runtime-protocol.md: `role` or the name says the side.
    ({"setting": "one server fewer"}, {"setting": "one server fewer", "role": "decode"}, True),
    ({"setting": "one server fewer"}, {"setting": "one decode server fewer"}, True),
    ({"setting": "one server fewer"}, {"setting": "one server fewer", "role": "colocated"},
     True),
    ({"setting": "one decode server fewer"}, {"setting": "one server fewer",
                                              "role": "decode"}, True),
    ({"setting": "one server fewer", "role": "decode"}, {"setting": "one decode server fewer"},
     True),
    ({"setting": "one prefill server fewer"}, {"setting": "one server fewer",
                                               "role": "decode"}, False),
    ({"setting": "one prefill server fewer"}, {"setting": "one server fewer"}, False),
    ({"setting": "one server fewer"}, {"setting": "one server more", "role": "decode"}, False),
])
def test_the_runs_server_step_is_bound_to_the_plans_row(row, change, ok):
    case = {"case_id": CASE, "plan": {"fields": {"rung": 2, "sim_check": [
        dict(row, answer="yes")]}}}
    probs = blis_adapter.BlisAdapter.plan_problems(case, change)
    assert (probs == []) is ok, probs


def test_load_is_yes_before_the_twin_is_built(tmp_path, monkeypatch):
    """The normal flow builds the twin and its traffic only at the launch
    step, after the exit and the plan ask sim_check: load xk's yes does not
    wait for them (the run's own checks do)."""
    w = World(tmp_path, monkeypatch)
    no_twin = SC.check("load xk", _facts())
    assert (no_twin["answer"], no_twin["kind"]) == (SC.YES, "load")
    assert no_twin["loads"] == [1.2, 1.5, 2] and "settle detector" in no_twin["why"]
    assert "ascender sim traffic" in no_twin["why"]
    got = SC.check("load", _facts(), twin=w.twin)
    assert got["answer"] == SC.YES and "traffic are there" in got["why"]
    assert SC.check("load", _facts(), value="1.5")["loads"] == [1.5]
    bad = SC.check("load", _facts(), value="lots", twin=w.twin)
    assert bad["answer"] == SC.NOT_ESTABLISHED and "a number above 0" in bad["why"]


def test_one_server_fewer_or_more_is_yes_with_its_flag():
    got = SC.check("one decode server fewer", _facts())
    assert (got["answer"], got["kind"], got["step"], got["role"], got["flag"]) == (
        SC.YES, "server-step", -1, "decode", "--decode-instances")
    assert "the day's busiest" in got["why"]
    plain = SC.check("one server more", _facts())
    assert plain["flag"] == "--num-instances" and plain["step"] == 1
    assert "prefill or decode flag" in plain["why"]


def test_the_cli_answers_a_capacity_question(capsys, monkeypatch, tmp_path):
    from blis_fakes import write_facts
    monkeypatch.setenv(SC.FACTS_ENV, str(write_facts(tmp_path / "facts.json")))
    assert SC.main(["one server fewer"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "yes"


def test_load_with_no_k_gets_the_default_loads_as_candidates():
    got = CA.from_answer({"answer": "yes", "kind": "load", "loads": [1.2, 1.5, 2]})
    assert got["values"] == [1.2, 1.5, 2] and got["type"] == "load"
    assert CA.from_answer({"answer": "yes", "kind": "load", "value": "1.5"}) is None
    assert CA.from_answer({"answer": "yes", "kind": "server-step"}) is None


# --------------------------------------------------------------------------- #
# The traffic times k; the busiest window
# --------------------------------------------------------------------------- #

def test_load_xk_keeps_whole_requests_and_the_sizes(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    text = (w.twin / TR.TRAFFIC).read_text()
    old = yaml.safe_load(text)
    new_text, got = CAP.scale(text, 1.5)
    new = yaml.safe_load(new_text)
    assert TR.problems(new) == []
    assert new_text.startswith("# Load x1.5")
    ow, nw = (d["clients"][0]["lifecycle"]["windows"] for d in (old, new))
    assert len(ow) == len(nw) == got["windows"]
    for a, b in zip(ow, nw):
        n = math.ceil(a["trace_rate"] * 300 - 1e-9)
        # BLIS makes ceil(trace_rate x 300) requests: exactly n x 1.5, rounded.
        assert math.ceil(b["trace_rate"] * 300 - 1e-9) == int(math.floor(n * 1.5 + 0.5))
        assert (a["start_us"], a["end_us"]) == (b["start_us"], b["end_us"])
    for k in ("input_distribution", "output_distribution"):
        assert new["clients"][0][k] == old["clients"][0][k]
    rec = json.loads((w.twin / TR.RECORD).read_text())
    assert got["before"] == rec["requests"]
    assert got["after"] == sum(int(math.floor(r["requests"] * 1.5 + 0.5))
                               for r in rec["windows"])
    for bad in (0, -1, float("inf"), True):
        with pytest.raises(CAP.CapacityError, match="above 0"):
            CAP.scale(text, bad)


def test_the_busiest_window_keeps_its_warm_up_hour(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    rec = json.loads((w.twin / TR.RECORD).read_text())
    b = CAP.busiest(rec)
    # Problem windows from 10:00 cycle 30, 60, 90, 120 requests: the first
    # with 120 is 10:15. Its warm-up hour starts at 09:15.
    assert (b["start"], b["end"], b["requests"], b["from"]) == ("10:15", "10:20", 120, "09:15")
    assert b["warm_up_windows"] == 12 and b["kept_requests"] == 3 * 300 + 120
    text, n = CAP.trim((w.twin / TR.TRAFFIC).read_text(), b["from_us"], b["end_us"])
    wins = yaml.safe_load(text)["clients"][0]["lifecycle"]["windows"]
    assert len(wins) == 13 and n == b["kept_requests"]
    assert wins[-1]["end_us"] == b["end_us"] and wins[0]["start_us"] == b["from_us"]
    with pytest.raises(CAP.CapacityError, match="no problem window"):
        CAP.busiest(dict(rec, windows=[dict(r, warm_up=True) for r in rec["windows"]]))


# --------------------------------------------------------------------------- #
# The settle detector and the limit
# --------------------------------------------------------------------------- #

def test_the_settle_verdict_is_read_from_the_result():
    doc = {"reports": {"saturation": {"final": {"settle": "OVERLOADED"},
                                      "detail": {"state": "OVERLOADED", "reason": "grows",
                                                 "growth_requests": 4.0}}}}
    assert CAP.verdict_of(doc) == {"state": "OVERLOADED", "reason": "grows",
                                   "growth_requests": 4.0}
    assert CAP.verdict_of({}) is None


def test_most_seeds_overloaded_is_an_overload_some_is_said_apart():
    over, ok = {"state": "OVERLOADED", "reason": "grows"}, {"state": "SETTLED"}
    assert CAP.settle([over, over, ok])["overloaded"] == "yes"
    assert CAP.settle([over, ok, ok])["overloaded"] == "some"
    assert CAP.settle([ok, ok])["overloaded"] == "no"
    assert CAP.settle([ok, None])["overloaded"] == "not known"
    assert CAP.settle([over, over, ok])["reasons"] == ["grows"]
    # INCOMPLETE is never "no": BLIS says it for a heavy latency tail before it
    # tests whether the backlog grows.
    tail = {"state": "INCOMPLETE", "reason": "tail index near or below 2"}
    got = CAP.settle([tail] * 5)
    assert got["overloaded"] == "not known" and got["incomplete"] == [tail["reason"]]
    assert CAP.settle([ok, ok, tail])["overloaded"] == "not known"


def _point(k, before, after, over="no", target_met=True, known=True, worse=None):
    g = {"id": "g1", "known": True, "result_before": "met" if target_met else "missed",
         "result_after": after}
    if not known:
        g = {"id": "g1", "known": False, "why": "no simulated request in the problem's "
                                               "windows has this time, before or after"}
    return {"value": k, "goals": [g], "settle": {"overloaded": over},
            "requests": {"worse": worse, "before": {"value": 0.0}, "after": {"value": 0.25}}}


def test_the_limit_is_the_first_k_where_a_goal_met_today_is_missed():
    got = CAP.limit({"overloaded": "no"}, [_point(2, "met", "missed"),
                                           _point(1.2, "met", "met"),
                                           _point(1.5, "met", "missed")])
    assert got["k"] == 1.5 and got["goals"] == {"g1": 1.5}
    assert got["words"].startswith("the limit is at load x1.5: goal g1 is missed")


def test_the_limit_is_also_where_the_twin_overloads():
    got = CAP.limit({"overloaded": "no"}, [_point(1.2, "met", "met", over="some"),
                                           _point(1.5, "met", "met", over="yes")])
    assert got["k"] == 1.5 and got["first"]["overloaded"] is True
    assert "the twin overloads" in got["words"]


def test_a_goal_missed_today_marks_no_limit_and_is_said_apart():
    got = CAP.limit({"overloaded": "yes"}, [_point(1.2, "missed", "missed", target_met=False),
                                            _point(2, "missed", "missed", target_met=False)])
    assert got["k"] is None and got["missed_today"] == ["g1"]
    assert got["words"].startswith("no limit up to load x2")
    assert "does not overload" not in got["words"]
    assert "already missed at today's load: goal g1" in got["words"]
    assert "overloaded at today's load already, so overload marks no limit" in got["words"]


def test_overload_today_marks_no_limit():
    """Overloaded at today's load already: k = 1.2 overloading too is not the
    limit; a goal met today and missed later still is."""
    pts = [_point(1.2, "met", "met", over="yes"), _point(1.5, "met", "missed", over="yes")]
    got = CAP.limit({"overloaded": "yes"}, pts)
    assert got["k"] == 1.5 and got["first"]["overloaded"] is False
    assert got["words"].startswith("the limit is at load x1.5: goal g1 is missed;")
    none = CAP.limit({"overloaded": "yes"}, [_point(1.2, "met", "met", over="yes")])
    assert none["k"] is None


@pytest.mark.parametrize("point,words", [
    # Every seed INCOMPLETE, the goal with no value: the scenario of a twin
    # that falls far behind.
    (dict(over="not known", known=False), "goal g1 has no value at this load"),
    (dict(over="not known"), "settle detector can't tell"),
    (dict(over="some"), "OVERLOADED in"),
    (dict(worse="yes"), "more requests did not finish (25% of"),
])
def test_a_load_the_twin_cant_tell_is_never_called_fine(point, words):
    st = {"overloaded": point.pop("over", "no"), "states": {"INCOMPLETE": 5}}
    if st["overloaded"] == "some":
        st["states"] = {"OVERLOADED": 2, "SETTLED": 3}
    p = _point(2, "met", "met", **point)
    p["settle"] = st
    got = CAP.limit({"overloaded": "no"}, [_point(1.2, "met", "met"), p])
    assert got["k"] is None and got["sure"] is False and got["unsure"][0]["k"] == 2
    assert got["words"].startswith("no limit is shown up to load x2")
    assert words in got["words"] and "does not overload" not in got["words"]
    assert "does not show that the pool keeps up" in got["words"]
    # Below a limit, it makes the limit "that k or lower".
    later = _point(3, "met", "missed")
    got = CAP.limit({"overloaded": "no"}, [p, later])
    assert got["k"] == 3 and got["sure"] is False
    assert got["words"].startswith("the limit is at load x3 or lower: goal g1 is missed; "
                                   "below it the twin can't tell: at x2:")


def test_a_load_left_out_below_the_limit_makes_it_unsure():
    """A k that did not run (its engine refused part of the twin) is a k
    the twin can't tell at: the next limit is "that k or lower"."""
    skipped = [{"value": 1.5, "why": "an engine refused part of the twin in its run: x"}]
    pts = [_point(1.2, "met", "met"), _point(2, "met", "missed")]
    got = CAP.limit({"overloaded": "no"}, pts, left_out=skipped)
    assert got["k"] == 2 and got["sure"] is False
    assert got["unsure"] == [{"k": 1.5, "why": ["left out: " + skipped[0]["why"]]}]
    assert got["words"].startswith("the limit is at load x2 or lower: goal g1 is missed; "
                                   "below it the twin can't tell: at x1.5: left out: ")
    # Above the limit, or with no limit, it is said too only where it matters.
    above = CAP.limit({"overloaded": "no"}, pts, left_out=[{"value": 3, "why": "x"}])
    assert above["k"] == 2 and above["sure"] is True
    none = CAP.limit({"overloaded": "no"}, pts[:1], left_out=skipped)
    assert none["k"] is None and none["sure"] is False
    assert none["words"].startswith("no limit is shown up to load x1.2 (tried k = 1.2), "
                                    "but the twin can't tell: at x1.5: left out: ")


def test_a_settle_verdict_not_sure_today_is_said():
    got = CAP.limit({"overloaded": "not known", "states": {"INCOMPLETE": 5},
                     "incomplete": ["made-up reason"]}, [_point(1.2, "met", "met")])
    assert got["sure"] is False and got["unsure"][0]["k"] == 1
    assert "at today's load: BLIS's settle detector can't tell" in got["words"]
    assert "INCOMPLETE: made-up reason" in got["words"]
    sure = CAP.limit({"overloaded": "no"}, [_point(1.2, "met", "met")])
    assert sure["sure"] is True
    assert sure["words"] == ("no limit up to load x1.2 (tried k = 1.2): every goal met today "
                             "is still met, and the twin does not overload")


# --------------------------------------------------------------------------- #
# change.apply
# --------------------------------------------------------------------------- #

def test_load_changes_only_the_traffic(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    files = dict(_files(w.twin), **{TR.TRAFFIC: (w.twin / TR.TRAFFIC).read_text()})
    out, what = CH.apply(files, {"setting": "load xk", "value": "2"}, facts=_facts(), record={})
    assert what["kind"] == "load" and what["value"] == 2.0
    assert what["what"].startswith("load x2: every window's requests times 2")
    assert {n for n in files if out[n] != files[n]} == {TR.TRAFFIC}
    for bad, words in (("0", "a number above 0"), ("1", "the before run itself"),
                       (None, "gives no value")):
        with pytest.raises(CH.ChangeError, match=words):
            CH.apply(files, {"setting": "load", "value": bad}, facts=_facts(), record={})


def _w8(w):
    """The twin's record with GPUs per node, so the nodes can be counted."""
    rec = json.loads((w.twin / T.RECORD).read_text())
    return dict(rec, gpus_per_node={"value": 8})


def test_one_server_fewer_or_more_steps_the_instance_flag(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    files = _files(w.twin)
    out, what = CH.apply(files, {"setting": "one server fewer"}, facts=_facts(), record=_w8(w))
    assert json.loads(out[T.FLAGS])["--num-instances"] == 1
    assert what["what"] == "one server fewer: --num-instances 2 to 1"
    out, what = CH.apply(files, {"setting": "one server more"}, facts=_facts(), record=_w8(w))
    assert json.loads(out[T.FLAGS])["--num-instances"] == 3 and what["from"] == 2
    one = dict(files, **{T.FLAGS: json.dumps({"--num-instances": 1})})
    with pytest.raises(CH.ChangeError, match="one fewer leaves none"):
        CH.apply(one, {"setting": "one server fewer"}, facts=_facts(), record=_w8(w))
    with pytest.raises(CH.ChangeError, match="takes no value"):
        CH.apply(files, {"setting": "one server fewer", "value": 3}, facts=_facts(),
                 record=_w8(w))
    with pytest.raises(CH.ChangeError, match="no prefill/decode split"):
        CH.apply(files, {"setting": "one decode server fewer"}, facts=_facts(), record=_w8(w))


def test_a_server_step_may_move_more_than_one_server(tmp_path, monkeypatch):
    """Two fewer is what a pool that keeps one spare tests (#492)."""
    from ascender.sim import fields as FD
    assert FD.capacity("two decode servers fewer") == {"kind": "server-step", "step": -2,
                                                       "role": "decode"}
    assert FD.capacity("2 servers more") == {"kind": "server-step", "step": 2, "role": None}
    assert FD.capacity("one server fewer") == {"kind": "server-step", "step": -1, "role": None}
    assert FD.capacity("zero servers fewer") is None
    assert FD.step_words(-2, "decode") == "two decode servers fewer"
    assert FD.step_words(-1, None) == "one server fewer"
    assert FD.step_words(12, None) == "12 servers more"
    w = World(tmp_path, monkeypatch)
    files = _files(w.twin)
    three = dict(files, **{T.FLAGS: json.dumps({"--num-instances": 3})})
    out, what = CH.apply(three, {"setting": "two servers fewer"}, facts=_facts(), record=_w8(w))
    assert json.loads(out[T.FLAGS])["--num-instances"] == 1
    assert what["what"] == "two servers fewer: --num-instances 3 to 1"
    with pytest.raises(CH.ChangeError, match="two fewer leave none"):
        CH.apply(files, {"setting": "two servers fewer"}, facts=_facts(), record=_w8(w))


PD_SCENARIO = """\
kind: Scenario
cluster: {nodes: 2}
router: {endpoint_picker_config: router.yaml}
---
kind: Deployment
pools:
- role: prefill
  nodes: 1
  parallel: {tp: 2}
- role: decode
  nodes: 1
  parallel: {tp: 2}
"""


def test_a_prefill_decode_twin_needs_the_side(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    files = {T.SCENARIO: PD_SCENARIO, "router.yaml": "kind: EndpointPickerConfig\n",
             T.FLAGS: json.dumps({"--prefill-instances": 2, "--decode-instances": 3,
                                  "--num-instances": 5})}
    with pytest.raises(CH.ChangeError, match="say which side"):
        CH.apply(files, {"setting": "one server fewer"}, facts=_facts(), record=_w8(w))
    out, what = CH.apply(files, {"setting": "one decode server fewer"}, facts=_facts(),
                         record=_w8(w))
    flags = json.loads(out[T.FLAGS])
    assert flags["--decode-instances"] == 2 and flags["--num-instances"] == 4
    assert what["role"] == "decode" and what["flag"] == "--decode-instances"
    by_role, _w = CH.apply(files, {"setting": "one server more", "role": "prefill"},
                           facts=_facts(), record=_w8(w))
    assert json.loads(by_role[T.FLAGS])["--prefill-instances"] == 3
    with pytest.raises(CH.ChangeError, match="names the decode servers"):
        CH.apply(files, {"setting": "one decode server fewer", "role": "prefill"},
                 facts=_facts(), record=_w8(w))


def test_a_prefill_decode_server_count_names_the_side_its_flag_is_for(tmp_path, monkeypatch):
    # The record names the side, so the prediction check counts those
    # servers only (#209, phase 8).
    w = World(tmp_path, monkeypatch)
    files = {T.SCENARIO: PD_SCENARIO, "router.yaml": "kind: EndpointPickerConfig\n",
             T.FLAGS: json.dumps({"--prefill-instances": 2, "--decode-instances": 3,
                                  "--num-instances": 5})}
    out, what = CH.apply(files, {"setting": "prefill replicas", "value": 3}, facts=_facts(),
                         record=_w8(w))
    assert json.loads(out[T.FLAGS])["--prefill-instances"] == 3
    assert what["flag"] == "--prefill-instances" and what["role"] == "prefill"
    with pytest.raises(CH.ChangeError, match="counts the prefill servers"):
        CH.apply(files, {"setting": "prefill replicas", "value": 3, "role": "decode"},
                 facts=_facts(), record=_w8(w))


def test_the_cost_of_a_load_run_counts_each_run_s_own_requests():
    est = CO.estimate(requests=None, seeds=5, speed=100.0, per_run=[1000, 1200, 1500, 2000],
                      which="today's load and k = 1.2, 1.5, 2")
    assert est["cpu_minutes"] == round(5700 * 5 / 100.0 / 60.0, 2)
    assert "1000 + 1200 + 1500 + 2000 requests (today's load and k = 1.2, 1.5, 2)" in est["how"]
    assert CO.estimate(requests=None, seeds=5, speed=100.0, per_run=[])["text"] is None


# --------------------------------------------------------------------------- #
# The `blis` run: load xk
# --------------------------------------------------------------------------- #

def _plan(w, rows, candidates=None):
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["goal"] = {"goal_id": "ttft-p90", "priority": 1, "why": "made up"}
    c["plan"] = {"fields": {"rung": 2, "sim_check": rows},
                 **({"sim_candidates": candidates} if candidates else {})}
    q.save(c)


@pytest.fixture
def lw(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch).ready(monkeypatch)
    (w.ws / "objective.yaml").write_text(yaml.safe_dump(GOALS))
    cands = CA.from_answer(SC.check("load", _facts(), twin=w.twin))
    _plan(w, [{"setting": "load xk", "answer": "yes"}], {"load xk": cands})
    monkeypatch.setenv("FAKE_BLIS_OVERLOAD", "0.7")      # k = 2 makes 0.8: overloaded
    return w


LOADS = {"setting": "load", "values": [1.2, 1.5, 2]}


def test_a_load_run_is_bound_to_the_plan_s_loads(lw):
    ad, ctx = _adapter(lw), _ctx(lw)
    assert ad.validate(_request(lw, LOADS), ctx) == []
    probs = ad.validate(_request(lw, {"setting": "load", "values": [1.2, 3]}), ctx)
    assert any("3 is not among the candidate values" in p for p in probs)
    probs = ad.validate(_request(lw, {"setting": "load", "values": ["lots"]}), ctx)
    assert any("a load's k is a number above 0" in p for p in probs)
    probs = ad.validate(_request(lw, {"setting": "one server fewer"}), ctx)
    assert any("not a setting the finding's plan names" in p for p in probs)
    _plan(lw, [{"setting": "load", "answer": "yes", "value": "1.5"}])
    assert ad.validate(_request(lw, {"setting": "load xk", "value": 1.5}), ctx) == []
    probs = ad.validate(_request(lw, {"setting": "load", "value": 2}), ctx)
    assert any("not the value the finding's plan names" in p for p in probs)


def test_prepare_scales_the_traffic_turns_on_the_detector_and_counts_each_run(lw):
    ctx = _ctx(lw)
    _ad, prep, _rec = _prepare(lw, ctx, _request(lw, LOADS))
    spec = json.loads(prep.files[RUN.RUN_FILE])
    assert [p["value"] for p in spec["load"]["points"]] == [1.2, 1.5, 2]
    assert set(spec["flags"]) == {"before", "after-1", "after-2", "after-3"}
    assert all(f["--detectors"] == "settle" for f in spec["flags"].values())
    for d in ("after-1", "after-2", "after-3"):
        assert prep.files[f"{d}/scenario.yaml"] == prep.files["before/scenario.yaml"]
        assert prep.files[f"{d}/traffic.yaml"] != prep.files["before/traffic.yaml"]
    # The twin's own flags.json is not changed: the detector is a run flag.
    assert b"--detectors" not in prep.files["after-1/flags.json"]
    est = prep.material["cost_estimate"]
    reqs = [spec["load"]["requests"]] + [p["requests"] for p in spec["load"]["points"]]
    assert est["how"].startswith(" + ".join(map(str, reqs)) + " requests")
    assert reqs[0] < reqs[1] < reqs[2] < reqs[3]
    # A warning the draft answer must carry, not only a known gap.
    assert prep.material["warnings"][0] == blis_adapter.LOAD_GAP
    # It ran one saved day's traffic: "safe for that day's traffic" (#487).
    assert prep.material["warnings"][-1] == blis_adapter.day_gap(DAY)
    assert "safe for that day's traffic" in blis_adapter.day_gap(DAY)
    assert spec["warnings"] == prep.material["warnings"]
    assert prep.material["load"]["values"] == [1.2, 1.5, 2]
    assert any(line.startswith("load xk:") for line in prep.summary)


def test_the_load_run_gives_the_first_k_where_a_goal_is_missed_or_it_overloads(lw):
    ctx = _ctx(lw)
    ad, prep, record = _prepare(lw, ctx, _request(lw, LOADS))
    doc = RUN.run(ctx.prep_dir)
    assert doc["load"]["today"]["overloaded"] == "no"
    by_k = {c["value"]: c for c in doc["candidates"]}
    assert by_k[2]["settle"]["overloaded"] == "yes"
    assert by_k[1.2]["settle"]["overloaded"] == "no"
    assert all(r["saturation"]["state"] in ("SETTLED", "OVERLOADED")
               for rs in doc["runs"].values() for r in rs)
    lim = doc["limit"]
    assert lim["k"] == 1.5 and lim["goals"] == {"ttft-p90": 1.5}
    assert [r["overloaded"] for r in lim["by_k"]] == ["no", "no", "yes"]
    assert lim["words"].startswith("the limit is at load x1.5: goal ttft-p90 is missed")
    inv = {"inv_id": "inv-made-up-1", "exit_code": 0, "cancel_requested_at": None}
    col = ad.collect(inv, record, ctx)
    assert col["state"] == "collected" and col["limit"]["k"] == 1.5
    ids = {c["id"]: c for c in col["claims"]}
    assert ids["sim-load-limit"]["value"] == 1.5
    assert ids["sim-load-limit"]["evidence"] == "sim/inv-made-up-1/compare.json"
    assert "sim-ttft-p90-current" in ids and "sim-ttft-p90-k3-after" in ids
    for c in col["claims"]:
        assert set(c) == {"id", "metric", "value", "condition", "evidence"}
    assert any("no measured day had the higher loads" in x["text"] for x in col["limitations"])
    assert any("load x2: overloaded yes" in n for n in col["notes"])
    from ascender.investigation.runtime import results
    norm = results.normalize(ad, col, record)
    assert norm.outcome == "other" and norm.claims


def test_k_one_is_today_s_load_and_is_left_out(lw):
    cands = {"load": {"values": [1, 1.5], "type": "load", "how": "made up"}}
    _plan(lw, [{"setting": "load", "answer": "yes"}], cands)
    _ad, prep, _rec = _prepare(lw, _ctx(lw), _request(lw, {"setting": "load",
                                                            "values": [1, 1.5]}))
    spec = json.loads(prep.files[RUN.RUN_FILE])
    assert [p["value"] for p in spec["load"]["points"]] == [1.5]
    assert "today's load" in spec["load"]["left_out"][0]["why"]


# --------------------------------------------------------------------------- #
# The `blis` run: one server fewer or more
# --------------------------------------------------------------------------- #

def test_one_server_fewer_falls_back_to_the_busiest_problem_window_and_says_so(tmp_path,
                                                                               monkeypatch):
    """The saved day has no request counter, so the day's busiest window
    can't be read: the run covers the busiest problem window, and a warning
    the draft answer must carry says the day's peak was not run."""
    w = World(tmp_path, monkeypatch).ready(monkeypatch)
    _plan(w, [{"setting": "one server fewer", "answer": "yes"}])
    ad, ctx = _adapter(w), _ctx(w)
    assert any("takes no value" in p for p in ad.validate(
        _request(w, {"setting": "one server fewer", "value": 1}), ctx))
    assert any("not a setting the finding's plan names" in p for p in ad.validate(
        _request(w, {"setting": "one server more"}), ctx))
    ad, prep, record = _prepare(w, ctx, _request(w, {"setting": "one server fewer"}))
    spec = json.loads(prep.files[RUN.RUN_FILE])
    assert spec["flags"]["before"]["--num-instances"] == 2
    assert spec["flags"]["after"]["--num-instances"] == 1
    assert [x["hhmm"] for x in spec["windows"]] == ["10:15"]
    assert spec["busiest"]["kept_requests"] == 1020 and spec["busiest"]["day_peak"] is False
    assert prep.files["before/traffic.yaml"] == prep.files["after/traffic.yaml"]
    kept = yaml.safe_load(prep.files["before/traffic.yaml"])["clients"][0]["lifecycle"]
    assert len(kept["windows"]) == 13
    assert spec["horizon_us"] == spec["busiest"]["end_us"] + 600 * 1_000_000
    assert "1020 requests x 5 seeds x 2 runs" in prep.material["cost_estimate"]["how"]
    assert spec["change"]["what"].startswith("one server fewer: --num-instances 2 to 1")
    warns = prep.material["warnings"]
    assert warns[0].startswith("the run covers one 5-minute window only, the busiest of the "
                               "problem's windows (10:15 to 10:20 UTC, 120 requests)")
    assert warns[1].startswith("the day's busiest window can't be read (")
    assert "at the day's peak the pool may still need that server" in warns[1]
    assert warns[-1] == blis_adapter.day_gap(DAY)
    assert spec["warnings"] == warns
    doc = RUN.run(ctx.prep_dir)
    assert doc["windows"]["compared"] == 1 and doc["windows"]["from"] == "10:15"
    assert "the day's busiest could not be read" in doc["windows"]["how"]
    assert doc["busiest"]["start"] == "10:15"
    assert doc["goals"][0]["known"] and doc["requests"]["before"]["value"] == 0
    inv = {"inv_id": "inv-made-up-2", "exit_code": 0, "cancel_requested_at": None}
    col = ad.collect(inv, record, ctx)
    assert any(x["text"] == warns[0] for x in col["limitations"])
    # The draft answer must carry the run's warnings once it was launched.
    case = {"rung": 2, "plan": {"run_warnings": {"p-1": warns}},
            "launches": [{"prep_id": "p-1"}]}
    assert exits.draft_warning_problems(case, json.dumps({"answer": "made up"})) == warns
    assert exits.draft_warning_problems(case, json.dumps({"caveats": warns})) == []


def _router_day(w, busy_from, busy_to):
    """The pool's router counter and size histograms for the whole day: 30
    requests a 30 s step (1 a second), 60 from busy_from to busy_to."""
    from test_sim_check_run import NS, T0, counter, hist
    epp = {"namespace": NS, "app_kubernetes_io_name": "pool-a-epp", "model_name": "model-x"}
    lo, hi = T0 + busy_from * 3600, T0 + busy_to * 3600
    w.series("llm_d_epp_request_total", [(epp, counter(
        lambda t: 60.0 if lo <= t < hi else 30.0))])
    w.series("llm_d_epp_request_input_tokens_bucket",
             hist(epp, lambda t: {128.0: 30.0, math.inf: 30.0}))
    w.series("llm_d_epp_request_output_tokens_bucket",
             hist(epp, lambda t: {64.0: 30.0, math.inf: 30.0}))


def test_one_server_fewer_runs_on_the_days_busiest_window(tmp_path, monkeypatch):
    """The problem's windows are 10:00 to 11:00; the day is busiest at
    18:00. The step runs there, built from the saved series, and a warning
    says the twin's check did not cover that window."""
    w = World(tmp_path, monkeypatch).ready(monkeypatch)
    _router_day(w, 18, 19)
    _plan(w, [{"setting": "one server fewer", "answer": "yes"}])
    ad, ctx = _adapter(w), _ctx(w)
    ad, prep, record = _prepare(w, ctx, _request(w, {"setting": "one server fewer"}))
    spec = json.loads(prep.files[RUN.RUN_FILE])
    assert [x["hhmm"] for x in spec["windows"]] == ["18:00"]
    b = spec["busiest"]
    assert (b["start"], b["requests"], b["from"], b["day_peak"]) == ("18:00", 600, "17:00", True)
    assert b["kept_requests"] == 12 * 300 + 600
    assert spec["t0"] == TR._at(DAY, "17:00")
    kept = yaml.safe_load(prep.files["before/traffic.yaml"])["clients"][0]["lifecycle"]
    assert len(kept["windows"]) == 13 and kept["windows"][-1]["trace_rate"] == 2.0
    assert prep.files["before/traffic.yaml"] == prep.files["after/traffic.yaml"]
    assert spec["horizon_us"] == b["end_us"] + 600 * 1_000_000
    warns = prep.material["warnings"]
    assert warns[0].startswith("the run covers one 5-minute window only, the day's busiest "
                               "window (18:00 to 18:05 UTC, 600 requests), with its warm-up "
                               "from 17:00")
    assert "the twin was not checked there" in warns[1]
    assert warns[-1] == blis_adapter.day_gap(DAY)
    assert spec["change"]["what"].endswith("on the day's busiest window (18:00 UTC) and its "
                                           "warm-up")
    doc = RUN.run(ctx.prep_dir)
    assert doc["windows"]["compared"] == 1 and doc["windows"]["from"] == "18:00"
    assert doc["windows"]["how"].startswith("the day's busiest 5-minute window")
    assert doc["requests"]["before"]["value"] is not None


# --------------------------------------------------------------------------- #
# Leads, the exit and move-on
# --------------------------------------------------------------------------- #

def test_the_idle_headroom_entry_is_the_detector_s():
    from detectors.headroom.opportunities import prefill_kv_imbalance as P
    assert P.ENTRY_ID in CAP.IDLE_HEADROOM


def _sig(source, key, title, day=DAY, fp="fp-1"):
    return {"fingerprint": fp, "key": dict(key, source=source), "source": source,
            "title": title, "what": title, "first_seen": day, "last_seen": day,
            "days": [day], "levels": {day: "x"}}


def test_idle_servers_and_traffic_that_grew_point_to_capacity_leads(tmp_path):
    ws = tmp_path / "ws"
    (ws / "signals").mkdir(parents=True)
    case = {"case_id": CASE, "signals": [
        _sig("headroom", {"entry": "HL-002-prefill-kv-imbalance"}, "made-up idle prefill"),
        _sig("peer_group", {"direction": "lower_is_idle", "group": "role=decode",
                            "metric": "vllm:kv_cache_usage_perc"}, "made-up idle pod"),
        _sig("peer_group", {"direction": "higher_is_waste", "group": "role=decode"}, "other"),
        _sig("shape", {"dimension": "request_rate_peak", "part": "all"}, "made-up rate",
             fp="fp-rate")]}
    (ws / "signals" / f"{DAY}.json").write_text(json.dumps({"signals": [
        {"fingerprint": "fp-rate", "value": 3.0, "normal": 1.0}]}))
    leads = CAP.leads_for(ws, case)
    # The peer-group flag is no "one server fewer" lead (issue 403), and the
    # idle headroom flag alone is none either: only a role the room check
    # finds room in leads to it (issue 404, tests/test_room.py).
    assert [x["setting"] for x in leads] == ["load"]
    assert [x["kind"] for x in leads] == ["traffic"]
    assert all(x["cost"] == "simulator" and x["state"] == "open" for x in leads)
    from ascender.cases import leads as leads_mod
    for x in leads:
        assert all(str(x.get(f) or "").strip() for f in leads_mod.FIELDS)
        assert SC.capacity(x["setting"]) is not None
    # Traffic that fell is no "load xk" lead.
    (ws / "signals" / f"{DAY}.json").write_text(json.dumps({"signals": [
        {"fingerprint": "fp-rate", "value": 0.5, "normal": 1.0}]}))
    assert CAP.leads_for(ws, case) == []
    assert CAP.leads_for(ws, {"signals": []}) == []
    words = CAP.leads_words(leads)
    assert "\"load\"" in words and "start nothing" in words
    q = stages._question({"case_id": CASE, "title": "Made-up", "pool_id": "pool-a",
                          "signals": case["signals"]}, ws)
    assert "capacity leads for the simulator" not in q      # the rate fell, no room known
    assert "is no \"one server fewer\" lead" in q


def _peer_ws(tmp_path, *, router: bool):
    """A made-up workspace whose pool has a declared router, or none."""
    ws = tmp_path / "ws"
    ws.mkdir()
    doc = {"cluster_id": "madeup",
           "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
           "pools": [{"id": "pool-a", "namespace": "pool-a-ns"}],
           "epps": [{"name": "pool-a-epp", "pool": "pool-a", "role": "active"}] if router
           else []}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return ws


def _peer_case(*sides):
    return {"case_id": CASE, "title": "Made-up", "pool_id": "pool-a", "signals": [
        _sig("peer_group", {"finding": f"made_up_{side}", "direction": "lower_is_idle",
                            "group": "role=decode", "metric": "vllm:kv_cache_usage_perc"},
             f"made-up pod {side} its peers", fp=f"fp-{side}") for side in sides]}


@pytest.mark.parametrize("side", ["above", "below"])
def test_a_peer_group_flag_points_to_router_and_compare_not_one_server_fewer(tmp_path, side):
    ws = _peer_ws(tmp_path, router=True)
    case = _peer_case(side)
    assert CAP.leads_for(ws, case) == []
    q = stages._question(case, ws)
    assert "server fewer" not in q and "capacity leads" not in q
    assert f"made-up pod {side} its peers" in q
    assert "load is uneven, or that server has a problem" in q
    assert f"`ascender case check {CASE} --tool router`" in q
    assert f"`ascender case check {CASE} --tool compare`" in q
    assert "suggestions only: nothing runs by itself" in q


def test_a_peer_group_flag_on_a_pool_with_no_router_suggests_only_compare(tmp_path):
    ws = _peer_ws(tmp_path, router=False)
    words = CAP.peer_group_words(ws, _peer_case("above", "below"))
    assert "--tool compare" in words and "router" not in words
    assert words.startswith("Its peer-group flags (") and " say one server" in words


def test_a_peer_group_flag_on_another_metric_side_adds_no_words(tmp_path):
    ws = _peer_ws(tmp_path, router=True)
    case = {"case_id": CASE, "signals": [
        _sig("peer_group", {"direction": "higher_is_waste", "group": "role=decode"}, "other")]}
    assert CAP.peer_group_words(ws, case) == ""


def test_a_capacity_lead_may_be_a_traffic_or_hardware_lead():
    probs: list[str] = []
    lead = {"id": 1, "look": "x", "kind": "traffic", "setting": "load", "state": "open"}
    assert exits._setting_lead(lead, 1, probs) == "load" and probs == []
    assert exits._setting_lead(dict(lead, kind="hardware", setting="one server fewer"), 1,
                               probs) == "one server fewer" and probs == []
    exits._setting_lead(dict(lead, kind="router"), 1, probs)
    assert probs and "a traffic or hardware lead" in probs[0]
    probs = []
    exits._setting_lead(dict(lead, setting="max_num_seqs"), 1, probs)
    assert probs and "a traffic or hardware lead" not in probs[0]


def test_move_on_names_the_loads_to_give_as_values():
    from ascender import moving_on as MO
    cands = CA.from_answer({"answer": "yes", "kind": "load"})
    work = MO._sweep_work({"plan": {"sim_candidates": {"load xk": cands}}})
    assert "the loads 1.2, 1.5, 2" in work and "first k where a goal" in work
    assert "blis front" not in work


class _Tools:
    """StudyTools' sim_check, answered by the real sim_check on a made-up
    twin with BLIS's made-up field list."""

    def __init__(self, twin):
        self.twin = twin

    def sim_check(self, setting, *, value=None, twin=None):
        return SC.check(setting, _facts(), value=value, twin=twin)


def test_the_plan_check_gives_load_its_default_loads_before_the_twin_is_built(tmp_path,
                                                                              monkeypatch):
    w = World(tmp_path, monkeypatch)
    doc = {"rung": 2, "rung_why": "x", "predicted_gain": "x", "cost_estimate": "x",
           "side_effects_to_watch": "none: made up",
           "sim_check": [{"setting": "load xk", "answer": "yes"},
                         {"setting": "one server fewer", "answer": "yes"}]}
    got: dict = {}
    assert stages.check_plan_fields(doc, _Tools(w.twin), twin=w.twin, candidates=got) == []
    assert list(got) == ["load xk"] and got["load xk"]["values"] == [1.2, 1.5, 2]
    # The new round's study has no twin yet: move-on builds it at the launch step.
    got = {}
    assert stages.check_plan_fields(doc, _Tools(w.twin), candidates=got) == []
    assert got["load xk"]["values"] == [1.2, 1.5, 2]


@pytest.mark.parametrize("esc,row,ok", [
    ("load", "load xk", True), ("load xk", "Load", True), ("load", "max_num_seqs", False),
    ("one server fewer", "one decode server fewer", True),
    ("one decode server fewer", "one server fewer", True),
    ("one decode server fewer", "one prefill server fewer", False),
    ("one server fewer", "one server more", False),
    ("--max-num-seqs", "max_num_seqs", True)])
def test_the_escalated_plan_names_the_exits_setting_in_any_of_its_forms(esc, row, ok):
    case = {"escalation": {"to": "simulator", "lead": 2, "setting": esc}}
    doc = {"rung": 2, "sim_check": [{"setting": row, "answer": "yes"}]}
    errs = exits.plan_problems(case, doc)
    assert (errs == []) is ok, errs
