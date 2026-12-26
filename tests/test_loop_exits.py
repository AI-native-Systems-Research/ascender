"""The study's exits (the cheap-loop plan, phase 5; ascender/cases/exits.py).

Each exit is checked by code before it happens, and each refusal says which
condition is missing:

- ask the owner a fact (stages.ask_value, stages.ask_try_again, and the
  code's own "can't tell" question): only once every lead is ruled in,
  ruled out, set aside or blocked, no lead the session may run is open, and
  the question is about a lead blocked needs-person. The item shows the
  list and what each step found;
- Spotlights: the traffic, hardware, software-settings and measurement
  leads ruled out or blocked, and each of those four kinds cleared (a lead
  of that kind ruled out or blocked, or a kinds_ruled_out entry whose file
  still holds its value; a kind with no lead is not cleared, nor is one
  whose only lead is vetoed), a code lead that names a module in the
  checkout and what to look for, doctor says Spotlights is available. A new
  round, whose plan always asks the owner (D4);
- the simulator: a software-settings lead that names one setting, sim_check
  says yes, the problem measured on the cluster (a cited fact), a goal. A
  new round at rung 2, approved under the rule's plan step when it is on;
- can't model it: a rung 3 hand-off when the hand-off check passes, else
  the answer names the idea as untested, with the reason;
- no effect (BLIS proves the setting can't change the result): like no for
  the exits, and the lead can be ruled out citing BLIS's answer, written to
  the study by `ascender case sim-check`.

Temp workspaces only (tests/phase4_fakes.World). Made-up leads, check files
and settings. The simulator check, doctor and the hand-off check are fakes
on the study tools. The only processes are the fake runtime's own, stopped
by World.cleanup.
"""
from __future__ import annotations

import copy
import json

import pytest
import yaml

from ascender import inbox, moving_on as M, preflight, standing_rule as SR, study_tools
from ascender.cases import apply as apply_mod, exits, leads, rung3, stages, store
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import run_case_command

SETTING = "max-num-seqs"
ANSWER = {"answer": "The servers wait on their batch size.", "deliverable": "reading",
          "repro": "read the saved days", "claims": []}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _case(w):
    return store.LocalWorkQueue(w.ws).get(w.case_id)


def _events(w, kind):
    return [e for e in store.LocalWorkQueue(w.ws).events(w.case_id) if e["kind"] == kind]


def _go(w, iid):
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []


def _running(w, extra=""):
    """Open, a rung 1 plan (with no loop, unless `extra` names one),
    approved by the owner: at its run."""
    assert stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "opened"
    w.write_plan(extra=extra)
    res = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    _go(w, res["item_id"])
    assert _case(w)["stage"] == "run"


def lead(look, kind, cost="saved-data", **more):
    return dict({"look": look, "shows": f"whether {look} explains it, either way",
                 "uses": "the saved series", "cost": cost, "likely": "medium",
                 "saw": "a few servers are slow, with no change", "kind": kind}, **more)


LEADS = [
    lead("the senders' mix", "traffic"),
    lead("the GPUs on the slow nodes", "hardware"),
    lead("the router's picker", "router", cost="code", module="picker",
         look_for="how it weighs each server"),
    lead("the batch size setting", "software-settings", cost="simulator", setting=SETTING),
    lead("how the latency is counted", "measurement"),
    lead("what the team changed that day", "software-settings", cost="person"),
]


def cite(w, name, value):
    """A made-up check file in the study, as a toolbox check writes one."""
    d = w.study() / "checks"
    d.mkdir(exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"tool": name, "facts": [
        {"what": "made up", "value": value}]}, indent=1))
    return {"file": f"checks/{name}.json", "value": value}


def send(w, rows, after="a step"):
    return leads.update(w.ws, w.case_id, {"after": after, "leads": rows}, by="t",
                        probe=False)


def rows(w):
    return copy.deepcopy(leads.read(w.ws, w.case_id)["leads"])


def mark(w, cur, lid, **fields):
    x = next(r for r in cur if r["id"] == lid)
    if fields.get("state") == "ruled-out" and "evidence" not in fields:
        fields["evidence"] = [cite(w, f"lead-{lid}", 1.0 + lid)]
    x.update(fields)
    return cur


def closed(w, *, person=True, keep_open=()):
    """Every lead closed: 1, 2, 5 ruled out; 3 (router) ruled out; 4 blocked
    needs-go; 6 blocked needs-person (or set aside)."""
    send(w, copy.deepcopy(LEADS), after="the first list")
    cur = rows(w)
    for lid in (1, 2, 3, 5):
        if lid not in keep_open:
            mark(w, cur, lid, state="ruled-out", why=f"lead {lid}'s check shows nothing off")
    if 4 not in keep_open:
        mark(w, cur, 4, state="blocked", blocked="needs-go", why="a simulator run needs a go")
    if 6 not in keep_open:
        mark(w, cur, 6, **({"state": "blocked", "blocked": "needs-person",
                            "why": "only the team knows what they changed"} if person else
                           {"state": "set-aside", "why": "nothing points there now"}))
    send(w, cur, after="the router check: work spreads evenly")


def fakes(monkeypatch, *, answer="yes", spotlights=True, enough=True, twin_gap=None):
    """The study tools' simulator check, doctor and hand-off check, faked;
    and what the saved files say about the pool twin's inputs (exits.
    twin_gap, tested on real files in test_sim_twin_gap.py): nothing missing
    unless `twin_gap` is given."""
    monkeypatch.setattr(exits, "twin_gap", lambda ws, case: twin_gap)
    monkeypatch.setattr(study_tools.StudyTools, "sim_check", lambda self, s, value=None: {
        "setting": s, "answer": answer, "why": f"made-up map says {answer}", "entry": "x",
        **({"value": value} if value is not None else {})})
    monkeypatch.setattr(study_tools.StudyTools, "methods", lambda self, c: {
        "spotlights-static": {"available": True} if spotlights else
        {"available": False, "reason": "spotlights-engine not found"}})
    monkeypatch.setattr(study_tools.StudyTools, "rung3_check", lambda self, sp, o: {
        "enough": enough, "checks": {} if enough else {"setting_linked": ["setting.link: "
                                                                          "required"]}})


def refused(fn, *words):
    with pytest.raises(stages.StageError) as exc:
        fn()
    text = str(exc.value)
    for w_ in words:
        assert w_ in text, text
    return text


# --------------------------------------------------------------------------- #
# Ask the owner a fact
# --------------------------------------------------------------------------- #


def _ask(w, lead_id=6, key="team-change"):
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    path, evs = stages.ask_value(w.ws, c, key=key, question="What did the team change?",
                                 why="only they know", by="t", lead=lead_id)
    q.save(c)
    q.add_events(w.case_id, evs)
    return path, c


def test_a_fact_is_asked_once_every_lead_is_closed_and_shows_what_each_step_found(world):
    w = world
    _running(w)
    closed(w)
    path, c = _ask(w)
    body = path.read_text()
    assert "This question is about lead 6 (what the team changed that day)" in body
    assert "## Ascender's leads (6, 0 open)" in body
    assert "## What each step found" in body
    assert "After the router check: work spreads evenly" in body
    b = c["blind_spots"][-1]
    assert b["about_leads"] == [6]
    assert _events(w, "blind-spot")[-1]["detail"]["about_leads"] == [6]


def test_a_fact_is_refused_while_a_lead_is_open(world):
    w = world
    _running(w)
    closed(w, keep_open=(1,))
    before = sorted(inbox.inbox_dir(w.ws).glob("*.md"))
    refused(lambda: _ask(w), "every lead is ruled in, ruled out, set aside or blocked",
            "lead 1 (the senders' mix) is still open", "Nothing was written")
    assert sorted(inbox.inbox_dir(w.ws).glob("*.md")) == before


@pytest.mark.parametrize("how", ["gone", "broken"])
def test_a_leads_list_that_cant_be_read_is_not_no_list(world, how):
    """The finding had a leads list with open leads; then leads.json is gone
    or broken. That is not "no list": the ask is refused."""
    w = world
    _running(w)
    closed(w, keep_open=(1, 2))
    p = leads.leads_path(w.ws, w.case_id)
    if how == "gone":
        p.unlink()
    else:
        p.write_text("{ not json", encoding="utf-8")
    before = sorted(inbox.inbox_dir(w.ws).glob("*.md"))
    problems, _about = exits.fact_problems(w.ws, _case(w))
    assert problems and "the leads list can't be read" in problems[0]
    refused(lambda: _ask(w, lead_id=None), "the leads list can't be read", "Put the file back")
    assert sorted(inbox.inbox_dir(w.ws).glob("*.md")) == before


def test_a_fact_is_refused_while_a_setup_fix_is_ready_now(world, monkeypatch):
    w = world
    _running(w)
    closed(w)
    cur = rows(w)
    cur.append(lead("each slow server's own series", "hardware", cost="capture",
                    state="blocked", blocked="needs-setup", need="capture",
                    why="the metrics key is not in the session"))
    send(w, cur, after="capture is not ready")
    monkeypatch.setattr(preflight, "check_ability",
                        lambda *a, **k: {"ready": True, "why": "made up: ready"})
    refused(lambda: _ask(w), "no lead the session may run is left open",
            "lead 7 (each slow server's own series) waited for a setup fix (capture) that is "
            "ready now")


