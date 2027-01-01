"""The evidence lines (ascender/evidence.py): records made from hand-written,
made-up check files in a temp folder. Pools are `alpha` and `pool-a`; no
file here comes from real data."""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import evidence as ev
from ascender import cli
from ascender.ui import charts

DAY = "2026-11-14"
T0 = ev.day_start(DAY)
H = 3600.0


def _w(start, **kw):
    return dict({"start": start}, **kw)


def _slo_goal(gid="ttft", window="1h", tiers=None):
    tiers = tiers or {"2": {
        "target": "< 4 s", "allowed_share": 0.05, "min_requests": 100,
        "windows_missed": 1, "windows_too_few": 1, "windows_not_read": 1,
        "day": {"requests": 3000, "bad": 90},
        "worst": {"start": "02:00", "burn": 1.42, "share": 0.071, "requests": 1204},
        "windows": [_w("00:00", requests=1204, bad=37, share=0.031, burn=0.62, result="met"),
                    _w("01:00", requests=40, bad=0, result="not known",
                       why="40 requests, fewer than min_requests (100)"),
                    _w("02:00", requests=1204, bad=85, share=0.071, burn=1.42,
                       result="missed"),
                    _w("03:00", result="not known", why="a gap in the data")],
        "result": "missed"}}
    return {"id": gid, "result": "met", "slo": {"window": window, "budget_days": 7,
                                                 "per": "tier", "tiers": tiers}}


def _goals_doc(*goals, swaps=None):
    p = {"goals": list(goals)}
    if swaps:
        p["epp_swaps"] = swaps
    return {"pools": {"alpha": p}}


# --------------------------------------------------------------------------- #
# The SLO check
# --------------------------------------------------------------------------- #


def test_the_slo_record_has_a_point_per_window_and_gaps_are_never_zero():
    (r,) = ev.slo(_goals_doc(_slo_goal()), "alpha", DAY)
    assert r["check"] == "slo" and r["title"] == "ttft, tier 2"
    assert r["key"] == {"goal": "ttft", "tier": "2"} and r["unit"] == "share"
    assert r["span"] == [T0, T0 + 24 * H] and r["axis"] == "day"
    assert r["target"] == {"value": 0.05, "words": "allowed 5.0%"}
    pts = r["lines"][0]["points"]
    assert [(p["start"] - T0, p["end"] - T0) for p in pts] == [
        (0, H), (H, 2 * H), (2 * H, 3 * H), (3 * H, 4 * H)]
    assert [p["state"] for p in pts] == ["met", "too few", "missed", "not known"]
    assert [p["value"] for p in pts] == [0.031, None, 0.071, None]
    assert pts[1]["words"] == "01:00-02:00 UTC: 40 requests, fewer than 100"
    assert "a gap in the data" in pts[3]["words"]
    assert "3.1% of 1,204 requests over the target" in pts[0]["words"]
    assert r["caption"] == "worst 02:00 UTC: 7.1% over, allowed 5.0%"
    # no tiers.json: no busy bands, and a note says why
    assert r["busy"] == [] and r["busy_note"] == "busy periods not known: no tier check that day"


def test_each_tier_has_its_own_target_line():
    tiers = {t: {"allowed_share": a, "windows": [_w("00:00", requests=500, share=a / 2,
                                                    result="met")]}
             for t, a in (("1", 0.01), ("2", 0.05))}
    recs = ev.slo(_goals_doc(_slo_goal(tiers=tiers)), "alpha", DAY)
    assert {r["key"]["tier"]: r["target"]["value"] for r in recs} == {"1": 0.01, "2": 0.05}
    # nothing missed: the closest window is named, against the allowed share
    assert recs[0]["caption"] == "closest 00:00 UTC: 0.5%, allowed 1.0% (one window)"


def test_a_daily_only_goal_has_no_record_and_a_tier_not_known_says_why():
    daily = {"id": "headroom", "result": "met",
             "slo": {"result": "not known", "why": "a ratio figure is made once a day; it has "
                                                   "no windows", "window": "1h"}}
    nk = _slo_goal("errors", tiers={"all": {"result": "not known",
                                            "why": "no series for tier all"}})
    recs = ev.slo(_goals_doc(daily, nk), "alpha", DAY)
    assert [r["title"] for r in recs] == ["errors, the pool"]
    assert recs[0]["lines"] == [] and recs[0]["caption"] == "not known: no series for tier all"


