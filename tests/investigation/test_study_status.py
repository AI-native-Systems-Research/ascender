"""G4: study states, the reviewed draft -> final copy, the hand-score file, parents.

Old studies (no status.json, final/answer.json written directly) must keep
working: OldStudies checks that next to the new behaviour.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from ._cov_child_env import covsite_env  # noqa: E402
from ._runtime_util import tool_argv, REPO, SCRIPTS  # noqa: E402
from ascender.investigation import _review as R  # noqa: E402
from ascender.investigation.runtime import gocheck as G  # noqa: E402
from ascender import inbox as IB  # noqa: E402
from ascender.investigation import finalize_answer as FA  # noqa: E402
from ascender.investigation import hand_score as HS  # noqa: E402
from ascender.investigation import study_status as SS  # noqa: E402
from ascender.investigation.runtime import goes  # noqa: E402
from . import test_study_outside as G1  # noqa: E402

STATUS = SCRIPTS / "study_status.py"
FINALIZE = SCRIPTS / "finalize_answer.py"
HAND = SCRIPTS / "hand_score.py"
VALIDATOR = SCRIPTS / "validate_answer.py"
ANSWER = {"answer": "p99 is 12.5 ms.", "deliverable": None, "repro": "true",
          "claims": [{"id": "c1", "metric": "p99", "value": 12.5, "condition": "x",
                      "evidence": "ev.json"}]}


def run(script, *args, env=None, stdin=None):
    e = {**os.environ, **covsite_env(), **(env or {})}
    return subprocess.run([*tool_argv(script), *args], capture_output=True,
                          text=True, env=e, input=stdin)


class StudyDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.study = self.tmp / "case-1" / "s1"
        self.study.mkdir(parents=True)
        (self.study / "question.md").write_text("# s1\n")
        (self.study / "ev.json").write_text('{"p99": 12.5}')

    def draft(self, data=ANSWER):
        d = self.study / "draft"
        d.mkdir(exist_ok=True)
        (d / "answer.json").write_text(json.dumps(data))
        return hashlib.sha256((d / "answer.json").read_bytes()).hexdigest()

    def go_item(self):
        """The owner's inbox go for the current draft, through G3's card."""
        s = G.subject("draft", self.study / "draft" / "answer.json")
        inbox = self.tmp / "inbox"
        path, _ = G.write_item(s, inbox)
        a = IB.answer_path_in(inbox, path.stem)
        a.parent.mkdir(parents=True, exist_ok=True)
        a.write_text(f"item: {path.stem}\nchoice: go\ncode: {s.code}\nwho: owner\n")
        return s, path

    def review(self, sha, **over):
        """A review record from a passing G3 check, written by hand so a test
        can spoil one field."""
        s, path = self.go_item()
        check = G.check_item(s, path)
        rec = R.from_check(self.study, name="s1", file=Path("draft/answer.json"),
                           check=check, item=path, at="2026-11-23T10:00:00Z")
        rec.update(over)
        p = R.record_path(self.study, "draft", sha)
        p.parent.mkdir(exist_ok=True)
        p.write_text(json.dumps(rec))
        return p


class States(StudyDir):
    def test_missing_status_reads_unknown_not_planning(self):
        r = run(STATUS, "--study", str(self.study), "show", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["state"], "unknown")
        self.assertFalse((self.study / "status.json").exists())   # show writes nothing

    def test_moves_and_ends(self):
        SS.write_initial(self.study)
        self.assertEqual(SS.read(self.study)["state"], "planning")
        r = run(STATUS, "--study", str(self.study), "set", "running", "--by", "agent")
        self.assertEqual(r.returncode, 0, r.stderr)
        again = run(STATUS, "--study", str(self.study), "set", "running", "--by", "agent")
        self.assertEqual(again.returncode, 0)
        self.assertIn("unchanged", again.stdout)
        self.assertEqual(len(SS.read(self.study)["history"]), 2)
        r = run(STATUS, "--study", str(self.study), "set", "no_answer")
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs --reason", r.stderr)
        r = run(STATUS, "--study", str(self.study), "set", "no_answer", "--reason",
                "the metric was never recorded")
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = SS.read(self.study)
        self.assertEqual((rec["state"], rec["reason"]),
                         ("no_answer", "the metric was never recorded"))
        r = run(STATUS, "--study", str(self.study), "set", "running")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ended", r.stderr)

    def test_pushback_is_told_apart_from_running(self):
        SS.move(self.study, "pushback", reason="unfalsifiable as posed")
        rec = SS.read(self.study)
        self.assertEqual(rec["state"], "pushback")
        self.assertIn(rec["state"], SS.ENDED)

    def test_answered_only_through_finalize(self):
        r = run(STATUS, "--study", str(self.study), "set", "answered")
        self.assertEqual(r.returncode, 1)
        self.assertIn("finalize_answer.py", r.stderr)

    def test_draft_review_records_the_draft_hash(self):
        with self.assertRaises(SS.StatusError):
            SS.move(self.study, "draft_review")
        sha = self.draft()
        rec, _ = SS.move(self.study, "draft_review")
        self.assertEqual(rec["history"][-1]["draft_sha256"], sha)
        # A reworked draft is a new draft_review entry.
        sha2 = self.draft({**ANSWER, "answer": "p99 is 12.5 ms at 4 req/s."})
        rec, changed = SS.move(self.study, "draft_review")
        self.assertTrue(changed)
        self.assertEqual(rec["history"][-1]["draft_sha256"], sha2)

    def test_bad_moves_and_bad_files(self):
        SS.write_initial(self.study)
        with self.assertRaisesRegex(SS.StatusError, "unknown state"):
            SS.move(self.study, "done")
        SS.move(self.study, "running")
        with self.assertRaisesRegex(SS.StatusError, "already running"):
            SS.move(self.study, "running", reason="other")
        (self.study / "status.json").write_text("[]")
        r = run(STATUS, "--study", str(self.study), "show")
        self.assertEqual(r.returncode, 2)
        r = run(STATUS, "--study", str(self.tmp / "nope"), "show")
        self.assertEqual(r.returncode, 2)


class Finalize(StudyDir):
    """An old study (decision 5): no runtime DB can be told for it, so its
    draft's go is the review record an older runtime wrote in reviews/,
    checked as before (G3's check must pass for it again)."""

    def test_refused_without_a_review_record(self):
        sha = self.draft()
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 1)
        self.assertIn("no draft go is recorded", r.stderr)
        self.assertIn(sha[:16], r.stderr)
        self.assertFalse((self.study / "final").exists())

    def test_show_draft_names_the_hash_and_record_path(self):
        sha = self.draft()
        r = run(FINALIZE, "--study", str(self.study), "--show-draft")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["sha256"], sha)
        s = G.subject("draft", self.study / "draft" / "answer.json")
        self.assertEqual((out["short_code"], out["subject_digest"], out["go_kind"]),
                         (s.code, s.digest, "draft"))
        self.assertNotIn("review_record", out)

    def test_copies_the_exact_reviewed_draft_and_sets_answered(self):
        sha = self.draft()
        SS.write_initial(self.study)
        SS.move(self.study, "draft_review")
        self.review(sha)
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["copied"])
        self.assertIn("G3 go check passed again", out["note"])
        final = self.study / "final" / "answer.json"
        self.assertEqual(final.read_bytes(), (self.study / "draft" / "answer.json").read_bytes())
        st = SS.read(self.study)
        self.assertEqual(st["state"], "answered")
        self.assertEqual(st["history"][-1]["draft_sha256"], sha)
        self.assertEqual(st["history"][-1]["by"], "owner")
        # The final answer validates like any other.
        v = run(VALIDATOR, str(final))
        self.assertEqual(v.returncode, 0, v.stderr)
        # Twice: nothing copied, nothing changed.
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertFalse(out["copied"] or out["status_changed"])
        self.assertEqual(len(SS.read(self.study)["history"]), 3)

    def test_draft_edited_after_review_is_refused(self):
        sha = self.draft()
        self.review(sha)
        self.draft({**ANSWER, "answer": "p99 is 99 ms."})
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 1)
        self.assertIn("no draft go is recorded", r.stderr)
        self.assertFalse((self.study / "final").exists())

    def test_a_record_with_the_wrong_hash_or_decision_is_refused(self):
        sha = self.draft()
        p = self.review(sha, sha256="f" * 64)
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 1)
        self.assertIn("changed after the review", r.stderr)
        self.assertIn("sha256", r.stderr)
        for over, words in (({"decision": "rework"}, "decision"), ({"who": ""}, "who"),
                            ({"source": "email"}, "source"), ({"study": "s2"}, "study"),
                            ({"short_code": "XYZ"}, "short_code"), ({"at": None}, "at"),
                            ({"sha256": "nothex"}, "64 lowercase hex")):
            self.review(sha, **over)
            r = run(FINALIZE, "--study", str(self.study))
            self.assertEqual(r.returncode, 1, over)
            self.assertIn(words, r.stderr, over)
        p.write_text("[]")
        self.assertEqual(run(FINALIZE, "--study", str(self.study)).returncode, 1)
        p.write_text("{bad")
        self.assertEqual(run(FINALIZE, "--study", str(self.study)).returncode, 1)
        self.assertFalse((self.study / "final").exists())

    def test_never_overwrites_a_different_final(self):
        sha = self.draft()
        self.review(sha)
        (self.study / "final").mkdir()
        (self.study / "final" / "answer.json").write_text("{}")
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 1)
        self.assertIn("never overwritten", r.stderr)
        self.assertEqual((self.study / "final" / "answer.json").read_text(), "{}")

    def test_an_ended_study_is_not_finalized(self):
        sha = self.draft()
        self.review(sha)
        SS.move(self.study, "denied", reason="the owner said no")
        r = run(FINALIZE, "--study", str(self.study))
        self.assertEqual(r.returncode, 1)
        self.assertIn("ended (denied)", r.stderr)

    def test_no_draft(self):
        self.assertEqual(run(FINALIZE, "--study", str(self.study)).returncode, 1)
        self.assertEqual(run(FINALIZE, "--study", str(self.study), "--show-draft")
                         .returncode, 1)
        self.assertEqual(run(FINALIZE, "--study", str(self.tmp / "x")).returncode, 2)

    def test_g3_check_must_pass_again(self):
        sha = self.draft()
        p = self.review(sha)
        rec = json.loads(p.read_text())
        answer = IB.answer_path_in(Path(rec["item"]).parent, rec["check"]["item_id"])
        good = answer.read_text()
        # The owner's answer changed to a no: G3 refuses, so the record does.
        answer.write_text(good.replace("choice: go", "choice: no"))
        with self.assertRaisesRegex(FA.Refused, "G3's go check refuses it now"):
            FA.finalize(self.study)
        answer.write_text(good)
        # The item was edited after the go.
        item = Path(rec["item"])
        text = item.read_text()
        item.write_text(text + "x")
        with self.assertRaisesRegex(FA.Refused, "refuses it now"):
            FA.finalize(self.study)
        item.write_text(text)
        # A record whose fields don't match its own check is refused.
        for over, words in (({"who": "someone else"}, "who"),
                            ({"short_code": "0123456789ab"}, "short_code"),
                            ({"check": {}}, "passing G3 go-check"),
                            ({"kind": "rung0"}, "kind"),
                            ({"item": None}, "item: required")):
            with self.subTest(over=over):
                self.review(sha, **over)
                with self.assertRaisesRegex(FA.Refused, words):
                    FA.finalize(self.study)
        self.assertFalse((self.study / "final").exists())
        # The good record still works.
        self.review(sha)
        self.assertTrue(FA.finalize(self.study)["copied"])

    def test_a_chat_go_needs_its_quote(self):
        sha = self.draft()
        s = G.subject("draft", self.study / "draft" / "answer.json")
        check = G.check_chat(s, quote=f"go {s.code}", who="owner")
        rec = R.from_check(self.study, name="s1", file=Path("draft/answer.json"),
                           check=check, quote=f"go {s.code}")
        rp = R.write(self.study, rec)
        self.assertEqual(rp, R.record_path(self.study, "draft", sha))
        for over in ({"quote": "go"}, {"quote": f"go {s.code}, really"}):
            with self.subTest(over=over):
                rp.write_text(json.dumps({**rec, **over}))
                with self.assertRaises(FA.Refused):
                    FA.finalize(self.study)
        rp.write_text(json.dumps(rec))
        with mock.patch.dict(os.environ, {"ASCENDER_UNATTENDED": "1"}):
            with self.assertRaisesRegex(FA.Refused, "unattended"):
                FA.finalize(self.study)
        with mock.patch.dict(os.environ, {"ASCENDER_UNATTENDED": ""}):
            self.assertTrue(FA.finalize(self.study)["copied"])


