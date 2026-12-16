"""Looking at a pause again (issue #148): the finding's newest flags, the
changes its pause names, and the keep-going step's conditions as they are
now. ascender.cases.staleness uses it for Ascender's recommendation, and the
map for its routine check. Reads only; approves nothing.

Kept apart from ascender.changes.stale on purpose: the tick imports that
module, and the tick must never import the standing rule or the map (the
import graph is the boundary, tests/test_phase3_tick_safety.py).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import standing_rule
from ascender.changes import stale

def _signal_days(ws: Path) -> list[str]:
    d = Path(ws) / "signals"
    return sorted(p.stem for p in d.glob("*.json") if p.stem[:1].isdigit()) if d.is_dir() else []


def newest_look(ws: Path, case: Mapping[str, Any], rec: Mapping[str, Any]) -> dict[str, Any]:
    """The finding's flags on the newest day that has a flags file, on or
    after the newest day the pause names (symptoms)."""
    days = list(rec.get("days") or [])
    floor = max(days) if days else ""
    later = [d for d in _signal_days(ws) if d >= floor]
    day = later[-1] if later else (floor or None)
    if not day:
        return {"summary": "not known", "day": None, "signals": []}
    return stale.symptoms(ws, case, day)


def pause_hits(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every change the pause's checks name, once each."""
    seen: dict[str, dict[str, Any]] = {}
    for chk in rec.get("checks") or []:
        for h in chk.get("changes") or []:
            seen.setdefault(str(h.get("fingerprint")), dict(h))
    return list(seen.values())


def keep_going_from(choice: str, hits: Sequence[Mapping[str, Any]],
                    look: Mapping[str, Any]) -> Any:
    """The keep-going step's conditions for this pause, whether the standing
    rule is on or not (standing_rule.read_stale_keep_going). A Reading,
    never an approval."""
    rows = list(look.get("signals") or [])
    return standing_rule.read_stale_keep_going(
        recommended=choice, hits=hits, seen=[r.get("seen") for r in rows],
        day=look.get("day"), turned_off=[r.get("rule_off") for r in rows])


def keep_going_reading(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """For the map (issue #148): Ascender's saved recommendation on this
    paused finding (`ascender case stale-recommend`), and the keep-going
    step's conditions as they are now, read from the files (the pause
    record, the newest flags). Reads only; approves nothing.

    {"recommendation": the saved one or None, "reading": a Reading or None,
    "changed": why the saved one no longer fits this pause, or None}. None
    when the finding is not paused by a change. The reading is worked out
    for the saved choice (its first condition is that Ascender recommends
    keep-going), and is None with no saved one. `changed`: it names another
    item than the pause's, or a change touched the finding after Ascender
    looked. One saved before it kept the changes it looked at can't be
    told: not known counts as changed."""
    rec = case.get("stale") or {}
    if case.get("waiting") != stale.PAUSED or not rec or rec.get("choice"):
        return None
    saved = rec.get("recommendation")
    if not isinstance(saved, Mapping) or saved.get("choice") not in [c for c, _m in stale.CHOICES]:
        return {"recommendation": None, "reading": None, "changed": None}
    hits = pause_hits(rec)
    changed = None
    if saved.get("item_id") != rec.get("item_id"):
        changed = (f"it was made for item {saved.get('item_id')}, not this pause's "
                   f"({rec.get('item_id')})")
    elif not isinstance(saved.get("changes"), list):
        changed = ("it does not say which changes it looked at, so whether one came since "
                   "is not known")
    elif sorted(str(h.get("fingerprint")) for h in hits) != sorted(map(str, saved["changes"])):
        changed = "a change touched the finding after Ascender looked"
    return {"recommendation": dict(saved), "changed": changed,
            "reading": keep_going_from(str(saved["choice"]), hits,
                                       newest_look(ws, case, rec))}
