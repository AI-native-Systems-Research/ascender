"""The case steps under the owner's standing rule (findings guide design,
owner 2026-10-25, "Where each check changes"): a plan, a draft answer and a
simulator run under the cost limit, approved by Ascender itself; and what
still asks.

- With the rule on, a plan and a draft are approved with no go and no inbox
  item, recorded with source standing-rule and the event that turned the
  rule on (the case record, its events, the runtime's row, `ascender
  approvals`), each used once (also across cases). Attended and unattended.
- With the rule off, the plan and the draft still need the owner's go,
  exactly as before (tests/test_phase4_cases.py holds the rest unchanged).
- A run under the limit starts with no go; over the limit, with no
  estimate, or with no limit set, it asks, and its card says what it costs.
  Turning the rule off before the launch refuses it; one simulator run at a
  time still holds. Each finished simulator run adds one cost line.
- Rung 3 and filing an issue still ask with the rule on, and stay refused
  unattended.

Temp workspaces only (tests/phase4_fakes.World: the no-cost fake engine,
registered as capability nous). No network, no GitHub, no simulator. The
only processes are the fake runtime's own, stopped by World.cleanup by the
identities the runtime recorded.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml

from ascender import cli, guide, inbox, ledger, standing_rule as SR, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.investigation.runtime import goes
from ascender.seams import approvals as approvals_mod
from phase4_fakes import PLAN, world  # noqa: F401  (fixture)

UNDER = "about 10 min, $1"


def _case(w, cid=None):
    return store.LocalWorkQueue(w.ws).get(cid or w.case_id)


def _events(w, cid=None):
    return store.LocalWorkQueue(w.ws).events(cid or w.case_id)


def _kinds(w, cid=None):
    return [e["kind"] for e in _events(w, cid)]


def _on(w, who="Robin Owner"):
    return SR.turn_on(w.ws, who=who, environ={})["event"]


def _off(w, who="Robin Owner"):
    return SR.turn_off(w.ws, who=who, environ={})["event"]


def _limit(w, limit):
    doc = yaml.safe_load((w.ws / "cluster.yaml").read_text())
    if limit is None:
        doc.pop("guide", None)
    else:
        doc["guide"] = {"free_run_limit": limit}
    (w.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


def _items(w, kind=None):
    return [it for it in inbox.walk(w.ws) if kind is None or it.get("kind") == kind]


def _open(w, cid=None, unattended_=False):
    res = stages.open_case(w.ws, cid or w.case_id, by="test agent",
                           tools=w.tools(unattended_))
    assert res["state"] == "opened", res


def _write_plan(w, cid=None, estimate=UNDER, rung=1, extra=""):
    p = w.study(cid) / "plan.md"
    text = PLAN.format(case=cid or w.case_id, rung=rung, extra=extra)
    text = text.replace('cost_estimate: "none at rung 1; a fake launch costs nothing"',
                        f"cost_estimate: {json.dumps(estimate)}" if estimate is not None
                        else 'cost_estimate: "none: not given"')
    p.write_text(text)
    return p


def _plan(w, cid=None, unattended_=False, **kw):
    _open(w, cid, unattended_)
    _write_plan(w, cid, **kw)
    return stages.record_plan(w.ws, cid or w.case_id, by="test agent",
                              tools=w.tools(unattended_))


def _draft(w, cid=None, unattended_=False):
    d = w.study(cid) / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps({
        "answer": "The picker spreads load as designed.", "deliverable": "reading",
        "repro": "read picker.go", "claims": [], "case": cid or w.case_id}, indent=1))
    return stages.draft_ready(w.ws, cid or w.case_id, by="t", tools=w.tools(unattended_))


def _approvals_cli(w, capsys, *more):
    rc = cli.main(["approvals", "--workspace", str(w.ws), *more])
    assert rc == 0
    return capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Plan and draft
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("unattended_", [False, True], ids=["attended", "unattended"])
def test_with_the_rule_on_a_plan_is_approved_with_no_go_and_no_item(world, unattended_,
                                                                    capsys):
    w = world
    on = _on(w)
    res = _plan(w, unattended_=unattended_)
    assert res["state"] == "approved-under-rule", res
    c = res["case"]
    assert c["stage"] == "run"
    assert _items(w, "plan-approval") == []
    rec = c["plan"]["approved"]
    assert (rec["source"], rec["who"], rec["rule_event"]) == ("standing-rule", "ascender",
                                                               on["event_id"])
    assert rec["rule_by"] == "Robin Owner" and rec["rule_on_at"] == on["at"]
    assert c["plan"]["item_id"] is None and c["plan"]["short_code"] is None
    (a,) = [x for x in c["approvals"] if x["kind"] == "plan"]
    assert a["source"] == "standing-rule" and a["rule_event"] == on["event_id"]
    evs = {e["kind"]: e for e in _events(w)}
    ev = evs["plan-approved"]
    assert (ev["source"], ev["who"]) == ("standing-rule", "ascender")
    assert ev["detail"]["rule_event"] == on["event_id"]
    used = evs["go-used"]
    assert used["source"] == "standing-rule" and used["detail"]["rule_event"] == on["event_id"]
    # The runtime's row, used once.
    (row,) = goes.list_used(w.study())
    assert (row["source"], row["who"], row["kind"]) == ("standing-rule", "ascender", "plan")
    assert row["rule_event"] == on["event_id"] and row["go_id"] == a["go_id"]
    assert row["short_code"] is None and row["item_id"] is None
    # `ascender approvals` lists it, naming the event.
    text = _approvals_cli(w, capsys)
    assert f"under the standing rule turned on by Robin Owner on {on['at'][:10]} " \
           f"(event {on['event_id']})" in text
    assert "code None" not in text
    doc = json.loads(_approvals_cli(w, capsys, "--json"))
    (r,) = doc["approvals"]
    assert (r["source"], r["rule_event"], r["what"]) == ("standing-rule", on["event_id"],
                                                          "plan")
    # The map shows it as Ascender's, under the rule.
    m = guide.build_map(w.ws, case_id=w.case_id)
    (f,) = m["findings"]
    p = next(s for s in f["steps"] if s["step"] == "plan")
    assert p["state"] == "done" and p["under_standing_rule"]


def test_with_the_rule_off_the_plan_and_the_draft_still_need_the_owners_go(world):
    w = world
    res = _plan(w)
    assert res["state"] == "drafted" and res["case"]["stage"] == "plan-review"
    assert w.item(res["item_id"])["kind"] == "plan-approval"
    assert "plan-approved" not in _kinds(w)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    assert _case(w)["plan"]["approved"]["source"] == "inbox"
    res = _draft(w)
    assert res["state"] == "drafted" and _case(w)["stage"] == "draft-answer"
    assert w.item(res["item_id"])["kind"] == "draft-approval"
    assert _case(w).get("answer") is None
    assert all(r["source"] != "standing-rule" for r in goes.list_used(w.study()))


def test_a_plan_carded_before_the_rule_was_on_is_approved_once_it_is(world):
    w = world
    res = _plan(w)
    iid = res["item_id"]
    assert inbox.status(w.ws, {"item_id": iid}) == "open"
    on = _on(w)
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert again["state"] == "approved-under-rule"
    assert again["case"]["plan"]["approved"]["rule_event"] == on["event_id"]
    assert inbox.handled(w.ws)[iid]["result"] == stages.RULE_SUPERSEDED
    # The owner's old item can't approve it a second time: it is handled.
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None) == \
        {"done": [], "left": []}


def test_an_approval_under_the_rule_is_used_once_also_for_another_case(world):
    w = world
    _on(w)
    assert _plan(w)["state"] == "approved-under-rule"
    appr = approvals_mod.local(w.ws, w.tools())
    case, plan_md = _case(w), w.study() / "plan.md"
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.use_rule_go(case, w.study(), "plan", plan_md, for_what="again")
    # Another case, with the very same plan bytes: refused too.
    other = w.add_case("p1-20261021-y")
    _open(w, other)
    (w.study(other) / "plan.md").write_bytes(plan_md.read_bytes())
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.use_rule_go(_case(w, other), w.study(other), "plan", w.study(other) / "plan.md",
                         for_what="another case")
    assert goes.list_used(w.study(other)) == []
    # An issue or a rung 3 hand-off is never approved under the rule.
    for kind in ("issue", "rung3"):
        with pytest.raises(approvals_mod.ApprovalError, match="only a plan or a draft"):
            appr.use_rule_go(case, w.study(), kind, plan_md, for_what="x")


def test_a_plan_the_rule_refused_before_asks_the_owner_as_before(world):
    """The rule on, but this file was approved under it already (here, for
    another case): it asks the owner with an item, as with the rule off."""
    w = world
    _on(w)
    _plan(w)
    other = w.add_case("p1-20261021-y")
    _open(w, other)
    (w.study(other) / "plan.md").write_text(
        (w.study() / "plan.md").read_text() + f"\nAlso for {other}.\n")
    appr = approvals_mod.local(w.ws, w.tools())
    appr.use_rule_go(_case(w, other), w.study(other), "plan", w.study(other) / "plan.md",
                     for_what="used by hand first")
    res = stages.record_plan(w.ws, other, by="test agent", tools=w.tools())
    assert res["state"] == "drafted" and res["item_id"]
    assert any("already used" in x for x in res["why"])
    assert w.item(res["item_id"])["kind"] == "plan-approval"


@pytest.mark.parametrize("unattended_", [False, True], ids=["attended", "unattended"])
def test_with_the_rule_on_a_draft_becomes_final_with_no_go(world, unattended_, capsys):
    w = world
    on = _on(w)
    _plan(w, unattended_=unattended_)
    res = _draft(w, unattended_=unattended_)
    assert res["state"] == "approved-under-rule", res
    c = _case(w)
    assert c["stage"] == "verdict"
    assert _items(w, "draft-approval") == []
    final = w.ws / c["answer"]["file"]
    assert final.read_bytes() == (w.study() / "draft" / "answer.json").read_bytes()
    assert c["answer"]["review"]["source"] == "standing-rule"
    assert c["answer"]["review"]["rule_event"] == on["event_id"]
    (d,) = [a for a in c["approvals"] if a["kind"] == "draft"]
    assert (d["source"], d["who"], d["rule_event"]) == ("standing-rule", "ascender",
                                                         on["event_id"])
    ev = next(e for e in _events(w) if e["kind"] == "draft-approved")
    assert ev["source"] == "standing-rule" and ev["detail"]["rule_event"] == on["event_id"]
    st = json.loads((w.study() / "status.json").read_text())
    assert st["state"] == "answered"
    last = st["history"][-1]
    assert last["source"] == "standing-rule" and last["rule_event"] == on["event_id"]
    kinds = sorted(r["kind"] for r in goes.list_used(w.study()))
    assert kinds == ["draft", "plan"]
    text = _approvals_cli(w, capsys)
    assert text.count(f"(event {on['event_id']})") == 2
    # Used once: the same draft is not approved under the rule again.
    appr = approvals_mod.local(w.ws, w.tools())
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.use_rule_go(c, w.study(), "draft", w.study() / "draft" / "answer.json",
                         for_what="again")


def test_the_owners_review_and_finalize_still_refuse_a_non_human_source(world):
    w = world
    _on(w)
    res = _plan(w)
    assert res["state"] == "approved-under-rule"
    with pytest.raises(stages.StageError, match="chat, inbox or ui"):
        stages.review_plan(w.ws, w.case_id, "approve", source="standing-rule", who="ascender")
    with pytest.raises(stages.StageError, match="chat, inbox or ui"):
        stages.finalize(w.ws, w.case_id, source="standing-rule", who="ascender")


# --------------------------------------------------------------------------- #
# Launch under the cost limit
# --------------------------------------------------------------------------- #


def _ruled_run(w, *, estimate=UNDER, limit=None):
    """The rule on, the limit set, and the case's plan approved under it."""
    on = _on(w)
    if limit is not None:
        _limit(w, limit)
    assert _plan(w, estimate=estimate)["state"] == "approved-under-rule"
    return on


