"""The cheap loop inside one rung 1 study (the cheap-loop plan, phase 4).

A study does every cheap step it may before it moves to a costly step or
to the owner. Inside one rung 1 study (no simulator), the agent loops:

1. It takes the top open lead of the finding's leads list
   (ascender.cases.leads) that the session may run: a `saved-data` or
   `code` lead always; a `capture` lead only while the standing rule covers
   capture and the preflight says capture is ready (ascender.preflight, as
   the session sees it now: no key is read, no request is sent). A lead
   blocked on a setup fix that is ready now may run again.
2. It runs it: it reads the saved data or code, runs a toolbox check
   (`ascender case check`), or captures.
3. It sends the leads list with what the step found, naming the lead it
   ran (`"ran": N`): `ascender case leads ID --file F`. That update is
   checked as every update is (phase 3), and it is the loop's step: this
   module counts it, and adds an entry to the plan's step log. A step that
   changes nothing on the list (no lead changed state, no new fact, no new
   lead, no kind of cause newly ruled out) is refused, and not counted: a
   step that found nothing either way sets its lead aside (or blocks it)
   and says why.
4. It stops when a lead is ruled in (draft the answer), when no lead it may
   run is left (the exits), or at a limit: the most steps in one study, the
   most captures for one finding, or a step that was of no use: it cited
   no new fact, settled no lead (moved none to ruled-in, ruled-out,
   set-aside or blocked) and ruled no kind of cause out (useful).

**The go covers the loop.** One round is one plan.md and one go. The loop
runs only when the approved plan names, in its case ledger, the methods it
may use (`methods`: `saved-data`, `code-reading`, `telemetry-snapshot`;
LOOP_STEP_METHODS says which lead cost each covers) and its limits
(`loop_limits: {steps, captures}`). Both are frozen with the rest of the
plan's scope, and every loop step first checks that scope still holds
(stages.check_scope): a step that needs a method the plan did not name is
for a new round, with its own go.

**The limits** are the owner's, in cluster.yaml next to the cost limit
(standing_rule.loop_limits: `guide.loop_limits`, defaults 8 steps and 3
captures; 0 steps is no loop). A plan's own limits can only be lower: the
loop uses the smaller of the two. With no loop (0 steps, limits that can't
be read, or a plan that names no methods and limits) a rung 1 study is done
as before.

**The record** (`case["loop"]`): the study and the round the steps were
counted in (the round is the plan's approval: its sha256 and when it was
given, round_key), the steps in it, the captures for the finding (all its
studies and rounds), and the last step (its lead, its cost, how many new
facts it cited, the leads it settled and the kinds of cause it ruled out;
a record from before those were kept counts its new facts only). A new
round starts its step count again, also when it uses the same study folder
(a reopen, a plan sent back at the run's go, a re-baseline): its plan has
its own go. Captures count for the whole
finding. Each step writes one `loop-step` event and one entry in the plan's
step log. No notice is sent while the loop runs (owner's D6): the map and
the page show where it stands, and the end of the loop is what the next
step reports.

**Only a loop step moves a lead** while the loop runs. An update without
`"ran"` may add open leads and mark leads blocked (what the move-on step
asks when no lead may run), and rule a kind of cause out with a file the
list already cites (no new fact, so also once the loop has used its step
limit), but it may not rule a lead in or out, set one aside, or cite a new
fact: that would skip the limits and the scope check (check_update). A
lead added halfway is sent as open first, with what it would show either
way, and is run by a later step: a new lead is never ruled in or out in the
update that adds it.

**A lead ruled in an earlier round** (it carries over in leads.json) does
not stop the new round's loop: the earlier round's answer was not enough.
Only a lead ruled in during this round stops it: since the last round
ended (a plan sent back at the run's go, a re-baseline, a round set aside;
round_ended), or any time in the first round.

**The top lead runs first.** A loop step runs the lead `state` names next
(the first one the session may run, so a lead the owner pinned comes
first); a step that names another lead is refused (check_step).

**Capture readiness** is checked live for this session (preflight.
check_ability, probe off), not read from the saved preflight.json: the
loop asks whether this session can capture now, and the block it asks for
goes through stages.ask_setup, which also checks in this session. The saved
preflight may be another session's, or older. With the probe off nothing
connects out, and no key is read.

Imports nothing heavy at the top: ascender.moving_on asks `state` for the
next step.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender import ledger, standing_rule
from ascender.cases import leads as leads_mod, store

#: The event each loop step writes (ascender/report.py lists it).
LOOP_EVENT = "loop-step"
#: The lead costs a loop step may run. Free reads always; a capture only
#: under the standing rule, with capture ready.
FREE = ("saved-data", "code")
CHEAP = FREE + ("capture",)
#: The cheap loop's steps (a lead's cost) and the method a plan's `methods`
#: names to cover each, so its go covers that step: reading Ascender's saved
#: days is `saved-data`, reading code is `code-reading`, a read-only capture
#: (capture_prom.py) is `telemetry-snapshot`. Any other step (Spotlights, a
#: simulator run) needs its own method named, so a new round
#: (stages.check_plan_fields checks the names; stages.LOOP_STEP_METHODS).
LOOP_STEP_METHODS = {"saved-data": "saved-data", "code": "code-reading",
                     "capture": "telemetry-snapshot"}
#: Why the loop stopped, in plain words.
STOPS = {
    "ruled-in": "a lead is ruled in",
    "no-lead": "no lead it may run is left",
    "list-unreadable": "the leads list can't be read",
    "steps": "it reached the most steps for one study",
    "captures": "it reached the most captures for one finding",
    "no-new-fact": "its last step cited no new fact and settled no lead",
}
#: Why one open lead can't be a loop step now, in plain words.
CANT_RUN = {
    "not-cheap": "it is not a cheap step (a simulator run, a Spotlights search or a person)",
    "method": "the plan's go does not name the method it needs",
    "captures": "the finding has had the most captures the loop allows",
    "needs-go": "the standing rule does not cover capture, so a capture needs your go",
    "needs-setup": "capture is not ready on this machine",
}


#: Why a cheap lead can't run in this round at all (CANT_RUN), so only a new
#: round can: its plan names the method, its capture limit is higher (captures
#: count for the whole finding), or the owner has turned capture on in the
#: standing rule by then (ascender.cases.exits.new_round says which).
HELD = ("method", "captures", "needs-go")


#: The states only a loop step moves a lead to, while the loop runs.
MOVED_BY_A_STEP = ("ruled-in", "ruled-out", "set-aside")
#: A step that moves a lead to one of these settles it: the step was of use
#: even with no new fact (state: the loop goes on after it).
SETTLED = MOVED_BY_A_STEP + ("blocked",)


class LoopError(store.CaseError):
    pass


def applies(case: Mapping[str, Any]) -> bool:
    """A finding in progress at its rung 1 study (stage run)."""
    rung = case.get("rung")
    if rung is None:
        rung = ((case.get("plan") or {}).get("fields") or {}).get("rung")
    return case.get("status") == "open" and case.get("stage") == "run" and rung == 1


def plan_study(case: Mapping[str, Any]) -> Optional[str]:
    return (case.get("plan") or {}).get("study")


def round_key(case: Mapping[str, Any]) -> Optional[str]:
    """The round the loop counts in: the plan's approval (its sha256 and
    when it was given). A study folder used again for a new round has a new
    approval, so its count starts again. None: no approved plan."""
    ap = (case.get("plan") or {}).get("approved")
    if not isinstance(ap, Mapping) or not ap.get("sha256"):
        return None
    return f"{ap['sha256']}@{ap.get('at') or ''}"


def counts(case: Mapping[str, Any]) -> dict[str, Any]:
    """The loop so far: {"steps" (in this round), "captures" (for the
    finding), "last" (this round's last step, or None)}."""
    lp = case.get("loop") if isinstance(case.get("loop"), Mapping) else {}
    key = round_key(case)
    same = (bool(lp) and key is not None and lp.get("study") == plan_study(case)
            and lp.get("round") == key)
    return {"steps": int(lp.get("steps") or 0) if same else 0,
            "captures": int(lp.get("captures") or 0),
            "last": dict(lp["last"]) if same and isinstance(lp.get("last"), Mapping) else None}


def limits(ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    """The limits this study's loop runs under: the smaller of the plan's
    (`loop_limits` in its case ledger) and cluster.yaml's. {"on", "steps",
    "captures", "methods", "why"}; "on" False says why there is no loop."""
    fields = ((case.get("plan") or {}).get("fields") or {})
    cl = standing_rule.loop_limits(ws)
    out: dict[str, Any] = {"on": False, "steps": 0, "captures": 0, "methods": [],
                           "cluster": {k: cl[k] for k in standing_rule.LOOP_PARTS},
                           "why": ""}
    if not (case.get("plan") or {}).get("approved"):
        return dict(out, why="its plan is not approved, so nothing covers a loop yet")
    pl, methods = fields.get("loop_limits"), fields.get("methods")
    if not isinstance(pl, Mapping) or not isinstance(methods, list) or not methods:
        return dict(out, why="its plan names no methods and loop limits, so its go does not "
                             "cover the cheap loop; the study is done as before")
    if cl.get("problem"):
        return dict(out, why=f"the loop limits can't be read ({cl['problem']}), so there is "
                             "no loop")
    lim = {k: min(int(pl[k]), cl[k]) if isinstance(pl.get(k), int) else cl[k]
           for k in standing_rule.LOOP_PARTS}
    out.update(lim, methods=[str(m) for m in methods])
    if not lim["steps"]:
        return dict(out, why="the loop's step limit is 0 (no loop), so the study is done as "
                             "before")
    return dict(out, on=True, why=f"at most {lim['steps']} steps and {lim['captures']} "
                                  "captures")


def _ability(ws: Path, need: str, token_env: Optional[str],
             environ: Optional[Mapping[str, str]], seen: dict[Any, Any]) -> dict[str, Any]:
    """Whether this session can do `need` now: that one ability's preflight
    check as the session sees it (module docstring: probe off, so nothing
    connects out; no key is read). Writes nothing."""
    key = (need, token_env)
    if key not in seen:
        from ascender import preflight
        try:
            seen[key] = preflight.check_ability(ws, need, environ=environ,
                                                token_env=token_env, probe=False)
        except preflight.PreflightError as exc:
            seen[key] = {"ready": False, "why": str(exc)}
    return seen[key]


def _captures_text(done: Mapping[str, Any], lim: Mapping[str, Any], verb: str = "has had"
                   ) -> str:
    """Why no capture may run, in plain words (a limit of 0 is said as such)."""
    if not lim["captures"]:
        return "the loop's limits allow no captures"
    return f"the finding {verb} {done['captures']} of {lim['captures']} captures"


def _why_not(x: Mapping[str, Any], lim: Mapping[str, Any], done: Mapping[str, Any], *,
             ws: Path, environ: Optional[Mapping[str, str]],
             rule_covers: Callable[[str], bool], seen: dict[Any, Any]
             ) -> Optional[tuple[str, str]]:
    """(reason, why) when this lead can't be a loop step now; None when it can."""
    cost = str(x.get("cost") or "")
    if cost not in CHEAP:
        return "not-cheap", CANT_RUN["not-cheap"]
    method = LOOP_STEP_METHODS[cost]
    if method not in lim["methods"]:
        return "method", f"the plan's go names no `{method}`, which this lead needs"
    if cost != "capture":
        return None
    if done["captures"] >= lim["captures"]:
        return "captures", _captures_text(done, lim)
    if not rule_covers(standing_rule.CAPTURE):
        return "needs-go", CANT_RUN["needs-go"]
    ab = _ability(ws, "capture", x.get("token_env"), environ, seen)
    if not ab.get("ready"):
        why = leads_mod.one_line(ab.get("why")) or "not ready"
        return "needs-setup", f"capture is not ready: {why}"
    return None


def state(ws: Path, case: Mapping[str, Any], *, environ: Optional[Mapping[str, str]] = None,
          rule_covers: Optional[Callable[[str], bool]] = None) -> dict[str, Any]:
    """Where the loop stands for this finding, read now. Writes nothing.

    {"on": the loop applies to this study (else "why" says why not),
     "limits", "steps", "captures", "last",
     "next": the lead to run now ({id, look, cost, ...}) | None,
     "ruled_in": {id, look} of the lead ruled in, with stop "ruled-in",
     "runnable": [lead id],         every lead a loop step may run now
     "stop": a STOPS key | None,    why the loop stops, when there is no next
     "block": [{lead, look, blocked, need, why}],  open leads to mark
                                    blocked before the exits (needs-setup
                                    writes the setup item; needs-go)
     "left": [{lead, look, reason, why}],          open leads the loop
                                    can't run (CANT_RUN), left for the exits
     "held": [{lead, look, reason, why}],          cheap leads marked
                                    `blocked: needs-go` that this round can't
                                    run (HELD: a method the plan's go does not
                                    name, the captures used up, or capture not
                                    on the standing rule): a new round can
     "why": "<one plain line>"}"""
    ws = Path(ws)
    if rule_covers is None:
        def rule_covers(step: str) -> bool:
            return standing_rule.covers(ws, step).ok
    out: dict[str, Any] = {"on": False, "limits": None, "steps": 0, "captures": 0,
                           "last": None, "next": None, "runnable": [], "stop": None,
                           "block": [], "left": [], "held": [], "why": ""}
    if not applies(case):
        return dict(out, why="the cheap loop runs only in a rung 1 study")
    lim = limits(ws, case)
    done = counts(case)
    out.update(limits=lim, **done)
    if not lim["on"]:
        return dict(out, why=lim["why"])
    out["on"] = True
    doc = leads_mod.read(ws, str(case["case_id"]))
    rows = [x for x in (doc or {}).get("leads") or [] if isinstance(x, Mapping)]
    if not rows:
        bad = leads_mod.list_problem(ws, str(case["case_id"]))
        if bad:
            # Not read is not "no lead left": the loop stops until it is back.
            return dict(out, stop="list-unreadable", why=f"the leads list can't be read: {bad}")
        return dict(out, stop="no-lead", why="the loop has no leads list to work from")
    ruled = _ruled_in_this_round(ws, case, rows)
    if ruled:
        x = ruled[0]
        return dict(out, stop="ruled-in", ruled_in={"id": x.get("id"), "look": x.get("look")},
                    why=f"lead {x.get('id')} ({x.get('look')}) is ruled in: draft the answer")
    seen: dict[Any, Any] = {}
    runnable, left, block, held = [], [], [], []
    for x in rows:
        if leads_mod.mark_of(x) == "veto":
            continue
        st = x.get("state")
        if st == "blocked" and x.get("blocked") == "needs-go":
            # Marked for a new round: say why this round can't run it.
            no = _why_not(x, lim, done, ws=ws, environ=environ, rule_covers=rule_covers,
                          seen=seen)
            if no is not None and no[0] in HELD:
                held.append({"lead": x.get("id"), "look": x.get("look"), "reason": no[0],
                             "why": no[1]})
            continue
        if st == "blocked" and x.get("blocked") == "needs-setup" and x.get("need"):
            # A lead that waited for a setup fix that is ready now runs again.
            if not _ability(ws, str(x["need"]), x.get("token_env"), environ, seen).get("ready"):
                continue
        elif st != "open":
            continue
        no = _why_not(x, lim, done, ws=ws, environ=environ, rule_covers=rule_covers, seen=seen)
        if no is None:
            runnable.append(dict(x))
            continue
        reason, why = no
        row = {"lead": x.get("id"), "look": x.get("look"), "reason": reason, "why": why}
        if reason in ("needs-setup", "needs-go") and st == "open":
            block.append({"lead": x.get("id"), "look": x.get("look"), "why": why,
                          "blocked": reason, **({"need": "capture"}
                                                if reason == "needs-setup" else {})})
        else:
            left.append(row)
    out.update(runnable=[x["id"] for x in runnable], left=left, block=block, held=held)
    if done["steps"] >= lim["steps"]:
        return dict(out, stop="steps", why=f"the loop stopped: it did {done['steps']} of "
                                           f"{lim['steps']} steps in this study")
    last = done["last"]
    if last is not None and not useful(last):
        # A step record from before `settled` was kept says only its facts.
        what = ("cited no new fact and settled no lead" if "settled" in last
                else "cited no new fact")
        return dict(out, stop="no-new-fact",
                    why=f"the loop stopped: its last step (step {last.get('step')}, lead "
                        f"{last.get('lead')}) {what}")
    if runnable:
        x = runnable[0]
        return dict(out, next=x, why=f"next lead: lead {x['id']}, {x.get('look')} (step "
                                     f"{done['steps'] + 1} of at most {lim['steps']})")
    if block:
        return dict(out, stop="no-lead",
                    why="the loop has no lead it may run now: mark "
                        + "; ".join(f"lead {b['lead']} blocked ({b['why']})" for b in block))
    if any(r["reason"] == "captures" for r in left):
        return dict(out, stop="captures",
                    why=f"the loop stopped: {_captures_text(done, lim, 'had')}, and only "
                        "capture leads are left")
    return dict(out, stop="no-lead", why="the loop stopped: no lead it may run is left")


def useful(last: Mapping[str, Any]) -> bool:
    """Whether a loop step was of use, so the loop goes on after it: it
    cited a new fact, settled a lead (moved it to ruled-in, ruled-out,
    set-aside or blocked) or ruled a kind of cause out. A step record from
    before `settled` was kept counts its new facts only."""
    if last.get("new_facts"):
        return True
    return bool(last.get("settled") or last.get("kinds_ruled_out"))


def round_ended(ev: Mapping[str, Any]) -> bool:
    """Whether this event of the finding ended a round: its plan's approval
    was undone and the study goes back to planning. That is a plan sent
    back at the run's go (`plan-reworked` after its approval), a re-baseline
    that sent the finding back to plan, or a round set aside (a reopen)."""
    kind, d = ev.get("kind"), ev.get("detail") or {}
    if kind == "set-aside":
        return True
    if kind == "plan-reworked":
        return bool(d.get("after_approval"))
    if kind == "re-baselined":
        from ascender.changes import stale
        return d.get("stage") in stale.BACK_TO_PLAN
    return False


def _ruled_in_this_round(ws: Path, case: Mapping[str, Any],
                         rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The leads ruled in during this round (module docstring): every one in
    the first round; after a round ended (round_ended: a plan sent back at
    the run's go, a re-baseline, a round set aside), only those the leads
    list moved to ruled-in after that, in the finding's event order (and not
    before the last round set aside in case["rounds"])."""
    ruled = [x for x in rows if x.get("state") == "ruled-in"]
    if not ruled:
        return ruled
    rounds = [r for r in case.get("rounds") or [] if isinstance(r, Mapping)]
    start = str(rounds[-1].get("set_aside_at") or "") if rounds else ""
    ended = bool(start)
    when: dict[Any, str] = {}
    for ev in store.LocalWorkQueue(ws).events(str(case["case_id"])):
        if round_ended(ev):
            ended = True
            when.clear()             # what an earlier round ruled in stays there
            continue
        if ev.get("kind") != leads_mod.LEADS_EVENT:
            continue
        for c in (ev.get("detail") or {}).get("changes") or []:
            if isinstance(c, Mapping) and c.get("to") == "ruled-in":
                when[c.get("lead")] = str(ev.get("at") or "")
    if not ended:
        return ruled
    return [x for x in ruled if x.get("id") in when and when[x.get("id")] >= start]


# --------------------------------------------------------------------------- #
# A loop step (the leads update that names the lead it ran)
# --------------------------------------------------------------------------- #


def check_step(ws: Path, case: Mapping[str, Any], ran: Any, *,
               environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Before a loop step is recorded: the loop runs for this study, the
    plan's scope still holds (stages.check_scope), and the lead it ran is
    one the loop may run now (state). Returns the lead. Refuses (LoopError)
    with why; nothing is written."""
    from ascender.cases import stages
    cid = case.get("case_id")
    lid = leads_mod.lead_number(ran)
    if lid is None:
        raise LoopError("leads: \"ran\" is the number of the lead this step ran (1, 2, ...)")
    if not applies(case):
        raise LoopError(f"leads: a loop step (\"ran\") is only for a finding at its rung 1 "
                        f"study; {cid} is at {case.get('stage')}")
    try:
        stages.check_scope(ws, case)
    except stages.StageError as exc:
        raise LoopError(f"leads: the loop step is refused: {exc}") from None
    st = state(ws, case, environ=environ)
    if not st["on"]:
        raise LoopError(f"leads: the loop does not run for {cid}: {st['why']}")
    if st["stop"] in ("ruled-in", "steps", "no-new-fact"):
        raise LoopError(f"leads: {st['why']}; no more loop steps in this study")
    if lid not in st["runnable"]:
        row = next((r for r in st["left"] + st["block"] if r.get("lead") == lid), None)
        why = row["why"] if row else "it is not an open lead of the list"
        raise LoopError(f"leads: lead {lid} can't be a loop step now: {why}")
    top = (st["next"] or {}).get("id")
    if top is not None and lid != top:
        pinned = " (the owner pinned it)" if leads_mod.mark_of(st["next"]) == "pin" else ""
        raise LoopError(f"leads: lead {top}{pinned} is the top lead the loop may run now, "
                        f"so the next loop step runs lead {top}, not lead {lid}. To run "
                        "another lead first, rank it higher in an update without \"ran\"")
    doc = leads_mod.read(ws, str(cid)) or {}
    return dict(next(x for x in doc.get("leads") or [] if x.get("id") == lid))


def check_update(ws: Path, case: Mapping[str, Any], last: Optional[Mapping[str, Any]],
                 res: Mapping[str, Any], *, ran: bool, top: Optional[Path] = None) -> None:
    """While the loop runs for this study: a lead new in this update is not
    ruled in or out yet (its test comes before its check), and an update
    with no `"ran"` moves no lead to ruled-in, ruled-out or set-aside and
    cites no new fact (module docstring). It may add a `kinds_ruled_out`
    entry whose evidence is only files the list already cites (no new
    fact; read inside the workspace `top`, default `ws`). `res` is the
    checked update (leads.check_leads). Refuses (LoopError); nothing is
    written."""
    if last is None or not applies(case) or not limits(ws, case)["on"]:
        return
    old = {x.get("id"): x for x in last.get("leads") or [] if isinstance(x, Mapping)}
    rows = [x for x in res.get("leads") or [] if isinstance(x, Mapping)]
    for x in rows:
        if x.get("id") not in old and x.get("state") in ("ruled-in", "ruled-out"):
            raise LoopError(
                f"leads: lead {x.get('id')} ({x.get('look')}) is new in this update and "
                f"already {leads_mod.STATES.get(x['state'], x['state'])}. A lead says what "
                "it would show either way before its check runs: send it as open first, "
                "then run it as a loop step")
    if ran:
        return
    moved = [x for x in rows if x.get("state") in MOVED_BY_A_STEP
             and (old.get(x.get("id")) or {}).get("state") != x.get("state")]
    # A kind ruled out with a file the list already cites is no new fact,
    # so it needs no step (also once the loop has used its step limit).
    top = Path(top) if top is not None else Path(ws).resolve()
    known = leads_mod.files_cited(last, top)
    new_kinds = [k for k in _changed_kinds(last, res.get("kinds_ruled_out"))
                 if not k.get("evidence") or any(
                     not isinstance(e, Mapping) or e.get("bad")
                     or leads_mod._file_key(e, top) not in known
                     for e in k.get("evidence") or [])]
    facts = new_facts(last, rows)
    if moved or facts or new_kinds:
        what = "; ".join(
            [f"lead {x.get('id')} is {leads_mod.STATES.get(x['state'], x['state'])} now"
             for x in moved]
            + ([f"{facts} new fact{'s' if facts != 1 else ''} cited"] if facts else [])
            + ([f"a kind of cause ruled out with a file the list does not cite yet "
                 f"({', '.join(str(k.get('kind')) for k in new_kinds)})"]
               if new_kinds else []))
        raise LoopError(
            f"leads: while the cheap loop runs, only a loop step moves a lead or cites a new "
            f"fact ({what}). Name the lead the step ran (\"ran\": N), so it counts against "
            "the loop's limits. Without \"ran\", an update may only add open leads, mark "
            "leads blocked, or rule a kind of cause out with a file the list already cites")


def _changed_kinds(last: Optional[Mapping[str, Any]], kinds: Any) -> list[dict[str, Any]]:
    """The `kinds_ruled_out` entries not in the last version as given
    (leads._kind_key: the root an item was cited from does not count): new
    ones, and old ones reworded or with an item added."""
    had = {leads_mod._kind_key(k) for k in (last or {}).get("kinds_ruled_out") or []
           if isinstance(k, Mapping)}
    return [dict(k) for k in kinds or []
            if isinstance(k, Mapping) and leads_mod._kind_key(k) not in had]


def _new_kinds(last: Optional[Mapping[str, Any]], kinds: Any) -> list[str]:
    """The kinds of cause newly ruled out: named in `kinds` and not in the
    last version's `kinds_ruled_out`. An old kind reworded is not new."""
    had = {str(k.get("kind")) for k in (last or {}).get("kinds_ruled_out") or []
           if isinstance(k, Mapping)}
    return [n for n in dict.fromkeys(str(k.get("kind")) for k in kinds or []
                                     if isinstance(k, Mapping)) if n not in had]


def _kind_facts(last: Optional[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]],
                kinds: Any, top: Optional[Path]) -> int:
    """How many files the `kinds_ruled_out` entries cite that neither the
    last version nor this update's leads cite (leads._file_key, inside the
    workspace `top`): new facts, as a lead's new citation is."""
    known = leads_mod.files_cited(last, top) | leads_mod.files_cited({"leads": rows}, top)
    new = {leads_mod._file_key(e, top) for k in _changed_kinds(last, kinds)
           for e in k.get("evidence") or []
           if isinstance(e, Mapping) and not e.get("bad") and isinstance(e.get("file"), str)}
    return len(new - known)


def step_did(last: Optional[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]],
             kinds: Any, top: Optional[Path] = None) -> dict[str, Any]:
    """What a loop step's update did to the list: {"facts" (new facts
    cited: new_facts, and files a `kinds_ruled_out` entry cites first),
    "settled" ([{lead, to}]: old leads it moved to a SETTLED state),
    "moved" (old leads whose state changed), "added" (new lead ids),
    "kinds" (the kinds of cause newly ruled out, by name: an old entry
    reworded, or spelled another way, rules nothing new out), "changed"
    (any of these)}. A step that changed none of these is refused
    (leads.update); one that cited no new fact and settled nothing ends
    the loop after it (useful). `top`: the workspace, for file spellings."""
    old = {x.get("id"): x for x in (last or {}).get("leads") or [] if isinstance(x, Mapping)}
    rows = [x for x in rows if isinstance(x, Mapping)]
    moved = [x for x in rows if x.get("id") in old
             and old[x.get("id")].get("state") != x.get("state")]
    settled = [{"lead": x.get("id"), "to": x.get("state")} for x in moved
               if x.get("state") in SETTLED]
    added = [x.get("id") for x in rows if x.get("id") not in old]
    new_k = _new_kinds(last, kinds)
    facts = new_facts(last, rows) + _kind_facts(last, rows, kinds, top)
    return {"facts": facts, "settled": settled, "moved": [x.get("id") for x in moved],
            "added": added, "kinds": new_k,
            "changed": bool(facts or moved or added or new_k)}


def new_facts(last: Optional[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]) -> int:
    """How many facts an update cited for the first time: per lead, the
    citations it had not made before (leads keep every one in `cited`)."""
    old = {x.get("id"): len(x.get("cited") or []) for x in (last or {}).get("leads") or []
           if isinstance(x, Mapping)}
    return sum(max(0, len(x.get("cited") or []) - old.get(x.get("id"), 0)) for x in rows)


def settled_words(settled: Sequence[Mapping[str, Any]], kinds: Sequence[str]) -> str:
    """"lead 2 (ruled out); kind of cause ruled out: traffic", or "none"."""
    bits = [f"lead {s.get('lead')} ({leads_mod.STATES.get(str(s.get('to')), s.get('to'))})"
            for s in settled]
    if kinds:
        bits.append(f"kind{'s' if len(kinds) != 1 else ''} of cause ruled out: "
                    + ", ".join(kinds))
    return "; ".join(bits) or "none"


def _entry(n: int, lead: Mapping[str, Any], *, after: str, lines: Sequence[str], facts: int,
           settled: Sequence[Mapping[str, Any]], kinds: Sequence[str],
           done: Mapping[str, Any], lim: Mapping[str, Any], at: str) -> str:
    one = leads_mod.one_line
    cost = str(lead.get("cost") or "")
    return "\n".join([
        f"### Loop step {n}, {at[:10]}: lead {lead.get('id')}, {one(lead.get('look'))}",
        "",
        f"- What it ran: {one(lead.get('uses'))} ({leads_mod.COSTS.get(cost, cost)})",
        f"- What it would show: {one(lead.get('shows'))}",
        f"- What it found: {one(after)}",
        f"- How the leads changed: {' '.join(lines) if lines else 'no change'}",
        f"- New facts cited: {facts}",
        f"- Leads settled: {settled_words(settled, kinds)}",
        f"- Limits: step {n} of at most {lim['steps']}; {done['captures']} of "
        f"{lim['captures']} captures for the finding",
        "", ""])


def log_step(ws: Path, case: Mapping[str, Any], text: str) -> str:
    """Add one entry to the plan's step log: under `## Step log`, before
    the case ledger when the ledger comes after it; at the end otherwise
    (with the heading, when the plan has none). Everything above the step
    log, and the ledger block, stays as approved (stages.check_scope).
    Returns the plan's path in the workspace."""
    from detectors.core import files
    from ascender.cases import stages
    plan = case.get("plan") or {}
    p = Path(ws) / str(plan.get("file"))
    body = p.read_text(encoding="utf-8")
    j = stages.heading_at(body, stages.STEP_LOG_HEADING)
    i = stages.heading_at(body, stages.LEDGER_HEADING)
    if j is None:
        body = body.rstrip("\n") + f"\n\n{stages.STEP_LOG_HEADING}\n\n" + text
    elif i is not None and i > j:
        head = body[:i].rstrip("\n") + "\n\n"
        body = head + text + body[i:]
    else:
        body = body.rstrip("\n") + "\n\n" + text
    files.atomic_write_text(p, body.rstrip("\n") + "\n")
    return str(plan.get("file"))


def record_step(ws: Path, q: store.LocalWorkQueue, case_id: str, lead: Mapping[str, Any], *,
                after: str, lines: Sequence[str], facts: int, leads_version: Any, by: str,
                settled: Sequence[Mapping[str, Any]] = (),
                kinds: Sequence[str] = ()) -> dict[str, Any]:
    """Count one loop step in case["loop"], add it to the plan's step log,
    and write one `loop-step` event. The step record keeps what the step
    settled (`settled`: [{lead, to}], the leads it moved to a SETTLED state;
    `kinds_ruled_out`: the kinds of cause it ruled out), so state can tell
    a step of use (useful). Returns {"step", "captures", "event"}."""
    ws = Path(ws)
    case = q.get(case_id)
    lim = limits(ws, case)
    done = counts(case)
    at = ledger.now_text()
    n = done["steps"] + 1
    capture = lead.get("cost") == "capture"
    done = dict(done, captures=done["captures"] + (1 if capture else 0))
    settled = [{"lead": s.get("lead"), "to": s.get("to")} for s in settled]
    kinds = [str(k) for k in kinds]
    text = _entry(n, lead, after=after, lines=lines, facts=facts, settled=settled, kinds=kinds,
                  done=done, lim=lim, at=at)
    plan_file = log_step(ws, case, text)
    last = {"step": n, "lead": lead.get("id"), "look": lead.get("look"),
            "cost": lead.get("cost"), "new_facts": int(facts), "settled": settled,
            "kinds_ruled_out": kinds, "at": at, "leads_version": leads_version}
    rnd = round_key(case)
    case["loop"] = {"study": plan_study(case), "round": rnd, "steps": n,
                    "captures": done["captures"], "last": last}
    ev = ledger.make(LOOP_EVENT, who=str(by), source="agent", cluster_id=case["cluster_id"],
                     pool_id=case["pool_id"], case_id=case_id,
                     key=["loop-step", plan_study(case), rnd, n], at=at,
                     detail={"step": n, "lead": lead.get("id"), "look": lead.get("look"),
                             "cost": lead.get("cost"), "new_facts": int(facts),
                             "settled": settled, "kinds_ruled_out": kinds,
                             "captures": done["captures"], "after": after,
                             "leads_version": leads_version, "study": plan_study(case),
                             "round": rnd,
                             "step_log": plan_file,
                             "limits": {k: lim[k] for k in standing_rule.LOOP_PARTS}})
    q.save(case)
    q.add_events(case_id, [ev])
    return {"step": n, "captures": done["captures"], "event": ev}
