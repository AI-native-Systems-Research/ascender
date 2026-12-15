"""The shared run contract (Phase 1 step 10). No network, made-up files.

    --cluster PATH  --pool ID  --state DIR  --out DIR  --at MOMENT
    --from-snapshot DIR  --run-kind live|snapshot|whatif
    --traffic-previous PATH  --record-replies PATH

- Every run asks about one fixed moment. Default: 23:59:59Z of yesterday.
- --out DIR names its folder by the data day asked about, not the clock.
- Every output JSON carries core.timing's header, with the pool's traffic.
- A run from a snapshot needs no network and no token: this test fails if
  any network call is attempted.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from .conftest import CLUSTER_FILE
from .test_record_replies import FakeTransport, PROM_HOST, TOKEN

AT = "2026-11-12T16:20:00Z"


@pytest.fixture
def live(golden_fixture, state_dir, monkeypatch):
    from detectors.headroom import promql
    import requests

    transport = FakeTransport(golden_fixture)
    monkeypatch.setattr(requests, "get", transport.get)
    monkeypatch.setenv("PROM_URL", f"https://{PROM_HOST}")
    monkeypatch.setenv("PROM_TOKEN", TOKEN)
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    yield transport, state_dir
    promql.set_token(None)


def _main(*argv) -> int:
    from detectors.headroom import headroom

    return headroom.main([str(a) for a in argv])


def _contract(state: Path, out: Path, *extra) -> list:
    return ["run", "--cluster", CLUSTER_FILE, "--state", state, "--out", out, *extra]


def _new_state(path: Path) -> Path:
    from detectors.headroom.state import Ledger

    path.mkdir(parents=True, exist_ok=True)
    Ledger.initialize(path / "headroom_state.db").close()
    return path


def test_out_dir_is_named_by_the_data_day_and_carries_the_header(live, tmp_path):
    transport, state_dir = live
    out = tmp_path / "out"
    assert _main(*_contract(state_dir, out, "--at", AT)) == 0
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    assert (out / "2026-11-12" / "report.md").is_file()
    head = doc["header"]
    assert list(head) == ["schema", "cluster_id", "pool_id", "moment", "data_day",
                          "run_kind", "counts_for_history", "snapshot_id", "tool",
                          "versions", "traffic"]
    assert head["schema"] == "detector-header/1"
    assert (head["moment"], head["data_day"], head["run_kind"]) == (
        AT, "2026-11-12", "live")
    assert head["counts_for_history"] is True and head["snapshot_id"] is None
    assert head["tool"] == "headroom" and head["traffic"]["status"] == "ok"
    assert head["pool_id"] == doc["header"]["traffic"]["pool_id"]
    # Every question was asked at that one moment.
    assert {s for s in transport.queries} and doc["run"]["query_end"] == AT


def test_the_default_moment_is_the_end_of_yesterday(live, tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from detectors.core import timing

    monkeypatch.setattr(timing, "utc_now",
                        lambda: datetime(2026, 11, 13, 9, 30, tzinfo=timezone.utc))
    transport, state_dir = live
    out = tmp_path / "out"
    assert _main(*_contract(state_dir, out)) == 0
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    assert doc["header"]["moment"] == "2026-11-12T23:59:59Z"
    assert doc["window"]["window_id"] == "W24-20261112"


def test_at_takes_unix_seconds_too(live, tmp_path):
    transport, state_dir = live
    out = tmp_path / "out"
    assert _main(*_contract(state_dir, out, "--at", "1794614399")) == 0
    doc = json.loads((out / "2026-11-13" / "opportunities.json").read_text())
    assert doc["header"]["moment"] == "2026-11-13T23:59:59Z"


def test_the_raw_file_carries_the_header_too(live, tmp_path):
    transport, state_dir = live
    assert _main(*_contract(state_dir, tmp_path / "out", "--at", AT,
                            "--raw", tmp_path / "raw.json")) == 0
    raw = json.loads((tmp_path / "raw.json").read_text())
    assert raw["header"]["schema"] == "detector-header/1"


def _whatif(state: Path, out: Path, snap: Path) -> int:
    """A what-if run: only from a snapshot (decided: a what-if never asks
    Prometheus), its outputs in <out>/<data day>/whatif/."""
    return _main(*_contract(state, out, "--from-snapshot", snap, "--run-kind", "whatif"))


def _whatif_doc(out: Path) -> dict:
    assert not (out / "2026-11-12" / "opportunities.json").exists()    # never the day's real file
    return json.loads((out / "2026-11-12" / "whatif" / "opportunities.json").read_text())


def test_whatif_is_marked_and_does_not_count_for_history(live, tmp_path):
    snap = _make_snapshot(live, tmp_path)
    # The fixture's state folder is tmp_path itself; a what-if writes
    # nothing inside the state, so it gets a state folder of its own.
    state_dir = _new_state(tmp_path / "state")
    out = tmp_path / "out"
    assert _whatif(state_dir, out, snap) == 0
    head = _whatif_doc(out)["header"]
    assert head["run_kind"] == "whatif" and head["counts_for_history"] is False
    assert (out / "2026-11-12" / "whatif" / "report.md").is_file()


def test_a_whatif_needs_a_snapshot(live, tmp_path, capsys):
    transport, _ = live
    state_dir = _new_state(tmp_path / "state")
    before = _files_in(state_dir)
    assert _main(*_contract(state_dir, tmp_path / "out", "--at", AT,
                            "--run-kind", "whatif")) == 2
    assert "needs --from-snapshot" in capsys.readouterr().err
    assert transport.queries == [] and not (tmp_path / "out").exists()
    assert _files_in(state_dir) == before


def test_bad_run_kinds_are_refused(live, tmp_path, capsys):
    transport, state_dir = live
    code = _main(*_contract(state_dir, tmp_path / "out", "--at", AT,
                            "--run-kind", "snapshot"))
    assert code == 2 and "needs --from-snapshot" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        _main(*_contract(state_dir, tmp_path / "out", "--run-kind", "bogus"))
    assert exc.value.code == 2 and "invalid choice" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_traffic_previous_reports_a_change_as_a_change(live, tmp_path):
    """The previous run's discovery said another EPP was active; this run's
    traffic says v7: the run adapts and says what changed. (It placed the
    pool's InferencePool too, so the pods form carries that placement over
    and the routers are the pool's own; an unplaced one runs
    provisionally, and a provisional pool's routers are not compared.)"""
    transport, state_dir = live
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps({"discovery": {
        "schema": "traffic-discovery/1",
        "active_epps": {"maple": ["maple-production-epp-v6"]},
        "inference_pools": {"maple-serving/maple-production": "maple"}, "epp_pools": {},
        "pool_share": {"maple": 1.0}}}))
    out = tmp_path / "out"
    assert _main(*_contract(state_dir, out, "--at", AT,
                            "--traffic-previous", prev)) == 0
    t = json.loads((out / "2026-11-12" / "opportunities.json").read_text())["header"]["traffic"]
    # A live run is the pods form: what it expected came from the last
    # stored day (here, the discovery given).
    assert t["status"] == "adapted" and t["expected_from"] == "last_stored_day"
    assert t["provisional"] is False
    assert t["changes"] == ["active EPP changed from maple-production-epp-v6 "
                            "to maple-production-epp-v7"]


