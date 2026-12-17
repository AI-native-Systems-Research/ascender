"""The runtime database's first layout change: schema v1 -> v2 (G2).

  - A v1 study DB is upgraded in place, once, in one transaction.
  - A failed upgrade leaves the DB at v1, untouched.
  - A study mid-flight during the upgrade: a supervisor of the older
    runtime that is still running keeps writing to the DB; an approval
    recorded before the upgrade has no `who`, so launch refuses it.
  - An older runtime refuses a v2 DB.
  - A new DB and an upgraded DB have the same layout.

Schema v4 (findings guide design, owner 2026-11-25) adds `rule_goes`, the
approvals under the owner's standing rule; a v3 DB keeps every `goes` row.
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ._runtime_util import request  # noqa: E402
from ascender.investigation.runtime import STORE_SCHEMA_VERSION  # noqa: E402
from ascender.investigation.runtime import store as S  # noqa: E402

NOENV = {}


def layout(conn):
    return sorted((r[0], r[1], " ".join((r[2] or "").split())) for r in conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = self.tmp / ".runtime" / S.DB_NAME

    def v1_study(self):
        """A v1 DB as the older runtime left it: one approval not used yet
        (prep-1) and one invocation still running (prep-2)."""
        with mock.patch.object(S, "STORE_SCHEMA_VERSION", 1):
            st = S.open_store(self.db)
        self.assertEqual(st.schema_version(), 1)
        self.assertTrue(st.submit(request(), env=NOENV).ok)
        digests = {}
        for pid in ("prep-1", "prep-2"):
            digests[pid] = st.insert_preparation(
                pid, "w-1", {"capability": "nous", "material": {"q": pid}}, env=NOENV)
        with st.tx() as c:
            for pid in ("prep-1", "prep-2"):
                c.execute("INSERT INTO approvals(approval_id, prep_id, material_digest,"
                          " source, owner_quote, approved_at) VALUES (?,?,?,?,?,?)",
                          (f"appr-{pid}", pid, digests[pid], "chat", "go", S.now()))
            c.execute("UPDATE approvals SET consumed_at = ? WHERE prep_id = 'prep-2'",
                      (S.now(),))
            c.execute("INSERT INTO invocations(inv_id, prep_id, work_id, capability,"
                      " material_digest, state, created_at, updated_at)"
                      " VALUES ('inv-old', 'prep-2', 'w-1', 'nous', ?, 'running', ?, ?)",
                      (digests["prep-2"], S.now(), S.now()))
        st.close()
        return digests

    def test_upgrades_in_place_once(self):
        self.v1_study()
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        self.assertEqual(st.schema_version(), STORE_SCHEMA_VERSION)
        self.assertEqual(STORE_SCHEMA_VERSION, 4)
        cols = {r[1] for r in st.conn.execute("PRAGMA table_info(approvals)")}
        self.assertLessEqual({"who", "inbox_item", "answer_digest"}, cols)
        ev, ev3, ev4 = [e for e in st.list_events() if e["event"] == "schema:upgraded"]
        self.assertEqual(ev3["detail"], {"from": 2, "to": 3, "goes_table": "added"})
        self.assertEqual(ev4["detail"], {"from": 3, "to": 4, "rule_goes_table": "added"})
        self.assertEqual(ev["detail"], {"from": 1, "to": 2,
                                        "unused_approvals_now_unlaunchable": 1,
                                        "invocations_in_flight": 1})
        # Old rows are kept; who is not recorded for them.
        self.assertIsNone(st.get_approval("prep-1")["who"])
        self.assertEqual(st.get_invocation("inv-old")["state"], "running")
        st.close()
        st = S.open_store(self.db)                        # safe to open again
        self.addCleanup(st.close)
        self.assertEqual(len([e for e in st.list_events()
                              if e["event"] == "schema:upgraded"]), 3)

    def test_an_approval_from_before_the_upgrade_does_not_launch(self):
        self.v1_study()
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        with self.assertRaisesRegex(S.GrantError, "before the runtime recorded who"):
            st.reserve_invocation("inv-new", "prep-1")
        self.assertIsNone(st.get_approval("prep-1")["consumed_at"])
        self.assertIsNone(st.get_invocation("inv-new"))

    def test_a_running_older_supervisor_keeps_writing(self):
        self.v1_study()
        # The older runtime's supervisor: a connection opened before the
        # upgrade, writing the way v1 code does (named columns).
        old = sqlite3.connect(str(self.db), isolation_level=None, timeout=30)
        self.addCleanup(old.close)
        old.execute("SELECT * FROM invocations").fetchall()
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        old.execute("BEGIN IMMEDIATE")
        old.execute("UPDATE invocations SET state = 'exited', exit_code = 0,"
                    " updated_at = ? WHERE inv_id = 'inv-old'", (S.now(),))
        old.execute("INSERT INTO events(at, entity, entity_id, work_id, event,"
                    " detail_json) VALUES (?,?,?,?,?,?)",
                    (S.now(), "invocation", "inv-old", "w-1", "state:exited", "{}"))
        old.execute("COMMIT")
        self.assertEqual(st.get_invocation("inv-old")["state"], "exited")
        self.assertIn("state:exited",
                      [e["event"] for e in st.list_events(entity_id="inv-old")])

    def test_a_failed_upgrade_leaves_v1(self):
        self.v1_study()

        def broken(c):
            S._v1_to_v2(c)
            raise RuntimeError("power cut")

        with mock.patch.dict(S.MIGRATIONS, {1: broken}):
            with self.assertRaisesRegex(RuntimeError, "power cut"):
                S.open_store(self.db)
        conn = sqlite3.connect(str(self.db))
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT schema_version FROM meta").fetchone()[0], 1)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(approvals)")}
        self.assertNotIn("who", cols)
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE"
                                       " name = 'inbox_items'").fetchone())

    def test_an_older_runtime_refuses_the_upgraded_db(self):
        S.open_store(self.db).close()
        with mock.patch.object(S, "STORE_SCHEMA_VERSION", 1):
            with self.assertRaisesRegex(S.StoreError, "schema v4 is newer than this "
                                        "runtime supports .v1.; upgrade the skill"):
                S.open_store(self.db)

    def test_new_and_upgraded_dbs_have_one_layout(self):
        self.v1_study()
        up = S.open_store(self.db)
        self.addCleanup(up.close)
        new = S.open_store(self.tmp / "new" / S.DB_NAME)
        self.addCleanup(new.close)
        self.assertEqual(layout(up.conn), layout(new.conn))
        self.assertEqual(new.schema_version(), 4)
        self.assertTrue(new.goes_since())
        self.assertFalse([e for e in new.list_events()
                          if e["event"] == "schema:upgraded"])



class GoesTable(unittest.TestCase):
    """Schema v3 (merge step 4, fold 8): one row per go that is not a launch."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = self.tmp / ".runtime" / S.DB_NAME

    def row(self, **over):
        r = {"go_id": "go-1", "use_key": '["inbox","item-1"]', "kind": "plan",
             "case_id": "case-1", "action": "plan approval of case-1", "who": "owner",
             "source": "inbox", "short_code": "0123456789ab", "subject": "plan.md",
             "subject_digest": "sha256:" + "0" * 64, "item_id": "item-1",
             "item_path": "/x/item-1.md", "answer_digest": "sha256:" + "1" * 64,
             "quote": None, "quote_digest": None, "check_json": "{}", "used_at": S.now()}
        r.update(over)
        return r

    def test_a_v2_db_gets_the_table_and_keeps_its_launch_approvals(self):
        with mock.patch.object(S, "STORE_SCHEMA_VERSION", 2):
            st = S.open_store(self.db)
        self.assertEqual(st.schema_version(), 2)
        st.close()
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        self.assertEqual(st.schema_version(), 4)
        self.assertTrue(st.goes_since())
        self.assertEqual(st.list_goes(), [])

    def test_used_once_is_one_insert(self):
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        st.insert_go(self.row())
        # The same key, or the same inbox answer under another key: refused,
        # and nothing is written.
        for over in ({"go_id": "go-2"},
                     {"go_id": "go-3", "use_key": '["inbox","item-2"]', "item_id": "item-2"}):
            with self.subTest(over=over):
                with self.assertRaisesRegex(S.GoUsed, "already used"):
                    st.insert_go(self.row(**over))
        self.assertEqual([g["go_id"] for g in st.list_goes()], ["go-1"])

    def test_rows_are_never_changed_or_removed_and_need_who_and_case(self):
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        st.insert_go(self.row())
        for sql in ("UPDATE goes SET who = 'x'", "DELETE FROM goes"):
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.DatabaseError):
                    with st.tx() as c:
                        c.execute(sql)
        for over in ({"who": " "}, {"case_id": ""}, {"kind": "launch"}, {"source": "mail"},
                     {"source": "chat"}, {"source": "inbox", "item_path": None}):
            with self.subTest(over=over):
                with self.assertRaises(S.StoreError):
                    st.insert_go(self.row(go_id="go-9", use_key='["x"]',
                                          answer_digest=None, **over))
        self.assertEqual(len(st.list_goes()), 1)



