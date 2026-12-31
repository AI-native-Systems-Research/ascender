"""CLI for cases and grouping (plan Phase 3). What it prints says
"finding", "in progress", "done" and "flag" (findings guide design, owner
2026-11-25, "Words"); the commands, flags and JSON keep their names.

    ascender group draft [--out F]       a grouping to start from (one group per waiting signal)
    ascender group check --file F        check a grouping file; change nothing
    ascender group apply --file F        apply it: attach, repeat, or open cases
    ascender cases [--all]               open cases, most important goal first
    ascender case show ID
    ascender case merge KEEP OTHER --who W --reason R [--duplicate] [--source chat]
    ascender case split ID --signals FP,FP --cause-label L --title T --who W --reason R
    ascender case close ID --as nothing-to-do|cant-tell --who W --reason R [--end-items]
    ascender case reopen ID --who W --reason R
    ascender case goal ID --goal G | --auto --who W --reason R
    ascender ask "question" [--pool P] [--goal G] [--cause-label L] --who W

Wherever a command takes a finding's ID, its short ID works too: F-33 or
f-33 (ascender.cases.numbers; `ascender` turns it into the long ID).

`group` is the agent's work and may run unattended. Every `case` change and
`ask` is the owner's choice: it names who, and refuses when
ASCENDER_UNATTENDED is set.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Optional

from ascender import unattended
from ascender.cases import edit, group, measured, numbers, store


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _run(fn, args) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        return int(fn(ws, args) or 0)
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (edit.EditError, store.CaseError, group.GroupingError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _group_draft(ws: Path, args) -> int:
    doc = group.draft(ws)
    if not doc["groups"]:
        print("No flag waits for grouping.")
        return 0
    path = group.write_draft(ws, doc, Path(args.out) if args.out else None)
    print(f"Wrote {path}: {store.count_words(len(doc['groups']), 'group')}, one per waiting "
          "flag. Edit it as references/grouping.md says, then `ascender group apply --file` it.")
    return 0


def _group_check(ws: Path, args) -> int:
    errs = group.validate(ws, group.load_file(Path(args.file)))
    for e in errs:
        print(f"- {e}")
    if not errs:
        print("The grouping is fine.")
    return 1 if errs else 0


def _group_apply(ws: Path, args) -> int:
    res = group.apply(ws, group.load_file(Path(args.file)))
    for k, words in (("opened", "new findings"), ("attached", "added to findings"),
                     ("repeats", "repeats of findings")):
        if res[k]:
            print(f"{words}: {', '.join(res[k])}")
    for p in res["merge_offers"] + res["unsure"] + res["no_effect"]:
        print(f"inbox: {p}")
    left = group.read_pending(ws)
    print(f"{store.count_words(len(left), 'flag')} still "
          f"wait{'s' if len(left) == 1 else ''} for grouping.")
    return 0


def _cases(ws: Path, args) -> int:
    q = store.LocalWorkQueue(ws)
    rows = q.ordered(store.goal_priorities(ws))
    if args.all:
        rows += sorted(q.closed_cases(), key=lambda c: c["case_id"])
    for c in rows:
        gid = (c.get("goal") or {}).get("goal_id") or "-"
        sid = numbers.short_id(c)
        print(f"{sid + '  ' if sid else ''}{c['case_id']}  [{c['pool_id']}] goal {gid}  "
              f"{store.state_words(c)}  {store.count_words(len(c['signals']), 'flag')}  "
              f"{measured.title(c['title'], measured.for_case(ws, c))}")
    if not rows:
        print("No finding." if args.all else "No finding in progress.")
    return 0


def _show(ws: Path, args) -> int:
    print(json.dumps(store.LocalWorkQueue(ws).get(args.case_id), indent=1, sort_keys=True))
    return 0


def _merge(ws: Path, args) -> int:
    c = edit.merge(ws, args.keep, args.other, who=args.who, source=args.source,
                   reason=args.reason, duplicate=args.duplicate)
    print(f"Merged finding {args.other} into finding {c['case_id']}.")
    return 0


def _split(ws: Path, args) -> int:
    c = edit.split(ws, args.case_id, [x for x in args.signals.split(",") if x],
                   cause_label=args.cause_label, title=args.title, who=args.who,
                   source=args.source, reason=args.reason)
    print(f"Split into a new finding, {c['case_id']}.")
    return 0


def _close(ws: Path, args) -> int:
    edit.close(ws, args.case_id, as_=args.as_, reason=args.reason, who=args.who,
               source=args.source, end_items=args.end_items)
    print(f"Finding {args.case_id} is done: {edit.CLOSE_WORDS[args.as_]}."
          + (" Its items that waited on you are marked not needed." if args.end_items else ""))
    return 0


def _reopen(ws: Path, args) -> int:
    edit.reopen(ws, args.case_id, reason=args.reason, who=args.who, source=args.source)
    print(f"Finding {args.case_id} was reopened; it is in progress again.")
    return 0


def _goal(ws: Path, args) -> int:
    c = edit.name_goal(ws, args.case_id, args.goal, who=args.who, source=args.source,
                       reason=args.reason, auto=args.auto)
    if args.auto:
        from ascender.cases import main_goal
        gid = c["goal"].get("goal_id")
        print(f"Finding {c['case_id']}'s main goal is worked out again: "
              + (f"{gid} ({main_goal.words(c['goal'])})." if gid else
                 f"none ({c['goal'].get('why')})."))
        return 0
    print(f"Finding {c['case_id']} is linked to goal {args.goal} of pool {c['pool_id']}.")
    return 0


def _ask(ws: Path, args) -> int:
    c, opened = edit.ask(ws, args.question, pool_id=args.pool, who=args.who, source=args.source,
                         cause_label=args.cause_label, goal=args.goal)
    print(("Opened finding " if opened else "Added the question to finding in progress ")
          + c["case_id"] + ".")
    return 0


def _human(p: argparse.ArgumentParser) -> None:
    p.add_argument("--who", required=True, help="who made this choice")
    p.add_argument("--source", choices=("chat", "inbox"), default="chat")


def add_parser(top: "argparse._SubParsersAction") -> None:
    g = top.add_parser("group", help="group waiting flags into findings (the agent's step)")
    gs = g.add_subparsers(dest="group_command", required=True)
    d = gs.add_parser("draft", help="write a grouping to start from")
    d.add_argument("--workspace", default=None)
    d.add_argument("--out", default=None)
    d.set_defaults(func=lambda a: _run(_group_draft, a))
    for name, fn in (("check", _group_check), ("apply", _group_apply)):
        s = gs.add_parser(name)
        s.add_argument("--workspace", default=None)
        s.add_argument("--file", required=True)
        s.set_defaults(func=lambda a, fn=fn: _run(fn, a))

    cs = top.add_parser("cases", help="list findings in progress, most important goal first")
    cs.add_argument("--workspace", default=None)
    cs.add_argument("--all", action="store_true", help="done findings too")
    cs.set_defaults(func=lambda a: _run(_cases, a))

    c = top.add_parser("case", help="show a finding, or record the owner's choice on it")
    sub = c.add_subparsers(dest="case_command", required=True)
    s = sub.add_parser("show", help="a finding's whole record (its case.json), as JSON")
    s.add_argument("case_id")
    s.set_defaults(func=lambda a: _run(_show, a))
    m = sub.add_parser("merge", help="merge OTHER into KEEP")
    m.add_argument("keep")
    m.add_argument("other")
    m.add_argument("--reason", required=True)
    m.add_argument("--duplicate", action="store_true", help="OTHER is a duplicate of KEEP")
    _human(m)
    m.set_defaults(func=lambda a: _run(_merge, a))
    sp = sub.add_parser("split", help="move some flags into a new finding")
    sp.add_argument("case_id")
    sp.add_argument("--signals", required=True, metavar="FP,FP",
                    help="the flags' fingerprints, comma separated")
    sp.add_argument("--cause-label", required=True)
    sp.add_argument("--title", required=True)
    sp.add_argument("--reason", required=True)
    _human(sp)
    sp.set_defaults(func=lambda a: _run(_split, a))
    cl = sub.add_parser("close", help="end a finding as done: nothing to do, or can't tell "
                        "from here")
    cl.add_argument("case_id")
    cl.add_argument("--as", dest="as_", required=True, choices=edit.OWNER_CLOSE)
    cl.add_argument("--reason", required=True)
    cl.add_argument("--end-items", action="store_true",
                    help="mark every item of this finding that waits on you as not needed "
                         "(the page's \"Not worth it\"). Without it, a close still ends the "
                         "items about the finding's own steps, which can never work once it "
                         "is done; this also ends the rest, such as a hand score")
    _human(cl)
    cl.set_defaults(func=lambda a: _run(_close, a))
    r = sub.add_parser("reopen", help="put a done finding back in progress")
    r.add_argument("case_id")
    r.add_argument("--reason", required=True)
    _human(r)
    r.set_defaults(func=lambda a: _run(_reopen, a))
    go = sub.add_parser("goal", help="choose a finding's main goal from its pool's goals, "
                        "or hand it back to the order of goals (--auto)")
    go.add_argument("case_id")
    which = go.add_mutually_exclusive_group(required=True)
    which.add_argument("--goal", help="a goal id of the pool in objective.yaml")
    which.add_argument("--auto", action="store_true",
                       help="drop the owner's choice: the main goal is worked out again")
    go.add_argument("--reason", required=True)
    _human(go)
    go.set_defaults(func=lambda a: _run(_goal, a))
    for p in (s, m, sp, cl, r, go):
        p.add_argument("--workspace", default=None)
    # Phase 4: running a case, stage by stage; the inbox read side; approvals.
    from ascender.cases import run_cli
    run_cli.add_case_commands(sub)
    run_cli.add_top(top)

    a = top.add_parser("ask", help="start a finding from a typed question")
    a.add_argument("question")
    a.add_argument("--workspace", default=None)
    a.add_argument("--pool", default=None)
    a.add_argument("--goal", default=None)
    a.add_argument("--cause-label", default=None)
    _human(a)
    a.set_defaults(func=lambda a: _run(_ask, a))
