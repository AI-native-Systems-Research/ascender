"""Undo from the map (findings guide design, owner 2026-11-25, "No longer
needs you": "You can undo any of them from the map: send an answer back,
reopen a finding, or reject a work item"). Final check of the build.

The map offers three undo buttons, each the owner's choice (attended only),
each calling the same code as its command:

- reject-fact: the verdict's decision fact Ascender approved under the
  standing rule is set to deprecated (knowledge.decide, choice reject);
- reject-work-item: a drafted work item, not filed, is rejected and the
  finding ends as rejected (action.choose);
- reopen-finding: a done finding goes back in progress (edit.reopen).

Made-up workspaces in temp folders only: no network, no cluster, no
runtime run. The owner's name here is a test stand-in.
"""
from __future__ import annotations

import hashlib
import json

import pytest

import guide_fakes as gf
from ascender import guide, knowledge, ledger, unattended
from ascender.cases import store
from ascender.ui import actions, data

WHO = "Robin"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return gf.Workspace(tmp_path / "ws")


def one(ws, cid="oak-1"):
    doc = guide.build_map(ws.root)
    return next(f for f in list(doc["findings"]) + list(doc["done"]) if f["case_id"] == cid)


def dos(f):
    return [b["do"] for b in f["buttons"]]


def button(f, do):
    [b] = [b for b in f["buttons"] if b["do"] == do]
    return b


def form(ws, cid="oak-1", step="do", **fields):
    return {k: [v] for k, v in dict(fields, step=step,
                                    digest=data.case_digest(ws.root, cid)).items()}


def rule_fact(ws, cid="oak-1"):
    """A verdict whose decision fact Ascender approved under the rule, as
    stages.verdict records it (verdict.json, the fact, the case's row)."""
    ws.rule_on()
    ws.case(cid, stage="verdict", rung=1, plan=gf.plan(1, approved=gf.approval("plan")),
            answer=gf.answer())
    doc = {"case_id": cid, "cluster_id": gf.CLUSTER_ID, "pool_id": "oak",
           "level": "project-bug", "goes_to": "llm-d", "reason": "made up", "missing": [],
           "workaround": False, "evidence_links": [], "conditions": {}}
    vp = store.case_dir(ws.root, cid) / "verdict.json"
    vp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    vsha = hashlib.sha256(vp.read_bytes()).hexdigest()
    res = knowledge.draft_decision(ws.root, ws.q.get(cid), doc, by="agent",
                                   verdict_sha256=vsha)
    assert res["state"] == "approved" and res["approved_under_rule"]
    row = {"path": res["path"], "item": None, "sha256": res["sha256"],
           "approved_under_rule": res["approved_under_rule"], "source": "standing-rule"}
    ws.update(cid, verdict=dict(gf.verdict("project-bug"), file=f"cases/{cid}/verdict.json",
                                sha256=vsha, decision_fact=row))
    return res


def fact_state(ws, rel):
    return knowledge.split((ws.root / rel).read_text())[0]["state"]


# --------------------------------------------------------------------------- #
# The map offers each undo where it applies, with its command
# --------------------------------------------------------------------------- #


def test_a_decision_fact_the_rule_approved_can_be_rejected_from_the_map(ws):
    res = rule_fact(ws)
    f = one(ws)
    b = button(f, "reject-fact")
    assert b["fact"] == {"path": res["path"], "digest": res["sha256"]}
    assert b["command"] == (f"ascender knowledge reject {res['path']} --digest "
                            f"{res['sha256'][:12]} --who NAME --note WHY")
    text = "\n".join(guide.render(guide.build_map(ws.root, case_id="oak-1")))
    assert "You can undo (your choice, with you here):" in text and b["command"] in text


def test_rejecting_it_sets_the_fact_deprecated_and_records_why(ws):
    res = rule_fact(ws)
    with pytest.raises(actions.ActionError, match="why you reject it"):
        actions.run(ws.root, "reject-fact", "oak-1", form(ws, step="preview", who=WHO), {})
    prev = actions.run(ws.root, "reject-fact", "oak-1",
                       form(ws, step="preview", note="it overstates", who=WHO), {})
    assert isinstance(prev, actions.Confirm)
    assert prev.argv[:4] == ["ascender", "knowledge", "reject", res["path"]]
    assert fact_state(ws, res["path"]) == "approved"     # a preview writes nothing
    done = actions.run(ws.root, "reject-fact", "oak-1",
                       form(ws, note="it overstates", who=WHO), {})
    assert isinstance(done, actions.Done) and done.msg == "fact-rejected"
    assert fact_state(ws, res["path"]) == "deprecated"
    ev = [e for e in ledger.read(ledger.workspace_events(ws.root))
          if e["kind"] == "fact-rejected"][-1]
    assert ev["who"] == WHO and ev["source"] == "ui"
    assert ev["detail"]["undoes"] == res["approved_under_rule"]
    assert ev["detail"]["note"] == "it overstates"
    data_ = (ws.root / res["path"]).read_bytes()
    assert not knowledge.approval(ws.root, res["path"], data_)["approved"]
    # It is no longer offered, and the command is safe to run twice.
    assert "reject-fact" not in dos(one(ws))
    again = knowledge.decide(ws.root, res["path"], "reject", digest=res["sha256"], who=WHO,
                             source="chat", note="again")
    assert again["state"] == "already"


