"""`ascender busy`: busy periods (ascender/busy.py) and the busy rules pass.

    ascender busy check --day D [--pool P] [--redo]
        find the day's busy windows, write verdict/busy.json and print them.
        Offline.
    ascender busy replay [--from D --to D] [--config FILE] [--out DIR]
        for each stored day: the windows found, the goals judged on them, and
        the busy flags that would be raised. It writes nothing in use, so
        the busy settings (windows.yaml) can be tuned before anything is
        turned on.
    ascender busy rules --day D --pool P [--scratch DIR]
        the rule pack on the day's busy windows, through a local Prometheus
        loaded with the stored raw data (ascender/busy_rules.py). Needs
        `ascender rules tools install` done once.

This module is not part of the tick: the tick runs ascender/busy.py only.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import busy as busymod
from detectors.core import files, scope

REPLAY_SCHEMA = "busy-replay/1"


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _cmd_check(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        if args.pool:
            cluster = scope.load_cluster(ws / "cluster.yaml")
            if args.pool not in cluster.pool_ids():
                print(f"STOPPED: pool {args.pool!r} is not in cluster.yaml")
                return 1
        doc, ran = busymod.run(ws, args.day, redo=args.redo)
    except busymod.BusyError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Busy periods for {args.day}"
          + ("" if ran else " (already found; --redo to look again)") + ":")
    for line in busymod.lines(doc):
        if args.pool and not line.startswith(f"{args.pool}:"):
            continue
        print(f"  {line}")
    if ran:
        print(f"  Wrote {busymod.path_for(ws, args.day)}. The goals are judged on these windows "
              f"at the next goal check (`ascender goals --day {args.day} --redo` for this "
              "day).")
    return 0


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #


def replay(ws: Path, *, start: Optional[str] = None, end: Optional[str] = None,
           config_file: Optional[Path] = None) -> dict[str, Any]:
    """Per stored day with a verdict: the windows found and, per goal, the
    busy results and the flags they would raise. Writes nothing."""
    from ascender import goals, slo
    from ascender.tier_replay import stored_days
    ws = Path(ws).resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    config, digest = busymod.load_config(ws, config_file)
    objective, _sha = goals.objective_doc(ws)
    days, skipped = stored_days(ws, start, end)
    per_day: dict[str, Any] = {}
    flags: list[dict[str, Any]] = []
    for day in days:
        bdoc = busymod.find_day(ws, day, cluster=cluster, config=config, digest=digest)
        views = goals.pool_views(ws, day, cluster)
        series = goals.Series(ws / "snapshots" / day)
        cache = slo.Cache(ws, cluster)
        cache.seed(day, views, series)
        stored = goals.read(ws, day) or {}
        judged: dict[str, Any] = {}
        for pool in cluster.pools:
            pool_doc = ((objective or {}).get("pools") or {}).get(pool.id) or {}
            rows = []
            old = {str(g.get("id")): g for g in
                   ((stored.get("pools") or {}).get(pool.id) or {}).get("goals") or []}
            for g in pool_doc.get("goals") or []:
                gid = str(g.get("id"))
                row = old.get(gid) or goals._day_row(g, views[pool.id], series, day)
                sets = goals.busy_sets(g, views[pool.id], series, day,
                                       (bdoc.get("pools") or {}).get(pool.id), pool_doc,
                                       cache=cache)
                rows.append({"id": gid, "day": row.get("result"),
                             "day_value": row.get("value_text"), "sets": sets,
                             "words": goals.day_and_busy_words(dict(row, sets=sets))})
                if row.get("result") != "missed":
                    for name, b in sorted(sets.items()):
                        if b.get("result") == "missed" and not b.get("busy_most_of_day"):
                            flags.append({"day": day, "pool": pool.id, "goal": gid,
                                          "set": name, "summary": goals.set_words(name, b)})
            judged[pool.id] = rows
        series._cache.clear()
        per_day[day] = {"busy": bdoc, "goals": judged}
    return {"schema": REPLAY_SCHEMA, "days": days, "skipped_no_verdict": skipped,
            "config": {"file": str(config_file) if config_file else busymod.CONFIG,
                       "sha256": digest},
            "flags_would_be": flags, "per_day": per_day}


def replay_lines(rep: Mapping[str, Any]) -> list[str]:
    out = [f"Busy periods replay: {len(rep['days'])} day(s)"
           + (f", {rep['days'][0]} to {rep['days'][-1]}" if rep["days"] else "")
           + f"; settings from {rep['config']['file']}."]
    if rep["skipped_no_verdict"]:
        out.append(f"Left out (no verdict yet): {', '.join(rep['skipped_no_verdict'])}.")
    for day, d in rep["per_day"].items():
        out.append(f"{day}:")
        out += [f"  {line}" for line in busymod.lines(d["busy"])]
        for pid, rows in sorted(d["goals"].items()):
            for r in rows:
                if r.get("words"):
                    out.append(f"  {pid} {r['id']}: {r['words']}")
    n = len(rep["flags_would_be"])
    out.append(f"{n} busy flag(s) would be raised"
               + (": " + "; ".join(f"{f['day']} {f['pool']} {f['goal']} ({f['set']})"
                                    for f in rep["flags_would_be"]) if n else "")
               + ". They are only for watching until you add busy to turned_on in "
                 "rules/watch-only.yaml.")
    return out


def _cmd_replay(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        rep = replay(ws, start=args.start, end=args.end,
                     config_file=Path(args.config).expanduser() if args.config else None)
    except busymod.BusyError as exc:
        print(f"STOPPED: {exc}")
        return 1
    text = "\n".join(replay_lines(rep)) + "\n"
    if args.out:
        folder = Path(os.path.expanduser(args.out))
        snaps = (ws / "snapshots").resolve()
        if folder.resolve() == snaps or snaps in folder.resolve().parents:
            print("STOPPED: the --out folder must not be inside the snapshots")
            return 1
        folder.mkdir(parents=True, exist_ok=True)
        files.atomic_write_text(folder / "report.txt", text)
        files.atomic_write_text(folder / "report.json",
                                json.dumps(rep, indent=1, sort_keys=True, allow_nan=False) + "\n")
        print(f"Wrote {folder / 'report.txt'} and report.json.")
    else:
        print(text, end="")
    return 0


# --------------------------------------------------------------------------- #
# The busy rules pass
# --------------------------------------------------------------------------- #


def _cmd_rules(args: argparse.Namespace) -> int:
    from ascender import busy_rules
    from ascender.rules import promlocal, replay as rp
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        res = busy_rules.run(ws, args.day, args.pool,
                             scratch=Path(args.scratch).expanduser() if args.scratch else None,
                             only=[x for x in (args.only or "").split(",") if x],
                             say=lambda s: print(f"  {s}"))
    except promlocal.ToolError as exc:
        print(f"Not run: {exc}")
        return 1
    except (busy_rules.BusyRulesError, busymod.BusyError, rp.ReplayError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    for line in busy_rules.lines(args.pool, res):
        print(f"  {line}")
    print(f"  Wrote {busymod.rules_path_for(ws, args.day)}. `ascender tick --snapshot "
          f"{args.day}` turns its flags into busy flags (watch-only until busy is in "
          "turned_on in rules/watch-only.yaml).")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("busy", help="busy periods: each pool's busy windows, and the goals "
                                    "and rules judged on them (offline)")
    sub = p.add_subparsers(dest="busy_command", required=True)
    c = sub.add_parser("check", help="find one day's busy windows and write verdict/busy.json")
    c.add_argument("--workspace", default=None)
    c.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    c.add_argument("--pool", default=None, help="print this pool only")
    c.add_argument("--redo", action="store_true", help="look again even if found before")
    c.set_defaults(func=_cmd_check)
    r = sub.add_parser("replay", help="the busy windows, busy goal results and flags on every "
                                      "stored day (writes nothing in use)")
    r.add_argument("--workspace", default=None)
    r.add_argument("--from", dest="start", default=None, help="first day, YYYY-MM-DD")
    r.add_argument("--to", dest="end", default=None, help="last day, YYYY-MM-DD")
    r.add_argument("--config", default=None, help="a windows.yaml to try instead of the "
                                                  "workspace's (its busy: section)")
    r.add_argument("--out", default=None, help="a folder for report.txt and report.json")
    r.set_defaults(func=_cmd_replay)
    b = sub.add_parser("rules", help="the rule pack on one day's busy windows, through a local "
                                     "Prometheus loaded with the stored raw data")
    b.add_argument("--workspace", default=None)
    b.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    b.add_argument("--pool", required=True)
    b.add_argument("--scratch", default=None, help="an empty folder for the local copy (default: "
                                                   "a temporary one, removed after)")
    b.add_argument("--only", default=None, help="comma-separated rule IDs (default: every rule "
                                                "the library marks judge or context)")
    b.set_defaults(func=_cmd_rules)
