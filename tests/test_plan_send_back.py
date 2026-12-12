"""Change the plan at the run's go (findings guide design, owner 2026-11-25:
"Change the plan takes a note; Ascender redrafts the plan on the next run";
owner question bc).

The owner may send an approved plan back while no run was approved or
started under it. The approval goes into the plan's history, the study goes
back to planning, the finding's open launch cards are superseded, and the
next run redrafts the plan from the owner's note (ascender.moving_on). The
same bytes are never approved under the standing rule again, and a run
prepared for the old plan never starts. Everything else is as before.

Each test uses the made-up workspace of tests/phase4_fakes.py: the
runtime's test engine, no simulator, nothing leaves the machine;
world.cleanup stops only the runs the test started.
"""
from __future__ import annotations

import json

import pytest

from ascender import guide, inbox, moving_on as M, report, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.seams import approvals as approvals_mod
from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase4_cases import _case, _events, _kinds, approved_plan, planned
from test_standing_rule_cases import _on, _plan as _ruled_plan

NOTE = "test both pools, and keep the run under 30 min"


def _launch_item(w):
    """A prepared launch and its card in the inbox (the rule is off)."""
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    assert w.item(item["item_id"])["kind"] == "launch-approval"
    assert inbox.status(w.ws, {"item_id": item["item_id"]}) == "open"
    return prep, item["item_id"], appr


def _send_back(w, source="chat", who="Avery", note=NOTE, **kw):
    return stages.review_plan(w.ws, w.case_id, "rework", source=source, who=who, note=note,
                              tools=w.tools(), **kw)


def _status(w):
    return json.loads((w.study() / "status.json").read_text())["state"]


def _approve_from_inbox(w, iid):
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [], out


# --------------------------------------------------------------------------- #
# Sent back at the run's go
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("source", ["chat", "ui"])
def test_the_owner_sends_an_approved_plan_back_at_the_runs_go(world, source):
    w = world
    first = approved_plan(w)
    old = _case(w)["plan"]
    assert _case(w)["stage"] == "run" and old["approved"]["who"] == "Avery"
    prep, launch_iid, appr = _launch_item(w)

    out = _send_back(w, source=source)
    assert out["state"] == "reworked" and out["after_approval"] is True
    c = _case(w)
    assert c["stage"] == "plan" and c["plan"]["approved"] is None
    last = c["plan"]["history"][-1]
    # The approval as it was, with its copy kept under a new name (never
    # written over by the next go; tests/test_plan_scope.py).
    kept = last["approved"]["copy"]
    assert kept.endswith("/plan.approved-sent-back-1.md")
    assert last["sha256"] == old["sha256"] and last["approved"] == dict(old["approved"],
                                                                        copy=kept)
    assert (last["sent_back_by"], last["note"]) == ("Avery", NOTE) and last["sent_back_at"]
    assert _status(w) == "planning"
    (ev,) = [e for e in _events(w) if e["kind"] == "plan-reworked"]
    assert ev["source"] == source and ev["who"] == "Avery"
    assert ev["detail"] == {"sha256": old["sha256"], "note": NOTE, "item_id": None,
                            "after_approval": True, "approved_copy": kept}
    # Its launch card was for the old plan: handled, superseded.
    row = inbox.handled(w.ws)[launch_iid]
    assert row["result"] == "superseded: Avery sent the plan back"
    # The report counts it as any rework.
    assert report.build(w.ws)["metrics"]["plans"]["counts"]["plan-reworked"] == 1

    # The redraft is recorded (nothing frozen) and asks for its go again.
    w.write_plan(extra="# second try: both pools")
    res = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "drafted" and res["item_id"] not in (None, first["item_id"])
    assert _case(w)["stage"] == "plan-review"
    _approve_from_inbox(w, res["item_id"])
    c = _case(w)
    assert c["stage"] == "run" and c["plan"]["approved"]["sha256"] != old["sha256"]
    assert _status(w) == "running"

    # The run prepared for the old plan never goes: not asked, approved or started.
    for call in (
            lambda: stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr),
            lambda: stages.approve_launch(
                w.ws, w.case_id, prep["prep_id"], source="chat", code=prep["short_code"],
                quote=f"go {prep['prep_id']} {prep['short_code']}", who="Avery", appr=appr),
            lambda: stages.launch(w.ws, w.case_id, prep["prep_id"], by="t", appr=appr)):
        with pytest.raises(stages.StageError, match="prepare the run again"):
            call()
    assert appr.launch_approvals(w.study()) == []
    # A run prepared for the new plan is asked for as before.
    _new, new_iid, _ = _launch_item(w)
    assert new_iid != launch_iid


def test_an_answered_launch_card_is_superseded_too_and_apply_leaves_it(world):
    """The send-back is the newer choice: a go answered and not acted on yet
    does not start a run for the old plan."""
    w = world
    approved_plan(w)
    prep, iid, appr = _launch_item(w)
    w.answer(iid, item=iid, choice="go", code=prep["short_code"], who="Avery")
    _send_back(w)
    assert inbox.handled(w.ws)[iid]["result"].startswith("superseded")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["done"] == [] and out["left"] == []
    assert appr.launch_approvals(w.study()) == [] and _case(w)["launches"] == []


