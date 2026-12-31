"""The study's exits (the cheap-loop plan, phase 5).

When the cheap loop (ascender.cases.loop) stops and no lead is ruled in,
the study leaves by one of these exits. Each is checked by code before it
happens, and a refusal names every condition that is missing.

**Ask the owner a fact** (stages.ask_value and stages.ask_try_again call
fact_problems). Only once:

- every lead is ruled in, ruled out, set aside or blocked (a lead the
  owner vetoed is the owner's call, and does not count);
- no lead the session may run is open: a lead that waited for a setup fix
  that is ready now runs first;
- the question is about a lead `blocked: needs-person` (only a person
  knows it). `ask-value` names it (`--lead N`); `ask-try-again`, and the
  code's own "can't tell" question, may name it, else it is about every
  lead blocked so.

When the round's cheap loop stopped at a limit (the steps, the captures, a
step that cited no new fact and settled no lead: LIMIT_STOPS), no step can
run the open cheap leads it did not run in this round, and the way to run
them is a new round. So too for a cheap lead this round can't run at all
(loop.HELD: a method the plan's go does not name, the captures used up,
capture not on the standing rule). They are still open, so the ask is
refused until they are marked `blocked: needs-go` (the refusal says so);
the item then names them, under "Not run in this round", with what lets a
new round run each (new_round).

Whether to try again is the owner's choice that starts that new round, so
`ask-try-again` (and the code's own "can't tell" question) may be about
those leads (`--lead N`, else every one of them) when no lead is `blocked:
needs-person`. A value (`ask-value`) is still asked only about a lead only
a person knows.

The item shows the list and what each step found (leads.render_leads and
leads.steps_found). A finding with no leads list (one planned before the
list, or a value asked at Open about the checkout) asks as before.

**Spotlights** (`ascender case escalate ID --to spotlights --lead N`).
Allowed when the traffic, hardware, software-settings and measurement
leads are ruled out or blocked, and each of those four kinds of cause is
cleared: by a lead of that kind ruled out or blocked, or by a
`kinds_ruled_out` entry for it whose cited files pass the evidence check
now (a kind with no lead at all is not cleared; a vetoed lead neither
stops the exit nor clears its kind; the router kind is not one of the
four); the lead is a code lead (cost `code` or
`spotlights`) that names a `module` that is in the checkout and says what to
look for (`look_for`); and doctor says Spotlights (`spotlights-static`) is
available. Then the round is set aside, the new round's request is written
in the study (exits/round-N-spotlights.json), and the new plan names
`spotlights-static`. The new plan's go always asks the owner, never the
standing rule (owner's D4; so does any plan that names `spotlights-static`),
and so does its run (only a simulator run is ever approved under the rule).
After the go, the round's run is the Spotlights search: ascender.moving_on
names the launch step (write the request from the exit's file, submit,
prepare, `ascender case ask-launch`), not the cheap loop's study.

**Simulator (BLIS)** (`--to simulator --lead N --measured F --value V`).
Allowed when a software-settings lead names one setting to change
(`setting`, with the value it would set in `value` when it names one; a
capacity question, "load" or "one server fewer" or more, may also be a
traffic or hardware lead: #209, phase 7),
sim_check says yes for it, the problem was measured on the
real cluster (a cited fact: a saved snapshot file, the floor's or a
check's file, or a capture in the study's telemetry/, holding the value,
by the answer's own check), and the finding names a goal (a capacity
question needs none: load xk and one server fewer or more check every goal
of the pool; #487). Then the round is
set aside and the new round is at rung 2, carrying the leads list (it lives
with the finding). Its plan is approved under the standing rule's `plan`
step when that is on, and its run under `launch` when it fits the cost
limit and is the finding's first run (stages.record_plan, ask_launch).

sim_check's warnings (a value outside the ones BLIS was tested on) go with
the exit, and the round's draft answer is refused until it carries each,
word for word (draft_warning_problems).

**The twin's inputs** (#252). The rung 2 round's first box is the pool
twin of the problem's day, so the exit first reads the files that twin is
built from (twin_gap: the saved config, the router config, the pool's
servers; BLIS is not run). An input that is missing, say a pool that
shares its namespace and has no way to tell its pods apart, refuses the
exit until it is fixed: else the round would go up to rung 2 only to stop
at the twin. A pool the saved twin can't represent (servers that disagree,
a layout BLIS has no place for) means the simulator can't answer, as below:
the rung 3 hand-off, else the idea is named untested.

**No answer.** When sim_check can't answer (a ToolError: BLIS's field list
was not made on this machine, or came from another binary), every exit
that reads it is refused. A setup gap is never "can't model it".

**Can't model it.** When sim_check says no, no effect or not established
for the setting:

- a rung 3 hand-off (`--to rung3 --lead N --rung3-case F`), when the
  sim2real hand-off check (G6) passes on the rung 3 case F (it is written to
  the study's sim2real/rung3-case.json, which the check reads); the new round
  is at rung 3, and its hand-off needs the owner's own go (ascender.cases.
  rung3);
- otherwise the answer names the idea as untested, with the reason, for the
  operators (`ascender case untested ID --lead N`): the idea is recorded on
  the finding, and the draft answer is refused until it names the setting.

**The twin failed** (issue #209). At a rung 2 round, sim_check says yes,
but the simulator can still fail to answer: BLIS refused the pool twin, or
the twin's check failed (say, it missed the day's TTFT) or scored nothing
(twin_failed). That reason is the round's answer: the idea is named as
untested with it (`ascender case untested ID --lead N`), and the draft
answer is refused until it names the setting. A rung 3 hand-off starts from
a rung 1 study, so it is not offered from here.

**No effect.** When sim_check says no effect (BLIS proves the setting can't
change the result), the exits treat it like no, and the lead can also be
ruled out with BLIS's proof: `ascender case sim-check ID --lead N` writes
BLIS's answer to the study's sim-check/lead-N.json, a file the leads list
can cite (value "no effect"). It writes no other answer: "not established"
(say, BLIS thinks the setting has no effect but has not proven it) rules
nothing out. It reads BLIS's field list only, needs no go and is safe
unattended.

Every escalation first checks that the plan's scope is as approved
(stages.check_scope). It starts a new round from a rung 1 study at its run:
the old round is set aside (stages.set_aside_round, as a reopen does), the
finding goes back to Plan with `escalation` on it, and record_plan checks
the new plan against it (the rung, the setting, the method). One
`escalated` event; an idea named untested is one `idea-untested` event.
The same exit is refused from the round it started. When the owner sends
that round's plan back, the escalation is marked `sent_back` (set_sent_back,
named in the `plan-reworked` event): the new plan no longer has to match it,
so the owner may say "no Spotlights".

A refused exit writes nothing: the rung 3 case file the hand-off check
reads is put back as it was when the check does not pass.

Imports nothing heavy at the top.
"""
from __future__ import annotations

import glob
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import ledger
from ascender.cases import leads as leads_mod, loop as loop_mod, store

#: The exits that start a new round, and the rung each new round is at.
ESCALATE_TO = {"spotlights": 1, "simulator": 2, "rung3": 3}
#: Each exit in plain words.
EXIT_WORDS = {"fact": "asking the owner a fact", "spotlights": "a Spotlights search of the code",
              "simulator": "a simulator run (BLIS)", "rung3": "a rung 3 hand-off",
              "untested": "naming the idea as untested"}
#: The method a Spotlights round names (doctor.METHODS).
SPOTLIGHTS_METHOD = "spotlights-static"
#: The kinds of cause ruled out or blocked before Spotlights.
SPOTLIGHTS_KINDS = ("traffic", "hardware", "software-settings", "measurement")
#: The kinds of lead a capacity question may be (#209, phase 7).
CAPACITY_KINDS = ("traffic", "hardware", "software-settings")
#: The kinds of lead that may name one setting to change: a router lead
#: names a router setting (a path in the EPP's config; #209).
SETTING_KINDS = ("software-settings", "router")
#: The lead costs that point at the code.
CODE_COSTS = ("code", "spotlights")
#: The states a lead is closed in, for a fact asked of the owner.
CLOSED = ("ruled-in", "ruled-out", "set-aside", "blocked")
#: The cheap loop's stops at a limit (ascender.cases.loop.STOPS): the cheap
#: leads it did not run are left for a new round, so they are marked
#: `blocked: needs-go` before the owner is asked.
LIMIT_STOPS = ("steps", "no-new-fact", "captures")
#: The events (ascender/report.py lists them).
ESCALATED_EVENT = "escalated"
UNTESTED_EVENT = "idea-untested"
#: Where the new round's request is written, in the study.
REQUESTS = "exits"
#: Where BLIS's answer for a lead's setting is written, in the study
#: (sim_check_file): a file the leads list can cite.
SIM_CHECK_DIR = "sim-check"
SIM_CHECK_SCHEMA = "sim-check/1"
REQUEST_SCHEMA = "exit-request/1"
#: Where a measured fact may sit, in the study: the floor, a toolbox check,
#: a capture.
MEASURED_IN_STUDY = ("floor.json", "checks", "telemetry")


