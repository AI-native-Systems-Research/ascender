"""`ascender cluster pick-up`: the cluster changes the daily check detected,
put into cluster.yaml by Ascender itself (owner, 2026-12-03: "I want all
detected cluster changes picked up automatically -- i don't want to be
prompted for it"). One thing it never adds: a pool in a namespace no pool
is in. That widens the daily reads, so the card asks the owner first
(issue #423, which narrows that decision).

    ascender cluster pick-up [--workspace W] [--dry-run] [--json]

The change check (ascender/changes/run.py) still writes a `pool-change` or
`epp-rollout` item for each change it sees, as before; the tick's code
never edits cluster.yaml (tests/test_phase3_tick_safety.py). This command
runs next, first in the moving-on run (`ascender move-on` lists it first),
and goes through each open one:

- **It can tell the edit**: the edit is made at once, with a dated copy of
  the old file (`cluster.yaml.bak-<day>-auto-<item>`), the draft kept under
  cluster-changes/, a `cluster-yaml-changed` event under the standing rule
  and a `cluster-change-picked-up` event. The item is marked handled with
  what was done, so nothing waits on the owner.
- **Nothing to change**: the item is marked handled, saying why (the EPP
  is already the pool's active one in cluster.yaml, say). An
  `unmapped-epp` or `possible-new-pool` item whose InferencePools a later
  day's traffic check placed (rule a, b, c or carried) is closed by the
  tick before it gets here (ascender/changes/placed.py, expiry.py).
- **A pool with no servers**: retired only once it had none 3 stored days
  in a row (owner, 2026-12-03). Before that the item is handled as
  "watching"; each run looks again (`_quiet_pools`) and retires it on the
  third day. Not while servers in its namespace belong to no pool (or are
  in no endpoint list): their label may just have changed, and that asks.
  With the rule on or off, the tick closes the item by itself once the
  pool has servers again (ascender/changes/expiry.py).
- **It can't tell** (servers two pools claim, an EPP that reports two
  declared pools, several pools a new router could belong to): the item
  stays open for the owner, who answers it on the page, in the inbox or in
  chat. Their declare, retire or fix makes the edit at once (no second go
  card: ascender.cases.change_answers).

What "can tell" means, for each kind:

    possible-new-pool    a new InferencePool: when the namespace holds a
                         declared pool whose InferencePool has the same name
                         stem (maple-production and maple-production-decode:
                         prefill, decode, p, d dropped from the end), it is
                         another router of that pool; with no such pool, a
                         new pool named after it; with several, it asks.
                         In a namespace no pool is in, it always asks
                         (issue #423): that widens the daily reads.
                         Its EPPs are added as active from that day. It
                         also asks when rules b and c found several pools
                         it could replace (issue 177 Rule 3). One the newest
                         stored day watches as a provisional pool needs
                         nothing: naming it is the owner's cluster.yaml
                         change (on a day scoped by the endpoint lists it
                         makes no card at all).
    unmapped-epp         an EPP that reports InferencePools of one declared
                         pool and some no pool declares: those are added to
                         that pool. Otherwise it asks.
    epp-reports-other    a declared EPP reporting another declared pool: it
                         moves to that pool. Reporting InferencePools nobody
                         declares: they are added to its own pool.
    servers-undeclared-ns  vLLM servers in a namespace no pool is in: always
                         asks (issue #423; this widens the daily reads, A6,
                         A7), and the owner's `declare` adds the pool. Run
                         after every possible-new-pool card: while one for
                         the namespace is open, that is the one card that
                         asks (its declare adds the pool with its
                         InferencePool) and this one is handled, naming it,
                         so one pool is never added twice.
    pool-no-servers      retired after 3 days in a row (above).
    active-epp-changed   the EPP becomes the pool's active one from that day
                         (`pool confirm-epp`, with the match the traffic check
                         told it apart by). Already active: nothing to do.
    epps-split           never edited (backlog item 3): handled as
                         "watching" until a later day shows a move (an
                         active-epp-changed) or the routers serving together
                         3 days in a row (an epps-together).
    epps-together        the pool becomes `epp_mode: active-active` and each
                         of its routers active from that day; nothing is
                         demoted.
    router-joined        in an active-active pool: the EPP becomes active from
                         that day. Not active-active any more: it asks.
    router-left          in an active-active pool: retired once it carried no
                         traffic 3 stored days in a row ("watching" before;
                         each run looks again, `_quiet_routers`).
    server-in-no-pool,   always ask. On a day scoped by the endpoint lists
    server-in-two-pools  a server in no list makes no item (a footnote in
                         the day's view); a server in two pools' lists does.

It does all this only while the owner's standing rule covers it (its
`cluster-change` step: `ascender standing-rule on --who <name>` again
agrees to it). With the rule off, or turned on before the step was on its
list, it changes nothing and says so: every item waits on the owner, as
before. It may run unattended: the owner's on-event is the go. It changes
nothing in the cluster itself; it reads only the stored snapshots.

`--dry-run` says what it would do and writes nothing. Safe to run twice.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender import cluster_change, inbox, ledger, standing_rule
from ascender.changes import placed, pools as poolmod
from detectors.core import scope

PICKED = "cluster-change-picked-up"
BY = "ascender cluster pick-up"
KINDS = ("pool-change", "epp-rollout")
#: A pool with no servers this many stored days in a row is retired.
QUIET_DAYS = 3
#: Dropped from the end of an InferencePool's name to compare two routers.
ROLE_TOKENS = scope.ROLE_TOKENS
EDIT, NONE, WAIT, ASK = "edit", "nothing", "watching", "ask"
#: Why a pool in a namespace no pool is in always asks (issue #423: the
#: owner asked to be asked first).
NEW_NAMESPACE = ("watching it widens the daily reads to the namespace (A6, A7), so Ascender "
                 "asks you first, also under your standing rule; nothing is added until you "
                 "answer `declare` on this card")


class PickupError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Reading what the change check saw
# --------------------------------------------------------------------------- #


#: The pool change behind an item (shared with the tick's closer).
thing_of = placed.thing_of


def _summary(ws: Path, day: str) -> dict[str, Any]:
    p = Path(ws) / "snapshots" / day / "verdict" / "summary.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _epp_row(ws: Path, day: str, namespace: str, display: str) -> Optional[dict[str, Any]]:
    rows = ((((_summary(ws, day).get("cluster_checks") or {}).get("traffic") or {})
             .get("cluster") or {}).get("epps") or [])
    for r in rows:
        if r.get("namespace") == namespace and display in (r.get("display"), r.get("name")):
            return dict(r)
    return None


def _pool_block(ws: Path, day: str, pid: str) -> dict[str, Any]:
    return dict(((((_summary(ws, day).get("cluster_checks") or {}).get("traffic") or {})
                  .get("pools") or {}).get(pid)) or {})


def _declaring(cluster: scope.Cluster, ns: str, ip: str) -> list[str]:
    return sorted(p.id for p in cluster.pools_in_namespace(ns) if ip in p.inference_pools)


#: The stem rule lives in core (the traffic check's provisional pools use it too).
stem = scope.name_stem


def _active_since(cluster: scope.Cluster, pid: str, day: str) -> dict[str, str]:
    """EPP -> since, for the pool's EPPs active on or before `day`."""
    return {e.name: str(e.since or "") for e in cluster.active_epps(pid)
            if not e.since or str(e.since) <= day}


