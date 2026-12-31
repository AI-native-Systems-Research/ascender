"""The scheduled run (findings guide design, owner 2026-11-25, "Tests": "The
scheduled run: moves a finding from flag to work item with no go when no
simulator is needed; stops at a simulator run's go; never launches without
one; never files"; build step 3).

A scheduled session is played by tests/scheduled_fakes.Session: the
list's `first` steps, then each finding's next step through the real stage
functions, listing again after each, until every finding stops. The
agent's own work is test code. The session is unattended
(ASCENDER_UNATTENDED=1, set after the owner turns the rule on in an
attended session). With the rule off, the same session stops where a
scheduled session stops today.

Temp workspaces only (tests/phase4_fakes.World, the no-cost fake engine).
No network, no GitHub, no cluster, no simulator. The only processes are the
fake runtime's, stopped by World.cleanup by the identities it recorded.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ascender import github, guide, inbox, moving_on as M, standing_rule as SR, unattended
from ascender.cases import action, apply as apply_mod, group, stages, store
from ascender.investigation.runtime import goes
from ascender.seams import approvals as approvals_mod
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import OVER, UNDER, Session, set_limit, turn_on

LIMIT = {"hours": 1, "dollars": 5}
GO_KINDS = ("plan-approval", "draft-approval", "launch-approval")
DAY = "2026-11-25"


def _case(w, cid):
    return store.LocalWorkQueue(w.ws).get(cid)


def _events(w, cid):
    return store.LocalWorkQueue(w.ws).events(cid)


def _items(w, kind=None, cid=None):
    return [it for it in inbox.walk(w.ws) if (kind is None or it.get("kind") == kind)
            and (cid is None or it.get("case_id") == cid)]


def _unattended(monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")


def _invocations(w, appr, cids):
    out = []
    for cid in cids:
        for s in _case(w, cid).get("studies") or []:
            out += [a for a in appr.launch_approvals(w.ws / s["path"]) if a.get("invocation")]
    return out


def _flag_to_finding(w) -> str:
    """A flag waits for grouping (the tick's triage of a made-up day), then
    the grouping opens it as a finding (the tick skill's grouping step).
    The World's own made-up case is removed, so this is the only finding."""
    shutil.rmtree(store.case_dir(w.ws, w.case_id))
    sig = {"fingerprint": "fp-spread-1", "key": {"component": "epp", "rule": "load-spread",
                                                 "pool": "p1", "cluster": "c1"},
           "key_text": "rule_pack load-spread p1", "source": "rule_pack",
           "what": "load-spread", "pool_id": "p1", "cluster_id": "c1",
           "title": "Load is spread unevenly over the pods", "snapshot_id": DAY,
           "level": "warn"}
    out = group.triage(w.ws, {"snapshot_id": DAY, "signals": [sig]})
    assert out["waiting"] == ["fp-spread-1"]
    assert M.next_steps(w.ws, environ={})["flags_waiting"] == 1
    doc = group.draft(w.ws, grouped_by="grouping agent (test)")
    # The pool has no goals. A monitoring gap asks no question (a no-effect
    # finding would wait for one: #494), and this path runs no simulator.
    doc["groups"][0].update(no_goal="monitoring-gap", goal_why="the made-up rule's metric "
                            "can't be seen")
    res = group.apply(w.ws, doc)
    (cid,) = res["opened"]
    assert group.read_pending(w.ws) == {}
    return cid


# --------------------------------------------------------------------------- #
# 1. From a flag to a work item: no go, no simulator
# --------------------------------------------------------------------------- #


def test_from_a_flag_to_a_work_item_with_no_go_and_no_simulator(world, monkeypatch):
    w = world
    on = turn_on(w)
    set_limit(w, LIMIT)
    cid = _flag_to_finding(w)
    _unattended(monkeypatch)
    s = Session(w)
    doc = s.run()
    assert [st for c, st in s.done if c == cid] == ["open", "floor", "plan", "study", "verdict",
                                                    "action"], s.done
    assert doc["findings"] == [] and doc["done"] == 1
    assert set(s.facts_read) == {cid}                 # the facts were read before each step
    c = _case(w, cid)
    assert c["stage"] == "action" and c["status"] == "open"
    assert c["action"]["route"] == "handoff"
    assert (store.case_dir(w.ws, cid) / "action" / "handoff.md").is_file()
    # Every approval is the standing rule's, naming the event that turned it on.
    assert {a["kind"] for a in c["approvals"]} == {"plan", "draft"}
    for a in c["approvals"]:
        assert (a["source"], a["who"], a["rule_event"]) == ("standing-rule", "ascender",
                                                             on["event_id"]), a
    for e in _events(w, cid):
        if e["kind"] in ("plan-approved", "draft-approved", "go-used", "launch-approved"):
            assert e["source"] == "standing-rule" and \
                e["detail"]["rule_event"] == on["event_id"], e
    assert all(r["source"] == "standing-rule" for r in goes.list_used(w.study(cid)))
    # No go was ever carded, so none was left open; no launch.
    assert _items(w) and not [it for it in _items(w) if it.get("kind") in GO_KINDS]
    # Under the rule a step writes no inbox item but a go or an unclear
    # question: the verdict asks no hand-score (final check, question (ai)).
    assert not [it for it in _items(w) if it.get("kind") == "hand-score"]
    assert c["launches"] == [] and s.appr.launch_approvals(w.study(cid)) == []
    # The map: done, by Ascender, under the standing rule.
    m = guide.build_map(w.ws, case_id=cid)
    assert m["findings"] == []
    (f,) = m["done"]
    assert f["ended"]["as"] == "work-item"
    plan = next(x for x in f["steps"] if x["step"] == "plan")
    answer = next(x for x in f["steps"] if x["step"] == "answer")
    assert plan["by"] == answer["by"] == "by Ascender, under the standing rule"
    assert "by Ascender, under the standing rule" in "\n".join(guide.render(m))


# --------------------------------------------------------------------------- #
# 2. With the rule off: where a scheduled session stops today
# --------------------------------------------------------------------------- #


def test_with_the_rule_off_it_stops_at_the_plans_go_then_at_the_study(world, monkeypatch):
    w = world
    _unattended(monkeypatch)
    s = Session(w)
    s.run()
    assert s.done == [(w.case_id, "open"), (w.case_id, "floor"), (w.case_id, "plan")]
    (iid,) = [it["item_id"] for it in _items(w, "plan-approval")]
    assert s.stops()[w.case_id] == ("go", None)
    assert s.last["findings"][0]["items"] == [iid]
    assert _case(w, w.case_id)["stage"] == "plan-review"
    # The owner answers in the inbox; the next scheduled run acts on it first.
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    s2 = Session(w)
    s2.run()
    # The early-baselines steps, and a preflight, may come between these two.
    firsts = [f for f in s2.firsts
              if not f.startswith("ascender rules ") and f != "ascender preflight"]
    assert firsts[:2] == ["ascender cluster pick-up", "ascender inbox apply"], s2.firsts
    assert s2.done == []
    assert s2.stops()[w.case_id] == ("session", "study")
    c = _case(w, w.case_id)
    assert c["stage"] == "run" and c["plan"]["approved"]["source"] == "inbox"
    # Nothing else was approved.
    assert [(a["kind"], a["source"]) for a in c["approvals"]] == [("plan", "inbox")]
    assert c.get("answer") is None and not (w.study() / "draft" / "answer.json").exists()
    assert not [r for r in goes.list_used(w.study()) if r["source"] == "standing-rule"]


def SIM_BOXES(cid):
    """The boxes before a rung 2 run (issue #209): its pool twin, traffic and
    check, each its own step of the scheduled run."""
    return [(cid, "twin"), (cid, "traffic"), (cid, "check")]


# --------------------------------------------------------------------------- #
# 3. A simulator run that needs a go: it stops there, and nothing launches
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("estimate,limit", [(OVER, LIMIT), (UNDER, None)],
                         ids=["over-the-limit", "no-limit-set"])
def test_a_run_that_needs_a_go_stops_there_and_never_launches(world, monkeypatch, estimate,
                                                              limit):
    w = world
    turn_on(w)
    set_limit(w, limit)
    _unattended(monkeypatch)
    s = Session(w, default={"rung": 2, "estimate": estimate})
    s.run()
    assert s.done == [(w.case_id, "open"), (w.case_id, "floor"), (w.case_id, "plan"),
                      *SIM_BOXES(w.case_id), (w.case_id, "launch")]
    (it,) = _items(w, "launch-approval")
    assert s.stops()[w.case_id] == ("go", None)
    assert s.last["findings"][0]["items"] == [it["item_id"]]
    assert all(a.get("invocation") is None for a in s.appr.launch_approvals(w.study()))
    assert _case(w, w.case_id)["launches"] == []
    assert apply_mod.start_approved(w.ws, by="t", appr=s.appr, out=lambda x: None) == []
    assert _case(w, w.case_id)["launches"] == []
    # Another scheduled run changes nothing: the go is still yours.
    s2 = Session(w, default={"rung": 2, "estimate": estimate})
    s2.run()
    assert s2.done == [] and s2.stops()[w.case_id] == ("go", None)
    assert _invocations(w, s.appr, [w.case_id]) == []


# --------------------------------------------------------------------------- #
# 4. A run under the limit starts under the rule; then collect to work item
# --------------------------------------------------------------------------- #


def test_a_run_under_the_limit_starts_then_the_finding_goes_on(world, monkeypatch):
    w = world
    on = turn_on(w)
    set_limit(w, LIMIT)
    _unattended(monkeypatch)
    cfg = {"rung": 2, "estimate": UNDER, "experiment": "sleep_until_signalled"}
    s = Session(w, default=cfg)
    doc = s.run()
    assert s.done == [(w.case_id, "open"), (w.case_id, "floor"), (w.case_id, "plan"),
                      *SIM_BOXES(w.case_id), (w.case_id, "launch")]
    res = s.results[(w.case_id, "launch")]
    assert res["state"] == "approved-under-rule" and res["launched"]["inv_id"], res
    inv = res["launched"]["inv_id"]
    assert s.stops()[w.case_id] == ("running", None)
    assert doc["simulator_busy"] == [w.case_id]
    assert f"ascender case sync {w.case_id}" in [f["command"] for f in doc["first"]]
    assert _items(w, "launch-approval") == []
    (a,) = s.appr.launch_approvals(w.study())
    assert (a["source"], a["rule_event"]) == ("standing-rule", on["event_id"])
    # The run ends; the next scheduled run copies its records first, then
    # collects, drafts, gives the verdict and drafts the work item.
    w.rt(w.study(), "cancel", inv, "--reason", "test over")
    assert w.wait_done(w.study(), inv)["terminal"]
    s2 = Session(w, default=cfg)
    s2.run()
    assert f"ascender case sync {w.case_id}" in s2.firsts
    assert s2.done == [(w.case_id, "collect"), (w.case_id, "verdict"),
                       (w.case_id, "action")], s2.done
    c = _case(w, w.case_id)
    assert c["stage"] == "action" and c["answer"]
    assert [(x["kind"], x["source"]) for x in c["approvals"]] == [
        ("plan", "standing-rule"), ("launch", "standing-rule"), ("draft", "standing-rule")]
    (line,) = guide.read_run_costs(w.ws)
    assert (line["case_id"], line["inv_id"]) == (w.case_id, inv)
    assert len(_invocations(w, s.appr, [w.case_id])) == 1
    assert not [it for it in _items(w) if it.get("kind") in GO_KINDS]


# --------------------------------------------------------------------------- #
# 5. One simulator run at a time
# --------------------------------------------------------------------------- #


def test_one_simulator_run_at_a_time_across_findings(world, monkeypatch):
    w = world
    turn_on(w)
    set_limit(w, LIMIT)
    other = w.add_case("p1-20261121-y", title="Replies are slow at the busiest hour")
    _unattended(monkeypatch)
    s = Session(w, default={"rung": 2, "estimate": UNDER,
                            "experiment": "sleep_until_signalled"})
    s.run()
    ids = (w.case_id, other)
    launched = [c for c, st in s.done if st == "launch"]
    assert len(launched) == 1, s.done
    (running,) = launched
    (waiting,) = [c for c in ids if c != running]
    stops = s.stops()
    assert stops[running] == ("running", None)
    # Its next box runs BLIS too (the check, or the run): it waits.
    assert stops[waiting][0] == "busy" and stops[waiting][1] in ("check", "launch")
    why = next(e["why"] for e in s.last["findings"] if e["case_id"] == waiting)
    assert running in why and "one at a time" in why
    (inv,) = _invocations(w, s.appr, ids)
    assert _case(w, waiting)["launches"] == []
    assert s.appr.launch_approvals(w.study(waiting)) == []
    w.rt(w.study(running), "cancel", inv["invocation"], "--reason", "test over")
    w.wait_done(w.study(running), inv["invocation"])


# --------------------------------------------------------------------------- #
# 6. Never files
# --------------------------------------------------------------------------- #


def test_it_never_files_an_issue(world, monkeypatch):
    w = world
    calls = []

    def no_github(*a, **k):
        calls.append((a, k))
        raise AssertionError("the GitHub CLI was run")

    monkeypatch.setattr(github, "run", no_github)
    turn_on(w)
    _unattended(monkeypatch)
    s = Session(w, default={"level": "project-bug"})
    doc = s.run()
    assert [st for _, st in s.done] == ["open", "floor", "plan", "study", "verdict", "action"]
    assert doc["findings"] == [] and doc["done"] == 1
    c = _case(w, w.case_id)
    assert c["stage"] == "action" and c["action"]["route"] == "issue"
    assert (store.case_dir(w.ws, w.case_id) / "action" / "issue.md").is_file()
    (it,) = _items(w, "issue-approval")
    assert inbox.status(w.ws, it) == "open"
    # The owner's go, in the inbox: an unattended run still leaves it.
    iid = it["item_id"]
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(True), environ=w.environ(True),
                          out=lambda x: None)
    assert out["done"] == [] and apply_mod.NEVER_UNATTENDED in out["left"][0]
    s2 = Session(w)
    s2.run()
    assert s2.done == []
    with pytest.raises(unattended.Refused):
        action.file(w.ws, w.case_id, source="inbox", item=iid, tools=w.tools(True))
    assert _case(w, w.case_id)["action"]["filed"] is None
    assert not [e for e in _events(w, w.case_id) if e["kind"] == "go-used"
                and e["detail"].get("kind") == "issue"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 7. "Can't tell" always asks
# --------------------------------------------------------------------------- #


def _at_verdict(w, monkeypatch):
    turn_on(w)
    _unattended(monkeypatch)
    s = Session(w)
    # Drive to the verdict only: the session with the rule on does open,
    # plan and study; stop before the verdict.
    real = s.do

    def upto(e):
        if e["step"] == "verdict":
            raise _Stop()
        return real(e)

    s.do = upto
    with pytest.raises(_Stop):
        s.run()
    assert _case(w, w.case_id)["stage"] == "verdict"
    return s


class _Stop(Exception):
    pass


def _blind_spot(w):
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    path, evs = stages.ask_value(w.ws, c, key="decode-pod-kv-size",
                                 question="What KV cache size do the decode pods run?",
                                 why="the config was not collected", by="t")
    q.save(c)
    q.add_events(w.case_id, evs)
    return path.stem


def _cant_tell(w, **kw):
    return stages.verdict(w.ws, w.case_id, level="cant-tell",
                          reason="the answer turns on a value nobody recorded", by="t",
                          missing=["decode-pod-kv-size"], conditions={"commit": w.commit},
                          workaround=False, tools=w.tools(), **kw)


def test_an_unattended_cant_tell_is_refused_and_asks_the_owner_once(world, monkeypatch,
                                                                    capsys):
    """Refused, with no verdict written; the code itself asks the owner what
    would answer it and whether to try again (a try-again item at the
    verdict), so the question never rests on the agent (final check, gap
    on "can't tell"). Asked once: a second refusal writes nothing more."""
    w = world
    _at_verdict(w, monkeypatch)
    vpath = store.case_dir(w.ws, w.case_id) / stages.VERDICT_FILE
    e = next(x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id)
    assert (e["step"], e["may_go_on"]) == ("verdict", True)
    assert "can't tell" in e["agent_work"]
    with pytest.raises(unattended.Refused, match="always asks the owner") as exc:
        _cant_tell(w)
    assert not vpath.exists()
    (bs,) = _case(w, w.case_id)["blind_spots"]
    assert bs["stage"] == "verdict" and bs["key"] == stages.CANT_TELL_KEY
    assert f"item {bs['item_id']}" in str(exc.value)
    item = w.item(bs["item_id"])
    assert item["kind"] == stages.TRY_AGAIN_KIND and item["case_id"] == w.case_id
    assert item["choices"] == ["supply", "try-again", "end"]
    assert bs["kind"] == stages.TRY_AGAIN_KIND
    words = Path(item["path"]).read_text(encoding="utf-8")
    assert "tries again" in words and "decode-pod-kv-size" in words
    e = next(x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id)
    assert (e["stop"], e["items"]) == ("question", [bs["item_id"]])
    before_case, before_events = _case(w, w.case_id), _events(w, w.case_id)
    with pytest.raises(unattended.Refused):
        _cant_tell(w)
    assert _case(w, w.case_id) == before_case and _events(w, w.case_id) == before_events
    # Also when the owner was asked and could not say (what an attended
    # "can't tell" needs), and through the CLI, which reports a refusal.
    _blind_spot(w)
    before_case, before_events = _case(w, w.case_id), _events(w, w.case_id)
    with pytest.raises(unattended.Refused):
        _cant_tell(w, environ=w.environ(True))
    from ascender import cli
    rc = cli.main(["case", "verdict", w.case_id, "--workspace", str(w.ws), "--level",
                   "cant-tell", "--reason", "x", "--missing", "decode-pod-kv-size"])
    out = capsys.readouterr().out
    assert rc == 2 and out.startswith("REFUSED: ") and "always asks the owner" in out
    assert not vpath.exists()
    assert _case(w, w.case_id) == before_case and _events(w, w.case_id) == before_events


def test_with_the_owner_there_cant_tell_works_as_before(world, monkeypatch):
    w = world
    _at_verdict(w, monkeypatch)
    _blind_spot(w)
    monkeypatch.delenv(unattended.ENV)
    with pytest.raises(unattended.Refused):            # named unattended: still refused
        _cant_tell(w, environ=w.environ(True))
    res = _cant_tell(w)
    assert res["state"] == "written"
    v = json.loads((store.case_dir(w.ws, w.case_id) / stages.VERDICT_FILE).read_text())
    assert v["level"] == "cant-tell" and v["missing"] == ["decode-pod-kv-size"]
    assert _case(w, w.case_id)["closed"]["as"] == "cant-tell"


def test_an_unattended_verdict_of_another_level_is_as_before(world, monkeypatch):
    w = world
    _at_verdict(w, monkeypatch)
    res = stages.verdict(w.ws, w.case_id, level="nothing-to-do", reason="it holds", by="t",
                         conditions={"commit": w.commit}, workaround=False, tools=w.tools(True))
    assert res["state"] == "written" and _case(w, w.case_id)["status"] == "closed"


# --------------------------------------------------------------------------- #
# 8. A queued request puts its finding first
# --------------------------------------------------------------------------- #


def test_a_queued_request_puts_its_finding_first(world, monkeypatch):
    w = world
    other = w.add_case("p1-20261121-y", title="Replies are slow at the busiest hour")
    _unattended(monkeypatch)
    plain = [e["case_id"] for e in M.next_steps(w.ws)["findings"]]
    assert set(plain) == {w.case_id, other}
    last = plain[-1]
    d = w.ws / "guide" / "requests"
    d.mkdir(parents=True)
    (d / "r-1.json").write_text(json.dumps({
        "schema": "guide-request/1", "asked_at": "2026-11-25T10:02:00Z",
        "steps": [{"case_id": last, "step": "checkout"}]}))
    doc = M.next_steps(w.ws)
    assert doc["findings"][0]["case_id"] == last
    assert doc["findings"][0]["requested"][0]["request_id"] == "r-1"
    s = Session(w)
    s.run()
    assert s.done[0] == (last, "open")               # the requested one moved first
    # The request granted nothing: with the rule off, the plan still asks.
    assert {st for st, _ in s.stops().values()} == {"go"}
    assert len(_items(w, "plan-approval")) == 2


# --------------------------------------------------------------------------- #
# 9. A "can't tell" is asked of the owner, and waits on them (review of step 3)
# --------------------------------------------------------------------------- #


def _asked_cant_tell(w, monkeypatch):
    """Rule on, unattended: the answer can't tell, so the session asks (as
    the tick skill says) and gives no verdict."""
    turn_on(w)
    _unattended(monkeypatch)
    s = Session(w, default={"level": "cant-tell"})
    s.run()
    assert [st for c, st in s.done if c == w.case_id] == ["open", "floor", "plan", "study",
                                                          "verdict"], s.done
    (iid,) = s.asked
    return s, iid


def test_a_cant_tell_is_asked_and_the_finding_waits_on_you(world, monkeypatch):
    w = world
    s, iid = _asked_cant_tell(w, monkeypatch)
    assert not (store.case_dir(w.ws, w.case_id) / stages.VERDICT_FILE).exists()
    item = w.item(iid)
    assert item["kind"] == stages.TRY_AGAIN_KIND and item["case_id"] == w.case_id
    assert item["choices"] == ["supply", "try-again", "end"]
    assert "try again" in Path(item["path"]).read_text(encoding="utf-8")
    (e,) = s.last["findings"]
    assert (e["stop"], e["may_go_on"], e["items"]) == ("question", False, [iid])
    # The map counts it as waiting on you, not as moving on by itself.
    m = guide.build_map(w.ws)
    assert m["top"]["in_progress"]["waits_on_you"] == 1
    assert m["top"]["in_progress"]["moving_on"] == 0
    top = "\n".join(guide.top_lines(m))
    assert "1 question waits on you" in top
    # The next scheduled run asks nothing more and does nothing at the verdict.
    s2 = Session(w)
    s2.run()
    assert s2.done == [] and s2.stops()[w.case_id] == ("question", None)


def test_end_closes_the_finding_as_cant_tell(world, monkeypatch):
    w = world
    s, iid = _asked_cant_tell(w, monkeypatch)
    w.answer(iid, item=iid, choice="end", who="Avery", note="not worth more logs")
    s2 = Session(w)
    s2.run()
    c = _case(w, w.case_id)
    assert (c["status"], c["closed"]["as"], c["closed"]["who"]) == ("closed", "cant-tell",
                                                                     "Avery")
    assert "not worth more logs" in c["closed"]["reason"]
    assert c["blind_spots"][-1]["answered"]["choice"] == "end"
    kinds = [e["kind"] for e in _events(w, w.case_id)]
    assert "try-again-choice" in kinds and kinds[-1] == "closed"
    from ascender import report
    assert "try-again-choice" in report.EVENT_KINDS
    assert iid in inbox.handled(w.ws)
    assert not (store.case_dir(w.ws, w.case_id) / stages.VERDICT_FILE).exists()


def test_try_again_sets_the_round_aside_and_plans_again(world, monkeypatch):
    w = world
    s, iid = _asked_cant_tell(w, monkeypatch)
    old_study = w.study()
    w.answer(iid, item=iid, choice="try-again", who="Avery",
             note="capture the decode pods' config")
    out = apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)
    assert out["left"] == [], out
    c = _case(w, w.case_id)
    assert (c["status"], c["stage"], c["answer"], c["plan"]["approved"]
            if c.get("plan") and "approved" in c["plan"] else None) == \
        ("open", "open", None, None)
    (r,) = c["rounds"]
    assert r["answer"] and "capture the decode pods' config" in r["why"]
    assert c["questions"][-1]["text"] == "Try again: capture the decode pods' config"
    assert c["blind_spots"][-1]["answered"]["choice"] == "try-again"
    kinds = [e["kind"] for e in _events(w, w.case_id)]
    assert kinds[-3:] == ["try-again-choice", "set-aside", "stage"]
    # the next run opens a new study and plans again: nothing is launched
    # without a go
    e = next(x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id)
    assert e["step"] == "open"
    assert old_study.is_dir()
    # a second answer to the same question is refused
    with pytest.raises(stages.StageError, match="answered already|no longer at its verdict"):
        stages.try_again(w.ws, w.case_id, key=c["blind_spots"][-1]["key"], choice="end",
                         who="Avery", source="inbox", tools=w.tools())


def test_supply_in_chat_records_the_fact_and_ends_the_question(world, monkeypatch, capsys):
    w = world
    s, iid = _asked_cant_tell(w, monkeypatch)
    key = _case(w, w.case_id)["blind_spots"][-1]["key"]
    from ascender import cli
    args = ["case", "try-again", w.case_id, "--workspace", str(w.ws), "--key", key,
            "--choice", "supply", "--value", "64 GiB", "--who", "Avery"]
    assert cli.main(args) == 2 and "REFUSED" in capsys.readouterr().out   # unattended
    monkeypatch.delenv(unattended.ENV)
    assert cli.main(args) in (0, None)
    c = _case(w, w.case_id)
    assert c["supplied_facts"][-1]["value"] == "64 GiB" and c["stage"] == "verdict"
    assert c["blind_spots"][-1]["answered"]["choice"] == "supply"
    assert iid in inbox.handled(w.ws)


def test_try_again_is_asked_only_at_the_verdict(world, monkeypatch):
    w = world
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    assert c["stage"] != "verdict"
    with pytest.raises(stages.StageError, match="only at the verdict"):
        stages.ask_try_again(w.ws, c, key="cant-tell:x", question="q", why="w", by="t")


def test_an_old_blind_spot_answered_nobody_can_tell_still_waits_for_a_session(
        world, monkeypatch):
    """A can't-tell asked as a blind spot before the try-again item
    (2026-12-02), answered "unknown": only a session with you goes on."""
    w = world
    _at_verdict(w, monkeypatch)
    iid = _blind_spot(w)
    w.answer(iid, item=iid, choice="unknown", who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)["left"] == []
    (e,) = [x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id]
    assert (e["stop"], e["may_go_on"]) == ("session", False)
    assert "you said nobody can tell decode-pod-kv-size" in e["why"]
    monkeypatch.delenv(unattended.ENV)
    (e,) = [x for x in M.next_steps(w.ws, environ={})["findings"]
            if x["case_id"] == w.case_id]
    assert (e["step"], e["may_go_on"]) == ("verdict", True)


def test_a_value_you_give_brings_the_finding_back_to_its_verdict(world, monkeypatch):
    w = world
    s, iid = _asked_cant_tell(w, monkeypatch)
    w.answer(iid, item=iid, choice="supply", value="64 GiB", who="Avery")
    s2 = Session(w)                                          # now the answer can tell
    s2.run()
    assert s2.done == [(w.case_id, "verdict"), (w.case_id, "action")], s2.done
    v = json.loads((store.case_dir(w.ws, w.case_id) / stages.VERDICT_FILE).read_text())
    assert v["level"] == "deployment-config" and v["workaround"] is False


def test_a_value_asked_before_the_verdict_does_not_stop_it(world, monkeypatch):
    """Only a value asked at the verdict (a "can't tell") holds it for you;
    one asked earlier, say the commit when the code was checked out, does
    not."""
    w = world
    _at_verdict(w, monkeypatch)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["blind_spots"].append({"key": "commit:router", "item_id": "x-1", "asked_at": DAY,
                             "question": "q", "why": "w", "stage": "open",
                             "answered": {"choice": "unknown", "who": "Avery",
                                          "source": "inbox", "at": DAY}})
    q.save(c)
    (e,) = [x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id]
    assert (e["step"], e["may_go_on"]) == ("verdict", True)
