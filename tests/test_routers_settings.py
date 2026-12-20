"""The router check's settings (routers.yaml): each refusal, and how a
router's pods are added together window by window. Made-up names, tmp_path only."""
from __future__ import annotations

import hashlib

import pytest

from ascender import routers, windows as wr


# --------------------------------------------------------------------------- #
# length_steps
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text,steps", [("30s", 1), ("60s", 2), ("5m", 10), (" 1h ", 120)])
def test_length_steps_reads_whole_steps(text, steps):
    assert routers.length_steps(text) == steps


@pytest.mark.parametrize("text", ["", "ten minutes", "5", "5d", "-30s", "1.5m"])
def test_length_steps_refuses_what_is_not_a_length(text):
    with pytest.raises(routers.RouterError, match="is not a length like"):
        routers.length_steps(text, "here")


@pytest.mark.parametrize("text", ["0s", "45s", "10s"])
def test_length_steps_refuses_a_part_step(text):
    with pytest.raises(routers.RouterError, match="whole number of 30 s steps"):
        routers.length_steps(text, "here")


# --------------------------------------------------------------------------- #
# settings_doc: one refusal for each kind of setting
# --------------------------------------------------------------------------- #

def test_an_empty_doc_is_the_defaults():
    doc = routers.settings_doc({})
    assert doc == {"defaults": routers.DEFAULTS, "pools": {}}


def test_settings_doc_keeps_good_values_and_lets_a_pool_override():
    doc = routers.settings_doc({
        "defaults": {"gap": " 90s ", "flapping": 5, "recovery_rate": 1, "latency_ratio": 2},
        "pools": {"pool-b": {"flapping": 2}, "pool-a": None},
    })
    d = doc["defaults"]
    assert d["gap"] == "90s" and d["flapping"] == 5
    assert d["recovery_rate"] == 1.0 and isinstance(d["recovery_rate"], float)
    assert d["latency_ratio"] == 2.0 and isinstance(d["latency_ratio"], float)
    assert list(doc["pools"]) == ["pool-a", "pool-b"]
    assert doc["pools"]["pool-a"] == d
    assert doc["pools"]["pool-b"]["flapping"] == 2 and doc["pools"]["pool-b"]["gap"] == "90s"


@pytest.mark.parametrize("doc,match", [
    ([], "must be a mapping"),
    ("pools: x", "must be a mapping"),
    ({"pools": ["pool-a"]}, "pools must be a mapping"),
    ({"defaults": {"speed": 1}}, r"defaults\.speed: not a setting"),
    ({"defaults": {"gap": "45s"}}, r"defaults\.gap: '45s' must be a whole number"),
    ({"defaults": {"flapping": 0}}, r"defaults\.flapping: a whole number, 1 or more"),
    ({"defaults": {"flapping": True}}, "a whole number, 1 or more"),
    ({"defaults": {"min_expected": 2.5}}, "a whole number, 1 or more"),
    ({"defaults": {"recovery_rate": 0}}, r"recovery_rate: a share above 0 and at most 1"),
    ({"defaults": {"recovery_prefix": 1.5}}, "a share above 0 and at most 1"),
    ({"defaults": {"recovery_rate": False}}, "a share above 0 and at most 1"),
    ({"defaults": {"recovery_rate": "0.9"}}, "a share above 0 and at most 1"),
    ({"defaults": {"errors_ratio": 1}}, r"errors_ratio: a ratio above 1"),
    ({"defaults": {"latency_ratio": True}}, "a ratio above 1"),
    ({"defaults": {"recovery_ttft": "2"}}, "a ratio above 1"),
    ({"pools": {"pool-a": {"handoff_steps": -1}}}, r"pools\.pool-a\.handoff_steps"),
])
def test_settings_doc_refuses(doc, match):
    with pytest.raises(routers.RouterError, match=match):
        routers.settings_doc(doc)


# --------------------------------------------------------------------------- #
# load_config and pool_settings
# --------------------------------------------------------------------------- #

def test_load_config_with_no_file_is_the_defaults(tmp_path):
    config, sha = routers.load_config(tmp_path)
    assert sha is None
    assert config == {"defaults": routers.DEFAULTS, "pools": {}}


def test_load_config_reads_the_file_and_its_hash(tmp_path):
    p = tmp_path / routers.CONFIG
    p.write_text("defaults: {flapping: 4}\npools: {pool-a: {gap: 2m}}\n", encoding="utf-8")
    config, sha = routers.load_config(tmp_path)
    assert sha == hashlib.sha256(p.read_bytes()).hexdigest()
    assert config["defaults"]["flapping"] == 4
    assert config["pools"]["pool-a"]["gap"] == "2m"
    assert config["pools"]["pool-a"]["flapping"] == 4


def test_load_config_reads_an_empty_file_as_the_defaults(tmp_path):
    (tmp_path / routers.CONFIG).write_text("", encoding="utf-8")
    config, sha = routers.load_config(tmp_path)
    assert sha == hashlib.sha256(b"").hexdigest()
    assert config["defaults"] == routers.DEFAULTS


def test_load_config_names_a_bad_setting(tmp_path):
    (tmp_path / routers.CONFIG).write_text("defaults: {gap: soon}\n", encoding="utf-8")
    with pytest.raises(routers.RouterError, match=r"routers\.yaml: defaults\.gap"):
        routers.load_config(tmp_path)


def test_pool_settings_falls_back_to_the_defaults():
    config = routers.settings_doc({"defaults": {"flapping": 6},
                                   "pools": {"pool-a": {"flapping": 2}}})
    assert routers.pool_settings(config, "pool-a")["flapping"] == 2
    assert routers.pool_settings(config, "pool-z")["flapping"] == 6
    assert routers.pool_settings({}, "pool-z") == routers.DEFAULTS


# --------------------------------------------------------------------------- #
# A router's pods added together (pods-form days)
# --------------------------------------------------------------------------- #

def _r(value=None, missing=None, start=0.0):
    return wr.Reading(start, start + 3600.0, value, missing=missing)


def test_merge_sums_the_known_pods():
    got = routers._merge_readings([_r(3.0), _r(missing=wr.NO_POINTS), _r(4.5)])
    assert got.known and got.value == 7.5 and (got.start, got.end) == (0.0, 3600.0)


def test_merge_is_a_gap_when_any_pod_has_one():
    gap = _r(missing=wr.GAP)
    assert routers._merge_readings([_r(3.0), gap, _r(1.0)]) is gap


def test_merge_with_no_points_in_any_pod_is_not_known():
    first = _r(missing=wr.NO_POINTS)
    got = routers._merge_readings([first, _r(missing=wr.NO_SERIES)])
    assert got is first and not got.known


def test_by_router_adds_each_routers_pods_window_by_window():
    windows = ((0.0, 3600.0), (3600.0, 7200.0))
    t = wr.Table(metric="m", by=("pod",), windows=windows, groups={
        ("epp-a-1",): (_r(1.0), _r(2.0, start=3600.0)),
        ("epp-a-2",): (_r(10.0), _r(missing=wr.GAP, start=3600.0)),
        ("epp-b-1",): (_r(5.0), _r(6.0, start=3600.0)),
    })
    owner = {"epp-a-1": "epp-a", "epp-a-2": "epp-a", "epp-b-1": "epp-b"}
    rows = routers._by_router(t, owner)
    assert sorted(rows) == ["epp-a", "epp-b"]
    assert rows["epp-a"][0].value == 11.0
    assert rows["epp-a"][1].missing == wr.GAP
    assert [r.value for r in rows["epp-b"]] == [5.0, 6.0]
