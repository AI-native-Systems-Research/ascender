"""A done finding's inbox cards: closed with it (issue #37).

When a finding closes (resolved, replaced, merged, nothing to do, and every
other way), its cards that ask about a step of the finding can never work
any more: each step checks that the finding is open and refuses. Left open,
such a card still offers its choices on the page, still counts as waiting
on the owner, and answering it showed "Not done ... is done". So each close
marks them handled, with words that say how the finding ended and where to
go next ("finding F-1 is done (replaced by F-2); work on F-2 instead").

An answer that comes in anyway (an answer file written before the close, or
a card left open before this fix) is not refused: the card is closed with
the same words (apply.act), and `ascender inbox apply` sweeps the rest.

Kept open on purpose:

- kinds that still work on a done finding: a hand-score grades the answer
  after a verdict closed the finding; a fact, a rule or a change card is not
  about the finding's steps.
- a blind-spot or try-again card another open finding still waits on (one
  commit question per pool and baseline day is shared; stages.py).
- a card with an answer file: `inbox apply` reads it and records it.
- the card being answered right now (`answering`): its caller records it,
  with the answer.

This module imports no stage code, so edit.py and followup.py use it too.
"""
from __future__ import annotations

import contextlib
import contextvars
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ascender import inbox
from ascender.cases import store

#: Card kinds about a finding still in progress. Once the finding is done
#: each one's step refuses it.
ENDS_WITH_FINDING = ("plan-approval", "draft-approval", "launch-approval", "issue-approval",
                     "rung3-approval", "rung3-results", "blind-spot", "try-again",
                     "staleness", "handoff", "follow-up", "no-effect")

_ANSWERING: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "ascender_answering_item", default=None)


@contextlib.contextmanager
def answering(iid: Optional[str]) -> Iterator[None]:
    """While an answer to item `iid` is acted on, a close leaves that card
    for the caller, which marks it handled with the answer's own result."""
    token = _ANSWERING.set(iid)
    try:
        yield
    finally:
        _ANSWERING.reset(token)


def being_answered() -> Optional[str]:
    """The item whose answer is being acted on now (`answering`), or None."""
    return _ANSWERING.get()


def _into(case: Mapping[str, Any]) -> Optional[str]:
    into = (case.get("closed") or {}).get("into") or (case.get("links") or {}).get(
        "merged_into")
    return str(into) if into else None


def next_finding(q: store.LocalWorkQueue, case: Mapping[str, Any]) -> Optional[str]:
    """The finding a done one went into (replaced by, merged into), followed
    on to the first one still open; None when it went into none. When the
    chain ends at a done finding, that last one."""
    seen = {str(case["case_id"])}
    cur, last = case, None
    while True:
        into = _into(cur)
        if not into or into in seen:
            return last
        last = into
        seen.add(into)
        try:
            cur = q.get(into)
        except store.CaseError:
            return last
        if cur.get("status") == "open":
            return last


def done_words(ws: Path, case: Mapping[str, Any]) -> str:
    """How the finding ended and where to go next, in plain words."""
    q = store.LocalWorkQueue(Path(ws))
    words = f"finding {case['case_id']} is done ({store.ended_words(case)})"
    nxt = next_finding(q, case)
    if nxt:
        try:
            other = q.get(nxt)
        except store.CaseError:
            return words
        words += (f"; work on {nxt} instead" if other.get("status") == "open"
                  else f"; {nxt} is done too ({store.ended_words(other)})")
    return words


def _waited_on_by_others(ws: Path, case_id: str) -> set[str]:
    """Card IDs another open finding still waits on (a shared question)."""
    return {str(b["item_id"]) for c in store.LocalWorkQueue(Path(ws)).open_cases()
            if c["case_id"] != case_id
            for b in c.get("blind_spots") or [] if b.get("item_id") and not b.get("answered")}


def dead_card_words(ws: Path, item: Mapping[str, Any]) -> Optional[str]:
    """For a card of a done finding that can never work now: the result to
    record instead of acting on it. None for any other card."""
    cid = str(item.get("case_id") or "")
    if item.get("kind") not in ENDS_WITH_FINDING or not cid:
        return None
    try:
        case = store.LocalWorkQueue(Path(ws)).get(cid)
    except store.CaseError:
        return None
    if case.get("status") != "closed" or str(item["item_id"]) in _waited_on_by_others(ws, cid):
        return None
    return "not acted on: " + done_words(ws, case)


def end(ws: Path, case: Mapping[str, Any], *, by: str, at: Optional[str] = None) -> list[str]:
    """Mark handled each open card of the done `case` that can never work
    now. Returns their IDs. Safe to run twice; nothing for an open case."""
    ws = Path(ws)
    cid = str(case["case_id"])
    if case.get("status") != "closed":
        return []
    mine = [it for it in inbox.items(ws)
            if str(it.get("case_id") or "") == cid and it.get("kind") in ENDS_WITH_FINDING
            and str(it["item_id"]) != _ANSWERING.get()
            and inbox.status(ws, it) == "open"]
    if not mine:
        return []
    shared = _waited_on_by_others(ws, cid)
    result = "not needed: " + done_words(ws, case)
    out = []
    for it in mine:
        iid = str(it["item_id"])
        if iid in shared:
            continue
        inbox.mark_handled(ws, iid, by=by, result=result, answer_digest=None, at=at)
        out.append(iid)
    return out


def end_all(ws: Path, *, by: str) -> list[str]:
    """Every done finding's open cards that can never work now (left open
    before issue #37, say): closed. Returns "<item>: <result>" lines."""
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    cids = sorted({str(it["case_id"]) for it in inbox.walk(ws)
                   if it["state"] == "open" and it.get("kind") in ENDS_WITH_FINDING
                   and it.get("case_id")})
    out: list[str] = []
    for cid in cids:
        try:
            case = q.get(cid)
        except store.CaseError:
            continue
        ended = end(ws, case, by=by)
        if ended:
            h = inbox.handled(ws)
            out += [f"{i}: {h[i]['result']}" for i in ended]
    return out
