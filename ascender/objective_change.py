"""Changing a confirmed objective.yaml with the owner's yes (#406, phase 2: #490).

Owner, Dec 22 (decision 4 of #406): `ascender objective change` changes any
confirmed goal: a draft, the old and new side by side, then the owner's yes
with the short code. Until then a confirmed file could only be edited by
hand (`objective draft` refuses it). Editing by hand stays allowed.

    ascender objective change draft --file PROPOSED.yaml --why TEXT --by WHO [--name N]
    ascender objective change approve NAME --digest D --who W --quote "the owner's words"
    ascender objective change reject  NAME --digest D --who W [--note N]
    ascender objective change list
    ascender objective change show NAME

The same steps as `ascender cluster change` (ascender/cluster_change.py):

**1. Draft.** The whole proposed objective.yaml is given (`--file`) and
written beside the workspace's own, never over it:
`objective-changes/<name>/` holds `objective.yaml` (the proposed file),
`objective.diff` (a plain diff against the file now) and `change.json`
(`objective-change/1`: both files' sha256, why, who drafted it, and the
words below). Only a confirmed file is changed this way; a draft is still
changed with `objective draft`. A proposed file still marked `status:
draft` has that one line set to `confirmed` (the owner's yes on the change
is the yes on the new goals). It must pass `ascender objective check`. The
draft's sha256 is over the two file digests, so any change to either makes
another draft; its first 12 characters are the short code.

**2. Old and new side by side.** For each pool: each goal added, dropped
or changed, old and new, and each other setting that changes. For each
goal added or changed, the result each of the newest saved days (up to
DAYS) gets under the old goal and under the new one, from the day's own
raw data (ascender.goals, the day's result only). The values those days
had are shown as "what is normal", never as a suggested target.

**3. The owner's yes.** In chat: `approve NAME --digest CODE --who NAME
--quote "<the owner's words, with the code>"`. Refused unattended, for
anyone but a person, with a wrong or old code and with empty words. Every
check runs before the first write: objective.yaml is still the file the
draft was made from (else: draft again), the proposed file is still what
was drafted, and it still passes the check. Then a dated copy of the old
file (`objective.yaml.bak-<day>-<name>`), the new file (atomic), and one
`objective-changed` event with the owner's words and both sha256. Then the
main goal of every open finding of each pool whose goals changed is worked
out again (ascender.cases.main_goal), with a `goal-changed` event for each
one that moves. `reject` writes `objective-change-rejected` and changes no
file.

Every step is safe to run twice.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import ledger, objective, owner_files, unattended
from detectors.core import files, scope

SCHEMA = "objective-change/1"
ROOT = "objective-changes"
DRAFTED = "objective-change-drafted"
CHANGED = "objective-changed"
REJECTED = "objective-change-rejected"
CODE_LEN = objective.CODE_LEN
#: How many of the newest saved days the draft judges each new goal on.
DAYS = 7
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: A pool's settings other than its goals, as the draft names them.
_POOL_KEYS = ("priorities", "constraints", "changes_allowed", "notes", "slo")


class ObjectiveChangeError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_of(base_sha256: str, new_sha256: str) -> str:
    """The draft's sha256: over the file it is drafted from and the file it
    proposes, so a change to either is another draft."""
    text = json.dumps({"schema": SCHEMA, "base_sha256": base_sha256,
                       "new_sha256": new_sha256}, sort_keys=True, separators=(",", ":"))
    return _sha(text.encode("utf-8"))


def folder(ws: Path, name: str) -> Path:
    if not _NAME.match(str(name or "")):
        raise ObjectiveChangeError(f"{name!r} is not a draft name (lowercase letters, digits, "
                                   "dashes, at most 63)")
    return Path(ws) / ROOT / name


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).resolve().relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        return str(p)


def _current(ws: Path) -> tuple[bytes, Mapping[str, Any]]:
    """objective.yaml now: its bytes and goals. It must be confirmed."""
    try:
        data, _text, doc = objective._read_file(ws)
    except objective.ObjectiveError as exc:
        raise ObjectiveChangeError(str(exc)) from None
    if not isinstance(doc, Mapping) or doc.get("status") != "confirmed":
        raise ObjectiveChangeError(f"{objective.FILE} is not confirmed yet: change it with "
                                   "`ascender objective draft`, then confirm it")
    return data, doc


def _proposed(ws: Path, text: str, cluster: scope.Cluster) -> tuple[str, dict[str, Any]]:
    """The proposed text as it will be written, and its goals. A `status:
    draft` line is set to confirmed; the file must pass the check."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ObjectiveChangeError(f"the proposed {objective.FILE} is not valid YAML; nothing "
                                   "was drafted") from None
    if isinstance(doc, Mapping) and doc.get("status") == "draft":
        try:
            text = objective.confirmed_text(text, doc)
        except objective.ObjectiveError as exc:
            raise ObjectiveChangeError(f"the proposed file: {exc}") from None
        doc = yaml.safe_load(text)
    if not isinstance(doc, Mapping) or doc.get("status") != "confirmed":
        raise ObjectiveChangeError("the proposed file's status must be `confirmed` (or `draft`, "
                                   "which the draft sets to confirmed); nothing was drafted")
    try:
        errs = objective.checked(doc, cluster)
    except objective.ObjectiveError as exc:
        raise ObjectiveChangeError(f"the proposed file: {exc}") from None
    if errs:
        raise ObjectiveChangeError("the proposed file does not pass `ascender objective check`, "
                                   "so it is not drafted:\n  - " + "\n  - ".join(errs))
    return text, dict(doc)


