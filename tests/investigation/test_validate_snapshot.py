"""validate_answer.py: a claim cites an Ascender snapshot directly (G5).

Since the merge there is no import step (the import tool is gone): a
claim's evidence may be a file in the workspace's snapshots/<day>/ folder.
The validator then checks what the import used to check: the snapshot's
snapshot.json has schema snapshot/1 and lists the file with its sha256, so
a snapshot changed after it was made fails. A `.json.gz` series file is
read unpacked. An old study's imported copies (telemetry/<id>/snapshot/,
with their own snapshot.json) still validate as before (decision 5).

A made-up snapshot in a temp folder: snapshot.json (schema snapshot/1) with
the sha256 of every file, saved replies, and one metric's gzipped series.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ascender.investigation import validate_answer as V  # noqa: E402

SERIES = {"status": "success", "data": {"resultType": "matrix", "result": [
    {"metric": {"__name__": "m_total", "pod": "p0"}, "values": [[1, "41.5"], [2, "42.75"]]}]}}


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def make_snapshot(root: Path, *, schema="snapshot/1") -> Path:
    snap = root / "snapshots" / "2026-01-02"
    files = {
        "replies/replies.jsonl": b'{"question": {"label": "q1"}, "ok": true, "value": 0.125}\n',
        "series/m_total/0000.json.gz": gzip.compress(json.dumps(SERIES).encode(), mtime=0),
        "logs/x.log": b"a log line\n",
    }
    for rel, data in files.items():
        p = snap / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    manifest = {"schema": schema, "snap_id": "2026-01-02", "cluster_id": "made-up",
                "kind": "daily", "moment": "2026-01-02T23:59:59Z",
                "files": {r: sha(d) for r, d in files.items()}}
    (snap / "snapshot.json").write_text(json.dumps(manifest))
    return snap


def answer(value, evidence: str) -> dict:
    return {"answer": "a reading", "deliverable": None, "repro": "true",
            "claims": [{"id": "c1", "metric": "m", "value": value,
                        "condition": "cluster made-up, Ascender snapshot 2026-01-02",
                        "evidence": evidence}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.ws = self.tmp / "ws"
        self.snap = make_snapshot(self.ws)
        self.study = self.ws / "cases" / "c1" / "studies" / "s1"
        self.study.mkdir(parents=True)

    def check(self, value, evidence):
        errors, _w, verified = V.validate_answer(answer(value, str(evidence)), self.study)
        return errors, verified


class CiteDirectly(Base):
    def test_a_listed_file_validates(self):
        errors, verified = self.check(0.125, self.snap / "replies/replies.jsonl")
        self.assertEqual(errors, [])
        self.assertEqual(len(verified), 1)

    def test_a_gzipped_series_is_read_unpacked(self):
        errors, verified = self.check(42.75, self.snap / "series/m_total/0000.json.gz")
        self.assertEqual(errors, [])
        self.assertEqual(len(verified), 1)
        errors, _ = self.check(99.5, self.snap / "series/m_total/0000.json.gz")
        self.assertTrue(any("does not contain" in e for e in errors), errors)

    def test_the_snapshot_record_itself_may_be_cited(self):
        errors, _ = self.check("made-up", self.snap / "snapshot.json")
        self.assertEqual(errors, [])

    def test_no_network_is_touched(self):
        def boom(*a, **k):
            raise AssertionError("the validator opened a socket")
        with mock.patch.object(socket, "socket", boom), \
                mock.patch.object(socket, "create_connection", boom):
            errors, _ = self.check(42.75, self.snap / "series/m_total/0000.json.gz")
        self.assertEqual(errors, [])

    def test_the_cli_accepts_it(self):
        a = self.study / "final" / "answer.json"
        a.parent.mkdir()
        a.write_text(json.dumps(answer(0.125, str(self.snap / "replies/replies.jsonl"))))
        self.assertEqual(V.main([str(a)]), 0)


class Refusals(Base):
    def refused(self, value, evidence, msg):
        errors, verified = self.check(value, evidence)
        self.assertEqual(verified, [])
        self.assertTrue(any("Ascender snapshot" in e and msg in e for e in errors), errors)

    def test_a_changed_file_is_refused(self):
        (self.snap / "replies/replies.jsonl").write_text('{"value": 0.125} tampered\n')
        self.refused(0.125, self.snap / "replies/replies.jsonl", "differs from")

    def test_an_unlisted_file_is_refused(self):
        (self.snap / "extra.txt").write_text("0.125\n")
        self.refused(0.125, self.snap / "extra.txt", "not in the file list")

    def test_another_schema_is_refused(self):
        m = json.loads((self.snap / "snapshot.json").read_text())
        (self.snap / "snapshot.json").write_text(json.dumps(dict(m, schema="snapshot/0")))
        self.refused(0.125, self.snap / "replies/replies.jsonl", "not an Ascender snapshot")

    def test_an_unreadable_snapshot_json_is_refused(self):
        (self.snap / "snapshot.json").write_text("{not json")
        self.refused(0.125, self.snap / "replies/replies.jsonl", "unreadable")

    def test_a_broken_gz_is_an_error_not_a_crash(self):
        p = self.snap / "series/m_total/0000.json.gz"
        bad = b"not gzip at all"
        p.write_bytes(bad)
        m = json.loads((self.snap / "snapshot.json").read_text())
        m["files"]["series/m_total/0000.json.gz"] = sha(bad)
        (self.snap / "snapshot.json").write_text(json.dumps(m))
        errors, _ = self.check(42.75, p)
        self.assertTrue(any("could not be read" in e for e in errors), errors)


class OldStudies(Base):
    """A study whose evidence the old snapshot import tool copied in before the merge:
    telemetry/<id>/snapshot/ holds the unpacked files and a copy of
    snapshot.json that lists the packed names. It validates as before."""

    def test_an_old_import_still_validates(self):
        d = self.study / "telemetry" / "snap1" / "snapshot"
        (d / "series/m_total").mkdir(parents=True)
        (d / "snapshot.json").write_bytes((self.snap / "snapshot.json").read_bytes())
        (d / "series/m_total/0000.json").write_text(json.dumps(SERIES))
        (d.parent / "capture.json").write_text(json.dumps(
            {"capture_version": 1, "source": {"kind": "import", "origin": "ascender-snapshot",
                                              "path": str(self.snap)}}))
        errors, verified = self.check(42.75, "telemetry/snap1/snapshot/series/m_total/0000.json")
        self.assertEqual(errors, [])
        self.assertEqual(len(verified), 1)


if __name__ == "__main__":
    unittest.main()
