"""The window reader (ascender/windows.py), on made-up series."""
from __future__ import annotations

import gzip
import json
import math

import pytest

from ascender import goals, windows as wr

DAY = "2026-11-14"
T0 = wr.day_start(DAY)
H = 3600.0
INF = math.inf


def _write(snap, metric, results, name="0000.json.gz"):
    path = snap / "series" / metric / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": lab, "values": [[t, str(v)] for t, v in pts]} for lab, pts in results]}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def _every_step(start, end, value):
    """Points every 30 s from start to end (not included); value(t) gives each."""
    t, out = start, []
    while t < end:
        out.append((t, value(t)))
        t += wr.STEP_S
    return out


def _rising(start, end, per_step=1.0, base=0.0):
    return _every_step(start, end, lambda t: base + per_step * (t - start) / wr.STEP_S)


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("text,seconds", [("1h", 3600), ("30m", 1800), ("90s", 90),
                                          ("1d", 86400), (900, 900)])
def test_window_lengths(text, seconds):
    assert wr.window_seconds(text) == seconds


@pytest.mark.parametrize("bad", ["7m", "45s", "2d", "1 hour", "0h", 0, -3600])
def test_a_window_must_divide_the_day_in_whole_steps(bad):
    with pytest.raises(ValueError):
        wr.window_seconds(bad)


def test_an_hour_gives_24_windows_from_midnight_utc():
    spans = wr.windows(DAY, "1h")
    assert len(spans) == 24 and spans[0] == (T0, T0 + H) and spans[-1][1] == T0 + 24 * H


# --------------------------------------------------------------------------- #
# Counters
# --------------------------------------------------------------------------- #


def test_the_windows_add_up_to_the_daily_increase(tmp_path):
    pts = _rising(T0, T0 + 24 * H, per_step=2.0)
    _write(tmp_path, "c_total", [({"__name__": "c_total", "pod": "a"}, pts)])
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h")
    (row,) = t.groups.values()
    assert all(r.known for r in row)
    # 120 steps an hour, 2 each; the last window lacks the day's final step
    assert [r.value for r in row[:-1]] == [240.0] * 23 and row[-1].value == 238.0
    assert sum(r.value for r in row) == goals.increase(pts)


def test_a_step_belongs_to_the_window_its_first_point_is_in(tmp_path):
    pts = [(T0 + H - 30, 0.0), (T0 + H, 5.0), (T0 + H + 30, 5.0)]
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert row[0].value == 5.0 and row[1].value == 0.0


def test_a_reset_inside_a_window_counts_its_new_value(tmp_path):
    # 10:00 to 10:30 climbs to 60; it restarts at 10:30 and climbs to 7 by 10:31
    pts = _rising(T0 + 10 * H, T0 + 10.5 * H) + [(T0 + 10.5 * H, 3.0), (T0 + 10.5 * H + 30, 7.0)]
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert row[10].known and row[10].value == 59.0 + 3.0 + 4.0
    assert row[10].value == goals.increase(pts)


def test_a_window_with_no_points_is_not_known_never_zero(tmp_path):
    _write(tmp_path, "c_total", [({"pod": "a"}, _rising(T0 + 2 * H, T0 + 3 * H))])
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert row[2].known and row[2].value == 119.0
    assert not row[5].known and row[5].value is None and row[5].missing == wr.NO_POINTS
    assert "05:00-06:00" in row[5].why


def test_a_flat_counter_is_a_known_zero(tmp_path):
    _write(tmp_path, "c_total", [({"pod": "a"}, _every_step(T0, T0 + H, lambda t: 9.0))])
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert row[0].known and row[0].value == 0.0


def test_a_gap_makes_the_windows_it_crosses_not_known(tmp_path):
    # no point from 10:40 to 12:10: windows 10, 11 and 12 cannot be told
    pts = _rising(T0 + 9 * H, T0 + 10 * H + 40 * 60 + 30) + _rising(T0 + 12 * H + 600, T0 + 14 * H)
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert row[9].known and row[13].known
    assert [row[i].missing for i in (10, 11, 12)] == [wr.GAP] * 3
    assert "pod=a" in row[11].why and "10:40" in row[11].why and "12:10" in row[11].why