@pytest.mark.parametrize("window,n", [("5m", 288), ("1d", 1)])
def test_other_window_lengths_work_the_same(window, n):
    step = ev._window_s(window)
    rows = [_w(ev.clock(T0 + i * step), requests=200, share=0.01, result="met")
            for i in range(n)]
    (r,) = ev.slo(_goals_doc(_slo_goal(window=window, tiers={
        "2": {"allowed_share": 0.05, "windows": rows}})), "alpha", DAY)
    pts = r["lines"][0]["points"]
    assert len(pts) == n and pts[-1]["end"] == T0 + 24 * H
    svg = charts.evidence_line(r)
    if n == 1:          # one window: a single dot, no line
        assert svg.count('class="ev-dot"') == 1 and "ev-line" not in svg
    else:
        assert svg.count('<polyline class="ev-line"') == 1


def test_no_requests_that_day_is_said_never_a_flat_zero():
    rows = [_w(f"{h:02d}:00", requests=0, bad=0, result="not known",
               why="0 requests, fewer than min_requests (100)") for h in range(24)]
    (r,) = ev.slo(_goals_doc(_slo_goal(tiers={"2": {
        "allowed_share": 0.05, "min_requests": 100, "windows": rows,
        "day": {"requests": 0, "bad": 0}, "windows_not_read": 0}})), "alpha", DAY)
    assert all(p["value"] is None for p in r["lines"][0]["points"])
    assert r["caption"] == "no requests that day"
    svg = charts.evidence_line(r)
    assert "ev-line" not in svg and "ev-dot" not in svg


def test_all_gaps_say_how_many_were_too_few_and_not_read():
    rows = [_w("00:00", requests=3, result="not known", why="few"),
            _w("01:00", result="not known", why="no points")]
    (r,) = ev.slo(_goals_doc(_slo_goal(tiers={"2": {
        "allowed_share": 0.05, "windows": rows, "day": {"requests": 3}}})), "alpha", DAY)
    assert r["caption"] == "no window could be judged: 1 too few, 1 not read"


# --------------------------------------------------------------------------- #
# Busy periods
# --------------------------------------------------------------------------- #


def _tiers_doc(moments=None, **pool):
    p = dict({"result": "clear", "settings": {"slowdown": 1.5}}, **pool)
    if moments is not None:
        p["moments"] = moments
    return {"pools": {"alpha": p}}


def test_busy_spans_join_the_times_to_the_day():
    doc = _tiers_doc([{"start": "02:04:30", "end": "02:05:30"},
                      {"start": "10:00", "end": "10:30"},
                      {"start": "23:50", "end": "00:00"}])     # runs to midnight
    spans, note = ev.busy_spans(doc, "alpha", DAY)
    assert [(s["start"] - T0, s["end"] - T0) for s in spans] == [
        (2 * H + 4 * 60 + 30, 2 * H + 5 * 60 + 30), (10 * H, 10.5 * H), (23 * H + 50 * 60, 24 * H)]
    assert note == "3 busy moments, 41 min"


def test_busy_spans_never_return_nothing_without_a_note():
    assert ev.busy_spans(None, "alpha", DAY) == (
        [], "busy periods not known: no tier check that day")
    assert ev.busy_spans({"pools": {}}, "alpha", DAY)[1].startswith("busy periods not known")
    nk = {"pools": {"alpha": {"result": "not known",
                              "why": "no saturation data: no llm_d_epp_flow_control_pool_"
                                     "saturation stored"}}}
    assert ev.busy_spans(nk, "alpha", DAY) == (
        [], "busy periods not known: no saturation data that day")
    assert ev.busy_spans(_tiers_doc([]), "alpha", DAY) == ([], "no busy moment that day")


def test_the_slo_record_gets_the_busy_bands_of_the_same_day():
    doc = _tiers_doc([{"start": "02:00", "end": "02:20"}])
    (r,) = ev.slo(_goals_doc(_slo_goal()), "alpha", DAY, tiers_doc=doc)
    assert r["busy"] == [{"start": T0 + 2 * H, "end": T0 + 2 * H + 1200}]
    assert r["busy_note"] is None
    assert charts.evidence_line(r).count('class="ev-busy"') == 1


def _busy_doc(*windows, result="found", why=None):
    """verdict/busy.json for alpha: its pressure windows (epoch seconds)."""
    p = {"result": result, "sets": {"pressure": [
        {"id": f"pressure-{i}", "start": a, "end": b} for i, (a, b) in enumerate(windows)],
        "peak": [{"id": "peak-1400", "start": T0 + 14 * H, "end": T0 + 15 * H}]}}
    if why:
        p["why"] = why
    return {"schema": "busy/1", "pools": {"alpha": p}}


