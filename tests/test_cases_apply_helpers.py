"""The small parts of `ascender approvals` and `ascender inbox apply`
(ascender/cases/apply.py) that the end-to-end tests do not reach: sorting
times, the standing rule's captures and learning, the listing's lines,
picking a launch's study, and the refusals of a setup or code-review
answer. Everything is made up under tmp_path."""
from __future__ import annotations

import json
import os

import pytest

from ascender import ledger, study_tools as tools_mod
from ascender.cases import apply as apply_mod, stages


# --------------------------------------------------------------------------- #
# _when: Ascender's whole seconds and the runtime's microseconds
# --------------------------------------------------------------------------- #

def test_when_sorts_a_runtime_time_after_ascenders_in_the_same_second():
    ours = "2026-01-02T03:04:05Z"
    runtime = "2026-01-02T03:04:05.123456Z"
    assert sorted([runtime, ours], key=apply_mod._when) == [ours, runtime]
    assert apply_mod._when(ours) == ("2026-01-02T03:04:05", 0)
    assert apply_mod._when(runtime) == ("2026-01-02T03:04:05", 123456)


def test_when_pads_a_short_fraction_and_ignores_one_that_is_not_digits():
    assert apply_mod._when("2026-01-02T03:04:05.5Z")[1] == 500000
    assert apply_mod._when("2026-01-02T03:04:05.x1Z")[1] == 0
    assert apply_mod._when(None) == ("", 0)


# --------------------------------------------------------------------------- #
# _rule_of
# --------------------------------------------------------------------------- #

def test_rule_of_names_the_event_only_for_an_approval_under_the_rule():
    row = {"source": "standing-rule", "rule_event": "ev1", "rule_by": "Avery",
           "rule_on_at": "2026-01-01T00:00:00Z", "other": 1}
    assert apply_mod._rule_of(row) == {"rule_event": "ev1", "rule_by": "Avery",
                                       "rule_on_at": "2026-01-01T00:00:00Z"}
    assert apply_mod._rule_of(dict(row, source="inbox")) == apply_mod._NO_RULE
    # A copy, so a caller that changes it does not change the default.
    apply_mod._rule_of({"source": "chat"})["rule_event"] = "x"
    assert apply_mod._NO_RULE["rule_event"] is None


# --------------------------------------------------------------------------- #
# _rule_captures: each capture.json that names the standing rule
# --------------------------------------------------------------------------- #

def _capture(study, name, doc):
    d = study / "telemetry" / name
    d.mkdir(parents=True)
    (d / "capture.json").write_text(doc if isinstance(doc, str) else json.dumps(doc),
                                    encoding="utf-8")


def test_rule_captures_with_no_telemetry_folder_is_empty(tmp_path):
    assert apply_mod._rule_captures("case-1", tmp_path / "study", "s") == []


def test_rule_captures_skips_a_telemetry_folder_that_is_a_symlink(tmp_path):
    real = tmp_path / "elsewhere"
    _capture(real, "c1", {"standing_rule": {"who": "Avery", "source": "standing-rule"}})
    study = tmp_path / "study"
    study.mkdir()
    os.symlink(real / "telemetry", study / "telemetry")
    assert apply_mod._rule_captures("case-1", study, "s") == []


def test_rule_captures_lists_only_whole_captures_that_name_the_rule(tmp_path):
    study = tmp_path / "study"
    rule = {"who": "Avery", "source": "standing-rule", "rule_event": "ev1",
            "rule_by": "Avery", "rule_on_at": "2026-01-01T00:00:00Z"}
    _capture(study, "a-broken", "{not json")
    _capture(study, "b-list", [1, 2])
    _capture(study, "c-no-rule", {"captured_at": "2026-01-02T00:00:00Z"})
    _capture(study, "d-rule-not-a-dict", {"standing_rule": "yes"})
    _capture(study, "e-good", {"captured_at": "2026-01-03T00:00:00Z", "standing_rule": rule})
    _capture(study, "f-no-time", {"standing_rule": rule})
    rows = apply_mod._rule_captures("case-1", study, "studies/s1")
    assert [r["what"] for r in rows] == ["telemetry capture e-good",
                                         "telemetry capture f-no-time"]
    good, no_time = rows
    assert good["case_id"] == "case-1" and good["study"] == "studies/s1"
    assert good["at"] == "2026-01-03T00:00:00Z"
    assert good["used_for"] == "capture" and good["launch"] is None
    assert good["who"] == "Avery" and good["rule_event"] == "ev1"
    # No capture time: the time the rule was turned on.
    assert no_time["at"] == "2026-01-01T00:00:00Z"


