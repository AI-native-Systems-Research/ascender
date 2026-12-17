"""The go record's refusals (ascender/investigation/runtime/goes.py).

tests/test_go_record.py runs a go end to end through a case. This file
checks the paths where the record must say no, in process, on made-up
studies:
- use() and use_rule() refuse a go or an approval they can't record
  rightly, and write nothing then;
- a study DB or an old review record that can't be read refuses, since it
  could hold the go: "can't be told" is never read as "not used";
- require() refuses a recorded go whose check can't be read again, and an
  approval under the standing rule when the workspace can't be told.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from ascender import standing_rule
from ascender.investigation import _config
from ascender.investigation.runtime import goes
from ascender.investigation.runtime.store import open_store

DIGEST = "sha256:" + "a" * 64


def _study(tmp_path: Path, name: str = "s1") -> tuple[Path, Path]:
    """A study with its study.json, and the workspace's runs/ folder."""
    runs_root = tmp_path / "ws" / "runs"
    study = tmp_path / "studies" / name
    study.mkdir(parents=True)
    (study / "study.json").write_text(json.dumps({
        "schema": "investigation.study/v1", "name": name,
        "target": {"repo_name": "repo", "path": str(tmp_path / "repo")},
        "runs_dir": str(runs_root / "repo" / name)}), encoding="utf-8")
    return study, runs_root


def _chat_go(**over) -> dict:
    """What check() returns for a go typed in chat (G3's check passed)."""
    facts = {"ok": True, "kind": "plan", "source": "chat", "who": "Avery",
             "short_code": "ains.approval/plan-aaaa", "subject": "plan.md",
             "subject_digest": DIGEST, "quote": "go for plan-aaaa",
             "quote_digest": "sha256:" + "b" * 64}
    facts.update(over)
    facts.setdefault("use_key", goes.use_key(facts))
    return facts


def _bad_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this is not a database " * 64)
    return path