# --------------------------------------------------------------------------- #
# Old and new, side by side
# --------------------------------------------------------------------------- #


def _goals_of(doc: Mapping[str, Any], pid: str) -> dict[str, dict[str, Any]]:
    pool = ((doc.get("pools") or {}).get(pid)) or {}
    return {str(g.get("id")): dict(g) for g in pool.get("goals") or [] if isinstance(g, Mapping)}


def _goal_words(g: Mapping[str, Any]) -> str:
    rest = {k: v for k, v in g.items() if k not in ("id", "what", "metric", "target")}
    tail = "; " + ", ".join(f"{k} {objective._value(v)}" for k, v in sorted(rest.items())) \
        if rest else ""
    return f"{g.get('what')} ({g.get('metric')} {g.get('target')}){tail}"


def changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """pool -> {goals: {id: (old, new)}, settings: {key: (old, new)}}, only
    what differs. A goal added has old None; a goal dropped has new None."""
    out: dict[str, dict[str, Any]] = {}
    pools = sorted(set((old.get("pools") or {})) | set((new.get("pools") or {})), key=str)
    for pid in pools:
        og, ng = _goals_of(old, pid), _goals_of(new, pid)
        diff_goals = {gid: (og.get(gid), ng.get(gid)) for gid in sorted(set(og) | set(ng))
                      if og.get(gid) != ng.get(gid)}
        op = ((old.get("pools") or {}).get(pid)) or {}
        np_ = ((new.get("pools") or {}).get(pid)) or {}
        keys = sorted((set(op) | set(np_)) - {"goals"}, key=str)
        settings = {k: (op.get(k), np_.get(k)) for k in keys if op.get(k) != np_.get(k)}
        if diff_goals or settings:
            out[str(pid)] = {"goals": diff_goals, "settings": settings}
    return out


def saved_days(ws: Path, n: int = DAYS) -> list[str]:
    """The newest `n` saved days with a verdict of record, oldest first."""
    root = Path(ws) / "snapshots"
    days = sorted((d.name for d in root.iterdir()
                   if d.is_dir() and _DAY.match(d.name)
                   and (d / "verdict" / "summary.json").is_file()),
                  reverse=True) if root.is_dir() else []
    return sorted(days[:n])


def _result(row: Mapping[str, Any]) -> str:
    if row.get("result") == "not known":
        return f"not known ({row.get('why')})"
    return f"{row.get('result')} ({row.get('value_text')})"


