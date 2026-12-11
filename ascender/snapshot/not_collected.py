"""The not-collected list: one per snapshot, every missing part with a reason.

Missing is never zero. A part that is not in the snapshot is listed here,
with why, so a reader can tell "not there" from "there and empty".

Each entry: {"what": ..., "why": ..., "pool": <pool id or "_cluster">}.
The recorder already writes entries of its own into not_collected.json (a
reused question list). They are kept as they are, given pool "_cluster".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from detectors.core import files

CLUSTER = "_cluster"
FILE = "not_collected.json"

# Reasons, written the same way everywhere.
BEFORE_PHASE2 = "recorded before Phase 2"
CAPTURED_LATE = "captured late"
NO_GO = "no go yet for the first kubectl read"
FORBIDDEN = "Forbidden"
TRACES_WHY = "not collected for now (plan Phase 2)"
BACKFILL_ONLY = "back-fill only: raw data was recorded, replies were not"

#: Resource types the cluster forbids us to read. They always appear.
ALWAYS_FORBIDDEN = ("inferencepools", "inferenceobjectives")

#: The parts of a snapshot, and the path that holds each. A part is there
#: when its path exists and is not empty.
PARTS = {
    "replies": "replies/replies.jsonl",
    "series": "series",
    "config-used": "config-used",
    "cluster-config": "cluster-config",
    "logs": "logs",
    "versions": "versions.json",
}


def entry(what: str, why: str, pool: str = CLUSTER) -> dict[str, str]:
    if not what or not why:
        raise ValueError("a not-collected entry needs both what and why")
    return {"what": what, "why": why, "pool": pool}


def part_present(folder: Path, part: str) -> bool:
    p = folder / PARTS[part]
    if p.is_file():
        return p.stat().st_size > 0
    if p.is_dir():
        return any(x.is_file() for x in p.rglob("*") if not x.name.startswith("."))
    return False


def build(folder: Path, *, pools: Iterable[str], reasons: Mapping[str, str],
          forbidden: Optional[Mapping[str, str]] = None,
          extra: Iterable[Mapping[str, str]] = (),
          manifest_items: Iterable[Mapping[str, str]] = ()) -> list[dict[str, str]]:
    """The full list for one snapshot folder.

    `reasons`: part -> why, for each part that may be missing (the caller
    knows why: before Phase 2, captured late, no go). A missing part with
    no reason given gets "not found in the snapshot".
    `forbidden`: resource type -> the reply (default: "Forbidden" for each
    of ALWAYS_FORBIDDEN).
    `manifest_items`: the recorder manifest's own not_collected items
    (questions that failed, the retention probe).
    `extra`: anything else (a log that could not be read, a version not
    found), as entries.
    """
    out: list[dict[str, str]] = []
    out += recorder_entries_only(folder)
    for m in manifest_items:
        out.append(entry(str(m["what"]), str(m["why"])))
    listed = {e["what"] for e in out}
    for part in PARTS:
        if not part_present(folder, part) and part not in listed:
            out.append(entry(part, reasons.get(part, "not found in the snapshot")))
    if not (folder / "state-after").is_dir():
        for pid in pools:
            out.append(entry("state-after", reasons.get("state-after", "not found in the snapshot"),
                             pid))
    else:
        for pid in pools:
            if not (folder / "state-after" / pid).is_dir():
                out.append(entry("state-after", reasons.get("state-after",
                                                            "not found in the snapshot"), pid))
    forb = dict(forbidden) if forbidden is not None else {t: FORBIDDEN for t in ALWAYS_FORBIDDEN}
    for t in ALWAYS_FORBIDDEN:
        forb.setdefault(t, FORBIDDEN)
    for t in sorted(forb):
        out.append(entry(f"cluster-config:{t}", forb[t]))
    out.append(entry("traces", TRACES_WHY))
    for e in extra:
        out.append(entry(str(e["what"]), str(e["why"]), str(e.get("pool") or CLUSTER)))
    return _dedupe(out)


def recorder_entries_only(folder: Path) -> list[dict[str, str]]:
    """Only the recorder's own entries from not_collected.json (it writes
    them without a "pool" key, as a plain list). Ours are rebuilt each time.
    The recorder's notes that keep a day due (a reused list, a pool left
    out: lists.is_recorder_note) are kept even once a record of ours has
    given them a pool, so a second record of the day never drops one."""
    from ascender.recorder.lists import is_recorder_note
    p = folder / FILE
    if not p.is_file():
        return []
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(doc, list):    # never read as "nothing missing", never overwritten
        raise ValueError(f"{p} is not a list of entries; fix it by hand")
    return [entry(str(e["what"]), str(e["why"])) for e in doc if isinstance(e, Mapping)
            and e.get("what") and e.get("why")
            and ("pool" not in e or is_recorder_note(str(e["what"])))]


def _dedupe(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen, out = set(), []
    for e in items:
        k = (e["what"], e["why"], e["pool"])
        if k not in seen:
            seen.add(k)
            out.append(e)
    return out


def write(folder: Path, items: list[dict[str, str]]) -> Path:
    """not_collected.json as a plain list. The recorder reads it as a list of
    {what, why} too (lists.list_was_reused), so the format stays a list."""
    return files.atomic_write_text(folder / FILE, json.dumps(items, indent=1, sort_keys=True)
                                   + "\n")
