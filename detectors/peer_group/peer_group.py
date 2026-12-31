#!/usr/bin/env python3
"""Peer-Group Analyzer — cross-sectional per-pod anomaly detector.

Phases 0-7 of the pipeline. Prometheus queries, label parsing, group discovery,
median, MAD, robust z, span detection, persistence lookup, classification, JSON.

ALL math happens here. This module emits JSON. A calling agent reads the JSON
and writes prose; it never computes a number. Raw per-pod series are NOT emitted
into findings.json precisely so there is nothing for a narrator to do arithmetic
on.

Hard rules held in code, not in prose:
  * Read-only. assert_readonly_env() exits on a write-capable credential.
  * One network call site: detectors.core.prom.PromClient.send, reached
    only through prom_get(). GET to /api/v1/query on the configured
    Prometheus host, nothing else, ever.
  * No inference request is reachable. An inference-shaped URL is blocked by
    regex as a belt-and-braces check on the constructed URL.
  * No self-scheduling. There is no scheduler here and the CLI rejects
    --every / --interval / --schedule / --daemon / --watch. WHEN to run is the
    calling agent's decision, always.
  * Division by zero is an error, never 0 and never inf.
  * Every json.dumps call passes allow_nan=False. Python emits bare Infinity by
    default, which is invalid JSON and is exactly how a MAD=0 case breaks a
    downstream reader silently.
"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import hashlib
import json
import math
import os
import re
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

try:  # Python 3.11+ ships tomllib.
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - 3.11+ is a stated requirement
    tomllib = None  # type: ignore[assignment]

import yaml

if __name__ == "__main__":
    # Started as a file (`python3 peer_group/peer_group.py`). Then Python finds
    # `detectors` wherever the import path says, which may be another
    # checkout's copy of detectors.core. Refuse, and name the one way in.
    sys.exit("peer_group.py: start the peer group as `python3 -m detectors.peer_group ...` "
             "from the root of its checkout (the folder that holds detectors/).")

from detectors.core import CORE_VERSION
from detectors.core import facts as core_facts
from detectors.core import files as core_files
from detectors.core import prom as core_prom
from detectors.core import replies as core_replies
from detectors.core import safety as core_safety
from detectors.core import scope as core_scope
from detectors.core import timing as core_timing
from detectors.core import traffic as core_traffic
from detectors.core import cli_args

PACKAGE_ROOT = Path(__file__).resolve().parent
PACKAGE_VERSION = "1.0.0"
TOOL_NAME = "peer_group"      # the `tool` in the output header and reply lines
SCHEMA_VERSION = 2   # must match config/schema.sql; v2 re-keys days -> windows
STATUS_SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# Exit codes. Shared table in CONVENTIONS.md section 9 (same in all three llm-d
# tools). 1 is left to Python for an unexpected crash; we never return it.
# The status codes (20+) are disjoint from the run codes, so a caller that
# confuses the two subcommands gets an unmistakable number.
# ---------------------------------------------------------------------------
EXIT_OK = 0
EXIT_CONFIG = 2          # usage or config error (argparse also uses 2)
EXIT_REFUSED = 3         # safety refusal (bad env)
EXIT_PROM_DOWN = 4       # Prometheus unreachable or auth failed
EXIT_STATE = 5           # state missing, locked or corrupt
EXIT_PARTIAL = 6         # some queries failed; output written and marked
STATUS_EXIT_RUN = 0
STATUS_EXIT_NO_NEW_DATA = 20
STATUS_EXIT_PROM_DOWN = 21
STATUS_EXIT_BLOCKED = 23           # blocked by safety (bad env)
STATUS_EXIT_STATUS_FAILED = EXIT_STATE   # state missing/unreadable/unwritable

RUN_EXIT_CODES = frozenset({EXIT_OK, EXIT_CONFIG, EXIT_REFUSED, EXIT_PROM_DOWN,
                            EXIT_PARTIAL, EXIT_STATE})
STATUS_EXIT_CODES = frozenset({STATUS_EXIT_RUN, STATUS_EXIT_NO_NEW_DATA,
                               STATUS_EXIT_PROM_DOWN, STATUS_EXIT_BLOCKED,
                               STATUS_EXIT_STATUS_FAILED})

ADVISORY_NOTE = (
    "Advisory only. This check ran no collection and wrote no state. "
    "`recommend` is a hint; the calling agent decides whether to run. "
    "Nothing in this package acts on it."
)

# The reachability probe used by `status`. It is NOT one of the 12 metrics and
# it is never scored. The pool's servers come from cluster.yaml ($VLLM_SELECTOR:
# the namespace, plus the server label when the namespace holds several pools).
STATUS_PROBE_TEMPLATE = "up{$VLLM_SELECTOR}"

# Flags that would turn this tool into a scheduler. Rejected, loudly.
SELF_SCHEDULING_FLAGS = ("--every", "--interval", "--schedule", "--daemon", "--watch")

MAD_TO_SIGMA = 1.4826  # 1 / inverse-normal-CDF(0.75) == 1 / 0.6745

FORBIDDEN_PATH = re.compile(
    r"/v1/(chat/)?completio" "ns|/v1/embeddings|/gener" "ate|/token" "ize|/infer"
)

BANNED_METRIC_PREFIXES = ("llm_d_router_epp_", "llm_d_coordinator_",
                          "llm_d_disagg_sidecar_")
RENAMED_METRIC = "vllm:gpu_cache_usage_perc"
# CONVENTIONS.md section 4. Absent on this cluster, or forbidden.
# vllm:request_success_total double counts under P/D disaggregation; use
# llm_d_epp_request_total. Matched as whole names, so the correct
# vllm:nixl_num_failed_transfers_total does not trip the suffix-less entry.
FORBIDDEN_METRIC_NAMES = (
    "vllm:request_success_total",
    "vllm:nixl_num_kv_notifications_after_expiry_total",
    "vllm:nixl_num_failed_transfers",
    "vllm:kv_block_hit_rate",
    "vllm:kv_block_lookup_total",
    "vllm:kv_block_hits_total",
    "llm_d_epp_prefix_affinity_decisions_total",
    "llm_d_epp_prefix_load_override_total",
)
GAUGE_NO_TOTAL = "vllm:num_requests_waiting_by_reason"
KV_CACHE_METRIC = "vllm:kv_cache_usage_perc"

KNOWN_FEATURE_GATES = {
    "mfu": "--enable-mfu-metrics",
    "flow_control": "flowControl feature gate",
    "kv_index": "indexerConfig.kvBlockIndexConfig.enableMetrics",
    "kv_cache": "--kv-cache-metrics",
}


def zero_locked_cause(metric: dict[str, Any]) -> str:
    """Why every pod read 0 for a scored metric, in plain words.

    Only a metric that names its feature gate in metrics.yaml
    (`feature_gate`) is blamed on one. A counter that did not move (say, no
    NIXL expiries that day) is not a gate that is off.
    """
    gate = metric.get("feature_gate")
    if gate:
        return f"feature gate off ({KNOWN_FEATURE_GATES.get(gate, gate)})"
    if metric.get("zero_locked_cause"):
        return str(metric["zero_locked_cause"])
    if metric.get("retain_when_zero_locked"):
        return "may be genuinely zero"
    return ("every pod read 0 in this window: nothing happened, or the value is "
            "not moving. Not a feature gate.")


class ConfigError(Exception):
    """metrics.yaml or peer_group.toml is wrong. Nothing is queried."""


class QueryNotScoped(ConfigError):
    """A query template needs a pool variable that has no value in this run,
    e.g. $EPP_SELECTOR while the pool's EPP rules are stopped. The question
    is not sent; its input is MISSING, never zero."""

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"${name} cannot be filled: {reason}")
        self.name = name
        self.reason = reason


class PromError(Exception):
    """Prometheus could not be reached or a query failed."""


class ReplyNotRecordedError(PromError):
    """From a snapshot: no reply was saved for this question at this moment.
    Not an empty reply and not zero: the question was never answered."""


# The result of a question with no saved reply, everywhere in the output
# (data_gaps status, liveness status, metric data_status). Never 0, never
# empty, never a silent skip.
REPLY_NOT_RECORDED = "reply_not_recorded"
# Every pod read 0 for an instant (one-moment) reading.
ZERO_AT_MOMENT = "zero_at_moment"


class RefusedError(Exception):
    """Environment is not provably read-only. Fail closed."""


class DivisionByZeroError(Exception):
    """A division whose denominator was zero. Never 0, never inf."""


class StateError(Exception):
    """The state file is missing, locked or corrupt."""


# ---------------------------------------------------------------------------
# Read-only enforcement. Runs before anything else.
# ---------------------------------------------------------------------------
# One refusal list for all three detectors: detectors/core/safety.py (A4, A11).
# - Write-capable credentials: refused when the NAME exists, even empty.
# - Model-client settings: names matching core's patterns (upper-cased),
#   refused on the name alone. Vendor API-key names are deliberately not on
#   the list: the calling agent's own shell always has one, and refusing on
#   it would stop every scheduled run (A4).
# - A Kubernetes client package for Python: refused when it is installed.
WRITE_CAPABLE_ENV_VARS = core_safety.WRITE_CREDENTIAL_ENV_NAMES
MODEL_CLIENT_ENV_PATTERNS = core_safety.INFERENCE_ENV_PATTERNS
KUBE_MODULES = core_safety.KUBE_MODULES


def assert_readonly_env(env: Optional[dict[str, str]] = None, *,
                        find_spec: Optional[Callable[[str], object]] = None) -> None:
    """Fail closed. Whatever invokes this must not be able to mutate or probe.

    This runs in Python, not in an instruction to an agent, because an agent can
    be talked out of an instruction and cannot be talked out of an exception.

    Refuses when a write-capable kube credential or a model-client env var is
    present (by name, whatever the value), or a Kubernetes client package is
    installed. PEER_GROUP_READONLY=1 is still accepted but no longer required.
    `find_spec` is for tests: it replaces importlib.util.find_spec.
    """
    env = os.environ if env is None else env
    refusals = core_safety.check_environment(env, find_spec=find_spec)
    creds = core_safety.names_in(refusals, "write_credential")
    for var in WRITE_CAPABLE_ENV_VARS:
        if var in creds:
            raise RefusedError(
                f"refusing to run: write-capable credential present in {var}")
    found = core_safety.names_in(refusals, "inference_env")
    if found:
        raise RefusedError(
            f"refusing to run: model-client env var {found[0]} is set. This tool "
            "only reads Prometheus; unset it for this process.")
    kube = core_safety.names_in(refusals, "kube_module")
    if kube:
        raise RefusedError(
            f"refusing to run: the {kube[0]} Python package is installed. This "
            "tool must have no way to reach the Kubernetes API; remove it from "
            "this environment.")


def assert_no_scheduling_flags(argv: Iterable[str]) -> None:
    """Reject any attempt to make this tool schedule itself.

    When to run is the calling agent's decision. If you want a schedule, put it
    in your harness next to all your other scheduled work, where you can see it
    and turn it off.
    """
    for arg in argv:
        head = arg.split("=", 1)[0]
        if head in SELF_SCHEDULING_FLAGS:
            raise ConfigError(
                f"refusing {head}: this package ships no scheduler and never "
                "schedules itself. One invocation does one window's work and "
                "exits. When to run is the calling agent's decision.")


# ---------------------------------------------------------------------------
# Dry-run client. Not in the spec; added so an operator can read every query
# this package would issue before pointing it at a real Prometheus server.
# ---------------------------------------------------------------------------
class DryRunClient:
    """Records queries and returns empty results. Opens no socket, ever.

    This deliberately has no `requests` import and no host field: there is
    nothing here that could reach a server even if misconfigured. An empty
    result makes every downstream metric read as a data gap, which is the
    honest answer -- a dry run has measured nothing, and must not be mistaken
    for a run that measured zero.
    """

    base_url = "dry-run://no-network"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def prom_get(self, query: str, at: Optional[int] = None,
                 timeout: Optional[int] = None) -> dict[str, Any]:
        self.calls.append({"query": query, "at": at})
        return {"status": "success", "data": {"resultType": "vector",
                                              "result": []}}


# ---------------------------------------------------------------------------
# The one and only egress point.
# ---------------------------------------------------------------------------
class _ReplyError(Exception):
    """An error rebuilt from a failed core Reply, so its type name and text
    are the ones the original exception had (they reach the outputs)."""


def _reply_error(exc_type: Optional[str], message: Optional[str]) -> Exception:
    cls = type(exc_type or "PromError", (_ReplyError,), {})
    return cls(message or "")


class PromClient:
    """GET-only Prometheus client, on top of detectors.core.prom.PromClient.

    Core's `send` is the one network call. This class keeps the tool's own
    interface (`prom_get` returns the body or raises) and its own error
    texts. No other host is reachable, and no HTTP verb other than GET is
    ever constructed.
    """

    def __init__(self, host: str, token: Optional[str] = None,
                 timeout: int = 30, scheme: str = "https") -> None:
        self.host = host
        self.token = token
        self.timeout = timeout
        self.scheme = scheme
        self.allowed_hosts = frozenset({host})
        self.calls: list[dict[str, Any]] = []
        # Set by each prom_get, for --record-replies only. Never logged.
        self.last_status: Optional[int] = None
        self.last_body: Any = None
        import requests  # handed to core; core makes the only call

        try:
            # One try, no Accept header, requests' own TLS default. Redirects
            # are not followed (core's default): a 3xx is a failed reply.
            # check_env=False: this tool runs the same one list itself
            # (assert_readonly_env), so `status` can report exit 23.
            self._core = core_prom.PromClient(
                f"{scheme}://{host}", token=token, timeout=timeout,
                retry=core_prom.NO_RETRY, session=requests, base_headers={},
                pass_verify=False, check_env=False,
                placeholder=REDACTED, tool="peer_group")
        except core_safety.SafetyError as exc:
            raise ConfigError(str(exc)) from exc

    @property
    def base_url(self) -> str:
        return self._core.base_url + core_prom.PATH_QUERY

    def prom_get(self, query: str, at: Optional[int] = None,
                 timeout: Optional[int] = None) -> dict[str, Any]:
        """GET /api/v1/query on the Prometheus host. Nothing else."""
        url = self.base_url
        host = url.split("://", 1)[1].split("/", 1)[0]
        if host not in self.allowed_hosts:
            raise PromError(f"blocked: host {host} not in ALLOWED_HOSTS")
        if FORBIDDEN_PATH.search(url):
            raise PromError("blocked: inference-shaped path")
        self.last_status, self.last_body = None, None
        started = time.monotonic()
        try:
            reply = self._core.query(query, at=at, timeout=timeout or self.timeout)
        except core_safety.SafetyError as exc:
            raise PromError(f"blocked: {exc}") from exc
        failure = reply.failure
        if failure is not None and failure.kind == "transport":
            raise _reply_error(failure.exc_type, failure.exc_message)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        self.calls.append({"query": query, "at": at, "latency_ms": elapsed_ms})
        self.last_status = reply.http_status
        not_json = failure is not None and failure.exc_type is not None
        if reply.http_status != 200:
            self.last_body = None if not_json else reply.body
            raise PromError(f"prometheus returned HTTP {reply.http_status}")
        if not_json:
            raise _reply_error(failure.exc_type, failure.exc_message)
        self.last_body = reply.body
        return reply.body


# ---------------------------------------------------------------------------
# --from-snapshot. Answers from saved replies. No network, no token.
# ---------------------------------------------------------------------------
def snapshot_facts(folder: Path) -> tuple[str, Optional[str]]:
    """(snapshot ID, its moment) from manifest.json, else the folder name."""
    folder = Path(folder)
    manifest = folder / "manifest.json"
    snap_id, moment = folder.name, None
    if manifest.is_file():
        try:
            doc = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"--from-snapshot: cannot read {manifest}: {exc}") from exc
        snap_id = str(doc.get("snap_id") or snap_id)
        moment = doc.get("moment")
    return snap_id, moment


class SnapshotProm:
    """The tool's client interface (`prom_get`), answered from a snapshot's
    saved replies (DIR/replies/*.jsonl, core.replies.SnapshotClient).

    Opens no socket and reads no token: there is no URL and no `requests`
    here. A saved reply is looked up by its question text (spacing ignored)
    and the moment asked about. A saved failure comes back as that failure.
    A question with no saved reply raises ReplyNotRecordedError.
    """

    token = None

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.snapshot_id, self.moment = snapshot_facts(self.folder)
        try:
            self._client = core_replies.SnapshotClient.from_snapshot(self.folder)
        except (OSError, ValueError) as exc:
            raise ConfigError(f"--from-snapshot {self.folder}: {exc}") from exc
        self.calls: list[dict[str, Any]] = []
        self.missing: list[str] = []
        self.last_status: Optional[int] = None
        self.last_body: Any = None

    @property
    def base_url(self) -> str:
        return f"snapshot://{self.snapshot_id}"

    def find_text(self, query: str, at: Optional[Any] = None) -> Optional[core_replies.Reply]:
        """The saved reply to `query` at `at` (else the snapshot's moment),
        or None. Not an ask: a miss is not counted (core.traffic)."""
        when = at if at is not None else self.moment
        return self._client.find(core_replies.Question(
            tool=TOOL_NAME, label="", query=query, kind="instant",
            time=core_timing.record_time(when) if when is not None else None))

    def prom_get(self, query: str, at: Optional[int] = None,
                 timeout: Optional[int] = None) -> dict[str, Any]:
        del timeout
        self.last_status, self.last_body = None, None
        self.calls.append({"query": query, "at": at})
        try:
            reply = self._client.query(query, at=at, tool=TOOL_NAME)
        except core_replies.ReplyNotRecorded as exc:
            self.missing.append(query)
            raise ReplyNotRecordedError(
                f"reply not recorded in snapshot {self.snapshot_id}") from exc
        self.last_status, self.last_body = reply.http_status, reply.body
        # The same rules as a live reply (PromClient.prom_get).
        if reply.http_status is None:
            raise PromError(reply.error or "query failed (no detail)")
        if reply.http_status != 200:
            raise PromError(f"prometheus returned HTTP {reply.http_status}")
        if not isinstance(reply.body, dict):
            raise PromError(reply.error or "reply was not JSON")
        return reply.body


def parse_at(value: Any) -> Optional[int]:
    """--at: RFC3339 text or Unix seconds -> Unix seconds. None stays None."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return core_timing.RunMoment.of(value).epoch
    except (core_timing.TimingError, ValueError, OverflowError, OSError) as exc:
        raise ConfigError(f"--at {value!r}: {exc}") from exc


def default_moment() -> int:
    """The one moment a run asks about when --at is not given: 23:59:59Z of
    the last complete UTC day (core.timing)."""
    return core_timing.fixed_moment().epoch


def output_tag(epoch: int) -> str:
    """The folder under --out for one run: the data day (core.timing
    folder_name, the rule all three detectors keep), named by DATA time."""
    return core_timing.folder_name(int(epoch))


def load_traffic_previous(path: Optional[str]) -> Optional[dict[str, Any]]:
    """--traffic-previous: the previous run's traffic discovery (a
    core.traffic result, its "discovery" part, or the runner's discovery
    file). A change since then is reported as a change."""
    if not path:
        return None
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"--traffic-previous {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ConfigError(f"--traffic-previous {path}: not a JSON object")
    return doc


def is_new_state_folder(state_path: Path) -> bool:
    """True when there is no state file and its folder is missing or empty:
    a new pool's own state folder (the per-pool runner gives each pool one
    and never runs init-state). The same rule as the headroom tool. A folder
    that holds other files is never taken over, so a mistyped path is still
    refused, never silently started over. A state FILE named on the
    command line (`--state x.db`, the old form) that is missing is refused
    too."""
    folder = state_path.parent
    return (state_path.name == STATE_FILENAME and not state_path.exists()
            and (not folder.exists() or not any(folder.iterdir())))


def open_scratch_copy(state_path: Path) -> sqlite3.Connection:
    """A what-if run's state: an in-memory copy. The run reads the real
    history and writes nothing back. History never counts a what-if run.
    For a new pool's empty state folder: an empty in-memory state, and
    nothing is created on disk."""
    if is_new_state_folder(state_path):
        mem = sqlite3.connect(":memory:")
        mem.executescript((PACKAGE_ROOT / "config" / "schema.sql").read_text(encoding="utf-8"))
        mem.execute("PRAGMA foreign_keys = ON")
        mem.row_factory = sqlite3.Row
        return mem
    if not state_path.exists():
        raise StateError(f"state file missing: {state_path}. Run `init-state` first.")
    # The state is WAL mode (schema.sql). With no unmerged WAL, everything is
    # in the main file: open it immutable, so SQLite needs and creates no
    # -shm beside it (a read-only WAL open without one fails). With a
    # non-empty -wal its rows are needed: open read-only and let SQLite read
    # it (headroom's Ledger.scratch_copy does the same).
    wal = Path(f"{state_path}-wal")
    pending = wal.is_file() and wal.stat().st_size > 0
    uri = Path(state_path).resolve().as_uri() + ("?mode=ro" if pending else "?mode=ro&immutable=1")
    src = sqlite3.connect(uri, uri=True)
    try:
        mem = sqlite3.connect(":memory:")
        src.backup(mem)
    finally:
        src.close()
    mem.execute("PRAGMA foreign_keys = ON")
    mem.row_factory = sqlite3.Row
    return mem


# ---------------------------------------------------------------------------
# --record-replies. Off unless asked for. Writes one JSON line per query as it
# returns, in the shape a replay store reads back: the exact query, the moment
# asked about, and the raw reply or the error. Never the bearer token.
# ---------------------------------------------------------------------------
REDACTED = core_safety.PLACEHOLDER_REDACTED


def errors_path_for(path: Path) -> Path:
    """Where failed replies go: `errors.jsonl` beside a `replies.jsonl` (the
    snapshot layout), else `<name>.errors.jsonl` beside the file."""
    path = Path(path)
    if path.name == "replies.jsonl":
        return path.with_name("errors.jsonl")
    return path.with_name(path.stem + ".errors.jsonl")


class ReplyRecorder:
    """Writes one reply line per question, as each query returns.

    The file is core's reply format, kept by core's ReplyWriter: one line
    per question, rewritten with temp file + rename after every reply, so
    running twice never duplicates a line. A failed reply never replaces an
    ok one for the same question, so every failed reply is ALSO appended to
    the errors file (errors_path_for): a later run that failed is never
    hidden.

    Each line carries a pool ID: the run's pool for the pool's own
    questions, `_cluster` for the cluster-wide ones.
    """

    def __init__(self, path: Path, *, pool: str = "_cluster",
                 secrets: Iterable[Optional[str]] = ()) -> None:
        self.path = Path(path)
        self.errors_path = errors_path_for(self.path)
        self.pool = pool
        self.secrets = tuple(s for s in secrets if s)
        self._writer = core_replies.ReplyWriter(
            self.path, errors_path=self.errors_path, secrets=self.secrets,
            placeholder=REDACTED)

    def record(self, *, label: str, query: str, at: int, ok: bool,
               http_status: Optional[int], body: Any, error: Optional[str],
               elapsed_s: Optional[float], pool: Optional[str] = None) -> None:
        if not ok and not error:
            error = "query failed"
        question = core_replies.Question(
            tool=TOOL_NAME, label=label, query=query, kind="instant",
            time=iso(at), pool=pool or self.pool)
        self._writer.write(core_replies.Reply(
            question=question, captured_at=now_iso(), ok=bool(ok),
            http_status=http_status, body=body,
            error=error if not ok else None,
            elapsed_s=round(elapsed_s, 6) if elapsed_s is not None else None))

    def close(self) -> None:
        self._writer.close()


# ---------------------------------------------------------------------------
# Window keying (spec 6.1). Derived from DATA time, never from process start.
# ---------------------------------------------------------------------------
def window_id(query_ts_epoch: int, window_seconds: int) -> str:
    """Derive the window from the DATA timestamp, never from process start time.

    query_ts_epoch is the Prometheus evaluation timestamp used for every query
    in this run: one timestamp, pinned once in PHASE 0 and passed as &time= to
    every query. It is NOT time.time() at import, and it is NOT when the agent
    decided to call us.

    Epoch-aligned, so the bucket boundaries are identical on every machine in
    every timezone. No DST hole, no double-counted hour. A 24h window starts at
    UTC midnight.
    """
    return core_timing.window_id(int(query_ts_epoch), int(window_seconds))


def window_id_for_index(idx: int, window_seconds: int) -> str:
    """CONVENTIONS.md section 7: 'W24-YYYYMMDD' for 24h windows, and
    'W<hours>-YYYYMMDDTHH' for other lengths (same as headroom-ledger).

    State written before this id format used 'w<seconds>-<idx>'. Those rows are
    still found, because every lookup is keyed on (window_seconds, window_idx),
    never on the id string.
    """
    window_seconds = int(window_seconds)
    return core_timing.window_id(int(idx) * window_seconds, window_seconds)


def window_index(query_ts_epoch: int, window_seconds: int) -> int:
    return core_timing.window_index(int(query_ts_epoch), int(window_seconds))


def iso(epoch: int) -> str:
    return core_timing.format_rfc3339(core_timing.parse_moment(int(epoch)))


def now_iso() -> str:
    return core_timing.format_rfc3339(core_timing.utc_now())


def render_lookback(seconds: int) -> str:
    """Render a window length as a PromQL duration (core.timing.lookback_text).
    No hardcoded 24h anywhere."""
    return core_timing.lookback_text(seconds)


def load_toml(path: Path) -> dict[str, Any]:
    if tomllib is None:  # pragma: no cover
        raise ConfigError("Python 3.11+ required (tomllib missing)")
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_config(config_path: Optional[Path] = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else PACKAGE_ROOT / "config" / "peer_group.toml"
    if not path.exists():
        raise ConfigError(f"config not found: {path}")
    return load_toml(path)


def load_metrics(metrics_path: Optional[Path] = None) -> dict[str, Any]:
    path = Path(metrics_path) if metrics_path else PACKAGE_ROOT / "config" / "metrics.yaml"
    if not path.exists():
        raise ConfigError(f"metrics file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    if not isinstance(doc, dict) or "metrics" not in doc:
        raise ConfigError("metrics.yaml must be a mapping with a 'metrics' key")
    return doc


# ---------------------------------------------------------------------------
# Cluster names: cluster.yaml, one pool per run (detectors/core/scope.py)
# ---------------------------------------------------------------------------
Scope = core_scope.PoolScope

# The one placeholder that is not a core variable: a tool setting, not a
# cluster name. Any other {NAME} (the old {NS}, {EPP}, {WIN}) is an error.
SHORT_WINDOW_PLACEHOLDER = "{SHORT_WIN}"
_OLD_PLACEHOLDER = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")

# Templates allowed to read EPP metrics without $EPP_SELECTOR. None: the
# old per-namespace EPP census is replaced by the shared traffic check
# (detectors/core/traffic.py), whose questions are not pool templates.
UNSCOPED_EPP_QUERIES: frozenset[str] = frozenset()

# The shared traffic check (Phase 1 step 7; A5, A12, C4). Exact question
# texts from core, the same in all three detectors and in the recorder, so
# a snapshot holds them once. They cover every namespace on purpose: the
# check needs every EPP's traffic and pool to tell which EPPs serve this
# pool. Recorded with pool "_cluster".
TRAFFIC_QUESTIONS = (
    ("traffic", core_traffic.QUESTION_LABELS["traffic"], core_traffic.TRAFFIC_QUERY),
    ("epp_pools", core_traffic.QUESTION_LABELS["epp_pools"], core_traffic.EPP_POOL_QUERY),
    ("epp_pools_fallback", core_traffic.QUESTION_LABELS["epp_pools_fallback"],
     core_traffic.EPP_POOL_FALLBACK_QUERY),
)


def load_cluster_scope(cluster_path: Optional[str], pool_id: Optional[str] = None
                       ) -> tuple[core_scope.Cluster, Scope]:
    """cluster.yaml and the variables of the one pool this run is for.

    `pool_id` may be left out when cluster.yaml declares exactly one pool.
    """
    if not cluster_path:
        raise ConfigError(
            "no cluster.yaml given: pass --cluster PATH. The pool's namespace, "
            "EPPs and labels come from it; this tool holds no cluster names.")
    try:
        cluster = core_scope.load_cluster(cluster_path)
    except (core_scope.ScopeError, ValueError) as exc:
        raise ConfigError(str(exc)) from exc
    if pool_id is None:
        ids = cluster.pool_ids()
        if len(ids) != 1:
            raise ConfigError(
                f"--pool is needed: {cluster_path} declares {len(ids)} pools "
                f"({', '.join(ids)})")
        pool_id = ids[0]
    try:
        return cluster, core_scope.pool_scope(cluster, pool_id)
    except core_scope.ScopeError as exc:
        raise ConfigError(str(exc)) from exc


def lookback_in_days(seconds: int) -> str:
    """A window as whole days when it is whole days ("1d"), the spelling the
    rule pack uses. Only for questions that reuse a rule-pack question text,
    so a recorded reply answers them; else as render_lookback."""
    seconds = int(seconds)
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    return render_lookback(seconds)


def render_promql(template: str, *, scope: Scope, window_seconds: int,
                  short_window: str, lookback: Optional[str] = None) -> str:
    """Fill the pool's variables ($VLLM_SELECTOR, $EPP_SELECTOR, ...),
    $LOOKBACK and {SHORT_WIN} in a query template.

    $LOOKBACK comes from window_seconds, so setting window_seconds: 21600 turns
    every counter query into [6h]. No hardcoded 24h survives in this file.
    An unknown variable is an error, never left in the query.
    """
    text = template.replace(SHORT_WINDOW_PLACEHOLDER, short_window)
    left = _OLD_PLACEHOLDER.search(text)
    if left:
        raise ConfigError(f"unknown placeholder {left.group(0)} in query: {template}")
    lookback = lookback or render_lookback(window_seconds)
    if isinstance(scope, core_scope.PoolScope):
        values: Any = dataclasses.replace(
            scope, values={**scope.values, "LOOKBACK": lookback})
    else:
        values = {**dict(scope), "LOOKBACK": lookback}
    try:
        return core_scope.substitute(text, values)
    except core_scope.UnknownVariable as exc:
        raise ConfigError(f"unknown variable ${exc.name} in query: {template}") from exc
    except core_scope.VariableUnavailable as exc:
        raise QueryNotScoped(exc.name, exc.reason) from exc


def metric_promql(metric: dict[str, Any], scope: Scope,
                  window_seconds: int, short_window: str,
                  key: str = "promql_template") -> str:
    tmpl = metric.get(key)
    if not tmpl:
        raise ConfigError(f"{metric.get('name')}: missing {key}")
    return render_promql(tmpl, scope=scope, window_seconds=window_seconds,
                         short_window=short_window)


def status_probe_query(scope: Scope) -> str:
    """The one query `status` may send, for this pool."""
    return render_promql(STATUS_PROBE_TEMPLATE, scope=scope, window_seconds=86400,
                         short_window="")


def minimal_cluster(scope: Scope) -> core_scope.Cluster:
    """A one-pool cluster built from a scope: the pool and its EPPs in use
    as active. For callers (tests, other front ends) that give the Analyzer only a
    scope; a real run passes the cluster.yaml it loaded."""
    pool = core_scope.Pool(id=scope.pool_id, namespace=scope.namespace,
                           server_label=scope.server_label,
                           role_label=scope.values.get("ROLE_LABEL",
                                                       core_scope.DEFAULT_ROLE_LABEL))
    epps = tuple(core_scope.Epp(name=e, pool=scope.pool_id, role="active")
                 for e in scope.epps)
    return core_scope.Cluster(cluster_id=scope.cluster_id, pools=(pool,), epps=epps)


def epp_selector(scope: Scope) -> str:
    """The rendered $EPP_SELECTOR of the pool (an error when it has none)."""
    return render_promql("$EPP_SELECTOR", scope=scope, window_seconds=86400,
                         short_window="")


def validate_query(metric: dict[str, Any], template: str) -> None:
    """Refuse a query that an EPP metric needs scoped but is not.

    The spare EPP deployments emit full metric sets at zero. An unscoped EPP
    peer group has median 0 and MAD 0, so the one LIVE pod is the maximum
    deviation and the HEALTHY pod gets reported as the outlier. Exactly
    backwards. This raises; it does not warn and continue.

    Checked on the TEMPLATE: the EPPs in use are only known after the
    traffic check, and may be none (EPP rules stopped).
    """
    if metric.get("requires_epp_scope") and not core_scope.uses_variable(
            template, "EPP_SELECTOR"):
        raise ConfigError(f"{metric['name']}: EPP metric missing the active EPP scope")


def check_template(template: str) -> None:
    """Refuse a template with an old {NAME} placeholder or an unknown
    $NAME. Needs no pool: names are only filled in at run time."""
    text = template.replace(SHORT_WINDOW_PLACEHOLDER, "")
    left = _OLD_PLACEHOLDER.search(text)
    if left:
        raise ConfigError(f"unknown placeholder {left.group(0)} in query: {template}")
    for name in core_scope.variables_in(text):
        if name not in core_scope.VARIABLES:
            raise ConfigError(f"unknown variable ${name} in query: {template}")


def _templates(doc: dict[str, Any]) -> list[tuple[str, str]]:
    """(where, template) for every query template in metrics.yaml."""
    out: list[tuple[str, str]] = []
    for group in ("metrics", "context_metrics"):
        for entry in doc.get(group, []) or []:
            for key in ("promql_template", "secondary_promql_template",
                        "per_gpu_promql_template", "absent_template",
                        "liveness_template"):
                if entry.get(key):
                    out.append((f"{group}.{entry.get('name')}.{key}", str(entry[key])))
    for probe in doc.get("liveness_probes", []) or []:
        for key in ("absent_template", "liveness_template"):
            if probe.get(key):
                out.append((f"liveness_probes.{probe.get('metric')}.{key}",
                            str(probe[key])))
    for group in ("classifier_queries", "discovery_queries"):
        for key, value in (doc.get(group) or {}).items():
            out.append((f"{group}.{key}", str(value)))
    for key, entry in (doc.get("evidence_queries") or {}).items():
        out.append((f"evidence_queries.{key}", str(entry["template"])))
    return out


def lint_templates(doc: dict[str, Any],
                   cluster: Optional[core_scope.Cluster] = None) -> None:
    """Refuse a template that names a namespace or an EPP directly, uses an
    unknown variable, or scopes a vLLM or GPU question by namespace only
    (core's linter). Names come from cluster.yaml, never from metrics.yaml."""
    for where, template in [*_templates(doc), ("status.probe", STATUS_PROBE_TEMPLATE)]:
        problems = core_scope.lint_query(
            template, cluster=cluster,
            allow_unscoped_epp=where in UNSCOPED_EPP_QUERIES)
        if problems:
            raise ConfigError(f"{where}: {problems[0].message}")


def validate_metrics_doc(doc: dict[str, Any], window_seconds: int = 86400,
                         short_window: str = "30m", *, scope: Optional[Scope] = None,
                         cluster: Optional[core_scope.Cluster] = None) -> list[str]:
    """Run every guard from spec 3, 4.4, 4.5. Returns a list of notes.

    Every check is on the templates. Which EPPs and servers a run uses is
    only known at run time (the traffic check), so nothing here needs them.
    `scope` is kept for callers; it is not needed.
    """
    del scope, window_seconds, short_window
    for _where, template in [*_templates(doc), ("status.probe", STATUS_PROBE_TEMPLATE)]:
        check_template(template)
    notes: list[str] = []
    all_entries = list(doc.get("metrics", []))
    all_entries += list(doc.get("context_metrics", []) or [])
    seen: set[str] = set()

    blob_parts: list[str] = []
    for entry in all_entries:
        for key in ("promql_template", "secondary_promql_template",
                    "per_gpu_promql_template"):
            if entry.get(key):
                blob_parts.append(str(entry[key]))
    for group in ("liveness_probes", "classifier_queries", "discovery_queries"):
        node = doc.get(group)
        if isinstance(node, dict):
            blob_parts.extend(str(v) for v in node.values())
        elif isinstance(node, list):
            for item in node:
                blob_parts.extend(str(v) for v in item.values())
    # Evidence-only questions are still questions: the same guards apply.
    for entry in (doc.get("evidence_queries") or {}).values():
        if isinstance(entry, dict) and entry.get("template"):
            blob_parts.append(str(entry["template"]))
    blob = "\n".join(blob_parts)

    for prefix in BANNED_METRIC_PREFIXES:
        if prefix in blob:
            raise ConfigError(
                f"banned metric prefix {prefix!r} present: it returns nothing or "
                "does not exist on this cluster")
    if RENAMED_METRIC in blob:
        raise ConfigError(
            f"{RENAMED_METRIC} does not exist: the V1 rename to "
            "vllm:kv_cache_usage_perc is complete. Querying the old name returns "
            "empty, which a naive scorer reads as 'no outliers'.")
    for name in FORBIDDEN_METRIC_NAMES:
        if re.search(re.escape(name) + r"(?![A-Za-z0-9_:])", blob):
            raise ConfigError(
                f"{name} is absent or forbidden on this cluster (CONVENTIONS.md "
                "section 4). For request counts use llm_d_epp_request_total.")
    if f"{GAUGE_NO_TOTAL}_total" in blob:
        raise ConfigError(
            f"{GAUGE_NO_TOTAL} is a GAUGE and must NOT have the _total suffix. "
            "Do not 'fix' this suffix back to the upstream spelling.")

    # Every vllm: counter reference must carry _total.
    for raw in re.findall(r"vllm:[A-Za-z0-9_:]+", blob):
        base = raw
        for suffix in ("_bucket", "_count", "_sum"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        if base.startswith(GAUGE_NO_TOTAL):
            continue
        counterish = any(tok in base for tok in (
            "_hits", "_queries", "tokens", "preemptions", "expired_reqs",
            "notifications_after_expiry", "request_success", "flops",
            "_bytes_per_gpu"))
        if counterish and not base.endswith("_total"):
            raise ConfigError(
                f"{raw}: vLLM counters require the _total suffix on this cluster")

    for entry in doc.get("metrics", []):
        name = entry.get("name")
        if not name:
            raise ConfigError("metric with no name")
        if name in seen:
            raise ConfigError(f"duplicate metric name {name}")
        seen.add(name)
        if not entry.get("promql_template"):
            raise ConfigError(f"{name}: missing promql_template")
        validate_query(entry, str(entry["promql_template"]))
        if entry.get("secondary_promql_template"):
            validate_query(entry, str(entry["secondary_promql_template"]))
        if entry.get("span_detector", {}).get("enabled"):
            sd = entry["span_detector"]
            for required in ("min_spread_ratio", "edge_percentile", "min_group_n",
                             "direction", "score_mode"):
                if required not in sd:
                    raise ConfigError(
                        f"{name}: span_detector missing {required}")
            if sd["score_mode"] != "absolute_span":
                raise ConfigError(
                    f"{name}: span_detector score_mode must be absolute_span")
        notes.append(f"{name}: ok")

    for entry in doc.get("context_metrics", []) or []:
        if entry.get("sampled") and entry.get("alertable", False):
            raise ConfigError(
                f"{entry.get('name')}: a sampled metric must be alertable: false")
        notes.append(f"{entry.get('name')}: context only")

    for probe in doc.get("liveness_probes", []) or []:
        if not probe.get("liveness_template"):
            raise ConfigError(
                f"{probe.get('metric')}: liveness probe missing liveness_template. "
                "absent_over_time alone is NOT sufficient: the MFU family is "
                "scraped but frozen, so a presence check passes it as healthy.")
        if probe.get("requires_epp_scope") and not core_scope.uses_variable(
                str(probe.get("absent_template", "")), "EPP_SELECTOR"):
            raise ConfigError(
                f"{probe.get('metric')}: EPP metric missing the active EPP scope")
    lint_templates(doc, cluster)
    return notes


# ---------------------------------------------------------------------------
# Robust scoring (spec 5)
# ---------------------------------------------------------------------------
def safe_div(numerator: float, denominator: float) -> float:
    """Division that refuses to invent a number.

    Division by zero is an error. It is never 0 and it is never inf: an inf
    serialized by json.dumps becomes bare `Infinity`, which is invalid JSON and
    silently breaks downstream readers.
    """
    if denominator == 0:
        raise DivisionByZeroError("division by zero")
    result = numerator / denominator
    if not math.isfinite(result):
        raise DivisionByZeroError("division produced a non-finite value")
    return result


def mad_of(values: Iterable[float]) -> tuple[float, float]:
    """Return (median, MAD).

    MAD, never standard deviation. In a group of a few dozen pods, two outliers inflate sigma
    enough to hide themselves inside the interval they created (masking).
    Standard deviation has a breakdown point of 0%: one bad value moves it
    without limit. The median's breakdown point is 50% and MAD inherits it.
    """
    xs = sorted(float(v) for v in values)
    if not xs:
        raise ValueError("no values")
    med = statistics.median(xs)
    mad = statistics.median([abs(x - med) for x in xs])
    return med, mad


def robust_z(values: dict[str, float], eps_floor: float) -> dict[str, Any]:
    """values: pod -> value. Returns scores plus a degeneracy verdict.

    sigma_hat = 1.4826 * MAD. The 1.4826 is 1/Phi^-1(0.75) = 1/0.6745, which
    makes 1.4826*MAD a consistent estimator of sigma for normal data — so a
    robust z of 3.5 carries the same meaning as a classical z of 3.5, and you
    get robustness without relearning your thresholds.

    Never emits infinity and never divides by zero.
    """
    if not values:
        return {"mode": "no_data", "scores": {}}

    xs = sorted(float(v) for v in values.values())
    med, mad = mad_of(xs)
    sigma = MAD_TO_SIGMA * mad

    if all(x == 0.0 for x in xs):
        # Not a result, a data problem (spec 5.5). Never report "no outliers"
        # from an all-zeros group; report "no data".
        return {"mode": "all_zeros", "median": 0.0, "mad": 0.0, "scores": {}}

    if sigma <= 0.0:
        # MAD = 0 but not all zeros: a tight majority plus possible exact
        # outliers. Do NOT divide. Switch to an absolute-deviation rule.
        n_diff = sum(1 for x in xs if x != med)
        out: dict[str, Any] = {}
        for pod, x in values.items():
            dev = abs(float(x) - med)
            if dev > eps_floor:
                out[pod] = {
                    "value": float(x), "median": med, "mad": 0.0,
                    "z_robust": None,
                    "score_mode": "mad_zero_absolute",
                    "abs_deviation": dev,
                    "relative_deviation": (dev / abs(med)) if med else None,
                }
        return {"mode": "mad_zero", "median": med, "mad": 0.0,
                "sigma_hat": 0.0, "n_differing": n_diff, "scores": out}

    return {"mode": "normal", "median": med, "mad": mad, "sigma_hat": sigma,
            "scores": {p: {"value": float(x),
                           "z_robust": safe_div(float(x) - med, sigma),
                           "abs_deviation": abs(float(x) - med),
                           "relative_deviation": (
                               safe_div(float(x) - med, abs(med)) if med else None),
                           "median": med, "mad": mad,
                           "score_mode": "robust_z"}
                       for p, x in values.items()}}


def spread_ratio(values: Iterable[float]) -> Optional[float]:
    """max / min, or None when min is 0.

    None, not inf: an inf here would serialize as bare Infinity. A group whose
    minimum is exactly 0 has an undefined ratio and the span detector falls back
    to the absolute span.
    """
    xs = [float(v) for v in values]
    if not xs:
        return None
    lo, hi = min(xs), max(xs)
    if lo == 0.0:
        return None
    try:
        return safe_div(hi, lo)
    except DivisionByZeroError:
        return None


def span_detector(values: dict[str, float], cfg: dict[str, Any]
                  ) -> dict[str, Any]:
    """The span rule, as an INDEPENDENT first-class detector (spec 5.9).

    It is not a tie-breaker and it does not suppress or replace the z score.
    Both are computed and both are emitted. On a wide prefill group this is
    the rule that actually fires on the headline finding. In the test replay
    the idle pod sits at 0.002 against a peer median of 0.20 with a robust z
    of -2.43, comfortably BELOW the 3.5 threshold. The z estimator is behaving
    correctly — the group is genuinely 155x wide, so MAD is 0.055 and
    sigma_hat is 0.0815, and 0.198/0.0815 = 2.43. A wide group dilutes the z
    of a pod at the floor. A z-only detector would report an all-clear on the
    single clearest piece of waste in the pool.

    Four filters keep it safe: min_spread_ratio 20, an edge-percentile
    requirement, a minimum group size of 10, and the same persistence gate. A
    tight decode group (a few x) never fires.
    """
    result: dict[str, Any] = {"fired": False, "pods": {}, "spread_ratio": None,
                              "absolute_span": None}
    if not cfg.get("enabled"):
        return result
    n = len(values)
    if n < int(cfg.get("min_group_n", 10)):
        result["skip_reason"] = "group_too_small_for_span"
        return result
    xs = sorted(float(v) for v in values.values())
    lo, hi = xs[0], xs[-1]
    ratio = spread_ratio(xs)
    result["spread_ratio"] = ratio
    result["absolute_span"] = hi - lo
    if ratio is None or ratio < float(cfg["min_spread_ratio"]):
        return result

    edge_pct = float(cfg["edge_percentile"])
    k = max(1, int(math.floor(n * edge_pct)))
    direction = cfg.get("direction", "lower_is_idle")
    low_edge = set(xs[:k])
    high_edge = set(xs[-k:])
    for pod, raw in values.items():
        v = float(raw)
        at_low = v in low_edge
        at_high = v in high_edge
        if direction == "lower_is_idle" and not at_low:
            continue
        if direction == "higher_is_waste" and not at_high:
            continue
        if direction == "either" and not (at_low or at_high):
            continue
        result["pods"][pod] = {
            "value": v,
            "score_mode": cfg.get("score_mode", "absolute_span"),
            "spread_ratio": ratio,
            "absolute_span": hi - lo,
            "group_min": lo,
            "group_max": hi,
            "edge": "low" if at_low else "high",
        }
    result["fired"] = bool(result["pods"])
    return result


def bimodal_split(values: dict[str, float]) -> dict[str, Any]:
    """Split a group at the midpoint of its range and report both modes.

    Used when more than half a group is affected: the median IS the fault, so it
    is not a usable baseline. Reporting the two modes says what the median
    cannot.
    """
    xs = sorted(float(v) for v in values.values())
    if not xs:
        return {"low_mode_median": None, "high_mode_median": None,
                "low_mode_n": 0, "high_mode_n": 0, "split_at": None}
    midpoint = (xs[0] + xs[-1]) / 2.0
    low = [x for x in xs if x <= midpoint]
    high = [x for x in xs if x > midpoint]
    return {
        "split_at": midpoint,
        "low_mode_median": statistics.median(low) if low else None,
        "high_mode_median": statistics.median(high) if high else None,
        "low_mode_n": len(low),
        "high_mode_n": len(high),
    }


# ---------------------------------------------------------------------------
# Persistence gate (spec 6)
# ---------------------------------------------------------------------------
MIN_WINDOWS_TO_JUDGE = 3
MIN_OUTLYING_WINDOWS = 3
COVERAGE_WINDOWS = 7


def persistence_verdict(outlying: int, with_data: int, gaps: int = 0,
                        min_windows_to_judge: int = MIN_WINDOWS_TO_JUDGE,
                        min_outlying: int = MIN_OUTLYING_WINDOWS) -> str:
    """Three-way verdict. Thin coverage is its own state, not a negative result.

    A pod can be genuinely broken and land in INSUFFICIENT_COVERAGE purely
    because nobody invoked the tool. Reporting that as "not persistent" would be
    a false all-clear.
    """
    if with_data < min_windows_to_judge:
        return "INSUFFICIENT_COVERAGE"   # cannot judge. Not a negative result.
    if outlying >= min_outlying:
        return "PERSISTENT"
    return "NOT_PERSISTENT"              # judged, and it did not recur


def coverage_text(outlying: int, with_data: int, gaps: int, verdict: str) -> str:
    """Python builds this string; the agent prints it verbatim."""
    gap_part = f"{gaps} gap" + ("s" if gaps != 1 else "")
    if verdict == "INSUFFICIENT_COVERAGE":
        return (f"{outlying} of last {with_data} windows with data, "
                f"{gaps} gaps — cannot judge")
    return f"{outlying} of last {with_data} windows, {gap_part}"


def warmup_mode(windows_with_data: int) -> str:
    if windows_with_data <= 1:
        return "WARMUP_W1"
    if windows_with_data == 2:
        return "WARMUP_W2"
    if windows_with_data < COVERAGE_WINDOWS:
        return "WARMUP_PARTIAL"
    return "STEADY"


def group_size_ref(expected: Optional[dict[str, Any]], counts: dict[str, int]) -> int:
    """The pool's largest role group, for rank_score's size factor: the
    larger of its expected prefill and decode pods (cluster.yaml
    expected_pods), else, when it declares neither, the larger role in the
    census this run found. Never another pool's fleet. At least 1."""
    declared = [int(expected[r]) for r in ("prefill", "decode") if expected and r in expected]
    if declared:
        return max(max(declared), 1)
    return max(counts.get("prefill", 0), counts.get("decode", 0), 1)


def rank_score(magnitude: Optional[float], windows_outlying: int,
               windows_with_data: int, verdict: str, group_n: int,
               confidence: str, z_cap: float = 50.0, *, size_ref: int) -> float:
    """Persistence-weighted ranking (spec 6.8).

    `size_ref` is the pool's own largest role group (group_size_ref): a group
    that big scores the full size factor. An earlier version wrote one pool's
    decode count here; each pool now measures against its own.

    Persistence is weighted highest: a z of 400 in one window ranks below a z of
    5 in six windows, because durable waste beats a spectacular blip.

    The `cov` factor matters. Without it, `pers` is a ratio, so 3-of-3 scores
    1.0 while 6-of-7 scores 0.857 — thin coverage would outrank thorough
    coverage. The discount makes more observed windows strictly better.
    """
    mag = min(abs(magnitude or 0.0), z_cap) / z_cap                  # 0..1
    pers = windows_outlying / max(windows_with_data, 1)              # 0..1
    ref = max(int(size_ref), 1)
    size = min(group_n, ref) / ref                                   # 0..1
    v = {"INCIDENT": 1.00, "HEADROOM": 0.85,
         "WATCH": 0.40, "DATA_SUSPECT": 0.10}[verdict]
    c = {"high": 1.0, "medium": 0.7, "low": 0.4, "none": 0.1}[confidence]
    cov = min(windows_with_data, COVERAGE_WINDOWS) / float(COVERAGE_WINDOWS)
    return round(100.0 * (0.40 * pers + 0.30 * mag + 0.15 * size + 0.15 * v)
                 * c * cov, 2)


# ---------------------------------------------------------------------------
# Classifier (spec 7)
# ---------------------------------------------------------------------------
# Bands (CONVENTIONS.md sections 5 and 6). UNKNOWN means an input was missing.
# Missing is never "fine": UNKNOWN blocks a headroom verdict exactly like HIGH
# does, but it is reported as UNKNOWN, not dressed up as a measurement.
SATURATION_MEDIUM = 0.40
SATURATION_HIGH = 0.60
SATURATION_CRITICAL = 0.85
PREEMPTIONS_INCIDENT = 100       # > 100 over the window is an incident
HEADROOM_BLOCKING_BANDS = frozenset({"HIGH", "CRITICAL", "UNKNOWN"})


def band_saturation(value: Optional[float]) -> str:
    """LOW < 0.40 <= MEDIUM < 0.60 <= HIGH < 0.85 <= CRITICAL."""
    if value is None:
        return "UNKNOWN"
    if value >= SATURATION_CRITICAL:
        return "CRITICAL"
    if value >= SATURATION_HIGH:
        return "HIGH"
    if value >= SATURATION_MEDIUM:
        return "MEDIUM"
    return "LOW"


def band_waiting(value: Optional[float]) -> str:
    """Capacity waiting only. `deferred` is flow-control policy, not pressure."""
    if value is None:
        return "UNKNOWN"
    if value > 5:
        return "HIGH"
    if value >= 1:
        return "MEDIUM"
    return "LOW"


def band_preemptions(value: Optional[float]) -> str:
    """0 healthy; > 0 warn (MEDIUM); > 100 incident (CRITICAL)."""
    if value is None:
        return "UNKNOWN"
    if value > PREEMPTIONS_INCIDENT:
        return "CRITICAL"
    if value > 0:
        return "MEDIUM"
    return "LOW"


# UNKNOWN sits above MEDIUM (it blocks headroom) but below HIGH and CRITICAL:
# a measured HIGH is a stronger statement than "we could not look".
_BAND_ORDER = {"LOW": 0, "MEDIUM": 1, "UNKNOWN": 2, "HIGH": 3, "CRITICAL": 4}


def combine_bands(*bands: str) -> str:
    return max(bands, key=lambda b: _BAND_ORDER[b])


def classify(*, stale_endpoints: Optional[float], is_outlier: bool,
             persistence: str, band: str, scrape_gap_suspected: bool,
             pod_preemptions: Optional[float],
             pod_waiting_capacity: Optional[float],
             low_side: bool, finding_type: str,
             majority_affected: bool = False) -> tuple[str, list[str]]:
    """Headroom-vs-overload decision table (spec 7.4) plus the overrides.

    `band` is one of LOW, MEDIUM, HIGH, CRITICAL, UNKNOWN. A pod value of None
    means that pod's input is missing; it is never read as 0. A
    `stale_endpoints` of None means the telemetry check was not done (the
    reply failed, was not sent, or was not recorded): it is not "healthy",
    so it blocks headroom.

    Returns (verdict, overrides_applied).
    """
    overrides: list[str] = []

    if stale_endpoints and stale_endpoints > 0:
        # Telemetry scraping is broken, which invalidates the whole run. Do not
        # report headroom from a window in which the scraper was unhealthy.
        return "DATA_SUSPECT", ["telemetry_suspect_global"]

    if not is_outlier:
        return "NO_FINDING", overrides

    if scrape_gap_suspected:
        overrides.append("scrape_gap_suspected")
        return "DATA_SUSPECT", overrides

    if finding_type == "absolute_floor_breach":
        verdict = ("INCIDENT" if band in ("HIGH", "CRITICAL")
                   else "WATCH" if band == "UNKNOWN" else "HEADROOM")
        if majority_affected:
            overrides.append("majority_affected_peer_baseline_untrusted")
    elif persistence == "PERSISTENT":
        verdict = {"LOW": "HEADROOM", "MEDIUM": "WATCH", "UNKNOWN": "WATCH",
                   "HIGH": "INCIDENT", "CRITICAL": "INCIDENT"}[band]
    else:
        # NOT_PERSISTENT and INSUFFICIENT_COVERAGE both land on the watch list,
        # but they are kept apart in the output: "we looked and it did not
        # recur" is not the same answer as "we could not look".
        verdict = "WATCH"

    # Override 1 — per-pod preemption. 0 healthy, > 0 warn, > 100 incident.
    # A pod preempting while its peers do not is a local capacity problem that
    # the cluster average hides.
    if pod_preemptions is not None and pod_preemptions > PREEMPTIONS_INCIDENT:
        verdict = "INCIDENT"
        overrides.append("pod_preemption_override")
    elif pod_preemptions is not None and pod_preemptions > 0:
        if verdict == "HEADROOM":
            verdict = "WATCH"
        overrides.append("pod_preemption_warn")
    # Override 2 — per-pod capacity waiting.
    if pod_waiting_capacity is not None and pod_waiting_capacity > 5:
        verdict = "INCIDENT"
        overrides.append("pod_capacity_waiting_override")
    # Override 3 — low-side outliers are never INCIDENT. A pod BELOW its peers
    # on a work metric cannot be overloaded.
    if low_side:
        if verdict == "INCIDENT":
            verdict = "HEADROOM"
        overrides.append("low_side_cannot_be_incident")

    # Final gate — HIGH, CRITICAL or UNKNOWN blocks any headroom verdict, and
    # so does a missing per-pod preemption or waiting value. Missing data is
    # never "fine".
    if verdict == "HEADROOM":
        if band in HEADROOM_BLOCKING_BANDS:
            verdict = "WATCH"
            overrides.append(f"headroom_blocked_band_{band.lower()}")
        elif pod_preemptions is None or pod_waiting_capacity is None:
            verdict = "WATCH"
            overrides.append("headroom_blocked_pod_input_missing")
        elif stale_endpoints is None:
            verdict = "WATCH"
            overrides.append("headroom_blocked_stale_endpoints_missing")
        elif pod_preemptions > 0 or pod_waiting_capacity > 5:
            # The low-side cap turned a pod-pressure INCIDENT into HEADROOM.
            # A pod that preempts or keeps requests waiting has no room to
            # spare, so it is WATCH, as one with 1 to 100 preemptions is.
            verdict = "WATCH"
            overrides.append("headroom_blocked_pod_pressure")

    return verdict, overrides


# ---------------------------------------------------------------------------
# JSON emission
# ---------------------------------------------------------------------------
def dumps(obj: Any) -> str:
    """The only serializer. allow_nan=False, so a stray inf or nan RAISES.

    Python emits bare `Infinity` by default, which is invalid JSON and is
    exactly how a MAD=0 case breaks a downstream reader silently.
    """
    return json.dumps(obj, allow_nan=False, sort_keys=True, indent=2)


def rnd(value: Optional[float], precision: int = 6) -> Optional[float]:
    if value is None:
        return None
    v = float(value)
    if not math.isfinite(v):
        raise DivisionByZeroError("refusing to emit a non-finite float")
    return round(v, precision)


def fingerprint_of(pod: Optional[str], metric: str, group_key: str,
                   finding_type: str) -> str:
    raw = f"{pod or ''}|{metric}|{group_key}|{finding_type}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def membership_hash(pods: Iterable[str]) -> str:
    joined = ",".join(sorted(pods))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# State (SQLite)
# ---------------------------------------------------------------------------
def default_state_dir(pool_dir: Optional[str] = None) -> Path:
    """The default state folder. `pool_dir` (a pool ID) adds a subfolder:
    used when cluster.yaml declares several pools, so no two pools ever
    share one window claim and one history by default."""
    env = os.environ.get("PEER_GROUP_STATE_DIR")
    if env:
        base = Path(env)
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "state") / "llm-d-peer-group"
    return base / pool_dir if pool_dir else base


STATE_FILENAME = "peer_state.db"


def default_state_path(pool_dir: Optional[str] = None) -> Path:
    return default_state_dir(pool_dir) / STATE_FILENAME


def resolve_state_path(arg: Optional[str], pool_dir: Optional[str] = None) -> Path:
    """--state is a DIRECTORY (CONVENTIONS.md section 8); the db file inside it
    is peer_state.db. A path ending in .db is still taken as the file itself,
    so old commands keep working. With no --state, the default folder, plus
    `pool_dir` when given (see default_state_dir)."""
    if not arg:
        return default_state_path(pool_dir)
    path = Path(arg).expanduser()
    if path.suffix == ".db":
        return path
    return path / STATE_FILENAME


def pool_dir_for(cluster: core_scope.Cluster, scope: "Scope") -> Optional[str]:
    """The pool ID as a default folder name, only when cluster.yaml declares
    several pools. With one pool the defaults stay as they always were."""
    return scope.pool_id if len(cluster.pool_ids()) > 1 else None


# The pool a state file belongs to, kept in schema_meta. A state file is one
# pool's history: its window claims and its scores. A second pool using the
# same file would see "duplicate" windows, and with --force would delete the
# first pool's rows. So a run for another pool is refused.
OWNER_KEYS = ("cluster_id", "pool_id")


def state_owner(conn: sqlite3.Connection) -> dict[str, Optional[str]]:
    rows = conn.execute(
        "SELECT key, value FROM schema_meta WHERE key IN (?, ?)", OWNER_KEYS).fetchall()
    got = {r[0]: r[1] for r in rows}
    return {k: got.get(k) for k in OWNER_KEYS}


def owner_problem(owner: dict[str, Optional[str]], cluster_id: str,
                  pool_id: str) -> Optional[str]:
    """Why this state file is not this pool's, or None. A file with no owner
    yet (made before pools existed, or by init-state) is anyone's."""
    if owner.get("pool_id") is None and owner.get("cluster_id") is None:
        return None
    if owner.get("cluster_id") == cluster_id and owner.get("pool_id") == pool_id:
        return None
    return (f"this state file belongs to cluster {owner.get('cluster_id')}, pool "
            f"{owner.get('pool_id')}; this run is for cluster {cluster_id}, pool "
            f"{pool_id}. Give each pool its own --state folder.")


def claim_state(conn: sqlite3.Connection, cluster_id: str, pool_id: str) -> None:
    """Mark the state file as this pool's (first run), or refuse it."""
    why = owner_problem(state_owner(conn), cluster_id, pool_id)
    if why:
        raise StateError(why)
    conn.execute("INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('cluster_id', ?)",
                 (cluster_id,))
    conn.execute("INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('pool_id', ?)",
                 (pool_id,))
    conn.commit()


def init_db(state_path: Path, schema_path: Optional[Path] = None) -> None:
    schema_path = schema_path or PACKAGE_ROOT / "config" / "schema.sql"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(state_path))
    try:
        conn.executescript(schema_path.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


def connect_rw(state_path: Path, retries: int = 3) -> sqlite3.Connection:
    if not state_path.exists():
        raise StateError(
            f"state file missing: {state_path}. Run `init-state` first. This tool "
            "does not silently create an empty database, because an empty "
            "database looks exactly like a cold gate.")
    last: Optional[Exception] = None
    for attempt in range(retries):
        try:
            conn = sqlite3.connect(str(state_path), timeout=5.0)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.OperationalError as exc:  # pragma: no cover
            last = exc
            time.sleep(0.1 * (attempt + 1))
    raise sqlite3.OperationalError(f"state file locked after retries: {last}")


def connect_ro(state_path: Path) -> sqlite3.Connection:
    """Open the state file READ-ONLY. A write attempt raises rather than
    succeeding. This is the connection `status` uses."""
    uri = f"file:{state_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def state_span(folder: str | Path) -> dict[str, Any]:
    """Read only: which pool a state folder is for, and the windows it holds
    (seed capture, ascender/snapshot/seeds.py).

    {"present", "pools", "clusters", "window_seconds", "first_window",
    "last_window", "windows": {window index: "data" | "gap"}}. Only the most
    used window length counts. The gap rows a run writes for the windows
    before its own are left out when no run came before them: they say
    nothing about this state. Writes nothing, in or beside the file, so a
    read-only folder works."""
    import tempfile
    db = Path(folder) / STATE_FILENAME
    out: dict[str, Any] = {"present": False, "pools": [], "clusters": [],
                           "window_seconds": None, "first_window": None,
                           "last_window": None, "windows": {}}
    if not db.is_file():
        return out
    out["present"] = True
    wal = Path(f"{db}-wal")
    tmp: Optional[Path] = None
    if wal.is_file() and wal.stat().st_size > 0:
        # Its rows are needed: read a copy of the two files.
        tmp = Path(tempfile.mkdtemp(prefix="peer-span-"))
        (tmp / db.name).write_bytes(db.read_bytes())
        (tmp / wal.name).write_bytes(wal.read_bytes())
        conn = sqlite3.connect(str(tmp / db.name))
    else:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        owner = state_owner(conn)
        size = conn.execute(
            "SELECT window_seconds, COUNT(*) AS n FROM window_coverage"
            " GROUP BY window_seconds ORDER BY n DESC, window_seconds LIMIT 1").fetchone()
        rows = [] if size is None else conn.execute(
            "SELECT window_idx, status FROM window_coverage WHERE window_seconds = ?"
            " ORDER BY window_idx", (size["window_seconds"],)).fetchall()
    except sqlite3.DatabaseError as exc:
        raise StateError(f"{db} could not be read: {exc}") from exc
    finally:
        conn.close()
        if tmp is not None:
            for p in tmp.iterdir():
                p.unlink()
            tmp.rmdir()
    out["pools"] = [owner["pool_id"]] if owner.get("pool_id") else []
    out["clusters"] = [owner["cluster_id"]] if owner.get("cluster_id") else []
    windows = {int(r["window_idx"]): str(r["status"]) for r in rows}
    ran = [i for i, s in windows.items() if s != "gap"]
    if not ran:
        return out
    first = min(ran)
    out.update(window_seconds=int(size["window_seconds"]), first_window=first,
               last_window=max(windows),
               windows={i: s for i, s in windows.items() if i >= first})
    return out


def backfill_gaps(conn: sqlite3.Connection, current_idx: int,
                  window_seconds: int,
                  coverage_windows: int = COVERAGE_WINDOWS) -> int:
    """Insert explicit 'gap' rows for trailing windows that were never run.

    Lazy: only the trailing coverage_windows are materialized. Older missing
    windows stay absent, because the gate never looks at them.

    INSERT OR IGNORE is what makes this safe to run every time: a window that
    already has data keeps its 'data' row and is never downgraded to a gap.
    """
    inserted = 0
    for i in range(current_idx - coverage_windows + 1, current_idx):
        wid = window_id_for_index(i, window_seconds)
        cur = conn.execute(
            "INSERT OR IGNORE INTO window_coverage"
            " (window_id, window_idx, window_seconds, window_start, window_end,"
            "  status, run_id) VALUES (?,?,?,?,?,'gap',NULL)",
            (wid, i, window_seconds,
             iso(i * window_seconds), iso((i + 1) * window_seconds)))
        inserted += cur.rowcount if cur.rowcount > 0 else 0
    return inserted


def coverage_counts(conn: sqlite3.Connection, window_seconds: int,
                    idx_lo: int, idx_hi: int) -> tuple[int, int]:
    row = conn.execute(
        "SELECT"
        " SUM(CASE WHEN status = 'gap'  THEN 1 ELSE 0 END) AS windows_gap,"
        " SUM(CASE WHEN status = 'data' THEN 1 ELSE 0 END) AS windows_data"
        " FROM window_coverage"
        " WHERE window_seconds = ? AND window_idx BETWEEN ? AND ?",
        (window_seconds, idx_lo, idx_hi)).fetchone()
    gaps = row["windows_gap"] or 0
    data = row["windows_data"] or 0
    return int(data), int(gaps)


def coverage_windows_list(conn: sqlite3.Connection, window_seconds: int,
                          idx_lo: int, idx_hi: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT window_id, window_start, window_end, status, run_id, window_idx"
        " FROM window_coverage"
        " WHERE window_seconds = ? AND window_idx BETWEEN ? AND ?"
        " ORDER BY window_idx", (window_seconds, idx_lo, idx_hi)).fetchall()
    return [{"window_id": r["window_id"], "window_start": r["window_start"],
             "window_end": r["window_end"], "status": r["status"],
             "run_id": r["run_id"]} for r in rows]


def gate_lookup(conn: sqlite3.Connection, pod: str, metric: str,
                group_key: str, window_seconds: int, idx_lo: int, idx_hi: int
                ) -> dict[str, Any]:
    """The gate query (spec 6.5). The lookback is a span of window INDICES,
    passed as two integers. There is no date arithmetic, because dates are not
    the key space."""
    row = conn.execute(
        "SELECT COUNT(*) AS windows_with_data,"
        " COALESCE(SUM(s.is_outlier), 0) AS windows_outlying,"
        " AVG(CASE WHEN s.is_outlier = 1 THEN"
        "     COALESCE(ABS(s.z_robust), ABS(s.abs_deviation)) END) AS mean_magnitude,"
        " COUNT(DISTINCT s.membership_hash) AS membership_changes"
        " FROM scores s"
        " JOIN window_coverage w ON w.window_id = s.window_id"
        " WHERE s.pod = ? AND s.metric = ? AND s.group_key = ?"
        "   AND w.window_seconds = ? AND w.window_idx BETWEEN ? AND ?"
        "   AND w.status = 'data' AND s.skip_reason IS NULL",
        (pod, metric, group_key, window_seconds, idx_lo, idx_hi)).fetchone()
    windows = conn.execute(
        "SELECT w.window_id FROM scores s"
        " JOIN window_coverage w ON w.window_id = s.window_id"
        " WHERE s.pod = ? AND s.metric = ? AND s.group_key = ?"
        "   AND w.window_seconds = ? AND w.window_idx BETWEEN ? AND ?"
        "   AND w.status = 'data' AND s.skip_reason IS NULL"
        " ORDER BY w.window_idx",
        (pod, metric, group_key, window_seconds, idx_lo, idx_hi)).fetchall()
    gap_rows = conn.execute(
        "SELECT window_id FROM window_coverage"
        " WHERE window_seconds = ? AND window_idx BETWEEN ? AND ?"
        "   AND status = 'gap' ORDER BY window_idx",
        (window_seconds, idx_lo, idx_hi)).fetchall()
    # The OLDEST outlying window by window index. Not MIN(window_id): ids are
    # text, and an older id format ('w86400-20770', lower-case w) sorts after
    # 'W24-2026...', so the earliest window lost (tool-problems #6b).
    first = conn.execute(
        "SELECT w.window_id FROM scores s"
        " JOIN window_coverage w ON w.window_id = s.window_id"
        " WHERE s.pod = ? AND s.metric = ? AND s.group_key = ?"
        "   AND w.window_seconds = ? AND w.window_idx BETWEEN ? AND ?"
        "   AND w.status = 'data' AND s.skip_reason IS NULL AND s.is_outlier = 1"
        " ORDER BY w.window_idx LIMIT 1",
        (pod, metric, group_key, window_seconds, idx_lo, idx_hi)).fetchone()
    return {
        "windows_with_data": int(row["windows_with_data"] or 0),
        "windows_outlying": int(row["windows_outlying"] or 0),
        "first_outlier_window": first["window_id"] if first else None,
        "mean_magnitude": row["mean_magnitude"],
        "membership_changes": int(row["membership_changes"] or 0),
        "window_ids": [r["window_id"] for r in windows],
        "gap_window_ids": [r["window_id"] for r in gap_rows],
    }


def self_history(conn: sqlite3.Connection, pod: str, metric: str,
                 group_key: str, window_seconds: int, idx_lo: int, idx_hi: int,
                 min_windows: int = MIN_WINDOWS_TO_JUDGE) -> dict[str, Any]:
    """A pod's own median over the last windows WITH DATA. Gaps are SKIPPED,
    never counted as zero.

    This is the one place a historical baseline is used, and it is deliberately
    narrow: used only when the peer baseline has been flagged untrustworthy.
    """
    rows = conn.execute(
        "SELECT s.value FROM scores s"
        " JOIN window_coverage w ON w.window_id = s.window_id"
        " WHERE s.pod = ? AND s.metric = ? AND s.group_key = ?"
        "   AND w.window_seconds = ? AND w.window_idx BETWEEN ? AND ?"
        "   AND w.status = 'data' AND s.value IS NOT NULL",
        (pod, metric, group_key, window_seconds, idx_lo, idx_hi)).fetchall()
    vals = [float(r["value"]) for r in rows]
    if len(vals) < min_windows:
        return {"baseline": "self_history_thin", "windows_used": len(vals),
                "median": None}
    return {"baseline": "self_7w", "windows_used": len(vals),
            "median": statistics.median(vals)}


def load_suppressions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT pattern, reason FROM suppressions").fetchall()
    return [{"pattern": r["pattern"], "reason": r["reason"]} for r in rows]


def is_suppressed(suppressions: list[dict[str, Any]], pod: Optional[str],
                  metric: str, group_key: str) -> Optional[str]:
    subject = f"{pod or ''}|{metric}|{group_key}"
    for s in suppressions:
        if fnmatch.fnmatchcase(subject, s["pattern"]):
            return s["reason"]
    return None


def prune(conn: sqlite3.Connection, current_idx: int, window_seconds: int,
          detail_windows: int = 35, archive_windows: int = 400,
          max_runs_per_window: int = 20) -> dict[str, int]:
    """Retention in WINDOWS, converted to an index cut-off. No date arithmetic.

    Children first, window_coverage last, so the cascades have their parent rows
    and a partial failure stays readable.
    """
    cut_detail = current_idx - detail_windows
    cut_archive = current_idx - archive_windows
    stats = {}
    cur = conn.execute(
        "DELETE FROM scores WHERE window_id IN"
        " (SELECT window_id FROM window_coverage"
        "   WHERE window_seconds = ? AND window_idx < ?)",
        (window_seconds, cut_detail))
    stats["scores_deleted"] = cur.rowcount
    for table in ("group_stats", "findings"):
        cur = conn.execute(
            f"DELETE FROM {table} WHERE window_id IN"
            " (SELECT window_id FROM window_coverage"
            "   WHERE window_seconds = ? AND window_idx < ?)",
            (window_seconds, cut_archive))
        stats[f"{table}_deleted"] = cur.rowcount

    # `runs` and `window_coverage` are cut at the SAME boundary, and coverage
    # goes first of the two.
    #
    # window_coverage.run_id is ON DELETE SET NULL, and a 'data' row carries
    # CHECK (status = 'gap' OR run_id IS NOT NULL). Deleting a run while its
    # coverage row still exists nulls that column and trips the CHECK -- and it
    # trips at the moment of the runs DELETE, so no amount of ordering within a
    # "children first" rule saves it. The coverage row has to be gone before
    # its run is. Everything that FKs to window_coverage (scores, group_stats,
    # findings) was already deleted above, so nothing is orphaned.
    #
    # The CHECK is the invariant worth keeping: a window with data must always
    # name the run that produced it. Retention never outlives its provenance.
    doomed = [r["window_id"] for r in conn.execute(
        "SELECT window_id FROM window_coverage"
        " WHERE window_seconds = ? AND window_idx < ?",
        (window_seconds, cut_archive)).fetchall()]
    cur = conn.execute(
        "DELETE FROM window_coverage"
        " WHERE window_seconds = ? AND window_idx < ?",
        (window_seconds, cut_archive))
    stats["window_coverage_deleted"] = cur.rowcount
    runs_deleted = 0
    for wid in doomed:
        cur = conn.execute("DELETE FROM runs WHERE window_id = ?", (wid,))
        runs_deleted += cur.rowcount
    stats["runs_deleted"] = runs_deleted
    cur = conn.execute(
        "DELETE FROM suppressions"
        " WHERE expires_at IS NOT NULL AND expires_at < date('now')")
    stats["suppressions_deleted"] = cur.rowcount

    # Cap runs per window: drop oldest 'duplicate' rows first, never a
    # 'claimed' or 'forced' row.
    wids = [r["window_id"] for r in conn.execute(
        "SELECT window_id, COUNT(*) c FROM runs GROUP BY window_id"
        " HAVING c > ?", (max_runs_per_window,)).fetchall()]
    dropped = 0
    for wid in wids:
        keep = max_runs_per_window
        total = conn.execute("SELECT COUNT(*) c FROM runs WHERE window_id = ?",
                            (wid,)).fetchone()["c"]
        excess = total - keep
        if excess <= 0:
            continue
        dupes = conn.execute(
            "SELECT run_id FROM runs WHERE window_id = ?"
            " AND window_outcome = 'duplicate' ORDER BY run_id LIMIT ?",
            (wid, excess)).fetchall()
        for r in dupes:
            conn.execute("DELETE FROM runs WHERE run_id = ?", (r["run_id"],))
            dropped += 1
    stats["runs_capped"] = dropped
    return stats


# ---------------------------------------------------------------------------
# Prometheus response parsing
# ---------------------------------------------------------------------------
def parse_vector(resp: dict[str, Any], label: str = "pod"
                 ) -> dict[str, float]:
    """Extract {label_value: sample} from an instant-vector response.

    A NaN is treated as MISSING, not as 0: a NaN almost always means a division
    whose denominator was 0.
    """
    out: dict[str, float] = {}
    data = (resp or {}).get("data", {})
    for series in data.get("result", []) or []:
        key = series.get("metric", {}).get(label)
        if key is None:
            continue
        try:
            value = float(series["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if math.isnan(value) or math.isinf(value):
            continue   # missing, never 0
        out[key] = value
    return out


def parse_vector_multi(resp: dict[str, Any], labels: tuple[str, ...]
                       ) -> list[tuple[dict[str, str], float]]:
    out: list[tuple[dict[str, str], float]] = []
    for series in ((resp or {}).get("data", {}).get("result", []) or []):
        m = series.get("metric", {})
        keyed = {lab: m.get(lab, "") for lab in labels}
        try:
            value = float(series["value"][1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if math.isnan(value) or math.isinf(value):
            continue
        out.append((keyed, value))
    return out


def parse_scalar(resp: dict[str, Any]) -> Optional[float]:
    results = (resp or {}).get("data", {}).get("result", []) or []
    if not results:
        return None
    try:
        value = float(results[0]["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return value


def is_empty_result(resp: dict[str, Any]) -> bool:
    return not ((resp or {}).get("data", {}).get("result", []) or [])


def derive_role(pod: str, labels: Optional[dict[str, str]] = None,
                role_label: str = core_scope.DEFAULT_ROLE_LABEL) -> str:
    """Role derivation in priority order (spec 4.2).

    Guessing a role is worse than skipping a pod, so anything unmatched is
    'unknown' and never enters a peer group.
    """
    labels = labels or {}
    # CONVENTIONS.md section 3: the role label is llm_d_ai_role unless the
    # pool's cluster.yaml entry says otherwise ($ROLE_LABEL). `role` /
    # `llm_d_role` do not exist and are not read.
    value = (labels.get(role_label) or "").strip().lower()
    if value in ("prefill", "decode"):
        return value
    # Series without the label (DCGM) fall back to the pod name.
    if re.search(r"prefill", pod, re.IGNORECASE):
        return "prefill"
    if re.search(r"decode", pod, re.IGNORECASE):
        return "decode"
    return "unknown"


def classify_data_status(absent_resp: dict[str, Any],
                         liveness_value: Optional[float]) -> str:
    """The absent-vs-zero decision table (spec 5.5).

    absent_over_time alone is NOT sufficient. Some counters are scraped but
    frozen: the MFU family has one series per server and increases by exactly 0 over 7 days
    because --enable-mfu-metrics is unset, so a presence check passes it as
    healthy. The second liveness probe is what catches that.
    """
    absent = parse_scalar(absent_resp)
    if absent is not None and absent >= 1:
        return "absent"
    if liveness_value is None:
        return "unknown"
    if liveness_value > 0:
        return "live"
    return "zero_locked"


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------
GROUPING_LABELS = {
    "role": ("role",),
    "role_node": ("role", "node"),
    "role_gpu_model": ("role", "gpu_model"),
}


def group_key_for(grouping: str, pod_meta: dict[str, Any]) -> str:
    if grouping == "role":
        return f"role={pod_meta['role']}"
    if grouping == "role_node":
        return f"role={pod_meta['role']},node={pod_meta.get('node')}"
    if grouping == "role_gpu_model":
        return f"role={pod_meta['role']},gpu_model={pod_meta.get('gpu_model')}"
    if grouping == "pod_gpus":
        return f"pod={pod_meta['pod']}"
    raise ConfigError(f"unknown grouping {grouping}")


def build_groups(grouping: str, census: dict[str, dict[str, Any]],
                 values: dict[str, float], allowed_roles: list[str]
                 ) -> dict[str, dict[str, float]]:
    """Partition pods into groups. A role-restricted metric may never form a
    group whose role is outside its allowed list — this RAISES, it does not warn
    and continue."""
    groups: dict[str, dict[str, float]] = {}
    for pod, value in values.items():
        meta = census.get(pod)
        if meta is None:
            continue
        role = meta["role"]
        if role == "unknown":
            continue   # never placed in a peer group
        if allowed_roles and role not in allowed_roles:
            raise ConfigError(
                f"metric restricted to roles {allowed_roles} was asked to form a "
                f"group for role {role!r}")
        groups.setdefault(group_key_for(grouping, meta), {})[pod] = value
    return groups


def collapse_duplicate_groups(groups: dict[str, dict[str, float]],
                              role_groups: dict[str, dict[str, float]]
                              ) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Drop a role+gpu_model group whose membership equals its role group.

    One GPU model today, so role+gpu_model is identical to role. Collapse rather
    than report the same finding twice. The grouping stays in the code: the
    moment a second GPU type appears it becomes the most valuable grouping.
    """
    kept: dict[str, dict[str, float]] = {}
    collapsed: list[str] = []
    role_hashes = {membership_hash(v.keys()) for v in role_groups.values()}
    for key, members in groups.items():
        if membership_hash(members.keys()) in role_hashes:
            collapsed.append(key)
        else:
            kept[key] = members
    return kept, collapsed


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
class Analyzer:
    """Phases 0-7. One invocation, one window, then exit."""

    def __init__(self, *, prom: Any, config: dict[str, Any],
                 metrics_doc: dict[str, Any], state_path: Path, scope: Scope,
                 at: Optional[int] = None, invoked_by: Optional[str] = None,
                 force: bool = False, window_seconds: Optional[int] = None,
                 out_dir: Optional[Path] = None,
                 recorder: Optional[ReplyRecorder] = None,
                 cluster: Optional[core_scope.Cluster] = None,
                 traffic_previous: Optional[dict[str, Any]] = None,
                 dry_run: bool = False, run_kind: str = "live",
                 snapshot_id: Optional[str] = None,
                 dry_traffic: Optional[dict[str, Any]] = None) -> None:
        self.prom = prom
        self.recorder = recorder
        self.config = config
        self.doc = metrics_doc
        # The pool this run is for: its names come from cluster.yaml. The
        # scope is rebuilt after the traffic check, with the EPPs the check
        # says to use (none when the pool's EPP rules are stopped).
        self.cluster = cluster if cluster is not None else minimal_cluster(scope)
        self.pool_id = scope.pool_id
        self.scope = scope
        self.role_label = scope.values["ROLE_LABEL"]
        self.traffic_previous = traffic_previous
        self.dry_run = dry_run
        #: A dry run's --traffic-result: the day's check, by the recorder.
        self.dry_traffic = dry_traffic
        try:
            self.run_kind = core_timing.check_run_kind(run_kind)
        except core_timing.TimingError as exc:
            raise ConfigError(str(exc)) from exc
        self.snapshot_id = snapshot_id
        self.traffic: Optional[dict[str, Any]] = None          # this pool's block
        self.traffic_result: Optional[dict[str, Any]] = None   # the whole check
        self.servers: Optional[list[str]] = None
        self.skipped_queries: list[dict[str, Any]] = []
        self.failure_reasons: dict[str, str] = {}
        # From a snapshot: every question that had no saved reply.
        self.not_recorded: list[dict[str, Any]] = []
        self._roles_resp: Optional[dict[str, Any]] = None
        self._roles_asked = False
        self._cluster_queries = frozenset(core_traffic.all_traffic_texts())
        self.state_path = state_path
        self.invoked_by = invoked_by
        self.force = force
        self.out_dir = out_dir
        self.raw_queries: list[dict[str, Any]] = []
        self.query_failures: list[str] = []

        win_cfg = config.get("window", {})
        self.window_seconds = int(window_seconds or win_cfg.get("window_seconds", 86400))
        self.short_window = str(win_cfg.get("short_rate_window", "30m"))
        # PHASE 0 — pin the query timestamp ONCE, then derive the window from it.
        # Never let a later query use "now": a run that starts at 23:59 and
        # finishes at 00:02 must belong to exactly one window.
        self.query_ts = int(at) if at is not None else default_moment()
        self.window_idx = window_index(self.query_ts, self.window_seconds)
        self.window_id = window_id(self.query_ts, self.window_seconds)
        self.window_start = iso(self.window_idx * self.window_seconds)
        self.window_end = iso((self.window_idx + 1) * self.window_seconds)
        self.started_at = now_iso()
        self._t0 = time.monotonic()

        th = config.get("thresholds", {})
        self.z_full = float(th.get("z_full", 3.5))
        self.z_small = float(th.get("z_small", 4.5))
        self.z_watch = float(th.get("z_watch", 2.5))
        self.z_cap = float(th.get("z_cap", 50.0))
        self.min_score_n = int(th.get("min_score_n", 5))
        self.min_full_n = int(th.get("min_full_n", 10))
        self.census_drift_tolerance = int(th.get("census_drift_tolerance", 2))
        self.census_drift_z_bump = float(th.get("census_drift_z_bump", 1.0))
        self.majority_fraction = float(th.get("majority_affected_fraction", 0.5))
        self.group_coverage_min = float(th.get("group_coverage_min", 0.90))
        self.scrape_coverage_min = float(th.get("scrape_coverage_min", 0.98))
        self.mad_vs_epp_factor = float(th.get("mad_vs_epp_std_dev_factor", 3.0))
        self.membership_change_size_pct = float(
            th.get("membership_change_size_pct", 0.20))

        gate = config.get("gate", {})
        self.coverage_windows = int(gate.get("coverage_windows", COVERAGE_WINDOWS))
        self.min_outlying = int(gate.get("min_outlying_windows", MIN_OUTLYING_WINDOWS))
        self.min_windows_to_judge = int(
            gate.get("min_windows_to_judge", MIN_WINDOWS_TO_JUDGE))
        self.precision = int(config.get("emit", {}).get("float_precision", 6))

        self.idx_hi = self.window_idx
        self.idx_lo = self.window_idx - self.coverage_windows + 1

    # -- queries ---------------------------------------------------------
    def q(self, query: str, label: str = "") -> dict[str, Any]:
        resp = self._get(query, label)
        self.raw_queries.append({"label": label, "promql": query,
                                 "at": self.query_ts, "response": resp})
        return resp

    def _get(self, query: str, label: str) -> dict[str, Any]:
        """One query. With a recorder, also writes its reply line."""
        if self.recorder is None:
            return self.prom.prom_get(query, at=self.query_ts)
        pool = core_replies.CLUSTER if query in self._cluster_queries else None
        if hasattr(self.prom, "last_status"):
            self.prom.last_status, self.prom.last_body = None, None
        started = time.monotonic()
        try:
            resp = self.prom.prom_get(query, at=self.query_ts)
        except Exception as exc:
            self.recorder.record(
                label=label, query=query, at=self.query_ts, ok=False,
                http_status=getattr(self.prom, "last_status", None),
                body=getattr(self.prom, "last_body", None),
                error=f"{type(exc).__name__}: {exc}",
                elapsed_s=time.monotonic() - started, pool=pool)
            raise
        self.recorder.record(
            label=label, query=query, at=self.query_ts, ok=True,
            http_status=getattr(self.prom, "last_status", None), body=resp,
            error=None, elapsed_s=time.monotonic() - started, pool=pool)
        return resp

    def q_safe(self, query: str, label: str = "") -> Optional[dict[str, Any]]:
        try:
            return self.q(query, label)
        except ReplyNotRecordedError as exc:
            # Its own result: not a failed reply, not an empty one, not zero.
            self.not_recorded.append({"label": label or query, "query": query,
                                      "reason": str(exc)})
            self.failure_reasons[label or query] = str(exc)
            self.query_failures.append(f"{label or query}: {exc}")
            self.raw_queries.append({"label": label, "promql": query,
                                     "at": self.query_ts, "error": str(exc),
                                     REPLY_NOT_RECORDED: True})
            return None
        except Exception as exc:  # a failed query is a data gap, not a crash
            self.failure_reasons[label or query] = str(exc)
            self.query_failures.append(f"{label or query}: {exc}")
            self.raw_queries.append({"label": label, "promql": query,
                                     "at": self.query_ts,
                                     "error": str(exc)})
            return None

    def render(self, template: str, lookback: Optional[str] = None) -> str:
        return render_promql(template, scope=self.scope,
                             window_seconds=self.window_seconds,
                             short_window=self.short_window, lookback=lookback)

    def evidence_query(self, key: str) -> Optional[str]:
        """An evidence-only question (metrics.yaml evidence_queries). It
        feeds text in findings, never a verdict or a band."""
        entry = (self.doc.get("evidence_queries") or {}).get(key)
        if not entry:
            return None
        lookback = (lookback_in_days(self.window_seconds)
                    if entry.get("lookback") == "days" else None)
        try:
            return self.render(entry["template"], lookback=lookback)
        except QueryNotScoped as exc:
            self.skipped_queries.append({"label": f"evidence.{key}",
                                         "variable": f"${exc.name}", "reason": exc.reason})
            return None

    def scoped(self, template: str, label: str) -> Optional[str]:
        """The query for this pool, or None when it needs a variable that has
        no value in this run (e.g. $EPP_SELECTOR while the EPP rules are
        stopped). Such a question is not sent, and is listed in
        skipped_queries with the reason: its input is missing, not zero."""
        try:
            return self.render(template)
        except QueryNotScoped as exc:
            self.skipped_queries.append({"label": label, "variable": f"${exc.name}",
                                         "reason": exc.reason})
            return None

    def q_scoped(self, template: str, label: str) -> Optional[dict[str, Any]]:
        query = self.scoped(template, label)
        return None if query is None else self.q_safe(query, label)

    def not_recorded_reason(self, label: str) -> Optional[str]:
        """Why a question has no reply because none was saved, or None."""
        for entry in self.not_recorded:
            if entry["label"] == label:
                return entry["reason"]
        return None

    def missing_text(self, label: str) -> str:
        """How a missing input is written in a sentence."""
        why = self.not_recorded_reason(label)
        return f"MISSING ({why})" if why else "MISSING"

    def not_asked(self, label: str) -> Optional[str]:
        """Why a question was not sent in this run, or None if it was."""
        for entry in self.skipped_queries:
            if entry["label"] == label:
                return entry["reason"]
        return None

    @property
    def epp_rules_stopped(self) -> bool:
        return bool(self.traffic and self.traffic.get("epp_rules_stopped"))

    def header(self) -> dict[str, Any]:
        """The core.timing output header, with this pool's traffic block."""
        return core_timing.output_header(
            cluster_id=self.scope.cluster_id, pool_id=self.pool_id,
            moment=self.query_ts, run_kind=self.run_kind, tool=TOOL_NAME,
            versions={"core": CORE_VERSION, "tool": PACKAGE_VERSION},
            traffic=self.traffic, snapshot_id=self.snapshot_id)

    def epp_scope_applied(self) -> Optional[str]:
        try:
            return epp_selector(self.scope)
        except QueryNotScoped:
            return None

    def _scope_for(self, block: Optional[dict[str, Any]]) -> Scope:
        try:
            return core_scope.pool_scope(self.cluster, self.pool_id, traffic=block,
                                         servers=self.servers)
        except core_scope.ScopeError as exc:
            raise ConfigError(str(exc)) from exc

    # -- PHASE 0: which EPPs and servers this pool uses -----------------
    def check_traffic(self) -> dict[str, Any]:
        """The shared traffic check for this pool (core.traffic; A5, A12, C4).

        Three questions over every EPP: traffic per EPP, and which pool each
        EPP reports (and its fallback). Shares are within this pool's own
        EPPs. ok / adapted / mixed: the run uses the EPPs the check names,
        and the output says what changed. unknown / setup_error: the pool's
        EPP rules stop. EPP questions are not sent and their inputs are
        missing, not zero, so no headroom verdict is possible.
        """
        def ask(key: str, label: str, query: str) -> Any:
            resp = self.q_safe(query, label)
            if resp is not None:
                return resp
            if self.not_recorded_reason(label):
                return core_replies.ReplyNotRecorded(core_replies.Question(
                    tool=TOOL_NAME, label=label, query=query, time=iso(self.query_ts)),
                    self.not_recorded_reason(label) or "")
            return core_traffic.Unavailable(
                f"query failed: {self.failure_reasons.get(label, 'no detail')}")

        if self.dry_run:
            # A dry run asks the form of the day its --traffic-result is for
            # (the legacy form without one); a live run, the pods form.
            form = (self.dry_traffic or {}).get("form") or "legacy"
            sources = {key: ask(key, core_traffic.question_label(key, form), query)
                       for key, query in core_traffic.tool_questions(form)}
        else:
            form, sources = core_traffic.recorded_sources(self.prom, self.query_ts, ask=ask)
        carry = None
        if form == "pods" and isinstance(self.prom, SnapshotProm):
            try:
                carry = core_traffic.day_carry(self.prom.folder)
            except ValueError as exc:
                print(f"the day's traffic carry is not used: {exc}", file=sys.stderr)
        result = core_traffic.check_traffic(
            self.cluster, sources["traffic"],
            [sources["epp_pools"], sources["epp_pools_fallback"]],
            previous=self.traffic_previous, form=form, carry=carry,
            endpoints=sources.get("endpoints"))
        self.traffic_result = result
        self.traffic = core_traffic.pool_block(result, self.pool_id)
        if not self.dry_run:
            self.scope = self._scope_for(self.traffic)
        else:
            # A dry run has no replies, so its check always says "unknown".
            # It keeps cluster.yaml's EPPs, so the printed list holds every
            # question a live run sends; with --traffic-result, the pool's
            # block from the day's own check, as the snapshot run uses.
            block = core_traffic.result_block(self.dry_traffic, self.pool_id)
            if block is not None:
                self.scope = self._scope_for(block)
        return self.traffic

    def resolve_servers(self) -> None:
        """A pool that shares its namespace with another pool: its GPU
        questions are tied to its servers by name ($DCGM_SELECTOR needs the
        list, C2). The names come from the pool's own vLLM series, which
        $VLLM_SELECTOR scopes by the pool's server label. One pool in a
        namespace needs nothing: the namespace is enough."""
        if not self.scope.shared_namespace or "DCGM_SELECTOR" not in self.scope.unavailable:
            return
        dq = self.doc["discovery_queries"]
        self._roles_resp = self.q_scoped(dq["roles"], "discovery.roles")
        self._roles_asked = True
        pods = sorted({labels["pod"] for labels, _ in
                       parse_vector_multi(self._roles_resp or {}, ("pod",))
                       if labels.get("pod")})
        if pods:
            self.servers = pods
            self.scope = self._scope_for(self.traffic)

    # -- PHASE 1/2: discovery and trust ---------------------------------
    def discover_census(self) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        dq = self.doc["discovery_queries"]
        resp = self.q_scoped(dq["pods"], "discovery.pods")
        census: dict[str, dict[str, Any]] = {}
        unclassified: list[dict[str, Any]] = []
        if resp is None:
            why = self.not_asked("discovery.pods")
            unrecorded = self.not_recorded_reason("discovery.pods")
            raise PromError(f"pod discovery query not sent: {why}" if why
                            else f"pod discovery: {unrecorded}" if unrecorded
                            else "pod discovery query failed")
        # Discovery is DCGM-based, which has no role label. Join the role label
        # ($ROLE_LABEL) from a vLLM series when available; derive_role falls
        # back to the pod name for any pod the join does not cover.
        rl = self.role_label
        role_labels: dict[str, str] = {}
        if dq.get("roles"):
            rresp = (self._roles_resp if self._roles_asked
                     else self.q_scoped(dq["roles"], "discovery.roles"))
            for labels, _ in parse_vector_multi(rresp or {}, ("pod", rl)):
                if labels.get("pod") and labels.get(rl):
                    role_labels[labels["pod"]] = labels[rl]
        for labels, _ in parse_vector_multi(
                resp, ("pod", "node", "instance", rl)):
            pod = labels.get("pod")
            if not pod:
                continue
            if not labels.get(rl) and pod in role_labels:
                labels[rl] = role_labels[pod]
            role = derive_role(pod, labels, rl)
            census[pod] = {"pod": pod, "role": role,
                           "node": labels.get("node") or None,
                           "gpu_model": None, "gpu_count": 0}
            if role == "unknown":
                unclassified.append({"pod": pod, "labels": {
                    k: v for k, v in labels.items() if v}})

        gresp = self.q_scoped(dq["gpu_model"], "discovery.gpu_model")
        if gresp is not None:
            for labels, count in parse_vector_multi(gresp, ("pod", "modelName")):
                pod = labels.get("pod")
                if pod in census:
                    census[pod]["gpu_model"] = labels.get("modelName") or None
                    # Scoped by exported_namespace: one series per GPU.
                    # Still record the ACTUAL count; never assume one.
                    census[pod]["gpu_count"] = int(count)
        return census, unclassified

    def scrape_coverage(self, census: dict[str, dict[str, Any]]
                        ) -> tuple[dict[str, float], list[dict[str, Any]]]:
        """Gate 2 — per-pod scrape completeness.

        A *scrape* gap is Prometheus missing samples inside a window. A *window*
        gap is this tool not having run for a window at all. They are recorded
        separately and must not be conflated.
        """
        dq = self.doc["discovery_queries"]
        resp = self.q_scoped(dq["scrape_coverage"], "trust.scrape_coverage")
        # The fallback is ALWAYS sent and saved (and recorded with
        # --record-replies), so a replay of a day where up{} came back empty
        # has its reply. It is used only when up{} is empty.
        fb = self.q_scoped(dq["scrape_coverage_fallback"],
                           "trust.scrape_coverage_fallback")
        cov: dict[str, float] = {}
        if resp is not None and not is_empty_result(resp):
            cov = parse_vector(resp, "pod")
        else:
            if fb is not None and not is_empty_result(fb):
                counts = parse_vector(fb, "pod")
                if counts:
                    med = statistics.median(counts.values())
                    if med > 0:
                        cov = {p: min(1.0, safe_div(c, med))
                               for p, c in counts.items()}
        excluded: list[dict[str, Any]] = []
        for pod in census:
            value = cov.get(pod)
            if value is not None and value < self.scrape_coverage_min:
                excluded.append({"pod": pod, "scrape_coverage": rnd(value, self.precision),
                                 "reason": "scrape_coverage_below_threshold"})
        return cov, excluded

    def liveness(self) -> list[dict[str, Any]]:
        gaps: list[dict[str, Any]] = []
        for probe in self.doc.get("liveness_probes", []) or []:
            absent_label = f"liveness.absent.{probe['metric']}"
            absent_resp = self.q_scoped(probe["absent_template"], absent_label)
            live_resp = self.q_scoped(probe["liveness_template"],
                                      f"liveness.increase.{probe['metric']}")
            why = self.not_asked(absent_label)
            if why is not None:
                gaps.append({"metric": probe["metric"], "status": "not_asked",
                             "series_count": None,
                             "likely_cause": f"not asked: {why}",
                             "impact": ("this input was not read in this run. "
                                        "Unknown, not zero."),
                             "confidence": "none"})
                continue
            unrecorded = (self.not_recorded_reason(absent_label) or self.not_recorded_reason(
                f"liveness.increase.{probe['metric']}"))
            if unrecorded:
                gaps.append(self._not_recorded_gap(probe["metric"], unrecorded))
                continue
            live_val = parse_scalar(live_resp) if live_resp else None
            series_count = 0
            if live_resp is not None:
                series_count = len(
                    (live_resp.get("data", {}) or {}).get("result", []) or [])
            status = classify_data_status(absent_resp or {}, live_val)
            if status == "absent":
                series_count = 0
            entry = {"metric": probe["metric"], "status": status,
                     "series_count": probe.get("series_count", series_count),
                     "likely_cause": probe.get("likely_cause"),
                     "impact": probe.get("impact"),
                     "confidence": {"absent": "low", "zero_locked": "high",
                                    "live": "medium", "unknown": "none"}[status]}
            if status == "zero_locked" and probe.get("likely_cause"):
                entry["likely_cause"] = probe["likely_cause"]
            gaps.append(entry)
        for ctx in self.doc.get("context_metrics", []) or []:
            if not (ctx.get("absent_template") and ctx.get("liveness_template")):
                continue
            # Probed for real, like the liveness checks above. Histogram, so the
            # templates query the _count series.
            absent_resp = self.q_scoped(ctx["absent_template"],
                                        f"liveness.absent.{ctx['name']}")
            live_resp = self.q_scoped(ctx["liveness_template"],
                                      f"liveness.increase.{ctx['name']}")
            unrecorded = (self.not_recorded_reason(f"liveness.absent.{ctx['name']}")
                          or self.not_recorded_reason(f"liveness.increase.{ctx['name']}"))
            if unrecorded:
                gaps.append(self._not_recorded_gap(ctx["name"], unrecorded))
                continue
            per_pod = parse_vector(live_resp, "pod") if live_resp else {}
            live_val = max(per_pod.values()) if per_pod else None
            status = classify_data_status(absent_resp or {}, live_val)
            gaps.append({
                "metric": ctx["name"], "status": status,
                "series_count": 0 if status == "absent" else len(per_pod),
                "likely_cause": "--kv-cache-metrics set on prefill only; 1% sampled",
                "impact": ("prefill-only and sampled. Directional context, not "
                           "alertable. Decode absence is expected, not a fault."),
                "confidence": {"absent": "low", "zero_locked": "high",
                               "live": "medium", "unknown": "none"}[status]})
        return gaps

    @staticmethod
    def _not_recorded_gap(metric: str, why: str) -> dict[str, Any]:
        return {"metric": metric, "status": REPLY_NOT_RECORDED, "series_count": None,
                "likely_cause": why,
                "impact": ("no saved reply for this question, so it was not "
                           "answered. Unknown: not zero, not absent, not 'no outliers'."),
                "confidence": "none"}

    def classifier_inputs(self) -> dict[str, Any]:
        cq = self.doc["classifier_queries"]
        out: dict[str, Any] = {}
        resp = self.q_scoped(cq["saturation_effective"],
                             "classifier.saturation_effective")
        out["pool_effective"] = parse_scalar(resp) if resp else None
        by_role = self.q_scoped(cq["saturation_by_role"],
                                "classifier.saturation_by_role")
        out["pool_prefill"] = None
        out["pool_decode"] = None
        if by_role is not None:
            for labels, value in parse_vector_multi(by_role, ("stage",)):
                if labels.get("stage") == "prefill":
                    out["pool_prefill"] = value
                elif labels.get("stage") == "decode":
                    out["pool_decode"] = value
        wc = self.q_scoped(cq["waiting_capacity"], "classifier.waiting_capacity")
        out["waiting_capacity"] = parse_vector(wc, "pod") if wc else {}
        wd = self.q_scoped(cq["waiting_deferred"], "classifier.waiting_deferred")
        out["waiting_deferred"] = parse_vector(wd, "pod") if wd else {}
        pe = self.q_scoped(cq["preemptions"], "classifier.preemptions")
        out["preemptions"] = parse_vector(pe, "pod") if pe else {}
        se = self.q_scoped(cq["stale_endpoints"], "classifier.stale_endpoints")
        # Not asked, failed, no saved reply, no series, or not a number:
        # missing, never 0 (which would read as "telemetry healthy").
        out["stale_endpoints"] = parse_scalar(se) if se is not None else None
        # Evidence only: the share of the window's minutes with ANY request
        # waiting for capacity, whole pool. The band does not read it.
        share_q = self.evidence_query("waiting_capacity_share")
        share = (self.q_safe(share_q, "evidence.waiting_capacity_share")
                 if share_q is not None else None)
        out["waiting_capacity_share"] = parse_scalar(share) if share else None
        sd = self.q_scoped(cq["epp_std_dev"], "crosscheck.epp_std_dev")
        out["epp_std_dev"] = parse_scalar(sd) if sd else None
        av = self.q_scoped(cq["epp_average"], "crosscheck.epp_average")
        out["epp_average"] = parse_scalar(av) if av else None
        return out

    # -- PHASE 3/4: group and score ------------------------------------
    def score_metric(self, metric: dict[str, Any],
                     census: dict[str, dict[str, Any]],
                     cov: dict[str, float],
                     excluded_pods: set[str]) -> dict[str, Any]:
        """Group, score, span-detect, and floor-check one metric."""
        name = metric["name"]
        validate_query(metric, str(metric["promql_template"]))
        rendered = self.scoped(metric["promql_template"], f"metric.{name}")
        resp = None if rendered is None else self.q_safe(rendered, f"metric.{name}")
        out: dict[str, Any] = {"metric": name, "promql": rendered,
                               "groups": [], "candidates": [],
                               "skipped_groups": [], "missing_series": [],
                               "data_status": "live", "scores_rows": []}
        if rendered is None:
            out["data_status"] = "not_asked"
            return out
        if resp is None:
            out["data_status"] = (REPLY_NOT_RECORDED
                                  if self.not_recorded_reason(f"metric.{name}")
                                  else "unknown")
            return out
        if is_empty_result(resp):
            out["data_status"] = "absent"
            return out

        raw_values = parse_vector(resp, "pod")
        # Never impute. A pod with no series is not a pod with value 0: an
        # imputed 0 in a group whose median is 0.14 produces a z of about -20
        # and a fabricated finding.
        values = {p: v for p, v in raw_values.items()
                  if p in census and p not in excluded_pods}
        allowed_roles = list(metric.get("roles") or [])
        eligible = {p for p, m in census.items()
                    if m["role"] in allowed_roles and p not in excluded_pods}
        for pod in sorted(eligible - set(values)):
            out["missing_series"].append({
                "pod": pod, "metric": name,
                "reason": "no_series_for_this_metric"})
        if not values:
            out["data_status"] = "absent"
            return out
        if all(v == 0.0 for v in values.values()):
            # An instant reading at 0 is "zero at this moment", not a dead
            # metric: it says nothing about the rest of the window.
            out["data_status"] = (ZERO_AT_MOMENT if metric.get("reading") == "instant"
                                  else "zero_locked")
            if not metric.get("retain_when_zero_locked"):
                return out

        groupings = list(metric.get("groupings") or [])
        role_groups = build_groups("role", census, values, allowed_roles) \
            if "role" in groupings else {}
        for grouping in groupings:
            if grouping == "pod_gpus":
                continue   # handled separately by score_pod_gpus
            groups = build_groups(grouping, census, values, allowed_roles)
            collapsed: list[str] = []
            if grouping == "role_gpu_model":
                groups, collapsed = collapse_duplicate_groups(groups, role_groups)
                for key in collapsed:
                    out["skipped_groups"].append({
                        "group_key": key, "metric": name,
                        "n": None,
                        "reason": "duplicate_of_role_group_single_gpu_model"})
            for gkey, members in sorted(groups.items()):
                self._score_group(out, metric, gkey, members, census, cov)
        return out

    def _group_coverage_ok(self, metric: dict[str, Any], gkey: str,
                           members: dict[str, float],
                           census: dict[str, dict[str, Any]]) -> Optional[float]:
        """A group missing more than 10% on one metric has a biased median and
        is not scored."""
        role = gkey.split("role=", 1)[-1].split(",", 1)[0] if "role=" in gkey else None
        if role is None:
            return 1.0
        expected = [p for p, m in census.items() if m["role"] == role]
        if "node=" in gkey:
            node = gkey.split("node=", 1)[-1]
            expected = [p for p in expected if str(census[p].get("node")) == node]
        if not expected:
            return 1.0
        return safe_div(len(members), len(expected))

    def _score_group(self, out: dict[str, Any], metric: dict[str, Any],
                     gkey: str, members: dict[str, float],
                     census: dict[str, dict[str, Any]],
                     cov: dict[str, float]) -> None:
        name = metric["name"]
        n = len(members)
        mh = membership_hash(members.keys())
        threshold = self.z_full if n >= self.min_full_n else self.z_small
        # Drift, or a census that cannot be checked (None): the z bar goes up.
        if self.census_drift is not False:
            threshold += self.census_drift_z_bump
        small_group = n < self.min_full_n

        if n <= 2:
            out["skipped_groups"].append({"group_key": gkey, "metric": name,
                                          "n": n, "reason": "group_degenerate"})
            return   # not scored, NOT recorded

        coverage = self._group_coverage_ok(metric, gkey, members, census)
        if coverage is not None and coverage < self.group_coverage_min:
            out["skipped_groups"].append({
                "group_key": gkey, "metric": name, "n": n,
                "reason": "coverage_below_90pct"})
            out["group_coverage_gap"] = {
                "metric": name, "group_key": gkey,
                "coverage": rnd(coverage, self.precision)}
            return

        xs = list(members.values())
        med, mad = mad_of(xs)
        sigma = MAD_TO_SIGMA * mad
        ratio = spread_ratio(xs)
        scored = robust_z(members, float(metric.get("eps_floor", 0.0)))

        if 3 <= n < self.min_score_n:
            # Not scored, but raw values ARE recorded: if a node gains pods next
            # month, the history is already there.
            out["skipped_groups"].append({"group_key": gkey, "metric": name,
                                          "n": n, "reason": "group_too_small"})
            for pod, value in members.items():
                out["scores_rows"].append(self._score_row(
                    pod, census, name, gkey, n, mh, value, med, mad, sigma,
                    None, None, "skipped", 0, 0, False, cov.get(pod),
                    "group_too_small"))
            return

        # Majority-affected detection.
        #
        # When the metric HAS a known-good floor, breaching that floor is the
        # definition of "affected" and the z-score is irrelevant to the count.
        # This ordering matters: with most of the pods affected the group is wide,
        # so sigma is large, so a z-based count sees only the single most
        # extreme pod and reports 5% affected. The majority flag would never
        # set and the median -- which IS the fault -- would silently stay the
        # baseline. That is the exact inversion this package exists to prevent.
        if metric.get("absolute_floor") is not None:
            floor = float(metric["absolute_floor"])
            eps = float(metric.get("eps_floor", 0.0))
            affected_pods = {p for p, v in members.items() if v > floor + eps}
        elif sigma > 0:
            affected_pods = {
                p for p, value in members.items()
                if abs(safe_div(float(value) - med, sigma)) > self.z_watch}
        else:
            affected_pods = set()
        affected = len(affected_pods)
        affected_fraction = safe_div(affected, n)
        majority = affected_fraction > self.majority_fraction

        data_status = out.get("data_status", "live")
        group_stat = {
            "metric": name, "group_key": gkey, "group_n": n,
            "membership_hash": mh,
            "median": rnd(med, self.precision), "mad": rnd(mad, self.precision),
            "sigma_hat": rnd(sigma, self.precision),
            "min_value": rnd(min(xs), self.precision),
            "max_value": rnd(max(xs), self.precision),
            "spread_ratio": rnd(ratio, 1) if ratio is not None else None,
            "affected_fraction": rnd(affected_fraction, 2),
            "majority_affected": majority,
            "data_status": data_status,
            "score_mode": ("absolute_floor"
                           if metric.get("absolute_floor") is not None and majority
                           else scored["mode"].replace("normal", "robust_z")
                           .replace("mad_zero", "mad_zero_absolute")),
            "threshold_used": threshold,
        }
        out["groups"].append(group_stat)

        # A metric with an absolute floor gets ONE group finding: the floor
        # breach below, which also carries the majority mode and the two
        # modes. A separate majority_affected finding for the same metric and
        # group would count the same pods twice (tool-problems #4).
        floor_metric = metric.get("absolute_floor") is not None
        modes = bimodal_split(members) if majority else None
        if majority and not floor_metric:
            # The median IS the fault, so suppress z-based findings from this
            # group+metric and replace them with one group-level statement.
            out["candidates"].append({
                "kind": "group",
                "finding_type": "majority_affected",
                "metric": name, "group_key": gkey, "group_n": n,
                # `pods` names the AFFECTED side only. Listing the whole group
                # here would name the clean pods inside a finding, which is the
                # inverted-detection failure this package is built to avoid --
                # the unaffected pods are reported as the clean mode instead.
                "membership_hash": mh, "pods": sorted(affected_pods),
                "unaffected_pods": sorted(set(members) - affected_pods),
                "value": rnd(sum(xs), self.precision),
                "group_median": rnd(med, self.precision),
                "group_mad": rnd(mad, self.precision),
                "sigma_hat": rnd(sigma, self.precision),
                "z_robust": None, "abs_deviation": None,
                "relative_deviation": None,
                "score_mode": "majority_affected",
                "direction": metric.get("direction", "none"),
                "baseline": "bimodal_group_no_usable_median",
                "affected_fraction": rnd(affected_fraction, 2),
                "majority_affected": True,
                "small_group": small_group,
                "modes": {k: rnd(v, self.precision) if isinstance(v, float) else v
                          for k, v in modes.items()},
                "threshold_used": threshold,
                "note": ("this metric is bimodal across the group; the median is "
                         "not a usable baseline"),
            })

        # Absolute-floor rule. Finds the NIXL pattern regardless of what
        # fraction is affected — including 100%, where peer grouping fails
        # hardest and the floor rule is the only thing that still catches it.
        if metric.get("absolute_floor") is not None:
            floor = float(metric["absolute_floor"])
            eps = float(metric.get("eps_floor", 0.0))
            breach = {p: v for p, v in members.items() if v > floor + eps}
            if breach:
                frac = safe_div(len(breach), n)
                floor_cand: dict[str, Any] = {
                    "kind": "group",
                    "finding_type": "absolute_floor_breach",
                    "metric": name, "group_key": gkey, "group_n": n,
                    "membership_hash": mh, "pods": sorted(breach),
                    "value": rnd(sum(breach.values()), self.precision),
                    "group_median": rnd(med, self.precision),
                    "group_mad": rnd(mad, self.precision),
                    "sigma_hat": rnd(sigma, self.precision),
                    "z_robust": None,
                    "abs_deviation": rnd(sum(breach.values()), self.precision),
                    "relative_deviation": None,
                    "score_mode": "absolute_floor",
                    "direction": metric.get("direction", "higher_is_waste"),
                    "baseline": ("absolute_floor_zero_plus_cross_role"
                                 if metric.get("cross_role_comparable")
                                 else "absolute_floor_zero"),
                    "affected_fraction": rnd(frac, 2),
                    "majority_affected": frac > self.majority_fraction,
                    "peer_comparison_valid": frac <= self.majority_fraction,
                    "small_group": small_group,
                    "group_total": rnd(sum(xs), self.precision),
                    "threshold_used": threshold,
                    "note": ("majority of group affected; peer comparison is not "
                             "the primary signal here"
                             if frac > self.majority_fraction
                             else "minority of group affected"),
                }
                if majority:
                    # The majority mode is part of this finding, not a second one.
                    floor_cand["score_modes"] = ["absolute_floor", "majority_affected"]
                    floor_cand["unaffected_pods"] = sorted(set(members) - set(breach))
                    floor_cand["modes"] = {
                        k: rnd(v, self.precision) if isinstance(v, float) else v
                        for k, v in (modes or {}).items()}
                out["candidates"].append(floor_cand)

        # Pods breaching an absolute floor are outliers in their own right, so
        # they must be RECORDED as outlying. Without this the group-level
        # persistence gate can never accumulate: the floor rule is a real
        # detector, not a cosmetic annotation on a z finding.
        floor_breach_pods: set[str] = set()
        if metric.get("absolute_floor") is not None:
            floor = float(metric["absolute_floor"])
            eps = float(metric.get("eps_floor", 0.0))
            floor_breach_pods = {p for p, v in members.items() if v > floor + eps}

        # Per-pod z / mad_zero scoring.
        higher_is_more_work = bool(metric.get("higher_is_more_work"))
        direction = metric.get("direction", "none")
        for pod, value in members.items():
            entry = scored["scores"].get(pod)
            z = None
            abs_dev = None
            rel_dev = None
            score_mode = "robust_z" if scored["mode"] == "normal" else scored["mode"]
            if entry:
                z = entry.get("z_robust")
                abs_dev = entry.get("abs_deviation")
                rel_dev = entry.get("relative_deviation")
                score_mode = entry.get("score_mode", score_mode)
            elif scored["mode"] in ("mad_zero", "all_zeros"):
                score_mode = "skipped" if scored["mode"] == "all_zeros" else "robust_z"

            # The sign flip is DATA, not code: metrics.yaml says which direction
            # is worse, so positive z always means "worse than peers".
            effective_z = None
            if z is not None:
                effective_z = -z if direction in ("lower_is_worse", "lower_is_idle") else z

            is_outlier = False
            is_watch = False
            if not majority:
                if z is not None:
                    is_outlier = abs(z) >= threshold
                    is_watch = (not is_outlier) and abs(z) >= self.z_watch
                elif score_mode == "mad_zero_absolute" and abs_dev is not None:
                    is_outlier = True

            z_capped = z is not None and abs(z) > self.z_cap
            recorded_outlier = is_outlier or (pod in floor_breach_pods)
            recorded_mode = ("absolute_floor"
                             if pod in floor_breach_pods and not is_outlier
                             else score_mode)
            out["scores_rows"].append(self._score_row(
                pod, census, name, gkey, n, mh, value, med, mad, sigma,
                z, abs_dev, recorded_mode, int(recorded_outlier), int(is_watch),
                majority, cov.get(pod), None))

            if is_outlier and not majority:
                # Below its peers on a work metric. With zero spread (MAD 0)
                # there is no z, so the side comes from value vs median:
                # otherwise a pod BELOW a unanimous group reads as overloaded.
                below = (z < 0) if z is not None else (float(value) < med)
                low_side = higher_is_more_work and below
                out["candidates"].append({
                    "kind": "pod", "pod": pod,
                    "finding_type": ("mad_zero_divergence"
                                     if score_mode == "mad_zero_absolute"
                                     else "peer_outlier"),
                    "metric": name, "group_key": gkey, "group_n": n,
                    "membership_hash": mh,
                    "value": rnd(value, self.precision),
                    "group_median": rnd(med, self.precision),
                    "group_mad": rnd(mad, self.precision),
                    "sigma_hat": rnd(sigma, self.precision),
                    "z_robust": rnd(z, 2) if z is not None else None,
                    "z_capped": z_capped,
                    "abs_deviation": rnd(abs_dev, self.precision),
                    "relative_deviation": rnd(rel_dev, 4) if rel_dev is not None else None,
                    "score_mode": score_mode,
                    "score_modes": [score_mode],
                    "direction": direction,
                    "baseline": "peer_median",
                    "small_group": small_group,
                    "majority_affected": False,
                    "low_side": low_side,
                    "threshold_used": threshold,
                    "effective_z": rnd(effective_z, 2) if effective_z is not None else None,
                })

        # The span detector. Independent, first-class, same gate, same ranking.
        # It does NOT suppress the z score: both are computed and both emitted.
        sd_cfg = metric.get("span_detector") or {}
        span = span_detector(members, sd_cfg)
        group_stat["span_spread_ratio"] = (rnd(span["spread_ratio"], 1)
                                           if span["spread_ratio"] is not None else None)
        if span["fired"] and not majority:
            for pod, info in span["pods"].items():
                entry = scored["scores"].get(pod) or {}
                z = entry.get("z_robust")
                existing = next(
                    (c for c in out["candidates"]
                     if c.get("kind") == "pod" and c.get("pod") == pod
                     and c["metric"] == name and c["group_key"] == gkey), None)
                if existing is not None:
                    # Fires on both: the strongest signal available.
                    if "absolute_span" not in existing["score_modes"]:
                        existing["score_modes"].append("absolute_span")
                    existing["spread_ratio"] = rnd(info["spread_ratio"], 1)
                    existing["absolute_span"] = rnd(info["absolute_span"],
                                                    self.precision)
                    continue
                out["candidates"].append({
                    "kind": "pod", "pod": pod,
                    "finding_type": "span_outlier",
                    "metric": name, "group_key": gkey, "group_n": n,
                    "membership_hash": mh,
                    "value": rnd(info["value"], self.precision),
                    "group_median": rnd(med, self.precision),
                    "group_mad": rnd(mad, self.precision),
                    "sigma_hat": rnd(sigma, self.precision),
                    # z_robust stays in the JSON even when it is below the
                    # threshold. Hiding that z would hide WHY the z detector
                    # did not fire.
                    "z_robust": rnd(z, 2) if z is not None else None,
                    "z_capped": False,
                    "abs_deviation": rnd(entry.get("abs_deviation"), self.precision)
                    if entry.get("abs_deviation") is not None else None,
                    "relative_deviation": rnd(entry.get("relative_deviation"), 4)
                    if entry.get("relative_deviation") is not None else None,
                    "score_mode": "absolute_span",
                    "score_modes": ["absolute_span"],
                    "spread_ratio": rnd(info["spread_ratio"], 1),
                    "absolute_span": rnd(info["absolute_span"], self.precision),
                    "direction": direction,
                    "baseline": "peer_group_span",
                    "small_group": small_group,
                    "majority_affected": False,
                    "low_side": info["edge"] == "low" and higher_is_more_work,
                    "threshold_used": threshold,
                    "z_threshold_fired": (z is not None and abs(z) >= threshold),
                    "note": ("carried by absolute span plus persistence, not by z. "
                             "The robust z is reported unchanged so you can see "
                             "which rule fired."),
                })
                # Record the span outlier so the gate can see it next window.
                already = any(r["pod"] == pod and r["metric"] == name
                              and r["group_key"] == gkey
                              for r in out["scores_rows"])
                if not already:
                    out["scores_rows"].append(self._score_row(
                        pod, census, name, gkey, n, mh, info["value"], med, mad,
                        sigma, z, None, "absolute_span", 1, 0, False,
                        cov.get(pod), None))
                else:
                    for r in out["scores_rows"]:
                        if (r["pod"] == pod and r["metric"] == name
                                and r["group_key"] == gkey):
                            r["is_outlier"] = 1
                            if r["score_mode"] == "robust_z" and not (
                                    z is not None and abs(z) >= threshold):
                                r["score_mode"] = "absolute_span"

    def _score_row(self, pod: str, census: dict[str, dict[str, Any]],
                   metric: str, group_key: str, group_n: int,
                   mh: str, value: Optional[float], med: Optional[float],
                   mad: Optional[float], sigma: Optional[float],
                   z: Optional[float], abs_dev: Optional[float],
                   score_mode: str, is_outlier: int, is_watch: int,
                   majority: bool, scrape_cov: Optional[float],
                   skip_reason: Optional[str]) -> dict[str, Any]:
        meta = census.get(pod, {})
        return {"pod": pod, "role": meta.get("role", "unknown"),
                "node": meta.get("node"), "gpu_model": meta.get("gpu_model"),
                "metric": metric, "group_key": group_key, "group_n": group_n,
                "membership_hash": mh, "value": value, "group_median": med,
                "group_mad": mad, "sigma_hat": sigma, "z_robust": z,
                "abs_deviation": abs_dev, "score_mode": score_mode,
                "is_outlier": is_outlier, "is_watch": is_watch,
                "majority_affected": int(majority),
                "scrape_coverage": scrape_cov, "skip_reason": skip_reason}

    # -- the whole window ----------------------------------------------
    def run(self) -> tuple[dict[str, Any], int]:
        # A what-if run works on an in-memory copy of the state: it reads the
        # real history and changes nothing. Live and snapshot runs persist.
        if self.run_kind != "whatif" and is_new_state_folder(self.state_path):
            init_db(self.state_path)
            print(f"[info] new state for pool {self.scope.pool_id}: set up "
                  f"{self.state_path} (no history yet)", file=sys.stderr)
        conn = (open_scratch_copy(self.state_path) if self.run_kind == "whatif"
                else connect_rw(self.state_path))
        try:
            return self._run_with_conn(conn)
        finally:
            conn.close()

    def _run_with_conn(self, conn: sqlite3.Connection) -> tuple[dict[str, Any], int]:
        claim_state(conn, self.scope.cluster_id, self.scope.pool_id)
        prev_len = conn.execute(
            "SELECT window_seconds, COUNT(*) c FROM window_coverage"
            " WHERE status='data' GROUP BY window_seconds"
            " ORDER BY c DESC LIMIT 1").fetchone()
        window_length_changed = None
        if prev_len and int(prev_len["window_seconds"]) != self.window_seconds:
            window_length_changed = {"from": int(prev_len["window_seconds"]),
                                     "to": self.window_seconds}

        existing = conn.execute(
            "SELECT window_id, status, run_id FROM window_coverage"
            " WHERE window_seconds = ? AND window_idx = ?",
            (self.window_seconds, self.window_idx)).fetchone()
        claimed_before = bool(existing and existing["status"] == "data")

        run_id = conn.execute(
            "INSERT INTO runs (window_id, query_ts, started_at, prom_url,"
            " package_version, invoked_by, window_outcome, status)"
            " VALUES (?,?,?,?,?,?,'claimed','running')",
            (self.window_id, self.query_ts, self.started_at,
             getattr(self.prom, "base_url", "n/a"), PACKAGE_VERSION,
             self.invoked_by)).lastrowid
        conn.commit()

        if claimed_before and self.force:
            # The ONLY way to change a completed window, and it leaves a trail.
            # The existing row may carry an older id format ('w86400-20770').
            # Delete by the id actually stored, then drop the old-format row so
            # the replacement is written under the current id.
            old_wid = existing["window_id"]
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM scores WHERE window_id = ?", (old_wid,))
            conn.execute("DELETE FROM group_stats WHERE window_id = ?", (old_wid,))
            conn.execute("DELETE FROM findings WHERE window_id = ?", (old_wid,))
            if old_wid != self.window_id:
                conn.execute("DELETE FROM window_coverage WHERE window_id = ?",
                             (old_wid,))
            else:
                conn.execute(
                    "UPDATE window_coverage SET run_id = ?, note = ? WHERE window_id = ?",
                    (run_id, f"forced replacement of run {existing['run_id']}",
                     self.window_id))
            conn.execute(
                "UPDATE runs SET window_outcome='forced', notes=? WHERE run_id = ?",
                (f"--force replaced window {self.window_id} previously claimed by "
                 f"run {existing['run_id']}", run_id))
            conn.commit()
            window_outcome = "forced"
            claimed_before = False
            self.coverage_note = (
                f"forced replacement of run {existing['run_id']}")
        elif claimed_before:
            window_outcome = "duplicate"
        else:
            window_outcome = "claimed"

        # Gap backfill belongs to `run`, before scoring. A gap is a real row
        # with a real id, not an inference from a missing row.
        backfill_gaps(conn, self.window_idx, self.window_seconds,
                      self.coverage_windows)
        conn.commit()

        # PHASE 1/2
        self.resolve_servers()
        try:
            census, unclassified = self.discover_census()
        except PromError as exc:
            # Every output carries the pool's traffic block, a failed one too.
            self.check_traffic()
            conn.execute(
                "UPDATE runs SET status='failed', window_outcome='failed',"
                " finished_at=?, notes=? WHERE run_id = ?",
                (now_iso(), str(exc), run_id))
            conn.commit()
            doc = self._failed_doc(run_id, str(exc), window_length_changed)
            return doc, EXIT_PROM_DOWN

        # Which EPPs serve this pool (the shared traffic check). From here
        # on, EPP questions use the EPPs it names, or are not sent at all.
        block = self.check_traffic()
        shadow_epps = sorted(n for n in (block.get("traffic") or {})
                             if n not in block["epps"])

        counts = {"prefill": 0, "decode": 0, "unknown": 0}
        for meta in census.values():
            counts[meta["role"] if meta["role"] in counts else "unknown"] += 1
        # The expected census is the pool's own, from cluster.yaml (Phase 1
        # step 8). A role it does not declare is not known, never 0: the
        # drift is then unknown (None), and the z bar goes up as for a drift.
        expected = self.pool_facts()["pods_expected"] or {}
        missing = [role for role in ("prefill", "decode") if role not in expected]
        self.census_unknown = None
        if missing:
            self.census_drift = None
            self.census_unknown = (
                f"cluster.yaml declares no expected_pods for {', '.join(missing)} in pool "
                f"{self.pool_id}, so the census cannot be checked; the z bar is raised by "
                f"{self.census_drift_z_bump:g} as for a drift")
        else:
            self.census_drift = any(
                abs(counts.get(role, 0) - int(expected[role])) > self.census_drift_tolerance
                for role in ("prefill", "decode"))
        self.group_size_ref = group_size_ref(expected, counts)
        self.peer_scoring = self.peer_scoring_check(counts)

        cov, excluded = self.scrape_coverage(census)
        excluded_pods = {e["pod"] for e in excluded}
        cls = self.classifier_inputs()
        data_gaps = self.liveness()

        # None: the telemetry check was not done. That is missing, never 0
        # ("healthy"): it does not make the run suspect, but it blocks headroom
        # (classify) and stays null in every finding.
        stale = cls["stale_endpoints"]
        telemetry_suspect = stale is not None and stale > 0

        # PHASE 3/4
        all_groups: list[dict[str, Any]] = []
        all_candidates: list[dict[str, Any]] = []
        skipped_groups: list[dict[str, Any]] = []
        score_rows: list[dict[str, Any]] = []
        missing_series: list[dict[str, Any]] = []
        metric_status: dict[str, str] = {}

        for metric in self.doc["metrics"]:
            if metric.get("per_pod") is False:
                continue
            res = self.score_metric(metric, census, cov, excluded_pods)
            metric_status[metric["name"]] = res["data_status"]
            if res["data_status"] == REPLY_NOT_RECORDED:
                data_gaps.append(self._not_recorded_gap(
                    metric["name"], self.not_recorded_reason(f"metric.{metric['name']}") or ""))
            elif res["data_status"] == "not_asked":
                data_gaps.append({
                    "metric": metric["name"], "status": "not_asked",
                    "series_count": None,
                    "likely_cause": f"not asked: {self.not_asked('metric.' + metric['name'])}",
                    "impact": ("metric not usable for scoring in this window; "
                               "this is NOT 'no outliers'"),
                    "confidence": "none"})
            elif res["data_status"] == ZERO_AT_MOMENT:
                data_gaps.append({
                    "metric": metric["name"], "status": ZERO_AT_MOMENT,
                    "series_count": None,
                    "likely_cause": ("every pod read 0 at the one moment asked about. "
                                     "This is an instant reading: it says nothing about "
                                     "the rest of the window (see "
                                     "saturation.waiting_capacity_share)"),
                    "impact": ("not usable for peer scoring in this window; "
                               "this is NOT 'no outliers' and NOT 'no pressure'"),
                    "confidence": "medium"})
            elif res["data_status"] in ("absent", "zero_locked", "unknown"):
                likely = None
                if res["data_status"] == "zero_locked":
                    likely = zero_locked_cause(metric)
                data_gaps.append({
                    "metric": metric["name"], "status": res["data_status"],
                    "series_count": 0 if res["data_status"] == "absent" else None,
                    "likely_cause": likely,
                    "impact": ("metric not usable for scoring in this window; "
                               "this is NOT 'no outliers'"),
                    "confidence": "high" if res["data_status"] == "zero_locked" else "low",
                })
            all_groups.extend(res["groups"])
            all_candidates.extend(res["candidates"])
            skipped_groups.extend(res["skipped_groups"])
            score_rows.extend(res["scores_rows"])
            missing_series.extend(res["missing_series"])

        # Role-restricted metrics produce an explicit skipped_groups row for the
        # role they do not cover, so the report can say so rather than silently
        # finding nothing.
        for ctx in self.doc.get("context_metrics", []) or []:
            for role in ("prefill", "decode"):
                if role not in (ctx.get("roles") or []):
                    skipped_groups.append({
                        "group_key": f"role={role}", "metric": ctx["name"],
                        "n": 0, "reason": "metric_restricted_to_prefill"
                        if ctx.get("roles") == ["prefill"]
                        else "metric_restricted_by_role"})

        # PHASE 5 — persist, then read back the trailing windows.
        if window_outcome in ("claimed", "forced"):
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT OR REPLACE INTO window_coverage (window_id, window_idx,"
                    " window_seconds, window_start, window_end, status, run_id,"
                    " pods_scored, note) VALUES (?,?,?,?,?,'data',?,?,?)",
                    (self.window_id, self.window_idx, self.window_seconds,
                     self.window_start, self.window_end, run_id, len(census),
                     getattr(self, "coverage_note", None)))
                for row in score_rows:
                    conn.execute(
                        "INSERT INTO scores (window_id, run_id, pod, role, node,"
                        " gpu_model, metric, group_key, group_n, membership_hash,"
                        " value, group_median, group_mad, sigma_hat, z_robust,"
                        " abs_deviation, score_mode, is_outlier, is_watch,"
                        " majority_affected, scrape_coverage, skip_reason)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (self.window_id, run_id, row["pod"], row["role"],
                         row["node"], row["gpu_model"], row["metric"],
                         row["group_key"], row["group_n"], row["membership_hash"],
                         row["value"], row["group_median"], row["group_mad"],
                         row["sigma_hat"], row["z_robust"], row["abs_deviation"],
                         row["score_mode"], row["is_outlier"], row["is_watch"],
                         row["majority_affected"], row["scrape_coverage"],
                         row["skip_reason"]))
                for g in all_groups:
                    conn.execute(
                        "INSERT OR REPLACE INTO group_stats (window_id, metric,"
                        " group_key, group_n, membership_hash, median, mad,"
                        " sigma_hat, min_value, max_value, spread_ratio,"
                        " affected_fraction, data_status)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (self.window_id, g["metric"], g["group_key"],
                         g["group_n"], g["membership_hash"], g["median"],
                         g["mad"], g["sigma_hat"], g["min_value"],
                         g["max_value"], g["spread_ratio"],
                         g["affected_fraction"], g["data_status"]))
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                window_outcome = "duplicate"

        windows_with_data, windows_gap = coverage_counts(
            conn, self.window_seconds, self.idx_lo, self.idx_hi)
        windows = coverage_windows_list(conn, self.window_seconds,
                                        self.idx_lo, self.idx_hi)
        mode = warmup_mode(windows_with_data)
        suppressions = load_suppressions(conn)

        # PHASE 6/7 — gate, classify, emit.
        findings: list[dict[str, Any]] = []
        watch: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []

        band_s = band_saturation(cls["pool_effective"])
        # An empty or failed query is MISSING, never 0 (CONVENTIONS.md 5).
        waiting_cap_max = max(cls["waiting_capacity"].values(), default=None)
        waiting_def_max = max(cls["waiting_deferred"].values(), default=None)
        preempt_max = max(cls["preemptions"].values(), default=None)
        band_w = band_waiting(waiting_cap_max)
        band_p = band_preemptions(preempt_max)
        band = combine_bands(band_s, band_w, band_p)

        gauge_outlier_pods = {
            c.get("pod") for c in all_candidates
            if c.get("kind") == "pod" and self._metric_kind(c["metric"]) == "gauge"}

        for cand in all_candidates:
            pod = cand.get("pod")
            reason = is_suppressed(suppressions, pod, cand["metric"],
                                   cand["group_key"])
            if reason:
                continue
            fprint = fingerprint_of(pod, cand["metric"], cand["group_key"],
                                    cand["finding_type"])
            gate = self._gate_for(conn, cand, pod)
            verdict_p = persistence_verdict(
                gate["windows_outlying"], gate["windows_with_data"],
                windows_gap, self.min_windows_to_judge, self.min_outlying)

            # Gate 3 — direction sanity. A counter-derived outlier with no
            # matching gauge-derived outlier is a suspected scrape gap. KV usage
            # is a GAUGE, which is why a scrape gap cannot fake that finding.
            scrape_gap_suspected = False
            if (self._metric_kind(cand["metric"]) in ("counter", "rate")
                    and pod is not None and pod not in gauge_outlier_pods):
                scrape_gap_suspected = True

            low_side = bool(cand.get("low_side"))
            verdict, overrides = classify(
                stale_endpoints=stale, is_outlier=True,
                persistence=verdict_p, band=band,
                scrape_gap_suspected=scrape_gap_suspected,
                pod_preemptions=self._pod_input(cls["preemptions"], cand),
                pod_waiting_capacity=self._pod_input(cls["waiting_capacity"], cand),
                low_side=low_side, finding_type=cand["finding_type"],
                majority_affected=bool(cand.get("majority_affected")))
            if telemetry_suspect:
                verdict = "DATA_SUSPECT"
                if "telemetry_suspect_global" not in overrides:
                    overrides.append("telemetry_suspect_global")
            if self.epp_rules_stopped:
                # The EPP inputs were not read (missing, not zero). The band
                # is UNKNOWN, which already blocks headroom; this says why.
                overrides.append("epp_rules_stopped")
                if verdict == "HEADROOM":
                    verdict = "WATCH"

            confidence = self._confidence(cand, verdict_p, telemetry_suspect,
                                          scrape_gap_suspected)
            magnitude = (abs(cand["z_robust"]) if cand.get("z_robust") is not None
                         else (cand.get("spread_ratio")
                               or cand.get("abs_deviation") or 0.0))
            rscore = rank_score(magnitude, gate["windows_outlying"],
                                gate["windows_with_data"], verdict,
                                cand["group_n"], confidence, self.z_cap,
                                size_ref=self.group_size_ref)

            cov_text = coverage_text(gate["windows_outlying"],
                                     gate["windows_with_data"], windows_gap,
                                     verdict_p)
            section = {"INCIDENT": "incidents", "HEADROOM": "headroom",
                       "WATCH": "watch", "DATA_SUSPECT": "data_trust"}[verdict]

            finding = self._build_finding(
                cand, fprint, verdict, confidence, rscore, gate, verdict_p,
                cov_text, windows_gap, band, cls, stale, overrides,
                scrape_gap_suspected, section, census, cov)

            if verdict_p == "PERSISTENT" and verdict != "WATCH":
                findings.append(finding)
            elif verdict_p == "INSUFFICIENT_COVERAGE":
                blocked.append(finding)
            else:
                watch.append(finding)

            if window_outcome in ("claimed", "forced"):
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO findings (window_id, fingerprint,"
                        " pod, metric, group_key, finding_type, verdict, z_robust,"
                        " windows_outlying_7, windows_with_data_7, windows_gap_7,"
                        " persistence_verdict, coverage_text, first_seen_window,"
                        " rank_score, confidence, reported)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (self.window_id, fprint, pod, cand["metric"],
                         cand["group_key"], cand["finding_type"], verdict,
                         cand.get("z_robust"), gate["windows_outlying"],
                         gate["windows_with_data"],
                         min(windows_gap, 7 - gate["windows_with_data"]),
                         verdict_p, cov_text,
                         gate["first_outlier_window"] or self.window_id,
                         rscore, confidence,
                         int(verdict_p == "PERSISTENT")))
                except sqlite3.IntegrityError:
                    pass
        conn.commit()

        findings.sort(key=lambda f: (-f["rank_score"], f["fingerprint"]))
        watch.sort(key=lambda f: (-f["rank_score"], f["fingerprint"]))
        blocked.sort(key=lambda f: (-f["rank_score"], f["fingerprint"]))

        if window_outcome in ("claimed", "forced"):
            retention = self.config.get("retention", {})
            prune(conn, self.window_idx, self.window_seconds,
                  int(retention.get("detail_windows", 35)),
                  int(retention.get("archive_windows", 400)),
                  int(retention.get("max_runs_per_window", 20)))
            conn.commit()

        status = "ok"
        exit_code = EXIT_OK
        if self.query_failures:
            status = "partial"
            exit_code = EXIT_PARTIAL

        conn.execute(
            "UPDATE runs SET finished_at=?, pods_discovered=?, groups_scored=?,"
            " telemetry_suspect=?, census_drift=?, windows_with_data=?,"
            " window_outcome=?, status=?, notes=COALESCE(notes,'') || ?"
            " WHERE run_id = ?",
            (now_iso(), len(census), len(all_groups), int(telemetry_suspect),
             int(self.census_drift is not False), windows_with_data, window_outcome, status,
             ("; window_length_changed "
              f"{window_length_changed['from']}->{window_length_changed['to']}"
              if window_length_changed else ""), run_id))
        conn.commit()

        doc = self._emit(
            run_id=run_id, window_outcome=window_outcome, status=status,
            mode=mode, windows_with_data=windows_with_data,
            windows_gap=windows_gap, windows=windows,
            window_length_changed=window_length_changed, counts=counts,
            census=census, unclassified=unclassified,
            shadow_epps=shadow_epps, excluded=excluded, data_gaps=data_gaps,
            cls=cls, band=band, band_s=band_s, band_w=band_w, band_p=band_p,
            waiting_cap_max=waiting_cap_max, waiting_def_max=waiting_def_max,
            preempt_max=preempt_max, groups=all_groups, findings=findings,
            watch=watch, blocked=blocked, skipped_groups=skipped_groups,
            missing_series=missing_series, telemetry_suspect=telemetry_suspect)
        return doc, exit_code

    def pool_facts(self) -> dict[str, Any]:
        """The pool's own facts, from cluster.yaml (Phase 1 step 8): the
        model it serves, its GPU model and its expected pods per role. Each is
        None when cluster.yaml does not declare it: never another pool's."""
        pool = self.cluster.pool(self.pool_id)
        return {"model": core_facts.pool_model(self.cluster, self.pool_id),
                "gpu_model": pool.gpu_type,
                "pods_expected": core_facts.expected_pods(self.cluster, self.pool_id)}

    def peer_scoring_check(self, counts: dict[str, int]) -> dict[str, Any]:
        """Can this pool be peer-scored at all (C7)?

        Peer groups are by role, and a group needs at least min_score_n
        servers. A pool too small for that gets no peer finding for that
        role. That must be said, never shown as an empty result: "nothing
        found" would read as "no outliers".
        """
        need = self.min_score_n
        roles = ("prefill", "decode")
        too_small = [{"role": r, "servers": counts.get(r, 0)}
                     for r in roles if 0 < counts.get(r, 0) < need]
        reasons: list[str] = []
        for entry in too_small:
            reasons.append(
                f"role {entry['role']} has {entry['servers']} server(s); peer "
                f"comparison needs at least {need} in a group, so no {entry['role']} "
                "server can be peer-scored. This is not 'no outliers'.")
        with_role = sum(counts.get(r, 0) for r in roles)
        if with_role == 0 and counts.get("unknown", 0):
            reasons.append(
                f"no server has a prefill or decode role ({counts['unknown']} "
                "server(s) without one); peer groups are by role, so nothing can "
                "be peer-scored. This is not 'no outliers'.")
        elif sum(counts.values()) == 0:
            reasons.append("no server of this pool was found, so nothing can be "
                           "peer-scored. This is not 'no outliers'.")
        return {"min_group_n": need,
                "possible": any(counts.get(r, 0) >= need for r in roles),
                "too_small": too_small,
                "servers_without_role": counts.get("unknown", 0),
                "reasons": reasons}

    @staticmethod
    def _pod_input(values: dict[str, float], cand: dict[str, Any]
                   ) -> Optional[float]:
        """Per-pod classifier input. None when missing, never 0.

        For a group-level finding, the max over its member pods (None if any
        member is missing)."""
        pod = cand.get("pod")
        if pod is not None:
            return values.get(pod)
        members = cand.get("pods") or []
        got = [values.get(m) for m in members]
        if not got or any(v is None for v in got):
            return None
        return max(got)

    def _metric_kind(self, metric_name: str) -> str:
        for m in self.doc["metrics"]:
            if m["name"] == metric_name:
                return m.get("kind", "gauge")
        for m in self.doc.get("context_metrics", []) or []:
            if m["name"] == metric_name:
                return "histogram"
        return "gauge"

    def _gate_for(self, conn: sqlite3.Connection, cand: dict[str, Any],
                  pod: Optional[str]) -> dict[str, Any]:
        if pod is not None:
            return gate_lookup(conn, pod, cand["metric"], cand["group_key"],
                               self.window_seconds, self.idx_lo, self.idx_hi)
        # Group-level finding: the gate is the best-covered member.
        best: Optional[dict[str, Any]] = None
        for member in cand.get("pods", []):
            g = gate_lookup(conn, member, cand["metric"], cand["group_key"],
                            self.window_seconds, self.idx_lo, self.idx_hi)
            if best is None or (g["windows_outlying"], g["windows_with_data"]) > \
                    (best["windows_outlying"], best["windows_with_data"]):
                best = g
        return best or {"windows_with_data": 0, "windows_outlying": 0,
                        "first_outlier_window": None, "mean_magnitude": None,
                        "membership_changes": 0, "window_ids": [],
                        "gap_window_ids": []}

    def _confidence(self, cand: dict[str, Any], verdict_p: str,
                    telemetry_suspect: bool, scrape_gap: bool) -> str:
        if telemetry_suspect or scrape_gap:
            return "low"
        if verdict_p == "INSUFFICIENT_COVERAGE":
            return "low"
        if verdict_p == "NOT_PERSISTENT":
            return "medium"
        if cand.get("small_group"):
            return "medium"
        return "high"

    def _build_finding(self, cand, fprint, verdict, confidence, rscore, gate,
                       verdict_p, cov_text, windows_gap, band, cls, stale,
                       overrides, scrape_gap, section, census, cov
                       ) -> dict[str, Any]:
        pod = cand.get("pod")
        meta = census.get(pod or "", {})
        metric_def = next((m for m in self.doc["metrics"]
                           if m["name"] == cand["metric"]), {})
        promql = self.scoped(metric_def.get("promql_template", ""),
                             f"metric.{cand['metric']}") or ""
        finding: dict[str, Any] = {
            "fingerprint": fprint,
            "finding_type": cand["finding_type"],
            "verdict": verdict,
            "confidence": confidence,
            "rank_score": rscore,
            "role": meta.get("role") or self._role_of_group(cand["group_key"]),
            "node": meta.get("node"),
            "gpu_model": meta.get("gpu_model") or self.pool_facts()["gpu_model"],
            "metric": cand["metric"],
            "promql": promql,
            "group_key": cand["group_key"],
            "group_n": cand["group_n"],
            "membership_hash": cand["membership_hash"],
            "group_unstable": gate["membership_changes"] > 1,
            "value": cand.get("value"),
            "group_median": cand.get("group_median"),
            "group_mad": cand.get("group_mad"),
            "sigma_hat": cand.get("sigma_hat"),
            "z_robust": cand.get("z_robust"),
            "z_capped": bool(cand.get("z_capped")),
            "abs_deviation": cand.get("abs_deviation"),
            "relative_deviation": cand.get("relative_deviation"),
            "score_mode": cand["score_mode"],
            "score_modes": cand.get("score_modes", [cand["score_mode"]]),
            "direction": cand.get("direction"),
            "baseline": cand.get("baseline"),
            "persistence": {
                "verdict": verdict_p,
                "windows_outlying": gate["windows_outlying"],
                "windows_with_data": gate["windows_with_data"],
                "windows_gap": windows_gap,
                "first_seen_window": gate["first_outlier_window"] or self.window_id,
                "window_ids": gate["window_ids"],
                "gap_window_ids": gate["gap_window_ids"],
                "coverage_text": cov_text,
                "gate_passed": verdict_p == "PERSISTENT",
            },
            "classifier": {
                "saturation_band": band,
                "pod_waiting_capacity": self._pod_input(cls["waiting_capacity"], cand),
                "pod_preemptions_window": self._pod_input(cls["preemptions"], cand),
                "stale_endpoints": rnd(stale, self.precision),
                "overrides_applied": sorted(set(overrides)),
            },
            "flags": {
                "small_group": bool(cand.get("small_group")),
                "majority_affected": bool(cand.get("majority_affected")),
                "scrape_gap_suspected": scrape_gap,
                "sampled_metric": bool(metric_def.get("sampled")),
                "alertable": bool(metric_def.get("alertable", True)),
            },
            "evidence": self._evidence(cand, cls, cov, pod, promql),
            "report_section": section,
        }
        if pod is not None:
            finding["pod"] = pod
        else:
            finding["pods"] = cand.get("pods", [])
        for extra in ("spread_ratio", "absolute_span", "affected_fraction",
                      "group_total", "modes", "peer_comparison_valid",
                      "z_threshold_fired", "note", "effective_z",
                      "threshold_used", "unaffected_pods"):
            if extra in cand:
                finding[extra] = cand[extra]
        return finding

    @staticmethod
    def _role_of_group(group_key: str) -> Optional[str]:
        if "role=" in group_key:
            return group_key.split("role=", 1)[1].split(",", 1)[0]
        return None

    def _evidence(self, cand: dict[str, Any], cls: dict[str, Any],
                  cov: dict[str, float], pod: Optional[str], promql: str
                  ) -> list[dict[str, Any]]:
        ev: list[dict[str, Any]] = []
        if pod:
            ev.append({
                "description": f"pod value vs {cand['group_key']} peer median",
                "promql": promql,
                "observed": (f"{pod} = {cand.get('value')}; peer median = "
                             f"{cand.get('group_median')}; robust z = "
                             f"{cand.get('z_robust')}")})
        else:
            ev.append({
                "description": f"group-level breach on {cand['metric']}",
                "promql": promql,
                "observed": (f"{len(cand.get('pods', []))} of {cand['group_n']} "
                             f"pods affected; group median = "
                             f"{cand.get('group_median')}")})
        if cand.get("score_mode") == "absolute_span":
            ev.append({
                "description": "carried by absolute span, not by the z threshold",
                "promql": promql,
                "observed": (
                    f"spread_ratio = {cand.get('spread_ratio')}x; robust z = "
                    f"{cand.get('z_robust')}, which is BELOW the "
                    f"{cand.get('threshold_used')} threshold. That is correct "
                    "arithmetic on a genuinely wide group, not an error: a wide "
                    "group has a large MAD, so a pod at the floor can have a "
                    "small z. The finding rests on the span plus persistence.")})
        share = cls.get("waiting_capacity_share")
        ev.append({
            "description": ("capacity waiting, whole pool: share of the window's "
                            "minutes with any request waiting for capacity"),
            "promql": self.evidence_query("waiting_capacity_share"),
            "observed": (f"{rnd(share * 100, 2)}% of minutes (over 1% is sustained "
                         "pressure)" if share is not None
                         else self.missing_text("evidence.waiting_capacity_share"))})
        ev.append({
            "description": ("capacity waiting, busiest single pod (the level held for "
                            "the busiest 1% of the window)"),
            "promql": self.render(
                self.doc["classifier_queries"]["waiting_capacity"]),
            "observed": (f"capacity max = {max(cls['waiting_capacity'].values(), default=self.missing_text('classifier.waiting_capacity'))}; "
                         f"deferred max = {max(cls['waiting_deferred'].values(), default=self.missing_text('classifier.waiting_deferred'))} "
                         "(deferred is flow-control POLICY, enableEviction=false, "
                         "not capacity pressure)")})
        ev.append({
            "description": "preemptions",
            "promql": self.render(self.doc["classifier_queries"]["preemptions"]),
            "observed": f"max over pods = {max(cls['preemptions'].values(), default=self.missing_text('classifier.preemptions'))}"})
        if cand.get("majority_affected") or cand["finding_type"] == "absolute_floor_breach":
            ev.append({
                "description": "peer baseline is not usable here",
                "promql": None,
                "observed": (
                    f"{cand.get('affected_fraction')} of the group is affected, so "
                    f"the peer median is {cand.get('group_median')} rather than 0. "
                    "Naive z-scoring would flag the CLEAN pods instead. Scored "
                    "against an absolute floor of 0 and confirmed against the "
                    "other role.")})
            if cand["metric"].startswith("vllm:nixl"):
                ev.append({
                    "description": "config says this should be impossible",
                    "promql": None,
                    "observed": (
                        "engine_ttl: -1 (infinite). An infinite TTL should make KV "
                        "expiry unreachable, yet the counter increases. Config and "
                        "telemetry disagree. Do not 'fix' this by raising a TTL "
                        "that is already infinite.")})
                ev.append({
                    "description": "no matching log lines",
                    "promql": None,
                    "observed": (
                        "zero log lines correspond to these events; counter-only "
                        "visibility. Log confirmation is not possible for this "
                        "account (pods/exec Forbidden cluster-wide).")})
                cross = self._cross_role_evidence(cand)
                if cross:
                    ev.append(cross)
        if pod and self._metric_kind(cand["metric"]) == "gauge":
            ev.append({
                "description": "gauge-based, so not a scrape gap",
                "promql": self.render(
                    self.doc["discovery_queries"]["scrape_coverage"]),
                "observed": (
                    f"scrape coverage {rnd(cov.get(pod, 1.0), 4)}; this metric is a "
                    "gauge and a gauge recovers to its true value the moment "
                    "scraping resumes, so a scrape gap cannot produce this "
                    "reading")})
        # The EPP's KV-cache spread is evidence about KV cache use only. On a
        # NIXL or GPU finding it is unrelated, and it could tie unrelated
        # findings together (tool-problems #8).
        if cls.get("epp_std_dev") is not None and cand["metric"] == KV_CACHE_METRIC:
            ev.append({
                "description": "EPP agrees the fleet is uneven",
                "promql": self.render(
                    self.doc["classifier_queries"]["epp_std_dev"]),
                "observed": (f"std_dev = {cls['epp_std_dev']} against average = "
                             f"{cls['epp_average']}")})
        return ev

    def _cross_role_evidence(self, cand: dict[str, Any]) -> Optional[dict[str, Any]]:
        metric_def = next((m for m in self.doc["metrics"]
                           if m["name"] == cand["metric"]), {})
        if not metric_def.get("cross_role_comparable"):
            return None
        this_role = self._role_of_group(cand["group_key"])
        other = "decode" if this_role == "prefill" else "prefill"
        return {
            "description": f"cross-role reference: {other} is the control",
            "promql": self.render(metric_def.get("promql_template", "")),
            "observed": (f"the {other} role is compared for the same metric; this "
                         f"pattern is {this_role}-only when the {other} median and "
                         "maximum are both 0")}

    def _failed_doc(self, run_id: int, error: str,
                    window_length_changed: Optional[dict[str, int]]
                    ) -> dict[str, Any]:
        return {
            "header": self.header(),
            "schema_version": SCHEMA_VERSION,
            "run": {
                "run_id": run_id, "window_id": self.window_id,
                "window_start": self.window_start, "window_end": self.window_end,
                "window_seconds": self.window_seconds, "query_ts": self.query_ts,
                "window_outcome": "failed", "started_at": self.started_at,
                "finished_at": now_iso(),
                "duration_seconds": rnd(time.monotonic() - self._t0, 1),
                "package_version": PACKAGE_VERSION,
                "prom_url": getattr(self.prom, "base_url", "n/a"),
                "invoked_by": self.invoked_by, "status": "failed",
                "mode": "WARMUP_W1", "windows_with_data": 0, "windows_gap": 0,
                "window_length_changed": window_length_changed,
                "error": error,
            },
            "coverage": {"lookback_windows": self.coverage_windows,
                         "windows": [], "coverage_text": "run failed"},
            "cluster": {},
            "trust": {"data_gaps": [], "replies_not_recorded": self.not_recorded},
            "saturation": {},
            "groups": [], "findings": [], "watch_candidates": [],
            "coverage_blocked_candidates": [], "skipped_groups": [],
            "unclassified_pods": [], "cross_checks": {},
        }

    def _emit(self, **kw: Any) -> dict[str, Any]:
        cls = kw["cls"]
        ours = None
        epp_sd = cls.get("epp_std_dev")
        agree_entry = None
        for g in kw["groups"]:
            if g["metric"] == "vllm:kv_cache_usage_perc" and g["group_key"] == "role=prefill":
                ours = g["sigma_hat"]
                break
        if ours is not None and epp_sd:
            try:
                ratio = safe_div(max(ours, epp_sd), min(ours, epp_sd))
                agrees = ratio <= self.mad_vs_epp_factor
            except DivisionByZeroError:
                agrees = False
            agree_entry = {
                "metric": "vllm:kv_cache_usage_perc",
                "group_key": "role=prefill",
                "our_sigma_hat": ours,
                "epp_std_dev": rnd(epp_sd, self.precision),
                "agrees": agrees,
                "note": ("the EPP computes std_dev across the whole pool "
                         "including decode, and std_dev is inflated by the same "
                         "outliers MAD ignores, so `agrees` uses a tolerance band "
                         "(within a factor of 3), not equality")}

        facts = self.pool_facts()
        wd = kw["windows_with_data"]
        gaps = kw["windows_gap"]
        doc = {
            # The shared output header (core.timing): cluster, pool, the one
            # moment, run kind, versions, and this pool's traffic block.
            "header": self.header(),
            "schema_version": SCHEMA_VERSION,
            "run": {
                "run_id": kw["run_id"], "window_id": self.window_id,
                "window_start": self.window_start, "window_end": self.window_end,
                "window_seconds": self.window_seconds, "query_ts": self.query_ts,
                "window_outcome": kw["window_outcome"],
                "started_at": self.started_at, "finished_at": now_iso(),
                "duration_seconds": rnd(time.monotonic() - self._t0, 1),
                "package_version": PACKAGE_VERSION,
                "prom_url": getattr(self.prom, "base_url", "n/a"),
                "invoked_by": self.invoked_by, "status": kw["status"],
                "mode": kw["mode"], "windows_with_data": wd,
                "windows_gap": gaps,
                "window_length_changed": kw["window_length_changed"],
            },
            "coverage": {
                "lookback_windows": self.coverage_windows,
                "windows": kw["windows"],
                "coverage_text": (f"{wd} of last {self.coverage_windows} windows "
                                  f"have data, {gaps} gaps"),
            },
            "cluster": {
                "namespace": self.scope.namespace,
                "model": facts["model"],
                "gpu_model": facts["gpu_model"],
                "pods_expected": facts["pods_expected"],
                "pods_discovered": kw["counts"],
                "census_drift": self.census_drift,
                **({"census_unknown": self.census_unknown} if self.census_unknown else {}),
            },
            "trust": {
                "telemetry_suspect": kw["telemetry_suspect"],
                "stale_endpoints": rnd(cls["stale_endpoints"], self.precision),
                "epp_scope_applied": self.epp_scope_applied(),
                "epp_rules_stopped": self.epp_rules_stopped,
                "shadow_epps_seen": kw["shadow_epps"],
                "skipped_queries": self.skipped_queries,
                # From a snapshot: questions with no saved reply. Each one is
                # missing, never 0 or empty. The run is partial (exit 6).
                "replies_not_recorded": self.not_recorded,
                "pods_excluded_scrape": kw["excluded"],
                "data_gaps": kw["data_gaps"],
                "missing_series": kw["missing_series"],
            },
            "saturation": {
                "pool_effective": rnd(cls["pool_effective"], self.precision),
                "pool_prefill": rnd(cls["pool_prefill"], self.precision),
                "pool_decode": rnd(cls["pool_decode"], self.precision),
                "waiting_capacity_max": rnd(kw["waiting_cap_max"], self.precision),
                "waiting_deferred_max": rnd(kw["waiting_def_max"], self.precision),
                # Evidence only, never a band input: share of the window's
                # minutes with any request waiting for capacity, whole pool.
                "waiting_capacity_share": rnd(cls.get("waiting_capacity_share"),
                                              self.precision),
                "preemptions_window_max": rnd(kw["preempt_max"], self.precision),
                "band": kw["band"],
                "band_inputs": {"S": kw["band_s"], "W": kw["band_w"],
                                "P": kw["band_p"]},
                "inputs_not_asked": {
                    k: why for k, why in (
                        ("S", self.not_asked("classifier.saturation_effective")),
                        ("W", self.not_asked("classifier.waiting_capacity")),
                        ("P", self.not_asked("classifier.preemptions")))
                    if why is not None},
                "inputs_not_recorded": {
                    k: why for k, why in (
                        ("S", self.not_recorded_reason("classifier.saturation_effective")),
                        ("W", self.not_recorded_reason("classifier.waiting_capacity")),
                        ("P", self.not_recorded_reason("classifier.preemptions")))
                    if why is not None},
                "deferred_note": ("deferred is flow-control POLICY "
                                  "(enableEviction: false), not capacity "
                                  "pressure. It never pushes a verdict toward "
                                  "INCIDENT."),
            },
            # Whether the pool is big enough to peer-score at all (C7).
            "peer_scoring": self.peer_scoring,
            "groups": sorted(kw["groups"],
                             key=lambda g: (g["metric"], g["group_key"])),
            "findings": kw["findings"],
            "watch_candidates": kw["watch"],
            "coverage_blocked_candidates": kw["blocked"],
            "skipped_groups": sorted(
                kw["skipped_groups"],
                key=lambda s: (s["metric"], s["group_key"], s["reason"])),
            "unclassified_pods": sorted(kw["unclassified"],
                                        key=lambda u: u["pod"]),
            "cross_checks": {
                "epp_std_dev_kv_cache_utilization": rnd(epp_sd, self.precision),
                "epp_average_kv_cache_utilization": rnd(cls.get("epp_average"),
                                                        self.precision),
                "computed_mad_vs_epp_std_dev": agree_entry,
            },
            "blind_spots": [
                "Cluster-wide degradation: if all pods move together the median "
                "moves with them and every z reads ~0. Group medians are recorded "
                "so a separate layer can trend them.",
                "Groups under 5 peers are not scored.",
                "Windows with no run are GAPS: unknown, never 'fine'.",
                "Anything needing logs, exec, or a write is not permitted.",
                "Scheduling: not this package's job. The calling agent decides "
                "when to invoke it.",
            ],
        }
        return doc


# ---------------------------------------------------------------------------
# status (spec 9.4). Shares NO code path with scoring and writes nothing.
# ---------------------------------------------------------------------------
def build_status(state_path: Path, config: dict[str, Any],
                 prom: Any = None, no_prom_check: bool = False,
                 at: Optional[int] = None,
                 env: Optional[dict[str, str]] = None, *, scope: Scope,
                 prom_config_error: Optional[str] = None
                 ) -> tuple[dict[str, Any], int]:
    """Report readiness facts and return. That is all.

    `prom_config_error`: the Prometheus settings were refused before any
    probe (no PROM_URL, http:// to a remote host, a missing token file).
    That is reported as "not reachable", never as "not checked".

    It never collects the 12 metrics, never scores anything, never writes a row,
    never materializes gap rows, and never triggers a run as a side effect.
    The state file is opened read-only, so a write attempt raises rather than
    succeeding.
    """
    win_cfg = config.get("window", {})
    window_seconds = int(win_cfg.get("window_seconds", 86400))
    gate = config.get("gate", {})
    lookback = int(gate.get("coverage_windows", COVERAGE_WINDOWS))
    query_ts = int(at) if at is not None else default_moment()
    idx = window_index(query_ts, window_seconds)
    wid = window_id(query_ts, window_seconds)
    probe_query = status_probe_query(scope)

    base: dict[str, Any] = {
        # status runs no traffic check (one HTTP call at most): traffic null.
        "header": core_timing.output_header(
            cluster_id=scope.cluster_id, pool_id=scope.pool_id, moment=query_ts,
            run_kind="live", tool=TOOL_NAME,
            versions={"core": CORE_VERSION, "tool": PACKAGE_VERSION}),
        "schema_version": STATUS_SCHEMA_VERSION,
        "generated_at": now_iso(),
        "package_version": PACKAGE_VERSION,
        # Hardcoded literals, not computed. A test and a suspicious operator can
        # assert on them without reading the source.
        "ran_collection": False,
        "wrote_rows": False,
        "advisory": True,
        "advisory_note": ADVISORY_NOTE,
    }

    try:
        assert_readonly_env(env)
    except RefusedError as exc:
        base["error"] = str(exc)
        base["recommend"] = "blocked"
        base["reason"] = "Blocked by the read-only safety check."
        return base, STATUS_EXIT_BLOCKED

    if not state_path.exists():
        base["error"] = f"state file missing or unreadable: {state_path}"
        base["recommend"] = "blocked"
        base["reason"] = "State file is missing. Run init-state."
        return base, STATUS_EXIT_STATUS_FAILED

    try:
        conn = connect_ro(state_path)
    except sqlite3.Error as exc:
        base["error"] = f"cannot open state file read-only: {exc}"
        base["recommend"] = "blocked"
        base["reason"] = "State file could not be opened."
        return base, STATUS_EXIT_STATUS_FAILED

    try:
        schema_row = conn.execute(
            "SELECT value FROM schema_meta WHERE key='version'").fetchone()
        owner = state_owner(conn)
        idx_lo, idx_hi = idx - lookback + 1, idx
        rows = conn.execute(
            "SELECT window_idx, window_id, status, run_id FROM window_coverage"
            " WHERE window_seconds = ? AND window_idx BETWEEN ? AND ?"
            " ORDER BY window_idx", (window_seconds, idx_lo, idx_hi)).fetchall()
        present = {int(r["window_idx"]): r for r in rows}
        windows: list[dict[str, Any]] = []
        with_data = 0
        gap_count = 0
        # Counted IN MEMORY. status must not materialize gap rows; gap backfill
        # belongs to `run`.
        for i in range(idx_lo, idx_hi + 1):
            row = present.get(i)
            status_val = row["status"] if row else "gap"
            if status_val == "data":
                with_data += 1
            else:
                gap_count += 1
            windows.append({"window_id": row["window_id"] if row
                            else window_id_for_index(i, window_seconds),
                            "status": status_val})
        current = present.get(idx)
        current_has_data = bool(current and current["status"] == "data")

        near = conn.execute(
            "SELECT s.pod, s.metric, s.group_key,"
            " SUM(s.is_outlier) AS windows_outlying,"
            " COUNT(*) AS windows_with_data"
            " FROM scores s JOIN window_coverage w ON w.window_id = s.window_id"
            " WHERE w.window_seconds = ? AND w.window_idx BETWEEN ? AND ?"
            "   AND w.status='data' AND s.skip_reason IS NULL"
            " GROUP BY s.pod, s.metric, s.group_key"
            " HAVING windows_outlying = 2"
            " ORDER BY s.pod, s.metric, s.group_key",
            (window_seconds, idx_lo, idx_hi)).fetchall()
        near_entries = [{"pod": r["pod"], "metric": r["metric"],
                         "group_key": r["group_key"],
                         "windows_outlying": int(r["windows_outlying"]),
                         "windows_with_data": int(r["windows_with_data"])}
                        for r in near]
    except sqlite3.Error as exc:
        conn.close()
        base["error"] = f"state file unreadable: {exc}"
        base["recommend"] = "blocked"
        base["reason"] = "State file could not be read."
        return base, STATUS_EXIT_STATUS_FAILED
    finally:
        try:
            conn.close()
        except Exception:  # pragma: no cover
            pass

    prom_block: dict[str, Any] = {
        "reachable": None, "check": probe_query,
        "latency_ms": None, "newest_sample_age_s": None, "error": None}
    if not no_prom_check and prom_config_error:
        prom_block["reachable"] = False
        prom_block["error"] = f"Prometheus settings refused: {prom_config_error}"
    elif not no_prom_check and prom is not None:
        started = time.monotonic()
        try:
            # At most ONE HTTP call, and it is the up{} probe. None of the 12
            # metric queries runs here.
            resp = prom.prom_get(probe_query)
            prom_block["reachable"] = True
            prom_block["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
            newest = None
            for series in ((resp or {}).get("data", {}).get("result", []) or []):
                try:
                    ts = float(series["value"][0])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue
                newest = ts if newest is None else max(newest, ts)
            if newest is not None:
                prom_block["newest_sample_age_s"] = round(
                    max(0.0, query_ts - newest), 2)
        except Exception as exc:
            prom_block["reachable"] = False
            prom_block["error"] = str(exc)

    writable = os.access(str(state_path), os.W_OK) and os.access(
        str(state_path.parent), os.W_OK)
    foreign = owner_problem(owner, scope.cluster_id, scope.pool_id)

    doc = dict(base)
    doc.update({
        "window": {
            "window_seconds": window_seconds,
            "current_window_id": wid,
            "current_window_start": iso(idx * window_seconds),
            "current_window_end": iso((idx + 1) * window_seconds),
            "current_has_data": current_has_data,
            "current_run_id": int(current["run_id"]) if current and current["run_id"]
            else None,
        },
        "coverage": {
            "lookback_windows": lookback,
            "windows_with_data": with_data,
            "windows_gap": gap_count,
            "windows": windows,
            "coverage_text": (f"{with_data} of last {lookback} windows have data, "
                              f"{gap_count} gaps"),
        },
        "warmup": {"mode": warmup_mode(with_data),
                   "in_warmup": warmup_mode(with_data) != "STEADY"},
        "near_threshold": {"count": len(near_entries), "entries": near_entries},
        "prometheus": prom_block,
        "state": {
            "db_path": str(state_path),
            "db_size_bytes": state_path.stat().st_size,
            "schema_version": int(schema_row["value"]) if schema_row else 0,
            "writable": writable,
            "cluster_id": owner["cluster_id"],
            "pool_id": owner["pool_id"],
        },
    })

    if prom_block["reachable"] is False:
        doc["recommend"] = "blocked"
        doc["reason"] = f"Prometheus unreachable: {prom_block['error']}"
        return doc, STATUS_EXIT_PROM_DOWN
    if not writable:
        doc["recommend"] = "blocked"
        doc["reason"] = "State file is not writable, so a run could not persist."
        return doc, STATUS_EXIT_STATUS_FAILED
    if foreign:
        doc["recommend"] = "blocked"
        doc["reason"] = f"State file is another pool's: {foreign}"
        return doc, STATUS_EXIT_STATUS_FAILED
    if current_has_data:
        doc["recommend"] = "no_new_data"
        doc["reason"] = (
            f"Current window {wid} already has data from run "
            f"{doc['window']['current_run_id']}. A run now would not add an "
            "observation window.")
        return doc, STATUS_EXIT_NO_NEW_DATA
    doc["recommend"] = "run"
    doc["reason"] = (f"Current window {wid} has no data; {with_data} of the last "
                     f"{lookback} windows have data.")
    return doc, STATUS_EXIT_RUN


# ---------------------------------------------------------------------------
# Report scaffold
# ---------------------------------------------------------------------------
def _pct(value: Optional[float]) -> str:
    return "MISSING" if value is None else f"{value * 100:.2f}%"


def _stale_text(value: Optional[float]) -> str:
    """The stale-endpoints check as a report reads it. None is missing."""
    if value is None:
        return "MISSING (not checked, so no headroom is claimed)"
    return str(value)


def render_report(doc: dict[str, Any]) -> str:
    """A deterministic prose scaffold built only from numbers already in the JSON.

    Every number here was computed in Python. Nothing is re-derived.
    """
    run = doc["run"]
    cov = doc["coverage"]
    lines: list[str] = []
    lines.append(f"# Peer-Group Report — window {run['window_id']} "
                 f"({run['window_start']} to {run['window_end']})")
    lines.append("")
    if run.get("status") == "failed":
        lines.append(f"**RUN FAILED.** {run.get('error', '')}")
        return "\n".join(lines) + "\n"
    if doc["trust"].get("telemetry_suspect"):
        lines.append("> **TELEMETRY SUSPECT.** `stale_endpoints` is non-zero, so "
                     "the scraper was unhealthy in this window. Every finding is "
                     "DATA_SUSPECT and no headroom is claimed.")
        lines.append("")
    unrecorded = doc["trust"].get("replies_not_recorded") or []
    if unrecorded:
        lines.append(
            f"> **REPLIES NOT RECORDED.** {len(unrecorded)} question(s) had no saved "
            "reply in the snapshot, so they were not answered: "
            + ", ".join(f"`{u['label']}`" for u in unrecorded) + ". Their inputs "
            "are missing, not zero and not empty. The run is partial.")
        lines.append("")
    tr = (doc.get("header") or {}).get("traffic") or {}
    if tr.get("epp_rules_stopped"):
        lines.append(
            f"> **EPP RULES STOPPED** for pool {tr.get('pool_id')} (traffic "
            f"{tr.get('status')}): " + "; ".join(tr.get("reasons") or []) + ". "
            "The EPP questions were not sent. Their inputs (pool saturation, "
            "stale endpoints, the EPP cross-check) are missing, not zero, so no "
            "headroom verdict is possible in this run.")
        lines.append("")
    if tr.get("changes") or tr.get("to_confirm"):
        text = "; ".join(tr.get("changes") or []) or "nothing changed"
        lines.append(f"> **EPP CHANGE** for pool {tr.get('pool_id')} (traffic "
                     f"{tr.get('status')}): {text}. This run used: "
                     f"{', '.join(tr.get('epps') or []) or 'no EPP'}.")
        for item in tr.get("to_confirm") or []:
            lines.append(f"> To confirm: {item}")
        lines.append("")
    sat_inputs = (doc.get("saturation") or {}).get("band_inputs") or {}
    unknown = sorted(k for k, v in sat_inputs.items() if v == "UNKNOWN")
    if unknown:
        names = {"S": "pool saturation", "W": "capacity waiting",
                 "P": "preemptions"}
        lines.append("> **CLASSIFIER INPUT MISSING** ("
                     + ", ".join(names.get(k, k) for k in unknown)
                     + "). Missing is not zero. No headroom is claimed while an "
                     "input is UNKNOWN.")
        lines.append("")
    ps = doc.get("peer_scoring") or {}
    if ps.get("reasons"):
        lines.append("> **POOL TOO SMALL TO PEER-SCORE.** " + " ".join(ps["reasons"]))
        lines.append("")
    if run["mode"] != "STEADY":
        lines.append(f"> **{run['mode']}** — {cov['coverage_text']}. The "
                     "persistence gate needs outliers in 3 windows with data.")
        lines.append("")
    if run["window_outcome"] == "duplicate":
        lines.append("> **DUPLICATE WINDOW.** This window already had data, so the "
                     "persistence history was not changed. These findings are "
                     "still valid for the window; they just did not add a new "
                     "observation.")
        lines.append("")
    if run.get("window_length_changed"):
        wlc = run["window_length_changed"]
        lines.append(f"> **WINDOW LENGTH CHANGED** {wlc['from']} -> {wlc['to']} "
                     "seconds. This is a deliberate reset: the new key space "
                     "starts cold, so warmup restarts. Not data loss.")
        lines.append("")

    lines += ["## Coverage", ""]
    gap_ids = [w["window_id"] for w in cov["windows"] if w["status"] == "gap"]
    lines.append(f"Windows with data: {run['windows_with_data']} of last "
                 f"{cov['lookback_windows']}. Gaps: {run['windows_gap']}"
                 + (f" ({', '.join(gap_ids)})." if gap_ids else "."))
    lines.append(f"Mode: {run['mode']}. Current window: {run['window_id']}, "
                 f"{run['window_outcome']} by run {run['run_id']}.")
    lines.append("Gaps are unknown, not clean. Nothing ran in those windows.")
    lines.append("")

    sat = doc["saturation"]
    lines += ["## Summary", ""]
    lines.append(
        f"{len(doc['findings'])} finding(s) passed the persistence gate. "
        f"{len([f for f in doc['findings'] if f['verdict'] == 'INCIDENT'])} "
        f"incident(s). Saturation band {sat.get('band')} "
        f"(effective {sat.get('pool_effective')}, busiest 1% of window). "
        f"Requests waiting on capacity (busiest 1% of window, busiest pod): "
        f"{sat.get('waiting_capacity_max')}. Share of the window with any request "
        f"waiting on capacity (whole pool): {_pct(sat.get('waiting_capacity_share'))}. "
        f"Preemptions this window: {sat.get('preemptions_window_max')}.")
    lines.append("")

    def block(f: dict[str, Any], idx: int, prefix: str) -> list[str]:
        # A group finding names many pods. Print a count in the heading and the
        # full list in the body: a 12-name Python list in an H3 is unreadable,
        # and truncating the names silently would hide which pods are involved.
        pods = f.get("pods") or []
        if f.get("pod"):
            subject = f["pod"]
            value_label = "This pod"
        elif len(pods) == 1:
            subject = pods[0]
            value_label = "This pod"
        else:
            subject = f"{len(pods)} pods in {f['group_key']}"
            value_label = f"Total across the {len(pods)} affected pods"
        out = [f"### {prefix}{idx}. {subject} — "
               f"{f['metric']} — rank {f['rank_score']}", ""]
        out.append(f"**Verdict:** {f['verdict']} — confidence {f['confidence']}")
        out.append(f"**Persistence:** {f['persistence']['verdict']} — "
                   f"{f['persistence']['coverage_text']}")
        out.append(f"**Score mode(s):** {', '.join(f.get('score_modes', []))}")
        if not f.get("pod") and len(pods) > 1:
            out.append("")
            out.append(f"**Affected ({len(pods)}):** " + ", ".join(f"`{p}`"
                                                                  for p in pods))
            clean = f.get("unaffected_pods") or []
            if clean:
                out.append(f"**Not affected ({len(clean)}):** "
                           + ", ".join(f"`{p}`" for p in clean)
                           + " — these pods are fine. They are listed so you can "
                             "see the split, not because anything is wrong with "
                             "them.")
        out.append("")
        out.append("| | Value |")
        out.append("|---|---|")
        out.append(f"| {value_label} | {f.get('value')} |")
        out.append(f"| Peer median | {f.get('group_median')} |")
        out.append(f"| Peer MAD | {f.get('group_mad')} |")
        out.append(f"| Robust z | {f.get('z_robust')} |")
        if f.get("spread_ratio") is not None:
            out.append(f"| Group min to max | {f.get('spread_ratio')}x |")
        out.append(f"| Peers in group | {f['group_n']} |")
        out.append("")
        if f.get("z_robust") is None:
            out.append("No z-score exists for this finding: it was scored by an "
                       "absolute rule because the group's MAD was 0 or the metric "
                       "has a known-good floor of zero. It differs from an "
                       "otherwise unanimous group.")
            out.append("")
        elif "absolute_span" in f.get("score_modes", []) and not f.get("z_threshold_fired", True):
            out.append(f"Note on the robust z. It is {f['z_robust']}, below the "
                       f"{f.get('threshold_used', 3.5)} reporting threshold, and "
                       "this finding is reported anyway on the strength of the "
                       f"{f.get('spread_ratio')}x absolute span plus persistence. "
                       "That is deliberate and it is correct arithmetic: when a "
                       "group is genuinely wide, MAD is large, and a pod can be "
                       "effectively idle without a large z. The span and the "
                       "persistence carry this one. Both numbers are recorded so "
                       "you can see which rule fired.")
            out.append("")
        if f["flags"]["majority_affected"]:
            out.append("**Majority-affected:** more than half the group is "
                       "affected, so the peer median is NOT a trustworthy "
                       f"baseline. Baseline used: {f.get('baseline')}.")
            out.append("")
        if f["flags"]["scrape_gap_suspected"]:
            out.append("**Scrape gap suspected:** this may be a telemetry hole, "
                       "not real. It is in Data trust, not Headroom.")
            out.append("")
        out.append("**Query:**")
        out.append("```promql")
        out.append(f["promql"])
        out.append("```")
        out.append("")
        return out

    lines += ["## 1. Incidents", ""]
    inc = [f for f in doc["findings"] if f["report_section"] == "incidents"]
    if not inc:
        lines += ["None. No pod crossed the overload thresholds in this window.", ""]
        lines.append(f"- Pool saturation (effective, busiest 1% of window): "
                     f"{sat.get('pool_effective')} "
                     f"— {sat.get('band_inputs', {}).get('S')} band")
        lines.append(f"- Requests waiting on capacity (busiest 1% of window, busiest "
                     f"pod): {sat.get('waiting_capacity_max')}")
        lines.append(f"- Share of the window with any request waiting on capacity "
                     f"(whole pool): {_pct(sat.get('waiting_capacity_share'))}")
        lines.append(f"- Preemptions, this window: {sat.get('preemptions_window_max')}")
        lines.append(f"- Telemetry health (stale endpoints): "
                     f"{_stale_text(doc['trust'].get('stale_endpoints'))}")
        lines.append("")
        lines.append(f"The {sat.get('waiting_deferred_max')} requests shown as "
                     "waiting are `reason=\"deferred\"`, which is flow-control "
                     "policy (`enableEviction: false`), not capacity pressure.")
        lines.append("")
    else:
        for i, f in enumerate(inc, 1):
            lines += block(f, i, "I")

    lines += ["## 2. Headroom", ""]
    hr = [f for f in doc["findings"] if f["report_section"] == "headroom"]
    if not hr:
        lines += ["No headroom findings passed the persistence gate in this window.", ""]
    for i, f in enumerate(hr, 1):
        lines += block(f, i, "H")

    lines += ["## 3. Watch list", "", "### Seen but not persistent", ""]
    npers = [f for f in doc["watch_candidates"]]
    if not npers:
        lines += ["Nothing. No candidate was observed across enough windows and "
                  "then failed to recur.", ""]
    for f in npers:
        lines.append(f"- {f.get('pod') or f.get('pods')} on {f['metric']}: "
                     f"{f['persistence']['coverage_text']} — looks transient.")
    if npers:
        lines.append("")
    lines += ["### Cannot judge — thin coverage", ""]
    blocked = doc["coverage_blocked_candidates"]
    if not blocked:
        lines += ["Nothing. Every candidate was judged one way or the other.", ""]
    for f in blocked:
        lines.append(f"- {f.get('pod') or f.get('pods')} on {f['metric']}: "
                     f"{f['persistence']['coverage_text']}. This is not evidence "
                     "of absence. We could not look.")
    if blocked:
        lines.append("")

    lines += ["## 4. Data trust", ""]
    gaps = doc["trust"]["data_gaps"]
    if not gaps:
        lines += ["No metric gaps recorded in this window.", ""]
    else:
        lines += ["| Metric | Status | Why | What it costs us |", "|---|---|---|---|"]
        for g in gaps:
            lines.append(f"| `{g['metric']}` | {g['status']} | "
                         f"{g.get('likely_cause') or '-'} | {g.get('impact') or '-'} |")
        lines.append("")
    if doc["trust"].get("epp_scope_applied"):
        scoping = (f"Scoping applied: all EPP queries carried "
                   f"`{doc['trust']['epp_scope_applied']}`.")
    else:
        scoping = ("Scoping applied: no EPP query was sent, because the EPP rules "
                   "are stopped for this pool.")
    lines.append(f"{scoping} Shadow deployments seen "
                 f"and excluded: {', '.join(doc['trust']['shadow_epps_seen']) or 'none'}. "
                 "Their `0/1` replica counts are intentional leader election, not "
                 "breakage.")
    if unrecorded:
        lines.append("Replies not recorded (missing, not zero): "
                     + ", ".join(f"`{u['label']}`" for u in unrecorded) + ".")
    excl = doc["trust"]["pods_excluded_scrape"]
    lines.append(f"Pods excluded for scrape coverage: "
                 f"{', '.join(e['pod'] for e in excl) if excl else 'none'}. "
                 f"Telemetry health (stale endpoints): "
                 f"{_stale_text(doc['trust']['stale_endpoints'])}.")
    lines.append("")

    lines += ["## 5. Blind spots", ""]
    for bs in doc["blind_spots"]:
        lines.append(f"- {bs}")
    lines.append("")

    lines += ["## Appendix", ""]
    lines.append(f"Groups scored: {len(doc['groups'])}. "
                 f"Groups skipped: {len(doc['skipped_groups'])}.")
    lines.append("Full query list and verbatim responses: `raw_queries.jsonl` "
                 "(audit only, never quote a number out of it).")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m detectors.peer_group",
        description=("Peer-Group Analyzer. Read-only, Prometheus-only. Ships no "
                     "scheduler: one invocation does one window's work and exits."))
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="collect, score, persist, emit findings.json")
    run.add_argument("--out", default=None, metavar="DIR",
                     help=("output folder. Each run writes into DIR/<data day>/ "
                           "(or DIR/<moment>/ for a moment that is not the end "
                           "of a day), named by DATA time, never clock time. "
                           "Default: reports/<window id>/"))
    run.add_argument("--state", default=None, metavar="DIR",
                     help="this pool's state DIRECTORY (a path ending in .db is the file)")
    run.add_argument("--config", default=None)
    run.add_argument("--metrics", default=None)
    run.add_argument("--at", default=None, metavar="MOMENT",
                     help=("the one moment every question asks about: RFC3339 "
                           "or Unix seconds. Default: 23:59:59Z of the last "
                           "complete UTC day, or the snapshot's moment"))
    run.add_argument("--from-snapshot", default=None, metavar="DIR",
                     help=("answer every question from DIR/replies/*.jsonl. No "
                           "network, no token, no token check"))
    run.add_argument("--run-kind", default=None, choices=core_timing.RUN_KINDS,
                     help=("live (default), snapshot (default with "
                           "--from-snapshot) or whatif (writes no state; "
                           "history never counts it)"))
    run.add_argument("--traffic-previous", default=None, metavar="PATH",
                     help=("the previous run's traffic discovery JSON, so a "
                           "change is reported as a change"))
    run.add_argument("--traffic-result", default=None, metavar="FILE",
                     help=("with --dry-run only: the day's traffic check result (the "
                           "recorder's, from the day's own replies). The pool's router "
                           "questions follow its block, as the snapshot run's do. A pool "
                           "left out of it asks cluster.yaml's active routers."))
    run.add_argument("--window-seconds", type=cli_args.at_least(1), default=None)
    run.add_argument("--force", action="store_true")
    run.add_argument("--backfill-windows", type=cli_args.at_least(0), default=0)
    run.add_argument("--invoked-by", default=None)
    run.add_argument("--json-only", action="store_true")
    run.add_argument("--dry-run", action="store_true",
                     help=("print every PromQL query this run would issue, then "
                           "exit. Opens no socket and writes no state."))
    run.add_argument("--record-replies", default=None, metavar="PATH",
                     help=("save one JSON line per question (raw reply or error) "
                           "to PATH as each query returns; failed replies also "
                           "go to the errors file beside it (errors.jsonl for "
                           "replies.jsonl, else <name>.errors.jsonl). Ignored "
                           "with --dry-run."))
    run.add_argument("--record-pool", default=None, metavar="NAME",
                     help=("pool ID written on each recorded line (default: the "
                           "pool this run is for)"))

    st = sub.add_parser("status", help="report readiness facts and exit (does NO work)")
    st.add_argument("--json", action="store_true")
    st.add_argument("--state", default=None)
    st.add_argument("--config", default=None)
    st.add_argument("--no-prom-check", action="store_true")
    st.add_argument("--at", default=None, metavar="MOMENT",
                    help="RFC3339 or Unix seconds (default: as for run)")

    db = sub.add_parser("init-state",
                        help="create the state dir and apply config/schema.sql")
    db.add_argument("--state", default=None,
                    help="state DIRECTORY (a path ending in .db is the file)")

    val = sub.add_parser("validate", help="check metrics.yaml and config guards")
    val.add_argument("--config", default=None)
    val.add_argument("--metrics", default=None)

    for sp in (run, st, val):
        sp.add_argument("--cluster", default=None, metavar="PATH",
                        help=("cluster.yaml. The pool's namespace, EPPs and labels "
                              "come from it (required)"))
        sp.add_argument("--pool", default=None, metavar="ID",
                        help=("the declared pool to run for (required when "
                              "cluster.yaml has more than one pool)"))

    pr = sub.add_parser("prune", help="run the retention pass and exit")
    pr.add_argument("--state", default=None)
    pr.add_argument("--config", default=None)
    pr.add_argument("--at", default=None, metavar="MOMENT",
                    help="RFC3339 or Unix seconds (default: now)")
    return p


def normalize_prom_url(url: str) -> str:
    """PROM_URL is the server's base URL, e.g. https://thanos.example.com.

    Core's rule, shared by all three llm-d tools. A trailing /api/v1/query or
    /api/v1 (or another API path) is accepted and dropped, so either form
    works. The tool adds the API path itself.
    """
    return core_prom.normalize_base_url(url)


def resolve_token() -> Optional[str]:
    """First hit wins: PROM_TOKEN_FILE, then PROM_TOKEN. Same as the other tools."""
    try:
        return core_prom.resolve_token() or None
    except core_safety.ConfigError as exc:
        raise ConfigError(str(exc)) from exc


def make_prom_client() -> PromClient:
    from urllib.parse import urlsplit

    raw = os.environ.get("PROM_URL")
    if not raw:
        if os.environ.get("PROM_HOST"):
            raise ConfigError(
                "PROM_HOST was renamed to PROM_URL, the full base URL, e.g. "
                "PROM_URL=https://" + os.environ["PROM_HOST"].split("://")[-1])
        raise ConfigError("PROM_URL not set (full base URL, e.g. https://thanos.example.com)")
    parts = urlsplit(normalize_prom_url(raw))
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(f"PROM_URL is not a usable URL: {raw!r}")
    if parts.path:
        raise ConfigError(f"PROM_URL must be a base URL with no path, got {raw!r}")
    return PromClient(parts.netloc, token=resolve_token(), scheme=parts.scheme)


def main(argv: Optional[list[str]] = None,
         prom_factory: Optional[Callable[[], Any]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        assert_no_scheduling_flags(argv)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.cmd == "init-state":
            state = resolve_state_path(args.state)
            init_db(state)
            print(f"initialized {state}")
            return EXIT_OK

        if args.cmd == "validate":
            config = load_config(Path(args.config) if args.config else None)
            doc = load_metrics(Path(args.metrics) if args.metrics else None)
            cluster, scope = load_cluster_scope(args.cluster, args.pool)
            notes = validate_metrics_doc(
                doc, int(config.get("window", {}).get("window_seconds", 86400)),
                str(config.get("window", {}).get("short_rate_window", "30m")),
                scope=scope, cluster=cluster)
            for n in notes:
                print(n)
            print("validate: ok")
            return EXIT_OK

        if args.cmd == "status":
            config = load_config(Path(args.config) if args.config else None)
            cluster, scope = load_cluster_scope(args.cluster, args.pool)
            state = resolve_state_path(args.state, pool_dir_for(cluster, scope))
            prom = None
            prom_config_error = None
            if not args.no_prom_check:
                try:
                    prom = (prom_factory or make_prom_client)()
                except ConfigError as exc:
                    prom_config_error = str(exc)
            doc, code = build_status(state, config, prom=prom,
                                     no_prom_check=args.no_prom_check,
                                     at=parse_at(args.at),
                                     scope=scope, prom_config_error=prom_config_error)
            print(dumps(doc))
            return code

        if args.cmd == "prune":
            config = load_config(Path(args.config) if args.config else None)
            state = resolve_state_path(args.state)
            window_seconds = int(config.get("window", {}).get("window_seconds", 86400))
            at = parse_at(args.at)
            at = at if at is not None else int(time.time())
            conn = connect_rw(state)
            try:
                stats = prune(conn, window_index(at, window_seconds), window_seconds,
                              int(config.get("retention", {}).get("detail_windows", 35)),
                              int(config.get("retention", {}).get("archive_windows", 400)),
                              int(config.get("retention", {}).get("max_runs_per_window", 20)))
                conn.commit()
            finally:
                conn.close()
            print(dumps(stats))
            return EXIT_OK

        # run
        assert_readonly_env()
        config = load_config(Path(args.config) if args.config else None)
        metrics_doc = load_metrics(Path(args.metrics) if args.metrics else None)
        window_seconds = int(args.window_seconds
                             or config.get("window", {}).get("window_seconds", 86400))
        cluster, scope = load_cluster_scope(args.cluster, args.pool)
        validate_metrics_doc(metrics_doc, window_seconds,
                             str(config.get("window", {}).get("short_rate_window", "30m")),
                             scope=scope, cluster=cluster)
        state = resolve_state_path(args.state, pool_dir_for(cluster, scope))

        # The run kind and the one moment (core.timing).
        run_kind = args.run_kind or ("snapshot" if args.from_snapshot else "live")
        if run_kind == "snapshot" and not args.from_snapshot:
            raise ConfigError("--run-kind snapshot needs --from-snapshot DIR")
        if run_kind == "whatif" and not args.from_snapshot:
            raise ConfigError("a what-if run needs --from-snapshot DIR: it runs only "
                              "from a snapshot")
        if run_kind == "live" and args.from_snapshot:
            raise ConfigError("--from-snapshot is not a live run: use --run-kind "
                              "snapshot (the default) or whatif")
        snapshot = SnapshotProm(Path(args.from_snapshot)) if args.from_snapshot else None
        at = parse_at(args.at)
        if at is None:
            at = (parse_at(snapshot.moment) if snapshot is not None and snapshot.moment
                  else default_moment())
        previous = load_traffic_previous(args.traffic_previous)
        dry_traffic = None
        if getattr(args, "traffic_result", None):
            if not getattr(args, "dry_run", False):
                raise ConfigError("--traffic-result is for a dry run only (--dry-run)")
            try:
                dry_traffic = core_traffic.read_traffic_result(args.traffic_result)
            except ValueError as exc:
                raise ConfigError(f"--traffic-result: {exc}") from exc

        if getattr(args, "dry_run", False):
            # Print the queries and stop. No PROM_URL is read, no state file is
            # opened, nothing is written. The collector still walks its real code
            # path, so what prints is what a live run would actually send.
            dry = DryRunClient()
            probe = Analyzer(prom=dry, config=config, metrics_doc=metrics_doc,
                             state_path=state, scope=scope, at=at,
                             invoked_by=args.invoked_by, force=args.force,
                             window_seconds=window_seconds, cluster=cluster,
                             dry_run=True, dry_traffic=dry_traffic)
            # Walk the real collection phases in run() order. Each is wrapped
            # because an empty dry-run result set legitimately fails scoring --
            # we want the queries, not a verdict. The errors are kept: when
            # every phase fails, or one fails and nothing was asked, the dry
            # run is broken, not a list with nothing in it (issue 415).
            census: dict[str, dict[str, Any]] = {}
            errors: list[str] = []
            phases = (
                ("resolve_servers", lambda: probe.resolve_servers()),
                ("discover_census", lambda: probe.discover_census()),
                ("scrape_coverage", lambda: probe.scrape_coverage(census)),
                ("check_traffic", lambda: probe.check_traffic()),
                ("liveness", lambda: probe.liveness()),
                ("classifier_inputs", lambda: probe.classifier_inputs()),
            )
            for name, phase in phases:
                try:
                    result = phase()
                except Exception as exc:
                    errors.append(f"{name}: {type(exc).__name__}: {exc}")
                    continue
                if isinstance(result, tuple) and result and isinstance(result[0], dict):
                    census = result[0]
            phases_failed = len(errors) == len(phases)
            for metric in metrics_doc.get("metrics", []):
                try:
                    probe.score_metric(metric, census, {}, set())
                except Exception as exc:
                    errors.append(f"score_metric {metric.get('name', '?')}: "
                                  f"{type(exc).__name__}: {exc}")
                    continue
            if phases_failed or (errors and not dry.calls):
                print("dry run failed: " + ("every phase raised" if phases_failed
                                            else "nothing was asked"), file=sys.stderr)
                for line in errors:
                    print(f"  {line}", file=sys.stderr)
                return EXIT_CONFIG
            for i, call in enumerate(dry.calls, 1):
                print(f"[{i:3d}] {call['query']}")
            print(f"\n# {len(dry.calls)} queries. No socket was opened and no "
                  f"state was written.", file=sys.stderr)
            return EXIT_OK

        # From a snapshot: no URL is read, no token is read, nothing is sent.
        prom = snapshot if snapshot is not None else (prom_factory or make_prom_client)()
        recorder = None
        if args.record_replies:
            recorder = ReplyRecorder(Path(args.record_replies),
                                     pool=args.record_pool or scope.pool_id,
                                     secrets=(getattr(prom, "token", None),))
        analyzer = Analyzer(prom=prom, config=config, metrics_doc=metrics_doc,
                            state_path=state, scope=scope, at=at,
                            invoked_by=args.invoked_by, force=args.force,
                            window_seconds=window_seconds, recorder=recorder,
                            cluster=cluster, traffic_previous=previous,
                            run_kind=run_kind,
                            snapshot_id=snapshot.snapshot_id if snapshot else None)
        try:
            doc, code = analyzer.run()
        finally:
            if recorder is not None:
                recorder.close()
        # Default report folder: reports/<window>, or reports/<pool>/<window>
        # when cluster.yaml declares several pools.
        pool_dir = pool_dir_for(cluster, scope)
        out_root = Path(args.out) if args.out else PACKAGE_ROOT / "reports"
        if pool_dir and not args.out:
            out_root = out_root / pool_dir
        # Named by DATA time: --out DIR -> DIR/<data day>/; no --out ->
        # reports/<window id>/. A what-if run writes in a whatif/ folder
        # under it, never over the real output (core.timing.output_dir).
        if args.out:
            out_dir = core_timing.output_dir(out_root, analyzer.query_ts, run_kind)
        else:
            out_dir = out_root / analyzer.window_id
            if run_kind == "whatif":
                out_dir = out_dir / core_timing.WHATIF_DIRNAME
        out_dir.mkdir(parents=True, exist_ok=True)
        # Every write is temp file + rename (core.files); same bytes as before.
        core_files.atomic_write_text(out_dir / "findings.json", dumps(doc) + "\n")
        core_files.atomic_write_text(
            out_dir / "raw_queries.jsonl",
            "".join(json.dumps(entry, allow_nan=False, sort_keys=True) + "\n"
                    for entry in analyzer.raw_queries))
        if not args.json_only:
            core_files.atomic_write_text(out_dir / "report.md", render_report(doc))
        print(f"wrote {out_dir / 'findings.json'}")
        return code

    except RefusedError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_REFUSED
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except PromError as exc:
        print(f"prometheus error: {exc}", file=sys.stderr)
        return EXIT_PROM_DOWN
    except (StateError, sqlite3.Error) as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE

