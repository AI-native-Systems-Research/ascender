"""Seeds: capture, check, list, use, and the chain that starts from one.

Invented workspaces in temp folders only (tests/test_snapshot_daily.py's
fixture and fake detectors). The checks are tried on hand-made state
folders in the tools' own layout: a headroom and a peer group database
made from their schema.sql, and a rule pack history. One test runs the
real detectors over three made-up days (tests/made_up_cluster.py), offline.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import stat
import tempfile
from pathlib import Path

import pytest

import detect_fakes as fk
from ascender.snapshot import code, manifest, seeds, verdict as vd
from detectors.core import files, timing

from test_snapshot_daily import DAYS, fake_run_detect, ws  # noqa: F401 - ws is a fixture

HEADROOM_SCHEMA = Path(vd.__file__).resolve().parents[2] / "detectors" / "headroom" / "schema.sql"
PEER_SCHEMA = (Path(vd.__file__).resolve().parents[2] / "detectors" / "peer_group" / "config"
               / "schema.sql")


@pytest.fixture(autouse=True)
def _writable_after(tmp_path):
    """Seeds are read only; make everything writable again so pytest can
    remove its temp folders. Only this test's own folder is touched."""
    yield
    for p in [tmp_path, *tmp_path.rglob("*")]:
        if not p.is_symlink():
            p.chmod(p.stat().st_mode | stat.S_IWUSR | stat.S_IXUSR if p.is_dir()
                    else p.stat().st_mode | stat.S_IWUSR)


def _index(day: str) -> int:
    from datetime import date
    return (date.fromisoformat(day) - date(1970, 1, 1)).days


# --------------------------------------------------------------------------- #
# Hand-made state in the tools' layout
# --------------------------------------------------------------------------- #


def headroom_state(folder: Path, days, *, pool="main", cluster="solo", cost_hash="c0",
                   gaps=(), contaminated=()):
    from detectors.headroom.windows import window_bounds, window_id
    folder.mkdir(parents=True, exist_ok=True)
    files.atomic_write_json(folder / "pool.json", {"schema": "headroom-state-pool/1",
                                                   "cluster_id": cluster, "pool_id": pool})
    conn = sqlite3.connect(str(folder / "headroom_state.db"))
    conn.executescript(HEADROOM_SCHEMA.read_text())
    first = None
    for day in sorted(set(days) | set(gaps) | set(contaminated)):
        i = _index(day)
        start, end = (timing.format_rfc3339(t) for t in window_bounds(i, 24))
        wid = window_id(i, 24)
        if day in gaps:
            conn.execute("INSERT INTO window_coverage (window_index, window_hours, window_id, "
                         "window_start, window_end, state, recorded_at) "
                         "VALUES (?,24,?,?,?,'gap','2026-11-30T00:00:00Z')",
                         (i, wid, start, end))
            continue
        run = conn.execute(
            "INSERT INTO run (window_index, window_hours, window_id, query_end, window_start, "
            "window_end, started_at, mode, code_version, cost_model_hash, epp_scope, prom_url, "
            "status) VALUES (?,24,?,?,?,?,'2026-11-30T00:00:00Z','tokens_only','1',?,'x',"
            "'http://prom.example.test','ok')", (i, wid, end, start, end, cost_hash)).lastrowid
        state = "contaminated" if day in contaminated else "data"
        conn.execute("INSERT INTO window_coverage (window_index, window_hours, window_id, "
                     "window_start, window_end, state, run_id, run_count, recorded_at) "
                     "VALUES (?,24,?,?,?,?,?,1,'2026-11-30T00:00:00Z')",
                     (i, wid, start, end, state, run))
        if first is None and state == "data":
            first = (i, wid, start)
            conn.execute("INSERT INTO measurement (run_id, entry_id, window_index, window_hours, "
                         "window_id, query_end, value, unit, tier, outcome, model_version) "
                         "VALUES (?,'HL-001-prefix-placement',?,24,?,?,10.0,'tokens/day',"
                         "'measured','measured','1')", (run, i, wid, end))
            conn.execute("INSERT INTO entry_state (entry_id, status, first_seen_window, "
                         "last_data_window, last_eval_window, first_seen_window_id, "
                         "first_seen_at, updated_at, baseline_value, baseline_window) "
                         "VALUES ('HL-001-prefix-placement','open',?,?,?,?,?,"
                         "'2026-11-30T00:00:00Z',10.0,?)", (i, i, i, wid, start, i))
    conn.commit()
    conn.close()
    return folder


def peer_state(folder: Path, days, *, pool="main", cluster="solo"):
    from detectors.peer_group import peer_group as pg
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(folder / "peer_state.db"))
    conn.executescript(PEER_SCHEMA.read_text())
    conn.execute("INSERT INTO schema_meta VALUES ('cluster_id', ?)", (cluster,))
    conn.execute("INSERT INTO schema_meta VALUES ('pool_id', ?)", (pool,))
    for day in sorted(days):
        i = _index(day)
        # What a run does first: gap rows for the trailing windows before its own.
        pg.backfill_gaps(conn, i, 86400)
        wid = pg.window_id_for_index(i, 86400)
        run = conn.execute("INSERT INTO runs (window_id, query_ts, started_at, prom_url, "
                           "package_version, status) VALUES (?,?,'2026-11-30T00:00:00Z',"
                           "'http://prom.example.test','1','ok')",
                           (wid, (i + 1) * 86400 - 1)).lastrowid
        conn.execute("INSERT OR REPLACE INTO window_coverage (window_id, window_idx, "
                     "window_seconds, window_start, window_end, status, run_id) "
                     "VALUES (?,?,86400,?,?,'data',?)",
                     (wid, i, pg.iso(i * 86400), pg.iso((i + 1) * 86400), run))
    conn.commit()
    conn.close()
    return folder


