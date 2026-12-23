"""What the stored snapshots say about metrics and pools. Offline.

Two questions, both answered only from files a snapshot already holds:

1. `metric_census`: for one pool, is each metric there, and is it live or
   stuck at zero? It reads the raw data (`series/`) of the newest stored days.
   A metric with no raw data falls back to the day's series count
   (`series-count.json`): a name the count asked about with no row is absent;
   a name it never asked about is "not checked". Missing is never zero.

       absent        no series for the pool on any day read
       zero          series there, every reading 0 on every day
       flat          a counter with readings but no increase on any day
       live          it moves on at least one day
       present       counted, but no raw data to tell live from stuck
       not_checked   the snapshot has nothing about it

   A pool's series are the ones in its namespace (GPU metrics:
   `exported_namespace`), with its server label when the namespace holds
   more than one pool. EPP metrics are read only for the EPPs that served
   the pool that day (snapshot.json); spare EPPs report zeros on purpose.

2. `pool_census`: the namespaces, the pools the EPPs report, and the server
   labels, from the day's cluster-wide replies (traffic per EPP, the pool each
   EPP reports, servers per pool label). It proposes pools to watch and says
   which are already declared in cluster.yaml. A pool nobody declared is never
   watched until the owner confirms it, since that widens the daily reads (A6).
"""
from __future__ import annotations

import dataclasses
import gzip
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from ascender.rules import library as lib_mod
from detectors.core import scope, traffic
from detectors.core.replies import CLUSTER, SnapshotClient, read_replies, vector_rows

DAY = re.compile(r"^\d{4}-\d\d-\d\d$")
STATUSES = ("absent", "zero", "flat", "live", "present", "not_checked")
EPP_LABEL = traffic.EPP_LABEL
DEFAULT_WINDOW = 7


class DiscoverError(RuntimeError):
    pass


def stored_days(workspace: Path, *, upto: Optional[str] = None,
                need: str = "series") -> list[str]:
    """Snapshot days, oldest first, that hold `need` (a file or folder name
    under the day: "series", "replies/replies.jsonl", "verdict")."""
    root = Path(workspace) / "snapshots"
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if DAY.match(d.name) and (upto is None or d.name <= upto) and (d / need).exists():
            out.append(d.name)
    return out


def pool_days(workspace: Path, namespace: str, *, upto: Optional[str] = None) -> list[str]:
    """Stored days, oldest first, whose raw data covers a namespace: the day
    exported it (it has a series count for it). A day that recorded other
    namespaces only says nothing about this one: it is not counted, so a
    new pool's metrics are never called absent from another pool's days."""
    from ascender.recorder import rawdata
    return [d for d in stored_days(workspace, upto=upto)
            if namespace in rawdata.count_files(Path(workspace) / "snapshots" / d)]


def metric_dir(name: str) -> str:
    return name.replace(":", "_")


