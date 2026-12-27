"""`ascender bootstrap ...`: first-time setup.

    ascender bootstrap status [--workspace W] [--host claude-code|codex|other] [--json]
    ascender bootstrap files draft --by WHO --clone NAME=PATH ... [--env NAME ...]
                                   [--days N | --start DAY]
    ascender bootstrap files approve --digest CODE --who NAME --quote "..."
    ascender bootstrap guard --host claude-code|codex|other [--write | --owner-set-up
                             --digest CODE --who NAME --quote "..."]
    ascender bootstrap baselines [approve --digest CODE --who NAME --quote "..."]
    ascender bootstrap cost [approve] --pool P [--set KEY=VALUE ...] [--digest CODE
                            --who NAME --quote "..."]
    ascender bootstrap fast start --workspace W --host claude-code|codex|other
                            [--digest CODE --who NAME --quote "..."]
    ascender bootstrap fast draft --workspace W --by WHO [tweaks ...]
    ascender bootstrap fast approve --workspace W --digest CODE --who NAME --quote "..."
    ascender bootstrap fast capture --workspace W
    ascender bootstrap report [--workspace W] [--json] [--write]
    ascender bootstrap note add --text "..." | note close NOTE_ID [--why "..."]

`status` is read-only and offline; see ascender/bootstrap/status.py.
`files` drafts setup step D's three small files and writes them on the
owner's yes; see ascender/bootstrap/files.py. `guard` shows the guard
rules in the agent host's own form and writes them on the owner's yes; see
ascender/bootstrap/guard.py. `baselines` writes each pool's first baselines
file ("none yet") on the owner's yes; see ascender/bootstrap/baselines.py.
`cost` puts a pool's drafted cost model in use, with the owner's values, on
their yes; see ascender/bootstrap/cost.py. `fast` is the draft-and-approve
fast path: two yeses (the reads, then every file at once); see
ascender/bootstrap/fast.py. `report` says what setup did, from the
workspace's records, and `note` is the agent's record of a step done
outside Ascender's commands; see ascender/bootstrap/setup_report.py. The skills step (phase A) has
no `bootstrap` command of its own: it is `ascender skills link`
(ascender/skill_links.py), and `status` checks it.
"""
from __future__ import annotations

import argparse
from typing import Any

from ascender.bootstrap import baselines, cost, files, guard


def _status(args: argparse.Namespace) -> int:
    from ascender.bootstrap import status
    return status.run(args)


def add_parser(top: Any) -> None:
    p = top.add_parser("bootstrap", help="first-time setup, phases A to E: where it "
                                           "stands, the guard, the step D files and "
                                           "the first baselines files")
    sub = p.add_subparsers(dest="bootstrap_command", required=True)
    q = sub.add_parser("status", help="each setup step: done, next, waiting on you, ready "
                                      "or not yet, and what waits until when (read-only, "
                                      "offline; sends nothing)")
    q.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    q.add_argument("--host", choices=guard.HOSTS, default=None,
                   help="the agent host, for the guard step (default: the one whose guard "
                        "file is in the workspace)")
    q.add_argument("--json", action="store_true", help="the same, as JSON, for the skill")
    q.set_defaults(func=_status)
    files.add_parser(sub)
    guard.add_parser(sub)
    baselines.add_parser(sub)
    cost.add_parser(sub)
    from ascender.bootstrap import fast, setup_report
    fast.add_parser(sub)
    setup_report.add_parser(sub)
