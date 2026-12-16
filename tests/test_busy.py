"""Busy periods (ascender/busy.py) on made-up series: pool oak, one EPP.

Each made-up day is calm (saturation 0.2) except where a test makes it busy.
No real names, no real data, no network.
"""
from __future__ import annotations

import json
import random

import pytest
import yaml

from ascender import busy, busy_cli, tiers as tm, windows as wr
from ascender import tick as tickmod

import tier_fakes as tf

DAY = tf.DAY
H = 3600
HOLD = {"shape": "linear", "domain": "value", "minCeiling": 0.75, "maxCeiling": 1.0}


def hm(text: str) -> int:
    h, m = text.split(":")
    return int(h) * H + int(m) * 60


def write_day(ws, day=DAY, *, busy_spans=(), level=0.9, calm=0.2, sat=True,
              waiting=None, requests=None, config="off", tiers_hist=False):
    """busy_spans: [(start s, end s)] where saturation is `level`. waiting:
    [(start s, end s)] with 3 requests waiting for capacity (else 0).
    requests: f(t) -> requests per step (default 2)."""
    tf.write_cluster(ws)
    tf.write_verdict(ws, day, [tf.EPP])
    if config == "hold":
        tf.write_config(ws, day, {tf.EPP: tf.epp_config(holdback=HOLD)})
    elif config == "off":
        tf.write_config(ws, day, {tf.EPP: tf.epp_config(on=False)})

    def in_any(t, spans):
        return any(a <= t < b for a, b in spans)
    if sat:
        tf.write_series(ws, day, tm.SAT, [
            tf.gauge(day, tf.epp_labels(stage="effective", inference_pool="oak-pool"),
                     lambda t: level if in_any(t, busy_spans) else calm),
            tf.gauge(day, tf.epp_labels(stage="decode", inference_pool="oak-pool"),
                     lambda t: (level if in_any(t, busy_spans) else calm) / 2)])
    if waiting is not None:
        lab = {"namespace": tf.NS, "pod": "oak-decode-0", "reason": "capacity"}
        other = dict(lab, reason="deferred")
        tf.write_series(ws, day, busy.WAITING, [
            tf.gauge(day, lab, lambda t: 3.0 if in_any(t, waiting) else 0.0),
            tf.gauge(day, other, lambda t: 9.0)])
    req = requests or (lambda t: 2.0)
    rows = [tf.counter(day, tf.epp_labels(priority=p), req) for p in ("60", "40")]
    tf.write_series(ws, day, tm.REQUESTS, rows)
    if tiers_hist:
        hist = []
        for p in ("60", "40"):
            hist += tf.histogram(day, tf.epp_labels(priority=p, streaming="true"), (1.0, 4.0),
                                 lambda t: {1.0: 20.0, 4.0: 20.0, tf.INF: 20.0})
        tf.write_series(ws, day, tm.TTFT + "_bucket", hist)


@pytest.fixture
def ws(tmp_path):
    return tmp_path / "ws"


def pool(doc):
    return doc["pools"][tf.POOL]


# --------------------------------------------------------------------------- #
# Runs of steps
# --------------------------------------------------------------------------- #


def test_find_runs_joins_drops_and_adds_the_tail():
    marks = [False] * 40
    for i in list(range(2, 12)) + list(range(14, 20)) + [30, 31]:
        marks[i] = True
    runs, dropped = busy.find_runs(marks, join=2, min_steps=4, tail=2)
    assert [(r.start, r.end, r.last) for r in runs] == [(2, 22, 19)]
    assert dropped == 1                       # 30-31 is too short
    # a tail that runs past the end is clipped to the day
    runs, _ = busy.find_runs([False, True, True], join=0, tail=5)
    assert [(r.start, r.end) for r in runs] == [(1, 3)]
    # unread steps (None) are never busy
    runs, _ = busy.find_runs([None, True, None, True], join=0)
    assert [(r.start, r.end) for r in runs] == [(1, 2), (3, 4)]


