"""The step reader (ascender/steps.py) on made-up series: one value per 30 s
step per group, counter increases with reset and gap marks, presence, runs
and joins, and clips cut at the day's edges."""
from __future__ import annotations

import pytest

import tier_fakes as tf
from ascender import steps as st
from ascender import windows as wr

DAY = tf.DAY


def _snap(tmp_path):
    return tmp_path / "ws" / "snapshots" / DAY


def _write(tmp_path, metric, rows):
    tf.write_series(tmp_path / "ws", DAY, st.folder(metric), rows)
    return wr.Series(_snap(tmp_path))


def lab(pod, **more):
    return dict({"namespace": tf.NS, "pod": pod}, **more)


def test_folder_and_step_names():
    assert st.folder("vllm:num_requests_running") == "vllm_num_requests_running"
    assert st.STEPS == 2880
    assert st.at(0) == "00:00:00" and st.at(1) == "00:00:30" and st.at(2879) == "23:59:30"
    assert st.step_of(wr.day_start(DAY) + 95, DAY) == 3
    assert st.step_of(wr.day_start(DAY) - 30, DAY) == -1


def test_gauge_steps_one_value_per_step_per_group(tmp_path):
    rows = [tf.gauge(DAY, lab("a", engine="0"), lambda t: 2.0),
            tf.gauge(DAY, lab("a", engine="1"), lambda t: 3.0, start_s=0, end_s=600),
            tf.gauge(DAY, lab("b"), lambda t: 7.0, start_s=3600, end_s=7200),
            tf.gauge(DAY, {"namespace": "elsewhere", "pod": "z"}, lambda t: 9.0)]
    s = _write(tmp_path, "vllm:x", rows)
    keep = wr.in_namespace(tf.NS)
    t = st.gauge_steps(s, "vllm:x", DAY, by=("pod",), keep=keep, how="sum")
    assert t.known and sorted(t.groups) == [("a",), ("b",)]
    assert t.groups[("a",)][0] == 5.0 and t.groups[("a",)][20] == 2.0
    assert t.groups[("b",)][0] is None and t.groups[("b",)][120] == 7.0
    assert t.groups[("b",)][240] is None
    mx = st.gauge_steps(s, "vllm:x", DAY, by=("pod",), keep=keep, how="max")
    assert mx.groups[("a",)][0] == 3.0
    mean = st.gauge_steps(s, "vllm:x", DAY, by=("pod",), keep=keep, how="mean")
    assert mean.groups[("a",)][0] == 2.5
    # the engine label makes its own row
    eng = st.gauge_steps(s, "vllm:x", DAY, by=("pod", "engine"), keep=keep)
    assert ("a", "0") in eng.groups and ("a", "1") in eng.groups and ("b", "") in eng.groups
    spans = {s_.labels.get("engine"): (s_.first, s_.last) for s_ in eng.series
             if s_.labels["pod"] == "a"}
    assert spans == {"0": (0, 2879), "1": (0, 19)}
    with pytest.raises(ValueError):
        st.gauge_steps(s, "vllm:x", DAY, how="median")


def test_a_metric_not_stored_or_not_the_pools_is_not_known(tmp_path):
    s = _write(tmp_path, "vllm:x", [tf.gauge(DAY, {"namespace": "other", "pod": "z"},
                                             lambda t: 1.0)])
    t = st.gauge_steps(s, "vllm:y", DAY)
    assert not t.known and "no raw data" in t.why
    t = st.gauge_steps(s, "vllm:x", DAY, keep=wr.in_namespace(tf.NS))
    assert not t.known and "none of" in t.why
    c = st.counter_steps(s, "vllm:y", DAY)
    assert not c.known and c.missing == wr.NO_SERIES


def test_points_outside_the_day_are_left_out(tmp_path):
    t0 = wr.day_start(DAY)
    rows = [(lab("a"), [(t0 - 60, 1.0), (t0 - 30, 1.0), (t0, 2.0), (t0 + 86400, 5.0)])]
    s = _write(tmp_path, "vllm:x", rows)
    t = st.gauge_steps(s, "vllm:x", DAY, by=("pod",))
    assert t.groups[("a",)][0] == 2.0
    assert sum(v is not None for v in t.groups[("a",)]) == 1


def test_counter_steps_reset_and_gap_marks(tmp_path):
    t0 = wr.day_start(DAY)
    pts = []
    total = 0.0
    for i in range(200):
        if 50 <= i < 55:
            continue                  # no point for 2.5 min: a gap
        if i == 100:
            total = 0.0               # the counter starts again: a restart
        pts.append((t0 + i * 30, total))
        total += 10.0
    s = _write(tmp_path, "vllm:c_total", [(lab("a"), pts)])
    t = st.counter_steps(s, "vllm:c_total", DAY, by=("pod",))
    row = t.groups[("a",)]
    assert row.values[0] == 10.0 and row.known(0) == 10.0
    # the step across the gap holds the increase (windows.py's rule) but is
    # marked, so its own number is not known
    assert row.gap[49] and row.values[49] == 10.0 and row.known(49) is None
    assert all(row.gap[i] for i in range(49, 55)) and not row.gap[55]
    assert all(row.values[i] is None for i in range(50, 55))
    # the restart: the step into it counts the new value, and it is marked
    # at the step it arrives
    assert row.reset[100] and not any(row.reset[i] for i in range(100))
    assert row.values[99] == 0.0
    # the last point has no next point: nothing after it
    assert row.values[199] is None
    (span,) = t.series
    assert span.resets == (100,) and span.gaps == ((49, 55),)
    assert (span.first, span.last) == (0, 199)
    # with no gap allowed (max_step_s inf) nothing is marked
    t2 = st.counter_steps(s, "vllm:c_total", DAY, by=("pod",), max_step_s=float("inf"))
    assert not any(t2.groups[("a",)].gap)