def _release(launched: dict, timeout: float = 30) -> None:
    """Let a sleep_until_signalled run finish: once its engine has started,
    put a `go` file in its work dir (the runs dir holds .runtime/logs)."""
    runs = Path(launched["logs"]["engine"]).parents[2]
    log = runs / "starts.log"
    end = time.monotonic() + timeout
    while not (log.exists() and log.read_text().split()):
        assert time.monotonic() < end, f"the engine never started: {log}"
        time.sleep(0.1)
    (runs / log.read_text().split()[0] / "go").write_text("")


@pytest.mark.parametrize("unattended_", [False, True], ids=["attended", "unattended"])
def test_a_run_under_the_limit_starts_with_no_go_and_adds_one_cost_line(world, unattended_):
    w = world
    on = _ruled_run(w, limit={"hours": 1, "dollars": 5})
    # Held until released: a run that ends inside ask_launch's own sync gets
    # its cost line there, recorded by ask-launch, not by the sync below.
    prep = w.prepared(experiment="sleep_until_signalled")
    appr = approvals_mod.local(w.ws, w.tools(unattended_))
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    assert res["state"] == "approved-under-rule", res
    assert res["launched"] and res["launched"].get("inv_id"), res
    assert _items(w, "launch-approval") == []
    (a,) = appr.launch_approvals(w.study())
    assert (a["source"], a["who"], a["rule_event"]) == ("standing-rule", "ascender",
                                                         on["event_id"])
    assert "under the cost limit" in a["rule_why"]
    if unattended_:
        assert a["launched_unattended"]
    inv = res["launched"]["inv_id"]
    assert guide.read_run_costs(w.ws) == []
    _release(res["launched"])
    assert w.wait_done(w.study(), inv)["terminal"]
    c = stages.sync(w.ws, w.case_id, appr=appr, by="test sync")
    (launch,) = c["launches"]
    assert launch["state"] == "completed" and launch["approval_source"] == "standing-rule"
    (rec,) = [x for x in c["approvals"] if x["kind"] == "launch"]
    assert rec["source"] == "standing-rule" and rec["rule_event"] == on["event_id"]
    ev = next(e for e in _events(w) if e["kind"] == "launch-approved")
    assert ev["source"] == "standing-rule" and ev["detail"]["rule_event"] == on["event_id"]
    (line,) = guide.read_run_costs(w.ws)
    assert (line["case_id"], line["inv_id"], line["kind"], line["state"]) == \
        (w.case_id, inv, "nous", "completed")
    assert line["estimate"]["text"] == UNDER and line["recorded_by"] == "test sync"
    took = line["took"]
    assert took["started_at"] == launch["started_at"] and took["ended_at"] == \
        launch["ended_at"] and took["started_at"] and took["ended_at"]
    assert isinstance(took["hours"], float) and 0 <= took["hours"] < 1, took
    assert took["dollars"] == guide.NOT_KNOWN            # the fake run reports none
    stages.sync(w.ws, w.case_id, appr=appr)              # safe to run twice
    assert len(guide.read_run_costs(w.ws)) == 1
    # The map reads it as a run under the rule and the limit. (The fake
    # engine runs at rung 1, where the map skips the run step; the map reads
    # a simulator run at rung 2, so the case says rung 2 here.)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    c["rung"] = 2
    q.save(c)
    f = guide.build_map(w.ws, case_id=w.case_id)
    run = next(s for s in f["findings"][0]["steps"] if s["step"] == "run")
    assert run["under_standing_rule"]
    assert "by Ascender, under the standing rule, under the cost limit" in \
        "\n".join(guide.render(f))