def test_a_fact_must_name_a_lead_blocked_needs_person(world):
    w = world
    _running(w)
    closed(w)
    refused(lambda: _ask(w, lead_id=None), "say which lead the question is about (--lead N)",
            "lead 6 (what the team changed that day) is blocked so")
    refused(lambda: _ask(w, lead_id=1), "blocked because only a person knows it",
            "lead 1 (the senders' mix) is ruled out")
    refused(lambda: _ask(w, lead_id=9), "lead 9, which is not on the list")


def test_try_again_with_no_lead_blocked_needs_person_is_refused(world):
    w = world
    _running(w)
    closed(w, person=False)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["stage"] = "verdict"
    q.save(c)
    refused(lambda: stages.ask_try_again(w.ws, c, key="cant-tell", question="Q?", why="W",
                                         by="t"),
            "no lead is (`blocked: needs-person`)", "add it as a lead blocked so",
            "give another verdict")
    assert "draft the answer" not in refused(
        lambda: stages.ask_try_again(w.ws, c, key="cant-tell", question="Q?", why="W", by="t"))


def test_an_unattended_cant_tell_with_no_person_lead_has_a_way_out_at_the_verdict(world):
    """Every lead ruled out or set aside, none blocked needs-person: the
    code's own question is refused, and the way out works at the verdict:
    add the fact a person could tell as a lead, then the owner is asked."""
    from ascender import unattended
    w = world
    _running(w)
    closed(w, person=False)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["stage"] = "verdict"
    q.save(c)
    env = {"ASCENDER_UNATTENDED": "1"}
    refused(lambda: stages.verdict(w.ws, w.case_id, level="cant-tell", reason="R", by="t",
                                   missing=["m"], environ=env),
            "the owner is not asked yet", "add it as a lead blocked so",
            f"ascender case leads {w.case_id} --file F")
    send(w, mark(w, rows(w), 6, state="blocked", blocked="needs-person",
                 why="only the team knows what they changed"), after="the verdict")
    with pytest.raises(unattended.Refused) as exc:
        stages.verdict(w.ws, w.case_id, level="cant-tell", reason="R", by="t",
                       missing=["m"], environ=env)
    assert "the owner is asked instead" in str(exc.value)
    assert _case(w)["blind_spots"][-1]["about_leads"] == [6]


def test_try_again_is_about_the_leads_blocked_needs_person(world):
    w = world
    _running(w)
    closed(w)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["stage"] = "verdict"
    path, _evs = stages.ask_try_again(w.ws, c, key="cant-tell", question="Q?", why="W",
                                      by="t")
    assert "This question is about lead 6" in path.read_text()
    assert c["blind_spots"][-1]["about_leads"] == [6]


def test_an_unattended_cant_tell_is_not_asked_while_a_lead_is_open(world):
    w = world
    _running(w)
    closed(w, keep_open=(2,))
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["stage"] = "verdict"
    q.save(c)
    before = sorted(inbox.inbox_dir(w.ws).glob("*.md"))
    refused(lambda: stages.verdict(w.ws, w.case_id, level="cant-tell", reason="R", by="t",
                                   missing=["m"], environ={"ASCENDER_UNATTENDED": "1"}),
            "the owner is not asked yet", "lead 2 (the GPUs on the slow nodes) is still open")
    assert sorted(inbox.inbox_dir(w.ws).glob("*.md")) == before
    assert _case(w).get("verdict") is None


def test_a_finding_with_no_leads_list_asks_a_fact_as_before(world):
    w = world
    _running(w)
    path, c = _ask(w, lead_id=None)
    assert path.is_file() and "about_leads" not in c["blind_spots"][-1]
    refused(lambda: _ask(w, lead_id=2, key="other"), "has no leads list")


def test_the_cli_names_the_missing_condition(world, capsys):
    w = world
    _running(w)
    closed(w, keep_open=(1,))
    a = run_case_command(w.ws, ["ascender", "case", "ask-value", w.case_id, "--key", "k",
                                "--question", "Q?", "--why", "W", "--lead", "6"])
    assert a.func(a) == 1
    assert "lead 1 (the senders' mix) is still open" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Spotlights
# --------------------------------------------------------------------------- #


def _spot(w):
    return stages.escalate(w.ws, w.case_id, to="spotlights", lead=3, by="t", tools=w.tools())


def test_spotlights_starts_a_new_round_whose_plan_always_asks_the_owner(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    res = _spot(w)
    c = _case(w)
    assert (res["state"], res["rung"], c["stage"]) == ("escalated", 1, "plan")
    esc = c["escalation"]
    assert (esc["to"], esc["lead"], esc["module"]) == ("spotlights", 3, "picker")
    req = json.loads((w.ws / res["request"]).read_text())
    assert req["semantics"] == {"include": ["picker"], "hints": ["how it weighs each server"]}
    # The Spotlights runtime takes the module name as written.
    from ascender.investigation.runtime.adapters import spotlights_static
    assert all(spotlights_static.QN_RE.match(m) for m in req["semantics"]["include"])
    assert c["rounds"][-1]["why"].startswith("escalated to a Spotlights search")
    assert _events(w, "escalated")[-1]["detail"]["lead"] == 3
    assert len(leads.read(w.ws, w.case_id)["leads"]) == 6     # the list carries over
    # move-on names the new round's plan (the floor ran before the first round).
    from ascender import survey
    monkeypatch.setattr(survey, "floor_due", lambda ws, case: None)
    e = M.next_steps(w.ws, case_id=w.case_id)["findings"][0]
    assert e["step"] == "plan" and "started for a Spotlights search" in e["agent_work"]
    # A plan that does not name spotlights-static is refused.
    w.write_plan()
    refused(lambda: stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools()),
            "its methods name spotlights-static")
    # With the rule on, the plan still asks the owner (D4).
    SR.turn_on(w.ws, who="Avery", environ={})
    w.write_plan(extra="methods: [code-reading, spotlights-static]")
    out = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    assert out["state"] == "drafted" and out["item_id"]
    assert any("never the standing rule" in x for x in out["why"])


def test_spotlights_is_refused_while_another_kind_of_cause_is_open(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3, 1))
    refused(lambda: _spot(w), "ruled out or blocked first",
            "lead 1 (the senders' mix) is open", "Nothing was written")
    assert _case(w)["stage"] == "run" and not _events(w, "escalated")


