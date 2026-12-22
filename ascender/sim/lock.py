"""One BLIS run at a time in a workspace (issue #209, phase 5).

    sim/blis.lock      {"pid", "start", "what", "at"}

The check (`ascender sim check`) and the before/after run (`python -m
ascender.sim.run PREP`) each run BLIS for minutes, one process after
another. Two of them at once would share this computer's CPU, and each
would take longer than its estimate says. So each takes the workspace's
lock first, and holds it while it runs.

The lock is a file only one process can make (see below). It
names the process that holds it, by its process ID and its start time.
When that process is gone (no process with that ID, or one with another
start time: the ID was used again), the lock is stale and the next run
clears it. Nothing is ever stopped to get the lock: a run that finds it
held by a live process waits for nothing and stops, saying which run holds
it.

The lock's record is written whole before the lock file exists: it is
written to a temporary file next to it, which is then linked in place
(os.link fails when the lock file is there, as O_EXCL does). So a run
that dies, or fails to write, never leaves a lock file half written. A lock
file that can't be read (empty, or cut short by an older Ascender or a
full disk) counts as held for GRACE_S seconds after it was last written (a
run starting now), and after that as stale: the next run clears it. Its
process can't be named, so nothing could ever clear it otherwise.

Only a run that could not make the lock reads it and, when it is stale,
removes it, and it does both while it holds a flock on the lock's folder.
So two runs that find the same stale lock clear it one after the other:
the second reads the lock the first just took (or none yet) and stops.
Without it, the second could remove the lock the first had just made,
and both would run.

`holder(ws)` reads who holds it now (ascender move-on says "busy" then).
`hold` says when it cleared a stale lock: the record it yields has
`took_over`, the words for the run that left it (or None), so the run's
message can say so.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ascender import ledger

LOCK_DIR, LOCK_FILE = "sim", "blis.lock"
#: How long a lock file that can't be read counts as held (a run starting
#: now), from the file's last write. After that it is stale.
GRACE_S = 60.0
STARTING = "a BLIS run that is starting"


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


def _unreadable_stale(p: Path, now: Optional[float] = None) -> bool:
    """Whether a lock file that can't be read is older than GRACE_S (by its
    last write), so it is no run that is starting: stale."""
    try:
        age = (time.time() if now is None else now) - p.stat().st_mtime
    except OSError:
        return False
    return age > GRACE_S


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
        # Can't be read: a run that is starting now, for GRACE_S; then stale.
        if _unreadable_stale(p):
            return None
        return {"pid": None, "what": STARTING, "at": None}
    return doc if alive(doc) else None


def words(doc: Mapping[str, Any]) -> str:
    return (f"{doc.get('what') or 'a BLIS run'} (process {doc.get('pid')}, since "
            f"{doc.get('at') or 'a moment ago'})")


def stale_words(doc: Optional[Mapping[str, Any]]) -> str:
    """What a run says when it clears a stale lock and takes it: which run
    left it, and why it counts as stale."""
    if doc is None:
        return (f"cleared a stale BLIS lock: {LOCK_DIR}/{LOCK_FILE} could not be read and was "
                f"over {GRACE_S:g} s old, so no run was starting")
    return (f"cleared a stale BLIS lock left by {words(doc)}: that process is no longer "
            "running (it may have been stopped or killed), so this run took the lock")


def _create(p: Path, text: str) -> None:
    """Make the lock file `p` with `text` in it, whole, only if it is not
    there (FileExistsError if it is). The text is written to a temporary
    file first, then linked in place, so the lock file is never there half
    written. Where the file system can't link, the file is made with O_EXCL
    and written, and removed again if the write fails."""
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, p)
            return
        except FileExistsError:
            raise
        except OSError:
            pass                    # no hard links here: O_EXCL below
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            p.unlink()
        raise


@contextlib.contextmanager
def _clearing(folder: Path) -> Iterator[None]:
    """An exclusive flock on the lock's folder, held while a run reads a
    lock it could not make and, when stale, removes it (the module doc).
    Other runs wait; closing the folder lets go of the flock."""
    import fcntl  # stdlib, POSIX only
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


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
    took_over: Optional[str] = None
    for _ in range(2):
        try:
            _create(p, json.dumps(rec, sort_keys=True) + "\n")
        except FileExistsError:
            with _clearing(p.parent):
                doc = _read(p)
                if (doc is None and not _unreadable_stale(p)) or (doc is not None and alive(doc)):
                    raise Busy("another BLIS run holds this workspace's lock, so this one does "
                               "not start (one BLIS run at a time): "
                               + words(doc or {"what": STARTING})) from None
                with contextlib.suppress(FileNotFoundError):
                    p.unlink()      # stale: its process is gone, or it was never written
            took_over = stale_words(doc)
            continue
        break
    else:
        raise Busy("the workspace's BLIS lock could not be taken; try again")
    try:
        yield dict(rec, took_over=took_over)
    finally:
        doc = _read(p)
        if doc is not None and doc.get("pid") == me and doc.get("start") == rec["start"]:
            with contextlib.suppress(FileNotFoundError):
                p.unlink()