def test_find_runs_merges_runs_that_overlap_after_the_tail():
    marks = [False] * 30
    for i in (2, 3, 4, 5, 9, 10, 11, 12):
        marks[i] = True
    runs, _ = busy.find_runs(marks, join=2, min_steps=1, tail=5)
    assert [(r.start, r.end) for r in runs] == [(2, 18)]


def _old_moments(sat, cut):
    """The tier check's run finding as it was before find_runs."""
    runs = []
    for i in [i for i, v in enumerate(sat) if v is not None and v >= cut - 1e-12]:
        if runs and i - runs[-1][-1] <= 2:
            runs[-1].append(i)
        else:
            runs.append([i])
    return [(r[0], r[-1] + 1, max(r, key=lambda i: (sat[i], -i))) for r in runs]


def test_the_tier_check_moments_are_the_same_with_find_runs():
    rng = random.Random(7)
    for _ in range(50):
        sat = [rng.choice([None, 0.2, 0.8, 0.9, 0.95]) for _ in range(200)]
        marks = [v is not None and v >= 0.75 - 1e-12 for v in sat]
        runs, _ = busy.find_runs(marks, join=1)
        got = [(r.start, r.end, max((i for i in range(r.start, r.end) if marks[i]),
                                    key=lambda i: (sat[i], -i))) for r in runs]
        assert got == _old_moments(sat, 0.75)


# --------------------------------------------------------------------------- #
# Pressure windows
# --------------------------------------------------------------------------- #


def test_a_20_minute_run_above_the_edge_is_one_window_with_its_tail(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    p = pool(busy.find_day(ws, DAY))
    assert p["result"] == "found"
    [w] = p["sets"]["pressure"]
    assert (w["start_text"], w["end_text"], w["id"]) == ("10:00", "10:21", "pressure-1000")
    assert w["end"] - w["start"] == 21 * 60 and w["steps"] == 42
    assert w["why"] == ["saturation"] and w["peak"] == 0.9 and w["peak_at"] == "10:00"
    assert w["stages"] == {"decode": 0.45}
    assert p["edge"] == {"saturation": 0.75, "from": "no holdback: the tier check's default"}
    assert p["steps"]["pressure"] == 40 and p["steps"]["read"] == busy.STEPS


def test_two_runs_a_minute_apart_are_one_window(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:10")), (hm("10:11"), hm("10:20"))])
    [w] = pool(busy.find_day(ws, DAY))["sets"]["pressure"]
    assert (w["start_text"], w["end_text"]) == ("10:00", "10:21")


def test_a_3_minute_run_is_dropped_and_counted(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:03")), (hm("15:00"), hm("15:10"))])
    p = pool(busy.find_day(ws, DAY))
    assert [w["id"] for w in p["sets"]["pressure"]] == ["pressure-1500"]
    assert p["dropped_short"] == 1


def test_never_busy_is_none_and_busy_all_day_is_all_day(ws, tmp_path):
    write_day(ws)
    p = pool(busy.find_day(ws, DAY))
    assert p["result"] == "none" and p["sets"]["pressure"] == []
    assert busy.lines(busy.find_day(ws, DAY))[0].startswith("oak: no busy period today")
    other = tmp_path / "ws2"
    write_day(other, busy_spans=[(0, 86400)])
    q = pool(busy.find_day(other, DAY))
    assert q["result"] == "all day" and "busy most of the day" in q["note"]
    assert len(q["sets"]["pressure"]) == 1


def test_a_run_into_midnight_ends_at_the_day_and_says_it_continues(ws):
    write_day(ws, busy_spans=[(hm("23:50"), 86400)])
    [w] = pool(busy.find_day(ws, DAY))["sets"]["pressure"]
    assert (w["start_text"], w["end_text"]) == ("23:50", "24:00")
    assert w["end"] == wr.day_start(DAY) + 86400          # the tail is clipped to the day
    assert w["continues"] == "next day"


def test_the_auto_edge_is_the_lowest_ceiling_of_the_tiers_judged(ws, tmp_path):
    # the made-up holdback gives tier 40 a ceiling of 0.875 and tier 60 0.9375
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))], level=0.85, config="hold",
              tiers_hist=True)
    p = pool(busy.find_day(ws, DAY))
    assert p["edge"]["saturation"] == 0.875 and "tier 40" in p["edge"]["from"]
    assert p["result"] == "none"                          # 0.85 is under that edge
    other = tmp_path / "ws2"
    write_day(other, busy_spans=[(hm("10:00"), hm("10:20"))], level=0.85, config="off")
    q = pool(busy.find_day(other, DAY))
    assert q["edge"]["saturation"] == 0.75 and q["result"] == "found"


