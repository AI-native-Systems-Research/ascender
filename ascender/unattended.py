"""The unattended flag (plan Phase 3 and 4, G2, decisions Q3 and Q4).

A scheduled session is started with ASCENDER_UNATTENDED already set by
whoever schedules it. It is the only name: Ascender, the investigation
runtime and its tools all read this one module. Any value but empty, `0`,
`false`, `no` or `off` turns it on, so a typo fails closed.

groundwork's old name for the flag is refused (owner decision, merge step
3): when it is in the environment at all, with any value, even empty, every
read of the flag stops the program with an error that says to use
ASCENDER_UNATTENDED instead. It never runs as attended because of it. The
error is a SystemExit (OldFlagName), so no `except Exception` can swallow it
and carry on.

Nobody is there, so every command that records a human choice refuses:
merge, split, close, reopen, `ascender ask`, a plan review or a go typed in
chat. The session may still do the cheap steps: snapshot, detectors,
signals, grouping, opening cases, drafting a plan, writing inbox items. From
Phase 4 it may also act on a go the owner wrote in an inbox answer file
(A2), and launch a go the owner gave in chat (Q4). It never files an issue
or reconciles, even with a go. It never captures telemetry, unless the
standing rule below covers it. It never accepts a rung 3 go, even from the
inbox: rung 3 needs someone present (owner decision, 2026-11-24); the go
waits in the inbox, unused, for an attended session.

The standing rule (ascender/standing_rule.py, findings guide design, owner
2026-11-25) grows that list, only while the owner has it on: Ascender then
approves, also unattended, the steps on the rule's list (a plan, a draft
answer, a read-only telemetry capture, a simulator run under the cost
limit, a decision fact, a sweep rule with a clean replay), each recorded
with source `standing-rule` and the event that turned the rule on. A
session still never gives the owner's go: turning the rule on or off is
refused here, and so is every choice above. With the rule off, this list is
as it was.

The investigation runtime's own table of what the flag refuses (approve,
launch, reconcile, capture, go checks) is ascender/investigation/runtime/
unattended.py. It reads the flag through this module and lives there so
the tick, which imports this module, never names those actions.

The flag is read from the environment, so it works the same for any agent
and any host. It is not a lock: a session that clears it can run these
commands. The host's block list and the rule that no agent writes inbox
answer files are the other guards (A3). None of this makes a forged choice
impossible; it makes one deliberate and visible.

This module is stdlib only.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV = "ASCENDER_UNATTENDED"
NAMES = (ENV,)
#: groundwork's name for the flag before the merge: refused, never read.
OLD_NAME = "INVESTIGATION" + "_UNATTENDED"
_OFF = {"", "0", "false", "no", "off"}


class Refused(RuntimeError):
    """A human choice was asked for in an unattended session."""


class OldFlagName(SystemExit):
    """The old flag name is set: stop, whatever the value."""


def refuse_old_name(environ: Optional[Mapping[str, str]] = None) -> None:
    env = os.environ if environ is None else environ
    if OLD_NAME in env:
        raise OldFlagName(f"refusing to run: {OLD_NAME} is set. That name is no longer "
                          f"read; use {ENV} instead (and unset {OLD_NAME}). Nothing was "
                          "done.")


def which(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The name that turns the flag on, or None when it is off. Stops the
    program (OldFlagName) when the old name is set."""
    env = os.environ if environ is None else environ
    refuse_old_name(env)
    for name in NAMES:
        value = env.get(name)
        if value is not None and value.strip().lower() not in _OFF:
            return name
    return None


def is_set(environ: Optional[Mapping[str, str]] = None) -> bool:
    return which(environ) is not None


def refuse_if_set(what: str, environ: Optional[Mapping[str, str]] = None) -> None:
    """Raise Refused when the flag is set. `what` names the choice."""
    name = which(environ)
    if name:
        raise Refused(f"{what} is a choice only the owner makes, and this session runs "
                      f"unattended ({name} is set), so it is refused. Write an inbox item "
                      "for the owner instead.")