# --------------------------------------------------------------------------- #
# What to do with one change
# --------------------------------------------------------------------------- #


def _ask(why: str) -> dict[str, Any]:
    return {"do": ASK, "why": why}


def _none(why: str) -> dict[str, Any]:
    return {"do": NONE, "why": why}


def _edit(ops: list[dict[str, Any]], why: str) -> dict[str, Any]:
    return {"do": EDIT, "ops": ops, "why": why}


def decide(ws: Path, item: Mapping[str, Any], t: Optional[Mapping[str, Any]],
           cluster: scope.Cluster, *, settled: Optional[Mapping[str, str]] = None
           ) -> dict[str, Any]:
    """What to do with one item's change: {"do": edit | confirm | nothing |
    watching | ask, "why", ...}. Reads only. `settled`: item ID -> what this
    run already decided for it (a dry run leaves those items open)."""
    if t is None:
        return _ask(f"changes/{item.get('day')}.json does not say what change this item is about")
    kind, day = str(t.get("kind")), str(item.get("day"))
    key = list(t.get("key") or [])
    try:
        if kind == "possible-new-pool":
            return _new_pool(ws, item, t, cluster)
        if kind == "unmapped-epp":
            return _unmapped(ws, t, day, cluster)
        if kind == "epp-reports-other":
            return _reports_other(ws, t, day, cluster)
        if kind == "servers-undeclared-ns":
            ns = str(t.get("namespace") or key[0])
            if cluster.pools_in_namespace(ns):
                return _none(f"namespace {ns} holds a declared pool now")
            card = _new_pool_card(ws, ns, item, settled or {})
            if card is not None:
                return card
            return _ask(f"{t.get('servers')} vLLM server(s) in namespace {ns}, which no pool "
                        f"is in: {NEW_NAMESPACE}")
        if kind == "pool-no-servers":
            pid = str(key[0]) if key else str(t.get("pool_id"))
            if pid not in cluster.pool_ids():
                return _none(f"pool {pid} is not declared any more")
            return _quiet(ws, pid, cluster)
        if kind == "epps-split":
            return _split(t, day, cluster)
        if kind == "active-epp-changed":
            return _epp(ws, t, day, cluster)
        if kind == "epps-together":
            return _together(t, day, cluster)
        if kind == "router-joined":
            return _joined(t, day, cluster)
        if kind == "router-left":
            return _left(ws, t, cluster)
    except cluster_change.ClusterChangeError as exc:
        return _ask(str(exc))
    return _ask({"server-in-no-pool": "which pool these servers belong to can't be told from "
                                      "what was seen",
                 "server-in-two-pools": "which of the two pools these servers belong to can't "
                                        "be told from what was seen"}.get(
        kind, f"Ascender does not pick up a {kind} change by itself"))