def test_the_edge_from_windows_yaml_and_a_moved_edge_is_said(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))], level=0.65)
    first, _ = busy.run(ws, DAY)
    assert pool(first)["result"] == "none"
    (ws / "windows.yaml").write_text(yaml.safe_dump(
        {"busy": {"pools": {tf.POOL: {"pressure": {"saturation_edge": 0.6}}}}}))
    nxt = "2026-11-15"
    write_day(ws, nxt, busy_spans=[(hm("10:00"), hm("10:20"))], level=0.65)
    p = pool(busy.find_day(ws, nxt))
    assert p["edge"]["saturation"] == 0.6 and p["edge"]["from"] == "set in windows.yaml"
    assert p["edge"]["changed"]["from"] == 0.75 and p["edge"]["changed"]["to"] == 0.6
    assert p["result"] == "found"
    # windows.yaml changed: the stored day is looked at again
    again, ran = busy.run(ws, DAY)
    assert ran and pool(again)["result"] == "found"


def test_capacity_waiting_alone_finds_windows_and_neither_signal_is_not_known(ws, tmp_path):
    write_day(ws, sat=False, waiting=[(hm("09:00"), hm("09:30"))])
    p = pool(busy.find_day(ws, DAY))
    assert p["signals"]["saturation"] == {"not known": f"no {busy.SAT} stored"}
    assert p["signals"]["capacity_waiting"] == "read"
    [w] = p["sets"]["pressure"]
    assert w["why"] == ["capacity waiting"] and (w["start_text"], w["end_text"]) == \
        ("09:00", "09:31")
    assert "capacity waiting alone" in p["notes"][0]
    assert p["busiest_1pct"] == {"not known": f"no {busy.SAT} stored"}
    other = tmp_path / "ws2"
    write_day(other, sat=False)
    q = pool(busy.find_day(other, DAY))
    assert q["result"] == "not known" and "neither busy measure" in q["why"]
    assert q["sets"]["pressure"] == []


def test_capacity_waiting_can_be_turned_off(ws):
    write_day(ws, sat=False, waiting=[(hm("09:00"), hm("09:30"))])
    (ws / "windows.yaml").write_text("busy:\n  defaults:\n    pressure: {capacity_waiting: false}\n")
    p = pool(busy.find_day(ws, DAY))
    assert p["signals"]["capacity_waiting"] == "off in windows.yaml"
    assert p["result"] == "not known"


def test_the_peak_window_is_the_busiest_hour_of_requests(ws):
    write_day(ws, requests=lambda t: 10.0 if hm("14:10") <= t < hm("15:10") else 1.0)
    p = pool(busy.find_day(ws, DAY))
    [w] = p["sets"]["peak"]
    assert (w["id"], w["start_text"], w["end_text"]) == ("peak-1410", "14:10", "15:10")
    assert w["requests"] == 2 * 120 * 10.0 and p["peak_result"] == "found"
    (ws / "windows.yaml").write_text("busy:\n  defaults:\n    peak: {on: off}\n")
    q = pool(busy.find_day(ws, DAY))
    assert q["peak_result"] == "off" and q["sets"]["peak"] == []


