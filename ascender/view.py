"""The daily view: each pool's day next to the others (plan Phase 3).

Grouped by namespace. For each pool: its traffic check, its goals, its
signals, its open cases (most important goal first) and what waits. Then
the traffic split between pools, as context only. Numbers of two pools are
shown side by side and never added up.

Written to `views/<snap-id>.md`, again on each tick of that day: the cases
are shown as they stand then. It holds no clock time (times of day inside
the data, such as a busy window's start, are fine: they are the same on
every build).

Each declared pool with no vLLM server counted that day is a headline
just under "Waiting on you" ("Declared pool empty", issue 177 step 3).

Its top part, "Waiting on you", is the tick's notice (ascender.notices):
the decisions and questions that wait, with the findings' titles (findings
guide design, owner 2026-11-25, "Telling you"). The scheduled run's last
step (`ascender move-on notify`) writes the view again, so the top also
shows what the moving-on step added after the tick.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import blindness, goals as goalmod, notices, routers, signals as sigmod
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
    rdoc = routers.read(ws, snap_id) or {}
    q = store.LocalWorkQueue(ws)
    prios = store.goal_priorities(ws)
    pending = group.read_pending(ws)
    w = notices.waiting(ws)
    lines = [f"# Ascender: {snap_id}, cluster {cluster.cluster_id}", "", "## Waiting on you", ""]
    lines += notices.lines(w) + [f"- Problem: {p}" for p in w["problems"]]
    lines += empty_pool_lines(summary, snap_id, open_cards=open_empty_pool_cards(ws)) + [""]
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
                rl = routers.share_line(tr)
                if rl:
                    lines.append(f"- {rl}.")
            lines += _router_lines((rdoc.get("pools") or {}).get(pid))
            pg = (gdoc.get("pools") or {}).get(pid)
            if pg and pg.get("goals"):
                lines += ["", f"Goals (objective.yaml, {gdoc.get('objective', {}).get('status')}):",
                          "", "| Goal | Target | This day | Result |", "| --- | --- | --- | --- |"]
                for g in pg["goals"]:
                    val = g.get("value_text") or f"not known: {g.get('why')}"
                    lines.append(f"| {g['id']} | {g['target']} | {val} | {g['result']} |")
                # Busy periods (verdict/busy.json): each goal on those minutes alone.
                busy = [f"  - {g['id']}: " + "; ".join(
                            goalmod.set_words(k, g["sets"][k]) for k in ("pressure", "peak")
                            if k in g["sets"])
                        for g in pg["goals"] if g.get("sets")]
                if busy:
                    lines += ["", "- Busy periods:"] + busy
            else:
                lines.append(f"- Goals: not checked ({(pg or {}).get('why') or 'no goal check for this day'}).")
            lines += _stall_lines(ws, snap_id, pid)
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
    watch = blindness.lines(summary)
    if watch:
        # Issue 177 steps 1 and 2: only a day whose verdict has them (an
        # older day's view is as before). Pool members and provisional pools
        # are listed here too.
        lines += ["## Watch only: traffic judged and endpoint lists", ""] + watch + [""]
    changes = summary.get("changes") or []
    if changes:
        lines += ["## To confirm", ""] + [f"- ({c.get('pool_id')}) {c.get('message')}"
                                          for c in changes] + [""]
    return "\n".join(lines)


def open_empty_pool_cards(ws: Path) -> set[str]:
    """The pools with a pool-no-servers inbox card still open (no answer,
    not handled)."""
    from ascender import inbox
    from ascender.changes import placed
    out: set[str] = set()
    for it in inbox.walk(ws):
        if it["state"] != "open" or it.get("kind") != "pool-change":
            continue
        t = placed.thing_of(ws, it)
        if t is not None and t.get("kind") == "pool-no-servers":
            out.add(str((t.get("key") or [t.get("pool_id")])[0]))
    return out


def empty_pool_lines(summary: Mapping[str, Any], snap_id: str,
                     open_cards: Optional[set[str]] = None) -> list[str]:
    """The day's headline for each declared pool with no vLLM server
    counted (issue 177 step 3), from the day's servers check. Nothing when
    the server count was not read (not known is never empty). The card
    sentence only for a pool whose pool-no-servers card is still open
    (`open_cards`): one handled by pick-up or answered by the owner does
    not close by itself."""
    sv = ((summary.get("cluster_checks") or {}).get("servers") or {})
    if (sv.get("inputs") or {}).get("by_label") != "ok":
        return []
    out = []
    for pid, p in sorted((sv.get("pools") or {}).items()):
        if p.get("servers_counted") != 0:
            continue
        exp = p.get("expected_servers")
        out.append(f"- **Declared pool empty:** pool {pid} (namespace {p.get('namespace')}) had "
                   f"no vLLM server counted on {snap_id}"
                   + (f"; cluster.yaml expects {exp}" if exp is not None else "")
                   + (". Its inbox card closes by itself when servers come back."
                      if pid in (open_cards or set()) else "."))
    return out


def _stall_lines(ws: Path, snap_id: str, pid: str) -> list[str]:
    """The stall check's counts, and one line per stall or restart, as in
    the flag (ascender/stalls.py). Nothing when the day was not checked."""
    from ascender import stalls
    doc = stalls.read(ws, snap_id)
    p = ((doc or {}).get("pools") or {}).get(pid)
    if not isinstance(p, dict):
        return []
    if p.get("result") == "not known":
        return [f"- Stalls: not known ({p.get('why')})."]
    try:
        on = "stalls" in sigmod.load_turned_on(ws)
    except (sigmod.SignalError, OSError, ValueError):
        on = False
    out = [f"- Stalls ({'opens findings' if on else 'only for watching'}): "
           f"{stalls.count_words(p)}."]
    for ev in p.get("events") or []:
        out.append(f"  - {stalls.event_text(ev)}"
                   + ("" if ev.get("flag") else f" No flag: {ev.get('why_no_flag')}."))
    out += [f"  - {x[0].upper()}{x[1:]}." for x in stalls.dropped_lines(p)]
    return out


def _router_lines(p: Optional[Mapping[str, Any]]) -> list[str]:
    """The router check's day for the pool (verdict/routers.json): each
    takeover, clean ones too (they reach no inbox), and the day's checks
    that flag. Nothing when the day has no router check."""
    if not p:
        return []
    if p.get("result") == routers.NOT_KNOWN and not p.get("takeovers"):
        return [f"- Routers: not known ({p.get('why')})."]
    sm = p.get("summary") or {}
    mode = p.get("mode") or {}
    out = [f"- Routers ({mode.get('used')}): {sm.get('takeovers', 0)} takeover(s), "
           f"{sm.get('clean', 0)} clean, {sm.get('rough', 0)} rough, "
           f"{sm.get('not_known', 0)} not known; {p.get('standby_count', 0)} waiting "
           "router(s)."]
    if mode.get("note"):
        out.append(f"  - {mode['note']}.")
    out += [f"  - {t['text']}" for t in p.get("takeovers") or []]
    for name, c in sorted((p.get("checks") or {}).items()):
        if c.get("result") == "flag":
            out.append(f"  - {name.replace('_', '-')}: {c.get('why')}.")
    return out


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
