"""Query execution against a single allowlisted metrics backend.

Three jobs, and nothing else:

1. Hold a SINGLE-HOST allowlist. Any HTTP call to any other host raises
   ForbiddenHostError. This is the code-level backstop for "never send
   inference requests" and "no Kubernetes API access" (§11.3): there is no
   reachable address other than the metrics backend.
2. Fill every query template with the pool's names from cluster.yaml, and
   the active EPP's selector into every EPP query (§2.4). The spare EPP
   deployments emit full metric sets at zero; an unscoped query reads them
   and silently dilutes every number by 5x.
3. Keep EMPTY and ERROR as two different states. An empty result carries
   value=None, never 0.0. A failed query raises. Nothing in this package may
   turn a missing number into a confident zero.

No write path exists. Only GET to /api/v1/query. No POST, PUT, PATCH or
DELETE is sent anywhere, not even as a probe (CONVENTIONS §2).
"""

from __future__ import annotations

import dataclasses
import os
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import requests

from detectors.core import facts as core_facts
from detectors.core import files as core_files
from detectors.core import prom as core_prom
from detectors.core import replies as core_replies
from detectors.core import safety as core_safety
from detectors.core import scope as core_scope
from detectors.core import timing as core_timing
from detectors.headroom.errors import (
    ConfigError, EppRulesStopped, ForbiddenHostError, NoValue,
    PreflightError, PrometheusUnreachable, QueryError, ScopeUnavailable, ScopingError,
)

# ─────────────────────────────────────────────────────────────────────────────
# The pool's names. §2.4. Non-negotiable.
#
# No cluster name is written in this package. Every query is a template with
# $VARIABLES ($VLLM_SELECTOR, $NAMESPACE_SELECTOR, $EPP_SELECTOR,
# $DCGM_SELECTOR, $ROLE_LABEL, $NAMESPACE, $EPP_ACTIVE, $LOOKBACK), filled
# from the pool's entry in cluster.yaml (detectors.core.scope), and
# $PREFILL_INDEX_PRODUCERS / $DECODE_INDEX_PRODUCERS from the pool's
# rules/fitted.yaml. An unknown variable is an error. `render` is the one
# place this happens.
#
# DCGM is scraped from the exporter pod in nvidia-gpu-operator, so `namespace`
# is the EXPORTER's. The workload's namespace is in exported_namespace, which
# is what $DCGM_SELECTOR uses.
# ─────────────────────────────────────────────────────────────────────────────

_SCOPE: Optional["core_scope.PoolScope"] = None
_CLUSTER: Optional["core_scope.Cluster"] = None


def load_cluster(cluster_path: str) -> "core_scope.Cluster":
    """cluster.yaml, or a ConfigError that says what is wrong with it."""
    if not Path(cluster_path).expanduser().is_file():
        raise ConfigError(f"no cluster file at {cluster_path}")
    try:
        return core_scope.load_cluster(cluster_path)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cluster file {cluster_path} is not usable: {exc}") from exc


def pick_pool(cluster: "core_scope.Cluster", pool_id: Optional[str],
              cluster_path: str = "cluster.yaml") -> str:
    """The pool to run for. `pool_id` may be left out only when cluster.yaml
    declares one pool."""
    if pool_id is None:
        ids = cluster.pool_ids()
        if len(ids) != 1:
            raise ConfigError(
                f"--pool is required: {cluster_path} declares {len(ids)} "
                f"pools ({', '.join(ids)})")
        return ids[0]
    try:
        cluster.pool(pool_id)
    except core_scope.ScopeError as exc:
        raise ConfigError(str(exc)) from exc
    return pool_id