# --------------------------------------------------------------------------- #
# _rule_learning: facts and sweep rules approved under the rule
# --------------------------------------------------------------------------- #

def _event(kind, source, detail, who="Avery"):
    return ledger.make(kind, who=who, source=source, cluster_id="cluster-x",
                       pool_id="pool-a", detail=detail, key=[kind, source, json.dumps(detail)])


def test_rule_learning_with_no_events_file_is_empty(tmp_path):
    assert apply_mod._rule_learning(tmp_path) == []


def test_rule_learning_lists_facts_and_sweep_rules_under_the_rule_only(tmp_path):
    rule = {"rule_event": "ev1", "rule_by": "Avery", "rule_on_at": "2026-01-01T00:00:00Z"}
    ledger.append(ledger.workspace_events(tmp_path), [
        _event("fact-approved", "standing-rule", dict(rule, fact="f-1", case_id="case-7")),
        _event("rule-approved", "standing-rule", dict(rule, name="sweep-a")),
        _event("fact-approved", "chat", {"fact": "f-owner"}),
        _event("note", "standing-rule", {"text": "not an approval"}),
    ])
    rows = apply_mod._rule_learning(tmp_path)
    assert [(r["case_id"], r["what"]) for r in rows] == [
        ("case-7", "decision fact f-1"), (apply_mod.NO_FINDING, "sweep rule sweep-a")]
    assert all(r["source"] == "standing-rule" and r["rule_event"] == "ev1" for r in rows)
    assert [r["used_for"] for r in rows] == ["fact-approved", "rule-approved"]


# --------------------------------------------------------------------------- #
# lines: what `ascender approvals` prints
# --------------------------------------------------------------------------- #

def _row(**kw):
    row = {"at": "2026-01-02T00:00:00Z", "case_id": "case-1", "what": "plan-approval",
           "source": "inbox", "who": "Avery", "short_code": None, "launch": None,
           "rule_event": None}
    row.update(kw)
    return row


def test_lines_with_no_approval_says_so():
    assert apply_mod.lines({"approvals": [], "launched_unattended": []}) == [
        "No approval in any finding yet."]


def test_lines_show_the_code_the_rule_the_launch_and_what_waits():
    launched = _row(what="launch (sim)", short_code="abc123",
                    launch={"at": "2026-01-02T01:00:00Z", "inv_id": "inv-1",
                            "state": "done", "unattended": "scheduled run"})
    waiting = _row(case_id="case-2", prep_id="prep-1")
    used = _row(case_id="case-3", used_for="approve", source="standing-rule",
                rule_event="ev9", rule_by="Avery", rule_on_at="2026-01-01T10:00:00Z")
    quiet = _row(case_id="case-4", launch={"at": "t", "inv_id": "inv-2", "state": "running",
                                           "unattended": None})
    out = apply_mod.lines({"approvals": [launched, waiting, used, quiet],
                           "launched_unattended": [launched]})
    assert out[0] == ("2026-01-02T00:00:00Z  case-1  launch (sim)  code abc123  from inbox"
                      "  by Avery")
    assert out[1] == ("    launched 2026-01-02T01:00:00Z as inv-1 (done), "
                      "WHILE UNATTENDED (scheduled run)")
    assert out[3] == "    approved, not launched yet"
    assert out[4].endswith("by Avery, under the standing rule turned on by Avery on "
                           "2026-01-01 (event ev9)")
    assert out[5] == "    used for approve"
    assert out[7] == "    launched t as inv-2 (running)"
    assert out[-1] == ("1 launch(es) started while nobody was there. Check each is a go "
                       "you gave.")


