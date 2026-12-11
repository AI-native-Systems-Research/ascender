"""Baselines learned from stored snapshots. A draft only.

    ascender rules baselines --pool P [--upto D] [--days N] [--from-replay FILE]

What is normal for a pool, per rule: the median of the rule's daily value
over the stored days. The values come from each day's verdict of record
(snapshots/<day>/verdict/<pool>/rule_pack/verdicts.json), or, for a new or
changed rule that has no verdict of record, from a replay's output
(`--from-replay`, replay.json or replay-local.json). A rule with a value per
label (share by label) gets a median per label. A day where the rule had no
number (absent, not recorded, stopped, error) gives no value; it is never 0.

Each entry says how many days it is the median of (`baseline_days`). A
baseline from fewer than 7 days is early: it is used at once, its drift is
judged like any other and can open a finding, and the finding says the
baseline is early (owner, 2026-12-09: "it's OK if they are not totally
accurate because they can evolve as we learn"). It keeps being redrafted
as days come in until it has a week (`ascender rules baselines refresh`).

Output, each by temp + rename, the same inputs giving the same bytes:

    baselines/<pool>/drafts/rule-pack.yaml   draft baselines (baselines/1)
    baselines/<pool>/drafts/learned.json     every day's value, and how each baseline moved

Nothing is written to baselines/<pool>/rule-pack.yaml or rules/watch-only.yaml:
the owner approves a draft by copying it in. (The drafts sit one folder down
on purpose: the detectors read baselines/<pool>/*.yaml as the pool's facts.)
"""
from __future__ import annotations

import json
import math
import statistics
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender.rules import discover
from detectors.core import facts, files

WEEK = 7
NO_NUMBER = ("absent", "not_recorded", "stopped", "skipped", "error", "not_fitted")
SCHEMA = "baselines-learned/1"


class BaselineError(RuntimeError):
    pass


def _round(x: float) -> float:
    """Four significant figures, so a draft does not pretend to more."""
    if x == 0 or not math.isfinite(x):
        return x
    digits = 3 - int(math.floor(math.log10(abs(x))))
    out = round(x, max(digits, 0))
    return int(out) if float(out).is_integer() and abs(out) >= 1 else out


def values_of(v: Mapping[str, Any]) -> tuple[Optional[float], dict[str, float]]:
    """(value, {label: value}) of one verdict; (None, {}) when it has no number."""
    if v.get("verdict") in NO_NUMBER or v.get("error"):
        return None, {}
    by = {str(s.get("label")): float(s["value"]) for s in v.get("sub_verdicts") or []
          if isinstance(s.get("value"), (int, float))}
    val = v.get("value")
    return (float(val) if isinstance(val, (int, float)) else None), by


def from_verdicts(workspace: Path, pool_id: str, days: Sequence[str]
                  ) -> dict[str, dict[str, Any]]:
    """rule -> {day: {"value", "by_label"}} from the verdicts of record."""
    out: dict[str, dict[str, Any]] = {}
    for day in days:
        p = Path(workspace) / "snapshots" / day / "verdict" / pool_id / "rule_pack" / "verdicts.json"
        if not p.is_file():
            continue
        for v in json.loads(p.read_text(encoding="utf-8")).get("verdicts") or []:
            val, by = values_of(v)
            out.setdefault(v["id"], {})[day] = {"value": val, "by_label": by,
                                                "verdict": v.get("verdict"),
                                                "unit": v.get("unit")}
    return out


def scale_counts(values: dict[str, dict[str, Any]], hours: float) -> list[str]:
    """A count adds up over the hours read, so a value from H hours is scaled
    to a 24-hour figure (x 24/H). Ratios, percents and factors are not.
    Returns the rules scaled."""
    if not hours or hours >= 24:
        return []
    k = 24.0 / hours
    scaled = []
    for rid, per in values.items():
        for row in per.values():
            if row.get("unit") != "count":
                continue
            if row["value"] is not None:
                row["value"] = row["value"] * k
            row["by_label"] = {lab: x * k for lab, x in row["by_label"].items()}
            if rid not in scaled:
                scaled.append(rid)
    return sorted(scaled)


