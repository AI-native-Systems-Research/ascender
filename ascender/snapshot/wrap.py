"""Wrap the Phase 0 recordings as snapshots (plan Phase 2; owner's pick, Nov 21).

Each day folder the recorder made before Phase 2 gets two new files,
`snapshot.json` and `not_collected.json`. No file that is already there is
changed, moved or removed: the wrap checks every old file's fingerprint
before and after, and refuses a day whose not_collected.json is already
there (it would have to rewrite it).

Their cluster config, logs and versions are "not collected: recorded
before Phase 2". A day with raw data but no replies (Nov 6-12, back-fill
only) says so. Running it twice changes nothing.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Optional

from ascender.snapshot import manifest, not_collected as nc
from detectors.core import scope

DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class WrapError(RuntimeError):
    pass


def reasons_for(folder: Path) -> dict[str, str]:
    r = {part: nc.BEFORE_PHASE2 for part in ("cluster-config", "logs", "versions", "config-used")}
    r["replies"] = nc.BACKFILL_ONLY
    r["series"] = "not found in the snapshot"
    r["state-after"] = "the verdict run has not run on this snapshot yet"
    return r


def day_folders(snapshots: Path) -> list[Path]:
    return sorted(p for p in snapshots.iterdir() if p.is_dir() and DAY.match(p.name))


def wrap_day(folder: Path, cluster: scope.Cluster) -> dict[str, Any]:
    """Wrap one folder. Returns {"day", "status": "wrapped" | "unchanged", "new": [...]}."""
    folder = Path(folder)
    if not (folder / "manifest.json").is_file():
        raise WrapError(f"{folder}: no manifest.json; not a recorder snapshot")
    existing = manifest.read(folder)
    if existing is not None and existing.get("kind") != "wrapped":
        raise WrapError(f"{folder}: already a {existing.get('kind')} snapshot; not wrapping it")
    ours = {manifest.FILE, nc.FILE} if existing is not None else set()
    if existing is None and (folder / nc.FILE).exists():
        raise WrapError(f"{folder}: not_collected.json is already there; wrapping would "
                        "change it. Not wrapping this day.")
    def is_ours(k: str) -> bool:      # written by the wrap, or by a later verdict run
        return k in ours or k.startswith((manifest.STATE_AFTER + "/", "verdict/"))
    before = {k: v for k, v in manifest.fingerprints(folder).items() if not is_ours(k)}
    from ascender.snapshot import verdict as vd
    doc = manifest.build(folder, cluster, kind="wrapped", reasons=reasons_for(folder),
                         verdict=vd.verdict_for(folder.parents[1], folder.name))
    old_text = (folder / manifest.FILE).read_text(encoding="utf-8") \
        if (folder / manifest.FILE).is_file() else None
    manifest.write(folder, doc)
    after = manifest.fingerprints(folder)
    moved = [k for k, v in before.items() if after.get(k) != v]
    if moved:
        raise WrapError(f"{folder}: the wrap changed old files: {moved}")
    new = sorted(set(after) - set(before))
    if not new or [k for k in new if k not in (manifest.FILE, nc.FILE) and not is_ours(k)]:
        raise WrapError(f"{folder}: unexpected new files {new}")
    status = "unchanged" if old_text == (folder / manifest.FILE).read_text(encoding="utf-8") \
        else "wrapped"
    return {"day": folder.name, "status": status, "new": new}


def wrap_all(workspace: Path, *, cluster: Optional[scope.Cluster] = None,
             out: Callable[[str], None] = print) -> list[dict[str, Any]]:
    workspace = Path(workspace)
    cluster = cluster or scope.load_cluster(workspace / "cluster.yaml")
    results = []
    for folder in day_folders(workspace / "snapshots"):
        doc = manifest.read(folder)
        if doc is not None and doc.get("kind") != "wrapped":
            continue          # a Phase 2 snapshot: nothing to wrap
        r = wrap_day(folder, cluster)
        results.append(r)
        out(f"{r['day']}: {r['status']}")
    return results
