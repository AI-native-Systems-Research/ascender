"""The runtime under the owner's standing rule (findings guide design, owner
2026-11-25): the go record's approvals under the rule (goes.use_rule, the
`rule_goes` table, require), and a launch approved under the rule
(approval.approve_under_rule).

- approve() still refuses source standing-rule: chat, inbox and ui only.
- approve_under_rule approves only what ascender/standing_rule.py approves:
  the rule on, a simulator run, a limit set, the estimate Ascender computed
  into the preparation under it (the caller's text is not read for it).
- use_rule approves only a plan or a draft, only with the rule on, once.
- require (finalize_answer) accepts a rule row only while the rule stood
  for it: turned off before its time, it is refused.

Temp workspaces only (tests/phase4_fakes.World, its fake no-cost runtime
CLI for submit and prepare). Nothing is launched here.
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import standing_rule as SR
from ascender.cases import stages, store
from ascender.investigation import _config, finalize_answer as FA
from ascender.investigation.runtime import approval as A, calls, goes
from ascender.investigation.runtime.store import open_store
from phase4_fakes import world  # noqa: F401  (fixture)

UNDER = "about 10 min, $1"


def _limit(w, limit):
    doc = yaml.safe_load((w.ws / "cluster.yaml").read_text())
    doc["guide"] = {"free_run_limit": limit}
    (w.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


def _opened(w):
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res
    return w.study()


def _store(w):
    return open_store(goes.db_path(w.study()), create=False)


# --------------------------------------------------------------------------- #
# A launch under the rule
# --------------------------------------------------------------------------- #


def test_approve_still_refuses_source_standing_rule(world):
    w = world
    _opened(w)
    prep = w.prepared()
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    _limit(w, {"hours": 1, "dollars": 5})
    st = _store(w)
    try:
        for env in ({}, {"ASCENDER_UNATTENDED": "1"}):
            with pytest.raises(A.ApprovalError):
                A.approve(st, prep["prep_id"], code=prep["short_code"], source="standing-rule",
                          quote=f"{prep['prep_id']} {prep['short_code']}", who="ascender",
                          env=env)
        assert st.get_approval(prep["prep_id"]) is None
    finally:
        st.close()
    with pytest.raises(calls.CallError, match="source must be one of"):
        calls.approve_launch(w.study(), prep["prep_id"], source="standing-rule",
                             code=prep["short_code"], quote="x", who="ascender", env={})
    assert "standing-rule" not in A.SOURCES and "standing-rule" not in calls.LAUNCH_SOURCES


@pytest.mark.parametrize("setup,word", [
    ("off", "standing rule is off"),
    ("no-limit", "no cost limit set"),
    ("over", "over the cost limit"),
    ("no-estimate", "no cost estimate"),
], ids=["rule-off", "no-limit", "over", "no-estimate"])
def test_approve_under_rule_approves_only_what_the_rule_does(world, setup, word):
    w = world
    _opened(w)
    est = {"over": "about 3 h, $1", "no-estimate": None}.get(setup, UNDER)
    prep = w.prepared(cost=est)
    if setup != "off":
        SR.turn_on(w.ws, who="Robin Owner", environ={})
    if setup not in ("off", "no-limit"):
        _limit(w, {"hours": 1, "dollars": 5})
    st = _store(w)
    try:
        with pytest.raises(A.ApprovalError, match=word):
            # The caller's text is not what is checked: the preparation's is.
            A.approve_under_rule(st, prep["prep_id"], workspace=w.ws, estimate_text=UNDER)
        assert st.get_approval(prep["prep_id"]) is None
    finally:
        st.close()


def test_only_a_simulator_run_is_approved_under_the_rule(world):
    w = world
    _opened(w)
    prep = w.prepared(cost=UNDER)
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    _limit(w, {"hours": 1, "dollars": 5})
    st = _store(w)
    try:
        # The capability is the preparation record's own: a launch that is
        # not a simulator run is refused, whatever the caller says.
        real = st.get_preparation

        def spot(prep_id):
            p = real(prep_id)
            if p is not None:
                p["record"] = dict(p["record"], capability="spotlights-static")
            return p
        st.get_preparation = spot
        with pytest.raises(A.ApprovalError, match="not a simulator run"):
            A.approve_under_rule(st, prep["prep_id"], workspace=w.ws, estimate_text=UNDER)
        st.get_preparation = real
        assert st.get_approval(prep["prep_id"]) is None
    finally:
        st.close()


@pytest.mark.parametrize("env", [{}, {"ASCENDER_UNATTENDED": "1"}],
                         ids=["attended", "unattended"])
def test_a_launch_under_the_rule_is_recorded_with_its_event_and_used_once(world, env):
    w = world
    _opened(w)
    prep = w.prepared(cost=UNDER)
    on = SR.turn_on(w.ws, who="Robin Owner", environ={})["event"]
    _limit(w, {"hours": 1, "dollars": 5})
    res = calls.approve_launch_under_rule(w.study(), prep["prep_id"], workspace=w.ws,
                                          estimate_text=UNDER, env=env)
    assert res["source"] == "standing-rule" and res["single_use"] is True
    st = _store(w)
    try:
        a = st.get_approval(prep["prep_id"])
        assert (a["source"], a["who"]) == ("standing-rule", "ascender")
        quote = json.loads(a["owner_quote"])
        assert quote["rule_event"] == on["event_id"] and quote["rule_by"] == "Robin Owner"
        assert quote["step"] == "launch" and quote["facts"]["capability"] == "blis"
        with pytest.raises(A.ApprovalError, match="already approved"):
            A.approve_under_rule(st, prep["prep_id"], workspace=w.ws, estimate_text=UNDER)
    finally:
        st.close()
    (row,) = calls.approvals(w.study())
    assert row["rule_event"] == on["event_id"] and row["rule_by"] == "Robin Owner"
    assert row["rule_on_at"] == on["at"] and "under the cost limit" in row["rule_why"]


def test_the_runtime_approves_one_run_per_study_under_the_rule(world):
    """A study is one finding's. Once the rule approved a run in it, a second
    preparation is refused under the rule (ascender/standing_rule.py, "One
    run per finding"), whatever the caller says; the owner's go still works."""
    w = world
    _opened(w)
    first, second = w.prepared(cost=UNDER), w.prepared(cost=UNDER)
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    _limit(w, {"hours": 1, "dollars": 5})
    st = _store(w)
    try:
        A.approve_under_rule(st, first["prep_id"], workspace=w.ws, estimate_text=UNDER)
        with pytest.raises(A.ApprovalError, match="already approved 1 simulator run"):
            A.approve_under_rule(st, second["prep_id"], workspace=w.ws, estimate_text=UNDER)
        assert st.get_approval(second["prep_id"]) is None
    finally:
        st.close()
    calls.approve_launch(w.study(), second["prep_id"], source="chat",
                         code=second["short_code"],
                         quote=f"go {second['prep_id']} {second['short_code']}", who="Avery",
                         env={})
    assert sorted(r["source"] for r in calls.approvals(w.study())) == ["chat", "standing-rule"]


def test_status_carries_the_spend_the_last_collect_reported(world):
    """The runtime's status of a finished run says the spend its newest
    collect reported (Ascender's cost record reads it), and None when it was
    never collected. A running one has no spend key."""
    from ascender.investigation.runtime import recovery
    w = world
    _opened(w)
    prep = w.prepared(cost=UNDER)
    calls.approve_launch(w.study(), prep["prep_id"], source="chat", code=prep["short_code"],
                         quote=f"go {prep['prep_id']} {prep['short_code']}", who="Avery",
                         env={})
    from ascender.seams import approvals as approvals_mod
    inv = approvals_mod.local(w.ws, w.tools()).launch(w.study(), prep["prep_id"])["inv_id"]
    assert w.wait_done(w.study(), inv)["terminal"]
    st = _store(w)
    try:
        assert recovery.view(st, inv)["spend"] is None
        st.invocation_event(inv, "collect:result", {"collection": {"spend": {
            "reported_usd": 0.5, "completeness": "partial", "source": "test"}}})
        st.invocation_event(inv, "collect:result", {"collection": {"spend": {
            "reported_usd": 0.75, "completeness": "partial", "source": "test"}}})
        assert recovery.view(st, inv)["spend"]["reported_usd"] == 0.75
    finally:
        st.close()


def test_an_owners_launch_approval_names_no_rule_event(world):
    w = world
    _opened(w)
    prep = w.prepared(cost=UNDER)
    calls.approve_launch(w.study(), prep["prep_id"], source="chat", code=prep["short_code"],
                         quote=f"go {prep['prep_id']} {prep['short_code']}", who="Avery",
                         env={})
    (row,) = calls.approvals(w.study())
    assert row["source"] == "chat"
    assert (row["rule_event"], row["rule_by"], row["rule_on_at"], row["rule_why"]) == \
        (None, None, None, None)


# --------------------------------------------------------------------------- #
# A plan or a draft under the rule: the go record
# --------------------------------------------------------------------------- #


def _draft(w):
    d = w.study() / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps({"answer": "x", "case": w.case_id}))
    return d / "answer.json"


