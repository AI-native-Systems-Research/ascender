""""What value is best?": a sweep of one setting's values (issue #209, phase 6).

ascender/sim/candidates.py (the values to try, from the ranges BLIS
tested), change.current and change.rename, compare.best (the best value
for the finding's goal), front.py (`blis front`), the sweep in run.py, the
`blis` adapter's sweep, record_plan's `sim_candidates` and move-on's work
text.

Everything is made up and lives under tmp_path: the workspace, finding,
twin and traffic of tests/test_sim_run.py (pool `pool-a`, the twin's
max_num_seqs 16), BLIS's made-up field list (max_num_seqs tested on 8 to
64 and 64 to 512) and a fake `blis` (tests/blis_fakes.py): with
$FAKE_BLIS_BEST=N its TTFT grows with |max_num_seqs - N|, and it answers
`blis front`. No workspace is read and no real binary runs. Every process
a test starts is stopped through its own handle.
"""
from __future__ import annotations

import copy
import json
import math
import threading
import time
from pathlib import Path

import pytest
import yaml

from ascender.cases import stages, store
from ascender.investigation.runtime.preparation import PrepareError
from ascender.sim import (candidates as CA, change as CH, compare as CP, front as FR,
                          lock as LK, run as RUN, twin as T)
from blis_fakes import FIELDS, facts_doc
from phase4_fakes import world  # noqa: F401  (fixture)
from test_sim_check_run import CASE, Popens
from test_sim_run import World, _adapter, _ctx, _files, _prepare, _request

SEQS = next(f for f in FIELDS if f["name"] == "max_num_seqs")
BOOL = next(f for f in FIELDS if f["name"] == "enable_prefix_caching")
#: What candidates.pick gives for the made-up max_num_seqs (tested on the
#: ranges 8 to 64 and 64 to 512): each range's lowest value and its middle.
SEQ_VALUES = [8, 36, 64, 288]


def _numeric(thresholds, covered):
    return {"type": "numeric", "covered_classes": covered,
            "thresholds": [{"value": v, "closed": c} for v, c in thresholds]}


# --------------------------------------------------------------------------- #
# The values to try
# --------------------------------------------------------------------------- #


def test_numeric_ranges_give_their_lowest_value_and_their_middle():
    got = CA.pick("max_num_seqs", SEQS["value_classes"])
    assert got["values"] == SEQ_VALUES and got["type"] == "numeric"
    assert got["warnings"] == {} and "lowest value and its middle" in got["how"]
    # Each is inside a range BLIS tested.
    from ascender.investigation import sim_check as SC
    assert all(SC.outside_tested(v, SEQS["value_classes"]) is None for v in got["values"])


def test_an_open_range_gives_its_end_and_twice_or_half_of_it():
    top = CA.pick("x", _numeric([(8, "above"), (64, "above")], [2]))
    assert top["values"] == [64, 128]                  # "64 and up": 64 and twice that
    bottom = CA.pick("x", _numeric([(8, "below"), (64, "above")], [0]))
    assert bottom["values"] == [4, 8]                  # "8 and below": 8 and half of it
    below_closed = CA.pick("x", _numeric([(8, "above")], [0]))
    assert below_closed["values"] == [3, 7]            # below 8: 7 is its highest value
    # A threshold that keeps its own value in the range below: the range
    # starts one above it (whole numbers).
    assert CA.pick("x", _numeric([(8, "below"), (64, "above")], [1]))["values"] == [9, 36]


def test_numbers_that_are_not_whole_keep_their_middle():
    got = CA.pick("gpu_memory_utilization",
                  _numeric([(0.5, "below"), (0.9, "above")], [1]))
    assert got["values"] == [0.7]          # no lowest value of its own, so the middle only


