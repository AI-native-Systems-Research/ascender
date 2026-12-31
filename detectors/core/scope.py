"""cluster.yaml, per-pool query variables, substitution, and the query linter.

A query template names no namespace and no EPP. It uses variables instead:

    $VLLM_SELECTOR       vLLM servers of the pool
    $NAMESPACE_SELECTOR  the pool's namespace
    $EPP_SELECTOR        the EPP(s) in use for the pool
    $DCGM_SELECTOR       the pool's GPUs (DCGM exporter labels)
    $ROLE_LABEL          the label that holds prefill/decode
    $NAMESPACE           the bare namespace (display only)
    $EPP_ACTIVE          the bare EPP name(s) (display only)
    $LOOKBACK            the range window, e.g. 1d
    $PREFILL_INDEX_PRODUCERS  prefix producers whose index holds prefill pods,
                         on picks recorded under endpoint_role "prefill"
    $DECODE_INDEX_PRODUCERS   the same for decode pods and "decode"
    $PREFILL_PODS        how many prefill pods the pool expects
    $DECODE_PODS         how many decode pods it expects

The two producer variables come from the pool's rules/fitted.yaml
(`prefix_producers`, inferred at onboarding from the EPP config), not from
cluster.yaml: `pool_scope` leaves them out (`substitute` then says why), and a
tool that reads the fit fills them with `with_prefix_producers`.

See README.md for the exact rendering. `substitute` refuses an unknown
variable, and a known one that cannot be rendered for this pool (for
example the EPP selector when the pool's EPP rules are stopped).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence, Union

ROLES = ("active", "spare", "retired")
#: How a pool's routers (EPPs) serve (cluster.yaml's `epp_mode`). "one": one
#: router serves and the rest are spare (the default). "failover": several
#: routers, one serving at a time. "active-active": every active router may
#: serve at the same time. With several InferencePools, the mode applies
#: inside each InferencePool's own routers.
EPP_MODES = ("one", "failover", "active-active")
DEFAULT_EPP_MODE = "one"
#: A pool ID names folders (tool-state/<pool>/, runs/.../<pool>/, a tool's
#: state/<pool>/). Letters, digits, "-" and "_", starting with a letter or
#: digit, at most 80 long: no "/", "..", "." and no leading "_" (kept for
#: "_cluster" and "_logs").
SAFE_POOL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
#: The words dropped from the end of an InferencePool name to get its stem
#: (maple-production-decode and maple-production share one).
ROLE_TOKENS = ("prefill", "decode", "p", "d")
DEFAULT_ROLE_LABEL = "llm_d_ai_role"
DEFAULT_LOOKBACK = "1d"

VARIABLES: tuple[str, ...] = (
    "VLLM_SELECTOR", "NAMESPACE_SELECTOR", "EPP_SELECTOR", "DCGM_SELECTOR",
    "ROLE_LABEL", "NAMESPACE", "EPP_ACTIVE", "LOOKBACK",
    "PREFILL_INDEX_PRODUCERS", "DECODE_INDEX_PRODUCERS",
    "PREFILL_PODS", "DECODE_PODS",
)
#: Not a variable: the marker that says $EPP_SELECTOR is the pods form. A
#: plain mapping given to substitute() carries it ("EPP_FORM" or "$EPP_FORM")
#: with the value EPP_FORM_PODS; a PoolScope carries it as `epp_form`.
EPP_FORM_KEY = "EPP_FORM"
EPP_FORM_PODS = "pods"
#: The expected pod count per role, from cluster.yaml's `expected_pods`. A
#: rule that needs "how many pods should report" uses these instead of a
#: number of its own: a fixed number states one cluster's shape and is wrong
#: on every other pool. A pool that declares no count for the role leaves the
#: variable unavailable, and `substitute` then says so.
POD_COUNT_VARIABLES: Mapping[str, str] = {
    "prefill": "PREFILL_PODS", "decode": "DECODE_PODS"}
#: The prefix producer variables, by the endpoint_role they read. Each one
#: renders `endpoint_role="<role>", plugin_name=~"<producers>"`: the
#: producers whose index holds pods of that role, on the picks recorded under
#: that role. Only there is reason="filtered" a real loss (a producer that
#: indexes the other role counts every token those pods hold as filtered).
PREFIX_PRODUCER_VARIABLES: Mapping[str, str] = {
    "prefill": "PREFILL_INDEX_PRODUCERS", "decode": "DECODE_INDEX_PRODUCERS"}
#: What a producer's index can hold, as onboarding reads it from the EPP
#: config's kvEventsConfig podLabelSelector. "all": no role in the selector
#: (or both). Under a prefill/decode split such an index mixes role filtering
#: into `filtered`, so it is read for no role. A pool with one scheduling
#: profile has no split: its picks are recorded as "decode", and onboarding
#: writes "decode" for an index of every pod.
INDEX_ROLES: tuple[str, ...] = ("prefill", "decode", "all")
PREFIX_PRODUCERS_NOT_READ = ("comes from the pool's rules/fitted.yaml (prefix_producers), "
                             "which this tool did not read")
SELECTOR_VARIABLES: tuple[str, ...] = ("VLLM_SELECTOR", "NAMESPACE_SELECTOR", "EPP_SELECTOR",
                                       "DCGM_SELECTOR")
DISPLAY_VARIABLES: tuple[str, ...] = ("NAMESPACE", "EPP_ACTIVE")

#: `$NAME` where NAME starts with a letter or `_`. `$1` and `${1}` (label_replace
#: replacements) are not variables.
VARIABLE_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


class ScopeError(ValueError):
    """Base for every error in this module."""


class ClusterConfigError(ScopeError):
    """cluster.yaml is missing, unreadable or wrong."""


class UnknownVariable(ScopeError):
    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"unknown variable ${name}; known: "
                         + ", ".join(f"${v}" for v in VARIABLES))


class VariableUnavailable(ScopeError):
    def __init__(self, name: str, reason: str) -> None:
        self.name = name
        self.reason = reason
        super().__init__(f"${name} cannot be used for this pool: {reason}")


# --------------------------------------------------------------------------- #
# cluster.yaml
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ServerLabel:
    name: str
    value: str


@dataclass(frozen=True)
class Pool:
    id: str
    namespace: str
    server_label: Optional[ServerLabel] = None
    model: Optional[str] = None
    gpu_type: Optional[str] = None
    expected_servers: Optional[int] = None
    #: The first InferencePool name its EPPs report (confirmed). A pool may
    #: declare more than one (`inference_pools`): with prefill and decode
    #: behind two routers, each router reports its own InferencePool.
    inference_pool: Optional[str] = None
    role_label: str = DEFAULT_ROLE_LABEL
    #: Expected pod count per role (prefill, decode, epp, proxy, ...), in
    #: cluster.yaml order. None: not declared (never 0).
    expected_pods: Optional[Mapping[str, int]] = field(default=None, compare=False)
    extra: Mapping[str, Any] = field(default_factory=dict, compare=False)
    #: Every InferencePool the pool declares, in cluster.yaml order (one, or
    #: several: `inference_pool: [a, b]`). Filled from `inference_pool` when
    #: not given, so a pool built with one name has it here too.
    inference_pools: tuple[str, ...] = ()
    #: How the pool's routers serve (EPP_MODES); "one" when not given.
    epp_mode: str = DEFAULT_EPP_MODE

    def __post_init__(self) -> None:
        ips = tuple(self.inference_pools)
        if not ips and self.inference_pool:
            ips = (self.inference_pool,)
        object.__setattr__(self, "inference_pools", ips)
        if ips and self.inference_pool is None:
            object.__setattr__(self, "inference_pool", ips[0])


@dataclass(frozen=True)
class Epp:
    name: str
    pool: str
    role: str
    since: Optional[str] = None
    #: For an EPP whose series carry no app_kubernetes_io_name: the label
    #: that tells it apart (its scrape job), as the owner confirmed it.
    match: Optional[ServerLabel] = None


def name_stem(name: str) -> str:
    """An InferencePool name less its role words at the end (ROLE_TOKENS):
    maple-production-decode -> maple-production."""
    parts = str(name).split("-")
    while len(parts) > 1 and parts[-1] in ROLE_TOKENS:
        parts.pop()
    return "-".join(parts)


def safe_pool_id(text: str) -> Optional[str]:
    """A pool ID made from a name (anything but letters, digits, - and _
    becomes -), or None when none can be made."""
    pid = re.sub(r"[^A-Za-z0-9_-]+", "-", str(text)).strip("-_")[:80]
    return pid if SAFE_POOL_ID.match(pid or "-") else None


@dataclass(frozen=True)
class Cluster:
    cluster_id: str
    pools: tuple[Pool, ...]
    epps: tuple[Epp, ...] = ()
    prometheus: Optional[Mapping[str, Any]] = None
    source: str = ""
    #: Provisional pools (issue 177 step 2): InferencePools watched from the
    #: day they carry traffic, before cluster.yaml names them. Never in
    #: cluster.yaml: only a temporary copy the recorder and the runner make
    #: lists them (`provisional_pools:`). `pool()` finds them; `pools`,
    #: `pool_ids()` and the namespace helpers stay the declared ones.
    provisional: tuple[Pool, ...] = ()

    def pool(self, pool_id: str) -> Pool:
        for p in (*self.pools, *self.provisional):
            if p.id == pool_id:
                return p
        raise ScopeError(f"pool {pool_id!r} is not declared in cluster.yaml "
                         f"(declared: {[p.id for p in self.pools]})")

    def pool_ids(self) -> list[str]:
        return [p.id for p in self.pools]

    def watched_pool_ids(self) -> list[str]:
        """The declared pools, then the provisional ones."""
        return [p.id for p in (*self.pools, *self.provisional)]

    def is_provisional(self, pool_id: str) -> bool:
        return any(p.id == pool_id for p in self.provisional)

    def pools_in_namespace(self, namespace: str) -> list[Pool]:
        return [p for p in self.pools if p.namespace == namespace]

    def shares_namespace(self, pool_id: str) -> bool:
        """True when the pool's namespace holds more than one declared pool."""
        return len(self.pools_in_namespace(self.pool(pool_id).namespace)) > 1

    def narrows_by_label(self, pool_id: str) -> bool:
        """True when rows in the pool's namespace must be narrowed to the
        pool's own: several declared pools share it, or the pool declares a
        server_label (its namespace may hold an InferencePool the owner did
        not pick, issues #252 and #351). The rule `collect.infer.pod_pools`
        uses. `shares_namespace` stays "more than one declared pool"."""
        return self.shares_namespace(pool_id) or self.pool(pool_id).server_label is not None

    def namespaces(self) -> list[str]:
        return sorted({p.namespace for p in self.pools})

    def epps_for(self, pool_id: str, roles: Optional[Iterable[str]] = None) -> list[Epp]:
        wanted = set(roles) if roles is not None else None
        return [e for e in self.epps if e.pool == pool_id and (wanted is None or e.role in wanted)]

    def active_epps(self, pool_id: str) -> list[Epp]:
        return self.epps_for(pool_id, ("active",))

    def epp_mode(self, pool_id: str) -> str:
        """How the pool's routers serve (EPP_MODES)."""
        return self.pool(pool_id).epp_mode

    def routers(self, pool_id: str) -> list[Epp]:
        """The pool's watched routers: every EPP declared `active` or `spare`
        (a spare is a standby in a failover pool). Who serves is never read
        from here: it is worked out from the data (ascender/routers.py)."""
        return self.epps_for(pool_id, ("active", "spare"))

    def epp(self, name: str, namespace: Optional[str] = None) -> Optional[Epp]:
        """The declared EPP with this name (in this namespace, when given)."""
        for e in self.epps:
            if e.name == name and (namespace is None or self.pool(e.pool).namespace == namespace):
                return e
        return None