def test_with_no_gap_limit_a_long_step_is_not_put_in_one_window(tmp_path):
    """A reader that keeps max_step_s off (one series' pause must not make
    the group's windows not known) still does not put a whole gap's
    increase in the window the gap starts in: with lump_s, that window is a
    gap, and the windows read on either side keep their own increase."""
    pts = _rising(T0 + 9 * H, T0 + 10 * H + 40 * 60 + 30) + \
        _rising(T0 + 12 * H + 600, T0 + 14 * H, base=1000.0)
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    lumped = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", max_step_s=INF)
    (row,) = lumped.groups.values()
    assert row[10].known and row[10].value > 500        # the gap's rise, all in 10:00-11:00
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", max_step_s=INF,
                              lump_s=wr.MAX_STEP_S).groups.values()
    assert row[10].missing == wr.GAP and "10:40" in row[10].why
    assert (row[9].value, row[12].value, row[13].value) == (120.0, 100.0, 119.0)
    assert row[11].missing == wr.NO_POINTS


def test_a_gap_ending_on_a_window_edge_leaves_that_window_known(tmp_path):
    pts = [(T0 + 10 * H, 0.0), (T0 + 11 * H, 4.0), (T0 + 11 * H + 30, 6.0)]
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert row[10].missing == wr.GAP and row[11].known and row[11].value == 2.0


def test_a_gap_in_one_series_of_a_group_makes_the_group_not_known(tmp_path):
    _write(tmp_path, "c_total", [
        ({"pod": "a", "priority": "1"}, _rising(T0, T0 + 2 * H)),
        ({"pod": "b", "priority": "1"}, [(T0, 0.0), (T0 + 2 * H - 30, 50.0)]),
        ({"pod": "c", "priority": "2"}, _rising(T0, T0 + 2 * H))])
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", by=["priority"])
    assert t.groups[("1",)][0].missing == wr.GAP
    assert t.groups[("2",)][0].known


def test_groups_add_up_their_series_and_are_sorted(tmp_path):
    _write(tmp_path, "c_total", [
        ({"pod": "b", "priority": "2"}, _rising(T0, T0 + H)),
        ({"pod": "a", "priority": "2"}, _rising(T0, T0 + H, per_step=2.0)),
        ({"pod": "a", "priority": "10"}, _rising(T0, T0 + H)),
        ({"pod": "a"}, _rising(T0, T0 + H))])
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", by=["priority"])
    assert list(t.groups) == [("",), ("10",), ("2",)]
    assert t.groups[("2",)][0].value == 119.0 * 3


def test_no_raw_data_is_no_series(tmp_path):
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h")
    assert not t.known and t.missing == wr.NO_SERIES and t.groups == {}
    assert "series/c_total" in t.why


def test_a_filter_that_keeps_nothing_is_no_series(tmp_path):
    _write(tmp_path, "c_total", [({"namespace": "elm", "pod": "a"}, _rising(T0, T0 + H))])
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h",
                         keep=wr.in_namespace("oak"))
    assert t.missing == wr.NO_SERIES and "pool's" in t.why


def test_chunk_files_with_and_without_the_namespace_are_joined_and_filtered(tmp_path):
    # one series across two plain chunks, and two namespaces' chunks
    _write(tmp_path, "c_total", [({"namespace": "oak", "pod": "a"}, _rising(T0, T0 + 12 * H))],
           "0000.json.gz")
    _write(tmp_path, "c_total", [({"namespace": "oak", "pod": "a"},
                                  _rising(T0 + 12 * H, T0 + 24 * H, base=1440.0))],
           "1200.json.gz")
    _write(tmp_path, "c_total", [({"namespace": "oak", "pod": "b"}, _rising(T0, T0 + 24 * H))],
           "0000.oak.json.gz")
    _write(tmp_path, "c_total", [({"namespace": "elm", "pod": "c"}, _rising(T0, T0 + 24 * H))],
           "0000.elm.json.gz")
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", by=["pod"],
                         keep=wr.in_namespace("oak"))
    assert list(t.groups) == [("a",), ("b",)]
    # the noon join is one step, no gap
    assert all(r.known for r in t.groups[("a",)])
    assert t.groups[("a",)][11].value == 120.0