class ExitError(store.CaseError):
    pass


# --------------------------------------------------------------------------- #
# Small readers
# --------------------------------------------------------------------------- #


def _rows(ws: Path, case: Mapping[str, Any]) -> Optional[list[dict[str, Any]]]:
    """The finding's leads, or None when it has no list (or it can't be
    read: see _unread)."""
    doc = leads_mod.read(ws, str(case["case_id"]))
    if not doc or not doc.get("leads"):
        return None
    return [dict(x) for x in doc["leads"]]


def _unread(ws: Path, case: Mapping[str, Any], rows: Optional[Sequence[Any]]) -> list[str]:
    """[why] when the finding had a leads list that can't be read now, else
    []. An exit must not take a list it could not read as no list."""
    if rows:
        return []
    why = leads_mod.list_problem(ws, str(case["case_id"]))
    return [f"the leads list can't be read: {why}"] if why else []


def _name(x: Mapping[str, Any]) -> str:
    return f"lead {x.get('id')} ({leads_mod.one_line(x.get('look'))})"


def _vetoed(x: Mapping[str, Any]) -> bool:
    return leads_mod.mark_of(x) == "veto"


def _lead(rows: Sequence[Mapping[str, Any]], lead: Any) -> Optional[dict[str, Any]]:
    lid = leads_mod.lead_number(lead)
    return next((dict(x) for x in rows if x.get("id") == lid), None) if lid else None


