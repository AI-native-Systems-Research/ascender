"""The case record and the local work queue (plan Phase 3, decision B5).

One folder per case, `cases/<case-id>/`:

    case.json      the record: every field the design's ledger lists. Fields
                   that later stages fill are there from the start, empty,
                   so a reader can tell "not yet" from "missing".
    events.jsonl   every change, and every human choice (ascender.ledger)
    grouping.md    why these signals are one case (written by the grouping)

A case ID is `<pool>-<YYYYMMDD of its baseline snapshot>-<cause label>`, so
it says what it is about and never changes. A clash gets `-2`, `-3`.

Stages (Phase 4 runs them; ascender.cases.stages):
    open, plan, plan-review, run, draft-answer, verdict, action, follow-up, closed
Waiting states: waiting-rung3, paused-stale. A config-only case at rung 3
waits as `waiting-rung3` (Phase 7) from its hand-off until its results are
imported or the owner gives up on them; nothing times it out. While a stage waits on the
owner (a blind spot), `waiting` says so: `blind-spot`. A case paused as
stale (Phase 5) has `waiting: paused-stale` and a `stale` record; the
owner's choice moves that record into `stale_history`.

Open cases are ordered by the priority of the goal they affect (1 first),
then by when they opened. A case linked to no goal comes after the rest.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

from ascender import ledger
from detectors.core import files

SCHEMA = "case/1"
CASES = "cases"
CASE_FILE = "case.json"
EVENTS_FILE = "events.jsonl"
GROUPING_FILE = "grouping.md"
STAGES = ("open", "plan", "plan-review", "run", "draft-answer", "verdict", "action",
          "follow-up", "closed")
WAITING = ("waiting-rung3", "paused-stale")
#: Paused by the staleness check (Phase 5): every stage step refuses until
#: the owner chooses (ascender.cases.staleness).
PAUSED_STALE = "paused-stale"
#: Parked: the owner said nobody can tell a value Open needs (the commit the
#: pool runs, say), and the evidence is the same as then, so nobody is asked
#: again; `parked` says what holds it. Ascender looks again by itself once
#: the evidence changes (owner, 2026-12-04; ascender.cases.stages.park_check).
PARKED = "parked-unknown"
#: How a case may end: by the owner (Phase 3), after its verdict (Phase 4),
#: with its plan denied (Phase 4), or resolved by a change (the owner's
#: choice on a case paused as stale, Phase 5), or after its action (Phase
#: 6): an issue or question filed, the action rejected by the owner, or a
#: shipped change after its follow-up. A resolved or shipped case takes no
#: repeats: if its symptoms come back, a new case opens. A replaced case (the
#: owner's new-finding choice on a case paused as stale after its answer was
#: final, Phase 5) names the new case in `closed.into`; the new one holds its
#: flags, so later sightings go there.
CLOSED_AS = ("nothing-to-do", "cant-tell", "merged", "duplicate", "denied", "resolved",
             "filed", "rejected", "shipped", "replaced")
#: A closed case that ended like this takes later sightings as repeats and
#: reopens only through a change signal or the owner. A denied plan counts:
#: the owner said no, and the next sighting should not start it again. So
#: does a rejected action, and a filed issue (the fix is upstream's now).
REPEAT_INTO = ("nothing-to-do", "cant-tell", "denied", "filed", "rejected")
#: Fields given once and never taken away (issue #148): the short number
#: and the measured part of the title.
ONCE = ("number", "first_measured")
LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
#: How a done finding ended (CLOSED_AS), in the words a person reads
#: (findings guide design, owner 2026-11-25, "Words": a closed case is
#: "done", with how it ended). The stored values keep their names.
ENDED_WORDS = {"nothing-to-do": "nothing to do", "cant-tell": "can't tell from here",
               "merged": "merged into another finding",
               "duplicate": "a duplicate of another finding", "denied": "plan denied",
               "resolved": "resolved by a change", "filed": "issue filed",
               "rejected": "work item rejected", "shipped": "shipped",
               "replaced": "replaced by a new finding"}


class CaseError(ValueError):
    pass


def cases_dir(workspace: Path) -> Path:
    return Path(workspace) / CASES


def case_dir(workspace: Path, case_id: str) -> Path:
    return cases_dir(workspace) / case_id


#: How deep this thread is in `locked`, per cases/ folder, so a save that
#: gives a number (numbers.take) can take the lock it already holds.
_held = threading.local()


@contextlib.contextmanager
def locked(workspace: Path) -> Iterator[None]:
    """An exclusive lock on cases/ (issue #148): held while case.json is
    read and written back by `save`, and while the short-ID counter is
    read, raised and written. It is a flock on the folder, the way the rule
    pack locks its history file, because each write swaps the file itself.
    The same thread may take it again inside; other threads and processes
    wait."""
    import fcntl  # stdlib, POSIX only
    d = cases_dir(workspace)
    d.mkdir(parents=True, exist_ok=True)
    key = str(d.resolve())
    depth = getattr(_held, "depth", None)
    if depth is None:
        depth = _held.depth = {}
    if depth.get(key):
        depth[key] += 1
        try:
            yield
        finally:
            depth[key] -= 1
        return
    fd = os.open(d, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        depth[key] = 1
        try:
            yield
        finally:
            depth[key] = 0
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def normalize_label(text: str) -> str:
    """A cause label: lower case, words joined by '-', at most 64 characters."""
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    label = "-".join(words)[:64].strip("-")
    if not LABEL.match(label):
        raise CaseError(f"cause label {text!r}: use 3 to 64 letters, digits and '-'")
    return label


def new_case(*, case_id: str, cluster_id: str, pool_id: str, namespace: Optional[str],
             title: str, cause_label: str, baseline: Mapping[str, Any],
             goal: Mapping[str, Any], opened_by: str, opened_from: str,
             at: Optional[str] = None) -> dict[str, Any]:
    return {
        "schema": SCHEMA, "case_id": case_id, "cluster_id": cluster_id, "pool_id": pool_id,
        "namespace": namespace, "also_pools": [],
        "status": "open", "stage": "open", "waiting": None,
        "closed": None,                       # {as, reason, who, source, at}
        "title": title, "cause_label": cause_label,
        "questions": [],                      # typed questions: {text, who, at}
        "opened_at": at or ledger.now_text(), "opened_by": opened_by,
        "opened_from": opened_from,           # signals | question | split | follow-up | stale
        "baseline": dict(baseline),           # the snapshot frozen at Open
        # The main goal (ascender.cases.main_goal): {goal_id, priority, why,
        # step, result, chosen, linked}.
        "goal": dict(goal),
        "signals": [],                        # see add_signal
        "repeats": [],                        # sightings after a nothing-to-do close
        "grouping": {"file": GROUPING_FILE, "by": []},
        "links": {"merged_into": None, "merged_from": [], "split_from": None,
                  "split_into": [], "related": []},
        "due": [],                            # {kind, on, why, noted}
        # Filled by later stages (Phase 4 on). Empty means "not yet".
        "plan": None, "rung": None, "approvals": [], "launches": [],
        "cost": {"spent": None, "note": "nothing spent yet"},
        "predicted_gain": None, "side_effects_to_watch": [],
        "measured_gain": {"sim2real": None, "production": None},
        "side_effects_seen": None, "verdict": None, "evidence_links": [],
        "conditions": {}, "workaround": None, "hand_score": None,
        "studies": [], "checkouts": [],
        # Phase 4: values the owner supplied (blind spots), the questions
        # asked, the draft answer and the final answer.
        "supplied_facts": [], "blind_spots": [], "draft": None, "answer": None,
        # Phase 5: a pause as stale (ascender.changes.stale), the owner's
        # past choices on it, and baselines replaced by a re-baseline.
        "stale": None, "stale_history": [], "baseline_history": [],
        # Phase 7: the rung 3 hand-off (ascender.cases.rung3) and the past
        # ones it replaced.
        "rung3": None, "rung3_history": [],
        # The cheap loop (ascender.cases.loop): {study, steps (in that
        # study), captures (for the finding), last: {step, lead, look, cost,
        # new_facts, settled, kinds_ruled_out, at, leads_version}}. `ascender case leads` adds to it
        # at each loop step. None: no loop step yet.
        "loop": None,
        # The study's exits (ascender.cases.exits): the escalation that
        # started this round ({to, rung, lead, setting | module, look_for,
        # request, round, at, by}), and the ideas this round names as
        # untested ([{lead, setting, sim_check, rung3, why, at, by}]). Both
        # are set aside with the round.
        "escalation": None, "untested": [],
        # Issue #148: the finding's short number (F-33, ascender.cases.numbers)
        # and the measured part of its title (ascender.cases.measured). Both
        # are given once, when the finding is first saved, and never change.
        "number": None, "first_measured": None,
    }


def _agent_links(sig: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The goal links an agent made on a flag (ascender.cases.main_goal):
    the only ones a flag keeps; the rest are worked out again."""
    return [dict(x) for x in sig.get("goals") or []
            if isinstance(x, Mapping) and x.get("from") == "agent"]


def add_signal(case: dict[str, Any], sig: Mapping[str, Any]) -> bool:
    """Record a sighting of a signal in the case. True when something changed.
    The goal links an agent made on the flag (`goals`) come with it."""
    day = str(sig["snapshot_id"])
    links = _agent_links(sig)
    for s in case["signals"]:
        if s["fingerprint"] == sig["fingerprint"]:
            have = {x.get("goal_id") for x in _agent_links(s)}
            more = [x for x in links if x.get("goal_id") not in have]
            if more:
                s["goals"] = list(s.get("goals") or []) + more
            if day in s["days"]:
                return bool(more)
            s["days"] = sorted(set(s["days"]) | {day})
            s["levels"][day] = sig.get("level")
            s["first_seen"], s["last_seen"] = s["days"][0], s["days"][-1]
            return True
    case["signals"].append({
        "fingerprint": sig["fingerprint"], "key": dict(sig["key"]),
        "key_text": sig.get("key_text"), "source": sig.get("source"), "what": sig.get("what"),
        "pool_id": sig.get("pool_id"), "title": sig.get("title"),
        "first_seen": day, "last_seen": day, "days": [day], "levels": {day: sig.get("level")},
        **({"goals": links} if links else {})})
    return True


def held_round(case: Mapping[str, Any]) -> bool:
    """True when a finding back at Open or Plan still holds a finished round:
    its plan approved, a draft or final answer, or a verdict. A change's
    reopen leaves a finding so (the tick does not load the stage code), as
    did any reopen before reopens set the old round aside;
    stages.finish_reopen sets it aside, and `ascender case open` does too."""
    if case.get("status") != "open" or case.get("stage") not in ("open", "plan"):
        return False
    return bool((case.get("plan") or {}).get("approved")
                or any(case.get(k) for k in ("draft", "answer", "verdict")))


def mark_closed(case: dict[str, Any], closed: Mapping[str, Any]) -> None:
    """Close the case: status and stage "closed", the `closed` record, and
    nothing left waiting. A pause by a change that nobody chose on ends
    with it: its record moves into `stale_history`, marked as ended by the
    close (a closed finding waits on nothing; a later change re-checks it
    as a done finding)."""
    case["status"], case["stage"] = "closed", "closed"
    case["closed"] = dict(closed)
    rec = case.get("stale")
    if rec and not rec.get("choice"):
        rec = dict(rec, choice=None, ended_by_close={"as": closed.get("as"),
                                                     "who": closed.get("who"),
                                                     "at": closed.get("at")})
        case.setdefault("stale_history", []).append(rec)
    case["stale"] = None
    case["waiting"] = None


def ended_words(case: Mapping[str, Any]) -> str:
    """How a done finding ended, in plain words ("nothing to do"). A merged
    one names the finding it went into."""
    as_ = (case.get("closed") or {}).get("as")
    into = (case.get("links") or {}).get("merged_into")
    if as_ in ("merged", "duplicate") and into:
        return ("merged into " if as_ == "merged" else "a duplicate of ") + str(into)
    if as_ == "replaced" and (case.get("closed") or {}).get("into"):
        return f"replaced by {case['closed']['into']}"
    return ENDED_WORDS.get(as_, str(as_ or "how it ended is not recorded"))


def state_words(case: Mapping[str, Any]) -> str:
    """A finding's state as a person reads it (findings guide design, owner
    2026-11-25, "Words"): "in progress (plan)", or "done (nothing to do)".
    The stored status stays "open" or "closed"."""
    if case.get("status") == "closed":
        return f"done ({ended_words(case)})"
    return f"in progress ({case.get('stage')})"


def count_words(n: int, word: str) -> str:
    """'1 flag', '2 flags'."""
    return f"{n} {word}" + ("" if n == 1 else "s")


def fingerprints(case: Mapping[str, Any]) -> set[str]:
    return {s["fingerprint"] for s in case.get("signals") or []}


class LocalWorkQueue:
    """The work queue seam, local version: cases as folders of JSON files."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    # -- reading ---------------------------------------------------------- #

    def all(self) -> list[dict[str, Any]]:
        d = cases_dir(self.workspace)
        out = []
        for p in sorted(d.glob(f"*/{CASE_FILE}")) if d.is_dir() else []:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        return out

    def get(self, case_id: str) -> dict[str, Any]:
        p = case_dir(self.workspace, case_id) / CASE_FILE
        if not p.is_file():
            raise CaseError(f"no finding {case_id!r} (looked for {p})")
        return json.loads(p.read_text(encoding="utf-8"))

    def open_cases(self, pool_id: Optional[str] = None) -> list[dict[str, Any]]:
        return [c for c in self.all() if c["status"] == "open"
                and (pool_id is None or c["pool_id"] == pool_id
                     or pool_id in c.get("also_pools") or [])]

    def closed_cases(self, pool_id: Optional[str] = None) -> list[dict[str, Any]]:
        return [c for c in self.all() if c["status"] == "closed"
                and (pool_id is None or c["pool_id"] == pool_id)]

    def with_fingerprint(self, fp: str, *, status: str = "open") -> list[dict[str, Any]]:
        return [c for c in self.all() if c["status"] == status and fp in fingerprints(c)]

    def with_label(self, label: str, *, pool_id: Optional[str], status: str = "open"
                   ) -> list[dict[str, Any]]:
        return [c for c in self.all() if c["status"] == status and c["cause_label"] == label
                and (pool_id is None or c["pool_id"] == pool_id)]

    def events(self, case_id: str) -> list[dict[str, Any]]:
        return ledger.read(case_dir(self.workspace, case_id) / EVENTS_FILE)

    def ordered(self, goals: Mapping[str, Mapping[str, int]]) -> list[dict[str, Any]]:
        """Open cases, most important goal first. `goals`: pool -> goal -> priority."""
        def rank(c: Mapping[str, Any]) -> tuple:
            gid = (c.get("goal") or {}).get("goal_id")
            pr = (goals.get(c["pool_id"]) or {}).get(gid) if gid else None
            return (pr is None, pr if pr is not None else 0, c["opened_at"], c["case_id"])
        return sorted(self.open_cases(), key=rank)

    # -- writing ---------------------------------------------------------- #

    def new_id(self, pool_id: str, snapshot_id: str, label: str) -> str:
        base = f"{pool_id}-{snapshot_id.replace('-', '')}-{label}"
        cid, n = base, 1
        while case_dir(self.workspace, cid).exists():
            n += 1
            cid = f"{base}-{n}"
        return cid

    def save(self, case: Mapping[str, Any]) -> Path:
        """Write case.json. The first save of a finding (it opens) gives it
        its number and its measured part (ONCE); a later save from a copy
        read before they were given keeps them. The caller's dict gets them
        too. The read and the write are under the cases/ lock, so the tick
        adding a number or a measured part to an older finding at the same
        time is neither lost nor undoes this save."""
        p = case_dir(self.workspace, case["case_id"]) / CASE_FILE
        with locked(self.workspace):
            old = p.read_text(encoding="utf-8") if p.is_file() else None
            keep = self._once(case, old)
            if keep:
                if isinstance(case, dict):
                    case.update(keep)
                case = dict(case, **keep)
            text = json.dumps(case, indent=1, sort_keys=True) + "\n"
            if old == text:
                return p
            return files.atomic_write_text(p, text)

    def _once(self, case: Mapping[str, Any], old: Optional[str]) -> dict[str, Any]:
        """The ONCE fields this save must add: new ones for a finding that
        opens, the stored ones for a copy that lacks them."""
        keep: dict[str, Any] = {}
        if old is None:
            from ascender.cases import measured, numbers
            # The measured part first: a read that fails must not use up a
            # number.
            if case.get("first_measured") is None:
                try:
                    keep["first_measured"] = measured.first(self.workspace, case)
                except measured.READ_ERRORS:
                    pass                                   # the tick reads it again
            if case.get("number") is None:
                n, _why = numbers.take(self.workspace)    # the tick says why, if None
                if n is not None:
                    keep["number"] = n
            return keep
        try:
            stored = json.loads(old)
        except ValueError:
            return keep
        if isinstance(stored, Mapping):
            keep = {k: stored[k] for k in ONCE
                    if case.get(k) is None and stored.get(k) is not None}
        return keep

    def add_events(self, case_id: str, events: Iterable[Mapping[str, Any]]) -> list[dict]:
        return ledger.append(case_dir(self.workspace, case_id) / EVENTS_FILE, events)

    def append_grouping(self, case_id: str, text: str) -> Path:
        """Add a section to the case's grouping.md (once: the same text twice
        is not added again)."""
        p = case_dir(self.workspace, case_id) / GROUPING_FILE
        old = p.read_text(encoding="utf-8") if p.is_file() else ""
        if text.strip() in old:
            return p
        return files.atomic_write_text(p, (old.rstrip() + "\n\n" if old else "") + text.rstrip()
                                       + "\n")


def snapshot_baseline(workspace: Path, snapshot_id: str) -> dict[str, Any]:
    """The snapshot a case is frozen on: its ID and its record's fingerprint."""
    p = Path(workspace) / "snapshots" / snapshot_id / "snapshot.json"
    return {"snapshot_id": snapshot_id,
            "snapshot_json_sha256": (hashlib.sha256(p.read_bytes()).hexdigest()
                                     if p.is_file() else None),
            "note": None if p.is_file() else "the snapshot has no snapshot.json"}


def goal_priorities(workspace: Path) -> dict[str, dict[str, int]]:
    """pool -> goal id -> priority, from objective.yaml (empty without one)."""
    import yaml
    p = Path(workspace) / "objective.yaml"
    if not p.is_file():
        return {}
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    out: dict[str, dict[str, int]] = {}
    for pid, g in (doc.get("pools") or {}).items():
        out[str(pid)] = {str(x.get("id")): int(x.get("priority") or 0)
                         for x in (g or {}).get("goals") or [] if isinstance(x, Mapping)}
    return out
