"""Follow-up for waste (#491): a plan's gain_check may name a waste entry.
Its values come from verdict/waste.json on the days the result is
`measured`, lower is better, and the pool's service goals are still checked
as side effects. Made-up temp workspaces only."""
from __future__ import annotations

import json

import pytest

from ascender import goals, waste
from ascender.cases import followup

SHIPPED, DUE = "2026-11-08", "2026-11-15"
BEFORE = [f"2026-11-0{i}" for i in range(1, 8)]
AFTER = [f"2026-11-{i:02d}" for i in range(9, 16)]
GAIN = {"goal": "waste", "entry": "HL-002", "change": "-50%", "holds_if": "-25%"}


def _waste_day(ws, day, figures, *, entry="HL-002", result=waste.MEASURED, **row):
    p = waste.path_for(ws, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    r = {"waste": "on", "id": "waste", "result": result, **row}
    if result == waste.MEASURED:
        r.setdefault("entries", [{"entry_id": entry, "figures": {
            u: {"value": v, "tier": "modeled"} for u, v in figures.items()}}])
    p.write_text(json.dumps({"schema": waste.SCHEMA, "snapshot_id": day,
                             "pools": {"oak": r}}))


def _goal_day(ws, day, value):
    p = goals.path_for(ws, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    row = {"id": "ttft-p95", "target": "< 2 s", "unit": "s", "value": value,
           "result": "met" if value < 2 else "missed"}
    p.write_text(json.dumps({"snapshot_id": day, "pools": {"oak": {"goals": [row]}}}))


def _case(gc=GAIN):
    return {"case_id": "c1", "pool_id": "oak", "plan": {"fields": {"gain_check": gc}},
            "predicted_gain": "one server fewer"}


def test_a_gain_check_on_waste_names_its_entry_and_a_lower_figure():
    assert followup.check_fields({"goal": "waste", "entry": "HL-002", "change": "-50%"}) == []
    assert any("entry" in e for e in followup.check_fields(
        {"goal": "waste", "change": "-50%"}))
    assert any("negative" in e for e in followup.check_fields(
        {"goal": "waste", "entry": "HL-002", "change": "+10%"}))
    assert any("only for the goal waste" in e for e in followup.check_fields(
        {"goal": "ttft-p95", "entry": "HL-002", "change": "-10%"}))
    gc = followup.gain_check_of(_case({"goal": "waste", "entry": "HL-002",
                                       "unit": "effective_pods", "change": "-2"}))
    assert gc == {"goal": "waste", "change": "-2", "holds_if": "-1", "entry": "HL-002",
                  "unit": "effective_pods"}
    assert followup.gain_label(gc) == "waste HL-002"


def test_the_waste_figures_are_read_from_the_waste_check_and_lower_is_a_gain(tmp_path):
    for d in BEFORE:
        _waste_day(tmp_path, d, {"effective_pods": 2.0})
    for d in AFTER:
        _waste_day(tmp_path, d, {"effective_pods": 0.8})
    cmp = followup.compare(tmp_path, "oak", "waste", SHIPPED, DUE, entry="HL-002")
    assert cmp["before"]["median"] == 2.0 and cmp["after"]["median"] == 0.8
    assert cmp["rel_change"] == pytest.approx(-0.6) and cmp["target"] is None
    held, why = followup.gain_result(cmp, GAIN)
    assert held is True and "waste HL-002 moved -60.0%" in why


def test_more_waste_after_the_change_did_not_hold(tmp_path):
    for d in BEFORE:
        _waste_day(tmp_path, d, {"effective_pods": 2.0})
    for d in AFTER:
        _waste_day(tmp_path, d, {"effective_pods": 2.4})
    cmp = followup.compare(tmp_path, "oak", "waste", SHIPPED, DUE, entry="HL-002")
    assert followup.gain_result(cmp, GAIN)[0] is False


def test_a_day_the_entry_was_not_measured_has_no_value(tmp_path):
    for d in BEFORE:
        _waste_day(tmp_path, d, {"effective_pods": 2.0})
    _waste_day(tmp_path, AFTER[0], {}, result=waste.NOT_KNOWN,
               why="the headroom tool has no output for this pool that day")
    _waste_day(tmp_path, AFTER[1], {"effective_pods": 0.0}, data_trust="degraded")
    _waste_day(tmp_path, AFTER[2], {}, entries=[],
               held_back=[{"entry_id": "HL-002", "why": "too few samples"}])
    _waste_day(tmp_path, AFTER[3], {"effective_pods": 1.0}, entry="HL-009")
    for d in AFTER[4:]:
        _waste_day(tmp_path, d, {"effective_pods": 1.0})
    cmp = followup.compare(tmp_path, "oak", "waste", SHIPPED, DUE, entry="HL-002")
    assert cmp["after"]["missing"] == AFTER[:4]
    assert cmp["after"]["days"] == AFTER[4:] and cmp["after"]["median"] == 1.0


def test_no_waste_check_after_the_change_is_not_known(tmp_path):
    for d in BEFORE:
        _waste_day(tmp_path, d, {"effective_pods": 2.0})
    cmp = followup.compare(tmp_path, "oak", "waste", SHIPPED, DUE, entry="HL-002")
    held, why = followup.gain_result(cmp, GAIN)
    assert held is None
    assert why == "no stored value of waste entry HL-002 on pool oak after the change"


def test_an_entry_with_two_figures_needs_a_unit(tmp_path):
    for d in BEFORE:
        _waste_day(tmp_path, d, {"tokens/day": 900.0, "requests/day": 30.0})
    for d in AFTER:
        _waste_day(tmp_path, d, {"tokens/day": 300.0, "requests/day": 10.0})
    cmp = followup.compare(tmp_path, "oak", "waste", SHIPPED, DUE, entry="HL-002")
    assert cmp["change"] is None
    assert "more than one figure (requests/day, tokens/day)" in cmp["why"]
    assert "gain_check.unit" in cmp["why"]
    cmp = followup.compare(tmp_path, "oak", "waste", SHIPPED, DUE, entry="HL-002",
                           unit="tokens/day")
    assert cmp["before"]["median"] == 900.0 and cmp["after"]["median"] == 300.0


def test_the_service_goals_are_still_side_effects_of_a_waste_gain(tmp_path):
    for d in BEFORE:
        _waste_day(tmp_path, d, {"effective_pods": 2.0})
        _goal_day(tmp_path, d, 1.2)
    for d in AFTER:
        _waste_day(tmp_path, d, {"effective_pods": 1.0})
        _goal_day(tmp_path, d, 1.9)
    m = followup.measure(tmp_path, _case(), SHIPPED, DUE)
    assert m["gain"]["held"] is True
    assert m["gain"]["measure"]["entry"] == "HL-002"
    assert [(x["goal"], x["result"]) for x in m["side_effects"]] == [("ttft-p95", "worse")]
    assert m["outcome"] == "not-held"
    for d in AFTER:
        _goal_day(tmp_path, d, 1.25)
    m = followup.measure(tmp_path, _case(), SHIPPED, DUE)
    assert [(x["goal"], x["result"]) for x in m["side_effects"]] == [("ttft-p95", "ok")]
    assert m["outcome"] == "held"
