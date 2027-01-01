#!/usr/bin/env python3
"""The CLI. §13.

Seven subcommands. Exactly one of them measures anything.

    init-state      create $HEADROOM_STATE, apply schema.sql. Idempotent.
    run             THE measurement. ~30 queries, writes a window, emits JSON.
    status          advisory only. Reads SQLite, pings Prometheus once, returns.
    show            print a stored window. Pure local read.
    diff            compare two stored windows. Pure local read.
    export-schema   print the JSON Schema for the §10 output contract.
    prune           apply §13.3 retention. Explicit, never automatic.

THERE IS NO SCHEDULER AND THERE WILL NEVER BE ONE. No cron writer, no timer,
no daemon, no watch mode, no "run if the last run was more than N hours ago"
wrapper. The flags --every/--interval/--schedule/--daemon/--watch are
explicitly recognised and REJECTED, rather than being silently unknown, so a
caller who tries gets told why instead of getting an argparse error they might
work around. When to run is the calling agent's decision, always (§13.1).

`status` deliberately does not import `opportunities` anywhere in its code
path. That is not a style preference — it is how "status never measures" is
enforced by construction rather than by discipline. §14.6 asserts it.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

if __name__ == "__main__":
    # Started as a file (`python3 headroom/headroom.py`). Then Python finds
    # `detectors` wherever the import path says, which may be another
    # checkout's copy of detectors.core. Refuse, and name the one way in.
    sys.exit("headroom.py: start the headroom tool as `python3 -m detectors.headroom ...` "
             "from the root of its checkout (the folder that holds detectors/).")

from detectors.core import facts as core_facts
from detectors.core import files as core_files
from detectors.core import prom as core_prom
from detectors.core import replies as core_replies
from detectors.core import safety as core_safety
from detectors.core import timing as core_timing
from detectors.core import traffic as core_traffic
from detectors.core import cli_args
from detectors.headroom import promql
from detectors.headroom import state_names
from detectors.headroom.config import (
    PREFILL_RATE_KEY, PRICE_KEY, CostModel, Manifest, positive_problem, price_problem,
    setting_problems, setting_problems_text,
)
from detectors.headroom.errors import (
    ConfigError, LedgerError, NoValue, PreflightError, PrometheusUnreachable,
    QueryError, ReplayMismatch, ScopeUnavailable, StateError, StatusError,
    ValidationError, ValueNotGiven,
)

CODE_VERSION = "1.0.0"

# ── exit codes. Shared table across the three llm-d tools (CONVENTIONS §9).
# 1 is never returned on purpose: it is Python's default for a crash.
EXIT_OK = 0
EXIT_CONFIG = 2              # usage or config error (argparse also uses 2)
EXIT_PREFLIGHT = 3           # safety refusal: bad env, allowlist, preflight
EXIT_PROM_UNREACHABLE = 4    # Prometheus unreachable or auth failed
EXIT_STATE = 5               # state missing, locked, corrupt
EXIT_REPLAY_MISMATCH = 10    # HL only: shown work does not replay

# `status` codes. 0 ready; 20-23 are status-only (CONVENTIONS §9).
STATUS_RUN = 0
STATUS_NO_NEW_DATA = 20      # this window is already measured
STATUS_UNREACHABLE = 21      # Prometheus unreachable
STATUS_BLOCKED = 23          # blocked (safety, data trust, thin coverage)
# Status could not read its own state or config. Not a verdict about running;
# reported with the shared state-error code.
STATUS_BROKEN = EXIT_STATE

# §6.3. A number that differs from its own shown work by more than this is a
# code bug, not a rounding artifact.
REPLAY_TOLERANCE = 0.005

SCHEDULER_FLAGS = ("--every", "--interval", "--schedule", "--daemon", "--watch")

STALE_AFTER_WINDOWS = 3


def _default_state_dir() -> Path:
    return Path(os.environ.get(
        "HEADROOM_STATE",
        str(Path.home() / ".local" / "state" / "llm-d-headroom-ledger"),
    )).expanduser()


POOL_STAMP = "pool.json"
POOL_STAMP_SCHEMA = "headroom-state-pool/1"


def check_state_pool(state_dir: Path, cluster_id: str, pool_id: str) -> bool:
    """Read-only: is this state folder free, or already this pool's?

    True when pool.json names this cluster and pool; False when there is no
    pool.json yet. A folder that holds another pool's ledger raises
    StateError, so nothing of one pool is read or reported as another's.
    """
    path = state_dir / POOL_STAMP
    if not path.is_file():
        return False
    try:
        have = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateError(f"{path} is not readable: {exc}") from exc
    if (have.get("cluster_id"), have.get("pool_id")) != (cluster_id, pool_id):
        raise StateError(
            f"the state folder {state_dir} holds the ledger of pool "
            f"{have.get('pool_id')!r} in cluster {have.get('cluster_id')!r}. "
            f"This command is for pool {pool_id!r} in cluster {cluster_id!r}. "
            f"Each pool needs its own --state folder; nothing was changed.")
    return True


def claim_state_for_pool(state_dir: Path, cluster_id: str, pool_id: str) -> None:
    """One state folder holds one pool's ledger.

    The first run in a folder writes pool.json naming its cluster and pool
    (temp file, then rename). A run for any other pool in the same folder
    is refused, so two pools' windows and verdicts can never mix in one
    ledger.
    """
    if check_state_pool(state_dir, cluster_id, pool_id):
        return
    core_files.atomic_write_json(state_dir / POOL_STAMP, {
        "schema": POOL_STAMP_SCHEMA, "cluster_id": cluster_id,
        "pool_id": pool_id})


def load_pool_cost_model(cluster: "core_scope.Cluster", pool_id: str) -> "CostModel":
    """The pool's own cost model: cost-models/<pool>.yaml in the workspace,
    the folder that holds cluster.yaml (Phase 1 step 8). A ConfigError that
    names the file when it is not there; nothing is borrowed from another
    pool."""
    try:
        path = core_facts.cost_model_path(core_facts.workspace_of(cluster), pool_id)
    except core_facts.FactsError as exc:
        raise ConfigError(str(exc)) from exc
    cost = CostModel.load(path)
    wrong = setting_problems(cost.data)
    if wrong:
        raise ConfigError(
            f"{path} has {len(wrong)} headroom setting(s) headroom cannot use: "
            f"{setting_problems_text(wrong)}. They are the tool's settings, not facts "
            "to look up, and none is filled in here: give each, a whole number above "
            "0, in that file.")
    return cost


def pool_cost_model() -> "CostModel":
    """The selected pool's cost model (see load_pool_cost_model)."""
    scope = promql.get_scope()
    cluster = promql.get_cluster()
    if cluster is None:
        raise ConfigError(
            f"pool {scope.pool_id} was selected without its cluster.yaml, so its "
            "cost model (cost-models/<pool>.yaml beside it) cannot be found. Pass "
            "--cluster.")
    return load_pool_cost_model(cluster, scope.pool_id)


def pool_fact_fns(cluster: Optional["core_scope.Cluster"], pool_id: str) -> dict[str, Any]:
    """RunContext's level_fn, baseline_fn and gpu_type for the pool, from
    the workspace (Phase 1 step 8). The fitting and baselines are the rule
    pack's files for this pool, read here once; a model never reads a file.
    A missing file, rule, state other than on, or key gives None: the model
    says the fact is not recorded. Nothing is borrowed from another pool."""
    fitting = baselines = None
    gpu_type = None
    if cluster is not None:
        gpu_type = cluster.pool(pool_id).gpu_type
        try:
            ws = core_facts.workspace_of(cluster)
            fitting = core_facts.load_fitting(ws, pool_id)
        except core_facts.FactsError:
            fitting = None
        try:
            baselines = core_facts.load_baselines(core_facts.workspace_of(cluster), pool_id)
        except core_facts.FactsError:
            baselines = None

    def level_fn(rule_id: str, key: str) -> Any:
        fit = fitting.rule(rule_id) if fitting is not None else None
        if fit is None or fit.state != "on":
            return None
        return fit.levels.get(key)

    def baseline_fn(rule_id: str, label: Optional[str] = None) -> Any:
        base = baselines.rule(rule_id) if baselines is not None else None
        if base is None:
            return None
        return base.baseline if label is None else base.baseline_by_label.get(label)

    return {"level_fn": level_fn, "baseline_fn": baseline_fn, "gpu_type": gpu_type}


def pool_facts(cost: "CostModel") -> tuple[Optional[str], Optional[dict]]:
    """(served model, warning or None) for the selected pool.

    The model is the pool's `model` in cluster.yaml (None when it declares
    none, never another pool's). The cost model is the pool's own file. It
    may still name the namespace it was written for (its `cluster` key, as
    older cost models have it); when that is not the pool's namespace, its
    prices, fleet and GPU counts may be another pool's, and the output says
    so.
    """
    scope = promql.get_scope()
    cluster = promql.get_cluster()
    model = core_facts.pool_model(cluster, scope.pool_id) if cluster is not None else None
    written_for = cost.data.get("cluster")
    if written_for is None or written_for == scope.namespace:
        return model, None
    return model, {
        "code": "cost_model_other_pool", "level": "warn",
        "text": (f"pool {scope.pool_id}'s cost model says it was written for "
                 f"namespace {written_for}, but the pool is in namespace "
                 f"{scope.namespace}. Its prices, fleet sizes and GPU counts may "
                 f"be another pool's, so every dollar and fleet-based figure "
                 f"here is unchecked for this pool."),
    }


def _utcnow() -> datetime:
    return core_timing.utc_now()


def _iso(dt: datetime) -> str:
    return core_timing.format_rfc3339(dt)


def _parse_at(raw: str) -> datetime:
    """Parse --at. UTC only, and an explicit offset is required or assumed Z."""
    text = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ConfigError(
            f"--at must be ISO-8601, e.g. 2026-11-12T16:20:00Z; got {raw!r}"
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def run_moment(args: argparse.Namespace,
               snapshot: Optional[Any] = None) -> "core_timing.RunMoment":
    """The one fixed moment this run asks about (core.timing).

    --at when given (ISO-8601, or Unix seconds); else the snapshot's own
    moment; else 23:59:59Z of yesterday (UTC), the last complete day.
    Fractions of a second are dropped. Every question of the run is asked
    at this moment, and outputs are named by its data day.
    """
    raw = getattr(args, "at", None)
    if raw is None and snapshot is not None:
        raw = snapshot.default_at
    if raw is None:
        return core_timing.fixed_moment()
    try:
        return core_timing.RunMoment.of(_parse_at(str(raw)))
    except ConfigError:
        try:
            return core_timing.fixed_moment(at=raw)
        except (core_timing.TimingError, ValueError, TypeError) as exc:
            raise ConfigError(
                f"--at must be ISO-8601 (e.g. 2026-11-12T16:20:00Z) or Unix "
                f"seconds; got {raw!r}") from exc


def run_kind_of(args: argparse.Namespace, snapshot: Optional[Any]) -> str:
    """live, snapshot or whatif (core.timing). Default: snapshot with
    --from-snapshot, else live. History counts live and snapshot runs only."""
    kind = getattr(args, "run_kind", None) or ("snapshot" if snapshot is not None
                                                else "live")
    try:
        core_timing.check_run_kind(kind)
    except core_timing.TimingError as exc:
        raise ConfigError(str(exc)) from exc
    if kind == "snapshot" and snapshot is None:
        raise ConfigError("--run-kind snapshot needs --from-snapshot DIR")
    if kind == "whatif" and snapshot is None:
        raise ConfigError("a what-if run needs --from-snapshot DIR: it runs only "
                          "from a snapshot")
    if kind == "live" and snapshot is not None:
        raise ConfigError("--run-kind live cannot answer from --from-snapshot; "
                          "use snapshot or whatif")
    return kind


def open_snapshot(args: argparse.Namespace):
    """(SnapshotClient, snapshot ID) for --from-snapshot DIR, or (None, None).

    Replies come from DIR/replies/*.jsonl (core.replies.SnapshotClient).
    Nothing here, or later in the run, touches the network or a token.
    """
    folder = getattr(args, "from_snapshot", None)
    if not folder:
        return None, None
    path = Path(folder).expanduser()
    try:
        client = core_replies.SnapshotClient.from_snapshot(path)
    except FileNotFoundError as exc:
        raise ConfigError(f"--from-snapshot {folder}: {exc}") from exc
    except ValueError as exc:
        raise ConfigError(f"--from-snapshot {folder}: a reply file is not "
                          f"readable: {exc}") from exc
    snap_id = path.resolve().name
    manifest = path / "manifest.json"
    if manifest.is_file():
        try:
            snap_id = json.loads(manifest.read_text(encoding="utf-8")).get(
                "snap_id") or snap_id
        except (OSError, ValueError):
            pass
    return client, snap_id


def read_traffic_previous(args: argparse.Namespace) -> Optional[dict]:
    """--traffic-previous: the previous run's traffic discovery (or whole
    traffic result). A change against it is reported as a change."""
    path = getattr(args, "traffic_previous", None)
    if not path:
        return None
    try:
        doc = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"--traffic-previous {path} is not readable: {exc}") from exc
    if not isinstance(doc, dict):
        raise ConfigError(f"--traffic-previous {path} is not a JSON object")
    return doc


def reject_scheduler_flags(argv: list[str]) -> None:
    """§13.1 / §14.6. Recognise and refuse, rather than silently not support.

    An unknown flag gets argparse's generic error, which invites the caller to
    look for the right spelling. A specific refusal with a reason does not.
    """
    for arg in argv:
        # Case-folded, and the `=` form split off, so `--every 1h`,
        # `--every=1h`, and `--Every` all get the explanation rather than
        # argparse's "unrecognized argument" — which reads like a typo and
        # invites the caller to go hunting for the correct spelling of a
        # feature that does not exist.
        head = arg.split("=", 1)[0].lower()
        if head in SCHEDULER_FLAGS:
            raise PreflightError(
                f"{head} is refused. This package ships no scheduling "
                f"mechanism and never will: no cron, no timer, no daemon, no "
                f"watch mode, no sleep loop. Deciding WHEN to run is the "
                f"caller's decision, not the tool's. Wire the one-line "
                f"command into whatever you already use. If you want to know "
                f"whether a run now would tell you anything new, use "
                f"`status` — it answers and returns without measuring."
            )


# ─────────────────────────────────────────────────────────────────────────────
# §13.5 preflight. Runs for `run`. `status` runs the environment refusals
# (preflight_environment) before its probe.
# ─────────────────────────────────────────────────────────────────────────────

