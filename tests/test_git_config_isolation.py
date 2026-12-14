"""Tests never read the machine's git config (issue #28; root conftest.py).

A developer's commit.gpgsign = true, hooks or init.defaultBranch must not
reach the throwaway repos tests commit to.
"""
from __future__ import annotations

import os
import subprocess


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


def test_machine_git_config_undoes_the_test_config(request):
    ours = os.environ["GIT_CONFIG_GLOBAL"]
    request.getfixturevalue("machine_git_config")
    assert os.environ.get("GIT_CONFIG_GLOBAL") != ours


def test_the_test_config_is_back_in_the_next_test():
    assert "git-config" in os.environ["GIT_CONFIG_GLOBAL"]
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
