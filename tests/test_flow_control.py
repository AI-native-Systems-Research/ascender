"""Flow control from the stored EPP config (ascender/flow_control.py), on
made-up configmaps."""
from __future__ import annotations

import json

import pytest

from ascender import flow_control as fc
from detectors.core import scope

import tier_fakes as tf

HOLD_VALUE = {"shape": "linear", "domain": "value", "minCeiling": 0.75, "maxCeiling": 1.0}
HOLD_RANK = {"shape": "linear", "domain": "rank", "minCeiling": 0.6, "maxCeiling": 1.0}


def _ws(tmp_path, configs, in_use, tiers=("60", "40", "0"), day=tf.DAY):
    ws = tmp_path / "ws"
    tf.write_cluster(ws)
    tf.write_verdict(ws, day, in_use)
    if configs is not None:
        tf.write_config(ws, day, configs)
    rows = [tf.counter(day, tf.epp_labels(e, priority=t), lambda _t: 1.0)
            for e in in_use for t in tiers]
    tf.write_series(ws, day, "llm_d_epp_request_total", rows)
    return ws, scope.load_cluster(ws / "cluster.yaml")


# --------------------------------------------------------------------------- #
# One config text
# --------------------------------------------------------------------------- #


def test_flow_control_on_reads_bands_ttl_and_detector():
    r = fc.from_config(tf.epp_config(holdback=HOLD_VALUE))
    assert r["on"] is True
    assert [b["priority"] for b in r["bands"]] == [80, 0]
    assert r["bands"][0] == {"priority": 80, "max_requests": 1000, "fairness": "rr",
                             "ordering": "fcfs"}
    assert r["default_band"] is True and r["ttl_s"] == 900.0
    sd = r["saturation_detector"]
    assert sd["type"] == "max-saturation-detector"
    assert sd["stages"] == {"decode-concurrency": ["decode"], "prefill-queue": ["prefill"]}
    assert [d["plugin"] for d in sd["detectors"]] == ["decode-concurrency", "prefill-queue"]
    assert r["holdback"]["domain"] == "value" and r["holdback"]["min_ceiling"] == 0.75


def test_flow_control_off_says_why():
    r = fc.from_config(tf.epp_config(on=False))
    assert r == {"on": False, "why": "featureGates has no flowControl"}


def test_a_gate_with_no_block_is_off():
    text = "featureGates: [flowControl]\nplugins: []\n"
    r = fc.from_config(text)
    assert r["on"] is False and "no flowControl: block" in r["why"]


def test_no_usage_limit_is_no_holdback():
    r = fc.from_config(tf.epp_config())
    assert r["holdback"] is None and r["usage_limit"]["type"] == "static"


def test_the_ttl_defaults_to_the_epps_own():
    r = fc.from_config(tf.epp_config(ttl=None))
    assert r["ttl_s"] == fc.DEFAULT_TTL_S and r["ttl_from"] == "the EPP's default"


@pytest.mark.parametrize("text,s", [("900s", 900.0), ("1m30s", 90.0), ("500ms", 0.5),
                                    ("2h", 7200.0), (20, 20.0), ("ten", None), ("", None),
                                    ("0", 0.0), (".5s", 0.5), ("1.5h", 5400.0),
                                    ("-1s", None), (".s", None)])
def test_go_durations(text, s):
    assert fc.duration_s(text) == s


def test_a_config_that_is_not_yaml_is_not_known():
    r = fc.from_config("a: [b")
    assert r["on"] is None and "not YAML" in r["why"]


# --------------------------------------------------------------------------- #
# Ceilings, as the EPP computes them
# --------------------------------------------------------------------------- #


def test_value_domain_ceilings_inside_the_configured_range_are_exact():
    c = fc.ceilings(fc._holdback("hold", HOLD_VALUE), [80, 0], [60, 40, 0], default_band=True)
    assert c["by_tier"] == {"0": 0.75, "40": 0.875, "60": 0.9375, "80": 1.0}
    assert c["approximate"] is False and c["priorities"] == [80, 60, 40, 0]


