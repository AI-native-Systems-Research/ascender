"""The owner's words for a yes on one drafted version (issue #418, part 1).

Setup's yeses used to need the owner to paste the draft's 12-character
short code into their reply. The code did two jobs. It tied the yes to one
version, and `--digest` still does that: every command checks it against
the version as it is now and refuses a missing, wrong or stale one. It was
also meant to show that the owner replied, but it never could: the agent
sees the code in the preview and could type it too. So for the commands
that call `check`, the owner's words (`--quote`) must not be empty, but
they no longer have to hold the code. A reply that holds it still works.

The event records which kind of yes it was (`reply_has_code`), and the
command prints `WARNING` after the yes: Ascender can't tell whether the
agent tool asked the owner before the command ran.

Launch gos, the standing rule and answer files written by hand keep the
code. They do not call this module.

This module is stdlib only.
"""
from __future__ import annotations

from typing import Any

#: Printed after every yes that `check` let through, the same every time.
WARNING = ("Ascender can't tell whether your agent tool asked you before this ran. "
           "If you saw no prompt, this yes rests on the agent's honesty.")


def check(code: str, quote: Any, error: type[Exception] = ValueError) -> bool:
    """Check the owner's words for a yes whose version `--digest` has
    already matched. Refused (`error`) when they are empty. They need not
    hold `code`. Returns whether they do, for the event's `reply_has_code`."""
    text = str(quote or "").strip()
    if not text:
        raise error("a yes needs the owner's own words (--quote), as they wrote them; "
                    "nothing was written")
    return bool(code) and str(code) in text

