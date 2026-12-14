"""The per-pool traffic check (A5, A12, C4) and server-to-pool inference (C2).

Pure functions: replies in, plain JSON-ready dicts out. No network, no files.

The traffic check ADAPTS and reports; it stops a pool's EPP rules only when
it cannot tell which EPP serves the pool (C4, Nov 20):

    ok           one EPP carries >= min_share of the pool's EPP traffic and it is
                 the one expected (previous run, else cluster.yaml's active EPP)
    adapted      one EPP carries >= min_share but it is not the expected one:
                 use it, and report "active EPP changed from X to Y"
    mixed        several EPPs of the pool share its traffic, none >= min_share:
                 use all of them that carry traffic
    unknown      no EPP traffic for the pool, an input is missing, or an EPP with
                 traffic in the pool's namespace reports no pool. EPP rules STOP.
    setup_error  cluster.yaml contradicts the replies (e.g. the declared active
                 EPP reports another pool). EPP rules STOP.

The measured set (a block's `epps`) is every EPP of the pool with traffic
above 0, in every mode (backlog item 3): a request is a request, and missing
is never zero. The min_share rule only names the main router: `primary_epp`
(the top EPP when it carries min_share or more, else None; `primary_epps`
with one per InferencePool) and, in `one` mode, the status above. A reason
line names the other EPPs measured ("also measured: b (4.1%)"). The next
run expects the EPPs that served by the rule, not every EPP measured.

The pool's `epp_mode` (cluster.yaml) says how its routers serve:

    one            one router serves, the rest are spare (the default): the
                   statuses above
    failover       several routers, one serving at a time (judged by the
                   router check); the statuses above for now
    active-active  every active router may serve at once: no min_share
                   rule, the declared active EPPs are expected. `ok` when
                   every EPP with traffic is declared active; `adapted` when
                   another one carried traffic; never `mixed`.
                   `router_changes: {joined, left}`: EPPs with traffic not
                   declared active, and declared active EPPs with none.

Every block carries `mode`, so readers need not load cluster.yaml again.

Shares are computed WITHIN the pool's own EPPs (never cluster-wide). One pool's
result never changes another's. With one pool declared and today's data, the
check is today's sum: the active EPP against every EPP of the pool, limit 90%.

An EPP is identified by (namespace, app_kubernetes_io_name). EPPs in some
namespaces carry no app_kubernetes_io_name; they are keyed (namespace, "") and
shown as `namespace/<InferencePool>`.

Such an EPP can still be told apart (C4: infer, report, the owner confirms).
Every series a scrape target gives carries its scrape `job`, and the pool's
ready-servers gauge (EPP_POOL_FALLBACK_QUERY, every label kept) shows which
job reports the pool's InferencePool. When exactly one job does, that job
names the EPP: its questions are scoped by `job="..."` instead of the app
label (the block's "epp_match"), and its name is the declared EPP that the
job or its pods' names match (else the job's own name, to confirm). It is
"inferred, not confirmed" until cluster.yaml says it (an EPP's
`match: {label, value}`). The pool's EPP rules stop only when this cannot
be told: no job seen, or several jobs share the pool's one traffic number.
A pool whose EPPs carry the app label is checked exactly as before.

A declared `match:` may name any label the EPP's series carry (its job, or
another label, such as one naming the router), not only the job. Several
EPPs with no app label in one namespace share one traffic number in
TRAFFIC_QUERY. When cluster.yaml declares two or more of them with a
`match:`, ROUTER_TRAFFIC_QUERY (their traffic per job and pod) splits that
number: each pod's traffic goes to the one declared EPP its job, pod or
ready-servers labels match, and from then on that EPP is checked by its
declared name, like an EPP with the app label (`_split_unlabelled`). A
pool's EPPs told apart this way share one selector when they use the same
label (`label=~"a|b"`); with different labels they cannot be asked
together, and the pool's EPP rules stop with the reason. A day with no
reply to ROUTER_TRAFFIC_QUERY is checked as before.

A pool may declare several InferencePools (`inference_pool: [a, b]`; owner,
2026-12-02): with prefill and decode behind two routers, each router reports
its own InferencePool and sees every request. Each one's router is the
pool's own (never `other_inference_pools`), and the share is judged within
each InferencePool's own EPPs (`_by_inference_pool`). A pool with one
InferencePool is checked exactly as before.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from detectors.core.replies import CLUSTER, Question, Reply, ReplyNotRecorded, vector_rows
from detectors.core.scope import Cluster, ServerLabel

DEFAULT_MIN_SHARE = 0.9
EPP_LABEL = "app_kubernetes_io_name"
#: The label that names an EPP with no EPP_LABEL: its scrape job.
IDENTITY_LABEL = "job"
POOL_NAME_LABEL = "name"
DEFAULT_SERVER_LABEL = "llm_d_ai_guide"

TRAFFIC_SCHEMA = "traffic/1"
TRAFFIC_CLUSTER_SCHEMA = "traffic-cluster/1"
DISCOVERY_SCHEMA = "traffic-discovery/1"
SERVERS_SCHEMA = "servers/1"

STATUSES = ("ok", "adapted", "mixed", "unknown", "setup_error")
STOP_STATUSES = frozenset({"unknown", "setup_error"})

#: The questions the check reads. Exact text of the recorder's extra
#: questions (ascender/recorder/record.py), so a recorded snapshot answers them.
TRAFFIC_QUERY = ("sum by (namespace, app_kubernetes_io_name) "
                 "(increase(llm_d_epp_request_total[1d]))")
EPP_POOL_QUERY = ("group by (namespace, app_kubernetes_io_name, name) "
                  "(last_over_time(llm_d_epp_std_dev_kv_cache_utilization[1d]))")
EPP_POOL_FALLBACK_QUERY = "last_over_time(llm_d_epp_ready_endpoints[1d])"
#: Traffic of the EPPs with no app label, per scrape job and pod: what splits
#: their one traffic number when cluster.yaml tells them apart by `match:`.
#: Asked by the recorder every day; a detector asks it only when it can help
#: (`wants_router_traffic`), so a day saved before it existed is read as before.
ROUTER_TRAFFIC_QUERY = ('sum by (namespace, job, pod) '
                        '(increase(llm_d_epp_request_total{app_kubernetes_io_name=""}[1d]))')
#: The three questions each detector asks for its own traffic check, as
#: (key, text): the same texts in all three detectors and the runner (which
#: also asks SERVERS_BY_LABEL_QUERY), so a snapshot holds each once.
TOOL_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("traffic", TRAFFIC_QUERY),
    ("epp_pools", EPP_POOL_QUERY),
    ("epp_pools_fallback", EPP_POOL_FALLBACK_QUERY),
)
SERVERS_BY_LABEL_QUERY = ("count by (namespace, llm_d_ai_guide) ("
                          "count by (namespace, llm_d_ai_guide, pod) "
                          "(last_over_time(vllm:kv_cache_usage_perc[1d])))")

QUESTION_LABELS = {
    "traffic": "traffic_check.request_total",
    "epp_pools": "epp_pool.std_dev_name",
    "epp_pools_fallback": "epp_pool.ready_endpoints",
    "servers_by_label": "vllm_servers.by_pool_label",
    "router_traffic": "traffic_check.request_total_by_pod",
}
#: (key, text) of the per-router traffic question (see ROUTER_TRAFFIC_QUERY).
ROUTER_QUESTION: tuple[str, str] = ("router_traffic", ROUTER_TRAFFIC_QUERY)

EppKey = tuple[str, str]


class Unavailable:
    """An input that could not be read, with the reason in plain words."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __repr__(self) -> str:
        return f"Unavailable({self.reason!r})"


Source = Union[Reply, Mapping[str, Any], ReplyNotRecorded, Unavailable, None]


def traffic_questions(moment: str) -> list[Question]:
    """The cluster-wide questions the check needs, instant at `moment`
    (tool "extra", pool "_cluster", the recorder's labels)."""
    pairs = [("traffic", TRAFFIC_QUERY), ("epp_pools", EPP_POOL_QUERY),
             ("epp_pools_fallback", EPP_POOL_FALLBACK_QUERY),
             ("servers_by_label", SERVERS_BY_LABEL_QUERY), ROUTER_QUESTION]
    return [Question(tool="extra", label=QUESTION_LABELS[k], query=q, kind="instant",
                     time=moment, pool=CLUSTER) for k, q in pairs]


# --------------------------------------------------------------------------- #
# Reading inputs
# --------------------------------------------------------------------------- #


def read_rows(source: Source) -> tuple[Optional[list[tuple[dict[str, str], Optional[float]]]], str]:
    """(rows, "ok") or (None, reason). Never turns a missing reply into []."""
    if source is None:
        return None, "not asked"
    if isinstance(source, Unavailable):
        return None, source.reason
    if isinstance(source, ReplyNotRecorded):
        return None, "reply not recorded"
    if isinstance(source, Reply) and not source.ok:
        return None, f"reply failed: {source.error or 'no detail'}"
    rows = vector_rows(source)
    if rows is None:
        return None, "not an instant-vector reply"
    return rows, "ok"


