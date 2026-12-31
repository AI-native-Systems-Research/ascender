"""Answers to a merge card (`merge-offer`) and a traffic stop
(`traffic-stop`) from chat, the page and answer files (owner, 2026-12-03),
and a merge card closing once either of its findings is done: merged
(into the other or a third finding) or closed (owner, 2026-12-03)."""
from __future__ import annotations

import pytest
import yaml

import phase3_fakes as fk
from ascender import inbox, ledger, tick, unattended
from ascender.cases import apply as apply_mod, edit, group, stages, store
from ascender.ui import actions, data

from test_change_answers import _flow_epps

AT = "2026-11-23T10:00:00Z"
DAY = "2026-11-14"
WHO = "Avery"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return fk.write_workspace(tmp_path / "ws", waste="on")


def _q(ws):
    return store.LocalWorkQueue(ws)


def _answer_file(ws, iid, **fields):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"        # the owner's file, scratch folder only
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))


def _apply(ws, environ=None):
    return apply_mod.apply(ws, tools=object(), appr=object(), environ=environ or {},
                           out=lambda s: None)


def _chat(ws, iid, **kw):
    return apply_mod.answer(ws, iid, who=WHO, source="chat", tools=object(), appr=object(),
                            environ={}, **kw)


def _page(ws, iid, **fields):
    form = {"step": ["do"], "digest": [data.item_digest(ws, iid)], "who": [WHO]}
    form.update({k: [v] for k, v in fields.items()})
    return actions.run(ws, "answer", iid, form, {})


def _state(ws, iid):
    return inbox.status(ws, inbox.find_item(ws, iid))


def _answered(ws, iid):
    return [e for e in ledger.read(ledger.workspace_events(ws))
            if e["kind"] == "change-answered" and e["detail"]["item_id"] == iid]


# --------------------------------------------------------------------------- #
# merge-offer
# --------------------------------------------------------------------------- #


def _merge_card(ws):
    """Two findings of two pools with one cause label, and the merge card
    the second one's grouping writes: (card ID, the finding it names, the
    other one)."""
    fk.write_day(ws, DAY, rules={"oak": [("kv-utilization-cv", "warn")],
                                 "pine": [("kv-utilization-cv", "warn")]})
    tick.run(ws, snapshots=[DAY], group_mode="agent", at=AT, out=lambda s: None)
    by_pool = {p["signal"]["pool_id"]: fp for fp, p in group.read_pending(ws).items()}
    g = dict(title="Load spread", cause_label="load-spread", goal=None, goal_why="x", no_goal="monitoring-gap",
             reason="spread")
    for pool in ("oak", "pine"):
        group.apply(ws, {"schema": "grouping/1", "grouped_by": "test agent",
                         "groups": [dict(g, pool=pool, signals=[by_pool[pool]])]}, at=AT)
    [card] = [i for i in inbox.items(ws) if i["kind"] == "merge-offer"]
    gone = card["case_id"]
    [keep] = [c["case_id"] for c in _q(ws).all() if c["case_id"] != gone]
    return card["item_id"], gone, keep


def _merged(ws, gone, keep):
    g = _q(ws).get(gone)
    return (g["status"], g["closed"]["as"], g["links"].get("merged_into")) == \
        ("closed", "merged", keep)


def test_merge_cards_and_traffic_stops_are_answerable_here(ws):
    assert "merge-offer" in apply_mod.ANSWERABLE and "traffic-stop" in apply_mod.ANSWERABLE


def test_merge_in_chat_merges_with_the_note_as_reason_and_closes_the_card(ws):
    iid, gone, keep = _merge_card(ws)
    res = _chat(ws, iid, choice="merge", note="one noisy node drives both")
    assert res["result"] == f"merged {gone} into {keep}"
    assert _merged(ws, gone, keep)
    assert _q(ws).get(gone)["closed"]["reason"] == "one noisy node drives both"
    assert _q(ws).get(gone)["closed"]["source"] == "chat"
    assert _state(ws, iid) == "handled"
    assert inbox.handled(ws)[iid]["result"] == f"merged {gone} into {keep}"
    [ev] = _answered(ws, iid)
    assert (ev["who"], ev["detail"]["choice"]) == (WHO, "merge")


