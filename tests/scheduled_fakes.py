"""A scheduled session, played by test code (findings guide design, owner
2026-11-25, "The scheduled run"; build step 3).

`Session.run()` does what skills/ascender-tick/SKILL.md asks of the
moving-on step after the tick:

1. runs the list's `first` steps through the real functions
   (apply_mod.apply, apply_mod.start_approved, stages.sync, preflight.run);
2. lists (moving_on.next_steps, with the session's environment);
3. takes the first finding that may go on, reads its approved facts
   (memory.for_case), and does its step through the real stage functions.
   The agent's own work (a plan, a draft answer, a verdict) is test code
   here: plan.md from phase4_fakes.PLAN at the rung the test says, an
   answer.json, a verdict with its level, reason and conditions; a launch is
   submitted and prepared with World.prepared(), then stages.ask_launch.
   Before a rung 2 launch, the pool twin, its traffic and its check (issue
   #209) are made-up files written as the `ascender sim` commands leave
   them (`sim_box`).
   The verdict is given through the command the list names, filled in as
   the skill says (`fill`), parsed by the real CLI parser, so a form that
   misses a field the verdict needs fails here. A "can't tell" is asked,
   as the skill says: the leads list is brought up to date (`ascender case
   leads`, LEADS), then `ascender case ask-try-again`; it is never given;
4. lists again, until no finding may go on, or a finding names the same
   step twice in a row (then it stops there too). A step of the cheap loop
   (ascender.cases.loop) is "the same step" only with the same next lead
   and step count.

The cheap loop: a finding's config may give `leads` (its first leads
list, recorded with `ascender case leads` before `ascender case plan`),
`ledger` (more lines for the plan's case ledger, such as `methods` and
`loop_limits`), and `loop`: a function (session, entry) -> the leads
update the agent sends after the step the entry names (with "ran" for a
loop step). It is sent with the real CLI (`ascender case leads ID --file
F`), so a refused step is recorded as the CLI records it.

More than `max_loops` lists fails the test: the list must settle.

It uses only the World fixture's workspace and its no-cost fake engine;
the runtime's processes are stopped by World.cleanup, by the identities
the runtime recorded. Nothing here lists or stops a process.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import moving_on
from ascender.cases import action, apply as apply_mod, leads as leads_mod, stages, store
from ascender.seams import approvals as approvals_mod, memory
from phase4_fakes import PLAN

UNDER = "about 10 min, $1"
OVER = "about 3 h, $1"
#: A setting the made-up BLIS field list models (tests/blis_fakes.py).
SIM_CHECK = "sim_check:\n  - {setting: max_num_seqs, answer: 'yes'}"
BY = "scheduled session (test)"


def turn_on(w) -> dict[str, Any]:
    from ascender import standing_rule
    return standing_rule.turn_on(w.ws, who="Robin Owner", environ={})["event"]


def set_limit(w, limit: Optional[Mapping[str, Any]]) -> None:
    doc = yaml.safe_load((w.ws / "cluster.yaml").read_text())
    if limit is None:
        doc.pop("guide", None)
    else:
        doc["guide"] = {"free_run_limit": dict(limit)}
    (w.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))


def fill(command: str, values: Mapping[str, str], extra: Sequence[str] = ()) -> list[str]:
    """The list's command as the skill fills it in: each placeholder (L, R,
    yes|no, ...) given its value, the [optional] parts left out, then
    `extra` added. A placeholder left unfilled fails the test."""
    out, optional = [], False
    for tok in shlex.split(command):
        if tok.startswith("["):
            optional = True
        if optional:
            optional = not tok.endswith("]")
            continue
        out.append(values.get(tok, tok))
    left = [t for t in out if t in ("L", "R", "P", "K", "Q", "W", "yes|no")]
    assert not left, f"the command still holds placeholders {left}: {command}"
    return out + list(extra)


#: A made-up study's leads list when it can't tell (ascender.cases.leads):
#: two kinds of cause, the best first. Every lead is closed, and lead 1 is
#: one only a person knows, so the owner may be asked (ascender.cases.exits).
#: Each lead names its id, so the same list sent again (a later round's
#: "can't tell") is an update of the same leads (an old lead carries its id).
LEADS = {
    "after": "the study read the saved days and the checked-out code",
    "checked": [{"look": "each decode pod's memory use in the saved days",
                 "found": "even across pods; no pod stands out"}],
    "leads": [
        {"id": 1, "look": "the decode pods' config", "shows": "the KV cache size they run, either way",
         "uses": "what the team set for the decode pods", "cost": "person",
         "likely": "high", "saw": "the answer turns on the KV cache size",
         "kind": "software-settings", "state": "blocked", "blocked": "needs-person",
         "why": "no saved day holds the size the team set; only they know it"},
        {"id": 2, "look": "the prompt length mix in the saved days",
         "shows": "whether longer prompts fill the cache", "uses": "the saved token series",
         "cost": "saved-data", "likely": "medium", "saw": "the gain depends on what fits",
         "kind": "traffic", "state": "set-aside",
         "why": "the saved days show the same mix before and after"},
        {"id": 3, "look": "a simulator run at two KV sizes",
         "shows": "whether the size changes the answer", "uses": "the simulator",
         "cost": "simulator", "likely": "low",
         "saw": "the gain depends on how much fits in memory", "kind": "software-settings",
         "state": "blocked", "blocked": "needs-go", "why": "a simulator run needs its own go"},
    ],
}


def step_key(e: Mapping[str, Any]) -> Any:
    """A finding's step, as "the same step twice" compares it: a step of
    the cheap loop with its next lead and step count."""
    lp = e.get("loop") or {}
    return (e["step"], (lp.get("next") or {}).get("id"), lp.get("steps"),
            bool(lp.get("block")))


def run_case_command(ws: Path, argv: Sequence[str]):
    """Parse an `ascender case ...` command with the real CLI parser."""
    from ascender import cli
    assert list(argv[:2]) == ["ascender", "case"], argv
    return cli.build_parser().parse_args(list(argv[1:]) + ["--workspace", str(ws)])


def plan_text(case_id: str, *, rung: int, estimate: str, ledger: str = "") -> str:
    extra = SIM_CHECK if rung == 2 else ""
    if ledger:
        extra = (extra + "\n" + ledger).strip("\n")
    text = PLAN.format(case=case_id, rung=rung, extra=extra)
    return text.replace('cost_estimate: "none at rung 1; a fake launch costs nothing"',
                        f"cost_estimate: {json.dumps(estimate)}")


def write_sim_box(ws: Path, cid: str, step: str, *, outcome: str = "passed") -> Path:
    """One box before a rung 2 run (issue #209), as `ascender sim twin`,
    `traffic` or `check` leaves it: made-up files in the twin/ folder of the
    finding's study (the commands themselves are tested in
    tests/test_sim_*.py). The check's `outcome` is passed, failed, waits or
    not-scored. Returns the twin folder."""
    from ascender.sim import check as CK, facts as F, traffic as TR, twin as T
    from blis_fakes import make_twin
    case = store.LocalWorkQueue(ws).get(cid)
    twin = T.study_of(ws, case) / T.TWIN_DIR
    day = case["baseline"]["snapshot_id"]
    if step == "twin":
        make_twin(twin, flags={"--num-instances": 2})
        (twin / T.RECORD).write_text(json.dumps({
            "schema": T.SCHEMA, "case_id": cid, "pool_id": case["pool_id"], "day": day,
            "check": {"valid": True}}))
    elif step == "traffic":
        (twin / TR.TRAFFIC).write_text("version: '2'\n")
        (twin / TR.RECORD).write_text(json.dumps({
            "schema": TR.SCHEMA, "case_id": cid, "day": day, "requests": 600}))
    else:
        (twin / CK.CHECK).write_text(json.dumps({
            "schema": CK.SCHEMA, "case_id": cid, "check_id": f"chk-{cid}", "day": day,
            "inputs": CK.input_files(twin), "outcome": outcome, "decided_by": "tolerance",
            "why": f"made up: the check {outcome}", "speed": {"requests_per_second": 100.0},
            "scores": {"level": 0.1},
            "blis": {"binary_sha256": (F.pin().get("binary") or {}).get("sha256")}}))
    return twin


class Session:
    """One scheduled run over the World's workspace. `plans` says, per
    finding, the rung, the estimate, the verdict level and the fake run's
    experiment; `default` is used for any other finding."""

    def __init__(self, w, *, unattended: bool = True,
                 plans: Optional[Mapping[str, Mapping[str, Any]]] = None,
                 default: Optional[Mapping[str, Any]] = None, max_loops: int = 20) -> None:
        self.w = w
        self.environ = w.environ(unattended)
        self.tools = w.tools(unattended)
        self.appr = approvals_mod.local(w.ws, self.tools)
        self.plans = {k: dict(v) for k, v in (plans or {}).items()}
        self.default = dict({"rung": 1, "estimate": UNDER, "level": "deployment-config",
                             "experiment": "succeed"}, **(default or {}))
        self.max_loops = max_loops
        self.done: list[tuple[str, str]] = []      # (case_id, step), in order
        self.firsts: list[str] = []                # the `first` commands run
        self.results: dict[tuple[str, str], Any] = {}
        self.facts_read: list[str] = []
        self.lists = 0
        self.last: dict[str, Any] = {}
        self.asked: list[str] = []                 # the blind-spot items a "can't tell" asked

    def cfg(self, cid: str) -> dict[str, Any]:
        return dict(self.default, **self.plans.get(cid, {}))

    def list(self) -> dict[str, Any]:
        self.lists += 1
        assert self.lists <= self.max_loops, (
            f"the list did not settle after {self.max_loops} lists: {self.done}")
        self.last = moving_on.next_steps(self.w.ws, environ=self.environ)
        return self.last

    # -- the run --------------------------------------------------------- #

    def first(self, doc: Mapping[str, Any]) -> None:
        for f in doc["first"]:
            words = f["command"].split()
            self.firsts.append(f["command"])
            if words[1:3] == ["cluster", "pick-up"]:
                from ascender import cluster_pickup
                cluster_pickup.pick_up(self.w.ws, out=lambda s: None)
            elif words[1:3] == ["rules", "baselines-refresh"]:
                from ascender.rules import baselines_update
                baselines_update.refresh(self.w.ws, out=lambda s: None)
            elif words[1:3] == ["rules", "early-refit"]:
                from ascender.rules import early_refit
                early_refit.check(self.w.ws, out=lambda s: None)
            elif words[1:3] == ["inbox", "apply"]:
                apply_mod.apply(self.w.ws, by=BY, tools=self.tools, appr=self.appr,
                                environ=self.environ, out=lambda s: None)
            elif words[1:3] == ["approvals", "--start-approved"]:
                apply_mod.start_approved(self.w.ws, by=BY, appr=self.appr,
                                         out=lambda s: None)
            elif words[1:3] == ["case", "sync"]:
                stages.sync(self.w.ws, words[3], appr=self.appr, by=BY)
            elif words[1:] == ["preflight"]:
                # What this machine can do, in the session's own environment.
                # The reach check is a no-op connect, and the test query a fake
                # that says the key is taken: no network.
                from ascender import preflight
                preflight.run(self.w.ws, by=BY, environ=self.environ,
                              connect_=lambda host, port, timeout: None,
                              query_=lambda base, var, timeout: {
                                  "kind": "ok", "status": 200, "detail": ""})
            else:
                raise AssertionError(f"a first step the driver does not know: {f}")

    def run(self) -> dict[str, Any]:
        """One scheduled run: first, then one step at a time, listing again
        after each. Returns the last list."""
        self.first(self.list())
        same: set[str] = set()                     # findings that named a step again
        prev: dict[str, Any] = {}
        while True:
            doc = self.list()
            todo = []
            for e in doc["findings"]:
                if not e["may_go_on"] or e["case_id"] in same:
                    continue
                if prev.get(e["case_id"]) == step_key(e):
                    same.add(e["case_id"])
                    continue
                todo.append(e)
            if not todo:
                return doc
            e = todo[0]
            self.facts_read.append(e["case_id"])
            memory.local(self.w.ws).for_case(store.LocalWorkQueue(self.w.ws).get(e["case_id"]))
            self.results[(e["case_id"], e["step"])] = self.do(e)
            self.done.append((e["case_id"], e["step"]))
            prev[e["case_id"]] = step_key(e)

    def stops(self) -> dict[str, tuple[Optional[str], Optional[str]]]:
        """case_id -> (stop, step) in the last list."""
        return {e["case_id"]: (e["stop"], e["step"]) for e in self.last["findings"]}

    # -- each step, as the skill does it ---------------------------------- #

    def do(self, e: Mapping[str, Any]) -> Any:
        cid, step = e["case_id"], e["step"]
        w, ws = self.w, self.w.ws
        if step == "apply":
            return apply_mod.apply(ws, by=BY, tools=self.tools, appr=self.appr,
                                   environ=self.environ, out=lambda s: None)
        if step == "start":
            return apply_mod.start_approved(ws, by=BY, appr=self.appr, out=lambda s: None)
        if step == "sync":
            return stages.sync(ws, cid, appr=self.appr, by=BY)
        if step == "open":
            return stages.open_case(ws, cid, by=BY, tools=self.tools)
        if step == "floor":
            from ascender import survey
            return survey.floor(ws, cid, by=BY)
        if step == "plan":
            case = store.LocalWorkQueue(ws).get(cid)
            if case["stage"] != "plan-review":       # else: the plan is written; record again
                c = self.cfg(cid)
                (w.study(cid) / "plan.md").write_text(
                    plan_text(cid, rung=c["rung"], estimate=c["estimate"],
                              ledger=c.get("ledger", "")))
                # The plan's leads are the first list: once a list exists, its
                # leads (sent with no ids) would be new leads with old looks.
                if c.get("leads") and leads_mod.read(ws, cid) is None:
                    assert self.send_leads(cid, c["leads"]) == 0, \
                        f"`ascender case leads {cid} --file F` stopped at the plan"
            return stages.record_plan(ws, cid, by=BY, tools=self.tools, appr=self.appr)
        lp = e.get("loop") or {}
        if step == "study" and lp.get("on") and (lp.get("next") or lp.get("block")):
            fn = self.cfg(cid).get("loop")
            assert fn, f"the loop names lead work for {cid}, and the test gives none: {lp}"
            return self.send_leads(cid, fn(self, e))
        if step in ("study", "collect", "draft"):
            self.write_answer(cid)
            return stages.draft_ready(ws, cid, by=BY, tools=self.tools, appr=self.appr)
        if step in ("twin", "traffic", "check"):
            return self.sim_box(cid, step)
        if step == "launch":
            prep = w.prepared(cid, experiment=self.cfg(cid)["experiment"])
            return stages.ask_launch(ws, cid, prep["prep_id"], appr=self.appr, by=BY)
        if step == "verdict":
            from ascender.cases import run_cli
            level = self.cfg(cid)["level"]
            if level == "cant-tell":
                # The skill: "can't tell" is never given unattended; bring
                # the leads list up to date, then ask whether to try again
                # (2026-12-02: not a blind spot).
                f = w.study(cid) / "leads-update.json"
                f.write_text(json.dumps(LEADS, indent=1))
                a = run_case_command(ws, ["ascender", "case", "leads", cid, "--file", str(f),
                                          "--by", BY])
                assert a.func(a) == 0, f"`ascender case leads {cid} --file F` stopped"
                n = len(self.asked) + 1
                a = run_case_command(ws, [
                    "ascender", "case", "ask-try-again", cid, "--key",
                    f"cant-tell:kv-size-{n}", "--question", "What KV cache size do the "
                    "decode pods run? If nobody knows, Ascender can try again by capturing "
                    "the decode pods' config.", "--why", "the answer turns on it"])
                run_cli._ask_try_again(ws, a)
                bs = store.LocalWorkQueue(ws).get(cid)["blind_spots"][-1]
                self.asked.append(bs["item_id"])
                return bs
            case = store.LocalWorkQueue(ws).get(cid)
            extra = ["--condition", f"commit={w.commit}"]
            if not (case.get("goal") or {}).get("goal_id"):
                extra += ["--why", "goal=no goal of the pool fits this finding yet"]
            a = run_case_command(ws, fill(e["command"], {
                "L": level, "R": "the made-up study says where the fix belongs",
                "yes|no": "no"}, extra))
            return stages.verdict(ws, a.case_id, level=a.level, reason=a.reason, by=BY,
                                  conditions=run_cli._pairs(a.condition, "--condition"),
                                  evidence_links=a.evidence,
                                  workaround={"yes": True, "no": False,
                                              None: None}[a.workaround],
                                  reasons=run_cli._pairs(a.why, "--why"), tools=self.tools,
                                  environ=self.environ)
        if step == "action":
            return action.draft(ws, cid, by=BY, tools=self.tools, appr=self.appr,
                                environ=self.environ)
        raise AssertionError(f"the driver does not do step {step!r} ({cid})")

    def sim_box(self, cid: str, step: str) -> Path:
        """The boxes before a rung 2 run (issue #209), as `ascender sim
        twin|traffic|check` leave them (write_sim_box). The check passes,
        unless the finding's config says `check: failed`."""
        return write_sim_box(self.w.ws, cid, step, outcome=self.cfg(cid).get("check", "passed"))

    def send_leads(self, cid: str, doc: Mapping[str, Any]) -> int:
        """The agent's leads update, sent with the real CLI; its exit code."""
        self.sent = getattr(self, "sent", 0) + 1
        f = self.w.study(cid) / f"leads-{self.sent}.json"
        f.write_text(json.dumps(doc, indent=1))
        a = run_case_command(self.w.ws, ["ascender", "case", "leads", cid, "--file", str(f),
                                         "--by", BY])
        return a.func(a)

    def write_answer(self, cid: str) -> Path:
        d = self.w.study(cid) / "draft"
        d.mkdir(exist_ok=True)
        p = d / "answer.json"
        if not p.is_file():
            p.write_text(json.dumps({
                "answer": "The picker spreads load as designed.", "deliverable": "reading",
                "repro": "read picker.go", "claims": [], "case": cid}, indent=1))
        return p
