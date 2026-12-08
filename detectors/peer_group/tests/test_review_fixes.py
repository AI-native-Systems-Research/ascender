"""Fixes from the review of Phase 1 steps 3-5.

- A state file is one pool's history: a second pool is refused, and the
  default state and report folders are split by pool when cluster.yaml
  declares several pools.
- --record-replies: a failed reply is never lost (errors file), and every
  line carries the run's pool.
- status: refused Prometheus settings are reported, not hidden.

All fixtures are the fake Prometheus from conftest. No network.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from .conftest import BASE_TS, CLUSTER_ARGS, SCOPE, FakeProm, base_responses
from detectors.peer_group import peer_group as pg

# Two made-up pools in two namespaces. No real name.
TWO_POOLS = {
    "cluster_id": "acme",
    "pools": [{"id": "alpha", "namespace": "alpha-serving"},
              {"id": "beta", "namespace": "beta-serving"}],
    "epps": [{"name": "alpha-epp-v1", "pool": "alpha", "role": "active"},
             {"name": "beta-epp-v1", "pool": "beta", "role": "active"}],
}


def _cluster_file(tmp_path: Path, doc=None) -> Path:
    path = tmp_path / "cluster.yaml"
    path.write_text(yaml.safe_dump(doc or TWO_POOLS), encoding="utf-8")
    return path


def _lines(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l]


# --------------------------------------------------------------------------- #
# One state file per pool
# --------------------------------------------------------------------------- #

def test_a_second_pool_cannot_use_the_same_state(tmp_path, metrics_doc, capsys):
    cfile = _cluster_file(tmp_path)
    state = tmp_path / "shared-state"
    assert pg.main(["init-state", "--state", str(state)]) == 0
    codes = {}
    for pool in ("alpha", "beta"):
        codes[pool] = pg.main(
            ["run", "--cluster", str(cfile), "--pool", pool, "--state", str(state),
             "--out", str(tmp_path / pool), "--at", str(BASE_TS)],
            prom_factory=lambda: FakeProm(base_responses(metrics_doc)))
    assert codes["alpha"] in (pg.EXIT_OK, pg.EXIT_PARTIAL)
    assert codes["beta"] == pg.EXIT_STATE
    err = capsys.readouterr().err
    assert "belongs to cluster acme, pool alpha" in err
    assert "own --state folder" in err
    # Pool beta wrote nothing into alpha's history.
    conn = pg.connect_ro(state / pg.STATE_FILENAME)
    try:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert pg.state_owner(conn) == {"cluster_id": "acme", "pool_id": "alpha"}
    finally:
        conn.close()


def test_a_state_with_no_owner_is_claimed_by_its_first_run(state):
    conn = pg.connect_rw(state)
    try:
        assert pg.state_owner(conn) == {"cluster_id": None, "pool_id": None}
        pg.claim_state(conn, "acme", "alpha")
        pg.claim_state(conn, "acme", "alpha")       # running twice is fine
        assert pg.state_owner(conn) == {"cluster_id": "acme", "pool_id": "alpha"}
    finally:
        conn.close()


def test_default_state_and_reports_are_split_by_pool(tmp_path, monkeypatch, metrics_doc):
    monkeypatch.setenv("PEER_GROUP_STATE_DIR", str(tmp_path / "pgs"))
    real_config = pg.PACKAGE_ROOT / "config"
    for pool in ("alpha", "beta"):
        pg.init_db(tmp_path / "pgs" / pool / pg.STATE_FILENAME)
    # Reports go under PACKAGE_ROOT by default; point it at the temp folder.
    monkeypatch.setattr(pg, "PACKAGE_ROOT", tmp_path / "pkg")
    cfile = _cluster_file(tmp_path)
    for pool in ("alpha", "beta"):
        code = pg.main(["run", "--cluster", str(cfile), "--pool", pool,
                        "--at", str(BASE_TS),
                        "--config", str(real_config / "peer_group.toml"),
                        "--metrics", str(real_config / "metrics.yaml")],
                       prom_factory=lambda: FakeProm(base_responses(metrics_doc)))
        assert code in (pg.EXIT_OK, pg.EXIT_PARTIAL), pool
    wid = pg.window_id(BASE_TS, 86400)
    for pool in ("alpha", "beta"):
        doc = json.loads((tmp_path / "pkg" / "reports" / pool / wid / "findings.json")
                         .read_text(encoding="utf-8"))
        assert doc["run"]["window_outcome"] == "claimed", pool


def test_one_pool_keeps_the_old_default_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("PEER_GROUP_STATE_DIR", str(tmp_path / "pgs"))
    cluster, scope = pg.load_cluster_scope(CLUSTER_ARGS[1])
    assert pg.pool_dir_for(cluster, scope) is None
    assert pg.resolve_state_path(None, pg.pool_dir_for(cluster, scope)) == \
        tmp_path / "pgs" / pg.STATE_FILENAME
    cluster2, scope2 = pg.load_cluster_scope(str(_cluster_file(tmp_path)), "beta")
    assert pg.resolve_state_path(None, pg.pool_dir_for(cluster2, scope2)) == \
        tmp_path / "pgs" / "beta" / pg.STATE_FILENAME


def test_status_refuses_another_pools_state(tmp_path, config):
    state = tmp_path / "s.db"
    pg.init_db(state)
    conn = pg.connect_rw(state)
    try:
        pg.claim_state(conn, "acme", "alpha")
    finally:
        conn.close()
    doc, code = pg.build_status(state, config, no_prom_check=True, at=BASE_TS, scope=SCOPE)
    assert code == pg.STATUS_EXIT_STATUS_FAILED
    assert doc["recommend"] == "blocked"
    assert "another pool's" in doc["reason"]
    assert doc["state"]["pool_id"] == "alpha"


# --------------------------------------------------------------------------- #
# --record-replies
# --------------------------------------------------------------------------- #

def _record_run(tmp_path, prom, rec, *extra):
    state = tmp_path / "s.db"
    if not state.exists():
        pg.init_db(state)
    return pg.main(["run", "--state", str(state), "--out", str(tmp_path / "out"),
                    "--at", str(BASE_TS), "--force", *CLUSTER_ARGS,
                    "--record-replies", str(rec), *extra],
                   prom_factory=lambda: prom)


def test_a_later_failed_run_is_kept_in_the_errors_file(tmp_path, metrics_doc):
    rec = tmp_path / "rec" / "r.jsonl"
    first = _record_run(tmp_path, FakeProm(base_responses(metrics_doc)), rec)
    assert first in (pg.EXIT_OK, pg.EXIT_PARTIAL)
    ok_lines = _lines(rec)
    assert ok_lines and all(l["ok"] for l in ok_lines)
    errors = pg.errors_path_for(rec)
    assert errors == rec.with_name("r.errors.jsonl")
    assert _lines(errors) == []

    second = _record_run(tmp_path, FakeProm(fail=True), rec)
    assert second == pg.EXIT_PROM_DOWN
    # The good replies are kept (core's rule) ...
    assert _lines(rec) == ok_lines
    # ... and the failure is not lost.
    bad = _lines(errors)
    assert bad and all(not l["ok"] and l["error"] for l in bad)
    assert bad[0]["question"]["label"] == "discovery.pods"


def test_errors_file_beside_a_snapshot_replies_file():
    assert pg.errors_path_for(Path("snap/replies/replies.jsonl")) == \
        Path("snap/replies/errors.jsonl")


def test_recorded_lines_carry_the_runs_pool(tmp_path, metrics_doc):
    rec = tmp_path / "r.jsonl"
    _record_run(tmp_path, FakeProm(base_responses(metrics_doc)), rec)
    pools = {l["question"]["pool"] for l in _lines(rec)
             if not l["question"]["label"].startswith(("traffic_check.", "epp_pool."))}
    assert pools == {SCOPE.pool_id}


def test_record_pool_still_overrides(tmp_path, metrics_doc):
    rec = tmp_path / "r.jsonl"
    _record_run(tmp_path, FakeProm(base_responses(metrics_doc)), rec,
                "--record-pool", "other")
    assert "other" in {l["question"]["pool"] for l in _lines(rec)}


# --------------------------------------------------------------------------- #
# status and refused Prometheus settings
# --------------------------------------------------------------------------- #

def test_status_reports_a_refused_prometheus_url(tmp_path, monkeypatch, capsys):
    state = tmp_path / "s.db"
    pg.init_db(state)
    monkeypatch.setenv("PROM_URL", "http://prometheus.example.com")
    monkeypatch.delenv("PROM_TOKEN", raising=False)
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    code = pg.main(["status", "--state", str(state), "--at", str(BASE_TS), *CLUSTER_ARGS])
    doc = json.loads(capsys.readouterr().out)
    assert code == pg.STATUS_EXIT_PROM_DOWN
    assert doc["recommend"] == "blocked"
    assert doc["prometheus"]["reachable"] is False
    assert doc["prometheus"]["error"].startswith("Prometheus settings refused:")
    assert "http" in doc["prometheus"]["error"]


def test_status_reports_a_missing_prometheus_url(tmp_path, monkeypatch, capsys):
    state = tmp_path / "s.db"
    pg.init_db(state)
    monkeypatch.delenv("PROM_URL", raising=False)
    monkeypatch.delenv("PROM_HOST", raising=False)
    code = pg.main(["status", "--state", str(state), "--at", str(BASE_TS), *CLUSTER_ARGS])
    doc = json.loads(capsys.readouterr().out)
    assert code == pg.STATUS_EXIT_PROM_DOWN
    assert "PROM_URL not set" in doc["prometheus"]["error"]


def test_status_no_prom_check_still_skips_the_probe(tmp_path, monkeypatch, capsys):
    state = tmp_path / "s.db"
    pg.init_db(state)
    monkeypatch.setenv("PROM_URL", "http://prometheus.example.com")
    code = pg.main(["status", "--state", str(state), "--at", str(BASE_TS),
                    "--no-prom-check", *CLUSTER_ARGS])
    doc = json.loads(capsys.readouterr().out)
    assert code == pg.STATUS_EXIT_RUN
    assert doc["prometheus"]["reachable"] is None
