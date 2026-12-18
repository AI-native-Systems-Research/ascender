"""Every "temp file, then rename" write goes through detectors/core/files.py.

The helper fsyncs before the rename, removes the temp file when the write
fails, and keeps a replaced file's mode. A hand-rolled copy picks its own
subset of those, and a later fix to the helper never reaches it (#203).

This test walks ascender/ and detectors/ (not their tests) and fails on
any os.replace or os.rename call outside files.py, unless the function is
listed below:

- RENAMES_ON_PURPOSE: sites that rename on purpose and are not a file
  write (a folder swap, a link swap, a plain rename), each with a reason.
- TO_MOVE: hand-rolled writers that are still to move onto the helper
  (#203). Remove an entry when its writer moves; never add one.

Entries are keyed by file and function, not by line, so edits elsewhere
in a file do not break the test.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = "detectors/core/files.py"

RENAMES_ON_PURPOSE = {
    ("ascender/recorder/so_far.py", "_set_aside"): "swaps whole folders",
    ("ascender/recorder/so_far.py", "_move_back"): "swaps whole folders",
    ("ascender/recorder/so_far.py", "_put_back_now"): "swaps whole folders",
    ("ascender/recorder/lists.py", "write_snapshot"): "swaps a staging folder in",
    ("ascender/investigation/runtime/export.py", "export_study"): "swaps a folder in",
    ("ascender/investigation/import_sim2real.py", "import_results"): "moves a filled folder in",
    ("ascender/rules/promlocal.py", "install"): "installs a program, mode 0755",
    ("ascender/skill_links.py", "_replace_link"): "swaps a symlink",
    ("ascender/skill_links.py", "write"): "moves a folder aside",
    ("detectors/headroom/state_names.py", "_move"): "a plain rename of old names",
}

TO_MOVE = {
    ("ascender/inbox.py", "write_read_only"),
    ("ascender/inbox.py", "write_text_atomic"),
    ("ascender/investigation/_collection.py", "update_collection"),
    ("ascender/investigation/finalize_answer.py", "finalize"),
    ("ascender/investigation/runtime/supervisor.py", "redact_engine_log"),
    ("ascender/recorder/lists.py", "_atomic_write"),
    ("ascender/recorder/rawdata.py", "_write_bytes_atomic"),
    ("ascender/recorder/record.py", "atomic_write"),
    ("ascender/rules/promlocal.py", "write_day"),
}


def renames(path: Path, rel: str) -> list[tuple[str, str, int]]:
    """Every os.replace / os.rename call in `path`, as (file, function, line)."""
    found: list[tuple[str, str, int]] = []

    def visit(node: ast.AST, func: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = func
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = child.name
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and child.func.attr in {"replace", "rename"}
                    and isinstance(child.func.value, ast.Name)
                    and child.func.value.id == "os"):
                found.append((rel, func, child.lineno))
            visit(child, name)

    visit(ast.parse(path.read_text(encoding="utf-8")), "<module>")
    return found


def all_renames(root: Path) -> list[tuple[str, str, int]]:
    out = []
    for top in ("ascender", "detectors"):
        for p in sorted((root / top).rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            if "tests" in p.relative_to(root).parts or rel == HELPER:
                continue
            out.extend(renames(p, rel))
    return out


def test_no_hand_rolled_atomic_writes():
    allowed = set(RENAMES_ON_PURPOSE) | TO_MOVE
    bad = [f"{f}:{line} in {fn}()" for f, fn, line in all_renames(ROOT)
           if (f, fn) not in allowed]
    assert bad == [], (
        "write through detectors/core/files.py (atomic_write_bytes, "
        f"atomic_write_text, atomic_write_json) instead: {bad}")


def test_every_listed_site_still_renames():
    """A stale entry would let a new copy in under its name: drop it."""
    seen = {(f, fn) for f, fn, _ in all_renames(ROOT)}
    stale = sorted((set(RENAMES_ON_PURPOSE) | TO_MOVE) - seen)
    assert stale == [], stale


def test_the_scan_catches_a_hand_rolled_write(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import os\n"
        "x = 'a'.replace('a', 'b')\n"
        "def save(p):\n"
        "    os.replace(p + '.tmp', p)\n"
        "def move(a, b):\n"
        "    def inner():\n"
        "        os.rename(a, b)\n"
        "os.replace('a', 'b')\n",
        encoding="utf-8")
    assert renames(bad, "bad.py") == [
        ("bad.py", "save", 4), ("bad.py", "inner", 7), ("bad.py", "<module>", 8)]