def test_busy_bands_come_from_busy_json_when_it_has_the_pool():
    tiers = _tiers_doc([{"start": "02:00", "end": "02:20"}])
    busy = _busy_doc((T0 + 10 * H, T0 + 10.5 * H), (T0 - 600, T0 + 300))   # one from the day before
    spans, note = ev.busy_spans(tiers, "alpha", DAY, busy_doc=busy)
    # busy.json's pressure windows win over the tier moments; the peak hour is not a band
    assert [(s["start"] - T0, s["end"] - T0) for s in spans] == [(0, 300), (10 * H, 10.5 * H)]
    assert note == "2 busy periods, 35 min"
    (r,) = ev.slo(_goals_doc(_slo_goal()), "alpha", DAY, tiers_doc=tiers, busy_doc=busy)
    assert [b["start"] - T0 for b in r["busy"]] == [0, 10 * H] and r["busy_note"] is None


def test_busy_json_not_known_or_empty_says_so_and_never_falls_back():
    tiers = _tiers_doc([{"start": "02:00", "end": "02:20"}])
    nk = _busy_doc(result="not known", why="neither busy measure could be read")
    assert ev.busy_spans(tiers, "alpha", DAY, busy_doc=nk) == (
        [], "busy periods not known: neither busy measure could be read")
    assert ev.busy_spans(tiers, "alpha", DAY, busy_doc=_busy_doc(result="none")) == (
        [], "no busy period that day")


def test_a_day_whose_busy_json_lacks_the_pool_uses_the_tier_moments():
    tiers = _tiers_doc([{"start": "02:00", "end": "02:20"}])
    for busy in (None, {"pools": {}}, {"pools": {"beta": {"result": "none"}}}):
        assert ev.busy_spans(tiers, "alpha", DAY, busy_doc=busy) == (
            [{"start": T0 + 2 * H, "end": T0 + 2 * H + 1200}], "1 busy moment, 20 min")


def test_every_line_of_the_day_reads_the_same_busy_json(tmp_path):
    ws = tmp_path
    _write_shape(ws, DAY, "alpha", {"request_rate_mean": {"parts": {"all": 2.0},
                                                          "hours": [2.0] * 24}})
    busy = _busy_doc((T0 + 14 * H, T0 + 14.5 * H))
    hourly = ev.shape(ws, "alpha", DAY, busy_doc=busy)[0]
    assert hourly["busy"] == [{"start": T0 + 14 * H, "end": T0 + 14.5 * H}]
    (tier,) = ev.tiers(_trace_doc(), "alpha", DAY, busy_doc=busy)
    assert tier["busy"] == [{"start": T0 + 14 * H, "end": T0 + 14.5 * H}]


# --------------------------------------------------------------------------- #
# The traffic shape, across 8 days
# --------------------------------------------------------------------------- #


def _days(n=8):
    return ev._days_before(DAY, n - 1) + [DAY]


def _write_shape(ws, day, pool, values, dims=None, bands=None):
    from ascender import shape
    p = shape.path_for(ws, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": shape.SCHEMA, "pools": {pool: {
        "settings": {"bands": bands or {}}, "values": values,
        "compare": {"dimensions": dims or {}}}}}), encoding="utf-8")


def test_shape_caption_says_when_the_day_before_was_outside_the_other_way():
    row = {"value": 17.0, "outside": True, "outside_day_before": True,
           "direction": "up", "direction_day_before": "down", "fires": False}
    text = ev._shape_caption(row, "per_s", {"low": 9.6, "high": 15.0}, 12.0,
                             "request_rate_peak")
    assert "the day before outside the other way" in text and "outside too" not in text


