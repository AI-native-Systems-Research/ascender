"""The router timeline (ascender/routers.py, backlog items 2 and 3): made-up
30-second counter series written to a scratch snapshot. No real data."""
from __future__ import annotations

import gzip
import json

import pytest

from ascender import routers
from ascender import windows as wr

DAY = "2026-12-01"
NS = "ns-a"
E1, E2, E3 = "pool-a-epp-1", "pool-a-epp-2", "pool-a-epp-3"


def _points(per_hour, hours=range(24)):
    """A counter with a point every 30 s in `hours`; per_hour(h) is its
    increase in hour h."""
    t0, v, pts = wr.day_start(DAY), 0.0, []
    for h in hours:
        inc = per_hour(h) if callable(per_hour) else per_hour
        for k in range(120):
            pts.append((t0 + h * 3600 + k * 30, v))
            v += inc / 120
    return pts


def _write(snap, rows, metric="llm_d_epp_request_total"):
    path = snap / "series" / metric / f"0000.{NS}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"namespace": NS, "app_kubernetes_io_name": name, **extra},
         "values": [[t, str(v)] for t, v in pts]} for name, pts, extra in rows]}}
    path.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))


def _tl(tmp_path, rows, epps=(E1, E2)):
    snap = tmp_path / "snap"
    _write(snap, [(n, p, {}) for n, p in rows])
    return routers.timeline(wr.Series(snap), DAY, NS, routers.EPP_LABEL, epps)


def test_two_routers_sharing_every_hour_are_together(tmp_path):
    tl = _tl(tmp_path, [(E1, _points(600.0)), (E2, _points(400.0))])
    assert len(tl) == 24 and tl.why is None
    first = tl[f"{DAY}T00:00:00Z"]
    assert first[E1] == pytest.approx(0.6) and first[E2] == pytest.approx(0.4)
    r = routers.classify(tl)
    assert r["class"] == "together" and r["epps"] == [E1, E2]
    assert r["together_windows"] == 24 and r["windows"] == 24


def test_a_takeover_at_a_known_hour_is_a_handover(tmp_path):
    # The old router serves 0-14h and stops; the new one starts at 14h.
    tl = _tl(tmp_path, [(E1, _points(1000.0, range(0, 14))),
                        (E2, _points(1000.0, range(14, 24)))])
    r = routers.classify(tl)
    assert r["class"] == "handover"
    assert (r["from"], r["to"], r["at"]) == (E1, E2, f"{DAY}T14:00:00Z")
    # A series that is not there in a window counted nothing there.
    assert tl[f"{DAY}T20:00:00Z"][E1] == 0.0


def test_a_single_router_is_one(tmp_path):
    tl = _tl(tmp_path, [(E1, _points(1000.0)), (E2, _points(0.0))])
    r = routers.classify(tl)
    assert r["class"] == "one" and r["serving"] == E1


def test_a_small_stray_share_is_still_one(tmp_path):
    tl = _tl(tmp_path, [(E1, _points(980.0)), (E2, _points(20.0))])
    assert routers.classify(tl)["class"] == "one"
    # At 5% or more in every hour, they serve together.
    tl = _tl(tmp_path, [(E1, _points(940.0)), (E2, _points(60.0))])
    assert routers.classify(tl)["class"] == "together"


def test_no_raw_data_is_not_known(tmp_path):
    (tmp_path / "snap").mkdir()
    tl = routers.timeline(wr.Series(tmp_path / "snap"), DAY, NS, routers.EPP_LABEL, [E1, E2])
    r = routers.classify(tl)
    assert r["class"] == "not known" and "no raw data" in r["why"]


def test_none_of_the_series_is_these_routers_is_not_known(tmp_path):
    tl = _tl(tmp_path, [(E3, _points(1000.0))])
    assert routers.classify(tl)["class"] == "not known"


def test_a_gap_makes_its_window_not_known_never_zero(tmp_path):
    pts = [p for p in _points(500.0) if not (wr.day_start(DAY) + 3 * 3600 + 300
                                             <= p[0] < wr.day_start(DAY) + 3 * 3600 + 900)]
    tl = _tl(tmp_path, [(E1, pts), (E2, _points(500.0))])
    assert tl[f"{DAY}T03:00:00Z"] == {E1: None, E2: None}
    assert f"{DAY}T03:00:00Z" in tl.gaps
    r = routers.classify(tl)
    assert r["unknown_windows"] == 1 and r["class"] == "together"