def test_a_bad_traffic_previous_file_is_refused(live, tmp_path, capsys):
    transport, state_dir = live
    bad = tmp_path / "prev.json"
    bad.write_text("not json")
    assert _main(*_contract(state_dir, tmp_path / "out", "--at", AT,
                            "--traffic-previous", bad)) == 2
    assert "--traffic-previous" in capsys.readouterr().err


# ─────────────────────────────────────────────────────────────────────────────
# From a snapshot: no network, no token.
# ─────────────────────────────────────────────────────────────────────────────

def _make_snapshot(live, tmp_path) -> Path:
    """A made-up snapshot: the replies a live run recorded, in the core
    format, under snap/replies/replies.jsonl, with a manifest."""
    transport, state_dir = live
    snap = tmp_path / "snap"
    (snap / "replies").mkdir(parents=True)
    assert _main(*_contract(state_dir, tmp_path / "live-out", "--at", AT,
                            "--record-replies", snap / "replies" / "replies.jsonl")) == 0
    (snap / "manifest.json").write_text(json.dumps(
        {"snap_id": "made-up-snap", "moment": AT}))
    return snap


def _ban_everything(monkeypatch) -> list:
    import requests

    tried: list = []

    def boom(*a, **k):
        tried.append((a, k))
        raise AssertionError(f"network call attempted: {a!r} {k!r}")

    for name in ("get", "post", "request", "head"):
        monkeypatch.setattr(requests, name, boom)
    monkeypatch.setattr(requests, "Session", boom)
    for name in ("socket", "create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, boom)
    for var in ("PROM_URL", "PROM_TOKEN", "PROM_TOKEN_FILE"):
        monkeypatch.delenv(var, raising=False)
    return tried


def test_a_snapshot_run_needs_no_network_and_no_token(live, tmp_path, monkeypatch):
    from detectors.headroom import promql

    snap = _make_snapshot(live, tmp_path)
    live_doc = json.loads((tmp_path / "live-out" / "2026-11-12" / "opportunities.json").read_text())
    promql.set_token(None)
    tried = _ban_everything(monkeypatch)
    out = tmp_path / "snap-out"
    state = _new_state(tmp_path / "snap-state")
    # No --at: the moment comes from the snapshot's manifest.
    assert _main(*_contract(state, out, "--from-snapshot", snap)) == 0
    assert tried == []
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    head = doc["header"]
    assert (head["run_kind"], head["snapshot_id"], head["moment"]) == (
        "snapshot", "made-up-snap", AT)
    assert doc["run"]["prom_url"] == "snapshot:made-up-snap"
    # The same verdicts as the live run the snapshot was made from.
    def verdicts(d):
        return ([(e["entry_id"], e["status"], e["recoverable"]) for e in d["entries"]],
                [e["entry_id"] for e in d["dark"]],
                [e["entry_id"] for e in d["suppressed"]])
    assert verdicts(doc) == verdicts(live_doc)
    # Nothing was recorded by default: the replies are already saved.
    assert not (state / "replies").exists()


def test_a_snapshot_run_does_not_read_a_token_file(live, tmp_path, monkeypatch):
    snap = _make_snapshot(live, tmp_path)
    _ban_everything(monkeypatch)
    monkeypatch.setenv("PROM_TOKEN_FILE", str(tmp_path / "missing-token"))
    state = _new_state(tmp_path / "snap-state")
    assert _main(*_contract(state, tmp_path / "o", "--from-snapshot", snap)) == 0


def test_a_live_run_kind_with_a_snapshot_is_refused(live, tmp_path, capsys, monkeypatch):
    snap = _make_snapshot(live, tmp_path)
    _ban_everything(monkeypatch)
    state = _new_state(tmp_path / "snap-state")
    assert _main(*_contract(state, tmp_path / "o", "--from-snapshot", snap,
                            "--run-kind", "live")) == 2
    assert "cannot answer from --from-snapshot" in capsys.readouterr().err


def test_a_missing_snapshot_is_a_config_error(state_dir, tmp_path, capsys):
    assert _main(*_contract(state_dir, tmp_path / "o",
                            "--from-snapshot", tmp_path / "nope")) == 2
    assert "--from-snapshot" in capsys.readouterr().err


def test_a_new_empty_state_folder_is_set_up_by_the_run(live, tmp_path):
    """The per-pool runner gives each pool a state folder and never runs
    init-state. A missing or empty folder is set up; one that holds other
    files is refused."""
    transport, _ = live
    state = tmp_path / "new-pool-state"
    assert _main(*_contract(state, tmp_path / "out", "--at", AT)) == 0
    assert (state / "headroom_state.db").is_file() and (state / "pool.json").is_file()
    other = tmp_path / "not-a-state"
    other.mkdir()
    (other / "notes.txt").write_text("hello")
    assert _main(*_contract(other, tmp_path / "out2", "--at", AT)) == 5
    assert not (other / "headroom_state.db").exists()


# ─────────────────────────────────────────────────────────────────────────────
# A what-if run never changes the real state (plan step 10, "Rules that
# apply to every phase": the real state is never used for a what-if).
# ─────────────────────────────────────────────────────────────────────────────

def _files_in(folder: Path) -> dict[str, object]:
    """Every file in the folder, and every row of its database. SQLite's
    own -wal and -shm files are left out: they are its working files, and
    any reader may touch -shm. The database's rows are what the state
    holds."""
    import sqlite3

    files: dict[str, object] = {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))}
    db = folder / "headroom_state.db"
    if db.is_file():
        # Read without creating SQLite's working files beside it (an
        # immutable open), unless a -wal file holds rows not yet merged.
        wal = folder / "headroom_state.db-wal"
        pending = wal.is_file() and wal.stat().st_size > 0
        conn = sqlite3.connect(db.resolve().as_uri() + (
            "?mode=ro" if pending else "?mode=ro&immutable=1"), uri=True)
        try:
            files["headroom_state.db"] = "\n".join(conn.iterdump())
        finally:
            conn.close()
    return files