def test_shape_runs_across_8_days_and_a_missing_day_is_a_gap(tmp_path):
    ws = tmp_path / "ws"
    days = _days()
    for i, d in enumerate(days):
        if i == 2:
            continue                                    # no shape.json that day
        vals = {"request_rate_peak": {"parts": {"all": 10.0 + i}},
                "tier_mix": {"parts": {"0": 0.2 + i / 100}}}
        dims = {}
        if d == DAY:
            dims = {"request_rate_peak": {"parts": {"all": {
                        "value": 17.0, "normal": 12.0, "band": 1.25, "change": 1.42,
                        "outside": True, "outside_day_before": True, "fires": True}}},
                    "tier_mix": {"parts": {"0": {
                        "value": 0.27, "normal": 0.23, "band": 0.1, "change": 0.04,
                        "outside": False, "outside_day_before": False}}}}
        elif i == 6:
            dims = {"request_rate_peak": {"parts": {"all": {"value": 16.0, "outside": True}}}}
        _write_shape(ws, d, "pool-a", vals, dims)
    recs = {r["key"]["dimension"]: r for r in ev.shape(ws, "pool-a", DAY)}
    peak, mix = recs["request_rate_peak"], recs["tier_mix"]
    assert peak["axis"] == "days" and peak["unit"] == "per_s"
    assert peak["span"] == [ev.day_start(days[0]), T0 + 24 * H]
    pts = peak["lines"][0]["points"]
    assert len(pts) == 8
    assert pts[2]["value"] is None and pts[2]["state"] == "not checked"
    assert pts[2]["words"] == f"{days[2]}: not checked"
    assert [p["state"] for p in pts][-2:] == ["outside", "outside"]
    assert peak["baseline"]["value"] == 12.0
    # a ratio band: normal / r to normal x r
    assert peak["band"]["low"] == pytest.approx(12.0 / 1.25)
    assert peak["band"]["high"] == pytest.approx(15.0)
    # a share band: normal +- d
    assert mix["band"]["low"] == pytest.approx(0.13) and mix["band"]["high"] == pytest.approx(0.33)
    assert mix["key"] == {"dimension": "tier_mix", "part": "0"} and mix["title"] == "tier_mix, 0"
    # the day and the day before are marked: a flag needs both outside
    assert [m["at"] for m in peak["marks"]] == [T0 + 12 * H, T0 - 12 * H]
    assert "outside its band" in peak["caption"] and "the day before outside too" in peak["caption"]
    assert peak["busy"] == []                          # across days: no busy bands
    svg = charts.evidence_line(peak)
    assert svg.count('<g class="ev-mark">') == 2 and 'class="ev-band"' in svg
    assert 'class="ev-base"' in svg and svg.count('class="ev-miss"') == 2
    assert svg.count('<polyline class="ev-line"') == 2  # the missing day breaks it


def test_the_aria_label_and_titles_are_escaped():
    r = ev.from_windows("slo", 'a <b>"title"', [(T0, T0 + H, 0.1, "met", "<i>words</i>")],
                        unit="share", caption='<script>"x"</script>')
    svg = charts.evidence_line(r)
    assert 'aria-label="&lt;script&gt;&quot;x&quot;&lt;/script&gt;"' in svg
    assert "<title>a &lt;b&gt;&quot;title&quot;</title>" in svg
    assert "&lt;i&gt;words&lt;/i&gt;" in svg
    assert "<script>" not in svg and "<i>" not in svg and "style=" not in svg


def test_shape_with_no_band_or_no_normal_says_so(tmp_path):
    ws = tmp_path / "ws"
    _write_shape(ws, DAY, "alpha", {"cached_share": {"parts": {"all": 0.4}},
                                    "request_rate_mean": {"parts": {"all": 2.0}}},
                 {"cached_share": {"parts": {"all": {"value": 0.4, "normal": 0.38,
                                                      "band": None, "outside": None}}},
                  "request_rate_mean": {"parts": {"all": {
                      "value": 2.0, "normal_days": 2,
                      "why": "normal needs 4 of the 7 days before; 2 had it"}}}})
    recs = {r["key"]["dimension"]: r for r in ev.shape(ws, "alpha", DAY)}
    assert recs["cached_share"]["band"] is None
    assert recs["cached_share"]["caption"].endswith("no band set")
    rate = recs["request_rate_mean"]
    assert rate["band"] is None and rate["baseline"] is None
    assert rate["caption"].startswith("normal not known: normal needs 4")
    # no shape.json that day: no record at all
    assert ev.shape(ws, "alpha", "2026-11-13") == []