@pytest.mark.parametrize("estimate,limit,word", [
    ("about 3 h, $1", {"hours": 1, "dollars": 5}, "over the cost limit"),
    ("about 10 min, $50", {"hours": 1, "dollars": 5}, "over the cost limit"),
    (None, {"hours": 1, "dollars": 5}, "gives no figure"),
    (UNDER, None, "no cost limit set"),
], ids=["over-hours", "over-dollars", "no-estimate", "no-limit"])
def test_a_run_that_does_not_qualify_asks_and_its_card_says_the_cost(world, estimate, limit,
                                                                    word):
    w = world
    _ruled_run(w, estimate=estimate, limit=limit)
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    assert "state" not in res and res["item_id"], res
    it = w.item(res["item_id"])
    assert it["kind"] == "launch-approval"
    body = Path(it["path"]).read_text()
    assert "### What this run costs" in body and word in body
    assert "no past simulator runs recorded yet" in body
    # Why this asks you (issue #36): the step, every check, the failed one.
    assert "**Why this asks you.** Your standing rule lets Ascender start a simulator run " \
           "under the cost limit by itself (step `launch`" in body
    kept = _case(w)["why_asks"][res["item_id"]]
    assert [c["label"] for c in kept["checks"]] == list(SR.LAUNCH_CONDITIONS)
    assert [c["result"] for c in kept["checks"]].count("yes") >= 2
    assert "Why this asks you." in "\n".join(guide.render(guide.build_map(
        w.ws, case_id=w.case_id)))
    assert appr.launch_approvals(w.study()) == []
    assert _case(w)["launches"] == []
    # The owner's go still works, as before, on the item as written.
    w.answer(res["item_id"], item=res["item_id"], choice="go", code=prep["short_code"],
             who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and "launched" in out["done"][0], out
    (a,) = appr.launch_approvals(w.study())
    assert a["source"] == "inbox" and a["rule_event"] is None


def _store_spend(w, inv, usd):
    """Stand in for the investigation's `collect` of a run: the spend it
    reported, as the runtime records it (test only)."""
    from ascender.investigation.runtime.store import open_store
    st = open_store(goes.db_path(w.study()), create=False)
    try:
        st.invocation_event(inv, "collect:result", {"collection": {"spend": {
            "reported_usd": usd, "completeness": "partial", "source": "test"}}})
    finally:
        st.close()


def test_in_the_skills_flow_the_finished_run_gets_its_cost_line_at_the_draft(world):
    """The skill launches, syncs while the run runs, collects with the
    investigation skill, then drafts. The draft step syncs first, so the
    finished run gets its one cost line, with the dollars its collect
    reported (step 2 review: before, nothing synced after the run ended)."""
    w = world
    _ruled_run(w, limit={"hours": 1, "dollars": 5})
    prep = w.prepared(experiment="sleep_until_signalled")
    appr = approvals_mod.local(w.ws, w.tools())
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"], appr=appr)
    inv = res["launched"]["inv_id"]
    stages.sync(w.ws, w.case_id, appr=appr)          # the skill's sync: still running
    assert guide.read_run_costs(w.ws) == []
    w.rt(w.study(), "cancel", inv, "--reason", "test over")
    assert w.wait_done(w.study(), inv)["terminal"]
    _store_spend(w, inv, 0.42)
    assert _draft(w)["state"] == "approved-under-rule"
    (line,) = guide.read_run_costs(w.ws)
    assert (line["inv_id"], line["state"], line["recorded_by"]) == \
        (inv, "cancelled", "ascender case draft (t)")
    assert line["took"]["dollars"] == 0.42 and isinstance(line["took"]["hours"], float)
    (launch,) = _case(w)["launches"]
    assert launch["reported_dollars"] == 0.42 and launch["state"] == "cancelled"
    stages.sync(w.ws, w.case_id, appr=appr)
    assert len(guide.read_run_costs(w.ws)) == 1


def test_a_second_run_for_the_same_finding_asks_the_owner(world):
    """The limit is checked against the plan's estimate, which is for one
    run: a second simulator run for the same finding asks, with its card
    (step 2 review: else one plan could start runs with no bound)."""
    w = world
    _ruled_run(w, limit={"hours": 1, "dollars": 5})
    appr = approvals_mod.local(w.ws, w.tools())
    first, second = w.prepared(), w.prepared()       # say, a retry or a second arm
    res = stages.ask_launch(w.ws, w.case_id, first["prep_id"], appr=appr)
    assert res["state"] == "approved-under-rule" and res["launched"], res
    w.wait_done(w.study(), res["launched"]["inv_id"])
    again = stages.ask_launch(w.ws, w.case_id, second["prep_id"], appr=appr)
    assert "state" not in again and again["item_id"], again
    body = Path(w.item(again["item_id"])["path"]).read_text()
    assert "already approved 1 simulator run" in body
    assert [a["prep_id"] for a in appr.launch_approvals(w.study())] == [first["prep_id"]]
    # Approved under the rule by hand, it still does not start under it.
    with pytest.raises(approvals_mod.ApprovalError, match="already approved 1"):
        appr.approve_launch_under_rule(w.study(), second["prep_id"], estimate_text=UNDER)


def test_the_go_card_shows_the_past_runs_cost_history(world):
    """With runs recorded, the card's cost section has the one-line history
    of those runs, not the empty-history text."""
    w = world
    for n in (1, 2):
        guide.append_run_cost(w.ws, guide.run_cost_line(
            case_id=f"p1-old-{n}", kind="nous", inv_id=f"inv-old-{n}", state="completed",
            estimate_text="about 1 h", started_at="2026-10-20T10:00:00Z",
            ended_at=f"2026-10-20T1{n}:30:00Z", recorded_by="test"))
    rows = guide.read_run_costs(w.ws)
    want = guide.cost_history_line(rows)
    assert "no past simulator runs" not in want and "2" in want
    _ruled_run(w, estimate="about 3 h, $1", limit={"hours": 1, "dollars": 5})
    res = stages.ask_launch(w.ws, w.case_id, w.prepared()["prep_id"],
                            appr=approvals_mod.local(w.ws, w.tools()))
    body = Path(w.item(res["item_id"])["path"]).read_text()
    assert f"- {want}" in body and "no past simulator runs recorded yet" not in body


def test_a_long_estimate_never_stops_the_card(world):
    """The runtime refuses a card note over 2000 bytes; the cost section is
    cut to fit, with the rule off and on, so the owner is still asked."""
    w = world
    long = "about 3 h, $1; " + "é and more words on the estimate " * 120
    _limit(w, {"hours": 1, "dollars": 5})
    _plan(w, estimate=long)
    pid = _case(w)["plan"]["item_id"]
    w.answer(pid, item=pid, choice="go", code=_case(w)["plan"]["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    appr = approvals_mod.local(w.ws, w.tools())
    res = stages.ask_launch(w.ws, w.case_id, w.prepared()["prep_id"], appr=appr)
    body = Path(w.item(res["item_id"])["path"]).read_text()
    assert "### What this run costs" in body and "(cut; the plan has all of it)" in body
    note = stages.cost_note(w.ws, _case(w), "x" * 5000 + long)
    assert len(note.encode("utf-8")) <= 2000


# --------------------------------------------------------------------------- #
# The owner's say comes first
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("choice", ["deny", "rework"])
def test_an_answered_plan_item_is_left_for_apply_with_the_rule_on(world, choice):
    """The owner answered the plan's item before the rule was on; the answer
    is not acted on yet. The rule does not approve the plan over it: the item
    stays answered, and apply then acts on the owner's choice."""
    w = world
    res = _plan(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice=choice, code=w.item(iid)["short_code"], who="Avery",
             note="not this way")
    _on(w)
    _limit(w, {"hours": 1, "dollars": 5})
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools(True))
    assert again["state"] == "already", again
    assert any("waits to be acted on" in x for x in again["why"])
    assert inbox.status(w.ws, {"item_id": iid}) == "answered"
    assert _case(w)["plan"]["approved"] is None and "plan-approved" not in _kinds(w)
    assert all(r["source"] != "standing-rule" for r in goes.list_used(w.study()))
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and len(out["done"]) == 1, out
    c = _case(w)
    if choice == "deny":
        assert c["status"] == "closed"
    else:
        assert c["stage"] == "plan"


def test_a_plan_the_owner_sent_back_is_not_approved_under_the_rule(world):
    """The owner sent the plan back for rework; the next run records the very
    same bytes again. The rule does not approve what the owner sent back: it
    asks, as with the rule off."""
    w = world
    res = _plan(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="rework", code=w.item(iid)["short_code"], who="Avery",
             note="cheaper, please")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    assert _case(w)["stage"] == "plan"
    _on(w)
    again = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools(True))
    assert again["state"] == "drafted", again
    assert any("you sent this plan back" in x for x in again["why"])
    assert _case(w)["plan"]["approved"] is None and "plan-approved" not in _kinds(w)
    # A changed plan (the rework done) is the rule's to approve.
    p = w.study() / "plan.md"
    p.write_text(p.read_text() + "\nReworked: a cheaper test.\n")
    done = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools(True))
    assert done["state"] == "approved-under-rule", done