def rules_state(folder: Path, days, *, pool="main", cluster="solo"):
    lines = [json.dumps({"pool_id": pool, "cluster_id": cluster, "run_kind": "snapshot",
                         "window_id": "W24-" + d.replace("-", ""),
                         "data_at": f"{d}T23:59:59Z"}) for d in sorted(days)]
    p = folder / "history" / "runs.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(l + "\n" for l in lines))
    return folder


def state_folder(base: Path, days=DAYS, **kw) -> Path:
    headroom_state(base / "headroom", days, **{k: v for k, v in kw.items()
                                               if k in ("pool", "cluster", "cost_hash", "gaps",
                                                        "contaminated")})
    peer_state(base / "peer_group", days, **{k: v for k, v in kw.items()
                                             if k in ("pool", "cluster")})
    rules_state(base / "rule_pack", days, **{k: v for k, v in kw.items()
                                             if k in ("pool", "cluster")})
    return base


def _today_cost(ws):
    return seeds.today_cost_model(ws, "main")


# --------------------------------------------------------------------------- #
# The readers
# --------------------------------------------------------------------------- #


def test_each_tools_reader_names_its_pool_and_first_and_last_window(tmp_path):
    base = state_folder(tmp_path / "s", days=DAYS, gaps=())
    for tool in code.TOOLS:
        sp = seeds.span_of(tool, base / tool)
        assert sp["pools"] == ["main"] and sp["clusters"] == ["solo"], tool
        assert (sp["first_day"], sp["last_day"]) == (DAYS[0], DAYS[-1]), tool
        assert (sp["data"], sp["gap"]) == (3, 0), tool        # no leading gaps counted
        assert sp["first_window"] == _index(DAYS[0]) and sp["last_window"] == _index(DAYS[-1])


def test_the_readers_work_on_a_read_only_folder_and_change_nothing(tmp_path):
    base = state_folder(tmp_path / "s")
    names = sorted(p.relative_to(base).as_posix() for p in base.rglob("*"))
    before = {t: manifest.tree_digest(base / t) for t in code.TOOLS}
    seeds._read_only(base)
    for tool in code.TOOLS:
        assert seeds.span_of(tool, base / tool)["last_day"] == DAYS[-1]
    assert {t: manifest.tree_digest(base / t) for t in code.TOOLS} == before
    assert sorted(p.relative_to(base).as_posix() for p in base.rglob("*")) == names


def test_the_readers_see_rows_still_in_a_wal_file_of_a_read_only_copy(tmp_path):
    """A tool that stopped leaves rows in its -wal file; a state-after copy
    keeps that file. The rows count, and the read-only folder stays as it is."""
    from detectors.headroom.windows import window_bounds, window_id
    from detectors.peer_group import peer_group as pg
    i = _index(DAYS[2])
    start, end = (timing.format_rfc3339(t) for t in window_bounds(i, 24))
    for tool, make, sql, args in (
            ("headroom", headroom_state,
             "INSERT INTO window_coverage (window_index, window_hours, window_id, window_start, "
             "window_end, state, recorded_at) VALUES (?,24,?,?,?,'gap','2026-11-30T00:00:00Z')",
             (i, window_id(i, 24), start, end)),
            ("peer_group", peer_state,
             "INSERT INTO window_coverage (window_id, window_idx, window_seconds, window_start, "
             "window_end, status) VALUES (?,?,86400,?,?,'gap')",
             (pg.window_id_for_index(i, 86400), i, pg.iso(i * 86400), pg.iso((i + 1) * 86400)))):
        live = make(tmp_path / "live" / tool, DAYS[:2])
        db = next(live.glob("*.db"))
        conn = sqlite3.connect(str(db))
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute(sql, args)
        conn.commit()
        copy = tmp_path / "copy" / tool                   # copied while the tool is open
        copy.mkdir(parents=True)
        for f in live.iterdir():
            if not f.name.endswith("-shm"):
                (copy / f.name).write_bytes(f.read_bytes())
        conn.close()
        assert (copy / f"{db.name}-wal").stat().st_size > 0
        seeds._read_only(copy)
        names = sorted(p.name for p in copy.iterdir())
        assert seeds.span_of(tool, copy)["last_day"] == DAYS[2], tool
        assert sorted(p.name for p in copy.iterdir()) == names


# --------------------------------------------------------------------------- #
# chain
# --------------------------------------------------------------------------- #


def _verdicts(ws, run_detect=None, days=DAYS):
    for d in days:
        vd.run_verdict(ws, d, run_detect=run_detect or fake_run_detect())


def test_chain_copies_a_days_state_after_and_its_digests_match(ws):
    _verdicts(ws)
    rec = seeds.make_seed(ws, "main", "chain", through=DAYS[1])
    assert rec["seed_id"] == f"{DAYS[1]}-chain"
    line = vd.verdict_for(ws, DAYS[1])
    assert rec["digests"] == line["state_after"]["main"]
    assert rec["checks"]["unchanged"] == "pass" and rec["code"] == line["code"]
    folder = seeds.seed_folder(ws, "main", rec["seed_id"])
    assert (folder / "rule_pack" / "history.txt").read_text() == " ".join(DAYS[:2])
    assert json.loads((folder / "seed.json").read_text()) == rec
    assert seeds.verify(ws, "main", rec["seed_id"])[1]["unchanged"] == "pass"


