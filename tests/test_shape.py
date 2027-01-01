"""The workload shape alert (ascender/shape.py), on made-up days with a point
every 30 s. Pool pine, EPP pine-epp-v1; tiers 40 and 0."""
from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest
import yaml

import phase3_fakes as fk
from ascender import goals, shape, signals
from test_slo import DROP, EPP, INF, _dense, _hist, _write

DAYS = [(date(2026, 11, 10) + timedelta(days=i)).isoformat() for i in range(10)]


@pytest.fixture
def ws(tmp_path):
    return fk.write_workspace(tmp_path / "ws", objective=False)


def write_day(ws, day, *, rate=3600.0, busy=1.0, tiers=None, prompt=None, answer=None,
              cached=0.25, models=None):
    """rate: requests an hour (tier 40 two thirds, tier 0 a third), `busy` times
    that at 14:00. tiers/models: {value: share}."""
    snap = fk.write_day(ws, day, drop=DROP)
    tiers = tiers or {"40": 2 / 3, "0": 1 / 3}
    models = models or {"m-a": 1.0}
    rows = []
    for tier, ts in tiers.items():
        for model, ms in models.items():
            per = (lambda h, x=ts * ms: rate * x * (busy if h == 14 else 1.0))
            rows.append((dict(EPP, priority=tier, model_name=model, api_surface="chat",
                              fairness_id="a"), _dense(day, per)))
    # a tier whose series carries no requests is no tier
    rows.append((dict(EPP, priority="99", model_name="m-a", api_surface="chat"),
                 _dense(day, 0.0, base=5.0)))
    _write(snap, "llm_d_epp_request_total", rows)
    prompt = prompt or {"40": {512.0: 0.3, 1024.0: 0.5, 4096.0: 1.0, INF: 1.0},
                        "0": {512.0: 0.1, 1024.0: 0.2, 4096.0: 1.0, INF: 1.0}}
    answer = answer or {t: {256.0: 0.5, 1024.0: 0.97, 8192.0: 1.0, INF: 1.0} for t in prompt}
    for fam, shares in (("llm_d_epp_request_input_tokens", prompt),
                        ("llm_d_epp_request_output_tokens", answer)):
        hist = []
        for tier, b in shares.items():
            n = rate * tiers.get(tier, 0.0)
            hist += _hist(day, dict(EPP, priority=tier),
                          lambda h, b=b, n=n: {le: c * n for le, c in b.items()})
        _write(snap, fam + "_bucket", hist)
    _write(snap, "llm_d_epp_request_input_tokens_sum", [(EPP, _dense(day, rate * 2000.0))])
    _write(snap, "llm_d_epp_request_cached_tokens_sum",
           [(EPP, _dense(day, rate * 2000.0 * cached))])
    return snap


def _pine(doc):
    return doc["pools"]["pine"]


def _row(doc, dim, part):
    return _pine(doc)["compare"]["dimensions"][dim]["parts"][part]


def _bands(ws, **bands):
    (ws / "shape.yaml").write_text(yaml.safe_dump({"pools": {"pine": {"bands": bands}}}))


# --------------------------------------------------------------------------- #
# One day's numbers
# --------------------------------------------------------------------------- #


def test_the_days_numbers(ws):
    write_day(ws, DAYS[0], busy=3.0)
    v = _pine(shape.check_day(ws, DAYS[0]))["values"]
    hour = 3600.0 / 3600
    assert v["request_rate_peak"]["parts"]["all"] == pytest.approx(3 * hour)
    assert v["request_rate_mean"]["parts"]["all"] == pytest.approx(
        (23 * 3600 + 3 * 3600 - 3600 / 120) / 86400, rel=1e-6)
    assert v["peak_to_mean"]["parts"]["all"] == pytest.approx(3 / (26 / 24), rel=1e-3)
    assert v["tier_mix"]["parts"] == {"0": pytest.approx(1 / 3), "40": pytest.approx(2 / 3)}
    assert "99" not in v["tier_mix"]["parts"]               # no requests, no tier
    assert v["model_mix"]["parts"] == {"m-a": 1.0} and v["api_mix"]["parts"] == {"chat": 1.0}
    # tier 40: 30% under 512, 50% under 1024: p50 at 1024; p95 in 1024-4096
    assert v["prompt_tokens_p50"]["parts"]["40"] == pytest.approx(1024.0)
    assert v["prompt_tokens_p95"]["parts"]["40"] == pytest.approx(1024 + 3072 * 0.9)
    assert v["cached_share"]["parts"]["all"] == pytest.approx(0.25)


