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
                and, from run.json, the service goals the pool missed
                that day (`missed_that_day`, traffic.missed_that_day)
  check.json    a copy of the check the run stands on
  error.json    instead of compare.json, when the run could not finish: why

Exit 0: compared. Exit 1: the run failed (BLIS failed or took too long, an
engine refused part of the twin, the lock is held, or it was stopped);
error.json says why. Exit 2: PREP can't be read.

**A sweep** (#209, phase 6: "what value is best?"). When run.json has
`sweep`, PREP holds `before/` and one folder per candidate value
(`after-1/`, `after-2/`, ...), each the twin with that one value. It runs
before, then each candidate, with the same seeds, one BLIS process at a
time, all under the one lock: one launch, one run. Then:

  - each candidate is compared with before, on every goal (compare.build);
  - the first seed's Result of each point (before and each candidate) goes
    to `blis front` (ascender/sim/front.py). When `blis front` gives no
    answer, the sweep still finishes, and compare.json says why;
  - the best value for the finding's goal is picked (compare.best).

A candidate whose engine refused part of the twin mid-run is left out,
with why; an engine refusal in the before run fails the run, as in a
before/after run. compare.json then holds `sweep`, `candidates`, `front`
and `best` instead of one change's `goals`.

**Load xk** (#209, phase 7). When run.json has `load`, PREP holds
`before/` and one folder per k (`after-1/`, ...), each the twin with its
traffic times k (ascender/sim/capacity.py). Every run has `--detectors
settle` among its flags, so each seed's Result carries BLIS's settle
verdict. It runs before, then each k, with the same seeds, one BLIS
process at a time, all under the one lock: one launch, one run. Each k is
compared with before, on every goal, and compare.json holds `load` (the
loads tried and the settle verdicts of today's load), `candidates` (each
k's comparison and settle verdicts) and `limit` (capacity.limit: the first
k where a goal met today is missed, or the twin overloads). A k whose
engine refused part of the twin mid-run is left out, with why; the twin
can't tell at it, so one below the limit makes the limit "at that k or
lower", never sure.

**One server fewer or more** (#209, phase 7) is a before/after run whose
traffic is the day's busiest window and its warm-up only (the adapter
builds it, or trims the twin's traffic to its busiest problem window when
the day can't be read whole); run.json's `windows` is that one window,
`t0` is where that traffic starts, and `windows_how` and `busiest` say so
in compare.json.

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
from ascender.sim import blisrun as BR, compare as CP, front as FR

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


def _took_over(held: Mapping[str, Any]) -> None:
    """Say in the run's log (stderr) when it took over a stale BLIS lock."""
    if held.get("took_over"):
        print(f"ascender.sim.run: {held['took_over']}", file=sys.stderr)


def _side(spec: Mapping[str, Any], prep: Path, name: str, out: Path, state: dict,
          popen: Any = None, keep: Any = False) -> list[BR.SeedRun]:
    kw = {} if popen is None else {"popen": popen}
    runner = BR.Runner(Path(spec["binary"]), prep / name, out / f"{name}-runs",
                       horizon=int(spec["horizon_us"]), flags=spec["flags"][name],
                       seeds=spec["seeds"], timeout=float(spec["timeout_s"]), keep=keep, **kw)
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
    from ascender.sim import check as CK, lock as LK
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
    if spec.get("sweep"):
        return _sweep(spec, prep, out, state, popen)
    if spec.get("load"):
        return _load(spec, prep, out, state, popen)
    try:
        with LK.hold(Path(spec["workspace"]),
                     f"the before/after run of {spec['case_id']}") as held:
            _took_over(held)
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
    doc = _head(spec, runs, reqs, secs)
    doc.update(got)
    doc.update(warnings=list(spec.get("warnings") or []),
               known_gaps=list(spec.get("known_gaps") or []))
    return _finish(prep, out, doc)


def _head(spec: Mapping[str, Any], runs: Mapping[str, list], reqs: int,
          secs: float) -> dict[str, Any]:
    """compare.json's parts that every run has."""
    return {"schema": CP.SCHEMA,
            "case_id": spec["case_id"], "pool_id": spec["pool_id"],
            "day": spec["day"], "written_at": ledger.now_text(),
            "blis": spec.get("blis"), "check": spec.get("check"), "change": spec["change"],
            "seeds": list(spec["seeds"]), "horizon_us": spec["horizon_us"],
            "windows": {"compared": len(spec["windows"]),
                        "from": spec["windows"][0].get("hhmm") if spec["windows"] else None,
                        "to": spec["windows"][-1].get("hhmm") if spec["windows"] else None,
                        "how": spec.get("windows_how")
                        or "the problem's 5-minute windows (the traffic's windows that "
                           "are not warm-up); a request counts in the window it arrived "
                           "in"},
            **({"busiest": spec["busiest"]} if spec.get("busiest") else {}),
            **({"missed_that_day": spec["missed_that_day"]}
               if spec.get("missed_that_day") else {}),
            "runs": {name: [r.summary() for r in rs] for name, rs in runs.items()},
            "speed": {"requests": reqs, "seconds": round(secs, 3),
                      "requests_per_second": round(reqs / secs, 3) if secs > 0 else None},
            "cost_estimate": spec.get("cost_estimate")}


def _finish(prep: Path, out: Path, doc: dict[str, Any]) -> dict[str, Any]:
    check = prep / CHECK_COPY
    if check.is_file():
        (out / CHECK_COPY).write_bytes(check.read_bytes())
    _write(out / CP.FILE, doc)
    return doc


def _front(spec: Mapping[str, Any], out: Path, runs: Mapping[str, list[BR.SeedRun]],
           ids: Mapping[str, str], state: dict, popen: Any = None) -> dict[str, Any]:
    """`blis front` on the first seed's Result of each point (before and each
    candidate left in), then those Results are removed (they can be large).
    {"ran": False, "why"} when it gave no answer."""
    files, names = [], {}
    try:
        for d, pid in ids.items():
            first = runs[d][0]
            if first.result is None or not Path(first.result).is_file():
                return {"ran": False, "why": f"the Result of {pid}'s first seed was not kept"}
            n = FR.result_name(first.result)
            if not n:
                return {"ran": False, "why": f"the Result of {pid}'s first seed has no name"}
            if n in names:
                return {"ran": False, "why": f"two points' Results have one name ({n}), and "
                        "`blis front` refuses that"}
            files.append(first.result)
            names[n] = pid
        lens = FR.lengths(runs[BEFORE][0].rows)
        kw = {} if popen is None else {"popen": popen}
        fr = FR.Front(Path(spec["binary"]),
                      timeout=float((spec["sweep"].get("front") or {}).get("timeout_s")
                                    or FR.TIMEOUT_S), **kw)
        state["runner"] = fr
        if state.get("stopped"):
            raise RunFailed("the run was stopped before `blis front`")
        try:
            report = fr.run(files, {"*": lens} if lens else None, out)
        except FR.FrontError as e:
            if state.get("stopped"):
                raise RunFailed(f"`blis front`: {e}") from None
            return {"ran": False, "why": str(e), "note": FR.NOTE}
        finally:
            state["runner"] = None
        got = FR.summary(report, names)
        got["context"] = ({"*": lens, "how": "the logs of the mean prompt and output tokens of "
                           "the before run's simulated requests (first seed): a run from a "
                           "workload spec states no single length"} if lens else None)
        got["results"] = "the first seed's Result of each point"
        return got
    finally:
        for rs in runs.values():
            BR.drop_results(rs)


def _sweep(spec: Mapping[str, Any], prep: Path, out: Path, state: dict,
           popen: Any = None) -> dict[str, Any]:
    """Before, then each candidate value; compare each with before; `blis
    front`; the best value for the finding's goal (module doc, "A sweep")."""
    runs: dict[str, list[BR.SeedRun]] = {}
    try:
        return _sweep_runs(spec, prep, out, state, popen, runs)
    finally:
        # Each run kept its first seed's Result for `blis front`. A sweep that
        # fails before `blis front` (a value's run failed, the before run was
        # refused) must not leave them behind either.
        for rs in runs.values():
            BR.drop_results(rs)


def _sweep_runs(spec: Mapping[str, Any], prep: Path, out: Path, state: dict,
                popen: Any, runs: dict[str, list[BR.SeedRun]]) -> dict[str, Any]:
    """_sweep's work; `runs` gets each finished run, so _sweep can remove the
    Results they kept."""
    from ascender.sim import check as CK, lock as LK
    sw = spec["sweep"]
    pts = list(sw["points"])
    keep = (spec["seeds"][0],)
    try:
        with LK.hold(Path(spec["workspace"]),
                     f"the sweep of {sw.get('setting')} for {spec['case_id']}") as held:
            _took_over(held)
            runs[BEFORE] = _side(spec, prep, BEFORE, out, state, popen, keep)
            for p in pts:
                runs[p["dir"]] = _side(spec, prep, p["dir"], out, state, popen, keep)
    except LK.Busy as e:
        _fail(out, str(e))
        raise RunFailed(str(e)) from None
    except RunFailed as e:
        _fail(out, str(e) if not state.get("stopped") else f"stopped by a cancel: {e}",
              stopped=bool(state.get("stopped")))
        raise
    refused = CK.refusals_text(runs[BEFORE])
    if refused:
        why = f"the before run: {refused}"
        _fail(out, why)
        raise RunFailed(why)
    t0, wins, specs = float(spec["t0"]), spec["windows"], spec.get("goals") or []
    b_rows = [r.rows for r in runs[BEFORE]]
    cands, left_out = [], list(sw.get("left_out") or [])
    ids = {BEFORE: "current"}
    for p in pts:
        refused = CK.refusals_text(runs[p["dir"]])
        if refused:
            left_out.append({"id": p["id"], "value": p["value"],
                             "why": f"an engine refused part of the twin in its run: {refused}"})
            continue
        got = CP.build(b_rows, [r.rows for r in runs[p["dir"]]], specs=specs, t0=t0,
                       wins=wins)
        cands.append({"id": p["id"], "value": p["value"], "what": p["change"]["what"],
                      "change": p["change"], **got})
        ids[p["dir"]] = p["id"]
    try:
        front = _front(spec, out, runs, ids, state, popen)
    except RunFailed as e:
        _fail(out, f"stopped by a cancel: {e}", stopped=True)
        raise
    cur = sw.get("current") or {}
    pick = CP.best(sw.get("goal_id"), cur, cands)
    if front.get("ran") and pick.get("id") is not None:
        pick["front"] = (front.get("points") or {}).get(pick["id"])
    secs = sum(r.seconds for rs in runs.values() for r in rs)
    reqs = sum(len(r.rows) for rs in runs.values() for r in rs)
    doc = _head(spec, runs, reqs, secs)
    doc.update(sweep={"setting": sw.get("setting"), "field": sw.get("field"),
                      "role": sw.get("role"), "current": cur, "goal_id": sw.get("goal_id"),
                      "values": [p["value"] for p in pts], "how": sw.get("how"),
                      "left_out": left_out},
               candidates=cands, front=front, best=pick,
               side_effects=[f"with {c['what']}: {e}" for c in cands
                             for e in c.get("side_effects") or []],
               warnings=list(spec.get("warnings") or []),
               known_gaps=list(spec.get("known_gaps") or []))
    return _finish(prep, out, doc)


def _load(spec: Mapping[str, Any], prep: Path, out: Path, state: dict,
          popen: Any = None) -> dict[str, Any]:
    """Before, then each k; compare each with before; the settle verdicts;
    the limit (module doc, "Load xk")."""
    from ascender.sim import capacity as CAP, check as CK, lock as LK
    ld = spec["load"]
    pts = list(ld["points"])
    runs: dict[str, list[BR.SeedRun]] = {}
    try:
        with LK.hold(Path(spec["workspace"]), f"the load run of {spec['case_id']}") as held:
            _took_over(held)
            runs[BEFORE] = _side(spec, prep, BEFORE, out, state, popen)
            for p in pts:
                runs[p["dir"]] = _side(spec, prep, p["dir"], out, state, popen)
    except LK.Busy as e:
        _fail(out, str(e))
        raise RunFailed(str(e)) from None
    except RunFailed as e:
        _fail(out, str(e) if not state.get("stopped") else f"stopped by a cancel: {e}",
              stopped=bool(state.get("stopped")))
        raise
    refused = CK.refusals_text(runs[BEFORE])
    if refused:
        why = f"the before run: {refused}"
        _fail(out, why)
        raise RunFailed(why)
    t0, wins, specs = float(spec["t0"]), spec["windows"], spec.get("goals") or []
    b_rows = [r.rows for r in runs[BEFORE]]
    today = CAP.settle([r.saturation for r in runs[BEFORE]])
    cands, refused_pts = [], []
    for p in pts:
        refused = CK.refusals_text(runs[p["dir"]])
        if refused:
            refused_pts.append({"id": p["id"], "value": p["value"],
                                "why": f"an engine refused part of the twin in its run: "
                                       f"{refused}"})
            continue
        got = CP.build(b_rows, [r.rows for r in runs[p["dir"]]], specs=specs, t0=t0,
                       wins=wins)
        cands.append({"id": p["id"], "value": p["value"], "what": p["change"]["what"],
                      "change": p["change"],
                      "settle": CAP.settle([r.saturation for r in runs[p["dir"]]]), **got})
    lim = CAP.limit(today, cands, left_out=refused_pts)
    secs = sum(r.seconds for rs in runs.values() for r in rs)
    reqs = sum(len(r.rows) for rs in runs.values() for r in rs)
    doc = _head(spec, runs, reqs, secs)
    doc.update(load={"setting": ld.get("setting"), "values": [p["value"] for p in pts],
                     "how": ld.get("how"), "detector": CAP.DETECTOR, "today": today,
                     "left_out": list(ld.get("left_out") or []) + refused_pts},
               candidates=cands, limit=lim,
               side_effects=[f"with {c['what']}: {e}" for c in cands
                             for e in c.get("side_effects") or []],
               warnings=list(spec.get("warnings") or []),
               known_gaps=list(spec.get("known_gaps") or []))
    return _finish(prep, out, doc)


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
    if doc.get("load"):
        print(json.dumps({"compared": True, "loads": len(doc["candidates"]),
                          "limit": (doc.get("limit") or {}).get("k"),
                          "side_effects": len(doc["side_effects"])}, default=str))
    elif doc.get("sweep"):
        print(json.dumps({"compared": True, "candidates": len(doc["candidates"]),
                          "best": (doc.get("best") or {}).get("value"),
                          "front": bool((doc.get("front") or {}).get("ran")),
                          "side_effects": len(doc["side_effects"])}, default=str))
    else:
        print(json.dumps({"compared": True, "goals": len(doc["goals"]),
                          "side_effects": len(doc["side_effects"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
