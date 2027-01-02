"""`ascender recording set-start DAY`: move the first day the daily run
records, and keep the verdict chain in step with it (issue #416).

Two settings decide where Ascender starts: recording.yaml's `start` (which
days the daily run records) and the verdict chain (seed.json's
`first_day`, then each day after the newest verdict). Moving the start by
hand can leave them apart:

- **Later, over a day that is not complete.** That day is no longer due,
  so it is never recorded, and the chain waits on it for good. Here the
  chain starts again: its verdicts and state are set aside in a dated
  folder (never deleted), and the next `ascender snapshot` runs verdicts
  from the new start.
- **Later, with every day in between complete.** Only the start moves. The
  chain goes on through those days as before.
- **Earlier.** The new early days are recorded, but the chain starts after
  them and never judges them. With `--restart` the chain starts again from
  the new start, and the verdicts run again offline from the stored data.

Without `--confirm` it only prints what it would do: nothing is sent or
changed. With it: the set-aside (when the chain starts again), then
recording.yaml with only `start` changed and a dated copy of the old file
kept (`recording.yaml.bak-<day>`), then one event in events.jsonl.

What a restart sets aside, under `set-aside/verdicts-<day>/`: everything in
tool-state/ but the seeds (`_seeds/`) and the asked-once versions marker;
each judged day's `verdict/` and `state-after/` (its snapshot.json is
copied there, then written again without the verdict); and those days'
lines in signals/ticks.jsonl, so the next tick runs them again from the new
verdicts. The ledger and seed.json are for the whole workspace, so a
restart covers every pool. Findings are not changed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from detectors.core import files

KIND = "recording-start-changed"
SET_ASIDE = "set-aside"
RECORD = "set-aside.json"
COMMAND = "ascender recording set-start"
_START_LINE = re.compile(r"^start:[^\n]*$", re.M)


class StartError(ValueError):
    pass


def _days(first: date, last: date) -> list[date]:
    return [date.fromordinal(n) for n in range(first.toordinal(), last.toordinal() + 1)]


def _today(today: Optional[date]) -> date:
    return today or datetime.now(timezone.utc).date()


def _span(days: list[str]) -> str:
    if not days:
        return "none"
    return days[0] if len(days) == 1 else f"{days[0]} to {days[-1]} ({len(days)} days)"


def _completer(ws: Path) -> Callable[[str], bool]:
    """Whether a day is complete, the way the verdicts wait for it: for the
    watched pools only while a pool is onboarding."""
    from ascender.snapshot import daily as sdaily
    from detectors.core import scope
    watched = sdaily._watched(ws, scope.load_cluster(ws / "cluster.yaml"))
    return lambda s: sdaily._complete(ws, s, watched)


def chain_first(ws: Path) -> Optional[str]:
    """The verdict chain's first day, or None: no verdict yet."""
    from ascender.snapshot import verdict as vd
    lines = vd.ledger(ws)
    if not lines:
        return None
    return (vd.seed_info(ws) or {}).get("first_day") or lines[0]["day"]


def waits_before(ws: Path, start: date, today: Optional[date] = None,
                 complete: Optional[Callable[[str], bool]] = None) -> list[str]:
    """The days before `start` the verdict chain still has to judge and that
    are not complete. The daily run never records them, so the chain would
    wait on the first of them for good. Empty with no verdict yet."""
    from ascender.snapshot import verdict as vd
    first = chain_first(ws)
    if first is None:
        return []
    nxt = max(date.fromisoformat(first),
              date.fromisoformat(vd.ledger(ws)[-1]["day"]) + timedelta(days=1))
    end = min(start, _today(today)) - timedelta(days=1)
    complete = complete or _completer(ws)
    return [d.isoformat() for d in _days(nxt, end) if not complete(d.isoformat())]


