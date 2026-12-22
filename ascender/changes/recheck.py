"""Re-check closed "nothing to do" and "can't tell" cases a change touches.

How a change "touches" a case (decision Q31, made proper in Phase 5).
Three tests, all needed:

1. **Same pool.** The change names the case's pool (or one of its
   `also_pools`). A change whose pool can't be told names every pool in
   its namespace.
2. **After the evidence.** For a closed case: the change was seen on a day
   after the newest day its evidence comes from (its baseline snapshot and
   the last day each of its signals was seen). For an open case (the
   staleness check, stale.py): after its baseline snapshot, which is its
   frozen evidence. A change the evidence already saw touches nothing.
3. **What the case depends on.** Read from the case's `conditions` (the
   settings, versions and workload the lesson held under, written at
   Verdict) when they name any, else from the components its signals name.

**Conditions.** Each condition's key says what kind of thing it is:

    flag:<name>          a command-line flag, e.g. flag:--max-num-seqs
    env:<NAME>           an environment variable of a container
    setting:<text>       any setting whose path or value holds <text>
                         (a configmap key, an EPP plugin parameter, ...)
    config:<text>        the same as setting:
    version:<what>       the code version of a component or container
                         (epp, vllm, decode, prefill)
    component:<c>        anything about that component (the table below)
    goal:<id>            the pool goal it held under; no config or version
                         change touches it
    workload:<what>      the traffic it held under; no config or version
                         change touches it
    pool:<what>          about the pool itself; no config or version
                         change touches it

A key of no known kind (a plain label such as `pd` or `llm-d`) is a
label: the knowledge facts match on it (`cond:pd=disaggregated`), but it
names nothing a change can touch, so the change check leaves it out and
the other conditions (or the components) decide. It used to make any
change in the pool touch the finding, which asked the owner about every
change (the owner, 2026-12-02).

A config change touches the case when it changes a flag, env var or
setting the conditions name (a flag in a changed line of args, an env var
in a changed path, a setting's text in a changed path or value). If the
change can't be read that closely (an object appeared or went, or a long
diff was cut short), the components decide (below). A version change
touches the case when the conditions name the version of its component or
container. A `component:` condition is touched by any change in that
component: broad, so it is weaker than a named setting or version
(`by` below). When the conditions name no setting (for a config change)
or no version (for a version change), the components decide, as for a
case with no conditions. Missing is never "not touched".

**How strong a touch is** (`by`). Only BY_NAME (the change changed a flag,
env var, setting or version the conditions name) starts a watch on a done
finding (watch.py). The others (a `component:` condition, a change that
can't be read closely, the part of the cluster alone) leave a note on the
finding and ask nothing.

**Components** (a case with no conditions):

       change in      touches signals about
       epp            epp
       prefill        prefill, prefill+decode, vllm, gpu
       decode         decode, prefill+decode, vllm, gpu
       other          (nothing by component)

Some signals name no component: a goal (the whole pool's outcome), a
headroom entry (it reads several components), a rule about the pool,
a typed question, an unknown rule. A case with one of those can't be
told apart, so any change in its pool touches it (by component: a note
on a done case, not a watch).

A re-check no longer reopens the case at once (the owner, 2026-12-02,
replacing decision Q7's reopen on any touch): a named touch starts a
watch, and the watch reopens the case only when its numbers moved after
the change (watch.py). The reopen itself is still Ascender's: a
"reopened" event with source `change`, plus an inbox item saying why
(run.py writes the item). It launches nothing, and it works in an
unattended session too. This is a separate path from the owner's
`ascender case reopen`, which still refuses unattended.

Safe to run twice. The event's ID comes from the case and the day, and it
keeps the re-check it was written for, so a second run for the same day
reads that back (`reopened_on`) instead of looking again at a case that is
open now.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ascender import ledger
from ascender.cases import store

WHO = "ascender changes"
SOURCE = "change"

ROLE_LIKE = {"vllm", "gpu"}
#: Signal components that one component of the change can't tell apart.
ANY = "any"


def signal_component(sig: Mapping[str, Any]) -> str:
    """What one of a case's signals is about, as a component (or ANY)."""
    key = sig.get("key") or {}
    src = key.get("source") or sig.get("source")
    if src == "rule_pack":
        comp = str(key.get("component") or "")
        return comp if comp and comp not in ("pool", "unknown-rule") else ANY
    if src == "peer_group":
        group = str(key.get("group") or "")
        metric = str(key.get("metric") or "")
        for role in ("prefill", "decode"):
            if role in group:
                return role
        return "gpu" if metric.startswith("DCGM_") else ANY
    return ANY          # goal, headroom, or anything newer


