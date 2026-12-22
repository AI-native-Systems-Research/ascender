"""Each EPP's endpoint list (issue 177 step 1) and the pool members and
provisional pools built from them (issue 177 step 2)."""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional, Sequence

from detectors.core.replies import CLUSTER, Question, Reply, ReplyNotRecorded
from detectors.core.scope import Cluster, name_stem, safe_pool_id
from detectors.core.traffic.questions import (ENDPOINTS_LABEL, ENDPOINTS_QUERY, EPP_LABEL,
                                              POOL_NAME_LABEL, Source, _fmt, read_rows)


# --------------------------------------------------------------------------- #
# Each EPP's endpoint list (issue 177 step 1, watch only)
#
# The servers each EPP routes to, per InferencePool, as the EPP's own
# per-endpoint gauge reports them. The daily check says what shape the
# names have (pod names, pod names with a rank suffix, IP addresses), so the
# owner can check on the real cluster that the names map to pods (step 1).
# On a day whose carry says so, they decide each pool's members (step 2,
# "Pool members from the endpoint lists" below).
# --------------------------------------------------------------------------- #

#: The label that names one endpoint (a server the EPP routes to).
ENDPOINT_LABEL = "model_server_endpoint"
ENDPOINTS_SCHEMA = "epp-endpoints/1"
#: The shapes an endpoint name can have (endpoint_shape), in the order the
#: daily check lists them.
ENDPOINT_SHAPES = ("pod", "pod_rank", "ip_port", "other")
ENDPOINTS_NOT_RECORDED = ("not recorded this day (the question is asked from recording.yaml's "
                          "endpoint_lists_from on)")
ENDPOINTS_LIVE = "not read in a live run: only a recorded day holds the endpoint lists"

_SHAPE_MANY = {"pod": "pod names", "pod_rank": "pod names with a rank suffix",
               "ip_port": "IP addresses", "other": "other names"}
_SHAPE_ONE = {"pod": "a pod name", "pod_rank": "a pod name with a rank suffix",
              "ip_port": "an IP address", "other": "another kind of name"}
_IPV4 = re.compile(r"(25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})(\.(25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})){3}"
                   r"(:[0-9]{1,5})?")
_IPV6 = re.compile(r"\[[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*\](:[0-9]{1,5})?|"
                   r"[0-9A-Fa-f]*:[0-9A-Fa-f]*:[0-9A-Fa-f:.]*")
#: A Kubernetes object name (DNS-1123 subdomain), as a pod name is.
_K8S_NAME = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*")
_RANK = re.compile(r"(.+)-rank-(0|[1-9][0-9]*)")


def endpoints_question(moment: Optional[str]) -> Question:
    """The endpoint-list question, instant at `moment` (tool "extra", pool
    "_cluster", the recorder's label)."""
    return Question(tool="extra", label=ENDPOINTS_LABEL, query=ENDPOINTS_QUERY, kind="instant",
                    time=moment, pool=CLUSTER)


def _k8s_name(name: str) -> bool:
    return len(name) <= 253 and _K8S_NAME.fullmatch(name) is not None


def endpoint_shape(name: str) -> str:
    """What one endpoint name looks like, the first that fits:

      ip_port   an IPv4 or IPv6 address, with or without a port
                (192.0.2.10:8000, [2001:db8::5]:8000)
      pod_rank  a pod name with a rank suffix, <pod>-rank-<n> (data
                parallel: one pod serves several ranks)
      pod       a Kubernetes object name, as a pod name is (a StatefulSet's
                pod, decode-0, is a pod name too)
      other     anything else"""
    if _IPV4.fullmatch(name) or _IPV6.fullmatch(name):
        return "ip_port"
    m = _RANK.fullmatch(name)
    if m and _k8s_name(m.group(1)):
        return "pod_rank"
    if _k8s_name(name):
        return "pod"
    return "other"


def parse_endpoint_lists(rows: Iterable[tuple[Mapping[str, str], Optional[float]]]
                         ) -> list[dict[str, Any]]:
    """The ENDPOINTS_QUERY rows, one entry per (namespace, InferencePool,
    EPP pod, EPP app label value): {"namespace", "inference_pool",
    "epp_pod", "epp_app", "endpoints": sorted names}. A label a row does not
    carry is "". A row with no endpoint name is skipped."""
    out: dict[tuple[str, str, str, str], set[str]] = {}
    for labels, _value in rows:
        ep = labels.get(ENDPOINT_LABEL) or ""
        if not ep:
            continue
        key = (labels.get("namespace") or "", labels.get(POOL_NAME_LABEL) or "",
               labels.get("pod") or "", labels.get(EPP_LABEL) or "")
        out.setdefault(key, set()).add(ep)
    return [{"namespace": k[0], "inference_pool": k[1], "epp_pod": k[2], "epp_app": k[3],
             "endpoints": sorted(v)} for k, v in sorted(out.items())]


