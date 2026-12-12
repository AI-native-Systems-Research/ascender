"""The cheap loop inside one rung 1 study (the cheap-loop plan, phase 4;
ascender/cases/loop.py).

The agent takes the top open lead the session may run (saved data or code
always; a capture only under the standing rule, with capture ready), runs
it, and sends the leads list with `"ran": N`. Each such update is one loop
step: counted in case.json's `loop`, logged in the plan's step log, one
`loop-step` event. The loop stops on a lead ruled in, when no lead it may
run is left, or at a limit: the steps in a study, the captures for a
finding, a step that cited no new fact. The limits are in cluster.yaml next
to the cost limit (missing: 8 steps, 3 captures; 0: no loop), and the plan
names them with its methods, so the go covers the loop.

Done when: replaying a made-up "some servers slow down" finding, the loop
works the agent's leads, rules out the router and a change, and stops at
the capture lead with a setup item when the key is missing, all unattended.

Made-up workspaces in temp folders (tests/phase4_fakes.World, played by
tests/scheduled_fakes.Session). Made-up leads and check files. Fake env
vars only: the metrics key's env var is unset, or set to a made-up text.
The Prometheus reach check is a fake connect: no network. The only
processes are the fake runtime's own, stopped by World.cleanup.
"""
from __future__ import annotations

import copy
import json
import os

import pytest
import yaml

from ascender import inbox, moving_on as M, preflight, standing_rule as SR, unattended
from ascender.cases import leads, loop, stages, store
from detectors.core import safety
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import BY, Session, turn_on

KEY_ENV = preflight.DEFAULT_TOKEN_ENV
TITLE = "Some servers slow down"
LEDGER = ("methods: [saved-data, code-reading, telemetry-snapshot]\n"
          "loop_limits: {{steps: {steps}, captures: {captures}}}")


class Answers:
    """A fake connect that always answers: no network."""

    def __call__(self, host, port, timeout):
        return None


def setup(w, monkeypatch, *, key=False, limits=None, only=None):
    """The rule on, unattended, a made-up Prometheus URL; the metrics key's
    env var unset (or set to a made-up text with `key`), and no setting the
    capture tool refuses in the session. `limits`: cluster.yaml's
    guide.loop_limits. `only`: the rule covers just those steps."""
    names = [r.name for r in safety.check_environment(os.environ, check_kube=False)]
    for name in names + [KEY_ENV]:
        monkeypatch.delenv(name, raising=False)
        w.env.pop(name, None)
    if key:
        monkeypatch.setenv(KEY_ENV, "made-up-not-a-key")
        w.env[KEY_ENV] = "made-up-not-a-key"
    monkeypatch.setattr(preflight, "connect", Answers())
    # The preflight's test query: a fake that says the key is taken (no network).
    monkeypatch.setattr(preflight, "query", lambda base, var, timeout: {
        "kind": "ok", "status": 200, "detail": ""})
    p = w.ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["prometheus"] = {"url": "https://metrics.made-up.example.invalid"}
    if limits is not None:
        doc["guide"] = {"loop_limits": dict(limits)}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    if only is None:
        turn_on(w)
    else:
        SR.turn_on(w.ws, who="Robin Owner", environ={}, only=list(only))
    monkeypatch.setenv(unattended.ENV, "1")


def lead(look, kind, cost="saved-data", **more):
    return dict({"look": look, "shows": f"whether {look} explains it, either way",
                 "uses": "the saved series", "cost": cost, "likely": "medium",
                 "saw": "the floor says a few servers are slow, with no change", "kind": kind},
                **more)


def cite(w, name, what, value):
    """A made-up check file in the study, as a toolbox check writes one."""
    d = w.study() / "checks"
    d.mkdir(exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"tool": name, "facts": [
        {"what": what, "value": value}]}, indent=1))
    return {"file": f"checks/{name}.json", "value": value}


def rows(w):
    return copy.deepcopy(leads.read(w.ws, w.case_id)["leads"])


def case(w):
    return store.LocalWorkQueue(w.ws).get(w.case_id)


def events(w, kind):
    return [e for e in store.LocalWorkQueue(w.ws).events(w.case_id) if e["kind"] == kind]