def test_a_whatif_snapshot_run_writes_nothing_to_the_state(live, tmp_path, monkeypatch):
    from detectors.headroom import promql

    snap = _make_snapshot(live, tmp_path)
    live_doc = json.loads((tmp_path / "live-out" / "2026-11-12" / "opportunities.json").read_text())
    promql.set_token(None)
    _ban_everything(monkeypatch)
    state = _new_state(tmp_path / "snap-state")
    before = _files_in(state)
    out = tmp_path / "whatif-out"
    assert _whatif(state, out, snap) == 0
    assert _files_in(state) == before
    doc = _whatif_doc(out)
    assert doc["header"]["run_kind"] == "whatif"
    assert doc["header"]["counts_for_history"] is False
    # It still measures: the same verdicts as the run the snapshot came from.
    def verdicts(d):
        return ([(e["entry_id"], e["status"], e["recoverable"]) for e in d["entries"]],
                [e["entry_id"] for e in d["dark"]],
                [e["entry_id"] for e in d["suppressed"]])
    assert verdicts(doc) == verdicts(live_doc)


def test_a_whatif_run_reads_the_real_history_but_changes_none_of_it(
        live, tmp_path, monkeypatch):
    """The state already holds a day. A what-if of the same day sees that
    history (it is a re-run of the window) and leaves the database as it
    was, byte for byte."""
    snap = _make_snapshot(live, tmp_path)
    state_dir = _new_state(tmp_path / "state")
    assert _main(*_contract(state_dir, tmp_path / "o1", "--at", AT)) == 0
    before = _files_in(state_dir)
    assert _whatif(state_dir, tmp_path / "o2", snap) == 0
    assert _files_in(state_dir) == before
    doc = _whatif_doc(tmp_path / "o2")
    assert doc["window"]["runs_in_this_window"] == 2


