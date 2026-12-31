"""Rename the GPU-hour price key in a workspace's cost models.

The key used to be named after one GPU model (`cost.<gpu>_usd_per_gpu_hour`).
It is `cost.usd_per_gpu_hour` now: the pool's GPU type is in cluster.yaml.
Headroom still reads the old form for a while; the tick calls
`rename_in_workspace` so each cost-models/<pool>.yaml moves to the new key
once, with its value, comments and layout kept (owner's answer, 2026-12-04).

Only the key's own line changes. A file is left as it is, and said so, when
Ascender cannot tell which line to change: two old-form keys, both the old
and the new key, or YAML that does not read back the same after the change.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import yaml

from detectors.core import facts, files
from detectors.headroom.config import PRICE_KEY, PRICE_LEAF, old_price_leaves


def rename_in_text(text: str) -> tuple[str, Optional[str]]:
    """(new text, None) when the key was renamed or nothing was to do, or
    (the text unchanged, why not) when it was left as it is."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return text, None                   # headroom says so when it reads it
    old = old_price_leaves(data)
    if not old:
        return text, None
    if PRICE_LEAF in data["cost"]:
        return text, f"it has both {PRICE_KEY} and an old-form key; remove one by hand"
    if len(old) > 1:
        return text, f"it has {len(old)} old-form price keys; keep one, named {PRICE_LEAF}"
    line = re.compile(rf"^(?P<indent>[ \t]+){re.escape(old[0])}(?P<rest>[ \t]*:)", re.M)
    new_text, n = line.subn(rf"\g<indent>{PRICE_LEAF}\g<rest>", text)
    want = {**data, "cost": {(PRICE_LEAF if k == old[0] else k): v
                             for k, v in data["cost"].items()}}
    if n != 1 or yaml.safe_load(new_text) != want:
        return text, "its price line could not be found for sure; rename the key by hand"
    return new_text, None


def rename_in_workspace(ws: Path) -> list[str]:
    """Rename the key in every cost-models/*.yaml. One line per file renamed
    or left as it is; none when nothing was to do."""
    folder = Path(ws) / facts.COST_MODELS_DIR
    lines: list[str] = []
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        rel = path.relative_to(ws).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            # One cost model saved in another encoding, or a folder in a
            # file's place, must not stop the tick for every pool.
            lines.append(f"Cost model {rel}: left as it is, since it can't be read as "
                         f"UTF-8 text ({type(exc).__name__}).")
            continue
        new_text, why_not = rename_in_text(text)
        if why_not:
            lines.append(f"Cost model {rel}: left as it is, since {why_not}.")
        elif new_text != text:
            files.atomic_write_text(path, new_text)
            lines.append(f"Cost model {rel}: the GPU-hour price key is now {PRICE_KEY} "
                         "(the value is kept).")
    return lines