def unjudged(ws: Path, start: date, today: Optional[date] = None) -> list[str]:
    """The finished days from `start` that come before the verdict chain's
    first day and have a day folder: recorded, but never judged."""
    first = chain_first(ws)
    if first is None:
        return []
    end = min(date.fromisoformat(first), _today(today)) - timedelta(days=1)
    return [d.isoformat() for d in _days(start, end)
            if (Path(ws) / "snapshots" / d.isoformat()).is_dir()]


def chain_notes(ws: Path, today: Optional[date] = None) -> list[str]:
    """What `ascender bootstrap status` says about the chain and the start."""
    from ascender.recorder import daily
    start = daily.recording_start(ws)
    out = []
    stuck = waits_before(ws, start, today)
    if stuck:
        out.append(f"the verdict chain waits on {stuck[0]}, which is before the recording "
                   f"start {start} in recording.yaml: {stuck[0]} will never be recorded, so "
                   f"no later verdict runs. Run `{COMMAND} {start}` to see how the chain "
                   "starts again")
    early = unjudged(ws, start, today)
    if early:
        out.append(f"{_span(early)} recorded but not judged: the verdict chain starts on "
                   f"{chain_first(ws)}. `{COMMAND} {start} --restart` starts it again from "
                   f"{start}")
    return out


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #


def plan(ws: Path, new: date, *, restart: bool = False,
         today: Optional[date] = None) -> dict[str, Any]:
    """What `set-start` would do. Reads only. StartError when it cannot."""
    from ascender.recorder import daily
    from ascender.snapshot import seeds, verdict as vd
    ws = Path(ws)
    today = _today(today)
    try:
        old = daily.recording_start(ws)
    except (SystemExit, Exception) as exc:  # noqa: BLE001 - said in one line
        raise StartError(f"recording.yaml cannot be read ({exc}); fix it by hand first") \
            from None
    if new > today:
        raise StartError(f"{new} is after today ({today}); the start must be a day that has "
                         "begun")
    yesterday = today - timedelta(days=1)
    whole = lambda d: daily.day_complete(ws, d)           # noqa: E731
    due_now = [d.isoformat() for d in _days(new, min(old - timedelta(days=1), yesterday))
               if not whole(d)]
    not_due = [d.isoformat() for d in _days(old, min(new - timedelta(days=1), yesterday))
               if not whole(d)]
    lines = vd.ledger(ws)
    first = chain_first(ws)
    judged_later = unjudged(ws, new, today)
    # Days the next daily run records, but the chain starts after them.
    wont_judge = [d for d in due_now if first and d < first and d not in judged_later]
    stuck = waits_before(ws, new, today)
    do_restart = bool(lines) and (bool(stuck) or restart)
    out: dict[str, Any] = {
        "old": old.isoformat(), "new": new.isoformat(), "changed": new != old,
        "due_now": due_now, "not_due": not_due, "stuck": stuck,
        "first": first, "newest": lines[-1]["day"] if lines else None,
        "unjudged": judged_later, "wont_judge": wont_judge, "restart_asked": restart,
        "restart": do_restart, "running": (vd.state_root(ws) / vd.CLUSTER / vd.RUNNING
                                            ).is_file(),
        "days": [], "pools": [], "ticked": [], "findings": [], "seeded": {}}
    if not do_restart:
        return out
    days = [l["day"] for l in lines]
    root = vd.state_root(ws)
    out["days"] = days
    out["pools"] = sorted(p.name for p in root.iterdir()
                          if p.is_dir() and not p.name.startswith(("_", ".")))
    from ascender import tick
    out["ticked"] = sorted(set(tick.ticked(ws)) & set(days))
    out["findings"] = _findings(ws, set(days))
    for pid, rec in vd.pool_starts(vd.seed_info(ws)).items():
        p = seeds.seed_folder(ws, pid, rec["seed_id"]) / seeds.RECORD
        try:
            kind = json.loads(p.read_text(encoding="utf-8")).get("kind")
        except (OSError, ValueError):
            kind = None
        if kind != "empty":
            out["seeded"][pid] = rec["seed_id"]
    return out