def test_more_values_than_the_limit_are_spread_evenly_ends_kept():
    th = [(2 ** i, "above") for i in range(3, 12)]          # 8 .. 2048
    got = CA.pick("x", _numeric(th, list(range(1, 9))))
    assert len(got["values"]) == CA.PICK == CA.LIMIT - 1 == 5
    assert got["values"][0] == 8 and got["values"][-1] == 1536
    assert "5 of 16 kept, evenly spread" in got["how"]


def test_a_boolean_tries_both_and_warns_about_the_untested_one():
    got = CA.pick("enable_prefix_caching", BOOL["value_classes"])
    assert got["values"] == [True, False]
    assert list(got["warnings"]) == ["false"]
    assert "not a value BLIS was tested on" in got["warnings"]["false"]
    assert got["warnings"]["false"].endswith("so BLIS's answer for it is less sure")


def test_an_enumerated_setting_tries_only_the_values_blis_tested():
    got = CA.pick("scheduling_policy", {"type": "enumerated", "covered": ["fcfs"],
                                        "values": ["fcfs", "priority"]})
    assert got["values"] == ["fcfs"] and got["warnings"] == {}


@pytest.mark.parametrize("vc,words", [
    (None, "gives no tested values"),
    ({"type": "numeric", "thresholds": [{"value": 8, "closed": "above"}]},
     "no tested ranges"),
    ({"type": "numeric", "covered_classes": [0]}, "compares it with no numbers"),
    ({"type": "enumerated", "covered": []}, "no tested values"),
    ({"type": "made-up"}, "kind Ascender does not know"),
    (_numeric([(0.9, "above")], [0]), "no range BLIS tested for it has a value"),
    (_numeric([(0.5, "below")], [1]), "no range BLIS tested for it has a value"),
], ids=["none", "no-covered", "no-thresholds", "empty-enum", "odd-kind",
        "open-bottom-no-end", "open-top-no-end"])
def test_with_no_tested_values_there_are_no_candidates_and_it_says_why(vc, words):
    got = CA.pick("x", vc)
    assert got["values"] == [] and words in got["why"] and "must name the value" in got["why"]


def test_only_a_yes_for_a_vllm_setting_with_no_value_gets_candidates():
    yes = {"answer": "yes", "kind": "vllm", "field": "max_num_seqs",
           "tested": SEQS["value_classes"]}
    assert CA.from_answer(yes)["values"] == SEQ_VALUES
    assert CA.from_answer(dict(yes, value="64")) is None
    assert CA.from_answer(dict(yes, kind="server-count")) is None
    assert CA.from_answer(dict(yes, answer="no")) is None


# --------------------------------------------------------------------------- #
# The twin's current value; each value's own name
# --------------------------------------------------------------------------- #


@pytest.fixture
def w(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch).ready(monkeypatch)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["goal"] = {"goal_id": "ttft-p90", "priority": 1, "why": "made up"}
    c["plan"] = {"fields": {"rung": 2, "sim_check": [{"setting": "max_num_seqs",
                                                      "answer": "yes"}]},
                 "sim_candidates": {"max_num_seqs": CA.pick("max_num_seqs",
                                                            SEQS["value_classes"])}}
    q.save(c)
    return w


def test_the_current_value_is_read_from_the_twin(w):
    files = _files(w.twin)
    assert CH.current(files, "max_num_seqs", facts=facts_doc()) == {
        "value": 16, "set": True, "words": "max_num_seqs is 16 in the twin"}
    flag = CH.current(files, "api_server_count", facts=facts_doc())
    assert flag["set"] is False and "BLIS uses its own default" in flag["words"]
    with pytest.raises(CH.ChangeError, match="not a vLLM setting"):
        CH.current(files, "replicas", facts=facts_doc())


def test_each_value_s_deployment_is_named_apart(w):
    text = CH.rename(_files(w.twin)[T.SCENARIO], "v2")
    docs = list(yaml.safe_load_all(text))
    assert docs[1]["name"] == "twin-v2" and docs[1]["pools"][0]["engine"]["max_num_seqs"] == 16
    assert text.startswith("# A made-up pool twin.")


