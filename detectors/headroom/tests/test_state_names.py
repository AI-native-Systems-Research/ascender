"""The move from the old file names (ledger.db, ledger.json) to the new ones.

state_names on its own: what moves, in what order, what is refused, and
that a stop part way loses nothing. The command-line side is in
test_old_names.py.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from detectors.headroom import state_names as sn


def _old_state(folder: Path, *, wal: bool = False) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / sn.RUNS).mkdir(exist_ok=True)
    con = sqlite3.connect(folder / sn.OLD_DB)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()
    (folder / sn.RUNS / "ledger-W24-20261114.json").write_text('{"day": 14}')
    (folder / sn.RUNS / "ledger-W24-20261115.json").write_text('{"day": 15}')
    (folder / "pool.json").write_text("{}")
    return folder


def _files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _rows(db: Path) -> list:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT x FROM t ORDER BY x").fetchall()
    finally:
        con.close()


def test_every_old_name_moves_and_nothing_in_the_files_changes(tmp_path):
    state = _old_state(tmp_path / "s")
    before = _files(state)
    moved = sn.move_old_names(state)
    assert moved == ["runs/ledger-W24-20261114.json", "runs/ledger-W24-20261115.json",
                     "ledger.db"]
    after = _files(state)
    renamed = {"ledger.db": "headroom_state.db",
               "runs/ledger-W24-20261114.json": "runs/opportunities-W24-20261114.json",
               "runs/ledger-W24-20261115.json": "runs/opportunities-W24-20261115.json"}
    assert after == {renamed.get(k, k): v for k, v in before.items()}
    assert _rows(state / sn.DB) == [(1,)]


def test_running_it_twice_does_nothing_the_second_time(tmp_path):
    state = _old_state(tmp_path / "s")
    sn.move_old_names(state)
    once = _files(state)
    assert sn.move_old_names(state) == []
    assert _files(state) == once


def test_a_new_state_folder_and_a_missing_one_need_nothing(tmp_path):
    assert sn.move_old_names(tmp_path / "missing") == []
    (tmp_path / "new").mkdir()
    assert sn.move_old_names(tmp_path / "new") == []
    assert sn.db_path(tmp_path / "new") == tmp_path / "new" / sn.DB


def test_rows_still_in_the_wal_file_move_with_the_database(tmp_path):
    """The database's -wal file can hold rows not yet merged into it. They
    must move with it, or the rows are lost."""
    live = tmp_path / "live"
    live.mkdir()
    con = sqlite3.connect(live / "x.db")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE t (x INTEGER)")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.executemany("INSERT INTO t VALUES (?)", [(1,), (2,), (3,)])
    con.commit()
    state = tmp_path / "s"
    state.mkdir()
    # A copy taken while the database is open: the rows are only in -wal.
    (state / sn.OLD_DB).write_bytes((live / "x.db").read_bytes())
    (state / (sn.OLD_DB + "-wal")).write_bytes((live / "x.db-wal").read_bytes())
    con.close()
    assert (state / (sn.OLD_DB + "-wal")).stat().st_size > 0
    sn.move_old_names(state)
    assert sorted(p.name for p in state.iterdir()) == [sn.DB, sn.DB + "-wal"]
    assert _rows(state / sn.DB) == [(1,), (2,), (3,)]


def test_both_database_names_as_different_files_are_refused_and_nothing_moves(tmp_path):
    state = _old_state(tmp_path / "s")
    (state / sn.DB).write_bytes(b"another database")
    before = _files(state)
    with pytest.raises(sn.NameClash, match="ledger.db.*headroom_state.db"):
        sn.move_old_names(state)
    with pytest.raises(sn.NameClash):
        sn.db_path(state)
    assert _files(state) == before          # not even the runs/ files moved


def test_both_names_of_one_window_are_refused_before_anything_moves(tmp_path):
    state = _old_state(tmp_path / "s")
    (state / sn.RUNS / "opportunities-W24-20261115.json").write_text('{"day": "other"}')
    before = _files(state)
    with pytest.raises(sn.NameClash, match="W24-20261115"):
        sn.move_old_names(state)
    with pytest.raises(sn.NameClash):
        sn.run_file(state, "W24-20261115")
    assert _files(state) == before
    assert sn.run_file(state, "W24-20261114").name == "ledger-W24-20261114.json"


def test_a_stop_between_link_and_unlink_is_finished_on_the_next_call(tmp_path):
    state = _old_state(tmp_path / "s")
    os.link(state / sn.OLD_DB, state / sn.DB)         # as if stopped right there
    with pytest.raises(sn.NameClash, match="not finished"):
        sn.db_path(state)                             # a reader changes nothing
    assert (state / sn.OLD_DB).exists()
    sn.move_old_names(state)
    assert not (state / sn.OLD_DB).exists()
    assert _rows(state / sn.DB) == [(1,)]


def test_a_stop_after_the_sidecars_moved_is_finished_on_the_next_call(tmp_path):
    state = _old_state(tmp_path / "s")
    (state / (sn.OLD_DB + "-shm")).write_bytes(b"shm")
    os.rename(state / (sn.OLD_DB + "-shm"), state / (sn.DB + "-shm"))
    with pytest.raises(sn.NameClash, match="not finished"):
        sn.db_path(state)
    sn.move_old_names(state)
    assert sorted(p.name for p in state.iterdir() if p.is_file()) == [
        sn.DB, sn.DB + "-shm", "pool.json"]


def test_an_old_wal_file_with_no_old_database_is_never_put_beside_the_new_one(tmp_path):
    state = tmp_path / "s"
    state.mkdir()
    sqlite3.connect(state / sn.DB).close()
    (state / (sn.OLD_DB + "-wal")).write_bytes(b"from some other database")
    before = _files(state)
    with pytest.raises(sn.NameClash, match="belong to no database"):
        sn.move_old_names(state)
    assert _files(state) == before


def test_a_reader_uses_the_old_name_when_only_it_is_there(tmp_path):
    state = _old_state(tmp_path / "s")
    before = _files(state)
    assert sn.db_path(state) == state / sn.OLD_DB
    assert sn.run_file(state, "W24-20261114") == state / sn.RUNS / "ledger-W24-20261114.json"
    assert sn.run_file(state, "W24-20261199").name == "opportunities-W24-20261199.json"
    assert _files(state) == before


def test_an_output_folder_is_read_under_either_name_and_never_both(tmp_path):
    day = tmp_path / "2026-11-14"
    day.mkdir()
    assert sn.output_file(day) == day / sn.OUTPUT        # nothing there yet
    (day / sn.OLD_OUTPUT).write_text("{}")
    assert sn.output_file(day) == day / sn.OLD_OUTPUT    # written before the rename
    (day / sn.OUTPUT).write_text('{"new": 1}')
    with pytest.raises(sn.NameClash):
        sn.output_file(day)
    (day / sn.OLD_OUTPUT).unlink()
    assert sn.output_file(day) == day / sn.OUTPUT


def test_the_names_module_loads_nothing_of_the_tool():
    """Ascender's own code reads these names, so they must not pull in the
    tool (and status must never reach an opportunity model)."""
    import ast
    tree = ast.parse(Path(sn.__file__).read_text(encoding="utf-8"))
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert mods == {"__future__", "os", "pathlib", "typing", "detectors.headroom.errors"}
