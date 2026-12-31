"""Rule notes (ascender/rules/notes.py): the refusals and edge paths the
add-list-close tests in tests/test_rule_change.py do not reach.

A bad note ID, a file that is not a note, a note that does not read (left
out of the list, named in problems), rules known only from rules/approved/,
evidence outside the workspace, a close with no one named, a stored day with
no verdict, and same_but_closed on text that is not a note. Made-up
workspace only.
"""
from __future__ import annotations

import pytest
import yaml

import phase8_fakes as p8
from ascender import ledger
from ascender.rules import notes
from detectors.core import facts

POOL = "maple"
RULE = "made-up-kv-balance"
D1, D2, D3 = p8.days(3)
WHY = "It warns on days the pool is fine."
FITTED = {"schema": "fitted/1", "pools": {POOL: {"rules": {
    RULE: {"state": "on", "why": "Fitted at onboarding.", "levels": {"warn_above": 0.3}}}}}}


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    p8.write_workspace(w)
    (w / "rules").mkdir()
    facts.fitted_path(w).write_text(yaml.safe_dump(FITTED), encoding="utf-8")
    return w


def _note_file(ws, name, text):
    p = notes.notes_dir(ws) / f"{name}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


# --------------------------------------------------------------------------- #
# IDs and the file format
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("nid", ["", None, "Upper-case", "-leading-dash", "a/b", "../x",
                                 "a" * 92])
def test_path_of_refuses_what_is_not_a_note_id(ws, nid):
    with pytest.raises(notes.NoteError, match="is not a note ID"):
        notes.path_of(ws, nid)


def test_read_refuses_a_bad_id_before_it_looks_for_a_file(ws):
    with pytest.raises(notes.NoteError, match="is not a note ID"):
        notes.read(ws, "../cluster")


def test_note_id_is_only_the_hash_when_rule_and_pool_have_no_letter_or_digit():
    nid = notes.note_id("!!", "??", WHY)
    assert len(nid) == 8 and notes._ID.match(nid)
    assert notes.note_id("!!", "??", WHY) == nid != notes.note_id("!!", "??", "other")


@pytest.mark.parametrize("text,match", [
    ("schema: rule-note/1\nstate: open\n", "starts with a --- header"),
    ("---\nschema: rule-note/1\nstate: open\n", "starts with a --- header"),
    ("---\n- a list\n---\nbody\n", "must say schema rule-note/1"),
    ("---\nschema: rule-note/2\nstate: open\n---\nbody\n", "must say schema rule-note/1"),
    ("---\n\n---\nbody\n", "must say schema rule-note/1"),
    ("---\nschema: rule-note/1\nstate: shut\n---\nbody\n", "state must be one of"),
    ("---\nschema: rule-note/1\n---\nbody\n", "state must be one of"),
])
def test_split_refuses_a_file_that_is_not_a_note(text, match):
    with pytest.raises(notes.NoteError, match=match):
        notes.split(text)


def test_split_keeps_the_body_after_the_first_closing_line():
    meta, body = notes.split("---\nschema: rule-note/1\nstate: open\n---\na\n---\nb\n")
    assert meta == {"schema": "rule-note/1", "state": "open"} and body == "a\n---\nb\n"


def test_read_refuses_a_symlinked_note(ws, tmp_path):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    real = notes.path_of(ws, nid)
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text(real.read_text(encoding="utf-8"), encoding="utf-8")
    real.unlink()
    real.symlink_to(elsewhere)
    with pytest.raises(notes.NoteError, match=f"no note {nid}"):
        notes.read(ws, nid)


# --------------------------------------------------------------------------- #
# A note that does not read: left out of the list, named in problems
# --------------------------------------------------------------------------- #


def test_a_note_that_does_not_read_is_left_out_and_named_in_problems(ws):
    good = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    _note_file(ws, "no-header", "just text\n")
    _note_file(ws, "bad-yaml", "---\nschema: [unclosed\n---\nbody\n")
    _note_file(ws, "Bad-Name", "---\nschema: rule-note/1\nstate: open\n---\nbody\n")
    assert [n["id"] for n in notes.all_notes(ws)] == [good]
    assert [n["id"] for n in notes.all_notes(ws, state="open")] == [good]
    assert notes.all_notes(ws, state="closed") == []
    assert notes.open_count(ws) == 1
    probs = notes.problems(ws)
    assert len(probs) == 3
    assert any(p.startswith("rules/notes/no-header.md: ") and "--- header" in p
               for p in probs)
    assert any(p.startswith("rules/notes/bad-yaml.md: ") for p in probs)
    assert any(p.startswith("rules/notes/Bad-Name.md: ") and "not a note ID" in p
               for p in probs)


def test_no_notes_folder_means_no_notes_and_no_problems(ws):
    assert not notes.notes_dir(ws).exists()
    assert notes.all_notes(ws) == [] and notes.problems(ws) == []
    assert notes.open_count(ws) == 0


def test_a_good_workspace_has_no_problems(ws):
    notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")
    assert notes.problems(ws) == []


# --------------------------------------------------------------------------- #
# add: which rules are known, and the evidence paths
# --------------------------------------------------------------------------- #


def test_a_rule_known_only_from_rules_approved_may_be_noted(ws):
    d = ws / facts.APPROVED_RULES_DIR
    d.mkdir(parents=True)
    (d / "cluster.yaml").write_text(yaml.safe_dump([
        {"id": "made-up-approved"}, "not a rule", {"no_id": True}]), encoding="utf-8")
    (d / "empty.yaml").write_text("", encoding="utf-8")
    assert notes.add(ws, pool=POOL, rule="made-up-approved", why=WHY,
                     by="x")["state"] == "added"


