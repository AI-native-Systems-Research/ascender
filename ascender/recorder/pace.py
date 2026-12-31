"""How hard Ascender may press on Prometheus: the pause between requests,
and how many may be open at once.

Every command that reads Prometheus sends its requests with a pause between
them (`--pause`, in seconds). The owner approves previews that say so, so
the pause is the owner's to lower, never a command line's:

- `--pause` below DEFAULT_PAUSE_S is refused, unless cluster.yaml's
  `prometheus.min_pause_s` allows it. That setting is the shortest pause the
  owner allows, from 0 up to the default. Missing means the default.
- `--pause` that is not a number of seconds (negative, NaN, infinite) is
  always refused.
- Only the owner's go changes `prometheus.min_pause_s`
  (`ascender cluster change draft --set-min-pause S`); the standing rule and
  the automatic pick-up never do.

How many requests may be open at once is the owner's too:

- `prometheus.max_parallel_requests` in cluster.yaml takes 1 to
  HARD_MAX_PARALLEL. Missing means 1: one request at a time, as before.
  Anything else is refused.
- HARD_MAX_PARALLEL is the one hard limit. No setting, flag or environment
  variable goes above it: `open_limit` cuts any number down to it, and the
  request loop that sends in parallel (the raw data export's chunks,
  ascender.recorder.rawdata) asks `open_limit` for its number. Every other
  read still goes one at a time.
- The pause holds between one request's start and the next.
- Only the owner's go changes the setting
  (`ascender cluster change draft --set-max-parallel N`).

`words` is the pace in plain words, for every preview of a read.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Optional

#: Seconds between two Prometheus requests when nothing else is said.
DEFAULT_PAUSE_S = 0.5
#: cluster.yaml key, under `prometheus:`: the shortest pause the owner allows.
MIN_PAUSE_KEY = "min_pause_s"
#: The most Prometheus requests open at once. The one hard limit: nothing
#: goes above it.
HARD_MAX_PARALLEL = 4
#: cluster.yaml key, under `prometheus:`: the most requests open at once.
MAX_PARALLEL_KEY = "max_parallel_requests"


class PaceError(ValueError):
    """A pause that is refused, or a pause setting that cannot be read."""


def _seconds(value: Any) -> Optional[float]:
    """A finite number of seconds, 0 or more, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) and v >= 0 else None


def min_pause(prom: Optional[Mapping[str, Any]]) -> float:
    """The shortest pause the owner allows: cluster.yaml's
    `prometheus.min_pause_s`, or the default when it is missing. Raises
    PaceError when it is set to anything else than 0 to the default."""
    if not isinstance(prom, Mapping) or prom.get(MIN_PAUSE_KEY) is None:
        return DEFAULT_PAUSE_S
    raw = prom.get(MIN_PAUSE_KEY)
    v = _seconds(raw)
    if v is None or v > DEFAULT_PAUSE_S:
        raise PaceError(f"cluster.yaml's prometheus.{MIN_PAUSE_KEY} is {raw!r}: it takes a "
                        f"number of seconds from 0 to {DEFAULT_PAUSE_S:g} (the shortest pause "
                        "the owner allows between Prometheus requests)")
    return v


def min_pause_value(text: Any, flag: str = "--set-min-pause") -> float:
    """The command line's value for `prometheus.min_pause_s`, checked the
    way `min_pause` reads it."""
    try:
        v: Optional[float] = float(str(text).strip())
    except ValueError:
        v = None
    v = _seconds(v)
    if v is None or v > DEFAULT_PAUSE_S:
        raise PaceError(f"{flag} {text!r}: give a number of seconds from 0 to "
                        f"{DEFAULT_PAUSE_S:g}")
    return int(v) if v.is_integer() else v