def parse_epp_traffic(rows: Iterable[tuple[Mapping[str, str], Optional[float]]], *,
                      default_namespace: Optional[str] = None) -> dict[EppKey, Optional[float]]:
    """(namespace, app name) -> requests. Rows with no namespace label take
    `default_namespace` (for the tools' older per-namespace queries). A value
    that is not a finite number stays None (missing, never 0). Repeated keys
    are added up; if any part is missing the whole key is missing (None), never
    a partial sum."""
    out: dict[EppKey, Optional[float]] = {}
    for labels, value in rows:
        key = (labels.get("namespace") or default_namespace or "", labels.get(EPP_LABEL) or "")
        if key not in out:
            out[key] = value
        else:
            old = out[key]
            out[key] = None if old is None or value is None else old + value
    return out


def parse_epp_pools(rows: Iterable[tuple[Mapping[str, str], Optional[float]]], *,
                    default_namespace: Optional[str] = None,
                    pool_label: str = POOL_NAME_LABEL) -> dict[EppKey, set[str]]:
    """(namespace, app name) -> the InferencePool names it reports (may be
    empty: the EPP is seen but reports no pool)."""
    out: dict[EppKey, set[str]] = {}
    for labels, _value in rows:
        key = (labels.get("namespace") or default_namespace or "", labels.get(EPP_LABEL) or "")
        names = out.setdefault(key, set())
        if labels.get(pool_label):
            names.add(labels[pool_label])
    return out


def parse_epp_identities(rows: Iterable[tuple[Mapping[str, str], Optional[float]]], *,
                         default_namespace: Optional[str] = None,
                         pool_label: str = POOL_NAME_LABEL
                         ) -> dict[tuple[str, str], dict[str, set[str]]]:
    """(namespace, InferencePool) -> {"jobs", "pods", "labels"} seen on
    series with no EPP_LABEL: what can tell such an EPP apart (see the
    module doc). "labels" maps every other label to the values seen."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for labels, _value in rows:
        if labels.get(EPP_LABEL) or not labels.get(pool_label):
            continue
        key = (labels.get("namespace") or default_namespace or "", labels[pool_label])
        e = out.setdefault(key, {"jobs": set(), "pods": set(), "labels": {}})
        if labels.get(IDENTITY_LABEL):
            e["jobs"].add(labels[IDENTITY_LABEL])
        if labels.get("pod"):
            e["pods"].add(labels["pod"])
        for k, v in labels.items():
            if k != "__name__" and v:
                e["labels"].setdefault(k, set()).add(v)
    return out


def _pod_identities(rows: Iterable[tuple[Mapping[str, str], Optional[float]]], *,
                    default_namespace: Optional[str] = None,
                    pool_label: str = POOL_NAME_LABEL) -> dict[tuple[str, str], dict[str, Any]]:
    """(namespace, pod) -> {"ips", "labels"} for EPP pods with no EPP_LABEL,
    from the which-pool replies: the InferencePools each pod reports, and
    every label value its series carry."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for labels, _value in rows:
        if labels.get(EPP_LABEL) or not labels.get("pod"):
            continue
        key = (labels.get("namespace") or default_namespace or "", labels["pod"])
        e = out.setdefault(key, {"ips": set(), "labels": {}})
        if labels.get(pool_label):
            e["ips"].add(labels[pool_label])
        for k, v in labels.items():
            if k != "__name__" and v:
                e["labels"].setdefault(k, set()).add(v)
    return out


def _routers_to_split(cluster: Cluster) -> dict[str, list[Any]]:
    """namespace -> the declared EPPs there with a `match:` (other than the
    app label), when there are two or more: the ones whose one shared
    traffic number ROUTER_TRAFFIC_QUERY can split."""
    ns_of = {p.id: p.namespace for p in cluster.pools}
    out: dict[str, list[Any]] = {}
    for e in cluster.epps:
        if e.match is not None and e.match.name != EPP_LABEL and e.pool in ns_of:
            out.setdefault(ns_of[e.pool], []).append(e)
    return {ns: es for ns, es in out.items() if len({e.name for e in es}) > 1}


def wants_router_traffic(cluster: Cluster, traffic: Source) -> bool:
    """True when ROUTER_TRAFFIC_QUERY can help this check: the traffic reply
    has a row with no app label in a namespace where cluster.yaml declares
    two or more EPPs with a `match:`. Else a detector need not ask it (a day
    saved before the question existed then reads exactly as before)."""
    split = _routers_to_split(cluster)
    if not split:
        return False
    rows, _why = read_rows(traffic)
    if rows is None:
        return False
    return any(not labels.get(EPP_LABEL) and (labels.get("namespace") or "") in split
               for labels, _v in rows)


def _matches(match: Any, job: str, pod: str, info: Mapping[str, Any]) -> bool:
    """Does a declared `match:` fit one EPP pod with no app label?"""
    if match.name == IDENTITY_LABEL:
        return job == match.value
    if match.name == "pod":
        return pod == match.value
    return match.value in ((info.get("labels") or {}).get(match.name) or ())


def _split_unlabelled(cluster: Cluster, tmap: dict[EppKey, Optional[float]],
                      pmap: dict[EppKey, set[str]], router_rows: Optional[list],
                      pool_rows: Optional[list], *, default_namespace: Optional[str] = None
                      ) -> dict[EppKey, dict[str, Any]]:
    """Split the one traffic number of the EPPs with no app label in a
    namespace among the EPPs cluster.yaml declares there with a `match:`
    (see the module doc). Changes `tmap` and `pmap` in place: each EPP told
    apart gets its own key (namespace, declared name); what no declared EPP
    claims stays under (namespace, ""). Returns {key: its match}.

    A pod matched by no declared EPP, or by several, is not split off. A
    namespace is split only when two or more declared EPPs each claim some
    pod; else it is left as it was."""
    split = _routers_to_split(cluster)
    if not split or router_rows is None:
        return {}
    pods = _pod_identities(pool_rows or [], default_namespace=default_namespace)
    by_ns: dict[str, list[tuple[str, str, Optional[float]]]] = {}
    for labels, value in router_rows:
        if labels.get(EPP_LABEL):
            continue
        ns = labels.get("namespace") or default_namespace or ""
        by_ns.setdefault(ns, []).append((labels.get(IDENTITY_LABEL) or "",
                                         labels.get("pod") or "", value))
    told: dict[EppKey, dict[str, Any]] = {}
    for ns, rows in sorted(by_ns.items()):
        cands = [e for e in split.get(ns) or [] if (ns, e.name) not in tmap
                 and (ns, e.name) not in pmap]
        if (ns, "") not in tmap or len({e.name for e in cands}) < 2:
            continue
        mine: dict[str, list[tuple[str, Optional[float]]]] = {}
        left: list[tuple[str, Optional[float]]] = []
        for job, pod, value in rows:
            info = pods.get((ns, pod)) or {}
            hit = sorted({e.name for e in cands if _matches(e.match, job, pod, info)})
            if len(hit) == 1:
                mine.setdefault(hit[0], []).append((pod, value))
            else:
                left.append((pod, value))
        if len(mine) < 2:
            continue

        def ips_of(got: list[tuple[str, Optional[float]]]) -> set[str]:
            out: set[str] = set()
            for pod, _v in got:
                out |= (pods.get((ns, pod)) or {}).get("ips") or set()
            return out

        def total(got: list[tuple[str, Optional[float]]]) -> Optional[float]:
            vals = [v for _p, v in got]
            return None if any(v is None for v in vals) else float(sum(vals))

        was_ips = set(pmap.get((ns, "")) or ())
        told_ips: set[str] = set()
        for name, got in sorted(mine.items()):
            e = next(x for x in cands if x.name == name)
            tmap[(ns, name)] = total(got)
            pmap[(ns, name)] = ips_of(got)
            told_ips |= pmap[(ns, name)]
            told[(ns, name)] = {"label": e.match.name, "values": [e.match.value],
                                "source": "cluster.yaml", "confirmed": True}
        left_ips = ips_of(left) | (was_ips - told_ips)
        if left:
            tmap[(ns, "")], pmap[(ns, "")] = total(left), left_ips
        elif left_ips:
            # Every pod with traffic is told apart; an InferencePool only an
            # unclaimed EPP reports carried none of it (the reply holds every
            # EPP pod with no app label in the namespace).
            tmap[(ns, "")], pmap[(ns, "")] = 0.0, left_ips
        else:
            tmap.pop((ns, ""), None)
            pmap.pop((ns, ""), None)
    return told


def _deployment_of(pod: str) -> str:
    """A Deployment's pod name less its two random parts (<rs hash>-<pod id>)."""
    parts = pod.split("-")
    return "-".join(parts[:-2]) if len(parts) > 2 else pod


