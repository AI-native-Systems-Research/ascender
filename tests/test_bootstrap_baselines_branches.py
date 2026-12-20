"""`ascender bootstrap baselines`: the paths tests/test_bootstrap_baselines.py
does not reach. A cluster.yaml that is missing or not text, a folder where
the file goes, the preview and the yes when nothing is left to write, the
fast path's bundle check, a file that turns up between the plan and the
write, and a write that fails.

Made-up workspaces in temp folders. Nothing is sent.
"""
from __future__ import annotations

import hashlib
import json

import pytest
import yaml

import phase8_fakes as f8
from ascender import cli, ledger, unattended
from ascender.bootstrap import baselines
from ascender.bootstrap import files as bfiles
from detectors.core import facts

WHO = "Avery"
POOLS = ("maple", "oak", "elm")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(f8.CLUSTER, sort_keys=False))
    return w


def _files(ws):
    return {str(p.relative_to(ws)): p.read_bytes() for p in sorted(ws.rglob("*")) if p.is_file()}


def _events(ws):
    path = ledger.workspace_events(ws)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _write_all(ws):
    p = baselines.plan(ws)
    baselines.write(ws, digest=p["code"], who=WHO, quote=f"yes {p['code']}", environ={})


def _cli(ws, *extra):
    return cli.main(["bootstrap", "baselines", "--workspace", str(ws), *extra])


def _bundle(ws, *, files=None):
    p = baselines.plan(ws)
    if files is None:
        files = {pid: hashlib.sha256(t.encode("utf-8")).hexdigest()
                 for pid, t in p["todo"].items()}
    return {"code": "f" * 20, "parts": [
        {"name": "goals", "sha256": "1" * 64},
        {"name": "baselines", "sha256": "2" * 64, "files": files},
    ]}


# --------------------------------------------------------------------------- #
# cluster.yaml first
# --------------------------------------------------------------------------- #


def test_no_cluster_yaml_stops_and_writes_nothing(ws, capsys):
    (ws / "cluster.yaml").unlink()
    with pytest.raises(baselines.BaselinesError, match="cluster.yaml first"):
        baselines.plan(ws)
    assert _cli(ws) == 1
    out = capsys.readouterr().out
    assert out.startswith("STOPPED: cluster.yaml first") and "nothing was written" in out
    assert not (ws / "baselines").exists()


def test_a_cluster_yaml_that_is_not_text_stops(ws):
    (ws / "cluster.yaml").write_bytes(b"cluster_id: \xff\xfe\n")
    with pytest.raises(baselines.BaselinesError, match="not UTF-8 text"):
        baselines.plan(ws)
    assert not (ws / "baselines").exists()


# --------------------------------------------------------------------------- #
# What is there already
# --------------------------------------------------------------------------- #


def test_a_folder_where_the_file_goes_is_named_and_left_alone(ws, capsys):
    folder = facts.baselines_path(ws, "oak")
    folder.mkdir(parents=True)
    p = baselines.plan(ws)
    assert "oak" not in p["todo"] and "is there, but it is not a file" in p["broken"]["oak"]
    assert sorted(p["todo"]) == ["elm", "maple"]
    assert _cli(ws) == 0
    out = capsys.readouterr().out
    assert "a file is there that does not load:" in out
    assert "  oak: " in out and "Fix it by hand" in out
    assert folder.is_dir()


def test_the_preview_with_every_file_there_has_nothing_to_write(ws, capsys):
    _write_all(ws)
    before = _files(ws)
    assert _cli(ws) == 0
    out = capsys.readouterr().out
    assert f"has its baselines file already: {', '.join(POOLS)}" in out
    assert "nothing to write" in out and "short code" not in out
    assert _files(ws) == before


def test_the_preview_with_nothing_to_write_and_a_broken_file_says_so(ws, capsys):
    _write_all(ws)
    facts.baselines_path(ws, "oak").write_text("schema: baselines/1\npool: elm\nrules: {}\n")
    assert _cli(ws) == 1
    out = capsys.readouterr().out
    assert "has its baselines file already: maple, elm" in out
    assert "a file is there that does not load:" in out and "  oak: " in out
    assert "nothing to write" in out


def test_the_yes_with_every_file_there_writes_nothing(ws, capsys):
    _write_all(ws)
    before, events = _files(ws), _events(ws)
    p = baselines.plan(ws)
    assert _cli(ws, "--write", "--digest", p["code"], "--who", WHO,
                "--quote", f"yes {p['code']}") == 0
    assert capsys.readouterr().out.strip() == (
        "each pool has its baselines file already; nothing was written")
    assert _files(ws) == before and _events(ws) == events


