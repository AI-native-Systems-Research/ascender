"""The links and fixed words the actions share with the pages.

ascender.ui.actions builds the next page's link and the Confirm words from
these, so it needs no page code. ascender.ui.pages uses the same names
(it imports them from here).
"""
from __future__ import annotations

from urllib.parse import quote

#: How a finding was closed, in words.
CLOSE_WORDS = {"nothing-to-do": "nothing to do", "cant-tell": "can't tell from here"}
#: The words above the command on a Confirm page, when the command does the
#: same thing as Confirm. An action whose command does something else (only
#: "Do this now": it lists the queue) gives its own words instead.
SAME_FROM_A_TERMINAL = ("The same thing from a terminal (the record then says "
                        "<code>source: chat</code> instead of <code>source: ui</code>):")
#: The same words with no markup, for the JSON API.
SAME_FROM_A_TERMINAL_TEXT = ("The same thing from a terminal (the record then says "
                             "source: chat instead of source: ui):")
#: The inbox kind of a hand-off's "say when it shipped" (guide.INPUT_WHAT).
HANDOFF_KIND = "handoff"
#: Where the hand-off ticks go (ascender.ui.actions.HANDOFFS_PATH): one day,
#: one name and one Confirm for every tick.
SHIP_ACTION = "/handoffs/shipped"
#: Where the routine ticks go (ascender.ui.actions.ROUTINE_PATH): one name
#: and one Confirm for every tick (issue #148, part 4).
ROUTINE_ACTION = "/routine/approve"


def case_link(cid: str) -> str:
    return "/case/" + quote(cid, safe="")


def item_link(iid: str) -> str:
    return f"/inbox/{quote(iid, safe='')}"


def ship_value(iid: str, digest: str) -> str:
    """A tick's value: the item ID and the digest of its file, so an item
    that changed since the page was drawn is refused."""
    return f"{iid}:{digest}"


def routine_value(iid: str, digest: str, choice: str) -> str:
    """A routine tick's value: the item ID, the digest of its file and the
    choice Ascender suggests, as the page shows it. An item that changed, or
    whose suggestion changed, since the page was drawn is refused."""
    return f"{iid}:{digest}:{choice}"
