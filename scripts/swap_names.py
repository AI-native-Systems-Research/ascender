#!/usr/bin/env python3
"""Swap the real cluster's names and the repo's made-up names (Phase 1 step 9).

The map is the workspace's name-map.yaml. It is the only place that links
the two; this script and the repo hold no real name.

    swap_names.py [--map FILE] scan PATH...
        List every file (or file name) that holds a real name. Exit 1 if any.

    swap_names.py [--map FILE] to-made-up PATH...
        Rewrite each file in made-up names, in place (temp file, then
        rename), and rename paths whose parts hold a real name. A file is
        left alone, and reported, when the swap could not be undone exactly
        (a made-up name was already in it).

    swap_names.py [--map FILE] check --against REV PATH...
        For each file: put the real names back and compare with the same
        file (under its real path) at git revision REV. Prints, per file,
        "same" or where it first differs. Exit 1 if any differs. This is how
        a regenerated expected output is shown to differ from the old one in
        names only.

PATH may be a folder (every file under it). .gz files are read and written
through gzip. --map defaults to the workspace's map ($ASCENDER_WORKSPACE, else
the one folder under ~/ascender-workspaces that holds a cluster.yaml).

A local tool only: no test reads the real map.

Only reads git (`git show`, `git rev-parse`); never commits or pushes.
"""
from __future__ import annotations

import argparse
import gzip
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Union

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from detectors.core import facts  # noqa: E402


# --------------------------------------------------------------------------- #
# The name map (the workspace's name-map.yaml)
# --------------------------------------------------------------------------- #
#
# A list of (real text, made-up text) pairs. Swapping is plain text
# replacement, every pair at once in one pass, the longest text first, so a
# name that holds another (`x-serving` holds `x`) is replaced whole.

MAP_FILE = "name-map.yaml"
SCHEMA = "name-map/1"

PathLike = Union[str, Path]


class NameMapError(ValueError):
    """The map file is missing, unreadable or not a clean one-to-one map."""


def _one_pass(pairs: Iterable[tuple[str, str]]):
    table = dict(pairs)
    if not table:
        return lambda text: text
    pattern = re.compile("|".join(re.escape(k) for k in sorted(table, key=len, reverse=True)))
    return lambda text: pattern.sub(lambda m: table[m.group(0)], text)


@dataclass(frozen=True)
class NameMap:
    """(real, made_up) pairs. Each side is unique, and no text of one side
    holds a text of the other, so a swap and its reverse give back the
    same text (checked on load, and again by the swap script per file)."""

    pairs: tuple[tuple[str, str], ...]
    source: str = ""

    def __post_init__(self) -> None:
        real = [r for r, _m in self.pairs]
        made = [m for _r, m in self.pairs]
        where = self.source or "the name map"
        if any(not r or not m for r, m in self.pairs):
            raise NameMapError(f"{where}: an empty name")
        for side, names in (("real", real), ("made_up", made)):
            if len(set(names)) != len(names):
                raise NameMapError(f"{where}: a {side} name is listed twice")
        for r in real:
            for m in made:
                if r in m or m in r:
                    raise NameMapError(f"{where}: {m!r} and a real name hold one another")
        object.__setattr__(self, "_forward", _one_pass(self.pairs))
        object.__setattr__(self, "_back", _one_pass((m, r) for r, m in self.pairs))

    @property
    def real_names(self) -> list[str]:
        return [r for r, _m in self.pairs]

    @property
    def made_up_names(self) -> list[str]:
        return [m for _r, m in self.pairs]

    def to_made_up(self, text: str) -> str:
        return self._forward(text)  # type: ignore[attr-defined]

    def to_real(self, text: str) -> str:
        return self._back(text)  # type: ignore[attr-defined]

    def obj_to_made_up(self, obj: Any) -> Any:
        """Every string in a JSON-like value (keys too), in made-up names."""
        return _walk(obj, self.to_made_up)

    def obj_to_real(self, obj: Any) -> Any:
        return _walk(obj, self.to_real)

    def real_in(self, text: str) -> list[str]:
        """The real names that appear in a text."""
        return [r for r in self.real_names if r in text]