def test_spotlights_is_refused_when_the_module_is_not_in_the_checkout(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    cur = mark(w, rows(w), 3, module="pkg/no_such_module")
    send(w, cur)
    refused(lambda: _spot(w), "module pkg/no_such_module is not in the checkout")


@pytest.mark.parametrize("module", ["picker.go", "pkg/no-such-module", "Picker"])
def test_spotlights_is_refused_for_a_module_name_spotlights_does_not_take(world, monkeypatch,
                                                                         module):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    send(w, mark(w, rows(w), 3, module=module))
    refused(lambda: _spot(w), f"module {module} is not a name Spotlights takes",
            "say, pkg/router", "Nothing was written")
    assert not (w.study() / "exits").exists()


def test_spotlights_is_refused_when_the_lead_says_not_what_to_look_for(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    cur = copy.deepcopy(LEADS)
    del cur[2]["look_for"]
    send(w, cur, after="the first list")
    cur = rows(w)
    for lid in (1, 2, 5):
        mark(w, cur, lid, state="ruled-out", why="nothing off")
    mark(w, cur, 4, state="blocked", blocked="needs-go", why="needs a go")
    mark(w, cur, 6, state="blocked", blocked="needs-person", why="only they know")
    send(w, cur)
    refused(lambda: _spot(w), "does not say what to look for")


def test_spotlights_is_refused_when_doctor_says_it_is_not_available(world, monkeypatch):
    w = world
    fakes(monkeypatch, spotlights=False)
    _running(w)
    closed(w, keep_open=(3,))
    refused(lambda: _spot(w), "doctor says Spotlights (spotlights-static) is not available",
            "spotlights-engine not found")


def test_an_escalation_is_refused_when_the_plan_scope_changed(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    plan = w.study() / "plan.md"
    plan.write_text(plan.read_text().replace("rung: 1", "rung: 2"))
    refused(lambda: _spot(w), "escalating to a Spotlights search of the code is refused",
            "changed its scope")


# --------------------------------------------------------------------------- #
# The simulator (BLIS)
# --------------------------------------------------------------------------- #


def _sim(w, measured="default"):
    if measured == "default":
        measured = cite(w, "onset", 2.5)
    return stages.escalate(w.ws, w.case_id, to="simulator", lead=4, by="t",
                           measured=measured, tools=w.tools())


SIM_PLAN = f"sim_check:\n  - {{setting: {SETTING}, answer: \"yes\"}}"


def test_the_simulator_starts_a_rung_2_round_approved_under_the_rule(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    res = _sim(w)
    c = _case(w)
    assert (res["rung"], c["stage"], c["escalation"]["setting"]) == (2, "plan", SETTING)
    assert c["escalation"]["measured"] == {"file": "checks/onset.json", "value": 2.5}
    # The new plan is at rung 2, naming the setting.
    w.write_plan()
    refused(lambda: stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools()),
            "the plan is at rung 2, not 1")
    SR.turn_on(w.ws, who="Avery", environ={})
    w.write_plan(rung=2, extra=SIM_PLAN)
    out = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    assert out["state"] == "approved-under-rule"
    assert _case(w)["rung"] == 2 and _case(w)["stage"] == "run"


def test_the_simulator_is_refused_when_the_lead_names_no_setting(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    cur = copy.deepcopy(LEADS)
    del cur[3]["setting"]
    send(w, cur, after="the first list")
    refused(lambda: _sim(w), "lead 4 (the batch size setting) names no setting to change")


def test_the_simulator_is_refused_when_the_lead_names_two_settings(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    cur = copy.deepcopy(LEADS)
    cur[3]["setting"] = f"{SETTING}, chunk size"
    send(w, cur, after="the first list")
    refused(lambda: _sim(w), "names more than one setting")


def test_the_simulator_is_refused_when_the_lead_is_not_about_settings(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: stages.escalate(w.ws, w.case_id, to="simulator", lead=1, by="t",
                                    measured=cite(w, "onset", 2.5), tools=w.tools()),
            "lead 1 (the senders' mix) is about traffic")


def test_the_simulator_is_refused_when_sim_check_says_no(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="not established")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _sim(w), "sim_check says 'not established'", "--to rung3",
            "ascender case untested")


def test_the_simulator_is_refused_without_a_measured_fact(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _sim(w, measured=None), "the problem was measured on the real cluster")
    (w.study() / "notes.json").write_text('{"guess": 2.5}')
    refused(lambda: _sim(w, measured={"file": "notes.json", "value": 2.5}),
            "notes.json is not a measured fact from the cluster")
    cite(w, "onset", 2.5)
    refused(lambda: _sim(w, measured={"file": "checks/onset.json", "value": 9.75}),
            "does not hold the value 9.75")


def test_the_simulator_is_refused_when_the_finding_names_no_goal(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["goal"] = {"goal_id": None}
    q.save(c)
    refused(lambda: _sim(w), "the finding names a goal")


@pytest.mark.parametrize("setting", ["load xk", "one server fewer"])
def test_a_capacity_question_needs_no_goal_for_the_simulator(world, monkeypatch, setting):
    """Load xk and one server fewer check every goal of the pool, so the
    exit does not ask for the finding's own goal (#487)."""
    w = world
    fakes(monkeypatch)
    _running(w)
    cur = copy.deepcopy(LEADS)
    cur[3]["setting"] = setting
    send(w, cur, after="the first list")
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["goal"] = {"goal_id": None}
    q.save(c)
    res = _sim(w)
    assert (res["rung"], _case(w)["escalation"]["setting"]) == (2, setting)
    probs: list[str] = []
    assert exits._goal({"goal": {"goal_id": None}}, probs, setting) is None and probs == []
    exits._goal({"goal": {"goal_id": None}}, probs, SETTING)
    assert probs and "the finding names a goal" in probs[0]


# --------------------------------------------------------------------------- #
# Can't model it: rung 3, or named as untested
# --------------------------------------------------------------------------- #


def _r3():
    return {"kind": "config",
            "problem": {"measured": True, "summary": "slow servers", "evidence": ["x.json"]},
            "setting": {"name": SETTING, "link": "made-up link", "evidence": ["x.json"]},
            "goal": {"pool": "p1", "id": "ttft-p95", "predicted_gain": "-10%"},
            "side_effects": ["tpot p95"],
            "cost": {"estimate": "two GPU-hours", "amount": 2, "unit": "GPU-hours"},
            "measure": {"metric": "ttft", "stat": "p95"},
            "algorithm": {"name": "batch-try", "image": "registry.example.invalid/epp:1"}}


def _rung3(w, r3="default"):
    (w.ws / "objective.yaml").write_text(yaml.safe_dump({"goals": []}))
    return stages.escalate(w.ws, w.case_id, to="rung3", lead=4, by="t",
                           rung3_case=_r3() if r3 == "default" else r3, tools=w.tools())


def test_rung3_starts_a_new_round_when_the_hand_off_check_passes(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    res = _rung3(w)
    assert (res["rung"], _case(w)["stage"]) == (3, "plan")
    assert (w.study() / "sim2real" / "rung3-case.json").is_file()
    w.write_plan(rung=2, extra=SIM_PLAN)
    refused(lambda: stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools()),
            "the plan is at rung 3, not 2")


def test_rung3_is_refused_when_the_simulator_can_model_it(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="yes")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _rung3(w), "sim_check says yes", "--to simulator")


#: What the saved files say about the pool twin of the problem's day (#252).
MISSING = {"day": "2026-11-21", "unfit": False,
           "why": "no running vLLM server of pool p1 is in made/up/pods.json: set server_label"}
UNFIT = {"day": "2026-11-21", "unfit": True,
         "why": "the decode servers do not all run the same vLLM command line"}


def test_the_simulator_is_refused_when_its_round_would_stop_at_the_twin(world, monkeypatch):
    w = world
    fakes(monkeypatch, twin_gap=MISSING)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _sim(w), "a rung 2 round would stop at the pool twin of the problem's "
            "day (2026-11-21)", "set server_label", "Fix that first", "Nothing was written")
    assert _case(w)["rung"] == 1 and not _case(w).get("escalation")
    # A missing input can be fixed: the idea is not untested yet.
    with pytest.raises(store.CaseError) as exc:
        exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert "sim_check says yes" in str(exc.value)


def test_a_twin_that_can_t_represent_the_pool_makes_the_idea_untested(world, monkeypatch):
    w = world
    fakes(monkeypatch, twin_gap=UNFIT)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _sim(w), "can't represent the pool", "same vLLM command line",
            f"ascender case untested {w.case_id} --lead 4", "--to rung3")
    res = exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert res["state"] == "recorded"
    assert "the simulator could not answer" in res["idea"]["why"]
    assert "same vLLM command line" in res["idea"]["why"]
    assert "no rung 3 case was written" in res["idea"]["rung3"]


def test_a_twin_that_can_t_represent_the_pool_lets_rung3_go_ahead(world, monkeypatch):
    w = world
    fakes(monkeypatch, twin_gap=UNFIT)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    res = _rung3(w)
    assert (res["rung"], _case(w)["stage"]) == (3, "plan")


def test_a_missing_twin_input_still_refuses_rung3(world, monkeypatch):
    w = world
    fakes(monkeypatch, twin_gap=MISSING)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _rung3(w), "sim_check says yes", "--to simulator")


def test_rung3_is_refused_when_the_hand_off_check_fails(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no", enough=False)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _rung3(w), "not enough evidence for rung 3",
            "setting.link: required", "Nothing was written")
    assert not (w.study() / "sim2real" / "rung3-case.json").exists()
    refused(lambda: _rung3(w, r3=None), "give the rung 3 case")
    assert _case(w)["stage"] == "run"


def test_a_refused_rung3_puts_the_old_case_file_back(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no", enough=False)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    old = w.study() / "sim2real" / "rung3-case.json"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text('{"made": "up, from an earlier plan"}\n')
    refused(lambda: _rung3(w), "not enough evidence for rung 3")
    assert old.read_text() == '{"made": "up, from an earlier plan"}\n'


def test_an_untested_idea_must_be_named_in_the_draft(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    res = exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert res["state"] == "recorded"
    assert "no rung 3 case was written" in res["idea"]["why"]
    assert _events(w, "idea-untested")[-1]["detail"]["setting"] == SETTING
    assert exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())["state"] == \
        "already"
    d = w.study() / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps(ANSWER))
    refused(lambda: stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools()),
            "does not name each idea this round could not test", SETTING)
    (d / "answer.json").write_text(json.dumps(dict(
        ANSWER, answer=f"Untested: {SETTING}; the simulator can't model it.")))
    assert stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "drafted"


def test_untested_is_refused_when_the_simulator_can_model_it(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="yes")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    with pytest.raises(store.CaseError) as exc:
        exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert "sim_check says yes" in str(exc.value) and "--to simulator" in str(exc.value)


def test_untested_is_refused_when_the_hand_off_check_passes(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    (w.ws / "objective.yaml").write_text(yaml.safe_dump({"goals": []}))
    with pytest.raises(store.CaseError) as exc:
        exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools(), rung3_case=_r3())
    assert "the exit is a rung 3 hand-off" in str(exc.value)
    assert not _case(w).get("untested")


def test_untested_is_refused_when_the_study_s_case_file_passes_the_hand_off_check(
        world, monkeypatch):
    """With no --rung3-case, the study's sim2real/rung3-case.json is checked:
    it is in groundwork's shape (rung3.case_json), with no measure or
    algorithm, and those two are not asked of it."""
    w = world
    fakes(monkeypatch, answer="no", enough=True)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    (w.ws / "objective.yaml").write_text(yaml.safe_dump({"goals": []}))
    p = w.study() / rung3.CASE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rung3.case_json(_r3()), indent=2, sort_keys=True) + "\n")
    with pytest.raises(store.CaseError) as exc:
        exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert "the exit is a rung 3 hand-off" in str(exc.value)
    assert not _case(w).get("untested")


def test_the_exit_commands_are_wired(world, monkeypatch, capsys):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    a = run_case_command(w.ws, ["ascender", "case", "escalate", w.case_id, "--to",
                                "simulator", "--lead", "4"])
    assert a.func(a) == 1
    out = capsys.readouterr().out
    assert "STOPPED: escalating to a simulator run (BLIS) is refused" in out
    assert "sim_check says 'no'" in out and "measured on the real cluster" in out
    a = run_case_command(w.ws, ["ascender", "case", "untested", w.case_id, "--lead", "4"])
    assert a.func(a) == 0
    assert f"{SETTING} is untested" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# No effect: like no, and the lead can be ruled out with BLIS's proof
# --------------------------------------------------------------------------- #


def test_the_simulator_is_refused_when_blis_says_no_effect(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no effect")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: _sim(w), "sim_check says 'no effect'", "rule lead 4 out",
            f"ascender case sim-check {w.case_id} --lead 4", '"no effect"', "--to rung3",
            "ascender case untested")