def epp_names_elsewhere(cluster: "core_scope.Cluster", pool_id: str,
                        epps: tuple[str, ...],
                        seen: tuple[tuple[str, str], ...] = ()) -> list[str]:
    """EPP names in use for this pool that also exist in another namespace.

    `$EPP_SELECTOR` carries no namespace. An EPP name (a Helm release name,
    say) can repeat in another namespace, and then an EPP query filled with
    the name alone would add up both. `seen` is (namespace, name) pairs
    known from elsewhere, for example the traffic check's EPP list.
    """
    ns = cluster.pool(pool_id).namespace
    others = {e.name for e in cluster.epps
              if cluster.pool(e.pool).namespace != ns}
    others |= {name for (n, name) in seen if n != ns and name}
    return sorted(set(epps) & others)


def pool_scope_for(cluster: "core_scope.Cluster", pool_id: str,
                   lookback: str = core_scope.DEFAULT_LOOKBACK,
                   traffic: Optional[dict] = None,
                   seen: tuple[tuple[str, str], ...] = ()) -> "core_scope.PoolScope":
    """The variables of one declared pool.

    When an EPP name in use for this pool also exists in another namespace,
    `$EPP_SELECTOR` gets the pool's namespace in front, so EPP numbers are
    this pool's alone. The scope's notes say so. A pods-form selector
    (core's `epp_form` "pods") already names the namespace and is left as
    it is. The prefixed value stays app form, so a block with both
    $NAMESPACE_SELECTOR and $EPP_SELECTOR keeps its legacy text, even when
    the prefixed value is a pod label (`namespace="ns", pod=~"a|b"`).
    """
    try:
        scope = core_scope.pool_scope(cluster, pool_id, lookback=lookback,
                                      traffic=traffic)
    except core_scope.ScopeError as exc:
        raise ConfigError(str(exc)) from exc
    scope = with_fit_producers(cluster, scope)
    shared = epp_names_elsewhere(cluster, pool_id, scope.epps, seen)
    pods_form = scope.epp_form == core_scope.EPP_FORM_PODS
    if shared and "EPP_SELECTOR" in scope.values and not pods_form:
        values = dict(scope.values)
        values["EPP_SELECTOR"] = (f"{values['NAMESPACE_SELECTOR']}, "
                                  f"{values['EPP_SELECTOR']}")
        note = (f"EPP name(s) {', '.join(shared)} also exist outside "
                f"namespace {scope.namespace}, so every EPP query of pool "
                f"{pool_id} also names its namespace")
        scope = dataclasses.replace(scope, values=values,
                                    notes=(*scope.notes, note))
    return scope


def with_fit_producers(cluster: "core_scope.Cluster",
                       scope: "core_scope.PoolScope") -> "core_scope.PoolScope":
    """The scope with $PREFILL_INDEX_PRODUCERS and $DECODE_INDEX_PRODUCERS
    from the pool's rules/fitted.yaml (prefix_producers). Without a readable
    fit they stay unfilled, and a model that needs them is skipped, saying
    why: never a guess."""
    try:
        fitting = core_facts.load_fitting(core_facts.workspace_of(cluster), scope.pool_id)
    except core_facts.FactsError:
        return scope
    return fitting.scope_with_producers(scope)


def load_scope(cluster_path: str, pool_id: Optional[str] = None,
               lookback: str = core_scope.DEFAULT_LOOKBACK) -> "core_scope.PoolScope":
    """The variables of one declared pool, from cluster.yaml.

    `pool_id` may be left out only when cluster.yaml declares one pool.
    """
    cluster = load_cluster(cluster_path)
    return pool_scope_for(cluster, pick_pool(cluster, pool_id, cluster_path),
                          lookback)


def set_scope(scope: Optional["core_scope.PoolScope"],
              cluster: Optional["core_scope.Cluster"] = None) -> None:
    """Select the pool every query is rendered for (None: no pool)."""
    global _SCOPE, _CLUSTER
    _SCOPE = scope
    _CLUSTER = cluster


def get_scope() -> "core_scope.PoolScope":
    if _SCOPE is None:
        raise ConfigError(
            "no pool is selected, so no query can be built. Pass --cluster "
            "(and --pool when cluster.yaml declares more than one).")
    return _SCOPE


def get_cluster() -> Optional["core_scope.Cluster"]:
    """The cluster.yaml the selected pool came from, when one was given."""
    return _CLUSTER


