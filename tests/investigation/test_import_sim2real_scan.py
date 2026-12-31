"""import_sim2real.py in-process: the scan of odd files and the import's
refusals that tests/investigation/test_rung3_handoff.py (which runs the
script as a child) does not reach.

Made-up names only: the "watched" cluster, namespace and pool are test
strings, passed in as arguments, as the real ones will be.
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ascender.investigation import import_sim2real as IM

WATCHED_CLUSTER, WATCHED_NS, WATCHED_POOL = "prod-east-7", "serving-ns", "serving-pool-x"


def where(found, kind):
    return {w for _, w in found[kind]}


class Scan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.res = self.tmp / "run-1"
        self.res.mkdir()

    def scan(self):
        return IM.scan(self.res, [WATCHED_CLUSTER], [WATCHED_POOL])

    def test_a_pool_under_a_json_key_is_found(self):
        (self.res / "meta.json").write_text(json.dumps(
            {"inference_pool": WATCHED_POOL, "pools": ["test-pool", 3]}))
        found = self.scan()
        self.assertIn((WATCHED_POOL, "meta.json"), found["pools"])
        self.assertIn(("test-pool", "meta.json"), found["pools"])
        self.assertEqual(len(found["pools"]), 2)    # the 3 is not a name

    def test_a_symlinked_file_is_refused(self):
        (self.res / "real.txt").write_text("x\n")
        os.symlink(self.res / "real.txt", self.res / "link.txt")
        with self.assertRaisesRegex(IM.Refused, "link.txt: symlinks are not imported"):
            self.scan()

    def test_a_binary_file_is_hashed_and_read(self):
        (self.res / "trace.bin").write_bytes(f"cluster=\"{WATCHED_CLUSTER}\"".encode())
        found = self.scan()
        self.assertIn("trace.bin", found["files"])
        self.assertEqual(found["mentions"], [(WATCHED_CLUSTER, "trace.bin:1")])
        self.assertEqual(found["clusters"], [(WATCHED_CLUSTER, "trace.bin (cluster label)")])

    def test_a_file_over_the_size_cap_is_still_read(self):
        (self.res / "big.log").write_text(f"{WATCHED_CLUSTER}\n")
        with mock.patch.object(IM, "MAX_TEXT", 3):
            found = self.scan()
        self.assertIn("big.log", found["files"])
        self.assertEqual(found["mentions"], [(WATCHED_CLUSTER, "big.log:1")])

    def test_a_json_file_that_does_not_parse_is_still_scanned_as_text(self):
        (self.res / "broken.json").write_text(
            f'{{"x": 1, namespace="s2r-test" {WATCHED_CLUSTER}')
        found = self.scan()
        self.assertEqual(found["namespaces"], [("s2r-test", "broken.json (namespace label)")])
        self.assertEqual(found["mentions"], [(WATCHED_CLUSTER, "broken.json:1")])

    def test_yaml_that_does_not_parse_is_still_scanned_as_text(self):
        (self.res / "broken.yaml").write_text(
            f"a: [unclosed\nnote: from {WATCHED_POOL}\n")
        found = self.scan()
        self.assertEqual(found["pool_mentions"], [(WATCHED_POOL, "broken.yaml:2")])
        self.assertEqual(found["pools"], [])

    def test_jsonl_lines_are_read_one_by_one_and_a_bad_line_is_skipped(self):
        (self.res / "events.jsonl").write_text(
            json.dumps({"cluster_id": "test-gpu-1"}) + "\n"
            + "not json\n"
            + json.dumps({"namespace": "s2r-test"}) + "\n")
        found = self.scan()
        self.assertEqual(found["clusters"], [("test-gpu-1", "events.jsonl")])
        self.assertEqual(found["namespaces"], [("s2r-test", "events.jsonl")])

    def test_a_name_inside_a_longer_name_is_not_a_mention(self):
        w = WATCHED_CLUSTER
        (self.res / "notes.txt").write_text(f"x{w}, {w}-2, {w}_b, a.{w}\n")
        self.assertEqual(self.scan()["mentions"], [])
        # A full stop after the name ends it, as at the end of a sentence.
        (self.res / "notes.txt").write_text(f"ok\nran on {w}.\n")
        self.assertEqual(self.scan()["mentions"], [(WATCHED_CLUSTER, "notes.txt:2")])


class Import(unittest.TestCase):
    """import_results with the parent's go stubbed: the refusals after the go."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.parent = self.tmp / "case-1" / "s1"
        self.study = self.tmp / "case-1" / "s1-rung3"
        self.study.mkdir(parents=True)
        self.res = self.tmp / "run-1"
        self.res.mkdir()
        (self.res / "run_metadata.json").write_text(json.dumps({"cluster_id": "test-gpu-1"}))
        data = {"name": "s1-rung3", "parent": {"path": str(self.parent)}}
        proof = {"sha256": "ab" * 32, "note": "go check passes", "legacy": False,
                 "go_id": 7, "who": "owner"}
        for target, kw in ((IM._study, {"load": mock.Mock(return_value=data),
                                        "resolve": mock.Mock(
                                            return_value=SimpleNamespace(name="s1"))}),
                           (IM.goes, {"require": mock.Mock(return_value=proof)})):
            p = mock.patch.multiple(target, **kw)
            p.start()
            self.addCleanup(p.stop)

    def imp(self, **kw):
        return IM.import_results(self.study, self.res, [WATCHED_CLUSTER], [WATCHED_NS], **kw)

    def test_watched_cluster_and_namespace_are_both_needed(self):
        for wc, wn in (([], [WATCHED_NS]), ([WATCHED_CLUSTER], [])):
            with self.assertRaisesRegex(IM.Refused, "at least one each"):
                IM.import_results(self.study, self.res, wc, wn)

    def test_results_holding_their_own_capture_json_are_refused_and_nothing_stays(self):
        (self.res / "capture.json").write_text("{}")
        with self.assertRaisesRegex(IM.Refused, "already hold a capture.json"):
            self.imp()
        self.assertEqual(list((self.study / "telemetry").iterdir()), [])
        self.assertFalse((self.study / IM.RECORD).exists())

    def test_a_pool_under_a_json_key_is_refused(self):
        (self.res / "pool.json").write_text(json.dumps({"pool_name": WATCHED_POOL}))
        with self.assertRaisesRegex(IM.Refused,
                                    "names the watched pool 'serving-pool-x' in pool.json"):
            self.imp(watched_pools=[WATCHED_POOL])

    def test_same_files_again_is_already_imported(self):
        self.assertTrue(self.imp()["imported"])
        again = self.imp()
        self.assertEqual((again["imported"], again["note"]), (False, "already imported"))

    def test_changed_files_to_the_same_id_are_refused(self):
        self.assertTrue(self.imp()["imported"])
        (self.res / "more.txt").write_text("another file\n")
        with self.assertRaisesRegex(IM.Refused, "already exists; pick another --id"):
            self.imp()
        self.assertTrue(self.imp(cap_id="run-1b")["imported"])

    def test_a_broken_or_missing_record_never_counts_as_already_imported(self):
        self.assertTrue(self.imp()["imported"])
        rec = self.study / IM.RECORD
        rec.write_text("{not json")
        with self.assertRaisesRegex(IM.Refused, "already exists"):
            self.imp()
        rec.unlink()
        with self.assertRaisesRegex(IM.Refused, "already exists"):
            self.imp()

    def test_a_record_naming_another_telemetry_folder_is_refused(self):
        self.assertTrue(self.imp()["imported"])
        rec = self.study / IM.RECORD
        old = json.loads(rec.read_text())
        rec.write_text(json.dumps({**old, "telemetry": "telemetry/other"}))
        with self.assertRaisesRegex(IM.Refused, "already exists"):
            self.imp()


class Main(unittest.TestCase):
    def test_a_study_that_is_not_a_folder_is_a_usage_error(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(err):
            code = IM.main(["--study", str(Path(d) / "nope"), "--results", d,
                            "--watched-cluster", WATCHED_CLUSTER,
                            "--watched-namespace", WATCHED_NS])
        self.assertEqual(code, 2)
        self.assertIn("is not a directory", err.getvalue())


if __name__ == "__main__":
    unittest.main()