def test_the_hourly_request_rate_is_a_day_line_with_busy_bands(tmp_path):
    ws = tmp_path / "ws"
    hours = [1.0] * 24
    hours[5] = None
    hours[14] = 9.5
    _write_shape(ws, DAY, "alpha", {"request_rate_mean": {"parts": {"all": 1.4},
                                                          "hours": hours}},
                 {"request_rate_mean": {"parts": {"all": {"value": 1.4, "normal": 1.2}}}})
    busy = _tiers_doc([{"start": "14:10", "end": "14:40"}])
    (hourly, _days_rec) = ev.shape(ws, "alpha", DAY, tiers_doc=busy)
    assert hourly["key"]["view"] == "hours" and hourly["axis"] == "day"
    pts = hourly["lines"][0]["points"]
    assert len(pts) == 24 and pts[5]["value"] is None and pts[5]["state"] == "not known"
    assert hourly["caption"] == "busiest hour 14:00 UTC: 9.5/s, normal day mean 1.2/s"
    assert hourly["busy"] == [{"start": T0 + 14 * H + 600, "end": T0 + 14 * H + 2400}]


# --------------------------------------------------------------------------- #
# The tier check
# --------------------------------------------------------------------------- #


def _trace_doc(**over):
    p = {"result": "clear", "settings": {"slowdown": 1.5}, "squeeze_measure": "ttft",
         "calm": {"used": {"measures": {"ttft": {
             "60": {"p95": 0.5, "from": "this day"},
             "40": {"p95": 1.0, "from": "this day"},
             "0": {"not known": "12 calm requests this day (fewer than 100)"}}}}},
         "moments": [{"start": "01:00", "end": "02:00"}],
         "trace": {"measure": "ttft", "length": "1h", "chosen": "set in tiers.yaml",
                   "min_point_requests": 20,
                   "tiers": {"60": {"requests": [100, 100, 5, None] + [0] * 20,
                                    "p95": [0.5, 1.0, None, None] + [None] * 20},
                             "40": {"requests": [50, 50] + [0] * 22,
                                    "p95": [1.1, 2.0] + [None] * 22},
                             "0": {"requests": [30] * 24, "p95": [3.0] * 24}}}}
    p.update(over)
    return {"pools": {"alpha": p}}


def test_the_tier_line_is_the_slowdown_against_the_calm_level():
    (r,) = ev.tiers(_trace_doc(), "alpha", DAY)
    assert r["check"] == "tiers" and r["unit"] == "factor"
    assert r["baseline"] == {"value": 1.0, "words": "its own calm level"}
    assert r["target"] == {"value": 1.5, "words": "squeeze level x1.5"}
    by = {ln["name"]: ln["points"] for ln in r["lines"]}
    assert list(by) == ["tier 60", "tier 40"]         # tier 0: no calm level, no line
    assert [p["value"] for p in by["tier 60"][:4]] == [1.0, 2.0, None, None]
    assert [p["state"] for p in by["tier 60"][:4]] == ["met", "missed", "too few", "not known"]
    assert by["tier 40"][1]["value"] == pytest.approx(2.0)
    assert "p95 1.00 s, calm 0.50 s" in by["tier 60"][1]["words"]     # raw seconds on hover
    assert by["tier 60"][2]["words"] == "02:00-03:00 UTC: 5 requests, fewer than 20"
    assert "tier 0: no line, its calm level is not known (12 calm requests" in r["caption"]
    assert r["caption"].startswith("worst tier 60 at 01:00 UTC: x2.00 its calm level")
    assert r["busy"] == [{"start": T0 + H, "end": T0 + 2 * H}]
    svg = charts.evidence_line(r, width=300, height=56)
    assert svg.count('class="ev-name"') == 2 and ">tier 60</text>" in svg   # told apart by text


def test_an_old_tier_day_with_no_trace_gives_the_redo_caption():
    doc = _trace_doc()
    del doc["pools"]["alpha"]["trace"]
    (r,) = ev.tiers(doc, "alpha", DAY)
    assert r["lines"] == [] and r["busy"]
    assert r["caption"] == (f"no line for this day: it was checked before lines were saved "
                            f"(ascender tiers check --day {DAY} --redo adds it)")
    svg = charts.evidence_line(r)
    assert 'class="ev-busy"' in svg and "ev-line" not in svg


def test_a_tier_day_with_no_requests_says_so():
    doc = _trace_doc()
    doc["pools"]["alpha"]["trace"]["tiers"] = {
        "60": {"requests": [0] * 24, "p95": [None] * 24}}
    (r,) = ev.tiers(doc, "alpha", DAY)
    assert r["caption"] == "no requests that day"


# --------------------------------------------------------------------------- #
# The generic maker: item 5's case
# --------------------------------------------------------------------------- #