def _shape_words(names: Sequence[str]) -> tuple[dict[str, int], dict[str, str], str]:
    """({shape: count}, {shape: an example}, the words) for one EPP's names."""
    counts: dict[str, int] = {}
    examples: dict[str, str] = {}
    for n in names:
        s = endpoint_shape(n)
        counts[s] = counts.get(s, 0) + 1
        examples.setdefault(s, n)
    order = [s for s in ENDPOINT_SHAPES if s in counts]
    total = len(names)
    eg = ", ".join(examples[s] for s in order)
    if total == 1:
        words = f"1 endpoint, {_SHAPE_ONE[order[0]]} ({eg})"
    elif len(order) == 1:
        words = f"{total} endpoints, all {_SHAPE_MANY[order[0]]} (for example {eg})"
    else:
        parts = ", ".join(f"{counts[s]} {_SHAPE_MANY[s] if counts[s] != 1 else _SHAPE_ONE[s]}"
                          for s in order)
        words = f"{total} endpoints: {parts} (for example {eg})"
    return {s: counts[s] for s in order}, {s: examples[s] for s in order}, words


def endpoint_report(source: Source, cluster_block: Mapping[str, Any]) -> dict[str, Any]:
    """Each EPP the traffic check saw (`cluster_block`, check_traffic's
    "cluster" part), with the endpoint list it gave and the shape of the
    names. Watch only: it changes no pool and no check.

    `source` is the reply to ENDPOINTS_QUERY. A reply that is not there or
    failed is never read as "no endpoint list": the report then says why
    and names no EPP.

    An entry of the list is matched to an EPP of the same namespace by the
    EPP's own labels: on a pods-form day by its pod (one of the router's
    pods), else by its app label value (the EPP's name on a legacy day). An
    entry with neither label goes by its InferencePool: the EPPs that
    report it (on a legacy day, only one with no app label). An entry that
    matches no EPP is listed on its own ("unmatched")."""
    base = {"schema": ENDPOINTS_SCHEMA, "query": ENDPOINTS_QUERY}
    rows, why = read_rows(source)
    if rows is None:
        if isinstance(source, ReplyNotRecorded):
            words = ENDPOINTS_NOT_RECORDED
        elif isinstance(source, Reply):
            words = f"the question failed: {source.error or 'no detail'}"
        else:
            words = why
        return {**base, "status": why, "why": words, "lists": [], "epps": [], "unmatched": []}
    lists = parse_endpoint_lists(rows)
    epps = [e for e in cluster_block.get("epps") or [] if isinstance(e, Mapping)]
    pods_form = cluster_block.get("form") == "pods"
    router_pods = {(r.get("namespace"), r.get("name")): set(r.get("pods") or [])
                   for r in cluster_block.get("routers") or [] if isinstance(r, Mapping)}

    def match(entry: Mapping[str, Any]) -> list[int]:
        ns = entry["namespace"]
        here = [i for i, e in enumerate(epps) if e.get("namespace") == ns]
        if pods_form and entry["epp_pod"]:
            return [i for i in here
                    if entry["epp_pod"] in router_pods.get((ns, epps[i].get("name")), set())]
        if entry["epp_app"]:
            return [i for i in here if epps[i].get("name") == entry["epp_app"]]
        return [i for i in here
                if (pods_form or not epps[i].get("name") or not entry["epp_pod"])
                and entry["inference_pool"] in (epps[i].get("inference_pools") or [])]

    got: dict[int, list[Mapping[str, Any]]] = {i: [] for i in range(len(epps))}
    unmatched: list[dict[str, Any]] = []
    for entry in lists:
        hits = match(entry)
        for i in hits:
            got[i].append(entry)
        if not hits:
            who = "".join([f", EPP pod {entry['epp_pod']}" if entry["epp_pod"] else "",
                           f", app {entry['epp_app']}" if entry["epp_app"] else ""])
            n = len(entry["endpoints"])
            unmatched.append({**entry, "words": (
                f"Endpoint list from no EPP the traffic check saw: InferencePool "
                f"{entry['inference_pool'] or '(no name)'} in namespace "
                f"{entry['namespace'] or '(no namespace)'} ({n} endpoint{'s' if n != 1 else ''}"
                f"{who}).")})
    out_epps: list[dict[str, Any]] = []
    for i, e in enumerate(epps):
        name = str(e.get("display") or e.get("name") or "(no name)")
        ns = str(e.get("namespace") or "")
        ips = sorted(set(e.get("inference_pools") or [])
                     | {x["inference_pool"] for x in got[i] if x["inference_pool"]})
        where = f"{ns}; InferencePool {', '.join(ips)}" if ips else f"{ns}; no InferencePool"
        names = sorted({n for x in got[i] for n in x["endpoints"]})
        item: dict[str, Any] = {"namespace": ns, "epp": name, "inference_pools": ips,
                                "endpoints": len(names)}
        if not names:
            item.update(state="no_list", shapes={}, examples={},
                        words=f"{name} ({where}): gave no endpoint list.")
        else:
            shapes, examples, words = _shape_words(names)
            item.update(state="listed", shapes=shapes, examples=examples,
                        words=f"{name} ({where}): {words}.")
        out_epps.append(item)
    return {**base, "status": "ok", "why": None, "lists": lists, "epps": out_epps,
            "unmatched": unmatched}


