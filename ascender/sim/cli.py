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

    ascender sim install [--root DIR] [--from-clone PATH] [--go PATH] [--redo]
                         [--timeout S] [--json]

`install` builds the pinned BLIS binary on this computer
(ascender/sim/install.py): it gets the lock's commit (a clone you name, or
its own bare clone under the root), builds it with Go as the lock says,
checks `blis version --json` and the sha256 against the lock, moves it
into place and runs `facts`. On a platform the lock has no sha256 for, it
writes an install record next to the binary and prints the line to add to
the lock. It reaches the network and builds code: attended only. Exit 0
installed (or already right), 1 refused for a reason you can fix, 2 it
could not run.

    ascender sim twin --case ID --day D [--binary PATH] [--workspace W] [--json]

`twin` builds the finding's pool twin from the config saved on day D (or
the newest saved before it) and writes twin/ in the finding's study folder
(ascender/sim/twin.py), then runs `blis run --check` on it. It reads saved
data only, runs only the pinned binary, and needs no go. Exit 0: built,
and BLIS accepts it. Exit 1: BLIS refuses it (its own message), the pool
as saved can't be a twin (its servers disagree, a layout BLIS has no
place for, a fact the owner said nobody can tell: recorded in the study,
twin-unfit.json), or a fact is missing and one question went to the owner
(or still waits). Exit 2: the twin can't be built yet, with why, or it was
written but `blis run --check` could not run on it (a setup gap, never a
refusal).

    ascender sim traffic --case ID --day D [--workspace W] [--json]

`traffic` rebuilds the traffic of the problem's hours on day D from the
saved series and writes traffic.yaml (a BLIS workload spec, for `blis run
--workload-spec`) and traffic.json (where each number came from) in the
twin/ folder of the finding's study (ascender/sim/traffic.py). It reads
saved data only, runs nothing, and needs no go. Exit 0: written. Exit 1:
the saved day has no usable request rate or sizes for the pool (recorded
in the study, twin-unfit.json). Exit 2: it can't be built yet, with why
(no series or no problem window that day, or the folder holds the twin of
another day).

    ascender sim check --case ID [--binary PATH] [--timeout S] [--workspace W] [--json]

