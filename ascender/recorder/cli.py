"""`ascender record ...` subcommands.

Each recorder module adds its own subcommands through a `register(sub)`
function, so the two halves never edit the same file.

The workspace: `--workspace PATH` when given. Otherwise $ASCENDER_WORKSPACE.
Otherwise the current folder, when it holds a cluster.yaml. Otherwise the
command stops and says so (exit 2), naming the workspaces under
~/ascender-workspaces and how to pick one: it never picks one on its own
(issue #150). No default path names a cluster.
"""
from __future__ import annotations

import argparse
import sys


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("record", help="Phase 0a stand-alone recorder")
    sub = p.add_subparsers(dest="record_command", required=True)
    from ascender.recorder import daily, leftout, lists, rawdata, record, so_far
    lists.register(sub)
    record.register(sub)
    rawdata.register(sub)
    daily.register(sub)
    leftout.register(sub)
    so_far.register(sub)


def resolve_workspace(args: argparse.Namespace) -> bool:
    """Fill in args.workspace when it was not given. False (and a message
    on stderr) when the workspace cannot be told."""
    if getattr(args, "workspace", "") is not None:
        return True
    from detectors.core import facts
    try:
        args.workspace = str(facts.find_workspace())
    except facts.FactsError as exc:
        print(f"ascender record: {exc}", file=sys.stderr)
        return False
    return True