def test_the_busiest_1pct_is_worked_out_like_the_rule_pack_asks_it(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:30"))])
    p = pool(busy.find_day(ws, DAY))
    # 30 of 1440 minutes at 0.9: more than 1%, so the 99th percentile is 0.9
    assert p["busiest_1pct"] == 0.9
    # 51 minute readings: the 99th percentile is halfway from the 50th to the 51st
    assert busy.busiest_1pct([0.1, None] * 50 + [1.0, None]) == pytest.approx(0.55, abs=1e-9)


def test_a_part_day_is_searched_only_where_it_was_read(ws):
    write_day(ws, busy_spans=[(hm("01:00"), hm("01:20"))])
    # the made-up capture ends at 02:00: drop the rest of the saturation series
    snap = ws / "snapshots" / DAY
    tf.write_series(ws, DAY, tm.SAT, [
        tf.gauge(DAY, tf.epp_labels(stage="effective", inference_pool="oak-pool"),
                 lambda t: 0.9 if hm("01:00") <= t < hm("01:20") else 0.2, end_s=hm("02:00"))])
    assert (snap / "series" / tm.SAT).is_dir()
    p = pool(busy.find_day(ws, DAY))
    assert p["steps"]["read"] == 240 and p["result"] == "found"
    assert any("240 of the day's 2880 steps" in n for n in p["notes"])


def test_same_input_same_bytes_and_a_day_is_found_once(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    doc, ran = busy.run(ws, DAY)
    path = busy.path_for(ws, DAY)
    first = path.read_bytes()
    again, ran2 = busy.run(ws, DAY)
    assert ran and not ran2 and again == doc
    busy.run(ws, DAY, redo=True)
    assert path.read_bytes() == first


@pytest.mark.parametrize("text, error", [
    ("busy:\n  defaults:\n    min_length: 7s\n", "min_length"),
    ("busy:\n  defaults:\n    nope: 1\n", "not a setting"),
    ("busy:\n  defaults:\n    pressure: {saturation_edge: high}\n", "saturation_edge"),
    ("busy:\n  defaults:\n    rules: maybe\n", "rules"),
    ("busy:\n  pools:\n    oak: {peak: {length: 0m}}\n", "peak.length"),
    ("busy:\n  other: {}\n", "not a part"),
])
def test_bad_settings_say_what_is_wrong(ws, text, error):
    write_day(ws)
    (ws / "windows.yaml").write_text(text)
    with pytest.raises(busy.BusyError, match=error):
        busy.load_config(ws)


def test_a_windows_yaml_without_a_busy_section_uses_the_defaults(ws):
    write_day(ws)
    (ws / "windows.yaml").write_text("defaults:\n  sets: []\n")
    config, digest = busy.load_config(ws)
    assert digest and busy.pool_settings(config, tf.POOL)["min_length_s"] == 300
    assert busy.pool_settings(config, tf.POOL)["rules"] == "off"


# --------------------------------------------------------------------------- #
# Commands and the tick
# --------------------------------------------------------------------------- #


def test_the_check_command_writes_and_prints(ws, capsys):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    from ascender import cli
    assert cli.main(["busy", "check", "--workspace", str(ws), "--day", DAY]) == 0
    out = capsys.readouterr().out
    assert "oak: 1 busy period(s), 21 min: 10:00-10:21 UTC" in out
    assert busy.path_for(ws, DAY).is_file()


def test_the_replay_writes_nothing_in_use(ws, tmp_path, capsys):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    (ws / "objective.yaml").write_text(yaml.safe_dump({"status": "draft", "pools": {tf.POOL: {
        "goals": [{"id": "req-rate", "metric": "headroom HL-001 pods", "target": "< 3"}]}}}))
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    other = tmp_path / "try.yaml"
    other.write_text("busy:\n  defaults:\n    min_length: 30m\n")
    rep = busy_cli.replay(ws, config_file=other)
    assert pool(rep["per_day"][DAY]["busy"])["result"] == "none"   # 21 min < 30 min
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before
    from ascender import cli
    out_dir = tmp_path / "out"
    assert cli.main(["busy", "replay", "--workspace", str(ws), "--out", str(out_dir)]) == 0
    assert (out_dir / "report.json").is_file()
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before


def test_the_tick_finds_busy_periods_and_says_when_busy_rules_are_due(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    (ws / "windows.yaml").write_text("busy:\n  defaults:\n    rules: on\n")
    lines = []
    tickmod.process_day(ws, DAY, cluster=__import__("detectors.core.scope", fromlist=["x"])
                        .load_cluster(ws / "cluster.yaml"), out=lines.append)
    text = "\n".join(lines)
    assert "busy oak: 1 busy period(s)" in text
    assert f"ascender busy rules --day {DAY} --pool oak" in text
    assert busy.path_for(ws, DAY).is_file()
    assert json.loads(busy.path_for(ws, DAY).read_text())["schema"] == busy.SCHEMA


def test_the_daily_view_says_each_goal_on_its_busy_periods(ws):
    from ascender import view
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    gp = ws / "snapshots" / DAY / "verdict" / "goals.json"
    gp.write_text(json.dumps({"objective": {"status": "draft"}, "pools": {tf.POOL: {"goals": [
        {"id": "ttft", "target": "< 5 s", "value_text": "4.1 s", "result": "met",
         "sets": {"pressure": {"result": "missed", "value_text": "6.8 s", "minutes": 21,
                               "windows": 1, "worst": {"start_text": "10:00",
                                                       "end_text": "10:21"}},
                  "peak": {"result": "none"}}},
        {"id": "errors", "target": "< 1 %", "value_text": "0.1%", "result": "met"}]}}}))
    text = view.build(ws, DAY)
    assert "- Busy periods:" in text
    assert ("  - ttft: missed during busy periods (6.8 s over 21 min in 1 window; worst "
            "10:00-10:21 UTC); no busy period today") in text
    assert "  - errors:" not in text


# --------------------------------------------------------------------------- #
# Not read is not known, never calm
# --------------------------------------------------------------------------- #


def test_steps_with_no_saturation_are_not_read_not_calm(ws):
    """Saturation is saved only until noon; the pool is busy 14:00-14:30;
    no request waits for capacity all day (the EPP holds them back). The
    afternoon is not read, so the day is not "no busy period"."""
    write_day(ws, busy_spans=[(hm("14:00"), hm("14:30"))], waiting=[])
    assert pool(busy.find_day(ws, DAY))["result"] == "found"
    tf.write_series(ws, DAY, tm.SAT, [
        tf.gauge(DAY, tf.epp_labels(stage="effective", inference_pool="oak-pool"),
                 lambda t: 0.9 if hm("14:00") <= t < hm("14:30") else 0.2, end_s=hm("12:00"))])
    p = pool(busy.find_day(ws, DAY))
    assert p["steps"]["read"] == 1440
    assert any("1440 of the day's 2880 steps" in n for n in p["notes"])
    assert any("saturation was not read in 1440 steps" in n for n in p["notes"])
    # A step with no saturation but requests waiting for capacity is still busy.
    write_day(ws, busy_spans=[(hm("14:00"), hm("14:30"))], waiting=[(hm("15:00"), hm("15:30"))])
    tf.write_series(ws, DAY, tm.SAT, [
        tf.gauge(DAY, tf.epp_labels(stage="effective", inference_pool="oak-pool"),
                 lambda t: 0.2, end_s=hm("12:00"))])
    q = pool(busy.find_day(ws, DAY))
    assert [w["start_text"] for w in q["sets"]["pressure"]] == ["15:00"]


def test_a_holdback_day_with_no_tier_histogram_says_the_edge_is_not_judged(ws):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))], level=0.85, config="hold",
              tiers_hist=True)
    import shutil
    shutil.rmtree(ws / "snapshots" / DAY / "series" / (tm.TTFT + "_bucket"))
    p = pool(busy.find_day(ws, DAY))
    assert p["edge"]["saturation"] == busy.NO_HOLDBACK_EDGE
    assert "were not read" in p["edge"]["from"] and "no tier had" not in p["edge"]["from"]


