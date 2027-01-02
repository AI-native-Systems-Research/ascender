"""The owner's answers to Phase 5's change items (ascender.cases.change_answers):
`ascender inbox apply` and a chat answer act on epp-rollout, change-recheck,
metric-change and pool-change items, and mark them handled, instead of
leaving them in the inbox for good."""
from __future__ import annotations

import json

import pytest
import yaml

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import inbox, ledger, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.changes import run

from test_phase5_changes import AT, D1, D2, _two_snapshots_one_flag

WHO = "Avery"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _run(ws):
    assert run.run(ws, at=AT, out=lambda s: None) == 0


def _items(ws, kind):
    return [i for i in inbox.walk(ws) if i["kind"] == kind]


def _answer(ws, iid, **fields):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"        # the owner's file, scratch folder only
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))


def _apply(ws, environ=None):
    return apply_mod.apply(ws, tools=object(), appr=object(), environ=environ or {},
                           out=lambda s: None)


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _rollouts(ws):
    f5.write_snapshot(ws, D1, checks=f5.cluster_checks())
    f5.write_snapshot(ws, D2, checks=f5.cluster_checks(statuses={"pine": "adapted",
                                                                 "oak": "mixed"}))
    _run(ws)
    _flow_epps(ws)
    return {i["pool_id"]: i["item_id"] for i in _items(ws, "epp-rollout")}


def _flow_epps(ws):
    """The made-up cluster.yaml with its epps list one `- {...}` line each,
    as the owner's cluster.yaml is and as `pool confirm-epp` edits it."""
    p = ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    epps = doc.pop("epps")
    rows = ["- {" + ", ".join(f"{k}: {v}" for k, v in e.items()) + "}\n" for e in epps]
    p.write_text(yaml.safe_dump(doc, sort_keys=False) + "epps:\n" + "".join(rows))


def _active(ws, pool):
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    return {e["name"]: e.get("since") for e in doc["epps"]
            if e["pool"] == pool and e["role"] == "active"}


# --------------------------------------------------------------------------- #
# epp-rollout
# --------------------------------------------------------------------------- #


def test_confirm_epp_from_the_inbox_confirms_the_items_epp_and_marks_it_handled(ws):
    iid = _rollouts(ws)["pine"]
    _answer(ws, iid, choice="confirm-epp", who=WHO)
    out = _apply(ws)
    assert [d for d in out["done"] if d.startswith(iid)] == [
        f"{iid}: confirmed pine-epp-v9 as pool pine's active EPP since {D2}; {D2} marked mixed"]
    assert _active(ws, "pine") == {"pine-epp-v9": D2}
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
    [ev] = [e for e in _events(ws, "change-answered") if e["detail"]["item_id"] == iid]
    assert (ev["who"], ev["source"], ev["detail"]["choice"]) == (WHO, "inbox", "confirm-epp")
    assert len(_events(ws, "epp-confirmed")) == 1


def test_confirm_epp_logs_cluster_yaml_hashes_and_is_not_a_hand_edit(ws):
    """Issue #426: `pool confirm-epp` logs cluster.yaml's sha256 before and
    after, so the hand-edit check does not take its write for a hand edit."""
    from ascender import owner_files
    from ascender.changes import rollout
    _rollouts(ws)
    before = (ws / "cluster.yaml").read_bytes()
    rollout.confirm_epp(ws, pool_id="pine", epp="pine-epp-v9", since=D2, who=WHO, at=AT)
    [ev] = _events(ws, "epp-confirmed")
    assert ev["detail"][owner_files.KEY] == [{
        "file": "cluster.yaml", "sha256_before": owner_files.sha(before),
        "sha256_after": owner_files.sha((ws / "cluster.yaml").read_bytes())}]
    [got] = [f for f in owner_files.check(ws, ledger.read(ledger.workspace_events(ws)))
             if f["file"] == "cluster.yaml"]
    assert got["state"] == owner_files.SAME and got["edits"] == []


