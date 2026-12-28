"""Findings with no goal, and waste flags when waste is not on (#494): the
two reasons, their endings, and the waste-off and no-key paths. Made-up
pools under tmp_path."""
from __future__ import annotations

import pytest
import yaml

import phase3_fakes as fk
from ascender import inbox, objective_change, tick, unattended
from ascender.cases import apply as apply_mod, exits, group, main_goal, no_goal, no_goal_answers, store

DAY, DAY2 = "2026-11-14", "2026-11-15"
AT = "2026-11-23T10:00:00Z"
#: A rule that serves only cost (rules/generic/library.yaml).
COST_RULE = "kv-utilization-cv"
#: A rule that serves only telemetry: a monitoring gap.
SEEN_RULE = "prom-reachable"
#: A rule that serves only latency.
LATENCY_RULE = "e2e-latency-under-10s-fraction"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _objective(ws, **waste):
    """objective.yaml, confirmed, with each named pool's waste state."""
    p = ws / "objective.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["status"] = "confirmed"
    for pool, state in waste.items():
        doc["pools"][pool]["waste"] = ({"state": state, "by": "Avery", "at": "2026-11-01"}
                                       if state else None)
        if not state:
            del doc["pools"][pool]["waste"]
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


def _tick(ws, *days, mode="agent"):
    return tick.run(ws, snapshots=list(days), group_mode=mode, at=AT, out=lambda s: None)


def _waiting(ws, pool="oak"):
    return sorted(fp for fp, p in group.read_pending(ws).items()
                  if p["signal"]["pool_id"] == pool)


def _items(ws, kind):
    return [i for i in inbox.walk(ws) if i.get("kind") == kind]


def _group(pool, fps, **kw):
    return {"schema": group.GROUPING_SCHEMA, "grouped_by": "test agent", "groups": [dict(
        {"pool": pool, "title": "Made-up problem", "cause_label": "made-up", "goal": None,
         "signals": list(fps), "reason": "one cause"}, **kw)]}


# --------------------------------------------------------------------------- #
# group.validate: the default text is refused; two reasons
# --------------------------------------------------------------------------- #


def test_validate_refuses_the_default_text_and_a_missing_reason(ws):
    _objective(ws, oak="on")
    fk.write_day(ws, DAY, rules={"oak": [(SEEN_RULE, "warn")]})
    _tick(ws, DAY)
    fps = _waiting(ws)
    errs = group.validate(ws, _group("oak", fps, goal_why=no_goal.DEFAULT_WHY))
    assert any("is not a reason" in e for e in errs)
    assert any(".no_goal:" in e for e in errs)
    errs = group.validate(ws, _group("oak", fps, goal_why="it can't be seen",
                                     no_goal="because"))
    assert any(".no_goal:" in e for e in errs)


@pytest.mark.parametrize("reason", no_goal.REASONS)
def test_validate_takes_either_reason(ws, reason):
    _objective(ws, oak="on")
    fk.write_day(ws, DAY, rules={"oak": [(SEEN_RULE, "warn")]})
    _tick(ws, DAY)
    doc = _group("oak", _waiting(ws), goal_why="it can't be seen", no_goal=reason)
    assert group.validate(ws, doc) == []


def test_hides_names_goals_of_the_pool_and_only_for_a_monitoring_gap(ws):
    _objective(ws, oak="on")
    fk.write_day(ws, DAY, rules={"oak": [(SEEN_RULE, "warn")]})
    _tick(ws, DAY)
    fps = _waiting(ws)
    ok = _group("oak", fps, goal_why="x", no_goal="monitoring-gap", hides=["ttft-p95"])
    assert group.validate(ws, ok) == []
    bad = _group("oak", fps, goal_why="x", no_goal="monitoring-gap", hides=["nope"])
    assert any("'nope' is not a goal" in e for e in group.validate(ws, bad))
    bad = _group("oak", fps, goal_why="x", no_goal="no-effect", hides=["ttft-p95"])
    assert any("only a monitoring-gap" in e for e in group.validate(ws, bad))


def test_a_flag_that_links_a_goal_needs_no_reason(ws):
    fk.write_day(ws, DAY, rules={"oak": [(LATENCY_RULE, "warn")]})
    _tick(ws, DAY)
    assert group.validate(ws, _group("oak", _waiting(ws))) == []


