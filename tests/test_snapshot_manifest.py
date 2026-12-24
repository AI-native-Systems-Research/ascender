"""snapshot.json, the not-collected list and the wrap of Phase 0 days (Phase 2).

Made-up clusters and folders only; no network.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import detect_fakes as fk
from ascender.snapshot import code, manifest, not_collected as nc, wrap
from detectors.core import scope

DAY = "2026-11-17"


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    fk.write_cluster(w / "cluster.yaml", fk.SINGLE)
    snap = w / "snapshots" / DAY
    fk.write_snapshot(snap, cluster_id="solo", moment=fk.MOMENT, bodies=fk.single_bodies())
    (snap / "series" / "up").mkdir(parents=True)
    (snap / "series" / "up" / "0000.json.gz").write_bytes(b"x")
    (snap / "config-used").mkdir()
    (snap / "config-used" / "a.yaml").write_text("a: 1\n")
    backfill = w / "snapshots" / "2026-11-10"
    (backfill / "series" / "up").mkdir(parents=True)
    (backfill / "series" / "up" / "0000.json.gz").write_bytes(b"y")
    (backfill / "manifest.json").write_text(json.dumps(
        {"cluster_id": "solo", "snap_id": "2026-11-10", "moment": "2026-11-10T23:59:59Z",
         "not_collected": [{"what": "replies", "why": "raw data only"}]}))
    return w


def _cluster(w):
    return scope.load_cluster(w / "cluster.yaml")


def test_the_record_has_every_field_the_plan_names(ws):
    snap = ws / "snapshots" / DAY
    doc = manifest.build(snap, _cluster(ws), kind="daily", reasons={})
    assert doc["schema"] == "snapshot/1" and doc["snap_id"] == DAY
    assert doc["cluster_id"] == "solo" and doc["moment"] == fk.MOMENT
    assert set(doc["captured"]) == {"metrics_from", "metrics_to", "cluster_config_at", "late"}
    (pool,) = doc["pools"]
    assert pool["pool_id"] == "main" and pool["namespace"] == "main-serving"
    v = pool["variables"]["variables"]
    assert v["$EPP_ACTIVE"] == "main-epp-v4" and v["$NAMESPACE"] == "main-serving"
    assert set(pool["state_after"]) == set(code.TOOLS)
    assert set(doc["code"]) == {"commit", "tree_digest", "core", "tools"}
    assert set(doc["code"]["tools"]) == set(code.TOOLS)
    assert all(len(d) == 64 for d in doc["code"]["tools"].values())


def test_write_fingerprints_every_file_and_verify_sees_a_change(ws):
    snap = ws / "snapshots" / DAY
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={}))
    doc = manifest.read(snap)
    assert set(doc["files"]) == {"manifest.json", "replies/replies.jsonl", "config-used/a.yaml",
                                 "series/up/0000.json.gz", "not_collected.json"}
    assert manifest.verify(snap) == []
    (snap / "config-used" / "a.yaml").write_text("a: 2\n")
    (snap / "new.txt").write_text("x")
    assert manifest.verify(snap) == ["changed: config-used/a.yaml", "new: new.txt"]


def test_write_twice_leaves_the_file_alone(ws):
    snap = ws / "snapshots" / DAY
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={},
                                        built_at="2026-11-18T00:10:00Z"))
    first = (snap / "snapshot.json").read_bytes()
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={},
                                        built_at="2026-11-19T00:10:00Z"))
    assert (snap / "snapshot.json").read_bytes() == first


def test_write_verdict_lists_the_file_and_leaves_an_unchanged_one_alone(ws):
    snap = ws / "snapshots" / DAY
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={}))
    path = snap / "verdict" / "check.json"
    assert manifest.write_verdict(path, {"b": 1, "a": [2]}) == path
    assert path.read_text(encoding="utf-8") == '{\n "a": [\n  2\n ],\n "b": 1\n}\n'
    assert manifest.read(snap)["files"]["verdict/check.json"] == manifest.sha256(path)
    assert manifest.verify(snap) == []
    before = path.stat().st_mtime_ns
    manifest.write_verdict(path, {"a": [2], "b": 1})
    assert path.stat().st_mtime_ns == before


def test_write_verdict_refuses_nan_and_writes_nothing(ws):
    path = ws / "snapshots" / DAY / "verdict" / "check.json"
    with pytest.raises(ValueError):
        manifest.write_verdict(path, {"x": float("nan")})
    assert not path.exists()


def test_missing_parts_are_listed_with_their_reason_never_left_out(ws):
    snap = ws / "snapshots" / DAY
    doc = manifest.build(snap, _cluster(ws), kind="daily",
                         reasons={"cluster-config": nc.CAPTURED_LATE, "logs": nc.CAPTURED_LATE})
    got = {(e["what"], e["pool"]): e["why"] for e in doc["not_collected"]}
    assert got[("cluster-config", "_cluster")] == nc.CAPTURED_LATE
    assert got[("logs", "_cluster")] == nc.CAPTURED_LATE
    assert got[("versions", "_cluster")] == "not found in the snapshot"
    assert ("state-after", "main") in got
    assert got[("cluster-config:inferencepools", "_cluster")] == "Forbidden"
    assert got[("cluster-config:inferenceobjectives", "_cluster")] == "Forbidden"
    assert got[("traces", "_cluster")] == nc.TRACES_WHY
    assert doc["parts"]["replies"] == "present" and doc["parts"]["logs"] == "not collected"


def test_an_inferred_value_is_marked_inferred(ws):
    snap = ws / "snapshots" / DAY
    doc = manifest.build(snap, _cluster(ws), kind="daily", reasons={},
                         inferred=[{"what": "pool_name", "pool": "main", "value": "main-prod"}])
    assert doc["inferred"] == [{"what": "pool_name", "pool": "main", "value": "main-prod",
                                "inferred": True}]


def test_a_recorder_entry_in_not_collected_json_is_kept(ws):
    snap = ws / "snapshots" / DAY
    (snap / "not_collected.json").write_text(json.dumps(
        [{"what": "question list", "why": "not built (x); 2026-11-16's list was reused"}]))
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={}))
    items = json.loads((snap / "not_collected.json").read_text())
    assert {"what": "question list", "why": "not built (x); 2026-11-16's list was reused",
            "pool": "_cluster"} in items
    from ascender.recorder import lists
    assert lists.list_was_reused(snap)          # the recorder still reads it


def test_state_after_is_copied_per_pool_and_tool(ws, tmp_path):
    snap = ws / "snapshots" / DAY
    state = tmp_path / "state"
    for tool in code.TOOLS:
        (state / "main" / tool).mkdir(parents=True)
        (state / "main" / tool / "db").write_text(tool)
        (state / "main" / tool / "db-shm").write_text("noise")
    got = manifest.copy_state_after(snap, state, "main")
    assert all(got[t]["path"] == f"state-after/main/{t}" for t in code.TOOLS)
    assert not (snap / "state-after" / "main" / "rule_pack" / "db-shm").exists()
    again = manifest.copy_state_after(snap, state, "main")
    assert again == got


def test_the_commit_is_read_from_git_files_without_running_git(tmp_path):
    repo = tmp_path / "r"
    (repo / ".git" / "refs" / "heads").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (repo / ".git" / "refs" / "heads" / "main").write_text("a" * 40 + "\n")
    assert code.git_commit(repo) == "a" * 40
    # a worktree: .git is a file
    wt = tmp_path / "wt"
    gd = repo / ".git" / "worktrees" / "wt"
    gd.mkdir(parents=True)
    (gd / "HEAD").write_text("ref: refs/heads/p2\n")
    (gd / "commondir").write_text("../..\n")
    (repo / ".git" / "packed-refs").write_text("# pack\n" + "b" * 40 + " refs/heads/p2\n")
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {gd}\n")
    assert code.git_commit(wt) == "b" * 40
    assert code.git_commit(tmp_path / "none") is None


# --------------------------------------------------------------------------- #
# Wrapping the Phase 0 days
# --------------------------------------------------------------------------- #


def test_wrap_adds_two_files_and_changes_no_old_one(ws):
    before = {d: manifest.fingerprints(d) for d in wrap.day_folders(ws / "snapshots")}
    results = wrap.wrap_all(ws, out=lambda s: None)
    assert [r["status"] for r in results] == ["wrapped", "wrapped"]
    for d, old in before.items():
        now = manifest.fingerprints(d)
        assert {k: now[k] for k in old} == old
        assert set(now) - set(old) == {"not_collected.json"}
        assert (d / "snapshot.json").is_file() and manifest.verify(d) == []
        doc = manifest.read(d)
        assert doc["kind"] == "wrapped"
        why = {e["what"]: e["why"] for e in doc["not_collected"]}
        assert why["cluster-config"] == why["logs"] == why["versions"] == nc.BEFORE_PHASE2
    backfill = manifest.read(ws / "snapshots" / "2026-11-10")
    assert backfill["parts"]["replies"] == "not collected"
    assert [e for e in backfill["not_collected"] if e["what"] == "replies"] == \
        [{"what": "replies", "why": "raw data only", "pool": "_cluster"}]
    assert backfill["pools"][0]["variables"] == {"not_collected": "no saved replies"}


def test_wrap_twice_changes_nothing(ws):
    wrap.wrap_all(ws, out=lambda s: None)
    first = {d: (d / "snapshot.json").read_bytes() for d in wrap.day_folders(ws / "snapshots")}
    results = wrap.wrap_all(ws, out=lambda s: None)
    assert [r["status"] for r in results] == ["unchanged", "unchanged"]
    assert {d: (d / "snapshot.json").read_bytes() for d in first} == first


def test_wrap_refuses_a_day_whose_not_collected_file_it_would_change(ws):
    snap = ws / "snapshots" / DAY
    (snap / "not_collected.json").write_text("[]")
    with pytest.raises(wrap.WrapError, match="would change it"):
        wrap.wrap_day(snap, _cluster(ws))
    assert not (snap / "snapshot.json").exists()


def test_wrap_leaves_a_daily_snapshot_alone(ws):
    snap = ws / "snapshots" / DAY
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={}))
    first = (snap / "snapshot.json").read_bytes()
    results = wrap.wrap_all(ws, out=lambda s: None)
    assert [r["day"] for r in results] == ["2026-11-10"]
    assert (snap / "snapshot.json").read_bytes() == first


def test_a_rewrap_after_the_verdict_run_keeps_state_after(ws, tmp_path):
    wrap.wrap_all(ws, out=lambda s: None)
    snap = ws / "snapshots" / DAY
    state = tmp_path / "state"
    (state / "main" / "rule_pack").mkdir(parents=True)
    (state / "main" / "rule_pack" / "x").write_text("1")
    manifest.copy_state_after(snap, state, "main", tools=["rule_pack"])
    r = wrap.wrap_day(snap, _cluster(ws))
    assert r["status"] == "wrapped"
    doc = manifest.read(snap)
    assert doc["pools"][0]["state_after"]["rule_pack"]["path"] == "state-after/main/rule_pack"
    assert "state-after/main/rule_pack/x" in doc["files"]


def test_the_token_scan_finds_a_planted_token_in_text_and_in_gz(ws):
    import gzip
    snap = ws / "snapshots" / DAY
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={}))
    scan = manifest.read(snap)["token_scan"]
    assert scan["hits"] == [] and scan["files"] == len(manifest.read(snap)["files"])
    (snap / "logs").mkdir()
    (snap / "logs" / "x.log").write_text("Authorization: Bearer sha256~PlantedTokenAbCdEfGhIjKl0123\n")
    (snap / "series" / "up" / "0400.json.gz").write_bytes(gzip.compress(
        b'{"x": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig"}'))
    manifest.write(snap, manifest.build(snap, _cluster(ws), kind="daily", reasons={}))
    hits = {h["file"] for h in manifest.read(snap)["token_scan"]["hits"]}
    assert hits == {"logs/x.log", "series/up/0400.json.gz"}


def test_code_that_says_token_is_not_a_token(tmp_path):
    from ascender.collect import redact
    p = tmp_path / "x.py"
    p.write_text('token = read_token(path)\nPROM_TOKEN_FILE = "~/.prom_token"\n')
    assert redact.find_tokens_in_file(p) == []


def test_label_names_and_share_by_from_saved_series(tmp_path):
    import gzip
    from ascender.snapshot import labels
    snap = tmp_path / "snap"
    d = snap / "series" / "epp_request_total"
    d.mkdir(parents=True)
    res = [{"metric": {"__name__": "epp_request_total", "pod": "p", "priority": "60",
                       "app_kubernetes_io_name": "e1"}, "values": [[0, "10"], [60, "40"]]},
           {"metric": {"__name__": "epp_request_total", "pod": "p", "priority": "40",
                       "app_kubernetes_io_name": "e1"}, "values": [[0, "5"], [60, "2"]]},
           {"metric": {"__name__": "epp_request_total", "pod": "p", "priority": "40",
                       "app_kubernetes_io_name": "e2"}, "values": [[0, "0"], [60, "99"]]}]
    (d / "0000.json.gz").write_bytes(gzip.compress(json.dumps(
        {"body": {"data": {"result": res}}}).encode()))
    names = labels.label_names(snap, "epp")
    assert names == {"epp_request_total": ["app_kubernetes_io_name", "priority"]}
    assert labels.objective_like(names) == {"epp_request_total": ["priority"]}
    share = labels.share_by(snap, "epp_request_total", "priority", epp="e1")
    assert share == {"40": {"increase": 2, "share": 0.0625, "series": 1},
                     "60": {"increase": 30, "share": 0.9375, "series": 1}}