def test_chain_refuses_a_day_with_no_verdict_of_record(ws):
    with pytest.raises(seeds.SeedError, match="no verdict of record"):
        seeds.make_seed(ws, "main", "chain", through=DAYS[0])


def test_a_chain_whose_state_after_changed_since_its_verdict_is_not_written(ws):
    _verdicts(ws)
    (ws / "snapshots" / DAYS[1] / "state-after" / "main" / "headroom" / "history.txt") \
        .write_text("edited")
    with pytest.raises(seeds.SeedError, match="unchanged: headroom differs"):
        seeds.make_seed(ws, "main", "chain", through=DAYS[1])
    assert seeds.seed_ids(ws, "main") == ["2026-11-13-empty"]        # the chain's own start


def test_seed_folders_are_read_only_once_written(ws):
    _verdicts(ws)
    rec = seeds.make_seed(ws, "main", "chain", through=DAYS[2])
    folder = seeds.seed_folder(ws, "main", rec["seed_id"])
    for p in [folder, *folder.rglob("*")]:
        mode = stat.S_IMODE(p.stat().st_mode)
        assert mode == (0o500 if p.is_dir() else 0o400), (p, oct(mode))
    with pytest.raises(PermissionError):
        (folder / "headroom" / "history.txt").write_text("x")


# --------------------------------------------------------------------------- #
# capture: the plan, IDs, kinds
# --------------------------------------------------------------------------- #


def _args(ws, **kw):
    base = dict(workspace=str(ws), pool="main", kind="empty", through=None, start=None,
                parent=None, folder=None, note=None, confirm=False)
    base.update(kw)
    return argparse.Namespace(**base)


def test_capture_without_confirm_writes_nothing(ws):
    _verdicts(ws)
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    for kind, extra in (("chain", {"through": DAYS[2]}), ("rebuild", {"through": DAYS[2]}),
                        ("empty", {})):
        out, calls = [], []
        rc = seeds._cmd_capture(_args(ws, kind=kind, **extra), out=out.append,
                                run_detect=fake_run_detect(calls))
        assert rc == 2 and calls == [], (kind, out)
        assert "Re-run with --confirm to do it." in out
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before
    out = []
    seeds._cmd_capture(_args(ws, kind="rebuild", through=DAYS[2]), out=out.append)
    assert any(f"Days: {', '.join(DAYS)}." in l for l in out)


def test_capture_with_confirm_writes_and_an_existing_id_gets_2_then_3(ws):
    _verdicts(ws)
    ids = []
    for _ in range(3):
        out = []
        assert seeds._cmd_capture(_args(ws, kind="chain", through=DAYS[2], confirm=True,
                                        note="why"), out=out.append) == 0, out
        ids.append(out[0].split()[1])
    assert ids == [f"main/{DAYS[2]}-chain", f"main/{DAYS[2]}-chain-2", f"main/{DAYS[2]}-chain-3"]
    first = seeds.read_record(ws, "main", f"{DAYS[2]}-chain")
    assert first["seed_id"] == f"{DAYS[2]}-chain" and first["note"] == "why"


def test_an_empty_seed_writes_only_its_record(ws):
    rec = seeds.make_seed(ws, "main", "empty", through=DAYS[0])
    folder = seeds.seed_folder(ws, "main", rec["seed_id"])
    assert sorted(p.name for p in folder.iterdir()) == ["seed.json"]
    assert rec["digests"] == {} and set(rec["checks"].values()) == {"pass"}


def test_an_empty_seed_without_through_ends_at_the_newest_verdict(ws):
    _verdicts(ws, days=DAYS[:2])
    assert seeds.make_seed(ws, "main", "empty")["through_day"] == DAYS[1]


def test_an_undeclared_pool_is_refused(ws):
    with pytest.raises(seeds.SeedError, match="not declared"):
        seeds.make_seed(ws, "other", "empty", through=DAYS[0])


# --------------------------------------------------------------------------- #
# rebuild
# --------------------------------------------------------------------------- #


def test_rebuild_gives_the_same_state_as_the_verdicts_of_record(ws):
    _verdicts(ws)
    real = {p: p.read_bytes() for p in (ws / "tool-state").rglob("*") if p.is_file()}
    snaps = {p: p.read_bytes() for p in (ws / "snapshots").rglob("*") if p.is_file()}
    calls = []
    rec = seeds.make_seed(ws, "main", "rebuild", through=DAYS[2],
                          run_detect=fake_run_detect(calls))
    assert calls == DAYS
    assert rec["made_from"] == {"start": DAYS[0], "parent": None, "days": DAYS}
    # The fake detectors' state holds no clock, so the trees match byte for byte.
    assert rec["digests"] == vd.verdict_for(ws, DAYS[2])["state_after"]["main"]
    assert rec["replies_not_recorded"] == {}
    # The real state and the snapshots were not touched (only the seed was added).
    assert {p: p.read_bytes() for p in (ws / "snapshots").rglob("*") if p.is_file()} == snaps
    new = seeds.seed_folder(ws, "main", rec["seed_id"])
    now = {p: p.read_bytes() for p in (ws / "tool-state").rglob("*") if p.is_file()
           and new not in p.parents}
    assert now == real


def test_rebuild_from_a_parent_seed_replays_only_the_days_after_it(ws):
    _verdicts(ws)
    parent = seeds.make_seed(ws, "main", "chain", through=DAYS[0])
    calls = []
    rec = seeds.make_seed(ws, "main", "rebuild", through=DAYS[2], parent=parent["seed_id"],
                          run_detect=fake_run_detect(calls))
    assert calls == DAYS[1:] and rec["made_from"]["parent"] == parent["seed_id"]
    assert rec["digests"] == vd.verdict_for(ws, DAYS[2])["state_after"]["main"]
    with pytest.raises(seeds.SeedError, match="twice"):
        seeds.make_seed(ws, "main", "rebuild", through=DAYS[2], start=DAYS[0],
                        parent=parent["seed_id"], run_detect=fake_run_detect())


