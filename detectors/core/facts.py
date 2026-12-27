"""Per-pool cluster facts that live in the workspace, not in the tools.

Phase 1 step 8. The workspace is the folder that holds cluster.yaml. Next
to it:

    cluster.yaml                        each pool: model, gpu_type,
                                        expected_servers, expected_pods
    rules/fitted.yaml                   per pool, per rule: on, off or blind,
                                        why, and the alert levels; per pool,
                                        which pods each prefix producer's
                                        index holds (prefix_producers)
    baselines/<pool>/rule-pack.yaml     per rule: what is normal for the pool
    cost-models/<pool>.yaml             the headroom tool's cost model
    rules/approved/*.yaml               cluster rules the owner approved
                                        (decision Q9): the rule pack reads
                                        them after its own (--extra-rules-dir).
                                        Their levels are in rules/fitted.yaml.

The tools read these through this module. A needed fact that is missing is
a FactsError that names the file and what to write. Nothing here falls back
to a default: missing is never zero, and no default may name a real cluster.

Pure reading and checking. The only write is `copy_facts` (for scratch
copies), through files.py.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Union

from detectors.core import files
from detectors.core.scope import Cluster, ScopeError

FITTED_FILE = Path("rules", "fitted.yaml")
APPROVED_RULES_DIR = Path("rules", "approved")
BASELINES_DIR = Path("baselines")
COST_MODELS_DIR = Path("cost-models")
FITTED_SCHEMA = "fitted/1"
BASELINES_SCHEMA = "baselines/1"

#: The rule pack's baselines file name inside baselines/<pool>/.
RULE_PACK_BASELINES = "rule-pack.yaml"

#: A rule's fitted state. on: judged with its levels. off: the metric is
#: missing, the rule is not run. blind: the metric is there but cannot be
#: trusted, the rule is not judged.
STATES = ("on", "off", "blind")

#: The alert-level fields a fitting may set for a rule. These are the
#: rule pack's names; a rule file holds none of them (it says what to ask
#: and how to compute, the fitting says how to judge for one pool).
LEVEL_KEYS = ("warn_above", "crit_above", "warn_below", "crit_below",
              "expect_zero", "expect_nonzero", "saturation_threshold",
              "baseline_drift_warn_pct")
FLAG_LEVELS = ("expect_zero", "expect_nonzero")
#: The numeric levels that are alert levels. With a true flag level, they
#: are what lets a rule say pass-or-fail (the rule pack's
#: Rule.has_thresholds). A drift band or a saturation threshold alone is not
#: an alert level.
ALERT_LEVELS = ("warn_above", "crit_above", "warn_below", "crit_below")


def has_alert_levels(levels: Mapping[str, Any]) -> bool:
    """True when a fit's levels hold an alert level: a warn or crit value
    (0 included), or a true flag level. The rule pack's lint refuses a
    `threshold_source` with no alert level to describe, and an alert level
    with no `threshold_source`."""
    return (any(levels.get(k) is not None for k in ALERT_LEVELS)
            or any(bool(levels.get(k)) for k in FLAG_LEVELS))


PathLike = Union[str, Path]


class FactsError(ScopeError):
    """A needed per-pool fact is missing or wrong. The message says which
    file and what to write."""


# --------------------------------------------------------------------------- #
# Where the workspace is
# --------------------------------------------------------------------------- #


#: The environment variable that names the workspace folder.
WORKSPACE_ENV = "ASCENDER_WORKSPACE"
#: Where workspaces usually live: each is a folder here that holds a
#: cluster.yaml. Only listed in the error when none is named; never picked
#: on its own (issue #150). No default names a cluster.
WORKSPACES_HOME = Path("~", "ascender-workspaces")


def workspaces_found(home: Optional[PathLike] = None) -> tuple[Path, list[Path]]:
    """The workspaces folder, and each folder in it that holds a
    cluster.yaml, sorted."""
    root = Path(home if home is not None else WORKSPACES_HOME).expanduser()
    found = sorted(p.parent for p in root.glob("*/cluster.yaml")) if root.is_dir() else []
    return root, found


def only_workspace_to_read(environ: Optional[Mapping[str, str]] = None,
                           home: Optional[PathLike] = None) -> Path:
    """For local tools that run from the repo and only READ a workspace's
    names (the real-value check before a push, the name swap):
    $ASCENDER_WORKSPACE, else the one folder under ~/ascender-workspaces
    that holds a cluster.yaml. They write nothing there, so taking the only
    one cannot send work to the wrong workspace. Commands use
    find_workspace, which never picks one on its own."""
    env = os.environ if environ is None else environ
    value = (env.get(WORKSPACE_ENV) or "").strip()
    if value:
        return Path(value).expanduser()
    root, found = workspaces_found(home)
    if len(found) == 1:
        return found[0]
    if not found:
        raise FactsError(f"no workspace found: no folder under {root} holds a cluster.yaml. "
                         f"Set ${WORKSPACE_ENV} or pass the workspace folder")
    raise FactsError(f"{len(found)} workspaces under {root} ({', '.join(p.name for p in found)}); "
                     f"cannot tell which. Set ${WORKSPACE_ENV} or pass the workspace folder")


def workspace_here(cwd: Optional[PathLike] = None) -> Optional[Path]:
    """The current folder when it is a workspace (it holds a cluster.yaml),
    else None. `cwd` stands in for the current folder."""
    here = Path(cwd).expanduser() if cwd is not None else Path.cwd()
    return here if (here / "cluster.yaml").is_file() else None


def find_workspace(environ: Optional[Mapping[str, str]] = None,
                   home: Optional[PathLike] = None,
                   cwd: Optional[PathLike] = None) -> Path:
    """The workspace folder, found without naming a cluster.

    $ASCENDER_WORKSPACE when it is set. Otherwise the current folder, when
    it holds a cluster.yaml. Otherwise FactsError: it never picks a
    workspace on its own, even when ~/ascender-workspaces holds just one,
    as that may not be the one the caller is looking at (issue #150). The
    error names the workspaces found there and how to pick one, so an
    attended session can ask the owner and an unattended one stops."""
    env = os.environ if environ is None else environ
    value = (env.get(WORKSPACE_ENV) or "").strip()
    if value:
        return Path(value).expanduser()
    here = workspace_here(cwd)
    if here is not None:
        return here
    shown = Path(cwd).expanduser() if cwd is not None else Path.cwd()
    root, found = workspaces_found(home)
    pick = (f"Pick one: run the command from inside the workspace folder, pass "
            f"--workspace PATH, or set ${WORKSPACE_ENV}")
    if not found:
        raise FactsError(f"no workspace named, and the current folder ({shown}) is not one "
                         f"(it has no cluster.yaml); no folder under {root} holds a "
                         f"cluster.yaml either. {pick}")
    raise FactsError(f"no workspace named, and the current folder ({shown}) is not one "
                     f"(it has no cluster.yaml). Ascender will not pick one on its own. "
                     f"Found under {root}: {', '.join(str(p) for p in found)}. {pick}")


def workspace_of(cluster_or_path: Union[Cluster, PathLike]) -> Path:
    """The workspace: the folder that holds cluster.yaml.

    A Cluster built in memory (no `source`) has no workspace, so its facts
    cannot be found: FactsError."""
    if isinstance(cluster_or_path, Cluster):
        source = cluster_or_path.source
        if not source:
            raise FactsError(
                "this cluster was not loaded from a cluster.yaml file, so there is no "
                "workspace to read its pools' facts from")
        return Path(source).expanduser().resolve().parent
    return Path(cluster_or_path).expanduser().resolve().parent


def fitted_path(workspace: PathLike) -> Path:
    return Path(workspace) / FITTED_FILE


def approved_rule_files(workspace: PathLike) -> list[Path]:
    """The rule files in rules/approved/, sorted. None there: []."""
    d = Path(workspace) / APPROVED_RULES_DIR
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.suffix in (".yaml", ".yml") and p.is_file())


def approved_rules_dir(workspace: PathLike) -> Optional[Path]:
    """rules/approved/ when it holds a rule file, else None. An absent or
    empty folder means no extra rules, and nothing is passed, so a run
    without approved rules is the same as before the folder existed."""
    return Path(workspace) / APPROVED_RULES_DIR if approved_rule_files(workspace) else None


def baselines_path(workspace: PathLike, pool_id: str, name: str = RULE_PACK_BASELINES) -> Path:
    return Path(workspace) / BASELINES_DIR / pool_id / name


def cost_model_path(workspace: PathLike, pool_id: str) -> Path:
    """cost-models/<pool>.yaml. FactsError when it is not there."""
    path = Path(workspace) / COST_MODELS_DIR / f"{pool_id}.yaml"
    if not path.is_file():
        raise FactsError(
            f"pool {pool_id!r} has no cost model: {path} is missing. Each pool has its "
            "own (model, price and fleet differ). Write one for this pool; nothing "
            "is copied from another pool.")
    return path


# --------------------------------------------------------------------------- #
# Small checks
# --------------------------------------------------------------------------- #


def _read_yaml(path: Path) -> Any:
    import yaml
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise FactsError(f"{path} cannot be read: {exc}") from exc
    except UnicodeDecodeError:
        raise FactsError(f"{path} is not UTF-8 text") from None
    except yaml.YAMLError as exc:
        raise FactsError(f"{path} is not valid YAML: {exc}") from exc


def _text(value: Any, where: str, *, required: bool = True,
          as_written: bool = False) -> Optional[str]:
    """Text, stripped; `as_written` keeps a block's own line ends (a rule's
    note is shown exactly as the fitting wrote it)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise FactsError(f"{where} is required")
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (dict, list, tuple, set, bool)):
        raise FactsError(f"{where} must be text, got {type(value).__name__}")
    return str(value) if as_written else str(value).strip()


