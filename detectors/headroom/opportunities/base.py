"""The opportunity contract. §3.1.

Five different models, one output shape. That is what makes the ledger
diffable window over window.

Two types, and the difference between them is the point of the whole package:

  Opportunity — there is a number, and it carries its own shown work, its own
                assumptions, and a tier PER UNIT.
  DarkEntry   — there is no number, there never can be, and the type makes
                that structurally true rather than merely documented.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from detectors.headroom.errors import ValidationError

Tier = Literal["measured", "modeled", "speculative"]
GuardState = Literal["present", "absent", "scraped_but_flat", "sampled"]

ActionKind = Literal[
    "plugin_ordering", "filter_config", "vllm_flag",
    "dashboard", "investigate", "none",
]
FixKind = Literal["vllm_flag", "epp_config", "dashboard", "none"]
DetectionMode = Literal["absent", "scraped_but_flat", "present_unused"]

#: How a pool fact that the pool does not record reads in an entry's words.
NOT_RECORDED = "not recorded for this pool"


def fact_num(value: Any, suffix: str = "") -> str:
    """A pool fact (a level or a baseline) for an entry's words, as written
    (`0.98`, `70`, `500`), or NOT_RECORDED. Never a number from code."""
    return NOT_RECORDED if value is None else f"{value:g}{suffix}"


def gpu_words(gpu_type: Optional[str]) -> str:
    """The pool's GPUs in a sentence, from cluster.yaml's gpu_type: `the
    M70s` for `Madeup GPU M70 48GB`, `the <gpu_type> GPUs` when it has no
    short model name, `the GPUs` when the pool declares none."""
    import re
    if not gpu_type:
        return "the GPUs"
    for token in str(gpu_type).replace("-", " ").split():
        if re.fullmatch(r"[A-Z]{1,3}\d{2,4}[A-Z]?", token):
            return f"the {token}s"
    return f"the {gpu_type} GPUs"


@dataclass(frozen=True)
class Assumption:
    key: str
    value: float | str
    unit: str
    source: str
    confidence: Tier
    note: str = ""

    def as_record(self) -> dict[str, Any]:
        return {
            "key": self.key, "value": self.value, "unit": self.unit,
            "source": self.source, "confidence": self.confidence,
            "note": self.note,
        }


def given_assumptions(*assumptions: "Assumption") -> tuple["Assumption", ...]:
    """The assumptions with a value. One whose value the cost model leaves
    empty (the owner's price or throughput, not given yet) was not used,
    so it is not listed as if it were (issue #19)."""
    return tuple(a for a in assumptions if a.value is not None)


@dataclass(frozen=True)
class ArithmeticStep:
    """One line of shown work.

    `expr` is the formula, `substituted` is the same formula with the actual
    numbers in it, and `result` is what it evaluates to. The harness re-parses
    `substituted` and checks it really does produce `result` (§3.3). A number
    cannot drift from its own shown work.
    """

    expr: str          # "misses_per_day * placement_fraction"
    substituted: str   # "41_800_000 * 0.37"
    result: float
    unit: str

    def as_record(self) -> dict[str, Any]:
        return {
            "expr": self.expr, "substituted": self.substituted,
            "result": self.result, "unit": self.unit,
        }


@dataclass(frozen=True)
class GuardResult:
    metric: str
    state: GuardState
    detail: str
    blocks_entry: bool

    def as_record(self) -> dict[str, Any]:
        return {
            "metric": self.metric, "state": self.state,
            "detail": self.detail, "blocks_entry": self.blocks_entry,
        }


@dataclass(frozen=True)
class Opportunity:
    entry_id: str
    title: str
    category: Literal["headroom"]
    recoverable: float
    unit: str   # "tokens/day" | "gpu_seconds/day" | "usd/day" | "effective_pods"
    recoverable_secondary: dict[str, float] = field(default_factory=dict)
    tier: Tier = "modeled"
    tier_reason: str = ""
    tier_map: dict[str, str] = field(default_factory=dict)
    assumptions: tuple[Assumption, ...] = ()
    arithmetic: tuple[ArithmeticStep, ...] = ()
    guards: tuple[GuardResult, ...] = ()
    caveats: tuple[str, ...] = ()
    discount_applied: Optional[float] = None
    discount_reason: str = ""
    recommended_action: str = ""
    action_kind: ActionKind = "investigate"
    action_is_write: bool = True
    how_to_verify: str = ""
    verify_query: str = ""
    queries: tuple[dict, ...] = ()
    context_metrics: dict[str, Any] = field(default_factory=dict)
    model_version: str = "1"

    # The value ranking uses, when it differs from the headline. §7.3: if a
    # model emits both a notional idle figure and a smaller actionable one,
    # the ACTIONABLE one is ranked. HL-002 ranks $3,225.60/day (scale down 7
    # pods), not $3,635.71/day (idle capacity that nobody can bank).
    actionable_secondary: dict[str, float] = field(default_factory=dict)
    actionable_reason: str = ""

    status: Literal["open", "suppressed"] = "open"
    suppressed_reason: str = ""

    def recoverable_in(self, unit: str) -> Optional[float]:
        """The value in `unit`, or None if this entry has no such unit.

        None, not 0. An entry with no dollar figure has no dollar figure.
        """
        if unit == self.unit:
            return self.recoverable
        return self.recoverable_secondary.get(unit)

    def actionable_in(self, unit: str) -> Optional[float]:
        """The ranked value in `unit`: the actionable figure if one exists."""
        if unit in self.actionable_secondary:
            return self.actionable_secondary[unit]
        return self.recoverable_in(unit)

    def tier_for(self, unit: str) -> Optional[str]:
        """The tier of ONE unit. Deliberately per-unit, not per-entry.

        A single entry can be `modeled` in tokens/day and `speculative` in
        usd/day, because the dollar bridge runs through two speculative
        constants. That is the honest representation.
        """
        if self.tier_map:
            return self.tier_map.get(unit)
        return self.tier if unit == self.unit else None

    def all_units(self) -> list[str]:
        return [self.unit] + [
            u for u in self.recoverable_secondary if u != self.unit
        ]


_CONTEXT_LABEL_KEYS = ("label", "note", "why_not_the_headline")


def _validate_dark_context(context: dict, entry_id: str) -> dict:
    """Let a dark entry carry evidence, without letting it carry an answer.

    HL-003's whole argument is a worked demonstration: an empty numerator
    over a healthy request-count denominator coerces to a confident `0`. The
    demonstration needs the denominator, and a proxy figure is genuinely
    useful context — so `context` exists. But the moment a dark entry holds
    a bare number, something downstream will read it as the answer, which is
    exactly the failure the whole design exists to prevent.

    So the rule is structural rather than advisory: a number may appear in
    `context` only inside a dict that also carries a label, a note, or the
    reasons it is not the headline. A reader cannot reach the figure without
    passing the caveat, and a naive consumer walking the tree for values
    finds dicts rather than floats.

    This is deliberately NOT `recoverable` by another name. These values are
    in units the entry does not claim (a latency fraction, a request count),
    they are never ranked, never converted, never summed, and never tiered.
    """
    for key, value in context.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            raise ValidationError(
                f"{entry_id}: dark context key {key!r} holds a bare number "
                f"({value!r}). A dark entry may carry evidence but never an "
                f"unlabelled figure — wrap it in a dict with a `label`, a "
                f"`note`, or `why_not_the_headline`, so nothing downstream "
                f"can mistake it for a recoverable amount."
            )
        if isinstance(value, dict) and "value" in value:
            if not any(k in value for k in _CONTEXT_LABEL_KEYS):
                raise ValidationError(
                    f"{entry_id}: dark context key {key!r} carries a value "
                    f"with no label, note, or why_not_the_headline. An "
                    f"unqualified number on a dark entry becomes the "
                    f"headline by default, because it is the only number "
                    f"on the page."
                )
    return context


class DarkEntry:
    """A blind spot. NO recoverable number. Ever.

    Not a dataclass with `recoverable: None = None`, because that would
    happily accept DarkEntry(recoverable=5.0) and store it. The constructor
    below has no such parameter at all, so the fabricated number is a
    TypeError at the call site — the structural guarantee the design asks for,
    enforced by the type and not by a convention.

    Attribute access still works: `.recoverable` and `.unit` read as None, so
    a consumer can ask without special-casing, and will always get None.
    """

    category: Literal["dark_instrumentation"] = "dark_instrumentation"
    recoverable: None = None
    unit: None = None

    __slots__ = (
        "entry_id", "title", "detection", "detection_mode", "guards",
        "what_we_cannot_see", "why_it_matters", "fix", "fix_kind",
        "cost_of_fix", "blocked_entry_id", "metrics", "series_count",
        "increase_7d", "absent_over_7d", "detection_query", "caveats",
        "highlighted", "model_version", "context",
    )

    def __init__(
        self,
        entry_id: str,
        title: str,
        detection: str = "",
        detection_mode: DetectionMode = "absent",
        guards: tuple[GuardResult, ...] = (),
        what_we_cannot_see: str = "",
        why_it_matters: str = "",
        fix: str = "",
        fix_kind: FixKind = "none",
        cost_of_fix: str = "",
        blocked_entry_id: Optional[str] = None,
        metrics: tuple[str, ...] = (),
        series_count: Optional[int] = None,
        increase_7d: Optional[float] = None,
        absent_over_7d: Optional[int] = None,
        detection_query: str = "",
        caveats: tuple[str, ...] = (),
        highlighted: bool = False,
        model_version: str = "1",
        context: Optional[dict] = None,
    ) -> None:
        self.entry_id = entry_id
        self.title = title
        self.detection = detection
        self.detection_mode = detection_mode
        self.guards = guards
        self.what_we_cannot_see = what_we_cannot_see
        self.why_it_matters = why_it_matters
        self.fix = fix
        self.fix_kind = fix_kind
        self.cost_of_fix = cost_of_fix
        self.blocked_entry_id = blocked_entry_id
        self.metrics = metrics
        self.series_count = series_count
        self.increase_7d = increase_7d
        self.absent_over_7d = absent_over_7d
        self.detection_query = detection_query
        self.caveats = caveats
        self.highlighted = highlighted
        self.model_version = model_version
        self.context = _validate_dark_context(context or {}, entry_id)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("recoverable", "unit", "category"):
            raise AttributeError(
                f"DarkEntry.{name} is fixed at None/dark_instrumentation. A "
                f"dark entry cannot be given a recoverable number."
            )
        object.__setattr__(self, name, value)

    def recoverable_in(self, unit: str) -> None:
        """Always None. A dark entry has no value in any unit."""
        return None

    def tier_for(self, unit: str) -> None:
        """Always None. `dark_instrumentation` is not a tier (§6.3)."""
        return None

    def __repr__(self) -> str:
        return f"DarkEntry({self.entry_id!r}, mode={self.detection_mode!r})"

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, DarkEntry):
            return NotImplemented
        return all(
            getattr(self, s) == getattr(other, s) for s in self.__slots__
        )
