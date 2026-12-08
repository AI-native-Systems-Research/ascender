"""Pools appearing or going, from each day's verdict (`verdict/summary.json`,
its `cluster_checks`). Nothing new is asked of Prometheus.

What counts, each keyed so the same thing on two days is the same thing:

    possible-new-pool     an EPP no declared pool claims carries traffic for an
                          InferencePool (a new namespace with llm-d traffic, or
                          a new pool in a watched namespace)
    unmapped-epp          an EPP carries traffic, but its pool can't be told
    epp-reports-other     a declared EPP reports another pool's InferencePool
    server-in-no-pool     vLLM servers in a watched namespace that no pool claims
    server-in-two-pools   vLLM servers two pools both claim
    pool-no-servers       a declared pool with no vLLM server counted
    servers-undeclared-ns vLLM servers in a namespace no declared pool is in
                          (the day's cluster-wide server count reply). A
                          namespace left out because it had no server (R5)
                          is asked about again when it gains some; one that
                          gains traffic is a possible-new-pool.
    active-epp-changed    the traffic check followed a new EPP for a pool
    epps-split            a pool's traffic is split across several EPPs (mixed)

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
         "active-epp-changed", "epps-split")
COLLECTED, NOT_COLLECTED = "collected", "not collected"
_FINDING_KIND = {"possible_new_pool": "possible-new-pool",
                 "unmapped_epp_with_traffic": "unmapped-epp",
                 "declared_epp_reports_other_pool": "epp-reports-other"}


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

    if traffic_ok:
        for f in cl.get("findings") or []:
            kind = _FINDING_KIND.get(str(f.get("kind")))
            if kind == "possible-new-pool":
                add(kind, [f.get("namespace"), f.get("inference_pool")], "_cluster",
                    f.get("message"), namespace=f.get("namespace"),
                    inference_pool=f.get("inference_pool"), epps=f.get("epps"),
                    traffic=f.get("traffic"))
            elif kind == "unmapped-epp":
                add(kind, [f.get("namespace"), f.get("epp")], "_cluster", f.get("message"),
                    namespace=f.get("namespace"), epp=f.get("epp"))
            elif kind == "epp-reports-other":
                add(kind, [f.get("namespace"), f.get("epp")], f.get("declared_pool") or "_cluster",
                    f.get("message"), namespace=f.get("namespace"), epp=f.get("epp"),
                    reported_pool=f.get("reported_pool"))
        for pid, b in (tr.get("pools") or {}).items():
            st = b.get("status")
            if st == "adapted":
                for epp in b.get("epps") or []:
                    add("active-epp-changed", [pid, epp], pid,
                        "; ".join(b.get("changes") or []) or f"pool {pid} now uses {epp}",
                        epp=epp, was=b.get("expected_epps"), declared=b.get("declared_active"),
                        to_confirm=b.get("to_confirm"), shares=b.get("shares"))
            elif st == "mixed":
                add("epps-split", [pid, "+".join(b.get("epps") or [])], pid,
                    "; ".join(b.get("reasons") or []), epps=b.get("epps"),
                    shares=b.get("shares"), to_confirm=b.get("to_confirm"))
    if servers_ok:
        for u in sv.get("unassigned") or []:
            add("server-in-no-pool", [u.get("namespace"), u.get("pod") or u.get("label_value")],
                "_cluster", u.get("message"), namespace=u.get("namespace"),
                servers=u.get("servers"))
        for u in sv.get("in_two_pools") or []:
            add("server-in-two-pools", [u.get("namespace"), u.get("pod") or u.get("label_value")],
                "_cluster", u.get("message"), namespace=u.get("namespace"),
                pools=u.get("pools"), servers=u.get("servers"))
        for pid, p in (sv.get("pools") or {}).items():
            if p.get("servers_counted") == 0:
                add("pool-no-servers", [pid], pid,
                    f"no vLLM server of pool {pid} was counted in {p.get('namespace')}"
                    + (f" (cluster.yaml expects {p['expected_servers']})"
                       if p.get("expected_servers") is not None else ""),
                    namespace=p.get("namespace"))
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
            "undeclared_ok": undeclared_ok, "things": things, "traffic_not_known": unsure}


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
        if was is None or not was.get(need):
            new.append(dict(t, first_seen=True))
        elif k not in (was.get("things") or {}):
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
