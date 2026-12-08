"""Watch a done finding after a change, and reopen it only when its numbers
moved (the owner, 2026-12-02; this replaces decision Q7's reopen on any
touch).

Changes happen all the time. A change that may touch a done "nothing to
do" or "can't tell" finding is not, by itself, a reason to ask the owner
again. The founded reason is that the finding's own numbers moved after
the change.

1. **What starts a watch.** A change that touches the finding by name
   (recheck.STARTS_WATCH: it changed a flag, env var, setting or version
   the finding's conditions name). A weaker touch (a `component:`
   condition, a change that can't be read closely, the part of the
   cluster alone) starts nothing: a `change-seen` note on the finding,
   and no inbox item.
2. **What is watched.** The finding's own flags. Each day's flags file
   (signals/<day>.json) says whether each one was seen, and at what level.
   A flag fires only when its number passes its alert level, so "seen" is
   "the number is past its level".
3. **Before and after.** "Before" is the newest day before the first
   change that has a flags file. "After" is each day after the change day,
   up to WATCH_DAYS days after the last named change (the change day
   itself is left out: its config is read after the day ends, so its
   numbers may be from before the change).
4. **Moved.** On an after day, one of its flags is seen and it was not
   seen before (it came back), it is at a worse level than before, or it
   is seen and whether it was there before is not known. The first such
   day reopens the finding, and the item names the flag and both days.
5. **Quiet.** WATCH_DAYS days after the last named change, nothing moved:
   the watch ends with a `change-watch-ended` event. The finding stays
   done and nobody is asked.
6. **Can't tell.** A finding with no flags can't be watched: a named
   change reopens it at once, and the item says so. A watch that could
   not read its flags on any after day also reopens it at the end, and
   says so. Missing is never "nothing moved".

A later named change while a watch is on extends it (another
`change-watch` event). A reopen, by the watch or by the owner, ends it.

The watch lives in the finding's events (source `change`, who "ascender
changes"); nothing here writes case.json. Each event's ID comes from the
case and the day, so running twice writes nothing new. It launches
nothing and works unattended.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ascender import ledger, signals as sigmod
from ascender.cases import store
from ascender.changes import recheck, stale

WHO = recheck.WHO
SOURCE = recheck.SOURCE
START = "change-watch"
END = "change-watch-ended"
SEEN = "change-seen"
#: Days after the last named change that the finding is watched.
WATCH_DAYS = 3
#: How bad a flag's level is. A level not listed counts as a warning.
_RANK = {"watch": 0, "changed": 0, "warn": 1, "absent": 1, "missed": 2, "crit": 2,
         "critical": 2}

MOVED, QUIET, WATCHING, BLIND, NO_FLAGS = "moved", "quiet", "watching", "blind", "no-flags"


def _rank(level: Optional[str]) -> int:
    return _RANK.get(str(level or ""), 1)


def plus_days(day: str, n: int) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=n)).isoformat()


def _days_between(first: str, last: str) -> list[str]:
    """The calendar days after `first`, up to and including `last`."""
    out, d = [], plus_days(first, 1)
    while d <= last:
        out.append(d)
        d = plus_days(d, 1)
    return out


# --------------------------------------------------------------------------- #
# The watch, from the finding's events
# --------------------------------------------------------------------------- #


def active(events: Iterable[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The watch on now, or None: {since, until, before_day, days, changes}.
    Events are read in the order they were written; a reopen or an end
    stops the watch."""
    w: Optional[dict[str, Any]] = None
    for e in events:
        kind = e.get("kind")
        if kind == START and e.get("source") == SOURCE:
            d = e.get("detail") or {}
            day = str(e.get("snapshot_id"))
            if w is None:
                w = {"since": day, "before_day": d.get("before_day"), "days": [],
                     "changes": []}
            w["days"].append(day)
            w["changes"] += [dict(c, day=day) for c in d.get("changes") or []]
            w["until"] = plus_days(day, WATCH_DAYS)
        elif kind in (END, "reopened"):
            w = None
    return w


def _flag_days(ws: Path) -> list[str]:
    d = Path(ws) / sigmod.SIGNALS_DIR
    return sorted(p.stem for p in d.glob("*.json") if p.stem[:1].isdigit()) \
        if d.is_dir() else []


def before_day(ws: Path, since: str) -> Optional[str]:
    """The newest day before `since` that has a flags file."""
    days = [d for d in _flag_days(ws) if d < since]
    return days[-1] if days else None


def flag_levels(ws: Path, case: Mapping[str, Any], day: Optional[str]
                ) -> dict[str, dict[str, Any]]:
    """fingerprint -> {title, seen: True|False|None, level, why} on `day`."""
    if day is None:
        return {s.get("fingerprint"): {"title": s.get("title") or s.get("key_text"),
                                       "seen": None, "level": None,
                                       "why": "no day before the change has a flags file"}
                for s in case.get("signals") or []}
    doc = sigmod.read(ws, day) or {}
    levels = {s.get("fingerprint"): s.get("level") for s in doc.get("signals") or []}
    out = {}
    for row in stale.symptoms(ws, case, day)["signals"]:
        fp = row["fingerprint"]
        out[fp] = dict(row, level=levels.get(fp) if row["seen"] else None)
    return out


