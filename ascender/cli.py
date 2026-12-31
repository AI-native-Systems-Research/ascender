"""One CLI: `ascender <command>`."""
from __future__ import annotations

import argparse
import sys


def _lines_out_at_once() -> None:
    """Send each printed line out as soon as it ends (#424).

    Into a pipe or a file, Python holds printed lines back until its buffer
    fills or the command ends. An agent watching a long snapshot or tick
    then sees nothing and can't tell a working run from a stuck one. A
    stream that can't be set this way (a test's StringIO) is left as it is.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(line_buffering=True)


def main(argv: list[str] | None = None) -> int:
    _lines_out_at_once()
    # groundwork's old unattended flag name stops every command, before
    # anything else, whether or not the command reads the flag.
    from ascender import unattended
    unattended.refuse_old_name()
    parser = build_parser()
    args = parser.parse_args(argv)
    # A finding's short ID (F-33) works wherever its long ID does (#148).
    from ascender.cases import numbers
    why = numbers.resolve_args(args)
    if why:
        print(f"ascender: {why}", file=sys.stderr)
        return 2
    if args.command == "record":
        from ascender.recorder import cli as recorder_cli
        if not recorder_cli.resolve_workspace(args):
            return 2
    why = pause_refusal(args)
    if why:
        print(f"STOPPED: {why}")
        return 2
    return int(args.func(args) or 0)


def pause_refusal(args: argparse.Namespace) -> str | None:
    """Why a command's `--pause` (seconds between Prometheus requests) is
    refused, or None: below the default only when cluster.yaml's
    prometheus.min_pause_s allows it (ascender.recorder.pace). A
    prometheus.max_parallel_requests out of range is refused here too.
    Checked here,
    once, so no command that reads Prometheus can skip it."""
    if getattr(args, "pause", None) is None:
        return None
    from pathlib import Path

    from ascender.recorder import pace
    from detectors.core import facts
    ws = getattr(args, "workspace", None)
    if ws is None:
        try:
            ws = facts.find_workspace()
        except facts.FactsError:
            ws = None          # no workspace yet (a first setup): the default holds
    prom = pace.workspace_prom(Path(ws) if ws else None)
    try:
        pace.check_pause(args.pause, prom)
        pace.max_parallel(prom)       # the most requests open at once: 1 to the hard limit
    except pace.PaceError as exc:
        return str(exc)
    return None


def build_parser() -> argparse.ArgumentParser:
    """Every command's parser, built and run nothing. Tests use it to check
    that the commands a skill or `ascender move-on` names really exist."""
    parser = argparse.ArgumentParser(prog="ascender")
    sub = parser.add_subparsers(dest="command", required=True)
    # Phase 0a: the stand-alone recorder. Its subcommands are added by
    # ascender.recorder.cli.add_parser.
    from ascender.recorder import cli as recorder_cli
    recorder_cli.add_parser(sub)
    # recording.yaml's start, kept in step with the verdict chain (#416).
    from ascender.recorder import start as recording_start
    recording_start.add_parser(sub)
    # Phase 1 step 6: run each detector once per pool.
    from ascender import detect
    detect.add_parser(sub)
    # Phase 2: the snapshot-first daily run.
    from ascender.snapshot import daily as snapshot_daily
    snapshot_daily.add_parser(sub)
    # `ascender snapshot --redo DAY`, kept out of daily.py: the tick imports that.
    from ascender.snapshot import redo as snapshot_redo
    snapshot_redo.add_option(sub)
    from ascender import objective
    objective.add_parser(sub)
    # Phase 3: the goal check, the tick, and cases.
    from ascender import goals, tick
    from ascender.cases import cli as cases_cli
    goals.add_parser(sub)
    # The workload shape alert, and the replay of it and the SLO check.
    from ascender import shape
    shape.add_parser(sub)
    # The tier check: the router's flow control per pool (offline).
    from ascender import flow_control_cli
    flow_control_cli.add_parser(sub)
    # The tier check: each priority tier at busy moments, and its replay.
    from ascender import tiers
    tiers.add_parser(sub)
    # The evidence lines: what the SLO, shape and tier checks judged, window
    # by window (read only, from the saved check files).
    from ascender import evidence
    evidence.add_parser(sub)
    # The stall check: vLLM servers that hung, from the 30 s steps (offline).
    from ascender import stalls
    stalls.add_parser(sub)
    # The router check: which router served, and each takeover judged.
    from ascender import routers
    routers.add_parser(sub)
    # Busy periods: each pool's busy windows, the goals and rules judged on them.
    from ascender import busy_cli
    busy_cli.add_parser(sub)
    # Room at peak: could each role lose one server at its busiest time (offline).
    from ascender import room
    room.add_parser(sub)
    tick.add_parser(sub)
    cases_cli.add_parser(sub)
    # What this machine and session can do for a study, found before a
    # study needs it (cheap-step rules, phase 1).
    from ascender import preflight
    preflight.add_parser(sub)
    # Phase 5: change signals, and the owner's EPP rollout command.
    from ascender.changes import cli as changes_cli
    changes_cli.add_parser(sub)
    # cluster.yaml changed only with the owner's go (owner, 2026-12-02).
    from ascender import cluster_change
    cluster_change.add_parser(sub)
    # Later: the metrics report (read-only).
    from ascender import report
    report.add_parser(sub)
    # Phase 8: rules (library, onboarding, baselines, replay, health).
    from ascender.rules import cli as rules_cli
    rules_cli.add_parser(sub)
    # Phase 8: knowledge facts (check, draft, the owner's approval).
    from ascender import knowledge
    knowledge.add_parser(sub)
    # The local case page (owner only).
    from ascender.ui import server as ui_server
    ui_server.add_parser(sub)
    # The findings guide: each finding's path, and the run-cost record
    # (findings guide design, owner 2026-11-25). Read-only.
    from ascender import guide
    guide.add_parser(sub)
    # The standing rule: the steps Ascender may approve itself, turned on
    # or off by the owner (findings guide design, owner 2026-11-25).
    from ascender import standing_rule
    standing_rule.add_parser(sub)
    # The scheduled run's moving-on step after the tick, and the page's
    # request queue (findings guide design, owner 2026-11-25).
    from ascender import moving_on
    moving_on.add_parser(sub)
    # First-time setup, phases A to E: where it stands.
    from ascender.bootstrap import cli as bootstrap_cli
    bootstrap_cli.add_parser(sub)
    # The skills linked from this clone into each agent's skills folder, on
    # the owner's yes. Attended only.
    from ascender import skill_links
    skill_links.add_parser(sub)
    # The BLIS simulator, run by Ascender itself (issue #209):
    # the facts the pinned binary gives about itself.
    from ascender.sim import cli as sim_cli
    sim_cli.add_parser(sub)
    return parser


if __name__ == "__main__":
    sys.exit(main())
