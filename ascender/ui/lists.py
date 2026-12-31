"""The page's lists (issue #148, part 3): which list each open item and
each finding is under, in which order, and where Previous and Next go.

Two pages hold them. "To do" (`/`) holds only what needs you: each open
inbox item under the list the map gave it (guide.build_map, ItemRef
"list"), and the findings whose next step needs a chat with you.
"Findings" (`/findings`) holds every finding under its state
(guide.STATES), and the history of handled items.

No file reads and no HTML here: ascender.ui.data reads the map and the
inbox, ascender.ui.api puts the lists in folders. A list's key is one of KEYS, a
fixed set, so a link or a form can name a list and nothing else.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode

from ascender import guide, worst_first

#: To do's lists, grouped as the side list shows them (issue #148, "Two
#: pages, one list at a time"). The question groups are always shown as
#: groups, never merged, so the side list keeps its shape from day to day.
TODO_GROUPS = (
    ("Questions", ("fix-here", "costly", "only-you", "either-way", "daily-checks")),
    ("Quick ones", ("routine", "handoffs", "needs-chat")),
)
TODO_KEYS = tuple(k for _, keys in TODO_GROUPS for k in keys)
#: How chat asks about a card that is new since a run started (issue #427,
#: part 2; `ascender inbox new`). `ask-now`: asked one at a time at the end
#: of an attended run. `can-wait`: one line; it waits in the inbox or on the
#: page (a go, a costly step, a long form or a check of a draft).
#: `tell-only`: one line; nothing to choose in chat. Every kind in
#: inbox.KINDS has one (a test checks it).
NEW_CLASSES = ("ask-now", "can-wait", "tell-only")
NEW_CLASS = {
    **{k: "ask-now" for k in ("traffic-stop", "merge-offer", "which-case", "grouping-unsure",
                              "goal-not-known", "change-recheck", "metric-change",
                              "pool-change", "epp-rollout", "staleness", "blind-spot",
                              "try-again", "checks-review", "no-effect", "waste-goal")},
    **{k: "can-wait" for k in ("due", "launch-approval", "plan-approval", "draft-approval",
                               "issue-approval", "rung3-approval", "cluster-change",
                               "hand-score", "code-review", "objective-change", "handoff",
                               "follow-up", "rung3-results", "fact-approval",
                               "rule-approval", "rule-promotion", "rule-change",
                               "baselines-update", "early-refit", "pool-onboarding")},
    "setup": "tell-only",
    "rule-lint": "tell-only",
}
#: A card whose only choices are these asks nothing: it is `tell-only`,
#: whatever its kind.
TELL_ONLY_CHOICES = frozenset({"wait", "say"})


def new_class(kind: Any, choices: Iterable[Any]) -> str:
    """The class of a new card (NEW_CLASSES). A kind with none is
    `can-wait`: it waits in the inbox, and chat never asks it."""
    if set(str(c) for c in choices) <= TELL_ONLY_CHOICES:
        return "tell-only"
    return NEW_CLASS.get(str(kind), "can-wait")


#: The list of handled items, under Findings: the history /inbox showed
#: before (answered and handled items; nothing is lost).
HANDLED = "handled"
#: Findings' lists: the 11 states of guide.STATES, nothing more, then the
#: handled items.
FINDING_GROUPS = (
    ("Needs you", ("waits-go", "waits-input", "paused", "test-cluster", "needs-session")),
    ("Nothing for you to do", ("running", "moving-on", "waiting-data", "stuck", "parked",
                               "done")),
    ("History", (HANDLED,)),
)
FINDING_KEYS = tuple(k for _, keys in FINDING_GROUPS for k in keys)
STATE_KEYS = tuple(k for k in FINDING_KEYS if k != HANDLED)
#: Every list a link may name.
KEYS = TODO_KEYS + FINDING_KEYS
#: Each list's name on the page.
NAMES = {
    **guide.LISTS,
    "waits-go": "Waiting for your go",
    "waits-input": "Waiting for your input",
    "paused": "Paused by a change",
    "test-cluster": "On your test cluster",
    "needs-session": "Needs a chat with you",
    "running": "Running",
    "moving-on": "Moving on",
    "waiting-data": "Waiting for data",
    "stuck": "Stuck",
    "parked": "Parked",
    "done": "Done",
    HANDLED: "Handled",
}
#: The item kind of a hand-off's "say when it shipped" (guide.INPUT_WHAT).
HANDOFF_KIND = "handoff"
#: The notes a finding's row may carry on Findings.
HANDOFF_READY = "hand-off ready"
ANSWER_IN = "your answer is in"
RUNNING_WAITS = "running; also waits on you"
#: The item a paused finding, or one on your test cluster, waits on: once it
#: is answered, the finding waits on Ascender, not on you.
_ANSWER_KIND = {"paused": guide.STALE_KIND, "test-cluster": "rung3-results"}
#: Findings whose state says they are held up: their other questions' rows
#: on To do say so.
_HELD = ("stuck", "waiting-data", "paused")


def page_of(key: str) -> str:
    """The page a list is on: "/" (To do) or "/findings"."""
    return "/" if key in TODO_KEYS else "/findings"


def list_link(key: str) -> str:
    """The page with this list chosen."""
    return page_of(key) + "?" + urlencode({"list": key})


def known(key: Any) -> Optional[str]:
    """The key when it names a list, else None (a link can name nothing
    else)."""
    return key if isinstance(key, str) and key in KEYS else None


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _waits(f: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [w for s in f["steps"] for w in s["waits"]]


# --------------------------------------------------------------------------- #
# Rows
# --------------------------------------------------------------------------- #
#
# Row: {"type": "item" | "finding", "id": <item ID or case ID>,
#       "ref": ItemRef | None   (an open item, as the map gives it),
#       "item": the inbox view's row | None   (the Handled list only),
#       "finding": Finding | None   (the item's finding, or the row's own),
#       "note": "<a short note on the right>" | None,
#       "batch": [ItemRef, ...]   (only for the facts that wait together)}


def _item_note(w: Mapping[str, Any], f: Optional[Mapping[str, Any]]) -> Optional[str]:
    """To do's note: only a cost, or that something is held up."""
    card = w.get("card") or {}
    cost = card.get("cost") or {}
    # A routine item costs nothing to say yes to (a plan's estimate is for
    # its runs, each asked on its own), so its row shows no cost.
    routine = bool((w.get("routine") or {}).get("routine"))
    if cost.get("estimate") and not routine:
        return str(cost["estimate"])
    if w.get("kind") == "rung3-approval" and cost.get("text"):
        return _cap(str(cost["text"]))
    if f is not None and f.get("state") in _HELD and _ANSWER_KIND.get(f["state"]) != \
            w.get("kind"):
        # Not on the question that is itself what holds it up (a paused
        # finding's staleness): that would only say the question again.
        short = (f.get("hold") or {}).get("short")
        return "Held up: " + (str(short) if short else _state_words(f["state"]))
    return None


