"""`ascender snapshot --redo DAY`: record one day afresh (issue #417).

A day can be recorded with another day's question list, or go wrong in some
other way. This moves the day's folder aside (never deleted) and records the
day again, as the daily run records a new day. It is a preview unless
`--confirm` is given. It refuses a day the verdict ledger holds, and a day
Prometheus no longer fully holds.

It is its own module because the tick imports ascender.snapshot.daily and
must never reach what this imports (the setup files, and through them the
owner's choices). Only ascender/cli.py imports it.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import yaml

from ascender.collect import collect as coll
from ascender.snapshot import daily, verdict as vd

#: Where a redone day's old folder is kept, under snapshots/.
SET_ASIDE = "_set-aside"
REDONE = "snapshot-day-redone"


class RedoRefused(Exception):
    pass


def redo_check(ws: Path, day: str, now: datetime) -> date:
    """The day to record afresh, or RedoRefused saying why not."""
    from ascender.bootstrap import files as bfiles
    from ascender.recorder import daily as rdaily
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise RedoRefused(f"{day!r} is not a day like YYYY-MM-DD") from None
    if not (ws / "snapshots" / day).is_dir():
        raise RedoRefused(f"no snapshot folder for {day}, so there is nothing to redo. "
                          "`ascender snapshot` records a due day by itself")
    if day > daily.newest_finished_day(now):
        raise RedoRefused(f"{day} is not a finished day yet")
    if d < rdaily.recording_start(ws):
        raise RedoRefused(f"{day} is before the recording start in recording.yaml, so the "
                          "daily run does not record it")
    if vd.verdict_for(ws, day) is not None:
        raise RedoRefused(f"the verdict ledger already holds {day}: its verdict was judged "
                          "from this snapshot, and every later verdict builds on it. "
                          "Recording the day again would leave that verdict without its "
                          f"data, so the folder stays. `ascender snapshot check --day {day}` "
                          "checks it; to judge it again, the verdict chain must be started "
                          "again from that day (ask the owner)")
    try:
        oldest, _notes = bfiles.oldest_held(ws, now.date())
    except bfiles.FilesError as exc:
        raise RedoRefused(f"cannot tell whether Prometheus still holds the whole of {day}: "
                          f"{exc}") from None
    if d < oldest:
        raise RedoRefused(f"Prometheus no longer holds the whole of {day}: the oldest day it "
                          f"fully holds is {oldest.isoformat()}. Recording it again would "
                          "lose data, so the folder stays as it is")
    return d


def redo(ws: Path, day: str, *, confirm: bool, pause_s: float = 0.5,
         now: Optional[datetime] = None,
         record_fn: Optional[Callable[[Path, date], int]] = None,
         out: Callable[[str], None] = print) -> int:
    """Move a day's snapshot folder aside (never deleted) and record the day
    afresh. Preview by default: it sends and changes nothing."""
    from ascender import ledger
    from ascender.recorder import daily as rdaily, lists as rlists
    ws = Path(ws).expanduser().resolve()
    now = now or datetime.now(timezone.utc)
    try:
        d = redo_check(ws, day, now)
    except RedoRefused as exc:
        out(f"REFUSED: {exc}.")
        return 1
    folder = ws / "snapshots" / day
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    aside = ws / "snapshots" / SET_ASIDE / f"{day}.{stamp}"
    why = rlists.list_not_built(folder)
    host, broken = _host(ws)
    if broken and confirm:
        out(f"REFUSED: {broken}, so {day} cannot be recorded again. Nothing was moved.")
        return 1
    if not confirm:
        out(f"Redo plan for {day}. Nothing is sent or changed by this preview.")
        if why is not None:
            out(f"  {day} was recorded with another day's list: {why}.")
        out(f"1. Move {folder} aside to {aside} (kept, never deleted).")
        if coll.read_outcome(folder) is not None:
            out(f"   Its kubectl capture stays there too: kubectl shows only the present, so "
                f"{day}'s cluster config is captured again only while the day is less than "
                "a day old.")
        out(f"2. Record {day} afresh, as the daily run records a new day: its own question "
            f"list, every question, the raw data. About as many GET requests to "
            f"{host or 'the Prometheus host'} as a new day takes.")
        out("3. The next `ascender snapshot` runs the verdicts that waited on it.")
        if broken:
            out(f"Fix this first: {broken}. --confirm is refused until then.")
            return 1
        out("Re-run with --confirm to do it.")
        return 2
    aside.parent.mkdir(parents=True, exist_ok=True)
    folder.rename(aside)
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        REDONE, who="agent", source="agent", cluster_id=_cluster_id(ws),
        pool_id=ledger.CLUSTER, snapshot_id=day, key=[REDONE, day, stamp],
        detail={"day": day, "set_aside": str(aside.relative_to(ws)),
                "list_not_built": why})])
    out(f"Moved {day}'s folder aside to {aside}. Recording {day} afresh.")
    rc = (record_fn or (lambda w, x: rdaily.run_daily(w, pause_s=pause_s, out=out,
                                                       only=[x])))(ws, d)
    return 1 if rc else 0


def _host(ws: Path) -> tuple[Optional[str], Optional[str]]:
    """(the Prometheus host, None), or (None, why cluster.yaml does not name it)."""
    from ascender.recorder import record
    try:
        return record._prom_host(ws), None
    except SystemExit as exc:
        return None, str(exc)
    except (OSError, ValueError, AttributeError, yaml.YAMLError) as exc:
        return None, f"cluster.yaml cannot be read ({type(exc).__name__}: " \
                     f"{' '.join(str(exc).split())})"


def _cluster_id(ws: Path) -> str:
    try:
        return str(daily.cluster_doc(ws).get("cluster_id") or "")
    except (OSError, yaml.YAMLError):
        return ""


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: argparse.Namespace) -> int:
    if args.redo is None:
        return daily._cmd_run(args)
    ws = daily._ws(args)
    if ws is None:
        return 2
    return redo(ws, args.redo, confirm=args.confirm, pause_s=args.pause)


def add_option(top: "argparse._SubParsersAction") -> None:
    """Add `--redo` to `ascender snapshot`. Call it after daily.add_parser."""
    p = top.choices["snapshot"]
    p.add_argument("--redo", default=None, metavar="DAY",
                   help="record one day afresh: move its folder aside (kept) and record it "
                        "again (preview unless --confirm)")
    p.set_defaults(func=_cmd)
