"""Every `ascender` help text uses the new words, and the words check
itself catches what it should (findings guide design, owner 2026-11-25,
"Words"). Command names keep their names (`ascender case`, `ascender
cases`), so the list of commands is passed over; everything else in a
help text is checked."""
from __future__ import annotations

import argparse
import re

from ascender import cli
from words_check import old_words

#: "{snapshot,...,cases,case,...}": the list of command names argparse prints.
_CHOICES = re.compile(r"\{[\w,-]+\}")
#: "    cases    list findings ...": a command's name at the start of its
#: line in the list of commands (argparse indents it by 4).
_COMMAND_ROW = re.compile(r"^ {4}[\w-]+", re.M)


def _parsers():
    seen: dict[int, tuple[str, argparse.ArgumentParser]] = {}

    def walk(ap: argparse.ArgumentParser, name: str) -> None:
        if id(ap) in seen:
            return
        seen[id(ap)] = (name, ap)
        for a in ap._actions:
            if isinstance(a, argparse._SubParsersAction):
                for n, sp in a.choices.items():
                    walk(sp, f"{name} {n}")

    walk(cli.build_parser(), "ascender")
    return list(seen.values())


def test_every_help_text_says_finding_and_flag():
    parsers = _parsers()
    assert len(parsers) > 50
    bad = {}
    for name, ap in parsers:
        text = _COMMAND_ROW.sub(" ", _CHOICES.sub(" ", ap.format_help()))
        found = old_words(text)
        if found:
            bad[name] = found
    assert bad == {}


def test_the_words_check_catches_an_old_word_at_a_sentence_end():
    assert old_words("Ascender groups the flags into cases.")
    assert old_words("No signal.")
    # A file name keeps its name.
    assert old_words("It reads cases.json and signals.jsonl.") == []
    assert old_words("See `ascender cases`.") == []