def _plan_by_the_owner(w):
    res = _plan(w)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []


def test_an_answered_draft_item_is_left_for_apply_with_the_rule_on(world):
    w = world
    _plan_by_the_owner(w)
    res = _draft(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="no", code=w.item(iid)["short_code"], who="Avery",
             note="look again")
    _on(w)
    again = stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools(True))
    assert again["state"] == "already", again
    assert any("waits to be acted on" in x for x in again["why"])
    assert inbox.status(w.ws, {"item_id": iid}) == "answered"
    assert _case(w).get("answer") is None and _case(w)["stage"] == "draft-answer"
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and _case(w)["stage"] == "run", out


def test_a_draft_the_owner_sent_back_is_not_made_final_under_the_rule(world):
    w = world
    _plan_by_the_owner(w)
    res = _draft(w)
    iid = res["item_id"]
    w.answer(iid, item=iid, choice="no", code=w.item(iid)["short_code"], who="Avery",
             note="look again")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    assert _case(w)["stage"] == "run"
    _on(w)
    again = stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools(True))
    assert again["state"] == "drafted", again
    assert any("you sent this draft answer back" in x for x in again["why"])
    assert _case(w).get("answer") is None and "draft-approved" not in _kinds(w)
    # A new draft (the study ran again) is the rule's to approve.
    d = w.study() / "draft" / "answer.json"
    d.write_text(d.read_text().replace("as designed", "as designed, checked again"))
    done = stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools(True))
    assert done["state"] == "approved-under-rule", done