def _text(value: Any, where: str, *, required: bool = True) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ClusterConfigError(f"{where} is required")
        return None
    if isinstance(value, (dict, list, tuple, set)):
        raise ClusterConfigError(f"{where} must be text, got {type(value).__name__}")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value).strip()


def _inference_pools(value: Any, where: str) -> tuple[str, ...]:
    """`inference_pool`: one name, or a list of names (a pool behind several
    routers, such as prefill and decode). () when not given."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return ()
    if isinstance(value, (list, tuple)):
        if not value:
            raise ClusterConfigError(f"{where} is an empty list; give one name or a list "
                                     "of names, or leave it out")
        names = [_text(v, f"{where}[{i}]") for i, v in enumerate(value)]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ClusterConfigError(f"{where} names {dupes} twice")
        return tuple(names)
    return (_text(value, where),)


def cluster_from_dict(doc: Mapping[str, Any], source: str = "") -> Cluster:
    """Build and check a Cluster from parsed cluster.yaml."""
    if not isinstance(doc, Mapping):
        raise ClusterConfigError(f"{source or 'cluster.yaml'} must be a mapping")
    cluster_id = _text(doc.get("cluster_id"), "cluster_id")
    prometheus = doc.get("prometheus")
    if prometheus is not None and not isinstance(prometheus, Mapping):
        raise ClusterConfigError("prometheus must be a mapping")

    raw_pools = doc.get("pools")
    if not isinstance(raw_pools, list) or not raw_pools:
        raise ClusterConfigError("pools must be a non-empty list")
    pools: list[Pool] = []
    known = {"id", "namespace", "server_label", "model", "gpu_type", "expected_servers",
             "inference_pool", "role_label", "expected_pods", "epp_mode"}
    for i, rp in enumerate(raw_pools):
        where = f"pools[{i}]"
        if not isinstance(rp, Mapping):
            raise ClusterConfigError(f"{where} must be a mapping")
        pid = _text(rp.get("id"), f"{where}.id")
        if not SAFE_POOL_ID.match(pid):
            raise ClusterConfigError(
                f"{where}.id {pid!r} cannot be used as a folder name. Use letters, digits, "
                "'-' and '_', starting with a letter or digit, at most 80 long.")
        ns = _text(rp.get("namespace"), f"{where}.namespace")
        label = None
        rl = rp.get("server_label")
        if rl is not None:
            if not isinstance(rl, Mapping):
                raise ClusterConfigError(f"{where}.server_label must be {{name, value}}")
            label = ServerLabel(_text(rl.get("name"), f"{where}.server_label.name"),
                                _text(rl.get("value"), f"{where}.server_label.value"))
        expected = rp.get("expected_servers")
        if expected is not None:
            if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
                raise ClusterConfigError(f"{where}.expected_servers must be a whole number >= 0")
        pods = rp.get("expected_pods")
        if pods is not None:
            if not isinstance(pods, Mapping) or not pods:
                raise ClusterConfigError(f"{where}.expected_pods must be a mapping of role to "
                                         "a whole number, e.g. {prefill: 8, decode: 16}")
            for role, n in pods.items():
                if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                    raise ClusterConfigError(
                        f"{where}.expected_pods.{role} must be a whole number >= 0, got {n!r}")
            pods = {str(k): v for k, v in pods.items()}
        ips = _inference_pools(rp.get("inference_pool"), f"{where}.inference_pool")
        mode = _text(rp.get("epp_mode"), f"{where}.epp_mode", required=False) \
            or DEFAULT_EPP_MODE
        if mode not in EPP_MODES:
            raise ClusterConfigError(
                f"{where}.epp_mode must be one of {', '.join(EPP_MODES)}, got {mode!r} (one: "
                "one router serves and the rest are spare; failover: one serves at a time; "
                "active-active: every active router serves at the same time)")
        pools.append(Pool(
            id=pid, namespace=ns, server_label=label,
            model=_text(rp.get("model"), f"{where}.model", required=False),
            gpu_type=_text(rp.get("gpu_type"), f"{where}.gpu_type", required=False),
            expected_servers=expected,
            inference_pool=ips[0] if ips else None, inference_pools=ips,
            role_label=_text(rp.get("role_label"), f"{where}.role_label", required=False)
            or DEFAULT_ROLE_LABEL,
            expected_pods=pods, epp_mode=mode,
            extra={k: v for k, v in rp.items() if k not in known},
        ))
    ids = [p.id for p in pools]
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        raise ClusterConfigError(f"pool ids must be unique; repeated: {dupes}")
    claimed: dict[tuple[str, str], str] = {}
    for p in pools:
        for ip in p.inference_pools:
            k = (p.namespace, ip)
            if k in claimed:
                raise ClusterConfigError(f"pools {claimed[k]!r} and {p.id!r} both declare "
                                         f"inference_pool {ip!r} in {p.namespace}")
            claimed[k] = p.id
    labels: dict[tuple[str, ServerLabel], str] = {}
    for p in pools:
        if p.server_label:
            k = (p.namespace, p.server_label)
            if k in labels:
                raise ClusterConfigError(f"pools {labels[k]!r} and {p.id!r} declare the same "
                                         f"server_label in {p.namespace}")
            labels[k] = p.id

    raw_epps = doc.get("epps") or []
    if not isinstance(raw_epps, list):
        raise ClusterConfigError("epps must be a list")
    epps: list[Epp] = []
    for i, re_ in enumerate(raw_epps):
        where = f"epps[{i}]"
        if not isinstance(re_, Mapping):
            raise ClusterConfigError(f"{where} must be a mapping")
        name = _text(re_.get("name"), f"{where}.name")
        pool = _text(re_.get("pool"), f"{where}.pool")
        if pool not in ids:
            raise ClusterConfigError(f"{where}.pool {pool!r} is not a declared pool ({ids})")
        role = _text(re_.get("role"), f"{where}.role")
        if role not in ROLES:
            raise ClusterConfigError(f"{where}.role must be one of {list(ROLES)}, got {role!r}")
        match = None
        rm = re_.get("match")
        if rm is not None:
            if not isinstance(rm, Mapping):
                raise ClusterConfigError(f"{where}.match must be {{label, value}}")
            match = ServerLabel(_text(rm.get("label"), f"{where}.match.label"),
                                _text(rm.get("value"), f"{where}.match.value"))
        epps.append(Epp(name=name, pool=pool, role=role,
                        since=_text(re_.get("since"), f"{where}.since", required=False),
                        match=match))
    seen: dict[tuple[str, str], str] = {}
    ns_of = {p.id: p.namespace for p in pools}
    for e in epps:
        k = (ns_of[e.pool], e.name)
        if k in seen:
            raise ClusterConfigError(f"EPP {e.name!r} is declared twice in {k[0]}")
        seen[k] = e.pool
    provisional: list[Pool] = []
    raw_prov = doc.get("provisional_pools") or []
    if not isinstance(raw_prov, list):
        raise ClusterConfigError("provisional_pools must be a list")
    for i, rp in enumerate(raw_prov):
        where = f"provisional_pools[{i}]"
        if not isinstance(rp, Mapping):
            raise ClusterConfigError(f"{where} must be a mapping")
        pid = _text(rp.get("id"), f"{where}.id")
        if not SAFE_POOL_ID.match(pid):
            raise ClusterConfigError(f"{where}.id {pid!r} cannot be used as a folder name")
        if pid in ids or pid in {p.id for p in provisional}:
            raise ClusterConfigError(f"{where}.id {pid!r} is already a pool's id")
        provisional.append(Pool(id=pid, namespace=_text(rp.get("namespace"), f"{where}.namespace"),
                                inference_pools=(_text(rp.get("inference_pool"),
                                                       f"{where}.inference_pool"),)))
    return Cluster(cluster_id=cluster_id, pools=tuple(pools), epps=tuple(epps),
                   prometheus=dict(prometheus) if prometheus else None, source=source,
                   provisional=tuple(provisional))


def load_cluster(path: Union[str, Path]) -> Cluster:
    """Read and check cluster.yaml."""
    import yaml
    p = Path(path).expanduser()
    if p.is_dir():
        raise ClusterConfigError(f"cluster.yaml is a folder, not a file: {p}")
    if not p.is_file():
        raise ClusterConfigError(f"cluster.yaml not found: {p}")
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ClusterConfigError(f"{p} is not UTF-8 text ({exc})") from exc
    except OSError as exc:
        raise ClusterConfigError(f"{p} can't be read: {exc}") from exc
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ClusterConfigError(f"{p} is not valid YAML: {exc}") from exc
    return cluster_from_dict(doc or {}, source=str(p))


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

_RE_SPECIAL = set(".^$*+?()[]{}|\\")


def promql_string(value: str) -> str:
    """A PromQL double-quoted string literal."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def regex_alternation(values: Iterable[str]) -> str:
    """`a|b|c` (sorted, de-duplicated), each value with regex specials escaped."""
    out = []
    for v in sorted(set(values)):
        out.append("".join("\\" + ch if ch in _RE_SPECIAL else ch for ch in v))
    return "|".join(out)


