"""What waits on you, in a line or two (findings guide design, owner
2026-11-25, "Telling you").

The same few lines show in three places:

- the first lines of the tick's output (`ascender tick`);
- the top of the daily view (`views/<day>.md`);
- and, as one line, the owner's own notify command (ascender/notify.py).

The map's top part (`ascender map --top`) says the same in more words; the
guide and case skills open with it.

A **decision** is an open go item (inbox.GO_KINDS): the same rows as the
map's `top.decisions`. A **question** is any other open item (the map's
`top.questions`). A test holds the two to the map's, item for item.

Why not ask the map (ascender/guide.py) itself: the tick may not import it.
The map's code reaches the case steps and the investigation runtime, and
the tick's code is held to never reach them (tests/test_phase3_tick_safety.py).
So this module reads only the inbox and case.json titles, writes nothing,
starts no program, and names no go or launch in its text.

The text holds finding titles only: no item ID, no cluster number. The
notify line also hides any number that starts a word in a title, alone or
with its unit (a pod count, "3100ms", "3.1s"), so what leaves through the
owner's command is the titles' words only. A number inside a name (p95,
G1) is kept.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import inbox
from ascender.cases import store

#: The notify line is cut to this many characters ("and N more").
MAX_LINE = 300
#: The facts drafted with no finding wait as one card (guide.FACT_BATCH_KIND;
#: copied, since the tick may not import the map; a test holds them equal).
FACT_BATCH_KIND = "fact-approval"
#: A title is cut to this many characters in a notice.
MAX_TITLE = 120
#: A number that starts a word: on its own ("20"), or with a unit joined to
#: it ("3100ms", "3.1s", "1.5x", "12%"). The number goes, the unit stays
#: ("Nms"). A number inside a word (p95, G1, M70) is part of its name and
#: stays. Cluster figures carry units, so a lone-number rule let them out
#: (step 6 review).
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*")
_SPACE = re.compile(r"\s+")


def _n(count: int, one: str, many: Optional[str] = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _one_line(text: Any, limit: int = MAX_TITLE) -> str:
    s = _SPACE.sub(" ", str(text or "")).strip()
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


def _titles(ws: Path, problems: list[str]) -> dict[str, str]:
    """case_id -> the finding's title, from cases/*/case.json."""
    out: dict[str, str] = {}
    d = store.cases_dir(ws)
    for p in sorted(d.glob(f"*/{store.CASE_FILE}")) if d.is_dir() else []:
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{p.parent.name}/{store.CASE_FILE} could not be read ({exc})")
            continue
        if isinstance(c, Mapping) and isinstance(c.get("case_id"), str):
            out[c["case_id"]] = _one_line(c.get("title") or c["case_id"])
    return out


def waiting(workspace: Path) -> dict[str, Any]:
    """What waits on you now, read fresh. Writes nothing.

    {"decisions": [Row], "questions": [Row], "problems": ["<text>"]}
    Row: {"item_id", "kind", "case_id" | None, "title": the finding's title
    | None (an item with no finding, or one naming a finding that is not
    there), "day"}. Findings in progress in the order `ascender cases` uses,
    then the rest; oldest day first within each. The facts drafted with no
    finding are one question row, the batch card, with "item_ids" (each
    of its items)."""
    ws = Path(workspace)
    problems: list[str] = []
    titles = _titles(ws, problems)
    try:
        rows = inbox.walk(ws)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        problems.append(f"the inbox could not be read ({exc})")
        rows = []
    rank = _rank(ws, problems)
    decisions, questions = [], []
    batch: Optional[dict[str, Any]] = None
    for it in rows:
        if it.get("state") != "open":
            continue
        cid = it.get("case_id") or None
        row = {"item_id": str(it["item_id"]), "kind": str(it.get("kind") or ""),
               "case_id": cid, "title": titles.get(str(cid)) if cid else None,
               "day": it.get("day")}
        # The drafted facts with no finding wait as one card, so they count
        # as one question (findings guide design, owner 2026-11-25, "Facts
        # and rules": "The weekly batch comes as one card"; guide.FACT_BATCH).
        if row["kind"] == FACT_BATCH_KIND and not cid:
            if batch is not None:
                batch["item_ids"].append(row["item_id"])
                continue
            batch = dict(row, item_ids=[row["item_id"]])
            row = batch
        (decisions if row["kind"] in inbox.GO_KINDS else questions).append(row)

    def order(r: Mapping[str, Any]) -> tuple:
        return (rank.get(str(r["case_id"]), len(rank)), str(r.get("day")), r["item_id"])
    return {"decisions": sorted(decisions, key=order), "questions": sorted(questions, key=order),
            "problems": problems}


def _rank(ws: Path, problems: list[str]) -> dict[str, int]:
    """case_id -> its place in the order `ascender cases` uses (most
    important goal first, then oldest), for findings in progress."""
    try:
        q = store.LocalWorkQueue(ws)
        return {c["case_id"]: i for i, c in enumerate(q.ordered(store.goal_priorities(ws)))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        problems.append(f"the findings' order could not be read ({exc}); listed by day")
        return {}


def _title_list(rows: Sequence[Mapping[str, Any]], *, hide_numbers: bool = False) -> list[str]:
    """Each finding's title once, quoted, in order. Items with no finding
    are counted in words."""
    seen: list[str] = []
    loose = 0
    for r in rows:
        t = r.get("title")
        if not t:
            loose += 1
            continue
        if hide_numbers:
            t = _NUMBER.sub("N", t)
        q = f'"{t}"'
        if q not in seen:
            seen.append(q)
    if loose:
        seen.append(_n(loose, "item not about one finding", "items not about one finding"))
    return seen


def count_line(w: Mapping[str, Any]) -> str:
    """ "2 decisions wait on you." / "No decision waits on you." """
    d = len(w.get("decisions") or [])
    if not d:
        return "No decision waits on you."
    return f"{_n(d, 'decision')} {'waits' if d == 1 else 'wait'} on you."


def notify_text(w: Mapping[str, Any]) -> str:
    """The one short line for the owner's notify command: "2 decisions wait
    on you: <titles>". Titles only, with numbers hidden (_NUMBER); at most
    MAX_LINE characters. Empty when no decision waits."""
    d = list(w.get("decisions") or [])
    if not d:
        return ""
    head = f"{_n(len(d), 'decision')} {'waits' if len(d) == 1 else 'wait'} on you"
    names = _title_list(d, hide_numbers=True)
    text = head + (": " + "; ".join(names) if names else "") + "."
    while len(text) > MAX_LINE and len(names) > 1:
        names = names[:-1]
        more = len(_title_list(d, hide_numbers=True)) - len(names)
        text = f"{head}: {'; '.join(names)}; and {more} more."
    return text if len(text) <= MAX_LINE else text[:MAX_LINE - 3].rstrip() + "..."


def lines(w: Mapping[str, Any]) -> list[str]:
    """The notice as the tick's first lines and the daily view's top: the
    decisions (with the findings' titles), then the questions. Plain text,
    no clock time, no item ID."""
    d, q = list(w.get("decisions") or []), list(w.get("questions") or [])
    if d:
        out = [f"{_n(len(d), 'decision')} {'waits' if len(d) == 1 else 'wait'} on you: "
               + "; ".join(_title_list(d)) + "."]
    else:
        out = ["No decision waits on you."]
    if q:
        out.append(f"{_n(len(q), 'question')} {'waits' if len(q) == 1 else 'wait'} on you: "
                   + "; ".join(_title_list(q)) + ".")
    if d or q:
        out.append("See them with `ascender map`, or on the page (`ascender ui`).")
    return out
