"""A pool can turn one entry off in its cost model (`entries_off`).

Case maple-20261121-prefill-kv-imbalance: on maple, HL-002's KV yardstick
did not track prefill work, and the rule pack's prefill-compute-imbalance
now judges prefill balance on computed tokens. So HL-002 is turned off for
that pool. Turned off means: not built, listed under `skipped` with its
reason, never a zero, and every other entry runs as before.
"""

from __future__ import annotations

import pytest

from .conftest import CLUSTER_FILE, COST_MODEL, fresh_out, output_doc, write_cluster

AT = "2026-11-12T16:20:00Z"
OFF = "HL-002-prefill-kv-imbalance"
WHY = "KV use does not track prefill work here; rule prefill-compute-imbalance covers it"


def _cost_model(extra: str) -> str:
    text = "".join(line for line in COST_MODEL.read_text(encoding="utf-8")
                   .splitlines(keepends=True) if not line.startswith("cluster:"))
    return text + extra


def _run(state_dir, cluster) -> tuple[int, dict]:
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    code = headroom.main(["--state", str(state_dir), "run", "--at", AT,
                          "--out", str(out), "--cluster", str(cluster)])
    return code, (output_doc(out) if code == 0 else {})


@pytest.fixture
def wired(golden_fixture, state_dir, monkeypatch):
    from detectors.headroom import promql

    monkeypatch.setattr(promql, "instant_query", golden_fixture.query_fn)
    promql.set_allowlist({"prometheus.maple-serving.svc:9090"})
    return golden_fixture, state_dir


def test_a_turned_off_entry_is_skipped_with_its_reason(wired, tmp_path):
    fixture, state_dir = wired
    cluster = write_cluster(
        tmp_path / "ws" / "cluster.yaml", CLUSTER_FILE.read_text(encoding="utf-8"),
        cost_model=_cost_model(f'\nentries_off:\n  {OFF}: "{WHY}"\n'))
    code, doc = _run(state_dir, cluster)
    assert code == 0
    for section in ("entries", "dark", "suppressed"):
        assert OFF not in {e["entry_id"] for e in doc[section]}, section
    skipped = {s["entry_id"]: s for s in doc["skipped"]}
    assert skipped[OFF]["kind"] == "turned_off"
    assert WHY in skipped[OFF]["reason"]
    # Turned off on purpose is not a problem with the run.
    warn = [w for w in doc["warnings"] if w["code"] == "entry_skipped"]
    assert [w["level"] for w in warn] == ["info"]
    assert doc["run"]["data_trust"] == "ok"
    # It asked none of its own questions.
    assert not [r for r in fixture.requests
                if "avg by (pod) (avg_over_time(vllm:kv_cache_usage_perc" in r.query]
    # Every other entry still ran.
    assert {"HL-001-prefix-placement", "HL-004-nixl-expiry"} <= {
        e["entry_id"] for e in doc["entries"]}


def test_without_the_key_every_entry_runs(wired, tmp_path):
    fixture, state_dir = wired
    cluster = write_cluster(tmp_path / "ws" / "cluster.yaml",
                            CLUSTER_FILE.read_text(encoding="utf-8"))
    code, doc = _run(state_dir, cluster)
    assert code == 0
    assert not doc["skipped"]
    assert OFF in ({e["entry_id"] for e in doc["entries"]}
                   | {e["entry_id"] for e in doc["suppressed"]})


@pytest.mark.parametrize("extra, says", [
    (f"\nentries_off:\n  {OFF}: \"\"\n", "no reason given"),
    ('\nentries_off:\n  HL-999-made-up: "typo"\n', "names no entry"),
])
def test_a_bad_entries_off_is_refused(wired, tmp_path, capsys, extra, says):
    fixture, state_dir = wired
    cluster = write_cluster(tmp_path / "ws" / "cluster.yaml",
                            CLUSTER_FILE.read_text(encoding="utf-8"),
                            cost_model=_cost_model(extra))
    code, _ = _run(state_dir, cluster)
    assert code != 0
    captured = capsys.readouterr()
    assert says in captured.err + captured.out
    # Refused before anything is written.
    import sqlite3
    conn = sqlite3.connect(str(state_dir / "headroom_state.db"))
    try:
        assert conn.execute("SELECT COUNT(*) FROM run").fetchone()[0] == 0
    finally:
        conn.close()
