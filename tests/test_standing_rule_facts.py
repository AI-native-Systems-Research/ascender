"""The decision fact under the standing rule (findings guide design, owner
2026-11-25, "Facts and rules"): the fact drafted at a verdict only restates
the verdict, so with the rule on Ascender approves it itself, with no inbox
item, and the approval names the event that turned the rule on. Every other
fact still asks the owner. With the rule off, nothing changes.

Made-up workspaces in temp folders only; no network, no cluster, no runtime
run. The owner's name here is a test stand-in.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from ascender import inbox, knowledge, ledger, standing_rule as SR, unattended
from ascender.cases import store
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
CID = "p1-20261124-x"
LATER = "2099-01-01T00:00:00Z"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _on(ws: Path) -> dict:
    return SR.turn_on(ws, who="Pat Owner", environ={})["event"]


def _case(ws: Path, cid: str = CID) -> dict:
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=cid, cluster_id="c1", pool_id="p1", namespace="ns1",
                       title="Slow first replies", cause_label="x",
                       baseline={"snapshot_id": "2026-11-21"},
                       goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                       opened_by="test", opened_from="signals")
    c["signals"] = [{"fingerprint": "sig-0", "key": {"component": "epp", "rule": "r"},
                     "source": "rule_pack"}]
    q.save(c)
    return q.get(cid)


def _verdict(ws: Path, cid: str = CID) -> tuple[dict, str]:
    doc = {"case_id": cid, "cluster_id": "c1", "pool_id": "p1", "level": "project-bug",
           "goes_to": "llm-d", "reason": "the picker skips pod 0", "missing": [],
           "workaround": False, "evidence_links": [], "conditions": {}}
    p = store.case_dir(ws, cid) / "verdict.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc, hashlib.sha256(p.read_bytes()).hexdigest()


def _decision(ws: Path, cid: str = CID, *, vsha: str | None = None) -> dict:
    case = store.LocalWorkQueue(ws).get(cid) if (store.case_dir(ws, cid) / "case.json"
                                                  ).is_file() else _case(ws, cid)
    doc, real = _verdict(ws, cid)
    return knowledge.draft_decision(ws, case, doc, by="case-agent",
                                    verdict_sha256=vsha or real)


def _events(ws: Path, kind: str) -> list[dict]:
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _fact_items(ws: Path) -> list[dict]:
    return [it for it in inbox.items(ws) if it.get("kind") == knowledge.ITEM_KIND]


def _given(ws: Path, cid: str = CID) -> list[str]:
    case = store.LocalWorkQueue(ws).get(cid)
    return [f["path"] for f in memory.local(ws).for_case(case)["facts"]]


def _state(ws: Path, rel: str) -> str:
    return knowledge.split((ws / rel).read_text())[0]["state"]


# --------------------------------------------------------------------------- #
# With the rule on: approved under it, no item, and it names the on-event
# --------------------------------------------------------------------------- #


def test_rule_on_approves_the_verdicts_decision_fact_with_no_item(ws):
    on = _on(ws)
    res = _decision(ws)
    rel = f"knowledge/cluster/decision-{CID}.md"
    assert res["path"] == rel and res["item"] is None and res["state"] == "approved"
    assert _state(ws, rel) == "approved"
    assert _fact_items(ws) == []
    # The draft was recorded as always, then approved under the rule.
    drafted = _events(ws, "fact-drafted")
    assert len(drafted) == 1 and drafted[0]["detail"]["sha256"] == res["sha256"]
    [ev] = _events(ws, "fact-approved")
    assert ev["event_id"] == res["approved_under_rule"]
    assert ev["source"] == SR.SOURCE == "standing-rule" and ev["who"] == SR.WHO
    d = ev["detail"]
    data = (ws / rel).read_bytes()
    assert d["fact"] == rel and d["state"] == "approved"
    assert d["sha256"] == hashlib.sha256(data).hexdigest() == res["approved_sha256"]
    assert d["draft_sha256"] == res["sha256"]
    assert d["rule_event"] == on["event_id"] and d["rule_by"] == "Pat Owner"
    assert d["rule_on_at"] == on["at"] and d["step"] == SR.DECISION_FACT
    assert d["case_id"] == CID
    assert d["verdict_sha256"] == hashlib.sha256(
        (store.case_dir(ws, CID) / "verdict.json").read_bytes()).hexdigest()
    assert d["why"]
    assert "standing rule" in res["why"] and on["event_id"] in res["why"]
    # It is given to an agent working on the finding.
    appr = knowledge.approval(ws, rel, data)
    assert appr["approved"] and appr["standing_rule"] and not appr["legacy"]
    assert _given(ws) == [rel]
    assert rel in [r["path"] for r in knowledge.given(ws, "c1")]
    chk = knowledge.check(ws)
    assert chk["given"] == 1 and chk["approved_without_event"] == [] and chk["drafts"] == []


def test_rule_on_is_safe_to_run_twice(ws):
    _on(ws)
    first = _decision(ws)
    rel = first["path"]
    before = (ws / rel).read_bytes(), ledger.workspace_events(ws).read_bytes()
    again = _decision(ws)
    assert again["state"] == "already"
    assert {k: again[k] for k in ("path", "item", "sha256", "approved_under_rule")} == \
        {k: first[k] for k in ("path", "item", "sha256", "approved_under_rule")}
    assert ((ws / rel).read_bytes(), ledger.workspace_events(ws).read_bytes()) == before
    assert _fact_items(ws) == []


def test_unattended_the_rule_still_approves_it(ws, monkeypatch):
    _on(ws)
    monkeypatch.setenv(unattended.ENV, "1")
    res = _decision(ws)
    assert res["item"] is None and res["state"] == "approved"
    assert _fact_items(ws) == [] and _given(ws) == [res["path"]]
    # The owner's own path stays refused unattended.
    with pytest.raises(unattended.Refused):
        knowledge.decide(ws, res["path"], "approve", digest=res["sha256"], who="Pat Owner",
                         source="chat")


def test_an_item_asked_before_the_rule_was_on_is_then_approved_under_it(ws):
    first = _decision(ws)
    assert first["item"] and _state(ws, first["path"]) == "draft"
    _on(ws)
    res = _decision(ws)
    assert res["item"] is None and res["state"] == "approved"
    assert _given(ws) == [res["path"]]
    # The old item is closed: the rule approved what it asked.
    assert inbox.status(ws, {"item_id": first["item"]}) == "handled"
    # The owner's later answer to the old item changes nothing.
    again = knowledge.decide(ws, res["path"], "approve", digest=first["sha256"],
                             who="Pat Owner", source="chat", environ={})
    assert again["state"] == "already"
    assert len(_events(ws, "fact-approved")) == 1


@pytest.mark.parametrize("choice", ["approve", "reject"])
def test_an_answer_the_owner_gave_before_the_rule_comes_first(ws, choice):
    """The owner answered the draft's item while the rule was off, and the
    answer waits to be acted on: the rule does not approve it over them."""
    first = _decision(ws)
    p = inbox.answers_dir(ws) / f"{first['item']}.yaml"     # the owner's file (test only)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"choice: {choice}\nwho: Pat Owner\n")
    _on(ws)
    res = _decision(ws)
    assert res["item"] == first["item"] and "approved_under_rule" not in res
    assert _state(ws, res["path"]) == "draft" and _events(ws, "fact-approved") == []
    out = knowledge.decide(ws, res["path"], choice, digest=first["sha256"], who="Pat Owner",
                           source="inbox", environ={})
    assert out["state"] == ("approved" if choice == "approve" else "deprecated")


# --------------------------------------------------------------------------- #
# With the rule off: exactly as before
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("was_on", [False, True])
def test_rule_off_the_decision_fact_asks_as_before(ws, was_on):
    if was_on:
        _on(ws)
        SR.turn_off(ws, who="Pat Owner", environ={})
    res = _decision(ws)
    assert set(res) == {"path", "item", "sha256", "written", "why_asks"}
    # The rule off is kept as its own short reason (issue #36), and the item
    # shows nothing new: it is as it was before the rule.
    assert res["why_asks"]["gate"] == SR.OFF_GATE and res["why_asks"]["checks"] == []
    assert "Why this asks you" not in Path(inbox.find_item(ws, res["item"])["path"]) \
        .read_text()
    assert res["written"] is True and isinstance(res["item"], str)
    assert _state(ws, res["path"]) == "draft"
    it = inbox.find_item(ws, res["item"])
    assert it["kind"] == knowledge.ITEM_KIND and it["refs"] == [res["path"]]
    assert _events(ws, "fact-approved") == []
    assert _given(ws) == []
    # The owner approves it as always.
    knowledge.decide(ws, res["path"], "approve", digest=res["sha256"], who="Pat Owner",
                     source="chat", environ={})
    assert _given(ws) == [res["path"]]


def test_the_owners_path_never_takes_the_rules_source(ws):
    res = _decision(ws)
    _on(ws)
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.decide(ws, res["path"], "approve", digest=res["sha256"], who=SR.WHO,
                         source=SR.SOURCE, environ={})
    assert _state(ws, res["path"]) == "draft"


# --------------------------------------------------------------------------- #
# Every other fact still asks, with the rule on
# --------------------------------------------------------------------------- #


def test_a_sweep_or_hand_drafted_fact_always_asks(ws):
    _on(ws)
    _case(ws)
    _doc, vsha = _verdict(ws)
    sweep = knowledge.draft(ws, folder="generic", slug="picker-skips", title="Picker skips",
                            type_="gotcha", body="The picker skips pod 0.",
                            source="weekly sweep", author="sweep", by="sweep")
    # Even a hand-drafted decision fact at the finding's own path, naming the
    # verdict's sha256: only draft_decision asks the rule.
    hand = knowledge.draft(ws, folder="cluster", slug=knowledge.decision_slug(CID),
                           title="Verdict by hand", type_="decision", body="By hand.",
                           source=f"case {CID} verdict ({vsha[:12]})", author="Pat",
                           by="agent session", case_id=CID)
    for res in (sweep, hand):
        assert isinstance(res["item"], str), res
        assert _state(ws, res["path"]) == "draft"
    assert len(_fact_items(ws)) == 2
    assert _events(ws, "fact-approved") == []
    assert _given(ws) == []


def test_a_decision_fact_that_does_not_name_the_verdict_asks(ws):
    _on(ws)
    res = _decision(ws, vsha="0" * 64)
    assert isinstance(res["item"], str) and _state(ws, res["path"]) == "draft"
    assert _events(ws, "fact-approved") == []


def test_a_decision_fact_with_no_verdict_file_asks(ws):
    _on(ws)
    case = _case(ws)
    doc = {"level": "project-bug", "goes_to": "llm-d", "reason": "r"}
    res = knowledge.draft_decision(ws, case, doc, by="case-agent", verdict_sha256="a" * 64)
    assert isinstance(res["item"], str) and _state(ws, res["path"]) == "draft"
    assert _events(ws, "fact-approved") == []


def _reopen_moves_the_verdict(ws: Path, n: int = 1) -> None:
    """What a reopen does to the verdict file (stages.set_aside_round): it
    becomes verdict-round-N.json, and the next round writes a new one."""
    d = store.case_dir(ws, CID)
    (d / "verdict.json").replace(d / f"verdict-round-{n}.json")
    (d / "verdict.json").write_text('{"level": "nothing-to-do", "reason": "round 2"}\n')


def test_an_earlier_rounds_decision_fact_still_stands_after_a_reopen(ws):
    _on(ws)
    res = _decision(ws)
    _reopen_moves_the_verdict(ws)
    appr = knowledge.approval(ws, res["path"], (ws / res["path"]).read_bytes())
    assert appr["approved"] and appr["standing_rule"], appr
    assert knowledge.check(ws)["approved_without_event"] == []
    assert _given(ws) == [res["path"]]


def test_an_earlier_rounds_fact_stands_only_on_its_own_rounds_verdict(ws):
    _on(ws)
    res = _decision(ws)
    _reopen_moves_the_verdict(ws, n=2)          # not round 1's file
    _not_given(ws, res["path"])


def test_an_earlier_rounds_fact_falls_when_its_set_aside_verdict_changes(ws):
    _on(ws)
    res = _decision(ws)
    _reopen_moves_the_verdict(ws)
    p = store.case_dir(ws, CID) / "verdict-round-1.json"
    p.write_text(p.read_text().replace("pod 0", "pod 1"))
    _not_given(ws, res["path"])


# --------------------------------------------------------------------------- #
# A forged approval under the rule gives nothing out
# --------------------------------------------------------------------------- #


def _forge(ws: Path, rel: str, *, rule_event, case_id=CID, who=SR.WHO, at=None,
           vsha=None) -> None:
    """Turn a draft's state to approved and write a standing-rule
    fact-approved event for it by hand, as a careless agent might."""
    p = ws / rel
    draft = p.read_bytes()
    p.write_text(knowledge._set_state(draft.decode(), "approved"))
    if vsha is None:
        vsha = hashlib.sha256((store.case_dir(ws, CID) / "verdict.json").read_bytes()
                              ).hexdigest()
    ev = ledger.make("fact-approved", who=who, source=SR.SOURCE, cluster_id="c1",
                     pool_id=ledger.CLUSTER, key=["forged", rel], at=at,
                     detail={"fact": rel, "slug": p.stem, "state": "approved",
                             "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                             "draft_sha256": hashlib.sha256(draft).hexdigest(),
                             "rule_event": rule_event, "case_id": case_id,
                             "verdict_sha256": vsha, "step": SR.DECISION_FACT})
    ledger.append(ledger.workspace_events(ws), [ev])


def _not_given(ws: Path, rel: str) -> None:
    appr = knowledge.approval(ws, rel, (ws / rel).read_bytes())
    assert appr["approved"] is False and "standing rule" in appr["why"], appr
    assert _given(ws) == []
    assert rel in knowledge.check(ws)["approved_without_event"]


def test_forged_unknown_rule_event_gives_nothing(ws):
    res = _decision(ws)                         # rule off: a draft
    _forge(ws, res["path"], rule_event="nope")
    _not_given(ws, res["path"])


def test_forged_without_the_rule_ever_on_gives_nothing(ws):
    res = _decision(ws)
    _forge(ws, res["path"], rule_event=None)
    _not_given(ws, res["path"])


def test_forged_after_the_rule_was_turned_off_gives_nothing(ws):
    res = _decision(ws)
    on = _on(ws)
    SR.turn_off(ws, who="Pat Owner", environ={})
    _forge(ws, res["path"], rule_event=on["event_id"], at=LATER)
    _not_given(ws, res["path"])


def test_forged_for_a_fact_that_is_not_the_findings_decision_fact(ws):
    on = _on(ws)
    _case(ws)
    _doc, vsha = _verdict(ws)
    # A gotcha fact in the cluster folder, the event naming the finding.
    other = knowledge.draft(ws, folder="cluster", slug="other", title="Other",
                            type_="gotcha", body="Body.", source=f"verdict ({vsha[:12]})",
                            author="a", by="a")
    _forge(ws, other["path"], rule_event=on["event_id"])
    _not_given(ws, other["path"])


def test_forged_for_a_non_decision_fact_at_the_decision_path(ws):
    on = _on(ws)
    _case(ws)
    _doc, vsha = _verdict(ws)
    hand = knowledge.draft(ws, folder="cluster", slug=knowledge.decision_slug(CID),
                           title="Not a decision", type_="gotcha", body="Body.",
                           source=f"case {CID} verdict ({vsha[:12]})", author="a", by="a")
    _forge(ws, hand["path"], rule_event=on["event_id"])
    _not_given(ws, hand["path"])


def test_forged_naming_another_finding_gives_nothing(ws):
    on = _on(ws)
    res = _decision(ws, vsha="0" * 64)          # asks: its source names no real verdict
    _forge(ws, res["path"], rule_event=on["event_id"], case_id="p1-20261124-other")
    _not_given(ws, res["path"])


def test_forged_with_a_verdict_the_fact_does_not_name_gives_nothing(ws):
    on = _on(ws)
    res = _decision(ws, vsha="0" * 64)
    _forge(ws, res["path"], rule_event=on["event_id"])      # names the real verdict sha
    _not_given(ws, res["path"])


def test_forged_with_a_person_as_who_gives_nothing(ws):
    res = _decision(ws)                         # rule off: a draft naming the real verdict
    on = _on(ws)
    _forge(ws, res["path"], rule_event=on["event_id"], who="Pat Owner")
    _not_given(ws, res["path"])


def test_forged_with_a_made_up_verdict_sha_gives_nothing(ws):
    on = _on(ws)
    res = _decision(ws, vsha="0" * 64)          # asks: its source names no real verdict
    _forge(ws, res["path"], rule_event=on["event_id"], vsha="0" * 64)
    _not_given(ws, res["path"])


def test_a_well_formed_rule_approval_counts(ws):
    """The control for the forged cases above: the same hand-written event,
    with every part right, is taken (so each test above fails on its one
    wrong part)."""
    res = _decision(ws)
    on = _on(ws)
    _forge(ws, res["path"], rule_event=on["event_id"])
    assert knowledge.approval(ws, res["path"], (ws / res["path"]).read_bytes())["approved"]
    assert _given(ws) == [res["path"]]


def test_a_fact_changed_after_its_approval_under_the_rule_gives_nothing(ws):
    _on(ws)
    res = _decision(ws)
    p = ws / res["path"]
    p.write_text(p.read_text().replace("the picker skips pod 0", "the picker is fine"))
    _not_given(ws, res["path"])
    # And it is not taken as "already approved" on the next run.
    with pytest.raises(knowledge.KnowledgeError):
        _decision(ws)


# --------------------------------------------------------------------------- #
# Turning the rule off later
# --------------------------------------------------------------------------- #


def test_turning_the_rule_off_later_keeps_an_approval_given_while_on(ws):
    _on(ws)
    res = _decision(ws)
    SR.turn_off(ws, who="Pat Owner", environ={}, at=LATER)
    assert SR.state(ws)["on"] is False
    appr = knowledge.approval(ws, res["path"], (ws / res["path"]).read_bytes())
    assert appr["approved"] is True
    assert _given(ws) == [res["path"]]
    # The next run of the same verdict changes nothing and asks nothing.
    again = _decision(ws)
    assert again["state"] == "already" and again["item"] is None
    assert _fact_items(ws) == []


# --------------------------------------------------------------------------- #
# Through the verdict step
# --------------------------------------------------------------------------- #


def test_a_verdict_under_the_rule_gives_its_decision_fact_to_the_next_agent(world):
    from ascender.cases import stages
    from test_phase4_cases import _final_answer
    w = world
    _final_answer(w)
    on = SR.turn_on(w.ws, who="Pat Owner", environ={})["event"]
    res = stages.verdict(w.ws, w.case_id, level="project-bug",
                         reason="the picker skips pod 0", by="case-agent",
                         conditions={"flag:--max-num-seqs": "256"}, workaround=True,
                         tools=w.tools())
    row = res["decision_fact"]
    assert row["path"] == f"knowledge/cluster/decision-{w.case_id}.md"
    assert row["item"] is None
    assert _state(w.ws, row["path"]) == "approved"
    assert _fact_items(w.ws) == []
    [ev] = _events(w.ws, "fact-approved")
    assert ev["source"] == SR.SOURCE and ev["detail"]["rule_event"] == on["event_id"]
    # The case's row says why there is no item: approved under the rule.
    assert (row["approved_under_rule"], row["source"]) == (ev["event_id"], SR.SOURCE)
    case = store.LocalWorkQueue(w.ws).get(w.case_id)
    assert case["verdict"]["decision_fact"] == row
    assert [f["path"] for f in memory.local(w.ws).for_case(case)["facts"]] == [row["path"]]
    again = stages.verdict(w.ws, w.case_id, level="project-bug",
                           reason="the picker skips pod 0", by="case-agent",
                           conditions={"flag:--max-num-seqs": "256"}, workaround=True,
                           tools=w.tools())
    assert again["state"] == "already" and again["decision_fact"] == row
    assert len(_events(w.ws, "fact-approved")) == 1