class Recorder(Session):
    """The scheduled session, keeping every entry it acted on."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.entries = []

    def do(self, e):
        self.entries.append(copy.deepcopy(e))
        return super().do(e)

    def studies(self):
        return [e for e in self.entries if e["step"] == "study"]


def session(w, leads_list, agent, *, steps=8, captures=3, ledger=None, **cfg):
    return Recorder(w, plans={w.case_id: dict({
        "leads": {"leads": leads_list},
        "ledger": LEDGER.format(steps=steps, captures=captures) if ledger is None else ledger,
        "loop": agent}, **cfg)})


def rule_out_each(w, *, facts=True):
    """An agent that rules out each lead the loop names, citing a new file
    each time (or none: `facts` False sets it aside with no new fact)."""
    def agent(s, e):
        lp = e["loop"]
        cur = rows(w)
        x = next(r for r in cur if r["id"] == lp["next"]["id"])
        if facts:
            x.update(state="ruled-out", why=f"the check for lead {x['id']} shows nothing off",
                     evidence=[cite(w, f"{x['id']}-check", "off from the others", 1.0 + x["id"])])
        else:
            x.update(state="set-aside", why="the saved days don't say either way")
        return {"after": f"lead {x['id']}'s check", "ran": x["id"], "leads": cur}
    return agent


# --------------------------------------------------------------------------- #
# Done when: the made-up "some servers slow down" replay
# --------------------------------------------------------------------------- #


REPLAY = [
    lead("the router's spread over the servers", "router", likely="high"),
    lead("a change near the start: restarts, images, node moves", "software-settings"),
    lead("each slow server's own latency, captured from Prometheus", "hardware",
         cost="capture", uses="a read-only capture of the slow servers' series"),
]


def replay_agent(w):
    def agent(s, e):
        lp = e["loop"]
        cur = rows(w)
        if lp.get("next"):
            lid = lp["next"]["id"]
            x = next(r for r in cur if r["id"] == lid)
            if lid == 1:
                x.update(state="ruled-out", why="the router spreads work evenly",
                         evidence=[cite(w, "1-router", "each server's share of the mean",
                                        0.98)])
                after = "the router check: work spreads evenly"
            elif lid == 2:
                x.update(state="ruled-out", why="nothing changed near the start",
                         evidence=[cite(w, "2-change", "changes near the start",
                                        "no restart, image change or node move")])
                after = "the change check: nothing changed near the start"
            else:
                x.update(state="ruled-in", why="the slow servers wait on their own GPUs",
                         evidence=[cite(w, "3-capture", "slow servers' GPU wait over others",
                                        2.4)])
                x.pop("blocked", None)
                after = "the capture: the slow servers wait on their own GPUs"
            return {"after": after, "ran": lid, "leads": cur}
        for b in lp["block"]:
            x = next(r for r in cur if r["id"] == b["lead"])
            x.update(state="blocked", blocked=b["blocked"], why=b["why"])
            if b.get("need"):
                x.update(need=b["need"], token_env=KEY_ENV)
        return {"after": "the loop has no lead it may run now", "leads": cur}
    return agent


def test_done_when_the_replay_rules_out_router_and_change_and_stops_at_a_setup_item(
        world, monkeypatch):
    w = world
    setup(w, monkeypatch)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["title"] = TITLE
    q.save(c)
    s = session(w, REPLAY, replay_agent(w))
    s.run()
    assert s.environ.get(unattended.ENV) == "1"          # all unattended
    steps = [st for cid, st in s.done if cid == w.case_id]
    assert steps == ["open", "floor", "plan", "study", "study", "study"], s.done
    a, b, blocked = s.studies()
    assert a["loop"]["next"]["id"] == 1 and a["command"] == M.LOOP_COMMAND.format(id=w.case_id)
    assert "next lead: lead 1" in a["why"] and "step 1 of at most 8" in a["why"]
    assert b["loop"]["next"]["id"] == 2
    assert blocked["loop"]["next"] is None and blocked["loop"]["stop"] == "no-lead"
    assert [x["lead"] for x in blocked["loop"]["block"]] == [3]
    assert "`blocked: needs-setup`" in blocked["agent_work"]
    # it stops at the capture lead, with one setup item and no question
    stop, step = s.stops()[w.case_id]
    assert (stop, step) == ("stuck", "study")
    e = next(e for e in s.last["findings"] if e["case_id"] == w.case_id)
    assert e["hold"]["setup"] == "capture"
    waiting = [it for it in inbox.walk(w.ws) if it["state"] == "open"]
    assert [it["kind"] for it in waiting] == ["setup"], waiting
    got = {x["id"]: x for x in rows(w)}
    assert got[1]["state"] == got[2]["state"] == "ruled-out"
    assert (got[3]["state"], got[3]["blocked"], got[3]["need"]) == ("blocked", "needs-setup",
                                                                    "capture")
    lp = case(w)["loop"]
    assert (lp["steps"], lp["captures"], lp["last"]["new_facts"]) == (2, 0, 1)
    assert [ev["detail"]["lead"] for ev in events(w, loop.LOOP_EVENT)] == [1, 2]
    # each step is in the plan's step log, and the scope still holds
    text = (w.study() / "plan.md").read_text()
    assert "## Step log" in text
    assert "### Loop step 1," in text and "### Loop step 2," in text
    assert "lead 2, a change near the start" in text
    assert stages.check_scope(w.ws, case(w)) is None
    # the page's history says which loop step moved each lead
    hist = leads.history(store.LocalWorkQueue(w.ws).events(w.case_id))
    assert any("loop step 1 (lead 1)" in h["what"] for h in hist)

    # Once the key is in the session, it goes on by itself: the preflight
    # ends the wait, the capture lead runs, is ruled in, and the answer is
    # drafted (and, under the rule, made final).
    monkeypatch.setenv(KEY_ENV, "made-up-not-a-key")
    w.env[KEY_ENV] = "made-up-not-a-key"
    s2 = Recorder(w, plans=s.plans)
    s2.run()
    assert "ascender preflight" in s2.firsts
    st = s2.studies()
    assert st[0]["loop"]["next"]["id"] == 3 and "capture tool" in st[0]["agent_work"]
    assert st[1]["loop"]["stop"] == "ruled-in"
    assert st[1]["command"] == M.COMMANDS["study"].format(id=w.case_id)
    assert "Lead 3 (" in st[1]["agent_work"]
    lp = case(w)["loop"]
    assert (lp["steps"], lp["captures"]) == (3, 1)
    assert case(w)["stage"] not in ("run", "draft-answer")     # the answer went on


# --------------------------------------------------------------------------- #
# Each limit
# --------------------------------------------------------------------------- #


THREE = [lead("the router's spread over the servers", "router"),
         lead("the load and its mix", "traffic"),
         lead("what is counted for the slow servers", "measurement")]


@pytest.mark.parametrize("where", ["plan", "cluster"])
def test_the_loop_stops_at_the_step_limit(world, monkeypatch, where):
    """The smaller of the plan's and cluster.yaml's limits holds."""
    w = world
    setup(w, monkeypatch, limits={"steps": 2} if where == "cluster" else None)
    s = session(w, THREE, rule_out_each(w), steps=2 if where == "plan" else 8)
    s.run()
    st = s.studies()
    assert [e["loop"]["next"]["id"] for e in st[:2]] == [1, 2]
    end = st[2]
    assert end["loop"]["stop"] == "steps" and end["loop"]["next"] is None
    assert "did 2 of 2 steps" in end["why"]
    assert end["agent_work"].startswith("The cheap loop stopped:")
    assert end["command"] == M.COMMANDS["study"].format(id=w.case_id)
    assert {x["id"]: x["state"] for x in rows(w)}[3] == "open"
    assert case(w)["loop"]["steps"] == 2


def test_the_loop_stops_at_the_capture_limit(world, monkeypatch):
    w = world
    setup(w, monkeypatch, key=True)
    caps = [lead("the slow servers' series, captured", "hardware", cost="capture"),
            lead("the router's series, captured", "router", cost="capture")]
    s = session(w, caps, rule_out_each(w), captures=1)
    s.run()
    first, end = s.studies()[:2]
    assert first["loop"]["next"]["id"] == 1 and "capture tool" in first["agent_work"]
    assert end["loop"]["stop"] == "captures"
    assert "had 1 of 1 captures" in end["why"]
    assert "Leads it could not run: lead 2" in end["agent_work"]
    assert case(w)["loop"]["captures"] == 1


def test_a_step_that_sets_its_lead_aside_with_no_new_fact_keeps_the_loop_going(
        world, monkeypatch):
    """A step that settles a lead is of use, even with no new fact."""
    w = world
    setup(w, monkeypatch)
    s = session(w, THREE, rule_out_each(w, facts=False))
    s.run()
    st = s.studies()
    assert [e["loop"]["next"]["id"] for e in st[:3]] == [1, 2, 3]
    assert st[3]["loop"]["stop"] == "no-lead"
    last = case(w)["loop"]["last"]
    assert last["new_facts"] == 0 and last["settled"] == [{"lead": 3, "to": "set-aside"}]
    assert "- Leads settled: lead 1 (set aside)" in (w.study() / "plan.md").read_text()


def test_the_loop_stops_after_a_step_that_cited_no_new_fact_and_settled_no_lead(
        world, monkeypatch):
    """A step that only adds an open lead changes the list (so it is taken),
    but cites no new fact and settles nothing: the loop stops after it."""
    w = world
    _at_run(w, monkeypatch, THREE)
    cur = rows(w) + [lead("the slow servers' nodes", "hardware")]
    res = leads.update(w.ws, w.case_id, {"after": "the router check: a new idea, nothing "
                                                  "either way yet", "ran": 1, "leads": cur},
                       by=BY)
    assert res["loop"]["step"] == 1
    last = case(w)["loop"]["last"]
    assert (last["new_facts"], last["settled"], last["kinds_ruled_out"]) == (0, [], [])
    st = loop.state(w.ws, case(w))
    assert st["stop"] == "no-new-fact" and st["next"] is None
    assert st["why"].endswith("(step 1, lead 1) cited no new fact and settled no lead")
    assert loop.STOPS["no-new-fact"] == "its last step cited no new fact and settled no lead"
    assert "- Leads settled: none" in (w.study() / "plan.md").read_text()
    with pytest.raises(store.CaseError, match="no more loop steps"):
        leads.update(w.ws, w.case_id, {"after": "again", "ran": 1, "leads": rows(w)}, by=BY)


def test_a_step_that_rules_a_lead_out_with_facts_it_already_cited_keeps_the_loop_open(
        world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, THREE)
    # Step 1 cites a fact for lead 1 and leaves it open.
    cur = rows(w)
    fact = cite(w, "1-router", "each server's share of the mean", 0.98)
    cur[0].update(evidence=[fact])
    leads.update(w.ws, w.case_id, {"after": "the router check, part one", "ran": 1,
                                   "leads": cur}, by=BY)
    # Step 2 rules it out with that same fact: no new fact, but it settles it.
    cur = rows(w)
    cur[0].update(state="ruled-out", why="the router spreads work evenly")
    res = leads.update(w.ws, w.case_id, {"after": "the router check: work spreads evenly",
                                         "ran": 1, "leads": cur}, by=BY)
    assert res["loop"]["step"] == 2
    d = res["loop"]["event"]["detail"]
    assert d["new_facts"] == 0 and d["settled"] == [{"lead": 1, "to": "ruled-out"}]
    st = loop.state(w.ws, case(w))
    assert st["stop"] is None and st["next"]["id"] == 2
    assert "- Leads settled: lead 1 (ruled out)" in (w.study() / "plan.md").read_text()


def test_rewording_an_old_kind_ruled_out_is_no_change(world, monkeypatch):
    """An old `kinds_ruled_out` entry reworded, or with its file spelled
    another way, rules no new kind out: a step that does only that is
    refused, and one that also settles a lead does not log the kind again.
    An item that cites a new file is a new fact."""
    w = world
    _at_run(w, monkeypatch, THREE)
    cur = rows(w)
    cur[0].update(state="ruled-out", why="the router spreads work evenly",
                  evidence=[cite(w, "1-router", "each server's share of the mean", 0.98)])
    gpus = cite(w, "9-gpus", "each GPU's error count", 0)
    hw = {"kind": "hardware", "why": "the GPUs are fine", "evidence": [gpus]}
    res = leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1, "leads": cur,
                                         "kinds_ruled_out": [hw]}, by=BY)
    d = res["loop"]["event"]["detail"]
    assert (d["new_facts"], d["kinds_ruled_out"]) == (2, ["hardware"])
    before = leads.read(w.ws, w.case_id)
    for k in (dict(hw, why="the GPUs are fine, all of them"),
              dict(hw, evidence=[dict(gpus, file="./checks/9-gpus.json")])):
        with pytest.raises(store.CaseError, match="changes nothing on the list"):
            leads.update(w.ws, w.case_id, {"after": "the load check", "ran": 2,
                                           "leads": rows(w), "kinds_ruled_out": [k]}, by=BY)
    assert leads.read(w.ws, w.case_id) == before and case(w)["loop"]["steps"] == 1
    # With a lead settled, the step counts, but rules no kind out again.
    cur = rows(w)
    cur[1].update(state="ruled-out", why="the mix is flat",
                  evidence=[cite(w, "2-mix", "the long prompts' share", 0.1)])
    res = leads.update(w.ws, w.case_id, {
        "after": "the load check: the mix is flat", "ran": 2, "leads": cur,
        "kinds_ruled_out": [dict(hw, why="the GPUs are fine, all of them")]}, by=BY)
    d = res["loop"]["event"]["detail"]
    assert (d["new_facts"], d["kinds_ruled_out"]) == (1, [])
    assert d["settled"] == [{"lead": 2, "to": "ruled-out"}]
    plan = (w.study() / "plan.md").read_text()
    assert plan.count("kind of cause ruled out: hardware") == 1
    # An old kind's new item citing a new file is a new fact: of use.
    nodes = cite(w, "10-nodes", "each node's restarts", 0)
    res = leads.update(w.ws, w.case_id, {
        "after": "the count check: the nodes are fine too", "ran": 3, "leads": rows(w),
        "kinds_ruled_out": [dict(hw, evidence=[gpus, nodes])]}, by=BY)
    d = res["loop"]["event"]["detail"]
    assert (d["new_facts"], d["settled"], d["kinds_ruled_out"]) == (1, [], [])
    assert loop.state(w.ws, case(w))["stop"] is None


def test_an_old_step_record_with_no_new_fact_still_stops_the_loop(world, monkeypatch):
    """A step record from before `settled` was kept counts its facts only."""
    w = world
    _at_run(w, monkeypatch, THREE)
    cur = rows(w)
    cur[0].update(state="set-aside", why="the saved days don't say either way")
    leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1, "leads": cur},
                 by=BY)
    assert loop.state(w.ws, case(w))["stop"] is None
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    for k in ("settled", "kinds_ruled_out"):
        c["loop"]["last"].pop(k)
    q.save(c)
    st = loop.state(w.ws, q.get(w.case_id))
    assert st["stop"] == "no-new-fact"
    assert st["why"].endswith("(step 1, lead 1) cited no new fact")
    c["loop"]["last"]["new_facts"] = 1
    q.save(c)
    assert loop.state(w.ws, q.get(w.case_id))["stop"] is None


def test_the_loop_stops_when_no_lead_it_may_run_is_left(world, monkeypatch):
    w = world
    setup(w, monkeypatch)
    two = THREE[:2] + [lead("a simulator run at two batch sizes", "software-settings",
                            cost="simulator")]
    s = session(w, two, rule_out_each(w))
    s.run()
    st = s.studies()
    assert [e["loop"]["next"]["id"] for e in st[:2]] == [1, 2]
    end = st[2]
    assert end["loop"]["stop"] == "no-lead"
    assert end["loop"]["left"][0]["reason"] == "not-cheap"
    assert "Leads it could not run: lead 3" in end["agent_work"]


def test_a_loop_step_that_changes_nothing_is_refused_and_not_counted(world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, THREE)
    before = leads.read(w.ws, w.case_id)
    plan = (w.study() / "plan.md").read_text()
    # The same list; then one only reranked and reworded: nothing changed.
    cur = rows(w)
    moved = [cur[0], cur[2], cur[1]]
    moved[1] = dict(moved[1], saw="the floor says a few servers are slow")
    for doc in ({"after": "the saved days say nothing new", "ran": 1, "leads": rows(w)},
                {"after": "reranked", "ran": 1, "leads": moved}):
        with pytest.raises(store.CaseError) as exc:
            leads.update(w.ws, w.case_id, doc, by=BY)
        text = str(exc.value)
        for words in ("changes nothing on the list", "Check each lead's id",
                      "sets its lead aside (or marks it blocked) and says why in \"after\"",
                      "no loop step was counted"):
            assert words in text, text
    assert leads.read(w.ws, w.case_id) == before
    assert (w.study() / "plan.md").read_text() == plan
    assert events(w, loop.LOOP_EVENT) == [] and not case(w).get("loop")
    assert loop.state(w.ws, case(w))["next"]["id"] == 1
    # The page still shows an old record of a step that changed nothing.
    old = {"kind": loop.LOOP_EVENT, "at": "2999-01-01T00:00:00Z", "who": BY,
           "detail": {"list_same": True, "step": 1, "lead": 1, "after": "nothing new"}}
    (h,) = leads.history([old])
    assert h["kind"] == "loop" and h["what"].startswith("Loop step 1 (lead 1) changed nothing")


SIX = [lead("the router's spread over the servers", "router"),
       lead("the load and its mix", "traffic"),
       lead("what is counted for the slow servers", "measurement"),
       lead("the slow servers' nodes", "hardware"),
       lead("a change near the start", "software-settings"),
       lead("the prompt lengths of the slow servers' work", "traffic")]


def test_a_step_whose_old_leads_lack_ids_is_refused_then_the_corrected_one_counts(
        world, monkeypatch):
    """The typo: a step rules lead 1 out but sends leads 2 to 6 with no id.
    Refused, naming each lead and its id, with no step counted; the same
    step with the ids is the loop's step 1."""
    w = world
    _at_run(w, monkeypatch, SIX)
    before = leads.read(w.ws, w.case_id)
    cur = rows(w)
    cur[0].update(state="ruled-out", why="the router spreads work evenly",
                  evidence=[cite(w, "1-router", "each server's share of the mean", 0.98)])
    typo = [cur[0]] + [{k: v for k, v in x.items() if k != "id"} for x in cur[1:]]
    with pytest.raises(store.CaseError) as exc:
        leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1,
                                       "leads": typo}, by=BY)
    text = str(exc.value)
    for x in cur[1:]:
        assert (f"the lead '{x['look']}' has no id: it is lead {x['id']}, give it "
                f"\"id\": {x['id']}") in text, text
    assert "dropped" not in text
    assert leads.read(w.ws, w.case_id) == before
    assert events(w, loop.LOOP_EVENT) == [] and not case(w).get("loop")
    res = leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1, "leads": cur},
                       by=BY)
    assert res["loop"]["step"] == 1 and res["loop"]["event"]["detail"]["new_facts"] == 1
    assert [x["id"] for x in rows(w)] == [1, 2, 3, 4, 5, 6]
    st = loop.state(w.ws, case(w))
    assert st["stop"] is None and st["next"]["id"] == 2


