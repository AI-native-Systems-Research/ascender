"""`ascender map` (findings guide design, owner 2026-11-25, build step 1).

One test per step and per special state, from small made-up workspaces
(tests/guide_fakes.py); every item waiting on you is placed exactly once;
the map writes nothing; the CLI. No real names, network, cluster or
runtime.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import guide

ROOT = Path(__file__).resolve().parents[1]


def find(doc, cid):
    for f in list(doc["findings"]) + list(doc["done"]):
        if f["case_id"] == cid:
            return f
    raise AssertionError(f"{cid} is not on the map")


def step(f, name):
    return next(s for s in f["steps"] if s["step"] == name)


def text(doc):
    return "\n".join(guide.render(doc))


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


# --------------------------------------------------------------------------- #
# The constants copied from stages (the map does not import it)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("who, source, text", [
    ("ascender", "standing-rule", "by Ascender, under the standing rule"),
    ("ascender", "agent", "by Ascender"),
    ("ascender", "grouping", "by Ascender"),
    (None, None, "by Ascender"),
    ("pat", "chat", "by pat, in chat"),
    ("pat", "inbox", "by pat, in the inbox"),
    ("pat", "ui", "by pat, on the page"),
    # A person's choice is never credited to Ascender, even with no name.
    ("", "chat", "by the owner, in chat"),
    (None, "ui", "by the owner, on the page"),
])
def test_who_text(who, source, text):
    assert guide.who_text(who, source) == text


def test_copied_constants_match_stages():
    from ascender.cases import stages
    assert guide.IN_FLIGHT == stages.IN_FLIGHT
    assert guide.LEVELS == stages.LEVELS
    assert guide.CLOSE_AFTER_VERDICT == stages.CLOSE_AFTER_VERDICT
    assert set(guide.ITEM_STEP) <= set(guide.inbox.KINDS)
    assert set(guide.AFFECTS) <= set(guide.inbox.KINDS)
    assert set(guide.INPUT_WHAT) | set(guide.GO_WHAT) == set(guide.inbox.KINDS)
    from ascender.changes import stale
    from ascender.cases import staleness
    assert guide.STALE_KIND == stale.KIND
    assert staleness.CHOICES == ("close-resolved", "re-baseline", "keep-going", "new-finding")
    assert set(guide.STALE_WORDS) == set(staleness.CHOICES)
    # the guide's words follow the stage, as the item's choices do
    assert guide.stale_choices("plan") == guide.STALE_CHOICES
    assert guide.stale_choices("verdict") == guide.STALE_CHOICES_FINAL


def test_the_map_never_loads_the_investigation_code(ws):
    """The map reads files only: building it loads no investigation module
    (stages, action and rung3 would pull in the runtime)."""
    rich(ws)
    code = ("import sys; from ascender import guide; "
            f"d = guide.build_map({str(ws.root)!r}); guide.render(d); "
            "print([m for m in sys.modules if m.startswith('ascender.investigation')])")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"


# --------------------------------------------------------------------------- #
# The steps
# --------------------------------------------------------------------------- #


def test_seen_from_flags(ws):
    ws.case("oak-1", days=["2026-11-23", "2026-11-24", "2026-11-25"], flags=2)
    f = find(guide.build_map(ws.root), "oak-1")
    s = step(f, "seen")
    assert s["state"] == "done"
    assert s["text"] == "3 days in a row: 11-23, 11-24, 11-25"
    assert s["by"] == "by Ascender"
    assert f["found"]["days"] == ["2026-11-23", "2026-11-24", "2026-11-25"]
    assert "Seen 3 days in a row: 11-23, 11-24, 11-25." in f["found"]["text"]
    assert "2 flags, grouped as one." in f["found"]["text"]
    assert f["found"]["flags"] == 2 and f["found"]["grouped"] is True


def test_seen_many_days_and_not_in_a_row(ws):
    days = ["2026-11-0%d" % d for d in (1, 2, 4, 5, 6, 7, 8)]
    ws.case("oak-1", days=days)
    s = step(find(guide.build_map(ws.root), "oak-1"), "seen")
    assert s["text"] == "7 days: 11-01, 11-02, 11-04, 11-05, 11-06 and 2 more"


def test_seen_from_a_question(ws):
    ws.case("oak-q", opened_from="question", opened_who="Robin", opened_source="chat",
            question="Why is the first reply slow?")
    f = find(guide.build_map(ws.root), "oak-q")
    s = step(f, "seen")
    assert s["state"] == "done"
    assert s["text"] == 'asked by you: "Why is the first reply slow?"'
    assert s["by"] == "by Robin, in chat"
    g = step(f, "grouped")
    assert g["state"] == "skipped"
    assert 'Asked by you: "Why is the first reply slow?"' in f["found"]["text"]


def test_grouped_with_an_unsure_grouping_item(ws):
    ws.case("oak-1", flags=2)
    iid = ws.item("grouping-unsure", case_id="oak-1")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    g = step(f, "grouped")
    assert g["state"] == "done" and g["text"] == "2 flags" and g["by"] == "by Ascender"
    assert [w["item_id"] for w in g["waits"]] == [iid]
    assert f["group"] == "input" and f["state"] == "waits-input"
    assert f"YOUR INPUT: say whether some warning signs are one problem. Item {iid}" in text(doc)


def test_checkout_with_a_commit_blind_spot(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    iid = ws.item("blind-spot", case_id="oak-1", key=["oak-1", "commit:router"])
    ws.update("oak-1", blind_spots=[{"key": "commit:router", "item_id": iid,
                                     "asked_at": "2026-11-25T06:00:00Z", "question": "?",
                                     "why": "?", "answered": None}])
    f = find(guide.build_map(ws.root), "oak-1")
    c = step(f, "checkout")
    assert c["state"] == "now"
    assert "can't find the commit" in c["text"]
    assert [w["item_id"] for w in c["waits"]] == [iid]
    assert f["group"] == "input"
    assert step(f, "plan")["state"] == "todo"


def test_a_commit_blind_spot_sits_at_checkout_past_that_step(ws):
    """The finding is at its plan: a blind spot about the commit still goes
    to "Code checked out", not to the current step (step 1 review)."""
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    iid = ws.item("blind-spot", case_id="oak-1", key=["oak-1", "commit:router"])
    ws.update("oak-1", blind_spots=[{"key": "commit:router", "item_id": iid,
                                     "answered": None}])
    f = find(guide.build_map(ws.root), "oak-1")
    assert step(f, "plan")["state"] == "now"
    assert [w["item_id"] for w in step(f, "checkout")["waits"]] == [iid]
    assert step(f, "plan")["waits"] == []


def test_checkout_done(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout("abcdef1234567890")])
    c = step(find(guide.build_map(ws.root), "oak-1"), "checkout")
    assert c["state"] == "done"
    assert c["text"] == "at the version oak runs (commit abcdef1)"


def test_a_blind_spot_that_is_not_about_the_commit_sits_at_the_current_step(ws):
    ws.case("oak-1", stage="verdict", checkouts=[gf.checkout()],
            plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), approvals=[gf.approval("plan")])
    iid = ws.item("blind-spot", case_id="oak-1", key=["oak-1", "metric"])
    ws.update("oak-1", blind_spots=[{"key": "traffic-mix", "item_id": iid,
                                     "answered": None}])
    f = find(guide.build_map(ws.root), "oak-1")
    assert [w["item_id"] for w in step(f, "verdict")["waits"]] == [iid]


def test_plan_in_review_with_its_go(ws):
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2),
            rung=2)
    iid = ws.go_item("plan-approval", case_id="oak-1", code="PLAN42")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    p = step(f, "plan")
    assert p["state"] == "now"
    assert p["text"].startswith("simulator (about 2 h, ~$6)")
    assert [w["item_id"] for w in p["waits"]] == [iid]
    assert p["waits"][0]["short_code"] == "PLAN42" and p["waits"][0]["need"] == "go"
    assert f["group"] == "go" and f["state"] == "waits-go"
    assert f["state_text"] == "Waits on your go: approve a test plan."
    assert step(f, "run")["state"] == "todo"
    t = text(doc)
    assert f"YOUR GO: approve the test plan? Item {iid}, code PLAN42" in t
    assert "`ascender inbox answer`" in t


def test_plan_approved_under_the_standing_rule(ws):
    rule = gf.approval("plan", who="ascender", source="standing-rule")
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=rule), rung=2, approvals=[rule])
    ws.event("oak-1", "plan-approved", who="ascender", source="standing-rule")
    doc = guide.build_map(ws.root)
    p = step(find(doc, "oak-1"), "plan")
    assert p["state"] == "done"
    assert p["by"] == "by Ascender, under the standing rule"
    assert p["under_standing_rule"] is True
    assert "by Ascender, under the standing rule" in text(doc)


def test_plan_approved_by_the_owner(ws):
    rec = gf.approval("plan", who="Robin", source="inbox")
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=rec), rung=2, approvals=[rec])
    p = step(find(guide.build_map(ws.root), "oak-1"), "plan")
    assert p["by"] == "by Robin, in the inbox" and p["under_standing_rule"] is False


def test_a_standing_rule_approval_only_in_the_event_still_shows(ws):
    """Step 2 may record the approval in its event only: the map reads it."""
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    ws.event("oak-1", "plan-approved", who="ascender", source="standing-rule")
    p = step(find(guide.build_map(ws.root), "oak-1"), "plan")
    assert p["state"] == "done" and p["under_standing_rule"] is True


def test_a_launch_under_the_standing_rule_reads_the_case_record_before_its_event(ws):
    """stages.sync writes a launch-approved event with source "agent" for
    any source not a person's, so only approvals[] keeps "standing-rule":
    the map must read the record first (step 1 review)."""
    rule = gf.approval("launch", who="ascender", source="standing-rule")
    ws.case("oak-1", stage="draft-answer", plan=gf.plan(2, approved=gf.approval("plan")),
            rung=2, approvals=[gf.approval("plan"), rule],
            launches=[gf.launch("completed", seconds=3600)])
    ws.event("oak-1", "launch-approved", who="ascender", source="agent")
    r = step(find(guide.build_map(ws.root), "oak-1"), "run")
    assert r["state"] == "done"
    assert r["by"] == "by Ascender, under the standing rule"
    assert r["under_standing_rule"] is True


def test_a_plan_record_comes_before_a_plan_event_that_disagrees(ws):
    rule = gf.approval("plan", who="ascender", source="standing-rule")
    ws.case("oak-1", stage="run", plan=gf.plan(2, approved=rule), rung=2)
    ws.event("oak-1", "plan-approved", who="Robin", source="chat")
    p = step(find(guide.build_map(ws.root), "oak-1"), "plan")
    assert p["by"] == "by Ascender, under the standing rule" and p["under_standing_rule"]


def test_run_skipped_at_rung_1(ws):
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(1, estimate="none", approved=gf.approval("plan")), rung=1)
    ws.rule_on()
    f = find(guide.build_map(ws.root), "oak-1")
    r = step(f, "run")
    assert r["state"] == "skipped" and r["text"] == "not needed: no simulator"
    assert step(f, "answer")["state"] == "now"
    assert step(f, "plan")["text"].startswith("code reading or telemetry, no simulator")
    assert f["state"] == "moving-on" and f["state_text"] == "Ascender moves it on by itself."


@pytest.mark.parametrize("fields", [
    # rung 1: the study rests on the draft answer, which the rule approves
    {"stage": "run", "rung": 1, "checkouts": [gf.checkout()],
     "plan": gf.plan(1, estimate="none", approved=gf.approval("plan"))},
    {"stage": "draft-answer", "rung": 1, "plan": gf.plan(1, approved=gf.approval("plan"))},
    {"stage": "verdict", "rung": 1, "plan": gf.plan(1, approved=gf.approval("plan")),
     "answer": gf.answer()},
])
def test_with_the_rule_off_a_step_the_scheduled_run_may_not_do_needs_a_session(ws, fields):
    """The map asks what `ascender move-on` asks (open question (al), final
    check): with the rule off, a scheduled session does no study, no draft
    and no verdict, so the map never says such a finding moves on by
    itself, nor offers "Do this now" for it."""
    from ascender import moving_on
    ws.tick(gf.DAY)
    ws.case("oak-1", **fields)
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "needs-session" and f["group"] == "input"
    assert f["state_text"].startswith("Its next step needs a session with you: ")
    assert f["next"] == guide.NEEDS_SESSION_NEXT
    assert "do-now" not in [b["do"] for b in f["buttons"]]
    ip = doc["top"]["in_progress"]
    assert ip["needs_session"] == 1 and ip["moving_on"] == 0 and ip["waits_on_you"] == 0
    assert any("1 needs a session with you" in line for line in guide.top_lines(doc))
    e = next(x for x in moving_on.next_steps(ws.root, environ={"ASCENDER_UNATTENDED": "1"})
             ["findings"] if x["case_id"] == "oak-1")
    assert e["stop"] == "session"
    # With the rule on, the same finding moves on by itself, as move-on says.
    ws.rule_on()
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["state"] == "moving-on"
    e = next(x for x in moving_on.next_steps(ws.root, environ={"ASCENDER_UNATTENDED": "1"})
             ["findings"] if x["case_id"] == "oak-1")
    assert e["may_go_on"]


def test_steps_a_scheduled_session_always_did_still_move_on_with_the_rule_off(ws):
    ws.case("oak-1", stage="open")
    ws.case("oak-2", stage="open", checkouts=[gf.checkout()])
    doc = guide.build_map(ws.root)
    assert {f["case_id"]: f["state"] for f in doc["findings"]} == {
        "oak-1": "moving-on", "oak-2": "moving-on"}


def test_launch_go_at_run(ws):
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan")), rung=2)
    iid = ws.go_item("launch-approval", case_id="oak-1", code="RUN77")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    r = step(f, "run")
    assert r["state"] == "now"
    assert [w["item_id"] for w in r["waits"]] == [iid]
    assert f["group"] == "go"
    assert doc["top"]["decisions"] == [{"item_id": iid, "case_id": "oak-1",
                                        "title": f["title"], "what": "run a test",
                                        "pool_id": "oak"}]
    assert f'1 decision waits on you: run a test for "{f["title"]}".' in text(doc)


def test_running(ws):
    ws.tick("2026-11-25")
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            approvals=[gf.approval("plan"), gf.approval("launch", source="inbox")],
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "running"
    assert f["state_text"] == "Running since 10:02 UTC, about 2 h. Nothing to do."
    assert f["running_since"] == "10:02"
    r = step(f, "run")
    assert r["state"] == "now" and r["text"] == "running since 10:02 UTC"
    assert r["by"] == "by Robin, in the inbox"
    assert doc["top"]["in_progress"]["running"] == 1
    assert "1 running a test (since 10:02)" in text(doc)


def test_running_since_an_earlier_day_says_the_day(ws):
    ws.tick("2026-11-25")
    ws.case("oak-1", stage="run", plan=gf.plan(2, estimate=None,
                                               approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("accepted", started_at="2026-11-24T23:10:00Z")])
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["state_text"] == ("Running since 23:10 UTC on 2026-11-24, time not known. "
                               "Nothing to do.")


def test_running_with_a_go_waiting_does_not_say_nothing_to_do(ws):
    """A test runs while a second go waits: the line says what waits, and
    the finding counts as waiting on you (lead, step 1)."""
    ws.tick("2026-11-25")
    ws.case("oak-1", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    ws.go_item("launch-approval", case_id="oak-1", key=["second"])
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert (f["state"], f["group"]) == ("running", "go")
    assert f["state_text"] == ("Running since 10:02 UTC, about 2 h. Also waiting on you: "
                               "run a test.")
    assert "Nothing" not in f["next"]
    assert doc["top"]["in_progress"]["waits_on_you"] == 1
    assert doc["top"]["in_progress"]["running"] == 0


def test_the_top_part_names_at_most_five_of_a_kind(ws):
    for i in range(7):
        ws.item("traffic-stop", key=["stop", i])
    doc = guide.build_map(ws.root)
    assert len(doc["top"]["questions"]) == 7
    line = next(l for l in guide.top_lines(doc) if "questions wait" in l)
    assert line.count("say which router a pool uses") == guide.TOP_LIST == 5
    assert line.endswith("; and 2 more, below.")


def test_run_done_after_launches(ws):
    ws.case("oak-1", stage="draft-answer", plan=gf.plan(2, approved=gf.approval("plan")),
            rung=2, launches=[gf.launch("completed", seconds=5400)])
    r = step(find(guide.build_map(ws.root), "oak-1"), "run")
    assert r["state"] == "done" and r["text"] == "1 run: completed, took 1.5 h"


def test_rung3_waiting_on_the_go(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3",
            rung3={"item_id": "x", "approved": None, "results_item": None,
                   "imported": None, "ended": None, "cost_text": "8 GPU-hours"})
    iid = ws.go_item("rung3-approval", case_id="oak-1")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    r = step(f, "run")
    assert r["state"] == "now" and [w["item_id"] for w in r["waits"]] == [iid]
    assert f["state"] == "waits-go" and f["group"] == "go"
    assert "hand a test to your test cluster" in text(doc)
    assert step(f, "plan")["text"].startswith("sim2real on your test cluster")


def test_rung3_waiting_on_the_test_cluster(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3",
            approvals=[gf.approval("plan"), gf.approval("rung3", source="chat")],
            rung3={"item_id": "x", "approved": gf.approval("rung3"), "results_item": None,
                   "imported": None, "ended": None})
    iid = ws.item("rung3-results", case_id="oak-1")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "test-cluster"
    assert f["state_text"] == ("YOUR INPUT: tell us when results are ready, or that none "
                               "will come.")
    r = step(f, "run")
    assert r["state"] == "now" and [w["item_id"] for w in r["waits"]] == [iid]
    assert r["by"] == "by Robin, in chat"
    assert f["group"] == "input"
    assert f["next"] == "You answer what waits under its step."


def rung3_on_the_test_cluster(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3",
            approvals=[gf.approval("plan"), gf.approval("rung3", source="chat")],
            rung3={"item_id": "x", "approved": gf.approval("rung3"), "results_item": None,
                   "imported": None, "ended": None})


def test_rung3_results_answered_no_longer_ask_you(ws):
    """Your answer about the results is in: the map does not ask again, and
    agrees with itself (step 1 review)."""
    rung3_on_the_test_cluster(ws)
    iid = ws.item("rung3-results", case_id="oak-1")
    ws.answer(iid, "ready")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "test-cluster" and f["group"] == "rest"
    assert f["state_text"] == ("On your test cluster: your answer about its results is in; "
                               "Ascender acts on it on the next run.")
    assert f["next"] == "Ascender acts on your answer on the next run."
    t = text(doc)
    assert "YOUR INPUT" not in t
    assert f"Item {iid} (tell us when results are ready): your answer is in" in t


def test_rung3_on_the_test_cluster_with_no_item_still_waits_on_you(ws):
    rung3_on_the_test_cluster(ws)
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "test-cluster" and f["group"] == "input"
    assert f["state_text"] == ("YOUR INPUT: tell us when results are ready, or that none "
                               "will come (in chat: no item asks it).")
    assert "in chat" in f["next"]
    assert doc["top"]["in_progress"]["waits_on_you"] == 1
    assert doc["top"]["in_progress"]["moving_on"] == 0


def test_paused_by_a_change(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()], waiting="paused-stale",
            stale={"days": ["2026-11-24"], "item_id": None, "stage": "plan"})
    iid = ws.item("staleness", case_id="oak-1")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "paused"
    # Your choice moves it on. Since 2026-11-30 (owner: "dig first, then
    # recommend") the scheduled run looks at the change first and records a
    # recommendation (the move-on list's `stale` step); the map says so.
    assert f["state_text"] == ("Paused by a change on 2026-11-24: it waits for your choice: "
                               "close it as resolved, start again from the newest data, or go "
                               "on as it was. Ascender looks at the change on its next run, "
                               "and then recommends one.")
    assert "re-checks" not in f["state_text"] + f["next"]
    assert [w["item_id"] for w in step(f, "plan")["waits"]] == [iid]
    assert f["group"] == "input"
    assert f["next"] == "You answer what waits under its step."


def test_paused_with_your_choice_in(ws):
    ws.case("oak-1", stage="plan", waiting="paused-stale", stale={"days": ["2026-11-24"]})
    iid = ws.item("staleness", case_id="oak-1")
    ws.answer(iid, "keep-going")
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["state"] == "paused" and f["group"] == "rest"
    assert f["state_text"] == ("Paused by a change on 2026-11-24: your choice is in; "
                               "Ascender acts on it on the next run.")
    assert f["next"] == "Ascender acts on your answer on the next run."


def test_paused_with_no_item_still_waits_on_you(ws):
    """Nothing moves a paused finding on by itself today: it is not counted
    as "moving on by itself" (step 1 review)."""
    ws.case("oak-1", stage="plan", waiting="paused-stale", stale={"days": ["2026-11-24"]})
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert f["state"] == "paused" and f["group"] == "input"
    assert f["state_text"].startswith("Paused by a change on 2026-11-24: it waits for your "
                                      "choice (in chat: no item asks it): ")
    assert f["next"].startswith("You choose in chat: ")
    assert doc["top"]["in_progress"]["moving_on"] == 0
    assert "moving on by itself" not in "\n".join(guide.top_lines(doc))


def test_maybe_steps_before_the_plan(ws):
    ws.case("oak-1", stage="open")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert step(f, "run")["state"] == "maybe"
    assert step(f, "work-item")["state"] == "maybe"
    assert step(f, "work-item")["text"] == "a hand-off, an issue, or nothing to do"
    assert step(f, "verdict")["text"] == "where the fix belongs"
    t = text(doc)
    assert "a test run, if the plan needs a simulator or your test cluster (maybe)" in t
    assert "a hand-off, an issue, or nothing to do (maybe)" in t


def test_maybe_work_item_before_the_verdict(ws):
    ws.case("oak-1", stage="verdict", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer())
    f = find(guide.build_map(ws.root), "oak-1")
    assert step(f, "verdict")["state"] == "now"
    assert step(f, "work-item")["state"] == "maybe"


def test_draft_go_at_answer(ws):
    ws.case("oak-1", stage="draft-answer", plan=gf.plan(1, approved=gf.approval("plan")),
            rung=1, draft={"item_id": "x"})
    iid = ws.go_item("draft-approval", case_id="oak-1")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    a = step(f, "answer")
    assert a["state"] == "now" and [w["item_id"] for w in a["waits"]] == [iid]
    assert "approve an answer" in text(doc)


def test_answer_done_by_its_approval(ws):
    rule = gf.approval("draft", who="ascender", source="standing-rule")
    ws.case("oak-1", stage="verdict", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), approvals=[gf.approval("plan"), rule])
    a = step(find(guide.build_map(ws.root), "oak-1"), "answer")
    assert a["state"] == "done" and a["under_standing_rule"] is True


def test_verdict_done_with_its_level(ws):
    ws.case("oak-1", stage="verdict", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("deployment-config"))
    f = find(guide.build_map(ws.root), "oak-1")
    v = step(f, "verdict")
    assert v["state"] == "done"
    assert v["text"] == "deployment-config: goes to operators" and v["by"] == "by Ascender"
    w = step(f, "work-item")
    assert w["state"] == "now" and w["text"] == "Ascender drafts a hand-off for operators"


def test_work_item_ready_as_a_handoff(ws):
    ws.case("oak-1", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    iid = ws.item("handoff", case_id="oak-1")
    doc = guide.build_map(ws.root)
    assert not doc["findings"]
    f = find(doc, "oak-1")
    assert f["group"] == "done" and f["state"] == "done"
    assert step(f, "work-item")["state"] == "done"
    assert step(f, "work-item")["text"] == "a hand-off for operators"
    assert [w["item_id"] for w in step(f, "work-item")["waits"]] == [iid]
    assert f["ended"]["text"] == "work item ready: a hand-off for operators"
    assert f["ended"]["left_for_you"] == ("hand it to the operators, then tell Ascender "
                                          "when it shipped")
    t = text(doc)
    assert ("Left for you: hand it to the operators, then tell Ascender when it "
            "shipped.") in t
    assert doc["top"]["answered"]["work_items"] == 1


def test_issue_with_its_go_says_file_it(ws):
    ws.case("oak-1", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"), action=gf.action("issue"))
    iid = ws.go_item("issue-approval", case_id="oak-1")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    w = step(f, "work-item")
    assert w["state"] == "done" and w["text"].startswith("an issue for llm-d; file it?")
    assert [x["item_id"] for x in w["waits"]] == [iid]
    assert f["ended"]["left_for_you"] == "file the issue (your go)"
    assert doc["top"]["decisions"][0]["what"] == "file an issue on GitHub"
    assert f"YOUR GO: file it? Item {iid}" in text(doc)


def test_follow_up_is_done(ws):
    ws.case("oak-1", stage="follow-up", verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff", shipped={"day": "2026-11-20"}))
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["ended"]["text"] == ("shipped on 2026-11-20; Ascender checks it about a week "
                                  "later")
    assert f["ended"]["left_for_you"] is None


def test_nothing_to_do_skips_the_work_item(ws):
    ws.case("oak-1", stage="closed", status="closed", verdict=gf.verdict("nothing-to-do"),
            closed=gf.closed("nothing-to-do", "2026-11-24T08:00:00Z"))
    f = find(guide.build_map(ws.root), "oak-1")
    assert step(f, "work-item")["state"] == "skipped"
    assert step(f, "work-item")["text"] == "nothing to do"
    assert f["ended"]["text"] == "nothing to do"


def test_closed_findings_newest_first(ws):
    ws.case("oak-a", stage="closed", status="closed",
            closed=gf.closed("nothing-to-do", "2026-11-20T08:00:00Z"))
    ws.case("oak-b", stage="closed", status="closed",
            closed=gf.closed("denied", "2026-11-23T08:00:00Z", who="Robin", source="chat"))
    ws.case("oak-c", stage="closed", status="closed",
            closed=gf.closed("merged", "2026-11-23T08:00:00Z"),
            links={"merged_into": "oak-b", "merged_from": [], "split_from": None,
                   "split_into": [], "related": []})
    ws.case("oak-d", stage="action", action=gf.action("handoff", at="2026-11-25T08:00:00Z"),
            verdict=gf.verdict("deployment-config"))
    doc = guide.build_map(ws.root)
    assert [f["case_id"] for f in doc["done"]] == ["oak-d", "oak-b", "oak-c", "oak-a"]
    b = find(doc, "oak-b")
    assert b["ended"]["text"] == "plan denied"
    assert step(b, "plan")["state"] == "skipped" and step(b, "plan")["by"] == \
        "by Robin, in chat"
    assert find(doc, "oak-c")["ended"]["text"] == "merged into oak-b"
    t = text(doc)
    # The short ID goes first, then the long one (issue #148).
    assert f"(finding {find(doc, 'oak-a')['short_id']}, oak-a): nothing to do, 2026-11-20." in t
    for s in find(doc, "oak-a")["steps"]:
        assert s["state"] in ("done", "skipped")
    assert doc["top"]["answered"] == {"total": 4, "work_items": 1,
                                      "work_items_finished": 0, "nothing_to_do": 1,
                                      "other": 2}


def test_filed_or_shipped_work_items_are_not_called_ready(ws):
    """Nothing is left for you on a filed issue or a shipped hand-off: the
    top part does not say "ready" for them (step 1 review)."""
    ws.case("oak-f", stage="closed", status="closed", verdict=gf.verdict("project-bug"),
            action=gf.action("issue", filed={"url": "https://example.invalid/1"}),
            closed=gf.closed("filed", "2026-11-24T08:00:00Z"))
    ws.case("oak-s", stage="follow-up", verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff", shipped={"day": "2026-11-20"}))
    ws.case("oak-a", stage="action", verdict=gf.verdict("project-bug"),
            action=gf.action("issue", filed={"url": "https://example.invalid/2"}))
    ws.case("oak-r", stage="action", verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    doc = guide.build_map(ws.root)
    assert doc["top"]["answered"] == {"total": 4, "work_items": 1, "work_items_finished": 3,
                                      "nothing_to_do": 0, "other": 0}
    assert find(doc, "oak-a")["ended"]["text"] == "work item filed: an issue for llm-d"
    assert find(doc, "oak-a")["ended"]["left_for_you"] is None
    line = next(l for l in guide.top_lines(doc) if "have an answer" in l)
    assert line == "  4 findings have an answer: 1 work item ready, 3 work items filed or shipped."


# --------------------------------------------------------------------------- #
# What was found, worth, notes
# --------------------------------------------------------------------------- #


def test_found_shows_the_goal_against_its_target(ws):
    ws.goals("2026-11-25", "oak", [{"id": "errors", "what": "few errors", "target": "< 0.2 %",
                                    "priority": 1, "result": "missed",
                                    "value_text": "0.9 %"}])
    ws.case("oak-1", days=["2026-11-25"], goal="errors")
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["goal"]["goal_id"] == "errors" and f["goal"]["priority"] == 1
    assert f["found"]["text"].startswith(
        "0.9 % against a target of < 0.2 %: your goal (errors, priority 1), missed on "
        "2026-11-25.")


def test_found_reads_the_newest_day_with_a_goal_check(ws):
    ws.goals("2026-11-23", "oak", [{"id": "errors", "target": "< 0.2 %", "priority": 1,
                                    "result": "met", "value_text": "0.1 %"}])
    ws.goals("2026-11-25", "oak", [{"id": "errors", "target": "< 0.2 %", "priority": 1,
                                    "result": "missed", "value_text": "0.9 %"}])
    ws.case("oak-1", days=["2026-11-23", "2026-11-24", "2026-11-25"], goal="errors")
    f = find(guide.build_map(ws.root), "oak-1")
    assert (f["goal"]["day"], f["goal"]["result"]) == ("2026-11-25", "missed")
    assert "missed on 2026-11-25" in f["found"]["text"]


def test_goal_priority_from_objective_then_the_finding_then_the_check(ws):
    row = {"target": "< 1", "priority": 7, "result": "missed", "value_text": "2"}
    ws.goals("2026-11-25", "oak", [dict(row, id="errors"), dict(row, id="custom"),
                                   dict(row, id="other")])
    # objective.yaml says errors is priority 1, whatever the others say.
    ws.case("oak-1", goal="errors")
    ws.update("oak-1", goal={"goal_id": "errors", "priority": 5, "why": None})
    # Not in objective.yaml: the finding's own priority, then the check's.
    ws.case("oak-2", goal="custom")
    ws.update("oak-2", goal={"goal_id": "custom", "priority": 5, "why": None})
    ws.case("oak-3", goal="other")
    doc = guide.build_map(ws.root)
    assert [find(doc, c)["goal"]["priority"] for c in ("oak-1", "oak-2", "oak-3")] == [1, 5, 7]


def test_found_goal_not_known_gives_why(ws):
    ws.tick("2026-11-26")
    ws.goals("2026-11-26", "oak", [{"id": "ttft-p95", "target": "< 5 s", "priority": 2,
                                    "result": "not known", "why": "no data that day"}])
    ws.case("oak-1", days=["2026-11-25"], goal="ttft-p95")
    f = find(guide.build_map(ws.root), "oak-1")
    assert "Your goal (ttft-p95, priority 2) is not known on 2026-11-26: no data that day." \
        in f["found"]["text"]


def test_worth_from_the_plan_then_headroom(ws):
    ws.case("oak-1", plan=gf.plan(2, gain="10% fewer slow replies"))
    case = ws.case("oak-2")
    hs = gf.sig("hr-1", "2026-11-25", source="headroom")
    from ascender.cases import store
    store.add_signal(case, hs)
    ws.save(case)
    ws.day_signals("2026-11-25", [dict(hs, value={"unit": "effective_pods", "value": 2.5,
                                                  "tier": "modeled"})])
    ws.case("oak-3")
    doc = guide.build_map(ws.root)
    assert find(doc, "oak-1")["worth"] == "10% fewer slow replies"
    assert find(doc, "oak-2")["worth"] == ("up to 2.5 effective_pods (headroom estimate, "
                                           "2026-11-25)")
    assert find(doc, "oak-3")["worth"] is None
    assert "Worth: not known yet" in text(doc)


def test_notes_are_shown_and_dated(ws):
    ws.case("oak-1")
    p = ws.notes("oak-1", "It costs about one GPU a day.\nHow sure: fairly.\n")
    os.utime(p, (1764000000, 1764000000))     # 2025-11-24 UTC
    doc = guide.build_map(ws.root)
    n = find(doc, "oak-1")["notes"]
    assert n["date"] == "2025-11-24" and n["cut"] is False
    assert n["file"] == "cases/oak-1/guide-notes.md"
    t = text(doc)
    assert "What it means (notes by Ascender, 2025-11-24):" in t
    assert "    It costs about one GPU a day." in t


def test_no_notes_says_so(ws):
    ws.case("oak-1")
    t = text(guide.build_map(ws.root))
    assert "What it means: not written yet (Ascender writes it in its scheduled run)" in t


def test_notes_never_hold_a_state(ws):
    ws.case("oak-1", stage="plan-review", plan=gf.plan(2), rung=2)
    ws.go_item("plan-approval", case_id="oak-1")
    before = find(guide.build_map(ws.root), "oak-1")
    ws.notes("oak-1", "state: done\ngroup: rest\nstage: closed\nwork-item: done\n")
    after = find(guide.build_map(ws.root), "oak-1")
    assert after["notes"] is not None
    before.pop("notes"), after.pop("notes")
    assert before == after


def test_cut_notes_say_so(ws):
    ws.case("oak-1")
    ws.notes("oak-1", "x" * (guide.MAX_NOTES_BYTES + 10))
    n = find(guide.build_map(ws.root), "oak-1")["notes"]
    assert n["cut"] is True and len(n["text"]) == guide.MAX_NOTES_BYTES


def test_a_symlinked_notes_file_is_not_read(ws, tmp_path):
    ws.case("oak-1")
    secret = tmp_path / "elsewhere.md"
    secret.write_text("not for the map", encoding="utf-8")
    os.symlink(secret, ws.root / "cases" / "oak-1" / "guide-notes.md")
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["notes"] is None
    assert "not for the map" not in text(guide.build_map(ws.root))
    assert guide.read_notes(ws.root, "oak-1") is None
    assert guide.read_notes(ws.root, "../oak-1") is None


def test_a_notes_folder_is_not_read(ws):
    ws.case("oak-1")
    (ws.root / "cases" / "oak-1" / "guide-notes.md").mkdir()
    assert guide.read_notes(ws.root, "oak-1") is None


# --------------------------------------------------------------------------- #
# Order, other things, answered items
# --------------------------------------------------------------------------- #


def test_order_go_then_input_then_rest_and_by_goal_then_oldest(ws):
    """The IDs sort the other way from the ranking, so the test fails if
    the map ever sorts by ID instead of `ascender cases`' order (step 1
    review)."""
    # rest: by goal priority (errors 1, tpot-p50 3), then oldest, then no goal
    ws.case("oak-a", goal=None, opened_at="2026-11-01T00:00:00Z")
    ws.case("oak-b", goal="tpot-p50", opened_at="2026-11-02T00:00:00Z")
    ws.case("oak-c", goal="errors", opened_at="2026-11-10T00:00:00Z")
    ws.case("oak-d", goal="errors", opened_at="2026-11-09T00:00:00Z")
    # input: two, by priority
    ws.case("oak-in-a", goal="tpot-p50", opened_at="2026-11-03T00:00:00Z")
    ws.item("due", case_id="oak-in-a")
    ws.case("oak-in-b", goal="errors", opened_at="2026-11-04T00:00:00Z")
    ws.item("due", case_id="oak-in-b")
    # go: two, by priority
    ws.case("oak-go-a", goal="tpot-p50", stage="plan-review", plan=gf.plan(2),
            opened_at="2026-11-01T00:00:00Z")
    ws.go_item("plan-approval", case_id="oak-go-a")
    ws.case("oak-go-b", goal="errors", stage="plan-review", plan=gf.plan(2),
            opened_at="2026-11-05T00:00:00Z")
    ws.go_item("plan-approval", case_id="oak-go-b")
    doc = guide.build_map(ws.root)
    assert [f["case_id"] for f in doc["findings"]] == [
        "oak-go-b", "oak-go-a", "oak-in-b", "oak-in-a", "oak-d", "oak-c", "oak-b", "oak-a"]
    assert [f["group"] for f in doc["findings"]] == ["go", "go", "input", "input", "rest",
                                                     "rest", "rest", "rest"]


def test_other_things_waiting_on_you(ws):
    ws.case("oak-1")
    stop = ws.item("traffic-stop", case_id=None, key=["oak"])
    lost = ws.item("due", case_id="oak-gone", key=["gone"])
    doc = guide.build_map(ws.root)
    other = {w["item_id"]: w for w in doc["other"]}
    assert set(other) == {stop, lost}
    assert other[stop]["affects"] == ("Ascender stopped checking the pool's router, so it may "
                                      "miss problems there")
    assert other[lost]["affects"] == "something planned that is due now"
    t = text(doc)
    assert "Other things waiting on you:" in t
    assert f"Item {stop}" in t and "It affects: Ascender stopped checking the pool's router" in t


def test_an_answered_item_does_not_wait_on_you(ws):
    ws.case("oak-1", stage="plan-review", plan=gf.plan(2))
    iid = ws.go_item("plan-approval", case_id="oak-1")
    ws.answer(iid, "go")
    stop = ws.item("traffic-stop", key=["oak"])
    ws.answer(stop, "wait")
    doc = guide.build_map(ws.root)
    f = find(doc, "oak-1")
    assert guide.placed_items(doc) == []
    assert [w["item_id"] for w in f["answered"]] == [iid]
    assert [w["item_id"] for w in doc["other_answered"]] == [stop]
    assert f["group"] == "rest" and doc["top"]["decisions"] == []
    t = text(doc)
    assert "your answer is in; Ascender acts on it on the next run" in t
    assert "YOUR GO" not in t


def test_handled_items_are_not_shown(ws):
    ws.case("oak-1")
    iid = ws.item("due", case_id="oak-1")
    ws.answer(iid)
    ws.handle(iid)
    doc = guide.build_map(ws.root)
    assert guide.placed_items(doc) == [] and find(doc, "oak-1")["answered"] == []
    assert iid not in text(doc)


# --------------------------------------------------------------------------- #
# The top part
# --------------------------------------------------------------------------- #


def test_the_top_part(ws):
    ws.tick("2026-11-24", signals=9, attached=4)
    ws.tick("2026-11-25", signals=7, repeats=5, watch_only=2)
    ws.pending(3)
    ws.case("oak-go", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            title="Slow first replies")
    ws.go_item("launch-approval", case_id="oak-go")
    ws.case("oak-run", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    ws.case("oak-m1")
    ws.case("oak-m2")
    ws.case("oak-in")
    ws.item("due", case_id="oak-in")
    ws.case("oak-w", stage="action", action=gf.action("handoff"),
            verdict=gf.verdict("deployment-config"))
    ws.case("oak-n", stage="closed", status="closed",
            closed=gf.closed("nothing-to-do", "2026-11-24T00:00:00Z"))
    doc = guide.build_map(ws.root)
    top = doc["top"]
    assert doc["latest_data"] == "2026-11-25"
    assert top["in_progress"] == {"total": 5, "waits_on_you": 2, "running": 1,
                                  "running_since": ["10:02"], "needs_session": 0,
                                  "parked": 0, "stuck": 0, "stuck_why": [],
                                  "waiting_data": 0, "waiting_until": [], "moving_on": 2}
    assert top["answered"] == {"total": 2, "work_items": 1, "work_items_finished": 0,
                               "nothing_to_do": 1, "other": 0}
    fl = top["latest_flags"]
    assert fl["snapshot_id"] == "2026-11-25" and fl["repeats"] == 5 and fl["pending_now"] == 3
    lines = guide.top_lines(doc)
    assert lines == [
        "Now (latest data: 2026-11-25):",
        '  1 decision waits on you: run a test for "Slow first replies".',
        "  1 question waits on you: act on something that is due for \"Made-up finding oak-in\".",
        "  5 findings in progress: 2 wait on you, 1 running a test (since 10:02), "
        "2 moving on by themselves.",
        "  2 findings have an answer: 1 work item ready, 1 nothing to do.",
        "  Latest flags: 5 were repeats of findings already done, 2 only for watching. "
        "Nothing new there. 3 flags wait to be grouped into findings.",
    ]
    for line in lines:
        for iid in guide.placed_items(doc):
            assert iid not in line


def test_the_top_part_with_new_flags_and_no_tick(ws):
    doc = guide.build_map(ws.root)
    assert guide.top_lines(doc)[0] == "Now (latest data: no tick yet):"
    assert guide.top_lines(doc)[-1] == "  Latest flags: no tick yet."
    ws.tick("2026-11-25", signals=3, waiting=2, opened=1)
    t = guide.top_lines(guide.build_map(ws.root))
    assert t[-1] == "  Latest flags: 2 new, waiting to be grouped, 1 new finding opened."


def test_the_top_part_names_a_pool_a_tool_asked_nothing_for_on_the_latest_day(ws):
    """Issue #415: not a quiet day for that tool, and the reason is given."""
    from ascender.recorder import lists
    ws.tick("2026-11-25", signals=0)
    snap = ws.root / "snapshots" / "2026-11-25"
    snap.mkdir(parents=True)
    lists._set_asked_nothing(snap, {"oak": {"rule_pack": "every rule is off for this pool"}})
    doc = guide.build_map(ws.root)
    assert doc["top"]["asked_nothing"] == {"oak": {"rule_pack": "every rule is off for this pool"}}
    assert ("  Pool oak: rule_pack asked nothing on 2026-11-25 (every rule is off for this "
            "pool), so that day is not a quiet one for it.") in guide.top_lines(doc)


