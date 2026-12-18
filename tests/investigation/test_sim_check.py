"""ascender/investigation/sim_check.py: "can the simulator model this setting?" (G5).

Exactly one of yes / no / not established. Unknown is never "no". The
runtime's refused list wins over any map entry. A "yes" needs knobs the
runtime accepts. A bad map is an error, not a guess.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "ascender" / "investigation"

from ascender.investigation import sim_check as S  # noqa: E402
from ascender.investigation import upstreams as U  # noqa: E402

try:
    import yaml
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


def a_knob() -> str:
    """A knob the runtime accepts, taken from blis.json, not spelled here."""
    for k in U.fact("blis", "representable_knobs"):
        for f in k.get("flags") or []:
            return f
    raise AssertionError("blis.json lists no representable flag")


def a_refused_word() -> str:
    """Text that one of the runtime's refused patterns matches."""
    for k in U.fact("blis", "not_representable"):
        if re.search(k["pattern"], k["label"], re.I):
            return k["label"]
    raise AssertionError("no refused label matches its own pattern")


def a_map(**over) -> dict:
    doc = {"schema": S.MAP_SCHEMA, "status": "draft", "entries": [
        {"id": "good", "answer": "yes", "names": ["Good Setting", "--good-flag"],
         "names_cluster_local": ["GOOD_ENV"], "blis": [{"name": "x", "knob": a_knob()}]},
        {"id": "named-no", "answer": "no", "names": ["bad setting"], "blis": []},
        {"id": "unsure", "answer": "not established", "names": ["fuzzy"]},
        {"id": "yes-no-knob", "answer": "yes", "names": ["knobless"],
         "blis": [{"name": "x", "knob": None}]},
        {"id": "yes-bad-knob", "answer": "yes", "names": ["wrong knob"],
         "blis": [{"name": "x", "knob": "--not-a-blis-knob"}]},
    ]}
    doc.update(over)
    return doc


class Answers(unittest.TestCase):
    def test_yes_from_the_map_with_an_accepted_knob(self):
        r = S.check("good setting", a_map())
        self.assertEqual(r["answer"], S.YES)
        self.assertEqual(r["entry"], "good")
        self.assertEqual(r["knobs"], [a_knob()])

    def test_case_spacing_and_quotes_are_ignored(self):
        for text in ("  GOOD   setting ", "`--good-flag`", "'good_env'"):
            with self.subTest(text=text):
                self.assertEqual(S.check(text, a_map())["answer"], S.YES)

    def test_named_no(self):
        self.assertEqual(S.check("bad setting", a_map())["answer"], S.NO)

    def test_map_says_not_established(self):
        self.assertEqual(S.check("fuzzy", a_map())["answer"], S.NOT_ESTABLISHED)

    def test_unknown_is_not_established_never_no(self):
        r = S.check("--some-setting-nobody-listed", a_map())
        self.assertEqual(r["answer"], S.NOT_ESTABLISHED)
        self.assertIsNone(r["entry"])

    def test_without_a_map_never_yes(self):
        self.assertEqual(S.check("good setting")["answer"], S.NOT_ESTABLISHED)
        self.assertEqual(S.check(a_refused_word())["answer"], S.NO)

    def test_the_runtime_refused_list_wins_over_the_map(self):
        word = a_refused_word()
        doc = a_map()
        doc["entries"].append({"id": "claims-yes", "answer": "yes", "names": [word],
                               "blis": [{"knob": a_knob()}]})
        r = S.check(word, doc)
        self.assertEqual(r["answer"], S.NO)
        self.assertTrue(r["refused_by_runtime"])

    def test_refused_words_match_in_passing(self):
        r = S.check(f"tune the {a_refused_word()} a bit", a_map())
        self.assertEqual(r["answer"], S.NO)

    def test_yes_without_a_knob_drops_to_not_established(self):
        self.assertEqual(S.check("knobless", a_map())["answer"], S.NOT_ESTABLISHED)

    def test_yes_with_a_knob_the_runtime_rejects_drops_to_not_established(self):
        r = S.check("wrong knob", a_map())
        self.assertEqual(r["answer"], S.NOT_ESTABLISHED)
        self.assertIn("--not-a-blis-knob", r["why"])

    def test_every_answer_is_one_of_three(self):
        for text in ("good setting", "bad setting", "fuzzy", "knobless", "zzz",
                     a_refused_word()):
            self.assertIn(S.check(text, a_map())["answer"], S.ANSWERS)

    def test_status_is_reported(self):
        self.assertFalse(S.check("good setting", a_map())["map"]["accepted"])
        self.assertTrue(S.check("good setting", a_map(status="accepted"))["map"]["accepted"])


