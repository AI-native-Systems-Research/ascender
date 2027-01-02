"""A new active EPP for a pool, confirmed by the owner (plan Phase 5, C4, C5).

    ascender pool confirm-epp --pool P --epp NAME --since DAY --who W

This is the owner's choice, so it refuses in an unattended session and
says who made it. It does three things, each safe to run twice:

1. **cluster.yaml.** The EPP becomes the pool's `active` EPP with
   `since: DAY`. The pool's other active EPPs become `spare` (or `retired`
   with `--old-role retired`); on a pool that declares several
   InferencePools (prefill and decode routers), only the active EPP of the
   new EPP's own InferencePool does, read from that day's verdict, and the
   command refuses when it can't tell. An EPP not in cluster.yaml yet is added. The
   file is edited line by line, so its comments stay; the new text is
   checked as a cluster.yaml before it is written. If the `epps:` list is
   not one `{...}` line per EPP, nothing is written and the command prints
   the edit to make by hand.
2. **The day is marked mixed** for that pool, in `mixed-days.json` beside
   cluster.yaml: on the day a pool moves to a new EPP, its data may mix
   the old EPP and the new one.
3. **An event** in the workspace's `events.jsonl` (kind `epp-confirmed`).

In a pool with `epp_mode: active-active` (its routers serve together), the
EPP is added or kept as active and nothing is demoted; `--old-role` is
refused there, and the day is not marked mixed. In `one` and `failover`
pools it works as above.

Before writing, it reads that day's verdict, if there is one: an EPP that
reports another declared pool is refused. An EPP that day's data does not
show is allowed, and the event says it was not seen.

`mixed_days()` gives every mixed day of a pool: the ones marked here, and
the days the traffic check itself found the pool's traffic split.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import ledger, owner_files, unattended
from detectors.core import files, scope

MIXED_FILE = "mixed-days.json"
MIXED_SCHEMA = "mixed-days/1"
OLD_ROLES = ("spare", "retired")
_FLOW = re.compile(r"^(\s*)-\s*(\{.*\})\s*(#.*)?$")


class RolloutError(ValueError):
    pass


def _day(text: str) -> str:
    try:
        return date.fromisoformat(str(text)).isoformat()
    except ValueError as exc:
        raise RolloutError(f"--since must be a day, YYYY-MM-DD, not {text!r}") from exc


def _seen(ws: Path, day: str, pool_id: str, epp: str, namespace: str) -> dict[str, Any]:
    """What the day's verdict says about this EPP."""
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    if not p.is_file():
        return {"checked": False, "why": f"no verdict of record for {day}"}
    s = json.loads(p.read_text(encoding="utf-8"))
    rows = (((s.get("cluster_checks") or {}).get("traffic") or {}).get("cluster") or {}) \
        .get("epps") or []
    for r in rows:
        if r.get("namespace") == namespace and r.get("name") == epp:
            return {"checked": True, "seen": True, "pool": r.get("pool"),
                    "inference_pools": r.get("inference_pools"), "traffic": r.get("traffic")}
    return {"checked": True, "seen": False,
            "why": f"{epp} is not among the EPPs the traffic check saw on {day}"}


def _render(entry: Mapping[str, Any]) -> str:
    order = ["name", "pool", "role", "since"] + [k for k in entry if k not in
                                                 ("name", "pool", "role", "since")]
    parts = []
    for k in order:
        if k not in entry:
            continue
        v = entry[k]
        text = "null" if v is None else yaml.safe_dump(v, default_flow_style=True).strip()
        if text.endswith("\n..."):
            text = text[:-4].strip()
        parts.append(f"{k}: {text}")
    return "{" + ", ".join(parts) + "}"