def test_no_effect_is_like_no_for_rung3_and_untested(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no effect")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    res = exits.untested(w.ws, w.case_id, lead=4, by="t", tools=w.tools())
    assert res["state"] == "recorded"
    assert res["idea"]["sim_check"]["answer"] == "no effect"
    assert "sim_check: no effect" in res["idea"]["why"]
    assert _rung3(w)["rung"] == 3


def test_a_no_effect_lead_is_ruled_out_citing_blis_s_answer(world):
    """End to end with the real sim_check, on the World's made-up BLIS
    field list (tests/blis_fakes.py)."""
    w = world
    _running(w)
    cur = copy.deepcopy(LEADS)
    cur[3]["setting"] = "MADE_UP_PROVEN_ENV"
    send(w, cur, after="the first list")
    res = exits.sim_check_file(w.ws, w.case_id, lead=4, tools=w.tools())
    assert (res["answer"], res["path"]) == ("no effect", "sim-check/lead-4.json")
    doc = json.loads((w.study() / res["path"]).read_text())
    assert (doc["lead"], doc["setting"], doc["answer"]) == (4, "MADE_UP_PROVEN_ENV",
                                                           "no effect")
    assert "MADE_UP_PROVEN_ENV.json" in doc["why"]
    ev = {"file": res["path"], "value": "no effect"}
    assert leads.evidence_problem(ev, w.study()) is None
    cur = rows(w)
    mark(w, cur, 4, state="ruled-out", why="BLIS proves the setting has no effect",
         evidence=[ev])
    send(w, cur, after="BLIS's answer")
    assert next(x for x in rows(w) if x["id"] == 4)["state"] == "ruled-out"


def test_sim_check_file_is_refused_for_a_lead_with_no_setting(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no effect")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    with pytest.raises(exits.ExitError, match="is about traffic.*Nothing was written"):
        exits.sim_check_file(w.ws, w.case_id, lead=1, tools=w.tools())
    assert not (w.study() / exits.SIM_CHECK_DIR).exists()


def test_the_sim_check_command_is_wired(world, monkeypatch, capsys):
    w = world
    fakes(monkeypatch, answer="no effect")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    a = run_case_command(w.ws, ["ascender", "case", "sim-check", w.case_id, "--lead", "4"])
    assert a.func(a) == 0
    out = capsys.readouterr().out
    assert f"lead 4 ({SETTING}): no effect" in out
    assert "written: sim-check/lead-4.json" in out and "rule lead 4 out" in out
    a = run_case_command(w.ws, ["ascender", "case", "sim-check", w.case_id, "--lead", "4",
                                "--json"])
    assert a.func(a) == 0
    assert json.loads(capsys.readouterr().out)["answer"] == "no effect"


@pytest.mark.parametrize("setting, answer", [("made_up_unproven", "not established"),
                                             ("max_num_seqs", "yes"),
                                             ("made_up_unmodelled", "no")])
def test_sim_check_file_writes_only_blis_s_proof_of_no_effect(world, setting, answer):
    """Only "no effect" rules a lead out. BLIS's "has no effect, but not
    proven" (inert_unproven) is not established: its file would hold the
    words "no effect", and the leads check would take it as the proof."""
    w = world
    _running(w)
    cur = copy.deepcopy(LEADS)
    cur[3]["setting"] = setting
    send(w, cur, after="the first list")
    with pytest.raises(exits.ExitError) as exc:
        exits.sim_check_file(w.ws, w.case_id, lead=4, tools=w.tools())
    text = str(exc.value)
    assert f"sim_check says '{answer}' for {setting}, not \"no effect\"" in text
    assert "Nothing was written" in text
    assert not (w.study() / exits.SIM_CHECK_DIR).exists()


def test_a_setup_gap_is_no_answer_so_every_exit_that_reads_it_is_refused(world, tmp_path):
    """No BLIS field list on this machine is not "the simulator can't model
    it": naming the idea untested, the rung 3 hand-off, the simulator run and
    the sim-check file are each refused, saying to run `ascender sim facts`."""
    w = world
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    tools = w.tools(ASCENDER_BLIS_FACTS=str(tmp_path / "missing.json"))
    with pytest.raises(store.CaseError) as exc:
        exits.untested(w.ws, w.case_id, lead=4, by="t", tools=tools)
    assert "sim_check could not answer" in str(exc.value)
    assert "ascender sim facts" in str(exc.value)
    assert not _case(w).get("untested")
    (w.ws / "objective.yaml").write_text(yaml.safe_dump({"goals": []}))
    for to, more in (("rung3", {"rung3_case": _r3()}),
                     ("simulator", {"measured": cite(w, "onset", 2.5)})):
        refused(lambda: stages.escalate(w.ws, w.case_id, to=to, lead=4, by="t", tools=tools,
                                        **more),
                "sim_check could not answer", "ascender sim facts")
    assert _case(w)["stage"] == "run"
    assert not (w.study() / "sim2real" / "rung3-case.json").exists()
    with pytest.raises(exits.ExitError, match="sim_check could not answer"):
        exits.sim_check_file(w.ws, w.case_id, lead=4, tools=tools)


def test_the_lead_s_value_goes_to_sim_check_and_its_warning_into_the_draft(world,
                                                                             monkeypatch):
    """End to end with the real sim_check: the lead names the value it would
    set, BLIS was not tested on it, so the exit keeps the warning, and the
    round's draft answer is refused until it carries it."""
    w = world
    monkeypatch.setattr(exits, "twin_gap", lambda ws, case: None)
    _running(w)
    cur = copy.deepcopy(LEADS)
    cur[3]["value"] = "8192"
    send(w, cur, after="the first list")
    _sim(w)
    esc = _case(w)["escalation"]
    warn = esc["sim_check"]["warnings"]
    assert esc["sim_check"]["value"] == "8192" and len(warn) == 1
    assert "8192 is in the range 512 and up" in warn[0]
    req = json.loads((w.ws / esc["request"]).read_text())
    assert req["lead"]["value"] == "8192" and req["sim_check"]["warnings"] == warn
    SR.turn_on(w.ws, who="Avery", environ={})
    w.write_plan(rung=2, extra=SIM_PLAN)
    assert stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())["state"] == \
        "approved-under-rule"
    d = w.study() / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps(ANSWER))
    refused(lambda: stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools()),
            "does not carry each warning sim_check gave", warn[0])
    (d / "answer.json").write_text(json.dumps(dict(ANSWER, caveats=[warn[0]])))
    # The standing rule is on, so the draft is also approved under it.
    assert stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())["state"] == \
        "approved-under-rule"


def test_a_rung_2_plan_whose_setting_sim_check_cant_answer_is_refused(world, tmp_path):
    w = world
    assert stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "opened"
    w.write_plan(rung=2, extra=SIM_PLAN)
    tools = w.tools(ASCENDER_BLIS_FACTS=str(tmp_path / "missing.json"))
    refused(lambda: stages.record_plan(w.ws, w.case_id, by="t", tools=tools),
            f"rung 2: sim_check could not answer for '{SETTING}'", "ascender sim facts")


def test_a_warning_from_sim_check_goes_with_the_exit(world, monkeypatch):
    w = world
    monkeypatch.setattr(study_tools.StudyTools, "sim_check", lambda self, s, value=None: {
        "setting": s, "answer": "yes", "why": "made-up yes", "field": "max_num_seqs",
        "warnings": ["4 is outside the values BLIS was tested on"]})
    monkeypatch.setattr(exits, "twin_gap", lambda ws, case: None)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    _sim(w)
    esc = _case(w)["escalation"]
    req = json.loads((w.ws / esc["request"]).read_text())
    assert req["sim_check"]["warnings"] == ["4 is outside the values BLIS was tested on"]
    assert req["sim_check"]["field"] == "max_num_seqs"


# --------------------------------------------------------------------------- #
# More missing conditions, one test each
# --------------------------------------------------------------------------- #


def _no_floor(monkeypatch):
    from ascender import survey
    monkeypatch.setattr(survey, "floor_due", lambda ws, case: None)


def _entry(w):
    return M.next_steps(w.ws, case_id=w.case_id)["findings"][0]


def test_a_fact_about_a_vetoed_lead_is_refused(world):
    w = world
    _running(w)
    closed(w)
    leads.mark(w.ws, w.case_id, 6, "veto", who="Avery", source="chat", environ={})
    refused(lambda: _ask(w), "lead 6 (what the team changed that day), which the owner vetoed",
            "asking the owner for a value is refused")


