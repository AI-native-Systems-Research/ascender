"""snapshot.json: the full manifest of one snapshot (plan Phase 2).

    {"schema": "snapshot/1",
     "snap_id", "cluster_id", "kind": "daily" | "wrapped",
     "moment":   the one moment every question asks about,
     "captured": {"metrics_from", "metrics_to", "cluster_config_at", "late"},
     "prometheus_version",
     "pools": [{"pool_id", "namespace", "variables": {...}, "state_after": {...}}],
     "code":   the Ascender code that made it (commit, digests),
     "parts":  part -> "present" | "not collected",
     "not_collected": [...]   the same list as not_collected.json,
     "inferred": [...]        values worked out, not declared; each "inferred": true,
     "verdict":  the verdict of record (outputs under verdict/), or why not yet,
     "files":  relpath -> sha256 for every file but snapshot.json itself,
     "token_scan": every one of those files checked for known token shapes}

It is built from what is in the folder. Building it twice from the same
folder gives the same file, except "built_at". The recorder's manifest.json
stays beside it, unchanged: snapshot.json points at it and fingerprints it.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ascender.snapshot import code, not_collected as nc
from detectors.core import files, scope, timing

SCHEMA = "snapshot/1"
FILE = "snapshot.json"
KINDS = ("daily", "wrapped")
STATE_AFTER = "state-after"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _skip(rel: Path) -> bool:
    return any(part.startswith(".") for part in rel.parts) or rel.name.endswith("-shm")


def fingerprints(folder: Path) -> dict[str, str]:
    """relpath -> sha256 for every file in the snapshot but snapshot.json.
    Temp files (names starting with ".") and SQLite's -shm files are left out."""
    out = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.is_file() and rel.as_posix() != FILE and not _skip(rel):
            out[rel.as_posix()] = sha256(p)
    return out


def recorder_manifest(folder: Path) -> dict[str, Any]:
    p = folder / "manifest.json"
    if not p.is_file():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def read(folder: Path) -> Optional[dict[str, Any]]:
    p = Path(folder) / FILE
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Per pool: the variables used, and the detector state after the verdict run
# --------------------------------------------------------------------------- #


def pool_variables(cluster: scope.Cluster, folder: Path, moment: str) -> dict[str, Any]:
    """pool id -> the variables the detectors use from this snapshot: the
    pool's scope worked out from cluster.yaml and the day's saved traffic
    replies, offline. A pool with no saved replies: "not collected".
    The day's provisional pools (issue 177 step 2) follow the declared
    ones; their variables say `provisional_pool`."""
    from ascender import detect, provisional   # the runner's own offline checks
    if not (folder / "replies" / "replies.jsonl").is_file():
        return {p: {"not_collected": "no saved replies"} for p in cluster.pool_ids()}
    rm = timing.fixed_moment(at=moment)
    checks = detect.cluster_checks(cluster, rm=rm, snapshot=folder)
    prov = provisional.pools_of(checks["traffic"])
    every = provisional.with_provisional(cluster, checks["traffic"])
    out: dict[str, Any] = {}
    for pid in every.watched_pool_ids():
        block = checks["traffic"]["pools"].get(pid) if pid not in prov else prov[pid]
        try:
            ps = scope.pool_scope(every, pid, traffic=block)
        except scope.ScopeError as exc:
            out[pid] = {"not_collected": f"{type(exc).__name__}: {exc}"}
            continue
        doc = ps.as_dict()
        doc["traffic_status"] = (block or {}).get("status")
        doc["from"] = ("the snapshot's traffic replies and endpoint lists (provisional pool)"
                       if pid in prov else "cluster.yaml and the snapshot's traffic replies")
        out[pid] = doc
    return out


