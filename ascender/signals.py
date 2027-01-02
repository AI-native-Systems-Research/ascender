"""Signals: detector findings and missed goals, each with an exact fingerprint
(plan Phase 3).

A signal is one thing worth a look. It is built from one day's outputs:

    rule pack   each rule whose verdict is warn, crit or absent
    peer group  each finding and each watch candidate
    headroom    each open opportunity and each dark (unmeasurable) entry
    goal check  each missed goal (verdict/goals.json)
    slo         each goal tier with a missed window, and each over its error
                budget (the `slo` block of verdict/goals.json)
    shape       each workload shape change that fires (verdict/shape.json)
    tiers       each priority tier squeezed or unprotected at a busy level
                (verdict/tiers.json)
    stalls      each vLLM server that stalled or restarted with no warning
                (verdict/stalls.json)
    routers     each kind of rough router takeover, and the day's router
                checks that flag (verdict/routers.json)
    busy        each goal missed during busy periods (or the busiest hour)
                while the day met it (the `sets` block of verdict/goals.json,
                windows in verdict/busy.json), and each rule warn or crit in
                a busy window while ok on the day, or crit while the day was
                softened to warn (verdict/busy-rules.json)
    room        each role with room at its busiest time: it could lose one
                server there (ascender/room.py, from the day's stored series;
                `no room` and `can't tell` raise nothing). It is about waste
                (ascender/cases/no_goal.py), so the pool's waste key decides
                whether it opens a finding. It only watches when the waste
                goal says `servers: fixed`, or keeps spare every server the
                role could lose (`keep_spare`)

The fingerprint says "we have seen this before". It is built from what the
finding is about, never from a pod name, so one cause stays one signal
across rollouts:

    rule pack   rule ID + the role or component the rule names + pool + cluster
    peer group  finding type + its direction + metric + the group compared
                + pool + cluster
    headroom    opportunity ID + pool + cluster
    goal        goal ID + pool + cluster
    slo         goal ID + tier + kind (window or budget) + pool + cluster
    shape       dimension + part (tier, model or API type) + pool + cluster
    tiers       kind (squeezed or unprotected) + higher tier + measure + pool
                + cluster (no hour, no level: one cause stays one flag)
    stalls      kind (stall or restart) + role + pool + cluster (no pod, no
                time: stalls on several decode pods are one flag, with the
                pods and their windows as evidence)
    routers     kind (gap, errors, latency, ready, recovery, flapping,
                both-serving or no-standby) + pool + cluster (no router or
                pod name: those are in the evidence)
    busy        goal ID, or rule ID + component, + set (pressure or peak)
                + pool + cluster (the set's kind, never its times)
    room        role (prefill, decode, or all) + pool + cluster (no pod, no
                time)

A renamed rule keeps its fingerprint: its old IDs (`old_ids` in the rule
file) map to the current one. The level (warn or crit, watch or headroom)
is not in the fingerprint: the same finding can change level from day to
day.

Several findings with one fingerprint (for example six decode pods below
their peers) are one signal; the pods are listed as evidence.

A signal opens no case when it is only for watching: a peer-group watch
candidate, or anything listed in the workspace's `rules/watch-only.yaml`.
It is still recorded.

A new flag source starts watch-only, every signal of it, until the owner
turns it on by naming it in that file (NEW_SOURCES):

    turned_on: [slo, shape]

Taking a source out of `turned_on` turns it off again: its flags are only
for watching once more. A workspace with no such file has every one off.

`signals/<snap-id>.json` holds no clock time, so the same day always gives
the same file.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from detectors.core import files, scope
from detectors.headroom import state_names

SCHEMA = "signals/1"
SIGNALS_DIR = "signals"
WATCH_ONLY = Path("rules") / "watch-only.yaml"
RULES_DIR = Path(__file__).resolve().parents[1] / "detectors" / "rule_pack" / "rules"
RULE_LEVELS = ("warn", "crit", "absent")
SOURCES = ("rule_pack", "peer_group", "headroom", "goal", "slo", "shape", "tiers",
           "routers", "stalls", "busy", "room")
#: Watch-only until the owner names them under `turned_on` in watch-only.yaml;
#: taking one out of `turned_on` makes it watch-only again.
NEW_SOURCES = {k: f"{what} is off, so its flags are only for watching. To turn it on, add "
                  f"{k} to turned_on in rules/watch-only.yaml (turned_on: [{k}])"
               for k, what in (("slo", "the SLO check"), ("shape", "the workload shape alert"),
                               ("tiers", "the tier check"), ("stalls", "the stall check"),
                               ("routers", "the router check"),
                               ("busy", "the busy-period check"))}
#: The new checks setup leaves watch-only on a new workspace (owner,
#: 2026-12-31, issue #192): tiers until a pool with one tier raises no
#: `unprotected` flag, and busy until its overlap with the SLO check's window
#: misses is known. Setup turns the others on (ascender.bootstrap.files).
SETUP_OFF = ("tiers", "busy")
TOOLS = ("rule_pack", "peer_group", "headroom")


class SignalError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Fingerprints
# --------------------------------------------------------------------------- #


def key_text(key: Mapping[str, Any]) -> str:
    """The key as one readable line, in a fixed order."""
    order = ("source", "rule", "component", "finding", "direction", "metric", "group",
             "entry", "goal", "tier", "kind", "role", "measure", "dimension", "part", "set",
             "pool",
             "cluster")
    return " ".join(f"{k}={key[k]}" for k in order if k in key)


def fingerprint(key: Mapping[str, Any]) -> str:
    text = json.dumps(dict(key), sort_keys=True, separators=(",", ":"))
    return "sig-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _catalog_of(paths: Iterable[Path]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in paths:
        for rule in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if not isinstance(rule, Mapping) or "id" not in rule:
                continue
            entry = {"id": str(rule["id"]), "component": component_of(rule),
                     "title": rule.get("title")}
            out[str(rule["id"])] = entry
            for old in rule.get("old_ids") or ():
                out[str(old)] = entry
    return out


@lru_cache(maxsize=4)
def _pack_catalog(rules_dir: str) -> dict[str, dict[str, Any]]:
    return _catalog_of(sorted(Path(rules_dir).glob("*.yaml")))


def rule_catalog(rules_dir: str = str(RULES_DIR), extra_dir: Optional[Path] = None
                 ) -> dict[str, dict[str, Any]]:
    """rule ID (current or old) -> {"id": current ID, "component": ...}.

    `extra_dir`: a workspace's approved cluster rules (rules/approved/,
    decision Q9), read after the pack, as the rule pack reads them. Not
    there or empty: the pack's rules only. A pack rule keeps its entry."""
    out = dict(_pack_catalog(str(rules_dir)))
    extra = Path(extra_dir) if extra_dir is not None else None
    if extra is not None and extra.is_dir():
        paths = sorted(p for p in extra.iterdir() if p.suffix in (".yaml", ".yml"))
        for k, v in _catalog_of(paths).items():
            out.setdefault(k, v)
    return out


