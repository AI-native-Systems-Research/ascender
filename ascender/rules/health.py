"""Rule health: rules that always fire, never fire, or keep leading to
"nothing to do". Offline; reads only what the workspace holds.

    ascender rules health --pool P [--upto D] [--days N]

From each stored day's verdict of record (the rule pack's verdicts.json):

    always fires   warn or crit on every day read
    never fires    ok on every day read
    never judged   no number on any day read (absent, not recorded, stopped)

A standing check (a rule that exists to say a metric is missing or dead,
library when_absent/when_zero "report") that always fires is shown as "as
designed", not as a problem. A flag needs at least 7 days read; with fewer
it says so instead.

From the cases (cases/<id>/case.json): each case closed as "nothing to do"
whose signals come from a rule, and the repeats seen after that close. Two
such closes, or one close and a repeat, flag the rule as "keeps leading to
nothing to do". A case closes so in one of two ways, and both count: its
verdict is nothing-to-do (the case stage `verdict`, which closes it), or
the owner closes it (`ascender case close --as nothing-to-do`). Each close
says which.

A flag is advice. What to do about the rule is the owner's choice: a new
or changed cluster rule goes through a draft and its replay (`ascender
rules propose`). A review of a rule's levels waits on the "optimal" step,
which is not built (decision Q13): learned baselines are typical, not
targets.

Output: rules/drafts/health-<pool>.json (temp + rename; the same inputs give
the same bytes). It changes no rule and no fit; a flag is advice for the owner.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender.rules import discover, library as lib_mod
from detectors.core import files

SCHEMA = "rule-health/1"
FIRES = ("warn", "crit")
QUIET = ("ok", "info")
MIN_DAYS = 7
NOTHING = "nothing-to-do"
NOT_YET = ("A level review waits on the \"optimal\" step, which is not built (Q13): "
           "learned baselines are typical, not targets.")


def verdict_history(workspace: Path, pool_id: str, days: list[str]
                    ) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for day in days:
        p = Path(workspace) / "snapshots" / day / "verdict" / pool_id / "rule_pack" / "verdicts.json"
        if not p.is_file():
            continue
        for v in json.loads(p.read_text(encoding="utf-8")).get("verdicts") or []:
            out.setdefault(v["id"], {})[day] = str(v.get("verdict"))
    return out


def _closed_by(workspace: Path, case: Mapping[str, Any]) -> str:
    """"verdict" when the case's verdict.json says nothing-to-do, else "owner"."""
    from ascender.cases import stages, store
    p = store.case_dir(workspace, case["case_id"]) / stages.VERDICT_FILE
    try:
        level = json.loads(p.read_text(encoding="utf-8")).get("level") if p.is_file() else None
    except (OSError, ValueError):
        level = None
    return "verdict" if level == NOTHING else "owner"


def nothing_to_do(workspace: Path, pool_id: str) -> dict[str, dict[str, Any]]:
    """rule -> {"closes": [case IDs], "repeats": n, "by": {case ID: "verdict"
    or "owner"}} from the cases."""
    from ascender.cases import store
    out: dict[str, dict[str, Any]] = {}
    for case in store.LocalWorkQueue(workspace).closed_cases(pool_id):
        if (case.get("closed") or {}).get("as") != NOTHING:
            continue
        fp_rule = {s["fingerprint"]: s["key"]["rule"] for s in case.get("signals") or []
                   if ((s.get("key") or {}).get("source") or s.get("source")) == "rule_pack"
                   and (s.get("key") or {}).get("rule")}
        for rid in sorted(set(fp_rule.values())):
            row = out.setdefault(rid, {"closes": [], "repeats": 0, "by": {}})
            row["closes"].append(case["case_id"])
            row["by"][case["case_id"]] = _closed_by(workspace, case)
            row["repeats"] += sum(1 for r in case.get("repeats") or []
                                  if any(fp_rule.get(f) == rid for f in r.get("fingerprints") or []))
    return out


def current_levels(workspace: Path, pool_id: str) -> dict[str, dict[str, Any]]:
    """rule -> its alert levels in the pool's current fit ({} when none)."""
    from detectors.core import facts
    try:
        fit = facts.load_fitting(workspace, pool_id)
    except facts.FactsError:
        return {}
    return {rid: dict(f.levels) for rid, f in fit.rules.items()}


def out_of_reach(levels: Mapping[str, Any], learned: Mapping[str, Any]) -> Optional[str]:
    """Why the rule's warn level is far outside the learned daily range, or None."""
    lo, hi = learned.get("min"), learned.get("max")
    if lo is None or hi is None:
        return None
    above, below = levels.get("warn_above"), levels.get("warn_below")
    if isinstance(above, (int, float)) and not isinstance(above, bool) and hi > 0 \
            and above > 2 * hi:
        return f"warn above {above:g}, but the highest day was {hi:g}"
    if isinstance(below, (int, float)) and not isinstance(below, bool) and lo > 0 \
            and below < 0.5 * lo:
        return f"warn below {below:g}, but the lowest day was {lo:g}"
    return None


