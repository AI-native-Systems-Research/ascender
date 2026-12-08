"""A go from the inbox (Ascender plan G2, owner decisions A1, A2, A3).

The runtime writes the approval card into an inbox item file and later
reads the owner's answer file itself. It accepts the go only if:

  - the item is byte for byte what the runtime wrote,
  - the answer is a go for that item, with that card's short code and a name,
  - the answer was not used before.

Also here: the chat go must name the card's ID (the repeat-request hole),
every approval records who, and `approvals` lists every approval and what
it led to, including launches made while unattended.
"""
import json
import os
import stat
import unittest
from pathlib import Path
from unittest import mock

import yaml

from . import _runtime_util  # noqa: E402,F401
from ascender.investigation.runtime import approval as AP  # noqa: E402
from ascender import inbox as IB  # noqa: E402
from ascender.investigation.runtime import preparation as P  # noqa: E402
from ascender.investigation.runtime import store as S  # noqa: E402
from ascender.investigation.runtime import supervisor as SV  # noqa: E402
from ascender.investigation.runtime import unattended as U  # noqa: E402
from ascender.investigation.runtime.canonical import short_code  # noqa: E402
from .test_runtime_cli_handlers import Base  # noqa: E402
from .test_runtime_prepare import go  # noqa: E402

ON = {U.ENV: "1"}


def answer(iid, code, *, choice="go", who="Avery", extra=""):
    return (f"item: {iid}\nchoice: {choice}\ncode: {code}\nwho: {who}\n{extra}"
            ).encode("utf-8")


class InboxBase(Base):
    def setUp(self):
        super().setUp()
        self.inbox = self.tmp / "ws" / "inbox"
        self.inbox.mkdir(parents=True)

    def item(self, prep=None, **header):
        prep = prep or self.prepared()
        res = AP.write_inbox_item(self.store, prep, self.inbox, header=header,
                                  env=self.env)
        return prep, res

    def answer_file(self, res, data):
        res.answer_path.parent.mkdir(parents=True, exist_ok=True)
        res.answer_path.write_bytes(data)

    def inbox_go(self, prep, env=None):
        return AP.approve(self.store, prep, code=None, source="inbox", quote=None,
                          env=self.env if env is None else env)