def _new_pool_card(ws: Path, ns: str, item: Mapping[str, Any],
                   settled: Mapping[str, str]) -> Optional[dict[str, Any]]:
    """For a servers-undeclared-ns item: what an open possible-new-pool card
    in the same namespace means for it, or None when there is none. That
    card adds the pool with its InferencePool, so it is the one card that
    asks: this one is handled, naming it (issue #423), and a bare pool is
    never added beside it."""
    for it in inbox.walk(ws):
        iid = str(it.get("item_id"))
        if it.get("state") != "open" or it.get("kind") != "pool-change" or \
                iid == item.get("item_id"):
            continue
        t = thing_of(ws, it)
        if not t or t.get("kind") != "possible-new-pool" or str(t.get("namespace")) != ns:
            continue
        ip = t.get("inference_pool")
        if settled.get(iid) == EDIT:
            return _none(f"{it['item_id']} adds namespace {ns}'s pool, with InferencePool {ip}")
        if iid in settled:
            continue
        return _none(f"asked on {iid}: InferencePool {ip} in namespace {ns}; your declare there "
                     "adds the namespace's pool, with its InferencePool, so this card needs "
                     "no answer of its own")
    return None


def _provisional_row(ws: Path, ns: str, ip: str) -> Optional[str]:
    """The provisional pool the newest stored day watches the InferencePool
    as, or None."""
    days = _days(ws)
    if not days:
        return None
    rows = ((((_summary(ws, days[-1]).get("cluster_checks") or {}).get("traffic") or {})
             .get("cluster") or {}).get("inference_pools") or [])
    row = next((r for r in rows if r.get("namespace") == ns and r.get("name") == ip), None)
    return str(row["provisional_pool"]) if row and row.get("provisional_pool") else None


def _new_pool(ws: Path, item: Mapping[str, Any], t: Mapping[str, Any],
              cluster: scope.Cluster) -> dict[str, Any]:
    ns, ip = str(t.get("namespace")), str(t.get("inference_pool"))
    have = _declaring(cluster, ns, ip)
    if have:
        return _none(f"InferencePool {ip} is declared in cluster.yaml now (pool {have[0]})")
    here = cluster.pools_in_namespace(ns)
    if not here:
        return _ask(f"InferencePool {ip} is in namespace {ns}, which no pool is in: "
                    f"{NEW_NAMESPACE}")
    same = sorted({p.id for p in here if any(stem(x) == stem(ip) for x in p.inference_pools)})
    if len(same) > 1:
        return _ask(f"InferencePool {ip} could be another router of pools {', '.join(same)}")
    cands = [str(c) for c in t.get("provisional_for") or []]
    if len(cands) > 1:
        return _ask(f"rules b and c found several pools InferencePool {ip} could replace: "
                    f"{', '.join(cands)}")
    pp = _provisional_row(ws, ns, ip)
    if pp and not same:
        return _none(f"watched as provisional pool {pp}; naming it is your cluster.yaml change")
    value = same[0] if same else None
    ops, why = cluster_change.ops_for_pool_change(ws, item, "declare", value)
    why = why.replace("as the owner answered on", "picked up from")
    return _edit(ops, why)