def test_none_on_a_part_read_day_says_only_the_steps_read():
    assert busy.none_words({"steps": {"read": busy.STEPS}}) == "no busy period today"
    assert busy.none_words({"steps": {"read": 1440}}) == (
        "no busy period in the 1440 of the day's 2880 steps read (the rest was not read)")


def test_a_dark_saturation_day_with_flow_control_on_is_not_read_as_calm(ws, tmp_path):
    """Saturation is saved on other days but its folder is gone on this one.
    With flow control on, the EPP may hold requests back, so no request
    waiting for capacity says nothing: only waiting steps are read."""
    import shutil
    write_day(ws, busy_spans=[(hm("14:00"), hm("14:30"))], waiting=[], config="none")
    tf.write_config(ws, DAY, {tf.EPP: tf.epp_config()})
    assert pool(busy.find_day(ws, DAY))["result"] == "found"
    shutil.rmtree(ws / "snapshots" / DAY / "series" / tm.SAT)
    p = pool(busy.find_day(ws, DAY))
    assert p["result"] == "not known" and p["steps"]["read"] == 0
    assert "flow control is on" in " ".join(p["notes"])
    # some requests waited: those steps are read, the rest are not calm
    other = tmp_path / "ws2"
    write_day(other, sat=False, waiting=[(hm("09:00"), hm("09:30"))], config="none")
    tf.write_config(other, DAY, {tf.EPP: tf.epp_config()})
    q = pool(busy.find_day(other, DAY))
    assert q["result"] == "found" and q["steps"]["read"] == q["steps"]["pressure"] == 60
    assert busy.none_words({"steps": {"read": 0}}) != "no busy period today"