def approved_dir_for(ws: Path, snap_id: str) -> Path:
    """The approved rules a stored day's verdict ran with: the copy saved
    with the verdict (verdict/config/) when there is one, else the
    workspace's own."""
    from detectors.core import facts
    saved = Path(ws) / "snapshots" / snap_id / "verdict" / "config"
    base = saved if (saved / "cluster.yaml").is_file() else Path(ws)
    return base / facts.APPROVED_RULES_DIR


_ROLE = re.compile(r'\$ROLE_LABEL\s*=\s*"([A-Za-z0-9_-]+)"')


def component_of(rule: Mapping[str, Any]) -> str:
    """The role or component a rule's own question names (not its guards
    or cross-checks): a role (prefill, decode), else gpu, epp, vllm or pool."""
    texts = [str(rule.get("query") or "")]
    texts += [str(v) for v in (rule.get("queries") or {}).values()]
    text = "\n".join(texts)
    roles = sorted(set(_ROLE.findall(text)))
    if roles:
        return "+".join(roles)
    if "DCGM_" in text:
        return "gpu"
    if "llm_d_epp_" in text:
        return "epp"
    if "vllm:" in text:
        return "vllm"
    return "pool"


# --------------------------------------------------------------------------- #
# Watch-only
# --------------------------------------------------------------------------- #


def _watch_only_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SignalError(f"{p} can't be read: {exc}") from exc


