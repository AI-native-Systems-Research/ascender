"""What the case pages show, read fresh from the workspace on every call.

No HTML here (ascender.ui.api turns this into JSON) and no writes. Cases
are read with the same reader as `ascender cases` (store.LocalWorkQueue),
inbox items with ascender.inbox, goal priorities with store.goal_priorities,
so there is one way to read a case.

Each finding's path, its buttons and its go cards come from the map
(`guide.build_map`, the same data as `ascender map --json`), never from a
second copy of its logic here (findings guide design, owner 2026-11-25).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import guide, inbox, plain
from ascender.cases import leads as leads_mod, measured, numbers, store
from ascender.ui import lists

#: A case ID as it may appear in a link. Anything else is refused before a
#: path is built from it.
CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
#: Fields later stages fill, in the order the Ledger section shows them.
LEDGER_FIELDS = ("plan", "rung", "approvals", "launches", "cost", "predicted_gain",
                 "side_effects_to_watch", "measured_gain", "side_effects_seen", "verdict",
                 "conditions", "evidence_links", "workaround", "hand_score", "draft",
                 "answer", "supplied_facts", "blind_spots", "checkouts", "due", "stale",
                 "stale_history", "baseline_history", "rung3", "rung3_history")
MAX_VIEW_BYTES = 512 * 1024
#: The folders whose file names, sizes and times make the page's change
#: fingerprint (`fingerprint`).
FINGERPRINT_DIRS = ("cases", "inbox", "guide/requests")
#: The files and folders whose names, sizes and times make the Configuration
#: view's fingerprint (`config_fingerprint`): what it shows, and the
#: workspace's events, where the standing rule is turned on and off.
CONFIG_FINGERPRINT = ("cluster.yaml", "objective.yaml", "rules", "baselines", "events.jsonl",
                      # the hand-edited files (hand_files.view)
                      "cost-models", "tiers.yaml", "shape.yaml", "stalls.yaml", "routers.yaml",
                      "windows.yaml", "recording.yaml", "repos.yaml", "collect.yaml",
                      "supplied-versions.yaml")


class NotFound(LookupError):
    pass


# --------------------------------------------------------------------------- #
# Change fingerprints
# --------------------------------------------------------------------------- #


def fingerprint(workspace: Path) -> str:
    """The names, sizes and times of every file under cases/, inbox/ and
    guide/requests/. No file is opened; a change to any of them changes the
    value. guide/requests/ is in it so a "Do this now" queued from another
    tab reloads the page (findings guide design, owner 2026-11-25)."""
    h = hashlib.sha256()
    ws = Path(workspace)
    for top in FINGERPRINT_DIRS:
        root = ws / top
        rows = []
        if top == "guide/requests" and (os.path.islink(ws / "guide") or os.path.islink(root)):
            # guide_requests never follows a link there, so neither does this.
            h.update(f"{top}\0link\n".encode())
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            for name in filenames:
                p = Path(dirpath) / name
                try:
                    st = os.lstat(p)
                except FileNotFoundError:
                    continue
                rows.append(f"{p.relative_to(ws)}\0{st.st_size}\0{st.st_mtime_ns}")
        for r in sorted(rows):
            h.update(r.encode("utf-8", errors="replace") + b"\n")
    return h.hexdigest()[:16]


def config_fingerprint(workspace: Path) -> str:
    """The names, sizes and times of the files the Configuration view shows
    (CONFIG_FINGERPRINT). No file is opened, and no link is followed."""
    h = hashlib.sha256()
    ws = Path(workspace)
    for top in CONFIG_FINGERPRINT:
        root = ws / top
        rows = []
        if os.path.islink(root):
            h.update(f"{top}\0link\n".encode())
            continue
        if root.is_file():
            st = os.lstat(root)
            rows.append(f"{top}\0{st.st_size}\0{st.st_mtime_ns}")
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            for name in filenames:
                p = Path(dirpath) / name
                try:
                    st = os.lstat(p)
                except FileNotFoundError:
                    continue
                rows.append(f"{p.relative_to(ws)}\0{st.st_size}\0{st.st_mtime_ns}")
        for r in sorted(rows):
            h.update(r.encode("utf-8", errors="replace") + b"\n")
    return h.hexdigest()[:16]


def case_digest(workspace: Path, case_id: str) -> str:
    """The sha256 of case.json as it is now: an action carries it from the
    page, so a case that changed in between is not acted on."""
    p = store.case_dir(workspace, check_case_id(workspace, case_id)) / store.CASE_FILE
    return hashlib.sha256(p.read_bytes()).hexdigest()


def item_digest(workspace: Path, iid: str) -> str:
    """The sha256 of an inbox item's file as it is now: an answer carries it
    from the page, so an item that was carded again in between is not
    answered."""
    return hashlib.sha256(Path(check_item(workspace, iid)["path"]).read_bytes()).hexdigest()


def check_item(workspace: Path, iid: str) -> dict[str, Any]:
    """The inbox item an ID in a link names; NotFound for anything else."""
    if not CASE_ID.match(iid or "") or ".." in iid:
        raise NotFound(f"no inbox item {iid!r}")
    try:
        return inbox.find_item(workspace, iid)
    except inbox.InboxError as exc:
        raise NotFound(str(exc)) from None


#: An item's "## Choices" lines: "- `choice`: what it means".
_CHOICE_LINE = re.compile(r"^- `([^`]+)`: (.+)$")
#: Fixed words for a go item's choices (its card lists only the go).
GO_WORDS = {"go": "Go: approve it", "rework": "Send it back for rework",
            "deny": "Deny: end it", "no": "No"}
#: Kinds whose choice may need a value (a fact, a day, a results folder).
#: A pool-change answer may name a pool (`declare` onto a declared pool) or
#: the edit a `fix` makes (ascender.cluster_change.ops_for_pool_change). A
#: refit's `approve` may name the one pool to write into rules/fitted.yaml.
#: A traffic stop's `confirm-epp` names the router (owner, 2026-12-03).
VALUE_KINDS = ("blind-spot", "try-again", "handoff", "follow-up", "rung3-results",
               "pool-change", "metric-change", "objective-change", "traffic-stop")
#: A code review's question (a commit it can't find) takes a value only
#: for this choice: the commit.
CODE_REVIEW_VALUE = "supplied"


def _choice_words(kind: Any, words: str, choices: list[str]) -> list[dict[str, str]]:
    means = {}
    for line in words.splitlines():
        m = _CHOICE_LINE.match(line.strip())
        if m:
            means.setdefault(m.group(1), m.group(2).strip())
    return [{"choice": c, "means": GO_WORDS.get(c, c) if kind in inbox.GO_KINDS
             else means.get(c, ""), "plain": plain.choice_words(kind, c)} for c in choices]





def check_case_id(workspace: Path, case_id: str) -> str:
    """The case ID when it names a case folder right under cases/; NotFound
    otherwise (also for '..', a symlink, or a file)."""
    if not CASE_ID.match(case_id or "") or case_id in (".", ".."):
        raise NotFound(f"no finding {case_id!r}")
    d = store.case_dir(workspace, case_id)
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        raise NotFound(f"no finding {case_id!r}") from None
    if not stat.S_ISDIR(st.st_mode) or not (d / store.CASE_FILE).is_file():
        raise NotFound(f"no finding {case_id!r}")
    return case_id


# --------------------------------------------------------------------------- #
# The workspace
# --------------------------------------------------------------------------- #


def cluster_info(workspace: Path) -> dict[str, Any]:
    """Cluster ID, pools and their namespaces, from cluster.yaml."""
    from detectors.core import scope
    c = scope.load_cluster(Path(workspace) / "cluster.yaml")
    return {"cluster_id": c.cluster_id,
            "pools": [{"id": p.id, "namespace": p.namespace} for p in c.pools]}


def _inbox_rows(workspace: Path) -> list[dict[str, Any]]:
    try:
        return inbox.walk(workspace)
    except OSError:
        return []


def _goal(case: Mapping[str, Any], goals: Mapping[str, Mapping[str, int]]
          ) -> tuple[Optional[str], Optional[int]]:
    gid = (case.get("goal") or {}).get("goal_id")
    pr = (goals.get(case["pool_id"]) or {}).get(gid) if gid else None
    return gid, pr


# --------------------------------------------------------------------------- #
# One case
# --------------------------------------------------------------------------- #


def _days(first: str, last: str) -> list[str]:
    try:
        a, b = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
    except ValueError:
        return []
    if (b - a).days > 400:
        a = b - dt.timedelta(days=400)
    return [(a + dt.timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def signal_grid(case: Mapping[str, Any]) -> dict[str, Any]:
    """One row per signal, one column per day from the first day any was
    seen to the newest. A cell is the level that day, or None (not seen)."""
    sigs = case.get("signals") or []
    seen = sorted({d for s in sigs for d in s.get("days") or []})
    days = _days(seen[0], seen[-1]) if seen else []
    if seen and not days:      # day names that are not dates: list the ones seen
        days = seen
    rows = []
    for s in sigs:
        levels = s.get("levels") or {}
        rows.append({"fingerprint": s["fingerprint"], "source": s.get("source"),
                     "label": s.get("key_text") or s.get("what") or s["fingerprint"],
                     "title": s.get("title"), "key": s.get("key"),
                     "pool_id": s.get("pool_id"),
                     "cells": [(levels.get(d) or "seen") if d in (s.get("days") or [])
                               else None for d in days]})
    return {"days": days, "rows": rows, "repeats": list(case.get("repeats") or [])}


def flag_evidence(workspace: Path, case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """For each of the finding's flags from the SLO, shape or tier check:
    the evidence line (ascender/evidence.py) of the flag's newest day,
    picked by its key (goal and tier; dimension and part; the pool's tier
    chart), or why there is none. Read only; a file that cannot be read
    gives a why, never a broken page."""
    from ascender import evidence
    out = []
    cache: dict = {}
    for s in case.get("signals") or []:
        key = s.get("key") or {}
        source = s.get("source") or key.get("source")
        if source not in evidence.CHECKS:
            continue
        days = sorted(str(d) for d in s.get("days") or [])
        day = days[-1] if days else None
        label = s.get("key_text") or s.get("what") or s.get("fingerprint")
        row = {"source": source, "label": label, "day": day, "record": None, "why": None}
        try:
            dt.date.fromisoformat(str(day))
        except ValueError:
            out.append(dict(row, why="the flag has no day to show"))
            continue
        flag = dict(s, source=source, pool_id=s.get("pool_id") or key.get("pool"))
        try:
            rec, problems = evidence.for_flag(Path(workspace), flag, str(day), cache)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            rec, problems = None, [f"the line cannot be made: {exc}"]
        row["record"] = rec
        if rec is None:
            row["why"] = ("; ".join(problems) if problems else
                          f"no line for it on {day}: that day's check file is not there or "
                          "has no windows for this flag")
        out.append(row)
    return out


def _files_under(root: Path, base: Path) -> list[dict[str, Any]]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath) / name
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode):
                continue
            out.append({"path": str(p.relative_to(base)), "size": st.st_size,
                        "mtime": dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc)
                        .strftime("%Y-%m-%d %H:%M")})
    return out


def study_files(workspace: Path, case: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The files under each of the case's study folders (inside the case's
    own folder only), with size and time. Paths are relative to the case
    folder."""
    base = store.case_dir(workspace, case["case_id"]).resolve()
    out = []
    for s in case.get("studies") or []:
        root = (Path(workspace) / str(s.get("path") or "")).resolve()
        if root != base and base not in root.parents:
            out.append({"study": s.get("slug") or s.get("path"), "files": [],
                        "note": "outside the finding's folder; not shown"})
            continue
        out.append({"study": s.get("slug") or s.get("path"), "repo": s.get("repo"),
                    "files": _files_under(root, base) if root.is_dir() else [],
                    "note": None if root.is_dir() else "the folder is not there yet"})
    return out