def _state_words(state: str) -> str:
    return NAMES.get(state, state).lower()


def _handoff_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hand-offs on findings worst first, by pool (ascender.worst_first, as
    the checklist shows them), then the ones on no finding."""
    on = [r for r in rows if r["finding"] is not None]
    off = [r for r in rows if r["finding"] is None]
    by_case: dict[str, list[dict[str, Any]]] = {}
    for r in on:
        by_case.setdefault(r["finding"]["case_id"], []).append(r)
    found = {r["finding"]["case_id"]: r["finding"] for r in on}
    out: list[dict[str, Any]] = []
    for _pool, fs in worst_first.by_pool(found.values()):
        for f in fs:
            out += by_case[f["case_id"]]
    return out + off


def todo_lists(doc: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Every To do list (TODO_KEYS, empty ones too), each in its order:
    the map's order (findings that wait on a go first), then the items on
    no finding; the hand-offs worst first. Each open item is in exactly one
    list, its ItemRef "list"; "needs-chat" holds the findings whose next
    step needs a chat with you (needs_chat)."""
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in TODO_KEYS}
    every = list(doc["findings"]) + list(doc["done"])
    for f in every:
        for w in _waits(f):
            key = w.get("list") if w.get("list") in out else "either-way"
            out[key].append({"type": "item", "id": w["item_id"], "ref": w, "item": None,
                             "finding": f, "note": _item_note(w, f)})
    # The facts with no finding wait together as one card (guide.FACT_BATCH):
    # one row, which opens the first; each is still answered on its own.
    batch = [w for w in doc["other"] if w.get("batch") == guide.FACT_BATCH]
    for w in doc["other"]:
        if w.get("batch") == guide.FACT_BATCH and w is not batch[0]:
            continue
        key = w.get("list") if w.get("list") in out else "either-way"
        row = {"type": "item", "id": w["item_id"], "ref": w, "item": None,
               "finding": None, "note": _item_note(w, None)}
        if w.get("batch") == guide.FACT_BATCH and len(batch) > 1:
            row["batch"] = list(batch)
        out[key].append(row)
    out["handoffs"] = _handoff_order(out["handoffs"])
    out["needs-chat"] = [{"type": "finding", "id": f["case_id"], "ref": None, "item": None,
                          "finding": f, "note": None}
                         for f in every if needs_chat(f)]
    return out