# One refusal list for all three detectors: detectors.core.safety (Ascender
# A4, A11). Only the refusal texts below are this tool's.
#
# Kubernetes client packages: refused when merely importable.
KUBE_MODULES = core_safety.KUBE_MODULES
# Names that could point at the watched model. Matched with fnmatch against
# the upper-cased variable name; the name alone is enough. Vendor API-key
# names are deliberately not listed: the calling agent's own shell always has
# one, and refusing on it would stop every scheduled run (A4).
INFERENCE_VAR_PATTERNS = core_safety.INFERENCE_ENV_PATTERNS
# Write-capable cluster credentials. Their presence alone is a refusal.
WRITE_CREDENTIAL_VARS = core_safety.WRITE_CREDENTIAL_ENV_NAMES


def _is_inference_var(name: str) -> bool:
    return bool(core_safety.find_inference_env(
        {name: ""}, patterns=INFERENCE_VAR_PATTERNS))


def preflight() -> dict[str, Any]:
    """The preflight assertions from §13.5.

    There is no write probe. An earlier version sent a real admin
    delete-series POST and treated a refusal as proof the token was read-only.
    That is unsafe: with an over-scoped token the "probe" would actually
    delete data. This package sends GET requests only, so token scope is not
    tested here; issue a read-only token instead.
    """
    return preflight_environment(require_prom_url=True)


def preflight_environment(require_prom_url: bool = True) -> dict[str, Any]:
    """The §13.5 checks. Without `require_prom_url` (a run from a
    snapshot) the URL checks are skipped: nothing is sent anywhere."""
    checks: dict[str, Any] = {}
    # The one shared check (strict: names alone, kube package installed).
    refusals = core_safety.check_environment()

    # 1. No kube client is even importable.
    kube = core_safety.names_in(refusals, "kube_module")
    if kube:
        raise PreflightError(
            f"{kube[0]} is installed in this environment. The ledger must not "
            f"be able to reach the Kubernetes API at all. Remove it. This "
            f"package is read-only and needs zero Kubernetes access."
        )
    checks["no_kube_client"] = True

    # 2. Exactly one allowed host.
    prom_url = os.environ.get("PROM_URL") if require_prom_url else None
    if not require_prom_url:
        checks["allowlist"] = []
    elif not prom_url:
        raise ConfigError(
            "PROM_URL is not set. Point it at the metrics backend, e.g. "
            "https://prometheus.example.com:9090"
        )
    if prom_url:
        _check_prom_url(prom_url, checks)
    _check_inference_and_credentials(refusals, checks)
    return checks


def _check_prom_url(prom_url: str, checks: dict[str, Any]) -> None:
    parsed = urllib.parse.urlparse(prom_url)
    if not parsed.netloc:
        raise ConfigError(f"PROM_URL is not a usable URL: {prom_url!r}")
    promql.set_allowlist({parsed.netloc})
    checks["allowlist"] = sorted(promql.get_allowlist())
    # The shared client's URL rule, before anything is asked: https unless
    # the host is local, and no path left after the API path is dropped. A
    # path prefix (a proxy) is refused, never sent to the host's root.
    try:
        core_prom.check_base_url(promql.normalize_prom_url(prom_url))
    except core_safety.ConfigError as exc:
        raise ConfigError(f"PROM_URL is not usable: {exc}") from exc
    except core_safety.SafetyError as exc:
        raise PreflightError(f"PROM_URL {prom_url!r} is refused: {exc}") from exc


def _check_inference_and_credentials(refusals: list, checks: dict[str, Any]) -> None:
    """Checks 3 and 4: no inference config, no write credentials."""
    # 3. No inference-shaped config anywhere. The first one in environment
    # order is named.
    found = set(core_safety.names_in(refusals, "inference_env"))
    for var in list(os.environ):
        if var in found:
            raise PreflightError(
                f"{var} is set in the environment. This job must never reach "
                f"an inference endpoint — not to test, not to warm a cache, "
                f"not to check whether something is up. Unset it."
            )
    checks["no_inference_config"] = True

    # 4. No write-capable cluster credentials in reach. Present is enough.
    found = set(core_safety.names_in(refusals, "write_credential"))
    for var in WRITE_CREDENTIAL_VARS:
        if var in found:
            raise PreflightError(
                f"{var} is set in the environment. That is a write-capable "
                f"cluster credential, and this tool is read-only. Unset it "
                f"before running."
            )
    checks["no_write_credentials"] = True


def _read_token() -> Optional[str]:
    """Load the read token. Never from argv.

    First hit wins: PROM_TOKEN_FILE, then PROM_TOKEN. Same order as the other
    llm-d tools. A token passed as a command-line argument is visible in every
    process listing on the host (§13.6), so there is no flag for it.
    """
    path = os.environ.get("PROM_TOKEN_FILE")
    if not path:
        return (os.environ.get("PROM_TOKEN") or "").strip() or None
    p = Path(path).expanduser()
    if not p.exists():
        raise ConfigError(f"PROM_TOKEN_FILE points at a missing file: {p}")
    try:
        return p.read_text().strip()
    except OSError as exc:
        raise ConfigError(f"PROM_TOKEN_FILE is unreadable: {exc}") from exc


# ─────────────────────────────────────────────────────────────────────────────
# §3.3 / §6.3 the invariant harness.
# ─────────────────────────────────────────────────────────────────────────────

_NUMBER = re.compile(r"[-+]?\d[\d_]*\.?\d*(?:[eE][-+]?\d+)?")


def _eval_substituted(expr: str) -> Optional[float]:
    """Evaluate a shown-work string like "41_800_000 * 0.37".

    There is no eval(), exec(), or compile() anywhere in this path. Only the
    four arithmetic operators, parentheses, and numeric literals are
    understood; anything else returns None and the step is reported as
    skipped rather than being trusted. A replay checker that could execute
    arbitrary code would be a far worse problem than the drift it guards
    against — and the strings it reads are assembled from values fetched over
    the network.
    """
    cleaned = expr.strip()
    if not cleaned or not re.fullmatch(r"[0-9_.eE+\-*/() ]+", cleaned):
        return None
    # A bare 'e' or a stray '_' can sneak past the charset check.
    try:
        import ast

        node = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return None

    # The tree is WALKED, not compiled and executed. An earlier version
    # whitelisted the node types and then called eval() on the compiled
    # result, which is safe exactly as long as the whitelist is complete —
    # and a whitelist is a thing people widen. Interpreting four operators
    # by hand is a dozen lines and leaves no code-execution path at all, so
    # the safety no longer depends on a list staying right forever.
    def walk(n: ast.AST) -> Optional[float]:
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant):
            if isinstance(n.value, bool) or not isinstance(
                    n.value, (int, float)):
                return None
            return float(n.value)
        if isinstance(n, ast.UnaryOp):
            operand = walk(n.operand)
            if operand is None:
                return None
            if isinstance(n.op, ast.UAdd):
                return operand
            if isinstance(n.op, ast.USub):
                return -operand
            return None
        if isinstance(n, ast.BinOp):
            left, right = walk(n.left), walk(n.right)
            if left is None or right is None:
                return None
            if isinstance(n.op, ast.Add):
                return left + right
            if isinstance(n.op, ast.Sub):
                return left - right
            if isinstance(n.op, ast.Mult):
                return left * right
            if isinstance(n.op, ast.Div):
                # A zero denominator in shown work is a skipped step, not an
                # inf and not a 0. §3.1: division by zero is never a value.
                if right == 0:
                    return None
                return left / right
            return None
        return None

    try:
        value = walk(node)
    except (ValueError, OverflowError):
        return None
    return None if value is None else float(value)


def replay_check(entry: Any, tolerance: float = REPLAY_TOLERANCE) -> list[dict]:
    """Re-derive every arithmetic step and compare to its stated result.

    A number that does not match its own shown work is a code bug, so the
    caller aborts the whole run (exit 10) rather than emitting a JSON with one
    suspect figure in it. §13.7.

    Steps whose `substituted` string is not plain arithmetic (a labelled
    aggregation, say) are reported as `skipped` rather than silently passing,
    so "0 steps checked" can never look like "0 mismatches".
    """
    findings: list[dict] = []
    for step in getattr(entry, "arithmetic", ()) or ():
        replayed = _eval_substituted(step.substituted)
        if replayed is None:
            findings.append({
                "entry_id": entry.entry_id, "expr": step.expr,
                "status": "skipped",
                "detail": ("substituted form is not plain arithmetic; not "
                           "machine-checkable"),
            })
            continue
        stated = float(step.result)
        if stated == 0.0:
            ok = abs(replayed) < 1e-9
            drift = abs(replayed)
        else:
            drift = abs(replayed - stated) / abs(stated)
            ok = drift <= tolerance
        findings.append({
            "entry_id": entry.entry_id, "expr": step.expr,
            "substituted": step.substituted, "stated": stated,
            "replayed": replayed, "drift": drift,
            "status": "ok" if ok else "mismatch",
        })
    return findings


def assert_invariants(entry: Any, mode: str) -> None:
    """§3.3. The structural checks every entry must survive.

    These are assertions about the SHAPE of an entry, not about the cluster.
    Each one has been a real bug in some observability tool somewhere.
    """
    from detectors.headroom.opportunities.base import DarkEntry  # local: status must not import this

    if isinstance(entry, DarkEntry):
        # I1. A dark entry has no number, in any unit, under any name.
        if entry.recoverable is not None or entry.unit is not None:
            raise ValidationError(
                f"{entry.entry_id}: a dark entry carries a value. This should "
                f"be structurally impossible."
            )
        # I2. A dark entry must say how it was detected and how to fix it.
        if not entry.detection or not entry.fix:
            raise ValidationError(
                f"{entry.entry_id}: a dark entry must carry both a detection "
                f"string and a fix. 'Missing' without 'how we know' and 'what "
                f"to do' is not actionable."
            )
        return

    if entry.status == "suppressed":
        if entry.suppressed_reason == "":
            raise ValidationError(
                f"{entry.entry_id}: suppressed with no reason given.")
        return

    # I3. Units are canonical.
    from detectors.headroom.units import assert_canonical

    assert_canonical(entry.unit)
    for unit in entry.recoverable_secondary:
        assert_canonical(unit)

    # I4. A tier exists for every unit present.
    for unit in entry.all_units():
        if entry.tier_for(unit) is None:
            raise ValidationError(
                f"{entry.entry_id}: unit {unit!r} has no tier. Tiers are per "
                f"unit (§6.4); an untiered number is an unlabelled claim."
            )

    # I5. No dollar figure may ever be `measured`, because the price constant
    #     is speculative and worst_tier() must have degraded it.
    for unit in entry.all_units():
        from detectors.headroom.units import DOLLAR_UNITS

        if unit in DOLLAR_UNITS and entry.tier_for(unit) == "measured":
            raise ValidationError(
                f"{entry.entry_id}: {unit} is tagged 'measured'. No dollar "
                f"figure in this package can be measured — "
                f"usd_per_gpu_hour is a declared public rate, not a "
                f"billing figure, so every chain through it degrades to "
                f"speculative at best."
            )

    # I6. tokens_only mode must not produce a dollar figure at all.
    #
    # Note this checks the MODEL's output, before the writer filters it. A
    # model that computed a dollar figure and relied on the serializer to drop
    # it would still have multiplied by a speculative price constant, which is
    # the thing tokens_only exists to avoid. gpu_seconds is filtered at the
    # writer rather than banned here, because models legitimately compute it
    # as an intermediate.
    if mode == "tokens_only":
        from detectors.headroom.units import DOLLAR_UNITS

        for unit in entry.all_units():
            if unit in DOLLAR_UNITS:
                raise ValidationError(
                    f"{entry.entry_id}: {unit} was computed in tokens_only "
                    f"mode. Dollar units must never be computed there, let "
                    f"alone emitted — and when omitted they are omitted "
                    f"entirely, never set to 0 or null, so a consumer cannot "
                    f"read a zero."
                )

    # I7. Non-measured numbers must carry assumptions.
    headline_tier = entry.tier_for(entry.unit) or entry.tier
    if headline_tier != "measured" and not entry.assumptions:
        raise ValidationError(
            f"{entry.entry_id}: tier is {headline_tier!r} but no assumptions "
            f"are listed. A modeled or speculative number without its "
            f"assumptions is just an unsourced number."
        )

    # I8. An action that changes the cluster must say so, and must say what
    # KIND of change, so a reader can tell "reorder two plugins" from "go read
    # a dashboard".
    #
    # Note what this does NOT check. `action_is_write=True` is the NORMAL case
    # and is not a violation: per §6.1 it means the action changes the cluster
    # and a HUMAN applies it. Reading it as "this package performs a write"
    # would be backwards and would reject every real recommendation in the
    # ledger. The no-writes guarantee is enforced where writes would actually
    # live — the preflight assertions, the single-host allowlist, and the §14.7
    # source scan for write verbs — not by a flag a model sets about itself.
    if entry.action_is_write and not entry.recommended_action:
        raise ValidationError(
            f"{entry.entry_id}: action_is_write is True but recommended_action "
            f"is empty. An entry claiming the fix changes the cluster must say "
            f"what the change is."
        )
    if entry.recommended_action and entry.action_kind == "none":
        raise ValidationError(
            f"{entry.entry_id}: has a recommended_action but action_kind is "
            f"'none'. A reader cannot tell what sort of change is being asked "
            f"for."
        )


def check_headline_unit(entry: Any) -> None:
    """§10.3: headline_unit must be the unit with the BEST tier.

    Checked rather than assumed, because "lead with the strongest claim, not
    the biggest number" is the one presentational rule that a well-meaning
    change could quietly invert.
    """
    from detectors.headroom.units import TIER_ORDER

    units = entry.all_units()
    tiers = {u: entry.tier_for(u) for u in units}
    best = min(
        (t for t in tiers.values() if t in TIER_ORDER),
        key=TIER_ORDER.index, default=None)
    if best is None:
        return
    chosen = entry.tier_for(entry.unit)
    if chosen != best:
        raise ValidationError(
            f"{entry.entry_id}: headline unit {entry.unit!r} is tier "
            f"{chosen!r} but unit(s) {[u for u in units if tiers[u] == best]} "
            f"are {best!r}. The headline must be the best-tier unit."
        )


# ─────────────────────────────────────────────────────────────────────────────
# §10 JSON emission.
# ─────────────────────────────────────────────────────────────────────────────

