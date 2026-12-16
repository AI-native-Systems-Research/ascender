"""The refusals, the "left as it is" answers and the plain recorded choices
of ascender.cases.change_answers, run in-process with the work behind each
answer replaced by a small fake.

tests/test_change_answers.py runs the main path of each kind end to end.
These check what `act` returns or refuses when that work says no, or when
there is nothing to do, since `inbox apply` and the case page show these
words to the owner."""
from __future__ import annotations

import json

import pytest

import phase3_fakes as fk
from ascender import cluster_change, ledger, standing_rule, unattended
from ascender.cases import change_answers as ca, edit, merge_offers, store
from ascender.changes import metrics, rollout
from ascender.rules import adopt, baselines_update, early_refit

DAY = "2026-11-11"
WHO = "Avery"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return fk.write_workspace(tmp_path / "ws")


ALONE = {unattended.ENV: "1"}


def _item(kind, choices, *, pool="pine", case_id=None, refs=None, iid="it-1"):
    return {"item_id": iid, "kind": kind, "choices": list(choices), "pool_id": pool,
            "cluster_id": "test", "day": DAY, "case_id": case_id, "refs": refs or []}


def _act(ws, item, environ=None, **ans):
    return ca.act(ws, item, dict({"who": WHO}, **ans), environ=environ or {})


def _answered(ws):
    return [e["detail"] for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == "change-answered"]


def _changes(ws, **doc):
    p = ws / "changes" / f"{DAY}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc))


# --------------------------------------------------------------------------- #
# act: what it refuses before any kind runs
# --------------------------------------------------------------------------- #


def test_act_refuses_an_item_that_is_not_a_change_item_and_records_nothing(ws):
    with pytest.raises(ca.AnswerError, match="not a change item: case-card"):
        _act(ws, _item("case-card", ["go"]), choice="go")
    assert _answered(ws) == []


def test_act_refuses_a_choice_the_item_does_not_offer(ws):
    with pytest.raises(ca.AnswerError, match=r"choice 'merge' is not one of \['wait'\]"):
        _act(ws, _item("epp-rollout", ["wait"]), choice=" merge ")
    assert _answered(ws) == []


def test_every_answer_is_recorded_with_its_choice_note_and_result(ws):
    out = _act(ws, _item("epp-rollout", ["say"]), choice="say", note="the old one", value="x")
    assert out == "recorded: the old one"
    [rec] = _answered(ws)
    assert rec == {"item_id": "it-1", "kind": "epp-rollout", "choice": "say",
                   "note": "the old one", "value": "x", "result": out}


# --------------------------------------------------------------------------- #
# epp-rollout and traffic-stop
# --------------------------------------------------------------------------- #


def test_confirm_epp_with_no_changes_file_asks_for_the_epp_in_value(ws):
    with pytest.raises(ca.AnswerError, match=f"changes/{DAY}.json does not list it"):
        _act(ws, _item("epp-rollout", ["confirm-epp"]), choice="confirm-epp")


def test_confirm_epp_with_the_item_missing_from_the_changes_file_asks_too(ws):
    _changes(ws, inbox=[{"item_id": "other", "key": ["epp", "pine-epp-v9"]}])
    with pytest.raises(ca.AnswerError, match="the item's EPP is not known"):
        _act(ws, _item("epp-rollout", ["confirm-epp"]), choice="confirm-epp")


def test_confirm_epp_refused_by_rollout_says_why(ws, monkeypatch):
    def refuse(*a, **k):
        raise rollout.RolloutError("pine-epp-v9 is not a router of pool pine")
    monkeypatch.setattr(rollout, "confirm_epp", refuse)
    with pytest.raises(ca.AnswerError, match="^pine-epp-v9 is not a router of pool pine$"):
        _act(ws, _item("epp-rollout", ["confirm-epp"]), choice="confirm-epp",
             value="pine-epp-v9")
    assert _answered(ws) == []


