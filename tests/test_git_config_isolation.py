"""Tests never read the machine's git config (issue #28; root conftest.py).

A developer's commit.gpgsign = true, hooks or init.defaultBranch must not
reach the throwaway repos tests commit to.
"""
from __future__ import annotations

import os
import subprocess

import pytest


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


def test_git_sees_only_the_test_config(tmp_path):
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
    ours = os.environ["GIT_CONFIG_GLOBAL"]
    origins = {line.split("\t", 1)[0]
               for line in _git("config", "--show-origin", "--list",
                                cwd=tmp_path).splitlines()}
    assert origins == {f"file:{ours}"}
    assert _git("config", "--global", "--list").split() == [
        "user.name=t", "user.email=t@example.test"]


def test_a_commit_needs_no_identity_flags(tmp_path):
    _git("init", "-q", "-b", "main", cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=tmp_path)
    assert _git("log", "-1", "--format=%an <%ae> %G?", cwd=tmp_path).strip() == (
        "t <t@example.test> N")


def test_a_tests_own_identity_still_wins(tmp_path):
    _git("init", "-q", "-b", "main", cwd=tmp_path)
    _git("-c", "user.name=Avery", "-c", "user.email=avery@example.test",
         "commit", "-q", "--allow-empty", "-m", "init", cwd=tmp_path)
    assert _git("log", "-1", "--format=%an", cwd=tmp_path).strip() == "Avery"


def test_no_inherited_identity_variables():
    """Git lets these beat config and -c flags, so a run that inherits them
    would commit as the machine's identity."""
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
              "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        assert k not in os.environ


def test_no_inherited_config_variables():
    """GIT_CONFIG_PARAMETERS or GIT_CONFIG_COUNT can turn commit.gpgsign on
    just as a global file can."""
    assert {k for k in os.environ if k.startswith("GIT_CONFIG")} == {
        "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"}


def test_no_inherited_repository_variables():
    """A run started from a git hook inherits GIT_DIR (and GIT_INDEX_FILE),
    which would send every test's git to the real repository."""
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
              "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR"):
        assert k not in os.environ


def test_a_tests_own_identity_variables_still_win(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Avery")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "avery@example.test")
    _git("init", "-q", "-b", "main", cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=tmp_path)
    assert _git("log", "-1", "--format=%an <%ae>", cwd=tmp_path).strip() == (
        "Avery <avery@example.test>")


_RAN = []


def test_machine_git_config_gives_back_the_start_values(request,
                                                        machine_git_env):
    request.getfixturevalue("machine_git_config")
    for k, v in machine_git_env.items():
        assert os.environ.get(k) == v
    _RAN.append(True)


def test_the_test_config_is_back_in_the_next_test():
    """Checks the test above undid its change, so it needs that test to run
    first (file order). Run on its own, it skips rather than pass on
    nothing."""
    if not _RAN:
        pytest.skip("needs the test above to run first")
    assert "git-config" in os.environ["GIT_CONFIG_GLOBAL"]
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