def _entry_json(entry: Any, rank: Optional[int], score: Optional[float],
                mode: str, state_row: Optional[Any]) -> dict[str, Any]:
    from detectors.headroom.units import DOLLAR_UNITS, GPU_SECOND_UNITS
    from detectors.headroom.windows import age_buckets

    recoverable: dict[str, Any] = {}
    for unit in entry.all_units():
        if mode == "tokens_only" and (unit in DOLLAR_UNITS
                                      or unit in GPU_SECOND_UNITS):
            # §10.3: OMITTED, not null. A consumer must not read a zero.
            continue
        value = entry.recoverable_in(unit)
        if value is None:
            continue
        recoverable[unit] = {"value": value, "tier": entry.tier_for(unit)}

    actionable: dict[str, Any] = {}
    for unit, value in (entry.actionable_secondary or {}).items():
        if mode == "tokens_only" and unit in DOLLAR_UNITS:
            continue
        actionable[unit] = {"value": value, "tier": entry.tier_for(unit)}
    if actionable:
        actionable["note"] = entry.actionable_reason

    age_windows = int(state_row["age_windows"]) if state_row else 0
    observed = int(state_row["observed_windows"]) if state_row else 1

    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "category": entry.category,
        "rank": rank,
        "rank_score": score,
        "headline_unit": entry.unit,
        "recoverable": recoverable,
        "actionable": actionable or None,
        "tier": entry.tier_for(entry.unit),
        "tier_reason": entry.tier_reason,
        "age_windows": age_windows,
        "age_bucket": age_buckets(age_windows),
        "observed_windows": observed,
        "first_seen_window": (
            state_row["first_seen_window_id"] if state_row else None),
        "judgement": (state_row["judgement"] if state_row
                      else "insufficient_coverage"),
        "status": entry.status,
        "assumptions": [a.as_record() for a in entry.assumptions],
        "arithmetic": [s.as_record() for s in entry.arithmetic],
        "guards": [g.as_record() for g in entry.guards],
        "caveats": list(entry.caveats),
        "discount_applied": entry.discount_applied,
        "discount_reason": entry.discount_reason,
        "recommended_action": entry.recommended_action,
        "action_kind": entry.action_kind,
        "action_is_write": entry.action_is_write,
        "how_to_verify": entry.how_to_verify,
        "verify_query": entry.verify_query,
        "context_metrics": entry.context_metrics,
        "model_version": entry.model_version,
    }


def _dark_json(entry: Any, state_row: Optional[Any]) -> dict[str, Any]:
    """§10.3 rule 1: `recoverable` is literally null and NO unit keys exist.

    Not an empty map. Not a map of units to nulls. A single null, so there is
    nowhere for a number to be written and nothing for a consumer to iterate
    looking for one.
    """
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "category": "dark_instrumentation",
        "recoverable": None,
        "tier": None,
        "detection_mode": entry.detection_mode,
        "detection": entry.detection,
        "detection_query": entry.detection_query,
        "series_count": entry.series_count,
        "increase_7d": entry.increase_7d,
        "absent_over_7d": entry.absent_over_7d,
        "metrics": list(entry.metrics),
        "what_we_cannot_see": entry.what_we_cannot_see,
        "why_it_matters": entry.why_it_matters,
        "fix": entry.fix,
        "fix_kind": entry.fix_kind,
        "cost_of_fix": entry.cost_of_fix,
        "blocked_entry_id": entry.blocked_entry_id,
        "highlighted": entry.highlighted,
        "highlight_reason": None,
        # Label-wrapped evidence only. Validated at construction, so a bare
        # float cannot be here — a consumer walking this tree for numbers
        # finds dicts carrying their own caveats instead.
        "context": getattr(entry, "context", {}) or {},
        "caveats": list(entry.caveats),
        "age_windows": int(state_row["age_windows"]) if state_row else 0,
        "observed_windows": int(state_row["observed_windows"]) if state_row else 1,
        "model_version": entry.model_version,
    }


OUTPUT_SCHEMA_VERSION = "3.1"


def build_output(*, rec: Any, ledger: Any, opportunities: list,
                 dark: list, suppressed: list, ranked: list,
                 coverage: dict, cov_summary: dict, warnings: list,
                 mode: str, prom_url: str, pinned: list,
                 weakest: list, provenance: Optional[dict],
                 not_dark: tuple, diff_block: dict,
                 lookback_hours: int, guard_window_days: int,
                 model: Optional[str] = None,
                 skipped: Optional[list] = None,
                 header: Optional[dict] = None,
                 not_recorded: Optional[list] = None) -> dict:
    """Assemble the §10 document. Every §10.3 writer rule is enforced here."""
    from detectors.headroom.units import DOLLAR_UNITS
    from detectors.headroom.windows import window_bounds

    rank_by_id = {e.entry_id: (r, s) for r, e, s in ranked}
    start, end = window_bounds(rec.window_index, rec.window_hours)

    state_rows = {}
    for row in ledger.all_entry_states():
        state_rows[row["entry_id"]] = row

    entries_json = []
    for rank, entry, score in ranked:
        entries_json.append(_entry_json(
            entry, rank, score, mode, state_rows.get(entry.entry_id)))

    dark_json = []
    for entry in dark:
        dark_json.append(_dark_json(entry, state_rows.get(entry.entry_id)))

    suppressed_json = [{
        "entry_id": e.entry_id, "title": e.title, "status": "suppressed",
        "suppressed_reason": e.suppressed_reason,
        "guards": [g.as_record() for g in e.guards],
    } for e in suppressed]

    # Totals. The package computes every number; no consumer does arithmetic.
    tiers: dict[str, int] = {}
    for entry in opportunities:
        t = entry.tier_for(entry.unit) or entry.tier
        tiers[t] = tiers.get(t, 0) + 1

    sum_usd = None
    sum_usd_note = (
        "Omitted in tokens_only mode. No dollar arithmetic is offered.")
    if mode != "tokens_only":
        values = [e.actionable_in("usd/day") for e in opportunities]
        present = [v for v in values if v is not None]
        # No entry with a dollar figure: no total, never a confident $0
        # (issue #19).
        sum_usd = round(sum(present), 2) if present else None
        without = len(values) - len(present)
        sum_usd_note = (
            "This sums the ACTIONABLE figure for each entry, not the notional "
            "one. Every term is tier speculative because the price constant "
            f"is. {without} open entr{'y has' if without == 1 else 'ies have'} no "
            "dollar figure and contribute nothing, and dark, suppressed and "
            "skipped entries are not in it — this total is not a cluster-wide "
            "waste estimate."
            if present else
            "No open entry has a dollar figure, so there is no total. This is "
            "not $0."
        )

    token_values = [e.recoverable_in("tokens/day") for e in opportunities]
    token_present = [v for v in token_values if v is not None]
    sum_tokens = sum(token_present) if token_present else None

    doc = {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        # The shared output header (core.timing): cluster, pool, the one
        # moment asked about, its data day, the run kind, and this pool's
        # traffic block (which EPPs it used, what changed, what to confirm
        # in cluster.yaml, and why). The per-pool runner reads this.
        "header": header,
        "run": {
            "run_id": rec.run_id if hasattr(rec, "run_id") else None,
            "code_version": CODE_VERSION,
            "cost_model_hash": rec.cost_model_hash,
            "query_end": _iso(rec.query_end),
            "started_at": rec.started_at,
            "lookback_hours": lookback_hours,
            "guard_window_days": guard_window_days,
            "mode": mode,
            "invoked_by": rec.invoked_by,
            "prom_url": prom_url,
            "epp_scope": rec.epp_scope,
            "data_trust": rec.data_trust,
            "data_trust_reason": rec.data_trust_reason,
            "tier_cap": rec.tier_cap,
            "stale_endpoints_max": rec.stale_endpoints_max,
            "namespace": promql.get_scope().namespace,
            # The served model is a per-pool fact (pool_facts). It moves to
            # the pool's workspace facts with the cost model (Phase 1 step 8).
            "model": model,
        },
        "window": {
            "window_id": rec.window_id,
            "window_index": rec.window_index,
            "window_hours": rec.window_hours,
            "window_start": _iso(start),
            "window_end": _iso(end),
            # §10.3: never omitted. A caller must never have to guess whether
            # this window counts as evidence.
            "coverage_state": coverage["state"],
            "previous_coverage_state": coverage.get("previous_state"),
            "first_run_in_window": coverage["first_run_in_window"],
            "runs_in_this_window": coverage["run_count"],
            "superseded_this_window": coverage.get("overwrote", False),
            "coverage": {
                "lookback_windows": cov_summary["lookback_windows"],
                "data_windows": cov_summary["data"],
                "gap_windows": cov_summary["gap"],
                "never_run_windows": cov_summary["never_run_windows"],
                "contaminated_windows": cov_summary["contaminated"],
                "sufficient": cov_summary["sufficient"],
                "sufficient_threshold": cov_summary["threshold"],
                "note": (
                    "Only `data` windows are evidence. A gap means nobody ran "
                    "the tool (never_run_windows of them have no row at all, "
                    "for example before the first run); a contaminated window "
                    "means telemetry scraping was broken or replies were "
                    "missing. Neither is a window where a number was low."
                ),
            },
        },
        "entries": entries_json,
        "dark": dark_json,
        "suppressed": suppressed_json,
        # Entries not built this run, with the reason (for example: the
        # pool's EPP rules are stopped). Not measured, and never a zero.
        "skipped": list(skipped or ()),
        # From a snapshot: questions with no saved reply ("reply not
        # recorded"), with what needed each one. Never read as empty or 0.
        "replies_not_recorded": list(not_recorded or ()),
        "not_dark": list(not_dark),
        "warnings": warnings,
        "diff": diff_block,
        "totals": {
            "open_entries": len(opportunities),
            "dark_entries": len(dark_json),
            "suppressed_entries": len(suppressed_json),
            "skipped_entries": len(skipped or ()),
            "replies_not_recorded": len(not_recorded or ()),
            "entries_by_tier": tiers,
            "sum_usd_per_day_actionable": sum_usd,
            "sum_usd_per_day_note": sum_usd_note,
            "sum_tokens_per_day": sum_tokens,
            "sum_tokens_per_day_note": (
                "Only entries whose headline or secondary unit is tokens/day "
                "contribute. Not a cluster total."
            ),
            "fully_measured_entries": tiers.get("measured", 0),
            "fully_measured_note": (
                "While MFU is dark this is expected to be 0. MFU is the best "
                "direct utilization metric; without it every entry models or "
                "infers. That emptiness is itself a finding — see "
                "HL-005-mfu-dark."
            ),
        },
        "provenance": {
            "cost_model_change": provenance,
            "pinned_constants": pinned,
            "weakest_links": weakest,
        },
    }

    # §10.3 rule: sufficient=false MUST be accompanied by a warn-level warning.
    if not cov_summary["sufficient"]:
        if not any(w.get("code") == "insufficient_coverage"
                   for w in doc["warnings"]):
            raise ValidationError(
                "coverage.sufficient is false but no insufficient_coverage "
                "warning was emitted. Thin coverage is a fact the reader "
                "needs, not a detail."
            )

    # §10.3 rule: no field may be named *_days except pinned_constants.age_days.
    _assert_no_day_fields(doc)
    return doc


_DAY_FIELD_ALLOWED = {"age_days", "stale_after_days", "guard_window_days"}

# The thing being banned is day-named AGING, not day-named rates.
#
# `tokens_per_day` and `usd_per_day` are RATES — they describe the cluster's
# throughput and have nothing to do with how the ledger counts observations.
# `age_days` and `last_seen_days` are AGING, and those are the ones that invite
# calendar arithmetic which window keying makes wrong (a week with no runs is
# seven days old and zero windows of evidence; code that divides by 7 gets a
# confident wrong answer). So the check matches the aging vocabulary rather
# than the suffix alone.
_AGING_WORDS = (
    "age", "aging", "since", "elapsed", "last_seen", "last_eval",
    "last_data", "stale", "observed", "streak", "consecutive", "first_seen",
    "closed", "reopened", "gap",
)