class WriteItem(InboxBase):
    def test_item_fits_the_ascender_inbox_format(self):
        prep, res = self.item(case_id="case-7", pool_id="pool-a")
        text = res.item_path.read_text()
        self.assertTrue(text.startswith("---\n"))
        _, head, body = text.split("---\n", 2)
        h = yaml.safe_load(head)
        self.assertEqual(h["schema"], "inbox-item/1")
        self.assertEqual(h["item_id"], res.item_id)
        self.assertEqual(h["kind"], "launch-approval")
        self.assertEqual(h["choices"], ["go"])
        self.assertEqual(h["answer_file"], f"inbox/answers/{res.item_id}.yaml")
        self.assertEqual(h["prep_id"], prep)
        self.assertEqual(h["short_code"], self.code_for(prep))
        self.assertEqual((h["case_id"], h["pool_id"]), ("case-7", "pool-a"))
        self.assertEqual(res.item_path.name, f"{res.item_id}.md")
        # The card is in the item exactly as prepare wrote it.
        card = (P.prep_dir(self.store, prep) / "card.md").read_text()
        self.assertIn(card.rstrip("\n") + "\n", body)
        self.assertIn("## How to answer", body)
        self.assertIn(f"item: {res.item_id}", body)
        # The runtime writes nothing in answers/.
        self.assertFalse((self.inbox / "answers").exists())

    def test_keeps_a_read_only_copy(self):
        prep, res = self.item()
        row = self.store.get_inbox_item(prep)
        copy = Path(row["copy_path"])
        self.assertEqual(copy.read_bytes(), res.item_path.read_bytes())
        self.assertFalse(os.stat(copy).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        self.assertEqual(row["item_digest"], IB.sha256_hex(copy.read_bytes()))

    def test_safe_to_run_twice(self):
        prep, res = self.item()
        data = res.item_path.read_bytes()
        again = AP.write_inbox_item(self.store, prep, self.inbox, env=self.env)
        self.assertEqual((again.item_id, again.written), (res.item_id, False))
        res.item_path.unlink()                       # lost: written again, same bytes
        again = AP.write_inbox_item(self.store, prep, self.inbox, env=self.env)
        self.assertTrue(again.written)
        self.assertEqual(res.item_path.read_bytes(), data)
        res.item_path.write_bytes(data + b"edited\n")  # changed: refused
        with self.assertRaisesRegex(AP.ApprovalError, "changed after it was written"):
            AP.write_inbox_item(self.store, prep, self.inbox, env=self.env)

    def test_a_lost_copy_is_a_clean_refusal(self):
        prep, res = self.item()
        copy = Path(self.store.get_inbox_item(prep)["copy_path"])
        os.chmod(copy, 0o600)
        copy.unlink()
        with self.assertRaisesRegex(AP.ApprovalError, "can't be read"):
            AP.write_inbox_item(self.store, prep, self.inbox, env=self.env)

    def test_two_writers_at_once_keep_one_item(self):
        # Another writer stores its row between our copy and our insert: we
        # remove our own copy and return theirs, which stays intact.
        prep = self.prepared()
        real_insert = self.store.insert_inbox_item
        theirs = {}

        def racing_insert(*a, **kw):
            self.store.insert_inbox_item = real_insert
            theirs["res"] = AP.write_inbox_item(self.store, prep, self.inbox,
                                                env=self.env)
            return real_insert(*a, **kw)

        self.store.insert_inbox_item = racing_insert
        mine = AP.write_inbox_item(self.store, prep, self.inbox, env=self.env)
        self.assertEqual(mine.item_id, theirs["res"].item_id)
        row = self.store.get_inbox_item(prep)
        copies = sorted(AP.inbox_copy_dir(self.store).glob("*.md"))
        self.assertEqual(copies, [Path(row["copy_path"])])
        self.assertEqual(IB.sha256_hex(mine.item_path.read_bytes()), row["item_digest"])

    def test_not_for_an_approved_preparation(self):
        prep = self.approved()
        with self.assertRaisesRegex(AP.ApprovalError, "already approved"):
            AP.write_inbox_item(self.store, prep, self.inbox, env=self.env)

    def test_headers(self):
        self.assertEqual(IB.parse_headers(["case_id=c1", "pool_id=p 1"]),
                         {"case_id": "c1", "pool_id": "p 1"})
        for bad in (["short_code=x"], ["kind=x"], ["Case=x"], ["case_id"],
                    ["a=1", "a=2"], ["a=two\nlines"]):
            with self.subTest(bad):
                with self.assertRaises(IB.InboxError):
                    IB.parse_headers(bad)

    def test_cli(self):
        prep = self.prepared()
        rc, out, err = self.cli("inbox-item", prep, "--inbox", str(self.inbox),
                                "--header", "case_id=c9")
        self.assertEqual(rc, 0, err)
        o = json.loads(out)
        self.assertTrue(o["written"])
        self.assertTrue(Path(o["item_path"]).is_file())
        rc, out, err = self.cli("inbox-item", prep, "--inbox", str(self.inbox),
                                "--header", "kind=x")
        self.assertEqual(rc, 1)
        self.assertIn("writes that field itself", err)


class ApproveFromInbox(InboxBase):
    def test_good_answer_approves_and_launch_follows(self):
        prep, res = self.item()
        code = self.code_for(prep)
        data = answer(res.item_id, code, extra="note: fine by me\n")
        self.answer_file(res, data)
        a = self.inbox_go(prep)
        row = self.store.get_approval(prep)
        self.assertEqual(row["approval_id"], a.approval_id)
        self.assertEqual((row["source"], row["who"], row["inbox_item"]),
                         ("inbox", "Avery", res.item_id))
        self.assertEqual(row["owner_quote"], data.decode())
        self.assertEqual(row["answer_digest"], IB.sha256_hex(data))
        copy = AP.inbox_copy_dir(self.store) / f"{res.item_id}.answer.yaml"
        self.assertEqual(copy.read_bytes(), data)
        self.assertFalse(os.stat(copy).st_mode & stat.S_IWUSR)
        inv, _, _ = SV.reserve(self.store, prep, env=self.env, inv_id="inv-ib1")
        self.assertEqual(self.store.get_invocation(inv)["state"], SV.RESERVED)
        # Single use: the same answer can't approve again.
        with self.assertRaisesRegex(AP.ApprovalError, "already approved"):
            self.inbox_go(prep)

    def test_cli(self):
        prep, res = self.item()
        self.answer_file(res, answer(res.item_id, self.code_for(prep)))
        rc, out, err = self.cli("approve", prep, "--source", "inbox", "--code", "x")
        self.assertEqual(rc, 1)
        self.assertIn("takes no --code", err)
        rc, out, err = self.cli("approve", prep, "--source", "inbox")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["source"], "inbox")

    def test_no_item_or_no_answer(self):
        prep = self.prepared()
        with self.assertRaisesRegex(AP.ApprovalError, "no inbox item"):
            self.inbox_go(prep)
        prep, res = self.item(prep)
        with self.assertRaisesRegex(AP.ApprovalError, "does not exist"):
            self.inbox_go(prep)
        self.assertIsNone(self.store.get_approval(prep))

    def test_a_changed_item_is_refused(self):
        prep, res = self.item()
        self.answer_file(res, answer(res.item_id, self.code_for(prep)))
        good = res.item_path.read_bytes()
        code = self.code_for(prep).encode()
        changes = [
            good.replace(b"### Limits", b"### limits"),        # one letter in the card
            good.replace(b'choices: ["go"]', b'choices: ["go", "yes"]'),
            good + b"\nAnd one more line.\n",
            good.replace(code, b"0" * 12, 1),
            good.rstrip(b"\n"),
        ]
        for i, bad in enumerate(changes):
            with self.subTest(i):
                self.assertNotEqual(bad, good)
                res.item_path.write_bytes(bad)
                with self.assertRaisesRegex(AP.ApprovalError, "not exactly what the "
                                            "runtime wrote"):
                    self.inbox_go(prep)
        self.assertIsNone(self.store.get_approval(prep))
        res.item_path.write_bytes(good)
        self.inbox_go(prep)

    def test_a_changed_copy_is_refused(self):
        prep, res = self.item()
        self.answer_file(res, answer(res.item_id, self.code_for(prep)))
        copy = Path(self.store.get_inbox_item(prep)["copy_path"])
        os.chmod(copy, 0o644)
        copy.write_bytes(copy.read_bytes() + b"x")
        with self.assertRaisesRegex(AP.ApprovalError, "runtime's copy"):
            self.inbox_go(prep)

    def test_bad_answers_are_refused(self):
        prep, res = self.item()
        code = self.code_for(prep)
        iid = res.item_id
        bad = {
            "wrong code": answer(iid, "0" * 12 if code != "0" * 12 else "1" * 12),
            "upper-case code": answer(iid, code.upper()) if code != code.upper()
            else answer(iid, "x" + code[1:]),
            "other item": answer(iid[:-1] + ("0" if iid[-1] != "0" else "1"), code),
            "says no": answer(iid, code, choice="no"),
            "no choice": f"item: {iid}\ncode: {code}\nwho: K\n".encode(),
            "no name": answer(iid, code, who=""),
            "unknown key": answer(iid, code, extra="approve_all: yes\n"),
            "key twice": answer(iid, code, extra=f"code: {code}\n"),
            "not key-value": answer(iid, code, extra="- go\n"),
            "not utf-8": b"\xff\xfe" + answer(iid, code),
            "too big": answer(iid, code, extra="note: " + "x" * 5000 + "\n"),
        }
        for why, data in bad.items():
            with self.subTest(why):
                self.answer_file(res, data)
                with self.assertRaisesRegex(AP.ApprovalError, "inbox answer refused"):
                    self.inbox_go(prep)
        self.assertIsNone(self.store.get_approval(prep))

    def test_symlinks_are_refused(self):
        prep, res = self.item()
        real = self.tmp / "elsewhere.yaml"
        real.write_bytes(answer(res.item_id, self.code_for(prep)))
        res.answer_path.parent.mkdir(parents=True)
        res.answer_path.symlink_to(real)
        with self.assertRaisesRegex(AP.ApprovalError, "symlink"):
            self.inbox_go(prep)
        res.answer_path.unlink()
        res.answer_path.parent.rmdir()
        other = self.tmp / "other-answers"
        other.mkdir()
        (other / res.answer_path.name).write_bytes(real.read_bytes())
        res.answer_path.parent.symlink_to(other)
        with self.assertRaisesRegex(AP.ApprovalError, "symlink"):
            self.inbox_go(prep)
        self.assertIsNone(self.store.get_approval(prep))

    def test_an_answer_approves_once(self):
        # The store refuses a second approval carrying the same answer digest,
        # whatever preparation it names.
        p1, r1 = self.item()
        data = answer(r1.item_id, self.code_for(p1))
        self.answer_file(r1, data)
        self.inbox_go(p1)
        p2 = self.prepared()
        mdig = self.store.get_preparation(p2)["material_digest"]
        with self.assertRaisesRegex(S.GrantError, "already used"):
            self.store.insert_approval("appr-again", p2, mdig, "inbox", data.decode(),
                                       who="Avery", answer_digest=IB.sha256_hex(data),
                                       env=self.env)

    def test_an_old_answer_does_not_approve_a_repeat(self):
        # Two preparations of the same request have the same short code.
        wid = self.submitted()
        rc, out, err = self.cli("prepare", wid, "--json")
        p1 = json.loads(out)["prep_id"]
        rc, out, err = self.cli("prepare", wid, "--json")
        self.assertEqual(rc, 0, err)
        p2 = json.loads(out)["prep_id"]
        self.assertEqual(self.code_for(p1), self.code_for(p2))
        _, r1 = self.item(p1)
        _, r2 = self.item(p2)
        old = answer(r1.item_id, self.code_for(p1))
        self.answer_file(r1, old)
        self.inbox_go(p1)
        self.answer_file(r2, old)                  # the old answer, copied over
        with self.assertRaisesRegex(AP.ApprovalError, "is for item"):
            self.inbox_go(p2)
        # Chat has the same hole closed: a go must name the card's ID.
        code = self.code_for(p2)
        with self.assertRaisesRegex(AP.ApprovalError, "must name the card's ID"):
            AP.approve(self.store, p2, code=code, source="chat", who="Avery",
                       quote=go(code, p1), env=self.env)
        AP.approve(self.store, p2, code=code, source="chat", who="Avery",
                   quote=go(code, p2), env=self.env)