class using_scope:
    """`with using_scope(s):` selects a pool for one command, then puts the
    previous one back, so nothing is kept from one call to the next in the
    same process."""

    def __init__(self, scope: "core_scope.PoolScope",
                 cluster: Optional["core_scope.Cluster"] = None) -> None:
        self.scope = scope
        self.cluster = cluster
        self.previous: tuple = (None, None)

    def __enter__(self) -> "core_scope.PoolScope":
        self.previous = (_SCOPE, _CLUSTER)
        set_scope(self.scope, self.cluster)
        return self.scope

    def __exit__(self, *exc: Any) -> None:
        set_scope(*self.previous)


def render(template: str) -> str:
    """Fill a query template's $VARIABLES for the selected pool."""
    scope = get_scope()
    try:
        return core_scope.substitute(template, scope)
    except core_scope.UnknownVariable as exc:
        raise ScopingError(
            f"unknown variable ${exc.name} in query template {template!r}. "
            f"Known: {', '.join('$' + v for v in core_scope.VARIABLES)}"
        ) from exc
    except core_scope.VariableUnavailable as exc:
        # An EPP variable is unavailable exactly when the pool's traffic
        # check stopped its EPP rules (or the pool has no EPP in use). The
        # caller skips what needed it; it is never filled with a guess.
        kind = (EppRulesStopped if exc.name in ("EPP_SELECTOR", "EPP_ACTIVE")
                else ScopeUnavailable)
        raise kind(exc.name, exc.reason, scope.pool_id) from exc


def epp_scope() -> str:
    """The EPP selector of the selected pool."""
    return render("$EPP_SELECTOR")


def epp_query(template: str) -> str:
    """Fill an EPP query. Raises if the template has no $EPP_SELECTOR slot.

    The raise is the whole point. A template without a slot would run
    unscoped across all five EPP deployments, four of which are warm shadows
    emitting zeros, so every average would be divided by five and every sum
    would be unchanged-but-untrustworthy. Failing loudly beats a plausible
    wrong number.

    Substitution is a plain variable replace, NOT str.format(). PromQL is full
    of literal braces, and under .format() every single one has to be doubled
    in every template. That is a silent-breakage machine: miss one closing
    brace and you get a ValueError at runtime, or worse, a subtly mangled
    query. Replace has no such failure mode.
    """
    if not core_scope.uses_variable(template, "EPP_SELECTOR"):
        raise ScopingError(
            f"EPP query template must contain $EPP_SELECTOR: {template!r}"
        )
    return render(template)


# ─────────────────────────────────────────────────────────────────────────────
# Result type. EMPTY and ERROR are different states and both are different
# from a real zero.
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class QueryResult:
    """One query's outcome.

    Three mutually exclusive shapes:

      * success with data   -> is_empty False, is_error False, value is a float
      * success with none   -> is_empty True,  is_error False, value is None
      * failure             -> is_error True (and the caller normally never
                               sees this object, because query() raises)

    `value` is None for an empty result on purpose. A caller that divides by
    it gets a TypeError, which is the correct outcome: an unknown denominator
    must stop the model, not produce 0.
    """

    name: str
    promql: str
    window: str
    samples: tuple[dict[str, Any], ...] = ()
    is_empty: bool = False
    is_error: bool = False
    error_detail: str = ""
    result_type: str = "vector"

    @property
    def value(self) -> Optional[float]:
        """The single scalar this query returned, or None if there was none."""
        if self.is_empty or self.is_error or not self.samples:
            return None
        return float(self.samples[0]["value"])

    @property
    def values(self) -> tuple[float, ...]:
        """Every sample's value, for per-pod style queries."""
        if self.is_empty or self.is_error:
            return ()
        return tuple(float(s["value"]) for s in self.samples)

    def labelled(self, label: str) -> dict[str, float]:
        """Map one label's value to the sample value. For reason mixes."""
        out: dict[str, float] = {}
        for s in self.samples:
            key = s.get("labels", {}).get(label)
            if key is not None:
                out[key] = float(s["value"])
        return out

    def require_value(self) -> float:
        """The scalar, or an exception. Never a substituted zero."""
        v = self.value
        if v is None:
            raise NoValue(
                f"query {self.name!r} returned no data; refusing to substitute "
                f"a value. promql={self.promql!r}"
            )
        return v

    def as_record(self) -> dict[str, Any]:
        return {"name": self.name, "promql": self.promql, "window": self.window}