def _assert_no_day_fields(node: Any, path: str = "") -> None:
    """§10.3 / §8.5. Day-named aging fields invite calendar arithmetic that
    window keying makes wrong. `pinned_constants[].age_days` is the one
    exception, because it measures how stale a HUMAN's knowledge is rather
    than observing the cluster.
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if (isinstance(key, str) and key.endswith(("_day", "_days"))
                    and key not in _DAY_FIELD_ALLOWED
                    and any(w in key for w in _AGING_WORDS)):
                raise ValidationError(
                    f"output field {path}.{key} is named in days. Every aging "
                    f"field must be *_window or *_windows (§8.5)."
                )
            _assert_no_day_fields(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _assert_no_day_fields(item, f"{path}[{i}]")


# ─────────────────────────────────────────────────────────────────────────────
# `run`
# ─────────────────────────────────────────────────────────────────────────────

def _make_query_fn(at: str, recorder: list) -> Any:
    def query_fn(name: str, pql: str, window: str):
        result = promql.instant_query(name, pql, window, at)
        recorder.append({
            "name": name, "promql": pql, "window": window,
            "is_empty": result.is_empty,
            "samples": list(result.samples),
        })
        return result
    return query_fn


def _dry_run_collect(args: argparse.Namespace, cost: "CostModel",
                     manifest: "Manifest", mode: str) -> None:
    """Walk the real query paths with the HTTP layer captured.

    Mirrors cmd_run's collection order but constructs no Ledger and opens no
    database, so a dry run cannot write a row even by accident. Every model is
    wrapped: with all queries returning EMPTY, a model is entitled to fail --
    we want its queries, not its verdict. Then each model runs again on
    made-up replies held in memory (dry_explore), so the list also holds the
    questions a real run asks after a first value question, past a gate, or
    in a dark branch.
    """
    from detectors.headroom import guards as guards_mod
    from detectors.headroom.context import RunContext
    from detectors.headroom.opportunities import (
        dark_instrumentation, nixl_expiry, prefill_kv_imbalance,
        prefix_placement, request_waste,
    )
    from detectors.headroom.windows import window_id as make_window_id, window_index

    query_end = run_moment(args).at
    window_hours = int(args.window_hours or cost.window_hours)
    widx = window_index(query_end, window_hours)
    wid = make_window_id(widx, window_hours)
    lookback_hours = cost.setting("windows.lookback_hours")
    guard_days = cost.setting("windows.guard_window_days")
    absent_hours = cost.setting("windows.absent_window_hours")

    raw: list[dict] = []
    query_fn = _make_query_fn(_iso(query_end), raw)

    def scalar(name: str, pql: str, window: str = "5m") -> Optional[float]:
        return query_fn(name, pql, window).value

    # The run-level trust probe, then the traffic check's two questions.
    # A live run asks the traffic questions first; here they come second so
    # the older questions keep their places in the printed list (the daily
    # recorder pairs the list with its labels, and records the two traffic
    # questions itself too). Every reply here is empty, so the EPPs stay
    # cluster.yaml's active ones: a dry run lists every question.
    from detectors.headroom import traffic_check as traffic_mod
    dry_traffic = getattr(args, "dry_traffic", None)
    block = core_traffic.result_block(dry_traffic, promql.get_scope().pool_id)
    if block is not None:
        # --traffic-result: the day's own check (the recorder's). The pool's
        # router variables come from its block, as the snapshot run's do.
        promql.set_scope(promql.pool_scope_for(
            promql.get_cluster(), promql.get_scope().pool_id, f"{lookback_hours}h",
            traffic=block, seen=traffic_mod.seen_epps(dry_traffic)), promql.get_cluster())
    try:
        scalar("T0_stale_endpoints", promql.epp_query(
            "max(llm_d_epp_flow_control_stale_endpoints{$EPP_SELECTOR})"))
    except Exception:
        pass
    traffic_mod.ask(query_fn, (dry_traffic or {}).get("form") or "legacy")
    try:
        dcgm = guards_mod.gpus_per_pod_queries(promql.render("$DCGM_SELECTOR"))
    except Exception:
        dcgm = ()
    for name, pql in zip(("T2_dcgm_gpus", "T2_dcgm_pods"), dcgm):
        try:
            query_fn(name, pql, "5m")
        except Exception:
            pass

    sampled = manifest.sampled_metrics
    facts = pool_fact_fns(promql.get_cluster(), promql.get_scope().pool_id)

    def make_ctx(qfn) -> RunContext:
        """A model's context around the query function `qfn`, built as
        cmd_run builds it."""
        def guard_fn(metric: str):
            return guards_mod.check(
                metric, manifest.scope_for(metric), f"{guard_days}d",
                q=lambda pql: qfn(f"G_{metric}", pql, f"{guard_days}d").value,
                manifest=manifest.data, sampled=sampled,
                absent_window=f"{absent_hours}h",
            )
        return RunContext(
            query_fn=qfn, guard_fn=guard_fn, const_fn=cost.const,
            query_end=query_end, window_id=wid, window_index=widx,
            window_hours=window_hours, lookback=f"{lookback_hours}h",
            guard_window=f"{guard_days}d", absent_window=f"{absent_hours}h",
            mode=mode,
            tier_cap=None, tier_fn=cost.tier_of,
            **facts,
        )

    # First each model once, with every reply empty, as this dry run sees
    # them. Each dark model on its own, as cmd_run builds them: in a shared
    # namespace the DCGM one stops (no $DCGM_SELECTOR), and the MFU and
    # predictor ones must still be asked.
    ctx = make_ctx(query_fn)
    models = (prefill_kv_imbalance.run, prefix_placement.run,
              nixl_expiry.run, request_waste.run, *dark_instrumentation.MODELS)
    for run in models:
        try:
            run(ctx)
        except Exception:
            continue
    # With every reply empty, a model stops at its first value question and
    # never takes its dark branch (HL-003's fallback, say). A real run with
    # real replies goes further. So each model runs again on made-up replies
    # (dry_explore), and each question it asks there that is not listed yet
    # is asked here too, once: this dry run's capture answers it empty and
    # sends nothing.
    from detectors.headroom import dry_explore
    asked = {core_replies.normalize_query(r["promql"]) for r in raw}
    for name, pql, window in dry_explore.explore_all(models, make_ctx):
        if core_replies.normalize_query(pql) in asked:
            continue
        asked.add(core_replies.normalize_query(pql))
        try:
            query_fn(name, pql, window)
        except Exception:
            pass


def cmd_run(args: argparse.Namespace) -> int:
    # Imported here so `status`'s module-level imports stay clean of them.
    from datetime import timedelta

    from detectors.headroom import guards as guards_mod
    from detectors.headroom import rank as rank_mod
    from detectors.headroom import report as report_mod
    from detectors.headroom import traffic_check as traffic_mod
    from detectors.headroom.context import RunContext
    from detectors.headroom.opportunities import (
        dark_instrumentation, nixl_expiry, prefill_kv_imbalance,
        prefix_placement, request_waste,
    )
    from detectors.headroom.opportunities.base import DarkEntry
    from detectors.headroom.state import Ledger, RunRecord
    from detectors.headroom.windows import window_bounds, window_id as make_window_id, window_index

    state_dir = Path(args.state or _default_state_dir())
    # Read only here: an old name (ledger.db) is moved only below, once the
    # run is known to write the state (state_names).
    db_path = state_names.db_path(state_dir)
    new_state = False
    if not db_path.exists():
        fresh = not state_dir.exists() or not any(state_dir.iterdir())
        if not fresh or getattr(args, "dry_run", False):
            raise StateError(
                f"no headroom database at {db_path}. Run `init-state` first.")
        # A new pool's own state folder (the per-pool runner gives each pool
        # one). It is set up below, after the environment refusals, so a
        # refused run writes nothing. A folder that already holds other
        # files is never taken over.
        new_state = True

    cost = pool_cost_model()
    # Entries this pool turns off, checked before anything is written.
    turned_off = cost.entries_off()
    known = ({m.ENTRY_ID for m in (prefill_kv_imbalance, prefix_placement,
                                   nixl_expiry, request_waste)}
             | set(dark_instrumentation.ENTRY_IDS))
    unknown_off = sorted(set(turned_off) - known)
    if unknown_off:
        raise ConfigError(
            f"entries_off names no entry this tool builds: {unknown_off}")
    manifest = Manifest.load()
    mode = args.mode or cost.default_mode
    if mode not in ("tokens_only", "tokens_and_dollars"):
        where = ("--mode" if args.mode else
                 "output.default_mode in the pool's cost model "
                 "(cost-models/<pool>.yaml)")
        raise ConfigError(
            f"{where} must be tokens_only or tokens_and_dollars; got {mode!r}")
    mode, price_warning = mode_for_price(mode, cost)

    if getattr(args, "dry_run", False):
        # Intercept BEFORE preflight and before any token is read. A dry run
        # sends no request at all and writes no row.
        from detectors.headroom import promql as promql_mod
        promql_mod.DRY_RUN_CAPTURE = []
        try:
            _dry_run_collect(args, cost, manifest, mode)
        finally:
            captured = list(promql_mod.DRY_RUN_CAPTURE or [])
            promql_mod.DRY_RUN_CAPTURE = None
        for i, call in enumerate(captured, 1):
            print(f"[{i:3d}] {call['promql']}")
        print(f"\n# {len(captured)} queries across the five opportunity models "
              f"plus guards.\n# No socket was opened, no request was sent, and "
              f"no rows were written.", file=sys.stderr)
        if price_warning:
            # The questions listed are the tokens_only run's: say why.
            print(f"# {price_warning['text']}", file=sys.stderr)
        return 0

    snapshot = promql.SNAPSHOT
    run_kind = run_kind_of(args, snapshot)
    whatif = run_kind == "whatif"
    if whatif:
        check_whatif_paths(args, state_dir)
    moment = getattr(args, "moment", None) or run_moment(args, snapshot)
    previous_traffic = read_traffic_previous(args)
    if snapshot is None:
        preflight()
    else:
        # From a snapshot: nothing is sent anywhere, so no PROM_URL and no
        # token are read. The environment refusals still apply.
        preflight_environment(require_prom_url=False)
    scope = promql.get_scope()
    if whatif:
        # Never claims, sets up or changes the real state (see below).
        check_state_pool(state_dir, scope.cluster_id, scope.pool_id)
    else:
        if new_state:
            _init_state(state_dir)
        claim_state_for_pool(state_dir, scope.cluster_id, scope.pool_id)
        _move_old_names(state_dir)
        db_path = state_dir / state_names.DB
    served_model, other_pool_warning = pool_facts(cost)
    if snapshot is None:
        # Read from a file, never from argv, then sent as a Bearer header.
        promql.set_token(_read_token())
    prom_url = (os.environ.get("PROM_URL", "") if snapshot is None
                else f"snapshot:{getattr(args, 'snapshot_id', None) or ''}")

    query_end = moment.at
    window_hours = int(args.window_hours or cost.window_hours)
    widx = window_index(query_end, window_hours)
    wid = make_window_id(widx, window_hours)
    lookback_hours = cost.setting("windows.lookback_hours")
    guard_days = cost.setting("windows.guard_window_days")
    absent_hours = cost.setting("windows.absent_window_hours")

    raw: list[dict] = []
    at_iso = _iso(query_end)
    asked_fn = _make_query_fn(at_iso, raw)
    # From a snapshot, a question with no saved reply is its own result:
    # listed here with what needed it, and never read as empty or zero.
    not_recorded: list[dict] = []
    needed_by = {"now": "run checks"}

    def query_fn(name: str, pql: str, window: str):
        try:
            return asked_fn(name, pql, window)
        except promql.ReplyNotRecordedError as exc:
            not_recorded.append({
                "label": name, "query": pql, "time": at_iso,
                "needed_by": needed_by["now"],
                "reason": exc.reason or "no saved reply for this question and moment",
            })
            raise

    # ── run-level data trust, BEFORE any model runs. §9.5. ───────────────
    def scalar(name: str, pql: str, window: str = "5m") -> Optional[float]:
        return query_fn(name, pql, window).value

    # One traffic check per pool (Ascender A5, A12, C4, C5), before any EPP
    # question: which EPPs serve this pool. `$EPP_SELECTOR` is filled from
    # the EPPs it says to use; when it cannot tell, the pool's EPP rules
    # stop and every EPP question below is skipped.
    traffic_form, traffic_sources = traffic_mod.ask_recorded(query_fn, snapshot, moment.iso)
    traffic_carry = None
    if traffic_form == "pods" and getattr(args, "from_snapshot", None):
        try:
            traffic_carry = core_traffic.day_carry(Path(args.from_snapshot).expanduser())
        except ValueError as exc:
            print(f"the day's traffic carry is not used: {exc}", file=sys.stderr)
    traffic_result = traffic_mod.check(
        promql.get_cluster(), scope.pool_id, traffic_sources,
        previous=previous_traffic, min_share=guards_mod.ACTIVE_EPP_MIN_SHARE,
        form=traffic_form, carry=traffic_carry)
    traffic_block = core_traffic.pool_block(traffic_result, scope.pool_id)
    scope = promql.pool_scope_for(
        promql.get_cluster(), scope.pool_id, f"{lookback_hours}h",
        traffic=traffic_block, seen=traffic_mod.seen_epps(traffic_result))
    promql.set_scope(scope, promql.get_cluster())
    epp_stopped = traffic_mod.stopped(traffic_block)

    if epp_stopped:
        # Not asked: the stale-endpoints gauge is an EPP question.
        stale_max = None
        trust = traffic_mod.trust(traffic_block)
    else:
        stale_q = promql.epp_query(
            "max(llm_d_epp_flow_control_stale_endpoints{$EPP_SELECTOR})")
        stale_missing = False
        try:
            stale_max = scalar("T0_stale_endpoints", stale_q)
        except promql.ReplyNotRecordedError:
            stale_max, stale_missing = None, True
        except QueryError:
            stale_max = None
        trust = guards_mod.classify_data_trust(stale_max)
        if stale_missing:
            trust = {**trust, "reason": (
                "reply not recorded: the snapshot has no saved reply for "
                "llm_d_epp_flow_control_stale_endpoints, so data trust cannot "
                "be confirmed. Treated as degraded, never assumed healthy.")}

    # GPUs per pod (CONVENTIONS §6): measured, compared, never substituted.
    try:
        gpu_q, pod_q = guards_mod.gpus_per_pod_queries(
            promql.render("$DCGM_SELECTOR"))
        gpu_series = scalar("T2_dcgm_gpus", gpu_q)
        gpu_pods = scalar("T2_dcgm_pods", pod_q)
    except ScopeUnavailable:
        gpu_series = gpu_pods = None
    except promql.ReplyNotRecordedError:
        gpu_series = gpu_pods = "not recorded"
    except QueryError:
        gpu_series = gpu_pods = None
    configured_gpus = guards_mod.usable_gpus_per_pod(cost.const("fleet.gpus_per_pod"))
    if gpu_series == "not recorded":
        gpus_warning = {
            "code": "gpus_per_pod_unmeasured", "level": "warn",
            "text": ("Could not measure GPUs per pod from DCGM: reply not "
                     "recorded in the snapshot. "
                     + guards_mod.configured_gpus_text(configured_gpus)),
        }
    else:
        gpus_warning = guards_mod.check_gpus_per_pod(
            gpu_series, gpu_pods, configured_gpus)

    rec = RunRecord(
        window_index=widx, window_hours=window_hours, window_id=wid,
        query_end=query_end, started_at=_iso(_utcnow()), mode=mode,
        lookback_hours=lookback_hours, guard_window_days=guard_days,
        code_version=CODE_VERSION, cost_model_hash=cost.sha256,
        epp_scope=(traffic_mod.stop_reason(traffic_block) if epp_stopped
                   else promql.epp_scope()),
        prom_url=prom_url,
        invoked_by=args.invoked_by, stale_endpoints_max=stale_max,
        data_trust=trust["data_trust"], data_trust_reason=trust["reason"],
        tier_cap=trust["tier_cap"],
    )

    sampled = manifest.sampled_metrics

    def guard_fn(metric: str):
        scope = manifest.scope_for(metric)
        return guards_mod.check(
            metric, scope, f"{guard_days}d",
            q=lambda pql: scalar(f"G_{metric}", pql, f"{guard_days}d"),
            manifest=manifest.data, sampled=sampled,
            absent_window=f"{absent_hours}h",
        )

    # A what-if run works on an in-memory copy of the ledger: it reads the
    # real history and every write goes to the copy, which is dropped at the
    # end. The real state is never used for a what-if, and history never
    # counts one.
    ledger = (Ledger.scratch_copy(None if new_state else db_path) if whatif
              else Ledger(db_path))
    run_id = None
    try:
        run_id = ledger.start_run(rec)
        rec.run_id = run_id  # type: ignore[attr-defined]

        ctx = RunContext(
            query_fn=query_fn, guard_fn=guard_fn, const_fn=cost.const,
            query_end=query_end, window_id=wid, window_index=widx,
            window_hours=window_hours, lookback=f"{lookback_hours}h",
            guard_window=f"{guard_days}d", absent_window=f"{absent_hours}h",
            mode=mode,
            tier_cap=trust["tier_cap"], tier_fn=cost.tier_of,
            **pool_fact_fns(promql.get_cluster(), promql.get_scope().pool_id),
        )

        produced: list[Any] = []
        skipped: list[dict] = []
        builders = [(m.ENTRY_ID, m.run) for m in (
            prefill_kv_imbalance, prefix_placement, nixl_expiry, request_waste)]
        builders += list(zip(dark_instrumentation.ENTRY_IDS,
                             dark_instrumentation.MODELS))
        for entry_id, build in builders:
            if entry_id in turned_off:
                # Not built, not asked, not measured: listed with its reason.
                skipped.append(_turned_off_entry(entry_id, turned_off[entry_id]))
                continue
            needed_by["now"] = entry_id
            try:
                produced.append(build(ctx))
            except (ScopeUnavailable, promql.ReplyNotRecordedError,
                    ValueNotGiven, NoValue) as exc:
                # Skipped, not measured: no row is written for it, so its
                # history neither ages nor closes. Never a zero.
                skipped.append(_skipped_entry(entry_id, exc))
        needed_by["now"] = "run checks"
        if not_recorded:
            # A day with questions missing from its snapshot is not complete
            # evidence: the window is recorded as contaminated, so no entry
            # ages, closes or reopens on it. The entries that were built had
            # every reply they asked for.
            trust = guards_mod.merge_trust(trust, {
                "data_trust": "degraded", "tier_cap": "modeled",
                "blocks_close_out": True,
                "reason": (f"reply not recorded: {len(not_recorded)} "
                           f"question(s) have no saved reply in the snapshot "
                           f"(listed under replies_not_recorded). Missing is "
                           f"not zero."),
            })
            rec.data_trust = trust["data_trust"]
            rec.data_trust_reason = trust["reason"]
            rec.tier_cap = trust["tier_cap"]
            ledger.update_run_trust(run_id, rec)
            # The entries built before the missing reply turned up were
            # built under the earlier cap. Cap them now, the same way the
            # models apply a cap, so no entry of this run outranks it.
            produced = [cap_entry_tiers(e, trust["tier_cap"]) for e in produced]

        # ── §3.3 invariants + §6.3 replay, before anything is written. ───
        replay: list[dict] = []
        for entry in produced:
            assert_invariants(entry, mode)
            if not isinstance(entry, DarkEntry) and entry.status == "open":
                check_headline_unit(entry)
                replay.extend(replay_check(entry))
        bad = [f for f in replay if f["status"] == "mismatch"]
        if bad:
            # The run table allows running/ok/failed/aborted only; the
            # reason goes in its error text.
            ledger.finish_run(run_id, "failed",
                              ("replay_mismatch: " + json.dumps(bad))[:1000])
            for f in bad:
                print(
                    f"REPLAY MISMATCH {f['entry_id']}: {f['expr']} -> "
                    f"shown work gives {f['replayed']!r} but the entry states "
                    f"{f['stated']!r} ({f['drift'] * 100:.3f}% drift, "
                    f"tolerance {REPLAY_TOLERANCE * 100:.1f}%)",
                    file=sys.stderr,
                )
            raise ReplayMismatch(
                f"{len(bad)} arithmetic step(s) do not reproduce their own "
                f"stated result. This is a code bug, not a cluster condition. "
                f"Hard abort: no JSON written."
            )

        opportunities = [e for e in produced
                         if not isinstance(e, DarkEntry) and e.status == "open"]
        suppressed = [e for e in produced
                      if not isinstance(e, DarkEntry) and e.status == "suppressed"]
        dark = [e for e in produced if isinstance(e, DarkEntry)]

        ranked = rank_mod.rank_entries(opportunities)

        # ── write order matters. §8: gaps, then coverage, then rows. ─────
        gaps = ledger.backfill_gaps(widx, window_hours)
        coverage = ledger.record_coverage(run_id, rec, "ok")
        cov_summary = ledger.coverage_summary(window_hours, ending_at=widx)

        close_blocked = trust["blocks_close_out"] or not cov_summary["sufficient"]
        close_reason = (
            trust["reason"] if trust["blocks_close_out"]
            else ("coverage too thin to resolve anything: "
                  f"{cov_summary['data']} of {cov_summary['lookback_windows']} "
                  f"windows have data"))

        rank_by_id = {e.entry_id: (r, s) for r, e, s in ranked}
        for entry in produced:
            r, s = rank_by_id.get(entry.entry_id, (None, None))
            m = ledger.upsert_measurement(run_id, rec, entry, coverage, r, s)
            if isinstance(entry, DarkEntry) and not m["refused"]:
                ledger.record_dark(run_id, rec, entry)
            ledger.update_lifecycle(
                run_id, rec, entry, coverage, rank=r, score=s,
                close_out_blocked=close_blocked,
                close_out_block_reason=close_reason if close_blocked else "",
                # A refused overwrite must not move the live value either.
                measurement_refused=m["refused"],
            )

        pinned = cost.pinned_constants(query_end)
        stale_pinned = ledger.record_pinned_constants(run_id, pinned)
        provenance = ledger.provenance_change(run_id, rec)

        # ── warnings. Every one is printed verbatim by the caller. ───────
        warnings: list[dict] = []
        if trust["data_trust"] != "ok":
            warnings.append({
                "code": "data_trust",
                "level": "warn" if trust["data_trust"] == "degraded" else "error",
                "text": trust["reason"],
            })
        warnings.extend(traffic_mod.warnings(traffic_block, traffic_result))
        if not_recorded:
            warnings.append({
                "code": "reply_not_recorded", "level": "warn",
                "text": (
                    f"{len(not_recorded)} question(s) have no saved reply in "
                    f"the snapshot: "
                    + "; ".join(f"{m['label']} (needed by {m['needed_by']})"
                                for m in not_recorded[:8])
                    + (" ..." if len(not_recorded) > 8 else "")
                    + ". Each is its own result, not an empty reply and not "
                      "a zero."),
            })
        if price_warning:
            warnings.append(price_warning)
        no_dollars = dollars_missing_warning(mode, opportunities)
        if no_dollars:
            warnings.append(no_dollars)
        not_given = pinned_not_given_warning(pinned)
        if not_given:
            warnings.append(not_given)
        for item in skipped:
            warnings.append({"code": "entry_skipped",
                             "level": "info" if item["kind"] == "turned_off" else "warn",
                             "text": f"{item['entry_id']} was skipped: {item['reason']}"})
        if gpus_warning:
            warnings.append(gpus_warning)
        if other_pool_warning:
            warnings.append(other_pool_warning)
        if not cov_summary["sufficient"]:
            warnings.append({
                "code": "insufficient_coverage", "level": "warn",
                "text": (
                    f"Coverage too thin to judge: only {cov_summary['data']} "
                    f"of the last {cov_summary['lookback_windows']} "
                    f"observation windows have usable data "
                    f"({cov_summary['gap']} gaps, "
                    f"{cov_summary['contaminated']} contaminated). Do not "
                    f"describe any entry as solved, improving, or stable. "
                    f"A gap is not a zero."
                ),
            })
        if gaps:
            warnings.append({
                "code": "gaps_backfilled", "level": "info",
                "text": (
                    f"{len(gaps)} observation window(s) with no run were "
                    f"back-filled as gaps: "
                    f"{', '.join(make_window_id(g, window_hours) for g in gaps[:6])}"
                    f"{' ...' if len(gaps) > 6 else ''}. These contribute no "
                    f"evidence. They are not windows where a number was low."
                ),
            })
        if coverage.get("overwrote") and not coverage["first_run_in_window"]:
            warnings.append({
                "code": "window_superseded", "level": "info",
                "text": (
                    f"This is run {coverage['run_count']} in window {wid}. "
                    f"The previous measurement for this window was replaced "
                    f"(last write wins) and archived. No aging or close-out "
                    f"counter advanced: the window still counts once."
                ),
            })
        if not coverage.get("overwrote") and not coverage["first_run_in_window"]:
            warnings.append({
                "code": "overwrite_refused", "level": "warn",
                "text": (
                    f"This run did NOT replace window {wid}'s existing "
                    f"measurement. A less-trusted run may not overwrite good "
                    f"data. The earlier observation stands."
                ),
            })
        for p in stale_pinned:
            warnings.append({
                "code": "pinned_constant_stale", "level": "warn",
                "text": (
                    f"Pinned constant {p['key']} was last human-verified on "
                    f"{p['verified_on']}, {p['age_days']} days ago (limit "
                    f"{p['stale_after_days']}). This tool cannot read the "
                    f"relevant CRD — it is Forbidden — so somebody must "
                    f"re-check it by hand."
                ),
            })
        if provenance:
            warnings.append({
                "code": provenance["kind"], "level": "warn",
                "text": provenance["detail"],
            })
        warnings.extend({
            "code": w["code"],
            "level": "warn" if w["severity"] == "warning" else w["severity"],
            "text": w["text"],
        } for w in rank_mod.guard_rails(ranked))

        diff_block = _build_diff(ledger, rec, opportunities, cov_summary)

        doc = build_output(
            rec=rec, ledger=ledger, opportunities=opportunities, dark=dark,
            suppressed=suppressed, ranked=ranked, coverage=coverage,
            cov_summary=cov_summary, warnings=warnings, mode=mode,
            prom_url=prom_url, pinned=pinned,
            weakest=cost.weakest_links(), provenance=provenance,
            not_dark=dark_instrumentation.not_dark(promql.get_cluster(), promql.get_scope()),
            diff_block=diff_block,
            lookback_hours=lookback_hours, guard_window_days=guard_days,
            model=served_model, skipped=skipped, not_recorded=not_recorded,
            header=output_header(scope, moment, run_kind, traffic_block,
                                 getattr(args, "snapshot_id", None)),
        )

        # §10.3: arithmetic must replay to recoverable[headline_unit].value.
        _assert_headline_replays(doc, produced)

        out_path = _write_json(args, state_dir, doc, wid, run_id, moment)
        if args.raw:
            _write_raw(args.raw, state_dir, raw, wid, run_id, doc["header"])
        if args.report:
            rp = _fill(args.report, wid, run_id, state_dir)
            core_files.atomic_write_text(rp, report_mod.render(doc))
        elif args.out:
            core_files.atomic_write_text(out_path.with_name("report.md"),
                                         report_mod.render(doc))

        ledger.finish_run(run_id, "ok")

        for w in doc["warnings"]:
            print(f"[{w['level']}] {w['text']}", file=sys.stderr)
        # The contract: the LAST line of stdout is the JSON path.
        print(str(out_path))
        return EXIT_OK
    except Exception:
        if run_id is not None:
            try:
                ledger.finish_run(run_id, "error", repr(sys.exc_info()[1]))
            except Exception:
                pass
        raise
    finally:
        ledger.close()


def cap_entry_tiers(entry: Any, cap: Optional[str]) -> Any:
    """An open entry with every tier capped at `cap`, exactly as the models
    apply ctx.tier_cap (only open entries carry a tier that a cap moves).
    Anything else is returned as it is."""
    import dataclasses

    from detectors.headroom.opportunities.base import Opportunity
    from detectors.headroom.units import cap_tier

    if cap is None or not isinstance(entry, Opportunity) or entry.status != "open":
        return entry
    tier_map = {u: cap_tier(t, cap) for u, t in entry.tier_map.items()}
    tier = tier_map.get(entry.unit, cap_tier(entry.tier, cap))
    if tier_map == entry.tier_map and tier == entry.tier:
        return entry
    return dataclasses.replace(entry, tier_map=tier_map, tier=tier)


def _inside(path: Path, folder: Path) -> bool:
    path, folder = path.expanduser().resolve(), folder.expanduser().resolve()
    return path == folder or folder in path.parents


def check_whatif_paths(args: argparse.Namespace, state_dir: Path) -> None:
    """A what-if run writes nothing under --state: not its ledger JSON (so
    --out is required), not a raw file, report or reply file. Refused before
    anything is asked or written."""
    if not args.out:
        raise ConfigError(
            "a what-if run never writes to the real state, and without --out "
            "its output would go there. Pass --out DIR outside the state "
            f"folder {state_dir}.")
    paths = {"--raw": args.raw, "--report": args.report,
             "--record-replies": getattr(args, "record_replies", None)}
    paths["--out"] = str(Path(args.out) / "x")
    for flag, template in paths.items():
        if not template:
            continue
        path = Path(_fill(template, "W", 0, state_dir))
        if _inside(path, state_dir):
            raise ConfigError(
                f"a what-if run never writes to the real state, but {flag} "
                f"{template} is inside the state folder {state_dir}. Write "
                f"it somewhere else.")


def _select_pool(args: argparse.Namespace):
    """(cluster, pool scope) this command runs for: --cluster and --pool.

    Every command that asks a question must name its cluster file: `run`,
    `run --dry-run` and `status` alike. (Until Phase 1 step 14 a dry run
    and `status` fell back to core's test copy of the cluster.)
    """
    path = getattr(args, "cluster", None)
    if not path:
        raise ConfigError(
            f"--cluster is required for {args.command}: the pool's names come "
            "from cluster.yaml. Pass --cluster PATH (and --pool ID when it "
            "declares more than one pool).")
    cluster = promql.load_cluster(path)
    pool_id = promql.pick_pool(cluster, getattr(args, "pool", None), path)
    cost = load_pool_cost_model(cluster, pool_id)
    lookback = f"{cost.setting('windows.lookback_hours')}h"
    return cluster, promql.pool_scope_for(cluster, pool_id, lookback)


def _cost_model_for(args: argparse.Namespace) -> "CostModel":
    """The cost model of the pool a command names (--cluster/--pool), for
    `status`, `show` and `prune`, which need only its window settings."""
    cluster, scope = _select_pool(args)
    return load_pool_cost_model(cluster, scope.pool_id)


def _select_scope(args: argparse.Namespace):
    """The pool scope this command runs for (see _select_pool)."""
    return _select_pool(args)[1]


def cmd_run_recorded(args: argparse.Namespace) -> int:
    """`run`, for the pool named by --cluster/--pool, with --record-replies
    installed around it when asked for.

    The pool's names are selected for this one call and put back afterwards,
    so nothing carries over to another call in the same process. Without
    --record-replies (or with --dry-run) this is exactly cmd_run. With it,
    every query's raw reply or error is written as it returns, so a run that
    fails halfway still leaves every reply it got.
    """
    check_out_folder(args)
    cluster, scope = _select_pool(args)
    with promql.using_scope(scope, cluster):
        return _cmd_run_recorded(args)


def _cmd_run_recorded(args: argparse.Namespace) -> int:
    if getattr(args, "traffic_result", None) and not getattr(args, "dry_run", False):
        raise ConfigError("--traffic-result is for a dry run only (--dry-run)")
    if getattr(args, "dry_run", False):
        if getattr(args, "traffic_result", None):
            try:
                args.dry_traffic = core_traffic.read_traffic_result(
                    Path(args.traffic_result).expanduser())
            except ValueError as exc:
                raise ConfigError(f"--traffic-result: {exc}") from exc
        return cmd_run(args)
    snapshot, args.snapshot_id = open_snapshot(args)
    args.moment = run_moment(args, snapshot)
    whatif = run_kind_of(args, snapshot) == "whatif"
    if whatif:
        check_whatif_paths(args, Path(args.state or _default_state_dir()))
    path = getattr(args, "record_replies", None)
    errors_path = None
    if not path and snapshot is None and not whatif:
        # Every reply and every error is saved as each question returns,
        # in the core reply format, one file per data day in the state.
        replies_dir = Path(args.state or _default_state_dir()) / "replies"
        day = core_timing.folder_name(args.moment.iso)
        path = str(replies_dir / f"{day}.jsonl")
        errors_path = str(replies_dir / f"{day}.errors.jsonl")
    # Each line names the pool it was asked for: --record-pool when given,
    # else the --pool this run is for.
    recorder = (promql.ReplyRecorder(
        path, pool=getattr(args, "record_pool", None)
        or promql.get_scope().pool_id, errors_path=errors_path)
        if path else None)
    promql.set_snapshot(snapshot)
    promql.set_reply_recorder(recorder)
    try:
        return cmd_run(args)
    finally:
        promql.set_reply_recorder(None)
        promql.set_snapshot(None)
        if recorder is not None:
            recorder.close()


def output_header(scope: Any, moment: "core_timing.RunMoment", run_kind: str,
                  traffic: Optional[dict], snapshot_id: Optional[str]) -> dict:
    """core.timing's output header for this pool's run."""
    from detectors.core import CORE_VERSION

    return core_timing.output_header(
        cluster_id=scope.cluster_id, pool_id=scope.pool_id, moment=moment.iso,
        run_kind=run_kind, tool=promql.TOOL,
        versions={"core": CORE_VERSION, "tool": CODE_VERSION},
        traffic=traffic, snapshot_id=snapshot_id)


def check_out_folder(args: argparse.Namespace) -> None:
    """--out is a folder (the shared contract): outputs go to
    DIR/<data day>/. The old path template (a value with a {placeholder} or
    ending in .json) was dropped in Phase 1 step 14. Such a value is
    refused before anything is asked, never taken as a folder name."""
    value = getattr(args, "out", None)
    if value and ("{" in value or value.endswith(".json")):
        raise ConfigError(
            f"--out {value!r} looks like the old path template. --out is a "
            "folder now: outputs go to DIR/<data day>/opportunities.json and "
            "report.md. Pass a folder.")


def mode_for_price(mode: str, cost: "CostModel") -> tuple[str, Optional[dict]]:
    """The run's mode, and a warning when it changed. Headroom shows dollar
    figures only when two values only the owner gives are both given: the
    GPU-hour price and the prefill throughput (every token entry's dollars
    run through it). A
    tokens_and_dollars run on a cost model that leaves either empty, or
    gives one headroom cannot use, runs as tokens_only: no dollar figure is
    built on a missing value, and no total or ranking reads a missing
    figure as a confident $0 (issue #19). It says so; the values are the
    owner's to give."""
    if mode != "tokens_and_dollars":
        return mode, None
    missing = [f"{key} ({why})" for key, why in (
        (PRICE_KEY, price_problem(cost.const(PRICE_KEY))),
        (PREFILL_RATE_KEY, positive_problem(cost.const(PREFILL_RATE_KEY))),
    ) if why]
    if not missing:
        return mode, None
    return "tokens_only", {
        "code": "price_not_given" if missing[0].startswith(PRICE_KEY)
        else "throughput_not_given",
        "level": "warn",
        "text": (f"Asked for tokens_and_dollars, but the pool's cost model has no "
                 f"usable {' or '.join(missing)}. Headroom shows dollar figures only "
                 f"when both are given, so this run is tokens_only: no dollar figure and no GPU-second figure is "
                 f"shown. Give them in cost-models/<pool>.yaml to see them."),
    }


def dollars_missing_warning(mode: str, opportunities: list) -> Optional[dict]:
    """In a tokens_and_dollars run, one warning naming each open entry with
    no dollar figure (HL-002 with no usable fleet.gpus_per_pod, say). Ranking
    goes by dollars, so such an entry ranks last whatever its size, and the
    dollar total leaves it out: say so, never let the order or the total
    read a missing figure as $0 (issue #19)."""
    if mode != "tokens_and_dollars":
        return None
    without = [e.entry_id for e in opportunities if e.actionable_in("usd/day") is None]
    if not without:
        return None
    return {
        "code": "dollars_missing", "level": "warn",
        "text": (f"No dollar figure for {', '.join(without)}: a value it needs is not "
                 f"given (see its caveats). It ranks below every entry with one, "
                 f"whatever its size, and is not in the dollar total. Read its own "
                 f"figure instead."),
    }


def pinned_not_given_warning(pinned: list[dict]) -> Optional[dict]:
    """One warning naming each pinned constant the cost model does not give,
    or gives with no `verified_on` date. Neither is checked for staleness
    or recorded (CostModel.pinned_constants); never a crash (issue #19)."""
    missing = [p["key"] for p in pinned if not p.get("given", True)]
    undated = [p["key"] for p in pinned
               if p.get("given", True) and not p.get("dated", True)]
    if not missing and not undated:
        return None
    parts = []
    if missing:
        parts.append(f"Not given: {', '.join(missing)}. An entry that uses one says it "
                     f"is not known.")
    if undated:
        parts.append(f"Given with no usable verified_on date (YYYY-MM-DD): "
                     f"{', '.join(undated)}. Their age is not known, so they are never "
                     f"flagged as stale.")
    return {
        "code": "pinned_constant_not_given", "level": "warn",
        "text": (f"Pinned constant(s) this tool cannot read, so cannot check either. "
                 f"{' '.join(parts)} Give each, with the date it was checked, in "
                 f"cost-models/<pool>.yaml."),
    }


def _turned_off_entry(entry_id: str, why: str) -> dict:
    """One entry the pool's cost model turns off (`entries_off`)."""
    return {
        "entry_id": entry_id,
        "kind": "turned_off",
        "reason": f"turned off for this pool (cost model entries_off): {why}",
        "note": ("Not built for this pool, so nothing about this entry changed: "
                 "it did not age, close or reopen. This is not a zero."),
    }


def _skipped_entry(entry_id: str, exc: Exception) -> dict:
    """One skipped entry, for the output: why it was not built."""
    from detectors.headroom.errors import EppRulesStopped

    if isinstance(exc, promql.ReplyNotRecordedError):
        kind = "reply_not_recorded"
        reason = (f"reply not recorded: the snapshot has no saved reply for "
                  f"{exc.name} ({exc.promql}) at {exc.at}")
    elif isinstance(exc, ValueNotGiven):
        kind = "value_not_given"
        reason = exc.reason
    elif isinstance(exc, NoValue):
        kind = "no_value"
        reason = str(exc)
    else:
        kind = ("epp_rules_stopped" if isinstance(exc, EppRulesStopped)
                else "scope_unavailable")
        reason = getattr(exc, "reason", None) or str(exc)
    return {
        "entry_id": entry_id,
        "kind": kind,
        "reason": reason,
        "note": ("Not measured this run, so nothing about this entry changed: "
                 "it did not age, close or reopen. This is not a zero."),
    }


def _assert_headline_replays(doc: dict, produced: list) -> None:
    """§10.3: the final arithmetic step must land on the headline value."""
    by_id = {e.entry_id: e for e in produced}
    for entry_json in doc["entries"]:
        entry = by_id[entry_json["entry_id"]]
        steps = getattr(entry, "arithmetic", ())
        if not steps:
            continue
        hu = entry_json["headline_unit"]
        if hu not in entry_json["recoverable"]:
            continue
        stated = entry_json["recoverable"][hu]["value"]
        matching = [s for s in steps if s.unit == hu]
        if not matching:
            continue
        final = matching[-1].result
        if stated == 0:
            ok = abs(final) < 1e-9
        else:
            ok = abs(final - stated) / abs(stated) <= REPLAY_TOLERANCE
        if not ok:
            raise ReplayMismatch(
                f"{entry.entry_id}: the last arithmetic step in {hu} gives "
                f"{final!r} but recoverable[{hu}] is {stated!r}. A headline "
                f"number must be the number its own shown work produces."
            )


def _build_diff(ledger: Any, rec: Any, opportunities: list,
                cov_summary: dict) -> dict:
    """§10.3: previous_data_window must be a window with state='data'.

    If there is none in the retention range, `comparable` is false and
    `changes` is empty. A diff against a gap is not a diff.
    """
    rows = ledger.conn.execute(
        "SELECT * FROM window_coverage WHERE window_hours = ? "
        "AND window_index < ? AND state = 'data' "
        "ORDER BY window_index DESC LIMIT 1",
        (rec.window_hours, rec.window_index),
    ).fetchone()

    superseded = [{
        "entry_id": r["entry_id"], "window_id": rec.window_id,
        "unit": r["old_unit"], "old_value": r["old_value"],
        "old_tier": r["old_tier"], "old_outcome": r["old_outcome"],
        "new_value": _current_value(ledger, rec, r["entry_id"]),
        "superseded_reason": r["superseded_reason"],
        "superseded_detail": r["superseded_detail"],
        "note": (
            "This is our own change, not the cluster's. The replaced number "
            "is kept in measurement_superseded."
        ),
    } for r in ledger.superseded_for_window(rec.window_hours, rec.window_index)]

    if rows is None:
        return {
            "comparable": False,
            "comparable_reason": (
                "No earlier observation window with state='data' exists in "
                "the retention range."
            ),
            "previous_data_window_id": None,
            "windows_between": None,
            "gap_windows_between": 0,
            "contaminated_windows_between": 0,
            "changes": [],
            "superseded": superseded,
            "opened": [e.entry_id for e in opportunities],
            "closed": [], "reopened": [],
            "went_dark": [], "came_back_from_dark": [],
        }

    prev_idx = int(rows["window_index"])
    between = ledger.conn.execute(
        "SELECT state, COUNT(*) n FROM window_coverage WHERE window_hours = ? "
        "AND window_index > ? AND window_index < ? GROUP BY state",
        (rec.window_hours, prev_idx, rec.window_index),
    ).fetchall()
    counts = {r["state"]: int(r["n"]) for r in between}

    changes = []
    for entry in opportunities:
        prev = ledger.conn.execute(
            "SELECT value, unit FROM measurement WHERE window_hours = ? "
            "AND window_index = ? AND entry_id = ? AND outcome = 'measured'",
            (rec.window_hours, prev_idx, entry.entry_id),
        ).fetchone()
        if prev is None or prev["value"] is None:
            continue
        current = entry.recoverable_in(prev["unit"])
        if current is None:
            continue
        old = float(prev["value"])
        delta_pct = ((current - old) / old * 100.0) if old else 0.0
        changes.append({
            "entry_id": entry.entry_id, "unit": prev["unit"],
            "previous": old, "current": current,
            "delta": current - old, "delta_pct": delta_pct,
        })

    # Only THIS run's events. An older `closed` event resurfacing in every
    # subsequent diff would make a one-time transition look recurring.
    this_run = getattr(rec, "run_id", None)
    events = [e for e in ledger.events(limit=200)
              if this_run is None or e["run_id"] == this_run]

    def ids(kind: str) -> list[str]:
        return sorted({e["entry_id"] for e in events
                       if e["event_type"] == kind})

    return {
        "comparable": True,
        "comparable_reason": "",
        "previous_data_window_id": rows["window_id"],
        "windows_between": rec.window_index - prev_idx,
        "gap_windows_between": counts.get("gap", 0),
        "contaminated_windows_between": counts.get("contaminated", 0),
        "changes": changes,
        "superseded": superseded,
        "opened": ids("opened"),
        "closed": ids("closed"),
        "reopened": ids("reopened"),
        "went_dark": ids("went_dark"),
        "came_back_from_dark": ids("came_back_from_dark"),
    }


def _current_value(ledger: Any, rec: Any, entry_id: str) -> Optional[float]:
    row = ledger.conn.execute(
        "SELECT value FROM measurement WHERE window_hours = ? "
        "AND window_index = ? AND entry_id = ?",
        (rec.window_hours, rec.window_index, entry_id),
    ).fetchone()
    return None if row is None else row["value"]


def _fill(template: str, window_id: str, run_id: int,
          state_dir: Optional[Path] = None) -> str:
    """Substitute the path placeholders. An UNRECOGNISED placeholder is an
    error, not a literal directory name.

    Without that check a typo like `{state_dir}/raw.json` silently creates a
    directory literally named `{state_dir}` and the operator never finds the
    file. Failing loudly on an unknown `{...}` token costs nothing and turns a
    silent misfile into an immediate, legible complaint.
    """
    out = (template.replace("{window_id}", window_id)
                   .replace("{run_id}", str(run_id)))
    if state_dir is not None:
        out = out.replace("{state}", str(state_dir))
    leftover = re.findall(r"\{[a-z_]+\}", out)
    if leftover:
        raise ConfigError(
            f"path template {template!r} contains unknown placeholder(s) "
            f"{', '.join(sorted(set(leftover)))}. Supported: {{window_id}}, "
            f"{{run_id}}, {{state}}."
        )
    return out


def _write_json(args: argparse.Namespace, state_dir: Path, doc: dict,
                wid: str, run_id: int,
                moment: Optional["core_timing.RunMoment"] = None) -> Path:
    if args.out:
        # Named by the DATA day asked about, never by the clock; a what-if
        # in DIR/<day>/whatif/ (core.timing.output_dir, the rule all three
        # detectors keep).
        path = core_timing.output_dir(args.out, moment.iso,
                                      run_kind_of(args, promql.SNAPSHOT)) / state_names.OUTPUT
    else:
        # §13.3: ONE file per window. A re-run in the same window overwrites
        # it, which matches last-write-wins in the database.
        path = state_dir / state_names.RUNS / state_names.run_file_name(wid)
    # allow_nan=False, like core_files.atomic_write_json: a bare NaN is not JSON.
    core_files.atomic_write_text(path, json.dumps(doc, indent=2, default=str, allow_nan=False))
    if args.out:
        # A rerun of the day replaces the day's output. Written before the
        # rename, that output has the old name; it is replaced the same way,
        # so the folder never holds two outputs for one day.
        old = path.with_name(state_names.OLD_OUTPUT)
        if old.is_file():
            old.unlink()
    return path


def _write_raw(template: str, state_dir: Path, raw: list,
               wid: str, run_id: int, header: Optional[dict] = None) -> Path:
    """Raw query results, audit only. ONE file per RUN, not per window, so a
    superseded run stays inspectable.
    """
    path = Path(_fill(template, wid, run_id, state_dir))
    payload = json.dumps(
        {"header": header, "window_id": wid, "run_id": run_id, "queries": raw},
        indent=2, default=str).encode()
    if path.suffix == ".gz":
        payload = gzip.compress(payload)
    core_files.atomic_write_bytes(path, payload)
    return path


# ─────────────────────────────────────────────────────────────────────────────
# `status` — advisory only. Executes NO model and writes NO row.
#
# This function imports no module from `opportunities`. §14.6 asserts it, by
# checking that sys.modules is clean after a status call. That is what makes
# "status never measures" structural instead of aspirational.
# ─────────────────────────────────────────────────────────────────────────────

def cmd_status(args: argparse.Namespace) -> int:
    from detectors.headroom.state import Ledger
    from detectors.headroom.windows import (
        CLOSE_CONSECUTIVE_WINDOWS, COVERAGE_LOOKBACK_WINDOWS, window_bounds,
        window_id as make_window_id,
        window_index,
    )

    state_dir = Path(args.state or _default_state_dir())
    db_path = state_names.db_path(state_dir)     # read only: moves nothing
    if not db_path.exists():
        raise StatusError(
            f"no headroom database at {db_path}. Run `init-state`. (This is a "
            f"status failure, not a verdict about whether to run.)"
        )

    try:
        window_hours = int(args.window_hours or _cost_model_for(args).window_hours)
    except ConfigError as exc:
        raise StatusError(f"configuration unreadable: {exc}") from exc

    # A pool named with --cluster/--pool must be the pool this state folder
    # holds, or one pool's coverage and entries would be reported under
    # another pool's name. Read only; status never writes pool.json.
    scope = None
    if args.cluster or args.pool:
        try:
            scope = _select_scope(args)
        except ConfigError as exc:
            raise StatusError(f"configuration unreadable: {exc}") from exc
        check_state_pool(state_dir, scope.cluster_id, scope.pool_id)

    now = _parse_at(args.at) if args.at else _utcnow()
    widx = window_index(now, window_hours)
    wid = make_window_id(widx, window_hours)
    wstart, wend = window_bounds(widx, window_hours)

    ledger = Ledger(db_path)
    try:
        current = ledger.window_row(window_hours, widx)
        # The 7 windows up to now: the current one if a run landed in it,
        # else the 7 before it. A window nobody ran in counts as a gap.
        cov = ledger.coverage_summary(
            window_hours, ending_at=widx if current is not None else widx - 1)
        recent = ledger.conn.execute(
            "SELECT window_id, state, state_reason FROM window_coverage "
            "WHERE window_hours = ? ORDER BY window_index DESC LIMIT ?",
            (window_hours, COVERAGE_LOOKBACK_WINDOWS),
        ).fetchall()
        states = ledger.all_entry_states()
        newest_data = ledger.conn.execute(
            "SELECT MAX(window_index) m FROM window_coverage "
            "WHERE window_hours = ? AND state = 'data'", (window_hours,),
        ).fetchone()
        newest_data_idx = newest_data["m"] if newest_data else None

        open_entries = [s for s in states if s["status"] == "open"]
        dark_entries = [s for s in states if s["status"] == "dark"]
        stale_entries, near_closeout = [], []
        for s in open_entries:
            if (newest_data_idx is not None
                    and s["last_eval_window"] is not None
                    and newest_data_idx - int(s["last_eval_window"])
                    > STALE_AFTER_WINDOWS):
                stale_entries.append(s["entry_id"])
            if (int(s["consecutive_data_windows_below"] or 0)
                    == CLOSE_CONSECUTIVE_WINDOWS - 1):
                near_closeout.append(s["entry_id"])

        last = ledger.last_run()
        blocked_reasons: list[str] = []
        # Anything other than `ok` blocks close-out. Checking only for
        # `untrusted` would have made status DISAGREE with run: a
        # stale-endpoints reading of 1..4 classifies as `degraded`, which
        # sets blocks_close_out=True and caps every entry at `modeled` — and
        # status would have cheerfully reported closeout_blocked: false while
        # a run was in fact blocked. The two commands must read the same
        # verdict, so both go through the trust classification's own answer.
        if last is not None and last["data_trust"] != "ok":
            cap = "speculative" if last["data_trust"] == "untrusted" else "modeled"
            blocked_reasons.append(
                f"the last run's data_trust was `{last['data_trust']}` "
                f"({last['data_trust_reason']}). Close-out is blocked and a "
                f"run now would be capped at {cap}."
            )
        # Thin coverage is a reason TO run, never a block: a run is how
        # coverage recovers. Same as peer-group. It is reported as a note.
        coverage_note = None
        if not cov["sufficient"]:
            coverage_note = (
                f"Coverage is thin: {cov['data']} of the last "
                f"{cov['lookback_windows']} windows have data (threshold "
                f"{cov['threshold']}). Running adds an observation."
            )

        prom: dict[str, Any] = {"checked": False, "reachable": None,
                                "latency_ms": None,
                                "newest_sample_age_s": None, "fresh": None}
        if not args.offline:
            # The same environment refusals as `run` (A11), before any token
            # is read or any request is sent. A refusal exits 23 (blocked).
            preflight_environment(require_prom_url=False)
            if scope is None:
                try:
                    scope = _select_scope(args)
                except ConfigError as exc:
                    raise StatusError(f"configuration unreadable: {exc}") from exc
            with promql.using_scope(scope):
                prom = _status_prom_probe()
            if prom.get("reachable") is False:
                blocked_reasons.append(
                    f"the metrics backend is unreachable "
                    f"({prom.get('error', 'no detail')}). A run would exit "
                    f"{EXIT_PROM_UNREACHABLE}."
                )
            elif prom.get("fresh") is False:
                blocked_reasons.append(
                    f"the metrics backend is reachable but its newest sample "
                    f"is {prom['newest_sample_age_s']:.0f}s old. A run now "
                    f"would likely produce a contaminated window."
                )

        already = current is not None and current["state"] is not None
        runs_here = int(current["run_count"]) if current is not None else 0

        if blocked_reasons:
            recommend, code = "blocked", (
                STATUS_UNREACHABLE if prom.get("reachable") is False
                else STATUS_BLOCKED)
            reason = "A run is blocked because " + " Also, ".join(blocked_reasons)
        elif already:
            recommend, code = "no_new_data", STATUS_NO_NEW_DATA
            reason = (
                f"Window {wid} already has a measurement ({runs_here} run(s) "
                f"landed here, state `{current['state']}`). A run now would "
                f"SUPERSEDE that measurement rather than add an observation. "
                f"Nothing would age and nothing would close."
            )
        else:
            recommend, code = "run", STATUS_RUN
            reason = (
                f"No run has landed in {wid} yet"
                + (", the metrics backend is reachable with fresh data"
                   if prom.get("reachable") else "")
                + ", and close-out is not blocked. A run now would add one "
                  "new observation window."
            )
        if coverage_note:
            reason = reason + " " + coverage_note

        payload = {
            "kind": "status",
            "is_advisory_only": True,
            "measured_anything": False,
            "wrote_anything": False,
            "window_hours": window_hours,
            "current_window": wid,
            "current_window_start": _iso(wstart),
            "current_window_end": _iso(wend),
            "already_measured_this_window": already,
            "current_window_state": (
                current["state"] if current is not None else None),
            "runs_in_current_window": runs_here,
            "coverage": {
                "lookback_windows": cov["lookback_windows"],
                "data": cov["data"], "gap": cov["gap"],
                "contaminated": cov["contaminated"],
                "sufficient": cov["sufficient"],
                "threshold": cov["threshold"],
                "recent": [
                    {"window_id": r["window_id"], "state": r["state"],
                     "reason": r["state_reason"]} for r in recent
                ],
            },
            "open_entries": len(open_entries),
            "stale_entries": stale_entries,
            "near_closeout": near_closeout,
            # Thin coverage still blocks CLOSE-OUT (resolution), just not the run.
            "closeout_blocked": bool(blocked_reasons or coverage_note),
            "closeout_blocked_reason": (
                blocked_reasons[0] if blocked_reasons else coverage_note),
            "dark_entries": len(dark_entries),
            "prometheus": prom,
            # Written, never read. Nothing in this package acts on it.
            "recommend": recommend,
            "recommend_reason": reason,
            "recommend_is_a_hint": (
                "This is a HINT. Nothing in this package acts on it. It does "
                "not start, queue, schedule, or remember a run. `recommend: "
                "run` means a run would be INFORMATIVE, which is a different "
                "thing from a run being WANTED. You are free to ignore it."
            ),
            "exit_code": code,
        }

        if args.json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(_render_status(payload))
        return code
    finally:
        ledger.close()


def _status_prom_probe() -> dict[str, Any]:
    """At most two trivial reads. Neither is an opportunity query.

    `status` checks the same environment refusals as `run` before calling
    this (A11), and the reads go through the same single-host allowlist, so
    it cannot reach anything but the metrics backend.
    """
    import time

    url = os.environ.get("PROM_URL")
    if not url:
        return {"checked": True, "reachable": False,
                "error": "PROM_URL is not set", "latency_ms": None,
                "newest_sample_age_s": None, "fresh": None}
    parsed = urllib.parse.urlparse(url)
    promql.set_allowlist({parsed.netloc})
    base = promql.normalize_prom_url(url)
    out: dict[str, Any] = {"checked": True, "url": url}
    try:
        promql.set_token(_read_token())
    except ConfigError as exc:
        return {**out, "reachable": False, "error": str(exc),
                "latency_ms": None, "newest_sample_age_s": None, "fresh": None}
    started = time.monotonic()
    try:
        # A trivial read on the same endpoint `run` uses. /-/healthy is not
        # exposed by every backend (Thanos Querier behind the OpenShift
        # route returns 503 for it), so it gave false "unreachable" verdicts.
        resp = promql.raw_get(base + "/api/v1/query",
                              params={"query": "vector(1)"}, timeout=5)
        out["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        out["reachable"] = resp.status_code == 200
        if resp.status_code != 200:
            out["error"] = f"HTTP {resp.status_code} from /api/v1/query"
    except Exception as exc:
        out["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        out["reachable"] = False
        out["error"] = str(exc)
        out["newest_sample_age_s"] = None
        out["fresh"] = None
        return out

    try:
        resp = promql.raw_get(
            base + "/api/v1/query",
            params={"query": promql.render("max(timestamp(up{$NAMESPACE_SELECTOR}))")},
            timeout=5)
        rows = resp.json().get("data", {}).get("result", [])
        newest = core_replies.series_value(rows[0]) if rows else None
        if newest is None:
            out["newest_sample_age_s"] = None
            out["fresh"] = None
            out["freshness_note"] = (
                "no `up` series for the namespace — age unknown, not assumed "
                "fresh")
        else:
            age = max(0.0, _utcnow().timestamp() - newest)
            out["newest_sample_age_s"] = age
            out["fresh"] = age < 300
    except Exception as exc:
        out["newest_sample_age_s"] = None
        out["fresh"] = None
        out["freshness_note"] = f"freshness check failed: {exc}"
    return out


def _render_status(p: dict) -> str:
    cov = p["coverage"]
    lines = [
        f"{state_names.TITLE} — status",
        "  (this is a read. nothing was measured and nothing was written.)",
        "",
        "Window",
        f"  window length         {p['window_hours']}h",
        f"  current window        {p['current_window']}  "
        f"({p['current_window_start']} → {p['current_window_end']})",
        f"  measured already?     "
        + ("YES — a run now would SUPERSEDE, not add"
           if p["already_measured_this_window"]
           else "NO — no run has landed in this window yet"),
        "",
        f"Coverage (last {cov['lookback_windows']} windows)",
        f"  with data             {cov['data']}",
        f"  gaps                  {cov['gap']}",
        f"  contaminated          {cov['contaminated']}",
        f"  enough to judge?      "
        f"{'yes' if cov['sufficient'] else 'NO'} "
        f"({cov['data']} vs threshold {cov['threshold']})",
        "",
        "Opportunities",
        f"  open entries          {p['open_entries']}",
        f"  stale entries         {len(p['stale_entries'])}"
        + (f"   ({', '.join(p['stale_entries'])})" if p["stale_entries"] else ""),
        f"  near close-out        {len(p['near_closeout'])}"
        + (f"   ({', '.join(p['near_closeout'])})" if p["near_closeout"] else ""),
        f"  close-out blocked?    {'YES' if p['closeout_blocked'] else 'NO'}",
        f"  dark instrumentation  {p['dark_entries']}",
        "",
        "Prometheus",
    ]
    prom = p["prometheus"]
    if not prom.get("checked"):
        lines.append("  not checked           --offline was given")
    else:
        lines.append(
            f"  reachable             "
            f"{'yes' if prom.get('reachable') else 'NO'}"
            + (f"  ({prom.get('url', '')}, {prom.get('latency_ms')}ms)"
               if prom.get("latency_ms") is not None else ""))
        if prom.get("newest_sample_age_s") is not None:
            lines.append(
                f"  newest sample         "
                f"{prom['newest_sample_age_s']:.0f}s old "
                f"({'fresh' if prom.get('fresh') else 'STALE'})")
        elif prom.get("freshness_note"):
            lines.append(f"  newest sample         {prom['freshness_note']}")
    lines += [
        "",
        f"recommend: {p['recommend']}",
        f"  reason: {p['recommend_reason']}",
        "",
        "This is a HINT. Nothing in this package acts on it. You are free to "
        "ignore it.",
    ]
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# the read-only subcommands
# ─────────────────────────────────────────────────────────────────────────────

def _move_old_names(state_dir: Path) -> None:
    """Move the state folder's files from their old names (ledger.db,
    runs/ledger-<window>.json) to the new ones. Only commands that write the
    state call this; see state_names."""
    moved = state_names.move_old_names(state_dir)
    if moved:
        print(f"[info] Moved {len(moved)} file(s) in {state_dir} to their new names "
              f"({state_names.OLD_DB} -> {state_names.DB}, "
              f"{state_names.RUNS}/{state_names.OLD_RUN_PREFIX}<window>.json -> "
              f"{state_names.RUNS}/{state_names.RUN_PREFIX}<window>.json). "
              "Nothing in them changed.", file=sys.stderr)


def _init_state(state_dir: Path) -> int:
    """Create the state folder and apply schema.sql. Idempotent. Returns
    the number of registered entries."""
    from detectors.headroom.state import Ledger

    for sub in ("", "runs", "raw", "reports", "logs", "backups"):
        (state_dir / sub).mkdir(parents=True, exist_ok=True)
    _move_old_names(state_dir)
    ledger = Ledger.initialize(state_dir / state_names.DB)
    try:
        return len(ledger.known_entry_ids())
    finally:
        ledger.close()


def cmd_init_state(args: argparse.Namespace) -> int:
    state_dir = Path(args.state or _default_state_dir())
    n_registry = _init_state(state_dir)
    print(f"state directory: {state_dir}")
    print(f"database:        {state_dir / state_names.DB}")
    print(f"registered entries: {n_registry}")
    print("init-state is idempotent. Nothing was measured.")
    return EXIT_OK


def cmd_show(args: argparse.Namespace) -> int:
    from detectors.headroom import report as report_mod
    from detectors.headroom.state import Ledger
    from detectors.headroom.windows import window_id as make_window_id, window_index

    state_dir = Path(args.state or _default_state_dir())
    # A window ID holds its own length, so only these two need one: from
    # --window-hours, else the pool's cost model (--cluster/--pool), else
    # none (the newest window of any length).
    window_hours = (int(args.window_hours) if args.window_hours
                    else int(_cost_model_for(args).window_hours)
                    if getattr(args, "cluster", None) else None)

    if args.current_window_id:
        if window_hours is None:
            raise ConfigError("--current-window-id needs the window length: pass "
                              "--window-hours N, or --cluster PATH (and --pool ID) to read "
                              "it from the pool's cost model")
        print(make_window_id(window_index(_utcnow(), window_hours), window_hours))
        return EXIT_OK

    wid = args.window_id
    if wid is None:
        db = state_names.db_path(state_dir)      # read only: moves nothing
        if not db.exists():
            raise StateError(f"no headroom database at {db}")
        ledger = Ledger(db)
        try:
            if window_hours is None:
                row = ledger.conn.execute(
                    "SELECT window_id FROM window_coverage WHERE state = 'data' "
                    "ORDER BY window_index * window_hours DESC, window_hours DESC LIMIT 1",
                ).fetchone()
            else:
                row = ledger.conn.execute(
                    "SELECT window_id FROM window_coverage WHERE window_hours = ? "
                    "AND state = 'data' ORDER BY window_index DESC LIMIT 1",
                    (window_hours,),
                ).fetchone()
        finally:
            ledger.close()
        if row is None:
            raise StateError(
                "no observation window with data exists yet. Run `run` first.")
        wid = row["window_id"]

    doc = json.loads(_stored_run_file(state_dir, wid).read_text())
    if args.report:
        print(report_mod.render(doc))
    else:
        print(json.dumps(doc, indent=2))
    return EXIT_OK


def _stored_run_file(state_dir: Path, wid: str) -> Path:
    """A stored window's output file, or StateError when it is not there."""
    path = state_names.run_file(state_dir, wid)
    if not path.exists():
        raise StateError(
            f"no stored output for {wid} at {path}. The database may still "
            f"hold the window; the JSON file is pruned after 400 windows."
        )
    return path


def cmd_diff(args: argparse.Namespace) -> int:
    """Compare two STORED windows. Pure local read; no Prometheus, no writes."""
    state_dir = Path(args.state or _default_state_dir())
    a, b = (json.loads(_stored_run_file(state_dir, wid).read_text())
            for wid in (args.window_a, args.window_b))

    for doc, name in ((a, args.window_a), (b, args.window_b)):
        if doc["window"]["coverage_state"] != "data":
            print(
                f"REFUSED: {name} has coverage_state "
                f"'{doc['window']['coverage_state']}', not 'data'. A diff "
                f"against a gap or a contaminated window is not a diff.",
                file=sys.stderr)
            return EXIT_STATE
    if a["window"]["window_hours"] != b["window"]["window_hours"]:
        print(
            f"REFUSED: {args.window_a} is a "
            f"{a['window']['window_hours']}h window and {args.window_b} is a "
            f"{b['window']['window_hours']}h window. These live in separate "
            f"namespaces and are never silently compared (§8.2.1).",
            file=sys.stderr)
        return EXIT_STATE

    old = {e["entry_id"]: e for e in a["entries"]}
    new = {e["entry_id"]: e for e in b["entries"]}
    out = {
        "window_a": args.window_a, "window_b": args.window_b,
        "windows_between": (b["window"]["window_index"]
                            - a["window"]["window_index"]),
        "changes": [], "opened": sorted(set(new) - set(old)),
        "closed": sorted(set(old) - set(new)),
        "dark_a": [d["entry_id"] for d in a["dark"]],
        "dark_b": [d["entry_id"] for d in b["dark"]],
    }
    for eid in sorted(set(old) & set(new)):
        unit = new[eid]["headline_unit"]
        if unit not in old[eid]["recoverable"] or unit not in new[eid]["recoverable"]:
            continue
        ov = old[eid]["recoverable"][unit]["value"]
        nv = new[eid]["recoverable"][unit]["value"]
        out["changes"].append({
            "entry_id": eid, "unit": unit, "previous": ov, "current": nv,
            "delta": nv - ov,
            "delta_pct": ((nv - ov) / ov * 100.0) if ov else None,
            "tier_previous": old[eid]["recoverable"][unit]["tier"],
            "tier_current": new[eid]["recoverable"][unit]["tier"],
        })
    print(json.dumps(out, indent=2))
    return EXIT_OK


OUTPUT_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "llm-d headroom opportunities output",
    "type": "object",
    "required": ["schema_version", "run", "window", "entries", "dark",
                 "warnings", "totals"],
    "properties": {
        "schema_version": {"const": OUTPUT_SCHEMA_VERSION},
        "window": {
            "type": "object",
            "required": ["window_id", "window_index", "window_hours",
                         "coverage_state", "coverage"],
            "properties": {
                "coverage_state": {"enum": ["data", "gap", "contaminated"]},
                "coverage": {
                    "type": "object",
                    "required": ["data_windows", "gap_windows",
                                 "contaminated_windows", "sufficient"],
                },
            },
        },
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["entry_id", "headline_unit", "recoverable",
                             "tier", "age_windows"],
                "properties": {
                    "recoverable": {
                        "type": "object",
                        "minProperties": 1,
                        "additionalProperties": {
                            "type": "object",
                            "required": ["value", "tier"],
                            "properties": {
                                "value": {"type": "number"},
                                "tier": {"enum": ["measured", "modeled",
                                                  "speculative"]},
                            },
                        },
                    },
                },
            },
        },
        "dark": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["entry_id", "recoverable", "detection_mode",
                             "fix"],
                "properties": {
                    # The structural guarantee, in the contract: null, and
                    # nothing else is accepted. Not 0, not {}, not a range.
                    "recoverable": {"type": "null"},
                    "tier": {"type": "null"},
                    "detection_mode": {
                        "enum": ["absent", "scraped_but_flat",
                                 "present_unused"]},
                },
            },
        },
        "warnings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["code", "level", "text"],
                "properties": {"level": {"enum": ["info", "warn", "error"]}},
            },
        },
    },
}