def _not_a_runtime_db(path: Path) -> Path:
    """A SQLite file with no meta table: the store refuses to open it. (A file
    that is not SQLite at all would do too, but the store then leaves its
    connection open, and the warning lands in a later test.)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE other(id INTEGER)")
    conn.commit()
    conn.close()
    return path


def _other_db(runs_root: Path, name: str = "other") -> Path:
    return runs_root / "repo" / name / ".runtime" / "runtime.sqlite3"


# --- check and db_path ----------------------------------------------------- #

@pytest.mark.parametrize("given", [{}, {"item": Path("x.md"), "quote": "go"}])
def test_a_go_comes_from_an_item_or_a_quote_never_both_or_neither(tmp_path, given):
    with pytest.raises(goes.GoError, match="inbox item, or a quote"):
        goes.check("plan", tmp_path / "plan.md", **given)


def test_a_broken_study_json_refuses_to_name_the_db(tmp_path):
    study, _ = _study(tmp_path)
    (study / "study.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(goes.GoError, match="study.json"):
        goes.db_path(study)


# --- use(): what it refuses, writing nothing -------------------------------- #

@pytest.mark.parametrize("facts, kw, why", [
    (dict(_chat_go(), ok=False), {}, "the go check did not pass"),
    (_chat_go(kind="launch"), {}, "kind must be one of"),
    (_chat_go(source="email"), {}, "source must be one of"),
    (_chat_go(), {"case_id": "  "}, "give its ID"),
    (_chat_go(), {"action": ""}, "say what the go is used for"),
    (_chat_go(use_key=["chat", "plan", DIGEST, "sha256:other"]), {},
     "does not match its check"),
    (_chat_go(source="inbox", item_id="i-1"), {}, "item's path and its answer's digest"),
    (_chat_go(quote=""), {}, "a chat go needs what the owner typed"),
    (_chat_go(source="ui", quote_digest=None), {}, "a ui go needs what the owner typed"),
])
def test_use_refuses_a_go_it_cannot_record_rightly(tmp_path, facts, kw, why):
    study, runs_root = _study(tmp_path)
    args = {"case_id": "F-1", "action": "plan approval of F-1", **kw}
    with pytest.raises(goes.GoError, match=why):
        goes.use(study, facts, runs_root=runs_root, **args)
    assert not goes.db_path(study).exists()


def test_an_inbox_go_whose_item_cannot_be_read_is_refused(tmp_path):
    study, runs_root = _study(tmp_path)
    facts = _chat_go(source="inbox", item_id="i-1", quote=None, quote_digest=None,
                     item_path=str(tmp_path / "inbox" / "i-1.md"),
                     answer_digest="sha256:" + "c" * 64)
    assert facts["use_key"] == ["inbox", "i-1"]
    with pytest.raises(goes.GoError, match="inbox item can't be read: .*does not exist"):
        goes.use(study, facts, case_id="F-1", action="plan", runs_root=runs_root)
    assert not goes.db_path(study).exists()


def test_a_go_is_not_recorded_while_another_study_db_cannot_be_read(tmp_path):
    study, runs_root = _study(tmp_path)
    bad = _bad_db(_other_db(runs_root))
    with pytest.raises(goes.GoError, match="used for another finding can't be told") as e:
        goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=runs_root)
    assert str(bad) in str(e.value)
    assert not goes.db_path(study).exists()


def test_a_go_is_not_recorded_without_the_runs_folder(tmp_path):
    study, _ = _study(tmp_path)
    with pytest.raises(goes.GoError, match="runs/ folder is not known"):
        goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=None)


def test_a_study_db_from_before_the_goes_tables_holds_no_go(tmp_path):
    study, runs_root = _study(tmp_path)
    old = _other_db(runs_root, "old")
    old.parent.mkdir(parents=True)
    conn = sqlite3.connect(old)
    conn.execute("CREATE TABLE meta(id INTEGER)")
    conn.commit()
    conn.close()
    assert goes.used_elsewhere(goes.use_key(_chat_go()), runs_root=runs_root) is None
    assert goes.rule_used_for_file("plan", DIGEST, runs_root=runs_root) is None
    row = goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=runs_root)
    assert (row["case_id"], row["source"], row["who"]) == ("F-1", "chat", "Avery")


def test_a_go_whose_text_holds_a_secret_is_not_recorded(tmp_path):
    study, runs_root = _study(tmp_path)
    env = {"API_TOKEN": "tok-0123456789abcdef"}
    with pytest.raises(goes.GoError, match=r"the go is not recorded: .*\$API_TOKEN") as e:
        goes.use(study, _chat_go(), case_id="F-1", runs_root=runs_root, env=env,
                 action="plan, tok-0123456789abcdef")
    assert "tok-0123456789abcdef" not in str(e.value)
    assert goes.list_used(study) == []


def test_a_go_is_refused_when_the_study_db_cannot_be_opened(tmp_path):
    study, runs_root = _study(tmp_path)
    goes.db_path(study).mkdir(parents=True)     # a folder where the DB goes
    with pytest.raises(goes.GoError, match="runtime DB can't be opened"):
        goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=runs_root)


# --- an older study's review record ----------------------------------------- #

def _review_record(study: Path, body: str) -> Path:
    rp = study / "reviews" / f"plan-{'a' * 16}.json"
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(body, encoding="utf-8")
    return rp


@pytest.mark.parametrize("body", ["{not json", json.dumps({"check": "no"}), "[]"])
def test_an_old_review_record_that_cannot_be_read_refuses_the_go(tmp_path, body):
    study, runs_root = _study(tmp_path)
    rp = _review_record(study, body)
    with pytest.raises(goes.GoError, match="old review record for this file can't be read"):
        goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=runs_root)
    with pytest.raises(goes.GoError, match=str(rp.name)):
        goes.used(study, goes.use_key(_chat_go()), runs_root=runs_root, facts=_chat_go())
    assert not goes.db_path(study).exists()


def test_an_old_review_record_of_this_go_marks_it_used(tmp_path):
    study, runs_root = _study(tmp_path)
    old = {k: v for k, v in _chat_go().items() if k != "use_key"}
    rp = _review_record(study, json.dumps({"at": "2026-01-02T03:04:05Z", "check": old}))
    row = goes.used(study, goes.use_key(old), runs_root=runs_root, facts=_chat_go())
    assert row["action"] == str(rp) and row["go_id"] is None
    with pytest.raises(goes.GoError, match="already used .*a go is used once"):
        goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=runs_root)


def test_an_old_review_record_of_another_go_leaves_this_one_free(tmp_path):
    study, runs_root = _study(tmp_path)
    other = {k: v for k, v in _chat_go(quote_digest="sha256:" + "d" * 64).items()
             if k != "use_key"}
    _review_record(study, json.dumps({"at": "2026-01-02T03:04:05Z", "check": other}))
    row = goes.use(study, _chat_go(), case_id="F-1", action="plan", runs_root=runs_root)
    assert [r["go_id"] for r in goes.list_used(study)] == [row["go_id"]]


# --- reading a study's own DB ----------------------------------------------- #

def test_a_study_db_that_cannot_be_read_refuses_used_and_the_listing(tmp_path):
    study, runs_root = _study(tmp_path)
    _not_a_runtime_db(goes.db_path(study))
    with pytest.raises(goes.GoError, match="runtime DB can't be read"):
        goes.used(study, goes.use_key(_chat_go()), runs_root=runs_root)
    with pytest.raises(goes.GoError, match="runtime DB can't be read"):
        goes.list_used(study)


# --- under the standing rule ------------------------------------------------ #

class _Grant:
    ok = True

    def record(self):
        return {"rule_event": "ev-1", "rule_by": "Avery",
                "rule_on_at": "2026-01-01T00:00:00Z", "why": "the rule is on"}


@pytest.fixture
def rule_on(monkeypatch):
    monkeypatch.setattr(standing_rule, "check_plan", lambda ws: _Grant())


def _plan(study: Path) -> Path:
    p = study / "plan.md"
    p.write_text("# plan\n", encoding="utf-8")
    return p


@pytest.mark.parametrize("kw, why", [
    ({"case_id": ""}, "give its ID"),
    ({"action": " "}, "say what the approval is used for"),
    ({"subject": Path("missing.md")}, "missing.md"),
])
def test_use_rule_refuses_what_it_cannot_record_rightly(tmp_path, rule_on, kw, why):
    study, runs_root = _study(tmp_path)
    args = {"kind": "plan", "subject": _plan(study), "case_id": "F-1", "action": "plan",
            "workspace": tmp_path / "ws", "runs_root": runs_root, **kw}
    if "subject" in kw:
        args["subject"] = study / kw["subject"]
    with pytest.raises(goes.GoError, match=why):
        goes.use_rule(study, **args)
    assert not goes.db_path(study).exists()


def test_use_rule_is_refused_when_the_study_db_cannot_be_opened(tmp_path, rule_on):
    study, runs_root = _study(tmp_path)
    goes.db_path(study).mkdir(parents=True)
    with pytest.raises(goes.GoError, match="runtime DB can't be opened"):
        goes.use_rule(study, kind="plan", subject=_plan(study), case_id="F-1",
                      action="plan", workspace=tmp_path / "ws", runs_root=runs_root)


def test_an_approval_whose_text_holds_a_secret_is_not_recorded(tmp_path, rule_on):
    study, runs_root = _study(tmp_path)
    env = {"API_TOKEN": "tok-0123456789abcdef"}
    with pytest.raises(goes.GoError, match=r"under the standing rule is not recorded: "
                                           r".*\$API_TOKEN") as e:
        goes.use_rule(study, kind="plan", subject=_plan(study), case_id="F-1",
                      action="plan, tok-0123456789abcdef", workspace=tmp_path / "ws",
                      runs_root=runs_root, env=env)
    assert "tok-0123456789abcdef" not in str(e.value)
    assert goes.list_used(study) == []


def test_use_rule_refuses_a_row_another_writer_recorded_first(tmp_path, rule_on,
                                                              monkeypatch):
    """The read before the INSERT saw nothing, but the INSERT finds the row:
    the one INSERT decides, and the approval is refused as used."""
    study, runs_root = _study(tmp_path)
    plan = _plan(study)
    args = dict(kind="plan", subject=plan, case_id="F-1", action="plan",
                workspace=tmp_path / "ws", runs_root=runs_root)
    first = goes.use_rule(study, **args)
    monkeypatch.setattr(goes, "used_elsewhere", lambda *a, **k: None)
    monkeypatch.setattr(goes, "rule_used_for_file", lambda *a, **k: None)
    with pytest.raises(goes.GoError, match=f"already used \\(go {first['go_id']} .*"
                                           "a go is used once"):
        goes.use_rule(study, **args)
    assert [r["go_id"] for r in goes.list_used(study)] == [first["go_id"]]


def test_rule_used_for_file_refuses_without_runs_or_with_an_unreadable_db(tmp_path):
    _, runs_root = _study(tmp_path)
    with pytest.raises(goes.GoError, match="runs/ folder is not known"):
        goes.rule_used_for_file("plan", DIGEST, runs_root=None)
    bad = _bad_db(_other_db(runs_root))
    with pytest.raises(goes.GoError, match="approved under the standing rule before "
                                           "can't be told") as e:
        goes.rule_used_for_file("plan", DIGEST, runs_root=runs_root)
    assert str(bad) in str(e.value)


# --- require(): the proof --------------------------------------------------- #

def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def test_require_refuses_a_file_that_cannot_be_read(tmp_path):
    study, _ = _study(tmp_path)
    with pytest.raises(goes.GoError, match="plan.md: No such file"):
        goes.require(study, kind="plan", file=Path("plan.md"))


def test_require_refuses_when_the_study_db_cannot_be_read(tmp_path):
    study, _ = _study(tmp_path)
    _plan(study)
    _not_a_runtime_db(goes.db_path(study))
    with pytest.raises(goes.GoError, match="runtime DB can't be read"):
        goes.require(study, kind="plan", file=Path("plan.md"))


def test_require_refuses_a_go_whose_recorded_check_cannot_be_read(tmp_path):
    study, _ = _study(tmp_path)
    plan = _plan(study)
    st = open_store(goes.db_path(study), create=True)
    try:
        st.insert_go({"go_id": "go-1", "use_key": "[\"chat\"]", "kind": "plan",
                      "case_id": "F-1", "action": "plan", "who": "Avery",
                      "source": "chat", "short_code": "ains.approval/plan-aaaa",
                      "subject": "plan.md", "subject_digest": _sha(plan),
                      "quote": "go", "quote_digest": DIGEST,
                      "check_json": "{not json", "used_at": "2026-01-02T03:04:05Z"})
    finally:
        st.close()
    with pytest.raises(goes.GoError, match="go go-1: the go's recorded check can't be read"):
        goes.require(study, kind="plan", file=Path("plan.md"))


def test_require_refuses_a_rule_approval_when_the_workspace_cannot_be_told(
        tmp_path, rule_on, monkeypatch):
    study, runs_root = _study(tmp_path)
    plan = _plan(study)
    row = goes.use_rule(study, kind="plan", subject=plan, case_id="F-1", action="plan",
                        workspace=tmp_path / "ws", runs_root=runs_root)

    def no_workspace():
        raise _config.ConfigError("no workspace is set")
    monkeypatch.setattr(_config, "runs_root", no_workspace)
    with pytest.raises(goes.GoError, match=f"approval {row['go_id']} under the standing "
                                           "rule: the workspace can't be told"):
        goes.require(study, kind="plan", file=Path("plan.md"))


@pytest.mark.parametrize("text, want", [
    (None, None),
    (20260102, None),
    ("not a time", None),
    ("2026-01-02T03:04:05Z", "2026-01-02T03:04:05+00:00"),
    ("2026-01-02T03:04:05", "2026-01-02T03:04:05+00:00"),
    ("2026-01-02T05:04:05+02:00", "2026-01-02T05:04:05+02:00"),
])
def test_when_reads_a_record_time_or_gives_none(text, want):
    """require() takes an old review record as proof only when its time is
    before the go record began; a time it can't read is never before."""
    got = goes._when(text)
    assert (got.isoformat() if got else None) == want
