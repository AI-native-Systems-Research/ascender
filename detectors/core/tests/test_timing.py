from datetime import date, datetime, timezone

import pytest

from detectors.core import timing


def test_moment_for_day_and_back():
    assert timing.moment_for_day("2026-11-17") == "2026-11-17T23:59:59Z"
    assert timing.moment_for_day(date(2026, 11, 17)) == "2026-11-17T23:59:59Z"
    assert timing.data_day("2026-11-17T23:59:59Z") == "2026-11-17"


@pytest.mark.parametrize("value", ["2026-11-17T23:59:59Z", "2026-11-17T23:59:59+00:00",
                                   1794959999, "1794959999", 1794959999.0,
                                   datetime(2026, 11, 17, 23, 59, 59, tzinfo=timezone.utc),
                                   datetime(2026, 11, 17, 23, 59, 59)])
def test_parse_moment_accepts_every_form(value):
    assert timing.format_rfc3339(timing.parse_moment(value)) == "2026-11-17T23:59:59Z"
    assert timing.epoch_seconds(value) == 1794959999


def test_parse_moment_converts_offsets_to_utc():
    assert timing.format_rfc3339(timing.parse_moment("2026-11-18T01:59:59+02:00")) == \
        "2026-11-17T23:59:59Z"


@pytest.mark.parametrize("bad", ["", "yesterday", "2026-13-01T00:00:00Z", True, None, [1]])
def test_parse_moment_refuses(bad):
    with pytest.raises(timing.TimingError):
        timing.parse_moment(bad)


@pytest.mark.parametrize("bad", ["inf", "-inf", "nan", "1e20", "-1e20", float("inf"),
                                 float("nan"), 1e20, 10**15, -(10**15)])
def test_parse_moment_refuses_seconds_no_datetime_holds(bad):
    # These used to raise OverflowError, or a bare ValueError, which the
    # callers that catch TimingError did not catch.
    with pytest.raises(timing.TimingError):
        timing.parse_moment(bad)
    with pytest.raises(timing.TimingError):
        timing.fixed_moment(at=bad)


def test_record_time():
    sent = datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone.utc)
    assert timing.record_time(None, sent) == "2026-11-20T10:00:00Z"
    assert timing.record_time(1794959999, sent) == "2026-11-17T23:59:59Z"
    assert timing.record_time("2026-11-17T23:59:59.500Z", sent) == "2026-11-17T23:59:59Z"
    assert timing.record_time("not a time", sent) == "not a time"


def test_fixed_moment_choices():
    now = datetime(2026, 11, 20, 0, 5, tzinfo=timezone.utc)
    assert timing.fixed_moment(now=now).iso == "2026-11-19T23:59:59Z"
    assert timing.fixed_moment(day="2026-11-17").iso == "2026-11-17T23:59:59Z"
    rm = timing.fixed_moment(at="2026-11-17T12:00:00.9Z")
    assert (rm.iso, rm.epoch, rm.day) == ("2026-11-17T12:00:00Z", 1794916800, "2026-11-17")
    with pytest.raises(timing.TimingError):
        timing.fixed_moment(at="2026-11-17T12:00:00Z", day="2026-11-17")


def test_last_complete_day_late_in_the_day():
    assert timing.last_complete_day(datetime(2026, 11, 20, 23, 59, tzinfo=timezone.utc)) == "2026-11-19"


def test_folder_and_window_names_are_data_time():
    assert timing.folder_name("2026-11-17T23:59:59Z") == "2026-11-17"
    assert timing.window_id("2026-11-17T23:59:59Z") == "W24-20261117"
    assert timing.window_id(1794959999, 6 * 3600) == "W6-20261117T18"
    assert timing.window_id(1794959999, 1800) == "W1800s-20261117T2330"
    assert timing.window_index(1794959999) == 1794959999 // 86400


def test_window_id_matches_the_peer_group_rule():
    # peer_group.window_id(query_ts, 86400) == "W24-YYYYMMDD" at UTC midnight boundaries
    assert timing.window_id("2026-11-18T00:00:00Z") == "W24-20261118"
    assert timing.window_id("2026-11-17T00:00:00Z") == "W24-20261117"


@pytest.mark.parametrize("text,seconds", [("1d", 86400), ("30m", 1800), ("1h30m", 5400),
                                           ("300s", 300), (300, 300), ("2.5", 2.5), ("7d", 604800)])
def test_parse_duration(text, seconds):
    assert timing.parse_duration(text) == seconds


@pytest.mark.parametrize("bad", ["", "1x", "d1", "1d junk", True])
def test_parse_duration_refuses(bad):
    with pytest.raises(timing.TimingError):
        timing.parse_duration(bad)


def test_run_kinds_and_history():
    assert timing.counts_for_history("live") and timing.counts_for_history("snapshot")
    assert not timing.counts_for_history("whatif")
    with pytest.raises(timing.TimingError):
        timing.counts_for_history("replay")


def test_output_header_shape():
    traffic = {"schema": "traffic/1", "status": "ok"}
    h = timing.output_header(cluster_id="acme", pool_id="alpha", moment=1794959999,
                             run_kind="snapshot", tool="peer_group",
                             versions={"tool": "1.0.0", "core": "1.0.0"}, traffic=traffic,
                             snapshot_id="2026-11-17")
    assert list(h) == ["schema", "cluster_id", "pool_id", "moment", "data_day", "run_kind",
                       "counts_for_history", "snapshot_id", "tool", "versions", "traffic"]
    assert h["moment"] == "2026-11-17T23:59:59Z" and h["data_day"] == "2026-11-17"
    assert h["counts_for_history"] is True
    assert list(h["versions"]) == ["core", "tool"]
    assert h["traffic"] == traffic and h["traffic"] is not traffic


def test_output_header_refuses_missing_ids():
    for bad in ({"cluster_id": ""}, {"pool_id": ""}, {"tool": ""}, {"run_kind": "dry"}):
        kw = dict(cluster_id="acme", pool_id="_cluster", moment="2026-11-17T23:59:59Z",
                  run_kind="whatif", tool="headroom")
        kw.update(bad)
        with pytest.raises(timing.TimingError):
            timing.output_header(**kw)


def test_output_dir_is_the_data_day_and_a_whatif_goes_under_it(tmp_path):
    # The --out layout all three detectors keep.
    assert timing.output_dir(tmp_path, "2026-11-17T23:59:59Z", "live") == tmp_path / "2026-11-17"
    assert timing.output_dir(tmp_path, 1794959999, "snapshot") == tmp_path / "2026-11-17"
    assert timing.output_dir(tmp_path, "2026-11-17T08:00:00Z", "live") == tmp_path / "2026-11-17"
    assert timing.output_dir(tmp_path, "2026-11-17T23:59:59Z", "whatif") == \
        tmp_path / "2026-11-17" / timing.WHATIF_DIRNAME
    assert timing.WHATIF_DIRNAME == "whatif"
    with pytest.raises(timing.TimingError):
        timing.output_dir(tmp_path, "2026-11-17T23:59:59Z", "dry")


@pytest.mark.parametrize("seconds,text", [
    (86400, "24h"), (2 * 86400, "2d"), (7 * 86400, "7d"), (21600, "6h"), (3600, "1h"),
    (1800, "30m"), (90, "90s"), (86400 + 3600, "25h")])
def test_lookback_text(seconds, text):
    assert timing.lookback_text(seconds) == text
    assert timing.parse_duration(text) == seconds


def test_lookback_text_refuses_nothing():
    with pytest.raises(timing.TimingError):
        timing.lookback_text(0)