# ─────────────────────────────────────────────────────────────────────────────
# Single-host allowlist.
# ─────────────────────────────────────────────────────────────────────────────

_ALLOWLIST: set[str] = set()


def set_allowlist(hosts: set[str]) -> None:
    """Replace the allowlist. Called once, by preflight, from PROM_URL."""
    global _ALLOWLIST
    _ALLOWLIST = set(hosts)


def get_allowlist() -> set[str]:
    return set(_ALLOWLIST)


_TOKEN: Optional[str] = None


def set_token(token: Optional[str]) -> None:
    """Set the bearer token sent with every query. Called once, by cmd_run."""
    global _TOKEN
    _TOKEN = token or None


def _check_host(url: str) -> None:
    netloc = urllib.parse.urlparse(url).netloc
    if not _ALLOWLIST:
        raise ForbiddenHostError(
            "no host allowlist is set; preflight must run before any request"
        )
    if netloc not in _ALLOWLIST:
        raise ForbiddenHostError(
            f"host {netloc!r} is not in the allowlist {sorted(_ALLOWLIST)!r}. "
            f"This package may only talk to the metrics backend."
        )


# ─────────────────────────────────────────────────────────────────────────────
# Transport. Read-only. Retries carry no sleep (see note).
#
# The HTTP request itself goes through the shared core client
# (detectors.core.prom.PromClient): GET only, one host, three paths. This
# module keeps the tool's own allowlist check, retry rule, error texts and
# reply-file format on top of it, so outputs do not move.
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 3

# Retry pacing hook. §13.7 asks for "retry twice with backoff", while §14.6
# forbids time.sleep anywhere in the package (so no code path can ever become
# a polling loop or a self-scheduler). Both are satisfiable: the delay is an
# injectable callable that defaults to doing nothing. A host that genuinely
# wants spacing between attempts installs its own. The default is a no-op, so
# this package ships with no sleeping code at all.
_RETRY_PACER = None


def set_retry_pacer(pacer) -> None:
    """Install a callable invoked as pacer(attempt_number) between retries."""
    global _RETRY_PACER
    _RETRY_PACER = pacer


def _pace(attempt: int) -> None:
    if _RETRY_PACER is not None:
        _RETRY_PACER(attempt)


def _retry_policy() -> "core_prom.RetryPolicy":
    """Three tries; any status >= 500 and any transport error is retried.

    The core client calls `wait(backoff_s[i])` between tries. The backoff
    values are the attempt numbers (1, 2), so the tool's pacer still gets
    `pacer(attempt_number)`, exactly as before.
    """
    return core_prom.RetryPolicy(
        attempts=MAX_ATTEMPTS,
        retry_statuses=frozenset(range(500, 600)),
        retry_transport=True,
        backoff_s=tuple(float(n) for n in range(1, MAX_ATTEMPTS)),
        wait=(lambda delay: _pace(int(delay))) if _RETRY_PACER is not None else None,
    )


def normalize_prom_url(url: str) -> str:
    """PROM_URL is the server's base URL, e.g. https://thanos.example.com.

    Same rule in all three llm-d tools (rule pack, peer group, headroom).
    A trailing /api/v1/query or /api/v1 is accepted and dropped, so either form
    works. The tool adds the API path itself.
    """
    return core_prom.normalize_base_url(url)


def _base_url() -> str:
    url = os.environ.get("PROM_URL")
    if not url:
        raise PrometheusUnreachable("PROM_URL is not set")
    return normalize_prom_url(url)


