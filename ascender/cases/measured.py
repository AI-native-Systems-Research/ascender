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


def _read(path: Path) -> Optional[Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _first_flags(case: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The finding's flags, first seen first (ties keep the saved order)."""
    sigs = [s for s in case.get("signals") or [] if isinstance(s, Mapping)]
    return sorted(sigs, key=lambda s: str(s.get("first_seen") or ""))


def days(case: Mapping[str, Any]) -> list[str]:
    """The finding's baseline day and its flags' days, oldest first."""
    out = {str((case.get("baseline") or {}).get("snapshot_id") or "")}
    for s in _first_flags(case):
        out |= {str(d) for d in s.get("days") or []}
    return sorted(d for d in out if _DAY.match(d))


def _goal_id(case: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """(goal ID, busy set named by a busy flag of that goal, if any)."""
    gid = (case.get("goal") or {}).get("goal_id")
    flags = _first_flags(case)
    if not gid:
        gid = next((str((s.get("key") or {}).get("goal")) for s in flags
                    if (s.get("key") or {}).get("source") in GOAL_SOURCES
                    and (s.get("key") or {}).get("goal")), None)
    if not gid:
        return None, None
    busy = next((str(k.get("set")) for s in flags
                 if (k := s.get("key") or {}).get("source") == "busy"
                 and str(k.get("goal")) == str(gid) and k.get("set")), None)
    return str(gid), busy


def _hours(name: str, b: Mapping[str, Any]) -> Optional[tuple[str, str]]:
    """(value text, "HH:MM-HH:MM UTC") of a missed busy set, when the saved
    set has both."""
    if b.get("result") != "missed":
        return None
    if name == "peak":
        w = (b.get("per_window") or [{}])[0] or {}
        value = b.get("value_text")
    else:
        w = b.get("worst") or {}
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
    rows = ((doc.get("pools") or {}).get(pool) or {}).get("goals") or []
    row = next((g for g in rows if isinstance(g, Mapping) and str(g.get("id")) == gid), None)
    if row is None:
        return None
    rec = {"from": "goal", "goal_id": gid, "what": row.get("what"), "metric": row.get("metric"),
           "target": row.get("target"), "day": day, "file": rel, "hours": None}
    b = ((row.get("sets") or {}).get(busy) or {}) if busy else {}
    hv = _hours(busy, b) if busy and isinstance(b, Mapping) else None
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
    sig = next((s for s in doc.get("signals") or [] if isinstance(s, Mapping)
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
    is saved from a bad read."""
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
    except (OSError, ValueError):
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
    it was saved). Adds that one field and changes nothing else. The tick
    runs it; safe to run twice. Returns lines to show."""
    d = store.cases_dir(ws)
    done, problems = 0, []
    for p in sorted(d.glob(f"*/{store.CASE_FILE}")) if d.is_dir() else []:
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(c, dict) or c.get(FIELD) is not None:
                continue
            c[FIELD] = first(ws, c)
        except (OSError, ValueError) as exc:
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
