"""Phase 3: the tick, cases, grouping, the owner's choices, and the inbox,
on a made-up workspace."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import phase3_fakes as fk
from ascender import inbox, ledger, tick, unattended
from ascender.cases import edit, group, store

AT = "2026-11-23T10:00:00Z"
OWNER = dict(who="the owner", source="chat")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws", waste="on")


def _tick(ws, *days, mode="auto"):
    lines = []
    rc = tick.run(ws, snapshots=list(days), group_mode=mode, at=AT, out=lines.append)
    return rc, lines


def _q(ws):
    return store.LocalWorkQueue(ws)


def _case_with(ws, fp):
    [c] = _q(ws).with_fingerprint(fp)
    return c


def _fp(ws, day, what, pool="oak"):
    doc = json.loads((ws / "signals" / f"{day}.json").read_text())
    return next(s["fingerprint"] for s in doc["signals"] if s["what"] == what
                and s["pool_id"] == pool)


# --------------------------------------------------------------------------- #
# The goal check opens cases, once
# --------------------------------------------------------------------------- #


def test_errors_at_half_a_percent_open_one_case_naming_the_errors_goal(ws):
    fk.write_day(ws, "2026-11-14", errors={"oak": (10000.0, 50.0), "elm": (10000.0, 5.0),
                                           "pine": (10000.0, 5.0)})
    _tick(ws, "2026-11-14")
    cases = _q(ws).all()
    assert len(cases) == 1
    [c] = cases
    assert c["pool_id"] == "oak" and c["goal"]["goal_id"] == "errors"
    assert c["goal"]["priority"] == 1 and c["baseline"]["snapshot_id"] == "2026-11-14"
    assert c["baseline"]["snapshot_json_sha256"]
    assert [s["key"]["goal"] for s in c["signals"]] == ["errors"]
    # A second run opens nothing new and writes no new event.
    events = _q(ws).events(c["case_id"])
    _tick(ws, "2026-11-14")
    assert [x["case_id"] for x in _q(ws).all()] == [c["case_id"]]
    assert _q(ws).events(c["case_id"]) == events


def test_the_next_day_attaches_to_the_open_case(ws):
    for day in ("2026-11-14", "2026-11-15"):
        fk.write_day(ws, day, errors={"oak": (10000.0, 50.0), "elm": (1e4, 5.0),
                                      "pine": (1e4, 5.0)})
    _tick(ws, "2026-11-14", "2026-11-15")
    [c] = _q(ws).all()
    assert c["signals"][0]["days"] == ["2026-11-14", "2026-11-15"]
    kinds = [e["kind"] for e in _q(ws).events(c["case_id"])]
    assert kinds == ["opened", "attached"]


def test_a_closed_nothing_to_do_case_is_not_reopened_by_the_next_day(ws):
    for day in ("2026-11-14", "2026-11-15"):
        fk.write_day(ws, day, rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14")
    [c] = _q(ws).all()
    edit.close(ws, c["case_id"], as_="nothing-to-do", reason="a standing spread", at=AT, **OWNER)
    _, lines = _tick(ws, "2026-11-15")
    [after] = _q(ws).all()
    assert after["status"] == "closed" and after["closed"]["as"] == "nothing-to-do"
    assert after["repeats"][0]["snapshot_id"] == "2026-11-15"
    assert [e["kind"] for e in _q(ws).events(c["case_id"])] == ["opened", "closed", "repeat"]
    assert group.read_pending(ws) == {}


def test_a_day_with_missing_error_counts_says_not_known_and_opens_nothing(ws):
    fk.write_day(ws, "2026-11-14", drop=["llm_d_epp_request_error_total"])
    _, lines = _tick(ws, "2026-11-14")
    assert _q(ws).all() == []
    assert any("errors: not known" in l for l in lines)


# --------------------------------------------------------------------------- #
# Grouping
# --------------------------------------------------------------------------- #


def _grouping(ws, groups, by="test agent"):
    return {"schema": "grouping/1", "grouped_by": by, "groups": groups}


def test_signals_wait_for_the_agent_and_a_group_becomes_one_case(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn"),
                                                 ("queue-size-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    pending = group.read_pending(ws)
    assert len(pending) == 2 and _q(ws).all() == []
    res = group.apply(ws, _grouping(ws, [{
        "pool": "oak", "title": "Load spread", "cause_label": "load-spread", "goal": None,
        "goal_why": "no goal measures spread", "no_goal": "monitoring-gap", "signals": sorted(pending),
        "reason": "both measure spread across pods (verdicts[id=...])"}]), at=AT)
    [c] = _q(ws).all()
    assert res["opened"] == [c["case_id"]] and len(c["signals"]) == 2
    md = (store.case_dir(ws, c["case_id"]) / "grouping.md").read_text()
    assert "both measure spread" in md and "test agent" in md
    assert group.read_pending(ws) == {}
    ev = _q(ws).events(c["case_id"])[0]
    assert ev["source"] == "grouping" and ev["who"] == "test agent"


def _group_kv(ws, pending):
    group.apply(ws, _grouping(ws, [{
        "pool": "oak", "title": "Load spread", "cause_label": "load-spread", "goal": None,
        "goal_why": "no goal measures spread", "no_goal": "monitoring-gap", "signals": sorted(pending),
        "reason": "it measures spread across pods (verdicts[id=...])"}]), at=AT)
    [c] = _q(ws).all()
    [s] = c["signals"]
    return s


def test_a_flag_that_rises_while_it_waits_keeps_each_days_level(ws):
    # Issue #244: the grouped finding gave every waiting day the newest level.
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("kv-utilization-cv", "crit")]})
    _tick(ws, "2026-11-14", "2026-11-15", mode="agent")
    pending = group.read_pending(ws)
    assert [r["levels"] for r in pending.values()] == [
        {"2026-11-14": "warn", "2026-11-15": "crit"}]
    s = _group_kv(ws, pending)
    assert s["levels"] == {"2026-11-14": "warn", "2026-11-15": "crit"}


def test_a_waiting_flag_saved_without_levels_takes_them_from_the_days_flags(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("kv-utilization-cv", "crit")]})
    _tick(ws, "2026-11-14", "2026-11-15", mode="agent")
    pending = group.read_pending(ws)
    old = {fp: {k: v for k, v in r.items() if k != "levels"} for fp, r in pending.items()}
    group.write_pending(ws, old)
    s = _group_kv(ws, old)
    assert s["levels"] == {"2026-11-14": "warn", "2026-11-15": "crit"}


def test_a_group_may_not_mix_pools(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")],
                                          "elm": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    errs = group.validate(ws, _grouping(ws, [{
        "pool": "oak", "title": "t", "cause_label": "load-spread", "goal": None,
        "goal_why": "x", "no_goal": "monitoring-gap", "signals": sorted(group.read_pending(ws)), "reason": "r"}]))
    assert any("a group is one pool" in e for e in errs)


def test_validate_names_every_gap(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    [fp] = group.read_pending(ws)
    errs = group.validate(ws, _grouping(ws, [{"pool": "oak", "cause_label": "Bad Label",
                                              "goal": "no-such-goal", "signals": [fp, "sig-x"]}],
                                        by=""))
    text = "\n".join(errs)
    for want in ("grouped_by", "sig-x", "cause_label", "title", "reason", "no-such-goal"):
        assert want in text


def test_same_cause_label_in_the_same_pool_attaches_to_the_open_case(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("queue-size-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    g = dict(pool="oak", title="Load spread", cause_label="load-spread", goal=None,
             goal_why="x", no_goal="monitoring-gap", reason="spread")
    group.apply(ws, _grouping(ws, [dict(g, signals=list(group.read_pending(ws)))]), at=AT)
    _tick(ws, "2026-11-15", mode="agent")
    group.apply(ws, _grouping(ws, [dict(g, signals=list(group.read_pending(ws)))]), at=AT)
    [c] = _q(ws).all()
    assert len(c["signals"]) == 2


def test_same_cause_label_in_another_pool_is_never_attached_and_offers_a_merge(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")],
                                          "pine": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    pend = group.read_pending(ws)
    by_pool = {p["signal"]["pool_id"]: fp for fp, p in pend.items()}
    g = dict(title="Load spread", cause_label="load-spread", goal=None, goal_why="x", no_goal="monitoring-gap",
             reason="spread")
    group.apply(ws, _grouping(ws, [dict(g, pool="oak", signals=[by_pool["oak"]])]), at=AT)
    res = group.apply(ws, _grouping(ws, [dict(g, pool="pine", signals=[by_pool["pine"]])]),
                      at=AT)
    cases = _q(ws).all()
    assert sorted(c["pool_id"] for c in cases) == ["oak", "pine"]
    [item] = inbox.items(ws)
    assert item["kind"] == "merge-offer" and res["merge_offers"] == [item["path"]]
    assert "merge" in item["choices"] and "keep-apart" in item["choices"]


def test_an_unsure_group_waits_and_asks(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    pend = list(group.read_pending(ws))
    group.apply(ws, _grouping(ws, [{"pool": "oak", "title": "t", "cause_label": "load-spread",
                                    "goal": None, "goal_why": "x", "no_goal": "monitoring-gap", "signals": pend,
                                    "reason": "r", "unsure": "Is this the same as case X?"}]),
                at=AT)
    assert _q(ws).all() == [] and list(group.read_pending(ws)) == pend
    [item] = inbox.items(ws)
    assert item["kind"] == "grouping-unsure"


def _unsure_then_grouped(ws, monkeypatch=None):
    """A grouping question about one flag, then a later grouping that puts
    the flag in a finding of its own. With `monkeypatch`, as the older code
    did it: the question is not closed."""
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    pend = list(group.read_pending(ws))
    g = {"pool": "oak", "title": "t", "cause_label": "load-spread", "goal": None,
         "goal_why": "x", "no_goal": "monitoring-gap", "signals": pend, "reason": "r"}
    group.apply(ws, _grouping(ws, [dict(g, unsure="Is this the same as case X?")]), at=AT)
    [item] = inbox.items(ws)
    if monkeypatch:
        monkeypatch.setattr(group, "close_settled_questions", lambda ws, by: [])
    res = group.apply(ws, _grouping(ws, [g]), at=AT)
    if monkeypatch:
        monkeypatch.undo()
    [c] = _q(ws).all()
    return item, c, res


def test_a_grouping_question_closes_once_a_later_grouping_places_its_flags(ws):
    item, c, res = _unsure_then_grouped(ws)
    assert inbox.status(ws, item) == "handled"
    row = inbox.handled(ws)[item["item_id"]]
    assert c["case_id"] in row["result"] and "test agent" in row["by"]
    assert res["closed"] == [f"{item['item_id']}: {row['result']}"]


def test_inbox_apply_closes_a_grouping_question_left_open_by_older_code(ws, monkeypatch):
    from ascender.cases import apply as apply_mod
    item, c, _ = _unsure_then_grouped(ws, monkeypatch)
    assert inbox.status(ws, item) == "open"
    lines = []
    assert apply_mod.apply(ws, out=lines.append) == {"done": [], "left": []}
    assert inbox.status(ws, item) == "handled"
    assert lines == [f"closed: {item['item_id']}: not needed: its flags are in {c['case_id']}"]
    before = inbox.handled(ws)
    lines.clear()
    apply_mod.apply(ws, out=lines.append)                  # safe to run twice
    assert lines == ["No answered inbox item waits."] and inbox.handled(ws) == before


def test_a_grouping_question_stays_while_its_flag_waits(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    pend = list(group.read_pending(ws))
    group.apply(ws, _grouping(ws, [{"pool": "oak", "title": "t", "cause_label": "load-spread",
                                    "goal": None, "goal_why": "x", "no_goal": "monitoring-gap", "signals": pend,
                                    "reason": "r", "unsure": "Same as X?"}]), at=AT)
    [item] = inbox.items(ws)
    assert group.close_settled_questions(ws, by="test") == []      # the flag still waits
    assert inbox.status(ws, item) == "open"


def test_a_grouping_question_the_owner_answered_is_left_for_inbox_apply(ws, monkeypatch):
    item, _, _ = _unsure_then_grouped(ws, monkeypatch)
    inbox.answer_path(ws, item["item_id"]).parent.mkdir(parents=True, exist_ok=True)
    inbox.answer_path(ws, item["item_id"]).write_text(
        f"item: {item['item_id']}\nchoice: separate\nwho: the owner\n")
    assert group.close_settled_questions(ws, by="test") == []
    assert inbox.status(ws, item) == "answered"


def _two_flag_question(ws):
    """A grouping question about two waiting flags of pool oak."""
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn"),
                                                 ("queue-size-cv", "warn")]})
    _tick(ws, "2026-11-14", mode="agent")
    pend = sorted(group.read_pending(ws))
    group.apply(ws, _grouping(ws, [{"pool": "oak", "title": "Load spread",
                                    "cause_label": "load-spread", "goal": None,
                                    "goal_why": "x", "no_goal": "monitoring-gap", "signals": pend, "reason": "r",
                                    "unsure": "One problem or two?"}]), at=AT)
    [item] = inbox.items(ws)
    return item, pend


def _answer_file(ws, item, text):
    p = inbox.answer_path(ws, item["item_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"item: {item['item_id']}\n{text}who: the owner\n")


def test_a_grouping_question_is_answerable_in_chat_and_on_the_page(ws):
    from ascender.cases import apply as apply_mod
    item, _ = _two_flag_question(ws)
    assert "grouping-unsure" in apply_mod.ANSWERABLE
    assert apply_mod.choices_for(item) == ["one-case", "separate", "watch-only", "say"]
    assert "until you answer here" in inbox.item_text(item)


def test_one_case_in_chat_puts_the_flags_in_one_finding(ws):
    from ascender.cases import apply as apply_mod
    item, pend = _two_flag_question(ws)
    res = apply_mod.answer(ws, item["item_id"], choice="one-case", note="same pods",
                           environ={}, **OWNER)
    [c] = _q(ws).all()
    assert sorted(store.fingerprints(c)) == pend and c["title"] == "Load spread"
    assert group.read_pending(ws) == {}
    assert res["result"] == f"grouped: opened {c['case_id']}"
    row = inbox.handled(ws)[item["item_id"]]
    assert row["result"] == res["result"]          # not "not needed: ..."
    assert "the owner said they are one problem" in (
        ws / "cases" / c["case_id"] / "grouping.md").read_text()


def test_separate_from_an_answer_file_opens_one_finding_per_flag(ws):
    from ascender.cases import apply as apply_mod
    item, pend = _two_flag_question(ws)
    _answer_file(ws, item, "choice: separate\n")
    out = apply_mod.apply(ws, out=lambda line: None)
    cases = _q(ws).all()
    assert len(cases) == 2 and sorted(fp for c in cases for fp in store.fingerprints(c)) == pend
    assert len({c["cause_label"] for c in cases}) == 2
    assert out["left"] == [] and inbox.status(ws, item) == "handled"
    assert group.read_pending(ws) == {}


def test_watch_only_drops_the_flags_and_opens_nothing(ws):
    from ascender.cases import apply as apply_mod
    item, pend = _two_flag_question(ws)
    res = apply_mod.answer(ws, item["item_id"], choice="watch-only", environ={}, **OWNER)
    assert _q(ws).all() == [] and group.read_pending(ws) == {}
    assert res["result"].startswith("watching only: ") and all(fp in res["result"]
                                                               for fp in pend)
    assert inbox.status(ws, item) == "handled"


def test_watch_only_is_offered_on_a_card_written_without_it(ws):
    item = {"kind": "grouping-unsure", "choices": ["one-case", "separate", "say"]}
    assert group.unsure_choices(item) == ["one-case", "separate", "say", "watch-only"]


def test_say_needs_a_note_and_leaves_the_flags_waiting(ws):
    from ascender.cases import apply as apply_mod
    from ascender.cases import stages
    item, pend = _two_flag_question(ws)
    with pytest.raises(stages.StageError, match="note"):
        apply_mod.answer(ws, item["item_id"], choice="say", environ={}, **OWNER)
    res = apply_mod.answer(ws, item["item_id"], choice="say", note="split by router",
                           environ={}, **OWNER)
    assert "wait for the next grouping" in res["result"]
    assert sorted(group.read_pending(ws)) == pend and _q(ws).all() == []


def test_an_answer_after_a_later_grouping_placed_the_flags_does_nothing(ws, monkeypatch):
    from ascender.cases import apply as apply_mod
    item, c, _ = _unsure_then_grouped(ws, monkeypatch)
    _answer_file(ws, item, "choice: separate\n")
    apply_mod.apply(ws, out=lambda line: None)
    assert [x["case_id"] for x in _q(ws).all()] == [c["case_id"]]
    assert inbox.handled(ws)[item["item_id"]]["result"].startswith("nothing to do")


def test_a_signal_in_two_open_cases_asks_which(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn"),
                                                 ("queue-size-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14")
    fp = _fp(ws, "2026-11-14", "kv-utilization-cv")
    a = _case_with(ws, fp)
    b = _case_with(ws, _fp(ws, "2026-11-14", "queue-size-cv"))
    # Put the same signal in both (as a careless hand edit would).
    b["signals"].append(dict(a["signals"][0]))
    _q(ws).save(b)
    _tick(ws, "2026-11-15", mode="agent")
    [item] = inbox.items(ws)
    assert item["kind"] == "which-case" and fp in group.read_pending(ws)


# --------------------------------------------------------------------------- #
# The owner's choices
# --------------------------------------------------------------------------- #


def _two_cases(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn"),
                                                 ("queue-size-cv", "warn")]})
    _tick(ws, "2026-11-14")
    return sorted(c["case_id"] for c in _q(ws).all())


def test_merge_and_split_are_events_in_every_case_they_touch(ws):
    a, b = _two_cases(ws)
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    ca, cb = _q(ws).get(a), _q(ws).get(b)
    assert len(ca["signals"]) == 2 and cb["closed"]["as"] == "merged"
    assert cb["links"]["merged_into"] == a
    for cid in (a, b):
        ev = _q(ws).events(cid)[-1]
        assert ev["kind"] == "merged" and ev["who"] == "the owner" and ev["source"] == "chat"
    fp = ca["signals"][1]["fingerprint"]
    new = edit.split(ws, a, [fp], cause_label="queue-spread", title="Queue spread",
                     reason="two causes after all", at=AT, **OWNER)
    assert [s["fingerprint"] for s in new["signals"]] == [fp]
    assert _q(ws).events(new["case_id"])[-1]["kind"] == "split"
    assert _q(ws).events(a)[-1]["kind"] == "split"


def test_a_signal_of_a_merged_case_goes_to_the_case_it_joined(ws):
    a, b = _two_cases(ws)
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    fk.write_day(ws, "2026-11-15", rules={"oak": [("queue-size-cv", "warn")]})
    _tick(ws, "2026-11-15")
    assert len(_q(ws).all()) == 2 and _q(ws).get(b)["status"] == "closed"


def test_close_and_reopen_record_who_and_why(ws):
    a, _ = _two_cases(ws)
    edit.close(ws, a, as_="cant-tell", reason="the setting is not collected", at=AT, **OWNER)
    edit.reopen(ws, a, reason="the setting is known now", at=AT, who="the owner", source="inbox")
    ev = _q(ws).events(a)
    assert [e["kind"] for e in ev][-2:] == ["closed", "reopened"]
    assert ev[-1]["source"] == "inbox" and ev[-1]["detail"]["was_closed"]["as"] == "cant-tell"


def test_the_owner_links_a_finding_to_another_goal_of_its_pool(ws):
    a, _ = _two_cases(ws)
    # kv-utilization-cv serves cost only: its flag links the pool's waste goal.
    assert _q(ws).get(a)["goal"]["goal_id"] == "waste"
    edit.name_goal(ws, a, "ttft-p95", reason="its pool missed TTFT that day", at=AT, **OWNER)
    c = _q(ws).get(a)
    assert (c["goal"]["goal_id"], c["goal"]["priority"], c["goal"]["why"]) == ("ttft-p95", 2,
                                                                             None)
    assert c["goal"]["step"] == "owner" and c["goal"]["chosen"]["who"] == "the owner"
    ev = _q(ws).events(a)[-1]
    assert ev["kind"] == "goal-named" and ev["who"] == "the owner" and ev["source"] == "chat"
    assert ev["detail"]["goal"] == "ttft-p95" and ev["detail"]["priority"] == 2
    assert ev["detail"]["reason"] == "its pool missed TTFT that day"
    grouping = (store.case_dir(ws, a) / store.GROUPING_FILE).read_text()
    assert "`ttft-p95`" in grouping and "its pool missed TTFT that day" in grouping


def test_naming_a_goal_refuses_what_it_cannot_do(ws, monkeypatch):
    a, b = _two_cases(ws)
    with pytest.raises(edit.EditError, match="not a goal of pool oak.*ttft-p95"):
        edit.name_goal(ws, a, "no-such-goal", reason="r", at=AT, **OWNER)
    with pytest.raises(edit.EditError, match="say why"):
        edit.name_goal(ws, a, "errors", reason=" ", at=AT, **OWNER)
    edit.name_goal(ws, a, "errors", reason="r", at=AT, **OWNER)
    assert _q(ws).get(a)["goal"]["goal_id"] == "errors"
    was = _q(ws).get(b)["goal"]["goal_id"]
    edit.close(ws, b, as_="cant-tell", reason="not collected", at=AT, **OWNER)
    with pytest.raises(edit.EditError, match="reopen it first"):
        edit.name_goal(ws, b, "errors", reason="r", at=AT, **OWNER)
    reopened = edit.reopen(ws, b, reason="collected now", at=AT, **OWNER)
    with pytest.raises(edit.EditError, match="name the person"):
        edit.name_goal(ws, b, "errors", reason="r", at=AT, who="agent", source="chat")
    monkeypatch.setenv(unattended.ENV, "1")
    with pytest.raises(unattended.Refused):
        edit.name_goal(ws, b, "errors", reason="r", at=AT, **OWNER)
    assert _q(ws).get(reopened["case_id"])["goal"]["goal_id"] == was


def test_case_goal_on_the_command_line(ws, capsys):
    from ascender.cli import main
    a, _ = _two_cases(ws)
    base = ["case", "goal", a, "--workspace", str(ws), "--who", "the owner",
            "--reason", "its pool missed this goal"]
    assert main(base + ["--goal", "no-such-goal"]) == 1
    assert "STOPPED" in capsys.readouterr().out
    assert main(base + ["--goal", "errors"]) == 0
    assert "linked to goal errors of pool oak" in capsys.readouterr().out
    assert _q(ws).get(a)["goal"]["goal_id"] == "errors"


def _answer(case_id, key, value, ws):
    c = _q(ws).get(case_id)
    c.setdefault("supplied_facts", []).append(
        {"key": key, "value": value, "choice": "supply", "who": "the owner", "source": "chat",
         "at": AT, "day": AT[:10], "item_id": None, "note": None, "supplied_by_owner": True})
    _q(ws).save(c)


def test_a_merge_keeps_the_merged_findings_twin_answers(ws):
    from ascender.sim import twin
    a, b = _two_cases(ws)
    _answer(a, "twin:model", "model-kept", ws)
    _answer(b, "twin:model", "model-merged", ws)
    _answer(b, "twin:chip", "h100", ws)
    _answer(b, "commit:vllm", "abc1234", ws)
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    keep = _q(ws).get(a)
    assert twin.supplied(keep, "chip")["value"] == "h100"
    assert twin.supplied(keep, "chip")["from_case"] == b
    # The finding kept answered the model itself: its answer stands.
    assert twin.supplied(keep, "model")["value"] == "model-kept"
    # Only the twin's answers move: a commit is asked per finding's day.
    assert [f["key"] for f in keep["supplied_facts"]] == ["twin:model", "twin:chip"]
    assert _q(ws).events(a)[-1]["detail"]["kept_answers"] == ["twin:chip"]


def _ask_twin(ws, case_id, key):
    """An open pool-twin question on the finding, as ascender.sim.twin asks it."""
    from ascender.cases import stages
    q = _q(ws)
    c = q.get(case_id)
    path, evs = stages.ask_value(ws, c, key=key, question=f"Which {key}?", why="the twin",
                                 by="agent", about_twin=True)
    c["waiting"] = "blind-spot"
    q.save(c)
    q.add_events(case_id, evs)
    return path.stem


@pytest.mark.parametrize("choice", ["supply", "unknown"])
def test_a_merged_in_twin_answer_closes_the_kept_findings_question(ws, choice):
    a, b = _two_cases(ws)
    iid = _ask_twin(ws, a, "twin:chip")
    _answer(b, "twin:chip", "h100" if choice == "supply" else None, ws)
    if choice == "unknown":
        c = _q(ws).get(b)
        c["supplied_facts"][-1]["choice"] = "unknown"
        _q(ws).save(c)
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    keep = _q(ws).get(a)
    [spot] = keep["blind_spots"]
    assert spot["answered"]["choice"] == choice and spot["answered"]["via"] == b
    assert keep["waiting"] is None
    assert inbox.status(ws, {"item_id": iid}) == "handled"
    assert f"(answered on finding {b})" in inbox.handled(ws)[iid]["result"]
    assert _q(ws).events(a)[-1]["detail"]["answered_items"] == [iid]


def test_a_kept_finding_with_another_open_question_still_waits(ws):
    a, b = _two_cases(ws)
    chip = _ask_twin(ws, a, "twin:chip")
    fabric = _ask_twin(ws, a, "twin:fabric")
    _answer(b, "twin:chip", "h100", ws)
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    keep = _q(ws).get(a)
    spots = {s["key"]: s for s in keep["blind_spots"]}
    assert spots["twin:chip"]["answered"] and not spots["twin:fabric"]["answered"]
    assert keep["waiting"] == "blind-spot"
    assert inbox.status(ws, {"item_id": chip}) == "handled"
    assert inbox.status(ws, {"item_id": fabric}) == "open"


def test_a_merge_across_pools_keeps_no_twin_answer(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")],
                                         "elm": [("queue-size-cv", "warn")]})
    _tick(ws, "2026-11-14")
    [a] = [c["case_id"] for c in _q(ws).all() if c["pool_id"] == "oak"]
    [b] = [c["case_id"] for c in _q(ws).all() if c["pool_id"] == "elm"]
    _answer(b, "twin:chip", "h100", ws)
    edit.merge(ws, a, b, reason="one cause", at=AT, **OWNER)
    assert not _q(ws).get(a).get("supplied_facts")
    assert "kept_answers" not in _q(ws).events(a)[-1]["detail"]


def test_ask_opens_a_case_with_a_label_and_no_fingerprint(ws):
    fk.write_day(ws, "2026-11-14")
    c, opened = edit.ask(ws, "Is the rise in traffic since Monday lasting?", pool_id="oak",
                         cause_label="traffic-rise", goal="errors", at=AT, **OWNER)
    assert opened and c["signals"] == [] and c["cause_label"] == "traffic-rise"
    assert c["opened_from"] == "question" and c["goal"]["priority"] == 1
    again, opened2 = edit.ask(ws, "Does the rise hold on Friday too?", pool_id="oak",
                              cause_label="traffic-rise", at=AT, **OWNER)
    assert not opened2 and again["case_id"] == c["case_id"] and len(again["questions"]) == 2
    with pytest.raises(edit.EditError):
        edit.ask(ws, "Which pool is this about at all?", pool_id=None, at=AT, **OWNER)


def test_ask_freezes_the_case_on_the_newest_day_not_the_verdict_folder(ws):
    fk.write_day(ws, "2026-11-14")
    fk.write_day(ws, "2026-11-15")
    helper = ws / "snapshots" / "_backfill" / "verdict"
    helper.mkdir(parents=True)
    (helper / "summary.json").write_text("{}")
    c, opened = edit.ask(ws, "Is the rise in traffic since Monday lasting?", pool_id="oak",
                         cause_label="traffic-rise", at=AT, **OWNER)
    assert opened and c["baseline"]["snapshot_id"] == "2026-11-15"
    assert c["baseline"]["snapshot_json_sha256"] and c["baseline"]["note"] is None
    assert c["case_id"].startswith("oak-20261115-")


@pytest.mark.parametrize("call", [
    lambda ws, a, b: edit.merge(ws, a, b, reason="r", **OWNER),
    lambda ws, a, b: edit.split(ws, a, ["x"], cause_label="abc", title="t", reason="r", **OWNER),
    lambda ws, a, b: edit.close(ws, a, as_="nothing-to-do", reason="r", **OWNER),
    lambda ws, a, b: edit.reopen(ws, a, reason="r", **OWNER),
    lambda ws, a, b: edit.ask(ws, "a question long enough", pool_id="oak", **OWNER),
])
def test_every_owner_choice_refuses_when_unattended(ws, monkeypatch, call):
    a, b = _two_cases(ws)
    before = {c["case_id"]: c for c in _q(ws).all()}
    monkeypatch.setenv(unattended.ENV, "1")
    with pytest.raises(unattended.Refused):
        call(ws, a, b)
    assert {c["case_id"]: c for c in _q(ws).all()} == before


def test_an_owner_choice_needs_a_person(ws):
    a, b = _two_cases(ws)
    with pytest.raises(edit.EditError):
        edit.close(ws, a, as_="nothing-to-do", reason="r", who="", source="chat")
    with pytest.raises(edit.EditError):
        edit.close(ws, a, as_="nothing-to-do", reason="r", who="x", source="tick")
    # A name that is not a person is refused before anything is written.
    with pytest.raises(edit.EditError):
        edit.close(ws, a, as_="nothing-to-do", reason="r", who="ascender", source="chat")
    assert store.LocalWorkQueue(ws).get(a)["status"] == "open"


def test_open_cases_are_ordered_by_their_goal_priority(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]},
                 errors={"oak": (1e4, 50.0), "elm": (1e4, 5.0), "pine": (1e4, 5.0)},
                 headroom={"oak": fk.headroom_doc(hl002=5.0)})
    _tick(ws, "2026-11-14")
    order = [(c["goal"]["goal_id"]) for c in _q(ws).ordered(store.goal_priorities(ws))]
    assert order[:2] == ["errors", "prefill-waste"] and order[-1] is None


# --------------------------------------------------------------------------- #
# The inbox and the tick's other duties
# --------------------------------------------------------------------------- #


def test_a_traffic_stop_writes_an_inbox_item_that_day_once(ws):
    fk.write_day(ws, "2026-11-14", stopped=["pine"])
    _tick(ws, "2026-11-14")
    _tick(ws, "2026-11-14")
    items = [i for i in inbox.items(ws) if i["kind"] == "traffic-stop"]
    assert len(items) == 1 and items[0]["pool_id"] == "pine" and items[0]["day"] == "2026-11-14"
    assert items[0]["answer_file"].startswith("inbox/answers/")


def test_a_due_date_writes_one_inbox_item(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("kv-utilization-cv", "warn")]})
    _tick(ws, "2026-11-14")
    [c] = _q(ws).all()
    c["due"].append({"kind": "follow-up", "on": "2026-11-15", "why": "a week after shipping",
                     "noted": False})
    _q(ws).save(c)
    _tick(ws, "2026-11-15")
    _tick(ws, "2026-11-15")
    assert [i["kind"] for i in inbox.items(ws)] == ["due"]
    assert _q(ws).get(c["case_id"])["due"][0]["noted"]


def test_the_inbox_writer_refuses_the_answers_folder(ws):
    with pytest.raises(inbox.InboxError):
        inbox._safe_target(ws, inbox.answers_dir(ws) / "x.yaml")
    path, written = inbox.write_item(
        ws, day="2026-11-14", kind="traffic-stop", key=["x"], title="t", body="b",
        choices=[{"choice": "wait", "means": "m"}], cluster_id="madeup", pool_id="oak", at=AT)
    assert written and path.parent == inbox.inbox_dir(ws)
    assert not inbox.answers_dir(ws).exists()
    head = yaml.safe_load(path.read_text().split("---\n")[1])
    assert head["answer_file"] == f"inbox/answers/{head['item_id']}.yaml"
    assert inbox.write_item(ws, day="2026-11-14", kind="traffic-stop", key=["x"], title="t2",
                            body="b2", choices=[{"choice": "wait", "means": "m"}],
                            cluster_id="madeup", pool_id="oak", at=AT) == (path, False)


def test_the_tick_writes_the_daily_view_side_by_side(ws):
    fk.write_day(ws, "2026-11-14", errors={"oak": (1e4, 50.0), "elm": (1e4, 5.0),
                                           "pine": (1e4, 5.0)})
    _tick(ws, "2026-11-14")
    text = (ws / "views" / "2026-11-14.md").read_text()
    assert "## Namespace `pine-serving`" in text and "## Namespace `shared-serving`" in text
    shared = text.split("## Namespace `shared-serving`")[1]
    assert "### Pool `oak`" in shared and "### Pool `elm`" in shared
    for pool in fk.POOLS:
        assert f"### Pool `{pool}`" in text
    assert "| errors | < 0.2 % | 0.500% | missed |" in text
    assert "context only" in text


def test_a_day_with_no_verdict_of_record_is_reported_and_skipped(ws):
    # 2026-11-13 has a snapshot and detector outputs but no verdict of
    # record; 2026-11-14 is a normal day after it.
    fk.write_day(ws, "2026-11-13", errors={"oak": (1e4, 50.0)})
    (ws / "snapshots" / "2026-11-13" / "verdict" / "summary.json").unlink()
    fk.write_day(ws, "2026-11-14", errors={"oak": (1e4, 50.0), "elm": (1e4, 5.0),
                                           "pine": (1e4, 5.0)})
    rc, lines = _tick(ws, "2026-11-13", "2026-11-14")
    assert rc == 1
    i = lines.index("2026-11-13:")
    assert lines[i + 1] == ("  no verdict of record (snapshots/2026-11-13/verdict/summary.json), "
                            "so this day is not ticked.")
    assert lines[i + 2].startswith("  problem: no verdict of record")
    assert lines[i + 3] == "2026-11-14:"
    # Nothing was read or written for the skipped day.
    assert not (ws / "signals" / "2026-11-13.json").exists()
    assert not (ws / "snapshots" / "2026-11-13" / "verdict" / "goals.json").exists()
    assert not (ws / "views" / "2026-11-13.md").exists()
    assert "2026-11-13" not in tick.ticked(ws)
    # The other day went on as usual.
    assert "2026-11-14" in tick.ticked(ws)
    assert (ws / "signals" / "2026-11-14.json").is_file()
    assert len(_q(ws).all()) == 1


def test_the_tick_runs_unattended(ws, monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")
    fk.write_day(ws, "2026-11-14", errors={"oak": (1e4, 50.0), "elm": (1e4, 5.0),
                                           "pine": (1e4, 5.0)})
    rc, lines = _tick(ws, "2026-11-14")
    assert rc == 0 and len(_q(ws).all()) == 1
    # The first lines say what waits on you (findings guide design, "Telling
    # you"); the tick's own lines follow, the unattended note first.
    assert lines[0] == "No decision waits on you."
    assert lines[1].startswith("Unattended")



def _old_card(item, kind=None):
    """The card as written before watch-only was added (issue #517)."""
    path = Path(item["path"])
    text = path.read_text()
    old = text.replace('choices: ["one-case", "separate", "watch-only", "say"]',
                       'choices: ["one-case", "separate", "say"]', 1)
    assert old != text
    if kind:
        old = old.replace('kind: "grouping-unsure"', f'kind: "{kind}"', 1)
    path.write_text(old)


def test_watch_only_from_an_answer_file_works_on_an_old_card(ws):
    from ascender.cases import apply as apply_mod
    item, pend = _two_flag_question(ws)
    _old_card(item)
    _answer_file(ws, item, "choice: watch-only\n")
    assert inbox.read_answer(ws, item["item_id"])["choice"] == "watch-only"
    out = apply_mod.apply(ws, out=lambda line: None)
    assert out["left"] == [] and inbox.status(ws, item) == "handled"
    assert _q(ws).all() == [] and group.read_pending(ws) == {}


@pytest.mark.parametrize("kind,choice", [("grouping-unsure", "merge"),
                                         ("merge-offer", "watch-only")])
def test_an_answer_file_choice_the_card_does_not_offer_is_refused(ws, kind, choice):
    item, _ = _two_flag_question(ws)
    _old_card(item, kind=None if kind == "grouping-unsure" else kind)
    _answer_file(ws, item, f"choice: {choice}\n")
    with pytest.raises(inbox.InboxError, match=f"the answer's choice '{choice}' is not one of"):
        inbox.read_answer(ws, item["item_id"])


@pytest.mark.parametrize("labels,want", [
    (["foo", "foo", "foo-2"], ["foo", "foo-2", "foo-2-2"]),
    (["foo-2", "foo", "foo"], ["foo-2", "foo", "foo-3"]),
    (["foo", "foo-2", "foo"], ["foo", "foo-2", "foo-3"]),
    (["foo", "foo"], ["foo", "foo-2"]),
    (["foo", "bar", "foo", "foo"], ["foo", "bar", "foo-2", "foo-3"]),
])
def test_separate_gives_every_flag_its_own_label(labels, want):
    groups = [{"cause_label": label} for label in labels]
    group.distinct_labels(groups)
    assert [g["cause_label"] for g in groups] == want