def test_the_server_label_keeps_one_pool_of_a_shared_namespace(tmp_path):
    _write(tmp_path, "c_total", [
        ({"namespace": "ns", "app": "oak"}, _rising(T0, T0 + H)),
        ({"namespace": "ns", "app": "elm"}, _rising(T0, T0 + H, per_step=5.0))])
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h",
                         keep=wr.in_namespace("ns", {"name": "app", "value": "oak"}))
    assert t.groups[()][0].value == 119.0


def test_same_input_gives_the_same_output(tmp_path):
    _write(tmp_path, "c_total", [({"pod": p, "priority": q}, _rising(T0, T0 + 3 * H))
                                 for p in ("b", "a") for q in ("2", "1")])
    one = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", by=["priority"])
    two = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h", by=["priority"])
    assert one == two and list(one.groups) == [("1",), ("2",)]


# --------------------------------------------------------------------------- #
# Histograms
# --------------------------------------------------------------------------- #

TTFT = "llm_d_epp_request_ttft_seconds"


def _hist(lab, edges_per_step, start, end):
    """Bucket series climbing by edges_per_step[le] each step (cumulative)."""
    return [(dict(lab, le=("+Inf" if math.isinf(le) else f"{le:g}")),
             _rising(start, end, per_step=n)) for le, n in edges_per_step.items()]


def test_summed_series_with_no_name_are_read_by_their_folder(tmp_path):
    # a summed export: no __name__, no fairness_id
    lab = {"namespace": "oak", "pod": "epp-0", "priority": "40", "streaming": "true"}
    _write(tmp_path, f"{TTFT}_bucket", _hist(lab, {4.0: 1.0, 5.0: 2.0, INF: 2.0}, T0, T0 + H))
    t = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, "1h", by=["priority", "streaming"],
                        keep=wr.in_namespace("oak"))
    assert t.metric == f"{TTFT}_bucket" and list(t.groups) == [("40", "true")]
    b = t.groups[("40", "true")][0].value
    assert b == {4.0: 119.0, 5.0: 238.0, INF: 238.0}
    assert wr.requests(b) == 238.0


def test_buckets_add_up_over_pods_and_a_reset_stays_clean(tmp_path):
    a = {"pod": "epp-0", "priority": "1"}
    b = {"pod": "epp-1", "priority": "1"}
    rows = _hist(a, {1.0: 1.0, INF: 1.0}, T0, T0 + H)
    # epp-1 restarts at 00:30: both its buckets reset together
    for le in ("1", "+Inf"):
        rows.append((dict(b, le=le), [(T0, 50.0), (T0 + 30, 60.0), (T0 + 60, 2.0)]))
    _write(tmp_path, f"{TTFT}_bucket", rows)
    t = wr.bucket_table(wr.Series(tmp_path), f"{TTFT}_bucket", DAY, "1h", by=["priority"])
    assert t.groups[("1",)][0].value == {1.0: 119.0 + 12.0, INF: 119.0 + 12.0}


def test_a_series_with_no_le_label_is_not_a_bucket(tmp_path):
    _write(tmp_path, f"{TTFT}_bucket", [({"pod": "x"}, _rising(T0, T0 + H))])
    t = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, "1h")
    assert t.missing == wr.NO_SERIES and "le label" in t.why


def test_share_over_a_bucket_edge_is_exact():
    s = wr.share_over({4.0: 90.0, 5.0: 96.0, 6.0: 99.0, INF: 100.0}, 5.0)
    assert s.exact and s.value == pytest.approx(0.04) and s.requests == 100.0