# --------------------------------------------------------------------------- #
# Pool members from the endpoint lists (issue 177 step 2)
#
# The attribution chain: pod -> InferencePool (the EPP's endpoint list) ->
# pool (cluster.yaml, a placement, or a provisional pool). Endpoint names
# are used only when they are pod names (a rank suffix is dropped). An
# InferencePool whose names are IP addresses or other names has no usable
# list: its pool keeps today's label-based rules. No pod is read.
# --------------------------------------------------------------------------- #

#: The endpoint shapes that name a pod.
POD_SHAPES = ("pod", "pod_rank")


def endpoint_pod(name: str) -> Optional[str]:
    """The pod an endpoint name stands for (a rank suffix dropped), or None
    when the name is not a pod name."""
    shape = endpoint_shape(name)
    if shape == "pod":
        return name
    if shape == "pod_rank":
        m = _RANK.fullmatch(name)
        return m.group(1) if m else None
    return None


def endpoint_servers_by_ip(rows: Iterable[tuple[Mapping[str, str], Optional[float]]]
                           ) -> dict[tuple[str, str], dict[str, Any]]:
    """(namespace, InferencePool) -> {"state", "servers", "shapes", "why"}
    from the ENDPOINTS_QUERY rows: the union of the endpoints every EPP pod
    listed for the InferencePool that day.

      usable    every name is a pod name (with or without a rank suffix):
                `servers` is the sorted pods, `why` None
      unusable  some name is an IP address or another kind of name:
                `servers` is [], `why` says which

    An entry with no InferencePool name is not attributed. Pure."""
    names: dict[tuple[str, str], set[str]] = {}
    for entry in parse_endpoint_lists(rows):
        if not entry["inference_pool"]:
            continue
        names.setdefault((entry["namespace"], entry["inference_pool"]), set()).update(
            entry["endpoints"])
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for key, ns in sorted(names.items()):
        shapes: dict[str, int] = {}
        for n in ns:
            sh = endpoint_shape(n)
            shapes[sh] = shapes.get(sh, 0) + 1
        shapes = {sh: shapes[sh] for sh in ENDPOINT_SHAPES if sh in shapes}
        bad = [sh for sh in shapes if sh not in POD_SHAPES]
        if bad:
            out[key] = {"state": "unusable", "servers": [], "shapes": shapes,
                        "why": "its endpoint names are "
                               + " and ".join(_SHAPE_MANY[sh] for sh in bad)
                               + ", not pod names"}
        else:
            out[key] = {"state": "usable", "shapes": shapes, "why": None,
                        "servers": sorted({p for p in (endpoint_pod(n) for n in ns) if p})}
    return out


def _servers_from_lists(pool_id: str, own: Sequence[tuple[str, str]],
                        prov: Sequence[tuple[str, str]],
                        placements: Mapping[tuple[str, str], Mapping[str, Any]],
                        facts: Mapping[tuple[str, str], Any],
                        lists: Mapping[tuple[str, str], Mapping[str, Any]]) -> dict[str, Any]:
    """A block's `servers_from` keys: "endpoint_lists" with the union of the
    servers of every InferencePool of the pool seen today, when each one's
    list is usable; else "label" with the reason. All or nothing: a partial
    list would count too few servers.

    The pool's InferencePools are the ones placed in it (`own`: rule a, b,
    c or carried). An unplaced one it runs on provisionally (`prov`, rule d)
    counts only when it is the only one and the pool is its only candidate:
    rule d gives every unplaced InferencePool in the namespace the same
    candidates, so with two of them, or two candidate pools, nothing says
    which servers are this pool's (by label, as before)."""
    if prov and (len(prov) > 1
                 or list(placements[prov[0]].get("candidates") or []) != [pool_id]):
        return {"servers_from": "label",
                "servers_why": ("cannot tell which unplaced InferencePool is the pool's ("
                                + _fmt(sorted(k[1] for k in prov)) + ")")}
    seen = [k for k in [*own, *prov] if k in facts]
    if not seen:
        return {"servers_from": "label",
                "servers_why": "no InferencePool of the pool was seen today"}
    servers: set[str] = set()
    bad: list[str] = []
    for k in seen:
        e = lists.get(k)
        if e is None:
            bad.append(f"no EPP gave an endpoint list for InferencePool {k[1]}")
        elif e["state"] != "usable":
            bad.append(f"InferencePool {k[1]}: {e['why']}")
        else:
            servers |= set(e["servers"])
    if bad:
        return {"servers_from": "label", "servers_why": "; ".join(bad)}
    return {"servers_from": "endpoint_lists", "endpoint_servers": sorted(servers)}