def day_results(ws: Path, cluster: scope.Cluster, diff: Mapping[str, Mapping[str, Any]],
                days: list[str]) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """pool -> goal id -> one row per saved day: the day's result under the
    old goal (None for a goal added) and under the new one, from the day's
    own raw data."""
    from ascender import goals as goalmod
    from ascender.windows import Series
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    wanted = {pid: [gid for gid, (_o, n) in d["goals"].items() if n is not None]
              for pid, d in diff.items()}
    wanted = {pid: ids for pid, ids in wanted.items() if ids and pid in cluster.pool_ids()}
    for day in days if wanted else []:
        try:
            views = goalmod.pool_views(ws, day, cluster)
            series = Series(Path(ws) / "snapshots" / day)
        except Exception as exc:  # noqa: BLE001 - one day that can't be read says so
            why = f"the day can't be read ({type(exc).__name__})"
            for pid, ids in wanted.items():
                for gid in ids:
                    out.setdefault(pid, {}).setdefault(gid, []).append(
                        {"day": day, "old": None, "new": {"result": "not known", "why": why}})
            continue
        for pid, ids in wanted.items():
            for gid in ids:
                o, n = diff[pid]["goals"][gid]
                row = {"day": day, "old": None, "new": None}
                for side, g in (("old", o), ("new", n)):
                    if g is None:
                        continue
                    try:
                        r = goalmod._day_row(g, views[pid], series, day)
                    except Exception as exc:  # noqa: BLE001 - not known, with why
                        r = {"result": "not known",
                             "why": f"it can't be worked out ({type(exc).__name__})"}
                    row[side] = {k: r.get(k) for k in ("result", "value", "unit",
                                                       "value_text", "why")
                                 if r.get(k) is not None}
                out.setdefault(pid, {}).setdefault(gid, []).append(row)
    return out


def _normal(rows: list[Mapping[str, Any]]) -> Optional[str]:
    """The values the saved days had, lowest to highest: what is normal."""
    vals = [(r["new"]["value"], r["new"]["value_text"]) for r in rows
            if (r.get("new") or {}).get("value") is not None]
    if not vals:
        return None
    lo, hi = min(vals), max(vals)
    span = lo[1] if lo[1] == hi[1] else f"{lo[1]} to {hi[1]}"
    return (f"what is normal: {span} over {len(vals)} saved day{'s' if len(vals) != 1 else ''} "
            "(the values those days had; not a suggested target)")


def explain_lines(diff: Mapping[str, Mapping[str, Any]],
                  days: Mapping[str, Mapping[str, list[Mapping[str, Any]]]],
                  n_days: int) -> list[str]:
    out: list[str] = []
    for pid, d in diff.items():
        out.append(f"pool {pid}:")
        for k, (o, n) in d["settings"].items():
            out.append(f"  {k}: now {objective._value(o) if o is not None else '(none)'}; "
                       f"new {objective._value(n) if n is not None else '(none)'}")
        for gid, (o, n) in d["goals"].items():
            if o is None:
                out.append(f"  goal {gid} added: {_goal_words(n)}")
            elif n is None:
                out.append(f"  goal {gid} dropped (now: {_goal_words(o)})")
            else:
                out.append(f"  goal {gid} changed:")
                out.append(f"    now: {_goal_words(o)}")
                out.append(f"    new: {_goal_words(n)}")
            if n is None:
                continue
            rows = (days.get(pid) or {}).get(gid) or []
            if not rows:
                out.append("    no saved day to judge it on yet" if n_days == 0 else
                           "    the saved days were not judged for this pool")
                continue
            out.append("    each saved day, under the goal now and the new one:")
            for r in rows:
                now = _result(r["old"]) if r.get("old") else "(no such goal)"
                out.append(f"      {r['day']}: now {now}; new {_result(r['new'])}")
            normal = _normal(rows)
            if normal:
                out.append(f"    {normal}")
    return out


# --------------------------------------------------------------------------- #
# Draft, load, list
# --------------------------------------------------------------------------- #


def _events(ws: Path) -> list[dict[str, Any]]:
    return ledger.read(ledger.workspace_events(ws))