def test_a_split_day_needs_the_epp_in_value_then_confirms_it(ws):
    iid = _rollouts(ws)["oak"]
    _answer(ws, iid, choice="confirm-epp", who=WHO)
    out = _apply(ws)
    [left] = [x for x in out["left"] if x.startswith(iid)]
    assert "split" in left and "value:" in left
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "answered"
    assert not _events(ws, "change-answered")
    before = _active(ws, "oak")
    epp = next(iter(before))
    _answer(ws, iid, choice="confirm-epp", who=WHO, value=epp)
    out = _apply(ws)
    assert any(d.startswith(iid) for d in out["done"])
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def test_an_epp_already_active_from_an_earlier_day_is_left_as_it_is(ws):
    iid = _rollouts(ws)["pine"]
    from ascender.changes import rollout
    rollout.confirm_epp(ws, pool_id="pine", epp="pine-epp-v9", since=D1, who=WHO, at=AT)
    text = (ws / "cluster.yaml").read_text()
    res = apply_mod.answer(ws, iid, choice="confirm-epp", who=WHO, source="chat",
                           tools=object(), appr=object(), environ={})
    assert "already pool pine's active EPP since " + D1 in res["result"]
    assert (ws / "cluster.yaml").read_text() == text       # the earlier day is kept


def test_a_split_day_with_one_epp_already_confirmed_needs_no_value(ws):
    iid = _rollouts(ws)["oak"]
    key = next(r["key"] for r in json.loads(run.path_for(ws, D2).read_text())["inbox"]
               if r["item_id"] == iid)
    split = key[1].split("+")
    assert len(split) > 1
    from ascender.changes import rollout
    rollout.confirm_epp(ws, pool_id="oak", epp=split[-1], since=D2, who=WHO, at=AT)
    text = (ws / "cluster.yaml").read_text()
    _answer(ws, iid, choice="confirm-epp", who=WHO)
    assert f"{iid}: {split[-1]} is already pool oak's active EPP since {D2}; left as it is" \
        in _apply(ws)["done"]
    assert (ws / "cluster.yaml").read_text() == text


def test_confirm_epp_unattended_is_left_answered(ws):
    iid = _rollouts(ws)["pine"]
    _answer(ws, iid, choice="confirm-epp", who=WHO)
    before = (ws / "cluster.yaml").read_text()
    out = _apply(ws, environ={unattended.ENV: "1"})
    assert any(x.startswith(iid) for x in out["left"])
    assert (ws / "cluster.yaml").read_text() == before
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "answered"


def test_wait_and_say_are_recorded_and_say_needs_a_note(ws):
    ids = _rollouts(ws)
    _answer(ws, ids["pine"], choice="wait", who=WHO)
    _answer(ws, ids["oak"], choice="say", who=WHO)
    out = _apply(ws)
    assert f"{ids['pine']}: waiting; the next tick asks again if traffic still says so" \
        in out["done"]
    assert any(x.startswith(ids["oak"]) and "note:" in x for x in out["left"])
    _answer(ws, ids["oak"], choice="say", who=WHO, note="oak is being drained")
    assert f"{ids['oak']}: recorded: oak is being drained" in _apply(ws)["done"]


# --------------------------------------------------------------------------- #
# change-recheck
# --------------------------------------------------------------------------- #


def _recheck(ws, cid="pine-named-noflags"):
    _two_snapshots_one_flag(ws)
    _run(ws)
    [iid] = [i["item_id"] for i in _items(ws, "change-recheck") if i["case_id"] == cid]
    return cid, iid


def test_keep_open_notes_the_case_and_marks_it_handled(ws):
    cid, iid = _recheck(ws)
    res = apply_mod.answer(ws, iid, choice="keep-open", who=WHO, source="chat",
                           tools=object(), appr=object(), environ={})
    assert res["result"] == f"{cid} stays in progress"
    q = store.LocalWorkQueue(ws)
    assert q.get(cid)["status"] == "open"
    [note] = [e for e in q.events(cid) if e["kind"] == "note"]
    assert note["detail"]["item_id"] == iid and note["who"] == WHO
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def test_close_again_closes_it_as_before_with_the_note_as_reason(ws):
    cid, iid = _recheck(ws)
    _answer(ws, iid, choice="close-again", who=WHO)
    assert any("note:" in x for x in _apply(ws)["left"])        # a close says why
    _answer(ws, iid, choice="close-again", who=WHO, note="the flag is on decode only")
    assert f"{iid}: {cid} done again, as nothing-to-do" in _apply(ws)["done"]
    c = store.LocalWorkQueue(ws).get(cid)
    assert (c["status"], c["closed"]["as"], c["closed"]["reason"], c["closed"]["source"]) == \
        ("closed", "nothing-to-do", "the flag is on decode only", "inbox")