def test_spotlights_is_refused_when_the_lead_is_not_a_code_lead(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    send(w, mark(w, rows(w), 3, cost="saved-data"))
    refused(lambda: _spot(w), "the lead is a code lead", "costs saved-data",
            "Nothing was written")
    assert not (w.study() / "exits").exists()


def test_spotlights_is_refused_with_no_leads_list(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    refused(lambda: _spot(w), "the finding has no leads list")


def test_spotlights_is_refused_when_the_study_has_no_checkout(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["studies"][0]["checkout"] = None
    q.save(c)
    refused(lambda: _spot(w), "the study has no checkout to find module picker in")


def test_spotlights_is_refused_for_a_lead_ruled_out(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w)                                   # lead 3 is ruled out
    refused(lambda: _spot(w), "lead 3 (the router's picker) is ruled out")


def test_spotlights_is_refused_for_a_vetoed_lead(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    leads.mark(w.ws, w.case_id, 3, "veto", who="Avery", source="chat", environ={})
    refused(lambda: _spot(w), "lead 3 (the router's picker) is vetoed")


# Spotlights: each of the four other kinds of cause is cleared first (a
# kind with no lead at all is not cleared).

#: The owner's example: traffic and router leads, and the code lead (3).
CODE_ONLY = [
    lead("the senders' mix", "traffic"),
    lead("how evenly the router spreads work", "router"),
    lead("the router's picker", "router", cost="code", module="picker",
         look_for="how it weighs each server"),
]
OTHER_KINDS = {
    "hardware": lead("the GPUs on the slow nodes", "hardware"),
    "software-settings": lead("the batch size setting", "software-settings"),
    "measurement": lead("how the latency is counted", "measurement"),
}


def _kind_out(w, kind, value=None):
    value = 7.0 + list(exits.SPOTLIGHTS_KINDS).index(kind) if value is None else value
    return {"kind": kind, "why": f"the {kind} check shows nothing off",
            "evidence": [cite(w, f"kind-{kind}", value)]}


def _spot_code(w):
    """Spotlights for the code lead (the router's picker), by its id."""
    lid = next(x["id"] for x in rows(w) if x["look"] == "the router's picker")
    return stages.escalate(w.ws, w.case_id, to="spotlights", lead=lid, by="t",
                           tools=w.tools())


def _rule_out(w, ids, **fields):
    cur = rows(w)
    for lid in ids:
        mark(w, cur, lid, **(fields or {"state": "ruled-out",
                                         "why": f"lead {lid}'s check shows nothing off"}))
    send(w, cur, after="the checks of the other kinds")


def test_spotlights_is_refused_when_three_kinds_have_no_lead(world, monkeypatch):
    # The owner's example: traffic and router ruled out, a code lead, and no
    # hardware, software-settings or measurement lead.
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(CODE_ONLY), after="the first list")
    _rule_out(w, (1, 2))
    text = refused(lambda: _spot_code(w), "these 3 are not",
                   "hardware (no lead of this kind; no \"kinds_ruled_out\" entry for it)",
                   "software-settings (no lead of this kind",
                   "measurement (no lead of this kind",
                   "rule out a lead of that kind (or mark it blocked)",
                   "add a \"kinds_ruled_out\" entry", "citing a file", "Nothing was written")
    assert "traffic (" not in text and "router (" not in text
    assert _case(w)["stage"] == "run" and not _events(w, "escalated")
    assert not (w.study() / "exits").exists()


@pytest.mark.parametrize("state", [
    {"state": "ruled-out", "why": "its check shows nothing off"},
    {"state": "blocked", "blocked": "needs-go", "why": "it needs a go"},
])
def test_each_kind_is_cleared_by_a_lead_ruled_out_or_blocked(world, monkeypatch, state):
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(CODE_ONLY) + copy.deepcopy(list(OTHER_KINDS.values())),
         after="the first list")
    _rule_out(w, (1, 2))
    _rule_out(w, (4, 5, 6), **state)
    assert _spot_code(w)["state"] == "escalated"


@pytest.mark.parametrize("missing", exits.SPOTLIGHTS_KINDS)
def test_a_kind_with_no_lead_is_named_alone(world, monkeypatch, missing):
    w = world
    fakes(monkeypatch)
    _running(w)
    rest = [x for k, x in OTHER_KINDS.items() if k != missing]
    first = [x for x in CODE_ONLY if x["kind"] != missing] + rest
    send(w, copy.deepcopy(first), after="the first list")
    cur = rows(w)
    for x in cur:
        if x["kind"] != "router" or x["cost"] != "code":
            mark(w, cur, x["id"], state="ruled-out", why="its check shows nothing off")
    send(w, cur, after="the checks of the other kinds")
    text = refused(lambda: _spot_code(w), "this one is not: "
                   f"{missing} (no lead of this kind; no \"kinds_ruled_out\" entry for it)")
    assert not any(f"{k} (" in text for k in exits.SPOTLIGHTS_KINDS if k != missing)


def test_each_kind_is_cleared_by_a_kinds_ruled_out_entry_with_evidence(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    code = [x for x in CODE_ONLY if x["kind"] == "router"]
    send_doc = {"after": "the first list", "leads": copy.deepcopy(code),
                "kinds_ruled_out": [_kind_out(w, k) for k in exits.SPOTLIGHTS_KINDS]}
    leads.update(w.ws, w.case_id, send_doc, by="t", probe=False)
    # A later update that leaves "kinds_ruled_out" out keeps them, with the
    # study each file was cited from.
    _rule_out(w, (1,))
    doc = leads.read(w.ws, w.case_id)
    assert [k["kind"] for k in doc["kinds_ruled_out"]] == list(exits.SPOTLIGHTS_KINDS)
    study = str(w.study().resolve().relative_to(w.ws.resolve()))
    assert all(e["root"] == study for k in doc["kinds_ruled_out"] for e in k["evidence"])
    assert _spot_code(w)["state"] == "escalated"


@pytest.mark.parametrize("how", ["changed", "gone"])
@pytest.mark.parametrize("kind", exits.SPOTLIGHTS_KINDS)
def test_a_kinds_ruled_out_entry_whose_evidence_fails_does_not_count(world, monkeypatch, kind,
                                                                     how):
    w = world
    fakes(monkeypatch)
    _running(w)
    code = [x for x in CODE_ONLY if x["kind"] == "router"]
    leads.update(w.ws, w.case_id, {
        "after": "the first list", "leads": copy.deepcopy(code),
        "kinds_ruled_out": [_kind_out(w, k) for k in exits.SPOTLIGHTS_KINDS]},
        by="t", probe=False)
    _rule_out(w, (1,))
    # The file the entry cites no longer holds its value (or is gone).
    f = w.study() / "checks" / f"kind-{kind}.json"
    if how == "gone":
        f.unlink()
    else:
        cite(w, f"kind-{kind}", 99.5)
    text = refused(lambda: _spot_code(w), "this one is not: "
                   f"{kind} (no lead of this kind; its \"kinds_ruled_out\" entry does not "
                   f"count: checks/kind-{kind}.json",
                   "the file is not there" if how == "gone" else "does not hold the value",
                   "Nothing was written")
    assert not any(f"{k} (" in text for k in exits.SPOTLIGHTS_KINDS if k != kind)


def test_a_vetoed_lead_does_not_clear_its_kind(world, monkeypatch):
    # The owner's veto means "do not run it": it neither stops the exit (as
    # before) nor clears its kind.
    w = world
    fakes(monkeypatch)
    _running(w)
    first = copy.deepcopy(CODE_ONLY) + [copy.deepcopy(OTHER_KINDS["hardware"])]
    leads.update(w.ws, w.case_id, {
        "after": "the first list", "leads": first,
        "kinds_ruled_out": [_kind_out(w, k) for k in ("software-settings", "measurement")]},
        by="t", probe=False)
    _rule_out(w, (1, 2))
    leads.mark(w.ws, w.case_id, 4, "veto", who="Avery", source="chat", environ={})
    text = refused(lambda: _spot_code(w), "this one is not: hardware (lead 4 is vetoed, which "
                   "clears nothing; no \"kinds_ruled_out\" entry for it)")
    assert "(the GPUs on the slow nodes) is open" not in text
    # A kinds_ruled_out entry for it clears it.
    leads.update(w.ws, w.case_id, {
        "after": "the hardware check", "leads": rows(w),
        "kinds_ruled_out": [_kind_out(w, k) for k in ("software-settings", "measurement",
                                                       "hardware")]},
        by="t", probe=False)
    assert _spot_code(w)["state"] == "escalated"


def test_an_entry_is_checked_from_the_study_it_was_cited_from(tmp_path):
    ws = tmp_path / "ws"
    for name, value in (("a", 3.0), ("b", 4.0)):
        d = ws / "studies" / name / "checks"
        d.mkdir(parents=True)
        (d / "x.json").write_text(json.dumps({"facts": [{"value": value}]}))
    entry = {"kind": "hardware", "why": "the GPU check shows nothing off",
             "evidence": [{"file": "checks/x.json", "value": 3.0, "root": "studies/a"}]}
    later = ws / "studies" / "b"
    assert leads.kind_ruled_out_problem(entry, ws, later) is None
    no_root = dict(entry, evidence=[{"file": "checks/x.json", "value": 3.0}])
    assert "does not hold the value" in leads.kind_ruled_out_problem(no_root, ws, later)
    assert "\"why\"" in leads.kind_ruled_out_problem(dict(entry, why=""), ws, later)
    assert "cites no file" in leads.kind_ruled_out_problem(dict(entry, evidence=[]), ws, later)


def test_an_entry_sent_again_keeps_the_study_it_was_cited_from(tmp_path):
    # Round A cites the hardware fact in studies/a; round B sends the same
    # entry again, spelled as before, and adds one more file from studies/b.
    ws = tmp_path / "ws"
    for name, files in (("a", {"x": 3.0}), ("b", {"x": 4.0, "y": 5.0})):
        d = ws / "studies" / name / "checks"
        d.mkdir(parents=True)
        for f, value in files.items():
            (d / f"{f}.json").write_text(json.dumps({"facts": [{"value": value}]}))
    x = {"file": "checks/x.json", "value": 3.0}
    hw = {"kind": "hardware", "why": "the GPU check shows nothing off", "evidence": [x]}
    first = leads.check_leads(
        {"after": "the first list", "leads": copy.deepcopy(CODE_ONLY),
         "kinds_ruled_out": [copy.deepcopy(hw)]},
        None, ws / "studies" / "a", saved=lambda d: False, root_name="studies/a", top=ws)
    assert first["kinds_ruled_out"][0]["evidence"][0]["root"] == "studies/a"
    last = {"leads": first["leads"], "kinds_ruled_out": first["kinds_ruled_out"],
            "study": "studies/a"}
    again = dict(copy.deepcopy(hw), evidence=[dict(x), {"file": "checks/y.json", "value": 5.0}])
    second = leads.check_leads(
        {"after": "round B", "leads": copy.deepcopy(first["leads"]),
         "kinds_ruled_out": [again]},
        last, ws / "studies" / "b", saved=lambda d: False, root_name="studies/b", top=ws)
    entry = second["kinds_ruled_out"][0]
    assert [e["root"] for e in entry["evidence"]] == ["studies/a", "studies/b"]
    # The exit reads each file from its own study, so the entry still counts.
    assert leads.kind_ruled_out_problem(entry, ws, ws / "studies" / "b") is None


def test_an_old_entry_sent_again_as_it_was_keeps_its_study(tmp_path):
    # Round A rules hardware out from studies/a; round B sends that entry
    # again as it was. Its item keeps studies/a (and is not read from
    # studies/b, whose file holds another value); the same file and value
    # under another kind is cited from studies/b.
    ws = tmp_path / "ws"
    for name, value in (("a", 3.0), ("b", 4.0)):
        d = ws / "studies" / name / "checks"
        d.mkdir(parents=True)
        (d / "x.json").write_text(json.dumps({"facts": [{"value": value}]}))
    hw = {"kind": "hardware", "why": "the GPU check shows nothing off",
          "evidence": [{"file": "checks/x.json", "value": 3.0}]}
    first = leads.check_leads(
        {"after": "the first list", "leads": copy.deepcopy(CODE_ONLY),
         "kinds_ruled_out": [copy.deepcopy(hw)]},
        None, ws / "studies" / "a", saved=lambda d: False, root_name="studies/a", top=ws)
    last = {"leads": first["leads"], "kinds_ruled_out": first["kinds_ruled_out"],
            "study": "studies/a"}
    ms = {"kind": "measurement", "why": "the counts match",
          "evidence": [{"file": "checks/x.json", "value": 4.0}]}
    second = leads.check_leads(
        {"after": "round B", "leads": copy.deepcopy(first["leads"]),
         "kinds_ruled_out": [copy.deepcopy(hw), ms]},
        last, ws / "studies" / "b", saved=lambda d: False, root_name="studies/b", top=ws)
    got = {k["kind"]: [e["root"] for e in k["evidence"]] for k in second["kinds_ruled_out"]}
    assert got == {"hardware": ["studies/a"], "measurement": ["studies/b"]}
    for k in second["kinds_ruled_out"]:
        assert leads.kind_ruled_out_problem(k, ws, ws / "studies" / "b") is None


def test_an_entry_with_no_study_says_to_cite_the_fact_again(world, monkeypatch):
    # An entry saved before entries named their study is read from the
    # list's last study; when its file is not there, the refusal says what
    # to do.
    w = world
    fakes(monkeypatch)
    _running(w)
    code = [x for x in CODE_ONLY if x["kind"] == "router"]
    leads.update(w.ws, w.case_id, {
        "after": "the first list", "leads": copy.deepcopy(code),
        "kinds_ruled_out": [_kind_out(w, k) for k in exits.SPOTLIGHTS_KINDS]},
        by="t", probe=False)
    _rule_out(w, (1,))
    # Made like an old entry: its items name no study, and the list's last
    # study does not hold the file.
    p = leads.leads_path(w.ws, w.case_id)
    doc = json.loads(p.read_text())
    for k in doc["kinds_ruled_out"]:
        if k["kind"] == "hardware":
            for e in k["evidence"]:
                e.pop("root")
    p.write_text(json.dumps(doc, indent=1))
    (w.study() / "checks" / "kind-hardware.json").unlink()
    refused(lambda: _spot_code(w), "this one is not: hardware",
            "the file is not there", "the entry names no study",
            "cite the fact again from a file in this study")


def test_after_the_loop_limit_a_kind_is_ruled_out_with_a_file_the_list_cites(world,
                                                                           monkeypatch):
    # An entry whose evidence is a file the leads list already cites is no
    # new fact: an update without "ran" adds it, also once the loop has no
    # step left. One that cites a new file still needs a loop step.
    w = world
    fakes(monkeypatch)
    _running(w, extra=LOOP_PLAN.format(steps=1, captures=3))
    _loop_send(w, copy.deepcopy(CODE_ONLY), after="the first list")
    cur = rows(w)
    mark(w, cur, 1, state="ruled-out", why="the mix is the same")
    _loop_send(w, cur, ran=1)
    assert exits.loop_stopped(w.ws, _case(w))["stop"] == "steps"
    text = refused(lambda: _spot_code(w), "these 3 are not",
                   "an update without \"ran\" may add an entry whose evidence is a file the "
                   "leads list already cites", "no loop step is needed")
    cited = {"file": "checks/lead-1.json", "value": 2.0}       # lead 1's own fact
    known = [{"kind": k, "why": f"the mix check also shows the {k} is as before",
              "evidence": [dict(cited)]} for k in ("hardware", "software-settings")]
    with pytest.raises(store.CaseError, match="with a file the list does not cite yet "
                                              r"\(measurement\)"):
        leads.update(w.ws, w.case_id, {"after": "x", "leads": rows(w),
                                       "kinds_ruled_out": known + [_kind_out(w, "measurement")]},
                     by="t", probe=False)
    assert leads.read(w.ws, w.case_id)["kinds_ruled_out"] == []
    known.append({"kind": "measurement", "why": "the mix check counts every request",
                  "evidence": [{"file": "./checks/lead-1.json", "value": 2.0}]})
    res = leads.update(w.ws, w.case_id, {"after": "the mix check rules out three kinds",
                                         "leads": rows(w), "kinds_ruled_out": known},
                       by="t", probe=False)
    assert res["state"] == "updated" and res["loop"] is None
    assert _case(w)["loop"]["steps"] == 1
    # A value the file does not hold is still refused.
    bad = copy.deepcopy(known) + [{"kind": "traffic", "why": "x",
                                   "evidence": [{"file": "checks/lead-1.json", "value": 9.5}]}]
    with pytest.raises(store.CaseError, match="does not hold the value 9.5"):
        leads.update(w.ws, w.case_id, {"after": "x", "leads": rows(w),
                                       "kinds_ruled_out": bad}, by="t", probe=False)
    assert _spot_code(w)["state"] == "escalated"


def test_after_the_loop_limit_a_blocked_lead_clears_a_kind(world, monkeypatch):
    # Once the loop has no step left, neither a "ran" step nor a new
    # kinds_ruled_out entry is taken: a lead of that kind marked blocked
    # (needs-go) clears it.
    w = world
    fakes(monkeypatch)
    _running(w, extra=LOOP_PLAN.format(steps=1, captures=3))
    _loop_send(w, copy.deepcopy(CODE_ONLY), after="the first list")
    cur = rows(w)
    mark(w, cur, 1, state="ruled-out", why="the mix is the same")
    _loop_send(w, cur, ran=1)
    text = refused(lambda: _spot_code(w), "these 3 are not", "Once the loop has no step left",
                   "\"blocked\": \"needs-go\"")
    assert "four kinds of cause besides the code" not in text
    cur = rows(w)
    with pytest.raises(store.CaseError, match="only a loop step"):
        leads.update(w.ws, w.case_id, {"after": "x", "leads": cur,
                                       "kinds_ruled_out": [_kind_out(w, "hardware")]},
                     by="t", probe=False)
    with pytest.raises(store.CaseError, match="no more loop steps"):
        _loop_send(w, cur, ran=2)
    cur += [dict(copy.deepcopy(x), state="blocked", blocked="needs-go",
                 why="the loop stopped at its limit; a new round can run it")
            for x in OTHER_KINDS.values()]
    _loop_send(w, cur, after="the loop stopped")
    assert _spot_code(w)["state"] == "escalated"


@pytest.mark.parametrize("module", ["*", "pkg/*", ".", "./picker.go", "pick?r.go", "[p]"])
def test_a_module_must_name_one_folder_or_file(world, module):
    w = world
    _running(w)
    cur = copy.deepcopy(LEADS)
    cur[2]["module"] = module
    with pytest.raises(store.CaseError) as exc:
        send(w, cur, after="the first list")
    assert "never an absolute path, a pattern" in str(exc.value)


def test_a_spotlights_round_runs_the_search_after_the_owners_go(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _no_floor(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    res = _spot(w)
    w.write_plan(extra="methods: [code-reading, spotlights-static]")
    out = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    _go(w, out["item_id"])
    assert _case(w)["stage"] == "run"
    e = _entry(w)
    assert e["step"] == "launch", e
    assert "Spotlights search of the code for lead 3" in e["agent_work"]
    assert res["request"] in e["agent_work"]
    assert f"ascender case ask-launch {w.case_id} --prep P" in e["agent_work"]
    # The same exit can't start again from the round it started.
    before = len(_case(w)["rounds"])
    refused(lambda: _spot(w), "this round was started for it", "Nothing was written")
    assert len(_case(w)["rounds"]) == before


def test_the_owner_may_send_an_escalated_plan_back_without_it(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    _spot(w)
    w.write_plan(extra="methods: [code-reading, spotlights-static]")
    stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    stages.review_plan(w.ws, w.case_id, "rework", source="chat", who="Avery",
                       note="no Spotlights; read the code by hand", environ={})
    c = _case(w)
    assert c["escalation"]["sent_back"]["by"] == "Avery"
    ev = [e for e in _events(w, "plan-reworked")][-1]
    assert ev["detail"]["escalation_sent_back"] == "spotlights"
    # With the rule on, a plan that still names Spotlights asks the owner (D4).
    SR.turn_on(w.ws, who="Avery", environ={})
    w.write_plan(extra="methods: [code-reading, spotlights-static]")
    out = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    assert out["state"] == "drafted" and any("never the standing rule" in x
                                             for x in out["why"])
    # A plan without Spotlights is recorded, and approved under the rule.
    w.write_plan(extra="methods: [code-reading]")
    out = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    assert out["state"] == "approved-under-rule", out


def test_rung3_is_refused_when_the_case_changes_another_setting(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    r3 = _r3()
    r3["setting"]["name"] = "chunk-size"
    refused(lambda: _rung3(w, r3=r3), "the rung 3 case changes chunk-size, not the lead's "
            f"setting {SETTING}")
    assert not (w.study() / "sim2real").exists()


def test_rung3_is_refused_without_the_objective_file(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    refused(lambda: stages.escalate(w.ws, w.case_id, to="rung3", lead=4, by="t",
                                    rung3_case=_r3(), tools=w.tools()),
            "the evidence check needs the goals")


def test_rung3_is_refused_when_its_goal_is_for_another_pool(world, monkeypatch):
    w = world
    fakes(monkeypatch, answer="no")
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    r3 = _r3()
    r3["goal"]["pool"] = "p9"
    refused(lambda: _rung3(w, r3=r3), "rung3_case.goal.pool is 'p9', not this finding's")


def test_escalate_is_refused_before_the_run(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    refused(lambda: _spot(w), "is at open, not run")


def test_escalate_is_refused_from_a_study_that_is_not_rung_1(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["rung"] = 2
    q.save(c)
    refused(lambda: _spot(w), "starts a new round from a rung 1 study", "at rung 2")


def test_escalate_is_refused_while_a_launch_is_in_flight(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["launches"] = [{"inv_id": "inv-made-up", "state": "running"}]
    q.save(c)
    refused(lambda: _spot(w), "has a launch in flight (inv-made-up)")


def test_a_rung_2_round_first_run_under_the_limit_starts_under_the_rule(world, monkeypatch):
    """escalate --to simulator, the plan approved under the rule's plan step,
    then ask_launch under its launch step: the finding's first run, under the
    cost limit, starts with no go."""
    from ascender.seams import approvals as approvals_mod
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    _sim(w)
    SR.turn_on(w.ws, who="Avery", environ={})
    doc = yaml.safe_load((w.ws / "cluster.yaml").read_text())
    doc["guide"] = {"free_run_limit": {"hours": 1, "dollars": 5}}
    (w.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    p = w.write_plan(rung=2, extra=SIM_PLAN)
    p.write_text(p.read_text().replace(
        'cost_estimate: "none at rung 1; a fake launch costs nothing"',
        'cost_estimate: "about 10 min, $1"'))
    assert stages.record_plan(w.ws, w.case_id, by="t",
                              tools=w.tools())["state"] == "approved-under-rule"
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    assert res["state"] == "approved-under-rule" and res["launched"], res
    w.wait_done(w.study(), res["launched"]["inv_id"])


def test_study_tools_methods_reads_doctor_for_a_checkout(tmp_path, monkeypatch):
    import os
    import shutil
    import sys
    from phase4_fakes import make_clone
    clone, _commit = make_clone(tmp_path / "repo")
    # doctor reads no config and finds no engine of this machine: a temp
    # home and config folder, and a PATH of the system folders, git's and
    # this Python's only (as tests/investigation/test_doctor_inprocess.py).
    for name in ("home", "cfg"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", os.pathsep.join(dict.fromkeys(
        [*os.defpath.split(os.pathsep), os.path.dirname(shutil.which("git")),
         os.path.dirname(sys.executable)])))
    tools = study_tools.StudyTools(workspace=tmp_path)
    got = tools.methods(clone)
    assert exits.SPOTLIGHTS_METHOD in got
    assert "available" in got[exits.SPOTLIGHTS_METHOD]
    (tmp_path / "plain").mkdir()
    with pytest.raises(study_tools.ToolError, match="not inside a git repo"):
        tools.methods(tmp_path / "plain")


# --------------------------------------------------------------------------- #
# The fact exit after the loop stopped at a limit
# --------------------------------------------------------------------------- #


LOOP_PLAN = ("methods: [saved-data, code-reading, telemetry-snapshot]\n"
             "loop_limits: {{steps: {steps}, captures: {captures}}}")
PERSON = lead("what the team changed that day", "software-settings", cost="person",
              state="blocked", blocked="needs-person", why="only the team knows")


def _loop_send(w, cur, ran=None, after="a loop step"):
    doc = {"after": after, "leads": cur}
    if ran is not None:
        doc["ran"] = ran
    return leads.update(w.ws, w.case_id, doc, by="t", probe=False)


def _limit_ask(w, not_run=(2,)):
    """After a limit stop: refused while the leads the loop did not run are
    open, with the way out (mark them needs-go); asked once they are."""
    text = refused(lambda: _ask(w, lead_id=3), "lead 2 (the GPUs on the slow nodes) is still "
                   "open", "so it can't run", "`blocked: needs-go`", "Nothing was written")
    cur = rows(w)
    for lid in not_run:
        mark(w, cur, lid, state="blocked", blocked="needs-go",
             why="the loop stopped at its limit; a new round can run it")
    _loop_send(w, cur, after="the loop stopped")
    path, _c = _ask(w, lead_id=3)
    body = path.read_text()
    assert "## Not run in this round" in body
    assert "lead 2 (the GPUs on the slow nodes)" in body
    assert "Every other lead is closed." in body and ", 0 open)" in body
    return text, body


def test_a_fact_is_asked_after_the_loop_stopped_at_its_step_limit(world):
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=1, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware"), dict(PERSON)],
               after="the first list")
    cur = rows(w)
    mark(w, cur, 1, state="ruled-out", why="the mix is the same")
    _loop_send(w, cur, ran=1)
    assert exits.loop_stopped(w.ws, _case(w))["stop"] == "steps"
    text, body = _limit_ask(w)
    assert "did 1 of 1 steps" in text and "did 1 of 1 steps" in body


def test_a_fact_is_asked_after_a_step_with_no_new_fact(world):
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=8, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware"), dict(PERSON)],
               after="the first list")
    # The step only adds an open lead: no new fact, no lead settled.
    _loop_send(w, rows(w) + [lead("the prompt lengths", "traffic")], ran=1,
               after="the mix check: nothing either way, and a new idea")
    assert exits.loop_stopped(w.ws, _case(w))["stop"] == "no-new-fact"
    _limit_ask(w, not_run=(1, 2, 4))


def test_a_fact_is_asked_after_the_loop_reached_its_capture_limit(world):
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=8, captures=0))
    _loop_send(w, [lead("the senders' mix", "traffic", cost="capture"),
                   lead("the GPUs on the slow nodes", "hardware", cost="capture"),
                   dict(PERSON)], after="the first list")
    assert exits.loop_stopped(w.ws, _case(w))["stop"] == "captures"
    _limit_ask(w, not_run=(1, 2))


def test_before_a_limit_an_open_lead_still_stops_the_ask(world):
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=8, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware"), dict(PERSON)],
               after="the first list")
    assert exits.loop_stopped(w.ws, _case(w)) is None
    refused(lambda: _ask(w, lead_id=3), "lead 1 (the senders' mix) is still open",
            "run it, or mark it with why")


def test_try_again_with_no_open_lead_starts_from_the_lead_it_was_about(world):
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=1, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware"), dict(PERSON)],
               after="the first list")
    cur = rows(w)
    mark(w, cur, 1, state="ruled-out", why="the mix is the same")
    _loop_send(w, cur, ran=1)
    # While lead 2 is open, the new round starts from it.
    assert leads.try_again_text(w.ws, w.case_id, None, "Why are some servers slow?",
                                about=[3]) == (
        "Try again, starting with lead 2: the GPUs on the slow nodes", 2)
    _limit_ask(w)
    # Every lead closed: from the lead the question was about, still short.
    assert leads.try_again_text(w.ws, w.case_id, None, "Why are some servers slow?",
                                about=[3]) == (
        "Try again, starting with lead 3: what the team changed that day", 3)
    assert leads.try_again_text(w.ws, w.case_id, None, "Why are some servers slow?") == (
        "Try again: Why are some servers slow?", None)


def _at_verdict(w):
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["stage"] = "verdict"
    q.save(c)
    return c


def _try_again(w, c, **kw):
    return stages.ask_try_again(w.ws, c, key=kw.pop("key", "cant-tell"), question="Q?",
                                why="W", by="t", **kw)


def test_try_again_after_a_limit_stop_with_no_person_lead_is_about_the_leads_not_run(world):
    """The loop stopped at its step limit with a cheap lead left, and no
    lead only a person knows: whether to try again is asked about the lead
    the loop did not run, so a new round can run it."""
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=1, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware")],
               after="the first list")
    cur = rows(w)
    mark(w, cur, 1, state="ruled-out", why="the mix is the same")
    _loop_send(w, cur, ran=1)
    assert exits.loop_stopped(w.ws, _case(w))["stop"] == "steps"
    c = _at_verdict(w)
    refused(lambda: _try_again(w, c), "lead 2 (the GPUs on the slow nodes) is still open",
            "`blocked: needs-go`")
    cur = rows(w)
    mark(w, cur, 2, state="blocked", blocked="needs-go",
         why="the loop stopped at its limit; a new round can run it")
    _loop_send(w, cur, after="the loop stopped")
    c = _case(w)
    # A value is still asked only about a lead only a person knows.
    refused(lambda: _ask(w, lead_id=2), "blocked because only a person knows it")
    path, _evs = _try_again(w, c)
    body = path.read_text()
    assert c["blind_spots"][-1]["about_leads"] == [2]
    assert "whether to try again for lead 2 (the GPUs on the slow nodes)" in body
    assert "## Not run in this round" in body and "did 1 of 1 steps" in body
    assert "A new round can run it." in body
    assert leads.try_again_text(w.ws, w.case_id, None, "Why are some servers slow?",
                                about=[2]) == (
        "Try again, starting with lead 2: the GPUs on the slow nodes", 2)


def test_an_unattended_cant_tell_after_a_limit_stop_asks_the_owner(world):
    from ascender import unattended
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=1, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware")],
               after="the first list")
    cur = rows(w)
    mark(w, cur, 1, state="ruled-out", why="the mix is the same")
    _loop_send(w, cur, ran=1)
    _loop_send(w, mark(w, rows(w), 2, state="blocked", blocked="needs-go",
                       why="the loop stopped at its limit"), after="the loop stopped")
    _at_verdict(w)
    with pytest.raises(unattended.Refused) as exc:
        stages.verdict(w.ws, w.case_id, level="cant-tell", reason="R", by="t",
                       missing=["m"], environ={"ASCENDER_UNATTENDED": "1"})
    assert "the owner is asked instead" in str(exc.value)
    assert _case(w)["blind_spots"][-1]["about_leads"] == [2]


def test_try_again_is_about_a_capture_the_standing_rule_does_not_cover(world):
    """No limit stop: the loop can't run a capture lead in this round
    because the standing rule does not cover capture. Marked needs-go, the
    owner is asked whether to try again, and told how a new round runs it."""
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=8, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"),
                   lead("each slow server's own series", "hardware", cost="capture")],
               after="the first list")
    _loop_send(w, mark(w, rows(w), 1, state="ruled-out", why="the mix is the same"), ran=1)
    st = exits._loop_now(w.ws, _case(w))
    assert st["stop"] == "no-lead" and [b["blocked"] for b in st["block"]] == ["needs-go"]
    _loop_send(w, mark(w, rows(w), 2, state="blocked", blocked="needs-go",
                       why="the standing rule does not cover capture"), after="no lead left")
    assert [h["reason"] for h in exits._loop_now(w.ws, _case(w))["held"]] == ["needs-go"]
    c = _at_verdict(w)
    path, _evs = _try_again(w, c)
    body = path.read_text()
    assert c["blind_spots"][-1]["about_leads"] == [2]
    assert "## Not run in this round" in body and "ascender standing-rule on" in body


