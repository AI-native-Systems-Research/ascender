"""`ascender flow-control show`: each pool's flow control and tier ceilings
on a stored day (ascender/flow_control.py). Kept apart from that module so
the recorder, which reads flow control, does not import the command line."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from ascender.flow_control import pool_day, summary_line

def _cmd_show(args: argparse.Namespace) -> int:
    from ascender.recorder import cli as rcli
    from detectors.core import scope
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if not (ws / "snapshots" / args.day).is_dir():
        print(f"STOPPED: no stored snapshot for {args.day}")
        return 1
    pools = [args.pool] if args.pool else [p.id for p in cluster.pools]
    docs = {}
    for pid in pools:
        try:
            cluster.pool(pid)
        except scope.ScopeError:
            print(f"STOPPED: no pool {pid} in cluster.yaml")
            return 1
        docs[pid] = pool_day(ws, cluster, pid, args.day)
    if args.json:
        print(json.dumps(docs, indent=1, sort_keys=True))
        return 0
    for pid, d in docs.items():
        print(f"{pid} on {args.day}: {summary_line(d)}")
        seen = d.get("tiers_seen")
        print(f"  tiers seen: {', '.join(seen) if isinstance(seen, list) and seen else seen}")
        for e, r in sorted(d["epps"].items()):
            if r.get("on") is None:
                print(f"  {e}: not known ({r.get('why')})")
                continue
            if not r["on"]:
                print(f"  {e}: off ({r.get('why')})")
                continue
            bands = ", ".join(str(b["priority"]) for b in r["bands"]) or "none"
            sd = r.get("saturation_detector") or {}
            ttl = (f"{r['ttl_s']:g} s" if r.get("ttl_s") is not None
                   else f"not known ({r.get('ttl_from')} is not a duration)")
            print(f"  {e}: on; bands {bands}"
                  + ("; others get a default band" if r.get("default_band") else "")
                  + f"; TTL {ttl}; detector {sd.get('plugin')} ({sd.get('type')})")
            hb = r.get("holdback")
            if hb:
                c = hb.get("ceilings") or {}
                print(f"    holdback {hb['plugin']}: {hb['shape']}, domain {hb['domain']}, "
                      f"min {hb['min_ceiling']}, max {hb['max_ceiling']}"
                      + (f"; ceilings {c['by_tier']}"
                         + (" (approximate)" if c.get("approximate") else "") if c.get("by_tier")
                         else f"; ceilings not known ({c.get('why') or hb.get('why')})"))
            else:
                print(f"    no holdback ({(r.get('usage_limit') or {}).get('why') or 'another usage limit'})")
        for n in d.get("notes") or []:
            print(f"  note: {n}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("flow-control", help="the router's flow control per pool, from the "
                                            "stored EPP config (offline)")
    sub = p.add_subparsers(dest="flow_control_command", required=True)
    s = sub.add_parser("show", help="show each pool's flow control and tier ceilings on a day")
    s.add_argument("--workspace", default=None)
    s.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    s.add_argument("--pool", default=None, help="one pool (default: every pool)")
    s.add_argument("--json", action="store_true", help="print the full result as JSON")
    s.set_defaults(func=_cmd_show)