def test_rebuild_uses_each_days_saved_cluster_yaml(ws):
    _verdicts(ws)
    seen = []
    inner = fake_run_detect()

    def run(**kw):
        seen.append(kw.get("cluster_path"))
        return inner(**kw)
    seeds.make_seed(ws, "main", "rebuild", through=DAYS[1], run_detect=run)
    assert seen == [ws.resolve() / "snapshots" / d / "verdict" / "config" / "cluster.yaml"
                    for d in DAYS[:2]]


def test_a_day_with_replies_not_recorded_is_listed_and_the_rebuild_still_ends(ws):
    missing = {DAYS[1]: 2}

    def run(**kw):
        return fake_run_detect(missing=missing.get(Path(kw["snapshot"]).name, 0))(**kw)
    rec = seeds.make_seed(ws, "main", "rebuild", through=DAYS[2], run_detect=run)
    assert rec["replies_not_recorded"] == {DAYS[1]: 2}
    assert rec["checks"]["good_data"].startswith("warn:")
    assert f"replies not recorded on {DAYS[1]} (2)" in rec["checks"]["good_data"]
    assert seeds.read_record(ws, "main", rec["seed_id"]) is not None


def test_rebuild_start_defaults_to_the_pools_oldest_saved_day(ws):
    calls = []
    seeds.make_seed(ws, "main", "rebuild", through=DAYS[1], run_detect=fake_run_detect(calls))
    assert calls == DAYS[:2]


# --------------------------------------------------------------------------- #
# The five checks
# --------------------------------------------------------------------------- #


def test_import_of_a_clean_state_passes_every_check(ws, tmp_path):
    src = state_folder(tmp_path / "src", cost_hash=_today_cost(ws))
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    checks = dict(rec["checks"])
    assert checks.pop("same_definitions").startswith("warn: the code that made it is not known")
    assert set(checks.values()) == {"pass"}, checks
    assert rec["span"]["headroom"]["first_day"] == DAYS[0]
    # The source is left as it was, and the copy is the seed's own.
    assert (src / "headroom" / "pool.json").is_file()
    assert stat.S_IMODE((src / "headroom" / "pool.json").stat().st_mode) != 0o400


def test_another_pools_marker_fails_and_nothing_is_written(ws, tmp_path):
    for tool in code.TOOLS:
        src = tmp_path / tool
        state_folder(src)
        shutil.rmtree(src / tool)
        {"headroom": headroom_state, "peer_group": peer_state,
         "rule_pack": rules_state}[tool](src / tool, DAYS, pool="other")
        with pytest.raises(seeds.SeedError, match=f"same_pool: {tool} holds pool other's"):
            seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    assert seeds.seed_ids(ws, "main") == []
    assert [p.name for p in (ws / "tool-state" / "_seeds" / "main").iterdir()] == []


def test_a_window_after_the_through_day_fails(ws, tmp_path):
    src = state_folder(tmp_path / "src")
    with pytest.raises(seeds.SeedError, match=f"after {DAYS[1]}"):
        seeds.make_seed(ws, "main", "import", through=DAYS[1], folder=src)
    assert seeds.seed_ids(ws, "main") == []


def test_a_hole_before_the_through_day_warns(ws, tmp_path):
    src = state_folder(tmp_path / "src", days=DAYS[:2])
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    ends = rec["checks"]["ends_at_through_day"]
    assert ends.startswith("warn:") and "1 window(s) before" in ends and "a hole" in ends


def test_gaps_contaminated_windows_and_thin_coverage_warn_in_good_data(ws, tmp_path):
    src = tmp_path / "src"
    headroom_state(src / "headroom", ["2026-11-01", DAYS[2]], gaps=["2026-11-02"],
                   contaminated=[DAYS[1]])
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    good = rec["checks"]["good_data"]
    assert good.startswith("warn:")
    assert "headroom: 1 gap window(s)" in good
    assert "headroom: 1 contaminated window(s)" in good
    assert "headroom: 1 of its last 7 windows have data (fewer than 3)" in good


def test_a_changed_file_fails_verify(ws, tmp_path):
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[2],
                          folder=state_folder(tmp_path / "src"))
    f = seeds.seed_folder(ws, "main", rec["seed_id"]) / "rule_pack" / "history" / "runs.jsonl"
    f.parent.chmod(0o700)
    f.chmod(0o600)
    f.write_text(f.read_text() + "\n")
    _, checks = seeds.verify(ws, "main", rec["seed_id"])
    assert checks["unchanged"] == "fail: rule_pack differs from its digest"
    out = []
    rc = seeds._cmd_verify(argparse.Namespace(workspace=str(ws), seed=rec["seed_id"],
                                              pool=None), out=out.append)
    assert rc == 1 and any("unchanged: fail" in l for l in out)


def test_a_code_change_warns_and_never_fails(ws, monkeypatch):
    _verdicts(ws)
    rec = seeds.make_seed(ws, "main", "chain", through=DAYS[2])
    assert rec["checks"]["same_definitions"] == "pass"
    real = code.code_versions
    monkeypatch.setattr(code, "code_versions",
                        lambda *a, **k: {**real(*a, **k), "tree_digest": "f" * 64})
    _, checks = seeds.verify(ws, "main", rec["seed_id"])
    assert checks["same_definitions"].startswith("warn: it was made by other code")
    assert not seeds.failed(checks)


