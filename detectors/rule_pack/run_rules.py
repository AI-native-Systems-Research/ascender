#!/usr/bin/env python3
"""llm-d rule pack — a read-only Prometheus health/headroom checker.

One-shot. Subcommands: run, lint, status, plus four that touch local
history files only: history, label, miss, import-history.

Hard properties enforced here rather than merely documented:

  * READ-ONLY. The only outbound code path is an HTTP query to a Prometheus
    read endpoint whose URL path must be on an allowlist. There is no write
    client of any kind, and this file never shells out.
  * NO INFERENCE TRAFFIC. The rule schema has no field that can address a
    model endpoint, and startup refuses to run when an inference-client
    environment variable is set (provider-neutral list).
  * NO SELF-SCHEDULING. No interval option, no repeat mode, no background
    worker, no sleeping poll loop. The process starts when invoked and exits.
  * ABSENT IS NEVER ZERO. A tripped guard yields value null and the literal
    string "not collected". Division by zero is an error, never 0 and never
    inf.

Dependencies: requests, PyYAML, and the shared plumbing in detectors/core
(the Prometheus client, the safety checks, reply records, atomic writes and
time helpers). Nothing else.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import logging
import math
import os
import re
import string
import sys
import time as _time_module
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

try:  # pragma: no cover
    import yaml
except ImportError as exc:  # pragma: no cover
    raise SystemExit("PyYAML is required: pip install -r detectors/rule_pack/requirements.txt") from exc

if __name__ == "__main__":
    # Started as a file (`python3 rule_pack/run_rules.py`). Then Python finds
    # `detectors` wherever the import path says, which may be another
    # checkout's copy of detectors.core. Refuse, and name the one way in.
    sys.exit("run_rules.py: start the rule pack as `python3 -m detectors.rule_pack ...` "
             "from the root of its checkout (the folder that holds detectors/).")

import detectors.core as core_package
from detectors.core import facts as core_facts
from detectors.core import files as core_files
from detectors.core import prom as core_prom
from detectors.core import replies as core_replies
from detectors.core import safety as core_safety
from detectors.core import scope as core_scope
from detectors.core import timing as core_timing
from detectors.core import traffic as core_traffic
from detectors.core import cli_args

SCHEMA_VERSION = "1.0"
SCRIPT_VERSION = "1.0.0"
DEFAULT_EPSILON = 1e-9
RUN_BUDGET_S = 300.0

def pool_model(cluster: core_scope.Cluster, pool_id: str) -> str | None:
    """The model this pool serves: its `model` in cluster.yaml (Phase 1 step
    8), or None when it declares none. Never another pool's."""
    return core_facts.pool_model(cluster, pool_id)


#: Rule fields that are per-pool facts, kept in the workspace (Phase 1 step
#: 8): the alert levels, threshold source and note (rules/fitted.yaml), and
#: the baselines (baselines/<pool>/rule-pack.yaml). A rule file holds none of
#: them: it says what to ask and how to compute.
FITTED_FIELDS = (*core_facts.LEVEL_KEYS, "threshold_source", "threshold_note")
BASELINE_FIELDS = ("baseline", "baseline_by_label", "baseline_date")
WORKSPACE_FIELDS = FITTED_FIELDS + BASELINE_FIELDS

#: Every cluster name (namespace, EPPs, server label) comes from cluster.yaml
#: through detectors/core (scope.py): `--cluster PATH`, and `--pool ID` when it
#: declares more than one pool. Rule files and the two fixed questions below
#: use these variables; $LOOKBACK is filled in per rule, at run time.
CLUSTER_VARIABLES = tuple(v for v in core_scope.VARIABLES if v != "LOOKBACK")

#: The one PromQL expression `status` is permitted to send. Fixed here on
#: purpose: it is not loaded from rules/, so no rule can smuggle itself into
#: the status path. Its scope comes from cluster.yaml (status_freshness_query).
STATUS_FRESHNESS_TEMPLATE = "max(timestamp(up{$NAMESPACE_SELECTOR}))"

#: The three read endpoints. The list lives in detectors/core (prom.py).
ALLOWED_PATHS = core_prom.ALLOWED_PATHS

#: Provider-neutral. The point is not to single out a vendor; it is that this
#: process must have no way to reach a model endpoint, whoever runs it. Vendor
#: API-key names are deliberately NOT listed: an agent's own shell always has
#: one, and refusing on it would stop every scheduled run (Ascender A4).
#: One list for all three detectors, kept in detectors/core (safety.py, A11).
INFERENCE_ENV_PATTERNS = core_safety.INFERENCE_ENV_PATTERNS

#: Write-capable cluster credentials. Same list in all three llm-d tools
#: (CONVENTIONS.md section 2), kept in detectors/core (safety.py). This process
#: reads Prometheus with a read token; a credential that can change the cluster
#: has no business being in its env. Refused when the name is there at all,
#: even with an empty value (A11).
WRITE_CREDENTIAL_ENV_NAMES = core_safety.WRITE_CREDENTIAL_ENV_NAMES

#: Kubernetes client libraries for Python. Refused when one is installed at
#: all, so no code path here could reach the Kubernetes API (A11).
KUBE_MODULES = core_safety.KUBE_MODULES

#: Exit codes, shared with the sibling llm-d tools (CONVENTIONS.md section 9).
#: 1 is Python's crash code and is never returned on purpose. `status` owns
#: 0 and 20-23, a separate range so a wrapper cannot read "status: no new
#: data" as "run: found warnings".
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_SAFETY = 3
EXIT_UNREACHABLE = 4
EXIT_STATE = 5
EXIT_DEGRADED = 6
EXIT_FINDINGS = 7
EXIT_LINT = 8
EXIT_BUDGET = 9
EXIT_STATUS_READY = 0
EXIT_STATUS_NO_NEW_DATA = 20
EXIT_STATUS_UNREACHABLE = 21
EXIT_STATUS_LINT = 22
EXIT_STATUS_SAFETY = 23

LOG = logging.getLogger("llm-d-rule-pack")

VALID_FAMILIES = frozenset({"sanity", "cache", "imbalance", "waste"})
VALID_UNITS = frozenset(
    {
        "ratio",
        "percent",
        "count",
        "rate_per_s",
        "seconds",
        "bytes",
        "factor",
        "tokens_per_s",
    }
)
VALID_CONFIDENCE = frozenset({"high", "medium", "low"})
VALID_GUARD_KINDS = frozenset({"presence", "liveness", "below", "empty"})
VALID_TRIPS_WHEN = frozenset({"nonempty", "empty", "zero", "below"})
#: A rule whose precondition has one of these verdicts is skipped. `stopped`
#: is a rule the pool's scope could not fill (Phase 1 step 7: the traffic
#: check could not tell which EPP serves the pool), so nothing was checked.
FAILISH_VERDICTS = frozenset({"crit", "absent", "error", "stopped", "not_recorded"})
#: A rule whose precondition was not run (verdict `skipped`: fitted off or
#: blind for the pool, parked, or itself skipped) is skipped too, with its
#: own reason: nothing checked that its numbers can be trusted here.
PRECONDITION_SKIPPED = "precondition_skipped"

#: From a snapshot (Phase 1 step 11): a value or guard question of the rule
#: has no saved reply. Its own result, never zero, never empty, never an
#: ordinary error: it is a gap in the recording, not a fact about the pool.
NOT_RECORDED = "not_recorded"
NOT_RECORDED_TEXT = "reply not recorded"

#: skipped_reason of a `stopped` verdict. The first: the traffic check stopped
#: the pool's EPP rules (or the pool has no EPP in use), and the rule asks an
#: EPP question. The second: any other variable the pool cannot fill.
STOP_EPP = "epp_rules_stopped"
STOP_SCOPE = "scope_unavailable"
#: The pool's rules/fitted.yaml has no entry for the rule: nothing says how
#: to judge it here, so it asks nothing (a `stopped` verdict).
STOP_NOT_FITTED = "not_fitted"
#: skipped_reason of a `stopped` verdict whose fitted.yaml entry does not
#: lint (issue #13): its alert levels, threshold source or threshold note
#: (fit_entry_errors lists the checks). Fit entries are written by people
#: and by tools (onboarding, `rules change`, `rules adopt`), so one bad
#: entry stops only that rule and the pool's other rules still run. Errors
#: in the pack's own rule files still fail the whole lint.
STOP_BAD_FIT_ENTRY = "bad_fit_entry"
#: skipped_reason of a `stopped` verdict whose rule file fails a check of
#: the lint at run time (issue #414). In `run` and `run --dry-run` only: the
#: rule asks nothing, and the pool's other rules still run. `lint` (and CI)
#: stay strict and exit 8. A skipped rule asks nothing, so it cannot read
#: outside the pool's scope, which is what L1 and L2 guard. Errors that are
#: not about one rule (a file that does not parse, a duplicate rule ID, a
#: cycle in `requires`) still stop the run.
STOP_RULE_LINT = "rule_lint"
#: The fit codes that stop a rule (verdict `stopped`): nothing says how to
#: judge it here, so no question is asked. `fitted_off` and `fitted_blind`
#: skip instead (verdict `skipped`), with the fitting's why.
STOPPING_FIT_CODES = frozenset({STOP_NOT_FITTED, STOP_BAD_FIT_ENTRY, STOP_RULE_LINT})
#: skipped_reason of a `skipped` verdict: the pool's fitting says off (the
#: metric is missing) or blind (it is there but cannot be trusted).
FITTED_SKIP = {"off": "fitted_off", "blind": "fitted_blind"}

#: Variables that keep a question inside ONE pool when its namespace holds
#: several. $NAMESPACE_SELECTOR alone does not.
POOL_VARIABLES = ("VLLM_SELECTOR", "DCGM_SELECTOR", "EPP_SELECTOR")

BANNED_PREFIXES = {
    "llm_d_router_epp_": "Zero series. Dead-pod debris from another namespace.",
    "llm_d_coordinator_": "Does not exist on this cluster.",
    "llm_d_disagg_sidecar_": "Does not exist on this cluster.",
    "vllm:gpu_cache_usage_perc": "Renamed. Use vllm:kv_cache_usage_perc.",
}

#: vLLM counters that REQUIRE the `_total` suffix when queried, even though
#: the upstream PromQL reference writes the bare logical name. The verified
#: metric index on this cluster has them with `_total`. Do not "fix" the
#: spellings in rules/ back to the upstream doc: the bare name returns
#: nothing, which is an empty result, which absent_over_time will not catch —
#: the rule would quietly measure nothing forever.
TOTAL_REQUIRED_BARE_NAMES = (
    "vllm:prefix_cache_hits",
    "vllm:prefix_cache_queries",
    "vllm:num_preemptions",
    "vllm:prompt_tokens",
    "vllm:generation_tokens",
    "vllm:prompt_tokens_by_source",
    "vllm:prompt_tokens_cached_by_source",
    "vllm:nixl_num_kv_expired_reqs",
    "vllm:nixl_num_notifications_after_expiry",
    "vllm:nixl_num_failed_transfers",
    "vllm:nixl_num_failed_notifications",
)

#: Metric names a rule must never query (CONVENTIONS.md section 4). Matched as
#: whole names, so a longer name that merely starts with one is not caught.
FORBIDDEN_METRIC_NAMES = {
    "vllm:request_success_total": (
        "double counts under prefill/decode disaggregation (each request is "
        "counted on both pods). Use llm_d_epp_request_total."
    ),
    "vllm:request_success": (
        "double counts under prefill/decode disaggregation. Use llm_d_epp_request_total."
    ),
    "vllm:nixl_num_kv_notifications_after_expiry_total": (
        "does not exist on this cluster. The real name has no `_kv_`: "
        "vllm:nixl_num_notifications_after_expiry_total."
    ),
}

#: The counter-exception, enforced in the other direction: this one is a GAUGE
#: with no `_total` suffix. Appending `_total` to it is a lint error.
GAUGE_NO_TOTAL_NAMES = ("vllm:num_requests_waiting_by_reason",)

# GPU metrics (DCGM_*): their `namespace` label is the EXPORTER's namespace,
# not the workload's. The workload's namespace is in `exported_namespace` (pod
# in `exported_pod`, node in `Hostname`). Unscoped, DCGM also returns GPUs
# outside the pool. The filter is $DCGM_SELECTOR, rendered from cluster.yaml
# by detectors/core and never written in a rule file, so a rule cannot grant
# itself a different scope. The linter refuses a DCGM selector without it.

TEMPLATE_VARS = frozenset(
    {
        "value",
        "value_raw",
        "baseline",
        "baseline_date",
        "drift_pct",
        "warn_above",
        "crit_above",
        "warn_below",
        "crit_below",
        "verdict",
        "classification",
        "label",
        "lookback",
    }
)

#: Where a rule's alert levels (warn/crit, expect_zero/expect_nonzero) came
#: from. When a rule has several levels, it is labelled by the weakest one, the
#: same way the ledger labels a number by its weakest input.
#:   measured       - the level is a value counted on this cluster (e.g. pod count)
#:   structural     - a yes/no fact (present or absent, zero or not); nothing to tune
#:   any_occurrence - "above 0": any single event is worth reporting
#:   published      - a standard value from outside this project (cite it)
#:   hand_picked    - a judgment call with no data behind it
THRESHOLD_SOURCES = frozenset(
    {"measured", "structural", "any_occurrence", "published", "hand_picked"}
)
THRESHOLD_SOURCES_NEEDING_NOTE = frozenset({"measured", "published", "hand_picked"})

# Sustained, not spike (CONVENTIONS.md section 6): the level saturation held
# for the busiest 1% of the window, read in 1-minute steps. An instant read
# would let one quiet minute allow a downgrade on a busy day, or one spike
# block it. The pool's scope is filled in when the rules are loaded
# (build_rule); $LOOKBACK by apply_downgrade.
DEFAULT_SATURATION_QUERY = (
    "quantile_over_time(0.99,\n"
    "  max(\n"
    "    llm_d_epp_flow_control_pool_saturation{\n"
    "      $NAMESPACE_SELECTOR,\n"
    "      $EPP_SELECTOR,\n"
    '      stage="effective"\n'
    "    }\n"
    "  )[$LOOKBACK:1m]\n"
    ")"
)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class RuleError(Exception):
    """A per-rule failure. Recorded as that rule's error; the run continues."""

    def __init__(self, reason: str, detail: str, retryable: bool = False) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.retryable = retryable


#: A startup safety check failed. Exit 3 (run/lint) or 23 (status). The one
#: class from detectors/core, so a refusal raised by the shared client is
#: caught here like any other.
SafetyError = core_safety.SafetyError

#: Missing or malformed configuration (no URL, no config file). Exit 2 for
#: run/lint. A SafetyError subclass so every path that refuses on a safety
#: failure also refuses on this; only the exit code differs.
ConfigError = core_safety.ConfigError


class LintError(Exception):
    """Rule validation failed. Exit 8 (run/lint) or 22 (status)."""


class PromUnreachable(Exception):
    """Prometheus did not answer after the configured retries."""


class QueryError(Exception):
    """A single query failed. Becomes a rule-level error.

    `http_status` and `body` are only filled in by the HTTP client, and only
    read by the reply recorder (`--record-replies`).
    """

    def __init__(
        self,
        detail: str,
        retryable: bool = False,
        *,
        http_status: int | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.retryable = retryable
        self.http_status = http_status
        self.body = body


# --------------------------------------------------------------------------- #
# Query results
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Sample:
    labels: Mapping[str, str]
    value: float


@dataclass(frozen=True)
class QueryResult:
    """A parsed Prometheus response. Deliberately dumb: no interpretation."""

    promql: str
    result_type: str
    samples: tuple[Sample, ...]

    @property
    def sample_count(self) -> int:
        return len(self.samples)

    @property
    def scalar(self) -> float:
        """The single value. Raises if the result is not exactly one sample."""
        if len(self.samples) == 0:
            raise RuleError("empty_result", f"query returned no samples: {self.promql}")
        if len(self.samples) > 1:
            labelsets = [dict(s.labels) for s in self.samples]
            raise RuleError(
                "ambiguous_result",
                f"query returned {len(self.samples)} samples but the rule expects "
                f"one. Label sets: {json.dumps(labelsets, sort_keys=True)}",
            )
        value = self.samples[0].value
        if not math.isfinite(value):
            raise RuleError(
                "non_finite", f"query returned a non-finite value {value!r}: {self.promql}"
            )
        return value

    @property
    def summary(self) -> str:
        if self.sample_count == 0:
            return "0 samples"
        if self.sample_count == 1:
            return f"1 sample, value {format_number(self.samples[0].value)}"
        return f"{self.sample_count} samples"


def parse_prom_response(promql: str, body: Mapping[str, Any]) -> QueryResult:
    """Parse a real Prometheus /api/v1/query body into a QueryResult."""
    if body.get("status") != "success":
        raise QueryError(
            f"Prometheus returned status={body.get('status')!r} "
            f"errorType={body.get('errorType')!r}: {body.get('error')!r}"
        )
    data = body.get("data") or {}
    result_type = data.get("resultType", "")
    raw = data.get("result")

    if result_type == "matrix":
        raise RuleError("unexpected_matrix", f"query returned a matrix: {promql}")

    samples: list[Sample] = []
    if result_type == "scalar":
        samples.append(Sample({}, _parse_float(raw[1])))
    elif result_type == "string":
        raise RuleError("unexpected_matrix", f"query returned a string: {promql}")
    elif result_type == "vector":
        for item in raw or []:
            samples.append(Sample(dict(item.get("metric") or {}), _parse_float(item["value"][1])))
    else:
        raise RuleError("unexpected_matrix", f"unknown resultType {result_type!r}: {promql}")

    return QueryResult(promql=promql, result_type=result_type, samples=tuple(samples))


def _parse_float(text: Any) -> float:
    try:
        return float(text)
    except (TypeError, ValueError) as exc:
        raise QueryError(f"could not parse sample value {text!r}") from exc


# --------------------------------------------------------------------------- #
# Reducers. Pure functions over already-fetched values.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ReduceOutcome:
    """Either a value or an error. Never an inf and never a silent zero."""

    value: float | None = None
    error: str | None = None
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def _require(values: Mapping[str, float], *keys: str) -> list[float]:
    missing = [k for k in keys if k not in values]
    if missing:
        raise RuleError(
            "missing_query_key", f"reducer needs query keys {list(keys)}; missing {missing}"
        )
    return [values[k] for k in keys]


def _divide(numerator: float, denominator: float, label: str, extra: str = "") -> ReduceOutcome:
    """The only division in this file. Zero denominator is always an error."""
    if abs(denominator) <= DEFAULT_EPSILON:
        return ReduceOutcome(
            error="zero_denominator",
            detail=(
                f"{label}: denominator = {format_number(denominator)}, so the ratio is "
                f"undefined. Raw: numerator={format_number(numerator)}, "
                f"denominator={format_number(denominator)}." + (f" {extra}" if extra else "")
            ),
        )
    return ReduceOutcome(value=numerator / denominator)


def reduce_ratio(values: Mapping[str, float]) -> ReduceOutcome:
    num, den = _require(values, "numerator", "denominator")
    return _divide(num, den, "ratio")


def reduce_spread(values: Mapping[str, float]) -> ReduceOutcome:
    hi, lo = _require(values, "max", "min")
    return _divide(
        hi,
        lo,
        "spread",
        "A truly idle pod needs a human; see the delta_spread companion rule "
        "for the ratio-free view.",
    )


def reduce_delta_spread(values: Mapping[str, float]) -> ReduceOutcome:
    hi, lo = _require(values, "max", "min")
    return ReduceOutcome(value=hi - lo)


def reduce_cv(values: Mapping[str, float]) -> ReduceOutcome:
    std_dev, mean = _require(values, "std_dev", "mean")
    return _divide(std_dev, mean, "cv")


def reduce_share(values: Mapping[str, float]) -> ReduceOutcome:
    part, whole = _require(values, "part", "whole")
    outcome = _divide(part, whole, "share")
    if not outcome.ok:
        return outcome
    assert outcome.value is not None
    return ReduceOutcome(value=outcome.value * 100.0)


def reduce_sum_increase(values: Mapping[str, float]) -> ReduceOutcome:
    (counter,) = _require(values, "counter")
    return ReduceOutcome(value=counter)


def reduce_passthrough(values: Mapping[str, float]) -> ReduceOutcome:
    (value,) = _require(values, "value")
    return ReduceOutcome(value=value)


def reduce_bucket_fraction(values: Mapping[str, float]) -> ReduceOutcome:
    bucket, total = _require(values, "le_bucket", "total_count")
    return _divide(bucket, total, "bucket_fraction")


REDUCERS: dict[str, Callable[[Mapping[str, float]], ReduceOutcome]] = {
    "ratio": reduce_ratio,
    "spread": reduce_spread,
    "delta_spread": reduce_delta_spread,
    "cv": reduce_cv,
    "share": reduce_share,
    "sum_increase": reduce_sum_increase,
    "passthrough": reduce_passthrough,
    "bucket_fraction": reduce_bucket_fraction,
}

#: `share_by_label` is handled separately: it emits sub-verdicts, not a scalar.
REDUCER_REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "ratio": ("numerator", "denominator"),
    "spread": ("max", "min"),
    "delta_spread": ("max", "min"),
    "cv": ("std_dev", "mean"),
    "share": ("part", "whole"),
    "share_by_label": ("parts", "whole"),
    "sum_increase": ("counter",),
    "passthrough": ("value",),
    "bucket_fraction": ("le_bucket", "total_count"),
}


# --------------------------------------------------------------------------- #
# Formatting. Python's job, so the string in the JSON is the string in the note.
# --------------------------------------------------------------------------- #


def format_number(value: float) -> str:
    if value != value:  # NaN
        return "NaN"
    if value == int(value) and abs(value) < 1e15:
        return f"{int(value):,}"
    return f"{value:.4g}"


def _format_bytes(value: float) -> str:
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    magnitude = float(abs(value))
    index = 0
    while magnitude >= 1024.0 and index < len(units) - 1:
        magnitude /= 1024.0
        index += 1
    sign = "-" if value < 0 else ""
    if index == 0:
        return f"{sign}{magnitude:.0f} B"
    return f"{sign}{magnitude:.1f} {units[index]}"


def format_value(value: float | None, unit: str) -> str:
    """Format a computed value per `unit`. The script never converts units."""
    if value is None:
        return "not collected"
    if not math.isfinite(value):
        return "could not compute"
    if unit == "ratio":
        return f"{value:.3f}"
    if unit == "percent":
        return f"{value:.1f}%"
    if unit == "factor":
        return f"{value:.1f}x"
    if unit == "count":
        return f"{round(value):,}"
    if unit == "rate_per_s":
        return f"{value:.3f}/s"
    if unit == "tokens_per_s":
        return f"{round(value):,} tok/s"
    if unit == "seconds":
        return f"{value:.3f}s"
    if unit == "bytes":
        return _format_bytes(value)
    return format_number(value)


def human_age(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''} ago"
    minutes, _ = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours, rem_min = divmod(minutes, 60)
    if hours < 24:
        if rem_min:
            return f"{hours} hour{'s' if hours != 1 else ''} {rem_min} minute{'s' if rem_min != 1 else ''} ago"
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days, rem_hours = divmod(hours, 24)
    if rem_hours:
        return f"{days} day{'s' if days != 1 else ''} {rem_hours} hour{'s' if rem_hours != 1 else ''} ago"
    return f"{days} day{'s' if days != 1 else ''} ago"


# --------------------------------------------------------------------------- #
# Templating
# --------------------------------------------------------------------------- #


def template_variables(template: str) -> list[str]:
    """Every `{name}` in the template, in order, including dotted forms."""
    found: list[str] = []
    for literal, field_name, spec, conv in string.Formatter().parse(template):
        del literal, spec, conv
        if field_name is not None:
            found.append(field_name)
    return found


class _FlatFormatter(string.Formatter):
    """Treats `{q.numerator}` as the single flat key "q.numerator".

    The default formatter would read the dot as attribute access on an object
    named `q`. The template language here is deliberately flat: `q.` and `c.`
    are namespace prefixes on a key, not attribute paths.
    """

    def get_field(self, field_name: str, args: Any, kwargs: Any) -> tuple[Any, str]:
        if field_name not in kwargs:
            raise RuleError("template_error", f"unknown template variable {{{field_name}}}")
        return kwargs[field_name], field_name


_FORMATTER = _FlatFormatter()


def render_template(template: str, context: Mapping[str, Any]) -> str:
    try:
        rendered = _FORMATTER.vformat(template, (), dict(context))
    except RuleError:
        raise
    except (KeyError, IndexError, ValueError, AttributeError) as exc:
        raise RuleError("template_error", f"template render failed: {exc}") from exc
    return " ".join(rendered.split())


# --------------------------------------------------------------------------- #
# Rule model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Guard:
    kind: str
    query: str
    trips_when: str
    message: str
    threshold: float | None = None
    #: A `threshold` written as a cluster variable ($PREFILL_PODS), kept as
    #: written. A count that should come from the pool is never a number in
    #: a rule file: a fixed one states one cluster's shape. `bind_rule`
    #: fills it per pool; until then `threshold` is None.
    threshold_template: str | None = None

    def trips(self, result: QueryResult) -> bool:
        if self.trips_when == "nonempty":
            return result.sample_count > 0
        if self.trips_when == "empty":
            return result.sample_count == 0
        if self.trips_when == "zero":
            return result.sample_count > 0 and abs(result.scalar) <= DEFAULT_EPSILON
        if self.trips_when == "below":
            # An empty result trips too: a missing count is not a passing count.
            if result.sample_count == 0:
                return True
            assert self.threshold is not None
            return result.scalar < self.threshold
        raise RuleError("guard_error", f"unknown trips_when {self.trips_when!r}")