def test_each_hours_request_rate_is_saved_for_the_evidence_line(ws):
    write_day(ws, DAYS[0], busy=3.0)
    doc = shape.check_day(ws, DAYS[0])
    v = _pine(doc)["values"]["request_rate_mean"]
    assert len(v["hours"]) == 24
    assert v["hours"][14] == pytest.approx(3.0)            # the busy hour
    assert v["hours"][3] == pytest.approx(1.0)
    assert sum(v["hours"]) / 24 == pytest.approx(v["parts"]["all"], rel=1e-6)
    # the request rate's day line comes from it; nothing else changes
    from ascender import evidence
    (hourly, *_rest) = evidence.shape(ws, "pine", DAYS[0], docs={DAYS[0]: doc})
    assert hourly["key"]["view"] == "hours"
    assert hourly["caption"].startswith("busiest hour 14:00 UTC: 3/s")


def test_a_tier_with_few_requests_has_no_size_and_a_size_past_the_last_edge_is_not_known(ws):
    write_day(ws, DAYS[0], tiers={"40": 0.99, "0": 0.01},
              answer={"40": {256.0: 0.5, 1024.0: 0.6, 8192.0: 0.7, INF: 1.0},
                      "0": {256.0: 0.5, 1024.0: 0.97, 8192.0: 1.0, INF: 1.0}})
    v = _pine(shape.check_day(ws, DAYS[0]))["values"]
    # tier 0: 36 requests an hour, over 800 a day: enough; an hour's worth is not
    assert "0" in v["answer_tokens_p50"]["parts"]
    assert "at least 8192" in v["answer_tokens_p95"]["not_known"]["40"]
    (ws / "shape.yaml").write_text("pools:\n  pine:\n    min_requests: 1000\n")
    v = _pine(shape.check_day(ws, DAYS[0]))["values"]
    assert "fewer than min_requests (1000)" in v["answer_tokens_p50"]["not_known"]["0"]


def test_a_size_from_only_a_plus_inf_bucket_is_not_known(ws):
    write_day(ws, DAYS[0], answer={"40": {INF: 1.0},
                                   "0": {256.0: 0.5, 1024.0: 0.97, 8192.0: 1.0, INF: 1.0}})
    v = _pine(shape.check_day(ws, DAYS[0]))["values"]
    assert v["answer_tokens_p50"]["not_known"]["40"] == "the histogram has only a +Inf bucket"
    assert "40" not in v["answer_tokens_p50"]["parts"] and "0" in v["answer_tokens_p50"]["parts"]


def test_a_stopped_pool_has_no_numbers_and_says_why(ws):
    fk.write_day(ws, DAYS[0], drop=DROP, stopped=["pine"])
    v = _pine(shape.check_day(ws, DAYS[0]))["values"]
    assert all("stopped" in d["why"] for d in v.values())


# --------------------------------------------------------------------------- #
# Against normal
# --------------------------------------------------------------------------- #


def test_a_change_fires_only_on_the_second_day_in_a_row(ws):
    _bands(ws, request_rate_peak=1.5)
    for d in DAYS[:7]:
        write_day(ws, d)
    write_day(ws, DAYS[7], busy=2.0)
    write_day(ws, DAYS[8], busy=2.0)
    one = shape.check_day(ws, DAYS[7])
    r = _row(one, "request_rate_peak", "all")
    assert r["outside"] is True and r["fires"] is False and r["normal_days"] == 7
    assert r["change"] == pytest.approx(2.0)
    two = shape.check_day(ws, DAYS[8])
    r = _row(two, "request_rate_peak", "all")
    assert r["outside"] and r["outside_day_before"] and r["fires"]
    assert [f["dimension"] for f in shape.fires(two)] == ["request_rate_peak"]


