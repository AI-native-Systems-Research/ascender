"""A code review's own question (a commit it can't find: fetched, supplied
or skip), answered in chat (`ascender inbox answer`) or on the page, the
same as an answer file would be. And what the inbox says can be answered
here is what `apply.answer` accepts, for both kinds of code-review item.

The answer files these tests write stand in for the owner, in a pytest
scratch folder only.
"""
from __future__ import annotations

import json

import pytest

import phase3_fakes as fk
import test_phase5_codereview as cr
from ascender import codereview, inbox, ledger, unattended
from ascender.cases import apply as apply_mod, stages
from ascender.cli import main as cli_main
from ascender.ui import actions, data

WHO = "Avery"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _ask(ws) -> dict:
    """The review's one question, the review not ready."""
    cr._prepare(ws, pool="pine")
    [it] = cr._items(ws)
    assert it["choices"] == ["fetched", "supplied", "skip"]
    return it


def _chat(ws, iid, **kw) -> dict:
    return apply_mod.answer(ws, iid, who=WHO, source="chat", tools=object(), appr=object(),
                            environ={}, **kw)


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _waiting(ws, capsys) -> str:
    capsys.readouterr()
    assert cli_main(["inbox", "--workspace", str(ws)]) == 0
    return capsys.readouterr().out


def test_skip_in_chat_closes_the_question_and_skips_the_review(ws, capsys):
    cr._vllm_days(ws)
    it = _ask(ws)
    iid = it["item_id"]
    assert iid in _waiting(ws, capsys)
    capsys.readouterr()
    assert cli_main(["inbox", "answer", iid, "--choice", "skip", "--who", WHO,
                     "--workspace", str(ws)]) == 0
    assert "the review is skipped" in capsys.readouterr().out
    assert inbox.status(ws, it) == "handled"
    assert iid not in _waiting(ws, capsys)
    assert cr._material(ws)["status"] == "skipped"
    [ev] = _events(ws, "code-review-skipped")
    assert (ev["source"], ev["who"]) == ("chat", WHO)
    assert not inbox.answers_dir(ws).exists()
    # the next run reads the chat answer back: still skipped, nothing asked again
    code, _ = cr._prepare(ws, pool="pine")
    assert code == 0 and cr._material(ws)["status"] == "skipped"
    assert [i["item_id"] for i in cr._items(ws)] == [iid]
    assert len(_events(ws, "code-review-skipped")) == 1


def test_skip_on_the_page_closes_the_question(ws):
    cr._vllm_days(ws)
    it = _ask(ws)
    iid = it["item_id"]
    [view] = [v for v in data.inbox_view(ws) if v["item_id"] == iid]
    assert view["answerable"] and view["wants_value"]
    form = {"step": ["do"], "digest": [data.item_digest(ws, iid)], "choice": ["skip"],
            "who": [WHO]}
    done = actions.run(ws, "answer", iid, form, {})
    assert isinstance(done, actions.Done)
    assert inbox.status(ws, it) == "handled"
    assert cr._material(ws)["status"] == "skipped"
    [ev] = _events(ws, "code-review-skipped")
    assert (ev["source"], ev["who"]) == ("ui", WHO)
    [view] = [v for v in data.inbox_view(ws) if v["item_id"] == iid]
    assert not view["answerable"]
    assert not inbox.answers_dir(ws).exists()


def test_a_supplied_commit_in_chat_is_used_now_and_by_the_next_run(ws, tmp_path):
    c = cr.make_repo(tmp_path / "vllm-clone")
    cr._repos(ws, tmp_path / "vllm-clone")
    cr._vllm_days(ws, old_tag="v0.9.0", new_tag="v1.1.0")
    it = _ask(ws)
    iid = it["item_id"]
    res = _chat(ws, iid, choice="supplied", value=c["old"][:10])
    assert res["result"].startswith(f"used old {c['old'][:10]}")
    assert "the review is ready" in res["result"]
    m = cr._material(ws)
    assert m["status"] == "ready" and m["old"]["full"] == c["old"]
    assert m["old"]["how"] == "supplied" and f"chat answer {iid}" in m["old"]["source"]
    [ev] = _events(ws, "fact-supplied")
    assert (ev["source"], ev["who"]) == ("chat", WHO)
    assert inbox.status(ws, it) == "handled"
    # the next run picks the commit up again, from the chat answer's event
    before = (cr._folder(ws) / codereview.MATERIAL_JSON).read_text()
    code, _ = cr._prepare(ws, pool="pine")
    assert code == 0
    assert (cr._folder(ws) / codereview.MATERIAL_JSON).read_text() == before
    assert len(_events(ws, "fact-supplied")) == 1
    assert not inbox.answers_dir(ws).exists()


@pytest.mark.parametrize("value", [None, "not-a-commit", "abc12"])
def test_a_supplied_value_that_names_no_commit_is_refused_and_nothing_is_recorded(
        ws, tmp_path, value):
    cr.make_repo(tmp_path / "vllm-clone")
    cr._repos(ws, tmp_path / "vllm-clone")
    cr._vllm_days(ws, old_tag="v0.9.0", new_tag="v1.1.0")
    it = _ask(ws)
    before = cr._tree(ws)
    with pytest.raises(stages.StageError, match=r"names no commit \(7 to 40 hex digits; "
                                                r"`old=<commit> new=<commit>` for both\)"):
        _chat(ws, it["item_id"], choice="supplied", value=value)
    assert cr._tree(ws) == before
    assert inbox.status(ws, it) == "open"


