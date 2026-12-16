"""Commands use the workspace in the current folder, and never pick another
one on their own (issue #150).

Made-up folders under tmp_path only. The root conftest sets
$ASCENDER_WORKSPACE for every test; these tests unset it to reach the
current-folder step.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from ascender.bootstrap import fast, files, guard, status
from ascender.recorder import cli as rcli
from detectors.core import facts


@pytest.fixture
def no_env(monkeypatch, tmp_path):
    monkeypatch.delenv(facts.WORKSPACE_ENV, raising=False)
    home = tmp_path / "home"
    monkeypatch.setattr(facts, "WORKSPACES_HOME", home)
    return home


def _workspace(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "cluster.yaml").write_text("pools: []\n")
    return path


def test_a_command_in_a_workspace_folder_uses_it(no_env, tmp_path, monkeypatch):
    _workspace(no_env / "other")                 # the one the old scan would pick
    here = _workspace(tmp_path / "here")
    monkeypatch.chdir(here)
    args = argparse.Namespace(workspace=None)
    assert rcli.resolve_workspace(args)
    assert Path(args.workspace) == here


def test_a_command_outside_a_workspace_stops_and_names_the_ones_found(no_env, tmp_path,
                                                                       monkeypatch, capsys):
    other = _workspace(no_env / "other")
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(workspace=None)
    assert not rcli.resolve_workspace(args)
    assert args.workspace is None
    err = capsys.readouterr().err
    assert str(other) in err and "will not pick one on its own" in err


def test_workspace_flag_and_variable_still_win(no_env, tmp_path, monkeypatch):
    here = _workspace(tmp_path / "here")
    monkeypatch.chdir(here)
    args = argparse.Namespace(workspace=str(tmp_path / "flag"))
    assert rcli.resolve_workspace(args) and args.workspace == str(tmp_path / "flag")
    monkeypatch.setenv(facts.WORKSPACE_ENV, str(tmp_path / "named"))
    args = argparse.Namespace(workspace=None)
    assert rcli.resolve_workspace(args) and Path(args.workspace) == tmp_path / "named"


@pytest.mark.parametrize("pick", [files._workspace, guard._workspace, fast._workspace])
def test_bootstrap_commands_use_the_workspace_folder_they_run_in(no_env, tmp_path,
                                                                 monkeypatch, capsys, pick):
    here = _workspace(tmp_path / "here")
    monkeypatch.chdir(here)
    assert pick(argparse.Namespace(workspace=None)) == here
    monkeypatch.chdir(tmp_path)
    assert pick(argparse.Namespace(workspace=None)) is None
    assert "inside the workspace folder" in capsys.readouterr().out


def test_bootstrap_status_uses_the_workspace_folder_it_runs_in(no_env, tmp_path, monkeypatch):
    here = _workspace(tmp_path / "here")
    monkeypatch.chdir(here)
    seen = []

    def fake_status(ws, host=None):
        seen.append(ws)
        return {"done": True}
    monkeypatch.setattr(status, "status", fake_status)
    monkeypatch.setattr(status, "words", lambda doc: [])
    assert status.run(argparse.Namespace(workspace=None, host=None, json=False)) == 0
    assert seen == [here]