def _unmapped(ws: Path, t: Mapping[str, Any], day: str, cluster: scope.Cluster
              ) -> dict[str, Any]:
    ns = str(t.get("namespace"))
    row = _epp_row(ws, day, ns, str(t.get("epp")))
    if row is None:
        return _ask(f"the EPP {t.get('epp')} is not in that day's traffic check")
    ips = [str(x) for x in row.get("inference_pools") or []]
    if not ips:
        return _ask(f"EPP {t.get('epp')} reports no InferencePool, so its pool can't be told")
    owners = sorted({p for ip in ips for p in _declaring(cluster, ns, ip)})
    loose = [ip for ip in ips if not _declaring(cluster, ns, ip)]
    if len(owners) == 1 and loose:
        pid = owners[0]
        return _edit([{"op": "add_inference_pool", "pool": pid, "inference_pool": ip}
                      for ip in loose],
                     f"EPP {t.get('epp')} reports InferencePools {', '.join(ips)}; "
                     f"{', '.join(i for i in ips if i not in loose)} is pool {pid}'s, so "
                     f"{', '.join(loose)} is added to pool {pid} (picked up from {day})")
    if not loose:
        if len(owners) == 1:
            return _none(f"its InferencePools are all pool {owners[0]}'s in cluster.yaml now")
        return _ask(f"EPP {t.get('epp')} reports InferencePools of pools {', '.join(owners)}")
    return _ask(f"EPP {t.get('epp')} reports InferencePools {', '.join(ips)}, and none of them "
                "is a declared pool's, so which pool it serves can't be told")


def _reports_other(ws: Path, t: Mapping[str, Any], day: str, cluster: scope.Cluster
                   ) -> dict[str, Any]:
    ns, name = str(t.get("namespace")), str(t.get("epp"))
    e = cluster.epp(name, ns)
    if e is None:
        return _none(f"EPP {name} is not in cluster.yaml any more")
    other = t.get("reported_pool")
    if other:
        other = str(other)
        if other not in cluster.pool_ids():
            return _ask(f"EPP {name} reports pool {other}, which is not declared")
        if e.pool == other:
            return _none(f"EPP {name} is pool {other}'s in cluster.yaml now")
        return _edit([{"op": "set_epp", "name": name, "pool": other, "role": e.role,
                       "since": e.since}],
                     f"EPP {name} was listed under pool {e.pool} but reports pool {other}: "
                     f"moved to pool {other} (picked up from {day})")
    row = _epp_row(ws, day, ns, name)
    loose = [str(ip) for ip in (row or {}).get("inference_pools") or []
             if not _declaring(cluster, ns, str(ip))]
    if not loose:
        return _ask(f"which InferencePool EPP {name} reports can't be read from {day}")
    return _edit([{"op": "add_inference_pool", "pool": e.pool, "inference_pool": ip}
                  for ip in loose],
                 f"EPP {name} of pool {e.pool} reports InferencePool {', '.join(loose)}, which "
                 f"no pool declared: added to pool {e.pool} (picked up from {day})")


def _match_of(block: Mapping[str, Any], epp: str) -> Optional[dict[str, str]]:
    """The `match:` to write on a picked-up EPP's cluster.yaml entry: a
    legacy day's unconfirmed job match, or None. Never a pod match (the
    pods form's): pod names change on every rollout."""
    m = block.get("epp_match") or {}
    if m.get("label") == "pod":
        return None
    if block.get("top_epp") == epp and m.get("label") and m.get("values") and \
            not m.get("confirmed"):
        return {"label": str(m["label"]), "value": str(list(m["values"])[0])}
    return None


def _epp(ws: Path, t: Mapping[str, Any], day: str, cluster: scope.Cluster) -> dict[str, Any]:
    pid = str(t.get("pool_id"))
    if pid not in cluster.pool_ids():
        return _none(f"pool {pid} is not declared any more")
    epps = [str(t["epp"])] if t.get("kind") == "active-epp-changed" else \
        [str(x) for x in t.get("epps") or []]
    if not epps or any("/" in e for e in epps):
        return _ask(f"the EPP of pool {pid} has no name the traffic check could tell")
    active = _active_since(cluster, pid, day)
    new = [e for e in epps if e not in active]
    if not new:
        return _none(f"{', '.join(epps)} {'is' if len(epps) == 1 else 'are'} already pool "
                     f"{pid}'s active EPP{'' if len(epps) == 1 else 's'} in cluster.yaml")
    if len(new) > 1:
        return _ask(f"pool {pid}'s traffic is split across {', '.join(new)}, none of them "
                    "active in cluster.yaml yet")
    block = _pool_block(ws, day, pid)
    return {"do": "confirm", "pool": pid, "epp": new[0], "day": day,
            "match": _match_of(block, new[0]),
            "why": f"pool {pid}'s traffic went to {new[0]} on {day}: it is the pool's active "
                   "EPP from that day (the day is marked mixed)"}


