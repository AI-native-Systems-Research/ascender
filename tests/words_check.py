"""The words a person reads (findings guide design, owner 2026-11-25,
"Words"): case -> finding, open case -> in progress, closed case -> done,
open inbox item -> waiting on you, signal -> flag.

`old_words(text)` lists each place the old words still show in text a
person reads. It skips what keeps its name so nothing that reads it
breaks: code in backticks (a command such as `ascender case show ID`, a
file such as `cases/<id>/case.json`), paths and file names, JSON keys and
other joined names (case_id, case-opened, which-case, new-case,
change-signal), the command names `ascender case` / `ascender cases`, and
the skill name ascender-case. Tests use it on the text a module prints or
writes:

    from words_check import old_words
    assert old_words(text) == []
"""
from __future__ import annotations

import re
from typing import Iterable

#: The old words, as whole words. A full stop after the word ends a
#: sentence ("two cases."); one followed by a letter is a file name
#: (cases.json), which keeps its name.
OLD = re.compile(r"(?<![\w/.<>{}-])(cases?|signals?)(?![\w/<>{}-]|\.\w)", re.I)
#: "open item" / "open inbox item(s)": now "waiting on you".
OPEN_ITEM = re.compile(r"\bopen (?:inbox )?items?\b", re.I)
_FENCE = re.compile(r"```.*?```", re.S)
_CODE = re.compile(r"`[^`\n]*`")
#: Commands and names that keep the old word.
_KEPT = re.compile(r"\bascender[ -]cases?\b|\bascender-case\b|\bcase[_-]\w+|\w+[_-]cases?\b"
                   r"|\w+[_-]signals?\b|\bsignals?[_-]\w+", re.I)


def _strip(text: str) -> str:
    text = _FENCE.sub(" ", text)
    text = _CODE.sub(" ", text)
    return _KEPT.sub(" ", text)


def old_words(text: str, *, allow: Iterable[str] = ()) -> list[str]:
    """Each old word left in `text`, with a little of the text around it.
    `allow`: exact phrases to pass over (say why at the call)."""
    s = _strip(text)
    for a in allow:
        s = s.replace(a, " ")
    out = []
    for m in list(OLD.finditer(s)) + list(OPEN_ITEM.finditer(s)):
        lo, hi = max(0, m.start() - 30), min(len(s), m.end() + 30)
        out.append(" ".join(s[lo:hi].split()))
    return out
