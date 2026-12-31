"""Know what is routine, with the rule off (issue #148, part 2).

The standing rule's checks stop at once when the rule is off. Their
conditions are now also worked out on their own, as a Reading, so the map
can tell which inbox items are routine and which condition failed. A
Reading is never an approval: with the rule off, nothing is approved by
anyone but the owner. Each open item gets its to-do list, and whether it is
routine, with the condition that failed if not.

Made-up workspaces in temp folders only; nothing here reads a real workspace.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import guide, inbox, knowledge, ledger, standing_rule as sr
from ascender.cases import stages, staleness, store
from ascender.changes import pause_look
from test_phase5_stale import D2, _case, ws  # noqa: F401  (fixture)
from test_stale_recommend import CID, _paused, _recommend, _rule_on

YES, NO, NK, NC = sr.YES, sr.NO, sr.NOT_KNOWN, sr.NOT_CHECKED
COMP = [{"by": "component", "fingerprint": "c1", "title": "a made-up change"}]


def _refs(doc):
    for f in list(doc["findings"]) + list(doc["done"]):
        for s in f["steps"]:
            yield from s["waits"]
    yield from doc["other"]


def _ref(doc, iid):
    [r] = [r for r in _refs(doc) if r["item_id"] == iid]
    return r


# --------------------------------------------------------------------------- #
# The lists: every kind has one (the table in "Which question goes where")
# --------------------------------------------------------------------------- #

TABLE = {
    "fix-here": {"setup"},
    "costly": {"launch-approval", "rung3-approval", "issue-approval", "cluster-change"},
    "only-you": {"blind-spot", "rung3-results", "traffic-stop", "epp-rollout",
                 "goal-not-known", "hand-score", "code-review"},
    "either-way": {"staleness", "try-again", "change-recheck", "follow-up", "draft-approval",
                   "grouping-unsure", "which-case", "merge-offer", "due", "no-effect"},
    "daily-checks": {"metric-change", "rule-change", "rule-promotion", "early-refit",
                     "objective-change", "pool-change", "rule-approval", "baselines-update",
                     "checks-review", "rule-lint", "waste-goal",
                     "pool-onboarding"},
    "handoffs": {"handoff"},
}


def test_every_kind_has_a_list():
    # A new kind fails here until someone places it.
    assert set(guide.KIND_LIST) == set(inbox.KINDS)
    assert set(guide.KIND_LIST.values()) <= set(guide.LISTS)
    assert list(guide.LISTS.values()) == [
        "Fix on this machine", "Costs money, or can't be undone", "Only you know this",
        "A finding could go either way", "How daily checks work", "Routine approvals",
        "Hand-offs", "Steps that need a chat"]
    for name, kinds in TABLE.items():
        assert {k for k, v in guide.KIND_LIST.items() if v == name} - \
            {"plan-approval", "fact-approval"} == kinds, name
    # Not routine: a staleness is "either way", a fact "how daily checks work".
    assert guide.KIND_LIST["staleness"] == "either-way"
    assert guide.KIND_LIST["fact-approval"] == "daily-checks"
    assert set(guide.ROUTINE_KINDS) == {"plan-approval", "staleness", "fact-approval"}
    assert set(guide.ROUTINE_STEP.values()) <= set(sr.LIST)
    assert guide.NEEDS_CHAT_STATE in guide.STATES
    assert guide.PLAN_SENT_BACK == stages.SENT_BACK["plan"]


@pytest.mark.parametrize("kind", sorted(set(inbox.KINDS) - set(guide.ROUTINE_KINDS)))
def test_every_other_kind_is_never_routine(tmp_path, kind):
    it = {"item_id": "x", "kind": kind, "case_id": "oak-1"}
    r = guide.routine(tmp_path, it, None, rule_why=lambda s: "")
    assert r["routine"] is False and r["list"] == guide.KIND_LIST[kind]
    assert r["failed"]["result"] == NO and r["why"].startswith("Not routine:")


@pytest.mark.parametrize("kind", ["rule-approval", "baselines-update", "draft-approval"])
def test_a_change_to_what_ascender_warns_about_and_a_draft_answer_are_never_routine(
        tmp_path, kind):
    r = guide.routine(tmp_path, {"item_id": "x", "kind": kind}, {"case_id": "c"},
                      rule_why=lambda s: "")
    assert not r["routine"] and r["failed"]["detail"] == guide.NEVER_ROUTINE[kind]
    if kind != "draft-approval":
        assert "owner, 2026-12-16" in r["why"]


# --------------------------------------------------------------------------- #
# The reading: the conditions alone, never an approval
# --------------------------------------------------------------------------- #


def _passing_stale():
    return dict(recommended="keep-going", hits=COMP, seen=[True, True], day=D2)


def test_a_reading_is_not_a_grant_and_cant_be_used_as_one(ws):
    r = sr.read_stale_keep_going(**_passing_stale())
    assert r.passed and r.failed() is None and [c.result for c in r.checks] == [YES] * 3
    assert not isinstance(r, sr.Grant)
    for name in ("ok", "record", "rule_event", "rule_by", "rule_on_at", "gate", "text"):
        with pytest.raises(AttributeError, match="not an approval"):
            getattr(r, name)
    with pytest.raises(AttributeError):
        r.nothing_like_this
    # Where a Grant is expected, a reading is refused.
    with pytest.raises(AttributeError, match="not an approval"):
        sr.Grant.record(r)
    with pytest.raises(sr.RuleError, match="only under the rule's own yes"):
        sr._grant_of(r, r)
    off = sr.covers(ws, sr.STALE_KEEP_GOING)
    assert not off.ok
    with pytest.raises(sr.RuleError):
        sr._grant_of(off, r)                  # the rule off: no approval from it
    # It is plain data, and can be copied.
    assert copy.deepcopy(r) == r
    doc = r.explain(rule_why="the standing rule is off")
    assert doc["schema"] == sr.READING_SCHEMA and "ok" not in doc and "rule_event" not in doc


def test_with_the_rule_off_nothing_is_approved_whatever_the_conditions_say(ws):
    assert sr.read_stale_keep_going(**_passing_stale()).passed
    g = sr.check_stale_keep_going(ws, **_passing_stale())
    assert (g.ok, g.gate, g.checks) == (False, sr.OFF_GATE, ())
    with pytest.raises(sr.RuleError):
        g.record()


def test_with_the_rule_on_a_check_is_its_reading_under_the_rules_yes(ws):
    _rule_on(ws, only=None)
    cases = [
        _passing_stale(),
        dict(recommended="keep-going", hits=COMP, seen=[True, None], day=D2),
        dict(recommended="close-resolved", hits=COMP, seen=[True], day=D2),
    ]
    for kw in cases:
        g = sr.check_stale_keep_going(ws, **kw)
        r = sr.read_stale_keep_going(**kw)
        assert (g.ok, g.why, tuple(g.checks)) == (r.passed, r.why, tuple(r.checks))
        assert g.gate == (None if g.ok else sr.CHECK)
        if g.ok:
            assert g.record()["rule_by"] == "Avery"
    sweep = dict(name="x", draft_sha256="s", pools=["oak"], stored_days=[D2],
                 replays={"oak": {"sha256": "s", "complete": True, "days": [D2]}})
    g, r = sr.check_sweep_rule(ws, **sweep), sr.read_sweep_rule(**sweep)
    assert g.ok and r.passed and (g.why, dict(g.facts)) == (r.why, dict(r.facts))
    g = sr.check_launch(ws, capability="blis", estimate_text="1 h", runs_before=0)
    r = sr.read_launch(ws, capability="blis", estimate_text="1 h", runs_before=0)
    assert (g.ok, g.why, tuple(g.checks)) == (r.passed, r.why, tuple(r.checks)) \
        == (False, g.why, tuple(r.checks))          # no cost limit set: check 3 says no


def test_why_this_asks_you_names_the_condition_that_failed_with_the_rule_off():
    r = sr.read_stale_keep_going(recommended="keep-going", hits=COMP, seen=[True, False],
                                 day=D2)
    lines = sr.why_lines(r.explain(rule_why="the standing rule is off (never turned on)"),
                         markdown=False)
    assert lines[0].startswith("Why this asks you. The standing rule is off (never turned "
                               "on). Even with the rule on for this step")
    assert "3. Every one of its warning signs still shows on the newest day: no" in lines[3]
    assert lines[-1].startswith("Check 3 failed, so it would ask you even with the rule on.")
    nk = sr.read_stale_keep_going(recommended="keep-going", hits=COMP, seen=[None], day=D2)
    assert sr.why_lines(nk.explain())[-1].startswith("Check 3 can't be told")
    # Nothing failed: the rule is the only reason, and nothing new is shown.
    assert sr.why_lines(sr.read_stale_keep_going(**_passing_stale()).explain()) == []
    assert sr.why_parts({"schema": sr.READING_SCHEMA, "passed": False, "checks": []}) is None


# --------------------------------------------------------------------------- #
# A paused finding: routine when keep-going is suggested and every check passes
# --------------------------------------------------------------------------- #


def _stale_ref(ws):
    return _ref(guide.build_map(ws), _case(ws, CID)["stale"]["item_id"])


def test_a_paused_finding_is_routine_with_the_rule_off_and_still_waits_for_you(ws):
    _paused(ws)
    res = _recommend(ws)
    assert res["state"] == "recommended"
    r = _stale_ref(ws)["routine"]
    assert r["routine"] and _stale_ref(ws)["list"] == "routine"
    assert r["suggests"] == "keep-going" and r["failed"] is None and r["own_checks"]
    assert [c["result"] for c in r["conditions"]] == [YES] * 3
    assert [c["result"] for c in r["checks"]] == [YES] * 3
    assert r["why"].startswith("Routine:")
    # Nothing was approved: the finding is still paused, its item still open.
    c = _case(ws, CID)
    assert c["waiting"] == store.PAUSED_STALE and c["stale"]["choice"] is None
    assert inbox.status(ws, {"item_id": c["stale"]["item_id"]}) == "open"
    saved = c["stale"]["recommendation"]
    assert saved["changes"] and saved["reading"]["passed"] is True
    assert sr.why_lines(saved["reading"]) == []          # nothing failed: nothing new shown


def test_a_flag_gone_is_not_routine_and_says_which_check_failed(ws):
    _paused(ws, seen=False)
    _recommend(ws)
    c = _case(ws, CID)
    ref = _stale_ref(ws)
    r = ref["routine"]
    assert not r["routine"] and ref["list"] == "either-way"
    assert r["failed"]["n"] == 3 and r["failed"]["result"] == NO
    assert "check 3" in r["failed"]["detail"]
    assert any(x.startswith("Check 3 failed") for x in r["why_lines"])
    # The item and the map's recommendation say which condition failed.
    text = Path(inbox.find_item(ws, c["stale"]["item_id"])["path"]).read_text()
    assert "**Why this asks you.** The standing rule is off" in text and "Check 3 failed" in text
    rec = guide.stale_recommendation(c)
    assert rec["why_asks"]["schema"] == sr.READING_SCHEMA
    assert rec["why_lines"][-1].startswith("Check 3 failed")


def test_not_known_counts_as_no(ws):
    from test_phase5_stale import _run, _world
    _world(ws)
    _run(ws)
    _recommend(ws)                             # no flags file for the newest day
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and r["failed"]["result"] == NK


def test_a_missing_suggestion_is_never_routine(ws):
    _paused(ws)
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and r["failed"]["n"] == 1
    assert "has not suggested" in r["failed"]["detail"]


@pytest.mark.parametrize("choice, n", [("re-baseline", 3), ("close-resolved", 2)])
def test_another_suggestion_is_not_routine(ws, choice, n):
    _paused(ws)
    _recommend(ws)
    _recommend(ws, choice=choice, because="looked again")     # the suggestion changed
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and r["failed"]["n"] == n and r["suggests"] == choice


def _edit_pause(ws, fn):
    q = store.LocalWorkQueue(ws)
    c = q.get(CID)
    fn(c["stale"])
    q.save(c)


def test_a_change_since_ascender_looked_is_not_routine(ws):
    _paused(ws)
    _recommend(ws)
    _edit_pause(ws, lambda s: s["checks"][0]["changes"].append(
        {"by": "component", "fingerprint": "made-up-later-change"}))
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and r["failed"]["n"] == 1 and "after Ascender looked" in \
        r["failed"]["detail"]


def test_a_suggestion_for_another_item_or_with_no_changes_kept_is_not_routine(ws):
    _paused(ws)
    _recommend(ws)
    _edit_pause(ws, lambda s: s["recommendation"].pop("changes"))
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and r["failed"]["result"] == NK
    _edit_pause(ws, lambda s: s["recommendation"].update(item_id="made-up-other-item"))
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and "made-up-other-item" in r["failed"]["detail"]


def test_a_staleness_item_that_is_not_the_pauses_own_is_not_routine(ws):
    _paused(ws)
    _recommend(ws)
    c = _case(ws, CID)
    it = dict(inbox.find_item(ws, c["stale"]["item_id"]), item_id="made-up-item")
    r = guide.routine(ws, it, c)
    assert not r["routine"] and "not the question" in r["failed"]["detail"]
    assert not guide.routine(ws, it, None)["routine"]
    # One whose offered choices do not hold the suggestion is not routine either.
    it = dict(inbox.find_item(ws, c["stale"]["item_id"]), choices=["close-resolved"])
    assert "does not offer" in guide.routine(ws, it, c)["failed"]["detail"]


def test_with_the_rule_on_the_keep_going_is_ascenders_as_before(ws):
    _paused(ws)
    _rule_on(ws)
    assert _recommend(ws)["state"] == "kept-going"
    assert pause_look.keep_going_reading(ws, _case(ws, CID)) is None   # not paused now


def test_with_the_rule_on_a_failed_check_is_not_said_as_if_the_rule_were_off(ws):
    _paused(ws, seen=False)
    _rule_on(ws)
    _recommend(ws)                             # the rule's check says no: it asks you
    r = _stale_ref(ws)["routine"]
    assert not r["routine"] and r["failed"]["n"] == 3
    text = " ".join(r["why_lines"])
    assert "even with the rule on" not in text.lower() and " would " not in text
    assert "Your standing rule lets Ascender go on with a paused finding" in text
    assert r["why_lines"][-1].startswith("Check 3 failed, so it asks you.")


def test_a_reading_with_no_rule_reason_is_said_as_the_rules_own_refusal():
    r = sr.read_stale_keep_going(recommended="keep-going", hits=COMP, seen=[True, False],
                                 day=D2)
    lines = sr.why_lines(r.explain(), markdown=False)
    assert lines[0].startswith("Why this asks you. Your standing rule lets Ascender")
    assert lines[-1].startswith("Check 3 failed, so it asks you.")
    nk = sr.read_stale_keep_going(recommended="keep-going", hits=COMP, seen=[None], day=D2)
    assert sr.why_lines(nk.explain(rule_why="the standing rule is off"))[-1].startswith(
        "Check 3 can't be told, so it would ask you even with the rule on.")


# --------------------------------------------------------------------------- #
# A finding's own decision fact
# --------------------------------------------------------------------------- #

FACT_CLUSTER = """cluster_id: c1
pools:
  - id: p1
    namespace: ns1
    inference_pool: p1-pool
