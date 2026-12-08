"""The investigation skill says what the owner's standing rule changes, and
nothing more (findings guide design, owner 2026-11-25; build step 5, owner
question (an)).

The chat guide uses this skill when the owner asks it to do a finding's
next steps now, so its words must match the code: with the rule on and
covering it, a read-only capture needs no separate go (capture_prom checks
the rule itself unattended), and Ascender's own `ascender case ask-launch`
approves a simulator run under the cost limit. Every other go and refusal
stays, and the agent never turns the rule on or off. Text checks only, plus
a parse of the Ascender commands the text names: nothing runs.
"""
from __future__ import annotations

import contextlib
import io
import re
import unittest

from ascender import cli

from ._runtime_util import REPO

SKILL = REPO / "skills" / "investigation"


def flat(rel: str) -> str:
    return re.sub(r"\s+", " ", (SKILL / rel).read_text(encoding="utf-8"))


class StandingRuleWords(unittest.TestCase):
    def test_skill_and_telemetry_name_the_rule_and_how_to_see_it(self):
        for rel in ("SKILL.md", "references/telemetry.md",
                    "references/runtime-protocol.md"):
            with self.subTest(rel):
                t = flat(rel)
                self.assertIn("standing rule", t)
                self.assertIn("`ascender standing-rule show`", t)
                self.assertIn("findings guide design, owner 2026-11-25", t)

    def test_the_old_gates_are_still_said(self):
        skill = flat("SKILL.md")
        self.assertRegex(skill, r"[Ll]egacy gate, not runtime-enforced")
        self.assertIn("rung 3 needs someone present", skill.lower())
        self.assertIn("Never launch without a go.", skill)
        self.assertIn("One go per launch.", skill)
        self.assertIn("Unattended means no go.", skill)
        tele = flat("references/telemetry.md")
        self.assertRegex(tele, r"[Ll]egacy gate, not runtime-enforced")
        self.assertIn("its own go", tele)

    def test_the_rule_off_reads_as_before(self):
        self.assertIn("With the rule off (the default), this gate holds with no exception",
                      flat("SKILL.md"))
        self.assertIn("With the rule off (the default), or when it does not list capture, "
                      "the capture's own go comes first", flat("references/telemetry.md"))
        self.assertIn("With the rule off (the default), the table above is exactly as it "
                      "was before the rule", flat("references/runtime-protocol.md"))

    def test_what_still_asks_the_owner(self):
        skill = flat("SKILL.md")
        for words in ("Over the limit, with no cost estimate, with no limit set",
                      "A Spotlights run is not on the rule's list",
                      "You never approve it yourself"):
            with self.subTest(words):
                self.assertIn(words, skill)

    def test_the_agent_never_turns_the_rule_on_or_off(self):
        self.assertIn("Never turn the rule on or off", flat("SKILL.md"))
        for rel in ("references/telemetry.md", "references/runtime-protocol.md"):
            with self.subTest(rel):
                self.assertIn("Only the owner turns the rule on or off", flat(rel))
        # No doc shows turning it on or off as a command to run.
        for path in [SKILL / "SKILL.md", *sorted((SKILL / "references").glob("*.md"))]:
            with self.subTest(path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"),
                                    r"ascender standing-rule (on|off) --who")

    def test_unattended_table_has_the_rule_rows(self):
        proto = (SKILL / "references" / "runtime-protocol.md").read_text(encoding="utf-8")
        i = proto.index("## Unattended sessions")
        section = proto[i:proto.index("\n## ", i + 1)]
        rows = [r for r in section.splitlines() if r.startswith("|")]
        capture = [r for r in rows if "capture_prom.py" in r and "standing rule" in r]
        launch = [r for r in rows if "RT launch" in r and "`standing-rule`" in r]
        self.assertEqual(len(capture), 1, rows)
        self.assertIn("inside that workspace", capture[0])
        self.assertEqual(len(launch), 1, rows)
        self.assertIn("covers launches", launch[0])
        # The refusals stay.
        for words in ("| `capture_prom.py` | refused", "| `RT reconcile` | refused",
                      "--source chat` or `--source ui` | refused",
                      "`RT go-check` for an issue | refused"):
            with self.subTest(words):
                self.assertIn(words, section)
        self.assertIn("rung 3 needs someone present", " ".join(section.split()))

    def test_named_ascender_commands_parse(self):
        parser = cli.build_parser()
        for argv in (["standing-rule", "show"],
                     ["case", "ask-launch", "c-1", "--prep", "prep-1"]):
            with self.subTest(argv), contextlib.redirect_stderr(io.StringIO()):
                parser.parse_args(argv)

    def test_description_names_the_rule(self):
        import yaml
        front = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("\n---", 1)[0]
        desc = yaml.safe_load(front.lstrip("-\n"))["description"]
        self.assertLessEqual(len(desc), 1024)
        self.assertIn("standing rule", desc)


if __name__ == "__main__":
    unittest.main()