def test_a_headroom_baseline_from_another_cost_model_warns_and_names_the_entry(ws, tmp_path):
    src = state_folder(tmp_path / "src", cost_hash="an-older-cost-model")
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    same = rec["checks"]["same_definitions"]
    assert "another cost model than today's: HL-001-prefix-placement" in same


# --------------------------------------------------------------------------- #
# list, show
# --------------------------------------------------------------------------- #


def test_list_and_show(ws, tmp_path):
    _verdicts(ws)
    rec = seeds.make_seed(ws, "main", "chain", through=DAYS[2], note="a test")
    out = []
    assert seeds._cmd_list(argparse.Namespace(workspace=str(ws), pool=None),
                           out=out.append) == 0
    text = "\n".join(out)
    assert f"main/{rec['seed_id']}: chain, through {DAYS[2]}" in text
    assert f"main/2026-11-13-empty: empty" in text and f"started the chain on {DAYS[0]}" in text
    assert f"main: chain started {DAYS[0]} from seed 2026-11-13-empty." in text
    out = []
    seeds._cmd_show(argparse.Namespace(workspace=str(ws), seed=f"main/{rec['seed_id']}",
                                       pool=None), out=out.append)
    assert json.loads(out[0])["note"] == "a test"


def test_list_says_a_pool_with_state_has_no_recorded_start(ws):
    (ws / "tool-state" / "main" / "rule_pack").mkdir(parents=True)
    out = []
    seeds._cmd_list(argparse.Namespace(workspace=str(ws), pool="main"), out=out.append)
    assert out == ["main: has state, and no recorded start."]


# --------------------------------------------------------------------------- #
# use, and the chain that starts from a seed
# --------------------------------------------------------------------------- #


def _two_pools(ws):
    doc = json.loads((ws / "cluster.yaml").read_text())
    doc["pools"].append({"id": "extra", "namespace": "extra-serving",
                         "server_label": {"name": "llm_d_ai_guide", "value": "extra-prod"},
                         "expected_servers": 2})
    doc["epps"].append({"name": "extra-epp-v1", "pool": "extra", "role": "active"})
    fk.write_cluster(ws / "cluster.yaml", doc)


def two_pool_fake(calls=None):
    """Like fake_run_detect, for every pool in the cluster.yaml it is given:
    each tool's output depends on the pool's state before it."""
    import yaml as _yaml

    def run(*, workspace, snapshot, run_kind, state_root=None, out_root=None,
            cluster_path=None, pools=None, **kw):
        workspace = Path(workspace)
        doc = _yaml.safe_load(Path(cluster_path or workspace / "cluster.yaml").read_text())
        day = Path(snapshot).name
        if calls is not None:
            calls.append(day)
        st = Path(state_root or workspace / "tool-state")
        out = Path(out_root or workspace / "runs" / "detect" / run_kind)
        res = {}
        for pid in [p["id"] for p in doc["pools"] if not pools or p["id"] in pools]:
            for tool in code.TOOLS:
                h = st / pid / tool / "history.txt"
                h.parent.mkdir(parents=True, exist_ok=True)
                seen = h.read_text().split() if h.is_file() else []
                h.write_text(" ".join(seen + [day]))
                o = out / pid / tool / day / "out.json"
                files.atomic_write_json(o, {"days_before": seen})
                res.setdefault(pid, {"detectors": {}})["detectors"][tool] = {
                    "outcome": "output", "exit_code": 0, "traffic_status": "ok",
                    "out": str(out / pid / tool), "output": str(o)}
        s = files.atomic_write_json(out / f"summary-{day}.json", {"pools": res})
        return {"pools": res}, s
    return run


def test_seed_use_refuses_a_pool_that_has_state(ws, tmp_path):
    _verdicts(ws)
    rec = seeds.make_seed(ws, "main", "chain", through=DAYS[1])
    with pytest.raises(seeds.SeedError, match="already holds state"):
        seeds.use(ws, "main", rec["seed_id"])
    out = []
    rc = seeds._cmd_use(argparse.Namespace(workspace=str(ws), seed=rec["seed_id"], pool="main",
                                           confirm=True), out=out.append)
    assert rc == 1 and "already holds state" in out[0]


def test_seed_use_without_confirm_writes_nothing(ws, tmp_path):
    rec = seeds.make_seed(ws, "main", "import", through="2026-11-13",
                          folder=state_folder(tmp_path / "src", days=["2026-11-13"]))
    out = []
    rc = seeds._cmd_use(argparse.Namespace(workspace=str(ws), seed=rec["seed_id"], pool="main",
                                           confirm=False), out=out.append)
    assert rc == 2, out
    assert not (ws / "tool-state" / "main").exists() and vd.seed_info(ws) is None
    rc = seeds._cmd_use(argparse.Namespace(workspace=str(ws), seed=rec["seed_id"], pool="main",
                                           confirm=True), out=out.append)
    assert rc == 0 and (ws / "tool-state" / "main" / "headroom" / "pool.json").is_file()
    line = vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    assert line["state_before"] == {"seeds": {"main": rec["seed_id"]}}


def test_seed_use_refuses_a_seed_that_overlaps_the_next_verdict(ws, tmp_path):
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[0],
                          folder=state_folder(tmp_path / "src", days=DAYS[:1]))
    with pytest.raises(seeds.SeedError, match="measured twice"):
        seeds.use(ws, "main", rec["seed_id"])
    assert not (ws / "tool-state" / "main").exists()


