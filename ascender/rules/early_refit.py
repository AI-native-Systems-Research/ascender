"""Offer a refit for a pool whose fit came from little data.

    ascender rules early-refit [--pool P] [--dry-run] [--json]

A pool can be fitted from today's data so far (`ascender rules onboard
--so-far`; owner, 2026-12-09) or from its first few stored days. A fit from
a few hours can call a metric stuck at zero only because no traffic reached
it yet. So, run in the moving-on run, this drafts the fit again from the
stored days and asks the owner, twice at most:

    first-day   the fit came from a so-far capture (`fitted_on` <day>-so-far),
                and a full day of the pool is now stored;
    week        the fit came from under 7 stored days, and 7 are now stored.

Each is asked once per fit (kept in rules/drafts/early-refit-<pool>.json).
The question is one `early-refit` inbox item: `refit` puts the new draft
into rules/fitted.yaml, keeping every rule the owner changed
(ascender.rules.adopt, as for any refit); `keep` leaves the fit as it is.
A new draft that fits the same is not asked. Never approved by Ascender:
a refit can turn rules on or off.

A pool that joined after setup (an applied `add_pool` edit of
cluster.yaml, issue #423) has no fit yet. Once a full day of it is stored,
the same run drafts its fit (ascender.rules.onboard) and its cost model
(ascender.rules.costdraft), beside each other in
rules/drafts/onboard-<pool>-<day>/, and writes one `pool-onboarding` inbox
item that says what is left for the owner. It is asked once per pool (the
"onboarding" key in the same state file). `adopt` puts the drafted fit in
use as `refit` does; `later` leaves it. Nothing in use is written: not
rules/fitted.yaml, baselines/, cost-models/ or objective.yaml. When every
pool joined later, none is offered: that is a first setup (as
`ascender bootstrap status` counts it).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import yaml

from ascender import inbox, ledger, pool_state
from ascender.rules import costdraft, discover, onboard
from detectors.core import facts, files, scope

KIND = "early-refit"
BY = "ascender rules early-refit"
WEEK = 7
CHOICES = [
    {"choice": "refit", "means": "put the new fit in use (rules you changed are kept)"},
    {"choice": "keep", "means": "keep the current fit"},
]
#: A pool that joined after setup, once a full day of it is stored.
ONBOARD_KIND = "pool-onboarding"
ONBOARD_KEY = "onboarding"
ONBOARD_CHOICES = [
    {"choice": "adopt", "means": "put the drafted checks in use for the pool"},
    {"choice": "later", "means": "leave the pool's checks off for now"},
]


def _state_path(ws: Path, pool: str) -> Path:
    return Path(ws) / onboard.DRAFTS / f"early-refit-{pool}.json"


def _asked(ws: Path, pool: str) -> dict[str, Any]:
    p = _state_path(ws, pool)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        return {}


def _fit_days(ws: Path, pool: str, fitted_on: str) -> Optional[int]:
    """How many stored days the current fit's onboarding draft read."""
    p = onboard.draft_folder(ws, pool, fitted_on) / "onboard.json"
    try:
        return len(json.loads(p.read_text(encoding="utf-8")).get("days") or [])
    except (OSError, ValueError):
        return None


def stage(ws: Path, pool: str, fitted_on: str, stored: int) -> Optional[str]:
    """first-day, week, or None (nothing to offer)."""
    if fitted_on.endswith(onboard.SO_FAR_TAG):
        return "first-day" if stored >= 1 else None
    n = _fit_days(ws, pool, fitted_on)
    if n is not None and n < WEEK <= stored:
        return "week"
    return None


def _current(ws: Path) -> dict[str, Any]:
    p = facts.fitted_path(ws)
    if not p.is_file():
        return {}
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("pools") or {}


def _joined_later(ws: Path, cluster: scope.Cluster) -> set[str]:
    """The pools an applied `add_pool` edit of cluster.yaml added; none
    when every pool did (then it is a first setup)."""
    from ascender.bootstrap import status
    added = status._applied_ops(ws, "add_pool") & set(cluster.pool_ids())
    return set() if added == set(cluster.pool_ids()) else added


