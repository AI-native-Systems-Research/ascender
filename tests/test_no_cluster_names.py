"""No tracked file names the real cluster: what can be checked here.

The name check itself is local now (owner, 2026-12-04): no real value goes
into the repo, not even as a digest, since a short name is easy to guess
from its digest. scripts/check_no_real_values.py reads the real names, the
shape and the values from the workspace and searches the files about to be
pushed; it runs as the clone's pre-push hook (its docstring says how to
install it).

What is left here needs no real value: the file that links the real names
to the made-up ones (the workspace's name-map.yaml) is never tracked.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_NAME_MAP_SCHEMA = re.compile(r"^schema:\s*['\"]?name-map/1['\"]?\s*$", re.M)


def _tracked() -> list[Path]:
    try:
        done = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True,
                              check=False, timeout=60)
    except OSError:
        done = None
    if done is None or done.returncode != 0:
        pytest.skip("not a git checkout")
    return [ROOT / p for p in done.stdout.decode("utf-8").split("\0") if p]


def test_no_name_map_is_tracked():
    files = [p for p in _tracked() if p.is_file()]
    assert len(files) > 100
    bad = [p.relative_to(ROOT).as_posix() for p in files
           if p.name == "name-map.yaml"
           or (p.suffix in (".yaml", ".yml")
               and _NAME_MAP_SCHEMA.search(p.read_text(encoding="utf-8", errors="replace")))]
    assert bad == []


def test_the_name_map_check_would_catch_one():
    """A check that cannot fail proves nothing."""
    assert _NAME_MAP_SCHEMA.search("# x\nschema: name-map/1\nnames: []\n")
    assert not _NAME_MAP_SCHEMA.search("text = 'schema: name-map/1'\n")
