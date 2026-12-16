"""The map's page parts: each finding's buttons, its open "Do this now"
requests, and the card of each go (findings guide design, owner
2026-11-25, build step 4: "A go (costly)", "One finding", "In the browser:
the page", "Recording costs").

The page (ascender/ui/) and the chat guide show these as the map gives
them and never work them out again, so they are held here. Small made-up
workspaces (tests/guide_fakes.py); requests, cost lines and the cost limit
are written only inside the test's own temp folder. No real names,
network, cluster or runtime.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import guide_fakes as gf
from ascender import guide, guide_requests

ROOT = Path(__file__).resolve().parents[1]

#: The GoCard keys (ascender/guide.py). plan_plain: the plan's "## In plain
#: words" lines, shown first on the card (c4da4fd, owner 2026-11-30).
CARD_KEYS = {"item_id", "kind", "ask", "label", "finding", "found", "worth", "plan",
             "plan_file", "plan_plain", "cost", "limit", "needs_you", "cost_history",
             "recommendation", "why_asks", "why_lines"}
BUTTON_KEYS = {"do", "label", "item_id", "kind", "step", "why", "command", "fact"}
ORDER = ("go", "answer", "reject-fact", "reject-work-item", "reopen-finding", "change-plan",
         "not-worth-it", "do-now")


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


def find(doc, cid):
    for f in list(doc["findings"]) + list(doc["done"]):
        if f["case_id"] == cid:
            return f
    raise AssertionError(f"{cid} is not on the map")


def one(ws, cid="oak-1"):
    return find(guide.build_map(ws.root), cid)


def dos(f):
    return [b["do"] for b in f["buttons"]]


def button(f, do):
    got = [b for b in f["buttons"] if b["do"] == do]
    assert len(got) == 1, (do, f["buttons"])
    return got[0]


def refs(f):
    return [w for s in f["steps"] for w in s["waits"]]


def card(f, kind):
    got = [w["card"] for w in refs(f) if w["kind"] == kind]
    assert len(got) == 1, kind
    return got[0]


def set_limit(ws, limit):
    """The owner's cost limit, written into the temp workspace's cluster.yaml
    only."""
    p = ws.root / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["guide"] = {"free_run_limit": dict(limit)}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


def cost_row(ws, cid, inv, *, minutes, estimate="about 1 h, ~$4", dollars=3):
    line = guide.run_cost_line(
        case_id=cid, kind="nous", inv_id=inv, state="completed", estimate_text=estimate,
        started_at="2026-11-20T10:00:00Z", ended_at=f"2026-11-20T{10 + minutes // 60:02d}:"
        f"{minutes % 60:02d}:00Z", dollars=dollars, recorded_by="a test",
        at="2026-11-20T12:00:00Z")
    assert guide.append_run_cost(ws.root, line)


def launch_go(ws, cid="oak-1", **fields):
    ws.case(cid, stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=gf.approval("plan"), gain="10% less wait"), rung=2,
            **fields)
    return ws.go_item("launch-approval", case_id=cid, key=["launch", cid])


# --------------------------------------------------------------------------- #
# Buttons, one test per case
# --------------------------------------------------------------------------- #


def test_a_launch_go_waiting(ws):
    iid = launch_go(ws)
    f = one(ws)
    assert dos(f) == ["go", "change-plan", "not-worth-it"]
    go = button(f, "go")
    assert (go["label"], go["item_id"], go["kind"], go["step"]) == \
        ("Run it", iid, "launch-approval", None)
    assert "No code to type" in go["why"] and "used once" in go["why"]
    # The plan is approved and no run was approved or started: it may still
    # change, and the change answers no item (the run's go is not the plan's).
    cp = button(f, "change-plan")
    assert cp["item_id"] is None and cp["kind"] is None and cp["label"] == "Change the plan"
    nw = button(f, "not-worth-it")
    assert nw["label"] == "Not worth it" and nw["item_id"] is None
    assert '"nothing to do"' in nw["why"]


def test_a_plan_go_at_plan_review(ws):
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    iid = ws.go_item("plan-approval", case_id="oak-1")
    f = one(ws)
    assert dos(f) == ["go", "change-plan", "not-worth-it"]
    assert button(f, "go")["label"] == "Approve the plan"
    assert button(f, "go")["item_id"] == iid
    # At the plan's go, "Change the plan" is that item's rework, with your note.
    cp = button(f, "change-plan")
    assert (cp["item_id"], cp["kind"]) == (iid, "plan-approval")


def test_plan_review_with_the_plan_go_answered_offers_no_change(ws):
    """Your answer to the plan's go is in: nothing is offered to change it
    the other way while it waits to be acted on."""
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    iid = ws.go_item("plan-approval", case_id="oak-1")
    ws.answer(iid, "approve")
    f = one(ws)
    assert "change-plan" not in dos(f) and "go" not in dos(f)


def test_a_draft_go(ws):
    ws.case("oak-1", stage="draft-answer", plan=gf.plan(1, approved=gf.approval("plan")),
            rung=1, draft={"item_id": "x"})
    iid = ws.go_item("draft-approval", case_id="oak-1")
    f = one(ws)
    assert dos(f) == ["go", "not-worth-it"]
    assert (button(f, "go")["label"], button(f, "go")["item_id"]) == \
        ("Approve the answer", iid)


def test_a_rung3_go(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3",
            rung3={"item_id": "x", "approved": None, "results_item": None,
                   "imported": None, "ended": None})
    iid = ws.go_item("rung3-approval", case_id="oak-1")
    f = one(ws)
    assert dos(f) == ["go", "change-plan", "not-worth-it"]
    assert (button(f, "go")["label"], button(f, "go")["item_id"]) == \
        ("Hand it to your test cluster", iid)
    assert button(f, "change-plan")["item_id"] is None


def test_an_issue_go_on_a_done_finding_is_only_file_it(ws):
    ws.case("oak-1", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"), action=gf.action("issue"))
    iid = ws.go_item("issue-approval", case_id="oak-1")
    f = one(ws)
    assert f["group"] == "done"
    # Filing is the go; rejecting the drafted work item is the undo
    # (design, "No longer needs you"), offered until it is filed.
    assert dos(f) == ["go", "reject-work-item"]
    assert (button(f, "go")["label"], button(f, "go")["item_id"]) == ("File it", iid)


def test_a_closed_finding_offers_only_reopen(ws):
    ws.case("oak-1", stage="closed", status="closed", verdict=gf.verdict("nothing-to-do"),
            closed=gf.closed("nothing-to-do", "2026-11-24T08:00:00Z"))
    assert dos(one(ws)) == ["reopen-finding"]


def test_an_input_item(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    iid = ws.item("blind-spot", case_id="oak-1", key=["value"])
    f = one(ws)
    assert f["state"] == "waits-input"
    assert dos(f) == ["answer", "not-worth-it"]
    a = button(f, "answer")
    assert a["item_id"] == iid and a["kind"] == "blind-spot"
    assert a["label"] == "Answer: " + guide.INPUT_WHAT["blind-spot"]
    assert "short form" in a["why"]


def test_a_running_finding_offers_only_its_waits(ws):
    ws.tick("2026-11-25")
    ws.case("oak-1", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    go = ws.go_item("launch-approval", case_id="oak-1", key=["second"])
    ask = ws.item("due", case_id="oak-1")
    f = one(ws)
    assert f["state"] == "running"
    assert dos(f) == ["go", "answer"]
    assert [b["item_id"] for b in f["buttons"]] == [go, ask]


def test_a_running_finding_with_nothing_waiting_has_no_buttons(ws):
    ws.tick("2026-11-25")
    ws.case("oak-1", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    assert one(ws)["buttons"] == []


@pytest.mark.parametrize("fields, step", [
    # No code checked out yet: Ascender checks it out next.
    ({"stage": "open"}, "checkout"),
    # Checked out: the plan is next.
    ({"stage": "open", "checkouts": [gf.checkout()]}, "plan"),
    # A plan that needs no simulator, approved: Ascender writes the answer.
    ({"stage": "run", "rung": 1, "checkouts": [gf.checkout()],
      "plan": gf.plan(1, estimate="none", approved=gf.approval("plan"))}, "answer"),
    ({"stage": "verdict", "rung": 1, "plan": gf.plan(1, approved=gf.approval("plan")),
      "answer": gf.answer()}, "verdict"),
])
def test_a_moving_on_finding_can_be_done_now(ws, fields, step):
    ws.case("oak-1", **fields)
    if step in ("answer", "verdict"):
        ws.rule_on()     # the scheduled run does these only under the rule
    f = one(ws)
    assert f["state"] == "moving-on"
    d = button(f, "do-now")
    assert d["step"] == step and d["item_id"] is None and d["label"] == "Do this now"
    assert step in guide_requests.REQUEST_STEPS
    assert guide.STEP_LABELS[step] in d["why"]
    assert dos(f)[-1] == "do-now"


def test_do_now_is_the_first_now_or_todo_step_it_may_ask_for(ws):
    ws.case("oak-1", stage="open", checkouts=[gf.checkout()])
    f = one(ws)
    want = next(s["step"] for s in f["steps"] if s["state"] in ("now", "todo")
                and s["step"] in guide_requests.REQUEST_STEPS)
    assert button(f, "do-now")["step"] == want


def test_do_now_is_not_offered_once_that_step_is_asked(ws):
    ws.case("oak-1", stage="open", checkouts=[gf.checkout()])
    guide_requests.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"}],
                                 at="2026-11-25T09:00:00Z")
    f = one(ws)
    assert "do-now" not in dos(f)
    assert [r["step"] for r in f["requested"]] == ["plan"]


def test_do_now_is_offered_when_another_step_was_asked(ws):
    ws.case("oak-1", stage="open", checkouts=[gf.checkout()])
    guide_requests.write_request(ws.root, [{"case_id": "oak-1", "step": "verdict"}],
                                 at="2026-11-25T09:00:00Z")
    assert button(one(ws), "do-now")["step"] == "plan"


def test_no_do_now_for_a_paused_finding(ws):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()], waiting="paused-stale",
            stale={"days": ["2026-11-24"]})
    f = one(ws)
    assert f["state"] == "paused"
    assert "do-now" not in dos(f)


def test_no_do_now_for_a_paused_finding_with_its_choice_in(ws):
    ws.case("oak-1", stage="plan", waiting="paused-stale", stale={"days": ["2026-11-24"]})
    iid = ws.item("staleness", case_id="oak-1")
    ws.answer(iid, "keep-going")
    f = one(ws)
    assert (f["state"], f["group"]) == ("paused", "rest")
    assert "do-now" not in dos(f)


def test_no_do_now_on_the_test_cluster(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3",
            approvals=[gf.approval("plan"), gf.approval("rung3")],
            rung3={"item_id": "x", "approved": gf.approval("rung3"), "results_item": None,
                   "imported": None, "ended": None})
    f = one(ws)
    assert f["state"] == "test-cluster"
    assert "do-now" not in dos(f)
    # A rung 3 go was given: the plan is no longer offered for change.
    assert "change-plan" not in dos(f)


def test_no_do_now_while_a_go_waits(ws):
    launch_go(ws)
    assert "do-now" not in dos(one(ws))


@pytest.mark.parametrize("extra", [
    {"launches": [gf.launch("completed", seconds=600)]},
    {"launches": [gf.launch("not_launched")]},
    {"approvals": [gf.approval("plan"), gf.approval("launch")]},
    {"approvals": [gf.approval("plan"), gf.approval("rung3")]},
    {"rung3": {"approved": gf.approval("rung3")}},
])
def test_change_plan_is_gone_once_a_run_was_approved_or_started(ws, extra):
    launch_go(ws, **extra)
    f = one(ws)
    assert "change-plan" not in dos(f)
    assert "go" in dos(f) and "not-worth-it" in dos(f)


def test_change_plan_is_gone_once_your_answer_to_the_run_go_is_in(ws):
    """Fixed in step 4: the run's go is answered (it waits for `ascender inbox
    apply`), so the run is as good as approved; the plan is not offered for
    change against it."""
    iid = launch_go(ws)
    ws.answer(iid, "yes")
    f = one(ws)
    assert "change-plan" not in dos(f)
    assert "go" not in dos(f)


def test_change_plan_needs_an_approved_plan_at_stage_run(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(2), rung=2)
    ws.go_item("launch-approval", case_id="oak-1")
    assert "change-plan" not in dos(one(ws))


def test_change_plan_is_not_offered_before_or_after_the_plan(ws):
    ws.case("oak-open", stage="open", checkouts=[gf.checkout()])
    ws.case("oak-draft", stage="draft-answer", plan=gf.plan(2, approved=gf.approval("plan")),
            rung=2, launches=[gf.launch("completed", seconds=60)])
    doc = guide.build_map(ws.root)
    for cid in ("oak-open", "oak-draft"):
        assert "change-plan" not in dos(find(doc, cid)), cid


def rich(ws):
    """Findings in every state, with gos, questions, an answer in, requests,
    a cost record and a limit."""
    ws.tick("2026-11-25")
    launch_go(ws, "oak-launch")
    ws.item("due", case_id="oak-launch")
    ws.case("oak-plan", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2),
            rung=2)
    ws.go_item("plan-approval", case_id="oak-plan")
    ws.item("grouping-unsure", case_id="oak-plan")
    ws.case("oak-draft", stage="draft-answer", plan=gf.plan(1, approved=gf.approval("plan")),
            rung=1)
    ws.go_item("draft-approval", case_id="oak-draft")
    ws.case("oak-r3", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3", rung3={"approved": None})
    ws.go_item("rung3-approval", case_id="oak-r3")
    ws.case("oak-run", stage="run", plan=gf.plan(2, approved=gf.approval("plan")), rung=2,
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    ws.go_item("launch-approval", case_id="oak-run", key=["second"])
    ws.case("oak-move", stage="open", checkouts=[gf.checkout()])
    ws.case("oak-move2", stage="open")
    ws.case("elm-stale", pool="elm", stage="plan", waiting="paused-stale",
            stale={"days": ["2026-11-24"]})
    ws.item("staleness", case_id="elm-stale")
    ws.case("oak-issue", stage="action", action=gf.action("issue"),
            verdict=gf.verdict("project-bug"))
    ws.go_item("issue-approval", case_id="oak-issue")
    ws.case("oak-hand", stage="action", action=gf.action("handoff"),
            verdict=gf.verdict("deployment-config"))
    ws.item("handoff", case_id="oak-hand")
    ws.item("traffic-stop", key=["stop"])
    a = ws.item("goal-not-known", key=["goal"])
    ws.answer(a, "yes")
    ws.notes("oak-launch", "Ascender recommends: run it, because the plan is cheap.\n")
    guide_requests.write_request(ws.root, [{"case_id": "oak-move2", "step": "checkout"}],
                                 at="2026-11-25T08:00:00Z")
    cost_row(ws, "oak-old", "inv-a", minutes=40)
    set_limit(ws, {"hours": 1, "dollars": 5})


def test_every_button_is_known_and_in_order(ws):
    rich(ws)
    ws.case("oak-closed", stage="closed", status="closed", verdict=gf.verdict("nothing-to-do"),
            closed=gf.closed("nothing-to-do", "2026-11-24T08:00:00Z"))
    doc = guide.build_map(ws.root)
    seen = set()
    for f in list(doc["findings"]) + list(doc["done"]):
        for b in f["buttons"]:
            assert set(b) == BUTTON_KEYS
            assert (b["command"] is not None) == (b["do"] in guide.UNDO)
            assert (b["fact"] is not None) == (b["do"] == "reject-fact")
            assert b["do"] in guide.BUTTONS
            seen.add(b["do"])
            if b["do"] in ("go", "answer"):
                assert b["item_id"] and b["kind"]
            if b["do"] == "do-now":
                assert b["step"] in guide_requests.REQUEST_STEPS
            else:
                assert b["step"] is None
        ranks = [ORDER.index(b["do"]) for b in f["buttons"]]
        assert ranks == sorted(ranks), (f["case_id"], dos(f))
        assert dos(f).count("not-worth-it") <= 1 and dos(f).count("change-plan") <= 1
        assert dos(f).count("do-now") <= 1
    # The undo of a decision fact needs a real fact the rule approved; it
    # has its own tests (tests/test_guide_undo.py).
    assert seen == set(guide.BUTTONS) - {"reject-fact"}


def test_each_open_item_on_a_finding_has_exactly_one_button(ws):
    rich(ws)
    doc = guide.build_map(ws.root)
    for f in list(doc["findings"]) + list(doc["done"]):
        ids = [b["item_id"] for b in f["buttons"] if b["do"] in ("go", "answer")]
        assert ids == [w["item_id"] for w in refs(f) if w["need"] == "go"] + \
            [w["item_id"] for w in refs(f) if w["need"] == "input"], f["case_id"]


# --------------------------------------------------------------------------- #
# Requested
# --------------------------------------------------------------------------- #


def test_open_requests_show_oldest_first(ws):
    ws.case("oak-1", stage="open", checkouts=[gf.checkout()])
    late = guide_requests.write_request(ws.root, [{"case_id": "oak-1", "step": "verdict"}],
                                        at="2026-11-25T11:00:00Z")
    early = guide_requests.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"},
                                                   {"case_id": "oak-2", "step": "run"}],
                                         at="2026-11-25T09:00:00Z")
    f = one(ws)
    assert f["requested"] == [
        {"request_id": early["request_id"], "step": "plan", "asked_at": "2026-11-25T09:00:00Z"},
        {"request_id": late["request_id"], "step": "verdict",
         "asked_at": "2026-11-25T11:00:00Z"}]


def test_a_finding_with_no_request_has_none(ws):
    ws.case("oak-1")
    assert one(ws)["requested"] == []


def test_a_closed_request_is_not_shown(ws):
    ws.case("oak-1", stage="open", checkouts=[gf.checkout()])
    r = guide_requests.write_request(ws.root, [{"case_id": "oak-1", "step": "plan"}],
                                     at="2026-11-25T09:00:00Z")
    assert [x["request_id"] for x in one(ws)["requested"]] == [r["request_id"]]
    out = guide_requests.close_requests(ws.root, by="a test",
                                        listed=[guide_requests.listed_form(r)],
                                        at="2026-11-25T12:00:00Z", environ={})
    assert [c["request_id"] for c in out["closed"]] == [r["request_id"]]
    f = one(ws)
    assert f["requested"] == []
    assert button(f, "do-now")["step"] == "plan"


def test_a_bad_request_file_is_never_shown_as_asked(ws):
    ws.case("oak-1", stage="open", checkouts=[gf.checkout()])
    d = guide_requests.requests_dir(ws.root)
    d.mkdir(parents=True)
    (d / "r-bad.json").write_text(json.dumps({
        "schema": guide_requests.REQUEST_SCHEMA, "asked_at": "2026-11-25T09:00:00Z",
        "steps": [{"case_id": "oak-1", "step": "plan", "go": "yes"}]}))
    f = one(ws)
    assert f["requested"] == []
    assert button(f, "do-now")["step"] == "plan"


# --------------------------------------------------------------------------- #
# The go card
# --------------------------------------------------------------------------- #


def every_go(ws):
    """One open go of each kind, each on its own finding."""
    ws.case("c-plan", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2)
    ws.go_item("plan-approval", case_id="c-plan")
    launch_go(ws, "c-launch")
    ws.case("c-r3", stage="run", plan=gf.plan(3, approved=gf.approval("plan")), rung=3,
            waiting="waiting-rung3", rung3={"approved": None})
    ws.go_item("rung3-approval", case_id="c-r3")
    ws.case("c-draft", stage="draft-answer", plan=gf.plan(1, approved=gf.approval("plan")),
            rung=1)
    ws.go_item("draft-approval", case_id="c-draft")
    ws.case("c-issue", stage="action", plan=gf.plan(1, approved=gf.approval("plan")), rung=1,
            answer=gf.answer(), verdict=gf.verdict("project-bug"), action=gf.action("issue"))
    ws.go_item("issue-approval", case_id="c-issue")
    return {"plan-approval": "c-plan", "launch-approval": "c-launch",
            "rung3-approval": "c-r3", "draft-approval": "c-draft",
            "issue-approval": "c-issue"}


def test_every_go_kind_has_a_whole_card(ws):
    where = every_go(ws)
    # A cluster.yaml change is a go that names no finding: it has no card on
    # a finding (tests/test_cluster_change.py shows where it waits).
    assert set(where) == set(guide.GO_KINDS) - {"cluster-change"}
    doc = guide.build_map(ws.root)
    for kind, cid in where.items():
        f = find(doc, cid)
        c = card(f, kind)
        assert set(c) == CARD_KEYS, kind
        # the fakes' plans have no "## In plain words" section
        assert c["plan_plain"] == [], kind
        w = next(w for w in refs(f) if w["kind"] == kind)
        assert c["item_id"] == w["item_id"] and c["kind"] == kind
        assert c["ask"] == guide.GO_ASK[kind] and c["label"] == guide.GO_LABEL[kind]
        assert c["finding"] == {"case_id": cid, "title": f["title"], "pool_id": "oak",
                                "short_id": f["short_id"], "measured": f["measured"]}
        assert c["found"] == f["found"]["text"]
        assert c["worth"] == (f["worth"] or "not known yet")
        assert c["needs_you"] == guide.NEEDS_YOU[kind]
        assert set(c["cost"]) == {"text", "estimate", "hours", "dollars"}
        assert set(c["recommendation"]) == {"text", "why", "date", "said"}
        # The go button and its card agree.
        assert button(f, "go")["label"] == c["label"]


@pytest.mark.parametrize("kind, cid", [("launch-approval", "c-launch"),
                                       ("plan-approval", "c-plan")])
def test_launch_and_plan_cards_carry_the_cost_and_no_limit(ws, kind, cid):
    every_go(ws)
    c = card(find(guide.build_map(ws.root), cid), kind)
    assert c["cost"] == {"text": "the plan's estimate: about 2 h, ~$6",
                         "estimate": "about 2 h, ~$6", "hours": 2.0, "dollars": 6.0}
    assert c["cost"]["hours"] == guide.parse_estimate("about 2 h, ~$6")["hours"]
    assert c["limit"] == "no cost limit set"
    assert c["cost_history"] == "no past simulator runs recorded yet"
    assert c["plan_file"] == "cases/x/studies/x/plan.md"


def test_the_card_shows_the_limit_and_past_runs(ws):
    every_go(ws)
    set_limit(ws, {"hours": 1, "dollars": 5})
    cost_row(ws, "c-old", "inv-1", minutes=40)
    cost_row(ws, "c-old", "inv-2", minutes=80)
    rows = guide.read_run_costs(ws.root)
    assert len(rows) == 2
    doc = guide.build_map(ws.root)
    for kind, cid in (("launch-approval", "c-launch"), ("plan-approval", "c-plan")):
        c = card(find(doc, cid), kind)
        assert c["limit"] == "1 h / $5"
        assert c["cost_history"] == guide.cost_history_line(rows)
        assert c["cost_history"].startswith("past 2 runs: typical ")
    # The other cards hold no limit and no past runs.
    for kind, cid in (("rung3-approval", "c-r3"), ("draft-approval", "c-draft"),
                      ("issue-approval", "c-issue")):
        c = card(find(doc, cid), kind)
        assert c["limit"] is None and c["cost_history"] is None


def test_a_limit_that_does_not_read_says_why(ws):
    launch_go(ws)
    set_limit(ws, {"hours": "lots"})
    c = card(one(ws), "launch-approval")
    assert c["limit"].startswith("no cost limit set (")


def test_a_plan_with_no_estimate_says_so(ws):
    ws.case("oak-1", stage="run", plan=gf.plan(2, estimate=None,
                                               approved=gf.approval("plan")), rung=2)
    ws.go_item("launch-approval", case_id="oak-1")
    c = card(one(ws), "launch-approval")
    assert c["cost"] == {"text": "the plan gives no cost estimate", "estimate": None,
                         "hours": guide.NOT_KNOWN, "dollars": guide.NOT_KNOWN}


@pytest.mark.parametrize("kind, cid", [("rung3-approval", "c-r3"),
                                       ("draft-approval", "c-draft"),
                                       ("issue-approval", "c-issue")])
def test_rung3_issue_and_draft_cards_say_their_own_cost(ws, kind, cid):
    every_go(ws)
    set_limit(ws, {"hours": 1, "dollars": 5})
    cost_row(ws, "c-old", "inv-1", minutes=40)
    c = card(find(guide.build_map(ws.root), cid), kind)
    assert c["cost"] == {"text": guide.COST_TEXT[kind], "estimate": None, "hours": None,
                         "dollars": None}
    assert c["limit"] is None and c["cost_history"] is None


def test_the_plan_in_a_few_short_lines(ws):
    long = "word " * 200
    plan = gf.plan(2, approved=gf.approval("plan"), gain=long)
    plan["fields"].update(rung_why=long, side_effects_to_watch=[long, "p95 wait"])
    ws.case("oak-1", stage="run", plan=plan, rung=2)
    ws.go_item("launch-approval", case_id="oak-1")
    lines = card(one(ws), "launch-approval")["plan"]
    assert 0 < len(lines) <= guide.PLAN_LINES
    assert all(len(l) <= guide.PLAN_LINE_CHARS for l in lines)
    assert lines[0] == "How: simulator."
    assert [l.split(":")[0] for l in lines] == ["How", "Why this way", "Expected gain",
                                                "Watch for"]
    assert all(l.endswith("...") for l in lines[1:])


def test_a_plan_with_side_effects_as_text(ws):
    plan = gf.plan(2, approved=gf.approval("plan"))
    plan["fields"]["side_effects_to_watch"] = "none: nothing changes"
    ws.case("oak-1", stage="run", plan=plan, rung=2)
    ws.go_item("launch-approval", case_id="oak-1")
    assert card(one(ws), "launch-approval")["plan"] == ["How: simulator.",
                                                        "Watch for: none: nothing changes"]


def test_a_finding_with_no_plan_has_plan_none(ws):
    ws.case("oak-1", stage="action", answer=gf.answer(), verdict=gf.verdict("project-bug"),
            action=gf.action("issue"))
    ws.go_item("issue-approval", case_id="oak-1")
    c = card(one(ws), "issue-approval")
    assert c["plan"] == [] and c["plan_file"] is None


def test_input_items_other_items_and_answers_have_no_card(ws):
    rich(ws)
    doc = guide.build_map(ws.root)
    for f in list(doc["findings"]) + list(doc["done"]):
        for w in refs(f):
            if w["need"] == "go":
                assert w["card"] is not None and w["card"]["item_id"] == w["item_id"]
            else:
                assert w["card"] is None, w["item_id"]
        assert all(w["card"] is None for w in f["answered"])
    assert doc["other"] and all(w["card"] is None for w in doc["other"])
    assert doc["other_answered"] and all(w["card"] is None for w in doc["other_answered"])


def test_a_go_on_no_finding_has_no_card(ws):
    ws.case("oak-1")
    gone = ws.go_item("launch-approval", case_id="oak-1")
    # The case file goes away: the go now names no finding, so it sits in
    # "other", with no card (nothing to build it from).
    import shutil
    from ascender.cases import store
    shutil.rmtree(store.case_dir(ws.root, "oak-1"))
    doc = guide.build_map(ws.root)
    assert [w["item_id"] for w in doc["other"]] == [gone]
    assert doc["other"][0]["card"] is None


def test_the_card_carries_ascenders_recommendation(ws):
    launch_go(ws)
    ws.notes("oak-1", "What it means: one GPU a day.\n"
                      "Ascender recommends: run it, because the plan is cheap.\n")
    f = one(ws)
    r = card(f, "launch-approval")["recommendation"]
    assert r["text"] == "run it" and r["why"] == "the plan is cheap"
    assert r["date"] == f["notes"]["date"]
    assert r["said"] == (f"Ascender recommends: run it, because the plan is cheap (from its "
                         f"notes, {f['notes']['date']}).")


def test_a_card_with_no_notes_makes_no_recommendation_up(ws):
    launch_go(ws)
    r = card(one(ws), "launch-approval")["recommendation"]
    assert r == {"text": None, "why": None, "date": None, "said": guide.NO_RECOMMENDATION}


# --------------------------------------------------------------------------- #
# The recommendation
# --------------------------------------------------------------------------- #


def notes(text, date="2026-11-25"):
    return {"text": text, "date": date, "file": "cases/x/guide-notes.md", "cut": False}


@pytest.mark.parametrize("line", [
    "Ascender recommends: run it, because the plan is cheap",
    "Ascender recommends: run it, because the plan is cheap.",
    "Ascender recommends: run it because the plan is cheap",
    "- **Ascender recommends:** run it, because the plan is cheap",
    "**Ascender recommends**: run it, because the plan is cheap",
    "* Ascender recommends: run it; because the plan is cheap",
    "ascender recommends: run it, because the plan is cheap",
    "  ASCENDER RECOMMENDS:   run it,   because   the plan is cheap  ",
])
def test_the_recommendation_line(line):
    r = guide.recommendation(notes("Some notes.\n" + line + "\nMore notes.\n"))
    assert (r["text"], r["why"], r["date"]) == ("run it", "the plan is cheap", "2026-11-25")
    assert r["said"] == ("Ascender recommends: run it, because the plan is cheap (from its "
                         "notes, 2026-11-25).")


def test_a_recommendation_with_no_why():
    r = guide.recommendation(notes("Ascender recommends: wait a week.\n"))
    assert (r["text"], r["why"]) == ("wait a week", None)
    assert r["said"] == "Ascender recommends: wait a week (from its notes, 2026-11-25)."


def test_the_first_recommendation_line_wins():
    r = guide.recommendation(notes("Ascender recommends: run it\nAscender recommends: no\n"))
    assert r["text"] == "run it"


@pytest.mark.parametrize("text", [
    None, "", "No recommendation here.\n", "Ascender suggests: run it\n",
    "I think Ascender recommends: run it\n",
    # A line that names nothing is not a recommendation (fixed in step 4).
    "Ascender recommends:\n", "Ascender recommends:   \n", "- **Ascender recommends:** **\n",
    "Ascender recommends: .\n",
])
def test_no_recommendation_is_made_up(text):
    r = guide.recommendation(None if text is None else notes(text))
    assert r == {"text": None, "why": None, "date": None, "said": guide.NO_RECOMMENDATION}


def test_an_empty_line_does_not_hide_a_later_recommendation():
    r = guide.recommendation(notes("Ascender recommends:\nAscender recommends: run it\n"))
    assert r["text"] == "run it"


def test_a_long_recommendation_is_cut():
    r = guide.recommendation(notes("Ascender recommends: " + "run " * 500 + "because "
                                   + "cheap " * 500))
    assert r["text"].endswith("...") and len(r["text"]) <= 400
    assert r["why"].endswith("...") and len(r["why"]) <= 600
    assert "\n" not in r["said"]


def test_notes_change_no_other_field_of_the_map(ws):
    """Notes never hold a state: a note saying "state: done" or "waits on
    you" changes only the notes and the recommendation."""
    launch_go(ws)
    before = one(ws)
    ws.notes("oak-1", "state: done\ngroup: rest\nwaits on you\nstage: closed\n"
                      "buttons: none\nAscender recommends: run it\n")
    after = one(ws)
    assert after["notes"] is not None
    assert card(after, "launch-approval")["recommendation"]["text"] == "run it"
    for f in (before, after):
        f.pop("notes")
        for w in refs(f):
            w["card"].pop("recommendation")
    assert before == after


# --------------------------------------------------------------------------- #
# The map still reads only, and places each item once
# --------------------------------------------------------------------------- #


def run_cli(argv, capsys):
    from ascender import cli
    rc = cli.main(argv)
    return rc, capsys.readouterr().out


def test_the_map_writes_nothing_with_requests_costs_and_a_limit(ws, capsys):
    rich(ws)
    before = gf.tree(ws.root)
    assert any(k.startswith("guide/requests/") for k in before)
    assert "guide/run-costs.jsonl" in before
    doc = guide.build_map(ws.root)
    guide.render(doc)
    guide.top_lines(doc)
    guide.build_map(ws.root, case_id="oak-launch")
    for argv in (["map"], ["map", "--json"], ["map", "--case", "oak-launch", "--json"]):
        rc, _ = run_cli(argv + ["--workspace", str(ws.root)], capsys)
        assert rc == 0, argv
    assert gf.tree(ws.root) == before
    assert doc["problems"] == []


def test_every_open_item_is_still_placed_once(ws):
    rich(ws)
    doc = guide.build_map(ws.root)
    from ascender import inbox
    open_ids = sorted(it["item_id"] for it in inbox.walk(ws.root) if it["state"] == "open")
    placed = guide.placed_items(doc)
    assert sorted(placed) == open_ids
    assert len(placed) == len(set(placed))


def test_map_json_holds_the_buttons_and_cards(ws, capsys):
    rich(ws)
    rc, out = run_cli(["map", "--json", "--workspace", str(ws.root)], capsys)
    assert rc == 0
    doc = json.loads(out)
    assert doc == json.loads(json.dumps(guide.build_map(ws.root)))
    f = find(doc, "oak-launch")
    assert dos(f) == ["go", "answer", "change-plan", "not-worth-it"]
    c = card(f, "launch-approval")
    assert c["limit"] == "1 h / $5" and c["cost_history"].startswith("past 1 run: ")
    assert c["recommendation"]["text"] == "run it"
    assert [r["step"] for r in find(doc, "oak-move2")["requested"]] == ["checkout"]
    assert "do-now" not in dos(find(doc, "oak-move2"))
    assert button(find(doc, "oak-move"), "do-now")["step"] == "plan"


def test_one_finding_keeps_its_buttons_and_cards(ws):
    rich(ws)
    whole = find(guide.build_map(ws.root), "oak-launch")
    alone = guide.build_map(ws.root, case_id="oak-launch")
    assert alone["findings"] == [whole]


def test_the_map_still_loads_no_investigation_code(ws):
    """_page_parts imports guide_requests and standing_rule: building the
    map in a fresh interpreter still loads no investigation module."""
    rich(ws)
    code = ("import sys; from ascender import guide; "
            f"d = guide.build_map({str(ws.root)!r}); guide.render(d); "
            "assert any(w['card'] for f in d['findings'] for s in f['steps'] "
            "for w in s['waits']); "
            "print([m for m in sys.modules if m.startswith('ascender.investigation')])")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"


# --------------------------------------------------------------------------- #
# Words: "finding", never "case"
# --------------------------------------------------------------------------- #


_CASE = re.compile(r"\bcases?\b", re.I)


def _texts(doc):
    for f in list(doc["findings"]) + list(doc["done"]):
        for b in f["buttons"]:
            yield f"{f['case_id']} button {b['do']}", b["label"]
            yield f"{f['case_id']} button {b['do']}", b["why"]
        for w in refs(f):
            c = w["card"]
            if not c:
                continue
            where = f"{f['case_id']} card {c['kind']}"
            for k in ("ask", "label", "found", "worth", "needs_you", "limit",
                      "cost_history"):
                if c[k] is not None:
                    yield where + " " + k, c[k]
            yield where + " cost", c["cost"]["text"]
            yield where + " cost estimate", c["cost"]["estimate"] or ""
            yield where + " plan", "\n".join(c["plan"])
            yield where + " recommendation", c["recommendation"]["said"]


def test_the_words_say_finding_not_case(ws):
    rich(ws)
    every_go(ws)
    doc = guide.build_map(ws.root)
    n = 0
    for where, t in _texts(doc):
        n += 1
        assert not _CASE.search(t), (where, t)
    assert n > 50
    for t in list(guide.GO_LABEL.values()) + list(guide.NEEDS_YOU.values()) + \
            list(guide.COST_TEXT.values()) + [guide.NO_RECOMMENDATION]:
        assert not _CASE.search(t), t
