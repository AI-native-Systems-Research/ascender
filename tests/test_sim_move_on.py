"""A rung 2 round's simulator run, step by step (issue #209, phase 5).

When the cheap loop's simulator exit starts a rung 2 round and its plan is
approved, `ascender move-on` names the boxes before the `blis` run: the
pool twin (of the problem's day), its traffic, its check, then the run's
launch. Each box writes its own file, so a later session picks up where
this one stopped. A failed box (the twin's check failed) makes the round's
answer: the idea is named untested with the reason. The plan's sim_check
warnings must be carried by the draft answer.

Temp workspaces only (tests/phase4_fakes.World). The boxes' files are
made up (tests/scheduled_fakes.write_sim_box); sim_check, doctor and the
hand-off check are fakes on the study tools. Nothing runs BLIS.
"""
from __future__ import annotations

import copy
import json

import pytest

from ascender import moving_on as M, standing_rule as SR, study_tools
from ascender.cases import exits, holds, stages, store
from ascender.seams import approvals as approvals_mod
from ascender.sim import lock as LK, twin as T
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import set_limit, write_sim_box
from test_loop_exits import (ANSWER, LEADS, SETTING, SIM_PLAN, _case, _running, _sim, fakes,
                             refused, send)

WARN = f"{SETTING} 4 is below the values BLIS was tested on, so BLIS's answer for it is less sure"


def _sim_check(monkeypatch, warnings=()):
    monkeypatch.setattr(study_tools.StudyTools, "sim_check",
                        lambda self, s, value=None, twin=None: {
                            "setting": s, "answer": "yes", "why": "made-up map says yes",
                            "entry": "x", "warnings": list(warnings)})


def _rung2(w, monkeypatch, warnings=()):
    """A rung 2 round from the simulator exit, its plan approved under the
    standing rule: at its run. The plan's sim_check gives `warnings`."""
    fakes(monkeypatch)
    _sim_check(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    _sim(w)
    SR.turn_on(w.ws, who="Avery", environ={})
    _sim_check(monkeypatch, warnings)
    w.write_plan(rung=2, extra=SIM_PLAN)
    assert stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())["state"] == \
        "approved-under-rule"
    c = _case(w)
    assert (c["stage"], c["rung"]) == ("run", 2)
    return c


def _entry(w, environ=None):
    doc = M.next_steps(w.ws, case_id=w.case_id, environ=environ or {})
    (e,) = doc["findings"]
    return e


def test_move_on_names_the_twin_then_traffic_then_check_then_the_run(world, monkeypatch):
    w = world
    c = _rung2(w, monkeypatch)
    day = c["baseline"]["snapshot_id"]
    e = _entry(w)
    assert (e["step"], e["map_step"], e["may_go_on"]) == ("twin", "run", True)
    assert e["command"] == f"ascender sim twin --case {w.case_id} --day {day}"
    assert day in e["why"] and e["label"] == SR.SESSION_TEXT["twin"]
    write_sim_box(w.ws, w.case_id, "twin")
    e = _entry(w)
    assert e["step"] == "traffic"
    assert e["command"] == f"ascender sim traffic --case {w.case_id} --day {day}"
    write_sim_box(w.ws, w.case_id, "traffic")
    e = _entry(w)
    assert e["step"] == "check" and e["command"] == f"ascender sim check --case {w.case_id}"
    assert e["agent_work"] is None                  # the command alone
    write_sim_box(w.ws, w.case_id, "check")
    e = _entry(w)
    assert e["step"] == "launch" and e["command"] == M.COMMANDS["launch"].format(id=w.case_id)
    assert "capability `blis`" in e["agent_work"] and w.case_id in e["agent_work"]


