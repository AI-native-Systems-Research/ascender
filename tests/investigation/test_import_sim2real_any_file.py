"""import_sim2real.scan reads every file in the results for watched names and
metric labels, whatever its suffix or size (#296). A file left unread could
hold the watched cluster's data and still be copied into the study.

Made-up names only: the "watched" names are test strings.
"""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ascender.investigation import import_sim2real as IM

WATCHED_CLUSTER, WATCHED_POOL = "prod-east-7", "serving-pool-x"
METRIC = ('vllm:num_requests_running{namespace="serving-ns",'
          f'cluster="{WATCHED_CLUSTER}"}} 3\n')


class ScanEveryFile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.res = self.tmp / "run-1"
        self.res.mkdir()

    def scan(self):
        return IM.scan(self.res, [WATCHED_CLUSTER], [WATCHED_POOL])

    def test_labels_in_a_prom_file_are_read(self):
        (self.res / "pod_1.prom").write_text(METRIC)
        found = self.scan()
        self.assertIn(("serving-ns", "pod_1.prom (namespace label)"), found["namespaces"])
        self.assertIn((WATCHED_CLUSTER, "pod_1.prom (cluster label)"), found["clusters"])
        self.assertEqual(found["mentions"], [(WATCHED_CLUSTER, "pod_1.prom:1")])

    def test_a_mention_in_a_binary_file_is_found(self):
        (self.res / "trace.bin").write_bytes(
            b"\x00\xff\x10" + f"\npool {WATCHED_POOL}\n".encode() + b"\xfe\x00")
        found = self.scan()
        self.assertIn("trace.bin", found["files"])
        self.assertEqual(found["pool_mentions"], [(WATCHED_POOL, "trace.bin:2")])

    def test_a_file_over_the_size_cap_is_still_scanned_line_by_line(self):
        (self.res / "big.json").write_text(
            '{"cluster": "test-gpu-1",\n "note": "' + WATCHED_CLUSTER + '"}\n')
        with mock.patch.object(IM, "MAX_TEXT", 3):
            found = self.scan()
        self.assertEqual(found["mentions"], [(WATCHED_CLUSTER, "big.json:2")])
        self.assertEqual(found["clusters"], [])     # too big to parse as JSON

    def test_a_name_is_reported_once_per_file_at_its_first_line(self):
        (self.res / "out.tsv").write_text(f"a\n{WATCHED_CLUSTER}\t1\n{WATCHED_CLUSTER}\t2\n")
        self.assertEqual(self.scan()["mentions"], [(WATCHED_CLUSTER, "out.tsv:2")])

    def test_a_file_with_no_watched_name_adds_nothing(self):
        (self.res / "pod_1.prom").write_text('up{namespace="s2r-test"} 1\n')
        found = self.scan()
        self.assertEqual(found["namespaces"], [("s2r-test", "pod_1.prom (namespace label)")])
        self.assertEqual(found["mentions"] + found["pool_mentions"] + found["clusters"], [])


if __name__ == "__main__":
    unittest.main()