def from_replay(path: Path) -> dict[str, dict[str, Any]]:
    """rule -> {day: ...} from a replay's output (its replayed rules only)."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for d in doc.get("by_day") or []:
        for rid, r in (d.get("rules") or {}).items():
            row = r.get("replay") or {}
            if row.get("reply") or row.get("verdict") in NO_NUMBER or row.get("verdict") is None:
                val, by = None, {}
            else:
                val = row.get("value") if isinstance(row.get("value"), (int, float)) else None
                by = {k: float(x) for k, x in (row.get("by_label") or {}).items()
                      if isinstance(x, (int, float))}
            out.setdefault(rid, {})[d["day"]] = {"value": val, "by_label": by,
                                                 "verdict": row.get("verdict"),
                                                 "partial_7d": d.get("partial_7d")}
    return out


def learn_rule(per_day: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    days = sorted(per_day)
    vals = [(d, per_day[d]["value"]) for d in days if per_day[d]["value"] is not None]
    labels = sorted({k for d in days for k in per_day[d]["by_label"]})
    by_label = {}
    for k in labels:
        xs = [per_day[d]["by_label"][k] for d in days if k in per_day[d]["by_label"]]
        by_label[k] = {"days": len(xs), "median": _round(statistics.median(xs)),
                       "min": _round(min(xs)), "max": _round(max(xs))}
    out: dict[str, Any] = {"days_read": len(days), "days_with_value": len(vals)}
    if vals:
        xs = [x for _, x in vals]
        out.update(median=_round(statistics.median(xs)), min=_round(min(xs)),
                   max=_round(max(xs)), last_day=vals[-1][0])
    if by_label:
        out["by_label"] = by_label
        out["days_with_value"] = max(out["days_with_value"],
                                     max(b["days"] for b in by_label.values()))
        out.setdefault("last_day", days[-1])
    out["week"] = out["days_with_value"] >= WEEK
    return out


def learn(workspace: Path, pool_id: str, *, upto: Optional[str] = None,
          window: Optional[int] = None, replay_file: Optional[Path] = None,
          so_far: bool = False) -> dict[str, Any]:
    """Learn baselines and write the drafts. Returns what was learned.

    `so_far`: from the rules' verdict on the newest "so far" capture
    (`ascender record so-far`; owner, 2026-12-09) instead of the stored days.
    Each entry then says `baseline_hours` when the capture held under 24
    hours, and a count rule's value is scaled to 24 hours (`scale_counts`).
    The draft is written to the workspace's baselines/<pool>/drafts/ as usual."""
    real = Path(workspace).resolve()
    capture = None
    if so_far:
        from ascender.recorder import so_far as sf
        try:
            workspace, capture = sf.need(workspace)
        except sf.SoFarError as exc:
            raise BaselineError(str(exc)) from None
    ws = Path(workspace).resolve()
    days = discover.stored_days(ws, upto=upto, need="verdict")
    if capture:
        days = [d for d in days if d == capture["day"]]
    if window:
        days = days[-window:]
    values = from_verdicts(ws, pool_id, days)
    if replay_file is not None:
        values.update(from_replay(replay_file))
    hours = ((capture.get("hours") or {}).get(pool_id) if capture else None)
    scaled = scale_counts(values, hours) if hours else []
    if not values and capture:
        raise BaselineError(
            f"the rules have not run on the so-far capture for pool {pool_id} "
            f"({capture.get('verdict') or 'no verdict'}). Fit the pool first (its fit, "
            "baselines file and cost model), then capture again with `ascender record so-far`")
    if not values:
        raise BaselineError(f"no stored verdicts or replayed values for pool {pool_id}")
    try:
        current = facts.load_baselines(ws, pool_id)
    except facts.FactsError:
        current = None
    learned: dict[str, Any] = {}
    draft_rules: dict[str, Any] = {}
    for rid in sorted(values):
        r = learn_rule(values[rid])
        cur = current.rule(rid) if current else None
        r["current"] = cur.rule_fields() if cur else None
        if "median" in r and cur is not None and cur.baseline not in (None, 0):
            r["change_pct"] = round((r["median"] - float(cur.baseline)) / abs(float(cur.baseline))
                                    * 100, 1)
        r["values"] = {d: values[rid][d]["value"] for d in sorted(values[rid])}
        learned[rid] = r
        if r["days_with_value"] == 0:
            continue
        entry: dict[str, Any] = {}
        if "median" in r:
            entry["baseline"] = r["median"]
        if r.get("by_label"):
            entry["baseline_by_label"] = {k: b["median"] for k, b in r["by_label"].items()}
        entry["baseline_date"] = r["last_day"]
        entry["baseline_days"] = r["days_with_value"]
        if hours is not None and hours < 24:
            entry["baseline_hours"] = hours
        draft_rules[rid] = entry
    draft = {"schema": facts.BASELINES_SCHEMA, "pool": pool_id, "rules": draft_rules}
    facts.baselines_from_dict(draft, pool_id, "draft")       # loads like the real one
    # A so-far draft goes straight to the workspace's baselines/<pool>/drafts/,
    # never through the scratch workspace's baselines/ link, so the paths
    # given are the paths written (issue #4).
    folder = (real if capture else ws) / facts.BASELINES_DIR / pool_id / "drafts"
    src = (f"the verdicts of record {days[0]}..{days[-1]}" if days else "no verdict of record")
    if capture:
        src = (f"today's data so far ({hours:g} hours up to {capture['moment']}; counts "
               "scaled to 24 hours)" if hours is not None and hours < 24
               else f"the last 24 hours up to {capture['moment']}")
    if replay_file is not None:
        src += f", and the replay {Path(replay_file).name}"
    files.atomic_write_text(folder / "rule-pack.yaml",
                            f"# DRAFT baselines for pool {pool_id}: the median of each rule's "
                            f"daily value, from {src}.\n# Not in use. To approve: `ascender "
                            f"rules baselines-adopt --pool {pool_id}`.\n"
                            + yaml.safe_dump(draft, sort_keys=False))
    doc = {"schema": SCHEMA, "pool_id": pool_id, "days": days,
           "replay": str(replay_file) if replay_file else None, "week": WEEK,
           "so_far": ({"moment": capture["moment"], "hours": hours, "scaled": scaled}
                      if capture else None),
           "rules": learned,
           "early": sorted(rid for rid, r in learned.items()
                           if r["days_with_value"] and not r["week"])}
    files.atomic_write_text(folder / "learned.json",
                            json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")
    doc["paths"] = {"baselines": str(folder / "rule-pack.yaml"),
                    "learned": str(folder / "learned.json")}
    return doc


def lines(doc: Mapping[str, Any]) -> list[str]:
    sf = doc.get("so_far")
    out = [(f"Baselines for pool {doc['pool_id']} from today's data so far"
            + (f" ({sf['hours']:g} hours)" if sf.get("hours") is not None else "")
            + (f"; counts scaled to 24 hours: {', '.join(sf['scaled'])}" if sf.get("scaled")
               else "") + ":") if sf else
           (f"Baselines for pool {doc['pool_id']} from {len(doc['days'])} stored day(s)"
            + (f" and {Path(doc['replay']).name}" if doc.get("replay") else "") + ":")]
    for rid, r in doc["rules"].items():
        if r["days_with_value"] == 0:
            out.append(f"  {rid}: no value on any day read (no baseline; never 0)")
            continue
        cur = (r.get("current") or {}).get("baseline")
        med = r.get("median")
        txt = (f"median {med} (range {r['min']}..{r['max']})" if med is not None
               else "per label: " + ", ".join(f"{k} {b['median']}"
                                              for k, b in r["by_label"].items()))
        out.append(f"  {rid}: {txt}, {r['days_with_value']} day(s)"
                   + (f"; current {cur}" if cur is not None else "")
                   + (f" ({r['change_pct']:+}%)" if "change_pct" in r else "")
                   + ("" if r["week"] else f"; early (under {WEEK} days), redrafted "
                                            "as days come in"))
    return out