def test_merge_needs_a_note_and_then_nothing_is_merged(ws):
    iid, gone, keep = _merge_card(ws)
    with pytest.raises(stages.StageError, match="note:"):
        _chat(ws, iid, choice="merge")
    assert _q(ws).get(gone)["status"] == "open" and _state(ws, iid) == "open"
    assert not _answered(ws, iid)


def test_merge_from_an_answer_file_merges_and_marks_it_handled(ws):
    iid, gone, keep = _merge_card(ws)
    _answer_file(ws, iid, choice="merge", who=WHO, note="same cause")
    out = _apply(ws)
    assert f"{iid}: merged {gone} into {keep}" in out["done"]
    assert _merged(ws, gone, keep) and _q(ws).get(gone)["closed"]["source"] == "inbox"
    assert _state(ws, iid) == "handled"


def test_merge_from_an_answer_file_unattended_is_left_answered(ws):
    iid, gone, _ = _merge_card(ws)
    _answer_file(ws, iid, choice="merge", who=WHO, note="same cause")
    out = _apply(ws, environ={unattended.ENV: "1"})
    assert any(x.startswith(iid) for x in out["left"])
    assert _q(ws).get(gone)["status"] == "open" and _state(ws, iid) == "answered"


def test_merge_on_the_page_merges_and_closes_the_card(ws):
    iid, gone, keep = _merge_card(ws)
    [view] = [v for v in data.inbox_view(ws) if v["item_id"] == iid]
    assert view["answerable"]
    assert isinstance(_page(ws, iid, choice="merge", note="same cause"), actions.Done)
    assert _merged(ws, gone, keep) and _q(ws).get(gone)["closed"]["source"] == "ui"
    assert _state(ws, iid) == "handled"


@pytest.mark.parametrize("how", ["chat", "file", "page"])
def test_keep_apart_records_the_choice_closes_the_card_and_merges_nothing(ws, how):
    iid, gone, keep = _merge_card(ws)
    if how == "chat":
        assert _chat(ws, iid, choice="keep-apart")["result"] == \
            f"recorded: {gone} and {keep} stay two findings"
    elif how == "file":
        _answer_file(ws, iid, choice="keep-apart", who=WHO)
        assert f"{iid}: recorded: {gone} and {keep} stay two findings" in _apply(ws)["done"]
    else:
        assert isinstance(_page(ws, iid, choice="keep-apart"), actions.Done)
    assert [c["status"] for c in _q(ws).all()] == ["open", "open"]
    assert _state(ws, iid) == "handled"
    [ev] = _answered(ws, iid)
    assert ev["detail"]["choice"] == "keep-apart"


def test_case_merge_closes_the_open_merge_card_of_the_same_two_findings(ws):
    iid, gone, keep = _merge_card(ws)
    edit.merge(ws, keep, gone, who=WHO, source="chat", reason="one cause", at=AT)
    assert _state(ws, iid) == "handled"
    h = inbox.handled(ws)[iid]
    assert h["by"] == "ascender case merge (chat)"
    assert h["result"] == f"not needed: {gone} was merged into {keep}"
    ev = [e for e in _q(ws).events(keep) if e["kind"] == "merged"][-1]
    assert ev["detail"]["ended_items"] == [iid]


def test_case_merge_the_other_way_round_closes_the_card_too(ws):
    iid, gone, keep = _merge_card(ws)
    edit.merge(ws, gone, keep, who=WHO, source="chat", reason="one cause", at=AT)
    assert _state(ws, iid) == "handled"