def _split(t: Mapping[str, Any], day: str, cluster: scope.Cluster) -> dict[str, Any]:
    """A split is never edited by pick-up (backlog item 3): demoting the
    old active EPP on a split was a wrong edit for routers that serve
    together, and flipped back on the next day. It is watched until a
    later day shows a move (active-epp-changed, confirmed as before) or 3
    days of the routers serving together (epps-together)."""
    pid = str(t.get("pool_id"))
    return {"do": WAIT, "pool": pid,
            "why": f"pool {pid}'s traffic was split across "
                   f"{' + '.join(str(x) for x in t.get('epps') or []) or 'several EPPs'} on "
                   f"{day}. Ascender changes nothing on a split: a later day shows either a "
                   "move to one router (then it is confirmed) or the routers serving together "
                   "3 days in a row (then active-active is proposed)"}


def _together(t: Mapping[str, Any], day: str, cluster: scope.Cluster) -> dict[str, Any]:
    pid = str(t.get("pool_id"))
    if pid not in cluster.pool_ids():
        return _none(f"pool {pid} is not declared any more")
    epps = [str(e) for e in t.get("epps") or []]
    ops = cluster_change.ops_active_active(cluster, pid, epps, day)
    if not ops:
        return _none(f"pool {pid} is active-active with {' + '.join(epps)} in cluster.yaml "
                     "already")
    return _edit(ops, f"pool {pid}'s routers {' + '.join(epps)} served together on "
                      f"{t.get('days') or 3} stored days in a row, up to {day}: the pool is "
                      "active-active (picked up from the router timeline); nothing is demoted")


def _joined(t: Mapping[str, Any], day: str, cluster: scope.Cluster) -> dict[str, Any]:
    pid, epp = str(t.get("pool_id")), str(t.get("epp"))
    if pid not in cluster.pool_ids():
        return _none(f"pool {pid} is not declared any more")
    if cluster.epp_mode(pid) != "active-active":
        return _ask(f"pool {pid} is not active-active in cluster.yaml any more, so whether "
                    f"{epp} replaces its router can't be told")
    ops = cluster_change.ops_router(cluster, pid, epp, "active", day)
    if not ops:
        return _none(f"{epp} is already one of pool {pid}'s active routers in cluster.yaml")
    return _edit(ops, f"router {epp} carried traffic in active-active pool {pid} on {day}: "
                      "active from that day (picked up; nothing is demoted)")


def router_quiet(ws: Path, pid: str, epp: str) -> tuple[int, Optional[str], Optional[str]]:
    """(stored days in a row, newest first, that the active-active pool's
    router carried no traffic, the newest such day, the oldest). Days whose
    traffic inputs were not read are skipped, never counted as quiet."""
    n, newest, oldest = 0, None, None
    for day in reversed(_days(ws)):
        s = _summary(ws, day)
        tr = (s.get("cluster_checks") or {}).get("traffic") or {}
        inputs = (tr.get("cluster") or {}).get("inputs") or {}
        if inputs.get("traffic") != "ok" or inputs.get("epp_pools") != "ok":
            continue
        b = (tr.get("pools") or {}).get(pid) or {}
        if b.get("mode") != "active-active" or b.get("epp_rules_stopped"):
            break
        if epp not in ((b.get("router_changes") or {}).get("left") or []):
            break
        newest = newest or day
        oldest = day
        n += 1
        if n >= QUIET_DAYS:
            break
    return n, newest, oldest


