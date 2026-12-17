"""The measured part of a finding's title (issue #148, part 1).

A finding's title is its plain name (written by Ascender) and a measured
part from saved data, never from prose:

    Slow evenings: e2e-p95 72.00 s at first, goal < 30 s, 18:00-20:00 UTC

The measured part is saved once, when the finding opens, as
`first_measured` in case.json, and never changes after: the title says
"at first", so a row does not read as how things are now. The newest value
is on the finding's page (the goal line). Where it comes from, first match
wins:

    goal      the finding's goal (or, with none, the goal its first flag
              names) on the first of its days that still has a goal check
              (verdict/goals.json): metric, value, target and day. Hours
              only when a busy flag of the finding names a busy window set
              and that saved set has them.
    flag      the first flag's own number, from that day's signals file,
              when it has one
    pool-day  the pool and the first day; no number is guessed

Its days are the finding's baseline day and its flags' days, oldest first.
A finding opened before this was saved gets it from the tick (fill_old),
read the same way. The page reads it (for_case) and never writes.

A saved file of the wrong shape (a list where a mapping should be, say) is
read as no record, the way the map reads it (guide._goal_rows), and a link
is not followed (guide._read_json): it never stops the tick or the page.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender.cases import store
from detectors.core import files

FIELD = "first_measured"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: A flag value that is text is a number only when it starts like one
#: ("1,234", "0.97"); "not collected" is no number.
_NUMBER_TEXT = re.compile(r"^-?\d")
#: Flag sources whose key names a goal.
GOAL_SOURCES = ("goal", "busy", "slo")
#: What a read of the saved files may raise. Callers that must not stop
#: (the page, the tick, a save) catch these and save nothing.
READ_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError)


def _map(x: Any) -> Mapping[str, Any]:
    """x when it is a mapping, else an empty one (a wrong shape is no record)."""
    return x if isinstance(x, Mapping) else {}


def _list(x: Any) -> list[Any]:
    """x when it is a list, else an empty one (a wrong shape is no record)."""
    return x if isinstance(x, list) else []


def _read(path: Path) -> Optional[Any]:
    """A JSON file's content, or None when it is not there or is a link (as
    guide._read_json). A file that can't be read raises."""
    if path.is_symlink() or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _first_flags(case: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The finding's flags, first seen first (ties keep the saved order)."""
    sigs = [s for s in _list(case.get("signals")) if isinstance(s, Mapping)]
    return sorted(sigs, key=lambda s: str(s.get("first_seen") or ""))


def days(case: Mapping[str, Any]) -> list[str]:
    """The finding's baseline day and its flags' days, oldest first."""
    out = {str(_map(case.get("baseline")).get("snapshot_id") or "")}
    for s in _first_flags(case):
        out |= {str(d) for d in _list(s.get("days"))}
    return sorted(d for d in out if _DAY.match(d))


def _goal_id(case: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """(goal ID, busy set named by a busy flag of that goal, if any)."""
    gid = _map(case.get("goal")).get("goal_id")
    keys = [_map(s.get("key")) for s in _first_flags(case)]
    if not gid:
        gid = next((str(k.get("goal")) for k in keys
                    if k.get("source") in GOAL_SOURCES and k.get("goal")), None)
    if not gid:
        return None, None
    busy = next((str(k.get("set")) for k in keys
                 if k.get("source") == "busy" and str(k.get("goal")) == str(gid)
                 and k.get("set")), None)
    return str(gid), busy


def _hours(name: str, b: Mapping[str, Any]) -> Optional[tuple[str, str]]:
    """(value text, "HH:MM-HH:MM UTC") of a missed busy set, when the saved
    set has both."""
    if b.get("result") != "missed":
        return None
    if name == "peak":
        w = _map((_list(b.get("per_window")) or [{}])[0])
        value = b.get("value_text")
    else:
        w = _map(b.get("worst"))
        value = w.get("value_text")
    if value and w.get("start_text") and w.get("end_text"):
        return str(value), f"{w['start_text']}-{w['end_text']} UTC"
    return None


def _from_goal(ws: Path, pool: str, gid: str, busy: Optional[str], day: str
               ) -> Optional[dict[str, Any]]:
    rel = f"snapshots/{day}/verdict/goals.json"
    doc = _read(Path(ws) / rel)
    if not isinstance(doc, Mapping):
        return None
    rows = _list(_map(_map(doc.get("pools")).get(pool)).get("goals"))
    row = next((g for g in rows if isinstance(g, Mapping) and str(g.get("id")) == gid), None)
    if row is None:
        return None
    rec = {"from": "goal", "goal_id": gid, "what": row.get("what"), "metric": row.get("metric"),
           "target": row.get("target"), "day": day, "file": rel, "hours": None}
    b = _map(_map(row.get("sets")).get(busy)) if busy else {}
    hv = _hours(busy, b) if busy else None
    if hv:
        return dict(rec, value_text=hv[0], hours=hv[1], set=busy)
    if row.get("value") is not None and row.get("value_text"):
        return dict(rec, value_text=str(row["value_text"]))
    return None


def _number_text(v: Any) -> Optional[str]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return f"{v:.4g}" if isinstance(v, float) else str(v)
    if isinstance(v, str) and _NUMBER_TEXT.match(v.strip()):
        return v.strip()
    return None


def _from_flag(ws: Path, flag: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    day = str(flag.get("first_seen") or "")
    if not _DAY.match(day):
        return None
    rel = f"signals/{day}.json"
    doc = _read(Path(ws) / rel)
    if not isinstance(doc, Mapping):
        return None
    sig = next((s for s in _list(doc.get("signals")) if isinstance(s, Mapping)
                and s.get("fingerprint") == flag.get("fingerprint")), None)
    text = _number_text((sig or {}).get("value"))
    if text is None:
        return None
    return {"from": "flag", "fingerprint": flag.get("fingerprint"),
            "what": str(flag.get("what") or sig.get("what") or flag.get("fingerprint")),
            "value_text": text, "day": day, "file": rel}


def first(ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    """The measured part, read from saved data as the module says. Reads
    only. A file that can't be read raises (OSError, ValueError), so nothing
    is saved from a bad read; a file of the wrong shape is no record."""
    pool = str(case.get("pool_id"))
    ds = days(case)
    gid, busy = _goal_id(case)
    if gid:
        for d in ds:
            rec = _from_goal(ws, pool, gid, busy, d)
            if rec:
                return rec
    flags = _first_flags(case)
    if flags:
        rec = _from_flag(ws, flags[0])
        if rec:
            return rec
    day = (str(flags[0].get("first_seen") or "") if flags else "") or (ds[0] if ds else "")
    if not _DAY.match(day):
        day = str(case.get("opened_at") or "")[:10] or None
    return {"from": "pool-day", "pool_id": pool, "day": day}


def for_case(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The saved measured part, or, for an older finding, the same read
    now (nothing is written). None when it can't be read."""
    rec = case.get(FIELD)
    if isinstance(rec, Mapping):
        return dict(rec)
    try:
        return first(ws, case)
    except READ_ERRORS:
        return None


def words(rec: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The measured part in words: "ttft-p95 6.10 s at first, goal < 2 s"."""
    if not isinstance(rec, Mapping):
        return None
    how = rec.get("from")
    if how == "goal":
        out = f"{rec.get('goal_id')} {rec.get('value_text')} at first"
        if rec.get("target"):
            out += f", goal {rec['target']}"
        if rec.get("hours"):
            out += f", {rec['hours']}"
        return out
    if how == "flag":
        return f"{rec.get('what')} {rec.get('value_text')} at first"
    if how == "pool-day":
        return f"pool {rec.get('pool_id')}" + (f", first seen {rec['day']}"
                                              if rec.get("day") else "")
    return None


def title(name: str, rec: Optional[Mapping[str, Any]]) -> str:
    """"<plain name>: <measured part>", or the name alone without one."""
    w = words(rec)
    return f"{name}: {w}" if w else str(name)


def fill_old(ws: Path) -> list[str]:
    """Save the measured part of each finding that has none (opened before
    it was saved). Adds that one field and changes nothing else. Each
    finding is read and written back under the cases/ lock (store.locked),
    so a save at the same time (the owner closing it, say) is not undone.
    The tick runs it; safe to run twice. Returns lines to show."""
    d = store.cases_dir(ws)
    done, problems = 0, []
    for p in sorted(d.glob(f"*/{store.CASE_FILE}")) if d.is_dir() else []:
        with store.locked(ws):
            try:
                c = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(c, dict) or c.get(FIELD) is not None:
                    continue
                c[FIELD] = first(ws, c)
            except READ_ERRORS as exc:
                problems.append(f"{p.parent.name}: {exc}")
                continue
            files.atomic_write_text(p, json.dumps(c, indent=1, sort_keys=True) + "\n")
        done += 1
    out = []
    if done:
        out.append(f"Titles: saved the first measured value of {done} older finding"
                   f"{'s' if done != 1 else ''}.")
    out += [f"Titles: not saved for {x}" for x in problems]
    return out
