"""The unattended flag (Ascender plan G2, decision A2).

With ASCENDER_UNATTENDED set, nobody is there
to give a go, so these refuse:

  - approving from a chat quote,
  - reconcile (marking a run as never launched),
  - the capture script.

These stay allowed: approving from an inbox answer, launching a go the
owner already gave (in chat or in the inbox; owner decision Q4,
2026-11-23), and every command that launches nothing.

Each refusal is checked where the action really happens (approve(),
mark_not_launched(), reserve(), capture_prom.main()), and again through the
CLI, so a caller that skips the CLI meets the same refusal.
"""
import contextlib
import io
import unittest
from unittest import mock

from ._runtime_util import REPO, SCRIPTS  # noqa: E402
from ascender.investigation.runtime import approval as AP  # noqa: E402
from ascender.investigation.runtime import recovery as R  # noqa: E402
from ascender.investigation.runtime import supervisor as SV  # noqa: E402
from ascender.investigation.runtime import unattended as U  # noqa: E402
from .test_runtime_cli_handlers import Base  # noqa: E402
from .test_runtime_prepare import go  # noqa: E402

ON = {U.ENV: "1"}


class Flag(unittest.TestCase):
    def test_off_when_unset_or_an_off_word(self):
        self.assertIsNone(U.which({}))
        for v in ("", "0", "false", "No", " off ", "FALSE"):
            for name in U.NAMES:
                with self.subTest(name=name, value=v):
                    self.assertFalse(U.is_set({name: v}))

    def test_on_for_any_other_value_fails_closed(self):
        for v in ("1", "true", "yes", "on", "2", "y", "unattended"):
            with self.subTest(v):
                self.assertEqual(U.which({U.ENV: v}), U.ENV)

    def test_one_name_only(self):
        # The merge folded groundwork's own flag name into
        # Ascender's flag: there is one name, and the scheduler sets it.
        self.assertEqual(U.ENV, "ASCENDER_UNATTENDED")
        self.assertEqual(U.NAMES, ("ASCENDER_UNATTENDED",))
        self.assertEqual(U.which({"ASCENDER_UNATTENDED": "1"}), "ASCENDER_UNATTENDED")
        # The runtime reads the flag through Ascender's module, and refuses
        # with the same class Ascender raises.
        from ascender import unattended as A
        self.assertIs(U.which, A.which)
        self.assertIs(U.Refused, A.Refused)

    def test_reads_the_live_environment_by_default(self):
        with mock.patch.dict("os.environ", ON):
            self.assertTrue(U.is_set())
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertFalse(U.is_set())

    def test_policy_table(self):
        refused = [(U.APPROVE, "chat"), (U.APPROVE, None),
                   (U.LAUNCH, None), (U.LAUNCH, "made-up"),
                   (U.RECONCILE, None), (U.CAPTURE, None),
                   ("something-new", None)]
        for action, source in refused:
            with self.subTest(action=action, source=source):
                with self.assertRaisesRegex(U.Refused, "unattended"):
                    U.check(action, source=source, env=ON)
                U.check(action, source=source, env={})      # flag off: allowed
        for action in (U.APPROVE, U.LAUNCH):
            with self.subTest(action=action, source="inbox"):
                U.check(action, source="inbox", env=ON)    # allowed (A2)
        U.check(U.LAUNCH, source="chat", env=ON)           # allowed (Q4)

    def test_go_check_table(self):
        for kind in ("plan", "draft"):
            U.check(U.GO_CHECK, source="inbox", kind=kind, env=ON)
        # Rung 3 needs someone present (owner decision 2026-11-24); filing
        # never runs unattended (Q4). Both refuse even an inbox go.
        for kind, words in (("rung3", "Rung 3 needs someone present"),
                            ("issue", "never files")):
            for source in ("inbox", "chat"):
                with self.subTest(kind=kind, source=source):
                    with self.assertRaisesRegex(U.Refused, words):
                        U.check(U.GO_CHECK, source=source, kind=kind, env=ON)
                    U.check(U.GO_CHECK, source=source, kind=kind, env={})
        # A rung 3 go recorded in an attended session, checked again.
        U.check(U.GO_CHECK, source="inbox", kind="rung3", env=ON, recorded=True)
        with self.assertRaisesRegex(U.Refused, "in chat"):
            U.check(U.GO_CHECK, source="chat", kind="rung3", env=ON, recorded=True)

    def test_refusal_names_the_variable(self):
        with self.assertRaisesRegex(U.Refused, "ASCENDER_UNATTENDED is set"):
            U.check(U.RECONCILE, env={"ASCENDER_UNATTENDED": "yes"})