def needs_chat(f: Mapping[str, Any]) -> bool:
    """A finding whose next step needs a chat with you: state needs-session,
    or one that waits on you while no item asks it (a paused finding, or
    one on your test cluster, whose item was handled or never written:
    guide._waits_with_no_item, "in chat: no item asks it")."""
    if f.get("state") == guide.NEEDS_CHAT_STATE:
        return True
    return f.get("group") == "input" and not _waits(f) and not answer_in(f)


def answer_in(f: Mapping[str, Any]) -> bool:
    """A paused finding, or one on your test cluster, whose answer is in
    and that waits on nothing else: it waits on Ascender, not on you
    (issue #148: "your answer is in" is the line guide._state shows, not a
    state)."""
    kind = _ANSWER_KIND.get(str(f.get("state")))
    return bool(kind) and not _waits(f) and any(
        w.get("kind") == kind for w in f.get("answered") or [])


def finding_place(f: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """(the Findings list a finding is under, the note on its row).

    The list is its state, with four rules (issue #148, "Findings, by
    state"): a paused or test-cluster finding whose answer is in waits on
    Ascender, so it is under "Moving on", noted "your answer is in"; a
    finding with an open hand-off is under "Waiting for your input", noted
    "hand-off ready" (the map calls a hand-off's finding done: its path
    ended at the work item); any other done finding that still waits on
    you (an issue to file) is under the go or input list it waits on; and a
    running finding that also waits on you is under that go or input list,
    noted "running; also waits on you"."""
    st = str(f.get("state"))
    waits = _waits(f)
    hand = any(w.get("kind") == HANDOFF_KIND for w in waits)
    if answer_in(f):
        return "moving-on", ANSWER_IN
    if st == "done" and waits:
        key = "waits-input" if hand or not any(w.get("need") == "go" for w in waits) \
            else "waits-go"
        if hand:
            return key, HANDOFF_READY
        left = (f.get("ended") or {}).get("left_for_you")
        return key, (_cap(str(left)) if left else None)
    if hand:
        return (st if st in STATE_KEYS else "waits-input"), HANDOFF_READY
    if st == "running" and f.get("group") in ("go", "input"):
        # A test runs while a second go or a question waits on you: it is
        # under what it waits on, not under "Nothing for you to do".
        return ("waits-go" if f["group"] == "go" else "waits-input"), RUNNING_WAITS
    if st == "done":
        return "done", _cap(str((f.get("ended") or {}).get("text") or "done"))
    if st in ("stuck", "waiting-data"):
        short = (f.get("hold") or {}).get("short")
        return st, (_cap(str(short)) if short else None)
    if st == "running" and f.get("running_since"):
        return st, f"Since {f['running_since']} UTC"
    return (st if st in STATE_KEYS else "moving-on"), None


def _handled_key(i: Mapping[str, Any]) -> str:
    return str((i.get("handled") or {}).get("at") or i.get("changed_at") or "")


def finding_lists(doc: Mapping[str, Any], items: Iterable[Mapping[str, Any]] = ()
                  ) -> dict[str, list[dict[str, Any]]]:
    """Every Findings list (FINDING_KEYS, empty ones too): each finding
    once, under finding_place's list, in the map's order (done ones newest
    first); then the handled list: every answered or handled item (the
    inbox view's rows), newest first."""
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in FINDING_KEYS}
    for f in list(doc["findings"]) + list(doc["done"]):
        key, note = finding_place(f)
        out[key].append({"type": "finding", "id": f["case_id"], "ref": None, "item": None,
                         "finding": f, "note": note})
    by_case = {f["case_id"]: f for f in list(doc["findings"]) + list(doc["done"])}
    done = sorted((i for i in items if i.get("state") in ("answered", "handled")),
                  key=_handled_key, reverse=True)
    out[HANDLED] = [{"type": "item", "id": i["item_id"], "ref": None, "item": i,
                     "finding": by_case.get(str(i.get("case_id") or "")),
                     "note": (ANSWER_IN + "; Ascender acts on it on the next run"
                              if i.get("state") == "answered" else None)}
                    for i in done]
    return out