def plan_edit(text: str, *, pool_id: str, epp: str, since: str, old_role: str,
              keep: frozenset = frozenset(),
              match: Optional[Mapping[str, str]] = None) -> tuple[str, list[str]]:
    """(new cluster.yaml text, what changed). Raises RolloutError when the
    epps list can't be edited line by line. The pool's active EPPs named in
    `keep` stay active (another InferencePool's router)."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, l in enumerate(lines) if re.match(r"^epps:\s*(#.*)?$", l)), None)
    if start is None:
        raise RolloutError("cluster.yaml has no `epps:` list at the top level")
    entries: list[tuple[int, dict[str, Any], str]] = []
    last = start
    for i in range(start + 1, len(lines)):
        l = lines[i]
        if not l.strip() or l.lstrip().startswith("#"):
            continue
        if not l.startswith((" ", "-")):
            break
        m = _FLOW.match(l.rstrip("\n"))
        if not m:
            raise RolloutError(f"line {i + 1} of cluster.yaml's epps list is not one "
                               "`- {name: ..., pool: ..., role: ..., since: ...}` line")
        entries.append((i, yaml.safe_load(m.group(2)), m.group(1)))
        last = i
    what: list[str] = []
    indent = entries[0][2] if entries else "  "
    target = [e for e in entries if e[1].get("name") == epp]
    for i, d, ind in entries:
        if d.get("name") == epp:
            if d.get("pool") != pool_id:
                raise RolloutError(f"{epp} is declared for pool {d.get('pool')}, not {pool_id}")
            new = dict(d, role="active", since=since)
            if match and not d.get("match"):
                new["match"] = dict(match)
        elif d.get("pool") == pool_id and d.get("role") == "active" and \
                d.get("name") not in keep:
            new = dict(d, role=old_role)
        else:
            continue
        if new != d:
            what.append(f"{d.get('name')}: role {d.get('role')} -> {new['role']}"
                        + (f", since {d.get('since')} -> {since}"
                           if new.get("since") != d.get("since") else ""))
            comment = _FLOW.match(lines[i].rstrip("\n")).group(3)
            lines[i] = f"{ind}- {_render(new)}" + (f"  {comment}" if comment else "") + "\n"
    if not target:
        new = {"name": epp, "pool": pool_id, "role": "active", "since": since}
        if match:
            new["match"] = dict(match)
        lines.insert(last + 1, f"{indent}- {_render(new)}\n")
        what.append(f"{epp}: added, role active, since {since}")
    return "".join(lines), what


def _other_routers(ws: Path, cluster: scope.Cluster, pool: scope.Pool, epp: str, day: str,
                   seen: Mapping[str, Any]) -> frozenset:
    """The pool's active EPPs that stay active: with several InferencePools
    (prefill and decode behind their own routers), the new EPP replaces only
    the active EPP of its own InferencePool. Which InferencePool each one
    serves is read from that day's verdict; when it can't be told, refused
    (nothing is written). One InferencePool: none stay, as before."""
    if len(pool.inference_pools) < 2:
        return frozenset()
    if not seen.get("seen"):
        raise RolloutError(f"pool {pool.id} declares several InferencePools "
                           f"({', '.join(pool.inference_pools)}); {epp} is not seen on {day} "
                           f"({seen.get('why')}), so which one it serves can't be told. Use "
                           "`ascender cluster change draft` to say it")
    mine = set(seen.get("inference_pools") or [])
    keep = set()
    for e in cluster.active_epps(pool.id):
        if e.name == epp:
            continue
        other = _seen(ws, day, pool.id, e.name, pool.namespace)
        if not other.get("seen"):
            raise RolloutError(f"pool {pool.id} declares several InferencePools; its active EPP "
                               f"{e.name} is not seen on {day}, so whether {epp} replaces it "
                               "can't be told. Use `ascender cluster change draft` to say it")
        if not mine & set(other.get("inference_pools") or []):
            keep.add(e.name)
    return frozenset(keep)


def _mark_mixed(ws: Path, *, pool_id: str, day: str, epp: str, why: str, who: str,
                source: str, at: str, cluster_id: str) -> bool:
    """Mark the day mixed. A mark for the same EPP on that day stays as it is."""
    p = ws / MIXED_FILE
    doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else \
        {"schema": MIXED_SCHEMA, "cluster_id": cluster_id, "pools": {}}
    days = doc["pools"].setdefault(pool_id, {})
    old = days.get(day)
    if old is not None and old.get("epp") == epp:
        return False
    days[day] = {"epp": epp, "why": why, "who": who, "source": source, "at": at}
    files.atomic_write_json(p, doc, sort_keys=True)
    return True


def confirm_epp(workspace: Path, *, pool_id: str, epp: str, since: str, who: str,
                source: str = "chat", old_role: Optional[str] = None, at: Optional[str] = None,
                environ: Optional[Mapping[str, str]] = None, grant: Any = None,
                match: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """`grant`: the standing rule's, for an EPP Ascender picked up itself
    (ascender.cluster_pickup; owner, 2026-12-03): then it may run
    unattended, and the event names the rule. `match`: {label, value} for
    an EPP with no EPP label, told apart by its job (the traffic check's
    `epp_match`), written on its cluster.yaml entry. `old_role`: what the
    pool's other active EPPs become (default spare).

    In an `epp_mode: active-active` pool every active router serves, so the
    EPP is added (or kept) as active and nothing is demoted; `old_role` is
    refused there, and the day is not marked mixed: a router joining an
    active-active pool is not a mixed day."""
    rule = None
    if grant is not None:
        if not getattr(grant, "ok", False):
            raise RolloutError(f"the standing rule does not cover this: {grant.why}")
        rule = grant.record()
        who, source = rule["who"], rule["source"]
    else:
        unattended.refuse_if_set("confirming a pool's active EPP", environ)
    if rule is None and source not in ledger.HUMAN_SOURCES:
        raise RolloutError(f"source must be one of {ledger.HUMAN_SOURCES}")
    if not str(who or "").strip():
        raise RolloutError("say who confirms it (--who)")
    if old_role is not None and old_role not in OLD_ROLES:
        raise RolloutError(f"--old-role must be one of {OLD_ROLES}")
    since = _day(since)
    ws = Path(workspace)
    cy = ws / "cluster.yaml"
    cluster = scope.load_cluster(cy)
    pool = cluster.pool(pool_id)
    together = pool.epp_mode == "active-active"
    if together and old_role is not None:
        raise RolloutError(f"pool {pool_id} is active-active (epp_mode in cluster.yaml): its "
                           "routers serve together, so confirming one demotes no other and "
                           "--old-role does not apply. To take a router out, use `ascender "
                           "cluster change draft --set-epp NAME=POOL:retired:DAY`")
    old_role = old_role or "spare"
    seen = _seen(ws, since, pool_id, epp, pool.namespace)
    if seen.get("seen") and seen.get("pool") not in (None, pool_id):
        raise RolloutError(f"on {since} {epp} reports pool {seen['pool']}, not {pool_id}; "
                           "refused")
    keep = (frozenset(e.name for e in cluster.active_epps(pool_id)) if together else
            _other_routers(ws, cluster, pool, epp, since, seen))
    text = cy.read_text(encoding="utf-8")
    if together and epp in keep:
        new_text, what = text, []             # already one of the routers: kept as it is
    else:
        new_text, what = plan_edit(text, pool_id=pool_id, epp=epp, since=since,
                                   old_role=old_role, keep=keep, match=match)
    if what:
        try:
            scope.cluster_from_dict(yaml.safe_load(new_text) or {}, source=str(cy))
        except scope.ScopeError as exc:
            raise RolloutError(f"the edited cluster.yaml would not load: {exc}") from exc
    was_active = [e.name for e in cluster.active_epps(pool_id)
                  if e.name != epp and e.name not in keep]
    at = at or ledger.now_text()
    why = (("Ascender picked up" if rule else "the owner confirmed")
           + f" {epp} as pool {pool_id}'s active EPP from this day"
           + (f" (was {', '.join(was_active)})" if was_active else "")
           + "; the day's data may mix the old EPP and the new one")
    stamps = []
    if what:
        before = cy.read_bytes()
        files.atomic_write_text(cy, new_text)
        stamps = [owner_files.stamp(ws, cy, before)]
    marked = False if together else _mark_mixed(
        ws, pool_id=pool_id, day=since, epp=epp, why=why, who=who, source=source, at=at,
        cluster_id=cluster.cluster_id)
    if what or marked:
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            "epp-confirmed", who=who, source=source, cluster_id=cluster.cluster_id,
            pool_id=pool_id, at=at, snapshot_id=since,
            detail={"epp": epp, "since": since, "was_active": was_active, "old_role": old_role,
                    "cluster_yaml": what, "marked_mixed": None if together else since,
                    "seen_that_day": seen, "epp_mode": pool.epp_mode,
                    "match": dict(match) if match else None, owner_files.KEY: stamps,
                    **({"standing_rule": rule} if rule else {})})])
    return {"changed": what, "marked_mixed": marked, "seen": seen, "was_active": was_active,
            "epp_mode": pool.epp_mode}


# --------------------------------------------------------------------------- #
# Mixed days
# --------------------------------------------------------------------------- #


def marked_mixed(workspace: Path) -> dict[str, dict[str, Any]]:
    p = Path(workspace) / MIXED_FILE
    if not p.is_file():
        return {}
    return dict(json.loads(p.read_text(encoding="utf-8")).get("pools") or {})


def mixed_days(workspace: Path, pool_id: str) -> dict[str, list[str]]:
    """day -> why, for every mixed day of a pool: marked by the owner's
    confirm, or split traffic in that day's traffic check."""
    ws = Path(workspace)
    out: dict[str, list[str]] = {}
    for day, m in (marked_mixed(ws).get(pool_id) or {}).items():
        out.setdefault(day, []).append(str(m.get("why")))
    for p in sorted((ws / "snapshots").glob("*/verdict/summary.json")):
        s = json.loads(p.read_text(encoding="utf-8"))
        b = ((((s.get("cluster_checks") or {}).get("traffic") or {}).get("pools") or {})
             .get(pool_id) or {})
        if b.get("status") == "mixed":
            out.setdefault(p.parent.parent.name, []).append(
                "the traffic check found the pool's traffic split: "
                + "; ".join(b.get("reasons") or []))
    return dict(sorted(out.items()))