def test_a_new_pool_starts_from_a_used_seed_and_its_first_day_reproduces(ws, tmp_path):
    run = two_pool_fake()
    _verdicts(ws, run_detect=run, days=DAYS[:2])               # main only, so far
    _two_pools(ws)
    src = tmp_path / "src" / "headroom"
    src.mkdir(parents=True)
    (src / "history.txt").write_text("2026-11-10 2026-11-15")
    rec = seeds.make_seed(ws, "extra", "import", through=DAYS[1], folder=src.parent)
    seeds.use(ws, "extra", rec["seed_id"])
    copied = ws / "tool-state" / "extra" / "headroom" / "history.txt"
    assert copied.read_text() == "2026-11-10 2026-11-15"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600            # writable again
    assert vd.seed_info(ws)["pools"]["extra"] == {"seed_id": rec["seed_id"], "first_day": None}
    with pytest.raises(seeds.SeedError, match="already holds state"):
        seeds.use(ws, "extra", rec["seed_id"])

    line = vd.run_verdict(ws, DAYS[2], run_detect=run)
    assert line["state_before"] == {"snapshot": DAYS[1], "seeds": {"extra": rec["seed_id"]}}
    assert vd.seed_info(ws)["pools"]["extra"] == {"seed_id": rec["seed_id"],
                                                  "first_day": DAYS[2]}
    out = json.loads((ws / "snapshots" / DAYS[2] / "verdict" / "extra" / "headroom"
                      / "out.json").read_text())
    assert out["days_before"] == ["2026-11-10", "2026-11-15"]
    for i, d in enumerate(DAYS):
        assert vd.reproduce(ws, d, tmp_path / f"r{i}", run_detect=run) == [], d
    assert vd.state_before_path(ws, DAYS[2], "extra", "headroom") == \
        seeds.seed_folder(ws.resolve(), "extra", rec["seed_id"]) / "headroom"
    assert vd.state_before_path(ws, DAYS[2], "main", "headroom") == \
        ws.resolve() / "snapshots" / DAYS[1] / "state-after" / "main" / "headroom"
    assert vd.state_before_path(ws, DAYS[2], "extra", "rule_pack") is None


def test_a_pool_added_later_with_no_state_gets_an_empty_seed_at_its_first_verdict(ws, tmp_path):
    run = two_pool_fake()
    _verdicts(ws, run_detect=run, days=DAYS[:2])
    _two_pools(ws)
    line = vd.run_verdict(ws, DAYS[2], run_detect=run)
    assert line["state_before"] == {"snapshot": DAYS[1], "seeds": {"extra": f"{DAYS[1]}-empty"}}
    assert vd.reproduce(ws, DAYS[2], tmp_path / "r", run_detect=run) == []
    assert vd.state_before_path(ws, DAYS[2], "extra", "headroom") is None


def test_a_used_seed_that_changed_stops_reproduce(ws, tmp_path):
    run = two_pool_fake()
    _verdicts(ws, run_detect=run, days=DAYS[:2])
    _two_pools(ws)
    src = tmp_path / "src" / "headroom"
    src.mkdir(parents=True)
    (src / "history.txt").write_text("2026-11-15")
    rec = seeds.make_seed(ws, "extra", "import", through=DAYS[1], folder=src.parent)
    seeds.use(ws, "extra", rec["seed_id"])
    vd.run_verdict(ws, DAYS[2], run_detect=run)
    f = seeds.seed_folder(ws, "extra", rec["seed_id"]) / "headroom" / "history.txt"
    f.parent.chmod(0o700)
    f.chmod(0o600)
    f.write_text("edited")
    with pytest.raises(seeds.SeedError, match="changed since it was made"):
        vd.reproduce(ws, DAYS[2], tmp_path / "r", run_detect=run)


def _old_form(ws):
    """seed.json in the form from before seeds were named: no `pools`."""
    vd.write_seed_info(ws, {"from": str(ws / "old-copy"), "pool": "main",
                            "first_day": DAYS[0], "seeded_at": "2026-11-13T00:00:00Z",
                            "digests": {}})


def test_a_pool_whose_chain_ran_and_whose_state_is_gone_stops_the_verdict(ws, tmp_path):
    _verdicts(ws, days=DAYS[:2])
    _old_form(ws)
    shutil.rmtree(ws / "tool-state" / "main")
    with pytest.raises(vd.VerdictError, match="chain already ran") as exc:
        vd.run_verdict(ws, DAYS[2], run_detect=fake_run_detect())
    assert f"snapshots/{DAYS[1]}/state-after/main/" in str(exc.value)
    assert not (ws / "tool-state" / "_cluster" / vd.RUNNING).exists()
    assert len(vd.ledger(ws)) == 2 and seeds.seed_ids(ws, "main") == ["2026-11-13-empty"]
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[1],
                          folder=state_folder(tmp_path / "src", days=DAYS[:2]))
    with pytest.raises(seeds.SeedError, match="chain already ran"):
        seeds.use(ws, "main", rec["seed_id"])
    assert not (ws / "tool-state" / "main").exists()
    # Put back as the message says: the chain goes on, and the day reruns.
    shutil.copytree(ws / "snapshots" / DAYS[1] / "state-after" / "main", ws / "tool-state" / "main")
    line = vd.run_verdict(ws, DAYS[2], run_detect=fake_run_detect())
    assert line["state_before"] == {"snapshot": DAYS[1]}
    assert vd.reproduce(ws, DAYS[2], tmp_path / "r", run_detect=fake_run_detect()) == []


