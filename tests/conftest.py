"""No test reaches the network through git.

Ascender fetches a missing commit from a clone's `origin`, and clones a repo
repos.yaml gives a url for (ascender.checkouts). Some made-up clones in these
tests name a GitHub origin, so a fetch could leave the machine. git reads
GIT_ALLOW_PROTOCOL and refuses every other transport: with `file` only, a
test may fetch from a local repo (a path or file://) and nothing else.
Set when this file is loaded, before any test or fixture runs. It also pins
the BLIS platform (below).
"""
import os

os.environ["GIT_ALLOW_PROTOCOL"] = "file"


# One BLIS platform for every test (issue #209, `ascender sim install`).
# lock.json pins the BLIS build's sha256 per platform. A test that leaves
# the platform alone runs as the one the lock has a sha256 for, on any
# machine, so it never looks for an install record in the machine config
# (the home folder). A test of the platform logic patches it itself.
import pytest  # noqa: E402

LOCK_PLATFORM = "darwin/arm64"


@pytest.fixture(autouse=True)
def _one_blis_platform(monkeypatch):
    from ascender.investigation import upstreams
    monkeypatch.setattr(upstreams, "blis_platform", lambda: LOCK_PLATFORM)


@pytest.fixture
def no_pause_floor(monkeypatch):
    """A test may run a command with `--pause 0`, so it does not wait between
    its fake Prometheus requests: the default pause, below which a --pause
    is refused (ascender.recorder.pace), is 0 for that test only."""
    from ascender.recorder import pace
    monkeypatch.setattr(pace, "DEFAULT_PAUSE_S", 0.0)