def test_value_domain_outside_the_range_is_approximate():
    c = fc.ceilings(fc._holdback("hold", HOLD_VALUE), [40, 0], [60, 40, 0], default_band=True)
    # 60 is above the highest configured band, so it moves pMax
    assert c["by_tier"] == {"0": 0.75, "40": 0.916667, "60": 1.0}
    assert c["approximate"] is True


def test_rank_domain_spreads_by_rank():
    c = fc.ceilings(fc._holdback("hold", HOLD_RANK), [60, 40, 0], [60, 40, 0], default_band=True)
    assert c["by_tier"] == {"0": 0.6, "40": 0.8, "60": 1.0}
    assert c["approximate"] is False


def test_rank_domain_with_bands_made_on_the_fly_is_approximate():
    c = fc.ceilings(fc._holdback("hold", HOLD_RANK), [80, 0], [60, 0], default_band=True)
    assert c["by_tier"] == {"0": 0.6, "60": 0.8, "80": 1.0}
    assert c["approximate"] is True


def test_a_single_band_gets_max_ceiling():
    c = fc.ceilings(fc._holdback("hold", HOLD_VALUE), [0], [0], default_band=False)
    assert c["by_tier"] == {"0": 1.0} and "one band only" in c["why"]


def test_a_tier_with_no_band_and_no_default_band_is_not_known():
    c = fc.ceilings(fc._holdback("hold", HOLD_VALUE), [80, 0], [40], default_band=False)
    assert c["by_tier"] == {} and "no default band" in c["why"]


def test_a_holdback_with_bad_ceilings_gives_none():
    h = fc._holdback("hold", {"minCeiling": 1.0, "maxCeiling": 0.5})
    assert "min below max" in h["why"]
    assert fc.ceilings(h, [80, 0], [0], default_band=True)["by_tier"] == {}


def test_the_holdback_defaults_are_the_epps():
    h = fc._holdback("hold", {"minCeiling": 0.5})
    assert (h["shape"], h["domain"], h["max_ceiling"]) == ("linear", "rank", 1.0)


# --------------------------------------------------------------------------- #
# One pool on one day
# --------------------------------------------------------------------------- #


def test_one_epp_with_a_holdback(tmp_path):
    ws, cluster = _ws(tmp_path, {tf.EPP: tf.epp_config(holdback=HOLD_VALUE)}, [tf.EPP])
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["on"] == "on" and d["agree"] is True
    assert d["tiers_seen"] == ["60", "40", "0"]
    assert d["holdback_epps"] == [tf.EPP]
    assert d["ceilings"]["by_tier"] == {"80": 1.0, "60": 0.9375, "40": 0.875, "0": 0.75}
    assert d["ceilings"]["approximate"] is False
    assert "holdback ceilings tier 80 1, tier 60 0.9375" in fc.summary_line(d)


def test_flow_control_off_for_the_pool(tmp_path):
    ws, cluster = _ws(tmp_path, {tf.EPP: tf.epp_config(on=False)}, [tf.EPP])
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["on"] == "off" and d["ceilings"] is None
    assert "does not enforce priority" in fc.summary_line(d)


def test_on_with_no_holdback(tmp_path):
    ws, cluster = _ws(tmp_path, {tf.EPP: tf.epp_config()}, [tf.EPP])
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["on"] == "on" and d["ceilings"] is None
    assert fc.summary_line(d).endswith("no priority holdback")


def test_a_single_tier_seen(tmp_path):
    ws, cluster = _ws(tmp_path, {tf.EPP: tf.epp_config(bands=(), holdback=HOLD_VALUE)},
                      [tf.EPP], tiers=("0",))
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["tiers_seen"] == ["0"]
    assert d["ceilings"]["by_tier"] == {"0": 1.0}


def test_two_epps_that_disagree(tmp_path):
    configs = {"oak-epp-prefill": tf.epp_config(holdback=HOLD_VALUE),
               "oak-epp-decode": tf.epp_config(ttl="20s", detector="one")}
    ws, cluster = _ws(tmp_path, configs, ["oak-epp-prefill", "oak-epp-decode"])
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["on"] == "on" and d["agree"] is False
    assert d["epps"]["oak-epp-decode"]["ttl_s"] == 20.0
    assert d["epps"]["oak-epp-decode"]["holdback"] is None
    assert d["holdback_epps"] == ["oak-epp-prefill"]
    assert any("only oak-epp-prefill holds tiers back" in n for n in d["notes"])


