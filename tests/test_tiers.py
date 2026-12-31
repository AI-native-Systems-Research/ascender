"""The tier check (ascender/tiers.py) on made-up series: pool oak, one EPP,
tiers 60 and 40 (60 is more important). The holdback (value domain, bands
80 and 0, ceilings 0.75 to 1.0) gives tier 40 a ceiling of 0.875 and tier
60 one of 0.9375, so the levels are under 0.5, 0.5 to 0.875, 0.875 to
0.9375, and 0.9375 and up.

Each day is calm (saturation 0.2, 20 requests a step per tier, every TTFT
under 1 s) except a busy window from 10:00 to 10:30 at saturation 0.9.
"""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import signals, tiers as tm
from ascender import tier_replay
from detectors.core import scope

import tier_fakes as tf

HOLD = {"shape": "linear", "domain": "value", "minCeiling": 0.75, "maxCeiling": 1.0}
EDGES = (1.0, 2.0, 4.0, 8.0, 16.0)
BUSY = (10 * 3600, 10 * 3600 + 1800)
CALM_TTFT = (0.0, 1.0)
BUSY_LEVEL = "0.875 to 0.9375"


def in_bucket(n, lo_hi, edges=EDGES):
    """n requests, all in the bucket (lo, hi]: cumulative counts per edge."""
    _lo, hi = lo_hi
    return {e: (n if e >= hi else 0.0) for e in edges} | {tf.INF: n}


def busy(t, window=BUSY):
    return window[0] <= t < window[1]


def write_day(ws, day=tf.DAY, *, config="hold", sat_busy=0.9, sat_calm=0.2, window=BUSY,
              ttft=None, arrivals=None, tiers=("60", "40"), extra_pod_edges=None):
    """ttft[tier] = (calm bucket, busy bucket); arrivals[tier] = (calm, busy)
    requests per step. extra_pod_edges: a second pod for tier 60 whose
    histogram has these edges (a mixed-edge day)."""
    ttft = ttft or {}
    arrivals = arrivals or {}
    tf.write_cluster(ws)
    tf.write_verdict(ws, day, [tf.EPP])
    if config == "hold":
        tf.write_config(ws, day, {tf.EPP: tf.epp_config(holdback=HOLD)})
    elif config == "off":
        tf.write_config(ws, day, {tf.EPP: tf.epp_config(on=False)})
    sat = [tf.gauge(day, tf.epp_labels(stage=st, inference_pool="oak-pool"),
                    lambda t, k=k: (sat_busy if busy(t, window) else sat_calm) * k)
           for st, k in (("effective", 1.0), ("prefill", 1.0), ("decode", 0.5))]
    tf.write_series(ws, day, tm.SAT, sat)
    rows, req = [], []
    for tier in tiers:
        calm_b, busy_b = ttft.get(tier, (CALM_TTFT, CALM_TTFT))
        calm_n, busy_n = arrivals.get(tier, (20.0, 20.0))

        def per(t, calm_b=calm_b, busy_b=busy_b, calm_n=calm_n, busy_n=busy_n):
            return in_bucket(busy_n, busy_b) if busy(t, window) else in_bucket(calm_n, calm_b)
        lab = tf.epp_labels(priority=tier, streaming="true")
        rows += tf.histogram(day, lab, EDGES, per)
        if extra_pod_edges and tier == "60":
            lab2 = dict(lab, pod=f"{tf.EPP}-def56-uvw78")
            rows += tf.histogram(day, lab2, extra_pod_edges,
                                 lambda t: in_bucket(5.0, CALM_TTFT, extra_pod_edges))
        req.append(tf.counter(day, tf.epp_labels(priority=tier),
                              lambda t, c=calm_n, b=busy_n: b if busy(t, window) else c))
    tf.write_series(ws, day, tm.TTFT + "_bucket", rows)
    tf.write_series(ws, day, tm.REQUESTS, req)


def objective(ws, tiers_=None, target="< 4 s"):
    goal = {"id": "ttft-user-p95", "metric": 'llm_d_epp_request_ttft_seconds{streaming="true"} p95',
            "target": target, "priority": 1}
    if tiers_:
        goal["tiers"] = tiers_
    (ws / "objective.yaml").write_text(yaml.safe_dump(
        {"status": "draft", "pools": {tf.POOL: {"goals": [goal]}}}))


