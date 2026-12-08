"""Days are UTC: when one ends, in words, in UTC and in this machine's zone.

Ascender's days are UTC days (a day is finished at 00:00 UTC the next
day). An owner far from UTC cannot guess when that is, so every "run it
again after the day ends" message gives the clock time in both zones:

    after 00:00 UTC on 2026-12-09 (19:00 EST on 2026-12-08), plus a few
    minutes for the last data to land

Part-days are never recorded. `PART_DAY_WHY` says why, in one line.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Optional

LAND = "plus a few minutes for the last data to land"
PART_DAY_WHY = ("Part-days are not recorded: the rules learn each pool's normal levels from "
                "whole days, so a part-day would skew them.")


def day_end(day: date) -> datetime:
    """When a UTC day is finished: 00:00 UTC the day after."""
    return datetime.combine(day + timedelta(days=1), time.min, timezone.utc)


def clock_words(at: datetime, tz: Optional[tzinfo] = None) -> str:
    """A moment in UTC and in the local zone (`tz`, or this machine's):
    `00:00 UTC on 2026-12-09 (19:00 EST on 2026-12-08)`. The local part is
    left out when the local zone is UTC itself."""
    utc = at.astimezone(timezone.utc)
    local = utc.astimezone(tz) if tz is not None else utc.astimezone()
    out = f"{utc:%H:%M} UTC on {utc.date().isoformat()}"
    if local.utcoffset() == timedelta(0):
        return out
    name = local.tzname() or local.strftime("UTC%z")
    on = f" on {local.date().isoformat()}" if local.date() != utc.date() else ""
    return f"{out} ({local:%H:%M} {name}{on})"


def after_day_words(day: date, tz: Optional[tzinfo] = None) -> str:
    """`after 00:00 UTC on <day+1> (<local>), plus a few minutes for the
    last data to land`: when `day` is finished and its data is in."""
    return f"after {clock_words(day_end(day), tz)}, {LAND}"


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