@dataclass
class Rule:
    id: str
    title: str
    family: str
    unit: str
    confidence: str
    explain: str
    query: str | None = None
    queries: dict[str, str] = field(default_factory=dict)
    compute: str | None = None
    by_label: str | None = None
    guards: tuple[Guard, ...] = ()
    warn_above: float | None = None
    crit_above: float | None = None
    warn_below: float | None = None
    crit_below: float | None = None
    expect_zero: bool = False
    expect_nonzero: bool = False
    epsilon: float = DEFAULT_EPSILON
    baseline: float | None = None
    baseline_by_label: dict[str, float] = field(default_factory=dict)
    baseline_date: str | None = None
    #: Set when the pool's baseline is early (learned from under a week, or
    #: from part of a day): "from 3 day(s)". Shown in the verdict; drift is
    #: judged as usual (owner, 2026-12-09).
    baseline_early: str | None = None
    baseline_drift_warn_pct: float | None = None
    severity_if_saturated_below: str | None = None
    saturation_query: str | None = None
    saturation_threshold: float = 0.60
    corroborate: dict[str, str] = field(default_factory=dict)
    #: Corroborate names whose empty reply means 0, not "not collected"
    #: (tool problem #10). Only for a count over a metric the rule's presence
    #: guard proves is there, such as count(increase(x[1d]) > 0): PromQL
    #: answers "no series" when no series passes the filter. Applied only
    #: after the rule's own value had a sample. Every other empty reply stays
    #: "not collected": missing is never zero.
    corroborate_empty_means_zero: tuple[str, ...] = ()
    explain_absent: str | None = None
    confidence_note: str | None = None
    threshold_source: str | None = None
    threshold_note: str | None = None
    requires: tuple[str, ...] = ()
    lookback: str = "1d"
    timeout_s: int | None = None
    enabled: bool = True
    tags: tuple[str, ...] = ()
    notes: str | None = None
    allow_unscoped_epp: bool = False
    #: IDs this rule had before a rename. A pool's fitting or baselines entry
    #: under an old ID is still read (and reported, so it gets renamed).
    old_ids: tuple[str, ...] = ()
    source_file: str = ""
    #: DEFAULT_SATURATION_QUERY with the pool's scope filled in (bind_rule).
    default_saturation_query: str = DEFAULT_SATURATION_QUERY
    #: Set by bind_rule when the pool's scope cannot fill one of this rule's
    #: value or guard questions: why. Such a rule asks nothing at all.
    unbound_reason: str | None = None
    #: The variables that could not be filled for those questions, without $.
    unbound_variables: tuple[str, ...] = ()
    #: True when that is the EPP stop: a value or guard question uses the EPP
    #: selector (core.scope.uses_epp_selector) and the pool's EPP cannot be named.
    epp_stopped: bool = False
    #: corroborate name -> why that question cannot be asked for this pool.
    #: The rule still runs; that context value is "not asked".
    corroborate_unavailable: dict[str, str] = field(default_factory=dict)
    #: Why the downgrade question cannot be asked for this pool. The raw
    #: severity then stands: failing to confirm low load is not low load.
    saturation_unavailable: str | None = None
    #: From a snapshot: the server-name question had no saved reply, and this
    #: rule's value or guard questions needed it ($DCGM_SELECTOR). The rule
    #: is `not_recorded`, naming that question (servers_not_recorded).
    servers_not_recorded: Any = None
    #: Corroborate names that needed that reply: "reply not recorded".
    corroborate_not_recorded: tuple[str, ...] = ()
    #: Set by fit_rule when the pool's fitting says the rule is not judged:
    #: STOP_NOT_FITTED, or a FITTED_SKIP value. The rule asks nothing.
    fit_code: str | None = None
    #: Why, for the verdict.
    fit_reason: str | None = None
    #: Set by fit_rule when the fitting checks drift (baseline_drift_warn_pct)
    #: but the pool's baselines file has no entry for the rule. Drift is then
    #: unknown (drift_exceeded None), never "no drift". An entry that says
    #: `baseline: null` on purpose is not this.
    baseline_missing: bool = False

    # -- query inventory ---------------------------------------------------- #

    def value_queries(self) -> dict[str, str]:
        if self.query is not None:
            return {"value": self.query}
        return dict(self.queries)

    def guard_queries(self) -> list[str]:
        return [g.query for g in self.guards]

    def all_queries_including_guards_and_corroborate(self) -> list[str]:
        out = list(self.value_queries().values())
        out.extend(self.guard_queries())
        out.extend(self.corroborate.values())
        if self.severity_if_saturated_below == "downgrade":
            out.append(self.saturation_query or self.default_saturation_query)
        return out

    def has_thresholds(self) -> bool:
        """True when the rule can say pass-or-fail about its own number.

        A drift band deliberately does NOT count: 3.1 states that
        `baseline_drift_warn_pct` "does not change severity; it sets
        drift_exceeded: true". Drift is a separate, parallel signal, which is
        why 8's prioritization lists `drift_exceeded` as its own tier.
        """
        if any(
            v is not None
            for v in (self.warn_above, self.crit_above, self.warn_below, self.crit_below)
        ):
            return True
        return bool(self.expect_zero or self.expect_nonzero)

    def thresholds_dict(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for name in ("warn_above", "crit_above", "warn_below", "crit_below"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out


def _as_float(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LintError(f"{where}: expected a number, got {value!r}")
    return float(value)


def build_guard(raw: Mapping[str, Any], rule_id: str, index: int) -> Guard:
    where = f"rule {rule_id!r} guard[{index}]"
    kind = raw.get("kind", "presence")
    if kind not in VALID_GUARD_KINDS:
        raise LintError(f"{where}: kind must be one of {sorted(VALID_GUARD_KINDS)}, got {kind!r}")
    query = raw.get("query")
    if not isinstance(query, str) or not query.strip():
        raise LintError(f"{where}: `query` is required and must be a non-empty string")
    trips_when = raw.get("trips_when")
    if trips_when is None:
        trips_when = "below" if kind == "below" else "nonempty"
    if trips_when not in VALID_TRIPS_WHEN:
        raise LintError(
            f"{where}: trips_when must be one of {sorted(VALID_TRIPS_WHEN)}, got {trips_when!r}"
        )
    threshold = raw.get("threshold")
    template = None
    if isinstance(threshold, str) and "$" in threshold:
        # A count the pool declares, not a number of this rule's own.
        template = threshold.strip()
        for name in core_scope.variables_in(template):
            if name not in core_scope.VARIABLES:
                raise LintError(f"{where}.threshold: unknown variable ${name}")
        threshold = None
    elif trips_when == "below":
        if threshold is None:
            raise LintError(f"{where}: trips_when 'below' requires `threshold`")
        threshold = _as_float(threshold, where + ".threshold")
    elif threshold is not None:
        threshold = _as_float(threshold, where + ".threshold")
    message = raw.get("message") or f"guard tripped on {query.strip().splitlines()[0]}"
    return Guard(
        kind=kind,
        query=query.strip(),
        trips_when=trips_when,
        message=" ".join(str(message).split()),
        threshold=threshold,
        threshold_template=template,
    )


def render_names(text: str, scope: core_scope.PoolScope) -> str:
    """Fill every cluster variable ($VLLM_SELECTOR, $NAMESPACE, ...) from the
    pool's scope (detectors/core, scope.py). $LOOKBACK is left as written:
    each rule fills it at run time. An unknown variable, or one this pool
    cannot render, raises a core_scope.ScopeError."""
    keep = replace(
        scope,
        values={**scope.values, "LOOKBACK": "$LOOKBACK"},
        unavailable={k: v for k, v in scope.unavailable.items() if k != "LOOKBACK"},
    )
    return core_scope.substitute(text, keep)


def render_words(text: str, scope: core_scope.PoolScope) -> str:
    """Fill the cluster variables in plain words (a title, an explain text,
    a guard message). A variable this pool cannot render is left as written
    (`$EPP_ACTIVE`): words never decide what is asked, so they never stop a
    rule. An unknown variable still raises."""
    keep = replace(
        scope,
        values={
            **scope.values,
            **{k: f"${k}" for k in scope.unavailable},
            "LOOKBACK": "$LOOKBACK",
        },
        unavailable={},
    )
    return core_scope.substitute(text, keep)


def status_freshness_query(scope: core_scope.PoolScope) -> str:
    """STATUS_FRESHNESS_TEMPLATE for this pool."""
    return render_names(STATUS_FRESHNESS_TEMPLATE, scope)


def build_rule(
    raw: Mapping[str, Any], source_file: str, *, scope: core_scope.PoolScope | None = None
) -> Rule:
    """One rule from its parsed YAML: the template, as written. `scope` fills
    the pool's names into the default saturation query only (for tests that
    build one rule by hand). A run's rules are filled in by load_rules, one
    question at a time (bind_rule)."""
    rule = build_rule_template(raw, source_file)
    if scope is None:
        return rule
    try:
        return replace(
            rule, default_saturation_query=render_names(DEFAULT_SATURATION_QUERY, scope)
        )
    except core_scope.VariableUnavailable as exc:
        return replace(rule, saturation_unavailable=str(exc))


#: A baseline_by_label key that stands for every other EPP cluster.yaml
#: declares for the pool (other_epps). So no rule file names a spare EPP.
OTHER_EPPS_KEY = "_other_declared_epps"


def other_epps(cluster: core_scope.Cluster, scope: core_scope.PoolScope) -> list[str]:
    """The pool's declared EPPs that are not in use today, in cluster.yaml
    order: spare and retired ones, and an active one traffic moved off.
    With no EPP in use (the EPP rules are stopped), cluster.yaml's active
    EPPs are left out too: nothing says they should be at zero."""
    in_use = set(scope.epps) or {e.name for e in cluster.active_epps(scope.pool_id)}
    return [e.name for e in cluster.epps_for(scope.pool_id) if e.name not in in_use]


def bind_rule(
    rule: Rule, scope: core_scope.PoolScope, *, other_epps: Sequence[str] | None = None
) -> Rule:
    """The rule as this pool runs it: every cluster variable filled in from
    the pool's scope (detectors/core, scope.py), one field at a time.

    A question is filled on its own, so one variable this pool cannot render
    never stops another rule:

    - a value or guard question that cannot be filled: the rule asks nothing
      (`unbound_reason`); its verdict says why;
    - a corroborate question: that one value is "not asked", with the reason;
    - the downgrade question: the downgrade cannot run, so the raw severity
      stands (`saturation_unavailable`).

    Words (title, explain, messages) and baseline label keys are filled where
    they can be. A baseline key this pool cannot fill is dropped: with no
    known EPP there is no baseline for it. The key OTHER_EPPS_KEY becomes one
    key per name in `other_epps` (the pool's other declared EPPs, from
    cluster.yaml); without that list it is dropped. An unknown variable is a
    LintError.
    """
    unavailable: list[core_scope.VariableUnavailable] = []

    def question(text: str) -> str:
        if scope.shared_namespace:
            # Two pools share this namespace. A selector with only
            # $NAMESPACE_SELECTOR would read both pools' series.
            for sel in core_scope.iter_selectors(text):
                block = sel.matchers or ""
                if core_scope.uses_variable(block, "NAMESPACE_SELECTOR") and not any(
                    core_scope.uses_variable(block, v) for v in POOL_VARIABLES
                ):
                    unavailable.append(core_scope.VariableUnavailable(
                        "NAMESPACE_SELECTOR",
                        f"namespace {scope.namespace} holds several pools, and "
                        f"{sel.name or 'a selector'} here is scoped by the namespace only, "
                        f"so it would read every pool there, not only {scope.pool_id}",
                    ))
                    return text
        try:
            return render_names(text, scope)
        except core_scope.VariableUnavailable as exc:
            unavailable.append(exc)
            return text
        except core_scope.ScopeError as exc:
            raise LintError(f"rule {rule.id!r}: {exc}") from exc

    def words(text: str | None) -> str | None:
        if text is None:
            return None
        try:
            return render_words(text, scope)
        except core_scope.ScopeError as exc:
            raise LintError(f"rule {rule.id!r}: {exc}") from exc

    query = question(rule.query) if rule.query is not None else None
    queries = {k: question(v) for k, v in rule.queries.items()}
    def guard_threshold(g: Guard) -> float | None:
        """A threshold written as a variable, filled from the pool. A pool
        that does not declare the count cannot be asked this guard, so it
        joins `unavailable` like any other unrenderable question."""
        if g.threshold_template is None:
            return g.threshold
        try:
            filled = render_names(g.threshold_template, scope)
        except core_scope.VariableUnavailable as exc:
            unavailable.append(exc)
            return None
        except core_scope.ScopeError as exc:
            raise LintError(f"rule {rule.id!r}: {exc}") from exc
        try:
            return float(filled)
        except ValueError:
            raise LintError(
                f"rule {rule.id!r}: guard threshold {g.threshold_template} filled in as "
                f"{filled!r}, which is not a number") from None

    guards = tuple(
        replace(g, query=question(g.query), message=words(g.message) or "",
                threshold=guard_threshold(g))
        for g in rule.guards
    )
    unbound = list(unavailable)

    corroborate: dict[str, str] = {}
    corroborate_unavailable: dict[str, str] = {}
    for name, text in rule.corroborate.items():
        unavailable.clear()
        corroborate[name] = question(text)
        if unavailable:
            corroborate_unavailable[name] = str(unavailable[0])

    saturation_unavailable = None
    unavailable.clear()
    saturation_query = question(rule.saturation_query) if rule.saturation_query else None
    default_saturation_query = question(rule.default_saturation_query)
    if rule.severity_if_saturated_below == "downgrade":
        used = rule.saturation_query or rule.default_saturation_query
        problems = [e for e in unavailable if core_scope.uses_variable(used, e.name)]
        if problems:
            saturation_unavailable = str(problems[0])

    baseline_by_label: dict[str, float | None] = {}
    for key, value in rule.baseline_by_label.items():
        if key == OTHER_EPPS_KEY:
            for name in other_epps or ():
                baseline_by_label.setdefault(name, value)
            continue
        if key.strip() == "$EPP_ACTIVE" and len(scope.epps) > 1:
            # Several EPPs in use (a split, or a main router with others
            # that also carried traffic): each is an expected label, and
            # "a,b" is no label at all. The main router (the traffic check's
            # primary_epp, when one carried at least its min_share) carries
            # the baseline; the others are expected, with no baseline.
            primary = getattr(scope, "primary_epp", None)
            if primary in scope.epps:
                baseline_by_label[primary] = value
            for name in scope.epps:
                baseline_by_label.setdefault(name, None)
            continue
        try:
            baseline_by_label[render_names(key, scope)] = value
        except core_scope.VariableUnavailable:
            continue
        except core_scope.ScopeError as exc:
            raise LintError(f"rule {rule.id!r}: {exc}") from exc

    names: list[str] = []
    for exc in unbound:
        if exc.name not in names:
            names.append(exc.name)
    # The EPP stop is decided by reading the questions (Phase 1 step 7): a
    # value or guard question that uses $EPP_SELECTOR or $EPP_ACTIVE, for a
    # pool whose EPP cannot be named.
    asked = list(rule.value_queries().values()) + [g.query for g in rule.guards]
    epp_stopped = bool(unbound) and "EPP_SELECTOR" in scope.unavailable and any(
        core_scope.uses_epp_selector(q) for q in asked
    )
    if epp_stopped:
        first = next(e for e in unbound if e.name in ("EPP_SELECTOR", "EPP_ACTIVE"))
        unbound = [first] + [e for e in unbound if e is not first]
    return replace(
        rule,
        title=words(rule.title) or "",
        explain=words(rule.explain) or "",
        explain_absent=words(rule.explain_absent),
        confidence_note=words(rule.confidence_note),
        threshold_note=words(rule.threshold_note),
        notes=words(rule.notes),
        query=query,
        queries=queries,
        guards=guards,
        corroborate=corroborate,
        saturation_query=saturation_query,
        default_saturation_query=default_saturation_query,
        baseline_by_label=baseline_by_label,
        unbound_reason=str(unbound[0]) if unbound else None,
        unbound_variables=tuple(names),
        epp_stopped=epp_stopped,
        corroborate_unavailable=corroborate_unavailable,
        saturation_unavailable=saturation_unavailable,
    )


def build_rule_template(raw: Mapping[str, Any], source_file: str) -> Rule:
    """One rule from its parsed YAML, as written: variables not filled in."""
    if not isinstance(raw, Mapping):
        raise LintError(f"{source_file}: every rule must be a mapping, got {type(raw).__name__}")
    rule_id = raw.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise LintError(f"{source_file}: every rule needs a string `id`")
    where = f"rule {rule_id!r}"

    for required in ("title", "family", "unit", "confidence", "explain"):
        if required not in raw:
            raise LintError(f"{where}: missing required field `{required}`")

    family = raw["family"]
    if family not in VALID_FAMILIES:
        raise LintError(f"{where}: family must be one of {sorted(VALID_FAMILIES)}, got {family!r}")
    unit = raw["unit"]
    if unit not in VALID_UNITS:
        raise LintError(f"{where}: unit must be one of {sorted(VALID_UNITS)}, got {unit!r}")
    confidence = raw["confidence"]
    if confidence not in VALID_CONFIDENCE:
        raise LintError(
            f"{where}: confidence must be one of {sorted(VALID_CONFIDENCE)}, got {confidence!r}"
        )

    guards_raw: list[Mapping[str, Any]] = []
    if "guard" in raw:
        # Sugar for a single presence guard.
        guards_raw.append({"kind": "presence", "query": raw["guard"], "trips_when": "nonempty"})
    for item in raw.get("guards") or []:
        guards_raw.append(item)
    guards = tuple(build_guard(g, rule_id, i) for i, g in enumerate(guards_raw))

    queries = {}
    for key, value in (raw.get("queries") or {}).items():
        if not isinstance(value, str):
            raise LintError(f"{where}: queries[{key!r}] must be a string")
        queries[str(key)] = value.strip()

    corroborate = {}
    for key, value in (raw.get("corroborate") or {}).items():
        if not isinstance(value, str):
            raise LintError(f"{where}: corroborate[{key!r}] must be a string")
        corroborate[str(key)] = value.strip()

    baseline_by_label = {}
    for key, value in (raw.get("baseline_by_label") or {}).items():
        baseline_by_label[str(key)] = _as_float(value, f"{where}.baseline_by_label[{key!r}]")

    severity = raw.get("severity_if_saturated_below")
    if severity is not None and severity not in {"downgrade", "none"}:
        raise LintError(
            f"{where}: severity_if_saturated_below must be 'downgrade' or 'none', got {severity!r}"
        )

    requires = tuple(str(r) for r in (raw.get("requires") or []))
    tags = tuple(str(t) for t in (raw.get("tags") or []))

    known_fields = {
        "id",
        "title",
        "family",
        "query",
        "queries",
        "compute",
        "by_label",
        "unit",
        "guard",
        "guards",
        "warn_above",
        "crit_above",
        "warn_below",
        "crit_below",
        "expect_zero",
        "expect_nonzero",
        "epsilon",
        "baseline",
        "baseline_by_label",
        "baseline_date",
        "baseline_drift_warn_pct",
        "severity_if_saturated_below",
        "saturation_query",
        "saturation_threshold",
        "corroborate",
        "corroborate_empty_means_zero",
        "explain",
        "explain_absent",
        "confidence",
        "confidence_note",
        "threshold_source",
        "threshold_note",
        "requires",
        "lookback",
        "timeout_s",
        "enabled",
        "tags",
        "notes",
        "allow_unscoped_epp",
        "old_ids",
    }
    unknown = sorted(set(raw) - known_fields)
    if unknown:
        raise LintError(f"{where}: unknown field(s) {unknown}")

    def opt_float(name: str) -> float | None:
        if raw.get(name) is None:
            return None
        return _as_float(raw[name], f"{where}.{name}")

    query_text = raw.get("query")
    if query_text is not None and not isinstance(query_text, str):
        raise LintError(f"{where}: `query` must be a string")

    return Rule(
        id=rule_id,
        title=str(raw["title"]),
        family=family,
        unit=unit,
        confidence=confidence,
        explain=str(raw["explain"]),
        query=query_text.strip() if isinstance(query_text, str) else None,
        queries=queries,
        compute=raw.get("compute"),
        by_label=raw.get("by_label"),
        guards=guards,
        warn_above=opt_float("warn_above"),
        crit_above=opt_float("crit_above"),
        warn_below=opt_float("warn_below"),
        crit_below=opt_float("crit_below"),
        expect_zero=bool(raw.get("expect_zero", False)),
        expect_nonzero=bool(raw.get("expect_nonzero", False)),
        epsilon=float(raw.get("epsilon", DEFAULT_EPSILON)),
        baseline=opt_float("baseline"),
        baseline_by_label=baseline_by_label,
        baseline_date=(
            str(raw["baseline_date"]) if raw.get("baseline_date") is not None else None
        ),
        baseline_drift_warn_pct=opt_float("baseline_drift_warn_pct"),
        severity_if_saturated_below=severity,
        saturation_query=(
            raw["saturation_query"].strip() if raw.get("saturation_query") else None
        ),
        saturation_threshold=float(raw.get("saturation_threshold", 0.60)),
        corroborate=corroborate,
        corroborate_empty_means_zero=tuple(
            str(x) for x in (raw.get("corroborate_empty_means_zero") or ())),
        explain_absent=str(raw["explain_absent"]) if raw.get("explain_absent") else None,
        confidence_note=str(raw["confidence_note"]) if raw.get("confidence_note") else None,
        threshold_source=(
            str(raw["threshold_source"]) if raw.get("threshold_source") else None
        ),
        threshold_note=str(raw["threshold_note"]) if raw.get("threshold_note") else None,
        requires=requires,
        lookback=str(raw.get("lookback", "1d")),
        timeout_s=int(raw["timeout_s"]) if raw.get("timeout_s") is not None else None,
        enabled=bool(raw.get("enabled", True)),
        tags=tags,
        notes=str(raw["notes"]) if raw.get("notes") else None,
        allow_unscoped_epp=bool(raw.get("allow_unscoped_epp", False)),
        old_ids=tuple(str(x) for x in (raw.get("old_ids") or ())),
        source_file=source_file,
        default_saturation_query=DEFAULT_SATURATION_QUERY,
    )


# --------------------------------------------------------------------------- #
# Lint: L1-L4 plus schema and graph checks
# --------------------------------------------------------------------------- #

#: detectors/core's linter codes (scope.lint_query), sorted into the rule
#: pack's two scoping checks. L1 is the EPP; L2 is every other scope.
L1_CODES = frozenset({"epp_unscoped", "names_epp", "names_workload"})

#: Labels that name one workload (a pod, a container, a deployment, an EPP,
#: a server). A rule may never match them with written-out text, in any
#: metric family: that would pick one EPP version or one server by name and
#: dodge the pool's scope and the traffic stop. The pool's own servers and
#: EPPs come only from the scope variables.
WORKLOAD_LABELS = frozenset({
    "pod", "exported_pod", "pod_name", "kubernetes_pod_name", "container",
    "exported_container", "app", "app_kubernetes_io_name", "app_kubernetes_io_instance",
    "app_kubernetes_io_component", "deployment", "replicaset", "statefulset", "service",
    "job", "instance", "name", "inferencepool", "llm_d_ai_guide",
})
_LABEL_MATCHER = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"')

#: Why each scoping problem matters, added to core's message.
_SCOPE_WHY = {
    "epp_unscoped": (
        "Spare (shadow) EPP deployments emit full metric sets at exactly 0, so an "
        "unscoped aggregate blends live data with idle zeros. Set allow_unscoped_epp "
        "only when comparing across deployments is the whole point."
    ),
    "names_epp": (
        "The active EPP comes from cluster.yaml. A rule that names one keeps "
        "reading it after traffic moves."
    ),
    "names_namespace": (
        "The pool's namespace comes from cluster.yaml. A rule that names one could "
        "reach another pool's data."
    ),
    "names_cluster_value": "Cluster names live in cluster.yaml, never in a rule file.",
    "vllm_scoped_by_namespace_only": (
        "Two pools may share a namespace; $VLLM_SELECTOR keeps their servers apart."
    ),
    "dcgm_unscoped": (
        "DCGM's `namespace` label is the exporter's own namespace; $DCGM_SELECTOR "
        "scopes by exported_namespace. Unscoped, DCGM also returns GPUs outside the pool."
    ),
    "dcgm_scoped_by_namespace_only": (
        "DCGM's `namespace` label is the exporter's own namespace; $DCGM_SELECTOR "
        "scopes by exported_namespace."
    ),
    "unscoped_selector": (
        "Debris from a dead pod in another namespace returns zero series, and "
        "scoping is what keeps it out."
    ),
    "epp_without_namespace": (
        "The pool's namespace comes from cluster.yaml; without it the query could "
        "reach another namespace."
    ),
    "no_metric_name": "Without a metric name it reads every series of every pool there.",
    "unclear_metric_family": (
        "The linter decides a question's scope from its metric family; a pattern "
        "that hides the family could mix two pools' servers."
    ),
    "family_unscoped": (
        "Two pools may share a namespace; each family's own selector keeps them apart."
    ),
    "names_workload": (
        "Picking an EPP version or a server by name keeps reading it after a "
        "rollout, and is never stopped by the traffic check."
    ),
    "excluded_metric_name": (
        "Excluding one name selects every other metric, of every family."
    ),
}

#: Rule fields that are plain words, not questions. With a cluster they must
#: not name it either: use $NAMESPACE or $EPP_ACTIVE. baseline_by_label keys
#: are not among them: they are label values compared with what Prometheus
#: returns, and cannot widen what a rule asks.
PROSE_FIELDS = ("title", "explain", "explain_absent", "confidence_note", "threshold_note",
                "notes")


def cluster_values(cluster: core_scope.Cluster | None) -> list[str]:
    """Every name a rule must not write itself: namespaces, EPPs,
    InferencePools and server-label values, longest first."""
    if cluster is None:
        return []
    named = set(cluster.namespaces()) | {e.name for e in cluster.epps}
    named |= {ip for p in cluster.pools for ip in p.inference_pools}
    named |= {p.server_label.value for p in cluster.pools if p.server_label}
    return sorted((v for v in named if v), key=lambda v: (-len(v), v))


#: Variables that put the pool's namespace into a selector. $EPP_SELECTOR
#: does not: an EPP with the same app name may run in another namespace.
NAMESPACE_VARIABLES = ("NAMESPACE_SELECTOR", "VLLM_SELECTOR", "DCGM_SELECTOR")

#: The metric families whose scope the linter checks, by name prefix.
FAMILY_PREFIXES = {"vllm:": "VLLM_SELECTOR", "DCGM_": "DCGM_SELECTOR", "llm_d_epp_": "EPP_SELECTOR"}

_NAME_MATCHER = re.compile(r'__name__\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"')
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'|`([^`]*)`')
_REGEX_META = set(".^$*+?()[]{}|\\")


def _top_level_alternatives(pattern: str) -> list[str]:
    """Split a regex on the `|` that are not inside (...) or [...]."""
    out, depth, current, in_class = [], 0, [], False
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            current.append(pattern[i : i + 2])
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "|" and depth == 0:
            out.append("".join(current))
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    out.append("".join(current))
    return out


def _literal_prefix(pattern: str) -> str:
    """The plain text a regex starts with, up to its first special character."""
    out = []
    for ch in pattern:
        if ch in _REGEX_META:
            break
        out.append(ch)
    return "".join(out)


def local_scope_problems(
    promql: str, *, allow_unscoped_epp: bool = False
) -> list[tuple[str, str]]:
    """The rule pack's own scoping checks, on top of detectors/core's linter
    (core_request: these belong in core.scope.lint_query). Returns
    (code, message) pairs.

    - Every selector must carry the pool's namespace: $NAMESPACE_SELECTOR,
      $VLLM_SELECTOR or $DCGM_SELECTOR. $EPP_SELECTOR alone is not enough,
      because an EPP with the same app name may run in another namespace.
    - Every selector must name its metric. `{$NAMESPACE_SELECTOR}` alone
      reads every metric of every pool in the namespace.
    - A metric-name pattern (`{__name__=~"..."}`) must show its family: each
      alternative starts with `vllm:`, `DCGM_` or `llm_d_epp_` (and then needs
      that family's scope), or with a prefix no family name starts with. A
      pattern such as "vll.*" or ".+" could reach vLLM servers of another
      pool, so it is refused. A name may never be excluded (`!=`, `!~`).
    """
    problems: list[tuple[str, str]] = []

    def add(code: str, message: str) -> None:
        if (code, message) not in problems:
            problems.append((code, message))

    for sel in core_scope.iter_selectors(promql):
        block = sel.matchers or ""
        label = sel.name or "{...}"
        if not any(core_scope.uses_variable(block, v) for v in NAMESPACE_VARIABLES):
            if core_scope.uses_variable(block, "EPP_SELECTOR"):
                add(
                    "epp_without_namespace",
                    f"{label}: $EPP_SELECTOR carries no namespace; write "
                    "{$NAMESPACE_SELECTOR, $EPP_SELECTOR}, or an EPP with the same name "
                    "in another namespace is read too",
                )
        name_matchers = list(_NAME_MATCHER.finditer(block))
        if not sel.name and not name_matchers:
            add("no_metric_name", f"{label}: the selector names no metric")
        for match in name_matchers:
            op, pattern = match.group(1), match.group(2)
            if op in ("!=", "!~"):
                add(
                    "excluded_metric_name",
                    f"{label}: __name__{op} reads every other metric; name the metric instead",
                )
                continue
            if op == "=":
                continue
            for alternative in _top_level_alternatives(pattern):
                prefix = _literal_prefix(alternative)
                family = next((f for f in FAMILY_PREFIXES if prefix.startswith(f)), None)
                if family is None and any(f.startswith(prefix) for f in FAMILY_PREFIXES):
                    add(
                        "unclear_metric_family",
                        f"{label}: the metric-name pattern {alternative!r} could match "
                        "vLLM, GPU or EPP metrics; start it with vllm:, DCGM_ or llm_d_epp_",
                    )
                    continue
                need = FAMILY_PREFIXES.get(family or "")
                if need is None or core_scope.uses_variable(block, need):
                    continue
                if need == "EPP_SELECTOR" and allow_unscoped_epp:
                    continue
                add(
                    "family_unscoped",
                    f"{label}: the metric-name pattern {alternative!r} needs ${need}",
                )
    return problems


#: The words a server's role label holds. Written as the value of a
#: $ROLE_LABEL matcher, such a word names a role, not a workload, even when
#: a pool's server_label value is the same word (issue #413).
ROLE_WORDS = frozenset(("prefill", "decode", "both", *core_scope.ROLE_TOKENS))

_ROLE_MATCHER = re.compile(
    r"\$ROLE_LABEL(?![A-Za-z0-9_])\s*(?:=~|!~|!=|=)\s*"
    r"(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`[^`]*`)"
)


def _role_value_starts(promql: str) -> set[int]:
    """Where each quoted value of a $ROLE_LABEL matcher starts."""
    return {m.start(1) for m in _ROLE_MATCHER.finditer(promql)}


def cluster_names_in_question(promql: str, named: Iterable[str]) -> list[str]:
    """Cluster names written in a question: a quoted string, or one of the
    `|` choices in it, that equals a declared name. Names are compared whole,
    so a short value never matches part of a metric or label name. A role
    word (ROLE_WORDS) is not a name where it is the value of a $ROLE_LABEL
    matcher: there it picks a role, as the built-in rules do."""
    names = set(named)
    role_values = _role_value_starts(promql)
    found: list[str] = []
    for m in _QUOTED.finditer(promql):
        text = next(g for g in m.groups() if g is not None)
        pieces = [text] + [p.strip("^$()") for p in text.split("|")]
        for piece in pieces:
            if m.start() in role_values and piece in ROLE_WORDS:
                continue
            if piece in names and piece not in found:
                found.append(piece)
    return found


def cluster_names_in_words(text: str, named: Iterable[str]) -> list[str]:
    """Cluster names written in plain words, matched as whole names. A value
    of letters only (such as "prod") is not looked for: in words it reads as
    an ordinary word, and words never decide what is asked."""
    found: list[str] = []
    for value in named:
        if not value or value.isalpha():
            continue
        pattern = (
            r"(?<![A-Za-z0-9_.\-])" + re.escape(value) + r"(?![A-Za-z0-9_\-]|\.[A-Za-z0-9])"
        )
        if re.search(pattern, text):
            found.append(value)
    return found


def workload_name_problems(
    promql: str, named: Sequence[str] = ()
) -> list[tuple[str, str]]:
    """Written-out matchers that pick a workload by name (finding 7 of the
    second review; core_request: this belongs in core.scope.lint_query).

    - any written-out matcher on a WORKLOAD_LABELS label;
    - any written-out value that mentions "epp", on any label;
    - with the cluster's names (`named`): a regex matcher that matches one of
      them, or a pod of one of them (`<name>-...`), on any label. A role
      word (ROLE_WORDS) matched by a $ROLE_LABEL matcher is not a name.
    """
    problems: list[tuple[str, str]] = []

    def add(message: str) -> None:
        if ("names_workload", message) not in problems:
            problems.append(("names_workload", message))

    for sel in core_scope.iter_selectors(promql):
        where = sel.name or "{...}"
        block = sel.matchers or ""
        for match in _LABEL_MATCHER.finditer(block):
            label, op, value = match.groups()
            if label == "__name__":
                continue
            role_matcher = label == "ROLE_LABEL" and block[: match.start()].endswith("$")
            if label in WORKLOAD_LABELS:
                add(f"{where}: {label}{op}\"{value}\" picks a workload by name; "
                    "the pool's servers and EPPs come only from the scope variables")
                continue
            if "epp" in value.lower():
                add(f"{where}: {label}{op}\"{value}\" picks an EPP by name; "
                    "use $EPP_SELECTOR")
                continue
            if op not in ("=~", "!~"):
                continue
            try:
                pattern = re.compile(value.replace("\\\\", "\\"))
            except re.error:
                continue
            for name in named:
                if role_matcher and name in ROLE_WORDS:
                    continue
                if pattern.fullmatch(name) or pattern.fullmatch(f"{name}-0"):
                    add(f"{where}: {label}{op}\"{value}\" matches the cluster name {name!r}, "
                        "so it picks a workload by name; use the scope variables")
                    break
    return problems


def lint_query(
    rule: Rule,
    label: str,
    promql: str,
    errors: list[str],
    checks_failed: set[str],
    *,
    cluster: core_scope.Cluster | None = None,
) -> None:
    """L1-L4 for one query TEMPLATE (before the pool's names are filled in)."""
    where = f"{rule.id} ({label})"

    # --- L3: banned prefixes / renamed metrics ----------------------------- #
    for banned, reason in BANNED_PREFIXES.items():
        if banned in promql:
            errors.append(f"L3 {where}: query references banned metric {banned!r} — {reason}")
            checks_failed.add("L3")

    # --- L1 and L2: scoping, by detectors/core's linter -------------------- #
    # Every selector must carry a scope variable: $VLLM_SELECTOR for vLLM,
    # $DCGM_SELECTOR for GPUs, $EPP_SELECTOR for the EPP, $NAMESPACE_SELECTOR
    # otherwise. No namespace or EPP may be written out, and no variable may
    # be unknown. Core matches cluster names as plain text, so a short name
    # would match ordinary words; the rule pack compares whole quoted values
    # instead (cluster_names_in_question).
    found = [
        (p.code, p.message)
        for p in core_scope.lint_query(
            promql, cluster=None, allow_unscoped_epp=rule.allow_unscoped_epp
        )
    ]
    # The rule pack's own, stricter checks: every selector carries the pool's
    # namespace, names its metric, and a metric-name pattern shows its family.
    found += local_scope_problems(promql, allow_unscoped_epp=rule.allow_unscoped_epp)
    found += workload_name_problems(promql, cluster_values(cluster))
    for value in cluster_names_in_question(promql, cluster_values(cluster)):
        found.append(
            ("names_cluster_value",
             f"the query names {value!r} directly; use the scope variables instead")
        )
    for code, message in found:
        check = "L1" if code in L1_CODES else "L2"
        why = _SCOPE_WHY.get(code)
        errors.append(f"{check} {where}: {message}." + (f" {why}" if why else ""))
        checks_failed.add(check)

    # --- L4: _total suffix, both directions -------------------------------- #
    normalized = promql.replace("'", '"')
    for bare in TOTAL_REQUIRED_BARE_NAMES:
        # Match the bare name only where it is NOT followed by more name
        # characters, i.e. the `_total` form does not match.
        for match in re.finditer(re.escape(bare) + r"(?![A-Za-z0-9_:])", normalized):
            del match
            errors.append(
                f"L4 {where}: query uses the bare counter name {bare!r}. The verified "
                f"metric index on this cluster has {bare}_total. The upstream PromQL "
                "reference writes the bare name and it is wrong for this cluster: the "
                "bare name returns nothing, which is an empty result, which "
                "absent_over_time will not catch — the rule would quietly measure "
                "nothing forever. Do not 'fix' the suffix back to the upstream spelling."
            )
            checks_failed.add("L4")
            break
    for forbidden, reason in FORBIDDEN_METRIC_NAMES.items():
        if re.search(re.escape(forbidden) + r"(?![A-Za-z0-9_:])", normalized):
            errors.append(f"L4 {where}: query uses forbidden metric {forbidden!r} — {reason}")
            checks_failed.add("L4")
    for gauge in GAUGE_NO_TOTAL_NAMES:
        if f"{gauge}_total" in normalized:
            errors.append(
                f"L4 {where}: {gauge}_total does not exist. {gauge} is a GAUGE with no "
                "_total suffix. Appending _total to it is the mirror-image mistake and "
                "is also a lint error."
            )
            checks_failed.add("L4")


def threshold_sanity_errors(rule: Rule, where: str) -> list[str]:
    """warn/crit pairs that point the wrong way. A rule file may not hold
    alert levels (WORKSPACE_FIELDS), so on a fitted rule every error here
    comes from the pool's fitted.yaml entry — which makes it a per-rule
    stop, not a pool-stopping lint error (issue #13)."""
    errors: list[str] = []
    if rule.warn_above is not None and rule.crit_above is not None:
        if rule.warn_above > rule.crit_above:
            errors.append(
                f"{where}: warn_above ({rule.warn_above}) must be <= "
                f"crit_above ({rule.crit_above})"
            )
    if rule.warn_below is not None and rule.crit_below is not None:
        if rule.warn_below < rule.crit_below:
            errors.append(
                f"{where}: warn_below ({rule.warn_below}) must be >= "
                f"crit_below ({rule.crit_below})"
            )
    return errors


def threshold_provenance_errors(rule: Rule, where: str) -> list[str]:
    """Threshold provenance: every alert level must say where it came from,
    and a source must have a level to describe. On a fitted rule the levels,
    the source and the note all come from the pool's fitted.yaml entry, so
    each error here is a per-rule stop, not a pool-stopping lint error
    (issue #13; #9 and #12 were two bugs that wrote such entries)."""
    errors: list[str] = []
    if rule.has_thresholds():
        if rule.threshold_source is None:
            errors.append(
                f"{where}: has alert levels but no `threshold_source`. Say where "
                f"the levels came from: one of {sorted(THRESHOLD_SOURCES)}."
            )
        elif rule.threshold_source not in THRESHOLD_SOURCES:
            errors.append(
                f"{where}: threshold_source {rule.threshold_source!r} is not one of "
                f"{sorted(THRESHOLD_SOURCES)}"
            )
        elif (
            rule.threshold_source in THRESHOLD_SOURCES_NEEDING_NOTE
            and not rule.threshold_note
        ):
            errors.append(
                f"{where}: threshold_source {rule.threshold_source!r} requires a "
                "`threshold_note` saying where the numbers came from."
            )
    elif rule.threshold_source is not None:
        errors.append(f"{where}: has `threshold_source` but no alert levels to describe.")
    return errors


def _prose_field_problems(text: str, named: Sequence[str] = ()) -> list[str]:
    """Problems in one prose field: unknown variables, and cluster names
    written out. Bare messages (`unknown variable $X.`); the caller says
    where. Shared by the template lint (L2) and the per-rule fit-entry
    check, so both refuse the same words."""
    problems: list[str] = []
    for var in core_scope.variables_in(text):
        if var not in core_scope.VARIABLES:
            problems.append(f"unknown variable ${var}.")
    for value in cluster_names_in_words(text, named)[:1]:
        problems.append(
            f"names {value!r} directly. Use $NAMESPACE or $EPP_ACTIVE; "
            "cluster names live in cluster.yaml."
        )
    return problems


def lint_rules(
    rules: Sequence[Rule], *, cluster: core_scope.Cluster | None = None
) -> tuple[list[str], dict[str, str]]:
    """Return (errors, {L1..L4: pass|fail}). Collects ALL errors, not the first.

    `rules` are templates (load_rules without a scope). With `cluster`, no
    rule may write out any of its names, in a question or in its words.
    """
    pack_errors, per_rule, cycles = lint_rules_split(rules, cluster=cluster)
    errors = list(pack_errors)
    checks_failed: set[str] = set()
    for _rule, rule_errors, rule_checks in per_rule:
        errors.extend(rule_errors)
        checks_failed |= rule_checks
    errors.extend(cycles)
    checks = {name: ("fail" if name in checks_failed else "pass") for name in ("L1", "L2", "L3", "L4")}
    return errors, checks


def lint_rules_split(
    rules: Sequence[Rule], *, cluster: core_scope.Cluster | None = None
) -> tuple[list[str], list[tuple[Rule, list[str], set[str]]], list[str]]:
    """lint_rules, with each error kept by where it comes from (issue #414):
    (errors about the pack, one (rule, its errors, its failed L checks) per
    rule, errors in the `requires` graph). A duplicate rule ID and a cycle in
    `requires` are not about one rule, so they never come back per rule."""
    pack_errors: list[str] = []
    per_rule: list[tuple[Rule, list[str], set[str]]] = []
    named = cluster_values(cluster)

    seen: dict[str, str] = {}
    for rule in rules:
        if rule.id in seen:
            pack_errors.append(
                f"duplicate rule id {rule.id!r} in {rule.source_file} "
                f"(already defined in {seen[rule.id]})"
            )
        else:
            seen[rule.id] = rule.source_file

    ids = set(seen)

    for rule in rules:
        where = f"rule {rule.id!r}"
        errors: list[str] = []
        checks_failed: set[str] = set()
        per_rule.append((rule, errors, checks_failed))

        # Exactly one of query / queries.
        if rule.query is not None and rule.queries:
            errors.append(f"{where}: set exactly one of `query` or `queries`, not both")
        if rule.query is None and not rule.queries:
            errors.append(f"{where}: one of `query` or `queries` is required")

        # Reducer keys.
        if rule.compute is not None:
            if rule.compute not in REDUCER_REQUIRED_KEYS:
                errors.append(
                    f"{where}: unknown compute {rule.compute!r}; "
                    f"known: {sorted(REDUCER_REQUIRED_KEYS)}"
                )
            else:
                available = set(rule.value_queries())
                missing = [k for k in REDUCER_REQUIRED_KEYS[rule.compute] if k not in available]
                if missing:
                    errors.append(
                        f"{where}: compute {rule.compute!r} needs queries keys {missing}; "
                        f"found {sorted(available)}"
                    )
        elif rule.queries:
            errors.append(
                f"{where}: `queries` is set but `compute` is not. A multi-query rule "
                "needs a reducer naming what to do with the parts."
            )

        if rule.compute == "share_by_label" and not rule.by_label:
            errors.append(f"{where}: compute 'share_by_label' requires `by_label`")

        # L1-L4 over every query string the rule can send.
        def lint(label: str, promql: str) -> None:
            lint_query(rule, label, promql, errors, checks_failed, cluster=cluster)

        for key, promql in rule.value_queries().items():
            lint(f"queries.{key}", promql)
        for i, guard in enumerate(rule.guards):
            lint(f"guards[{i}]", guard.query)
        for key, promql in rule.corroborate.items():
            lint(f"corroborate.{key}", promql)
        if rule.saturation_query:
            lint("saturation_query", rule.saturation_query)

        # L2 over the rule's words: known variables only, and no cluster name.
        prose = [(name, getattr(rule, name)) for name in PROSE_FIELDS]
        prose += [(f"guards[{i}].message", g.message) for i, g in enumerate(rule.guards)]
        for name, text in prose:
            if not text:
                continue
            for problem in _prose_field_problems(text, named):
                errors.append(f"L2 {rule.id} ({name}): {problem}")
                checks_failed.add("L2")

        # An old ID (a rename) must not be another rule's ID today.
        for old_id in rule.old_ids:
            if old_id in ids:
                errors.append(f"{where}: old_ids names {old_id!r}, a rule in the pack")
        # requires graph: existence.
        for dep in rule.requires:
            if dep not in ids:
                errors.append(f"{where}: requires unknown rule id {dep!r}")

        # Templates.
        _lint_templates(rule, errors)

        # Threshold sanity and provenance. A rule file may hold no alert
        # level, source or note (WORKSPACE_FIELDS), so on a template these
        # never fire; on a fitted rule they are fit-entry errors, applied
        # per rule by fit_rule (issue #13), not here.
        errors.extend(threshold_sanity_errors(rule, where))

        # Confidence note discipline: a low or medium rule MUST say why.
        if rule.confidence in {"low", "medium"} and not rule.confidence_note:
            errors.append(
                f"{where}: confidence {rule.confidence!r} requires a `confidence_note` "
                "saying why it is not high. The reader has to surface it."
            )

        errors.extend(threshold_provenance_errors(rule, where))

    return pack_errors, per_rule, _lint_requires_cycles(rules)


def _lint_templates(rule: Rule, errors: list[str]) -> None:
    where = f"rule {rule.id!r}"
    query_keys = set(rule.value_queries())
    corrob_keys = set(rule.corroborate)
    for name in rule.corroborate_empty_means_zero:
        if name not in corrob_keys:
            errors.append(
                f"{where}: corroborate_empty_means_zero names {name!r}, which is not in "
                f"`corroborate` (have {sorted(corrob_keys)})"
            )
    if rule.corroborate_empty_means_zero and not any(
            g.kind == "presence" for g in rule.guards):
        errors.append(
            f"{where}: corroborate_empty_means_zero needs a presence guard, so an "
            "empty reply cannot be a missing metric"
        )
    for template_name in ("explain", "explain_absent"):
        template = getattr(rule, template_name)
        if not template:
            continue
        for var in template_variables(template):
            if var.startswith("q."):
                key = var[2:]
                if key not in query_keys:
                    errors.append(
                        f"template {where}.{template_name}: {{{var}}} names no key in "
                        f"`queries` (have {sorted(query_keys)})"
                    )
                continue
            if var.startswith("c."):
                key = var[2:]
                if key not in corrob_keys:
                    errors.append(
                        f"template {where}.{template_name}: {{{var}}} names no key in "
                        f"`corroborate` (have {sorted(corrob_keys)})"
                    )
                continue
            if var not in TEMPLATE_VARS:
                errors.append(
                    f"template {where}.{template_name}: unknown template variable "
                    f"{{{var}}}. Known: {sorted(TEMPLATE_VARS)} plus {{q.*}} and {{c.*}}."
                )


def _lint_requires_cycles(rules: Sequence[Rule]) -> list[str]:
    graph = {r.id: [d for d in r.requires] for r in rules}
    state: dict[str, int] = {}
    errors: list[str] = []

    def visit(node: str, path: list[str]) -> None:
        if state.get(node) == 2:
            return
        if state.get(node) == 1:
            cycle = " -> ".join(path + [node])
            errors.append(f"requires graph has a cycle: {cycle}")
            return
        state[node] = 1
        for dep in graph.get(node, []):
            if dep in graph:
                visit(dep, path + [node])
        state[node] = 2

    for rule_id in graph:
        visit(rule_id, [])
    # Dedupe while keeping order.
    seen: set[str] = set()
    out = []
    for item in errors:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def rule_file_text(path: Path, scope: core_scope.PoolScope | None = None) -> str:
    """A rule file's text. An unknown variable anywhere in it (comments too)
    is a LintError.

    With a scope, the pool's names are filled in, for the fingerprints
    (rules_dir_sha256, rule_definition_hashes): the rules as this pool runs
    them. A variable the pool cannot render is left as written. The rules
    themselves are read from the text as written and filled in one question
    at a time (load_rules, bind_rule)."""
    text = path.read_bytes().decode("utf-8")  # as stored: no newline translation
    unknown = [v for v in core_scope.variables_in(text) if v not in core_scope.VARIABLES]
    if unknown:
        raise LintError(
            f"{path.name}: unknown variable(s) {['$' + v for v in unknown]}. Known: "
            + ", ".join("$" + v for v in core_scope.VARIABLES)
        )
    if scope is None:
        return text
    try:
        return render_words(text, scope)
    except core_scope.ScopeError as exc:
        raise LintError(f"{path.name}: {exc}") from exc


def _yaml_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix in {".yaml", ".yml"})


def rule_files(rules_dir: Path, extra_dir: Path | None = None) -> list[Path]:
    """The pack's rule files, then those of `extra_dir` (the workspace's
    approved cluster rules, --extra-rules-dir). An extra folder that is not
    there, or holds no rule file, adds nothing; it is not an error."""
    out = _yaml_files(rules_dir)
    if extra_dir is not None and Path(extra_dir).is_dir():
        out += _yaml_files(Path(extra_dir))
    return out


def _file_label(path: Path, rules_dir: Path) -> str:
    """A rule file's name in the fingerprints. An extra file is marked, so
    it never reads as a pack file of the same name."""
    return path.name if path.parent == rules_dir else f"extra/{path.name}"


def load_rules(
    rules_dir: Path,
    scope: core_scope.PoolScope | None = None,
    *,
    other_epps: Sequence[str] | None = None,
    fitting: core_facts.PoolFitting | None = None,
    baselines: core_facts.PoolBaselines | None = None,
    extra_dir: Path | None = None,
) -> list[Rule]:
    """Load every *.yaml in rules_dir, sorted by filename. File order = report order.

    Without a scope the rules are templates (what the linter reads). With
    the pool's scope, the pool's fitting and baselines are added (fit_rule)
    and every cluster variable is filled in, one question at a time
    (bind_rule): what a run sends. A question this pool cannot fill stops
    only its own rule. A rule file may not set a per-pool fact
    (WORKSPACE_FIELDS): that is a LintError.
    """
    if scope is not None and (fitting is None or baselines is None):
        raise LintError(
            "a pool's rules need its fitting (rules/fitted.yaml) and baselines "
            "(baselines/<pool>/rule-pack.yaml); see detectors/core/facts.py"
        )
    if scope is not None and fitting is not None:
        scope = fitting.scope_with_producers(scope)
    if not rules_dir.is_dir():
        raise LintError(f"rules dir not found: {rules_dir}")
    paths = rule_files(rules_dir, extra_dir)
    if not paths:
        raise LintError(f"no rule files found in {rules_dir}")
    rules: list[Rule] = []
    problems: list[str] = []
    for path in paths:
        try:
            parsed = yaml.safe_load(rule_file_text(path))
        except LintError as exc:
            problems.append(str(exc))
            continue
        except yaml.YAMLError as exc:
            problems.append(f"{path.name}: YAML parse error: {exc}")
            continue
        if parsed is None:
            continue
        if not isinstance(parsed, list):
            problems.append(f"{path.name}: a rule file must be a YAML list of rule objects")
            continue
        for raw in parsed:
            try:
                if isinstance(raw, Mapping):
                    in_file = [k for k in WORKSPACE_FIELDS if k in raw]
                    if in_file:
                        raise LintError(
                            f"rule {raw.get('id')!r}: {', '.join(in_file)} "
                            f"{'is a' if len(in_file) == 1 else 'are'} per-pool "
                            "fact(s). Alert levels and threshold sources go in the "
                            "workspace's rules/fitted.yaml, baselines in "
                            "baselines/<pool>/rule-pack.yaml, never in a rule file."
                        )
                rule = build_rule_template(raw, path.name)
                if scope is not None:
                    rule = bind_rule(
                        fit_rule(rule, fitting, baselines), scope, other_epps=other_epps
                    )
                rules.append(rule)
            except LintError as exc:
                problems.append(f"{path.name}: {exc}")
    if problems:
        raise LintError("\n".join(problems))
    return rules


def rules_dir_sha256(
    rules_dir: Path,
    scope: core_scope.PoolScope | None = None,
    fitting: core_facts.PoolFitting | None = None,
    baselines: core_facts.PoolBaselines | None = None,
    extra_dir: Path | None = None,
) -> str:
    """A fingerprint of the rule files (and the extra folder's, when it
    holds any). With the pool's scope, of the files
    with its names filled in: the rules as this pool runs them. A file that
    cannot be read that way counts as its raw text. The pool's fitting and
    baselines, when given, are part of it too."""
    digest = hashlib.sha256()
    for path in rule_files(rules_dir, extra_dir):
        digest.update(_file_label(path, rules_dir).encode("utf-8"))
        try:
            digest.update(rule_file_text(path, scope).encode("utf-8"))
        except LintError:
            digest.update(path.read_bytes())
    if fitting is not None or baselines is not None:
        digest.update(b"\0workspace facts\0")
        digest.update(core_facts.fingerprint_text(fitting, baselines).encode("utf-8"))
    return digest.hexdigest()


def fit_entry_errors(
    rule: Rule,
    fitting: core_facts.PoolFitting,
    *,
    cluster: core_scope.Cluster | None = None,
) -> list[str]:
    """Lint errors that live in the rule's fitted.yaml entry alone: its
    alert levels, threshold source and threshold note.

    A rule file may hold none of those fields (WORKSPACE_FIELDS), so on a
    fitted rule every error here was written into rules/fitted.yaml by a
    person or a tool (onboarding, `rules change`, `rules adopt`). Issue #13:
    one bad entry stops only its rule — the same shape fit_rule already
    gives a rule that is `on` with no levels — never the whole pool. Errors
    in the pack's own rule files still fail the whole lint (see
    _lint_pass, which lints the templates)."""
    where = f"{fitting.source}: pools.{fitting.pool_id}.rules.{rule.id}"
    errors = threshold_sanity_errors(rule, where)
    errors += threshold_provenance_errors(rule, where)
    if rule.threshold_note:
        for problem in _prose_field_problems(rule.threshold_note, cluster_values(cluster)):
            errors.append(f"{where}.threshold_note: {problem}")
    return errors


def fit_rule(
    rule: Rule,
    fitting: core_facts.PoolFitting,
    baselines: core_facts.PoolBaselines,
    *,
    cluster: core_scope.Cluster | None = None,
) -> Rule:
    """The rule with the pool's fitting and baselines added (Phase 1 step 8).

    The alert levels, threshold source and note come from the pool's
    rules/fitted.yaml entry, the baselines from baselines/<pool>/rule-pack.yaml.
    No entry in the fitting: the rule is not fitted for this pool and asks
    nothing (STOP_NOT_FITTED). State off or blind: it asks nothing, and its
    verdict says why. No baseline entry: the rule has no baseline here,
    shown as none, never 0. An `on` entry whose levels, source or note fail
    the fit lint (fit_entry_errors, issue #13): the rule asks nothing too
    (STOP_BAD_FIT_ENTRY), and the pool's other rules still run."""
    fit = _pool_entry(fitting, rule.id, rule.old_ids)
    if fit is None:
        return replace(rule, fit_code=STOP_NOT_FITTED,
                       fit_reason=fitting.not_fitted_reason(rule.id))
    where = f"{fitting.source}: pools.{fitting.pool_id}.rules.{rule.id}"
    if fit.state == "on" and not fit.levels_given:
        # Missing levels are never "no levels": the rule would be judged
        # `info` and a warn would go unseen.
        return replace(rule, fit_code=STOP_NOT_FITTED, fit_reason=(
            f"rule {rule.id} is on for pool {fitting.pool_id} but {where} gives no "
            "levels. Write its alert levels, or `levels: {}` for a rule that only "
            "reports"))
    fields: dict[str, Any] = {}
    for key, value in fit.levels.items():
        if key in core_facts.FLAG_LEVELS:
            fields[key] = bool(value)
        else:
            fields[key] = _as_float(value, f"{where}.levels.{key}")
    if fit.threshold_source is not None:
        fields["threshold_source"] = fit.threshold_source
    if fit.threshold_note is not None:
        fields["threshold_note"] = fit.threshold_note
    base = _pool_entry(baselines, rule.id, rule.old_ids)
    if base is None and "baseline_drift_warn_pct" in fit.levels:
        fields["baseline_missing"] = True
    if base is not None:
        bwhere = f"{baselines.source}: rules.{rule.id}"
        if base.baseline is not None:
            fields["baseline"] = _as_float(base.baseline, f"{bwhere}.baseline")
        if base.baseline_by_label:
            fields["baseline_by_label"] = {
                str(k): _as_float(v, f"{bwhere}.baseline_by_label[{k!r}]")
                for k, v in base.baseline_by_label.items()
            }
        if base.baseline_date is not None:
            fields["baseline_date"] = base.baseline_date
        early = base.early_words()
        if early is not None:
            fields["baseline_early"] = early
    rule = replace(rule, **fields)
    if fit.state != "on":
        return replace(
            rule,
            fit_code=FITTED_SKIP[fit.state],
            fit_reason=f"pool {fitting.pool_id}'s fitting says {fit.state}: {fit.why.strip()}",
        )
    # Issue #13: an entry that fails the fit lint stops only this rule, like
    # the no-levels stop above; the pool's other rules still run. Only `on`
    # rules are checked: an off or blind rule is never judged, so its
    # entry's levels cannot mislead anyone.
    problems = fit_entry_errors(rule, fitting, cluster=cluster)
    if problems:
        return replace(rule, fit_code=STOP_BAD_FIT_ENTRY, fit_reason=(
            f"its fitting entry does not lint: {'; '.join(problems)}. Fix the "
            f"entry in {fitting.source} (its levels, threshold_source or "
            "threshold_note), or turn the rule off there; the pool's other "
            "rules still ran"))
    return rule


def _pool_entry(facts: Any, rule_id: str, old_ids: Sequence[str] = ()) -> Any:
    """The pool's fitting or baselines entry for a rule: under its ID, else
    under one of its old IDs (a rule renamed in the pack before the
    workspace file was), else None."""
    entry = facts.rule(rule_id)
    for old in old_ids:
        if entry is not None:
            break
        entry = facts.rule(old)
    return entry


def unknown_fitted_rules(rules: Sequence[Rule], fitting: core_facts.PoolFitting) -> list[str]:
    """Rule IDs the pool's fitting names that are not in the pack (a typo
    would leave the real rule not fitted). A renamed rule's old ID is known."""
    known = {r.id for r in rules} | {old for r in rules for old in r.old_ids}
    return [rid for rid in fitting.rules if rid not in known]


def renamed_fact_entries(
    rules: Sequence[Rule],
    fitting: core_facts.PoolFitting,
    baselines: core_facts.PoolBaselines | None = None,
) -> list[tuple[str, str, str]]:
    """(file, old ID, new ID) for every entry the pool's facts still keep
    under a renamed rule's old ID, with no entry under the new one."""
    out = []
    for facts, source in ((fitting, fitting.source),
                          (baselines, baselines.source if baselines is not None else "")):
        if facts is None:
            continue
        for r in rules:
            if facts.rule(r.id) is not None:
                continue
            out += [(source, old, r.id) for old in r.old_ids if facts.rule(old) is not None]
    return out


def load_pool_facts(
    cluster: core_scope.Cluster, pool_id: str
) -> tuple[core_facts.PoolFitting, core_facts.PoolBaselines]:
    """The pool's fitting and baselines from the workspace (the folder that
    holds cluster.yaml). Raises ConfigError naming the missing file."""
    try:
        workspace = core_facts.workspace_of(cluster)
        return (core_facts.load_fitting(workspace, pool_id),
                core_facts.load_baselines(workspace, pool_id))
    except core_facts.FactsError as exc:
        raise ConfigError(str(exc)) from exc


# --------------------------------------------------------------------------- #
# Config and startup safety
# --------------------------------------------------------------------------- #


@dataclass
class Config:
    url: str
    allowed_paths: frozenset[str] = ALLOWED_PATHS
    timeout_s: int = 30
    retries: int = 2
    retry_backoff_s: tuple[float, ...] = (2.0, 6.0)
    max_concurrency: int = 4
    verify_tls: bool | str = True
    default_lookback: str = "1d"
    read_only: bool = True
    allow_subprocess: bool = False


def load_config(path: Path | None) -> Config:
    data: dict[str, Any] = {}
    if path is not None:
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, Mapping):
            raise ConfigError(f"config file must be a YAML mapping: {path}")
        data = dict(loaded)

    if data.get("read_only") is not True:
        raise SafetyError(
            "config safety switch `read_only: true` is missing or not true. This "
            "package is read-only by construction; refusing to run without the "
            "explicit declaration."
        )
    if data.get("allow_subprocess", False):
        raise SafetyError(
            "config sets `allow_subprocess: true`. This script never shells out — "
            "there is no code path to enable. Refusing to run on a config that "
            "claims otherwise."
        )

    allowed = data.get("allowed_paths") or sorted(ALLOWED_PATHS)
    allowed_set = frozenset(str(p) for p in allowed)
    if not allowed_set <= ALLOWED_PATHS:
        extra = sorted(allowed_set - ALLOWED_PATHS)
        raise SafetyError(
            f"config `allowed_paths` contains paths outside the built-in allowlist: "
            f"{extra}. Only {sorted(ALLOWED_PATHS)} may ever be contacted."
        )

    ca_bundle = data.get("ca_bundle")
    if ca_bundle:
        ca_bundle = os.path.expanduser(str(ca_bundle))
    verify: bool | str = bool(data.get("verify_tls", True))
    if verify and ca_bundle and Path(str(ca_bundle)).is_file():
        verify = str(ca_bundle)

    backoff = data.get("retry_backoff_s") or [2, 6]

    return Config(
        # PROM_URL (env) beats the config file; --prom-url beats both.
        url=normalize_prom_url(os.environ.get("PROM_URL") or str(data.get("url", ""))),
        allowed_paths=allowed_set,
        timeout_s=int(data.get("timeout_s", 30)),
        retries=int(data.get("retries", 2)),
        retry_backoff_s=tuple(float(b) for b in backoff),
        max_concurrency=int(data.get("max_concurrency", 4)),
        verify_tls=verify,
        default_lookback=str(data.get("default_lookback", "1d")),
        read_only=True,
        allow_subprocess=False,
    )


