"""A broken owner file must not stop a whole command (issue #577).

The owner edits these files by hand. One that is not UTF-8 text (a comment
saved in another code page), a folder in the file's place, YAML that is a
list and not a mapping, or YAML that does not parse (issue #656) must give,
at worst, one line about that file: the tick, `bootstrap status` and
`bootstrap report` still end without a traceback.

Each case here passes. A case that does not pass yet is left out, and comes
in with its fix. The tick can't go through a day without cluster.yaml, so for
that file it stops with one line that names it. Made-up temp workspaces only.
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
READ_KINDS = ["not-utf8", "folder"]      # the file can't be read at all
KINDS = READ_KINDS + ["not-a-mapping", "not-yaml"]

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
    elif kind == "not-a-mapping":
        p.write_text("- just\n- a list\n", encoding="utf-8")
    elif kind == "not-yaml":
        p.write_text("schema_version: 1\npools: [oak\n", encoding="utf-8")
    else:
        p.mkdir()


def _env(tmp_path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}


@pytest.mark.parametrize("rel, kind", [c for c in CASES if c[0] != "cluster.yaml"])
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


@pytest.mark.parametrize("kind", READ_KINDS)
def test_a_cost_model_that_cant_be_read_is_named_and_left_as_it_is(ws, kind):
    _break(ws, "cost-models/oak.yaml", kind)
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert [line for line in out if line.startswith("Cost model cost-models/oak.yaml: "
                                                    "left as it is, since it can't be read")]
    p = ws / "cost-models" / "oak.yaml"
    assert p.is_dir() if kind == "folder" else p.read_bytes().startswith(b"# caf\xe9")


@pytest.mark.parametrize("kind", READ_KINDS)
def test_a_cluster_yaml_that_cant_be_read_stops_the_tick_in_one_line(ws, kind):
    _break(ws, "cluster.yaml", kind)
    out: list[str] = []
    assert tick.run(ws, snapshots=[DAY], confirm=True, out=out.append) == 1
    stopped = [line for line in out if line.startswith("STOPPED: cluster.yaml cannot be read: ")]
    assert len(stopped) == 1 and str(ws / "cluster.yaml") in stopped[0]
    assert DAY not in tick.ticked(ws)


def test_an_objective_yaml_that_is_not_utf8_stops_only_the_goal_check(ws):
    _break(ws, "objective.yaml", "not-utf8")
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert [line for line in out
            if line.startswith("  goal check: STOPPED: objective.yaml can't be read: ")]
    assert any(line.startswith("Tick took ") for line in out)


def test_a_watch_only_file_that_is_not_utf8_leaves_the_day_to_tick_once_it_is_fixed(ws):
    _break(ws, "rules/watch-only.yaml", "not-utf8")
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert [line for line in out if line.startswith("  flags: STOPPED: ")
            and "watch-only.yaml can't be read" in line]
    assert DAY not in tick.ticked(ws)
    (ws / "rules" / "watch-only.yaml").unlink()
    tick.run(ws, snapshots=[DAY], confirm=True, out=[].append)
    assert DAY in tick.ticked(ws)


@pytest.mark.parametrize("kind, why", [("not-a-mapping", "must be a mapping, not a list"),
                                       ("not-yaml", "is not valid YAML (line 3)")])
def test_an_objective_yaml_that_is_not_a_mapping_stops_each_check_in_one_line(ws, kind, why):
    _break(ws, "objective.yaml", kind)
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert f"  goal check: STOPPED: objective.yaml {why}" in out
    assert f"  tier check: STOPPED: objective.yaml {why}" in out
    assert any(line.startswith("Tick took ") for line in out)


@pytest.mark.parametrize("kind, why", [("not-a-mapping", "must be a mapping, not a list"),
                                       ("not-yaml", "is not valid YAML (line 3)")])
def test_a_watch_only_file_that_is_not_a_mapping_leaves_the_day_to_tick(ws, kind, why):
    _break(ws, "rules/watch-only.yaml", kind)
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], confirm=True, out=out.append)
    assert [line for line in out if line.startswith("  flags: STOPPED: ")
            and f"watch-only.yaml {why}" in line]
    assert DAY not in tick.ticked(ws)


@pytest.mark.parametrize("kind", ["not-a-mapping", "not-yaml"])
def test_goal_priorities_reads_none_from_an_objective_yaml_that_is_not_a_mapping(ws, kind):
    from ascender.cases import store
    _break(ws, "objective.yaml", kind)
    assert store.goal_priorities(ws) == {}
