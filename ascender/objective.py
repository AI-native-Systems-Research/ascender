"""objective.yaml: each pool's goals, from a short interview (plan Phase 2).

    ascender objective questions        print the interview, per declared pool
    ascender objective draft --answers F  write objective.yaml from the answers, as a draft
    ascender objective check            check objective.yaml against cluster.yaml
    ascender objective confirm          the goals and their short code, for the owner's yes
    ascender objective confirm --digest CODE --who NAME --quote "..."   (the owner's yes)
    ascender objective change draft|approve|reject|list|show
                                        change confirmed goals (ascender/objective_change.py)

Any agent can run the interview: print the questions, ask the owner, write
the answers to a file, then run `draft`. `questions` also prints a starter
goal set for each pool (`STARTER_GOALS`), for an owner who asks for one;
each is a starting point the owner accepts, edits or drops. `draft` fills
in what the owner may leave out: the priorities they did not name go after
the ones they did, in `PRIORITIES` order, and `changes_allowed` is
`[config, code]` unless they say otherwise (it is not asked). The file is
written as `status: draft`. Only the owner's yes makes it `confirmed`: `confirm`
without --digest reads the goals back and gives a short code (the first 12
characters of the file's sha256); with the code, the owner's name and their
words (they need not hold the code, issue #418), it sets `status: confirmed` and writes an
`objective-confirmed` event. It runs only when `check` passes, is refused
unattended, changes only the status line (comments stay), and does nothing
the second time. `draft` refuses to overwrite a confirmed file: a confirmed
file is changed with `ascender objective change`, or by hand.

The file (one goal set per declared pool, C1 and C3):

    status: draft | confirmed
    drafted_at: 2026-11-21T10:00:00Z
    source: interview
    pools:
      <pool id>:
        priorities: [latency, reliability, cost, throughput]   # most important first, all four
        goals:
          - {id: ..., what: ..., metric: ..., target: ">= 0.95", priority: 1}
        constraints: ["text", ...]
        changes_allowed: [config, code]  # any of: config, code; [] means none
        notes: "..."
        slo: {window: 1h, budget_days: 7}   # optional: the pool's SLO defaults
        waste:                           # optional: is waste a goal here (#491)
          state: "on"                    # "on" or "off"; no key: nobody decided yet
          by: Avery                      # who decided; needed for "off"
          at: "2026-12-22"               # the day; needed for "off"
          servers: may-change            # the default; or: fixed
          keep_spare: 0                  # the default; or per role: {prefill: 1}

Each goal may also set its own `window`, `budget_days`, `min_requests` and,
for a goal on EPP metrics, `tiers` (priority value -> target), and for a goal
on an EPP histogram, `side: prefill` (read the prefill-side EPPs). See
`ascender/slo.py`.

`waste` is not a goal in `goals:`: it has no metric and no target. YAML
reads a bare `on` as true, so `on`, `"on"` and `true` all mean on, and
`off`, `"off"` and `false` all mean off; Ascender writes the state in
quotes (`waste_key`). A key that leaves out `servers` or `keep_spare`
means its default, and Ascender writes both whenever it writes the key.
The goal ID `waste` is kept for it: no goal in `goals:` may take it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from detectors.core import files, scope, timing

FILE = "objective.yaml"
STATUSES = ("draft", "confirmed")
CONFIRMED = "objective-confirmed"     # the event kind
CODE_LEN = 12
#: Every top-level `status:` line, and the one `confirm` changes.
_STATUS_KEY = re.compile(r"^status[ \t]*:", re.M)
_STATUS_DRAFT = re.compile(r"^(status[ \t]*:[ \t]*)(['\"]?)draft\2([ \t]*(?:#.*)?)$", re.M)
#: The four priorities, in the order `draft` puts the ones not named.
PRIORITIES = ("latency", "throughput", "cost", "reliability")
CHANGES = ("config", "code")
#: What a finding may propose when the owner says nothing else (not asked).
DEFAULT_CHANGES = ("config", "code")
TARGET = re.compile(r"^\s*(<=|>=|<|>|==)\s*-?\d+(\.\d+)?\s*(s|ms|%)?\s*$")
GOAL_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_DAY = re.compile(r"^\d{4}-\d\d-\d\d$")
#: The waste goal's ID (#491): kept for it, so no goal in `goals:` takes it.
WASTE = "waste"
WASTE_ON, WASTE_OFF = "on", "off"
#: How each state may be written. YAML reads a bare on/off as true/false.
_WASTE_STATES = {WASTE_ON: (WASTE_ON, True), WASTE_OFF: (WASTE_OFF, False)}
#: `servers`: may the number of servers change. The first is the default.
WASTE_SERVERS = ("may-change", "fixed")
WASTE_DEFAULTS = {"servers": WASTE_SERVERS[0], "keep_spare": 0}
_WASTE_KEYS = ("state", "by", "at", "servers", "keep_spare")


class ObjectiveError(ValueError):
    pass


#: The interview. Short on purpose. `key` is where the answer goes.
QUESTIONS = (
    ("priorities", "For this pool, which of these matter most: latency, throughput, cost, "
                   "reliability? Name only the ones that matter to you, most important "
                   "first. The rest go after them in this order: "
                   + ", ".join(PRIORITIES) + "."),
    ("goals", "What latency goal does this pool have? For example: 95% of requests finish "
              "end to end in under 10 s; time to first token p95 under 2 s; time per output "
              "token p95 under 50 ms. Give a number for each one that matters."),
    ("goals", "What error goal? For example: under 0.5% of requests fail."),
    ("goals", "Any throughput or cost goal? Ascender can't check a GPU use figure or a "
              "cost in money. For cost, it can list the waste it finds on this pool, with "
              "no target number."),
    ("constraints", "What must not change? For example: the model, the GPU count, the "
                    "number of servers, a freeze window."),
    ("notes", "Interactive and batch traffic share this pool and get one goal set for now "
              "(C3). Anything to add?"),
)


#: How the interview offers the waste goal (#491). Not a question of its
#: own: it is asked only when cost matters to the owner.
WASTE_INTERVIEW = [
    "Waste: suggest it for a pool when the owner ranks cost first or second, or names GPU "
    "spend. Waste is a goal with no number, always the lowest: Ascender lists the waste it "
    "finds, and the owner may set a limit later. With their yes, write "
    'waste: {state: "on"} for the pool, and ask two things: may the number of servers '
    "change (servers: may-change, the default, or fixed), and do they keep spare servers "
    "for a role (keep_spare: 0, the default, or per role, such as {prefill: 1})? "
    'If they say no, write waste: {state: "off", by: <their name>, at: <the day>}. '
    "Not suggested: leave the key out.",
    "",
]


#: A starter goal set, built from the questions' own examples, for an owner
#: who asks what to set. Each is a starting point; the owner accepts, edits
#: or drops each one. Goals on EPP metrics are judged per priority band
#: (tier); the vLLM one is for the whole pool.
STARTER_GOALS: tuple[dict[str, Any], ...] = (
    {"id": "ttft-p95", "what": "time to first token p95 under 2 s, per priority band",
     "metric": "llm_d_epp_request_ttft_seconds p95", "target": "< 2 s", "priority": 1},
    {"id": "tpot-p95", "what": "time per output token p95 under 50 ms, whole pool",
     "metric": "vllm:request_time_per_output_token_seconds (role decode) p95",
     "target": "< 50 ms", "priority": 2},
    {"id": "errors", "what": "under 0.5% of requests fail, per priority band",
     "metric": "llm_d_epp_request_error_total / llm_d_epp_request_total",
     "target": "< 0.5 %", "priority": 3},
)
#: The EPP's time to first token, which the starter TTFT goal reads.
EPP_TTFT = "llm_d_epp_request_ttft_seconds"
#: The starter TTFT goal on vLLM's own histogram, when the router does not
#: send EPP_TTFT. It can't be split by band.
VLLM_TTFT_GOAL: dict[str, Any] = {
    "id": "ttft-p95", "what": "time to first token p95 under 2 s, whole pool (vLLM's own "
                              "histogram; it can't be split by priority band)",
    "metric": "vllm:time_to_first_token_seconds (role decode) p95", "target": "< 2 s",
    "priority": 1}


#: How many of the newest complete stored days epp_ttft_seen reads.
SEEN_DAYS = 7


def _in_ns(series: Any, metric: str, namespace: str) -> bool:
    for chunk in series.chunks(metric):
        if any(lab.get("namespace") in (None, namespace) for lab, _pts in chunk):
            return True
    return False


def ttft_seen_in_series(series: Any, namespace: str) -> Optional[bool]:
    """True/False/None for one snapshot's own raw series (a so-far capture
    too): True when it holds EPP_TTFT for the namespace, False when the EPP
    served requests there and it holds none, None when that is not known."""
    if _in_ns(series, f"{EPP_TTFT}_bucket", namespace):
        return True
    return False if _in_ns(series, "llm_d_epp_request_total", namespace) else None


def epp_ttft_seen(workspace: Path, pool: Any) -> Optional[bool]:
    """Does the router send EPP_TTFT for this pool's namespace? From the
    newest complete stored days (up to SEEN_DAYS): True when any of them
    holds it; False when one holds the EPP's request count for the
    namespace (it served requests) and none holds the TTFT; None when that
    is not known (no complete day yet, or no request through the EPP)."""
    from datetime import date
    from ascender.recorder import daily
    from ascender.windows import Series
    root = Path(workspace) / "snapshots"
    days = sorted((d for d in root.iterdir()
                   if d.is_dir() and _DAY.match(d.name) and (d / "series").is_dir()),
                  reverse=True) if root.is_dir() else []
    served = False
    read = 0
    for d in days:
        if read >= SEEN_DAYS:
            break
        try:
            if not daily.day_complete(Path(workspace), date.fromisoformat(d.name)):
                continue
        except Exception:  # noqa: BLE001 - a day that can't be read is not read
            continue
        read += 1
        series = Series(d)
        seen = ttft_seen_in_series(series, pool.namespace)
        if seen is True:
            return True
        served = served or seen is False
    return False if served else None


def ttft_goal_notes(workspace: Path, doc: Mapping[str, Any], cluster: Any) -> list[str]:
    """A note for each pool whose goal reads EPP_TTFT when the stored days
    show the router does not send it: that goal stays not known until it
    reads vLLM's TTFT instead (VLLM_TTFT_GOAL)."""
    out = []
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    for p in cluster.pools:
        g = (pools or {}).get(p.id) if isinstance(pools, Mapping) else None
        goals_ = g.get("goals") if isinstance(g, Mapping) else None
        ids = [str(x.get("id")) for x in goals_ or [] if isinstance(x, Mapping)
               and str(x.get("metric") or "").strip().startswith(EPP_TTFT)]
        if ids and epp_ttft_seen(workspace, p) is False:
            out.append(f"pool {p.id}: goal {', '.join(ids)} reads {EPP_TTFT}, but the stored "
                       "days have none for this pool (the router does not send it), so it "
                       "stays not known. vLLM's own TTFT can be read instead: metric "
                       f"`{VLLM_TTFT_GOAL['metric']}` (it can't be split by priority band)")
    return out