class BadMaps(unittest.TestCase):
    def bad(self, doc, msg):
        with self.assertRaisesRegex(S.MapError, msg):
            S.check_map(doc)

    def test_shapes_refused(self):
        self.bad([], "not a mapping")
        self.bad(a_map(schema="other/1"), "schema")
        self.bad(a_map(status="final"), "status")
        self.bad(a_map(entries={}), "entries must be a list")
        self.bad(a_map(entries=["x"]), "not a mapping")
        self.bad(a_map(entries=[{"answer": "yes", "names": ["a"]}]), "id is required")
        self.bad(a_map(entries=[{"id": "a", "answer": "maybe", "names": ["a"]}]), "answer")
        self.bad(a_map(entries=[{"id": "a", "answer": "no", "names": []}]), "names")
        self.bad(a_map(entries=[{"id": "a", "answer": "no", "names": ["a"], "blis": "x"}]),
                 "blis must be a list")

    def test_duplicate_id_and_conflicting_name_refused(self):
        self.bad(a_map(entries=[{"id": "a", "answer": "no", "names": ["x"]},
                                {"id": "a", "answer": "no", "names": ["y"]}]), "used twice")
        self.bad(a_map(entries=[{"id": "a", "answer": "no", "names": ["X"]},
                                {"id": "b", "answer": "yes", "names": ["x "]}]),
                 "different answer")


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def run_main(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        old = dict(S.os.environ)
        try:
            S.os.environ.pop(S.MAP_ENV, None)
            S.os.environ.update(env or {})
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = S.main(list(argv))
        finally:
            S.os.environ.clear()
            S.os.environ.update(old)
        return code, out.getvalue(), err.getvalue()

    def write_json(self, doc) -> Path:
        p = self.tmp / "map.json"
        p.write_text(json.dumps(doc))
        return p

    def test_first_line_is_the_answer(self):
        p = self.write_json(a_map())
        for text, want in (("good setting", "yes"), ("bad setting", "no"),
                           ("zzz", "not established")):
            code, out, _ = self.run_main("--map", str(p), "--", text)
            self.assertEqual(code, 0)
            self.assertEqual(out.splitlines()[0], want)
            self.assertIn("not yet accepted", out)

    def test_accepted_map_has_no_note(self):
        p = self.write_json(a_map(status="accepted"))
        _, out, _ = self.run_main("--map", str(p), "good setting")
        self.assertNotIn("not yet accepted", out)

    def test_json_output(self):
        p = self.write_json(a_map())
        code, out, _ = self.run_main("--json", "--map", str(p), "good setting")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["answer"], "yes")

    def test_map_from_the_environment(self):
        p = self.write_json(a_map())
        _, out, _ = self.run_main("good setting", env={S.MAP_ENV: str(p)})
        self.assertEqual(out.splitlines()[0], "yes")

    def test_no_map_uses_the_default_map(self):
        code, out, _ = self.run_main("good setting")
        self.assertEqual((code, out.splitlines()[0]), (0, "not established"))
        # The default map (references/upstreams/blis-settings.json) knows
        # the generic names, and is accepted, so there is no note.
        code, out, _ = self.run_main("--json", "--", "--kv-event-delay")
        res = json.loads(out)
        self.assertEqual((code, res["answer"]), (0, "yes"))
        self.assertEqual(res["map"]["path"], str(U.SETTINGS_MAP))
        self.assertTrue(res["map"]["accepted"])
        code, out, _ = self.run_main("speculativeIndexing")
        self.assertEqual(out.splitlines()[0], "yes")
        self.assertNotIn("not yet accepted", out)
        self.assertEqual(self.run_main("store_threshold")[1].splitlines()[0], "no")

    def test_a_stale_default_map_is_exit_2(self):
        real = U.lock_id
        try:
            U.lock_id = lambda n, ent=None: f"{n}@000000000000" if n == "blis" else real(n, ent)
            code, _, err = self.run_main("--", "--kv-event-delay")
        finally:
            U.lock_id = real
        self.assertEqual(code, 2)
        self.assertIn("stale", err)


    def test_bad_map_is_exit_2(self):
        p = self.tmp / "m.json"
        p.write_text("{not json")
        self.assertEqual(self.run_main("--map", str(p), "x")[0], 2)
        self.assertEqual(self.run_main("--map", str(self.tmp / "none.json"), "x")[0], 2)
        self.assertEqual(self.run_main("--map", str(self.write_json(a_map(status="?"))),
                                       "x")[0], 2)

    def test_empty_setting_is_exit_2(self):
        self.assertEqual(self.run_main("  ")[0], 2)

    @unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
    def test_yaml_map(self):
        p = self.tmp / "map.yaml"
        p.write_text(yaml.safe_dump(a_map()))
        _, out, _ = self.run_main("--map", str(p), "bad setting")
        self.assertEqual(out.splitlines()[0], "no")
        p.write_text("schema: [unclosed")
        self.assertEqual(self.run_main("--map", str(p), "x")[0], 2)