def find_inference_env_vars(environ: Mapping[str, str] | None = None) -> list[str]:
    """Env vars that look like a model-client configuration. Provider-neutral.
    Refused on the name alone, whatever the value."""
    return core_safety.find_inference_env(environ, patterns=INFERENCE_ENV_PATTERNS)


def find_write_credential_env_vars(environ: Mapping[str, str] | None = None) -> list[str]:
    """Env vars named like a write-capable cluster credential. Refused when
    the name is there at all, even empty."""
    return core_safety.find_write_credentials(environ, names=WRITE_CREDENTIAL_ENV_NAMES)


def find_kube_modules() -> list[str]:
    """Kubernetes client libraries that are installed. Nothing is imported
    to find out."""
    return core_safety.find_kube_modules(modules=KUBE_MODULES)


def normalize_prom_url(url: str) -> str:
    """PROM_URL is the server's base URL, e.g. https://thanos.example.com.

    Same rule in all three llm-d tools (rule-pack, peer-group, headroom-ledger).
    A trailing /api/v1/query or /api/v1 is accepted and dropped, so either form
    works. The tool adds the API path itself.
    """
    url = (url or "").strip().rstrip("/")
    for suffix in ("/api/v1/query", "/api/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


def check_url_safety(url: str, allowed_paths: Iterable[str]) -> None:
    from urllib.parse import urlsplit

    if not url:
        raise ConfigError(
            "no Prometheus URL configured. Set PROM_URL, pass --prom-url, or set "
            "`url` in config/prometheus.yaml."
        )
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise SafetyError(f"Prometheus URL scheme must be http or https, got {parts.scheme!r}")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" and host not in core_prom.LOCAL_HOSTS:
        raise SafetyError(
            f"Prometheus URL must use https unless the host is localhost; got {url!r}"
        )
    path = parts.path.rstrip("/")
    if path and path not in set(allowed_paths):
        raise SafetyError(
            f"Prometheus URL path {parts.path!r} is not on the allowlist "
            f"{sorted(allowed_paths)}. The only endpoints this package may contact are "
            "read endpoints; an admin or delete path is refused at startup."
        )
    # The shared client checks its base URL again when it is built. Doing the
    # same check here makes a refusal (no host, a query string, user info) a
    # clean startup failure instead of a crash later.
    core_prom.check_base_url(core_prom.normalize_base_url(url))


def resolve_token(token_file: Path | None) -> str:
    """First hit wins: --token-file, PROM_TOKEN_FILE, PROM_TOKEN."""
    if token_file is not None:
        if not token_file.is_file():
            raise SafetyError(f"--token-file not found: {token_file}")
        return token_file.read_text(encoding="utf-8").strip()
    env_file = os.environ.get("PROM_TOKEN_FILE")
    if env_file:
        path = Path(env_file)
        if not path.is_file():
            raise SafetyError(f"PROM_TOKEN_FILE points at a missing file: {path}")
        return path.read_text(encoding="utf-8").strip()
    return os.environ.get("PROM_TOKEN", "").strip()


def refuse_if_inference_env_configured() -> None:
    """The no-inference check, in exactly one place.

    Every entry point calls this one function — `run`, `--dry-run`,
    `--fixtures` and `status` alike. It used to be duplicated per path with
    two different wordings, which is how a path quietly ends up with a weaker
    check than its siblings.

    The offline paths are included on purpose. "It would not have called
    anything this time" is not a safety property; the property is that this
    process has no way to reach a model endpoint at all.

    The three checks and their lists are the shared ones (detectors/core,
    safety.py): inference names, write credentials, Kubernetes libraries.
    The wording of each refusal is the rule pack's own.
    """
    hits = find_inference_env_vars()
    if hits:
        raise SafetyError(
            "refusing to run: inference-client environment variable(s) are set: "
            f"{hits}. This process must have no way to reach a model endpoint. "
            "The rule pack never sends inference requests — not a health probe, not "
            "a one-token test. Unset these and re-run."
        )
    writes = find_write_credential_env_vars()
    if writes:
        raise SafetyError(
            "refusing to run: write-capable cluster credential(s) are set: "
            f"{writes}. This tool is read-only and only needs a Prometheus read "
            "token. Unset these and re-run."
        )
    kube = find_kube_modules()
    if kube:
        raise SafetyError(
            "refusing to run: a Kubernetes client library for Python is installed: "
            f"{kube}. This tool must have no way to reach the Kubernetes API; it "
            "only reads Prometheus. Remove it from this environment and re-run."
        )


def startup_safety_checks(
    config: Config, *, token_file: Path | None, require_token: bool
) -> str:
    """Run every startup safety check. Raises SafetyError on the first failure."""
    # 1. read_only was validated in load_config.
    # 2 & 3. URL path allowlist and TLS.
    check_url_safety(config.url, config.allowed_paths)
    # 4. No inference-client environment may be configured in this process.
    refuse_if_inference_env_configured()
    # 5. Token resolves to a non-empty string.
    token = resolve_token(token_file)
    if require_token and not token:
        raise SafetyError(
            "no Prometheus token. Supply one with --token-file, PROM_TOKEN_FILE, or "
            "PROM_TOKEN. It must be a Prometheus-scoped READ token, never a "
            "kubeconfig credential with write verbs."
        )
    return token


# --------------------------------------------------------------------------- #
# Logging with token scrubbing
# --------------------------------------------------------------------------- #


#: Replaces the token with "***" anywhere it appears in a log record.
ScrubFilter = core_safety.ScrubFilter


def scrub(text: str, secret: str) -> str:
    """The token, replaced with "***"."""
    return core_safety.scrub(text, secret)


def setup_logging(level: str) -> None:
    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    LOG.handlers[:] = [handler]
    LOG.setLevel(getattr(logging, level.upper(), logging.INFO))
    LOG.propagate = False


# --------------------------------------------------------------------------- #
# Query clients. The only outbound code path in this file.
# --------------------------------------------------------------------------- #

#: Statuses retried before a query fails. HTTP 400 is never retried: that is a
#: rule bug, and retrying hides it.
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class PromClient:
    """HTTP client for the Prometheus read API. GET only: buildinfo and query.

    A thin layer over the shared client in detectors/core (prom.py), which
    does the sending: GET only, one host, the allowlisted paths. This class
    keeps the rule pack's own retry rule and its own error texts, which reach
    verdicts.json. There is no write method. There is no second host.
    """

    def __init__(self, config: Config, token: str, *, at: str | None = None) -> None:
        self._config = config
        self._token = token
        self._at = at or None
        backoff = tuple(float(b) for b in config.retry_backoff_s) or (1.0,)
        self._client = core_prom.PromClient(
            config.url,
            token=token or None,
            verify=config.verify_tls,
            timeout=config.timeout_s,
            retry=core_prom.RetryPolicy(
                attempts=max(1, config.retries + 1),
                retry_statuses=RETRY_STATUSES,
                retry_transport=True,
                backoff_s=backoff,
                wait=self._wait,
            ),
            allowed_paths=config.allowed_paths,
            tool=RECORD_TOOL,
            # The rule pack's session style: the token on session.headers and
            # no extra headers. A redirect is not followed (core's default):
            # it could lead to another host.
            base_headers={},
            headers_on_session=True,
        )
        self.last_http_status: int | None = None

    @property
    def request_count(self) -> int:
        """Every request sent, retries included."""
        return self._client.request_count

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _wait(seconds: float) -> None:
        _backoff_wait(seconds)

    def query(self, promql: str, timeout: float | None = None) -> QueryResult:
        return parse_prom_response(promql, self.query_reply(promql, timeout)[1])

    def query_reply(
        self, promql: str, timeout: float | None = None
    ) -> tuple[int | None, Mapping[str, Any]]:
        """The raw reply: (HTTP status, JSON body), unparsed. A failed request
        raises QueryError with the rule pack's own text."""
        reply = self._client.query(
            promql, at=self._at, timeout=timeout or self._config.timeout_s
        )
        self.last_http_status = reply.http_status
        return reply.http_status, _reply_body_or_raise(reply)

    def buildinfo(self, timeout: float | None = None) -> Mapping[str, Any]:
        # One request, never retried. A failure raises, as requests reports it.
        response = self._client.send(
            "GET", core_prom.PATH_BUILDINFO, {}, timeout=timeout or self._config.timeout_s
        )
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 300 <= status < 400:
            raise QueryError(
                f"HTTP {status} from Prometheus: redirect not followed", http_status=status
            )
        response.raise_for_status()
        return response.json()


def _reply_body_or_raise(reply: core_replies.Reply) -> Mapping[str, Any]:
    """The body of a reply the rule pack accepts, or its QueryError.

    The shared client never raises; it says what went wrong. This turns that
    back into the rule pack's error texts, which reach verdicts.json:
    no reply at all, HTTP 400 (never retried), a status still failing after
    the retries, any other HTTP error, a redirect (never followed), and a
    reply that is not JSON. A reply below HTTP 400 with a JSON body is returned as is; parse_prom_response
    then judges its `status`.
    """
    failure = reply.failure
    if reply.ok or failure is None:
        return reply.body
    status = reply.http_status
    if failure.kind == "transport":
        raise QueryError(failure.exc_message or "", retryable=True)
    if failure.kind == "redirect":
        # Not followed: a redirect could lead to another host.
        raise QueryError(
            f"HTTP {status} from Prometheus: redirect not followed",
            retryable=False,
            http_status=status,
        )
    json_ok = failure.exc_type is None
    if status == 400:
        body = reply.body if json_ok and isinstance(reply.body, Mapping) else {}
        raise QueryError(
            "HTTP 400 from Prometheus (bad query, not retried): "
            + str(body.get("error") or failure.text or ""),
            retryable=False,
            http_status=400,
            body=body or None,
        )
    if status in RETRY_STATUSES:
        raise QueryError(
            f"HTTP {status} from Prometheus", retryable=True, http_status=status
        )
    if status is not None and status >= 400:
        raise QueryError(
            f"HTTP {status} from Prometheus: " + (failure.text or ""),
            retryable=False,
            http_status=status,
        )
    if not json_ok:
        raise QueryError(
            f"Prometheus response was not JSON: {failure.exc_message}",
            retryable=False,
            http_status=status,
        )
    return reply.body


def _backoff_wait(seconds: float) -> None:
    """Wait between retry attempts.

    This is retry backoff, not a poll loop and not a schedule: it only ever
    runs between the attempts of one in-flight request, and the process still
    exits as soon as the single run is done.
    """
    _time_module.sleep(max(0.0, float(seconds)))


class FixtureClient:
    """Reads canned Prometheus bodies from a directory. No network, ever.

    A fixture directory is either a single `queries.json` mapping PromQL to
    response bodies, or one `<sha1-of-query>.json` file per query. The
    reading and lookup are the shared fixture client's (detectors/core,
    replies.py); this class keeps the rule pack's error text.
    """

    def __init__(self, fixtures_dir: Path) -> None:
        self._dir = fixtures_dir
        self._client = core_replies.FixtureClient.from_dir(fixtures_dir, tool=RECORD_TOOL)
        self.request_count = 0

    def close(self) -> None:
        return None

    def query(self, promql: str, timeout: float | None = None) -> QueryResult:
        return parse_prom_response(promql, self.query_reply(promql, timeout)[1])

    def query_reply(
        self, promql: str, timeout: float | None = None
    ) -> tuple[int | None, Mapping[str, Any]]:
        """The canned body, unparsed. There is no HTTP, so no status."""
        del timeout
        self.request_count += 1
        try:
            reply = self._client.query(promql)
        except core_replies.ReplyNotRecorded:
            raise QueryError(f"no fixture for query: {promql}", retryable=False) from None
        return None, reply.body

    def buildinfo(self, timeout: float | None = None) -> Mapping[str, Any]:
        del timeout
        self.request_count += 1
        return self._client.buildinfo().body


class ReplyNotRecordedError(QueryError):
    """From a snapshot: the snapshot holds no reply for this question at the
    run's moment. Missing is never zero: this is its own loud result."""

    def __init__(self, promql: str, moment: str, reason: str = "") -> None:
        why = f" ({reason})" if reason else ""
        super().__init__(
            f"reply not recorded: the snapshot has no reply to this question at {moment}{why}",
            retryable=False,
        )
        self.promql = promql
        self.moment = moment
        self.label = ""

    def for_label(self, label: str) -> "ReplyNotRecordedError":
        """The same miss, named by the question label that asked it here."""
        other = ReplyNotRecordedError.__new__(ReplyNotRecordedError)
        other.__dict__.update(self.__dict__)
        other.args = self.args
        other.label = label
        return other


class SnapshotQueryClient:
    """Answers from a recorded snapshot (`run --from-snapshot DIR`): the
    replies in DIR/replies/*.jsonl, read by the shared SnapshotClient
    (detectors/core, replies.py). No network, no token, ever.

    Saved replies are looked up by question text (spacing ignored) and the
    run's one moment. A saved failure comes back as that failure; a question
    with no saved reply raises ReplyNotRecordedError.
    """

    def __init__(self, folder: Path, *, at: str) -> None:
        self.folder = folder
        self._client = core_replies.SnapshotClient.from_snapshot(folder)
        self._at = at
        self.request_count = 0  # network requests: never any

    def close(self) -> None:
        return None

    def query(self, promql: str, timeout: float | None = None) -> QueryResult:
        return parse_prom_response(promql, self.query_reply(promql, timeout)[1])

    def query_reply(
        self, promql: str, timeout: float | None = None
    ) -> tuple[int | None, Mapping[str, Any]]:
        del timeout
        try:
            reply = self._client.query(promql, at=self._at)
        except core_replies.ReplyNotRecorded as exc:
            raise ReplyNotRecordedError(promql, self._at, exc.reason) from None
        if not reply.ok:
            raise QueryError(
                reply.error or "the saved reply failed (no detail)",
                retryable=False,
                http_status=reply.http_status,
                body=reply.body,
            )
        return reply.http_status, reply.body

    def find_text(self, promql: str, at: Any = None) -> core_replies.Reply | None:
        """The saved reply to `promql` at `at` (else the run's moment), or
        None. Not an ask: a miss is not counted (core.traffic.recorded_form)."""
        return self._client.find(core_replies.Question(
            tool="", label="", query=promql, kind="instant",
            time=self._at if at is None else core_timing.record_time(at),
            pool=core_replies.CLUSTER))

    def buildinfo(self, timeout: float | None = None) -> Mapping[str, Any]:
        del timeout
        try:
            reply = self._client.buildinfo()
        except core_replies.ReplyNotRecorded:
            raise ReplyNotRecordedError("", self._at, "no buildinfo was saved") from None
        if not reply.ok:
            raise QueryError(reply.error or "the saved buildinfo reply failed")
        return reply.body


#: A what-if run's default output folder, inside the data day's folder:
#: reports/<day>/whatif/verdicts.json, beside the real reports/<day>/verdicts.json.
WHATIF_DIRNAME = core_timing.WHATIF_DIRNAME


def whatif_out_problem(path: Path) -> str | None:
    """Why a what-if run may not write `path`, or None. A what-if never
    writes over a file that holds a live or snapshot run (or a file it
    cannot read as a what-if): that is the real state."""
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    header = doc.get("header") if isinstance(doc, Mapping) else None
    if isinstance(header, Mapping) and header.get("run_kind") == "whatif":
        return None
    kind = header.get("run_kind") if isinstance(header, Mapping) else None
    return (
        f"a what-if run never writes over a real report: {path} holds "
        f"{'a ' + kind + ' run' if kind else 'something that is not a what-if run'}. "
        "Pick another --out."
    )


def snapshot_facts(folder: Path) -> tuple[str | None, str]:
    """(the snapshot's moment from manifest.json, its ID). The ID is the
    manifest's snap_id, else the folder name."""
    moment = None
    snap_id = folder.name
    manifest = folder / "manifest.json"
    if manifest.is_file():
        try:
            doc = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}
        if isinstance(doc, Mapping):
            moment = doc.get("moment") or None
            snap_id = str(doc.get("snap_id") or snap_id)
    return moment, snap_id