# --------------------------------------------------------------------------- #
# No loop: today's study
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("how", ["cluster-zero", "plan-names-none"])
def test_with_no_loop_the_study_is_done_as_before(world, monkeypatch, how):
    w = world
    setup(w, monkeypatch, limits={"steps": 0} if how == "cluster-zero" else None)
    s = session(w, THREE, rule_out_each(w), ledger="" if how == "plan-names-none" else None)
    s.run()
    (st,) = s.studies()
    assert st["loop"]["on"] is False
    assert st["agent_work"] == M.AGENT_WORK["study"]
    assert st["command"] == M.COMMANDS["study"].format(id=w.case_id)
    assert events(w, loop.LOOP_EVENT) == []
    assert ("0" in st["loop"]["why"]) if how == "cluster-zero" else \
        ("names no methods and loop limits" in st["loop"]["why"])


# --------------------------------------------------------------------------- #
# A loop step is checked before anything is written
# --------------------------------------------------------------------------- #


class StopAtStudy(Recorder):
    """The scheduled session, stopped when it reaches the study."""

    def do(self, e):
        if e["step"] == "study":
            raise KeyboardInterrupt
        return super().do(e)


def _at_run(w, monkeypatch, leads_list, *, ledger=None, **kw):
    """Up to the study (the first loop step, if any): open, floor, plan
    (with its leads)."""
    setup(w, monkeypatch, **kw)
    s = StopAtStudy(w, plans={w.case_id: {
        "leads": {"leads": leads_list},
        "ledger": LEDGER.format(steps=8, captures=3) if ledger is None else ledger}})
    with pytest.raises(KeyboardInterrupt):
        s.run()
    assert case(w)["stage"] == "run"