def test_a_dark_saturation_day_with_no_config_is_not_read_as_calm(ws):
    write_day(ws, sat=False, waiting=[], config="none")
    p = pool(busy.find_day(ws, DAY))
    assert p["result"] == "not known"
    assert "flow control is not known" in " ".join(p["notes"])


def test_the_words_people_see_on_a_part_read_none_day_say_only_the_steps_read(ws):
    """goals.set_words, busy.lines and the evidence strip use the stored why,
    not "no busy period today", when only part of the day was read."""
    from ascender import evidence, goals
    part = "no busy period in the 1440 of the day's 2880 steps read (the rest was not read)"
    assert goals.set_words("pressure", {"result": "none", "why": part}) == part
    assert goals.set_words("pressure", {"result": "none"}) == "no busy period today"
    doc = {"pools": {tf.POOL: {"result": "none", "steps": {"read": 1440}}}}
    assert busy.lines(doc) == [f"{tf.POOL}: {part}"]
    _spans, note = evidence._busy_json_spans(doc["pools"][tf.POOL], DAY)
    assert note == part
    full = {"result": "none", "steps": {"read": busy.STEPS}}
    assert evidence._busy_json_spans(full, DAY)[1] == "no busy period that day"


# --------------------------------------------------------------------------- #
# The busy commands' refusals and other outputs (ascender/busy_cli.py)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("argv", [
    ["busy", "check", "--day", DAY],
    ["busy", "replay"],
    ["busy", "rules", "--day", DAY, "--pool", tf.POOL],
])
def test_each_busy_command_stops_with_2_when_the_workspace_cannot_be_told(
        argv, monkeypatch, capsys):
    from ascender import cli
    from detectors.core import facts

    def no_workspace(*_a, **_k):
        raise facts.FactsError("no workspace found")
    monkeypatch.setattr(facts, "find_workspace", no_workspace)
    assert cli.main(argv) == 2
    assert "no workspace found" in capsys.readouterr().err


def test_the_check_command_refuses_a_pool_not_in_cluster_yaml(ws, capsys):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    from ascender import cli
    assert cli.main(["busy", "check", "--workspace", str(ws), "--day", DAY,
                     "--pool", "elm"]) == 1
    assert "STOPPED: pool 'elm' is not in cluster.yaml" in capsys.readouterr().out
    assert not busy.path_for(ws, DAY).exists()