def test_one_epp_on_and_one_off_is_mixed(tmp_path):
    configs = {"oak-epp-prefill": tf.epp_config(), "oak-epp-decode": tf.epp_config(on=False)}
    ws, cluster = _ws(tmp_path, configs, ["oak-epp-prefill", "oak-epp-decode"])
    assert fc.pool_day(ws, cluster, tf.POOL, tf.DAY)["on"] == "mixed"


def test_no_stored_config_is_not_known_never_off(tmp_path):
    ws, cluster = _ws(tmp_path, None, [tf.EPP])
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["on"] == "not known" and "no stored day has the EPP config" in d["why"]


def test_a_day_with_no_config_uses_the_newest_earlier_one(tmp_path):
    ws, cluster = _ws(tmp_path, None, [tf.EPP], day="2026-11-15")
    tf.write_config(ws, "2026-11-13", {tf.EPP: tf.epp_config(on=False)})
    tf.write_config(ws, "2026-11-14", {tf.EPP: tf.epp_config(holdback=HOLD_VALUE)})
    tf.write_config(ws, "2026-11-16", {tf.EPP: tf.epp_config()})
    d = fc.pool_day(ws, cluster, tf.POOL, "2026-11-15")
    assert d["config_days"] == {tf.EPP: "2026-11-14"} and d["holdback_epps"] == [tf.EPP]
    assert any("the one stored on 2026-11-14 is used" in n for n in d["notes"])


def test_an_epp_found_by_its_pods_when_its_name_is_not_a_deployment(tmp_path):
    ws, cluster = _ws(tmp_path, {"oak-router-epp": tf.epp_config(holdback=HOLD_VALUE)}, [tf.EPP])
    # the EPP's series name pods of the Deployment oak-router-epp
    rows = [tf.counter(tf.DAY, dict(tf.epp_labels(priority=t), pod="oak-router-epp-5d9b-hzh7k"),
                       lambda _t: 1.0) for t in ("40", "0")]
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_total", rows)
    d = fc.pool_day(ws, cluster, tf.POOL, tf.DAY)
    assert d["on"] == "on"
    assert "its pods belong to Deployment oak-router-epp" in d["epps"][tf.EPP]["config"]


def test_a_tier_with_no_requests_is_not_seen(tmp_path):
    ws, cluster = _ws(tmp_path, {tf.EPP: tf.epp_config(holdback=HOLD_VALUE)}, [tf.EPP])
    rows = [tf.counter(tf.DAY, tf.epp_labels(priority="75"), lambda _t: 0.0),
            tf.counter(tf.DAY, tf.epp_labels(priority="40"), lambda _t: 1.0)]
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_total", rows)
    assert fc.pool_day(ws, cluster, tf.POOL, tf.DAY)["tiers_seen"] == ["40"]


def test_the_command_shows_each_pool(tmp_path, capsys):
    from ascender import cli
    ws, _ = _ws(tmp_path, {tf.EPP: tf.epp_config(holdback=HOLD_VALUE)}, [tf.EPP])
    assert cli.main(["flow-control", "show", "--workspace", str(ws), "--day", tf.DAY]) == 0
    out = capsys.readouterr().out
    assert "oak on 2026-11-14: flow control: on" in out and "domain value" in out
    assert cli.main(["flow-control", "show", "--workspace", str(ws), "--day", "2026-01-01"]) == 1


@pytest.mark.parametrize("ttl,said", [("0", "TTL 0 s"), (".5s", "TTL 0.5 s"),
                                      ("ten", "TTL not known (defaultRequestTTL is not a "
                                              "duration)")])
def test_the_command_shows_a_ttl_of_zero_a_fraction_or_one_not_known(tmp_path, capsys, ttl,
                                                                     said):
    ws, _ = _ws(tmp_path, {tf.EPP: tf.epp_config(ttl=ttl)}, [tf.EPP])
    assert _show(ws) == 0
    assert said in capsys.readouterr().out


def _show(ws, *more):
    from ascender import cli
    return cli.main(["flow-control", "show", "--workspace", str(ws), "--day", tf.DAY, *more])


