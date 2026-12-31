"""Pool-change items that a later day's traffic check settled (issue #92).

An `unmapped-epp` or `possible-new-pool` item asks the owner which pool an
InferencePool belongs to. On a pods-form day the traffic check places each
InferencePool itself (detectors/core/traffic/placement.py, `place_inference_pools`):
by cluster.yaml (rule a), by rule b or c, or carried from an earlier day's
placement. Those placements are kept in the day's verdict and its frozen
carry (snapshots/<day>/traffic-carry.json), not in cluster.yaml. Pick-up
reads cluster.yaml only, so without this the item stayed open and kept
asking.

The tick closes such an item once the day it checks places every
InferencePool the item asked about with one pool, by rule a, b, c or
carried. Rule d and waiting are not placements, so those items stay open.
As with the traffic-stop closer (ascender/tick.py): only items still open
(no answer file, not handled) and only from an earlier day. An answer the
owner wrote is left to that answer, and a day ticked again out of order
closes nothing newer than itself.

The loop that closes them is the general card re-check of issue 177 step
3 (ascender/changes/expiry.py), which also closes server and pool cards
whose question is gone. This module keeps what an item asked about and
whether a day placed it.

Reads stored files only. Never edits cluster.yaml.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import inbox

#: The change kinds that ask which pool an InferencePool belongs to.
KINDS = ("possible-new-pool", "unmapped-epp")
#: Rules that place an InferencePool in a pool (not d, not waiting).
PLACED = ("a", "b", "c", "carried")
BY = "ascender tick"


def thing_of(ws: Path, item: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The pool change behind an item, from changes/<day>.json."""
    p = Path(ws) / "changes" / f"{item.get('day')}.json"
    doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    rec = next((r for r in doc.get("inbox") or [] if r.get("item_id") == item.get("item_id")),
               None)
    if rec is None:
        return None
    key = list(rec.get("key") or [])
    for t in ((doc.get("pools") or {}).get("new") or []):
        if item.get("kind") == "pool-change" and [t.get("kind"), *(t.get("key") or [])] == key:
            return dict(t)
        if item.get("kind") == "epp-rollout" and \
                t.get("kind") in ("active-epp-changed", "epps-split") and \
                list(t.get("key") or []) == key:
            return dict(t)
    return None


def pool_cards(ws: Path) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(item, its pool change) for each pool-change item whose change can be
    read, the newest day first. Each day's changes file is read once."""
    docs: dict[str, dict[str, Any]] = {}
    out = []
    for it in inbox.walk(ws):
        if it.get("kind") != "pool-change":
            continue
        day = str(it.get("day"))
        if day not in docs:
            p = Path(ws) / "changes" / f"{day}.json"
            docs[day] = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        doc = docs[day]
        rec = next((r for r in doc.get("inbox") or []
                    if r.get("item_id") == it.get("item_id")), None)
        if rec is None:
            continue
        key = list(rec.get("key") or [])
        t = next((dict(x) for x in (doc.get("pools") or {}).get("new") or []
                  if [x.get("kind"), *(x.get("key") or [])] == key), None)
        if t is not None:
            out.append((it, t))
    return sorted(out, key=lambda r: (str(r[0].get("day")), str(r[0]["item_id"])),
                  reverse=True)


def card_of(cards: list[tuple[dict[str, Any], dict[str, Any]]], kind: str, key: Any, *,
            before: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The newest item in `cards` (pool_cards) about the change `kind` with
    `key`, of a day before `before` when given; None when there is none."""
    for it, t in cards:
        if t.get("kind") == kind and list(t.get("key") or []) == list(key) and \
                (before is None or str(it.get("day")) < before):
            return it
    return None


def _traffic(ws: Path, day: str) -> dict[str, Any]:
    """The day's traffic check, cluster part, from its verdict of record."""
    p = Path(ws) / "snapshots" / day / "verdict" / "summary.json"
    s = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    return dict((((s.get("cluster_checks") or {}).get("traffic") or {}).get("cluster")) or {})


def asked_about(ws: Path, item: Mapping[str, Any], t: Mapping[str, Any]
                ) -> list[tuple[str, str]]:
    """The (namespace, InferencePool) pairs the item asked about: the new
    InferencePool, or the ones the unmapped EPP reported on the item's day.
    Empty when that can't be read."""
    ns = str(t.get("namespace") or "")
    if not ns:
        return []
    if t.get("kind") == "possible-new-pool":
        ip = t.get("inference_pool")
        return [(ns, str(ip))] if ip else []
    if t.get("kind") == "unmapped-epp":
        epp = str(t.get("epp") or "")
        for r in _traffic(ws, str(item.get("day"))).get("epps") or []:
            if r.get("namespace") == ns and epp in (r.get("display"), r.get("name")):
                return [(ns, str(ip)) for ip in r.get("inference_pools") or []]
    return []


def placed_on(ws: Path, day: str, wanted: list[tuple[str, str]]
              ) -> Optional[tuple[str, list[dict[str, Any]]]]:
    """(pool, rows) when `day`'s traffic check placed every wanted
    InferencePool with one pool by rule a, b, c or carried; else None. A day
    whose traffic inputs were not read says nothing."""
    cl = _traffic(ws, day)
    inputs = cl.get("inputs") or {}
    if not wanted or inputs.get("traffic") != "ok" or inputs.get("epp_pools") != "ok":
        return None
    rows = {(r.get("namespace"), r.get("name")): r for r in cl.get("inference_pools") or []}
    got = [rows.get(k) for k in wanted]
    if any(r is None or r.get("rule") not in PLACED or not r.get("pool") for r in got):
        return None
    pools = {str(r["pool"]) for r in got}
    if len(pools) != 1:
        return None
    return pools.pop(), [dict(r) for r in got]


def end_placed_items(ws: Path, snap_id: str, at: Optional[str]) -> list[str]:
    """Mark handled each open unmapped-epp or possible-new-pool item of an
    earlier day once `snap_id`'s traffic check placed every InferencePool
    it asked about with one pool. Returns the item IDs. Safe to run twice.
    The tick runs it as part of the general card re-check
    (ascender/changes/expiry.py)."""
    from ascender.changes import expiry
    return expiry.end_cleared(ws, snap_id, None, at, only=("placed",))["placed"]
