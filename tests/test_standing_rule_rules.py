"""A sweep rule under the standing rule (findings guide design, owner
2026-11-25, "Facts and rules"): a rule draft whose replay ran on every
stored day with no day left unrecorded is approved by Ascender, recorded
with source standing-rule and the event that turned the rule on. An
incomplete replay, a day stored since, or the rule off still asks the owner
as before; a promotion to the shared library always asks.

On a made-up scratch workspace (tests/made_up_cluster.py), offline. The
owner's choices here (turning the rule on, an answer) are test stand-ins.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
from ascender import inbox, knowledge, ledger, standing_rule as SR, unattended
from ascender.recorder import lists
from ascender.rules import drafts, promote, replay, sweep
from detectors.core import facts

POOL = "alpha"
DAY2, DAY3 = "2026-11-18", "2026-11-19"
NAME = "preemptions-any"
RULE_ID = "made-up-preemptions-any"
FIT = {"state": "on", "why": "a made-up draft: any preemption is worth a look",
       "threshold_source": "hand_picked", "threshold_note": "any preemption",
       "levels": {"warn_above": 0}}
#: A question no stored day saved: its replay leaves every day unrecorded.
UNSAVED = "sum(increase(vllm:num_preemptions_total{$VLLM_SELECTOR}[$LOOKBACK])) * 3"
SAY = dict(measures="Any preemption in the lookback.", serves=["latency", "cost"])


def _copy_day(ws, src_day, day):
    src, dst = ws / "snapshots" / src_day, ws / "snapshots" / day
    shutil.copytree(src, dst)
    old, new = mu.MOMENT, f"{day}T23:59:59Z"
    for p in (dst / "replies" / "replies.jsonl", dst / "manifest.json"):
        p.write_text(p.read_text(encoding="utf-8").replace(old, new).replace(src_day, day),
                     encoding="utf-8")
    return dst


def _rule(**over):
    """The pack's preemptions rule under a new ID: its questions are the pack
    rule's, so every stored day saved their replies."""
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == "preemptions":
                r = dict(r, id=RULE_ID, title="Any preemption (a made-up cluster rule)",
                         tags=["waste", "made-up"])
                r.pop("requires", None)
                r.update(over)
                return r
    raise KeyError("preemptions")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("standing-rule-rules")
        ws = tmp / "ws"
        mu.build(ws, lists.DEFAULT_DETECTORS, tmp / "discover")
        _copy_day(ws, mu.DAY, DAY2)
        return ws
    finally:
        mp.undo()


@pytest.fixture
def ws(built, tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH", unattended.ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    # Never the repo's rules/generic/ from a test.
    monkeypatch.setattr(promote, "GENERIC", tmp_path / "repo-generic")
    w = tmp_path / "ws"
    shutil.copytree(built, w)
    return w


def _on(ws):
    return SR.turn_on(ws, who="Pat Owner", environ={})["event"]


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _items(ws, kind=drafts.ITEM_KIND):
    return [i for i in inbox.items(ws) if i.get("kind") == kind]


def _draft(ws, **over):
    return drafts.write(ws, NAME, rules=[_rule(**over)], fits={POOL: {RULE_ID: FIT}})


def _fit_has_rule(ws):
    return RULE_ID in yaml.safe_load(facts.fitted_path(ws).read_text())["pools"][POOL]["rules"]


# --------------------------------------------------------------------------- #
# Approved under the rule
# --------------------------------------------------------------------------- #


def test_a_clean_replay_on_every_stored_day_is_approved_with_no_item(ws):
    on = _on(ws)
    d = _draft(ws)
    res = drafts.propose(ws, NAME, by="sweep-agent")
    assert res["complete"] and res["replays"][POOL]["days"] == [mu.DAY, DAY2]
    assert res["item"] is None and _items(ws) == []
    assert res["approval"]["state"] == "approved"
    assert "under the standing rule" in res["standing_rule"]
    [ev] = _events(ws, "rule-approved")
    assert ev["event_id"] == res["approval"]["event"]
    assert ev["source"] == SR.SOURCE == "standing-rule" and ev["who"] == "ascender"
    det = ev["detail"]
    assert det["rule_event"] == on["event_id"] and det["rule_by"] == "Pat Owner"
    assert det["rule_on_at"] == on["at"] and det["step"] == SR.SWEEP_RULE
    assert det["item"] is None and det["sha256"] == res["sha256"]
    assert "replayed cleanly" in det["why"]
    # The same writes as the owner's approval.
    approved = ws / "rules" / "approved" / f"{NAME}.yaml"
    text = approved.read_text()
    assert text.startswith("# Approved by Ascender under the standing rule Pat Owner")
    assert on["event_id"] in text and res["sha256"] in text
    assert [r["id"] for r in yaml.safe_load(text)] == [RULE_ID]
    assert det["approved_sha256"] == hashlib.sha256(approved.read_bytes()).hexdigest()
    assert _fit_has_rule(ws)
    assert det["fitted_sha256"] == hashlib.sha256(facts.fitted_path(ws).read_bytes()).hexdigest()
    assert det["fitted_before_sha256"] != det["fitted_sha256"]
    assert drafts.status(ws) == [{"name": NAME, "folder": d["folder"], "sha256": res["sha256"],
                                  "state": "approved by Ascender under the standing rule"}]
    # Counted as approved: the draft is not rewritten, the owner's approval is "already".
    assert drafts._approved(ws, NAME)["event_id"] == ev["event_id"]
    with pytest.raises(drafts.DraftError, match="is approved"):
        _draft(ws)
    assert drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery",
                         source="chat", environ={})["state"] == "already"
    # The owner's path still refuses any other source, the rule's included.
    with pytest.raises(drafts.DraftError, match="only the owner"):
        drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="ascender",
                      source=SR.SOURCE)
    # Safe twice: nothing new.
    ftext = facts.fitted_path(ws).read_text()
    again = drafts.propose(ws, NAME, by="sweep-agent")
    assert again["item"] is None and again["approval"]["state"] == "already"
    assert len(_events(ws, "rule-approved")) == 1 and _items(ws) == []
    assert facts.fitted_path(ws).read_text() == ftext and approved.read_text() == text


