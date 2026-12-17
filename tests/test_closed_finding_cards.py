"""Issue #37: closing a finding closes its open inbox cards.

A done finding's cards that ask about one of its steps can never work any
more. Each close marks them handled with words that say how the finding
ended and where to go next; an answer that comes in anyway is not refused,
it closes the card with the same words. Made-up findings and cards in a
scratch folder only.
"""
from __future__ import annotations

import json

import pytest

import phase5_fakes as f5
from ascender import inbox, study_tools, unattended
from ascender.cases import (action, apply as apply_mod, edit, ended_cards, followup, stages,
                            staleness, store, versions)
from ascender.ui import actions, api, data, links
from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase5_stale import D2, FakeGw, _answer, _at_verdict, _case, _events

WHO = "Avery"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    import phase3_fakes as fk
    return fk.write_workspace(tmp_path / "ws")


def _try_again(ws, cid, key="the-cause"):
    """The issue's card: at a can't-tell verdict, "try again?"."""
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    path, _ = stages.ask_try_again(ws, c, key=key, question="What is missing?",
                                   why="the answer can't tell", by="test")
    q.save(c)
    return path.stem


def _card(ws, cid, kind, key="k"):
    """A plain card of `kind` about finding `cid`."""
    c = _case(ws, cid)
    path, _ = inbox.write_item(ws, day=D2, kind=kind, key=[cid, key], title=f"a {kind}",
                               body="Made up.", choices=[{"choice": "ok", "means": "ok"}],
                               cluster_id=c["cluster_id"], pool_id=c["pool_id"], case_id=cid)
    return path.stem


def _open(ws, cid, pool="pine"):
    return f5.closed_case(ws, cid, pool=pool, signals=[{"source": "rule_pack", "rule": cid}],
                          last_seen=D2, status="open")


def _state(ws, iid):
    return inbox.status(ws, {"item_id": iid})


def _result(ws, iid):
    return inbox.handled(ws)[iid]["result"]


# --------------------------------------------------------------------------- #
# The issue's steps: try-again card, stale pause, new-finding
# --------------------------------------------------------------------------- #


def test_new_finding_in_chat_closes_the_old_try_again_card_naming_the_new_one(ws):
    cid = _at_verdict(ws)
    ta = _try_again(ws, cid)
    stale_iid = _case(ws, cid)["stale"]["item_id"]
    res = staleness.choose(ws, cid, "new-finding", who=WHO, source="chat", environ={},
                           tools=FakeGw())
    nid = res["new_case"]
    # the try-again card is closed, naming the new finding
    assert _state(ws, ta) == "handled"
    assert _result(ws, ta) == (f"not needed: finding {cid} is done (replaced by {nid}); "
                               f"work on {nid} instead")
    # the pause's own card keeps the owner's choice as its result
    assert _result(ws, stale_iid) == "chosen in chat: new-finding"
    # `into` is in the closed record before the cards are closed; the event lists them
    assert _case(ws, cid)["closed"]["into"] == nid
    [closed] = [e for e in _events(ws, cid) if e["kind"] == "closed"]
    assert closed["detail"]["ended_items"] == [ta]
    # nothing of the finding waits on the owner any more
    assert [i["item_id"] for i in inbox.walk(ws)
            if i.get("case_id") == cid and i["state"] != "handled"] == []


def test_new_finding_from_the_inbox_closes_the_old_try_again_card_too(ws):
    cid = _at_verdict(ws)
    ta = _try_again(ws, cid)
    stale_iid = _case(ws, cid)["stale"]["item_id"]
    _answer(ws, stale_iid, choice="new-finding", who=WHO)
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    nid = _case(ws, cid)["closed"]["into"]
    assert out["left"] == [] and out["done"] == [f"{stale_iid}: new-finding (new finding {nid})"]
    assert f"replaced by {nid}" in _result(ws, ta)


def test_answering_the_old_card_after_the_close_closes_it_and_names_the_new_finding(ws):
    """A card left open before the fix: answering it is not refused."""
    cid = _at_verdict(ws)
    ta = _try_again(ws, cid)
    nid = staleness.choose(ws, cid, "new-finding", who=WHO, source="chat", environ={},
                           tools=FakeGw())["new_case"]
    rows = inbox.handled(ws)
    del rows[ta]                                    # as if left open before the fix
    (inbox.inbox_dir(ws) / inbox.HANDLED).write_text(json.dumps(rows))
    assert _state(ws, ta) == "open"
    res = apply_mod.answer(ws, ta, choice="try-again", who=WHO, source="chat", environ={},
                           tools=FakeGw(), appr=object())
    want = f"not acted on: finding {cid} is done (replaced by {nid}); work on {nid} instead"
    assert res["result"] == want and _result(ws, ta) == want
    assert _case(ws, nid)["status"] == "open"       # nothing was acted on