def test_close_again_unattended_is_left_answered(ws):
    cid, iid = _recheck(ws)
    _answer(ws, iid, choice="close-again", who=WHO, note="not touched")
    out = _apply(ws, environ={unattended.ENV: "1"})
    assert any(x.startswith(iid) for x in out["left"])
    assert store.LocalWorkQueue(ws).get(cid)["status"] == "open"


# --------------------------------------------------------------------------- #
# metric-change, pool-change; and what a chat answer may name
# --------------------------------------------------------------------------- #


def _write_item(ws, kind, choices, key, pool="pine"):
    iid = inbox.item_id(D2, kind, key)
    inbox.write_item(ws, day=D2, kind=kind, key=key, title="t", body="b",
                     choices=[{"choice": c, "means": c} for c in choices],
                     cluster_id="c", pool_id=pool, created_by="test", at=AT)
    p = run.path_for(ws, D2)
    p.parent.mkdir(parents=True, exist_ok=True)
    doc = json.loads(p.read_text()) if p.is_file() else {"inbox": []}
    doc["inbox"].append({"item_id": iid, "kind": kind, "key": key})
    p.write_text(json.dumps(doc))
    return iid


FITTED = """\
# rules/fitted.yaml. The owner's comments stay.
schema: fitted/1
pools:
  pine:
    fitted_by: ascender rules onboard
    fitted_on: '2026-11-01'
    # R14: confirmed by the owner.
    prefix_producers:
      from: the EPP config
      index_role: {approx-prefix-cache-producer: prefill}
    rules:
      gone-metric:
        state: 'on'
        why: 'Onboarding: every metric it needs is live.'
        levels: {warn_above: 5}
      owner-level:
        state: 'on'
        why: 'Onboarding: every metric it needs is live.'
        threshold_note: Warn above 0.2% (the owner's decision).
        levels: {warn_above: 0.002}
      owner-turned-off:
        state: 'off'
        why: Turned off by the owner.
      hand-dropped-drift:
        state: 'on'
        why: 'Onboarding: every metric it needs is live.'
        levels: {warn_above: 85}
      cluster-rule:
        state: 'on'
        why: An approved cluster rule.
        levels: {warn_above: 3}
"""


def _fit(rules):
    return {"schema": "fitted/1", "pools": {"pine": {
        "fitted_by": "ascender rules onboard (a draft; the owner approves it)",
        "fitted_on": None, "rules": rules}}}


def _refit_drafts(ws):
    """The fit now, the onboarding draft it came from (2026-11-01), and the
    refit draft of the metric change (D2)."""
    on = {"state": "on", "why": "Onboarding: every metric it needs is live."}
    base = {"gone-metric": dict(on, levels={"warn_above": 5}),
            "owner-level": dict(on, threshold_note="Defaults.", levels={"warn_above": 0.005}),
            "owner-turned-off": dict(on, levels={"warn_above": 20}),
            "hand-dropped-drift": dict(on, levels={"warn_above": 85,
                                                   "baseline_drift_warn_pct": 15})}
    new = dict(base, **{"gone-metric": {"state": "off",
                                        "why": "Onboarding: its metric is gone."},
                        "new-rule": dict(on, levels={"warn_below": 1})})
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "fitted.yaml").write_text(FITTED)
    for day, rules in (("2026-11-01", base), (D2, new)):
        d = ws / "rules" / "drafts" / f"onboard-pine-{day}"
        d.mkdir(parents=True)
        doc = _fit(rules)
        doc["pools"]["pine"]["fitted_on"] = day
        (d / "fitted.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-fit-changed", who=WHO, source="chat", cluster_id="c", pool_id="pine",
        at=AT, detail={"rule": "owner-turned-off"})])