def check(workspace: Path, pool_id: str, *, upto: Optional[str] = None,
          window: Optional[int] = None, library: Optional[lib_mod.Library] = None
          ) -> dict[str, Any]:
    ws = Path(workspace).resolve()
    lib = library or lib_mod.load()
    days = discover.stored_days(ws, upto=upto, need="verdict")
    if window:
        days = days[-window:]
    hist = verdict_history(ws, pool_id, days)
    ntd = nothing_to_do(ws, pool_id)
    learned_p = ws / "baselines" / pool_id / "drafts" / "learned.json"
    learned = json.loads(learned_p.read_text(encoding="utf-8")).get("rules", {}) \
        if learned_p.is_file() else {}
    levels = current_levels(ws, pool_id)
    rules: dict[str, Any] = {}
    for rid in sorted(set(hist) | set(ntd)):
        seen = hist.get(rid, {})
        n = len(seen)
        fired = sorted(d for d, v in seen.items() if v in FIRES)
        quiet = sorted(d for d, v in seen.items() if v in QUIET)
        lr = lib.rule(rid)
        standing = bool(lr and "report" in (lr.when_absent, lr.when_zero))
        flags = []
        if n and n < MIN_DAYS:
            flags.append(f"only {n} day(s) read; a flag needs {MIN_DAYS}")
        elif n:
            if len(fired) == n:
                flags.append("always fires, as designed (a standing check)" if standing
                             else "always fires")
            elif len(quiet) == n:
                far = out_of_reach(levels.get(rid) or {}, learned.get(rid) or {})
                if far:
                    flags.append(f"never fires: {far}")
                elif lr and (set(lr.serves) == {"telemetry"} or lr.when_zero == "normal"):
                    flags.append("quiet, as expected (a health check, or zero is healthy)")
                else:
                    flags.append("never fires")
            elif not fired and not quiet:
                flags.append("never judged: no number on any day read"
                             + (" (a standing check says so on purpose)" if standing else ""))
        nt = ntd.get(rid)
        if nt and (len(nt["closes"]) >= 2 or (nt["closes"] and nt["repeats"])):
            by = sorted(set(nt["by"].values()))
            flags.append(f"keeps leading to nothing to do ({len(nt['closes'])} close(s), "
                         f"{nt['repeats']} repeat(s) since; closed by {' and '.join(by)})")
        advice = None
        if "always fires" in flags:
            ln = learned.get(rid) or {}
            advice = ("its alert level sits inside the pool's normal range" +
                      (f" (learned median {ln['median']}, range {ln['min']}..{ln['max']})"
                       if "median" in ln else "") +
                      ". Review the level in a draft fit and replay it (ascender rules replay)")
        elif any(f.startswith("never fires:") for f in flags):
            advice = ("a rule that cannot fire watches nothing. Draft a level from the "
                      "learned range and replay it before changing anything")
        elif any(f.startswith("keeps leading to nothing to do") for f in flags):
            advice = ("its findings end with nothing to do. Read their verdicts; a narrower "
                      "rule is a draft and a replay (ascender rules propose), and a level "
                      "review waits on the optimal step")
        rules[rid] = {"days": n, "fired": len(fired), "quiet": len(quiet),
                      "by_day": dict(sorted(seen.items())), "standing": standing,
                      "nothing_to_do": nt, "flags": flags, "advice": advice}
    doc = {"schema": SCHEMA, "pool_id": pool_id, "days": days, "min_days": MIN_DAYS,
           "rules": rules, "not_yet": NOT_YET,
           "cases_read": len(ntd), "baselines_from": str(learned_p) if learned else None}
    out = ws / "rules" / "drafts" / f"health-{pool_id}.json"
    files.atomic_write_text(out, json.dumps(doc, indent=1, sort_keys=True) + "\n")
    doc["path"] = str(out)
    return doc


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = [f"Rule health for pool {doc['pool_id']} over {len(doc['days'])} stored day(s)"
           + (f" ({doc['days'][0]}..{doc['days'][-1]})" if doc["days"] else "") + ":"]
    groups: dict[str, list[str]] = {}
    for rid, r in doc["rules"].items():
        for f in r["flags"] or ["fires on some days"]:
            groups.setdefault(f.split(" (")[0], []).append(rid)
    for g in sorted(groups):
        out.append(f"  {g}: {', '.join(groups[g])}")
    for rid, r in doc["rules"].items():
        if r["advice"]:
            out.append(f"  {rid}: {r['advice']}")
    out.append(f"  Note: {doc['not_yet']}")
    return out
