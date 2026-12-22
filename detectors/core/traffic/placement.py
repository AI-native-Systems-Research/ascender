"""The pods form: router identity, InferencePool placement and the carry
file (carry_of, day_carry, carry_from_previous), which the recorder and
ascender/changes/placed.py read."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

from detectors.core.scope import Cluster, Pool
from detectors.core.traffic.questions import (CARRIED_RULES, CARRY_FILE, CARRY_SCHEMA, EPP_LABEL,
                                              GATEWAY_LABEL, IDENTITY_LABEL, MODEL_LABEL,
                                              PODS_CHECK, POOL_NAME_LABEL, RULE_SOURCE,
                                              _DEPLOYMENT_POD, _STATEFULSET_POD, _fmt)


# --------------------------------------------------------------------------- #
# The pods form (router facts, Step 0)
# --------------------------------------------------------------------------- #
#
# A day that recorded POD_TRAFFIC_QUERY is checked in the pods form. Routers
# are told apart by their pods, not by names or labels: a router is a
# Deployment (or a StatefulSet, or a lone pod) found from its pod names
# (router_identity). Its InferencePools come from its pods' ready-servers
# rows (parse_pod_ips). Each InferencePool is placed in a pool by a rule
# that can be checked in the data (place_inference_pools), and the history
# the rules need comes from the day's frozen carry (carry_of), never from
# when a day was recorded. A pool's EPP rules stop only when there is no
# router data: no traffic reply, no which-pool reply, or no router of the
# pool carried traffic.


def _plus(old: Optional[float], new: Optional[float]) -> Optional[float]:
    """Add two request counts; missing is never zero."""
    return None if old is None or new is None else old + new


def router_identity(pod: str) -> tuple[str, str, str]:
    """(name, kind, named_by) of the router a pod belongs to. The first that
    fits wins:

      1. a Deployment's pod, <name>-<ReplicaSet hash>-<suffix>, in the
         letters Kubernetes uses for both: ("router-v2", "deployment",
         "pod_name") for router-v2-6fd477d685-4njlx
      2. a StatefulSet's pod, <name>-<ordinal>: ("epp-a", "statefulset",
         "ordinal") for epp-a-1
      3. the pod alone: (pod, "pod", "pod_alone"). Splitting one router's
         replicas is a safe mistake; merging two routers is not.

    The scrape job, the gateway label and the app label are never used: a
    job or a gateway can span the old and the new router."""
    m = _DEPLOYMENT_POD.fullmatch(pod)
    if m:
        return m.group(1), "deployment", "pod_name"
    m = _STATEFULSET_POD.fullmatch(pod)
    if m:
        return m.group(1), "statefulset", "ordinal"
    return pod, "pod", "pod_alone"


def parse_pod_traffic(rows: Iterable[tuple[Mapping[str, str], Optional[float]]], *,
                      default_namespace: Optional[str] = None) -> dict[str, dict]:
    """The POD_TRAFFIC_QUERY rows, as {"pods": {(namespace, pod): entry},
    "apps": {(namespace, app name): entry}}.

    A row with a `pod` goes under its pod. A row with no `pod` (an older
    build) goes under its app label value, "" when it has none either.
    Each entry is {"traffic", "apps", "models"}: the requests summed over
    the rows (None when any part is not a number: missing, never 0), the
    app label values seen, and the requests per served name
    (target_model_name; a row with no such label counts in "traffic"
    only)."""
    pods: dict[tuple[str, str], dict[str, Any]] = {}
    apps: dict[tuple[str, str], dict[str, Any]] = {}
    for labels, value in rows:
        ns = labels.get("namespace") or default_namespace or ""
        pod = labels.get("pod") or ""
        app = labels.get(EPP_LABEL) or ""
        if pod:
            e = pods.setdefault((ns, pod), {"traffic": 0.0, "apps": set(), "models": {}})
        else:
            e = apps.setdefault((ns, app), {"traffic": 0.0, "apps": set(), "models": {}})
        if app:
            e["apps"].add(app)
        e["traffic"] = _plus(e["traffic"], value)
        model = labels.get(MODEL_LABEL)
        if model:
            e["models"][model] = _plus(e["models"].get(model, 0.0), value)
    return {"pods": pods, "apps": apps}


def parse_pod_ips(rows: Iterable[tuple[Mapping[str, str], Optional[float]]], *,
                  default_namespace: Optional[str] = None,
                  pool_label: str = POOL_NAME_LABEL) -> dict[str, dict]:
    """The which-pool rows, as {"pods": {(namespace, pod): entry},
    "apps": {(namespace, app name): {InferencePools}}}.

    Rows with a `pod` are the ready-servers rows (EPP_POOL_FALLBACK_QUERY,
    every label kept): each pod's InferencePools with their ready server
    count (the largest value seen; None when no value is a number), and the
    app, job and gateway label values it carries (recorded only). Rows with
    no `pod` are the std-dev rows (EPP_POOL_QUERY), by app label value: the
    fallback for a router whose pods are not in the ready-servers rows."""
    pods: dict[tuple[str, str], dict[str, Any]] = {}
    apps: dict[tuple[str, str], set[str]] = {}
    for labels, value in rows:
        ns = labels.get("namespace") or default_namespace or ""
        pod = labels.get("pod") or ""
        ip = labels.get(pool_label) or ""
        app = labels.get(EPP_LABEL) or ""
        if pod:
            e = pods.setdefault((ns, pod), {"ips": {}, "apps": set(), "jobs": set(),
                                            "gateways": set()})
            if app:
                e["apps"].add(app)
            if labels.get(IDENTITY_LABEL):
                e["jobs"].add(labels[IDENTITY_LABEL])
            if labels.get(GATEWAY_LABEL):
                e["gateways"].add(labels[GATEWAY_LABEL])
            if ip:
                old = e["ips"].get(ip)
                e["ips"][ip] = value if old is None else (old if value is None else max(old, value))
        elif app and ip:
            apps.setdefault((ns, app), set()).add(ip)
    return {"pods": pods, "apps": apps}


RouterKey = tuple[str, str, str]      # (namespace, kind, name)
_POD_KINDS = ("deployment", "statefulset", "pod")


def _pod_routers(ptraffic: Mapping[str, Any], pips: Mapping[str, Any]
                 ) -> dict[RouterKey, dict[str, Any]]:
    """Every router seen that day, from both replies: its pods, traffic (the
    sum of its pods'; a pod seen only in the ready-servers rows adds 0),
    requests per served name, InferencePools and recorded labels."""
    routers: dict[RouterKey, dict[str, Any]] = {}

    def new(ns: str, name: str, kind: str, named_by: str) -> dict[str, Any]:
        return {"namespace": ns, "deployment": name, "kind": kind, "named_by": named_by,
                "pods": set(), "pod_apps": {}, "apps": set(), "traffic": 0.0, "basis": set(),
                "models": {}, "ips": {}, "ip_source": None, "jobs": set(), "gateways": set()}

    for ns, pod in sorted(set(ptraffic["pods"]) | set(pips["pods"])):
        name, kind, named_by = router_identity(pod)
        r = routers.setdefault((ns, kind, name), new(ns, name, kind, named_by))
        r["pods"].add(pod)
        seen: set[str] = set()
        t = ptraffic["pods"].get((ns, pod))
        if t is not None:
            r["traffic"] = _plus(r["traffic"], t["traffic"])
            for m, v in t["models"].items():
                r["models"][m] = _plus(r["models"].get(m, 0.0), v)
            r["basis"].add("requests")
            seen |= t["apps"]
        else:
            r["basis"].add("no_request_series")
        i = pips["pods"].get((ns, pod))
        if i is not None:
            for ip, ready in i["ips"].items():
                old = r["ips"].get(ip)
                r["ips"][ip] = ready if old is None else (old if ready is None else max(old, ready))
            seen |= i["apps"]
            r["jobs"] |= i["jobs"]
            r["gateways"] |= i["gateways"]
        r["pod_apps"][pod] = seen
        r["apps"] |= seen
    for (ns, app), t in sorted(ptraffic["apps"].items()):
        kind = "app_label" if app else "unknown"
        r = routers.setdefault((ns, kind, app), new(ns, app, kind, kind))
        r["traffic"] = _plus(r["traffic"], t["traffic"])
        for m, v in t["models"].items():
            r["models"][m] = _plus(r["models"].get(m, 0.0), v)
        r["basis"].add("requests")
        r["apps"] |= t["apps"]
    for r in routers.values():
        if r["ips"]:
            r["ip_source"] = "ready_endpoints"
            continue
        found: set[str] = set()
        for a in sorted(r["apps"]):
            found |= pips["apps"].get((r["namespace"], a)) or set()
        if found:
            r["ips"] = {ip: None for ip in sorted(found)}
            r["ip_source"] = "std_dev_by_app_label"
    return routers


def _display_names(routers: Mapping[RouterKey, Mapping[str, Any]]
                   ) -> dict[RouterKey, tuple[str, str]]:
    """{router: (display name, name basis)}. A router keeps its pods' app
    label value as its name when every pod carries exactly that one value,
    no other router in the namespace carries it that day, and it is not
    another router's Deployment name: then a labelled pool reads exactly as
    before. Else the name is the Deployment's (the StatefulSet's, the
    pod's). When two names in a namespace still clash, every router there
    goes by its Deployment name."""
    by_ns: dict[str, list[RouterKey]] = {}
    for k in routers:
        by_ns.setdefault(k[0], []).append(k)
    out: dict[RouterKey, tuple[str, str]] = {}
    for ns, keys in sorted(by_ns.items()):
        keys = sorted(keys)
        owners: dict[str, set[RouterKey]] = {}
        workloads: dict[str, set[RouterKey]] = {}
        for k in keys:
            for a in routers[k]["apps"]:
                owners.setdefault(a, set()).add(k)
            if k[1] in _POD_KINDS:
                workloads.setdefault(k[2], set()).add(k)
        names: dict[RouterKey, tuple[str, str]] = {}
        for k in keys:
            r = routers[k]
            if k[1] == "app_label":
                names[k] = (k[2], "app_label")
                continue
            if k[1] == "unknown":
                names[k] = (f"{ns}/(no pod or app name)", "none")
                continue
            values = list(r["pod_apps"].values())
            one = {a for v in values for a in v}
            if values and len(one) == 1 and all(len(v) == 1 for v in values):
                app = next(iter(one))
                if owners.get(app) == {k} and not (workloads.get(app, set()) - {k}):
                    names[k] = (app, "app_label")
                    continue
            names[k] = (k[2], k[1])
        if len({n for n, _b in names.values()}) < len(names):
            for k in keys:
                if k[1] in _POD_KINDS:
                    names[k] = (k[2], k[1])
            counts: dict[str, int] = {}
            for n, _b in names.values():
                counts[n] = counts.get(n, 0) + 1
            for k in keys:
                if k[1] in _POD_KINDS and counts[names[k][0]] > 1:
                    names[k] = (f"{k[2]} ({k[1]})", k[1])
        out.update(names)
    return out


def _routers_and_names(traffic_rows: Optional[Iterable], pool_rows: Optional[Iterable], *,
                       default_namespace: Optional[str] = None
                       ) -> tuple[dict[RouterKey, dict[str, Any]],
                                  dict[RouterKey, tuple[str, str]]]:
    """(routers, display names) from a pods-form day's rows: the one place
    the pods form finds and names its routers (the check and day_routers)."""
    ptraffic = parse_pod_traffic(traffic_rows or [], default_namespace=default_namespace)
    pips = parse_pod_ips(pool_rows or [], default_namespace=default_namespace)
    routers = _pod_routers(ptraffic, pips)
    return routers, _display_names(routers)


def day_routers(traffic_rows: Optional[Iterable], pool_rows: Optional[Iterable], *,
                default_namespace: Optional[str] = None) -> list[dict[str, Any]]:
    """Every router seen on a pods-form day, found and named as the traffic
    check finds and names it, with no cluster.yaml and no carry.

    traffic_rows  the rows of POD_TRAFFIC_QUERY's reply
    pool_rows     the rows of EPP_POOL_QUERY's and EPP_POOL_FALLBACK_QUERY's
                  replies, together

    Each router: {"namespace", "name", "name_basis", "kind", "deployment",
    "pods", "apps", "traffic", "inference_pools"}, sorted by namespace and
    name. `apps`: the app label values its rows carry. `traffic` is the sum
    of its pods' requests (a pod seen only in the which-pool rows adds 0;
    None when any part is not a number). `name_basis` "none" is a row with
    neither a pod nor an app label.

    A which-pool row with no pod (the std-dev rows never have one) makes no
    router of its own: it only gives InferencePools to a router that
    carries its app label."""
    routers, names = _routers_and_names(traffic_rows, pool_rows,
                                        default_namespace=default_namespace)
    return [{"namespace": rk[0], "name": names[rk][0], "name_basis": names[rk][1],
             "kind": rk[1], "deployment": routers[rk]["deployment"],
             "pods": sorted(routers[rk]["pods"]), "apps": sorted(routers[rk]["apps"]),
             "traffic": routers[rk]["traffic"], "inference_pools": sorted(routers[rk]["ips"])}
            for rk in sorted(routers, key=lambda rk: (rk[0], names[rk][0]))]


def _ip_facts(routers: Mapping[RouterKey, Mapping[str, Any]]
              ) -> dict[tuple[str, str], dict[str, Any]]:
    """(namespace, InferencePool) -> what placement needs: its routers, its
    traffic (the sum of its routers'; None when any is missing), its ready
    server count (the largest its routers' pods report; None when not
    known), and the names it served (target_model_name with requests)."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for k in sorted(routers):
        r = routers[k]
        for ip, ready in sorted(r["ips"].items()):
            f = out.setdefault((r["namespace"], ip), {"routers": [], "traffic": 0.0, "ready": None,
                                                      "models": {}})
            f["routers"].append(k)
            f["traffic"] = _plus(f["traffic"], r["traffic"])
            if ready is not None:
                f["ready"] = ready if f["ready"] is None else max(f["ready"], ready)
            for m, v in r["models"].items():
                f["models"][m] = _plus(f["models"].get(m, 0.0), v)
    for f in out.values():
        f["served_models"] = sorted(m for m, v in f["models"].items() if v is not None and v > 0)
        f["models_complete"] = all(v is not None for v in f["models"].values())
    return out


def _served_check(facts: Mapping[str, Any], pool: Pool, carry: Mapping[str, Any]
                  ) -> tuple[bool, str]:
    """Check 2 in Step 0: the InferencePool served exactly the names the
    pool served on the last stored day (else cluster.yaml's `model`). Model
    files are not read in Step 0."""
    served = sorted(facts.get("served_models") or [])
    last = (carry.get("served_models") or {}).get(pool.id) or {}
    if last.get("models"):
        ref, where = sorted(last["models"]), f"as on {last.get('day') or 'the last stored day'}"
    elif pool.model:
        ref, where = [pool.model], "as cluster.yaml's model says"
    else:
        return False, (f"pool {pool.id} has no served name to compare with (none measured, and "
                       "no model in cluster.yaml)")
    if not facts.get("models_complete", True):
        return False, "the requests of some served names are missing"
    if not served:
        return False, f"its routers report no served name ({MODEL_LABEL}) with requests"
    if served == ref:
        return True, f"served {_fmt(served)} {where}"
    return False, f"served {_fmt(served)}, not {_fmt(ref)} ({where})"


def _ready_check(facts: Mapping[str, Any], pool: Pool, carry: Mapping[str, Any]
                 ) -> tuple[bool, str]:
    """Check 3: its ready servers fit the pool (no more than the larger of
    `expected_servers` and the pool's ready count on the last stored day)."""
    n = facts.get("ready")
    refs: list[int] = []
    if pool.expected_servers is not None:
        refs.append(int(pool.expected_servers))
    last = (carry.get("ready_servers") or {}).get(pool.id) or {}
    if last.get("count") is not None:
        refs.append(int(last["count"]))
    if n is None:
        return False, "its ready server count is not known"
    if not refs:
        return False, (f"pool {pool.id}'s server count is not known (no expected_servers, no "
                       "count from the last stored day)")
    if n <= max(refs):
        return True, f"{n:g} ready <= {max(refs)}"
    return False, f"{n:g} ready > {max(refs)}"


def place_inference_pools(cluster: Cluster, ip_facts: Mapping[tuple[str, str], Mapping[str, Any]],
                          carry: Optional[Mapping[str, Any]] = None, *,
                          day: Optional[str] = None) -> dict[tuple[str, str], dict[str, Any]]:
    """Place each InferencePool seen that day (and each cluster.yaml names)
    in a pool. The first rule that fits wins:

      a        cluster.yaml names it
      carried  the carry placed it (by a, b, c, an answer or the seed) in a
               pool still declared in its namespace
      b        checks 1 to 4 pass
      c        its namespace holds several pools; exactly one of them lost
               an InferencePool that served on the last stored day, and
               checks 2 and 3 pass against that pool
      waiting  b or c would pass, but the old InferencePool still carried
               traffic today; one day only
      d        none of these: not placed. Each pool in the namespace that
               lost its router since the last stored day is a candidate,
               and runs on it provisionally.

    The checks: 1 the namespace holds one declared pool; 2 it served the
    same names as the pool on the last stored day (else cluster.yaml's
    model); 3 its ready servers fit the pool; 4 the pool has a server label,
    or one of the pool's InferencePools that served on the last stored day
    carries none today. The pairing guard: when more new InferencePools
    qualify by replacement than the pool has stopped ones, none is placed
    that way.

    `ip_facts` is {(namespace, name): {"traffic", "ready", "served_models",
    "models_complete"}}; a name not in it carried no traffic. Returns
    {(namespace, name): {"pool", "rule", "source", "confirmed", "why",
    "placed_on", "candidates", "waiting_for"}}. Pure."""
    carry = carry or {}
    placed_before = carry.get("inference_pools") or {}
    waiting_before = carry.get("waiting") or {}
    serving_before = carry.get("serving_ips") or {}
    history = bool(serving_before)
    ns_of = {p.id: p.namespace for p in cluster.pools}
    explicit = {(p.namespace, ip): p.id for p in cluster.pools for ip in p.inference_pools}

    def entry(pool: Optional[str], rule: str, why: str, placed_on: Optional[str] = day,
              **extra: Any) -> dict[str, Any]:
        return {"pool": pool, "rule": rule, "source": RULE_SOURCE[rule],
                "confirmed": rule == "a", "why": why, "placed_on": placed_on, **extra}

    def traffic_today(key: tuple[str, str]) -> Optional[float]:
        return (ip_facts.get(key) or {}).get("traffic", 0.0) if key in ip_facts else 0.0

    def split(k: str) -> tuple[str, str]:
        ns, _, ip = k.partition("/")
        return ns, ip

    served_last: dict[str, list[tuple[str, str]]] = {}
    for k, e in serving_before.items():
        if e.get("pool") and (e.get("traffic") or 0) > 0:
            served_last.setdefault(e["pool"], []).append(split(k))
    stopped = {pid: sorted(k for k in ks if traffic_today(k) == 0)
               for pid, ks in served_last.items()}
    still = {pid: sorted(k for k in ks if traffic_today(k) != 0)
             for pid, ks in served_last.items()}

    out: dict[tuple[str, str], dict[str, Any]] = {}
    for key, pid in sorted(explicit.items()):
        out[key] = entry(pid, "a", f"cluster.yaml names it for pool {pid}")
    pending: dict[str, list[tuple[tuple[str, str], str, str]]] = {}
    for key in sorted(ip_facts):
        if key in out:
            continue
        ns, ip = key
        name = f"{ns}/{ip}"
        prev = placed_before.get(name) or {}
        if prev.get("rule") in CARRIED_RULES and prev.get("pool") in ns_of \
                and ns_of[prev["pool"]] == ns:
            out[key] = entry(prev["pool"], "carried",
                             f"placed in pool {prev['pool']} by rule {prev['rule']}"
                             + (f" on {prev['placed_on']}" if prev.get("placed_on") else ""),
                             placed_on=prev.get("placed_on"))
            continue
        facts = ip_facts[key]
        pools = cluster.pools_in_namespace(ns)
        if not pools:
            out[key] = entry(None, "d", f"no declared pool in namespace {ns}")
            continue
        checks = {p.id: (_served_check(facts, p, carry), _ready_check(facts, p, carry))
                  for p in pools}
        fits = [p for p in pools if checks[p.id][0][0] and checks[p.id][1][0]]

        def why_of(p: Pool, *more: str) -> str:
            return "; ".join([checks[p.id][0][1], checks[p.id][1][1], *more])

        if len(pools) == 1:
            p = pools[0]
            if p not in fits:
                out[key] = entry(None, "d", why_of(p))
            elif p.server_label is not None:
                out[key] = entry(p.id, "b", why_of(p, f"one pool in {ns}",
                                                   f"pool {p.id} has a server label"))
            elif stopped.get(p.id):
                gone = _fmt([ip2 for _n, ip2 in stopped[p.id]])
                pending.setdefault(p.id, []).append(
                    (key, "b", why_of(p, f"one pool in {ns}", f"{gone} carried none today")))
            elif still.get(p.id) and name not in waiting_before:
                old = _fmt([ip2 for _n, ip2 in still[p.id]])
                out[key] = entry(None, "waiting", why_of(p, f"{old} still carried traffic today"),
                                 waiting_for=p.id)
            elif name in waiting_before:
                out[key] = entry(None, "d", why_of(p, "it waited one day already, and pool "
                                                      f"{p.id}'s InferencePool still serves"))
            else:
                out[key] = entry(None, "d", why_of(
                    p, f"pool {p.id} has no server label, and none of its InferencePools "
                       "stopped carrying traffic" + ("" if history else
                                                     " (no earlier day to compare with)")))
            continue
        takeover = [p for p in fits if stopped.get(p.id)]
        if len(takeover) == 1:
            p = takeover[0]
            gone = _fmt([ip2 for _n, ip2 in stopped[p.id]])
            pending.setdefault(p.id, []).append(
                (key, "c", why_of(p, f"it takes over from {gone}, which carried none today")))
        elif not takeover and len(fits) == 1 and still.get(fits[0].id) \
                and name not in waiting_before:
            p = fits[0]
            old = _fmt([ip2 for _n, ip2 in still[p.id]])
            out[key] = entry(None, "waiting", why_of(p, f"{old} still carried traffic today"),
                             waiting_for=p.id)
        else:
            if len(takeover) > 1:
                why = f"pools {_fmt(sorted(p.id for p in takeover))} each lost an InferencePool"
            elif len(fits) > 1:
                why = f"pools {_fmt(sorted(p.id for p in fits))} each fit it"
            elif fits:
                why = f"pool {fits[0].id} fits it but lost no InferencePool"
            else:
                why = "; ".join(f"pool {p.id}: {why_of(p)}" for p in pools)
            out[key] = entry(None, "d", f"{len(pools)} pools in {ns}; {why}")
    for pid, items in sorted(pending.items()):
        if len(items) > len(stopped.get(pid) or []):
            names = _fmt(sorted(k[1] for k, _r, _w in items))
            for key, _rule, why in items:
                out[key] = entry(None, "d", f"{why}; but {len(items)} new InferencePools "
                                            f"({names}) for {len(stopped.get(pid) or [])} that "
                                            "stopped: cannot tell which replaces which")
        else:
            for key, rule, why in items:
                out[key] = entry(pid, rule, why)

    # Rule d: each pool that lost its router since the last stored day runs
    # on the unplaced InferencePool provisionally.
    def serving_now(pid: str) -> bool:
        return any(e["pool"] == pid and e["rule"] in ("a", "carried", "b", "c")
                   and traffic_today(k) != 0 for k, e in out.items())

    def had(pid: str) -> bool:
        if not history:
            return True
        return any((e.get("traffic") or 0) > 0 and (e.get("pool") == pid
                   or pid in (e.get("provisional_for") or [])) for e in serving_before.values())

    lost = {p.id for p in cluster.pools if not serving_now(p.id) and had(p.id)}
    for key, e in out.items():
        e.setdefault("candidates", [])
        e.setdefault("waiting_for", None)
        if e["rule"] != "d" or traffic_today(key) == 0:
            continue
        cands = [p for p in cluster.pools_in_namespace(key[0]) if p.id in lost]
        if len(cands) > 1:
            facts = ip_facts[key]
            fit = [p for p in cands if _served_check(facts, p, carry)[0]
                   and _ready_check(facts, p, carry)[0]]
            cands = fit or cands
        e["candidates"] = sorted(p.id for p in cands)
    return out


def _seed_carry(result: Mapping[str, Any], day: Optional[str],
                from_day: Optional[str]) -> dict[str, Any]:
    """The first pods day's carry, from the last legacy day's check result
    (or its discovery): its placements, and which InferencePools served."""
    disc = result.get("discovery") if isinstance(result.get("discovery"), Mapping) else result
    placed = {k: {"pool": p, "rule": "seed", "placed_on": from_day}
              for k, p in sorted((disc.get("inference_pools") or {}).items()) if p}
    serving: dict[str, dict[str, Any]] = {}
    for row in (result.get("cluster") or {}).get("epps") or []:
        for ip in row.get("inference_pools") or []:
            k = f"{row.get('namespace')}/{ip}"
            e = serving.setdefault(k, {"pool": (placed.get(k) or {}).get("pool"), "traffic": 0.0})
            e["traffic"] = _plus(e["traffic"], row.get("traffic"))
    return {"schema": CARRY_SCHEMA, "check": PODS_CHECK, "day": day, "from_day": from_day,
            "from_form": "legacy", "seed": {"from": "the last legacy day's discovery",
                                            "day": from_day},
            "inference_pools": placed, "waiting": {}, "serving_ips": dict(sorted(serving.items())),
            "main_routers": {pid: sorted(v) for pid, v in
                             sorted((disc.get("active_epps") or {}).items()) if v},
            "serving_routers": {}, "served_models": {}, "ready_servers": {},
            "pool_share": dict(sorted((disc.get("pool_share") or {}).items()))}


def empty_carry(day: Optional[str]) -> dict[str, Any]:
    """The carry of a pods day with no earlier stored day: no history."""
    return {"schema": CARRY_SCHEMA, "check": PODS_CHECK, "day": day, "from_day": None,
            "from_form": None, "seed": None, "inference_pools": {}, "waiting": {},
            "serving_ips": {}, "main_routers": {}, "serving_routers": {}, "served_models": {},
            "ready_servers": {}, "pool_share": {}}


def carry_of(result: Mapping[str, Any], carry: Optional[Mapping[str, Any]],
             day: Optional[str], *, from_day: Optional[str] = None) -> dict[str, Any]:
    """The frozen carry for `day` (schema traffic-carry/1): what the pods
    form needs from the last stored day, built from that day's check result
    and that day's own carry. Pure.

    A pods-form result gives its placements (a, b, c and carried; never a
    provisional one), the InferencePools waiting, which InferencePools
    served, each pool's main routers, served names and ready servers.
    Facts a day could not measure (a stopped or provisional pool) are kept
    from the older carry. A legacy result (or its discovery) seeds the
    carry: the first pods day starts from the last legacy day's
    placements.

    Provisional pools (issue 177 step 2): `provisional_pools`, {"ns/ip":
    {"pool", "since", "last_seen"}}, starts from the older carry (a quiet
    one keeps its name) and is updated from the rows that name one; an
    entry goes when its InferencePool is placed (a, b, c or carried, so
    also once cluster.yaml declares it). The key is written only when it
    holds an entry or the older carry had it. `scope_by_endpoints` is the
    day's own switch, never carried."""
    old = dict(carry or {})
    if from_day is None:
        from_day = old.get("day")
    if result.get("form") != "pods":
        return _seed_carry(result, day, from_day)
    rows = (result.get("cluster") or {}).get("inference_pools") or []
    placed = {k: dict(v) for k, v in (old.get("inference_pools") or {}).items()}
    prov_pools = {k: dict(v) for k, v in (old.get("provisional_pools") or {}).items()
                  if isinstance(v, Mapping)}
    waiting: dict[str, dict[str, Any]] = {}
    serving: dict[str, dict[str, Any]] = {}
    inputs = (result.get("cluster") or {}).get("inputs") or {}
    if inputs.get("traffic") != "ok" or inputs.get("epp_pools") != "ok":
        # A day with no router data measured nothing: keep the older facts.
        waiting = {k: dict(v) for k, v in (old.get("waiting") or {}).items()}
        serving = {k: dict(v) for k, v in (old.get("serving_ips") or {}).items()}
    for row in rows:
        k = f"{row['namespace']}/{row['name']}"
        rule = row.get("rule")
        if rule in ("a", "b", "c"):
            placed[k] = {"pool": row["pool"], "rule": rule,
                         "placed_on": row.get("placed_on") or from_day}
        elif rule == "carried":
            if (placed.get(k) or {}).get("pool") != row["pool"]:
                placed[k] = {"pool": row["pool"], "rule": "carried",
                             "placed_on": row.get("placed_on")}
        else:
            placed.pop(k, None)
            was_waiting = (old.get("waiting") or {}).get(k)
            if rule == "waiting":
                waiting[k] = {"pool": row.get("waiting_for"), "since": from_day}
            elif rule == "d" and was_waiting and (row.get("traffic") or 0) != 0:
                # It waited its one day already: it stays rule d (it never
                # waits again) while it carries traffic and is not placed.
                waiting[k] = dict(was_waiting)
        if row.get("provisional_pool"):
            prov_pools[k] = {"pool": row["provisional_pool"],
                             "since": row.get("provisional_since")
                             or (prov_pools.get(k) or {}).get("since") or from_day,
                             "last_seen": from_day}
        elif rule in ("a", "b", "c", "carried"):
            prov_pools.pop(k, None)
        if row.get("seen"):
            serving[k] = {"pool": row.get("pool"), "traffic": row.get("traffic")}
            if row.get("candidates"):
                serving[k]["provisional_for"] = list(row["candidates"])
    disc = result.get("discovery") or {}
    blocks = result.get("pools") or {}
    # A provisional pool ran on routers not placed in it: its own routers,
    # its share and its served names stay as the older carry has them.
    provisional = {pid for pid, b in blocks.items() if b.get("provisional")}
    main = dict(old.get("main_routers") or {})
    main.update({pid: sorted(v) for pid, v in (disc.get("active_epps") or {}).items()
                 if v and pid not in provisional})
    routers_in_use = dict(old.get("serving_routers") or {})
    served = dict(old.get("served_models") or {})
    ready = dict(old.get("ready_servers") or {})
    for pid, b in sorted(blocks.items()):
        if b.get("epp_rules_stopped") or pid in provisional:
            continue
        routers_in_use[pid] = list(b.get("epps") or [])
        if not b.get("traffic_complete"):
            continue
        models: set[str] = set()
        complete = True
        for r in (b.get("routers") or {}).values():
            if r.get("serving") in ("main", "also"):
                models |= set(r.get("served_models") or [])
                complete = complete and bool(r.get("models_complete", True))
        if models and complete:
            served[pid] = {"models": sorted(models), "day": from_day}
        counts = [row.get("ready") for row in rows if row.get("pool") == pid
                  and row.get("rule") in ("a", "carried", "b", "c")
                  and (row.get("traffic") or 0) > 0]
        if counts and all(c is not None for c in counts):
            ready[pid] = {"count": int(sum(counts)), "day": from_day}
    share = dict(old.get("pool_share") or {})
    share.update({pid: v for pid, v in (disc.get("pool_share") or {}).items()
                  if pid not in provisional})
    out = {"schema": CARRY_SCHEMA, "check": PODS_CHECK, "day": day, "from_day": from_day,
           "from_form": "pods", "seed": None,
           "inference_pools": dict(sorted(placed.items())),
           "waiting": dict(sorted(waiting.items())),
           "serving_ips": dict(sorted(serving.items())),
           "main_routers": dict(sorted(main.items())),
           "serving_routers": dict(sorted(routers_in_use.items())),
           "served_models": dict(sorted(served.items())),
           "ready_servers": dict(sorted(ready.items())),
           "pool_share": dict(sorted(share.items()))}
    if prov_pools or "provisional_pools" in old:
        out["provisional_pools"] = dict(sorted(prov_pools.items()))
    return out


def day_carry(snapshot_dir: Union[str, Path]) -> Optional[dict[str, Any]]:
    """A stored day's frozen carry (snapshots/<day>/traffic-carry.json), or
    None when the day has none. Raises ValueError for a file that is not a
    traffic-carry/1 document."""
    path = Path(snapshot_dir) / CARRY_FILE
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} cannot be read: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != CARRY_SCHEMA:
        raise ValueError(f"{path} is not a {CARRY_SCHEMA} document")
    return doc


