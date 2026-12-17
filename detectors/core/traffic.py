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

A pool may declare several InferencePools (`inference_pool: [a, b]`; owner,
2026-12-02): with prefill and decode behind two routers, each router reports
its own InferencePool and sees every request. Each one's router is the
pool's own (never `other_inference_pools`), and the share is judged within
each InferencePool's own EPPs (`_by_inference_pool`). A pool with one
InferencePool is checked exactly as before.

All of the above is the "legacy" form: a day that recorded TRAFFIC_QUERY is
checked exactly this way, forever. A day that recorded POD_TRAFFIC_QUERY is
checked in the "pods" form (check_traffic(form="pods"), router facts Step
0): routers are told apart by their pods, InferencePools are placed by
checkable rules with a frozen per-day carry, and a pool's EPP rules stop
only when there is no router data. See the section "The pods form" below.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from detectors.core.replies import CLUSTER, Question, Reply, ReplyNotRecorded, vector_rows
from detectors.core.scope import (DEPLOYMENT_POD_RE, STATEFULSET_POD_RE, Cluster, Pool,
                                  ServerLabel, name_stem, safe_pool_id)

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

#: The questions the check reads. Exact text of the recorder's extra
#: questions (ascender/recorder/record.py), so a recorded snapshot answers them.
TRAFFIC_QUERY = ("sum by (namespace, app_kubernetes_io_name) "
                 "(increase(llm_d_epp_request_total[1d]))")
EPP_POOL_QUERY = ("group by (namespace, app_kubernetes_io_name, name) "
                  "(last_over_time(llm_d_epp_std_dev_kv_cache_utilization[1d]))")
EPP_POOL_FALLBACK_QUERY = "last_over_time(llm_d_epp_ready_endpoints[1d])"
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
}

#: The pods form (router facts, Step 0). The same metric as TRAFFIC_QUERY,
#: grouped finer: per pod, with the app label and the served name kept. It
#: takes TRAFFIC_QUERY's place on a day from the recording key
#: `pod_traffic_from`; a day that recorded TRAFFIC_QUERY stays "legacy".
POD_TRAFFIC_QUERY = ("sum by (namespace, pod, app_kubernetes_io_name, target_model_name) "
                     "(increase(llm_d_epp_request_total[1d]))")
POD_TRAFFIC_KEY = "traffic_by_pod"
POD_TRAFFIC_LABEL = "traffic_check.requests_by_pod"
#: The name a router serves a request under (after any rewrite).
MODEL_LABEL = "target_model_name"
#: Recorded on a router, never used to tell routers apart: one gateway can
#: front the old and the new router.
GATEWAY_LABEL = "llm_d_router_gateway"
FORMS = ("legacy", "pods")
PODS_CHECK = "pods/1"
CARRY_SCHEMA = "traffic-carry/1"
CARRY_FILE = "traffic-carry.json"
#: The frozen carry's per-day switch (issue 177 step 2): true when the day's
#: questions were asked with each pool's servers from the endpoint lists.
#: Only then does the check use the endpoint-list reply, so a rerun of an
#: older day asks the texts that day recorded. Never carried to the next day.
SCOPE_BY_ENDPOINTS = "scope_by_endpoints"
#: The only reasons a pool's EPP rules stop in the pods form.
STOP_KINDS = ("traffic_reply", "which_pool_reply", "no_router_traffic")
#: How an InferencePool is placed in a pool, first that fits (see
#: place_inference_pools).
PLACEMENT_RULES = ("a", "carried", "b", "c", "waiting", "d")
#: Placements the next day carries. A provisional one (rule d) never is.
CARRIED_RULES = frozenset({"a", "carried", "b", "c", "answer", "seed"})
#: Today's `source` words for each rule.
RULE_SOURCE = {"a": "cluster.yaml", "carried": "inferred", "b": "inferred", "c": "inferred",
               "waiting": "undeclared", "d": "undeclared"}

_DEPLOYMENT_POD = re.compile(r"(.+)" + DEPLOYMENT_POD_RE)
_STATEFULSET_POD = re.compile(r"(.+)" + STATEFULSET_POD_RE)

EppKey = tuple[str, str]


class Unavailable:
    """An input that could not be read, with the reason in plain words."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __repr__(self) -> str:
        return f"Unavailable({self.reason!r})"


Source = Union[Reply, Mapping[str, Any], ReplyNotRecorded, Unavailable, None]


def _check_form(form: str) -> str:
    if form not in FORMS:
        raise ValueError(f"unknown traffic check form {form!r} (known: {', '.join(FORMS)})")
    return form


def tool_questions(form: str = "legacy") -> tuple[tuple[str, str], ...]:
    """TOOL_QUESTIONS for a day's form: the pods form asks POD_TRAFFIC_QUERY
    in TRAFFIC_QUERY's place (still under the key "traffic")."""
    if _check_form(form) == "pods":
        return (("traffic", POD_TRAFFIC_QUERY),) + TOOL_QUESTIONS[1:]
    return TOOL_QUESTIONS


def question_label(key: str, form: str = "legacy") -> str:
    """The recorder's label for one of the check's questions in a form."""
    if _check_form(form) == "pods" and key == "traffic":
        return POD_TRAFFIC_LABEL
    return QUESTION_LABELS[key]


def traffic_questions(moment: str, form: str = "legacy") -> list[Question]:
    """The cluster-wide questions the check needs, instant at `moment`
    (tool "extra", pool "_cluster", the recorder's labels). The pods form
    asks POD_TRAFFIC_QUERY instead of TRAFFIC_QUERY."""
    pairs = [*tool_questions(form), ("servers_by_label", SERVERS_BY_LABEL_QUERY)]
    return [Question(tool="extra", label=question_label(k, form), query=q, kind="instant",
                     time=moment, pool=CLUSTER) for k, q in pairs]


def all_traffic_texts() -> tuple[str, ...]:
    """Every text the check asks in either form, and the endpoint-list
    question (read from a recorded day only): the texts a detector shares
    with the recorder, never listed under a tool."""
    return tuple(dict.fromkeys([*(q for f in FORMS for _k, q in tool_questions(f)),
                                ENDPOINTS_QUERY]))


def recorded_text(client: Any, text: str, moment: Optional[str]) -> bool:
    """True when `client` holds a saved reply to `text` at `moment`. Looked
    up with `find_text` or `find`, so a miss is never counted as asked."""
    find_text = getattr(client, "find_text", None)
    if find_text is not None:
        return find_text(text, moment) is not None
    return client.find(Question(tool="extra", label="", query=text, kind="instant",
                                time=moment, pool=CLUSTER)) is not None


def recorded_form(client: Any, moment: Optional[str] = None) -> str:
    """Which form a day is checked in, from what it recorded.

    A client of saved replies (one with `find_text(text, moment)` or core's
    `find(question)`) says: "legacy" when it holds a reply to TRAFFIC_QUERY,
    else "pods" when it holds one to POD_TRAFFIC_QUERY, else "legacy" (the
    legacy text is then asked, and its miss is today's not-recorded stop).
    Any other client asks Prometheus live: always "pods"."""
    if client is None or not (hasattr(client, "find_text") or hasattr(client, "find")):
        return "pods"
    if recorded_text(client, TRAFFIC_QUERY, moment):
        return "legacy"
    if recorded_text(client, POD_TRAFFIC_QUERY, moment):
        return "pods"
    return "legacy"


