"""Time handling shared by every detector.

- One fixed moment per run. Every question in a run asks about that instant.
  The default is 23:59:59Z of a data day (B3).
- Folders and windows are named by DATA time, never by clock time.
- Three run kinds: `live`, `snapshot`, `whatif`. History counts the first two,
  never the third.
- One output header, the same in every detector's output.

All times are UTC. Text form is RFC3339 with a `Z` and whole seconds:
`2026-11-17T23:59:59Z`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Mapping, Optional, Union

RunKind = Literal["live", "snapshot", "whatif"]
RUN_KINDS: tuple[str, ...] = ("live", "snapshot", "whatif")
HISTORY_RUN_KINDS: frozenset[str] = frozenset({"live", "snapshot"})

HEADER_SCHEMA = "detector-header/1"
DAY_SECONDS = 86400

Moment = Union[str, int, float, datetime]

_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d|w|y)")
_UNIT_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


class TimingError(ValueError):
    """A moment, day or duration could not be read."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_rfc3339(dt: datetime) -> str:
    """`2026-11-17T23:59:59Z`. Naive datetimes are taken as UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_moment(value: Moment) -> datetime:
    """Read a moment: RFC3339 text, Unix seconds (int, float or digit text),
    or a datetime. Returns an aware UTC datetime. Naive input is taken as UTC.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, bool):
        raise TimingError(f"not a moment: {value!r}")
    elif isinstance(value, (int, float)):
        try:
            dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (ValueError, OverflowError, OSError) as exc:
            # NaN, infinity, or seconds past the years a datetime holds.
            raise TimingError(f"not a moment: {value!r}") from exc
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise TimingError("empty moment")
        try:
            dt = datetime.fromtimestamp(float(text), tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            # Not a number, or one no datetime holds ("inf", "1e20"): then
            # it must be RFC3339 text.
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
            except ValueError as exc:
                raise TimingError(f"not an RFC3339 time or Unix seconds: {value!r}") from exc
    else:
        raise TimingError(f"not a moment: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def epoch_seconds(value: Moment) -> float:
    """Unix seconds of a moment (float; whole seconds come back as x.0)."""
    return parse_moment(value).timestamp()


def record_time(at: Optional[Moment], sent: Optional[datetime] = None) -> str:
    """The instant a question asked about, as RFC3339.

    With `at` that is the pinned instant. Without it Prometheus answers for
    "now", so the send time (or the current time) is the best record of it.
    This is the rule pack's `_record_time`, made shared; unreadable `at` text
    is returned unchanged rather than guessed at.
    """
    if at is None or (isinstance(at, str) and not at.strip()):
        return format_rfc3339(sent or utc_now())
    try:
        return format_rfc3339(parse_moment(at))
    except TimingError:
        return str(at)


def parse_day(value: Union[str, date, datetime]) -> date:
    """`YYYY-MM-DD`, a date, or a datetime (its UTC date)."""
    if isinstance(value, datetime):
        return parse_moment(value).date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise TimingError(f"not a YYYY-MM-DD day: {value!r}") from exc


def moment_for_day(day: Union[str, date, datetime]) -> str:
    """The fixed moment of a data day: `YYYY-MM-DDT23:59:59Z`."""
    return f"{parse_day(day).isoformat()}T23:59:59Z"


def data_day(moment: Moment) -> str:
    """The data day a moment belongs to, `YYYY-MM-DD` (UTC date)."""
    return parse_moment(moment).date().isoformat()


def last_complete_day(now: Optional[datetime] = None) -> str:
    """The most recent UTC day that has fully ended: yesterday, UTC."""
    current = parse_moment(now) if now is not None else utc_now()
    return (current.date() - timedelta(days=1)).isoformat()


@dataclass(frozen=True)
class RunMoment:
    """The one fixed moment of a run."""

    at: datetime        # aware UTC
    iso: str            # RFC3339
    epoch: int          # Unix seconds (whole)
    day: str            # data day, YYYY-MM-DD

    @staticmethod
    def of(value: Moment) -> "RunMoment":
        dt = parse_moment(value).replace(microsecond=0)
        return RunMoment(at=dt, iso=format_rfc3339(dt), epoch=int(dt.timestamp()),
                         day=dt.date().isoformat())


def fixed_moment(at: Optional[Moment] = None, day: Optional[Union[str, date]] = None, *,
                 now: Optional[datetime] = None) -> RunMoment:
    """Pick a run's one moment.

    - `at` given: that instant (fractions of a second dropped).
    - else `day` given: 23:59:59Z of that day.
    - else: 23:59:59Z of the last complete UTC day (yesterday).
    Giving both is an error: a run has exactly one moment.
    """
    if at is not None and day is not None:
        raise TimingError("give a moment or a day, not both")
    if at is not None:
        return RunMoment.of(at)
    if day is not None:
        return RunMoment.of(moment_for_day(day))
    return RunMoment.of(moment_for_day(last_complete_day(now)))


def folder_name(moment: Moment) -> str:
    """Output folder name for a daily run: the data day, `YYYY-MM-DD`.

    Same as the snapshot ID. Named by data time, so two runs about the same
    moment land in the same folder whenever they ran.
    """
    return data_day(moment)


#: A what-if run's outputs go in this folder under the day's folder, never
#: over the day's real outputs.
WHATIF_DIRNAME = "whatif"


def output_dir(out: Union[str, Path], moment: Moment, run_kind: str) -> Path:
    """Where a detector run with `--out DIR` writes, the same in all three:
    `DIR/<data day>/` (folder_name: named by data time, never the clock),
    and a what-if run `DIR/<data day>/whatif/`, so a what-if never writes
    over the day's real outputs."""
    folder = Path(out).expanduser() / folder_name(moment)
    return folder / WHATIF_DIRNAME if check_run_kind(run_kind) == "whatif" else folder


def lookback_text(seconds: Union[int, float]) -> str:
    """A window length as the PromQL duration the detectors write for
    `$LOOKBACK`: one day is `24h`, several whole days `<n>d`, else whole
    hours `<n>h`, whole minutes `<n>m`, or `<n>s`."""
    seconds = int(seconds)
    if seconds <= 0:
        raise TimingError(f"a lookback must be positive, not {seconds}s")
    if seconds % DAY_SECONDS == 0:
        days = seconds // DAY_SECONDS
        return f"{days}d" if days > 1 else "24h"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def window_index(moment: Moment, window_seconds: int = DAY_SECONDS) -> int:
    """Epoch-aligned window number that holds the moment."""
    return int(epoch_seconds(moment)) // int(window_seconds)


def window_id(moment: Moment, window_seconds: int = DAY_SECONDS) -> str:
    """Window ID, the same rule the peer group and headroom tools use.

    24h windows: `W24-YYYYMMDD`. Other whole-hour windows: `W<h>-YYYYMMDDTHH`.
    Not whole hours: `W<s>s-YYYYMMDDTHHMM`. Start of the window, UTC.
    """
    window_seconds = int(window_seconds)
    if window_seconds <= 0:
        raise TimingError("window_seconds must be positive")
    idx = window_index(moment, window_seconds)
    start = datetime.fromtimestamp(idx * window_seconds, tz=timezone.utc)
    if window_seconds % 3600 == 0:
        hours = window_seconds // 3600
        if hours == 24:
            return f"W24-{start:%Y%m%d}"
        return f"W{hours}-{start:%Y%m%dT%H}"
    return f"W{window_seconds}s-{start:%Y%m%dT%H%M}"


def parse_duration(value: Union[str, int, float]) -> float:
    """Seconds in a PromQL duration (`1d`, `30m`, `1h30m`, `300s`) or a number."""
    if isinstance(value, bool):
        raise TimingError(f"not a duration: {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    pos, total = 0, 0.0
    for m in _DURATION_PART.finditer(text):
        if m.start() != pos:
            raise TimingError(f"not a duration: {value!r}")
        total += float(m.group(1)) * _UNIT_SECONDS[m.group(2)]
        pos = m.end()
    if pos != len(text) or not text:
        raise TimingError(f"not a duration: {value!r}")
    return total


def check_run_kind(kind: str) -> str:
    if kind not in RUN_KINDS:
        raise TimingError(f"run kind must be one of {list(RUN_KINDS)}, got {kind!r}")
    return kind


def counts_for_history(kind: str) -> bool:
    """History counts live and snapshot runs, never what-if runs."""
    return check_run_kind(kind) in HISTORY_RUN_KINDS


def output_header(*, cluster_id: str, pool_id: str, moment: Moment, run_kind: str, tool: str,
                  versions: Optional[Mapping[str, Any]] = None,
                  traffic: Optional[Mapping[str, Any]] = None,
                  snapshot_id: Optional[str] = None) -> dict[str, Any]:
    """The header every detector output carries, in this key order:

        {"schema": "detector-header/1", "cluster_id", "pool_id", "moment",
         "data_day", "run_kind", "counts_for_history", "snapshot_id", "tool",
         "versions", "traffic"}

    `versions` is copied (keys sorted). `traffic` is the pool's traffic block
    from `traffic.check_traffic`, copied as given, or None for a cluster-wide
    output (`pool_id="_cluster"`).
    """
    if not cluster_id:
        raise TimingError("output header needs a cluster_id")
    if not pool_id:
        raise TimingError("output header needs a pool_id (or '_cluster')")
    if not tool:
        raise TimingError("output header needs a tool name")
    rm = RunMoment.of(moment)
    kind = check_run_kind(run_kind)
    return {
        "schema": HEADER_SCHEMA,
        "cluster_id": str(cluster_id),
        "pool_id": str(pool_id),
        "moment": rm.iso,
        "data_day": rm.day,
        "run_kind": kind,
        "counts_for_history": kind in HISTORY_RUN_KINDS,
        "snapshot_id": snapshot_id,
        "tool": str(tool),
        "versions": {str(k): versions[k] for k in sorted(versions)} if versions else {},
        "traffic": dict(traffic) if traffic is not None else None,
    }
