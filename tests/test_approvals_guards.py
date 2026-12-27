"""The approvals seam's own refusals (ascender.seams.approvals), in-process.

Each go and launch call checks its input before it reaches the runtime:
the go kind, one source of the go (an inbox item or a typed quote), a live
source and a name for a typed go, and the study in check_go's facts. The
runtime's own refusals (GoError, Refused) come back as ApprovalError with
their text. These tests use a made-up workspace and stand-ins for the
runtime calls, so no study or runtime DB is needed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ascender import inbox, unattended
from ascender.cases import store
from ascender.launcher import Refused, ToolError
from ascender.seams import approvals
from ascender.seams.approvals import ApprovalError

CASE = {"case_id": "c-1", "cluster_id": "c1", "pool_id": "oak", "title": "Slow start"}
UNATTENDED = {unattended.ENV: "1"}


class FakeTools:
    """Records each call; raises `fail` when it is set."""

    def __init__(self, fail: Exception | None = None, result=None) -> None:
        self.fail = fail
        self.result = result if result is not None else {"ok": True}
        self.calls: list[tuple[str, tuple, dict]] = []

    def _call(self, name, *args, **kw):
        self.calls.append((name, args, kw))
        if self.fail is not None:
            raise self.fail
        return self.result

    def go_card(self, *a, **kw):
        return self._call("go_card", *a, **kw)

    def approve_launch(self, *a, **kw):
        return self._call("approve_launch", *a, **kw)

    def approve_launch_under_rule(self, *a, **kw):
        return self._call("approve_launch_under_rule", *a, **kw)

    def launch(self, *a, **kw):
        return self._call("launch", *a, **kw)

    def approvals(self, *a, **kw):
        return self._call("approvals", *a, **kw)


def _seam(ws: Path, tools=None, environ=None) -> approvals.LocalApprovals:
    return approvals.local(ws, tools or FakeTools(), environ if environ is not None else {})


def _refused(text: str) -> Refused:
    return Refused("call", text)


# -- go kinds ----------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ["launch", "", "Plan"])
def test_ask_go_refuses_a_kind_that_is_not_a_go_kind(tmp_path, kind):
    tools = FakeTools()
    with pytest.raises(ApprovalError, match="kind must be one of"):
        _seam(tmp_path, tools).ask_go(CASE, tmp_path, kind, tmp_path / "plan.md")
    assert tools.calls == []


def test_ask_go_names_the_finding_in_the_header_only_when_it_has_a_title(tmp_path):
    tools = FakeTools()
    seam = _seam(tmp_path, tools)
    seam.ask_go(CASE, tmp_path, "plan", tmp_path / "plan.md")
    seam.ask_go(dict(CASE, title=""), tmp_path, "draft", tmp_path / "answer.md")
    first, second = (kw["header"] for _, _, kw in tools.calls)
    assert first == {"case_id": "c-1", "cluster_id": "c1", "pool_id": "oak",
                     "finding": "Slow start"}
    assert second == {"case_id": "c-1", "cluster_id": "c1", "pool_id": "oak"}
    assert tools.calls[0][2]["inbox"] == inbox.inbox_dir(tmp_path)


def test_check_go_refuses_a_kind_that_is_not_a_go_kind(tmp_path):
    with pytest.raises(ApprovalError, match="kind must be one of"):
        _seam(tmp_path).check_go(CASE, tmp_path, "launch", tmp_path / "p.md",
                                 quote="go", who="Avery")


# -- where a go comes from ---------------------------------------------------- #


@pytest.mark.parametrize("item,quote", [(None, None), ("i-1", "go")])
def test_check_go_wants_exactly_one_of_an_item_and_a_quote(tmp_path, item, quote):
    with pytest.raises(ApprovalError, match="an inbox item, or a chat quote"):
        _seam(tmp_path).check_go(CASE, tmp_path, "plan", tmp_path / "p.md",
                                 item=item, quote=quote, who="Avery")


@pytest.mark.parametrize("source", ["inbox", "standing-rule", ""])
def test_check_go_refuses_a_typed_go_from_a_source_that_is_not_live(tmp_path, source):
    with pytest.raises(ApprovalError, match="a typed go comes from") as exc:
        _seam(tmp_path).check_go(CASE, tmp_path, "plan", tmp_path / "p.md",
                                 quote="go", who="Avery", source=source)
    assert repr(source) in str(exc.value)


@pytest.mark.parametrize("who", [None, "", "   "])
def test_check_go_refuses_a_typed_go_with_no_one_named(tmp_path, who):
    with pytest.raises(ApprovalError, match="needs who gave it"):
        _seam(tmp_path).check_go(CASE, tmp_path, "draft", tmp_path / "a.md",
                                 quote="go", who=who, source="ui")


def test_check_go_refuses_a_typed_go_when_unattended(tmp_path):
    with pytest.raises(unattended.Refused, match="a plan go typed in chat"):
        _seam(tmp_path, environ=UNATTENDED).check_go(
            CASE, tmp_path, "plan", tmp_path / "p.md", quote="go", who="Avery")


def test_check_go_turns_the_runtimes_refusal_into_an_approval_error(tmp_path, monkeypatch):
    def check(*a, **kw):
        raise approvals.goes_mod.GoError("the short code does not match")
    monkeypatch.setattr(approvals.goes_mod, "check", check)
    with pytest.raises(ApprovalError) as exc:
        _seam(tmp_path).check_go(CASE, tmp_path, "draft", tmp_path / "a.md",
                                 quote="go", who="Avery")
    assert str(exc.value) == "the draft go is refused: the short code does not match"


def test_check_go_passes_a_typed_gos_source_and_an_items_as_chat(tmp_path, monkeypatch):
    seen = []

    def check(kind, subject, **kw):
        seen.append(kw)
        return {"kind": kind, "use_key": ["k", len(seen)]}
    monkeypatch.setattr(approvals.goes_mod, "check", check)
    monkeypatch.setattr(approvals.goes_mod, "used", lambda *a, **kw: None)
    item = inbox.inbox_dir(tmp_path) / "i-1.md"
    item.parent.mkdir(parents=True)
    item.write_text("---\ncase_id: c-1\n---\nbody\n", encoding="utf-8")
    seam = _seam(tmp_path)
    facts = seam.check_go(CASE, tmp_path / "s", "plan", tmp_path / "p.md",
                          quote="go", who="Avery", source="ui")
    seam.check_go(CASE, tmp_path / "s", "plan", tmp_path / "p.md", item="i-1", source="ui")
    assert facts["study"] == str(tmp_path / "s")
    assert seen[0]["source"] == "ui" and seen[0]["item"] is None
    assert seen[1]["source"] == "chat" and seen[1]["item"] == item


# -- used once ---------------------------------------------------------------- #


def test_case_dbs_skips_a_study_whose_db_cannot_be_told_or_does_not_exist(tmp_path,
                                                                          monkeypatch):
    c = store.new_case(case_id="c-1", cluster_id="c1", pool_id="oak", namespace="ns",
                       title="t", cause_label="slow-start", baseline={},
                       goal={"goal_id": "g1", "priority": 1, "why": "test"},
                       opened_by="Avery", opened_from="signals", at="2026-01-02T03:04:05Z")
    c["studies"] = [{"path": "runs/lost"}, {"path": "runs/none"}, {"path": "runs/kept"}]
    store.LocalWorkQueue(tmp_path).save(c)
    kept = tmp_path / "runs" / "kept" / "runtime.db"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"")

    def db_path(study):
        if study.name == "lost":
            raise approvals.goes_mod.GoError("no study.json")
        return study / "runtime.db"
    monkeypatch.setattr(approvals.goes_mod, "db_path", db_path)
    assert _seam(tmp_path)._case_dbs() == [kept]


def test_not_used_turns_an_unreadable_db_into_an_approval_error(tmp_path, monkeypatch):
    def used(*a, **kw):
        raise approvals.goes_mod.GoError("the study's runtime DB can't be read: bad")
    monkeypatch.setattr(approvals.goes_mod, "used", used)
    with pytest.raises(ApprovalError, match="runtime DB can't be read: bad"):
        _seam(tmp_path)._not_used(tmp_path, {"kind": "plan", "use_key": ["k"]})


def test_use_go_refuses_facts_that_name_no_study(tmp_path, monkeypatch):
    monkeypatch.setattr(approvals.goes_mod, "use",
                        lambda *a, **kw: pytest.fail("use was called"))
    for facts in ({"use_key": ["k"]}, {"use_key": ["k"], "study": ""}):
        with pytest.raises(ApprovalError, match="needs check_go's facts"):
            _seam(tmp_path).use_go(CASE, facts, for_what="plan")


def test_use_go_turns_the_runtimes_refusal_into_an_approval_error(tmp_path, monkeypatch):
    monkeypatch.setattr(approvals.goes_mod, "used", lambda *a, **kw: None)

    def use(*a, **kw):
        raise approvals.goes_mod.GoError("this plan go was already used")
    monkeypatch.setattr(approvals.goes_mod, "use", use)
    with pytest.raises(ApprovalError) as exc:
        _seam(tmp_path).use_go(CASE, {"study": str(tmp_path), "use_key": ["k"]},
                               for_what="plan")
    assert str(exc.value) == "this plan go was already used"
    assert not store.cases_dir(tmp_path).exists()


# -- under the standing rule -------------------------------------------------- #


@pytest.mark.parametrize("kind", ["issue", "rung3", "launch"])
def test_use_rule_go_refuses_a_kind_other_than_plan_or_draft(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(approvals.goes_mod, "use_rule",
                        lambda *a, **kw: pytest.fail("use_rule was called"))
    with pytest.raises(ApprovalError, match=f"only a plan or a draft .* not a {kind}$"):
        _seam(tmp_path).use_rule_go(CASE, tmp_path, kind, tmp_path / "x.md", for_what="x")


def test_use_rule_go_turns_the_runtimes_refusal_into_an_approval_error(tmp_path,
                                                                       monkeypatch):
    def use_rule(*a, **kw):
        raise approvals.goes_mod.GoError("the standing rule is off")
    monkeypatch.setattr(approvals.goes_mod, "use_rule", use_rule)
    with pytest.raises(ApprovalError) as exc:
        _seam(tmp_path).use_rule_go(CASE, tmp_path, "draft", tmp_path / "a.md",
                                    for_what="answer")
    assert str(exc.value) == ("the draft is not approved under the standing rule: "
                              "the standing rule is off")


def test_goes_reads_no_rows_when_the_db_cannot_be_read(tmp_path, monkeypatch):
    def list_used(study):
        raise approvals.goes_mod.GoError("no runtime DB")
    monkeypatch.setattr(approvals.goes_mod, "list_used", list_used)
    assert _seam(tmp_path).goes(tmp_path) == []


# -- launches ----------------------------------------------------------------- #


def test_approve_launch_under_rule_turns_a_refusal_into_an_approval_error(tmp_path):
    tools = FakeTools(fail=_refused("  over the cost limit\n"))
    with pytest.raises(ApprovalError) as exc:
        _seam(tmp_path, tools).approve_launch_under_rule(tmp_path, "p-1",
                                                         estimate_text="2 GPU hours")
    assert str(exc.value) == ("the launch is not approved under the standing rule: "
                              "over the cost limit")


@pytest.mark.parametrize("source", ["standing-rule", "", "Chat"])
def test_approve_launch_refuses_a_source_it_does_not_know(tmp_path, source):
    tools = FakeTools()
    with pytest.raises(ApprovalError, match="source must be chat, ui or inbox"):
        _seam(tmp_path, tools).approve_launch(tmp_path, "p-1", source=source,
                                              code="AB12", quote="go", who="Avery")
    assert tools.calls == []


def test_approve_launch_sends_typed_fields_only_for_a_typed_go(tmp_path):
    tools = FakeTools()
    seam = _seam(tmp_path, tools)
    seam.approve_launch(tmp_path, "p-1", source="inbox", code="AB12", quote="go",
                        who="Avery")
    seam.approve_launch(tmp_path, "p-1", source="ui", code="AB12", quote="go", who="Avery")
    assert tools.calls[0][2] == {"source": "inbox"}
    assert tools.calls[1][2] == {"source": "ui", "code": "AB12", "quote": "go",
                                 "who": "Avery"}


def test_approve_launch_refuses_a_typed_go_when_unattended_but_not_an_inbox_go(tmp_path):
    tools = FakeTools()
    seam = _seam(tmp_path, tools, environ=UNATTENDED)
    with pytest.raises(unattended.Refused, match="a launch go typed in chat"):
        seam.approve_launch(tmp_path, "p-1", source="chat", code="AB12", quote="go",
                            who="Avery")
    assert tools.calls == []
    seam.approve_launch(tmp_path, "p-1", source="inbox")
    assert [c[0] for c in tools.calls] == ["approve_launch"]


def test_approve_launch_turns_a_refusal_into_an_approval_error(tmp_path):
    tools = FakeTools(fail=_refused("the code does not match\n"))
    with pytest.raises(ApprovalError) as exc:
        _seam(tmp_path, tools).approve_launch(tmp_path, "p-1", source="inbox")
    assert str(exc.value) == "the launch go is refused: the code does not match"


def test_launch_turns_a_refusal_into_an_approval_error(tmp_path):
    tools = FakeTools(fail=_refused(" not approved "))
    with pytest.raises(ApprovalError) as exc:
        _seam(tmp_path, tools).launch(tmp_path, "p-1")
    assert str(exc.value) == "the launch is refused: not approved"


@pytest.mark.parametrize("text", ["approvals: no runtime DB at x", "study Not Found"])
def test_launch_approvals_reads_none_when_the_study_has_no_db(tmp_path, text):
    assert _seam(tmp_path, FakeTools(fail=ToolError(text))).launch_approvals(tmp_path) == []


def test_launch_approvals_raises_any_other_tool_error(tmp_path):
    with pytest.raises(ToolError, match="the DB is locked"):
        _seam(tmp_path, FakeTools(fail=ToolError("the DB is locked"))).launch_approvals(
            tmp_path)