def test_the_yes_with_only_a_broken_file_left_writes_nothing(ws, capsys):
    _write_all(ws)
    facts.baselines_path(ws, "oak").write_text("schema: baselines/1\npool: elm\nrules: {}\n")
    before, events = _files(ws), _events(ws)
    p = baselines.plan(ws)
    assert _cli(ws, "--write", "--digest", p["code"], "--who", WHO,
                "--quote", f"yes {p['code']}") == 1
    out = capsys.readouterr().out
    assert out.startswith("nothing was written\n")
    assert "not written, since a file is there that does not load:" in out and "  oak: " in out
    assert _files(ws) == before and _events(ws) == events


# --------------------------------------------------------------------------- #
# A file that turns up between the plan and the write
# --------------------------------------------------------------------------- #


def test_a_file_that_turns_up_after_the_plan_is_left_and_named(ws, monkeypatch):
    real = bfiles._create

    def create(path, data):
        if path == facts.baselines_path(ws, "oak"):
            return False                       # someone wrote it first
        return real(path, data)

    monkeypatch.setattr(bfiles, "_create", create)
    p = baselines.plan(ws)
    res = baselines.write(ws, digest=p["code"], who=WHO, quote=f"yes {p['code']}", environ={})
    assert res["state"] == "written"
    assert res["written"] == ["maple", "elm"] and res["left"] == ["oak"]
    [ev] = _events(ws)
    assert ev["detail"]["written"] == ["maple", "elm"] and ev["detail"]["left_alone"] == ["oak"]
    assert set(ev["detail"]["files"]) == {"maple", "elm"}


def test_when_every_file_turned_up_after_the_plan_no_event_is_written(ws, monkeypatch):
    monkeypatch.setattr(bfiles, "_create", lambda path, data: False)
    p = baselines.plan(ws)
    res = baselines.write(ws, digest=p["code"], who=WHO, quote=f"yes {p['code']}", environ={})
    assert res["state"] == "already" and res["written"] == []
    assert _events(ws) == []


def test_a_write_that_fails_stops_the_command(ws, monkeypatch, capsys):
    def boom(path, data):
        raise OSError("made up: the disk is full")

    monkeypatch.setattr(bfiles, "_create", boom)
    p = baselines.plan(ws)
    assert _cli(ws, "--write", "--digest", p["code"], "--who", WHO,
                "--quote", f"yes {p['code']}") == 1
    assert capsys.readouterr().out.strip() == "STOPPED: made up: the disk is full"
    assert _events(ws) == []


# --------------------------------------------------------------------------- #
# The fast path's bundle
# --------------------------------------------------------------------------- #


def test_the_bundle_yes_writes_without_a_code_and_names_its_source(ws):
    bundle = _bundle(ws)
    res = baselines.write(ws, who=WHO, quote="yes to all of it", environ={}, bundle=bundle)
    assert res["state"] == "written" and res["written"] == list(POOLS)
    [ev] = _events(ws)
    assert ev["detail"]["source"] == "fast path " + "f" * baselines.CODE_LEN
    assert ev["detail"]["bundle_sha256"] == "2" * 64


def test_the_bundle_yes_after_a_stop_part_way_writes_the_rest(ws):
    bundle = _bundle(ws)
    text = baselines.plan(ws)["todo"]["maple"]
    path = facts.baselines_path(ws, "maple")
    path.parent.mkdir(parents=True)
    path.write_text(text)                      # the run that stopped wrote this one
    res = baselines.write(ws, who=WHO, quote="yes", environ={}, bundle=bundle)
    assert res["state"] == "written" and res["written"] == ["oak", "elm"]


def test_a_bundle_that_no_longer_matches_writes_nothing(ws):
    bundle = _bundle(ws, files={"maple": "0" * 64})
    before = _files(ws)
    with pytest.raises(baselines.BaselinesError, match="changed since the owner's yes"):
        baselines.write(ws, who=WHO, quote="yes", environ={}, bundle=bundle)
    assert _files(ws) == before and _events(ws) == []


def test_a_bundle_yes_still_needs_a_person(ws):
    with pytest.raises(baselines.BaselinesError, match="not a person"):
        baselines.write(ws, who="agent", quote="yes", environ={}, bundle=_bundle(ws))
    assert not (ws / "baselines").exists()
