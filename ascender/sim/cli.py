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