def _client_for(url: str) -> "core_prom.PromClient":
    """A core client for the server `url` is on. The tool's own preflight
    runs the environment checks, so the client does not repeat them. Built
    per call, so nothing is kept between runs in one process.

    The API path is dropped, and anything left of the path is kept, so the
    core client refuses it: a PROM_URL with a path prefix (a proxy such as
    https://host/prometheus) is refused, never quietly sent to the host's
    root, where some other server may answer.
    """
    try:
        return core_prom.PromClient(
            core_prom.normalize_base_url(url),
            token=lambda: _TOKEN,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            retry=_retry_policy(),
            session=requests,
            tool=TOOL,
            check_env=False,
            placeholder=REDACTED,
            base_headers={},
            pass_verify=False,
            # Redirects are not followed (core default): a 3xx is a failed
            # query, never a request to some other address.
            follow_redirects=False,
        )
    except core_safety.ConfigError as exc:
        raise ConfigError(str(exc)) from exc
    except core_safety.SafetyError as exc:
        raise PreflightError(str(exc)) from exc


def raw_get(url: str, params: Optional[dict] = None, timeout: int = DEFAULT_TIMEOUT_SECONDS):
    """A bare GET, host-checked. Exposed so tests can prove the allowlist."""
    _check_host(url)
    parts = urllib.parse.urlsplit(url)
    cut = parts.path.find("/api/v1/")
    prefix, path = ((parts.path[:cut], parts.path[cut:]) if cut >= 0
                    else ("", parts.path))
    # A path prefix before /api/v1 is refused by the client, as in `run`.
    client = _client_for(f"{parts.scheme}://{parts.netloc}{prefix}")
    try:
        return client.send("GET", path, params or {}, timeout=timeout)
    except core_safety.SafetyError as exc:
        raise ForbiddenHostError(str(exc)) from exc


def _parse(name: str, promql: str, window: str, payload: dict) -> QueryResult:
    if payload.get("status") != "success":
        raise QueryError(
            f"query {name!r} returned status={payload.get('status')!r}: "
            f"{payload.get('error')!r}"
        )
    data = payload.get("data", {})
    rtype = data.get("resultType", "vector")
    rows = data.get("result", [])

    if rtype == "scalar":
        ts, val = data.get("result", [None, None])
        value = core_replies.sample_value(val)
        if value is None:
            # A NaN (0/0) or an infinity is missing, never a number.
            return QueryResult(name, promql, window, is_empty=True, result_type=rtype)
        return QueryResult(
            name, promql, window,
            samples=({"labels": {}, "value": value},), result_type=rtype,
        )

    if not rows:
        # EMPTY. Not zero. Not an error. The single most important branch in
        # this file: HL-003 lives or dies on it.
        return QueryResult(name, promql, window, is_empty=True, result_type=rtype)

    # A series whose value is a NaN (0/0) or an infinity is left out: missing,
    # never a number. With none left, the result is EMPTY.
    samples = tuple(
        {"labels": dict(r.get("metric", {})), "value": v}
        for r in rows
        for v in (core_replies.series_value(r),) if v is not None
    )
    if not samples:
        return QueryResult(name, promql, window, is_empty=True, result_type=rtype)
    return QueryResult(name, promql, window, samples=samples, result_type=rtype)


#: Dry-run capture. Not in the spec; added so an operator can read every query
#: the package would send before it is ever pointed at a live server. When this
#: is a list, `instant_query` records and returns EMPTY instead of calling out.
#: Empty (not zero) is the honest dry-run answer and keeps HL-003's dark path
#: intact rather than fabricating a confident number.
DRY_RUN_CAPTURE: Optional[list[dict]] = None


# ─────────────────────────────────────────────────────────────────────────────
# --record-replies. Off unless `run --record-replies PATH` installs one. Writes
# one JSON line per query as it returns: the exact query, the moment asked
# about, and the raw reply or the error. Never the bearer token. The line is
# the shared core reply format (detectors.core.replies.record_line).
# ─────────────────────────────────────────────────────────────────────────────

