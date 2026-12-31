"""One card per rule the daily run left out because its rule file fails
the lint (issue #414).

At run time a rule whose own file fails a lint check (L1 to L4) asks
nothing, and the pool's other rules still run (detectors/rule_pack,
STOP_RULE_LINT). Its verdict says so, per pool and day. Every pool loads
the same library and approved rules, so one broken rule shows on every
pool, every day. The owner hears about it once per rule: one `rule-lint`
card that names the rule, the check and the error, and the pools it left
out.

The tick (ascender/tick.py) calls `cards` for each day it reads:

- a rule left out that day with no open card gets one (that day's);
- an open card stays as it is while the rule is still left out, so it is
  never asked again per pool or per day;
- an open card from an earlier day closes by itself once a pool ran the
  rule that day (it lints clean now), once the rule is parked
  (enabled: false, so it asks nothing; it may still fail the lint), or
  once no pool has the rule any more (it was taken out of the rule pack).

Nothing is asked: there is nothing to decide. The owner fixes the rule
file (an approved rule is in the workspace's rules) or tells whoever
keeps the rule pack. Reads the day's verdicts and the inbox; writes only
inbox items and inbox/handled.json.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import inbox, ledger
from ascender import signals as sigmod
from detectors.core import scope

KIND = "rule-lint"
BY = "ascender tick"
#: skipped_reason of a verdict stopped by the lint at run time
#: (detectors/rule_pack/run_rules.py STOP_RULE_LINT; a test holds them equal).
STOP = "rule_lint"
#: skipped_reason of a parked rule (enabled: false). The rule pack checks
#: this before the lint stop, so a parked rule that still fails the lint
#: says "disabled": it did not run and it does not lint clean.
PARKED = "disabled"
#: Not a question: its one choice says nothing needs choosing.
CHOICES = [{"choice": "wait",
            "means": "Nothing to choose: this card closes by itself once the rule lints clean"}]


def _day_rules(ws: Path, snap_id: str, pools: Any
               ) -> tuple[dict[str, dict[str, Any]], set[str], set[str], bool]:
    """(left out, ran, parked, read): per rule left out by the lint, its
    pools and the reasons its verdicts give; the rules some pool ran; the
    rules parked (enabled: false); and whether any pool's rule pack
    verdicts were read at all."""
    left: dict[str, dict[str, Any]] = {}
    ran: set[str] = set()
    parked: set[str] = set()
    read = False
    for pid in sorted(pools):
        path = sigmod.verdict_inputs(ws, snap_id, pid)["rule_pack"]
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, Mapping):
            continue
        read = True
        for v in doc.get("verdicts") or []:
            if not isinstance(v, Mapping) or not v.get("id"):
                continue
            rid = str(v["id"])
            if v.get("skipped_reason") == STOP:
                row = left.setdefault(rid, {"pools": [], "why": [],
                                            "title": v.get("title") or rid})
                row["pools"].append(pid)
                why = str(v.get("explain") or "").strip()
                if why and why not in row["why"]:
                    row["why"].append(why)
            elif v.get("skipped_reason") == PARKED:
                parked.add(rid)
            else:
                ran.add(rid)
    return left, ran, parked, read


def _body(rule: str, row: Mapping[str, Any], snap_id: str) -> str:
    pools = ", ".join(row["pools"])
    lines = [f"The daily run of {snap_id} left out rule `{rule}` ({row['title']}) on "
             f"{len(row['pools'])} pool(s): {pools}. Its rule file fails the lint, so it "
             "asked nothing there. The pools' other rules still ran.", "",
             "What the run said:", ""]
    lines += [f"- {w}" for w in row["why"]] or ["- (no reason recorded)"]
    lines += ["", "This card is the only one for this rule: it is not asked again per pool "
              "or per day. It closes by itself on the first day a pool runs the rule "
              "again. To see the error now: `run_rules.py lint`. An approved rule is "
              "fixed in the workspace's rules; a library rule, by whoever keeps the "
              "rule pack."]
    return "\n".join(lines)


def cards(ws: Path, snap_id: str, *, cluster: scope.Cluster, pools: Any,
          at: Optional[str] = None) -> dict[str, list[str]]:
    """{"written": item IDs, "closed": item IDs} for this day (module doc)."""
    ws = Path(ws)
    left, ran, parked, read = _day_rules(ws, snap_id, pools)
    open_by_rule: dict[str, dict[str, Any]] = {}
    for it in inbox.walk(ws):
        if it.get("kind") == KIND and it["state"] != "handled" and it.get("rule"):
            open_by_rule.setdefault(str(it["rule"]), it)
    out: dict[str, list[str]] = {"written": [], "closed": []}
    for rule, it in sorted(open_by_rule.items()):
        if rule in left or not read or str(it.get("day") or "") >= snap_id:
            continue
        if rule in ran:
            why = f"closed by itself: rule {rule} ran on {snap_id}, so it lints clean now"
        elif rule in parked:
            why = (f"closed by itself: rule {rule} is parked (enabled: false) on {snap_id}, "
                   "so it asks nothing. Its file may still fail the lint: "
                   "`run_rules.py lint` shows it")
        else:
            why = (f"closed by itself: no pool has rule {rule} on {snap_id}; it is no "
                   "longer in the rule pack")
        inbox.mark_handled(ws, str(it["item_id"]), by=BY, answer_digest=None, at=at,
                           result=why)
        out["closed"].append(str(it["item_id"]))
    for rule, row in sorted(left.items()):
        if rule in open_by_rule:
            continue
        path, written = inbox.write_item(
            ws, day=snap_id, kind=KIND, key=[rule],
            title=f"Rule {rule} was left out: its rule file fails the lint",
            body=_body(rule, row, snap_id), choices=CHOICES,
            cluster_id=cluster.cluster_id, pool_id=ledger.CLUSTER,
            header={"rule": rule, "pools": list(row["pools"])},
            created_by=BY, at=at)
        if written:
            out["written"].append(path.stem)
    return out