def test_both_sides_missing_need_old_and_new_named(ws):
    cr._vllm_days(ws)                      # no clone: both sides missing
    it = _ask(ws)
    with pytest.raises(stages.StageError, match="names no commit"):
        _chat(ws, it["item_id"], choice="supplied", value="a" * 12)
    # named for both, the commits are used (the clone is still missing: asked again)
    res = _chat(ws, it["item_id"], choice="supplied",
                value=f"old={'a' * 12} new={'b' * 12}")
    assert res["result"].startswith(f"used new {'b' * 12}, old {'a' * 12}")
    m = cr._material(ws)
    assert m["old"]["commit"] == "a" * 12 and m["new"]["commit"] == "b" * 12
    assert m["status"] == "missing"        # no clone to read them in
    assert inbox.status(ws, it) == "handled"


def test_fetched_in_chat_counts_only_once_the_commit_is_there(ws, tmp_path):
    c = cr.make_repo(tmp_path / "vllm-clone")
    cr._repos(ws, tmp_path / "vllm-clone")
    cr._vllm_days(ws, old_tag="v1.0.0", new_tag="v2.0.0")
    it = _ask(ws)
    with pytest.raises(stages.StageError, match="not acted on, the item still waits"):
        _chat(ws, it["item_id"], choice="fetched")
    assert inbox.status(ws, it) == "open"
    assert not _events(ws, "inbox-answered")
    cr._g(tmp_path / "vllm-clone", "tag", "v2.0.0", c["new"])     # the owner fetched it
    res = _chat(ws, it["item_id"], choice="fetched")
    assert res["result"] == "looked again: found; the review is ready"
    assert inbox.status(ws, it) == "handled"
    assert cr._material(ws)["status"] == "ready"


def test_an_answer_file_to_the_question_is_acted_on_by_inbox_apply(ws, tmp_path):
    c = cr.make_repo(tmp_path / "vllm-clone")
    cr._repos(ws, tmp_path / "vllm-clone")
    cr._vllm_days(ws, old_tag="v0.9.0", new_tag="v1.1.0")
    it = _ask(ws)
    cr._answer(ws, it["item_id"], f"choice: supplied\nwho: the owner\nvalue: {c['old'][:10]}\n")
    res = apply_mod.apply(ws, tools=object(), appr=object(), environ={}, out=lambda s: None)
    assert res["left"] == [] and len(res["done"]) == 1
    assert inbox.status(ws, it) == "handled"
    m = cr._material(ws)
    assert m["status"] == "ready" and f"inbox answer {it['item_id']}" in m["old"]["source"]
    [ev] = _events(ws, "fact-supplied")
    assert (ev["source"], ev["who"]) == ("inbox", "the owner")


def _show(ws, iid, capsys) -> dict:
    capsys.readouterr()
    assert cli_main(["inbox", "show", iid, "--workspace", str(ws), "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_answerable_here_matches_what_answer_accepts_for_both_kinds(ws, tmp_path, capsys):
    c = cr.make_repo(tmp_path / "vllm-clone")
    cr._repos(ws, tmp_path / "vllm-clone")
    cr._vllm_days(ws, old_tag="v0.9.0", new_tag="v1.1.0")
    ask = _ask(ws)
    # the question: shown answerable, and answered (the review is then ready)
    assert _show(ws, ask["item_id"], capsys)["answerable_here"] is True
    [view] = [v for v in data.inbox_view(ws) if v["item_id"] == ask["item_id"]]
    assert view["answerable"] is True
    _chat(ws, ask["item_id"], choice="supplied", value=c["old"])
    assert cr._material(ws)["status"] == "ready"
    # the review draft: shown answerable, and answered with noted
    d = cr._folder(ws)
    (d / codereview.REVIEW).write_text("Nothing found.\n")
    draft = codereview.post_review(ws, d.name, by="test agent", at=cr.AT)
    did = draft["item_id"]
    assert _show(ws, did, capsys)["answerable_here"] is True
    [view] = [v for v in data.inbox_view(ws) if v["item_id"] == did]
    assert view["answerable"] is True and view["wants_value"] is False
    res = _chat(ws, did, choice="noted")
    assert res["result"].startswith("noted on")
    [ev] = _events(ws, "code-review-answered")
    assert ev["detail"]["choice"] == "noted" and ev["source"] == "chat"


def test_a_noted_answer_to_a_draft_puts_a_note_on_each_open_finding_it_names(ws, tmp_path):
    cr.make_repo(tmp_path / "vllm-clone")
    cr._repos(ws, tmp_path / "vllm-clone")
    cr._vllm_days(ws)
    cr._prepare(ws, pool="pine")
    d = cr._folder(ws)
    (d / codereview.REVIEW).write_text("## pine-decode-open\n\nWorsens the queue.\n")
    draft = codereview.post_review(ws, d.name, by="test agent", at=cr.AT)
    res = _chat(ws, draft["item_id"], choice="noted", note="read it")
    assert res["result"] == "noted on 1 finding in progress: pine-decode-open"
    from ascender.cases import store
    evs = store.LocalWorkQueue(ws).events("pine-decode-open")
    [note] = [e for e in evs if e["kind"] == "note"]
    assert note["detail"]["review"] == d.name and note["detail"]["note"] == "read it"
    assert inbox.status(ws, {"item_id": draft["item_id"]}) == "handled"
