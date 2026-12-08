"""No test can find a real workspace (owner, 2026-12-04: tests never read
real data).

Ascender finds its workspace by itself when none is given: $ASCENDER_WORKSPACE,
else the one folder under ~/ascender-workspaces (detectors.core.facts
.find_workspace). On a machine with a real workspace, a test that forgot to
pass its own would read it. So every test starts with $ASCENDER_WORKSPACE at
an empty temp folder (a program a test starts gets it too) and with no
workspaces under the home folder. A test that needs a workspace makes one in a
temp folder and sets it; one that unsets the variable finds nothing.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_workspace(tmp_path_factory, monkeypatch):
    from detectors.core import facts
    nowhere = tmp_path_factory.mktemp("no-workspace")
    monkeypatch.setenv(facts.WORKSPACE_ENV, str(nowhere / "workspace"))
    monkeypatch.setattr(facts, "WORKSPACES_HOME", nowhere / "workspaces")
