"""BLIS adapter: the before/after run on a finding's pool twin (#209, phase 5).

Capability `blis`. One run is one process, `python -m ascender.sim.run
PREP`, that runs BLIS on the pool twin as it is (before) and with one
change (after), with the same seeds, one BLIS process at a time, and writes
`compare.json` (ascender/sim/run.py). Ascender runs the pinned `blis`
binary itself; there is no Nous and no agent in the run.

Request (experiment-request body; `capability: blis`):

  question, task_type, objective   as for every request
  locks          {} or {blis_binary_sha256: <the lock's sha256>}
  limits         {} (the seeds and each seed's timeout are fixed: see below)
  semantics:
    case         the finding's ID (material): its study holds the twin
    change       {setting, value, role?} (material): the one change. The
                 setting is one sim_check says yes to: a vLLM setting BLIS
                 models, a server count, or a router setting path
    workspace    the workspace folder (NOT material: where it is does not
                 change the run; the twin's files are copied into the
                 preparation, and their digests are material)

validate: the semantics; the pinned binary is there and its sha256 is the
lock's; BLIS's field list (`ascender sim facts`) is from that binary; the
finding is the one whose study this run is prepared in; the change is the
plan's (its setting is one the finding's rung 2 plan names in sim_check,
and its value is the plan's when the plan gives one: the plan's go covers
that change only); the finding's twin, its traffic and its check exist;
the check is current (made from the twin's files as they are now, with the
binary the lock pins now) and passed (by the owner's tolerance or the
owner's own answer); the run's output folder does not exist yet; and no
other BLIS run holds the workspace's lock. The runtime validates again at
launch, so a plan or pin that changed after the preparation stops it.

prepare: the before files (the twin as checked), the after files (the same
files with the change, ascender/sim/change.py), check.json and run.json, as
the preparation's input files (so their digests are material). Then `blis
run --check` on the after files: a refusal stops here, with BLIS's own
message. The cost estimate is computed here (ascender/sim/cost.py: the
traffic's requests, the seeds, two runs, the check's measured speed;
dollars 0) and goes in the material, so the approval is bound to it. So
does any warning for the value the run sets (outside the values BLIS was
tested on): Ascender copies it into the finding at the launch's ask
(stages.ask_launch), and the draft answer must carry it.

classify: compare.json written and exit 0 -> completed (`compared`);
a cancel and no compare.json -> cancelled; anything else -> failed, with
error.json's reason (BLIS failed, took too long, refused part of the twin,
or the lock was held). The exit code alone never makes a run completed.

cancel: the run has no native stop. Every process group of the engine and
its descendants gets SIGTERM, then SIGKILL after the grace, and the run
itself, on SIGTERM, kills the BLIS process it started through its own
handle. Nothing is stopped by name.

collect: for every goal of the pool, before, after and the difference
with its range (compare.json). compare.json and check.json are copied into
the study (`sim/<inv-id>/`), and the draft claims cite them: they are the
answer's "measured (sim)" evidence. A goal that gets worse is a side
effect, named in the collection and the answer.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .base import Adapter, AdapterContext, LaunchSpec, NativeState, Prepared

CAPABILITY = "blis"
COMPARED = "compared"
OUTPUT_PREFIX = "blis-"
#: The run module the supervisor starts.
RUN_MODULE = "ascender.sim.run"

BinaryProbe = Callable[[AdapterContext], Optional[Path]]


class BlisError(Exception):
    pass


def _same_files(before: Mapping[str, str], after: Mapping[str, str]) -> bool:
    """Whether the after-twin holds the same values as the before-twin (its
    YAML and JSON read, so a file written again with the same values is the
    same)."""
    import yaml
    if set(before) != set(after):
        return False
    for n, text in before.items():
        if text == after[n]:
            continue
        try:
            if list(yaml.safe_load_all(text)) != list(yaml.safe_load_all(after[n])):
                return False
        except yaml.YAMLError:
            return False
    return True


def _same_value(a: Any, b: Any) -> bool:
    """Whether two values of a setting are the same (as numbers when both
    read as numbers; else as text, case and outer spaces not counted)."""
    try:
        return float(str(a).strip()) == float(str(b).strip())
    except (TypeError, ValueError):
        return str(a).strip().strip("`'\"").lower() == str(b).strip().strip("`'\"").lower()


def _sem(request: Mapping[str, Any]) -> dict[str, Any]:
    return (request.get("body") or {}).get("semantics") or {}


def _load(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def default_binary(ctx: AdapterContext) -> Optional[Path]:
    """The pinned BLIS binary: the lock's file under blis_apparatus_root
    (the machine config). Reads files only."""
    from ascender.investigation import _config
    from ascender.investigation import upstreams as U
    try:
        machine = _config.load_machine_config()
    except _config.ConfigError:
        return None
    return U.blis_binary_path(machine.get("blis_apparatus_root"))


class BlisAdapter(Adapter):
    capability = CAPABILITY
    version = "blis-adapter-0.1.0"
    MATERIAL_FIELDS = ("case", "change")
    NON_MATERIAL_FIELDS = {"workspace": "where the workspace folder is: the twin's files are "
                                        "copied into the preparation, and their digests are "
                                        "material, so moving the workspace does not change "
                                        "the run"}

    def __init__(self, *, binary_probe: Optional[BinaryProbe] = None,
                 cancel_grace: float = 10.0):
        self.binary_probe = binary_probe or default_binary
        self.cancel_grace = cancel_grace

    # --- where things are ------------------------------------------------------

    @staticmethod
    def out_dir(ctx: AdapterContext) -> Path:
        return Path(ctx.runs_dir) / f"{OUTPUT_PREFIX}{ctx.prep_dir.name}"

    @staticmethod
    def _record_out(record: Mapping[str, Any]) -> Path:
        return Path((record.get("non_material") or {})["output_folder"])

    def _binary(self, ctx: AdapterContext) -> Optional[Path]:
        try:
            return self.binary_probe(ctx)
        except Exception:
            return None

    @staticmethod
    def _case(ws: Path, case_id: str) -> dict[str, Any]:
        from ascender.cases import store
        return store.LocalWorkQueue(ws).get(case_id)

    # --- versions ----------------------------------------------------------------

    def versions(self, ctx: AdapterContext) -> dict:
        from ascender.sim import facts as F
        pin = F.pin()
        return {"blis_ref": pin.get("ref"), "binary_sha256": (pin.get("binary") or {}).get(
            "sha256")}

    # --- validate ----------------------------------------------------------------

    @staticmethod
    def semantics_problems(request: Mapping[str, Any]) -> list[str]:
        sem = _sem(request)
        out = []
        if not (isinstance(sem.get("case"), str) and sem["case"].strip()):
            out.append("semantics.case: required, the finding's ID (its study holds the twin)")
        ch = sem.get("change")
        if not isinstance(ch, Mapping):
            out.append("semantics.change: required, {setting, value} (one change: the after "
                       "run's)")
        else:
            extra = sorted(set(ch) - {"setting", "value", "role"})
            if extra:
                out.append(f"semantics.change: unknown keys {extra} (only setting, value, role)")
            if not (isinstance(ch.get("setting"), str) and ch["setting"].strip()):
                out.append("semantics.change.setting: required")
            v = ch.get("value")
            if v is None or (isinstance(v, str) and not v.strip()) \
                    or isinstance(v, (dict, list)):
                out.append("semantics.change.value: required, one value (a number, text or "
                           "true/false)")
            if ch.get("role") is not None and ch["role"] not in ("prefill", "decode",
                                                                   "colocated"):
                out.append("semantics.change.role: prefill, decode or colocated")
        ws = sem.get("workspace")
        if not (isinstance(ws, str) and Path(ws).is_absolute()):
            out.append("semantics.workspace: required, the workspace folder (an absolute path)")
        elif not Path(ws).is_dir():
            out.append(f"semantics.workspace: {ws} is not a folder")
        return out

    @staticmethod
    def plan_problems(case: Mapping[str, Any], change: Mapping[str, Any]) -> list[str]:
        """Why the change is not the one the finding's plan names: the plan
        must be at rung 2, the setting one its sim_check says yes to, and the
        value the plan's when the plan gives one. [] = it is the plan's."""
        from ascender.investigation import sim_check as SC
        fields = ((case.get("plan") or {}).get("fields")) or {}
        cid = case.get("case_id")
        if fields.get("rung") != 2:
            return [f"finding {cid} has no rung 2 plan, so no simulator run is planned for it"]
        rows = [x for x in fields.get("sim_check") or []
                if isinstance(x, Mapping) and str(x.get("answer")) == "yes"]
        setting = str(change.get("setting") or "")
        want = SC._key(SC._split(setting)[0])
        hits = [x for x in rows if SC._key(SC._split(str(x.get("setting") or ""))[0]) == want]
        if not hits:
            names = ", ".join(repr(str(x.get("setting"))) for x in rows) or "none"
            return [f"semantics.change.setting {setting!r} is not a setting the finding's plan "
                    f"names in sim_check ({names}); the run tests the plan's change only, so "
                    "another setting needs a new plan"]
        values = []
        for x in hits:
            v = x.get("value")
            if v is None:
                v = SC._split(str(x.get("setting") or ""))[1]
            if v is not None:
                values.append(v)
        if values and not any(_same_value(change.get("value"), v) for v in values):
            return [f"semantics.change.value {change.get('value')!r} is not the value the "
                    f"finding's plan names for {setting} ({', '.join(map(repr, values))}); the "
                    "run tests the plan's change only, so another value needs a new plan"]
        return []

    @staticmethod
    def study_problems(ws: Path, case: Mapping[str, Any], ctx: AdapterContext) -> list[str]:
        """Why this run is not prepared in the finding's own study (the
        runtime's folder, ctx.runs_dir, is the study the run belongs to)."""
        from ascender.sim import twin as T
        sp = T.study_of(ws, case)
        here = Path(ctx.runs_dir)
        if sp is None or sp.resolve() != here.resolve():
            return [f"semantics.case: finding {case.get('case_id')}'s study is "
                    f"{sp if sp is not None else 'not known'}, and this run is prepared in "
                    f"{here}; a run is prepared in its own finding's study"]
        return []

    def _binary_problems(self, request: Mapping[str, Any], ctx: AdapterContext
                         ) -> tuple[list[str], Optional[Path]]:
        from ascender.sim import facts as F
        b = self._binary(ctx)
        if b is None:
            return ["no pinned BLIS binary: blis_apparatus_root is not in the machine config"], None
        out = list(F.binary_problems(b))
        locks = (request.get("body") or {}).get("locks") or {}
        want = str(locks.get("blis_binary_sha256") or "").split(":")[-1].lower()
        pin = str((F.pin().get("binary") or {}).get("sha256") or "")
        if want and want != pin:
            out.append(f"locks.blis_binary_sha256 {want[:12]} is not the BLIS binary the lock "
                       "pins; only the pinned build may run")
        extra = sorted(set(locks) - {"blis_binary_sha256"})
        if extra:
            out.append(f"locks: {extra} are not locks of a blis run (only blis_binary_sha256)")
        return out, b

    def twin_state(self, ws: Path, case_id: str) -> dict[str, Any]:
        """The finding's twin and check, read: {"problems", "case", "twin",
        "check", "traffic", "record"}. Reads files only."""
        from ascender.sim import check as CK, traffic as TR, twin as T
        out: dict[str, Any] = {"problems": [], "case": None, "twin": None, "check": None,
                               "traffic": None, "record": None}
        try:
            case = self._case(ws, case_id)
        except Exception as e:
            out["problems"].append(f"finding {case_id}: {e}")
            return out
        out["case"] = case
        twin = T.for_case(ws, case)
        if twin is None:
            out["problems"].append(f"{case_id} has no pool twin: `ascender sim twin --case "
                                   f"{case_id} --day D` builds it")
            return out
        out["twin"] = twin
        rec = _load(twin / T.RECORD)
        if not isinstance(rec, dict):
            out["problems"].append(f"the twin has no readable {T.RECORD}")
            return out
        out["record"] = rec
        if not (rec.get("check") or {}).get("valid"):
            out["problems"].append("BLIS did not accept the twin when it was built (twin.json "
                                   "`check`)")
        traffic = _load(twin / TR.RECORD)
        if not (twin / TR.TRAFFIC).is_file() or not isinstance(traffic, dict):
            out["problems"].append(f"the twin has no traffic: `ascender sim traffic --case "
                                   f"{case_id} --day {rec.get('day')}` builds it")
            return out
        out["traffic"] = traffic
        doc, why = CK.current(twin)
        if doc is None:
            out["problems"].append(f"the twin's check: {why}")
            return out
        out["check"] = doc
        now = CK.outcome(case, doc)
        if now["outcome"] != "passed":
            out["problems"].append(f"the twin's check did not pass ({now['outcome']}: "
                                   f"{now['why']}); a twin that does not match its day gives "
                                   "no what-if answer")
        return out

    def validate(self, request: dict, ctx: AdapterContext) -> list[str]:
        from ascender.investigation import sim_check as SC
        from ascender.sim import lock as LK
        out = self.semantics_problems(request)
        bad, _b = self._binary_problems(request, ctx)
        out += bad
        facts, why = SC.load_facts(SC.facts_file())
        if facts is None:
            out.append(f"BLIS's field list can't be used: {why}")
        if out:
            return out
        sem = _sem(request)
        ws = Path(sem["workspace"])
        st = self.twin_state(ws, str(sem["case"]))
        if st["case"] is not None:
            out += self.study_problems(ws, st["case"], ctx)
            out += self.plan_problems(st["case"], sem["change"])
        out += st["problems"]
        o = self.out_dir(ctx)
        if o.exists():
            out.append(f"the run's output folder {o} already exists; every run needs a fresh "
                       "one")
        held = LK.holder(ws)
        if held:
            out.append(f"another BLIS run holds the workspace's lock: {LK.words(held)}")
        return out

    # --- prepare -----------------------------------------------------------------

    def prepare(self, request: dict, ctx: AdapterContext) -> Prepared:
        from ascender import goals as G
        from ascender.investigation import sim_check as SC
        from ascender.sim import (blisrun as BR, change as CH, check as CK, compare as CP,
                                  cost as CO, facts as F, runcheck, run as RUN, traffic as TR,
                                  twin as T)
        from ..preparation import PrepareError
        sem = _sem(request)
        ws = Path(sem["workspace"])
        st = self.twin_state(ws, str(sem["case"]))
        bad = st["problems"]
        if st["case"] is not None:
            bad = (self.study_problems(ws, st["case"], ctx)
                   + self.plan_problems(st["case"], sem["change"]) + bad)
        if bad:
            raise PrepareError(bad)
        twin, rec, traffic, check, case = (st["twin"], st["record"], st["traffic"],
                                           st["check"], st["case"])
        facts, why = SC.load_facts(SC.facts_file())
        if facts is None:
            raise PrepareError(f"BLIS's field list can't be used: {why}")
        binary = self._binary(ctx)
        try:
            rname = CH.router_name((twin / T.SCENARIO).read_text(encoding="utf-8"))
            names = [T.SCENARIO, rname, T.FLAGS, TR.TRAFFIC]
            before = {n: (twin / n).read_text(encoding="utf-8") for n in names}
            after, what = CH.apply(before, dict(sem["change"]), facts=facts, record=rec)
        except (OSError, CH.ChangeError, ValueError) as e:
            raise PrepareError(f"the change can't be written into the twin: {e}") from None
        if _same_files(before, after):
            raise PrepareError("the change leaves the twin as it is (the twin already has that "
                               "value), so before and after would be the same run")
        try:
            with tempfile.TemporaryDirectory(prefix="ascender-blis-after-") as td:
                for n, text in after.items():
                    (Path(td) / n).write_text(text, encoding="utf-8")
                res = runcheck.run_check(Path(binary), Path(td), T.SCENARIO,  # type: ignore
                                         flags=json.loads(after[T.FLAGS]))
        except (F.FactsError, OSError, ValueError) as e:
            raise PrepareError(f"`blis run --check` did not run on the after-twin: {e}") from None
        if not res["valid"]:
            msg = "; ".join(res["refusals"]) or "no message"
            how = "refuses" if res["exit"] == 1 else "could not run on"
            raise PrepareError(f"`blis run --check` {how} the twin with {what['what']} (exit "
                               f"{res['exit']}): {msg}")
        warnings = []
        f = SC.find_field(SC._split(str(sem["change"]["setting"]))[0], facts)
        if f is not None:
            w = SC.outside_tested(what.get("value"), f.get("value_classes"))
            if w:
                warnings.append(f"{w}, so BLIS's answer for it is less sure")
        day = str(rec.get("day"))
        wins = [w for w in CK.windows_of(traffic, day) if not w["warm_up"]]
        objective, _digest = G.objective_doc(ws)
        specs = CP.goal_specs(objective, str(case["pool_id"]),
                              pd="prefill" in (rec.get("servers") or {}))
        seeds = list(BR.SEEDS)
        est = CO.for_twin(traffic, check, len(seeds))
        pin = F.pin()
        out = self.out_dir(ctx)
        run = {"schema": RUN.SCHEMA, "case_id": case["case_id"], "pool_id": case["pool_id"],
               "day": day, "workspace": str(ws), "out": str(out), "binary": str(binary),
               "blis": {"ref": pin.get("ref"), "commit": pin.get("commit"),
                        "binary_sha256": (pin.get("binary") or {}).get("sha256")},
               "seeds": seeds, "horizon_us": BR.horizon_us(CK.traffic_end_us(traffic)),
               "timeout_s": BR.TIMEOUT_S,
               "t0": TR._at(day, str((traffic.get("span") or {}).get("start"))),
               "windows": [{"start": w["start"], "end": w["end"], "hhmm": w["hhmm"]}
                           for w in wins],
               "flags": {RUN.BEFORE: json.loads(before[T.FLAGS]),
                         RUN.AFTER: json.loads(after[T.FLAGS])},
               "change": what,
               "check": {"check_id": check.get("check_id"), "outcome": "passed",
                         "by": CK.outcome(case, check).get("by"),
                         "scores": {k: check.get("scores", {}).get(k)
                                    for k in ("level", "level_measure", "shape",
                                              "shape_measure")}},
               "goals": specs, "warnings": warnings,
               "known_gaps": list(check.get("known_gaps") or []),
               "after_check": {"warnings": res.get("warnings") or []},
               "cost_estimate": est}
        files = {RUN.RUN_FILE: (json.dumps(run, indent=1, sort_keys=True) + "\n").encode(),
                 RUN.CHECK_COPY: (twin / CK.CHECK).read_bytes()}
        for side_name, side in ((RUN.BEFORE, before), (RUN.AFTER, after)):
            for n, text in side.items():
                files[f"{side_name}/{n}"] = text.encode("utf-8")
        from ascender.investigation import _module
        known = [s for s in specs if not s.get("why")]
        return Prepared(
            material={"engine": "blis", "blis": run["blis"], "change": what,
                      "check_id": check.get("check_id"), "seeds": seeds,
                      "goals": [s.get("id") for s in specs], "cost_estimate": est,
                      "warnings": warnings},
            # abspath: the spelling a child process sees too, so the argv in
            # the digest is the same when the launch prepares it again.
            argv=[os.path.abspath(sys.executable), "-m", RUN_MODULE, str(ctx.prep_dir)],
            files=files,
            cwd=str(ctx.runs_dir),
            env_set={"PYTHONPATH": str(_module.ROOT)},
            limits=[{"name": "seeds", "value": len(seeds), "enforced_by": "engine"},
                    {"name": "seed_timeout_s", "value": BR.TIMEOUT_S, "enforced_by": "engine",
                     "note": "each BLIS process is stopped, through its own handle, after "
                             "this many seconds"},
                    {"name": "blis_processes_at_once", "value": 1, "enforced_by": "engine",
                     "note": "one seed after another, and the workspace's BLIS lock"}],
            defaults=[{"field": "seeds", "value": seeds,
                       "reason": "the check's seeds (blisrun.SEEDS), the same before and after"}],
            expected_artifacts=[{"kind": "blis-run-dir", "location": str(out)},
                                {"kind": "blis-compare", "location": str(out / "compare.json")}],
            non_material={"output_folder": str(out), "workspace": str(ws),
                          "blis_binary": str(binary)},
            native_run_id=f"{OUTPUT_PREFIX}{ctx.prep_dir.name}",
            summary=[f"the change: {what['what']}",
                     f"the twin of {case['pool_id']} on {day}, its check {check.get('check_id')} "
                     "passed",
                     f"before and after with seeds {', '.join(map(str, seeds))}, one BLIS "
                     "process at a time",
                     f"goals compared: {len(known)} of {len(specs)}",
                     f"cost: {CO.text(est)}"] + [f"warning: {w}" for w in warnings],
        )

    def execute(self, record: dict, ctx: AdapterContext) -> LaunchSpec:
        argv = list(record["argv"])
        if argv[1:3] != ["-m", RUN_MODULE]:
            raise BlisError("prepared argv is not the before/after run")
        return LaunchSpec(argv=argv, cwd=record["cwd"], env_set=dict(record["env_set"]),
                          native_run_id=record.get("native_run_id"))

    # --- native evidence -------------------------------------------------------------

    def evidence(self, invocation: dict, record: dict, ctx: AdapterContext) -> list[dict]:
        out = Adapter.evidence(self, invocation, record, ctx)
        try:
            o = self._record_out(record)
        except (KeyError, TypeError):
            return out
        have = {a["location"] for a in out}
        for kind, name in (("blis-error", "error.json"), ("blis-check", "check.json")):
            p = o / name
            if p.is_file() and str(p) not in have:
                out.append({"kind": kind, "location": str(p)})
        return out

    def classify(self, invocation: dict, record: dict, ctx: AdapterContext) -> NativeState:
        from ascender.sim import compare as CP, run as RUN
        o = self._record_out(record)
        ev = self.evidence(invocation, record, ctx)
        cancel = invocation.get("cancel_requested_at") is not None
        rc = invocation.get("exit_code")
        rc_s = rc if rc is not None else "unknown"
        doc = _load(o / CP.FILE)
        err = _load(o / RUN.ERROR_FILE)
        warnings = []
        if isinstance(doc, dict) and doc.get("schema") == CP.SCHEMA:
            if rc not in (0, None):
                return NativeState("failed", None, evidence=ev,
                                   reason=f"compare.json is written but the run exited {rc}")
            if rc is None:
                warnings.append("exit code unknown (supervisor lost); classified from "
                                "compare.json")
            if cancel:
                warnings.append("a cancel was requested but the run finished first")
            return NativeState("completed", COMPARED, evidence=ev, warnings=warnings)
        why = (err or {}).get("why") if isinstance(err, dict) else None
        if cancel:
            return NativeState("cancelled", None, evidence=ev,
                               reason=f"stopped after a cancel request (exit {rc_s})"
                                      + (f": {why}" if why else ""))
        if why:
            return NativeState("failed", None, evidence=ev, reason=str(why))
        if isinstance(rc, int) and rc < 0:
            return NativeState("failed", None, evidence=ev,
                               reason=f"killed by signal {-rc} with no cancel request")
        return NativeState("failed", None, evidence=ev,
                           reason=f"the run exited {rc_s} and wrote no compare.json")

    # --- cancel ------------------------------------------------------------------------

    def cancel(self, invocation: dict, record: dict, ctx: AdapterContext, *,
               interrupt: bool = False) -> dict:
        res = dict(self.stop_process_tree(invocation, grace=self.cancel_grace))
        res["note"] = ("the before/after run has no native stop: the process group of the run "
                       "(and of anything it started) was signalled, and the run stops the BLIS "
                       "process it started through its own handle. No compare.json is "
                       "written.")
        if interrupt:
            res["note"] += " --interrupt has no separate meaning for this capability."
        return res

    # --- collect -------------------------------------------------------------------------

    def _study(self, record: Mapping[str, Any], ctx: AdapterContext) -> Optional[Path]:
        st = getattr(ctx, "study", None)
        if st is not None and Path(st).is_dir():
            return Path(st)
        from ascender.sim import twin as T
        nm = record.get("non_material") or {}
        sem = ((record.get("material") or {}).get("request") or {}).get("semantics") or {}
        try:
            case = self._case(Path(nm["workspace"]), str(sem.get("case")))
        except Exception:
            return None
        return T.study_of(Path(nm["workspace"]), case)

    @staticmethod
    def claims(doc: Mapping[str, Any], check: Mapping[str, Any], rel_cmp: str,
               rel_check: str) -> list[dict[str, Any]]:
        """Draft claims: each goal's before, after and difference, and the
        check's level score. Evidence: the copies in the study."""
        ch = (doc.get("change") or {}).get("what") or "the change"
        cond = (f"pool twin of {doc.get('pool_id')} on {doc.get('day')}, BLIS "
                f"{(doc.get('blis') or {}).get('ref')}, seeds "
                f"{', '.join(map(str, doc.get('seeds') or []))}, measured (sim)")
        out = []
        for g in doc.get("goals") or []:
            if not g.get("known"):
                continue
            gid = str(g.get("id"))
            for part, words in (("before", "before"), ("after", f"after: {ch}"),
                                ("difference", f"after minus before: {ch}")):
                v = (g.get(part) or {}).get("value")
                if v is None:
                    continue
                out.append({"id": f"sim-{gid}-{part}",
                            "metric": f"goal {gid} ({g.get('metric')}), {g.get('unit')}",
                            "value": v, "condition": f"{words}; median over the seeds; {cond}",
                            "evidence": rel_cmp})
        lv = (check.get("scores") or {}).get("level")
        if isinstance(lv, (int, float)):
            out.append({"id": "sim-check-level",
                        "metric": "the twin's check: level (median error, worst measure)",
                        "value": lv, "condition": f"the twin replayed against its day; {cond}",
                        "evidence": rel_check})
        return out

    def collect(self, invocation: dict, record: dict, ctx: AdapterContext) -> dict:
        from ascender.sim import compare as CP, run as RUN
        ns = self.classify(invocation, record, ctx)
        o = self._record_out(record)
        base = {"capability": CAPABILITY, "native": ns.as_dict(), "output_folder": str(o),
                "spend": {"reported_usd": 0.0, "completeness": "complete",
                          "source": "BLIS runs on this computer's CPU: no GPU, no money"}}
        if ns.state != "completed":
            return dict(base, state="unavailable", reason=ns.reason or ns.state,
                        outcome={"classification": "unavailable",
                                 "reason": f"the run did not finish: {ns.reason or ns.state}"})
        doc = _load(o / CP.FILE)
        check = _load(o / RUN.CHECK_COPY)
        check = check if isinstance(check, dict) else {}
        study = self._study(record, ctx)
        rel_cmp = rel_check = None
        notes = []
        if study is not None:
            inv = str(invocation.get("inv_id") or o.name)
            dst = study / "sim" / inv
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(o / CP.FILE, dst / CP.FILE)
            if (o / RUN.CHECK_COPY).is_file():
                shutil.copyfile(o / RUN.CHECK_COPY, dst / RUN.CHECK_COPY)
            rel_cmp = f"sim/{inv}/{CP.FILE}"
            rel_check = f"sim/{inv}/{RUN.CHECK_COPY}"
            notes.append(f"copied compare.json and check.json into {dst}: cite them as the "
                         "answer's measured (sim) evidence")
        else:
            notes.append("the finding's study was not found, so compare.json and check.json "
                         "were not copied; cite them from the run's output folder")
        claims = self.claims(doc, check, rel_cmp or str(o / CP.FILE),
                             rel_check or str(o / RUN.CHECK_COPY))
        effects = list(doc.get("side_effects") or [])
        lims = [{"source": "blis", "text": t} for t in doc.get("known_gaps") or []]
        lims += [{"source": "sim_check", "text": t} for t in doc.get("warnings") or []]
        lims.append({"source": "adapter", "text": "the numbers are the pool twin's, simulated "
                     "by BLIS on the problem's day; they are measured (sim), not measured on "
                     "the cluster"})
        not_known = [f"goal {g.get('id')}: {g.get('why')}" for g in doc.get("goals") or []
                     if not g.get("known")]
        expl = (f"before/after on {sum(1 for g in doc.get('goals') or [] if g.get('known'))} "
                f"goal(s) with {(doc.get('change') or {}).get('what')}"
                + (f"; side effects: {'; '.join(effects)}" if effects else
                   "; no goal gets worse"))
        return dict(base, state="collected", partial=False, claims=claims,
                    side_effects=effects, not_known=not_known, compare=rel_cmp,
                    check=rel_check, limitations=lims, notes=notes,
                    outcome={"classification": "other", "reason": expl},
                    goals=doc.get("goals"), measures=doc.get("measures"))