def _walk(obj: Any, fn) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {_walk(k, fn): _walk(v, fn) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(_walk(v, fn) for v in obj)
    return obj


def load(path: PathLike) -> NameMap:
    path = Path(path).expanduser()
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise NameMapError(f"{path}: cannot read the name map: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise NameMapError(f"{path}: not a {SCHEMA} file")
    pairs = []
    for i, entry in enumerate(doc.get("names") or []):
        if not isinstance(entry, dict) or not isinstance(entry.get("real"), str) \
                or not isinstance(entry.get("made_up"), str):
            raise NameMapError(f"{path}: names[{i}] needs `real` and `made_up` texts")
        pairs.append((entry["real"], entry["made_up"]))
    return NameMap(tuple(pairs), source=str(path))


def for_workspace(workspace: Optional[PathLike]) -> Optional[NameMap]:
    """The workspace's map, or None (no workspace, or no map in it)."""
    if workspace is None:
        return None
    path = Path(workspace) / MAP_FILE
    return load(path) if path.is_file() else None


def read_text(path: PathLike) -> str:
    """A file's text; a .gz file is read through gzip."""
    path = Path(path)
    data = path.read_bytes()
    if path.suffix == ".gz":
        data = gzip.decompress(data)
    return data.decode("utf-8")


def write_text(path: PathLike, text: str) -> None:
    """Write a file's text, temp file then rename. A .gz file is written
    the way the tests write theirs: no name, no time stamp."""
    import io
    import os
    import tempfile
    path = Path(path)
    data = text.encode("utf-8")
    if path.suffix == ".gz":
        buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
            gz.write(data)
        data = buf.getvalue()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise



def _files(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.is_file() and "__pycache__" not in f.parts)
        elif p.is_file():
            out.append(p)
        else:
            raise SystemExit(f"not found: {p}")
    return out


def _text(path: Path) -> str | None:
    try:
        return read_text(path)
    except (UnicodeDecodeError, OSError):
        return None


def _map(arg: str | None) -> NameMap:
    if arg:
        return load(arg)
    try:
        found = for_workspace(facts.only_workspace_to_read())
    except (NameMapError, facts.FactsError) as exc:
        raise SystemExit(str(exc)) from None
    if found is None:
        raise SystemExit("no name map: pass --map, or set ASCENDER_WORKSPACE to a workspace "
                         f"that holds {MAP_FILE}")
    return found


def cmd_scan(nm: NameMap, paths: list[str]) -> int:
    hits = 0
    for f in _files(paths):
        found = nm.real_in(str(f))
        text = _text(f)
        if text is not None:
            found += [r for r in nm.real_in(text) if r not in found]
        if found:
            hits += 1
            print(f"{f}: {len(found)} real name(s)")
    print(f"{hits} file(s) hold a real name")
    return 1 if hits else 0


def cmd_to_made_up(nm: NameMap, paths: list[str]) -> int:
    changed = refused = 0
    for f in _files(paths):
        text = _text(f)
        if text is not None:
            new = nm.to_made_up(text)
            if nm.to_real(new) != text:
                print(f"REFUSED {f}: the swap cannot be undone exactly "
                      "(a made-up name is already in it)")
                refused += 1
                continue
            if new != text:
                write_text(f, new)
                changed += 1
        rel = f.relative_to(ROOT) if f.is_absolute() and ROOT in f.parents else f
        new_rel = Path(*[nm.to_made_up(p) for p in rel.parts])
        if new_rel != rel:
            target = (ROOT / new_rel) if f.is_absolute() else new_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            f.rename(target)
            print(f"renamed {rel} -> {new_rel}")
    print(f"{changed} file(s) rewritten, {refused} refused")
    return 1 if refused else 0


def _git_show(rev: str, rel: Path) -> bytes | None:
    done = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{rel.as_posix()}"],
                          capture_output=True, check=False)
    return done.stdout if done.returncode == 0 else None


def cmd_check(nm: NameMap, rev: str, paths: list[str]) -> int:
    import gzip
    same = differ = new_files = 0
    for f in _files(paths):
        rel = f.resolve().relative_to(ROOT)
        real_rel = Path(*[nm.to_real(p) for p in rel.parts])
        old = _git_show(rev, real_rel)
        if old is None:
            print(f"NEW  {rel} (no {real_rel} at {rev})")
            new_files += 1
            continue
        if f.suffix == ".gz":
            old = gzip.decompress(old)
        now = _text(f)
        if now is None:
            ok = f.read_bytes() == old
            first = None
        else:
            back = nm.to_real(now).encode("utf-8")
            ok = back == old
            first = None if ok else next(
                (i for i, (a, b) in enumerate(zip(back, old)) if a != b), min(len(back), len(old)))
        if ok:
            same += 1
            print(f"same {rel}")
        else:
            differ += 1
            where = f" (first difference at byte {first})" if first is not None else ""
            print(f"DIFF {rel}{where}")
    print(f"{same} same, {differ} differ, {new_files} new (against {rev})")
    return 1 if differ else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--map", help=f"the name map (default: the workspace's {MAP_FILE})")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "to-made-up"):
        p = sub.add_parser(name)
        p.add_argument("paths", nargs="+")
    p = sub.add_parser("check")
    p.add_argument("--against", required=True, help="git revision with the real names")
    p.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)
    nm = _map(args.map)
    if args.cmd == "scan":
        return cmd_scan(nm, args.paths)
    if args.cmd == "to-made-up":
        return cmd_to_made_up(nm, args.paths)
    return cmd_check(nm, args.against, args.paths)


if __name__ == "__main__":
    sys.exit(main())