def _findings(ws: Path, days: set[str]) -> list[str]:
    """The open findings seen on a day whose verdict is set aside."""
    from ascender.cases import store
    try:
        cases = store.LocalWorkQueue(ws).open_cases()
    except (OSError, ValueError):
        return []
    out = []
    for c in cases:
        seen = {d for s in c.get("signals") or [] for d in s.get("days") or []}
        if seen & days:
            out.append(str(c.get("number") or c["case_id"]))
    return out


def words(p: Mapping[str, Any]) -> list[str]:
    """The preview, in plain words."""
    out = [f"Recording start: {p['old']} now, {p['new']} after."
           if p["changed"] else f"Recording start: {p['old']}, unchanged."]
    if p["due_now"]:
        out.append(f"Days that become due (the next daily run records them): "
                   f"{_span(p['due_now'])}.")
    if p["not_due"]:
        out.append(f"Days that stop being due (not complete, and never recorded after "
                   f"this): {_span(p['not_due'])}.")
    if p["newest"] is None:
        out.append("Verdict chain: no verdict yet. The first verdict runs on the oldest "
                   f"recorded day from {p['new']} on.")
    else:
        out.append(f"Verdict chain: starts {p['first']}, newest verdict {p['newest']}.")
    if p["stuck"]:
        out.append(f"The chain would wait for good on {_span(p['stuck'])}: before the new "
                   "start, not complete, and never recorded. So the chain starts again.")
    if p["unjudged"] and not p["restart"]:
        out.append(f"Recorded but not judged: {_span(p['unjudged'])}, before the chain's "
                   f"first day {p['first']}. Add --restart to start the chain again from "
                   f"{p['new']}; the verdicts then run again offline from the stored data.")
    if p["wont_judge"] and not p["restart"]:
        out.append(f"Will be recorded but not judged: {_span(p['wont_judge'])}, before the "
                   f"chain's first day {p['first']}. --restart starts the chain again from "
                   f"{p['new']}, so they are judged once they are recorded.")
    if p["restart_asked"] and p["newest"] is None:
        out.append("--restart: there is no verdict yet, so there is nothing to start again.")
    if p["restart"]:
        out.append(f"Set aside, in set-aside/verdicts-<day>/ (moved, never deleted): the "
                   f"verdicts of {_span(p['days'])} (each day's verdict/ and state-after/), "
                   "the verdict ledger and seed.json, and the state of every pool "
                   f"({', '.join(p['pools']) or 'none yet'}): the chain is for the whole "
                   "workspace, so it starts again for every pool. The seeds stay.")
        out.append(f"Then the next `ascender snapshot` runs verdicts from {p['new']} (or "
                   "the oldest recorded day after it), offline, and each pool starts from "
                   "an empty seed.")
        for pid, sid in sorted(p["seeded"].items()):
            out.append(f"Pool {pid} started from seed {sid}. To start it from a seed again, "
                       f"run `ascender snapshot seed use --pool {pid} <seed>` before the next "
                       "snapshot.")
        if p["ticked"]:
            out.append(f"Ticked days set aside: {_span(p['ticked'])}. Their lines in "
                       "signals/ticks.jsonl move too, so the next tick runs them again from "
                       "the new verdicts.")
        if p["findings"]:
            out.append(f"Open findings seen on those days: {', '.join(p['findings'])}. They "
                       "stay as they are; the verdict files they came from are in the "
                       "set-aside folder.")
    if p["running"]:
        out.append("A verdict run did not finish (verdict-running.json); --confirm is "
                   "refused until that is sorted out.")
    return out


def has_work(p: Mapping[str, Any]) -> bool:
    return bool(p["changed"] or p["restart"])


# --------------------------------------------------------------------------- #
# Doing it
# --------------------------------------------------------------------------- #


def _free(path: Path) -> Path:
    n, p = 1, path
    while p.exists():
        n += 1
        p = path.with_name(f"{path.name}-{n}")
    return p


def _move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)