# --------------------------------------------------------------------------- #
# Which cards close, and which stay
# --------------------------------------------------------------------------- #


def test_the_owners_close_closes_each_kind_of_dead_card_and_keeps_the_rest(ws):
    cid, other = "pine-a", "pine-b"
    _open(ws, cid)
    _open(ws, other)
    dead = {k: _card(ws, cid, k) for k in ("blind-spot", "try-again", "staleness", "handoff",
                                           "follow-up", "rung3-results")}
    kept = {"hand-score": _card(ws, cid, "hand-score"),
            "fact-approval": _card(ws, cid, "fact-approval"),
            "another finding's": _card(ws, other, "try-again")}
    answered = _card(ws, cid, "try-again", key="answered")
    _answer(ws, answered, choice="ok", who=WHO)     # the owner's answer file: left for apply
    edit.close(ws, cid, as_="nothing-to-do", reason="made up", who=WHO, source="chat",
               environ={})
    for kind, iid in dead.items():
        assert _state(ws, iid) == "handled", kind
        assert _result(ws, iid) == f"not needed: finding {cid} is done (nothing to do)"
    for what, iid in kept.items():
        assert _state(ws, iid) == "open", what
    assert _state(ws, answered) == "answered"
    [closed] = [e for e in _events(ws, cid) if e["kind"] == "closed"]
    assert sorted(closed["detail"]["ended_items"]) == sorted(dead.values())


def test_a_card_another_open_finding_still_waits_on_stays_open(ws):
    """One commit question per pool and baseline day is shared."""
    _open(ws, "pine-a")
    _open(ws, "pine-b")
    iid = _card(ws, "pine-a", "blind-spot")
    q = store.LocalWorkQueue(ws)
    b = q.get("pine-b")
    b["blind_spots"] = [{"key": "commit:vllm", "item_id": iid, "answered": None,
                         "shared_with": "pine-a"}]
    q.save(b)
    edit.close(ws, "pine-a", as_="nothing-to-do", reason="made up", who=WHO, source="chat",
               environ={})
    assert _state(ws, iid) == "open"
    assert ended_cards.dead_card_words(ws, inbox.find_item(ws, iid)) is None


def test_a_merge_closes_the_merged_findings_cards_and_points_at_the_kept_one(ws):
    _open(ws, "pine-keep")
    _open(ws, "pine-gone")
    iid = _card(ws, "pine-gone", "try-again")
    edit.merge(ws, "pine-keep", "pine-gone", reason="same cause", who=WHO, source="chat",
               environ={})
    assert _result(ws, iid) == ("not needed: finding pine-gone is done (merged into "
                                "pine-keep); work on pine-keep instead")


def test_shipped_closes_the_cards_too(ws):
    _open(ws, "pine-a")
    iid = _card(ws, "pine-a", "follow-up")
    followup.close_shipped(ws, _case(ws, "pine-a"), reason="held", who=WHO, source="chat",
                           at="2026-11-23T10:00:00Z")
    assert _result(ws, iid) == "not needed: finding pine-a is done (shipped)"


def test_the_words_follow_a_chain_to_the_finding_still_open(ws):
    for cid in ("pine-a", "pine-b", "pine-c"):
        _open(ws, cid)
    q = store.LocalWorkQueue(ws)
    for cid, into in (("pine-a", "pine-b"), ("pine-b", "pine-c")):
        c = q.get(cid)
        store.mark_closed(c, {"as": "replaced", "reason": "r", "who": WHO, "source": "chat",
                              "at": "2026-11-23T10:00:00Z", "into": into})
        q.save(c)
    assert ended_cards.done_words(ws, q.get("pine-a")) == \
        "finding pine-a is done (replaced by pine-b); work on pine-c instead"
    c = q.get("pine-c")
    store.mark_closed(c, {"as": "nothing-to-do", "reason": "r", "who": WHO, "source": "chat",
                          "at": "2026-11-23T10:00:00Z"})
    q.save(c)
    assert ended_cards.done_words(ws, q.get("pine-b")) == \
        "finding pine-b is done (replaced by pine-c); pine-c is done too (nothing to do)"


# --------------------------------------------------------------------------- #
# Cards left open before the fix
# --------------------------------------------------------------------------- #