def check(ws, day=tf.DAY):
    doc = tm.check_day(ws, day)
    return doc, doc["pools"][tf.POOL]


@pytest.fixture
def ws(tmp_path):
    return tmp_path / "ws"


# --------------------------------------------------------------------------- #
# Levels and figures
# --------------------------------------------------------------------------- #


def test_the_moments_come_from_the_shared_run_finder_unchanged(ws):
    # one busy stretch is one moment, from the shared run finder; no minimum, no tail
    write_day(ws, window=(10 * 3600, 10 * 3600 + 1800))
    _doc, p = check(ws)
    [m] = p["moments"]
    assert (m["start"], m["end"], m["steps"], m["peak"], m["peak_at"]) == \
        ("10:00", "10:30", 60, 0.9, "10:00")
    assert m["peak_stage"] == "prefill"


def test_levels_come_from_the_ceilings_of_the_tiers_judged(ws):
    write_day(ws)
    _doc, p = check(ws)
    assert p["levels"]["edges"] == [0.5, 0.875, 0.9375]
    assert p["levels"]["names"] == ["under 0.5", "0.5 to 0.875", BUSY_LEVEL, "0.9375 and up"]
    assert p["ceilings"] == {"60": 0.9375, "40": 0.875}       # 80 and 0 carry no traffic
    assert p["steps"]["per_level"] == {"under 0.5": 2820, "0.5 to 0.875": 0, BUSY_LEVEL: 60,
                                       "0.9375 and up": 0}
    assert p["squeeze_measure"] == "ttft"
    assert "finished" in p["note"] and "never a p95" in p["queue_note"]
    row = p["per_level"][BUSY_LEVEL]["tiers"]["60"]
    assert row["ttft"]["requests"] == 1200.0
    assert row["arrivals_per_min"] == 40.0
    assert row["outcomes"] == {"not known": "no llm_d_epp_request_outcome_total stored"}
    assert row["queue"] == {"not known": f"no {tm.QUEUE}_bucket stored"}


def test_the_calm_level_is_the_same_day_under_calm(ws):
    write_day(ws)
    _doc, p = check(ws)
    used = p["calm"]["used"]["measures"]["ttft"]
    assert used["60"]["from"] == "this day" and used["60"]["p95"] == pytest.approx(0.95)
    assert p["calm"]["note"] == "a comparison level, never a target"


def test_with_no_calm_steps_the_days_before_give_the_calm_level(ws):
    write_day(ws, "2026-11-13", sat_calm=0.05)
    write_day(ws, tf.DAY)
    (ws / "tiers.yaml").write_text("pools:\n  oak: {calm: 0.1}\n")
    _doc, p = check(ws)
    used = p["calm"]["used"]["measures"]["ttft"]["60"]
    assert used["from"] == "median of 1 of the 7 days before"
    assert used["p95"] == pytest.approx(0.95)


def test_with_no_calm_steps_the_days_before_give_the_calm_arrivals_too(ws):
    # never calm today: the cause of the squeeze reads each tier's arrivals
    # against the days before, as the calm p95 does
    write_day(ws, "2026-11-13", sat_calm=0.05)
    write_day(ws, tf.DAY, **SQUEEZED)
    (ws / "tiers.yaml").write_text("pools:\n  oak: {calm: 0.1}\n")
    _doc, p = check(ws)
    assert p["calm"]["own"]["steps"] == 0
    assert p["calm"]["used"]["arrivals"]["40"] == {"per_min": 40.0,
                                                  "from": "median of 1 days before"}
    found = [f for f in p["findings"] if f["tier"] == "60"]
    assert found and all(f["cause"]["kind"] == "lower tiers" for f in found)


def test_with_no_calm_level_anywhere_it_is_not_known(ws):
    write_day(ws)
    (ws / "tiers.yaml").write_text("pools:\n  oak: {calm: 0.1}\n")
    _doc, p = check(ws)
    used = p["calm"]["used"]["measures"]["ttft"]["60"]
    assert "not known" in used
    assert all(c["result"] == "not known" for c in p["checks"]["pairs"])
    assert p["result"] == "not known"