class Runtime(Base):
    """The refusals and allowed paths, against a real study DB."""

    def prep_and_code(self):
        prep = self.prepared()
        rec = self.store.get_preparation(prep)
        from ascender.investigation.runtime.canonical import short_code
        return prep, short_code(rec["material_digest"])

    # -- approve -------------------------------------------------------------

    def test_chat_approve_refused_in_process(self):
        prep, code = self.prep_and_code()
        with self.assertRaisesRegex(AP.ApprovalError, "unattended"):
            AP.approve(self.store, prep, code=code, source="chat", who="owner", quote=go(code, prep),
                       env={**self.env, **ON})
        self.assertIsNone(self.store.get_approval(prep))
        # The same call with the flag off records the approval.
        AP.approve(self.store, prep, code=code, source="chat", who="owner", quote=go(code, prep),
                   env=self.env)
        self.assertIsNotNone(self.store.get_approval(prep))

    def test_chat_approve_refused_by_the_cli(self):
        prep, code = self.prep_and_code()
        with mock.patch.dict("os.environ", {"ASCENDER_UNATTENDED": "1"}):
            rc, out, err = self.cli("approve", prep, "--code", code, "--source", "chat", "--who", "owner",
                                    "--quote", go(code, prep))
        self.assertEqual(rc, 1)
        self.assertIn("unattended", err)
        self.assertIsNone(self.store.get_approval(prep))

    def test_flag_is_checked_before_anything_else(self):
        # Even a wrong code is refused for the flag, not for the code: the
        # session learns nothing about what would have been accepted.
        prep, _ = self.prep_and_code()
        with self.assertRaisesRegex(AP.ApprovalError, "unattended"):
            AP.approve(self.store, prep, code="0" * 12, source="chat", who="owner", quote="x",
                       env={**self.env, **ON})

    def test_inbox_source_is_not_refused_by_the_flag(self):
        # The flag lets an inbox approval through; whether the inbox answer
        # itself is good is approve()'s own check, not the flag's. (The full
        # inbox path, unattended, is in test_runtime_inbox.py.)
        prep, _ = self.prep_and_code()
        with self.assertRaisesRegex(AP.ApprovalError, "no inbox item"):
            AP.approve(self.store, prep, code=None, source="inbox", quote=None,
                       env={**self.env, **ON})

    # -- launch --------------------------------------------------------------

    def test_launch_of_a_chat_approval_allowed(self):
        # Owner decision Q4 (2026-11-23): a go given in chat, while somebody
        # was there, may be launched by a later unattended session.
        prep = self.approved()
        inv_id, _, _ = SV.reserve(self.store, prep, env={**self.env, **ON},
                                  inv_id="inv-u1")
        self.assertEqual(self.store.get_invocation(inv_id)["state"], SV.RESERVED)
        self.assertIsNotNone(self.store.get_approval(prep)["consumed_at"])

    def test_launch_of_an_unknown_source_refused(self):
        prep = self.prepared()
        rec = self.store.get_preparation(prep)
        self.store.insert_approval("appr-odd1", prep, rec["material_digest"],
                                   "made-up", "go", who="owner", env=self.env)
        with self.assertRaisesRegex(SV.LaunchError, "unattended"):
            SV.reserve(self.store, prep, env={**self.env, **ON}, inv_id="inv-u3")
        self.assertEqual(self.store.list_invocations(), [])

    def test_launch_of_an_inbox_approval_allowed(self):
        prep = self.prepared()
        rec = self.store.get_preparation(prep)
        self.inbox_approval(prep, rec["material_digest"])
        inv_id, _, _ = SV.reserve(self.store, prep, env={**self.env, **ON},
                                  inv_id="inv-u2")
        self.assertEqual(self.store.get_invocation(inv_id)["state"], SV.RESERVED)
        self.assertIsNotNone(self.store.get_approval(prep)["consumed_at"])

    def inbox_approval(self, prep, mdig):
        """An approval whose source is the inbox, written straight to the DB
        (the real inbox path is in test_runtime_inbox.py)."""
        self.store.insert_approval("appr-inbox1", prep, mdig, "inbox",
                                   "choice: go", who="owner", env=self.env)

    # -- reconcile -----------------------------------------------------------

    def recovery_required(self):
        prep = self.approved()
        inv_id, _, _ = SV.reserve(self.store, prep, env=self.env, inv_id="inv-recov")
        self.store.transition(inv_id, (SV.RESERVED,), SV.RECOVERY_REQUIRED,
                              detail={"reason": "test"})
        return inv_id

    def test_reconcile_refused(self):
        inv_id = self.recovery_required()
        with self.assertRaisesRegex(R.RecoveryError, "unattended"):
            R.mark_not_launched(self.store, inv_id, quote="it never launched",
                                env={**self.env, **ON})
        self.assertEqual(self.store.get_invocation(inv_id)["state"],
                         SV.RECOVERY_REQUIRED)
        with mock.patch.dict("os.environ", ON):
            rc, out, err = self.cli("reconcile", inv_id, "--mark-not-launched",
                                    "--quote", "it never launched")
        self.assertEqual(rc, 1)
        self.assertIn("unattended", err)
        self.assertEqual(self.store.get_invocation(inv_id)["state"],
                         SV.RECOVERY_REQUIRED)
        # Attended, the same reconcile works.
        R.mark_not_launched(self.store, inv_id, quote="it never launched",
                            env=self.env)
        self.assertEqual(self.store.get_invocation(inv_id)["state"], SV.NOT_LAUNCHED)

    # -- what launches nothing stays allowed ---------------------------------

    def test_cheap_commands_allowed(self):
        with mock.patch.dict("os.environ", ON):
            prep = self.prepared()                       # submit + prepare
            for args in (["show", prep], ["show", prep, "--json"], ["export"],
                         ["recover"]):
                with self.subTest(args):
                    rc, out, err = self.cli(*args)
                    self.assertEqual(rc, 0, err)