epps:
  - {name: p1-epp, pool: p1, role: active, since: null}
"""
FCID = "p1-20261124-x"


@pytest.fixture
def fws(tmp_path, monkeypatch):
    from ascender import unattended
    monkeypatch.delenv(unattended.ENV, raising=False)
    w = tmp_path / "fws"
    w.mkdir()
    (w / "cluster.yaml").write_text(FACT_CLUSTER)
    return w


def _fact_case(ws):
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=FCID, cluster_id="c1", pool_id="p1", namespace="ns1",
                       title="Slow first replies", cause_label="x",
                       baseline={"snapshot_id": "2026-11-21"},
                       goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                       opened_by="test", opened_from="signals")
    c["signals"] = [{"fingerprint": "sig-0", "key": {"component": "epp", "rule": "r"},
                     "source": "rule_pack"}]
    q.save(c)
    return q.get(FCID)


def _verdict(ws, reason="the picker skips pod 0"):
    doc = {"case_id": FCID, "cluster_id": "c1", "pool_id": "p1", "level": "project-bug",
           "goes_to": "llm-d", "reason": reason, "missing": [], "workaround": False,
           "evidence_links": [], "conditions": {}}
    p = store.case_dir(ws, FCID) / "verdict.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc, hashlib.sha256(p.read_bytes()).hexdigest()


def _decision(ws, *, vsha=None):
    case = _fact_case(ws)
    doc, real = _verdict(ws)
    return knowledge.draft_decision(ws, case, doc, by="case-agent", verdict_sha256=vsha or real)


def test_a_findings_own_decision_fact_is_routine_with_the_rule_off(fws):
    res = _decision(fws)
    ref = _ref(guide.build_map(fws), res["item"])
    r = ref["routine"]
    assert r["routine"] and ref["list"] == "routine" and r["suggests"] == "approve"
    assert [c["result"] for c in r["checks"]] == [YES] * 4
    # Nothing was approved: the fact is still a draft, and its item open.
    text = (fws / res["path"]).read_text()
    assert "state: draft" in text and inbox.status(fws, {"item_id": res["item"]}) == "open"
    assert [e for e in ledger.read(ledger.workspace_events(fws))
            if e["kind"] == "fact-approved"] == []


def test_a_fact_whose_verdict_changed_is_not_routine(fws):
    res = _decision(fws)
    _verdict(fws, reason="a made-up other reason")
    ref = _ref(guide.build_map(fws), res["item"])
    assert not ref["routine"]["routine"] and ref["list"] == "daily-checks"
    assert ref["routine"]["failed"]["n"] == 3 and "check 4" in ref["routine"]["failed"]["detail"]


def test_a_fact_that_does_not_restate_its_verdict_says_so_on_its_item(fws):
    res = _decision(fws, vsha="0" * 64)
    text = Path(inbox.find_item(fws, res["item"])["path"]).read_text()
    assert "**Why this asks you.** The standing rule is off" in text
    assert "Check 4 failed" in text
    assert res["why_asks"]["gate"] == sr.OFF_GATE       # the rule's own answer, as before


def test_a_fact_changed_since_it_was_drafted_is_not_routine(fws):
    res = _decision(fws)
    p = fws / res["path"]
    p.write_text(p.read_text() + "\nA made-up line.\n")
    r = _ref(guide.build_map(fws), res["item"])["routine"]
    assert not r["routine"] and r["failed"]["n"] == 1 and "changed" in r["failed"]["detail"]


def test_a_fact_with_no_draft_recorded_is_not_routine(fws):
    res = _decision(fws)
    ev = ledger.workspace_events(fws)
    rows = [e for e in ledger.read(ev) if e["kind"] != "fact-drafted"]
    ev.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in rows))
    r = _ref(guide.build_map(fws), res["item"])["routine"]
    assert not r["routine"] and "not recorded" in r["failed"]["detail"]


def test_the_card_of_facts_with_no_finding_is_never_routine(fws):
    _fact_case(fws)
    res = knowledge.draft(fws, slug="made-up-fact", folder="cluster",
                          title="A made-up fact", type_="observation", body="It holds.",
                          source="the weekly sweep", author="sweep-agent", by="sweep-agent",
                          tags=["epp"])
    doc = guide.build_map(fws)
    [ref] = [r for r in doc["other"] if r["item_id"] == res["item"]]
    assert ref["batch"] == guide.FACT_BATCH and ref["list"] == "daily-checks"
    assert not ref["routine"]["routine"] and "one card" in ref["routine"]["why"]
    # Asked directly, the same.
    it = inbox.find_item(fws, res["item"])
    assert not guide.routine(fws, it, None)["routine"]


def test_a_fact_item_that_names_no_draft_is_not_known(fws):
    it = {"item_id": "x", "kind": "fact-approval", "case_id": FCID, "refs": [],
          "path": str(fws / "nothing.md")}
    (fws / "nothing.md").write_text("---\n---\nno draft here\n")
    r = guide.routine(fws, it, _fact_case(fws))
    assert not r["routine"] and r["failed"]["result"] == NK