def set_aside(ws: Path, p: Mapping[str, Any], *, who: str, at: str) -> Path:
    """Move the chain's verdicts and state into a new dated folder."""
    from ascender import tick
    from ascender.snapshot import daily as sdaily, manifest, verdict as vd
    from detectors.core import scope
    folder = _free(ws / SET_ASIDE / f"verdicts-{at[:10]}")
    folder.mkdir(parents=True)
    files.atomic_write_json(folder / RECORD, {
        "at": at, "who": who, "start_before": p["old"], "start_after": p["new"],
        "why": "the chain waited on a day before the new start" if p["stuck"]
        else "asked (--restart)", "days": list(p["days"]), "pools": list(p["pools"]),
        "ticked": list(p["ticked"]), "findings": list(p["findings"])}, sort_keys=True)
    root = vd.state_root(ws)
    for child in sorted(root.iterdir()):
        if child.name == "_seeds":
            continue
        if child.name == vd.CLUSTER and child.is_dir():
            for c in sorted(child.iterdir()):
                if c.name != sdaily.ASKED_VERSIONS:
                    _move(c, folder / "tool-state" / vd.CLUSTER / c.name)
            continue
        _move(child, folder / "tool-state" / child.name)
    for day in p["days"]:
        snap = ws / "snapshots" / day
        for part in (vd.VERDICT_DIR, manifest.STATE_AFTER):
            if (snap / part).exists():
                _move(snap / part, folder / "snapshots" / day / part)
        if (snap / manifest.FILE).is_file():
            (folder / "snapshots" / day).mkdir(parents=True, exist_ok=True)
            shutil.copy2(snap / manifest.FILE, folder / "snapshots" / day / manifest.FILE)
    tp = tick.ticks_path(ws)
    if p["ticked"] and tp.is_file():
        gone = set(p["ticked"])
        keep, moved = [], []
        for line in tp.read_text(encoding="utf-8").splitlines(keepends=True):
            if line.strip() and json.loads(line).get("snapshot_id") in gone:
                moved.append(line)
            else:
                keep.append(line)
        files.atomic_write_text(folder / "signals" / tp.name, "".join(moved))
        files.atomic_write_text(tp, "".join(keep))
    cluster = scope.load_cluster(ws / "cluster.yaml")
    now = datetime.now(timezone.utc)
    for day in p["days"]:
        if (ws / "snapshots" / day).is_dir():
            sdaily.build_record(ws, cluster, day, now, None)
    return folder


def _start_text(ws: Path) -> tuple[bytes, str]:
    """recording.yaml's bytes and text, with one `start:` line to change."""
    data = (ws / "recording.yaml").read_bytes()
    text = data.decode("utf-8")
    if len(_START_LINE.findall(text)) != 1:
        raise StartError("recording.yaml does not have one `start:` line at the top level; "
                         "fix it by hand first")
    return data, text


def write_start(ws: Path, new: str, at: str) -> str:
    """recording.yaml with only `start` changed; returns the backup's name."""
    from ascender.bootstrap import files as bfiles
    from ascender.recorder import daily
    p = ws / "recording.yaml"
    data, text = _start_text(ws)
    new_text = _START_LINE.sub(f"start: {new}", text)
    day = at[:10]
    b = p.with_name(f"recording.yaml.bak-{day}")
    if b.exists() and b.read_bytes() != data:
        b = p.with_name(f"recording.yaml.bak-{day}-{bfiles._sha(data)[:8]}")
    if not b.exists():
        files.atomic_write_bytes(b, data)
    files.atomic_write_text(p, new_text)
    if daily.recording_start(ws).isoformat() != new:   # cannot happen; never leave it so
        files.atomic_write_bytes(p, data)
        raise StartError("recording.yaml did not read back with the new start; left as it was")
    return b.name


