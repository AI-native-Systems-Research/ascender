"""The standing rule's own module (findings guide design, owner 2026-11-25):
the event, the list, each check, the record, and the command. Made-up
workspaces in temp folders only; no network, no cluster, no runtime run.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from ascender import cli, ledger, standing_rule as SR, unattended
from ascender.investigation.runtime import unattended as RU

import phase3_fakes as p3

ATTENDED: dict[str, str] = {}
UNATTENDED = {unattended.ENV: "1"}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    return p3.write_workspace(tmp_path / "ws")


def _c(text):
    """A cost estimate as Ascender computes it for a simulator run
    (ascender/sim/cost.py): the limit is checked only against one of these."""
    from ascender import guide
    if text is None:
        return None
    return dict(guide.parse_estimate(text), computed=True)


def _limit(ws: Path, limit) -> None:
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    if limit is None:
        doc.pop("guide", None)
    else:
        doc["guide"] = {"free_run_limit": limit}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


def _on(ws: Path, who: str = "Pat Owner", at: str | None = None) -> dict:
    return SR.turn_on(ws, who=who, environ=ATTENDED, at=at)["event"]


# --------------------------------------------------------------------------- #
# The event
# --------------------------------------------------------------------------- #


def test_off_by_default_and_every_check_asks(ws):
    assert SR.state(ws)["on"] is False
    _limit(ws, {"hours": 10, "dollars": 100})
    for g in (SR.check_plan(ws), SR.check_draft(ws), SR.check_capture(ws),
              SR.check_launch(ws, capability="blis", estimate_text=_c("about 1 h, $2"),
                              runs_before=0)):
        assert g.ok is False and "off" in g.why
        with pytest.raises(SR.RuleError):
            g.record()


def test_on_writes_one_event_with_name_date_and_list(ws):
    ev = _on(ws, at="2026-11-25T10:00:00Z")
    assert ev["kind"] == SR.ON and ev["who"] == "Pat Owner" and ev["source"] == "chat"
    assert ev["detail"]["day"] == "2026-11-25"
    assert ev["detail"]["steps"] == list(SR.STEPS)
    rows = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == SR.ON]
    assert [e["event_id"] for e in rows] == [ev["event_id"]]
    st = SR.state(ws)
    assert st["on"] and st["event"]["event_id"] == ev["event_id"]
    # Turning it on again changes nothing.
    again = SR.turn_on(ws, who="Pat Owner", environ=ATTENDED)
    assert again["state"] == "already"
    assert len([e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == SR.ON]) == 1


@pytest.mark.parametrize("fn", [SR.turn_on, SR.turn_off])
def test_on_and_off_refused_unattended(ws, fn):
    before = ledger.workspace_events(ws).read_bytes() if ledger.workspace_events(ws).exists() \
        else None
    with pytest.raises(unattended.Refused):
        fn(ws, who="Pat Owner", environ=UNATTENDED)
    after = ledger.workspace_events(ws).read_bytes() if ledger.workspace_events(ws).exists() \
        else None
    assert before == after


@pytest.mark.parametrize("who", ["", "  ", "ascender", "agent", "tick"])
def test_on_needs_a_person(ws, who):
    with pytest.raises(SR.RuleError):
        SR.turn_on(ws, who=who, environ=ATTENDED)
    assert SR.state(ws)["on"] is False


def test_off_turns_every_check_back(ws):
    _on(ws, at="2026-11-25T10:00:00Z")
    assert SR.check_plan(ws).ok
    res = SR.turn_off(ws, who="Pat Owner", environ=ATTENDED, at="2026-11-25T11:00:00Z")
    assert res["state"] == "off"
    assert not SR.check_plan(ws).ok
    assert SR.turn_off(ws, who="Pat Owner", environ=ATTENDED)["state"] == "already"


def test_on_off_on_in_the_same_second_records_each_event(ws):
    # Before, the second on-event had the first one's ID, ledger.append
    # dropped it, and turn_on said "on" while the rule stayed off.
    at = "2026-11-25T10:00:00Z"
    ids = [SR.turn_on(ws, who="Pat Owner", environ=ATTENDED, at=at)["event"]["event_id"],
           SR.turn_off(ws, who="Pat Owner", environ=ATTENDED, at=at)["event"]["event_id"],
           SR.turn_on(ws, who="Pat Owner", environ=ATTENDED, at=at)["event"]["event_id"],
           SR.turn_off(ws, who="Pat Owner", environ=ATTENDED, at=at)["event"]["event_id"]]
    res = SR.turn_on(ws, who="Pat Owner", environ=ATTENDED, at=at)
    ids.append(res["event"]["event_id"])
    assert res["state"] == "on" and len(set(ids)) == 5
    rows = [e["event_id"] for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] in (SR.ON, SR.OFF)]
    assert rows == ids
    st = SR.state(ws)
    assert st["on"] and st["event"]["event_id"] == ids[-1]


def test_an_event_that_was_not_written_is_refused(ws, monkeypatch):
    monkeypatch.setattr(ledger, "append", lambda path, events: [])
    with pytest.raises(SR.RuleError, match="was not turned on"):
        SR.turn_on(ws, who="Pat Owner", environ=ATTENDED)


def test_a_forged_on_event_does_not_turn_it_on(ws):
    for bad in ({"source": "agent", "who": "Pat"}, {"source": "chat", "who": "ascender"},
                {"source": "inbox", "who": "Pat"}):
        # Written by hand, past ledger.make's own checks, as a forger would.
        ev = {"event_id": f"ev-forged-{bad['source']}-{bad['who']}", "kind": SR.ON,
              "at": "2026-11-25T10:00:00Z", "who": bad["who"], "source": bad["source"],
              "cluster_id": "madeup", "pool_id": ledger.CLUSTER,
              "detail": {"steps": list(SR.STEPS)}}
        ledger.append(ledger.workspace_events(ws), [ev])
        assert SR.state(ws)["on"] is False
        assert not SR.check_plan(ws).ok


def test_a_step_the_event_did_not_agree_to_asks(ws):
    ev = ledger.make(SR.ON, who="Pat Owner", source="chat", cluster_id="madeup",
                     pool_id=ledger.CLUSTER, detail={"steps": [SR.PLAN]})
    ledger.append(ledger.workspace_events(ws), [ev])
    assert SR.check_plan(ws).ok
    g = SR.check_draft(ws)
    assert not g.ok and "turn it on again" in g.why


# --------------------------------------------------------------------------- #
# The record
# --------------------------------------------------------------------------- #


def test_every_grant_names_the_event_that_turned_it_on(ws):
    ev = _on(ws)
    _limit(ws, {"hours": 2, "dollars": 10})
    for g in (SR.check_plan(ws), SR.check_draft(ws), SR.check_capture(ws),
              SR.check_launch(ws, capability="blis", estimate_text=_c("about 1 h, ~$6"),
                              runs_before=0)):
        assert g.ok, g.why
        rec = g.record()
        assert rec["source"] == SR.SOURCE == "standing-rule"
        assert rec["who"] == SR.WHO
        assert rec["rule_event"] == ev["event_id"] and rec["rule_by"] == "Pat Owner"
        assert rec["rule_on_at"] == ev["at"]
        assert ev["event_id"] in g.text()
    assert "standing-rule" in ledger.SOURCES and "standing-rule" not in ledger.HUMAN_SOURCES


def test_stood_checks_the_event_and_a_later_off(ws):
    ev = _on(ws, at="2026-11-25T10:00:00Z")
    eid = ev["event_id"]
    assert SR.stood(ws, eid, at="2026-11-25T10:30:00Z", step=SR.PLAN)[0]
    assert not SR.stood(ws, eid, at="2026-11-25T09:00:00Z", step=SR.PLAN)[0]
    assert not SR.stood(ws, "ev-nope", at="2026-11-25T10:30:00Z", step=SR.PLAN)[0]
    assert not SR.stood(ws, eid, at="2026-11-25T10:30:00Z", step="file-issue")[0]
    SR.turn_off(ws, who="Pat Owner", environ=ATTENDED, at="2026-11-25T11:00:00Z")
    # Before the off it stood; at or after it, not.
    assert SR.stood(ws, eid, at="2026-11-25T10:59:59Z", step=SR.PLAN)[0]
    assert not SR.stood(ws, eid, at="2026-11-25T11:00:00Z", step=SR.PLAN)[0]
    assert not SR.stood(ws, eid, at="2026-11-25T12:00:00Z", step=SR.PLAN)[0]


# --------------------------------------------------------------------------- #
# The cost limit
# --------------------------------------------------------------------------- #


def test_no_limit_means_every_simulator_run_asks(ws):
    _on(ws)
    _limit(ws, None)
    g = SR.check_launch(ws, capability="blis", estimate_text=_c("about 5 min, $0.10"),
                        runs_before=0)
    assert not g.ok and "no cost limit" in g.why


@pytest.mark.parametrize("limit", [{"hours": "one"}, {"hours": -1}, {"hour": 1},
                                   {"hours": True}, "1h", {}, {"hours": None},
                                   {"hours": float("nan")}])
def test_a_limit_that_cant_be_read_is_no_limit(ws, limit):
    _on(ws)
    _limit(ws, limit)
    lim = SR.cost_limit(ws)
    assert lim["set"] is False and lim["problem"]
    assert not SR.check_launch(ws, capability="blis", estimate_text=_c("about 1 min"),
                               runs_before=0).ok


@pytest.mark.parametrize("estimate,ok,word", [
    ("about 1 h, ~$4", True, "under"),
    ("about 2 h, ~$4", False, "over"),
    ("about 1 h, ~$6", False, "over"),
    ("about 1-3 h, $4", False, "over"),          # a range counts as its top
    ("about 30 min", False, "no figure"),         # dollars not given, the limit sets it
    ("$4", False, "no figure"),
    (None, False, "no cost estimate"),
    ("", False, "no cost estimate"),
    ("30 min per arm, $1 per arm", False, "no figure"),
])
def test_launch_limit_both_parts(ws, estimate, ok, word):
    _on(ws)
    _limit(ws, {"hours": 1, "dollars": 5})
    g = SR.check_launch(ws, capability="blis", estimate_text=_c(estimate), runs_before=0)
    assert g.ok is ok, g.why
    assert word in g.why


def test_a_limit_on_one_part_reads_only_that_part(ws):
    _on(ws)
    _limit(ws, {"hours": 1})
    assert SR.check_launch(ws, capability="blis", estimate_text=_c("about 40 min"),
                           runs_before=0).ok
    assert not SR.check_launch(ws, capability="blis", estimate_text=_c("about 2 h"),
                               runs_before=0).ok
    assert not SR.check_launch(ws, capability="blis", estimate_text=_c("$3"),
                               runs_before=0).ok


def test_a_plan_text_is_never_a_simulator_runs_estimate(ws):
    """A simulator run's cost is checked against the estimate Ascender
    computed (issue #209), never against text an agent wrote."""
    _on(ws)
    _limit(ws, {"hours": 1, "dollars": 5})
    g = SR.check_launch(ws, capability="blis", estimate_text="about 1 min, $0", runs_before=0)
    assert not g.ok and "Ascender computed no cost estimate" in g.why
    assert SR.launch_estimate("blis", {"material": {"adapter_material": {
        "cost_estimate": _c("about 1 min, $0")}}}, "about 9 h, $90")["text"] == "about 1 min, $0"
    assert SR.launch_estimate("blis", {}, "about 1 min, $0") is None
    assert SR.launch_estimate("spotlights-static", {}, "about 1 min") == "about 1 min"
    why = {"computed": True, "text": None, "hours": "not known", "dollars": 0,
           "why_not": "the check measured no speed"}
    g = SR.check_launch(ws, capability="blis", estimate_text=why, runs_before=0)
    assert not g.ok and "could not compute this run's cost (the check measured no speed)" in g.why


@pytest.mark.parametrize("cap", ["spotlights-static", None, "blis-made-up", "nous"])
def test_only_a_simulator_run_qualifies(ws, cap):
    _on(ws)
    _limit(ws, {"hours": 10, "dollars": 100})
    g = SR.check_launch(ws, capability=cap, estimate_text="about 1 min, $0", runs_before=0)
    assert not g.ok and "not a simulator run" in g.why


def test_the_rule_starts_one_simulator_run_per_finding(ws):
    """The plan's estimate is checked for one run: a second run for the same
    finding asks, and so does a count that is not a plain number (step 2
    review: else one plan under the limit could start runs with no bound)."""
    _on(ws)
    _limit(ws, {"hours": 1, "dollars": 5})
    assert SR.check_launch(ws, capability="blis", estimate_text=_c("about 10 min, $1"),
                           runs_before=0).ok
    for n in (1, 3, -1, True, None, "0", 0.0):
        g = SR.check_launch(ws, capability="blis", estimate_text=_c("about 10 min, $1"),
                            runs_before=n)
        assert not g.ok and "another run asks you" in g.why, (n, g.why)


def test_sim_capabilities_match_the_stages():
    from ascender.cases import stages
    assert SR.SIM_CAPABILITIES == stages.SIM_CAPABILITIES


# --------------------------------------------------------------------------- #
# Facts and rules
# --------------------------------------------------------------------------- #


def test_decision_slug_matches_knowledge():
    from ascender import knowledge
    for cid in ("c-2026-11-25-oak-1", "C_X.y", "odd id/with stuff"):
        assert SR.decision_slug(cid) == knowledge.decision_slug(cid)


def _verdict(ws: Path, cid: str) -> str:
    p = ws / "cases" / cid / "verdict.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"level": "nothing-to-do"}))
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_decision_fact_qualifies_only_when_it_restates_a_verdict(ws):
    _on(ws)
    cid = "c-1"
    rel = f"knowledge/cluster/{SR.decision_slug(cid)}.md"
    meta = {"type": "decision", "source": "case c-1 verdict (000000000000)"}
    assert not SR.check_decision_fact(ws, rel=rel, meta=meta, case_id=cid).ok   # no verdict
    vsha = _verdict(ws, cid)
    assert not SR.check_decision_fact(ws, rel=rel, meta=meta, case_id=cid).ok   # wrong sha
    meta = {"type": "decision", "source": f"case c-1 verdict ({vsha[:12]})"}
    g = SR.check_decision_fact(ws, rel=rel, meta=meta, case_id=cid)
    assert g.ok, g.why
    # A sweep fact (another slug, or another type, or no case) asks.
    assert not SR.check_decision_fact(ws, rel="knowledge/cluster/sweep-x.md", meta=meta,
                                      case_id=cid).ok
    assert not SR.check_decision_fact(ws, rel=rel, meta=dict(meta, type="gotcha"),
                                      case_id=cid).ok
    assert not SR.check_decision_fact(ws, rel=rel, meta=meta, case_id=None).ok
    assert not SR.check_decision_fact(ws, rel=rel.replace("cluster", "generic"), meta=meta,
                                      case_id=cid).ok


def _replay(sha: str, days: list[str], **kw) -> dict:
    return dict({"sha256": sha, "complete": True, "gaps": [], "days": days}, **kw)


def test_sweep_rule_needs_a_clean_replay(ws):
    _on(ws)
    days = ["2026-11-23", "2026-11-24"]
    good = {"oak": _replay("s1", days)}
    assert SR.check_sweep_rule(ws, name="r", draft_sha256="s1", pools=["oak"], replays=good,
                               stored_days=days).ok
    bad = [
        ({"oak": _replay("s1", days, complete=False, gaps=["2026-11-24: reply not recorded"])},
         days),
        ({"oak": _replay("s0", days)}, days),                     # another draft
        ({"oak": _replay("s1", days[:1])}, days),                 # a day stored since
        ({}, days),                                               # no replay
        ({"oak": _replay("s1", [])}, []),                         # nothing stored
    ]
    for replays, stored in bad:
        g = SR.check_sweep_rule(ws, name="r", draft_sha256="s1", pools=["oak"],
                                replays=replays, stored_days=stored)
        assert not g.ok, replays
    two = SR.check_sweep_rule(ws, name="r", draft_sha256="s1", pools=["oak", "elm"],
                              replays=good, stored_days=days)
    assert not two.ok and "elm" in two.why


# --------------------------------------------------------------------------- #
# The runtime's unattended table asks the rule
# --------------------------------------------------------------------------- #


def test_runtime_capture_and_rule_launch_unattended(ws):
    with pytest.raises(unattended.Refused):
        RU.check(RU.CAPTURE, env=UNATTENDED, workspace=ws)
    with pytest.raises(unattended.Refused):
        RU.check(RU.LAUNCH, source="standing-rule", env=UNATTENDED, workspace=ws)
    _on(ws)
    RU.check(RU.CAPTURE, env=UNATTENDED, workspace=ws)
    RU.check(RU.LAUNCH, source="standing-rule", env=UNATTENDED, workspace=ws)
    # No workspace: refused, whatever the rule.
    with pytest.raises(unattended.Refused):
        RU.check(RU.CAPTURE, env=UNATTENDED)
    with pytest.raises(unattended.Refused):
        RU.check(RU.LAUNCH, source="standing-rule", env=UNATTENDED)
    # The rest of the table is unchanged by the rule.
    with pytest.raises(unattended.Refused):
        RU.check(RU.APPROVE, source="standing-rule", env=UNATTENDED, workspace=ws)
    with pytest.raises(unattended.Refused):
        RU.check(RU.RECONCILE, env=UNATTENDED, workspace=ws)
    with pytest.raises(unattended.Refused):
        RU.check(RU.GO_CHECK, source="inbox", kind="issue", env=UNATTENDED, workspace=ws)
    with pytest.raises(unattended.Refused):
        RU.check(RU.GO_CHECK, source="inbox", kind="rung3", env=UNATTENDED, workspace=ws)
    SR.turn_off(ws, who="Pat Owner", environ=ATTENDED)
    with pytest.raises(unattended.Refused):
        RU.check(RU.CAPTURE, env=UNATTENDED, workspace=ws)
    with pytest.raises(unattended.Refused):
        RU.check(RU.LAUNCH, source="standing-rule", env=UNATTENDED, workspace=ws)


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_command_on_show_off(ws, capsys, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    assert cli.main(["standing-rule", "show", "--workspace", str(ws)]) == 0
    assert "off" in capsys.readouterr().out
    assert cli.main(["standing-rule", "on", "--who", "Pat Owner", "--workspace",
                     str(ws)]) == 0
    out = capsys.readouterr().out
    ev = SR.state(ws)["event"]
    assert ev["event_id"] in out
    assert cli.main(["standing-rule", "show", "--json", "--workspace", str(ws)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["on"] is True and doc["event"] == ev["event_id"]
    assert doc["cost_limit"]["set"] is False
    assert cli.main(["standing-rule", "off", "--who", "Pat Owner", "--workspace",
                     str(ws)]) == 0
    assert SR.state(ws)["on"] is False


def test_command_on_refused_unattended(ws, capsys, monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")
    assert cli.main(["standing-rule", "on", "--who", "Pat Owner", "--workspace",
                     str(ws)]) == 2
    assert "REFUSED" in capsys.readouterr().out
    assert SR.state(ws)["on"] is False


# --------------------------------------------------------------------------- #
# The agent's route: `set`, on the owner's reply with its short code
# --------------------------------------------------------------------------- #


AGENT = "Helper Agent"


def _events_bytes(ws: Path):
    p = ledger.workspace_events(ws)
    return p.read_bytes() if p.exists() else None


def _yes(ws: Path, action: str = "on", **kw) -> dict:
    plan = SR.plan_set(ws, action, only=kw.pop("only", None),
                       without=kw.pop("without", None), environ=ATTENDED)
    code = plan["code"]
    args = dict(digest=code, who="Avery", by=AGENT, quote=f"yes {code}", environ=ATTENDED)
    args.update(kw)
    return SR.set_with_yes(ws, action, only=plan["steps"] if action == "on" and
                           plan["steps"] != list(SR.STEPS) else None, **args)


def _pool_at_zero(ws: Path, pool: str = "pine") -> None:
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    for p in doc["pools"]:
        if p["id"] == pool:
            p["expected_servers"] = 0
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


def test_set_preview_writes_nothing_and_gives_a_12_character_code(ws):
    before = _events_bytes(ws)
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    assert plan["state"] == "preview" and len(plan["code"]) == 12
    assert plan["sha256"].startswith(plan["code"]) and plan["steps"] == list(SR.STEPS)
    text = "\n".join(plan["lines"])
    for x in SR.STILL_ASKS:
        assert x in text
    assert SR.NO_LIMIT_LINE in text and plan["code"] in text
    assert _events_bytes(ws) == before and SR.state(ws)["on"] is False
    # The same preview twice gives the same code.
    assert SR.plan_set(ws, "on", environ=ATTENDED)["code"] == plan["code"]


def test_set_on_with_the_owners_yes_records_the_route(ws):
    res = _yes(ws, at="2026-12-17T10:00:00Z")
    assert res["state"] == "on"
    ev = res["event"]
    assert ev["source"] == "chat" and ev["who"] == "Avery"
    det = ev["detail"]
    assert det["route"] == SR.AGENT_ROUTE and det["by"] == AGENT
    assert det["short_code"] in det["quote"] and det["sha256"].startswith(det["short_code"])
    assert det["steps"] == list(SR.STEPS)
    st = SR.state(ws)
    assert st["on"] and st["event"]["event_id"] == ev["event_id"]
    doc = SR.show(ws)
    assert doc["route"] == SR.AGENT_ROUTE and doc["route_by"] == AGENT
    assert any("through the agent (by Helper Agent)" in x and "Avery's yes" in x
               for x in SR._lines(doc))


def test_set_a_quote_without_the_code_is_refused(ws):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    with pytest.raises(SR.RuleError, match="short code"):
        SR.set_with_yes(ws, "on", digest=plan["code"], who="Avery", by=AGENT,
                        quote="yes, turn it on", environ=ATTENDED)
    assert _events_bytes(ws) is None and SR.state(ws)["on"] is False


@pytest.mark.parametrize("digest", ["", "abc", "0" * 12, "0" * 64])
def test_set_a_wrong_or_short_code_is_refused(ws, digest):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    if digest == "abc":
        digest = plan["code"][:6]
    with pytest.raises(SR.RuleError, match="does not fit"):
        SR.set_with_yes(ws, "on", digest=digest, who="Avery", by=AGENT,
                        quote=f"yes {plan['code']}", environ=ATTENDED)
    assert SR.state(ws)["on"] is False


def test_set_refused_unattended_for_preview_and_write(ws):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    with pytest.raises(unattended.Refused):
        SR.plan_set(ws, "on", environ=UNATTENDED)
    with pytest.raises(unattended.Refused):
        SR.set_with_yes(ws, "on", digest=plan["code"], who="Avery", by=AGENT,
                        quote=f"yes {plan['code']}", environ=UNATTENDED)
    assert _events_bytes(ws) is None


@pytest.mark.parametrize("who", ["", "  ", "agent", "tick", "ascender", "standing-rule",
                                 "<owner-name>", "Avery\nOther"])
def test_set_needs_the_owners_own_name(ws, who):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    with pytest.raises(SR.RuleError):
        SR.set_with_yes(ws, "on", digest=plan["code"], who=who, by=AGENT,
                        quote=f"yes {plan['code']}", environ=ATTENDED)
    assert SR.state(ws)["on"] is False


def test_set_a_change_to_the_rule_since_the_preview_makes_the_code_stale(ws):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    SR.turn_on(ws, who="Avery", environ=ATTENDED, only=[SR.PLAN])
    SR.turn_off(ws, who="Avery", environ=ATTENDED)
    with pytest.raises(SR.RuleError, match="does not fit"):
        SR.set_with_yes(ws, "on", digest=plan["code"], who="Avery", by=AGENT,
                        quote=f"yes {plan['code']}", environ=ATTENDED)
    assert SR.state(ws)["on"] is False
    assert SR.plan_set(ws, "on", environ=ATTENDED)["code"] != plan["code"]


def test_set_on_without_cluster_change(ws):
    res = _yes(ws, without=[SR.CLUSTER_CHANGE])
    steps = res["event"]["detail"]["steps"]
    assert SR.CLUSTER_CHANGE not in steps and steps == [s for s in SR.STEPS
                                                         if s != SR.CLUSTER_CHANGE]
    assert not SR.covers(ws, SR.CLUSTER_CHANGE).ok and SR.covers(ws, SR.PLAN).ok


def test_set_only_with_without_and_off_with_only_are_refused(ws):
    with pytest.raises(SR.RuleError, match="not both"):
        SR.plan_set(ws, "on", only=[SR.PLAN], without=[SR.DRAFT], environ=ATTENDED)
    with pytest.raises(SR.RuleError, match="off"):
        SR.plan_set(ws, "off", only=[SR.PLAN], environ=ATTENDED)
    with pytest.raises(SR.RuleError, match="off"):
        SR.plan_set(ws, "off", without=[SR.PLAN], environ=ATTENDED)


@pytest.mark.parametrize("by", ["agent", "claude-code"])
def test_set_by_takes_the_agents_name_as_the_docs_show(ws, by):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    res = SR.set_with_yes(ws, "on", digest=plan["code"], who="Avery", by=by,
                          quote=f"yes {plan['code']}", environ=ATTENDED)
    assert res["state"] == "on" and res["event"]["detail"]["by"] == by


@pytest.mark.parametrize("by", ["", "  ", "<agent>", "a\nb"])
def test_set_by_refuses_a_placeholder_or_no_name(ws, by):
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    with pytest.raises(SR.RuleError, match="--by"):
        SR.set_with_yes(ws, "on", digest=plan["code"], who="Avery", by=by,
                        quote=f"yes {plan['code']}", environ=ATTENDED)
    assert _events_bytes(ws) is None


def test_set_off_records_the_route_and_already_off_has_no_code(ws):
    assert SR.plan_set(ws, "off", environ=ATTENDED)["state"] == "already"
    _on(ws)
    res = _yes(ws, "off")
    assert res["state"] == "off" and SR.state(ws)["on"] is False
    det = res["event"]["detail"]
    assert det["route"] == SR.AGENT_ROUTE and det["by"] == AGENT
    already = SR.plan_set(ws, "off", environ=ATTENDED)
    assert already["state"] == "already" and "code" not in already


def test_set_on_when_already_on_with_the_same_steps_has_no_code(ws):
    _on(ws)
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    assert plan["state"] == "already" and "code" not in plan


def test_set_names_pools_at_zero_only_when_cluster_change_is_covered(ws):
    _pool_at_zero(ws)
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    assert plan["pools_at_zero"] == ["pine"]
    assert any("pine" in x and "--without cluster-change" in x for x in plan["lines"])
    left = SR.plan_set(ws, "on", without=[SR.CLUSTER_CHANGE], environ=ATTENDED)
    assert left["pools_at_zero"] == [] and not any("pine" in x for x in left["lines"])
    assert left["code"] != plan["code"]


def test_set_with_a_cost_limit_says_it(ws):
    _limit(ws, {"hours": 1, "dollars": 5})
    plan = SR.plan_set(ws, "on", environ=ATTENDED)
    assert plan["cost_line"].startswith("a simulator run under your cost limit (1 h / $5)")
    assert SR.NO_LIMIT_LINE not in "\n".join(plan["lines"])


def test_set_stops_with_no_cluster_yaml(tmp_path):
    w = tmp_path / "bare"
    w.mkdir()
    with pytest.raises(SR.RuleError, match="once cluster.yaml is written"):
        SR.plan_set(w, "on", environ=ATTENDED)


@pytest.mark.parametrize("who", ["standing-rule", "<owner-name>", "Avery\nOther"])
def test_plain_on_refuses_these_names_too(ws, who):
    with pytest.raises(SR.RuleError):
        SR.turn_on(ws, who=who, environ=ATTENDED)
    assert SR.state(ws)["on"] is False


def test_command_set_preview_then_write(ws, capsys, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    assert cli.main(["standing-rule", "set", "on", "--without", "cluster-change",
                     "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    code = out.split("short code: ")[1].split()[0]
    assert len(code) == 12 and "--without cluster-change" in out
    assert _events_bytes(ws) is None
    assert cli.main(["standing-rule", "set", "on", "--without", "cluster-change",
                     "--workspace", str(ws), "--write", "--digest", code, "--who", "Avery",
                     "--by", AGENT, "--quote", f"yes {code}"]) == 0
    assert "through the agent" in capsys.readouterr().out
    ev = SR.state(ws)["event"]
    assert ev["detail"]["route"] == SR.AGENT_ROUTE and SR.CLUSTER_CHANGE not in ev["detail"][
        "steps"]


@pytest.mark.parametrize("drop", ["--digest", "--who", "--by", "--quote"])
def test_command_set_write_needs_every_part_of_the_yes(ws, capsys, monkeypatch, drop):
    monkeypatch.delenv(unattended.ENV, raising=False)
    code = SR.plan_set(ws, "on", environ=ATTENDED)["code"]
    parts = {"--digest": code, "--who": "Avery", "--by": AGENT, "--quote": f"yes {code}"}
    argv = ["standing-rule", "set", "on", "--workspace", str(ws), "--write"]
    for k, v in parts.items():
        if k != drop:
            argv += [k, v]
    assert cli.main(argv) == 2
    assert "STOPPED" in capsys.readouterr().out and _events_bytes(ws) is None


def test_command_set_yes_parts_without_write_are_refused(ws, capsys, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    code = SR.plan_set(ws, "on", environ=ATTENDED)["code"]
    assert cli.main(["standing-rule", "set", "on", "--workspace", str(ws), "--digest", code,
                     "--who", "Avery", "--by", AGENT, "--quote", f"yes {code}"]) == 2
    assert "STOPPED" in capsys.readouterr().out and _events_bytes(ws) is None


def test_command_set_refused_unattended(ws, capsys, monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")
    assert cli.main(["standing-rule", "set", "on", "--workspace", str(ws)]) == 2
    assert "REFUSED" in capsys.readouterr().out