def test_confirm_epp_says_when_cluster_yaml_already_said_so(ws, monkeypatch):
    monkeypatch.setattr(rollout, "confirm_epp",
                        lambda *a, **k: {"changed": False, "marked_mixed": False})
    out = _act(ws, _item("epp-rollout", ["confirm-epp"]), choice="confirm-epp",
               value="pine-epp-v9")
    assert out == (f"confirmed pine-epp-v9 as pool pine's active EPP since {DAY} "
                   "(cluster.yaml already said so)")


def _no_change(*a, **k):
    raise cluster_change.ClusterChangeError("no change: it already says so")


def _broken(*a, **k):
    raise cluster_change.ClusterChangeError("pool pine has no router oak-epp-v2")


def test_active_active_already_so_is_left_as_it_is(ws, monkeypatch):
    monkeypatch.setattr(cluster_change, "ops_active_active", _no_change)
    out = _act(ws, _item("epp-rollout", ["active-active"]), choice="active-active",
               value="pine-epp-v1 + pine-epp-v9")
    assert out == ("pool pine is already active-active with pine-epp-v1 + pine-epp-v9; "
                   "left as it is")


def test_active_active_that_cannot_be_made_is_refused(ws, monkeypatch):
    monkeypatch.setattr(cluster_change, "ops_active_active", _broken)
    with pytest.raises(ca.AnswerError, match="active-active: the cluster.yaml edit could not "
                                             "be made: pool pine has no router oak-epp-v2"):
        _act(ws, _item("epp-rollout", ["active-active"]), choice="active-active",
             value="oak-epp-v2")
    assert _answered(ws) == []


def test_traffic_stop_wait_and_say_are_recorded(ws):
    item = _item("traffic-stop", ["wait", "say"])
    assert _act(ws, item, choice="wait").startswith("recorded: the router checks stay off")
    assert _act(ws, item, choice="say", note="it moved") == "recorded: it moved"


def test_traffic_stop_confirm_needs_the_router(ws):
    item = _item("traffic-stop", ["confirm-epp"])
    with pytest.raises(ca.AnswerError, match="name the router"):
        _act(ws, item, choice="confirm-epp", note="two words")


def test_traffic_stop_confirm_for_a_pool_not_in_cluster_yaml_is_refused(ws):
    item = _item("traffic-stop", ["confirm-epp"], pool="birch")
    with pytest.raises(ca.AnswerError, match="pool 'birch' is not in cluster.yaml"):
        _act(ws, item, choice="confirm-epp", value="birch-epp-v1")


def test_traffic_stop_takes_a_one_word_note_as_the_router(ws, monkeypatch):
    seen = {}

    def confirm(ws_, **k):
        seen.update(k)
        return {"changed": True, "marked_mixed": True}
    monkeypatch.setattr(rollout, "confirm_epp", confirm)
    out = _act(ws, _item("traffic-stop", ["confirm-epp"]), choice="confirm-epp",
               note="pine-epp-v9")
    assert seen["epp"] == "pine-epp-v9" and seen["pool_id"] == "pine" and seen["since"] == DAY
    assert out == (f"confirmed pine-epp-v9 as pool pine's active EPP since {DAY}; "
                   f"{DAY} marked mixed")


# --------------------------------------------------------------------------- #
# merge-offer
# --------------------------------------------------------------------------- #


class _Queue:
    """store.LocalWorkQueue with made-up cases and no files."""
    cases: dict = {}
    notes: list = []

    def __init__(self, ws):
        pass

    def get(self, cid):
        return self.cases[cid]

    def events(self, cid):
        return self.cases[cid].get("events", [])

    def add_events(self, cid, events):
        self.notes.extend((cid, e["detail"]["text"]) for e in events)


def _case(cid, status="open", **more):
    return dict({"case_id": cid, "status": status, "links": {}, "cluster_id": "test",
                 "pool_id": "pine"}, **more)


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setattr(store, "LocalWorkQueue", _Queue)
    monkeypatch.setattr(_Queue, "cases", {})
    monkeypatch.setattr(_Queue, "notes", [])
    return _Queue