def _left_lines(ws: Path, pid: str, folder: str, cost: dict[str, Any]) -> list[str]:
    """What the pool still needs, each with how to give it."""
    from ascender.bootstrap import status
    missing = pool_state.pool_state(ws, pid).missing
    out = []
    if "rule fitting" in missing:
        out.append(f"- Its checks: the draft is {folder}/fitted.yaml (report.md says why each "
                   "rule is on, off or blind). Answer `adopt` to put it in use, or run "
                   f"`ascender rules adopt --pool {pid} --draft {folder}`.")
    if "cost model" in missing:
        if cost.get("path"):
            out.append(f"- Its cost model: the draft is {cost['path']}. Give the values it "
                       "marks for you (the GPU price and the rest) with `ascender bootstrap "
                       f"cost --pool {pid} --set KEY=VALUE`, which shows the file before "
                       "anything is written.")
        else:
            out.append(f"- Its cost model: not drafted ({cost.get('why')}). Run `ascender "
                       f"rules cost-draft --pool {pid}` once that is fixed.")
    if "baselines" in missing:
        out.append("- Its baselines: `ascender bootstrap baselines` writes its first "
                   "\"none yet\" file on your yes.")
    goals = status._goal_pools(ws)
    if goals is not None and pid not in goals:
        out.append(f"- Its goals: objective.yaml gives none for pool {pid} yet.")
    return out


def _offer_onboarding(ws: Path, cluster: scope.Cluster, pid: str, doc: dict[str, Any], *,
                      dry_run: bool, at: Optional[str], out: Callable[[str], None]) -> None:
    """Draft a pool that joined later, and ask once (see the module text)."""
    stored = discover.pool_days(ws, cluster.pool(pid).namespace)
    if not stored:
        doc["nothing"].append({"pool": pid, "why": "joined after setup; no full day of it "
                                                   "is stored yet"})
        return
    asked = _asked(ws, pid)
    if ONBOARD_KEY in asked:
        doc["nothing"].append({"pool": pid, "why": "asked before"})
        return
    if dry_run:
        doc["asked"].append({"pool": pid, "stage": ONBOARD_KEY, "would": True})
        out(f"would draft pool {pid}'s checks and cost model, and ask")
        return
    try:
        res = onboard.onboard(ws, pid, cluster=cluster)
    except onboard.OnboardError as exc:
        doc["nothing"].append({"pool": pid, "why": str(exc)})
        return
    folder = res.folder.relative_to(ws).as_posix()
    cost: dict[str, Any] = {}
    try:
        facts.cost_model_path(ws, pid)
    except facts.FactsError:
        try:
            made = costdraft.draft(ws, pid, day=res.day, cluster=cluster)
            cost["path"] = Path(made["path"]).resolve().relative_to(ws).as_posix()
        except (costdraft.CostDraftError, OSError, ValueError) as exc:
            cost["why"] = str(exc)
    day = (at or ledger.now_text())[:10]
    key = [pid, ONBOARD_KEY]
    iid = inbox.item_id(day, ONBOARD_KIND, key)
    body = "\n".join([
        f"Pool {pid} joined after setup: an applied edit of cluster.yaml added it. "
        f"{len(stored)} full day(s) of it are stored, so Ascender drafted what it needs. "
        "Nothing is in use yet: no daily check runs for the pool, and the other pools' "
        "checks are the same as before.", "",
        "What is left for you:", "",
        *_left_lines(ws, pid, folder, cost), "",
        "`later` leaves the pool as it is; the commands above still work then."])
    inbox.write_item(ws, day=day, kind=ONBOARD_KIND, key=key,
                     title=f"Set up pool {pid}, which joined after setup?", body=body,
                     choices=ONBOARD_CHOICES, cluster_id=cluster.cluster_id, pool_id=pid,
                     refs=[f"{folder}/report.md"], created_by=BY, at=at)
    asked[ONBOARD_KEY] = {"item": iid, "draft": folder, **cost}
    files.atomic_write_text(_state_path(ws, pid), json.dumps(asked, indent=1) + "\n")
    doc["asked"].append({"pool": pid, "stage": ONBOARD_KEY, "item": iid, "draft": folder,
                         **cost})
    out(f"waits on you: {iid}: set up pool {pid}, which joined after setup?")


