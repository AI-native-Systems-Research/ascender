"""The floor and toolbox helpers on their own (ascender/survey.py).

tests/test_survey.py runs the floor and each check on a made-up workspace.
These tests call the small parts directly: how cells of one hour are added
up and read, the field paths a fact cites, which facts are kept, the hours
and days a check is asked for, what the commands print, and why the floor
is due again. Made-up names and numbers only; nothing reads the cluster.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from ascender import survey

INF = math.inf


def look(kind: str, q: float = 0.5) -> survey.Look:
    return survey.Look(metric="m", folder="m", kind=kind, chosen="asked", q=q)


# --------------------------------------------------------------------------- #
# Cells of one hour: merge, value, total
# --------------------------------------------------------------------------- #


def test_merge_adds_a_gauge_as_sum_and_count_and_skips_missing_cells():
    assert survey.merge("gauge", [(2.0, 1), None, (6.0, 3)]) == (8.0, 4)
    assert survey.merge("counter", [1.0, None, 2.5]) == 3.5
    assert survey.merge("gauge", [None, None]) is None


def test_value_of_a_gauge_is_its_mean_and_none_with_no_samples():
    assert survey.value(look("gauge"), [(2.0, 1), (6.0, 3)]) == 2.0
    assert survey.value(look("gauge"), [(0.0, 0)]) is None
    assert survey.value(look("gauge"), [None]) is None


def test_value_of_a_histogram_and_a_counter():
    cells = [{1.0: 2.0, INF: 4.0}, {1.0: 2.0, INF: 4.0}]
    assert survey.value(look("histogram", q=0.5), cells) == 1.0
    assert survey.value(look("counter"), [2.0, 4.0]) == 3.0


def test_total_counts_requests_and_has_none_for_a_gauge():
    assert survey.total("histogram", [{1.0: 1.0, INF: 3.0}, {1.0: 2.0, INF: 5.0}]) == 8.0
    assert survey.total("counter", [1, 2]) == 3.0
    assert isinstance(survey.total("counter", [1, 2]), float)
    assert survey.total("gauge", [(1.0, 1)]) is None
    assert survey.total("counter", [None]) is None


def test_ratio_and_off():
    assert survey.ratio(None, 1.0) is None
    assert survey.ratio(1.0, 0) is None
    assert survey.ratio(3.0, 2.0) == 1.5
    assert survey.off(None) is None
    assert survey.off(1.25) == "higher"
    assert survey.off(0.8) == "lower"
    assert survey.off(1.1) is None


# --------------------------------------------------------------------------- #
# The field a fact cites
# --------------------------------------------------------------------------- #


def test_a_field_that_goes_past_a_value_or_picks_badly_is_not_there():
    doc = {"s": {"n": 3, "rows": [{"pod": "a", "v": 1}, {"pod": "", "v": 0}],
                 "map": {"x": 1}}}
    with pytest.raises(KeyError):
        survey._at(doc, "s.n.more")              # a number has no keys
    with pytest.raises(KeyError):
        survey._at(doc, "s.rows[pod]")           # no `=`, not a pick of pod ""
    with pytest.raises(KeyError):
        survey._at(doc, "s.map[pod=a]")          # a pick on a mapping
    with pytest.raises(KeyError):
        survey._at(doc, "s.rows[pod=b]")         # no item holds the value


def test_a_field_may_end_at_the_picked_item():
    doc = {"rows": [{"pod": "a", "v": 1}, {"pod": "b", "v": 2}]}
    assert survey._at(doc, "rows[pod=b]") == {"pod": "b", "v": 2}


def test_dig_reads_a_dotted_key_and_has_none_for_a_missing_one():
    item = {"metadata": {"name": "p"}}
    assert survey._dig(item, "metadata.name") == "p"
    assert survey._dig(item, "metadata.uid") is None


# --------------------------------------------------------------------------- #
# Which facts are kept
# --------------------------------------------------------------------------- #


def test_facts_whose_field_or_file_is_missing_or_wrong_are_left_out(tmp_path):
    held = tmp_path / "held.txt"
    held.write_text("the count was 7\n", encoding="utf-8")
    gone = str(tmp_path / "gone.json")
    sec = survey.Section("s")
    sec.data = {"n": 3}
    sec.fact("right", 3, at="n")
    sec.fact("wrong value", 4, at="n")
    sec.fact("no field", 3, at="nothing")
    sec.fact("in the file", 7, str(held), "x")
    sec.fact("not in the file", 8, str(held), "x")
    sec.fact("no file", 1, gone, "x")
    sec.fact("no file again", 2, gone, "x")
    doc: dict[str, Any] = {"s": sec.out()}
    survey._check_facts(doc, "checks/1-x.json", tmp_path)
    kept = [f["what"] for f in doc["s"]["facts"]]
    assert kept == ["right", "in the file"]
    assert doc["s"]["facts"][0]["file"] == "checks/1-x.json"
    why = {f["what"]: f["why"] for f in doc["not_cited"]}
    assert why == {"wrong value": "the value is not at that field",
                   "no field": "the field is not in the file",
                   "not in the file": "the file does not hold the value",
                   "no file": "the file is not there",
                   "no file again": "the file is not there"}
    assert all(f["section"] == "s" for f in doc["not_cited"])


# --------------------------------------------------------------------------- #
# The hours and days a check is asked for
# --------------------------------------------------------------------------- #


def test_parse_hours_reads_ranges_lists_and_single_hours():
    assert survey.parse_hours(None) == []
    assert survey.parse_hours("") == []
    assert survey.parse_hours("3") == [3]
    assert survey.parse_hours("7-9") == [7, 8]
    assert survey.parse_hours("0-2, 22 - 24,1") == [0, 1, 22, 23]


@pytest.mark.parametrize("text, why", [
    ("seven", "use like 7-12"), ("7-", "use like 7-12"), ("1-2-3", "use like 7-12"),
    ("9-7", "the start before the end"), ("7-7", "the start before the end"),
    ("0-25", "from 0 to 24"), ("24", "from 0 to 24")])
def test_parse_hours_refuses_hours_it_cannot_read(text, why):
    with pytest.raises(survey.SurveyError, match=why):
        survey.parse_hours(text)


class _Saved:
    saved = ["2026-11-10", "2026-11-11"]


def test_days_ok_wants_a_saved_day_in_yyyy_mm_dd():
    assert survey._days_ok(_Saved(), ["2026-11-11"], "--day") == ["2026-11-11"]
    with pytest.raises(survey.SurveyError, match=r"--day '11/10/2026': use YYYY-MM-DD"):
        survey._days_ok(_Saved(), ["11/10/2026"], "--day")
    with pytest.raises(survey.SurveyError,
                       match="--against-day 2026-11-12: no saved snapshot for that day"):
        survey._days_ok(_Saved(), ["2026-11-12"], "--against-day")


def test_next_number_follows_the_highest_numbered_check(tmp_path):
    assert survey._next_number(tmp_path) == 1
    for name in ("1-router.json", "3-compare.json", "notes.json", "9-x.txt"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    assert survey._next_number(tmp_path) == 4


def test_names_splits_commas_and_drops_blanks_and_repeats():
    assert survey._names(None) == []
    assert survey._names(["b, a", "a,,c ", " "]) == ["a", "b", "c"]


# --------------------------------------------------------------------------- #
# What the commands print
# --------------------------------------------------------------------------- #


def test_facts_lines_name_facts_unknowns_and_facts_left_out():
    doc = {"onset": {"facts": [{"what": "started", "value": "06:00"}],
                     "not_known": [{"what": "hours", "why": "no goal"}]},
           "not_cited": [{"what": "x"}, {"what": "y"}]}
    assert survey.facts_lines(doc, ["onset", "spread"]) == [
        "onset: 1 facts", "  - started: 06:00", "  - not known: hours (no goal)",
        "spread: 0 facts",
        "2 facts left out: their file does not hold them (see not_cited)"]


def test_measure_lines_say_none_and_list_the_notes():
    assert survey.measure_lines({}) == []
    assert survey.measure_lines({"measure": None, "measure_notes": ["not saved"]}) == [
        "measure: none", "  - note: not saved"]
    assert survey.measure_lines({"measure": {"metric": "m", "chosen": "asked"}}) == [
        "measure: m (asked)"]


# --------------------------------------------------------------------------- #
# Why the floor is due again
# --------------------------------------------------------------------------- #

CASE_ID = "oak-20261112-made-up"


def _case() -> dict[str, Any]:
    return {"case_id": CASE_ID, "status": "open", "stage": "plan",
            "signals": [{"days": ["2026-11-12"]}],
            "studies": [{"slug": "s1", "path": "studies/s1"}]}


def _floor(ws: Path, doc: Any) -> bytes:
    p = survey.floor_path(ws, CASE_ID)
    p.parent.mkdir(parents=True)
    raw = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    p.write_bytes(raw)
    return raw


def test_a_floor_json_that_cannot_be_read_is_due_again(tmp_path):
    _floor(tmp_path, b"{not json")
    assert "can't be read" in survey.floor_due(tmp_path, _case())


def test_a_floor_json_that_is_not_an_object_is_due_again(tmp_path):
    _floor(tmp_path, [1, 2])
    assert "other flag days" in survey.floor_due(tmp_path, _case())


@pytest.mark.parametrize("cited", [None, "", "/made-up/elsewhere"])
def test_a_floor_with_no_or_a_broken_workspace_is_due_again(tmp_path, cited):
    _floor(tmp_path, {"flag_days": ["2026-11-12"], "workspace": cited})
    assert "has moved" in survey.floor_due(tmp_path, _case())


def test_a_workspace_path_that_cannot_be_resolved_is_not_this_one(tmp_path, monkeypatch):
    real = Path.resolve

    def resolve(self, *a, **kw):
        if str(self) == "/made-up/unreadable":
            raise OSError("made-up resolve failure")
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "resolve", resolve)
    assert survey._same_place("/made-up/unreadable", tmp_path) is False
    assert survey._same_place(str(tmp_path), tmp_path) is True


def test_a_study_copy_that_is_a_folder_is_no_copy(tmp_path):
    _floor(tmp_path, {"flag_days": ["2026-11-12"], "workspace": str(tmp_path)})
    (tmp_path / "studies" / "s1" / survey.FLOOR_FILE).mkdir(parents=True)
    assert "the study s1 has no copy" in survey.floor_due(tmp_path, _case())


def test_a_floor_that_matches_with_its_copies_is_not_due(tmp_path):
    raw = _floor(tmp_path, {"flag_days": ["2026-11-12"], "workspace": str(tmp_path)})
    copy = tmp_path / "studies" / "s1" / survey.FLOOR_FILE
    copy.parent.mkdir(parents=True)
    copy.write_bytes(raw)
    assert survey.floor_due(tmp_path, _case()) is None
    assert survey.floor_due(tmp_path, dict(_case(), status="closed")) is None
