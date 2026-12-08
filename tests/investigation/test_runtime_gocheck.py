"""One check for every approval that is not a launch (Ascender plan G3).

A plan approval, a draft answer becoming final, and filing an issue use the
same card, short code and answer format as a launch, checked by one
stateless command. The kind is part of the code, so a plan's code can never
approve a launch. The check keeps no memory: the same good answer passes
every time, and the caller keeps "used once".
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from . import _runtime_util  # noqa: E402,F401
from ascender.investigation.runtime import gocheck as G  # noqa: E402
from ascender import inbox as IB  # noqa: E402
from ascender.investigation.runtime import unattended as U  # noqa: E402
from ascender.investigation.runtime.canonical import short_code  # noqa: E402
from ascender.investigation.runtime.cli import main  # noqa: E402

ON = {U.ENV: "1"}
OFF = {n: "" for n in U.NAMES}


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.inbox = self.tmp / "ws" / "inbox"
        self.inbox.mkdir(parents=True)
        self.plan = self.tmp / "plan.md"
        self.plan.write_text("# Plan\n\n1. Read the code.\n2. Ask for a Nous run.\n")
        env = mock.patch.dict(os.environ, OFF)
        env.start()
        self.addCleanup(env.stop)

    def item(self, kind="plan", subject=None, **kw):
        s = G.subject(kind, subject or self.plan)
        path, written = G.write_item(s, self.inbox, **kw)
        return s, path

    def answer(self, s, path, *, choice="go", who="Avery", code=None):
        iid = path.stem
        a = IB.answer_path_in(self.inbox, iid)
        a.parent.mkdir(exist_ok=True)
        a.write_text(f"item: {iid}\nchoice: {choice}\ncode: {code or s.code}\n"
                     f"who: {who}\n")
        return a


class Codes(Base):
    def test_kind_is_part_of_the_code(self):
        d = IB.sha256_hex(self.plan.read_bytes())
        codes = {k: G.kind_code(k, d) for k in G.KINDS}
        self.assertEqual(len(set(codes.values())), len(G.KINDS))
        self.assertIn("rung3", G.KINDS)          # G6's rung 3 hand-off
        # A launch's code is the material digest's own short code; no other
        # kind's code equals it for the same digest.
        self.assertNotIn(short_code(d), codes.values())
        for c in codes.values():
            self.assertRegex(c, r"^[0-9a-f]{12}$")
        with self.assertRaises(G.GoCheckError):
            G.kind_code("launch", d)

    def test_card_is_stable_and_names_the_file(self):
        s = G.subject("draft", self.plan, name="final/answer.json")
        card = G.render_card(s)
        self.assertEqual(card, G.render_card(G.subject("draft", self.plan,
                                                       name="final/answer.json")))
        self.assertIn(s.digest, card)
        self.assertIn(f"**{s.code}**", card)
        self.assertIn("It approves no launch", card)
        self.plan.write_text("changed")
        self.assertNotEqual(G.subject("draft", self.plan).code, s.code)


class InboxCheck(Base):
    def test_good_answer_passes_and_passes_again(self):
        s, path = self.item(header={"case_id": "c-1"})
        a = self.answer(s, path)
        out = G.check_item(s, path)
        self.assertEqual((out["ok"], out["kind"], out["source"], out["who"]),
                         (True, "plan", "inbox", "Avery"))
        self.assertEqual(out["item_id"], path.stem)
        self.assertEqual(out["answer_digest"], IB.sha256_hex(a.read_bytes()))
        # Stateless: a second check gives the same answer; "used once" is the
        # caller's job, and the check says so.
        self.assertEqual(G.check_item(s, path), out)
        self.assertIn("record it yourself", out["used_once"])

    def test_write_is_safe_to_run_twice(self):
        s, path = self.item()
        data = path.read_bytes()
        again, written = G.write_item(s, self.inbox)
        self.assertEqual((again, written), (path, False))
        self.assertEqual(path.read_bytes(), data)
        self.assertFalse((self.inbox / "answers").exists())

    def test_a_plan_code_does_not_pass_for_another_kind(self):
        s, path = self.item("plan")
        self.answer(s, path)
        for kind in ("draft", "issue"):
            with self.subTest(kind):
                with self.assertRaisesRegex(G.GoCheckError, "not this file's approval"):
                    G.check_item(G.subject(kind, self.plan), path)
        # An answer carrying the plan's code for a draft item is refused too.
        d, dpath = self.item("draft")
        self.answer(d, dpath, code=s.code)
        with self.assertRaisesRegex(G.GoCheckError, "not this card's short code"):
            G.check_item(d, dpath)

    def test_a_changed_subject_or_item_is_refused(self):
        s, path = self.item()
        self.answer(s, path)
        good = path.read_text()
        path.write_text(good.replace(s.digest, IB.sha256_hex(b"another file")))
        with self.assertRaisesRegex(G.GoCheckError, "down to the last character"):
            G.check_item(s, path)                        # the card's digest changed
        path.write_text(good.replace("## How to answer", "## How to answer\n\nok"))
        with self.assertRaisesRegex(G.GoCheckError, "down to the last character"):
            G.check_item(s, path)
        path.write_text(good)
        self.plan.write_text(self.plan.read_text() + "3. Launch it all.\n")
        with self.assertRaisesRegex(G.GoCheckError, "not this file's approval"):
            G.check_item(G.subject("plan", self.plan), path)  # the plan changed

    def test_a_card_body_edit_is_caught(self):
        s, path = self.item()
        self.answer(s, path)
        good = path.read_text()
        path.write_text(good.replace("- size:", "- Size:"))
        with self.assertRaisesRegex(G.GoCheckError, "down to the last character"):
            G.check_item(s, path)

    def test_bad_answers(self):
        s, path = self.item()
        cases = [dict(choice="no"), dict(who=""), dict(code="0" * 12)]
        for kw in cases:
            with self.subTest(kw):
                self.answer(s, path, **kw)
                with self.assertRaises(G.GoCheckError):
                    G.check_item(s, path)
        IB.answer_path_in(self.inbox, path.stem).unlink()
        with self.assertRaisesRegex(G.GoCheckError, "does not exist"):
            G.check_item(s, path)

    def test_renamed_item_is_refused(self):
        s, path = self.item()
        self.answer(s, path)
        moved = path.with_name("other.md")
        path.rename(moved)
        with self.assertRaisesRegex(G.GoCheckError, "renamed"):
            G.check_item(s, moved)

    def test_bad_header(self):
        s, path = self.item()
        for bad in ("no header at all\n", "---\nschema: x\n", "---\nnot json here\n---\n",
                    "---\nschema: {bad\n---\n"):
            with self.subTest(bad):
                path.write_text(bad)
                with self.assertRaises(G.GoCheckError):
                    G.check_item(s, path)
        path.write_bytes(b"\xff\xfe")
        with self.assertRaisesRegex(G.GoCheckError, "UTF-8"):
            G.check_item(s, path)


class ChatCheck(Base):
    def test_chat(self):
        s = G.subject("issue", self.plan)
        out = G.check_chat(s, quote=f"go {s.code}", who="Avery")
        self.assertEqual((out["source"], out["who"]), ("chat", "Avery"))
        for kw in (dict(quote=None, who="K"), dict(quote="go", who="K"),
                   dict(quote=f"go {s.code}", who=" ")):
            with self.subTest(kw):
                with self.assertRaises(G.GoCheckError):
                    G.check_chat(s, **kw)


class UiCheck(Base):
    """A go the owner typed into their local page (`ascender ui`): chat's
    checks, recorded as source ui."""

    def test_ui_passes_with_source_ui(self):
        for kind in ("plan", "draft", "issue"):
            s = G.subject(kind, self.plan)
            with self.subTest(kind=kind):
                out = G.check_chat(s, quote=s.code, who="Avery", source="ui")
                self.assertEqual((out["ok"], out["source"], out["who"], out["short_code"]),
                                 (True, "ui", "Avery", s.code))
                self.assertIn("quote_digest", out)
                # Same text from chat: same digest, other source.
                chat = G.check_chat(s, quote=s.code, who="Avery")
                self.assertEqual(chat["source"], "chat")
                self.assertEqual(chat["quote_digest"], out["quote_digest"])

    def test_ui_refusals(self):
        s = G.subject("plan", self.plan)
        other = G.subject("draft", self.plan)
        for kw in (dict(quote=None, who="K"), dict(quote="go", who="K"),
                   dict(quote=other.code, who="K"),        # another kind's code
                   dict(quote=s.code, who=" "), dict(quote=s.code, who=None)):
            with self.subTest(kw):
                with self.assertRaises(G.GoCheckError):
                    G.check_chat(s, source="ui", **kw)
        with self.assertRaisesRegex(G.GoCheckError, "--source must be one of"):
            G.check_chat(s, quote=s.code, who="K", source="inbox")

    def test_ui_refused_unattended_like_chat(self):
        h = self.tmp / "handoff.json"
        h.write_text(json.dumps({
            "schema": G.HANDOFF_SCHEMA, "name": "alg", "image": "reg/epp:1",
            "evidence": {"cost": {"estimate": "one run", "amount": 4,
                                  "unit": "GPU-hours"}}}))
        for name in U.NAMES:
            with mock.patch.dict(os.environ, {**OFF, name: "1"}):
                for kind, subj in (("plan", self.plan), ("draft", self.plan),
                                   ("issue", self.plan), ("rung3", h)):
                    s = G.subject(kind, subj)
                    with self.subTest(flag=name, kind=kind):
                        with self.assertRaisesRegex(G.GoCheckError, "unattended"):
                            G.check_chat(s, quote=s.code, who="K", source="ui")
                s = G.subject("rung3", h)
                with self.subTest(flag=name, recorded=True):
                    with self.assertRaisesRegex(G.GoCheckError, "nobody is there"):
                        G.check_chat(s, quote=s.code, who="K", source="ui",
                                     recorded=True)

    def test_cli_source_ui(self):
        s = G.subject("plan", self.plan)
        rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                           "--quote", s.code, "--who", "Avery", "--source", "ui")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["source"], "ui")
        rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                           "--quote", "no code", "--who", "Avery", "--source", "ui")
        self.assertEqual(rc, 1)
        self.assertIn("short code", err)
        with mock.patch.dict(os.environ, ON):
            rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                               "--quote", s.code, "--who", "Avery", "--source", "ui")
        self.assertEqual(rc, 1)
        self.assertIn("unattended", err)

    def test_cli_ui_with_item_is_a_usage_error(self):
        s, path = self.item("plan")
        self.answer(s, path)
        rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                           "--item", str(path), "--source", "ui")
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("--quote only", err)
        with self.assertRaises(SystemExit):
            cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                "--quote", s.code, "--who", "K", "--source", "inbox")


class Unattended(Base):
    def test_chat_and_issue_refused_inbox_plan_and_draft_allowed(self):
        with mock.patch.dict(os.environ, ON):
            for kind in ("plan", "draft", "issue"):
                s = G.subject(kind, self.plan)
                with self.subTest(kind=kind, source="chat"):
                    with self.assertRaisesRegex(G.GoCheckError, "unattended"):
                        G.check_chat(s, quote=f"go {s.code}", who="K")
            for kind in ("plan", "draft"):
                s, path = self.item(kind)
                self.answer(s, path)
                with self.subTest(kind=kind, source="inbox"):
                    self.assertTrue(G.check_item(s, path)["ok"])
            s, path = self.item("issue")
            self.answer(s, path)
            with self.assertRaisesRegex(G.GoCheckError, "never files"):
                G.check_item(s, path)

    def handoff(self):
        h = self.tmp / "handoff.json"
        h.write_text(json.dumps({
            "schema": G.HANDOFF_SCHEMA, "name": "alg", "image": "reg/epp:1",
            "evidence": {"cost": {"estimate": "one test run", "amount": 4,
                                  "unit": "GPU-hours"}}}))
        return h

    def test_rung3_go_refused_from_chat_and_inbox_and_left_unused(self):
        # Owner decision 2026-11-24: rung 3 needs someone present, so an
        # unattended session never accepts its go, not even from the inbox.
        s, path = self.item("rung3", subject=self.handoff())
        a = self.answer(s, path)
        before = {f: (f.read_bytes(), f.stat().st_mtime_ns) for f in (path, a)}
        files = sorted(self.inbox.rglob("*"))
        for name in U.NAMES:
            with mock.patch.dict(os.environ, {**OFF, name: "1"}):
                with self.subTest(flag=name, source="inbox"):
                    with self.assertRaisesRegex(G.GoCheckError,
                                                "Rung 3 needs someone present"):
                        G.check_item(s, path)
                with self.subTest(flag=name, source="chat"):
                    with self.assertRaisesRegex(G.GoCheckError,
                                                "Rung 3 needs someone present"):
                        G.check_chat(s, quote=f"go {path.stem} {s.code}", who="K")
        # The item and its answer are untouched and nothing was added, so an
        # attended session accepts the same go afterwards.
        self.assertEqual({f: (f.read_bytes(), f.stat().st_mtime_ns) for f in (path, a)},
                         before)
        self.assertEqual(sorted(self.inbox.rglob("*")), files)
        out = G.check_item(s, path)
        self.assertEqual((out["ok"], out["kind"], out["source"]), (True, "rung3", "inbox"))

    def test_rung3_cli_refuses_unattended(self):
        s, path = self.item("rung3", subject=self.handoff())
        self.answer(s, path)
        with mock.patch.dict(os.environ, {**OFF, "ASCENDER_UNATTENDED": "1"}):
            rc, out, err = cli("go-check", "--kind", "rung3", "--subject",
                               str(self.tmp / "handoff.json"), "--item", str(path))
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("Rung 3 needs someone present", err)
        self.assertIn("ASCENDER_UNATTENDED is set", err)

    def test_a_recorded_rung3_go_is_rechecked_like_a_plan(self):
        # import_sim2real.py re-checks a go recorded in an attended session;
        # that re-check keeps the plan and draft rules (inbox yes, chat no).
        s, path = self.item("rung3", subject=self.handoff())
        self.answer(s, path)
        with mock.patch.dict(os.environ, ON):
            self.assertTrue(G.check_item(s, path, recorded=True)["ok"])
            with self.assertRaisesRegex(G.GoCheckError, "nobody is there"):
                G.check_chat(s, quote=f"go {path.stem} {s.code}", who="K", recorded=True)


class Cli(Base):
    def test_card_item_and_check(self):
        rc, out, err = cli("go-card", "--kind", "plan", "--subject", str(self.plan))
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, G.render_card(G.subject("plan", self.plan)))
        rc, out, err = cli("go-card", "--kind", "plan", "--subject", str(self.plan),
                           "--inbox", str(self.inbox), "--header", "case_id=c-1")
        self.assertEqual(rc, 0, err)
        o = json.loads(out)
        path = Path(o["item_path"])
        s = G.subject("plan", self.plan)
        self.answer(s, path)
        rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                           "--item", str(path))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["who"], "Avery")
        rc, out, err = cli("go-check", "--kind", "draft", "--subject", str(self.plan),
                           "--item", str(path))
        self.assertEqual(rc, 1)
        self.assertIn("refused", err)
        rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan),
                           "--quote", f"go {s.code}", "--who", "Avery")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["source"], "chat")

    def test_usage(self):
        rc, out, err = cli("go-check", "--kind", "plan", "--subject", str(self.plan))
        self.assertEqual(rc, 2)
        rc, out, err = cli("go-card", "--kind", "plan", "--subject",
                           str(self.tmp / "missing.md"))
        self.assertEqual(rc, 1)
        rc, out, err = cli("go-card", "--kind", "plan", "--subject", str(self.plan),
                           "--inbox", str(self.inbox), "--header", "kind=x")
        self.assertEqual(rc, 1)

    def test_check_opens_no_database(self):
        s, path = self.item()
        self.answer(s, path)
        with mock.patch("ascender.investigation.runtime.cli.open_store") as op:
            rc, out, err = cli("--db", str(self.tmp / "none.sqlite3"), "go-check",
                               "--kind", "plan", "--subject", str(self.plan),
                               "--item", str(path))
        self.assertEqual(rc, 0, err)
        op.assert_not_called()
        self.assertFalse((self.tmp / "none.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
