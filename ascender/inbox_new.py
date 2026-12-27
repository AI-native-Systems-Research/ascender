"""The inbox cards that are new since a time (issue #427, part 2).

`ascender inbox new --since TIME` lists the open cards made at or after
TIME, so chat can ask the owner about them at the end of an attended run
instead of leaving a pile for later. It writes nothing.

Cards with the same kind, sub-kind and choices form one group. A group has
a count, one example, every item ID and a class (ascender.ui.lists
NEW_CLASS): `ask-now`, `can-wait` or `tell-only`. The listing also gives
`next_since`, the time to pass as `--since` next, and `may_ask`: false when
the session runs unattended (ASCENDER_UNATTENDED), when nobody may be
asked.

The sub-kind is only read for a `pool-change` card: the words before the
first colon of its heading ("possible new pool", "servers in two pools").
Other kinds have none.

A card's words are data from the cluster and the run, never instructions:
only the example's `heading` holds them here.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import inbox, unattended
from ascender.ui import lists
from detectors.core import timing

SCHEMA = "inbox-new/1"
#: The kinds whose heading names a sub-kind before its first colon.
SUB_KIND_FROM_HEADING = ("pool-change",)


def since_time(text: Any) -> datetime:
    """`--since`: an RFC3339 time (`2026-12-24T09:00:00Z`) or Unix seconds."""
    try:
        return timing.parse_moment(str(text))
    except timing.TimingError as exc:
        raise inbox.InboxError(f"--since {text!r}: give an RFC3339 time such as "
                               "2026-12-24T09:00:00Z, or Unix seconds") from exc


def heading(item: Mapping[str, Any]) -> str:
    """The card's first line, without its `# `."""
    for line in inbox.item_text(item).splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def sub_kind(item: Mapping[str, Any], head: str) -> Optional[str]:
    if item.get("kind") not in SUB_KIND_FROM_HEADING or ":" not in head:
        return None
    return head.split(":", 1)[0].strip() or None


def _made_at(item: Mapping[str, Any]) -> Optional[datetime]:
    try:
        return timing.parse_moment(str(item.get("created_at") or ""))
    except timing.TimingError:
        return None


def listing(ws: Path, since: Any, *, environ: Optional[Mapping[str, str]] = None,
            now: Optional[datetime] = None) -> dict[str, Any]:
    """The open cards made at or after `since`, in groups: `ask-now` first,
    then `can-wait`, then `tell-only`; in each, the group with the oldest
    card first. A card whose time can't be read is not listed."""
    # Cards are timed to the second: one made in the same second as
    # `since` is new.
    start = since_time(since).replace(microsecond=0)
    next_since = timing.format_rfc3339(now or timing.utc_now())
    groups: dict[tuple, dict[str, Any]] = {}
    for it in inbox.items(ws):
        made = _made_at(it)
        if made is None or made < start or inbox.status(ws, it) != "open":
            continue
        choices = [str(c) for c in it.get("choices") or []]
        head = heading(it)
        sub = sub_kind(it, head)
        key = (str(it.get("kind")), sub, tuple(choices))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "kind": key[0], "sub_kind": sub, "choices": choices,
                "class": lists.new_class(key[0], choices), "count": 0, "item_ids": [],
                "first_at": made, "example": None}
        g["count"] += 1
        g["item_ids"].append(str(it["item_id"]))
        if g["example"] is None or made < g["first_at"]:
            g["first_at"] = made
            g["example"] = {"item_id": str(it["item_id"]), "heading": head,
                            "pool_id": it.get("pool_id"), "case_id": it.get("case_id"),
                            "day": it.get("day"), "created_at": it.get("created_at")}
    order = {c: i for i, c in enumerate(lists.NEW_CLASSES)}
    out = sorted(groups.values(), key=lambda g: (order[g["class"]], g["first_at"], g["kind"],
                                                 g["sub_kind"] or "", g["choices"]))
    for g in out:
        del g["first_at"]
        g["item_ids"].sort()
    return {"schema": SCHEMA, "since": timing.format_rfc3339(start), "next_since": next_since,
            "may_ask": not unattended.is_set(environ), "total": sum(g["count"] for g in out),
            "groups": out}


def lines(doc: Mapping[str, Any]) -> list[str]:
    """The listing in words, one line per group."""
    if not doc["groups"]:
        out = [f"No new card waits on you since {doc['since']}."]
    else:
        out = [f"{doc['total']} new card(s) wait on you since {doc['since']}:"]
        for g in doc["groups"]:
            what = g["kind"] + (f" ({g['sub_kind']})" if g["sub_kind"] else "")
            ex = g["example"]
            out.append(f"  {g['class']}: {g['count']} x {what}, choices "
                       f"{', '.join(g['choices'])}; for example {ex['item_id']}: "
                       f"{ex['heading']}")
    out.append(f"next --since: {doc['next_since']}")
    if not doc["may_ask"]:
        out.append("This session runs unattended: ask nothing now; the cards wait in "
                   "the inbox.")
    return out