def _offer():
    return _item("merge-offer", ["merge", "keep-apart"], case_id="c-a",
                 refs=["cases/c-b/case.json"])


def test_a_merge_card_that_names_no_pair_is_refused(ws):
    with pytest.raises(ca.AnswerError, match="the card does not name its two findings"):
        _act(ws, _item("merge-offer", ["merge"], case_id="c-a"), choice="merge")


def test_merge_with_a_finding_already_done_merges_nothing(ws, queue):
    queue.cases.update({"c-a": _case("c-a"),
                        "c-b": _case("c-b", "done", closed={"as": "nothing-to-do"})})
    out = _act(ws, _offer(), choice="merge", note="same pods")
    assert out == "nothing merged: " + merge_offers.done_words(queue.cases["c-b"])


def test_merge_refused_by_edit_says_why(ws, queue, monkeypatch):
    queue.cases.update({"c-a": _case("c-a"), "c-b": _case("c-b")})

    def refuse(*a, **k):
        raise edit.EditError("c-b is locked")
    monkeypatch.setattr(edit, "merge", refuse)
    with pytest.raises(ca.AnswerError, match="^c-b is locked$"):
        _act(ws, _offer(), choice="merge", note="same pods")


# --------------------------------------------------------------------------- #
# change-recheck
# --------------------------------------------------------------------------- #


def _recheck(case_id="c-a"):
    return _item("change-recheck", ["keep-open", "close-again", "say"], case_id=case_id)


def test_a_recheck_that_names_no_finding_is_refused(ws):
    with pytest.raises(ca.AnswerError, match="the item names no finding"):
        _act(ws, _recheck(case_id=None), choice="keep-open")


def test_close_again_on_a_finding_already_done_is_left_as_it_is(ws, queue):
    queue.cases["c-a"] = _case("c-a", "done")
    assert _act(ws, _recheck(), choice="close-again", note="x") == \
        "c-a is already done; left as it is"


def test_close_again_closes_as_it_was_closed_before_and_says_an_edit_refusal(
        ws, queue, monkeypatch):
    queue.cases["c-a"] = _case("c-a", events=[
        {"kind": "reopened", "detail": {"was_closed": {"as": "cant-tell"}}}])
    seen = {}

    def close(ws_, cid, **k):
        seen.update(k, cid=cid)
        raise edit.EditError("c-a has an open approval")
    monkeypatch.setattr(edit, "close", close)
    with pytest.raises(ca.AnswerError, match="^c-a has an open approval$"):
        _act(ws, _recheck(), choice="close-again", note="the change missed it")
    assert seen["as_"] == "cant-tell" and seen["reason"] == "the change missed it"


def test_a_recheck_answer_on_a_finding_already_done_is_a_note(ws, queue):
    queue.cases["c-a"] = _case("c-a", "done")
    assert _act(ws, _recheck(), choice="keep-open") == "recorded; c-a is done, left as it is"
    assert queue.notes == [("c-a", "change re-check it-1: keep-open (the finding was "
                                   "already done)")]


def test_a_recheck_say_is_a_note_on_the_open_finding(ws, queue):
    queue.cases["c-a"] = _case("c-a")
    assert _act(ws, _recheck(), choice="say", note="watch it") == "recorded on c-a: watch it"
    assert queue.notes == [("c-a", "change re-check it-1: watch it")]


# --------------------------------------------------------------------------- #
# metric-change, objective-change, early-refit: the refit answers
# --------------------------------------------------------------------------- #


METRIC = ["approve", "ignore", "say", "later"]


def test_metric_change_say_ignore_and_other_choices_are_recorded(ws):
    item = _item("metric-change", METRIC, pool="_cluster")
    assert _act(ws, item, choice="say", note="fine") == "recorded: fine"
    assert _act(ws, item, choice="ignore") == "recorded: the current fit is kept"
    assert _act(ws, item, choice="later") == "recorded (later)"