def _normalize_query(promql: str) -> str:
    return core_replies.normalize_query(promql)


RECORD_TOOL = "rule_pack"
RECORD_DEFAULT_POOL = core_replies.CLUSTER
RECORD_SKIPPED_SUFFIX = "+skipped"


def _scrub_obj(obj: Any, secret: str) -> Any:
    """`scrub` over every string inside a JSON value."""
    return core_safety.scrub_obj(obj, secret)


def _record_time(at: str | None, sent: datetime) -> str:
    """The instant a query asked about, as RFC3339 UTC.

    With --at that is the pinned instant (RFC3339 or Unix seconds, as
    Prometheus takes it). Without it Prometheus answers for "now", so the
    send time is the best record of it.
    """
    return core_timing.record_time(at, sent)


def errors_path_for(path: Path) -> Path:
    """Where failed replies are also kept: errors.jsonl beside a file named
    replies.jsonl (a snapshot's layout), else <name>.errors.jsonl."""
    if path.name == "replies.jsonl":
        return path.with_name("errors.jsonl")
    return path.with_name(path.stem + ".errors" + (path.suffix or ".jsonl"))


class ReplyRecorder:
    """Writes one JSON line per query sent (`run --record-replies PATH`).

    The line shape is the shared reply record (question, captured_at, ok,
    http_status, body, error, elapsed_s), written by the shared writer
    (detectors/core, replies.py): one line per question, and the file is
    rewritten with temp file + rename after each reply, so a reader never
    sees half a line. The token is scrubbed from every field.

    Errors are recorded, never hidden. The newest reply for a question
    replaces the older one, failed or not, so a replay from the file gives
    what the newest run saw. Every failed reply is also added to an errors
    file beside it (errors_path_for). A failed write is logged, never fatal.
    """

    def __init__(self, path: Path, *, token: str, pool: str, at: str | None) -> None:
        self.path = path
        self._token = token
        self._pool = pool
        self._at = at
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not path.is_file():
            raise IsADirectoryError(f"not a file: {path}")
        if not path.exists():
            core_files.atomic_write_text(path, "")
        self.errors_path = errors_path_for(path)
        self._errors: list[core_replies.Reply] | None = None  # read on the first failure
        try:
            self._writer = core_replies.ReplyWriter(path, secrets=token, keep_ok=False)
        except ValueError as exc:
            raise OSError(f"{path} holds a line that is not a reply record: {exc}") from exc

    @property
    def lines(self) -> int:
        return self._writer.written

    def close(self) -> None:
        try:
            self._writer.close()
        except OSError as exc:
            LOG.warning("could not write reply records to %s: %s", self.path, exc)

    def write(
        self,
        *,
        label: str,
        query: str,
        sent: datetime,
        ok: bool,
        http_status: int | None,
        body: Any,
        error: str | None,
        elapsed_s: float | None,
        pool: str | None = None,
    ) -> None:
        reply = core_replies.Reply(
            question=core_replies.Question(
                tool=RECORD_TOOL,
                label=label,
                query=query,
                kind="instant",
                time=_record_time(self._at, sent),
                pool=pool or self._pool,
            ),
            captured_at=_iso(_utc_now()),
            ok=bool(ok),
            http_status=http_status,
            body=body,
            error=error,
            elapsed_s=elapsed_s,
        )
        try:
            self._writer.write(reply)
        except OSError as exc:
            LOG.warning("could not write a reply record to %s: %s", self.path, exc)
        if not reply.ok:
            # Every failure is kept, in arrival order, even when a later run
            # answers the same question. Temp file + rename, like the rest.
            try:
                if self._errors is None:
                    self._errors = core_replies.read_replies(self.errors_path)
                self._errors.append(reply)
                core_replies.write_replies(self.errors_path, self._errors, secrets=self._token)
            except (OSError, ValueError) as exc:
                LOG.warning("could not write a failed reply to %s: %s", self.errors_path, exc)


class QueryCache:
    """Executes each distinct query string once per run and reuses the result.

    The saturation query appears in many corroborate blocks, so this both
    keeps load off Prometheus and guarantees every rule sees the same
    saturation number.

    `label` names who asked (e.g. `<rule>/guard[0]`). It is only used by the
    optional reply recorder; the first asker of a query string names it.
    """

    def __init__(
        self, client: Any, timeout: float, recorder: ReplyRecorder | None = None
    ) -> None:
        self._client = client
        self._timeout = timeout
        self._cache: dict[str, Any] = {}
        self.issued: list[str] = []
        self.recorder = recorder
        #: Questions with no saved reply (from a snapshot), in the order
        #: first asked: {"label", "query"}. Listed in the output.
        self.not_recorded: list[dict[str, str]] = []

    def query(self, promql: str, label: str = "", pool: str | None = None) -> QueryResult:
        """`pool` names the pool in the reply record (default: the run's);
        the cluster-wide traffic questions use "_cluster"."""
        key = _normalize_query(promql)
        if key in self._cache:
            cached = self._cache[key]
            if isinstance(cached, Exception):
                raise cached
            return cached
        self.issued.append(key)
        try:
            if self.recorder is None:
                result = self._client.query(promql, self._timeout)
            else:
                result = self._query_recorded(promql, label, pool)
        except (QueryError, RuleError) as exc:
            self._cache[key] = exc
            if isinstance(exc, ReplyNotRecordedError):
                self.not_recorded.append({"label": label, "query": key})
            raise
        self._cache[key] = result
        return result

    def _query_recorded(self, promql: str, label: str, pool: str | None = None) -> QueryResult:
        """Same answer as `client.query`, plus one reply record."""
        assert self.recorder is not None
        sent = _utc_now()
        t0 = _time_module.monotonic()
        raw = getattr(self._client, "query_reply", None)
        status: int | None = None
        body: Any = None
        try:
            if raw is None:  # a client with no raw path (test fakes)
                result = self._client.query(promql, self._timeout)
            else:
                status, body = raw(promql, self._timeout)
        except ReplyNotRecordedError:
            # No reply exists: nothing to record. Saving it as a failed reply
            # would turn "not recorded" into a plain error in any snapshot
            # made from this file.
            raise
        except Exception as exc:
            self.recorder.write(
                label=label,
                query=promql,
                sent=sent,
                ok=False,
                http_status=getattr(exc, "http_status", None),
                body=getattr(exc, "body", None),
                error=str(getattr(exc, "detail", "") or exc) or type(exc).__name__,
                elapsed_s=round(_time_module.monotonic() - t0, 3),
                pool=pool,
            )
            raise
        elapsed = round(_time_module.monotonic() - t0, 3)
        if raw is None:
            self.recorder.write(
                label=label, query=promql, sent=sent, ok=True, http_status=None,
                body=None, error=None, elapsed_s=elapsed, pool=pool,
            )
            return result
        ok = isinstance(body, Mapping) and body.get("status") == "success"
        error = None
        if not ok:
            error = (
                f"Prometheus returned status={body.get('status')!r} "
                f"errorType={body.get('errorType')!r}: {body.get('error')!r}"
                if isinstance(body, Mapping)
                else "Prometheus reply was not a JSON object"
            )
        self.recorder.write(
            label=label, query=promql, sent=sent, ok=ok, http_status=status,
            body=body, error=error, elapsed_s=elapsed, pool=pool,
        )
        return parse_prom_response(promql, body)

    def was_queried(self, promql: str) -> bool:
        return _normalize_query(promql) in self._cache

    def not_recorded_error(self, promql: str) -> "ReplyNotRecordedError | None":
        """The ReplyNotRecordedError this question got, if that is how it
        ended; else None."""
        cached = self._cache.get(_normalize_query(promql))
        return cached if isinstance(cached, ReplyNotRecordedError) else None

    def was_queried_containing(self, fragment: str) -> bool:
        needle = _normalize_query(fragment)
        return any(needle in key for key in self._cache)


# --------------------------------------------------------------------------- #
# The traffic check (Phase 1 step 7; decisions A5, A12, C4, C5)
# --------------------------------------------------------------------------- #

#: The shared traffic questions, in the order they are asked: traffic per
#: EPP over the day (llm_d_epp_request_total, A12), which pool each EPP
#: reports, and that question's fallback. The texts are detectors/core's
#: (traffic.py), the same in all three detectors and in the recorder, so a
#: snapshot answers them once. They cover every namespace on purpose; the
#: check keeps each pool's shares inside the pool's own EPPs.
TRAFFIC_QUESTIONS = core_traffic.TOOL_QUESTIONS


#: The pool's server (pod) names, asked only when its namespace holds several
#: pools: GPU metrics carry no pool label, so $DCGM_SELECTOR names the pool's
#: servers (decision C2). With one pool in a namespace it is never asked.
SERVER_PODS_TEMPLATE = "group by (pod) (last_over_time(vllm:kv_cache_usage_perc{$VLLM_SELECTOR}[1d]))"
SERVER_PODS_LABEL = "servers.pods"


def needs_server_names(scope: core_scope.PoolScope) -> bool:
    """True when $DCGM_SELECTOR needs the pool's server names: its namespace
    holds several pools, and the pool's vLLM servers can be named."""
    return "DCGM_SELECTOR" in scope.unavailable and "VLLM_SELECTOR" in scope.values


def servers_not_recorded(rule: Rule, exc: "ReplyNotRecordedError") -> Rule:
    """From a snapshot with no reply to the server-name question: a rule
    that could not be filled for want of $DCGM_SELECTOR is `not_recorded`,
    naming that question, and its GPU corroborate values say "reply not
    recorded". Never "stopped": the gap is in the recording, not the pool.
    An EPP stop still wins."""
    gpu_corroborate = tuple(
        name for name in rule.corroborate_unavailable
        if core_scope.uses_variable(rule.corroborate.get(name, ""), "DCGM_SELECTOR")
    )
    value_gap = bool(rule.unbound_reason) and not rule.epp_stopped and (
        "DCGM_SELECTOR" in rule.unbound_variables
    )
    if not value_gap and not gpu_corroborate:
        return rule
    return replace(
        rule,
        servers_not_recorded=exc.for_label(SERVER_PODS_LABEL) if value_gap else None,
        corroborate_not_recorded=gpu_corroborate,
    )


def pool_servers(cache: QueryCache, scope: core_scope.PoolScope) -> tuple[list[str] | None, str]:
    """The pool's server names for $DCGM_SELECTOR, or (None, why not)."""
    try:
        promql = render_names(SERVER_PODS_TEMPLATE, scope)
    except core_scope.ScopeError as exc:
        return None, str(exc)
    try:
        result = cache.query(promql, SERVER_PODS_LABEL)
    except (QueryError, RuleError) as exc:
        return None, f"the server-name question failed: {getattr(exc, 'detail', None) or exc}"
    pods = sorted({s.labels.get("pod", "") for s in result.samples} - {""})
    if not pods:
        return None, "the server-name question found no server for this pool"
    return pods, "ok"


def _reply_body(result: QueryResult) -> dict[str, Any]:
    """A parsed reply as a Prometheus body again, for detectors/core."""
    if result.result_type == "scalar":
        value = result.samples[0].value if result.samples else None
        return {"status": "success", "data": {"resultType": "scalar", "result": [0, repr(value)]}}
    return {
        "status": "success",
        "data": {
            "resultType": result.result_type,
            "result": [
                {"metric": dict(s.labels), "value": [0, repr(s.value)]} for s in result.samples
            ],
        },
    }


def _ask_traffic(cache: QueryCache) -> Any:
    def ask(key: str, label: str, promql: str) -> Any:
        try:
            return _reply_body(cache.query(promql, label, core_replies.CLUSTER))
        except ReplyNotRecordedError as exc:
            return core_traffic.Unavailable(exc.detail)
        except (QueryError, RuleError) as exc:
            return core_traffic.Unavailable(
                f"query failed: {getattr(exc, 'detail', None) or exc}"
            )
    return ask


def ask_traffic_questions(cache: QueryCache, form: str = "legacy") -> dict[str, Any]:
    """Ask the traffic questions of the day's form. A question that fails is
    Unavailable with the reason, never an empty reply: missing traffic is
    never zero."""
    ask = _ask_traffic(cache)
    return {key: ask(key, core_traffic.question_label(key, form), promql)
            for key, promql in core_traffic.tool_questions(form)}


def recorded_traffic(cache: QueryCache, client: Any, moment: str, *,
                     form: str | None = None) -> tuple[str, dict[str, Any]]:
    """(form, replies): the day's form from what the snapshot recorded (a
    live run asks the pods form, or --traffic-form's), and its questions
    asked through `cache`."""
    return core_traffic.recorded_sources(client, moment, ask=_ask_traffic(cache), form=form)


def snapshot_carry(snapshot_dir: Path | None) -> dict[str, Any] | None:
    """The snapshot day's frozen traffic carry, or None (no snapshot, no
    file). A file that cannot be used is said on stderr and not used."""
    if snapshot_dir is None:
        return None
    try:
        return core_traffic.day_carry(snapshot_dir)
    except ValueError as exc:
        LOG.warning("the day's traffic carry is not used: %s", exc)
        return None