def test_with_the_rule_off_a_launch_asks_and_says_why(world):
    w = world
    _limit(w, {"hours": 1, "dollars": 5})
    _plan(w, estimate=UNDER)
    w.answer(_case(w)["plan"]["item_id"], item=_case(w)["plan"]["item_id"], choice="go",
             code=_case(w)["plan"]["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    prep = w.prepared()
    res = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                            appr=approvals_mod.local(w.ws, w.tools()))
    body = Path(w.item(res["item_id"])["path"]).read_text()
    assert "the standing rule is off" in body and f"estimate: {UNDER}" in body


def test_turning_the_rule_off_before_the_launch_refuses_it(world, capsys):
    w = world
    _ruled_run(w, limit={"hours": 1, "dollars": 5})
    prep = w.prepared()
    appr = approvals_mod.local(w.ws, w.tools())
    appr.approve_launch_under_rule(w.study(), prep["prep_id"], estimate_text=UNDER)
    _off(w)
    with pytest.raises(stages.StageError, match="does not approve it now"):
        stages.launch(w.ws, w.case_id, prep["prep_id"], by="t", appr=appr)
    started = apply_mod.start_approved(w.ws, by="t", appr=appr, out=lambda s: None)
    assert started == []
    # The runtime refuses it on its own, attended or not, past the case step.
    for tools in (w.tools(), w.tools(True)):
        with pytest.raises(approvals_mod.ApprovalError, match="standing rule"):
            approvals_mod.local(w.ws, tools).launch(w.study(), prep["prep_id"])
    (a,) = appr.launch_approvals(w.study())
    assert a["invocation"] is None
    # The rule on again, but the plan now over a lower limit: still refused.
    _on(w)
    _limit(w, {"hours": 0.1})
    with pytest.raises(stages.StageError, match="over the cost limit"):
        stages.launch(w.ws, w.case_id, prep["prep_id"], by="t", appr=appr)


def test_one_simulator_run_at_a_time_still_holds_under_the_rule(world):
    w = world
    _ruled_run(w, limit={"hours": 1, "dollars": 5})
    other = w.add_case("p1-20261021-y")
    _open(w, other)
    _write_plan(w, other)
    assert stages.record_plan(w.ws, other, by="t", tools=w.tools())["state"] == \
        "approved-under-rule"
    appr = approvals_mod.local(w.ws, w.tools())
    a = w.prepared(experiment="sleep_until_signalled")
    first = stages.ask_launch(w.ws, w.case_id, a["prep_id"], appr=appr)
    assert first["launched"], first
    b = w.prepared(other)
    second = stages.ask_launch(w.ws, other, b["prep_id"], appr=appr)
    assert second["state"] == "approved-under-rule" and second["launched"] is None
    assert any("not launched yet" in x and "already going" in x for x in second["why"])
    waiting = apply_mod.listing(w.ws, appr)["approved_not_launched"]
    assert [(r["case_id"], r["prep_id"]) for r in waiting] == [(other, b["prep_id"])]
    inv = first["launched"]["inv_id"]
    w.rt(w.study(), "cancel", inv, "--reason", "test over")
    w.wait_done(w.study(), inv)
    assert apply_mod.start_approved(w.ws, by="t", appr=appr, out=lambda s: None) == \
        [f"{other} {b['prep_id']}"]
    (launch,) = _case(w, other)["launches"]
    w.wait_done(w.study(other), launch["inv_id"])
    stages.sync(w.ws, w.case_id, appr=appr)
    stages.sync(w.ws, other, appr=appr)
    states = sorted(l["state"] for l in guide.read_run_costs(w.ws))
    assert states == ["cancelled", "completed"]


# --------------------------------------------------------------------------- #
# Still asking with the rule on: rung 3, filing an issue
# --------------------------------------------------------------------------- #

OBJECTIVE = """status: draft
pools:
  p1:
    goals:
      - {id: ttft-p95, what: TTFT p95 under 5 s, metric: ttft, target: "< 5 s", priority: 1}
    changes_allowed: [config]
"""


def test_rung_3_still_asks_with_the_rule_on_and_is_refused_unattended(world):
    from test_phase7_rung3 import ALG, GAIN, good_case
    from ascender.cases import rung3
    w = world
    _on(w)
    _limit(w, {"hours": 100, "dollars": 1000})
    (w.ws / "objective.yaml").write_text(OBJECTIVE)
    _open(w)
    sp = w.study()
    (sp / "evidence").mkdir(exist_ok=True)
    (sp / "evidence" / "ttft.json").write_text('{"ttft_p95": 4.7}')
    (sp / "evidence" / "epp-config.txt").write_text("weight: 3\n")
    extra = yaml.safe_dump({"rung3_case": good_case(), "gain_check": GAIN}, sort_keys=False)
    _write_plan(w, rung=3, extra=extra.rstrip())
    assert stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())["state"] == \
        "approved-under-rule"
    s = sp / "sim2real"
    (s / "overlays").mkdir(parents=True, exist_ok=True)
    (s / "baseline.yaml").write_text("image: shipped\n")
    (s / "overlays" / f"{ALG}.yaml").write_text("scorer: {weight: 1}\n")
    res = rung3.prepare(w.ws, w.case_id, by="t", tools=w.tools())
    assert res["state"] == "handed-off", res
    iid = res["item_id"]
    assert w.item(iid)["kind"] == "rung3-approval"
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(True), environ=w.environ(True),
                          out=lambda s: None)
    assert out["done"] == [] and out["left"], out
    assert not (_case(w).get("rung3") or {}).get("approved")
    assert not [r for r in goes.list_used(w.study()) if r["kind"] == "rung3"]