# --------------------------------------------------------------------------- #
# The best value for the finding's goal
# --------------------------------------------------------------------------- #


def _cand(cid, value, before, after, *, shed=False, better="lower"):
    g = {"id": "g1", "known": True, "unit": "s", "better": better,
         **CP.side(before, after)}
    return {"id": cid, "value": value, "what": f"x set to {value}", "goals": [g],
            "requests": {"worse": "yes" if shed else None}, "side_effects": []}


def test_the_best_value_is_the_one_with_the_better_median():
    cur = {"value": 16, "words": "x is 16 in the twin"}
    cands = [_cand("v1", 8, [1.0, 1.1], [1.2, 1.3]), _cand("v2", 64, [1.0, 1.1], [0.5, 0.6])]
    got = CP.best("g1", cur, cands)
    assert got["value"] == 64 and got["is_current"] is False and got["sure"] is True
    assert [r["value"] for r in got["ranked"]] == [64, 16, 8]
    assert got["words"].startswith("x set to 64: goal g1 1.05 s now, 0.55 s with it")


def test_the_current_value_wins_a_tie_and_when_nothing_is_better():
    cur = {"value": 16, "words": "x is 16 in the twin"}
    got = CP.best("g1", cur, [_cand("v1", 8, [1.0], [1.0]), _cand("v2", 64, [1.0], [2.0])])
    assert got["is_current"] is True and got["value"] == 16
    assert got["words"].startswith("keep the current value (x is 16 in the twin)")


def test_a_value_after_which_fewer_requests_complete_is_never_the_best():
    cur = {"value": 16, "words": "x is 16"}
    got = CP.best("g1", cur, [_cand("v1", 8, [1.0], [0.1], shed=True),
                              _cand("v2", 64, [1.0], [0.9])])
    assert got["value"] == 64 and got["left_out"][0]["value"] == 8


def test_sure_means_better_on_every_seed_when_higher_is_better_too():
    cur = {"value": 16, "words": "x is 16"}
    # Per-seed differences +2, -5, +4: one seed got worse, so not sure.
    got = CP.best("g1", cur, [_cand("v1", 8, [10.0, 10.0, 10.0], [12.0, 5.0, 14.0],
                                    better="higher")])
    assert got["value"] == 8 and got["difference"]["low"] == -5 and got["sure"] is False
    assert got["words"].endswith("; the range also holds no gain)")
    got = CP.best("g1", cur, [_cand("v1", 8, [10.0, 10.0], [12.0, 13.0], better="higher")])
    assert got["sure"] is True and "no gain" not in got["words"]
    # Worse on every seed is "yes"; a range that also holds a gain is "maybe".
    assert CP.worse(CP.side([10.0] * 3, [8.0, 9.0, 7.0]), "higher") == "yes"
    assert CP.worse(CP.side([10.0] * 3, [8.0, 12.0, 7.0]), "higher") == "maybe"
    assert CP.worse(CP.side([10.0] * 3, [12.0, 11.0, 13.0]), "lower") == "yes"
    assert CP.worse(CP.side([10.0] * 3, [12.0, 8.0, 13.0]), "lower") == "maybe"


def test_a_best_value_with_no_seed_known_before_and_after_does_not_raise():
    """Seed 1 has the goal only before, seed 2 only after: before and after
    are known, but there is no per-seed difference."""
    cur = {"value": 16, "words": "x is 16"}
    got = CP.best("g1", cur, [_cand("v1", 8, [1.0, None], [None, 0.5])])
    assert got["value"] == 8 and got["difference"] is None and got["sure"] is False
    assert got["words"] == ("x set to 8: goal g1 1 s now, 0.5 s with it (no seed has the "
                            "goal both now and with it, so there is no difference per seed "
                            "and the gain is not sure)")


