"""Replay the tier check over stored days (offline).

`ascender tiers replay [--from D] [--to D] [--settings FILE] [--out DIR]`
runs the tier check on each stored day with a verdict, oldest first, and
adds the days up: the time per saturation level, each tier's p95 per level
(the buckets of every day added, never an average of p95s), and the flags
each day would raise. `--settings` and `--objective` try other settings
or draft targets without touching the workspace's files. Nothing is
written to the snapshots: the report goes
to --out (report.md, report.json and one <day>.json per day) or is printed.

The p95 tables add up only days whose level names are the same, so a day
with other ceilings starts its own column.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import tiers as tm
from ascender import windows as wr
from detectors.core import files, scope

SCHEMA = "tier-replay/1"
TABLES = ("ttft", "prefill", "tpot")


def stored_days(ws: Path, start: Optional[str], end: Optional[str]) -> tuple[list[str], list[str]]:
    """(days to replay, days skipped with no verdict), oldest first."""
    snaps = Path(ws) / "snapshots"
    days, skipped = [], []
    for p in sorted(snaps.iterdir()) if snaps.is_dir() else []:
        name = p.name
        if not (len(name) == 10 and name[4] == "-" and (p / "series").is_dir()):
            continue
        if (start and name < start) or (end and name > end):
            continue
        (days if (p / "verdict" / "summary.json").is_file() else skipped).append(name)
    return days, skipped


class Adder:
    """Adds each day's per-step data up per pool, level and tier."""

    def __init__(self) -> None:
        self.steps: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.over_1: dict[str, int] = defaultdict(int)
        #: pool -> measure -> tier -> level -> [buckets per day]
        self.parts: dict[str, Any] = defaultdict(lambda: defaultdict(lambda: defaultdict(
            lambda: defaultdict(list))))
        self.dropped: dict[str, set] = defaultdict(set)
        self.measure_days: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    def __call__(self, d: tm.Day, edges: list[float], names: list[str], lv: list) -> None:
        for i, k in enumerate(lv):
            if k is not None:
                self.steps[d.pool][names[k]] += 1
        self.over_1[d.pool] += sum(1 for v in d.sat if v is not None and v >= 1.0)
        idx_of = [[i for i, k in enumerate(lv) if k == j] for j in range(len(names))]
        for m in TABLES:
            got = d.hist.get(m)
            if not isinstance(got, dict) or not got:
                continue
            self.measure_days[d.pool][m].append(d.day)
            for tier, steps in got.items():
                for j, idx in enumerate(idx_of):
                    if idx:
                        b, dropped = tm._buckets(steps, idx)
                        if b:
                            self.parts[d.pool][m][tier][names[j]].append(b)
                        self.dropped[m].update(dropped)

    def tables(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for pool in sorted(self.parts):
            out[pool] = {}
            for m in TABLES:
                if m not in self.parts[pool]:
                    continue
                rows = {}
                for tier in tm.tier_order(self.parts[pool][m]):
                    row = {}
                    for lvl, parts in self.parts[pool][m][tier].items():
                        b, dropped = wr.add_buckets(parts)
                        self.dropped[m].update(dropped)
                        n = wr.requests(b) if b else None
                        row[lvl] = {"requests": tm._r(n or 0.0),
                                    "p95": tm._r(wr.quantile(b, 0.95)) if n else None}
                    rows[tier] = row
                out[pool][m] = {"tiers": rows, "days": sorted(self.measure_days[pool][m])}
        return out


def replay(ws: Path, *, start: Optional[str] = None, end: Optional[str] = None,
           settings: Optional[Path] = None, objective: Optional[Path] = None,
           out=print) -> dict[str, Any]:
    ws = Path(ws).resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if settings is not None:
        config = tm.settings_doc(yaml.safe_load(Path(settings).read_text(encoding="utf-8")) or {})
        digest = "replay settings: " + str(settings)
    else:
        config, digest = tm.load_config(ws)
    days, skipped = stored_days(ws, start, end)
    cache = tm.Cache(ws, cluster, config)
    add = Adder()
    per_day: dict[str, Any] = {}
    flags: list[dict[str, Any]] = []
    for day in days:
        out(f"  {day} ...")
        doc = tm.check_day(ws, day, cluster=cluster, config=config, cache=cache, digest=digest,
                           collect=add, objective_file=objective)
        per_day[day] = doc
        for h in tm.fires(doc):
            flags.append({"day": day, "pool": h["pool"], "kind": h["finding"]["kind"],
                          "tier": h["finding"]["tier"], "measure": h["finding"]["measure"],
                          "levels": h["finding"].get("levels"),
                          "text": tm.finding_text(h["finding"], h["moment"])})
    level_order: dict[str, list[str]] = {}
    for day in days:
        for pid, p in (per_day[day].get("pools") or {}).items():
            for n in (p.get("levels") or {}).get("names") or []:
                level_order.setdefault(pid, [])
                if n not in level_order[pid]:
                    level_order[pid].append(n)
    rep = {"schema": SCHEMA, "days": days, "skipped_no_verdict": skipped,
           "objective": str(objective) if objective else "objective.yaml",
           "settings": config, "note": tm.FINISHED,
           "hours_per_level": {pid: {n: tm._r(add.steps[pid][n] * wr.STEP_S / 3600.0)
                                     for n in level_order.get(pid, []) if add.steps[pid][n]}
                               for pid in sorted(add.steps)},
           "steps_at_or_over_1": dict(sorted(add.over_1.items())),
           "p95_by_level": add.tables(), "level_order": level_order,
           "edges_dropped": {m: sorted(v) for m, v in sorted(add.dropped.items()) if v},
           "flags": flags,
           "results": {d: {pid: p.get("result") for pid, p in
                           sorted((per_day[d].get("pools") or {}).items())} for d in days}}
    return {"report": rep, "per_day": per_day}


def _sec(v: Optional[float]) -> str:
    return "-" if v is None else (f"{v * 1000:.0f} ms" if v < 0.1 else f"{v:.2f} s")


def markdown(rep: Mapping[str, Any]) -> str:
    out = [f"# Tier check replay: {rep['days'][0] if rep['days'] else '-'} to "
           f"{rep['days'][-1] if rep['days'] else '-'}", ""]
    out.append(f"{len(rep['days'])} days replayed"
               + (f"; skipped with no verdict: {', '.join(rep['skipped_no_verdict'])}"
                  if rep["skipped_no_verdict"] else "") + ".")
    out.append(f"Targets from: {rep['objective']}.")
    out.append(f"Note: {rep['note']}.")
    out.append("")
    for pid in sorted(rep["hours_per_level"]):
        order = rep["level_order"].get(pid, [])
        out.append(f"## {pid}")
        out.append("")
        hrs = rep["hours_per_level"][pid]
        out.append("Time per saturation level: " + "; ".join(
            f"{n} {hrs[n]:.1f} h" if hrs[n] >= 1 else f"{n} {hrs[n] * 60:.1f} min"
            for n in order if n in hrs)
                   + f". At or over 1.0: {rep['steps_at_or_over_1'].get(pid, 0)} step(s).")
        out.append("")
        for m, t in (rep["p95_by_level"].get(pid) or {}).items():
            cols = [n for n in order if any(n in r for r in t["tiers"].values())]
            out.append(f"**{tm.WORDS.get(m, m)} p95 per tier by level** "
                       f"({len(t['days'])} days: {t['days'][0]} to {t['days'][-1]})")
            out.append("")
            out.append("| tier | " + " | ".join(cols) + " |")
            out.append("| --- |" + " --- |" * len(cols))
            for tier, row in t["tiers"].items():
                cells = []
                for n in cols:
                    c = row.get(n)
                    cells.append("-" if not c or c["p95"] is None else
                                 f"{_sec(c['p95'])} ({c['requests']:,.0f})")
                out.append(f"| {tier} | " + " | ".join(cells) + " |")
            out.append("")
        mine = [f for f in rep["flags"] if f["pool"] == pid]
        out.append(f"Flags it would raise: {len(mine)}.")
        for f in mine:
            out.append(f"- {f['day']}: {f['text']}")
        out.append("")
    if rep["edges_dropped"]:
        out.append("Bucket edges left out where days or EPPs differ: " + "; ".join(
            f"{m}: {', '.join(f'{e:g}' for e in v)}" for m, v in rep["edges_dropped"].items()))
    return "\n".join(out) + "\n"


def _cmd_replay(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        got = replay(ws, start=args.start, end=args.end,
                     settings=Path(args.settings) if args.settings else None,
                     objective=Path(args.objective) if args.objective else None)
    except tm.TierError as exc:
        print(f"STOPPED: {exc}")
        return 1
    rep = got["report"]
    text = markdown(rep)
    if args.out:
        folder = Path(os.path.expanduser(args.out))
        folder.mkdir(parents=True, exist_ok=True)
        files.atomic_write_text(folder / "report.md", text)
        files.atomic_write_text(folder / "report.json",
                                json.dumps(rep, indent=1, sort_keys=True, allow_nan=False) + "\n")
        for day, doc in got["per_day"].items():
            files.atomic_write_text(folder / f"{day}.json",
                                    json.dumps(doc, indent=1, sort_keys=True, allow_nan=False)
                                    + "\n")
        print(f"Wrote {folder / 'report.md'} and {len(got['per_day'])} day file(s).")
    else:
        print(text)
    return 0


def add_parser(sub: "argparse._SubParsersAction") -> None:
    r = sub.add_parser("replay", help="run the tier check on every stored day and add it up "
                                      "(writes nothing to the snapshots)")
    r.add_argument("--workspace", default=None)
    r.add_argument("--from", dest="start", default=None, help="first day, YYYY-MM-DD")
    r.add_argument("--to", dest="end", default=None, help="last day, YYYY-MM-DD")
    r.add_argument("--settings", default=None, help="a tiers.yaml to try instead of the "
                                                     "workspace's")
    r.add_argument("--objective", default=None, help="goals to try instead of the workspace's "
                                                      "objective.yaml (draft targets)")
    r.add_argument("--out", default=None, help="a folder for report.md, report.json and the days")
    r.set_defaults(func=_cmd_replay)