def _number(value: Any, where: str) -> Union[int, float]:
    """A number, kept as written (int stays int), never a bool or text."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FactsError(f"{where} must be a number, got {value!r}")
    if value != value or value in (float("inf"), float("-inf")):
        raise FactsError(f"{where} must be a finite number, got {value!r}")
    return value


def _state(value: Any, where: str) -> str:
    # YAML 1.1 reads a bare `on` / `off` as true / false.
    if value is True:
        return "on"
    if value is False:
        return "off"
    text = _text(value, where)
    if text not in STATES:
        raise FactsError(f"{where} must be one of {list(STATES)}, got {text!r}")
    return text


# --------------------------------------------------------------------------- #
# rules/fitted.yaml
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RuleFit:
    """How one pool judges one rule."""

    rule_id: str
    state: str                                   # on | off | blind
    why: str
    levels: Mapping[str, Any] = field(default_factory=dict)
    threshold_source: Optional[str] = None
    threshold_note: Optional[str] = None
    #: Whether the entry has a `levels` key at all. `levels: {}` says, on
    #: purpose, that the rule has no alert levels (it only reports). No key,
    #: or `levels:` with nothing after it, means the levels are missing,
    #: which is never read as "no levels".
    levels_given: bool = True

    def rule_fields(self) -> dict[str, Any]:
        """The fields this fitting adds to the rule's definition: its levels,
        then threshold_source and threshold_note when set."""
        out: dict[str, Any] = dict(self.levels)
        if self.threshold_source is not None:
            out["threshold_source"] = self.threshold_source
        if self.threshold_note is not None:
            out["threshold_note"] = self.threshold_note
        return out


@dataclass(frozen=True)
class PoolFitting:
    pool_id: str
    source: str                                  # the file it came from
    fitted_by: Optional[str] = None
    fitted_on: Optional[str] = None
    rules: Mapping[str, RuleFit] = field(default_factory=dict)
    #: Which pods each prefix producer's index holds (plugin_name -> prefill,
    #: decode or all), from `prefix_producers.index_role`. None: the fit does
    #: not say, and the rules that need it ask nothing (never a guess).
    prefix_producers: Optional[Mapping[str, str]] = None
    prefix_producers_from: Optional[str] = None

    def rule(self, rule_id: str) -> Optional[RuleFit]:
        return self.rules.get(rule_id)

    def scope_with_producers(self, scope: Any) -> Any:
        """`scope` (a core.scope.PoolScope) with $PREFILL_INDEX_PRODUCERS and
        $DECODE_INDEX_PRODUCERS filled from this fit."""
        from detectors.core import scope as core_scope
        return core_scope.with_prefix_producers(scope, self.prefix_producers,
                                                source=self.source)

    def not_fitted_reason(self, rule_id: str) -> str:
        return (f"rule {rule_id} is not fitted for pool {self.pool_id}: {self.source} has "
                f"no entry for it under pools.{self.pool_id}.rules")

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready, in file order (for fingerprints)."""
        out: dict[str, Any] = {"pool_id": self.pool_id, "rules": {
            rid: {"state": f.state, "why": f.why, **f.rule_fields(),
                  **({} if f.levels_given else {"levels_given": False})}
            for rid, f in self.rules.items()}}
        if self.prefix_producers is not None:
            out["prefix_producers"] = dict(self.prefix_producers)
        return out