def name_epp(job: str, pods: Iterable[str], declared: Sequence[str]) -> tuple[str, str]:
    """(the EPP's name, how it was told) for an EPP known by its job only.
    A declared EPP whose name is the job, the job's last part, or its pods'
    Deployment wins; else the job's last part, as an undeclared EPP."""
    last = job.rsplit("/", 1)[-1]
    deploys = {_deployment_of(p) for p in pods}
    for d in sorted(declared):
        if d in (job, last):
            return d, f"its job {job} names the declared EPP {d}"
        if deploys == {d}:
            return d, f"its pods are the declared EPP {d}'s"
    return last, f"named after its job {job} (no declared EPP matches)"


def _previous(previous: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if not previous:
        return {}
    if "discovery" in previous and isinstance(previous["discovery"], Mapping):
        previous = previous["discovery"]
    return dict(previous)


def _fmt(names: Sequence[str]) -> str:
    return " + ".join(names) if names else "none"


def _pct(x: Optional[float]) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def check_traffic(cluster: Cluster, traffic: Source,
                  epp_pools: Union[Source, Sequence[Source]], *,
                  previous: Optional[Mapping[str, Any]] = None,
                  min_share: float = DEFAULT_MIN_SHARE,
                  default_namespace: Optional[str] = None,
                  router_traffic: Source = None) -> dict[str, Any]:
    """Run the traffic check for every declared pool.

    traffic    reply to TRAFFIC_QUERY (requests per EPP)
    epp_pools  reply to EPP_POOL_QUERY, or a list of replies (e.g. with
               EPP_POOL_FALLBACK_QUERY); usable if any one is usable
    previous   the previous run's result (or its "discovery" part)
    router_traffic  optional reply to ROUTER_TRAFFIC_QUERY: splits the
               traffic of EPPs with no app label that cluster.yaml tells
               apart by `match:` (see the module doc)

    Returns {"schema": "traffic-check/1", "pools": {pool_id: block},
             "cluster": {...}, "discovery": {...}}; see README.md.
    """
    traffic_rows, traffic_why = read_rows(traffic)
    sources = list(epp_pools) if isinstance(epp_pools, (list, tuple)) else [epp_pools]
    pool_rows: Optional[list] = None
    pool_whys: list[str] = []
    for src in sources:
        rows, why = read_rows(src)
        if rows is None:
            pool_whys.append(why)
            continue
        pool_rows = (pool_rows or []) + rows
    pool_why = "ok" if pool_rows is not None else ("; ".join(pool_whys) or "not asked")

    tmap = parse_epp_traffic(traffic_rows, default_namespace=default_namespace) \
        if traffic_rows is not None else None
    pmap = parse_epp_pools(pool_rows, default_namespace=default_namespace) \
        if pool_rows is not None else None
    idents = parse_epp_identities(pool_rows or [], default_namespace=default_namespace)
    router_rows, router_why = read_rows(router_traffic)
    split_ns = _routers_to_split(cluster)
    told_apart: dict[EppKey, dict[str, Any]] = {}
    if tmap is not None and pmap is not None:
        told_apart = _split_unlabelled(cluster, tmap, pmap, router_rows, pool_rows,
                                       default_namespace=default_namespace)
    prev = _previous(previous)
    prev_ip = dict(prev.get("inference_pools") or {})
    prev_epp = dict(prev.get("epp_pools") or {})
    prev_active = dict(prev.get("active_epps") or {})
    prev_share = dict(prev.get("pool_share") or {})

    ns_of = {p.id: p.namespace for p in cluster.pools}
    declared: dict[EppKey, Any] = {(ns_of[e.pool], e.name): e for e in cluster.epps}
    explicit: dict[tuple[str, str], str] = {(p.namespace, ip): p.id
                                            for p in cluster.pools for ip in p.inference_pools}
    has_explicit = {p.id for p in cluster.pools if p.inference_pools}

    # 1. InferencePool (namespace, name) -> pool
    ip_info: dict[tuple[str, str], dict[str, Any]] = {}
    observed_ips = sorted({(k[0], n) for k, names in (pmap or {}).items() for n in names})
    # Pools whose declared active EPPs report some InferencePool. A spare or
    # retired EPP may claim an InferencePool for its pool only when the pool's
    # active EPPs report none: otherwise a spare moved to a new InferencePool
    # would pull every undeclared EPP behind it into the pool, unseen.
    active_ip_pools = {declared[key].pool for key, names in (pmap or {}).items()
                       if names and key in declared and declared[key].role == "active"
                       and declared[key].pool not in has_explicit}
    for k, pid in explicit.items():
        ip_info[k] = {"pool": pid, "source": "cluster.yaml", "claimed_by": [pid]}
    for ns, ip in observed_ips:
        if (ns, ip) in ip_info:
            continue
        claims_active: set[str] = set()
        claims_any: set[str] = set()
        for key, names in (pmap or {}).items():
            e = declared.get(key)
            if key[0] != ns or ip not in names or e is None or e.pool in has_explicit:
                continue
            if e.role == "active" or e.pool not in active_ip_pools:
                claims_any.add(e.pool)
            if e.role == "active":
                claims_active.add(e.pool)
        candidates = claims_active or claims_any
        if len(candidates) == 1:
            ip_info[(ns, ip)] = {"pool": next(iter(candidates)), "source": "inferred",
                                 "claimed_by": sorted(candidates)}
        elif len(candidates) > 1:
            ip_info[(ns, ip)] = {"pool": None, "source": "conflict", "claimed_by": sorted(candidates)}
        elif prev_ip.get(f"{ns}/{ip}") in ns_of and ns_of[prev_ip[f"{ns}/{ip}"]] == ns \
                and prev_ip[f"{ns}/{ip}"] not in has_explicit:
            ip_info[(ns, ip)] = {"pool": prev_ip[f"{ns}/{ip}"], "source": "previous_run",
                                 "claimed_by": []}
        else:
            ip_info[(ns, ip)] = {"pool": None, "source": "undeclared", "claimed_by": []}

    # 2. Each EPP seen -> pool
    keys = sorted(set(tmap or {}) | set(pmap or {}))
    epp_pool: dict[EppKey, Optional[str]] = {}
    epp_source: dict[EppKey, str] = {}
    for key in keys:
        names = sorted((pmap or {}).get(key) or [])
        e = declared.get(key)
        if pmap is None:
            epp_pool[key], epp_source[key] = None, "unavailable"
        elif names:
            pools = {ip_info[(key[0], n)]["pool"] for n in names}
            srcs = {ip_info[(key[0], n)]["source"] for n in names}
            if len(names) == 1 or (len(pools) == 1 and None not in pools):
                epp_pool[key] = next(iter(pools))
                epp_source[key] = sorted(srcs)[0] if len(srcs) == 1 else "inferred"
            else:
                epp_pool[key], epp_source[key] = None, "ambiguous"
        elif e is not None:
            epp_pool[key], epp_source[key] = e.pool, "cluster.yaml"
        elif prev_epp.get(f"{key[0]}/{key[1]}") in ns_of and \
                ns_of[prev_epp[f"{key[0]}/{key[1]}"]] == key[0]:
            epp_pool[key], epp_source[key] = prev_epp[f"{key[0]}/{key[1]}"], "previous_run"
        else:
            epp_pool[key], epp_source[key] = None, "unmapped"

    def display(key: EppKey) -> str:
        if key[1]:
            return key[1]
        names = sorted((pmap or {}).get(key) or [])
        return f"{key[0]}/{'|'.join(names) if names else '(no app name)'}"

    def value(key: EppKey) -> Optional[float]:
        return (tmap or {}).get(key)

    total = None
    if tmap is not None:
        vals = [v for v in tmap.values() if v is not None and v > 0]
        total = float(sum(vals))

    # 3. Per pool
    blocks: dict[str, dict[str, Any]] = {}
    #: pool -> the EPPs that serve it by the min_share rule (what the next
    #: run expects); `epps` (the measured set) may hold more.
    serving_of: dict[str, list[str]] = {}
    for pool in cluster.pools:
        pid, ns = pool.id, pool.namespace
        declared_active = sorted(e.name for e in cluster.active_epps(pid))
        if prev_active.get(pid):
            expected, expected_from = sorted(prev_active[pid]), "previous_run"
        else:
            expected, expected_from = declared_active, "cluster.yaml"
        members = [k for k in keys if epp_pool.get(k) == pid]
        ips = sorted(((ns2, n), info) for (ns2, n), info in ip_info.items()
                     if info["pool"] == pid)
        block: dict[str, Any] = {
            "schema": TRAFFIC_SCHEMA,
            "pool_id": pid,
            "namespace": ns,
            "status": "unknown",
            "epp_rules_stopped": True,
            "epps": [],
            "expected_epps": expected,
            "expected_from": expected_from,
            "declared_active": declared_active,
            "min_share": min_share,
            "pool_traffic": None,
            "pool_share_of_cluster": None,
            "previous_pool_share_of_cluster": prev_share.get(pid),
            "top_epp": None,
            "top_share": None,
            "mode": pool.epp_mode,
            "primary_epp": None,
            "primary_epps": [],
            "router_changes": None,
            "shares": {},
            "traffic": {},
            "roles": {},
            "inference_pools": [{"name": n, "source": info["source"],
                                 "confirmed": info["source"] == "cluster.yaml"}
                                for (_ns, n), info in ips],
            "other_inference_pools": [],
            "changes": [],
            "to_confirm": [],
            "reasons": [],
        }
        for k in members:
            name = display(k)
            block["traffic"][name] = value(k)
            e = declared.get(k)
            block["roles"][name] = e.role if e is not None and e.pool == pid else "undeclared"
        blocks[pid] = block
        reasons = block["reasons"]

        if tmap is None:
            reasons.append(f"traffic per EPP is not available ({traffic_why}); cannot tell "
                           "which EPP serves this pool")
            continue
        if pmap is None:
            reasons.append(f"which pool each EPP reports is not available ({pool_why}); cannot "
                           "tell which EPPs belong to this pool")
            continue

        # setup errors: cluster.yaml contradicts the replies
        errors: list[str] = []
        for name in declared_active:
            key = (ns, name)
            reported = sorted((pmap or {}).get(key) or [])
            owner = epp_pool.get(key)
            if key in epp_pool and reported and owner != pid:
                where = (f"pool {owner}" if owner else
                         "no declared pool" if epp_source.get(key) in ("undeclared",) else
                         f"an unclear pool ({epp_source.get(key)})")
                errors.append(f"cluster.yaml lists {name} as the active EPP of pool {pid}, but it "
                              f"reports InferencePool {_fmt(reported)}, which belongs to {where}")
        for (ns2, n), info in ip_info.items():
            if ns2 == ns and info["source"] == "conflict" and pid in info["claimed_by"]:
                errors.append(f"InferencePool {n} is reported by EPPs that cluster.yaml declares "
                              f"for pools {_fmt(info['claimed_by'])}; cannot tell which pool it is")
        if errors:
            block["status"] = "setup_error"
            reasons.extend(errors)
            block["to_confirm"].append(f"fix pool {pid}'s EPPs in cluster.yaml")
            _shares(block, members, value, display)
            continue

        unclear = [k for k in keys if k[0] == ns and epp_pool.get(k) is None
                   and epp_source.get(k) in ("unmapped", "ambiguous") and (value(k) or 0) > 0]
        if unclear:
            for k in unclear:
                reasons.append(f"EPP {display(k)} carries {value(k):.0f} requests in namespace {ns} "
                               "but its pool cannot be told; cannot tell which pool it serves")
            _shares(block, members, value, display)
            continue

        pool_traffic, top, top_share = _shares(block, members, value, display)
        if total:
            block["pool_share_of_cluster"] = pool_traffic / total if pool_traffic else 0.0
        if not pool_traffic:
            seen = ", ".join(display(k) for k in members) or "none seen"
            reasons.append(f"no EPP of pool {pid} carried traffic over the window (EPPs: {seen})")
            continue
        if pool.epp_mode == "active-active":
            if len(pool.inference_pools) > 1:
                groups: dict[tuple[str, ...], list[EppKey]] = {}
                for k in members:
                    groups.setdefault(tuple(sorted((pmap or {}).get(k) or [])), []).append(k)
            else:
                groups = {(): list(members)}
            serving_of[pid] = _active_active(
                block, pool, groups, declared_active, min_share, pmap or {}, value, display,
                cluster=cluster, idents=idents, declared=declared,
                several=len(pool.inference_pools) > 1)
            continue
        if len(pool.inference_pools) > 1:
            serving_of[pid] = _by_inference_pool(
                block, pool, members, expected, declared_active, min_share, pmap or {}, value,
                display, cluster=cluster, idents=idents, declared=declared)
            continue

        if top_share is not None and top_share >= min_share:
            use = [top]
            mixed = False
        else:
            use = sorted(k for k in members if (value(k) or 0) > 0)
            mixed = True
        # Missing is never zero. An EPP of the pool whose traffic is missing
        # (NaN, or seen in the which-pool reply but not in the traffic reply)
        # could carry any share. Keeping the expected EPP is safe; moving to
        # another EPP, or calling it a split, would be a guess: cannot tell.
        missing = [display(k) for k in members if value(k) is None]
        if missing and (mixed or {k[1] for k in use} != set(expected)):
            reasons.append(f"traffic of EPP {_fmt(missing)} (pool {pid}) is missing; the shares "
                           "are not complete, so cannot tell which EPP serves this pool")
            continue
        if missing:
            reasons.append(f"traffic of EPP {_fmt(missing)} is missing; kept the expected EPP")
        if any(not k[1] for k in use):
            told = _tell_unlabelled(cluster, pid, use, mixed, pmap or {}, idents, display)
            if "error" in told:
                block["status"] = "setup_error"
                reasons.append(told["error"])
                block["to_confirm"].append(f"fix pool {pid}'s EPPs in cluster.yaml")
                continue
            if "match" not in told:
                reasons.append(f"EPP {_fmt([display(k) for k in use if not k[1]])} carries the "
                               f"pool's traffic but has no {EPP_LABEL} label; queries cannot be "
                               f"scoped to it ({told['why']})")
                continue
            # Told apart by its job: from here on it goes by its name.
            name, was = told["name"], display(use[0])
            for part in ("traffic", "shares", "roles"):
                block[part] = {(name if k == was else k): v for k, v in block[part].items()}
            e = declared.get((ns, name))
            if e is not None and e.pool == pid:
                block["roles"][name] = e.role
            block["top_epp"] = name
            block["epp_match"] = told["match"]
            reasons.append(told["reason"])
            if not told["match"]["confirmed"]:
                block["to_confirm"].append(told["confirm"])
            use = [(ns, name)]
        names = sorted(k[1] for k in use)
        # Every EPP of the pool with traffic is measured (missing is never
        # zero, and a request is a request): the min_share rule only names
        # the main router (`primary_epp`) and gives the status.
        also, left_out = _also_measured(block, members, [top] if not mixed else use, value,
                                        display)
        block["epps"] = sorted(set(names) | set(also))
        block["epp_rules_stopped"] = False
        serving_of[pid] = names
        if not mixed:
            block["primary_epp"] = names[0]
            block["primary_epps"] = list(names)
        if also:
            reasons.append("also measured: " + _fmt([f"{n} ({_pct(block['shares'].get(n))})"
                                                     for n in also]))
        if left_out:
            reasons.append(left_out)
        if mixed:
            block["status"] = "mixed"
            split = _fmt([f"{n} ({_pct(block['shares'][n])})" for n in names])
            reasons.append(f"traffic is split across {split}; none carries {_pct(min_share)}; "
                           "using all of them")
            if set(names) != set(expected):
                block["changes"].append(f"EPPs in use changed from {_fmt(expected)} to {_fmt(names)}")
            block["to_confirm"].append(f"pool {pid}'s traffic is split across {_fmt(names)}; "
                                       "if this is a move, record it in cluster.yaml")
        else:
            only = names[0]
            reasons.append(f"{only} carries {_pct(top_share)} of pool {pid}'s EPP traffic "
                           f"(limit {_pct(min_share)})")
            if set(names) == set(expected):
                block["status"] = "ok"
            else:
                block["status"] = "adapted"
                block["changes"].append(f"active EPP changed from {_fmt(expected)} to {only}")
            if set(names) != set(declared_active):
                block["to_confirm"].append(f"cluster.yaml lists {_fmt(declared_active)} as the active "
                                           f"EPP of pool {pid}; traffic says {only}. Confirm it in "
                                           "cluster.yaml.")
        for n in block["epps"]:
            if block["roles"].get(n) == "undeclared":
                block["to_confirm"].append(f"EPP {n} is not in cluster.yaml; add it to pool {pid}")

    # EPPs with no app label told apart by their declared match: their
    # questions go by that label, all in one selector.
    for pid, block in blocks.items():
        for n in block["epps"]:
            m = told_apart.get((block["namespace"], n))
            if m is None:
                continue
            block.setdefault("epp_matches", {})[n] = dict(m)
            block["reasons"].append(
                f"EPP {n} has no {EPP_LABEL} label; its traffic is told apart by "
                f"{m['label']}={m['values'][0]} (per pod, confirmed in cluster.yaml)")
        if not _one_selector(block):
            serving_of.pop(pid, None)
        if (block["epp_rules_stopped"] and router_traffic is not None and router_rows is None
                and block["namespace"] in split_ns):
            # Asked but no usable reply: say why, never read it as no traffic.
            block["reasons"].append(f"the per-router traffic question has no usable reply "
                                    f"({router_why}), so the routers cannot be told apart")

    # 4. Cluster-wide view and findings
    findings: list[dict[str, Any]] = []
    new_pools: dict[tuple[str, str], list[EppKey]] = {}
    for k in keys:
        if epp_pool.get(k) is None and (value(k) or 0) > 0:
            names = sorted((pmap or {}).get(k) or [])
            if epp_source.get(k) == "undeclared" and len(names) == 1:
                new_pools.setdefault((k[0], names[0]), []).append(k)
            elif epp_source.get(k) in ("unmapped", "ambiguous"):
                findings.append({
                    "kind": "unmapped_epp_with_traffic", "namespace": k[0], "epp": display(k),
                    "traffic": value(k),
                    "message": f"EPP {display(k)} in namespace {k[0]} carries {value(k):.0f} requests "
                               "but its pool cannot be told",
                })
    for (ns, ip), ks in sorted(new_pools.items()):
        t = float(sum(value(k) or 0 for k in ks))
        findings.append({
            "kind": "possible_new_pool", "namespace": ns, "inference_pool": ip,
            "epps": [display(k) for k in ks], "traffic": t,
            "message": f"namespace {ns}: EPP {_fmt([display(k) for k in ks])} carries {t:.0f} "
                       f"requests for InferencePool {ip}, which no declared pool claims. Possible "
                       "new pool; not watched until it is added to cluster.yaml.",
        })
    # An undeclared InferencePool with traffic in a pool's namespace means the
    # namespace holds another pool, declared or not. Its vLLM servers and GPUs
    # carry the same namespace, so the pool can no longer be told by namespace
    # alone: pool_scope then needs the pool's server label and server names
    # (as for a namespace with several declared pools).
    # An InferencePool that only the pool's own declared EPPs report is the
    # pool's own setup problem (setup_error or a finding), not another pool.
    for (ns, ip), ks in sorted(new_pools.items()):
        for pool in cluster.pools_in_namespace(ns):
            if all(k in declared and declared[k].pool == pool.id for k in ks):
                continue
            b = blocks[pool.id]
            b["other_inference_pools"].append(ip)
            b["reasons"].append(
                f"namespace {ns} also holds InferencePool {ip}, which no declared pool claims; "
                f"pool {pool.id}'s vLLM and GPU questions are scoped by its server label and "
                "server names, not by namespace alone")
            b["to_confirm"].append(
                f"namespace {ns} holds another pool (InferencePool {ip}); add it to cluster.yaml, "
                f"and declare server_label for pool {pool.id}")
    for k in keys:
        e = declared.get(k)
        if e is None or e.role == "active":
            continue
        if epp_pool.get(k) not in (None, e.pool):
            findings.append({
                "kind": "declared_epp_reports_other_pool", "namespace": k[0], "epp": k[1],
                "declared_pool": e.pool, "reported_pool": epp_pool.get(k),
                "message": f"cluster.yaml lists {k[1]} ({e.role}) under pool {e.pool}, but it "
                           f"reports pool {epp_pool.get(k)}",
            })
        elif epp_pool.get(k) is None and epp_source.get(k) == "undeclared":
            ips = sorted((pmap or {}).get(k) or [])
            findings.append({
                "kind": "declared_epp_reports_other_pool", "namespace": k[0], "epp": k[1],
                "declared_pool": e.pool, "reported_pool": None,
                "message": f"cluster.yaml lists {k[1]} ({e.role}) under pool {e.pool}, but it "
                           f"reports InferencePool {_fmt(ips)}, which no declared pool claims "
                           f"(pool {e.pool}'s active EPPs report another). Not watched as part "
                           f"of {e.pool}; if it is {e.pool}'s, add it to {e.pool}'s "
                           "inference_pool in cluster.yaml.",
            })

    cluster_block = {
        "schema": TRAFFIC_CLUSTER_SCHEMA,
        "inputs": {"traffic": traffic_why, "epp_pools": pool_why},
        "total_traffic": total,
        "epps": [{
            "namespace": k[0], "name": k[1], "display": display(k), "traffic": value(k),
            "inference_pools": sorted((pmap or {}).get(k) or []),
            "pool": epp_pool.get(k), "pool_source": epp_source.get(k),
            "declared_pool": declared[k].pool if k in declared else None,
            "declared_role": declared[k].role if k in declared else None,
        } for k in keys],
        "inference_pools": [{
            "namespace": ns, "name": n, "pool": info["pool"], "source": info["source"],
            "confirmed": info["source"] == "cluster.yaml", "claimed_by": info["claimed_by"],
        } for (ns, n), info in sorted(ip_info.items())],
        "findings": findings,
    }
    discovery = {
        "schema": DISCOVERY_SCHEMA,
        # What the next run expects: the EPPs that serve by the min_share
        # rule, not every EPP measured (a stray 2% EPP is no move).
        "active_epps": {pid: (serving_of.get(pid) or b["epps"]) for pid, b in blocks.items()
                        if b["epps"]},
        "inference_pools": {f"{ns}/{n}": info["pool"] for (ns, n), info in sorted(ip_info.items())
                            if info["pool"]},
        "epp_pools": {f"{k[0]}/{k[1]}": epp_pool[k] for k in keys if epp_pool.get(k) and k[1]},
        "pool_share": {pid: b["pool_share_of_cluster"] for pid, b in blocks.items()
                       if b["pool_share_of_cluster"] is not None},
    }
    return {"schema": "traffic-check/1", "pools": blocks, "cluster": cluster_block,
            "discovery": discovery}


def _by_inference_pool(block: dict[str, Any], pool: Any, members: list[EppKey],
                       expected: Sequence[str], declared_active: Sequence[str],
                       min_share: float, pmap: Mapping[EppKey, set[str]], value: Any,
                       display: Any, *, cluster: Optional[Cluster] = None,
                       idents: Optional[Mapping[tuple[str, str], Mapping[str, set[str]]]] = None,
                       declared: Optional[Mapping[EppKey, Any]] = None) -> Optional[list[str]]:
    """The EPPs in use for a pool that declares several InferencePools.
    Returns the EPPs that serve by the min_share rule (None when it cannot
    tell); the block's `epps` also holds every other EPP of each
    InferencePool that carried traffic (all are measured).

    Each InferencePool has its own router: with prefill and decode split,
    the prefill EPP and the decode EPP each see every request. So the share
    is judged within each InferencePool's own EPPs: the one that carries at
    least `min_share` of that InferencePool's EPP traffic is in use there,
    and the pool uses one EPP per InferencePool. Judged over the whole pool,
    two such EPPs would each carry about half, and every day would read as
    split ("mixed"). The rest is as for one InferencePool: ok when the EPPs
    in use are the ones expected, adapted when not, mixed when an
    InferencePool's traffic is split; missing traffic is "cannot tell" (the
    pool's EPP rules stop).

    An EPP with no app label that alone carries its InferencePools' traffic
    is told apart by its job, as in a pool with one InferencePool
    (`_tell_unlabelled`): one router may front several InferencePools
    (oakwood, 2026-12-02: one EPP reports g1 and g2). When it cannot be told,
    or its traffic is split, it is "cannot tell", as before."""
    pid, reasons = pool.id, block["reasons"]
    groups: dict[tuple[str, ...], list[EppKey]] = {}
    for k in members:
        groups.setdefault(tuple(sorted(pmap.get(k) or [])), []).append(k)
    use: list[EppKey] = []
    also_keys: list[EppKey] = []
    primaries: list[str] = []
    split: list[str] = []
    by_ip: dict[str, dict[str, Any]] = {}
    for ips, ks in sorted(groups.items()):
        label = " + ".join(ips) if ips else "(none reported)"
        vals = {k: value(k) for k in ks}
        t = float(sum(v for v in vals.values() if v is not None and v > 0))
        if t <= 0 and any(v is None for v in vals.values()):
            reasons.append(f"traffic of InferencePool {label}'s EPP "
                           f"{_fmt([display(k) for k in ks if vals[k] is None])} (pool {pid}) "
                           "is missing, so cannot tell which EPP serves it")
            block["inference_pool_shares"] = by_ip
            return None
        if t <= 0:
            reasons.append(f"no EPP of InferencePool {label} carried traffic over the window "
                           f"(EPPs: {', '.join(display(k) for k in ks)})")
            continue
        shares = {k: (max(v, 0.0) / t if v is not None else None) for k, v in vals.items()}
        top = max((k for k in ks if shares[k] is not None), key=lambda k: (shares[k], k[1]))
        mixed = shares[top] < min_share
        pick = sorted(k for k in ks if (vals[k] or 0) > 0) if mixed else [top]
        by_ip[label] = {"traffic": t, "top_epp": display(top), "top_share": shares[top],
                        "shares": {display(k): s for k, s in shares.items()}}
        missing = [display(k) for k in ks if vals[k] is None]
        if missing and (mixed or not {k[1] for k in pick} <= set(expected)):
            reasons.append(f"traffic of EPP {_fmt(missing)} (pool {pid}, InferencePool "
                           f"{label}) is missing; the shares are not complete, so cannot "
                           "tell which EPP serves it")
            block["inference_pool_shares"] = by_ip
            return None
        if missing:
            reasons.append(f"traffic of EPP {_fmt(missing)} is missing; kept the expected EPP")
        others = [k for k in ks if k not in pick and (vals[k] or 0) > 0]
        if any(not k[1] for k in pick):
            told = (_tell_unlabelled(cluster, pid, pick, mixed, pmap, idents or {}, display)
                    if cluster is not None else {"why": "no cluster settings to tell it by"})
            if "error" in told:
                block["status"] = "setup_error"
                reasons.append(told["error"])
                block["to_confirm"].append(f"fix pool {pid}'s EPPs in cluster.yaml")
                block["inference_pool_shares"] = by_ip
                return None
            if "match" not in told:
                reasons.append(f"EPP {_fmt([display(k) for k in pick if not k[1]])} carries "
                               f"InferencePool {label}'s traffic but has no {EPP_LABEL} label; "
                               f"queries cannot be scoped to it ({told['why']})")
                block["inference_pool_shares"] = by_ip
                return None
            # Told apart by its job: from here on it goes by its name.
            name, was = told["name"], display(pick[0])
            _rename(block, was, name, declared, pick[0][0], pid)
            by_ip[label]["top_epp"] = name
            by_ip[label]["shares"] = {(name if k == was else k): v
                                      for k, v in by_ip[label]["shares"].items()}
            by_ip[label]["epp_match"] = told["match"]
            block.setdefault("epp_matches", {})[name] = told["match"]
            reasons.append(told["reason"])
            if not told["match"]["confirmed"]:
                block["to_confirm"].append(told["confirm"])
            pick = [(pick[0][0], name)]
        if mixed:
            split.append(label)
            reasons.append(f"InferencePool {label}'s traffic is split across "
                           + _fmt([f"{display(k)} ({_pct(shares[k])})" for k in pick])
                           + f"; none carries {_pct(min_share)}; using all of them")
        else:
            reasons.append(f"{by_ip[label]['top_epp']} carries {_pct(by_ip[label]['top_share'])}"
                           f" of InferencePool {label}'s EPP traffic (limit {_pct(min_share)})")
            primaries.append(pick[0][1])
            also_keys += others
        use += pick
    block["inference_pool_shares"] = by_ip
    if len(block.get("epp_matches") or {}) == 1:
        block["epp_match"] = next(iter(block["epp_matches"].values()))
    if not use:
        return None
    names = sorted(k[1] for k in use)
    also, left_out = _also_measured(block, also_keys, [], value, display)
    block["epps"] = sorted(set(names) | set(also))
    block["epp_rules_stopped"] = False
    block["primary_epps"] = sorted(primaries)
    block["primary_epp"] = primaries[0] if len(primaries) == 1 else None
    if also:
        reasons.append("also measured: " + _fmt([f"{n} ({_pct(block['shares'].get(n))})"
                                                 for n in also]))
    if left_out:
        reasons.append(left_out)
    if split:
        block["status"] = "mixed"
        if set(names) != set(expected):
            block["changes"].append(f"EPPs in use changed from {_fmt(list(expected))} to "
                                    f"{_fmt(names)}")
        block["to_confirm"].append(f"pool {pid}'s traffic in InferencePool {_fmt(split)} is "
                                   f"split across EPPs; if this is a move, record it in "
                                   "cluster.yaml")
    elif set(names) == set(expected):
        block["status"] = "ok"
    else:
        block["status"] = "adapted"
        block["changes"].append(f"active EPP changed from {_fmt(list(expected))} to "
                                f"{_fmt(names)}")
    if not split and set(names) != set(declared_active):
        block["to_confirm"].append(f"cluster.yaml lists {_fmt(list(declared_active))} as the "
                                   f"active EPPs of pool {pid}; traffic says {_fmt(names)}. "
                                   "Confirm it in cluster.yaml.")
    for n in block["epps"]:
        if block["roles"].get(n) == "undeclared":
            block["to_confirm"].append(f"EPP {n} is not in cluster.yaml; add it to pool {pid}")
    return names


def _rename(block: dict[str, Any], was: str, name: str,
            declared: Optional[Mapping[EppKey, Any]], ns: str, pid: str) -> None:
    """An EPP told apart by its job goes by its name from here on."""
    for part in ("traffic", "shares", "roles"):
        block[part] = {(name if k == was else k): v for k, v in block[part].items()}
    e = (declared or {}).get((ns, name))
    if e is not None and e.pool == pid:
        block["roles"][name] = e.role
    if block.get("top_epp") == was:
        block["top_epp"] = name


def _also_measured(block: Mapping[str, Any], candidates: Sequence[EppKey],
                   serving: Sequence[EppKey], value: Any, display: Any
                   ) -> tuple[list[str], Optional[str]]:
    """(the pool's other EPPs with traffic, measured beside the main router;
    a reason line for those that cannot be). An EPP with no app label
    cannot be put in the EPP selector, and neither can a labelled EPP when
    the main router's questions are scoped by its job."""
    also: list[str] = []
    no_label: list[str] = []
    by_job: list[str] = []
    for k in candidates:
        if k in serving or (value(k) or 0) <= 0:
            continue
        if not k[1]:
            no_label.append(display(k))
        elif block.get("epp_match") or block.get("epp_matches"):
            by_job.append(k[1])
        else:
            also.append(k[1])
    why = []
    if no_label:
        why.append(f"{_fmt(no_label)} (no {EPP_LABEL} label, so queries cannot be scoped to "
                   "it)")
    if by_job:
        why.append(f"{_fmt(by_job)} (the main router's questions are scoped by its "
                   f"{IDENTITY_LABEL}, and the two cannot be asked together)")
    note = ("also carried traffic but is not measured: " + "; ".join(why)) if why else None
    return sorted(set(also)), note


def _active_active(block: dict[str, Any], pool: Any, groups: Mapping[tuple[str, ...], list[EppKey]],
                   declared_active: Sequence[str], min_share: float,
                   pmap: Mapping[EppKey, set[str]], value: Any, display: Any, *,
                   cluster: Cluster, idents: Mapping[tuple[str, str], Mapping[str, set[str]]],
                   declared: Mapping[EppKey, Any], several: bool) -> Optional[list[str]]:
    """The EPPs in use for an `epp_mode: active-active` pool: every router
    of the pool (of each InferencePool, with several) that carried traffic
    is measured. There is no min_share rule and no "expected from the
    previous run": the pool's declared active EPPs are expected.

        ok        every EPP with traffic is declared active (an active one
                  with no traffic is listed in router_changes.left)
        adapted   an EPP that is not declared active carried traffic
                  (router_changes.joined); it is measured that day
        never mixed

    Missing traffic for a router is "cannot tell", as in every mode (missing
    is never zero). Routers with no app label share one key, so they cannot
    be told apart by their traffic: "cannot tell", unless only one of them
    carried traffic (then it is told apart by its job, as in one mode).
    Returns the EPPs measured, or None when it cannot tell."""
    pid, reasons = pool.id, block["reasons"]
    block["mode"] = "active-active"
    block["expected_epps"] = sorted(declared_active)
    block["expected_from"] = "cluster.yaml"
    by_ip: dict[str, dict[str, Any]] = {}
    measured: list[str] = []
    primaries: list[str] = []
    for ips, ks in sorted(groups.items()):
        label = " + ".join(ips) if ips else "(none reported)"
        where = f", InferencePool {label}" if several else ""
        vals = {k: value(k) for k in ks}
        missing = [display(k) for k in ks if vals[k] is None]
        if missing:
            reasons.append(f"traffic of EPP {_fmt(missing)} (pool {pid}{where}) is missing; the "
                           "shares are not complete, so cannot tell which routers serve it")
            if several:
                block["inference_pool_shares"] = by_ip
            return None
        live = sorted(k for k in ks if (vals[k] or 0) > 0)
        t = float(sum(vals[k] for k in live))
        if t <= 0:
            reasons.append(f"no EPP of InferencePool {label} carried traffic over the window "
                           f"(EPPs: {', '.join(display(k) for k in ks)})")
            continue
        shares = {k: max(vals[k], 0.0) / t for k in ks}
        top = max(live, key=lambda k: (shares[k], k[1]))
        if several:
            by_ip[label] = {"traffic": t, "top_epp": display(top), "top_share": shares[top],
                            "shares": {display(k): s for k, s in shares.items()}}
        unlabelled = [k for k in live if not k[1]]
        if unlabelled and len(live) > 1:
            reasons.append(f"EPP {_fmt([display(k) for k in unlabelled])} has no {EPP_LABEL} "
                           f"label and pool {pid}'s routers{where} share the traffic, so they "
                           "cannot be told apart by it; cannot tell which routers serve it. "
                           f"Give each router a match: in cluster.yaml")
            if several:
                block["inference_pool_shares"] = by_ip
            return None
        if unlabelled:
            told = _tell_unlabelled(cluster, pid, live, False, pmap, idents, display)
            if "error" in told:
                block["status"] = "setup_error"
                reasons.append(told["error"])
                block["to_confirm"].append(f"fix pool {pid}'s EPPs in cluster.yaml")
                if several:
                    block["inference_pool_shares"] = by_ip
                return None
            if "match" not in told:
                reasons.append(f"EPP {_fmt([display(k) for k in unlabelled])} carries pool "
                               f"{pid}'s traffic{where} but has no {EPP_LABEL} label; queries "
                               f"cannot be scoped to it ({told['why']})")
                if several:
                    block["inference_pool_shares"] = by_ip
                return None
            name, was = told["name"], display(live[0])
            _rename(block, was, name, declared, live[0][0], pid)
            if several:
                by_ip[label]["top_epp"] = name
                by_ip[label]["shares"] = {(name if k == was else k): v
                                          for k, v in by_ip[label]["shares"].items()}
                by_ip[label]["epp_match"] = told["match"]
            block.setdefault("epp_matches", {})[name] = told["match"]
            reasons.append(told["reason"])
            if not told["match"]["confirmed"]:
                block["to_confirm"].append(told["confirm"])
            measured.append(name)
            if shares[top] >= min_share:
                primaries.append(name)
            continue
        measured += [k[1] for k in live]
        if shares[top] >= min_share:
            primaries.append(top[1])
        reasons.append(f"routers serving together (active-active{where}): "
                       + _fmt([f"{display(k)} ({_pct(shares[k])})" for k in live]))
    if several:
        block["inference_pool_shares"] = by_ip
    if len(block.get("epp_matches") or {}) == 1:
        block["epp_match"] = next(iter(block["epp_matches"].values()))
    if not measured:
        return None
    names = sorted(set(measured))
    block["epps"] = names
    block["epp_rules_stopped"] = False
    block["primary_epps"] = sorted(set(primaries))
    block["primary_epp"] = primaries[0] if len(set(primaries)) == 1 else None
    active = set(declared_active)
    joined = [n for n in names if n not in active]
    left = sorted(n for n in active if n not in names)
    block["router_changes"] = {"joined": joined, "left": left}
    for n in joined:
        block["changes"].append(f"router {n} joined pool {pid}: it carried "
                                f"{_pct(block['shares'].get(n))} of the traffic and is not "
                                "declared active")
        block["to_confirm"].append(
            f"EPP {n} is not in cluster.yaml; add it to pool {pid} as active"
            if block["roles"].get(n) == "undeclared" else
            f"EPP {n} serves pool {pid} (active-active) but cluster.yaml lists it as "
            f"{block['roles'].get(n)}; make it active in cluster.yaml")
    for n in left:
        block["changes"].append(f"router {n} carried no traffic: it left pool {pid}'s "
                                "routers, or is down (the router check judges it)")
    block["status"] = "adapted" if joined else "ok"
    return names


def _one_selector(block: dict[str, Any]) -> bool:
    """With EPPs told apart by a label other than the app label
    (`epp_matches`), give the block one `epp_match` that covers them all,
    so the pool's EPP questions ask them together (a block that already has
    its one `epp_match` keeps it). They must share one label; an EPP
    measured that goes by its app label is left out, unless it is a main
    router. Else the pool's EPP rules stop, with the reason. Returns False
    when it stopped them."""
    ms = block.get("epp_matches") or {}
    if not ms or block["epp_rules_stopped"] or (len(ms) == 1 and block.get("epp_match")):
        return True
    pid, reasons = block["pool_id"], block["reasons"]
    labels = sorted({str(m["label"]) for m in ms.values()})
    plain = [n for n in block["epps"] if n not in ms]
    main_plain = [n for n in plain if n in (block.get("primary_epps") or [])]
    if len(labels) > 1 or main_plain:
        by = ", ".join(f"{n}: {ms[n]['label']}" for n in sorted(ms))
        why = (f"pool {pid}'s routers are told apart by different labels ({by})"
               if len(labels) > 1 else
               f"pool {pid}'s router {_fmt(main_plain)} goes by its {EPP_LABEL} label and "
               f"{_fmt(sorted(ms))} by {labels[0]}")
        reasons.append(f"{why}, so one question cannot ask them together; cannot scope the "
                       "pool's EPP questions")
        block["to_confirm"].append(f"give pool {pid}'s routers the same match: label in "
                                   "cluster.yaml")
        block.update({"status": "unknown", "epp_rules_stopped": True, "epps": [],
                      "primary_epp": None, "primary_epps": []})
        return False
    if plain:
        block["epps"] = sorted(n for n in block["epps"] if n in ms)
        reasons.append(f"also carried traffic but is not measured: {_fmt(plain)} (the pool's "
                       f"routers' questions are scoped by {labels[0]}, and the two cannot be "
                       "asked together)")
    block["epp_match"] = {
        "label": labels[0],
        "values": sorted({str(v) for m in ms.values() for v in m["values"]}),
        "source": ("cluster.yaml" if all(m.get("confirmed") for m in ms.values())
                   else "inferred"),
        "confirmed": all(bool(m.get("confirmed")) for m in ms.values())}
    return True


def _tell_unlabelled(cluster: Cluster, pid: str, use: Sequence[EppKey], mixed: bool,
                     pmap: Mapping[EppKey, set[str]],
                     idents: Mapping[tuple[str, str], Mapping[str, set[str]]],
                     display: Any) -> dict[str, Any]:
    """Tell apart the one EPP with no EPP_LABEL that carries a pool's traffic
    (see the module doc). Returns {"name", "match", "reason", "confirm"}, or
    {"why"} when it cannot be told, or {"error"} when cluster.yaml
    contradicts the replies."""
    if mixed or len(use) != 1:
        return {"why": "the pool's traffic is split, and an EPP with no label cannot be "
                       "split off by its traffic"}
    key = use[0]
    ns = key[0]
    ips = sorted(pmap.get(key) or [])
    jobs: set[str] = set()
    pods: set[str] = set()
    seen: dict[str, set[str]] = {}
    for ip in ips:
        e = idents.get((ns, ip)) or {}
        jobs |= set(e.get("jobs") or ())
        pods |= set(e.get("pods") or ())
        for k, vs in (e.get("labels") or {}).items():
            seen.setdefault(k, set()).update(vs)
    seen[IDENTITY_LABEL] = jobs
    pool_epps = cluster.epps_for(pid)
    declared_match = [e for e in pool_epps if e.match is not None and e.role == "active"]
    if len(declared_match) > 1:
        # One declared router per InferencePool: the one whose label value
        # the replies show for it.
        mine = [e for e in declared_match if e.match.value in seen.get(e.match.name, ())]
        if len(mine) > 1:
            return {"why": f"routers {_fmt(sorted(e.name for e in mine))} all report "
                           f"InferencePool {_fmt(ips)} and have no {EPP_LABEL} label, and the "
                           "traffic is one number for all of them (no per-router traffic "
                           "reply splits it)"}
        declared_match = mine or declared_match
    if declared_match:
        e = declared_match[0]
        shown = seen.get(e.match.name) or set()
        if shown and shown != {e.match.value}:
            return {"error": f"cluster.yaml says pool {pid}'s EPP {e.name} is "
                             f"{e.match.name}={e.match.value}, but the replies show "
                             f"{e.match.name} {_fmt(sorted(shown))} for "
                             f"InferencePool {_fmt(ips)}"}
        return {"name": e.name,
                "match": {"label": e.match.name, "values": [e.match.value],
                          "source": "cluster.yaml", "confirmed": True},
                "reason": f"EPP {e.name} has no {EPP_LABEL} label; its questions are scoped by "
                          f"{e.match.name}={e.match.value} (confirmed in cluster.yaml)"}
    if not jobs:
        return {"why": f"no {IDENTITY_LABEL} label is seen for InferencePool {_fmt(ips)} in "
                       "the ready-servers gauge, so nothing tells it apart"}
    if len(jobs) > 1:
        return {"why": f"{IDENTITY_LABEL}s {_fmt(sorted(jobs))} all report InferencePool "
                       f"{_fmt(ips)}, and the traffic is one number for all of them"}
    job = next(iter(jobs))
    name, how = name_epp(job, pods, [e.name for e in pool_epps])
    return {"name": name,
            "match": {"label": IDENTITY_LABEL, "values": [job], "source": "inferred",
                      "confirmed": False, "how": how},
            "reason": f"EPP {display(key)} has no {EPP_LABEL} label; told apart by its "
                      f"{IDENTITY_LABEL} {job} ({how}), from the ready-servers gauge; its "
                      f"questions are scoped by {IDENTITY_LABEL}=\"{job}\" (inferred, not "
                      "confirmed)",
            "confirm": f"pool {pid}'s EPP {name} has no {EPP_LABEL} label; confirm it as "
                       f"{{name: {name}, pool: {pid}, role: active, match: {{label: "
                       f"{IDENTITY_LABEL}, value: {job}}}}} in cluster.yaml"}


def _shares(block: dict[str, Any], members: list[EppKey], value: Any, display: Any
            ) -> tuple[Optional[float], Optional[EppKey], Optional[float]]:
    """Fill shares/top in a block; return (pool traffic, top EPP key, top share)."""
    vals = {k: value(k) for k in members}
    pool_traffic = float(sum(v for v in vals.values() if v is not None and v > 0))
    block["pool_traffic"] = pool_traffic if members else None
    if pool_traffic <= 0:
        block["shares"] = {display(k): None for k in members}
        return pool_traffic, None, None
    shares = {k: (max(v, 0.0) / pool_traffic if v is not None else None) for k, v in vals.items()}
    block["shares"] = {display(k): s for k, s in shares.items()}
    top = max((k for k in members if shares[k] is not None), key=lambda k: (shares[k], k[1]))
    block["top_epp"] = display(top)
    block["top_share"] = shares[top]
    return pool_traffic, top, shares[top]


def stopped_pools(result: Mapping[str, Any]) -> list[str]:
    """Pool IDs whose EPP rules are stopped in a check_traffic result."""
    return sorted(pid for pid, b in result["pools"].items() if b["epp_rules_stopped"])


# --------------------------------------------------------------------------- #
# Which servers belong to which pool (C2)
# --------------------------------------------------------------------------- #


def infer_servers(cluster: Cluster, *, by_label: Source = None, server_pods: Source = None,
                  epp_servers: Optional[Mapping[Any, Iterable[str]]] = None,
                  traffic_result: Optional[Mapping[str, Any]] = None,
                  label_name: str = DEFAULT_SERVER_LABEL) -> dict[str, Any]:
    """Work out which servers belong to which pool. Pure.

    by_label      reply to SERVERS_BY_LABEL_QUERY: server counts per
                  (namespace, <label_name>)
    server_pods   optional reply with one series per server, labels
                  namespace, pod and <label_name>
    epp_servers   optional {EPP name or (namespace, EPP name): [server names]},
                  each EPP's own server list
    traffic_result  a check_traffic result: gives each EPP's pool and each
                  pool's InferencePool name (the label value to infer)

    One pool in a namespace: the namespace is enough; every server there is
    the pool's. Several pools in a namespace: a server belongs to a pool by
    its label value; the value comes from cluster.yaml (confirmed) or is
    inferred from the pool's InferencePool name ("inferred, not confirmed").
    A server in no pool, or in two, is reported. Nothing is silent.
    """
    count_rows, count_why = read_rows(by_label)
    pod_rows, pod_why = read_rows(server_pods)
    pools_out: dict[str, dict[str, Any]] = {}
    unassigned: list[dict[str, Any]] = []
    in_two: list[dict[str, Any]] = []
    findings: list[str] = []

    epp_owner: dict[EppKey, str] = {}
    for e in cluster.epps:
        epp_owner[(cluster.pool(e.pool).namespace, e.name)] = e.pool
    if traffic_result:
        for row in traffic_result.get("cluster", {}).get("epps", []):
            if row.get("pool") and row.get("name"):
                epp_owner[(row["namespace"], row["name"])] = row["pool"]

    def others_in(pid: str) -> bool:
        block = ((traffic_result or {}).get("pools") or {}).get(pid) or {}
        return bool(block.get("other_inference_pools"))

    def ns_shared(ns: str) -> bool:
        """Several declared pools, or traffic saw an undeclared one there."""
        pools = cluster.pools_in_namespace(ns)
        return len(pools) > 1 or any(others_in(p.id) for p in pools)

    labels: dict[str, Optional[ServerLabel]] = {}
    label_source: dict[str, str] = {}
    for pool in cluster.pools:
        shared = ns_shared(pool.namespace)
        if not shared:
            labels[pool.id], label_source[pool.id] = pool.server_label, "not_needed"
            continue
        if pool.server_label is not None:
            labels[pool.id], label_source[pool.id] = pool.server_label, "cluster.yaml"
            continue
        ips: list[str] = []
        if traffic_result:
            block = traffic_result.get("pools", {}).get(pool.id) or {}
            ips = [ip["name"] for ip in block.get("inference_pools", [])]
        ips += [ip for ip in pool.inference_pools if ip not in ips]
        if len(ips) == 1:
            labels[pool.id], label_source[pool.id] = ServerLabel(label_name, ips[0]), "inferred"
        else:
            labels[pool.id], label_source[pool.id] = None, "unknown"

    def pools_for_value(ns: str, val: str) -> list[str]:
        pools = cluster.pools_in_namespace(ns)
        if len(pools) == 1 and not ns_shared(ns):
            return [pools[0].id]
        return sorted(p.id for p in pools
                      if labels.get(p.id) is not None and labels[p.id].name == label_name
                      and labels[p.id].value == val)

    counted: dict[str, Optional[int]] = {p.id: None for p in cluster.pools}
    if count_rows is not None:
        for p in cluster.pools:
            counted[p.id] = 0
        for lab, v in count_rows:
            ns = lab.get("namespace") or ""
            if not cluster.pools_in_namespace(ns):
                continue
            val = lab.get(label_name) or ""
            n = int(v) if v is not None else 0
            owners = pools_for_value(ns, val)
            if not owners:
                unassigned.append({"namespace": ns, "label_value": val, "servers": n, "pod": None,
                                   "message": f"{n} server(s) in {ns} with {label_name}="
                                              f"{val or '(none)'} belong to no declared pool"})
            elif len(owners) > 1:
                in_two.append({"namespace": ns, "label_value": val, "servers": n, "pod": None,
                               "pools": owners,
                               "message": f"{n} server(s) in {ns} with {label_name}={val} match "
                                          f"pools {_fmt(owners)}"})
            else:
                counted[owners[0]] = (counted[owners[0]] or 0) + n

    members: dict[str, set[str]] = {p.id: set() for p in cluster.pools}
    pod_pools: dict[tuple[str, str], set[str]] = {}
    pod_values: dict[tuple[str, str], str] = {}
    if pod_rows is not None:
        for lab, _v in pod_rows:
            ns, pod = lab.get("namespace") or "", lab.get("pod") or ""
            if not pod or not cluster.pools_in_namespace(ns):
                continue
            val = lab.get(label_name) or ""
            pod_values[(ns, pod)] = val
            pod_pools.setdefault((ns, pod), set()).update(pools_for_value(ns, val))
    for epp, pods in (epp_servers or {}).items():
        if isinstance(epp, tuple):
            key = (str(epp[0]), str(epp[1]))
        else:
            e = cluster.epp(str(epp))
            key = (cluster.pool(e.pool).namespace, e.name) if e else ("", str(epp))
        owner = epp_owner.get(key)
        for pod in pods:
            ns = key[0] or (cluster.pool(owner).namespace if owner else "")
            entry = pod_pools.setdefault((ns, str(pod)), set())
            if owner:
                entry.add(owner)
    for (ns, pod), owners in sorted(pod_pools.items()):
        if not owners:
            unassigned.append({"namespace": ns, "label_value": pod_values.get((ns, pod)),
                               "servers": 1, "pod": pod,
                               "message": f"server {pod} in {ns} belongs to no declared pool"})
        elif len(owners) > 1:
            in_two.append({"namespace": ns, "label_value": pod_values.get((ns, pod)), "servers": 1,
                           "pod": pod, "pools": sorted(owners),
                           "message": f"server {pod} in {ns} is claimed by pools {_fmt(sorted(owners))}"})
        else:
            members[next(iter(owners))].add(pod)

    for pool in cluster.pools:
        lab = labels.get(pool.id)
        notes: list[str] = []
        src = label_source[pool.id]
        if src == "inferred" and lab is not None:
            notes.append(f"server label {lab.name}={lab.value} is inferred, not confirmed; "
                         "confirm it as server_label in cluster.yaml")
        if src == "unknown":
            notes.append(f"namespace {pool.namespace} holds several pools and pool {pool.id}'s "
                         "server label cannot be inferred; declare server_label in cluster.yaml")
        if src == "cluster.yaml" and lab is not None and lab.name != label_name and count_rows is not None:
            notes.append(f"cluster.yaml's label {lab.name} is not the counted label {label_name}; "
                         "counts cannot be matched")
        if counted[pool.id] is None:
            notes.append(f"server counts are not available ({count_why})")
        elif pool.expected_servers is not None and counted[pool.id] != pool.expected_servers:
            notes.append(f"{counted[pool.id]} servers counted; cluster.yaml expects "
                         f"{pool.expected_servers}")
        pools_out[pool.id] = {
            "namespace": pool.namespace,
            "shared_namespace": ns_shared(pool.namespace),
            "server_label": ({"name": lab.name, "value": lab.value, "source": src,
                              "confirmed": src == "cluster.yaml"} if lab is not None and
                             src != "not_needed" else None),
            "server_label_source": src,
            "servers_counted": counted[pool.id],
            "expected_servers": pool.expected_servers,
            "servers": sorted(members[pool.id]) if pod_pools else None,
            "notes": notes,
        }
    findings.extend(u["message"] for u in unassigned)
    findings.extend(t["message"] for t in in_two)
    return {"schema": SERVERS_SCHEMA, "label_name": label_name,
            "inputs": {"by_label": count_why, "server_pods": pod_why,
                       "epp_servers": "ok" if epp_servers else "not given"},
            "pools": pools_out, "unassigned": unassigned, "in_two_pools": in_two,
            "findings": findings}


def server_label_for(servers_result: Mapping[str, Any], pool_id: str) -> Optional[ServerLabel]:
    """The label to pass to scope.pool_scope(server_label=...), or None."""
    lab = (servers_result.get("pools", {}).get(pool_id) or {}).get("server_label")
    return ServerLabel(lab["name"], lab["value"]) if lab else None


def servers_for(servers_result: Mapping[str, Any], pool_id: str) -> Optional[list[str]]:
    """The pool's server names (for scope.pool_scope(servers=...)), or None."""
    return (servers_result.get("pools", {}).get(pool_id) or {}).get("servers")