class Who(InboxBase):
    def test_chat_needs_a_name(self):
        prep = self.prepared()
        code = self.code_for(prep)
        for who in (None, "", "   "):
            with self.subTest(who=who):
                with self.assertRaisesRegex(AP.ApprovalError, "--who is required"):
                    AP.approve(self.store, prep, code=code, source="chat", who=who,
                               quote=go(code, prep), env=self.env)
        rc, out, err = self.cli("approve", prep, "--code", code, "--source", "chat",
                                "--quote", go(code, prep))
        self.assertEqual(rc, 1)
        self.assertIn("--who is required", err)
        AP.approve(self.store, prep, code=code, source="chat", who=" Avery ",
                   quote=go(code, prep), env=self.env)
        self.assertEqual(self.store.get_approval(prep)["who"], "Avery")

    def test_the_database_refuses_an_approval_without_who(self):
        prep = self.prepared()
        mdig = self.store.get_preparation(prep)["material_digest"]
        with self.assertRaisesRegex(Exception, "who is required"):
            with self.store.tx() as c:
                c.execute("INSERT INTO approvals(approval_id, prep_id, material_digest,"
                          " source, owner_quote, approved_at) VALUES (?,?,?,?,?,?)",
                          ("appr-raw", prep, mdig, "chat", "go", S.now()))
        self.assertIsNone(self.store.get_approval(prep))

    def test_card_names_the_id_who_and_inbox(self):
        prep = self.prepared()
        card = (P.prep_dir(self.store, prep) / "card.md").read_text()
        self.assertIn(f"this card's ID **{prep}**", card)
        self.assertIn('--who "<your name>"', card)
        self.assertIn("In the inbox", card)


