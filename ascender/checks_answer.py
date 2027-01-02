"""Act on the owner's answer to the checks question (ascender.checks_review,
issue #192): set which of the six new checks open findings.

Kept apart from ascender.checks_review so the tick, which asks the
question, never reaches the code that changes rules/watch-only.yaml.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger, shape, signals, unattended
from ascender.checks_review import CHECKS, ChecksError
from detectors.core import files, scope

CHANGED = "checks-changed"


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #


def picked(value: Any) -> list[str]:
    """The checks `value:` names, in CHECKS order. `none`: no check."""
    words = [w for w in re.split(r"[\s,]+", str(value or "").strip().lower()) if w]
    if not words:
        raise ChecksError("pick: write `value:` with the checks to have on, such as "
                          f"`value: slo, tiers` (any of {', '.join(CHECKS)}), or "
                          "`value: none`")
    if words == ["none"]:
        return []
    bad = [w for w in words if w not in CHECKS]
    if bad:
        raise ChecksError(f"pick: {', '.join(bad)} is not one of {', '.join(CHECKS)}")
    return [c for c in CHECKS if c in words]


def render(doc: Mapping[str, Any], day: str) -> str:
    head = [f"# Written by Ascender on {day}, from the owner's answer to the checks question.",
            "# The checks in turned_on open findings. Take one out to turn it off: its",
            "# flags are then only for watching."]
    return "\n".join(head) + "\n" + yaml.safe_dump(dict(doc), sort_keys=False)


def set_on(ws: Path, on: Sequence[str], *, who: str, source: str,
           item: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
           at: Optional[str] = None) -> dict[str, Any]:
    """Make `turned_on:` exactly `on`, keeping the file's other entries.
    {changed, before, after, backup, shape_written, event}."""
    unattended.refuse_if_set("changing rules/watch-only.yaml", environ)
    if source not in ledger.HUMAN_SOURCES:
        raise ChecksError(f"source {source!r} is not one of {ledger.HUMAN_SOURCES}")
    who = str(who or "").strip()
    if not who or who.lower() in ledger.NOT_A_PERSON or who.startswith("<"):
        raise ChecksError("say who chose (the person's name)")
    ws = Path(ws)
    bad = [c for c in on if c not in CHECKS]
    if bad:
        raise ChecksError(f"{', '.join(bad)} is not one of {', '.join(CHECKS)}")
    after = [c for c in CHECKS if c in on]
    p = ws / signals.WATCH_ONLY
    had = p.is_file()
    data = p.read_bytes() if had else b""
    doc = (yaml.safe_load(data.decode("utf-8")) or {}) if had else {}
    if not isinstance(doc, dict):
        raise ChecksError(f"{signals.WATCH_ONLY} is not a mapping; fix it by hand first")
    try:
        before = [c for c in CHECKS if c in signals.load_turned_on(ws)]
    except signals.SignalError as exc:
        raise ChecksError(f"{exc}; fix it by hand first") from None
    sp = ws / shape.CONFIG
    shape_needed = "shape" in after and not sp.exists()
    if before == after and not shape_needed:
        return {"changed": False, "before": before, "after": after, "backup": None,
                "shape_written": False, "event": None}
    at = at or ledger.now_text()
    day = at[:10]
    doc["turned_on"] = after
    text = render(doc, day)
    # It must load with the readers the daily run uses before it is written.
    from ascender.bootstrap import files as bfiles
    loads = {bfiles.WATCH_ONLY: text}
    shape_text = bfiles.render_shape(day) if shape_needed else None
    if shape_text is not None:
        loads[shape.CONFIG] = shape_text
    try:
        bfiles.check_loads(loads)
    except bfiles.FilesError as exc:
        raise ChecksError(str(exc)) from None
    backup = None
    if had and before != after:
        b = p.with_name(f"watch-only.yaml.bak-{day}")
        if b.exists() and b.read_bytes() != data:
            b = p.with_name(f"watch-only.yaml.bak-{day}-{bfiles._sha(data)[:8]}")
        if not b.exists():
            files.atomic_write_bytes(b, data)
        backup = b.relative_to(ws).as_posix()
    from ascender import owner_files
    stamps = []
    if before != after:
        files.atomic_write_text(p, text)
        stamps.append(owner_files.stamp(ws, p, data if had else None))
    if shape_text is not None:
        files.atomic_write_text(sp, shape_text)
        stamps.append(owner_files.stamp(ws, sp, None))
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    detail = {"before": before, "after": after, "turned_on": [c for c in after
                                                              if c not in before],
              "turned_off": [c for c in before if c not in after], "item": item,
              "backup": backup, "shape_written": shape_text is not None,
              owner_files.KEY: stamps}
    ev = ledger.make(CHANGED, who=who, source=source, cluster_id=cid, pool_id=ledger.CLUSTER,
                     at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"changed": True, "before": before, "after": after, "backup": backup,
            "shape_written": shape_text is not None, "event": ev["event_id"]}


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
           environ: Optional[Mapping[str, str]] = None) -> str:
    """The owner's answer to the checks question."""
    choice = ans["choice"]
    if choice == "keep":
        return "recorded: each check stays as it is"
    on = list(CHECKS) if choice == "all-on" else picked(ans.get("value"))
    res = set_on(ws, on, who=str(ans.get("who") or ""), source=src,
                 item=str(item.get("item_id")), environ=environ)
    if not res["changed"]:
        return f"nothing to change: on already: {', '.join(res['after']) or 'none'}"
    parts = [f"on now: {', '.join(res['after']) or 'none'}"]
    off = [c for c in CHECKS if c not in res["after"]]
    if off:
        parts.append(f"only watching: {', '.join(off)}")
    if res["shape_written"]:
        parts.append("shape.yaml written with the default bands")
    if res["backup"]:
        parts.append(f"the old file is kept as {res['backup']}")
    return "; ".join(parts)