def test_the_owners_own_approval_is_not_undone_this_way(ws):
    ws.case("oak-1", stage="verdict")
    d = knowledge.draft(ws.root, folder="cluster", slug="a-fact", title="A fact",
                        type_="gotcha", body="Pods restart when the cache is full.\n",
                        source="made up", author="agent", by="agent")
    data_ = (ws.root / d["path"]).read_bytes()
    knowledge.decide(ws.root, d["path"], "approve", digest=d["sha256"], who=WHO,
                     source="chat")
    with pytest.raises(knowledge.KnowledgeError, match="not a draft"):
        knowledge.decide(ws.root, d["path"], "reject", digest=d["sha256"], who=WHO,
                         source="chat", note="changed my mind")
    assert knowledge.rule_approval_to_undo(ws.root, d["path"]) is None
    assert data_  # the draft was written


def test_undoing_a_rules_fact_needs_a_person_and_a_note_and_the_right_digest(ws):
    res = rule_fact(ws)
    with pytest.raises(knowledge.KnowledgeError, match="say why"):
        knowledge.decide(ws.root, res["path"], "reject", digest=res["sha256"], who=WHO,
                         source="chat")
    with pytest.raises(knowledge.KnowledgeError, match="not the fact the answer names"):
        knowledge.decide(ws.root, res["path"], "reject", digest="f" * 12, who=WHO,
                         source="chat", note="n")
    with pytest.raises(knowledge.KnowledgeError, match="only the owner"):
        knowledge.decide(ws.root, res["path"], "reject", digest=res["sha256"],
                         who="ascender", source="standing-rule", note="n")
    with pytest.raises(unattended.Refused):
        knowledge.decide(ws.root, res["path"], "reject", digest=res["sha256"], who=WHO,
                         source="chat", note="n", environ={unattended.ENV: "1"})
    assert fact_state(ws, res["path"]) == "approved"


def test_a_drafted_work_item_can_be_rejected_until_it_is_filed(ws):
    ws.case("oak-1", stage="action", verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    b = button(one(ws), "reject-work-item")
    assert b["command"] == "ascender case act oak-1 --choice rejected --who NAME --note WHY"
    ws.update("oak-1", action=gf.action("issue", filed={"url": "https://example.invalid/1"}))
    assert "reject-work-item" not in dos(one(ws))


def test_rejecting_the_work_item_ends_the_finding_and_it_can_be_reopened(ws):
    ws.case("oak-1", stage="action", verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    done = actions.run(ws.root, "reject-work-item", "oak-1",
                       form(ws, note="the operators already changed it", who=WHO), {})
    assert isinstance(done, actions.Done) and done.msg == "work-rejected"
    case = ws.q.get("oak-1")
    assert case["status"] == "closed" and case["closed"]["as"] == "rejected"
    assert case["action"]["rejected"][-1]["source"] == "ui"
    f = one(ws)
    assert f["group"] == "done" and dos(f) == ["reopen-finding"]
    done = actions.run(ws.root, "reopen-finding", "oak-1",
                       form(ws, reason="the change did not ship after all", who=WHO), {})
    assert isinstance(done, actions.Done) and done.msg == "reopened"
    case = ws.q.get("oak-1")
    assert case["status"] == "open" and case["stage"] == "open"
    assert [e for e in ws.q.events("oak-1") if e["kind"] == "reopened"][-1]["source"] == "ui"


def test_reopen_is_not_offered_for_a_merged_finding_nor_one_in_progress(ws):
    ws.case("oak-1", stage="closed", status="closed",
            closed=gf.closed("merged", "2026-11-24T08:00:00Z"),
            links={"merged_into": "oak-2", "merged_from": [], "split_from": None,
                   "split_into": []})
    ws.case("oak-3", stage="plan")
    assert "reopen-finding" not in dos(one(ws))
    assert "reopen-finding" not in dos(one(ws, "oak-3"))
    for cid in ("oak-1", "oak-3"):
        with pytest.raises(actions.ActionError, match="is not offered"):
            actions.run(ws.root, "reopen-finding", cid, form(ws, cid, reason="r", who=WHO), {})


def test_an_undo_not_offered_is_refused_and_writes_nothing(ws):
    ws.case("oak-1", stage="plan")
    before = gf.tree(ws.root)
    for name, field in (("reject-fact", "note"), ("reject-work-item", "note"),
                        ("reopen-finding", "reason")):
        for step in ("preview", "do"):
            with pytest.raises(actions.ActionError, match="is not offered"):
                actions.run(ws.root, name, "oak-1",
                            form(ws, step=step, who=WHO, **{field: "n"}), {})
    assert gf.tree(ws.root) == before


def test_the_page_shows_the_undo_forms_with_their_commands(ws):
    """Each done finding's page carries each undo form the map gives,
    posting to /finding/<id>/<undo>, with its command (the first page has no
    buttons since 2026-12-02). The server is this test's own, stopped by its
    handle (Running.stop)."""
    import html as html_mod
    from test_case_ui import Running
    from ascender.ui import pages
    ws.case("oak-1", stage="action", verdict=gf.verdict("deployment-config"),
            action=gf.action("handoff"))
    ws.case("oak-2", stage="closed", status="closed", verdict=gf.verdict("nothing-to-do"),
            closed=gf.closed("nothing-to-do", "2026-11-24T08:00:00Z"))
    doc = guide.build_map(ws.root)
    r = Running(ws.root)
    try:
        _, _, home = r.get("/")
        _, _, page1 = r.get(pages.case_link("oak-1"))
        done = {f["case_id"]: r.get(pages.case_link(f["case_id"]))[2] for f in doc["done"]}
    finally:
        r.stop()
    assert "/finding/" not in home
    for f in doc["done"]:
        for b in f["buttons"]:
            act = f'action="{pages.finding_link(f["case_id"])}/{b["do"]}"'
            assert act in done[f["case_id"]], (f["case_id"], b["do"])
            assert pages.e(b["label"]) in done[f["case_id"]]
    assert 'action="/finding/oak-1/reject-work-item"' in page1
    assert html_mod.escape(button(one(ws), "reject-work-item")["command"]) in page1