def carry_from_previous(previous: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The carry a pods-form check uses when no day's carry file is given
    (a live run): the previous run's discovery when it is a carry (saved so
    on a pods day), else a carry seeded from a legacy discovery, else None."""
    if not previous:
        return None
    inner = previous.get("discovery")
    if isinstance(inner, Mapping) and inner.get("schema") == CARRY_SCHEMA:
        previous = inner          # the runner's discovery file, saved on a pods day
    if previous.get("schema") == CARRY_SCHEMA:
        return dict(previous)
    if "discovery" in previous or "inference_pools" in previous:
        return carry_of(previous, None, None)
    return None


def saved_discovery(result: Mapping[str, Any], carry: Optional[Mapping[str, Any]] = None,
                    previous: Optional[Mapping[str, Any]] = None, *,
                    day: Optional[str] = None) -> dict[str, Any]:
    """What a run saves for the next live run's --traffic-previous. A
    legacy result: its discovery, as before. A pods result: the day's facts
    in the carry's shape (carry_of), built on the carry the check used
    (`carry`, else the one `previous` gives), so the next run keeps the
    history (waiting InferencePools, which ones served) and is not read as
    a first pods day again. `day`: the run's data day. Pure."""
    if result.get("form") != "pods":
        return dict(result["discovery"])
    used = carry if carry is not None else carry_from_previous(previous)
    return carry_of(result, used, None, from_day=day)


def read_traffic_result(path: Union[str, Path]) -> dict[str, Any]:
    """A check_traffic result saved to a file (a dry run's --traffic-result:
    the recorder's check of the day, from the day's own replies). Raises
    ValueError for a file that is not one."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} cannot be read: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != "traffic-check/1" \
            or not isinstance(doc.get("pools"), dict):
        raise ValueError(f"{path} is not a traffic-check/1 result")
    return doc


def result_block(result: Optional[Mapping[str, Any]], pool_id: str) -> Optional[dict[str, Any]]:
    """A dry run's traffic block for one pool from a --traffic-result, or
    None: no result, or the pool is left out of it (its EPP rules stopped
    that day), so the dry run asks cluster.yaml's active routers. A
    provisional pool's block is looked up under `provisional_pools`."""
    if not result:
        return None
    block = (result.get("pools") or {}).get(pool_id)
    if not isinstance(block, Mapping):
        block = (result.get("provisional_pools") or {}).get(pool_id)
    return dict(block) if isinstance(block, Mapping) else None
