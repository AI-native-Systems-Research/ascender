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
              SR.check_launch(ws, capability="nous", estimate_text="about 1 h, $2",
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
              SR.check_launch(ws, capability="nous", estimate_text="about 1 h, ~$6",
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
    g = SR.check_launch(ws, capability="nous", estimate_text="about 5 min, $0.10", runs_before=0)
    assert not g.ok and "no cost limit" in g.why


@pytest.mark.parametrize("limit", [{"hours": "one"}, {"hours": -1}, {"hour": 1},
                                   {"hours": True}, "1h", {}, {"hours": None},
                                   {"hours": float("nan")}])
def test_a_limit_that_cant_be_read_is_no_limit(ws, limit):
    _on(ws)
    _limit(ws, limit)
    lim = SR.cost_limit(ws)
    assert lim["set"] is False and lim["problem"]
    assert not SR.check_launch(ws, capability="nous", estimate_text="about 1 min",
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
    g = SR.check_launch(ws, capability="nous", estimate_text=estimate, runs_before=0)
    assert g.ok is ok, g.why
    assert word in g.why


def test_a_limit_on_one_part_reads_only_that_part(ws):
    _on(ws)
    _limit(ws, {"hours": 1})
    assert SR.check_launch(ws, capability="nous", estimate_text="about 40 min", runs_before=0).ok
    assert not SR.check_launch(ws, capability="nous", estimate_text="about 2 h", runs_before=0).ok
    assert not SR.check_launch(ws, capability="nous", estimate_text="$3", runs_before=0).ok


@pytest.mark.parametrize("cap", ["spotlights-static", None, "blis-made-up"])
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
    assert SR.check_launch(ws, capability="nous", estimate_text="about 10 min, $1",
                           runs_before=0).ok
    for n in (1, 3, -1, True, None, "0", 0.0):
        g = SR.check_launch(ws, capability="nous", estimate_text="about 10 min, $1",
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