def _watch_only_doc(p: Path) -> Mapping[str, Any]:
    try:
        doc = yaml.safe_load(_watch_only_text(p)) or {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise SignalError(f"{p} is not valid YAML{line}") from None
    if not isinstance(doc, Mapping):
        raise SignalError(f"{p} must be a mapping, not a {type(doc).__name__}")
    return doc


def load_watch_only(workspace: Path) -> dict[str, list[dict[str, Any]]]:
    """pool -> [{source, id, why}]. No file: nothing is watch-only."""
    p = Path(workspace) / WATCH_ONLY
    if not p.is_file():
        return {}
    doc = _watch_only_doc(p)
    pools = doc.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise SignalError(f"{p}: pools must be a mapping of pool id to a list")
    out: dict[str, list[dict[str, Any]]] = {}
    for pid, entries in pools.items():
        rows = []
        for i, e in enumerate(entries or []):
            if not isinstance(e, Mapping) or e.get("source") not in SOURCES or not e.get("id") \
                    or not e.get("why"):
                raise SignalError(f"{p}: pools.{pid}[{i}] needs source (one of {SOURCES}), "
                                  "id and why")
            rows.append(dict(e))
        out[str(pid)] = rows
    return out


def load_turned_on(workspace: Path) -> set[str]:
    """The new flag sources the owner turned on (`turned_on` in watch-only.yaml)."""
    p = Path(workspace) / WATCH_ONLY
    if not p.is_file():
        return set()
    doc = _watch_only_doc(p)
    on = doc.get("turned_on") or []
    if not isinstance(on, list) or any(x not in NEW_SOURCES for x in on):
        raise SignalError(f"{p}: turned_on must be a list of {sorted(NEW_SOURCES)}")
    return {str(x) for x in on}


def _watch_reason(watch: Mapping[str, list[dict[str, Any]]], pool: str, source: str,
                  what: str) -> Optional[str]:
    for e in watch.get(pool) or []:
        if e["source"] == source and str(e["id"]) == what:
            return str(e["why"])
    return None


# --------------------------------------------------------------------------- #
# Reading one day's outputs
# --------------------------------------------------------------------------- #


def _rel(workspace: Path, path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(workspace).resolve()).as_posix()
    except ValueError:
        return str(path)


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verdict_inputs(workspace: Path, snap_id: str, pool_id: str) -> dict[str, Path]:
    base = Path(workspace) / "snapshots" / snap_id / "verdict" / pool_id
    return {"rule_pack": base / "rule_pack" / "verdicts.json",
            "peer_group": base / "peer_group" / "findings.json",
            "headroom": state_names.output_file(base / "headroom")}


def _load(path: Path) -> Optional[Any]:
    if not Path(path).is_file():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _signal(*, key: dict[str, Any], what: str, title: Optional[str], level: str,
            snap_id: str, evidence: list[dict[str, str]], watch_why: Optional[str],
            **extra: Any) -> dict[str, Any]:
    watch = level == "watch" or watch_why is not None
    sig = {"fingerprint": fingerprint(key), "key": key, "key_text": key_text(key),
           "source": key["source"], "pool_id": key["pool"], "cluster_id": key["cluster"],
           "snapshot_id": snap_id, "what": what, "title": title, "level": level,
           "watch_only": watch,
           "watch_why": (watch_why if watch_why is not None
                         else "a peer-group watch candidate" if level == "watch" else None),
           "evidence": evidence}
    sig.update(extra)
    return sig


#: Why every signal of a provisional pool-day is watch-only.
PROVISIONAL_WHY = ("the pool ran provisionally that day: its routers' InferencePool "
                   "could not be placed in a pool, so its findings wait for the owner's "
                   "answer (router facts, rule d)")


#: Said in a rule's flag when its drift is from an early baseline.
EARLY_NOTE = ("The baseline it drifted from is early ({early}), so this may only be "
              "a normal day not seen yet; the baseline improves as days come in.")


def rule_pack_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                      cluster_id: str, pool_id: str, watch: Mapping[str, Any]
                      ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(signals, rules not judged: stopped, skipped, not recorded or error)."""
    cat = rule_catalog(extra_dir=approved_dir_for(ws, snap_id))
    out, not_judged = [], []
    for v in doc.get("verdicts") or []:
        level = str(v.get("verdict"))
        rid = str(v.get("id"))
        info = cat.get(rid)
        current = info["id"] if info else rid
        if level not in RULE_LEVELS:
            if level not in ("ok", "info"):
                not_judged.append({"rule": current, "verdict": level,
                                   "why": v.get("error") or v.get("explain")})
            continue
        key = {"source": "rule_pack", "rule": current,
               "component": info["component"] if info else "unknown-rule",
               "pool": pool_id, "cluster": cluster_id}
        tags = list(v.get("tags") or [])
        early = v.get("baseline_early") if v.get("drift_exceeded") else None
        summary = v.get("explain")
        if early:
            # Owner, 2026-12-09: early drift opens findings; the finding says so.
            summary = ((summary + " ") if summary else "") + EARLY_NOTE.format(early=early)
        out.append(_signal(
            key=key, what=current, title=v.get("title"), level=level, snap_id=snap_id,
            evidence=[{"file": _rel(ws, path), "at": f"verdicts[id={rid}]"}],
            watch_why=_watch_reason(watch, pool_id, "rule_pack", current),
            confidence=v.get("confidence"), value=v.get("value_fmt"),
            summary=summary, baseline_early=early, tags=tags, standing_known="standing-known" in tags,
            downgraded=bool(v.get("downgrade_applied")),
            note=(None if info else "this rule is not in the current rule pack"),
            was_named=(rid if rid != current else None)))
    return out, not_judged


def peer_group_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                       cluster_id: str, pool_id: str, watch: Mapping[str, Any]
                       ) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    rows = [("findings", f) for f in doc.get("findings") or []]
    rows += [("watch_candidates", f) for f in doc.get("watch_candidates") or []]
    for listname, f in rows:
        level = str(f.get("verdict") or "").lower() or "unknown"
        if listname == "watch_candidates":
            level = "watch"
        metric = str(f.get("metric"))
        key = {"source": "peer_group", "finding": str(f.get("finding_type")),
               "direction": str(f.get("direction")), "metric": metric,
               "group": str(f.get("group_key")), "pool": pool_id, "cluster": cluster_id}
        fp = fingerprint(key)
        pods = [f["pod"]] if f.get("pod") else list(f.get("pods") or [])
        observed = [e.get("observed") for e in f.get("evidence") or [] if e.get("observed")]
        if fp not in merged:
            merged[fp] = _signal(
                key=key, what=f"{key['finding']} {metric} {key['group']}",
                title=f"{key['finding']} on {metric}, {key['group']} ({key['direction']})",
                level=level, snap_id=snap_id, evidence=[], watch_why=None,
                confidence=f.get("confidence"), summary=observed[0] if observed else None,
                pods=[], findings=0)
        s = merged[fp]
        if _PEER_RANK.get(level, 1) > _PEER_RANK.get(s["level"], 1):
            s["level"] = level      # the strongest level among the merged findings
        s["pods"] = sorted(set(s["pods"]) | set(pods))
        s["findings"] += 1
        s["evidence"].append({"file": _rel(ws, path),
                              "at": f"{listname}[fingerprint={f.get('fingerprint')}]"})
    out = []
    for s in merged.values():
        configured = _watch_reason(watch, pool_id, "peer_group", s["key"]["metric"])
        s["watch_only"] = s["level"] == "watch" or configured is not None
        s["watch_why"] = configured or ("a peer-group watch candidate"
                                        if s["level"] == "watch" else None)
        out.append(s)
    return out


_PEER_RANK = {"watch": 0, "headroom": 1, "incident": 2}


def headroom_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                     cluster_id: str, pool_id: str, watch: Mapping[str, Any]
                     ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(signals, context: suppressed entries, which open no signal)."""
    out = []
    for listname, level in (("entries", "open"), ("dark", "dark")):
        for e in doc.get(listname) or []:
            eid = str(e.get("entry_id"))
            key = {"source": "headroom", "entry": eid, "pool": pool_id, "cluster": cluster_id}
            headline = e.get("headline_unit")
            rec = (e.get("recoverable") or {}).get(headline) if headline else None
            out.append(_signal(
                key=key, what=eid, title=e.get("title"), level=level, snap_id=snap_id,
                evidence=[{"file": _rel(ws, path), "at": f"{listname}[entry_id={eid}]"}],
                watch_why=_watch_reason(watch, pool_id, "headroom", eid),
                tier=e.get("tier"), status=e.get("status"),
                value=({"unit": headline, **rec} if isinstance(rec, Mapping) else None),
                summary=e.get("detection") or e.get("tier_reason")))
    context = [{"entry": str(e.get("entry_id")), "status": e.get("status"),
                "why": e.get("suppressed_reason"),
                "evidence": {"file": _rel(ws, path), "at": f"suppressed[entry_id={e.get('entry_id')}]"}}
               for e in doc.get("suppressed") or []]
    return out, context


def goal_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                 cluster_id: str, pool_id: str, watch: Mapping[str, Any]
                 ) -> list[dict[str, Any]]:
    out = []
    for g in ((doc.get("pools") or {}).get(pool_id) or {}).get("goals") or []:
        if g.get("result") != "missed":
            continue
        key = {"source": "goal", "goal": str(g["id"]), "pool": pool_id, "cluster": cluster_id}
        summary = f"{g.get('value_text')} against a target of {g.get('target')}"
        busy_missed = [k for k, b in sorted((g.get("sets") or {}).items())
                       if b.get("result") == "missed"]
        if busy_missed:
            # missed over the day and in busy periods: one flag, with the busy figures
            from ascender import goals as goalmod
            summary += "; " + "; ".join(goalmod.set_words(k, g["sets"][k]) for k in busy_missed)
        out.append(_signal(
            key=key, what=str(g["id"]), title=g.get("what"), level="missed", snap_id=snap_id,
            evidence=[{"file": _rel(ws, path), "at": f"pools.{pool_id}.goals[id={g['id']}]"}],
            watch_why=_watch_reason(watch, pool_id, "goal", str(g["id"])),
            goal=str(g["id"]), value=g.get("value"), target=g.get("target"),
            summary=summary))
    return out