def touches(change_component: str, signal_comp: str) -> bool:
    if signal_comp == ANY:
        return True
    if change_component == "epp":
        return signal_comp == "epp"
    if change_component in ("prefill", "decode"):
        parts = set(signal_comp.split("+"))
        return change_component in parts or bool(parts & ROLE_LIKE)
    if "+" in change_component:          # a configmap several components mount
        return any(touches(c, signal_comp) for c in change_component.split("+"))
    return False


#: Condition key prefixes (see the module text).
SETTING_KINDS = ("flag", "env", "setting", "config")
QUIET_KINDS = ("goal", "workload", "pool")
CONDITION_KINDS = SETTING_KINDS + ("version", "component") + QUIET_KINDS


def read_conditions(conditions: Optional[Mapping[str, Any]]) -> dict[str, list[str]]:
    """{kind: [names]} for each condition key, plus `unknown`: keys with no
    known prefix."""
    out: dict[str, list[str]] = {k: [] for k in CONDITION_KINDS + ("unknown",)}
    for key in sorted(str(k) for k in (conditions or {})):
        kind, sep, name = key.partition(":")
        kind, name = kind.strip().lower(), name.strip()
        if sep and kind in CONDITION_KINDS and name:
            out[kind].append(name)
        else:
            out["unknown"].append(key)
    return out


def change_texts(ch: Mapping[str, Any]) -> list[str]:
    """What a config change signal changed: each path, and each changed line
    or value, as text."""
    out = [str(p) for p in ch.get("fields") or [] if p]
    out += [str(t) for t in ch.get("changed") or []]
    return out


def _flag_in(name: str, texts: Iterable[str]) -> bool:
    # vLLM's parser reads `--max_num_seqs` as `--max-num-seqs`, so a dash
    # and an underscore in the name match each other.
    n = "[-_]".join(re.escape(p) for p in re.split(r"[-_]", name.lstrip("-")))
    pat = re.compile(rf"(?<![\w-])--?{n}(?![\w-])")
    return any(pat.search(t) for t in texts)


def _setting_hits(cond: Mapping[str, list[str]], ch: Mapping[str, Any]) -> list[str]:
    texts = change_texts(ch)
    paths = [str(p) for p in ch.get("fields") or []]
    hits = [f"flag:{n}" for n in cond["flag"] if _flag_in(n, texts)]
    hits += [f"env:{n}" for n in cond["env"] if any(f"env[{n}]" in p for p in paths)]
    hits += [f"{k}:{n}" for k in ("setting", "config") for n in cond[k]
             if any(n in t for t in texts)]
    return hits


def _unreadable(ch: Mapping[str, Any]) -> Optional[str]:
    """Why a config change can't be read closely enough to tell which
    settings it changed, or None."""
    if ch.get("level") in ("appeared", "gone"):
        return f"the object {ch.get('level')}"
    if ch.get("lines_left_out"):
        return "its diff was cut short"
    if not ch.get("fields"):
        return "its changed fields are not listed"
    return None


#: How a change touched a case (`by` in hits_for). Only BY_COMPONENT says
#: the change named nothing the finding depends on by name: it touched by
#: the part of the cluster alone. The standing rule's keep-going check
#: (ascender.cases.staleness) asks the owner for every other kind. Only
#: BY_NAME starts a watch on a done finding (watch.py, STARTS_WATCH).
BY_NAME = "named"              # a flag, env var, setting or version the conditions name
BY_NAMED_COMPONENT = "named-component"   # a component the conditions name
BY_UNREADABLE = "unreadable"   # can't tell which settings changed; by component
BY_COMPONENT = "component"
STARTS_WATCH = (BY_NAME,)