def test_the_command_with_no_workspace_stops_with_2(monkeypatch, capsys):
    from ascender import cli
    from detectors.core import facts

    def nowhere(*_a, **_k):
        raise facts.FactsError("no workspace found")
    monkeypatch.setattr(facts, "find_workspace", nowhere)
    assert cli.main(["flow-control", "show", "--day", tf.DAY]) == 2
    assert "no workspace found" in capsys.readouterr().err


def test_the_command_stops_on_a_pool_not_in_cluster_yaml(tmp_path, capsys):
    ws, _ = _ws(tmp_path, {tf.EPP: tf.epp_config()}, [tf.EPP])
    assert _show(ws, "--pool", "elm") == 1
    assert "STOPPED: no pool elm in cluster.yaml" in capsys.readouterr().out


def test_the_command_prints_json_per_pool(tmp_path, capsys):
    ws, _ = _ws(tmp_path, {tf.EPP: tf.epp_config(holdback=HOLD_VALUE)}, [tf.EPP])
    assert _show(ws, "--pool", tf.POOL, "--json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert list(doc) == [tf.POOL]
    assert doc[tf.POOL]["on"] == "on" and doc[tf.POOL]["holdback_epps"] == [tf.EPP]


def test_the_command_says_an_epp_whose_config_is_not_yaml_is_not_known(tmp_path, capsys):
    ws, _ = _ws(tmp_path, {tf.EPP: "plugins: [unclosed"}, [tf.EPP])
    assert _show(ws) == 0
    assert f"  {tf.EPP}: not known (the EPP config is not YAML" in capsys.readouterr().out


def test_the_command_shows_an_epp_off_one_with_no_holdback_and_the_notes(tmp_path, capsys):
    configs = {"oak-epp-prefill": tf.epp_config(), "oak-epp-decode": tf.epp_config(on=False)}
    ws, _ = _ws(tmp_path, configs, ["oak-epp-prefill", "oak-epp-decode"])
    assert _show(ws) == 0
    out = capsys.readouterr().out
    assert "  oak-epp-decode: off (" in out
    assert "  oak-epp-prefill: on; bands 80, 0; others get a default band; TTL 900 s" in out
    assert "    no holdback (no usageLimitPolicyPluginRef" in out
    assert "  note: " in out


def test_a_twin_matched_by_pod_is_read_from_its_own_deployment(tmp_path):
    # EPPs told apart by pod name: the prefill EPP holds back, its decode
    # twin has flow control off. The twin's config is its own Deployment's.
    ws = tmp_path / "ws"
    tf.write_cluster(ws)
    tf.write_config(ws, tf.DAY, {"pre-epp": tf.epp_config(holdback=HOLD_VALUE),
                                 "dec-epp": tf.epp_config(on=False)})
    pre, dec = "pre-epp-5d9b-hzh7k", "dec-epp-7f8c-qq2wz"
    v = ws / "snapshots" / tf.DAY / "verdict"
    v.mkdir(parents=True, exist_ok=True)
    (v / "summary.json").write_text(json.dumps({"pools": {tf.POOL: {
        "epps_in_use": [pre], "epp_match": {"label": "pod", "values": [pre]}}}}),
        encoding="utf-8")

    def lab(pod, **more):
        return dict({"namespace": tf.NS, "pod": pod}, **more)
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_total",
                    [tf.counter(tf.DAY, lab(p, priority="0"), lambda _t: 1.0) for p in (pre, dec)])
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_output_tokens_sum",
                    [tf.counter(tf.DAY, lab(pre), lambda _t: 1.0),
                     tf.counter(tf.DAY, lab(dec), lambda _t: 200.0)])
    tf.write_series(ws, tf.DAY, "llm_d_epp_request_output_tokens_count",
                    [tf.counter(tf.DAY, lab(p), lambda _t: 1.0) for p in (pre, dec)])
    d = fc.pool_day(ws, scope.load_cluster(ws / "cluster.yaml"), tf.POOL, tf.DAY)
    assert d["twins"] == [dec]
    assert "Deployment pre-epp" in d["epps"][pre]["config"]
    assert "Deployment dec-epp" in d["epps"][dec]["config"]
    assert d["epps"][dec]["on"] is False