def test_unattended_the_boxes_rest_on_the_rule_s_launch_step(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    for step in ("twin", "traffic", "check"):
        assert SR.SESSION_STEPS[step] == SR.LAUNCH
    e = _entry(w, {"ASCENDER_UNATTENDED": "1"})
    assert e["step"] == "twin" and e["may_go_on"]      # the rule covers launches
    SR.turn_off(w.ws, who="Avery", environ={})
    e = _entry(w, {"ASCENDER_UNATTENDED": "1"})
    assert (e["step"], e["stop"]) == ("twin", "session")


def test_a_changed_twin_makes_the_check_due_again(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    for step in ("twin", "traffic", "check"):
        twin = write_sim_box(w.ws, w.case_id, step)
    (twin / "flags.json").write_text(json.dumps({"--num-instances": 3}))
    e = _entry(w)
    assert e["step"] == "check" and "changed since check.json" in e["why"]


def test_the_check_waits_while_another_blis_run_holds_the_lock(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    write_sim_box(w.ws, w.case_id, "twin")
    write_sim_box(w.ws, w.case_id, "traffic")
    with LK.hold(w.ws, "the check of made-up-other"):
        e = _entry(w)
    assert (e["step"], e["stop"]) == ("check", "busy")
    assert "the check of made-up-other" in e["why"] and "one at a time" in e["why"]
    assert _entry(w)["may_go_on"]


def test_a_check_that_waits_on_the_owner_stops_as_a_question(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    for step in ("twin", "traffic"):
        write_sim_box(w.ws, w.case_id, step)
    write_sim_box(w.ws, w.case_id, "check", outcome="waits")
    e = _entry(w)
    assert e["stop"] == "question" and "waits on you" in e["why"]


def test_a_failed_check_is_the_round_s_answer_and_the_idea_is_untested(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    for step in ("twin", "traffic"):
        write_sim_box(w.ws, w.case_id, step)
    write_sim_box(w.ws, w.case_id, "check", outcome="failed")
    why = exits.twin_failed(w.ws, _case(w))
    assert why == "the pool twin does not match its day (made up: the check failed)"
    e = _entry(w)
    assert e["step"] == "draft" and why in e["why"]
    assert f"ascender case untested {w.case_id} --lead N" in e["agent_work"]
    res = exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert res["state"] == "recorded"
    assert res["idea"]["why"].startswith(f"the simulator could not answer for {SETTING}: "
                                         "the pool twin does not match its day")
    assert "a rung 3 hand-off starts from a rung 1 study" in res["idea"]["rung3"]
    d = T.study_of(w.ws, _case(w)) / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps(ANSWER))
    refused(lambda: stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools()),
            "does not name each idea this round could not test", SETTING)


def test_blis_refusing_the_twin_is_a_failed_box_too(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    twin = write_sim_box(w.ws, w.case_id, "twin")
    rec = json.loads((twin / T.RECORD).read_text())
    rec["check"] = {"valid": False, "exit": 1, "refusals": ["made-up refusal"]}
    (twin / T.RECORD).write_text(json.dumps(rec))
    assert exits.twin_failed(w.ws, _case(w)) == "BLIS refused the pool twin: made-up refusal"
    assert _entry(w)["step"] == "draft"
    rec["check"] = {"valid": False, "exit": 2, "refusals": [], "could_not_run": "no binary"}
    (twin / T.RECORD).write_text(json.dumps(rec))
    assert exits.twin_failed(w.ws, _case(w)) is None
    e = _entry(w)
    assert e["step"] == "twin" and "could not run" in e["why"]


def test_a_check_made_with_another_blis_binary_is_due_again(world, monkeypatch):
    """The pin moved after the check passed: the round waits for the recheck
    and the owner's yes (phase 9). Then the check says nothing about the
    binary that would run, so move-on names the check again."""
    from ascender.investigation import upstreams as U
    from ascender.sim import recheck as RC
    w = world
    _rung2(w, monkeypatch)
    for step in ("twin", "traffic", "check"):
        write_sim_box(w.ws, w.case_id, step)
    assert _entry(w)["step"] == "launch"
    real = U.entry
    moved = dict(real("blis"), binary={"file": "bin/blis", "sha256": "f" * 64})
    monkeypatch.setattr(U, "entry", lambda name: moved if name == "blis" else real(name))
    e = _entry(w)
    assert e["stop"] == "question" and "`ascender sim recheck`" in e["why"]
    # The recheck's summary (made up: the fake pin has no binary to run), then
    # the owner's yes with its code.
    doc = RC.summarize(w.ws, [], sha="f" * 64, ref=moved.get("ref"),
                       moved=RC.moved_from(w.ws), complete=True)
    path = RC.summary_path(w.ws, "f" * 64)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    code = doc["short_code"]
    RC.approve(w.ws, code, who="Avery", quote=f"yes {code}", environ={})
    e = _entry(w)
    assert e["step"] == "check" and "the lock now pins ffffffffffff" in e["why"]
    assert exits.twin_failed(w.ws, _case(w)) is None


@pytest.mark.parametrize("box", ["twin", "traffic"])
def test_a_box_that_can_t_represent_the_pool_is_the_round_s_answer(world, monkeypatch, box):
    """A twin or traffic that can't represent the pool (twin.Unfit,
    traffic.Unfit) is never offered again: its reason is the round's answer,
    and the idea can be named untested with it."""
    w = world
    c = _rung2(w, monkeypatch)
    day = c["baseline"]["snapshot_id"]
    if box == "traffic":
        write_sim_box(w.ws, w.case_id, "twin")
    T.note_unfit(w.ws, w.case_id, box, "2000-01-01", "made up: another day", by="t")
    assert exits.twin_failed(w.ws, _case(w)) is None       # another day's: not this round's
    T.note_unfit(w.ws, w.case_id, box, day, "made up: the roles serve different models",
                 by="t")
    why = exits.twin_failed(w.ws, _case(w))
    assert why.startswith(exits.UNFIT_WORDS[box]) and "different models" in why
    e = _entry(w)
    assert e["step"] == "draft" and why in e["why"]
    res = exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert res["state"] == "recorded" and "different models" in res["idea"]["why"]


def test_untested_still_refuses_while_the_twin_has_not_failed(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    with pytest.raises(store.CaseError, match="sim_check says yes"):
        exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())


def test_a_box_that_can_t_be_done_holds_the_finding_as_stuck(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch)
    ev = holds.record_refusal(w.ws, w.case_id, "sim-twin", "no config saved that day",
                              by="t")
    assert ev is not None and ev["detail"]["step"] == "twin"
    e = _entry(w)
    assert e["stop"] == "stuck" and e["hold"]["step"] == "twin"
    assert holds.record_refusal(w.ws, w.case_id, "sim-check", "x", by="t") is None


def test_the_plan_s_sim_check_warnings_must_be_in_the_draft(world, monkeypatch):
    w = world
    _rung2(w, monkeypatch, warnings=[WARN])
    assert _case(w)["plan"]["sim_check_warnings"] == [WARN]
    assert exits.draft_warning_problems(_case(w), json.dumps(ANSWER)) == [WARN]
    d = T.study_of(w.ws, _case(w)) / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps(ANSWER))
    refused(lambda: stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools()),
            "does not carry each warning sim_check gave", WARN)
    (d / "answer.json").write_text(json.dumps(dict(ANSWER, answer=f"{ANSWER['answer']} {WARN}")))
    assert exits.draft_warning_problems(_case(w), (d / "answer.json").read_text()) == []


def test_the_warning_for_the_value_a_run_set_must_be_in_the_draft(world, monkeypatch):
    """The plan named no value, so sim_check gave no warning; the run's own
    value is outside what BLIS was tested on. The blis adapter's warning is
    copied into the finding at the launch's ask, and once that run was
    launched the draft must carry it."""
    w = world
    _rung2(w, monkeypatch)
    run_warn = f"{SETTING} 4096 is above the values BLIS was tested on, so BLIS's answer " \
               "for it is less sure"
    set_limit(w, {"hours": 1, "dollars": 5})
    prep = w.prepared(cost="about 5 min, $0", warnings=[run_warn])
    assert exits.draft_warning_problems(_case(w), json.dumps(ANSWER)) == []
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                            appr=approvals_mod.local(w.ws, w.tools()), by="t")
    assert res["state"] == "approved-under-rule" and res["launched"]
    c = _case(w)
    assert c["plan"]["run_warnings"] == {prep["prep_id"]: [run_warn]}
    assert exits.draft_warning_problems(c, json.dumps(ANSWER)) == [run_warn]
    said = dict(ANSWER, answer=f"{ANSWER['answer']} {run_warn}")
    assert exits.draft_warning_problems(c, json.dumps(said)) == []
    # A preparation that was never launched asks nothing of the draft.
    c["launches"] = []
    assert exits.draft_warning_problems(c, json.dumps(ANSWER)) == []


def test_the_plan_check_collects_sim_check_warnings():
    class Tools:
        def sim_check(self, s, value=None, **kw):
            return {"answer": "yes", "warnings": [WARN, WARN]}
    got: list = []
    doc = {"rung": 2, "rung_why": "x", "predicted_gain": "x", "cost_estimate": "x",
           "side_effects_to_watch": ["x"], "sim_check": [{"setting": SETTING, "answer": "yes",
                                                          "value": 4}]}
    errs = stages.check_plan_fields(doc, Tools(), warnings=got)
    assert got == [WARN] and not [e for e in errs if "sim_check" in e]


def test_ask_launch_writes_ascender_s_estimate_into_the_plan_and_the_card(world):
    """A simulator run's cost is the one Ascender computed into its
    preparation, not the plan's text: the plan's record and the go card
    show it."""
    from pathlib import Path

    from ascender import guide
    from ascender.seams import approvals as approvals_mod
    w = world
    _running(w)
    prep = w.prepared(cost="about 5 min, $0")
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                            appr=approvals_mod.local(w.ws, w.tools()))
    c = _case(w)
    est = c["plan"]["cost_computed"][prep["prep_id"]]
    assert est["computed"] is True and est["text"] == "about 5 min, $0"
    assert c["plan"]["fields"]["cost_estimate"] != est["text"]
    assert guide._estimate(c) == est and guide._estimate_text(est) == "about 5 min, $0"
    body = Path(w.item(res["item_id"])["path"]).read_text()
    assert "- Ascender's computed estimate: about 5 min, $0" in body