def _left(ws: Path, t: Mapping[str, Any], cluster: scope.Cluster) -> dict[str, Any]:
    """A router that left an active-active pool: retired once it carried no
    traffic 3 stored days in a row (as a pool with no servers). Whether it
    left cleanly is the router check's to judge (backlog item 2)."""
    pid, epp = str(t.get("pool_id")), str(t.get("epp"))
    if pid not in cluster.pool_ids():
        return _none(f"pool {pid} is not declared any more")
    e = cluster.epp(epp, cluster.pool(pid).namespace)
    if e is None or e.role != "active":
        return _none(f"{epp} is not an active router of pool {pid} in cluster.yaml any more")
    n, newest, oldest = router_quiet(ws, pid, epp)
    if n == 0:
        return _none(f"router {epp} of pool {pid} carries traffic again")
    if n < QUIET_DAYS:
        return {"do": WAIT, "pool": pid,
                "why": f"router {epp} of active-active pool {pid} carried no traffic on {n} "
                       f"stored day(s) in a row, up to {newest}; Ascender retires it by itself "
                       f"after {QUIET_DAYS}"}
    return _edit(cluster_change.ops_router(cluster, pid, epp, "retired", oldest),
                 f"router {epp} of active-active pool {pid} carried no traffic on {QUIET_DAYS} "
                 f"stored days in a row, up to {newest}: retired from {oldest}")


# --------------------------------------------------------------------------- #
# A pool with no servers, 3 days in a row
# --------------------------------------------------------------------------- #


def _days(ws: Path) -> list[str]:
    d = Path(ws) / "snapshots"
    return sorted(p.parent.parent.name for p in d.glob("*/verdict/summary.json")
                  if p.parent.parent.name[:1].isdigit()) if d.is_dir() else []


def quiet_streak(ws: Path, pid: str, cluster: scope.Cluster) -> tuple[int, Optional[str], bool]:
    """(stored days in a row, newest first, the pool had no server counted,
    the newest such day, whether servers in its namespace belong to no pool
    on that day: a server-in-no-pool, or servers in no endpoint list, issue
    177 step 3). Days whose server count was not read are skipped, never
    counted as quiet."""
    n, newest, loose = 0, None, False
    pool = cluster.pool(pid)
    for day in reversed(_days(ws)):
        f = poolmod.pool_facts(Path(ws) / "snapshots" / day, cluster)
        if not f.get("servers_ok"):
            continue
        things = f.get("things") or {}
        if f"pool-no-servers:{pid}" not in things:
            break
        if newest is None:
            newest = day
            loose = any(x.get("kind") == "server-in-no-pool" and
                        x.get("namespace") == pool.namespace for x in things.values()) \
                or pool.namespace in (f.get("strays_in") or [])
        n += 1
        if n >= QUIET_DAYS:
            break
    return n, newest, loose


def _quiet(ws: Path, pid: str, cluster: scope.Cluster) -> dict[str, Any]:
    n, newest, loose = quiet_streak(ws, pid, cluster)
    if n == 0:
        return _none(f"pool {pid} has servers again")
    if loose:
        return _ask(f"pool {pid} had no server counted, but servers in its namespace belong to "
                    "no pool: their label may have changed (answer fix with "
                    "`server_label POOL=NAME=VALUE`)")
    if n < QUIET_DAYS:
        return {"do": WAIT, "pool": pid,
                "why": f"pool {pid} had no server counted on {n} stored day(s) in a row, up "
                       f"to {newest}; Ascender retires it by itself after {QUIET_DAYS}"}
    return _edit([{"op": "retire_pool", "pool": pid}],
                 f"pool {pid} had no server counted on {QUIET_DAYS} stored days in a row, up "
                 f"to {newest}: retired (its lines are kept as comments)")


# --------------------------------------------------------------------------- #
# Doing it
# --------------------------------------------------------------------------- #