def test_unattended_the_rule_still_approves_a_clean_replay(ws, monkeypatch):
    on = _on(ws)
    monkeypatch.setenv(unattended.ENV, "1")
    _draft(ws)
    res = drafts.propose(ws, NAME, by="sweep-agent")
    assert res["item"] is None and res["approval"]["state"] == "approved"
    [ev] = _events(ws, "rule-approved")
    assert ev["source"] == "standing-rule" and ev["detail"]["rule_event"] == on["event_id"]
    # Turning the rule on or off is still the owner's, and refused unattended.
    with pytest.raises(unattended.Refused):
        SR.turn_off(ws, who="Pat Owner")


# --------------------------------------------------------------------------- #
# Still asks the owner
# --------------------------------------------------------------------------- #


def test_an_incomplete_replay_is_not_approved_and_asks_as_before(ws):
    _on(ws)
    _draft(ws, query=UNSAVED, guards=[])
    res = drafts.propose(ws, NAME, by="sweep-agent")
    assert not res["complete"]
    assert res["approval"] is None and res["item"]
    assert res["standing_rule"].startswith("asks you:") and "not complete" in \
        res["standing_rule"]
    item = inbox.find_item(ws, res["item"])
    assert item["kind"] == "rule-approval"
    assert "NOT COMPLETE" in Path(item["path"]).read_text()
    assert _events(ws, "rule-approved") == []
    assert facts.approved_rules_dir(ws) is None and not _fit_has_rule(ws)
    assert drafts.status(ws)[0]["state"] == "draft"


def test_a_day_stored_after_the_replay_is_not_approved_until_it_replays_again(ws):
    d = _draft(ws)
    first = drafts.propose(ws, NAME, by="sweep-agent")     # the rule is off: asks
    assert first["item"] and first["approval"] is None
    _on(ws)
    _copy_day(ws, mu.DAY, DAY3)                            # a day stored since the replay
    dr = drafts.load(ws, NAME)
    got = drafts._under_rule(ws, dr, by="sweep-agent")
    assert got["approval"] is None
    assert "did not run on every stored day" in got["why"]
    assert _events(ws, "rule-approved") == [] and facts.approved_rules_dir(ws) is None
    # Proposing again replays on every day stored now; clean, so the rule
    # approves it, and the item that asked is marked handled.
    res = drafts.propose(ws, NAME, by="sweep-agent")
    assert res["replays"][POOL]["days"] == [mu.DAY, DAY2, DAY3]
    assert res["item"] is None and res["approval"]["state"] == "approved"
    assert inbox.status(ws, {"item_id": first["item"]}) == "handled"
    assert "standing rule" in inbox.handled(ws)[first["item"]]["result"]
    assert drafts.status(ws)[0]["folder"] == d["folder"]


def test_with_the_rule_off_propose_asks_exactly_as_before(ws):
    _draft(ws)
    res = drafts.propose(ws, NAME, by="sweep-agent")
    assert res["complete"] and res["item"] and res["approval"] is None
    assert "off" in res["standing_rule"]
    assert _events(ws, "rule-approved") == [] and facts.approved_rules_dir(ws) is None
    # Turned on, then off: still asks.
    _on(ws)
    SR.turn_off(ws, who="Pat Owner", environ={})
    again = drafts.propose(ws, NAME, by="sweep-agent")
    assert again["item"] == res["item"] and again["approval"] is None
    assert _events(ws, "rule-approved") == []
    # The owner approves, as before.
    out = drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
                        environ={})
    assert out["state"] == "approved"
    [ev] = _events(ws, "rule-approved")
    assert ev["source"] == "chat" and ev["who"] == "Avery" and "rule_event" not in ev["detail"]
    assert (ws / "rules" / "approved" / f"{NAME}.yaml").read_text().startswith(
        "# Approved by Avery (chat)")
    assert drafts.status(ws)[0]["state"] == "approved"


def test_the_owners_own_say_comes_first(ws):
    _draft(ws)
    res = drafts.propose(ws, NAME, by="sweep-agent")
    p = inbox.answers_dir(ws) / f"{res['item']}.yaml"     # the owner's file (test only)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("choice: reject\nwho: Avery\n")
    _on(ws)
    waits = drafts.propose(ws, NAME, by="sweep-agent")
    assert waits["approval"] is None and "your answer to item" in waits["standing_rule"]
    drafts.decide(ws, NAME, "reject", digest=res["sha256"], who="Avery", source="chat",
                  environ={})
    p.unlink()
    rejected = drafts.propose(ws, NAME, by="sweep-agent")
    assert rejected["approval"] is None and "you rejected" in rejected["standing_rule"]
    assert _events(ws, "rule-approved") == [] and facts.approved_rules_dir(ws) is None


def test_a_standing_rule_approval_that_does_not_stand_is_not_counted(ws):
    on = _on(ws)
    _draft(ws)
    digest = drafts.sha(drafts.folder(ws, NAME))

    def forged(rule_event, at):
        return ledger.make("rule-approved", who="ascender", source="standing-rule",
                           cluster_id="madeup", pool_id=POOL, at=at,
                           key=["forged", rule_event, at],
                           detail={"name": NAME, "sha256": digest, "rule_event": rule_event})

    fake_on = ledger.make(SR.ON, who="Pat Owner", source="agent", cluster_id="madeup",
                          pool_id=ledger.CLUSTER, detail={"steps": list(SR.STEPS)})
    ledger.append(ledger.workspace_events(ws), [
        fake_on,
        forged("no-such-event", "2026-11-25T12:00:00Z"),
        forged(fake_on["event_id"], "2099-01-01T00:00:00Z"),
        forged(on["event_id"], "2000-01-01T00:00:00Z")])     # before the rule was on
    assert drafts._approved(ws, NAME) is None
    assert drafts.status(ws)[0]["state"] == "draft"
    # After the rule is turned off, an approval naming the old on-event does not stand.
    off = SR.turn_off(ws, who="Pat Owner", environ={})["event"]
    ledger.append(ledger.workspace_events(ws), [forged(on["event_id"], "2099-01-02T00:00:00Z")])
    assert off["at"] < "2099" and drafts._approved(ws, NAME) is None
    # None of them blocks the owner, who still decides as before.
    assert drafts.decide(ws, NAME, "reject", digest=digest, who="Avery", source="chat",
                         environ={})["state"] == "rejected"


# --------------------------------------------------------------------------- #
# The sweep's check
# --------------------------------------------------------------------------- #


def _sweep(ws):
    _on(ws)                                   # before the sweep: the owner's choice
    return sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]


def test_a_sweep_whose_draft_the_rule_approved_passes_finish(ws):
    run = _sweep(ws)
    _draft(ws)
    res = drafts.propose(ws, NAME, by="sweep-agent")
    assert res["approval"]["state"] == "approved"
    # A fact the sweep drafts still asks the owner: a draft, with its item.
    fact = knowledge.draft(ws, folder="generic", slug="preemptions-are-waste", title="T",
                           type_="gotcha", body="Any preemption wastes the work done so far.",
                           source="sweep", author="sweep-agent", by="sweep-agent",
                           tags=["vllm"], conditions=None)
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"], doc["not_allowed"]
    assert doc["not_allowed"] == [] and doc["rule_drafts"] == [NAME]
    [r] = doc["approved_under_rule"]
    assert r["name"] == NAME and r["event"] == res["approval"]["event"]
    assert r["approved_file"] == f"rules/approved/{NAME}.yaml"
    assert doc["draft_facts"] == [fact["path"]]
    meta, _b, _err = knowledge.split((ws / fact["path"]).read_text())
    assert meta["state"] == "draft"
    assert [i["kind"] for i in inbox.items(ws)] == ["fact-approval"]
    assert _events(ws, "fact-approved") == []
    checked = json.loads((ws / run / "checked.json").read_text())
    assert checked["approved_under_rule"] == doc["approved_under_rule"]
    [chk] = _events(ws, "sweep-checked")
    assert chk["detail"]["approved_under_rule"][0]["name"] == NAME


