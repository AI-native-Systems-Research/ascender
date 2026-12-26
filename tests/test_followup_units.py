"""Follow-up: a goal's target written in another unit before and after the
change (`< 2 s`, then `< 2000 ms`). Each day's value is stored in its
target's unit, so the before and after medians must be put in one unit
before they are compared. Made-up temp workspaces only."""
from __future__ import annotations

import json

import pytest

from ascender import goals
from ascender.cases import followup

SHIPPED, DUE = "2026-11-08", "2026-11-15"
BEFORE = [f"2026-11-0{i}" for i in range(1, 8)]
AFTER = [f"2026-11-{i:02d}" for i in range(9, 16)]


def _day(ws, day, value, target, unit, gid="ttft-p95"):
    p = goals.path_for(ws, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    row = {"id": gid, "target": target, "value": value,
           "result": "met" if followup._meets(value, target) else "missed"}
    if unit is not None:
        row["unit"] = unit
    p.write_text(json.dumps({"snapshot_id": day, "pools": {"oak": {"goals": [row]}}}))


def _write(ws, before, after):
    for d in BEFORE:
        _day(ws, d, *before)
    for d in AFTER:
        _day(ws, d, *after)


GAIN = {"goal": "ttft-p95", "change": "-10%", "holds_if": "-5%"}


@pytest.mark.parametrize("before, after", [
    ((1200.0, "< 2000 ms", "ms"), (1.8, "< 2 s", "s")),
    ((1.2, "< 2 s", "s"), (1800.0, "< 2000 ms", "ms")),
    ((1200.0, "< 2000 ms", None), (1.8, "< 2 s", None)),   # an older goals.json
])
def test_a_slower_ttft_is_not_a_gain_when_the_target_changed_unit(tmp_path, before, after):
    _write(tmp_path, before, after)
    cmp = followup.compare(tmp_path, "oak", "ttft-p95", SHIPPED, DUE)
    assert cmp["rel_change"] == pytest.approx(0.5)
    held, _why = followup.gain_result(cmp, GAIN)
    assert held is False
    assert followup.side_result(cmp)[0] == "worse"


def test_the_medians_are_in_the_unit_of_the_days_after(tmp_path):
    _write(tmp_path, (1500.0, "< 2000 ms", "ms"), (1.2, "< 2 s", "s"))
    cmp = followup.compare(tmp_path, "oak", "ttft-p95", SHIPPED, DUE)
    assert cmp["before"]["median"] == pytest.approx(1.5)
    assert cmp["after"]["median"] == pytest.approx(1.2)
    assert cmp["target"] == "< 2 s"
    assert followup.gain_result(cmp, GAIN)[0] is True


def test_a_share_in_percent_and_as_a_fraction_are_compared(tmp_path):
    _write(tmp_path, (0.4, "< 1 %", "%"), (0.002, "< 0.01", ""))
    cmp = followup.compare(tmp_path, "oak", "ttft-p95", SHIPPED, DUE)
    assert cmp["before"]["median"] == pytest.approx(0.004)
    assert cmp["rel_change"] == pytest.approx(-0.5)


def test_a_day_whose_unit_cant_be_put_in_the_other_is_left_out(tmp_path):
    _write(tmp_path, (0.4, "< 1 %", "%"), (1.8, "< 2 s", "s"))
    cmp = followup.compare(tmp_path, "oak", "ttft-p95", SHIPPED, DUE)
    assert cmp["before"]["median"] is None and cmp["before"]["missing"] == BEFORE
    assert cmp["change"] is None and "before the change" in cmp["why"]


def test_the_prediction_check_measures_in_one_unit_too(tmp_path):
    from ascender.sim import prediction
    _write(tmp_path, (1200.0, "< 2000 ms", "ms"), (1.8, "< 2 s", "s"))
    pred = {"pool_id": "oak", "goals": [{"id": "ttft-p95", "unit": "s",
                                        "difference_share": {"value": -0.1}}]}
    [m] = prediction.measure(tmp_path, pred, BEFORE, AFTER)
    assert m["measured"]["before"] == pytest.approx(1.2)
    assert m["measured"]["rel_change"] == pytest.approx(0.5)
    assert m["agrees"] == "the other way"
