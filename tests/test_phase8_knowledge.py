"""Phase 8, Knowledge: fact files are checked, agents write drafts only, the
owner approves (an event that names the file's bytes), and each case's
agent gets the approved facts that match its cluster, components and
conditions. All on scratch workspaces; the owner's answers here are test
stand-ins (A3).

Done when: a draft fact never reaches an agent, and a fact with no `state`
is rejected.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ascender import cli, inbox, knowledge, ledger, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.seams import memory
from phase4_fakes import world  # noqa: F401  (fixture)

CLUSTER = """cluster_id: c1
pools:
  - id: p1
    namespace: ns1
    inference_pool: p1-pool
epps:
  - {name: p1-epp, pool: p1, role: active, since: null}
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for k in ("ASCENDER_UNATTENDED",):
        monkeypatch.delenv(k, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _case(ws: Path, comps=("epp",), conditions=None, cid="p1-20261124-x") -> dict:
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=cid, cluster_id="c1", pool_id="p1", namespace="ns1",
                       title="t", cause_label="x", baseline={"snapshot_id": "2026-11-21"},
                       goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                       opened_by="test", opened_from="signals")
    c["signals"] = [{"fingerprint": f"sig-{i}", "key": {"component": comp, "rule": "r"},
                     "source": "rule_pack"} for i, comp in enumerate(comps)]
    c["conditions"] = dict(conditions or {})
    q.save(c)
    return q.get(cid)


def _draft(ws, slug="a", folder="generic", tags=(), cond=None, body="The body.",
           title=None):
    return knowledge.draft(ws, folder=folder, slug=slug, title=title or slug.upper(),
                           type_="gotcha", body=body, source="test", author="agent-x",
                           by="agent-x", tags=tags, conditions=cond)


def _approve(ws, res):
    return knowledge.decide(ws, res["path"], "approve", digest=res["sha256"], who="Avery",
                            source="chat", environ={})


GOOD = """---
title: A fact
type: gotcha
layer: project
state: {state}
tags: [{tags}]
source: x
author: ascender-seed
---

Body.

## Conditions

- Any.
"""


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def test_a_fact_with_no_state_is_rejected(ws):
    text = GOOD.format(state="approved", tags="generic").replace("state: approved\n", "")
    probs = knowledge.problems(text, folder="generic", slug="a")
    assert any("no `state`" in p for p in probs), probs
    # Written by hand with an approval event naming it, it is still not given.
    p = ws / "knowledge" / "generic" / "a.md"
    p.parent.mkdir(parents=True)
    p.write_text(text)
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "fact-approved", who="Avery", source="chat", cluster_id="c1", pool_id="_cluster",
        detail={"fact": "knowledge/generic/a.md"})])
    assert memory.local(ws).facts("c1") == []
    doc = knowledge.check(ws)
    assert doc["bad"][0]["path"] == "knowledge/generic/a.md"
    assert cli.main(["knowledge", "check", "--workspace", str(ws)]) == 1
    # And drafting one with a bad state is not possible: draft writes it.
    assert "state: draft" in (ws / _draft(ws, slug="b")["path"]).read_text()


@pytest.mark.parametrize("tags,folder,want", [
    ("generic, cluster:c1", "generic", "carries no cluster: tag"),
    ("cluster:c1", "generic", "first tag generic"),
    ("generic", "cluster", "first tag cluster:"),
    ("vllm, generic", "generic", "the first tag is 'vllm'"),
    ("generic, cond:pd", "generic", "is not cond:<key>=<value>"),
    ("generic, repo:vllm", "generic", "is not repo:<org>/<name>"),
])
def test_tags_follow_the_owners_rules(tags, folder, want):
    probs = knowledge.problems(GOOD.format(state="draft", tags=tags), folder=folder, slug="a")
    assert any(want in p for p in probs), probs


def test_a_generic_fact_names_nothing_of_the_watched_cluster(ws):
    names = knowledge.watched_names(ws)
    assert set(names) == {"c1", "p1", "ns1", "p1-pool", "p1-epp"}
    text = GOOD.format(state="draft", tags="generic").replace("Body.", "Seen on ns1 only.")
    assert any("names the watched cluster: ns1" in p
               for p in knowledge.problems(text, folder="generic", names=names))
    assert not knowledge.problems(text.replace("generic", "cluster:c1"), folder="cluster",
                                  names=names)
    with pytest.raises(knowledge.KnowledgeError, match="names the watched cluster"):
        _draft(ws, body="The p1-epp pod restarts.")