def _left_open(ws, cid="pine-a", into="pine-b"):
    """A done finding whose card was left open (closed before the fix)."""
    _open(ws, cid)
    _open(ws, into)
    iid = _card(ws, cid, "try-again")
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    store.mark_closed(c, {"as": "replaced", "reason": "r", "who": WHO, "source": "chat",
                          "at": "2026-11-23T10:00:00Z", "into": into})
    q.save(c)
    return iid


def test_an_answer_file_to_a_dead_card_is_closed_not_left(ws):
    iid = _left_open(ws)
    _answer(ws, iid, choice="ok", who=WHO)
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    want = "not acted on: finding pine-a is done (replaced by pine-b); work on pine-b instead"
    assert out["left"] == [] and out["done"] == [f"{iid}: {want}"]
    assert _result(ws, iid) == want


def test_inbox_apply_sweeps_dead_cards_left_open(ws):
    iid = _left_open(ws)
    other = _card(ws, "pine-b", "try-again")
    lines = []
    apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lines.append)
    assert _state(ws, iid) == "handled" and _state(ws, other) == "open"
    assert f"closed: {iid}: not needed: finding pine-a is done (replaced by pine-b); " \
           "work on pine-b instead" in lines


# --------------------------------------------------------------------------- #
# A commit given on a done finding's card is still kept for the pool
# --------------------------------------------------------------------------- #

COMMIT = "abc1234"


def _commit_question(ws, cid="pine-a", other="pine-b"):
    """Two findings of one pool and baseline day; `cid` asks which vLLM
    commit the pool ran. `other` has not asked yet."""
    _open(ws, cid)
    _open(ws, other)
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    path, _ = stages.ask_value(ws, c, key="commit:vllm", question="Which commit?",
                               why="made up", by="test", environ={})
    q.save(c)
    return path.stem


def test_a_commit_answer_that_comes_after_the_close_is_kept_for_the_pool(ws):
    iid = _commit_question(ws)
    _answer(ws, iid, choice="supply", value=COMMIT, who=WHO)
    edit.close(ws, "pine-a", as_="nothing-to-do", reason="made up", who=WHO, source="chat",
               environ={})
    assert _state(ws, iid) == "answered"           # left for `inbox apply` to record
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    assert out["left"] == []
    res = _result(ws, iid)
    assert res.startswith("not acted on: finding pine-a is done")
    assert res.endswith(f"the commit you gave is kept for the pool (commit:vllm {COMMIT})")
    q = store.LocalWorkQueue(ws)
    found = versions.supplied_for_pool(ws, q.get("pine-b"), "vllm")
    assert found and found[0]["value"] == COMMIT and found[1] == "pine-a"
    assert q.get("pine-a")["status"] == "closed"     # the done finding stays done


def test_a_late_answer_that_is_not_a_commit_still_closes_the_card(ws):
    iid = _commit_question(ws)
    _answer(ws, iid, choice="supply", value="not-a-commit", who=WHO)
    edit.close(ws, "pine-a", as_="nothing-to-do", reason="made up", who=WHO, source="chat",
               environ={})
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    assert out["left"] == [] and _state(ws, iid) == "handled"
    assert "the commit was not kept: 'not-a-commit' is not a commit" in _result(ws, iid)
    assert versions.supplied_for_pool(ws, store.LocalWorkQueue(ws).get("pine-b"),
                                      "vllm") is None


def test_unknown_on_a_dead_commit_card_keeps_nothing(ws):
    iid = _commit_question(ws)
    _answer(ws, iid, choice="unknown", who=WHO)
    edit.close(ws, "pine-a", as_="nothing-to-do", reason="made up", who=WHO, source="chat",
               environ={})
    apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    assert _state(ws, iid) == "handled"
    assert _result(ws, iid).startswith("not acted on: finding pine-a is done")
    assert "commit" not in _result(ws, iid)
    assert not store.LocalWorkQueue(ws).get("pine-a").get("supplied_facts")


