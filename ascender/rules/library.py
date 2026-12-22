"""The generic rule library: rules/generic/library.yaml.

`load()` reads it and refuses a file that is wrong. `libcheck.check()`
compares it with the rule pack: every rule has an entry, and each entry's
`needs` and `context` are exactly the metrics the rule's questions read.
Tests run it, so a rule change that forgets the library fails.

`resolve_levels()` turns a default's levels into numbers for one pool, from
cluster.yaml's expected servers and the GPU series counted at onboarding.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
LIBRARY = REPO_ROOT / "rules" / "generic" / "library.yaml"
RULES_DIR = REPO_ROOT / "detectors" / "rule_pack" / "rules"
SCHEMA = "rule-library/1"

SERVES = ("reliability", "latency", "cost", "throughput", "telemetry")
WHEN_ABSENT = ("off", "report")
WHEN_ZERO = ("normal", "report", "blind")
ROUNDING = ("ceil", "floor", "nearest")
COUNTER_TYPES = ("counter", "histogram_count", "histogram_sum", "histogram_bucket")
METRIC_TYPES = COUNTER_TYPES + ("gauge",)
_RULE_KEYS = {"measures", "serves", "needs", "context", "when_absent", "when_zero", "zero_ok",
              "default", "busy", "busy_why"}
#: How a rule is judged on a busy window (ascender/busy_rules.py): judge (a
#: share, ratio, spread or CV), context (a count with levels per day: "N of
#: the day's M fell in busy windows", no flag), skip (it defines busy itself,
#: or is a setup check), not yet (it reads one instant: it needs a window in
#: its question first).
BUSY = ("judge", "context", "skip", "not yet")
_DEFAULT_KEYS = {"threshold_source", "levels", "note", "sized_for"}

#: A metric name followed by its selector, in a PromQL question.
_SELECTOR = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\s*\{")
#: Words before "{" that are not metric names.
_NOT_METRICS = {"by", "without", "on", "ignoring", "group_left", "group_right"}


class LibraryError(ValueError):
    pass


@dataclass(frozen=True)
class Metric:
    name: str
    type: str
    component: str
    source: Optional[Mapping[str, Any]]
    since: str
    gate: Optional[str] = None
    note: Optional[str] = None
    #: The name an older build used for the same metric, as the library
    #: records it (`older_name`, first word), and the rest of that note.
    older_name: Optional[str] = None
    older_note: Optional[str] = None

    @property
    def is_counter(self) -> bool:
        return self.type in COUNTER_TYPES

    def where(self) -> str:
        """file:line, or why there is none."""
        if not self.source:
            return f"not found in source ({self.since})"
        s = self.source
        return f"{s['repo']} {s['path']}:{s['line']}"


@dataclass(frozen=True)
class Default:
    levels: Mapping[str, Any]
    threshold_source: Optional[str] = None
    note: Optional[str] = None
    sized_for: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LibRule:
    id: str
    measures: str
    serves: tuple[str, ...]
    needs: tuple[str, ...]
    context: tuple[str, ...]
    when_absent: str
    when_zero: str
    zero_ok: tuple[str, ...]
    default: Default
    #: one of BUSY; None when the entry does not say (libcheck reports it)
    busy: Optional[str] = None
    busy_why: Optional[str] = None


@dataclass(frozen=True)
class Library:
    path: str
    checked_against: Mapping[str, Any]
    metrics: Mapping[str, Metric]
    rules: Mapping[str, LibRule]

    def rule(self, rule_id: str) -> Optional[LibRule]:
        return self.rules.get(rule_id)


def _list(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LibraryError(f"{where} must be a list of names")
    return tuple(value)


def _choice(value: Any, allowed: Sequence[str], where: str) -> str:
    if value not in allowed:
        raise LibraryError(f"{where} must be one of {list(allowed)}, got {value!r}")
    return str(value)


def from_dict(doc: Any, path: str = str(LIBRARY)) -> Library:
    if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA:
        raise LibraryError(f"{path}: schema must be {SCHEMA!r}")
    metrics: dict[str, Metric] = {}
    for name, raw in (doc.get("metrics") or {}).items():
        where = f"{path}: metrics.{name}"
        if not isinstance(raw, Mapping):
            raise LibraryError(f"{where} must be a mapping")
        src = raw.get("source")
        if src is not None:
            missing = [k for k in ("repo", "path", "line", "literal") if k not in src]
            if missing:
                raise LibraryError(f"{where}.source lacks {missing}")
        if src is None and not raw.get("note"):
            raise LibraryError(f"{where}: a metric with no source must say why in a note")
        older = str(raw.get("older_name") or "").strip()
        older_name, _sp, older_note = older.partition(" ")
        metrics[str(name)] = Metric(
            name=str(name), type=_choice(raw.get("type"), METRIC_TYPES, f"{where}.type"),
            component=str(raw.get("component")), source=src, since=str(raw.get("since")),
            gate=raw.get("gate"), note=raw.get("note"), older_name=older_name or None,
            older_note=older_note.strip().strip("()") or None)
    rules: dict[str, LibRule] = {}
    for rid, raw in (doc.get("rules") or {}).items():
        where = f"{path}: rules.{rid}"
        if not isinstance(raw, Mapping):
            raise LibraryError(f"{where} must be a mapping")
        unknown = sorted(set(raw) - _RULE_KEYS)
        if unknown:
            raise LibraryError(f"{where}: unknown key(s) {unknown}")
        if not str(raw.get("measures") or "").strip():
            raise LibraryError(f"{where}: says nothing about what it measures")
        serves = _list(raw.get("serves"), f"{where}.serves")
        if not serves or any(s not in SERVES for s in serves):
            raise LibraryError(f"{where}.serves must list some of {list(SERVES)}")
        needs = _list(raw.get("needs"), f"{where}.needs")
        context = _list(raw.get("context"), f"{where}.context")
        zero_ok = _list(raw.get("zero_ok"), f"{where}.zero_ok")
        for m in needs + context:
            if m not in metrics:
                raise LibraryError(f"{where}: metric {m} has no entry under metrics")
        if any(m not in needs for m in zero_ok):
            raise LibraryError(f"{where}.zero_ok names a metric that is not in needs")
        d = raw.get("default")
        if not isinstance(d, Mapping) or not isinstance(d.get("levels"), Mapping):
            raise LibraryError(f"{where}.default needs levels (levels: {{}} for none)")
        unknown = sorted(set(d) - _DEFAULT_KEYS)
        if unknown:
            raise LibraryError(f"{where}.default: unknown key(s) {unknown}")
        for key, level in d["levels"].items():
            _check_level(level, f"{where}.default.levels.{key}")
        busy = raw.get("busy")
        if busy is not None:
            busy = _choice(busy, BUSY, f"{where}.busy")
        rules[str(rid)] = LibRule(
            id=str(rid), measures=" ".join(str(raw["measures"]).split()), serves=serves,
            needs=needs, context=context,
            when_absent=_choice(raw.get("when_absent"), WHEN_ABSENT, f"{where}.when_absent"),
            when_zero=_choice(raw.get("when_zero"), WHEN_ZERO, f"{where}.when_zero"),
            zero_ok=zero_ok,
            default=Default(levels=dict(d["levels"]), threshold_source=d.get("threshold_source"),
                            note=(" ".join(str(d["note"]).split()) if d.get("note") else None),
                            sized_for=dict(d.get("sized_for") or {})),
            busy=busy, busy_why=(" ".join(str(raw["busy_why"]).split())
                                 if raw.get("busy_why") else None))
    return Library(path=path, checked_against=dict(doc.get("checked_against") or {}),
                   metrics=metrics, rules=rules)


def load(path: Path = LIBRARY) -> Library:
    return from_dict(yaml.safe_load(Path(path).read_text(encoding="utf-8")), str(path))


def _check_level(level: Any, where: str) -> None:
    if isinstance(level, bool) or isinstance(level, (int, float)):
        return
    if not isinstance(level, Mapping) or set(level) - {"of", "times", "round"} \
            or "of" not in level:
        raise LibraryError(f"{where} must be a number, true/false, or {{of, times, round}}")
    if level.get("round") is not None:
        _choice(level["round"], ROUNDING, f"{where}.round")


# --------------------------------------------------------------------------- #
# Levels for one pool
# --------------------------------------------------------------------------- #


def pool_facts(*, expected_servers: Optional[int], expected_pods: Optional[Mapping[str, int]],
               gpu_series: Optional[int]) -> dict[str, Optional[float]]:
    """The facts a level may be worked out from. A missing one stays None."""
    out: dict[str, Optional[float]] = {"expected_servers": expected_servers,
                                       "gpu_series": gpu_series}
    for role, n in (expected_pods or {}).items():
        out[f"expected.{role}"] = n
    return out


def resolve_level(level: Any, facts: Mapping[str, Optional[float]]
                  ) -> tuple[Any, Optional[str]]:
    """(value, None), or (None, why) when the fact it needs is missing."""
    if not isinstance(level, Mapping):
        return level, None
    fact = facts.get(str(level["of"]))
    if fact is None:
        return None, f"needs {level['of']}, which is not known for this pool"
    value = float(fact) * float(level.get("times", 1))
    how = level.get("round")
    if how == "ceil":
        value = math.ceil(value - 1e-9)
    elif how == "floor":
        value = math.floor(value + 1e-9)
    elif how == "nearest":
        value = math.floor(value + 0.5)
    if float(value).is_integer():
        value = int(value)
    return value, None


def resolve_levels(rule: LibRule, facts: Mapping[str, Optional[float]]
                   ) -> tuple[dict[str, Any], list[str]]:
    """The default levels with every formula filled in, and the problems."""
    out: dict[str, Any] = {}
    problems = []
    for key, level in rule.default.levels.items():
        value, why = resolve_level(level, facts)
        if why:
            problems.append(f"{key} {why}")
        else:
            out[key] = value
    return out, problems


# --------------------------------------------------------------------------- #
# The rule pack's rule IDs (read as YAML: this module never imports the pack,
# so code the tick runs can use it; libcheck.py compares the two in full)
# --------------------------------------------------------------------------- #


def recorded_metrics(library: Optional[Library] = None) -> dict[str, str]:
    """Every metric a pool needs recorded before it can be onboarded: the
    ones the library's rules read (needs and context), and the older name
    the library records for each, so onboarding can tell an older build
    from a missing metric. name -> its component (vllm, epp, gpu)."""
    lib = library or load()
    out: dict[str, str] = {}
    for rule in lib.rules.values():
        for name in rule.needs + rule.context:
            m = lib.metrics[name]
            out[name] = m.component
            if m.older_name:
                out[m.older_name] = m.component
    return dict(sorted(out.items()))


def metrics_in(text: str) -> set[str]:
    return {m for m in _SELECTOR.findall(text) if m not in _NOT_METRICS}


def pack_rule_ids(rules_dir: Path = RULES_DIR) -> list[str]:
    """The rule pack's rule IDs, in file order."""
    out = []
    for f in sorted(Path(rules_dir).glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if isinstance(r, Mapping) and r.get("id"):
                out.append(str(r["id"]))
    return out


#: A question's role filter: `$ROLE_LABEL="prefill"`.
_ROLE_FILTER = re.compile(r'\$ROLE_LABEL\s*=\s*"([^"]+)"')


def pack_rule_roles(rules_dir: Path = RULES_DIR) -> dict[str, set[str]]:
    """The pod roles each rule pack rule's value questions (`query`,
    `queries`) filter on (`$ROLE_LABEL="prefill"`), by rule ID. A rule is
    listed only when every value question has a role filter: one that reads
    every pod reads the pool whatever its roles. Guards and corroborating
    questions are not read; they do not make the value."""
    out: dict[str, set[str]] = {}
    for f in sorted(Path(rules_dir).glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if not (isinstance(r, Mapping) and r.get("id")):
                continue
            queries = r.get("queries")
            texts = [r.get("query")] + (list(queries.values())
                                        if isinstance(queries, Mapping) else [])
            texts = [t for t in texts if isinstance(t, str)]
            found = [set(_ROLE_FILTER.findall(t)) for t in texts]
            if found and all(found):
                out[str(r["id"])] = set().union(*found)
    return out