# --------------------------------------------------------------------------- #
# _launch_study: the study that holds the prepared launch
# --------------------------------------------------------------------------- #

class _Approvals:
    """Only show(): the study whose path is in `holds` has the prep."""

    def __init__(self, holds):
        self.holds, self.asked = holds, []

    def show(self, sp, prep):
        self.asked.append(sp.name)
        if sp.name != self.holds:
            raise tools_mod.ToolError(f"{prep} is not in {sp.name}")
        return {"prep_id": prep}


def test_launch_study_with_one_study_takes_it_without_asking(tmp_path):
    appr = _Approvals(holds="none")
    case = {"case_id": "case-1", "studies": [{"path": "studies/only"}]}
    assert apply_mod._launch_study(tmp_path, case, "prep-1", appr) == tmp_path / "studies/only"
    assert appr.asked == []


def test_launch_study_finds_the_one_that_holds_the_prep(tmp_path):
    appr = _Approvals(holds="s2")
    case = {"case_id": "case-1", "studies": [{"path": "studies/s1"}, {"path": "studies/s2"},
                                             {"path": "studies/s3"}]}
    assert apply_mod._launch_study(tmp_path, case, "prep-1", appr) == tmp_path / "studies/s2"
    assert appr.asked == ["s1", "s2"]


def test_launch_study_refuses_when_no_study_holds_the_prep(tmp_path):
    case = {"case_id": "case-1", "studies": [{"path": "studies/s1"}, {"path": "studies/s2"}]}
    with pytest.raises(stages.StageError, match="no study of case-1 holds prep-1"):
        apply_mod._launch_study(tmp_path, case, "prep-1", _Approvals(holds="none"))
    with pytest.raises(stages.StageError, match="no study of case-1 holds prep-1"):
        apply_mod._launch_study(tmp_path, {"case_id": "case-1"}, "prep-1",
                                _Approvals(holds="none"))


# --------------------------------------------------------------------------- #
# Refusals before anything is run
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("choice", ["", "done", "FIXED "])
def test_a_setup_answer_other_than_fixed_is_refused(tmp_path, choice):
    item = {"item_id": "i1", "kind": "setup", "need": "capture"}
    with pytest.raises(stages.StageError, match="write fixed"):
        apply_mod._setup_fixed(tmp_path, item, {"choice": choice, "who": "Avery"}, by="t")


@pytest.mark.parametrize("need", [None, "", "everything"])
def test_a_setup_item_naming_no_known_ability_is_refused(tmp_path, need):
    item = {"item_id": "i1", "kind": "setup", "need": need}
    with pytest.raises(stages.StageError, match="item i1 names no ability Ascender checks"):
        apply_mod._setup_fixed(tmp_path, item, {"choice": "fixed", "who": "Avery"}, by="t")


def test_a_code_review_answer_with_no_material_is_refused(tmp_path):
    item = {"item_id": "i1", "kind": "code-review", "choices": ["noted", "ignore"],
            "refs": []}
    with pytest.raises(stages.StageError, match="material.json is missing"):
        apply_mod._code_review(tmp_path, item, {"choice": "noted", "who": "Avery"}, by="t")
    item["refs"] = ["reviews/r1/review.md"]
    with pytest.raises(stages.StageError, match="material.json is missing"):
        apply_mod._code_review(tmp_path, item, {"choice": "noted", "who": "Avery"}, by="t")


def test_choices_for_a_go_kind_is_fixed_and_any_other_reads_the_item():
    assert apply_mod.choices_for({"kind": "launch-approval", "choices": ["x"]}) == ["go"]
    assert apply_mod.choices_for({"kind": "handoff", "choices": ["approved", 3]}) == [
        "approved", "3"]
    assert apply_mod.choices_for({"kind": "handoff"}) == []
