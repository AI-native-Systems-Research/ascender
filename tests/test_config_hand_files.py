"""The hand-edited files in the Config tab (ascender.ui.hand_files, issue #35):
each file's settings now, where each comes from, and the loader's reason for
a file it can't read, with the rest still shown. A made-up workspace only."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ascender.ui import data, hand_files
import tier_fakes as tf

POOL = tf.POOL


@pytest.fixture
def ws(tmp_path) -> Path:
    w = tmp_path / "ws"
    tf.write_cluster(w)
    return w


def _write(ws: Path, name: str, doc) -> None:
    p = ws / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc), encoding="utf-8")


def _sec(ws: Path, file: str) -> dict:
    return next(s for s in hand_files.view(ws, [POOL]) if s["file"] == file)


def _rows(sec: dict, group: str) -> dict:
    g = next(g for g in sec["groups"] if g["name"].startswith(group))
    return {r["key"]: r for r in g["rows"]}


def test_every_file_shows_with_its_defaults_when_none_is_there(ws):
    secs = hand_files.view(ws, [POOL])
    assert [s["file"] for s in secs] == [
        "rules/watch-only.yaml", "objective.yaml", "cost-models/<pool>.yaml", "tiers.yaml",
        "shape.yaml", "stalls.yaml", "routers.yaml", "windows.yaml", "recording.yaml",
        "repos.yaml", "collect.yaml", "supplied-versions.yaml"]
    for s in secs:
        assert s["note"] == hand_files.HAND_NOTE
    assert not any(s["exists"] for s in secs)
    tiers = _rows(_sec(ws, "tiers.yaml"), f"pool {POOL}")
    assert tiers["calm"] == {"key": "calm", "value": "0.5", "set": "default", "note": None}
    assert all(r["set"] == "default" for r in tiers.values())
    on = _rows(_sec(ws, "rules/watch-only.yaml"), "turned_on")
    assert on["shape"]["value"] == "watch only" and on["shape"]["set"] == "default"
    shape = _rows(_sec(ws, "shape.yaml"), f"pool {POOL}")
    assert shape["bands.request_rate_peak"]["value"] == "no band"
    assert shape["min_requests"]["set"] == "default"
    assert _rows(_sec(ws, "collect.yaml"), "the file")["env_values"]["note"] == \
        "every env value is withheld"


def test_each_value_says_whether_the_file_or_the_default_set_it(ws):
    _write(ws, "tiers.yaml", {"defaults": {"calm": 0.4},
                              "pools": {POOL: {"min_requests": 50}, "ash": {}}})
    _write(ws, "windows.yaml", {"busy": {"pools": {POOL: {"min_length": "10m",
                                                          "peak": {"on": False}}}}})
    _write(ws, "rules/watch-only.yaml", {"turned_on": ["shape"], "pools": {POOL: [
        {"source": "tiers", "id": "squeeze", "why": "a made-up reason"}]}})
    _write(ws, "shape.yaml", {"pools": {POOL: {"bands": {"tier_mix": 0.2}}}})
    tiers = _sec(ws, "tiers.yaml")
    every = _rows(tiers, "every pool")
    assert every["calm"]["set"] == "file defaults" and every["calm"]["value"] == "0.4"
    mine = _rows(tiers, f"pool {POOL}")
    assert mine["min_requests"]["set"] == "this pool" and mine["min_requests"]["value"] == "50"
    assert mine["calm"]["set"] == "file defaults" and mine["slowdown"]["set"] == "default"
    assert any(g["name"] == "pool ash (not in cluster.yaml)" for g in tiers["groups"])
    busy = _rows(_sec(ws, "windows.yaml"), f"pool {POOL}")
    assert busy["min_length_s"] == {"key": "min_length_s", "value": "600", "set": "this pool",
                                    "note": None}
    assert busy["peak.on"]["value"] == "false" and busy["peak.on"]["set"] == "this pool"
    assert busy["join_gap_s"]["set"] == "default"
    wo = _sec(ws, "rules/watch-only.yaml")
    on = _rows(wo, "turned_on")
    assert on["shape"]["value"] == "on" and on["shape"]["set"] == "file"
    assert on["tiers"]["value"] == "watch only"
    assert _rows(wo, f"pool {POOL}")["tiers squeeze"]["note"] == "a made-up reason"
    shape = _rows(_sec(ws, "shape.yaml"), f"pool {POOL}")
    assert shape["bands.tier_mix"]["value"] == "0.2"
    assert shape["bands.tier_mix"]["set"] == "this pool"


def test_shape_shows_the_defaults_block_each_unlisted_pool_takes(ws):
    # bootstrap files and `checks answer` write shape.yaml with a defaults: block
    # only; every pool then takes those bands (shape._settings).
    from ascender import shape as shape_mod
    from ascender.bootstrap import files as bfiles
    _write(ws, "shape.yaml", bfiles.render_shape("2026-01-31"))
    sec = _sec(ws, "shape.yaml")
    assert sec["problem"] is None
    assert not any("*" in g["name"] for g in sec["groups"])
    every = _rows(sec, "every pool")
    mine = _rows(sec, f"pool {POOL}")
    for dim, band in shape_mod.DEFAULT_BANDS.items():
        for rows in (every, mine):
            assert rows[f"bands.{dim}"]["value"] == hand_files._text(float(band))
            assert rows[f"bands.{dim}"]["set"] == "file defaults"
    assert mine["bands.request_rate_mean"]["value"] == "no band"
    assert mine["new_share"]["set"] == "default"
    # A pool's own bands: replace the defaults' bands whole; its other settings
    # still come from defaults: when the pool does not give them.
    _write(ws, "shape.yaml", {"defaults": {"bands": {"tier_mix": 0.1}, "min_requests": 50},
                              "pools": {POOL: {"bands": {"model_mix": 0.2}},
                                        "ash": {"new_share": 0.3}}})
    sec = _sec(ws, "shape.yaml")
    mine = _rows(sec, f"pool {POOL}")
    assert mine["bands.model_mix"] == {"key": "bands.model_mix", "value": "0.2",
                                       "set": "this pool", "note": None}
    assert mine["bands.tier_mix"]["value"] == "no band"
    assert mine["min_requests"]["value"] == "50" and mine["min_requests"]["set"] == "file defaults"
    ash = _rows(sec, "pool ash (not in cluster.yaml)")
    assert ash["bands.tier_mix"]["value"] == "0.1"
    assert ash["bands.tier_mix"]["set"] == "file defaults"
    assert ash["new_share"]["value"] == "0.3" and ash["new_share"]["set"] == "this pool"


def test_a_file_that_cant_be_read_is_named_with_its_reason_and_the_rest_shows(ws):
    _write(ws, "tiers.yaml", {"defaults": {"calmness": 1}})
    _write(ws, "stalls.yaml", "defaults: [unclosed\n")
    _write(ws, "rules/watch-only.yaml", {"turned_on": ["no-such-check"]})
    _write(ws, "routers.yaml", {"defaults": {"flapping": 5}})
    secs = {s["file"]: s for s in hand_files.view(ws, [POOL])}
    assert "calmness: not a setting" in secs["tiers.yaml"]["problem"]
    assert secs["tiers.yaml"]["groups"] == []
    assert secs["stalls.yaml"]["problem"]
    assert "turned_on must be a list" in secs["rules/watch-only.yaml"]["problem"]
    assert secs["routers.yaml"]["problem"] is None
    assert _rows(secs["routers.yaml"], f"pool {POOL}")["flapping"]["set"] == "file defaults"
    cfg = data.config_view(ws, {})
    assert any(p.startswith("tiers.yaml: ") and "calmness" in p for p in cfg["problems"])
    assert cfg["cluster"] is not None and len(cfg["hand_files"]) == len(secs)


def test_cost_models_show_each_pools_facts_and_what_an_empty_one_costs(ws):
    sec = _sec(ws, "cost-models/<pool>.yaml")
    assert "has no cost model" in sec["groups"][0]["problem"]
    _write(ws, f"cost-models/{POOL}.yaml", {
        "cost": {"usd_per_gpu_hour": 3.0},
        "windows": {"window_hours": 24, "lookback_hours": 24, "guard_window_days": 7,
                    "absent_window_hours": 24},
        "pinned_config": {"stale_after_days": 90,
                          "values": {"engine_ttl": {"value": 30, "verified_on": "2026-01-02"}}},
        "prefill_kv_imbalance": {"saturation_gate_max_util": None},
        "request_waste": {"wasted_prefill_fraction": 2},
        "entries_off": {"HL-004-nixl-expiry": "a made-up reason"}})
    rows = _rows(_sec(ws, "cost-models/<pool>.yaml"), f"pool {POOL}")
    assert rows["cost.usd_per_gpu_hour"]["value"] == "3" and \
        rows["cost.usd_per_gpu_hour"]["set"] == "file"
    assert rows["fleet.gpus_per_pod"]["value"] == "missing"
    assert rows["windows.window_hours"]["set"] == "file"
    gate = rows["prefill_kv_imbalance.saturation_gate_max_util"]
    assert gate["set"] == "empty" and "suppressed" in gate["note"]
    assert "not a number from 0 to 1" in rows["request_waste.wasted_prefill_fraction"]["note"]
    assert rows["pinned_config.values.engine_ttl"]["note"] == "checked 2026-01-02"
    assert rows["entries_off.HL-004-nixl-expiry"]["note"] == "a made-up reason"


def test_the_objective_says_the_change_check_watches_it_and_names_its_problems(ws):
    assert "No objective.yaml yet" in _sec(ws, "objective.yaml")["lines"][0]
    _write(ws, "objective.yaml", {"status": "confirmed", "pools": {POOL: {
        "priorities": ["latency", "throughput", "cost", "reliability"],
        "changes_allowed": ["config"], "slo": {"window": "30m"},
        "goals": [{"id": "fast", "what": "made-up goal", "metric": "ttft_p95",
                   "target": "< 2 s", "priority": 1}]}}})
    sec = _sec(ws, "objective.yaml")
    assert "objective_watch" in sec["watched"]
    rows = _rows(sec, f"pool {POOL}")
    assert rows["slo.window"]["value"] == "30m" and rows["slo.window"]["set"] == "file"
    assert rows["slo.budget_days"]["set"] == "default"
    assert rows["goal fast"]["note"] == "made-up goal"
    _write(ws, "objective.yaml", {"status": "maybe", "pools": {}})
    sec = _sec(ws, "objective.yaml")
    assert "status must be one of" in sec["problem"]
    assert any(g["problem"] for g in sec["groups"] if g["name"] == f"pool {POOL}")


def test_recording_repos_collect_and_supplied_versions(ws):
    _write(ws, "recording.yaml", {"start": "2026-01-05", "summed_from": "not a day"})
    rec = _sec(ws, "recording.yaml")
    assert "summed_from" in rec["problem"]
    assert _rows(rec, "start days")["start"]["value"] == "2026-01-05"
    _write(ws, "recording.yaml", {"summed_from": "2026-01-05"})
    assert "no start day" in _sec(ws, "recording.yaml")["problem"]
    _write(ws, "repos.yaml", {"repos": [{"name": "engine", "url": "https://example.com/e.git",
                                         "components": ["vllm"]}]})
    repo = _rows(_sec(ws, "repos.yaml"), "repo engine")
    assert repo["pools"]["value"] == "every pool" and repo["clone"]["set"] == "empty"
    _write(ws, "collect.yaml", {"env_values": ["MADE_UP_MODE"]})
    env = _rows(_sec(ws, "collect.yaml"), "the file")["env_values"]
    assert env["value"] == "MADE_UP_MODE" and env["set"] == "file"
    _write(ws, "collect.yaml", {"env_values": ["MADE_UP_TOKEN"]})
    assert "look like secrets" in _sec(ws, "collect.yaml")["problem"]
    _write(ws, "supplied-versions.yaml", [{"component": "vllm", "value": "abc1234",
                                           "date": "2026-01-06"}])
    sup = _rows(_sec(ws, "supplied-versions.yaml"), "versions")
    assert sup["vllm"]["value"] == "abc1234" and sup["vllm"]["note"] == "2026-01-06"


def test_an_edit_to_a_hand_edited_file_redraws_the_config_tab(ws):
    a = data.config_fingerprint(ws)
    _write(ws, "tiers.yaml", {"defaults": {"calm": 0.4}})
    b = data.config_fingerprint(ws)
    assert b != a
    _write(ws, f"cost-models/{POOL}.yaml", {"cost": {}})
    assert data.config_fingerprint(ws) != b


def test_the_page_has_the_tab():
    js = (Path(hand_files.__file__).parent / "web" / "config.js").read_text(encoding="utf-8")
    assert '["files", "Hand-edited files"]' in js and "hand_files" in js
