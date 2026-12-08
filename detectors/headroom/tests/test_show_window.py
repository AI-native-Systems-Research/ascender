"""`show` works without --window-hours (decision Q33).

A stored window is named by its ID, which already holds its length, so
`show <window id>` needs no window length and no cluster file. With no ID,
`show` prints the newest window with data: of the length given (by
--window-hours, or by the pool's cost model with --cluster), else of any
length. Only --current-window-id needs a length, and says so plainly.
No network, made-up files.
"""
from __future__ import annotations

import json
from pathlib import Path

from detectors.headroom import state_names as sn

from .conftest import CLUSTER_FILE
from .test_contract import AT, _contract, _main, _new_state, live  # noqa: F401

WID = "W24-20261112"


def _one_day(tmp_path: Path) -> Path:
    """One run, and its output stored in the state as `show` reads it."""
    state = _new_state(tmp_path / "state")
    assert _main(*_contract(state, tmp_path / "o1", "--at", AT)) == 0
    stored = sn.run_file(state, WID)
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_text((tmp_path / "o1" / "2026-11-12" / sn.OUTPUT).read_text())
    return state


def test_show_a_window_by_id_needs_no_window_hours(live, tmp_path, capsys):
    state = _one_day(tmp_path)
    capsys.readouterr()
    assert _main("--state", state, "show", WID) == 0
    assert json.loads(capsys.readouterr().out)["window"]["window_id"] == WID
    assert _main("--state", state, "show", WID, "--report") == 0
    assert sn.TITLE in capsys.readouterr().out


def test_show_with_no_id_prints_the_newest_window(live, tmp_path, capsys):
    state = _one_day(tmp_path)
    capsys.readouterr()
    assert _main("--state", state, "show") == 0
    assert json.loads(capsys.readouterr().out)["window"]["window_id"] == WID
    # the same with the length given, either way
    assert _main("--state", state, "--window-hours", "24", "show") == 0
    assert json.loads(capsys.readouterr().out)["window"]["window_id"] == WID
    assert _main("--state", state, "show", "--cluster", CLUSTER_FILE) == 0
    assert json.loads(capsys.readouterr().out)["window"]["window_id"] == WID


def test_the_current_window_id_needs_a_length_and_says_so(live, tmp_path, capsys):
    state = _one_day(tmp_path)
    capsys.readouterr()
    assert _main("--state", state, "show", "--current-window-id") != 0
    err = capsys.readouterr().err
    assert "--window-hours" in err and "--cluster" in err
    assert _main("--state", state, "--window-hours", "24", "show",
                 "--current-window-id") == 0
    assert capsys.readouterr().out.strip().startswith("W24-")
