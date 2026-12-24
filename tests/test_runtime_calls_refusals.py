"""The runtime's in-process calls (ascender/investigation/runtime/calls.py):
how each one refuses, and what `show` returns.

Each call stands in for a runtime command and must refuse the way that
command did, with a CallError the case code can show:

- a study whose study.json is broken, or that is in no git repo and no
  workspace, has no DB to open
- `show` turns a missing DB and an unknown id into a CallError
- header checks (bad key, reserved key, two lines) run before any DB is
  opened, so a bad header is reported even for a study with no DB
- `go_card` refuses an unknown kind and a subject file that is not there,
  and writes the same card only once
- the runtime's own refusals (unknown preparation, wrong code, rule off)
  come back as a CallError, and nothing is approved

Temp folders and made-up workspaces only (tests/phase4_fakes.World for the
ones that need a runtime DB). Nothing is launched.
"""
from __future__ import annotations

import json

import pytest

from ascender.investigation import _study
from ascender.investigation.runtime import calls, goes
from ascender.investigation.runtime.store import StoreError, open_store
from phase4_fakes import world  # noqa: F401  (fixture)


def _study_json(study, runs_dir):
    study.mkdir(parents=True, exist_ok=True)
    (study / "study.json").write_text(json.dumps({
        "schema": _study.SCHEMA, "name": study.name,
        "target": {"repo_name": "router", "path": str(study.parent / "router"),
                   "commit": "0" * 40},
        "runs_dir": str(runs_dir)}))
    assert _study.load(study) is not None, "the made-up study.json must be valid"
    return study


# --------------------------------------------------------------------------- #
# No DB to open
# --------------------------------------------------------------------------- #


def test_a_broken_study_json_is_a_call_error(tmp_path):
    study = tmp_path / "s1"
    study.mkdir()
    (study / "study.json").write_text("{not json")
    with pytest.raises(calls.CallError, match="study.json"):
        calls.show(study, "anything")


def test_a_study_in_no_repo_and_no_workspace_has_no_db(tmp_path):
    study = tmp_path / "loose"
    study.mkdir()
    with pytest.raises(calls.CallError, match="not inside a git repo"):
        calls.show(study, "anything")


def test_show_turns_a_missing_db_into_a_call_error(tmp_path):
    study = _study_json(tmp_path / "s1", tmp_path / "runs")
    with pytest.raises(calls.CallError, match="no runtime DB"):
        calls.show(study, "anything")
    assert not (tmp_path / "runs").exists(), "show must not create a DB"


def test_the_other_calls_leave_a_missing_db_as_a_store_error(tmp_path):
    study = _study_json(tmp_path / "s1", tmp_path / "runs")
    with pytest.raises(StoreError, match="no runtime DB"):
        calls.approvals(study)
    assert not (tmp_path / "runs").exists()


# --------------------------------------------------------------------------- #
# Header checks, before any DB
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("header,word", [
    ({"Case": "c1"}, "lower-case key"),
    ({"short_code": "abc"}, "writes that field itself"),
    ({"case": "one\ntwo"}, "one line only"),
], ids=["bad-key", "reserved", "two-lines"])
def test_a_bad_header_is_refused_before_the_db_is_opened(tmp_path, header, word):
    study = _study_json(tmp_path / "s1", tmp_path / "runs")
    with pytest.raises(calls.CallError, match=word):
        calls.inbox_item(study, "prep-x", inbox=tmp_path / "inbox", header=header)
    subject = tmp_path / "plan.md"
    subject.write_text("a plan\n")
    with pytest.raises(calls.CallError, match=word):
        calls.go_card("plan", subject, inbox=tmp_path / "inbox", header=header)
    assert not (tmp_path / "inbox").exists()