def busy_goal_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                      cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                      turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per goal and busy window set missed there while the day
    was not missed. A day missed too is the goal flag's (it gets the busy
    figures); a pool busy most of the day raises none (the day covers it)."""
    from ascender import busy as busymod, goals as goalmod
    new_why = None if "busy" in set(turned_on) else NEW_SOURCES["busy"]
    busy_file = _rel(ws, busymod.path_for(ws, snap_id))
    out = []
    for g in ((doc.get("pools") or {}).get(pool_id) or {}).get("goals") or []:
        if g.get("result") == "missed":
            continue
        for set_name, b in sorted((g.get("sets") or {}).items()):
            if b.get("result") != "missed" or b.get("busy_most_of_day"):
                continue
            key = {"source": "busy", "goal": str(g["id"]), "set": set_name, "pool": pool_id,
                   "cluster": cluster_id}
            out.append(_signal(
                key=key, what=f"{g['id']} {set_name}", title=g.get("what"), level="missed",
                snap_id=snap_id,
                evidence=[{"file": _rel(ws, path),
                           "at": f"pools.{pool_id}.goals[id={g['id']}].sets.{set_name}"},
                          {"file": busy_file, "at": f"pools.{pool_id}.sets.{set_name}"}],
                watch_why=_watch_reason(watch, pool_id, "busy", str(g["id"])) or new_why,
                goal=str(g["id"]), set=set_name, value=b.get("value"), target=g.get("target"),
                windows=[w.get("id") for w in b.get("per_window") or []],
                summary=goalmod.day_and_busy_words(dict(g, sets={set_name: b}))))
    return out


def busy_rule_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                      cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                      turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per rule the busy rules pass flags (verdict/busy-rules.json)."""
    from ascender import busy as busymod
    new_why = None if "busy" in set(turned_on) else NEW_SOURCES["busy"]
    busy_file = _rel(ws, busymod.path_for(ws, snap_id))
    out = []
    for f in ((doc.get("pools") or {}).get(pool_id) or {}).get("flags") or []:
        key = {"source": "busy", "rule": str(f["rule"]), "component": str(f["component"]),
               "set": "pressure", "pool": pool_id, "cluster": cluster_id}
        out.append(_signal(
            key=key, what=f"{f['rule']} pressure", title=f.get("title"),
            level=str(f.get("level") or "warn"), snap_id=snap_id,
            evidence=[{"file": _rel(ws, path), "at": f"pools.{pool_id}.rules.{f['rule']}"},
                      {"file": busy_file, "at": f"pools.{pool_id}.sets.pressure"}],
            watch_why=_watch_reason(watch, pool_id, "busy", str(f["rule"])) or new_why,
            rule=str(f["rule"]), set="pressure", value=f.get("value"),
            windows=list(f.get("windows") or []), summary=f.get("summary")))
    return out