@pytest.mark.parametrize("ran,says", [
    (3, "not a cheap step"),
    (2, "capture is not ready"),
    (9, "not an open lead"),
    ("x", "\"ran\" is the number"),
])
def test_a_lead_the_loop_may_not_run_is_refused(world, monkeypatch, ran, says):
    w = world
    _at_run(w, monkeypatch, [THREE[0], lead("the slow servers' series, captured", "hardware",
                                            cost="capture"),
                             lead("a simulator run", "software-settings", cost="simulator")])
    before = leads.read(w.ws, w.case_id)
    with pytest.raises(store.CaseError, match=says):
        leads.update(w.ws, w.case_id, {"after": "a step", "ran": ran, "leads": rows(w)},
                     by=BY)
    assert leads.read(w.ws, w.case_id) == before
    assert events(w, loop.LOOP_EVENT) == [] and not case(w).get("loop")


def test_a_loop_step_says_what_it_found(world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, THREE)
    with pytest.raises(store.CaseError, match="says what it found"):
        leads.update(w.ws, w.case_id, {"ran": 1, "leads": rows(w)}, by=BY)


def test_a_refused_loop_step_holds_the_finding_as_stuck(world, monkeypatch, capsys):
    """Through the CLI: a loop step refused while move-on offers the study
    is recorded, so the next list holds the finding."""
    w = world
    _at_run(w, monkeypatch, THREE)
    plan = w.study() / "plan.md"
    plan.write_text(plan.read_text().replace("rung: 1", "rung: 2", 1))
    f = w.study() / "step.json"
    f.write_text(json.dumps({"after": "a step", "ran": 1, "leads": rows(w)}))
    from scheduled_fakes import run_case_command
    a = run_case_command(w.ws, ["ascender", "case", "leads", w.case_id, "--file", str(f)])
    assert a.func(a) == 1
    out = capsys.readouterr().out
    assert "the loop step is refused" in out and "new round" in out
    doc = M.next_steps(w.ws, case_id=w.case_id, environ=w.environ(True))
    (e,) = doc["findings"]
    assert e["stop"] == "stuck" and e["hold"]["step"] == "study"