def test_case_merge_of_other_findings_leaves_the_card_open(ws):
    iid, gone, keep = _merge_card(ws)
    oak = gone if _q(ws).get(gone)["pool_id"] == "oak" else keep
    edit.merge(ws, oak, _third(ws), who=WHO, source="chat", reason="one cause", at=AT)
    assert _state(ws, iid) == "open"


def _third(ws, pool="oak"):
    case, opened = edit.ask(ws, f"Why do {pool}'s queues grow at noon each day?",
                            pool_id=pool, cause_label="noon-queues", who=WHO, source="chat",
                            at=AT)
    assert opened
    return case["case_id"]


def test_merging_one_finding_into_a_third_closes_its_card(ws):
    iid, gone, keep = _merge_card(ws)
    third = _third(ws, pool=_q(ws).get(gone)["pool_id"])
    edit.merge(ws, third, gone, who=WHO, source="chat", reason="one cause", at=AT)
    assert _state(ws, iid) == "handled"
    assert inbox.handled(ws)[iid]["result"] == f"not needed: {gone} was merged into {third}"


def test_both_findings_merged_into_a_third_closes_the_card(ws):
    # The Dec 2 case: spruce's and oakwood's findings both went into maple's.
    iid, gone, keep = _merge_card(ws)
    third = _third(ws)
    edit.merge(ws, third, keep, who=WHO, source="chat", reason="one cause", at=AT)
    edit.merge(ws, third, gone, who=WHO, source="chat", reason="one cause", at=AT)
    assert _state(ws, iid) == "handled"


def test_case_close_of_either_finding_closes_the_card(ws):
    iid, gone, keep = _merge_card(ws)
    edit.close(ws, keep, as_="nothing-to-do", reason="reuse is fine", who=WHO,
               source="chat", at=AT)
    assert _state(ws, iid) == "handled"
    assert inbox.handled(ws)[iid]["result"] == f"not needed: {keep} is done (nothing-to-do)"
    ev = [e for e in _q(ws).events(keep) if e["kind"] == "closed"][-1]
    assert ev["detail"]["ended_merge_cards"] == [iid]
    assert "ended_items" not in ev["detail"]


def test_a_finding_closed_at_its_verdict_closes_the_card(ws):
    # How the tick closed spruce's findings on Dec 3 ("nothing to do").
    iid, gone, keep = _merge_card(ws)
    case = _q(ws).get(gone)
    stages._close(ws, case, as_="nothing-to-do", reason="reuse is fine",
                  who="claude (tick)", source="agent", tools=object(), at=AT)
    assert _state(ws, iid) == "handled"
    assert inbox.handled(ws)[iid]["by"] == "claude (tick) (finding closed)"


def test_inbox_apply_clears_a_card_left_open_by_older_code(ws):
    iid, gone, keep = _merge_card(ws)
    case = _q(ws).get(gone)
    store.mark_closed(case, {"as": "nothing-to-do", "reason": "r", "who": WHO,
                             "source": "chat", "at": AT})
    _q(ws).save(case)                       # closed the old way: the card stayed open
    assert _state(ws, iid) == "open"
    lines = []
    apply_mod.apply(ws, tools=object(), appr=object(), environ={}, out=lines.append)
    assert f"closed: {iid}: not needed: {gone} is done (nothing-to-do)" in lines
    assert _state(ws, iid) == "handled"
    apply_mod.apply(ws, tools=object(), appr=object(), environ={}, out=lines.append)


def test_an_answered_merge_card_whose_finding_closed_merges_nothing_and_closes(ws):
    iid, gone, keep = _merge_card(ws)
    _answer_file(ws, iid, choice="merge", who=WHO, note="same cause")
    edit.close(ws, keep, as_="nothing-to-do", reason="fine", who=WHO, source="chat", at=AT)
    assert _state(ws, iid) == "answered"            # the owner's answer is theirs
    out = _apply(ws)
    assert f"{iid}: nothing merged: {keep} is done (nothing-to-do)" in out["done"]
    assert _q(ws).get(gone)["status"] == "open" and _state(ws, iid) == "handled"