def test_with_no_fit_file_only_pack_and_approved_rules_are_known(ws):
    facts.fitted_path(ws).unlink()
    with pytest.raises(notes.NoteError, match="not a rule Ascender knows"):
        notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")
    pack_rule = sorted(notes.drafts._pack_ids())[0]
    assert notes.add(ws, pool=POOL, rule=pack_rule, why=WHY, by="x")["state"] == "added"


def test_a_rule_fitted_for_another_pool_is_not_known_for_this_one(ws):
    with pytest.raises(notes.NoteError, match="pool oak's fit"):
        notes.add(ws, pool="oak", rule=RULE, why=WHY, by="x")


def test_evidence_outside_the_workspace_is_named_by_its_full_path(ws, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    inside = ws / "cluster.yaml"
    res = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x",
                    evidence=[str(outside), str(inside)])
    body = res["note"]["body"]
    assert f"- `{outside}`" in body and "- `cluster.yaml`" in body
    [ev] = _events(ws, "rule-noted")
    assert ev["detail"]["evidence"] == [str(outside), "cluster.yaml"]


def test_a_missing_absolute_evidence_path_is_refused(ws, tmp_path):
    with pytest.raises(notes.NoteError, match="no such file or folder"):
        notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x",
                  evidence=[str(tmp_path / "gone.txt")])
    assert not notes.notes_dir(ws).exists()


def test_a_note_with_no_evidence_says_none_given(ws):
    body = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["note"]["body"]
    assert "## Evidence\n\n- none given\n" in body


# --------------------------------------------------------------------------- #
# close
# --------------------------------------------------------------------------- #


def test_close_needs_someone_named_and_changes_nothing(ws):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    before = notes.path_of(ws, nid).read_text(encoding="utf-8")
    with pytest.raises(notes.NoteError, match="say who closes it"):
        notes.close(ws, nid, why="done", by="  ")
    assert notes.path_of(ws, nid).read_text(encoding="utf-8") == before
    assert _events(ws, "rule-note-closed") == []


def test_close_names_a_rule_draft_when_there_is_no_change_draft(ws):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    (ws / notes.drafts.DRAFTS / f"{notes.drafts.PREFIX}made-up-new").mkdir(parents=True)
    res = notes.close(ws, nid, why="drafted a new rule", by="x", draft="made-up-new")
    assert res["draft"] == "rules/drafts/rule-made-up-new"
    assert "(draft `rules/drafts/rule-made-up-new`)" in notes.read(ws, nid)["body"]


def test_closing_again_with_the_same_reason_but_another_draft_is_refused(ws):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    notes.close(ws, nid, why="done", by="x")
    (ws / notes.drafts.DRAFTS / f"{notes.drafts.PREFIX}made-up-new").mkdir(parents=True)
    with pytest.raises(notes.NoteError, match="already closed"):
        notes.close(ws, nid, why="done", by="x", draft="made-up-new")
    assert notes.close(ws, nid, why="done", by="other")["state"] == "already"
    assert len(_events(ws, "rule-note-closed")) == 1


# --------------------------------------------------------------------------- #
# verdicts
# --------------------------------------------------------------------------- #


def test_verdicts_say_none_for_a_day_not_judged_and_no_verdict_for_a_missing_rule(ws):
    for d in (D1, D2, D3):
        p8.write_day(ws, d, {"vllm:num_preemptions_total": {POOL: "live"}})
    p8.write_verdicts(ws, D1, POOL, [p8.verdict(RULE, "warn", 0.4)])
    p8.write_verdicts(ws, D2, POOL, [p8.verdict("made-up-other", "ok", 0.1)])
    assert notes.verdicts(ws, POOL, RULE) == {D1: "warn", D2: "no verdict", D3: None}
    assert notes.verdicts(ws, "oak", RULE) == {D1: None, D2: None, D3: None}


# --------------------------------------------------------------------------- #
# same_but_closed
# --------------------------------------------------------------------------- #


def _open_and_closed(ws):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    p = notes.path_of(ws, nid)
    old = p.read_text(encoding="utf-8")
    notes.close(ws, nid, why="done", by="y")
    return old, p.read_text(encoding="utf-8")


def test_same_but_closed_is_true_for_a_real_close(ws):
    old, new = _open_and_closed(ws)
    assert notes.same_but_closed(old, new)


@pytest.mark.parametrize("bad", ["not a note", "---\nschema: [unclosed\n---\nx\n"])
def test_same_but_closed_is_false_for_text_that_is_not_a_note(ws, bad):
    old, new = _open_and_closed(ws)
    assert not notes.same_but_closed(bad, new)
    assert not notes.same_but_closed(old, bad)


def test_same_but_closed_is_false_when_anything_else_changed(ws):
    old, new = _open_and_closed(ws)
    assert not notes.same_but_closed(new, new)                     # old not open
    assert not notes.same_but_closed(old, old)                     # new not closed
    assert not notes.same_but_closed(old, new.replace(f"rule: {RULE}", "rule: other"))
    assert not notes.same_but_closed(old, new.replace("closed_why: done", "closed_why: ''"))
    assert not notes.same_but_closed(old, new.replace(WHY, "Another reason."))