def test_the_go_card_and_the_map_read_ascender_s_figures_not_its_words():
    """guide._estimate gives Ascender's computed estimate whole, so its hours
    and dollars are read as they are, never parsed again from its text."""
    from ascender import guide
    from ascender.sim import cost as CO
    est = CO.estimate(requests=600, seeds=5, speed=100.0)
    case = {"plan": {"fields": {"cost_estimate": "about 30 min, $0"},
                     "cost_computed": {"prep-made-up": est}}}
    got = guide.parse_estimate(guide._estimate(case))
    assert (got["hours"], got["dollars"]) == (est["hours"], 0)
    f = {"case_id": "made-up", "title": "t", "pool_id": "pool-a", "steps": []}
    card = guide._go_card(f, case, {"kind": "launch-approval", "item_id": "i"}, cost_rows=[],
                          limit=None)
    assert card["cost"]["hours"] == est["hours"] and card["cost"]["dollars"] == 0
    assert card["cost"]["text"] == f"Ascender's computed estimate: {est['text']}"
    plain = guide._go_card(f, {"plan": {"fields": {"cost_estimate": "about 30 min, $0"}}},
                           {"kind": "launch-approval", "item_id": "i"}, cost_rows=[], limit=None)
    assert plain["cost"]["text"] == "the plan's estimate: about 30 min, $0"
    assert plain["cost"]["hours"] == 0.5


