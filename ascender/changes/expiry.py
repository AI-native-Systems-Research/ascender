"""Card expiry (issue 177 step 3): an earlier day's card whose question is
gone closes itself, and says why.

Every card of these kinds records its evidence day (the item's `day`, the
day the change check saw it) and is looked at again on each day the tick
goes through. When what it asked about is gone, the card is marked handled
by the tick with "not needed: on <day> ...". A question about a state that
no longer exists is not a question.

    traffic-stop          the pool's router checks ran again (the closer
                          that was in ascender/tick.py)
    pool-change:
      unmapped-epp,       the day's traffic check placed every InferencePool
      possible-new-pool   it asked about with one pool (rule a, b, c or
                          carried; ascender/changes/placed.py)
      possible-new-pool   also: the InferencePool is watched as a
                          provisional pool, or (a day scoped by the endpoint
                          lists) it is the only one the one pool that lost
                          its router runs on. Never because it is merely
                          gone: a quiet benchmark pool would close and
                          reopen its card each time.
      server-in-no-pool,  the day's servers check was read and no longer
      server-in-two-pools shows it. A day that cannot place the server
                          (an EPP in its namespace gave no usable endpoint
                          list, or the pods' names are not known) says
                          nothing. Servers in two pools' endpoint lists are
                          looked at again only on a day whose lists were
                          read and usable for each of the card's pools. The
                          card for a set of pools (issue #420) stays open
                          while any server is in all of their lists; when
                          its servers are in another set's lists instead,
                          it says so and names that card. An older card for
                          one pod is marked "replaced by" the card for the
                          set of pools the pod is in now
      pool-no-servers     the day's servers check counted servers for the
                          pool again (or it is not in cluster.yaml any more)

The guards of the two closers this generalizes are kept:

- only cards still open: no answer file, not handled. An answer the owner
  wrote is left to that answer, and nothing is answered for the owner;
- only cards of an earlier day, so a day ticked again out of order closes
  nothing newer than itself;
- a day whose inputs were not read says nothing either way.

For the three server and pool kinds one more: no later stored day (whose
servers check was read) still shows the thing, so re-ticking an old day
never closes a card a newer day still shows.

Closing changes nothing in cluster.yaml and writes no answer and no event,
so it runs with the owner's standing rule on or off. Retiring a pool, and
every other edit, stays with the owner or the standing rule's pick-up.
Reads stored files only. Safe to run twice.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender import inbox
from ascender.changes import placed, pools as poolmod

BY = "ascender tick"
#: The server and pool kinds a day's servers check settles.
SERVER_KINDS = ("server-in-no-pool", "server-in-two-pools", "pool-no-servers")
#: What end_cleared returns, each a list of item IDs.
PARTS = ("traffic_stops", "placed", "cleared")


def _summary(ws: Path, day: str) -> Optional[dict[str, Any]]:
    p = Path(ws) / "snapshots" / day / "verdict" / "summary.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _later_days(ws: Path, day: str) -> list[str]:
    d = Path(ws) / "snapshots"
    return sorted(p.parent.parent.name for p in d.glob("*/verdict/summary.json")
                  if p.parent.parent.name[:1].isdigit() and p.parent.parent.name > day) \
        if d.is_dir() else []


def _key(t: Mapping[str, Any]) -> str:
    return f"{t.get('kind')}:" + "/".join(str(x) for x in t.get("key") or [])


def _traffic_stop(summary: Mapping[str, Any], it: Mapping[str, Any], snap_id: str
                  ) -> Optional[str]:
    """Why an open traffic-stop item is over: the pool's router checks ran
    on `snap_id`. An onboarding pool runs no EPP rule, so its day says
    nothing either way."""
    pid = str(it.get("pool_id") or "")
    p = (summary.get("pools") or {}).get(pid)
    if p is None or p.get("epp_rules_stopped") or p.get("onboarding"):
        return None
    return (f"not needed: on {snap_id} the traffic check could tell pool {pid}'s router again "
            f"(status {p.get('traffic_status')}) and its router checks ran")


def _how(r: Mapping[str, Any]) -> str:
    if r.get("rule") == "carried":
        return f"{r['name']} (carried: {r.get('why') or 'placed on an earlier day'})"
    return f"{r['name']} (rule {r['rule']})"


def _placed(ws: Path, it: Mapping[str, Any], t: Mapping[str, Any], snap_id: str
            ) -> Optional[str]:
    hit = placed.placed_on(ws, snap_id, placed.asked_about(ws, it, t))
    if hit is None:
        return None
    pool, rows = hit
    return (f"not needed: on {snap_id} the traffic check placed "
            f"InferencePool{'s' if len(rows) > 1 else ''} "
            f"{', '.join(_how(r) for r in rows)} with pool {pool}")


def _watched(summary: Mapping[str, Any], facts: Mapping[str, Any], t: Mapping[str, Any],
             snap_id: str) -> Optional[str]:
    """A possible-new-pool the day watches without the owner: as a
    provisional pool, or as the only InferencePool its one candidate pool
    runs on (a day scoped by the endpoint lists)."""
    if not facts.get("traffic_ok"):
        return None
    ns, ip = str(t.get("namespace") or ""), str(t.get("inference_pool") or "")
    cl = ((summary.get("cluster_checks") or {}).get("traffic") or {}).get("cluster") or {}
    row = next((r for r in cl.get("inference_pools") or []
                if r.get("namespace") == ns and r.get("name") == ip), None)
    if row is not None and row.get("provisional_pool"):
        pp = row["provisional_pool"]
        return (f"not needed: on {snap_id} InferencePool {ip} in {ns} is watched as provisional "
                f"pool {pp} (not in cluster.yaml); name it or merge it with `ascender cluster "
                "change draft` when you like")
    now = (facts.get("things") or {}).get(_key(t)) or {}
    if now and not now.get("quiet"):
        return None   # the day still asks it (several candidates, or an overlap)
    cands = list(now.get("provisional_for") or [])
    if now.get("quiet") and len(cands) == 1:
        return (f"not needed: on {snap_id} pool {cands[0]} runs on InferencePool {ip} (the only "
                "pool there that lost its router)")
    return None


def _servers(summary: Mapping[str, Any]) -> dict[str, Any]:
    return dict(((summary.get("cluster_checks") or {}).get("servers")) or {})


def _unrouted(sv: Mapping[str, Any], ns: str) -> dict[str, Any]:
    """The day's servers check's footnote entry for `ns`, or {}."""
    return dict((((sv.get("unrouted") or {}).get("namespaces")) or {}).get(ns) or {})


def _lists_usable(summary: Mapping[str, Any], facts: Mapping[str, Any], pools: Sequence[Any],
                  ns: str) -> bool:
    """The day's endpoint lists were read and usable for each of `pools`
    (placed by the lists, a provisional pool, or each of its
    InferencePools with a usable list)."""
    if not facts.get("lists_day") or not pools:
        return False
    return poolmod.lists_usable(summary, pools, ns)


def _overlap_card(cards: Optional[list[tuple[dict[str, Any], dict[str, Any]]]],
                  t: Mapping[str, Any]) -> str:
    """`card <ID>` for the card about servers set `t`, or words for one not
    written yet."""
    it = placed.card_of(cards or [], str(t.get("kind")), t.get("key") or [])
    return (f"card {it['item_id']}" if it is not None else
            "the change check's card for that day")


def _overlap_cleared(facts: Mapping[str, Any], t: Mapping[str, Any], snap_id: str,
                     cards: Optional[list[tuple[dict[str, Any], dict[str, Any]]]],
                     pods: Sequence[str]) -> str:
    """Why a card about servers a set of pools' endpoint lists share is
    over: none of them is shared by those pools any more, or they are now
    shared by another set of pools (named, never "in one pool")."""
    ns, pools = str(t.get("namespace") or ""), list(t.get("pools") or [])
    mine = set(pods)
    other = [x for x in (facts.get("things") or {}).values()
             if poolmod.by_lists(x) and str(x.get("namespace") or "") == ns
             and mine & set(x.get("pods") or [])]
    if other:
        return (f"not needed: on {snap_id} the servers in {ns} that pools "
                f"{poolmod._and(pools)} shared are now in the endpoint lists of another set "
                "of pools: "
                + "; ".join(f"pools {poolmod._and(x.get('pools') or [])} "
                            f"({_overlap_card(cards, x)})" for x in other)
                + ". That card asks about them")
    return (f"not needed: on {snap_id} no server in {ns} is in the endpoint lists of pools "
            f"{poolmod._and(pools)} together any more (the lists were usable for each of them "
            "that day)")


def _replaced(facts: Mapping[str, Any], t: Mapping[str, Any], snap_id: str,
              cards: Optional[list[tuple[dict[str, Any], dict[str, Any]]]]) -> Optional[str]:
    """For an older card about one pod in two pools' endpoint lists: the
    card for the set of pools it is in now, which replaces it; None when the
    pod is in no such set that day."""
    ns, pod = str(t.get("namespace") or ""), str(t.get("pod") or "")
    for x in (facts.get("things") or {}).values():
        if poolmod.by_lists(x) and str(x.get("namespace") or "") == ns and \
                pod in (x.get("pods") or []):
            return (f"replaced by {_overlap_card(cards, x)}: on {snap_id} server {pod} in {ns} "
                    f"is one of {x.get('servers')} servers in the endpoint lists of pools "
                    f"{poolmod._and(x.get('pools') or [])}, and that one card asks about them "
                    "all")
    return None


def _cleared(summary: Mapping[str, Any], facts: Mapping[str, Any], t: Mapping[str, Any],
             snap_id: str, declared: Optional[Sequence[str]],
             cards: Optional[list[tuple[dict[str, Any], dict[str, Any]]]] = None,
             item: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """Why a server or pool card's question is gone on `snap_id`, or None
    when the day still shows it or could not tell. `cards`: the pool cards
    (placed.pool_cards), to name a card that replaces this one. `item`: the
    card, for the servers it last counted."""
    if not facts.get("servers_ok") or _key(t) in (facts.get("things") or {}):
        return None
    kind, ns = t.get("kind"), str(t.get("namespace") or "")
    sv = _servers(summary)
    if kind == "pool-no-servers":
        pid = str((t.get("key") or [t.get("pool_id")])[0])
        if declared is not None and pid not in declared:
            return f"not needed: on {snap_id} pool {pid} is not in cluster.yaml any more"
        n = ((sv.get("pools") or {}).get(pid) or {}).get("servers_counted")
        if not isinstance(n, int) or n <= 0:
            return None
        return (f"not needed: on {snap_id} pool {pid} had {n} vLLM server{'s' if n != 1 else ''} "
                "counted again")
    if kind == "server-in-no-pool":
        un = _unrouted(sv, ns)
        if un.get("state") in ("not_placed", "names_not_known"):
            return None   # the day could not place servers there: it cannot tell
        if un.get("state") == "unrouted":
            if t.get("pod") and t["pod"] in (un.get("pods") or []):
                return (f"not needed: on {snap_id} server {t['pod']} in {ns} is in no endpoint "
                        "list we saw: no router Ascender sees sends it requests, so that day's "
                        "view notes it, and it is not asked about")
            return (f"not needed: on {snap_id} Ascender placed servers in {ns} by the EPPs' "
                    "endpoint lists; a server in a list is routed, and the "
                    f"{len(un.get('pods') or [])} in no list are noted in that day's view, "
                    "not asked about")
        here = [p for p in (sv.get("pools") or {}).values() if p.get("namespace") == ns]
        if facts.get("lists_day") and here and all(
                p.get("servers_from") == "endpoint_lists" for p in here):
            return (f"not needed: on {snap_id} Ascender placed servers by the EPPs' endpoint "
                    "lists; servers in no list are noted in that day's view, not asked about")
        if t.get("pod"):
            return (f"not needed: on {snap_id} the servers check found server {t['pod']} in {ns} "
                    "in a pool, or not at all")
        what = f"{t.get('label_name') or 'label'}={t.get('label_value') or '(none)'}"
        return (f"not needed: on {snap_id} the servers check found no server in {ns} with "
                f"{what} outside a pool")
    if kind == "server-in-two-pools":
        # A server two pools' endpoint lists name is told only by a day
        # whose lists were read and usable for both pools: a label day
        # makes no row keyed by pod, so it says nothing.
        if t.get("from") == "endpoint_lists" and not _lists_usable(
                summary, facts, list(t.get("pools") or []), ns):
            return None
        if poolmod.by_lists(t):
            last = ((item or {}).get("overlap") or {}).get("pods")
            pods = [str(p) for p in (last if isinstance(last, list) else t.get("pods") or [])]
            return _overlap_cleared(facts, t, snap_id, cards, pods)
        if t.get("pod") and t.get("from") == "endpoint_lists":
            why = _replaced(facts, t, snap_id, cards)
            if why:
                return why
        if t.get("pod"):
            where = ("is in one pool's endpoint list only" if t.get("from") == "endpoint_lists"
                     else "is claimed by one pool only, or gone")
            return f"not needed: on {snap_id} server {t['pod']} in {ns} {where}"
        what = f"{t.get('label_name') or 'label'}={t.get('label_value') or '(none)'}"
        return (f"not needed: on {snap_id} no server in {ns} with {what} matches two pools "
                "any more")
    return None


def end_cleared(ws: Path, snap_id: str, cluster: Any = None, at: Optional[str] = None, *,
                only: Optional[Sequence[str]] = None) -> dict[str, list[str]]:
    """Close each open card of an earlier day whose question `snap_id`
    shows is gone. {"traffic_stops", "placed", "cleared"}: the item IDs
    closed, by kind of reason. `only`: some of PARTS. `cluster`: the
    declared pools (a pool-no-servers card of a pool not declared any more
    closes); None leaves that out. Safe to run twice."""
    ws = Path(ws)
    want = set(only or PARTS)
    out: dict[str, list[str]] = {k: [] for k in PARTS}
    summary = _summary(ws, snap_id)
    if summary is None:
        return out
    cache: dict[str, dict[str, Any]] = {}

    def facts_of(day: str) -> dict[str, Any]:
        if day not in cache:
            cache[day] = poolmod.pool_facts(ws / "snapshots" / day, None)
        return cache[day]

    later: Optional[list[str]] = None

    def shown_later(key: str) -> bool:
        nonlocal later
        if later is None:
            later = _later_days(ws, snap_id)
        return any(facts_of(d).get("servers_ok") and key in (facts_of(d).get("things") or {})
                   for d in later)

    declared = list(cluster.pool_ids()) if cluster is not None else None
    close: list[tuple[str, str, str]] = []
    cards: Optional[list[tuple[dict[str, Any], dict[str, Any]]]] = None
    for it in inbox.walk(ws):
        if it["state"] != "open" or not str(it.get("day") or "") < snap_id:
            continue
        iid = str(it["item_id"])
        if it.get("kind") == "traffic-stop":
            why = _traffic_stop(summary, it, snap_id) if "traffic_stops" in want else None
            if why:
                close.append(("traffic_stops", iid, why))
            continue
        if it.get("kind") != "pool-change":
            continue
        t = placed.thing_of(ws, it)
        if t is None:
            continue
        kind = t.get("kind")
        if kind in placed.KINDS:
            why = _placed(ws, it, t, snap_id) if "placed" in want else None
            if why:
                close.append(("placed", iid, why))
                continue
            if kind == "possible-new-pool" and "cleared" in want:
                why = _watched(summary, facts_of(snap_id), t, snap_id)
                if why:
                    close.append(("cleared", iid, why))
        elif kind in SERVER_KINDS and "cleared" in want:
            if cards is None and kind == "server-in-two-pools":
                cards = placed.pool_cards(ws)
            why = _cleared(summary, facts_of(snap_id), t, snap_id, declared, cards, it)
            if why and not shown_later(_key(t)):
                close.append(("cleared", iid, why))
    for part, iid, why in close:
        inbox.mark_handled(ws, iid, by=BY, answer_digest=None, at=at, result=why)
        out[part].append(iid)
    return out


def lines(res: Mapping[str, Sequence[str]], n: Callable[[int, str], str]) -> list[str]:
    """The tick's lines for what end_cleared closed (`n` counts a noun)."""
    out = []
    if res.get("traffic_stops"):
        out.append(f"  traffic check: {n(len(res['traffic_stops']), 'router question')} of an "
                   "earlier day closed, not needed: the pool's router was found again and its "
                   "checks ran")
    if res.get("placed"):
        out.append(f"  traffic check: {n(len(res['placed']), 'which-pool question')} of an "
                   "earlier day closed, not needed: the traffic check placed its InferencePools")
    if res.get("cleared"):
        out.append(f"  change check: {n(len(res['cleared']), 'pool question')} of an earlier "
                   "day closed, not needed: what they asked about is gone (each card says why)")
    return out