def matcher(label: str, value: str) -> str:
    """`label="value"`"""
    return f"{label}={promql_string(value)}"


def set_matcher(label: str, values: Sequence[str]) -> str:
    """One value: `label="v"`. Several: `label=~"a|b"` (sorted, escaped)."""
    vals = sorted(set(values))
    if not vals:
        raise ScopeError(f"no values for {label}")
    if len(vals) == 1:
        return matcher(label, vals[0])
    return f"{label}=~{promql_string(regex_alternation(vals))}"


#: The letters Kubernetes uses for a ReplicaSet hash and a pod's random
#: suffix (no vowels, no 0, 1 or 3), so a word in a name never looks like one.
POD_HASH_CHARS = "bcdfghjklmnpqrstvwxz2456789"
_HASH = f"[{POD_HASH_CHARS}]"
#: A Deployment's pod: <deployment>-<6 to 10 hash letters>-<5 letters>.
DEPLOYMENT_POD_RE = f"-{_HASH}{{6,10}}-{_HASH}{{5}}"
#: A StatefulSet's pod: <statefulset>-<ordinal>.
STATEFULSET_POD_RE = "-(0|[1-9][0-9]*)"
#: Router kinds a pod pattern can stand for (core.traffic.router_identity).
POD_KINDS = ("deployment", "statefulset", "pod")


