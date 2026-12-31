"""Phase 8: a cluster rule that proved useful is proposed for the generic
library, and goes there only with the owner's approval.

Done when: the promote path works with an owner approval. On a made-up
scratch workspace (tests/made_up_cluster.py), offline. The promoted file is
written to a temp folder, never to the repo; the owner's answers here are
test stand-ins (A3).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
from ascender import cli, inbox, ledger, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.rules import drafts, promote, replay
from detectors.core import facts

POOL = "alpha"
RULE_ID = "made-up-preemptions-any"
FIT = {"state": "on", "why": "a made-up rule: any preemption is worth a look",
       "threshold_source": "hand_picked", "threshold_note": "any preemption",
       "levels": {"warn_above": 0}}
SAY = dict(measures="Any preemption in the lookback.", serves=["latency", "cost"])


def _pack_rule(rule_id):
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == rule_id:
                return r
    raise KeyError(rule_id)


def _rule(**over):
    r = dict(_pack_rule("preemptions"), id=RULE_ID, title="Any preemption (made-up)",
             tags=["waste"])
    r.pop("requires", None)
    r.update(over)
    return r


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH", unattended.ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    # Never the repo's rules/generic/ from a test.
    monkeypatch.setattr(promote, "GENERIC", tmp_path / "repo-generic")
    w = tmp_path / "ws"
    mu.write_workspace(w)
    return w


def _approve_by_hand(ws, rule=None):
    """The rule in rules/approved/ and its fit in fitted.yaml, as an owner's
    approval leaves them."""
    rule = rule or _rule()
    d = ws / "rules" / "approved"
    d.mkdir(parents=True, exist_ok=True)
    (d / "made-up.yaml").write_text(yaml.safe_dump([rule], sort_keys=False))
    fp = facts.fitted_path(ws)
    fp.write_text(drafts.merge_fit_text(fp.read_text(), {POOL: {rule["id"]: FIT}}))


def _verdicts(ws, day, verdict):
    p = ws / "snapshots" / day / "verdict" / POOL / "rule_pack" / "verdicts.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"verdicts": [{"id": RULE_ID, "verdict": verdict}]}))


def _case(ws, cid, level):
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=cid, cluster_id="madeup", pool_id=POOL,
                       namespace="shared-serving", title="t", cause_label="x",
                       baseline={"snapshot_id": "2026-11-17"},
                       goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                       opened_by="test", opened_from="signals")
    c["signals"] = [{"fingerprint": f"sig-{cid}",
                     "key": {"source": "rule_pack", "rule": RULE_ID, "component": "vllm"}}]
    q.save(c)
    vp = store.case_dir(ws, cid) / stages.VERDICT_FILE
    vp.write_text(json.dumps({"level": level}))


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _answer(ws, iid, choice):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"       # the owner's file (test only)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"choice: {choice}\nwho: Avery\n")


def test_the_promote_path_works_with_an_owner_approval(ws):
    _approve_by_hand(ws)
    for day, v in (("2026-11-17", "ok"), ("2026-11-18", "warn"), ("2026-11-19", "warn")):
        _verdicts(ws, day, v)
    _case(ws, "alpha-20261118-a", "deployment-config")
    res = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    # The draft: the rule and its library entry, worked out from its questions.
    p = ws / res["draft"]
    assert res["draft"] == f"rules/drafts/promote-{RULE_ID}/promotion.yaml"
    doc = yaml.safe_load(p.read_text())
    entry = doc["library_entry"]
    pack = promote.questions_of(doc["rule"])
    assert set(entry["needs"]) == pack["value"] and entry["needs"]
    assert entry["serves"] == ["latency", "cost"]
    assert entry["default"]["levels"] == {"warn_above": 0}
    assert "not targets" in entry["default"]["note"]
    assert promote.check_entry(doc["rule"], entry, doc["metrics_to_add"],
                               promote.lib_mod.load()) == []
    # It names nothing of the watched cluster; the evidence, which does, stays here.
    assert promote.named(p.read_text(), promote.watched_names(ws)) == []
    ev = json.loads((p.parent / "evidence.json").read_text())
    assert ev["pools"][POOL]["fired_on"] == ["2026-11-18", "2026-11-19"]
    assert ev["pools"][POOL]["days_judged"] == 3
    assert ev["cases_with_a_verdict_to_act_on"] == ["alpha-20261118-a"]
    [drafted] = _events(ws, "rule-promotion-drafted")
    assert drafted["source"] == "agent" and drafted["detail"]["sha256"] == res["sha256"]
    item = inbox.find_item(ws, res["item"])
    assert item["kind"] == "rule-promotion"
    text = Path(item["path"]).read_text()
    assert f"Draft sha256: `{res['sha256']}`" in text and "not targets" in text
    assert "no rule-approved event names it" in text
    # Safe twice.
    again = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    assert again["item"] == res["item"] and len(_events(ws, "rule-promotion-drafted")) == 1
    # Only the owner approves.
    with pytest.raises(unattended.Refused):
        promote.decide(ws, RULE_ID, "approve", digest=res["sha256"], who="Avery",
                       source="chat", environ={"ASCENDER_UNATTENDED": "1"})
    with pytest.raises(promote.PromoteError, match="only the owner"):
        promote.decide(ws, RULE_ID, "approve", digest=res["sha256"], who="x", source="agent")
    with pytest.raises(promote.PromoteError, match="changed since it was asked"):
        promote.decide(ws, RULE_ID, "approve", digest="0" * 12, who="Avery", source="chat",
                       environ={})
    target = promote.promoted_path(RULE_ID)
    assert not target.exists()
    # The owner answers in the inbox; apply acts on it, even unattended.
    _answer(ws, res["item"], "approve")
    out = apply_mod.apply(ws, tools=None, out=lambda s: None,
                          environ={"ASCENDER_UNATTENDED": "1"})
    assert out["left"] == [], out
    assert target.read_text() == p.read_text()
    assert target.parent.parent == promote.GENERIC
    [ok] = _events(ws, "rule-promoted")
    assert ok["source"] == "inbox" and ok["who"] == "Avery" and ok["detail"]["item"] == res["item"]
    assert promote.check_promoted() == []
    # Twice: nothing new.
    assert apply_mod.apply(ws, tools=None, out=lambda s: None) == {"done": [], "left": []}
    assert promote.decide(ws, RULE_ID, "approve", digest=res["sha256"][:12], who="Avery",
                          source="chat", environ={})["state"] == "already"
    assert len(_events(ws, "rule-promoted")) == 1
    with pytest.raises(promote.PromoteError, match="promoted already"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)


def test_only_an_approved_cluster_rule_that_names_no_cluster_is_promoted(ws):
    with pytest.raises(promote.PromoteError, match="not in rules/approved"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    with pytest.raises(promote.PromoteError, match="rule pack rule already"):
        promote.propose(ws, "preemptions", by="agent-x", **SAY)
    q = 'sum(increase(vllm:num_preemptions_total{namespace="shared-serving"}[$LOOKBACK]))'
    _approve_by_hand(ws, _rule(query=q, guards=[]))
    with pytest.raises(promote.PromoteError, match="names the watched cluster .*shared-serving"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    assert not (ws / "rules" / "drafts").exists()
    (ws / "rules" / "approved" / "made-up.yaml").write_text(yaml.safe_dump([_rule()]))
    with pytest.raises(promote.PromoteError, match="serves"):
        promote.propose(ws, RULE_ID, by="agent-x", measures="x", serves=["happiness"])


def _set_cluster(ws, *, alpha_label=None, gamma_namespace=None):
    """Change the made-up cluster.yaml: alpha's server label value, gamma's
    namespace."""
    p = ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    for pool in doc["pools"]:
        if pool["id"] == "alpha" and alpha_label:
            pool["server_label"]["value"] = alpha_label
        if pool["id"] == "gamma" and gamma_namespace:
            pool["namespace"] = gamma_namespace
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


def _role_query(matcher):
    return f"sum(increase(vllm:num_preemptions_total{{$VLLM_SELECTOR, {matcher}}}[$LOOKBACK]))"


@pytest.mark.parametrize("label, matcher", [
    ("decode", '$ROLE_LABEL="decode"'),
    ("prefill", '$ROLE_LABEL="prefill"'),
    ("prefill", '$ROLE_LABEL=~"prefill|decode"'),
    ("decode", '$ROLE_LABEL=~"prefill|decode"'),
])
def test_a_role_word_server_label_is_not_a_cluster_name(ws, label, matcher):
    # Issue #437: a pool whose server label value is a role word.
    _set_cluster(ws, alpha_label=label)
    assert label in promote.watched_names(ws)
    _approve_by_hand(ws, _rule(query=_role_query(matcher),
                               title=f"Any preemption on {label} pods",
                               notes=f"{label} servers evict work under load"))
    res = promote.propose(ws, RULE_ID, by="agent-x",
                          measures=f"Preemptions on the {label} servers.",
                          serves=["latency"])
    text = (ws / res["draft"]).read_text()
    assert promote.named_in_promotion(text, promote.watched_names(ws)) == []
    out = promote.decide(ws, RULE_ID, "approve", digest=res["sha256"], who="Avery",
                         source="chat", environ={})
    assert out["state"] != "already"
    assert promote.promoted_path(RULE_ID).read_text() == text


def test_a_role_word_on_another_label_is_still_a_cluster_name(ws):
    _set_cluster(ws, alpha_label="decode")
    _approve_by_hand(ws, _rule(query=_role_query('phase="decode"')))
    with pytest.raises(promote.PromoteError, match=r"names the watched cluster \(decode\)"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    _approve_by_hand(ws, _rule(query=_role_query('phase=~"prefill|decode"')))
    with pytest.raises(promote.PromoteError, match=r"names the watched cluster \(decode\)"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    # The same check when the owner approves: a draft changed to name it.
    _approve_by_hand(ws, _rule(query=_role_query('$ROLE_LABEL="decode"')))
    res = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    p = ws / res["draft"]
    p.write_text(p.read_text().replace('$ROLE_LABEL="decode"', 'phase="decode"'))
    with pytest.raises(promote.PromoteError, match=r"names the watched cluster \(decode\)"):
        promote.decide(ws, RULE_ID, "approve", digest=promote.sha(p), who="Avery",
                       source="chat", environ={})
    assert not promote.promoted_path(RULE_ID).exists()


def test_a_real_cluster_name_of_letters_only_is_still_refused(ws):
    _set_cluster(ws, alpha_label="decode", gamma_namespace="gammaserving")
    _approve_by_hand(ws, _rule(title="Any preemption in gammaserving"))
    with pytest.raises(promote.PromoteError, match="names the watched cluster .*gammaserving"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    _approve_by_hand(ws, _rule(query=_role_query('namespace="gammaserving"')))
    with pytest.raises(promote.PromoteError, match="names the watched cluster .*gammaserving"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    # Not a role word: still refused in plain words.
    _set_cluster(ws, alpha_label="guide")
    _approve_by_hand(ws, _rule(title="Any preemption on guide pods"))
    with pytest.raises(promote.PromoteError, match=r"names the watched cluster \(guide\)"):
        promote.propose(ws, RULE_ID, by="agent-x", **SAY)


def test_the_owner_declines_in_chat_and_nothing_is_written(ws, capsys):
    _approve_by_hand(ws)
    res = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    assert cli.main(["rules", "promotion", "decline", RULE_ID, "--digest", res["sha256"][:12],
                     "--who", "Avery", "--workspace", str(ws)]) == 0
    assert "declined" in capsys.readouterr().out
    assert [e["detail"]["sha256"] for e in _events(ws, "rule-promotion-declined")] == \
        [res["sha256"]]
    assert not promote.GENERIC.exists()


def test_the_cli_proposes(ws, capsys):
    _approve_by_hand(ws)
    assert cli.main(["rules", "promote", RULE_ID, "--by", "agent-x", "--measures", "any",
                     "--serves", "latency", "--workspace", str(ws)]) == 0
    assert "the owner's item" in capsys.readouterr().out
    assert cli.main(["rules", "promote", "nope", "--by", "agent-x", "--measures", "any",
                     "--serves", "latency", "--workspace", str(ws)]) == 1


def test_a_promoted_file_that_does_not_match_its_rule_is_flagged(ws):
    _approve_by_hand(ws)
    res = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    doc = yaml.safe_load((ws / res["draft"]).read_text())
    folder = promote.GENERIC / promote.PROMOTED
    folder.mkdir(parents=True)
    bad = dict(doc, library_entry=dict(doc["library_entry"], needs=[], context=[]))
    (folder / f"{RULE_ID}.yaml").write_text(yaml.safe_dump(bad, sort_keys=False))
    (folder / "preemptions.yaml").write_text(yaml.safe_dump(
        dict(doc, rule_id="preemptions", rule=dict(doc["rule"], id="preemptions"))))
    (folder / "x.txt").write_text("x")
    probs = promote.check_promoted()
    assert any(f"{RULE_ID}.yaml: needs []" in p for p in probs), probs
    assert any("preemptions is in the rule pack now" in p for p in probs), probs
    assert any("x.txt: not a .yaml file" in p for p in probs), probs


def test_the_repos_promoted_rules_match_their_questions(monkeypatch):
    monkeypatch.setattr(promote, "GENERIC", promote.lib_mod.REPO_ROOT / "rules" / "generic")
    assert promote.check_promoted() == []