def test_metric_change_approve_with_no_changes_file_has_no_draft(ws):
    with pytest.raises(ca.AnswerError, match="^no pool of this item has a draft fit"):
        _act(ws, _item("metric-change", METRIC), choice="approve")


def _drafts(ws):
    _changes(ws, refit={"pools": {
        "pine": {"ran": True, "folder": "rules/drafts/pine"},
        "oak": {"ran": False, "why": "too few days"},
        "elm": "not a draft"}})


def test_metric_change_approve_value_must_name_a_pool_of_the_item(ws):
    _drafts(ws)
    with pytest.raises(ca.AnswerError, match=r"value 'birch': the item's pools are "
                                             r"\['oak', 'pine'\]"):
        _act(ws, _item("metric-change", METRIC), choice="approve", value="birch")


def test_metric_change_approve_value_naming_a_pool_with_no_draft_is_refused(ws):
    _drafts(ws)
    with pytest.raises(ca.AnswerError, match=r"has a draft fit .*: pool oak: no draft "
                                             r"\(too few days\)"):
        _act(ws, _item("metric-change", METRIC), choice="approve", value="oak")


def test_metric_change_approve_adopts_the_drafts_and_names_the_skipped(ws, monkeypatch):
    _drafts(ws)
    monkeypatch.setattr(adopt, "adopt", lambda *a, **k: {
        "changed": True, "lines": ["kv_pressure 0.8 -> 0.9"], "backup": "rules/fitted.yaml.bak"})
    assert _act(ws, _item("metric-change", METRIC), choice="approve") == (
        "pool pine: rules/fitted.yaml written from rules/drafts/pine: kv_pressure 0.8 -> 0.9; "
        "the old file is kept as rules/fitted.yaml.bak; "
        "pool oak: no draft (too few days)")


@pytest.mark.parametrize("lines,said", [
    ([], "(the draft fits the same)"), (["kept 2 owner rules"], "(kept 2 owner rules)")])
def test_adopting_a_draft_that_changes_nothing_says_so(ws, monkeypatch, lines, said):
    _drafts(ws)
    monkeypatch.setattr(adopt, "adopt", lambda *a, **k: {"changed": False, "lines": lines})
    assert _act(ws, _item("metric-change", METRIC), choice="approve", value="pine") == \
        f"pool pine: nothing to change in rules/fitted.yaml {said}"


def test_an_adopt_refusal_names_the_pool(ws, monkeypatch):
    _drafts(ws)

    def refuse(*a, **k):
        raise adopt.AdoptError("the draft folder is gone")
    monkeypatch.setattr(adopt, "adopt", refuse)
    with pytest.raises(ca.AnswerError, match="^pool pine: the draft folder is gone$"):
        _act(ws, _item("metric-change", METRIC), choice="approve")


OBJECTIVE = ["refit", "keep", "say"]


def test_objective_change_say_is_recorded(ws):
    assert _act(ws, _item("objective-change", OBJECTIVE), choice="say", note="later") == \
        "recorded: later"


def test_objective_change_refit_is_refused_unattended(ws):
    with pytest.raises(unattended.Refused):
        _act(ws, _item("objective-change", OBJECTIVE), environ=ALONE, choice="refit")
    assert _answered(ws) == []


def test_objective_change_refit_for_a_pool_not_in_cluster_yaml_is_refused(ws):
    with pytest.raises(ca.AnswerError, match="^pool birch is not in cluster.yaml$"):
        _act(ws, _item("objective-change", OBJECTIVE), choice="refit", value="birch")


