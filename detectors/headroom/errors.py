"""Exception types for the headroom tool.

Kept in one module so every other module can import them without cycles.
Each one maps to a CLI exit code in headroom.py (§13.3).
"""

from __future__ import annotations


class LedgerError(Exception):
    """Base for everything this package raises deliberately."""


class PrometheusUnreachable(LedgerError):
    """The metrics backend could not be reached at all. Exit 1."""


class QueryError(LedgerError):
    """A single query failed after its retries. Distinct from an EMPTY result."""


class NoValue(QueryError):
    """A question was answered, but with no number: an empty reply, or a NaN
    (an average over a day that counted no prompts). The entry that needs it
    is skipped with this reason, never built on a zero; the run's other
    entries go on (issue #635)."""


class ValidationError(LedgerError):
    """A harness invariant was violated. Exit 2 when it is a replay mismatch."""


class ReplayMismatch(ValidationError):
    """Shown work does not reproduce the headline number within tolerance."""


class ConfigError(LedgerError):
    """cost_model.yaml or metrics_manifest.yaml is missing/bad. Exit 3."""


class MissingConstant(ConfigError):
    """ctx.const() was asked for a key that is not in cost_model.yaml."""


class ValueNotGiven(ConfigError):
    """An entry needs a cost-model value the pool's cost model leaves empty
    or gives in a form the entry cannot use (one of ENTRY_SETTINGS in
    config.py). The entry is skipped with this reason, never built on a
    guess; the run's other entries go on (issue #19)."""

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(reason)
        self.key = key
        self.reason = reason


class ScopeUnavailable(ConfigError):
    """A query needs a variable the selected pool cannot fill (for example a
    GPU selector in a namespace shared by two pools, with no server list)."""

    def __init__(self, name: str, reason: str, pool: str = "") -> None:
        where = f" for pool {pool}" if pool else ""
        super().__init__(f"${name} has no value{where}: {reason}")
        self.name = name
        self.reason = reason
        self.pool = pool


class EppRulesStopped(ScopeUnavailable):
    """The pool's traffic check could not tell which EPP serves it, so no
    EPP query may be built. The entries that need one are skipped."""


class PreflightError(LedgerError):
    """A hard safety assertion failed before any query ran. Exit 4."""


class StateError(LedgerError):
    """SQLite state could not be read or written safely. Exit 5."""


class ScopingError(LedgerError):
    """An EPP query template had no {scope} slot. Never caught; always a bug."""


class ForbiddenHostError(LedgerError):
    """An HTTP call was attempted against a host outside the allowlist."""


class StatusError(LedgerError):
    """`status` itself could not answer. Exit 42."""
