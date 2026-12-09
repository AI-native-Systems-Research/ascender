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
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import yaml

from ascender import inbox, ledger
from ascender.rules import discover, onboard
from detectors.core import facts, files, scope

KIND = "early-refit"
BY = "ascender rules early-refit"
WEEK = 7
CHOICES = [
    {"choice": "refit", "means": "put the new fit in use (rules you changed are kept)"},
    {"choice": "keep", "means": "keep the current fit"},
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


def check(ws: Path, *, pool: Optional[str] = None, dry_run: bool = False,
          at: Optional[str] = None, out: Callable[[str], None] = print) -> dict[str, Any]:
    """{"asked": [...], "nothing": [...]}."""
    ws = Path(ws).expanduser().resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    fits = _current(ws)
    doc: dict[str, Any] = {"asked": [], "nothing": [], "dry_run": dry_run}
    for pid in ([pool] if pool else cluster.pool_ids()):
        fitted_on = str((fits.get(pid) or {}).get("fitted_on") or "")
        if not fitted_on:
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