class Capture(unittest.TestCase):
    def test_capture_script_refused(self):
        from ascender.investigation import capture_prom
        err = io.StringIO()
        with mock.patch.dict("os.environ", ON), contextlib.redirect_stderr(err), \
                mock.patch.object(capture_prom, "run") as run:
            rc = capture_prom.main(["--study", "/nonexistent", "--capture-id", "c1",
                                    "--url", "http://127.0.0.1:9", "--start",
                                    "2025-11-05T10:00:00Z", "--end",
                                    "2025-11-05T10:01:00Z"])
        self.assertEqual(rc, 1)
        self.assertIn("unattended", err.getvalue())
        run.assert_not_called()

    def test_capture_script_runs_when_off(self):
        from ascender.investigation import capture_prom
        env = {k: "" for k in U.NAMES}
        with mock.patch.dict("os.environ", env), \
                mock.patch.object(capture_prom, "run", return_value=0) as run:
            rc = capture_prom.main(["--study", "/nonexistent", "--capture-id", "c1",
                                    "--url", "http://127.0.0.1:9", "--start",
                                    "2025-11-05T10:00:00Z", "--end",
                                    "2025-11-05T10:01:00Z"])
        self.assertEqual(rc, 0)
        run.assert_called_once()


class Docs(unittest.TestCase):
    """The skill text and the protocol name the flag and what it refuses."""

    def test_docs_name_the_flag(self):
        skill = REPO / "skills" / "investigation"
        for rel in ("SKILL.md", "references/runtime-protocol.md",
                    "references/telemetry.md"):
            text = (skill / rel).read_text()
            with self.subTest(rel):
                self.assertIn(U.ENV, text)
                self.assertIn("ASCENDER_UNATTENDED", text)
        proto = (skill / "references/runtime-protocol.md").read_text()
        self.assertIn("## Unattended sessions", proto)
        for word in ("--source chat", "reconcile", "capture_prom.py", "inbox"):
            self.assertIn(word, proto)
        # Rung 3 is never accepted unattended, and the docs say so.
        for rel in ("SKILL.md", "references/runtime-protocol.md", "references/sim2real.md"):
            with self.subTest(rel):
                self.assertIn("rung 3 needs someone present",
                              " ".join((skill / rel).read_text().split()).lower())


if __name__ == "__main__":
    unittest.main()