def test_many_unknown_windows_count_against_together(tmp_path):
    t0 = wr.day_start(DAY)
    holes = [(t0 + h * 3600 + 300, t0 + h * 3600 + 900) for h in range(0, 24, 3)]
    pts = [p for p in _points(500.0) if not any(a <= p[0] < b for a, b in holes)]
    tl = _tl(tmp_path, [(E1, pts), (E2, _points(500.0))])
    r = routers.classify(tl)
    assert r["unknown_windows"] == 8 and r["class"] != "together"


def test_a_router_with_no_series_is_absent_not_zero(tmp_path):
    tl = _tl(tmp_path, [(E1, _points(1000.0))], epps=(E1, E2))
    assert tl.absent == [E2] and E2 not in tl[f"{DAY}T00:00:00Z"]


def test_flipping_back_and_forth_is_not_known(tmp_path):
    tl = _tl(tmp_path, [(E1, _points(lambda h: 1000.0 if h % 8 < 4 else 0.0)),
                        (E2, _points(lambda h: 0.0 if h % 8 < 4 else 1000.0))])
    r = routers.classify(tl)
    assert r["class"] == "not known" and "changed" in r["why"]


def test_together_streak_needs_the_same_routers():
    t = {"class": "together", "epps": [E1, E2]}
    assert routers.together_streak([t, t, t, t]) == (3, [E1, E2])
    assert routers.together_streak([t, {"class": "one"}, t]) == (1, [E1, E2])
    assert routers.together_streak([t, {"class": "together", "epps": [E1, E3]}]) == (1, [E1, E2])
    assert routers.together_streak([None, t]) == (0, [])


def _summary(ws, day, block, rows):
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cluster_checks": {"traffic": {
        "pools": {"pool-a": block}, "cluster": {"epps": rows}}}}))


def test_pool_day_judges_each_inference_pool_on_its_own(tmp_path):
    ws = tmp_path / "ws"
    snap = ws / "snapshots" / DAY
    # The prefill router sees every request; two decode routers share them.
    _write(snap, [(E1, _points(1000.0), {}), (E2, _points(500.0), {}),
                  (E3, _points(500.0), {})])
    _summary(ws, DAY, {"status": "mixed", "epps": [E1, E2, E3], "mode": "one",
                       "shares": {E1: 0.5, E2: 0.25, E3: 0.25}},
             [{"namespace": NS, "name": E1, "pool": "pool-a", "inference_pools": ["ip-p"]},
              {"namespace": NS, "name": E2, "pool": "pool-a", "inference_pools": ["ip-d"]},
              {"namespace": NS, "name": E3, "pool": "pool-a", "inference_pools": ["ip-d"]}])
    r = routers.pool_day(ws, DAY, "pool-a", NS, with_timeline=True)
    assert r["class"] == "together" and r["epps"] == [E2, E3]
    assert r["groups"]["ip-p"]["class"] == "one"
    lines = routers.timeline_lines(r)
    assert lines[0].startswith(f"pool pool-a on {DAY}") and any("00:00" in x for x in lines)


def test_share_line_names_the_mode_and_each_routers_share():
    line = routers.share_line({"mode": "active-active", "epps": [E1, E2],
                               "shares": {E1: 0.52, E2: 0.48},
                               "router_changes": {"joined": [], "left": []}})
    assert line == f"Routers (active-active): {E1} 52%, {E2} 48%"
    assert routers.share_line({"mode": "one", "epps": [E1], "shares": {E1: 1.0}}) is None
    one = routers.share_line({"mode": "one", "epps": [E1, E2], "primary_epp": E1,
                              "shares": {E1: 0.96, E2: 0.04}})
    assert one == f"Routers (one): {E1} 96%, {E2} 4%; main router {E1}"


def test_the_day_view_shows_each_routers_share(tmp_path):
    import phase3_fakes as fk
    import phase5_fakes as f5
    from ascender import view
    ws = fk.write_workspace(tmp_path / "ws")
    checks = f5.cluster_checks()
    checks["traffic"]["pools"]["pine"].update(
        mode="active-active", epps=["pine-epp-v1", "pine-epp-v2"],
        shares={"pine-epp-v1": 0.52, "pine-epp-v2": 0.48})
    f5.write_snapshot(ws, DAY, checks=checks)
    text = view.build(ws, DAY)
    assert "- Routers (active-active): pine-epp-v1 52%, pine-epp-v2 48%." in text
    pine = text.split("### Pool `pine`")[1]
    assert "mixed" not in pine.split("Goals")[0]
    oak = text.split("### Pool `oak`")[1].split("### Pool")[0]
    assert "Routers (" not in oak