def test_a_broken_asked_nothing_file_is_a_map_problem_not_a_quiet_day(ws):
    ws.tick("2026-11-25", signals=0)
    snap = ws.root / "snapshots" / "2026-11-25"
    snap.mkdir(parents=True)
    (snap / "asked_nothing.json").write_text("[]")
    doc = guide.build_map(ws.root)
    assert doc["top"]["asked_nothing"] == {}
    assert any("which tool asked nothing" in p for p in doc["problems"])


# --------------------------------------------------------------------------- #
# Every item waiting on you, exactly once
# --------------------------------------------------------------------------- #


def rich(ws):
    """Many kinds, open, answered and handled items, in progress, done and
    no finding."""
    ws.tick("2026-11-25", signals=4, attached=1, repeats=1)
    ws.pending(1)
    ws.goals("2026-11-25", "oak", [{"id": "errors", "target": "< 0.2 %", "priority": 1,
                                    "result": "missed", "value_text": "0.9 %"}])
    ws.case("oak-plan", stage="plan-review", plan=gf.plan(2), rung=2,
            checkouts=[gf.checkout()])
    ws.go_item("plan-approval", case_id="oak-plan", code="P1")
    ws.item("grouping-unsure", case_id="oak-plan")
    ws.item("merge-offer", case_id="oak-plan")
    ws.case("oak-open", stage="open", waiting="blind-spot")
    b = ws.item("blind-spot", case_id="oak-open", key=["commit"])
    ws.update("oak-open", blind_spots=[{"key": "commit:router", "item_id": b,
                                        "answered": None}])
    ws.item("blind-spot", case_id="oak-open", key=["other"])
    ws.item("due", case_id="oak-open")
    ws.case("oak-run", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("running")])
    ws.go_item("launch-approval", case_id="oak-run", key=["second"])
    ws.case("oak-r3", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3", rung3={"approved": gf.approval("rung3")})
    ws.item("rung3-results", case_id="oak-r3")
    ws.case("elm-stale", pool="elm", stage="plan", waiting="paused-stale",
            stale={"days": ["2026-11-24"]})
    ws.item("staleness", case_id="elm-stale")
    ws.item("change-recheck", case_id="elm-stale")
    ws.case("oak-draft", stage="draft-answer", plan=gf.plan(1, approved=gf.approval("plan")),
            rung=1)
    ws.go_item("draft-approval", case_id="oak-draft")
    ws.item("hand-score", case_id="oak-draft")
    ws.case("oak-hand", stage="action", action=gf.action("handoff"),
            verdict=gf.verdict("deployment-config"))
    ws.item("handoff", case_id="oak-hand")
    ws.case("oak-issue", stage="action", action=gf.action("issue"),
            verdict=gf.verdict("project-bug"))
    ws.go_item("issue-approval", case_id="oak-issue")
    ws.item("fact-approval", case_id="oak-issue")
    ws.case("oak-shut", stage="closed", status="closed",
            closed=gf.closed("cant-tell", "2026-11-22T00:00:00Z"))
    ws.item("follow-up", case_id="oak-shut")
    # answered and handled
    a1 = ws.item("which-case", case_id="oak-plan")
    ws.answer(a1)
    a2 = ws.go_item("rung3-approval", case_id="oak-r3")
    ws.answer(a2, "go")
    h1 = ws.item("due", case_id="oak-run")
    ws.answer(h1)
    ws.handle(h1)
    h2 = ws.item("rule-approval", key=["rule"])
    ws.handle(h2)
    # no finding
    for kind in ("traffic-stop", "goal-not-known", "objective-change", "rule-promotion",
                 "code-review", "epp-rollout", "pool-change", "metric-change"):
        ws.item(kind, key=[kind, "nobody"])
    ws.item("due", case_id="gone-case", key=["gone"])
    ws.notes("oak-plan", "Worth a look.")
    return ws


def test_every_open_item_is_placed_exactly_once(ws):
    rich(ws)
    from ascender import inbox
    rows = inbox.walk(ws.root)
    open_ids = {it["item_id"] for it in rows if it["state"] == "open"}
    answered = {it["item_id"] for it in rows if it["state"] == "answered"}
    handled = {it["item_id"] for it in rows if it["state"] == "handled"}
    assert len(open_ids) > 20 and answered and handled
    doc = guide.build_map(ws.root)
    placed = guide.placed_items(doc)
    assert len(placed) == len(set(placed))
    assert set(placed) == open_ids
    t = text(doc)
    for iid in open_ids:
        assert t.count(iid) == 1, iid
    for iid in handled:
        assert iid not in t
    top = "\n".join(guide.top_lines(doc))
    for iid in open_ids | answered:
        assert iid not in top
    gos = {w["item_id"] for w in doc["top"]["decisions"]}
    qs = {w["item_id"] for w in doc["top"]["questions"]}
    assert gos | qs == open_ids and not gos & qs
    # the steps the items went to
    plan_f = find(doc, "oak-plan")
    assert {w["kind"] for w in step(plan_f, "grouped")["waits"]} == {"grouping-unsure",
                                                                     "merge-offer"}
    open_f = find(doc, "oak-open")
    assert [w["kind"] for w in step(open_f, "checkout")["waits"]].count("blind-spot") == 2
    assert {w["kind"] for w in find(doc, "oak-draft")["steps"][5]["waits"]} == {
        "draft-approval", "hand-score"}
    assert [w["kind"] for w in step(find(doc, "oak-issue"), "verdict")["waits"]] == \
        ["fact-approval"]


def test_every_open_item_once_for_one_finding(ws):
    rich(ws)
    doc = guide.build_map(ws.root, case_id="oak-plan")
    assert [f["case_id"] for f in doc["findings"]] == ["oak-plan"] and not doc["done"]
    assert doc["other"] == []
    t = text(doc)
    for iid in guide.placed_items(doc):
        assert t.count(iid) == 1
    assert len(guide.placed_items(doc)) == 3


# --------------------------------------------------------------------------- #
# The map writes nothing
# --------------------------------------------------------------------------- #


def run_cli(argv, capsys):
    from ascender import cli
    rc = cli.main(argv)
    return rc, capsys.readouterr().out


@pytest.mark.parametrize("make", ["rich", "empty"])
def test_the_map_writes_nothing(tmp_path, capsys, make):
    w = gf.Workspace(tmp_path / "ws", objective=(make == "rich"))
    if make == "rich":
        rich(w)
    root = w.root
    before = gf.tree(root)
    doc = guide.build_map(root)
    guide.render(doc)
    guide.top_lines(doc)
    guide.placed_items(doc)
    for argv in (["map"], ["map", "--json"], ["map", "--costs"], ["map", "--costs", "--json"],
                 ["map", "--costs", "--limit-hours", "1", "--limit-dollars", "5"]):
        rc, _ = run_cli(argv + ["--workspace", str(root)], capsys)
        assert rc == 0, argv
    if make == "rich":
        rc, _ = run_cli(["map", "--workspace", str(root), "--case", "oak-plan"], capsys)
        assert rc == 0
        guide.build_map(root, case_id="oak-hand")
    rc, _ = run_cli(["map", "--workspace", str(root), "--case", "no-such"], capsys)
    assert rc == 1
    assert gf.tree(root) == before
    if make == "empty":
        for name in ("cases", "inbox", "signals", "guide"):
            assert not (root / name).exists()


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name, body", [
    ("signals/ticks.jsonl", "not json\n"),
    ("signals/ticks.jsonl", "[1]\n"),
    ("signals/pending.json", "not json"),
    ("signals/pending.json", '{"signals": [1]}'),
    ("snapshots/2026-11-25/verdict/goals.json", "not json"),
    ("snapshots/2026-11-25/verdict/goals.json", "[1]"),
    ("snapshots/2026-11-25/verdict/goals.json", '{"pools": [1]}'),
    ("snapshots/2026-11-25/verdict/goals.json", '{"pools": {"oak": {"goals": 3}}}'),
    ("inbox/handled.json", "not json"),
    ("inbox/handled.json", "5"),
])
def test_a_file_the_map_cannot_read_is_a_problem_not_a_crash(ws, capsys, name, body):
    """The map still shows the rest, and says what it could not read (step 1
    review)."""
    ws.case("oak-1", days=["2026-11-25"], goal="errors")
    ws.item("due", case_id="oak-1")
    p = ws.root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    doc = guide.build_map(ws.root)
    assert doc["problems"], name
    assert find(doc, "oak-1")["title"] == "Made-up finding oak-1"
    t = text(doc)
    assert "Problem: " in t
    rc, _ = run_cli(["map", "--workspace", str(ws.root)], capsys)
    assert rc == 0


