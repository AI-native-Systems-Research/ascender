"""Short IDs for findings: F-33 (issue #148, part 1).

Each finding gets a number once, when it opens: `number` in its case.json.
The number comes from a counter file, `cases/next-number.json`, that holds
the next number. It is read, raised by one and written back under a lock
(store.locked: an exclusive flock on the cases/ folder, the way the rule
pack locks its history file), so two findings that open at the same time
never get the same number. Saving a case.json takes the same lock, so a
number added by the tick is never lost to a save at the same time. A number never comes from the highest number on disk, so it is
never reused, even when a finding's folder goes.

Findings opened before numbers existed are numbered once, by `opened_at`
then `case_id`, by the tick (number_old), or by the next finding that opens
if that comes first (take); the counter then starts after the last one. Numbering adds `number` to case.json and changes nothing else.
The page never writes a file: until a finding has a number, it shows the
long ID.

The long case ID stays the real key: files, events and items name it. The
short ID is for people: `resolve` turns "F-33" (or "f-33") into the long
ID, for every command that takes a finding's ID and for the page's search.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender.cases import store
from detectors.core import files

COUNTER = "next-number.json"
SCHEMA = "case-number/1"
PREFIX = "F-"
#: "F-33" or "f-33". A long case ID is `<pool>-<YYYYMMDD>-<label>`, so it
#: can never look like this.
SHORT = re.compile(r"^\s*[Ff]-([1-9][0-9]{0,8})\s*$")
#: The argument names (argparse `dest`) that hold a finding's ID in the
#: `ascender` commands: `--case ID`, `case ID`, and `case merge KEEP OTHER`.
FINDING_ARGS = ("case_id", "case", "keep", "other")


def counter_path(workspace: Path) -> Path:
    return store.cases_dir(workspace) / COUNTER


def short_id(case: Mapping[str, Any]) -> Optional[str]:
    """"F-33", or None while the finding has no number."""
    n = case.get("number")
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return f"{PREFIX}{n}"
    return None


def label(case: Mapping[str, Any]) -> str:
    """The short ID when there is one, else the long ID."""
    return short_id(case) or str(case.get("case_id"))


def is_short(text: Any) -> bool:
    return isinstance(text, str) and SHORT.match(text) is not None


def _locked(workspace: Path):
    """The cases/ lock (store.locked): the counter is read, raised and
    written under it, and so is each case.json that gets a number."""
    return store.locked(workspace)


def _read_counter(workspace: Path) -> tuple[Optional[int], Optional[str]]:
    """(next number, None); (None, None) with no counter yet; (None, why)
    when the file can't be read. A bad file is never guessed at. A link is
    refused, not read through (as guide._read_json), and not taken as no
    counter either: that would start again from 1."""
    p = counter_path(workspace)
    if p.is_symlink():
        return None, f"cases/{COUNTER} is a link, not a file; put the file itself there"
    if not p.is_file():
        return None, None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"cases/{COUNTER} can't be read ({exc})"
    n = doc.get("next") if isinstance(doc, Mapping) else None
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        return None, f"cases/{COUNTER} holds no next number (a whole number from 1)"
    return n, None


def _write_counter(workspace: Path, nxt: int) -> None:
    files.atomic_write_text(counter_path(workspace), json.dumps(
        {"schema": SCHEMA, "next": nxt}, indent=1, sort_keys=True) + "\n")


def _scan(workspace: Path) -> tuple[dict[int, list[str]], list[tuple[str, str, Path]],
                                     list[str]]:
    """(number -> case IDs, the findings with no number as (opened_at,
    case_id, path), files that can't be read)."""
    used: dict[int, list[str]] = {}
    todo: list[tuple[str, str, Path]] = []
    bad: list[str] = []
    d = store.cases_dir(workspace)
    for p in sorted(d.glob(f"*/{store.CASE_FILE}")) if d.is_dir() else []:
        if p.is_symlink():          # never read through a link (as guide._read_json)
            bad.append(f"{p.parent.name}/{store.CASE_FILE}")
            continue
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bad.append(f"{p.parent.name}/{store.CASE_FILE}")
            continue
        if not isinstance(c, Mapping):
            bad.append(f"{p.parent.name}/{store.CASE_FILE}")
            continue
        cid = str(c.get("case_id") or p.parent.name)
        sid = short_id(c)
        if sid:
            used.setdefault(int(c["number"]), []).append(cid)
        else:
            todo.append((str(c.get("opened_at") or ""), cid, p))
    return used, todo, bad


def _start(workspace: Path, used: Mapping[int, list[str]], bad: list[str]
           ) -> tuple[Optional[int], Optional[str]]:
    """The next number to give, checked against the findings on disk; or
    (None, why) when no number may be given now."""
    nxt, why = _read_counter(workspace)
    if why:
        return None, why
    if nxt is None:
        if used:
            return None, (f"cases/{COUNTER} is missing, but findings already have numbers "
                          f"(up to {PREFIX}{max(used)}); put it back with the next number "
                          "never given, so no number is used twice")
        if bad:
            return None, (f"cases/{COUNTER} is missing and {', '.join(bad)} can't be read, "
                          "so it is not known whether a number was given")
        return 1, None
    if used and max(used) >= nxt:
        return None, (f"cases/{COUNTER} says the next number is {nxt}, but {PREFIX}{max(used)} "
                      "is already given; set it after every number ever given")
    return nxt, None


def _add_number(p: Path, n: int) -> bool:
    """Add `number` to one case.json and change nothing else. False when it
    already has one (another run got there first)."""
    doc = json.loads(p.read_text(encoding="utf-8"))
    if short_id(doc):
        return False
    doc["number"] = n
    files.atomic_write_text(p, json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return True


def _number_todo(todo: list[tuple[str, str, Path]], nxt: int) -> tuple[int, list[int]]:
    given = []
    for _at, _cid, p in sorted(todo, key=lambda t: (t[0], t[1])):
        if _add_number(p, nxt):
            given.append(nxt)
            nxt += 1
    return nxt, given


def take(workspace: Path) -> tuple[Optional[int], Optional[str]]:
    """The number for a finding that opens now: (number, None), or (None,
    why) when none can be given (the finding opens without one, and the
    tick says why). Findings already there with no number (opened before
    numbers, or while the counter was bad) are numbered first, so the
    numbers keep the order findings opened in."""
    with _locked(workspace):
        used, todo, bad = _scan(workspace)
        nxt, why = _start(workspace, used, bad)
        if nxt is None:
            return None, why
        if todo:
            nxt, _given = _number_todo(todo, nxt)
        _write_counter(workspace, nxt + 1)
        return nxt, None


def number_old(workspace: Path) -> list[str]:
    """Number each finding that has no number yet, by opened_at then
    case_id, and set the counter after the last one. The tick runs it;
    safe to run twice. Returns lines to show (none when nothing changed)."""
    if not store.cases_dir(workspace).is_dir():
        return []
    with _locked(workspace):
        used, todo, bad = _scan(workspace)
        if not todo:
            return []
        nxt, why = _start(workspace, used, bad)
        if nxt is None:
            return [f"Short IDs: {len(todo)} finding{'s' if len(todo) != 1 else ''} not "
                    f"numbered: {why}."]
        nxt, given = _number_todo(todo, nxt)
        _write_counter(workspace, nxt)
    if not given:
        return []
    span = (f"{PREFIX}{given[0]}" if len(given) == 1
            else f"{PREFIX}{given[0]} to {PREFIX}{given[-1]}")
    return [f"Short IDs: gave {len(given)} older finding{'s' if len(given) != 1 else ''} "
            f"a number ({span})."]


def resolve(workspace: Path, text: str) -> str:
    """The long case ID for "F-33" (or "f-33"). Any other text comes back
    as it is: the command checks it as a long ID, as before. Raises
    store.CaseError when no finding, or more than one, has that number."""
    m = SHORT.match(text or "") if isinstance(text, str) else None
    if not m:
        return text
    n = int(m.group(1))
    used, _todo, _bad = _scan(workspace)
    ids = used.get(n) or []
    if not ids:
        raise store.CaseError(f"no finding {PREFIX}{n}")
    if len(ids) > 1:
        raise store.CaseError(f"{len(ids)} findings have the number {PREFIX}{n} "
                              f"({', '.join(sorted(ids))}); use the long ID")
    return ids[0]


def resolve_for_runs(runs: Path, text: str) -> str:
    """resolve, for the investigation tools that take `--case` and know the
    workspace by its runs/ folder (finalize_answer and sim2real_handoff
    `record-go`): a go is then recorded for the long ID, never for "F-33".
    Raises store.CaseError as resolve does."""
    if not is_short(text):
        return text
    return resolve(Path(runs).parent, text)


def resolve_args(args: Any) -> Optional[str]:
    """Turn a short ID in any finding argument of a parsed command into the
    long ID, in place. Returns None, or why it can't (no workspace, no such
    finding). Arguments that are not short IDs are left as they are."""
    names = [n for n in FINDING_ARGS if is_short(getattr(args, n, None))]
    if not names:
        return None
    ws = getattr(args, "workspace", None)
    if not ws:
        from detectors.core import facts
        try:
            ws = str(facts.find_workspace())
        except facts.FactsError as exc:
            return str(exc)
    ws_path = Path(os.path.expanduser(str(ws)))
    try:
        for n in names:
            setattr(args, n, resolve(ws_path, getattr(args, n)))
    except store.CaseError as exc:
        return str(exc)
    return None