def test_share_over_between_edges_is_read_by_a_straight_line_and_marked():
    s = wr.share_over({4.0: 90.0, 6.0: 98.0, INF: 100.0}, 5.0)
    assert not s.exact and s.value == pytest.approx(0.06)


def test_share_over_below_the_first_edge_is_read_from_zero():
    s = wr.share_over({2.0: 40.0, INF: 100.0}, 1.0)
    assert not s.exact and s.value == pytest.approx(0.8)


def test_share_over_cannot_be_read_above_the_highest_finite_edge():
    s = wr.share_over({4.0: 90.0, 8.0: 99.0, INF: 100.0}, 10.0)
    assert s.value is None and "highest finite bucket edge (8)" in s.why


def test_share_over_with_no_requests_or_no_inf_bucket_is_not_known():
    assert wr.share_over({1.0: 0.0, INF: 0.0}, 1.0).why == "no requests in the window"
    assert wr.share_over({1.0: 5.0}, 1.0).value is None
    assert wr.share_over(None, 1.0).value is None


def test_a_quantile_per_window_matches_the_goal_check():
    b = {0.5: 50.0, 1.0: 90.0, 2.0: 100.0, INF: 100.0}
    assert wr.quantile(b, 0.95) == pytest.approx(1.5) == goals.quantile(b, 0.95)
    assert goals.increase is wr.increase and goals.Series is wr.Series


def test_a_quantile_from_only_a_plus_inf_bucket_is_not_known_never_zero():
    assert wr.quantile({INF: 20.0}, 0.95) is None
    # series that share no finite edge add up to only a +Inf bucket
    b, dropped = wr.add_buckets([{0.1: 5.0, 0.5: 9.0, INF: 10.0},
                                 {0.2: 3.0, 1.0: 8.0, INF: 10.0}])
    assert b == {INF: 20.0} and dropped == (0.1, 0.2, 0.5, 1.0)
    assert wr.quantile(b, 0.95) is None
    # past the highest finite edge the quantile is still that edge
    assert wr.quantile({0.5: 0.0, INF: 10.0}, 0.95) == 0.5


def test_a_count_counter_gives_the_requests_per_window(tmp_path):
    _write(tmp_path, f"{TTFT}_count", [({"priority": "1"}, _rising(T0, T0 + 2 * H, 3.0))])
    t = wr.counter_table(wr.Series(tmp_path), f"{TTFT}_count", DAY, "1h", by=["priority"])
    # 120 steps in the first hour; the series ends at 01:59:30, so the second has 119
    assert t.groups[("1",)][0].value == 360.0 and t.groups[("1",)][1].value == 357.0


def test_a_point_repeated_at_a_chunk_edge_counts_once(tmp_path):
    first = _rising(T0, T0 + 6 * H + 30)                  # ends with the 06:00 point
    second = _rising(T0 + 6 * H, T0 + 12 * H, base=720.0)  # starts with it again
    _write(tmp_path, "c_total", [({"pod": "a"}, first)], "0000.json.gz")
    _write(tmp_path, "c_total", [({"pod": "a"}, second)], "0600.json.gz")
    (row,) = wr.counter_table(wr.Series(tmp_path), "c_total", DAY, "1h").groups.values()
    assert [r.value for r in row[:11]] == [120.0] * 11 and all(r.known for r in row[:12])


def test_a_metric_already_read_whole_is_not_read_again(tmp_path):
    _write(tmp_path, "c_total", [({"pod": "a"}, _rising(T0, T0 + H))])
    s = wr.Series(tmp_path)
    assert s.get("c_total")
    for f in (tmp_path / "series" / "c_total").glob("*"):
        f.unlink()
    (row,) = wr.counter_table(s, "c_total", DAY, "1h").groups.values()
    assert row[0].value == 119.0


# --------------------------------------------------------------------------- #
# Mixed bucket edges (two builds of one exporter on one day)
# --------------------------------------------------------------------------- #