def test_from_windows_takes_uneven_windows_with_a_space_between():
    a, b = T0 + 10 * H, T0 + 11 * H
    r = ev.from_windows("busy", "TTFT p95 in busy periods",
                        [(b, b + 7 * 60, 0.09, "missed", "11:00-11:07: 9% over"),
                         (a, a + 20 * 60, 0.02, "met", "10:00-10:20: 2% over")],
                        unit="share", target={"value": 0.05, "words": "allowed 5%"})
    pts = r["lines"][0]["points"]
    assert [(p["start"], p["end"]) for p in pts] == [(a, a + 1200), (b, b + 420)]  # sorted
    assert r["span"] == [a, b + 420]
    assert r["caption"] == "worst 11:00-11:07 UTC: 9.0%, allowed 5%"
    svg = charts.evidence_line(r)
    # the space between the windows breaks the line: two dots, no polyline
    assert svg.count('class="ev-dot"') == 2 and "ev-line" not in svg
    assert svg.count('class="ev-miss"') == 1 and svg.count('class="ev-hit"') == 2


def test_a_value_with_a_gap_state_is_still_a_gap():
    r = ev.from_windows("slo", "x", [(T0, T0 + 60, 0.0, "too few", "0 requests")], unit="share")
    assert r["lines"][0]["points"][0]["value"] is None
    with pytest.raises(ValueError):
        ev.from_windows("slo", "x", [], unit="parsecs")


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _cmd_ws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text(yaml.safe_dump({
        "cluster_id": "madeup",
        "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
        "pools": [{"id": "alpha", "namespace": "alpha-ns", "inference_pool": "alpha-pool"}]}),
        encoding="utf-8")
    p = ws / "snapshots" / DAY / "verdict" / "goals.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(_goals_doc(_slo_goal())), encoding="utf-8")
    (p.parent / "tiers.json").write_text(json.dumps(_trace_doc()), encoding="utf-8")
    return ws


def test_the_command_prints_a_table_and_json(tmp_path, capsys):
    ws = _cmd_ws(tmp_path)
    assert cli.main(["evidence", "--workspace", str(ws), "--day", DAY, "--pool", "alpha",
                     "--check", "slo"]) == 0
    out = capsys.readouterr().out
    assert f"Evidence for alpha on {DAY} (slo):" in out
    assert "slo: ttft, tier 2" in out and "allowed 5.0%" in out
    assert "busy: 01:00-02:00 UTC" in out
    row = next(x for x in out.splitlines() if "02:00-03:00 UTC" in x and "missed" in x)
    assert "7.1%" in row
    assert "worst 02:00 UTC: 7.1% over, allowed 5.0%" in out
    assert cli.main(["evidence", "--workspace", str(ws), "--day", DAY, "--pool", "alpha",
                     "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [r["check"] for r in doc["records"]] == ["slo", "tiers"]
    assert doc["records"][0]["lines"][0]["points"][1]["value"] is None
    assert doc["problems"] == []


def test_the_command_stops_on_an_unknown_pool_or_day(tmp_path, capsys):
    ws = _cmd_ws(tmp_path)
    assert cli.main(["evidence", "--workspace", str(ws), "--day", DAY, "--pool", "nope"]) == 1
    assert "is not a pool in cluster.yaml" in capsys.readouterr().out
    assert cli.main(["evidence", "--workspace", str(ws), "--day", "2026-11-01",
                     "--pool", "alpha"]) == 1
    assert "has no stored verdict" in capsys.readouterr().out


def test_a_broken_file_is_a_problem_not_a_crash(tmp_path):
    ws = _cmd_ws(tmp_path)
    (ws / "snapshots" / DAY / "verdict" / "tiers.json").write_text("{not json")
    recs, problems = ev.for_day(ws, "alpha", DAY)
    assert [r["check"] for r in recs] == ["slo"]
    assert problems and "tiers.json cannot be read" in problems[0]
    assert recs[0]["busy_note"] == "busy periods not known: no tier check that day"


def test_for_day_reads_the_days_busy_json(tmp_path):
    ws = _cmd_ws(tmp_path)
    p = ws / "snapshots" / DAY / "verdict" / "busy.json"
    p.write_text(json.dumps(_busy_doc((T0 + 3 * H, T0 + 3 * H + 900))), encoding="utf-8")
    recs, problems = ev.for_day(ws, "alpha", DAY, "slo")
    assert problems == [] and recs[0]["busy"] == [{"start": T0 + 3 * H, "end": T0 + 3 * H + 900}]
    p.write_text("{not json", encoding="utf-8")
    recs, problems = ev.for_day(ws, "alpha", DAY, "slo")
    assert any("busy.json cannot be read" in x for x in problems) and recs