def test_with_the_rule_on_the_same_bytes_ask_and_a_new_plan_is_approved_under_it(world):
    w = world
    _on(w)
    assert _ruled_plan(w)["state"] == "approved-under-rule"
    c = _case(w)
    assert c["stage"] == "run" and c["plan"]["approved"]["source"] == "standing-rule"
    _send_back(w, source="ui")
    assert _case(w)["stage"] == "plan"
    # The scheduled run records the very same bytes again: the owner sent
    # them back, so the rule does not approve them; it asks with a card.
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools(True))
    assert again["state"] == "drafted" and again["item_id"], again
    assert any("you sent this plan back" in x for x in again["why"])
    assert w.item(again["item_id"])["kind"] == "plan-approval"
    assert _case(w)["plan"]["approved"] is None
    # The redraft (new bytes) is the rule's to approve.
    p = w.study() / "plan.md"
    p.write_text(p.read_text() + "\nRedrafted from the owner's note: both pools.\n")
    done = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools(True))
    assert done["state"] == "approved-under-rule", done
    assert _case(w)["stage"] == "run"


def test_the_same_bytes_sent_back_in_chat_are_not_approved_under_the_rule(world):
    w = world
    approved_plan(w)                     # the owner's go; the rule turned on after
    _on(w)
    _send_back(w, source="chat")
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools(True))
    assert again["state"] == "drafted"
    assert any("you sent this plan back" in x for x in again["why"])


# --------------------------------------------------------------------------- #
# Refused, as the design says
# --------------------------------------------------------------------------- #


def test_refused_once_a_run_started_under_the_plan(world):
    w = world
    approved_plan(w)
    prep, iid, appr = _launch_item(w)
    _approve_from_inbox(w, iid)
    assert _case(w)["launches"]
    with pytest.raises(stages.StageError, match="can't change under it"):
        _send_back(w)
    assert _case(w)["stage"] == "run" and "plan-reworked" not in _kinds(w)


def test_refused_once_a_launch_go_is_recorded_before_it_starts(world):
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    stages.approve_launch(w.ws, w.case_id, prep["prep_id"], source="chat",
                          code=prep["short_code"],
                          quote=f"go {prep['prep_id']} {prep['short_code']}", who="Avery",
                          appr=appr)
    assert _case(w)["launches"] == []
    with pytest.raises(stages.StageError, match="can't change under it"):
        _send_back(w)
    assert _case(w)["plan"]["approved"] and _status(w) == "running"