def _old_and_new(start, end):
    """Two EPP pods of one tier: the old build has edges 1, 4 and the new
    one 1, 2, 4. Each step, old adds 10 requests all under 1 s; new adds 10
    requests, 2 under 1 s, 6 between 1 and 2 s, 2 between 2 and 4 s."""
    old = {"pod": "epp-old", "priority": "1"}
    new = {"pod": "epp-new", "priority": "1"}
    return (_hist(old, {1.0: 10.0, 4.0: 10.0, INF: 10.0}, start, end)
            + _hist(new, {1.0: 2.0, 2.0: 8.0, 4.0: 10.0, INF: 10.0}, start, end))


def test_mixed_edges_keep_only_the_edges_every_series_has(tmp_path):
    _write(tmp_path, f"{TTFT}_bucket", _old_and_new(T0, T0 + H))
    t = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, "1h", by=["priority"])
    r = t.groups[("1",)][0]
    n = 119.0 * 10
    # the 2 s edge has only the new pod's count; it is left out and said
    assert r.value == {1.0: 1.2 * n, 4.0: 2 * n, INF: 2 * n}
    assert r.edges_dropped == (2.0,)
    # a correct p95: 95% of 2n is above the 1 s edge's 1.2n, read inside 1..4 s
    want = 1.0 + 3.0 * (0.95 * 2 - 1.2) / (2 - 1.2)
    assert wr.quantile(r.value, 0.95) == pytest.approx(want)
    # with the 2 s edge mixed in, the p95 came out wrong (0.8n at 2 s is below 1.2n at 1 s)
    wrong = {**r.value, 2.0: 0.8 * n}
    assert wr.quantile(wrong, 0.95) != pytest.approx(want)


def test_one_edge_set_gives_the_same_result_as_before(tmp_path):
    a = {"pod": "epp-0", "priority": "1"}
    b = {"pod": "epp-1", "priority": "1"}
    edges = {1.0: 3.0, 2.0: 8.0, 4.0: 10.0, INF: 10.0}
    _write(tmp_path, f"{TTFT}_bucket", _hist(a, edges, T0, T0 + H) + _hist(b, edges, T0, T0 + H))
    r = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, "1h", by=["priority"]).groups[("1",)][0]
    n = 119.0
    assert r.value == {1.0: 6 * n, 2.0: 16 * n, 4.0: 20 * n, INF: 20 * n}
    assert r.edges_dropped == ()


def test_mixed_edges_only_matter_in_windows_where_both_have_requests(tmp_path):
    # the old pod serves 00:00-01:00, the new one 01:00-02:00 (a roll-out)
    old = {"pod": "epp-old", "priority": "1"}
    new = {"pod": "epp-new", "priority": "1"}
    rows = (_hist(old, {1.0: 10.0, 4.0: 10.0, INF: 10.0}, T0, T0 + H + 30)
            + _hist(new, {1.0: 2.0, 2.0: 8.0, 4.0: 10.0, INF: 10.0}, T0 + H, T0 + 2 * H))
    _write(tmp_path, f"{TTFT}_bucket", rows)
    row = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, "1h", by=["priority"]).groups[("1",)]
    assert row[0].value == {1.0: 1200.0, 4.0: 1200.0, INF: 1200.0}
    assert row[0].edges_dropped == ()
    assert 2.0 in row[1].value and row[1].edges_dropped == ()


def test_a_series_with_no_requests_does_not_drop_edges(tmp_path):
    old = {"pod": "epp-old", "priority": "1"}
    new = {"pod": "epp-new", "priority": "1"}
    rows = (_hist(old, {1.0: 0.0, 4.0: 0.0, INF: 0.0}, T0, T0 + H)
            + _hist(new, {1.0: 2.0, 2.0: 8.0, 4.0: 10.0, INF: 10.0}, T0, T0 + H))
    _write(tmp_path, f"{TTFT}_bucket", rows)
    r = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, "1h", by=["priority"]).groups[("1",)][0]
    assert r.value == {1.0: 238.0, 2.0: 952.0, 4.0: 1190.0, INF: 1190.0}
    assert r.edges_dropped == ()