class Unattended(InboxBase):
    def test_inbox_go_and_launch_allowed_and_listed(self):
        chat = self.approved()                              # attended, from chat
        prep, res = self.item()
        self.answer_file(res, answer(res.item_id, self.code_for(prep)))
        env = {**self.env, **ON}
        self.inbox_go(prep, env=env)
        with self.assertRaisesRegex(AP.ApprovalError, "unattended"):
            AP.approve(self.store, self.prepared(), code="0" * 12, source="chat",
                       who="K", quote="go", env=env)
        inv, _, _ = SV.reserve(self.store, prep, env=env, inv_id="inv-un1")
        rows = {r["prep_id"]: r for r in AP.list_approvals(self.store)}
        self.assertEqual(rows[prep]["launched_unattended"], U.ENV)
        self.assertEqual(rows[prep]["invocation"], inv)
        self.assertEqual((rows[prep]["source"], rows[prep]["who"]), ("inbox", "Avery"))
        self.assertEqual(rows[chat]["source"], "chat")
        self.assertIsNone(rows[chat]["used_at"])
        with mock.patch.dict("os.environ", ON):
            rc, out, err = self.cli("approvals")
        self.assertEqual(rc, 0, err)
        self.assertIn("while unattended (ASCENDER_UNATTENDED)", out)
        self.assertIn("not used yet", out)
        rc, out, err = self.cli("approvals", "--json")
        self.assertEqual(len(json.loads(out)["approvals"]), 2)

    def test_chat_go_launched_unattended_is_listed(self):
        # Owner decision Q4 (2026-11-23): a go given in chat may be launched
        # by a later unattended session, and the list says so.
        chat = self.approved()
        env = {**self.env, **ON}
        inv, _, _ = SV.reserve(self.store, chat, env=env, inv_id="inv-un3")
        rows = {r["prep_id"]: r for r in AP.list_approvals(self.store)}
        self.assertEqual(rows[chat]["source"], "chat")
        self.assertEqual(rows[chat]["launched_unattended"], U.ENV)
        self.assertEqual(rows[chat]["invocation"], inv)

    def test_empty_list(self):
        self.prepared()
        rc, out, err = self.cli("approvals")
        self.assertEqual((rc, out.strip()), (0, "no approvals in this study"))


class AnswerParser(unittest.TestCase):
    def test_reads_values_as_text(self):
        f = IB.parse_answer(b"# my answer\nitem: i-1\nchoice: 'go'\n"
                            b'code: "012345678901"   # quoted\nwho: Avery A.  # me\n'
                            b"note: a # b stays? no, a comment\n")
        self.assertEqual(f, {"item": "i-1", "choice": "go", "code": "012345678901",
                             "who": "Avery A.", "note": "a"})
        self.assertEqual(IB.parse_answer(b"code: 123456789012\n")["code"], "123456789012")
        self.assertEqual(IB.parse_answer(b"who: K#1\n")["who"], "K#1")

    def test_refuses_bad_quotes(self):
        for bad in (b"who: 'Avery\n", b"who: 'Avery' and more\n"):
            with self.subTest(bad):
                with self.assertRaises(IB.InboxError):
                    IB.parse_answer(bad)

    def test_check_answer_case_of_go(self):
        self.assertEqual(IB.check_answer({"item": "i", "choice": "GO", "code": "c",
                                          "who": "K"}, iid="i", code="c"), "K")


if __name__ == "__main__":
    unittest.main()
