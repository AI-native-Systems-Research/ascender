"""`ascender rules change`: the guards around the owner's approval, and the
checks the inbox and the page use to tell a current change card from one
that is out of date. Made-up stored days only, as in test_rule_change.py,
whose fixture and helpers these tests reuse.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import phase8_fakes as p8
from ascender import inbox
from ascender.rules import change
from detectors.core import facts

from test_rule_change import (D4, ENV, FITTED, POOL, RULE, _events, _off,  # noqa: F401
                              ws)


def _replay_file(ws, res):
    return ws / res["folder"] / "replay" / f"{POOL}.json"


def _approve(ws, res, choice="approve", **over):
    args = dict(digest=res["sha256"], who="Avery", source="chat", environ=ENV)
    args.update(over)
    return change.decide(ws, res["name"], choice, **args)


# --------------------------------------------------------------------------- #
# Approve: the replay must be there, for this draft, and complete
# --------------------------------------------------------------------------- #


def test_a_choice_other_than_approve_or_reject_is_refused(ws):
    res = _off(ws)
    before = p8.tree(ws)
    with pytest.raises(change.ChangeError, match="the choice is approve or reject"):
        change.decide(ws, res["name"], "maybe", digest=res["sha256"], who="Avery",
                      source="chat", environ=ENV)
    assert p8.tree(ws) == before


def test_a_draft_whose_replay_is_gone_is_not_approved(ws):
    res = _off(ws)
    _replay_file(ws, res).unlink()
    with pytest.raises(change.ChangeError, match="was not tried on the stored days"):
        _approve(ws, res)
    assert facts.fitted_path(ws).read_text() == FITTED
    assert _events(ws, "rule-fit-changed") == []


def test_a_replay_of_another_draft_is_not_taken_as_this_ones(ws):
    res = _off(ws)
    p = _replay_file(ws, res)
    doc = json.loads(p.read_text())
    doc["sha256"] = "f" * 64
    p.write_text(json.dumps(doc))
    with pytest.raises(change.ChangeError, match="was not tried on the stored days"):
        _approve(ws, res)
    assert facts.fitted_path(ws).read_text() == FITTED


def test_an_incomplete_replay_is_refused_and_says_what_is_missing(ws):
    res = _off(ws)
    p = _replay_file(ws, res)
    doc = json.loads(p.read_text())
    doc.update(complete=False, gaps=["the rule pack wrote no output on a made-up day"])
    p.write_text(json.dumps(doc))
    with pytest.raises(change.ChangeError, match="not tried on every stored day: the rule "
                                                 "pack wrote no output on a made-up day"):
        _approve(ws, res)
    doc["gaps"] = []
    p.write_text(json.dumps(doc))
    with pytest.raises(change.ChangeError, match="not tried on every stored day: not "
                                                 "complete"):
        _approve(ws, res)
    assert facts.fitted_path(ws).read_text() == FITTED
    assert _events(ws, "rule-fit-changed") == []


def test_a_level_change_with_no_stored_day_is_drafted_but_not_approved(ws):
    for d in sorted((ws / "snapshots").iterdir()):
        (d / "replies" / "replies.jsonl").unlink()      # no stored day has saved replies
    res = _off(ws, turn=None, levels=["warn_above=0.4"])
    r = res["result"]
    assert r["kind"] == "replay" and r["days"] == [] and not r["complete"]
    assert r["gaps"] == ["no stored day has saved replies"]
    assert res["words"][0] == ("No stored day has saved replies, so the past days say "
                               "nothing yet.")
    assert "NOT COMPLETE: no stored day has saved replies" in res["words"]
    text = Path(inbox.find_item(ws, res["item"])["path"]).read_text()
    assert "NOT COMPLETE: no stored day has saved replies" in text
    with pytest.raises(change.ChangeError, match="not tried on every stored day: no stored "
                                                 "day has saved replies"):
        _approve(ws, res)
    assert facts.fitted_path(ws).read_text() == FITTED
    assert change.replaced_why(ws, res["name"], res["sha256"]) == \
        "it is not tried on every stored day"


def test_a_rejected_draft_drafted_again_can_still_be_approved(ws):
    first = _off(ws, name="again")
    assert _approve(ws, first, choice="reject")["state"] == "rejected"
    second = _off(ws, name="again", why="a better reason")
    assert second["sha256"] != first["sha256"]
    assert [r["state"] for r in change.status(ws)] == ["rejected (the draft changed after)"]
    assert _approve(ws, second)["state"] == "approved"
    assert facts.load_fitting(ws, POOL).rule(RULE).state == "off"


def test_an_approved_draft_is_not_drafted_again_under_its_name(ws):
    res = _off(ws, name="once")
    _approve(ws, res)
    facts.fitted_path(ws).write_text(FITTED)           # back on by hand
    with pytest.raises(change.ChangeError, match="change-once was approved .*new name"):
        _off(ws, name="once", why="off again for another reason")


# --------------------------------------------------------------------------- #
# Is a change card still current?
# --------------------------------------------------------------------------- #


def test_a_current_draft_is_not_replaced(ws):
    res = _off(ws)
    assert change.replaced_why(ws, res["name"], res["sha256"]) is None


def test_a_card_whose_draft_is_gone_or_changed_may_be_replaced(ws):
    res = _off(ws)
    gone = "the draft it names is gone, or its folder cannot be read"
    assert change.replaced_why(ws, res["name"], "0" * 64) == gone
    assert change.replaced_why(ws, "never-drafted", res["sha256"]) == gone
    (ws / res["folder"] / "change.json").write_text("{not json")
    assert change.replaced_why(ws, res["name"], res["sha256"]) == gone


@pytest.mark.parametrize("spoil,why", [
    (lambda ws, p: p.unlink(), "it was not tried on the stored days"),
    (lambda ws, p: p.write_text("{not json"), "it was not tried on the stored days"),
    (lambda ws, p: p.write_text(json.dumps(dict(json.loads(p.read_text()), complete=False))),
     "it is not tried on every stored day"),
    (lambda ws, p: p8.write_day(ws, D4, {"vllm:num_preemptions_total": {POOL: "live"}}),
     "a day was stored after it was tried"),
    (lambda ws, p: facts.fitted_path(ws).write_text("pools: [unclosed\n"),
     "rules/fitted.yaml cannot be read"),
    (lambda ws, p: facts.fitted_path(ws).write_text(FITTED.replace("crit_above: 0.6",
                                                                   "crit_above: 0.7")),
     "rules/fitted.yaml's entry changed since the draft"),
])
def test_an_out_of_date_draft_says_why(ws, spoil, why):
    res = _off(ws)
    spoil(ws, _replay_file(ws, res))
    assert change.replaced_why(ws, res["name"], res["sha256"]) == why


def _card(ws, res):
    return inbox.find_item(ws, res["item"])


def test_a_change_card_names_its_draft(ws):
    res = _off(ws)
    assert change.card_draft(ws, _card(ws, res)) == (res["name"], res["sha256"], POOL, RULE)


def test_a_card_whose_draft_is_gone_is_read_from_its_words(ws):
    res = _off(ws)
    (ws / res["folder"] / "change.json").unlink()
    assert change.card_draft(ws, _card(ws, res)) == (res["name"], res["sha256"], POOL, RULE)
    it = _card(ws, res)
    p = Path(it["path"])
    p.write_text(p.read_text().replace("asks to change the rule", "asks about the rule"))
    assert change.card_draft(ws, it) is None


@pytest.mark.parametrize("edit", [
    lambda it: dict(it, kind="rule-draft"),
    lambda it: dict(it, refs=[]),
    lambda it: dict(it, refs=list(it["refs"]) * 2),
    lambda it: dict(it, refs=["rules/drafts/rule-made-up"]),
    lambda it: {k: v for k, v in it.items() if k != "path"},
    lambda it: dict(it, path="/nowhere/made-up-item.md"),
])
def test_a_card_that_is_not_a_change_card_names_no_draft(ws, edit):
    res = _off(ws)
    assert change.card_draft(ws, edit(_card(ws, res))) is None


def test_a_card_with_no_sha256_line_names_no_draft(ws):
    res = _off(ws)
    it = _card(ws, res)
    p = Path(it["path"])
    p.write_text(p.read_text().replace("Draft sha256:", "Draft digest:"))
    assert change.card_draft(ws, it) is None


# --------------------------------------------------------------------------- #
# The inbox answer
# --------------------------------------------------------------------------- #


def test_an_answer_to_an_item_naming_no_draft_is_refused(ws):
    res = _off(ws)
    it = _card(ws, res)
    ans = {"choice": "approve", "who": "Avery"}
    with pytest.raises(change.ChangeError, match="the item names no change draft"):
        change.answer(ws, dict(it, refs=[]), ans, environ=ENV)
    p = Path(it["path"])
    p.write_text(p.read_text().replace("Draft sha256:", "Draft digest:"))
    with pytest.raises(change.ChangeError, match="names no draft sha256"):
        change.answer(ws, it, ans, environ=ENV)
    assert facts.fitted_path(ws).read_text() == FITTED
    assert _events(ws, "rule-fit-changed") == []


# --------------------------------------------------------------------------- #
# Draft: the refusals test_rule_change.py does not reach
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("over,match", [
    ({"turn": "sideways"}, "turn the rule on or off"),
    ({"by": "  "}, r"say who drafts it \(--by\)"),
    ({"turn": None, "levels": ["warn_above=true"]}, "not a number"),
])
def test_a_draft_is_refused_and_writes_nothing(ws, over, match):
    before = p8.tree(ws)
    with pytest.raises(change.ChangeError, match=match):
        _off(ws, **over)
    assert p8.tree(ws) == before


def test_a_draft_needs_rules_fitted_yaml(ws):
    facts.fitted_path(ws).unlink()
    before = p8.tree(ws)
    with pytest.raises(change.ChangeError, match="rules/fitted.yaml is missing"):
        _off(ws)
    assert p8.tree(ws) == before


def test_a_new_fit_the_rule_pack_would_not_read_is_refused(ws):
    # A hand-edited entry with a misspelt key: the draft keeps it, and the
    # rule pack would refuse the new fit.
    facts.fitted_path(ws).write_text(FITTED.replace("threshold_source: typical",
                                                    "threshold_source: typical\n"
                                                    "        treshold_note: made up", 1))
    before = p8.tree(ws)
    with pytest.raises(change.ChangeError, match="the new fit does not read: .*unknown key"):
        _off(ws)
    assert p8.tree(ws) == before


def test_preview_writes_nothing_and_says_both_fits(ws):
    before = p8.tree(ws)
    got = change.preview(ws, pool=POOL, rule=RULE, why="made-up reason", by="Avery",
                         turn="off")
    assert got["from_words"] == "on: warns above 0.3, is critical above 0.6"
    assert got["to_words"] == "off (it asks nothing and never fires)"
    assert p8.tree(ws) == before


# --------------------------------------------------------------------------- #
# A draft folder that does not read
# --------------------------------------------------------------------------- #


def test_a_draft_of_another_schema_is_refused_and_listed_as_unreadable(ws):
    res = _off(ws)
    p = ws / res["folder"] / "change.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), schema="rule-change/0")))
    (ws / "rules" / "drafts" / "change-empty").mkdir()      # no change.json: not listed
    with pytest.raises(change.ChangeError, match="schema must be rule-change/1"):
        change.load(ws, res["name"])
    with pytest.raises(change.ChangeError, match="schema must be rule-change/1"):
        _approve(ws, res)
    [row] = change.status(ws)
    assert row["name"] == res["name"]
    assert row["state"].startswith("unreadable: ") and "schema must be" in row["state"]


def test_a_missing_draft_is_named_in_the_refusal(ws):
    with pytest.raises(change.ChangeError,
                       match="no change draft rules/drafts/change-made-up/change.json"):
        change.load(ws, "made-up")


# --------------------------------------------------------------------------- #
# Record a change made by hand: what is refused
# --------------------------------------------------------------------------- #


@pytest.fixture
def backup(ws):
    p = ws / "rules" / "fitted.yaml.before"
    p.write_text(FITTED)
    facts.fitted_path(ws).write_text(FITTED.replace("crit_above: 0.6", "crit_above: 0.7"))
    return p


def _record(ws, **over):
    args = dict(pool=POOL, rule=RULE, why="made-up reason", who="Avery",
                before_file=ws / "rules" / "fitted.yaml.before", environ=ENV)
    args.update(over)
    return change.record(ws, **args)


@pytest.mark.parametrize("over,match", [
    ({"why": " "}, r"say why \(--why\)"),
    ({"pool": "nowhere"}, "pool 'nowhere' is not in cluster.yaml"),
    ({"before_file": Path("rules/made-up-missing.yaml")}, "no file .*made-up-missing.yaml"),
    ({"rule": "made-up-never-fitted"}, "fitted.yaml.before has no entry for "
                                       "made-up-never-fitted under pool maple"),
])
def test_record_is_refused_and_writes_nothing(ws, backup, over, match):
    before = p8.tree(ws)
    with pytest.raises(change.ChangeError, match=match):
        _record(ws, **over)
    assert p8.tree(ws) == before


def test_record_refuses_a_before_file_that_is_not_yaml(ws, backup):
    backup.write_text("pools: [unclosed\n")
    with pytest.raises(change.ChangeError, match="fitted.yaml.before is not valid YAML"):
        _record(ws)
    assert _events(ws, "rule-fit-changed") == []


def test_record_refuses_a_rule_taken_out_of_fitted_yaml(ws, backup):
    doc = yaml.safe_load(FITTED)
    del doc["pools"][POOL]["rules"][RULE]
    facts.fitted_path(ws).write_text(yaml.safe_dump(doc))
    with pytest.raises(change.ChangeError, match="rules/fitted.yaml has no entry for "
                                                 f"{RULE} under pool {POOL}"):
        _record(ws)
    assert _events(ws, "rule-fit-changed") == []


def test_record_shows_a_before_file_outside_the_workspace_by_its_full_path(ws, backup,
                                                                          tmp_path):
    outside = tmp_path / "made-up-before.yaml"
    outside.write_text(FITTED)
    out = _record(ws, before_file=outside)
    [ev] = _events(ws, "rule-fit-changed")
    assert ev["event_id"] == out["event"]
    assert ev["detail"]["before_file"] == str(outside)