def check_pool_traffic(
    cluster: core_scope.Cluster,
    pool_id: str,
    sources: Mapping[str, Any],
    previous: Mapping[str, Any] | None = None,
    *,
    form: str = "legacy",
    carry: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the whole check_traffic result, this pool's traffic block). A
    recorded day's endpoint lists (`sources["endpoints"]`) are passed on: the
    check uses them only when the day's carry says so."""
    result = core_traffic.check_traffic(
        cluster,
        sources.get("traffic"),
        [sources.get("epp_pools"), sources.get("epp_pools_fallback")],
        previous=previous,
        form=form,
        carry=carry,
        endpoints=sources.get("endpoints"),
    )
    return result, core_traffic.pool_block(result, pool_id)


def load_traffic_previous(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """The previous run's traffic discovery, from --traffic-previous.

    Accepted: the runner's discovery file (a "discovery" key), this tool's
    verdicts.json ("traffic_discovery"), a whole check_traffic result, or the
    discovery itself. Returns (discovery, problem); a file that cannot be
    used is a problem in plain words, and the run goes on without it."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"could not read {path}: {exc}"
    if isinstance(doc, Mapping):
        for key in ("discovery", "traffic_discovery"):
            if isinstance(doc.get(key), Mapping):
                return dict(doc[key]), None
        if doc.get("schema") == core_traffic.DISCOVERY_SCHEMA:
            return dict(doc), None
    return None, f"{path} holds no traffic discovery"


def log_traffic(block: Mapping[str, Any]) -> None:
    """Say what the check found, on stderr. Changes and stops are loud."""
    status = block.get("status")
    epps = ", ".join(block.get("epps") or []) or "none"
    LOG.info("traffic for pool %s: %s (EPPs in use: %s)", block.get("pool_id"), status, epps)
    if block.get("epp_rules_stopped"):
        LOG.warning(
            "EPP rules STOPPED for pool %s (traffic %s): %s",
            block.get("pool_id"), status, "; ".join(block.get("reasons") or []),
        )
    for change in block.get("changes") or []:
        LOG.warning("pool %s: %s", block.get("pool_id"), change)
    for item in block.get("to_confirm") or []:
        LOG.warning("pool %s: to confirm: %s", block.get("pool_id"), item)


# --------------------------------------------------------------------------- #
# Evaluation
# --------------------------------------------------------------------------- #


@dataclass
class Verdict:
    id: str
    title: str
    family: str
    verdict: str
    raw_verdict: str
    unit: str
    confidence: str
    confidence_note: str | None = None
    threshold_source: str | None = None
    threshold_note: str | None = None
    classification: str = "n/a"
    downgrade_applied: bool = False
    downgrade_reason: str | None = None
    downgrade_blocked_reason: str | None = None
    value: float | None = None
    value_fmt: str = "not collected"
    baseline: float | None = None
    baseline_date: str | None = None
    baseline_early: str | None = None
    drift_pct: float | None = None
    #: None: the fitting checks drift but the pool has no baseline entry.
    drift_exceeded: bool | None = False
    thresholds: dict[str, float] = field(default_factory=dict)
    compute: str | None = None
    by_label: str | None = None
    queries: dict[str, Any] = field(default_factory=dict)
    corroborate: dict[str, Any] = field(default_factory=dict)
    guards: list[dict[str, Any]] = field(default_factory=list)
    tripped_guards: list[dict[str, Any]] = field(default_factory=list)
    sub_verdicts: list[dict[str, Any]] | None = None
    missing_labels: list[str] | None = None
    unexpected_labels: list[str] | None = None
    explain: str = ""
    lookback: str = "1d"
    tags: list[str] = field(default_factory=list)
    skipped_reason: str | None = None
    error: dict[str, Any] | None = None
    #: From a snapshot: the labels of this rule's questions with no saved
    #: reply (value, guard, corroborate or downgrade). Shown when not empty.
    replies_not_recorded: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "family": self.family,
            "verdict": self.verdict,
            "raw_verdict": self.raw_verdict,
            "classification": self.classification,
            "downgrade_applied": self.downgrade_applied,
            "confidence": self.confidence,
            "confidence_note": (
                " ".join(self.confidence_note.split()) if self.confidence_note else None
            ),
            "unit": self.unit,
            "value": self.value,
            "value_fmt": self.value_fmt,
            "baseline": self.baseline,
            "baseline_date": self.baseline_date,
            "drift_pct": self.drift_pct,
            "drift_exceeded": self.drift_exceeded,
            "thresholds": self.thresholds,
            "threshold_source": self.threshold_source,
            "threshold_note": (
                " ".join(self.threshold_note.split()) if self.threshold_note else None
            ),
            "compute": self.compute,
            "queries": self.queries,
            "corroborate": self.corroborate,
            "guards": self.guards,
            "tripped_guards": self.tripped_guards,
            "explain": self.explain,
            "lookback": self.lookback,
            "tags": self.tags,
            "error": self.error,
        }
        if self.baseline_early is not None:
            out["baseline_early"] = self.baseline_early
        if self.downgrade_reason is not None:
            out["downgrade_reason"] = self.downgrade_reason
        if self.downgrade_blocked_reason is not None:
            out["downgrade_blocked_reason"] = self.downgrade_blocked_reason
        if self.by_label is not None:
            out["by_label"] = self.by_label
        if self.sub_verdicts is not None:
            out["sub_verdicts"] = self.sub_verdicts
            out["missing_labels"] = self.missing_labels or []
            out["unexpected_labels"] = self.unexpected_labels or []
        if self.skipped_reason is not None:
            out["skipped_reason"] = self.skipped_reason
        if self.replies_not_recorded:
            out["replies_not_recorded"] = list(self.replies_not_recorded)
        return out


def apply_thresholds(rule: Rule, value: float) -> str:
    """Pure threshold comparison. No saturation, no drift."""
    if rule.crit_above is not None and value > rule.crit_above:
        return "crit"
    if rule.crit_below is not None and value < rule.crit_below:
        return "crit"
    if rule.expect_nonzero and abs(value) <= rule.epsilon:
        return "warn"
    if rule.expect_zero and abs(value) > rule.epsilon:
        return "warn"
    if rule.warn_above is not None and value > rule.warn_above:
        return "warn"
    if rule.warn_below is not None and value < rule.warn_below:
        return "warn"
    if not rule.has_thresholds():
        return "info"
    return "ok"


def compute_drift(
    rule: Rule, value: float, baseline: float | None
) -> tuple[float | None, bool | None]:
    """Signed percent difference from baseline, plus the drift flag.

    A missing baseline, or a zero baseline, yields `None` rather than a
    division by zero or a fake 0.0%. When the fitting checks drift but the
    pool's baselines file has no entry for the rule (`rule.baseline_missing`),
    the flag is None too: unknown, not "no drift".
    """
    if rule.baseline_missing:
        return None, None
    if baseline is None or abs(baseline) <= DEFAULT_EPSILON:
        return None, False
    drift = (value - baseline) / abs(baseline) * 100.0
    drift = round(drift, 1)
    exceeded = (
        rule.baseline_drift_warn_pct is not None and abs(drift) > rule.baseline_drift_warn_pct
    )
    return drift, bool(exceeded)


#: downgrade_blocked_reason starts with this when the snapshot holds no reply
#: to the downgrade question (Phase 1 step 11).
DOWNGRADE_NOT_RECORDED = "saturation reply not recorded"


def _note_downgrade(verdict: "Verdict", rule: Rule, blocked: str | None) -> None:
    if blocked and blocked.startswith(DOWNGRADE_NOT_RECORDED):
        verdict.replies_not_recorded.append(f"{rule.id}/downgrade_saturation")


def apply_downgrade(
    rule: Rule, verdict: str, cache: QueryCache, lookback: str | None = None
) -> tuple[str, str, bool, str | None, str | None]:
    """Headroom cross-check.

    Returns (verdict, classification, applied, reason, blocked_reason).

    `lookback` fills $LOOKBACK in the saturation query (default: the rule's
    own lookback), so the gate covers the same window as the rule's value.

    If the saturation query is absent or unusable, the downgrade does NOT
    apply and the verdict keeps its raw severity. Failing to confirm low load
    must never be read as low load.
    """
    if rule.severity_if_saturated_below != "downgrade":
        return verdict, "n/a", False, None, None
    if verdict not in {"warn", "crit"}:
        return verdict, "n/a", False, None, None
    if rule.saturation_unavailable:
        return (
            verdict,
            "n/a",
            False,
            None,
            "saturation not asked: "
            + rule.saturation_unavailable
            + ". Headroom-vs-incident classification is unavailable, so the raw "
            "severity stands. Failing to confirm low load is not evidence of low load.",
        )

    promql = substitute_lookback(
        rule.saturation_query or rule.default_saturation_query, lookback or rule.lookback
    )
    try:
        result = cache.query(promql, f"{rule.id}/downgrade_saturation")
        if result.sample_count == 0:
            raise RuleError("empty_result", "saturation query returned no samples")
        saturation = result.scalar
    except ReplyNotRecordedError as exc:
        # Loud, never hidden as "absent": the snapshot lacks this reply. The
        # warning keeps its full strength.
        return (
            verdict,
            "n/a",
            False,
            None,
            f"{DOWNGRADE_NOT_RECORDED}: {exc.detail}. Headroom-vs-incident "
            "classification is unavailable, so the raw severity stands. A reply "
            "that was not recorded is not evidence of low load.",
        )
    except (QueryError, RuleError) as exc:
        del exc
        return (
            verdict,
            "n/a",
            False,
            None,
            "saturation metric absent — headroom-vs-incident classification is "
            "unavailable, so the raw severity stands. Failing to confirm low load "
            "is not evidence of low load.",
        )

    if saturation >= rule.saturation_threshold:
        return (
            verdict,
            "incident_candidate",
            False,
            f"pool saturation (busiest 1% of window) {saturation:.3f} >= "
            f"{rule.saturation_threshold:.2f}",
            None,
        )
    # One notch down, with `warn` as the floor.
    #
    # SPEC NOTE: 3.5's pseudocode also lists `warn -> info`, but 7.2's verdict
    # table and 8's prioritization order both contradict it. 7.2 shows
    # prefill-kv-imbalance, prefill-kv-imbalance-absolute and kv-utilization-cv
    # as final `warn` on an unsaturated cluster (saturation 0.147), and 8 lists
    # "`warn` with classification: headroom" as its own priority tier — a tier
    # that could never be populated if warn always became info. 7.2 is
    # authoritative. `info` stays reserved for its documented meaning: a rule
    # with no thresholds at all, publishing a number for the record.
    downgraded = "warn" if verdict == "crit" else verdict
    applied = downgraded != verdict
    return (
        downgraded,
        "headroom",
        applied,
        f"pool saturation (busiest 1% of window) {saturation:.3f} < "
        f"{rule.saturation_threshold:.2f}",
        None,
    )


def substitute_lookback(promql: str, lookback: str) -> str:
    return promql.replace("$LOOKBACK", lookback)


def _query_json(promql: str, result: QueryResult, unit: str) -> dict[str, Any]:
    out: dict[str, Any] = {"promql": promql, "sample_count": result.sample_count}
    if result.sample_count == 1:
        value = result.samples[0].value
        out["value"] = value
        out["value_fmt"] = format_number(value)
    else:
        out["value"] = None
        out["value_fmt"] = "not collected" if result.sample_count == 0 else "see sub_verdicts"
    del unit
    return out


def evaluate_rule(
    rule: Rule,
    cache: QueryCache,
    prior: Mapping[str, Verdict],
    *,
    global_lookback: str | None = None,
) -> Verdict:
    """Evaluate one rule. Order is strict and load-bearing (spec 3.4/5.6)."""
    lookback = global_lookback or rule.lookback
    verdict = Verdict(
        id=rule.id,
        title=rule.title,
        family=rule.family,
        verdict="error",
        raw_verdict="error",
        unit=rule.unit,
        confidence=rule.confidence,
        confidence_note=rule.confidence_note,
        threshold_source=rule.threshold_source,
        threshold_note=rule.threshold_note,
        compute=rule.compute,
        by_label=rule.by_label,
        baseline=rule.baseline,
        baseline_date=rule.baseline_date if rule.baseline is not None else None,
        baseline_early=(rule.baseline_early if (rule.baseline is not None
                                                or rule.baseline_by_label) else None),
        thresholds=rule.thresholds_dict(),
        lookback=lookback,
        tags=list(rule.tags),
    )

    # 1. Disabled.
    if not rule.enabled:
        verdict.verdict = verdict.raw_verdict = "skipped"
        verdict.skipped_reason = "disabled"
        verdict.value_fmt = "not evaluated"
        verdict.explain = f"Rule {rule.id} is parked (enabled: false). Nothing was queried."
        return verdict

    # 1a. The pool's fitting (rules/fitted.yaml). Not fitted, or an entry
    # that does not lint (issue #13): nothing says how to judge it here, so
    # nothing is asked (stopped). Off or blind: the fitting says so, with
    # why (skipped).
    if rule.fit_code:
        stopped = rule.fit_code in STOPPING_FIT_CODES
        verdict.verdict = verdict.raw_verdict = "stopped" if stopped else "skipped"
        verdict.skipped_reason = rule.fit_code
        verdict.value_fmt = "not evaluated"
        verdict.explain = (
            f"{rule.title}: not run for this pool. {rule.fit_reason}. No question was "
            "sent, so this says nothing about the pool, good or bad."
        )
        return verdict

    # 1b. A question this pool's scope cannot fill (bind_rule). Nothing is
    # asked: a question without the pool's scope could read another pool.
    if rule.unbound_reason and rule.servers_not_recorded is not None:
        return _not_recorded(verdict, rule, SERVER_PODS_LABEL, rule.servers_not_recorded)
    if rule.unbound_reason:
        verdict.verdict = verdict.raw_verdict = "stopped"
        verdict.skipped_reason = STOP_EPP if rule.epp_stopped else STOP_SCOPE
        verdict.value_fmt = "not evaluated"
        verdict.explain = (
            f"{rule.title}: stopped for this pool. {rule.unbound_reason}. No question "
            "was sent, so this says nothing about the pool, good or bad."
        )
        return verdict

    # 2. Preconditions.
    for dep_id in rule.requires:
        dep = prior.get(dep_id)
        if dep is None or dep.verdict in FAILISH_VERDICTS:
            verdict.verdict = verdict.raw_verdict = "skipped"
            verdict.skipped_reason = f"precondition_failed:{dep_id}"
            verdict.value_fmt = "not evaluated"
            state = dep.verdict if dep is not None else "not evaluated"
            verdict.explain = (
                f"Skipped: precondition {dep_id} is {state}, so this rule's numbers "
                "could not be trusted. Fix the precondition first."
            )
            return verdict
        if dep.verdict == "skipped":
            verdict.verdict = verdict.raw_verdict = "skipped"
            verdict.skipped_reason = f"{PRECONDITION_SKIPPED}:{dep_id}"
            verdict.value_fmt = "not evaluated"
            why = f" ({dep.skipped_reason})" if dep.skipped_reason else ""
            verdict.explain = (
                f"{rule.title}: not run for this pool. Its precondition {dep_id} was "
                f"not run here{why}, so nothing says this rule's numbers can be trusted. "
                "No question was sent, so this says nothing about the pool, good or bad."
            )
            return verdict

    # 3. ALL guards, BEFORE any value query.
    tripped: list[dict[str, Any]] = []
    for index, guard in enumerate(rule.guards):
        promql = substitute_lookback(guard.query, lookback)
        try:
            result = cache.query(promql, f"{rule.id}/guard[{index}]")
            fired = guard.trips(result)
        except ReplyNotRecordedError as exc:
            return _not_recorded(verdict, rule, f"{rule.id}/guard[{index}]", exc)
        except (QueryError, RuleError) as exc:
            # "We could not check whether the metric exists" is never the same
            # as "the metric exists."
            detail = getattr(exc, "detail", str(exc))
            verdict.verdict = verdict.raw_verdict = "error"
            verdict.value_fmt = "could not compute"
            verdict.error = {
                "reason": "guard_unavailable",
                "detail": (
                    f"guard query failed, so metric presence could not be verified: "
                    f"{detail}. A guard that cannot run is NOT a passing guard."
                ),
                "retryable": bool(getattr(exc, "retryable", False)),
            }
            verdict.guards.append(
                {
                    "kind": guard.kind,
                    "tripped": None,
                    "query": promql,
                    "observed": "guard query failed",
                }
            )
            verdict.explain = (
                f"{rule.title}: guard query failed, so we cannot say whether the metric "
                "is collected. Reported as an error, not as a pass."
            )
            return verdict
        entry: dict[str, Any] = {
            "kind": guard.kind,
            "tripped": fired,
            "query": promql,
            "observed": result.summary,
        }
        if guard.threshold is not None:
            entry["threshold"] = guard.threshold
        verdict.guards.append(entry)
        if fired:
            tripped.append(
                {
                    "kind": guard.kind,
                    "query": promql,
                    "message": guard.message,
                    "observed": result.summary,
                }
            )

    if tripped:
        verdict.verdict = verdict.raw_verdict = "absent"
        verdict.tripped_guards = tripped
        verdict.value = None
        verdict.value_fmt = "not collected"
        verdict.baseline = None
        verdict.baseline_date = None
        verdict.baseline_early = None
        verdict.drift_pct = None
        template = rule.explain_absent or (
            "{title} — metric not collected. A guard tripped, so no value is "
            "reported: this means we do not know, not that there is no problem."
        )
        if rule.explain_absent:
            try:
                verdict.explain = render_template(
                    template, _absent_context(rule, lookback)
                )
            except RuleError as exc:
                verdict.explain = f"{rule.title} — metric not collected. ({exc.detail})"
        else:
            verdict.explain = template.format(title=rule.title)
        verdict.explain = (
            verdict.explain + " Tripped guards: " + " | ".join(g["message"] for g in tripped)
        )
        return verdict

    # 4. Value and corroborate queries.
    try:
        if rule.compute == "share_by_label":
            return _evaluate_by_label(rule, cache, verdict, lookback)
        return _evaluate_scalar(rule, cache, verdict, lookback)
    except RuleError as exc:
        verdict.verdict = verdict.raw_verdict = "error"
        verdict.value = None
        verdict.value_fmt = "could not compute"
        verdict.error = {
            "reason": exc.reason,
            "detail": exc.detail,
            "retryable": exc.retryable,
        }
        verdict.explain = f"{rule.title} — could not compute: {exc.detail}"
        return verdict
    except ReplyNotRecordedError as exc:
        return _not_recorded(verdict, rule, exc.label or f"{rule.id}/value", exc)
    except QueryError as exc:
        verdict.verdict = verdict.raw_verdict = "error"
        verdict.value = None
        verdict.value_fmt = "could not compute"
        verdict.error = {
            "reason": "query_failed",
            "detail": exc.detail,
            "retryable": exc.retryable,
        }
        verdict.explain = f"{rule.title} — query failed: {exc.detail}"
        return verdict


def _not_recorded(
    verdict: Verdict, rule: Rule, label: str, exc: "ReplyNotRecordedError"
) -> Verdict:
    """The rule's verdict when one of its value or guard questions has no
    saved reply: `not_recorded`, value null, never 0 and never "absent"."""
    verdict.verdict = verdict.raw_verdict = NOT_RECORDED
    verdict.value = None
    verdict.value_fmt = NOT_RECORDED_TEXT
    verdict.drift_pct = None
    verdict.replies_not_recorded.append(label)
    verdict.error = {"reason": "reply_not_recorded", "detail": exc.detail, "retryable": False}
    verdict.explain = (
        f"{rule.title}: {NOT_RECORDED_TEXT}. The snapshot holds no reply to {label} at "
        f"{exc.moment}, so this rule could not be judged. This is a gap in the "
        "recording, not a fact about the pool."
    )
    return verdict


def _absent_context(rule: Rule, lookback: str) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "value": "not collected",
        "value_raw": "not collected",
        "baseline": format_value(rule.baseline, rule.unit) if rule.baseline is not None else "—",
        "baseline_date": rule.baseline_date,
        "drift_pct": "—",
        "verdict": "absent",
        "classification": "n/a",
        "label": "",
        "lookback": lookback,
    }
    for name in ("warn_above", "crit_above", "warn_below", "crit_below"):
        value = getattr(rule, name)
        ctx[name] = format_number(value) if value is not None else "—"
    for key in rule.value_queries():
        ctx[f"q.{key}"] = "not collected"
    for key in rule.corroborate:
        ctx[f"c.{key}"] = "not collected"
    return ctx


def _fetch_corroborate(
    rule: Rule, cache: QueryCache, lookback: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """Corroborate values. A failure here is recorded, never fatal."""
    out: dict[str, Any] = {}
    rendered: dict[str, str] = {}
    for name, promql_raw in rule.corroborate.items():
        promql = substitute_lookback(promql_raw, lookback)
        why_not = rule.corroborate_unavailable.get(name)
        if why_not and name in rule.corroborate_not_recorded:
            # It needed the pool's server names, and that reply was not
            # recorded in the snapshot: loud, never "not asked".
            out[name] = {
                "promql": promql,
                "value": None,
                "value_fmt": NOT_RECORDED_TEXT,
                "reply_not_recorded": True,
                "error": f"needs {SERVER_PODS_LABEL}, which has no saved reply: {why_not}",
            }
            rendered[name] = NOT_RECORDED_TEXT
            continue
        if why_not:
            # The pool's scope cannot fill this question: it is not sent.
            out[name] = {
                "promql": promql,
                "value": None,
                "value_fmt": "not asked",
                "not_asked": why_not,
            }
            rendered[name] = "not asked"
            continue
        try:
            result = cache.query(promql, f"{rule.id}/corroborate[{name}]")
            if result.sample_count == 0 and name in rule.corroborate_empty_means_zero:
                # The rule's presence guard passed and its value had a
                # sample, so the metric is there: no series passed the
                # count's filter, which is 0 (tool problem #10).
                out[name] = {
                    "promql": promql,
                    "value": 0.0,
                    "value_fmt": format_number(0.0),
                    "sample_count": 0,
                    "empty_means_zero": True,
                }
                rendered[name] = format_number(0.0)
                continue
            if result.sample_count == 0:
                out[name] = {
                    "promql": promql,
                    "value": None,
                    "value_fmt": "not collected",
                    "sample_count": 0,
                }
                rendered[name] = "not collected"
                continue
            value = result.scalar
        except ReplyNotRecordedError as exc:
            # Loud: never "not collected" (that means the metric is absent).
            out[name] = {
                "promql": promql,
                "value": None,
                "value_fmt": NOT_RECORDED_TEXT,
                "reply_not_recorded": True,
                "error": exc.detail,
            }
            rendered[name] = NOT_RECORDED_TEXT
            continue
        except (QueryError, RuleError) as exc:
            detail = getattr(exc, "detail", str(exc))
            out[name] = {
                "promql": promql,
                "value": None,
                "value_fmt": "not collected",
                "error": detail,
            }
            rendered[name] = "not collected"
            continue
        out[name] = {
            "promql": promql,
            "value": value,
            "value_fmt": format_number(value),
            "sample_count": 1,
        }
        rendered[name] = format_number(value)
    return out, rendered


def _evaluate_scalar(rule: Rule, cache: QueryCache, verdict: Verdict, lookback: str) -> Verdict:
    raw_values: dict[str, float] = {}
    for name, promql_raw in rule.value_queries().items():
        promql = substitute_lookback(promql_raw, lookback)
        try:
            result = cache.query(promql, f"{rule.id}/value[{name}]")
        except ReplyNotRecordedError as exc:
            raise exc.for_label(f"{rule.id}/value[{name}]") from None
        verdict.queries[name] = _query_json(promql, result, rule.unit)
        # `.scalar` is the one place empty / ambiguous / non-finite become
        # errors. An empty result after a PASSING guard is an error, not an ok
        # and not an absent: the guard is the thing that detects absence, so a
        # passing guard plus an empty value query means the guard is wrong, and
        # that deserves to be loud.
        raw_values[name] = result.scalar

    corrob_json, corrob_rendered = _fetch_corroborate(rule, cache, lookback)
    verdict.corroborate = corrob_json
    verdict.replies_not_recorded.extend(
        f"{rule.id}/corroborate[{name}]"
        for name, entry in corrob_json.items()
        if entry.get("reply_not_recorded")
    )

    reducer_name = rule.compute or "passthrough"
    reducer = REDUCERS.get(reducer_name)
    if reducer is None:
        raise RuleError("unknown_compute", f"no reducer named {reducer_name!r}")
    outcome = reducer(raw_values)
    if not outcome.ok:
        raise RuleError(outcome.error or "compute_failed", outcome.detail or "compute failed")
    value = outcome.value
    assert value is not None
    if not math.isfinite(value):
        raise RuleError("non_finite", f"computed value is not finite: {value!r}")

    verdict.value = value
    verdict.value_fmt = format_value(value, rule.unit)

    raw_verdict = apply_thresholds(rule, value)
    verdict.raw_verdict = raw_verdict
    (
        final,
        classification,
        applied,
        reason,
        blocked,
    ) = apply_downgrade(rule, raw_verdict, cache, lookback)
    verdict.verdict = final
    verdict.classification = classification
    verdict.downgrade_applied = applied
    verdict.downgrade_reason = reason
    verdict.downgrade_blocked_reason = blocked
    _note_downgrade(verdict, rule, blocked)

    drift, exceeded = compute_drift(rule, value, rule.baseline)
    verdict.drift_pct = drift
    verdict.drift_exceeded = exceeded

    context = _render_context(rule, verdict, raw_values, corrob_rendered, lookback, label=None)
    verdict.explain = render_template(rule.explain, context)
    return verdict


def _render_context(
    rule: Rule,
    verdict: Verdict,
    raw_values: Mapping[str, float],
    corrob_rendered: Mapping[str, str],
    lookback: str,
    label: str | None,
    *,
    value: float | None = None,
    baseline: float | None = None,
    drift_pct: float | None = None,
) -> dict[str, Any]:
    effective_value = verdict.value if value is None else value
    effective_baseline = rule.baseline if baseline is None else baseline
    effective_drift = verdict.drift_pct if drift_pct is None else drift_pct
    ctx: dict[str, Any] = {
        "value": format_value(effective_value, rule.unit),
        "value_raw": repr(effective_value),
        "baseline": (
            format_value(effective_baseline, rule.unit) if effective_baseline is not None else "—"
        ),
        "baseline_date": rule.baseline_date,
        "drift_pct": f"{effective_drift:.1f}" if effective_drift is not None else "—",
        "verdict": verdict.verdict,
        "classification": verdict.classification,
        "label": label if label is not None else "",
        "lookback": lookback,
    }
    for name in ("warn_above", "crit_above", "warn_below", "crit_below"):
        threshold = getattr(rule, name)
        ctx[name] = format_number(threshold) if threshold is not None else "—"
    for key, raw in raw_values.items():
        ctx[f"q.{key}"] = format_number(raw)
    for key, text in corrob_rendered.items():
        ctx[f"c.{key}"] = text
    return ctx


def _evaluate_by_label(rule: Rule, cache: QueryCache, verdict: Verdict, lookback: str) -> Verdict:
    assert rule.by_label
    parts_promql = substitute_lookback(rule.queries["parts"], lookback)
    whole_promql = substitute_lookback(rule.queries["whole"], lookback)
    try:
        parts_result = cache.query(parts_promql, f"{rule.id}/value[parts]")
    except ReplyNotRecordedError as exc:
        raise exc.for_label(f"{rule.id}/value[parts]") from None
    try:
        whole_result = cache.query(whole_promql, f"{rule.id}/value[whole]")
    except ReplyNotRecordedError as exc:
        raise exc.for_label(f"{rule.id}/value[whole]") from None

    verdict.queries["parts"] = _query_json(parts_promql, parts_result, rule.unit)
    verdict.queries["whole"] = _query_json(whole_promql, whole_result, rule.unit)

    if parts_result.sample_count == 0:
        raise RuleError(
            "empty_result",
            f"by_label query returned no samples after a passing guard: {parts_promql}. "
            "A guard is the thing that detects absence, so this is a rule bug.",
        )
    # A NaN part compares as under every level, so it would read `ok`; an
    # infinite one has no share. Refused, as `.scalar` refuses a lone value.
    for sample in parts_result.samples:
        if not math.isfinite(sample.value):
            raise RuleError(
                "non_finite",
                f"by_label query returned a non-finite value {sample.value!r} for "
                f"{rule.by_label}={sample.labels.get(rule.by_label, '')!r}: {parts_promql}",
            )
    whole = whole_result.scalar
    if abs(whole) <= DEFAULT_EPSILON:
        raise RuleError(
            "zero_denominator",
            f"share_by_label: whole = {format_number(whole)}, so per-label shares are "
            "undefined. Never reported as 0%.",
        )

    corrob_json, corrob_rendered = _fetch_corroborate(rule, cache, lookback)
    verdict.corroborate = corrob_json
    verdict.replies_not_recorded.extend(
        f"{rule.id}/corroborate[{name}]"
        for name, entry in corrob_json.items()
        if entry.get("reply_not_recorded")
    )

    verdict.value = None
    verdict.value_fmt = "see sub_verdicts"

    sub: list[dict[str, Any]] = []
    # A by_label rule's top-level verdict is a roll-up of its sub-verdicts, so
    # the floor is `ok` even with no scalar thresholds: the rule did say
    # something about every label it found. `info` is for a rule that publishes
    # one bare number and makes no claim at all.
    worst = "ok"
    severity_rank = {"ok": 0, "info": 0, "warn": 1, "crit": 2}
    any_drift = False
    seen_labels: list[str] = []

    for sample in sorted(parts_result.samples, key=lambda s: -s.value):
        label = sample.labels.get(rule.by_label, "")
        seen_labels.append(label)
        share = sample.value / whole * 100.0
        sub_verdict = apply_thresholds(rule, share)
        baseline = rule.baseline_by_label.get(label)
        drift, exceeded = compute_drift(rule, share, baseline)
        any_drift = any_drift or bool(exceeded)
        context = _render_context(
            rule,
            verdict,
            {"parts": sample.value, "whole": whole},
            corrob_rendered,
            lookback,
            label=label,
            value=share,
            baseline=baseline,
            drift_pct=drift,
        )
        context["verdict"] = sub_verdict
        sub.append(
            {
                "label": label,
                "value": share,
                "value_fmt": format_value(share, rule.unit),
                "baseline": baseline,
                "drift_pct": drift,
                "drift_exceeded": exceeded,
                "verdict": sub_verdict,
                "explain": render_template(rule.explain, context),
            }
        )
        if severity_rank.get(sub_verdict, 0) > severity_rank.get(worst, 0):
            worst = sub_verdict

    verdict.sub_verdicts = sub
    verdict.missing_labels = sorted(set(rule.baseline_by_label) - set(seen_labels))
    # A label is "new" only against a list of known labels. With no label
    # baselines at all (none learned yet), nothing is known, so none is new.
    verdict.unexpected_labels = (sorted(set(seen_labels) - set(rule.baseline_by_label))
                                 if rule.baseline_by_label else [])
    verdict.drift_exceeded = None if (rule.baseline_missing and not any_drift) else any_drift
    verdict.raw_verdict = worst
    (
        final,
        classification,
        applied,
        reason,
        blocked,
    ) = apply_downgrade(rule, worst, cache, lookback)
    verdict.verdict = final
    verdict.classification = classification
    verdict.downgrade_applied = applied
    verdict.downgrade_reason = reason
    verdict.downgrade_blocked_reason = blocked
    _note_downgrade(verdict, rule, blocked)
    verdict.explain = " ".join(s["explain"] for s in sub)
    if verdict.missing_labels:
        verdict.explain += (
            " MISSING LABELS: "
            + ", ".join(verdict.missing_labels)
            + " had a baseline but no series today — a disappeared label value is "
            "itself a finding, not a zero."
        )
    if verdict.unexpected_labels:
        verdict.explain += " NEW LABELS: " + ", ".join(verdict.unexpected_labels) + "."
    return verdict


# --------------------------------------------------------------------------- #
# Report input classification (constraint C3, reader side)
# --------------------------------------------------------------------------- #


def classify_report_input(path: str | os.PathLike[str]) -> str:
    """Return "ok" or "collection_failed" for a verdicts.json path.

    An empty file, a missing file, invalid JSON, or a file lacking
    `run_complete: true` is a failed collection. It is NEVER "no findings".
    Ships in the package so no caller has to re-implement this judgement.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return "collection_failed"
    if not text.strip():
        return "collection_failed"
    try:
        doc = json.loads(text)
    except ValueError:
        return "collection_failed"
    if not isinstance(doc, Mapping):
        return "collection_failed"
    if doc.get("run_complete") is not True:
        return "collection_failed"
    if not doc.get("schema_version"):
        return "collection_failed"
    return "ok"


# --------------------------------------------------------------------------- #
# Atomic writes
# --------------------------------------------------------------------------- #


def write_json_atomic(path: Path, doc: Mapping[str, Any]) -> None:
    """Write to a temp file, fsync, then os.replace (detectors/core, files.py).
    A truncated JSON file must never be readable.

    NaN stays allowed here, as before: a query's raw sample can be NaN, and
    verdicts.json shows it under `queries` (the verdict itself is an error)."""
    core_files.atomic_write_json(
        path, doc, indent=2, sort_keys=False, ensure_ascii=False, allow_nan=True
    )


# --------------------------------------------------------------------------- #
# The run subcommand
# --------------------------------------------------------------------------- #


def _utc_now() -> datetime:
    return core_timing.utc_now()


def _iso(dt: datetime) -> str:
    return core_timing.format_rfc3339(dt)


def execute_run(
    rules: Sequence[Rule],
    cache: QueryCache,
    *,
    global_lookback: str | None,
    budget_s: float = RUN_BUDGET_S,
    started_monotonic: float | None = None,
) -> tuple[list[Verdict], bool]:
    """Evaluate the pack. Sanity family first (requires depends on it).

    Returns (verdicts, budget_exceeded). Unfinished rules on overrun get
    verdict `error`, reason `run_budget_exceeded`.
    """
    start = _time_module.monotonic() if started_monotonic is None else started_monotonic
    prior: dict[str, Verdict] = {}
    results: dict[str, Verdict] = {}
    budget_exceeded = False

    waves: list[list[Rule]] = [
        [r for r in rules if r.family == "sanity"],
        [r for r in rules if r.family != "sanity"],
    ]

    for wave in waves:
        for rule in wave:
            if _time_module.monotonic() - start > budget_s:
                budget_exceeded = True
                results[rule.id] = _budget_error(rule, global_lookback)
                continue
            try:
                verdict = evaluate_rule(rule, cache, prior, global_lookback=global_lookback)
            except Exception as exc:  # no exception escapes the rule boundary
                verdict = Verdict(
                    id=rule.id,
                    title=rule.title,
                    family=rule.family,
                    verdict="error",
                    raw_verdict="error",
                    unit=rule.unit,
                    confidence=rule.confidence,
                    confidence_note=rule.confidence_note,
                    threshold_source=rule.threshold_source,
                    threshold_note=rule.threshold_note,
                    value_fmt="could not compute",
                    lookback=global_lookback or rule.lookback,
                    tags=list(rule.tags),
                    error={
                        "reason": "internal_error",
                        "detail": f"{type(exc).__name__}: {exc}",
                        "retryable": False,
                    },
                    explain=f"{rule.title} — internal error, see the error block.",
                )
            results[rule.id] = verdict
            prior[rule.id] = verdict

    ordered = [results[r.id] for r in rules if r.id in results]
    return ordered, budget_exceeded


def skipped_questions(
    rules: Sequence[Rule],
    verdicts: Sequence[Verdict],
    already_sent: Iterable[str],
    *,
    global_lookback: str | None,
) -> list[tuple[str, str]]:
    """The value and corroborate questions the run did not send because a
    guard said the data is absent. Returns (label, query) pairs.

    Found from the run's own verdicts: every rule whose verdict is `absent`
    (only a tripped guard produces that). Its value queries, then its
    corroborate queries, in rule order, with `$LOOKBACK` filled the same way
    the run would have. Anything the run already sent (another rule asked the
    same text) or that is listed twice is dropped. Labels get `+skipped`.
    """
    by_id = {r.id: r for r in rules}
    seen = {_normalize_query(q) for q in already_sent}
    out: list[tuple[str, str]] = []
    for verdict in verdicts:
        rule = by_id.get(verdict.id)
        if rule is None or verdict.verdict != "absent" or not verdict.tripped_guards:
            continue
        lookback = global_lookback or rule.lookback
        parts = [(f"value[{n}]", q) for n, q in rule.value_queries().items()]
        parts += [
            (f"corroborate[{n}]", q)
            for n, q in rule.corroborate.items()
            if n not in rule.corroborate_unavailable  # not this pool's question
        ]
        for part, raw in parts:
            promql = substitute_lookback(raw, lookback)
            key = _normalize_query(promql)
            if key in seen:
                continue
            seen.add(key)
            out.append((f"{rule.id}/{part}{RECORD_SKIPPED_SUFFIX}", promql))
    return out


def send_skipped_questions(
    questions: Sequence[tuple[str, str]],
    client: Any,
    timeout: float,
    recorder: ReplyRecorder,
) -> int:
    """Ask each skipped question once and record the reply (decision A9).

    Runs only after the run's outputs are written, on its own client and its
    own cache, so it cannot change a verdict. A failure is recorded, never
    raised. Returns how many were sent.
    """
    cache = QueryCache(client, timeout, recorder)
    sent = 0
    try:
        for label, promql in questions:
            sent += 1
            try:
                cache.query(promql, label)
            except Exception:  # already recorded; never fatal
                continue
    finally:
        client.close()
    return sent


def _budget_error(rule: Rule, global_lookback: str | None) -> Verdict:
    return Verdict(
        id=rule.id,
        title=rule.title,
        family=rule.family,
        verdict="error",
        raw_verdict="error",
        unit=rule.unit,
        confidence=rule.confidence,
        confidence_note=rule.confidence_note,
        threshold_source=rule.threshold_source,
        threshold_note=rule.threshold_note,
        value_fmt="could not compute",
        lookback=global_lookback or rule.lookback,
        tags=list(rule.tags),
        error={
            "reason": "run_budget_exceeded",
            "detail": f"the {RUN_BUDGET_S:.0f}s run budget was exhausted before this "
            "rule was evaluated",
            "retryable": True,
        },
        explain=f"{rule.title} — not evaluated: the run budget was exhausted.",
    )


def count_verdicts(verdicts: Sequence[Verdict]) -> dict[str, int]:
    counts = {
        "total": len(verdicts),
        "ok": 0,
        "warn": 0,
        "crit": 0,
        "info": 0,
        "absent": 0,
        "skipped": 0,
        "stopped": 0,
        "not_recorded": 0,
        "error": 0,
        "drift_exceeded": 0,
    }
    for verdict in verdicts:
        if verdict.verdict in counts:
            counts[verdict.verdict] += 1
        if verdict.drift_exceeded:
            counts["drift_exceeded"] += 1
    return counts


def run_exit_code(
    counts: Mapping[str, int], budget_exceeded: bool, replies_missing: int = 0
) -> int:
    """`replies_missing`: questions with no saved reply (from a snapshot).
    Any of them makes the run partial, even when no verdict is not_recorded
    (a corroborate value, the downgrade, the traffic check)."""
    if budget_exceeded:
        return EXIT_BUDGET
    if (
        counts.get("absent", 0)
        or counts.get("error", 0)
        or counts.get("stopped", 0)
        or counts.get("not_recorded", 0)
        or replies_missing
    ):
        return EXIT_DEGRADED
    if counts.get("warn", 0) or counts.get("crit", 0):
        return EXIT_FINDINGS
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Last-run marker (optional)
# --------------------------------------------------------------------------- #


def write_last_run_marker(
    state_dir: Path,
    *,
    finished_at: str,
    exit_code: int,
    run_complete: bool,
    newest_sample_at: str | None,
    verdicts_path: str,
    rules_sha: str,
) -> bool:
    """Written by `run` only, at the very end. Never by `status`.

    A failed marker write logs one INFO line and changes nothing else: it
    never alters the run's exit code and never fails the run.
    """
    doc = {
        "schema_version": SCHEMA_VERSION,
        "finished_at": finished_at,
        "exit_code": exit_code,
        "run_complete": run_complete,
        "newest_sample_at": newest_sample_at,
        "verdicts_path": verdicts_path,
        "rules_dir_sha256": rules_sha,
        "script_version": SCRIPT_VERSION,
    }
    try:
        write_json_atomic(state_dir / "last_run.json", doc)
        return True
    except OSError as exc:
        LOG.info("could not write the last-run marker (%s); carrying on", exc)
        return False


def read_last_run_marker(state_dir: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read-only. Returns (marker, problem). A bad marker degrades to unknown,
    never to a guess."""
    path = state_dir / "last_run.json"
    if not path.is_file():
        return None, None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "last-run marker is unreadable"
    if not isinstance(doc, Mapping):
        return None, "last-run marker is unreadable"
    return dict(doc), None


# --------------------------------------------------------------------------- #
# The status subcommand — advisory only. Runs NO rules.
# --------------------------------------------------------------------------- #


def build_status(
    *,
    lint_result: Mapping[str, Any],
    last_run: Mapping[str, Any],
    prometheus: Mapping[str, Any],
    safety_error: str | None,
) -> dict[str, Any]:
    """Assemble the status document, including the advisory hint.

    Decision table, top to bottom, first match wins (spec 5.10.4).
    """
    if safety_error:
        hint, reason = "blocked", f"Startup safety check failed: {safety_error}"
    elif not lint_result["ok"]:
        failed = [name for name, state in lint_result["checks"].items() if state == "fail"]
        detail = (" (" + ", ".join(failed) + ")") if failed else ""
        hint = "blocked"
        reason = (
            f"Lint failed: {len(lint_result['errors'])} error(s){detail}. "
            "Rules would not load."
        )
    elif not prometheus["reachable"]:
        hint = "blocked"
        reason = (
            f"Prometheus unreachable at {prometheus.get('url')}: "
            f"{prometheus.get('error') or 'no response'}."
        )
    elif not last_run["known"]:
        hint = "run"
        reason = (
            "No prior run recorded, so freshness cannot be compared. Nothing is blocking."
        )
    elif (
        prometheus.get("newest_sample_at")
        and last_run.get("newest_sample_at")
        and _parse_iso(str(prometheus["newest_sample_at"]))
        and _parse_iso(str(last_run["newest_sample_at"]))
        and _parse_iso(str(prometheus["newest_sample_at"]))
        <= _parse_iso(str(last_run["newest_sample_at"]))
    ):
        hint = "no_new_data"
        reason = (
            "Newest scrape is not newer than the data the last run saw. "
            "Running again would mostly repeat the last run."
        )
    else:
        hint = "run"
        newest = prometheus.get("newest_sample_at")
        seen = last_run.get("newest_sample_at")
        if newest and seen:
            delta = _parse_iso(str(newest)) - _parse_iso(str(seen))  # type: ignore[operator]
            reason = (
                "Lint clean. Prometheus reachable. Newest scrape is "
                f"{_short_delta(delta)} newer than the data the last run saw."
            )
        else:
            reason = (
                "Lint clean. Prometheus reachable. The last run recorded no scrape "
                "timestamp, so freshness cannot be compared."
            )

    doc = {
        "schema_version": SCHEMA_VERSION,
        "subcommand": "status",
        "checked_at": _iso(_utc_now()),
        "lint": dict(lint_result),
        "last_run": dict(last_run),
        "prometheus": dict(prometheus),
        "recommend": hint,
        "reason": reason,
        "advisory_only": True,
    }
    return status_doc(doc)


def status_doc(doc: dict[str, Any]) -> dict[str, Any]:
    """Identity. The seam exists so the inertness test can bound the region of
    source that is allowed to mention the advisory field name."""
    return doc


def status_exit_code(doc: Mapping[str, Any]) -> int:
    """Map a status document to its exit code.

    `status` codes are a separate, non-overlapping set from `run`'s on
    purpose: a wrapper must not be able to read "status: nothing new" as
    "run: found warnings".
    """
    hint = doc["recommend"]
    if hint == "blocked":
        reason = doc.get("reason", "")
        if reason.startswith("Startup safety check failed"):
            return EXIT_STATUS_SAFETY
        if reason.startswith("Lint failed"):
            return EXIT_STATUS_LINT
        return EXIT_STATUS_UNREACHABLE
    if hint == "no_new_data":
        return EXIT_STATUS_NO_NEW_DATA
    return EXIT_STATUS_READY


def _parse_iso(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _short_delta(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    hours = seconds // 3600
    if hours >= 1:
        return f"{hours}h"
    minutes = seconds // 60
    if minutes >= 1:
        return f"{minutes}m"
    return f"{seconds}s"


def _epoch_to_iso(epoch: float) -> str:
    return _iso(datetime.fromtimestamp(float(epoch), tz=timezone.utc))


# --------------------------------------------------------------------------- #
# Rule history — a local, append-only record of how each rule behaved.
#
# Why this exists: a single run cannot tell you whether a rule is any good.
# To know when to tweak, remove or add a rule you need (1) every run's
# results kept, (2) what a person did about each firing, (3) the problems no
# rule caught, and (4) when each rule's definition changed. These four live
# under <state_dir>/history/ as JSON Lines files (one JSON object per line).
#
# History never changes a verdict or an exit code, and nothing here talks to
# the network. `history`, `label`, `miss` and `import-history` read and write
# local files only.
# --------------------------------------------------------------------------- #

HISTORY_SCHEMA_VERSION = "1"
HISTORY_DIRNAME = "history"
HISTORY_RUNS_FILE = "runs.jsonl"
HISTORY_LABELS_FILE = "labels.jsonl"
HISTORY_MISSES_FILE = "misses.jsonl"

#: A rule "fired" when its verdict is one of these. `drift_exceeded` is a
#: separate signal (see Rule.has_thresholds) and is counted on its own.
FIRED_VERDICTS = frozenset({"warn", "crit"})
#: Verdicts that mean "we could not see", not "all is well".
BLIND_VERDICTS = frozenset({"absent", "error"})
#: Verdicts that say nothing about the rule itself: the rule was stopped for
#: the pool, or its reply was not recorded in the snapshot. Such a day is not
#: a day with data for that rule.
NOT_JUDGED_VERDICTS = frozenset({"stopped", "not_recorded"})

#: What a person did about one firing. Kept short on purpose: a label that
#: takes thought to choose is a label nobody records.
LABEL_OUTCOMES = ("acted", "already_knew", "ignored", "wrong")
MISS_SOURCES = ("peer-group", "headroom-ledger", "incident", "manual", "other")

#: Threshold sources whose silence is expected. An `any_occurrence` rule
#: (preemptions, NIXL failures) and a `structural` rule (is it scraped?)
#: should stay quiet for months; quiet is not a sign they are dead.
QUIET_IS_EXPECTED_SOURCES = frozenset({"any_occurrence", "structural"})

#: The levels at which `history` raises a review flag. Every one is
#: hand_picked (2026-11-18): a starting point for review, not a measured
#: limit. CONVENTIONS.md section 10 lists them. They only decide which rules
#: get looked at; they never change a verdict.
REVIEW_LEVELS: dict[str, float] = {
    # noisy: fires on at least this share of days that have data ...
    "noisy_fire_share": 0.5,
    # ... once there are at least this many days of data.
    "noisy_min_days": 7,
    # not_actionable: at least this many labels, and at least this share of
    # them are `ignored` or `already_knew`.
    "not_actionable_min_labels": 3,
    "not_actionable_share": 0.67,
    # silent: never fired across at least this many days of data.
    "silent_min_days": 14,
    # near_line: never fired, but the closest day came within this share of
    # the warn (or crit) level, once there are noisy_min_days of data. A
    # value sitting exactly on the line is not flagged: that is a rule built
    # to warn on any drop (scrape coverage, for example), not a near miss.
    "near_line_share": 0.8,
    # blind: absent or error on at least this many days.
    "blind_min_days": 3,
    # stale_baseline: baseline_date older than this many days.
    "stale_baseline_days": 90,
}
REVIEW_LEVELS_SOURCE = "hand_picked"
REVIEW_LEVELS_NOTE = (
    "Picked on 2026-11-18 as a starting point. They decide which rules get "
    "reviewed, not what is healthy. Move them to measured once there is "
    "enough labelled history to judge them."
)
DEFAULT_HISTORY_DAYS = 30


class HistoryError(Exception):
    """The history files could not be read or written."""


def counts_in_history(run: Mapping[str, Any]) -> bool:
    """History counts live and snapshot runs, never what-if runs
    (core.timing.HISTORY_RUN_KINDS). A record from before run kinds existed
    has none; its `source` ("live", "fixture", "import") decides as before."""
    kind = run.get("run_kind") or run.get("source")
    return kind != "whatif"


def _entry_rank(entry: Mapping[str, Any], key: str) -> tuple[bool, str]:
    """Which of several lines for one rule in one window wins: a line that
    judged the rule beats one that could not (stopped, not recorded), and
    among equals the latest data_at wins. So a later run that could not
    judge never wipes out an earlier judgement of the same day."""
    return (entry.get("verdict") not in NOT_JUDGED_VERDICTS, key)


def _run_pool(run: Mapping[str, Any]) -> str | None:
    pool = run.get("pool_id")
    return str(pool) if pool else None


def _pool_matches(run: Mapping[str, Any], pool_id: str | None) -> bool:
    """A line counts for `pool_id` when it names that pool, or names none
    (a line from before pools existed). With no pool asked for, every line."""
    found = _run_pool(run)
    return pool_id is None or found is None or found == pool_id


def history_dir(state_dir: Path) -> Path:
    return state_dir / HISTORY_DIRNAME


def window_id_for(dt: datetime) -> str:
    """CONVENTIONS.md section 7: the 24h UTC window containing the data
    instant, `W24-YYYYMMDD`. Same rule as the peer-group tool: the window is
    keyed on the instant the queries were evaluated at, never on wall-clock
    time when someone happened to run the command."""
    return core_timing.window_id(dt)


def parse_window(text: str) -> str:
    """Accept `W24-YYYYMMDD` or `YYYY-MM-DD`; return the window id."""
    text = text.strip()
    if re.fullmatch(r"W24-\d{8}", text):
        datetime.strptime(text[4:], "%Y%m%d")  # raises ValueError if not a date
        return text
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return "W24-" + datetime.strptime(text, "%Y-%m-%d").strftime("%Y%m%d")
    raise ValueError(f"not a window id or date: {text!r} (use W24-YYYYMMDD or YYYY-MM-DD)")


def _window_date(window_id: str) -> datetime:
    return datetime.strptime(window_id[4:], "%Y%m%d").replace(tzinfo=timezone.utc)


def rule_definition_hashes(
    rules_dir: Path,
    scope: core_scope.PoolScope | None = None,
    fitting: core_facts.PoolFitting | None = None,
    baselines: core_facts.PoolBaselines | None = None,
    extra_dir: Path | None = None,
) -> dict[str, str]:
    """A short hash of each rule's YAML definition, keyed by rule id.

    Stored with every history record, so the report can say "this rule's
    definition changed on day X" without anyone keeping a manual log of when.
    The *why* still belongs in a human-written change note. Best effort: a
    file that will not parse contributes nothing (lint reports it).

    With the pool's scope, each rule is hashed with the pool's names filled
    in, so a rule counts as changed when what it asks changes, not when the
    same question is spelled with variables.

    With the pool's fitting and baselines, each rule's levels, threshold
    source and note and baselines are hashed with it, as if written in the
    rule (names filled in the same way), so a rule's hash moves when how it
    is judged moves, and not when those facts only moved to the workspace."""
    out: dict[str, str] = {}
    if not rules_dir.is_dir():
        return out

    def words(value: Any) -> Any:
        if scope is None:
            return value
        if isinstance(value, str):
            try:
                return render_words(value, scope)
            except core_scope.ScopeError:
                return value
        if isinstance(value, Mapping):
            return {words(k): v for k, v in value.items()}
        return value
    for path in rule_files(rules_dir, extra_dir):
        try:
            parsed = yaml.safe_load(rule_file_text(path, scope))
        except (OSError, LintError, yaml.YAMLError):
            continue
        if not isinstance(parsed, list):
            continue
        for raw in parsed:
            if isinstance(raw, Mapping) and isinstance(raw.get("id"), str):
                raw = dict(raw)
                old_ids = [str(x) for x in (raw.get("old_ids") or ())]
                fit = _pool_entry(fitting, raw["id"], old_ids) if fitting is not None else None
                base = (_pool_entry(baselines, raw["id"], old_ids)
                        if baselines is not None else None)
                for extra in (fit, base):
                    if extra is not None:
                        raw.update({k: words(v) for k, v in extra.rule_fields().items()})
                canonical = json.dumps(raw, sort_keys=True, default=str)
                out[raw["id"]] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return out


def _compact_verdict(v: Mapping[str, Any], rule_sha: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": v.get("id"),
        "family": v.get("family"),
        "verdict": v.get("verdict"),
        "raw_verdict": v.get("raw_verdict"),
        "value": v.get("value"),
        "unit": v.get("unit"),
        "thresholds": v.get("thresholds") or {},
        "threshold_source": v.get("threshold_source"),
        "baseline": v.get("baseline"),
        "baseline_date": v.get("baseline_date"),
        "drift_exceeded": bool(v.get("drift_exceeded")),
        "tags": list(v.get("tags") or []),
        "rule_sha": rule_sha,
    }
    error = v.get("error")
    if isinstance(error, Mapping):
        out["error_reason"] = error.get("reason")
    subs = v.get("sub_verdicts")
    if isinstance(subs, list):
        out["sub"] = [
            {
                "label": s.get("label"),
                "verdict": s.get("verdict"),
                "value": s.get("value"),
                "drift_exceeded": bool(s.get("drift_exceeded")),
            }
            for s in subs
            if isinstance(s, Mapping)
        ]
    return out


def history_record_from_doc(
    doc: Mapping[str, Any],
    *,
    source: str,
    exit_code: int | None,
    verdicts_path: str | None,
    rule_hashes: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Turn one verdicts.json document into one history line."""
    run = doc.get("run") if isinstance(doc.get("run"), Mapping) else {}
    data_at_text = run.get("evaluated_at") or run.get("started_at")
    data_at = _parse_iso(str(data_at_text)) if data_at_text else None
    if data_at is None:
        raise HistoryError("verdicts document has no usable run.started_at")
    if data_at.tzinfo is None:
        data_at = data_at.replace(tzinfo=timezone.utc)
    hashes = rule_hashes or {}
    verdicts = [v for v in doc.get("verdicts") or [] if isinstance(v, Mapping)]
    header = doc.get("header") if isinstance(doc.get("header"), Mapping) else {}
    cluster = run.get("cluster") if isinstance(run.get("cluster"), Mapping) else {}
    return {
        "history_schema": HISTORY_SCHEMA_VERSION,
        "cluster_id": header.get("cluster_id") or cluster.get("cluster_id"),
        "pool_id": header.get("pool_id") or cluster.get("pool_id"),
        "run_kind": header.get("run_kind"),
        "run_id": run.get("id") or run.get("started_at"),
        "window_id": window_id_for(data_at),
        "data_at": _iso(data_at.astimezone(timezone.utc)),
        "started_at": run.get("started_at"),
        "source": source,
        "run_complete": bool(doc.get("run_complete")),
        "partial": bool(doc.get("partial")),
        "exit_code": exit_code,
        "lookback": run.get("default_lookback"),
        "rules_dir_sha256": run.get("rules_dir_sha256"),
        "script_version": run.get("script_version"),
        "verdicts_path": verdicts_path,
        "rules": [_compact_verdict(v, hashes.get(str(v.get("id")))) for v in verdicts],
    }


def _append_jsonl(path: Path, obj: Mapping[str, Any]) -> None:
    """Add one line at the end, under an exclusive lock.

    The file is rewritten with temp file + rename (detectors/core, files.py),
    so a crash leaves the old file or the new one, never a torn line. The
    lock is on the folder, because the rename swaps the file itself."""
    import fcntl  # stdlib, POSIX only; imported here so lint/run never need it

    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n"
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        try:
            old = path.read_bytes() if path.is_file() else b""
            core_files.atomic_write_bytes(path, old + line.encode("utf-8"))
        finally:
            fcntl.flock(folder, fcntl.LOCK_UN)
    finally:
        os.close(folder)


def _read_jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Return (records, unreadable_line_count). A missing file is empty.
    A bad line is counted and skipped, never guessed at."""
    if not path.is_file():
        return [], 0
    records: list[dict[str, Any]] = []
    bad = 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HistoryError(f"cannot read {path}: {exc}") from exc
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict):
            records.append(obj)
        else:
            bad += 1
    return records, bad


def append_run_history(state_dir: Path, record: Mapping[str, Any]) -> bool:
    """Called by `run` after verdicts.json is written. A failure logs one
    WARNING and changes nothing else: never the exit code, never the run."""
    try:
        _append_jsonl(history_dir(state_dir) / HISTORY_RUNS_FILE, record)
        return True
    except OSError as exc:
        LOG.warning(
            "could not append to rule history (%s); this run will show as a "
            "gap in `history`",
            exc,
        )
        return False


def state_span(state_dir: Path) -> dict[str, Any]:
    """Read only: which pool a state folder's history is for, and the days
    its runs cover (seed capture, ascender/snapshot/seeds.py).

    {"present", "pools", "clusters", "window_seconds", "first_window",
    "last_window", "windows": {window index: "data" | "gap"}}. A window is
    the 24h UTC day of a run's data (its window_id); its index counts days
    from the epoch. A day between the first and the last with no run is a
    gap. `pools` and `clusters` are every name the lines give (a line from
    before pools existed gives none). What-if lines do not count."""
    path = history_dir(Path(state_dir)) / HISTORY_RUNS_FILE
    out: dict[str, Any] = {"present": path.is_file(), "pools": [], "clusters": [],
                           "window_seconds": None, "first_window": None,
                           "last_window": None, "windows": {}}
    runs, _bad = _read_jsonl(path)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    days: set[int] = set()
    pools: set[str] = set()
    clusters: set[str] = set()
    for run in runs:
        if not counts_in_history(run):
            continue
        wid = str(run.get("window_id") or "")
        if not re.fullmatch(r"W24-\d{8}", wid):
            continue
        start = datetime.strptime(wid[4:], "%Y%m%d").replace(tzinfo=timezone.utc)
        days.add((start - epoch).days)
        if run.get("pool_id"):
            pools.add(str(run["pool_id"]))
        if run.get("cluster_id"):
            clusters.add(str(run["cluster_id"]))
    out["pools"], out["clusters"] = sorted(pools), sorted(clusters)
    if days:
        first, last = min(days), max(days)
        out.update(window_seconds=86400, first_window=first, last_window=last,
                   windows={i: "data" if i in days else "gap"
                            for i in range(first, last + 1)})
    return out


def _nearest_rank(sorted_values: Sequence[float], share: float) -> float:
    index = max(0, math.ceil(share * len(sorted_values)) - 1)
    return sorted_values[min(index, len(sorted_values) - 1)]


def _closest_to_line(thresholds: Mapping[str, float], values: Sequence[float]) -> float | None:
    """How close the nearest day came to the first alert level, as a share
    of that level (1.0 = on the line, above 1.0 = crossed). For `*_above`
    levels this is max/level; for `*_below` it is level/min. Only defined
    for positive levels and values; otherwise None (not 0)."""
    if not values:
        return None
    above = thresholds.get("warn_above", thresholds.get("crit_above"))
    below = thresholds.get("warn_below", thresholds.get("crit_below"))
    if above is not None and above > 0:
        return round(max(values) / above, 3)
    if below is not None and below > 0 and min(values) > 0:
        return round(below / min(values), 3)
    return None


def build_history_report(
    state_dir: Path,
    *,
    today: datetime,
    days: int,
    include_fixtures: bool = False,
    current_rule_ids: Sequence[str] | None = None,
    current_rule_sources: Mapping[str, str | None] | None = None,
    pool_id: str | None = None,
) -> dict[str, Any]:
    """Per-rule review facts over the last `days` windows, ending at `today`.

    Every number in the output is computed here, so whoever reads it never
    has to do arithmetic. Evidence rules, from CONVENTIONS.md section 7:
    a window with no run is a gap, and an incomplete run is not evidence.
    When several runs land in one window, the latest one for each rule wins,
    except that a run that judged the rule beats one that could not.

    Results are never added up across pools. With `pool_id`, only that
    pool's lines count (and lines that name no pool, from before pools);
    other pools' lines are skipped and counted. With no `pool_id`, a file
    that holds lines from more than one pool is a HistoryError.
    """
    hdir = history_dir(state_dir)
    runs, bad_runs = _read_jsonl(hdir / HISTORY_RUNS_FILE)
    labels, bad_labels = _read_jsonl(hdir / HISTORY_LABELS_FILE)
    misses, bad_misses = _read_jsonl(hdir / HISTORY_MISSES_FILE)
    pools = sorted({p for p in map(_run_pool, runs) if p is not None})
    if pool_id is None and len(pools) > 1:
        raise HistoryError(
            f"{hdir / HISTORY_RUNS_FILE} holds runs of {len(pools)} pools ({', '.join(pools)}); "
            "results are never added up across pools. Pass --pool ID (with --cluster)."
        )
    other_pool_runs = [r for r in runs if not _pool_matches(r, pool_id)]
    runs = [r for r in runs if _pool_matches(r, pool_id)]
    labels = [lab for lab in labels if _pool_matches(lab, pool_id)]
    misses = [m for m in misses if _pool_matches(m, pool_id)]

    end = today.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    window_ids = [window_id_for(end - timedelta(days=i)) for i in range(days - 1, -1, -1)]
    in_window = set(window_ids)

    skipped_fixture = 0
    skipped_whatif = 0
    incomplete_windows: set[str] = set()
    evidence_windows: set[str] = set()
    # per_rule[rule_id][window_id] = (sort key, compact verdict)
    per_rule: dict[str, dict[str, tuple[str, dict[str, Any]]]] = {}
    for run in runs:
        wid = run.get("window_id")
        if wid not in in_window:
            continue
        if not counts_in_history(run):
            # A what-if run is never evidence (Phase 1 step 10): not even
            # with include_fixtures.
            skipped_whatif += 1
            continue
        if run.get("source") == "fixture" and not include_fixtures:
            skipped_fixture += 1
            continue
        if not run.get("run_complete"):
            incomplete_windows.add(wid)
            continue
        evidence_windows.add(wid)
        key = str(run.get("data_at") or run.get("started_at") or "")
        for entry in run.get("rules") or []:
            rid = entry.get("id")
            if not isinstance(rid, str):
                continue
            slot = per_rule.setdefault(rid, {})
            if wid not in slot or slot[wid][0] <= _entry_rank(entry, key):
                slot[wid] = (_entry_rank(entry, key), entry)

    # Latest label wins for each (rule, window).
    latest_label: dict[tuple[str, str], dict[str, Any]] = {}
    for lab in labels:
        rid, wid = lab.get("rule"), lab.get("window_id")
        if isinstance(rid, str) and wid in in_window:
            latest_label[(rid, wid)] = lab

    misses_in_window = [m for m in misses if m.get("window_id") in in_window]
    misses_by_rule: dict[str, list[dict[str, Any]]] = {}
    for m in misses_in_window:
        if isinstance(m.get("rule"), str):
            misses_by_rule.setdefault(m["rule"], []).append(m)

    current = list(current_rule_ids) if current_rule_ids is not None else None
    ordered_ids = list(current or [])
    for rid in sorted(per_rule):
        if rid not in ordered_ids:
            ordered_ids.append(rid)
    for rid in sorted(misses_by_rule):
        if rid not in ordered_ids:
            ordered_ids.append(rid)

    L = REVIEW_LEVELS
    rule_rows: list[dict[str, Any]] = []
    for rid in ordered_ids:
        slot = per_rule.get(rid, {})
        seen = [(wid, slot[wid][1]) for wid in window_ids if wid in slot]
        # A day the rule could not be judged (stopped for the pool, or a
        # reply not recorded in the snapshot) is not evidence about the rule.
        not_judged = [wid for wid, e in seen if e.get("verdict") in NOT_JUDGED_VERDICTS]
        seen = [(wid, e) for wid, e in seen if e.get("verdict") not in NOT_JUDGED_VERDICTS]
        verdict_days: dict[str, int] = {}
        fired: list[str] = []
        drift: list[str] = []
        blind: list[str] = []
        values: list[float] = []
        shas: list[tuple[str, str]] = []
        for wid, entry in seen:
            verdict = str(entry.get("verdict"))
            verdict_days[verdict] = verdict_days.get(verdict, 0) + 1
            if verdict in FIRED_VERDICTS:
                fired.append(wid)
            if entry.get("drift_exceeded") or any(
                s.get("drift_exceeded") for s in entry.get("sub") or []
            ):
                drift.append(wid)
            if verdict in BLIND_VERDICTS:
                blind.append(wid)
            value = entry.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                values.append(float(value))
            if entry.get("rule_sha"):
                shas.append((wid, entry["rule_sha"]))

        latest = seen[-1][1] if seen else {}
        thresholds = latest.get("thresholds") or {}
        source = latest.get("threshold_source")
        if current_rule_sources and rid in current_rule_sources:
            source = current_rule_sources[rid]

        signal_windows = sorted(set(fired) | set(drift))
        outcomes: dict[str, int] = {o: 0 for o in LABEL_OUTCOMES}
        unlabelled: list[str] = []
        for wid in signal_windows:
            lab = latest_label.get((rid, wid))
            if lab and lab.get("outcome") in outcomes:
                outcomes[lab["outcome"]] += 1
            else:
                unlabelled.append(wid)
        labelled_total = sum(outcomes.values())

        changed_on = [
            shas[i][0] for i in range(1, len(shas)) if shas[i][1] != shas[i - 1][1]
        ]

        values_sorted = sorted(values)
        value_stats = None
        if values_sorted:
            value_stats = {
                "n": len(values_sorted),
                "min": values_sorted[0],
                "p50": _nearest_rank(values_sorted, 0.50),
                "p95": _nearest_rank(values_sorted, 0.95),
                "max": values_sorted[-1],
            }
        closest = _closest_to_line(thresholds, values_sorted)

        baseline_age_days = None
        bdate = latest.get("baseline_date")
        if isinstance(bdate, str):
            parsed = _parse_iso(bdate)
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                baseline_age_days = (end - parsed).days

        n = len(seen)
        flags: list[dict[str, str]] = []
        if n >= L["noisy_min_days"] and fired and len(fired) / n >= L["noisy_fire_share"]:
            flags.append({"flag": "noisy", "why": f"fired on {len(fired)} of {n} days with data"})
        not_useful = outcomes["ignored"] + outcomes["already_knew"]
        if labelled_total >= L["not_actionable_min_labels"] and (
            not_useful / labelled_total >= L["not_actionable_share"]
        ):
            flags.append({
                "flag": "not_actionable",
                "why": f"{not_useful} of {labelled_total} labelled firings were ignored or already known",
            })
        if outcomes["wrong"]:
            flags.append({"flag": "wrong", "why": f"{outcomes['wrong']} firing(s) labelled wrong"})
        if misses_by_rule.get(rid):
            flags.append({
                "flag": "missed",
                "why": f"named in {len(misses_by_rule[rid])} miss record(s)",
            })
        quiet_ok = source in QUIET_IS_EXPECTED_SOURCES
        if n >= L["silent_min_days"] and not fired and not quiet_ok and thresholds:
            flags.append({
                "flag": "silent",
                "why": f"never fired in {n} days with data; too strict, or no longer needed",
            })
        if (
            not fired
            and n >= L["noisy_min_days"]
            and closest is not None
            and L["near_line_share"] <= closest < 1.0
        ):
            flags.append({
                "flag": "near_line",
                "why": f"closest day reached {closest:.0%} of the alert level without firing",
            })
        if len(blind) >= L["blind_min_days"]:
            flags.append({"flag": "blind", "why": f"absent or error on {len(blind)} days"})
        if baseline_age_days is not None and baseline_age_days > L["stale_baseline_days"]:
            flags.append({"flag": "stale_baseline", "why": f"baseline is {baseline_age_days} days old"})
        if changed_on:
            flags.append({
                "flag": "changed",
                "why": "definition changed on " + ", ".join(changed_on)
                + "; numbers before and after are not the same rule",
            })
        if unlabelled:
            flags.append({
                "flag": "unlabelled",
                "why": f"{len(unlabelled)} signal(s) (warn, crit or drift) have no label",
            })
        if current is not None and rid not in current:
            flags.append({"flag": "not_in_pack", "why": "in history but no longer in rules/"})
        if current is not None and rid in current and n == 0:
            flags.append({"flag": "no_history", "why": "no complete run in this period"})

        rule_rows.append({
            "id": rid,
            "family": latest.get("family"),
            "threshold_source": source,
            "thresholds": thresholds,
            "days_with_data": n,
            "verdict_days": verdict_days,
            "fired_days": len(fired),
            "fire_share": round(len(fired) / n, 3) if n else None,
            "drift_days": len(drift),
            "blind_days": len(blind),
            "not_judged_days": len(not_judged),
            "last_fired": fired[-1] if fired else None,
            "labels": outcomes,
            "unlabelled_firings": unlabelled,
            "value_stats": value_stats,
            "closest_to_line": closest,
            "baseline_date": bdate,
            "baseline_age_days": baseline_age_days,
            "changed_on": changed_on,
            "misses": len(misses_by_rule.get(rid, [])),
            "flags": flags,
        })

    unassigned = [m for m in misses_in_window if not isinstance(m.get("rule"), str)]
    gap_windows = [w for w in window_ids if w not in evidence_windows]
    return {
        "history_schema": HISTORY_SCHEMA_VERSION,
        "generated_at": _iso(_utc_now()),
        "pool_id": pool_id if pool_id is not None else (pools[0] if pools else None),
        "period": {
            "first_window": window_ids[0],
            "last_window": window_ids[-1],
            "days": days,
            "days_with_a_complete_run": len(evidence_windows),
            "gap_windows": gap_windows,
            "incomplete_only_windows": sorted(incomplete_windows - evidence_windows),
            "fixture_runs_skipped": skipped_fixture,
            "whatif_runs_skipped": skipped_whatif,
            "other_pool_runs_skipped": len(other_pool_runs),
        },
        "unreadable_lines": {
            HISTORY_RUNS_FILE: bad_runs,
            HISTORY_LABELS_FILE: bad_labels,
            HISTORY_MISSES_FILE: bad_misses,
        },
        "review_levels": dict(L),
        "review_levels_source": REVIEW_LEVELS_SOURCE,
        "review_levels_note": REVIEW_LEVELS_NOTE,
        "rules": rule_rows,
        "misses_without_a_rule": unassigned,
    }


def render_history_text(report: Mapping[str, Any]) -> str:
    period = report["period"]
    lines = [
        f"Rule history {period['first_window']} .. {period['last_window']} "
        f"({period['days']} days; {period['days_with_a_complete_run']} with a complete run)",
    ]
    if report.get("pool_id"):
        lines.append(f"Pool {report['pool_id']}.")
    if period.get("other_pool_runs_skipped"):
        lines.append(f"Skipped {period['other_pool_runs_skipped']} run(s) of other pools "
                     "(never added up across pools).")
    if period["fixture_runs_skipped"]:
        lines.append(f"Skipped {period['fixture_runs_skipped']} fixture run(s).")
    bad = {k: v for k, v in report["unreadable_lines"].items() if v}
    if bad:
        lines.append("Unreadable lines skipped: " + ", ".join(f"{k} {v}" for k, v in bad.items()))
    lines.append(
        f"Review flag levels are {report['review_levels_source']}: they pick what to "
        "look at, not what is healthy."
    )
    lines.append("")

    flagged = [r for r in report["rules"] if r["flags"]]
    review = [r for r in flagged if any(f["flag"] != "unlabelled" for f in r["flags"])]
    lines.append(f"Needs review ({len(review)} rule(s)):")
    if not review:
        lines.append("  none")
    for row in review:
        lines.append(f"  {row['id']}  [{row['threshold_source'] or 'no levels'}]")
        for f in row["flags"]:
            lines.append(f"    - {f['flag']}: {f['why']}")
    lines.append("")

    waiting = [r for r in report["rules"] if r["unlabelled_firings"]]
    lines.append(f"Waiting for a label ({len(waiting)} rule(s)) — say what you did about each:")
    if not waiting:
        lines.append("  none")
    for row in waiting:
        lines.append(f"  {row['id']}: " + ", ".join(row["unlabelled_firings"]))
    if waiting:
        lines.append(
            "  e.g. run_rules.py label <rule> acted|already_knew|ignored|wrong --window W24-YYYYMMDD"
        )
    lines.append("")

    lines.append("All rules (days with data / fired / drift / blind / labels a,k,i,w / unlabelled):")
    width = max((len(r["id"]) for r in report["rules"]), default=10)
    for row in report["rules"]:
        lab = row["labels"]
        lines.append(
            f"  {row['id']:<{width}}  {row['days_with_data']:>3} / {row['fired_days']:>3} / "
            f"{row['drift_days']:>3} / {row['blind_days']:>3} / "
            f"{lab['acted']},{lab['already_knew']},{lab['ignored']},{lab['wrong']} / "
            f"{len(row['unlabelled_firings'])}"
        )
    lines.append("")
    unassigned = report["misses_without_a_rule"]
    lines.append(f"Misses with no rule to blame ({len(unassigned)}) — candidates for new rules:")
    if not unassigned:
        lines.append("  none")
    for m in unassigned:
        lines.append(f"  {m.get('window_id')}  [{m.get('source')}]  {m.get('what')}")
    return "\n".join(lines)


def _latest_fired_window(
    state_dir: Path, rule_id: str, *, pool_id: str | None = None
) -> str | None:
    runs, _ = _read_jsonl(history_dir(state_dir) / HISTORY_RUNS_FILE)
    best: str | None = None
    for run in runs:
        if not run.get("run_complete") or run.get("source") == "fixture":
            continue
        if not counts_in_history(run) or not _pool_matches(run, pool_id):
            continue
        for entry in run.get("rules") or []:
            if entry.get("id") == rule_id and (
                entry.get("verdict") in FIRED_VERDICTS or entry.get("drift_exceeded")
            ):
                wid = str(run.get("window_id"))
                if best is None or wid > best:
                    best = wid
    return best


def _signal_in_window(
    state_dir: Path, rule_id: str, window_id: str, *, pool_id: str | None = None
) -> str | None:
    """Return the rule's verdict in that window (the line build_history_report
    would use), or None if no run."""
    runs, _ = _read_jsonl(history_dir(state_dir) / HISTORY_RUNS_FILE)
    found: tuple[tuple[bool, str], dict[str, Any]] | None = None
    for run in runs:
        if run.get("window_id") != window_id or not run.get("run_complete"):
            continue
        if not counts_in_history(run) or not _pool_matches(run, pool_id):
            continue
        key = str(run.get("data_at") or "")
        for entry in run.get("rules") or []:
            rank = _entry_rank(entry, key)
            if entry.get("id") == rule_id and (found is None or found[0] <= rank):
                found = (rank, entry)
    if found is None:
        return None
    entry = found[1]
    if entry.get("verdict") in FIRED_VERDICTS or entry.get("drift_exceeded"):
        return "fired"
    return str(entry.get("verdict"))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def package_root() -> Path:
    return Path(__file__).resolve().parent


def build_parser() -> argparse.ArgumentParser:
    root = package_root()
    parser = argparse.ArgumentParser(
        prog="python -m detectors.rule_pack",
        description=(
            "Evaluate a fixed, read-only Prometheus rule pack for llm-d 1.0 and "
            "write a JSON file of verdicts. One-shot: this command never schedules "
            "itself, never repeats, and never sends inference traffic."
        ),
        epilog=(
            "There is deliberately no --every, --interval, --schedule, --daemon or "
            "--watch option. When to run is the calling agent's decision."
        ),
    )
    sub = parser.add_subparsers(dest="subcommand")

    def shared(p: argparse.ArgumentParser) -> None:
        p.add_argument("--rules-dir", type=Path, default=root / "rules")
        p.add_argument(
            "--extra-rules-dir",
            type=Path,
            default=None,
            metavar="DIR",
            help="a second folder of rule files, read after --rules-dir: the "
            "workspace's approved cluster rules (rules/approved/). Not there or "
            "empty: no extra rules, not an error. Each rule still needs its "
            "levels in rules/fitted.yaml.",
        )
        p.add_argument("--config", type=Path, default=root / "config" / "prometheus.yaml")
        p.add_argument("--prom-url", default=None, help="overrides the config url")
        # Default: reports/ in the package; with several pools in cluster.yaml,
        # reports/<pool>/ (pool_dirs), so two pools never share a folder.
        p.add_argument("--reports-dir", type=Path, default=None)
        # `--state DIR` is the spelling shared with the sibling llm-d tools
        # (CONVENTIONS.md section 8). The default stays in-package
        # (state/last_run.json) on purpose; with several pools in
        # cluster.yaml it is state/<pool>/ (pool_dirs).
        p.add_argument("--state", dest="state_dir", type=Path, default=None)
        p.add_argument(
            "--no-state",
            action="store_true",
            help="never read or write the last-run marker",
        )
        p.add_argument("--token-file", type=Path, default=None)
        p.add_argument(
            "--cluster",
            type=Path,
            default=None,
            metavar="PATH",
            help="cluster.yaml: the pools and their EPPs. Every namespace and EPP name "
            "comes from here. Needed by run and status.",
        )
        p.add_argument(
            "--pool",
            default=None,
            metavar="ID",
            help="the declared pool to run for (needed when cluster.yaml declares more "
            "than one)",
        )
        p.add_argument("--log-level", default="INFO")
        p.add_argument("--json", action="store_true", help="machine-readable stdout (status only)")

    run_p = sub.add_parser("run", help="evaluate the rule pack and write verdicts.json")
    shared(run_p)
    run_p.add_argument(
        "--out",
        type=Path,
        default=None,
        metavar="DIR",
        help="output folder: verdicts.json goes in DIR/<data day>/ (named by the moment "
        "asked about, not the clock). A path ending in .json is the file itself.",
    )
    run_p.add_argument("--only", default=None, help="comma-separated rule ids")
    run_p.add_argument("--family", default=None, choices=sorted(VALID_FAMILIES))
    run_p.add_argument("--lookback", default=None, help="global $LOOKBACK override")
    run_p.add_argument(
        "--at",
        default=None,
        metavar="MOMENT",
        help="the one fixed moment every question asks about (RFC3339 or Unix "
        "seconds). Default: the snapshot's moment with --from-snapshot, else "
        "23:59:59Z of the last complete UTC day",
    )
    run_p.add_argument(
        "--from-snapshot",
        type=Path,
        default=None,
        metavar="DIR",
        help="answer every question from DIR/replies/*.jsonl, a recorded snapshot. "
        "No network and no token",
    )
    run_p.add_argument(
        "--run-kind",
        default=None,
        choices=list(core_timing.RUN_KINDS),
        help="live (default), snapshot (default with --from-snapshot), or whatif "
        "(never counted in history)",
    )
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--fixtures", type=Path, default=None)
    run_p.add_argument("--timeout", type=float, default=None)
    run_p.add_argument("--retries", type=cli_args.at_least(0), default=None)
    run_p.add_argument("--max-concurrency", type=cli_args.at_least(1), default=None)
    run_p.add_argument(
        "--record-replies",
        type=Path,
        default=None,
        metavar="PATH",
        help="write one JSON line per question to PATH. Afterwards, also "
        "send and record the value/corroborate questions a guard skipped.",
    )
    run_p.add_argument(
        "--record-pool",
        default=None,
        metavar="NAME",
        help="pool name written into each reply record (default: the run's pool)",
    )
    run_p.add_argument(
        "--traffic-previous",
        type=Path,
        default=None,
        metavar="PATH",
        help="the previous run's traffic discovery JSON, so a change of active EPP "
        "is reported as a change",
    )
    run_p.add_argument(
        "--traffic-form",
        choices=core_traffic.FORMS,
        default=None,
        help="a live run only: ask the traffic check in this form (default pods). For a "
        "stored day replayed against a local Prometheus, so the day keeps the form it "
        "recorded",
    )
    run_p.add_argument(
        "--traffic-result",
        type=Path,
        default=None,
        metavar="FILE",
        help="with --dry-run only: the day's traffic check result (the recorder's, from "
        "the day's own replies). The pool's router questions follow its block, as the "
        "snapshot run's do. A pool left out of it asks cluster.yaml's active routers.",
    )

    lint_p = sub.add_parser("lint", help="validate rule files. no network, no token.")
    shared(lint_p)

    status_p = sub.add_parser("status", help="readiness facts. runs NO rules.")
    shared(status_p)
    status_p.add_argument("--timeout", type=float, default=5.0)
    status_p.add_argument("--fixtures", type=Path, default=None)

    hist_p = sub.add_parser(
        "history",
        help="per-rule review report from local history. no network, no token.",
    )
    shared(hist_p)
    hist_p.add_argument("--days", type=cli_args.at_least(1), default=DEFAULT_HISTORY_DAYS)
    hist_p.add_argument("--today", default=None, help="last day of the report, YYYY-MM-DD (default: today, UTC)")
    hist_p.add_argument("--include-fixtures", action="store_true")
    hist_p.add_argument("--out", type=Path, default=None, help="also write the JSON report here")

    label_p = sub.add_parser(
        "label",
        help="record what a person did about one firing. local file only.",
    )
    shared(label_p)
    label_p.add_argument("rule_id")
    label_p.add_argument("outcome", choices=LABEL_OUTCOMES)
    label_p.add_argument(
        "--window",
        default=None,
        help="W24-YYYYMMDD or YYYY-MM-DD (default: the rule's latest firing)",
    )
    label_p.add_argument("--note", default=None)

    miss_p = sub.add_parser(
        "miss",
        help="record a problem that no rule caught. local file only.",
    )
    shared(miss_p)
    miss_p.add_argument("what", help="one sentence: what was missed")
    miss_p.add_argument("--window", default=None, help="W24-YYYYMMDD or YYYY-MM-DD (default: today, UTC)")
    miss_p.add_argument("--rule", default=None, help="the rule that should have caught it, if any")
    miss_p.add_argument("--source", default="manual", choices=MISS_SOURCES)

    imp_p = sub.add_parser(
        "import-history",
        help="add old verdicts.json files to the history. local files only.",
    )
    shared(imp_p)
    imp_p.add_argument("paths", nargs="+", type=Path)

    return parser


def pool_dirs(args: argparse.Namespace) -> str | None:
    """Fill the default --state and --reports-dir. Returns a problem, or None.

    With one pool in cluster.yaml (or no cluster.yaml) the defaults are the
    package's state/ and reports/, as before. With several, each pool gets
    its own: state/<pool>/ and reports/<pool>/, so two pools never write the
    same verdicts.json, history or marker. Several pools and no --pool: the
    pool is unknown, so no default is made (a command that needs the state
    says so)."""
    root = package_root()
    sub: tuple[str, ...] = ()
    problem = None
    path = getattr(args, "cluster", None)
    if path is not None:
        try:
            cluster = core_scope.load_cluster(path)
        except (core_scope.ScopeError, OSError):
            cluster = None  # the command reports it when it loads the cluster
        if cluster is not None and len(cluster.pool_ids()) > 1:
            pool_id = getattr(args, "pool", None)
            if pool_id in cluster.watched_pool_ids():
                sub = (pool_id,)
            else:
                problem = (
                    f"{path} declares {len(cluster.pool_ids())} pools; pass --pool ID "
                    "(each pool has its own state and reports folder)"
                )
    args.state_defaulted = args.state_dir is None
    if args.state_dir is None:
        args.state_dir = root.joinpath("state", *sub)
    if getattr(args, "reports_dir", None) is None:
        args.reports_dir = root.joinpath("reports", *sub)
    return problem


def _normalize_argv(argv: Sequence[str]) -> list[str]:
    args = list(argv)
    if not args or args[0].startswith("-"):
        args = ["run"] + args
    return args


def load_pool_scope(
    args: argparse.Namespace,
) -> tuple[core_scope.Cluster, core_scope.PoolScope]:
    """The cluster and this run's pool, from --cluster and --pool, through
    detectors/core (scope.py). Raises ConfigError."""
    path = getattr(args, "cluster", None)
    if path is None:
        raise ConfigError(
            "no cluster.yaml given. Pass --cluster PATH: the pool's namespace and EPPs "
            "come from there."
        )
    try:
        cluster = core_scope.load_cluster(path)
        pool_id = getattr(args, "pool", None)
        if pool_id is None:
            ids = cluster.pool_ids()
            if len(ids) != 1:
                raise ConfigError(
                    f"{path} declares {len(ids)} pools ({', '.join(ids)}); pass --pool ID"
                )
            pool_id = ids[0]
        return cluster, core_scope.pool_scope(cluster, pool_id)
    except core_scope.ScopeError as exc:
        raise ConfigError(str(exc)) from exc


def _extra(args: argparse.Namespace) -> Path | None:
    return getattr(args, "extra_rules_dir", None)


def _lint_pass(
    rules_dir: Path,
    *,
    cluster: core_scope.Cluster | None = None,
    scope: core_scope.PoolScope | None = None,
    fitting: core_facts.PoolFitting | None = None,
    baselines: core_facts.PoolBaselines | None = None,
    extra_dir: Path | None = None,
    per_rule: bool = False,
) -> dict[str, Any]:
    """Lint the rule templates (the pack's, then the extra folder's); an
    error there fails the pass. With the pool's fitting and baselines, also
    lint each fitted.yaml entry, per rule (fit_rule): one bad entry stops
    only its rule (issue #13), never the pass. With a scope, `rules` are
    then those rules with the pool's names filled in, ready to run.

    `per_rule` (the run, never `lint`; issue #414): an error that belongs to
    one rule file stops only that rule (STOP_RULE_LINT), and the pass stays
    ok. `lint_skipped` then lists {"rule", "checks", "errors"} per stopped
    rule. Errors that are not about one rule still fail the pass."""
    failed = {name: "fail" for name in ("L1", "L2", "L3", "L4")}
    try:
        rules = load_rules(rules_dir, extra_dir=extra_dir)
    except LintError as exc:
        return {
            "ok": False,
            "rules_loaded": 0,
            "errors": str(exc).splitlines(),
            "checks": failed,
            "rules": [],
            "templates": [],
            "fitted": [],
            "lint_skipped": [],
        }
    templates = rules
    fitted = templates
    if fitting is not None and baselines is not None:
        try:
            # Issue #13: an entry that fails the fit lint becomes a per-rule
            # stop inside fit_rule (STOP_BAD_FIT_ENTRY), so the except below
            # now catches only a non-number facts.py's own checks cannot
            # leave behind (defensive; both files are validated at load).
            fitted = [fit_rule(r, fitting, baselines, cluster=cluster) for r in templates]
        except LintError as exc:
            return {"ok": False, "rules_loaded": len(templates),
                    "errors": str(exc).splitlines(), "checks": failed, "rules": [],
                    "templates": templates, "fitted": [], "lint_skipped": []}
        rules = fitted
    # The pack's own rule files are linted as templates: a broken template is
    # a code bug, so an error here fails the whole pass and nothing runs.
    # The pool's fitted.yaml entries are linted per rule inside fit_rule
    # instead (issue #13): one bad entry stops only its rule, and the pool's
    # other rules still run. A rule file may hold no alert level, threshold
    # source or note (WORKSPACE_FIELDS), so linting the templates rather
    # than the fitted rules loses no template check.
    errors, checks = lint_rules(templates, cluster=cluster)
    lint_skipped: list[dict[str, Any]] = []
    if per_rule and errors:
        # Issue #414: at run time, a rule whose own file fails the lint is
        # left out (it asks nothing); the pool's other rules still run.
        pack_errors, split, cycles = lint_rules_split(templates, cluster=cluster)
        errors = pack_errors + cycles
        broken = {}
        for rule, rule_errors, rule_checks in split:
            if rule_errors:
                broken[rule.id] = (sorted(rule_checks), rule_errors)
                lint_skipped.append({"rule": rule.id, "checks": sorted(rule_checks),
                                     "errors": list(rule_errors),
                                     "source_file": rule.source_file})
        fitted = [_lint_stop(r, *broken[r.id]) if r.id in broken else r for r in fitted]
        rules = fitted
    # A fitting for a rule the pack no longer has (or a typo) is reported,
    # never fatal: the pack and the workspace may change on different days.
    # A typo still shows, as the real rule is "not fitted".
    warnings: list[str] = []
    if fitting is not None:
        unknown = unknown_fitted_rules(templates, fitting)
        if unknown:
            warnings.append(
                f"{fitting.source}: pool {fitting.pool_id} fits rule(s) "
                f"{', '.join(unknown)} that are not in the rule pack; ignored"
            )
        for source, old, new in renamed_fact_entries(templates, fitting, baselines):
            warnings.append(
                f"{source}: pool {fitting.pool_id} keeps rule {new} under its old ID "
                f"{old}; read as {new}. Rename the entry"
            )
        # A fit entry that does not lint: the rule is stopped with the reason
        # in its verdict; said here too, so `lint` and the run's log do not
        # read as "all fitted fine".
        for r in fitted:
            if r.fit_code == STOP_BAD_FIT_ENTRY:
                warnings.append(
                    f"{fitting.source}: pool {fitting.pool_id}'s entry for rule {r.id} "
                    "does not lint; that rule is stopped, the pool's other rules still "
                    f"run. {r.fit_reason}"
                )
    if scope is not None and not errors:
        try:
            if fitting is not None:
                scope = fitting.scope_with_producers(scope)
            others = other_epps(cluster, scope) if cluster is not None else None
            # A rule the lint stopped (issue #414) is never filled in: its
            # questions may name what the pool's scope cannot hold.
            rules = [r if r.fit_code == STOP_RULE_LINT else
                     bind_rule(r, scope, other_epps=others) for r in fitted]
        except LintError as exc:
            errors = str(exc).splitlines()
            checks = {**checks, "L2": "fail"}
    return {
        "ok": not errors,
        "rules_loaded": len(rules),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "rules": rules,
        "templates": templates,
        "fitted": fitted,
        "lint_skipped": lint_skipped,
    }


def _lint_stop(rule: Rule, checks: Sequence[str], errors: Sequence[str]) -> Rule:
    """The rule, stopped because its own file fails the lint (issue #414).
    The reason names the check (L1 to L4, or "rule check" for one that is
    not an L check) and every error, and says where to fix it."""
    which = ", ".join(checks) if checks else "rule check"
    return replace(rule, fit_code=STOP_RULE_LINT, fit_reason=(
        f"its rule file fails the lint ({which}): "
        f"{'; '.join(e.rstrip('.') for e in errors)}. Fix the rule "
        f"in {rule.source_file}; `run_rules.py lint` shows the same error. The "
        "pool's other rules still ran"))


def cmd_lint(args: argparse.Namespace) -> int:
    try:
        config = load_config(args.config if args.config.is_file() else None)
        if args.prom_url:
            config.url = normalize_prom_url(args.prom_url)
        # lint needs no token and makes no network calls, so the URL and token
        # checks are skipped here; `run` and `status` do them for real.
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except SafetyError as exc:
        print(f"startup safety check failed: {exc}", file=sys.stderr)
        return EXIT_SAFETY
    del config

    # cluster.yaml is optional here. With it, lint also refuses any of its
    # names written out in a rule, and fills every rule in for the pool
    # (--pool), or for each declared pool when none is named.
    cluster = scope = None
    if args.cluster is not None or args.pool is not None:
        try:
            if args.pool is None and args.cluster is not None:
                cluster = core_scope.load_cluster(args.cluster)
                scopes = [core_scope.pool_scope(cluster, p) for p in cluster.pool_ids()]
            else:
                cluster, scope = load_pool_scope(args)
                scopes = [scope]
        except (ConfigError, core_scope.ScopeError) as exc:
            print(f"config error: {exc}", file=sys.stderr)
            return EXIT_CONFIG
        try:
            pool_facts = {sc.pool_id: load_pool_facts(cluster, sc.pool_id) for sc in scopes}
        except ConfigError as exc:
            print(f"config error: {exc}", file=sys.stderr)
            return EXIT_CONFIG
        for scope in scopes[:-1]:
            fitting, baselines = pool_facts[scope.pool_id]
            result = _lint_pass(args.rules_dir, extra_dir=_extra(args), cluster=cluster,
                                scope=scope, fitting=fitting, baselines=baselines)
            if not result["ok"]:
                break
        else:
            fitting, baselines = pool_facts[scopes[-1].pool_id]
            result = _lint_pass(args.rules_dir, extra_dir=_extra(args), cluster=cluster,
                                scope=scopes[-1], fitting=fitting, baselines=baselines)
    else:
        result = _lint_pass(args.rules_dir, extra_dir=_extra(args))
    for warning in result.get("warnings") or ():
        print(f"lint note: {warning}", file=sys.stderr)
    if result["ok"]:
        print(f"lint ok: {result['rules_loaded']} rules, L1-L4 pass")
        return EXIT_OK
    for error in result["errors"]:
        print(f"lint error: {error}", file=sys.stderr)
    print(
        f"lint FAILED: {len(result['errors'])} error(s) across "
        f"{result['rules_loaded']} rules",
        file=sys.stderr,
    )
    return EXIT_LINT


def _select_rules(rules: Sequence[Rule], args: argparse.Namespace) -> list[Rule]:
    selected = list(rules)
    if getattr(args, "family", None):
        selected = [r for r in selected if r.family == args.family]
    if getattr(args, "only", None):
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        unknown = wanted - {r.id for r in rules}
        if unknown:
            raise LintError(f"--only names unknown rule id(s): {sorted(unknown)}")
        selected = [r for r in selected if r.id in wanted]
    return selected


def cmd_run(args: argparse.Namespace) -> int:
    started = _utc_now()
    started_monotonic = _time_module.monotonic()

    using_fixtures = args.fixtures is not None
    snapshot_dir: Path | None = args.from_snapshot

    # The run kind, and the one fixed moment every question asks about
    # (Phase 1 step 10, detectors/core timing.py).
    run_kind = args.run_kind or ("snapshot" if snapshot_dir is not None else "live")
    problem = None
    if snapshot_dir is not None and using_fixtures:
        problem = "--from-snapshot and --fixtures cannot be used together"
    elif snapshot_dir is not None and run_kind == "live":
        problem = "a live run reads Prometheus; with --from-snapshot use --run-kind snapshot or whatif"
    elif snapshot_dir is None and run_kind == "snapshot":
        problem = "--run-kind snapshot needs --from-snapshot DIR"
    elif snapshot_dir is None and run_kind == "whatif":
        problem = "a what-if run needs --from-snapshot DIR: it runs only from a snapshot"
    elif snapshot_dir is not None and not (snapshot_dir / "replies").is_dir():
        problem = f"--from-snapshot: no replies/ folder in {snapshot_dir}"
    elif getattr(args, "traffic_result", None) is not None and not args.dry_run:
        problem = "--traffic-result is for a dry run only (--dry-run)"
    elif getattr(args, "traffic_form", None) is not None and (snapshot_dir is not None
                                                              or using_fixtures):
        problem = ("--traffic-form is for a live run only: a snapshot is checked in the "
                   "form it recorded")
    if problem:
        print(f"config error: {problem}", file=sys.stderr)
        return EXIT_CONFIG
    snapshot_moment, snapshot_id = (
        snapshot_facts(snapshot_dir) if snapshot_dir is not None else (None, None)
    )
    try:
        moment = core_timing.fixed_moment(at=args.at or snapshot_moment)
    except (core_timing.TimingError, ValueError, TypeError) as exc:
        print(f"config error: --at: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    try:
        config = load_config(args.config if args.config.is_file() else None)
        if args.prom_url:
            config.url = normalize_prom_url(args.prom_url)
        if args.timeout is not None:
            config.timeout_s = int(args.timeout)
        if args.retries is not None:
            config.retries = int(args.retries)
        if args.max_concurrency is not None:
            config.max_concurrency = int(args.max_concurrency)
        if args.dry_run or using_fixtures or snapshot_dir is not None:
            # No network at all on these paths, so no URL and no token are
            # needed or checked. The inference check still runs: see
            # refuse_if_inference_env_configured.
            refuse_if_inference_env_configured()
            token = ""
        else:
            token = startup_safety_checks(
                config, token_file=args.token_file, require_token=True
            )
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except SafetyError as exc:
        print(f"startup safety check failed: {exc}", file=sys.stderr)
        return EXIT_SAFETY

    dry_traffic: dict[str, Any] | None = None
    try:
        cluster, scope = load_pool_scope(args)
        # The pool's own fitting and baselines, from the workspace (Phase 1
        # step 8). A missing file stops the run here, naming it.
        fitting, baselines = load_pool_facts(cluster, scope.pool_id)
        if args.dry_run and getattr(args, "traffic_result", None) is not None:
            # The day's traffic check, done by the recorder from the day's
            # replies: the dry run fills the pool's router variables from
            # the same block the snapshot run will, so both ask one text.
            dry_traffic = core_traffic.read_traffic_result(args.traffic_result)
            block = core_traffic.result_block(dry_traffic, scope.pool_id)
            if block is not None:
                scope = core_scope.pool_scope(cluster, scope.pool_id, traffic=block)
    except (ConfigError, ValueError, core_scope.ScopeError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    LOG.addFilter(ScrubFilter(token))

    lint_result = _lint_pass(args.rules_dir, extra_dir=_extra(args), cluster=cluster,
                             scope=scope, fitting=fitting, baselines=baselines,
                             per_rule=True)
    if lint_result["ok"] and lint_result["rules"] and all(
            r.fit_code == STOP_RULE_LINT for r in lint_result["rules"]):
        # Every rule failed the lint: the pool asks nothing, so it is left
        # out with this reason, never listed as a pool that asked nothing.
        for skipped in lint_result["lint_skipped"]:
            for error in skipped["errors"]:
                print(f"lint error: {error}", file=sys.stderr)
        print(f"lint FAILED: every rule of pool {scope.pool_id} fails the lint; "
              "nothing ran", file=sys.stderr)
        return EXIT_LINT
    if not lint_result["ok"]:
        for error in lint_result["errors"]:
            print(f"lint error: {error}", file=sys.stderr)
        print(
            f"lint FAILED: {len(lint_result['errors'])} error(s); nothing ran",
            file=sys.stderr,
        )
        return EXIT_LINT

    for warning in lint_result.get("warnings") or ():
        LOG.warning("%s", warning)
    # Issue #414: a rule whose file fails the lint was left out; say which,
    # with its check and error, on stderr.
    for skipped in lint_result.get("lint_skipped") or ():
        which = ", ".join(skipped["checks"]) or "rule check"
        print(f"lint skip: rule {skipped['rule']} ({which}) asks nothing for pool "
              f"{scope.pool_id}: {'; '.join(skipped['errors'])}", file=sys.stderr)
    rules: list[Rule] = lint_result["rules"]
    try:
        selected = _select_rules(rules, args)
    except LintError as exc:
        print(f"lint error: {exc}", file=sys.stderr)
        return EXIT_LINT

    global_lookback = args.lookback or None

    if args.dry_run:
        # The traffic check is asked once per run, before any rule. The dry
        # run cannot ask it, so the EPPs here are cluster.yaml's active ones,
        # or the --traffic-result block's.
        print("# traffic check (asked once per run, every namespace; not a rule)")
        dry_form = (dry_traffic or {}).get("form") or "legacy"
        for key, promql in core_traffic.tool_questions(dry_form):
            print(f"  traffic[{core_traffic.question_label(key, dry_form)}]: {promql}")
        servers_question = None
        # Whether any question was printed below (the traffic check is not
        # counted: the recorder asks it itself). None at all: say why, so
        # the recorder can tell "nothing to ask" from a broken dry run.
        asked = False
        if needs_server_names(scope):
            # A shared namespace: GPU questions name the pool's servers, so
            # this question is asked first, every run (decision C2).
            servers_question = render_names(SERVER_PODS_TEMPLATE, scope)
            print("# the pool's server names (asked once per run, before any rule; not a rule)")
            print(f"  servers[{SERVER_PODS_LABEL}]: {_normalize_query(servers_question)}")
            asked = True
        for rule in selected:
            lookback = global_lookback or rule.lookback
            print(f"# {rule.id} ({rule.family}, lookback {lookback})")
            if rule.fit_code:
                print(f"  not run for this pool: {rule.fit_reason}")
                continue
            if rule.unbound_reason:
                if servers_question and not rule.epp_stopped and (
                    "DCGM_SELECTOR" in rule.unbound_variables
                ):
                    print(
                        f"  asked after servers[{SERVER_PODS_LABEL}]: its questions name the "
                        "servers that reply returns, so their text is known only then. "
                        "Record them with run --record-replies."
                    )
                    continue
                print(f"  not run for this pool: {rule.unbound_reason}")
                continue
            for i, guard in enumerate(rule.guards):
                asked = True
                print(
                    f"  guard[{i}] {guard.kind}/{guard.trips_when}: "
                    f"{_normalize_query(substitute_lookback(guard.query, lookback))}"
                )
            for name, promql in rule.value_queries().items():
                asked = True
                print(
                    f"  value[{name}]: "
                    f"{_normalize_query(substitute_lookback(promql, lookback))}"
                )
            for name, promql in rule.corroborate.items():
                if name in rule.corroborate_unavailable:
                    print(f"  corroborate[{name}] not asked: {rule.corroborate_unavailable[name]}")
                    continue
                asked = True
                print(
                    f"  corroborate[{name}]: "
                    f"{_normalize_query(substitute_lookback(promql, lookback))}"
                )
        if not asked:
            print(f"# nothing to ask: no rule runs for this pool ({len(selected)} rules, "
                  "each says why above)")
        print(f"dry run: {len(selected)} rules validated, 0 queries sent")
        return EXIT_OK

    # Output folders are named by data time (the moment's day), never by the
    # clock: two runs about the same moment write the same file.
    whatif = not core_timing.counts_for_history(run_kind)
    if args.out is not None and args.out.suffix == ".json":
        out_path = args.out
    else:
        # DIR/<data day>/verdicts.json; a what-if run DIR/<data day>/whatif/,
        # beside the day's report, never over it (core.timing.output_dir, the
        # rule all three detectors keep).
        out_path = core_timing.output_dir(args.out or args.reports_dir, moment.iso,
                                          run_kind) / "verdicts.json"
    if whatif:
        problem = whatif_out_problem(out_path)
        if problem:
            print(f"config error: {problem}", file=sys.stderr)
            return EXIT_CONFIG

    previous = None
    previous_note: dict[str, Any] | None = None
    if args.traffic_previous is not None:
        previous, problem = load_traffic_previous(args.traffic_previous)
        previous_note = {
            "path": str(args.traffic_previous),
            "used": previous is not None,
            "problem": problem,
        }
        if problem:
            LOG.warning("--traffic-previous not used: %s", problem)

    recorder: ReplyRecorder | None = None
    if args.record_replies is not None:
        try:
            recorder = ReplyRecorder(
                args.record_replies,
                token=token,
                pool=args.record_pool or scope.pool_id,
                at=moment.iso,
            )
        except OSError as exc:
            print(f"could not open {args.record_replies}: {exc}", file=sys.stderr)
            return EXIT_CONFIG

    def make_client() -> Any:
        if using_fixtures:
            return FixtureClient(args.fixtures)
        if snapshot_dir is not None:
            return SnapshotQueryClient(snapshot_dir, at=moment.iso)
        return PromClient(config, token, at=moment.iso)

    client: Any
    prom_build = None
    buildinfo_missing: list[dict[str, str]] = []
    try:
        client = make_client()
    except (OSError, ValueError) as exc:
        print(f"config error: could not read the snapshot: {exc}", file=sys.stderr)
        if recorder is not None:
            recorder.close()
        return EXIT_CONFIG
    if using_fixtures:
        prom_build = "fixture"
        prom_url = f"fixtures://{args.fixtures}"
    elif snapshot_dir is not None:
        prom_url = f"snapshot://{snapshot_dir}"
        try:
            prom_build = (client.buildinfo().get("data") or {}).get("version")
        except ReplyNotRecordedError:
            buildinfo_missing.append({"label": core_replies.BUILDINFO_LABEL, "query": ""})
        except QueryError as exc:
            LOG.info("the snapshot holds a failed Prometheus buildinfo: %s", exc.detail)
    else:
        prom_url = config.url
        try:
            info = client.buildinfo(timeout=min(config.timeout_s, 10))
            prom_build = (info.get("data") or {}).get("version")
        except Exception as exc:  # buildinfo is advisory, not a gate
            LOG.info("could not read Prometheus buildinfo: %s", scrub(str(exc), token))

    cache = QueryCache(client, float(config.timeout_s), recorder)

    abort: dict[str, Any] | None = None
    verdicts: list[Verdict] = []
    budget_exceeded = False
    traffic_block: dict[str, Any] | None = None
    traffic_discovery: dict[str, Any] | None = None
    try:
        # One traffic check for this pool, before any rule (Phase 1 step 7).
        # ok / adapted / mixed: the EPPs it names fill $EPP_SELECTOR, so a
        # rollout to a new EPP version is followed and reported. unknown /
        # setup_error: every rule whose question uses $EPP_SELECTOR stops.
        form, sources = recorded_traffic(cache, client, moment.iso,
                                         form=getattr(args, "traffic_form", None))
        carry = snapshot_carry(snapshot_dir) if form == "pods" else None
        traffic_result, traffic_block = check_pool_traffic(
            cluster, scope.pool_id, sources, previous, form=form, carry=carry,
        )
        # On a pods day, in the carry's shape: the next run's history.
        traffic_discovery = core_traffic.saved_discovery(
            traffic_result, carry, previous, day=moment.day)
        log_traffic(traffic_block)
        scope = core_scope.pool_scope(cluster, scope.pool_id, traffic=traffic_block)
        servers_missing: ReplyNotRecordedError | None = None
        if needs_server_names(scope):
            servers, why = pool_servers(cache, scope)
            if servers:
                scope = core_scope.pool_scope(
                    cluster, scope.pool_id, traffic=traffic_block, servers=servers
                )
            else:
                LOG.warning("GPU rules stay stopped for pool %s: %s", scope.pool_id, why)
                servers_missing = cache.not_recorded_error(
                    render_names(SERVER_PODS_TEMPLATE, scope)
                )
        # Which prefix producer indexes which role is the pool's fit, not
        # cluster.yaml: $PREFILL_INDEX_PRODUCERS and $DECODE_INDEX_PRODUCERS.
        scope = fitting.scope_with_producers(scope)
        others = other_epps(cluster, scope)
        bound = [bind_rule(t, scope, other_epps=others) for t in lint_result["fitted"]]
        if servers_missing is not None:
            bound = [servers_not_recorded(r, servers_missing) for r in bound]
        selected = _select_rules(bound, args)
    except Exception as exc:  # the check never raises on bad replies; this is a bug
        abort = {"reason": type(exc).__name__, "detail": scrub(str(exc), token)}
        selected = []
    rules_sha = rules_dir_sha256(args.rules_dir, scope, fitting, baselines,
                                 extra_dir=_extra(args))

    try:
        if abort is not None:
            raise RuntimeError("traffic check failed")
        verdicts, budget_exceeded = execute_run(
            selected,
            cache,
            global_lookback=global_lookback,
            started_monotonic=started_monotonic,
        )
    except Exception as exc:  # an exception outside any rule becomes the abort block
        if abort is None:
            abort = {
                "reason": type(exc).__name__,
                "detail": scrub(str(exc), token),
            }
    finally:
        client.close()

    finished = _utc_now()
    counts = count_verdicts(verdicts)
    # Every question the snapshot had no reply for, listed once, loudly.
    not_recorded = list(buildinfo_missing) + list(cache.not_recorded)
    for item in not_recorded:
        item["moment"] = moment.iso

    # Did every rule fail to reach Prometheus? Then the run is unreachable,
    # not merely degraded.
    # A rule stopped for this pool asked nothing, so it says nothing either way.
    asked = [v for v in verdicts if v.verdict != "stopped"]
    unreachable = bool(asked) and all(
        v.verdict == "error"
        and (v.error or {}).get("retryable")
        and (v.error or {}).get("reason") in {"guard_unavailable", "query_failed"}
        for v in asked
    )

    if abort is not None:
        exit_code = EXIT_UNREACHABLE if isinstance(abort, Mapping) else EXIT_DEGRADED
        run_complete = False
    elif unreachable:
        exit_code = EXIT_UNREACHABLE
        run_complete = False
        abort = {
            "reason": "prometheus_unreachable",
            "detail": "every rule's first query failed against "
            f"{prom_url} after {config.retries + 1} attempt(s). Collection failed; "
            "do not read these verdicts as cluster facts.",
        }
    else:
        exit_code = run_exit_code(counts, budget_exceeded, len(not_recorded))
        run_complete = True

    newest_sample_at = None
    header = core_timing.output_header(
        cluster_id=scope.cluster_id,
        pool_id=scope.pool_id,
        moment=moment.iso,
        run_kind=run_kind,
        tool=RECORD_TOOL,
        versions={"core": core_package.CORE_VERSION, "tool": SCRIPT_VERSION},
        traffic=traffic_block,
        snapshot_id=snapshot_id,
    )
    doc: dict[str, Any] = {
        # The shared output header (detectors/core timing.py): cluster, pool,
        # moment, run kind, versions, and this pool's traffic block (status,
        # EPPs in use, changes, to_confirm, reasons). A runner reads this.
        "header": header,
        "schema_version": SCHEMA_VERSION,
        "run_complete": run_complete,
        "run": {
            "id": _iso(started),
            "started_at": _iso(started),
            "finished_at": _iso(finished),
            "duration_s": round((finished - started).total_seconds(), 1),
            "prom_url": prom_url,
            "prom_build": prom_build,
            "evaluated_at": moment.iso,
            "default_lookback": global_lookback or config.default_lookback,
            "rules_dir_sha256": rules_sha,
            "script_version": SCRIPT_VERSION,
            "cluster": {
                "namespace": scope.namespace,
                "model": pool_model(cluster, scope.pool_id),
                "epp_scope": scope.values.get("EPP_ACTIVE"),
                "cluster_id": scope.cluster_id,
                "pool_id": scope.pool_id,
            },
        },
        # Pass this file as the next run's --traffic-previous. (The pool's
        # traffic block itself is in the header.)
        "traffic_discovery": traffic_discovery,
        "counts": counts,
        # From a snapshot: every question with no saved reply. Never zero,
        # never empty, never silent: each one is also named on the rule.
        "replies_not_recorded": not_recorded,
        "verdicts": [v.to_json() for v in verdicts],
    }
    if previous_note is not None:
        doc["traffic_previous"] = previous_note
    if abort is not None:
        doc["abort"] = abort
    if budget_exceeded:
        doc["partial"] = True

    try:
        write_json_atomic(out_path, doc)
    except OSError as exc:
        print(f"could not write {out_path}: {exc}", file=sys.stderr)
        if recorder is not None:
            recorder.close()
        return EXIT_UNREACHABLE

    if not args.no_state and not core_timing.counts_for_history(run_kind):
        LOG.info(
            "what-if run: the last-run marker and the rule history are not touched"
        )
    elif not args.no_state:
        write_last_run_marker(
            args.state_dir,
            finished_at=_iso(finished),
            exit_code=exit_code,
            run_complete=run_complete,
            newest_sample_at=newest_sample_at,
            verdicts_path=str(out_path),
            rules_sha=rules_sha,
        )
        try:
            record = history_record_from_doc(
                doc,
                source="fixture" if using_fixtures else run_kind,
                exit_code=exit_code,
                verdicts_path=str(out_path),
                rule_hashes=rule_definition_hashes(args.rules_dir, scope, fitting, baselines,
                                                   extra_dir=_extra(args)),
            )
        except HistoryError as exc:
            LOG.warning("could not build the history record (%s)", exc)
        else:
            append_run_history(args.state_dir, record)

    if not_recorded:
        LOG.warning(
            "%d question(s) had no saved reply in the snapshot (reply not recorded); "
            "see replies_not_recorded in %s", len(not_recorded), out_path,
        )
    print(
        f"llm-d-rule-pack {moment.day}: {counts['total']} rules, "
        f"{counts['ok']} ok, {counts['warn']} warn, {counts['crit']} crit, "
        f"{counts['info']} info, {counts['absent']} absent, {counts['error']} error, "
        f"{counts['stopped']} stopped, {counts['not_recorded']} not recorded "
        f"(exit {exit_code})"
    )

    if recorder is not None:
        # Decision A9. Everything above is final: verdicts.json, the marker,
        # the history line and the summary are written. Only now are the
        # questions a guard skipped sent, on a fresh client, so they cannot
        # touch any of it. The guard-first order of the run itself is unchanged.
        try:
            # From a snapshot nothing can be sent: the skipped questions wait
            # for a live run.
            if abort is None and snapshot_dir is None:
                questions = skipped_questions(
                    selected, verdicts, cache.issued, global_lookback=global_lookback
                )
                if questions:
                    send_skipped_questions(
                        questions, make_client(), float(config.timeout_s), recorder
                    )
        except Exception as exc:  # never changes the exit code
            LOG.warning("skipped-question pass failed: %s", scrub(str(exc), token))
        finally:
            recorder.close()
        LOG.info("recorded %d replies to %s", recorder.lines, recorder.path)
    return exit_code


def cmd_status(args: argparse.Namespace) -> int:
    """Readiness facts. Evaluates NO rule, writes nothing, starts nothing.

    This function has its own code path. It never calls execute_run or
    evaluate_rule, and the only PromQL it may send is
    STATUS_FRESHNESS_TEMPLATE, which is fixed above rather than loaded from
    rules/, with the pool's scope from cluster.yaml.
    """
    safety_error: str | None = None
    config: Config | None = None
    cluster: core_scope.Cluster | None = None
    scope: core_scope.PoolScope | None = None
    token = ""
    try:
        config = load_config(args.config if args.config.is_file() else None)
        if args.prom_url:
            config.url = normalize_prom_url(args.prom_url)
        if args.fixtures is None:
            token = startup_safety_checks(
                config, token_file=args.token_file, require_token=False
            )
        else:
            refuse_if_inference_env_configured()
        # The freshness question's scope comes from cluster.yaml.
        cluster, scope = load_pool_scope(args)
    except SafetyError as exc:
        safety_error = str(exc)

    LOG.addFilter(ScrubFilter(token))

    lint_result = _lint_pass(args.rules_dir, extra_dir=_extra(args), cluster=cluster)
    lint_public = {
        "ok": lint_result["ok"],
        "rules_loaded": lint_result["rules_loaded"],
        "errors": lint_result["errors"],
        "checks": lint_result["checks"],
    }

    last_run: dict[str, Any] = {
        "known": False,
        "finished_at": None,
        "age_s": None,
        "age_human": None,
        "exit_code": None,
        "run_complete": None,
        "newest_sample_at": None,
        "verdicts_path": None,
        "verdicts_readable": None,
    }
    marker_problem = None
    if not args.no_state:
        marker, marker_problem = read_last_run_marker(args.state_dir)
        if marker is not None:
            finished_at = marker.get("finished_at")
            parsed = _parse_iso(str(finished_at)) if finished_at else None
            last_run.update(
                {
                    "known": True,
                    "finished_at": finished_at,
                    "exit_code": marker.get("exit_code"),
                    "run_complete": marker.get("run_complete"),
                    "newest_sample_at": marker.get("newest_sample_at"),
                    "verdicts_path": marker.get("verdicts_path"),
                }
            )
            if parsed is not None:
                age = (_utc_now() - parsed).total_seconds()
                last_run["age_s"] = int(age)
                last_run["age_human"] = human_age(age)
            path = marker.get("verdicts_path")
            if path:
                last_run["verdicts_readable"] = classify_report_input(path)
        elif marker_problem:
            last_run["problem"] = marker_problem

    prometheus: dict[str, Any] = {
        "reachable": False,
        "build": None,
        "latency_ms": None,
        "newest_sample_at": None,
        "fresher_than_last_run": None,
        "url": config.url if config else None,
        "error": None,
    }

    if safety_error is None and config is not None:
        client: Any
        if args.fixtures is not None:
            client = FixtureClient(args.fixtures)
        else:
            # One attempt, short timeout. `status` being slow defeats its purpose.
            short = Config(
                url=config.url,
                allowed_paths=config.allowed_paths,
                timeout_s=int(args.timeout),
                retries=0,
                retry_backoff_s=(),
                max_concurrency=1,
                verify_tls=config.verify_tls,
                default_lookback=config.default_lookback,
            )
            client = PromClient(short, token)
        begin = _time_module.monotonic()
        try:
            info = client.buildinfo(timeout=float(args.timeout))
            prometheus["build"] = (info.get("data") or {}).get("version")
            prometheus["reachable"] = True
        except Exception as exc:
            prometheus["error"] = scrub(str(exc), token) or type(exc).__name__
        if prometheus["reachable"]:
            try:
                assert scope is not None
                result = client.query(status_freshness_query(scope), float(args.timeout))
                if result.sample_count == 1:
                    prometheus["newest_sample_at"] = _epoch_to_iso(result.samples[0].value)
            except Exception as exc:
                prometheus["error"] = scrub(str(exc), token) or type(exc).__name__
        prometheus["latency_ms"] = int((_time_module.monotonic() - begin) * 1000)
        client.close()

        seen = last_run.get("newest_sample_at")
        newest = prometheus.get("newest_sample_at")
        if last_run["known"] and seen and newest:
            a = _parse_iso(str(newest))
            b = _parse_iso(str(seen))
            if a and b:
                prometheus["fresher_than_last_run"] = a > b

    doc = build_status(
        lint_result=lint_public,
        last_run=last_run,
        prometheus=prometheus,
        safety_error=safety_error,
    )
    if marker_problem:
        doc["reason"] = doc["reason"] + f" Note: {marker_problem}."

    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        print(f"lint:       {'ok' if lint_public['ok'] else 'FAILED'} "
              f"({lint_public['rules_loaded']} rules; "
              + ", ".join(f"{k} {v}" for k, v in lint_public["checks"].items())
              + ")")
        if last_run["known"]:
            print(f"last run:   {last_run['finished_at']} ({last_run['age_human']}), "
                  f"exit {last_run['exit_code']}")
        else:
            print("last run:   unknown (no marker file; status does not guess)")
        print(f"prometheus: {'reachable' if prometheus['reachable'] else 'UNREACHABLE'} "
              f"at {prometheus['url']}")
        if prometheus["newest_sample_at"]:
            print(f"newest data: {prometheus['newest_sample_at']}")
        print(f"hint:       {doc['recommend']} (advisory only — nothing acts on this)")
        print(f"because:    {doc['reason']}")

    return status_exit_code(doc)


def _history_state_dir(args: argparse.Namespace) -> Path | None:
    if args.no_state:
        print("--no-state turns history off; this command has nothing to work on", file=sys.stderr)
        return None
    problem = getattr(args, "dirs_problem", None)
    if problem and getattr(args, "state_defaulted", False):
        print(f"config error: {problem}", file=sys.stderr)
        return None
    return args.state_dir


def _history_pool(args: argparse.Namespace) -> str | None:
    """The pool a history command is about: --pool, or the one pool of
    --cluster. None when neither says (then a history file that holds
    several pools is refused, never added up)."""
    if getattr(args, "pool", None):
        return str(args.pool)
    path = getattr(args, "cluster", None)
    if path is None:
        return None
    try:
        ids = core_scope.load_cluster(path).pool_ids()
    except (core_scope.ScopeError, OSError):
        return None
    return ids[0] if len(ids) == 1 else None


def cmd_history(args: argparse.Namespace) -> int:
    """Read-only over local files. Sends no query, needs no token."""
    state_dir = _history_state_dir(args)
    if state_dir is None:
        return EXIT_CONFIG
    if args.days < 1:
        print("--days must be at least 1", file=sys.stderr)
        return EXIT_CONFIG
    if args.today:
        try:
            today = datetime.strptime(args.today, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            print(f"--today must be YYYY-MM-DD, got {args.today!r}", file=sys.stderr)
            return EXIT_CONFIG
    else:
        today = _utc_now()

    lint_result = _lint_pass(args.rules_dir, extra_dir=_extra(args))
    ids = sources = None
    if lint_result["ok"]:
        ids = [r.id for r in lint_result["rules"]]
        sources = {r.id: r.threshold_source for r in lint_result["rules"]}
    else:
        print("note: rules/ does not lint, so the report cannot compare history "
              "with the current pack", file=sys.stderr)
    try:
        report = build_history_report(
            state_dir,
            today=today,
            days=args.days,
            include_fixtures=args.include_fixtures,
            current_rule_ids=ids,
            current_rule_sources=sources,
            pool_id=_history_pool(args),
        )
    except HistoryError as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
    if args.out:
        try:
            write_json_atomic(args.out, report)
        except OSError as exc:
            print(f"could not write {args.out}: {exc}", file=sys.stderr)
            return EXIT_STATE
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_history_text(report))
    return EXIT_OK


def cmd_label(args: argparse.Namespace) -> int:
    state_dir = _history_state_dir(args)
    if state_dir is None:
        return EXIT_CONFIG
    pool_id = _history_pool(args)
    try:
        if args.window:
            window = parse_window(args.window)
        else:
            window = _latest_fired_window(state_dir, args.rule_id, pool_id=pool_id)
            if window is None:
                print(f"no recorded firing for {args.rule_id}; pass --window", file=sys.stderr)
                return EXIT_CONFIG
        seen = _signal_in_window(state_dir, args.rule_id, window, pool_id=pool_id)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG
    except HistoryError as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
    if seen is None:
        print(f"no complete run recorded for {args.rule_id} in {window}", file=sys.stderr)
        return EXIT_CONFIG
    if seen != "fired":
        print(
            f"{args.rule_id} did not fire in {window} (verdict {seen}). Labels are for "
            "firings. If it should have fired, record a miss instead:\n"
            f"  run_rules.py miss \"...\" --window {window} --rule {args.rule_id}",
            file=sys.stderr,
        )
        return EXIT_CONFIG
    record = {
        "history_schema": HISTORY_SCHEMA_VERSION,
        "recorded_at": _iso(_utc_now()),
        "rule": args.rule_id,
        "window_id": window,
        "outcome": args.outcome,
        "note": args.note,
    }
    if pool_id is not None:
        record["pool_id"] = pool_id
    try:
        _append_jsonl(history_dir(state_dir) / HISTORY_LABELS_FILE, record)
    except OSError as exc:
        print(f"state error: could not record the label: {exc}", file=sys.stderr)
        return EXIT_STATE
    print(f"labelled {args.rule_id} {window}: {args.outcome}")
    return EXIT_OK


def cmd_miss(args: argparse.Namespace) -> int:
    state_dir = _history_state_dir(args)
    if state_dir is None:
        return EXIT_CONFIG
    try:
        window = parse_window(args.window) if args.window else window_id_for(_utc_now())
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG
    if not args.what.strip():
        print("say what was missed", file=sys.stderr)
        return EXIT_CONFIG
    if args.rule:
        lint_result = _lint_pass(args.rules_dir, extra_dir=_extra(args))
        if lint_result["ok"] and args.rule not in {r.id for r in lint_result["rules"]}:
            print(f"--rule names an unknown rule id: {args.rule}", file=sys.stderr)
            return EXIT_CONFIG
    record = {
        "history_schema": HISTORY_SCHEMA_VERSION,
        "recorded_at": _iso(_utc_now()),
        "window_id": window,
        "what": " ".join(args.what.split()),
        "rule": args.rule,
        "source": args.source,
    }
    pool_id = _history_pool(args)
    if pool_id is not None:
        record["pool_id"] = pool_id
    try:
        _append_jsonl(history_dir(state_dir) / HISTORY_MISSES_FILE, record)
    except OSError as exc:
        print(f"state error: could not record the miss: {exc}", file=sys.stderr)
        return EXIT_STATE
    print(f"recorded miss for {window}" + (f" against {args.rule}" if args.rule else " (no rule named)"))
    return EXIT_OK


def cmd_import_history(args: argparse.Namespace) -> int:
    """Add old verdicts.json files. Rule definition hashes are left empty,
    because today's rules/ may not be the rules those runs used."""
    state_dir = _history_state_dir(args)
    if state_dir is None:
        return EXIT_CONFIG
    try:
        runs, _ = _read_jsonl(history_dir(state_dir) / HISTORY_RUNS_FILE)
    except HistoryError as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
    known = {r.get("run_id") for r in runs}
    added = skipped = 0
    for path in args.paths:
        if classify_report_input(path) != "ok":
            print(f"skipped {path}: unreadable or a failed collection", file=sys.stderr)
            skipped += 1
            continue
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        try:
            record = history_record_from_doc(
                doc,
                source="import",
                exit_code=None,
                verdicts_path=str(path),
                rule_hashes=None,
            )
        except HistoryError as exc:
            print(f"skipped {path}: {exc}", file=sys.stderr)
            skipped += 1
            continue
        if record["run_id"] in known:
            print(f"skipped {path}: run {record['run_id']} is already in history", file=sys.stderr)
            skipped += 1
            continue
        try:
            _append_jsonl(history_dir(state_dir) / HISTORY_RUNS_FILE, record)
        except OSError as exc:
            print(f"state error: {exc}", file=sys.stderr)
            return EXIT_STATE
        known.add(record["run_id"])
        added += 1
    print(f"imported {added} run(s), skipped {skipped}")
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = build_parser()
    args = parser.parse_args(_normalize_argv(argv))
    setup_logging(getattr(args, "log_level", "INFO"))
    args.dirs_problem = pool_dirs(args)

    subcommand = args.subcommand or "run"

    if subcommand == "lint":
        return cmd_lint(args)
    if subcommand == "status":
        return cmd_status(args)
    if subcommand == "history":
        return cmd_history(args)
    if subcommand == "label":
        return cmd_label(args)
    if subcommand == "miss":
        return cmd_miss(args)
    if subcommand == "import-history":
        return cmd_import_history(args)
    return cmd_run(args)

