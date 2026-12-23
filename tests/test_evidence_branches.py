"""The evidence lines (ascender/evidence.py): the paths the main tests do not
reach. How the page finds a flag's line (for_flag), the command's refusals,
and the lines that say "not known" instead of drawing a value. All files
are made up in a temp folder; the pool is `alpha`."""
from __future__ import annotations

import pytest

from ascender import cli
from ascender import evidence as ev
from test_evidence import (DAY, T0, H, _busy_doc, _cmd_ws, _goals_doc, _slo_goal,
                           _trace_doc, _w, _write_shape)


# --------------------------------------------------------------------------- #
# for_flag: the line a flag's key points at
# --------------------------------------------------------------------------- #


def _flag_ws(tmp_path):
    ws = _cmd_ws(tmp_path)                    # goals.json and tiers.json for DAY
    _write_shape(ws, DAY, "alpha",
                 {"request_rate_mean": {"parts": {"all": 2.0}, "hours": [2.0] * 24},
                  "tier_mix": {"parts": {"0": 0.3}}},
                 {"request_rate_mean": {"parts": {"all": {"value": 2.0, "normal": 2.0}}},
                  "tier_mix": {"parts": {"0": {"value": 0.3, "normal": 0.2, "band": 0.05,
                                               "outside": True}}}})
    return ws


def test_a_flag_finds_its_slo_line_by_goal_and_tier(tmp_path):
    ws = _flag_ws(tmp_path)
    flag = {"source": "slo", "pool_id": "alpha", "key": {"goal": "ttft", "tier": "2"}}
    rec, problems = ev.for_flag(ws, flag, DAY)
    assert problems == [] and rec["check"] == "slo"
    assert rec["key"] == {"goal": "ttft", "tier": "2"}
    # another tier of the same goal has no line: nothing, not the wrong one
    rec, problems = ev.for_flag(ws, dict(flag, key={"goal": "ttft", "tier": "9"}), DAY)
    assert rec is None and problems == []


def test_a_shape_flag_skips_the_hourly_line_of_the_same_number(tmp_path):
    ws = _flag_ws(tmp_path)
    flag = {"source": "shape", "pool_id": "alpha",
            "key": {"dimension": "request_rate_mean", "part": "all"}}
    rec, _ = ev.for_flag(ws, flag, DAY)
    # the hours view has the same dimension and part, but the flag is about the days
    assert rec["key"] == {"dimension": "request_rate_mean", "part": "all"}
    assert rec["axis"] == "days"
    rec, _ = ev.for_flag(ws, dict(flag, key={"dimension": "tier_mix", "part": "0"}), DAY)
    assert rec["key"] == {"dimension": "tier_mix", "part": "0"}


def test_a_tier_flag_gets_the_pools_tier_line_and_the_pool_can_come_from_the_key(tmp_path):
    ws = _flag_ws(tmp_path)
    rec, _ = ev.for_flag(ws, {"key": {"source": "tiers", "pool": "alpha"}}, DAY)
    assert rec["check"] == "tiers" and rec["key"]["pool"] == "alpha"


def test_a_flag_with_no_check_or_no_pool_has_no_line_and_reads_nothing(tmp_path):
    ws = tmp_path / "nothing-here"
    for flag in ({"source": "busy", "pool_id": "alpha"}, {"source": "slo"}, {}):
        assert ev.for_flag(ws, flag, DAY) == (None, [])


def test_a_flag_whose_day_cannot_be_read_says_why(tmp_path):
    ws = _flag_ws(tmp_path)
    (ws / "snapshots" / DAY / "verdict" / "goals.json").write_text("{not json")
    rec, problems = ev.for_flag(ws, {"source": "slo", "pool_id": "alpha",
                                     "key": {"goal": "ttft", "tier": "2"}}, DAY)
    assert rec is None
    assert len(problems) == 1 and "goals.json cannot be read" in problems[0]


def test_flags_of_one_pool_day_and_check_read_the_files_once(tmp_path):
    ws = _flag_ws(tmp_path)
    cache: dict = {}
    flag = {"source": "slo", "pool_id": "alpha", "key": {"goal": "ttft", "tier": "2"}}
    first, _ = ev.for_flag(ws, flag, DAY, cache)
    assert list(cache) == [("alpha", DAY, "slo")]
    # the file is gone: a second flag of the same pool, day and check still
    # gets the line, so it came from the cache
    (ws / "snapshots" / DAY / "verdict" / "goals.json").unlink()
    again, problems = ev.for_flag(ws, flag, DAY, cache)
    assert again == first and problems == []
    assert ev.for_flag(ws, flag, DAY)[0] is None     # no cache: read again, and gone


