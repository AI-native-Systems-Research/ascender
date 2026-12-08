#!/usr/bin/env python3
"""Compare Ascender's table of agent skill folders with the npx installer's.

    compare_agent_folders.py AGENTS_MD

AGENTS_MD is a copy of docs/agents.md from the open `skills` installer
(https://github.com/vercel-labs/skills) that you saved yourself. The
script reads its "Supported agents" table, the rows between
`<!-- supported-agents:start -->` and `<!-- supported-agents:end -->`, and
prints each row of ascender/skill_folders.py that differs from it: an id
it does not list, another folder, or another name. It fetches nothing and
sends nothing.

A row of that table may name several agents at once ("Cline, Codex, ...")
with their ids in the same order. Its last column is the user (global)
skills folder.

Exit 0: no row differs. Exit 1: some row differs. Exit 2: the file can't
be read, or has no table between the markers.

The agents' own docs win where they differ (see the refresh steps at the
top of ascender/skill_folders.py).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ascender import skill_folders  # noqa: E402

START = "<!-- supported-agents:start -->"
END = "<!-- supported-agents:end -->"


class TableError(ValueError):
    pass


def _cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def rows_of(text: str) -> dict[str, tuple[Optional[str], str]]:
    """Each id in the table: (its agent's name, or None when the names and
    ids don't pair up, and its user skills folder)."""
    if START not in text or END not in text:
        raise TableError(f"no table between {START} and {END}")
    body = text.split(START, 1)[1].split(END, 1)[0]
    out: dict[str, tuple[Optional[str], str]] = {}
    for line in body.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) < 4 or set("".join(cells)) <= set("-: "):
            continue                              # the line under the header
        if "--agent" in cells[1]:
            continue                              # the header
        names = [n.strip() for n in cells[0].split(",") if n.strip()]
        ids = [i.strip().strip("`") for i in cells[1].split(",") if i.strip()]
        folder = cells[-1].strip().strip("`")
        for k, agent_id in enumerate(ids):
            out[agent_id] = (names[k] if len(names) == len(ids) else None, folder)
    if not out:
        raise TableError(f"no rows between {START} and {END}")
    return out


def _norm(folder: str) -> str:
    return folder.rstrip("/")


def differences(text: str, rows: Iterable[skill_folders.Row] = skill_folders.ROWS
                ) -> list[str]:
    """One line for each row of ours that differs from the table."""
    theirs = rows_of(text)
    out = []
    for r in rows:
        got = theirs.get(r.id)
        if got is None:
            out.append(f"{r.agent} ({r.id}): not in the installer's table")
            continue
        name, folder = got
        if _norm(folder) != _norm(r.folder):
            out.append(f"{r.agent} ({r.id}): ours says {r.folder}, the installer's says "
                       f"{folder}")
        if name is not None and name != r.agent:
            out.append(f"{r.agent} ({r.id}): the installer's table names it {name}")
    return out


def main(argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: compare_agent_folders.py AGENTS_MD", file=sys.stderr)
        return 2
    try:
        text = Path(args[0]).read_text(encoding="utf-8")
        found = differences(text)
    except (OSError, UnicodeDecodeError, TableError) as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        return 2
    if not found:
        print(f"No row differs ({len(skill_folders.ROWS)} rows checked).")
        return 0
    for line in found:
        print(line)
    return 1


if __name__ == "__main__":
    sys.exit(main())