def test_with_no_goal_or_an_unreadable_one_there_is_no_best_value():
    cur = {"value": 16, "words": "x"}
    assert "names no goal" in CP.best(None, cur, [_cand("v1", 8, [1], [2])])["why"]
    unread = {"id": "v1", "value": 8, "goals": [{"id": "g1", "known": False,
                                                 "why": "a counter ratio"}]}
    got = CP.best("g1", cur, [unread])
    assert got["value"] is None and "can't read goal g1: a counter ratio" in got["why"]
    assert "not one of the pool's goals" in CP.best("g9", cur, [unread])["why"]
    assert "no value tried finished its run" in CP.best("g1", cur, [])["why"]


# --------------------------------------------------------------------------- #
# The plan lists the values; the run's go covers those only
# --------------------------------------------------------------------------- #


class _Tools:
    def __init__(self, answer):
        self.answer = answer

    def sim_check(self, setting, *, value=None, twin=None):
        return dict(self.answer, value=value) if value is not None else dict(self.answer)


def test_record_plan_s_check_keeps_the_candidates_of_a_setting_with_no_value():
    doc = {"rung": 2, "rung_why": "x", "predicted_gain": "x", "cost_estimate": "x",
           "side_effects_to_watch": "none: made up",
           "sim_check": [{"setting": "max_num_seqs", "answer": "yes"},
                         {"setting": "api_server_count", "answer": "yes", "value": 2}]}
    tools = _Tools({"answer": "yes", "kind": "vllm", "field": "max_num_seqs",
                    "tested": SEQS["value_classes"], "warnings": []})
    got: dict = {}
    stages.check_plan_fields(doc, tools, candidates=got)
    assert list(got) == ["max_num_seqs"] and got["max_num_seqs"]["values"] == SEQ_VALUES


def test_record_plan_keeps_the_candidates_in_the_finding(world, monkeypatch):
    """The sweep reads the values to try from the finding's plan, so
    record_plan itself must store them there."""
    from ascender import study_tools
    from test_loop_exits import LEADS, SETTING, SIM_PLAN, _case, _running, _sim, fakes, send
    fakes(monkeypatch)
    monkeypatch.setattr(study_tools.StudyTools, "sim_check",
                        lambda self, s, value=None, twin=None: {
                            "setting": s, "answer": "yes", "kind": "vllm",
                            "field": "max_num_seqs", "tested": SEQS["value_classes"],
                            "warnings": []})
    _running(world)
    send(world, copy.deepcopy(LEADS), after="the first list")
    _sim(world)
    world.write_plan(rung=2, extra=SIM_PLAN)          # sim_check names no value
    stages.record_plan(world.ws, world.case_id, by="t", tools=world.tools())
    got = _case(world)["plan"]["sim_candidates"]
    assert list(got) == [SETTING] and got[SETTING]["values"] == SEQ_VALUES


def test_a_sweep_s_values_must_be_the_plan_s_candidates(w):
    ad, ctx = _adapter(w), _ctx(w)
    sweep = {"setting": "max_num_seqs", "values": [8, 64]}
    assert ad.validate(_request(w, sweep), ctx) == []
    probs = ad.validate(_request(w, {"setting": "max_num_seqs", "values": [8, 4096]}), ctx)
    assert any("4096 is not among the candidate values" in p and "8, 36, 64, 288" in p
               for p in probs)
    w.plan([{"setting": "max_num_seqs", "answer": "yes", "value": "64"}])
    assert any("names the value" in p for p in ad.validate(_request(w, sweep), ctx))


def test_a_plan_with_no_candidates_for_the_setting_gets_no_sweep(w):
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["plan"]["sim_candidates"] = {"max_num_seqs": {"values": [], "why": "made-up why"}}
    q.save(c)
    probs = _adapter(w).validate(_request(w, {"setting": "max_num_seqs", "values": [8]}),
                                 _ctx(w))
    assert any("lists no candidate values" in p and "made-up why" in p for p in probs)