`check` runs the finding's pool twin on its traffic in BLIS with 5 seeds,
one run after another, and compares the simulated requests with what was
measured that day, window by window (ascender/sim/check.py). It writes
check.json in the twin/ folder and adds one line to sim/checks.jsonl in the
workspace. It runs only the pinned binary, on this computer's CPU (no GPU,
no money), and needs no go. Each run takes from seconds to many minutes,
by the number of requests in the span. Exit 0: the twin passed (by the
owner's tolerance, guide.sim_tolerance, or the owner's own answer). Exit
1: it failed, it waits for the owner (no tolerance is set: one question
went to the inbox), or nothing could be scored. Exit 2: the check can't
run, with why (no twin or traffic, BLIS failed or took too long, or
another BLIS run holds the workspace's lock: one at a time).

At a rung 2 round, `twin`, `traffic` and `check` are the boxes before the
finding's `blis` run, and `ascender move-on` names each in turn
(ascender/moving_on.py). When one of them can't be done yet (exit 2)
while move-on offers it, the finding is held as stuck at that step until
something changes (ascender.cases.holds). When the twin or its traffic
can't represent the pool at all (exit 1, twin-unfit.json), or BLIS refuses
the twin, or its check fails, that reason is the round's answer and the
idea is named untested (ascender.cases.exits.twin_failed). The owner may
still run any of them by hand.

    ascender sim prediction --case ID [--day D] [--workspace W] [--json]

`prediction` shows the prediction the finding kept at its verdict (from its
`blis` run's compare.json: the setting, the value and each goal's expected
change) and where its check stands (ascender/sim/prediction.py). With
--day, it runs the check as of day D first: did the change watch see the
setting change on the pool, and once 3 days with it are saved, how did the
goals move against the 3 days before? The tick runs the same check every
day for a shipped change, so this is only for looking by hand. It reads
saved data only, runs nothing, and needs no go. Exit 0: shown; 2: the
finding kept no prediction, or it can't be read.

    ascender sim recheck [--binary PATH] [--timeout S] [--workspace W] [--json]
    ascender sim recheck --show [--workspace W] [--json]
    ascender sim recheck --approve CODE --who W --quote "..." [--workspace W]

`recheck` is for after the owner moved the BLIS pin to a new release
(ascender/sim/recheck.py). It reruns the check of every past study whose
twin files are kept, on the binary the lock pins now, one twin at a time
under the workspace's BLIS lock. It writes each result beside the old one
(twin/rechecks/<sha>/), adds its line to sim/checks.jsonl, and shows how
the level and shape scores changed per pool (sim/rechecks/<sha>.json). It
runs on this computer's CPU: each twin takes about as long as its first
check did, so many twins can take hours. Stop it any time and run it again
to go on. Until the owner says yes to what it shows (`--approve` with the
summary's short code, their own words in `--quote`), no question run uses
the new binary. `--show` runs nothing. Exit 0: done (or nothing to
recheck, or shown); 1: stopped part way; 2: it can't run, or the yes is
refused, with why.

The `blis` run itself (the twin before and after one change, with the same
seeds) is a launch of the investigation runtime, with capability `blis`
(ascender/investigation/runtime/adapters/blis.py runs `python -m
ascender.sim.run PREP`): it needs the plan's go and the run's go (the
owner's, or Ascender's under the standing rule's cost limit).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ascender.sim import facts as F
from detectors.core import cli_args

NO_ROOT = ("no blis_apparatus_root in the machine config, and no --binary; Ascender can't "
           "find the pinned BLIS binary (set the root, then run `ascender sim install`)")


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


def _stopped(ws: Path, case_id: str, command: str, text: str) -> None:
    """A box of a rung 2 run that can't be done (exit 2) is recorded as the
    finding's stuck step, when `ascender move-on` offers it now (ascender.
    cases.holds.record_refusal): the next list holds the finding until
    something changes, instead of offering the same box again. Recording
    never changes the command's outcome."""
    from ascender.cases import holds
    try:
        ev = holds.record_refusal(ws, case_id, command, text, by="agent session")
    except Exception as exc:       # noqa: BLE001 - the refusal above is the outcome
        print(f"(the refusal could not be recorded: {exc})", file=sys.stderr)
        return
    if ev is not None:
        print(f"recorded: finding {case_id} is stuck at this step until something changes "
              "(a change to the finding, to repos.yaml or cluster.yaml, or a new day's "
              "snapshot)",
              file=sys.stderr)


def _unfit(box: str, ws: Path, case_id: str, why: str) -> int:
    """A box that can't represent the pool (twin.Unfit, traffic.Unfit,
    check.Unfit): recorded in the study by the box, so the round's answer
    is this reason (`ascender move-on` names the draft step), not a stuck
    step. Exit 1, as for a twin BLIS refuses."""
    print(f"ascender sim {box}: {why}", file=sys.stderr)
    print(f"This can't change by trying again, so it is the round's answer: the simulator "
          f"can't answer it. `ascender move-on --case {case_id}` names the next step (name "
          "the idea untested, with this reason).", file=sys.stderr)
    return 1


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
            raise F.FactsError(NO_ROOT)
        doc = F.build(binary)
    except F.FactsError as e:
        print(f"ascender sim facts: {e}", file=sys.stderr)
        return 2
    F.write(doc, path)
    _say(args, {"ok": True, "path": str(path), "written": True, "summary": F.summary(doc),
                "message": f"wrote {path}"})
    return 0


def _cmd_install(args) -> int:
    from ascender.investigation import _config
    from ascender.sim import install as I
    try:
        machine = _config.load_machine_config()
    except _config.ConfigError as e:
        print(f"ascender sim install: machine config: {e}", file=sys.stderr)
        return I.REFUSED
    saved = machine.get("blis_apparatus_root")
    root = args.root or saved
    same = bool(saved) and bool(root) and \
        Path(str(root)).expanduser().resolve() == Path(str(saved)).expanduser().resolve()
    try:
        res = I.install(Path(str(root)) if root else None,
                        from_clone=Path(args.from_clone) if args.from_clone else None,
                        go=args.go, redo=args.redo, timeout=args.timeout, root_saved=same)
    except I.InstallError as e:
        print(f"ascender sim install: {e}", file=sys.stderr)
        return e.code
    facts = res.get("facts") or {}
    # Installed: exit 0, also when the facts step waits for the root to be
    # saved (make_facts skips it then, by design). A failed facts step: 2.
    code = I.INSTALLED if res["state"] == "already" or facts.get("ok") \
        or facts.get("skipped") else I.COULD_NOT_RUN
    if args.json:
        print(json.dumps(dict(res, root_saved=same), indent=2, sort_keys=True, default=str))
        return code
    for n in res["notes"]:
        print(f"note: {n}")
    if res["state"] == "already":
        print(f"{res['binary']} is already the pinned BLIS binary ({res['ref']}, sha256 "
              f"{res['sha256'][:12]}, checked against the {res['pinned_by']}); nothing to do "
              "(--redo builds it again)")
    else:
        print(f"installed BLIS {res['ref']} at {res['binary']} (sha256 {res['sha256']}, "
              f"{res['platform']})")
        if res["pinned_by"] == "lock":
            print("  its sha256 is the lock's for this platform")
        else:
            print(f"  the lock has no sha256 for {res['platform']}, so Ascender wrote an "
                  f"install record: {res['record']}")
            print("  To pin this build for everyone, the owner adds this line under "
                  "upstreams.blis.binaries in lock.json, in a pull request:")
            print(f"    {res['lock_line']}")
    if not same:
        # The folder install used (absolute), not --root as typed: a relative
        # path in the config would be read from whatever folder runs later.
        print(f"  The root {res['root']} is not saved. Add this line to "
              f"{_config.machine_config_path()} so Ascender finds the binary:")
        print(f"    blis_apparatus_root: {res['root']}")
    if facts.get("ok"):
        print(f"  BLIS facts: {'wrote' if facts.get('written') else 'already made'} "
              f"{facts['path']}")
    elif facts.get("skipped"):
        print(f"  BLIS facts: not made yet: {facts['why']}")
    elif facts:
        print(f"  BLIS facts: not made: {facts['why']}", file=sys.stderr)
    return code


def _cmd_twin(args) -> int:
    import os
    from ascender.sim import fields as FD
    from ascender.recorder import cli as rcli
    from ascender.sim import twin as T
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    facts, problem = FD.load_facts(FD.facts_file())
    try:
        if facts is None:
            raise T.TwinError(f"BLIS's field list can't be used: {problem}")
        binary = _binary(args)
        if binary is None:
            raise T.TwinError(NO_ROOT)
        res = T.build(ws, args.case, args.day, binary=binary, facts=facts)
    except T.Unfit as e:
        return _unfit("twin", ws, args.case, str(e))
    except (T.TwinError, F.FactsError) as e:
        print(f"ascender sim twin: {e}", file=sys.stderr)
        _stopped(ws, args.case, "sim twin", str(e))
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
    if res["state"] == "not-checked":
        _stopped(ws, args.case, "sim twin", f"`blis run --check` could not run on the twin: "
                                            f"{res['why']}")
    return {"built": 0, "not-checked": 2}.get(res["state"], 1)


def _cmd_traffic(args) -> int:
    import os
    from ascender.recorder import cli as rcli
    from ascender.sim import traffic as TR
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        res = TR.build(ws, args.case, args.day, busiest=args.busiest,
                       max_requests=args.max_requests)
    except TR.Unfit as e:
        return _unfit("traffic", ws, args.case, str(e))
    except TR.TrafficError as e:
        print(f"ascender sim traffic: {e}", file=sys.stderr)
        _stopped(ws, args.case, "sim traffic", str(e))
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
    tm = rec.get("trimmed")
    if tm:
        print(f"  made smaller: kept {tm['kept']} of {tm['problem_windows']} problem windows, "
              f"{tm['requests_after']} of {tm['requests_before']} requests "
              "(traffic.json `trimmed` says which)")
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


def _cmd_check(args) -> int:
    import os
    from ascender.recorder import cli as rcli
    from ascender.sim import check as CK
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        binary = _binary(args)
        if binary is None:
            raise CK.CheckError(NO_ROOT)
        res = CK.run(ws, args.case, binary=binary, timeout=args.timeout)
    except CK.Unfit as e:
        return _unfit("check", ws, args.case, str(e))
    except (CK.CheckError, F.FactsError) as e:
        print(f"ascender sim check: {e}", file=sys.stderr)
        _stopped(ws, args.case, "sim check", str(e))
        return 2
    doc = res["doc"]
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True, default=str))
    else:
        sp, sc = doc["speed"], doc["scores"]
        print(f"wrote {res['check']} (pool {doc['pool_id']}, {doc['day']}; check "
              f"{doc['check_id']})")
        print(f"  ran BLIS {len(doc['seeds'])} times (seeds {', '.join(map(str, doc['seeds']))}): "
              f"{sp['requests']} simulated requests in {sp['seconds']:.0f} s")
        if res.get("lock"):
            print(f"  {res['lock']}")
        print(f"  compared {doc['windows']['scored']} windows of 5 minutes "
              f"({doc['windows']['warm_up']} warm-up windows not scored)")
        for k, m in doc["metrics"].items():
            if m.get("level") is None:
                why = m.get("why") or m.get("level_why")
                print(f"  {m['what']}: not scored ({why})")
                continue
            shape = (f"shape {m['shape']:.2f}" if m.get("shape") is not None
                     else f"shape not scored ({m.get('shape_why')})")
            print(f"  {m['what']}: level {m['level']:.0%} (simulated "
                  f"{'higher' if (m.get('bias') or 0) > 0 else 'lower'}), {shape}")
        if sc["level"] is not None:
            print(f"  scores: level {sc['level']:.0%} ({sc['level_measure']}), shape "
                  + (f"{sc['shape']:.2f} ({sc['shape_measure']})" if sc["shape"] is not None
                     else "not scored"))
        print(f"  outcome: {doc['outcome']}: {doc['why']}")
        asked = res.get("asked")
        if asked and asked.get("item"):
            verb = "asked you" if asked["state"] == "asked" else "still waits on you"
            print(f"  Ascender {verb}: inbox item {asked['item']} (answer `pass` or `fail`: "
                  f"ascender case supply {doc['case_id']} --key {asked['key']} --value pass "
                  "--who <your name>)")
        elif asked:
            print(f"  nobody was asked: {asked.get('why')}")
        print(f"  known gap: {doc['known_gaps'][0]}")
    return 0 if doc["outcome"] == "passed" else 1


def _cmd_prediction(args) -> int:
    import os
    import re
    from ascender.cases import store
    from ascender.recorder import cli as rcli
    from ascender.sim import prediction as P
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        if args.day is not None:
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", args.day):
                raise P.PredictionError(f"--day {args.day!r} is not a day (YYYY-MM-DD)")
            res = P.check(ws, args.case, day=args.day, by="ascender sim prediction",
                          source="agent")
            case = res.pop("case")
        else:
            case = store.LocalWorkQueue(ws).get(args.case)
            res = None
    except (OSError, ValueError, KeyError) as e:
        print(f"ascender sim prediction: {e}", file=sys.stderr)
        return 2
    pred = case.get("prediction")
    if not isinstance(pred, dict):
        print(f"ascender sim prediction: finding {args.case} kept no prediction (no finished "
              "`blis` run with a compare.json at its verdict)", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"prediction": pred, "check": res}, indent=2, sort_keys=True,
                         default=str))
        return 0
    print(f"prediction of {args.case} (kept on {pred.get('kept_on')}, from {pred.get('compare')})")
    print(f"  change: {pred.get('what') or pred.get('setting')}"
          + (f"; {pred['picked']}" if pred.get("picked") else ""))
    if not pred.get("checkable"):
        print(f"  not checked on the cluster: {pred.get('why')}")
        return 0
    for g in pred.get("goals") or []:
        ds = g.get("difference_share") or {}
        share = (f"{ds['value'] * 100:+.1f}% (from {ds.get('low', ds['value']) * 100:+.1f}% "
                 f"to {ds.get('high', ds['value']) * 100:+.1f}%)" if ds.get("value") is not None
                 else "no share")
        print(f"  goal {g.get('id')}: {g.get('before')} to {g.get('after')} {g.get('unit')} "
              f"in the twin, {share}")
    chk = pred.get("check") or {"state": "not checked yet",
                                "why": "the tick checks it once the change ships"}
    for line in P.lines(chk):
        print(f"  {line}")
    return 0