def case_file(workspace: Path, case_id: str, rel: str) -> tuple[str, str]:
    """(path shown, text) of a file inside cases/<case_id>/. Refused when the
    path leaves the folder, or any part of it is a symlink, or it is not a
    regular file."""
    case_id = check_case_id(workspace, case_id)
    base = store.case_dir(workspace, case_id)
    parts = [x for x in str(rel or "").split("/") if x]
    if not parts or any(x in (".", "..") or "\\" in x or "\0" in x for x in parts):
        raise NotFound("no such file in the finding's folder")
    p = base
    for x in parts:
        p = p / x
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            raise NotFound("no such file in the finding's folder") from None
        if stat.S_ISLNK(st.st_mode):
            raise NotFound("that file is a link; it is not opened")
    if not stat.S_ISREG(os.lstat(p).st_mode):
        raise NotFound("not a file")
    r, b = p.resolve(), base.resolve()
    if b not in r.parents:
        raise NotFound("no such file in the finding's folder")
    with open(p, "rb") as fh:
        data = fh.read(MAX_VIEW_BYTES + 1)
    text = data[:MAX_VIEW_BYTES].decode("utf-8", errors="replace")
    if len(data) > MAX_VIEW_BYTES:
        text += f"\n\n[cut: the file is over {MAX_VIEW_BYTES} bytes]"
    return f"cases/{case_id}/" + "/".join(parts), text


def _answered_at(workspace: Path, iid: str) -> Optional[str]:
    """When the item's answer file was last written (UTC), or None."""
    try:
        t = inbox.answer_path(workspace, iid).stat().st_mtime
    except (OSError, ValueError, inbox.InboxError):
        return None
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finding_brief(workspace: Path, case_id: Any) -> dict[str, Any]:
    """A finding's title and when it last changed (its newest event), for
    the inbox list. Empty when there is no such finding."""
    if not case_id or not CASE_ID.match(str(case_id)):
        return {}
    q = store.LocalWorkQueue(workspace)
    try:
        case = q.get(str(case_id))
        events = q.events(str(case_id))
    except (OSError, ValueError, LookupError):
        return {}
    last = max((str(ev.get("at") or "") for ev in events), default="") or None
    return {"title": measured.title(case.get("title") or str(case_id),
                                    measured.for_case(workspace, case)),
            "status": case.get("status"), "changed_at": last,
            "short_id": numbers.short_id(case)}