def test_other_rules_of_the_format():
    base = GOOD.format(state="draft", tags="generic")
    assert knowledge.problems(base, folder="generic", slug="a") == []
    assert any("no `## Conditions`" in p for p in knowledge.problems(
        base.replace("## Conditions", "## Notes"), folder="generic"))
    assert any("superseded_by" in p for p in knowledge.problems(
        base.replace("state: draft", "state: superseded"), folder="generic"))
    assert any("scope:" in p for p in knowledge.problems(
        base.replace("author:", "scope: {paths: []}\nauthor:"), folder="generic"))
    assert any("no `author`" in p for p in knowledge.problems(
        base.replace("author: ascender-seed\n", ""), folder="generic"))
    assert any("not a slug" in p for p in knowledge.problems(base, folder="generic",
                                                             slug="Bad Name"))


# --------------------------------------------------------------------------- #
# Draft and approve
# --------------------------------------------------------------------------- #


def test_a_draft_fact_never_reaches_an_agent(ws, capsys):
    secret = "A draft sentence no agent may read."
    res = _draft(ws, slug="d", body=secret)
    assert (ws / res["path"]).read_text().count("state: draft") == 1
    case = _case(ws, comps=("epp",))
    m = memory.local(ws)
    assert m.facts("c1") == []
    got = m.for_case(case)
    assert got["facts"] == []
    assert secret not in json.dumps(got)
    assert got["left_out"] == [{"path": res["path"], "why": "state is 'draft'"}]
    for args in (["memory", "facts"], ["memory", "facts", "--case", case["case_id"], "--why"],
                 ["memory", "facts", "--case", case["case_id"], "--json"]):
        capsys.readouterr()
        assert cli.main(args + ["--workspace", str(ws)]) == 0
        assert secret not in capsys.readouterr().out
    # The draft is recorded and the owner is asked.
    evs = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "fact-drafted"]
    assert len(evs) == 1 and evs[0]["source"] == "agent"
    assert evs[0]["detail"]["sha256"] == res["sha256"]
    it = inbox.find_item(ws, res["item"])
    assert it["kind"] == "fact-approval" and it["refs"] == [res["path"]]
    # Safe to run twice: same file, one event, one item.
    again = _draft(ws, slug="d", body=secret)
    assert again["written"] is False and again["item"] == res["item"]
    assert len([e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == "fact-drafted"]) == 1


def test_an_agent_that_writes_approved_itself_gives_nothing_out(ws):
    res = _draft(ws, slug="d")
    p = ws / res["path"]
    p.write_text(p.read_text().replace("state: draft", "state: approved"))
    assert memory.local(ws).facts("c1") == []
    assert knowledge.check(ws)["approved_without_event"] == [res["path"]]
    # An approval the agent wrote as an event is not the owner's either.
    with pytest.raises(ledger.EventError):
        ledger.make("fact-approved", who="agent", source="chat", cluster_id="c1",
                    pool_id="_cluster", detail={"fact": res["path"]})
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "fact-approved", who="agent-x", source="agent", cluster_id="c1", pool_id="_cluster",
        detail={"fact": res["path"], "sha256": knowledge.sha(p.read_bytes())})])
    assert memory.local(ws).facts("c1") == []