def test_growth_needs_no_reason():
    ctx = main_goal.Context.__new__(main_goal.Context)
    ctx.goals, ctx._serves = {}, {}
    sig = {"source": "shape", "pool_id": "oak", "value": 9.0, "normal": 3.0,
           "key": {"source": "shape", "dimension": "request_rate", "part": "all"}}
    from ascender.sim import growth
    sig["key"]["dimension"] = sig["dimension"] = sorted(growth.RATE_DIMENSIONS)[0]
    assert not no_goal.needs_reason([sig], "oak", ctx, {"oak": None})
    assert no_goal.needs_reason([dict(sig, value=1.0)], "oak", ctx, {"oak": None})


# --------------------------------------------------------------------------- #
# The draft gives each flag its reason; the tick's own grouping passes
# --------------------------------------------------------------------------- #


def test_the_draft_reads_the_reason_from_the_flags_links(ws):
    _objective(ws, oak="on")
    fk.write_day(ws, DAY, rules={"oak": [(SEEN_RULE, "warn"), (COST_RULE, "warn")]},
                 headroom={"oak": fk.headroom_doc(dark=["HL-009-made-up"])})
    _tick(ws, DAY)
    by_what = {g["cause_label"]: g for g in group.draft(ws)["groups"]}
    assert by_what[SEEN_RULE]["no_goal"] == "monitoring-gap"
    assert by_what["hl-009-made-up"]["no_goal"] == "monitoring-gap"
    assert by_what[COST_RULE]["no_goal"] is None
    assert by_what[COST_RULE]["goal_why"] == "about waste, a goal of pool oak"
    assert all(g["goal_why"] != no_goal.DEFAULT_WHY for g in by_what.values())
    assert group.validate(ws, group.draft(ws)) == []


def test_a_flag_that_touches_no_goal_opens_with_one_no_effect_question(ws):
    _objective(ws, oak="on")
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    doc["pools"]["oak"]["goals"] = [g for g in doc["pools"]["oak"]["goals"]
                                    if g["id"] == "errors"]
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    fk.write_day(ws, DAY, rules={"oak": [(LATENCY_RULE, "warn")]})
    _tick(ws, DAY, mode="auto")
    [case] = store.LocalWorkQueue(ws).all()
    assert case["goal"]["goal_id"] is None and case["goal"]["no_goal"] == "no-effect"
    [item] = _items(ws, "no-effect")
    assert item["case_id"] == case["case_id"]
    assert [c for c in item["choices"]] == ["goal", "add-goal", "close"]
    _tick(ws, DAY, mode="auto")
    assert len(_items(ws, "no-effect")) == 1


def _no_effect_case(ws):
    _objective(ws, oak="on")
    fk.write_day(ws, DAY, rules={"oak": [(SEEN_RULE, "warn")]})
    _tick(ws, DAY)
    group.apply(ws, _group("oak", _waiting(ws), goal_why="nothing is touched",
                           no_goal="no-effect"), at=AT)
    [case] = store.LocalWorkQueue(ws).all()
    [item] = _items(ws, "no-effect")
    return case, item


def test_answering_the_no_effect_question_with_a_goal_names_it(ws):
    case, item = _no_effect_case(ws)
    res = apply_mod.answer(ws, item["item_id"], choice="goal", value="ttft-p95",
                           who="Avery", source="chat")
    c = store.LocalWorkQueue(ws).get(case["case_id"])
    assert c["goal"]["goal_id"] == "ttft-p95" and c["goal"]["step"] == "owner"
    assert "ttft-p95" in res["result"]


def test_answering_the_no_effect_question_with_close_closes_it(ws):
    case, item = _no_effect_case(ws)
    apply_mod.answer(ws, item["item_id"], choice="close", who="Avery", source="chat")
    c = store.LocalWorkQueue(ws).get(case["case_id"])
    assert c["status"] == "closed" and c["closed"]["as"] == "nothing-to-do"


def test_add_goal_is_recorded_and_says_the_next_steps(ws):
    case, item = _no_effect_case(ws)
    res = apply_mod.answer(ws, item["item_id"], choice="add-goal", who="Avery", source="chat")
    assert "ascender objective change draft" in res["result"]
    assert store.LocalWorkQueue(ws).get(case["case_id"])["status"] == "open"


# --------------------------------------------------------------------------- #
# A monitoring gap: "fix the monitoring", and no simulation
# --------------------------------------------------------------------------- #