def copy_state_after(folder: Path, state_root: Path, pool_id: str,
                     tools: Iterable[str] = code.TOOLS) -> dict[str, Any]:
    """Copy tool-state/<pool>/<tool> to state-after/<pool>/<tool> (built
    beside, then swapped in). Returns tool -> {"path", "digest"} or
    {"not_collected": why}."""
    out: dict[str, Any] = {}
    for tool in tools:
        src = state_root / pool_id / tool
        dst = folder / STATE_AFTER / pool_id / tool
        if not src.is_dir():
            out[tool] = {"not_collected": f"no state at {src}"}
            continue
        staging = dst.parent / f".{tool}.staging"
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(src, staging, ignore=shutil.ignore_patterns("*-shm", ".*"))
        if dst.exists():
            old = dst.parent / f".{tool}.old"
            if old.exists():
                shutil.rmtree(old)
            dst.rename(old)
            staging.rename(dst)
            shutil.rmtree(old)
        else:
            staging.rename(dst)
        out[tool] = {"path": f"{STATE_AFTER}/{pool_id}/{tool}", "digest": tree_digest(dst)}
    return out


def tree_digest(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.is_file() and not _skip(rel):
            h.update(rel.as_posix().encode() + b"\0" + bytes.fromhex(sha256(p)))
    return h.hexdigest()


def state_after(folder: Path, pool_id: str, tools: Iterable[str] = code.TOOLS) -> dict[str, Any]:
    """What state-after/<pool> holds now (no copying)."""
    out: dict[str, Any] = {}
    for tool in tools:
        d = folder / STATE_AFTER / pool_id / tool
        out[tool] = ({"path": f"{STATE_AFTER}/{pool_id}/{tool}", "digest": tree_digest(d)}
                     if d.is_dir() else {"not_collected": "no state-after copy"})
    return out


# --------------------------------------------------------------------------- #
# Token scan
# --------------------------------------------------------------------------- #


def token_scan(folder: Path) -> dict[str, Any]:
    """Every file in the snapshot (.gz unzipped) checked for known token
    shapes (ascender.collect.redact.TOKEN_PATTERNS). Stored in
    snapshot.json, tied to the files' fingerprints there."""
    from ascender.collect import redact
    hits, n = [], 0
    for p in sorted(Path(folder).rglob("*")):
        rel = p.relative_to(folder)
        if not p.is_file() or rel.as_posix() == FILE or _skip(rel):
            continue
        n += 1
        found = redact.find_tokens_in_file(p)
        if found:
            hits.append({"file": rel.as_posix(), "patterns": sorted(set(found))})
    patterns = hashlib.sha256("\n".join(x.pattern for x in redact.TOKEN_PATTERNS)
                              .encode()).hexdigest()
    return {"files": n, "hits": hits, "patterns_digest": patterns}


# --------------------------------------------------------------------------- #
# The record
# --------------------------------------------------------------------------- #


def build(folder: Path, cluster: scope.Cluster, *, kind: str,
          reasons: Mapping[str, str],
          forbidden: Optional[Mapping[str, str]] = None,
          extra_not_collected: Iterable[Mapping[str, str]] = (),
          inferred: Iterable[Mapping[str, Any]] = (),
          cluster_config_at: Optional[str] = None, late: bool = False,
          code_root: Path = code.REPO_ROOT,
          verdict: Optional[Mapping[str, Any]] = None,
          built_at: Optional[str] = None) -> dict[str, Any]:
    """The snapshot record for one folder. Writes nothing."""
    if kind not in KINDS:
        raise ValueError(f"snapshot kind must be one of {KINDS}, not {kind!r}")
    folder = Path(folder)
    rec = recorder_manifest(folder)
    snap_id = str(rec.get("snap_id") or folder.name)
    if rec.get("cluster_id") and rec["cluster_id"] != cluster.cluster_id:
        raise ValueError(f"{folder}: the recorder's manifest is for cluster "
                         f"{rec['cluster_id']}, not {cluster.cluster_id}")
    moment = str(rec.get("moment") or timing.moment_for_day(snap_id))
    variables = pool_variables(cluster, folder, moment)
    pools = []
    for pid in cluster.pool_ids():
        pools.append({"pool_id": pid, "namespace": cluster.pool(pid).namespace,
                      "variables": variables.get(pid),
                      "state_before": (verdict or {}).get("state_before"),
                      "state_after": state_after(folder, pid)})
    from ascender.provisional import TOOLS as prov_tools
    provisional = [{"pool_id": pid, "namespace": v.get("namespace"), "variables": v,
                    "state_after": state_after(folder, pid, prov_tools)}
                   for pid, v in variables.items()
                   if isinstance(v, dict) and v.get("provisional_pool")]
    items = nc.build(folder, pools=cluster.pool_ids(), reasons=reasons, forbidden=forbidden,
                     extra=extra_not_collected, manifest_items=rec.get("not_collected") or [])
    inferred_list = [dict(x, inferred=True) for x in inferred]
    parts = {p: ("present" if nc.part_present(folder, p) else "not collected") for p in nc.PARTS}
    parts[STATE_AFTER] = ("present" if all((folder / STATE_AFTER / p).is_dir()
                                           for p in cluster.pool_ids()) else "not collected")
    return {
        "schema": SCHEMA,
        "snap_id": snap_id,
        "cluster_id": cluster.cluster_id,
        "kind": kind,
        "moment": moment,
        "captured": {"metrics_from": rec.get("captured_from"),
                     "metrics_to": rec.get("captured_to"),
                     "cluster_config_at": cluster_config_at,
                     "late": bool(late)},
        "prometheus_version": rec.get("prometheus_version"),
        "partial_7d": rec.get("partial_7d"),
        "pools": pools,
        **({"provisional_pools": provisional} if provisional else {}),
        "code": code.code_versions(code_root),
        "parts": parts,
        "not_collected": items,
        "inferred": inferred_list,
        "verdict": ({k: verdict[k] for k in ("summary", "outcomes", "state_before", "ran_at",
                                             "code") if k in verdict}
                    if verdict else {"not_collected": "the verdict run has not run on it yet"}),
        "built_at": built_at or timing.format_rfc3339(timing.utc_now()),
        "files": {},       # filled in by write(), after not_collected.json is written
    }


def write(folder: Path, doc: dict[str, Any]) -> Path:
    """Write not_collected.json, then snapshot.json with every file's
    fingerprint (not_collected.json's included). Both temp-then-rename."""
    folder = Path(folder)
    old_nc = folder / nc.FILE
    want_nc = json.dumps(doc["not_collected"], indent=1, sort_keys=True) + "\n"
    if not old_nc.is_file() or old_nc.read_text(encoding="utf-8") != want_nc:
        nc.write(folder, doc["not_collected"])
    doc = dict(doc, files=fingerprints(folder), token_scan=token_scan(folder))
    old = read(folder)
    if old is not None and _same(old, doc):
        return folder / FILE          # nothing moved: leave the file as it is
    return files.atomic_write_json(folder / FILE, doc, sort_keys=True)


def refresh_files(folder: Path) -> Optional[Path]:
    """Bring snapshot.json's file list and token scan up to date after a file
    was added beside the verdict (Phase 3: verdict/goals.json). Nothing else
    in the record changes. No snapshot.json: nothing to do (None)."""
    folder = Path(folder)
    old = read(folder)
    if old is None:
        return None
    doc = dict(old, files=fingerprints(folder), token_scan=token_scan(folder))
    if _same(old, doc):
        return folder / FILE
    return files.atomic_write_json(folder / FILE, doc, sort_keys=True)


def write_verdict(path: Path, doc: Mapping[str, Any]) -> Path:
    """One day check's file under verdict/ (goals.json, shape.json, ...),
    then snapshot.json's file list. The JSON refuses NaN. Unchanged content
    leaves the file as it is, so its time and fingerprint do not move."""
    path = Path(path)
    text = json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n"
    if not (path.is_file() and path.read_text(encoding="utf-8") == text):
        files.atomic_write_text(path, text)
    refresh_files(path.parents[1])
    return path


def _same(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Equal apart from when they were built."""
    strip = lambda d: {k: v for k, v in d.items() if k != "built_at"}  # noqa: E731
    return json.loads(json.dumps(strip(a), sort_keys=True)) == \
        json.loads(json.dumps(strip(b), sort_keys=True))


def verify(folder: Path) -> list[str]:
    """Differences between the files now and the fingerprints in snapshot.json:
    changed, missing, or new files. Empty when nothing moved."""
    doc = read(folder)
    if doc is None:
        return [f"{folder / FILE} not found"]
    now = fingerprints(Path(folder))
    was = doc.get("files") or {}
    out = [f"changed: {k}" for k in sorted(was) if k in now and now[k] != was[k]]
    out += [f"missing: {k}" for k in sorted(was) if k not in now]
    out += [f"new: {k}" for k in sorted(now) if k not in was]
    return out
