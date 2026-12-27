"""Every write is a temp file in the same folder, fsync, then rename.

A reader never sees a half-written file. Writing the same content twice
leaves the same file, so every write is safe to run twice. A file that is
replaced keeps its mode (the temp file would be 0600): rewriting a 0644
cluster.yaml leaves it 0644. A new file is 0600, private. A writer that
needs another mode (a read-only copy) passes `mode=`.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, Iterator, Optional, Union

PathLike = Union[str, "os.PathLike[str]"]


@contextmanager
def atomic_open(path: PathLike, *, binary: bool = False,
                mode: Optional[int] = None) -> Iterator[IO[Any]]:
    """A file handle on a temp file beside `path`, for a writer that streams.

    When the `with` block ends normally the data is synced and the temp file
    renamed over `path`. When it raises, the temp file is removed and `path`
    is left as it was. Text is UTF-8. `mode` sets the file's mode; without it
    a replaced file keeps its mode and a new file is 0600.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with (os.fdopen(fd, "wb") if binary else os.fdopen(fd, "w", encoding="utf-8")) as fh:
            yield fh
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        else:
            try:
                os.chmod(tmp, target.stat().st_mode & 0o7777)
            except FileNotFoundError:
                pass                      # a new file: mkstemp's 0600
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass                          # best effort: keep the first error
        raise


def atomic_write_bytes(path: PathLike, data: bytes, *, mode: Optional[int] = None) -> Path:
    """Write `data` to `path` via a temp file and os.replace. Returns the path.
    `mode`, when given, is the file's mode (0o444 for a read-only copy)."""
    with atomic_open(path, binary=True, mode=mode) as fh:
        fh.write(data)
    return Path(path)


def atomic_write_text(path: PathLike, text: str) -> Path:
    """UTF-8 text, written atomically. No newline is added."""
    return atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: PathLike, doc: Any, *, indent: Union[int, None] = 2,
                      sort_keys: bool = False, ensure_ascii: bool = False,
                      allow_nan: bool = False) -> Path:
    """JSON plus one trailing newline, written atomically.

    The defaults match the rule pack's `write_json_atomic` (indent 2, keys in
    insertion order, non-ASCII kept), except that NaN and infinity are refused:
    missing is never a number.
    """
    payload = json.dumps(doc, indent=indent, sort_keys=sort_keys, ensure_ascii=ensure_ascii,
                         allow_nan=allow_nan) + "\n"
    return atomic_write_text(path, payload)


#: How deep this thread is in `folder_locked`, per folder.
_held = threading.local()


@contextmanager
def folder_locked(folder: PathLike) -> Iterator[None]:
    """An exclusive lock on a folder, held while a writer reads a file in it,
    checks it and writes it back. It is a flock on the folder, not the file,
    because each write here swaps the file itself. The folder is made if it
    is not there. The same thread may take it again inside; other threads and
    processes wait."""
    import fcntl  # stdlib, POSIX only
    d = Path(folder)
    d.mkdir(parents=True, exist_ok=True)
    key = str(d.resolve())
    depth = getattr(_held, "depth", None)
    if depth is None:
        depth = _held.depth = {}
    if depth.get(key):
        depth[key] += 1
        try:
            yield
        finally:
            depth[key] -= 1
        return
    fd = os.open(d, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        depth[key] = 1
        try:
            yield
        finally:
            depth[key] = 0
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