def test_a_monitoring_gap_starts_no_simulation_and_names_the_goals_it_hides(ws, monkeypatch):
    _objective(ws, oak="on")
    fk.write_day(ws, DAY, rules={"oak": [(SEEN_RULE, "warn")]})
    _tick(ws, DAY)
    group.apply(ws, _group("oak", _waiting(ws), goal_why="the metric is not scraped",
                           no_goal="monitoring-gap", hides=["ttft-p95"]), at=AT)
    [case] = store.LocalWorkQueue(ws).all()
    assert case["goal"]["no_goal"] == "monitoring-gap"
    assert case["goal"]["hides"] == ["ttft-p95"]
    assert not _items(ws, "no-effect")
    words = no_goal.ending_words(case["goal"])
    assert "fix the monitoring" in words and "ttft-p95" in words
    md = (ws / "cases" / case["case_id"] / "grouping.md").read_text()
    assert "Ending: a monitoring gap: fix the monitoring" in md
    monkeypatch.setattr(exits, "_study", lambda ws, case: ws)       # no study needed here
    monkeypatch.setattr(exits, "_measured", lambda *a, **k: None)
    problems, _ = exits.simulator_problems(ws, case, 1, tools=None, measured=None)
    assert any("is a monitoring gap: fix the monitoring first (it hides the goals ttft-p95)"
               in p for p in problems)


def test_a_finding_with_a_goal_has_no_gap_problem(ws):
    case = {"case_id": "c", "goal": {"goal_id": "ttft-p95", "no_goal": "monitoring-gap"}}
    assert no_goal.simulator_problem(case) is None


# --------------------------------------------------------------------------- #
# Waste flags: waste off, and no waste key
# --------------------------------------------------------------------------- #


def test_with_waste_off_a_waste_only_flag_opens_nothing(ws):
    _objective(ws, oak="off")
    # An open headroom entry under its limit's target: about waste, no goal missed.
    fk.write_day(ws, DAY, rules={"oak": [(COST_RULE, "warn"), (LATENCY_RULE, "warn")]},
                 headroom={"oak": fk.headroom_doc(hl002=2.0)})
    _tick(ws, DAY, mode="auto")
    cases = store.LocalWorkQueue(ws).all()
    assert [c["cause_label"] for c in cases] == [LATENCY_RULE]
    assert _waiting(ws) == [] and not _items(ws, no_goal.WASTE_KIND)
    doc = (ws / "signals" / f"{DAY}.json").read_text()
    assert COST_RULE in doc            # recorded in the day's flags, like a watch-only one


def test_turning_waste_off_drops_the_waste_flags_that_wait(ws):
    _objective(ws, oak=None)
    fk.write_day(ws, DAY, rules={"oak": [(COST_RULE, "warn")]})
    _tick(ws, DAY)
    assert len(_waiting(ws)) == 1
    _objective(ws, oak="off")
    fk.write_day(ws, DAY2, rules={"oak": []})
    _tick(ws, DAY2)
    assert _waiting(ws) == []


def test_with_no_waste_key_one_question_per_pool_and_the_flags_wait(ws):
    _objective(ws, oak=None, elm=None)
    fk.write_day(ws, DAY, rules={"oak": [(COST_RULE, "warn"), ("decode-kv-imbalance", "warn")],
                                 "elm": [(COST_RULE, "warn")]},
                 headroom={"oak": fk.headroom_doc(hl002=2.0)})
    _tick(ws, DAY)
    fk.write_day(ws, DAY2, rules={"oak": [(COST_RULE, "warn"), ("gpu-util-spread-dcgm", "warn")]})
    _tick(ws, DAY2)
    items = _items(ws, no_goal.WASTE_KIND)
    assert sorted(i["pool_id"] for i in items) == ["elm", "oak"]
    oak = next(i for i in items if i["pool_id"] == "oak")
    text = inbox.item_text(oak)
    assert "Is waste a goal for pool oak?" in text and COST_RULE in text
    assert len(_waiting(ws)) == 4
    assert not [g for g in group.draft(ws)["groups"] if g["pool"] == "oak"]
    errs = group.validate(ws, _group("oak", _waiting(ws), goal_why="x", no_goal="no-effect"))
    assert any("waits for the pool's waste question" in e and oak["item_id"] in e
               for e in errs)
    assert not store.LocalWorkQueue(ws).all()