def _name(ref: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", f"auto-{ref}".lower()).strip("-")[:63].strip("-")


def _apply(ws: Path, d: Mapping[str, Any], *, ref: str, grant: standing_rule.Grant,
           at: Optional[str]) -> str:
    """Make one decided change. Returns what was done; raises when it can't."""
    if d["do"] == "confirm":
        from ascender.changes import rollout
        try:
            res = rollout.confirm_epp(ws, pool_id=d["pool"], epp=d["epp"], since=d["day"],
                                      who=standing_rule.WHO, source=standing_rule.SOURCE,
                                      grant=grant, match=d.get("match"), at=at)
        except rollout.RolloutError as exc:
            raise PickupError(str(exc)) from None
        return (f"{d['epp']} is pool {d['pool']}'s active EPP since {d['day']} in cluster.yaml"
                + (f" ({'; '.join(res['changed'])})" if res["changed"] else
                   " (cluster.yaml already said so)")
                + (f"; {d['day']} marked mixed" if res["marked_mixed"] else ""))
    name = _name(ref)
    try:
        dr = cluster_change.draft(ws, why=d["why"], by=BY, ops=d["ops"], name=name,
                                  from_item=ref if not ref.startswith("quiet-") else None,
                                  ask=False, note_words="picked up by Ascender under your "
                                                        "standing rule")
    except cluster_change.ClusterChangeError as exc:
        if str(exc).startswith("no change"):
            return "nothing to change: cluster.yaml already says so"
        raise PickupError(str(exc)) from None
    res = cluster_change.apply_under_rule(ws, dr["name"], grant=grant,
                                          item=ref if not ref.startswith("quiet-") else None,
                                          at=at)
    return (f"cluster.yaml changed: {'; '.join(x.rstrip('.') for x in dr['explain']['lines'])}. The old file is kept "
            f"as {res['backup']}")


def _record(ws: Path, cluster: scope.Cluster, *, ref: str, d: Mapping[str, Any], result: str,
            grant: standing_rule.Grant, item: Optional[Mapping[str, Any]],
            at: Optional[str]) -> None:
    pid = str(d.get("pool") or (item or {}).get("pool_id") or ledger.CLUSTER)
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        PICKED, who=standing_rule.WHO, source=standing_rule.SOURCE,
        cluster_id=cluster.cluster_id, pool_id=pid, at=at,
        snapshot_id=(item or {}).get("day") or d.get("day"),
        key=[PICKED, ref, d["do"], result],
        detail={"item": (item or {}).get("item_id"), "ref": ref, "do": d["do"],
                "why": d["why"], "ops": d.get("ops"), "epp": d.get("epp"), "result": result,
                "standing_rule": grant.record()})])


def pick_up(ws: Path, *, dry_run: bool = False, at: Optional[str] = None,
            out: Callable[[str], None] = print) -> dict[str, Any]:
    """Every open pool-change and epp-rollout item, and every declared pool
    quiet for 3 days. {"rule", "done": [...], "asked": [...], "problems"}."""
    ws = Path(ws).expanduser().resolve()
    grant = standing_rule.covers(ws, standing_rule.CLUSTER_CHANGE)
    open_items = [it for it in inbox.walk(ws)
                  if it["state"] == "open" and it.get("kind") in KINDS]
    doc: dict[str, Any] = {"rule": grant.text(), "covered": grant.ok, "done": [], "asked": [],
                           "problems": [], "dry_run": dry_run}
    if not grant.ok:
        out(f"cluster pick-up: nothing changed; {grant.why}. {len(open_items)} cluster change "
            "item(s) wait on you.")
        doc["asked"] = [{"item": it["item_id"], "why": grant.why, "why_asks": grant.explain()}
                        for it in open_items]
        return doc
    things = {str(it["item_id"]): thing_of(ws, it) for it in open_items}
    # A new namespace's servers card after its possible-new-pool cards, which
    # add the pool with its InferencePool (item IDs end in a hash, so their
    # own order says nothing).
    open_items.sort(key=lambda it: (things[str(it["item_id"])] or {}).get("kind")
                    == "servers-undeclared-ns")
    settled: dict[str, str] = {}
    for it in open_items:
        cluster = scope.load_cluster(ws / "cluster.yaml")
        iid = str(it["item_id"])
        d = decide(ws, it, things[iid], cluster, settled=settled)
        if d["do"] == ASK:
            doc["asked"].append({"item": iid, "why": d["why"]})
            out(f"waits on you: {iid}: {d['why']}")
            continue
        if dry_run:
            settled[iid] = d["do"]
            doc["done"].append({"item": iid, "do": d["do"], "why": d["why"]})
            out(f"would pick up {iid} ({d['do']}): {d['why']}")
            continue
        try:
            result = (_apply(ws, d, ref=iid, grant=grant, at=at) if d["do"] in (EDIT, "confirm")
                      else f"{d['do']}: {d['why']}")
        except (PickupError, cluster_change.ClusterChangeError, scope.ScopeError) as exc:
            doc["asked"].append({"item": iid, "why": f"the edit could not be made: {exc}"})
            out(f"waits on you: {iid}: the edit could not be made: {exc}")
            continue
        _record(ws, cluster, ref=iid, d=d, result=result, grant=grant, item=it, at=at)
        inbox.mark_handled(ws, iid, by=BY, result=f"picked up by Ascender under your standing "
                                                  f"rule: {result}", answer_digest=None, at=at)
        doc["done"].append({"item": iid, "do": d["do"], "why": d["why"], "result": result})
        out(f"picked up {iid}: {result}")
    _quiet_pools(ws, doc, grant=grant, dry_run=dry_run, at=at, out=out)
    _quiet_routers(ws, doc, grant=grant, dry_run=dry_run, at=at, out=out)
    return doc