def test_filing_an_issue_still_asks_with_the_rule_on_and_never_runs_unattended(world,
                                                                               tmp_path):
    from ascender.cases import action
    w = world
    _on(w)
    _plan(w)
    assert _draft(w)["state"] == "approved-under-rule"
    stages.verdict(w.ws, w.case_id, level="project-bug", reason="the picker skips pod 0",
                   by="t", conditions={"commit": w.commit}, workaround=False, tools=w.tools())
    res = action.draft(w.ws, w.case_id, by="t", tools=w.tools(True), environ=w.environ(True))
    iid = res["item_id"]
    assert w.item(iid)["kind"] == "issue-approval"
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    nobin = tmp_path / "no-gh"
    nobin.mkdir()
    env = w.environ(True, PATH=str(nobin))
    out = apply_mod.apply(w.ws, tools=w.tools(True, PATH=str(nobin)), environ=env,
                          out=lambda s: None)
    assert out["done"] == [] and apply_mod.NEVER_UNATTENDED in out["left"][0]
    assert _case(w)["action"]["filed"] is None
    assert not [e for e in _events(w) if e["kind"] == "go-used"
                and e["detail"]["kind"] == "issue"]


def test_the_rule_is_named_once_in_the_ledger_sources_not_as_a_person():
    assert "standing-rule" in ledger.SOURCES and "standing-rule" not in ledger.HUMAN_SOURCES
    assert SR.SIM_CAPABILITIES == stages.SIM_CAPABILITIES
    assert unattended.ENV == "ASCENDER_UNATTENDED"