def test_a_sim_command_that_can_t_do_its_box_records_it(world, monkeypatch, capsys):
    """`ascender sim traffic` with no saved series for the day exits 2; as
    move-on offers that box now, the finding is held as stuck there."""
    from ascender import cli
    w = world
    c = _rung2(w, monkeypatch)
    write_sim_box(w.ws, w.case_id, "twin")
    code = cli.main(["sim", "traffic", "--case", w.case_id, "--day",
                     c["baseline"]["snapshot_id"], "--workspace", str(w.ws)])
    assert code == 2
    assert "is stuck at this step" in capsys.readouterr().err
    e = _entry(w)
    assert e["stop"] == "stuck" and e["hold"]["step"] == "traffic"


def test_after_a_pin_move_the_round_stops_until_the_recheck_and_yes(world, monkeypatch):
    """Phase 9: once a check of another BLIS binary is on record, the round's
    check and run wait on the owner: `ascender sim recheck`, then their yes."""
    from ascender.sim import check as CK
    w = world
    _rung2(w, monkeypatch)
    for step in ("twin", "traffic"):
        write_sim_box(w.ws, w.case_id, step)
    p = CK.log_path(w.ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"check_id": "made-up-old", "binary_sha256": "e" * 64}) + "\n")
    e = _entry(w)
    assert e["stop"] == "question" and "`ascender sim recheck`" in e["why"]
    write_sim_box(w.ws, w.case_id, "check")
    assert _entry(w)["stop"] == "question"


def test_after_a_pin_move_the_twin_waits_too(world, monkeypatch):
    """Building the pool twin runs the new binary (`catalog resolve`, `blis
    run --check`), so a round with no twin yet stops before the twin step,
    and a refusal of the twin is not taken as the round's answer before the
    owner's yes."""
    from ascender.sim import check as CK
    w = world
    _rung2(w, monkeypatch)
    p = CK.log_path(w.ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"check_id": "made-up-old", "binary_sha256": "e" * 64}) + "\n")
    e = _entry(w)
    assert e.get("step") != "twin"
    assert e["stop"] == "question" and "`ascender sim recheck`" in e["why"]
    twin = write_sim_box(w.ws, w.case_id, "twin")
    rec = json.loads((twin / T.RECORD).read_text())
    rec["check"] = {"valid": False, "exit": 1, "refusals": ["made-up refusal"]}
    (twin / T.RECORD).write_text(json.dumps(rec))
    e = _entry(w)
    assert e.get("step") != "draft" and e["stop"] == "question"
