"""The waste sweep rule (#406, phase 4: #492): compare.best for a finding
whose goal is the pool's waste.

The value picked is the one that saves most (preemptions) among the values
that keep every judged goal met on every seed. A judged goal is one the
twin meets on every seed of the before run; the others are not tested and
refuse no value. Nothing is picked when no goal can be judged or the saving
can't be counted.

Everything is made up and lives under tmp_path: the workspace, finding,
twin and traffic of tests/test_sim_sweep.py and a fake `blis`
(tests/blis_fakes.py; $FAKE_BLIS_PREEMPT=N gives rows of a pool with
max_num_seqs below N one preemption each). No workspace is read and no real
binary runs.
"""
from __future__ import annotations

import pytest

from ascender import waste
from ascender.cases import store
from ascender.sim import compare as CP, run as RUN
from test_sim_check_run import CASE
from test_sim_sweep import _sweep_prep, w  # noqa: F401  (fixture)


def _goal(gid, before, after, *, target=2.0, op="<", better="lower", known=True):
    g = {"id": gid, "what": f"made-up {gid}", "known": known}
    if not known:
        return dict(g, why="a counter ratio")
    g.update(unit="s", better=better, **CP.side(before, after),
             before_every_seed=CP._every_seed(before, op, target),
             after_every_seed=CP._every_seed(after, op, target))
    return g


def _cand(cid, value, goals, b_pre, a_pre, *, shed=False, effects=()):
    pre = {"known": True, **CP.side(b_pre, a_pre)} if b_pre is not None else \
        {"known": False, "why": "no seed of the run has requests in the windows"}
    return {"id": cid, "value": value, "what": f"x set to {value}", "goals": goals,
            "requests": {"worse": "yes" if shed else None}, "preemptions": pre,
            "side_effects": list(effects)}


CUR = {"value": 16, "words": "x is 16 in the twin"}


def test_the_waste_goal_id_is_the_waste_check_s():
    assert CP.WASTE == waste.GOAL_ID


def test_build_says_whether_a_goal_is_met_on_every_seed_and_counts_preemptions():
    specs = [{"id": "g1", "field": "ttft", "q": 0.5, "unit": "s", "op": "<",
              "target_value": 1.0, "better": "lower"}]
    row = {"arrival_us": 0, "fate": "completed", "ttft_us": 500_000}
    slow = dict(row, ttft_us=1_500_000)
    got = CP.build([[dict(row, preemptions=2)], [dict(row, preemptions=4)]],
                   [[dict(row, preemptions=0)], [dict(slow, preemptions=1)]],
                   specs=specs, t0=0.0, wins=[{"start": 0, "end": 60}])
    g = got["goals"][0]
    assert g["before_every_seed"] == "met" and g["after_every_seed"] == "missed"
    p = got["preemptions"]
    assert p["known"] is True and p["seeds"] == 2
    assert p["before"]["value"] == 3 and p["after"]["value"] == 0.5
    assert (p["difference"]["low"], p["difference"]["high"]) == (-3, -2)
    # No requests in the windows: not known, with why.
    none = CP.build([[]], [[]], specs=specs, t0=0.0, wins=[{"start": 0, "end": 60}])
    assert none["preemptions"]["known"] is False
    assert "no seed of the run has requests" in none["preemptions"]["why"]

def _blis_rows(*counts):
    # As BLIS v0.26.0 writes them: a count of 0 is left out of the row.
    row = {"arrival_us": 0, "fate": "completed", "ttft_us": 500_000}
    return [dict(row, preemptions=n) if n else dict(row) for n in counts]

@pytest.mark.parametrize("before, after, diff, value", [
    ([(5, 0), (5, 0)], [(0, 0), (0, 0)], (-5, -5, -5), 64),    # all gone: the best result
    ([(5, 0), (5, 0)], [(0, 0), (4, 0)], (-3, -5, -1), 64),    # gone on one seed only
    ([(0, 0), (0, 0)], [(3, 0), (3, 0)], (3, 3, 3), 16),       # none before, some after
    ([(0, 0), (0, 0)], [(0, 0), (0, 0)], (0, 0, 0), 16),       # none at all
])
def test_a_row_with_no_preemptions_field_counts_as_zero(before, after, diff, value):
    specs = [{"id": "g1", "field": "ttft", "q": 0.5, "unit": "s", "op": "<",
              "target_value": 1.0, "better": "lower"}]
    got = CP.build([_blis_rows(*s) for s in before], [_blis_rows(*s) for s in after],
                   specs=specs, t0=0.0, wins=[{"start": 0, "end": 60}])
    p = got["preemptions"]
    assert p["known"] is True and p["difference"]["seeds"] == 2
    assert tuple(p["difference"][k] for k in ("value", "low", "high")) == diff
    best = CP.best(CP.WASTE, CUR, [dict(got, id="v1", value=64, what="x set to 64")])
    assert best["value"] == value and best["is_current"] is (value == 16)


def test_a_waste_sweep_keeps_a_value_that_leaves_a_goal_a_little_worse_but_met():
    # v1 makes g1 a little worse but met on every seed and saves 3 preemptions;
    # v2 saves more but misses g1 on one seed.
    v1 = _cand("v1", 8, [_goal("g1", [1.0, 1.1], [1.5, 1.6])], [5, 5], [2, 2],
               effects=["goal g1 gets worse"])
    v2 = _cand("v2", 64, [_goal("g1", [1.0, 1.1], [1.0, 2.5])], [5, 5], [0, 0])
    got = CP.best(CP.WASTE, CUR, [v1, v2])
    assert (got["value"], got["is_current"], got["id"]) == (8, False, "v1")
    assert got["saving"] == 3 and got["sure"] is True
    assert got["side_effects"] == ["goal g1 gets worse"]
    assert got["left_out"] == [{"id": "v2", "value": 64, "why": (
        "goal g1 is not met on every seed after it (missed on a seed, or a seed has no "
        "value)")}]
    assert got["judged"] == ["g1"] and got["not_tested"] == []
    assert "Safe for the goals tested (g1)" in got["words"]
    assert "safe to remove" not in got["words"].lower()


