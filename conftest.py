"""No test can find a real workspace (owner, 2026-12-04: tests never read
real data).

Ascender finds its workspace by itself when none is given: $ASCENDER_WORKSPACE,
else the one folder under ~/ascender-workspaces (detectors.core.facts
.find_workspace). On a machine with a real workspace, a test that forgot to
pass its own would read it. So every test starts with $ASCENDER_WORKSPACE at
an empty temp folder (a program a test starts gets it too) and with no
workspaces under the home folder. A test that needs a workspace makes one in a
temp folder and sets it; one that unsets the variable finds nothing.

No test reads the machine's git config either (issue #28). A developer's
global or system config (commit signing, hooks, init.defaultBranch, ...)
would reach every commit a test makes in a throwaway repo. With
commit.gpgsign = true, git tries to sign as the test identity, finds no key,
and the commit fails. So the whole run uses a near-empty global config of its
own and no system config. Both are environment variables, so git run by a
program a test starts gets them too. A test that needs the machine's own
config (say, to read its user name) asks for the `machine_git_config`
fixture.
"""
from __future__ import annotations

import os

import pytest

_GIT_CONFIG_VARS = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")
# As the run started, before _no_machine_git_config changed them.
_MACHINE_GIT_ENV = {k: os.environ.get(k) for k in _GIT_CONFIG_VARS}

# Only a test identity, so a commit with no -c user.name/user.email still
# works. It is config, not GIT_AUTHOR_* variables, so a test's own -c flags
# or variables still win. GIT_CONFIG_GLOBAL needs git 2.32 or newer.
_TEST_GITCONFIG = "[user]\n\tname = t\n\temail = t@example.test\n"

# Identity variables the run may inherit from the machine. Git lets them beat
# config and -c flags, so the run starts without them. A test that sets them
# itself still wins, as it sets them after this.
_GIT_IDENTITY_VARS = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                      "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


@pytest.fixture(autouse=True, scope="session")
def _no_machine_git_config(tmp_path_factory):
    """Session-wide, so it also covers git run at class or module setup
    (setUpClass, wider fixtures), not only inside a test."""
    path = tmp_path_factory.mktemp("git-config") / "gitconfig"
    path.write_text(_TEST_GITCONFIG)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GIT_CONFIG_GLOBAL", str(path))
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for k in _GIT_IDENTITY_VARS:
            mp.delenv(k, raising=False)
        yield


@pytest.fixture(scope="session")
def machine_git_env():
    """GIT_CONFIG_GLOBAL and GIT_CONFIG_NOSYSTEM as the run started (None if
    unset)."""
    return dict(_MACHINE_GIT_ENV)


@pytest.fixture
def machine_git_config(monkeypatch, machine_git_env):
    """Git reads the machine's own global and system config again, for this
    test only."""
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
