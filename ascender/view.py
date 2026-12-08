"""The daily view: each pool's day next to the others (plan Phase 3).

Grouped by namespace. For each pool: its traffic check, its goals, its
signals, its open cases (most important goal first) and what waits. Then
the traffic split between pools, as context only. Numbers of two pools are
shown side by side and never added up.

Written to `views/<snap-id>.md`, again on each tick of that day: the cases
are shown as they stand then. It holds no clock time.

Its top part, "Waiting on you", is the tick's notice (ascender.notices):
the decisions and questions that wait, with the findings' titles (findings
guide design, owner 2026-11-25, "Telling you"). The scheduled run's last
step (`ascender move-on notify`) writes the view again, so the top also
shows what the moving-on step added after the tick.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from ascender import goals as goalmod, notices, signals as sigmod
from ascender.cases import group, store
from detectors.core import files, scope

VIEWS = "views"


def _load(p: Path) -> Optional[Any]:
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _pct(x: Any) -> str:
    return f"{100 * float(x):.1f}%" if isinstance(x, (int, float)) else "not known"


def build(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None) -> str:
    ws = Path(workspace)
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    summary = _load(ws / "snapshots" / snap_id / "verdict" / "summary.json") or {}
    gdoc = goalmod.read(ws, snap_id) or {}
    sdoc = sigmod.read(ws, snap_id) or {}
    q = store.LocalWorkQueue(ws)
    prios = store.goal_priorities(ws)
    pending = group.read_pending(ws)
    w = notices.waiting(ws)
    lines = [f"# Ascender: {snap_id}, cluster {cluster.cluster_id}", "", "## Waiting on you", ""]
    lines += notices.lines(w) + [f"- Problem: {p}" for p in w["problems"]] + [""]
    lines += ["Each pool on its own. Numbers of two pools are never added up; the traffic "
             "split below is context only.", ""]
    for ns in cluster.namespaces():
        lines += [f"## Namespace `{ns}`", ""]
        for pool in cluster.pools_in_namespace(ns):
            pid = pool.id
            sp = (summary.get("pools") or {}).get(pid) or {}
            tr = (((summary.get("cluster_checks") or {}).get("traffic") or {}).get("pools")
                  or {}).get(pid) or {}
            lines += [f"### Pool `{pid}`", ""]
            state = _state_line(ws, cluster, sp, pid)
            if state:
                lines.append(state)
            peer = _peer_line(ws, snap_id, summary, pid)
            if peer:
                lines.append(peer)
            if summary:
                lines.append(f"- Traffic check: {sp.get('traffic_status', 'not known')}"
                             + ("; **EPP rules stopped**" if sp.get("epp_rules_stopped") else "")
                             + f". EPPs in use: {', '.join(sp.get('epps_in_use') or []) or 'none'}."
                             f" Share of the cluster's EPP traffic: "
                             f"{_pct(tr.get('pool_share_of_cluster'))}.")
            pg = (gdoc.get("pools") or {}).get(pid)
            if pg and pg.get("goals"):
                lines += ["", f"Goals (objective.yaml, {gdoc.get('objective', {}).get('status')}):",
                          "", "| Goal | Target | This day | Result |", "| --- | --- | --- | --- |"]
                for g in pg["goals"]:
                    val = g.get("value_text") or f"not known: {g.get('why')}"
                    lines.append(f"| {g['id']} | {g['target']} | {val} | {g['result']} |")
            else:
                lines.append(f"- Goals: not checked ({(pg or {}).get('why') or 'no goal check for this day'}).")
            sigs = [s for s in sdoc.get("signals") or [] if s["pool_id"] == pid]
            n_case = sum(1 for s in sigs if sigmod.opens_case(s))
            lines += ["", f"- Flags: {len(sigs)} ({n_case} can start a finding, "
                          f"{len(sigs) - n_case} only for watching)."]
            nj = (sdoc.get("pools") or {}).get(pid, {}).get("not_judged") or []
            if nj:
                lines.append("- Not judged: " + "; ".join(
                    f"{x.get('rule') or x.get('tool')} ({x.get('verdict') or x.get('why')})"
                    for x in nj))
            waiting = [p for p in pending.values() if p["signal"]["pool_id"] == pid]
            if waiting:
                lines.append(f"- Waiting for grouping: {len(waiting)} flag(s) "
                             "(signals/pending.json).")
            day_fps = {s["fingerprint"] for s in sigs}
            cases = [c for c in q.ordered(prios) if c["pool_id"] == pid
                     or pid in (c.get("also_pools") or [])]
            if cases:
                lines += ["", "Findings in progress, most important goal first:", ""]
                for c in cases:
                    gid = (c.get("goal") or {}).get("goal_id") or "no goal named"
                    today = len(store.fingerprints(c) & day_fps)
                    wait = ""
                    if c.get("waiting") == "waiting-rung3":
                        r3 = c.get("rung3") or {}
                        wait = ("; waits on the owner's rung 3 go, item "
                                f"{r3.get('item_id')}" if not r3.get("approved") else
                                "; waits on the rung 3 results from the owner's test "
                                f"cluster, item {r3.get('results_item')}")
                    elif c.get("waiting"):
                        wait = f"; waiting: {c['waiting']}"
                    lines.append(f"- `{c['case_id']}`: {c['title']} (goal: {gid}; stage "
                                 f"{c['stage']}{wait}; {today} of its {len(c['signals'])} "
                                 "flags seen this day)")
            lines.append("")
    tc = ((summary.get("cluster_checks") or {}).get("traffic") or {}).get("cluster") or {}
    if tc.get("epps"):
        total = tc.get("total_traffic")
        lines += ["## Traffic between pools (context only)", "",
                  "| EPP | Namespace | Pool | Share of all EPP traffic |", "| --- | --- | --- | --- |"]
        for e in tc["epps"]:
            share = (e["traffic"] / total) if isinstance(e.get("traffic"), (int, float)) \
                and total else None
            lines.append(f"| {e.get('display')} | {e.get('namespace')} | "
                         f"{e.get('pool') or 'not declared'} | {_pct(share)} |")
        lines.append("")
    changes = summary.get("changes") or []
    if changes:
        lines += ["## To confirm", ""] + [f"- ({c.get('pool_id')}) {c.get('message')}"
                                          for c in changes] + [""]
    return "\n".join(lines)


def _state_line(ws: Path, cluster: scope.Cluster, sp: Any, pid: str) -> Optional[str]:
    """The pool's state (ascender.pool_state): from the day's verdict, else
    as it stands now. Shown when the workspace declares several pools or the
    pool is onboarding; one watched pool's view is as before."""
    from ascender import pool_state
    if sp:
        onboarding = sp.get("onboarding")
        why = (onboarding or {}).get("why") if onboarding else None
    else:
        st = pool_state.pool_state(ws, pid)
        why = None if st.watched else st.why()
    if why:
        return f"- State: **{why}**."
    if len(cluster.pools) > 1:
        return "- State: watched (its rule fitting, baselines and cost model are there)."
    return None