def test_a_drop_then_a_rise_fires_nothing(ws):
    # A quiet day, then a busy one: outside both days, but not the same way,
    # so not a lasting change (issue #192).
    _bands(ws, request_rate_peak=1.5)
    for d in DAYS[:7]:
        write_day(ws, d)
    write_day(ws, DAYS[7], rate=1200.0)
    write_day(ws, DAYS[8], busy=2.0)
    doc = shape.check_day(ws, DAYS[8])
    r = _row(doc, "request_rate_peak", "all")
    assert r["fires"] is False and shape.fires(doc) == []
    assert r["outside"] is True and r["outside_day_before"] is True
    assert r["direction"] == "up" and r["direction_day_before"] == "down"


def test_a_drop_two_days_in_a_row_fires(ws):
    _bands(ws, request_rate_peak=1.5)
    for d in DAYS[:7]:
        write_day(ws, d)
    write_day(ws, DAYS[7], rate=1200.0)
    write_day(ws, DAYS[8], rate=1200.0)
    r = _row(shape.check_day(ws, DAYS[8]), "request_rate_peak", "all")
    assert r["direction"] == r["direction_day_before"] == "down" and r["fires"] is True


def test_a_number_with_no_band_is_compared_and_fires_nothing(ws):
    for d in DAYS[:9]:
        write_day(ws, d, busy=1.0 if d < DAYS[7] else 5.0)
    doc = shape.check_day(ws, DAYS[8])
    r = _row(doc, "request_rate_peak", "all")
    assert r["band"] is None and r["outside"] is None and r["fires"] is False
    assert r["change"] == pytest.approx(5.0)
    assert "no bands set" in shape.lines(doc)[0]


def test_a_share_band_is_in_points(ws):
    _bands(ws, tier_mix=0.10)
    for d in DAYS[:7]:
        write_day(ws, d)
    for d in DAYS[7:9]:
        write_day(ws, d, tiers={"40": 0.5, "0": 0.5})
    r = _row(shape.check_day(ws, DAYS[8]), "tier_mix", "0")
    assert r["change"] == pytest.approx(0.5 - 1 / 3, abs=1e-5) and r["fires"]


def test_a_mix_part_gone_today_counts_as_0_on_every_known_day_it_was_missing(ws):
    # m-b is on five of the seven days before and gone today: its normal is
    # the median over all seven days, two of them 0, not over its five days
    _bands(ws, model_mix=0.15)
    shares = [None, None, 0.05, 0.10, 0.30, 0.35, 0.40, None, None]
    for d, x in zip(DAYS, shares):
        write_day(ws, d, models={"m-a": 1.0 - x, "m-b": x} if x else None)
    r = _row(shape.check_day(ws, DAYS[8]), "model_mix", "m-b")
    assert r["value"] == 0.0 and r["normal_days"] == 7
    assert r["normal"] == pytest.approx(0.10, abs=1e-5)
    assert r["outside"] is False and not r["fires"]


def test_a_new_tier_fires_on_its_second_day_with_no_band(ws):
    for d in DAYS[:7]:
        write_day(ws, d)
    for d in DAYS[7:9]:
        write_day(ws, d, tiers={"40": 0.6, "0": 0.35, "75": 0.05})
    doc = shape.check_day(ws, DAYS[8])
    r = _row(doc, "new_tier", "75")
    assert r["normal"] == 0.0 and r["value"] == pytest.approx(0.05) and r["fires"]
    assert [(f["dimension"], f["part"]) for f in shape.fires(doc)] == [("new_tier", "75")]


def test_missing_days_are_skipped_and_said(ws):
    for d in (DAYS[0], DAYS[2], DAYS[4], DAYS[6]):
        write_day(ws, d)
    write_day(ws, DAYS[7])
    c = _pine(shape.check_day(ws, DAYS[7]))["compare"]
    assert [m["day"] for m in c["missing_days"]] == [DAYS[1], DAYS[3], DAYS[5]]
    assert c["dimensions"]["request_rate_peak"]["parts"]["all"]["normal_days"] == 4
    # three of seven is too few for a normal
    write_day(ws, DAYS[8])
    (ws / "snapshots" / DAYS[2] / "verdict" / "summary.json").unlink()
    (ws / "snapshots" / DAYS[4] / "verdict" / "summary.json").unlink()
    r = _row(shape.check_day(ws, DAYS[8]), "request_rate_peak", "all")
    assert "normal needs 4 of the 7 days" in r["why"]