def _over_words(t: Mapping[str, Any]) -> str:
    share = (t.get("over_limits") or {}).get("share")
    if not isinstance(share, (int, float)):
        return ""
    return f"; together {share:.0%} of the day's error budget over the limits"


def slo_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per goal tier with a missed window (kind window) and per
    goal tier over its error budget (kind budget). Missed windows signal
    only when, together, they went over their limits by the goal's
    `window_overage` of the day's error budget (ascender/slo.py
    `over_limits`; a goals.json from before it has none, and signals)."""
    out = []
    new_why = None if "slo" in set(turned_on) else NEW_SOURCES["slo"]
    for g in ((doc.get("pools") or {}).get(pool_id) or {}).get("goals") or []:
        block = g.get("slo") or {}
        for tier, t in sorted((block.get("tiers") or {}).items()):
            name = "the pool" if tier == "all" else f"tier {tier}"
            at = f"pools.{pool_id}.goals[id={g['id']}].slo.tiers.{tier}"
            found = []
            if t.get("result") == "missed" and \
                    (t.get("over_limits") or {}).get("opens_finding", True):
                w = t.get("worst") or {}
                found.append(("window", t.get("windows_missed"),
                              f"{t.get('windows_missed')} of {len(t.get('windows') or [])} "
                              f"{block.get('window')} windows missed for {name} (worst "
                              f"{w.get('start')} UTC: {(w.get('share') or 0):.2%} of "
                              f"{(w.get('requests') or 0):g} requests over target "
                              f"{t.get('target')}, "
                              f"burn {(w.get('burn') or 0):.2f})" + _over_words(t)))
            p = t.get("period") or {}
            if p.get("result") == "over":
                found.append(("budget", p.get("budget_used"),
                              f"{name} used {p.get('budget_used'):.0%} of its "
                              f"{block.get('budget_days')}-day error budget ({p.get('from')} "
                              f"to {p.get('to')}, target {t.get('target')})"))
            for kind, value, summary in found:
                key = {"source": "slo", "goal": str(g["id"]), "tier": str(tier), "kind": kind,
                       "pool": pool_id, "cluster": cluster_id}
                out.append(_signal(
                    key=key, what=f"{g['id']} {tier} {kind}", title=g.get("what"),
                    level="missed", snap_id=snap_id,
                    evidence=[{"file": _rel(ws, path), "at": at}],
                    watch_why=_watch_reason(watch, pool_id, "slo", str(g["id"])) or new_why,
                    goal=str(g["id"]), tier=str(tier), kind=kind, value=value,
                    target=t.get("target"), summary=summary))
    return out


def shape_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                  cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                  turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per shape change that fires (2 days in a row outside its band)."""
    from ascender import shape
    new_why = None if "shape" in set(turned_on) else NEW_SOURCES["shape"]
    out = []
    for f in shape.fires(doc):
        if f["pool"] != pool_id:
            continue
        key = {"source": "shape", "dimension": f["dimension"], "part": f["part"],
               "pool": pool_id, "cluster": cluster_id}
        name = f"{f['dimension']} {f['part']}"
        out.append(_signal(
            key=key, what=name, title=f"The workload's {name} moved away from its normal",
            level="changed", snap_id=snap_id,
            evidence=[{"file": _rel(ws, path),
                       "at": f"pools.{pool_id}.compare.dimensions.{f['dimension']}.parts."
                             f"{f['part']}"}],
            watch_why=_watch_reason(watch, pool_id, "shape", f["dimension"]) or new_why,
            dimension=f["dimension"], part=f["part"], value=f["row"].get("value"),
            normal=f["row"].get("normal"), summary=shape._row_text(f)))
    return out


