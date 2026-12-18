"""Pools appearing or going, from each day's verdict (`verdict/summary.json`,
its `cluster_checks`). Nothing new is asked of Prometheus.

What counts, each keyed so the same thing on two days is the same thing:

    possible-new-pool     an EPP no declared pool claims carries traffic for an
                          InferencePool (a new namespace with llm-d traffic, or
                          a new pool in a watched namespace)
    unmapped-epp          an EPP carries traffic, but its pool can't be told
    epp-reports-other     a declared EPP reports another pool's InferencePool
    server-in-no-pool     vLLM servers in a watched namespace that no pool claims,
                          on a day (or in a namespace) counted by label. On a
                          day scoped by the endpoint lists a server in no list
                          is a footnote (the servers check's `unrouted`), not
                          a thing; its namespace is listed in `strays_in`
    server-in-two-pools   vLLM servers two pools both claim (by label, or in
                          two pools' endpoint lists: `from`)
    pool-no-servers       a declared pool with no vLLM server counted
    servers-undeclared-ns vLLM servers in a namespace no declared pool is in
                          (the day's cluster-wide server count reply). A
                          namespace left out because it had no server (R5)
                          is asked about again when it gains some; one that
                          gains traffic is a possible-new-pool.
    active-epp-changed    the traffic check followed a new main EPP for a pool
                          (its `primary_epps`: not every EPP measured, so a 4%
                          stray EPP is never confirmed as the new active one)
    epps-split            a pool's traffic is split across several EPPs (mixed)
    epps-split-watching   the same, on a day the pool's routers served
                          together (ascender/routers.py): held, the owner is
                          not asked, until either a move or 3 days of it
    epps-together         a one-mode pool's routers served together on 3
                          stored days in a row, over the same EPPs: propose
                          `epp_mode: active-active` (keyed pool, "a+b")
    router-joined         an active-active pool's EPP that is not declared
                          active carried traffic (keyed pool, EPP)
    router-left           an active-active pool's declared active EPP carried
                          no traffic: the router check judges it as a
                          failover (backlog item 2); retired after 3 quiet
                          days (keyed pool, EPP)

An active-active pool never makes epps-split or active-epp-changed.
epps-split-watching and epps-together need the router timeline, which the
change step adds (`with_routers`); `pool_facts` alone never makes them.

A possible-new-pool on a day scoped by the endpoint lists is `quiet`
(issue 177 step 3, Rule 3): it is listed and makes its change signal, but
no inbox item, when traffic already says what it is: it is watched as a
provisional pool, or it is the only InferencePool the one pool that lost
its router runs on (`quiet_why`). Several candidate pools, several name
stem matches, no usable endpoint list, a provisional pool whose list
names a server another pool's list names too, or a label-based day: it
asks. A thing quiet on the last day and not quiet now counts as new.

A thing is a change signal on the first day it is seen, against the last
day whose inputs were there. A day whose inputs are missing is "not known";
a thing is never "gone" because a reply was missing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

KINDS = ("possible-new-pool", "unmapped-epp", "epp-reports-other", "server-in-no-pool",
         "server-in-two-pools", "pool-no-servers", "servers-undeclared-ns",
         "active-epp-changed", "epps-split", "epps-split-watching", "epps-together",
         "router-joined", "router-left")
#: Kinds that only note something: no inbox item is raised for them.
QUIET_KINDS = ("epps-split-watching",)
COLLECTED, NOT_COLLECTED = "collected", "not collected"
_FINDING_KIND = {"possible_new_pool": "possible-new-pool",
                 "unmapped_epp_with_traffic": "unmapped-epp",
                 "declared_epp_reports_other_pool": "epp-reports-other"}


def _pct(x: Any) -> str:
    return "an unknown share" if x is None else f"{float(x) * 100:.1f}%"


def summary(folder: Path) -> Optional[dict[str, Any]]:
    p = Path(folder) / "verdict" / "summary.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def undeclared_servers(folder: Path, cluster: Any) -> Optional[dict[str, int]]:
    """vLLM servers per namespace that no declared pool is in, from the day's
    saved cluster-wide server count reply; None when the day has no such
    reply (not known, never none)."""
    from detectors.core import traffic as core_traffic
    from detectors.core.replies import read_replies, vector_rows
    path = Path(folder) / "replies" / "replies.jsonl"
    if not path.is_file():
        return None
    want = " ".join(core_traffic.SERVERS_BY_LABEL_QUERY.split())
    for r in read_replies(path):
        if " ".join(r.question.query.split()) != want or not r.ok:
            continue
        rows = vector_rows(r)
        if rows is None:
            return None
        out: dict[str, int] = {}
        for lab, v in rows:
            ns = lab.get("namespace") or ""
            if ns and v is not None and not cluster.pools_in_namespace(ns):
                out[ns] = out.get(ns, 0) + int(v)
        return {ns: n for ns, n in sorted(out.items()) if n > 0}
    return None


def pool_facts(folder: Path, cluster: Any = None) -> dict[str, Any]:
    """{status, why, traffic_inputs, server_inputs, things: {key: thing}}."""
    s = summary(folder)
    if s is None:
        return {"status": NOT_COLLECTED, "why": "no verdict of record for this day",
                "things": {}}
    cc = s.get("cluster_checks") or {}
    tr = cc.get("traffic") or {}
    cl = tr.get("cluster") or {}
    t_in = cl.get("inputs") or {}
    traffic_ok = t_in.get("traffic") == "ok" and t_in.get("epp_pools") == "ok"
    sv = cc.get("servers") or {}
    servers_ok = (sv.get("inputs") or {}).get("by_label") == "ok"
    things: dict[str, dict[str, Any]] = {}

    def add(kind: str, key: list, pool: str, message: str, **extra: Any) -> None:
        k = kind + ":" + "/".join(str(x) for x in key)
        things[k] = dict(extra, kind=kind, key=key, pool_id=pool, message=message)

    lists_day = ((cl.get("endpoint_lists") or {}).get("status") == "ok"
                 if isinstance(cl.get("endpoint_lists"), Mapping) else False)
    # Provisional pools whose list names a server another pool's list names
    # too: adding the InferencePool to that pool settles it, so its
    # possible-new-pool asks (not quiet), and the in-two-pools card says so.
    prov_ips = {str(pid): str((b or {}).get("inference_pool") or "")
                for pid, b in (sv.get("provisional_pools") or {}).items()}
    overlapped = ({str(p) for u in sv.get("in_two_pools") or []
                   if u.get("from") == "endpoint_lists" for p in u.get("pools") or []}
                  & set(prov_ips)) if servers_ok else set()
    if traffic_ok:
        named: dict[str, int] = {}
        for f in cl.get("findings") or []:
            if f.get("kind") == "possible_new_pool":
                for c in f.get("provisional_for") or []:
                    named[str(c)] = named.get(str(c), 0) + 1
        for f in cl.get("findings") or []:
            kind = _FINDING_KIND.get(str(f.get("kind")))
            if kind == "possible-new-pool":
                cands = [str(c) for c in f.get("provisional_for") or []]
                quiet = None
                if lists_day and f.get("provisional_pool") in overlapped:
                    quiet = None
                elif lists_day and f.get("provisional_pool"):
                    quiet = (f"watched as provisional pool {f['provisional_pool']} (not in "
                             "cluster.yaml)")
                elif lists_day and len(cands) == 1 and named.get(cands[0]) == 1:
                    quiet = f"pool {cands[0]} runs on it"
                add(kind, [f.get("namespace"), f.get("inference_pool")], "_cluster",
                    f.get("message"), namespace=f.get("namespace"),
                    inference_pool=f.get("inference_pool"), epps=f.get("epps"),
                    traffic=f.get("traffic"), rule=f.get("rule"), why=f.get("why"),
                    provisional_pool=f.get("provisional_pool"), provisional_for=cands,
                    **({"quiet": True, "quiet_why": quiet} if quiet else {}))
            elif kind == "unmapped-epp":
                add(kind, [f.get("namespace"), f.get("epp")], "_cluster", f.get("message"),
                    namespace=f.get("namespace"), epp=f.get("epp"))
            elif kind == "epp-reports-other":
                add(kind, [f.get("namespace"), f.get("epp")], f.get("declared_pool") or "_cluster",
                    f.get("message"), namespace=f.get("namespace"), epp=f.get("epp"),
                    reported_pool=f.get("reported_pool"))
        for pid, b in (tr.get("pools") or {}).items():
            st = b.get("status")
            if b.get("mode") == "active-active":
                rc = b.get("router_changes") or {}
                for epp in rc.get("joined") or []:
                    add("router-joined", [pid, epp], pid,
                        f"router {epp} carried {_pct((b.get('shares') or {}).get(epp))} of "
                        f"active-active pool {pid}'s traffic and is not declared active",
                        epp=epp, role=(b.get("roles") or {}).get(epp), shares=b.get("shares"),
                        to_confirm=b.get("to_confirm"))
                for epp in rc.get("left") or []:
                    add("router-left", [pid, epp], pid,
                        f"router {epp} of active-active pool {pid} carried no traffic",
                        epp=epp, shares=b.get("shares"))
                continue
            if st == "adapted":
                # The main router(s) only; a summary from before primary_epps
                # was kept has its EPPs in use there.
                main = b.get("primary_epps") if "primary_epps" in b else b.get("epps")
                for epp in main or []:
                    add("active-epp-changed", [pid, epp], pid,
                        "; ".join(b.get("changes") or []) or f"pool {pid} now uses {epp}",
                        epp=epp, was=b.get("expected_epps"), declared=b.get("declared_active"),
                        to_confirm=b.get("to_confirm"), shares=b.get("shares"))
            elif st == "mixed":
                add("epps-split", [pid, "+".join(b.get("epps") or [])], pid,
                    "; ".join(b.get("reasons") or []), epps=b.get("epps"),
                    shares=b.get("shares"), to_confirm=b.get("to_confirm"))
    label_name = sv.get("label_name")
    strays_in: list[str] = []
    if servers_ok:
        for u in sv.get("unassigned") or []:
            add("server-in-no-pool", [u.get("namespace"), u.get("pod") or u.get("label_value")],
                "_cluster", u.get("message"), namespace=u.get("namespace"),
                servers=u.get("servers"), pod=u.get("pod"), label_name=label_name,
                label_value=u.get("label_value"))
        for u in sv.get("in_two_pools") or []:
            add("server-in-two-pools", [u.get("namespace"), u.get("pod") or u.get("label_value")],
                "_cluster", u.get("message"), namespace=u.get("namespace"),
                pools=u.get("pools"), servers=u.get("servers"), pod=u.get("pod"),
                label_name=label_name, label_value=u.get("label_value"),
                **({"from": u["from"]} if u.get("from") else {}),
                **({"provisional": [{"pool": p, "inference_pool": prov_ips[p]}
                                    for p in u.get("pools") or [] if p in prov_ips]}
                   if u.get("from") == "endpoint_lists" and any(
                       p in prov_ips for p in u.get("pools") or []) else {}))
        for pid, p in (sv.get("pools") or {}).items():
            if p.get("servers_counted") == 0:
                add("pool-no-servers", [pid], pid,
                    f"no vLLM server of pool {pid} was counted in {p.get('namespace')}"
                    + (f" (cluster.yaml expects {p['expected_servers']})"
                       if p.get("expected_servers") is not None else ""),
                    namespace=p.get("namespace"), label_name=label_name,
                    expected_servers=p.get("expected_servers"))
        # Servers in no endpoint list (issue 177 step 3): a footnote, not a
        # thing; their namespaces are named so pick-up does not take a pool
        # there as empty for good.
        strays_in = sorted(str(ns) for ns, e in
                           (((sv.get("unrouted") or {}).get("namespaces")) or {}).items()
                           if (e.get("state") == "unrouted" and e.get("pods"))
                           or e.get("state") == "not_placed")
    undeclared = undeclared_servers(folder, cluster) if cluster is not None else None
    undeclared_ok = undeclared is not None
    for ns, n in (undeclared or {}).items():
        add("servers-undeclared-ns", [ns], "_cluster",
            f"{n} vLLM server(s) in namespace {ns}, which no declared pool is in",
            namespace=ns, servers=n)
    why = []
    if not traffic_ok:
        why.append(f"traffic inputs: {t_in or 'not there'}")
    if not servers_ok:
        why.append(f"server count: {(sv.get('inputs') or {}).get('by_label') or 'not there'}")
    # Undeclared EPPs whose traffic reply is missing: never counted as none.
    unsure = [f"{e.get('display')} reports {e.get('inference_pools')}; its traffic is not known"
              for e in cl.get("epps") or [] if e.get("pool") is None and e.get("traffic") is None]
    return {"status": COLLECTED if traffic_ok or servers_ok else NOT_COLLECTED,
            "why": "; ".join(why) or None, "traffic_ok": traffic_ok, "servers_ok": servers_ok,
            "undeclared_ok": undeclared_ok, "things": things, "traffic_not_known": unsure,
            "lists_day": lists_day, "strays_in": strays_in}


def with_routers(facts: Mapping[str, Any], routers_today: Mapping[str, Mapping[str, Any]],
                 streaks: Mapping[str, tuple[int, list[str]]], *, day: str,
                 together_days: int = 3) -> dict[str, Any]:
    """The day's pool facts with the router timeline's view added (the change
    step works it out, ascender/routers.py). `routers_today`: {pool: its
    class that day}. `streaks`: {pool: (stored days in a row, newest first,
    its routers served together, over which EPPs)}.

    A split whose routers served together that day is held as
    epps-split-watching (the owner is not asked), and once they served
    together `together_days` days in a row, epps-together proposes
    active-active. A held split that stops serving together becomes an
    epps-split again, so it is asked about then."""
    out = dict(facts, things=dict(facts.get("things") or {}))
    things = out["things"]
    for k, t in list(things.items()):
        if t.get("kind") != "epps-split":
            continue
        r = routers_today.get(str(t.get("pool_id"))) or {}
        if r.get("class") == "together":
            del things[k]
            w = dict(t, kind="epps-split-watching", routers=r.get("why"),
                     message=f"{t.get('message')}; its routers served together that day, so "
                             "Ascender watches it and asks nothing yet")
            things["epps-split-watching:" + "/".join(str(x) for x in t["key"])] = w
    for pid, (n, epps) in sorted(streaks.items()):
        if n < together_days or len(epps) < 2:
            continue
        key = [pid, "+".join(epps)]
        r = routers_today.get(pid) or {}
        things["epps-together:" + "/".join(key)] = {
            "kind": "epps-together", "key": key, "pool_id": pid, "epps": list(epps),
            "days": n, "routers": r.get("why"),
            "message": f"pool {pid}'s routers {' + '.join(epps)} served together on {n} stored "
                       f"days in a row, up to {day} ({r.get('why')}). Several routers serving "
                       "at once on purpose is active-active"}
    return out


def _needs(kind: str) -> str:
    if kind == "servers-undeclared-ns":
        return "undeclared_ok"
    return "servers_ok" if kind.startswith(("server-", "pool-no-")) else "traffic_ok"


def new_things(was: Optional[Mapping[str, Any]], now: Mapping[str, Any]
               ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
    """(seen now and not on the last day with the inputs, seen then and not
    now, not known). `was` None: no earlier day had the inputs."""
    new, gone, unknown = [], [], []
    for k, t in sorted((now.get("things") or {}).items()):
        need = _needs(t["kind"])
        before = (was or {}).get("things") or {}
        if was is None or not was.get(need):
            new.append(dict(t, first_seen=True))
        elif k not in before or (before[k].get("quiet") and not t.get("quiet")):
            # A thing that was quiet (watched, not asked) and is not now is
            # asked about from today.
            new.append(t)
    if was is not None:
        for k, t in sorted((was.get("things") or {}).items()):
            need = _needs(t["kind"])
            if k in (now.get("things") or {}):
                continue
            if now.get(need):
                gone.append(t)
            else:
                unknown.append({"what": k, "why": f"not known today ({now.get('why')})"})
    return new, gone, unknown