def _use(w, kind, subject, **kw):
    return goes.use_rule(w.study(), kind=kind, subject=subject, case_id=w.case_id,
                         action=f"{kind} of {w.case_id}", workspace=w.ws,
                         runs_root=w.ws / "runs", **kw)


def test_use_rule_needs_the_rule_on_and_only_a_plan_or_a_draft(world):
    w = world
    sp = _opened(w)
    draft = _draft(w)
    with pytest.raises(goes.GoError, match="standing rule is off"):
        _use(w, "draft", draft)
    assert goes.list_used(sp) == []
    on = SR.turn_on(w.ws, who="Robin Owner", environ={})["event"]
    for kind in ("issue", "rung3", "launch"):
        with pytest.raises(goes.GoError, match="needs the owner's go"):
            _use(w, kind, draft)
    row = _use(w, "draft", draft)
    assert (row["source"], row["who"], row["kind"]) == ("standing-rule", "ascender", "draft")
    assert row["rule_event"] == on["event_id"] and row["rule_on_at"] == on["at"]
    with pytest.raises(goes.GoError, match="already used"):
        _use(w, "draft", draft)
    (listed,) = goes.list_used(sp)
    assert listed["go_id"] == row["go_id"] and listed["why"]


def test_require_takes_a_rule_row_only_while_the_rule_stood(world):
    w = world
    sp = _opened(w)
    draft = _draft(w)
    SR.turn_on(w.ws, who="Robin Owner", environ={}, at="2020-01-01T00:00:00Z")
    row = _use(w, "draft", draft)
    with _config.workspace(w.ws):
        proof = goes.require(sp, kind="draft", file=FA.SS.DRAFT, go_id=row["go_id"])
    assert proof["source"] == "standing-rule" and proof["who"] == "ascender"
    assert proof["rule_event"] == row["rule_event"] and proof["legacy"] is False
    assert "standing rule" in proof["note"]
    # A rule row is never proof of an owner's go of another kind.
    with _config.workspace(w.ws), pytest.raises(goes.GoError):
        goes.require(sp, kind="rung3", file=FA.SS.DRAFT)
    # Turned off after its time: it still stood. Turned off before: refused.
    SR.turn_off(w.ws, who="Robin Owner", environ={}, at="2099-01-01T00:00:00Z")
    with _config.workspace(w.ws):
        assert goes.require(sp, kind="draft", file=FA.SS.DRAFT)["go_id"] == row["go_id"]
    SR.turn_on(w.ws, who="Robin Owner", environ={}, at="2020-01-02T00:00:00Z")
    assert SR.turn_off(w.ws, who="Robin Owner", environ={},
                       at="2020-06-01T00:00:00Z")["state"] == "off"
    with _config.workspace(w.ws), pytest.raises(goes.GoError, match="turned off"):
        goes.require(sp, kind="draft", file=FA.SS.DRAFT, go_id=row["go_id"])
    # finalize_answer copies nothing on it.
    with _config.workspace(w.ws), pytest.raises(FA.Refused, match="turned off"):
        FA.finalize(sp, go_id=row["go_id"])
    assert not (sp / FA.SS.FINAL).exists()