def test_a_launch_go_from_an_unknown_source_is_refused_before_the_db(tmp_path):
    # No study.json and no repo: the source is checked first, so this is the
    # source refusal, not the missing DB.
    with pytest.raises(calls.CallError, match="source must be one of inbox, chat, ui"):
        calls.approve_launch(tmp_path / "nowhere", "prep-x", source="email",
                             code="abc", quote="x", who="Avery")


# --------------------------------------------------------------------------- #
# go_card
# --------------------------------------------------------------------------- #


def test_go_card_refuses_an_unknown_kind_and_a_missing_subject(tmp_path):
    inbox = tmp_path / "inbox"
    subject = tmp_path / "plan.md"
    subject.write_text("a plan\n")
    with pytest.raises(calls.CallError, match="--kind must be one of"):
        calls.go_card("launch", subject, inbox=inbox)
    with pytest.raises(calls.CallError, match="--subject"):
        calls.go_card("plan", tmp_path / "gone.md", inbox=inbox)
    assert not inbox.exists() or not any(inbox.iterdir())


def test_go_card_writes_one_card_for_one_file(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    subject = tmp_path / "plan.md"
    subject.write_text("a plan\n")
    first = calls.go_card("plan", subject, inbox=inbox, header={"case": "c1"},
                          name="the plan")
    assert first["written"] is True and first["kind"] == "plan"
    assert len(first["short_code"]) == 12
    assert first["subject_digest"].startswith("sha256:")
    text = (inbox / first["item_path"].rsplit("/", 1)[1]).read_text()
    assert "the plan" in text and first["short_code"] in text
    again = calls.go_card("plan", subject, inbox=inbox, header={"case": "c1"},
                          name="the plan")
    assert again == dict(first, written=False)
    # A changed file is a different subject: a new card and a new code.
    subject.write_text("a changed plan\n")
    other = calls.go_card("plan", subject, inbox=inbox)
    assert other["written"] is True and other["short_code"] != first["short_code"]


# --------------------------------------------------------------------------- #
# With a runtime DB (a made-up workspace, one prepared launch)
# --------------------------------------------------------------------------- #


def _opened(w):
    from ascender.cases import stages
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res
    return w.study()


def test_show_finds_each_kind_and_refuses_an_unknown_id(world):
    w = world
    study = _opened(w)
    prep = w.prepared()
    st = open_store(goes.db_path(study), create=False)
    try:
        p = st.get_preparation(prep["prep_id"])
        work_id = p["work_id"]
        (msg_id,) = [m["message_id"] for m in st.list_messages(work_id)]
    finally:
        st.close()

    got = calls.show(study, prep["prep_id"])
    assert got["kind"] == "preparation" and got["prep_id"] == prep["prep_id"]
    assert got["approval"] is None

    got = calls.show(study, work_id)
    assert got["kind"] == "work"
    assert got["preparations"] == [prep["prep_id"]]
    assert got["messages"] == [msg_id]
    assert got["invocations"] == []
    assert isinstance(got["events"], list)

    got = calls.show(study, msg_id)
    assert got["kind"] == "message" and got["message_id"] == msg_id

    with pytest.raises(calls.CallError, match="no work, preparation, invocation or "
                                              "message 'nope'"):
        calls.show(study, "nope")


def test_runtime_refusals_come_back_as_call_errors(world):
    w = world
    study = _opened(w)
    prep = w.prepared(cost="about 10 min, $1")

    with pytest.raises(calls.CallError):
        calls.inbox_item(study, "prep-unknown", inbox=w.tmp / "inbox", env={})
    with pytest.raises(calls.CallError):
        calls.approve_launch(study, prep["prep_id"], source="chat", code="000000000000",
                             quote=f"{prep['prep_id']} 000000000000", who="Avery", env={})
    with pytest.raises(calls.CallError, match="standing rule is off"):
        calls.approve_launch_under_rule(study, prep["prep_id"], workspace=w.ws,
                                        estimate_text="about 10 min, $1", env={})

    assert calls.approvals(study) == []
    assert calls.show(study, prep["prep_id"])["approval"] is None