def test_the_page_says_a_late_commit_is_still_kept(ws):
    iid = _commit_question(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get("pine-a")
    store.mark_closed(c, {"as": "nothing-to-do", "reason": "r", "who": WHO, "source": "chat",
                          "at": "2026-11-23T10:00:00Z"})
    q.save(c)                                     # closed before the fix: card left open
    form = {"digest": [data.item_digest(ws, iid)], "choice": ["supply"], "value": [COMMIT],
            "who": [WHO]}
    confirm = actions.run(ws, "answer", iid, dict(form, step=["preview"]), {})
    assert "The commit you give is still kept for the pool" in confirm.summary
    assert "acts on nothing" not in confirm.summary
    done = actions.run(ws, "answer", iid, dict(form, step=["do"]), {}, tools=FakeGw())
    assert isinstance(done, actions.Done) and _state(ws, iid) == "handled"
    found = versions.supplied_for_pool(ws, store.LocalWorkQueue(ws).get("pine-b"), "vllm")
    assert found and found[0]["value"] == COMMIT


def test_the_page_closes_a_dead_card_and_sends_the_owner_to_the_new_finding(ws):
    iid = _left_open(ws)
    form = {"digest": [data.item_digest(ws, iid)], "choice": ["ok"], "who": [WHO]}
    confirm = actions.run(ws, "answer", iid, dict(form, step=["preview"]), {})
    assert confirm.summary.startswith("This card can no longer work: finding pine-a is done "
                                      "(replaced by pine-b); work on pine-b instead.")
    done = actions.run(ws, "answer", iid, dict(form, step=["do"]), {}, tools=FakeGw())
    assert isinstance(done, actions.Done)
    assert (done.redirect, done.msg) == (links.case_link("pine-b"), "finding-done")
    assert api.where(done.redirect) == {"type": "finding", "id": "pine-b"}
    assert done.msg in actions.DONE
    assert _state(ws, iid) == "handled"


# --------------------------------------------------------------------------- #
# The other close paths, and what goes wrong on the way
# --------------------------------------------------------------------------- #


class _ToolsThatFail(FakeGw):
    """Groundwork can't tell whether a checkout is safe to remove."""

    def safe_to_remove(self, path, studies):
        raise study_tools.ToolError("made-up failure")


def test_the_filing_close_still_closes_the_cards_when_groundwork_fails(ws):
    """action._close's fallback: the checkouts stay, the finding and its
    dead cards still close."""
    _open(ws, "pine-a")
    iid = _card(ws, "pine-a", "issue-approval")
    q = store.LocalWorkQueue(ws)
    c = q.get("pine-a")
    c["checkouts"] = [{"path": "checkouts/made-up", "clone": "clones/made-up", "repo": "r"}]
    q.save(c)
    notes = action._close(ws, q.get("pine-a"), as_="filed", reason="made up", who=WHO,
                          source="chat", tools=_ToolsThatFail())
    assert notes == ["checkouts kept: groundwork can't tell they are safe to remove "
                     "(made-up failure)"]
    assert _case(ws, "pine-a")["status"] == "closed"
    assert _result(ws, iid) == "not needed: finding pine-a is done (issue filed)"
    [closed] = [e for e in _events(ws, "pine-a") if e["kind"] == "closed"]
    assert closed["detail"]["ended_items"] == [iid]


def test_inbox_apply_goes_on_when_the_sweep_of_done_findings_fails(ws, monkeypatch):
    def fail(ws, *, by):
        raise OSError("made-up failure")

    monkeypatch.setattr(ended_cards, "end_all", fail)
    lines = []
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lines.append)
    assert out == {"done": [], "left": []}
    assert "left as it is: the cards of done findings: made-up failure" in lines


def test_a_finding_that_no_longer_loads_is_named_and_its_cards_are_left(ws):
    """A chain that points at a finding that is gone, and a card about a
    finding that is gone: the words stop at the name, and the card is left."""
    _open(ws, "pine-a")
    q = store.LocalWorkQueue(ws)
    c = q.get("pine-a")
    store.mark_closed(c, {"as": "replaced", "reason": "r", "who": WHO, "source": "chat",
                          "at": "2026-11-23T10:00:00Z", "into": "pine-gone"})
    q.save(c)
    assert ended_cards.next_finding(q, q.get("pine-a")) == "pine-gone"
    assert ended_cards.done_words(ws, q.get("pine-a")) == \
        "finding pine-a is done (replaced by pine-gone)"
    # a card about a finding that is gone
    path, _ = inbox.write_item(ws, day=D2, kind="try-again", key=["pine-gone", "k"],
                               title="a try-again", body="Made up.",
                               choices=[{"choice": "ok", "means": "ok"}],
                               cluster_id=c["cluster_id"], pool_id=c["pool_id"],
                               case_id="pine-gone")
    orphan = path.stem
    assert ended_cards.dead_card_words(ws, inbox.find_item(ws, orphan)) is None
    assert ended_cards.end_all(ws, by=WHO) == []
    assert _state(ws, orphan) == "open"
