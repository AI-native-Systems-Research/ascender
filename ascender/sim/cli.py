"""`ascender sim ...`: the BLIS simulator, run by Ascender itself.

    ascender sim facts [--binary PATH] [--redo] [--json]
    ascender sim facts --check [--json]

`facts` runs the pinned BLIS binary once (`blis version`, `blis fields`,
`blis router-configs`) and saves what it says next to the lock
(ascender/sim/facts.py). When the saved file already came from the pinned
binary it does nothing, unless --redo. The binary is the lock's `file`
under `blis_apparatus_root` (machine config), or --binary; either way its
sha256 must be the lock's.

`--check` runs nothing: it says whether the saved file came from the
pinned binary. Exit 0 yes, 1 no.

Exit 2: the facts can't be made (no binary, a wrong sha256, BLIS failed).

    ascender sim twin --case ID --day D [--binary PATH] [--workspace W] [--json]

`twin` builds the finding's pool twin from the config saved on day D (or
the newest saved before it) and writes twin/ in the finding's study folder
(ascender/sim/twin.py), then runs `blis run --check` on it. It reads saved
data only, runs only the pinned binary, and needs no go. Exit 0: built,
and BLIS accepts it. Exit 1: BLIS refuses it (its own message), or a fact
is missing and one question went to the owner (or still waits). Exit 2:
the twin can't be built, with why, or it was written but `blis run
--check` could not run on it (a setup gap, never a refusal).

    ascender sim traffic --case ID --day D [--workspace W] [--json]

`traffic` rebuilds the traffic of the problem's hours on day D from the
saved series and writes traffic.yaml (a BLIS workload spec, for `blis run
--workload-spec`) and traffic.json (where each number came from) in the
twin/ folder of the finding's study (ascender/sim/traffic.py). It reads
saved data only, runs nothing, and needs no go. Exit 0: written. Exit 2:
it can't be built, with why (no problem window that day, no usable request
rate or sizes, or the folder holds the twin of another day).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ascender.sim import facts as F


def _binary(args) -> Path | None:
    if args.binary:
        return Path(args.binary).expanduser()
    from ascender.investigation import _config
    from ascender.investigation import upstreams as U
    try:
        machine = _config.load_machine_config()
    except _config.ConfigError as e:
        raise F.FactsError(f"machine config: {e}") from e
    return U.blis_binary_path(machine.get("blis_apparatus_root"))


def _say(args, out: dict) -> None:
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
        return
    print(out["message"])
    s = out.get("summary")
    if s:
        print(f"  BLIS {s['ref']}, engine {s['engine'].get('kind')} "
              f"{s['engine'].get('version')}: {s['fields']} fields "
              f"({', '.join(f'{v} {k}' for k, v in s['status'].items())})")
        print(f"  router {s['router']}: {s['router_configs']} reference configs")


def _cmd_facts(args) -> int:
    path = F.facts_path()
    try:
        current = F.load(path)
        stale = None
    except F.FactsError as e:
        current, stale = None, str(e)
    if args.check:
        if current is None:
            _say(args, {"ok": False, "path": str(path), "message": stale})
            return 1
        _say(args, {"ok": True, "path": str(path), "summary": F.summary(current),
                    "message": f"{path.name} came from the pinned BLIS binary"})
        return 0
    if current is not None and not args.redo:
        _say(args, {"ok": True, "path": str(path), "written": False,
                    "summary": F.summary(current),
                    "message": f"{path.name} already came from the pinned BLIS binary; "
                               "nothing to do (--redo runs it again)"})
        return 0
    try:
        binary = _binary(args)
        if binary is None:
            raise F.FactsError("no blis_apparatus_root in the machine config, and no "
                               "--binary; Ascender can't find the pinned BLIS binary")
        doc = F.build(binary)
    except F.FactsError as e:
        print(f"ascender sim facts: {e}", file=sys.stderr)
        return 2
    F.write(doc, path)
    _say(args, {"ok": True, "path": str(path), "written": True, "summary": F.summary(doc),
                "message": f"wrote {path}"})
    return 0


def _cmd_twin(args) -> int:
    import os
    from ascender.investigation import sim_check as SC
    from ascender.recorder import cli as rcli
    from ascender.sim import twin as T
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    facts, problem = SC.load_facts(SC.facts_file())
    try:
        if facts is None:
            raise T.TwinError(f"BLIS's field list can't be used: {problem}")
        binary = _binary(args)
        if binary is None:
            raise T.TwinError("no blis_apparatus_root in the machine config, and no --binary; "
                              "Ascender can't find the pinned BLIS binary")
        res = T.build(ws, args.case, args.day, binary=binary, facts=facts)
    except (T.TwinError, F.FactsError) as e:
        print(f"ascender sim twin: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True, default=str))
    elif res["state"] in ("asked", "waits"):
        verb = "asked the owner" if res["state"] == "asked" else "still waits on the owner"
        print(f"The twin needs a fact the saved config does not hold; Ascender {verb} "
              f"({res['key']}, inbox item {res['item']}):")
        print(f"  {res['question']}")
    else:
        rec = res["record"]
        print(f"wrote {res['twin']} (pool {rec['pool_id']}, config saved on "
              f"{rec['config_day']})")
        for role, s in rec["servers"].items():
            print(f"  {role}: {s['count']} servers, {s['width']} GPUs each, {s['nodes']} nodes")
        print(f"  {len(rec['values'])} values kept, {len(rec['left_out'])} args left out "
              "(twin.json says which and why)")
        if res["state"] == "built":
            print("  `blis run --check` accepts it")
        elif res["state"] == "not-checked":
            print(f"  `blis run --check` could not run, so the twin is not checked: "
                  f"{res['why']}")
        else:
            print(f"  `blis run --check` refuses it: {res['why']}")
    return {"built": 0, "not-checked": 2}.get(res["state"], 1)


def _cmd_traffic(args) -> int:
    import os
    from ascender.recorder import cli as rcli
    from ascender.sim import traffic as TR
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        res = TR.build(ws, args.case, args.day)
    except TR.TrafficError as e:
        print(f"ascender sim traffic: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True, default=str))
        return 0
    rec = res["record"]
    sp, rate, pre = rec["span"], rec["rate"], rec["prefix"]
    print(f"wrote {res['traffic']} (pool {rec['pool_id']}, {sp['start']} to {sp['end']} UTC "
          f"on {rec['day']}: {sp['windows']} windows of {sp['window_seconds'] // 60} minutes, "
          f"{rec['requests']:g} requests)")
    print(f"  span: {sp['from']['what']}, plus {sp['warm_up_minutes']} minutes of warm-up"
          + (" before each part" if len(sp["parts"]) > 1 else ""))
    if len(sp["parts"]) > 1:
        print("  parts: " + ", ".join(f"{p['start']} to {p['end']}" for p in sp["parts"])
              + " (the hours between them are not replayed)")
    print(f"  rate: {rate['metric']} ({rate['over']})"
          + (f"; {rate['spread']} windows not read take the counter's increase across them, "
             "spread evenly (traffic.json says why)" if rate["spread"] else ""))
    for k, s in rec["sizes"].items():
        print(f"  {k} sizes: {s['metric']}; {s['own_windows']} windows have their own, the "
              "rest take the whole span's")
    if pre.get("group"):
        print(f"  shared prefix (opening tokens prompts have in common): {pre['length']} "
              "tokens (rough; traffic.json says how, "
              "and that BLIS " + rec["format"]["blis"] + " does not use it yet)")
    else:
        print(f"  no shared prefix: {pre.get('why_none')}")
    for n in sp["notes"]:
        print(f"  note: {n}")
    if rec.get("warning"):
        print(f"  warning: {rec['warning']}")
    print(f"  run it with: {rec['format']['run_with']}")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("sim", help="the BLIS simulator, run by Ascender itself")
    sub = p.add_subparsers(dest="sim_command", required=True)
    f = sub.add_parser(
        "facts", help="save what the pinned BLIS binary says about itself (its field "
                      "list and router configs) next to the lock")
    f.add_argument("--binary", default=None,
                   help="the BLIS binary to run; default the lock's file under "
                        "blis_apparatus_root. Its sha256 must be the lock's")
    f.add_argument("--redo", action="store_true",
                   help="run the binary again even if the saved file came from it")
    f.add_argument("--check", action="store_true",
                   help="run nothing; say whether the saved file came from the pinned "
                        "binary (exit 0 yes, 1 no)")
    f.add_argument("--json", action="store_true", help="print JSON")
    f.set_defaults(func=_cmd_facts)
    t = sub.add_parser(
        "twin", help="build a finding's pool twin (the BLIS copy of its pool) from the config "
                     "saved on a day, in the finding's study folder; reads saved data only")
    t.add_argument("--case", required=True, help="the finding (its ID or short ID)")
    t.add_argument("--day", required=True,
                   help="the problem's day (YYYY-MM-DD): the config saved that day, else the "
                        "newest saved before it, is used")
    t.add_argument("--binary", default=None,
                   help="the BLIS binary to run; default the lock's file under "
                        "blis_apparatus_root. Its sha256 must be the lock's")
    t.add_argument("--workspace", default=None)
    t.add_argument("--json", action="store_true", help="print JSON")
    t.set_defaults(func=_cmd_twin)
    tr = sub.add_parser(
        "traffic", help="rebuild the traffic of the problem's hours on a day from the saved "
                        "series, as a BLIS workload spec in the twin/ folder of the finding's "
                        "study; reads saved data only")
    tr.add_argument("--case", required=True, help="the finding (its ID or short ID)")
    tr.add_argument("--day", required=True,
                    help="the problem's day (YYYY-MM-DD); its saved series are read")
    tr.add_argument("--workspace", default=None)
    tr.add_argument("--json", action="store_true", help="print JSON")
    tr.set_defaults(func=_cmd_traffic)