def _escape_regex(value: str) -> str:
    return "".join("\\" + ch if ch in _RE_SPECIAL else ch for ch in value)


def pod_pattern(name: str, kind: str) -> str:
    """The regex for every pod of one router: a Deployment's pods (any
    ReplicaSet), a StatefulSet's pods (any ordinal), or one lone pod."""
    if kind == "deployment":
        return _escape_regex(name) + DEPLOYMENT_POD_RE
    if kind == "statefulset":
        return _escape_regex(name) + STATEFULSET_POD_RE
    if kind == "pod":
        return _escape_regex(name)
    raise ScopeError(f"router {name}: no pod pattern for kind {kind!r} "
                     f"(known: {', '.join(POD_KINDS)})")


def pod_pattern_matcher(routers: Iterable[Mapping[str, Any]], *,
                        avoid: Iterable[str] = ()) -> tuple[str, list[str]]:
    """(`pod=~"<pattern>"`, notes) for the routers [{"name", "kind",
    "pods"}] of one pool in one namespace.

    A pattern covers every ReplicaSet of a Deployment, so a window longer
    than the day still sees the old pods. It must never match another
    router's pods seen that day (`avoid`): when it would, that router is
    listed by its own pods instead, and a note says so. Sorted, so the same
    routers always give the same text."""
    others = sorted(set(avoid))
    parts: set[str] = set()
    notes: list[str] = []
    for r in routers:
        name, kind = str(r["name"]), str(r["kind"])
        pattern = pod_pattern(name, kind)
        clash = [p for p in others if re.fullmatch(pattern, p)]
        if clash and kind != "pod":
            pods = sorted(str(p) for p in r.get("pods") or [])
            if not pods:
                raise ScopeError(f"router {name}'s pod pattern matches another router's pods "
                                 f"({', '.join(clash)}), and its own pods are not given")
            parts.update(_escape_regex(p) for p in pods)
            notes.append(f"router {name}'s pod pattern would also match {', '.join(clash)}, "
                         "so its questions list its own pods instead")
        else:
            parts.add(pattern)
    if not parts:
        raise ScopeError("no routers for a pod selector")
    return f"pod=~{promql_string('|'.join(sorted(parts)))}", notes