# --------------------------------------------------------------------------- #
# for_day
# --------------------------------------------------------------------------- #


def test_for_day_refuses_an_unknown_check(tmp_path):
    with pytest.raises(ValueError, match="check 'busy': one of slo, shape, tiers"):
        ev.for_day(tmp_path, "alpha", DAY, "busy")


def test_a_shape_that_cannot_be_drawn_is_a_problem_and_the_rest_still_comes(tmp_path,
                                                                             monkeypatch):
    ws = _cmd_ws(tmp_path)

    def broken(*_a, **_k):
        raise TypeError("a part is a list")
    monkeypatch.setattr(ev, "shape", broken)
    recs, problems = ev.for_day(ws, "alpha", DAY)
    assert [r["check"] for r in recs] == ["slo", "tiers"]
    assert problems == [f"{DAY}: the traffic shape lines cannot be made: a part is a list"]


def test_a_check_file_that_is_not_a_mapping_is_a_problem(tmp_path):
    ws = _cmd_ws(tmp_path)
    (ws / "snapshots" / DAY / "verdict" / "goals.json").write_text("[1, 2]")
    recs, problems = ev.for_day(ws, "alpha", DAY, "slo")
    assert recs == [] and problems == [f"{DAY}: goals.json is not a mapping"]


# --------------------------------------------------------------------------- #
# The command's refusals
# --------------------------------------------------------------------------- #


def _run(*args):
    return cli.main(["evidence", *args])


def test_the_command_with_no_workspace_stops_before_reading_anything(monkeypatch, capsys):
    from detectors.core import facts

    def none(*_a, **_k):
        raise facts.FactsError("no workspace: set ASCENDER_WORKSPACE")
    monkeypatch.setattr(facts, "find_workspace", none)
    assert _run("--day", DAY, "--pool", "alpha") == 2
    assert "no workspace" in capsys.readouterr().err


def test_the_command_stops_on_a_day_that_is_not_a_day(tmp_path, capsys):
    ws = _cmd_ws(tmp_path)
    assert _run("--workspace", str(ws), "--day", "yesterday", "--pool", "alpha") == 1
    assert capsys.readouterr().out.strip() == (
        "STOPPED: --day 'yesterday' is not a day like 2026-11-14")


def test_the_command_stops_when_cluster_yaml_cannot_be_read(tmp_path, capsys):
    ws = _cmd_ws(tmp_path)
    (ws / "cluster.yaml").unlink()
    assert _run("--workspace", str(ws), "--day", DAY, "--pool", "alpha") == 1
    assert capsys.readouterr().out.startswith("STOPPED: cluster.yaml cannot be read:")


def test_the_command_prints_problems_and_says_when_there_is_no_line(tmp_path, capsys):
    ws = _cmd_ws(tmp_path)
    verdict = ws / "snapshots" / DAY / "verdict"
    (verdict / "goals.json").write_text("{not json")
    (verdict / "tiers.json").unlink()
    assert _run("--workspace", str(ws), "--day", DAY, "--pool", "alpha") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"Evidence for alpha on {DAY}:"
    assert out[1].startswith(f"  problem: {DAY}: goals.json cannot be read")
    assert out[2] == "  no line: no SLO, shape or tier check result with windows that day"


# --------------------------------------------------------------------------- #
# The SLO and tier lines that cannot be drawn
# --------------------------------------------------------------------------- #


def test_an_slo_window_length_that_cannot_be_read_is_said_not_drawn():
    (r,) = ev.slo(_goals_doc(_slo_goal(window="soon")), "alpha", DAY)
    assert r["lines"] == []
    assert r["caption"] == "not known: the window length 'soon' cannot be read"


def test_an_slo_window_that_is_not_a_mapping_is_skipped():
    tiers = {"2": {"allowed_share": 0.05,
                   "windows": ["junk", _w("01:00", requests=500, share=0.01, result="met")]}}
    (r,) = ev.slo(_goals_doc(_slo_goal(tiers=tiers)), "alpha", DAY)
    pts = r["lines"][0]["points"]
    assert [p["start"] - T0 for p in pts] == [H]


def test_a_tier_check_with_no_result_for_the_pool_has_no_record():
    assert ev.tiers({"pools": {"beta": {}}}, "alpha", DAY) == []