def check_pause(pause_s: Any, prom: Optional[Mapping[str, Any]]) -> float:
    """`pause_s`, when the owner allows it; else PaceError saying why and
    what the owner can do."""
    v = _seconds(pause_s)
    if v is None:
        raise PaceError(f"--pause {pause_s!r}: give a number of seconds, "
                        f"{DEFAULT_PAUSE_S:g} or more")
    floor = min_pause(prom)
    if v < floor:
        if floor == DEFAULT_PAUSE_S:
            raise PaceError(f"--pause {v:g} is below the default pause of {DEFAULT_PAUSE_S:g} s "
                            "between Prometheus requests. Only the owner can allow a shorter "
                            "one: `ascender cluster change draft --set-min-pause S` sets "
                            f"prometheus.{MIN_PAUSE_KEY} in cluster.yaml, with their go")
        raise PaceError(f"--pause {v:g} is below the shortest pause the owner allows, "
                        f"{floor:g} s (cluster.yaml's prometheus.{MIN_PAUSE_KEY})")
    return v


def workspace_prom(workspace: Optional[Path]) -> Optional[Mapping[str, Any]]:
    """cluster.yaml's `prometheus:` block, or None when there is no
    cluster.yaml yet (a first setup). A cluster.yaml that cannot be read
    gives None too: the default pause then holds, and the command itself
    says what is wrong with the file."""
    if workspace is None:
        return None
    path = Path(workspace).expanduser() / "cluster.yaml"
    if not path.is_file():
        return None
    import yaml
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    prom = doc.get("prometheus") if isinstance(doc, Mapping) else None
    return prom if isinstance(prom, Mapping) else None


def _requests(value: Any) -> Optional[int]:
    """A whole number from 1 to HARD_MAX_PARALLEL, or None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= HARD_MAX_PARALLEL else None


def max_parallel(prom: Optional[Mapping[str, Any]]) -> int:
    """The most requests open at once: cluster.yaml's
    `prometheus.max_parallel_requests`, or 1 when it is missing. Raises
    PaceError when it is set to anything else than 1 to HARD_MAX_PARALLEL."""
    if not isinstance(prom, Mapping) or prom.get(MAX_PARALLEL_KEY) is None:
        return 1
    raw = prom.get(MAX_PARALLEL_KEY)
    v = _requests(raw)
    if v is None:
        raise PaceError(f"cluster.yaml's prometheus.{MAX_PARALLEL_KEY} is {raw!r}: it takes a "
                        f"whole number from 1 to {HARD_MAX_PARALLEL} (the most Prometheus "
                        "requests open at once)")
    return v


def max_parallel_value(text: Any, flag: str = "--set-max-parallel") -> int:
    """The command line's value for `prometheus.max_parallel_requests`,
    checked the way `max_parallel` reads it."""
    try:
        v: Optional[int] = int(str(text).strip())
    except ValueError:
        v = None
    v = _requests(v)
    if v is None:
        raise PaceError(f"{flag} {text!r}: give a whole number from 1 to {HARD_MAX_PARALLEL}")
    return v


def open_limit(n: Any) -> int:
    """`n` requests open at once, cut to 1 to HARD_MAX_PARALLEL. Whatever a
    caller passes, a request loop never has more open than this."""
    try:
        v = int(n)
    except (TypeError, ValueError, OverflowError):
        return 1
    return max(1, min(v, HARD_MAX_PARALLEL))


def workspace_parallel(workspace: Optional[Path]) -> int:
    """The workspace's most requests open at once: 1 with no cluster.yaml,
    or one that cannot be read. Raises PaceError for a value out of range.
    `ascender.cli.pause_refusal` stops a command with `--pause` before that;
    one without it (the tick, `record so-far`) checks for itself."""
    return max_parallel(workspace_prom(workspace))


def parallel_refusal(workspace: Optional[Path]) -> Optional[str]:
    """Why the workspace's `prometheus.max_parallel_requests` is refused, or
    None."""
    try:
        workspace_parallel(workspace)
    except PaceError as exc:
        return str(exc)
    return None


def words(pause_s: float = DEFAULT_PAUSE_S, parallel: int = 1) -> str:
    """The pace in plain words, for a preview. `parallel`: the most
    requests open at once (1: one at a time)."""
    n = open_limit(parallel)
    if n == 1:
        return f"one at a time, with a pause of {pause_s:g} s between them"
    return (f"up to {n} open at once, with a pause of {pause_s:g} s between one start and "
            "the next")