def tier_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                 cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                 turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per kind + higher tier + measure that the tier check flags."""
    from ascender import tiers
    new_why = None if "tiers" in set(turned_on) else NEW_SOURCES["tiers"]
    out = []
    for h in tiers.fires(doc):
        if h["pool"] != pool_id:
            continue
        f = h["finding"]
        key = {"source": "tiers", "kind": f["kind"], "tier": f["tier"], "measure": f["measure"],
               "pool": pool_id, "cluster": cluster_id}
        words = tiers.WORDS.get(f["measure"], f["measure"])
        title = (f"Priority tier {f['tier']} was squeezed at busy moments ({words})"
                 if f["kind"] == "squeezed" else
                 f"Priority tier {f['tier']} was over its {words} target at busy moments")
        value = ((f.get("slowdown") or {}).get(f["tier"]) if f["kind"] == "squeezed"
                 else f.get("share_over"))
        out.append(_signal(
            key=key, what=f"tier {f['tier']} {f['kind']} ({words})", title=title,
            level="changed" if f["kind"] == "squeezed" else "missed", snap_id=snap_id,
            evidence=[{"file": _rel(ws, path), "at": f"pools.{pool_id}.findings"}],
            watch_why=_watch_reason(watch, pool_id, "tiers", f["kind"]) or new_why,
            kind=f["kind"], tier=f["tier"], measure=f["measure"], value=value,
            levels=f.get("levels"), cause=(f.get("cause") or {}).get("kind"),
            summary=tiers.finding_text(f, h["moment"])))
    return out


def stall_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                  cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                  turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per kind (stall or restart) + role that the stall check
    flags. A stall is an incident, a restart alone a warning."""
    from ascender import stalls
    new_why = None if "stalls" in set(turned_on) else NEW_SOURCES["stalls"]
    out = []
    for h in stalls.fires(doc):
        if h["pool"] != pool_id:
            continue
        key = {"source": "stalls", "kind": h["kind"], "role": h["role"], "pool": pool_id,
               "cluster": cluster_id}
        ev = h["event"]
        title = (f"A {h['role']} server stalled while it held requests" if h["kind"] == "stall"
                 else f"A {h['role']} server restarted with no warning")
        out.append(_signal(
            key=key, what=f"{h['kind']} {h['role']}", title=title,
            level="incident" if h["kind"] == "stall" else "warn", snap_id=snap_id,
            evidence=[{"file": _rel(ws, path), "at": f"pools.{pool_id}.events"}],
            watch_why=_watch_reason(watch, pool_id, "stalls", h["kind"]) or new_why,
            kind=h["kind"], role=h["role"], value=ev.get("minutes"),
            pods=sorted({str(e["pod"]) for e in h["events"] if e.get("pod")}),
            windows=h["events"], scope=ev.get("scope"),
            summary=stalls.fire_text(h)))
    return out


def router_signals(doc: Mapping[str, Any], *, ws: Path, path: Path, snap_id: str,
                   cluster_id: str, pool_id: str, watch: Mapping[str, Any],
                   turned_on: Iterable[str] = ()) -> list[dict[str, Any]]:
    """One signal per kind the router check flags that day (every rough
    takeover of that kind is in its evidence)."""
    from ascender import routers
    new_why = None if "routers" in set(turned_on) else NEW_SOURCES["routers"]
    out = []
    for f in routers.fires(doc):
        if f["pool"] != pool_id:
            continue
        key = {"source": "routers", "kind": f["kind"], "pool": pool_id, "cluster": cluster_id}
        at = (f"pools.{pool_id}.takeovers" if f["kind"] in routers.TAKEOVER_CHECKS
              else f"pools.{pool_id}.checks.{f['kind'].replace('-', '_')}")
        out.append(_signal(
            key=key, what=f"routers {f['kind']}", title=routers.WORDS[f["kind"]].capitalize(),
            level="changed", snap_id=snap_id,
            evidence=[{"file": _rel(ws, path), "at": at}],
            watch_why=_watch_reason(watch, pool_id, "routers", f["kind"]) or new_why,
            kind=f["kind"], value=len(f["items"]),
            routers=sorted({r for i in f["items"] for r in (i.get("from"), i.get("to"),
                                                              *(i.get("routers") or ())) if r}),
            summary=routers.fire_text(f)))
    return out


#: Why a role's room flag only watches, from the pool's waste goal.
ROOM_FIXED_WHY = ("the pool's waste goal says `servers: fixed` (objective.yaml): its number "
                  "of servers may not change, so room at the busiest time is only watched")
ROOM_SPARE_WHY = ("the pool's waste goal keeps spare (keep_spare in objective.yaml) every "
                  "server the role could lose, so room at the busiest time is only watched")


def _pool_wastes(ws: Path) -> dict[str, Optional[dict[str, Any]]]:
    """pool -> its waste key (waste_key.waste), from objective.yaml. {} when
    the file is missing or can't be read (`objective check` names it)."""
    from ascender import waste_key
    path = Path(ws) / "objective.yaml"
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    return {str(pid): waste_key.waste(p)
            for pid, p in (pools.items() if isinstance(pools, Mapping) else ())}


def _room_watch_why(waste: Optional[Mapping[str, Any]], role: str, servers: Any
                    ) -> Optional[str]:
    """Why a role with room only watches, from the pool's waste key, or None.
    Like the "one server fewer" lead (ascender/sim/capacity.py leads_for)."""
    from ascender import room, waste_key
    if not waste:
        return None
    if waste.get("servers") == waste_key.WASTE_SERVERS[1]:
        return ROOM_FIXED_WHY
    spare = waste.get("keep_spare") or 0
    if isinstance(spare, Mapping):
        spare = sum(spare.values()) if role == room.ALL else int(spare.get(role, 0))
    if spare and isinstance(servers, int) and spare + 1 >= servers:
        return ROOM_SPARE_WHY
    return None