TOOL = "headroom"
REDACTED = core_safety.PLACEHOLDER_REDACTED


def _scrub(value: Any, secrets: tuple[str, ...]) -> Any:
    return core_safety.scrub_obj(value, secrets, REDACTED)


def _now_rfc3339() -> str:
    return core_timing.format_rfc3339(core_timing.utc_now())


class ReplyRecorder:
    """Saves one reply line per question, written as each question returns.

    The line is the shared core reply format, kept by core's ReplyWriter:
    one line per question (asking the same question again replaces its
    line, and a failure never replaces a good reply), every write a temp
    file plus rename, so a reader never sees a half-written line and a run
    that stops halfway leaves every reply it got. The bearer token is
    scrubbed. Nothing is written until the first reply, so a run that stops
    before any question leaves no file behind. With `errors_path`, every
    failure is also added there.
    """

    def __init__(self, path: str, pool: str = "_cluster",
                 errors_path: Optional[str] = None) -> None:
        self.path = path
        self.pool = pool
        self.errors_path = errors_path
        self._writer: Optional["core_replies.ReplyWriter"] = None

    def _open(self) -> "core_replies.ReplyWriter":
        if self._writer is None:
            self._writer = core_replies.ReplyWriter(
                os.path.abspath(self.path),
                errors_path=(os.path.abspath(self.errors_path)
                             if self.errors_path else None),
                placeholder=REDACTED)
        return self._writer

    def write(self, reply: "core_replies.Reply") -> None:
        """Save one reply as it came back (the question names this pool)."""
        reply = dataclasses.replace(
            reply, question=dataclasses.replace(reply.question, tool=TOOL,
                                                pool=self.pool))
        writer = self._open()
        if _TOKEN:
            writer.add_secrets((_TOKEN,))
        writer.write(reply)

    def record(self, *, label: str, query: str, at: str, ok: bool,
               http_status: Optional[int], body: Any, error: Optional[str],
               elapsed_s: Optional[float]) -> None:
        if not ok and not error:
            error = "query failed"
        self.write(core_replies.Reply(
            question=core_replies.Question(
                tool=TOOL, label=label, query=query, kind="instant", time=at,
                pool=self.pool),
            captured_at=_now_rfc3339(),
            ok=bool(ok),
            http_status=http_status,
            body=body,
            error=error if not ok else None,
            elapsed_s=round(elapsed_s, 6) if elapsed_s is not None else None,
        ))

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None


REPLY_RECORDER: Optional[ReplyRecorder] = None


def set_reply_recorder(recorder: Optional[ReplyRecorder]) -> None:
    """Install (or remove, with None) the --record-replies writer."""
    global REPLY_RECORDER
    REPLY_RECORDER = recorder


# ─────────────────────────────────────────────────────────────────────────────
# --from-snapshot. A run answered from a snapshot's saved replies
# (detectors.core.replies.SnapshotClient): no network, no token. A saved
# reply is found by its question text (spacing ignored) and the moment.
# ─────────────────────────────────────────────────────────────────────────────

SNAPSHOT: Optional["core_replies.SnapshotClient"] = None


def set_snapshot(client: Optional["core_replies.SnapshotClient"]) -> None:
    """Answer every question from this snapshot (None: from Prometheus)."""
    global SNAPSHOT
    SNAPSHOT = client


class ReplyNotRecordedError(QueryError):
    """From a snapshot: this question has no saved reply. Its own result,
    never empty and never zero."""

    def __init__(self, name: str, promql: str, at: str, reason: str = "") -> None:
        super().__init__(
            f"query {name!r}: reply not recorded in the snapshot"
            + (f" ({reason})" if reason else "") + f". promql={promql!r} at {at}")
        self.name = name
        self.promql = promql
        self.at = at
        self.reason = reason