# --------------------------------------------------------------------------- #
# The squeeze test
# --------------------------------------------------------------------------- #


def test_the_holdback_protects_the_higher_tier(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (1.0, 2.0)), "40": (CALM_TTFT, (4.0, 8.0))})
    _doc, p = check(ws)
    pair = [c for c in p["checks"]["pairs"] if c["level"] == BUSY_LEVEL][0]
    assert pair["result"] == "protected"
    assert pair["slowdown"]["60"] < pair["slowdown"]["40"]
    assert p["findings"] == [] and p["result"] == "clear"


def test_squeezed_by_the_lower_tiers_burst(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))},
              arrivals={"40": (20.0, 60.0)})
    doc, p = check(ws)
    (f,) = p["findings"]
    assert (f["kind"], f["tier"], f["lower"], f["level"]) == ("squeezed", "60", "40", BUSY_LEVEL)
    assert f["slowdown"]["60"] == pytest.approx(7.8 / 0.95, rel=1e-4)
    assert f["cause"]["kind"] == "lower tiers"
    assert f["cause"]["arrivals_rise"]["40"] == pytest.approx(3.0, rel=1e-3)
    assert p["result"] == "flagged"
    (h,) = tm.fires(doc)
    assert h["moment"]["start"] == "10:00" and h["moment"]["peak"] == 0.9
    text = tm.finding_text(h["finding"], h["moment"])
    assert "tier 60 was squeezed" in text and "Cause: the lower tiers" in text


def test_slowed_by_its_own_burst(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))},
              arrivals={"60": (20.0, 50.0)})
    objective(ws, target="< 4 s")
    _doc, p = check(ws)
    kinds = sorted((f["kind"], f["tier"]) for f in p["findings"])
    assert kinds == [("squeezed", "60"), ("unprotected", "60")]
    assert all(f["cause"]["kind"] == "own burst" for f in p["findings"])
    un = [f for f in p["findings"] if f["kind"] == "unprotected"][0]
    assert un["share_over"] == 1.0 and un["allowed"] == 0.05 and un["goal"] == "ttft-user-p95"


