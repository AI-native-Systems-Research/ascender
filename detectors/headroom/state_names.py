"""The headroom tool's file names, and the move from the old ones.

An earlier version called this tool the "headroom ledger", so its database
was `ledger.db` and its output `ledger.json`. In Ascender, "ledger" means
only the case ledger (ascender/ledger.py), so the tool's files have new
names (plan, Gap 6):

    ledger.db (and -wal, -shm, -journal)   ->  headroom_state.db (and the same)
    ledger.json                            ->  opportunities.json
    runs/ledger-<window>.json              ->  runs/opportunities-<window>.json
    report title "Headroom Ledger — ..."   ->  "Headroom opportunities — ..."

Old saved state keeps working:

- A command that writes the state folder (`run`, `init-state`,
  `prune --apply`) first moves every old name in it to its new name
  (`move_old_names`). Each move links the new name, then removes the old
  one, so a stop part way never loses a file and the next call finishes it.
  The database moves last, after its -wal and -shm files: while the old
  database name is still there, the move is not finished.
- A command that only reads (`status`, `show`, `diff`, `prune` without
  `--apply`, a dry run, a what-if run) moves nothing. It reads the old name
  when only the old name is there.
- When an old name and its new name are both there as two different files,
  nothing is picked and nothing is changed: NameClash, which names both.

Outputs already stored elsewhere (a snapshot's verdict folder, a day folder
under --out) are records and are never renamed; `output_file` reads either
name. Saved state from before the rename (a snapshot's `state-after/`, say)
keeps the old names.

Imports only the standard library and the tool's errors, so Ascender's own
code can use these names without loading the tool.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from detectors.headroom.errors import StateError

DB = "headroom_state.db"
OLD_DB = "ledger.db"
#: SQLite's files beside a database, named after it. They move with it.
DB_SIDECARS = ("-wal", "-shm", "-journal")
OUTPUT = "opportunities.json"
OLD_OUTPUT = "ledger.json"
RUNS = "runs"
RUN_PREFIX = "opportunities-"
OLD_RUN_PREFIX = "ledger-"
TITLE = "Headroom opportunities"
OLD_TITLE = "Headroom Ledger"


class NameClash(StateError):
    """An old file name and its new name are both there (exit 5)."""


def run_file_name(window_id: str) -> str:
    return f"{RUN_PREFIX}{window_id}.json"


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _db_pairs(state_dir: Path) -> list[tuple[Path, Path]]:
    """(old, new) for the database's sidecars, then the database (last)."""
    pairs = [(state_dir / (OLD_DB + s), state_dir / (DB + s)) for s in DB_SIDECARS]
    pairs.append((state_dir / OLD_DB, state_dir / DB))
    return pairs


def _run_pairs(state_dir: Path) -> list[tuple[Path, Path]]:
    runs = state_dir / RUNS
    if not runs.is_dir():
        return []
    return [(p, runs / (RUN_PREFIX + p.name[len(OLD_RUN_PREFIX):]))
            for p in sorted(runs.glob(f"{OLD_RUN_PREFIX}*.json")) if p.is_file()]


def _clash(old: Path, new: Path) -> NameClash:
    return NameClash(
        f"both {old} and {new} are there, and they are different files. "
        f"{old.name} is the name from before the headroom files were renamed; "
        f"{new.name} is the new one. Nothing was picked and nothing was changed. "
        f"Compare the two, keep the right one as {new.name}, and remove the other.")


def _check_pairs(pairs: list[tuple[Path, Path]]) -> None:
    for old, new in pairs:
        if old.exists() and new.exists() and not _same_file(old, new):
            raise _clash(old, new)


def _unfinished(state_dir: Path) -> Optional[str]:
    """Why the database's move looks started and not finished, or None."""
    for old, new in _db_pairs(state_dir):
        if old.exists() and new.exists():
            return f"{old.name} and {new.name} are the same file under two names"
    if (state_dir / OLD_DB).exists():
        moved = [new.name for _old, new in _db_pairs(state_dir)[:-1] if new.exists()]
        if moved:
            return f"{OLD_DB} is still there, but {', '.join(moved)} already moved"
    return None


def db_path(state_dir: Path) -> Path:
    """Read only: the database to open. The new name, or the old name when
    only the old one is there. Moves nothing. NameClash when both are there
    as different files, or when a move was started and not finished (a
    command that writes, such as `init-state`, finishes it)."""
    state_dir = Path(state_dir)
    _check_pairs(_db_pairs(state_dir))
    why = _unfinished(state_dir)
    if why is not None:
        raise NameClash(
            f"renaming the headroom database in {state_dir} was started and not "
            f"finished ({why}). A command that only reads changes nothing; run "
            "`init-state` (or a `run`) on this state folder to finish the move.")
    old = state_dir / OLD_DB
    return old if old.exists() else state_dir / DB


def run_file(state_dir: Path, window_id: str) -> Path:
    """Read only: a window's stored output under runs/, under its new name,
    or its old name when only that is there."""
    runs = Path(state_dir) / RUNS
    new = runs / run_file_name(window_id)
    old = runs / f"{OLD_RUN_PREFIX}{window_id}.json"
    _check_pairs([(old, new)])
    return old if old.exists() and not new.exists() else new


def output_file(folder: Path) -> Path:
    """Read only: the output JSON in one day's output folder (a --out day
    folder, or a snapshot's verdict/<pool>/headroom/). The new name, or the
    old name in a folder written before the rename. NameClash when both are
    there as different files."""
    folder = Path(folder)
    new, old = folder / OUTPUT, folder / OLD_OUTPUT
    _check_pairs([(old, new)])
    return old if old.exists() and not new.exists() else new


def _move(old: Path, new: Path) -> None:
    if new.exists():            # the same file (checked first): a stop between
        old.unlink()            # link and unlink, finished here
        return
    try:
        os.link(old, new)       # never replaces a file that is already there
    except FileExistsError:
        raise _clash(old, new) from None
    except OSError:
        # A file system without hard links. The check above and the rename
        # below are not one step, but nothing else writes this folder.
        if new.exists():
            raise _clash(old, new) from None
        os.rename(old, new)
        return
    old.unlink()


def _sync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def move_old_names(state_dir: Path) -> list[str]:
    """Move every old name in a state folder to its new name. Safe to run
    twice: with nothing old left it does nothing. Checks every pair before
    moving any, so a clash changes nothing. Returns the old names moved
    (relative to the folder).

    Never call this from a command that only reads."""
    state_dir = Path(state_dir)
    if not state_dir.is_dir():
        return []
    run_pairs, db_pairs = _run_pairs(state_dir), _db_pairs(state_dir)
    _check_pairs(run_pairs + db_pairs)
    old_db, new_db = db_pairs[-1]
    if not old_db.exists():
        # The sidecars only ever move with their database. An old -wal or
        # -shm with no old database beside it belongs to no database here,
        # and must never be put beside the new one.
        orphans = [old.name for old, _new in db_pairs[:-1] if old.exists()]
        if orphans:
            raise NameClash(
                f"{state_dir} holds {', '.join(orphans)} but no {OLD_DB}. They belong "
                f"to no database here, so they are not moved beside {DB}. Nothing was "
                "changed. Find out where they came from, then remove them.")
    moved = []
    for old, new in run_pairs + db_pairs:
        if old.exists():
            _move(old, new)
            moved.append(old.relative_to(state_dir).as_posix())
    if moved:
        _sync_dir(state_dir / RUNS)
        _sync_dir(state_dir)
    return moved