def load(ws: Path, name: str) -> dict[str, Any]:
    d = folder(ws, name)
    p = d / "change.json"
    if not d.is_dir() or d.is_symlink() or not p.is_file():
        raise ObjectiveChangeError(f"no objective change draft {_rel(ws, d)}/change.json")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:    # not UTF-8 or not JSON: one line, no traceback
        raise ObjectiveChangeError(f"{_rel(ws, p)} can't be read ({type(exc).__name__}); "
                                   "draft the change again") from None
    if not isinstance(doc, dict):
        raise ObjectiveChangeError(f"{_rel(ws, p)} can't be read (not a JSON object); draft the "
                                   "change again")
    if doc.get("schema") != SCHEMA:
        raise ObjectiveChangeError(f"{_rel(ws, p)}: schema must be {SCHEMA}")
    return dict(doc, folder=d, name=name,
                sha256=sha_of(str(doc.get("base_sha256")), str(doc.get("new_sha256"))))


def _decided(ws: Path, name: str) -> Optional[dict[str, Any]]:
    """The owner's last approval or rejection of this draft."""
    for e in reversed(_events(ws)):
        if e.get("kind") in (CHANGED, REJECTED) and \
                (e.get("detail") or {}).get("name") == name and \
                e.get("source") in ledger.HUMAN_SOURCES:
            return e
    return None


def _free_name(ws: Path, day: str) -> str:
    base, name, n = f"{day}-goals", f"{day}-goals", 2
    while (folder(ws, name) / "change.json").is_file() and _decided(ws, name) is not None:
        name, n = f"{base}-{n}", n + 1
    return name


def draft(ws: Path, *, file: Path, why: str, by: str, name: Optional[str] = None,
          at: Optional[str] = None) -> dict[str, Any]:
    """Write the proposed objective.yaml beside the file (never over it),
    its diff, the old and new side by side, and an event. Safe to run
    twice: the same file on the same objective.yaml gives the same draft."""
    ws = Path(ws)
    why = " ".join(str(why or "").split())
    if not why:
        raise ObjectiveChangeError("say why (--why): the reason goes in the draft and the "
                                   "history")
    by = str(by or "").strip()
    if not by:
        raise ObjectiveChangeError("say who drafts it (--by)")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    base, old_doc = _current(ws)
    fp = Path(file).expanduser()
    if not fp.is_file():
        raise ObjectiveChangeError(f"no file {fp}")
    try:
        given = fp.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ObjectiveChangeError(f"{fp} is not UTF-8 text; nothing was drafted") from None
    new_text, new_doc = _proposed(ws, given, cluster)
    new_bytes = new_text.encode("utf-8")
    if new_bytes == base:
        raise ObjectiveChangeError(f"no change: the proposed file is {objective.FILE} as it is")
    try:
        diff_ = changes(old_doc, new_doc)
    except (TypeError, AttributeError):
        # The proposed file passed the check, so the file now is the one
        # with a value of the wrong kind (it may be edited by hand).
        raise ObjectiveChangeError(f"{objective.FILE} now holds a value of the wrong kind, so "
                                   "the old and new can't be set side by side; nothing was "
                                   "drafted. Run `ascender objective check`, then fix "
                                   f"{objective.FILE} by hand") from None
    if not diff_:
        raise ObjectiveChangeError("no change to any goal or setting: the proposed file differs "
                                   f"from {objective.FILE} only in its layout or comments; edit "
                                   "it by hand for that")
    at = at or ledger.now_text()
    name = name or _free_name(ws, at[:10])
    d = folder(ws, name)
    base_sha, new_sha = _sha(base), _sha(new_bytes)
    digest = sha_of(base_sha, new_sha)
    had = d / "change.json"
    if had.is_file():
        prev = load(ws, name)
        last = _decided(ws, name)
        if prev["sha256"] != digest and last is not None and last.get("kind") == CHANGED:
            raise ObjectiveChangeError(f"objective change {name} was approved "
                                       f"({last['event_id']}); draft the next change under a "
                                       "new name (--name)")
    days = saved_days(ws)
    lines = explain_lines(diff_, day_results(ws, cluster, diff_, days), len(days))
    diff_text = "".join(difflib.unified_diff(
        base.decode("utf-8").splitlines(keepends=True), new_text.splitlines(keepends=True),
        fromfile=f"{objective.FILE} (now)", tofile=f"{ROOT}/{name}/{objective.FILE} (proposed)"))
    doc = {"schema": SCHEMA, "name": name, "base_sha256": base_sha, "new_sha256": new_sha,
           "why": why, "by": by, "pools": sorted(diff_), "days": days, "lines": lines}
    if had.is_file():
        prev_doc = json.loads(had.read_text(encoding="utf-8"))
        if sha_of(str(prev_doc.get("base_sha256")), str(prev_doc.get("new_sha256"))) == digest:
            doc["when"] = prev_doc.get("when")
    doc["when"] = doc.get("when") or at
    d.mkdir(parents=True, exist_ok=True)
    for fname, body in ((objective.FILE, new_text), ("objective.diff", diff_text),
                        ("change.json", json.dumps(doc, indent=1) + "\n")):
        p = d / fname
        if not p.is_file() or p.read_text(encoding="utf-8") != body:
            files.atomic_write_text(p, body)
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        DRAFTED, who=by, source="agent", cluster_id=cluster.cluster_id, pool_id=ledger.CLUSTER,
        key=[DRAFTED, name, digest], at=at,
        detail={"name": name, "draft": _rel(ws, d), "sha256": digest, "base_sha256": base_sha,
                "new_sha256": new_sha, "why": why, "pools": doc["pools"]})])
    return {"name": name, "folder": _rel(ws, d), "sha256": digest, "code": digest[:CODE_LEN],
            "lines": lines, "diff": diff_text}