def _cmd_recheck(args) -> int:
    import os
    import signal
    from ascender import unattended
    from ascender.recorder import cli as rcli
    from ascender.sim import recheck as RC
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    if args.approve is not None:
        try:
            res = RC.approve(ws, args.approve, who=args.who, quote=args.quote, source="chat")
        except (RC.RecheckError, unattended.Refused) as e:
            print(f"ascender sim recheck: {e}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(res, indent=2, sort_keys=True, default=str))
        elif res["state"] == "already":
            print(f"already said yes (event {res['event']}); nothing new was written")
        else:
            print(f"recorded the yes on the new BLIS binary (event {res['event']}, recheck "
                  f"{res['summary']}). Question runs may use it now.")
        return 0
    if args.show:
        gate = RC.gate(ws)
        doc = RC.load_summary(ws)
        if args.json:
            print(json.dumps({"gate": gate, "summary": doc}, indent=2, sort_keys=True,
                             default=str))
            return 0
        print(f"where the BLIS move stands: {gate['state']}: {gate['why']}")
        for line in (doc or {}).get("lines") or []:
            print(line)
        return 0
    state: dict = {}

    def _stop(signum, frame):        # stop our own BLIS process, through its handle
        state["stopped"] = True
        r = state.get("runner")
        if r is not None:
            r.stop()

    old = {sig: signal.signal(sig, _stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        binary = _binary(args)
        if binary is None:
            raise RC.RecheckError(NO_ROOT)
        res = RC.run(ws, binary=binary, timeout=args.timeout, state=state)
    except (RC.RecheckError, F.FactsError) as e:
        print(f"ascender sim recheck: {e}", file=sys.stderr)
        return 2
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True, default=str))
    elif res["doc"] is None:
        print(res["why"])
    else:
        print(f"wrote {res['summary']}")
        for line in res["doc"]["lines"]:
            print(line)
    return 1 if res["state"] == "stopped" else 0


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
    words = ("build the pinned BLIS binary on this computer from the lock's commit (it "
             "clones or fetches the source, needs Go, and Go downloads its toolchain and "
             "modules), check its version and sha256 against the lock, and put it under "
             "blis_apparatus_root. Attended only. Does nothing when the binary is already "
             "there and right")
    i = sub.add_parser("install", help=words, description=words)
    i.add_argument("--root", default=None, metavar="DIR",
                   help="where the binary goes (DIR/<the lock's file>); default "
                        "blis_apparatus_root from the machine config")
    i.add_argument("--from-clone", default=None, metavar="PATH",
                   help="use this clone of the BLIS repo (fetching the pinned commit from its "
                        "origin if it lacks it); default Ascender's own bare clone under the "
                        "root, cloned from the lock's repo URL")
    i.add_argument("--go", default=None, metavar="PATH",
                   help="the go program to build with; default `go` on PATH")
    i.add_argument("--redo", action="store_true",
                   help="build it again even when the binary there passes the pin check")
    from ascender.sim import install as I
    i.add_argument("--timeout", type=float, default=I.BUILD_TIMEOUT,
                   help=f"seconds the Go build may take before it is stopped (default "
                        f"{I.BUILD_TIMEOUT})")
    i.add_argument("--json", action="store_true", help="print JSON")
    i.set_defaults(func=_cmd_install)
    t = sub.add_parser(
        "twin", help="build a finding's pool twin (the BLIS copy of its pool) from the config "
                     "saved on a day, in the finding's study folder; reads saved data only")
    t.add_argument("--case", required=True, metavar="ID", help="the finding (its ID or short ID)")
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
    tr.add_argument("--case", required=True, metavar="ID", help="the finding (its ID or short ID)")
    tr.add_argument("--day", required=True,
                    help="the problem's day (YYYY-MM-DD); its saved series are read")
    tr.add_argument("--busiest", type=cli_args.at_least(1), default=None, metavar="N",
                    help="keep only the N problem windows with the most requests (each with "
                         "its warm-up hour), to make the replay smaller")
    tr.add_argument("--max-requests", type=cli_args.at_least(1), default=None, metavar="M",
                    help="keep the busiest problem windows while the traffic stays at M "
                         "requests or fewer, so BLIS fits in memory")
    tr.add_argument("--workspace", default=None)
    tr.add_argument("--json", action="store_true", help="print JSON")
    tr.set_defaults(func=_cmd_traffic)
    from ascender.sim import blisrun as BR
    c = sub.add_parser(
        "check", help="run the finding's pool twin on its traffic in BLIS (5 seeds, one after "
                      "another, on this computer's CPU: no GPU, no money, no go needed) and "
                      "compare it with what was measured that day. Each run takes from "
                      "seconds to many minutes, by the requests in the span")
    c.add_argument("--case", required=True, metavar="ID", help="the finding (its ID or short ID)")
    c.add_argument("--binary", default=None,
                   help="the BLIS binary to run; default the lock's file under "
                        "blis_apparatus_root. Its sha256 must be the lock's")
    c.add_argument("--timeout", type=float, default=BR.TIMEOUT_S,
                   help=f"seconds one BLIS run may take before it is stopped (default "
                        f"{BR.TIMEOUT_S})")
    c.add_argument("--workspace", default=None)
    c.add_argument("--json", action="store_true", help="print JSON")
    c.set_defaults(func=_cmd_check)
    pr = sub.add_parser(
        "prediction", help="show the prediction a finding kept at its verdict, and its check "
                           "against the days after the change went live; reads saved data "
                           "only")
    pr.add_argument("--case", required=True, metavar="ID", help="the finding (its ID or short ID)")
    pr.add_argument("--day", default=None,
                    help="run the check as of this day (YYYY-MM-DD) first; the tick does this "
                         "every day for a shipped change")
    pr.add_argument("--workspace", default=None)
    pr.add_argument("--json", action="store_true", help="print JSON")
    pr.set_defaults(func=_cmd_prediction)
    words = ("after the owner moved the BLIS pin: rerun the check of every kept twin on the "
             "new binary, one at a time, and show how the level and shape scores changed per "
             "pool. It runs on this computer's CPU (no GPU, no money): each twin takes about "
             "as long as its first check, so many twins can take hours. Stop it any time "
             "(Ctrl-C) and run it again to go on. No question run uses the new binary until "
             "the owner says yes to what it shows (--approve)")
    rc = sub.add_parser("recheck", help=words, description=words)
    rc.add_argument("--binary", default=None,
                    help="the BLIS binary to run; default the lock's file under "
                         "blis_apparatus_root. Its sha256 must be the lock's")
    rc.add_argument("--timeout", type=float, default=BR.TIMEOUT_S,
                    help=f"seconds one BLIS run may take before it is stopped (default "
                         f"{BR.TIMEOUT_S})")
    rc.add_argument("--show", action="store_true",
                    help="run nothing: show where the move stands and the newest recheck")
    rc.add_argument("--approve", default=None, metavar="CODE",
                    help="record the owner's yes on the new binary, after they saw the "
                         "recheck: CODE is its short code. Only the owner gives it; refused "
                         "unattended")
    rc.add_argument("--who", default=None, help="with --approve: the owner's name")
    rc.add_argument("--quote", default=None,
                    help="with --approve: the owner's own words, with the short code")
    rc.add_argument("--workspace", default=None)
    rc.add_argument("--json", action="store_true", help="print JSON")
    rc.set_defaults(func=_cmd_recheck)