def _prefix_producers(raw: Any, where: str) -> tuple[Optional[dict[str, str]], Optional[str]]:
    """pools.<pool>.prefix_producers: {from: text, index_role: {plugin_name:
    prefill | decode | all}}. Absent: (None, None)."""
    from detectors.core.scope import INDEX_ROLES
    if raw is None:
        return None, None
    if not isinstance(raw, Mapping):
        raise FactsError(f"{where} must be a mapping with from and index_role")
    unknown = sorted(set(raw) - {"from", "index_role", "note"})
    if unknown:
        raise FactsError(f"{where}: unknown key(s) {unknown}; known: ['from', 'index_role', "
                         "'note']")
    source = _text(raw.get("from"), f"{where}.from")
    roles = raw.get("index_role")
    if not isinstance(roles, Mapping) or not roles:
        raise FactsError(f"{where}.index_role must map each prefix producer's plugin_name to "
                         f"the pods its index holds: one of {list(INDEX_ROLES)}")
    out: dict[str, str] = {}
    for name, role in roles.items():
        name_t = _text(name, f"{where}.index_role key")
        role_t = _text(role, f"{where}.index_role.{name}")
        if role_t not in INDEX_ROLES:
            raise FactsError(f"{where}.index_role.{name} must be one of {list(INDEX_ROLES)}, "
                             f"got {role_t!r}")
        out[str(name_t)] = str(role_t)
    return out, source