def check(ws: Path, *, pool: Optional[str] = None, dry_run: bool = False,
          at: Optional[str] = None, out: Callable[[str], None] = print) -> dict[str, Any]:
    """{"asked": [...], "nothing": [...]}."""
    ws = Path(ws).expanduser().resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    fits = _current(ws)
    doc: dict[str, Any] = {"asked": [], "nothing": [], "dry_run": dry_run}
    later: Optional[set[str]] = None
    for pid in ([pool] if pool else cluster.pool_ids()):
        fitted_on = str((fits.get(pid) or {}).get("fitted_on") or "")
        if not fitted_on:
            if later is None:
                later = _joined_later(ws, cluster)
            if pid in later:
                _offer_onboarding(ws, cluster, pid, doc, dry_run=dry_run, at=at, out=out)
            else:
                doc["nothing"].append({"pool": pid, "why": "no fit yet"})
            continue
        stored = len(discover.pool_days(ws, cluster.pool(pid).namespace))
        st = stage(ws, pid, fitted_on, stored)
        key = f"{fitted_on}:{st}"
        asked = _asked(ws, pid)
        if st is None or key in asked:
            doc["nothing"].append({"pool": pid, "why": "asked before" if st else
                                   "the fit is not early, or no newer days are stored"})
            continue
        if dry_run:
            doc["asked"].append({"pool": pid, "stage": st, "would": True})
            out(f"would offer pool {pid} a refit ({st})")
            continue
        try:
            res = onboard.onboard(ws, pid)
        except onboard.OnboardError as exc:
            doc["nothing"].append({"pool": pid, "why": str(exc)})
            continue
        folder = res.folder.relative_to(ws).as_posix()
        if not res.diff:
            asked[key] = {"item": None, "why": "the new draft fits the same", "draft": folder}
            files.atomic_write_text(_state_path(ws, pid), json.dumps(asked, indent=1) + "\n")
            doc["nothing"].append({"pool": pid, "why": "the new draft fits the same"})
            continue
        day = (at or ledger.now_text())[:10]
        iid = inbox.item_id(day, KIND, [pid, key])
        what = ("today's data so far" if st == "first-day"
                else f"{_fit_days(ws, pid, fitted_on)} stored day(s)")
        body = "\n".join([
            f"Pool {pid}'s rules were fitted from {what}. Now {stored} full day(s) are "
            "stored, and a fit drafted from them differs on these rules:", "",
            *[f"- {rid}: {d}" for rid, d in sorted(res.diff.items())], "",
            f"The draft: {folder} (report.md says why each rule is on, off or blind).",
            "Refit puts it in use, keeping every rule you changed. Keep leaves the fit "
            "as it is."])
        inbox.write_item(ws, day=day, kind=KIND, key=[pid, key],
                         title=f"Re-fit pool {pid}'s rules from full days?", body=body,
                         choices=CHOICES, cluster_id=cluster.cluster_id, pool_id=pid,
                         refs=[f"{folder}/report.md"], created_by=BY, at=at)
        asked[key] = {"item": iid, "draft": folder}
        files.atomic_write_text(_state_path(ws, pid), json.dumps(asked, indent=1) + "\n")
        doc["asked"].append({"pool": pid, "stage": st, "item": iid, "draft": folder})
        out(f"waits on you: {iid}: refit pool {pid} from {stored} full day(s)?")
    if not doc["asked"]:
        out("early refit: nothing to offer")
    return doc


def draft_of(ws: Path, item: Mapping[str, Any]) -> Optional[str]:
    pool = str(item.get("pool_id") or "")
    for entry in _asked(ws, pool).values():
        if entry.get("item") == item.get("item_id"):
            return entry.get("draft")
    return None


def run_cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    ws = Path(args.workspace).expanduser().resolve()
    try:
        doc = check(ws, pool=args.pool, dry_run=args.dry_run, out=out)
    except (scope.ScopeError, inbox.InboxError, OSError) as exc:
        out(f"STOPPED: {exc}")
        return 2
    if args.json:
        out(json.dumps(doc, indent=1, sort_keys=True, default=str))
    return 0