@dataclass(frozen=True)
class PoolScope:
    """The variables for one pool, ready for `substitute`."""

    cluster_id: str
    pool_id: str
    namespace: str
    values: Mapping[str, str]          # name (no $) -> rendered text
    unavailable: Mapping[str, str]     # name (no $) -> why it cannot be rendered
    shared_namespace: bool
    epps: tuple[str, ...]
    epps_from: str                     # "traffic" | "cluster.yaml"
    server_label: Optional[ServerLabel]
    server_label_source: str           # "not_needed" | "cluster.yaml" | "inferred" | "missing"
    notes: tuple[str, ...] = ()
    #: Set only when the EPP selector is not the app label: {"label", "values",
    #: "source", "confirmed"} (core.traffic, an EPP told apart by its job).
    epp_match: Optional[Mapping[str, Any]] = None
    #: The traffic check's main router when several EPPs are measured: the
    #: one that carried at least its min_share (None: no such one, or only
    #: one EPP in use). A hand-written $EPP_ACTIVE baseline is its.
    primary_epp: Optional[str] = None
    #: True when the pool runs on routers whose InferencePool could not be
    #: placed (core.traffic, rule d): its results are watch-only.
    provisional: bool = False
    #: Where the pool's servers came from: "endpoint_lists" (the day's EPP
    #: endpoint lists, issue 177 step 2) or "label" (today's rules).
    servers_from: str = "label"
    #: Why the endpoint lists were not used for a pool on a day that has
    #: them (the traffic block's `servers_why`), else None.
    servers_why: Optional[str] = None
    #: True for a provisional pool (watched before cluster.yaml names it).
    provisional_pool: bool = False
    #: "pods" when $EPP_SELECTOR is the pods form (`namespace="ns",
    #: pod=~"..."`, built by pool_scope from a pods-form traffic block), else
    #: "app". substitute() writes the namespace once only for "pods": a value
    #: of the same shape built another way (headroom's shared-name prefix on a
    #: declared pod label) is legacy text and keeps its repeat.
    epp_form: str = "app"

    def mapping(self) -> dict[str, str]:
        """The values as a plain mapping for substitute(), with the pods-form
        marker (EPP_FORM_KEY) when it applies, so it renders as the scope."""
        return {**self.values, **({EPP_FORM_KEY: EPP_FORM_PODS} if self.epp_form == EPP_FORM_PODS
                                  else {})}

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready, for a snapshot's stored variable values. A pods-form
        scope also stores the marker (`$EPP_FORM: pods`) with its variables,
        so the stored mapping renders the same texts; an app-form one stores
        exactly what it did before."""
        stored = {f"${k}": self.values[k] for k in VARIABLES if k in self.values}
        if self.epp_form == EPP_FORM_PODS:
            stored[f"${EPP_FORM_KEY}"] = EPP_FORM_PODS
        return {
            "cluster_id": self.cluster_id, "pool_id": self.pool_id, "namespace": self.namespace,
            "variables": stored,
            "unavailable": {f"${k}": self.unavailable[k] for k in VARIABLES if k in self.unavailable},
            "shared_namespace": self.shared_namespace, "epps": list(self.epps),
            "epps_from": self.epps_from,
            "server_label": ({"name": self.server_label.name, "value": self.server_label.value}
                             if self.server_label else None),
            "server_label_source": self.server_label_source, "notes": list(self.notes),
        } | ({"epp_match": dict(self.epp_match)} if self.epp_match else {}) \
          | ({"primary_epp": self.primary_epp} if self.primary_epp else {}) \
          | ({"provisional": True} if self.provisional else {}) \
          | ({"servers_from": "endpoint_lists"} if self.servers_from == "endpoint_lists"
             else {}) \
          | ({"servers_why": self.servers_why} if self.servers_why else {}) \
          | ({"provisional_pool": True} if self.provisional_pool else {})


def pool_scope(cluster: Cluster, pool_id: str, *, active_epps: Optional[Sequence[str]] = None,
               traffic: Optional[Mapping[str, Any]] = None, lookback: str = DEFAULT_LOOKBACK,
               server_label: Optional[ServerLabel] = None,
               servers: Optional[Sequence[str]] = None) -> PoolScope:
    """The variables for one pool.

    EPPs, first match wins:
      1. `traffic` (this pool's traffic block): its `epps`; when its
         `epp_rules_stopped` is true, $EPP_SELECTOR and $EPP_ACTIVE are
         unavailable, with the block's status and reasons as the reason.
      2. `active_epps` as given.
      3. cluster.yaml's EPPs with role `active`.
    `server_label` is an inferred label (from `traffic.infer_servers`), used
    only when the namespace holds several pools and cluster.yaml has none.
    `servers` are the pool's server (pod) names, needed for $DCGM_SELECTOR
    only when the namespace holds several pools.

    The namespace also counts as holding several pools when the traffic
    block names an undeclared InferencePool there (`other_inference_pools`):
    that pool's servers and GPUs carry the same namespace, so the namespace
    alone would count them as this pool's.

    A pods-form block (core.traffic, `form: "pods"`) whose `epp_selector`
    has form "pods" renders $EPP_SELECTOR as `namespace="ns", pod=~"..."`
    (pod_pattern_matcher). With form "app" it renders today's app-label
    text. Its `provisional` flag is kept in the scope.

    Endpoint lists (issue 177 step 2): a block whose `servers_from` is
    "endpoint_lists" gives the pool's servers (`endpoint_servers`, the pods
    the EPPs of its InferencePools listed that day). Then, in every
    namespace, $VLLM_SELECTOR is `namespace="ns", pod=~"a|b"` and
    $DCGM_SELECTOR is `exported_namespace="ns", exported_pod=~"a|b"` over
    the same pods (one pod: `="a"`; regex characters escaped). The server
    label is then not needed, and `servers` is not used. Any other block:
    today's rules, unchanged.
    """
    pool = cluster.pool(pool_id)
    ns = pool.namespace
    is_prov = cluster.is_provisional(pool_id)
    others = [str(x) for x in (traffic or {}).get("other_inference_pools") or []]
    shares = len([p for p in cluster.pools if p.namespace == ns and p.id != pool_id]) > 0 \
        if is_prov else cluster.shares_namespace(pool_id)
    shared = shares or bool(others) or is_prov
    eps = sorted({str(x) for x in (traffic or {}).get("endpoint_servers") or []})
    by_lists = (traffic or {}).get("servers_from") == "endpoint_lists" and bool(eps)
    values: dict[str, str] = {}
    unavailable: dict[str, str] = {}
    notes: list[str] = []
    if others and not shares and not by_lists:
        notes.append(f"namespace {ns} also holds undeclared InferencePool {', '.join(others)}; "
                     f"pool {pool_id}'s vLLM and GPU questions need its server label and names")

    values["NAMESPACE"] = ns
    values["NAMESPACE_SELECTOR"] = matcher("namespace", ns)
    values["ROLE_LABEL"] = pool.role_label
    values["LOOKBACK"] = str(lookback)

    # Expected pods per role. A pool that declares none (or none for the
    # role) leaves the variable unavailable: a rule that needs the count
    # cannot be asked here, and substitute() says why.
    for role, var in POD_COUNT_VARIABLES.items():
        n = (pool.expected_pods or {}).get(role)
        if n is None:
            where = "it declares no expected_pods" if not pool.expected_pods else \
                f"its expected_pods has no {role}"
            unavailable[var] = (f"pool {pool_id} does not say how many {role} pods it "
                                f"expects ({where} in cluster.yaml)")
        else:
            values[var] = str(int(n))

    # vLLM servers
    label_source = "not_needed"
    label = None
    if by_lists:
        values["VLLM_SELECTOR"] = f'{values["NAMESPACE_SELECTOR"]}, {set_matcher("pod", eps)}'
    elif is_prov:
        unavailable["VLLM_SELECTOR"] = (f"provisional pool {pool_id} has no usable endpoint "
                                        "list today, so its servers cannot be told")
    elif not shared:
        values["VLLM_SELECTOR"] = values["NAMESPACE_SELECTOR"]
    else:
        if pool.server_label is not None:
            label, label_source = pool.server_label, "cluster.yaml"
            if server_label is not None and server_label != pool.server_label:
                notes.append(f"inferred server label {server_label.name}={server_label.value} "
                             f"differs from cluster.yaml's {pool.server_label.name}="
                             f"{pool.server_label.value}; cluster.yaml's is used")
        elif server_label is not None:
            label, label_source = server_label, "inferred"
            notes.append(f"server label {server_label.name}={server_label.value} is inferred, "
                         "not confirmed in cluster.yaml")
        else:
            label_source = "missing"
        if label is not None:
            values["VLLM_SELECTOR"] = f'{values["NAMESPACE_SELECTOR"]}, {matcher(label.name, label.value)}'
        else:
            unavailable["VLLM_SELECTOR"] = (f"namespace {ns} holds several pools and pool {pool_id} "
                                            "has no server label (declare server_label in "
                                            "cluster.yaml, or pass an inferred one)")

    # GPUs
    dcgm_ns = matcher("exported_namespace", ns)
    if by_lists:
        values["DCGM_SELECTOR"] = f"{dcgm_ns}, {set_matcher('exported_pod', eps)}"
    elif is_prov:
        unavailable["DCGM_SELECTOR"] = (f"provisional pool {pool_id} has no usable endpoint "
                                        "list today, so its servers cannot be told")
    elif not shared:
        values["DCGM_SELECTOR"] = dcgm_ns
    elif servers:
        values["DCGM_SELECTOR"] = f"{dcgm_ns}, {set_matcher('exported_pod', list(servers))}"
    else:
        unavailable["DCGM_SELECTOR"] = (f"namespace {ns} holds several pools; GPU metrics carry no "
                                        "pool label, so the pool's server names are needed")

    # EPPs
    epps: list[str]
    if traffic is not None:
        epps_from = "traffic"
        epps = [str(e) for e in traffic.get("epps") or []]
        if traffic.get("epp_rules_stopped"):
            why = "; ".join(str(r) for r in traffic.get("reasons") or []) or "no reason given"
            reason = f"EPP rules are stopped for pool {pool_id} (traffic {traffic.get('status')}): {why}"
            unavailable["EPP_SELECTOR"] = reason
            unavailable["EPP_ACTIVE"] = reason
            epps = []
    elif active_epps is not None:
        epps_from = "traffic"
        epps = [str(e) for e in active_epps]
    else:
        epps_from = "cluster.yaml"
        epps = [e.name for e in cluster.active_epps(pool_id)]
    epps = sorted(set(epps))
    epp_form = "app"
    primary = (traffic or {}).get("primary_epp")
    primary = str(primary) if primary and len(epps) > 1 and str(primary) in epps else None
    # An EPP with no app label goes by another label (its job): from the
    # traffic block when the check told it apart, else from cluster.yaml.
    epp_match: Optional[dict[str, Any]] = None
    if traffic is not None and traffic.get("epp_match") and epps:
        epp_match = dict(traffic["epp_match"])
    elif traffic is None and epps:
        declared = [cluster.epp(n, ns) for n in epps]
        if declared and all(e is not None and e.match is not None for e in declared):
            labels = {e.match.name for e in declared}
            if len(labels) == 1:
                epp_match = {"label": labels.pop(), "values": sorted(e.match.value for e in declared),
                             "source": "cluster.yaml", "confirmed": True}
    # The pods form (core.traffic, form "pods"): a pool whose routers are not
    # each named by one app label value goes by its routers' pods. The
    # namespace is inside the selector: pod names are unique per namespace
    # only. A labelled pool's block says form "app": today's text, below.
    selector = (traffic or {}).get("epp_selector") if traffic is not None \
        and traffic.get("form") == "pods" else None
    if epps and selector and selector.get("form") == "pods" and selector.get("routers"):
        pods, pod_notes = pod_pattern_matcher(selector["routers"],
                                              avoid=selector.get("other_pods") or ())
        values["EPP_SELECTOR"] = f'{values["NAMESPACE_SELECTOR"]}, {pods}'
        values["EPP_ACTIVE"] = ",".join(epps)
        notes.extend(pod_notes)
        epp_form = EPP_FORM_PODS
    elif epps and selector and selector.get("form") == "pods":
        reason = (f"pool {pool_id}'s routers {', '.join(epps)} carry no pod label, so no pod "
                  "selector can hold them")
        unavailable["EPP_SELECTOR"] = reason
        unavailable["EPP_ACTIVE"] = reason
        epp_match = None
    elif epps and epp_match:
        values["EPP_SELECTOR"] = set_matcher(str(epp_match["label"]),
                                             [str(v) for v in epp_match["values"]])
        values["EPP_ACTIVE"] = ",".join(epps)
        if not epp_match.get("confirmed"):
            notes.append(f"EPP {','.join(epps)} has no app_kubernetes_io_name label; its "
                         f"questions use {epp_match['label']} (inferred, not confirmed)")
    elif epps:
        values["EPP_SELECTOR"] = set_matcher("app_kubernetes_io_name", epps)
        values["EPP_ACTIVE"] = ",".join(epps)
    elif "EPP_SELECTOR" not in unavailable:
        reason = f"pool {pool_id} has no EPP in use"
        unavailable["EPP_SELECTOR"] = reason
        unavailable["EPP_ACTIVE"] = reason

    return PoolScope(cluster_id=cluster.cluster_id, pool_id=pool_id, namespace=ns, values=values,
                     unavailable=unavailable, shared_namespace=shared, epps=tuple(epps),
                     epps_from=epps_from, server_label=label, server_label_source=label_source,
                     notes=tuple(notes), epp_match=epp_match, primary_epp=primary,
                     provisional=bool((traffic or {}).get("provisional")), epp_form=epp_form,
                     servers_from="endpoint_lists" if by_lists else "label",
                     servers_why=(str((traffic or {}).get("servers_why"))
                                  if not by_lists and (traffic or {}).get("servers_why")
                                  else None),
                     provisional_pool=is_prov)


def prefix_producer_values(index_roles: Optional[Mapping[str, str]], *, pool_id: str,
                           source: str) -> tuple[dict[str, str], dict[str, str]]:
    """($PREFILL_INDEX_PRODUCERS, $DECODE_INDEX_PRODUCERS) as (values,
    unavailable), from a pool's producer -> index role map (None: the fit
    does not say).

    A role no producer indexes renders `plugin_name=""`, which matches no
    producer's series: those picks have no producer whose `filtered` can be
    read, and a rule joins the two roles with `or`. When neither role has
    one, both are unavailable, so the rule asks nothing and says why: a
    number from the wrong producers is never given."""
    if index_roles is None:
        why = (f"{source} does not say which pods each prefix producer's index holds for pool "
               f"{pool_id} (pools.{pool_id}.prefix_producers). Onboarding infers it from the "
               "EPP config, and the owner confirms it in rules/fitted.yaml")
        return {}, {v: why for v in PREFIX_PRODUCER_VARIABLES.values()}
    values: dict[str, str] = {}
    for role, var in PREFIX_PRODUCER_VARIABLES.items():
        names = sorted(n for n, r in index_roles.items() if r == role)
        values[var] = (f'endpoint_role="{role}", '
                       + (set_matcher("plugin_name", names) if names else 'plugin_name=""'))
    if not any(r in PREFIX_PRODUCER_VARIABLES for r in index_roles.values()):
        why = (f"no prefix producer of pool {pool_id} has an index that holds only one role "
               f"({source}: {dict(sorted(index_roles.items()))}), so no producer's "
               "reason=\"filtered\" is a real loss")
        return {}, {v: why for v in PREFIX_PRODUCER_VARIABLES.values()}
    return values, {}


def with_prefix_producers(scope: PoolScope, index_roles: Optional[Mapping[str, str]], *,
                          source: str) -> PoolScope:
    """The scope with the two prefix producer variables filled from the
    pool's fit (or marked unavailable, with the reason)."""
    from dataclasses import replace
    values, unavailable = prefix_producer_values(index_roles, pool_id=scope.pool_id,
                                                 source=source)
    keep_v = {k: v for k, v in scope.values.items() if k not in PREFIX_PRODUCER_VARIABLES.values()}
    keep_u = {k: v for k, v in scope.unavailable.items()
              if k not in PREFIX_PRODUCER_VARIABLES.values()}
    return replace(scope, values={**keep_v, **values}, unavailable={**keep_u, **unavailable})