def _quiet_pools(ws: Path, doc: dict[str, Any], *, grant: standing_rule.Grant, dry_run: bool,
                 at: Optional[str], out: Callable[[str], None]) -> None:
    """A pool quiet for 3 stored days is retired, also when its item was
    handled as "watching" on an earlier run."""
    cluster = scope.load_cluster(ws / "cluster.yaml")
    for pid in cluster.pool_ids():
        n, newest, loose = quiet_streak(ws, pid, cluster)
        if n < QUIET_DAYS or loose or newest is None:
            continue
        ref = f"quiet-{pid}-{newest}"
        d = dict(_quiet(ws, pid, cluster), pool=pid, day=newest)
        if d["do"] != EDIT:
            continue
        if dry_run:
            doc["done"].append({"ref": ref, "do": d["do"], "why": d["why"]})
            out(f"would retire pool {pid}: {d['why']}")
            continue
        try:
            result = _apply(ws, d, ref=ref, grant=grant, at=at)
        except (PickupError, cluster_change.ClusterChangeError, scope.ScopeError) as exc:
            doc["problems"].append(f"pool {pid}: {exc}")
            out(f"pool {pid}: not retired: {exc}")
            continue
        _record(ws, cluster, ref=ref, d=d, result=result, grant=grant, item=None, at=at)
        doc["done"].append({"ref": ref, "do": d["do"], "why": d["why"], "result": result})
        out(f"retired pool {pid}: {result}")
        cluster = scope.load_cluster(ws / "cluster.yaml")


def _quiet_routers(ws: Path, doc: dict[str, Any], *, grant: standing_rule.Grant,
                   dry_run: bool, at: Optional[str], out: Callable[[str], None]) -> None:
    """A router of an active-active pool quiet for 3 stored days is retired,
    also when its router-left item was handled as "watching" earlier."""
    cluster = scope.load_cluster(ws / "cluster.yaml")
    for pid in cluster.pool_ids():
        if cluster.epp_mode(pid) != "active-active":
            continue
        for e in list(cluster.active_epps(pid)):
            n, newest, _ = router_quiet(ws, pid, e.name)
            if n < QUIET_DAYS or newest is None:
                continue
            ref = f"quiet-router-{pid}-{e.name}-{newest}"
            d = dict(_left(ws, {"pool_id": pid, "epp": e.name}, cluster), pool=pid, day=newest)
            if d["do"] != EDIT:
                continue
            if dry_run:
                doc["done"].append({"ref": ref, "do": d["do"], "why": d["why"]})
                out(f"would retire router {e.name} of pool {pid}: {d['why']}")
                continue
            try:
                result = _apply(ws, d, ref=ref, grant=grant, at=at)
            except (PickupError, cluster_change.ClusterChangeError, scope.ScopeError) as exc:
                doc["problems"].append(f"pool {pid} router {e.name}: {exc}")
                out(f"pool {pid}: router {e.name} not retired: {exc}")
                continue
            _record(ws, cluster, ref=ref, d=d, result=result, grant=grant, item=None, at=at)
            doc["done"].append({"ref": ref, "do": d["do"], "why": d["why"], "result": result})
            out(f"retired router {e.name} of pool {pid}: {result}")
            cluster = scope.load_cluster(ws / "cluster.yaml")


def picked_up(ws: Path, *, since: Optional[str] = None) -> list[dict[str, Any]]:
    """The changes Ascender picked up, newest first (for the page)."""
    rows = [e for e in ledger.read(ledger.workspace_events(Path(ws))) if e.get("kind") == PICKED
            and (since is None or str(e.get("at")) >= since)]
    return sorted(rows, key=lambda e: str(e.get("at")), reverse=True)


# --------------------------------------------------------------------------- #
# The command (`ascender cluster pick-up`; cluster_change.add_parser adds it)
# --------------------------------------------------------------------------- #


def run_cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    import os
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        doc = pick_up(ws, dry_run=bool(getattr(args, "dry_run", False)),
                      out=(lambda _l: None) if getattr(args, "json", False) else out)
    except (OSError, ValueError, scope.ScopeError, inbox.InboxError) as exc:
        out(f"STOPPED: {exc}")
        return 1
    if getattr(args, "json", False):
        out(json.dumps(doc, indent=1, sort_keys=True))
    else:
        out(f"cluster pick-up: {len(doc['done'])} picked up, {len(doc['asked'])} wait on you"
            + (" (dry run: nothing written)" if doc["dry_run"] else ""))
    return 0