def test_a_whatif_saves_no_replies_into_the_state(live, tmp_path):
    snap = _make_snapshot(live, tmp_path)
    state_dir = _new_state(tmp_path / "state")
    assert _whatif(state_dir, tmp_path / "o", snap) == 0
    assert not (state_dir / "replies").exists()
    assert not (state_dir / "pool.json").exists()


def test_a_whatif_on_a_new_state_folder_creates_nothing(live, tmp_path):
    snap = _make_snapshot(live, tmp_path)
    state = tmp_path / "scratch-pool-state"
    state.mkdir()
    assert _whatif(state, tmp_path / "o", snap) == 0
    assert list(state.iterdir()) == []
    assert _whatif_doc(tmp_path / "o")["header"]["run_kind"] == "whatif"


def test_a_whatif_touches_no_file_in_a_read_only_state(live, tmp_path):
    """A state folder that holds only headroom_state.db, and cannot be written: the
    what-if still runs, and SQLite creates no -wal or -shm file beside it."""
    import shutil

    snap = _make_snapshot(live, tmp_path)
    full = _new_state(tmp_path / "full")
    assert _main(*_contract(full, tmp_path / "o1", "--at", AT)) == 0
    state = tmp_path / "ro-state"
    state.mkdir()
    shutil.copy2(full / "headroom_state.db", state / "headroom_state.db")
    assert not (full / "headroom_state.db-wal").exists() or (
        full / "headroom_state.db-wal").stat().st_size == 0
    before = _files_in(state)
    (state / "headroom_state.db").chmod(0o400)
    state.chmod(0o500)
    try:
        assert _whatif(state, tmp_path / "o2", snap) == 0
        assert sorted(p.name for p in state.iterdir()) == ["headroom_state.db"]
    finally:
        state.chmod(0o700)
        (state / "headroom_state.db").chmod(0o600)
    assert _files_in(state) == before


