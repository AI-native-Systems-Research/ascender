"""The hand-edit check (ascender/owner_files.py, issue #426).

Made-up workspaces in temp folders. The events are written with the
ledger, as a writer would write them. No real workspace is read.
"""
from __future__ import annotations

from pathlib import Path

from ascender import ledger, owner_files as of

CID = "made-up-cluster"


def _write(ws: Path, name: str, text: str, kind: str = "cluster-yaml-changed",
           at: str = "2026-10-01T00:00:00Z", hashed: bool = True) -> dict:
    """Write a file as an Ascender command would, and log its event."""
    p = ws / name
    p.parent.mkdir(parents=True, exist_ok=True)
    before = of.read(p)
    p.write_text(text)
    detail = {of.KEY: [of.stamp(ws, p, before)]} if hashed else {}
    ev = ledger.make(kind, who="Avery", source="chat", cluster_id=CID,
                     pool_id=ledger.CLUSTER, at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return ev


def _check(ws: Path) -> dict[str, dict]:
    return {f["file"]: f for f in of.check(ws, ledger.read(ledger.workspace_events(ws)))}


def test_a_file_as_the_last_write_left_it_is_the_same(tmp_path):
    _write(tmp_path, "cluster.yaml", "a: 1\n")
    _write(tmp_path, "cluster.yaml", "a: 2\n", at="2026-10-02T00:00:00Z")
    got = _check(tmp_path)["cluster.yaml"]
    assert got["state"] == of.SAME and got["edits"] == []
    assert got["last"]["at"] == "2026-10-02T00:00:00Z"


def test_an_edit_after_the_last_event_is_found(tmp_path):
    ev = _write(tmp_path, "cluster.yaml", "a: 1\n")
    (tmp_path / "cluster.yaml").write_text("a: 1  # by hand\n")
    got = _check(tmp_path)["cluster.yaml"]
    assert got["state"] == of.EDITED
    assert got["edits"] == [{"after": {"kind": "cluster-yaml-changed", "at": ev["at"],
                                       "event": ev["event_id"]}, "before": None}]


def test_an_edit_between_two_events_is_found(tmp_path):
    first = _write(tmp_path, "objective.yaml", "status: draft\n", kind="objective-drafted")
    (tmp_path / "objective.yaml").write_text("status: draft\n# by hand\n")
    second = _write(tmp_path, "objective.yaml", "status: confirmed\n",
                    kind="objective-confirmed", at="2026-10-02T00:00:00Z")
    got = _check(tmp_path)["objective.yaml"]
    assert got["state"] == of.EDITED
    [e] = got["edits"]
    assert e["after"]["event"] == first["event_id"]
    assert e["before"]["event"] == second["event_id"]


def test_an_older_event_with_no_hash_gives_cant_tell(tmp_path):
    _write(tmp_path, "rules/fitted.yaml", "pools: {}\n", kind="fitted-adopted", hashed=False)
    (tmp_path / "rules" / "fitted.yaml").write_text("pools: {a: {}}\n")
    got = _check(tmp_path)["rules/fitted.yaml"]
    assert got["state"] == of.CANT_TELL and got["edits"] == []
    assert got["last"]["kind"] == "fitted-adopted"


def test_an_older_event_with_no_hash_names_every_file_of_its_pattern(tmp_path):
    _write(tmp_path, "cost-models/oak.yaml", "fleet: {}\n", kind="bootstrap-cost-written",
           hashed=False)
    (tmp_path / "cost-models" / "elm.yaml").write_text("fleet: {}\n")
    got = _check(tmp_path)
    assert got["cost-models/oak.yaml"]["state"] == of.CANT_TELL
    assert got["cost-models/elm.yaml"]["state"] == of.CANT_TELL


def test_a_file_with_no_event_is_not_written_by_ascender(tmp_path):
    (tmp_path / "repos.yaml").write_text("repos: []\n")
    (tmp_path / "baselines" / "oak").mkdir(parents=True)
    (tmp_path / "baselines" / "oak" / "rule-pack.yaml").write_text("rules: {}\n")
    got = _check(tmp_path)
    assert got["repos.yaml"]["state"] == of.NOT_ASCENDER
    assert got["baselines/oak/rule-pack.yaml"]["state"] == of.NOT_ASCENDER
    assert "collect.yaml" not in got                   # not there: nothing to say


def test_a_writer_event_that_wrote_nothing_keeps_the_chain(tmp_path):
    """An event of a writer's kind with an empty list wrote nothing: it is
    neither a write with no hash nor a hand edit."""
    _write(tmp_path, "cluster.yaml", "a: 1\n")
    ledger.append(ledger.workspace_events(tmp_path), [ledger.make(
        "epp-confirmed", who="Avery", source="chat", cluster_id=CID, pool_id="oak",
        at="2026-10-02T00:00:00Z", detail={of.KEY: []})])
    assert _check(tmp_path)["cluster.yaml"]["state"] == of.SAME


def test_a_file_taken_away_by_hand_is_an_edit(tmp_path):
    _write(tmp_path, "collect.yaml", "env_values: []\n", kind="bootstrap-files-written")
    (tmp_path / "collect.yaml").unlink()
    assert _check(tmp_path)["collect.yaml"]["state"] == of.EDITED


def test_the_check_writes_nothing(tmp_path):
    _write(tmp_path, "cluster.yaml", "a: 1\n")
    (tmp_path / "cluster.yaml").write_text("a: 3\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    _check(tmp_path)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_only_the_owners_files_are_checked(tmp_path):
    assert of.is_owner_file("cluster.yaml") and of.is_owner_file("cost-models/oak.yaml")
    assert of.is_owner_file("baselines/oak/rule-pack.yaml")
    assert not of.is_owner_file("cluster.yaml.bak-2026-10-01")
    assert not of.is_owner_file("baselines/oak/drafts/rule-pack.yaml")
    assert not of.is_owner_file("rules/drafts/onboard-oak-2026-10-01/fitted.yaml")


def test_every_writer_kind_is_an_official_event_kind():
    from ascender import report
    assert not set(of.WRITERS) - set(report.EVENT_KINDS)
