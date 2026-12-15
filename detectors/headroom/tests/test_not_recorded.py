"""Missing replies are loud (Phase 1 step 11).

A run from a snapshot whose replies file lacks a question gives a distinct
"reply not recorded" result everywhere in the output: never zero, never
empty, never a silent skip. Made-up snapshot, no network.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from .test_contract import AT, _ban_everything, _contract, _main, _make_snapshot, _new_state, live  # noqa: F401


def _drop(snap: Path, labels: set[str]) -> list[str]:
    """Remove every saved reply to the questions asked under these labels.
    A reply is found by its question text, so every line with the same
    text goes too, whatever its label. Returns the removed texts."""
    path = snap / "replies" / "replies.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    texts = {json.loads(l)["question"]["query"] for l in lines
             if json.loads(l)["question"]["label"] in labels}
    assert texts, labels
    keep = [l for l in lines if json.loads(l)["question"]["query"] not in texts]
    path.write_text("".join(l + "\n" for l in keep), encoding="utf-8")
    return sorted(texts)


def _run_snapshot(live, tmp_path, monkeypatch, drop: set[str]) -> tuple[dict, Path]:
    from detectors.headroom import promql

    snap = _make_snapshot(live, tmp_path)
    _drop(snap, drop)
    promql.set_token(None)
    _ban_everything(monkeypatch)
    state = _new_state(tmp_path / "snap-state")
    out = tmp_path / "snap-out"
    assert _main(*_contract(state, out, "--from-snapshot", snap)) == 0
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    return doc, state


def _no_value_anywhere(doc: dict, entry_id: str) -> None:
    for section in ("entries", "dark", "suppressed"):
        assert entry_id not in {e["entry_id"] for e in doc[section]}, section


def test_a_missing_model_reply_skips_that_entry_loudly(live, tmp_path, monkeypatch):
    doc, state = _run_snapshot(live, tmp_path, monkeypatch, {"Q1_prompt_tokens"})
    miss = doc["replies_not_recorded"]
    assert [(m["label"], m["needed_by"]) for m in miss] == [
        ("Q1_prompt_tokens", "HL-001-prefix-placement")]
    skipped = {s["entry_id"]: s for s in doc["skipped"]}
    assert skipped["HL-001-prefix-placement"]["kind"] == "reply_not_recorded"
    assert "reply not recorded" in skipped["HL-001-prefix-placement"]["reason"]
    _no_value_anywhere(doc, "HL-001-prefix-placement")
    # The rest of the run still ran.
    assert {"HL-002-prefill-kv-imbalance", "HL-004-nixl-expiry"} <= {
        e["entry_id"] for e in doc["entries"]}
    # The day is not counted as evidence.
    assert doc["run"]["data_trust"] == "degraded"
    assert "reply not recorded" in doc["run"]["data_trust_reason"]
    assert doc["window"]["coverage_state"] == "contaminated"
    assert doc["totals"]["replies_not_recorded"] == 1
    codes = {w["code"] for w in doc["warnings"]}
    assert {"reply_not_recorded", "entry_skipped"} <= codes
    conn = sqlite3.connect(str(state / "headroom_state.db"))
    try:
        rows = conn.execute("SELECT COUNT(*) FROM measurement WHERE entry_id = ?",
                            ("HL-001-prefix-placement",)).fetchone()[0]
        trust = conn.execute("SELECT data_trust FROM run").fetchone()[0]
    finally:
        conn.close()
    assert rows == 0 and trust == "degraded"
    report = (tmp_path / "snap-out" / "2026-11-12" / "report.md").read_text()
    assert "## Replies not recorded" in report and "Q1_prompt_tokens" in report


def test_a_missing_dark_reply_is_not_turned_into_a_dark_entry(live, tmp_path, monkeypatch):
    doc, _ = _run_snapshot(live, tmp_path, monkeypatch, {"D1_mfu_series"})
    assert {s["entry_id"]: s["kind"] for s in doc["skipped"]} == {
        "HL-005-mfu-dark": "reply_not_recorded"}
    _no_value_anywhere(doc, "HL-005-mfu-dark")


def test_a_missing_traffic_reply_is_unknown_never_no_traffic(live, tmp_path, monkeypatch):
    # The live run that made the snapshot asked the pods form. With neither
    # form's traffic reply saved, the legacy text is asked, and missed.
    doc, _ = _run_snapshot(live, tmp_path, monkeypatch, {"traffic_check.requests_by_pod"})
    t = doc["header"]["traffic"]
    assert t["status"] == "unknown" and t["epp_rules_stopped"] is True
    assert any("reply not recorded" in r for r in t["reasons"])
    assert [m["label"] for m in doc["replies_not_recorded"]] == ["traffic_check.request_total"]
    assert all(s["kind"] == "epp_rules_stopped" for s in doc["skipped"])


def test_a_missing_trust_reply_says_so(live, tmp_path, monkeypatch):
    doc, _ = _run_snapshot(live, tmp_path, monkeypatch, {"T0_stale_endpoints"})
    assert doc["run"]["data_trust"] == "degraded"
    assert doc["run"]["data_trust_reason"].startswith("reply not recorded")
    assert doc["run"]["stale_endpoints_max"] is None


def test_a_missing_gpu_count_reply_says_so(live, tmp_path, monkeypatch):
    doc, _ = _run_snapshot(live, tmp_path, monkeypatch, {"T2_dcgm_gpus"})
    w = [w for w in doc["warnings"] if w["code"] == "gpus_per_pod_unmeasured"]
    assert len(w) == 1 and "reply not recorded" in w[0]["text"]


def test_a_missing_gpu_count_reply_with_no_gpus_per_pod_given_says_both(
        live, tmp_path, monkeypatch):
    """Issue #10: with fleet.gpus_per_pod empty, the warning says it is not
    given (it once formatted None with :g and stopped the run)."""
    import shutil
    import yaml
    from detectors.core.tests import helpers
    from detectors.headroom import guards, promql

    snap = _make_snapshot(live, tmp_path)
    _drop(snap, {"T2_dcgm_gpus"})
    ws = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, ws)
    path = ws / "cost-models" / "maple.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["fleet"]["gpus_per_pod"] = None
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    promql.set_token(None)
    _ban_everything(monkeypatch)
    out = tmp_path / "snap-out"
    argv = _contract(_new_state(tmp_path / "snap-state"), out, "--from-snapshot", snap)
    argv[argv.index("--cluster") + 1] = ws / "cluster-test.yaml"
    assert _main(*argv) == 0
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    w = [w for w in doc["warnings"] if w["code"] == "gpus_per_pod_unmeasured"]
    assert len(w) == 1 and "reply not recorded" in w[0]["text"]
    assert guards.NO_GPUS_PER_POD in w[0]["text"] and "None" not in w[0]["text"]


def test_a_full_snapshot_has_nothing_not_recorded(live, tmp_path, monkeypatch):
    from detectors.headroom import promql

    snap = _make_snapshot(live, tmp_path)
    promql.set_token(None)
    _ban_everything(monkeypatch)
    out = tmp_path / "o"
    assert _main(*_contract(_new_state(tmp_path / "s"), out, "--from-snapshot", snap)) == 0
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    assert doc["replies_not_recorded"] == [] and doc["skipped"] == []
    assert doc["run"]["data_trust"] == "ok"


def test_a_missing_dark_fallback_reply_is_not_turned_into_a_dark_entry(
        live, tmp_path, monkeypatch):
    """HL-003 is dark on this fixture. Its fallback question (F1) is only
    context, but a reply that was never recorded is still its own result:
    HL-003 is skipped and writes no row, and is never a dark entry."""
    doc, state = _run_snapshot(live, tmp_path, monkeypatch,
                               {"F1_slow_request_fraction"})
    assert [(m["label"], m["needed_by"]) for m in doc["replies_not_recorded"]] == [
        ("F1_slow_request_fraction", "HL-003-request-waste")]
    assert {s["entry_id"]: s["kind"] for s in doc["skipped"]} == {
        "HL-003-request-waste": "reply_not_recorded"}
    _no_value_anywhere(doc, "HL-003-request-waste")
    conn = sqlite3.connect(str(state / "headroom_state.db"))
    try:
        rows = [conn.execute(f"SELECT COUNT(*) FROM {t} WHERE entry_id = ?",
                             ("HL-003-request-waste",)).fetchone()[0]
                for t in ("measurement", "dark_observation", "entry_state")]
    finally:
        conn.close()
    assert rows == [0, 0, 0]


def test_entries_built_before_a_missing_reply_are_capped_too(live, tmp_path, monkeypatch):
    """A missing reply makes the run degraded with tier cap `modeled`. Every
    entry of that run is capped, also the ones built before the missing
    reply turned up, in the output and in the state."""
    doc, state = _run_snapshot(live, tmp_path, monkeypatch,
                               {"F1_slow_request_fraction"})
    assert (doc["run"]["data_trust"], doc["run"]["tier_cap"]) == ("degraded", "modeled")
    assert doc["entries"], "the fixture has open entries"
    for e in doc["entries"]:
        assert e["tier"] != "measured", (e["entry_id"], e["tier"])
        for unit, r in e["recoverable"].items():
            assert r["tier"] != "measured", (e["entry_id"], unit, r["tier"])
    conn = sqlite3.connect(str(state / "headroom_state.db"))
    try:
        tiers = [r[0] for r in conn.execute("SELECT tier FROM measurement")]
    finally:
        conn.close()
    assert tiers and "measured" not in tiers