def variables_in(template: str) -> list[str]:
    """Variable names in a template, in order of first use, without `$`."""
    out: list[str] = []
    for m in VARIABLE_RE.finditer(template):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def pods_epp_without_namespace(values: Mapping[str, str]) -> Optional[str]:
    """For a pods-form $EPP_SELECTOR (`<$NAMESPACE_SELECTOR>, pod=~"..."`,
    marked by EPP_FORM_KEY = "pods"), the value without its leading namespace
    part (`pod=~"..."`). None for any other value.

    Keyed on the marker, not on how the value looks: headroom's shared-name
    prefix on a declared pod label (`namespace="ns", pod=~"a|b"`) has the
    same shape, and is legacy text that keeps its repeat."""
    if values.get(EPP_FORM_KEY) != EPP_FORM_PODS:
        return None
    ns, epp = values.get("NAMESPACE_SELECTOR"), values.get("EPP_SELECTOR")
    if ns and epp and epp.startswith(f"{ns}, pod=~"):
        return epp[len(ns) + 2:]
    return None


def _blocks_with_namespace_and_epp(template: str) -> list[tuple[int, int]]:
    """(start, end) of every `{...}` selector block that holds both
    $NAMESPACE_SELECTOR and $EPP_SELECTOR. Quoted strings are skipped, so a
    brace inside a regex never counts as a block."""
    masked = _mask_strings(template)
    out = []
    for m in re.finditer(r"\{[^{}]*\}", masked):
        block = template[m.start():m.end()]
        if uses_variable(block, "NAMESPACE_SELECTOR") and uses_variable(block, "EPP_SELECTOR"):
            out.append((m.start(), m.end()))
    return out