@pytest.mark.parametrize("extra", [
    (),                                                    # default output is in the state
    ("--raw", "{state}/raw/{window_id}-{run_id}.json"),
    ("--report", "{state}/reports/report-{window_id}.md"),
])
def test_a_whatif_may_not_write_its_outputs_into_the_state(live, tmp_path, capsys, extra):
    from detectors.headroom import headroom

    transport, state_dir = live
    snap = _make_snapshot(live, tmp_path)
    asked = len(transport.queries)
    capsys.readouterr()
    before = _files_in(state_dir)
    argv = ["run", "--cluster", CLUSTER_FILE, "--state", state_dir,
            "--from-snapshot", snap, "--run-kind", "whatif", *extra]
    if extra:
        argv += ["--out", tmp_path / "o"]
    assert _main(*argv) == headroom.EXIT_CONFIG
    assert "never writes to the real state" in capsys.readouterr().err
    assert _files_in(state_dir) == before
    assert len(transport.queries) == asked


# ─────────────────────────────────────────────────────────────────────────────
# A refused run writes nothing, not even a new state folder.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_refused_run_does_not_set_up_a_new_state_folder(live, tmp_path, monkeypatch):
    from detectors.headroom import headroom

    snap = _make_snapshot(live, tmp_path)
    _ban_everything(monkeypatch)
    monkeypatch.setenv("MODEL_ENDPOINT", "x")
    state = tmp_path / "new-state"
    assert _main(*_contract(state, tmp_path / "o", "--from-snapshot", snap)) == (
        headroom.EXIT_PREFLIGHT)
    assert not state.exists()
    empty = tmp_path / "empty-state"
    empty.mkdir()
    assert _main(*_contract(empty, tmp_path / "o", "--from-snapshot", snap)) == (
        headroom.EXIT_PREFLIGHT)
    assert list(empty.iterdir()) == []


def test_a_replay_mismatch_aborts_cleanly_and_marks_the_run_failed(live, tmp_path,
                                                                     monkeypatch, capsys):
    """The run table allows running/ok/failed/aborted. A replay mismatch
    used to write status 'replay_mismatch', so the database refused it and
    the run died with an IntegrityError instead of its own clear abort."""
    import sqlite3

    from detectors.headroom import headroom

    monkeypatch.setattr(headroom, "replay_check", lambda entry, *a, **k: [{
        "status": "mismatch", "entry_id": "HL-X", "expr": "a = b * c",
        "replayed": 0.0, "stated": 1.0, "drift": 1.0}])
    state = _new_state(tmp_path / "state")
    assert _main(*_contract(state, tmp_path / "out", "--at", AT)) == \
        headroom.EXIT_REPLAY_MISMATCH
    assert "REPLAY MISMATCH HL-X" in capsys.readouterr().err
    con = sqlite3.connect(state / "headroom_state.db")
    try:
        status, error = con.execute(
            "SELECT status, error FROM run ORDER BY run_id DESC LIMIT 1").fetchone()
    finally:
        con.close()
    assert status == "failed" and error.startswith("replay_mismatch: ")
    assert not (tmp_path / "out").exists()             # no JSON written


@pytest.mark.parametrize("old", ["{state}/runs/{window_id}-{run_id}.json", "out/ledger.json"])
def test_the_old_out_path_template_is_refused_before_anything_is_asked(live, tmp_path,
                                                                        capsys, old):
    """Phase 1 step 14 dropped the old --out path template. --out is a
    folder; a value that looks like the template is a config error, and
    nothing is sent or written."""
    from detectors.headroom import headroom

    transport, state_dir = live
    asked = len(transport.queries)
    before = _files_in(state_dir)
    capsys.readouterr()
    assert _main(*_contract(state_dir, old)) == headroom.EXIT_CONFIG
    assert "old path template" in capsys.readouterr().err
    assert len(transport.queries) == asked and _files_in(state_dir) == before