def status(ws: Path) -> list[dict[str, Any]]:
    """Every objective change draft and where it stands."""
    out = []
    root = Path(ws) / ROOT
    p = Path(ws) / objective.FILE
    now = _sha(p.read_bytes()) if p.is_file() else None
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if not (d / "change.json").is_file():
            continue
        try:
            dr = load(ws, d.name)
        except (ObjectiveChangeError, ValueError) as exc:
            out.append({"name": d.name, "folder": _rel(ws, d), "state": f"unreadable: {exc}"})
            continue
        last = _decided(ws, d.name)
        state = "draft"
        if last is not None:
            state = ("approved" if last["kind"] == CHANGED else "rejected") + \
                ("" if (last.get("detail") or {}).get("sha256") == dr["sha256"]
                 else " (the draft changed after)")
        elif now != dr["base_sha256"]:
            state = f"out of date ({objective.FILE} changed since; draft again)"
        out.append({"name": d.name, "folder": _rel(ws, d), "sha256": dr["sha256"],
                    "state": state, "why": dr.get("why"), "lines": dr.get("lines") or []})
    return out


def card_text(ws: Path, dr: Mapping[str, Any]) -> str:
    """The draft in words, for the owner: old and new, each saved day's
    result, the diff, the short code and how to answer."""
    code = dr["sha256"][:CODE_LEN]
    diff = (dr["folder"] / "objective.diff").read_text(encoding="utf-8")
    lines = [f"{dr['by']} asks to change `{objective.FILE}` (confirmed goals).", "",
             f"Why: {dr['why']}", ""]
    lines += list(dr.get("lines") or [])
    lines += ["", f"The proposed file: `{_rel(ws, dr['folder'])}/{objective.FILE}` (the file now "
              "is not changed until you say yes).", "", "The edit:", "", "```diff",
              diff.rstrip("\n"), "```", "", f"Draft sha256: `{dr['sha256']}`",
              f"Short code: `{code}`", "",
              "With your yes, Ascender keeps a dated copy of the old file "
              f"(`{objective.FILE}.bak-<day>-{dr['name']}`), writes the new one, records your "
              "words and works out the main goal of each open finding of the pools again. If "
              f"{objective.FILE} changes before that, the yes is refused: draft again.", "",
              "In chat: reply with the short code, and the agent runs "
              f"`ascender objective change approve {dr['name']} --digest {code} --who <you> "
              "--quote \"<your reply>\"`. To say no: "
              f"`ascender objective change reject {dr['name']} --digest {code} --who <you>`.", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# The owner's yes or no
# --------------------------------------------------------------------------- #


def decide(ws: Path, name: str, choice: str, *, digest: str, who: str,
           quote: Optional[str] = None, note: Optional[str] = None,
           at: Optional[str] = None,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's yes (`approve`) or no (`reject`) on a draft, named by its
    sha256 (12+ characters), in chat. Every check runs before the first
    write. A yes needs the owner's words, holding the short code. Refused
    unattended and for anyone but a person. Safe to run twice."""
    from ascender import cluster_change
    what = "changing objective.yaml" if choice == "approve" else "rejecting an objective change"
    unattended.refuse_if_set(what, environ)
    if choice not in ("approve", "reject"):
        raise ObjectiveChangeError("the choice is approve (the yes) or reject")
    try:
        who = cluster_change._person(who, what)
    except cluster_change.ClusterChangeError as exc:
        raise ObjectiveChangeError(str(exc)) from None
    ws = Path(ws)
    dr = load(ws, name)
    now = dr["sha256"]
    code = now[:CODE_LEN]
    want = str(digest or "").strip().lower()
    last = _decided(ws, name)
    if last is not None:
        det = last.get("detail") or {}
        if len(want) >= CODE_LEN and str(det.get("sha256", "")).startswith(want):
            if (last["kind"] == CHANGED) == (choice == "approve"):
                return {"state": "already", "name": name, "event": last["event_id"],
                        "was": last["kind"]}
            # the other answer on the same draft: never "already", which reads as done
            if last["kind"] == CHANGED:
                raise ObjectiveChangeError(f"objective change {name} was already approved "
                                           f"({last['event_id']}) and {objective.FILE} was "
                                           "changed; to undo it, draft a new change")
            raise ObjectiveChangeError(f"objective change {name} was rejected "
                                       f"({last['event_id']}); nothing was written. To make "
                                       "this change after all, draft it again (the new draft "
                                       "gets a name of its own)")
        if last["kind"] == CHANGED:
            raise ObjectiveChangeError(f"objective change {name} is already approved; draft a "
                                       "new change")
    if len(want) < CODE_LEN or not now.startswith(want):
        raise ObjectiveChangeError(f"objective change {name} changed since it was shown (its "
                                   f"short code is {code}, the answer names {want or 'none'}); "
                                   f"show it again (`ascender objective change show {name}`)")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    base = {"name": name, "draft": _rel(ws, dr["folder"]), "sha256": now,
            "base_sha256": dr["base_sha256"], "new_sha256": dr["new_sha256"],
            "why": dr.get("why"), "pools": dr.get("pools") or [], "note": note}
    if choice == "reject":
        ev = ledger.make(REJECTED, who=who, source="chat", cluster_id=cluster.cluster_id,
                         pool_id=ledger.CLUSTER, key=["reject", name, now], at=at, detail=base)
        ledger.append(ledger.workspace_events(ws), [ev])
        return {"state": "rejected", "name": name, "event": ev["event_id"]}
    quote = str(quote or "")
    if not quote.strip():
        raise ObjectiveChangeError("a yes needs the owner's own words (--quote), with the short "
                                   "code")
    if code not in quote:
        raise ObjectiveChangeError(f"the owner's words do not hold this draft's short code "
                                   f"({code}); a yes names it")
    p = ws / objective.FILE
    data = p.read_bytes() if p.is_file() else b""
    if _sha(data) != dr["base_sha256"]:
        raise ObjectiveChangeError(f"{objective.FILE} changed since the draft (its sha256 is "
                                   f"{_sha(data)[:CODE_LEN]}..., the draft was made from "
                                   f"{dr['base_sha256'][:CODE_LEN]}...); nothing was written. "
                                   "Draft again")
    new_path = dr["folder"] / objective.FILE
    new_bytes = new_path.read_bytes() if new_path.is_file() else b""
    if _sha(new_bytes) != dr["new_sha256"]:
        raise ObjectiveChangeError(f"{_rel(ws, new_path)} is not the file that was drafted; "
                                   "nothing was written. Draft again")
    _proposed(ws, new_bytes.decode("utf-8"), cluster)   # it must still pass the check
    at = at or ledger.now_text()
    backup = ws / f"{objective.FILE}.bak-{at[:10]}-{name}"
    if backup.exists() and backup.read_bytes() != data:
        backup = ws / f"{objective.FILE}.bak-{at[:10]}-{name}-{_sha(data)[:8]}"
    if not backup.exists():
        files.atomic_write_text(backup, data.decode("utf-8"))
    before = owner_files.read(p)
    files.atomic_write_text(p, new_bytes.decode("utf-8"))
    ev = ledger.make(CHANGED, who=who, source="chat", cluster_id=cluster.cluster_id,
                     pool_id=ledger.CLUSTER, key=["approve", name, now], at=at,
                     detail=dict(base, quote=quote, short_code=code, backup=_rel(ws, backup),
                                 lines=list(dr.get("lines") or []),
                                 owner_files=[owner_files.stamp(ws, p, before)]))
    ledger.append(ledger.workspace_events(ws), [ev])
    from ascender.cases import main_goal
    moved = main_goal.refresh_open(ws, at=at, pools=dr.get("pools") or [],
                                   what=f"objective change {name}", who=who, source="chat")
    return {"state": "approved", "name": name, "event": ev["event_id"],
            "backup": _rel(ws, backup), "goals_moved": moved}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _run(args: Any) -> int:
    import os
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        if args.action == "list":
            rows = status(ws)
            for r in rows:
                print(f"{r['name']}: {r['state']}"
                      + (f" (short code {r['sha256'][:CODE_LEN]})" if r.get("sha256") else ""))
                for line in r.get("lines") or []:
                    print(f"  {line}")
            if not rows:
                print(f"no objective change draft ({ROOT}/<name>/)")
            return 0
        if args.action == "show":
            print(card_text(ws, load(ws, args.name)))
            return 0
        if args.action == "draft":
            res = draft(ws, file=Path(args.file), why=args.why, by=args.by, name=args.name)
            print(f"objective change {res['name']} ({res['folder']}, short code {res['code']})")
            for line in res["lines"]:
                print(f"  {line}")
            print(f"{objective.FILE} is not changed until the owner says yes with the code "
                  f"{res['code']}; then:")
            print(f"  ascender objective change approve {res['name']} --digest {res['code']} "
                  "--who <name> --quote \"<their words>\"")
            return 0
        res = decide(ws, args.name, args.action, digest=args.digest, who=args.who,
                     quote=getattr(args, "quote", None), note=args.note)
        print(f"objective change {res['name']}: {res['state']} (event {res['event']})"
              + (f"; the old file is kept as {res['backup']}" if res.get("backup") else ""))
        for line in res.get("goals_moved") or []:
            print(f"  {line}")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ObjectiveChangeError, ledger.EventError, scope.ScopeError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    """`ascender objective change ...`, under `ascender objective`."""
    q = sub.add_parser("change", help="change confirmed goals: a draft, the old and new side "
                                      "by side, then the owner's yes")
    csub = q.add_subparsers(dest="action", required=True)

    def ws(c: Any) -> Any:
        c.add_argument("--workspace", default=None)
        c.set_defaults(func=_run)
        return c

    c = ws(csub.add_parser("draft", help="write the proposed objective.yaml beside the file "
                                         "and show the old and new side by side"))
    c.add_argument("--file", required=True, help="the whole proposed objective.yaml")
    c.add_argument("--why", required=True, help="the reason (goes in the draft and the history)")
    c.add_argument("--by", required=True, help="who drafts it")
    c.add_argument("--name", default=None, help="the draft's name (default: <day>-goals)")
    c = ws(csub.add_parser("approve", help="the owner's yes on a draft (chat)"))
    c.add_argument("name")
    c.add_argument("--digest", required=True, help="the short code (12 characters)")
    c.add_argument("--who", required=True, help="the owner's name")
    c.add_argument("--quote", required=True, help="the owner's reply, word for word, with the "
                                                  "short code")
    c.add_argument("--note", default=None)
    c = ws(csub.add_parser("reject", help="the owner's no on a draft (chat)"))
    c.add_argument("name")
    c.add_argument("--digest", required=True)
    c.add_argument("--who", required=True)
    c.add_argument("--note", default=None)
    ws(csub.add_parser("list", help="each objective change draft and where it stands"))
    c = ws(csub.add_parser("show", help="a draft in words: old and new, each saved day, the "
                                        "short code"))
    c.add_argument("name")