def test_case_merge_from_the_cli_closes_the_card(ws):
    from ascender.cli import main
    iid, gone, keep = _merge_card(ws)
    assert main(["case", "merge", keep, gone, "--who", WHO, "--reason", "one cause",
                 "--workspace", str(ws)]) == 0
    assert _merged(ws, gone, keep) and _state(ws, iid) == "handled"


def test_an_answered_card_is_left_to_its_answer_which_finds_the_merge_done(ws):
    iid, gone, keep = _merge_card(ws)
    _answer_file(ws, iid, choice="merge", who=WHO, note="same cause")
    edit.merge(ws, keep, gone, who=WHO, source="chat", reason="one cause", at=AT)
    assert _state(ws, iid) == "answered"            # the owner's answer is theirs
    out = _apply(ws)
    assert f"{iid}: {gone} was already merged into {keep}; left as it is" in out["done"]
    assert _state(ws, iid) == "handled"


# --------------------------------------------------------------------------- #
# traffic-stop
# --------------------------------------------------------------------------- #


def _stop_card(ws):
    fk.write_day(ws, DAY, stopped=["pine"])
    tick.run(ws, snapshots=[DAY], at=AT, out=lambda s: None)
    _flow_epps(ws)
    [card] = [i for i in inbox.items(ws) if i["kind"] == "traffic-stop"]
    assert card["pool_id"] == "pine"
    return card["item_id"]


def _active(ws, pool):
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    return {e["name"]: e.get("since") for e in doc["epps"]
            if e["pool"] == pool and e["role"] == "active"}


def _confirmed(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "epp-confirmed"]


def test_confirm_router_in_chat_runs_confirm_epp_with_the_named_router(ws):
    iid = _stop_card(ws)
    res = _chat(ws, iid, choice="confirm-epp", value="pine-epp-v2")
    assert res["result"].startswith(f"confirmed pine-epp-v2 as pool pine's active EPP since "
                                    f"{DAY}")
    assert _active(ws, "pine") == {"pine-epp-v2": DAY}
    [ev] = _confirmed(ws)
    assert (ev["who"], ev["source"]) == (WHO, "chat")
    assert _state(ws, iid) == "handled"


def test_confirm_router_takes_a_one_word_note_as_the_router(ws):
    iid = _stop_card(ws)
    _answer_file(ws, iid, choice="confirm-epp", who=WHO, note="pine-epp-v2")
    assert any(d.startswith(f"{iid}: confirmed pine-epp-v2") for d in _apply(ws)["done"])
    assert _active(ws, "pine") == {"pine-epp-v2": DAY}
    assert _state(ws, iid) == "handled"


def test_confirm_router_on_the_page_uses_the_value_box(ws):
    iid = _stop_card(ws)
    [view] = [v for v in data.inbox_view(ws) if v["item_id"] == iid]
    assert view["answerable"] and view["wants_value"]
    assert isinstance(_page(ws, iid, choice="confirm-epp", value="pine-epp-v2"),
                      actions.Done)
    assert _active(ws, "pine") == {"pine-epp-v2": DAY}
    [ev] = _confirmed(ws)
    assert ev["source"] == "ui"
    assert _state(ws, iid) == "handled"


@pytest.mark.parametrize("note", [None, "the new one we rolled out"])
def test_confirm_router_with_no_router_named_changes_nothing(ws, note):
    iid = _stop_card(ws)
    before = (ws / "cluster.yaml").read_text()
    with pytest.raises(stages.StageError, match="value:"):
        _chat(ws, iid, choice="confirm-epp", note=note)
    assert (ws / "cluster.yaml").read_text() == before
    assert _state(ws, iid) == "open" and not _confirmed(ws)