def test_objective_change_refit_on_the_cluster_drafts_every_pool(ws, monkeypatch):
    asked = []

    def one(self, ws_, pid, day, cluster):
        asked.append((pid, day))
        if pid == "oak":
            return {"ran": False, "why": "no stored days"}
        return {"ran": True, "folder": f"rules/drafts/{pid}"}
    monkeypatch.setattr(metrics.OnboardRefit, "_one", one)
    monkeypatch.setattr(adopt, "adopt", lambda ws_, pool, **k: {
        "changed": False, "lines": []})
    out = _act(ws, _item("objective-change", OBJECTIVE, pool="_cluster"), choice="refit")
    assert asked == [(p, DAY) for p in fk.POOLS]
    assert out == ("pool oak: onboarding could not draft it (no stored days); "
                   "pool elm: nothing to change in rules/fitted.yaml (the draft fits the same); "
                   "pool pine: nothing to change in rules/fitted.yaml (the draft fits the same)")


def test_early_refit_with_no_draft_is_refused(ws, monkeypatch):
    monkeypatch.setattr(early_refit, "draft_of", lambda ws_, item: None)
    with pytest.raises(ca.AnswerError, match=r"item it-1 names no draft \(rules/drafts/"
                                             r"early-refit-pine.json\)"):
        _act(ws, _item("early-refit", ["refit", "keep"]), choice="refit")


def test_a_baselines_update_refusal_is_an_answer_error(ws, monkeypatch):
    def refuse(*a, **k):
        raise ValueError("no stored days for pool pine")
    monkeypatch.setattr(baselines_update, "answer", refuse)
    with pytest.raises(ca.AnswerError, match="^no stored days for pool pine$"):
        _act(ws, _item("baselines-update", ["approve", "skip"]), choice="approve")
    assert _answered(ws) == []


# --------------------------------------------------------------------------- #
# pool-change
# --------------------------------------------------------------------------- #


POOL = ["declare", "retire", "fix", "wait", "say"]


def test_pool_change_say_is_recorded(ws):
    assert _act(ws, _item("pool-change", POOL), choice="say", note="new team") == \
        "recorded: new team"


def test_pool_change_attended_makes_the_edit_at_once(ws, monkeypatch):
    seen = {}

    def apply(ws_, item, ans, **k):
        seen.update(k)
        return {"explain": {"lines": ["pool pine retired from " + DAY]},
                "backup": "cluster.yaml.2026-11-11"}
    monkeypatch.setattr(cluster_change, "apply_pool_change", apply)
    assert _act(ws, _item("pool-change", POOL), choice="retire") == (
        f"recorded (retire); cluster.yaml changed (pool pine retired from {DAY}); "
        "the old file is kept as cluster.yaml.2026-11-11")
    assert seen["grant"] is None


def test_pool_change_already_so_changes_nothing(ws, monkeypatch):
    monkeypatch.setattr(cluster_change, "apply_pool_change", _no_change)
    assert _act(ws, _item("pool-change", POOL), choice="declare") == \
        "recorded (declare); nothing to change: cluster.yaml already says so"


def test_pool_change_edit_that_cannot_be_made_is_refused(ws, monkeypatch):
    monkeypatch.setattr(cluster_change, "apply_pool_change", _broken)
    with pytest.raises(ca.AnswerError, match="^fix: the cluster.yaml edit could not be made: "):
        _act(ws, _item("pool-change", POOL), choice="fix")
    assert _answered(ws) == []


def test_pool_change_unattended_without_the_rule_is_drafted_and_says_why(ws, monkeypatch):
    monkeypatch.setattr(standing_rule, "covers", lambda ws_, step: standing_rule.Grant(
        ok=False, step=step, why="the standing rule is off"))
    monkeypatch.setattr(cluster_change, "draft_for_pool_change", lambda ws_, item, ans: {
        "name": "pine-retire", "explain": {"lines": ["retire pine"]}, "item": "go-1",
        "code": "AB12"})
    out = _act(ws, _item("pool-change", POOL), environ=ALONE, choice="retire")
    assert out == ("recorded (retire); drafted cluster change pine-retire (retire pine). "
                   "Its go card is go-1 (short code AB12); cluster.yaml is not changed until "
                   "you give your go there (the standing rule does not cover it: "
                   "the standing rule is off)")