def touched(case: Mapping[str, Any], ch: Mapping[str, Any]) -> Optional[str]:
    """Why change signal `ch` touches `case` (its pool is checked by the
    caller), or None when it does not."""
    got = touched_by(case, ch)
    return got[0] if got else None


def touched_by(case: Mapping[str, Any], ch: Mapping[str, Any]
               ) -> Optional[tuple[str, str]]:
    """(why, by) when change signal `ch` touches `case`, else None. `by` is
    one of BY_NAME, BY_NAMED_COMPONENT, BY_UNREADABLE, BY_COMPONENT. Keys
    of no known kind are labels: they name nothing a change can touch."""
    change = str((ch.get("key") or {}).get("change") or "")
    comp = str(ch.get("component") or (ch.get("key") or {}).get("component") or "other")
    cond = read_conditions(case.get("conditions"))
    settings = [f"{k}:{n}" for k in SETTING_KINDS for n in cond[k]]
    if change == "config" and settings:
        hits = _setting_hits(cond, ch)
        if hits:
            return f"it changes {', '.join(hits)}, which the finding's conditions name", BY_NAME
    if change == "version" and cond["version"]:
        names = {comp, str(ch.get("container") or ""), str((ch.get("key") or {}).get("entry")
                                                         or "").split("/")[-1]}
        hits = [v for v in cond["version"] if v in names]
        if hits:
            return (f"it changes the version of {', '.join(hits)}, which the finding's "
                    "conditions name", BY_NAME)
    if cond["component"]:
        why = [c for c in cond["component"] if touches(comp, c)]
        if why:
            return (f"a change in {comp} touches component {', '.join(why)}, which the "
                    "finding's conditions name", BY_NAMED_COMPONENT)
    if change == "config" and settings:
        bad = _unreadable(ch)
        if not bad:
            return None
        why = _by_component(case, comp)
        return ((f"it can't be told which settings changed ({bad}); by component, {why}",
                 BY_UNREADABLE) if why else None)
    if change == "version" and cond["version"]:
        return None
    why = _by_component(case, comp)
    return (why, BY_COMPONENT) if why else None


def _by_component(case: Mapping[str, Any], comp: str) -> Optional[str]:
    comps = sorted({signal_component(s) for s in case.get("signals") or []}) or [ANY]
    why = [s for s in comps if touches(comp, s)]
    if not why:
        return None
    return (f"a change in {comp} touches the finding's "
            + ", ".join("flags it can't tell apart (goal, headroom, pool or question)"
                        if w == ANY else f"{w} flags" for w in why))


def evidence_day(case: Mapping[str, Any]) -> Optional[str]:
    days = [str((case.get("baseline") or {}).get("snapshot_id") or "")]
    days += [str(s.get("last_seen") or "") for s in case.get("signals") or []]
    days = [d for d in days if d]
    return max(days) if days else None


def hits_for(case: Mapping[str, Any], changes: Iterable[Mapping[str, Any]]
             ) -> list[dict[str, Any]]:
    """The changes that touch `case`: [{fingerprint, title, why, by}]."""
    pools = {case.get("pool_id"), *(case.get("also_pools") or [])}
    out = []
    for ch in changes:
        if not pools & set(ch.get("pools") or []):
            continue
        got = touched_by(case, ch)
        if got:
            out.append({"fingerprint": ch["fingerprint"], "title": ch.get("title"),
                        "why": got[0], "by": got[1]})
    return out