def test_a_metric_change_approve_writes_the_refit_keeping_the_owners_choices(ws):
    """Owner, 2026-12-03: fitted.yaml is updated from the item. Only what
    onboarding set and nobody changed is replaced; the owner's own choices
    (a rule change, a hand-set level or a dropped drift check, a cluster
    rule, the prefix producers) stay."""
    _refit_drafts(ws)
    iid = _write_item(ws, "metric-change", ["approve", "ignore", "say"], ["refit", "pine"])
    p = run.path_for(ws, D2)
    doc = json.loads(p.read_text())
    doc["refit"] = {"pools": {"pine": {"ran": True,
                                       "folder": f"rules/drafts/onboard-pine-{D2}"}}}
    p.write_text(json.dumps(doc))
    res = apply_mod.answer(ws, iid, choice="approve", who=WHO, source="ui", tools=object(),
                           appr=object(), environ={})
    assert "rules/fitted.yaml written" in res["result"]
    text = (ws / "rules" / "fitted.yaml").read_text()
    pine = yaml.safe_load(text)["pools"]["pine"]
    assert pine["rules"]["gone-metric"]["state"] == "off"            # from the draft
    assert pine["rules"]["new-rule"]["levels"] == {"warn_below": 1}  # added
    assert pine["rules"]["owner-level"]["levels"] == {"warn_above": 0.002}
    assert pine["rules"]["owner-turned-off"]["state"] == "off"
    assert pine["rules"]["hand-dropped-drift"]["levels"] == {"warn_above": 85}
    assert pine["rules"]["cluster-rule"]["levels"] == {"warn_above": 3}
    assert pine["prefix_producers"] and pine["fitted_on"] == D2
    assert WHO in pine["fitted_by"]
    assert "# R14: confirmed by the owner." in text and "The owner's comments stay." in text
    [ev] = _events(ws, "fitted-adopted")
    assert ev["who"] == WHO and ev["source"] == "ui"
    assert ev["detail"]["changed"] == ["gone-metric"] and ev["detail"]["added"] == ["new-rule"]
    assert set(ev["detail"]["kept"]) == {"owner-level", "owner-turned-off",
                                         "hand-dropped-drift", "cluster-rule"}
    assert (ws / ev["detail"]["backup"]).read_text() == FITTED
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"


def test_a_metric_change_approve_waits_for_a_session_when_unattended(ws):
    _refit_drafts(ws)
    iid = _write_item(ws, "metric-change", ["approve", "ignore", "say"], ["refit", "pine"])
    p = run.path_for(ws, D2)
    doc = json.loads(p.read_text())
    doc["refit"] = {"pools": {"pine": {"ran": True,
                                       "folder": f"rules/drafts/onboard-pine-{D2}"}}}
    p.write_text(json.dumps(doc))
    _answer(ws, iid, choice="approve", who=WHO)
    out = _apply(ws, environ={unattended.NAMES[0]: "1"})
    assert not out["done"] and out["left"]
    assert (ws / "rules" / "fitted.yaml").read_text() == FITTED
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "answered"
    assert _apply(ws)["done"]                                    # attended: written
    assert (ws / "rules" / "fitted.yaml").read_text() != FITTED


def test_a_metric_change_with_no_draft_is_refused_and_changes_nothing(ws):
    iid = _write_item(ws, "metric-change", ["refit", "ignore", "say"], ["refit", "nopool"],
                      pool="nopool")
    _answer(ws, iid, choice="refit", who=WHO)
    out = _apply(ws)
    assert not out["done"] and "no pool of this item has a draft" in out["left"][0]
    assert not (ws / "rules" / "fitted.yaml").exists()


def test_a_pool_change_answer_changes_nothing_by_itself(ws):
    """wait is recorded. A fix drafts the edit for the owner's go
    (ascender.cluster_change, owner 2026-12-02; tests/test_cluster_change.py):
    with no edit named it is refused, and nothing is written either way."""
    iid = _write_item(ws, "pool-change", ["fix", "wait", "say"], ["pool-no-servers", "pine"])
    before = (ws / "cluster.yaml").read_text()
    with pytest.raises(stages.StageError, match="value"):
        apply_mod.answer(ws, iid, choice="fix", who=WHO, source="chat", tools=object(),
                         appr=object(), environ={})
    res = apply_mod.answer(ws, iid, choice="wait", who=WHO, source="chat", tools=object(),
                           appr=object(), environ={})
    assert "nothing was changed" in res["result"]
    assert (ws / "cluster.yaml").read_text() == before


def test_an_objective_change_keep_is_recorded_and_writes_no_rules(ws):
    # It used to have no way to be answered: kept stayed in the inbox for good.
    iid = _write_item(ws, "objective-change", ["refit", "keep", "say"], ["5149a2ff"])
    res = apply_mod.answer(ws, iid, choice="keep", who=WHO, source="chat", tools=object(),
                           appr=object(), environ={})
    assert res["result"] == "recorded: the current fit is kept"
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
    assert not (ws / "rules" / "fitted.yaml").exists()
    [ev] = [e for e in _events(ws, "change-answered") if e["detail"]["item_id"] == iid]
    assert ev["detail"]["choice"] == "keep" and ev["who"] == WHO