def test_ascender_approvals_lists_every_approval_the_rule_gives(world, capsys):
    """The design: each approval under the rule is listed by `ascender
    approvals`. Facts and sweep rules are workspace events, a capture is its
    capture.json; each row names the event that turned the rule on. A record
    is listed whether or not it would count, so a forged one is seen too."""
    w = world
    on = _on(w)
    _open(w)
    rec = {"source": "standing-rule", "who": "ascender", "rule_event": on["event_id"],
           "rule_by": "Robin Owner", "rule_on_at": on["at"], "why": "test"}
    cap = w.study() / "telemetry" / "cap-1"
    cap.mkdir(parents=True)
    (cap / "capture.json").write_text(json.dumps(
        {"captured_at": "2026-10-25T10:00:00Z", "standing_rule": dict(rec, step="capture")}))
    (w.study() / "telemetry" / "cap-2").mkdir()
    (w.study() / "telemetry" / "cap-2" / "capture.json").write_text(
        json.dumps({"captured_at": "2026-10-25T10:01:00Z"}))   # the owner's: not listed
    detail = {k: rec[k] for k in ("rule_event", "rule_by", "rule_on_at")}
    evs = [ledger.make("fact-approved", who="ascender", source="standing-rule",
                       cluster_id="c", pool_id=ledger.CLUSTER,
                       detail=dict(detail, fact=f"knowledge/cluster/decision-{w.case_id}.md",
                                   case_id=w.case_id)),
           ledger.make("rule-approved", who="ascender", source="standing-rule",
                       cluster_id="c", pool_id=ledger.CLUSTER, detail=dict(detail, name="r1")),
           ledger.make("rule-approved", who="Robin Owner", source="chat",
                       cluster_id="c", pool_id=ledger.CLUSTER, detail={"name": "r2"})]
    ledger.append(ledger.workspace_events(w.ws), evs)
    doc = json.loads(_approvals_cli(w, capsys, "--json"))
    got = {r["what"]: r for r in doc["approvals"]}
    assert set(got) == {f"decision fact knowledge/cluster/decision-{w.case_id}.md",
                        "sweep rule r1", "telemetry capture cap-1"}
    assert {r["rule_event"] for r in got.values()} == {on["event_id"]}
    assert got["sweep rule r1"]["case_id"] == apply_mod.NO_FINDING
    assert got["telemetry capture cap-1"]["case_id"] == w.case_id
    assert doc["approved_not_launched"] == []
    text = _approvals_cli(w, capsys)
    assert text.count(f"(event {on['event_id']})") == 3
