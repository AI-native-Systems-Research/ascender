"""Rule drafts: the checks and edge paths the Phase 8 tests do not reach.

`ascender/rules/drafts.py` takes a cluster rule from draft to approved.
tests/test_phase8_rule_drafts.py runs the whole way through on a built
workspace. These tests check what is refused, and the replay paths that need
a day with no saved reply, on the made-up workspace from
tests/made_up_cluster.py. The replay itself (`replay.replay`, and
`promlocal.replay_local` for --local) is faked: these tests are about what
drafts.py does with its result, not about the replay. Offline.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
from ascender import inbox, ledger, standing_rule as SR, unattended
from ascender.rules import drafts, promlocal
from detectors.core import facts, scope

POOL = "alpha"
DAY1, DAY2 = "2026-11-17", "2026-11-18"
NAME = "made-up-draft"
RULE_ID = "made-up-preemptions-any"
FIT = {"state": "on", "why": "a made-up draft: any preemption is worth a look",
       "threshold_source": "hand_picked", "threshold_note": "any preemption",
       "levels": {"warn_above": 0}}


def _pack_rule(rule_id):
    for f in sorted(drafts.rp.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == rule_id:
                return r
    raise KeyError(rule_id)


def _rule(**over):
    r = dict(_pack_rule("preemptions"), id=RULE_ID,
             title="Any preemption (a made-up cluster rule)", tags=["waste", "made-up"])
    r.pop("requires", None)
    r.update(over)
    return r


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH", unattended.ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    w = tmp_path / "ws"
    mu.write_workspace(w)
    return w


def _store(ws, *days):
    for day in days:
        p = ws / "snapshots" / day / "replies" / "replies.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")


def _fake_replay(monkeypatch, *, ran=True, not_recorded=(), calls=None):
    """replay.replay stand-in: writes replay.json for the days stored now."""
    def replay(ws, pid, *, scratch, rules, fitted, say):
        if calls is not None:
            calls.append(pid)
        days = drafts.discover.stored_days(ws, need="replies/replies.jsonl")
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "replay.json").write_text(json.dumps({
            "days": days, "by_day": [{"day": d, "ran": ran} for d in days],
            "summary": {RULE_ID: {"fired_on": [], "differs_from_record_on": [],
                                  "reply_not_recorded_on": list(not_recorded)}}}))
    monkeypatch.setattr(drafts.rp, "replay", replay)


def _draft(ws, **over):
    return drafts.write(ws, NAME, rules=[_rule(**over)], fits={POOL: {RULE_ID: FIT}})


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _raw(ws, rules_text=None, fitted_text=None):
    """A draft folder written by hand, as an agent might get it wrong."""
    d = drafts.folder(ws, NAME)
    (d / "rules").mkdir(parents=True, exist_ok=True)
    if rules_text is not None:
        (d / "rules" / "r.yaml").write_text(rules_text)
    if fitted_text is not None:
        (d / "fitted.yaml").write_text(fitted_text)
    return d


def _fitted(pools):
    return yaml.safe_dump({"schema": facts.FITTED_SCHEMA, "pools": pools})


# --------------------------------------------------------------------------- #
# load: a draft that can't be read is refused, with what is wrong
# --------------------------------------------------------------------------- #


def test_load_refuses_a_missing_folder_or_one_with_no_rule_file(ws):
    with pytest.raises(drafts.DraftError, match="no draft folder"):
        drafts.load(ws, NAME)
    _raw(ws)
    with pytest.raises(drafts.DraftError, match="holds no rule file"):
        drafts.load(ws, NAME)


@pytest.mark.parametrize("rules_text, match", [
    ("id: x\n", "a rule file is a YAML list of rules"),
    ("- [not, a, rule]\n", "a rule file is a YAML list of rules"),
    ("- {title: no id}\n", "every draft rule needs an id"),
    ("- {id: a}\n- {id: a}\n", "no id twice"),
])
def test_load_refuses_rule_files_that_are_not_a_list_of_rules_with_ids(ws, rules_text, match):
    _raw(ws, rules_text=rules_text, fitted_text=_fitted({POOL: {"rules": {}}}))
    with pytest.raises(drafts.DraftError, match=match):
        drafts.load(ws, NAME)


def test_load_refuses_a_draft_with_no_fit_and_its_sha_covers_the_rules_alone(ws):
    rtext = yaml.safe_dump([_rule()])
    d = _raw(ws, rules_text=rtext)
    with pytest.raises(drafts.DraftError, match="fitted.yaml is missing"):
        drafts.load(ws, NAME)
    alone = drafts.sha(d)
    (d / "fitted.yaml").write_text(_fitted({POOL: {"rules": {RULE_ID: FIT}}}))
    assert drafts.sha(d) != alone           # the fit is part of what is approved


@pytest.mark.parametrize("fitted_text", [
    "- a list\n",
    yaml.safe_dump({"schema": "fitted/1"}),
    yaml.safe_dump({"schema": "fitted/1", "pools": {}}),
])
def test_load_refuses_a_fit_with_no_pool(ws, fitted_text):
    _raw(ws, rules_text=yaml.safe_dump([_rule()]), fitted_text=fitted_text)
    with pytest.raises(drafts.DraftError, match="fitted/1 with at least one pool"):
        drafts.load(ws, NAME)


def test_load_names_every_problem_of_each_pool(ws):
    other = dict(_rule(), id="made-up-second")
    _raw(ws, rules_text=yaml.safe_dump([_rule(), other]),
         fitted_text=_fitted({POOL: {"rules": {RULE_ID: FIT}, "levels": {}}}))
    with pytest.raises(drafts.DraftError) as exc:
        drafts.load(ws, NAME)
    msg = str(exc.value)
    assert f"pools.{POOL}: a rule draft sets only rules, not levels" in msg
    assert f"pools.{POOL} has no fit for made-up-second" in msg


def test_load_refuses_a_fit_the_rule_pack_would_not_read(ws):
    _raw(ws, rules_text=yaml.safe_dump([_rule()]),
         fitted_text=yaml.safe_dump({"schema": "fitted/0",
                                     "pools": {POOL: {"rules": {RULE_ID: FIT}}}}))
    with pytest.raises(drafts.DraftError, match="schema must be"):
        drafts.load(ws, NAME)


def test_load_refuses_a_rule_id_another_approved_file_has(ws):
    approved = ws / facts.APPROVED_RULES_DIR / "older.yaml"
    approved.parent.mkdir(parents=True)
    approved.write_text(yaml.safe_dump([_rule()]))
    _draft(ws)
    with pytest.raises(drafts.DraftError,
                       match=f"{RULE_ID} is already approved in rules/approved/older.yaml"):
        drafts.load(ws, NAME)


# --------------------------------------------------------------------------- #
# propose: the replay, its gaps, and --local
# --------------------------------------------------------------------------- #


def test_a_replay_that_stopped_half_way_is_run_again(ws, monkeypatch):
    _store(ws, DAY1)
    calls = []
    _fake_replay(monkeypatch, calls=calls)
    d = _draft(ws)
    saved = ws / drafts.REPLAY_ROOT / f"{NAME}-{POOL}-{d['sha256'][:12]}" / "saved"
    saved.mkdir(parents=True)
    (saved / "left-over").write_text("half a run")
    res = drafts.propose(ws, NAME, by="agent-x")
    assert calls == [POOL] and not (saved / "left-over").exists()
    assert res["complete"] and res["replays"][POOL]["days"] == [DAY1]


def test_no_stored_day_is_a_gap_with_the_real_replay(ws):
    _draft(ws)
    res = drafts.propose(ws, NAME, by="agent-x")
    assert not res["complete"]
    assert res["replays"][POOL]["gaps"] == ["no stored day has saved replies"]


def test_no_stored_day_and_a_day_the_pack_did_not_run_are_gaps(ws, monkeypatch):
    _fake_replay(monkeypatch)
    _draft(ws)
    res = drafts.propose(ws, NAME, by="agent-x")
    assert not res["complete"]
    assert res["replays"][POOL]["gaps"] == ["no stored day has saved replies"]
    text = Path(inbox.find_item(ws, res["item"])["path"]).read_text()
    assert "0 stored day(s):" in text and "NOT COMPLETE: no stored day" in text

    _store(ws, DAY1)
    _fake_replay(monkeypatch, ran=False)
    res = drafts.propose(ws, NAME, by="agent-x")
    assert res["replays"][POOL]["gaps"] == [f"the rule pack wrote no output on {DAY1}"]
    assert res["replays"][POOL]["saved_replies"]["did_not_run_on"] == [DAY1]


def _fake_local(monkeypatch, *, ran_on, calls):
    def replay_local(ws, pid, *, scratch, rules, fitted, days, say):
        calls.append(list(days))
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "replay-local.json").write_text(json.dumps({
            "days": list(days), "by_day": [{"day": d, "ran": d in ran_on} for d in days],
            "summary": {RULE_ID: {"fired_on": [d for d in days if d in ran_on]}},
            "check_summary": {"exact": {"asked": 4, "same": 3}},
            "metrics_with_no_raw_data": []}))
    monkeypatch.setattr(promlocal, "replay_local", replay_local)


def test_local_fills_the_days_no_reply_was_saved_and_its_firings_count(ws, monkeypatch):
    _store(ws, DAY1, DAY2)
    _fake_replay(monkeypatch, not_recorded=[DAY2])
    calls = []
    _fake_local(monkeypatch, ran_on=[DAY2], calls=calls)
    d = _draft(ws)
    lroot = ws / drafts.REPLAY_ROOT / f"{NAME}-{POOL}-{d['sha256'][:12]}" / "local"
    lroot.mkdir(parents=True)
    (lroot / "left-over").write_text("half a run")      # a local run that stopped half way

    res = drafts.propose(ws, NAME, by="agent-x", local=True)
    r = res["replays"][POOL]
    assert calls == [[DAY2]] and not (lroot / "left-over").exists()
    assert r["complete"] and r["gaps"] == []
    assert r["local"]["did_not_run_on"] == [] and r["local"]["days"] == [DAY2]
    assert drafts._fired(r, RULE_ID) == ([DAY2], [])
    text = Path(inbox.find_item(ws, res["item"])["path"]).read_text()
    assert "the local Prometheus answered 3 of 4 saved counter questions the same" in text
    # Safe twice: the local replay is reused.
    drafts.propose(ws, NAME, by="agent-x", local=True)
    assert calls == [[DAY2]]


def test_a_day_local_could_not_run_is_still_a_gap(ws, monkeypatch):
    _store(ws, DAY1, DAY2)
    _fake_replay(monkeypatch, not_recorded=[DAY1, DAY2])
    _fake_local(monkeypatch, ran_on=[DAY2], calls=[])
    _draft(ws)
    r = drafts.propose(ws, NAME, by="agent-x", local=True)["replays"][POOL]
    assert not r["complete"]
    assert r["gaps"] == [f"a question was never saved on {DAY1}: propose again with --local "
                         "(the local Prometheus loaded with the stored raw data)"]


# --------------------------------------------------------------------------- #
# Under the standing rule
# --------------------------------------------------------------------------- #


def test_a_replay_file_that_is_not_json_is_no_replay_to_the_rule(ws, monkeypatch):
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    _draft(ws)
    drafts.propose(ws, NAME, by="agent-x")
    SR.turn_on(ws, who="Avery", environ={})
    dr = drafts.load(ws, NAME)
    (dr["folder"] / "replay" / f"{POOL}.json").write_text("{not json")
    ruled = drafts._under_rule(ws, dr, by="agent-x")
    assert ruled["approval"] is None
    assert f"pool {POOL}: no replay of this draft" in ruled["why"]


def test_the_rule_asks_the_owner_when_its_approval_would_be_refused(ws, monkeypatch):
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    _draft(ws)
    SR.turn_on(ws, who="Avery", environ={})
    target = drafts.approved_path(ws, NAME)
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump([_rule(title="a different rule")]))
    fbefore = facts.fitted_path(ws).read_bytes()
    res = drafts.propose(ws, NAME, by="agent-x")
    assert res["approval"] is None and res["item"]
    assert res["standing_rule"].startswith("asks you: the standing rule could not approve it")
    assert "is there and differs from the draft" in res["standing_rule"]
    assert _events(ws, "rule-approved") == []
    assert facts.fitted_path(ws).read_bytes() == fbefore


def test_the_rule_does_not_approve_again_what_the_owner_approved(ws, monkeypatch):
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    _draft(ws)
    res = drafts.propose(ws, NAME, by="agent-x")
    drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
                  environ={})
    SR.turn_on(ws, who="Avery", environ={})
    ruled = drafts._under_rule(ws, drafts.load(ws, NAME), by="agent-x")
    assert ruled["approval"] is None
    assert ruled["why"].startswith(f"rule-{NAME} was approved before")
    assert len(_events(ws, "rule-approved")) == 1


def test_an_approval_from_an_agent_is_not_counted(ws):
    d = _draft(ws)
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-approved", who="agent-x", source="agent",
        cluster_id=scope.load_cluster(ws / "cluster.yaml").cluster_id,
        pool_id=ledger.CLUSTER, key=["forged", NAME],
        detail={"name": NAME, "sha256": d["sha256"]})])
    assert drafts._approved(ws, NAME) is None
    assert drafts.status(ws)[0]["state"] == "draft"    # the owner is not shown it either
    assert _draft(ws)["sha256"] == d["sha256"]          # rewriting it is not refused


def test_status_shows_only_what_counts_from_the_owner_on(ws):
    d = _draft(ws)
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id

    def add(kind, source, who):
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            kind, who=who, source=source, cluster_id=cid, pool_id=ledger.CLUSTER,
            key=[kind, source, NAME], detail={"name": NAME, "sha256": d["sha256"]})])

    add("rule-rejected", "chat", "Avery")
    assert drafts.status(ws)[0]["state"] == "rejected"
    add("rule-approved", "agent", "agent-x")             # not the owner's: left out
    assert drafts.status(ws)[0]["state"] == "rejected"


# --------------------------------------------------------------------------- #
# decide and answer: what the owner's choice is refused for
# --------------------------------------------------------------------------- #


def test_decide_refuses_a_choice_that_is_not_approve_or_reject(ws):
    with pytest.raises(drafts.DraftError, match="the choice is approve or reject"):
        drafts.decide(ws, NAME, "maybe", digest="0" * 64, who="Avery", source="chat",
                      environ={})


def test_decide_refuses_a_draft_with_no_folder(ws):
    with pytest.raises(drafts.DraftError, match="no draft folder"):
        drafts.decide(ws, NAME, "reject", digest="0" * 64, who="Avery", source="chat",
                      environ={})


def test_once_approved_a_changed_draft_is_refused_and_a_rejection_does_not_stick(
        ws, monkeypatch):
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    first = _draft(ws)
    # Rejected, then changed: the rejection of the old draft does not stop the new one.
    drafts.decide(ws, NAME, "reject", digest=first["sha256"], who="Avery", source="chat",
                  environ={})
    second = _draft(ws, title="Any preemption, worded again")
    assert second["sha256"] != first["sha256"]
    res = drafts.propose(ws, NAME, by="agent-x")
    assert drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery",
                         source="chat", environ={})["state"] == "approved"
    # Approved: an answer naming any other sha256 is refused, not "already".
    with pytest.raises(drafts.DraftError, match="is already approved .*a change is a new draft"):
        drafts.decide(ws, NAME, "approve", digest=first["sha256"], who="Avery",
                      source="chat", environ={})


def test_decide_refuses_when_a_day_was_stored_after_the_replay(ws, monkeypatch):
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    _draft(ws)
    res = drafts.propose(ws, NAME, by="agent-x")
    _store(ws, DAY2)
    with pytest.raises(drafts.DraftError, match="a day was stored after the replay"):
        drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
                      environ={})
    assert facts.approved_rules_dir(ws) is None


def test_approval_keeps_an_equal_approved_file_and_fit_and_refuses_a_different_fit(
        ws, monkeypatch):
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    _draft(ws)
    res = drafts.propose(ws, NAME, by="agent-x")
    fpath = facts.fitted_path(ws)
    original = fpath.read_text()
    doc = yaml.safe_load(original)
    # rules/fitted.yaml already fits the rule, differently: refused, nothing written.
    doc["pools"][POOL]["rules"][RULE_ID] = dict(FIT, levels={"warn_above": 5})
    fpath.write_text(yaml.safe_dump(doc, sort_keys=False))
    with pytest.raises(drafts.DraftError, match=f"already fits {RULE_ID} for {POOL}, "
                                                "differently"):
        drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
                      environ={})
    assert facts.approved_rules_dir(ws) is None
    # The same fit and the same approved file already there: approved, neither is rewritten.
    doc["pools"][POOL]["rules"][RULE_ID] = dict(FIT)
    fpath.write_text(yaml.safe_dump(doc, sort_keys=False))
    target = drafts.approved_path(ws, NAME)
    target.parent.mkdir(parents=True)
    target.write_text("# written by hand\n" + yaml.safe_dump([_rule()], sort_keys=False))
    ftext, atext = fpath.read_text(), target.read_text()
    out = drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery",
                        source="chat", environ={})
    assert out["state"] == "approved"
    assert fpath.read_text() == ftext and target.read_text() == atext
    [ev] = _events(ws, "rule-approved")
    assert ev["detail"]["fitted_before_sha256"] == ev["detail"]["fitted_sha256"]


def test_a_rule_approval_and_an_adopt_at_the_same_time_both_end_up_in_the_file(
        ws, monkeypatch):
    # Issue #475: a rule approval takes the same lock on rules/fitted.yaml as
    # `rules adopt` (#422), so neither write is lost.
    import threading
    import time

    from ascender.rules import adopt
    _store(ws, DAY1)
    _fake_replay(monkeypatch)
    _draft(ws)
    res = drafts.propose(ws, NAME, by="agent-x")
    folder = "rules/drafts/onboard-gamma-2026-02-03"
    (ws / folder).mkdir(parents=True)
    (ws / folder / "fitted.yaml").write_text(_fitted({"gamma": {
        "fitted_by": "a draft", "fitted_on": "2026-02-03", "rules": {
            "made-up-rule": {"state": "on", "why": "Onboarding: made up.",
                             "levels": {"warn_above": 5}}}}}))
    pv = adopt.preview(ws, pool="gamma", folder=folder)
    real = drafts.merge_fit_text

    def slow(*a, **k):                        # the approval has read the file; it waits
        out = real(*a, **k)
        time.sleep(0.4)
        return out
    monkeypatch.setattr(drafts, "merge_fit_text", slow)
    errors = []

    def run(fn):
        try:
            fn()
        except Exception as exc:              # noqa: BLE001 - reported below
            errors.append(exc)
    a = threading.Thread(target=run, args=(lambda: drafts.decide(
        ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
        environ={}),))
    b = threading.Thread(target=run, args=(lambda: adopt.approve(
        ws, pool="gamma", folder=folder, digest=pv["code"], who="Avery",
        quote=f"yes {pv['code']}", environ={}),))
    a.start()
    time.sleep(0.1)
    b.start()
    a.join()
    b.join()
    assert not errors
    assert RULE_ID in facts.load_fitting(ws, POOL).rules
    assert facts.load_fitting(ws, "gamma").rules["made-up-rule"].levels == {"warn_above": 5}
    assert len(_events(ws, "rule-approved")) == 1 and len(_events(ws, "fitted-adopted")) == 1


def test_answer_refuses_an_item_that_names_no_draft_or_no_sha256(ws, tmp_path):
    with pytest.raises(drafts.DraftError, match="the item names no rule draft"):
        drafts.answer(ws, {"item_id": "i1", "refs": []}, {"choice": "approve", "who": "Avery"})
    with pytest.raises(drafts.DraftError, match="the item names no rule draft"):
        drafts.answer(ws, {"item_id": "i1", "refs": ["rules/drafts/change-x"]},
                      {"choice": "approve", "who": "Avery"})
    body = tmp_path / "i2.md"
    body.write_text("An item with no sha256 line.\n")
    with pytest.raises(drafts.DraftError, match="item i2 names no draft sha256"):
        drafts.answer(ws, {"item_id": "i2", "refs": [f"rules/drafts/rule-{NAME}"],
                           "path": str(body)}, {"choice": "approve", "who": "Avery"})


def test_status_skips_a_file_where_a_draft_folder_would_be(ws):
    d = _draft(ws)
    (ws / drafts.DRAFTS / "rule-not-a-folder").write_text("")
    assert [s["name"] for s in drafts.status(ws)] == [NAME]
    assert drafts.status(ws)[0]["sha256"] == d["sha256"]


# --------------------------------------------------------------------------- #
# merge_fit_text: the text insert, and when it is refused
# --------------------------------------------------------------------------- #

R2 = {"r2": {"state": "off", "why": "no"}}


def test_a_fit_file_with_no_newline_at_the_end_still_gets_the_entry():
    text = "schema: fitted/1\npools:\n  a:\n    rules:\n      r1: {state: 'off', why: x}"
    new = drafts.merge_fit_text(text, {"a": R2})
    assert new.startswith(text + "\n")
    assert yaml.safe_load(new)["pools"]["a"]["rules"]["r2"] == R2["r2"]


def test_a_pool_line_found_before_its_rules_block_is_refused():
    # The first line that reads `a:` is a key inside pool b, not pool a.
    text = ("schema: fitted/1\npools:\n  b:\n    extra:\n      a:\n        k: 1\n"
            "    rules:\n      r1: {state: 'off', why: x}\n"
            "  a:\n    rules:\n      r1: {state: 'off', why: x}\n")
    with pytest.raises(drafts.DraftError, match="pool 'a' has no `rules:` block"):
        drafts.merge_fit_text(text, {"a": R2})


def test_an_insert_that_would_not_read_back_as_old_plus_new_is_refused():
    # The first `a:` and `rules:` are text inside pool b's note: an insert
    # there would change the note, not add the entry.
    text = ("schema: fitted/1\npools:\n  b:\n    rules:\n      r1: {state: 'off', why: x}\n"
            "    note: |\n      a:\n        rules:\n          x: y\n"
            "  a:\n    rules:\n      r1: {state: 'off', why: x}\n")
    with pytest.raises(drafts.DraftError, match="add them by hand"):
        drafts.merge_fit_text(text, {"a": R2})