def test_neither_rose_is_the_pool(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    _doc, p = check(ws)
    (f,) = p["findings"]
    assert f["cause"]["kind"] == "pool" and "prompt_tokens_mean" in f["cause"]
    assert "capacity fell or prompts grew" in f["cause_text"]


def test_a_calm_hour_workload_difference_is_no_flag(ws):
    # tier 60's prompts are bigger: it is slower than 40 all day, calm or busy,
    # and slows down no more than 40 does when busy
    write_day(ws, ttft={"60": ((1.0, 2.0), (2.0, 4.0)), "40": ((0.0, 1.0), (1.0, 2.0))})
    _doc, p = check(ws)
    pair = [c for c in p["checks"]["pairs"] if c["level"] == BUSY_LEVEL][0]
    assert pair["p95"]["60"] > pair["p95"]["40"]
    assert pair["result"] == "protected" and p["findings"] == []


def test_too_few_requests_is_not_known(ws):
    write_day(ws, window=(10 * 3600, 10 * 3600 + 60),
              ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    _doc, p = check(ws)
    pair = [c for c in p["checks"]["pairs"] if c["level"] == BUSY_LEVEL][0]
    assert pair["result"] == "not known" and pair["why"] == "fewer than 100 requests"
    assert p["findings"] == [] and p["result"] == "not known"


def test_no_flow_control_uses_the_default_levels_and_only_unprotected(ws):
    write_day(ws, config="off", ttft={"60": (CALM_TTFT, (4.0, 8.0)),
                                      "40": (CALM_TTFT, (1.0, 2.0))})
    objective(ws, target="< 4 s")
    _doc, p = check(ws)
    assert p["levels"]["edges"] == [0.5, 0.75, 1.0]
    assert "only 'unprotected' can fire" in p["levels"]["note"]
    assert "does not enforce priority" in p["flow_control"]["summary"]
    assert p["checks"]["pairs"] == []
    assert [(f["kind"], f["tier"]) for f in p["findings"]] == [("unprotected", "60")]


@pytest.mark.parametrize("config", ["off", "hold"])
def test_a_pool_with_one_tier_is_never_unprotected(ws, config):
    # Tier 60 alone, over its target while busy: with no other tier to be
    # protected from, the flag would only repeat the SLO miss (issue #192).
    write_day(ws, config=config, tiers=("60",), ttft={"60": (CALM_TTFT, (4.0, 8.0))})
    objective(ws, target="< 4 s")
    _doc, p = check(ws)
    assert p["tiers"] == ["60"]
    assert p["findings"] == [] and p["checks"]["targets"] == []
    assert p["checks"]["why"] == ("one tier only: no tier pair, and no other tier to "
                                  "protect it from")


def test_mixed_bucket_edges_are_dropped_and_said(ws):
    write_day(ws, extra_pod_edges=(1.0, 2.0, 3.0, 4.0, 8.0, 16.0),
              ttft={"60": (CALM_TTFT, (1.0, 2.0)), "40": (CALM_TTFT, (4.0, 8.0))})
    _doc, p = check(ws)
    assert p["edges_dropped"] == {"ttft": [3.0]}
    row = p["per_level"]["under 0.5"]["tiers"]["60"]["ttft"]
    # the last step of the day has no point after it, so 2819 calm steps count
    assert row["requests"] == 2819 * 25.0 and row["p95"] == pytest.approx(0.95)


def test_no_saturation_signal_is_not_known(ws):
    write_day(ws)
    for f in (ws / "snapshots" / tf.DAY / "series" / tm.SAT).iterdir():
        f.unlink()
    _doc, p = check(ws)
    assert p["result"] == "not known" and "no saturation data" in p["why"]


# --------------------------------------------------------------------------- #
# Settings, the stored result and the flags
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("text,error", [
    ("pools:\n  oak: {calm: 2}\n", "calm: a saturation level"),
    ("pools:\n  oak: {min_requests: 0}\n", "min_requests: a whole number"),
    ("pools:\n  oak: {levels: [0]}\n", "levels: a list of saturation edges"),
    ("pools:\n  oak: {colour: red}\n", "colour: not a setting"),
    ("- a\n", "must be a mapping"),
])
def test_bad_settings_say_what_is_wrong(ws, text, error):
    ws.mkdir(parents=True)
    (ws / "tiers.yaml").write_text(text)
    with pytest.raises(tm.TierError, match=error):
        tm.load_config(ws)


def test_extra_level_edges_are_added(ws):
    write_day(ws)
    (ws / "tiers.yaml").write_text("pools:\n  oak: {levels: [0.7]}\n")
    _doc, p = check(ws)
    assert p["levels"]["edges"] == [0.5, 0.7, 0.875, 0.9375]


def test_run_writes_once_and_the_same_input_gives_the_same_file(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    doc, ran = tm.run(ws, tf.DAY)
    path = tm.path_for(ws, tf.DAY)
    first = path.read_bytes()
    assert ran and json.loads(first)["schema"] == tm.SCHEMA
    _doc, ran = tm.run(ws, tf.DAY)
    assert not ran
    tm.run(ws, tf.DAY, redo=True)
    assert path.read_bytes() == first
    (ws / "tiers.yaml").write_text("pools:\n  oak: {slowdown: 20}\n")
    doc, ran = tm.run(ws, tf.DAY)
    assert ran and doc["pools"][tf.POOL]["findings"] == []


def test_a_flag_is_watch_only_until_turned_on(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    doc, _ = tm.run(ws, tf.DAY)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    kw = dict(ws=ws, path=tm.path_for(ws, tf.DAY), snap_id=tf.DAY,
              cluster_id=cluster.cluster_id, pool_id=tf.POOL, watch={})
    (s,) = signals.tier_signals(doc, **kw)
    assert s["key"] == {"source": "tiers", "kind": "squeezed", "tier": "60", "measure": "ttft",
                        "pool": tf.POOL, "cluster": "madeup"}
    assert s["level"] == "changed" and s["watch_why"] == signals.NEW_SOURCES["tiers"]
    assert "tier 60 was squeezed" in s["summary"]
    (on,) = signals.tier_signals(doc, turned_on=["tiers"], **kw)
    assert on["watch_why"] is None and on["fingerprint"] == s["fingerprint"]


def test_the_command_checks_a_day(ws, capsys):
    from ascender import cli
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    assert cli.main(["tiers", "check", "--workspace", str(ws), "--day", tf.DAY]) == 0
    out = capsys.readouterr().out
    assert "oak: 1 tier flag(s); 1 busy moment(s)" in out and "tier 60 was squeezed" in out


# --------------------------------------------------------------------------- #
# The replay
# --------------------------------------------------------------------------- #


def test_the_replay_adds_days_up_and_writes_nothing_to_the_snapshots(ws, tmp_path, capsys):
    from ascender import cli
    write_day(ws, "2026-11-13", ttft={"60": (CALM_TTFT, (1.0, 2.0)),
                                      "40": (CALM_TTFT, (4.0, 8.0))})
    write_day(ws, tf.DAY, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    before = sorted(p.relative_to(ws) for p in ws.rglob("*"))
    got = tier_replay.replay(ws, out=lambda _s: None)
    rep = got["report"]
    assert rep["days"] == ["2026-11-13", tf.DAY]
    assert rep["hours_per_level"][tf.POOL] == {"under 0.5": 47.0, BUSY_LEVEL: 1.0}
    t60 = rep["p95_by_level"][tf.POOL]["ttft"]["tiers"]["60"][BUSY_LEVEL]
    assert t60["requests"] == 2400.0
    assert [(f["day"], f["kind"]) for f in rep["flags"]] == [(tf.DAY, "squeezed")]
    out = tmp_path / "replay"
    assert cli.main(["tiers", "replay", "--workspace", str(ws), "--out", str(out)]) == 0
    assert sorted(p.relative_to(ws) for p in ws.rglob("*")) == before
    md = (out / "report.md").read_text()
    assert "## oak" in md and "streaming TTFT p95 per tier by level" in md
    assert (out / f"{tf.DAY}.json").is_file()


def test_the_replay_tries_draft_targets_without_touching_objective_yaml(ws, tmp_path):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))},
              arrivals={"60": (20.0, 50.0)})
    objective(ws, target="< 4 s")
    draft = tmp_path / "draft.yaml"
    (ws / "objective.yaml").rename(draft)
    rep = tier_replay.replay(ws, objective=draft, out=lambda _s: None)["report"]
    assert not (ws / "objective.yaml").exists()
    assert sorted(f["kind"] for f in rep["flags"]) == ["squeezed", "unprotected"]
    assert rep["objective"] == str(draft)


def test_a_lower_tier_with_few_requests_does_not_decide_the_cause(ws):
    # tier 0: a handful of requests at the busy level (60), its arrivals up 3x
    write_day(ws, tiers=("60", "40", "0"),
              ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))},
              arrivals={"60": (20.0, 50.0), "0": (0.3, 1.0)})
    objective(ws, target="< 4 s")
    _doc, p = check(ws)
    un = [f for f in p["findings"] if f["kind"] == "unprotected" and f["tier"] == "60"]
    assert un and all(f["cause"]["kind"] == "own burst" for f in un)
    assert un[0]["cause"]["left_out"] == {"tiers": ["0"],
                                          "why": "fewer than 100 requests at the level"}
    assert "tier 0 left out: fewer than 100 requests at the level" in un[0]["cause_text"]


