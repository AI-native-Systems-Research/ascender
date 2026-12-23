"""Onboard one pool: discover its metrics, fit every rule, review the
objective, and list the pools. Offline, from stored snapshots. A draft only.

    ascender rules onboard --pool P [--day D] [--window N]

Steps, in order:

1. Discover (discover.metric_census): for every metric the library's rules
   read, over the newest N stored days up to D: absent, zero, flat, live,
   present (counted, no raw data) or not checked.
2. Fit each rule from the library (fit_rule):
     a needed metric absent      -> off, unless the rule exists to report
                                    the absence (when_absent: report) -> on
     a needed metric stuck at 0  -> by when_zero: normal -> on, report -> on
                                    (a standing check), blind -> blind
     every needed metric live    -> on
     can't tell (present only, not checked) -> on, and listed under
                                    "needs a look"
     every level sized for pod roles the pool does not have
                                  -> off (expected_pods names no such role;
                                    with no expected_pods at all the count
                                    is unknown, not zero, and the missing
                                    levels stay a question for the owner)
     every question filtered on pod roles the pool does not have
                                  -> off, whatever its levels (its filter
                                    matches nothing; same expected_pods rule)
   Levels are the library's defaults, with formulas filled in from
   cluster.yaml (expected servers per role) and the GPU series counted.
3. Review the objective (objective.yaml, drafted in Phase 2): which rules
   read each goal's metric, how each rule counts by the pool's priorities,
   and rule levels that disagree with a goal's target.
4. List the namespaces, the pools the EPPs report and the server labels, and
   propose pools to watch (discover.pool_census).
5. Read which pods each prefix producer's index holds from the newest
   recorded EPP config in the window (producers.infer), into the draft fit
   as `pools.<pool>.prefix_producers`. The owner confirms it with the fit.

Output, in the workspace (each file by temp + rename; the same inputs give
the same bytes, so running twice changes nothing):

    rules/drafts/onboard-<pool>-<day>/fitted.yaml    the draft fit (fitted/1)
    rules/drafts/onboard-<pool>-<day>/onboard.json   everything found
    rules/drafts/onboard-<pool>-<day>/report.md      the same, in plain words

It never reads the pool's current rules/fitted.yaml to fit; it reads it only
afterwards, to show the difference. It never writes it. The owner approves a
draft with `ascender rules adopt --pool P --draft rules/drafts/onboard-P-DAY`
(it shows what would change and a short code; the owner's yes with that
code writes it), or with `approve` on a refit item in the inbox.

`onboard()` is the one call for other code, such as a metric-name change
signal (Phase 5) that re-runs discovery and fitting as an inbox draft.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender.rules import discover, library as lib_mod, producers
from detectors.core import facts, files, scope

SCHEMA = "onboard/1"
DRAFTS = Path("rules") / "drafts"


class OnboardError(RuntimeError):
    pass


@dataclass
class OnboardResult:
    pool_id: str
    day: str
    folder: Path
    fitted: Path
    report: Path
    data: Path
    #: rule ID -> {"field": (current, draft)}; empty when the draft and the
    #: current fit agree on state, levels and threshold source.
    diff: dict[str, Any] = field(default_factory=dict)
    needs_a_look: list[str] = field(default_factory=list)
    changed: bool = False                     # False: the same draft was already there


# --------------------------------------------------------------------------- #
# Fitting one rule
# --------------------------------------------------------------------------- #

_WORD = {"absent": "has no series for this pool", "zero": "is there but stuck at zero",
         "flat": "is there but never increases", "present": "is counted, but there is no raw "
         "data to tell live from stuck", "not_checked": "is not in the snapshot at all"}


def _days(m: Mapping[str, Any]) -> str:
    return f"{len(m.get('days') or {})} day(s) read"


#: An older name's census status that shows the older build reports it.
_THERE = ("live", "zero", "flat", "present")


def _unsized(rule: lib_mod.LibRule, levels: Mapping[str, Any]) -> bool:
    """True when the library names a threshold source for the rule but none of
    its alert levels resolved for this pool. A formula level whose pool fact
    is unknown is left out (no prefill role: no `expected.prefill`), and when
    that leaves no alert level, the source and its note would describe
    nothing. The rule pack refuses such an entry (it stops that rule:
    `bad_fit_entry`), so the entry names neither. The levels left out are listed
    under "needs a look"."""
    return bool(rule.default.threshold_source) and not facts.has_alert_levels(levels)


def _sized_roles(rule: lib_mod.LibRule) -> set[str]:
    """The pod roles the rule's levels are sized from: a formula level like
    `{of: expected.prefill, ...}` needs the pool's expected pod count for
    that role (cluster.yaml's `expected_pods`)."""
    roles: set[str] = set()
    for level in rule.default.levels.values():
        if not isinstance(level, Mapping):
            continue
        of = str(level.get("of") or "")
        if of.startswith("expected."):
            roles.add(of[len("expected."):])
    return roles


def fit_rule(rule: lib_mod.LibRule, census: Mapping[str, Any],
             pool_facts: Mapping[str, Optional[float]], *,
             expected_servers: Optional[int] = None,
             library: Optional[lib_mod.Library] = None,
             older_census: Optional[Mapping[str, Any]] = None,
             counted_servers: Optional[int] = None,
             expected_roles: Optional[set[str]] = None,
             query_roles: Optional[set[str]] = None) -> dict[str, Any]:
    """One rule's draft entry for a pool, plus `_look` (why a person should
    look) when onboarding could not tell.

    `expected_roles`: the pod roles cluster.yaml's `expected_pods` names for
    this pool, or None when it declares no `expected_pods` (then the counts
    are unknown, not zero). A rule whose alert levels are all sized from
    roles the pool does not have is fitted `off` (issue #14): it counts pods
    of a role that cannot be there, so it is not run and needs no look. With
    no `expected_pods` at all, the counts are the owner's question, and the
    rule is fitted as its metrics say.

    `query_roles`: the pod roles the rule's questions filter on
    (library.pack_rule_roles). When the pool has none of them, the filter
    matches nothing, so the rule is fitted `off` even when its levels are
    fixed numbers (issue #238).

    An older EPP build may report a metric under its older name only (the
    library's `older_name`). The rule pack's questions read the new name, so
    such a rule cannot read the pool: it is "blind", with the reason, never
    "off" (the metric is not missing) and never read as 0."""
    roles = _sized_roles(rule)
    if roles and expected_roles is not None and roles.isdisjoint(expected_roles):
        # Every level is sized for pod roles this pool does not have, and no
        # other alert level survives: the rule can count nothing here. Off,
        # with the reason; not the owner's question (issue #14).
        levels = lib_mod.resolve_levels(rule, pool_facts)[0]
        if not facts.has_alert_levels(levels):
            name = "/".join(sorted(roles))
            return {"state": "off",
                    "why": (f"Onboarding: this pool has no {name} role: cluster.yaml's "
                            f"expected_pods names {', '.join(sorted(expected_roles)) or 'no roles'}. "
                            f"The rule is sized for {name} pods; there are none, so it is "
                            "not run."),
                    "levels": levels}
    if query_roles and expected_roles is not None and query_roles.isdisjoint(expected_roles):
        # Every question filters on pod roles this pool does not have: they
        # match nothing, whatever the levels (issue #238).
        name = "/".join(sorted(query_roles))
        return {"state": "off",
                "why": (f"Onboarding: this pool has no {name} role: cluster.yaml's "
                        f"expected_pods names {', '.join(sorted(expected_roles)) or 'no roles'}. "
                        f"The rule reads only {name} pods; there are none, so it is not run."),
                "levels": lib_mod.resolve_levels(rule, pool_facts)[0]}
    mets = census["metrics"]
    st = {m: mets.get(m, {"status": "not_checked", "days": {}})["status"] for m in rule.needs}
    older: dict[str, tuple[str, Optional[str]]] = {}
    if library is not None and older_census:
        omets = older_census.get("metrics") or {}
        for m in rule.needs:
            lm = library.metrics.get(m)
            if lm is not None and lm.older_name and st[m] in ("absent", "not_checked") and \
                    (omets.get(lm.older_name) or {}).get("status") in _THERE:
                older[m] = (lm.older_name, lm.older_note)
    if older:
        names = "; ".join(f"{m} is reported only by its older name {o}"
                          + (f" ({note})" if note else "") for m, (o, note) in older.items())
        entry: dict[str, Any] = {
            "state": "blind",
            "why": (f"Onboarding: {names}: an older EPP build. The rule pack reads the new "
                    "name, so this rule cannot read the pool. It is not judged; reading the "
                    "older name needs a rule change."),
            "levels": lib_mod.resolve_levels(rule, pool_facts)[0]}
        if rule.default.threshold_source and not _unsized(rule, entry["levels"]):
            entry["threshold_source"] = rule.default.threshold_source
        entry["_look"] = [f"older EPP build: {', '.join(o for o, _n in older.values())} "
                          f"instead of {', '.join(older)}"]
        return entry
    absent = [m for m in rule.needs if st[m] == "absent"]
    stuck = [m for m in rule.needs if st[m] in ("zero", "flat") and m not in rule.zero_ok]
    unsure = [m for m in rule.needs if st[m] in ("present", "not_checked")]
    look: list[str] = []
    if absent and rule.when_absent == "off":
        state = "off"
        why = "; ".join(f"{m} {_WORD['absent']} on any of the {_days(mets.get(m, {}))}"
                        for m in absent) + ". The rule is not run."
    elif absent:
        state = "on"
        why = ("A standing check. " + "; ".join(f"{m} {_WORD['absent']}" for m in absent)
               + ". The rule exists to say so every day; it never reads 0.")
    elif stuck and rule.when_zero == "blind":
        state = "blind"
        why = ("; ".join(f"{m} {_WORD[st[m]]} on every day read" for m in stuck)
               + ", so the rule's number would mean nothing. It is not judged.")
    elif stuck and rule.when_zero == "report":
        state = "on"
        why = ("A standing check. " + "; ".join(f"{m} {_WORD[st[m]]}" for m in stuck)
               + ". The rule exists to say so every day.")
    elif stuck:
        state = "on"
        why = ("; ".join(f"{m} {_WORD[st[m]]} on every day read" for m in stuck)
               + ". Zero is the healthy value for this rule, so it stays on.")
    else:
        state = "on"
        if rule.needs:
            moving = [mets[m].get("live_days", 0) for m in rule.needs if st[m] == "live"]
            live = min(moving) if moving else 0
            lead = ("Every metric it needs is live" if all(st[m] == "live" for m in rule.needs)
                    else "Its other metrics are live")
            why = (f"{lead} on the pool ({live} of "
                   f"{len(census.get('days') or [])} days read).") if not unsure else \
                ("; ".join(f"{m} {_WORD[st[m]]}" for m in unsure)
                 + ". Kept on, but onboarding could not check it.")
        else:
            why = "It reads no metric."
        if unsure:
            look.append(f"could not tell whether {', '.join(unsure)} is live")
    ctx_missing = [m for m in rule.context
                   if mets.get(m, {}).get("status") in ("absent", "not_checked")]
    if ctx_missing:
        why += f" Cross-check(s) missing: {', '.join(ctx_missing)}."
    zero_ok = [m for m in rule.zero_ok if st.get(m) in ("zero", "flat")]
    if zero_ok and state == "on":
        why += f" {', '.join(zero_ok)} is at zero, which is fine for this rule."
    entry: dict[str, Any] = {"state": state, "why": "Onboarding: " + why}
    levels, problems = lib_mod.resolve_levels(rule, pool_facts)
    unsized = _unsized(rule, levels)
    if rule.default.threshold_source and not unsized:
        entry["threshold_source"] = rule.default.threshold_source
    note = rule.default.note
    size = rule.default.sized_for.get("expected_servers")
    if size and expected_servers is not None and int(size) != int(expected_servers):
        extra = (f"These levels were set for a pool of {size} servers; this pool expects "
                 f"{expected_servers}. Kept as they are (decision C7); scale them by hand.")
        note = f"{note} {extra}" if note else extra
        look.append(f"levels sized for {size} servers, pool expects {expected_servers}")
    elif size and expected_servers is None:
        # C7: a small pool must not stay silent wrongly. Say the levels were
        # sized for another fleet, with the servers counted, never a guess.
        seen = (f"; {counted_servers} server(s) counted" if counted_servers is not None
                else "")
        extra = (f"These levels were set for a pool of {size} servers; cluster.yaml declares "
                 f"no server count for this pool{seen}. Kept as they are (decision C7); a "
                 "level sized for a bigger fleet may never trip here, so scale it by hand.")
        note = f"{note} {extra}" if note else extra
        look.append(f"levels sized for {size} servers, pool's server count not declared"
                    + (f" ({counted_servers} counted)" if counted_servers is not None else ""))
    if note and not unsized:
        entry["threshold_note"] = note
    if problems:
        look += problems
    entry["levels"] = levels
    if look:
        entry["_look"] = look
    return entry


# --------------------------------------------------------------------------- #
# The objective
# --------------------------------------------------------------------------- #

_KIND_WORDS = (("reliability", ("error", "fail", "reject")),
               ("latency", ("latency", "ttft", "tpot", "time_to_first", "per_output_token",
                            "e2e")),
               ("cost", ("headroom", "waste", "idle", "cost")),
               ("throughput", ("throughput", "tokens_total", "tok/s")))


def goal_kind(goal: Mapping[str, Any]) -> Optional[str]:
    text = f"{goal.get('metric', '')} {goal.get('id', '')}".lower()
    for kind, words in _KIND_WORDS:
        if any(w in text for w in words):
            return kind
    return None


def _base(name: str) -> str:
    """A metric's family name: `vllm:x_seconds_bucket` and `vllm_x_seconds`
    are the same histogram."""
    n = name.replace(":", "_")
    return re.sub(r"_(bucket|count|sum)$", "", n)


def _goal_metrics(goal: Mapping[str, Any]) -> set[str]:
    words = re.findall(r"[a-zA-Z_:][a-zA-Z0-9_:]*", str(goal.get("metric") or ""))
    return {_base(w) for w in words}


def review_objective(workspace: Path, pool_id: str, lib: lib_mod.Library,
                     fit: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Which rules serve each goal, how each rule counts, and what disagrees."""
    p = Path(workspace) / "objective.yaml"
    if not p.is_file():
        return {"status": "missing", "notes": ["objective.yaml is missing; draft it first "
                                               "(ascender objective draft)"]}
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    pool = (doc.get("pools") or {}).get(pool_id)
    if not pool:
        return {"status": str(doc.get("status")),
                "notes": [f"objective.yaml has no goals for pool {pool_id}"]}
    priorities = [str(x) for x in pool.get("priorities") or []]
    rank = {k: i + 1 for i, k in enumerate(priorities)}
    goals_out = []
    for g in pool.get("goals") or []:
        kind = goal_kind(g)
        mine = _goal_metrics(g)
        # A rule reads the goal's metric when it needs the same histogram or
        # counter (any of its _bucket, _count, _sum series). A rule that only
        # shows it as context does not judge it, so it is listed apart.
        reads = sorted(rid for rid, r in lib.rules.items()
                       if any(_base(m) in mine for m in r.needs))
        context = sorted(rid for rid, r in lib.rules.items() if rid not in reads
                         and any(_base(m) in mine for m in r.context))
        serves = sorted(rid for rid, r in lib.rules.items() if kind and kind in r.serves)
        goals_out.append({"id": g.get("id"), "priority": g.get("priority"), "kind": kind,
                          "target": g.get("target"), "rules_reading_its_metric": reads,
                          "rules_with_it_as_context": context,
                          "rules_on": [r for r in reads if fit.get(r, {}).get("state") == "on"],
                          "rules_serving_its_kind": len(serves)})
    weights = {}
    for rid, r in lib.rules.items():
        ranks = [rank[k] for k in r.serves if k in rank]
        weights[rid] = {"serves": list(r.serves),
                        "counts_as": (min(ranks) if ranks else None),
                        "why": (f"serves {priorities[min(ranks) - 1]}, priority {min(ranks)}"
                                if ranks else "serves only telemetry: it says whether the "
                                "other numbers can be trusted")}
    notes = []
    if str(doc.get("status")) != "confirmed":
        notes.append(f"objective.yaml is {doc.get('status')!r}, not confirmed. This review uses "
                     "the draft; confirm the goals first.")
    notes += _level_vs_goal(pool.get("goals") or [], fit)
    for g in goals_out:
        if not g["rules_reading_its_metric"]:
            notes.append(f"goal {g['id']}: no rule reads its metric; only the goal check "
                         "(and, for a headroom figure, the headroom tool) watches it"
                         + (f" (shown as context by {', '.join(g['rules_with_it_as_context'])})"
                            if g["rules_with_it_as_context"] else ""))
    return {"status": str(doc.get("status")), "priorities": priorities, "goals": goals_out,
            "rule_weights": weights, "notes": notes}


_TARGET = re.compile(r"^\s*([<>]=?)\s*([0-9.]+)\s*(%|s|ms)?\s*$")


def _level_vs_goal(goals: Sequence[Mapping[str, Any]], fit: Mapping[str, Mapping[str, Any]]
                   ) -> list[str]:
    """Rules that measure exactly a goal's number, with a level that is looser."""
    out = []
    for g in goals:
        m = _TARGET.match(str(g.get("target") or ""))
        metric = str(g.get("metric") or "")
        if not m or "llm_d_epp_request_error_total" not in metric:
            continue
        target = float(m.group(2)) / (100.0 if m.group(3) == "%" else 1.0)
        entry = fit.get("request-error-rate-fallback") or {}
        warn = (entry.get("levels") or {}).get("warn_above")
        if warn is not None and float(warn) > target:
            out.append(f"goal {g.get('id')} wants an error rate {g.get('target')}"
                       f", but request-error-rate-fallback warns only above {float(warn):g} "
                       f"({float(warn) * 100:g}%). The owner may want its warn level at "
                       f"{target:g}.")
    return out


# --------------------------------------------------------------------------- #
# The difference from the current fit
# --------------------------------------------------------------------------- #


def _norm_levels(levels: Mapping[str, Any]) -> dict[str, Any]:
    return {k: (v if isinstance(v, bool) else float(v)) for k, v in (levels or {}).items()}


def _state(value: Any) -> Any:
    # YAML 1.1 reads a bare on / off as true / false (facts._state does too).
    return "on" if value is True else "off" if value is False else value


def diff_fit(current: Optional[Mapping[str, Any]], draft: Mapping[str, Mapping[str, Any]]
             ) -> dict[str, Any]:
    """rule ID -> {field: [current, draft]} for state, levels and
    threshold_source. `why` and notes are words, not compared."""
    cur = current or {}
    out: dict[str, Any] = {}
    for rid in sorted(set(cur) | set(draft)):
        a, b = cur.get(rid), draft.get(rid)
        if a is None or b is None:
            out[rid] = {"only_in": "draft" if a is None else "current fit"}
            continue
        d = {}
        if _state(a.get("state")) != _state(b.get("state")):
            d["state"] = [a.get("state"), b.get("state")]
        if _norm_levels(a.get("levels") or {}) != _norm_levels(b.get("levels") or {}):
            d["levels"] = [a.get("levels"), b.get("levels")]
        if a.get("threshold_source") != b.get("threshold_source"):
            d["threshold_source"] = [a.get("threshold_source"), b.get("threshold_source")]
        if d:
            out[rid] = d
    return out


# --------------------------------------------------------------------------- #
# The whole flow
# --------------------------------------------------------------------------- #


def _yaml(doc: Any) -> str:
    class _D(yaml.SafeDumper):
        pass

    def _str(dumper, data):
        style = ">" if len(data) > 88 else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)
    _D.add_representer(str, _str)
    return yaml.dump(doc, Dumper=_D, sort_keys=False, width=88, allow_unicode=True)


def draft_folder(workspace: Path, pool_id: str, day: str) -> Path:
    return Path(workspace) / DRAFTS / f"onboard-{pool_id}-{day}"


#: The tag of a draft fitted from a "so far" capture (ascender record so-far):
#: its folder is onboard-<pool>-<day>-so-far and its fitted_on <day>-so-far,
#: so it never meets a draft of the same day made once the day is stored.
SO_FAR_TAG = "-so-far"


def onboard(workspace: Path, pool_id: str, *, day: Optional[str] = None,
            window: int = discover.DEFAULT_WINDOW, cluster: Optional[scope.Cluster] = None,
            library: Optional[lib_mod.Library] = None,
            workers: Optional[int] = None, so_far: bool = False) -> OnboardResult:
    """Run onboarding for one pool and write the draft. Returns where it went
    and how it differs from the current fit.

    `so_far`: fit from the newest "so far" capture (today's data up to now;
    owner, 2026-12-09) instead of the stored days. `workspace` is still the
    workspace: the capture is read from its scratch workspace, and the draft
    is written to the workspace's rules/drafts/ as usual."""
    capture = None
    real = Path(workspace).resolve()
    if so_far:
        from ascender.recorder import so_far as sf
        try:
            workspace, capture = sf.need(workspace)
        except sf.SoFarError as exc:
            raise OnboardError(str(exc)) from None
        day = capture["day"]
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise OnboardError(f"pool {pool_id!r} is not in cluster.yaml (pools: "
                           f"{', '.join(cluster.pool_ids())}). Declare it first; see "
                           "`ascender rules pools` for the pools the EPPs report")
    lib = library or lib_mod.load()
    pack = lib_mod.pack_rule_ids()
    pack_roles = lib_mod.pack_rule_roles()
    if set(pack) != set(lib.rules):
        raise OnboardError(
            "the rule library and the rule pack list different rules: only in the pack "
            f"{sorted(set(pack) - set(lib.rules))}, only in the library "
            f"{sorted(set(lib.rules) - set(pack))}. Fix rules/generic/library.yaml "
            "(`ascender rules library` shows every difference)")
    pool = cluster.pool(pool_id)
    # Only the days whose raw data covers the pool's namespace: a pool
    # declared later has none on the days before (decision Q25), and those
    # days say nothing about it.
    days = discover.pool_days(ws, pool.namespace, upto=day)
    if not days:
        raise OnboardError(
            f"no stored day of raw data covers pool {pool_id}'s namespace {pool.namespace}"
            f"{f' up to {day}' if day else ''} yet. It is recorded from the first daily run "
            "after it was declared; onboard it once those days are stored")
    day = day or days[-1]
    if day not in days:
        raise OnboardError(f"{day} has no stored raw data for namespace {pool.namespace} "
                           f"(snapshots/{day}/series and its series count)")
    days = days[-window:]
    names = sorted({m for r in lib.rules.values() for m in r.needs + r.context})
    census = discover.metric_census(ws, cluster, pool_id, days=days, names=names, library=lib,
                                    workers=workers)
    # The older name of each (an older EPP build may report only that). Kept
    # apart from the census, and in the output only when one is there, so a
    # pool on a current build gets the same draft as before.
    olds = sorted({lib.metrics[m].older_name for m in names if lib.metrics[m].older_name})
    older_census = discover.metric_census(ws, cluster, pool_id, days=days, names=olds,
                                          library=lib, workers=workers)
    older_there = {n: m for n, m in older_census["metrics"].items() if m["status"] in _THERE}
    gpu = census["metrics"].get("DCGM_FI_DEV_GPU_UTIL", {})
    counts, _asked = discover.counted_names(ws / "snapshots" / day, pool.namespace)
    # The day's count is per namespace; a pool that shares its namespace uses
    # its own series from the raw data instead.
    gpu_series = (gpu.get("series") if cluster.shares_namespace(pool_id) else
                  (counts or {}).get("DCGM_FI_DEV_GPU_UTIL") or gpu.get("series"))
    pf = lib_mod.pool_facts(expected_servers=pool.expected_servers,
                            expected_pods=pool.expected_pods, gpu_series=gpu_series)
    fit: dict[str, dict[str, Any]] = {}
    look: list[str] = []
    counted = discover.servers_counted(ws / "snapshots" / day, pool) \
        if pool.expected_servers is None else None
    for rid in pack:
        entry = fit_rule(lib.rules[rid], census, pf, expected_servers=pool.expected_servers,
                         library=lib, older_census=older_census if older_there else None,
                         counted_servers=counted,
                         expected_roles=(None if pool.expected_pods is None
                                         else set(pool.expected_pods)),
                         query_roles=pack_roles.get(rid))
        for item in entry.pop("_look", []):
            look.append(f"{rid}: {item}")
        fit[rid] = entry
    objective = review_objective(ws, pool_id, lib, fit)
    pools = discover.pool_census(ws, cluster, day)
    current = None
    cur_err = None
    try:
        cur_doc = yaml.safe_load(facts.fitted_path(ws).read_text(encoding="utf-8"))
        facts.fitting_from_dict(cur_doc, pool_id, str(facts.fitted_path(ws)))
        current = cur_doc["pools"][pool_id]["rules"]
    except (OSError, facts.FactsError, KeyError, TypeError) as exc:
        cur_err = f"no current fit to compare with: {exc}"
    diff = diff_fit(current, fit)
    prod = producers.infer_newest(ws, cluster, pool_id, days)
    look += prod.get("needs_a_look") or []
    cur_prod = ((cur_doc.get("pools") or {}).get(pool_id) or {}).get("prefix_producers") \
        if current is not None else None
    cur_roles = (cur_prod or {}).get("index_role") if isinstance(cur_prod, Mapping) else None
    new_roles = (prod.get("block") or {}).get("index_role")
    if current is not None and (cur_roles or None) != (new_roles or None):
        diff["prefix_producers"] = {"index_role": [cur_roles, new_roles]}

    label = day + (SO_FAR_TAG if capture else "")
    entry: dict[str, Any] = {
        "fitted_by": "ascender rules onboard (a draft; the owner approves it)",
        "fitted_on": label}
    if prod.get("block"):
        entry["prefix_producers"] = prod["block"]
    entry["rules"] = fit
    fitted_doc = {"schema": facts.FITTED_SCHEMA, "pools": {pool_id: entry}}
    src = (f"today's data so far ({_so_far_words(capture, pool_id)})" if capture
           else f"{days[0]}..{days[-1]}")
    text = (f"# DRAFT rules/fitted.yaml entry for pool {pool_id}, from onboarding over "
            f"{src}.\n# Not in use. To approve, run `ascender rules adopt "
            f"--pool {pool_id} --draft {(DRAFTS / f'onboard-{pool_id}-{label}').as_posix()}`\n"
            "# and say yes with the short code it gives.\n" + _yaml(fitted_doc))
    # The draft must load the way the detectors load a fit.
    facts.fitting_from_dict(yaml.safe_load(text), pool_id, "draft")
    data = {"schema": SCHEMA, "pool_id": pool_id, "cluster_id": cluster.cluster_id,
            "day": day, "days": days, "facts": pf, "census": census, "fit": fit,
            "needs_a_look": look, "objective": objective, "pools": pools,
            "prefix_producers": {k: prod.get(k) for k in ("day", "index_role", "how", "from")},
            "diff_from_current_fit": diff, "current_fit": cur_err or "rules/fitted.yaml"}
    if capture:
        data["so_far"] = {"moment": capture["moment"],
                          "hours": (capture.get("hours") or {}).get(pool_id),
                          "label": label}
    if older_there:             # an older EPP build: what it reports under older names
        data["older_names"] = {n: {k: m[k] for k in ("status", "series", "live_days")}
                               for n, m in sorted(older_there.items())}
    from ascender import pool_state
    st = pool_state.pool_state(ws, pool_id)
    if not st.watched:          # only a pool still onboarding: a watched pool's draft as before
        data["pool_state"] = st.as_dict()
    # A so-far draft goes straight to the workspace's rules/drafts/, never
    # through the scratch workspace's rules/ link, so the path printed is the
    # path written (issue #4).
    folder = draft_folder(real if capture else ws, pool_id, label)
    fpath, dpath, rpath = folder / "fitted.yaml", folder / "onboard.json", folder / "report.md"
    data_text = json.dumps(data, indent=1, sort_keys=True, default=str) + "\n"
    report = render_report(data, lib)
    before = [p.read_bytes() if p.is_file() else None for p in (fpath, dpath, rpath)]
    files.atomic_write_text(fpath, text)
    files.atomic_write_text(dpath, data_text)
    files.atomic_write_text(rpath, report)
    after = [p.read_bytes() for p in (fpath, dpath, rpath)]
    return OnboardResult(pool_id=pool_id, day=day, folder=folder, fitted=fpath, report=rpath,
                         data=dpath, diff=diff, needs_a_look=look, changed=before != after)


#: The other name a change signal calls it by.
refit = onboard


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #


def _lv(levels: Mapping[str, Any]) -> str:
    return ", ".join(f"{k} {v}" for k, v in levels.items()) if levels else "none"


def _so_far_words(capture: Mapping[str, Any], pool_id: str) -> str:
    h = (capture.get("hours") or {}).get(pool_id)
    return (f"{h:g} hours up to {capture['moment']}" if h is not None
            else f"up to {capture['moment']}")


def _adopt_cmd(data: Mapping[str, Any]) -> str:
    label = (data.get("so_far") or {}).get("label") or data["day"]
    folder = (DRAFTS / f"onboard-{data['pool_id']}-{label}").as_posix()
    return f"ascender rules adopt --pool {data['pool_id']} --draft {folder}"


def render_report(data: Mapping[str, Any], lib: lib_mod.Library) -> str:
    pid, days = data["pool_id"], data["days"]
    mets = data["census"]["metrics"]
    by = {s: sorted(n for n, m in mets.items() if m["status"] == s) for s in discover.STATUSES}
    sf = data.get("so_far")
    if sf:
        span = (f"{sf['hours']:g} hours up to {sf['moment']}" if sf.get("hours") is not None
                else f"up to {sf['moment']}")
        src = [f"From today's data so far ({span}), not from a stored day. A few hours can "
               "call a metric stuck at zero or never increasing only because no traffic has "
               "reached it yet: check those below. Once a full day is stored, Ascender offers "
               "a refit in the inbox. This is a draft: nothing is in use until you accept it."]
    else:
        src = [f"From stored snapshots {days[0]} to {days[-1]} ({len(days)} days). Nothing was "
               "read from the cluster. This is a draft: nothing is in use until you accept it."]
    lines = [f"# Onboarding draft: pool {pid}", "", *src,
             "", "## Metrics", "",
             f"- Live: {len(by['live'])} of {len(mets)}.",
             f"- Stuck at zero: {', '.join(by['zero']) or 'none'}.",
             f"- Never increase: {', '.join(by['flat']) or 'none'}.",
             f"- Missing for this pool: {', '.join(by['absent']) or 'none'}.",
             f"- Counted, not checked for life: {', '.join(by['present']) or 'none'}.",
             f"- Not in the snapshot: {', '.join(by['not_checked']) or 'none'}.", ""]
    nosrc = sorted(n for n in mets if n in lib.metrics and not lib.metrics[n].source)
    if nosrc:
        lines += [f"Not found in the source checked (rules/generic/library.yaml): "
                  f"{', '.join(nosrc)}.", ""]
    st = data.get("pool_state")
    if st:
        lines += ["## For you to approve", "",
                  f"Pool {pid} is onboarding: it is recorded, but no detector runs for it and "
                  "nothing it shows starts a finding. It is watched once all three are there:", "",
                  f"1. Its fit: if you agree with the table below, run `{_adopt_cmd(data)}`. "
                  "It shows what would change and a short code. Your yes with that code puts "
                  f"`pools.{pid}` from fitted.yaml (this folder) into rules/fitted.yaml.",
                  f"2. Its baselines: baselines/{pid}/rule-pack.yaml. A new pool has none yet: "
                  "`ascender bootstrap baselines` shows the file that says so, and writes it "
                  "on your yes with its short code. From the first stored day, `ascender "
                  f"rules baselines --pool {pid}` drafts real ones and `ascender rules "
                  f"baselines-adopt --pool {pid}` puts them in use on your yes (baselines are "
                  "yours, decision Q11; you may let the standing rule update early ones). Under "
                  "7 days they are early and are redrafted each day.",
                  f"3. Its cost model: cost-models/{pid}.yaml. `ascender rules cost-draft "
                  f"--pool {pid}` drafts it here as cost-model.yaml, with what can be worked "
                  f"out and what you supply. `ascender bootstrap cost --pool {pid}` writes it "
                  "with the values you give, on your yes with its short code.",
                  "", "Missing now: " + ", ".join(st["missing"]) + ".", ""]
    lines += ["## Fit", "", "| rule | state | levels | why |", "| --- | --- | --- | --- |"]
    for rid, e in data["fit"].items():
        lines.append(f"| {rid} | {e['state']} | {_lv(e.get('levels') or {})} | "
                     f"{e['why'].removeprefix('Onboarding: ')} |")
    lines += ["", "## Against the current fit (rules/fitted.yaml)", ""]
    diff = data["diff_from_current_fit"]
    if data["current_fit"] != "rules/fitted.yaml":
        lines.append(f"- {data['current_fit']}")
    elif not diff:
        lines.append("- Same state, levels and threshold source for every rule.")
    for rid, d in diff.items():
        lines.append(f"- {rid}: " + "; ".join(
            f"{k} {v[0]} -> {v[1]}" if isinstance(v, list) else f"{k} {v}" for k, v in d.items()))
    obj = data["objective"]
    lines += ["", "## Objective review", ""]
    for n in obj.get("notes") or []:
        lines.append(f"- {n}")
    for g in obj.get("goals") or []:
        lines.append(f"- goal {g['id']} ({g['kind'] or 'kind not known'}, priority "
                     f"{g['priority']}): rules that read its metric: "
                     f"{', '.join(g['rules_reading_its_metric']) or 'none'}"
                     + (f"; as context only: {', '.join(g['rules_with_it_as_context'])}"
                        if g.get("rules_with_it_as_context") else "") + ".")
    if obj.get("priorities"):
        lines.append(f"- Each rule counts as the highest priority it serves "
                     f"({' > '.join(obj['priorities'])}); telemetry rules say whether the "
                     "rest can be trusted. See onboard.json, objective.rule_weights.")
    lines += ["", "## Pools", ""]
    pools = data["pools"]
    lines.append(f"Namespaces with llm-d data on {pools['day']}: "
                 f"{', '.join(pools['namespaces']) or 'none'}.")
    lines.append("")
    for p in pools["pools"]:
        share = p["share_of_all_traffic"]
        lines.append(
            f"- {p['namespace']} / {p['inference_pool']}: "
            f"{'declared as ' + p['declared_as'] if p['declared_as'] else 'not declared'}; "
            f"active EPP {p['active_epp'] or 'not named'}; "
            f"{'%.1f%%' % (share * 100) if share is not None else 'unknown share'} of all "
            f"traffic; {p['servers'] if p['servers'] is not None else 'unknown'} servers; "
            f"server label {p['server_label'] or 'none'} ({p['server_label_how']}).")
    for e in pools["epps_with_no_pool"]:
        lines.append(f"- {e['namespace']} / EPP {e['epp'] or '(no name)'}: {e['why']}.")
    for pr in pools.get("problems") or []:
        lines.append(f"- Could not read: {pr}.")
    pp = data.get("prefix_producers") or {}
    lines += ["", "## Prefix producers", ""]
    if pp.get("index_role"):
        lines.append(f"Which pods each prefix producer's index holds, from {pp['from']}. A "
                     "producer's reason=\"filtered\" is read only on picks of the role its "
                     "index holds; \"all\" is read for no role.")
        lines.append("")
        lines += [f"- {n}: {r} ({(pp.get('how') or {}).get(n, '')})."
                  for n, r in pp["index_role"].items()]
    else:
        lines.append("- Not known (see below). The rules that need it ask nothing.")
    lines += ["", "## Needs a look", ""]
    lines += [f"- {x}" for x in data["needs_a_look"]] or ["- Nothing."]
    lines += ["", "## To approve", "",
              f"1. The fit: run `{_adopt_cmd(data)}`, then say yes with the short code it "
              f"gives. That puts `pools.{pid}` from this folder's fitted.yaml into "
              "rules/fitted.yaml (or say which rules to keep as they are).",
              "2. The pools to watch: each undeclared pool above needs your go before it is "
              "watched (it widens the daily reads, A6).",
              "3. The objective, if it is still a draft.",
              f"4. The prefix producers: check each producer's role above; it comes with "
              f"`pools.{pid}` (prefix_producers).", ""]
    return "\n".join(lines)