def _min_peer_group() -> int:
    """The peer group's smallest group it scores (min_score_n), from its own config."""
    import tomllib
    cfg = Path(__file__).resolve().parents[1] / "detectors" / "peer_group" / "config" / \
        "peer_group.toml"
    return int(tomllib.loads(cfg.read_text(encoding="utf-8")).get("thresholds", {})
               .get("min_score_n", 5))


def _peer_line(ws: Path, snap_id: str, summary: Any, pid: str) -> Optional[str]:
    """A pool too small to peer-score says so (decision C7): from the peer
    group's own output when it ran, else from the servers counted that day.
    A pool big enough says nothing here, as before."""
    out = _load(sigmod.verdict_inputs(ws, snap_id, pid)["peer_group"])
    ps = (out or {}).get("peer_scoring") if isinstance(out, dict) else None
    if ps and not ps.get("possible"):
        return "- Peer scoring: **not possible** (decision C7): " + " ".join(ps.get("reasons") or [])
    if ps:
        return None
    servers = ((((summary or {}).get("cluster_checks") or {}).get("servers") or {})
               .get("pools") or {}).get(pid) or {}
    n = servers.get("servers_counted")
    need = _min_peer_group()
    if isinstance(n, int) and n < need:
        return (f"- Peer scoring: **not possible** (decision C7): {n} server(s) counted; peer "
                f"comparison needs at least {need} in a role group. This is not 'no outliers'.")
    return None


def write(workspace: Path, snap_id: str, text: str) -> Path:
    p = Path(workspace) / VIEWS / f"{snap_id}.md"
    if p.is_file() and p.read_text(encoding="utf-8") == text:
        return p
    return files.atomic_write_text(p, text)