def test_try_again_is_refused_for_a_needs_go_lead_the_loop_could_run(world):
    """A saved-data lead marked needs-go before any limit: the loop could
    run it, so it is no lead for a new round, and the ask is refused."""
    w = world
    _running(w, extra=LOOP_PLAN.format(steps=8, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware")],
               after="the first list")
    _loop_send(w, mark(w, rows(w), 1, state="ruled-out", why="the mix is the same"), ran=1)
    _loop_send(w, mark(w, rows(w), 2, state="blocked", blocked="needs-go", why="later"),
               after="a mark")
    assert exits._loop_now(w.ws, _case(w))["held"] == []
    c = _at_verdict(w)
    refused(lambda: _try_again(w, c), "no lead is (`blocked: needs-person`)")


# --------------------------------------------------------------------------- #
# A lead the session may run, as the loop sees it
# --------------------------------------------------------------------------- #


def _setup_ready(w, monkeypatch):
    """Loop on; leads 1 and 2 ruled out, lead 3 a person's; lead 4 a capture
    that waited for a setup fix, which is ready now."""
    _running(w, extra=LOOP_PLAN.format(steps=8, captures=3))
    _loop_send(w, [lead("the senders' mix", "traffic"), lead("the GPUs on the slow nodes",
                                                             "hardware"), dict(PERSON)],
               after="the first list")
    for lid in (1, 2):
        _loop_send(w, mark(w, rows(w), lid, state="ruled-out", why="nothing off there"),
                   ran=lid)
    cur = rows(w)
    cur.append(lead("each slow server's own series", "hardware", cost="capture",
                    state="blocked", blocked="needs-setup", need="capture",
                    why="the metrics key is not in the session"))
    _loop_send(w, cur, after="capture is not ready")
    monkeypatch.setattr(preflight, "check_ability",
                        lambda *a, **k: {"ready": True, "why": "made up: ready"})


def test_a_setup_fix_ready_now_stops_the_ask_when_the_loop_may_run_it(world, monkeypatch):
    w = world
    _setup_ready(w, monkeypatch)
    SR.turn_on(w.ws, who="Avery", environ={})          # it covers capture
    refused(lambda: _ask(w, lead_id=3), "no lead the session may run is left open",
            "lead 4 (each slow server's own series) waited for a setup fix (capture)",
            "so run it first")


def test_a_setup_fix_ready_now_the_loop_may_not_run_does_not_stop_the_ask(world, monkeypatch):
    """The rule does not cover capture, so the loop would not run lead 4
    (it needs a go): the ask does not name it as a step to take."""
    w = world
    _setup_ready(w, monkeypatch)
    path, c = _ask(w, lead_id=3)
    assert c["blind_spots"][-1]["about_leads"] == [3]


# --------------------------------------------------------------------------- #
# Spotlights with the standing rule on: the go waits on the owner (D4)
# --------------------------------------------------------------------------- #


def test_move_on_stops_at_the_go_of_a_spotlights_plan_with_the_rule_on(world, monkeypatch):
    w = world
    fakes(monkeypatch)
    _no_floor(monkeypatch)
    _running(w)
    closed(w, keep_open=(3,))
    _spot(w)
    SR.turn_on(w.ws, who="Avery", environ={})
    w.write_plan(extra="methods: [code-reading, spotlights-static]")
    out = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    assert out["state"] == "drafted" and out["item_id"]
    e = _entry(w)
    assert (e["stop"], e["step"], e["may_go_on"]) == ("go", None, False), e
    assert "a go waits on you" in e["why"] and out["item_id"] in e["items"]
    assert stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "already"
    assert _entry(w)["stop"] == "go"


# --------------------------------------------------------------------------- #
# The simulator exit's measured fact, from the command line
# --------------------------------------------------------------------------- #


def test_the_cli_checks_a_measured_number_as_a_number(world, monkeypatch, capsys):
    w = world
    fakes(monkeypatch)
    _running(w)
    send(w, copy.deepcopy(LEADS), after="the first list")
    d = w.study() / "checks"
    d.mkdir(exist_ok=True)
    (d / "1-onset.json").write_text(json.dumps({"day": "2026-01-03", "p95": 12.53}))
    for wrong in ("2", "6", "2.5", "0.4"):
        a = run_case_command(w.ws, ["ascender", "case", "escalate", w.case_id, "--to",
                                    "simulator", "--lead", "4", "--measured",
                                    "checks/1-onset.json", "--value", wrong])
        assert a.func(a) == 1, wrong
        assert f"does not hold the value {wrong}" in capsys.readouterr().out
    assert _case(w)["stage"] == "run"
    a = run_case_command(w.ws, ["ascender", "case", "escalate", w.case_id, "--to",
                                "simulator", "--lead", "4", "--measured",
                                "checks/1-onset.json", "--value", "12.53"])
    assert a.func(a) == 0, capsys.readouterr().out
    assert _case(w)["escalation"]["measured"] == {"file": "checks/1-onset.json",
                                                  "value": 12.53}


def test_cli_value_types_a_number_as_json_would():
    assert exits.cli_value("2") == 2 and exits.cli_value("0.41") == 0.41
    assert exits.cli_value("2026-01-03") == "2026-01-03"
    assert exits.cli_value("true") == "true" and exits.cli_value("NaN") == "NaN"
    assert exits.cli_value(None) is None


def test_an_open_lead_this_round_cant_run_is_named_for_a_new_round(world):
    """The plan's go names no capture method: an open capture lead can't run
    in this round, and the refusal says to mark it needs-go; then whether
    to try again is about it."""
    w = world
    _running(w, extra="methods: [saved-data]\nloop_limits: {steps: 8, captures: 3}")
    _loop_send(w, [lead("the senders' mix", "traffic"),
                   lead("each slow server's own series", "hardware", cost="capture")],
               after="the first list")
    _loop_send(w, mark(w, rows(w), 1, state="ruled-out", why="the mix is the same"), ran=1)
    c = _at_verdict(w)
    refused(lambda: _try_again(w, c), "This round can't run lead 2 (the plan's go names no "
            "`telemetry-snapshot`", "mark it `blocked: needs-go`")
    _loop_send(w, mark(w, rows(w), 2, state="blocked", blocked="needs-go",
                       why="the plan names no capture"), after="no lead left")
    c = _case(w)
    path, _evs = _try_again(w, c)
    assert c["blind_spots"][-1]["about_leads"] == [2]
    assert "A new round whose plan names that method can run it." in path.read_text()
