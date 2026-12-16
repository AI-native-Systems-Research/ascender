"""No test can find a real workspace (owner, 2026-12-04: tests never read
real data).

Ascender finds its workspace by itself when none is given: $ASCENDER_WORKSPACE,
else the current folder when it is a workspace (detectors.core.facts
.find_workspace); the repo's read-only tools also take the one folder under
~/ascender-workspaces (facts.only_workspace_to_read). On a machine with a
real workspace, a test that forgot to pass its own would read it. So every test starts with $ASCENDER_WORKSPACE at
an empty temp folder (a program a test starts gets it too) and with no
workspaces under the home folder. A test that needs a workspace makes one in a
temp folder and sets it; one that unsets the variable finds nothing.

No test reads the machine's git config either (issue #28). A developer's
global or system config (commit signing, hooks, init.defaultBranch, ...)
would reach every commit a test makes in a throwaway repo. With
commit.gpgsign = true, git tries to sign as the test identity, finds no key,
and the commit fails. So the whole run uses a near-empty global config of its
own and no system config. Both are environment variables, so git run by a
program a test starts gets them too. Git also takes config straight from
environment variables (GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT with
GIT_CONFIG_KEY_n / GIT_CONFIG_VALUE_n), so the run starts without those. A
test that needs the machine's own config (say, to read its user name) asks
for the `machine_git_config` fixture.
"""
from __future__ import annotations

import os

import pytest

# Every GIT_CONFIG* variable is config: the two the run sets, plus any the
# machine set (GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT, GIT_CONFIG_KEY_n, ...).
_GIT_CONFIG_VARS = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")
# As the run started, before _no_machine_git_config changed them.
_MACHINE_GIT_ENV = {
    **{k: None for k in _GIT_CONFIG_VARS},
    **{k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG")},
}

# Only a test identity, so a commit with no -c user.name/user.email still
# works. It is config, not GIT_AUTHOR_* variables, so a test's own -c flags
# or variables still win. GIT_CONFIG_GLOBAL needs git 2.32 or newer.
_TEST_GITCONFIG = "[user]\n\tname = t\n\temail = t@example.test\n"

# Identity variables the run may inherit from the machine. Git lets them beat
# config and -c flags, so the run starts without them. A test that sets them
# itself still wins, as it sets them after this.
_GIT_IDENTITY_VARS = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                      "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")

# Variables that point git at one repository (git's own list:
# `git rev-parse --local-env-vars`, less the config ones above). Git sets
# GIT_DIR, and GIT_INDEX_FILE for some hooks, so a run started from a hook
# would have every test's git hit the real repository, not its own.
_GIT_REPO_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE",
                  "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                  "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR",
                  "GIT_GRAFT_FILE", "GIT_NO_REPLACE_OBJECTS",
                  "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE")


@pytest.fixture(autouse=True, scope="session")
def _no_machine_git_config(tmp_path_factory):
    """Session-wide, so it also covers git run at class or module setup
    (setUpClass, wider fixtures), not only inside a test."""
    path = tmp_path_factory.mktemp("git-config") / "gitconfig"
    path.write_text(_TEST_GITCONFIG)
    with pytest.MonkeyPatch.context() as mp:
        for k in (*_MACHINE_GIT_ENV, *_GIT_IDENTITY_VARS, *_GIT_REPO_VARS):
            mp.delenv(k, raising=False)
        mp.setenv("GIT_CONFIG_GLOBAL", str(path))
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        yield


@pytest.fixture(scope="session")
def machine_git_env():
    """Every GIT_CONFIG* variable as the run started (None if unset)."""
    return dict(_MACHINE_GIT_ENV)


@pytest.fixture
def machine_git_config(monkeypatch, machine_git_env):
    """Git reads the machine's own config again (global and system files,
    and any GIT_CONFIG* variables), for this test only. The identity and
    repository variables stay cleared: they are not config."""
    for k, v in machine_git_env.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


@pytest.fixture(autouse=True)
def _no_real_workspace(tmp_path_factory, monkeypatch):
    from detectors.core import facts
    nowhere = tmp_path_factory.mktemp("no-workspace")
    monkeypatch.setenv(facts.WORKSPACE_ENV, str(nowhere / "workspace"))
    monkeypatch.setattr(facts, "WORKSPACES_HOME", nowhere / "workspaces")
