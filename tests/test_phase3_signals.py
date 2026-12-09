"""Phase 3: signals and their fingerprints, on made-up outputs."""
from __future__ import annotations

import pytest

from ascender import signals
import phase3_fakes as fk


@pytest.fixture
def ws(tmp_path):
    return fk.write_workspace(tmp_path / "ws")


def _by_what(doc, pool=None):
    return {s["what"]: s for s in doc["signals"] if pool is None or s["pool_id"] == pool}


def test_same_finding_has_the_same_fingerprint_on_every_day(ws):
    for day, pods in (("2026-11-14", ["oak-decode-1", "oak-decode-2"]),
                      ("2026-11-15", ["oak-decode-7"])):          # a rollout: new pod names
        fk.write_day(ws, day, rules={"oak": [("kv-utilization-cv", "warn")]},
                     peer={"oak": fk.peer_doc([fk.peer_finding(p) for p in pods])},
                     headroom={"oak": fk.headroom_doc(hl002=4.0)})
    a, b = (signals.build(ws, d) for d in ("2026-11-14", "2026-11-15"))
    fa = {s["key_text"]: s["fingerprint"] for s in a["signals"] if s["pool_id"] == "oak"}
    fb = {s["key_text"]: s["fingerprint"] for s in b["signals"] if s["pool_id"] == "oak"}
    assert fa == fb and len(fa) == 3
    assert not any("decode-1" in k or "decode-7" in k for k in fa)


def test_level_is_not_in_the_fingerprint(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("kv-utilization-cv", "crit")]})
    a = _by_what(signals.build(ws, "2026-11-14"), "oak")["kv-utilization-cv"]
    b = _by_what(signals.build(ws, "2026-11-15"), "oak")["kv-utilization-cv"]
    assert a["fingerprint"] == b["fingerprint"] and (a["level"], b["level"]) == ("warn", "crit")


def test_a_renamed_rule_keeps_its_fingerprint(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("slo-bucket-fraction-ttft", "crit")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("e2e-latency-under-10s-fraction", "crit")]})
    a = signals.build(ws, "2026-11-14")["signals"][0]
    b = signals.build(ws, "2026-11-15")["signals"][0]
    assert a["what"] == b["what"] == "e2e-latency-under-10s-fraction"
    assert a["fingerprint"] == b["fingerprint"]
    assert a["was_named"] == "slo-bucket-fraction-ttft"


def test_the_component_comes_from_the_rule_own_question():
    cat = signals.rule_catalog()
    assert cat["prefill-kv-imbalance"]["component"] == "prefill"
    assert cat["decode-kv-imbalance"]["component"] == "decode"
    assert cat["gpu-util-spread-dcgm"]["component"] == "gpu"
    # A prefill and a decode rule with the same shape never share a fingerprint.
    k = {"source": "rule_pack", "pool": "oak", "cluster": "madeup"}
    assert signals.fingerprint(dict(k, rule="x", component="prefill")) != \
        signals.fingerprint(dict(k, rule="x", component="decode"))


def test_two_pools_never_share_a_fingerprint(ws):
    fk.write_day(ws, "2026-11-14", rules={p: [("kv-utilization-cv", "warn")] for p in fk.POOLS})
    fps = {s["pool_id"]: s["fingerprint"] for s in signals.build(ws, "2026-11-14")["signals"]}
    assert len(set(fps.values())) == 3


def test_findings_of_one_kind_are_one_signal_with_their_pods(ws):
    fk.write_day(ws, "2026-11-14", peer={"oak": fk.peer_doc(
        [fk.peer_finding(p) for p in ("oak-decode-1", "oak-decode-2", "oak-decode-3")])})
    [s] = signals.build(ws, "2026-11-14")["signals"]
    assert s["pods"] == ["oak-decode-1", "oak-decode-2", "oak-decode-3"]
    assert s["findings"] == 3 and len(s["evidence"]) == 3