def test_counter_steps_add_up_to_the_window_reader(tmp_path):
    rows = [tf.counter(DAY, lab("a"), lambda t: 3.0), tf.counter(DAY, lab("b"), lambda t: 1.0)]
    s = _write(tmp_path, "vllm:c_total", rows)
    t = st.counter_steps(s, "vllm:c_total", DAY)
    day = wr.counter_table(s, "vllm_c_total", DAY, "1d")
    ((reading,),) = day.groups.values()
    assert sum(v for v in t.groups[()].values if v is not None) == reading.value


def test_a_deleted_member_drop_adds_nothing(tmp_path):
    t0 = wr.day_start(DAY)
    s = _write(tmp_path, "vllm:c_total", [(lab("a"), [(t0, 10.0), (t0 + 30, 4.0)])])
    assert st.counter_steps(s, "vllm:c_total", DAY).groups[()].values[0] == 4.0
    assert st.counter_steps(s, "vllm:c_total", DAY, drops="deleted").groups[()].values[0] == 0.0


def test_presence_says_when_each_group_and_series_has_points(tmp_path):
    rows = [tf.gauge(DAY, lab("a", instance="10.0.0.1:8000"), lambda t: 1.0, 0, 3600),
            tf.gauge(DAY, lab("a", instance="10.0.0.2:8000"), lambda t: 1.0, 3900, 7200)]
    s = _write(tmp_path, "vllm:x", rows)
    p = st.presence(s, "vllm:x", DAY, by=("pod",))[("a",)]
    assert (p.first, p.last) == (0, 239)
    assert p.steps[119] and not p.steps[120] and p.steps[130]
    assert [(f, l_) for _lab, f, l_ in p.series] == [(0, 119), (130, 239)]
    assert st.presence(s, "vllm:none", DAY) == {}
    # from a counter table too
    s2 = _write(tmp_path, "vllm:c_total", [tf.counter(DAY, lab("a"), lambda t: 1.0, 0, 600)])
    pc = st.presence_of(st.counter_steps(s2, "vllm:c_total", DAY, by=("pod",)))[("a",)]
    assert (pc.first, pc.last) == (0, 19)


@pytest.mark.parametrize("flags, min_len, join, want", [
    ([0, 1, 1, 0, 1, 0, 0, 1, 1, 1], 1, 1, [(1, 3), (4, 5), (7, 10)]),
    ([0, 1, 1, 0, 1, 0, 0, 1, 1, 1], 2, 1, [(1, 3), (7, 10)]),
    # a 2-step join (tiers.moments): one step between joins, two do not
    ([0, 1, 1, 0, 1, 0, 0, 1, 1, 1], 1, 2, [(1, 5), (7, 10)]),
    ([0, 1, 1, 0, 1, 0, 0, 1, 1, 1], 1, 3, [(1, 10)]),
    # short runs go first, then the join
    ([1, 0, 1, 1, 1, 0, 0, 1], 2, 3, [(2, 5)]),
    ([], 1, 1, []),
])
def test_runs_and_joins(flags, min_len, join, want):
    assert st.runs([bool(x) for x in flags], min_len, join) == want


def test_join_spans():
    assert st.join_spans([(10, 12), (0, 4), (5, 7)], 2) == [(0, 7), (10, 12)]
    assert st.join_spans([(0, 4), (2, 3)], 1) == [(0, 4)]


def test_clip_edges_at_the_start_and_end_of_the_day():
    row = [float(i) for i in range(st.STEPS)]
    c = st.clip({"x": row}, 2, 4, 5)
    assert c["from"] == "00:00:00" and c["cut_at_start"] and not c["cut_at_end"]
    assert c["rows"]["x"] == [0, 1, 2, 3, 4, 5, 6, 7, 8] and c["steps"] == 9
    c = st.clip({"x": row}, 2878, 2880, 3)
    assert c["to"] == "24:00:00" and c["cut_at_end"] and not c["cut_at_start"]
    assert c["rows"]["x"][-1] == 2879 and c["from"] == "23:57:30"
    c = st.clip({"x": [0.12345] * st.STEPS, "y": [None] * st.STEPS}, 100, 101, 0)
    assert c["rows"] == {"x": [0.123], "y": [None]}


def test_median_of():
    assert st.median_of([[1.0, None], [3.0, None]], n=2) == [2.0, None]