def test_earlier_days_come_from_their_shape_json_when_there_is_one(ws):
    for d in DAYS[:8]:
        write_day(ws, d)
    shape.run(ws, DAYS[6])
    days = shape.Days(ws, __import__("detectors.core.scope", fromlist=["x"]).load_cluster(
        ws / "cluster.yaml"), {})
    shape.check_day(ws, DAYS[7], days=days, config={})
    assert days.get(DAYS[6], "pine")[2] == "shape.json"
    assert days.get(DAYS[5], "pine")[2] == "snapshot"


def test_a_new_shape_yaml_checks_the_day_again(ws):
    write_day(ws, DAYS[0])
    assert shape.run(ws, DAYS[0])[1] is True
    assert shape.run(ws, DAYS[0])[1] is False
    _bands(ws, cached_share=0.2)
    assert shape.run(ws, DAYS[0])[1] is True


@pytest.mark.parametrize("bands,word", [({"request_rate_peak": 0.5}, "over 1"),
                                        ({"tier_mix": 1.5}, "between 0 and 1"),
                                        ({"speed": 2.0}, "not one of")])
def test_bad_bands_are_refused(ws, bands, word):
    with pytest.raises(shape.ShapeError, match=word):
        shape.pool_settings({"pools": {"pine": {"bands": bands}}})


def test_a_defaults_block_applies_to_a_pool_with_no_bands_of_its_own(ws):
    (ws / "shape.yaml").write_text("defaults:\n  bands:\n    request_rate_peak: 1.5\n"
                                   "  min_requests: 50\n")
    for d in DAYS[:7]:
        write_day(ws, d)
    for d in DAYS[7:9]:
        write_day(ws, d, busy=2.0)
    doc = shape.check_day(ws, DAYS[8])
    assert _pine(doc)["settings"] == {"bands": {"request_rate_peak": 1.5}, "new_share": 0.01,
                                      "min_requests": 50}
    assert [f["dimension"] for f in shape.fires(doc)] == ["request_rate_peak"]


def test_a_pools_own_bands_replace_the_defaults(ws):
    (ws / "shape.yaml").write_text(yaml.safe_dump(
        {"defaults": {"bands": {"request_rate_peak": 1.5}, "min_requests": 50},
         "pools": {"pine": {"bands": {"tier_mix": 0.10}}}}))
    for d in DAYS[:7]:
        write_day(ws, d)
    for d in DAYS[7:9]:
        write_day(ws, d, busy=2.0)
    doc = shape.check_day(ws, DAYS[8])
    # the pool's bands replace the default bands; min_requests still comes from defaults
    assert _pine(doc)["settings"] == {"bands": {"tier_mix": 0.10}, "new_share": 0.01,
                                      "min_requests": 50}
    assert _row(doc, "request_rate_peak", "all")["band"] is None
    assert shape.fires(doc) == []


def test_bad_default_bands_are_refused():
    with pytest.raises(shape.ShapeError, match="defaults.bands.tier_mix"):
        shape.pool_settings({"defaults": {"bands": {"tier_mix": 2.0}}})


def test_the_default_bands_load_and_cover_five_numbers_only():
    s = shape.default_bands_config()[shape.DEFAULTS_KEY]
    assert s["bands"] == {"answer_tokens_p95": 2.0, "model_mix": 0.15,
                          "prompt_tokens_p95": 2.0, "request_rate_peak": 2.0, "tier_mix": 0.15}


def test_the_same_day_gives_the_same_file(ws):
    for d in DAYS[:3]:
        write_day(ws, d)
    one = json.dumps(shape.check_day(ws, DAYS[2]), sort_keys=True, allow_nan=False)
    assert one == json.dumps(shape.check_day(ws, DAYS[2]), sort_keys=True, allow_nan=False)


# --------------------------------------------------------------------------- #
# Flags
# --------------------------------------------------------------------------- #


def _flags(ws, day):
    goals.run(ws, day, redo=True)
    shape.run(ws, day, redo=True)
    return [s for s in signals.build(ws, day)["signals"] if s["source"] == "shape"]