class RuleGoesTable(unittest.TestCase):
    """Schema v4 (findings guide design, owner 2026-11-25): one row per plan or
    draft approved under the owner's standing rule, in its own table."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = self.tmp / ".runtime" / S.DB_NAME

    def go(self, **over):
        return GoesTable.row(self, **over)

    def rule(self, **over):
        r = {"go_id": "rgo-1", "use_key": '["standing-rule","plan","sha256:0","case-1"]',
             "kind": "plan", "case_id": "case-1", "action": "plan approval of case-1",
             "rule_event": "ev-on", "rule_by": "Robin", "rule_on_at": "2026-11-25T10:00:00Z",
             "why": "a plan launches nothing", "subject": "plan.md",
             "subject_digest": "sha256:" + "0" * 64, "grant_json": "{}", "used_at": S.now()}
        r.update(over)
        return r

    def test_a_v3_db_keeps_every_go_and_gets_the_table(self):
        with mock.patch.object(S, "STORE_SCHEMA_VERSION", 3):
            st = S.open_store(self.db)
            st.insert_go(self.go())
            st.insert_go(self.go(go_id="go-2", use_key='["chat","plan","d","q"]',
                                 source="chat", item_id=None, item_path=None,
                                 answer_digest=None, quote="go 0123456789ab",
                                 quote_digest="sha256:q"))
            before = st.list_goes()
            since = st.goes_since()
        self.assertEqual(st.schema_version(), 3)
        self.assertIsNone(st.conn.execute("SELECT 1 FROM sqlite_master WHERE"
                                          " name = 'rule_goes'").fetchone())
        st.close()
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        self.assertEqual(st.schema_version(), 4)
        self.assertEqual(st.list_goes(), before)
        self.assertEqual(st.goes_since(), since)
        self.assertEqual(st.list_rule_goes(), [])
        (ev,) = [e for e in st.list_events() if e["event"] == "schema:upgraded"]
        self.assertEqual(ev["detail"], {"from": 3, "to": 4, "rule_goes_table": "added"})

    def test_the_owners_goes_table_still_takes_only_the_owners_sources(self):
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        with self.assertRaises(S.StoreError):
            st.insert_go(self.go(source="standing-rule", item_id=None, item_path=None,
                                 answer_digest=None, quote="x", quote_digest="sha256:x"))
        self.assertEqual(st.list_goes(), [])

    def test_used_once_is_one_insert_and_rows_are_never_changed(self):
        st = S.open_store(self.db)
        self.addCleanup(st.close)
        got = st.insert_rule_go(self.rule())
        self.assertEqual(got["rule_event"], "ev-on")
        self.assertEqual(st.find_rule_go(self.rule()["use_key"])["go_id"], "rgo-1")
        with self.assertRaisesRegex(S.GoUsed, "already used"):
            st.insert_rule_go(self.rule(go_id="rgo-2"))
        for sql in ("UPDATE rule_goes SET why = 'x'", "DELETE FROM rule_goes"):
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.DatabaseError):
                    with st.tx() as c:
                        c.execute(sql)
        for over in ({"kind": "issue"}, {"kind": "rung3"}, {"kind": "launch"},
                     {"rule_event": " "}, {"case_id": ""}, {"why": ""}, {"rule_by": ""}):
            with self.subTest(over=over):
                with self.assertRaises(S.StoreError):
                    st.insert_rule_go(self.rule(go_id="rgo-9", use_key='["x"]', **over))
        self.assertEqual([r["go_id"] for r in st.list_rule_goes()], ["rgo-1"])
        self.assertEqual(len(st.list_rule_goes(kind="plan",
                                               subject_digest="sha256:" + "0" * 64)), 1)
        self.assertEqual(st.list_rule_goes(kind="draft"), [])


if __name__ == "__main__":
    unittest.main()