def test_change_kinds_are_answerable_here_and_a_wrong_choice_is_refused(ws):
    for kind in ("epp-rollout", "change-recheck", "metric-change", "pool-change",
                 "objective-change"):
        assert kind in apply_mod.ANSWERABLE
    iid = _write_item(ws, "pool-change", ["fix", "wait", "say"], ["pool-no-servers", "pine"])
    with pytest.raises(stages.StageError, match="not one of"):
        apply_mod.answer(ws, iid, choice="retire", who=WHO, source="chat", tools=object(),
                         appr=object(), environ={})


# --------------------------------------------------------------------------- #
# active-active on a split (backlog item 3)
# --------------------------------------------------------------------------- #


def _mode(ws, pool):
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    return next(p.get("epp_mode") for p in doc["pools"] if p["id"] == pool)


def test_active_active_on_a_split_keeps_both_routers_and_demotes_nothing(ws):
    iid = _rollouts(ws)["oak"]
    [it] = [i for i in _items(ws, "epp-rollout") if i["item_id"] == iid]
    _answer(ws, iid, choice="active-active", who=WHO)
    out = _apply(ws)
    [done] = [d for d in out["done"] if d.startswith(iid)]
    assert "recorded (active-active); cluster.yaml changed" in done
    assert _mode(ws, "oak") == "active-active"
    assert sorted(_active(ws, "oak")) == ["oak-epp-v2", "oak-epp-v9"]
    assert _active(ws, "oak")["oak-epp-v9"] == D2
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    assert {e["name"]: e["role"] for e in doc["epps"]}["oak-epp-v1"] == "spare"
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
    assert not _events(ws, "epp-confirmed")


def test_active_active_unattended_without_the_rule_is_refused(ws):
    iid = _rollouts(ws)["oak"]
    before = (ws / "cluster.yaml").read_text()
    _answer(ws, iid, choice="active-active", who=WHO)
    _apply(ws, environ={unattended.NAMES[0]: "1"})
    assert (ws / "cluster.yaml").read_text() == before
    assert inbox.status(ws, inbox.find_item(ws, iid)) != "handled"


# --------------------------------------------------------------------------- #
# Issue 177 step 3: every choice a server card offers can be acted on
# --------------------------------------------------------------------------- #


def _stray_card(ws):
    from test_phase5_changes import _server_checks
    f5.write_snapshot(ws, D1, checks=_server_checks())
    f5.write_snapshot(ws, D2, checks=_server_checks(stray=True))
    _run(ws)
    doc = json.loads(run.path_for(ws, D2).read_text())
    [iid] = [r["item_id"] for r in doc["inbox"] if r["key"][0] == "server-in-no-pool"]
    return iid


def test_a_server_in_no_pool_fix_with_the_hinted_value_edits_cluster_yaml(ws):
    iid = _stray_card(ws)
    text = (inbox.inbox_dir(ws) / f"{iid}.md").read_text()
    assert "# value: server_label <POOL>=" in text
    out = apply_mod.answer(ws, iid, choice="fix", who=WHO, source="chat",
                           value="server_label pine=llm_d_ai_guide=pine-guide",
                           tools=object(), appr=object(), environ={})
    assert "cluster.yaml changed" in out["result"]
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    [pine] = [p for p in doc["pools"] if p["id"] == "pine"]
    assert pine["server_label"] == {"name": "llm_d_ai_guide", "value": "pine-guide"}


def test_a_server_in_no_pool_card_does_not_offer_declare(ws):
    iid = _stray_card(ws)
    before = (ws / "cluster.yaml").read_text()
    with pytest.raises(stages.StageError, match="not one of"):
        apply_mod.answer(ws, iid, choice="declare", who=WHO, source="chat", tools=object(),
                         appr=object(), environ={})
    assert (ws / "cluster.yaml").read_text() == before


# --------------------------------------------------------------------------- #
# A pool in a new namespace waits for the owner's own yes (issue #423)
# --------------------------------------------------------------------------- #


