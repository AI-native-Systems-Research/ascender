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

`ascender record so-far` calls `check` too. A go on a `cluster-change`
card through `ascender inbox answer --digest` takes a plain yes the same
way (ascender.cases.apply). Launch gos, the standing rule
and answer files written by hand keep the code. They do not call this module.

**The yes has its own first words** (part 2c). A preview and its yes used
to share them, with the yes marked by a flag (`--write` or `--digest`). A
rule in the agent tool that asks before a yes runs matches a command's
first words, so it would ask on the preview too. A command that calls
`add_approve` takes its yes as `<command> approve ...`, and the old flag
form writes nothing: it stops and names the new command (`old_form`). If
it kept working, a yes could go round such a rule.

This module is stdlib only.
"""
from __future__ import annotations

from typing import Any

#: The word that turns a preview into its yes: `ascender bootstrap cost approve`.
APPROVE = "approve"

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



def add_approve(parser: Any) -> None:
    """Give a preview command its yes as `<command> approve`. The word comes
    right after the command's own words, so a rule on those words matches
    the yes and never the preview."""
    parser.add_argument("yes_word", nargs="?", choices=(APPROVE,), default=None,
                        metavar=APPROVE,
                        help="the owner's yes, with --digest, --who and --quote (without "
                             "it: the preview, which writes nothing)")


def is_yes(args: Any) -> bool:
    """Whether the command was run as its yes (`<command> approve`)."""
    return getattr(args, "yes_word", None) == APPROVE


def old_form(command: str) -> str:
    """The line for a yes given in the old flag form. It writes nothing."""
    return (f"STOPPED: nothing was written. The owner's yes has its own command now, so the "
            f"agent tool can ask before it runs: `{command} {APPROVE} ...`, with the same "
            "options")
