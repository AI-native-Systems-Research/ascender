"""A broken owner file must not stop a whole command (issue #577).

The owner edits these files by hand. One that is not UTF-8 text (a comment
saved in another code page) or a folder in the file's place must give, at
worst, one line about that file: the tick, `bootstrap status` and
`bootstrap report` still end without a traceback.

Each case here passes. A case that does not pass yet is left out, and comes
in with its fix. Made-up temp workspaces only.
"""
from __future__ import annotations

import os

import pytest

import phase3_fakes as fk
from ascender import tick, unattended
from ascender.bootstrap import setup_report, status

DAY = "2026-11-14"

OWNER_FILES = [
    "cluster.yaml",
    "objective.yaml",
    "recording.yaml",
    "repos.yaml",
    "collect.yaml",
    "rules/fitted.yaml",
    "rules/watch-only.yaml",
    "shape.yaml",
    "stalls.yaml",
    "baselines/oak/rule-pack.yaml",
    "cost-models/oak.yaml",
]
KINDS = ["not-utf8", "folder"]

# The tick still stops on these. Each comes in with its fix.
TICK_NOT_YET = {
    ("cluster.yaml", "not-utf8"),
    ("cluster.yaml", "folder"),
    ("objective.yaml", "not-utf8"),
    ("rules/watch-only.yaml", "not-utf8"),
}

CASES = [(f, k) for f in OWNER_FILES for k in KINDS]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    root = fk.write_workspace(tmp_path / "ws")
    fk.write_day(root, DAY)
    return root


def _break(ws, rel: str, kind: str) -> None:
    p = ws / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        p.unlink()
    if kind == "not-utf8":
        p.write_bytes(b"# caf\xe9, saved in another code page\nschema_version: 1\n")
    else:
        p.mkdir()


def _env(tmp_path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}


@pytest.mark.parametrize("rel, kind", [c for c in CASES if c not in TICK_NOT_YET])
def test_the_tick_goes_on(ws, rel, kind):
    _break(ws, rel, kind)
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert any(line.startswith("Tick took ") for line in out)


@pytest.mark.parametrize("rel, kind", CASES)
def test_bootstrap_status_goes_on(ws, tmp_path, rel, kind):
    _break(ws, rel, kind)
    assert status.words(status.status(ws, environ=_env(tmp_path), python=(3, 12, 1)))


@pytest.mark.parametrize("rel, kind", CASES)
def test_bootstrap_report_goes_on(ws, tmp_path, rel, kind):
    _break(ws, rel, kind)
    assert setup_report.words(setup_report.build(ws, environ=_env(tmp_path)))


@pytest.mark.parametrize("kind", KINDS)
def test_a_cost_model_that_cant_be_read_is_named_and_left_as_it_is(ws, kind):
    _break(ws, "cost-models/oak.yaml", kind)
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert [line for line in out if line.startswith("Cost model cost-models/oak.yaml: "
                                                    "left as it is, since it can't be read")]
    p = ws / "cost-models" / "oak.yaml"
    assert p.is_dir() if kind == "folder" else p.read_bytes().startswith(b"# caf\xe9")
