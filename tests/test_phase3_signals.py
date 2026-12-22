"""Phase 3: signals and their fingerprints, on made-up outputs."""
from __future__ import annotations

import json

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


def test_a_peer_signal_says_whether_a_pod_is_below_its_peers(ws):
    def finding(pod, value, metric):
        return dict(fk.peer_finding(pod, metric=metric), value=value, group_median=50.0)
    fk.write_day(ws, "2026-11-14", peer={"oak": fk.peer_doc([
        finding("oak-decode-1", 90.0, "busy-only"),
        finding("oak-decode-2", 90.0, "both"), finding("oak-decode-3", 5.0, "both"),
        fk.peer_finding("oak-decode-4", metric="no-value")])})
    got = {s["key"]["metric"]: s["below_peers"] for s in signals.build(ws, "2026-11-14")["signals"]}
    assert got == {"busy-only": False, "both": True, "no-value": None}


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


# --- busy periods (the `busy` flag source) ---------------------------------

def _busy_set(result="missed", *, most=False):
    return {"result": result, "windows": 2, "minutes": 42, "value": 6.8,
            "value_text": "6.8 s", "busy_most_of_day": most,
            "worst": {"start_text": "14:20", "end_text": "14:55"},
            "per_window": [{"id": "pressure-1420"}, {"id": "pressure-1700"}]}


def _busy_goals(ws, day, *, day_result="met", sets=None):
    sets = {"pressure": _busy_set()} if sets is None else sets
    doc = {"schema": "goals/1", "snapshot_id": day, "pools": {"oak": {"goals": [
        {"id": "ttft-p95", "what": "time to first token, p95", "result": day_result,
         "value": 2.1, "value_text": "2.1 s", "target": "below 3 s", "sets": sets}]}}}
    (ws / "snapshots" / day / "verdict" / "goals.json").write_text(json.dumps(doc))


def _busy_only(doc):
    return [s for s in doc["signals"] if s["source"] == "busy"]


def test_a_goal_missed_only_in_busy_periods_is_a_watch_only_busy_flag(ws):
    fk.write_day(ws, "2026-11-14")
    _busy_goals(ws, "2026-11-14")
    doc = signals.build(ws, "2026-11-14")
    [s] = _busy_only(doc)
    assert s["key"] == {"source": "busy", "goal": "ttft-p95", "set": "pressure",
                        "pool": "oak", "cluster": "madeup"}
    assert s["watch_only"] and "turned_on: [busy]" in s["watch_why"]
    assert not signals.opens_case(s)
    assert s["windows"] == ["pressure-1420", "pressure-1700"]
    assert s["summary"].startswith("met over the day (2.1 s); missed during busy periods")
    assert {e["at"] for e in s["evidence"]} == {"pools.oak.goals[id=ttft-p95].sets.pressure",
                                                "pools.oak.sets.pressure"}
    assert not [x for x in doc["signals"] if x["source"] == "goal"]


def test_with_no_watch_only_file_every_new_source_is_off_and_says_how_to_turn_it_on(ws):
    assert not (ws / signals.WATCH_ONLY).exists()
    assert signals.load_turned_on(ws) == set()
    assert set(signals.NEW_SOURCES) == {"slo", "shape", "tiers", "busy", "stalls", "routers"}
    for k, why in signals.NEW_SOURCES.items():
        assert "is off" in why and "is new" not in why
        assert f"add {k} to turned_on in rules/watch-only.yaml" in why


def test_turned_on_lets_a_busy_flag_open_a_case(ws):
    fk.write_day(ws, "2026-11-14")
    _busy_goals(ws, "2026-11-14")
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "watch-only.yaml").write_text("turned_on: [busy]\n")
    [s] = _busy_only(signals.build(ws, "2026-11-14"))
    assert not s["watch_only"] and signals.opens_case(s)


def test_missed_over_the_day_and_in_busy_periods_is_one_goal_flag_with_the_busy_words(ws):
    fk.write_day(ws, "2026-11-14")
    _busy_goals(ws, "2026-11-14", day_result="missed")
    doc = signals.build(ws, "2026-11-14")
    assert _busy_only(doc) == []
    [g] = [s for s in doc["signals"] if s["source"] == "goal"]
    assert "missed during busy periods (6.8 s over 42 min in 2 windows" in g["summary"]


def test_busy_most_of_the_day_and_none_today_raise_no_busy_flag(ws):
    fk.write_day(ws, "2026-11-14")
    _busy_goals(ws, "2026-11-14", sets={"pressure": _busy_set(most=True),
                                        "peak": {"result": "none"}})
    assert _busy_only(signals.build(ws, "2026-11-14")) == []


def test_the_busy_fingerprint_holds_no_times_and_is_the_same_every_day(ws):
    fps = []
    for day, wid in (("2026-11-14", "pressure-1420"), ("2026-11-15", "pressure-0310")):
        fk.write_day(ws, day)
        b = _busy_set()
        b["per_window"] = [{"id": wid}]
        _busy_goals(ws, day, sets={"pressure": b})
        [s] = _busy_only(signals.build(ws, day))
        assert ":" not in s["key_text"] and wid[-4:] not in s["key_text"]
        fps.append(s["fingerprint"])
    assert fps[0] == fps[1]


def test_a_busy_rule_flag_comes_from_the_busy_rules_file(ws):
    fk.write_day(ws, "2026-11-14")
    v = ws / "snapshots" / "2026-11-14" / "verdict"
    (v / "busy-rules.json").write_text(json.dumps({"schema": "busy-rules/1", "pools": {
        "oak": {"rules": {}, "flags": [
            {"rule": "queue-depth", "component": "vllm", "level": "warn",
             "title": "Requests wait in the queue", "value": 4.0,
             "windows": ["pressure-1420"],
             "summary": "warn in pressure-1420; ok over the day"}]}}}))
    doc = signals.build(ws, "2026-11-14")
    [s] = _busy_only(doc)
    assert s["key"]["rule"] == "queue-depth" and s["key"]["set"] == "pressure"
    assert s["watch_only"] and s["level"] == "warn"
    assert doc["pools"]["oak"]["inputs"]["busy_rules"]["file"].endswith("busy-rules.json")
    assert "busy_rules" not in doc["pools"]["elm"]["inputs"]