def starter_goals(workspace: Path, pool: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """The starter goal set for one pool, and what to say about it."""
    seen = epp_ttft_seen(workspace, pool)
    goals_ = [dict(g) for g in STARTER_GOALS]
    if seen is False:
        goals_[0] = dict(VLLM_TTFT_GOAL)
        return goals_, [f"The stored data has no {EPP_TTFT} for this pool, so the router does "
                        "not send it: the TTFT goal reads vLLM's own histogram, for the whole "
                        "pool. It can't be split by priority band."]
    if seen is None:
        return goals_, [f"No day is stored yet, so it is not known whether the router sends "
                        f"{EPP_TTFT}. If it does not, use this TTFT goal instead (it can't be "
                        "split by priority band): metric "
                        f"`{VLLM_TTFT_GOAL['metric']}`, target `{VLLM_TTFT_GOAL['target']}`. "
                        "Once days are stored, `ascender bootstrap status` notes it if the "
                        "router does not send it."]
    return goals_, []


def known_facts(workspace: Path, pool_id: str) -> dict[str, Any]:
    """What the workspace already says about the pool, shown with the questions."""
    cluster = scope.load_cluster(Path(workspace) / "cluster.yaml")
    p = cluster.pool(pool_id)
    out: dict[str, Any] = {"namespace": p.namespace, "model": p.model,
                           "expected_servers": p.expected_servers, "gpu_type": p.gpu_type}
    try:
        from detectors.core import facts
        fit = facts.load_fitting(workspace, pool_id)
        out["rules_fitted"] = len(getattr(fit, "rules", {}) or {})
    except Exception:  # noqa: BLE001 - only shown as context
        pass
    return out


def questions_text(workspace: Path) -> str:
    cluster = scope.load_cluster(Path(workspace) / "cluster.yaml")
    lines = ["The objective interview. Ask the owner each question, once per pool.", ""]
    for p in cluster.pools:
        facts_ = known_facts(workspace, p.id)
        lines.append(f"Pool {p.id} (namespace {facts_['namespace']}, model {facts_['model']}, "
                     f"{facts_['expected_servers']} servers, {facts_['gpu_type']}):")
        for i, (_k, q) in enumerate(QUESTIONS, 1):
            lines.append(f"  {i}. {q}")
        starters, said = starter_goals(workspace, p)
        lines.append("  Starter goals, only if the owner asks for them or has no view. Each is "
                     "a starting point; the owner accepts, edits or drops each one:")
        for g in starters:
            lines.append(f"    - {json.dumps(g)}")
        lines += [f"  {x}" for x in said]
        lines.append("")
    lines += WASTE_INTERVIEW
    lines.append("Not asked: which changes a finding may propose. It is "
                 f"{', '.join(DEFAULT_CHANGES)} (changes_allowed: [{', '.join(DEFAULT_CHANGES)}]) "
                 "unless the owner says otherwise.")
    lines.append("Write the answers as YAML in the objective.yaml shape (pools: <id>: ...), "
                 "then run `ascender objective draft --answers FILE`. It puts the priorities "
                 "the owner did not name after the ones they did, in the order question 1 "
                 "states, and sets changes_allowed when it is left out.")
    return "\n".join(lines) + "\n"


def waste_state(value: Any) -> Optional[str]:
    """"on" or "off" for a `state` written any way it may be (a bare on is
    true in YAML), else None. Text is read without case or spaces."""
    if isinstance(value, str):
        value = value.strip().lower()
    for state, forms in _WASTE_STATES.items():
        if any(type(value) is type(f) and value == f for f in forms):
            return state
    return None


def _spare_ok(v: Any) -> bool:
    def whole(n: Any) -> bool:
        return isinstance(n, int) and not isinstance(n, bool) and n >= 0
    if isinstance(v, Mapping):
        return all(isinstance(k, str) and k.strip() and whole(n) for k, n in v.items())
    return whole(v)


def _waste_day_as_text(w: Mapping[str, Any]) -> dict[str, Any]:
    """`w` with a bare `at: 2026-12-22` (a date to YAML) as its text."""
    w = dict(w)
    if isinstance(w.get("at"), dt.date):
        w["at"] = w["at"].isoformat()
    return w


def waste_problems(w: Any, where: str) -> list[str]:
    """Problems with one pool's `waste` key. Empty: fine."""
    if not isinstance(w, Mapping):
        return [f"{where} must be a mapping with a state (\"on\" or \"off\")"]
    errs = []
    w = _waste_day_as_text(w)
    state = waste_state(w.get("state"))
    if state is None:
        errs.append(f"{where}.state {w.get('state')!r}: \"on\" or \"off\"")
    for k in ("by", "at"):
        if k in w and (not isinstance(w[k], str) or not w[k].strip()):
            errs.append(f"{where}.{k} must be text")
    if isinstance(w.get("at"), str) and w["at"].strip() and not _DAY.match(w["at"]):
        errs.append(f"{where}.at {w['at']!r}: a day like '2026-12-22'")
    if state == WASTE_OFF:
        for k, word in (("by", "who"), ("at", "on which day")):
            if not w.get(k):
                errs.append(f"{where}.{k}: say {word} waste was turned off")
    if "servers" in w and w["servers"] not in WASTE_SERVERS:
        errs.append(f"{where}.servers {w['servers']!r}: one of {', '.join(WASTE_SERVERS)}")
    if "keep_spare" in w and not _spare_ok(w["keep_spare"]):
        errs.append(f"{where}.keep_spare must be a whole number of servers, 0 or more, or "
                    "one per role (like {prefill: 1})")
    for k in sorted(set(w) - set(_WASTE_KEYS), key=str):
        errs.append(f"{where}.{k}: not a waste setting (use {', '.join(_WASTE_KEYS)})")
    return errs


def waste(pool: Any) -> Optional[dict[str, Any]]:
    """One pool's waste key as Ascender reads it: `state` "on" or "off",
    `by` and `at` when given, and `servers` and `keep_spare` with their
    defaults filled in. None when the pool has no waste key (nobody
    decided yet) or the key cannot be read (`objective check` names it)."""
    w = pool.get(WASTE) if isinstance(pool, Mapping) else None
    if not isinstance(w, Mapping) or waste_problems(w, WASTE):
        return None
    w = _waste_day_as_text(w)
    out: dict[str, Any] = {"state": waste_state(w["state"])}
    for k in ("by", "at"):
        if w.get(k):
            out[k] = w[k]
    for k, default in WASTE_DEFAULTS.items():
        v = w.get(k, default)
        out[k] = dict(v) if isinstance(v, Mapping) else v
    return out


def waste_key(state: str, *, by: str = "", at: str = "",
              servers: Optional[str] = None, keep_spare: Any = None) -> dict[str, Any]:
    """The waste key as Ascender writes it: the state as text (so YAML
    writes it in quotes, not as true or false), and `servers` and
    `keep_spare` always, with their defaults when not given."""
    s = waste_state(state)
    if s is None:
        raise ObjectiveError(f"waste state {state!r}: \"on\" or \"off\"")
    out: dict[str, Any] = {"state": s}
    if by:
        out["by"] = by
    if at:
        out["at"] = at
    out["servers"] = WASTE_DEFAULTS["servers"] if servers is None else servers
    spare = WASTE_DEFAULTS["keep_spare"] if keep_spare is None else keep_spare
    out["keep_spare"] = dict(spare) if isinstance(spare, Mapping) else spare
    errs = waste_problems(out, WASTE)
    if errs:
        raise ObjectiveError("; ".join(errs))
    return out


def validate(doc: Any, cluster: scope.Cluster) -> list[str]:
    """Problems with an objective document. Empty: fine."""
    errs: list[str] = []
    if not isinstance(doc, Mapping):
        return ["objective.yaml must be a mapping"]
    if doc.get("status") not in STATUSES:
        errs.append(f"status must be one of {STATUSES}")
    pools = doc.get("pools")
    if not isinstance(pools, Mapping):
        return errs + ["pools must be a mapping of pool id to its goals"]
    declared = set(cluster.pool_ids())
    for pid in sorted(set(pools) - declared, key=str):
        errs.append(f"pool {pid!r} is not declared in cluster.yaml")
    for pid in sorted(declared - set(pools)):
        errs.append(f"pool {pid!r} has no goals yet")
    for pid, g in pools.items():
        where = f"pools.{pid}"
        if not isinstance(g, Mapping):
            errs.append(f"{where} must be a mapping")
            continue
        pr = g.get("priorities") or []
        if (not isinstance(pr, list) or not all(isinstance(x, str) for x in pr)
                or sorted(pr) != sorted(PRIORITIES)):
            errs.append(f"{where}.priorities must order all of {', '.join(PRIORITIES)}, once each "
                        "(in the answers, name only the ones that matter, each once; "
                        "`objective draft` puts the rest after them)")
        goal_list = g.get("goals") or []
        if not isinstance(goal_list, list):
            errs.append(f"{where}.goals must be a list of goals")
            goal_list = []
        ids = set()
        for i, goal in enumerate(goal_list):
            w = f"{where}.goals[{i}]"
            if not isinstance(goal, Mapping):
                errs.append(f"{w} must be a mapping")
                continue
            gid = str(goal.get("id", ""))
            if not GOAL_ID.match(gid):
                errs.append(f"{w}.id {gid!r}: use lowercase letters, digits and -")
            if gid in ids:
                errs.append(f"{w}.id {gid!r} is used twice")
            if gid == WASTE:
                errs.append(f"{w}.id 'waste' is kept for the pool's waste goal: give this "
                            "goal another id, or say waste: {state: \"on\"} for the pool")
            ids.add(gid)
            if not goal.get("what"):
                errs.append(f"{w}.what: say what the goal is, in words")
            if not TARGET.match(str(goal.get("target", ""))):
                errs.append(f"{w}.target {goal.get('target')!r}: like '>= 0.95' or '< 2 s'")
            # `priority: yes` is read as True, and a bool is an int in Python.
            pr = goal.get("priority")
            if isinstance(pr, bool) or not isinstance(pr, int) or pr < 1:
                errs.append(f"{w}.priority must be a whole number, 1 = most important")
            from ascender import slo
            errs += [f"{w}: {e}" for e in slo.problems(goal, g)]
            from ascender import goals as goalmod
            unit_why = goalmod.unit_problem(goal)
            if unit_why:
                errs.append(f"{w}.{unit_why}")
        if not g.get("goals"):
            errs.append(f"{where}.goals: at least one goal")
        ch = g.get("changes_allowed")
        if not isinstance(ch, list) or any(c not in CHANGES for c in ch):
            errs.append(f"{where}.changes_allowed must be a list of {', '.join(CHANGES)} "
                        "(empty: none)")
        if not isinstance(g.get("constraints", []), list):
            errs.append(f"{where}.constraints must be a list")
        if WASTE in g:
            errs += waste_problems(g[WASTE], f"{where}.{WASTE}")
    return errs


def checked(doc: Any, cluster: scope.Cluster) -> list[str]:
    """validate(), with a value of a kind it does not expect stopping on one
    line (ObjectiveError) instead of a traceback."""
    try:
        return validate(doc, cluster)
    except (TypeError, AttributeError, KeyError):
        raise ObjectiveError(f"{FILE} holds a value of the wrong kind that `ascender objective "
                             "check` cannot read; nothing was written") from None


def load(workspace: Path) -> Optional[dict[str, Any]]:
    p = Path(workspace) / FILE
    if not p.is_file():
        return None
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def fill(pools: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The answers with what the owner may leave out filled in, and a line
    for each pool on what was filled. Priorities not named go after the
    ones named, in PRIORITIES order; changes_allowed left out is
    DEFAULT_CHANGES. Answers of the wrong kind (an unknown or repeated
    priority) are left as they are, for the check to name."""
    out: dict[str, Any] = {}
    said: list[str] = []
    for pid, g in pools.items():
        if not isinstance(g, Mapping):
            out[pid] = g
            continue
        g = dict(g)
        filled = []
        pr = g.get("priorities")
        named = [] if pr is None else [pr] if isinstance(pr, str) else pr
        if isinstance(named, list) and all(isinstance(x, str) for x in named):
            named = [x.strip().lower() for x in named]
            if named != pr:
                g["priorities"] = named
        if (isinstance(named, list) and all(isinstance(x, str) for x in named)
                and set(named) <= set(PRIORITIES) and len(set(named)) == len(named)
                and len(named) < len(PRIORITIES)):
            rest = [x for x in PRIORITIES if x not in named]
            g["priorities"] = list(named) + rest
            filled.append(f"priorities: the owner named {', '.join(named) or 'none'}; "
                          f"{', '.join(rest)} put after, in the stated order")
        w = g.get(WASTE)
        if isinstance(w, Mapping) and not waste_problems(w, WASTE):
            w = _waste_day_as_text(w)
            full = waste_key(w["state"], by=w.get("by") or "", at=w.get("at") or "",
                             servers=w.get("servers"), keep_spare=w.get("keep_spare"))
            left = [k for k in WASTE_DEFAULTS if k not in w]
            g[WASTE] = full
            if left:
                filled.append("waste: " + ", ".join(f"{k} {_value(full[k])}" for k in left)
                              + " (the default)")
        if "changes_allowed" not in g or g["changes_allowed"] is None:
            g["changes_allowed"] = list(DEFAULT_CHANGES)
            filled.append(f"changes_allowed: {', '.join(DEFAULT_CHANGES)} (not asked)")
        pr = g.get("priorities")
        if filled:
            full = (". Full order: " + ", ".join(pr)
                    if isinstance(pr, list) and all(isinstance(x, str) for x in pr) else "")
            said.append(f"pool {pid}: filled in " + "; ".join(filled) + full)
        out[pid] = g
    return out, said


def draft(workspace: Path, answers: Mapping[str, Any], *, now: Optional[str] = None,
          said: Optional[list[str]] = None, source: str = "interview") -> Path:
    """Write objective.yaml as a draft, with what the owner left out filled
    in (`fill`; its lines go in `said`, when given). Refuses bad answers and
    a confirmed file. `source` names where the answers came from (the
    interview, or the fast path's starter goals)."""
    workspace = Path(workspace)
    cluster = scope.load_cluster(workspace / "cluster.yaml")
    old = load(workspace)
    if old is not None and old.get("status") == "confirmed":
        raise ObjectiveError(f"{workspace / FILE} is confirmed; only the owner changes it")
    pools, filled = fill(dict(answers.get("pools") or {}))
    doc = {"status": "draft", "drafted_at": now or timing.format_rfc3339(timing.utc_now()),
           "source": str(source), "pools": pools}
    errs = checked(doc, cluster)
    if errs:
        raise ObjectiveError("the answers are not complete yet:\n  - " + "\n  - ".join(errs))
    text = ("# Each pool's goals. Drafted from the owner's interview answers.\n"
            "# status stays `draft` until the owner's yes (`ascender objective confirm`).\n"
            + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    path = files.atomic_write_text(workspace / FILE, text)
    if said is not None:
        said += filled
    return path


# --------------------------------------------------------------------------- #
# The owner's yes: status confirmed
# --------------------------------------------------------------------------- #


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_file(workspace: Path) -> tuple[bytes, str, Any]:
    """(bytes, text, the loaded YAML). ObjectiveError on one line when the
    file is missing, not UTF-8 or not YAML. The YAML error's own text is
    left out: it quotes the broken line."""
    p = Path(workspace) / FILE
    if not p.is_file():
        raise ObjectiveError(f"{FILE} is not there yet; run the interview (`ascender objective "
                             "questions`, then `ascender objective draft --answers FILE`)")
    data = p.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ObjectiveError(f"{FILE} is not UTF-8 text; nothing was written") from None
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise ObjectiveError(f"{FILE} is not valid YAML{line}; nothing was written") from None
    return data, text, doc


def confirmed_text(text: str, doc: Mapping[str, Any]) -> str:
    """`text` with its status set to confirmed. Only the one top-level
    `status: draft` line changes, so comments and the owner's layout stay.
    A file with no comment at all may be written out again instead. The
    result must load as the same goals with only the status changed."""
    want = dict(doc, status="confirmed")
    new = None
    if len(_STATUS_KEY.findall(text)) == 1 and len(_STATUS_DRAFT.findall(text)) == 1:
        new = _STATUS_DRAFT.sub(lambda m: f"{m.group(1)}confirmed{m.group(3)}", text)
    elif "#" not in text:
        new = yaml.safe_dump(want, sort_keys=False, allow_unicode=True)
    if new is None:
        raise ObjectiveError(f"{FILE}'s status line could not be found on its own line "
                             "(`status: draft` at the start of a line); nothing was written. "
                             "The owner sets it to `confirmed` by hand, or the file is drafted "
                             "again")
    try:
        again = yaml.safe_load(new)
    except yaml.YAMLError:
        again = None
    if again != want:
        raise ObjectiveError(f"setting {FILE}'s status would change more than the status; "
                             "nothing was written. The owner sets it to `confirmed` by hand")
    return new


#: What goal_lines says in words. Any other key is shown as it is, so the
#: read-back holds everything the short code covers.
_TOP_SHOWN = ("status", "drafted_at", "source", "pools")
_POOL_SHOWN = ("priorities", "goals", "constraints", "changes_allowed", "notes", "slo",
               WASTE)
_GOAL_SHOWN = ("id", "priority", "what", "metric", "target", "window", "budget_days",
               "min_requests", "side", "tiers")


def _value(v: Any) -> str:
    if isinstance(v, str):
        return v
    return json.dumps(v, sort_keys=True, default=str)


def _settings_words(s: Mapping[str, Any]) -> list[str]:
    """A goal's or a pool's SLO settings, in words. Unknown keys as they are."""
    out = []
    if "window" in s:
        out.append(f"window {_value(s['window'])}")
    if "budget_days" in s:
        out.append(f"error budget over {_value(s['budget_days'])} days")
    if "min_requests" in s:
        out.append(f"at least {_value(s['min_requests'])} requests a window")
    return out


def _others(m: Mapping[str, Any], shown: tuple[str, ...]) -> list[str]:
    return [f"{k}: {_value(m[k])}" for k in sorted(m, key=str) if k not in shown]


def waste_words(w: Any) -> str:
    """A pool's waste key in one line, every value in it."""
    if not isinstance(w, Mapping):
        return f"waste: {_value(w)}"
    state = waste_state(w.get("state"))
    head = {WASTE_ON: "waste is a goal (lowest priority, no number)",
            WASTE_OFF: "waste is not a goal"}.get(state, f"waste: state {_value(w.get('state'))}")
    if w.get("by"):
        head += f", decided by {_value(w['by'])}"
    if w.get("at"):
        head += f" on {_value(w['at'])}"
    servers = w.get("servers", WASTE_DEFAULTS["servers"])
    spare = w.get("keep_spare", WASTE_DEFAULTS["keep_spare"])
    tail = [{"may-change": "the number of servers may change",
             "fixed": "the number of servers is fixed"}.get(servers, f"servers: {_value(servers)}"),
            f"spare servers kept: {_value(spare)}"]
    tail += _others(w, _WASTE_KEYS)
    return f"{head}; {'; '.join(tail)}"


def goal_lines(doc: Mapping[str, Any]) -> list[str]:
    """Each pool's goals in plain lines, to read back to the owner. Every
    value in the file is in them (the short code covers the whole file)."""
    out: list[str] = [f"also in the file: {x}" for x in _others(doc, _TOP_SHOWN)]
    for pid, g in (doc.get("pools") or {}).items():
        goals_ = g.get("goals") or []
        ch = g.get("changes_allowed") or []
        out.append(f"pool {pid}: most important first: {', '.join(g.get('priorities') or [])}; "
                   f"changes a finding may propose: {', '.join(ch) or 'none'}")
        slo_ = g.get("slo")
        if isinstance(slo_, Mapping) and slo_:
            words = _settings_words(slo_) + _others(slo_, ("window", "budget_days",
                                                           "min_requests"))
            out.append(f"  for every goal unless it says its own: {'; '.join(words)}")
        for goal in sorted(goals_, key=lambda x: x.get("priority", 0)):
            words = _settings_words(goal)
            if goal.get("side") is not None:
                words.append(f"read on the {_value(goal['side'])} side")
            tiers = goal.get("tiers")
            if isinstance(tiers, Mapping) and tiers:
                pairs = sorted(tiers.items(), key=lambda kv: str(kv[0]))
                words.append("per tier: " + ", ".join(f"{k} {_value(v)}" for k, v in pairs))
            words += _others(goal, _GOAL_SHOWN)
            out.append(f"  goal {goal.get('id')} ({goal.get('priority')}): {goal.get('what')} "
                       f"({goal.get('metric')} {goal.get('target')})"
                       + (f"; {'; '.join(words)}" if words else ""))
        if WASTE in g:
            out.append("  " + waste_words(g[WASTE]))
        for c in g.get("constraints") or []:
            out.append(f"  must not change: {c}")
        if g.get("notes"):
            out.append(f"  notes: {_value(g['notes'])}")
        out += [f"  also: {x}" for x in _others(g, _POOL_SHOWN)]
    return out


def _ready(workspace: Path) -> dict[str, Any]:
    """What `confirm` reads: refuses a file that fails the check."""
    workspace = Path(workspace)
    cluster = scope.load_cluster(workspace / "cluster.yaml")
    data, text, doc = _read_file(workspace)
    errs = checked(doc, cluster)
    if errs and isinstance(doc, Mapping) and doc.get("status") == "confirmed":
        # `draft` refuses a confirmed file, so only a hand edit fixes it
        raise ObjectiveError(f"{FILE} is confirmed, but `ascender objective check` finds "
                             "problems; nothing was written. The owner fixes them by hand in "
                             f"{FILE} (`ascender objective draft` does not write over a "
                             "confirmed file):\n  - " + "\n  - ".join(errs))
    if errs:
        raise ObjectiveError("`ascender objective check` does not pass, so it cannot be "
                             "confirmed yet; nothing was written:\n  - " + "\n  - ".join(errs))
    sha = _sha(data)
    return {"cluster": cluster, "data": data, "text": text, "doc": doc, "sha256": sha,
            "code": sha[:CODE_LEN], "status": doc["status"], "lines": goal_lines(doc)}


def confirm_preview(workspace: Path) -> dict[str, Any]:
    """The goals in plain lines and the file's short code. Writes nothing."""
    r = _ready(workspace)
    if r["status"] != "confirmed":
        confirmed_text(r["text"], r["doc"])     # it must be writable; ObjectiveError if not
    return {k: r[k] for k in ("sha256", "code", "status", "lines")}


def confirm(workspace: Path, *, digest: Optional[str] = None, who: str = "", quote: str = "",
            environ: Optional[Mapping[str, str]] = None,
            at: Optional[str] = None, bundle: Optional[Mapping[str, Any]] = None,
            draft_text: Optional[str] = None) -> dict[str, Any]:
    """The owner's yes in chat: set objective.yaml's status to confirmed,
    when `digest` is the file's short code and the owner's words are given
    (they need not hold the code, issue #418).
    Refused unattended and for anyone but a person. A second time does
    nothing. The fast path passes `bundle` (its own yes covers the confirm,
    and the drafted text's sha256 is checked against it) and `draft_text`
    (the drafted objective.yaml, written in as a draft first when the
    workspace has none yet)."""
    from ascender import cluster_change, ledger, unattended
    what = "confirming objective.yaml"
    unattended.refuse_if_set(what, environ)
    try:
        who = cluster_change._person(who, what)
    except cluster_change.ClusterChangeError as exc:
        raise ObjectiveError(str(exc)) from None
    workspace = Path(workspace)
    if draft_text is not None and not (workspace / FILE).exists():
        files.atomic_write_text(workspace / FILE, str(draft_text))
    r = _ready(workspace)
    if r["status"] == "confirmed":
        return {"state": "already", "sha256": r["sha256"], "lines": r["lines"]}
    sha, code = r["sha256"], r["code"]
    has_code = None
    if bundle is not None:
        from ascender.bootstrap import fastscope
        fastscope.check_part(bundle, "goals", sha)
    else:
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not sha.startswith(want):
            raise ObjectiveError(f"{FILE}'s short code is {code}, the answer names {want or 'none'}; "
                                 "nothing was written. Show the owner the goals as they are now "
                                 "(`ascender objective confirm` without --digest)")
        from ascender import owner_words
        has_code = owner_words.check(code, quote, ObjectiveError)
    new = confirmed_text(r["text"], r["doc"])
    files.atomic_write_text(workspace / FILE, new)
    after = _sha(new.encode("utf-8"))
    detail = {"file": FILE, "sha256": sha, "confirmed_sha256": after,
              "short_code": code, "quote": str(quote),
              "pools": sorted(r["doc"].get("pools") or {}),
              "lines": r["lines"]}
    if bundle is not None:
        detail["source"] = f"fast path {str(bundle.get('code'))[:CODE_LEN]}"
    else:
        detail["reply_has_code"] = has_code
    ev = ledger.make(CONFIRMED, who=who, source="chat", cluster_id=r["cluster"].cluster_id,
                     pool_id=ledger.CLUSTER, at=at, detail=detail)
    ledger.append(ledger.workspace_events(workspace), [ev])
    return {"state": "confirmed", "sha256": sha, "confirmed_sha256": after,
            "event": ev["event_id"], "lines": r["lines"]}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _cmd_questions(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    print(questions_text(ws), end="")
    return 0


def _cmd_draft(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    answers = yaml.safe_load(Path(args.answers).read_text(encoding="utf-8")) or {}
    said: list[str] = []
    try:
        path = draft(ws, answers, said=said)
    except ObjectiveError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Wrote {path} as a draft.")
    for line in said:
        print(f"  {line}")
    return 0


def no_kind_notes(doc: Any) -> list[str]:
    """A note for each goal whose metric gives it no kind
    (ascender.cases.main_goal.goal_kind): no flag's key or rule links it, so
    only the agent links it to a finding, when grouping."""
    from ascender.cases import main_goal
    out = []
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    if not isinstance(pools, Mapping):     # the check names a pools of the wrong kind
        pools = {}
    for pid, pool in sorted(pools.items(), key=lambda kv: str(kv[0])):
        for g in (pool or {}).get("goals") or [] if isinstance(pool, Mapping) else []:
            if isinstance(g, Mapping) and main_goal.goal_kind(g) is None:
                out.append(f"goal {g.get('id')} of pool {pid} has no kind: its metric is not "
                           "a time histogram, an EPP error ratio or a headroom figure, so "
                           "only the agent links it to a finding's flags")
    return out


def _cmd_check(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    doc = load(ws)
    if doc is None:
        print(f"{ws / FILE} not found: run the interview (ascender objective questions).")
        return 1
    try:
        errs = checked(doc, scope.load_cluster(ws / "cluster.yaml"))
    except ObjectiveError as exc:
        print(f"- {exc}")
        return 1
    for e in errs:
        print(f"- {e}")
    for n in no_kind_notes(doc):
        print(f"- note: {n}")
    if not errs:
        print(f"{FILE} is fine ({doc['status']}).")
        if doc["status"] != "confirmed":
            print("To confirm it: `ascender objective confirm` reads the goals back and gives "
                  "the short code for the owner's yes.")
    return 1 if errs else 0


def _cmd_confirm(args: argparse.Namespace) -> int:
    from ascender import ledger, unattended
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        if args.digest is None:
            if args.who or args.quote:
                print("STOPPED: --who and --quote go with --digest (the owner's yes)")
                return 2
            res = confirm_preview(ws)
            if res["status"] == "confirmed":
                print(f"{FILE} is already confirmed; nothing to do.")
                return 0
            print(f"{FILE} passes the check. The goals, to read back to the owner:")
            for line in res["lines"]:
                print(f"  {line}")
            print(f"short code: {res['code']}")
            print(f"nothing changes until the owner says yes (the agent "
                  f"passes {res['code']} with --digest; their reply need not hold it). Then:")
            print(f"  ascender objective confirm --digest {res['code']} --who <name> "
                  "--quote \"<their words>\"")
            return 0
        if args.who is None or args.quote is None:
            print("STOPPED: the owner's yes needs --who (their name) and --quote (their words, "
                  "they need not hold the code)")
            return 2
        res = confirm(ws, digest=args.digest, who=args.who, quote=args.quote)
        if res["state"] == "already":
            print(f"{FILE} is already confirmed; nothing to do.")
        else:
            print(f"{FILE} is confirmed (event {res['event']}).")
            from ascender import owner_words
            print(owner_words.WARNING)
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ObjectiveError, ledger.EventError, scope.ScopeError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("objective", help="each pool's goals (objective.yaml)")
    sub = p.add_subparsers(dest="objective_command", required=True)
    for name, func, helptext in (("questions", _cmd_questions, "print the interview"),
                                 ("draft", _cmd_draft, "write objective.yaml from answers"),
                                 ("check", _cmd_check, "check objective.yaml"),
                                 ("confirm", _cmd_confirm,
                                  "the owner's yes: set objective.yaml to confirmed (without "
                                  "--digest: the goals and their short code)")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--workspace", default=None)
        if name == "draft":
            s.add_argument("--answers", required=True, help="a YAML file with the answers")
        if name == "confirm":
            s.add_argument("--digest", default=None, help="the short code (12 characters)")
            s.add_argument("--who", default=None, help="the owner's name")
            s.add_argument("--quote", default=None, help="the owner's reply, word for word "
                                                         "(it need not hold the short code)")
        s.set_defaults(func=func)
    from ascender import objective_change
    objective_change.add_parser(sub)