# --------------------------------------------------------------------------- #
# The limits in cluster.yaml, and where they are shown
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("given,steps,captures,problem", [
    (None, 8, 3, None),
    ({"steps": 5}, 5, 3, None),
    ({"captures": 0}, 8, 0, None),
    ({"steps": 0, "captures": 0}, 0, 0, None),
    ({"steps": -1}, 0, 0, "whole number"),
    ({"steps": True}, 0, 0, "whole number"),
    ({"rounds": 2}, 0, 0, "only steps and captures"),
    ("eight", 0, 0, "must be a mapping"),
])
def test_the_limits_sit_next_to_the_cost_limit(world, given, steps, captures, problem):
    w = world
    p = w.ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    if given is not None:
        doc["guide"] = {"free_run_limit": {"hours": 1}, "loop_limits": given}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    lim = SR.loop_limits(w.ws)
    assert (lim["steps"], lim["captures"]) == (steps, captures)
    assert (problem in (lim["problem"] or "")) if problem else lim["problem"] is None
    text = "\n".join(SR._lines(SR.show(w.ws)))
    assert "Cheap loop limits: " in text
    if given is None:
        assert "8 steps in a study, 3 captures for a finding (the defaults)" in text
    elif not steps:
        assert "no loop" in text


def test_the_plan_step_asks_for_the_methods_and_limits(world):
    assert "`methods` and `loop_limits`" in M.AGENT_WORK["plan"]


def test_a_step_log_entry_goes_above_a_ledger_that_ends_the_plan(tmp_path):
    p = tmp_path / "plan.md"
    p.write_text("# Plan\n\n## Methods chosen\n\n- code-reading\n\n## Step log\n\n"
                 "<!-- the log -->\n\n## Case ledger\n\n```yaml\nrung: 1\n```\n")
    loop.log_step(tmp_path, {"plan": {"file": "plan.md"}}, "### Loop step 1, x\n\n- found\n\n")
    text = p.read_text()
    assert text.index("### Loop step 1") < text.index("## Case ledger")
    assert text.index("## Step log") < text.index("### Loop step 1")
    p.write_text("# Plan\n\n## Case ledger\n\n```yaml\nrung: 1\n```\n")
    loop.log_step(tmp_path, {"plan": {"file": "plan.md"}}, "### Loop step 1, x\n\n- found\n\n")
    text = p.read_text()
    assert text.index("## Case ledger") < text.index("## Step log") < text.index("### Loop")