def check(ws: Path, case: Mapping[str, Any], w: Mapping[str, Any], day: str
          ) -> dict[str, Any]:
    """Did the finding's numbers move after the change, as of `day`?
    {state, day, before_day, until, moved: [...], read_days: [...]}. State:
    MOVED, WATCHING (nothing yet, days left), QUIET (nothing, the watch is
    over) or BLIND (the watch is over and no after day could be read)."""
    before = flag_levels(ws, case, w.get("before_day"))
    until = str(w["until"])
    out: dict[str, Any] = {"before_day": w.get("before_day"), "since": w["since"],
                           "until": until, "moved": [], "read_days": [], "day": None}
    for d in _days_between(str(w["since"]), min(day, until)):
        now = flag_levels(ws, case, d)
        if any(r["seen"] is not None for r in now.values()):
            out["read_days"].append(d)
        moved = []
        for fp, r in now.items():
            if r["seen"] is not True:
                continue
            b = before.get(fp) or {"seen": None, "level": None}
            row = {"fingerprint": fp, "title": r.get("title"), "day": d, "level": r["level"],
                   "before_day": w.get("before_day"), "before_seen": b.get("seen"),
                   "before_level": b.get("level")}
            if b.get("seen") is False:
                moved.append(dict(row, how="came back"))
            elif b.get("seen") is None:
                moved.append(dict(row, how="seen, and not known before"))
            elif _rank(r["level"]) > _rank(b.get("level")):
                moved.append(dict(row, how="got worse"))
        if moved:
            return dict(out, state=MOVED, day=d, moved=moved)
    if day < until:
        return dict(out, state=WATCHING)
    return dict(out, state=QUIET if out["read_days"] else BLIND, day=until)


def moved_lines(res: Mapping[str, Any]) -> list[str]:
    """What moved, in words, one line per flag."""
    out = []
    for m in res.get("moved") or []:
        name = m.get("title") or m["fingerprint"]
        lvl = f" ({m['level']})" if m.get("level") else ""
        if m["how"] == "came back":
            out.append(f"{name}: seen on {m['day']}{lvl}; not seen on {m['before_day']}, "
                       "before the change")
        elif m["how"] == "got worse":
            out.append(f"{name}: {m.get('before_level')} on {m['before_day']}, before the "
                       f"change; {m.get('level')} on {m['day']}")
        else:
            out.append(f"{name}: seen on {m['day']}{lvl}; whether it was there before the "
                       "change is not known"
                       + (f" (no flags file before {res.get('since')})"
                          if not m.get("before_day") else f" on {m['before_day']}"))
    return out


# --------------------------------------------------------------------------- #
# Writing the events
# --------------------------------------------------------------------------- #


def _ev(kind: str, case: Mapping[str, Any], *, key: list[Any], day: str,
        detail: Mapping[str, Any], at: Optional[str]) -> dict[str, Any]:
    return ledger.make(kind, who=WHO, source=SOURCE, cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"], key=key,
                       snapshot_id=day, at=at, detail=detail)


def _hits(hits: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{k: h.get(k) for k in ("fingerprint", "title", "why", "by")} for h in hits]


def start(ws: Path, case: Mapping[str, Any], hits: Iterable[Mapping[str, Any]], *,
          day: str, at: Optional[str] = None) -> None:
    """Start the watch, or extend the one on, for named changes seen on `day`."""
    q = store.LocalWorkQueue(ws)
    w = active(q.events(case["case_id"]))
    since = w["since"] if w else day
    bday = w.get("before_day") if w else before_day(ws, day)
    q.add_events(case["case_id"], [_ev(
        "change-watch", case, key=["watch", day], day=day, at=at,
        detail={"changes": _hits(hits), "since": since, "before_day": bday,
                "until": plus_days(day, WATCH_DAYS),
                "note": "a change named something this done finding depends on; it is "
                        "reopened only if its flags show up or get worse after the change"})])


def end(ws: Path, case: Mapping[str, Any], res: Mapping[str, Any], *, day: str,
        at: Optional[str] = None) -> None:
    """End a watch in which nothing moved. The finding stays done."""
    store.LocalWorkQueue(ws).add_events(case["case_id"], [_ev(
        "change-watch-ended", case, key=["watch-ended", res["since"], day], day=day, at=at,
        detail={"since": res["since"], "until": res["until"],
                "before_day": res.get("before_day"), "read_days": res.get("read_days"),
                "note": "nothing moved after the change: the finding stays done"})])


def note(ws: Path, case: Mapping[str, Any], hits: Iterable[Mapping[str, Any]], *, day: str,
         at: Optional[str] = None) -> None:
    """A change touched the finding only weakly: a note, and nothing asked."""
    store.LocalWorkQueue(ws).add_events(case["case_id"], [_ev(
        "change-seen", case, key=["seen", day], day=day, at=at,
        detail={"changes": _hits(hits),
                "note": "this change names nothing the finding depends on by name, so it "
                        "starts no watch and asks nothing"})])


def on_day(ws: Path, day: str) -> dict[str, list[dict[str, Any]]]:
    """What the watch wrote for `day`, read back from the events (so a second
    run gives the same day file): {started, ended, seen}."""
    q = store.LocalWorkQueue(ws)
    out: dict[str, list[dict[str, Any]]] = {"started": [], "ended": [], "seen": []}
    which = {START: "started", END: "ended", SEEN: "seen"}
    for c in q.all():
        for e in q.events(c["case_id"]):
            if e.get("kind") in which and e.get("source") == SOURCE \
                    and e.get("snapshot_id") == day:
                d = e.get("detail") or {}
                out[which[e["kind"]]].append(
                    {"case_id": c["case_id"], "pool_id": c["pool_id"],
                     **{k: d.get(k) for k in ("changes", "since", "until", "before_day",
                                              "read_days") if k in d}})
    for v in out.values():
        v.sort(key=lambda x: x["case_id"])
    return out
