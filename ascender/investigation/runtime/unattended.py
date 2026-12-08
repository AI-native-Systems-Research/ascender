"""The unattended flag: nobody is there to give a go.

A scheduled agent session is started with the flag already set, by whoever
schedules it. While it is set:

  refused   approving from a chat quote (nobody is there to have typed it)
  refused   reconcile (marking a run as never launched needs the owner)
  refused   the capture script (capture_prom.py), unless the standing rule
            is on for the workspace and covers a read-only capture
            (ascender/standing_rule.py, findings guide design, owner
            2026-11-25): it reads Prometheus only and costs nothing
  allowed   approving from an inbox answer the owner wrote (decision A2)
  allowed   approving a launch under the standing rule (approval.py
            approve_under_rule; not the approve row above: no go is
            given, and ascender/standing_rule.py check_launch alone decides
            whether it qualifies, attended or not)
  allowed   launching a go the owner already gave, in chat or in the
            inbox (owner decision Q4, 2026-11-23)
  allowed   launching an approval recorded under the standing rule
            (source standing-rule: a simulator run under the cost limit),
            only while the rule is still on for the workspace and covers
            launches. Without a workspace that can be told, refused
  refused   checking a chat go for a plan, a draft answer or an issue (G3)
  allowed   checking an inbox go for a plan or a draft answer
  refused   checking any go to file an issue, even an inbox one (an
            unattended run never files; Q4)
  refused   checking any go for a rung 3 hand-off, even an inbox one: rung 3
            needs someone present (owner decision, 2026-11-24). The inbox
            item and its answer are only read, never changed, so an
            attended session can still accept the go later
  allowed   re-checking a rung 3 go already recorded in an attended session
            (`recorded=True`: import_sim2real.py re-checks the review
            record); the plan and draft rules above apply to it

Everything that launches nothing (submit, prepare, show, status, collect,
result, export) is allowed.

The flag is ASCENDER_UNATTENDED, read through ascender/unattended.py: one
name for Ascender, this runtime and its tools. Any value but an "off" word
(empty, 0, false, no, off) counts as on: a typo fails closed. This module
holds only the runtime's table above; Refused is the same class Ascender
raises.

It is read from the environment, so it works the same in every agent host.
It is not a lock: a session that clears it gets past it. The host's block
list and the rule that no agent writes inbox answer files are the other
guards. None of this makes a forged go impossible; it makes one deliberate.

The standing rule is asked only by ascender/standing_rule.py's own
checks, and only for a launch under the rule and a capture: nothing here
decides what qualifies. With the rule off (the default) this table is
exactly as it was.

This module is stdlib only at import (plus ascender/unattended.py, which is
too), so capture_prom can use it without loading the runtime. The standing
rule's module is imported only when a launch under the rule or a capture is
checked.
"""
from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional, Union

from ascender.unattended import ENV, NAMES, Refused, is_set, which  # noqa: F401

# What the flag does to each action. Sources are the approval's source.
APPROVE = "approve"
LAUNCH = "launch"
RECONCILE = "reconcile"
CAPTURE = "capture"
GO_CHECK = "go-check"          # G3: a plan, draft, issue or rung3 go; give `kind`
ALLOWED_SOURCES = ("inbox",)
# A launch acts on a go already recorded. One recorded from chat or from the
# owner's local page (ui) was given while somebody was there, so it may
# launch unattended too (Q4).
LAUNCH_SOURCES = ("chat", "inbox", "ui")
#: An approval recorded under the owner's standing rule (findings guide
#: design, owner 2026-11-25). It launches unattended only while the rule is
#: on for the workspace (rule_covers).
RULE_SOURCE = "standing-rule"


def rule_covers(step: str, workspace: Union[str, Path, None]) -> tuple[bool, str]:
    """Whether the standing rule is on for `workspace` and covers `step`
    (ascender/standing_rule.py decides). No workspace: no."""
    if workspace is None:
        return False, "the workspace can't be told, so the standing rule can't be read"
    from ascender import standing_rule
    g = standing_rule.covers(Path(workspace), step)
    return g.ok, g.why


def check(action: str, *, source: Optional[str] = None, kind: Optional[str] = None,
          env: Optional[Mapping[str, str]] = None, recorded: bool = False,
          workspace: Union[str, Path, None] = None) -> None:
    """Raise Refused when the flag is on and `action` needs the owner.

    approve is allowed only from a source in ALLOWED_SOURCES (an inbox
    answer the owner wrote). launch is allowed for an approval whose source
    is in LAUNCH_SOURCES (a go already given, in chat, the ui or the inbox); an
    unknown source fails closed. reconcile is always refused. capture is
    refused, unless the standing rule is on for `workspace` and covers a
    read-only capture (with the rule off, always refused, as before).
    go-check refuses a chat or ui go, any issue go, and any rung 3 go; with
    `recorded` (a go already recorded, checked again) a rung 3 go follows
    the plan and draft rules. `workspace`: whose standing rule to ask, for
    a launch whose approval source is standing-rule and for capture.
    """
    name = which(env)
    if name is None:
        return
    why = f"this session runs unattended ({name} is set)"
    if action == APPROVE:
        if source in ALLOWED_SOURCES:
            return
        raise Refused(f"approve --source {source or '?'} is refused: {why}, so nobody "
                      "is there to have given a go in chat. Only a go the owner wrote "
                      "in an inbox answer can be recorded now.")
    if action == LAUNCH:
        if source in LAUNCH_SOURCES:
            return
        if source == RULE_SOURCE:
            ok, rwhy = rule_covers("launch", workspace)
            if ok:
                return
            raise Refused(f"launch is refused: {why}, and this approval was given under "
                          f"the standing rule, which does not stand now: {rwhy}.")
        raise Refused(f"launch is refused: {why}, and this approval came from "
                      f"{source or 'an unknown source'}. An unattended session "
                      "launches only a go the owner already gave, in chat or in "
                      "the inbox.")
    if action == RECONCILE:
        raise Refused(f"reconcile is refused: {why}. Marking a run as never launched "
                      "needs the owner, in an attended session.")
    if action == GO_CHECK:
        if kind == "issue":
            raise Refused(f"a go to file an issue is refused: {why}. An unattended "
                          "session never files anything.")
        if kind == "rung3" and not recorded:
            raise Refused(f"a {source or '?'} go for a rung 3 hand-off is refused: {why}. "
                          "Rung 3 needs someone present: the owner's go is accepted only "
                          "in an attended session. The inbox item and its answer are left "
                          "as they are, unused, for an attended session to accept.")
        if source in ALLOWED_SOURCES:
            return
        raise Refused(f"a {source or '?'} go for a {kind or '?'} is refused: {why}, so "
                      "nobody is there to have given it in chat or the ui.")
    if action == CAPTURE:
        ok, rwhy = rule_covers("capture", workspace)
        if ok:
            return
        raise Refused(f"capture_prom.py is refused: {why}. A telemetry capture needs "
                      "the owner's go in an attended session, or the owner's standing "
                      f"rule ({rwhy}).")
    raise Refused(f"{action} is refused: {why}")