def test_reproduce_skips_a_pool_that_was_still_onboarding(ws, tmp_path):
    """No detector ran for `extra` (onboarding): its outcomes are empty and
    the verdict wrote no output for it. A rerun that runs it now (it is
    watched today) still compares only `main`."""
    _two_pools(ws)
    full = two_pool_fake()

    def onboarding(**kw):
        summary, spath = full(pools=["main"], **kw)
        summary["pools"]["extra"] = {"detectors": {}}
        return summary, spath

    _verdicts(ws, run_detect=onboarding)
    assert all(l["outcomes"]["extra"] == {} for l in vd.ledger(ws))
    assert vd.last_ran(ws, "extra") is None and vd.last_ran(ws, "main") == DAYS[2]
    for i, d in enumerate(DAYS):
        assert vd.reproduce(ws, d, tmp_path / f"r{i}", run_detect=full) == [], d
        assert (tmp_path / f"r{i}" / "runs" / "detect" / "snapshot" / "extra").is_dir()


def test_an_interrupted_seed_use_stops_the_verdict_until_it_is_run_again(ws, tmp_path,
                                                                          monkeypatch):
    rec = seeds.make_seed(ws, "main", "import", through="2026-11-13",
                          folder=state_folder(tmp_path / "src", days=["2026-11-13"]))
    sid = rec["seed_id"]
    # The record is written before the copy; a copy that fails puts it back.
    seen = []

    def failing_copy(*a, **kw):
        seen.append(vd.seed_info(ws))
        raise OSError("disk full")

    monkeypatch.setattr(seeds, "copy_into", failing_copy)
    with pytest.raises(OSError):
        seeds.use(ws, "main", sid)
    assert seen == [{"pools": {"main": {"seed_id": sid, "first_day": None}}}]
    assert vd.seed_info(ws) is None and not (ws / "tool-state" / "main").exists()
    monkeypatch.undo()
    # A use killed part way: the record waits, and the state is not there.
    vd.write_seed_info(ws, {"pools": {"main": {"seed_id": sid, "first_day": None}}})
    with pytest.raises(vd.VerdictError, match="not copied in full") as exc:
        vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    assert f"ascender snapshot seed use --pool main {sid} --confirm" in str(exc.value)
    assert vd.ledger(ws) == []
    seeds.use(ws, "main", sid)
    line = vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    assert line["state_before"] == {"seeds": {"main": sid}}


def test_staging_folders_left_by_a_cut_off_capture_or_use_are_cleared(ws, tmp_path):
    root = seeds.seeds_root(ws) / "main"
    left = root / ".capture-old"
    (left / "headroom").mkdir(parents=True)
    (left / "headroom" / "x").write_text("x")
    seeds._read_only(left)
    other = tmp_path / "keep" / ".capture-old"          # outside the workspace: not touched
    other.mkdir(parents=True)
    rec = seeds.make_seed(ws, "main", "empty", through="2026-11-13")
    assert not left.exists() and other.is_dir()
    assert [p.name for p in root.iterdir()] == [rec["seed_id"]]
    stale = ws / "tool-state" / ".main.old"
    (stale / "state").mkdir(parents=True)
    neighbour = ws / "tool-state" / ".main-2.old"       # another pool's: left alone
    neighbour.mkdir()
    seeds.use(ws, "main", rec["seed_id"])
    assert not stale.exists() and neighbour.is_dir()


def test_seed_names_are_held_to_the_pool_id_rule(ws):
    _verdicts(ws, days=DAYS[:1])                         # tool-state/_cluster/seed.json
    for name, pool in (("../_cluster", None), ("_cluster", ".."), ("main/..", None)):
        with pytest.raises(seeds.SeedError, match="is not a"):
            seeds.find(ws, name, pool)
        out = []
        rc = seeds._cmd_verify(argparse.Namespace(workspace=str(ws), seed=name, pool=pool),
                               out=out.append)
        assert rc == 1 and out[0].startswith("STOPPED:"), out
    out = []
    assert seeds._cmd_list(argparse.Namespace(workspace=str(ws), pool=".."),
                           out=out.append) == 1
    assert out[0].startswith("STOPPED:")


def test_a_broken_record_or_state_says_stopped_not_a_traceback(ws):
    sid = "2026-01-02-import"
    bad = seeds.seed_folder(ws, "main", sid)
    bad.mkdir(parents=True)
    (bad / "seed.json").write_text(json.dumps({"seed_id": sid}))
    with pytest.raises(seeds.SeedError, match="not a seed record"):
        seeds.verify(ws, "main", sid)
    for cmd in (seeds._cmd_show, seeds._cmd_verify):
        out = []
        assert cmd(argparse.Namespace(workspace=str(ws), seed=f"main/{sid}", pool=None),
                   out=out.append) == 1
        assert out[0].startswith("STOPPED:") and "not a seed record" in out[0], out
    (bad / "seed.json").write_text(json.dumps({
        "seed_id": sid, "pool": "main", "kind": "import", "through_day": sid[:10],
        "digests": {}}))
    (bad / "headroom").mkdir()
    (bad / "headroom" / "headroom_state.db").write_bytes(b"not a database, made up")
    out = []
    assert seeds._cmd_verify(argparse.Namespace(workspace=str(ws), seed=f"main/{sid}",
                                                pool=None), out=out.append) == 1
    assert out[0].startswith("STOPPED: the seed's state could not be read"), out


# --------------------------------------------------------------------------- #
# The real detectors: a rebuild gives the verdicts' state
# --------------------------------------------------------------------------- #

