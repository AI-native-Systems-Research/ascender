"""Which Ascender code made a snapshot.

Two facts, both read from files only (no program is started):

- `commit`: the git commit the checkout is on, read from the `.git` files.
  None when the checkout is not a git checkout (an installed copy).
- `tree_digest`: one sha256 over every code and data file of the package
  (ascender/ and each detector), path and content. Unlike the commit it
  also changes with local edits, so it says exactly which code ran.

Each detector also gets its own digest, so a change to one tool shows on
its own.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = ("rule_pack", "peer_group", "headroom")
#: File kinds that make up the code and its data. Caches never count.
SUFFIXES = {".py", ".yaml", ".yml", ".toml", ".json", ".sql", ".md", ".txt"}


def _files(root: Path) -> list[Path]:
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).parts
        if not p.is_file() or p.suffix not in SUFFIXES:
            continue
        if any(part == "__pycache__" or part.startswith(".") or part == "tests"
               or part == "testdata" or part.endswith(".egg-info") for part in rel):
            continue
        out.append(p)
    return out


def digest(files: Iterable[Path], base: Path) -> str:
    h = hashlib.sha256()
    for p in files:
        h.update(p.relative_to(base).as_posix().encode("utf-8") + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def git_commit(root: Path = REPO_ROOT) -> Optional[str]:
    """The commit HEAD points at, from the .git files. Works in a worktree
    (where .git is a file naming the real git folder). None if unknown."""
    dot = root / ".git"
    if dot.is_file():
        text = _read(dot) or ""
        if not text.startswith("gitdir:"):
            return None
        gitdir = Path(text.split(":", 1)[1].strip())
        gitdir = gitdir if gitdir.is_absolute() else (root / gitdir).resolve()
    elif dot.is_dir():
        gitdir = dot
    else:
        return None
    common = gitdir
    cd = _read(gitdir / "commondir")
    if cd:
        common = (gitdir / cd).resolve()
    head = _read(gitdir / "HEAD")
    if not head:
        return None
    if not head.startswith("ref:"):
        return head if _is_sha(head) else None
    ref = head.split(":", 1)[1].strip()
    for base in (gitdir, common):
        sha = _read(base / ref)
        if sha and _is_sha(sha):
            return sha
    packed = _read(common / "packed-refs") or ""
    for line in packed.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref and _is_sha(parts[0]):
            return parts[0]
    return None


def _is_sha(text: str) -> bool:
    return len(text) in (40, 64) and all(c in "0123456789abcdef" for c in text)


def code_versions(root: Path = REPO_ROOT) -> dict[str, Any]:
    """{"commit", "tree_digest", "tools": {tool: digest}, "core": digest}."""
    pkg = root / "ascender"
    det = root / "detectors"
    all_files = _files(pkg) + _files(det)
    return {
        "commit": git_commit(root),
        "tree_digest": digest(all_files, root),
        "core": digest(_files(det / "core"), root),
        "tools": {t: digest(_files(det / t), root) for t in TOOLS},
    }
