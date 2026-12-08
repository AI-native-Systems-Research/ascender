"""Small made-up workspaces for the map tests (findings guide design, owner
2026-11-25), built with the real writers: store.new_case and the work
queue, ledger events, inbox.write_item, runtime-style go items written with
inbox.render_item, inbox.mark_handled. No real names, no network, no
cluster, no runtime.

Answer files are written under inbox/answers/ only inside the test's own
temp folder, as the owner would.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ascender import inbox, ledger
from ascender.cases import store
from detectors.core import files

import phase3_fakes as p3

CLUSTER_ID = p3.CLUSTER["cluster_id"]
DAY = "2026-11-25"


def tree(root: Path) -> dict[str, Any]:
    """Every folder, file (with its bytes' sha256) and link under `root`,
    to prove nothing was written: no file, no folder, no change."""
    out: dict[str, Any] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        d = Path(dirpath)
        out[d.relative_to(root).as_posix() + "/"] = "dir"
        for name in sorted(filenames) + [n for n in dirnames if (d / n).is_symlink()]:
            p = d / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                out[rel] = "link:" + os.readlink(p)
            else:
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def sig(fp: str, day: str, *, pool: str = "oak", source: str = "rule_pack",
        level: str = "warn") -> dict[str, Any]:
    return {"fingerprint": fp, "key": {"source": source, "id": fp, "pool": pool,
                                       "cluster": CLUSTER_ID},
            "key_text": f"{source} {fp}", "source": source, "what": fp, "pool_id": pool,
            "title": f"made-up flag {fp}", "snapshot_id": day, "level": level}


class Workspace:
    """One made-up workspace in a temp folder."""

    def __init__(self, root: Path, *, objective: bool = True) -> None:
        self.root = p3.write_workspace(Path(root), objective=objective)
        self.q = store.LocalWorkQueue(self.root)

    # -- cases ------------------------------------------------------------ #

    def case(self, cid: str, *, pool: str = "oak", title: Optional[str] = None,
             stage: str = "open", days: Iterable[str] = (DAY,), flags: int = 1,
             goal: Optional[str] = "errors", opened_at: str = "2026-11-20T08:00:00Z",
             opened_from: str = "signals", opened_who: str = "grouping agent",
             opened_source: str = "grouping", question: Optional[str] = None,
             **fields: Any) -> dict[str, Any]:
        case = store.new_case(
            case_id=cid, cluster_id=CLUSTER_ID, pool_id=pool, namespace=p3.NS.get(pool),
            title=title or f"Made-up finding {cid}", cause_label="made-up-cause",
            baseline={"snapshot_id": DAY}, goal={"goal_id": goal, "priority": None,
                                                 "why": None if goal else "no goal fits"},
            opened_by=opened_who, opened_from=opened_from, at=opened_at)
        days = list(days)
        if opened_from != "question":
            for i in range(flags):
                for d in days:
                    store.add_signal(case, sig(f"{cid}-fp{i}", d, pool=pool))
        if question:
            case["questions"].append({"text": question, "who": opened_who, "at": opened_at})
        case["stage"] = stage
        case.update(fields)
        self.save(case)
        self.q.add_events(cid, [ledger.make(
            "opened", who=opened_who, source=opened_source, cluster_id=CLUSTER_ID,
            pool_id=pool, case_id=cid, at=opened_at, key=[cid, "opened"],
            detail={"question": question} if question else {})])
        return case

    def save(self, case: Mapping[str, Any]) -> None:
        self.q.save(case)

    def rule_on(self, who: str = "Robin Owner") -> str:
        """Turn the standing rule on, as the owner does, attended. The map
        then shows a finding as moving on by itself only for a step the
        scheduled run may do under the rule (ascender.guide._needs_session)."""
        from ascender import standing_rule
        return standing_rule.turn_on(self.root, who=who, environ={})["event"]["event_id"]

    def update(self, cid: str, **fields: Any) -> dict[str, Any]:
        case = self.q.get(cid)
        case.update(fields)
        self.save(case)
        return case

    def event(self, cid: str, kind: str, *, who: str, source: str,
              detail: Optional[Mapping[str, Any]] = None, at: str = "2026-11-24T09:00:00Z"
              ) -> None:
        """An event written by hand, so it may carry a source the ledger
        does not know yet (build step 2's "standing-rule")."""
        ev = {"event_id": ledger.event_id(kind, cid, [who, source, at]), "at": at,
              "kind": kind, "who": who, "source": source, "cluster_id": CLUSTER_ID,
              "pool_id": self.q.get(cid)["pool_id"], "case_id": cid,
              "detail": dict(detail or {})}
        ledger.append(store.case_dir(self.root, cid) / store.EVENTS_FILE, [ev])

    def notes(self, cid: str, text: str) -> Path:
        p = store.case_dir(self.root, cid) / "guide-notes.md"
        p.write_text(text, encoding="utf-8")
        return p

    # -- inbox ------------------------------------------------------------ #

    def item(self, kind: str, *, case_id: Optional[str] = None, pool: str = "oak",
             day: str = DAY, key: Any = None, title: Optional[str] = None) -> str:
        path, _ = inbox.write_item(
            self.root, day=day, kind=kind, key=key if key is not None else [kind, case_id],
            title=title or f"A made-up {kind} question", body="Made up for a test.",
            choices=[{"choice": "yes", "means": "yes"}, {"choice": "no", "means": "no"}],
            cluster_id=CLUSTER_ID, pool_id=pool, case_id=case_id, at=f"{day}T06:00:00Z")
        return path.stem

    def go_item(self, kind: str, *, case_id: str, code: str = "MADE7", day: str = DAY,
                key: Any = None) -> str:
        """A go card as the runtime writes it: a JSON header with the short
        code and the case, then the card."""
        iid = inbox.item_id(day, kind, key if key is not None else [kind, case_id])
        idir = inbox.inbox_dir(self.root)
        text = inbox.render_item(
            iid=iid, kind=kind, day=day, title=f"Your go: {kind}", card="A made-up card.",
            code=code, inbox=idir, refs=[], approves="to approve it",
            header={"case_id": case_id, "cluster_id": CLUSTER_ID,
                    "pool_id": self.q.get(case_id)["pool_id"]},
            created_at=f"{day}T06:00:00Z")
        files.atomic_write_text(idir / f"{iid}.md", text)
        return iid

    def answer(self, iid: str, choice: str = "yes") -> None:
        """The owner's answer file (only ever inside the test's temp folder)."""
        p = inbox.answer_path(self.root, iid)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"item: {iid}\nchoice: {choice}\nwho: Robin\n", encoding="utf-8")

    def handle(self, iid: str) -> None:
        inbox.mark_handled(self.root, iid, by="a test", result="acted on",
                           answer_digest=None)

    # -- signals and goals ------------------------------------------------ #

    def tick(self, day: str, **counts: int) -> None:
        p = self.root / "signals" / "ticks.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        line = {"snapshot_id": day, "read_from": "verdict", "problems": [],
                "signals": 0, "attached": 0, "repeats": 0, "waiting": 0, "watch_only": 0,
                "unsure": 0, "inbox": 0, "ticked_at": f"{day}T07:00:00Z"}
        line.update(counts)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, sort_keys=True) + "\n")

    def goals(self, day: str, pool: str, rows: Iterable[Mapping[str, Any]]) -> None:
        p = self.root / "snapshots" / day / "verdict" / "goals.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        doc = {"schema": "goals/1", "snapshot_id": day, "cluster_id": CLUSTER_ID,
               "pools": {pool: {"goals": [dict(r) for r in rows]}}}
        p.write_text(json.dumps(doc), encoding="utf-8")

    def pending(self, n: int) -> None:
        p = self.root / "signals" / "pending.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"schema": "pending/1", "signals": {
            f"fp-wait-{i}": {"signal": sig(f"fp-wait-{i}", DAY), "days": [DAY]}
            for i in range(n)}}), encoding="utf-8")

    def day_signals(self, day: str, signals: Iterable[Mapping[str, Any]]) -> None:
        p = self.root / "signals" / f"{day}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"snapshot_id": day, "signals": list(signals)}),
                     encoding="utf-8")