def apply(ws: Path, new: date, *, who: str, restart: bool = False,
          today: Optional[date] = None, environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None) -> dict[str, Any]:
    """Do it. Refused unattended, without a person's name, and while a
    verdict run did not finish. Every check runs before the first write, so
    a refusal leaves the workspace as it was. Returns the plan with `set_aside`, `backup`, `event`."""
    from ascender import ledger, unattended
    from detectors.core import scope
    ws = Path(ws)
    unattended.refuse_if_set("changing recording.yaml", environ)
    who = str(who or "").strip()
    if not who:
        raise StartError("say who asks for it (--by)")
    if who.lower() in ledger.NOT_A_PERSON or who.lower() == "standing-rule":
        raise StartError(f"`{who}` is not a person; --by needs the name of the person who "
                         "asks for it")
    p = plan(ws, new, restart=restart, today=today)
    if p["running"]:
        raise StartError("a verdict run did not finish (tool-state/_cluster/"
                         "verdict-running.json); sort that out first")
    p = dict(p, set_aside=None, backup=None, event=None)
    if not has_work(p):
        return p
    at = at or ledger.now_text()
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    if p["changed"]:
        _start_text(ws)
    if p["restart"]:
        p["set_aside"] = set_aside(ws, p, who=who, at=at).relative_to(ws).as_posix()
    from ascender import owner_files
    stamps = []
    if p["changed"]:
        before = owner_files.read(ws / "recording.yaml")
        p["backup"] = write_start(ws, p["new"], at)
        stamps = [owner_files.stamp(ws, ws / "recording.yaml", before)]
    detail = {k: p[k] for k in ("old", "new", "due_now", "not_due", "stuck", "restart",
                                "days", "pools", "ticked", "findings", "set_aside",
                                "backup")}
    detail[owner_files.KEY] = stamps
    ev = ledger.make(KIND, who=who, source="chat", cluster_id=cid, pool_id=ledger.CLUSTER,
                     at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    p["event"] = ev["event_id"]
    return p


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd_set_start(args: argparse.Namespace) -> int:
    from ascender import ledger, unattended
    from ascender.recorder import cli as rcli
    from detectors.core import scope
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace)).resolve()
    try:
        new = date.fromisoformat(args.day)
    except ValueError:
        print(f"STOPPED: {args.day!r} is not a day like YYYY-MM-DD")
        return 1
    try:
        if not args.confirm:
            p = plan(ws, new, restart=args.restart)
            print("Preview. Nothing is sent or changed by it.")
            print("\n".join(words(p)))
            if not has_work(p):
                print("Nothing to change.")
                return 0
            print("Re-run with --confirm --by NAME to do it.")
            return 2
        p = apply(ws, new, who=args.by, restart=args.restart)
    except scope.ClusterConfigError as exc:
        print(f"STOPPED: cluster.yaml cannot be read: {exc}")
        return 1
    except (StartError, ledger.EventError, unattended.Refused) as exc:
        print(f"STOPPED: {exc}")
        return 1
    if not has_work(p):
        print(f"Nothing to change: the recording start is {p['old']}.")
        return 0
    if p["set_aside"]:
        print(f"Set aside the verdict chain in {p['set_aside']}/. The next `ascender "
              f"snapshot` runs verdicts from {p['new']}.")
    if p["backup"]:
        print(f"recording.yaml: start {p['old']} -> {p['new']} (old file kept as "
              f"{p['backup']}).")
    print(f"Event {p['event']} written to events.jsonl.")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("recording", help="recording.yaml: change the recording start")
    sub = p.add_subparsers(dest="recording_command", required=True)
    s = sub.add_parser("set-start", help="move the first day the daily run records, and keep "
                                         "the verdict chain in step (preview by default)")
    s.add_argument("day", help="the new start day, YYYY-MM-DD")
    s.add_argument("--workspace", default=None,
                   help="workspace folder (default: $ASCENDER_WORKSPACE, else the current "
                        "folder when it holds a cluster.yaml)")
    s.add_argument("--restart", action="store_true",
                   help="start the verdict chain again from the new start (its verdicts and "
                        "state are set aside in a dated folder)")
    s.add_argument("--confirm", action="store_true",
                   help="actually do it (without it, only print the preview)")
    s.add_argument("--by", default=None, help="who asks for it (with --confirm)")
    s.set_defaults(func=_cmd_set_start)