def test_refused_with_a_launch_go_the_runtime_has_and_the_case_not_yet(world):
    """An approval not copied into case.json yet still counts."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    appr.approve_launch(w.study(), prep["prep_id"], source="chat", code=prep["short_code"],
                        quote=f"go {prep['prep_id']} {prep['short_code']}", who="Avery")
    assert not [a for a in _case(w)["approvals"] if a.get("kind") == "launch"]
    with pytest.raises(stages.StageError, match="runtime records a launch approval"):
        _send_back(w)
    assert _case(w)["stage"] == "run"


def test_refused_with_rung_3_approved(world):
    w = world
    approved_plan(w)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["rung3"] = {"approved": {"who": "Avery", "source": "chat"}}
    q.save(c)
    with pytest.raises(stages.StageError, match="can't change under it"):
        _send_back(w)


@pytest.mark.parametrize("waiting", ["paused", "rung3"])
def test_refused_while_paused_or_waiting_at_rung_3(world, waiting):
    w = world
    approved_plan(w)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["waiting"] = store.PAUSED_STALE if waiting == "paused" else store.WAITING[0]
    q.save(c)
    with pytest.raises(stages.StageError, match="paused" if waiting == "paused" else "rung 3"):
        _send_back(w)


def test_refused_unattended_for_a_non_person_and_not_from_an_inbox_item(world):
    w = world
    approved_plan(w)
    with pytest.raises(unattended.Refused):
        _send_back(w, environ=w.environ(True))
    for who in ("ascender", "agent", "tick", "<name>"):
        with pytest.raises(stages.StageError, match="person"):
            _send_back(w, who=who)
    with pytest.raises(stages.StageError, match="source must be"):
        _send_back(w, source="standing-rule")
    with pytest.raises(stages.StageError, match="not from an inbox item"):
        _send_back(w, source="inbox")
    with pytest.raises(stages.StageError, match="not from an inbox item"):
        _send_back(w, item="item-x")
    c = _case(w)
    assert c["stage"] == "run" and c["plan"]["approved"] and "plan-reworked" not in _kinds(w)


@pytest.mark.parametrize("decision", ["approve", "edit", "deny"])
def test_approve_edit_and_deny_still_need_plan_review(world, decision):
    w = world
    approved_plan(w)
    with pytest.raises(stages.StageError, match="not plan-review"):
        stages.review_plan(w.ws, w.case_id, decision, source="chat", who="Avery",
                           quote="go", note="x", tools=w.tools())
    assert _case(w)["stage"] == "run"


def test_rework_at_plan_review_is_as_before(world):
    w = world
    res = planned(w)
    before = _case(w)["plan"]
    out = _send_back(w)
    assert out == {"state": "reworked", "case": out["case"]}
    c = _case(w)
    assert c["stage"] == "plan" and c["plan"] == before
    (ev,) = [e for e in _events(w) if e["kind"] == "plan-reworked"]
    assert ev["detail"] == {"sha256": before["sha256"], "note": NOTE, "item_id": None}
    assert inbox.status(w.ws, {"item_id": res["item_id"]}) == "open"   # as before


# --------------------------------------------------------------------------- #
# The rule, held equal to the map's
# --------------------------------------------------------------------------- #

APPROVED = {"who": "Avery", "source": "chat", "sha256": "a" * 64}
CASES = [
    {"stage": "run", "plan": {"approved": APPROVED}},
    {"stage": "run", "plan": {"approved": APPROVED}, "approvals": [{"kind": "plan"}]},
    {"stage": "run", "plan": {"approved": None}},
    {"stage": "run", "plan": None},
    {"stage": "run"},
    {"stage": "plan-review", "plan": {"approved": APPROVED}},
    {"stage": "plan", "plan": {"approved": APPROVED}},
    {"stage": "draft-answer", "plan": {"approved": APPROVED}},
    {"stage": "run", "plan": {"approved": APPROVED}, "launches": [{"inv_id": "i"}]},
    {"stage": "run", "plan": {"approved": APPROVED}, "launches": []},
    {"stage": "run", "plan": {"approved": APPROVED}, "approvals": [{"kind": "launch"}]},
    {"stage": "run", "plan": {"approved": APPROVED}, "approvals": [{"kind": "rung3"}]},
    {"stage": "run", "plan": {"approved": APPROVED}, "approvals": ["launch"]},
    {"stage": "run", "plan": {"approved": APPROVED}, "rung3": {"approved": {"who": "K"}}},
    {"stage": "run", "plan": {"approved": APPROVED}, "rung3": {"item_id": "i"}},
    {"stage": "run", "plan": {"approved": APPROVED}, "rung3": None},
]


@pytest.mark.parametrize("case", CASES)
def test_the_stage_rule_and_the_maps_rule_agree(case):
    ok, why = stages.plan_changeable(case)
    assert ok is guide._plan_changeable(case)
    assert why.strip()


def test_the_table_has_both_answers():
    assert {stages.plan_changeable(c)[0] for c in CASES} == {True, False}


# --------------------------------------------------------------------------- #
# The next run redrafts from the owner's note (ascender.moving_on)
# --------------------------------------------------------------------------- #


def _entry(w):
    (e,) = M.next_steps(w.ws, case_id=w.case_id)["findings"]
    return e


@pytest.mark.parametrize("where", ["plan-review", "run"])
def test_the_next_run_redrafts_from_the_owners_note(world, where):
    w = world
    if where == "run":
        approved_plan(w)
        _send_back(w, source="ui")
    else:
        res = planned(w)
        iid = res["item_id"]
        w.answer(iid, item=iid, choice="rework", code=w.item(iid)["short_code"], who="Avery",
                 note=NOTE)
        assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    assert _case(w)["stage"] == "plan"
    e = _entry(w)
    assert e["step"] == "plan" and e["may_go_on"], e
    assert e["owner_note"] == NOTE
    assert e["agent_work"].startswith(f'The owner sent the plan back: "{NOTE}". Redraft plan.md')
    assert "## Case ledger" in e["agent_work"]
    assert NOTE not in e["command"] and e["command"] == M.COMMANDS["plan"].format(id=w.case_id)
    text = "\n".join(M.lines(M.next_steps(w.ws, case_id=w.case_id)))
    assert f'The owner\'s note on the plan: "{NOTE}"' in text
    # Once the plan is drafted again, the note is gone.
    w.write_plan(extra="# second try")
    stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    e = _entry(w)
    assert e["owner_note"] is None and NOTE not in (e["agent_work"] or "")


def test_a_send_back_with_no_note_still_asks_for_a_redraft(world):
    w = world
    approved_plan(w)
    _send_back(w, note=None)
    e = _entry(w)
    assert e["owner_note"] is None
    assert e["agent_work"].startswith("The owner sent the plan back (with no note). Redraft")


def test_a_plan_never_sent_back_keeps_todays_work(world):
    w = world
    stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert _entry(w)["step"] == "floor"             # the floor runs before the plan
    from ascender import survey
    survey.floor(w.ws, w.case_id, by="test agent")
    e = _entry(w)
    assert e["step"] == "plan" and e["owner_note"] is None
    assert e["agent_work"] == M.AGENT_WORK["plan"]