def provisional_pools(cluster: Cluster, placements: Mapping[tuple[str, str], Mapping[str, Any]],
                      facts: Mapping[tuple[str, str], Mapping[str, Any]],
                      lists: Mapping[tuple[str, str], Mapping[str, Any]],
                      carry: Optional[Mapping[str, Any]], day: Optional[str]
                      ) -> tuple[dict[tuple[str, str], dict[str, Any]],
                                 dict[tuple[str, str], str]]:
    """({(namespace, InferencePool): {"pool", "since"}}, {(namespace,
    InferencePool): why it is not watched}).

    An InferencePool is watched as a provisional pool when it carries
    traffic, is not placed (rule d with no candidate pool, or waiting its
    one day for a pool that may take it over), its namespace
    holds a declared pool, its name stem matches no declared pool's
    InferencePool (one match: pick-up adds it to that pool; several: which
    one is the owner's call, issue 177 Rule 3), and its endpoint list is
    usable (else nothing scopes it). A namespace with no declared pool
    is never widened to: watching it widens the daily reads, which needs
    the standing rule's cluster-change step or the owner (A6, A7).

    Its name: the one the carry gave it (kept while it is quiet), else one
    made from the InferencePool's name, else from namespace and name when
    that clashes with a declared pool or another provisional one. Never
    written to cluster.yaml. Pure."""
    known = {k: v for k, v in ((carry or {}).get("provisional_pools") or {}).items()
             if isinstance(v, Mapping) and v.get("pool")}
    owner_of = {str(v["pool"]): k for k, v in known.items()}
    declared = set(cluster.pool_ids())
    taken: set[str] = set()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    why: dict[tuple[str, str], str] = {}

    def free(pid: Optional[str], name: str) -> bool:
        return bool(pid) and pid not in declared and pid not in taken \
            and owner_of.get(str(pid), name) == name

    wanted = []
    for key in sorted(placements):
        pl = placements[key]
        f = facts.get(key)
        if pl.get("rule") not in ("d", "waiting") or f is None \
                or not ((f.get("traffic") or 0) > 0) or pl.get("candidates"):
            continue
        ns, ip = key
        here = cluster.pools_in_namespace(ns)
        if not here:
            why[key] = (f"no declared pool is in namespace {ns}; watching it widens the daily "
                        "reads, which needs the standing rule's cluster-change step or the "
                        "owner's go (decisions A6, A7)")
            continue
        same = sorted({p.id for p in here
                       if any(name_stem(x) == name_stem(ip) for x in p.inference_pools)})
        if len(same) == 1:
            why[key] = (f"its name stem matches pool {same[0]}'s InferencePool, so pick-up "
                        "adds it to that pool")
            continue
        if len(same) > 1:
            why[key] = (f"its name stem matches several pools' InferencePools ({', '.join(same)}): "
                        "which one is your call")
            continue
        e = lists.get(key)
        if e is None:
            why[key] = "no EPP gave an endpoint list for it, so nothing can scope it"
            continue
        if e.get("state") != "usable":
            why[key] = f"its endpoint list is not usable ({e.get('why')})"
            continue
        wanted.append(key)
    # Names the carry gave first, so a new InferencePool never takes one.
    for key in sorted(wanted, key=lambda k: (f"{k[0]}/{k[1]}" not in known, k)):
        ns, ip = key
        name = f"{ns}/{ip}"
        prev = known.get(name) or {}
        pid = prev.get("pool") if free(prev.get("pool"), name) else None
        if pid is None:
            pid = next((c for c in (safe_pool_id(ip), safe_pool_id(f"{ns}-{ip}"))
                        if free(c, name)), None)
        if pid is None:
            why[key] = ("its name clashes with a declared pool or another provisional pool, "
                        "so it gets no provisional pool")
            continue
        taken.add(pid)
        out[key] = {"pool": pid, "since": prev.get("since") or day}
    return out, why
