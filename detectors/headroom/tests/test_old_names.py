"""Old saved state keeps working after the rename (plan, Gap 6).

A state folder written before the rename holds ledger.db and
runs/ledger-<window>.json. A run (or init-state) moves them to their new
names and keeps every row; a command that only reads moves nothing; both
names at once are refused and nothing changes. No network, made-up files.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from detectors.headroom import state_names as sn

from .conftest import CLUSTER_FILE
from .test_contract import AT, _contract, _main, _make_snapshot, _new_state, _whatif, live  # noqa: F401


def _to_old_names(state: Path) -> Path:
    """A state folder as the code before the rename left it."""
    for suffix in ("", "-wal", "-shm"):
        if (state / (sn.DB + suffix)).exists():
            os.rename(state / (sn.DB + suffix), state / (sn.OLD_DB + suffix))
    (state / sn.RUNS).mkdir(exist_ok=True)
    (state / sn.RUNS / "ledger-W24-20261111.json").write_text('{"kept": true}')
    return state


def _old_state_with_one_day(tmp_path: Path, name: str = "state") -> Path:
    state = _new_state(tmp_path / name)
    assert _main(*_contract(state, tmp_path / f"{name}-o1", "--at", AT)) == 0
    return _to_old_names(state)


def _files(folder: Path) -> dict[str, bytes]:
    """Names and bytes. SQLite's -shm is its working file; any reader may
    touch it."""
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file() and not p.name.endswith("-shm")}


def _old_names_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.name.startswith(sn.OLD_DB) or p.name.startswith(sn.OLD_RUN_PREFIX))


def test_a_run_moves_an_old_state_and_keeps_its_history(live, tmp_path, capsys):
    state = _old_state_with_one_day(tmp_path)
    capsys.readouterr()
    assert _main(*_contract(state, tmp_path / "o2", "--at", AT)) == 0
    assert "to their new names" in capsys.readouterr().err
    assert _old_names_in(state) == []
    assert (state / sn.DB).is_file()
    assert (state / sn.RUNS / "opportunities-W24-20261111.json").read_text() == '{"kept": true}'
    doc = json.loads((tmp_path / "o2" / "2026-11-12" / sn.OUTPUT).read_text())
    assert doc["window"]["runs_in_this_window"] == 2     # the first run's row was kept


def test_init_state_moves_an_old_state_and_is_safe_to_run_twice(live, tmp_path):
    state = _old_state_with_one_day(tmp_path)
    assert _main("--state", state, "init-state") == 0
    once = _files(state)
    assert _old_names_in(state) == [] and sn.DB in once
    assert _main("--state", state, "init-state") == 0
    assert _files(state) == once


def test_a_whatif_on_an_old_state_reads_it_and_moves_nothing(live, tmp_path):
    snap = _make_snapshot(live, tmp_path)
    state = _old_state_with_one_day(tmp_path, "old")
    before = _files(state)
    assert _whatif(state, tmp_path / "o2", snap) == 0
    assert _files(state) == before
    doc = json.loads((tmp_path / "o2" / "2026-11-12" / "whatif" / sn.OUTPUT).read_text())
    assert doc["window"]["runs_in_this_window"] == 2     # it read the old database


def test_status_and_show_read_an_old_state_and_move_nothing(live, tmp_path, capsys):
    state = _old_state_with_one_day(tmp_path)
    (state / sn.RUNS / "ledger-W24-20261112.json").write_text(
        (tmp_path / "state-o1" / "2026-11-12" / sn.OUTPUT).read_text())
    before = _files(state)
    capsys.readouterr()
    code = _main("--state", state, "status", "--offline", "--cluster", CLUSTER_FILE)
    out = capsys.readouterr().out
    assert code != 5, out
    assert f"{sn.TITLE} — status" in out
    assert _main("--state", state, "--window-hours", "24", "show", "W24-20261112") == 0
    assert json.loads(capsys.readouterr().out)["window"]["window_id"] == "W24-20261112"
    assert _files(state) == before


def test_both_names_at_once_are_refused_and_nothing_changes(live, tmp_path, capsys):
    state = _old_state_with_one_day(tmp_path)
    _new_state(tmp_path / "other")
    os.link(tmp_path / "other" / sn.DB, state / sn.DB)   # a second, different database
    before = _files(state)
    capsys.readouterr()
    assert _main(*_contract(state, tmp_path / "o2", "--at", AT)) == 5
    err = capsys.readouterr().err
    assert sn.OLD_DB in err and sn.DB in err and "Nothing was picked" in err
    assert _main("--state", state, "init-state") == 5
    assert _files(state) == before
    assert not (tmp_path / "o2").exists()


def test_a_rerun_of_a_day_replaces_its_output_under_the_old_name(live, tmp_path):
    """--out DIR/<day>/ written before the rename holds ledger.json. A rerun
    of that day replaces it, as a rerun always did, so the day folder never
    holds two outputs."""
    transport, state = live
    out = tmp_path / "out"
    assert _main(*_contract(state, out, "--at", AT)) == 0
    day = out / "2026-11-12"
    os.rename(day / sn.OUTPUT, day / sn.OLD_OUTPUT)
    assert _main(*_contract(state, out, "--at", AT)) == 0
    assert sorted(p.name for p in day.iterdir()) == [sn.OUTPUT, "report.md"]
    assert (day / "report.md").read_text().startswith(f"# {sn.TITLE} — W24-20261112")
