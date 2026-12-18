"""One BLIS run at a time in a workspace (issue #209, phase 5).

    sim/blis.lock      {"pid", "start", "what", "at"}

The check (`ascender sim check`) and the before/after run (`python -m
ascender.sim.run PREP`) each run BLIS for minutes, one process after
another. Two of them at once would share this computer's CPU, and each
would take longer than its estimate says. So each takes the workspace's
lock first, and holds it while it runs.

The lock is a file made with O_EXCL: only one process can make it. It
names the process that holds it, by its process ID and its start time.
When that process is gone (no process with that ID, or one with another
start time: the ID was used again), the lock is stale and the next run
clears it. Nothing is ever stopped to get the lock: a run that finds it
held by a live process waits for nothing and stops, saying which run holds
it.

`holder(ws)` reads who holds it now (ascender move-on says "busy" then).
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ascender import ledger

LOCK_DIR, LOCK_FILE = "sim", "blis.lock"


class Busy(Exception):
    """Another BLIS run holds the workspace's lock; the message says which."""


def lock_path(ws: Path) -> Path:
    return Path(ws) / LOCK_DIR / LOCK_FILE


def _start(pid: int) -> Optional[str]:
    """The start time of process `pid`, or None when there is none. Reads
    only (the runtime's identity check: /proc or `ps`)."""
    from ascender.investigation.runtime import procid
    try:
        return procid.start_time(int(pid))
    except Exception:       # no /proc and no ps: can't tell
        return None


def _read(p: Path) -> Optional[dict[str, Any]]:
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def alive(doc: Mapping[str, Any]) -> bool:
    """Whether the process a lock names still runs (same ID, same start)."""
    pid = doc.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    now = _start(pid)
    if now is None:
        return False
    return doc.get("start") in (None, now)


def holder(ws: Path) -> Optional[dict[str, Any]]:
    """The lock's record while a live process holds it, else None."""
    p = lock_path(ws)
    if not p.is_file() or p.is_symlink():
        return None
    doc = _read(p)
    if doc is None:
        # Half written by a run that is starting now: count it as held.
        return {"pid": None, "what": "a BLIS run that is starting", "at": None}
    return doc if alive(doc) else None


def words(doc: Mapping[str, Any]) -> str:
    return (f"{doc.get('what') or 'a BLIS run'} (process {doc.get('pid')}, since "
            f"{doc.get('at') or 'a moment ago'})")


@contextlib.contextmanager
def hold(ws: Path, what: str) -> Iterator[dict[str, Any]]:
    """Hold the workspace's BLIS lock while the block runs. Raises Busy when
    a live process holds it. A lock left by a process that is gone is
    cleared first. The lock is removed at the end, only if it is still ours."""
    p = lock_path(ws)
    if p.is_symlink():
        raise Busy(f"{LOCK_DIR}/{LOCK_FILE} is a symlink; Ascender does not use it")
    p.parent.mkdir(parents=True, exist_ok=True)
    me = os.getpid()
    rec = {"pid": me, "start": _start(me), "what": str(what), "at": ledger.now_text()}
    for _ in range(2):
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            doc = _read(p)
            if doc is None or alive(doc):
                raise Busy("another BLIS run holds this workspace's lock, so this one does "
                           "not start (one BLIS run at a time): "
                           + words(doc or {"what": "a BLIS run that is starting"})) from None
            with contextlib.suppress(FileNotFoundError):
                p.unlink()          # stale: its process is gone
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        break
    else:
        raise Busy("the workspace's BLIS lock could not be taken; try again")
    try:
        yield rec
    finally:
        doc = _read(p)
        if doc is not None and doc.get("pid") == me and doc.get("start") == rec["start"]:
            with contextlib.suppress(FileNotFoundError):
                p.unlink()