class DefaultMap(unittest.TestCase):
    """The shipped map passes the same checks as any map, and every yes in
    it names knobs the runtime accepts."""

    def test_it_is_a_good_map(self):
        doc = S.load_default()
        for e in doc["entries"]:
            if e["answer"] != S.YES:
                continue
            for name in e["names"]:
                with self.subTest(entry=e["id"], name=name):
                    self.assertEqual(S.check(name, doc)["answer"], S.YES)

    def test_kv_offload_is_not_a_settled_no(self):
        # BLIS v0.26.0 dropped the KV offload run flags but still models
        # offload from the scenario's Deployment offload block. So the map
        # must not answer a definite "no" for it, which would drop the
        # simulator exit before the owner decides (issue #209, question 5).
        # store_threshold stays "no": 0 and 1 do nothing, and >= 2 is refused.
        doc = S.load_default()
        for name in ("cpu_bytes_to_use", "eviction_policy", "--kv-offloading-size",
                     "offload_prompt_only", "SimpleCPUOffloadConnector"):
            with self.subTest(name=name):
                self.assertEqual(S.check(name, doc)["answer"], S.NOT_ESTABLISHED)
        self.assertEqual(S.check("store_threshold", doc)["answer"], S.NO)
        offload = [e for e in doc["entries"] if e.get("kind") == "KV cache offload"]
        self.assertTrue(offload)
        for e in offload:
            with self.subTest(entry=e["id"]):
                text = json.dumps(e)
                self.assertNotIn("does not model KV offload", text)
                if e["answer"] != S.NO:
                    self.assertIn("Deployment offload block", text)


class NoNetwork(unittest.TestCase):
    def test_imports_nothing_that_talks_to_a_network(self):
        text = (SCRIPTS / "sim_check.py").read_text()
        for mod in ("socket", "urllib", "http", "requests", "subprocess"):
            self.assertNotRegex(text, rf"^\s*(import|from)\s+{mod}\b", mod)


if __name__ == "__main__":
    unittest.main()