def _snapshot_query(name: str, promql: str, window: str, at: str) -> QueryResult:
    client = SNAPSHOT
    try:
        reply = client.query(promql, at=at, label=name, tool=TOOL,
                             pool=(_SCOPE.pool_id if _SCOPE else "_cluster"))
    except core_replies.ReplyNotRecorded as exc:
        raise ReplyNotRecordedError(name, promql, at, exc.reason) from exc
    recorder = REPLY_RECORDER
    if recorder is not None:
        # Saved under this run's own question (its label and text), with
        # the snapshot's reply.
        recorder.write(dataclasses.replace(reply, question=core_replies.Question(
            tool=TOOL, label=name, query=promql, kind="instant", time=at)))
    if not reply.ok:
        raise QueryError(
            f"query {name!r}: the saved reply is a failure: "
            f"{reply.error or 'no detail'}")
    return _parse(name, promql, window, reply.body)


def instant_query(name: str, promql: str, window: str, at: str) -> QueryResult:
    """Run one instant query, evaluated at the pinned timestamp `at`.

    `at` is the run's query_end. Every query in a run uses the same one, so a
    run is a coherent snapshot and `--at` makes a run reproducible.
    """
    if DRY_RUN_CAPTURE is not None:
        DRY_RUN_CAPTURE.append({"name": name, "promql": promql,
                                "window": window, "at": at})
        return QueryResult(name, promql, window, is_empty=True,
                           result_type="vector")
    if SNAPSHOT is not None:
        return _snapshot_query(name, promql, window, at)
    recorder = REPLY_RECORDER
    seen: dict[str, Any] = {}
    if recorder is None:
        return _instant_query_http(name, promql, window, at, seen)
    started = time.monotonic()
    try:
        result = _instant_query_http(name, promql, window, at, seen)
    except Exception as exc:
        recorder.record(label=name, query=promql, at=at, ok=False,
                        http_status=seen.get("status"), body=seen.get("body"),
                        error=f"{type(exc).__name__}: {exc}",
                        elapsed_s=time.monotonic() - started)
        raise
    recorder.record(label=name, query=promql, at=at, ok=True,
                    http_status=seen.get("status"), body=seen.get("body"),
                    error=None, elapsed_s=time.monotonic() - started)
    return result


def _instant_query_http(name: str, promql: str, window: str, at: str,
                        seen: dict[str, Any]) -> QueryResult:
    """The HTTP half of instant_query. Notes the last status and raw body in
    `seen` for the reply recorder; behaves the same with or without one."""
    url = _base_url() + "/api/v1/query"
    _check_host(url)
    client = _client_for(url)
    question = core_replies.Question(tool=TOOL, label=name, query=promql,
                                     kind="instant", time=at)
    try:
        reply = client.ask(question, params={"query": promql, "time": at})
    except core_safety.SafetyError as exc:
        raise ForbiddenHostError(str(exc)) from exc
    failure = reply.failure

    if failure is not None and failure.kind == "transport":
        seen["status"], seen["body"] = None, None
        raise PrometheusUnreachable(
            f"metrics backend unreachable after {MAX_ATTEMPTS} attempts: "
            f"{failure.exc_message}"
        )

    status = reply.http_status
    # The core client keeps a body that is not JSON as {"_raw_text": ...};
    # this tool records no body for it.
    not_json = failure is not None and failure.exc_type is not None
    body = None if not_json else reply.body
    seen["status"], seen["body"] = status, None
    if status != 200:
        seen["body"] = body
    if status is not None and status >= 500:
        raise QueryError(
            f"query {name!r} failed with HTTP {status} after "
            f"{MAX_ATTEMPTS} attempts. Recorded as outcome='error' — "
            f"NOT as dark and NOT as zero."
        )
    if status != 200:
        text = (failure.text if failure is not None else None) or ""
        raise QueryError(
            f"query {name!r} failed with HTTP {status}: {text[:200]}"
        )
    if not_json:
        raise QueryError(f"query {name!r} returned non-JSON: {failure.exc_message}")
    seen["body"] = body
    return _parse(name, promql, window, body)