def cmd_export_schema(args: argparse.Namespace) -> int:
    print(json.dumps(OUTPUT_JSON_SCHEMA, indent=2))
    return EXIT_OK


def cmd_prune(args: argparse.Namespace) -> int:
    from detectors.headroom.state import Ledger

    state_dir = Path(args.state or _default_state_dir())
    window_hours = int(args.window_hours or _cost_model_for(args).window_hours)
    if args.apply:
        _move_old_names(state_dir)
        db_path = state_dir / state_names.DB
    else:
        db_path = state_names.db_path(state_dir)   # a dry run moves nothing
    ledger = Ledger(db_path)
    try:
        result = ledger.prune(args.keep_windows, window_hours,
                              dry_run=not args.apply)
    finally:
        ledger.close()
    result["dry_run"] = not args.apply
    result["note"] = (
        "Retention is counted in WINDOWS, not days. `prune` is explicit and "
        "never automatic: a tool that silently prunes on a schedule is a "
        "scheduler."
    )
    print(json.dumps(result, indent=2))
    return EXIT_OK


# ─────────────────────────────────────────────────────────────────────────────
# argument parsing
# ─────────────────────────────────────────────────────────────────────────────

def _add_pool_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cluster", metavar="PATH",
                        help="cluster.yaml: the pools and their EPPs")
    parser.add_argument("--pool", metavar="ID",
                        help=("the declared pool to run for (needed when "
                              "cluster.yaml declares more than one)"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m detectors.headroom",
        description=(
            "Headroom: measures and ranks wasted capacity in one llm-d pool. "
            "Read-only. Sends "
            "no inference requests. Ships no scheduler — when to run is the "
            "caller's decision."
        ),
    )
    p.add_argument("--state", help="state directory (default $HEADROOM_STATE)")
    p.add_argument("--window-hours", type=cli_args.at_least(1),
                   help="override the observation window length")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init-state", help="create the state dir and schema")

    r = sub.add_parser("run", help="the measurement")
    r.add_argument("--mode", choices=["tokens_only", "tokens_and_dollars"])
    r.add_argument("--state", default=argparse.SUPPRESS,
                   help="this pool's own state folder (same as the global --state)")
    r.add_argument("--at", metavar="MOMENT",
                   help=("the one moment asked about: ISO-8601 UTC or Unix "
                         "seconds (default: 23:59:59Z of yesterday, or the "
                         "snapshot's moment)"))
    r.add_argument("--out", metavar="DIR",
                   help=("output folder: DIR/<data day>/opportunities.json and "
                         "report.md"))
    r.add_argument("--from-snapshot", dest="from_snapshot", metavar="DIR",
                   help=("answer every question from DIR/replies/*.jsonl. No "
                         "network, no token."))
    r.add_argument("--run-kind", dest="run_kind", choices=core_timing.RUN_KINDS,
                   help="live, snapshot or whatif (default: snapshot with "
                        "--from-snapshot, else live)")
    r.add_argument("--traffic-previous", dest="traffic_previous", metavar="PATH",
                   help=("the previous run's traffic discovery JSON, so a "
                         "change is reported as a change"))
    r.add_argument("--traffic-result", dest="traffic_result", metavar="FILE",
                   help=("with --dry-run only: the day's traffic check result (the "
                         "recorder's, from the day's own replies). The pool's router "
                         "questions follow its block, as the snapshot run's do. A pool "
                         "left out of it asks cluster.yaml's active routers."))
    r.add_argument("--raw", help="raw audit path template, gz if .gz")
    r.add_argument("--report", help="also render the markdown report here")
    r.add_argument("--invoked-by", dest="invoked_by",
                   help="provenance string, e.g. agent:ops-orchestrator")
    r.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help=("print every PromQL query this run would issue, then "
                         "exit. Opens no socket and writes no rows."))
    r.add_argument("--record-replies", dest="record_replies", metavar="PATH",
                   help=("append one JSON line per query (the raw reply or the "
                         "error) to PATH as each query returns. Ignored with "
                         "--dry-run."))
    r.add_argument("--record-pool", dest="record_pool", default=None,
                   metavar="NAME",
                   help="pool name written on each recorded line (default: --pool)")
    _add_pool_args(r)

    s = sub.add_parser("status", help="advisory only; measures nothing")
    s.add_argument("--json", action="store_true")
    s.add_argument("--offline", action="store_true",
                   help="skip the two Prometheus reads entirely")
    s.add_argument("--at", help="evaluate the window as of this instant")
    _add_pool_args(s)

    sh = sub.add_parser("show", help="print a stored window")
    sh.add_argument("window_id", nargs="?")
    sh.add_argument("--report", action="store_true",
                    help="render the markdown report instead of the JSON")
    sh.add_argument("--current-window-id", action="store_true",
                    help="print the current window id and exit (needs --window-hours, "
                         "or --cluster to read it from the pool's cost model)")
    _add_pool_args(sh)

    d = sub.add_parser("diff", help="compare two stored windows")
    d.add_argument("window_a")
    d.add_argument("window_b")

    sub.add_parser("export-schema", help="print the §10 JSON Schema")

    pr = sub.add_parser("prune", help="apply retention; explicit, never auto")
    pr.add_argument("--keep-windows", type=cli_args.at_least(0), default=400)
    pr.add_argument("--apply", action="store_true",
                    help="actually delete; default is a dry run")
    return p