def substitute(template: str, scope: Union[PoolScope, Mapping[str, str]]) -> str:
    """Fill every `$NAME`. Raises UnknownVariable for a name not in VARIABLES,
    VariableUnavailable for a known one this pool cannot render. A plain
    mapping may use keys with or without `$`.

    A pods-form $EPP_SELECTOR already holds the namespace
    (`namespace="ns", pod=~"..."`). In a `{...}` block that also has
    $NAMESPACE_SELECTOR it renders without that part, so the block names the
    namespace once. Everywhere else, and for every other value, it renders
    as it is. The pods form is told by its marker: a PoolScope's `epp_form`,
    or EPP_FORM_KEY ("EPP_FORM" or "$EPP_FORM") = "pods" in a plain mapping
    (PoolScope.mapping(), or a snapshot's stored variables), so both give
    the same text."""
    if isinstance(scope, PoolScope):
        values, unavailable = scope.mapping(), scope.unavailable
    else:
        values = {k.lstrip("$"): v for k, v in scope.items()}
        unavailable = {}
    short_epp = pods_epp_without_namespace(values)
    blocks = _blocks_with_namespace_and_epp(template) if short_epp is not None else []

    def fill(m: "re.Match[str]") -> str:
        name = m.group(1)
        if name not in VARIABLES:
            raise UnknownVariable(name)
        if short_epp is not None and name == "EPP_SELECTOR" and \
                any(a <= m.start() < b for a, b in blocks):
            return short_epp
        if name in values:
            return values[name]
        default = (PREFIX_PRODUCERS_NOT_READ if name in PREFIX_PRODUCER_VARIABLES.values()
                   else "not provided")
        raise VariableUnavailable(name, unavailable.get(name, default))

    return VARIABLE_RE.sub(fill, template)


def uses_variable(template: str, name: str) -> bool:
    return re.search(r"\$" + re.escape(name.lstrip("$")) + r"(?![A-Za-z0-9_])", template) is not None


def uses_epp_selector(template: str) -> bool:
    """Does the question depend on the pool's EPP? Decided by reading the
    question: it uses $EPP_SELECTOR or $EPP_ACTIVE. The rule pack skips such
    questions when the pool's EPP rules are stopped."""
    return uses_variable(template, "EPP_SELECTOR") or uses_variable(template, "EPP_ACTIVE")


# --------------------------------------------------------------------------- #
# Reading selectors out of PromQL
# --------------------------------------------------------------------------- #

_IDENT = r"[A-Za-z_:][A-Za-z0-9_:]*"
_KEYWORDS = frozenset({
    "abs", "absent", "absent_over_time", "acos", "acosh", "asin", "asinh", "atan", "atanh",
    "avg", "avg_over_time", "bottomk", "ceil", "changes", "clamp", "clamp_max", "clamp_min",
    "cos", "cosh", "count", "count_over_time", "count_values", "day_of_month", "day_of_week",
    "day_of_year", "days_in_month", "deg", "delta", "deriv", "exp", "floor", "group",
    "histogram_avg", "histogram_count", "histogram_fraction", "histogram_quantile",
    "histogram_stddev", "histogram_stdvar", "histogram_sum", "holt_winters", "hour", "idelta",
    "increase", "irate", "label_join", "label_replace", "last_over_time", "limitk",
    "limit_ratio", "ln", "log10", "log2", "mad_over_time", "max", "max_over_time", "min",
    "min_over_time", "minute", "month", "pi", "predict_linear", "present_over_time",
    "quantile", "quantile_over_time", "rad", "rate", "resets", "round", "scalar", "sgn", "sin",
    "sinh", "sort", "sort_by_label", "sort_by_label_desc", "sort_desc", "sqrt", "stddev",
    "stddev_over_time", "stdvar", "stdvar_over_time", "sum", "sum_over_time", "tan", "tanh",
    "time", "timestamp", "topk", "vector", "year",
    "by", "without", "on", "ignoring", "group_left", "group_right", "offset", "bool",
    "and", "or", "unless", "atan2", "inf", "nan", "Inf", "NaN",
})


@dataclass(frozen=True)
class Selector:
    name: Optional[str]     # metric name; None for a bare `{...}` with no __name__
    matchers: str           # the `{...}` block as written, or "" for a bare name
    start: int              # offset in the query


def _mask_strings(text: str) -> str:
    """Same length; the inside of every quoted string becomes spaces."""
    out = list(text)
    quote: Optional[str] = None
    escaped = False
    for i, ch in enumerate(text):
        if quote:
            if escaped:
                escaped = False
                out[i] = " "
            elif ch == "\\" and quote != "`":
                escaped = True
                out[i] = " "
            elif ch == quote:
                quote = None
            else:
                out[i] = " "
        elif ch in "\"'`":
            quote = ch
    return "".join(out)


def _blank(m: "re.Match[str]") -> str:
    return " " * len(m.group(0))


#: A quoted string in any of PromQL's three quote styles.
_QUOTED_TEXT = r"""(?:"([^"]*)"|'([^']*)'|`([^`]*)`)"""
#: `__name__="..."` or `__name__=~"..."` in a `{...}` block.
_NAME_IN_BLOCK = re.compile(r"__name__\s*=~?\s*" + _QUOTED_TEXT)
#: Prometheus 3's quoted metric name: a string with no label before it,
#: `{"vllm:x", ...}`.
_QUOTED_NAME = re.compile(r"(?:\{|,)\s*" + _QUOTED_TEXT + r"\s*(?=,|\})")


def iter_selectors(promql: str) -> Iterator[Selector]:
    """Every series selector in a PromQL text, in order.

    Over-yields rather than under-yields: grouping labels (`by (pod)`),
    function names, keywords, durations, subqueries and quoted strings are
    skipped; everything else that looks like a name is a selector.
    """
    masked = _mask_strings(promql)
    masked = re.sub(r"\[[^\]]*\]", _blank, masked)                     # [1d], [$LOOKBACK:1m]
    masked = re.sub(r"(?<![A-Za-z0-9_:])(by|without|on|ignoring|group_left|group_right)\s*\([^()]*\)",
                    lambda m: m.group(1) + " " * (len(m.group(0)) - len(m.group(1))), masked)
    found: list[Selector] = []
    taken = list(masked)
    for m in re.finditer(r"\{[^{}]*\}", masked):
        before = re.search(rf"({_IDENT})\s*$", masked[: m.start()])
        name: Optional[str] = None
        start = m.start()
        if before and before.group(1) not in _KEYWORDS and \
                not re.search(r"[A-Za-z0-9_:.$]$", masked[: before.start(1)]):
            name, start = before.group(1), before.start(1)
        block = promql[m.start(): m.end()]
        if name is None:
            nm = _NAME_IN_BLOCK.search(block) or _QUOTED_NAME.search(block)
            if nm:
                name = next(g for g in nm.groups() if g is not None)
        found.append(Selector(name, block, start))
        for i in range(start, m.end()):
            taken[i] = " "
    rest = "".join(taken)
    for m in re.finditer(rf"(?<![A-Za-z0-9_:.$\\]){_IDENT}", rest):
        word = m.group(0)
        if word in _KEYWORDS:
            continue
        if re.match(r"\s*\(", rest[m.end():]):
            continue
        found.append(Selector(word, "", m.start()))
    yield from sorted(found, key=lambda s: s.start)