def test_the_waste_answer_drafts_an_objective_change_and_the_key_ends_the_question(ws):
    _objective(ws, oak=None)
    fk.write_day(ws, DAY, rules={"oak": [(COST_RULE, "warn")]})
    _tick(ws, DAY)
    [item] = _items(ws, no_goal.WASTE_KIND)
    res = apply_mod.answer(ws, item["item_id"], choice="yes", who="Avery", source="chat")
    assert "drafted objective change" in res["result"]
    assert "waste" not in yaml.safe_load((ws / "objective.yaml").read_text())["pools"]["oak"]
    [dr] = objective_change.status(ws)
    proposed = yaml.safe_load((ws / dr["folder"] / "objective.yaml").read_text())
    assert proposed["pools"]["oak"]["waste"]["state"] == "on"
    # The owner's yes on the change sets the key; the next tick ends the question.
    _objective(ws, oak="on")
    fk.write_day(ws, DAY2, rules={"oak": [(COST_RULE, "warn")]})
    item2 = inbox.find_item(ws, item["item_id"])
    _tick(ws, DAY2)
    assert inbox.status(ws, item2) == "handled"
    assert not [i for i in _items(ws, no_goal.WASTE_KIND) if i["state"] == "open"]
    assert [g["signals"] for g in group.draft(ws)["groups"]] == [_waiting(ws)]


def test_a_service_goal_from_the_same_rule_is_not_waste_only(ws):
    _objective(ws, oak=None)
    fk.write_day(ws, DAY, rules={"oak": [("vllm-prefix-cache-hit-rate", "warn")]})
    _tick(ws, DAY)
    assert not _items(ws, no_goal.WASTE_KIND)
    assert group.validate(ws, _group("oak", _waiting(ws))) == []


# --------------------------------------------------------------------------- #
# no_goal_answers: what each answer refuses
# --------------------------------------------------------------------------- #


def test_a_no_effect_answer_refuses_a_missing_or_unknown_goal_and_choice(ws):
    case, item = _no_effect_case(ws)
    with pytest.raises(no_goal_answers.NoGoalError, match="name the goal in `value:`"):
        no_goal_answers.answer(ws, item, {"choice": "goal", "who": "Avery"})
    with pytest.raises(no_goal_answers.NoGoalError, match="is not a goal of pool oak"):
        no_goal_answers.answer(ws, item, {"choice": "goal", "value": "no-such-goal",
                                          "who": "Avery"})
    with pytest.raises(no_goal_answers.NoGoalError, match="is not one of"):
        no_goal_answers.answer(ws, item, {"choice": "maybe", "who": "Avery"})
    assert store.LocalWorkQueue(ws).get(case["case_id"])["status"] == "open"


def test_a_waste_answer_refuses_a_bad_choice_a_bad_file_and_an_unknown_pool(ws):
    item = {"kind": no_goal.WASTE_KIND, "pool_id": "oak", "item_id": "made-up"}
    with pytest.raises(no_goal_answers.NoGoalError, match="yes, no"):
        no_goal_answers.answer(ws, item, {"choice": "maybe", "who": "Avery"})
    with pytest.raises(no_goal_answers.NoGoalError, match="is not in"):
        no_goal_answers.answer(ws, dict(item, pool_id="no-such-pool"),
                               {"choice": "yes", "who": "Avery"})
    (ws / "objective.yaml").write_text("pools: [unclosed\n")
    with pytest.raises(no_goal_answers.NoGoalError, match="can't be read"):
        no_goal_answers.answer(ws, item, {"choice": "yes", "who": "Avery"})
    assert not objective_change.status(ws)


def test_a_waste_answer_drafts_nothing_when_the_pool_has_a_key(ws):
    _objective(ws, oak="off")
    item = {"kind": no_goal.WASTE_KIND, "pool_id": "oak", "item_id": "made-up"}
    res = no_goal_answers.answer(ws, item, {"choice": "yes", "who": "Avery"})
    assert res == "nothing drafted: pool oak has a waste key already"
    assert not objective_change.status(ws)


def test_an_answer_to_another_kind_of_question_is_refused(ws):
    with pytest.raises(no_goal_answers.NoGoalError, match="not a question"):
        no_goal_answers.answer(ws, {"kind": "made-up"}, {"choice": "yes"})