def test_a_tick_line_with_a_number_for_its_day_does_not_crash_the_map(ws):
    ws.case("oak-1")
    p = ws.root / "signals" / "ticks.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"snapshot_id": "2026-11-25", "repeats": "x"}\n{"snapshot_id": 5}\n',
                 encoding="utf-8")
    doc = guide.build_map(ws.root)
    assert doc["latest_data"] == "2026-11-25"
    assert doc["top"]["latest_flags"]["repeats"] == 0
    assert doc["problems"] == ["signals/ticks.jsonl: a line with no day was left out"]
    guide.render(doc)


def test_cli_json_is_build_map(ws, capsys):
    rich(ws)
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--json"], capsys)
    assert rc == 0
    assert json.loads(out) == guide.build_map(ws.root)


def test_cli_text_is_render(ws, capsys):
    rich(ws)
    rc, out = run_cli(["map", "--workspace", str(ws.root)], capsys)
    assert rc == 0
    assert out.rstrip("\n").split("\n") == guide.render(guide.build_map(ws.root))
    # Text a person reads says "finding": only IDs and file names keep "case".
    words = re.sub(r"\S*(which-case|gone-case|cases/)\S*", "", out.lower())
    assert "case" not in words


def test_cli_one_finding(ws, capsys):
    rich(ws)
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--case", "oak-hand", "--json"],
                      capsys)
    doc = json.loads(out)
    assert rc == 0 and doc["case"] == "oak-hand"
    assert doc["findings"] == [] and [f["case_id"] for f in doc["done"]] == ["oak-hand"]
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--case", "oak-hand"], capsys)
    assert re.search(r"\(finding F-\d+, oak-hand\)", out) and "oak-plan)" not in out
    assert "Ended: work item ready: a hand-off for operators" in out


@pytest.mark.parametrize("bad", ["no-such", "../oak-plan", ".", "oak plan", ""])
def test_cli_unknown_finding(ws, capsys, bad):
    rich(ws)
    rc, out = run_cli(["map", "--workspace", str(ws.root), "--case", bad], capsys)
    assert rc == 1
    assert out.startswith(f"STOPPED: no finding {bad}")
    with pytest.raises(guide.GuideError):
        guide.build_map(ws.root, case_id=bad)


def test_a_finished_run_at_stage_run_shows_what_ran(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("failed", seconds=600)])
    r = step(find(guide.build_map(ws.root), "oak-1"), "run")
    assert r["state"] == "now" and r["text"] == "1 run: failed, took 10 min"


def test_a_question_waits_only_on_the_issue_or_question_left(ws):
    ws.case("oak-1", stage="action", verdict=gf.verdict("project-feature"),
            action=gf.action("question"))
    f = find(guide.build_map(ws.root), "oak-1")
    assert f["ended"]["left_for_you"] == "file the question (your go)"
    assert step(f, "work-item")["text"] == "a question for llm-d maintainers"