class GoStudy(G1.Base):
    """A study with a study.json, so it has a runtime DB in the workspace's
    runs/, and a draft answer."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.outside().returncode, 0)
        self.study = self.cases / "case-1" / "s1"
        (self.study / "ev.json").write_text('{"p99": 12.5}')
        d = self.study / "draft"
        d.mkdir(exist_ok=True)
        (d / "answer.json").write_text(json.dumps(ANSWER))
        self.sha = hashlib.sha256((d / "answer.json").read_bytes()).hexdigest()

    def go_item(self, header=None):
        s = G.subject("draft", self.study / "draft" / "answer.json")
        inbox = self.tmp / "inbox"
        path, _ = G.write_item(s, inbox, header={"case_id": "case-1"} if header is None
                               else header)
        a = IB.answer_path_in(inbox, path.stem)
        a.parent.mkdir(parents=True, exist_ok=True)
        a.write_text(f"item: {path.stem}\nchoice: go\ncode: {s.code}\nwho: owner\n")
        return s, path

    def fin(self, *args, env=None):
        return run(FINALIZE, "--study", str(self.study), *args,
                   env={**self.env, **(env or {})})


@unittest.skipUnless(G1.HAVE_YAML, "PyYAML not installed")
class RecordGo(GoStudy):
    """`--record-go --case` records the draft's go as used, for one case, in
    the study's runtime DB (runtime/goes.py); finalize reads that row."""

    def test_record_go_from_the_inbox_then_finalize(self):
        s, path = self.go_item()
        r = self.fin("--record-go", "--item", str(path))
        self.assertEqual(r.returncode, 2)
        self.assertIn("--case", r.stderr)
        r = self.fin("--record-go", "--item", str(path), "--case", "case-1")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["source"], out["who"], out["sha256"], out["case_id"]),
                         ("inbox", "owner", self.sha, "case-1"))
        (row,) = goes.list_used(self.study)
        self.assertEqual((row["go_id"], row["item_id"], row["kind"]),
                         (out["go_id"], path.stem, "draft"))
        self.assertFalse((self.study / "reviews").exists())     # no review record now
        # Used once: the same answer again is refused.
        r = self.fin("--record-go", "--item", str(path), "--case", "case-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already used", r.stderr)
        # Finalize on another go than the one recorded: refused, nothing copied.
        r = self.fin("--go", "go-0000000000000000")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not a draft go", r.stderr)
        self.assertFalse((self.study / "final").exists())
        # The row lets the draft become final; the study's history names it.
        r = self.fin("--go", row["go_id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["copied"])
        self.assertEqual((out["go"]["go_id"], out["go"]["legacy"]), (row["go_id"], False))
        self.assertIn("G3 go check passed again", out["note"])
        self.assertEqual(SS.read(self.study)["history"][-1]["go"], row["go_id"])
        # The row is re-checked: a changed answer file is refused.
        a = IB.answer_path_in(path.parent, path.stem)
        a.write_text(a.read_text().replace("choice: go", "choice: no"))
        with self.assertRaisesRegex(FA.Refused, "refuses it now"):
            FA.finalize(self.study)

    def test_a_chat_go_needs_its_code_and_who(self):
        s = G.subject("draft", self.study / "draft" / "answer.json")
        r = self.fin("--record-go", "--quote", "go 000000000000", "--who", "owner",
                     "--case", "case-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("short code", r.stderr)
        r = self.fin("--record-go", "--quote", f"go {s.code}", "--case", "case-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--who", r.stderr)
        self.assertEqual(self.fin("--record-go", "--case", "case-1").returncode, 2)
        self.assertEqual(goes.list_used(self.study), [])
        off = {"ASCENDER_UNATTENDED": ""}
        r = self.fin("--record-go", "--quote", f"go {s.code}", "--who", "owner",
                     "--case", "case-1", env=off)
        self.assertEqual(r.returncode, 0, r.stderr)
        # A chat go recorded attended: finalize accepts it attended only.
        with self.assertRaisesRegex(FA.Refused, "unattended"):
            FA.finalize(self.study, env={"ASCENDER_UNATTENDED": "1"})
        self.assertTrue(FA.finalize(self.study, env=off)["copied"])

    def test_an_inbox_go_names_the_one_case_it_is_for(self):
        for header, words in (({}, "is for finding None"),
                              ({"case_id": "case-2"}, "is for finding 'case-2'")):
            with self.subTest(header=header):
                _, path = self.go_item(header=header)
                r = self.fin("--record-go", "--item", str(path), "--case", "case-1")
                self.assertEqual(r.returncode, 1)
                self.assertIn(words, r.stderr)
                path.unlink()
        self.assertEqual(goes.list_used(self.study), [])

    def test_an_old_review_record_counts_only_for_a_go_given_before(self):
        """This study has a runtime DB. A review record dated before the DB
        got the go record is still proof (decision 5); one dated after is
        not: the go must be used through the go record."""
        s, path = self.go_item()
        check = G.check_item(s, path)
        st = goes.open_store(goes.db_path(self.study))     # the DB, as a launch makes it
        st.close()
        for at, ok in (("2026-11-01T10:00:00Z", True), ("2099-01-01T00:00:00Z", False)):
            with self.subTest(at=at):
                rec = R.from_check(self.study, name="s1", file=Path("draft/answer.json"),
                                   check=check, item=path, at=at)
                rp = R.record_path(self.study, "draft", self.sha)
                rp.parent.mkdir(exist_ok=True)
                rp.write_text(json.dumps(rec))
                if ok:
                    out = goes.require(self.study, kind="draft",
                                       file=Path("draft/answer.json"))
                    self.assertEqual((out["legacy"], out["review"], out["who"]),
                                     (True, str(rp), "owner"))
                    # The go that old record used is never used again.
                    r = self.fin("--record-go", "--item", str(path), "--case", "case-1")
                    self.assertEqual(r.returncode, 1)
                    self.assertIn("already used", r.stderr)
                    self.assertEqual(goes.list_used(self.study), [])
                else:
                    with self.assertRaisesRegex(goes.GoError, "proof only for a go given "
                                                "before"):
                        goes.require(self.study, kind="draft",
                                     file=Path("draft/answer.json"))


@unittest.skipUnless(G1.HAVE_YAML, "PyYAML not installed")
class RecordGoUi(GoStudy):
    """A go typed on the owner's local page (`--source ui`): the same rules
    as chat."""

    def test_record_go_source_ui_and_its_recheck(self):
        s = G.subject("draft", self.study / "draft" / "answer.json")
        attended = {"ASCENDER_UNATTENDED": ""}
        r = self.fin("--record-go", "--quote", s.code, "--who", "owner", "--source", "ui",
                     "--case", "case-1", env=attended)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["source"], out["sha256"]), ("ui", self.sha))
        (row,) = goes.list_used(self.study)
        self.assertEqual(row["source"], "ui")
        # The recorded re-check accepts it, and finalize uses it.
        self.assertTrue(FA.finalize(self.study, env=attended)["copied"])

    def test_record_go_source_ui_refusals(self):
        s, path = self.go_item()
        r = self.fin("--record-go", "--item", str(path), "--source", "ui", "--case", "case-1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--quote only", r.stderr)
        r = self.fin("--record-go", "--quote", "go", "--who", "owner", "--source", "ui",
                     "--case", "case-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("short code", r.stderr)
        r = self.fin("--record-go", "--quote", s.code, "--who", "owner", "--source", "ui",
                     "--case", "case-1", env={"ASCENDER_UNATTENDED": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("unattended", r.stderr)
        self.assertEqual(goes.list_used(self.study), [])


class HandScore(StudyDir):
    def scores(self, **over):
        s = {iid: {"score": 2, "note": "fine"} for iid, _ in HS.ITEMS}
        s.update(over)
        return s

    def test_eleven_items_from_json(self):
        self.assertEqual(len(HS.ITEMS), 11)
        p = self.tmp / "s.json"
        p.write_text(json.dumps(self.scores(apparatus={"score": "N/A",
                                                       "note": "code reading only"},
                                            repro={"score": 1, "note": "partly"})))
        r = run(HAND, "--study", str(self.study), "--scores", str(p), "--by", "owner")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads((self.study / "hand-score.json").read_text())
        self.assertEqual([i["id"] for i in out["items"]], [i for i, _ in HS.ITEMS])
        self.assertEqual((out["total"], out["max"], out["n_na"]), (19, 20, 1))
        self.assertEqual(out["scored_by"], "owner")
        before = (self.study / "hand-score.json").read_bytes()
        r = run(HAND, "--study", str(self.study), "--scores", str(p), "--by", "owner")
        self.assertIn("unchanged", r.stdout)
        self.assertEqual((self.study / "hand-score.json").read_bytes(), before)

    def test_missing_or_blank_rows_are_refused_never_zero(self):
        s = self.scores()
        del s["caveats"]
        s["claims"] = {"score": "", "note": "x"}
        s["guards"] = {"score": "N/A", "note": ""}
        r = run(HAND, "--study", str(self.study), "--scores", "-", stdin=json.dumps(s))
        self.assertEqual(r.returncode, 1)
        for w in ("caveats: missing", "claims: score", "guards: needs a one-line note"):
            self.assertIn(w, r.stderr)
        self.assertFalse((self.study / "hand-score.json").exists())
        r = run(HAND, "--study", str(self.study), "--scores", "-",
                stdin=json.dumps({**self.scores(), "extra": {"score": 1, "note": "x"}}))
        self.assertIn("unknown item", r.stderr)
        r = run(HAND, "--study", str(self.study), "--scores", "-", stdin="[1]")
        self.assertEqual(r.returncode, 1)
        r = run(HAND, "--study", str(self.study), "--scores", "-", stdin="{x")
        self.assertEqual(r.returncode, 1)

    def test_from_the_scaffolded_markdown(self):
        tmpl = (REPO / "skills" / "investigation" / "assets" / "hand-score.md.tmpl").read_text()
        md = tmpl
        for _, label in HS.ITEMS:
            row = f"| {label} | | |" if label != "Method plan" else \
                "| Method plan (right in hindsight?) | | |"
            self.assertIn(row, md, label)
            filled = row.replace("| | |", "| 1 | ok |")
            md = md.replace(row, filled)
        (self.study / "hand-score.md").write_text(md)
        r = run(HAND, "--study", str(self.study), "--from-md")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads((self.study / "hand-score.json").read_text())
        self.assertEqual((out["total"], out["max"]), (11, 22))
        # The unfilled template is refused row by row.
        (self.study / "hand-score.md").write_text(tmpl)
        r = run(HAND, "--study", str(self.study), "--from-md")
        self.assertEqual(r.returncode, 1)
        self.assertIn("method_plan: score", r.stderr)
        os.remove(self.study / "hand-score.md")
        self.assertEqual(run(HAND, "--study", str(self.study), "--from-md").returncode, 1)


@unittest.skipUnless(G1.HAVE_YAML, "PyYAML not installed")
class Parent(G1.Base):
    def test_follow_up_names_its_parent_and_starts_planning(self):
        self.assertEqual(self.outside().returncode, 0)
        parent = self.cases / "case-1" / "s1"
        self.assertEqual(SS.read(parent)["state"], "planning")
        r = self.ns("--slug", "s2", "--location", str(self.cases / "case-1"),
                    "--target", str(self.wt), "--parent", str(parent))
        self.assertEqual(r.returncode, 0, r.stderr)
        child = self.cases / "case-1" / "s2"
        data = json.loads((child / "study.json").read_text())
        self.assertEqual(data["parent"], {"name": "s1", "path": str(parent),
                                          "repo_name": "router"})
        self.assertIn("follows up `s1`", (child / "question.md").read_text())
        again = self.ns("--slug", "s2", "--location", str(self.cases / "case-1"),
                        "--target", str(self.wt), "--parent", str(parent))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("exists", again.stdout)

    def test_parent_must_be_a_study_and_needs_location(self):
        r = self.ns("--slug", "s2", "--location", str(self.cases), "--target", str(self.wt),
                    "--parent", str(self.tmp))
        self.assertEqual(r.returncode, 2)
        self.assertIn("not a study", r.stderr)
        r = self.ns("--slug", "s2", "--parent", str(self.tmp), cwd=self.main)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--parent needs --location", r.stderr)


@unittest.skipUnless(G1.HAVE_YAML, "PyYAML not installed")
class OldStudies(G1.Base):
    def test_old_scaffold_has_no_status_and_final_validates_without_review(self):
        r = self.ns("--slug", "old", "--tracking", "untracked", cwd=self.main)
        self.assertEqual(r.returncode, 0, r.stderr)
        study = self.main / "investigations" / "old"
        self.assertFalse((study / "status.json").exists())
        self.assertEqual(SS.read(study)["state"], "unknown")
        (study / "ev.json").write_text('{"p99": 12.5}')
        (study / "final").mkdir()
        (study / "final" / "answer.json").write_text(json.dumps(ANSWER))
        v = run(VALIDATOR, str(study / "final" / "answer.json"))
        self.assertEqual(v.returncode, 0, v.stderr)


if __name__ == "__main__":
    unittest.main()
