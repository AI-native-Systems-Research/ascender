"""Events: every change to a case, and every human choice (plan Phase 3).

One line per event, in JSON. A case's events are in
`cases/<case-id>/events.jsonl`; events that belong to no case are in the
workspace's `events.jsonl`. Each event says who, when, and where it came
from:

    chat      the owner, in a live session
    inbox     the owner, through an inbox answer file (read from Phase 4)
    tick      `ascender tick`, with nobody choosing anything
    grouping  the agent applying a grouping it wrote (grouping.md says why)
    change    a change signal (`ascender changes`, also run by the tick),
              with nobody choosing anything: it may reopen a closed case
    agent     an agent's step on a case (Phase 4: open, plan drafted,
              verdict written, a launch copied from the runtime), with
              nobody choosing anything; it acts only on a go already given
    ui        the owner, through the local case page (`ascender ui`): a
              case choice, an inbox answer, or a go typed with its short code
    standing-rule
              Ascender, approving one step on the standing rule's list
              (ascender/standing_rule.py: a plan, a draft answer, a capture,
              a simulator run under the cost limit, a decision fact, a
              cleanly replayed sweep rule) under the rule the owner turned on.
              Its who is `ascender`; its detail names the event that turned
              the rule on. Not a human source (findings guide design, owner
              2026-11-25)

Human choices (merge, split, close, reopen, a typed question, an inbox
answer, a go or an approval) come only from `chat`, `inbox` or `ui`, and
always name who made them. `chat` and `ui` are LIVE_SOURCES: the owner is
there now, so both are refused when the unattended flag is set. `inbox` is
an answer file the owner wrote earlier.

Every write is safe to run twice. An event the loop makes by itself has an
ID built from what it is about, so the same event is never written twice.

Writes only add to the end of the file, each batch in one write, never by
rewriting it: two sessions adding events at the same time (the tick's
helpers, the page) then both keep theirs, where a rewrite would drop the
one written first. So a reader skips an unfinished last line (one still
being written, or cut off by a crash), and keeps only the first line of
an event ID that two writers added at the same moment.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from detectors.core import timing

SOURCES = ("chat", "inbox", "tick", "grouping", "change", "agent", "ui",
           "standing-rule")
HUMAN_SOURCES = ("chat", "inbox", "ui")
UI = "ui"
#: The owner typed it just now (not an answer file): refused unattended.
LIVE_SOURCES = ("chat", "ui")
#: Names that are not a person: a human choice naming one is refused.
NOT_A_PERSON = ("tick", "agent", "ascender")
WORKSPACE_EVENTS = "events.jsonl"
CLUSTER = "_cluster"


class EventError(ValueError):
    pass


def now_text() -> str:
    return timing.format_rfc3339(timing.utc_now())


def event_id(kind: str, case_id: Optional[str], key: Any) -> str:
    text = json.dumps([kind, case_id, key], sort_keys=True, separators=(",", ":"))
    return "ev-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read(path: Path) -> list[dict[str, Any]]:
    """The file's events, oldest first. Skipped: a last line with no newline
    that is not whole JSON (still being written), a line that is not whole
    JSON and has a blank line after it (cut off by a crash: _append_text
    put the blank line there), and an event ID seen before (see the top).
    Any other line that is not JSON is an error, as before."""
    if not Path(path).is_file():
        return []
    text = Path(path).read_text(encoding="utf-8")
    rows = text.split("\n")
    tail = rows.pop()                 # "" when the file ends with a newline
    out: list[dict[str, Any]] = []
    for i, l in enumerate(rows):
        if not l.strip():
            continue
        try:
            out.append(json.loads(l))
        except ValueError:
            if i + 1 < len(rows) and not rows[i + 1].strip():
                continue              # cut off by a crash
            raise
    if tail.strip():
        try:
            out.append(json.loads(tail))
        except ValueError:
            pass                      # unfinished: the writer is not done
    seen: set[Any] = set()
    kept = []
    for e in out:
        eid = e.get("event_id") if isinstance(e, dict) else None
        if eid is not None:
            if eid in seen:
                continue
            seen.add(eid)
        kept.append(e)
    return kept


def _append_text(path: Path, text: str) -> None:
    """Add `text` to the end of the file in one write (O_APPEND: the system
    puts each write after every other one). A new file is 0600, as
    files.atomic_write_text makes it. A link is refused: a write must not
    land in a file elsewhere."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        if path.is_symlink():
            raise EventError(f"{path} is a link; events are not written through one") from None
        raise exc
    try:
        if os.fstat(fd).st_size:
            # A line cut off by a crash would glue onto ours: end it, then
            # a blank line, which tells read() to skip it. (A writer still
            # busy can't be the cause: O_APPEND puts our write after its
            # whole line, and the blank lines are then skipped.)
            with open(path, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    text = "\n\n" + text
        data = text.encode("utf-8")
        while data:
            n = os.write(fd, data)
            data = data[n:]
        os.fsync(fd)
    finally:
        os.close(fd)


def make(kind: str, *, who: str, source: str, cluster_id: str, pool_id: str,
         case_id: Optional[str] = None, detail: Optional[Mapping[str, Any]] = None,
         key: Any = None, at: Optional[str] = None,
         snapshot_id: Optional[str] = None) -> dict[str, Any]:
    """One event. `key`: what makes a loop event unique (None for a human
    choice, which is unique by its time)."""
    if source not in SOURCES:
        raise EventError(f"source must be one of {SOURCES}, not {source!r}")
    if not who or not str(who).strip():
        raise EventError("an event must say who")
    if source in HUMAN_SOURCES and str(who).strip().lower() in NOT_A_PERSON:
        raise EventError(f"a {source} event is a human choice; name the person, not {who!r}")
    at = at or now_text()
    eid = event_id(kind, case_id, key if key is not None else [who, source, at, detail])
    ev: dict[str, Any] = {"event_id": eid, "at": at, "kind": kind, "who": str(who).strip(),
                          "source": source, "cluster_id": cluster_id, "pool_id": pool_id}
    if case_id is not None:
        ev["case_id"] = case_id
    if snapshot_id is not None:
        ev["snapshot_id"] = snapshot_id
    ev["detail"] = dict(detail or {})
    return ev


def append(path: Path, events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Add the events not already in the file. Returns the ones added."""
    path = Path(path)
    old = read(path)
    seen = {e.get("event_id") for e in old}
    new = []
    for e in events:
        if e["event_id"] not in seen:
            seen.add(e["event_id"])
            new.append(dict(e))
    if new:
        _append_text(path, "".join(json.dumps(e, sort_keys=True) + "\n" for e in new))
    return new


def workspace_events(workspace: Path) -> Path:
    return Path(workspace) / WORKSPACE_EVENTS