def rows_for(key: str, doc: Mapping[str, Any], items: Iterable[Mapping[str, Any]] = ()
             ) -> list[dict[str, Any]]:
    """One list's rows (empty for a key that names no list)."""
    if key in TODO_KEYS:
        return todo_lists(doc)[key]
    if key in FINDING_KEYS:
        return finding_lists(doc, items if key == HANDLED else ())[key]
    return []


# --------------------------------------------------------------------------- #
# Links, and moving through a list
# --------------------------------------------------------------------------- #


def item_page(iid: str, key: Optional[str] = None, **more: str) -> str:
    """An item's page, with the list it was opened from."""
    q = {"list": key} if known(key) else {}
    q.update({k: v for k, v in more.items() if v})
    return "/item/" + quote(str(iid), safe="") + ("?" + urlencode(q) if q else "")


def finding_page(cid: str, key: Optional[str] = None) -> str:
    """A finding's page, with the list it was opened from."""
    return "/case/" + quote(str(cid), safe="") + (
        "?" + urlencode({"list": key}) if known(key) else "")


def row_link(row: Mapping[str, Any], key: str) -> str:
    return (item_page(row["id"], key) if row["type"] == "item"
            else finding_page(row["id"], key))


def place(rows: Sequence[Mapping[str, Any]], rid: str
          ) -> tuple[Optional[int], Optional[Mapping[str, Any]], Optional[Mapping[str, Any]]]:
    """(this row's index, the row before, the row after); (None, None,
    None) when it is not in the list (answered meanwhile, or another
    list's)."""
    i = next((n for n, r in enumerate(rows) if r["id"] == rid
              or any(w["item_id"] == rid for w in r.get("batch") or ())), None)
    if i is None:
        return None, None, None
    return i, (rows[i - 1] if i > 0 else None), (rows[i + 1] if i + 1 < len(rows) else None)


def order(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """A list's IDs in order, for moving on after an answer: a row's ID, or
    for the facts that wait together, each fact's item ID (so after one of
    them the next fact opens)."""
    out: list[str] = []
    for r in rows:
        out += [w["item_id"] for w in r["batch"]] if r.get("batch") else [r["id"]]
    return out


def next_after(before: Sequence[str], after: Sequence[str], rid: str) -> Optional[str]:
    """After an answer to `rid`: the next open row of the list. `before` is
    the list's order just before the answer, `after` just after it. The
    first row still in the list that came after `rid`; else the first row
    left; None when the list is empty (back to the list)."""
    left = [x for x in after if x != rid]
    if not left:
        return None
    pos = {x: i for i, x in enumerate(before)}
    at = pos.get(rid, -1)
    later = [x for x in left if pos.get(x, len(before)) > at]
    return later[0] if later else left[0]


def first_shown(lists: Mapping[str, Sequence[Any]], keys: Sequence[str]) -> Optional[str]:
    """The first list in `keys` that has a row."""
    return next((k for k in keys if lists.get(k)), None)