def _new_ns_card(ws):
    from test_phase5_changes import _server_reply
    for d in (D1, D2):
        f5.write_snapshot(ws, d, checks=f5.cluster_checks())
    _server_reply(ws / "snapshots" / D1, {("idle-serving", "idle"): 0})
    _server_reply(ws / "snapshots" / D2, {("idle-serving", "idle"): 1})
    _run(ws)
    doc = json.loads(run.path_for(ws, D2).read_text())
    [iid] = [r["item_id"] for r in doc["inbox"] if r["key"][0] == "servers-undeclared-ns"]
    return iid


def test_a_declare_on_a_new_namespace_is_left_for_a_session_unattended(ws):
    from ascender import standing_rule
    standing_rule.turn_on(ws, who=WHO, environ={})
    iid = _new_ns_card(ws)
    before = (ws / "cluster.yaml").read_bytes()
    _answer(ws, iid, choice="declare", who=WHO)
    out = _apply(ws, environ={unattended.NAMES[0]: "1"})
    [left] = [x for x in out["left"] if x.startswith(iid)]
    assert "adding namespace idle-serving to cluster.yaml" in left and "unattended" in left
    assert (ws / "cluster.yaml").read_bytes() == before
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "answered"
    assert not _events(ws, "cluster-yaml-changed")


def test_not_watched_on_a_new_namespace_is_remembered_when_its_servers_come_back(ws):
    """After `not-watched`, a day with no servers and then a day with
    servers makes no new card and no edit, also under the standing rule
    (issue #423)."""
    from ascender import cluster_pickup, standing_rule
    from test_phase5_changes import D3, _server_reply
    D4 = "2026-11-24"
    standing_rule.turn_on(ws, who=WHO, environ={})
    iid = _new_ns_card(ws)
    _answer(ws, iid, choice="not-watched", who=WHO)
    _apply(ws)
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
    before = (ws / "cluster.yaml").read_bytes()
    for d, n in ((D3, 0), (D4, 2)):
        f5.write_snapshot(ws, d, checks=f5.cluster_checks())
        _server_reply(ws / "snapshots" / d, {("idle-serving", "idle"): n})
    _run(ws)
    cluster_pickup.pick_up(ws, out=lambda s: None)
    d4 = json.loads(run.path_for(ws, D4).read_text())
    [t] = [t for t in d4["pools"]["new"] if t["kind"] == "servers-undeclared-ns"]
    assert t["quiet"] is True and f"left out on {WHO}'s word" in t["quiet_why"]
    assert not [r for r in d4["inbox"] if r["key"][0] == "servers-undeclared-ns"]
    assert [i["item_id"] for i in _items(ws, "pool-change")] == [iid]
    assert (ws / "cluster.yaml").read_bytes() == before
    # D2's own card is kept on a second run: only an earlier day's answer counts
    _run(ws)
    d2 = json.loads(run.path_for(ws, D2).read_text())
    assert [r["item_id"] for r in d2["inbox"]] == [iid]


def test_servers_in_a_new_namespace_come_back_after_a_say_ask_again(ws):
    """Only `not-watched` is remembered: after `say`, the namespace's
    servers coming back make a new card."""
    from test_phase5_changes import D3, _server_reply
    D4 = "2026-11-24"
    iid = _new_ns_card(ws)
    _answer(ws, iid, choice="say", who=WHO, note="ask me next week")
    _apply(ws)
    for d, n in ((D3, 0), (D4, 2)):
        f5.write_snapshot(ws, d, checks=f5.cluster_checks())
        _server_reply(ws / "snapshots" / d, {("idle-serving", "idle"): n})
    _run(ws)
    d4 = json.loads(run.path_for(ws, D4).read_text())
    assert [r["key"][0] for r in d4["inbox"]] == ["servers-undeclared-ns"]


def test_a_declare_on_a_new_namespace_in_a_session_adds_the_pool(ws):
    iid = _new_ns_card(ws)
    before = (ws / "cluster.yaml").read_text()
    _answer(ws, iid, choice="declare", who=WHO)
    out = _apply(ws)
    [done] = [d for d in out["done"] if d.startswith(iid)]
    assert "cluster.yaml changed" in done
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    assert [p["id"] for p in doc["pools"] if p["namespace"] == "idle-serving"] == \
        ["idle-serving"]
    [ev] = _events(ws, "cluster-yaml-changed")
    assert ev["who"] == WHO and (ws / ev["detail"]["backup"]).read_text() == before
    assert inbox.status(ws, inbox.find_item(ws, iid)) == "handled"
