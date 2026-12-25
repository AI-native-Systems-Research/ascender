"""The traffic questions: their texts, reading the recorded answers, and
parsing the EPP rows. The shared names of the traffic check live here too."""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from detectors.core.replies import CLUSTER, Question, Reply, ReplyNotRecorded, vector_rows
from detectors.core.scope import DEPLOYMENT_POD_RE, STATEFULSET_POD_RE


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
#: Exact text of the recorder's endpoint-list question
#: (ascender/recorder/record.py EXTRA_QUERIES_ENDPOINTS). The EPP's own pod
#: and app labels are kept, so two EPPs that report the same InferencePool
#: stay apart.
ENDPOINTS_QUERY = ("group by (namespace, pod, app_kubernetes_io_name, name, "
                   "model_server_endpoint) "
                   "(last_over_time(llm_d_epp_per_endpoint_queue_size[1d]))")
ENDPOINTS_LABEL = "epp_endpoints.per_endpoint_queue_size"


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
    """The workload a pod belongs to: a Deployment's pod less its two random
    parts (<rs hash>-<pod id>), a StatefulSet's pod less its ordinal (as
    placement.py reads them). Any other name less its last two parts."""
    for form in (_DEPLOYMENT_POD, _STATEFULSET_POD):
        m = form.fullmatch(pod)
        if m:
            return m.group(1)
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
