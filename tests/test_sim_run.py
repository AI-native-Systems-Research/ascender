"""The before/after run on a finding's pool twin (issue #209, phase 5).

ascender/sim/lock.py (one BLIS run at a time), change.py (the after-twin),
cost.py (Ascender's own estimate), compare.py (every goal before and
after), run.py (`python -m ascender.sim.run PREP`) and the `blis` runtime
adapter (ascender/investigation/runtime/adapters/blis.py).

Everything is made up and lives under tmp_path: the workspace, finding,
twin, traffic and day of tests/test_sim_check_run.py (pool `pool-a`), with
a twin whose scenario has a Deployment, and a fake `blis`
(tests/blis_fakes.py). No workspace is read and no real binary runs. Every
process a test starts is stopped through its own handle.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from ascender.investigation.runtime import adapters as A
from ascender.investigation.runtime.adapters.base import AdapterContext
from ascender.investigation.runtime.adapters.blis import BlisAdapter
from ascender.investigation.runtime.preparation import PrepareError
from ascender.sim import (change as CH, check as CK, compare as CP, cost as CO, lock as LK,
                          run as RUN, twin as T)
from blis_fakes import FIELDS, write_facts
from test_sim_check_run import CASE, DAY, Popens, Ws

SCENARIO = """\
# A made-up pool twin.
kind: Scenario
cluster: {nodes: 1}
router: {endpoint_picker_config: router.yaml}
---
kind: Deployment
pools:
- role: colocated
  nodes: 1
  parallel: {tp: 2}
  engine: {max_num_seqs: 16}