def test_the_event_is_a_known_kind():
    from ascender import report
    assert loop.LOOP_EVENT in set(report.EVENT_KINDS)


# --------------------------------------------------------------------------- #
# What the loop may not run: a capture the rule does not cover, a method the
# plan did not name
# --------------------------------------------------------------------------- #


CAP = lead("the slow servers' series, captured", "hardware", cost="capture")


def _list(w, environ=None):
    (e,) = M.next_steps(w.ws, case_id=w.case_id, environ=environ or w.environ(True))["findings"]
    return e


def test_a_capture_the_rule_does_not_cover_asks_to_mark_it_needs_go(world, monkeypatch):
    """The key is set and capture is ready, but the rule does not cover
    capture: the capture lead is not runnable, the step asks to mark it
    `blocked: needs-go`, and a loop step naming it is refused."""
    w = world
    _at_run(w, monkeypatch, [THREE[0], CAP], key=True,
            only=[x for x in SR.STEPS if x != SR.CAPTURE])
    with pytest.raises(store.CaseError, match="does not cover capture"):
        leads.update(w.ws, w.case_id, {"after": "a step", "ran": 2, "leads": rows(w)}, by=BY)
    # Lead 1 is runnable; once it is ruled out, the capture lead is the one left.
    cur = rows(w)
    cur[0].update(state="ruled-out", why="the router spreads work evenly",
                  evidence=[cite(w, "1-router", "each server's share of the mean", 0.98)])
    leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1, "leads": cur}, by=BY)
    e = _list(w, w.environ(True, **{KEY_ENV: "made-up-not-a-key"}))
    lp = e["loop"]
    assert lp["next"] is None and lp["stop"] == "no-lead"
    assert [(b["lead"], b["blocked"]) for b in lp["block"]] == [(2, "needs-go")]
    assert "need" not in lp["block"][0]
    assert "`blocked: needs-go`" in e["agent_work"]
    assert e["command"] == M.LOOP_COMMAND.format(id=w.case_id)
    # The block mark needs no "ran"; then the loop has nothing left to run.
    cur = rows(w)
    cur[1].update(state="blocked", blocked="needs-go", why=lp["block"][0]["why"])
    leads.update(w.ws, w.case_id, {"after": "the capture needs a go", "leads": cur}, by=BY)
    lp = _list(w, w.environ(True, **{KEY_ENV: "made-up-not-a-key"}))["loop"]
    assert (lp["next"], lp["stop"], lp["block"]) == (None, "no-lead", [])
    assert [it["kind"] for it in inbox.walk(w.ws) if it["state"] == "open"] == []


@pytest.mark.parametrize("methods,lid,needs", [
    ("[code-reading, telemetry-snapshot]", 1, "saved-data"),
    ("[saved-data, code-reading]", 2, "telemetry-snapshot"),
])
def test_a_lead_whose_method_the_plan_did_not_name_is_left(world, monkeypatch, methods, lid,
                                                          needs):
    w = world
    led = f"methods: {methods}\nloop_limits: {{steps: 8, captures: 3}}"
    _at_run(w, monkeypatch, [THREE[0], CAP, lead("the picker's code", "router", cost="code")],
            key=True, ledger=led)
    lp = _list(w, w.environ(True, **{KEY_ENV: "made-up-not-a-key"}))["loop"]
    (left,) = [r for r in lp["left"] if r["lead"] == lid]
    assert left["reason"] == "method" and f"`{needs}`" in left["why"]
    assert (lp.get("next") or {}).get("id") != lid
    before = leads.read(w.ws, w.case_id)
    with pytest.raises(store.CaseError, match=f"names no `{needs}`"):
        leads.update(w.ws, w.case_id, {"after": "a step", "ran": lid, "leads": rows(w)},
                     by=BY)
    assert leads.read(w.ws, w.case_id) == before and not case(w).get("loop")


def test_with_no_captures_allowed_the_words_say_so(world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, [CAP, THREE[0]], key=True,
            ledger="methods: [saved-data, telemetry-snapshot]\n"
                   "loop_limits: {steps: 8, captures: 0}")
    lp = _list(w, w.environ(True, **{KEY_ENV: "made-up-not-a-key"}))["loop"]
    (left,) = lp["left"]
    assert left["reason"] == "captures" and left["why"] == "the loop's limits allow no captures"
    assert "0 of 0" not in json.dumps(lp)


# --------------------------------------------------------------------------- #
# Only a loop step moves a lead; a new lead is sent as open first
# --------------------------------------------------------------------------- #


def test_while_the_loop_runs_an_update_without_ran_moves_no_lead(world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, THREE)
    before = leads.read(w.ws, w.case_id)
    cur = rows(w)
    for x in cur:
        x.update(state="ruled-out", why="nothing off",
                 evidence=[cite(w, f"{x['id']}-c", "off from the others", 1.0 + x["id"])])
    with pytest.raises(store.CaseError, match="only a loop step moves a lead"):
        leads.update(w.ws, w.case_id, {"after": "all at once", "leads": cur}, by=BY)
    cur = rows(w)
    cur[2].update(state="set-aside", why="less likely now")
    with pytest.raises(store.CaseError, match="only a loop step moves a lead"):
        leads.update(w.ws, w.case_id, {"after": "set one aside", "leads": cur}, by=BY)
    assert leads.read(w.ws, w.case_id) == before and not case(w).get("loop")
    # Adding an open lead, with no "ran", is fine.
    cur = rows(w) + [lead("the slow servers' nodes", "hardware")]
    res = leads.update(w.ws, w.case_id, {"after": "a new idea", "leads": cur}, by=BY)
    assert res["state"] == "updated" and res["loop"] is None