def test_require_refuses_a_rule_row_when_the_workspace_cant_be_told(world, monkeypatch):
    w = world
    sp = _opened(w)
    draft = _draft(w)
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    row = _use(w, "draft", draft)

    def nowhere():
        raise _config.ConfigError("no workspace in this test")
    monkeypatch.setattr(_config, "runs_root", nowhere)
    monkeypatch.setattr(goes, "db_path", lambda study: w.ws / "runs" / "x")
    with pytest.raises(goes.GoError):
        goes.require(sp, kind="draft", file=FA.SS.DRAFT, go_id=row["go_id"])


def test_a_changed_draft_has_no_rule_approval(world):
    w = world
    sp = _opened(w)
    draft = _draft(w)
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    _use(w, "draft", draft)
    draft.write_text(json.dumps({"answer": "changed after its approval"}))
    with _config.workspace(w.ws), pytest.raises(goes.GoError, match="no draft go"):
        goes.require(sp, kind="draft", file=FA.SS.DRAFT)


def test_the_case_event_log_is_not_where_used_once_is_decided(world):
    """The row decides: an approval under the rule recorded in one study is
    found from another case's study (every DB in runs/ is read)."""
    w = world
    _opened(w)
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    plan = w.write_plan()
    row = _use(w, "plan", plan)
    key = goes.rule_key("plan", row["subject_digest"], w.case_id)
    other = w.add_case("p1-20261121-z")
    stages.open_case(w.ws, other, by="t", tools=w.tools())
    sp2 = w.ws / store.LocalWorkQueue(w.ws).get(other)["studies"][0]["path"]
    found = goes.used(sp2, key, runs_root=w.ws / "runs")
    assert found is not None and found["go_id"] == row["go_id"]