# --------------------------------------------------------------------------- #
# The linter
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LintProblem:
    code: str
    message: str


_LITERAL_NAMESPACE = re.compile(r"(?<![A-Za-z0-9_])(?:exported_)?namespace\s*(?:=~|!~|!=|=)")
_LITERAL_EPP = re.compile(r"(?<![A-Za-z0-9_])app_kubernetes_io_name\s*(?:=~|!~|!=|=)")
_LITERAL_POD = re.compile(r"(?<![A-Za-z0-9_])pod\s*(?:=~|!~|!=|=)")


def _has(block: str, name: str) -> bool:
    return uses_variable(block, name)


def _family(name: str) -> str:
    if name.startswith("vllm:"):
        return "vllm"
    if name.startswith("DCGM_"):
        return "dcgm"
    if name.startswith("llm_d_epp_"):
        return "epp"
    return "other"


def lint_query(template: str, *, cluster: Optional[Cluster] = None,
               allow_unscoped_epp: bool = False) -> list[LintProblem]:
    """Problems with one query TEMPLATE (before substitution). [] means ok.

    Codes:
      unknown_variable              a $NAME that is not one of VARIABLES
      names_namespace               a literal namespace / exported_namespace matcher
      names_epp                     a literal app_kubernetes_io_name matcher
      names_pod                     a literal pod matcher (a router's or a
                                    server's pods come from the scope variables)
      names_cluster_value           (with `cluster`) a declared namespace, EPP,
                                    InferencePool or server-label value in the text
      display_variable_in_matcher   $NAMESPACE or $EPP_ACTIVE inside {...}
      vllm_scoped_by_namespace_only a vllm: selector with $NAMESPACE_SELECTOR
                                    but not $VLLM_SELECTOR
      vllm_unscoped                 a vllm: selector with no $VLLM_SELECTOR
      dcgm_scoped_by_namespace_only a DCGM_ selector with $NAMESPACE_SELECTOR
                                    but not $DCGM_SELECTOR
      dcgm_unscoped                 a DCGM_ selector with no $DCGM_SELECTOR
      epp_unscoped                  an llm_d_epp_ selector with no $EPP_SELECTOR
                                    (unless allow_unscoped_epp)
      unscoped_selector             any other selector with no selector variable
    """
    problems: list[LintProblem] = []

    def add(code: str, message: str) -> None:
        p = LintProblem(code, message)
        if p not in problems:
            problems.append(p)

    for name in variables_in(template):
        if name not in VARIABLES:
            add("unknown_variable", f"unknown variable ${name}")

    if cluster is not None:
        named = set(cluster.namespaces()) | {e.name for e in cluster.epps}
        named |= {ip for p in cluster.pools for ip in p.inference_pools}
        named |= {p.server_label.value for p in cluster.pools if p.server_label}
        for value in sorted(named, key=lambda v: (-len(v), v)):
            if value and value in template:
                add("names_cluster_value", f"the query names {value!r} directly; use the "
                                           "scope variables instead")

    for sel in iter_selectors(template):
        block = sel.matchers
        if block:
            if _LITERAL_NAMESPACE.search(_strip_vars(block)):
                add("names_namespace", f"{sel.name or '{...}'}: a namespace is named directly; "
                                       "use $VLLM_SELECTOR, $NAMESPACE_SELECTOR or $DCGM_SELECTOR")
            if _LITERAL_EPP.search(_strip_vars(block)):
                add("names_epp", f"{sel.name or '{...}'}: an EPP is named directly; use $EPP_SELECTOR")
            if _LITERAL_POD.search(_strip_vars(block)):
                add("names_pod", f"{sel.name or '{...}'}: a pod is named directly; use "
                                 "$EPP_SELECTOR for a router's pods, $VLLM_SELECTOR or "
                                 "$DCGM_SELECTOR for servers")
            for var in DISPLAY_VARIABLES:
                if _has(block, var):
                    add("display_variable_in_matcher",
                        f"{sel.name or '{...}'}: ${var} is for display; inside a selector use "
                        + ("$NAMESPACE_SELECTOR" if var == "NAMESPACE" else "$EPP_SELECTOR"))
        families = {_family(n) for n in _alternatives(sel.name)} if sel.name else {"other"}
        label = sel.name or "{...}"
        scoped = any(_has(block, v) for v in SELECTOR_VARIABLES)
        if "vllm" in families and not _has(block, "VLLM_SELECTOR"):
            if _has(block, "NAMESPACE_SELECTOR"):
                add("vllm_scoped_by_namespace_only",
                    f"{label}: a vLLM question must use $VLLM_SELECTOR, not only "
                    "$NAMESPACE_SELECTOR (two pools may share a namespace)")
            else:
                add("vllm_unscoped", f"{label}: a vLLM question must use $VLLM_SELECTOR")
        if "dcgm" in families and not _has(block, "DCGM_SELECTOR"):
            if _has(block, "NAMESPACE_SELECTOR"):
                add("dcgm_scoped_by_namespace_only",
                    f"{label}: a GPU question must use $DCGM_SELECTOR, not $NAMESPACE_SELECTOR "
                    "(DCGM's namespace label is the exporter's)")
            else:
                add("dcgm_unscoped", f"{label}: a GPU question must use $DCGM_SELECTOR")
        if "epp" in families and not _has(block, "EPP_SELECTOR"):
            if not allow_unscoped_epp:
                add("epp_unscoped", f"{label}: an EPP question must use $EPP_SELECTOR")
            elif not scoped:
                add("unscoped_selector", f"{label}: no scope variable at all")
        if "other" in families and not scoped:
            add("unscoped_selector", f"{label}: the selector carries no scope variable "
                                     "($NAMESPACE_SELECTOR, $VLLM_SELECTOR, $EPP_SELECTOR or "
                                     "$DCGM_SELECTOR)")
    return problems


def _strip_vars(block: str) -> str:
    return VARIABLE_RE.sub(lambda m: " " * len(m.group(0)), block)


def _alternatives(name: str) -> list[str]:
    """`a|b` from a __name__ regex, or the plain name. Anchors and brackets
    go with or without a `|`: "^vllm:x$" is a vllm: name, as "^(vllm:x|vllm:y)$"
    is two."""
    return [part.strip("()^$") for part in name.split("|")]
