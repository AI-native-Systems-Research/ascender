"""The before/after run: `python -m ascender.sim.run PREP` (#209, phase 5).

The `blis` runtime adapter (ascender/investigation/runtime/adapters/blis.py)
prepares a run folder PREP, and the runtime's supervisor starts this module
on it, once the run is approved. PREP holds:

  run.json   what to run: the seeds, the horizon, the problem's windows,
             the change, the goals of the pool and where to write
  before/    the pool twin as it was checked (scenario.yaml, its router
             file, flags.json, traffic.yaml)
  after/     the same files with the one change (ascender/sim/change.py)
  check.json the twin's check, which passed

It runs BLIS on before/, then on after/, each with the same seeds, one
BLIS process at a time (blisrun.Runner: each seed its own process, with
its own handle and a timeout). It holds the workspace's BLIS lock the whole
time (ascender/sim/lock.py), so no check or other run shares the CPU. Then
it writes, in the run's output folder (run.json `out`, a fresh folder):

  compare.json  every goal of the pool before and after, and the difference,
                each with its range over the seeds (ascender/sim/compare.py)
  check.json    a copy of the check the run stands on
  error.json    instead of compare.json, when the run could not finish: why

Exit 0: compared. Exit 1: the run failed (BLIS failed or took too long, an
engine refused part of the twin, the lock is held, or it was stopped);
error.json says why. Exit 2: PREP can't be read.

On SIGTERM or SIGINT (the runtime's cancel), it stops the BLIS process it
started, through that process's own handle, starts no other, and writes
error.json. It never stops anything else.
"""
from __future__ import annotations

import json
import signal
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import ledger
from ascender.sim import blisrun as BR

SCHEMA = "blis-run/1"
RUN_FILE = "run.json"
ERROR_FILE, ERROR_SCHEMA = "error.json", "blis-run-error/1"
BEFORE, AFTER = "before", "after"
CHECK_COPY = "check.json"


class RunFailed(Exception):
    pass


def _write(path: Path, doc: Mapping[str, Any]) -> None:
    from detectors.core import files
    files.atomic_write_text(path, json.dumps(doc, indent=1, default=str) + "\n")


def _fail(out: Path, why: str, **extra: Any) -> None:
    _write(out / ERROR_FILE, {"schema": ERROR_SCHEMA, "why": why, "at": ledger.now_text(),
                              **extra})


def _side(spec: Mapping[str, Any], prep: Path, name: str, out: Path, state: dict,
          popen: Any = None) -> list[BR.SeedRun]:
    kw = {} if popen is None else {"popen": popen}
    runner = BR.Runner(Path(spec["binary"]), prep / name, out / f"{name}-runs",
                       horizon=int(spec["horizon_us"]), flags=spec["flags"][name],
                       seeds=spec["seeds"], timeout=float(spec["timeout_s"]), **kw)
    state["runner"] = runner
    if state.get("stopped"):
        raise RunFailed("the run was stopped before it started BLIS")
    try:
        return runner.run()
    except BR.RunError as e:
        raise RunFailed(f"the {name} run: {e}") from None
    finally:
        state["runner"] = None


def run(prep: Path, *, popen: Any = None, state: Optional[dict] = None) -> dict[str, Any]:
    """Run PREP. Returns compare.json's document. Raises RunFailed with why
    (error.json is written then), or ValueError when PREP can't be read."""
    from ascender.sim import check as CK, compare as CP, lock as LK
    prep = Path(prep)
    spec = json.loads((prep / RUN_FILE).read_text(encoding="utf-8"))
    if not isinstance(spec, dict) or spec.get("schema") != SCHEMA:
        raise ValueError(f"{prep / RUN_FILE} is not a {SCHEMA} file")
    out = Path(spec["out"])
    if out.exists():
        raise ValueError(f"the run's output folder {out} already exists; a run needs a fresh "
                         "one (prepare it again)")
    out.mkdir(parents=True)
    state = state if state is not None else {}
    try:
        with LK.hold(Path(spec["workspace"]), f"the before/after run of {spec['case_id']}"):
            runs = {name: _side(spec, prep, name, out, state, popen) for name in (BEFORE, AFTER)}
    except LK.Busy as e:
        _fail(out, str(e))
        raise RunFailed(str(e)) from None
    except RunFailed as e:
        _fail(out, str(e) if not state.get("stopped") else f"stopped by a cancel: {e}",
              stopped=bool(state.get("stopped")))
        raise
    for name, rs in runs.items():
        refused = CK.refusals_text(rs)
        if refused:
            why = f"the {name} run: {refused}"
            _fail(out, why)
            raise RunFailed(why)
    got = CP.build([r.rows for r in runs[BEFORE]], [r.rows for r in runs[AFTER]],
                   specs=spec.get("goals") or [], t0=float(spec["t0"]),
                   wins=spec["windows"])
    secs = sum(r.seconds for rs in runs.values() for r in rs)
    reqs = sum(len(r.rows) for rs in runs.values() for r in rs)
    doc = {"schema": CP.SCHEMA, "case_id": spec["case_id"], "pool_id": spec["pool_id"],
           "day": spec["day"], "written_at": ledger.now_text(),
           "blis": spec.get("blis"), "check": spec.get("check"), "change": spec["change"],
           "seeds": list(spec["seeds"]), "horizon_us": spec["horizon_us"],
           "windows": {"compared": len(spec["windows"]),
                       "from": spec["windows"][0].get("hhmm") if spec["windows"] else None,
                       "to": spec["windows"][-1].get("hhmm") if spec["windows"] else None,
                       "how": "the problem's 5-minute windows (the traffic's windows that "
                              "are not warm-up); a request counts in the window it arrived "
                              "in"},
           "runs": {name: [r.summary() for r in rs] for name, rs in runs.items()},
           "speed": {"requests": reqs, "seconds": round(secs, 3),
                     "requests_per_second": round(reqs / secs, 3) if secs > 0 else None},
           "cost_estimate": spec.get("cost_estimate"),
           **got,
           "warnings": list(spec.get("warnings") or []),
           "known_gaps": list(spec.get("known_gaps") or [])}
    check = prep / CHECK_COPY
    if check.is_file():
        (out / CHECK_COPY).write_bytes(check.read_bytes())
    _write(out / CP.FILE, doc)
    return doc


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python -m ascender.sim.run PREP", file=sys.stderr)
        return 2
    state: dict[str, Any] = {}

    def _stop(signum, frame):        # the runtime's cancel: stop our own BLIS process
        state["stopped"] = True
        r = state.get("runner")
        if r is not None:
            r.stop()

    old = {sig: signal.signal(sig, _stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        doc = run(Path(args[0]), state=state)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"ascender.sim.run: {e}", file=sys.stderr)
        return 2
    except RunFailed as e:
        print(f"ascender.sim.run: {e}", file=sys.stderr)
        return 1
    finally:
        for sig, h in old.items():      # as they were (main is also called in-process)
            signal.signal(sig, h)
    print(json.dumps({"compared": True, "goals": len(doc["goals"]),
                      "side_effects": len(doc["side_effects"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