def test_add_buckets_keeps_the_shared_edges():
    a = {1.0: 10.0, 4.0: 10.0, INF: 10.0}
    b = {1.0: 2.0, 2.0: 8.0, 4.0: 10.0, INF: 10.0}
    assert wr.add_buckets([a, b]) == ({1.0: 12.0, 4.0: 20.0, INF: 20.0}, (2.0,))
    assert wr.add_buckets([b, b]) == ({1.0: 4.0, 2.0: 16.0, 4.0: 20.0, INF: 20.0}, ())
    empty = {1.0: 0.0, 4.0: 0.0, INF: 0.0}
    assert wr.add_buckets([empty, b]) == (b, ())
    assert wr.add_buckets([]) == ({}, ())
    assert "left out: 2" in wr.edges_note([2.0])
    assert wr.edges_note([]) is None


def test_the_goal_check_reads_mixed_vllm_edges_per_server(tmp_path):
    """The day's vLLM histogram goal adds buckets per server, keeping only the
    shared edges."""
    from types import SimpleNamespace
    snap = tmp_path
    lab_a = {"pod": "v-0", "llm_d_ai_role": "decode"}
    lab_b = {"pod": "v-1", "llm_d_ai_role": "decode"}
    rows = (_hist(lab_a, {1.0: 10.0, 4.0: 10.0, INF: 10.0}, T0, T0 + H)
            + _hist(lab_b, {1.0: 2.0, 2.0: 8.0, 4.0: 10.0, INF: 10.0}, T0, T0 + H))
    _write(snap, "vllm_x_seconds_bucket", rows)
    view = SimpleNamespace(pool=SimpleNamespace(role_label="llm_d_ai_role", namespace="ns"),
                           shared_namespace=False, server_label=None)
    m = goals.Measure("histogram", "vllm_x_seconds", role="decode", quantile=0.95)
    v, facts = goals._compute(m, view, wr.Series(snap), DAY)
    assert facts["edges_dropped"] == [2.0]
    assert v == pytest.approx(1.0 + 3.0 * (0.95 * 2 - 1.2) / (2 - 1.2))


def test_the_goal_check_reads_no_quantile_when_servers_share_no_finite_edge(tmp_path):
    from types import SimpleNamespace
    lab_a = {"pod": "v-0", "llm_d_ai_role": "decode"}
    lab_b = {"pod": "v-1", "llm_d_ai_role": "decode"}
    rows = (_hist(lab_a, {1.0: 10.0, INF: 10.0}, T0, T0 + H)
            + _hist(lab_b, {2.0: 10.0, INF: 10.0}, T0, T0 + H))
    _write(tmp_path, "vllm_x_seconds_bucket", rows)
    view = SimpleNamespace(pool=SimpleNamespace(role_label="llm_d_ai_role", namespace="ns"),
                           shared_namespace=False, server_label=None)
    m = goals.Measure("histogram", "vllm_x_seconds", role="decode", quantile=0.95)
    v, facts = goals._compute(m, view, wr.Series(tmp_path), DAY)
    assert v is None and "only a +Inf bucket" in facts["why"]


def test_a_sum_whose_members_are_deleted_reads_a_drop_as_no_increase(tmp_path):
    """llm-d deletes an idle flow's queue series; summed over fairness_id the
    counter drops. Read as a restart, the drop would add the whole new value."""
    import gzip
    import json as _json
    snap = tmp_path / "snap"
    t0 = wr.day_start("2026-11-14")
    # 100 -> 110 -> 40 (a flow with 75 deleted, others +5) -> 50
    pts = [[t0, "100"], [t0 + 30, "110"], [t0 + 60, "40"], [t0 + 90, "50"]]
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"namespace": "ns"}, "values": pts}]}}
    (snap / "series" / "m_total").mkdir(parents=True)
    (snap / "series" / "m_total" / "0000.json.gz").write_bytes(
        gzip.compress(_json.dumps({"body": body}).encode()))
    s = wr.Series(snap)
    restart = wr.counter_table(s, "m_total", "2026-11-14", "30s")
    deleted = wr.counter_table(s, "m_total", "2026-11-14", "30s", drops="deleted")
    first = [r.value for r in restart.groups[()][:3]]
    assert first == [10.0, 40.0, 10.0]
    assert [r.value for r in deleted.groups[()][:3]] == [10.0, 0.0, 10.0]


