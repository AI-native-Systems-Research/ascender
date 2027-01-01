"""BLIS adapter: the before/after run on a finding's pool twin (#209, phase 5).

Capability `blis`. One run is one process, `python -m ascender.sim.run
PREP`, that runs BLIS on the pool twin as it is (before) and with one
change (after), with the same seeds, one BLIS process at a time, and writes
`compare.json` (ascender/sim/run.py). Ascender runs the pinned `blis`
binary itself; there is no agent in the run.

Request (experiment-request body; `capability: blis`):

  question, task_type, objective   as for every request
  locks          {} or {blis_binary_sha256: <the lock's sha256>}
  limits         {} (the seeds and each seed's timeout are fixed: see below)
  semantics:
    case         the finding's ID (material): its study holds the twin
    change       {setting, value, role?} (material): the one change. The
                 setting is one sim_check says yes to: a vLLM setting BLIS
                 models, a server count, or a router setting path.
                 Or {setting, values: [...], role?}: a sweep (#209, phase
                 6, "what value is best?"), for a vLLM setting the plan
                 names with no value: each value one of the candidates the
                 plan lists for it (ascender/sim/candidates.py)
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
owner's own answer); after the owner moved the BLIS pin, the recheck was
shown to them and they said yes (ascender/sim/recheck.py gate); the run's
output folder does not exist yet; and no other BLIS run holds the
workspace's lock. The runtime validates again at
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

**A sweep** (#209, phase 6). When the plan's sim_check row names a vLLM
setting with no value, record_plan lists up to 5 candidate values for it
from the ranges BLIS tested (the plan's `sim_candidates`; ascender/sim/
candidates.py), and the run may try them all: `change.values`. The plan's
go covers those values only. prepare reads the twin's current value of the
setting (the before run: so at most 6 values are compared), writes one
after-twin per other value (`after-1/`, ...; a value the twin already has
is the before run), each with its Deployment named apart so each Result
has its own name, and runs `blis run --check` on each: a value BLIS
refuses is left out, with BLIS's message (all refused: prepare stops). The
cost covers every run (1 + the values). Each value outside the tested
ones carries its warning, and the material's warnings carry front.NOTE:
`blis front`'s scores only rank the values tried in this run, and the answer must say
so. It is still one launch and one run (the standing rule's one simulator
run per finding). The run feeds the first seed's Result of each value to
`blis front`, and compare.json holds every candidate's before/after, the
front and the best value for the finding's goal (ascender/sim/run.py).

**Capacity questions** (#209, phase 7; ascender/sim/capacity.py). The
change's setting may also be:

  load xk           {setting: "load", values: [k, ...]} (the plan's
                    candidate loads, 1.2, 1.5 and 2 when it names no k) or
                    {setting: "load", value: k} (the plan's k). prepare writes
                    one after-twin per k (`after-1/`, ...): the twin's traffic
                    with every window's requests times k, whole requests, the
                    sizes kept. The scenario is not changed, so there is no
                    `blis run --check` of its own. Every run gets `--detectors
                    settle`. The cost counts each run's own requests. The
                    answer is the first k where a goal met today is missed or
                    the twin overloads (compare.json `limit`).
  one server fewer  {setting: "one decode server fewer", role?} (no value):
  or more           the instance flag one down or up, checked with `blis run
                    --check`. Before and after both run on the day's busiest
                    5-minute window only, with its warm-up hour: its traffic
                    is built from the saved series as the twin's is
                    (traffic.day_peak). When the whole day can't be read, it
                    is the busiest of the problem's windows (the twin's
                    traffic trimmed to it). The cost counts those requests.

Each answer's caveats are the run's `warnings` (the material's), so the
draft answer must carry them word for word: the twin was checked at today's
load only (load xk); only one window ran, which one, and whether the twin's
check covered it or the day's peak could not be read (a server step); and,
for both, that the run used one saved day's traffic, so an answer that the
pool has room is safe for that day's traffic only (day_gap; #487).

Both are bound to the plan as any change is: the setting is one the plan's
sim_check row names (matched by sim_check.covers, so "load xk" is
"load"; a server step's side is part of it, and a row that names no side
covers the step on either side, given by the name or `role`), and a k the
plan names is the one the run sets. Each is one launch and one run.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender.sim import candidates as CA

from .base import Adapter, AdapterContext, LaunchSpec, NativeState, Prepared

CAPABILITY = "blis"
COMPARED = "compared"
OUTPUT_PREFIX = "blis-"
#: The run module the supervisor starts.
RUN_MODULE = "ascender.sim.run"

BinaryProbe = Callable[[AdapterContext], Optional[Path]]
#: What a load xk answer can't stand on (#209, phase 7): it goes in the
#: run's warnings (the material's), so the draft answer must carry it.
LOAD_GAP = ("the twin's check compared it with today's load only: no measured day had the "
            "higher loads, so the answers for k above 1 are the twin's, not checked against "
            "the cluster")


def day_gap(day: str) -> str:
    """What a capacity answer (load xk, one server fewer or more) can't
    stand on: it ran one saved day's traffic, the finding's own (#487). It
    goes in the run's warnings, so the draft answer must carry it."""
    return (f"the run used the traffic of {day} only, the finding's own day: an answer that "
            "the pool has room is safe for that day's traffic, not for a busier day")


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


def _same_load(setting: str, a: Any, b: Any) -> bool:
    """Whether two loads' k are the same, for load xk ("x1.5" is 1.5)."""
    from ascender.investigation import sim_check as SC
    cap = SC.capacity(SC._split(str(setting))[0])
    if cap is None or cap["kind"] != "load":
        return False
    ka, kb = SC.load_k(a), SC.load_k(b)
    return ka is not None and ka == kb


def _sem(request: Mapping[str, Any]) -> dict[str, Any]:
    return (request.get("body") or {}).get("semantics") or {}


def _load(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def plan_candidates(case: Mapping[str, Any], setting: str) -> dict[str, Any]:
    """The candidate values the finding's plan lists for a setting (the
    plan's `sim_candidates`, written by stages.record_plan), or
    {"values": [], "why"} when it lists none."""
    from ascender.investigation import sim_check as SC
    want = SC.setting_key(str(setting))
    got = ((case.get("plan") or {}).get("sim_candidates")) or {}
    for k, v in got.items():
        if SC.setting_key(str(k)) == want and isinstance(v, Mapping):
            return dict(v)
    return {"values": [], "why": "the plan was recorded with no candidate values for it "
                                 "(record the plan again, or name the value)"}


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
        return {"blis_ref": pin.get("ref"), "binary_sha256": F.pinned_sha256(pin) or None}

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
            extra = sorted(set(ch) - {"setting", "value", "values", "role"})
            if extra:
                out.append(f"semantics.change: unknown keys {extra} (only setting, value, "
                           "values, role)")
            if not (isinstance(ch.get("setting"), str) and ch["setting"].strip()):
                out.append("semantics.change.setting: required")
            from ascender.investigation import sim_check as SC
            cap = SC.capacity(SC._split(str(ch.get("setting") or ""))[0])
            step = cap is not None and cap["kind"] == "server-step"
            load = cap is not None and cap["kind"] == "load"
            if step and "values" in ch:
                out.append(f"semantics.change.values: {ch.get('setting')} is one server, not "
                           "a list of values")

            def bad(v: Any) -> bool:
                return v is None or (isinstance(v, str) and not v.strip()) \
                    or isinstance(v, (dict, list))
            if "values" in ch:
                vs = ch.get("values")
                if "value" in ch:
                    out.append("semantics.change: give value (one change) or values (a sweep), "
                               "not both")
                elif not isinstance(vs, list) or not vs or any(bad(v) for v in vs):
                    out.append("semantics.change.values: a list of one or more values (each a "
                               "number, text or true/false): the plan's candidate values")
                elif len(vs) > CA.PICK:
                    out.append(f"semantics.change.values: at most {CA.PICK} values (with the "
                               f"twin's current value, {CA.LIMIT} are compared)")
            elif step:
                if not bad(ch.get("value")):
                    out.append(f"semantics.change.value: {ch.get('setting')} takes no value "
                               "(it is one server, from the twin's count)")
            elif bad(ch.get("value")):
                out.append("semantics.change.value: required, one value (a number, text or "
                           "true/false)")
            if load:
                for v in (ch.get("values") if isinstance(ch.get("values"), list)
                          else [ch.get("value")]):
                    if v is not None and SC.load_k(v) is None:
                        out.append(f"semantics.change: a load's k is a number above 0, not "
                                   f"{v!r}")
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
        value the plan's when the plan gives one. When the plan names no
        value, each value (one, or a sweep's) must be among the plan's
        candidate values (`sim_candidates`); with none (a server count, a
        router setting, a setting BLIS lists no tested values for) the run
        is refused: the lead or the plan must name the value. One server
        fewer or more takes no value. [] = it is the plan's."""
        from ascender.investigation import sim_check as SC
        fields = ((case.get("plan") or {}).get("fields")) or {}
        cid = case.get("case_id")
        if fields.get("rung") != 2:
            return [f"finding {cid} has no rung 2 plan, so no simulator run is planned for it"]
        rows = [x for x in fields.get("sim_check") or []
                if isinstance(x, Mapping) and str(x.get("answer")) == "yes"]
        setting = str(change.get("setting") or "")
        hits = [x for x in rows
                if SC.covers(str(x.get("setting") or ""), setting, row_role=x.get("role"),
                             change_role=change.get("role"))]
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
        if "values" in change:
            if values:
                return [f"semantics.change.values: the finding's plan names the value for "
                        f"{setting} ({', '.join(map(repr, values))}), so the run tests that "
                        "value (change.value), not a sweep"]
            cands = plan_candidates(case, setting)
            if not cands.get("values"):
                return [f"semantics.change.values: the finding's plan lists no candidate values "
                        f"for {setting}: {cands.get('why') or 'none were picked'}"]
            off = [v for v in change.get("values") or []
                   if not any(_same_value(v, c) or _same_load(setting, v, c)
                              for c in cands["values"])]
            if off:
                return [f"semantics.change.values {', '.join(map(repr, off))} "
                        f"{'is' if len(off) == 1 else 'are'} not among the candidate values the "
                        f"finding's plan lists for {setting} ({CA.words(cands['values'])}); the "
                        "run tests the plan's values only"]
            return []
        if values:
            if not any(_same_value(change.get("value"), v)
                       or _same_load(setting, change.get("value"), v) for v in values):
                return [f"semantics.change.value {change.get('value')!r} is not the value the "
                        f"finding's plan names for {setting} ({', '.join(map(repr, values))});"
                        " the run tests the plan's change only, so another value needs a new "
                        "plan"]
            return []
        cap = SC.capacity(SC._split(setting)[0])
        if cap is not None and cap["kind"] == "server-step":
            return []       # one server fewer or more takes no value (the twin's count)
        # The plan names no value: one value must be one of the plan's
        # candidate values, as a sweep's are (a vLLM setting's tested values,
        # or the default loads). With none, nothing says which value the
        # plan's go covers.
        cands = plan_candidates(case, setting)
        v = change.get("value")
        if not cands.get("values"):
            why = cands.get("why") or "none were picked"
            return [f"semantics.change.value: the finding's plan names no value for {setting} "
                    f"and lists no candidate values for it ({why}); the lead or the plan must "
                    "name the value, so the plan's go covers it"]
        if not any(_same_value(v, c) or _same_load(setting, v, c) for c in cands["values"]):
            return [f"semantics.change.value {v!r} is not among the candidate values the "
                    f"finding's plan lists for {setting} ({CA.words(cands['values'])}); the "
                    "run tests the plan's values only"]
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
            return ["no pinned BLIS binary: blis_apparatus_root is not in the machine config "
                    "(set it, then `ascender sim install` builds the binary)"], None
        out = list(F.binary_problems(b))
        locks = (request.get("body") or {}).get("locks") or {}
        want = str(locks.get("blis_binary_sha256") or "").split(":")[-1].lower()
        pin = F.pinned_sha256()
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
        from ascender.sim import recheck as RC
        gate = RC.gate(ws)
        if gate["state"] != "ok":
            out["problems"].append(gate["why"])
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
        day = (case.get("baseline") or {}).get("snapshot_id")
        if rec.get("day") != day:
            # Plan decision 3: the run predicts on the problem's day's twin.
            out["problems"].append(f"the twin was built for {rec.get('day')}, and the "
                                   f"finding's problem day is {day}: `ascender sim twin --case "
                                   f"{case_id} --day {day}` builds it again")
            return out
        if not (rec.get("check") or {}).get("valid"):
            out["problems"].append("BLIS did not accept the twin when it was built (twin.json "
                                   "`check`)")
        traffic = _load(twin / TR.RECORD)
        if not (twin / TR.TRAFFIC).is_file() or not isinstance(traffic, dict) \
                or traffic.get("day") != day:
            out["problems"].append(f"the twin has no traffic of {day}: `ascender sim traffic "
                                   f"--case {case_id} --day {day}` builds it")
            return out
        out["traffic"] = traffic
        doc, why = CK.current(twin, day=day)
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
                                  cost as CO, facts as F, run as RUN, traffic as TR, twin as T)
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
        except (OSError, CH.ChangeError, ValueError) as e:
            raise PrepareError(f"the change can't be written into the twin: {e}") from None
        from ascender.sim import capacity as CAP
        cap = SC.capacity(SC._split(str(sem["change"].get("setting") or ""))[0])
        day = str(rec.get("day"))
        wins = [w for w in CK.windows_of(traffic, day) if not w["warm_up"]]
        seeds = list(BR.SEEDS)
        horizon = BR.horizon_us(CK.traffic_end_us(traffic))
        gaps = list(check.get("known_gaps") or [])
        sweep = load = busy = est = run_traffic = None
        extra_flags: dict[str, Any] = {}
        if cap is not None and cap["kind"] == "load":
            sides, what, warnings, load, checks = self._load_sides(before, dict(sem["change"]),
                                                                   case)
            extra_flags = dict(CAP.DETECTOR_FLAGS)
            est = CO.for_twin(traffic, check, len(seeds), per_run=[
                load["requests"]] + [p["requests"] for p in load["points"]],
                which="today's load and k = " + ", ".join(f"{p['value']:g}"
                                                          for p in load["points"]))
            # A warning, not only a known gap: the draft answer must carry it.
            warnings = [LOAD_GAP] + list(warnings) + [day_gap(day)]
        elif cap is not None:
            before, sides, what, warnings, checks, busy, run_traffic = self._step_sides(
                before, dict(sem["change"]), traffic, ws=ws, case_id=str(case["case_id"]),
                facts=facts, record=rec, binary=Path(binary))  # type: ignore[arg-type]
            warnings = list(warnings) + [day_gap(day)]
            wins = [w for w in CK.windows_of(run_traffic, day) if w["hhmm"] == busy["start"]
                    and not w["warm_up"]]
            horizon = BR.horizon_us(busy["end_us"])
            est = CO.for_twin(traffic, check, len(seeds), requests=busy["kept_requests"],
                              which="before and after, on the busiest window and its warm-up")
        elif "values" in sem["change"]:
            sides, what, warnings, sweep, checks = self._sweep_sides(
                before, dict(sem["change"]), case, facts=facts, record=rec,
                binary=Path(binary))  # type: ignore[arg-type]
        else:
            sides, what, warnings, checks = self._one_side(
                before, dict(sem["change"]), facts=facts, record=rec,
                binary=Path(binary))  # type: ignore[arg-type]
        if est is None:
            est = CO.for_twin(traffic, check, len(seeds), runs=1 + len(sides))
        objective, _digest = G.objective_doc(ws)
        specs = CP.goal_specs(objective, str(case["pool_id"]),
                              pd="prefill" in (rec.get("servers") or {}))
        pin = F.pin()
        out = self.out_dir(ctx)
        run = {"schema": RUN.SCHEMA, "case_id": case["case_id"], "pool_id": case["pool_id"],
               "day": day, "workspace": str(ws), "out": str(out), "binary": str(binary),
               "blis": {"ref": pin.get("ref"), "commit": pin.get("commit"),
                        "binary_sha256": F.pinned_sha256(pin) or None},
               "seeds": seeds, "horizon_us": horizon,
               "timeout_s": BR.TIMEOUT_S,
               "t0": TR._at(day, str(((run_traffic if busy is not None else traffic)
                                      .get("span") or {}).get("start"))),
               "windows": [{"start": w["start"], "end": w["end"], "hhmm": w["hhmm"]}
                           for w in wins],
               "flags": {RUN.BEFORE: {**json.loads(before[T.FLAGS]), **extra_flags},
                         **{d: {**json.loads(f[T.FLAGS]), **extra_flags}
                            for d, f in sides.items()}},
               "change": what,
               "check": {"check_id": check.get("check_id"), "outcome": "passed",
                         "by": CK.outcome(case, check).get("by"),
                         "scores": {k: check.get("scores", {}).get(k)
                                    for k in ("level", "level_measure", "shape",
                                              "shape_measure")}},
               "goals": specs, "warnings": warnings,
               "missed_that_day": TR.missed_that_day(ws, day, str(case["pool_id"])),
               "known_gaps": gaps,
               "after_check": checks,
               "cost_estimate": est,
               **({"sweep": sweep} if sweep is not None else {}),
               **({"load": load} if load is not None else {}),
               **({"busiest": busy,
                   "windows_how": busy["how"] + "; a request counts in the window it "
                                                "arrived in"}
                  if busy is not None else {})}
        files = {RUN.RUN_FILE: (json.dumps(run, indent=1, sort_keys=True) + "\n").encode(),
                 RUN.CHECK_COPY: (twin / CK.CHECK).read_bytes()}
        for side_name, side in ((RUN.BEFORE, before), *sides.items()):
            for n, text in side.items():
                files[f"{side_name}/{n}"] = text.encode("utf-8")
        from ascender.investigation import _module
        known = [s for s in specs if not s.get("why")]
        if load is not None:
            how = [f"load xk: {what['what']}",
                   f"the twin of {case['pool_id']} on {day}, its check {check.get('check_id')} "
                   "passed",
                   f"today's load, then each k, with seeds {', '.join(map(str, seeds))} and "
                   "BLIS's settle detector, one BLIS process at a time; the answer is the first "
                   "k where a goal met today is missed or the twin overloads"]
            how += [f"left out: k = {x['value']!r}: {x['why']}" for x in load["left_out"]]
        elif sweep is None:
            how = [f"the change: {what['what']}",
                   f"the twin of {case['pool_id']} on {day}, its check {check.get('check_id')} "
                   "passed",
                   f"before and after with seeds {', '.join(map(str, seeds))}, one BLIS "
                   "process at a time"]
        else:
            how = [f"a sweep: {what['what']}",
                   f"the twin of {case['pool_id']} on {day}, its check {check.get('check_id')} "
                   "passed",
                   f"the twin as it is ({sweep['current']['words']}), then each value, with "
                   f"seeds {', '.join(map(str, seeds))}, one BLIS process at a time; then "
                   "`blis front` on the values, and the best value for goal "
                   f"{sweep.get('goal_id') or '(none named)'}"]
            how += [f"left out: {x['value']!r}: {x['why']}" for x in sweep["left_out"]]
        return Prepared(
            material={"engine": "blis", "blis": run["blis"], "change": what,
                      "check_id": check.get("check_id"), "seeds": seeds,
                      "goals": [s.get("id") for s in specs], "cost_estimate": est,
                      "warnings": warnings,
                      **({"load": {"values": [p["value"] for p in load["points"]],
                                   "detector": CAP.DETECTOR, "left_out": load["left_out"]}}
                         if load is not None else {}),
                      **({"busiest": {k: busy[k] for k in ("start", "end", "from",
                                                           "requests", "kept_requests")}}
                         if busy is not None else {}),
                      **({"sweep": {"values": [p["value"] for p in sweep["points"]],
                                    "current": sweep["current"],
                                    "goal_id": sweep.get("goal_id"),
                                    "left_out": sweep["left_out"]}}
                         if sweep is not None else {})},
            # abspath: the spelling a child process sees too, so the argv in
            # the digest is the same when the launch prepares it again.
            argv=[os.path.abspath(sys.executable), "-m", RUN_MODULE, str(ctx.prep_dir)],
            files=files,
            cwd=str(ctx.runs_dir),
            env_set={"PYTHONPATH": str(_module.ROOT)},
            limits=[{"name": "seeds", "value": len(seeds), "enforced_by": "engine"},
                    {"name": "seed_timeout_s", "value": BR.TIMEOUT_S, "enforced_by": "engine",
                     "per": "seed",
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
            summary=how + [f"goals compared: {len(known)} of {len(specs)}",
                           f"cost: {CO.text(est)}"] + [f"warning: {w}" for w in warnings],
        )

    @staticmethod
    def _check_after(binary: Path, after: Mapping[str, str]) -> dict[str, Any]:
        """`blis run --check` on one after-twin. Raises PrepareError when it
        did not run."""
        from ascender.sim import facts as F, runcheck, twin as T
        from ..preparation import PrepareError
        try:
            with tempfile.TemporaryDirectory(prefix="ascender-blis-after-") as td:
                for n, text in after.items():
                    (Path(td) / n).write_text(text, encoding="utf-8")
                return runcheck.run_check(binary, Path(td), T.SCENARIO,
                                          flags=json.loads(after[T.FLAGS]))
        except (F.FactsError, OSError, ValueError) as e:
            raise PrepareError(f"`blis run --check` did not run on the after-twin: {e}") from None

    def _one_side(self, before: Mapping[str, str], change: dict[str, Any], *,
                  facts: Mapping[str, Any], record: Mapping[str, Any], binary: Path
                  ) -> tuple[dict[str, dict[str, str]], dict[str, Any], list[str],
                             dict[str, Any]]:
        """The one after-twin of a before/after run: ({"after": files}, what
        changed, warnings, its check)."""
        from ascender.investigation import sim_check as SC
        from ascender.sim import change as CH, run as RUN
        from ..preparation import PrepareError
        try:
            after, what = CH.apply(before, change, facts=facts, record=record)
        except (CH.ChangeError, ValueError) as e:
            raise PrepareError(f"the change can't be written into the twin: {e}") from None
        if _same_files(before, after):
            raise PrepareError("the change leaves the twin as it is (the twin already has that "
                               "value), so before and after would be the same run")
        res = self._check_after(binary, after)
        if not res["valid"]:
            msg = "; ".join(res["refusals"]) or "no message"
            how = "refuses" if res["exit"] == 1 else "could not run on"
            raise PrepareError(f"`blis run --check` {how} the twin with {what['what']} (exit "
                               f"{res['exit']}): {msg}")
        warnings = []
        f = SC.find_field(SC._split(str(change["setting"]))[0], facts)
        if f is not None:
            w = SC.outside_tested(what.get("value"), f.get("value_classes"))
            if w:
                warnings.append(f"{w}, so BLIS's answer for it is less sure")
        return {RUN.AFTER: after}, what, warnings, {"warnings": res.get("warnings") or []}

    def _sweep_sides(self, before: Mapping[str, str], change: dict[str, Any],
                     case: Mapping[str, Any], *, facts: Mapping[str, Any],
                     record: Mapping[str, Any], binary: Path
                     ) -> tuple[dict[str, dict[str, str]], dict[str, Any], list[str],
                                dict[str, Any], dict[str, Any]]:
        """A sweep's after-twins (module doc, "A sweep"): ({dir: files}, the
        sweep as one change, warnings, run.json's `sweep`, each one's
        check)."""
        from ascender.investigation import sim_check as SC
        from ascender.sim import change as CH, front as FR, twin as T
        from ..preparation import PrepareError
        setting, role = str(change["setting"]), change.get("role")
        f = SC.find_field(SC._split(setting)[0], facts)
        if f is None:
            raise PrepareError(f"a sweep tries values of a vLLM setting BLIS lists; {setting} is "
                               "not one")
        try:
            cur = CH.current(before, setting, facts=facts, role=role)
        except (CH.ChangeError, ValueError) as e:
            raise PrepareError(f"the twin's current value can't be read: {e}") from None
        cands = plan_candidates(case, setting)
        sides: dict[str, dict[str, str]] = {}
        points, left_out, warnings, checks = [], [], [], {}
        for v in change["values"]:
            try:
                after, what = CH.apply(before, {"setting": setting, "value": v, "role": role},
                                       facts=facts, record=record)
            except (CH.ChangeError, ValueError) as e:
                raise PrepareError(f"the value {v!r} can't be written into the twin: {e}") \
                    from None
            if _same_files(before, after):
                left_out.append({"value": v, "why": "the twin already has it, so the before "
                                                    "run stands for it"})
                continue
            d = f"after-{len(points) + 1}"
            after = dict(after)
            after[T.SCENARIO] = CH.rename(after[T.SCENARIO], f"v{len(points) + 1}")
            res = self._check_after(binary, after)
            if not res["valid"]:
                msg = "; ".join(res["refusals"]) or "no message"
                how = "refuses" if res["exit"] == 1 else "could not run on"
                left_out.append({"value": v, "why": f"`blis run --check` {how} the twin with "
                                                    f"{what['what']} (exit {res['exit']}): "
                                                    f"{msg}"})
                continue
            sides[d] = after
            checks[d] = {"warnings": res.get("warnings") or []}
            points.append({"id": f"v{len(points) + 1}", "dir": d, "value": what.get("value"),
                           "change": what})
            off = SC.outside_tested(CA.text(what.get("value")), f.get("value_classes"))
            w = f"{off}, so BLIS's answer for it is less sure" if off else None
            if w and w not in warnings:
                warnings.append(w)
        if not points:
            raise PrepareError("no value of the sweep is left to run: "
                               + "; ".join(f"{x['value']!r}: {x['why']}" for x in left_out))
        if cur["set"]:
            w = SC.outside_tested(CA.text(cur["value"]), f.get("value_classes"))
            if w:
                warnings.append(f"the twin's current value: {w}, so BLIS's answer for it is "
                                "less sure")
        warnings.append(FR.NOTE)
        vals = CA.words([p["value"] for p in points])
        what = {"kind": "sweep", "setting": setting, "field": f.get("name"), "role": role,
                "values": [p["value"] for p in points],
                "what": f"{f.get('name')} set to each of {vals}"
                        + (f" on the {role} servers" if role else "")
                        + f" ({cur['words']})"}
        gid = (case.get("goal") or {}).get("goal_id")
        sweep = {"setting": setting, "field": f.get("name"), "role": role, "current": cur,
                 "goal_id": gid, "points": points, "left_out": left_out,
                 "how": cands.get("how"), "front": {"timeout_s": FR.TIMEOUT_S}}
        return sides, what, warnings, sweep, checks

    def _load_sides(self, before: Mapping[str, str], change: dict[str, Any],
                    case: Mapping[str, Any]
                    ) -> tuple[dict[str, dict[str, str]], dict[str, Any], list[str],
                               dict[str, Any], dict[str, Any]]:
        """Load xk's after-twins (module doc, "Capacity questions"): ({dir:
        files}, the loads as one change, warnings, run.json's `load`, each
        one's check: none, as the scenario is not changed)."""
        from ascender.investigation import sim_check as SC
        from ascender.sim import capacity as CAP, change as CH, traffic as TR
        from ..preparation import PrepareError
        setting = str(change["setting"])
        ks = list(change["values"]) if "values" in change else [change.get("value")]
        sides: dict[str, dict[str, str]] = {}
        points, left_out = [], []
        try:
            today = sum(CAP.window_count(w) for w in CAP._windows(
                CAP._load(before[TR.TRAFFIC])))
        except CAP.CapacityError as e:
            raise PrepareError(f"the twin's traffic can't be read: {e}") from None
        for v in ks:
            k = SC.load_k(v)
            if k is not None and k == 1:
                left_out.append({"value": v, "why": "k = 1 is today's load: the before run "
                                                    "stands for it"})
                continue
            try:
                after, what = CH.apply(before, {"setting": setting, "value": v},
                                       facts={}, record={})
            except (CH.ChangeError, ValueError) as e:
                raise PrepareError(f"the load {v!r} can't be written into the twin: {e}") \
                    from None
            d = f"after-{len(points) + 1}"
            sides[d] = after
            points.append({"id": f"k{len(points) + 1}", "dir": d, "value": what["value"],
                           "change": what, "requests": what["requests"]["after"]})
        if not points:
            raise PrepareError("no load is left to run: "
                               + "; ".join(f"{x['value']!r}: {x['why']}" for x in left_out))
        vals = ", ".join(f"{p['value']:g}" for p in points)
        what = {"kind": "load", "setting": setting, "values": [p["value"] for p in points],
                "role": None,
                "what": (f"every window's requests times each of k = {vals} (whole requests; "
                         "the sizes kept), each run with BLIS's settle detector")}
        cands = plan_candidates(case, setting)
        load = {"setting": setting, "points": points, "left_out": left_out,
                "requests": today,
                "how": cands.get("how") or "the k the plan names"}
        return sides, what, [], load, {}

    def _step_sides(self, before: Mapping[str, str], change: dict[str, Any],
                    traffic: Mapping[str, Any], *, ws: Path, case_id: str,
                    facts: Mapping[str, Any], record: Mapping[str, Any], binary: Path
                    ) -> tuple[dict[str, str], dict[str, dict[str, str]], dict[str, Any],
                               list[str], dict[str, Any], dict[str, Any], dict[str, Any]]:
        """One server fewer or more (module doc, "Capacity questions"): (the
        before files with the busiest window's traffic, {"after": files},
        what changed, warnings, its check, the busiest window, the
        traffic.json of the traffic it runs).

        The window is the day's busiest (traffic.day_peak, built from the
        saved series as the twin's traffic is). When the whole day can't be
        read, it is the busiest of the problem's windows, and a warning says
        the day's peak was not run. Either way a warning says only one
        window ran, and one says when the twin's check did not cover it:
        the draft answer must carry them (material `warnings`)."""
        from ascender.sim import capacity as CAP, run as RUN, traffic as TR
        from ..preparation import PrepareError
        checked = {str(r.get("start")) for r in traffic.get("windows") or []
                   if isinstance(r, Mapping) and not r.get("warm_up")}
        extra: list[str] = []
        try:
            pk = TR.day_peak(ws, case_id, str(record.get("day")))
        except (TR.TrafficError, OSError, ValueError) as e:
            pk, why = None, " ".join(str(e).split())
        try:
            if pk is not None:
                used = pk["record"]
                busy = dict(CAP.busiest(used), day_peak=True)
                trimmed = pk["traffic"]
            else:
                used = traffic
                busy = dict(CAP.busiest(traffic), day_peak=False)
                trimmed, _n = CAP.trim(before[TR.TRAFFIC], busy["from_us"], busy["end_us"])
        except CAP.CapacityError as e:
            raise PrepareError(f"the busiest window can't be cut from the traffic: {e}") \
                from None
        busy["how"] = (
            "the day's busiest 5-minute window by the pool's request counter (the first on "
            "a tie), with the hour before it as its warm-up, built from the saved series as "
            "the twin's traffic is" if pk is not None else
            "the busiest of the problem's 5-minute windows (traffic.json; the day's busiest "
            "could not be read), the first on a tie, with the hour before it that the "
            "traffic holds as its warm-up")
        if pk is None:
            extra.append(f"the day's busiest window can't be read ({why}), so the run covers the "
                         f"busiest of the problem's windows ({busy['start']} UTC, "
                         f"{busy['requests']} requests) instead: at the day's peak the pool may "
                         "still need that server")
        elif busy["start"] not in checked:
            extra.append(f"the twin's check compared it with the problem's windows only, and "
                         f"the day's busiest window ({busy['start']} UTC) is not one of them: "
                         "the twin was not checked there")
        before = dict(before)
        before[TR.TRAFFIC] = trimmed
        sides, what, warnings, checks = self._one_side(before, change, facts=facts,
                                                       record=record, binary=binary)
        which = ("the day's busiest window" if pk is not None
                 else "the busiest of the problem's windows")
        warnings = [f"the run covers one 5-minute window only, {which} ({busy['start']} to "
                    f"{busy['end']} UTC, {busy['requests']} requests), with its warm-up from "
                    f"{busy['from']}; no other window was run"] + extra + warnings
        what = dict(what, what=f"{what['what']}, on {which} ({busy['start']} UTC) and its "
                               "warm-up")
        return before, {RUN.AFTER: sides[RUN.AFTER]}, what, warnings, checks, busy, used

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
        from ascender.sim import traffic as TR
        missed = TR.missed_words(doc.get("missed_that_day"))
        if missed:
            notes.append(missed)
        base["missed_that_day"] = doc.get("missed_that_day")
        if doc.get("load"):
            return self._collect_load(base, doc, check, rel_cmp or str(o / CP.FILE),
                                      rel_check or str(o / RUN.CHECK_COPY), rel_cmp,
                                      rel_check, notes)
        if doc.get("sweep"):
            return self._collect_sweep(base, doc, check, rel_cmp or str(o / CP.FILE),
                                       rel_check or str(o / RUN.CHECK_COPY), rel_cmp,
                                       rel_check, notes)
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

    @staticmethod
    def sweep_claims(doc: Mapping[str, Any], check: Mapping[str, Any], rel_cmp: str,
                     rel_check: str) -> list[dict[str, Any]]:
        """A sweep's draft claims: each goal's value with the current value
        (once), and with each value tried, and the difference; the check's
        level score. A load xk run's too (the current value is today's
        load)."""
        sw = doc.get("sweep") or ({"current": {"words": "today's load"}}
                                  if doc.get("load") else {})
        cond = (f"pool twin of {doc.get('pool_id')} on {doc.get('day')}, BLIS "
                f"{(doc.get('blis') or {}).get('ref')}, seeds "
                f"{', '.join(map(str, doc.get('seeds') or []))}, measured (sim)")
        out, seen = [], set()
        cur = (sw.get("current") or {}).get("words") or "the twin as it is"
        for c in doc.get("candidates") or []:
            for g in c.get("goals") or []:
                if not g.get("known"):
                    continue
                gid = str(g.get("id"))
                metric = f"goal {gid} ({g.get('metric')}), {g.get('unit')}"
                v = (g.get("before") or {}).get("value")
                if gid not in seen and v is not None:
                    seen.add(gid)
                    out.append({"id": f"sim-{gid}-current", "metric": metric, "value": v,
                                "condition": f"the current value ({cur}); median over the "
                                             f"seeds; {cond}", "evidence": rel_cmp})
                for part, words in (("after", f"with {c.get('what')}"),
                                    ("difference", f"with {c.get('what')}, minus the current "
                                                   "value")):
                    v = (g.get(part) or {}).get("value")
                    if v is None:
                        continue
                    out.append({"id": f"sim-{gid}-{c.get('id')}-{part}", "metric": metric,
                                "value": v, "condition": f"{words}; median over the seeds; "
                                                         f"{cond}", "evidence": rel_cmp})
        lv = (check.get("scores") or {}).get("level")
        if isinstance(lv, (int, float)):
            out.append({"id": "sim-check-level",
                        "metric": "the twin's check: level (median error, worst measure)",
                        "value": lv, "condition": f"the twin replayed against its day; {cond}",
                        "evidence": rel_check})
        return out

    def _collect_load(self, base: dict, doc: Mapping[str, Any], check: Mapping[str, Any],
                      cmp_path: str, check_path: str, rel_cmp: Optional[str],
                      rel_check: Optional[str], notes: list[str]) -> dict:
        """collect for a load xk run (module doc, "Capacity questions"): each
        goal at today's load and at each k, the settle verdicts, and the
        limit (the first k where a goal met today is missed or the twin
        overloads)."""
        claims = self.sweep_claims(doc, check, cmp_path, check_path)
        lim = doc.get("limit") or {}
        if isinstance(lim.get("k"), (int, float)):
            claims.append({"id": "sim-load-limit",
                           "metric": ("the first load (k x today's requests) where a goal met "
                                      "today is missed or the twin overloads"
                                      if lim.get("sure", True) else
                                      "a load (k x today's requests) where a goal met today is "
                                      "missed or the twin overloads; the limit is there or "
                                      "lower, as the twin can't tell below it"),
                           "value": lim["k"],
                           "condition": f"{lim.get('words')}; {lim.get('how')}; pool twin of "
                                        f"{doc.get('pool_id')} on {doc.get('day')}, measured "
                                        "(sim)",
                           "evidence": cmp_path})
        effects = list(doc.get("side_effects") or [])
        ld = doc.get("load") or {}
        lims = [{"source": "blis", "text": t} for t in doc.get("known_gaps") or []]
        lims += [{"source": "sim_check", "text": t} for t in doc.get("warnings") or []]
        lims.append({"source": "adapter", "text": "the numbers are the pool twin's, simulated "
                     "by BLIS on the problem's day with its traffic scaled; they are measured "
                     "(sim), not measured on the cluster"})
        first = (doc.get("candidates") or [{}])[0]
        not_known = [f"goal {g.get('id')}: {g.get('why')}" for g in first.get("goals") or []
                     if not g.get("known")]
        not_known += [f"load x{x.get('value')} left out: {x.get('why')}"
                      for x in ld.get("left_out") or []]
        not_known += [("today's load" if u.get("k") == 1 else f"load x{u.get('k')}")
                      + ": the twin can't tell: " + "; ".join(u.get("why") or [])
                      for u in lim.get("unsure") or []]
        settle = []
        for c in doc.get("candidates") or []:
            st = c.get("settle") or {}
            settle.append(f"load x{c.get('value'):g}: overloaded {st.get('overloaded')} "
                          f"({st.get('states')})")
        notes = list(notes) + [str(lim.get("words") or "no limit was worked out"),
                               "BLIS's settle detector, at today's load: overloaded "
                               f"{(ld.get('today') or {}).get('overloaded')}"] + settle
        expl = (f"tried {len(doc.get('candidates') or [])} load(s) against today's; "
                f"{lim.get('words') or 'no limit was worked out'}"
                + (f"; side effects: {'; '.join(effects)}" if effects else ""))
        return dict(base, state="collected", partial=False, claims=claims,
                    side_effects=effects, not_known=not_known, compare=rel_cmp,
                    check=rel_check, limitations=lims, notes=notes,
                    outcome={"classification": "other", "reason": expl},
                    limit=lim, candidates=[
                        {k: c.get(k) for k in ("id", "value", "what", "goals", "settle",
                                               "side_effects")}
                        for c in doc.get("candidates") or []])

    def _collect_sweep(self, base: dict, doc: Mapping[str, Any], check: Mapping[str, Any],
                       cmp_path: str, check_path: str, rel_cmp: Optional[str],
                       rel_check: Optional[str], notes: list[str]) -> dict:
        """collect for a sweep (module doc, "A sweep")."""
        from ascender.sim import front as FR
        claims = self.sweep_claims(doc, check, cmp_path, check_path)
        effects = list(doc.get("side_effects") or [])
        best, front = doc.get("best") or {}, doc.get("front") or {}
        sw = doc.get("sweep") or {}
        lims = [{"source": "blis", "text": t} for t in doc.get("known_gaps") or []]
        lims += [{"source": "sim_check", "text": t} for t in doc.get("warnings") or []
                 if t != FR.NOTE]
        lims.append({"source": "blis front", "text": FR.NOTE})
        if not front.get("ran"):
            lims.append({"source": "blis front", "text": "`blis front` gave no answer: "
                         f"{front.get('why')}"})
        lims.append({"source": "adapter", "text": "the numbers are the pool twin's, simulated "
                     "by BLIS on the problem's day; they are measured (sim), not measured on "
                     "the cluster"})
        first = (doc.get("candidates") or [{}])[0]
        not_known = [f"goal {g.get('id')}: {g.get('why')}" for g in first.get("goals") or []
                     if not g.get("known")]
        not_known += [f"value {x.get('value')!r} left out: {x.get('why')}"
                      for x in sw.get("left_out") or []]
        pick = (f"best for goal {best.get('goal_id')}: {best.get('words')}"
                if best.get("value") is not None or best.get("is_current") else
                f"no best value: {best.get('why')}")
        notes = list(notes) + [pick, FR.NOTE]
        expl = (f"tried {len(doc.get('candidates') or [])} value(s) of {sw.get('field')} "
                f"against the current one; {pick}"
                + (f"; side effects: {'; '.join(effects)}" if effects else
                   "; no goal gets worse with any value"))
        return dict(base, state="collected", partial=False, claims=claims,
                    side_effects=effects, not_known=not_known, compare=rel_cmp,
                    check=rel_check, limitations=lims, notes=notes,
                    outcome={"classification": "other", "reason": expl},
                    best=best, front=front, candidates=[
                        {k: c.get(k) for k in ("id", "value", "what", "goals", "side_effects")}
                        for c in doc.get("candidates") or []])
