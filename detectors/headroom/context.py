"""RunContext — everything a model is allowed to touch. §3.2.

Deliberately narrow. A model gets four things: queries, guards, constants, and
a pinned timestamp, plus the pool's own facts (its levels and baselines,
already read for it). It gets no clock, no filesystem, no network of its own, and
no way to find out how many times it has been run.

The pinned timestamp is the important one. Every query in a run evaluates at
the same instant, so a run is a coherent snapshot rather than a smear across
however long the process took. It is also what makes `--at` work for backfill
and for tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

from detectors.headroom.errors import MissingConstant, ValueNotGiven
from detectors.headroom.opportunities.base import ArithmeticStep, GuardResult
from detectors.headroom.promql import QueryResult
from detectors.headroom.units import per_day_factor


@dataclass
class RunContext:
    """What a model sees.

    `window_id` is present so a model can quote it in a caveat string. Models
    must never BRANCH on it — a model whose arithmetic depends on which window
    it is running in is not a model, it is a guess that changes its mind. The
    §14.6 lint checks for this.
    """

    query_fn: Callable[[str, str, str], QueryResult]
    guard_fn: Callable[[str], GuardResult]
    const_fn: Callable[[str], Any]
    query_end: datetime
    window_id: str
    window_index: int
    window_hours: int = 24
    lookback: str = "24h"
    guard_window: str = "7d"      # flat-counter check (CONVENTIONS §5)
    absent_window: str = "24h"    # absent check (CONVENTIONS §5)
    mode: str = "tokens_and_dollars"
    tier_cap: Optional[str] = None
    queries_run: list[dict] = field(default_factory=list)
    tier_fn: Optional[Callable[[str], str]] = None
    #: The pool's own facts from the workspace (Phase 1 step 8), for levels
    #: and words that differ per pool. Built by headroom (pool_fact_fns);
    #: a model never reads a file. Each answer is None when the pool does
    #: not record it: unknown, never a default and never another pool's.
    level_fn: Optional[Callable[[str, str], Any]] = None
    baseline_fn: Optional[Callable[[str, Optional[str]], Any]] = None
    gpu_type: Optional[str] = None

    def const_tier(self, key: str) -> str:
        """The declared tier of a constant, so worst_tier() chains are built
        from the cost model rather than from a literal in a model file."""
        if self.tier_fn is None:
            return "speculative"
        return self.tier_fn(key)

    def query(self, name: str, promql: str, lookback: Optional[str] = None) -> QueryResult:
        window = lookback or self.lookback
        result = self.query_fn(name, promql, window)
        self.queries_run.append(
            {"name": name, "promql": promql, "window": window}
        )
        return result

    def per_day(self, total: Optional[float]) -> Optional[float]:
        """A total read with `increase(...[lookback])`, as a count per day.
        The same number at the standard 24h lookback; None stays None."""
        if total is None:
            return None
        return total * per_day_factor(self.lookback)

    def per_day_steps(self, unit: str, **totals: Optional[float]
                      ) -> list[ArithmeticStep]:
        """The shown work for per_day(), one step per named lookback total.
        None at the standard 24h lookback, where the factor is 1."""
        factor = per_day_factor(self.lookback)
        if factor == 1:
            return []
        hours = 24.0 / factor
        return [ArithmeticStep(
            f"{name}_per_day = {name}_over_{self.lookback} * 24 / {hours:g}",
            f"{total!r} * 24 / {hours!r}", total * factor, unit)
            for name, total in totals.items() if total is not None]

    def guard(self, metric: str) -> GuardResult:
        return self.guard_fn(metric)

    def const(self, key: str) -> Any:
        """A constant from cost_model.yaml. Raises if missing.

        Raising is the point. A default value here would be an inlined
        constant with extra steps, and it would be invisible in the report's
        assumptions block.
        """
        return self.const_fn(key)

    def entry_setting(self, key: str, *, empty_ok: bool = False) -> Any:
        """One of headroom's per-entry model settings (config.ENTRY_SETTINGS),
        checked. ValueNotGiven, so the entry is skipped and says why, when the
        cost model leaves it empty or gives one the entry cannot use; never
        a default and never a TypeError later (issue #19). `empty_ok`: an
        empty one is None instead (an HL-002 gate, which is then unknown)."""
        from detectors.headroom.config import ENTRY_SETTINGS, entry_setting_problem

        value = self.const(key)
        why = entry_setting_problem(key, value)
        if why is None:
            return value
        if why == "empty" and empty_ok:
            return None
        what = f"leaves {key} empty" if why == "empty" else f"gives {key} as {why}"
        raise ValueNotGiven(key, (
            f"the pool's cost model {what}. It is a setting of this entry's "
            f"model (headroom's standard: {ENTRY_SETTINGS[key]['standard']:g}); "
            f"give it in cost-models/<pool>.yaml. Nothing is filled in."))

    def const_or(self, key: str, default: Any) -> Any:
        """A constant the cost model may leave out: `default` when it is not
        there (a pinned value the owner has not given, say, or a close
        floor). Never for a value an entry needs to model: that is
        const() or entry_setting()."""
        try:
            return self.const_fn(key)
        except MissingConstant:
            return default

    def level(self, rule_id: str, key: str) -> Any:
        """An alert level from the pool's rule fitting (rules/fitted.yaml),
        the one place the rule pack reads it too, so the two tools cannot
        disagree for a pool. None when the fitting does not give it."""
        return None if self.level_fn is None else self.level_fn(rule_id, key)

    def baseline(self, rule_id: str, label: Optional[str] = None) -> Any:
        """What is normal for the pool (baselines/<pool>/rule-pack.yaml):
        the rule's baseline, or one label's. None when not recorded."""
        return None if self.baseline_fn is None else self.baseline_fn(rule_id, label)

    @property
    def wants_dollars(self) -> bool:
        return self.mode == "tokens_and_dollars"
