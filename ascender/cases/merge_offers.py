"""Merge cards that ask nothing any more.

A merge card (inbox kind `merge-offer`) asks the owner whether two findings
are one problem. Once one of them is done, it asks nothing: ending it is no
owner choice, so the tick may do it too. Kept apart from ascender.cases.edit,
the owner's choices, so the tick's code need not import that.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import inbox
from ascender.cases import store


def offer_pair(item: Mapping[str, Any]) -> Optional[frozenset[str]]:
    """The two findings a merge card asks about: the one it names, and the
    other one among its refs (`cases/<id>/case.json`). None when they can't
    be read from it."""
    ids = {str(item.get("case_id") or "")}
    for ref in item.get("refs") or []:
        parts = str(ref).split("/")
        if len(parts) == 3 and parts[0] == "cases" and parts[2] == "case.json":
            ids.add(parts[1])
    ids.discard("")
    return frozenset(ids) if len(ids) == 2 else None


def done_words(case: Mapping[str, Any]) -> str:
    closed = case.get("closed") or {}
    if closed.get("as") in ("merged", "duplicate"):
        return f"{case['case_id']} was merged into {closed.get('into')}"
    return f"{case['case_id']} is done ({closed.get('as')})"


def end_settled(workspace: Path, *, by: str, answering: Optional[str] = None,
                at: Optional[str] = None) -> list[str]:
    """Mark handled, "not needed", each open merge card that asks nothing
    any more: one of its two findings is done (merged into it, merged into
    a third finding with the other, or closed). Returns the card IDs.

    `answering`: the card being answered now, left for its caller to mark.
    A card the owner wrote an answer file for is left to that answer
    (acting on it finds the finding done). Safe to run twice."""
    ws = Path(workspace)
    q = store.LocalWorkQueue(ws)
    out = []
    for it in inbox.walk(ws):
        iid = str(it["item_id"])
        if it["state"] != "open" or it.get("kind") != "merge-offer" or iid == answering:
            continue
        pair = offer_pair(it)
        if pair is None:
            continue
        try:
            done = [c for c in (q.get(cid) for cid in sorted(pair)) if c["status"] != "open"]
        except store.CaseError:
            continue
        if not done:
            continue
        inbox.mark_handled(ws, iid, by=by, answer_digest=None, at=at,
                           result="not needed: " + "; ".join(done_words(c) for c in done))
        out.append(iid)
    return out
