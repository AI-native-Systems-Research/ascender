"""Edits to objective.yaml put a rule-fitting review in the inbox (plan Phase 5).

objective.yaml (each pool's goals and priorities) is the owner's file and is
not in a snapshot, so it is compared with the copy kept the last time it was
looked at, in `changes/objective-seen.json`. That file is apart from the
day files (changes/<day>.json), which stay the same for the same snapshots.

On each run of the change check:

    no objective.yaml        not known; nothing is kept or raised
    no copy kept yet         first seen: the copy is kept; nothing to compare
    the same bytes           nothing to do
    different                for each declared pool whose goals, priorities,
                             constraints or allowed changes differ (or every
                             pool with goals, when the file's status changed),
                             the rule-fitting review onboarding makes
                             (ascender.rules.onboard.review_objective): which
                             rules read each goal's metric and are on in the
                             current fit, how each rule counts by the pool's
                             priorities, and levels that disagree with a goal.
                             One inbox item (kind `objective-change`), then the
                             copy is updated.
    only removed goals       no question for that pool (why_quiet): the fit
    or notes                 comes from the metrics, not the goals, so a refit
                             would come out the same. Unless a rule on in the
                             current fit reads a removed goal's metric: then
                             it is asked, as that rule may be one to turn off.
                             The reason is printed and kept in the copy.

A change that only touches a pool cluster.yaml does not declare is listed but
not reviewed. Nothing is fitted or written in rules/: to draft a new fit the
owner (or the agent) runs `ascender rules onboard --pool P`.

Safe to run twice: the item's ID comes from the new file's sha256, it is
written before the copy is updated, and the inbox writes an item once.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import inbox
from detectors.core import files, scope

FILE = "objective.yaml"
SEEN = Path("changes") / "objective-seen.json"
SCHEMA = "objective-seen/1"
KIND = "objective-change"
FIRST = "first seen; nothing to compare with"
SAME = "the same as last seen"
CHANGED = "changed"
SECTIONS = ("priorities", "goals", "constraints", "changes_allowed", "notes")
CHOICES = [
    {"choice": "refit", "means": "draft a new fit with the new goals: `ascender rules onboard "
                                 "--pool <pool>` (a draft; you copy it into rules/fitted.yaml)"},
    {"choice": "keep", "means": "the current fit still serves the new goals"},
    {"choice": "say", "means": "something else; write it in note"},
]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_seen(ws: Path) -> Optional[dict[str, Any]]:
    p = Path(ws) / SEEN
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and doc.get("schema") == SCHEMA else None


def _goals(sec: Mapping[str, Any]) -> dict[str, Any]:
    out = {}
    for i, g in enumerate(sec.get("goals") or []):
        gid = str(g.get("id") if isinstance(g, Mapping) and g.get("id") else f"#{i + 1}")
        out[gid] = g
    return out


def pool_diff(was: Optional[Mapping[str, Any]], now: Optional[Mapping[str, Any]]
              ) -> dict[str, Any]:
    """What changed in one pool's section: {} when nothing."""
    if was == now:
        return {}
    if was is None:
        return {"section": "added"}
    if now is None:
        return {"section": "removed"}
    out: dict[str, Any] = {}
    for k in SECTIONS:
        if k == "goals":
            a, b = _goals(was), _goals(now)
            g = {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)),
                 "changed": sorted(k2 for k2 in set(a) & set(b) if a[k2] != b[k2])}
            if any(g.values()):
                out["goals"] = g
        elif was.get(k) != now.get(k):
            out[k] = {"was": was.get(k), "now": now.get(k)}
    # A section added or dropped is already listed above, not again here.
    others = sorted(k for k in set(was) | set(now)
                    if k not in SECTIONS and was.get(k) != now.get(k))
    if others:
        out["other_keys"] = others
    return out


def _current_fit(ws: Path, pool_id: str) -> tuple[dict[str, Any], Optional[str]]:
    p = Path(ws) / "rules" / "fitted.yaml"
    if not p.is_file():
        return {}, "there is no rules/fitted.yaml yet, so no rule is counted as on"
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        rules = ((doc.get("pools") or {}).get(pool_id) or {}).get("rules")
    except (yaml.YAMLError, AttributeError) as exc:
        return {}, f"rules/fitted.yaml can't be read: {exc}"
    if not isinstance(rules, Mapping):
        return {}, f"rules/fitted.yaml has no fit for pool {pool_id}"
    return dict(rules), None


