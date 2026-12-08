"""Every write is a temp file in the same folder, fsync, then rename.

A reader never sees a half-written file. Writing the same content twice
leaves the same file, so every write is safe to run twice. A file that is
replaced keeps its mode (the temp file would be 0600): rewriting a 0644
cluster.yaml leaves it 0644. A new file is 0600, private.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Union

PathLike = Union[str, "os.PathLike[str]"]


def atomic_write_bytes(path: PathLike, data: bytes) -> Path:
    """Write `data` to `path` via a temp file and os.replace. Returns the path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, target.stat().st_mode & 0o7777)
        except FileNotFoundError:
            pass                          # a new file: mkstemp's 0600
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return target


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