#: Columns and keys that hold the wall clock (when a process ran), not data
#: time: verdict.outputs' clock keys, and the state tables' own. Everything
#: else in the tools' state is compared.
CLOCK_COLUMNS = vd._CLOCK_KEYS | {"recorded_at", "updated_at", "superseded_at"}


def _tables(db: Path, scratch: Path) -> dict[str, list]:
    """Every table's rows, from a copy of the database and its -wal file
    (the tools leave one; its rows count)."""
    scratch.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(db, scratch / db.name)
    if Path(f"{db}-wal").is_file():
        shutil.copyfile(f"{db}-wal", scratch / f"{db.name}-wal")
    conn = sqlite3.connect(str(scratch / db.name))
    conn.row_factory = sqlite3.Row
    try:
        out = {}
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
            rows = [_masked({k: r[k] for k in r.keys()})
                    for r in conn.execute(f"SELECT * FROM {name}")]
            out[name] = sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, default=str))
        return out
    finally:
        conn.close()


def _masked(value):
    """Clock keys and clock-shaped strings (a run ID that is its start time)
    masked; a path to the run's output folder (the real one, or the
    rebuild's scratch one) cut to its part under runs/detect/."""
    if isinstance(value, dict):
        return {k: "<clock>" if k in CLOCK_COLUMNS else _masked(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, str):
        if vd._CLOCK_TEXT.fullmatch(value) and "23:59:59" not in value:
            return "<clock>"
        return re.sub(r"^.*?/runs/detect/", "<out>/runs/detect/", value)
    return value


def comparable_state(folder: Path, roots) -> dict[str, object]:
    """A tool's state folder as it matters: each database's tables without
    the clock columns; each JSON file (and JSONL line) with clock keys
    masked; other files as text with the roots masked and clock times
    left out (verdict.outputs' rule)."""
    out = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if not p.is_file() or p.name.endswith(("-wal", "-shm", "-journal")):
            continue
        if p.suffix == ".db":
            with tempfile.TemporaryDirectory(prefix="seed-test-db-") as tmp:
                out[rel] = _tables(p, Path(tmp))
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for r in roots:
            text = text.replace(str(r), "<ws>")
        if p.suffix == ".json":
            out[rel] = _masked(json.loads(text))
        elif p.suffix == ".jsonl":
            out[rel] = [_masked(json.loads(l)) for l in text.splitlines() if l]
        else:
            out[rel] = [l for l in text.splitlines()
                        if not (vd._CLOCK_TEXT.search(l) and "23:59:59" not in l)]
    return out


def _first_diffs(a, b, path=""):
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in _first_diffs(x, y, f"{path}[{i}]")][:5]
    if isinstance(a, dict) and isinstance(b, dict):
        return [d for k in sorted(set(a) | set(b))
                for d in _first_diffs(a.get(k), b.get(k), f"{path}/{k}")][:5]
    return [] if a == b else [f"{path}: {str(a)[:100]} vs {str(b)[:100]}"]


@pytest.fixture(scope="module")
def three_real_days(tmp_path_factory):
    import made_up_cluster as mu
    from ascender.recorder import lists
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("seed-real")
        ws = tmp / "ws"
        first = mu.build(ws, lists.DEFAULT_DETECTORS, tmp / "discover")
        days = [mu.DAY, "2026-11-18", "2026-11-19"]
        for d in days[1:]:
            dst = ws / "snapshots" / d
            shutil.copytree(first, dst)
            moment = timing.moment_for_day(d)
            for name in ("replies/replies.jsonl", "manifest.json"):
                f = dst / name
                f.write_text(f.read_text().replace(mu.MOMENT, moment).replace(mu.DAY, d))
        for d in days:
            line = vd.run_verdict(ws, d)
            assert vd.bad_outcomes(line) == [], (d, vd.bad_outcomes(line))
        yield {"ws": ws, "days": days, "pools": mu.POOLS, "tmp": tmp}
    finally:
        mp.undo()


def test_a_real_rebuild_gives_the_same_state_as_three_verdicts_of_record(three_real_days):
    ws, days = three_real_days["ws"], three_real_days["days"]
    pool = three_real_days["pools"][0]
    rec = seeds.make_seed(ws, pool, "rebuild", through=days[-1])
    assert rec["made_from"]["days"] == days and rec["replies_not_recorded"] == {}
    assert rec["checks"]["same_pool"] == "pass"
    assert rec["checks"]["ends_at_through_day"] == "pass", rec["checks"]
    assert rec["checks"]["unchanged"] == "pass"
    # Three windows for each tool (the made-up replies leave headroom's untrusted:
    # contaminated, which good_data says).
    assert {t: sp["data"] + sp["contaminated"] for t, sp in rec["span"].items()} == \
        {t: 3 for t in code.TOOLS}
    seed = seeds.seed_folder(ws, pool, rec["seed_id"])
    kept = ws / "snapshots" / days[-1] / "state-after" / pool
    roots = [ws.resolve(), three_real_days["tmp"].resolve()]
    assert seeds.tools_in(seed) == list(code.TOOLS)
    for tool in code.TOOLS:
        a, b = comparable_state(kept / tool, roots), comparable_state(seed / tool, roots)
        assert a.keys() == b.keys(), tool
        for rel in a:
            assert a[rel] == b[rel], (tool, rel, _first_diffs(a[rel], b[rel]))
    tables = comparable_state(seed / "headroom", roots)["headroom_state.db"]
    assert tables["measurement"] and tables["entry_state"]          # not an empty compare
    # And a chain seed of the same day passes the same checks.
    chain = seeds.make_seed(ws, pool, "chain", through=days[-1])
    assert chain["span"] == rec["span"]