# --------------------------------------------------------------------------- #
# The trace: the day in windows, for the evidence line (ascender/evidence.py)
# --------------------------------------------------------------------------- #


def test_the_trace_is_saved_per_tier_and_window(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    doc, _ran = tm.run(ws, tf.DAY)
    tr = json.loads(tm.path_for(ws, tf.DAY).read_text())["pools"][tf.POOL]["trace"]
    # 20 requests a step: a 5 m window holds 200, so auto picks the shortest
    assert tr["measure"] == "ttft" and tr["length"] == "5m"
    assert tr["chosen"].startswith("auto: the shortest of 5m, 15m, 30m, 1h")
    assert tr["min_point_requests"] == tm.TRACE_MIN
    assert sorted(tr["tiers"]) == ["40", "60"]
    reqs, p95 = tr["tiers"]["60"]["requests"], tr["tiers"]["60"]["p95"]
    assert len(reqs) == len(p95) == 288
    assert reqs[0] == 200.0 and p95[0] == pytest.approx(0.95)
    # 10:00 to 10:30 is busy: tier 60's TTFT sits in (4, 8]
    assert p95[120] == pytest.approx(7.8) and p95[119] == pytest.approx(0.95)
    # the line works the slowdown out from p95 and the calm level
    from ascender import evidence
    (r,) = evidence.tiers(doc, tf.POOL, tf.DAY)
    line = {ln["name"]: ln["points"] for ln in r["lines"]}["tier 60"]
    assert line[120]["value"] == pytest.approx(7.8 / 0.95) and line[120]["state"] == "missed"
    assert line[0]["value"] == pytest.approx(1.0) and line[0]["state"] == "met"
    t0 = tf.wr.day_start(tf.DAY)
    assert r["busy"] == [{"start": t0 + BUSY[0], "end": t0 + BUSY[1]}]


def test_auto_picks_a_longer_window_when_the_short_one_is_thin(ws):
    # 1 request a step: 10 in a 5 m window (under 20), 30 in a 15 m one
    write_day(ws, arrivals={"60": (1.0, 1.0), "40": (1.0, 1.0)})
    _doc, p = check(ws)
    tr = p["trace"]
    assert tr["length"] == "15m" and len(tr["tiers"]["60"]["requests"]) == 96
    assert "5m too thin: tier 60's median window had 10" in tr["chosen"]
    assert tr["tiers"]["60"]["requests"][0] == 30.0 and tr["tiers"]["60"]["p95"][0] is not None


def test_even_an_hour_too_thin_keeps_1h_with_gaps(ws):
    write_day(ws, arrivals={"60": (0.1, 0.1), "40": (0.1, 0.1)})
    (ws / "tiers.yaml").write_text("defaults: {min_requests: 1}\n")
    _doc, p = check(ws)
    tr = p["trace"]
    assert tr["length"] == "1h" and "even 1h was too thin" in tr["chosen"]
    assert tr["tiers"]["60"]["requests"][0] == pytest.approx(12.0)
    assert tr["tiers"]["60"]["p95"][0] is None          # under 20 requests: no p95


def test_trace_window_set_in_tiers_yaml_is_honoured(ws):
    write_day(ws)
    (ws / "tiers.yaml").write_text("pools:\n  oak: {trace_window: 15m}\n")
    _doc, p = check(ws)
    assert p["settings"]["trace_window"] == "15m"
    assert p["trace"]["length"] == "15m" and p["trace"]["chosen"] == (
        "set in tiers.yaml: trace_window 15m")
    assert len(p["trace"]["tiers"]["40"]["p95"]) == 96


@pytest.mark.parametrize("text", ["pools:\n  oak: {trace_window: 7m}\n",
                                  "defaults: {trace_window: 300}\n",
                                  "defaults: {trace_window: often}\n"])
def test_a_bad_trace_window_is_refused(ws, text):
    ws.mkdir(parents=True)
    (ws / "tiers.yaml").write_text(text)
    with pytest.raises(tm.TierError, match="trace_window: auto, or a window length"):
        tm.load_config(ws)


def test_the_trace_changes_no_other_result(ws):
    write_day(ws, ttft={"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))})
    _doc, auto = check(ws)
    (ws / "tiers.yaml").write_text("defaults: {trace_window: 1h}\n")
    _doc, hour = check(ws)
    for p in (auto, hour):
        p.pop("trace")
        p["settings"].pop("trace_window")
    assert auto == hour
    assert auto["result"] == "flagged" and auto["findings"]


# --------------------------------------------------------------------------- #
# Not read is not known, never 0
# --------------------------------------------------------------------------- #


def _lose(ws, metric, start_s, end_s, day=tf.DAY, tier=None):
    """The saved points of `metric` from start_s to end_s (seconds after
    midnight) are lost, as when a chunk could not be fetched. `tier`: only
    that tier's series."""
    import gzip
    for f in (ws / "snapshots" / day / "series" / metric).glob("*.json.gz"):
        doc = json.loads(gzip.decompress(f.read_bytes()))
        t0 = tm.wr.day_start(day)
        for r in doc["body"]["data"]["result"]:
            if tier is not None and r["metric"].get("priority") != tier:
                continue
            r["values"] = [v for v in r["values"]
                           if not (t0 + start_s <= float(v[0]) < t0 + end_s)]
        f.write_bytes(gzip.compress(json.dumps(doc).encode()))


SQUEEZED = {"ttft": {"60": (CALM_TTFT, (4.0, 8.0)), "40": (CALM_TTFT, (1.0, 2.0))},
            "arrivals": {"40": (20.0, 60.0)}}


def test_a_lower_tier_whose_histogram_was_not_read_is_not_left_out_as_few(ws):
    # tier 40's TTFT is lost in the busy window, its counter is not: its
    # arrivals still rose 3x, so the lower tiers are the cause
    write_day(ws, **SQUEEZED)
    objective(ws, target="< 4 s")
    _lose(ws, tm.TTFT + "_bucket", *BUSY, tier="40")
    _doc, p = check(ws)
    assert "not known" in p["per_level"][BUSY_LEVEL]["tiers"]["40"]["ttft"]
    un = [f for f in p["findings"] if f["kind"] == "unprotected" and f["tier"] == "60"]
    assert un and all(f["cause"]["kind"] == "lower tiers" for f in un)
    assert all("left_out" not in f["cause"] for f in un)


def test_a_level_whose_steps_were_not_read_has_no_request_count_and_no_lump(ws):
    """The TTFT points of the whole busy window are lost: that level's
    figures are not known (never 0 requests), and the window's requests are
    not put into the calm step before it."""
    write_day(ws, **SQUEEZED)
    _lose(ws, tm.TTFT + "_bucket", BUSY[0], BUSY[1])
    _doc, p = check(ws)
    row = p["per_level"][BUSY_LEVEL]["tiers"]
    assert all("not known" in row[t]["ttft"] for t in ("60", "40"))
    pair = [c for c in p["checks"]["pairs"] if c["level"] == BUSY_LEVEL][0]
    assert pair["result"] == "not known" and "was read" in pair["why"]
    own = p["calm"]["own"]["measures"]["ttft"]
    assert own["40"]["p95"] == pytest.approx(0.95) and own["60"]["p95"] == pytest.approx(0.95)


def test_an_outage_next_to_the_busy_window_does_not_hide_a_squeeze(ws):
    """No point of any metric from 09:30 to 10:15: the gap's busy requests
    do not land in the last calm step, so the calm level stays and the
    squeeze in the busy part read is still flagged."""
    write_day(ws, **SQUEEZED)
    for metric in (tm.TTFT + "_bucket", tm.SAT, tm.REQUESTS):
        _lose(ws, metric, 9 * 3600 + 1800, 10 * 3600 + 900)
    _doc, p = check(ws)
    assert p["calm"]["own"]["measures"]["ttft"]["60"]["p95"] == pytest.approx(0.95)
    assert p["result"] == "flagged"
    assert [(f["kind"], f["tier"]) for f in p["findings"]] == [("squeezed", "60")]


def test_a_holdback_day_with_no_histogram_does_not_say_no_holdback(ws):
    import shutil
    write_day(ws)
    shutil.rmtree(ws / "snapshots" / tf.DAY / "series" / (tm.TTFT + "_bucket"))
    _doc, p = check(ws)
    assert p["flow_control"]["on"] == "on" and p["ceilings"] == {}
    assert "no priority holdback" not in p["levels"].get("note", "")
    assert "not read" in p["levels"]["from"]


def test_a_target_at_a_level_whose_steps_were_not_read_is_not_a_small_count(ws):
    """The TTFT points of the whole busy window are lost: the tier target
    check at that level is not known because nothing was read, not because
    of "fewer than N requests"."""
    write_day(ws, **SQUEEZED)
    objective(ws, target="< 4 s")
    _lose(ws, tm.TTFT + "_bucket", BUSY[0], BUSY[1])
    _doc, p = check(ws)
    rows = [c for c in p["checks"]["targets"] if c["level"] == BUSY_LEVEL]
    assert rows and all(r["result"] == "not known" for r in rows)
    assert all("was read" in r["why"] and "fewer than" not in r["why"] for r in rows)
    assert all(r["requests"] is None for r in rows)