def _load(path: Path) -> Optional[Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _results(path: Path) -> list[dict[str, Any]]:
    doc = json.loads(gzip.decompress(path.read_bytes()))
    body = doc.get("body", doc) if isinstance(doc, dict) else {}
    return ((body or {}).get("data") or {}).get("result") or []


def counted_names(snapshot: Path, namespace: Optional[str] = None
                  ) -> tuple[Optional[dict[str, int]], set[str]]:
    """(series per metric from the day's count, or None when there is no good
    count; the names the count asked about). With `namespace`, the count for
    that namespace (a day that records several keeps one per namespace); a
    day that did not count it has none."""
    from ascender.recorder import rawdata
    if namespace is None:
        path = Path(snapshot) / "series-count.json"
    else:
        path = rawdata.count_files(Path(snapshot)).get(namespace)
        if path is None:
            return None, set()
    doc = _load(path)
    if not doc or not doc.get("ok"):
        return None, set()
    from ascender.recorder import rawdata
    query = str((doc.get("question") or {}).get("query") or "")
    asked: set[str] = set()
    for group in re.findall(r'__name__=~"\^\(([^)]*)\)\$"', query):
        asked |= {n.replace("\\", "") for n in group.split("|")}
    return rawdata.series_counts(doc.get("body")), asked


def epps_in_use(snapshot: Path, pool_id: str) -> Optional[list[str]]:
    rec = _load(Path(snapshot) / "snapshot.json") or {}
    for p in rec.get("pools") or []:
        if p.get("pool_id") == pool_id:
            epps = (p.get("variables") or {}).get("epps")
            return list(epps) if epps else None
    return None


def _scope_label(component: str) -> str:
    return "exported_namespace" if component == "gpu" else "namespace"


def epp_match_of(snapshot: Path, pool_id: str) -> Optional[dict[str, Any]]:
    """The label an EPP with no app label goes by that day ({"label",
    "values"}, from snapshot.json), or None (the app label, as usual)."""
    rec = _load(Path(snapshot) / "snapshot.json") or {}
    for p in rec.get("pools") or []:
        if p.get("pool_id") == pool_id:
            m = (p.get("variables") or {}).get("epp_match")
            return dict(m) if m else None
    return None


def own_pods(snapshot: Path, cluster: scope.Cluster, pool_id: str) -> Optional[frozenset[str]]:
    """The pool's own pods that day, to narrow its GPU (DCGM) rows by
    `exported_pod`: the pods `collect.infer.pod_pools` gives it from the
    day's saved pods.json (issue #405). None, so every row in the namespace
    is taken as before, when its rows need no narrowing, when it has no
    server label to tell its pods by, or when the day saved no pod list."""
    pool = cluster.pool(pool_id)
    if pool.server_label is None or not cluster.narrows_by_label(pool_id):
        return None
    from ascender.collect import infer
    doc = _load(Path(snapshot) / "cluster-config" / pool.namespace / "pods.json")
    if doc is None:
        return None
    return frozenset(infer.pod_pools(doc, cluster, pool.namespace).get(pool_id) or [])


def _in_pool(lab: Mapping[str, str], *, component: str, pool: scope.Pool, shared: bool,
             epps: Optional[Sequence[str]],
             epp_match: Optional[Mapping[str, Any]] = None,
             pods: Optional[frozenset[str]] = None) -> bool:
    if lab.get(_scope_label(component), lab.get("namespace")) != pool.namespace:
        return False
    if component == "gpu" and pods is not None and lab.get("exported_pod") not in pods:
        return False
    if shared and pool.server_label and component == "vllm":
        name = pool.server_label.name
        if lab.get(name) != pool.server_label.value:
            return False
    if component == "epp" and epp_match:
        return lab.get(str(epp_match["label"])) in set(epp_match.get("values") or [])
    if component == "epp" and epps is not None:
        return lab.get(EPP_LABEL) in set(epps)
    return True


def _series_status(points: list[tuple[float, float]], counter: bool) -> str:
    vals = [v for _, v in points]
    if all(v == 0 for v in vals):
        return "zero"
    if counter:
        rise = sum((b - a) if b >= a else b for a, b in zip(vals, vals[1:]))
        return "live" if rise > 0 else "flat"
    return "live"


def day_status(snapshot: Path, metric: lib_mod.Metric, *, pool: scope.Pool, shared: bool,
               epps: Optional[Sequence[str]], counts: Optional[Mapping[str, int]],
               asked: set[str], covered: bool = True,
               epp_match: Optional[Mapping[str, Any]] = None,
               pods: Optional[frozenset[str]] = None) -> dict[str, Any]:
    """One metric on one day for one pool: {status, series, how}.
    `covered`: the day's raw data covers the pool's namespace (see
    `pool_days`); a day that did not record it says nothing: not checked.
    `pods`: the pool's own pods (`own_pods`), for its GPU rows."""
    if not covered:
        return {"status": "not_checked", "series": None,
                "how": f"the day did not record namespace {pool.namespace}"}
    folder = Path(snapshot) / "series" / metric_dir(metric.name)
    files = sorted(folder.glob("*.json.gz")) if folder.is_dir() else []
    if files:
        joined: dict[tuple, dict[float, float]] = defaultdict(dict)
        for f in files:
            for r in _results(f):
                lab = r.get("metric") or {}
                if not _in_pool(lab, component=metric.component, pool=pool, shared=shared,
                                epps=epps, epp_match=epp_match, pods=pods):
                    continue
                k = tuple(sorted(lab.items()))
                for t, v in r.get("values") or []:
                    joined[k][float(t)] = float(v)
        if not joined:
            return {"status": "absent", "series": 0, "how": "raw data, no series for this pool"}
        per = [_series_status(sorted(p.items()), metric.is_counter) for p in joined.values()]
        status = "live" if "live" in per else "flat" if "flat" in per else "zero"
        return {"status": status, "series": len(joined),
                "live_series": per.count("live"), "how": "raw data"}
    if counts is not None and metric.name in asked:
        n = counts.get(metric.name)
        if not n:
            return {"status": "absent", "series": 0, "how": "series count: no row"}
        return {"status": "present", "series": n,
                "how": "series count only (no raw data to tell live from stuck)"}
    return {"status": "not_checked", "series": None,
            "how": "no raw data, and the series count did not ask about it"}


def _overall(days: Mapping[str, Mapping[str, Any]]) -> str:
    """live on any day wins; then present, flat, zero; absent only when it is
    absent on every day read."""
    seen = {d["status"] for d in days.values()}
    for s in ("live", "present", "flat", "zero"):
        if s in seen:
            return s
    return "absent" if seen == {"absent"} else "not_checked"


def _guess(name: str) -> lib_mod.Metric:
    """A metric the library has no entry for: its type and component from its name."""
    return lib_mod.Metric(
        name=name, type="counter" if name.endswith(("_total", "_count", "_sum", "_bucket"))
        else "gauge", component=("gpu" if name.startswith("DCGM_") else
                                 "epp" if name.startswith("llm_d_epp_") else "vllm"),
        source=None, since="not in the library")


def _one_day(job: tuple) -> dict[str, dict[str, Any]]:
    snapshot, metrics, pool, shared, pool_id, pods = job
    s = Path(snapshot)
    from ascender.recorder import rawdata
    counts, asked = counted_names(s, pool.namespace)
    epps = epps_in_use(s, pool_id)
    covered = pool.namespace in rawdata.count_files(s)
    match = epp_match_of(s, pool_id)
    return {m.name: day_status(s, m, pool=pool, shared=shared, epps=epps, counts=counts,
                               asked=asked, covered=covered, epp_match=match, pods=pods)
            for m in metrics}


def metric_census(workspace: Path, cluster: scope.Cluster, pool_id: str, *,
                  days: Sequence[str], names: Iterable[str],
                  library: Optional[lib_mod.Library] = None,
                  workers: Optional[int] = None) -> dict[str, Any]:
    """{"days": [...], "metrics": {name: {status, series, days: {day: ...}}}}."""
    library = library or lib_mod.load()
    pool = cluster.pool(pool_id)
    shared = cluster.narrows_by_label(pool_id)
    out: dict[str, Any] = {}
    snaps = {d: Path(workspace) / "snapshots" / d for d in days}
    # An older build's name (the library's `older_name`) is read as the
    # metric it was renamed to: same type and component.
    older = {m.older_name: m for m in library.metrics.values() if m.older_name}
    metrics = [library.metrics.get(n)
               or (dataclasses.replace(older[n], name=n, older_name=None, older_note=None)
                   if n in older else None)
               or _guess(n) for n in sorted(set(names))]
    jobs = [(str(s), metrics, pool, shared, pool_id, own_pods(s, cluster, pool_id))
            for s in snaps.values()]
    if len(jobs) > 1 and workers != 1:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(max_workers=min(len(jobs), workers or 4)) as ex:
            by_day = dict(zip(snaps, ex.map(_one_day, jobs)))
    else:
        by_day = {d: _one_day(j) for d, j in zip(snaps, jobs)}
    for metric in metrics:
        name = metric.name
        per = {d: by_day[d][name] for d in snaps}
        series = [p["series"] for p in per.values() if p.get("series") is not None]
        out[name] = {"status": _overall(per), "series": max(series) if series else None,
                     "type": metric.type, "component": metric.component,
                     "live_days": sum(1 for p in per.values() if p["status"] == "live"),
                     "days": per}
    return {"pool_id": pool_id, "days": list(days), "metrics": out}


# --------------------------------------------------------------------------- #
# Pools
# --------------------------------------------------------------------------- #

_VERSION = re.compile(r"-v\d+$")


def _reply(snapshot: Path, query: str) -> Any:
    path = Path(snapshot) / "replies" / "replies.jsonl"
    if not path.is_file():
        return traffic.Unavailable("the snapshot has no saved replies")
    client = SnapshotClient(read_replies(path))
    from detectors.core.replies import Question
    rec = _load(Path(snapshot) / "snapshot.json") or {}
    moment = rec.get("moment")
    try:
        return client.ask(Question(tool="extra", label="", query=query, kind="instant",
                                   time=moment, pool=CLUSTER))
    except Exception as exc:  # noqa: BLE001 - a missing reply is reported, never zero
        return traffic.Unavailable(f"reply not recorded ({type(exc).__name__})")


def day_form(snapshot: Path) -> str:
    """The form a stored day was recorded in (core.traffic.recorded_form):
    "legacy" (the traffic question per EPP) or "pods" (per router pod).
    "legacy" when the day has no saved replies."""
    path = Path(snapshot) / "replies" / "replies.jsonl"
    if not path.is_file():
        return "legacy"
    rec = _load(Path(snapshot) / "snapshot.json") or {}
    return traffic.recorded_form(SnapshotClient(read_replies(path)), rec.get("moment"))


def traffic_reply(snapshot: Path, form: Optional[str] = None) -> tuple[str, Any]:
    """(label, reply) of the day's traffic question, in whichever form the
    day recorded (day_form): the old one per EPP, else the one per router
    pod. Both carry the namespace and the app label, so their rows sum the
    same way per namespace, and per EPP when every router carries an app
    label. Routers with no app label can be told apart only in the pods
    form, by their pods (core.traffic.day_routers). `form`: the day's,
    when the caller already has it."""
    form = form or day_form(snapshot)
    text = dict(traffic.tool_questions(form))["traffic"]
    return traffic.question_label("traffic", form), _reply(snapshot, text)


def servers_counted(snapshot: Path, pool: scope.Pool) -> Optional[int]:
    """vLLM servers counted in the pool's namespace that day (the shared
    servers question), with its server label when it declares one. None
    when the reply is not there (never 0)."""
    rows, _why = traffic.read_rows(_reply(snapshot, traffic.SERVERS_BY_LABEL_QUERY))
    if rows is None:
        return None
    vals = [v for lab, v in rows if (lab.get("namespace") or "") == pool.namespace
            and (pool.server_label is None
                 or lab.get(pool.server_label.name) == pool.server_label.value)]
    if not vals or any(v is None for v in vals):
        return None
    return int(sum(vals))


def _pods_census_rows(rows: Mapping[str, tuple[Optional[list], str]]
                      ) -> tuple[dict[tuple[str, str], Optional[float]],
                                 dict[tuple[str, str], set[str]]]:
    """(requests, InferencePools reported), each by (namespace, router
    name), on a pods-form day: one row per router (core.traffic.day_routers),
    named as the traffic check names it. A row with neither a pod nor an app
    label has the name "" (the legacy form's namespace-level row). When the
    traffic reply cannot be read, no router has a request count (missing,
    never 0).

    A which-pool row with no pod whose app label no router carries (a
    router with no request series and no ready-servers rows, such as a
    spare seen only in the std-dev rows) is kept by its app label, as the
    legacy form keeps it, with no request count: the pools it reports stay
    in the census."""
    pool_rows = (rows["epp_pools"][0] or []) + (rows["epp_pools_fallback"][0] or [])
    traffic_rows = rows["traffic"][0]
    traffic_by: dict[tuple[str, str], Optional[float]] = {}
    pools_by: dict[tuple[str, str], set[str]] = defaultdict(set)
    covered: set[tuple[str, str]] = set()
    for r in traffic.day_routers(traffic_rows, pool_rows):
        key = (r["namespace"], "" if r["name_basis"] == "none" else r["name"])
        if traffic_rows is not None:
            traffic_by[key] = r["traffic"]
        pools_by[key] |= set(r["inference_pools"])
        covered |= {(r["namespace"], a) for a in r["apps"]} | {key}
    no_pod = [(lab, v) for lab, v in pool_rows if not lab.get("pod")]
    for key, names in traffic.parse_epp_pools(no_pod).items():
        if key not in covered:
            pools_by[key] |= names
    return traffic_by, pools_by


def pool_census(workspace: Path, cluster: Optional[scope.Cluster], day: str) -> dict[str, Any]:
    """The namespaces, the pools the EPPs report, the server labels, and a
    proposal of pools to watch, from one day's saved cluster-wide replies.

    A legacy day groups the EPPs by their app label. A pods-form day groups
    them per router, found and named as the traffic check does
    (core.traffic.day_routers), so routers with no app label are told
    apart and each reports its own InferencePools."""
    snap = Path(workspace) / "snapshots" / day
    reads = {k: _reply(snap, q) for k, q in (("epp_pools", traffic.EPP_POOL_QUERY),
                                             ("epp_pools_fallback", traffic.EPP_POOL_FALLBACK_QUERY),
                                             ("servers", traffic.SERVERS_BY_LABEL_QUERY))}
    form = day_form(snap)
    reads = {"traffic": traffic_reply(snap, form)[1], **reads}
    rows = {k: traffic.read_rows(v) for k, v in reads.items()}
    problems = [f"{k}: {why}" for k, (r, why) in rows.items() if r is None]
    if form == "pods":
        traffic_by, pools_by = _pods_census_rows(rows)
    else:
        traffic_by = traffic.parse_epp_traffic(rows["traffic"][0] or [])
        pools_by = defaultdict(set)
        for src in ("epp_pools", "epp_pools_fallback"):
            for key, names in traffic.parse_epp_pools(rows[src][0] or []).items():
                pools_by[key] |= names
    guide = traffic.DEFAULT_SERVER_LABEL
    servers: dict[str, dict[Optional[str], int]] = defaultdict(dict)
    for lab, value in rows["servers"][0] or []:
        servers[lab.get("namespace") or ""][lab.get(guide)] = int(value or 0)

    namespaces = sorted({k[0] for k in traffic_by} | {k[0] for k in pools_by} | set(servers))
    total = sum(v for v in traffic_by.values() if v)
    declared = {}
    if cluster is not None:
        for p in cluster.pools:
            for ip in getattr(p, "inference_pools", None) or (getattr(p, "inference_pool", None),):
                declared[(p.namespace, ip)] = p.id
    by_pool: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    no_pool = []
    for key in sorted(set(traffic_by) | set(pools_by)):
        ns, epp = key
        names = sorted(pools_by.get(key) or [])
        row = {"namespace": ns, "epp": epp or None, "requests": traffic_by.get(key),
               "reports_pools": names}
        if len(names) == 1:
            by_pool[(ns, names[0])].append(row)
        else:
            no_pool.append({**row, "why": ("the EPP reports no pool name" if not names
                                           else "the EPP reports several pools")})
    # A namespace-level traffic row (no EPP name) belongs to the namespace's
    # only pool when there is exactly one.
    for row in list(no_pool):
        if row["epp"] is None and not row["reports_pools"]:
            ns_pools = [k for k in by_pool if k[0] == row["namespace"]]
            if len(ns_pools) == 1:
                by_pool[ns_pools[0]].append({**row, "reports_pools": [ns_pools[0][1]]})
                no_pool.remove(row)
    proposals = []
    for (ns, ipool), epps in sorted(by_pool.items()):
        reqs = [e["requests"] for e in epps if e["requests"] is not None]
        pool_total = sum(reqs) if reqs else None
        named = [e for e in epps if e["epp"]]
        active = None
        if named and pool_total:
            top = max(named, key=lambda e: e["requests"] or 0)
            if (top["requests"] or 0) > 0:
                active = top["epp"]
        for e in epps:
            e["share_of_pool"] = (round(e["requests"] / pool_total, 4)
                                  if pool_total and e["requests"] is not None else None)
        labels = servers.get(ns, {})
        did = declared.get((ns, ipool))
        if did is None:
            did = next((v for (dns, dip), v in declared.items() if dns == ns and dip is None),
                       None)
        dlabel = cluster.pool(did).server_label if did and cluster is not None else None
        if dlabel is not None:
            value = dlabel.value
            count = labels.get(value) if dlabel.name == guide else None
            label = {"name": dlabel.name, "value": dlabel.value}
            label_how = "declared in cluster.yaml"
        elif not labels:
            value, count, label = None, None, None
            label_how = "no vLLM servers counted in the namespace that day"
        elif len(labels) == 1:
            ((value, count),) = labels.items()
            label = {"name": guide, "value": value} if value else None
            label_how = "the only server group in the namespace"
        elif ipool in labels:
            value, count = ipool, labels[ipool]
            label = {"name": guide, "value": ipool}
            label_how = "inferred from the pool name, not confirmed"
        else:
            value, count, label = None, None, None
            label_how = "not known: several server groups and none named like the pool"
        proposals.append({
            "namespace": ns, "inference_pool": ipool,
            "proposed_id": did or _VERSION.sub("", ipool),
            "declared_as": did,
            "epps": [{"name": e["epp"], "requests": e["requests"],
                      "share_of_pool": e["share_of_pool"],
                      "role": ("active" if e["epp"] == active and e["epp"] else
                               "spare" if e["epp"] else "unnamed")} for e in epps],
            "active_epp": active,
            "share_of_all_traffic": (round(pool_total / total, 4) if pool_total and total
                                     else (0.0 if pool_total == 0 else None)),
            "servers": count, "server_label": label, "server_label_how": label_how,
            "advice": (f"declared as pool {did}; keep watching it" if did else
                       "not declared: a possible pool. Watching it widens the daily reads, "
                       "so it needs your go (A6) and an entry in cluster.yaml"),
        })
    return {"day": day, "namespaces": namespaces, "pools": proposals,
            "epps_with_no_pool": no_pool, "server_groups": {
                ns: {str(k): v for k, v in g.items()} for ns, g in sorted(servers.items())},
            "problems": problems}
