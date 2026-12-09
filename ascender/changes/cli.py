"""CLI for change signals (plan Phase 5).

    ascender changes [--day D ...]       compare each snapshot with the last one
                                         that holds the same part; write
                                         changes/<day>.json and the inbox items
    ascender pool confirm-epp --pool P --epp NAME --since DAY --who W
                              [--old-role spare|retired] [--source chat|inbox]
                                         the owner confirms a new active EPP:
                                         cluster.yaml records the date, the day
                                         is marked mixed
    ascender pool mixed [--pool P]       every mixed day, and why
    ascender pool routers --pool P [--day D]
                                         the router timeline for a stored day
                                         (default the newest) and its class:
                                         together, handover, one or not known
    ascender changes code-review [--day D ...] [--pool P]
                                         for each new llm-d or vLLM version:
                                         the review material, or an inbox item
                                         saying what is missing
    ascender changes code-review --post FOLDER
                                         the agent's review.md to the inbox,
                                         as a draft

`changes` is a cheap step and may run unattended. `changes code-review`
runs read-only git in local clones (ascender.codereview, imported only
here, so the tick never loads it); it may run unattended too.
`pool confirm-epp` is the owner's choice: it names who, and refuses when
ASCENDER_UNATTENDED is set. `pool routers` only reads stored days.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Optional

from ascender import unattended
from ascender.changes import rollout, run
from detectors.core import scope


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _changes(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    return run.run(ws, days=args.day)


def _code_review(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    from ascender import codereview    # not at the top: the tick must not import it
    if args.post:
        if args.review_day or args.pool:
            print("REFUSED: --post takes only the folder; --day and --pool are for preparing")
            return 2
        try:
            res = codereview.post_review(ws, args.post, by=args.by)
        except codereview.ReviewError as exc:
            print(f"REFUSED: {exc}")
            return 2
        if res["state"] == "already":
            print(f"Already posted as {res['item_id']} ({res['path']}); nothing to do.")
        else:
            print(f"Posted as a draft: {res['path']} (kind code-review). The owner answers it.")
        return 0
    try:
        return codereview.prepare(ws, days=args.review_day, pool=args.pool, by=args.by)
    except (codereview.ReviewError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _confirm(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        res = rollout.confirm_epp(ws, pool_id=args.pool, epp=args.epp, since=args.since,
                                  who=args.who, source=args.source, old_role=args.old_role)
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (rollout.RolloutError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    for line in res["changed"] or ["cluster.yaml already says so; nothing to change"]:
        print(f"cluster.yaml: {line}")
    if res.get("epp_mode") == "active-active":
        print(f"pool {args.pool} is active-active: no other router was demoted, and "
              f"{args.since} is not marked mixed")
    else:
        print(f"{args.since} is marked mixed for pool {args.pool}" if res["marked_mixed"] else
              f"{args.since} was already marked mixed for pool {args.pool}")
    seen = res["seen"]
    if not seen.get("seen"):
        print(f"Note: {seen.get('why')}.")
    return 0


def _mixed(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    cluster = scope.load_cluster(ws / "cluster.yaml")
    pools = [args.pool] if args.pool else cluster.pool_ids()
    any_ = False
    for pid in pools:
        for day, why in rollout.mixed_days(ws, pid).items():
            any_ = True
            print(f"{pid} {day}: {'; '.join(why)}")
    if not any_:
        print("No mixed day.")
    return 0


def _routers(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    from ascender import routers
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
    except scope.ScopeError as exc:
        print(f"STOPPED: {exc}")
        return 1
    if args.pool not in cluster.pool_ids():
        print(f"STOPPED: pool {args.pool} is not declared in cluster.yaml")
        return 1
    days = sorted(p.parent.parent.name for p in (ws / "snapshots").glob(
        "*/verdict/summary.json")) if (ws / "snapshots").is_dir() else []
    day = args.day or (days[-1] if days else None)
    if day is None:
        print("STOPPED: no stored day has a verdict yet")
        return 1
    res = routers.pool_day(ws, day, args.pool, cluster.pool(args.pool).namespace,
                           with_timeline=True)
    for line in routers.timeline_lines(res):
        print(line)
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    c = top.add_parser("changes", help="change flags: compare snapshots, re-check done "
                                       "findings, ask about pools (Phase 5)")
    c.add_argument("--workspace", default=None)
    c.add_argument("--day", action="append", default=None, metavar="DAY",
                   help="only this snapshot day (repeat for several)")
    c.set_defaults(func=_changes)
    csub = c.add_subparsers(dest="changes_command")
    cr = csub.add_parser("code-review", help="review a new llm-d or vLLM version against "
                                             "the pool's findings, in progress and done "
                                             "(Phase 5)")
    cr.add_argument("--workspace", default=None)
    cr.add_argument("--day", dest="review_day", action="append", default=None, metavar="DAY",
                    help="only this day's changes (repeat for several; default every day "
                         "with a changes/<day>.json)")
    cr.add_argument("--pool", default=None, help="only this pool")
    cr.add_argument("--post", default=None, metavar="FOLDER",
                    help="post FOLDER's review.md to the inbox as a draft")
    cr.add_argument("--by", default="agent session", help="who runs this step")
    cr.set_defaults(func=_code_review)

    p = top.add_parser("pool", help="the owner's choices about a pool's EPPs (Phase 5)")
    sub = p.add_subparsers(dest="pool_command", required=True)
    ce = sub.add_parser("confirm-epp", help="confirm a new active EPP for a pool")
    ce.add_argument("--pool", required=True)
    ce.add_argument("--epp", required=True)
    ce.add_argument("--since", required=True, metavar="DAY")
    ce.add_argument("--old-role", choices=rollout.OLD_ROLES, default=None,
                    help="what the pool's old active EPP becomes (default spare; refused in "
                         "an active-active pool, where nothing is demoted)")
    ce.add_argument("--who", required=True, help="who made this choice")
    ce.add_argument("--source", choices=("chat", "inbox"), default="chat")
    ce.set_defaults(func=_confirm)
    mx = sub.add_parser("mixed", help="list mixed days")
    mx.add_argument("--pool", default=None)
    mx.set_defaults(func=_mixed)
    ro = sub.add_parser("routers", help="the pool's router timeline for a stored day, and "
                                        "whether its routers serve together (read-only)")
    ro.add_argument("--pool", required=True)
    ro.add_argument("--day", default=None, metavar="DAY",
                    help="the stored day (default the newest with a verdict)")
    ro.set_defaults(func=_routers)
    for x in (ce, mx, ro):
        x.add_argument("--workspace", default=None)
