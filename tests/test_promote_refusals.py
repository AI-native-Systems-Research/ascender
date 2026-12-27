"""The rule promotion's refusals and checks (ascender/rules/promote.py).

tests/test_phase8_promote.py walks the promote path end to end. This file
pins what it refuses and what it flags: a bad rule id, a library entry that
does not match its rule, a broken promoted file, a draft changed or edited to
name the watched cluster after it was asked, a repo file that differs, and
inbox items that name no draft. On the same made-up scratch workspace; the
generic folder is in tmp_path, never the repo's.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml

from ascender import inbox, ledger
from ascender.cases import stages, store
from ascender.rules import promote
from test_phase8_promote import (FIT, RULE_ID, SAY, _approve_by_hand, _case, _events,
                                 _rule, ws)  # noqa: F401  (ws is a fixture)


def _lib():
    return promote.lib_mod.load()


def _proposed(ws):
    _approve_by_hand(ws)
    res = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    return res, ws / res["draft"]


def _rewrite(p, doc):
    """Edit the draft by hand; return its new sha256."""
    text = "# edited\n" + yaml.safe_dump(doc, sort_keys=False)
    p.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _decide(ws, digest, choice="approve", **over):
    args = dict(digest=digest, who="Avery", source="chat", environ={})
    args.update(over)
    return promote.decide(ws, RULE_ID, choice, **args)


# --------------------------------------------------------------------------- #
# Rule ids and library entries
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad", ["", "Bad-Id", "-lead", "a/b", "x" * 82, None])
def test_a_name_that_is_not_a_rule_id_is_refused(tmp_path, bad):
    with pytest.raises(promote.PromoteError, match="is not a rule ID"):
        promote.draft_dir(tmp_path, bad)
    with pytest.raises(promote.PromoteError, match="is not a rule ID"):
        promote.promoted_path(bad, tmp_path)


def test_a_rule_id_keeps_its_name_in_the_paths(tmp_path):
    assert promote.draft_dir(tmp_path, "a.b_c-1").name == "promote-a.b_c-1"
    assert promote.promoted_path("a.b_c-1", tmp_path) == tmp_path / "promoted" / "a.b_c-1.yaml"


def test_pools_with_different_levels_say_the_first_pools_are_used():
    lib = _lib()
    fits = {"a": dict(FIT, levels={"warn_above": 0}), "b": dict(FIT, levels={"warn_above": 5}),
            "c": dict(FIT, state="off", levels={"warn_above": 9})}
    entry, _ = promote.entry_for(_rule(), fits, lib=lib, **SAY)
    assert entry["default"]["levels"] == {"warn_above": 0}
    assert "different levels; this is the first pool's" in entry["default"]["note"]
    same, _ = promote.entry_for(_rule(), {"a": FIT, "b": dict(FIT)}, lib=lib, **SAY)
    assert "different levels" not in same["default"]["note"]


def test_no_pool_on_leaves_the_levels_empty_and_hand_picked():
    entry, _ = promote.entry_for(_rule(), {"a": dict(FIT, state="off")}, lib=_lib(), **SAY)
    assert entry["default"]["levels"] == {}
    assert entry["default"]["threshold_source"] == "hand_picked"
    assert entry["measures"] == "Any preemption in the lookback."


def test_a_metric_the_library_lacks_is_listed_and_still_checks():
    lib = _lib()
    q = "sum(increase(madeup_widget_restarts_total{$VLLM_SELECTOR}[$LOOKBACK]))"
    rule = _rule(query=q, guards=[])
    entry, lacks = promote.entry_for(rule, {"a": FIT}, lib=lib, **SAY)
    assert "madeup_widget_restarts_total" not in lib.metrics
    assert list(lacks) == ["madeup_widget_restarts_total"]
    assert "not in the library yet" in lacks["madeup_widget_restarts_total"]["note"]
    assert entry["needs"] == ["madeup_widget_restarts_total"]
    assert promote.check_entry(rule, entry, lacks, lib) == []
    # Without it in metrics_to_add, the entry names a metric nobody defines.
    assert promote.check_entry(rule, entry, {}, lib) != []


def test_an_entry_that_does_not_match_its_rule_is_flagged():
    lib, rule = _lib(), _rule()
    entry, lacks = promote.entry_for(rule, {"a": FIT}, lib=lib, **SAY)
    assert promote.check_entry(rule, entry, lacks, lib) == []
    flip = "off" if entry["when_absent"] == "report" else "report"
    assert promote.check_entry(rule, dict(entry, when_absent=flip), lacks, lib) == \
        ["when_absent does not match the rule's explain_absent"]
    assert entry["when_zero"] != "report"
    assert promote.check_entry(rule, dict(entry, when_zero="report"), lacks, lib) == \
        ["when_zero does not match the rule's standing-known tag"]
    zero = dict(entry, when_zero="blind",
                default=dict(entry["default"], levels={"expect_zero": True}))
    assert promote.check_entry(rule, zero, lacks, lib) == \
        ["it expects zero, so zero must be normal"]
    ok = dict(zero, when_zero="normal")
    assert promote.check_entry(rule, ok, lacks, lib) == []


def test_an_entry_the_library_refuses_is_one_problem():
    lib, rule = _lib(), _rule()
    entry, lacks = promote.entry_for(rule, {"a": FIT}, lib=lib, **SAY)
    [prob] = promote.check_entry(rule, dict(entry, when_zero="sometimes"), lacks, lib)
    assert "when_zero" in prob


# --------------------------------------------------------------------------- #
# Promoted files in the repo
# --------------------------------------------------------------------------- #


def test_broken_promoted_files_are_each_flagged(ws):
    res, p = _proposed(ws)
    doc = yaml.safe_load(p.read_text())
    folder = promote.GENERIC / promote.PROMOTED
    folder.mkdir(parents=True)
    (folder / "broken.yaml").write_text("a: [b\n")
    (folder / "list.yaml").write_text("- one\n")
    (folder / "old.yaml").write_text(yaml.safe_dump(dict(doc, schema="rule-promotion/0")))
    (folder / "renamed.yaml").write_text(yaml.safe_dump(doc))
    half = dict(doc, rule_id="half", rule=dict(doc["rule"], id="other"))
    (folder / "half.yaml").write_text(yaml.safe_dump(half))
    probs = promote.check_promoted()
    assert any(p.startswith("promoted/broken.yaml: not YAML (") for p in probs), probs
    assert f"promoted/list.yaml: schema must be {promote.SCHEMA!r}" in probs
    assert f"promoted/old.yaml: schema must be {promote.SCHEMA!r}" in probs
    assert "promoted/renamed.yaml: rule_id and rule.id must be renamed" in probs
    assert "promoted/half.yaml: rule_id and rule.id must be half" in probs
    assert len(probs) == 5, probs


def test_a_promoted_rule_that_does_not_load_is_flagged(ws, monkeypatch):
    res, p = _proposed(ws)
    folder = promote.GENERIC / promote.PROMOTED
    folder.mkdir(parents=True)
    (folder / f"{RULE_ID}.yaml").write_text(p.read_text())
    assert promote.check_promoted() == []

    def refuse(rule):
        raise ValueError("no query")
    monkeypatch.setattr(promote, "questions_of", refuse)
    assert promote.check_promoted() == \
        [f"promoted/{RULE_ID}.yaml: the rule does not load: no query"]


def test_no_promoted_folder_is_nothing_wrong(tmp_path):
    assert promote.check_promoted(_lib(), tmp_path / "none") == []


# --------------------------------------------------------------------------- #
# Evidence and the owner's item
# --------------------------------------------------------------------------- #


def test_a_case_from_another_rule_is_not_evidence(ws):
    _approve_by_hand(ws)
    _case(ws, "alpha-20261118-a", "deployment-config")
    _case(ws, "alpha-20261118-b", "deployment-config")
    q = store.LocalWorkQueue(ws)
    other = q.get("alpha-20261118-b")
    other["signals"] = [{"fingerprint": "sig-o", "key": {"source": "rule_pack",
                                                          "rule": "some-other-rule"}}]
    q.save(other)
    ev = promote.evidence(ws, RULE_ID)
    assert [c["case_id"] for c in ev["cases"]] == ["alpha-20261118-a"]
    assert ev["cases_with_a_verdict_to_act_on"] == ["alpha-20261118-a"]
    assert ev["approved_by_event"] is None


def test_a_case_with_no_verdict_file_has_no_verdict(ws):
    _approve_by_hand(ws)
    _case(ws, "alpha-20261118-a", "deployment-config")
    (store.case_dir(ws, "alpha-20261118-a") / stages.VERDICT_FILE).unlink()
    ev = promote.evidence(ws, RULE_ID)
    assert [c["verdict"] for c in ev["cases"]] == [None]
    assert ev["cases_with_a_verdict_to_act_on"] == []


def test_a_changed_draft_is_asked_again_with_its_new_sha(ws):
    res, p = _proposed(ws)
    (ws / "rules" / "approved" / "made-up.yaml").write_text(
        yaml.safe_dump([_rule(title="Any preemption, retitled (made-up)")]))
    again = promote.propose(ws, RULE_ID, by="agent-x", **SAY)
    assert again["sha256"] != res["sha256"]
    assert again["item"] != res["item"]
    assert "retitled" in p.read_text()
    text = Path(inbox.find_item(ws, again["item"])["path"]).read_text(encoding="utf-8")
    assert f"Draft sha256: `{again['sha256']}`" in text
    assert [e["detail"]["sha256"] for e in _events(ws, "rule-promotion-drafted")] == \
        [res["sha256"], again["sha256"]]


# --------------------------------------------------------------------------- #
# The owner's choice
# --------------------------------------------------------------------------- #


def test_only_approve_or_decline(ws):
    res, _ = _proposed(ws)
    with pytest.raises(promote.PromoteError, match="the choice is approve or decline"):
        _decide(ws, res["sha256"], "maybe")


@pytest.mark.parametrize("who", ["", "   ", None, "tick", "Agent", "ascender"])
def test_a_choice_must_name_a_person(ws, who):
    res, _ = _proposed(ws)
    with pytest.raises(promote.PromoteError, match="say who chose"):
        _decide(ws, res["sha256"], who=who)
    assert _events(ws, "rule-promoted") == []


def test_no_draft_no_choice(ws):
    with pytest.raises(promote.PromoteError,
                       match=f"no promotion draft rules/drafts/promote-{RULE_ID}/promotion.yaml"):
        _decide(ws, "0" * 64)


def test_a_short_digest_is_refused(ws):
    res, _ = _proposed(ws)
    with pytest.raises(promote.PromoteError, match="changed since it was asked"):
        _decide(ws, res["sha256"][:11])
    with pytest.raises(promote.PromoteError, match="the answer names none"):
        _decide(ws, "")
    # Upper case is the same digest.
    assert _decide(ws, res["sha256"][:12].upper(), "decline")["state"] == "declined"


def test_a_draft_edited_to_name_the_cluster_is_refused_at_approval(ws):
    res, p = _proposed(ws)
    doc = yaml.safe_load(p.read_text())
    doc["library_entry"]["measures"] = "Preemptions in shared-serving."
    digest = _rewrite(p, doc)
    for choice in ("approve", "decline"):
        with pytest.raises(promote.PromoteError,
                           match=r"names the watched cluster \(shared-serving\)"):
            _decide(ws, digest, choice)
    assert not promote.GENERIC.exists()
    assert _events(ws, "rule-promoted") == _events(ws, "rule-promotion-declined") == []


def test_a_draft_edited_out_of_step_with_its_rule_is_refused_at_approval(ws):
    res, p = _proposed(ws)
    doc = yaml.safe_load(p.read_text())
    doc["library_entry"]["needs"] = []
    digest = _rewrite(p, doc)
    with pytest.raises(promote.PromoteError, match=f"^{RULE_ID}: needs \\[\\]"):
        _decide(ws, digest)
    assert not promote.GENERIC.exists()
    # A decline does not check the entry: nothing is written.
    assert _decide(ws, digest, "decline")["written"] is None


def test_a_repo_file_that_differs_is_not_overwritten(ws):
    res, p = _proposed(ws)
    target = promote.promoted_path(RULE_ID)
    target.parent.mkdir(parents=True)
    target.write_text("# someone else's\n")
    with pytest.raises(promote.PromoteError, match="is there and differs from the draft"):
        _decide(ws, res["sha256"])
    assert target.read_text() == "# someone else's\n"
    assert _events(ws, "rule-promoted") == []


def test_a_repo_file_that_is_the_draft_already_is_kept_and_recorded(ws, monkeypatch):
    res, p = _proposed(ws)
    target = promote.promoted_path(RULE_ID)
    target.parent.mkdir(parents=True)
    target.write_text(p.read_text())
    writes = []
    monkeypatch.setattr(promote.files, "atomic_write_text",
                        lambda *a, **k: writes.append(a))
    out = _decide(ws, res["sha256"])
    assert out["state"] == "promoted" and out["written"] == str(target)
    assert writes == []
    [ev] = _events(ws, "rule-promoted")
    assert ev["detail"]["sha256"] == res["sha256"] and ev["source"] == "chat"


def test_a_decline_does_not_count_as_a_promotion(ws):
    res, _ = _proposed(ws)
    assert _decide(ws, res["sha256"], "decline")["state"] == "declined"
    assert _decide(ws, res["sha256"], "decline")["state"] == "already"
    assert _decide(ws, res["sha256"])["state"] == "promoted"
    assert len(_events(ws, "rule-promotion-declined")) == 1


def test_an_agent_event_does_not_count_as_the_owners_choice(ws):
    res, _ = _proposed(ws)
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-promoted", who="agent-x", source="agent", cluster_id="madeup",
        pool_id=ledger.CLUSTER, key=["approve", RULE_ID, res["sha256"]],
        detail={"rule_id": RULE_ID, "sha256": res["sha256"]})])
    assert promote._decided(ws, RULE_ID, "rule-promoted") is None
    assert _decide(ws, res["sha256"])["state"] == "promoted"


# --------------------------------------------------------------------------- #
# Inbox answers
# --------------------------------------------------------------------------- #


def _item(tmp_path, refs, body):
    p = tmp_path / "item.md"
    p.write_text(body, encoding="utf-8")
    return {"item_id": "item-1", "refs": refs, "path": str(p)}


@pytest.mark.parametrize("refs", [[], ["rules/drafts/other-x"],
                                  ["rules/drafts/promote-a", "rules/drafts/promote-b"]])
def test_an_item_that_names_no_draft_is_refused(ws, tmp_path, refs):
    item = _item(tmp_path, refs, f"Draft sha256: `{'0' * 64}`\n")
    with pytest.raises(promote.PromoteError, match="the item names no promotion draft"):
        promote.answer(ws, item, {"choice": "approve", "who": "Avery"})


@pytest.mark.parametrize("body", ["no digest here\n", f"Draft sha256: `{'0' * 63}`\n",
                                  f"  Draft sha256: `{'0' * 64}`\n",
                                  f"Draft sha256: `{'A' * 64}`\n"])
def test_an_item_that_names_no_sha256_is_refused(ws, tmp_path, body):
    item = _item(tmp_path, [f"rules/drafts/promote-{RULE_ID}"], body)
    with pytest.raises(promote.PromoteError, match="item item-1 names no draft sha256"):
        promote.answer(ws, item, {"choice": "approve", "who": "Avery"})


def test_an_answer_decides_with_the_items_digest_and_inbox_source(ws, tmp_path):
    res, _ = _proposed(ws)
    item = _item(tmp_path, [f"rules/drafts/promote-{RULE_ID}"],
                 f"Promote?\n\nDraft sha256: `{res['sha256']}`\n")
    assert promote.answer(ws, item, {"choice": "decline", "who": "Avery", "note": "later"},
                          environ={}) == f"{RULE_ID}: declined"
    [ev] = _events(ws, "rule-promotion-declined")
    assert ev["source"] == "inbox" and ev["detail"]["item"] == "item-1"
    assert ev["detail"]["note"] == "later"