def test_shape_flags_start_watch_only_and_name_no_day(ws):
    _bands(ws, request_rate_peak=1.5)
    for d in DAYS[:7]:
        write_day(ws, d)
    for d in DAYS[7:10]:
        write_day(ws, d, busy=2.0)
    (a,) = _flags(ws, DAYS[8])
    (b,) = _flags(ws, DAYS[9])
    assert a["key"] == {"source": "shape", "dimension": "request_rate_peak", "part": "all",
                        "pool": "pine", "cluster": "madeup"}
    assert a["fingerprint"] == b["fingerprint"] and a["level"] == "changed"
    assert a["watch_only"] and "turned_on: [shape]" in a["watch_why"]
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text("turned_on: [shape]\n")
    (a,) = _flags(ws, DAYS[8])
    assert signals.opens_case(a)
    # taking shape out of turned_on is the off switch
    (ws / "rules" / "watch-only.yaml").write_text("turned_on: [slo]\n")
    (a,) = _flags(ws, DAYS[8])
    assert a["watch_only"] and not signals.opens_case(a)
    assert "is off" in a["watch_why"] and "add shape to turned_on" in a["watch_why"]


def test_the_grouping_draft_names_a_shape_flag():
    from ascender.cases import group
    sig = {"source": "shape", "key": {"source": "shape", "dimension": "tier_mix", "part": "0"},
           "what": "tier_mix 0"}
    assert group._auto_label(sig) == "shape-tier-mix-0"


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #


def test_the_replay_writes_nothing_and_shows_both_checks(ws):
    from test_slo import GOALS, _objective
    _objective(ws, [GOALS[0]])
    for d in DAYS[:7]:
        write_day(ws, d)
    for d in DAYS[7:9]:
        write_day(ws, d, tiers={"40": 0.6, "0": 0.35, "75": 0.05})
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    rows = shape.replay(ws, DAYS[:9])
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before
    assert [r["day"] for r in rows] == DAYS[:9]
    assert [x["what"] for x in rows[8]["shape"]] == ["new_tier 75"]
    text = shape.replay_text(rows)
    assert f"| {DAYS[8]} | none | pine: new_tier 75:" in text
    assert "| pine | request_rate_peak | all |" in text


def test_the_replay_cli_tries_other_bands(ws, tmp_path, capsys):
    from ascender import cli
    for d in DAYS[:9]:
        write_day(ws, d, busy=1.0 if d < DAYS[7] else 2.0)
    bands = tmp_path / "try.yaml"
    bands.write_text("pools:\n  pine:\n    bands:\n      request_rate_peak: 1.5\n")
    out = tmp_path / "replay.md"
    assert cli.main(["shape", "replay", "--workspace", str(ws), "--bands", str(bands),
                     "--out", str(out)]) == 0
    assert f"| {DAYS[8]} | none | pine: request_rate_peak:" in out.read_text()
    assert not (ws / "shape.yaml").exists()


def test_the_replay_cli_tries_the_default_bands(ws, tmp_path):
    from ascender import cli
    for d in DAYS[:9]:
        write_day(ws, d, busy=1.0 if d < DAYS[7] else 2.5)
    out = tmp_path / "replay.md"
    assert cli.main(["shape", "replay", "--workspace", str(ws), "--default-bands",
                     "--out", str(out)]) == 0
    assert f"| {DAYS[8]} | none | pine: request_rate_peak:" in out.read_text()
    assert "band x2" in out.read_text()
    assert not (ws / "shape.yaml").exists()


def test_the_replay_cli_takes_one_kind_of_bands(ws, tmp_path, capsys):
    from ascender import cli
    write_day(ws, DAYS[0])
    bands = tmp_path / "try.yaml"
    bands.write_text("pools: {}\n")
    assert cli.main(["shape", "replay", "--workspace", str(ws), "--bands", str(bands),
                     "--default-bands"]) == 2
    assert "not both" in capsys.readouterr().out


def test_the_checks_question_tries_the_default_bands_on_stored_days(ws):
    """The one-time checks question (ascender.checks_review, issue #192)
    tries the default bands in memory on a pool with no band set."""
    from ascender import checks_review
    from detectors.core import scope
    for d in DAYS[:7]:
        write_day(ws, d)
    write_day(ws, DAYS[7], busy=3.0)
    write_day(ws, DAYS[8], busy=3.0)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    trial = checks_review.default_band_trial(ws, cluster, DAYS[:9])
    assert "pine" in trial["pools"] and trial["why"] is None
    assert trial["judged"] == 5                  # each needs 4 of the 7 days before
    assert trial["fires"] == 1 and trial["days"] == 1
    assert trial["examples"][0].startswith(f"{DAYS[8]} pine: request_rate_peak")
    assert not (ws / "shape.yaml").exists()      # nothing written