def find(cases: Iterable[Mapping[str, Any]], changes: Iterable[Mapping[str, Any]], *,
         day: str) -> list[dict[str, Any]]:
    """One entry per closed case that today's changes touch:
    {case_id, pool_id, closed_as, evidence_day, changes: [{fingerprint, why}]}."""
    changes = list(changes)
    out = []
    for c in cases:
        if c.get("status") != "closed" or (c.get("closed") or {}).get("as") \
                not in store.REPEAT_INTO:
            continue
        ev = evidence_day(c)
        if ev is not None and ev >= day:
            continue
        comps = sorted({signal_component(s) for s in c.get("signals") or []}) or [ANY]
        hits = hits_for(c, changes)
        if hits:
            out.append({"case_id": c["case_id"], "pool_id": c["pool_id"],
                        "cluster_id": c.get("cluster_id"), "title": c.get("title"),
                        "closed_as": c["closed"]["as"], "closed_reason": c["closed"].get("reason"),
                        "evidence_day": ev, "components": comps,
                        "conditions": dict(c.get("conditions") or {}), "changes": hits})
    return out


# --------------------------------------------------------------------------- #
# Reopening
# --------------------------------------------------------------------------- #


def _reopen_events(q: store.LocalWorkQueue, case_id: str, day: str) -> list[dict[str, Any]]:
    return [e for e in q.events(case_id) if e.get("kind") == "reopened"
            and e.get("source") == SOURCE and e.get("snapshot_id") == day]


def reopened_on(workspace: Path, day: str) -> dict[str, dict[str, Any]]:
    """case ID -> the re-check a change on `day` already reopened it for.

    A half-done reopen (the event is written, the case still closed as it
    was) is finished here. A case the owner closed again since keeps its
    new close."""
    q = store.LocalWorkQueue(workspace)
    out: dict[str, dict[str, Any]] = {}
    for c in q.all():
        evs = _reopen_events(q, c["case_id"], day)
        if not evs:
            continue
        detail = evs[0].get("detail") or {}
        out[c["case_id"]] = dict(detail.get("recheck") or {})
        if c["status"] == "closed" and c.get("closed") == detail.get("was_closed"):
            _open(q, c)
    return out


def reopened_after(workspace: Path, day: str) -> set[str]:
    """The cases a change reopened on a day after `day`. When `day` is run
    again, its changes are already behind that reopen (the watch reopens a
    case on a later day than the change), so they pause nothing."""
    q = store.LocalWorkQueue(workspace)
    return {c["case_id"] for c in q.all() for e in q.events(c["case_id"])
            if e.get("kind") == "reopened" and e.get("source") == SOURCE
            and str(e.get("snapshot_id") or "") > day}


def _open(q: store.LocalWorkQueue, case: dict[str, Any]) -> None:
    # The old round (plan, answer, verdict) stays for now: the tick never
    # loads the stage code. `ascender move-on` then names its next step,
    # `ascender case finish-reopen`, which sets it aside (any session may).
    case["status"], case["stage"] = "open", "open"
    case["closed"] = None
    q.save(case)


def reason(r: Mapping[str, Any], day: str) -> str:
    titles = "; ".join(str(c.get("title") or c["fingerprint"]) for c in r["changes"])
    return f"a change on {day} may touch this done finding: {titles}"


def reopen(workspace: Path, r: Mapping[str, Any], *, day: str, at: Optional[str] = None
           ) -> bool:
    """Reopen the closed case a re-check found. True when it was reopened
    now; False when it is no longer closed as the re-check saw it."""
    q = store.LocalWorkQueue(workspace)
    case = q.get(r["case_id"])
    if case["status"] != "closed" or (case.get("closed") or {}).get("as") not in store.REPEAT_INTO:
        return False
    was = case["closed"]
    # The event first: if the case save is cut short, reopened_on finishes it.
    q.add_events(case["case_id"], [ledger.make(
        "reopened", who=WHO, source=SOURCE, cluster_id=case["cluster_id"],
        pool_id=case["pool_id"], case_id=case["case_id"], key=["change", day],
        snapshot_id=day, at=at,
        detail={"reason": reason(r, day), "was_closed": was, "recheck": dict(r)})])
    _open(q, case)
    return True

