"""How hard Ascender may press on Prometheus: the pause between requests.

Every command that reads Prometheus sends one request at a time, with a
pause between them (`--pause`, in seconds). The owner approves previews that
say so, so the pause is the owner's to lower, never a command line's:

- `--pause` below DEFAULT_PAUSE_S is refused, unless cluster.yaml's
  `prometheus.min_pause_s` allows it. That setting is the shortest pause the
  owner allows, from 0 up to the default. Missing means the default.
- `--pause` that is not a number of seconds (negative, NaN, infinite) is
  always refused.
- Only the owner's go changes `prometheus.min_pause_s`
  (`ascender cluster change draft --set-min-pause S`); the standing rule and
  the automatic pick-up never do.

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


def words(pause_s: float = DEFAULT_PAUSE_S) -> str:
    """The pace in plain words, for a preview."""
    return f"one at a time, with a pause of {pause_s:g} s between them"