"""
GOALS = {"pools": {"pool-a": {"goals": [
    {"id": "ttft-p90", "what": "TTFT p90", "target": "< 2 s",
     "metric": "vllm:time_to_first_token_seconds (role colocated) p90"},
    {"id": "hit-rate", "what": "cache hits", "target": "> 0.5",
     "metric": "llm_d_epp_hits_total / llm_d_epp_lookups_total"},
]}}}


class World(Ws):
    """Ws, with a twin whose scenario has a Deployment (a change needs
    one), BLIS's made-up field list, the pool's goals, and a passed check."""

    def make_twin(self, servers):
        from blis_fakes import make_twin
        make_twin(self.twin, scenario=SCENARIO, flags={"--num-instances": 2})
        (self.twin / T.RECORD).write_text(json.dumps({
            "schema": T.SCHEMA, "case_id": CASE, "pool_id": "pool-a", "day": DAY,
            "config_day": DAY, "servers": servers, "gpus_per_node": {"value": 8},
            "check": {"valid": True}}))

    def ready(self, monkeypatch):
        monkeypatch.setenv("ASCENDER_BLIS_FACTS", str(write_facts(self.tmp / "facts.json")))
        (self.ws / "objective.yaml").write_text(yaml.safe_dump(GOALS))
        self.measured()
        self.tolerance({"level": 100.0, "shape": -1.0})
        assert self.run()["doc"]["outcome"] == "passed"
        return self


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch).ready(monkeypatch)


def _files(twin: Path) -> dict[str, str]:
    return {n: (twin / n).read_text() for n in (T.SCENARIO, "router.yaml", T.FLAGS)}


def _facts():
    from blis_fakes import facts_doc
    return facts_doc()


# --------------------------------------------------------------------------- #
# The lock: one BLIS run at a time
# --------------------------------------------------------------------------- #


def test_the_lock_is_held_by_one_run_and_removed_after(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    assert LK.holder(ws) is None
    with LK.hold(ws, "the check of made-up-1") as rec:
        held = LK.holder(ws)
        assert held is not None and held["pid"] == rec["pid"]
        assert "the check of made-up-1" in LK.words(held)
        with pytest.raises(LK.Busy, match="one BLIS run at a time"):
            with LK.hold(ws, "another run"):
                pass
    assert not LK.lock_path(ws).exists() and LK.holder(ws) is None


def test_a_lock_left_by_a_process_that_is_gone_is_cleared(tmp_path):
    ws = tmp_path / "ws"
    p = LK.lock_path(ws)
    p.parent.mkdir(parents=True)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(30)
    p.write_text(json.dumps({"pid": child.pid, "start": "made-up start", "what": "old run",
                             "at": "2026-01-10T00:00:00Z"}))
    assert LK.holder(ws) is None                 # gone, so not held
    with LK.hold(ws, "a new run") as rec:
        assert LK.holder(ws)["pid"] == rec["pid"]
    # The lock of a live process with another start time: its ID was used again.
    import os
    p.write_text(json.dumps({"pid": os.getpid(), "start": "not this start", "what": "x"}))
    assert LK.holder(ws) is None


def test_a_half_written_lock_counts_as_held(tmp_path):
    p = LK.lock_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text("{")
    assert LK.holder(tmp_path)["what"] == "a BLIS run that is starting"
    with pytest.raises(LK.Busy):
        with LK.hold(tmp_path, "a run"):
            pass


def test_the_check_takes_the_lock_and_refuses_while_another_run_holds_it(w):
    with LK.hold(w.ws, "the before/after run of made-up-2"):
        with pytest.raises(CK.CheckError, match="the before/after run of made-up-2"):
            w.run()
    assert not LK.lock_path(w.ws).exists()


# --------------------------------------------------------------------------- #
# The after-twin
# --------------------------------------------------------------------------- #


def test_a_vllm_setting_goes_in_the_engine_block(w):
    before = _files(w.twin)
    rec = json.loads((w.twin / T.RECORD).read_text())
    after, what = CH.apply(before, {"setting": "max_num_seqs", "value": "64"},
                           facts=_facts(), record=rec)
    dep = list(yaml.safe_load_all(after[T.SCENARIO]))[1]
    assert dep["pools"][0]["engine"]["max_num_seqs"] == 64
    assert after[T.SCENARIO].startswith("# A made-up pool twin.")
    assert after[T.FLAGS] == before[T.FLAGS] and after["router.yaml"] == before["router.yaml"]
    assert what["kind"] == "vllm" and what["value"] == 64
    assert what["what"] == "max_num_seqs set to 64 in the engine block of the colocated servers"


def test_a_flag_setting_goes_in_flags_json_and_takes_no_role(w):
    rec = json.loads((w.twin / T.RECORD).read_text())
    after, what = CH.apply(_files(w.twin), {"setting": "api_server_count", "value": 4},
                           facts=_facts(), record=rec)
    assert json.loads(after[T.FLAGS])["--api-server-count"] == 4
    with pytest.raises(CH.ChangeError, match="takes no role"):
        CH.apply(_files(w.twin), {"setting": "api_server_count", "value": 4,
                                  "role": "colocated"}, facts=_facts(), record=rec)


def test_a_server_count_changes_the_instances_and_counts_the_nodes_again(w):
    rec = json.loads((w.twin / T.RECORD).read_text())
    after, what = CH.apply(_files(w.twin), {"setting": "replicas", "value": "8"},
                           facts=_facts(), record=rec)
    assert json.loads(after[T.FLAGS])["--num-instances"] == 8
    docs = list(yaml.safe_load_all(after[T.SCENARIO]))
    assert docs[1]["pools"][0]["nodes"] == 2 and docs[0]["cluster"]["nodes"] == 2   # 8 x 2 / 8
    assert what == {"kind": "server-count", "setting": "replicas", "flag": "--num-instances",
                    "value": 8, "role": None, "what": "--num-instances set to 8"}
    with pytest.raises(CH.ChangeError, match="no prefill/decode split"):
        CH.apply(_files(w.twin), {"setting": "prefill replicas", "value": 2},
                 facts=_facts(), record=rec)


@pytest.mark.parametrize("change,words", [
    ({"setting": "made_up_unmodelled", "value": 1}, "does not model"),
    ({"setting": "max_num_seqs"}, "gives no value"),
    ({"setting": "max_num_seqs=8", "value": 8}, "apart"),
    ({"setting": "no_such_thing_at_all", "value": 1}, "can't take it"),
    ({"setting": "max_num_seqs", "value": 8, "role": "decode"}, "no decode servers"),
], ids=["not-modelled", "no-value", "name=value", "unknown", "no-such-role"])
def test_a_change_the_twin_can_t_take_is_refused(w, change, words):
    rec = json.loads((w.twin / T.RECORD).read_text())
    with pytest.raises(CH.ChangeError, match=words):
        CH.apply(_files(w.twin), change, facts=_facts(), record=rec)


def test_a_router_setting_goes_in_the_router_file(w):
    rec = json.loads((w.twin / T.RECORD).read_text())
    after, what = CH.apply(_files(w.twin), {"setting": "made-up-scorer.threshold",
                                            "value": "9"}, facts=_facts(), record=rec)
    cfg = yaml.safe_load(after["router.yaml"])
    assert cfg["plugins"][0]["parameters"]["threshold"] == 9
    assert what["kind"] == "router" and what["file"] == "router.yaml"


# --------------------------------------------------------------------------- #
# The cost Ascender computes
# --------------------------------------------------------------------------- #


def test_the_cost_is_computed_from_the_requests_seeds_and_speed():
    est = CO.estimate(requests=600, seeds=5, speed=100.0)
    # 600 x 5 x 2 / 100 = 60 s = 1 minute
    assert est["computed"] is True and est["cpu_minutes"] == 1.0
    assert est["hours"] == round(1 / 60, 4) and est["dollars"] == 0
    assert est["text"].startswith("about 1 CPU minutes")
    from ascender import guide
    assert guide.parse_estimate(est) == {"text": est["text"], "hours": est["hours"],
                                         "dollars": 0}


def test_with_no_speed_the_cost_is_not_known_and_says_why():
    from ascender import guide
    est = CO.estimate(requests=600, seeds=5, speed=None)
    assert est["text"] is None and est["hours"] == guide.NOT_KNOWN and est["why_not"]
    assert CO.text(est) == est["why_not"] and CO.text(None) == "none computed"
    assert guide.parse_estimate(est)["text"] is None


# --------------------------------------------------------------------------- #
# Before and after on every goal
# --------------------------------------------------------------------------- #


def _rows(ttfts_ms, t=10.0):
    return [{"arrival_us": int(t * 1e6) + i, "ttft_us": v * 1000, "tpot_us": 20000,
             "e2e_us": v * 1000 + 50000, "scheduling_delay_us": 0}
            for i, v in enumerate(ttfts_ms)]


def test_goal_specs_say_which_goals_the_simulator_can_read():
    specs = CP.goal_specs(GOALS, "pool-a")
    ttft, hit = specs
    assert (ttft["field"], ttft["q"], ttft["better"], ttft["unit"]) == ("ttft", 0.9, "lower", "s")
    assert "counter ratio" in hit["why"] and "field" not in hit
    assert CP.goal_specs(None, "pool-a") == []


def test_a_goal_that_gets_worse_is_a_side_effect():
    specs = CP.goal_specs(GOALS, "pool-a")
    wins = [{"start": 0.0, "end": 100.0}]
    before = [_rows([100, 110, 120]), _rows([101, 111, 121])]
    after = [_rows([300, 310, 320]), _rows([90, 112, 400])]
    got = CP.build(before, after, specs=specs, t0=0.0, wins=wins)
    g = got["goals"][0]
    assert g["known"] and g["worse"] in ("yes", "maybe")
    assert g["before"]["seeds"] == 2 and g["difference"]["low"] <= g["difference"]["high"]
    assert got["side_effects"] and got["side_effects"][0].startswith("goal ttft-p90 (TTFT p90) "
                                                                     "gets worse")
    assert got["goals"][1] == {"id": "hit-rate", "what": "cache hits",
                               "metric": GOALS["pools"]["pool-a"]["goals"][1]["metric"],
                               "target": "> 0.5", "known": False,
                               "why": specs[1]["why"]}
    better = CP.build(after, before, specs=specs, t0=0.0, wins=wins)
    assert better["side_effects"] == [] and better["goals"][0]["worse"] is None
    assert set(got["measures"]) == {m for m, _f, _q in CP.MEASURES}


def test_requests_outside_the_problem_s_windows_are_left_out():
    rows = _rows([100]) + _rows([900], t=500.0)
    assert len(CP.in_windows(rows, t0=0.0, wins=[{"start": 0, "end": 100}])) == 1


# --------------------------------------------------------------------------- #
# The adapter and the run
# --------------------------------------------------------------------------- #


def _ctx(w, name="prep-made-up-1"):
    runs = w.tmp / "runs"
    runs.mkdir(exist_ok=True)
    return AdapterContext(target=w.tmp, runs_dir=runs,
                          prep_dir=runs / ".runtime" / "prepared" / name, env={})


def _request(w, change=None, **sem):
    return {"body": {"capability": "blis", "locks": {}, "limits": {},
                     "semantics": {"case": CASE, "workspace": str(w.ws),
                                   "change": change or {"setting": "max_num_seqs",
                                                        "value": 64}, **sem}}}


def _adapter(w):
    return BlisAdapter(binary_probe=lambda ctx: w.binary, cancel_grace=1.0)


def _prepare(w, ctx, req=None):
    ad = _adapter(w)
    req = req or _request(w)
    assert ad.validate(req, ctx) == []
    prep = ad.prepare(req, ctx)
    for rel, body in prep.files.items():
        p = ctx.prep_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
    record = {"argv": prep.argv, "cwd": prep.cwd, "env_set": prep.env_set,
              "native_run_id": prep.native_run_id, "non_material": prep.non_material,
              "material": {"adapter_material": prep.material,
                           "request": req["body"]}}
    return ad, prep, record


def test_the_adapter_is_registered_as_blis():
    assert isinstance(A.get("blis"), BlisAdapter)
    from ascender.investigation.runtime import contracts
    assert "blis" in contracts.CAPABILITIES


def test_validate_names_every_missing_part(w, tmp_path):
    ad = _adapter(w)
    ctx = _ctx(w)
    bad = ad.validate({"body": {"semantics": {"change": {"setting": "x", "value": [1],
                                                         "odd": 1}}}}, ctx)
    text = "\n".join(bad)
    for words in ("semantics.case: required", "unknown keys ['odd']",
                  "semantics.change.value: required", "semantics.workspace: required"):
        assert words in text
    (w.twin / CK.CHECK).unlink()
    assert any("the twin's check: no check.json" in p for p in ad.validate(_request(w), ctx))


def test_a_check_that_did_not_pass_stops_the_run(w):
    w.tolerance({"level": 0.0, "shape": 1.0})
    assert w.run()["doc"]["outcome"] == "failed"
    probs = _adapter(w).validate(_request(w), _ctx(w))
    assert any("did not pass" in p and "no what-if answer" in p for p in probs)


def test_a_held_lock_stops_validate(w):
    with LK.hold(w.ws, "the check of made-up-3"):
        probs = _adapter(w).validate(_request(w), _ctx(w))
    assert any("holds the workspace's lock" in p for p in probs)


def test_prepare_writes_both_twins_and_computes_the_cost(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    spec = json.loads(prep.files[RUN.RUN_FILE])
    assert spec["seeds"] == [1, 2, 3, 4, 5] and spec["case_id"] == CASE
    assert spec["change"]["what"].startswith("max_num_seqs set to 64")
    assert spec["windows"] and spec["goals"][0]["id"] == "ttft-p90"
    est = prep.material["cost_estimate"]
    assert est["computed"] is True and est["dollars"] == 0 and est["cpu_minutes"] > 0
    assert prep.files["before/scenario.yaml"] != prep.files["after/scenario.yaml"]
    assert prep.files["before/traffic.yaml"] == prep.files["after/traffic.yaml"]
    assert prep.argv[1:] == ["-m", "ascender.sim.run", str(ctx.prep_dir)]
    assert {lim["name"] for lim in prep.limits} == {"seeds", "seed_timeout_s",
                                                   "blis_processes_at_once"}
    assert prep.non_material["workspace"] == str(w.ws)


def test_prepare_refuses_a_change_that_changes_nothing_or_blis_refuses(w):
    ctx = _ctx(w)
    ad = _adapter(w)
    with pytest.raises(PrepareError, match="leaves the twin as it is"):
        ad.prepare(_request(w, {"setting": "max_num_seqs", "value": 16}), ctx)
    with pytest.raises(PrepareError, match="refuses the twin"):
        ad.prepare(_request(w, {"setting": "made-up-scorer.threshold", "value": "refuse-me"}),
                   ctx)


def test_a_value_blis_was_not_tested_on_is_a_warning_in_the_run(w):
    _ad, prep, _rec = _prepare(w, _ctx(w), _request(w, {"setting": "max_num_seqs",
                                                        "value": 4}))
    assert prep.material["warnings"] and "less sure" in prep.material["warnings"][0]


def test_the_run_compares_every_goal_and_collect_cites_its_files(w):
    ctx = _ctx(w)
    ad, prep, record = _prepare(w, ctx)
    doc = RUN.run(ctx.prep_dir)
    out = Path(prep.non_material["output_folder"])
    assert (out / CP.FILE).is_file() and (out / RUN.CHECK_COPY).is_file()
    assert doc["schema"] == CP.SCHEMA and doc["seeds"] == [1, 2, 3, 4, 5]
    assert len(doc["runs"]["before"]) == len(doc["runs"]["after"]) == 5
    ttft = doc["goals"][0]
    assert ttft["known"] and ttft["before"]["value"] is not None
    assert doc["goals"][1]["known"] is False and doc["cost_estimate"]["computed"]
    assert not LK.lock_path(w.ws).exists()
    inv = {"inv_id": "inv-made-up-1", "exit_code": 0, "cancel_requested_at": None}
    ns = ad.classify(inv, record, ctx)
    assert (ns.state, ns.native_stop_reason) == ("completed", "compared")
    col = ad.collect(inv, record, ctx)
    assert col["state"] == "collected" and col["spend"]["reported_usd"] == 0.0
    copy = w.study / "sim" / "inv-made-up-1"
    assert (copy / CP.FILE).is_file() and (copy / RUN.CHECK_COPY).is_file()
    ids = {c["id"]: c for c in col["claims"]}
    assert {"sim-ttft-p90-before", "sim-ttft-p90-after", "sim-ttft-p90-difference",
            "sim-check-level"} <= set(ids)
    assert ids["sim-ttft-p90-before"]["evidence"] == "sim/inv-made-up-1/compare.json"
    assert ids["sim-check-level"]["evidence"] == "sim/inv-made-up-1/check.json"
    assert all("measured (sim)" in c["condition"] for c in col["claims"])
    for c in col["claims"]:
        assert set(c) == {"id", "metric", "value", "condition", "evidence"}
    assert any("hit-rate" in n for n in col["not_known"])
    from ascender.investigation.runtime import results
    norm = results.normalize(ad, col, record)
    assert norm.outcome == "other" and norm.claims


def test_a_run_never_writes_into_an_old_output_folder(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    Path(prep.non_material["output_folder"]).mkdir(parents=True)
    with pytest.raises(ValueError, match="already exists"):
        RUN.run(ctx.prep_dir)
    assert any("already exists" in p for p in _adapter(w).validate(_request(w), ctx))


def test_a_failed_blis_run_writes_error_json_and_is_failed(w, monkeypatch):
    ctx = _ctx(w)
    ad, prep, record = _prepare(w, ctx)
    monkeypatch.setenv("FAKE_BLIS_RUN", "fail")
    with pytest.raises(RUN.RunFailed, match="the before run"):
        RUN.run(ctx.prep_dir)
    out = Path(prep.non_material["output_folder"])
    assert not (out / CP.FILE).exists()
    err = json.loads((out / RUN.ERROR_FILE).read_text())
    assert "the before run" in err["why"] and err["stopped"] is False
    ns = ad.classify({"exit_code": 1, "cancel_requested_at": None}, record, ctx)
    assert ns.state == "failed" and "the before run" in ns.reason
    assert ad.collect({"inv_id": "i", "exit_code": 1}, record, ctx)["state"] == "unavailable"
    assert not LK.lock_path(w.ws).exists()


def test_a_held_lock_stops_the_run_and_says_so(w):
    ctx = _ctx(w)
    _ad, prep, _rec = _prepare(w, ctx)
    with LK.hold(w.ws, "the check of made-up-4"):
        with pytest.raises(RUN.RunFailed, match="the check of made-up-4"):
            RUN.run(ctx.prep_dir)
    err = json.loads((Path(prep.non_material["output_folder"]) / RUN.ERROR_FILE).read_text())
    assert "one BLIS run at a time" in err["why"]


def test_a_cancel_stops_the_blis_process_by_its_own_handle(w, monkeypatch):
    """What the run's SIGTERM handler does: mark it stopped and stop the
    runner, which kills the one BLIS process it started, by its handle."""
    ctx = _ctx(w)
    ad, prep, record = _prepare(w, ctx)
    monkeypatch.setenv("FAKE_BLIS_RUN", "hang")
    popens = Popens()
    state: dict = {}
    got = {}

    def go():
        try:
            RUN.run(ctx.prep_dir, popen=popens, state=state)
        except RUN.RunFailed as e:
            got["error"] = str(e)
    th = threading.Thread(target=go)
    th.start()
    deadline = time.monotonic() + 30
    while not popens.procs and time.monotonic() < deadline:
        time.sleep(0.05)
    state["stopped"] = True
    state["runner"].stop()
    th.join(60)
    assert not th.is_alive() and "was stopped" in got["error"]
    assert len(popens.procs) == 1 and popens.procs[0].poll() is not None
    out = Path(prep.non_material["output_folder"])
    err = json.loads((out / RUN.ERROR_FILE).read_text())
    assert err["stopped"] is True and err["why"].startswith("stopped by a cancel")
    ns = ad.classify({"exit_code": 1, "cancel_requested_at": "2026-01-10T00:00:00Z"},
                     record, ctx)
    assert ns.state == "cancelled"
    assert not LK.lock_path(w.ws).exists()


def test_the_module_says_how_to_use_it_and_refuses_a_bad_folder(tmp_path, capsys):
    assert RUN.main([]) == 2
    assert RUN.main([str(tmp_path / "missing")]) == 2
    assert "ascender.sim.run" in capsys.readouterr().err


def test_execute_runs_only_the_prepared_run(w):
    from ascender.investigation.runtime.adapters.blis import BlisError
    ad = _adapter(w)
    rec = {"argv": [sys.executable, "-m", "ascender.sim.run", "/x"], "cwd": "/",
           "env_set": {}, "native_run_id": "n"}
    assert ad.execute(rec, _ctx(w)).argv == rec["argv"]
    with pytest.raises(BlisError):
        ad.execute(dict(rec, argv=[sys.executable, "-c", "pass"]), _ctx(w))
