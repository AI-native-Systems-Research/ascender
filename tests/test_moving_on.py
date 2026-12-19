"""`ascender move-on`: the list the scheduled run moves findings on by
(findings guide design, owner 2026-11-25, "The scheduled run"; build step 3).

Each stage and special state gives the right next step or stop; with the
standing rule off an unattended session does only what it did before the
rule; with it on, the agent's steps may go on; busy is workspace-wide;
requested findings come first; the list, its text and the CLI write
nothing; every command the list names parses; Ascender's notes are written
safely and the map shows them. Small made-up workspaces only
(tests/guide_fakes.py): no runtime, network, cluster or GitHub.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import cli, guide, ledger, moving_on as M, standing_rule as SR, unattended
from ascender.cases import store

ROOT = Path(__file__).resolve().parents[1]
UNATTENDED = {unattended.ENV: "1"}
ATTENDED: dict[str, str] = {}
PLAN_OK = gf.approval("plan")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return gf.Workspace(tmp_path / "ws")


def on(ws, steps=None):
    if steps is None:
        return SR.turn_on(ws.root, who="Robin Owner", environ={})["event"]
    ev = ledger.make(SR.ON, who="Robin Owner", source="chat", cluster_id=gf.CLUSTER_ID,
                     pool_id=ledger.CLUSTER, detail={"steps": list(steps)})
    ledger.append(ledger.workspace_events(ws.root), [ev])
    return ev


def entry(ws, cid, environ=ATTENDED, **kw):
    doc = M.next_steps(ws.root, environ=environ, **kw)
    return next(e for e in doc["findings"] if e["case_id"] == cid)


def at_run(ws, cid, rung, **fields):
    return ws.case(cid, stage="run", checkouts=[gf.checkout()],
                   plan=gf.plan(rung, approved=PLAN_OK), rung=rung,
                   approvals=[PLAN_OK] + list(fields.pop("approvals", [])), **fields)


def launch_approval(prep="prep-1"):
    return dict(gf.approval("launch"), prep_id=prep, approval_id=f"appr-{prep}")


# --------------------------------------------------------------------------- #
# Each stage and special state
# --------------------------------------------------------------------------- #


def test_open_plan_and_the_shape(ws):
    ws.case("oak-1", stage="open")
    ws.case("oak-2", stage="plan", checkouts=[gf.checkout()])
    doc = M.next_steps(ws.root, environ=ATTENDED)
    assert doc["schema"] == M.SCHEMA and doc["unattended"] is False
    assert set(doc) == {"schema", "unattended", "rule", "first", "simulator_busy",
                        "flags_waiting", "requests", "request_problems", "findings", "done",
                        "last", "case", "problems"}
    e1, e2 = (entry(ws, c) for c in ("oak-1", "oak-2"))
    assert (e1["step"], e1["map_step"], e1["command"]) == ("open", "checkout",
                                                          "ascender case open oak-1")
    assert (e2["step"], e2["map_step"], e2["command"]) == ("plan", "plan",
                                                          "ascender case plan oak-2")
    for e in (e1, e2):
        assert e["may_go_on"] and e["stop"] is None and e["items"] == []
        assert e["facts"] == f"ascender memory facts --case {e['case_id']}"
        assert e["notes"] == f"ascender move-on notes {e['case_id']}"
        assert e["label"] == SR.SESSION_TEXT[e["step"]]
    assert e2["agent_work"] == M.AGENT_WORK["plan"] and e1["agent_work"] is None
    assert [f["command"] for f in doc["first"]] == ["ascender cluster pick-up",
                                                    "ascender rules baselines-refresh",
                                                    "ascender rules early-refit",
                                                    "ascender inbox apply",
                                                    "ascender approvals --start-approved"]
    assert doc["last"] == list(M.LAST)
    for e in doc["findings"]:
        assert set(e) >= {"case_id", "step", "map_step", "may_go_on", "stop", "why"}
        assert e["stop"] in (None,) + M.STOPS


def test_a_reopen_that_kept_its_old_round_is_finished_first(ws):
    """Reopened by older code: back at Open or Plan with the old plan approved,
    or the old verdict, still on it. The plan step would refuse; the list
    names the step that sets the old round aside, and any session may do it."""
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()],
            plan=gf.plan(1, approved=PLAN_OK), approvals=[PLAN_OK])
    ws.case("oak-2", stage="open", verdict={"level": "nothing-to-do", "reason": "r"})
    ws.case("oak-3", stage="plan", checkouts=[gf.checkout()], plan=gf.plan(1))
    for cid in ("oak-1", "oak-2"):
        e = entry(ws, cid, environ=UNATTENDED)
        assert (e["step"], e["command"], e["may_go_on"]) == (
            "finish-reopen", f"ascender case finish-reopen {cid}", True), cid
        assert "reopened" in e["why"] and e["label"] == SR.SESSION_TEXT["finish-reopen"]
    assert entry(ws, "oak-3")["step"] == "plan"       # a plan not approved yet: as before


def test_plan_review_with_the_rule_off_is_a_go_or_unclear(ws):
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    iid = ws.go_item("plan-approval", case_id="oak-1")
    e = entry(ws, "oak-1")
    assert (e["may_go_on"], e["stop"], e["items"]) == (False, "go", [iid])
    ws.handle(iid)              # no item asks for the plan's go any more
    e = entry(ws, "oak-1")
    assert (e["step"], e["stop"]) == (None, "unclear")


@pytest.mark.parametrize("environ", [ATTENDED, UNATTENDED], ids=["attended", "unattended"])
def test_plan_review_with_the_rule_on_records_it_again(ws, environ):
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    iid = ws.go_item("plan-approval", case_id="oak-1")
    on(ws)
    e = entry(ws, "oak-1", environ)
    assert e["may_go_on"] and e["step"] == "plan" and e["command"] == "ascender case plan oak-1"
    assert e["agent_work"] is None                 # the plan is written: record it again
    assert "before the standing rule was on" in e["why"]
    ws.handle(iid)
    e = entry(ws, "oak-1", environ)
    assert e["may_go_on"] and e["step"] == "plan"


def test_a_draft_carded_before_the_rule_is_made_final_again(ws):
    ws.case("oak-1", stage="draft-answer", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            approvals=[PLAN_OK])
    iid = ws.go_item("draft-approval", case_id="oak-1")
    e = entry(ws, "oak-1", UNATTENDED)
    assert (e["stop"], e["items"]) == ("go", [iid])
    on(ws)
    e = entry(ws, "oak-1", UNATTENDED)
    assert e["may_go_on"] and e["step"] == "draft"


def test_run_at_each_rung(ws):
    at_run(ws, "oak-1", 1)
    at_run(ws, "oak-2", 2)
    at_run(ws, "oak-3", 3)
    at_run(ws, "oak-4", 3, rung3={"imported": {"at": "x"}, "ended": None})
    at_run(ws, "oak-5", 3, rung3={"imported": None, "ended": {"as": "rung3-abandoned"}})
    got = {c: entry(ws, c) for c in ("oak-1", "oak-2", "oak-3", "oak-4", "oak-5")}
    assert {c: (e["step"], e["map_step"]) for c, e in got.items()} == {
        "oak-1": ("study", "answer"), "oak-2": ("launch", "run"), "oak-3": ("rung3", "run"),
        "oak-4": ("draft", "answer"), "oak-5": ("draft", "answer")}
    assert all(e["may_go_on"] for e in got.values())
    assert got["oak-2"]["command"] == "ascender case ask-launch oak-2 --prep P"


def test_rung_2_approved_and_not_started_is_start(ws):
    at_run(ws, "oak-1", 2, approvals=[launch_approval("prep-1")])
    e = entry(ws, "oak-1")
    assert (e["step"], e["command"]) == ("start", "ascender approvals --start-approved")
    assert e["may_go_on"]


def test_rung_2_a_rule_approval_starts_only_while_the_rule_covers_launches(ws):
    """stages.launch refuses a run approved under the rule once the rule is
    off; the list then says to prepare it again (its go asks you), not to
    start it over and over."""
    rule = dict(launch_approval("prep-1"), source="standing-rule", who="ascender")
    at_run(ws, "oak-1", 2, approvals=[rule])
    on(ws)
    assert entry(ws, "oak-1")["step"] == "start"
    SR.turn_off(ws.root, who="Robin Owner", environ={})
    e = entry(ws, "oak-1")
    assert e["step"] == "launch" and "no longer covers it" in e["why"]
    assert entry(ws, "oak-1", UNATTENDED)["stop"] == "session"
    ws.update("oak-1", approvals=[PLAN_OK, rule, launch_approval("prep-2")])
    assert entry(ws, "oak-1")["step"] == "start"        # the owner's go still starts


def test_rung_2_finished_is_collect_and_a_new_approval_starts_first(ws):
    run = dict(gf.launch("completed"), prep_id="prep-1")
    at_run(ws, "oak-1", 2, approvals=[launch_approval("prep-1")], launches=[run])
    e = entry(ws, "oak-1")
    assert (e["step"], e["map_step"]) == ("collect", "answer") and e["may_go_on"]
    for state in ("failed", "cancelled"):
        ws.update("oak-1", launches=[dict(run, state=state)])
        assert entry(ws, "oak-1")["step"] == "collect"
    ws.update("oak-1", approvals=[PLAN_OK, launch_approval("prep-1"),
                                  launch_approval("prep-2")])
    assert entry(ws, "oak-1")["step"] == "start"


def test_rung_2_a_run_that_never_started_prepares_again(ws):
    at_run(ws, "oak-1", 2, launches=[dict(gf.launch("not_launched"), prep_id="prep-1")],
           approvals=[launch_approval("prep-1")])
    assert entry(ws, "oak-1")["step"] == "launch"


def test_run_with_no_rung_is_unclear(ws):
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()])
    e = entry(ws, "oak-1")
    assert (e["step"], e["stop"]) == (None, "unclear")


def test_draft_answer_and_verdict(ws):
    ws.case("oak-1", stage="draft-answer", plan=gf.plan(1, approved=PLAN_OK), rung=1)
    ws.case("oak-2", stage="verdict", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer())
    ws.case("oak-3", stage="verdict", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"))
    assert entry(ws, "oak-1")["step"] == "draft"
    e2, e3 = entry(ws, "oak-2"), entry(ws, "oak-3")
    assert (e2["step"], e2["map_step"]) == ("verdict", "verdict")
    assert "can't tell" in e2["agent_work"]
    assert (e3["step"], e3["map_step"], e3["command"]) == ("action", "work-item",
                                                          "ascender case action oak-3")


@pytest.mark.parametrize("level", sorted(guide.CLOSE_AFTER_VERDICT))
def test_a_level_that_closes_ends_the_path(ws, level):
    ws.case("oak-1", stage="verdict", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer(), verdict=gf.verdict(level))
    e = entry(ws, "oak-1")
    assert (e["step"], e["stop"], e["may_go_on"]) == (None, "end", False)


def test_running_stops_and_first_syncs_it(ws):
    at_run(ws, "oak-1", 2, launches=[gf.launch("running")])
    doc = M.next_steps(ws.root, environ=ATTENDED)
    (e,) = doc["findings"]
    assert (e["stop"], e["may_go_on"]) == ("running", False)
    assert "Running since" in e["why"]
    assert doc["simulator_busy"] == ["oak-1"]
    assert {"command": "ascender case sync oak-1",
            "why": "copy its run's records, to see whether the test ended"} in doc["first"]


def test_a_paused_finding_is_looked_at_first(ws):
    """Owner, 2026-11-30: dig first, then recommend. A finding a change
    paused, with no recommendation yet, is agent work, also unattended."""
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()], waiting="paused-stale",
            stale={"days": ["2026-11-24"], "item_id": None, "stage": "plan"})
    ws.item("staleness", case_id="oak-1")
    e = entry(ws, "oak-1", UNATTENDED)
    assert (e["step"], e["may_go_on"], e["stop"]) == ("stale", True, None)
    assert e["command"].startswith("ascender case stale-recommend oak-1 --choice C")
    assert "Recommend one" in e["agent_work"]


def test_paused_and_test_cluster_are_questions(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()], waiting="paused-stale",
            stale={"days": ["2026-11-24"], "item_id": None, "stage": "plan",
                   "recommendation": {"choice": "re-baseline", "because": "the router changed"}})
    iid = ws.item("staleness", case_id="oak-1")
    at_run(ws, "oak-2", 3, waiting="waiting-rung3",
           rung3={"item_id": "x", "approved": gf.approval("rung3"), "results_item": None,
                  "imported": None, "ended": None})
    rid = ws.item("rung3-results", case_id="oak-2")
    e1, e2 = entry(ws, "oak-1", UNATTENDED), entry(ws, "oak-2", UNATTENDED)
    assert (e1["stop"], e1["items"]) == ("question", [iid])
    assert (e2["stop"], e2["items"]) == ("question", [rid])
    assert e2["why"] == "YOUR INPUT: tell us when results are ready, or that none will come."


def test_waits_go_and_waits_input(ws):
    at_run(ws, "oak-1", 2)
    gid = ws.go_item("launch-approval", case_id="oak-1", code="RUN77")
    ws.case("oak-2", stage="open", waiting="blind-spot")
    qid = ws.item("blind-spot", case_id="oak-2", key=["oak-2", "commit:router"])
    e1, e2 = entry(ws, "oak-1"), entry(ws, "oak-2")
    assert (e1["stop"], e1["items"], e1["step"]) == ("go", [gid], None)
    assert e1["why"].startswith("a go waits on you: ")
    assert (e2["stop"], e2["items"]) == ("question", [qid])
    assert e2["why"].startswith("your input waits: ")


def test_items_at_a_step_already_done_do_not_stop_the_finding(ws):
    """A hand-score item (answer step) and a decision-fact item (verdict
    step) wait on you after the verdict, but the work item can still be
    drafted."""
    ws.case("oak-1", stage="verdict", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer(), verdict=gf.verdict("deployment-config"))
    hs = ws.item("hand-score", case_id="oak-1")
    fa = ws.item("fact-approval", case_id="oak-1")
    f = next(x for x in guide.build_map(ws.root)["findings"] if x["case_id"] == "oak-1")
    assert f["state"] == "waits-input"            # the map still says they wait on you
    e = entry(ws, "oak-1", UNATTENDED)
    assert e["may_go_on"] and e["step"] == "action" and e["items"] == []
    assert {hs, fa}.isdisjoint(e["items"])


def test_an_answered_item_is_applied_first(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    iid = ws.item("blind-spot", case_id="oak-1", key=["oak-1", "commit:router"])
    ws.answer(iid, "supply")
    e = entry(ws, "oak-1", UNATTENDED)
    assert (e["step"], e["command"], e["may_go_on"]) == ("apply", "ascender inbox apply", True)


@pytest.mark.parametrize("kind", M.NEEDS_SOMEONE)
def test_an_answered_issue_or_rung3_go_needs_a_session_with_you(ws, kind):
    at_run(ws, "oak-1", 3)
    iid = ws.go_item(kind, case_id="oak-1")
    ws.answer(iid, "go")
    e = entry(ws, "oak-1", UNATTENDED)
    assert (e["stop"], e["items"], e["may_go_on"]) == ("session", [iid], False)
    assert "someone present" in e["why"]
    on(ws)                                   # the rule never changes that
    assert entry(ws, "oak-1", UNATTENDED)["stop"] == "session"
    e = entry(ws, "oak-1", ATTENDED)         # with you here, apply acts on it
    assert (e["step"], e["may_go_on"]) == ("apply", True)


def test_done_findings_are_not_listed(ws):
    ws.case("oak-1", stage="action", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer(), verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    ws.case("oak-2", stage="verdict", status="closed", closed=gf.closed(
        "nothing-to-do", "2026-11-24T08:00:00Z"), verdict=gf.verdict("nothing-to-do"))
    ws.case("oak-3", stage="open")
    doc = M.next_steps(ws.root, environ=ATTENDED)
    assert [e["case_id"] for e in doc["findings"]] == ["oak-3"]
    assert doc["done"] == 2


# --------------------------------------------------------------------------- #
# The standing rule, attended and not
# --------------------------------------------------------------------------- #


def rule_world(ws):
    """One finding at each step the rule decides for a scheduled session."""
    ws.case("oak-open", stage="open")
    ws.case("oak-plan", stage="plan", checkouts=[gf.checkout()])
    at_run(ws, "oak-study", 1)
    at_run(ws, "oak-launch", 2)
    at_run(ws, "oak-collect", 2, launches=[dict(gf.launch("completed"), prep_id="prep-1")],
           approvals=[launch_approval("prep-1")])
    at_run(ws, "oak-rung3", 3)
    ws.case("oak-draft", stage="draft-answer", plan=gf.plan(1, approved=PLAN_OK), rung=1)
    ws.case("oak-verdict", stage="verdict", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer())
    ws.case("oak-action", stage="verdict", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer(), verdict=gf.verdict("deployment-config"))


GATED = {"oak-study": "study", "oak-collect": "collect", "oak-draft": "draft",
         "oak-verdict": "verdict", "oak-launch": "launch"}
ALWAYS = {"oak-open": "open", "oak-plan": "plan", "oak-rung3": "rung3",
          "oak-action": "action"}


def by_id(doc):
    return {e["case_id"]: e for e in doc["findings"]}


def test_rule_off_unattended_only_what_a_session_did_before(ws):
    rule_world(ws)
    got = by_id(M.next_steps(ws.root, environ=UNATTENDED))
    for cid, step in GATED.items():
        e = got[cid]
        assert (e["step"], e["stop"], e["may_go_on"]) == (step, "session", False), cid
        assert "needs a session with you here" in e["why"]
        assert "the standing rule is off" in e["why"]
    for cid, step in ALWAYS.items():
        assert (got[cid]["step"], got[cid]["may_go_on"]) == (step, True), cid


def test_rule_off_attended_everything_may_go_on(ws):
    rule_world(ws)
    got = by_id(M.next_steps(ws.root, environ=ATTENDED))
    for cid, step in {**GATED, **ALWAYS}.items():
        assert (got[cid]["step"], got[cid]["may_go_on"]) == (step, True), cid
        assert "you are here" in got[cid]["why"]


def test_rule_on_unattended_the_agents_steps_may_go_on(ws):
    rule_world(ws)
    ev = on(ws)
    doc = M.next_steps(ws.root, environ=UNATTENDED)
    assert doc["rule"]["on"] and doc["rule"]["steps"] == list(SR.STEPS)
    got = by_id(doc)
    for cid, step in {**GATED, **ALWAYS}.items():
        assert (got[cid]["step"], got[cid]["may_go_on"]) == (step, True), cid
    for cid in GATED:
        assert ev["event_id"] in got[cid]["why"]


def test_an_on_event_without_draft_or_launch_still_stops_them(ws):
    rule_world(ws)
    on(ws, steps=[SR.PLAN])
    got = by_id(M.next_steps(ws.root, environ=UNATTENDED))
    for cid, step in GATED.items():
        assert (got[cid]["step"], got[cid]["stop"]) == (step, "session"), cid
    on(ws, steps=[SR.PLAN, SR.DRAFT])
    got = by_id(M.next_steps(ws.root, environ=UNATTENDED))
    assert got["oak-launch"]["stop"] == "session"
    assert all(got[c]["may_go_on"] for c in GATED if c != "oak-launch")


def test_session_steps_rest_on_the_list_or_on_nothing():
    for step, rests in SR.SESSION_STEPS.items():
        assert rests is None or rests in SR.LIST, step
    assert set(SR.SESSION_TEXT) == set(SR.SESSION_STEPS)
    assert set(M.COMMANDS) | {"notes"} == set(SR.SESSION_STEPS)
    assert set(M.MAP_STEP) == set(SR.SESSION_STEPS)
    assert set(M.AGENT_WORK) <= set(SR.SESSION_STEPS)
    assert all(v is None or v in guide.STEPS for v in M.MAP_STEP.values())
    assert SR.session_may(Path("/nonexistent"), "file", UNATTENDED)[0] is False


def test_run_finished_matches_stages():
    from ascender.cases import stages
    assert M.RUN_FINISHED == stages.RUN_FINISHED
    assert set(M.NEEDS_SOMEONE) <= set(guide.inbox.GO_KINDS)


# --------------------------------------------------------------------------- #
# One simulator run at a time
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("environ", [ATTENDED, UNATTENDED], ids=["attended", "unattended"])
def test_busy_stops_launch_and_start_workspace_wide(ws, environ):
    on(ws)
    at_run(ws, "oak-run", 2, launches=[gf.launch("running")])
    at_run(ws, "oak-launch", 2)
    at_run(ws, "oak-start", 2, approvals=[launch_approval("prep-9")])
    at_run(ws, "oak-study", 1)
    doc = M.next_steps(ws.root, environ=environ)
    got = by_id(doc)
    for cid, step in (("oak-launch", "launch"), ("oak-start", "start")):
        assert (got[cid]["step"], got[cid]["stop"]) == (step, "busy"), cid
        assert "oak-run" in got[cid]["why"] and "one at a time" in got[cid]["why"]
    assert got["oak-study"]["may_go_on"]
    assert doc["simulator_busy"] == ["oak-run"]
    assert "ascender case sync oak-run" in [f["command"] for f in doc["first"]]
    # With --case, busy is still the whole workspace's.
    one = M.next_steps(ws.root, case_id="oak-launch", environ=environ)
    assert [e["case_id"] for e in one["findings"]] == ["oak-launch"]
    assert one["findings"][0]["stop"] == "busy" and one["simulator_busy"] == ["oak-run"]
    assert one["case"] == "oak-launch"


def test_the_rule_is_asked_before_busy(ws):
    at_run(ws, "oak-run", 2, launches=[gf.launch("running")])
    at_run(ws, "oak-launch", 2)
    assert entry(ws, "oak-launch", UNATTENDED)["stop"] == "session"


# --------------------------------------------------------------------------- #
# Requests from the page
# --------------------------------------------------------------------------- #


def request(ws, rid, steps, asked_at="2026-11-25T10:02:00Z"):
    d = ws.root / "guide" / "requests"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{rid}.json"
    p.write_text(json.dumps({"schema": "guide-request/1", "asked_at": asked_at,
                             "steps": [{"case_id": c, "step": s} for c, s in steps]}))
    return p


def test_requested_findings_come_first_oldest_first(ws):
    for c in ("oak-1", "oak-2", "oak-3"):
        ws.case(c, stage="open")
    plain = [e["case_id"] for e in M.next_steps(ws.root, environ=ATTENDED)["findings"]]
    a, b, c = plain
    request(ws, "r-new", [(a, "checkout")], asked_at="2026-11-25T11:00:00Z")
    request(ws, "r-old", [(c, "checkout")], asked_at="2026-11-25T09:00:00Z")
    doc = M.next_steps(ws.root, environ=ATTENDED)
    assert [e["case_id"] for e in doc["findings"]] == [c, a, b]
    first = doc["findings"][0]
    assert first["requested"] == [{"request_id": "r-old", "step": "checkout",
                                   "asked_at": "2026-11-25T09:00:00Z"}]
    assert [r["request_id"] for r in doc["requests"]] == ["r-old", "r-new"]
    assert doc["findings"][2]["requested"] == []


def test_a_request_grants_nothing(ws):
    at_run(ws, "oak-1", 1)
    request(ws, "r-1", [("oak-1", "answer")])
    e = entry(ws, "oak-1", UNATTENDED)
    assert e["requested"] and (e["step"], e["stop"]) == ("study", "session")


@pytest.mark.parametrize("body", [
    {"schema": "guide-request/1", "asked_at": "x", "steps": [{"case_id": "oak-1",
                                                            "step": "file"}]},
    {"schema": "guide-request/1", "asked_at": "x", "steps": [{"case_id": "oak-1",
                                                            "step": "plan"}],
     "command": "ascender case file oak-1"},
    {"schema": "guide-request/1", "asked_at": "x",
     "steps": [{"case_id": "oak-1", "step": "plan", "go": "yes"}]},
], ids=["a-step-not-asked-for", "a-command", "a-go"])
def test_a_bad_request_file_is_a_problem_never_a_step(ws, body):
    ws.case("oak-1", stage="open")
    d = ws.root / "guide" / "requests"
    d.mkdir(parents=True)
    (d / "r-bad.json").write_text(json.dumps(body))
    doc = M.next_steps(ws.root, environ=ATTENDED)
    assert doc["requests"] == []
    assert len(doc["request_problems"]) == 1
    assert doc["request_problems"][0].startswith("guide/requests/r-bad.json: ")
    assert doc["findings"][0]["requested"] == []
    assert any("Not a request, never acted on" in x for x in M.lines(doc))


def test_a_linked_request_file_is_not_read(ws, tmp_path):
    ws.case("oak-1", stage="open")
    real = request(ws, "r-real", [("oak-1", "checkout")])
    outside = tmp_path / "outside.json"
    outside.write_bytes(real.read_bytes())
    real.unlink()
    (ws.root / "guide" / "requests" / "r-link.json").symlink_to(outside)
    doc = M.next_steps(ws.root, environ=ATTENDED)
    assert doc["requests"] == [] and len(doc["request_problems"]) == 1
    assert doc["findings"][0]["requested"] == []


# --------------------------------------------------------------------------- #
# --case, the CLI, and nothing written
# --------------------------------------------------------------------------- #


def test_an_unknown_finding_is_refused(ws, capsys):
    with pytest.raises(M.MoveOnError):
        M.next_steps(ws.root, case_id="nope")
    rc = cli.main(["move-on", "--workspace", str(ws.root), "--case", "nope"])
    out = capsys.readouterr().out
    assert rc == 1 and out.startswith("STOPPED: ")


def rich(ws):
    rule_world(ws)
    at_run(ws, "oak-run", 2, launches=[gf.launch("running")])
    ws.case("oak-done", stage="action", plan=gf.plan(1, approved=PLAN_OK), rung=1,
            answer=gf.answer(), verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    gid = ws.go_item("launch-approval", case_id="oak-launch", code="RUN77")
    iid = ws.go_item("issue-approval", case_id="oak-rung3", code="ISS11")
    ws.answer(iid, "go")
    ws.item("blind-spot", case_id="oak-open", key=["oak-open", "traffic"])
    ws.pending(3)
    ws.tick("2026-11-25", signals=4, waiting=3)
    request(ws, "r-1", [("oak-plan", "plan")])
    (ws.root / "guide" / "requests" / "r-bad.json").write_text("{}")
    ws.notes("oak-plan", "What it means: cheap to check.")
    return gid


def test_reading_writes_nothing(ws, capsys):
    rich(ws)
    on(ws)
    before = gf.tree(ws.root)
    for environ in (ATTENDED, UNATTENDED):
        doc = M.next_steps(ws.root, environ=environ)
        M.lines(doc)
        M.next_steps(ws.root, case_id="oak-plan", environ=environ)
    for args in (["move-on"], ["move-on", "--json"], ["move-on", "--case", "oak-plan"],
                 ["move-on", "--case", "oak-plan", "--json"], ["map", "--top"],
                 ["map", "--top", "--json"]):
        assert cli.main(args + ["--workspace", str(ws.root)]) == 0, args
    capsys.readouterr()
    assert gf.tree(ws.root) == before


def test_on_an_empty_workspace(tmp_path, capsys):
    d = tmp_path / "empty"
    d.mkdir()
    assert cli.main(["move-on", "--workspace", str(d), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["findings"] == [] and doc["done"] == 0
    assert cli.main(["move-on", "--workspace", str(d)]) == 0
    text = capsys.readouterr().out
    assert "No finding is in progress." in text and "Last, run:" in text
    assert list(d.iterdir()) == []


def test_the_cli_json_is_next_steps(ws, capsys, monkeypatch):
    rich(ws)
    monkeypatch.setenv(unattended.ENV, "1")
    assert cli.main(["move-on", "--workspace", str(ws.root), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc == json.loads(json.dumps(M.next_steps(ws.root)))
    assert doc["unattended"] is True
    assert cli.main(["move-on", "--workspace", str(ws.root)]) == 0
    assert capsys.readouterr().out.splitlines() == M.lines(M.next_steps(ws.root))


def test_map_top_prints_the_top_part_only(ws, capsys):
    rich(ws)
    doc = guide.build_map(ws.root)
    assert cli.main(["map", "--top", "--workspace", str(ws.root)]) == 0
    assert capsys.readouterr().out.splitlines() == guide.top_lines(doc)
    assert cli.main(["map", "--top", "--json", "--workspace", str(ws.root)]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(doc["top"]))


# --------------------------------------------------------------------------- #
# Every command the list names exists
# --------------------------------------------------------------------------- #

SAMPLE = {"ID": "oak-1", "P": "prep-1", "L": "deployment-config", "R": "made-up-reason",
          "K=V": "commit=abc", "yes|no": "no", "FIELD=REASON": "goal=none-fits",
          "K": "cant-tell:x", "Q": "a-question", "W": "a-reason", "C": "keep-going",
          "B": "a-because", "F": "changes/2026-11-24.json"}


def concrete(command: str) -> list[str]:
    words = command.replace("[", " ").replace("]", " ").replace("...", " ").split()
    assert words[0] == "ascender", command
    return [SAMPLE.get(w, w) for w in words[1:]]


def commands_named(doc):
    out = [f["command"] for f in doc["first"]] + list(doc["last"])
    for e in doc["findings"]:
        out += [x for x in (e["command"], e["facts"], e["notes"]) if x]
    return out


def test_every_command_the_list_names_parses(ws):
    rich(ws)
    parser = cli.build_parser()
    named = set(commands_named(M.next_steps(ws.root, environ=ATTENDED)))
    named |= {c.format(id="ID", day="2026-01-10") for c in M.COMMANDS.values()}
    named |= {M.FACTS.format(id="ID"), M.NOTES.format(id="ID"), *M.LAST}
    assert len(named) > 10
    for c in sorted(named):
        args = parser.parse_args(concrete(c))       # parse only: nothing runs
        assert callable(getattr(args, "func", None)), c
    # The verdict's optional parts parse too.
    parser.parse_args(concrete("ascender case verdict ID --level L --reason R "
                               "--condition K=V"))
    # How the agent asks when the answer can't tell (named in the verdict's work).
    a = parser.parse_args(concrete(M.ASK_CMD.strip("`").format(id="ID")))
    assert callable(a.func) and a.key == "cant-tell:x"


def test_the_verdict_command_names_every_field_the_verdict_needs():
    """The verdict refuses a ledger field with no value and no reason, and
    `workaround` is set only by --workaround: the listed form must name it,
    and --why for the rest (review of build step 3). The scheduled-run
    driver fills in this very form (tests/scheduled_fakes.fill)."""
    c = M.COMMANDS["verdict"]
    assert "--workaround yes|no" in c and "[--why FIELD=REASON ...]" in c
    a = cli.build_parser().parse_args(concrete(c.format(id="ID")))
    assert a.workaround == "no" and a.why == ["goal=none-fits"]
    # A "can't tell" asks whether to try again, not for a value (2026-12-02).
    assert "ask-try-again" in M.AGENT_WORK["verdict"]
    assert "ask-value" not in M.AGENT_WORK["verdict"]


def test_a_workspace_before_the_subcommand_is_kept():
    parser = cli.build_parser()
    a = parser.parse_args(["move-on", "--workspace", "/w", "notes", "oak-1"])
    assert a.workspace == "/w" and a.case_id == "oak-1" and a.func is M._notes_cmd
    a = parser.parse_args(["move-on", "notes", "oak-1", "--workspace", "/v"])
    assert a.workspace == "/v"


# --------------------------------------------------------------------------- #
# The text says "finding"
# --------------------------------------------------------------------------- #

_CODE = re.compile(r"`[^`]*`")


def test_the_text_says_finding_not_case(ws):
    rich(ws)
    on(ws)
    ids = {e["case_id"] for e in M.next_steps(ws.root)["findings"]} | {"oak-done"}
    for environ in (ATTENDED, UNATTENDED):
        doc = M.next_steps(ws.root, environ=environ)
        text = "\n".join(M.lines(doc))
        assert "finding" in text
        bare = _CODE.sub("", text)
        for cid in sorted(ids, key=len, reverse=True):
            bare = bare.replace(cid, "")
        bare = re.sub(r"(?:cases|inbox|guide)/\S+", "", bare)
        assert not re.search(r"\bcases?\b", bare, re.I), [
            line for line in bare.splitlines() if re.search(r"\bcases?\b", line, re.I)]


def test_the_text_shows_each_part_in_order(ws):
    gid = rich(ws)
    doc = M.next_steps(ws.root, environ=ATTENDED)
    lines = M.lines(doc)
    text = "\n".join(lines)
    order = ["Moving on: the standing rule is off", "First, run:",
             "3 flags wait to be grouped", "Asked from the page (1):",
             "Not a request, never acted on:", "in progress:", "1 finding is done",
             "Last, run:"]
    at = [text.index(x) for x in order]
    assert at == sorted(at), list(zip(order, at))
    assert "this session runs with you here" in text
    assert "Facts first: `ascender memory facts --case oak-plan`" in text
    assert "Then run: `ascender case plan oak-plan`" in text
    assert f"Do: {M.AGENT_WORK['plan']}" in text
    assert "Stops: a go waits on you: run a test." in text and f"Waits: item {gid}." in text
    assert "Stops: a test is running." in text
    assert "`ascender map --top`" in text
    assert all(len(line) <= 400 for line in lines)


# --------------------------------------------------------------------------- #
# Ascender's notes
# --------------------------------------------------------------------------- #


def notes_path(ws, cid):
    return store.case_dir(ws.root, cid) / guide.NOTES_FILE


def test_write_notes_writes_and_rewrites_and_the_map_shows_them(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    before = guide.build_map(ws.root)
    p = M.write_notes(ws.root, "oak-1", "Cost: low. Sure: fairly. Unknown: the mix.",
                      by="test")
    assert p == notes_path(ws, "oak-1")
    assert p.read_text() == "Cost: low. Sure: fairly. Unknown: the mix.\n"
    M.write_notes(ws.root, "oak-1", "state: done\nNew notes.\n", by="test")
    assert p.read_text() == "state: done\nNew notes.\n"            # as written: no front matter
    after = guide.build_map(ws.root)
    f0 = next(f for f in before["findings"] if f["case_id"] == "oak-1")
    f1 = next(f for f in after["findings"] if f["case_id"] == "oak-1")
    assert f1["notes"]["text"] == "state: done\nNew notes.\n"
    assert f1["notes"]["file"] == "cases/oak-1/guide-notes.md"
    assert {k: v for k, v in f1.items() if k != "notes"} == \
        {k: v for k, v in f0.items() if k != "notes"}
    assert "notes by Ascender" in "\n".join(guide.render(after))


def test_write_notes_refuses(ws, tmp_path):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    for bad, word in (("", "empty"), ("  \n", "empty"),
                      ("x" * (guide.MAX_NOTES_BYTES + 1), "over")):
        with pytest.raises(M.MoveOnError, match=word):
            M.write_notes(ws.root, "oak-1", bad, by="test")
    # Bytes, not characters: a non-ASCII text just over the limit.
    with pytest.raises(M.MoveOnError, match="over"):
        M.write_notes(ws.root, "oak-1", "é" * (guide.MAX_NOTES_BYTES // 2 + 1), by="test")
    M.write_notes(ws.root, "oak-1", "x" * guide.MAX_NOTES_BYTES, by="test")
    for cid in ("nope", "../oak-1", "oak-1/x", ""):
        with pytest.raises(M.MoveOnError):
            M.write_notes(ws.root, cid, "notes", by="test")
    assert not (ws.root / "cases" / "nope").exists()
    # A link where the notes go is not followed, and stays a link.
    target = tmp_path / "elsewhere.md"
    target.write_text("keep me")
    p = notes_path(ws, "oak-1")
    p.unlink()
    p.symlink_to(target)
    with pytest.raises(M.MoveOnError, match="not a regular file"):
        M.write_notes(ws.root, "oak-1", "notes", by="test")
    assert p.is_symlink() and target.read_text() == "keep me"
    p.unlink()
    p.mkdir()
    with pytest.raises(M.MoveOnError, match="not a regular file"):
        M.write_notes(ws.root, "oak-1", "notes", by="test")


def test_write_notes_refuses_a_linked_finding_folder(ws, tmp_path):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    real = store.case_dir(ws.root, "oak-1")
    moved = tmp_path / "moved"
    real.rename(moved)
    real.symlink_to(moved, target_is_directory=True)
    with pytest.raises(M.MoveOnError, match="not a folder"):
        M.write_notes(ws.root, "oak-1", "notes", by="test")
    assert not (moved / guide.NOTES_FILE).exists()


def test_the_notes_command(ws, capsys, monkeypatch):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    monkeypatch.setenv(unattended.ENV, "1")          # allowed unattended
    monkeypatch.setattr(sys, "stdin", io.StringIO("Notes from stdin.\n"))
    assert cli.main(["move-on", "--workspace", str(ws.root), "notes", "oak-1"]) == 0
    assert capsys.readouterr().out.strip() == "notes: cases/oak-1/guide-notes.md"
    assert notes_path(ws, "oak-1").read_text() == "Notes from stdin.\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert cli.main(["move-on", "notes", "oak-1", "--workspace", str(ws.root)]) == 1
    assert capsys.readouterr().out.startswith("STOPPED: ")
    monkeypatch.setattr(sys, "stdin", io.StringIO("x"))
    assert cli.main(["move-on", "notes", "nope", "--workspace", str(ws.root)]) == 1
    assert "no finding nope" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# It loads no investigation code
# --------------------------------------------------------------------------- #


def test_the_list_never_loads_the_investigation_code(ws):
    rich(ws)
    code = ("import sys; from ascender import moving_on; "
            f"d = moving_on.next_steps({str(ws.root)!r}, environ={{}}); moving_on.lines(d); "
            "print([m for m in sys.modules if m.startswith('ascender.investigation')"
            " or m == 'ascender.cases.stages'])")
    env = {k: v for k, v in os.environ.items() if k != unattended.ENV}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                       text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"