def test_a_lead_new_in_a_loop_step_is_not_ruled_in_or_out_yet(world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, THREE)
    cur = rows(w)
    cur[0].update(state="ruled-out", why="the router spreads work evenly",
                  evidence=[cite(w, "1-router", "each server's share of the mean", 0.98)])
    late = lead("a brand new idea", "hardware")
    bad = cur + [dict(late, state="ruled-out", why="nothing there",
                      evidence=[cite(w, "4-new", "a made-up value", 3.0)])]
    with pytest.raises(store.CaseError, match="new in this update"):
        leads.update(w.ws, w.case_id, {"after": "s", "ran": 1, "leads": bad}, by=BY)
    assert not case(w).get("loop")
    # Sent as open in the step, it is run by a later step.
    res = leads.update(w.ws, w.case_id, {"after": "s", "ran": 1, "leads": cur + [late]},
                       by=BY)
    assert res["loop"]["step"] == 1
    assert {x["id"]: x["state"] for x in rows(w)}[4] == "open"


# --------------------------------------------------------------------------- #
# With no loop, a leads update at the study is no step (as before the loop)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("how", ["cluster-zero", "plan-names-none"])
def test_with_no_loop_the_same_list_or_a_refusal_at_the_study_holds_nothing(
        world, monkeypatch, capsys, how):
    w = world
    _at_run(w, monkeypatch, THREE, limits={"steps": 0} if how == "cluster-zero" else None,
            ledger="" if how == "plan-names-none" else None)
    from scheduled_fakes import run_case_command

    def send(doc, name):
        f = w.study() / name
        f.write_text(json.dumps(doc))
        a = run_case_command(w.ws, ["ascender", "case", "leads", w.case_id, "--file", str(f)])
        return a.func(a)

    assert send({"after": "nothing new", "leads": rows(w)}, "same.json") == 0
    assert "nothing written" in capsys.readouterr().out
    bad = rows(w)
    bad[0].update(state="ruled-out", why="x")            # no file cited: refused
    assert send({"after": "a step", "leads": bad}, "bad.json") == 1
    out = capsys.readouterr().out
    assert "STOPPED" in out and "recorded" not in out
    e = _list(w)
    assert e["stop"] != "stuck" and e["step"] == "study" and e["may_go_on"]
    assert [ev for ev in store.LocalWorkQueue(w.ws).events(w.case_id)
            if ev["kind"] == "step-stopped"] == []


# --------------------------------------------------------------------------- #
# A new round in the same study folder starts its step count again
# --------------------------------------------------------------------------- #


def test_a_new_round_in_the_same_study_starts_at_step_0_and_keeps_its_captures(
        world, monkeypatch):
    """The plan is sent back at the run's go, so the study folder is used
    again; the new plan has its own go, so the round's steps start again,
    while the finding's captures still count."""
    w = world
    _at_run(w, monkeypatch, [CAP] + THREE[:2], key=True)
    cur = rows(w)
    cur[0].update(state="set-aside", why="the capture says neither way")
    leads.update(w.ws, w.case_id, {"after": "the capture", "ran": 1, "leads": cur}, by=BY,
                 environ=w.environ(True, **{KEY_ENV: "made-up-not-a-key"}))
    old = case(w)
    assert loop.counts(old)["steps"] == 1 and loop.counts(old)["captures"] == 1
    study = old["plan"]["study"]
    monkeypatch.delenv(unattended.ENV)
    stages.review_plan(w.ws, w.case_id, "rework", source="chat", who="Avery",
                       note="look at the router too", tools=w.tools(), environ=w.environ())
    plan = w.study() / "plan.md"
    plan.write_text(plan.read_text().replace("## Step log", "Also the router.\n\n## Step log",
                                             1))
    res = stages.record_plan(w.ws, w.case_id, by=BY, tools=w.tools())
    assert res["state"] == "approved-under-rule", res
    new = case(w)
    assert new["plan"]["study"] == study and new["stage"] == "run"
    got = loop.counts(new)
    assert (got["steps"], got["captures"], got["last"]) == (0, 1, None)
    # The new round's first step is step 1 again, with its own event key.
    cur = rows(w)
    cur[1].update(state="ruled-out", why="the router spreads work evenly",
                  evidence=[cite(w, "2-router", "each server's share of the mean", 0.98)])
    res = leads.update(w.ws, w.case_id, {"after": "the router", "ran": 2, "leads": cur}, by=BY)
    assert res["loop"]["step"] == 1 and res["loop"]["captures"] == 1
    evs = events(w, loop.LOOP_EVENT)
    assert [ev["detail"]["step"] for ev in evs] == [1, 1]
    assert len({ev["event_id"] for ev in evs}) == 2 and evs[0]["detail"]["round"] != \
        evs[1]["detail"]["round"]


@pytest.mark.parametrize("how", ["gone", "broken"])
def test_a_leads_list_that_cant_be_read_stops_the_loop_as_not_read(world, monkeypatch, how):
    """A list not read is not "no lead left": the loop stops on it, and
    move-on says to put the file back, not to take an exit."""
    w = world
    _at_run(w, monkeypatch, THREE)
    p = leads.leads_path(w.ws, w.case_id)
    if how == "gone":
        p.unlink()
    else:
        p.write_text("{ not json", encoding="utf-8")
    st = loop.state(w.ws, case(w))
    assert st["stop"] == "list-unreadable" and "can't be read" in st["why"]
    e = _list(w)
    assert e["loop"]["stop"] == "list-unreadable" and "Put the file back" in e["agent_work"]