HANDLERS = {
    "init-state": cmd_init_state,
    "run": cmd_run_recorded,
    "status": cmd_status,
    "show": cmd_show,
    "diff": cmd_diff,
    "export-schema": cmd_export_schema,
    "prune": cmd_prune,
}


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    is_status = "status" in argv[:2]

    try:
        reject_scheduler_flags(argv)
    except PreflightError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return STATUS_BLOCKED if is_status else EXIT_PREFLIGHT

    parser = build_parser()
    args = parser.parse_args(argv)
    for attr, default in (("mode", None), ("at", None), ("out", None),
                          ("raw", None), ("report", None),
                          ("invoked_by", None), ("json", False),
                          ("offline", False), ("window_id", None),
                          ("current_window_id", False),
                          ("keep_windows", 400), ("apply", False),
                          ("record_replies", None), ("record_pool", None),
                          ("cluster", None), ("pool", None),
                          ("from_snapshot", None), ("run_kind", None),
                          ("traffic_previous", None)):
        if not hasattr(args, attr):
            setattr(args, attr, default)

    handler = HANDLERS[args.command]
    try:
        return handler(args)
    except PreflightError as exc:
        print(f"PREFLIGHT FAILED: {exc}", file=sys.stderr)
        return STATUS_BLOCKED if args.command == "status" else EXIT_PREFLIGHT
    except (ReplayMismatch,) as exc:
        print(f"ARITHMETIC REPLAY MISMATCH: {exc}", file=sys.stderr)
        return EXIT_REPLAY_MISMATCH
    except PrometheusUnreachable as exc:
        print(f"METRICS BACKEND UNREACHABLE: {exc}", file=sys.stderr)
        print("No run row committed, no window row, no JSON. No ledger is "
              "better than a wrong ledger.", file=sys.stderr)
        return STATUS_UNREACHABLE if args.command == "status" else EXIT_PROM_UNREACHABLE
    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except StatusError as exc:
        print(f"STATUS FAILED: {exc}", file=sys.stderr)
        return STATUS_BROKEN
    except StateError as exc:
        print(f"STATE ERROR: {exc}", file=sys.stderr)
        return STATUS_BROKEN if args.command == "status" else EXIT_STATE
    except ValidationError as exc:
        print(f"INVARIANT VIOLATED: {exc}", file=sys.stderr)
        return EXIT_REPLAY_MISMATCH
    except QueryError as exc:
        print(f"QUERY FAILED: {exc}", file=sys.stderr)
        return STATUS_UNREACHABLE if args.command == "status" else EXIT_PROM_UNREACHABLE
    except LedgerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return STATUS_BROKEN if args.command == "status" else EXIT_CONFIG