def test_a_goal_missed_in_the_before_run_is_not_tested_and_refuses_no_value():
    goals = [_goal("g1", [1.0, 1.0], [1.2, 1.2]),
             _goal("g2", [1.0, 3.0], [5.0, 5.0]),          # missed on a seed before
             _goal("g3", [], [], known=False)]
    got = CP.best(CP.WASTE, CUR, [_cand("v1", 8, goals, [4, 4], [1, 1])])
    assert got["value"] == 8 and got["judged"] == ["g1"]
    nt = {x["id"]: x["why"] for x in got["not_tested"]}
    assert nt["g2"] == CP.MISSED_BEFORE and nt["g3"] == "a counter ratio"
    assert "not tested: goal g2" in got["words"] and "goal g3 (a counter ratio)" in got["words"]


def test_with_no_judged_goal_nothing_is_said_about_safety():
    goals = [_goal("g2", [3.0, 3.0], [1.0, 1.0])]
    got = CP.best(CP.WASTE, CUR, [_cand("v1", 8, goals, [4, 4], [1, 1])])
    assert got["value"] is None and got["judged"] == []
    assert "nothing can be said about whether a value is safe" in got["why"]


def test_when_the_saving_can_t_be_counted_nothing_is_picked():
    # v1 is much faster, but the fastest value is never a stand-in for a saving.
    got = CP.best(CP.WASTE, CUR, [_cand("v1", 8, [_goal("g1", [1.0], [0.1])], None, None)])
    assert got["value"] is None and got["is_current"] is None
    assert got["why"].startswith("the saving can't be counted: no seed of the run")
    assert "the fastest value is not a stand-in" in got["why"]


def test_a_waste_sweep_keeps_the_current_value_when_nothing_saves():
    got = CP.best(CP.WASTE, CUR, [_cand("v1", 8, [_goal("g1", [1.0], [1.0])], [2], [2]),
                                  _cand("v2", 64, [_goal("g1", [1.0], [1.0])], [2], [3])])
    assert got["is_current"] is True and got["value"] == 16 and got["sure"] is None
    assert got["words"].startswith("keep the current value (x is 16 in the twin)")


def test_a_waste_sweep_leaves_out_a_value_after_which_fewer_requests_complete():
    got = CP.best(CP.WASTE, CUR, [
        _cand("v1", 8, [_goal("g1", [1.0], [1.0])], [5], [0], shed=True),
        _cand("v2", 64, [_goal("g1", [1.0], [1.0])], [5], [4])])
    assert got["value"] == 64 and got["left_out"][0]["value"] == 8
    every = CP.best(CP.WASTE, CUR, [
        _cand("v1", 8, [_goal("g1", [1.0], [3.0])], [5], [0])])
    assert every["value"] is None and "none is safe for the goals tested" in every["why"]


def test_a_non_waste_goal_still_picks_by_its_median():
    v1 = _cand("v1", 8, [_goal("g1", [1.0], [0.5])], None, None)
    assert CP.best("g1", CUR, [v1])["value"] == 8


# --------------------------------------------------------------------------- #
# A waste finding's sweep, through the run
# --------------------------------------------------------------------------- #


@pytest.fixture
def ww(w):  # noqa: F811
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["goal"] = {"goal_id": CP.WASTE, "priority": 1, "why": "made up"}
    q.save(c)
    return w


def test_a_waste_finding_s_sweep_picks_the_value_that_saves_most(ww, monkeypatch):
    # Rows of a pool with max_num_seqs below 50 are preempted once each: the
    # current 16 and 8 are; 64 is not. TTFT grows with |max_num_seqs - 16|, so
    # 64 makes ttft-p90 a little worse, still met.
    monkeypatch.setenv("FAKE_BLIS_PREEMPT", "50")
    monkeypatch.setenv("FAKE_BLIS_BEST", "16")
    ctx, ad, _prep, record = _sweep_prep(ww, values=[8, 64])
    doc = RUN.run(ctx.prep_dir)
    best = doc["best"]
    assert best["goal_id"] == CP.WASTE and (best["value"], best["id"]) == (64, "v2")
    assert best["judged"] == ["ttft-p90"] and best["saving"] > 0 and best["sure"] is True
    assert [x["id"] for x in best["not_tested"]] == ["hit-rate"]
    assert any("ttft-p90" in e for e in best["side_effects"])
    col = ad.collect({"inv_id": "i", "exit_code": 0, "cancel_requested_at": None}, record, ctx)
    assert "best for goal waste: max_num_seqs set to 64" in col["outcome"]["reason"]
    assert "Safe for the goals tested (ttft-p90)" in col["outcome"]["reason"]


def test_a_waste_finding_s_sweep_with_no_preemptions_keeps_the_current_value(ww):
    # No row has the field: nothing was preempted, before or after.
    ctx, ad, _prep, record = _sweep_prep(ww, values=[8, 64])
    doc = RUN.run(ctx.prep_dir)
    assert doc["best"]["is_current"] is True and doc["best"]["value"] == 16
    col = ad.collect({"inv_id": "i", "exit_code": 0, "cancel_requested_at": None}, record, ctx)
    assert "keep the current value" in col["outcome"]["reason"]