def test_the_check_command_stops_on_a_day_with_no_verdict(ws, capsys):
    write_day(ws)
    from ascender import cli
    assert cli.main(["busy", "check", "--workspace", str(ws), "--day", "2026-11-15"]) == 1
    assert "STOPPED: 2026-11-15 has no verdict of record yet" in capsys.readouterr().out


def test_the_check_command_says_a_day_found_before_and_prints_only_the_pool_asked(
        ws, monkeypatch, capsys):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    from ascender import cli
    argv = ["busy", "check", "--workspace", str(ws), "--day", DAY, "--pool", tf.POOL]
    assert cli.main(argv) == 0
    capsys.readouterr()
    monkeypatch.setattr(busy, "lines", lambda doc: ["elm: not this pool", f"{tf.POOL}: this one"])
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "(already found; --redo to look again)" in out
    assert f"  {tf.POOL}: this one" in out
    assert "elm" not in out
    assert "Wrote" not in out


def test_the_replay_prints_to_stdout_and_says_days_left_out(ws, capsys):
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    (ws / "snapshots" / "2026-11-15" / "series").mkdir(parents=True)
    from ascender import cli
    assert cli.main(["busy", "replay", "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"Busy periods replay: 1 day(s), {DAY} to {DAY}; settings from ")
    assert "Left out (no verdict yet): 2026-11-15." in out
    assert f"  {tf.POOL}: 1 busy period(s)" in out
    assert "0 busy flag(s) would be raised. They are only for watching" in out


@pytest.mark.parametrize("inside", ["", "2026-11-14/out"])
def test_the_replay_refuses_an_out_folder_in_the_snapshots(ws, inside, capsys):
    write_day(ws)
    out_dir = ws / "snapshots" / inside if inside else ws / "snapshots"
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    from ascender import cli
    assert cli.main(["busy", "replay", "--workspace", str(ws), "--out", str(out_dir)]) == 1
    assert ("STOPPED: the --out folder must not be inside the snapshots"
            in capsys.readouterr().out)
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before


def test_the_replay_stops_on_bad_busy_settings(ws, tmp_path, capsys):
    write_day(ws)
    bad = tmp_path / "bad.yaml"
    bad.write_text("busy:\n  defaults:\n    min_length: soon\n")
    from ascender import cli
    assert cli.main(["busy", "replay", "--workspace", str(ws), "--config", str(bad)]) == 1
    assert capsys.readouterr().out.startswith("STOPPED: ")


def test_the_replay_flags_only_a_missed_busy_set_on_a_day_not_missed_and_not_busy_all_day(
        ws, monkeypatch):
    """A goal missed on the whole day raises no busy flag; a set busy most of
    the day raises none either; a missed set on a day met raises one."""
    from ascender import goals
    write_day(ws, busy_spans=[(hm("10:00"), hm("10:20"))])
    (ws / "objective.yaml").write_text(yaml.safe_dump({"status": "draft", "pools": {tf.POOL: {
        "goals": [{"id": "g-met", "metric": "headroom HL-001 pods", "target": "< 3"},
                  {"id": "g-missed", "metric": "headroom HL-001 pods", "target": "< 3"}]}}}))
    monkeypatch.setattr(goals, "_day_row", lambda g, *_a: {
        "result": "met" if g["id"] == "g-met" else "missed", "value_text": "1"})
    monkeypatch.setattr(goals, "busy_sets", lambda *_a, **_k: {
        "pressure": {"result": "missed", "value_text": "4", "minutes": 21, "windows": 1},
        "peak": {"result": "missed", "busy_most_of_day": True, "value_text": "5",
                 "per_window": [{"start_text": "10:00", "end_text": "10:21"}]},
        "top1pct": {"result": "met"}})
    rep = busy_cli.replay(ws)
    assert [(f["day"], f["pool"], f["goal"], f["set"]) for f in rep["flags_would_be"]] == [
        (DAY, tf.POOL, "g-met", "pressure")]
    assert [r["id"] for r in rep["per_day"][DAY]["goals"][tf.POOL]] == ["g-met", "g-missed"]
    text = busy_cli.replay_lines(rep)
    assert text[-1].startswith(f"1 busy flag(s) would be raised: {DAY} {tf.POOL} g-met "
                               "(pressure). They are only for watching")


def test_the_replay_lines_skip_a_goal_with_no_words():
    rep = {"days": [DAY], "skipped_no_verdict": [], "config": {"file": "windows.yaml"},
           "flags_would_be": [],
           "per_day": {DAY: {"busy": {"pools": {}}, "goals": {tf.POOL: [
               {"id": "quiet", "words": None},
               {"id": "said", "words": "met on its busy periods"}]}}}}
    out = busy_cli.replay_lines(rep)
    assert f"  {tf.POOL} said: met on its busy periods" in out
    assert not any("quiet" in line for line in out)


def test_the_replay_lines_with_no_days():
    out = busy_cli.replay_lines({"days": [], "skipped_no_verdict": [], "flags_would_be": [],
                                 "config": {"file": "windows.yaml"}, "per_day": {}})
    assert out[0] == "Busy periods replay: 0 day(s); settings from windows.yaml."


def _rules_argv(ws, *extra):
    return ["busy", "rules", "--workspace", str(ws), "--day", DAY, "--pool", tf.POOL, *extra]


def test_the_rules_command_prints_the_results_and_where_they_went(ws, tmp_path, monkeypatch,
                                                                   capsys):
    from ascender import busy_rules, cli
    seen = {}

    def fake_run(w, day, pool_id, *, scratch, only, say):
        seen.update(ws=w, day=day, pool=pool_id, scratch=scratch, only=only)
        say("loading the stored raw data")
        return {"made": "up"}
    monkeypatch.setattr(busy_rules, "run", fake_run)
    monkeypatch.setattr(busy_rules, "lines", lambda pid, res: [f"{pid}: {res['made']}"])
    scratch = tmp_path / "scratch"
    assert cli.main(_rules_argv(ws, "--scratch", str(scratch), "--only", "R-1,,R-2")) == 0
    assert seen == {"ws": ws, "day": DAY, "pool": tf.POOL, "scratch": scratch,
                    "only": ["R-1", "R-2"]}
    out = capsys.readouterr().out
    assert "  loading the stored raw data" in out
    assert f"  {tf.POOL}: up" in out
    assert f"Wrote {busy.rules_path_for(ws, DAY)}." in out
    assert f"`ascender tick --snapshot {DAY}`" in out


def test_the_rules_command_with_no_scratch_or_only_passes_none_and_every_rule(ws, monkeypatch):
    from ascender import busy_rules, cli
    seen = {}

    def fake_run(w, day, pool_id, *, scratch, only, say):
        seen.update(scratch=scratch, only=only)
        return {}
    monkeypatch.setattr(busy_rules, "run", fake_run)
    monkeypatch.setattr(busy_rules, "lines", lambda pid, res: [])
    assert cli.main(_rules_argv(ws)) == 0
    assert seen == {"scratch": None, "only": []}


def _raise(exc):
    def run(*_a, **_k):
        raise exc
    return run


@pytest.mark.parametrize("make, said", [
    (lambda: __import__("ascender.rules.promlocal", fromlist=["x"]).ToolError("no promtool"),
     "Not run: no promtool"),
    (lambda: __import__("ascender.busy_rules", fromlist=["x"]).BusyRulesError("no windows"),
     "STOPPED: no windows"),
    (lambda: busy.BusyError("bad settings"), "STOPPED: bad settings"),
    (lambda: __import__("ascender.rules.replay", fromlist=["x"]).ReplayError("no raw data"),
     "STOPPED: no raw data"),
])
def test_the_rules_command_stops_with_1_and_says_why(ws, monkeypatch, capsys, make, said):
    from ascender import busy_rules, cli
    monkeypatch.setattr(busy_rules, "run", _raise(make()))
    assert cli.main(_rules_argv(ws)) == 1
    out = capsys.readouterr().out
    assert said in out
    assert "Wrote" not in out