def test_watch_candidates_and_watch_only_rules_open_no_case(ws):
    (ws / "rules").mkdir()
    (ws / "rules" / "watch-only.yaml").write_text(
        "pools:\n  oak:\n    - {source: rule_pack, id: queue-size-cv, why: baseline under a week}\n")
    fk.write_day(ws, "2026-11-14",
                 rules={"oak": [("queue-size-cv", "warn"), ("kv-utilization-cv", "warn")]},
                 peer={"oak": fk.peer_doc(watch=[fk.peer_finding("oak-decode-1",
                                                                 verdict="WATCH")])})
    got = _by_what(signals.build(ws, "2026-11-14"), "oak")
    assert got["queue-size-cv"]["watch_only"] and "baseline" in got["queue-size-cv"]["watch_why"]
    peer = [s for s in got.values() if s["source"] == "peer_group"][0]
    assert peer["level"] == "watch" and peer["watch_only"]
    assert not got["kv-utilization-cv"]["watch_only"]
    assert [s["what"] for s in got.values() if signals.opens_case(s)] == ["kv-utilization-cv"]


def test_headroom_open_and_dark_entries_are_signals_and_suppressed_is_context(ws):
    fk.write_day(ws, "2026-11-14", headroom={"oak": fk.headroom_doc(
        suppressed="saturated", dark=["HL-005-mfu-dark"])})
    doc = signals.build(ws, "2026-11-14")
    got = _by_what(doc, "oak")
    assert got["HL-005-mfu-dark"]["level"] == "dark"
    assert "HL-002-prefill-kv-imbalance" not in got
    assert doc["context"][0]["why"] == "saturated"


def test_a_missing_output_is_loud(ws):
    fk.write_day(ws, "2026-11-14", missing_tools={"elm": ["headroom"]})
    doc = signals.build(ws, "2026-11-14")
    assert doc["pools"]["elm"]["inputs"]["headroom"]["missing"]
    assert any(x.get("tool") == "headroom" for x in doc["pools"]["elm"]["not_judged"])


def test_a_stopped_rule_is_listed_as_not_judged(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "stopped")]})
    doc = signals.build(ws, "2026-11-14")
    assert doc["signals"] == []
    assert doc["pools"]["oak"]["not_judged"][0]["verdict"] == "stopped"


def test_the_signals_file_is_the_same_every_time(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    p = signals.write(ws, signals.build(ws, "2026-11-14"))
    first = p.read_text()
    signals.write(ws, signals.build(ws, "2026-11-14"))
    assert p.read_text() == first
    assert "T" not in "".join(l for l in first.splitlines() if '"at"' in l)  # no clock


def test_a_day_without_a_verdict_is_refused(ws):
    with pytest.raises(signals.SignalError):
        signals.build(ws, "2026-11-30")


def test_a_day_with_outputs_but_no_verdict_of_record_is_refused(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    (ws / "snapshots" / "2026-11-14" / "verdict" / "summary.json").unlink()
    with pytest.raises(signals.SignalError, match="no verdict of record"):
        signals.build(ws, "2026-11-14")


def test_drift_from_an_early_baseline_says_so_and_still_opens_a_case(ws):
    """Owner, 2026-12-09: early drift opens findings like any other flag."""
    doc = {"verdicts": [
        {"id": "kv-utilization-cv", "verdict": "warn", "explain": "drifted", "tags": [],
         "drift_exceeded": True, "baseline_early": "from 2 day(s)"},
        {"id": "queue-size-cv", "verdict": "warn", "explain": "over its level", "tags": [],
         "drift_exceeded": False, "baseline_early": "from 2 day(s)"}]}
    path = ws / "snapshots" / "2026-11-14" / "verdict" / "oak" / "rule_pack" / "verdicts.json"
    got, _ = signals.rule_pack_signals(doc, ws=ws, path=path, snap_id="2026-11-14",
                                       cluster_id="madeup", pool_id="oak", watch={})
    by = {s["what"]: s for s in got}
    early = by["kv-utilization-cv"]
    assert early["baseline_early"] == "from 2 day(s)"
    assert early["summary"].startswith("drifted ") and "early (from 2 day(s))" in early["summary"]
    assert signals.opens_case(early)
    assert by["queue-size-cv"]["baseline_early"] is None
    assert by["queue-size-cv"]["summary"] == "over its level"