# --------------------------------------------------------------------------- #
# Records the stages write, made by hand
# --------------------------------------------------------------------------- #


def plan(rung: int, *, estimate: Optional[str] = "about 2 h, ~$6",
         approved: Optional[Mapping[str, Any]] = None, gain: Optional[str] = None
         ) -> dict[str, Any]:
    return {"study": "cases/x/studies/x", "file": "cases/x/studies/x/plan.md",
            "sha256": "0" * 64, "drafted_at": "2026-11-21T08:00:00Z",
            "drafted_by": "agent", "item_id": None, "short_code": None,
            "fields": {"rung": rung, "cost_estimate": estimate, "predicted_gain": gain},
            "approved": dict(approved) if approved else None, "history": []}


def approval(kind: str, who: str = "Robin", source: str = "chat",
             at: str = "2026-11-22T08:00:00Z") -> dict[str, Any]:
    return {"kind": kind, "who": who, "source": source, "at": at, "short_code": "MADE7",
            "item_id": None}


def checkout(commit: str = "abcdef1234567890") -> dict[str, Any]:
    return {"repo": "router", "component": "epp", "path": "worktrees/x/router",
            "clone": "/nonexistent/clone", "commit": commit, "commit_how": "recorded",
            "commit_source": "snapshot", "created_at": "2026-11-21T07:00:00Z",
            "removed": None}


def launch(state: str, *, started_at: str = "2026-11-25T10:02:00Z",
           seconds: Optional[float] = None) -> dict[str, Any]:
    return {"inv_id": f"inv-{state}", "prep_id": "prep-1", "capability": "nous", "rung": 2,
            "state": state, "started_at": started_at, "ended_at": None, "seconds": seconds,
            "cost": None, "cost_estimate": "about 2 h, ~$6", "cost_note": "not measured",
            "approved_by": "Robin", "approval_source": "chat", "launched_unattended": False,
            "study": "cases/x/studies/x"}


def verdict(level: str, at: str = "2026-11-24T08:00:00Z") -> dict[str, Any]:
    return {"level": level, "reason": "made up", "file": "cases/x/verdict.json",
            "sha256": "1" * 64, "at": at, "by": "agent"}


def answer() -> dict[str, Any]:
    return {"study": "cases/x/studies/x", "file": "cases/x/studies/x/final/answer.json",
            "sha256": "2" * 64, "review": {}}


def action(route: str, *, at: str = "2026-11-24T12:00:00Z", **extra: Any) -> dict[str, Any]:
    return dict({"route": route, "goes_to": "operators", "file": f"cases/x/action/{route}.md",
                 "sha256": "3" * 64, "item_id": None, "drafted_by": "agent",
                 "drafted_at": at, "history": [], "approved": None, "rejected": [],
                 "filed": None, "shipped": None}, **extra)


def closed(as_: str, at: str, who: str = "agent", source: str = "agent") -> dict[str, Any]:
    return {"as": as_, "reason": "made up", "who": who, "source": source, "at": at}