@pytest.mark.parametrize("change,words", [
    ({"setting": "max_num_seqs", "values": []}, "a list of one or more values"),
    ({"setting": "max_num_seqs", "values": [8, [1]]}, "a list of one or more values"),
    ({"setting": "max_num_seqs", "values": [8], "value": 8}, "not both"),
    ({"setting": "max_num_seqs", "values": [1, 2, 3, 4, 5, 6]}, "at most 5 values"),
], ids=["empty", "a-list-in-it", "both", "too-many"])
def test_bad_sweep_values_are_named(w, change, words):
    probs = _adapter(w).validate(_request(w, change), _ctx(w))
    assert any(words in p for p in probs)


# --------------------------------------------------------------------------- #
# Prepare
# --------------------------------------------------------------------------- #


def test_prepare_writes_one_after_twin_per_value_and_counts_every_run(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx, _request(w, {"setting": "max_num_seqs",
                                                     "values": SEQ_VALUES}))
    spec = json.loads(prep.files[RUN.RUN_FILE])
    sw = spec["sweep"]
    assert [p["value"] for p in sw["points"]] == SEQ_VALUES
    assert [p["dir"] for p in sw["points"]] == ["after-1", "after-2", "after-3", "after-4"]
    assert sw["current"]["value"] == 16 and sw["goal_id"] == "ttft-p90"
    assert set(spec["flags"]) == {"before", "after-1", "after-2", "after-3", "after-4"}
    for i, v in enumerate(SEQ_VALUES, 1):
        dep = list(yaml.safe_load_all(prep.files[f"after-{i}/scenario.yaml"]))[1]
        assert dep["pools"][0]["engine"]["max_num_seqs"] == v and dep["name"] == f"twin-v{i}"
    assert prep.files["before/scenario.yaml"] == _files(w.twin)[T.SCENARIO].encode()
    est = prep.material["cost_estimate"]
    assert "x 5 runs (the twin as it is and 4 candidate values)" in est["how"]
    single = _prepare(w, _ctx(w, "prep-made-up-2"))[1].material["cost_estimate"]
    assert "x 2 runs (before and after)" in single["how"]
    assert est["cpu_minutes"] > single["cpu_minutes"] and est["dollars"] == 0
    assert prep.material["change"]["kind"] == "sweep"
    assert prep.material["change"]["what"] == ("max_num_seqs set to each of 8, 36, 64, 288 "
                                               "(max_num_seqs is 16 in the twin)")
    assert prep.material["sweep"]["values"] == SEQ_VALUES
    # The answer must say the front scores rank within this case only.
    assert FR.NOTE in prep.material["warnings"]
    assert FR.NOTE in stages.run_warnings(
        {"record": {"material": {"adapter_material": prep.material}}})


def test_a_value_the_twin_already_has_is_the_before_run(w):
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["plan"]["sim_candidates"]["max_num_seqs"]["values"] = [8, 16]
    q.save(c)
    _ad, prep, _rec = _prepare(w, _ctx(w), _request(w, {"setting": "max_num_seqs",
                                                         "values": [8, 16]}))
    sw = json.loads(prep.files[RUN.RUN_FILE])["sweep"]
    assert [p["value"] for p in sw["points"]] == [8]
    assert sw["left_out"] == [{"value": 16, "why": "the twin already has it, so the before "
                                                   "run stands for it"}]
    with pytest.raises(PrepareError, match="no value of the sweep is left"):
        _adapter(w).prepare(_request(w, {"setting": "max_num_seqs", "values": [16]}),
                            _ctx(w, "prep-made-up-3"))


def test_a_value_blis_refuses_is_left_out_with_blis_s_message(w, monkeypatch):
    from ascender.investigation.runtime.adapters import blis as B
    real = B.BlisAdapter._check_after

    def check(binary, after):
        if "max_num_seqs: 36" in after[T.SCENARIO]:
            return {"valid": False, "exit": 1, "refusals": ["made-up refusal: 36"],
                    "warnings": []}
        return real(binary, after)
    monkeypatch.setattr(B.BlisAdapter, "_check_after", staticmethod(check))
    _ad, prep, _rec = _prepare(w, _ctx(w), _request(w, {"setting": "max_num_seqs",
                                                         "values": [8, 36]}))
    sw = json.loads(prep.files[RUN.RUN_FILE])["sweep"]
    assert [p["value"] for p in sw["points"]] == [8]
    assert "made-up refusal: 36" in sw["left_out"][0]["why"]
    assert any("left out: 36" in line for line in prep.summary)