def _ask_saved(client: Any, moment: Optional[str]) -> Any:
    def ask(key: str, label: str, text: str) -> Source:
        try:
            return client.ask(Question(tool="extra", label=label, query=text, kind="instant",
                                       time=moment, pool=CLUSTER))
        except ReplyNotRecorded as exc:
            return exc
    return ask


def recorded_sources(client: Any, moment: Optional[str] = None, *,
                     ask: Any = None, form: Optional[str] = None
                     ) -> tuple[str, dict[str, Source]]:
    """(form, {key: reply}) for the three questions of the day's form
    (recorded_form): "traffic", "epp_pools", "epp_pools_fallback". A
    client of saved replies that holds the endpoint-list reply
    (ENDPOINTS_QUERY, issue 177) also gives "endpoints"; a live run and a
    day that did not record it never do, so nothing new is asked.

    `ask(key, label, text)` asks one question the caller's way and returns
    its reply (or Unavailable, or ReplyNotRecorded); by default
    `client.ask(Question)`, with a miss returned as ReplyNotRecorded.
    `form` given: that form is asked, whatever the client is (a stored
    day replayed live against a local Prometheus keeps the day's form)."""
    form = _check_form(form) if form is not None else recorded_form(client, moment)
    ask = ask or _ask_saved(client, moment)
    out = {k: ask(k, question_label(k, form), q) for k, q in tool_questions(form)}
    if client is not None and (hasattr(client, "find_text") or hasattr(client, "find")) \
            and recorded_text(client, ENDPOINTS_QUERY, moment):
        out["endpoints"] = ask("endpoints", ENDPOINTS_LABEL, ENDPOINTS_QUERY)
    return form, out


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
    """(namespace, InferencePool) -> {"jobs", "pods"} seen on series with no
    EPP_LABEL: what can tell such an EPP apart (see the module doc)."""
    out: dict[tuple[str, str], dict[str, set[str]]] = {}
    for labels, _value in rows:
        if labels.get(EPP_LABEL) or not labels.get(pool_label):
            continue
        key = (labels.get("namespace") or default_namespace or "", labels[pool_label])
        e = out.setdefault(key, {"jobs": set(), "pods": set()})
        if labels.get(IDENTITY_LABEL):
            e["jobs"].add(labels[IDENTITY_LABEL])
        if labels.get("pod"):
            e["pods"].add(labels["pod"])
    return out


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
    if previous.get("schema") == CARRY_SCHEMA:
        # A pods day's carry (saved as the discovery) read by a legacy day:
        # its placements and main routers in the discovery's own shape.
        return {"inference_pools": {k: v.get("pool") for k, v in
                                    (previous.get("inference_pools") or {}).items()
                                    if isinstance(v, Mapping) and v.get("pool")},
                "active_epps": dict(previous.get("main_routers") or {}),
                "epp_pools": {}, "pool_share": dict(previous.get("pool_share") or {})}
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
                  form: str = "legacy",
                  carry: Optional[Mapping[str, Any]] = None,
                  endpoints: Source = None) -> dict[str, Any]:
    """Run the traffic check for every declared pool.

    traffic    reply to TRAFFIC_QUERY (requests per EPP); with form "pods",
               the reply to POD_TRAFFIC_QUERY (requests per pod)
    epp_pools  reply to EPP_POOL_QUERY, or a list of replies (e.g. with
               EPP_POOL_FALLBACK_QUERY); usable if any one is usable
    previous   the previous run's result (or its "discovery" part)
    form       "legacy" (the default: a day that recorded TRAFFIC_QUERY,
               checked exactly as before) or "pods" (see _check_pods)
    carry      form "pods" only: the day's frozen carry (carry_of)
    endpoints  form "pods" only: the reply to ENDPOINTS_QUERY. Used only
               when the carry says the day is scoped by endpoint lists
               (`scope_by_endpoints`, issue 177 step 2); see _check_pods.

    Returns {"schema": "traffic-check/1", "pools": {pool_id: block},
             "cluster": {...}, "discovery": {...}}; see README.md.
    """
    if form == "pods":
        return _check_pods(cluster, traffic, epp_pools, previous=previous, min_share=min_share,
                           default_namespace=default_namespace, carry=carry,
                           endpoints=endpoints)
    if form != "legacy":
        raise ValueError(f"unknown traffic check form {form!r} (known: {', '.join(FORMS)})")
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
    for ip in ips:
        e = idents.get((ns, ip)) or {}
        jobs |= set(e.get("jobs") or ())
        pods |= set(e.get("pods") or ())
    pool_epps = cluster.epps_for(pid)
    declared_match = [e for e in pool_epps if e.match is not None and e.role == "active"]
    if len(declared_match) > 1:
        # One declared router per InferencePool: the one whose job this is.
        mine = [e for e in declared_match if e.match.name == IDENTITY_LABEL
                and e.match.value in jobs]
        declared_match = mine or declared_match
    if declared_match:
        e = declared_match[0]
        if e.match.name != IDENTITY_LABEL or (jobs and jobs != {e.match.value}):
            if jobs:
                return {"error": f"cluster.yaml says pool {pid}'s EPP {e.name} is "
                                 f"{e.match.name}={e.match.value}, but the replies show "
                                 f"{IDENTITY_LABEL} {_fmt(sorted(jobs))} for "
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


def pool_block(result: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    """One pool's block of a check_traffic result: a declared pool's
    (`pools`), else a provisional pool's (`provisional_pools`). A pool in
    neither gets a stopped block that says so (a provisional pool is
    watched only on the days the check names it)."""
    block = result_block(result, pool_id)
    if block is not None:
        return block
    block = {"schema": TRAFFIC_SCHEMA, "pool_id": pool_id, "namespace": None,
             "status": "unknown", "epp_rules_stopped": False, "epps": [], "reasons": [],
             "changes": [], "to_confirm": [], "inference_pools": [],
             "other_inference_pools": []}
    _stop(block, "not_in_check", f"provisional pool {pool_id} is not in this check")
    return block


def _stop(block: dict[str, Any], kind: str, reason: str) -> None:
    block["status"] = "unknown"
    block["epp_rules_stopped"] = True
    block["stop_kind"] = kind
    block["reasons"].append(reason)


def _check_pods(cluster: Cluster, traffic: Source, epp_pools: Union[Source, Sequence[Source]], *,
                previous: Optional[Mapping[str, Any]], min_share: float,
                default_namespace: Optional[str],
                carry: Optional[Mapping[str, Any]],
                endpoints: Source = None) -> dict[str, Any]:
    """The traffic check for a pods-form day (check_traffic(form="pods")).

    traffic    reply to POD_TRAFFIC_QUERY
    epp_pools  the which-pool replies (EPP_POOL_QUERY and
               EPP_POOL_FALLBACK_QUERY); usable if any one is usable
    carry      the day's frozen carry; else `previous` when it is a carry
               or a legacy result (which seeds one), else no history

    Each pool's block holds today's keys in today's order, then: form,
    stop_kind, provisional, provisional_why, traffic_complete, routers,
    epp_pods, epp_selector, waiting_inference_pools, report. Statuses are
    ok, adapted, mixed or unknown, never setup_error; `to_confirm` is
    always empty (placements are report lines; rule d is one finding).
    A router whose traffic is missing stays measured: the block's
    `traffic_complete` is false and its status unknown, and nothing stops.
    A provisional block (rule d) is ok or unknown, with no `changes` and no
    `router_changes`: its routers are not the pool's own, so the one item
    is the possible new pool, and the discovery's active_epps leave it out.

    Endpoint lists (issue 177 step 2): when the carry says so
    (`scope_by_endpoints`) and the endpoint-list reply was read, each
    block also says where its servers come from: `servers_from`
    "endpoint_lists" with `endpoint_servers` (the pods the EPPs of every
    InferencePool of the pool listed that day), or "label" with
    `servers_why`. All or nothing per pool: a partial list would count too
    few servers. An InferencePool that carries traffic, is not placed
    (rule d, no candidate pool) and stem-matches no single declared pool
    in a namespace that holds one is watched as a provisional pool
    (provisional_pools): its block is under `provisional_pools`, never
    under `pools`. With the gate off, or the reply not read, nothing of
    this is added: the result is exactly as before.
    """
    if carry is None:
        carry = carry_from_previous(previous)
    carry = dict(carry or {})
    day = carry.get("day")
    first_day = carry.get("from_form") == "legacy" or bool(carry.get("seed"))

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

    routers, names = _routers_and_names(traffic_rows, pool_rows,
                                        default_namespace=default_namespace)
    facts = _ip_facts(routers)
    stop_kind: Optional[str] = None
    if traffic_rows is None:
        stop_kind = "traffic_reply"
    elif pool_rows is None:
        stop_kind = "which_pool_reply"
    placements = place_inference_pools(cluster, facts if stop_kind is None else {},
                                       carry if stop_kind is None else None, day=day)

    # Each InferencePool's servers from its EPPs' endpoint lists, only on a
    # day the carry marks so (its questions were asked with these scopes).
    lists: Optional[dict[tuple[str, str], dict[str, Any]]] = None
    lists_why: Optional[str] = None
    if carry.get(SCOPE_BY_ENDPOINTS):
        ep_rows, lists_why = read_rows(endpoints)
        if ep_rows is not None:
            lists = endpoint_servers_by_ip(ep_rows)
    provisional: dict[tuple[str, str], dict[str, Any]] = {}
    unwatched: dict[tuple[str, str], str] = {}
    if lists is not None and stop_kind is None:
        provisional, unwatched = provisional_pools(cluster, placements, facts, lists, carry,
                                                   day)

    def value(rk: RouterKey) -> Optional[float]:
        return routers[rk]["traffic"]

    def ips_of(rk: RouterKey) -> list[str]:
        return sorted(routers[rk]["ips"])

    total = None
    if traffic_rows is not None:
        total = float(sum(v for v in (value(k) for k in routers) if v is not None and v > 0))

    own_of: dict[str, list[tuple[str, str]]] = {}
    prov_of: dict[str, list[tuple[str, str]]] = {}
    for k, pl in sorted(placements.items()):
        if pl["pool"]:
            own_of.setdefault(pl["pool"], []).append(k)
        for pid in pl.get("candidates") or []:
            prov_of.setdefault(pid, []).append(k)
    for k, e in sorted(provisional.items()):
        own_of[e["pool"]] = [k]

    blocks: dict[str, dict[str, Any]] = {}
    prov_blocks: dict[str, dict[str, Any]] = {}
    serving_of: dict[str, list[str]] = {}
    todo = [(p, None) for p in cluster.pools] + [
        (Pool(id=e["pool"], namespace=k[0], inference_pools=(k[1],)), (k, e))
        for k, e in sorted(provisional.items())]
    for pool, prov_entry in todo:
        pid, ns = pool.id, pool.namespace
        declared_active = sorted(e.name for e in cluster.active_epps(pid))
        last_main = (carry.get("main_routers") or {}).get(pid)
        if last_main:
            expected, expected_from = sorted(last_main), "last_stored_day"
        else:
            expected, expected_from = declared_active, "cluster.yaml"
        own = own_of.get(pid, [])
        prov = prov_of.get(pid, [])
        pool_keys = own + prov
        members = sorted({rk for k in pool_keys for rk in (facts.get(k) or {}).get("routers", [])})
        prov_routers = {rk for k in prov for rk in (facts.get(k) or {}).get("routers", [])}
        block: dict[str, Any] = {
            "schema": TRAFFIC_SCHEMA,
            "pool_id": pid,
            "namespace": ns,
            "status": "unknown",
            "epp_rules_stopped": False,
            "epps": [],
            "expected_epps": expected,
            "expected_from": expected_from,
            "declared_active": declared_active,
            "min_share": min_share,
            "pool_traffic": None,
            "pool_share_of_cluster": None,
            "previous_pool_share_of_cluster": (carry.get("pool_share") or {}).get(pid),
            "top_epp": None,
            "top_share": None,
            "mode": pool.epp_mode,
            "primary_epp": None,
            "primary_epps": [],
            "router_changes": None,
            "shares": {},
            "traffic": {},
            "roles": {},
            "inference_pools": [],
            "other_inference_pools": [],
            "changes": [],
            "to_confirm": [],
            "reasons": [],
            "form": "pods",
            "stop_kind": None,
            "provisional": False,
            "provisional_why": [],
            "traffic_complete": traffic_rows is not None,
            "routers": {},
            "epp_pods": [],
            "epp_selector": None,
            "waiting_inference_pools": [],
            "report": [],
        }
        (blocks if prov_entry is None else prov_blocks)[pid] = block
        if prov_entry is not None:
            block.update(provisional_pool=True, inference_pool=prov_entry[0][1],
                         since=prov_entry[1]["since"])
        if lists is not None:
            block.update(_servers_from_lists(pid, own, prov, placements, facts, lists))
        by_lists = block.get("servers_from") == "endpoint_lists"
        reasons, report = block["reasons"], block["report"]
        for k in pool_keys:
            pl = placements[k]
            item = {"name": k[1], "source": pl["source"], "rule": pl["rule"],
                    "confirmed": pl["confirmed"], "why": pl["why"]}
            if k in prov:
                item["provisional"] = True
            block["inference_pools"].append(item)
            if pl["rule"] in ("b", "c"):
                report.append(f"InferencePool {k[1]} placed in pool {pid} by rule {pl['rule']}: "
                              f"{pl['why']}")
        if first_day and own and carry.get("seed"):
            seeded = [k[1] for k in own if placements[k]["rule"] == "carried"]
            if seeded:
                report.append(f"first pods day: InferencePool {_fmt(seeded)} carried over from "
                              f"the last legacy day ({carry.get('from_day') or 'not known'})")
        for k, pl in sorted(placements.items()):
            if k[0] != ns or pl["rule"] not in ("waiting", "d") or k in prov or k in own:
                continue
            t = (facts.get(k) or {}).get("traffic", 0.0)
            if pl["rule"] == "waiting" and pl.get("waiting_for") == pid:
                block["waiting_inference_pools"].append(k[1])
                report.append(f"InferencePool {k[1]} is waiting to be placed in pool {pid}: "
                              f"{pl['why']}; the pool keeps its own router today")
            if t != 0:
                block["other_inference_pools"].append(k[1])
                reasons.append(
                    f"namespace {ns} also holds InferencePool {k[1]}, which no declared pool "
                    f"claims; pool {pid}'s vLLM and GPU questions are scoped by "
                    + ("its servers in the day's endpoint lists" if by_lists else
                       "its server label and server names")
                    + ", not by namespace alone")
        for rk in members:
            n = names[rk][0]
            block["traffic"][n] = value(rk)
            e = cluster.epp(n, ns)
            block["roles"][n] = e.role if e is not None and e.pool == pid else "undeclared"

        if stop_kind == "traffic_reply":
            block["traffic_complete"] = False
            _stop(block, stop_kind, f"traffic per router is not available ({traffic_why}); "
                                    "cannot tell which router serves this pool")
            continue
        if stop_kind == "which_pool_reply":
            _stop(block, stop_kind, f"which InferencePool each router reports is not available "
                                    f"({pool_why}); cannot tell which routers belong to this pool")
            continue

        vals = {rk: value(rk) for rk in members}
        live = [rk for rk in members if (vals[rk] or 0) > 0]
        missing = [rk for rk in members if vals[rk] is None]
        pool_traffic = float(sum(vals[rk] for rk in live))
        block["pool_traffic"] = pool_traffic if members else None
        if pool_traffic > 0:
            shares = {rk: (max(v, 0.0) / pool_traffic if v is not None else None)
                      for rk, v in vals.items()}
            block["shares"] = {names[rk][0]: s for rk, s in shares.items()}
            top = max((rk for rk in members if shares[rk] is not None),
                      key=lambda rk: (shares[rk], names[rk][0]))
            block["top_epp"], block["top_share"] = names[top][0], shares[top]
        else:
            block["shares"] = {names[rk][0]: None for rk in members}
        if total:
            block["pool_share_of_cluster"] = pool_traffic / total if pool_traffic else 0.0
        if not live and not missing:
            seen = ", ".join(names[rk][0] for rk in members) or "none seen"
            unplaced = [f"{k[1]} ({pl['rule']})" for k, pl in sorted(placements.items())
                        if k[0] == ns and pl["rule"] in ("waiting", "d")]
            _stop(block, "no_router_traffic",
                  f"no router of pool {pid} carried traffic over the window (routers: {seen})"
                  + (f"; InferencePools in {ns} not placed: {', '.join(unplaced)}"
                     if unplaced else ""))
            continue
        if prov:
            block["provisional"] = True
            for k in prov:
                pl = placements[k]
                line = (f"pool {pid}'s own routers carried no traffic today, and InferencePool "
                        f"{k[1]} in {ns} could not be placed ({pl['why']}); its routers are "
                        f"measured as pool {pid}'s provisionally")
                block["provisional_why"].append(line)
                report.append(line)

        # The bridge (first pods day): a name from the legacy day that no
        # router in the namespace goes by today is not compared.
        if first_day and expected_from == "last_stored_day":
            today = {names[rk][0] for rk in routers if rk[0] == ns}
            dropped = [n for n in expected if n not in today]
            if dropped:
                expected = [n for n in expected if n in today]
                report.append(f"first pods day: expected router {_fmt(dropped)} is not a router "
                              "name under the new naming, so it is not compared")

        groups: dict[tuple[str, ...], list[RouterKey]] = {}
        for rk in members:
            groups.setdefault(tuple(i for i in ips_of(rk) if (ns, i) in pool_keys), []).append(rk)
        several = len(groups) > 1
        main: list[RouterKey] = []
        also: list[RouterKey] = []
        primaries: list[str] = []
        split: list[str] = []
        by_ip: dict[str, dict[str, Any]] = {}
        for ips, rks in sorted(groups.items()):
            label = " + ".join(ips) if ips else "(none reported)"
            t = float(sum(vals[rk] for rk in rks if (vals[rk] or 0) > 0))
            if t <= 0:
                if not any(vals[rk] is None for rk in rks):
                    reasons.append(f"no router of InferencePool {label} carried traffic over the "
                                   f"window (routers: {', '.join(names[rk][0] for rk in rks)})")
                continue
            gshares = {rk: (max(vals[rk], 0.0) / t if vals[rk] is not None else None)
                       for rk in rks}
            gtop = max((rk for rk in rks if gshares[rk] is not None),
                       key=lambda rk: (gshares[rk], names[rk][0]))
            if several:
                by_ip[label] = {"traffic": t, "top_epp": names[gtop][0],
                                "top_share": gshares[gtop],
                                "shares": {names[rk][0]: s for rk, s in gshares.items()}}
            glive = sorted((rk for rk in rks if (vals[rk] or 0) > 0), key=lambda rk: names[rk][0])
            if pool.epp_mode == "active-active":
                main += glive
                if gshares[gtop] >= min_share:
                    primaries.append(names[gtop][0])
                where = f", InferencePool {label}" if several else ""
                reasons.append(f"routers serving together (active-active{where}): "
                               + _fmt([f"{names[rk][0]} ({_pct(gshares[rk])})" for rk in glive]))
            elif gshares[gtop] >= min_share:
                main.append(gtop)
                primaries.append(names[gtop][0])
                also += [rk for rk in glive if rk != gtop]
                reasons.append(f"{names[gtop][0]} carries {_pct(gshares[gtop])} of "
                               + (f"InferencePool {label}'s" if several else f"pool {pid}'s")
                               + f" EPP traffic (limit {_pct(min_share)})")
            else:
                main += glive
                split.append(label)
                reasons.append(("traffic is split across " if not several else
                                f"InferencePool {label}'s traffic is split across ")
                               + _fmt([f"{names[rk][0]} ({_pct(gshares[rk])})" for rk in glive])
                               + f"; none carries {_pct(min_share)}; using all of them")
        if several:
            block["inference_pool_shares"] = by_ip
        main_names = sorted({names[rk][0] for rk in main})
        measured = sorted(set(main) | set(also) | set(missing), key=lambda rk: names[rk][0])
        measured_names = sorted({names[rk][0] for rk in measured})
        block["epps"] = measured_names
        block["primary_epps"] = sorted(set(primaries))
        block["primary_epp"] = primaries[0] if len(set(primaries)) == 1 else None
        also_names = sorted({names[rk][0] for rk in also})
        if also_names:
            reasons.append("also measured: " + _fmt([f"{n} ({_pct(block['shares'].get(n))})"
                                                     for n in also_names]))
        if first_day and expected_from == "last_stored_day" and not expected:
            expected = list(main_names)
            report.append("first pods day: nothing left to compare with, so the routers in use "
                          "are taken as expected")
        block["expected_epps"] = sorted(expected)
        if missing:
            block["traffic_complete"] = False
            block["status"] = "unknown"
            reasons.append(f"traffic of router {_fmt([names[rk][0] for rk in missing])} (pool "
                           f"{pid}) is missing; the shares are not complete, so the status "
                           "cannot be told. Every router of the pool is still measured")
        elif prov_entry is not None:
            # A provisional pool has no routers of its own to compare with:
            # the ones in use are its own.
            block["status"] = "mixed" if split else "ok"
            block["expected_epps"] = list(main_names)
            block["expected_from"] = "provisional_pool"
            serving_of[pid] = main_names
        elif prov:
            # Rule d: the routers are measured for the pool, but they are not
            # its own, so no change of its routers is judged (one item: the
            # possible new pool). The carry keeps the pool's own routers.
            block["status"] = "ok"
            if set(main_names) != set(expected):
                report.append(f"routers {_fmt(main_names)} are not compared with pool {pid}'s "
                              f"own ({_fmt(sorted(expected)) or 'none'}) while it runs "
                              "provisionally")
        elif pool.epp_mode == "active-active":
            joined = [n for n in main_names if n not in set(expected)]
            left = sorted(n for n in expected if n not in main_names)
            block["router_changes"] = {"joined": joined, "left": left}
            for n in joined:
                block["changes"].append(f"router {n} joined pool {pid}: it carried "
                                        f"{_pct(block['shares'].get(n))} of the traffic and was "
                                        "not in use on the last stored day")
            for n in left:
                block["changes"].append(f"router {n} carried no traffic: it left pool {pid}'s "
                                        "routers, or is down (the router check judges it)")
            block["status"] = "adapted" if joined else "ok"
            serving_of[pid] = main_names
        elif split:
            block["status"] = "mixed"
            if set(main_names) != set(expected):
                block["changes"].append(f"EPPs in use changed from {_fmt(sorted(expected))} to "
                                        f"{_fmt(main_names)}")
            serving_of[pid] = main_names
        elif set(main_names) == set(expected):
            block["status"] = "ok"
            serving_of[pid] = main_names
        else:
            block["status"] = "adapted"
            block["changes"].append(f"active EPP changed from {_fmt(sorted(expected))} to "
                                    f"{_fmt(main_names)}")
            serving_of[pid] = main_names

        main_set, also_set = set(main), set(also)
        for rk in members:
            r = routers[rk]
            v = vals[rk]
            serving = ("main" if rk in main_set else "also" if rk in also_set else
                       "not_known" if v is None else "quiet")
            block["routers"][names[rk][0]] = {
                "deployment": r["deployment"], "kind": r["kind"], "named_by": r["named_by"],
                "name_basis": names[rk][1], "pods": sorted(r["pods"]),
                "inference_pools": ips_of(rk), "ip_source": r["ip_source"], "traffic": v,
                "traffic_basis": ("requests" if "requests" in r["basis"]
                                  else "no_request_series"),
                "served_models": sorted(m for m, x in r["models"].items()
                                        if x is not None and x > 0),
                "models_complete": all(x is not None for x in r["models"].values()),
                "serving": serving, "provisional": rk in prov_routers,
                "jobs": sorted(r["jobs"]), "gateways": sorted(r["gateways"]),
            }
        block["epp_pods"] = sorted({p for rk in measured for p in routers[rk]["pods"]})
        if all(names[rk][1] == "app_label" for rk in measured):
            block["epp_selector"] = {"form": "app", "routers": [
                {"name": names[rk][0], "kind": "app_label"} for rk in measured]}
        else:
            with_pods = [rk for rk in measured if routers[rk]["pods"]]
            no_pods = [names[rk][0] for rk in measured if not routers[rk]["pods"]]
            others = sorted({p for rk, r in routers.items() if rk[0] == ns and rk not in measured
                             for p in r["pods"]})
            block["epp_selector"] = {"form": "pods", "routers": [
                {"name": routers[rk]["deployment"], "kind": routers[rk]["kind"],
                 "pods": sorted(routers[rk]["pods"])} for rk in with_pods],
                "other_pods": others}
            if block["epp_pods"]:
                block["epp_match"] = {"label": "pod", "values": block["epp_pods"],
                                      "source": "pods", "confirmed": True}
            if no_pods:
                reasons.append(f"router {_fmt(no_pods)} has no pod label on its series, so the "
                               "pod selector cannot hold it; it is measured in the traffic "
                               "check only")

    # A pool whose EPP rules stopped is listed with cluster.yaml's routers
    # and no block (the recorder's dry runs): it is scoped by label, so the
    # list and the snapshot run ask the same texts.
    for b in blocks.values():
        if b["epp_rules_stopped"] and b.get("servers_from") == "endpoint_lists":
            b.pop("endpoint_servers", None)
            b.update(servers_from="label",
                     servers_why="its EPP rules stopped today, so the day's list asks it by label")

    # Cluster-wide view and findings
    pools_of: dict[RouterKey, list[str]] = {}
    for k, pl in placements.items():
        for rk in (facts.get(k) or {}).get("routers", []):
            if pl["pool"]:
                pools_of.setdefault(rk, [])
                if pl["pool"] not in pools_of[rk]:
                    pools_of[rk].append(pl["pool"])
    findings: list[dict[str, Any]] = []
    if stop_kind is None:
        for k, pl in sorted(placements.items()):
            f = facts.get(k)
            if pl["rule"] != "d" or f is None or f["traffic"] == 0:
                continue
            rnames = sorted(names[rk][0] for rk in f["routers"])
            t = f["traffic"]
            how = f"{t:.0f}" if t is not None else "an unknown number of"
            cands = pl["candidates"]
            pp = (provisional.get(k) or {}).get("pool")
            findings.append({
                "kind": "possible_new_pool", "namespace": k[0], "inference_pool": k[1],
                "epps": rnames, "traffic": t, "rule": "d", "why": pl["why"],
                "provisional_for": list(cands),
                "message": f"namespace {k[0]}: router {_fmt(rnames)} carries {how} requests for "
                           f"InferencePool {k[1]}, which could not be placed in a pool "
                           f"({pl['why']}). "
                           + (f"Pool {_fmt(cands)} runs on it provisionally until it is placed."
                              if cands else
                              f"Watched from today as provisional pool {pp} (not in "
                              "cluster.yaml); name it, or merge it into a pool, in cluster.yaml."
                              if pp else "Possible new pool; not watched until it is "
                                         "added to cluster.yaml."),
                **({"provisional_pool": pp} if pp else {}),
            })
        for rk in sorted(routers):
            r = routers[rk]
            if r["ips"] or not ((r["traffic"] or 0) > 0):
                continue
            findings.append({
                "kind": "unmapped_epp_with_traffic", "namespace": rk[0], "epp": names[rk][0],
                "traffic": r["traffic"],
                "message": f"router {names[rk][0]} in namespace {rk[0]} carries "
                           f"{r['traffic']:.0f} requests but reports no InferencePool, so its "
                           "pool cannot be told",
            })

    def pool_source(rk: RouterKey) -> str:
        pls = [pl for k, pl in placements.items() if rk in (facts.get(k) or {}).get("routers", [])]
        if not pls:
            return "unmapped"
        if any(pl["pool"] for pl in pls):
            return sorted({pl["source"] for pl in pls if pl["pool"]})[0]
        return "undeclared"

    def rule_of(rk: RouterKey) -> Optional[str]:
        rules = sorted({pl["rule"] for k, pl in placements.items()
                        if rk in (facts.get(k) or {}).get("routers", [])})
        return " + ".join(rules) if rules else None

    cluster_block = {
        "schema": TRAFFIC_CLUSTER_SCHEMA,
        "inputs": {"traffic": traffic_why, "epp_pools": pool_why},
        "total_traffic": total,
        "epps": [{
            "namespace": rk[0], "name": names[rk][0], "display": names[rk][0],
            "traffic": value(rk), "inference_pools": ips_of(rk),
            "pool": pools_of[rk][0] if len(pools_of.get(rk) or []) == 1 else None,
            "pool_source": pool_source(rk),
            "declared_pool": (cluster.epp(names[rk][0], rk[0]).pool
                              if cluster.epp(names[rk][0], rk[0]) else None),
            "declared_role": (cluster.epp(names[rk][0], rk[0]).role
                              if cluster.epp(names[rk][0], rk[0]) else None),
            "pools": sorted(pools_of.get(rk) or []), "placement_rule": rule_of(rk),
        } for rk in sorted(routers, key=lambda rk: (rk[0], names[rk][0]))],
        "inference_pools": [{
            "namespace": k[0], "name": k[1], "pool": pl["pool"], "source": pl["source"],
            "confirmed": pl["confirmed"], "claimed_by": [pl["pool"]] if pl["pool"] else [],
            "rule": pl["rule"], "why": pl["why"], "placed_on": pl["placed_on"],
            "seen": k in facts, "traffic": (facts.get(k) or {}).get("traffic"),
            "ready": (facts.get(k) or {}).get("ready"),
            "served_models": (facts.get(k) or {}).get("served_models", []),
            "candidates": list(pl["candidates"]), "waiting_for": pl["waiting_for"],
            **({"provisional_pool": provisional[k]["pool"],
                "provisional_since": provisional[k]["since"]} if k in provisional else {}),
            **({"unwatched_why": unwatched[k]} if k in unwatched else {}),
        } for k, pl in sorted(placements.items())],
        "findings": findings,
        "form": "pods",
        "routers": [{
            "namespace": rk[0], "name": names[rk][0], "deployment": routers[rk]["deployment"],
            "kind": routers[rk]["kind"], "named_by": routers[rk]["named_by"],
            "name_basis": names[rk][1], "pods": sorted(routers[rk]["pods"]),
            "inference_pools": ips_of(rk), "ip_source": routers[rk]["ip_source"],
            "traffic": value(rk), "jobs": sorted(routers[rk]["jobs"]),
            "gateways": sorted(routers[rk]["gateways"]),
        } for rk in sorted(routers, key=lambda rk: (rk[0], names[rk][0]))],
    }
    if carry.get(SCOPE_BY_ENDPOINTS):
        cluster_block["endpoint_lists"] = (
            {"status": "ok", "inference_pools": {
                f"{k[0]}/{k[1]}": dict(v) for k, v in sorted((lists or {}).items())}}
            if lists is not None else {"status": lists_why})
    discovery = {
        "schema": DISCOVERY_SCHEMA,
        "active_epps": {pid: v for pid, v in serving_of.items() if v and pid in blocks},
        "inference_pools": {f"{k[0]}/{k[1]}": pl["pool"] for k, pl in sorted(placements.items())
                            if pl["pool"]},
        "epp_pools": {f"{rk[0]}/{names[rk][0]}": pools_of[rk][0] for rk in sorted(routers)
                      if len(pools_of.get(rk) or []) == 1},
        "pool_share": {pid: b["pool_share_of_cluster"] for pid, b in blocks.items()
                       if b["pool_share_of_cluster"] is not None},
    }
    out = {"schema": "traffic-check/1", "pools": blocks, "cluster": cluster_block,
           "discovery": discovery, "form": "pods", "check": PODS_CHECK}
    if prov_blocks:
        out["provisional_pools"] = prov_blocks
    return out


# --------------------------------------------------------------------------- #
# Which servers belong to which pool (C2)
# --------------------------------------------------------------------------- #


def infer_servers(cluster: Cluster, *, by_label: Source = None, server_pods: Source = None,
                  epp_servers: Optional[Mapping[Any, Iterable[str]]] = None,
                  traffic_result: Optional[Mapping[str, Any]] = None,
                  label_name: str = DEFAULT_SERVER_LABEL,
                  seen_pods: Optional[Mapping[str, Iterable[str]]] = None,
                  endpoints: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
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

    Endpoint lists (issue 177 step 2): a pool whose traffic block says
    `servers_from: "endpoint_lists"` gets its members from the day's
    endpoint lists (`endpoint_servers`), in any namespace. The label then
    gates nothing for it: no label note, and `servers_counted` is the list's
    count (the label count is kept as `servers_counted_by_label`). The label
    count rows (servers in no pool, in two by label) are worked out as
    before, with two exceptions: a pod an endpoint list names is left out of
    the pod rows, and a namespace where every pool and every InferencePool
    with traffic is scoped by the lists reports no count row (the label
    decides nothing there). The label stays the hint for servers no EPP
    routes to. A pod in two pools' endpoint lists is in two pools (its row
    says `"from": "endpoint_lists"`), and so is a pod in the lists of two
    InferencePools of different pools, also when one of those pools is
    counted by label for another reason. Provisional pools (the result's
    `provisional_pools`) are listed under `provisional_pools`.

    Servers in no endpoint list (issue 177 step 3, Rule 2): on a day whose
    endpoint lists were read (`endpoint_lists` status "ok"), a server in no
    list is not asked about. `unrouted` holds, per declared namespace:

      unrouted         every EPP the traffic check saw there gave a usable
                       list, and the namespace is scoped by the lists (or
                       the day's pod names are known and every pool there
                       has usable lists): the pods in no list (`pods`),
                       from `seen_pods` (the day's vLLM pods per namespace)
                       or the pod rows. A pod in some list is routed and
                       not reported, also when no pool owns its list yet
      names_not_known  the same, but no pod names were given for the day
      not_placed       an EPP there gave no endpoint list, or one whose
                       names are not pod names (`epps`, each with why;
                       also an unusable list no traffic row names): the
                       servers no pool claims by label (`servers`,
                       `label_values`) are not strays and not waste

    None of these goes to `unassigned`. A namespace where every EPP gave a
    usable list but a pool is still counted by label (for another reason)
    keeps today's `unassigned` rows only when the day's pod names are not
    known. `endpoints` is the day's endpoint_report: it says which EPP gave
    no list at all. A day without the lists has no `unrouted` key.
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

    blocks = dict((traffic_result or {}).get("pools") or {})
    prov_blocks = dict((traffic_result or {}).get("provisional_pools") or {})

    def listed(block: Any) -> Optional[list[str]]:
        if isinstance(block, Mapping) and block.get("servers_from") == "endpoint_lists" \
                and block.get("endpoint_servers"):
            return sorted(str(x) for x in block["endpoint_servers"])
        return None

    by_lists = {pid: v for pid, v in ((pid, listed(b)) for pid, b in
                                      [*blocks.items(), *prov_blocks.items()]) if v is not None}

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

    # A pod two pools' endpoint lists both name is in two pools.
    list_owner: dict[tuple[str, str], set[str]] = {}
    for pid, pods in by_lists.items():
        ns = (cluster.pool(pid).namespace if pid in cluster.pool_ids()
              else str((prov_blocks.get(pid) or {}).get("namespace") or ""))
        for pod in pods:
            list_owner.setdefault((ns, pod), set()).add(pid)
    ip_rows = [r for r in (((traffic_result or {}).get("cluster") or {})
                           .get("inference_pools") or []) if isinstance(r, Mapping)]

    def list_scoped(ns: str) -> bool:
        """Every declared pool in the namespace, and every InferencePool
        with traffic there, is scoped by the endpoint lists: the label
        decides nothing there, so its count rows report nothing."""
        here = cluster.pools_in_namespace(ns)
        if not here or any(p.id not in by_lists for p in here):
            return False
        for r in ip_rows:
            if r.get("namespace") != ns or r.get("traffic") == 0:
                continue
            cands = list(r.get("candidates") or [])
            owner = r.get("pool") or r.get("provisional_pool") or (
                cands[0] if len(cands) == 1 else None)
            if owner not in by_lists:
                return False
        return True

    # Rule 2 (issue 177 step 3): which namespaces' servers in no list are
    # not asked about, and why.
    lists_block = ((traffic_result or {}).get("cluster") or {}).get("endpoint_lists") or {}
    lists_status = lists_block.get("status") if isinstance(lists_block, Mapping) else None
    ip_lists: dict[tuple[str, str], Mapping[str, Any]] = {}
    for k, v in ((lists_block.get("inference_pools") or {}) if lists_status == "ok"
                 else {}).items():
        lns, _, lip = str(k).partition("/")
        if isinstance(v, Mapping):
            ip_lists[(lns, lip)] = v
    listed_in: dict[str, set[str]] = {}
    for (lns, _lip), v in ip_lists.items():
        if v.get("state") == "usable":
            listed_in.setdefault(lns, set()).update(str(x) for x in v.get("servers") or [])
    gave_none: dict[str, list[dict[str, str]]] = {}
    if lists_status == "ok":
        rep = endpoints if isinstance(endpoints, Mapping) and endpoints.get("status") == "ok" \
            else {}
        no_list = {(str(e.get("namespace")), str(e.get("epp"))) for e in rep.get("epps") or []
                   if isinstance(e, Mapping) and e.get("state") == "no_list"}
        for r in ((traffic_result or {}).get("cluster") or {}).get("epps") or []:
            if not isinstance(r, Mapping):
                continue
            ens = str(r.get("namespace") or "")
            name = str(r.get("display") or r.get("name") or "(no name)")
            if (ens, name) in no_list:
                gave_none.setdefault(ens, []).append({"epp": name, "why": "gave no endpoint list"})
                continue
            for ip in r.get("inference_pools") or []:
                e = ip_lists.get((ens, str(ip)))
                if e is None:
                    gave_none.setdefault(ens, []).append(
                        {"epp": name, "why": f"gave no endpoint list for InferencePool {ip}"})
                elif e.get("state") != "usable":
                    gave_none.setdefault(ens, []).append(
                        {"epp": name, "why": f"gave an endpoint list for InferencePool {ip} "
                                             f"that is not usable ({e.get('why')})"})
        # From the lists themselves: an unusable list no traffic row names
        # (its EPP is in the endpoint report, or matches no EPP), and an
        # unmatched entry with no InferencePool, also leave pods unplaced.
        told = {(ns, w) for ns, es in gave_none.items() for x in es
                for w in [str(x.get("why") or "")]}
        who: dict[tuple[str, str], str] = {}
        for e in rep.get("epps") or []:
            if isinstance(e, Mapping):
                for ip in e.get("inference_pools") or []:
                    who.setdefault((str(e.get("namespace") or ""), str(ip)), str(e.get("epp")))
        for e in rep.get("unmatched") or []:
            if not isinstance(e, Mapping):
                continue
            ens, eip = str(e.get("namespace") or ""), str(e.get("inference_pool") or "")
            name = str(e.get("epp_app") or e.get("epp_pod") or "(no name)")
            if not eip:
                gave_none.setdefault(ens, []).append(
                    {"epp": name, "why": "gave an endpoint list that names no InferencePool"})
            else:
                who.setdefault((ens, eip), name)
        for (lns, lip), v in sorted(ip_lists.items()):
            why = (f"gave an endpoint list for InferencePool {lip} that is not usable "
                   f"({v.get('why')})")
            if v.get("state") == "usable" or (lns, why) in told:
                continue
            gave_none.setdefault(lns, []).append(
                {"epp": who.get((lns, lip), f"(of InferencePool {lip})"), "why": why})

    # Pod names the day gives per namespace: from `seen_pods`, or the pod rows.
    names_seen: dict[str, set[str]] = {}
    for k, v in (seen_pods or {}).items():
        if v:
            names_seen.setdefault(str(k), set()).update(str(p) for p in v)
    for lab, _v in pod_rows or []:
        if lab.get("namespace") and lab.get("pod"):
            names_seen.setdefault(str(lab["namespace"]), set()).add(str(lab["pod"]))

    def lists_cover(ns: str) -> bool:
        """Every declared pool in the namespace is scoped by the lists, or
        each of its InferencePools has a usable list: a pod in no list is
        then routed by no EPP we see."""
        for p in cluster.pools_in_namespace(ns):
            if p.id in by_lists:
                continue
            ips = [str(x.get("name")) for x in (blocks.get(p.id) or {}).get("inference_pools")
                   or [] if isinstance(x, Mapping)] + [str(x) for x in p.inference_pools]
            if not ips or any((ip_lists.get((ns, ip)) or {}).get("state") != "usable"
                              for ip in ips):
                return False
        return True

    def ns_state(ns: str) -> Optional[str]:
        """"not_placed", "unrouted" or None (today's rules). A namespace not
        scoped by the lists is "unrouted" too when its pods' names are known
        and the lists cover every pool there: a pod in some list is routed
        (no card), a pod in no list is a footnote."""
        if lists_status != "ok":
            return None
        if gave_none.get(ns):
            return "not_placed"
        if list_scoped(ns):
            return "unrouted"
        return "unrouted" if names_seen.get(ns) and lists_cover(ns) else None

    not_placed_rows: dict[str, list[tuple[str, int]]] = {}
    row_pods: dict[str, dict[str, set[str]]] = {"unrouted": {}, "not_placed": {}}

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
            if list_scoped(ns):
                if len(owners) == 1:
                    counted[owners[0]] = (counted[owners[0]] or 0) + n
                elif not owners and ns_state(ns) == "not_placed":
                    not_placed_rows.setdefault(ns, []).append((val, n))
                continue
            if not owners and ns_state(ns) == "not_placed":
                not_placed_rows.setdefault(ns, []).append((val, n))
            elif not owners and ns_state(ns) == "unrouted":
                pass   # split by pod name: in a list is routed, in none a footnote
            elif not owners:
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
            if not pod or not cluster.pools_in_namespace(ns) or (ns, pod) in list_owner \
                    or pod in listed_in.get(ns, set()):
                continue   # an endpoint list names it: the label is not asked
            val = lab.get(label_name) or ""
            if ns_state(ns) == "unrouted" and (list_scoped(ns) or not pools_for_value(ns, val)):
                row_pods["unrouted"].setdefault(ns, set()).add(pod)
                continue   # in no list, and every EPP there gave one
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
    # Each usable list's owner (placed, provisional, or its one candidate
    # pool): a pod listed under InferencePools of different pools is in two
    # pools, also when one of them is counted by label for another reason.
    ip_owner: dict[tuple[str, str], set[str]] = {}
    for r in ip_rows:
        key = (str(r.get("namespace") or ""), str(r.get("name") or ""))
        e = ip_lists.get(key)
        if e is None or e.get("state") != "usable":
            continue
        cands = list(r.get("candidates") or [])
        owner = r.get("pool") or r.get("provisional_pool") or (
            cands[0] if len(cands) == 1 else None)
        if not owner:
            continue
        for pod in e.get("servers") or []:
            ip_owner.setdefault((key[0], str(pod)), set()).add(str(owner))
    for k, owners in ip_owner.items():
        if len(owners) > 1:
            list_owner.setdefault(k, set()).update(owners)
    for (ns, pod), owners in sorted(list_owner.items()):
        if len(owners) > 1:
            in_two.append({"namespace": ns, "label_value": None, "servers": 1, "pod": pod,
                           "pools": sorted(owners), "from": "endpoint_lists",
                           "message": f"server {pod} in {ns} is in the endpoint lists of pools "
                                      f"{_fmt(sorted(owners))}"})
    for (ns, pod), owners in sorted(pod_pools.items()):
        if not owners and ns_state(ns) == "not_placed":
            row_pods["not_placed"].setdefault(ns, set()).add(pod)
        elif not owners:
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
        eps = by_lists.get(pool.id)
        if eps is not None:
            # The endpoint lists say which servers are the pool's: the label
            # gates nothing here.
            n = len(eps)
            if pool.expected_servers is not None and n != pool.expected_servers:
                notes.append(f"{n} servers in the endpoint lists; cluster.yaml expects "
                             f"{pool.expected_servers}")
            pools_out[pool.id] = {
                "namespace": pool.namespace,
                "shared_namespace": ns_shared(pool.namespace),
                "server_label": None,
                "server_label_source": "not_needed",
                "servers_counted": n,
                "servers_counted_by_label": counted[pool.id],
                "expected_servers": pool.expected_servers,
                "servers": list(eps),
                "servers_from": "endpoint_lists",
                "notes": notes,
            }
            continue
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
        why = (blocks.get(pool.id) or {}).get("servers_why")
        if why:
            pools_out[pool.id]["servers_from"] = "label"
            pools_out[pool.id]["servers_why"] = str(why)
    findings.extend(u["message"] for u in unassigned)
    findings.extend(t["message"] for t in in_two)
    out = {"schema": SERVERS_SCHEMA, "label_name": label_name,
           "inputs": {"by_label": count_why, "server_pods": pod_why,
                      "epp_servers": "ok" if epp_servers else "not given"},
           "pools": pools_out, "unassigned": unassigned, "in_two_pools": in_two,
           "findings": findings}
    if lists_status is not None:
        out["inputs"]["endpoint_lists"] = lists_status
    if lists_status == "ok":
        out["unrouted"] = {"namespaces": _unrouted_namespaces(
            cluster, ns_state, list_scoped, seen_pods, listed_in, row_pods, not_placed_rows,
            gave_none, pod_rows is not None, label_name,
            {k for k, owners in pod_pools.items() if owners})}
    if prov_blocks:
        out["provisional_pools"] = {
            pid: {"namespace": b.get("namespace"), "inference_pool": b.get("inference_pool"),
                  "servers": by_lists.get(pid) or []}
            for pid, b in sorted(prov_blocks.items())}
    return out


def _unrouted_namespaces(cluster: Cluster, ns_state: Any, list_scoped: Any,
                         seen_pods: Optional[Mapping[str, Iterable[str]]],
                         listed_in: Mapping[str, set[str]],
                         row_pods: Mapping[str, Mapping[str, set[str]]],
                         not_placed_rows: Mapping[str, list[tuple[str, int]]],
                         gave_none: Mapping[str, list[dict[str, str]]],
                         have_pod_rows: bool, label_name: str,
                         owned: Iterable[tuple[str, str]] = ()) -> dict[str, dict[str, Any]]:
    """infer_servers' `unrouted` namespaces (Rule 2): only those with
    something to say. In a namespace scoped by the lists every pool's
    servers are listed, so a seen pod in no list is in no pool: named as
    unrouted, or as not placed when an EPP there gave no usable list."""
    out: dict[str, dict[str, Any]] = {}
    for ns in cluster.namespaces():
        st = ns_state(ns)
        seen = None if seen_pods is None or not seen_pods.get(ns) else \
            {str(p) for p in seen_pods[ns]}
        if st == "unrouted":
            pods = set(row_pods["unrouted"].get(ns) or ())
            if seen is not None:
                pods |= seen - set(listed_in.get(ns) or ())
            elif not have_pod_rows:
                out[ns] = {"state": "names_not_known",
                           "why": "no stored vLLM series for this day"}
                continue
            if not list_scoped(ns):
                # A pod a pool counted by label claims by its label is that pool's.
                pods -= {p for n2, p in owned if n2 == ns}
            if pods:
                out[ns] = {"state": "unrouted", "pods": sorted(pods)}
        elif st == "not_placed":
            rows = list(not_placed_rows.get(ns) or [])
            entry: dict[str, Any] = {
                "state": "not_placed", "servers": sum(n for _v, n in rows),
                "label_name": label_name,
                "label_values": sorted({v for v, _n in rows}),
                "epps": [dict(e) for e in gave_none.get(ns) or []]}
            pods = set(row_pods["not_placed"].get(ns) or ())
            if seen is not None and list_scoped(ns):
                pods |= seen - set(listed_in.get(ns) or ())
            if pods:
                entry["pods"] = sorted(pods)
                entry["servers"] = max(entry["servers"], len(pods))
            if entry["servers"]:
                out[ns] = entry
    return out


def server_label_for(servers_result: Mapping[str, Any], pool_id: str) -> Optional[ServerLabel]:
    """The label to pass to scope.pool_scope(server_label=...), or None."""
    lab = (servers_result.get("pools", {}).get(pool_id) or {}).get("server_label")
    return ServerLabel(lab["name"], lab["value"]) if lab else None


def servers_for(servers_result: Mapping[str, Any], pool_id: str) -> Optional[list[str]]:
    """The pool's server names (for scope.pool_scope(servers=...)), or None."""
    return (servers_result.get("pools", {}).get(pool_id) or {}).get("servers")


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

#: Exact text of the recorder's endpoint-list question
#: (ascender/recorder/record.py EXTRA_QUERIES_ENDPOINTS). The EPP's own pod
#: and app labels are kept, so two EPPs that report the same InferencePool
#: stay apart.
ENDPOINTS_QUERY = ("group by (namespace, pod, app_kubernetes_io_name, name, "
                   "model_server_endpoint) "
                   "(last_over_time(llm_d_epp_per_endpoint_queue_size[1d]))")
ENDPOINTS_LABEL = "epp_endpoints.per_endpoint_queue_size"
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
