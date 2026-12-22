"""The run's paths no other test reaches (ascender/sim/run.py, issue #209).

The refusals and failures of a load run, a stop before BLIS starts, a run
folder that is not a run, a sweep that finds the lock held, `blis front`'s
early "no answer" cases, and what `main` prints for each kind of run.

Everything is made up and lives under tmp_path: the workspace, finding,
twin and fake `blis` of tests/test_sim_run.py and tests/test_sim_capacity.py.
No workspace is read and no real binary runs. Every process a test starts
ends on its own or is stopped through its own handle.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ascender.cases import store
from ascender.sim import (blisrun as BR, candidates as CA, compare as CP, lock as LK,
                          run as RUN)
from blis_fakes import FIELDS
from test_sim_capacity import LOADS, lw  # noqa: F401  (fixture)
from test_sim_check_run import CASE
from test_sim_run import _ctx, _prepare, _request, w  # noqa: F401  (fixture)

SEQS = next(f for f in FIELDS if f["name"] == "max_num_seqs")


def _out(prep) -> Path:
    return Path(prep.non_material["output_folder"])


def _error(prep) -> dict:
    return json.loads((_out(prep) / RUN.ERROR_FILE).read_text())


# --------------------------------------------------------------------------- #
# A before/after run
# --------------------------------------------------------------------------- #


def test_a_run_stopped_before_blis_starts_starts_none_and_says_so(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    calls = len(w.calls())
    with pytest.raises(RUN.RunFailed, match="stopped before it started BLIS"):
        RUN.run(ctx.prep_dir, state={"stopped": True})
    assert len(w.calls()) == calls                   # no BLIS process was started
    err = _error(prep)
    assert err["stopped"] is True and err["why"].startswith("stopped by a cancel")
    assert not LK.lock_path(w.ws).exists()


def test_a_run_file_of_another_schema_is_not_a_run(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    path = ctx.prep_dir / RUN.RUN_FILE
    spec = json.loads(path.read_text())
    spec["schema"] = "made-up/9"
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="is not a blis-run/1 file"):
        RUN.run(ctx.prep_dir)
    assert not _out(prep).exists()                   # nothing was written


def test_an_engine_refusal_in_the_before_run_fails_the_run(w, monkeypatch):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    monkeypatch.setenv("FAKE_BLIS_RUN", "engine-refusal")
    with pytest.raises(RUN.RunFailed, match="^the before run: "):
        RUN.run(ctx.prep_dir)
    assert _error(prep)["why"].startswith("the before run: ")
    assert not (_out(prep) / CP.FILE).exists() and not LK.lock_path(w.ws).exists()


def test_a_run_with_no_check_to_copy_still_compares(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    (ctx.prep_dir / RUN.CHECK_COPY).unlink()
    doc = RUN.run(ctx.prep_dir)
    assert doc["goals"] and (_out(prep) / CP.FILE).is_file()
    assert not (_out(prep) / RUN.CHECK_COPY).exists()


def test_main_prints_a_before_after_run_s_counts(w, capsys):
    ctx = _ctx(w)
    _prepare(w, ctx)
    assert RUN.main([str(ctx.prep_dir)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got) == {"compared", "goals", "side_effects"}
    assert got["compared"] is True and got["goals"] == 2


# --------------------------------------------------------------------------- #
# A sweep
# --------------------------------------------------------------------------- #


def _sweep_plan(w):
    """The finding's plan as tests/test_sim_sweep.py's fixture sets it: a yes
    for max_num_seqs with no value, and its candidate values."""
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["goal"] = {"goal_id": "ttft-p90", "priority": 1, "why": "made up"}
    c["plan"] = {"fields": {"rung": 2, "sim_check": [{"setting": "max_num_seqs",
                                                      "answer": "yes"}]},
                 "sim_candidates": {"max_num_seqs": CA.pick("max_num_seqs",
                                                            SEQS["value_classes"])}}
    q.save(c)


def _sweep_prep(w, values):
    _sweep_plan(w)
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx, _request(w, {"setting": "max_num_seqs",
                                                    "values": values}))
    return ctx, prep


def test_a_held_lock_stops_a_sweep_and_says_so(w):
    ctx, prep = _sweep_prep(w, [8])
    calls = len(w.calls())
    with LK.hold(w.ws, "the check of made-up-7"):
        with pytest.raises(RUN.RunFailed, match="the check of made-up-7"):
            RUN.run(ctx.prep_dir)
    assert len(w.calls()) == calls
    assert "one BLIS run at a time" in _error(prep)["why"]


def test_main_prints_a_sweep_s_candidates_best_and_front(w, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_BLIS_BEST", "8")
    ctx, _prep = _sweep_prep(w, [8, 64])
    assert RUN.main([str(ctx.prep_dir)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got) == {"compared", "candidates", "best", "front", "side_effects"}
    assert (got["candidates"], got["best"], got["front"]) == (2, 8, True)


# --------------------------------------------------------------------------- #
# `blis front`: the cases where it gives no answer before it starts
# --------------------------------------------------------------------------- #


def _seed(tmp_path: Path, name: str, doc) -> BR.SeedRun:
    p = tmp_path / f"{name}.json"
    p.write_text(json.dumps(doc) if doc is not None else "")
    return BR.SeedRun(seed=1, argv=[], result=p,
                      rows=[{"prompt_tokens": 100, "output_tokens": 50}])


def _front(tmp_path, runs, state=None, popen=None):
    spec = {"binary": str(tmp_path / "no-blis"), "sweep": {}}
    ids = {d: ("current" if d == RUN.BEFORE else f"v-{d}") for d in runs}
    return RUN._front(spec, tmp_path, runs, ids, state if state is not None else {}, popen)


def test_front_with_a_first_seed_result_not_kept_gives_no_answer(tmp_path):
    before = BR.SeedRun(seed=1, argv=[], result=None)
    got = _front(tmp_path, {RUN.BEFORE: [before]})
    assert got == {"ran": False, "why": "the Result of current's first seed was not kept"}
    gone = BR.SeedRun(seed=1, argv=[], result=tmp_path / "gone.json")
    got = _front(tmp_path, {RUN.BEFORE: [gone]})
    assert got["ran"] is False and "was not kept" in got["why"]


def test_front_with_a_result_that_has_no_name_gives_no_answer(tmp_path):
    runs = {RUN.BEFORE: [_seed(tmp_path, "before", {"kind": "Result"})]}
    got = _front(tmp_path, runs)
    assert got == {"ran": False, "why": "the Result of current's first seed has no name"}
    assert not (tmp_path / "before.json").exists()     # the Result was removed after


def test_front_with_two_results_of_one_name_gives_no_answer(tmp_path):
    runs = {RUN.BEFORE: [_seed(tmp_path, "before", {"name": "made-up.-s1"})],
            "after-1": [_seed(tmp_path, "after-1", {"name": "made-up.-s1"})]}
    got = _front(tmp_path, runs)
    assert got["ran"] is False and "two points' Results have one name (made-up.-s1)" in got["why"]
    assert not list(tmp_path.glob("*.json"))


def test_a_stop_before_front_starts_it_not_and_fails(tmp_path):
    runs = {RUN.BEFORE: [_seed(tmp_path, "before", {"name": "made-up-a.-s1"})],
            "after-1": [_seed(tmp_path, "after-1", {"name": "made-up-b.-s1"})]}
    state, started = {"stopped": True}, []
    with pytest.raises(RUN.RunFailed, match="stopped before `blis front`"):
        _front(tmp_path, runs, state, popen=lambda *a, **kw: started.append(a))
    assert started == [] and not list(tmp_path.glob("*.json"))


# --------------------------------------------------------------------------- #
# A load run
# --------------------------------------------------------------------------- #


def _load_prep(lw):
    ctx = _ctx(lw)
    _ad, prep, _rec = _prepare(lw, ctx, _request(lw, LOADS))
    return ctx, prep


def test_a_held_lock_stops_a_load_run_and_says_so(lw):
    ctx, prep = _load_prep(lw)
    calls = len(lw.calls())
    with LK.hold(lw.ws, "the check of made-up-8"):
        with pytest.raises(RUN.RunFailed, match="the check of made-up-8"):
            RUN.run(ctx.prep_dir)
    assert len(lw.calls()) == calls
    assert "one BLIS run at a time" in _error(prep)["why"]


def test_a_failed_blis_run_fails_a_load_run(lw, monkeypatch):
    ctx, prep = _load_prep(lw)
    monkeypatch.setenv("FAKE_BLIS_RUN", "fail")
    with pytest.raises(RUN.RunFailed, match="^the before run"):
        RUN.run(ctx.prep_dir)
    err = _error(prep)
    assert err["why"].startswith("the before run") and err["stopped"] is False
    assert not (_out(prep) / CP.FILE).exists() and not LK.lock_path(lw.ws).exists()


def test_a_load_run_stopped_before_blis_starts_says_it_was_a_cancel(lw):
    ctx, prep = _load_prep(lw)
    with pytest.raises(RUN.RunFailed, match="stopped before it started BLIS"):
        RUN.run(ctx.prep_dir, state={"stopped": True})
    err = _error(prep)
    assert err["stopped"] is True and err["why"].startswith("stopped by a cancel")


def test_an_engine_refusal_in_a_load_run_s_before_run_fails_it(lw, monkeypatch):
    ctx, prep = _load_prep(lw)
    monkeypatch.setenv("FAKE_BLIS_RUN", "engine-refusal")
    with pytest.raises(RUN.RunFailed, match="^the before run: "):
        RUN.run(ctx.prep_dir)
    assert _error(prep)["why"].startswith("the before run: ")
    assert not (_out(prep) / CP.FILE).exists()


def test_a_load_whose_engine_refuses_mid_run_is_left_out(lw, monkeypatch):
    """FAKE_BLIS_BEST=N makes a pool with max_num_seqs N+1000 refuse mid-run;
    only the second load's twin is given that value."""
    ctx, _prep = _load_prep(lw)
    scen = ctx.prep_dir / "after-2" / "scenario.yaml"
    assert "max_num_seqs: 16" in scen.read_text()
    scen.write_text(scen.read_text().replace("max_num_seqs: 16", "max_num_seqs: 1016"))
    monkeypatch.setenv("FAKE_BLIS_BEST", "16")
    doc = RUN.run(ctx.prep_dir)
    assert [c["value"] for c in doc["candidates"]] == [1.2, 2]
    left = doc["load"]["left_out"]
    assert [x["value"] for x in left] == [1.5]
    assert left[0]["why"].startswith("an engine refused part of the twin in its run: ")
    # The twin can't tell at x1.5, so x2 is not the sure first limit.
    lim = doc["limit"]
    assert lim["k"] == 2 and lim["sure"] is False and lim["unsure"][0]["k"] == 1.5
    assert lim["words"].startswith("the limit is at load x2 or lower: ")


def test_main_prints_a_load_run_s_loads_and_limit(lw, capsys):
    ctx, _prep = _load_prep(lw)
    assert RUN.main([str(ctx.prep_dir)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got) == {"compared", "loads", "limit", "side_effects"}
    assert (got["compared"], got["loads"], got["limit"]) == (True, 3, 1.5)
