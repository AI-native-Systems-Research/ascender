"""The waste check: each pool's waste, as one day's headroom tool found it
(#406, phase 3: #491).

Waste is its own class of goal, beside the service goals in `goals:`. A
pool takes part when its `waste` key in objective.yaml is "on"
(`waste_key.waste`). Its goal ID is `waste`. It has no target:
the result is `measured`, never met or missed, and it never goes into
`verdict/goals.json`, so no reader of the `goals:` list sees it.

For each pool the day's `verdict/waste.json` holds one of:

    measured    the waste key is on and the headroom tool wrote its output
                that day. Each entry that counts waste is listed with its
                figures, each in its own unit. They are never added into
                one number
    not known   the waste key is on, but the headroom tool has no output
                for the pool that day. The reason is given
    (no row)    the waste key is off, or nobody decided yet. `why` says which

Some entries have no figure because they were not measured: the tool held
them back, can't see them (a blind spot), or skipped them, or a question it
asked had no saved reply. Each is listed, and `value_text` names them, so a
reader never takes one for "no waste".

A day the tool marks its own data as not trusted (`run.data_trust` degraded
or untrusted: telemetry scraping was broken, which gives low or zero
figures that look like good news) keeps that mark and its reason, and
`value_text` says so. Such a day never says "no waste found".

Like the goal check, it reads only the snapshot and objective.yaml, and a
day that has a result keeps it unless asked (`ascender goals --redo`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import waste_key
from detectors.core import scope

SCHEMA = "waste/1"
FILE = "waste.json"
#: The goal ID of a pool's waste, as a finding names it.
GOAL_ID = waste_key.WASTE
MEASURED, NOT_KNOWN = "measured", "not known"
WHAT = "Waste: capacity the pool spends on nothing (the headroom tool's figures)"


def _entries(doc: Mapping[str, Any]) -> dict[str, Any]:
    """One headroom output's entries with their figures (`entries`), and what
    it did not measure: entries held back, blind spots, entries skipped, and
    what else had no saved reply (a skipped entry already says so itself)."""
    found, held, blind, skipped = [], [], [], []
    for e in doc.get("entries") or []:
        if not isinstance(e, Mapping) or not e.get("entry_id"):
            continue
        figures = {}
        for unit, rec in sorted((e.get("recoverable") or {}).items()):
            if isinstance(rec, Mapping) and isinstance(rec.get("value"), (int, float)) \
                    and not isinstance(rec.get("value"), bool):
                figures[str(unit)] = {"value": float(rec["value"]), "tier": rec.get("tier")}
        found.append({"entry_id": str(e["entry_id"]), "title": e.get("title"),
                      "figures": figures})
    for e in doc.get("suppressed") or []:
        if isinstance(e, Mapping) and e.get("entry_id"):
            held.append({"entry_id": str(e["entry_id"]),
                         "why": e.get("suppressed_reason") or "no reason given"})
    for e in doc.get("dark") or []:
        if isinstance(e, Mapping) and e.get("entry_id"):
            blind.append(str(e["entry_id"]))
    for e in doc.get("skipped") or []:
        if isinstance(e, Mapping) and e.get("entry_id"):
            skipped.append({"entry_id": str(e["entry_id"]),
                            "why": e.get("reason") or "no reason given"})
    ids = {s["entry_id"] for s in skipped}
    no_reply = {str(m.get("needed_by") or m.get("label") or "a question")
                for m in doc.get("replies_not_recorded") or [] if isinstance(m, Mapping)}
    out: dict[str, Any] = {"entries": found, "held_back": held, "not_seen": blind,
                           "skipped": skipped, "no_reply": sorted(no_reply - ids)}
    run = doc.get("run") if isinstance(doc.get("run"), Mapping) else {}
    trust = run.get("data_trust")
    if isinstance(trust, str) and trust and trust != "ok":
        out["data_trust"] = trust
        out["data_trust_why"] = run.get("data_trust_reason") or "no reason given"
    return out


def value_text(got: Mapping[str, Any]) -> str:
    """Each entry's figures in their own units, never added up, then the
    names of what was not measured. "no waste found" only when there is
    nothing of either kind."""
    from ascender import goals
    parts = []
    for e in got["entries"]:
        figs = e.get("figures") or {}
        if figs:
            parts.append(f"{e['entry_id']} " + ", ".join(
                goals._fmt(f["value"], unit) for unit, f in figs.items()))
        else:
            parts.append(f"{e['entry_id']} (no figure)")
    gaps = [f"{label}: {', '.join(names)}" for label, names in (
        ("held back", [h["entry_id"] for h in got["held_back"]]),
        ("can't be seen", got["not_seen"]),
        ("skipped", [s["entry_id"] for s in got["skipped"]]),
        ("no saved reply for", got["no_reply"])) if names]
    if got.get("data_trust"):
        gaps.append(f"the tool's data was {got['data_trust']} that day")
    if gaps and not parts:
        parts = ["no figure, and not everything was measured"]
    return "; ".join(parts + gaps) or "no waste found"


def _pool_row(state: Optional[str], view: Any) -> dict[str, Any]:
    if state != waste_key.WASTE_ON:
        return {"waste": state, "why": "waste is off for this pool" if state else
                "objective.yaml has no waste key for this pool (nobody decided yet)"}
    row: dict[str, Any] = {"waste": state, "id": GOAL_ID, "what": WHAT,
                           "file": view.headroom_file if view is not None else None}
    doc = view.headroom if view is not None else None
    if not isinstance(doc, Mapping):
        return dict(row, result=NOT_KNOWN,
                    why="the headroom tool has no output for this pool that day")
    got = _entries(doc)
    return dict(row, result=MEASURED, **got, value_text=value_text(got))


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None
              ) -> dict[str, Any]:
    """One day's waste, for every pool of the cluster."""
    from ascender import goals
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    doc_obj, digest = goals.objective_doc(ws)
    pools_obj = (doc_obj or {}).get("pools") if isinstance(doc_obj, Mapping) else None
    views = goals.pool_views(ws, snap_id, cluster)
    out: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "objective": {"file": "objective.yaml", "sha256": digest},
                           "pools": {}}
    for pool in cluster.pools:
        pdoc = (pools_obj or {}).get(pool.id) if isinstance(pools_obj, Mapping) else None
        w = waste_key.waste(pdoc)
        out["pools"][pool.id] = _pool_row((w or {}).get("state"), views.get(pool.id))
    return out


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = path_for(workspace, snap_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/waste.json, then the snapshot's file list. Unchanged content
    leaves both as they are."""
    from ascender.snapshot import manifest
    return manifest.write_verdict(path_for(workspace, str(doc["snapshot_id"])), doc)


def run(workspace: Path, snap_id: str, *, redo: bool = False,
        cluster: Optional[scope.Cluster] = None) -> tuple[dict[str, Any], bool]:
    """(the day's waste, whether it was checked now). A day with a result
    keeps it unless `redo`."""
    old = read(workspace, snap_id)
    if old is not None and not redo:
        return old, False
    doc = check_day(workspace, snap_id, cluster=cluster)
    write(workspace, doc)
    return doc, True


def row(workspace: Path, snap_id: str, pool_id: Any
        ) -> tuple[Optional[dict[str, Any]], Path, Optional[str]]:
    """(the pool's waste as a goal row, the file, why not). The row has the
    shape of a goals.json row (id, what, target, result, value_text, why),
    so a reader of a finding's goal can show it the same way: `target` is
    None and `result` is "measured" or "not known"."""
    p = path_for(workspace, snap_id)
    try:
        doc = read(workspace, snap_id)
    except (OSError, ValueError) as exc:
        return None, p, f"{FILE} can't be read: {exc}"
    if doc is None:
        return None, p, f"the day has no {FILE}"
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    r = pools.get(str(pool_id)) if isinstance(pools, Mapping) else None
    if not isinstance(r, Mapping):
        return None, p, f"{FILE} has no row for pool {pool_id}"
    if r.get("result") not in (MEASURED, NOT_KNOWN):
        return None, p, str(r.get("why") or f"waste is not on for pool {pool_id}")
    return ({"id": GOAL_ID, "what": r.get("what"), "metric": None, "target": None,
             "priority": None, "result": r["result"], "value": None,
             "value_text": r.get("value_text"), "why": r.get("why")}, p, None)


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    for pid, p in (doc.get("pools") or {}).items():
        if p.get("result") == MEASURED:
            out.append(f"{pid} waste: measured ({p.get('value_text')})")
            out += [f"{pid} waste   held back: {h['entry_id']} ({h['why']})"
                    for h in p.get("held_back") or []]
            out += [f"{pid} waste   skipped: {s['entry_id']} ({s['why']})"
                    for s in p.get("skipped") or []]
            if p.get("data_trust"):
                out.append(f"{pid} waste   data {p['data_trust']}: {p.get('data_trust_why')}")
        elif p.get("result") == NOT_KNOWN:
            out.append(f"{pid} waste: not known ({p.get('why')})")
    return out