def test_the_owner_approves_in_chat_and_the_approval_is_an_event(ws):
    res = _draft(ws, slug="d", tags=["repo:org/router", "epp"])
    with pytest.raises(unattended.Refused):
        knowledge.decide(ws, res["path"], "approve", digest=res["sha256"], who="Avery",
                         source="chat", environ={"ASCENDER_UNATTENDED": "1"})
    with pytest.raises(knowledge.KnowledgeError, match="only the owner"):
        knowledge.decide(ws, res["path"], "approve", digest=res["sha256"], who="x",
                         source="agent", environ={})
    with pytest.raises(knowledge.KnowledgeError, match="changed since it was asked"):
        knowledge.decide(ws, res["path"], "approve", digest="0" * 12, who="Avery",
                         source="chat", environ={})
    with pytest.raises(knowledge.KnowledgeError, match="changed since"):
        knowledge.decide(ws, res["path"], "approve", digest=res["sha256"][:6], who="Avery",
                         source="chat", environ={})
    out = _approve(ws, res)
    assert out["state"] == "approved"
    text = (ws / res["path"]).read_text()
    assert "state: approved" in text and "state: draft" not in text
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "fact-approved"]
    assert ev["who"] == "Avery" and ev["source"] == "chat"
    assert ev["detail"]["sha256"] == knowledge.sha((ws / res["path"]).read_bytes())
    assert ev["detail"]["draft_sha256"] == res["sha256"]
    assert [f["title"] for f in memory.local(ws).facts("c1")] == ["D"]
    # Twice: nothing new.
    assert _approve(ws, res)["state"] == "already"
    assert len([e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == "fact-approved"]) == 1
    # An approved fact is not rewritten by a new draft, and an edit after
    # the approval takes it out of what agents get.
    with pytest.raises(knowledge.KnowledgeError, match="not a draft"):
        _draft(ws, slug="d", body="changed")
    p = ws / res["path"]
    p.write_text(p.read_text().replace("The body.", "An edit."))
    assert memory.local(ws).facts("c1") == []
    assert knowledge.check(ws)["approved_without_event"] == [res["path"]]


def test_the_owner_approves_or_rejects_through_the_inbox(ws):
    a, b = _draft(ws, slug="a"), _draft(ws, slug="b")
    for res, choice in ((a, "approve"), (b, "reject")):
        p = inbox.answers_dir(ws) / f"{res['item']}.yaml"     # the owner's file (test only)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"choice: {choice}\nwho: Avery\n")
    out = apply_mod.apply(ws, tools=None, out=lambda s: None,
                          environ={"ASCENDER_UNATTENDED": "1"})
    assert out["left"] == [], out
    assert (ws / a["path"]).read_text().count("state: approved") == 1
    assert (ws / b["path"]).read_text().count("state: deprecated") == 1
    kinds = {e["kind"]: e for e in ledger.read(ledger.workspace_events(ws))
             if e["kind"] in ("fact-approved", "fact-rejected")}
    assert kinds["fact-approved"]["source"] == "inbox"
    assert kinds["fact-approved"]["detail"]["item"] == a["item"]
    assert kinds["fact-rejected"]["detail"]["fact"] == b["path"]
    assert [f["path"] for f in memory.local(ws).facts("c1")] == [a["path"]]
    # Applying again acts on nothing.
    again = apply_mod.apply(ws, tools=None, out=lambda s: None)
    assert again == {"done": [], "left": []}


def test_an_inbox_answer_to_an_older_draft_approves_nothing(ws):
    old = _draft(ws, slug="a", body="First words.")
    new = _draft(ws, slug="a", body="Second words.")
    assert new["item"] != old["item"]
    p = inbox.answers_dir(ws) / f"{old['item']}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("choice: approve\nwho: Avery\n")
    out = apply_mod.apply(ws, tools=None, out=lambda s: None)
    [left] = out["left"]
    assert left.startswith(old["item"]) and "changed since it was asked" in left
    assert "state: draft" in (ws / new["path"]).read_text()
    assert memory.local(ws).facts("c1") == []


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #


def test_each_case_gets_the_facts_of_its_cluster_components_and_conditions(ws):
    for slug, folder, tags, cond in (
            ("any", "generic", [], None),                         # no conditions: any agent
            ("epp", "generic", ["epp"], {"pd": "disaggregated"}),
            ("gpu", "generic", ["dcgm"], None),
            ("mine", "cluster", ["vllm"], {"mfu-metrics": "off"}),
            ("pd-agg", "generic", ["epp"], {"pd": "aggregated"})):
        _approve(ws, _draft(ws, slug=slug, folder=folder, tags=tags, cond=cond))
    # A cluster fact of another cluster in the same folder.
    other = (ws / "knowledge" / "cluster" / "mine.md").read_text().replace("cluster:c1",
                                                                         "cluster:c2")
    (ws / "knowledge" / "cluster" / "theirs.md").write_text(other)

    def picked(case):
        doc = memory.local(ws).for_case(case)
        return {Path(f["path"]).stem: f["unchecked"] for f in doc["facts"]}, \
            {Path(r["path"]).stem: r["why"] for r in doc["left_out"]}

    got, left = picked(_case(ws, comps=("epp",), conditions={"pd": "disaggregated"}))
    assert got == {"any": [], "epp": []}
    assert "do not hold" in left["pd-agg"] and "about gpu" in left["gpu"]
    assert "about vllm" in left["mine"]
    assert left["theirs"] == "no approval event names it"
    # Conditions the case does not state are given, and listed as unchecked.
    got, _ = picked(_case(ws, comps=("decode",), cid="p1-20261124-y"))
    assert got == {"any": [], "mine": ["cond:mfu-metrics=off"]}
    # A signal with no component (a goal): every component's facts.
    got, _ = picked(_case(ws, comps=("goal-ttft",), cid="p1-20261124-z"))
    assert set(got) == {"any", "epp", "gpu", "mine", "pd-agg"}
    # A cluster fact with no conditions goes only to its own cluster's agents.
    assert "mine" not in {Path(f["path"]).stem for f in memory.local(ws).facts("c2")}
    assert "any" in {Path(f["path"]).stem for f in memory.local(ws).facts("c2")}


# --------------------------------------------------------------------------- #
# A fact from each verdict
# --------------------------------------------------------------------------- #


def test_a_verdict_drafts_a_decision_fact_with_the_cases_conditions(world):
    from test_phase4_cases import _final_answer
    w = world
    _final_answer(w)
    cond = {"flag:--max-num-seqs": "256", "workload:prompts": "mostly long prompts"}
    res = stages.verdict(w.ws, w.case_id, level="project-bug",
                         reason="the picker skips pod 0", by="case-agent",
                         conditions=cond, workaround=True, tools=w.tools())
    row = res["decision_fact"]
    assert row["path"] == f"knowledge/cluster/decision-{w.case_id}.md"
    text = (w.ws / row["path"]).read_text()
    meta, body, _ = knowledge.split(text)
    assert meta["type"] == "decision" and meta["state"] == "draft"
    assert meta["author"] == "case-agent"
    assert meta["tags"][0] == "cluster:c1"
    assert "cond:flag:--max-num-seqs=256" in meta["tags"]
    assert "cond:workload:prompts=mostly-long-prompts" in meta["tags"]
    assert "epp" in meta["tags"] and "decision" in meta["tags"]
    assert "`workload:prompts`: mostly long prompts" in body
    assert "the picker skips pod 0" in body
    assert knowledge.problems(text, folder="cluster", slug=Path(row["path"]).stem,
                              names=knowledge.watched_names(w.ws)) == []
    assert inbox.find_item(w.ws, row["item"])["kind"] == "fact-approval"
    case = store.LocalWorkQueue(w.ws).get(w.case_id)
    assert case["verdict"]["decision_fact"]["path"] == row["path"]
    # It reaches no agent until the owner approves it.
    assert memory.local(w.ws).for_case(case)["facts"] == []
    # Safe twice.
    again = stages.verdict(w.ws, w.case_id, level="project-bug",
                           reason="the picker skips pod 0", by="case-agent",
                           conditions=cond, workaround=True, tools=w.tools())
    assert again["state"] == "already" and again["decision_fact"] == row
    assert len([e for e in ledger.read(ledger.workspace_events(w.ws))
                if e["kind"] == "fact-drafted"]) == 1


def test_a_verdict_with_no_conditions_says_where_its_fact_holds(world):
    from test_phase4_cases import _final_answer
    w = world
    _final_answer(w)
    res = stages.verdict(w.ws, w.case_id, level="project-bug", reason="r", by="t",
                         reasons={"conditions": "none found"}, workaround=False, tools=w.tools())
    text = (w.ws / res["decision_fact"]["path"]).read_text()
    meta, body, _ = knowledge.split(text)
    assert not [t for t in meta["tags"] if t.startswith("cond:")]
    assert "only for this pool on this cluster, as it was on 2026-11-21" in body
