"""Review records (_review.py): each refusal that keeps a record from
counting as the owner's go when it does not match what G3's go check says.

A review record is accepted only if it matches the check it holds and the
check passes again now. These tests change one thing at a time in a good
record, or in the check it is built from, and expect a refusal that names it.
"""
import json
import tempfile
import unittest
from pathlib import Path

from ascender.investigation import _review as R
from ascender.investigation.runtime import gocheck as G

ATTENDED = {"ASCENDER_UNATTENDED": ""}
DRAFT = Path("draft.md")


class ReviewRecordRefusals(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.study = Path(self._tmp.name) / "s1"
        self.study.mkdir()
        (self.study / DRAFT).write_text("The draft answer.\n")
        self.s = G.subject("draft", self.study / DRAFT)
        self.quote = f"go {self.s.code}"
        self.check = G.check_chat(self.s, quote=self.quote, who="Avery", env=ATTENDED)

    def rec(self, **over):
        rec = R.from_check(self.study, name="s1", file=DRAFT, check=self.check,
                           quote=self.quote, at="2026-11-01T10:00:00Z")
        rec.update(over)
        return rec

    def require(self, kind="draft"):
        return R.require(self.study, kind=kind, name="s1", file=DRAFT, env=ATTENDED)

    def put(self, rec):
        """Write a record by hand where require() looks for it."""
        rp = R.record_path(self.study, rec["kind"], rec["sha256"])
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(rec))
        return rp

    # from_check: a record is only ever built from a passing check for
    # this exact file, with the proof its source needs.

    def test_from_check_refuses_a_check_that_did_not_pass(self):
        for check in (dict(self.check, ok=False), None):
            with self.subTest(check=check):
                with self.assertRaisesRegex(R.ReviewError, "did not pass"):
                    R.from_check(self.study, name="s1", file=DRAFT, check=check,
                                 quote=self.quote)

    def test_from_check_refuses_a_check_for_another_file(self):
        (self.study / DRAFT).write_text("The draft, changed after the go.\n")
        with self.assertRaisesRegex(R.ReviewError, "the check is for another file"):
            R.from_check(self.study, name="s1", file=DRAFT, check=self.check,
                         quote=self.quote)

    def test_from_check_refuses_an_inbox_go_without_its_item(self):
        with self.assertRaisesRegex(R.ReviewError, "needs the inbox item's path"):
            R.from_check(self.study, name="s1", file=DRAFT,
                         check=dict(self.check, source="inbox"))

    def test_from_check_refuses_a_typed_go_without_the_quote(self):
        for source in ("chat", "ui"):
            for quote in (None, ""):
                with self.subTest(source=source, quote=quote):
                    with self.assertRaisesRegex(R.ReviewError,
                                                f"a {source} go needs the owner's quote"):
                        R.from_check(self.study, name="s1", file=DRAFT,
                                     check=dict(self.check, source=source), quote=quote)

    # write: a record already there is never overwritten.

    def test_write_twice_with_the_same_record_is_fine(self):
        rp = R.write(self.study, self.rec())
        before = rp.read_bytes()
        self.assertEqual(R.write(self.study, self.rec()), rp)
        self.assertEqual(rp.read_bytes(), before)

    def test_write_never_overwrites_a_record_with_other_content(self):
        rp = R.write(self.study, self.rec())
        before = rp.read_bytes()
        with self.assertRaisesRegex(R.ReviewError, "never overwritten"):
            R.write(self.study, self.rec(at="2026-11-02T10:00:00Z"))
        self.assertEqual(rp.read_bytes(), before)

    # require: the go comes from a record that still matches, checked again.

    def test_require_accepts_a_good_record(self):
        rp = R.write(self.study, self.rec())
        rec, got, sha, note = self.require()
        self.assertEqual((got, sha), (rp, R.sha256_file(self.study / DRAFT)))
        self.assertEqual(rec["who"], "Avery")
        self.assertIn("G3 go check passed again", note)

    def test_require_refuses_when_there_is_no_record(self):
        with self.assertRaisesRegex(R.ReviewError, "no draft review record for draft.md"):
            self.require()

    def test_require_refuses_a_record_for_a_file_changed_after_the_go(self):
        R.write(self.study, self.rec())
        (self.study / DRAFT).write_text("The draft, changed after the go.\n")
        with self.assertRaisesRegex(R.ReviewError, "no draft review record"):
            self.require()

    def test_require_refuses_a_kind_the_go_check_does_not_know(self):
        rec = self.rec(kind="launch")
        self.put(rec)
        with self.assertRaisesRegex(R.ReviewError,
                                    "kind 'launch' is not one G3's go check knows"):
            self.require(kind="launch")

    def test_require_refuses_a_check_for_another_digest(self):
        self.put(self.rec(check=dict(self.check, subject_digest="sha256:" + "0" * 64)))
        with self.assertRaisesRegex(R.ReviewError,
                                    "sha256 is not the digest the check names"):
            self.require()

    def test_require_refuses_a_record_that_disagrees_with_its_check(self):
        self.put(self.rec(who="Someone else"))
        with self.assertRaisesRegex(R.ReviewError,
                                    "who is 'Someone else' but the check says 'Avery'"):
            self.require()

    def test_require_refuses_a_check_that_fails_again_now(self):
        # The quote no longer holds the card's code: G3's check refuses it.
        self.put(self.rec(quote="go"))
        with self.assertRaisesRegex(R.ReviewError, "G3's go check refuses it now"):
            self.require()

    def test_require_refuses_a_check_whose_quote_changed(self):
        # Still a passing go, but not the one the record's check was for.
        self.put(self.rec(quote=f"yes, go {self.s.code}"))
        with self.assertRaisesRegex(R.ReviewError,
                                    "check.quote_digest is .* but G3's check now gives"):
            self.require()


if __name__ == "__main__":
    unittest.main()