def study_row(case: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The study the plan is in (else the one study), with its checkout."""
    rows = [s for s in case.get("studies") or [] if isinstance(s, Mapping)
            and s.get("role") != "sim2real"]
    want = (case.get("plan") or {}).get("study")
    for s in rows:
        if s.get("path") == want:
            return s
    return rows[0] if len(rows) == 1 else None


def _study(ws: Path, case: Mapping[str, Any]) -> Path:
    row = study_row(case)
    if row is None:
        raise ExitError(f"{case['case_id']} has no study to leave from")
    return Path(ws) / str(row["path"])


_ROUTER_PREFIX = re.compile(r"^(?:epp|router)\s*[:.]\s*\S", re.I)
_CAMEL_OR_INDEX = re.compile(r"[a-z][A-Z]|\[\d+\]")


def router_shaped(name: str) -> bool:
    """Whether a setting is a router setting by its shape alone: a name after
    `epp:` (or `router:`), or one path with a camelCase part or an index
    (vLLM's names are snake_case). sim_check.router_path says the same, and
    also knows the plugin parameters BLIS's router index names; this one
    needs no BLIS facts, so `ascender move-on` can ask it (it loads no
    investigation code)."""
    t = str(name).strip().strip("`'\"").strip()
    if _ROUTER_PREFIX.match(t):
        return True
    return bool(t) and " " not in t and bool(_CAMEL_OR_INDEX.search(t))


def router_lead(x: Mapping[str, Any]) -> Optional[str]:
    """The one router setting a lead names, or None: a router lead's
    setting, or a software-settings lead's setting shaped like a router
    path (router_shaped). A lead ruled out or vetoed names none."""
    if x.get("kind") not in SETTING_KINDS or _vetoed(x) or x.get("state") == "ruled-out":
        return None
    setting = leads_mod.one_line(x.get("setting"))
    if not setting or not _one_setting(setting):
        return None
    name = setting.split("=", 1)[0] if " " not in setting else setting
    if x.get("kind") != "router" and not router_shaped(name):
        return None
    return setting


def router_escalation(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    """The router setting a round started by the simulator exit is for, or
    None: its plan must ask sim_check for it on the pool twin of the
    problem's day (stages.record_plan), so, after a re-baseline, that twin
    is built again before the plan (`ascender move-on`). A round the owner
    sent back is the owner's to shape. Reads only."""
    esc = case.get("escalation")
    if not isinstance(esc, Mapping) or esc.get("to") != "simulator" or esc.get("sent_back") \
            or not esc.get("setting"):
        return None
    rows = (leads_mod.read(ws, case["case_id"]) or {}).get("leads") or []
    x = next((r for r in rows if isinstance(r, Mapping)
              and str(r.get("id")) == str(esc.get("lead"))), None)
    if x is not None and x.get("kind") == "router":
        return str(esc["setting"])
    setting = str(esc["setting"])
    name = setting.split("=", 1)[0] if " " not in setting else setting
    return setting if router_shaped(name) else None


def _one_setting(setting: str) -> bool:
    """One setting, not a list of them."""
    low = f" {setting.lower()} "
    return not any(c in setting for c in ",;") and " and " not in low and " or " not in low


# --------------------------------------------------------------------------- #
# Ask the owner a fact
# --------------------------------------------------------------------------- #


def _loop_now(ws: Path, case: Mapping[str, Any],
              environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The cheap loop's state for this round (loop.state), read as at the
    run: also at the draft and the verdict (the round's loop record and
    approved plan are still there)."""
    view = dict(case)
    if view.get("status") == "open" and view.get("stage") in ("run", "draft-answer",
                                                              "verdict"):
        view["stage"] = "run"
    return loop_mod.state(Path(ws), view, environ=environ)


def loop_stopped(ws: Path, case: Mapping[str, Any],
                 environ: Optional[Mapping[str, str]] = None,
                 st: Optional[Mapping[str, Any]] = None) -> Optional[dict[str, Any]]:
    """The cheap loop's state when this round's loop stopped at a limit
    (LIMIT_STOPS), else None. `st`: the state read already (_loop_now)."""
    st = dict(st) if st is not None else _loop_now(ws, case, environ)
    return st if st.get("on") and st.get("stop") in LIMIT_STOPS else None


def not_run(rows: Sequence[Mapping[str, Any]], st: Optional[Mapping[str, Any]]
            ) -> tuple[list[Mapping[str, Any]], str]:
    """The cheap leads the loop did not run because of a limit, marked
    `blocked: needs-go` for a new round, and that limit in plain words. `st`
    is the loop's state (_loop_now). A limit: the loop stopped at one
    (LIMIT_STOPS), or, for a capture lead, the finding had all the captures
    the loop allows (once those leads are marked, the loop's own stop is "no
    lead it may run"). ([], "") with none."""
    if not st or not st.get("on"):
        return [], ""
    lim = st.get("limits") or {}
    stop = st.get("stop") in LIMIT_STOPS
    capped = int(st.get("captures") or 0) >= int(lim.get("captures") or 0)
    out = [x for x in rows if not _vetoed(x) and x.get("state") == "blocked"
           and x.get("blocked") == "needs-go" and str(x.get("cost") or "") in loop_mod.CHEAP
           and (stop or (capped and x.get("cost") == "capture"))]
    if not out:
        return [], ""
    why = (str(st.get("why") or "").removeprefix("the loop stopped: ") if stop
           else loop_mod.STOPS["captures"])
    return out, why


#: What lets a new round run a lead this round can't run at all (loop.HELD),
#: in plain words.
NEW_ROUND_HOW = {
    "method": "A new round whose plan names that method can run it.",
    "captures": ("A new round can run it only under a higher capture limit: the new plan's, "
                 "up to the one in cluster.yaml (captures count for the whole finding)."),
    "needs-go": ("The loop runs a capture only while the standing rule covers capture: once "
                 "you turn it on (`ascender standing-rule on --who NAME`), a new round can "
                 "run it."),
}


def new_round(rows: Sequence[Mapping[str, Any]], st: Optional[Mapping[str, Any]]
              ) -> list[dict[str, Any]]:
    """The cheap leads marked `blocked: needs-go` that only a new round can
    run, best first: each {"lead": the row, "why": why this round can't run
    it, "how": what lets a new round run it}. They are the leads the loop did
    not run because it stopped at a limit (not_run), and those this round
    can't run at all (loop.state's "held": a method the plan's go does not
    name, the captures used up, capture not on the standing rule). `st` is
    the loop's state (_loop_now). [] with none."""
    if not st or not st.get("on"):
        return []
    held = {h.get("lead"): h for h in st.get("held") or []}
    left, why = not_run(rows, st)
    ids = {x.get("id") for x in left}
    out = []
    for x in rows:
        if _vetoed(x):
            continue
        h = held.get(x.get("id"))
        if h is not None and h.get("reason") in NEW_ROUND_HOW:
            out.append({"lead": x, "why": str(h.get("why") or ""),
                        "how": NEW_ROUND_HOW[str(h["reason"])]})
        elif x.get("id") in ids:
            out.append({"lead": x, "why": why, "how": "A new round can run it."})
    return out


def _cheap_open(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [x for x in rows if x.get("state") not in CLOSED
            and str(x.get("cost") or "") in loop_mod.CHEAP]


def fact_problems(ws: Path, case: Mapping[str, Any], lead: Any = None, *,
                  need_lead: bool = False,
                  environ: Optional[Mapping[str, str]] = None
                  ) -> Optional[tuple[list[str], list[int]]]:
    """Whether a fact may be asked of the owner now (module docstring).
    None when the finding has no leads list (it asks as before). Else
    (problems, the leads the question is about); no problems: it may be
    asked. `need_lead`: the question must name its lead (ask-value).

    Every lead is closed first, also when this round's loop stopped at a
    limit: a cheap lead it did not run is then marked `blocked: needs-go`
    (only a new round can run it, and the item names it: ask_section).
    Without `need_lead` (whether to try again), the question may be about
    those leads (new_round) when no lead is blocked needs-person."""
    ws = Path(ws)
    rows = _rows(ws, case)
    if rows is None:
        unread = _unread(ws, case, rows)
        return (unread, []) if unread else None
    cid = str(case["case_id"])
    problems: list[str] = []
    live = [x for x in rows if not _vetoed(x)]
    st = _loop_now(ws, case, environ)
    stopped = loop_stopped(ws, case, st=st)
    open_ = [x for x in live if x.get("state") not in CLOSED]
    if open_:
        if stopped:
            cheap = _cheap_open(open_)
            why = str(stopped["why"]).removeprefix("the loop stopped: ")
            because = (f"The loop stopped ({why}), so it can't run "
                       + ", ".join(f"lead {x.get('id')}" for x in cheap) + " in this round")
        else:
            # Open cheap leads this round can't run at all (loop.HELD).
            cant = {r.get("lead"): str(r.get("why") or "") for r in st.get("left") or []
                    if r.get("reason") in loop_mod.HELD}
            cheap = [x for x in open_ if x.get("id") in cant]
            because = "This round can't run " + "; ".join(
                f"lead {x.get('id')} ({cant[x.get('id')]})" for x in cheap)
        rest = [x for x in open_ if x not in cheap]
        text = ("every lead is ruled in, ruled out, set aside or blocked before the owner is "
                "asked: " + "; ".join(f"{_name(x)} is still {x.get('state') or 'open'}"
                                      for x in open_))
        if not cheap:
            text += " (run it, or mark it with why)"
        else:
            it = "it" if len(cheap) == 1 else "them"
            text += (f". {because}: mark {it} `blocked: needs-go`, with why (a new round can "
                     f"run {it})")
            if rest:
                text += (". Run " + ", ".join(f"lead {x.get('id')}" for x in rest)
                         + ", or mark it with why")
        problems.append(text)
    # A lead the session may run now: one that waited for a setup fix that
    # is ready now. With the loop on, loop.state says which (its rules: the
    # plan's methods, the capture limit, the standing rule); after a limit
    # stop, no lead runs in this round.
    if st.get("on"):
        ids = set() if stopped else set(st.get("runnable") or [])
        again = [x for x in live if x.get("state") == "blocked" and x.get("id") in ids]
        how = ("so run it first" if case.get("stage") == "run" else
               "so run it first; past the run, mark it `blocked: needs-go`, with why (a new "
               "round can run it)")
    else:
        seen: dict[Any, Any] = {}
        again = [x for x in live if x.get("state") == "blocked"
                 and x.get("blocked") == "needs-setup" and x.get("need")
                 and loop_mod._ability(ws, str(x["need"]), x.get("token_env"), environ,
                                       seen).get("ready")]
        how = ("so run it first if the plan's go covers it; else mark it `blocked: "
               "needs-go`, with why")
    if again:
        problems.append(
            "no lead the session may run is left open: "
            + "; ".join(f"{_name(x)} waited for a setup fix ({x.get('need')}) that is ready "
                        "now" for x in again) + f", {how}")
    person = [x for x in live if x.get("state") == "blocked"
              and x.get("blocked") == "needs-person"]
    # The cheap leads only a new round can run: whether to try again may be
    # about them, also with no lead only a person knows.
    later = [] if need_lead else [int(i["lead"]["id"]) for i in new_round(live, st)]
    about: list[int] = []
    if lead is not None:
        x = _lead(rows, lead)
        if x is None:
            problems.append(f"the question is about lead {lead}, which is not on the list")
        elif _vetoed(x):
            problems.append(f"the question is about {_name(x)}, which the owner vetoed")
        elif x.get("id") in later:
            about = [int(x["id"])]
        elif not (x.get("state") == "blocked" and x.get("blocked") == "needs-person"):
            problems.append(
                f"the question is about a lead blocked because only a person knows it "
                f"(`blocked: needs-person`), and {_name(x)} is "
                f"{leads_mod.state_words(x)}")
        else:
            about = [int(x["id"])]
    elif need_lead:
        problems.append(
            "say which lead the question is about (--lead N): a lead blocked because only "
            "a person knows it (`blocked: needs-person`)"
            + (f"; {', '.join(_name(x) for x in person)} {'is' if len(person) == 1 else 'are'}"
               " blocked so" if person else ""))
    elif not person and later:
        # The loop could not run these in this round: whether to try again
        # is about them (the item names them: ask_section).
        about = later
    elif not person:
        # At the verdict (whether to try again is asked only there): the
        # answer is final, so the way out is a lead, or another verdict.
        problems.append(
            "the question is about a lead blocked because only a person knows it, and no "
            "lead is (`blocked: needs-person`). If a person could tell what is missing, add "
            "it as a lead blocked so, saying what it would show (`ascender case leads "
            f"{cid} --file F`), then ask again. If nobody can, the leads found enough to "
            "give another verdict: give that one")
    else:
        about = [int(x["id"]) for x in person]
    return problems, about


def fact_refusal(problems: Sequence[str], what: str) -> str:
    return (f"{what} is refused: a fact is asked of the owner only after every cheap step: "
            + "; ".join(problems) + ". Nothing was written.")


def ask_section(ws: Path, case: Mapping[str, Any],
                environ: Optional[Mapping[str, str]] = None) -> str:
    """What each step found, for the item, and the leads only a new round
    can run (new_round), each with why and what lets a new round run it
    (empty with neither)."""
    cid = str(case["case_id"])
    out = leads_mod.steps_found(store.LocalWorkQueue(ws).events(cid))
    later = new_round(_rows(ws, case) or [], _loop_now(ws, case, environ))
    if later:
        out = "\n\n".join(x for x in (out, (
            "## Not run in this round\n\nThe cheap loop did not run these leads in this "
            "round. Trying again starts a new round.\n\n"
            + "\n".join(f"- {_name(i['lead'])}: {i['why']}. {i['how']}" for i in later)))
            if x)
    return out


# --------------------------------------------------------------------------- #
# The escalations: Spotlights, the simulator, rung 3
# --------------------------------------------------------------------------- #


def _code_lead(ws: Path, case: Mapping[str, Any], x: Optional[Mapping[str, Any]], lead: Any,
               problems: list[str]) -> Optional[str]:
    """The checkout's folder or file the code lead names, when it is there."""
    if x is None:
        problems.append(f"lead {lead} is not on the leads list")
        return None
    if str(x.get("cost")) not in CODE_COSTS:
        problems.append(f"Spotlights searches the code, so the lead is a code lead (cost "
                        f"code or spotlights); {_name(x)} costs {x.get('cost')}")
    if _vetoed(x) or x.get("state") == "ruled-out":
        problems.append(f"{_name(x)} is {'vetoed' if _vetoed(x) else 'ruled out'}")
    if not x.get("look_for"):
        problems.append(f"{_name(x)} does not say what to look for (\"look_for\" in the leads "
                        "list)")
    module = x.get("module")
    if not module:
        problems.append(f"{_name(x)} names no module (\"module\": the folder or file in the "
                        "checkout, slash-form)")
        return None
    from ascender.investigation.runtime import contracts as RC
    if not RC.is_module_name(str(module)):
        # The Spotlights request names it as is (semantics.include), and the
        # runtime takes only this shape (contracts.QN_RE, which the adapter
        # uses too).
        problems.append(
            f"module {module} is not a name Spotlights takes: parts of lower-case letters, "
            "digits and _, joined by / (say, pkg/router: the folder pkg/router, or the file "
            "pkg/router.go), with no file ending, dot or dash")
        return None
    row = study_row(case) or {}
    if not row.get("checkout"):
        problems.append(f"the study has no checkout to find module {module} in")
        return None
    top = (Path(ws) / str(row["checkout"])).resolve()
    p = (top / str(module)).resolve()
    try:
        p.relative_to(top)
    except ValueError:
        problems.append(f"module {module} is outside the checkout")
        return None
    if p == top:
        problems.append(f"module {module} is the whole checkout: name a folder or file in it")
        return None
    if not (p.exists() or any(p.parent.glob(glob.escape(p.name) + ".*"))):
        problems.append(f"module {module} is not in the checkout ({row['checkout']})")
        return None
    return str(module)


def _setting_lead(x: Optional[Mapping[str, Any]], lead: Any, problems: list[str]
                  ) -> Optional[str]:
    """The one setting the software-settings lead names. A capacity question
    (load xk, one server fewer or more; #209, phase 7) may also be a
    traffic or hardware lead's, and a router setting (a path in the EPP's
    config) a router lead's: sim_check's answer then says whether BLIS
    takes it."""
    from ascender.investigation import sim_check as SC
    if x is None:
        problems.append(f"lead {lead} is not on the leads list")
        return None
    cap = SC.capacity(SC._split(leads_mod.one_line(x.get("setting")))[0])
    kinds = CAPACITY_KINDS if cap is not None else SETTING_KINDS
    if x.get("kind") not in kinds:
        also = (" (or, for a capacity question, a traffic or hardware lead)" if cap else
                " (or a router lead that names one router setting)")
        problems.append(f"the lead is a software-settings lead that names one setting to "
                        f"change{also}; {_name(x)} is about {x.get('kind')}")
    if _vetoed(x) or x.get("state") == "ruled-out":
        problems.append(f"{_name(x)} is {'vetoed' if _vetoed(x) else 'ruled out'}")
    setting = leads_mod.one_line(x.get("setting"))
    if not setting:
        problems.append(f"{_name(x)} names no setting to change (\"setting\" in the leads "
                        "list)")
        return None
    if not _one_setting(setting):
        problems.append(f"{_name(x)} names more than one setting ({setting}): name one")
        return None
    return setting


def _sim_check(tools: Any, setting: str, problems: list[str], x: Optional[Mapping[str, Any]],
               *, ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    """sim_check's answer for the lead's setting, with the value the lead
    would set (its `value`, when it names one), and the finding's pool twin
    when one was built in its study for the problem's day (`ascender sim
    twin`), so a router setting gets BLIS's own answer. No answer (a ToolError: say, BLIS's
    field list was not made on this machine) is a problem, so the exit is
    refused: a setup gap is never "can't model it"."""
    from ascender import study_tools as tools_mod
    from ascender.sim import twin as twin_mod
    value = leads_mod.one_line((x or {}).get("value")) or None
    twin = twin_mod.for_problem_day(ws, case)
    try:
        return dict(tools.sim_check(setting, value=value,
                                    **({"twin": twin} if twin is not None else {})))
    except (tools_mod.ToolError, tools_mod.Refused) as exc:
        problems.append(f"sim_check could not answer for {setting}: {exc}")
        return {"setting": setting, "answer": None, "why": str(exc)}


def twin_step(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    """The command that builds the finding's pool twin for its problem day
    (its baseline snapshot), when no twin of that day is in its study and
    building one was not found unfit for that day; else None. A router
    setting gets sim_check's answer only from the twin (`blis run --check`
    with the change written in), so this comes before the simulator exit
    (`ascender move-on` names it)."""
    from ascender.sim import twin as twin_mod
    day = (case.get("baseline") or {}).get("snapshot_id")
    sp = twin_mod.study_of(ws, case)
    if not day or sp is None or twin_mod.of_day(sp, day) is not None:
        return None
    bad = twin_mod.read_unfit(sp)
    if bad is not None and bad.get("box") == "twin" and bad.get("day") == day:
        return None
    return f"ascender sim twin --case {case['case_id']} --day {day}"


def twin_blocked(ws: Path, case: Mapping[str, Any],
                 environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Why a rung 1 study can't have the pool twin of its problem day for
    now, or None: its last try (`ascender sim twin`) was refused since the
    newest snapshot day and repos.yaml (a setup gap, say no pinned BLIS
    binary, or a BLIS release move waiting for the owner's recheck), or
    this session may not build it (unattended, with the standing rule's
    launch step not covered; standing_rule.session_may). Then the study
    goes on without it, as before the twin step: sim_check's answer for a
    router setting stays "not established", and the idea may be named
    untested with this reason. Reads only."""
    from ascender import standing_rule
    from ascender.cases import holds
    tried = holds.refused_since(ws, case, "twin")
    if tried is not None:
        return f"building it was refused ({tried['since'] or 'its last try'}): {tried['refusal']}"
    ok, why = standing_rule.session_may(ws, "twin", environ)
    return None if ok else why


def _router_twin_problem(ws: Path, case: Mapping[str, Any], sc: Mapping[str, Any],
                         setting: str) -> Optional[str]:
    """Why the answer for a router setting is not BLIS's yet: no pool twin
    of the problem's day was built to check it on, and it can be built now
    (twin_blocked). None otherwise."""
    if sc.get("kind") != "router" or sc.get("answer") not in (None, "not established"):
        return None
    cmd = twin_step(ws, case)
    if cmd is None or twin_blocked(ws, case) is not None:
        return None
    return (f"{setting} is a router setting, and sim_check answers for it only from the "
            f"finding's pool twin of its problem day, which is not built yet: build it first "
            f"(`{cmd}`, from the saved config and `blis run --check` only; `ascender move-on "
            f"--case {case['case_id']}` names that step for a router lead: give the lead the "
            "kind router), then ask again")


def twin_gap(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Why the pool twin of the finding's problem day can't be built from
    the files saved for it, before a rung 2 round is started for it (#252:
    a round went up to rung 2 only to stop at its twin). Reads the files the
    twin takes (twin.saved_inputs: the saved config, the router config, the
    pool's servers); BLIS is not run. {"day", "why", "unfit"}: `unfit` when
    the pool as saved can't be a twin at all (or a try of that day found it
    so), else an input that is missing and can be fixed, say a server_label
    in cluster.yaml. None when the twin of that day is built, the finding
    names no day, or the saved files hold what the twin needs. Reads only."""
    from ascender.sim import twin as twin_mod
    day = (case.get("baseline") or {}).get("snapshot_id")
    if not day or twin_mod.for_problem_day(ws, case) is not None:
        return None
    bad = twin_mod.read_unfit(twin_mod.study_of(ws, case))
    if bad is not None and bad.get("box") == "twin" and bad.get("day") == day:
        return {"day": day, "why": str(bad.get("why")), "unfit": True}
    try:
        twin_mod.saved_inputs(ws, str(case.get("pool_id")), str(day))
    except twin_mod.Unfit as e:
        return {"day": day, "why": str(e), "unfit": True}
    except twin_mod.TwinError as e:
        return {"day": day, "why": str(e), "unfit": False}
    except (OSError, ValueError) as e:
        return {"day": day, "why": f"the config saved for {day} can't be read ({e})",
                "unfit": False}
    return None


def _twin_gap_problem(case: Mapping[str, Any], gap: Mapping[str, Any], lead: Any) -> str:
    """The simulator exit's refusal for twin_gap, in words."""
    cid = case["case_id"]
    if gap["unfit"]:
        return (f"the pool twin of the problem's day ({gap['day']}) can't represent the pool: "
                f"{gap['why']}. So the simulator can't answer, and a rung 2 round would stop "
                f"at its twin: a rung 3 hand-off (--to rung3) if its check passes, else name "
                f"the idea as untested (`ascender case untested {cid} --lead {lead}`)")
    return (f"a rung 2 round would stop at the pool twin of the problem's day "
            f"({gap['day']}): {gap['why']}. Fix that first (cluster.yaml, say), then take "
            "this exit again")


def _measured(ws: Path, sp: Path, measured: Optional[Mapping[str, Any]],
              problems: list[str]) -> Optional[dict[str, Any]]:
    """The fact that the problem was measured on the real cluster: a saved
    snapshot file, or the floor's, a check's or a capture's file in the study,
    holding the value by the answer's own check (leads.evidence_problem)."""
    if not measured or not measured.get("file"):
        problems.append("the problem was measured on the real cluster: cite that fact "
                        "(--measured FILE --value V: a saved snapshot file, the floor's or a "
                        "check's file, or a capture in the study's telemetry/)")
        return None
    from ascender.investigation import validate_answer as va
    item = {"file": str(measured["file"]), "value": measured.get("value")}
    p = va.resolve_path(item["file"], sp).resolve()
    where = None
    for base in [Path(ws).resolve() / "snapshots"] + [sp.resolve() / n
                                                       for n in MEASURED_IN_STUDY]:
        if p == base or base in p.parents:
            where = base
            break
    if where is None:
        problems.append(f"{item['file']} is not a measured fact from the cluster: cite a saved "
                        "snapshot file, the floor's or a check's file, or a capture in the "
                        "study's telemetry/")
        return None
    why = leads_mod.evidence_problem(item, sp)
    if why:
        problems.append(f"the measured fact: {why}")
        return None
    return item


def _goal(case: Mapping[str, Any], problems: list[str],
          setting: Optional[str] = None) -> Optional[str]:
    """The finding's goal, which the simulator run is measured against. A
    capacity question (load xk, one server fewer or more) needs none: it
    checks every goal of the pool (#487)."""
    from ascender.investigation import sim_check as SC
    g = (case.get("goal") or {}).get("goal_id")
    if not g and not (setting and SC.capacity(SC._split(setting)[0]) is not None):
        problems.append("the finding names a goal (goals.json): the simulator run is measured "
                        "against it")
    return g


def _kinds_not_cleared(ws: Path, case: Mapping[str, Any],
                       rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """The kinds of cause in SPOTLIGHTS_KINDS not cleared yet, each with why
    in plain words. A kind is cleared by a lead of that kind ruled out or
    blocked, or by a `kinds_ruled_out` entry for it whose evidence passes
    the check now (leads.kind_ruled_out_problem). A kind with a lead still
    open (or set aside) is left out here: the open-lead check names it, and
    that lead clears it once ruled out or blocked. A vetoed lead is not run
    (Ascender holds nothing on it), so it neither stops the exit nor clears
    its kind."""
    doc = leads_mod.read(ws, str(case["case_id"])) or {}
    row = study_row(case)
    default = Path(ws) / str(doc.get("study") or (row or {}).get("path") or "")
    entries = [k for k in doc.get("kinds_ruled_out") or [] if isinstance(k, Mapping)]
    out = []
    for kind in SPOTLIGHTS_KINDS:
        mine = [x for x in rows if x.get("kind") == kind]
        if any(not _vetoed(x) for x in mine):
            continue
        bad = []
        for k in entries:
            if k.get("kind") != kind:
                continue
            why = leads_mod.kind_ruled_out_problem(k, Path(ws), default)
            if why is None:
                break
            if any(isinstance(e, Mapping) and not e.get("root")
                   for e in k.get("evidence") or []):
                # Saved before entries named their study: read from the
                # list's last study, which may not be the one it came from.
                why += (" (the entry names no study, so its file is read from the leads "
                        "list's last study: cite the fact again from a file in this study)")
            bad.append(why)
        else:
            vetoed = [f"lead {x.get('id')}" for x in mine]
            whys = [("no lead of this kind" if not vetoed else
                     ", ".join(vetoed) + (" is" if len(vetoed) == 1 else " are")
                     + " vetoed, which clears nothing")]
            whys += ([f"its \"kinds_ruled_out\" entry does not count: {b}" for b in bad]
                     or ["no \"kinds_ruled_out\" entry for it"])
            out.append((kind, "; ".join(whys)))
    return out


def spotlights_problems(ws: Path, case: Mapping[str, Any], lead: Any, *, tools: Any
                        ) -> tuple[list[str], dict[str, Any]]:
    rows = _rows(ws, case) or []
    problems: list[str] = _unread(ws, case, rows)
    if not rows and not problems:
        problems.append("the finding has no leads list, so nothing says the cause is in the "
                        "code")
    left = [x for x in rows if x.get("kind") in SPOTLIGHTS_KINDS and not _vetoed(x)
            and x.get("state") not in ("ruled-out", "blocked")]
    if left:
        problems.append("the traffic, hardware, software-settings and measurement leads are "
                        "ruled out or blocked first: " + "; ".join(
                            f"{_name(x)} is {leads_mod.state_words(x)}" for x in left))
    if rows:
        not_cleared = _kinds_not_cleared(ws, case, rows)
        if not_cleared:
            problems.append(
                "each of these four kinds of cause (traffic, hardware, software-settings, "
                "measurement) is cleared first, and "
                + ("this one is" if len(not_cleared) == 1 else
                   f"these {len(not_cleared)} are") + " not: "
                + "; ".join(f"{k} ({why})" for k, why in not_cleared)
                + ". To clear a kind, rule out a lead of that kind (or mark it blocked), "
                "with why and the file that shows it, or add a \"kinds_ruled_out\" entry for "
                "it to the leads list: {kind, why, evidence: [{file, value}]}, citing a file "
                f"that holds the value (`ascender case leads {case['case_id']} --file F`). "
                "While the cheap loop runs, only a loop step's update (\"ran\": N) rules a "
                "lead out or adds an entry that cites a new file; an update without \"ran\" "
                "may add an entry whose evidence is a file the leads list already cites (no "
                "new fact, so no loop step is needed, also once the loop has no step left). "
                "Once the loop has no step left and no file the list cites shows it, add a "
                "lead of that kind marked blocked instead (\"blocked\": \"needs-go\", with "
                "why), so a new round can run it")
    x = _lead(rows, lead)
    module = _code_lead(ws, case, x, lead, problems) if rows else None
    info: dict[str, Any] = {"module": module, "look_for": (x or {}).get("look_for")}
    row = study_row(case) or {}
    if row.get("checkout"):
        from ascender import study_tools as tools_mod
        try:
            m = (tools.methods(Path(ws) / str(row["checkout"])) or {}).get(SPOTLIGHTS_METHOD) \
                or {}
        except (tools_mod.ToolError, tools_mod.Refused) as exc:
            m = {"available": False, "reason": f"doctor could not tell: {exc}"}
        if not m.get("available"):
            problems.append(f"doctor says Spotlights ({SPOTLIGHTS_METHOD}) is not available: "
                            f"{m.get('reason') or 'no reason given'}")
    return problems, info


def simulator_problems(ws: Path, case: Mapping[str, Any], lead: Any, *, tools: Any,
                       measured: Optional[Mapping[str, Any]]
                       ) -> tuple[list[str], dict[str, Any]]:
    from ascender.investigation import sim_check as SC
    rows = _rows(ws, case) or []
    problems: list[str] = _unread(ws, case, rows)
    x = _lead(rows, lead)
    setting = _setting_lead(x, lead, problems)
    sc: dict[str, Any] = {}
    if setting:
        sc = _sim_check(tools, setting, problems, x, ws=ws, case=case)
        twin_first = _router_twin_problem(ws, case, sc, setting)
        gap = twin_gap(ws, case) if not twin_first and sc.get("answer") == SC.YES else None
        if twin_first:
            problems.append(twin_first)
        elif gap is not None:
            problems.append(_twin_gap_problem(case, gap, lead))
        elif sc.get("answer") is not None and sc.get("answer") != SC.YES:
            no_effect = sc.get("answer") == SC.NO_EFFECT
            problems.append(
                f"sim_check says {sc.get('answer')!r} for {setting}, not yes "
                f"({leads_mod.one_line(sc.get('why')) or 'no reason given'}). "
                + (f"BLIS proves it can't change the result, so rule lead {lead} out with "
                   f"that proof: `ascender case sim-check {case['case_id']} --lead {lead}` "
                   "writes it to the study, and the lead cites that file with the value "
                   "\"no effect\". Or, as for any setting the simulator can't model: "
                   if no_effect else "The simulator can't model it: ")
                + "a rung 3 hand-off (--to rung3) if its check passes, else "
                f"name it as untested (`ascender case untested {case['case_id']} --lead "
                f"{lead}`)")
    fact = _measured(ws, _study(ws, case), measured, problems)
    from ascender.cases import no_goal
    gap = no_goal.simulator_problem(case)
    if gap:
        problems.append(gap)
    goal = _goal(case, problems, setting)
    return problems, {"setting": setting, "sim_check": _sim_text(sc), "measured": fact,
                      "goal": goal}


def _sim_text(sc: Mapping[str, Any]) -> dict[str, Any]:
    """sim_check's answer as the exit keeps it. Its warnings (a value outside
    the ones BLIS was tested on) go with it, into the draft."""
    if not sc:
        return {}
    out = {"answer": sc.get("answer"), "why": leads_mod.one_line(sc.get("why")) or None,
           "field": sc.get("field") or sc.get("flag") or sc.get("path")}
    if sc.get("value") is not None:
        out["value"] = sc["value"]
    if sc.get("warnings"):
        out["warnings"] = [leads_mod.one_line(w) for w in sc["warnings"]]
    return out


def _rung3_check(ws: Path, case: Mapping[str, Any], r3: Any, setting: Optional[str], *,
                 tools: Any, problems: list[str], keep: bool = True,
                 as_saved: bool = False) -> bool:
    """The sim2real hand-off check (G6) on the rung 3 case `r3`, as the
    hand-off itself runs it (rung3.case_problems, rung3.evidence_problems:
    written to the study's sim2real/rung3-case.json first). True when it
    passes; else its failures are added to `problems`. The case file is
    kept only when the check passes and `keep` is set: else the study's file
    is put back as it was (or removed when there was none), so a refusal
    writes nothing. `as_saved`: r3 was read from that file (rung3.case_json,
    with no measure or algorithm)."""
    from ascender import study_tools as tools_mod
    from ascender.cases import rung3
    from ascender.investigation import sim_check as SC
    errs = rung3.case_problems(case, r3, as_saved=as_saved)
    if errs:
        problems += [f"the rung 3 case: {e}" for e in errs]
        return False
    name = str(((r3.get("setting") or {}).get("name")) or "")
    if setting and SC.norm(name) != SC.norm(setting):
        problems.append(f"the rung 3 case changes {name}, not the lead's setting {setting}")
        return False
    sp = _study(ws, case)
    path = sp / rung3.CASE_FILE
    old = path.read_bytes() if path.is_file() else None
    made_dir = not path.parent.exists()
    ok = False
    try:
        errs, _chk = rung3.evidence_problems(ws, sp, r3, tools)
    except (tools_mod.ToolError, tools_mod.Refused) as exc:
        problems.append(f"the sim2real hand-off check could not run: {exc}")
    else:
        ok = not errs
        problems += errs
    finally:
        if not (ok and keep):
            _put_back(path, old, made_dir)
    return ok


def _put_back(path: Path, old: Optional[bytes], made_dir: bool) -> None:
    """The study's rung 3 case file as it was before the check."""
    from detectors.core import files
    if old is not None:
        if path.read_bytes() != old:
            files.atomic_write_bytes(path, old)
        return
    path.unlink(missing_ok=True)
    if made_dir:
        try:
            path.parent.rmdir()
        except OSError:
            pass


def rung3_problems(ws: Path, case: Mapping[str, Any], lead: Any, *, tools: Any,
                   rung3_case: Any) -> tuple[list[str], dict[str, Any]]:
    rows = _rows(ws, case) or []
    problems: list[str] = _unread(ws, case, rows)
    x = _lead(rows, lead)
    setting = _setting_lead(x, lead, problems)
    sc: dict[str, Any] = {}
    if setting:
        sc = _sim_check(tools, setting, problems, x, ws=ws, case=case)
        gap = twin_gap(ws, case) if sc.get("answer") == "yes" and case.get("rung") != 2 \
            else None
        if sc.get("answer") == "yes" and not (gap and gap["unfit"]):
            # A pool twin that can't represent the pool means the simulator
            # can't answer after all (#252), as when it can't model the setting.
            problems.append(f"sim_check says yes for {setting}: the simulator can model it, so "
                            "the exit is a simulator run (--to simulator)")
    if rung3_case is None:
        problems.append("give the rung 3 case (--rung3-case FILE: the plan's rung3_case, as "
                        "YAML or JSON), for the sim2real hand-off check")
    elif not problems:
        _rung3_check(ws, case, rung3_case, setting, tools=tools, problems=problems)
    return problems, {"setting": setting, "sim_check": _sim_text(sc),
                      "rung3_case": rung3_case if isinstance(rung3_case, Mapping) else None}


def problems_for(ws: Path, case: Mapping[str, Any], to: str, lead: Any, *, tools: Any,
                 measured: Optional[Mapping[str, Any]] = None, rung3_case: Any = None
                 ) -> tuple[list[str], dict[str, Any]]:
    if to == "spotlights":
        return spotlights_problems(ws, case, lead, tools=tools)
    if to == "simulator":
        return simulator_problems(ws, case, lead, tools=tools, measured=measured)
    if to == "rung3":
        return rung3_problems(ws, case, lead, tools=tools, rung3_case=rung3_case)
    raise ExitError(f"--to is one of {', '.join(ESCALATE_TO)}, not {to!r}")


def write_request(ws: Path, case: Mapping[str, Any], to: str, lead: Mapping[str, Any],
                  info: Mapping[str, Any], *, study: Path, round_n: int, by: str,
                  at: str) -> str:
    """The new round's request, in the study (`study`): what the exit
    found, for the new plan (and, for Spotlights, the runtime request the
    agent writes from it). Returns its path in the workspace."""
    from detectors.core import files
    sp = Path(study)
    p = sp / REQUESTS / f"round-{round_n}-{to}.json"
    doc = {"schema": REQUEST_SCHEMA, "case_id": case["case_id"], "to": to,
           "rung": ESCALATE_TO[to], "round": round_n, "at": at, "by": by,
           "lead": {k: lead.get(k) for k in ("id", "look", "kind", "cost", "state", "why")
                    + leads_mod.EXIT_FIELDS if lead.get(k) is not None},
           "leads_version": (leads_mod.read(ws, case["case_id"]) or {}).get("version"),
           **{k: v for k, v in info.items() if v not in (None, {}, [])}}
    if to == "spotlights":
        doc["method"] = SPOTLIGHTS_METHOD
        doc["semantics"] = {"include": [info.get("module")],
                            "hints": [info.get("look_for")] if info.get("look_for") else []}
    p.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_json(p, doc, indent=1, sort_keys=True)
    return str(p.relative_to(ws))


def plan_problems(case: Mapping[str, Any], doc: Mapping[str, Any]) -> list[str]:
    """The new round's plan against its escalation (stages.record_plan):
    the rung, the setting (simulator and rung 3) and the method
    (Spotlights). Empty with no escalation, and once the owner sent the
    round's plan back (`sent_back`, set_sent_back): its shape is the
    owner's call then."""
    from ascender.investigation import sim_check as SC
    esc = case.get("escalation")
    if not isinstance(esc, Mapping) or not esc.get("to") or esc.get("sent_back"):
        return []
    to, rung = str(esc["to"]), ESCALATE_TO.get(str(esc["to"]))
    words = f"this round was started for {EXIT_WORDS.get(to, to)} (lead {esc.get('lead')})"
    errs = []
    if doc.get("rung") != rung:
        errs.append(f"{words}, so the plan is at rung {rung}, not {doc.get('rung')}")
    setting = esc.get("setting")
    if to == "simulator" and setting:
        # Matched as the blis run's binding is (sim_check.covers): "load" is
        # "load xk", and either one of a server step may name its side.
        rows = [x for x in doc.get("sim_check") or [] if isinstance(x, Mapping)]
        if not any(SC.covers(str(setting), str(x.get("setting") or ""),
                             change_role=x.get("role"))
                   or SC.covers(str(x.get("setting") or ""), str(setting),
                                row_role=x.get("role")) for x in rows):
            errs.append(f"{words}: its sim_check lists the setting {setting}")
    if to == "rung3" and setting:
        name = str((((doc.get("rung3_case") or {}).get("setting") or {}).get("name")) or "")
        if SC.norm(name) != SC.norm(setting):
            errs.append(f"{words}: its rung3_case changes the setting {setting}")
    if to == "spotlights":
        if SPOTLIGHTS_METHOD not in (doc.get("methods") or []):
            errs.append(f"{words}: its methods name {SPOTLIGHTS_METHOD}")
    return errs


def owner_only(case: Mapping[str, Any], doc: Optional[Mapping[str, Any]] = None
               ) -> Optional[str]:
    """Why the plan always asks the owner, or None: a Spotlights round (one
    an exit started for it, or a plan whose methods name it) is never
    approved under the standing rule (owner's D4)."""
    esc = case.get("escalation")
    methods = (doc or {}).get("methods")
    if (isinstance(esc, Mapping) and esc.get("to") == "spotlights"
            and not esc.get("sent_back")) \
            or (isinstance(methods, list) and SPOTLIGHTS_METHOD in methods):
        return ("a Spotlights round always waits for your go, never the standing rule "
                "(your decision D4)")
    return None


def set_sent_back(case: dict[str, Any], *, who: str, at: str,
                  note: Optional[str]) -> Optional[str]:
    """The owner sent the plan of a round an exit started back: the
    escalation stays on the finding (what started the round), but the new
    plan no longer has to match it (plan_problems), so the owner may say
    "no Spotlights". Returns the exit it was for, or None with none."""
    esc = case.get("escalation")
    if not isinstance(esc, Mapping) or not esc.get("to") or esc.get("sent_back"):
        return None
    case["escalation"] = dict(esc, sent_back={"at": at, "by": who, "note": note})
    return str(esc["to"])


def spotlights_round(case: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The escalation, when this round is a Spotlights search: an exit
    started it for one, and its approved plan names spotlights-static
    (ascender.moving_on then names the Spotlights launch at the run)."""
    esc = case.get("escalation")
    plan = case.get("plan") or {}
    methods = (plan.get("fields") or {}).get("methods") or []
    if isinstance(esc, Mapping) and esc.get("to") == "spotlights" and plan.get("approved") \
            and SPOTLIGHTS_METHOD in methods:
        return esc
    return None


def launch_text(case_id: str, esc: Mapping[str, Any]) -> str:
    """The run step of a Spotlights round, in plain words."""
    return (f"This round is the Spotlights search of the code for lead {esc.get('lead')} "
            f"({esc.get('look')}). Write the Spotlights request from {esc.get('request')} "
            "(its `semantics`: the module and what to look for), then submit and prepare it "
            "(the investigation skill, step 4), and run "
            f"`ascender case ask-launch {case_id} --prep P` with the prep ID it gives. Its go "
            "always asks the owner, never the standing rule.")


def next_text(case_id: str, to: str) -> str:
    """What comes next after an escalation, in plain words."""
    if to == "spotlights":
        return (f"Write the new round's plan.md, naming {SPOTLIGHTS_METHOD} in its methods "
                f"(`ascender case plan {case_id}`). Its go always asks the owner. After the "
                "go, write the Spotlights request from the exit's request file, submit and "
                f"prepare it, and `ascender case ask-launch {case_id} --prep P`: the run's "
                "go asks the owner too.")
    if to == "simulator":
        return (f"Write the new round's plan.md at rung 2, with the setting in its sim_check "
                f"(`ascender case plan {case_id}`). Under the standing rule's plan step, "
                "Ascender approves it; then prepare the run and `ascender case ask-launch "
                f"{case_id} --prep P`: under the rule's launch step, a first run under the "
                "cost limit starts without asking.")
    return (f"Write the new round's plan.md at rung 3, with the same rung3_case "
            f"(`ascender case plan {case_id}`), then `ascender case rung3 {case_id}`: the "
            "hand-off needs the owner's own go.")


# --------------------------------------------------------------------------- #
# Can't model it, and no rung 3: name the idea as untested
# --------------------------------------------------------------------------- #


#: What a box that can't represent the pool (twin.UNFIT) means, by box.
UNFIT_WORDS = {"twin": "the pool can't be made into a BLIS twin",
               "traffic": "the problem's traffic can't be rebuilt for BLIS",
               "check": "the pool twin can't be checked against its day"}


def twin_failed(ws: Path, case: Mapping[str, Any]) -> Optional[str]:
    """Why a rung 2 round's pool twin can't answer it (issue #209): the
    twin or its traffic can't represent the pool on the problem's day (the
    study's twin.UNFIT record: servers that disagree, no usable request
    rate, ...), BLIS refused the twin when it was built, BLIS refused part
    of the twin in its check (check.Unfit, while the twin, its traffic and
    the binary are the ones it refused), or the twin's check failed or
    could score nothing (ascender/sim/check.py, with the owner's answer
    read). None when it did not fail: no twin yet, a twin not checked, a
    check that is not current or still waits, or a passed one. A record or
    twin of another day than the finding's problem day (its baseline: say,
    after a re-baseline) is not this round's: move-on builds the twin for
    the problem's day again. Reads files only."""
    if case.get("rung") != 2:
        return None
    from ascender.sim import check as CK, runcheck, twin as T
    sp = T.study_of(ws, case)
    bad = T.read_unfit(sp)
    day = (case.get("baseline") or {}).get("snapshot_id")
    twin = T.found(sp)
    if bad is not None and (not day or bad.get("day") == day) \
            and (bad.get("box") != "check" or CK.unfit_current(twin, bad)):
        return (f"{UNFIT_WORDS.get(str(bad.get('box')), 'a box before the run failed')} "
                f"({bad.get('day')}): {bad.get('why')}")
    if twin is None:
        return None
    try:
        rec = json.loads((twin / T.RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, Mapping) or (day and rec.get("day") != day):
        return None
    chk = rec.get("check")
    if isinstance(chk, Mapping) and chk.get("valid") is False \
            and not chk.get("could_not_run") and chk.get("exit") == runcheck.REFUSED:
        return ("BLIS refused the pool twin: "
                + ("; ".join(map(str, chk.get("refusals") or [])) or "it gave no message"))
    doc, _why = CK.current(twin, day=day or None)
    if doc is None:
        return None
    now = CK.outcome(case, doc)
    if now["outcome"] == "failed":
        return f"the pool twin does not match its day ({now['why']})"
    if now["outcome"] == "not-scored":
        return f"the pool twin's check could not be scored ({now['why']})"
    return None


def untested(ws: Path, case_id: str, *, lead: Any, by: str, tools: Any = None,
             rung3_case: Any = None) -> dict[str, Any]:
    """Record that the answer names this idea as untested, with the reason,
    for the operators: the lead's setting can't be modelled (sim_check no,
    no effect or not established) and the rung 3 hand-off check does not pass (or no rung
    3 case was written). Or, at a rung 2 round, the simulator could not
    answer although sim_check says yes: its pool twin failed (twin_failed);
    the reason is the round's answer. The draft answer is then refused until it names the
    setting (stages.draft_ready). May run unattended: it records the agent's
    own finding. Returns {"state": "recorded" | "already", "idea", "case"}."""
    from ascender import study_tools as tools_mod
    from ascender.cases import rung3, stages
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    stages._need(case, "run")
    tools = tools or tools_mod.StudyTools(workspace=ws)
    rows = _rows(ws, case) or []
    problems: list[str] = _unread(ws, case, rows)
    x = _lead(rows, lead)
    setting = _setting_lead(x, lead, problems)
    sc: dict[str, Any] = {}
    failed = unfit = None
    if setting:
        sc = _sim_check(tools, setting, problems, x, ws=ws, case=case)
        failed = twin_failed(ws, case) if sc.get("answer") == "yes" else None
        twin_first = _router_twin_problem(ws, case, sc, setting)
        if failed is None and not twin_first and sc.get("answer") == "yes" \
                and case.get("rung") != 2:
            # Before any rung 2 round: a twin that can't represent the pool
            # on the problem's day means the simulator can't answer (#252).
            gap = twin_gap(ws, case)
            if gap is not None and gap["unfit"]:
                unfit = (f"the pool twin of the problem's day ({gap['day']}) can't represent "
                         f"the pool: {gap['why']}")
        if twin_first:
            # Not "can't model it" yet: BLIS was not asked on the twin.
            problems.append(twin_first)
        elif sc.get("answer") == "yes" and failed is None and unfit is None:
            problems.append(f"sim_check says yes for {setting}: the simulator can model it, so "
                            f"the exit is a simulator run (`ascender case escalate {case_id} "
                            f"--to simulator --lead {lead}`)")
    if problems:
        raise ExitError("naming the idea as untested is refused: " + "; ".join(problems)
                        + ". Nothing was written.")
    sp = _study(ws, case)
    if failed is not None:
        return _record_untested(ws, q, case_id, rows, lead, setting, sc, sp, by=by,
                                r3_why="not tried: a rung 3 hand-off starts from a rung 1 "
                                       "study, and this round is at rung 2",
                                why=f"the simulator could not answer for {setting}: {failed}")
    r3, as_saved = rung3_case, False
    if r3 is None and (sp / rung3.CASE_FILE).is_file():
        try:
            r3 = json.loads((sp / rung3.CASE_FILE).read_text(encoding="utf-8"))
            as_saved = True
        except (OSError, ValueError):
            r3 = None
    if r3 is None:
        r3_why = "no rung 3 case was written, so the sim2real hand-off check can't pass"
    else:
        failed: list[str] = []
        if _rung3_check(ws, case, r3, setting, tools=tools, problems=failed, keep=False,
                        as_saved=as_saved):
            raise ExitError(
                "naming the idea as untested is refused: the sim2real hand-off check passes, "
                f"so the exit is a rung 3 hand-off (`ascender case escalate {case_id} --to "
                f"rung3 --lead {lead} --rung3-case F`). Nothing was written.")
        r3_why = "; ".join(failed)
    # A router setting with no pool twin to check it on (twin_blocked):
    # say why the twin is not there, so the operators know it was not tried.
    no_twin = (twin_blocked(ws, case) if sc.get("kind") == "router"
               and twin_step(ws, case) is not None else None)
    if unfit is not None:
        return _record_untested(ws, q, case_id, rows, lead, setting, sc, sp, by=by,
                                r3_why=r3_why,
                                why=f"the simulator could not answer for {setting}: {unfit}")
    return _record_untested(ws, q, case_id, rows, lead, setting, sc, sp, by=by, r3_why=r3_why,
                            why=(f"the simulator can't model {setting} (sim_check: "
                                 f"{sc.get('answer')}"
                                 + (f", {_sim_text(sc).get('why')}"
                                    if _sim_text(sc).get("why") else "") + ")"
                                 + (f"; the pool twin was not built: {no_twin}"
                                    if no_twin else "")))


def _record_untested(ws: Path, q: Any, case_id: str, rows: Sequence[Mapping[str, Any]],
                     lead: Any, setting: Optional[str], sc: Mapping[str, Any], sp: Path, *,
                     by: str, r3_why: str, why: str) -> dict[str, Any]:
    from ascender.cases import stages
    lid = int(_lead(rows, lead)["id"])
    case = q.get(case_id)
    ideas = [dict(x) for x in case.get("untested") or [] if isinstance(x, Mapping)]
    old = next((x for x in ideas if x.get("lead") == lid and x.get("setting") == setting), None)
    idea = {"lead": lid, "setting": setting, "sim_check": _sim_text(sc), "rung3": r3_why,
            "why": f"{why}, and there is no rung 3 hand-off ({r3_why})",
            "study": str(sp.relative_to(ws))}
    if old is not None and {k: old.get(k) for k in idea} == idea:
        return {"state": "already", "idea": old, "case": case}
    at = ledger.now_text()
    idea.update(at=at, by=str(by))
    ideas = [x for x in ideas if x is not old] + [idea]
    case["untested"] = ideas
    q.save(case)
    q.add_events(case_id, [stages._ev(UNTESTED_EVENT, case, who=str(by), source="agent", at=at,
                                      key=[UNTESTED_EVENT, lid, setting, at],
                                      detail=dict(idea))])
    return {"state": "recorded", "idea": idea, "case": case}


# --------------------------------------------------------------------------- #
# BLIS's answer as a file the leads list can cite
# --------------------------------------------------------------------------- #

def sim_check_path(study: Path, lead_id: int) -> Path:
    return Path(study) / SIM_CHECK_DIR / f"lead-{int(lead_id)}.json"


def sim_check_file(ws: Path, case_id: str, *, lead: Any, tools: Any = None) -> dict[str, Any]:
    """BLIS's proof that the setting the lead names can't change the result
    (sim_check's "no effect"), written to the study's sim-check/lead-N.json:
    a file the leads list can cite, with the value "no effect", to rule the
    lead out. Only that answer is written: any other (yes, no, not
    established, which takes in "BLIS thinks it has no effect but has not
    proven it") rules nothing out, so it is refused, naming the answer, and
    nothing is written. Reads BLIS's field list only: no go, safe
    unattended, no event. Also refused, writing nothing, when the lead names
    no one setting or sim_check can't answer. Returns {"path", "answer",
    "doc"}."""
    from ascender import study_tools as tools_mod
    from detectors.core import files
    ws = Path(ws)
    case = store.LocalWorkQueue(ws).get(case_id)
    tools = tools or tools_mod.StudyTools(workspace=ws)
    from ascender.investigation import sim_check as SC
    rows = _rows(ws, case) or []
    problems: list[str] = _unread(ws, case, rows)
    x = _lead(rows, lead)
    setting = _setting_lead(x, lead, problems)
    sc: dict[str, Any] = {}
    if setting:
        sc = _sim_check(tools, setting, problems, x, ws=ws, case=case)
        if sc.get("answer") is not None and sc.get("answer") != SC.NO_EFFECT:
            problems.append(
                f"sim_check says {sc.get('answer')!r} for {setting}, not \"no effect\" "
                f"({leads_mod.one_line(sc.get('why')) or 'no reason given'}). Only BLIS's proof "
                "that a setting can't change the result is written, for the lead to be ruled "
                "out with")
    if problems:
        raise ExitError("BLIS's answer for the lead's setting is refused: "
                        + "; ".join(problems) + ". Nothing was written.")
    lid = int(_lead(rows, lead)["id"])
    sp = _study(ws, case)
    doc = {"schema": SIM_CHECK_SCHEMA, "case_id": case_id, "lead": lid, "setting": setting,
           "at": ledger.now_text(), **{k: v for k, v in sc.items() if k != "setting"}}
    path = sim_check_path(sp, lid)
    path.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_json(path, doc, indent=1, sort_keys=True)
    return {"path": str(path.relative_to(sp)), "answer": sc.get("answer"), "doc": doc}


def _draft_text(text: str) -> str:
    """The draft's text, for the checks below: the file as it is, and its
    JSON strings as they read (so a quote or a non-ASCII letter in them
    matches), case and spaces not counting."""
    from ascender.investigation import sim_check as SC
    strings: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            strings.append(v)
        elif isinstance(v, Mapping):
            for k, x in v.items():
                walk(k)
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    try:
        walk(json.loads(text))
    except ValueError:
        pass
    return SC.norm(" ".join([text] + strings))


def draft_problems(case: Mapping[str, Any], text: str) -> list[str]:
    """Each idea named untested in this round that the draft answer does not
    name (its setting), in plain words."""
    from ascender.investigation import sim_check as SC
    low = _draft_text(text)
    return [f"{x.get('setting')} (lead {x.get('lead')}: {x.get('why')})"
            for x in case.get("untested") or [] if isinstance(x, Mapping)
            and x.get("setting") and SC.norm(str(x["setting"])) not in low]


def draft_warning_problems(case: Mapping[str, Any], text: str) -> list[str]:
    """Each warning sim_check gave this round (say, a value outside the ones
    BLIS was tested on, so BLIS's answer is less sure) that the draft answer
    does not carry word for word: the simulator exit's that started the
    round, and a rung 2 plan's for its settings (the plan's
    `sim_check_warnings`, stages.record_plan). The exit's are none once the
    owner sent the round's plan back (its shape is the owner's call then).
    Also each warning the `blis` adapter gave the value a launched run of
    this round actually set (the plan's `run_warnings`, written at the
    launch's ask, stages.ask_launch), so a value the plan did not name is
    warned about too."""
    from ascender.investigation import sim_check as SC
    warns: list[str] = []
    esc = case.get("escalation")
    if isinstance(esc, Mapping) and esc.get("to") == "simulator" and not esc.get("sent_back"):
        warns += [str(w) for w in (esc.get("sim_check") or {}).get("warnings") or []]
    if case.get("rung") == 2:
        plan = case.get("plan") or {}
        warns += [str(w) for w in plan.get("sim_check_warnings") or []]
        ran = {str(x.get("prep_id")) for x in case.get("launches") or []
               if isinstance(x, Mapping)}
        for pid, ws_ in (plan.get("run_warnings") or {}).items():
            if str(pid) in ran:
                warns += [str(w) for w in ws_ or []]
    low = _draft_text(text)
    out: list[str] = []
    for w in warns:
        if w.strip() and SC.norm(w) not in low and w not in out:
            out.append(w)
    return out


# --------------------------------------------------------------------------- #
# The commands
# --------------------------------------------------------------------------- #


def _load(path: Optional[str]) -> Any:
    if not path:
        return None
    import yaml
    try:
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ExitError(f"{path} can't be read as YAML or JSON: "
                        f"{' '.join(str(exc).split())}") from None
    if isinstance(doc, Mapping) and isinstance(doc.get("rung3_case"), Mapping):
        doc = doc["rung3_case"]
    return doc


def cli_value(v: Optional[str]) -> Any:
    """A value given on the command line, typed as JSON would type it: a
    number is a number, so the measured fact gets the answer's number check
    (a standalone number, in any of its printed forms), not a search for
    the text (a "2" in a date). Anything else stays text."""
    if v is None:
        return None
    try:
        x = json.loads(v)
    except ValueError:
        return v
    from ascender.investigation import validate_answer as va
    return x if va.is_number(x) and math.isfinite(x) else v


def _escalate_cli(ws: Path, a: Any) -> int:
    from ascender.cases import stages
    measured = {"file": a.measured, "value": cli_value(a.value)} if a.measured else None
    res = stages.escalate(ws, a.case_id, to=a.to, lead=a.lead, by=a.by, measured=measured,
                          rung3_case=_load(a.rung3_case))
    print(f"{a.case_id}: escalated to {EXIT_WORDS[a.to]}: round {res['round']} is at rung "
          f"{res['rung']}, back at plan")
    print(f"request: {res['request']}")
    print(f"next: {res['next']}")
    return 0


def _untested_cli(ws: Path, a: Any) -> int:
    res = untested(ws, a.case_id, lead=a.lead, by=a.by, rung3_case=_load(a.rung3_case))
    x = res["idea"]
    print(f"{a.case_id}: {'already recorded' if res['state'] == 'already' else 'recorded'}: "
          f"{x['setting']} is untested: {x['why']}")
    print("next: the draft answer names it as untested, with the reason, for the operators")
    return 0


def _sim_check_cli(ws: Path, a: Any) -> int:
    res = sim_check_file(ws, a.case_id, lead=a.lead)
    doc = res["doc"]
    if getattr(a, "json", False):
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0
    print(f"{a.case_id}: lead {doc['lead']} ({doc['setting']}): {res['answer']}")
    print(f"  why: {doc.get('why')}")
    for w in doc.get("warnings") or []:
        print(f"  warning: {w}")
    print(f"  written: {res['path']} (in the study)")
    print(f"next: rule lead {doc['lead']} out, citing {res['path']} with the value "
          "\"no effect\" (`ascender case leads ID --file F`)")
    return 0


def add_case_commands(cmd: Any) -> None:
    """`ascender case escalate`, `ascender case untested` and `ascender case
    sim-check`, made with the case commands' own maker
    (ascender/cases/run_cli.py)."""
    p = cmd("escalate", _escalate_cli, "leave a rung 1 study for a costly step: a Spotlights "
            "search, a simulator run or a rung 3 hand-off, as a new round (each refused "
            "until its conditions are met)")
    p.add_argument("--to", required=True, choices=tuple(ESCALATE_TO))
    p.add_argument("--lead", required=True, metavar="N", help="the lead it is for")
    p.add_argument("--measured", default=None, metavar="FILE",
                   help="simulator: the file that shows the problem was measured on the "
                        "cluster, from the study's folder (checks/N-T.json, floor.json, "
                        "telemetry/...), or an absolute path (a saved snapshot file)")
    p.add_argument("--value", default=None,
                   help="simulator: the value in that file (a number is checked as a number)")
    p.add_argument("--rung3-case", default=None, metavar="FILE",
                   help="rung 3: the hand-off's reasons (YAML or JSON, the shape of the "
                        "plan's rung3_case), for the hand-off check")
    p = cmd("untested", _untested_cli, "the simulator can't model a lead's setting and there "
            "is no rung 3 hand-off: the answer names it as untested, with the reason")
    p.add_argument("--lead", required=True, metavar="N", help="the software-settings lead")
    p.add_argument("--rung3-case", default=None, metavar="FILE",
                   help="the hand-off's reasons (the shape of the plan's rung3_case), "
                        "when they were written")
    p = cmd("sim-check", _sim_check_cli, "BLIS's proof that a lead's setting can't change "
            "the result (sim_check's \"no effect\"), written to the study's "
            "sim-check/lead-N.json, a file the leads list can cite to rule the lead out; any "
            "other answer is refused and nothing is written; no go", by=False)
    p.add_argument("--lead", required=True, metavar="N", help="the software-settings lead")
    p.add_argument("--json", action="store_true", help="print the full result as JSON")