# --------------------------------------------------------------------------- #
# Spans: windows of any length that need not touch (busy periods)
# --------------------------------------------------------------------------- #


def test_spans_of_any_length_add_up_like_their_union(tmp_path):
    pts = _rising(T0, T0 + 24 * H, per_step=2.0)
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    s = wr.Series(tmp_path)
    a, b, c = T0 + 10 * H, T0 + 10 * H + 1230, T0 + 10 * H + 2700     # 20.5 and 24.5 minutes
    two = wr.counter_table(s, "c_total", DAY, spans=[(a, b), (b, c)])
    one = wr.counter_table(s, "c_total", DAY, spans=[(a, c)])
    (r2,) = two.groups.values()
    (r1,) = one.groups.values()
    assert [r.value for r in r2] == [41 * 2.0, 49 * 2.0]
    assert r2[0].value + r2[1].value == r1[0].value
    assert two.windows == ((a, b), (b, c))
    # windows that do not touch: what lies between them is counted nowhere
    apart = wr.counter_table(s, "c_total", DAY, spans=[(a, a + 600), (c, c + 300)])
    assert [r.value for r in apart.groups[()]] == [40.0, 20.0]


def test_equal_spans_give_the_same_table_as_a_length(tmp_path):
    pts = _rising(T0, T0 + 24 * H, per_step=3.0)
    _write(tmp_path, "c_total", [({"pod": "a"}, pts[:500] + pts[520:])])   # a gap
    s = wr.Series(tmp_path)
    by_len = wr.counter_table(s, "c_total", DAY, "1h")
    by_spans = wr.counter_table(s, "c_total", DAY, spans=wr.windows(DAY, "1h"))
    assert by_len == by_spans


def test_a_gap_that_starts_before_a_span_marks_the_span(tmp_path):
    pts = [p for p in _rising(T0, T0 + 24 * H) if not (T0 + 9.9 * H < p[0] < T0 + 10.2 * H)]
    _write(tmp_path, "c_total", [({"pod": "a"}, pts)])
    t = wr.counter_table(wr.Series(tmp_path), "c_total", DAY,
                         spans=[(T0 + 10 * H, T0 + 10.5 * H), (T0 + 11 * H, T0 + 12 * H)])
    first, second = t.groups[()]
    assert first.missing == wr.GAP and "no point from" in first.why
    assert second.known


def test_bucket_spans_drop_mixed_edges_safely(tmp_path):
    _write(tmp_path, f"{TTFT}_bucket", _old_and_new(T0, T0 + 2 * H))
    t = wr.bucket_table(wr.Series(tmp_path), TTFT, DAY, by=["priority"],
                        spans=[(T0 + 600, T0 + 1200), (T0 + H, T0 + H + 1800)])
    a, b = t.groups[("1",)]
    assert a.value == {1.0: 1.2 * 200, 4.0: 2 * 200, INF: 2 * 200} and a.edges_dropped == (2.0,)
    assert b.value[INF] == 2 * 600 and b.edges_dropped == (2.0,)


@pytest.mark.parametrize("spans, words", [
    ([(T0 + 15, T0 + 300)], "step lines"),
    ([(T0 - 300, T0 + 300)], "inside the day"),
    ([(T0 + 600, T0 + 1200), (T0 + 900, T0 + 1500)], "overlap"),
    ([(T0 + 600, T0 + 600)], "inside the day"),
    ([], "no span"),
])
def test_bad_spans_are_refused(tmp_path, spans, words):
    _write(tmp_path, "c_total", [({"pod": "a"}, _rising(T0, T0 + H))])
    with pytest.raises(ValueError, match=words):
        wr.counter_table(wr.Series(tmp_path), "c_total", DAY, spans=spans)