def test_a_tier_trace_that_says_why_has_no_line():
    doc = _trace_doc(trace={"why": "no p95 stored"})
    (r,) = ev.tiers(doc, "alpha", DAY)
    assert r["lines"] == [] and r["caption"] == "no line: no p95 stored"


def test_a_tier_trace_window_length_that_cannot_be_read_has_no_line():
    doc = _trace_doc()
    doc["pools"]["alpha"]["trace"]["length"] = "a while"
    (r,) = ev.tiers(doc, "alpha", DAY)
    assert r["lines"] == []
    assert r["caption"] == "no line: the window length 'a while' cannot be read"


def test_a_tier_trace_with_no_tiers_says_no_tier_had_requests():
    doc = _trace_doc()
    doc["pools"]["alpha"]["trace"]["tiers"] = {}
    (r,) = ev.tiers(doc, "alpha", DAY)
    assert r["lines"] == []
    assert r["caption"] == "no tier had requests on this measure that day"


def test_a_tier_line_with_no_window_judged_counts_too_few_and_not_read():
    doc = _trace_doc()
    doc["pools"]["alpha"]["trace"]["tiers"] = {
        "60": {"requests": [5, 5, None], "p95": [None, None, None]}}
    (r,) = ev.tiers(doc, "alpha", DAY)
    assert [p["value"] for p in r["lines"][0]["points"]] == [None, None, None]
    assert r["caption"] == "no window could be judged: 2 too few, 1 not read"


# --------------------------------------------------------------------------- #
# Busy periods from busy.json
# --------------------------------------------------------------------------- #


def test_busy_json_windows_that_are_not_spans_of_the_day_are_left_out():
    busy = _busy_doc((T0 - 2 * H, T0 - H),            # all the day before
                     (T0 + 3 * H, T0 + 3 * H),        # no length
                     (T0 + 25 * H, T0 + 26 * H))      # the day after
    busy["pools"]["alpha"]["sets"]["pressure"] += ["junk", {"start": "02:00", "end": 5}]
    # result "found" but nothing in the day: said, never a bare empty list
    assert ev.busy_spans(None, "alpha", DAY, busy_doc=busy) == ([], "no busy period that day")


def test_busy_json_none_with_only_some_steps_read_says_so():
    busy = _busy_doc(result="none")
    busy["pools"]["alpha"]["steps"] = {"read": 10}
    spans, note = ev.busy_spans(None, "alpha", DAY, busy_doc=busy)
    assert spans == [] and note.startswith("no busy period in the 10 of the day's")
    assert "today" not in note


# --------------------------------------------------------------------------- #
# The traffic shape: days that are not known
# --------------------------------------------------------------------------- #


def _peak_dims(**row):
    return {"request_rate_peak": {"parts": {"all": dict({"value": 10.0, "normal": 10.0},
                                                        **row)}}}


