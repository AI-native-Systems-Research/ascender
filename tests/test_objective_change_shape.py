"""`ascender objective change draft` when the confirmed objective.yaml was
edited by hand into a shape the side-by-side can't read: one STOPPED line,
not a traceback, and nothing drafted. Made-up pools only, under tmp_path."""
from __future__ import annotations

import pytest
import yaml

import phase3_fakes as fk
from ascender import cli, ledger, objective, objective_change as oc, unattended


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _good(ws):
    doc = yaml.safe_load((ws / objective.FILE).read_text())
    doc["status"] = "confirmed"
    return doc


def _proposed(ws, tmp_path):
    doc = _good(ws)
    for g in doc["pools"]["oak"]["goals"]:
        if g["id"] == "errors":
            g["target"] = "< 1 %"
    p = tmp_path / "proposed.yaml"
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    return p


def _pools_a_list(doc):
    doc["pools"] = [{pid: pool} for pid, pool in doc["pools"].items()]


def _pool_a_list(doc):
    doc["pools"]["oak"] = ["errors"]


def _goals_a_number(doc):
    doc["pools"]["oak"]["goals"] = 5


@pytest.mark.parametrize("edit", [_pools_a_list, _pool_a_list, _goals_a_number])
def test_a_hand_edited_file_of_the_wrong_kind_stops_on_one_line(ws, tmp_path, capsys, edit):
    proposed = _proposed(ws, tmp_path)
    doc = _good(ws)
    edit(doc)
    (ws / objective.FILE).write_text(yaml.safe_dump(doc, sort_keys=False))
    before = (ws / objective.FILE).read_bytes()
    events = ledger.workspace_events(ws)
    had = events.read_bytes() if events.exists() else None

    rc = cli.main(["objective", "change", "draft", "--file", str(proposed), "--why", "looser",
                   "--by", "agent", "--workspace", str(ws)])
    out = capsys.readouterr().out

    assert rc == 1, out
    assert out.startswith("STOPPED: objective.yaml now holds a value of the wrong kind")
    assert "nothing was drafted" in out and "ascender objective check" in out
    assert "Traceback" not in out
    assert (ws / objective.FILE).read_bytes() == before
    assert not (ws / oc.ROOT).exists()
    assert (events.read_bytes() if events.exists() else None) == had


def test_a_file_of_the_right_kind_still_drafts(ws, tmp_path):
    (ws / objective.FILE).write_text(yaml.safe_dump(_good(ws), sort_keys=False))
    res = oc.draft(ws, file=_proposed(ws, tmp_path), why="looser", by="agent",
                   at="2026-11-23T10:00:00Z")
    assert res["name"] == "2026-11-23-goals"
    assert any("goal errors changed:" in line for line in res["lines"])


def test_the_check_names_a_pools_list_without_a_traceback(ws, capsys):
    doc = _good(ws)
    _pools_a_list(doc)
    (ws / objective.FILE).write_text(yaml.safe_dump(doc, sort_keys=False))
    rc = cli.main(["objective", "check", "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 1, out
    assert out.startswith("- ") and "Traceback" not in out
    assert "is fine" not in out