def test_a_boolean_value_blis_did_not_test_carries_its_warning(w, monkeypatch):
    from blis_fakes import write_facts
    fields = [dict(f) for f in FIELDS]
    monkeypatch.setenv("ASCENDER_BLIS_FACTS", str(write_facts(w.tmp / "facts2.json",
                                                              fields=fields)))
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["plan"] = {"fields": {"rung": 2, "sim_check": [{"setting": "enable_prefix_caching",
                                                      "answer": "yes"}]},
                 "sim_candidates": {"enable_prefix_caching": CA.pick(
                     "enable_prefix_caching", BOOL["value_classes"])}}
    q.save(c)
    _ad, prep, _rec = _prepare(w, _ctx(w), _request(w, {"setting": "enable_prefix_caching",
                                                         "values": ["true", "false"]}))
    warns = prep.material["warnings"]
    assert any(x.startswith("false is not a value BLIS was tested on") for x in warns)
    assert json.loads(prep.files[RUN.RUN_FILE])["sweep"]["current"]["set"] is False


# --------------------------------------------------------------------------- #
# The run: every value, `blis front`, the best value
# --------------------------------------------------------------------------- #


def _sweep_prep(w, values=SEQ_VALUES, name="prep-made-up-1"):
    ctx = _ctx(w, name)
    ad, prep, record = _prepare(w, ctx, _request(w, {"setting": "max_num_seqs",
                                                      "values": values}))
    return ctx, ad, prep, record