def test_a_lead_ruled_in_an_earlier_round_does_not_stop_the_new_round(world, monkeypatch):
    w = world
    _at_run(w, monkeypatch, THREE)
    st = loop.state(w.ws, case(w))
    assert st["stop"] is None and st["next"]["id"] == 1
    # Ruled in during this round (no round set aside): it stops the loop.
    cur = rows(w)
    cur[0].update(state="ruled-in", why="the router sends most work to a few servers",
                  evidence=[cite(w, "1-router", "the busiest server's share", 0.6)])
    leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1, "leads": cur}, by=BY)
    assert loop.state(w.ws, case(w))["stop"] == "ruled-in"
    # The same lead, ruled in before the round now running was set aside
    # (made up: a round set aside after the move), does not stop it.
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["rounds"] = [{"round": 1, "set_aside_at": "2999-01-01T00:00:00Z"}]
    q.save(c)
    st = loop.state(w.ws, q.get(w.case_id))
    assert st["stop"] != "ruled-in" and st["next"]["id"] == 2


def _rule_in_lead_1(w):
    cur = rows(w)
    cur[0].update(state="ruled-in", why="the router sends most work to a few servers",
                  evidence=[cite(w, "1-router", "the busiest server's share", 0.6)])
    leads.update(w.ws, w.case_id, {"after": "the router check", "ran": 1, "leads": cur}, by=BY)
    assert loop.state(w.ws, case(w))["stop"] == "ruled-in"


def _approve_again(w, note):
    plan = w.study() / "plan.md"
    plan.write_text(plan.read_text().replace("## Step log", f"{note}\n\n## Step log", 1))
    res = stages.record_plan(w.ws, w.case_id, by=BY, tools=w.tools())
    assert res["state"] == "approved-under-rule", res
    assert case(w)["stage"] == "run"


def test_a_lead_ruled_in_before_a_send_back_at_the_run_does_not_stop_the_new_round(
        world, monkeypatch):
    """The owner sends the plan back at the run's go to look further: the
    study folder is used again and no round is set aside, but the new
    plan's go starts a new round, so the old ruled-in lead does not stop it."""
    w = world
    _at_run(w, monkeypatch, THREE)
    _rule_in_lead_1(w)
    monkeypatch.delenv(unattended.ENV)
    stages.review_plan(w.ws, w.case_id, "rework", source="chat", who="Avery",
                       note="look further than the router", tools=w.tools(),
                       environ=w.environ())
    _approve_again(w, "Look further than the router.")
    st = loop.state(w.ws, case(w))
    assert st["stop"] != "ruled-in" and st["next"]["id"] == 2, st
    # A lead ruled in during the new round stops it again.
    cur = rows(w)
    cur[1].update(state="ruled-in", why="the load's mix changed",
                  evidence=[cite(w, "2-load", "long prompts' share", 0.4)])
    leads.update(w.ws, w.case_id, {"after": "the load check", "ran": 2, "leads": cur}, by=BY)
    st = loop.state(w.ws, case(w))
    assert st["stop"] == "ruled-in" and st["ruled_in"]["id"] == 2


def test_a_lead_ruled_in_before_a_re_baseline_does_not_stop_the_new_round(
        world, monkeypatch):
    from ascender.changes import stale
    from ascender.cases import staleness
    w = world
    _at_run(w, monkeypatch, THREE)
    _rule_in_lead_1(w)
    day = "2999-01-02"
    snap = w.ws / "snapshots" / day / "snapshot.json"
    snap.parent.mkdir(parents=True)
    snap.write_text('{"made": "up"}\n')
    entry = {"case_id": w.case_id, "pool_id": case(w)["pool_id"], "cluster_id": "c1",
             "stage": "run",
             "changes": [{"fingerprint": "sig-x", "title": "made up", "why": "test"}],
             "item_id": inbox.item_id(day, stale.KIND, [w.case_id])}
    stale.pause(w.ws, entry, day=day, at="2999-01-02T10:00:00Z")
    monkeypatch.delenv(unattended.ENV)
    staleness.choose(w.ws, w.case_id, "re-baseline", who="Avery", source="chat",
                     tools=w.tools(), environ=w.environ())
    assert case(w)["stage"] == "plan"
    monkeypatch.setenv(unattended.ENV, "1")
    _approve_again(w, f"Planned again on the {day} snapshot.")
    st = loop.state(w.ws, case(w))
    assert st["stop"] != "ruled-in" and st["next"]["id"] == 2, st


def test_a_loop_step_runs_the_top_lead_and_a_pinned_lead_first(world, monkeypatch):
    """A step may not skip the top lead the loop names, nor a lead the
    owner pinned."""
    w = world
    _at_run(w, monkeypatch, THREE)
    assert loop.state(w.ws, case(w))["runnable"] == [1, 2, 3]
    cur = rows(w)
    cur[2].update(state="ruled-out", why="the counts match",
                  evidence=[cite(w, "3-counts", "counted over served", 1.0)])
    with pytest.raises(store.CaseError, match="lead 1 is the top lead"):
        leads.update(w.ws, w.case_id, {"after": "the counts", "ran": 3, "leads": cur}, by=BY)
    monkeypatch.delenv(unattended.ENV)
    leads.mark(w.ws, w.case_id, 3, "pin", who="Avery", source="chat", environ=w.environ())
    monkeypatch.setenv(unattended.ENV, "1")
    assert loop.state(w.ws, case(w))["next"]["id"] == 3
    cur = rows(w)
    x = next(r for r in cur if r["id"] == 1)
    x.update(state="ruled-out", why="the router spreads work evenly",
             evidence=[cite(w, "1-router", "each server's share of the mean", 0.98)])
    with pytest.raises(store.CaseError, match=r"lead 3 \(the owner pinned it\) is the top"):
        leads.update(w.ws, w.case_id, {"after": "the router", "ran": 1, "leads": cur}, by=BY)
    assert events(w, loop.LOOP_EVENT) == [] and not case(w).get("loop")
    cur = rows(w)
    x = next(r for r in cur if r["id"] == 3)
    x.update(state="ruled-out", why="the counts match",
             evidence=[cite(w, "3-counts", "counted over served", 1.0)])
    res = leads.update(w.ws, w.case_id, {"after": "the counts", "ran": 3, "leads": cur}, by=BY)
    assert res["loop"]["step"] == 1
