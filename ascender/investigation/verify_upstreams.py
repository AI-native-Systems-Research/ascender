#!/usr/bin/env python3
"""Check references/upstreams/ against the upstreams actually installed here.

Read-only. Run it after bumping lock.json, before you set a facts file's
verified_against to the new lock id.

    python3 verify_upstreams.py                 # report
    python3 verify_upstreams.py --json

Checks:
  spotlights,        the installed engine's git sha equals the locked commit
  sim2real           (doctor's reader: direct_url.json; sim2real via a
                     configured checkout)
  vllm, llm-d-router locked as metric-name sources only (see their lock
                     entries): nothing is installed, so they are reported as
                     notes, never checked against a machine
  blis binary        the pinned binary under blis_apparatus_root exists and
                     passes the pin check (the lock's sha256 for this
                     platform, else its install record); `blis version
                     --json` equals the lock's `version`. A missing binary
                     points to `ascender sim install`
  blis facts         the generated file (`ascender sim facts`) came from the
                     pinned binary

Exit 0 when nothing failed, 1 otherwise. Warnings (a binary that isn't on this
machine) do not fail.
"""
from __future__ import annotations

import argparse
import json
import sys

sys.dont_write_bytecode = True
from ascender.investigation import _config  # noqa: E402
from ascender.investigation import doctor  # noqa: E402
from ascender.investigation import upstreams as U  # noqa: E402


def check_engines(report: dict, machine: dict | None = None) -> None:
    if machine is None:
        machine = _config.load_machine_config()
    pins = doctor.read_pins()
    for name, engine in (("spotlights", "spotlights-engine"), ("sim2real", "sim2real")):
        e = doctor.engine_info(engine, machine, pins, True, {})
        want = U.entry(name)["commit"]
        if not e.get("found"):
            report["warnings"].append(f"{name}: {engine} not installed here; not checked")
        elif e.get("sha") != want:
            report["failures"].append(f"{name}: installed {str(e.get('sha'))[:12]} is not the "
                                      f"locked {want[:12]}")
        else:
            report["ok"].append(f"{name}: installed sha equals the lock ({want[:12]})")
    for name in ("vllm", "llm-d-router"):
        report["notes"].append(
            f"{name}: locked as a metric-name source only (facts in "
            f"{name}.json); nothing to install or check on a machine")


def check_blis(report: dict, machine: dict | None = None) -> None:
    if machine is None:
        machine = _config.load_machine_config()
    blis = U.entry("blis")
    bid = blis["ref"]
    p = U.blis_binary_path(machine.get("blis_apparatus_root"))
    if p is None:
        report["warnings"].append("blis: no blis_apparatus_root in the machine config; "
                                  "the binary was not checked (set it, then `ascender sim "
                                  "install` builds the binary)")
        return
    if not p.is_file():
        report["warnings"].append(f"blis/{bid}: {p} not on this machine; `ascender sim "
                                  "install` builds it")
        return
    bad = U.blis_pin_problems(p, machine.get("blis_apparatus_root"), blis)
    if bad:
        report["failures"].append(f"blis/{bid}: {bad[0]}")
        return
    ver = doctor.run([str(p), "version", "--json"], timeout=30)
    try:
        ver = json.loads(ver) if ver is not None else None
    except ValueError:
        ver = None
    if ver != blis["version"]:
        report["failures"].append(f"blis/{bid}: `blis version --json` differs from the "
                                  "lock's blis.version")
        return
    report["ok"].append(f"blis/{bid}: sha256 and version match")
    from ascender.sim import facts as F
    try:
        F.load()
    except F.FactsError as e:
        report["warnings"].append(f"blis facts: {e}")
    else:
        report["ok"].append("blis facts: made from the pinned binary")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    report: dict = {"lock_ids": {n: U.lock_id(n) for n in U.lock()}, "ok": [],
                    "warnings": [], "failures": [], "notes": []}
    for name in U.with_facts():
        try:
            U.facts(name)
        except U.UpstreamError as e:
            report["failures"].append(str(e))
    machine: dict | None = None
    if not report["failures"]:
        # Load the machine config once for both machine checks, the way
        # doctor.config_info does: a malformed file is a reported condition,
        # not a traceback (doctor prints it as UNPARSEABLE and still exits 0).
        try:
            machine = _config.load_machine_config()
        except _config.ConfigError as e:
            report["failures"].append(f"machine config: {e}")
        else:
            check_engines(report, machine)
            check_blis(report, machine)
    if a.json:
        print(json.dumps(report, indent=2))
    else:
        for k in ("failures", "warnings", "notes", "ok"):
            for line in report[k]:
                print(f"{k.upper():9} {line}")
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