def _item_view(workspace: Path, it: Mapping[str, Any],
               handled: Mapping[str, Mapping[str, Any]],
               finding: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    iid = str(it["item_id"])
    try:
        words = inbox.item_text(it)
    except OSError:
        words = ""
    title = next((l[2:].strip() for l in words.splitlines() if l.startswith("# ")), iid)
    answer, answer_error = None, None
    if it["state"] != "open":
        try:
            answer = inbox.answer_text(workspace, iid)
        except inbox.InboxError as exc:
            answer_error = str(exc)
    from ascender.cases import apply as apply_mod
    choices = apply_mod.choices_for(it)
    is_go = it.get("kind") in inbox.GO_KINDS
    ready = None
    if not is_go and choices:
        ready = (f"choice: {choices[0]}    # one of: {', '.join(choices)}\n"
                 "who: <your name>\nnote: \n")
    finding = finding or {}
    answered_at = _answered_at(workspace, iid) if it["state"] != "open" else None
    opened_at = str(it.get("created_at") or it.get("day") or "") or None
    # Last changed (owner, 2026-12-02): the latest of the item made,
    # answered or handled, and the newest event on its finding.
    changed_at = max((str(x) for x in (opened_at, answered_at,
                                        (handled.get(iid) or {}).get("at"),
                                        finding.get("changed_at")) if x),
                     default=None)
    return {"item_id": iid, "kind": it.get("kind"), "day": it.get("day"),
            "opened_at": opened_at, "changed_at": changed_at, "answered_at": answered_at,
            "finding_title": finding.get("title"), "finding_short_id": finding.get("short_id"),
            "case_id": it.get("case_id"), "pool_id": it.get("pool_id"),
            "state": it["state"], "title": title, "words": words, "choices": choices,
            "is_go": is_go,
            "answer_file": str(Path(workspace) / str(it.get("answer_file") or "")),
            "ready_answer": ready, "answer": answer, "answer_error": answer_error,
            "handled": handled.get(iid),
            "answerable": it["state"] == "open" and it.get("kind") in apply_mod.ANSWERABLE,
            "choice_words": _choice_words(it.get("kind"), words, choices),
            "plain": guide.item_plain_for(workspace, it, words),
            "short_code": it.get("short_code"), "wants_value": it.get("kind") in VALUE_KINDS
            or (it.get("kind") == "code-review" and CODE_REVIEW_VALUE in choices),
            "digest": hashlib.sha256(Path(str(it["path"])).read_bytes()).hexdigest()
            if it["state"] == "open" else None}


def inbox_view(workspace: Path, case_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Every inbox item (or a case's), open ones first, with its words, how
    to answer it, and the answer and what came of it."""
    hd = inbox.handled(workspace) if (inbox.inbox_dir(workspace) / inbox.HANDLED).is_file() \
        else {}
    rows = [it for it in _inbox_rows(workspace)
            if case_id is None or it.get("case_id") == case_id]
    briefs: dict[Any, dict[str, Any]] = {}
    for it in rows:
        cid = it.get("case_id")
        if cid not in briefs:
            briefs[cid] = _finding_brief(workspace, cid)
    return [_item_view(workspace, it, hd, briefs[it.get("case_id")]) for it in rows]


#: A goal's unit (goals.py) -> the evidence line's unit and the factor to it.
_BUSY_UNITS = {"s": ("seconds", 1.0), "ms": ("seconds", 0.001), "%": ("share", 0.01)}


def busy_lines(workspace: Path, case: Mapping[str, Any]) -> list[Any]:
    """The evidence line of each busy goal flag on the finding: one point per
    busy window, the target dashed, the windows shaded (ascender/evidence.py
    `from_windows`)."""
    from ascender import evidence
    make = evidence.from_windows
    import json
    from ascender import busy as busy_mod, goals as goals_mod
    ws = Path(workspace)
    out: list[Any] = []
    for s in case.get("signals") or []:
        key = s.get("key") or {}
        if s.get("source") != "busy" or not key.get("goal") or not s.get("days"):
            continue
        day, pool, set_name = sorted(s["days"])[-1], key.get("pool"), key.get("set")
        try:
            gp = ws.joinpath("snapshots", day, *_GOALS_FILE)
            gdoc = json.loads(gp.read_text(encoding="utf-8")) if gp.is_file() else {}
            g = next((x for x in ((gdoc.get("pools") or {}).get(pool) or {}).get("goals") or []
                      if str(x.get("id")) == key["goal"]), None)
            b = ((g or {}).get("sets") or {}).get(set_name)
            bdoc = busy_mod.read(ws, day) or {}
            wins = {w.get("id"): w for w in
                    (((bdoc.get("pools") or {}).get(pool) or {}).get("sets") or {})
                    .get(set_name) or []}
            if not g or not isinstance(b, Mapping):
                continue
            _op, num, _u = goals_mod.parse_target(g.get("target"))
            # The goal's unit (s, ms, %, or none) in the evidence line's units.
            unit, k = _BUSY_UNITS.get(str(b.get("unit") or ""), ("factor", 1.0))
            points = [(wins[r["id"]]["start"], wins[r["id"]]["end"],
                       None if r.get("value") is None else r["value"] * k,
                       r.get("result"), r.get("value_text") or r.get("why"))
                      for r in b.get("per_window") or [] if r.get("id") in wins]
            title = f"{key['goal']} {goals_mod.SET_WORDS.get(set_name, set_name)}"
            out.append(make("busy", title, points, unit=unit,
                            target={"value": None if num is None else num * k,
                                    "words": f"target {g.get('target')}"},
                            busy=[{"start": w["start"], "end": w["end"]}
                                  for w in wins.values()],
                            caption=goals_mod.set_words(set_name, b)))
        except (OSError, ValueError, KeyError, TypeError, goals_mod.GoalError):
            continue
    return out


def case_view(workspace: Path, case_id: str) -> dict[str, Any]:
    case_id = check_case_id(workspace, case_id)
    q = store.LocalWorkQueue(workspace)
    case = q.get(case_id)
    goals = store.goal_priorities(workspace)
    gid, pr = _goal(case, goals)
    gp = store.case_dir(workspace, case_id) / store.GROUPING_FILE
    grouping = gp.read_text(encoding="utf-8", errors="replace") \
        if gp.is_file() and not gp.is_symlink() else None
    others = [{"case_id": c["case_id"], "title": c.get("title"), "pool_id": c["pool_id"],
               "short_id": numbers.short_id(c)}
              for c in q.ordered(goals) if c["case_id"] != case_id]
    events = q.events(case_id)
    return {"case": case, "digest": case_digest(workspace, case_id),
            "finding": finding_map(workspace, case_id)["finding"],
            "goal_id": gid, "priority": pr, "events": events,
            "items": inbox_view(workspace, case_id), "grouping": grouping,
            "grid": signal_grid(case), "evidence": flag_evidence(workspace, case),
            "studies": study_files(workspace, case),
            "ledger": [(k, case.get(k)) for k in LEDGER_FIELDS],
            "busy_lines": busy_lines(workspace, case),
            "leads": leads_mod.page_view(workspace, case_id, events),
            "open_others": others,
            "pool_goals": sorted((goals.get(case["pool_id"]) or {}).items(),
                                 key=lambda kv: kv[1])}


# --------------------------------------------------------------------------- #
# The findings guide's map (build step 4)
# --------------------------------------------------------------------------- #


def todo_view(workspace: Path) -> dict[str, Any]:
    """To do (`/`; issue #148): {"map": guide.build_map(ws), "lists": every
    To do list (ascender.ui.lists.todo_lists), "handoff_digests": {item ID:
    digest} for each waiting hand-off, "routine_digests": the same for each
    routine item, "handled": {item ID: its handled record}}."""
    doc = guide.build_map(workspace)
    hd = inbox.handled(workspace) if (inbox.inbox_dir(workspace) / inbox.HANDLED).is_file() \
        else {}
    ls = lists.todo_lists(doc)
    return {"map": doc, "lists": ls,
            "handoff_digests": _handoff_digests(workspace, doc),
            "routine_digests": _digests(workspace, [r["id"] for r in ls["routine"]]),
            "handled": hd}


def findings_view(workspace: Path) -> dict[str, Any]:
    """Findings (`/findings`; issue #148): {"map": guide.build_map(ws),
    "lists": every finding under its state, and the handled items
    (ascender.ui.lists.finding_lists), "items": the inbox view, "pools":
    the cluster's pools, "pool_goals": each pool's goals and priorities
    (for the ask form)}."""
    doc = guide.build_map(workspace)
    items = inbox_view(workspace)
    return {"map": doc, "lists": lists.finding_lists(doc, items), "items": items,
            "pools": cluster_info(workspace)["pools"],
            "pool_goals": store.goal_priorities(workspace)}


def side_view(workspace: Path, key: Optional[str]) -> Optional[dict[str, Any]]:
    """The list a page was opened from, for its side list and its Previous
    and Next: {"key", "rows", "map"}; None when the link names no list."""
    key = lists.known(key)
    if key is None:
        return None
    doc = guide.build_map(workspace)
    items = inbox_view(workspace) if key == lists.HANDLED else ()
    return {"key": key, "rows": lists.rows_for(key, doc, items), "map": doc}


def _find_ref(doc: Mapping[str, Any], iid: str
              ) -> tuple[Optional[Mapping[str, Any]], Optional[Mapping[str, Any]]]:
    """(the map's ItemRef for an item, its finding), from the open and the
    answered items; (None, None) once it is handled."""
    for f in list(doc["findings"]) + list(doc["done"]):
        for w in [w for s in f["steps"] for w in s["waits"]] + list(f.get("answered") or []):
            if w["item_id"] == iid:
                return w, f
    for w in list(doc["other"]) + list(doc.get("other_answered") or []):
        if w["item_id"] == iid:
            return w, None
    return None, None


def item_view(workspace: Path, iid: str) -> dict[str, Any]:
    """One item's page (issue #148): {"item": the inbox view's row, "ref":
    the map's ItemRef | None, "finding": its finding on the map | None,
    "digest": its finding's case.json digest | None}. NotFound for an ID
    that names no item."""
    iid = str(check_item(workspace, iid)["item_id"])
    it = next((r for r in _inbox_rows(workspace) if str(r["item_id"]) == iid), None)
    if it is None:
        raise NotFound(f"no inbox item {iid!r}")
    hd = inbox.handled(workspace) if (inbox.inbox_dir(workspace) / inbox.HANDLED).is_file() \
        else {}
    view = _item_view(workspace, it, hd, _finding_brief(workspace, it.get("case_id")))
    cid = it.get("case_id")
    doc: Mapping[str, Any] = {"findings": [], "done": [], "other": []}
    if cid and CASE_ID.match(str(cid)):
        try:
            doc = guide.build_map(workspace, case_id=check_case_id(workspace, str(cid)))
        except NotFound:
            pass
    else:
        doc = guide.build_map(workspace)
    ref, finding = _find_ref(doc, iid)
    if finding is None and cid:
        # Only the item's own finding: a header with a bad case ID gets
        # the whole map, and none of its findings is this item's.
        both = list(doc["findings"]) + list(doc["done"])
        finding = next((f for f in both if f["case_id"] == str(cid)), None)
    digest = None
    if finding is not None:
        try:
            digest = case_digest(workspace, finding["case_id"])
        except (NotFound, OSError):
            digest = None
    return {"item": view, "ref": ref, "finding": finding, "digest": digest}


#: The search box finds at most this many findings by their words.
MAX_FOUND = 50


def find(workspace: Path, text: str) -> dict[str, Any]:
    """The search box (issue #148): a finding by its short ID ("F-33"),
    its long ID, or the words of its name. Reads only.

    {"case_id": the one finding an ID names} | {"rows": [Finding, ...]
    whose name, short ID, long ID or pool holds every word, at most
    MAX_FOUND], "more": n not shown} | {"none": "<why nothing>"}."""
    text = " ".join(str(text or "").split())[:200]
    if not text:
        return {"rows": [], "more": 0}
    if numbers.is_short(text):
        try:
            return {"case_id": check_case_id(workspace, numbers.resolve(workspace, text))}
        except (store.CaseError, NotFound) as exc:
            return {"none": str(exc)}
    try:
        return {"case_id": check_case_id(workspace, text)}
    except NotFound:
        pass
    doc = guide.build_map(workspace)
    words = text.lower().split()
    hits = []
    for f in list(doc["findings"]) + list(doc["done"]):
        hay = " ".join(str(x or "") for x in (
            f["case_id"], f.get("short_id"), f.get("title"), (f.get("plain") or {}).get("title"),
            f.get("measured"), f.get("pool_id"), " ".join(f.get("also_pools") or []))).lower()
        if all(w in hay for w in words):
            hits.append(f)
    return {"rows": hits[:MAX_FOUND], "more": max(0, len(hits) - MAX_FOUND)}


def _digests(workspace: Path, iids: Sequence[str]) -> dict[str, str]:
    """Each item's digest, for its tick on the page. An item that can't be
    read now gets none (and so no tick)."""
    out = {}
    for iid in iids:
        try:
            out[iid] = item_digest(workspace, iid)
        except (NotFound, OSError):
            continue
    return out


def _handoff_digests(workspace: Path, doc: Mapping[str, Any]) -> dict[str, str]:
    """Each waiting hand-off's item digest, for its tick on the page (issue
    #110). An item that can't be read now gets no tick."""
    out = {}
    for f in list(doc["findings"]) + list(doc["done"]):
        for s in f["steps"]:
            for w in s["waits"]:
                if w.get("kind") != "handoff":
                    continue
                try:
                    out[w["item_id"]] = item_digest(workspace, w["item_id"])
                except (NotFound, OSError):
                    continue
    return out


def finding_map(workspace: Path, case_id: str) -> dict[str, Any]:
    """One finding's map, for the top of its page: {"map": the --case map,
    "finding": that finding (in progress or done) | None}."""
    doc = guide.build_map(workspace, case_id=check_case_id(workspace, case_id))
    both = list(doc["findings"]) + list(doc["done"])
    return {"map": doc, "finding": both[0] if both else None}


# --------------------------------------------------------------------------- #
# The goals and rules page: each pool's goals and every rule, with the
# newest stored day's numbers
# --------------------------------------------------------------------------- #

#: The kinds of goal a rule serves (the library's `serves`), in words, in the
#: library's order. A rule is shown under the first kind it lists.
OTHER = "other"
KIND_WORDS = {"reliability": "Reliability", "latency": "Latency", "cost": "Cost",
              "throughput": "Throughput", "telemetry": "Can the numbers be trusted",
              OTHER: "Other rules"}
KIND_HINTS = {"reliability": "requests that fail or are lost",
              "latency": "how long users wait",
              "cost": "GPU time spent well, or wasted",
              "throughput": "how much the pool can serve",
              "telemetry": "the metrics the other rules read",
              OTHER: "not in the rule library, such as your cluster's own rules"}
#: Where a pool's alert levels came from (fitted.yaml's threshold_source).
SOURCE_WORDS = {"hand_picked": "picked by hand", "structural": "set by what the rule checks",
                "any_occurrence": "any time it happens", "measured": "measured from data"}
#: A rule's result for one pool on the day shown, worst first. The page puts
#: rules in this order inside each group, so problems come first.
OUTCOMES = ("crit", "warn", "error", "info", "ok", "no data", "no result", "not judged")
#: The rule pack's verdicts, as one of OUTCOMES.
_VERDICT_OUTCOME = {"crit": "crit", "warn": "warn", "info": "info", "ok": "ok",
                    "error": "error", "stopped": "error", "absent": "no data",
                    "skipped": "no data", "not_recorded": "no data"}
#: The alert levels that are numbers on a scale: the bar's zone edges.
EDGES = ("warn_above", "crit_above", "warn_below", "crit_below")
#: Where a pool's rule results and goal results are, under snapshots/<day>/.
_RULES_FILE = ("verdict", "{pool}", "rule_pack", "verdicts.json")
_GOALS_FILE = ("verdict", "goals.json")


def _num(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def level_words(levels: Mapping[str, Any]) -> list[str]:
    """A pool's alert levels for one rule, one short phrase each."""
    out = []
    for key, v in levels.items():
        if key == "warn_above":
            out.append(f"warn above {_num(v)}")
        elif key == "crit_above":
            out.append(f"critical above {_num(v)}")
        elif key == "warn_below":
            out.append(f"warn below {_num(v)}")
        elif key == "crit_below":
            out.append(f"critical below {_num(v)}")
        elif key == "expect_zero":
            out.append("should be 0" if v else "may be above 0")
        elif key == "expect_nonzero":
            out.append("should not be 0" if v else "may be 0")
        elif key == "baseline_drift_warn_pct":
            out.append(f"warn if it moves {_num(v)}% from normal")
        elif key == "saturation_threshold":
            out.append(f"a real problem only when the pool is over {_num(v)} busy")
        else:
            out.append(f"{key}: {_num(v)}")
    return out


def _number(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v == v and abs(v) != float("inf") else None


def _fit_cell(fit: Any) -> dict[str, Any]:
    """One pool's setup of one rule, for a table cell."""
    if fit is None:
        return {"state": "not set up", "levels": [], "edges": {}, "why": None, "source": None,
                "note": None, "problem": None}
    problem = None
    if fit.state == "on" and not fit.levels_given:
        problem = "on, but no alert levels are written, so it is not run"
    return {"state": fit.state, "levels": level_words(fit.levels),
            "edges": {k: float(x) for k, x in fit.levels.items()
                      if k in EDGES and _number(x) is not None},
            "why": (fit.why or "").strip() or None,
            "source": SOURCE_WORDS.get(fit.threshold_source or "", fit.threshold_source),
            "note": (fit.threshold_note or "").strip() or None, "problem": problem}


def _day_cell(v: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """What one rule said about one pool on the day shown (its verdicts.json
    row), or None when the day has no row for it."""
    if v is None:
        return None
    th = {k: float(x) for k, x in (v.get("thresholds") or {}).items()
          if k in EDGES and _number(x) is not None}
    return {"verdict": str(v.get("verdict")), "value": _number(v.get("value")),
            "value_fmt": v.get("value_fmt"), "unit": v.get("unit"), "thresholds": th,
            "judged_with": level_words(v.get("thresholds") or {}),
            "baseline": _number(v.get("baseline")), "baseline_date": v.get("baseline_date"),
            "baseline_early": v.get("baseline_early"),
            "drift_pct": _number(v.get("drift_pct")),
            "drift_exceeded": bool(v.get("drift_exceeded")),
            "explain": (str(v.get("explain") or "").strip() or None),
            "error": (str(v.get("error") or "").strip() or None)}


def outcome(cell: Mapping[str, Any]) -> str:
    """One of OUTCOMES for a pool's cell: a rule that is not on (or is on
    with no levels) is "not judged", whatever an older day said."""
    if cell["state"] != "on" or cell.get("problem"):
        return "not judged"
    d = cell.get("day")
    if d is None:
        return "no result"
    return _VERDICT_OUTCOME.get(d["verdict"], "no data")


def _iso_days(ws: Path) -> list[str]:
    """Every stored day under snapshots/, newest first."""
    root = ws / "snapshots"
    out = []
    for p in root.iterdir() if root.is_dir() else []:
        try:
            dt.date.fromisoformat(p.name)
        except ValueError:
            continue
        if p.is_dir():
            out.append(p.name)
    return sorted(out, reverse=True)


def _newest(ws: Path, days: list[str], parts: tuple[str, ...], pool: str
            ) -> tuple[Optional[str], Optional[Path]]:
    for day in days:
        p = ws.joinpath("snapshots", day, *(x.format(pool=pool) for x in parts))
        if p.is_file():
            return day, p
    return None, None


def _routers_line(ws: Path, days: list[str], pool: str) -> Optional[str]:
    """The pool's routers and their shares on the newest stored day with a
    verdict (backlog item 3): "Routers (active-active): a 52%, b 48%". None
    for a pool with one router, or when no day can be read."""
    import json
    from ascender import routers
    day, p = _newest(ws, days, ("verdict", "summary.json"), pool)
    if p is None:
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        block = (((doc.get("cluster_checks") or {}).get("traffic") or {}).get("pools")
                 or {}).get(pool) or {}
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    line = routers.share_line(block) if isinstance(block, Mapping) else None
    return f"{line} ({day})" if line else None


def _rule_results(ws: Path, days: list[str], pool: str, problems: list[str]
                  ) -> tuple[Optional[str], dict[str, Mapping[str, Any]]]:
    """The newest day with rule results for the pool, and its rows by rule ID."""
    import json
    day, p = _newest(ws, days, _RULES_FILE, pool)
    if p is None:
        return None, {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return day, {str(v["id"]): v for v in doc.get("verdicts") or [] if v.get("id")}
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        problems.append(f"{pool}'s rule results for {day} cannot be read ({p}): {exc}")
        return day, {}


def _budget(slo: Any) -> Optional[dict[str, Any]]:
    """A goal row's `slo` block, short: per tier, the share of the error
    budget used over the rolling period, and the windows missed that day.
    None when the day has no SLO check."""
    if not isinstance(slo, Mapping):
        return None
    out: dict[str, Any] = {"days": slo.get("budget_days"), "window": slo.get("window"),
                           "why": None, "tiers": []}
    tiers = slo.get("tiers") or {}
    if not tiers:
        out["why"] = str(slo.get("why") or "not known")
    for tier, t in sorted(tiers.items()):
        p = t.get("period") or {}
        known = p.get("result") in ("over", "within")
        out["tiers"].append({
            "tier": str(tier), "used": _number(p.get("budget_used")) if known else None,
            "over": p.get("result") == "over",
            "missed": t.get("windows_missed"), "windows": len(t.get("windows") or []),
            "why": None if known else str(p.get("why") or t.get("why") or "not known")})
    return out


def _goal_rows(listed: list[Any], res: Mapping[str, Any],
               evidence: Optional[Mapping[str, Mapping[str, Any]]] = None
               ) -> list[dict[str, Any]]:
    """`evidence`: goal id -> tier -> its SLO line for the day shown."""
    from ascender import goals as goals_mod
    evidence = evidence or {}
    by_id = {str(g.get("id")): g for g in res.get("goals") or [] if isinstance(g, Mapping)}
    rows = []
    for g in listed:
        if not isinstance(g, Mapping):
            continue
        gid = str(g.get("id"))
        r = by_id.get(gid)
        try:
            op, target, _unit = goals_mod.parse_target(g.get("target"))
        except goals_mod.GoalError:
            op, target = None, None
        result = r.get("result") if r else "not checked"
        rows.append({
            "id": gid, "what": g.get("what"), "priority": g.get("priority"),
            "target": str(g.get("target") or ""), "op": op, "target_num": target,
            "result": result, "value": _number(r.get("value")) if r else None,
            "value_text": r.get("value_text") if r else None,
            "why": (r.get("why") if r else
                    "the day shown has no result for it (the goal may be newer)"),
            "budget": _budget(r.get("slo")) if r else None,
            "evidence": dict(evidence.get(gid) or {}) if r else {},
            "busy": _busy_sets(r.get("sets")) if r else None})
    return sorted(rows, key=lambda x: (x["priority"] if isinstance(x["priority"], int)
                                       else 10 ** 6, x["id"]))


def _verdict_doc(ws: Path, day: Optional[str], name: str, what: str,
                 problems: list[str]) -> Optional[dict[str, Any]]:
    """One day's verdict/<name> as a mapping, or None (a read error goes
    into problems)."""
    import json
    if not day:
        return None
    p = ws / "snapshots" / day / "verdict" / name
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"The {what} of {day} cannot be read ({p}): {exc}")
        return None
    return doc if isinstance(doc, dict) else None


def _slo_evidence(ws: Path, pid: str, day: str, res: Mapping[str, Any],
                  problems: list[str]) -> dict[str, dict[str, Any]]:
    """goal id -> tier -> the SLO line of the day shown, with that day's busy
    periods (busy.json; the tier check's busy moments on older days)."""
    from ascender import evidence
    tdoc = _verdict_doc(ws, day, "tiers.json", "tier check", problems)
    bdoc = _verdict_doc(ws, day, "busy.json", "busy periods", problems)
    try:
        recs = evidence.slo({"pools": {pid: res}}, pid, day, tiers_doc=tdoc, busy_doc=bdoc)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        problems.append(f"The SLO lines of {pid} on {day} cannot be drawn: {exc}")
        return {}
    out: dict[str, dict[str, Any]] = {}
    for r in recs:
        out.setdefault(r["key"]["goal"], {})[r["key"]["tier"]] = r
    return out


def _busy_sets(sets: Any) -> Optional[list[dict[str, Any]]]:
    """A goal's busy period results (goals.json `sets`), short: the result,
    the figure, the minutes, the worst window. None: not judged on busy
    periods (a day checked before busy periods were)."""
    if not isinstance(sets, Mapping) or not sets:
        return None
    out = []
    for name in ("pressure", "peak"):
        b = sets.get(name)
        if not isinstance(b, Mapping):
            continue
        worst = b.get("worst") if isinstance(b.get("worst"), Mapping) else None
        if name == "peak" and not worst and b.get("per_window"):
            worst = (b.get("per_window") or [{}])[0]
        out.append({"set": name, "result": str(b.get("result") or "not known"),
                    "value_text": b.get("value_text"), "minutes": _number(b.get("minutes")),
                    "windows": b.get("windows"), "why": b.get("why"),
                    "worst": (f"{worst.get('start_text')}-{worst.get('end_text')} UTC"
                              if isinstance(worst, Mapping) and worst.get("start_text")
                              else None),
                    "most_of_day": bool(b.get("busy_most_of_day"))})
    return out or None


def _busy_strip(ws: Path, day: Optional[str], pid: str, problems: list[str]
                ) -> Optional[dict[str, Any]]:
    """The pool's busy windows on the day shown (verdict/busy.json), as
    shares of the day for a 24-hour strip. None: no busy.json that day."""
    if not day:
        return None
    from ascender import busy as busy_mod
    try:
        doc = busy_mod.read(ws, day)
    except (OSError, ValueError) as exc:
        problems.append(f"The busy periods for {day} cannot be read: {exc}")
        return None
    p = (doc.get("pools") or {}).get(pid) if isinstance(doc, Mapping) else None
    if not isinstance(p, Mapping):
        return None
    start = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(),
                                tzinfo=dt.timezone.utc).timestamp()
    spans: dict[str, list[dict[str, Any]]] = {}
    for name in ("pressure", "peak"):
        spans[name] = [{"id": w.get("id"), "from": max(0.0, (w["start"] - start) / 86400),
                        "to": min(1.0, (w["end"] - start) / 86400),
                        "text": f"{w.get('start_text')}-{w.get('end_text')} UTC"}
                       for w in (p.get("sets") or {}).get(name) or []
                       if isinstance(w, Mapping) and isinstance(w.get("start"), (int, float))
                       and isinstance(w.get("end"), (int, float))]
    edge = p.get("edge") if isinstance(p.get("edge"), Mapping) else {}
    return {"day": day, "result": p.get("result"), "why": p.get("why"),
            "edge": edge.get("saturation"), **spans}


def _goals(ws: Path, days: list[str], pools: list[str], problems: list[str]
           ) -> tuple[dict[str, dict[str, Any]], Optional[str]]:
    """Each pool's goals (objective.yaml), with the newest goals.json that
    checked the pool, and the file's status (draft or confirmed)."""
    import json
    from ascender import goals as goals_mod
    import yaml
    try:
        doc, _sha = goals_mod.objective_doc(ws)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        problems.append(f"objective.yaml cannot be read, so no goal is shown: {exc}")
        doc = None
    doc = doc if isinstance(doc, Mapping) else {}
    found: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for day in days:
        if len(found) == len(pools):
            break
        p = ws.joinpath("snapshots", day, *_GOALS_FILE)
        if not p.is_file():
            continue
        try:
            got = json.loads(p.read_text(encoding="utf-8")).get("pools") or {}
        except (OSError, ValueError, AttributeError) as exc:
            problems.append(f"The goal results for {day} cannot be read ({p}): {exc}")
            continue
        for pid in pools:
            if pid not in found and isinstance(got.get(pid), Mapping) and got[pid].get("goals"):
                found[pid] = (day, got[pid])
    out = {}
    for pid in pools:
        pdoc = (doc.get("pools") or {}).get(pid) or {}
        listed = (pdoc.get("goals") or []) if isinstance(pdoc, Mapping) else []
        day, res = found.get(pid, (None, {}))
        prio = pdoc.get("priorities") if isinstance(pdoc, Mapping) else None
        evid = _slo_evidence(ws, pid, day, res, problems) if day else {}
        out[pid] = {"day": day, "rows": _goal_rows(list(listed), res, evid),
                    "priorities": [str(x) for x in prio or [] if str(x) in KIND_WORDS],
                    "busy": _busy_strip(ws, day, pid, problems)}
    status = doc.get("status")
    return out, (str(status) if status else None)


#: The shape alert's numbers, in words (ascender/shape.py DIMENSIONS).
SHAPE_WORDS = {
    "request_rate_mean": "request rate", "request_rate_peak": "busiest hour's rate",
    "peak_to_mean": "busiest hour against the day", "prompt_tokens_p50": "typical prompt size",
    "prompt_tokens_p95": "large prompt size", "answer_tokens_p50": "typical answer size",
    "answer_tokens_p95": "long answer size", "tier_mix": "tier mix", "model_mix": "model mix",
    "api_mix": "API-type mix", "cached_share": "cached share of prompt tokens",
    "new_tier": "a new tier", "new_model": "a new model"}


def _day_flags(ws: Path, day: Optional[str], problems: list[str]) -> list[Mapping[str, Any]]:
    """The day's flags (signals/<day>.json), [] when there is none."""
    import json
    if not day:
        return []
    p = ws / "signals" / f"{day}.json"
    if not p.is_file():
        return []
    try:
        return list(json.loads(p.read_text(encoding="utf-8")).get("signals") or [])
    except (OSError, ValueError, AttributeError) as exc:
        problems.append(f"The flags of {day} cannot be read ({p}): {exc}")
        return []


def _findings_for(ws: Path, cases: list[tuple[Mapping[str, Any], set]],
                  flags: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The findings these flags are on (in progress first), each once, with
    the short ID and the measured part of the title (issue #148).
    `cases`: every finding with its fingerprints."""
    out: dict[str, dict[str, Any]] = {}
    fps = {f.get("fingerprint") for f in flags if f.get("fingerprint")}
    for c, have in cases:
        cid = str(c["case_id"])
        if have & fps and cid not in out:
            out[cid] = {"id": cid, "case_id": cid, "title": c.get("title") or cid,
                        "open": c.get("status") == "open",
                        "short_id": numbers.short_id(c),
                        "measured": measured.words(measured.for_case(ws, c))}
    return sorted(out.values(), key=lambda x: (not x["open"], x["id"]))


def _slo_status(ws: Path, pid: str, g: Mapping[str, Any], q: Any, flags: list,
                on: bool) -> dict[str, Any]:
    tracked = [r for r in g.get("rows") or [] if (r.get("budget") or {}).get("tiers")]
    out: dict[str, Any] = {"day": g.get("day"), "on": on, "goals": len(tracked),
                           "listed": len(g.get("rows") or []),
                           "daily_only": [r["id"] for r in g.get("rows") or []
                                          if r.get("budget") is not None
                                          and not r["budget"].get("tiers")],
                           "missed": [], "over": [], "not_known": 0, "findings": []}
    if not tracked:
        return out
    out["window"] = tracked[0]["budget"].get("window")
    out["budget_days"] = tracked[0]["budget"].get("days")
    out["per_tier"] = [r["id"] for r in tracked
                       if any(t["tier"] != "all" for t in r["budget"]["tiers"])]
    for r in tracked:
        for t in r["budget"]["tiers"]:
            if t.get("missed"):
                out["missed"].append({"goal": r["id"], "tier": t["tier"], "hours": t["missed"]})
            if t.get("over"):
                out["over"].append({"goal": r["id"], "tier": t["tier"], "used": t["used"]})
            elif t.get("used") is None:
                out["not_known"] += 1
    mine = [f for f in flags if f.get("source") == "slo" and f.get("pool_id") == pid]
    out["findings"] = _findings_for(ws, q, mine)
    return out


def _shape_status(ws: Path, pid: str, days: list[str], q: Any, problems: list[str],
                  on: bool) -> dict[str, Any]:
    import json
    from ascender import shape as shape_mod
    out: dict[str, Any] = {"day": None, "on": on, "changes": [], "findings": [],
                           "missing_days": 0, "bands": 0, "why": None,
                           "changed_days": _traffic_changed_days(ws, pid, days, problems)}
    for day in days:
        p = shape_mod.path_for(ws, day)
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"The traffic shape of {day} cannot be read ({p}): {exc}")
            continue
        pool = (doc.get("pools") or {}).get(pid)
        if not isinstance(pool, Mapping):
            continue
        out["day"] = day
        out["bands"] = len(((pool.get("settings") or {}).get("bands") or {}))
        comp = pool.get("compare") or {}
        out["missing_days"] = len(comp.get("missing_days") or [])
        vals = pool.get("values") or {}
        if vals and all("parts" not in d for d in vals.values()):
            out["why"] = str(next(iter(vals.values())).get("why") or "not known")
        out["changes"] = [{"what": SHAPE_WORDS.get(f["dimension"], f["dimension"]),
                           "dimension": f["dimension"], "part": f["part"]}
                          for f in shape_mod.fires(doc) if f["pool"] == pid]
        mine = [f for f in _day_flags(ws, day, problems)
                if f.get("source") == "shape" and f.get("pool_id") == pid]
        out["findings"] = _findings_for(ws, q, mine)
        out["evidence"] = _shape_evidence(ws, pid, day, doc, out["changes"], problems)
        break
    return out


#: How many of the newest stored days the pool page looks at for traffic
#: changes.
CHANGED_DAYS_LOOKED = 30


def _traffic_changed_days(ws: Path, pid: str, days: list[str], problems: list[str]
                          ) -> list[str]:
    """The days, of the newest CHANGED_DAYS_LOOKED stored, with a traffic
    shape flag of the pool that is not watch-only, oldest first (#493: a
    traffic change alone is a notice, shown here, and opens no finding)."""
    out = []
    for day in days[:CHANGED_DAYS_LOOKED]:
        if any(f.get("source") == "shape" and f.get("pool_id") == pid
               and not f.get("watch_only") for f in _day_flags(ws, day, problems)):
            out.append(day)
    return sorted(out)


def _shape_evidence(ws: Path, pid: str, day: str, doc: Mapping[str, Any],
                    changes: list[Mapping[str, Any]], problems: list[str]
                    ) -> list[dict[str, Any]]:
    """The shape check's lines, each with its words and whether the card
    shows it open: the request rate, and every number with a band or a
    change; the rest go in a closed list."""
    from ascender import evidence
    tdoc = _verdict_doc(ws, day, "tiers.json", "tier check", problems)
    bdoc = _verdict_doc(ws, day, "busy.json", "busy periods", problems)
    try:
        recs = evidence.shape(ws, pid, day, docs={day: doc}, tiers_doc=tdoc, busy_doc=bdoc)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        problems.append(f"The traffic shape lines of {pid} on {day} cannot be drawn: {exc}")
        return []
    hit = {(c["dimension"], c["part"]) for c in changes}
    out = []
    for r in recs:
        k = r["key"]
        dim, part = k.get("dimension"), k.get("part")
        words = SHAPE_WORDS.get(dim, dim)
        if k.get("view") == "hours":
            label = "request rate, hour by hour"
        else:
            label = words + ("" if part == "all" else f" ({part})") + (
                ", day by day" if dim == "request_rate_mean" else "")
        show = (dim == "request_rate_mean" or r.get("band") is not None
                or (dim, part) in hit)
        out.append({"label": label, "record": r, "show": show})
    return out


def _tier_status(ws: Path, pid: str, days: list[str], q: Any, problems: list[str],
                 on: bool) -> dict[str, Any]:
    """The newest day's tier check for one pool (verdict/tiers.json): its
    flags in words, each tier's state, the busy moments, and the findings
    its flags are on."""
    import json
    from ascender import tiers as tiers_mod
    out: dict[str, Any] = {"day": None, "on": on, "why": None, "flow_control": None,
                           "edges": [], "flags": [], "tiers": [], "moments": 0,
                           "busy_minutes": 0.0, "findings": []}
    for day in days:
        p = tiers_mod.path_for(ws, day)
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"The tier check of {day} cannot be read ({p}): {exc}")
            continue
        pool = (doc.get("pools") or {}).get(pid)
        if not isinstance(pool, Mapping):
            continue
        out["day"] = day
        out["flow_control"] = (pool.get("flow_control") or {}).get("summary")
        from ascender import evidence
        try:
            out["evidence"] = evidence.tiers(
                doc, pid, day,
                busy_doc=_verdict_doc(ws, day, "busy.json", "busy periods", problems))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            problems.append(f"The tier line of {pid} on {day} cannot be drawn: {exc}")
            out["evidence"] = []
        if pool.get("result") == "not known" and not pool.get("checks"):
            out["why"] = str(pool.get("why") or "not known")
            break
        out["edges"] = list((pool.get("levels") or {}).get("edges") or [])
        moments = pool.get("moments") or []
        out["moments"] = len(moments)
        out["busy_minutes"] = round(sum(m.get("steps") or 0 for m in moments) * 0.5, 1)
        hits = [h for h in tiers_mod.fires(doc) if h["pool"] == pid]
        out["flags"] = [{"kind": h["finding"]["kind"], "tier": h["finding"]["tier"],
                         "measure": h["finding"]["measure"],
                         "text": tiers_mod.finding_text(h["finding"], h["moment"])} for h in hits]
        checks = pool.get("checks") or {}
        judged = {str(c.get("higher") or c.get("tier")) for c in
                  (checks.get("pairs") or []) + (checks.get("targets") or [])
                  if c.get("result") in ("protected", "within", "squeezed", "unprotected")}
        flagged = {f["tier"]: f["kind"] for f in out["flags"]}
        for t in pool.get("tiers") or []:
            state = (flagged[t] if t in flagged else "ok" if t in judged else "not judged")
            out["tiers"].append({"tier": t, "state": state})
        mine = [f for f in _day_flags(ws, day, problems)
                if f.get("source") == "tiers" and f.get("pool_id") == pid]
        out["findings"] = _findings_for(ws, q, mine)
        break
    return out


def _router_lanes(day: str, pool: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """One lane per router across the day, drawn where it served, with a
    mark at each takeover: an evidence record (ascender/evidence.py) that
    charts.evidence_line draws. Each router has its own height, so the
    lanes do not lie on top of each other; a serving run is cut into
    15-minute pieces so it draws as a bar, not one dot."""
    from ascender import evidence, routers as routers_mod, windows as wr
    t0 = wr.day_start(day)
    names: list[str] = []
    runs: list[tuple[str, int, int, str]] = []
    for _name, g in sorted((pool.get("groups") or {}).items()):
        names += [r for r in g.get("routers") or [] if r not in names]
        for run in g.get("timeline") or []:
            if run["state"] not in (routers_mod.SERVING, routers_mod.BOTH):
                continue
            for r in run["routers"]:
                if r not in names:
                    names.append(r)
                runs.append((r, run["from_step"], run["to_step"],
                             f"{run['from']}-{run['to']} UTC: {r} served"))
    if not names:
        return None
    names.sort()
    level = {r: float(len(names) - k) for k, r in enumerate(names)}
    piece = 15 * 60
    lanes: dict[str, list[tuple[float, float, Optional[float], str, str]]] = {
        r: [] for r in names}
    for r, a, b, words in runs:
        start, end = t0 + a * wr.STEP_S, t0 + b * wr.STEP_S
        while start < end:
            stop = min(start + piece, end)
            lanes[r].append((start, stop, level[r], "served", words))
            start = stop
    takeovers = pool.get("takeovers") or []
    rec = evidence.from_windows(
        "routers", "Routers", [], unit="share", span=[t0, t0 + wr.DAY_S],
        marks=[{"at": t0 + t["at_step"] * wr.STEP_S, "words": t.get("text") or t["at"]}
               for t in takeovers],
        caption=(f"{len(takeovers)} takeover(s)" if takeovers else "no takeover that day"))
    rec["lines"] = [evidence.line(r, sorted(lanes[r])) for r in names]
    return rec


def _router_status(ws: Path, pid: str, days: list[str], q: Any, problems: list[str],
                   on: bool) -> dict[str, Any]:
    """The newest day's router check for one pool (verdict/routers.json):
    the mode, each takeover in words (clean ones too: they reach no inbox),
    the day's checks that flag, the waiting routers, and the findings its
    flags are on."""
    import json
    from ascender import routers as routers_mod
    out: dict[str, Any] = {"day": None, "on": on, "why": None, "mode": None, "note": None,
                           "takeovers": [], "day_flags": [], "standby": None, "lanes": None,
                           "summary": {}, "findings": []}
    for day in days:
        p = routers_mod.path_for(ws, day)
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"The router check of {day} cannot be read ({p}): {exc}")
            continue
        pool = (doc.get("pools") or {}).get(pid)
        if not isinstance(pool, Mapping):
            continue
        out["day"] = day
        if pool.get("result") == routers_mod.NOT_KNOWN and not pool.get("takeovers"):
            out["why"] = str(pool.get("why") or "not known")
            break
        mode = pool.get("mode") or {}
        out["mode"] = mode.get("used")
        out["note"] = mode.get("note")
        out["summary"] = dict(pool.get("summary") or {})
        out["takeovers"] = [{"at": t["at"], "verdict": t.get("verdict"), "text": t.get("text"),
                             "flags": list(t.get("flags") or [])}
                            for t in pool.get("takeovers") or []]
        out["day_flags"] = [{"kind": name.replace("_", "-"), "why": c.get("why"),
                             "suggest": c.get("suggest")}
                            for name, c in sorted((pool.get("checks") or {}).items())
                            if c.get("result") == "flag"]
        waiting = []
        for g in (pool.get("groups") or {}).values():
            sb = g.get("standby") or {}
            waiting += [w["router"] for w in sb.get("waiting") or []]
            waiting += [f"{r} (pod list only)" for r in sb.get("pods_only") or []]
        out["standby"] = sorted(waiting)
        out["lanes"] = _router_lanes(day, pool)
        mine = [f for f in _day_flags(ws, day, problems)
                if f.get("source") == "routers" and f.get("pool_id") == pid]
        out["findings"] = _findings_for(ws, q, mine)
        break
    return out


def _stall_status(ws: Path, pid: str, days: list[str], q: Any, problems: list[str],
                  on: bool) -> dict[str, Any]:
    """The newest day's stall check for one pool (verdict/stalls.json): its
    counts, one line per event in words (as in the flag), each with the few
    rows its strip draws, and the findings its flags are on."""
    import json
    from ascender import stalls as stalls_mod
    out: dict[str, Any] = {"day": None, "on": on, "why": None, "counts": {}, "events": [],
                           "findings": []}
    for day in days:
        p = stalls_mod.path_for(ws, day)
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"The stall check of {day} cannot be read ({p}): {exc}")
            continue
        pool = (doc.get("pools") or {}).get(pid)
        if not isinstance(pool, Mapping):
            continue
        out["day"] = day
        if pool.get("result") == "not known":
            out["why"] = str(pool.get("why") or "not known")
            break
        out["counts"] = dict(pool.get("counts") or {})
        out["words"] = stalls_mod.count_words(pool)
        for ev in (pool.get("events") or []) + (pool.get("single_signs") or []):
            clip = ev.get("clip") or {}
            rows = clip.get("rows") or {}
            tokens = None
            if "generation_tokens" in rows or "prompt_tokens" in rows:
                g = rows.get("generation_tokens") or [None] * int(clip.get("steps") or 0)
                pr = rows.get("prompt_tokens") or [None] * len(g)
                tokens = [None if a is None and b is None else (a or 0) + (b or 0)
                          for a, b in zip(g, pr)]
            out["events"].append({
                "kind": ev["kind"], "flag": bool(ev.get("flag")), "pod": ev.get("pod"),
                "text": stalls_mod.event_text(ev),
                "strip": ({"running": rows.get("running"), "tokens": tokens,
                           "from": clip.get("from"), "to": clip.get("to")}
                          if rows.get("running") else None)})
        mine = [f for f in _day_flags(ws, day, problems)
                if f.get("source") == "stalls" and f.get("pool_id") == pid]
        out["findings"] = _findings_for(ws, q, mine)
        break
    return out


def _watching(ws: Path, days: list[str], pools: list[str], goals: Mapping[str, Any],
              turned_on: set, problems: list[str]) -> dict[str, dict[str, Any]]:
    """Per pool, a short status of the SLO check, the traffic shape alert,
    the tier check, the stall check and the router check:
    that they run, what the newest day they checked found, the findings
    their flags are on, and (shape and tiers) their evidence lines. Read
    only."""
    q = [(c, set(store.fingerprints(c))) for c in store.LocalWorkQueue(ws).all()]
    out = {}
    for pid in pools:
        g = goals.get(pid) or {}
        out[pid] = {"slo": _slo_status(ws, pid, g, q, _day_flags(ws, g.get("day"), problems),
                                       "slo" in turned_on),
                    "shape": _shape_status(ws, pid, days, q, problems, "shape" in turned_on),
                    "tiers": _tier_status(ws, pid, days, q, problems, "tiers" in turned_on),
                    "stalls": _stall_status(ws, pid, days, q, problems,
                                            "stalls" in turned_on),
                    "routers": _router_status(ws, pid, days, q, problems,
                                              "routers" in turned_on)}
    return out


def kinds_for(priorities: list[str]) -> list[str]:
    """The rule groups in a pool's order: the kinds its goals rank, then the
    others in the library's order, then telemetry, then rules with no kind."""
    rest = [k for k in KIND_WORDS if k not in priorities and k not in ("telemetry", OTHER)]
    return [*priorities, *rest, "telemetry", OTHER]


def rules_view(workspace: Path) -> dict[str, Any]:
    """Each pool's goals (objective.yaml) and every rule the next tick runs
    (the rule pack's, then the workspace's approved cluster rules in
    rules/approved/), with the numbers of the newest stored day that has
    them. For each pool in cluster.yaml: how rules/fitted.yaml sets each
    rule up (on, off, blind or not set up, with its alert levels in words)
    and what the rule said that day; each goal's value against its target
    and its error budget, with each tier's SLO line for the day; the SLO,
    traffic shape and tier checks' cards, the last two with their lines
    (ascender/evidence.py). Rules are grouped by the kind of goal they serve.
    Read only. A file that cannot be read is named in "problems"; the rest
    still shows."""
    from ascender import signals
    from ascender.rules import library
    from detectors.core import facts
    from detectors.rule_pack import run_rules
    ws = Path(workspace)
    pools = [p["id"] for p in cluster_info(ws)["pools"]]
    problems: list[str] = []
    days = _iso_days(ws)
    goals, goals_status = _goals(ws, days, pools, problems)
    base = {"pools": pools, "goals": goals, "goals_status": goals_status,
            "newest_day": days[0] if days else None,
            "fitted_file": str(facts.fitted_path(ws))}

    approved = ws / facts.APPROVED_RULES_DIR
    try:
        pack = run_rules.load_rules(library.RULES_DIR)
    except run_rules.LintError as exc:
        return dict(base, groups=[], pool_info={}, counts={}, total=0, cluster_rules=0,
                    problems=problems + [f"The rule pack cannot be read: {exc}"])
    rules = list(pack)
    pack_ids = {r.id for r in pack}
    if approved.is_dir() and any(p.suffix in (".yaml", ".yml") for p in approved.iterdir()):
        try:
            rules = run_rules.load_rules(library.RULES_DIR, extra_dir=approved)
        except run_rules.LintError as exc:
            problems.append(f"Your approved cluster rules ({approved}) cannot be read, so "
                            f"they are not shown: {exc}")
    try:
        lib = library.load()
    except (library.LibraryError, OSError) as exc:
        lib = None
        problems.append(f"The rule library cannot be read, so “what it measures” and the "
                        f"kind of goal each rule serves are missing: {exc}")

    fittings: dict[str, Any] = {}
    pool_info: dict[str, dict[str, Any]] = {}
    results: dict[str, dict[str, Mapping[str, Any]]] = {}
    for pid in pools:
        day, results[pid] = _rule_results(ws, days, pid, problems)
        info: dict[str, Any] = {"day": day, "fitted_on": None, "fitted_by": None,
                                "problem": None, "kinds": kinds_for(goals[pid]["priorities"])}
        try:
            fittings[pid] = facts.load_fitting(ws, pid)
            info.update(fitted_on=fittings[pid].fitted_on, fitted_by=fittings[pid].fitted_by)
        except facts.FactsError as exc:
            info["problem"] = str(exc)
        info["routers"] = _routers_line(ws, days, pid)
        pool_info[pid] = info
    try:
        watch = signals.load_watch_only(ws)
        turned_on = signals.load_turned_on(ws)
    except (signals.SignalError, OSError, ValueError) as exc:
        watch, turned_on = {}, set()
        problems.append(f"rules/watch-only.yaml cannot be read: {exc}")
    slo_on = "slo" in turned_on

    counts = {pid: {"on": 0, "off": 0, "blind": 0, "not set up": 0} for pid in pools}
    outcomes = {pid: {o: 0 for o in OUTCOMES} for pid in pools}
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rules:
        cells, watched = {}, {}
        ids = (r.id, *r.old_ids)
        for pid in pools:
            fit = None
            if pid in fittings:
                for rid in ids:
                    fit = fit or fittings[pid].rule(rid)
            cells[pid] = _fit_cell(fit)
            cells[pid]["day"] = _day_cell(next((results[pid][i] for i in ids
                                                if i in results[pid]), None))
            cells[pid]["outcome"] = outcome(cells[pid])
            counts[pid][cells[pid]["state"]] = counts[pid].get(cells[pid]["state"], 0) + 1
            outcomes[pid][cells[pid]["outcome"]] += 1
            why = next((str(w["why"]) for w in watch.get(pid) or []
                        if w["source"] == "rule_pack" and str(w["id"]) in ids), None)
            if why:
                watched[pid] = why
        lr = lib.rule(r.id) if lib else None
        serves = list(lr.serves) if lr else []
        kind = serves[0] if serves and serves[0] in KIND_WORDS else OTHER
        groups.setdefault(kind, []).append({
            "id": r.id, "title": r.title, "family": r.family, "cluster_rule": r.id not in pack_ids,
            "file": r.source_file, "measures": lr.measures if lr else None,
            "serves": serves, "kind": kind, "also": serves[1:], "fits": cells,
            "watch_only": watched})
    return dict(base, pool_info=pool_info, counts=counts, outcomes=outcomes, slo_on=slo_on,
                watching=_watching(ws, days, pools, goals, turned_on, problems),
                problems=list(dict.fromkeys(problems)), total=len(rules),
                cluster_rules=sum(1 for r in rules if r.id not in pack_ids),
                groups=[{"kind": k, "words": KIND_WORDS[k], "hint": KIND_HINTS[k],
                         "rules": groups[k]} for k in KIND_WORDS if k in groups])


# --------------------------------------------------------------------------- #
# The standing rule tab, and the Config tab (issue #33)
# --------------------------------------------------------------------------- #

#: The cluster change edits that set the standing rule's limits.
LIMIT_OPS = ("set_cost_limit", "clear_cost_limit", "set_loop_limits")


def cluster_sha(workspace: Path) -> str:
    """cluster.yaml's sha256 now ("" when it can't be read): a limits form
    carries it, so a change made since the page was drawn is caught."""
    try:
        return hashlib.sha256((Path(workspace) / "cluster.yaml").read_bytes()).hexdigest()
    except OSError:
        return ""


def rule_version(workspace: Path) -> str:
    """The newest standing-rule on or off event's ID ("" for none): an on or
    off form carries it, so a change made since the page was drawn is
    caught. Raises standing_rule.RuleError when events.jsonl can't be read."""
    from ascender import standing_rule
    return str((standing_rule.state(Path(workspace))["last"] or {}).get("event_id") or "")


def limit_drafts(workspace: Path) -> list[dict[str, Any]]:
    """The cluster change drafts that set the standing rule's limits and
    still wait on the owner's go: name, what they change, the inbox item."""
    from ascender import cluster_change as cc
    ws = Path(workspace)
    out = []
    for row in cc.status(ws):
        if row.get("state") != "draft":
            continue
        try:
            dr = cc.load(ws, row["name"])
        except (cc.ClusterChangeError, ValueError, OSError):
            continue
        if not any(o.get("op") in LIMIT_OPS for o in dr.get("ops") or []):
            continue
        try:
            item = cc._existing_item(ws, row["folder"], dr["sha256"])
        except (OSError, ValueError):
            item = None
        out.append({"name": row["name"], "lines": row.get("lines") or [], "item": item,
                    "code": dr["sha256"][:cc.CODE_LEN], "why": row.get("why")})
    return out


def standing_rule_view(workspace: Path) -> dict[str, Any]:
    """What the Standing rule tab shows: everything `ascender standing-rule
    show` says (is it on, by whom, when, the event; each step of the list
    with its mark; what always asks; the cost and loop limits), the limit
    changes that wait on the owner's go, and the values the forms carry to
    catch a change made since. Read only. A file that can't be read is
    named in "problems"; the rest still shows."""
    from ascender import standing_rule as sr
    ws = Path(workspace)
    problems: list[str] = []
    try:
        doc = sr.show(ws)
        version = rule_version(ws)
    except sr.RuleError as exc:
        problems.append(str(exc))
        lim, loop = sr.cost_limit(ws), sr.loop_limits(ws)
        doc = {"on": None, "why": f"whether the standing rule is on can't be told ({exc})",
               "event": None, "turned_on_by": None, "turned_on_at": None,
               "turned_on_source": None, "last_event": None,
               "list": [{"step": k, "words": sr.LIST[k], "mark": "not known",
                         "why": "whether the rule covers it can't be told, so it asks you"}
                        for k in sr.STEPS],
               "still_asks": list(sr.STILL_ASKS), "cost_limit": lim,
               "cost_limit_text": sr.limit_text(lim), "loop_limits": loop,
               "loop_limits_text": sr.loop_text(loop)}
        version = None
    for what, lim in (("cost limit", doc["cost_limit"]), ("loop limits", doc["loop_limits"])):
        if lim.get("problem"):
            problems.append(f"The {what} can't be read: {lim['problem']}")
    try:
        drafts = limit_drafts(ws)
    except (OSError, ValueError) as exc:
        drafts = []
        problems.append(f"The cluster change drafts (cluster-changes/) can't be read: {exc}")
    return dict(doc, problems=list(dict.fromkeys(problems)), version=version,
                cluster_sha=cluster_sha(ws), drafts=drafts, steps_all=list(sr.STEPS),
                loop_defaults=dict(sr.LOOP_DEFAULTS))


#: The environment variables the Config tab names (shown, never edited). A
#: value is shown only for those that hold a path, a URL or a flag; the
#: token file is shown as its path, never its contents.
CONFIG_ENV = (
    ("ASCENDER_UNATTENDED", "set by a scheduled session: every owner's choice is refused"),
    ("ASCENDER_WORKSPACE", "the workspace every command uses"),
    ("PROM_URL", "the Prometheus URL, instead of cluster.yaml's"),
    ("PROM_TOKEN_FILE", "the file that holds the Prometheus token (its contents are never "
                        "shown)"),
    ("KUBECONFIG", "the kubeconfig kubectl reads"),
)


def _env_rows(environ: Optional[Mapping[str, str]]) -> list[dict[str, Any]]:
    env = os.environ if environ is None else environ
    return [{"name": n, "means": means, "set": bool(str(env.get(n) or "").strip()),
             "value": str(env.get(n) or "").strip() or None} for n, means in CONFIG_ENV]


def _cluster_config(ws: Path, problems: list[str]) -> Optional[dict[str, Any]]:
    import yaml
    from ascender import standing_rule as sr
    from detectors.core import scope
    p = ws / "cluster.yaml"
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if not isinstance(doc, Mapping):
            raise ValueError("it is not a mapping")
        c = scope.cluster_from_dict(doc, source=str(p))
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError, scope.ScopeError) as exc:
        problems.append(f"cluster.yaml can't be read: {exc}")
        return None
    prom = dict(c.prometheus or {})
    kube = doc.get("kubernetes") if isinstance(doc.get("kubernetes"), Mapping) else {}
    guide_doc = doc.get("guide") if isinstance(doc.get("guide"), Mapping) else {}
    lim, loop = sr.cost_limit(ws), sr.loop_limits(ws)
    pools = []
    for pl in c.pools:
        pools.append({
            "id": pl.id, "namespace": pl.namespace,
            "server_label": f"{pl.server_label.name}={pl.server_label.value}"
            if pl.server_label else None,
            "model": pl.model, "gpu_type": pl.gpu_type,
            "expected_servers": pl.expected_servers,
            "expected_pods": dict(pl.expected_pods) if pl.expected_pods else None,
            "inference_pools": list(pl.inference_pools) or
            ([pl.inference_pool] if pl.inference_pool else []),
            "role_label": pl.role_label, "epp_mode": pl.epp_mode})
    return {"cluster_id": c.cluster_id,
            "prometheus_url": prom.get("url"), "ca_bundle": prom.get("ca_bundle"),
            "kube_context": (kube or {}).get("context"), "kube_server": (kube or {}).get("server"),
            "pools": pools,
            "epps": [{"name": x.name, "pool": x.pool, "role": x.role, "since": x.since}
                     for x in c.epps],
            "cost_limit_text": sr.limit_text(lim), "loop_limits_text": sr.loop_text(loop),
            "notify_command": guide_doc.get("notify_command")}


def _fitted_config(ws: Path, pools: Sequence[str], problems: list[str]) -> dict[str, Any]:
    from detectors.core import facts
    out: dict[str, Any] = {}
    for pid in pools:
        try:
            f = facts.load_fitting(ws, pid)
        except facts.FactsError as exc:
            out[pid] = {"problem": str(exc)}
            problems.append(f"rules/fitted.yaml for pool {pid}: {exc}")
            continue
        counts = {"on": 0, "off": 0, "blind": 0}
        for r in f.rules.values():
            counts[r.state] = counts.get(r.state, 0) + 1
        out[pid] = {"counts": counts, "fitted_on": f.fitted_on, "fitted_by": f.fitted_by,
                    "problem": None, "rules": sorted(f.rules)}
    return out


def _approved_config(ws: Path, problems: list[str]) -> list[dict[str, Any]]:
    import yaml
    from detectors.core import facts
    root = ws / facts.APPROVED_RULES_DIR
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.iterdir()):
        if p.suffix not in (".yaml", ".yml") or p.is_symlink() or not p.is_file():
            continue
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            out.append({"file": p.name, "ids": [], "problem": str(exc)})
            problems.append(f"{facts.APPROVED_RULES_DIR / p.name} can't be read: {exc}")
            continue
        rules = doc.get("rules") if isinstance(doc, Mapping) else None
        if isinstance(rules, list):
            ids = [str(r.get("id")) for r in rules if isinstance(r, Mapping) and r.get("id")]
        elif isinstance(doc, Mapping) and doc.get("id"):
            ids = [str(doc["id"])]
        else:
            ids = []
        out.append({"file": p.name, "ids": ids, "problem": None})
    return out


def _age_days(day: Optional[str], today: str) -> Optional[int]:
    try:
        return (dt.date.fromisoformat(today[:10]) - dt.date.fromisoformat(str(day)[:10])).days
    except (TypeError, ValueError):
        return None


def _baselines_config(ws: Path, pools: Sequence[str], problems: list[str]
                      ) -> dict[str, Any]:
    from ascender import ledger
    from ascender.rules import baselines_update as bu
    from detectors.core import facts
    today = ledger.now_text()[:10]
    try:
        events = [e for e in ledger.read(ledger.workspace_events(ws))
                  if e.get("kind") == bu.ADOPTED]
    except (OSError, ValueError) as exc:
        events = []
        problems.append(f"events.jsonl can't be read, so who put the baselines in use is not "
                        f"shown: {exc}")
    out: dict[str, Any] = {}
    for pid in pools:
        row: dict[str, Any] = {"problem": None, "rules": 0, "early": 0, "learned": 0,
                               "by_hand": 0, "newest": None, "age_days": None,
                               "adopted": None,
                               "draft_waits": bu.draft_path(ws, pid).is_file()}
        try:
            b = facts.load_baselines(ws, pid)
        except facts.FactsError as exc:
            row["problem"] = str(exc)
            problems.append(f"baselines/{pid}/: {exc}")
            out[pid] = row
            continue
        written: dict[str, Any] = {}
        for e in events:
            if e.get("pool_id") == pid:
                written.update((e.get("detail") or {}).get("wrote") or {})
        days = [r.baseline_date for r in b.rules.values() if r.baseline_date]
        row.update(rules=len(b.rules), early=sum(1 for r in b.rules.values() if r.early),
                   learned=sum(1 for rid, r in b.rules.items()
                               if rid in written and written[rid] == r.rule_fields()),
                   newest=max(days) if days else None)
        row["by_hand"] = row["rules"] - row["learned"]
        row["age_days"] = _age_days(row["newest"], today)
        last = next((e for e in reversed(events) if e.get("pool_id") == pid), None)
        if last:
            row["adopted"] = {"who": last.get("who"), "at": last.get("at"),
                              "source": last.get("source")}
        out[pid] = row
    return out


def config_view(workspace: Path, environ: Optional[Mapping[str, str]] = None
                ) -> dict[str, Any]:
    """What the Config tab shows, read only, with the command that changes
    each part: cluster.yaml (`ascender cluster change`), each pool's rules
    in rules/fitted.yaml (`ascender rules change`; the Goals and rules tab
    has every rule), the cluster rules in rules/approved/ (`ascender rules
    propose` / `approve`), each pool's baselines, and which environment
    variables are set (the token file as a path only). The files with no
    command, edited by hand, are in "hand_files" (hand_files.view). A file
    that can't be read is named in "problems"; the rest still shows."""
    ws = Path(workspace)
    problems: list[str] = []
    cluster = _cluster_config(ws, problems)
    pools = [p["id"] for p in (cluster or {}).get("pools") or []]
    from detectors.core import facts, scope
    from ascender.ui import hand_files
    hand = hand_files.view(ws, pools)
    problems += [f"{x['file']}: {x['problem']}" for x in hand if x["problem"]]
    # Read the drafts before "problems" is copied, so a drafts read problem shows.
    drafts = config_drafts(ws, problems)
    return {"cluster": cluster, "fitted": _fitted_config(ws, pools, problems),
            "approved": _approved_config(ws, problems),
            "baselines": _baselines_config(ws, pools, problems),
            "env": _env_rows(environ), "problems": list(dict.fromkeys(problems)),
            "cluster_sha": cluster_sha(ws), "fitted_sha": fitted_sha(ws),
            "drafts": drafts, "level_keys": list(facts.LEVEL_KEYS),
            "epp_modes": list(scope.EPP_MODES),
            "flag_levels": list(facts.FLAG_LEVELS), "hand_files": hand}


def fitted_sha(workspace: Path) -> str:
    """rules/fitted.yaml's sha256 now ("" when it can't be read): a rule
    change form carries it, so a change made since the page was drawn is
    caught."""
    from detectors.core import facts
    try:
        return hashlib.sha256(facts.fitted_path(workspace).read_bytes()).hexdigest()
    except OSError:
        return ""


def config_drafts(workspace: Path, problems: Optional[list[str]] = None
                  ) -> list[dict[str, Any]]:
    """The cluster.yaml and rule changes that wait on the owner's go: what,
    what they change, the inbox card and its short code. Read only."""
    from ascender import cluster_change as cc
    from ascender.rules import change, drafts
    ws = Path(workspace)
    out: list[dict[str, Any]] = []
    try:
        rows = cc.status(ws)
    except (OSError, ValueError) as exc:
        rows = []
        if problems is not None:
            problems.append(f"the cluster.yaml drafts can't be read: {exc}")
    for row in rows:
        if row.get("state") != "draft":
            continue
        try:
            dr = cc.load(ws, row["name"])
            item = cc._existing_item(ws, row["folder"], dr["sha256"])
        except (cc.ClusterChangeError, ValueError, OSError):
            continue
        if item and inbox.status(ws, {"item_id": item}) != "open":
            continue
        out.append({"kind": "cluster.yaml", "name": row["name"], "item": item,
                    "lines": row.get("lines") or [], "why": row.get("why"),
                    "code": dr["sha256"][:cc.CODE_LEN]})
    try:
        rows = change.status(ws)
    except (OSError, ValueError) as exc:
        rows = []
        if problems is not None:
            problems.append(f"the rule change drafts can't be read: {exc}")
    for row in rows:
        if row.get("state") != "draft":
            continue
        try:
            item = drafts._existing_item(ws, change.ITEM_KIND, row["folder"], row["sha256"])
        except (OSError, ValueError):
            item = None
        if item and inbox.status(ws, {"item_id": item}) != "open":
            continue
        out.append({"kind": "rules/fitted.yaml", "name": "change-" + row["name"],
                    "item": item, "code": row["sha256"][:12],
                    "lines": [f"{row['rule']} for pool {row['pool']}: {row['from']} -> "
                              f"{row['to']}"]})
    return out