def why_quiet(ws: Path, pool_id: str, d: Mapping[str, Any],
              was: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Why a pool's change needs no question, or None when it does.

    The fit (which rules are on, their levels) comes from the metrics alone,
    never from the goals (rules/onboard.py), so a refit after a goal is only
    removed comes out the same. Quiet when the only changes are removed goals
    and the notes text, and no rule on in the current fit reads a removed
    goal's metric (that rule may now be one to turn off: still asked)."""
    if not d or set(d) - {"goals", "notes"}:
        return None
    g = d.get("goals") or {}
    if g.get("added") or g.get("changed"):
        return None
    removed = list(g.get("removed") or [])
    if removed:
        from ascender.rules import library, onboard
        old = _goals(was or {})
        mine = set().union(*(onboard._goal_metrics(old.get(gid) or {}) for gid in removed))
        fit, _ = _current_fit(ws, pool_id)
        on = sorted(rid for rid, r in library.load().rules.items()
                    if fit.get(rid, {}).get("state") == "on"
                    and any(onboard._base(m) in mine for m in r.needs))
        if on:
            return None
    what = []
    if removed:
        what.append(f"goal{'s' if len(removed) > 1 else ''} {', '.join(removed)} removed, "
                    "and no rule that is on reads "
                    + ("their metrics" if len(removed) > 1 else "its metric"))
    if "notes" in d:
        what.append("notes changed")
    return "; ".join(what) + ". A refit would come out the same: no question"


def review(ws: Path, pool_id: str) -> dict[str, Any]:
    """The rule-fitting review of one pool against the current objective."""
    from ascender.rules import library, onboard
    fit, why = _current_fit(ws, pool_id)
    out = onboard.review_objective(ws, pool_id, library.load(), fit)
    if why:
        out["notes"] = [why] + list(out.get("notes") or [])
    return out


def check(ws: Path, *, day: str, cluster: scope.Cluster, at: Optional[str] = None
          ) -> dict[str, Any]:
    """Compare objective.yaml with the copy last seen. Returns {status,
    why?, pools: {pool: diff}, not_declared: [...], item?}."""
    ws = Path(ws)
    p = ws / FILE
    if not p.is_file():
        return {"status": "not known: objective.yaml is missing", "pools": {}}
    data = p.read_bytes()
    sha = _sha(data)
    try:
        doc = yaml.safe_load(data.decode("utf-8")) or {}
        if not isinstance(doc, Mapping):
            raise ValueError("not a mapping")
    except (yaml.YAMLError, UnicodeDecodeError, ValueError) as exc:
        return {"status": f"not known: objective.yaml can't be read ({exc})", "pools": {},
                "sha256": sha}
    seen = read_seen(ws)
    if seen is not None and seen.get("sha256") == sha:
        return {"status": SAME, "since": seen.get("seen_on"), "pools": {}, "sha256": sha}
    keep = {"schema": SCHEMA, "sha256": sha, "seen_on": day, "doc": json.loads(json.dumps(
        doc, default=str))}
    if seen is None:
        _write_seen(ws, keep)
        return {"status": FIRST, "pools": {}, "sha256": sha}
    old = seen.get("doc") or {}
    was_p, now_p = old.get("pools") or {}, doc.get("pools") or {}
    diffs = {pid: d for pid in sorted(set(was_p) | set(now_p))
             if (d := pool_diff(was_p.get(pid), now_p.get(pid)))}
    status_changed = old.get("status") != doc.get("status")
    if status_changed:
        for pid in sorted(now_p):
            diffs.setdefault(pid, {})["file_status"] = {"was": old.get("status"),
                                                        "now": doc.get("status")}
    declared = set(cluster.pool_ids())
    res: dict[str, Any] = {"status": CHANGED, "was_seen_on": seen.get("seen_on"),
                           "sha256": sha, "was_sha256": seen.get("sha256"),
                           "pools": diffs,
                           "not_declared": sorted(set(diffs) - declared)}
    quiet = {pid: why for pid in sorted(set(diffs) & declared)
             if (why := why_quiet(ws, pid, diffs[pid], was_p.get(pid)))}
    if quiet:
        res["quiet"] = quiet
        keep["quiet"] = quiet
    if set(diffs) - set(quiet):
        # a quiet pool is listed with its reason, never reviewed or asked
        reviews = {pid: review(ws, pid) for pid in sorted((set(diffs) & declared) - set(quiet))
                   if (diffs[pid].get("section") != "removed")}
        res["reviews"] = reviews
        it = item(res, day, cluster.cluster_id)
        path, _ = inbox.write_item(ws, day=day, kind=KIND, key=it["key"], title=it["title"],
                                   body=it["body"], choices=it["choices"],
                                   cluster_id=it["cluster_id"], pool_id=it["pool_id"],
                                   refs=it["refs"], created_by="ascender changes", at=at)
        res["item"] = {"item_id": inbox.item_id(day, KIND, it["key"]),
                       "path": Path(path).relative_to(ws).as_posix(), "title": it["title"]}
        keep["item_id"] = res["item"]["item_id"]
    _write_seen(ws, keep)
    return res


def _write_seen(ws: Path, doc: Mapping[str, Any]) -> None:
    files.atomic_write_text(Path(ws) / SEEN, json.dumps(doc, indent=1, sort_keys=True) + "\n")


def _what(d: Mapping[str, Any]) -> list[str]:
    out = []
    if d.get("section"):
        out.append(f"its section was {d['section']}")
    if d.get("file_status"):
        out.append(f"the file's status went from {d['file_status']['was']!r} to "
                   f"{d['file_status']['now']!r}")
    g = d.get("goals") or {}
    for k in ("added", "removed", "changed"):
        if g.get(k):
            out.append(f"goals {k}: {', '.join(g[k])}")
    for k in SECTIONS:
        if k != "goals" and k in d:
            out.append(f"{k}: {json.dumps(d[k]['was'])} -> {json.dumps(d[k]['now'])}")
    if d.get("other_keys"):
        out.append(f"other keys changed: {', '.join(d['other_keys'])}")
    return out


def item(res: Mapping[str, Any], day: str, cluster_id: str) -> dict[str, Any]:
    quiet = res.get("quiet") or {}
    pools = sorted(set(res["pools"]) - set(quiet))
    lines = [f"objective.yaml changed since {res.get('was_seen_on')} (seen on {day}).", ""]
    for pid in pools:
        lines.append(f"- pool `{pid}`: " + "; ".join(_what(res["pools"][pid])))
    for pid, why in sorted(quiet.items()):
        lines.append(f"- pool `{pid}`: {why}")
    for pid in res.get("not_declared") or []:
        lines.append(f"- pool `{pid}` is not declared in cluster.yaml: not reviewed")
    for pid, r in sorted((res.get("reviews") or {}).items()):
        lines += ["", f"Rule-fitting review for pool `{pid}` (the current fit against the new "
                  "goals):", ""]
        if r.get("priorities"):
            lines.append(f"- priorities, most important first: {', '.join(r['priorities'])}")
        for g in r.get("goals") or []:
            on = g.get("rules_on") or []
            reads = g.get("rules_reading_its_metric") or []
            lines.append(f"- goal `{g.get('id')}` ({g.get('target')}): read by "
                         f"{', '.join(reads) or 'no rule'}; on in the current fit: "
                         f"{', '.join(on) or 'none'}")
        for n in r.get("notes") or []:
            lines.append(f"- note: {n}")
    lines += ["", "Nothing was fitted and nothing in rules/ was written. To draft a fit with "
              "the new goals, run `ascender rules onboard --pool <pool>`; it is a draft until "
              "you copy it into rules/fitted.yaml."]
    return {"key": [res["sha256"][:16]], "title": f"objective.yaml changed ({day}): review "
            "the rule fit for " + ", ".join(pools), "body": "\n".join(lines),
            "choices": CHOICES, "cluster_id": cluster_id,
            "pool_id": pools[0] if len(pools) == 1 else "_cluster",
            "refs": [FILE, SEEN.as_posix()]}


def lines(res: Mapping[str, Any]) -> list[str]:
    out = [f"  objective.yaml: {res['status']}"
           + (f" (since {res['since']})" if res.get("since") else "")]
    if res.get("pools"):
        out[0] += ": " + ", ".join(sorted(res["pools"]))
    for pid, why in sorted((res.get("quiet") or {}).items()):
        out.append(f"  objective.yaml: pool {pid}: {why}")
    if res.get("item"):
        out.append(f"  inbox (in inbox): {res['item']['title']}")
    return out
