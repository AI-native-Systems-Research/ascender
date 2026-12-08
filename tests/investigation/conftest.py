"""Temp folders by their real path, for the copied groundwork tests.

On macOS the temp folder is under /var, a link to /private/var. The
scripts resolve paths they are given, and these tests (written on Linux,
where the two agree) compare those with the unresolved temp path. Making
tempfile hand out the real path keeps both sides the same. pytest's own
tmp_path is resolved already, so Ascender's tests see no change.
"""
import os
import tempfile

tempfile.tempdir = os.path.realpath(tempfile.gettempdir())


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _runs_in_a_temp_workspace(tmp_path_factory, monkeypatch):
    """Run output goes to the Ascender workspace's runs/ (since the merge).
    Every copied test starts with ASCENDER_WORKSPACE at a fresh temp folder,
    so nothing reaches the owner's real workspace even when the shell names
    it; a test that needs its own workspace sets the variable itself."""
    monkeypatch.setenv("ASCENDER_WORKSPACE", str(tmp_path_factory.mktemp("ws")))