def _rule_fit(rule_id: str, raw: Any, where: str) -> RuleFit:
    if not isinstance(raw, Mapping):
        raise FactsError(f"{where} must be a mapping with state and why")
    known = {"state", "why", "levels", "threshold_source", "threshold_note"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise FactsError(f"{where}: unknown key(s) {unknown}; known: {sorted(known)}")
    levels_raw = raw.get("levels")
    if levels_raw is None:
        levels_raw = {}
    if not isinstance(levels_raw, Mapping):
        raise FactsError(f"{where}.levels must be a mapping")
    levels: dict[str, Any] = {}
    for key, value in levels_raw.items():
        if key not in LEVEL_KEYS:
            raise FactsError(f"{where}.levels.{key} is not an alert level; known: "
                             f"{list(LEVEL_KEYS)}")
        if key in FLAG_LEVELS:
            if not isinstance(value, bool):
                raise FactsError(f"{where}.levels.{key} must be true or false")
            levels[key] = value
        else:
            levels[key] = _number(value, f"{where}.levels.{key}")
    return RuleFit(rule_id=rule_id, state=_state(raw.get("state"), f"{where}.state"),
                   why=_text(raw.get("why"), f"{where}.why", as_written=True),
                   levels=levels, levels_given=isinstance(raw.get("levels"), Mapping),
                   threshold_source=_text(raw.get("threshold_source"),
                                          f"{where}.threshold_source", required=False),
                   threshold_note=_text(raw.get("threshold_note"),
                                        f"{where}.threshold_note", required=False,
                                        as_written=True))


def fitting_from_dict(doc: Any, pool_id: str, source: str = "fitted.yaml") -> PoolFitting:
    """One pool's fitting from a parsed fitted.yaml. FactsError when the
    file is wrong or does not fit this pool."""
    if not isinstance(doc, Mapping):
        raise FactsError(f"{source} must be a mapping")
    if doc.get("schema") != FITTED_SCHEMA:
        raise FactsError(f"{source}: schema must be {FITTED_SCHEMA!r}, got {doc.get('schema')!r}")
    pools = doc.get("pools")
    if not isinstance(pools, Mapping):
        raise FactsError(f"{source}: pools must be a mapping of pool ID to its fitting")
    if pool_id not in pools:
        raise FactsError(
            f"pool {pool_id!r} is not fitted: {source} has no entry under pools "
            f"(fitted: {sorted(pools)}). Fit its rules first; no other pool's levels "
            "are used.")
    raw = pools[pool_id]
    where = f"{source}: pools.{pool_id}"
    if not isinstance(raw, Mapping):
        raise FactsError(f"{where} must be a mapping")
    rules_raw = raw.get("rules")
    if not isinstance(rules_raw, Mapping):
        raise FactsError(f"{where}.rules must be a mapping of rule ID to its fitting")
    rules = {str(rid): _rule_fit(str(rid), body, f"{where}.rules.{rid}")
             for rid, body in rules_raw.items()}
    producers, producers_from = _prefix_producers(raw.get("prefix_producers"),
                                                  f"{where}.prefix_producers")
    return PoolFitting(pool_id=pool_id, source=source,
                       prefix_producers=producers, prefix_producers_from=producers_from,
                       fitted_by=_text(raw.get("fitted_by"), f"{where}.fitted_by",
                                       required=False),
                       fitted_on=_text(raw.get("fitted_on"), f"{where}.fitted_on",
                                       required=False),
                       rules=rules)


def load_fitting(workspace: PathLike, pool_id: str) -> PoolFitting:
    """The pool's fitting from <workspace>/rules/fitted.yaml."""
    path = fitted_path(workspace)
    if not path.is_file():
        raise FactsError(
            f"no rule fitting: {path} is missing. It says, per pool and per rule, "
            "whether the rule is on, off or blind, and its alert levels.")
    return fitting_from_dict(_read_yaml(path), pool_id, source=str(path))


# --------------------------------------------------------------------------- #
# baselines/<pool>/rule-pack.yaml
# --------------------------------------------------------------------------- #


#: The keys a rule's entry in baselines/<pool>/rule-pack.yaml may hold.
BASELINE_KEYS = frozenset({"baseline", "baseline_by_label", "baseline_date",
                           "baseline_days", "baseline_hours"})
#: A baseline learned from fewer days than this is early (owner, 2026-12-09:
#: an early baseline is used at once, and keeps being redrafted until then).
EARLY_UNTIL_DAYS = 7


@dataclass(frozen=True)
class Baseline:
    rule_id: str
    baseline: Optional[Union[int, float]] = None
    baseline_by_label: Mapping[str, Any] = field(default_factory=dict)
    baseline_date: Optional[str] = None
    #: How many stored days the baseline is the median of. None: not said
    #: (a file from before this key, or written by hand).
    baseline_days: Optional[int] = None
    #: Set only when the baseline came from part of one day (a "so far"
    #: capture): how many hours of data it read.
    baseline_hours: Optional[Union[int, float]] = None

    @property
    def early(self) -> bool:
        """Learned from less than a week: under EARLY_UNTIL_DAYS days, or
        from part of a day. A baseline that does not say is not early."""
        if self.baseline_hours is not None:
            return True
        return self.baseline_days is not None and self.baseline_days < EARLY_UNTIL_DAYS

    def early_words(self) -> Optional[str]:
        """'from 3 day(s)' or 'from 5.5 hours of one day'; None when not early."""
        if not self.early:
            return None
        if self.baseline_hours is not None:
            return f"from {self.baseline_hours:g} hours of one day"
        return f"from {self.baseline_days} day(s)"

    def rule_fields(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.baseline is not None:
            out["baseline"] = self.baseline
        if self.baseline_by_label:
            out["baseline_by_label"] = dict(self.baseline_by_label)
        if self.baseline_date is not None:
            out["baseline_date"] = self.baseline_date
        if self.baseline_days is not None:
            out["baseline_days"] = self.baseline_days
        if self.baseline_hours is not None:
            out["baseline_hours"] = self.baseline_hours
        return out


@dataclass(frozen=True)
class PoolBaselines:
    pool_id: str
    source: str
    rules: Mapping[str, Baseline] = field(default_factory=dict)

    def rule(self, rule_id: str) -> Optional[Baseline]:
        """None: this pool has no baseline for the rule (shown as none, never 0)."""
        return self.rules.get(rule_id)

    def as_dict(self) -> dict[str, Any]:
        return {"pool_id": self.pool_id,
                "rules": {rid: b.rule_fields() for rid, b in self.rules.items()}}


def _days_count(value: Any, where: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise FactsError(f"{where} must be a whole number of days, 1 or more, got {value!r}")
    return value


def _hours(value: Any, where: str) -> Optional[Union[int, float]]:
    if value is None:
        return None
    n = _number(value, where)
    if not 0 < n <= 24:
        raise FactsError(f"{where} must be over 0 and at most 24 hours, got {value!r}")
    return n


def baselines_from_dict(doc: Any, pool_id: str, source: str = "baselines") -> PoolBaselines:
    if not isinstance(doc, Mapping):
        raise FactsError(f"{source} must be a mapping")
    if doc.get("schema") != BASELINES_SCHEMA:
        raise FactsError(f"{source}: schema must be {BASELINES_SCHEMA!r}, "
                         f"got {doc.get('schema')!r}")
    if doc.get("pool") != pool_id:
        raise FactsError(f"{source} is for pool {doc.get('pool')!r}, not {pool_id!r}. "
                         "Each pool's baselines are its own.")
    rules_raw = doc.get("rules")
    if rules_raw is None:
        rules_raw = {}
    if not isinstance(rules_raw, Mapping):
        raise FactsError(f"{source}: rules must be a mapping of rule ID to its baseline")
    rules: dict[str, Baseline] = {}
    for rid, body in rules_raw.items():
        where = f"{source}: rules.{rid}"
        if not isinstance(body, Mapping):
            raise FactsError(f"{where} must be a mapping")
        unknown = sorted(set(body) - BASELINE_KEYS)
        if unknown:
            raise FactsError(f"{where}: unknown key(s) {unknown}")
        value = body.get("baseline")
        by_label_raw = body.get("baseline_by_label") or {}
        if not isinstance(by_label_raw, Mapping):
            raise FactsError(f"{where}.baseline_by_label must be a mapping")
        by_label = {str(k): _number(v, f"{where}.baseline_by_label.{k}")
                    for k, v in by_label_raw.items()}
        rules[str(rid)] = Baseline(
            rule_id=str(rid),
            baseline=None if value is None else _number(value, f"{where}.baseline"),
            baseline_by_label=by_label,
            baseline_date=_text(body.get("baseline_date"), f"{where}.baseline_date",
                                required=False),
            baseline_days=_days_count(body.get("baseline_days"), f"{where}.baseline_days"),
            baseline_hours=_hours(body.get("baseline_hours"), f"{where}.baseline_hours"))
    return PoolBaselines(pool_id=pool_id, source=source, rules=rules)


def load_baselines(workspace: PathLike, pool_id: str,
                   name: str = RULE_PACK_BASELINES) -> PoolBaselines:
    """baselines/<pool>/<name>. A missing file is an error: it cannot say
    whether the pool has no baselines yet or they were lost. A pool with
    none yet has a file with `rules: {}`."""
    path = baselines_path(workspace, pool_id, name)
    if not path.is_file():
        raise FactsError(
            f"pool {pool_id!r} has no baselines file: {path} is missing. Write it with "
            f"`schema: {BASELINES_SCHEMA}`, `pool: {pool_id}` and `rules: {{}}` if the pool "
            "has no baselines yet.")
    return baselines_from_dict(_read_yaml(path), pool_id, source=str(path))


# --------------------------------------------------------------------------- #
# Pool facts in cluster.yaml
# --------------------------------------------------------------------------- #


def pool_model(cluster: Cluster, pool_id: str) -> Optional[str]:
    """The model the pool's servers serve, from cluster.yaml (`model`).
    None when it is not declared: never another pool's model."""
    return cluster.pool(pool_id).model


def expected_pods(cluster: Cluster, pool_id: str) -> Optional[Mapping[str, int]]:
    """The pool's expected pod count per role (cluster.yaml `expected_pods`),
    or None when not declared. A role that is not listed is not known (never 0)."""
    pods = cluster.pool(pool_id).expected_pods
    return dict(pods) if pods is not None else None


# --------------------------------------------------------------------------- #
# Fingerprint and copies
# --------------------------------------------------------------------------- #


def fingerprint_text(*parts: Any) -> str:
    """A stable JSON text of fact objects (as_dict), for a run's fingerprint."""
    return json.dumps([p.as_dict() if hasattr(p, "as_dict") else p for p in parts],
                      sort_keys=True, default=str)


def fact_files(workspace: PathLike, pool_ids: Optional[Iterable[str]] = None) -> list[Path]:
    """Every per-pool fact file that is there, sorted (rules/fitted.yaml,
    rules/approved/*.yaml, baselines/<pool>/*, cost-models/<pool>.yaml).
    `pool_ids` limits the per-pool ones."""
    ws = Path(workspace)
    wanted = None if pool_ids is None else set(pool_ids)
    out: list[Path] = []
    if fitted_path(ws).is_file():
        out.append(fitted_path(ws))
    out += approved_rule_files(ws)
    base = ws / BASELINES_DIR
    if base.is_dir():
        for p in sorted(base.glob("*/*.yaml")):
            if wanted is None or p.parent.name in wanted:
                out.append(p)
    cm = ws / COST_MODELS_DIR
    if cm.is_dir():
        for p in sorted(cm.glob("*.yaml")):
            if wanted is None or p.stem in wanted:
                out.append(p)
    return sorted(out)


def copy_facts(src: PathLike, dst: PathLike) -> list[Path]:
    """Copy every fact file from one workspace to another (a scratch copy),
    keeping the layout, each by temp file then rename. Returns the new paths."""
    src, dst = Path(src), Path(dst)
    out = []
    for path in fact_files(src):
        target = dst / path.relative_to(src)
        files.atomic_write_bytes(target, path.read_bytes())
        out.append(target)
    return out