def test_a_shape_day_that_cannot_be_read_is_not_known_and_says_why(tmp_path):
    ws = tmp_path / "ws"
    _write_shape(ws, DAY, "alpha", {"request_rate_peak": {"parts": {"all": 10.0}}},
                 _peak_dims(band=1.5))
    from ascender import shape
    before = ev._days_before(DAY, 1)[0]
    bad = shape.path_for(ws, before)
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{not json")
    (r,) = ev.shape(ws, "alpha", DAY)
    p = r["lines"][0]["points"][-2]
    assert p["value"] is None and p["state"] == "not known"
    assert p["words"].startswith(f"{before}: not known: shape.json cannot be read")


def test_a_shape_number_not_read_or_with_no_value_is_not_known(tmp_path):
    ws = tmp_path / "ws"
    _write_shape(ws, DAY, "alpha", {"request_rate_peak": {"parts": {"all": 10.0}}},
                 _peak_dims(band=1.5))
    days = ev._days_before(DAY, 7)
    _write_shape(ws, days[0], "alpha", {"request_rate_peak": {"why": "no series stored"}})
    _write_shape(ws, days[1], "alpha",
                 {"request_rate_peak": {"parts": {}, "not_known": {"all": "a gap"}}})
    _write_shape(ws, days[2], "alpha", {"request_rate_peak": {"parts": {}}})
    (r,) = ev.shape(ws, "alpha", DAY)
    pts = r["lines"][0]["points"]
    assert [p["state"] for p in pts[:3]] == ["not known"] * 3
    assert [p["words"] for p in pts[:3]] == [
        f"{days[0]}: not known: no series stored",
        f"{days[1]}: not known: a gap",
        f"{days[2]}: not known: no value for it"]


def test_shape_takes_days_already_read_and_skips_rows_that_are_not_mappings(tmp_path):
    days = {DAY: {"pools": {"alpha": {
        "values": {"request_rate_peak": {"parts": {"all": 10.0}}},
        "compare": {"dimensions": {"request_rate_peak": {"parts": {"all": {
            "value": 10.0, "normal": 10.0, "band": 0}, "x": "junk"}},
            "tier_mix": "junk"}}}}}}
    # docs given: nothing is read from the (empty) workspace
    (r,) = ev.shape(tmp_path / "empty", "alpha", DAY, docs=days)
    assert r["key"] == {"dimension": "request_rate_peak", "part": "all"}
    # a ratio band of 0 is no band, not a band from 0 to infinity
    assert r["band"] is None and r["caption"].endswith("no band set")


def test_a_new_tier_is_judged_against_its_new_share_in_the_caption(tmp_path):
    ws = tmp_path / "ws"
    _write_shape(ws, DAY, "alpha", {"tier_mix": {"parts": {"0": 0.9, "9": 0.1}}},
                 {"new_tier": {"parts": {"9": {"value": 0.1, "normal": 0.0,
                                               "new_share": 0.01, "outside": True}}}})
    (r,) = ev.shape(ws, "alpha", DAY)
    assert r["key"] == {"dimension": "new_tier", "part": "9"} and r["band"] is None
    assert r["caption"] == ("the day 10.0%, normal 0.0%; new when over 1.0% while normal "
                            "is not: new")


def test_an_hourly_rate_with_no_hour_read_or_no_request_says_so(tmp_path):
    ws = tmp_path / "ws"
    _write_shape(ws, DAY, "alpha", {"request_rate_mean": {"parts": {"all": 0.0},
                                                          "hours": [None] * 24}})
    assert ev.shape(ws, "alpha", DAY)[0]["caption"] == "no hour could be read"
    _write_shape(ws, DAY, "alpha", {"request_rate_mean": {"parts": {"all": 0.0},
                                                          "hours": [0.0] * 24}})
    assert ev.shape(ws, "alpha", DAY)[0]["caption"] == "no requests that day"


def test_an_hourly_rate_of_zero_with_an_hour_not_read_is_not_no_requests(tmp_path):
    ws = tmp_path / "ws"
    hours = [0.0] * 24
    hours[14] = None
    _write_shape(ws, DAY, "alpha", {"request_rate_mean": {"parts": {"all": 0.0},
                                                          "hours": hours}})
    assert ev.shape(ws, "alpha", DAY)[0]["caption"] == (
        "no requests in the hours read; 1 of 24 hours could not be read")


# --------------------------------------------------------------------------- #
# Small helpers and the generic maker
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("hhmm", ["aa:bb", "24:00", "12:60", "12:00:60", "", None, "1:2:3:4"])
def test_a_time_that_is_not_a_time_is_none(hhmm):
    assert ev.at(DAY, hhmm) is None


def test_values_in_each_unit_and_a_gap_is_not_known():
    assert ev.fmt(None, "share") == "not known"
    assert ev.fmt(2.5, "seconds") == "2.50 s"
    assert ev.fmt(1234.0, "tokens") == "1,234 tokens"
    assert ev.fmt(3.0, "bananas") == "3"


def test_a_value_with_a_met_state_but_no_number_is_not_known():
    r = ev.from_windows("slo", "x", [(T0, T0 + H, "high", "met", "")], unit="share")
    assert r["lines"][0]["points"][0]["state"] == "not known"


def test_a_line_with_nothing_missed_names_its_highest_window():
    r = ev.from_windows("shape", "x", [(T0, T0 + 86400, 2.0, "inside", ""),
                                       (T0 + 86400, T0 + 2 * 86400, 3.0, "inside", "")],
                        unit="factor", axis="days")
    assert r["caption"] == f"highest {ev._date_of(T0 + 86400)}: x3.00"


def test_an_axis_that_is_not_day_or_days_is_refused():
    with pytest.raises(ValueError, match="axis 'weeks': day or days"):
        ev.from_windows("slo", "x", [], unit="share", axis="weeks")


def test_the_text_table_prints_a_busy_note_when_there_is_no_busy_band():
    r = ev.from_windows("slo", "x", [(T0, T0 + H, 0.01, "met", "fine")], unit="share",
                        busy_note="busy periods not known: no tier check that day")
    out = ev.text([r])
    assert out[1] == "  busy periods not known: no tier check that day"