def room_signals(doc: Mapping[str, Any], *, snap_id: str, cluster_id: str, pool_id: str,
                 watch: Mapping[str, Any], waste: Optional[Mapping[str, Any]] = None
                 ) -> list[dict[str, Any]]:
    """One signal per role of the pool with room at its busiest time, from
    the room check's answer for the day (room.find_day). `no room` and
    `can't tell` raise none. `waste`: the pool's waste key, or None."""
    from ascender import room
    p = (doc.get("pools") or {}).get(pool_id) or {}
    files = list(p.get("files") or [])
    out = []
    for role, a in sorted((p.get("roles") or {}).items()):
        if a.get("answer") != room.ROOM:
            continue
        who = "All servers" if role == room.ALL else f"{role.capitalize()} servers"
        key = {"source": "room", "role": role, "pool": pool_id, "cluster": cluster_id}
        out.append(_signal(
            key=key, what=f"room {role}",
            title=f"{who} have room for one fewer at their busiest time",
            level="open", snap_id=snap_id,
            evidence=[{"file": f, "at": f"room {pool_id} {role}"} for f in files],
            watch_why=(_watch_reason(watch, pool_id, "room", role)
                       or _room_watch_why(waste, role, a.get("servers"))),
            role=role, value=a.get("servers"), window=a.get("window"),
            numbers=a.get("numbers"), summary=room.role_words(role, a)))
    return out