def test_confirm_router_unattended_is_left_answered(ws):
    iid = _stop_card(ws)
    _answer_file(ws, iid, choice="confirm-epp", who=WHO, value="pine-epp-v2")
    before = (ws / "cluster.yaml").read_text()
    out = _apply(ws, environ={unattended.ENV: "1"})
    assert any(x.startswith(iid) for x in out["left"])
    assert (ws / "cluster.yaml").read_text() == before
    assert _state(ws, iid) == "answered"


@pytest.mark.parametrize("how", ["chat", "file", "page"])
def test_wait_records_the_choice_and_closes_the_card(ws, how):
    iid = _stop_card(ws)
    before = (ws / "cluster.yaml").read_text()
    if how == "chat":
        assert _chat(ws, iid, choice="wait")["result"].startswith("recorded: the router "
                                                                  "checks stay off")
    elif how == "file":
        _answer_file(ws, iid, choice="wait", who=WHO)
        assert any(d.startswith(f"{iid}: recorded:") for d in _apply(ws)["done"])
    else:
        assert isinstance(_page(ws, iid, choice="wait"), actions.Done)
    assert (ws / "cluster.yaml").read_text() == before
    assert _state(ws, iid) == "handled"
    [ev] = _answered(ws, iid)
    assert ev["detail"]["choice"] == "wait"


def test_say_needs_a_note_then_records_it_and_closes_the_card(ws):
    iid = _stop_card(ws)
    with pytest.raises(stages.StageError, match="note:"):
        _chat(ws, iid, choice="say")
    assert _state(ws, iid) == "open"
    _answer_file(ws, iid, choice="say", who=WHO, note="pine is being drained")
    assert f"{iid}: recorded: pine is being drained" in _apply(ws)["done"]
    assert _state(ws, iid) == "handled"
    [ev] = _answered(ws, iid)
    assert ev["detail"]["note"] == "pine is being drained"


# A traffic stop closes itself once a later day's router checks run
# (owner, 2026-12-04).

DAY2 = "2026-11-15"


def test_a_later_clean_day_closes_the_open_stop_card(ws):
    iid = _stop_card(ws)
    fk.write_day(ws, DAY2)
    lines = []
    tick.run(ws, snapshots=[DAY2], at=AT, out=lines.append)
    assert _state(ws, iid) == "handled"
    row = inbox.handled(ws)[iid]
    assert row["by"] == "ascender tick"
    assert row["result"].startswith(f"not needed: on {DAY2} the traffic check could tell "
                                    "pool pine's router again")
    assert any("1 router question of an earlier day closed" in l for l in lines)


def test_a_later_day_still_stopped_leaves_the_card_and_adds_its_own(ws):
    iid = _stop_card(ws)
    fk.write_day(ws, DAY2, stopped=["pine"])
    tick.run(ws, snapshots=[DAY2], at=AT, out=lambda s: None)
    assert _state(ws, iid) == "open"
    assert len([i for i in inbox.items(ws) if i["kind"] == "traffic-stop"]) == 2


def test_another_pool_clean_leaves_the_card_open(ws):
    iid = _stop_card(ws)
    fk.write_day(ws, DAY2, pools=[p for p in fk.POOLS if p != "pine"])
    tick.run(ws, snapshots=[DAY2], at=AT, out=lambda s: None)
    assert _state(ws, iid) == "open"


def test_an_earlier_clean_day_ticked_later_leaves_the_card_open(ws):
    iid = _stop_card(ws)
    fk.write_day(ws, "2026-11-13")
    tick.run(ws, snapshots=["2026-11-13"], at=AT, out=lambda s: None)
    assert _state(ws, iid) == "open"


def test_an_answered_card_is_left_to_its_answer(ws):
    iid = _stop_card(ws)
    _answer_file(ws, iid, choice="say", who=WHO, note="pine is being drained")
    fk.write_day(ws, DAY2)
    tick.run(ws, snapshots=[DAY2], at=AT, out=lambda s: None)
    assert _state(ws, iid) == "answered"