def test_any_other_approval_or_approved_file_change_is_still_not_allowed(ws):
    run = _sweep(ws)
    # The agent edits rules/fitted.yaml before proposing: the rule's insert
    # then does not start from what the sweep found.
    fp = facts.fitted_path(ws)
    fp.write_text(fp.read_text() + "# an agent's edit\n")
    _draft(ws)
    assert drafts.propose(ws, NAME, by="sweep-agent")["approval"]["state"] == "approved"
    # Another approved file, and an approval event the rule did not give.
    (ws / "rules" / "approved" / "other.yaml").write_text("[]\n")
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-approved", who="ascender", source="standing-rule", cluster_id="madeup",
        pool_id=POOL, key=["forged"], detail={"name": "other", "rule_event": "nope"})])
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"] is False
    bad = "\n".join(doc["not_allowed"])
    assert "rules/fitted.yaml: changed" in bad
    assert "rules/approved/other.yaml: added" in bad
    assert "rule-approved by ascender (standing-rule)" in bad
    assert f"rules/approved/{NAME}.yaml" not in bad
    assert [r["name"] for r in doc["approved_under_rule"]] == [NAME]


def test_finish_judges_the_replay_again_and_refuses_one_that_is_not_clean(ws, monkeypatch):
    """A draft whose replay left days unrecorded carries a well-formed
    approval under the rule (approved file, fitted.yaml insert, the event
    naming the real on-event, every sha256 right), as if written by hand or
    by a broken check. finish asks standing_rule.check_sweep_rule again on
    what is there now, so it is not allowed (step 2 review)."""
    run = _sweep(ws)
    _draft(ws, query=UNSAVED, guards=[])
    real = SR.check_sweep_rule
    with monkeypatch.context() as m:
        # Stand-in for a check that said yes wrongly: only during propose.
        m.setattr(SR, "check_sweep_rule",
                  lambda w, **kw: SR._with(SR.covers(w, SR.SWEEP_RULE), "forged clean"))
        res = drafts.propose(ws, NAME, by="sweep-agent")
    assert SR.check_sweep_rule is real
    assert not res["complete"] and res["approval"]["state"] == "approved", res
    [ev] = _events(ws, "rule-approved")
    assert ev["source"] == "standing-rule" and drafts.by_rule(ws, ev)
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"] is False and doc["approved_under_rule"] == []
    bad = "\n".join(doc["not_allowed"])
    assert f"rules/approved/{NAME}.yaml" in bad
    assert "rule-approved by ascender (standing-rule)" in bad


def test_an_approved_file_changed_during_a_sweep_is_not_allowed(ws):
    _on(ws)
    _draft(ws)
    drafts.propose(ws, NAME, by="sweep-agent")               # rule on: approved, before
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    # The approved file is replaced during the sweep: the event's sha256 no longer holds.
    ap = ws / "rules" / "approved" / f"{NAME}.yaml"
    ap.write_text(ap.read_text() + "# changed\n")
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"] is False and doc["approved_under_rule"] == []
    assert f"rules/approved/{NAME}.yaml: changed" in "\n".join(doc["not_allowed"])


# --------------------------------------------------------------------------- #
# A promotion always asks
# --------------------------------------------------------------------------- #


def test_a_rule_promotion_always_asks_with_the_rule_on(ws):
    _on(ws)
    _draft(ws)
    ok = drafts.propose(ws, NAME, by="sweep-agent")["approval"]
    res = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    item = inbox.find_item(ws, res["item"])
    assert item["kind"] == promote.ITEM_KIND
    assert res["evidence"]["approved_by_event"] == ok["event"]
    assert _events(ws, "rule-promoted") == []
    assert not promote.promoted_path(RULE_ID).exists()
    with pytest.raises(promote.PromoteError, match="only the owner"):
        promote.decide(ws, RULE_ID, "approve", digest=res["sha256"], who="ascender",
                       source=SR.SOURCE)
    with pytest.raises(unattended.Refused):
        promote.decide(ws, RULE_ID, "approve", digest=res["sha256"], who="Avery",
                       source="chat", environ={unattended.ENV: "1"})
    assert _events(ws, "rule-promoted") == [] and not promote.promoted_path(RULE_ID).exists()


def test_rules_propose_says_the_rule_approved_it_and_names_the_rule_event(ws, capsys):
    """`ascender rules propose` prints the approval under the rule (no item),
    and, with the rule off, the owner's item as before."""
    from ascender import cli
    _draft(ws)
    assert cli.main(["rules", "propose", NAME, "--by", "sweep-agent",
                     "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert "the owner's item: " in out and "under the standing rule" not in out
    assert len(_items(ws)) == 1
    on = _on(ws)
    assert cli.main(["rules", "propose", NAME, "--by", "sweep-agent",
                     "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert "approved by Ascender under the standing rule" in out
    assert f"the rule's event {on['event_id']}" in out and "the owner's item" not in out