def _room_day(ws: Path, snap_id: str, cluster: scope.Cluster
              ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the room check for the day, or None, and why it could not run)."""
    from ascender import room
    try:
        return room.find_day(ws, snap_id, cluster=cluster), None
    except (OSError, ValueError, KeyError) as exc:   # RoomError, ScopeError are ValueErrors
        return None, f"the room check could not run: {exc}"


# --------------------------------------------------------------------------- #
# One day
# --------------------------------------------------------------------------- #


def build(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None
          ) -> dict[str, Any]:
    """Every signal of one day, from its verdict of record. A day with no
    verdict of record has no signals: SignalError."""
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    watch = load_watch_only(ws)
    turned_on = load_turned_on(ws)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "read_from": "verdict",
                           "inputs": {}, "pools": {}, "signals": [], "context": []}
    summary = _load(ws / "snapshots" / snap_id / "verdict" / "summary.json")
    if summary is None:
        raise SignalError(f"{snap_id} has no verdict of record "
                          f"(snapshots/{snap_id}/verdict/summary.json)")
    goals_path = ws / "snapshots" / snap_id / "verdict" / "goals.json"
    goals_doc = _load(goals_path)
    shape_path = ws / "snapshots" / snap_id / "verdict" / "shape.json"
    shape_doc = _load(shape_path)
    tiers_path = ws / "snapshots" / snap_id / "verdict" / "tiers.json"
    tiers_doc = _load(tiers_path)
    stalls_path = ws / "snapshots" / snap_id / "verdict" / "stalls.json"
    stalls_doc = _load(stalls_path)
    routers_path = ws / "snapshots" / snap_id / "verdict" / "routers.json"
    routers_doc = _load(routers_path)
    busy_rules_path = ws / "snapshots" / snap_id / "verdict" / "busy-rules.json"
    busy_rules_doc = _load(busy_rules_path)
    room_doc, room_why = _room_day(ws, snap_id, cluster)
    wastes = _pool_wastes(ws)
    signals: list[dict[str, Any]] = []
    for pid in cluster.pool_ids():
        paths = verdict_inputs(ws, snap_id, pid)
        pinfo: dict[str, Any] = {"inputs": {}, "not_judged": []}
        p = (summary.get("pools") or {}).get(pid) or {}
        pinfo["traffic_status"] = p.get("traffic_status")
        pinfo["epp_rules_stopped"] = p.get("epp_rules_stopped")
        pinfo["epps_in_use"] = p.get("epps_in_use")
        if p.get("traffic_provisional"):
            pinfo["traffic_provisional"] = True
        first = len(signals)
        if p.get("onboarding"):
            # No detector ran for a pool still onboarding (ascender.pool_state):
            # nothing to read, and nothing of it may open a case.
            pinfo["onboarding"] = (p["onboarding"] or {}).get("why") or "onboarding"
            doc["pools"][pid] = pinfo
            continue
        for tool in TOOLS:
            path = paths[tool]
            body = _load(path)
            if body is None:
                pinfo["inputs"][tool] = {"file": _rel(ws, path), "missing": True}
                pinfo["not_judged"].append({"tool": tool, "why": f"no output at {_rel(ws, path)}"})
                continue
            pinfo["inputs"][tool] = {"file": _rel(ws, path), "sha256": _sha256(path)}
            kw = dict(ws=ws, path=path, snap_id=snap_id, cluster_id=cluster.cluster_id,
                      pool_id=pid, watch=watch)
            if tool == "rule_pack":
                got, nj = rule_pack_signals(body, **kw)
                pinfo["not_judged"] += nj
            elif tool == "peer_group":
                got = peer_group_signals(body, **kw)
            else:
                got, ctx = headroom_signals(body, **kw)
                doc["context"] += [dict(c, pool_id=pid) for c in ctx]
            signals += got
        if goals_doc is not None:
            pinfo["inputs"]["goals"] = {"file": _rel(ws, goals_path), "sha256": _sha256(goals_path)}
            signals += goal_signals(goals_doc, ws=ws, path=goals_path, snap_id=snap_id,
                                    cluster_id=cluster.cluster_id, pool_id=pid, watch=watch)
            signals += slo_signals(goals_doc, ws=ws, path=goals_path, snap_id=snap_id,
                                   cluster_id=cluster.cluster_id, pool_id=pid, watch=watch,
                                   turned_on=turned_on)
            signals += busy_goal_signals(goals_doc, ws=ws, path=goals_path, snap_id=snap_id,
                                         cluster_id=cluster.cluster_id, pool_id=pid,
                                         watch=watch, turned_on=turned_on)
        else:
            pinfo["inputs"]["goals"] = {"file": _rel(ws, goals_path), "missing": True}
        if shape_doc is not None:
            pinfo["inputs"]["shape"] = {"file": _rel(ws, shape_path), "sha256": _sha256(shape_path)}
            signals += shape_signals(shape_doc, ws=ws, path=shape_path, snap_id=snap_id,
                                     cluster_id=cluster.cluster_id, pool_id=pid, watch=watch,
                                     turned_on=turned_on)
        else:
            pinfo["inputs"]["shape"] = {"file": _rel(ws, shape_path), "missing": True}
        if tiers_doc is not None:
            pinfo["inputs"]["tiers"] = {"file": _rel(ws, tiers_path), "sha256": _sha256(tiers_path)}
            signals += tier_signals(tiers_doc, ws=ws, path=tiers_path, snap_id=snap_id,
                                    cluster_id=cluster.cluster_id, pool_id=pid, watch=watch,
                                    turned_on=turned_on)
        else:
            pinfo["inputs"]["tiers"] = {"file": _rel(ws, tiers_path), "missing": True}
        if stalls_doc is not None:
            pinfo["inputs"]["stalls"] = {"file": _rel(ws, stalls_path),
                                         "sha256": _sha256(stalls_path)}
            signals += stall_signals(stalls_doc, ws=ws, path=stalls_path, snap_id=snap_id,
                                     cluster_id=cluster.cluster_id, pool_id=pid, watch=watch,
                                     turned_on=turned_on)
        else:
            pinfo["inputs"]["stalls"] = {"file": _rel(ws, stalls_path), "missing": True}
        if routers_doc is not None:
            pinfo["inputs"]["routers"] = {"file": _rel(ws, routers_path),
                                          "sha256": _sha256(routers_path)}
            signals += router_signals(routers_doc, ws=ws, path=routers_path, snap_id=snap_id,
                                      cluster_id=cluster.cluster_id, pool_id=pid, watch=watch,
                                      turned_on=turned_on)
        else:
            pinfo["inputs"]["routers"] = {"file": _rel(ws, routers_path), "missing": True}
        if busy_rules_doc is not None and pid in (busy_rules_doc.get("pools") or {}):
            # only when the owner ran the busy rules pass (ascender busy rules)
            pinfo["inputs"]["busy_rules"] = {"file": _rel(ws, busy_rules_path),
                                             "sha256": _sha256(busy_rules_path)}
            signals += busy_rule_signals(busy_rules_doc, ws=ws, path=busy_rules_path,
                                         snap_id=snap_id, cluster_id=cluster.cluster_id,
                                         pool_id=pid, watch=watch, turned_on=turned_on)
        if room_doc is None:
            pinfo["inputs"]["room"] = {"check": "ascender room", "why": room_why}
        else:
            rp = (room_doc.get("pools") or {}).get(pid) or {}
            pinfo["inputs"]["room"] = {"check": "ascender room", "files": rp.get("files") or []}
            if rp.get("why"):
                pinfo["inputs"]["room"]["why"] = rp["why"]
            signals += room_signals(room_doc, snap_id=snap_id, cluster_id=cluster.cluster_id,
                                    pool_id=pid, watch=watch, waste=wastes.get(pid))
        if p.get("traffic_provisional"):
            # The pool ran on routers whose InferencePool could not be placed
            # (core.traffic, rule d): nothing it found that day opens a case.
            for sig in signals[first:]:
                if not sig.get("watch_only"):
                    sig["watch_only"] = True
                    sig["watch_why"] = PROVISIONAL_WHY
        doc["pools"][pid] = pinfo
    doc["signals"] = sorted(signals, key=lambda s: (s["pool_id"], s["source"], s["fingerprint"]))
    return doc


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / SIGNALS_DIR / f"{snap_id}.json"


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """signals/<snap-id>.json. The same content leaves the file as it is."""
    path = path_for(workspace, str(doc["snapshot_id"]))
    text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return path
    return files.atomic_write_text(path, text)


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    return _load(path_for(workspace, snap_id))


def opens_case(sig: Mapping[str, Any]) -> bool:
    return not sig.get("watch_only")


def by_fingerprint(signals: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {s["fingerprint"]: s for s in signals}