def test_one_run_tries_every_value_and_picks_the_best_for_the_goal(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_BEST", "64")
    ctx, ad, prep, record = _sweep_prep(w)
    doc = RUN.run(ctx.prep_dir)
    out = Path(prep.non_material["output_folder"])
    assert doc["schema"] == CP.SCHEMA and (out / CP.FILE).is_file()
    assert set(doc["runs"]) == {"before", "after-1", "after-2", "after-3", "after-4"}
    assert [c["value"] for c in doc["candidates"]] == SEQ_VALUES
    g = next(x for x in doc["candidates"][2]["goals"] if x["id"] == "ttft-p90")
    assert g["known"] and g["difference"]["value"] < 0            # 64 beats the current 16
    best = doc["best"]
    assert (best["value"], best["is_current"], best["id"]) == (64, False, "v3")
    assert best["goal_id"] == "ttft-p90" and best["sure"] is True
    assert best["front"]["on_front"] == {"XI": True, "XT": True, "IT": True, "XIT": True}
    front = doc["front"]
    assert front["ran"] is True and front["note"] == FR.NOTE
    assert set(front["points"]) == {"current", "v1", "v2", "v3", "v4"}
    assert front["points"]["v3"]["front_score"]["XIT"] == 1.0
    assert front["context"]["*"] == {"lisl": round(math.log(100), 6),
                                     "losl": round(math.log(50), 6)}
    # `blis front` got the first seed's Result of each value, with the context.
    calls = [c for c in w.calls() if c[:1] == ["front"]]
    assert len(calls) == 1 and calls[0][1] == "--context" and len(calls[0]) == 3 + 5
    # The Results were removed after it: only compare.json's numbers stay.
    assert not list(out.rglob("result-seed-*.json"))
    assert FR.NOTE in doc["warnings"] and not LK.lock_path(w.ws).exists()
    # Collect: claims for the current value once and for each value tried.
    inv = {"inv_id": "inv-made-up-9", "exit_code": 0, "cancel_requested_at": None}
    assert ad.classify(inv, record, ctx).state == "completed"
    col = ad.collect(inv, record, ctx)
    ids = {c["id"] for c in col["claims"]}
    assert {"sim-ttft-p90-current", "sim-ttft-p90-v3-after",
            "sim-ttft-p90-v3-difference", "sim-check-level"} <= ids
    for c in col["claims"]:
        assert set(c) == {"id", "metric", "value", "condition", "evidence"}
        assert c["evidence"].startswith("sim/inv-made-up-9/")
    assert col["best"]["value"] == 64 and FR.NOTE in col["notes"]
    assert any(x["text"] == FR.NOTE for x in col["limitations"])
    assert "best for goal ttft-p90: max_num_seqs set to 64" in col["outcome"]["reason"]
    from ascender.investigation.runtime import results
    norm = results.normalize(ad, col, record)
    assert norm.outcome == "other" and norm.claims and FR.NOTE in norm.notes


def test_when_blis_front_refuses_the_sweep_still_picks_its_best(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_BEST", "8")
    monkeypatch.setenv("FAKE_BLIS_FRONT", "refuse")
    ctx, ad, prep, record = _sweep_prep(w, values=[8, 64])
    doc = RUN.run(ctx.prep_dir)
    assert doc["front"]["ran"] is False
    assert "cannot be filled" in doc["front"]["why"] and "exit 1" in doc["front"]["why"]
    assert doc["best"]["value"] == 8 and "front" not in doc["best"]
    col = ad.collect({"inv_id": "i", "exit_code": 0, "cancel_requested_at": None}, record, ctx)
    assert any("`blis front` gave no answer" in x["text"] for x in col["limitations"])


def test_a_garbled_front_report_is_no_answer(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_FRONT", "garble")
    ctx, _ad, _prep, _rec = _sweep_prep(w, values=[8])
    doc = RUN.run(ctx.prep_dir)
    assert doc["front"] == {"ran": False, "why": "`blis front` printed no report",
                            "note": FR.NOTE}


def test_a_value_whose_engine_refuses_mid_run_is_left_out(w, monkeypatch):
    """FAKE_BLIS_BEST=N makes a pool with max_num_seqs N+1000 refuse mid-run."""
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["plan"]["sim_candidates"]["max_num_seqs"]["values"] = [8, 1008]
    q.save(c)
    monkeypatch.setenv("FAKE_BLIS_BEST", "8")
    ctx, _ad, _prep, _rec = _sweep_prep(w, values=[8, 1008])
    doc = RUN.run(ctx.prep_dir)
    assert [x["value"] for x in doc["candidates"]] == [8]
    left = doc["sweep"]["left_out"]
    assert left[0]["value"] == 1008 and "engine refused" in left[0]["why"]
    assert set(doc["front"]["points"]) == {"current", "v1"}


def test_a_failed_before_run_fails_the_sweep(w, monkeypatch):
    ctx, ad, prep, record = _sweep_prep(w, values=[8])
    monkeypatch.setenv("FAKE_BLIS_RUN", "fail")
    with pytest.raises(RUN.RunFailed, match="the before run"):
        RUN.run(ctx.prep_dir)
    err = json.loads((Path(prep.non_material["output_folder"]) / RUN.ERROR_FILE).read_text())
    assert "the before run" in err["why"] and not LK.lock_path(w.ws).exists()
    assert ad.classify({"exit_code": 1, "cancel_requested_at": None}, record,
                       ctx).state == "failed"


def test_a_value_s_run_failing_partway_fails_the_sweep_and_keeps_no_result(w, monkeypatch):
    """The before run and the first value's run finish (each keeps its first
    seed's Result for `blis front`); the second value's run fails at its
    second seed. The sweep fails and leaves none of those Results behind."""
    ctx, ad, prep, record = _sweep_prep(w, values=[8, 36, 64])
    monkeypatch.setenv("FAKE_BLIS_FAIL_AT", "36:2")
    with pytest.raises(RUN.RunFailed, match="the after-2 run: the BLIS run with seed 2 failed"):
        RUN.run(ctx.prep_dir)
    out = Path(prep.non_material["output_folder"])
    err = json.loads((out / RUN.ERROR_FILE).read_text())
    assert err["why"].startswith("the after-2 run") and err["stopped"] is False
    assert not LK.lock_path(w.ws).exists() and not (out / CP.FILE).exists()
    assert (out / "after-1-runs" / "blis-seed-5.log").is_file()      # it finished
    assert (out / "after-2-runs" / "blis-seed-2.log").is_file()
    assert not (out / "after-3-runs").exists()
    assert not list(out.rglob("result-seed-*.json"))
    assert ad.classify({"exit_code": 1, "cancel_requested_at": None}, record,
                       ctx).state == "failed"


def test_a_before_run_the_engine_refuses_keeps_no_result(w, monkeypatch):
    ctx, _ad, prep, _rec = _sweep_prep(w, values=[8])
    monkeypatch.setenv("FAKE_BLIS_RUN", "engine-refusal")
    with pytest.raises(RUN.RunFailed, match="the before run: "):
        RUN.run(ctx.prep_dir)
    out = Path(prep.non_material["output_folder"])
    assert (out / "after-1-runs" / "blis-seed-5.log").is_file()
    assert not list(out.rglob("result-seed-*.json")) and not LK.lock_path(w.ws).exists()


def test_a_cancel_during_blis_front_stops_it_by_its_own_handle(w, monkeypatch):
    """The sweep's stop reaches `blis front` too: the run's handler stops the
    process the Front started, through that handle."""
    import sys
    ctx, _ad, prep, _rec = _sweep_prep(w, values=[8])
    hang = w.tmp / "hang-front.py"
    hang.write_text("import time\ntime.sleep(120)\n")
    popens = Popens()
    started = {}

    def popen(argv, **kw):
        if argv[1:2] == ["front"]:          # stands in for a `blis front` that hangs
            started["front"] = popens([sys.executable, str(hang)], **kw)
            return started["front"]
        return popens(argv, **kw)
    state: dict = {}
    got = {}

    def go():
        try:
            RUN.run(ctx.prep_dir, popen=popen, state=state)
        except RUN.RunFailed as e:
            got["error"] = str(e)
    th = threading.Thread(target=go)
    th.start()
    deadline = time.monotonic() + 60
    while "front" not in started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "front" in started
    state["stopped"] = True
    state["runner"].stop()
    th.join(60)
    assert not th.is_alive() and "stopped" in got["error"]
    assert started["front"].poll() is not None
    assert all(p.poll() is not None for p in popens.procs)
    err = json.loads((Path(prep.non_material["output_folder"]) / RUN.ERROR_FILE).read_text())
    assert err["stopped"] is True and not LK.lock_path(w.ws).exists()


def test_the_single_value_run_is_unchanged(w):
    """A plan that names the value still gets one before/after run, with no
    sweep, front or best value."""
    w.plan([{"setting": "max_num_seqs", "answer": "yes", "value": "64"}])
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    spec = json.loads(prep.files[RUN.RUN_FILE])
    assert "sweep" not in spec and set(spec["flags"]) == {"before", "after"}
    assert FR.NOTE not in prep.material["warnings"]
    doc = RUN.run(ctx.prep_dir)
    assert "sweep" not in doc and "best" not in doc and doc["goals"]
    assert not [c for c in w.calls() if c[:1] == ["front"]]


# --------------------------------------------------------------------------- #
# Move-on names the sweep
# --------------------------------------------------------------------------- #


def test_move_on_s_launch_work_names_the_values_to_try(w):
    from ascender import moving_on
    case = store.LocalWorkQueue(w.ws).get(CASE)
    text = moving_on._sweep_work(case)
    assert "max_num_seqs with no value" in text and "(8, 36, 64, 288)" in text
    assert "`values`" in text and "blis front" in text
    case["plan"]["sim_candidates"]["max_num_seqs"]["values"] = []
    assert moving_on._sweep_work(case) == ""
